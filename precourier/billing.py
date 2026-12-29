"""Charging merchants, through Razorpay Subscriptions. Off unless configured.

An unpaid store is moved to shadow mode: PreCourier stops acting, and every
parcel still ships. It never holds a merchant's orders over a bill.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
from typing import Any, Callable, Dict, Optional

from . import http
from .runtime import UTC, format_ts, parse_ts
from .store.accounts import BillingRepo
from .tenancy import Tenant
from .webhooks import verify_payload

_GRACE_DAYS = 3


@dataclasses.dataclass(frozen=True)
class Billing:
    key_id: str
    key_secret: str = dataclasses.field(repr=False)
    webhook_secret: str = dataclasses.field(repr=False)
    plan_id: str
    #: What the plan costs, as shown to customers. Must match the Razorpay plan.
    price_text: str
    trial_days: int = 14
    call: Callable[..., Dict[str, Any]] = http.call

    def begin(self, tenant: Tenant) -> None:
        BillingRepo(tenant).start_trial(
            tenant.runtime.clock.plus_hours(24 * self.trial_days))

    def status(self, tenant: Tenant) -> Dict[str, Any]:
        self.begin(tenant)
        row = BillingRepo(tenant).get()
        assert row is not None
        now = tenant.runtime.clock.now()
        in_trial = parse_ts(row["trial_ends_at"]) > now
        paid = bool(row["paid_until"]) and parse_ts(
            row["paid_until"]) + datetime.timedelta(days=_GRACE_DAYS) > now
        return {"active": in_trial or paid, "in_trial": in_trial and not paid,
                "trial_ends_at": row["trial_ends_at"], "status": row["status"],
                "paid_until": row["paid_until"], "price": self.price_text}

    def subscribe(self, tenant: Tenant) -> str:
        """A Razorpay page where the merchant authorises the subscription."""
        self.begin(tenant)
        found = self.call(
            "POST", "https://api.razorpay.com/v1/subscriptions",
            {"plan_id": self.plan_id, "total_count": 120, "quantity": 1,
             "customer_notify": 1, "notes": {"merchant_id": tenant.merchant_id}},
            {"Authorization": http.basic(self.key_id, self.key_secret)})
        BillingRepo(tenant).update(str(found["id"]), "created")
        return str(found["short_url"])

    def read_event(self, body: bytes, signature: str) -> Optional[Dict[str, str]]:
        if not signature or not verify_payload(self.webhook_secret, body,
                                               signature):
            raise PermissionError("bad signature")
        event = json.loads(body)
        if not str(event["event"]).startswith("subscription."):
            return None
        entity = event["payload"]["subscription"]["entity"]
        notes = entity.get("notes")
        merchant = notes.get("merchant_id") if isinstance(notes, dict) else None
        if not merchant:
            return None
        # `current_end` is only paid for once a charge has gone through.
        end = entity.get("current_end") if event["event"] in (
            "subscription.charged",) else None
        return {"merchant_id": str(merchant), "id": str(entity["id"]),
                "status": str(entity["status"]),
                "paid_until": format_ts(datetime.datetime.fromtimestamp(
                    int(end), tz=UTC)) if end else ""}


def from_env() -> Optional[Billing]:
    names = ("BILLING_KEY_ID", "BILLING_KEY_SECRET", "BILLING_WEBHOOK_SECRET",
             "BILLING_PLAN_ID", "BILLING_PRICE_TEXT")
    values = [os.environ.get(n, "") for n in names]
    if not any(values):
        return None
    if not all(values):
        raise RuntimeError("billing needs all of: " + ", ".join(names))
    return Billing(*values, trial_days=int(
        os.environ.get("BILLING_TRIAL_DAYS", "14")))
