"""SQL for people, connections, privacy and scheduled jobs.

Accounts sit above merchants: one person can belong to several stores. The
statements that look a person or a link up have no merchant to filter on yet, and
say so.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..pii import phone_hash
from ..runtime import Runtime
from ..tenancy import Tenant
from .db import Database


class AccountRepo:
    def __init__(self, db: Database, runtime: Runtime) -> None:
        self._db, self._rt = db, runtime

    # ---- people

    def create(self, email: str, password_hash: str, *,
               verified: bool = False) -> str:
        account_id = self._rt.new_id("account")
        now = self._rt.stamp()
        self._db.insert("accounts", {
            "id": account_id, "email": email, "password_hash": password_hash,
            "verified_at": now if verified else None, "created_at": now})
        return account_id

    def by_email(self, email: str) -> Optional[Dict[str, Any]]:
        row = self._db.one("SELECT * FROM accounts WHERE email = :e",
                           {"e": email})
        return dict(row) if row is not None else None

    def get(self, account_id: str) -> Dict[str, Any]:
        row = self._db.one("SELECT * FROM accounts WHERE id = :id",
                           {"id": account_id})
        if row is None:
            raise KeyError(account_id)
        return dict(row)

    def set(self, account_id: str, **values: Any) -> None:
        allowed = {"password_hash", "totp_secret", "totp_enabled",
                   "totp_last_step", "recovery_json", "verified_at"}
        if not values or not set(values) <= allowed:
            raise ValueError("unknown account field")
        self._db.execute(
            "UPDATE accounts SET %s WHERE id = :id" % ", ".join(
                "%s = :%s" % (k, k) for k in sorted(values)),
            dict(values, id=account_id))

    # ---- membership

    def memberships(self, email: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._db.all(
            "SELECT u.merchant_id, u.role, m.name FROM users u "
            "JOIN merchants m ON m.id = u.merchant_id "
            "WHERE u.email = :e AND m.status = 'active' "
            "ORDER BY u.created_at, u.merchant_id "
            "/* tenancy-exempt: a signed-in person's own list of stores. */",
            {"e": email})]

    def add_member(self, merchant_id: str, email: str, role: str) -> None:
        self._db.execute(
            "INSERT INTO users (id, merchant_id, email, role, created_at) "
            "VALUES (:id, :merchant_id, :e, :r, :at) "
            "ON CONFLICT (merchant_id, email) DO UPDATE SET role = :r",
            {"id": self._rt.new_id("user"), "merchant_id": merchant_id,
             "e": email, "r": role, "at": self._rt.stamp()})

    def members(self, merchant_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._db.all(
            "SELECT id, email, role, created_at FROM users "
            "WHERE merchant_id = :merchant_id ORDER BY created_at, id",
            {"merchant_id": merchant_id})]

    def remove_member(self, merchant_id: str, user_id: str) -> None:
        self._db.execute(
            "DELETE FROM users WHERE merchant_id = :merchant_id AND id = :id",
            {"merchant_id": merchant_id, "id": user_id})

    # ---- sessions

    def add_session(self, token: str, account_id: str,
                    merchant_id: Optional[str], expires_at: str) -> None:
        self._db.insert("account_sessions", {
            "token_hash": self._rt.hash_secret(token), "account_id": account_id,
            "merchant_id": merchant_id, "created_at": self._rt.stamp(),
            "expires_at": expires_at})

    def session(self, token: str) -> Optional[Dict[str, Any]]:
        row = self._db.one(
            "SELECT s.token_hash, s.account_id, s.merchant_id, a.email "
            "FROM account_sessions s JOIN accounts a ON a.id = s.account_id "
            "WHERE s.token_hash = :h AND s.expires_at > :now "
            "/* tenancy-exempt: this is what discovers the tenant. */",
            {"h": self._rt.hash_secret(token), "now": self._rt.stamp()})
        return dict(row) if row is not None else None

    def switch_session(self, token: str, merchant_id: str) -> None:
        self._db.execute(
            "UPDATE account_sessions SET merchant_id = :merchant_id "
            "WHERE token_hash = :h "
            "/* tenancy-exempt: the caller checked this person's membership. */",
            {"merchant_id": merchant_id, "h": self._rt.hash_secret(token)})

    def end_session(self, token: str) -> None:
        self._db.execute(
            "DELETE FROM account_sessions WHERE token_hash = :h "
            "/* tenancy-exempt: one person's own session. */",
            {"h": self._rt.hash_secret(token)})

    def end_all_sessions(self, account_id: str, *, keep: str = "") -> None:
        self._db.execute(
            "DELETE FROM account_sessions WHERE account_id = :a "
            "AND token_hash <> :k "
            "/* tenancy-exempt: one person's own sessions. */",
            {"a": account_id, "k": self._rt.hash_secret(keep) if keep else ""})

    # ---- single-use links

    def add_token(self, token: str, kind: str, email: str, expires_at: str, *,
                  merchant_id: Optional[str] = None, role: str = "") -> None:
        self._db.insert("account_tokens", {
            "token_hash": self._rt.hash_secret(token), "kind": kind,
            "email": email, "merchant_id": merchant_id, "role": role,
            "expires_at": expires_at, "created_at": self._rt.stamp()})

    def peek_token(self, token: str, kind: str) -> Optional[Dict[str, Any]]:
        row = self._db.one(
            "SELECT * FROM account_tokens WHERE token_hash = :h AND kind = :k "
            "AND expires_at > :now "
            "/* tenancy-exempt: the token is the only input. */",
            {"h": self._rt.hash_secret(token), "k": kind,
             "now": self._rt.stamp()})
        return dict(row) if row is not None else None

    def use_token(self, token: str, kind: str) -> Optional[Dict[str, Any]]:
        with self._db.tx():
            found = self.peek_token(token, kind)
            if found is not None:
                self._db.execute(
                    "DELETE FROM account_tokens WHERE token_hash = :h "
                    "/* tenancy-exempt: the token was just resolved. */",
                    {"h": found["token_hash"]})
        return found

    def invitations(self, merchant_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._db.all(
            "SELECT email, role, expires_at FROM account_tokens "
            "WHERE merchant_id = :merchant_id AND kind = 'invite' "
            "AND expires_at > :now ORDER BY created_at",
            {"merchant_id": merchant_id, "now": self._rt.stamp()})]

    def cancel_invitation(self, merchant_id: str, email: str) -> None:
        self._db.execute(
            "DELETE FROM account_tokens WHERE merchant_id = :merchant_id "
            "AND kind = 'invite' AND email = :e",
            {"merchant_id": merchant_id, "e": email})


class ConnectionRepo:
    """Sealed provider credentials. Encryption happens in `vault`, not here."""

    def __init__(self, db: Database, runtime: Runtime) -> None:
        self._db, self._rt = db, runtime

    def put(self, merchant_id: str, kind: str, sealed: str,
            external_key: str = "") -> None:
        self._db.execute(
            "INSERT INTO connections "
            "(merchant_id, kind, external_key, sealed, updated_at) "
            "VALUES (:merchant_id, :k, :x, :s, :at) "
            "ON CONFLICT (merchant_id, kind) DO UPDATE SET "
            "external_key = :x, sealed = :s, updated_at = :at",
            {"merchant_id": merchant_id, "k": kind, "x": external_key,
             "s": sealed, "at": self._rt.stamp()})

    def get(self, merchant_id: str, kind: str) -> Optional[str]:
        found = self._db.scalar(
            "SELECT sealed FROM connections "
            "WHERE merchant_id = :merchant_id AND kind = :k",
            {"merchant_id": merchant_id, "k": kind})
        return str(found) if found is not None else None

    def all(self, merchant_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._db.all(
            "SELECT kind, sealed, updated_at FROM connections "
            "WHERE merchant_id = :merchant_id ORDER BY kind",
            {"merchant_id": merchant_id})]

    def merchant_for(self, kind: str, external_key: str) -> Optional[str]:
        found = self._db.scalar(
            "SELECT merchant_id FROM connections "
            "WHERE kind = :k AND external_key = :x "
            "/* tenancy-exempt: resolves a signed provider callback to its "
            "   merchant. */", {"k": kind, "x": external_key})
        return str(found) if found is not None else None

    def remove(self, merchant_id: str, kind: str) -> bool:
        return self._db.execute(
            "DELETE FROM connections WHERE merchant_id = :merchant_id "
            "AND kind = :k",
            {"merchant_id": merchant_id, "k": kind}).rowcount > 0


class LinkRepo:
    """Order references and the buyer's own page."""

    def __init__(self, tenant: Tenant) -> None:
        self._t, self._db = tenant, tenant.db

    def add_ref(self, order_id: str, ref: str) -> None:
        if ref:
            self._db.execute(
                "INSERT OR IGNORE INTO order_refs (merchant_id, ref, order_id) "
                "VALUES (:merchant_id, :r, :o)",
                self._t.scope(r=ref.lstrip("#"), o=order_id))

    def order_for(self, ref: str) -> Optional[str]:
        found = self._db.scalar(
            "SELECT order_id FROM order_refs "
            "WHERE merchant_id = :merchant_id AND ref = :r",
            self._t.scope(r=ref.lstrip("#")))
        return str(found) if found is not None else None

    def add_link(self, order_id: str, token: str, expires_at: str) -> None:
        self._db.insert("buyer_links", {
            "token_hash": self._t.runtime.hash_secret(token),
            "merchant_id": self._t.merchant_id, "order_id": order_id,
            "expires_at": expires_at, "created_at": self._t.runtime.stamp()})


