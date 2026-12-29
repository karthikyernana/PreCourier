"""Housekeeping the server does for itself: backups, retention, retraining,
integrity checks and alerts. Called every minute; each job keeps its own clock."""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.request
from typing import Any, Callable, Dict, List

from . import ml
from .mailer import quietly
from .runtime import parse_ts
from .store.accounts import OpsRepo, PrivacyRepo
from .store.db import Database
from .store.repo import ModelRepo, OrderRepo
from .tenancy import Tenant, list_merchants, load_tenant

log = logging.getLogger("precourier.jobs")

KEEP_BACKUPS = 14
_BACKUP = re.compile(r"precourier-\d{8}T\d{6}Z\.db\.sealed")
MIN_DRIFT_SAMPLE = 200


def _due(ops: OpsRepo, name: str, hours: int, now: datetime.datetime) -> bool:
    last = ops.last_run(name)
    return last is None or now - parse_ts(last["ran_at"]) >= \
        datetime.timedelta(hours=hours)


def tick(app_state: Any) -> None:
    ops = OpsRepo(app_state.db, app_state.runtime)
    now = app_state.runtime.clock.now()
    for name, hours, job in (
            ("backup", 24, back_up), ("integrity", 24, check_integrity),
            ("purge", 24, purge), ("retention", 24, retire_buyers),
            ("models", 24, maintain_models), ("alerts", 0, alert)):
        if hours and not _due(ops, name, hours, now):
            continue
        try:
            detail = job(app_state)
            ops.mark_run(name, detail)
        except Exception as exc:                  # noqa: BLE001
            log.exception("job %s failed", name)
            # Marked as failed, or it would be retried every minute.
            ops.mark_run(name, "failed: " + type(exc).__name__)


def _tenants(app_state: Any) -> List[Tenant]:
    return [load_tenant(app_state.db, app_state.runtime, str(m["id"]))
            for m in list_merchants(app_state.db)
            if str(m.get("status", "active")) == "active"]


# ---- backups

def back_up(app_state: Any) -> str:
    """An encrypted, verified copy in PRECOURIER_BACKUP_DIR; the last 14 stay."""
    directory = os.environ.get("PRECOURIER_BACKUP_DIR", "")
    if not directory or app_state.db.path == ":memory:":
        return "off"
    os.makedirs(directory, exist_ok=True)
    stamp = app_state.runtime.stamp().replace("-", "").replace(":", "")
    write_backup(app_state.db.path, os.path.join(
        directory, "precourier-%s.db.sealed" % stamp), app_state.vault)
    names = sorted(n for n in os.listdir(directory) if _BACKUP.fullmatch(n))
    for name in names[:-KEEP_BACKUPS]:
        os.remove(os.path.join(directory, name))
    return "ok"


