"""Razorpay Payment Links for prepaid conversion (PRD section 11).

The keys belong to one merchant's Razorpay account, so they are bound to one
PreCourier merchant: no other merchant's order can create a link on it. There
is no fake fallback: without keys, prepaid conversion stays switched off.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import os
import urllib.request
from typing import Any, Callable, Dict, Optional

from . import http
from .domain import ActionKind, Buyer, Order
from .runtime import parse_ts
from .states import Actor, Dispatch, Verdict
from .store.repo import PaymentRepo
from .tenancy import Tenant

log = logging.getLogger("precourier.razorpay")

API = "https://api.razorpay.com/v1/payment_links"


def _post(url: str, body: bytes, headers: Dict[str, str]) -> Dict[str, Any]:
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.load(response)


@dataclasses.dataclass(frozen=True)
class Razorpay:
    merchant_id: str
    key_id: str
    key_secret: str = dataclasses.field(repr=False)
    webhook_secret: str = dataclasses.field(repr=False)
    redirect_url: str = ""          # where the buyer's browser lands, not a webhook
    post: Callable[[str, bytes, Dict[str, str]], Dict[str, Any]] = _post

    def create_link(self, order: Order, buyer: Buyer, *, amount_paise: int,
                    expire_by: str) -> Dict[str, str]:
        body: Dict[str, Any] = {
            "amount": int(amount_paise), "currency": "INR",
            # Part payment is not supported, so it must not be offered.
            "accept_partial": False,
            "reference_id": order.id,
            "description": "Order " + (order.external_id or order.id),
            "expire_by": int(parse_ts(expire_by).timestamp()),
            # The link goes out in our own message, under our consent checks.
            "notify": {"sms": False, "email": False},
            "reminder_enable": False,
        }
        if buyer.phone:
            body["customer"] = {"contact": buyer.phone}
        if self.redirect_url:
            body["callback_url"] = self.redirect_url
            body["callback_method"] = "get"
        token = base64.b64encode(
            ("%s:%s" % (self.key_id, self.key_secret)).encode()).decode()
        found = self.post(API, json.dumps(body).encode(), {
            "Authorization": "Basic " + token,
            "Content-Type": "application/json"})
        return {"id": str(found["id"]), "url": str(found["short_url"])}


    def payment_for(self, link_id: str) -> str:
        """The payment made on a link, when the webhook did not name it."""
        found = http.call("GET", "%s/%s" % (API, link_id), None, {
            "Authorization": http.basic(self.key_id, self.key_secret)})
        for payment in found.get("payments") or []:
            if payment.get("status") == "captured":
                return str(payment["payment_id"])
        return ""

    def refund(self, payment_id: str, order_id: str) -> str:
        """Refund in full. Razorpay refuses a second full refund."""
        found = http.call(
            "POST", "https://api.razorpay.com/v1/payments/%s/refund" % payment_id,
            {"notes": {"order_id": order_id}},
            {"Authorization": http.basic(self.key_id, self.key_secret)})
        return str(found.get("id", ""))


def from_env() -> Optional[Razorpay]:
    names = ("RAZORPAY_MERCHANT_ID", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET",
             "RAZORPAY_WEBHOOK_SECRET")
    values = [os.environ.get(n, "") for n in names]
    if not any(values):
        return None
    if not all(values):
        raise RuntimeError("Razorpay needs all of: " + ", ".join(names))
    return Razorpay(*values, redirect_url=os.environ.get(
        "RAZORPAY_REDIRECT_URL", ""))


class PaymentActor(Actor):
    """Creates the link for a prepaid offer, then hands on to the message channel."""

    def __init__(self, inner: Actor, provider: Razorpay) -> None:
        self._inner, self._provider = inner, provider

    @property
    def available(self) -> bool:                  # type: ignore[override]
        return self._inner.available

    def perform(self, tenant: Tenant, order: Order, buyer: Buyer,
                verdict: Verdict) -> Dispatch:
        if verdict.action is ActionKind.PREPAID_CONVERSION:
            hold = verdict.hold_minutes or tenant.config.reply_window_hours * 60
            # Razorpay refuses an expiry under 15 minutes away.
            expires = tenant.runtime.clock.plus_minutes(max(hold, 16))
            amount = order.value_paise - verdict.incentive_paise
            try:
                if tenant.merchant_id != self._provider.merchant_id:
                    raise ValueError("no payment account for this merchant")
                link = self._provider.create_link(
                    order, buyer, amount_paise=amount, expire_by=expires)
            except Exception as exc:              # noqa: BLE001
                log.warning("payment link failed: %s", type(exc).__name__)
                return Dispatch(sent=False,
                                channel=tenant.config.default_channel,
                                blocked_reason="payment_error",
                                detail="could not create a payment link")
            PaymentRepo(tenant).add(link["id"], order.id, amount, link["url"])
            verdict = dataclasses.replace(verdict, payment_url=link["url"])
        return self._inner.perform(tenant, order, buyer, verdict)