def resolve_link(db: Database, runtime: Runtime,
                 token: str) -> Optional[Dict[str, str]]:
    row = db.one(
        "SELECT merchant_id, order_id FROM buyer_links "
        "WHERE token_hash = :h AND expires_at > :now "
        "/* tenancy-exempt: the unguessable token is the only input. */",
        {"h": runtime.hash_secret(token), "now": runtime.stamp()})
    return dict(row) if row is not None else None


class PrivacyRepo:
    """Access and erasure for one buyer."""

    OPEN = ("'received', 'scoring', 'diagnosing', 'deciding', 'acting', "
            "'awaiting_buyer', 'escalated'")

    def __init__(self, tenant: Tenant) -> None:
        self._t, self._db = tenant, tenant.db

    def find(self, phone: str) -> Optional[str]:
        found = self._db.scalar(
            "SELECT id FROM buyers "
            "WHERE merchant_id = :merchant_id AND phone_hash = :h",
            self._t.scope(h=phone_hash(phone, pepper=self._t.runtime.pepper)))
        return str(found) if found is not None else None

    def export(self, buyer_id: str) -> Dict[str, Any]:
        scope = self._t.scope(b=buyer_id)

        def rows(sql: str) -> List[Dict[str, Any]]:
            return [dict(r) for r in self._db.all(sql, scope)]
        return {
            "buyer": rows("SELECT id, phone, email, never_contact, prior_orders, "
                          "prior_rtos, created_at FROM buyers "
                          "WHERE merchant_id = :merchant_id AND id = :b")[0],
            "consent": rows("SELECT channel, granted, source, updated_at "
                            "FROM buyer_consent WHERE merchant_id = :merchant_id "
                            "AND buyer_id = :b"),
            "orders": rows("SELECT id, external_id, value_paise, payment_method, "
                           "state, placed_at FROM orders "
                           "WHERE merchant_id = :merchant_id AND buyer_id = :b"),
            "addresses": rows(
                "SELECT a.order_id, a.revision, a.source, a.raw, a.line1, "
                "a.line2, a.landmark, a.locality, a.city, a.state, a.pincode "
                "FROM order_addresses a JOIN orders o ON o.id = a.order_id "
                "WHERE a.merchant_id = :merchant_id AND o.buyer_id = :b"),
            "messages": rows("SELECT order_id, direction, channel, body, "
                             "created_at FROM messages "
                             "WHERE merchant_id = :merchant_id "
                             "AND buyer_id = :b ORDER BY created_at")}

    def has_open_order(self, buyer_id: str) -> bool:
        return self._db.exists(
            "SELECT 1 FROM orders WHERE merchant_id = :merchant_id "
            "AND buyer_id = :b AND state IN (" + self.OPEN + ")",
            self._t.scope(b=buyer_id))

    def erase(self, buyer_id: str, *, reason: str) -> None:
        """Remove everything that identifies the buyer; keep the arithmetic.

        An opt-out survives as a bare hash. Forgetting it would let the next
        order start messaging someone who asked us to stop.
        """
        scope = self._t.scope(b=buyer_id)
        orders = ("(SELECT id FROM orders WHERE merchant_id = :merchant_id "
                  "AND buyer_id = :b)")
        with self._db.tx():
            row = self._db.one(
                "SELECT phone_hash, never_contact FROM buyers "
                "WHERE merchant_id = :merchant_id AND id = :b", scope)
            if row is None:
                return
            self._db.execute(
                "UPDATE messages SET body = '[erased]' "
                "WHERE merchant_id = :merchant_id AND buyer_id = :b", scope)
            self._db.execute(
                "UPDATE order_addresses SET raw = '[erased]', line1 = '', "
                "line2 = '', landmark = '', locality = '' "
                "WHERE merchant_id = :merchant_id AND order_id IN " + orders,
                scope)
            # An event not yet delivered would carry the address out later.
            self._db.execute(
                "UPDATE webhook_deliveries SET payload_json = '{}', "
                "attempts = 99 WHERE merchant_id = :merchant_id "
                "AND order_id IN " + orders, scope)
            self._db.execute(
                "DELETE FROM buyer_links WHERE merchant_id = :merchant_id "
                "AND order_id IN " + orders, scope)
            self._db.execute(
                "UPDATE buyers SET phone = '', email = '', never_contact = 1, "
                "phone_hash = 'erased:' || id "
                "WHERE merchant_id = :merchant_id AND id = :b", scope)
            digest = str(row["phone_hash"])
            if row["never_contact"] and not digest.startswith("nophone:"):
                now = self._t.runtime.stamp()
                self._db.insert("buyers", {
                    "id": self._t.runtime.new_id("buyer"),
                    "merchant_id": self._t.merchant_id, "phone_hash": digest,
                    "never_contact": 1, "created_at": now, "updated_at": now})
            self._t.audit.append(self._t.merchant_id, "buyer.erased",
                                 {"buyer_id": buyer_id, "reason": reason},
                                 actor="merchant")

    def stale(self, before: str, *, limit: int = 500) -> List[str]:
        return [str(r["id"]) for r in self._db.all(
            "SELECT id FROM buyers WHERE merchant_id = :merchant_id "
            "AND phone_hash NOT LIKE 'erased:%' AND (phone <> '' OR email <> '') "
            "AND COALESCE(last_order_at, created_at) < :before "
            "AND id NOT IN (SELECT buyer_id FROM orders "
            "WHERE merchant_id = :merchant_id AND state IN (" + self.OPEN + ")) "
            "LIMIT :lim", self._t.scope(before=before, lim=limit))]