def write_backup(source: str, target: str, vault: Any) -> None:
    if not os.path.exists(source):
        raise FileNotFoundError(source)
    if os.path.exists(target):
        raise FileExistsError(target)
    folder = os.path.dirname(os.path.abspath(target))
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        plain = os.path.join(scratch, "copy.db")
        src, dst = sqlite3.connect(source), sqlite3.connect(plain)
        try:
            src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            src.close()
            dst.close()
        if result != "ok":
            raise RuntimeError("the copy failed its integrity check")
        with open(plain, "rb") as handle:
            sealed = vault.seal(handle.read())
        part = os.path.join(scratch, "sealed")
        with open(os.open(part, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as out:
            out.write(sealed)
        os.replace(part, target)


def restore_backup(source: str, target: str, vault: Any) -> None:
    """Decrypt a backup to a new file and prove it opens. Never overwrites."""
    if os.path.exists(target):
        raise FileExistsError(target)
    with open(source, "rb") as handle:
        plain = vault.open(handle.read())
    with open(os.open(target, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as out:
        out.write(plain)
    db = Database.connect(target)
    try:
        problems = db.integrity_check()
    finally:
        db.close()
    if problems:
        raise RuntimeError("the restored database is damaged: " + problems[0])


# ---- integrity, retention

def check_integrity(app_state: Any) -> str:
    if app_state.db.integrity_check():
        return "database damaged"
    for tenant in _tenants(app_state):
        if not tenant.audit.verify(tenant.merchant_id).ok:
            return "audit chain broken for %s" % tenant.merchant_id
    return "ok"


def purge(app_state: Any) -> str:
    clock = app_state.runtime.clock
    OpsRepo(app_state.db, app_state.runtime).purge(
        keys_before=clock.plus_hours(-24 * 7),
        deliveries_before=clock.plus_hours(-24 * 30))
    return "ok"


def retire_buyers(app_state: Any) -> str:
    erased = 0
    for tenant in _tenants(app_state):
        days = tenant.config.retention_days
        if not days:
            continue
        with app_state.lock_for(tenant):
            privacy = PrivacyRepo(tenant)
            for buyer_id in privacy.stale(
                    tenant.runtime.clock.plus_hours(-24 * days)):
                privacy.erase(buyer_id, reason="retention")
                erased += 1
    return "%d erased" % erased


# ---- the model

def drift(tenant: Tenant) -> Dict[str, Any]:
    """Has the active model stopped matching what actually happens?"""
    active = ModelRepo(tenant).active()
    if active is None:
        return {"state": "no_model", "orders": 0}
    sample = OrderRepo(tenant).calibration_sample(active[0])
    found: Dict[str, Any] = {"state": "collecting", "orders": len(sample),
                             "needed": MIN_DRIFT_SAMPLE}
    if len(sample) < MIN_DRIFT_SAMPLE:
        return found
    predicted = sum(p for p, _ in sample) // len(sample)
    observed = 1_000_000 * sum(y for _, y in sample) // len(sample)
    # Twice the promotion limit: chance alone moves a small sample.
    limit = 2 * tenant.config.max_ece_to_promote_ppm
    found.update(predicted_ppm=predicted, observed_ppm=observed,
                 state="drifted" if abs(predicted - observed) > limit else "ok")
    return found


def train(tenant: Tenant, lock: Any) -> Dict[str, Any]:
    """Train on this merchant's outcomes; promote only if calibrated."""
    with lock:
        examples = ModelRepo(tenant).training_examples()
    needed = tenant.config.min_labels_to_train
    if len(examples) < needed:
        raise LookupError("%d labelled orders, %d required"
                          % (len(examples), needed))
    result = ml.train(examples, max_ece_ppm=tenant.config.max_ece_to_promote_ppm)
    promote = result["promotable"] and result["winner"] != "rule"
    with lock:
        version = ModelRepo(tenant).register(result, promote=promote)
    return {"version": version, "winner": result["winner"],
            "promoted": promote, "metrics": result["metrics"]}


def maintain_models(app_state: Any) -> str:
    """Retrain when there is a fifth more to learn from, or the model drifted.
    A drifted model that cannot be replaced is retired to the rules."""
    trained = retired = 0
    for tenant in _tenants(app_state):
        lock = app_state.lock_for(tenant)
        with lock:
            repo = ModelRepo(tenant)
            labels = len(repo.training_examples())
            known = max((int(m["n_labels"]) for m in repo.all()), default=0)
            drifted = drift(tenant)["state"] == "drifted"
        if labels < tenant.config.min_labels_to_train:
            continue
        if not drifted and labels * 5 < known * 6:
            continue
        try:
            result = train(tenant, lock)
        except ValueError:
            continue
        trained += 1
        if drifted and not result["promoted"]:
            with lock:
                ModelRepo(tenant).retire()
            retired += 1
    return "%d trained, %d retired" % (trained, retired)


# ---- alerts

def problems(app_state: Any) -> List[str]:
    ops = OpsRepo(app_state.db, app_state.runtime)
    counts = ops.counts(app_state.runtime.clock.plus_hours(-1))
    found = []
    if counts["failed_open"]:
        found.append("%d order(s) were released without a decision in the last "
                     "hour because of an internal error" % counts["failed_open"])
    if counts["undeliverable"]:
        found.append("%d webhook or store update(s) could not be delivered"
                     % counts["undeliverable"])
    if counts["overdue"]:
        found.append("%d order(s) are an hour past their release time"
                     % counts["overdue"])
    if app_state.connections is not None:
        found += ["provider failing: " + n
                  for n in app_state.connections.breaker.open()]
    for name in ("backup", "integrity", "purge", "retention", "models"):
        last = ops.last_run(name)
        if last and last["detail"].startswith(("failed", "database", "audit")):
            found.append("%s: %s" % (name, last["detail"]))
    if app_state.db.path != ":memory:":
        disk = shutil.disk_usage(os.path.dirname(
            os.path.abspath(app_state.db.path)))
        if disk.free < disk.total // 10:
            found.append("less than 10% of the disk is free")
    return found


def _post(url: str, text: str) -> None:
    request = urllib.request.Request(
        url, data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=8).close()


def alert(app_state: Any, post: Callable[[str, str], None] = _post) -> str:
    """Tell the operator once per problem, again after six hours if it stays."""
    found = problems(app_state)
    ops = OpsRepo(app_state.db, app_state.runtime)
    now = app_state.runtime.clock.now()
    fresh = [p for p in found if _due(
        ops, "alerted:" + re.sub(r"\d+", "n", p), 6, now)]
    if not fresh:
        return "%d open" % len(found)
    text = "PreCourier needs attention:\n- " + "\n- ".join(fresh)
    log.error("%s", text)
    for problem in fresh:
        ops.mark_run("alerted:" + re.sub(r"\d+", "n", problem))
    email = os.environ.get("PRECOURIER_ALERT_EMAIL", "")
    if email:
        quietly(app_state.mailer, email, "PreCourier needs attention", text)
    hook = os.environ.get("PRECOURIER_ALERT_WEBHOOK", "")
    if hook:
        try:
            post(hook, text)
        except Exception as exc:                  # noqa: BLE001
            log.error("alert webhook failed: %s", type(exc).__name__)
    return "%d open" % len(found)
