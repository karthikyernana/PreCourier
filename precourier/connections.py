"""Each merchant's own provider accounts, and the adapters built from them."""

from __future__ import annotations

import copy
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import razorpay, sms, states, stores, storesync, whatsapp
from .delivery import check_url
from .domain import Buyer, Channel, Order
from .mailer import Mailer
from .states import Dispatch, Verdict
from .store.accounts import ConnectionRepo
from .store.repo import WebhookRepo
from .tenancy import Tenant
from .vault import Vault, VaultError

log = logging.getLogger("precourier.connections")

#: kind -> (required, optional) settings. Anything not listed is refused.
KINDS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "shopify": (("shop", "access_token", "webhook_secret"),
                ("checkout_consent",)),
    "woocommerce": (("url", "consumer_key", "consumer_secret", "webhook_secret"),
                    ("checkout_consent",)),
    "whatsapp": (("phone_number_id", "token", "app_secret", "verify_token"),
                 ("address_template", "contact_template", "payment_template",
                  "language")),
    "sms": (("auth_key",),
            ("address_template", "contact_template", "payment_template")),
    "razorpay": (("key_id", "key_secret", "webhook_secret"), ("redirect_url",)),
    "courier": (("webhook_token",), ()),
}
SECRET = {"token", "app_secret", "verify_token", "auth_key", "key_secret",
          "webhook_secret", "access_token", "refresh_token", "consumer_key",
          "consumer_secret", "webhook_token"}


class Breaker:
    """Stops calling a provider that keeps failing, so that its outage costs
    each order nothing rather than a timeout."""

    LIMIT, PAUSE = 5, 60

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Dict[str, Tuple[int, float]] = {}

    def allows(self, name: str) -> bool:
        failures, since = self._state.get(name, (0, 0.0))
        return failures < self.LIMIT or time.monotonic() - since > self.PAUSE

    def record(self, name: str, ok: bool) -> None:
        with self._lock:
            failures = 0 if ok else self._state.get(name, (0, 0.0))[0] + 1
            self._state[name] = (failures, time.monotonic())

    def open(self) -> List[str]:
        return sorted(n for n in list(self._state) if not self.allows(n))


class _Guarded(states.Actor):
    def __init__(self, inner: states.Actor, breaker: Breaker, name: str) -> None:
        self._inner, self._breaker, self._name = inner, breaker, name

    def perform(self, tenant: Tenant, order: Order, buyer: Buyer,
                verdict: Verdict) -> Dispatch:
        if not self._breaker.allows(self._name):
            return Dispatch(sent=False, channel=tenant.config.default_channel,
                            blocked_reason="channel_error",
                            detail="the message provider is failing")
        found = self._inner.perform(tenant, order, buyer, verdict)
        if found.sent or found.blocked_reason in ("channel_error",
                                                  "payment_error"):
            self._breaker.record(self._name, found.sent)
        return found


