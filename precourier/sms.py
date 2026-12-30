"""SMS through MSG91, and email: two channels whose replies come back through a
page rather than a message.

An Indian SMS must match a DLT-registered template, and most senders cannot
receive replies. So both carry a link to the buyer's own page (`/b/...`).
"""

from __future__ import annotations

import dataclasses
import logging
import secrets
from typing import Any, Callable, Dict

from . import http
from .domain import ActionKind, Buyer, Channel, Order
from .mailer import Mailer
from .states import Actor, Dispatch, Verdict
from .store.accounts import LinkRepo
from .tenancy import Tenant
from .whatsapp import recipient

log = logging.getLogger("precourier.sms")


def buyer_link(tenant: Tenant, order: Order, public_url: str) -> str:
    """A short, unguessable link to this order's page. Only its hash is kept."""
    token = secrets.token_urlsafe(12)
    LinkRepo(tenant).add_link(order.id, token,
                              tenant.runtime.clock.plus_hours(24 * 7))
    return "%s/b/%s" % (public_url.rstrip("/"), token)


_EMAIL_TEXT = {
    ActionKind.ADDRESS_REPAIR:
        "Before we send order %s, please check your delivery address. Your "
        "flat or house number and a landmark help the courier find you.\n\n"
        "ऑर्डर भेजने से पहले कृपया अपना पता जाँच लें।",
    ActionKind.CONTACT_VERIFY:
        "Before we send order %s, please confirm that you want it and that "
        "your phone number is right.\n\n"
        "ऑर्डर भेजने से पहले कृपया पुष्टि करें।",
    ActionKind.PREPAID_CONVERSION:
        "You can pay for order %s online instead of in cash. Cash on delivery "
        "is still fine.\n\n"
        "आप चाहें तो ऑनलाइन भुगतान कर सकते हैं। कैश ऑन डिलीवरी भी उपलब्ध है।",
}


def _blocked(channel: Channel, reason: str, detail: str) -> Dispatch:
    return Dispatch(sent=False, channel=channel, blocked_reason=reason,
                    detail=detail)


@dataclasses.dataclass(frozen=True)
class Msg91:
    auth_key: str = dataclasses.field(repr=False)
    #: MSG91 template ids. The text must use ##ref## and ##link##.
    address_template: str = ""
    contact_template: str = ""
    payment_template: str = ""
    call: Callable[..., Dict[str, Any]] = http.call

    def template_for(self, action: ActionKind) -> str:
        return {ActionKind.ADDRESS_REPAIR: self.address_template,
                ActionKind.CONTACT_VERIFY: self.contact_template,
                ActionKind.PREPAID_CONVERSION: self.payment_template
                }.get(action, "")

    def send(self, to: str, template: str, ref: str, link: str) -> str:
        found = self.call(
            "POST", "https://control.msg91.com/api/v5/flow",
            {"template_id": template, "short_url": "0",
             "recipients": [{"mobiles": to, "ref": ref, "link": link}]},
            {"authkey": self.auth_key})
        # MSG91 can answer 200 with an error inside.
        if str(found.get("type", "success")).lower() != "success":
            raise ValueError("MSG91 refused the message")
        return str(found.get("message") or found.get("request_id") or "")


class SmsActor(Actor):
    def __init__(self, provider: Msg91, public_url: str) -> None:
        self._provider, self._url = provider, public_url

    def perform(self, tenant: Tenant, order: Order, buyer: Buyer,
                verdict: Verdict) -> Dispatch:
        template = self._provider.template_for(verdict.action)
        if not template or not buyer.phone:
            return _blocked(Channel.SMS, "no_channel",
                            "SMS is not set up for this message")
        link = buyer_link(tenant, order, self._url)
        try:
            ref = self._provider.send(recipient(buyer.phone), template,
                                      order.external_id or order.id[-8:], link)
        except Exception as exc:                  # noqa: BLE001
            log.warning("sms send failed: %s", type(exc).__name__)
            return _blocked(Channel.SMS, "channel_error", "SMS send failed")
        # The link opens the buyer's page, so it is not kept in the record.
        return Dispatch(sent=True, channel=Channel.SMS, detail="sent by SMS",
                        template_id=template, provider_ref=ref,
                        body="SMS template %s" % template)


class EmailActor(Actor):
    def __init__(self, mailer: Mailer, public_url: str) -> None:
        self._mailer, self._url = mailer, public_url

    def perform(self, tenant: Tenant, order: Order, buyer: Buyer,
                verdict: Verdict) -> Dispatch:
        if not buyer.email:
            return _blocked(Channel.EMAIL, "no_channel",
                            "this buyer has no email address")
        text = _EMAIL_TEXT.get(verdict.action, _EMAIL_TEXT[
            ActionKind.CONTACT_VERIFY]) % (order.external_id or order.id)
        link = buyer_link(tenant, order, self._url)
        try:
            self._mailer.send(
                buyer.email, "About your order %s" % (order.external_id or ""),
                "%s\n\nAnswer here / यहाँ जवाब दें: %s\n" % (text, link),
                sender_name=tenant.name)
        except Exception as exc:                  # noqa: BLE001
            log.warning("email send failed: %s", type(exc).__name__)
            return _blocked(Channel.EMAIL, "channel_error", "email send failed")
        return Dispatch(sent=True, channel=Channel.EMAIL, detail="sent by email",
                        body=text)