class BillingRepo:
    def __init__(self, tenant: Tenant) -> None:
        self._t, self._db = tenant, tenant.db

    def get(self) -> Optional[Dict[str, Any]]:
        row = self._db.one("SELECT * FROM billing "
                           "WHERE merchant_id = :merchant_id", self._t.scope())
        return dict(row) if row is not None else None

    def start_trial(self, ends_at: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO billing "
            "(merchant_id, trial_ends_at, updated_at) "
            "VALUES (:merchant_id, :e, :at)",
            self._t.scope(e=ends_at, at=self._t.runtime.stamp()))

    def update(self, subscription_id: str, status: str,
               paid_until: str = "") -> None:
        self._db.execute(
            "UPDATE billing SET subscription_id = :s, status = :st, "
            "paid_until = MAX(paid_until, :p), updated_at = :at "
            "WHERE merchant_id = :merchant_id",
            self._t.scope(s=subscription_id, st=status, p=paid_until,
                          at=self._t.runtime.stamp()))

    def orders_since(self, since: str) -> int:
        return int(self._db.scalar(
            "SELECT COUNT(*) FROM orders WHERE merchant_id = :merchant_id "
            "AND created_at >= :s", self._t.scope(s=since), default=0))


class OpsRepo:
    """Deployment-wide housekeeping. Counts only; never a merchant's content."""

    def __init__(self, db: Database, runtime: Runtime) -> None:
        self._db, self._rt = db, runtime

    def last_run(self, name: str) -> Optional[Dict[str, str]]:
        row = self._db.one("SELECT ran_at, detail FROM job_runs "
                           "WHERE name = :n", {"n": name})
        return dict(row) if row is not None else None

    def mark_run(self, name: str, detail: str = "") -> None:
        self._db.execute(
            "INSERT INTO job_runs (name, ran_at, detail) VALUES (:n, :at, :d) "
            "ON CONFLICT (name) DO UPDATE SET ran_at = :at, detail = :d",
            {"n": name, "at": self._rt.stamp(), "d": detail[:500]})

    def purge(self, *, keys_before: str, deliveries_before: str) -> None:
        now = self._rt.stamp()
        for sql in (
                "DELETE FROM account_sessions WHERE expires_at < :now "
                "/* tenancy-exempt: expiry housekeeping. */",
                "DELETE FROM account_tokens WHERE expires_at < :now "
                "/* tenancy-exempt: expiry housekeeping. */",
                "DELETE FROM buyer_links WHERE expires_at < :now "
                "/* tenancy-exempt: expiry housekeeping. */",
                "DELETE FROM idempotency_keys WHERE created_at < :keys "
                "/* tenancy-exempt: expiry housekeeping. */",
                "DELETE FROM webhook_deliveries WHERE created_at < :deliveries "
                "/* tenancy-exempt: expiry housekeeping. */"):
            wanted = {k: v for k, v in {
                "now": now, "keys": keys_before,
                "deliveries": deliveries_before}.items() if ":" + k in sql}
            self._db.execute(sql, wanted)

    def counts(self, since: str) -> Dict[str, int]:
        def count(sql: str, **params: Any) -> int:
            return int(self._db.scalar(sql, params, default=0))
        return {
            "failed_open": count(
                "SELECT COUNT(*) FROM audit_log WHERE created_at >= :s "
                "AND kind = 'decision.failed_open' "
                "/* tenancy-exempt: a deployment total. */", s=since),
            "orders": count("SELECT COUNT(*) FROM orders "
                            "WHERE created_at >= :s "
                            "/* tenancy-exempt: a deployment total. */", s=since),
            "undeliverable": count(
                "SELECT COUNT(*) FROM webhook_deliveries "
                # `available_at` moves on with each try, so this is "gave up
                # recently" however long the back-off took.
                "WHERE delivered_at IS NULL AND available_at >= :s "
                "AND attempts BETWEEN 8 AND 98 "
                "/* tenancy-exempt: a deployment total. */", s=since),
            "waiting": count("SELECT COUNT(*) FROM orders "
                             "WHERE state IN ('awaiting_buyer', 'escalated') "
                             "/* tenancy-exempt: a deployment total. */"),
            "overdue": count("SELECT COUNT(*) FROM orders "
                             "WHERE held_until IS NOT NULL AND held_until < :s "
                             "/* tenancy-exempt: a deployment total. */",
                             s=since)}


__all__ = ["AccountRepo", "BillingRepo", "ConnectionRepo", "LinkRepo",
           "OpsRepo", "PrivacyRepo", "resolve_link"]