class Connections:
    def __init__(self, repo: ConnectionRepo, vault: Vault, *,
                 mailer: Optional[Mailer] = None, public_url: str = "") -> None:
        self._repo, self._vault = repo, vault
        self._mailer, self.public_url = mailer, public_url
        self.breaker = Breaker()

    # ---- storing

    def save(self, tenant: Tenant, kind: str, given: Dict[str, Any]) -> None:
        required, optional = KINDS[kind]
        unknown = set(given) - set(required) - set(optional)
        if unknown:
            raise ValueError("unknown setting: " + ", ".join(sorted(unknown)))
        # A blank secret keeps the saved one: the page never shows it again.
        settings = self.get(tenant.merchant_id, kind) or {}
        for name, value in given.items():
            text = value if isinstance(value, bool) else str(value).strip()
            if text != "" or name not in SECRET:
                settings[name] = text
        missing = [n for n in required if not settings.get(n)]
        if missing:
            raise ValueError("still needed: " + ", ".join(missing))
        external = ""
        if kind == "shopify":
            settings["shop"] = external = storesync.clean_shop(settings["shop"])
            if given.get("access_token"):
                # A pasted token replaces one that came from signing in.
                settings.pop("refresh_token", None)
                settings.pop("expires_at", None)
        elif kind == "woocommerce":
            check_url(settings["url"])
        self.store(tenant.merchant_id, kind, settings, external)
        if kind in stores.PLATFORMS:
            self.subscribe(tenant, kind)
        tenant.audit.append(tenant.merchant_id, "connection.saved",
                            {"kind": kind}, actor="merchant")

    def store(self, merchant_id: str, kind: str, settings: Dict[str, Any],
              external: str = "") -> None:
        if external:
            owner = self._repo.merchant_for(kind, external)
            if owner not in (None, merchant_id):
                raise ValueError("that shop is connected to another account")
        self._repo.put(merchant_id, kind, self._vault.seal_json(settings),
                       external)

    @staticmethod
    def subscribe(tenant: Tenant, kind: str) -> None:
        """Send this store its own decisions through the webhook queue, which
        already logs, retries and replays."""
        hooks = WebhookRepo(tenant)
        if ("store:" + kind) not in {e["url"] for e in hooks.endpoints()}:
            hooks.add("store:" + kind, "internal")

    def remove(self, tenant: Tenant, kind: str) -> bool:
        hooks = WebhookRepo(tenant)
        for endpoint in hooks.endpoints():
            if endpoint["url"] == "store:" + kind:
                hooks.remove(endpoint["id"])
        removed = self._repo.remove(tenant.merchant_id, kind)
        if removed:
            tenant.audit.append(tenant.merchant_id, "connection.removed",
                                {"kind": kind}, actor="merchant")
        return removed

    def get(self, merchant_id: str, kind: str) -> Optional[Dict[str, Any]]:
        sealed = self._repo.get(merchant_id, kind)
        return self._open(sealed) if sealed is not None else None

    def _open(self, sealed: str) -> Optional[Dict[str, Any]]:
        try:
            return self._vault.open_json(sealed)
        except VaultError:
            # Treated as not connected, so orders keep being decided.
            log.error("a saved connection cannot be read: was "
                      "PRECOURIER_ENCRYPTION_KEY changed?")
            return None

    def merchant_for_shop(self, shop: str) -> Optional[str]:
        return self._repo.merchant_for("shopify", shop)

    def listing(self, merchant_id: str) -> List[Dict[str, Any]]:
        """What the settings page shows: secrets as "saved", never as text."""
        saved = {r["kind"]: r for r in self._repo.all(merchant_id)}
        found = []
        for kind, (required, optional) in KINDS.items():
            row = saved.get(kind)
            settings = (self._open(row["sealed"]) if row else None) or {}
            found.append({
                "kind": kind, "connected": bool(settings),
                "updated_at": row["updated_at"] if row else None,
                "fields": [{
                    "name": n, "required": n in required, "secret": n in SECRET,
                    "saved": bool(settings.get(n)),
                    "value": "" if n in SECRET else settings.get(n, "")}
                    for n in required + optional]})
        return found

    # ---- using

    def messenger(self, tenant: Tenant) -> Optional[states.Actor]:
        channel = tenant.config.default_channel
        actor: Optional[states.Actor] = None
        if channel is Channel.WHATSAPP:
            provider = self.whatsapp(tenant.merchant_id)
            actor = whatsapp.WhatsAppActor(provider) if provider else None
        elif channel is Channel.SMS and self.public_url:
            settings = self.get(tenant.merchant_id, "sms")
            actor = (sms.SmsActor(sms.Msg91(**settings), self.public_url)
                     if settings else None)
        elif channel is Channel.EMAIL and self.public_url and self._mailer:
            actor = sms.EmailActor(self._mailer, self.public_url)
        if actor is None:
            return None
        return _Guarded(actor, self.breaker,
                        "%s:%s" % (tenant.merchant_id, channel.value))

    def whatsapp(self, merchant_id: str) -> Optional[whatsapp.WhatsApp]:
        settings = self.get(merchant_id, "whatsapp")
        if settings is None:
            return None
        return whatsapp.WhatsApp(merchant_id, **{
            k: v for k, v in settings.items() if v})

    def payments(self, merchant_id: str) -> Optional[razorpay.Razorpay]:
        settings = self.get(merchant_id, "razorpay")
        return (razorpay.Razorpay(merchant_id, **settings)
                if settings is not None else None)

    def shop(self, merchant_id: str, platform: str) -> Optional[stores.Store]:
        settings = self.get(merchant_id, platform)
        if settings is None:
            return None
        return stores.Store(platform, merchant_id, settings["webhook_secret"],
                            bool(settings.get("checkout_consent")))

    def push(self, tenant: Tenant, platform: str, order_id: str) -> None:
        settings = self.get(tenant.merchant_id, platform)
        if settings is None:
            return
        client: Any
        if platform == "shopify":
            client = storesync.Shopify(
                settings, now=tenant.runtime.clock.now().timestamp(),
                save=lambda s: self.store(tenant.merchant_id, platform, s,
                                          s["shop"]),
                app_key=os.environ.get("SHOPIFY_APP_KEY", ""),
                app_secret=os.environ.get("SHOPIFY_APP_SECRET", ""))
        else:
            client = storesync.WooCommerce(settings)
        storesync.push(tenant, platform, client, order_id)


def service_parts(connections: Optional[Connections], tenant: Tenant,
                  decider: Any, actor: states.Actor
                  ) -> Tuple[Any, states.Actor]:
    """The decider and actor for this merchant, given what they connected."""
    if connections is None:
        return decider, actor
    actor = connections.messenger(tenant) or actor
    provider = connections.payments(tenant.merchant_id)
    if provider is not None:
        actor = razorpay.PaymentActor(actor, provider)
        if isinstance(decider, states.RuleDecider):
            decider = copy.copy(decider)
            decider._payments = True
    return decider, actor


__all__ = ["Connections", "KINDS", "service_parts"]
