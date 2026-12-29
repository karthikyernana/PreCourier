"""WhatsApp Cloud API channel.

Outside a 24-hour window WhatsApp only allows pre-approved templates, so this
sends templates and nothing else. One business number belongs to one merchant.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from .domain import ActionKind, Buyer, Channel, Order
from .states import Actor, Dispatch, Verdict, _simulated_message
from .tenancy import Tenant

log = logging.getLogger("precourier.whatsapp")


def _post(url: str, body: bytes, headers: Dict[str, str]) -> Dict[str, Any]:
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.load(response)


def recipient(phone: str) -> str:
    """Country code and number, digits only. A bare 10-digit number is Indian."""
    digits = "".join(c for c in phone if c.isdigit()).lstrip("0")
    return "91" + digits if len(digits) == 10 else digits


@dataclasses.dataclass(frozen=True)
class WhatsApp:
    merchant_id: str
    phone_number_id: str
    token: str = dataclasses.field(repr=False)
    app_secret: str = dataclasses.field(repr=False)
    verify_token: str = dataclasses.field(repr=False)
    #: Approved template names. An action without one is not sent.
    address_template: str = "address_repair"
    contact_template: str = ""
    payment_template: str = ""
    language: str = "en"
    api_version: str = "v25.0"
    post: Callable[[str, bytes, Dict[str, str]], Dict[str, Any]] = _post

    def template_for(self, action: ActionKind) -> str:
        return {ActionKind.ADDRESS_REPAIR: self.address_template,
                ActionKind.CONTACT_VERIFY: self.contact_template,
                ActionKind.PREPAID_CONVERSION: self.payment_template
                }.get(action, "")

    def send_text(self, to: str, text: str) -> str:
        """Free text: WhatsApp allows it for 24 hours after the buyer writes."""
        found = self.post(
            "https://graph.facebook.com/%s/%s/messages"
            % (self.api_version, self.phone_number_id),
            json.dumps({"messaging_product": "whatsapp", "to": to,
                        "type": "text", "text": {"body": text}}).encode(),
            {"Authorization": "Bearer " + self.token,
             "Content-Type": "application/json"})
        return str(found["messages"][0]["id"])

    def send(self, to: str, template: str, parameters: List[str]) -> str:
        url = "https://graph.facebook.com/%s/%s/messages" % (
            self.api_version, self.phone_number_id)
        body = {
            "messaging_product": "whatsapp", "to": to, "type": "template",
            "template": {"name": template,
                         "language": {"code": self.language},
                         "components": [{"type": "body", "parameters": [
                             {"type": "text", "text": p}
                             for p in parameters]}]}}
        found = self.post(url, json.dumps(body).encode(), {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json"})
        return str(found["messages"][0]["id"])


class WhatsAppActor(Actor):
    def __init__(self, provider: WhatsApp) -> None:
        self._provider = provider

    def perform(self, tenant: Tenant, order: Order, buyer: Buyer,
                verdict: Verdict) -> Dispatch:
        def blocked(reason: str, detail: str) -> Dispatch:
            return Dispatch(sent=False, channel=Channel.WHATSAPP,
                            blocked_reason=reason, detail=detail)

        provider = self._provider
        template = provider.template_for(verdict.action)
        # Consent is checked against `default_channel`, so sending on WhatsApp
        # while it names another channel would use the wrong consent.
        if (tenant.merchant_id != provider.merchant_id
                or tenant.config.default_channel is not Channel.WHATSAPP
                or not template or not buyer.phone):
            return blocked("no_channel", "WhatsApp is not set up for this order")
        parameters = [order.external_id or order.id]
        if verdict.action is ActionKind.PREPAID_CONVERSION:
            parameters.append(verdict.payment_url)
        try:
            message_id = provider.send(recipient(buyer.phone), template,
                                       parameters)
        except Exception as exc:                  # noqa: BLE001
            log.warning("whatsapp send failed: %s", type(exc).__name__)
            return blocked("channel_error", "WhatsApp send failed")
        return Dispatch(
            sent=True, channel=Channel.WHATSAPP, detail="sent by WhatsApp",
            message_id=message_id, template_id=template,
            body=_simulated_message(order, verdict).replace(
                "PreCourier simulated message",
                "WhatsApp template %s" % template))


def inbound_texts(event: Dict[str, Any], phone_number_id: str
                  ) -> List[Tuple[str, str, str]]:
    """`(message_id, sender, text)` for this business number only."""
    found = []
    for entry in event.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if value.get("metadata", {}).get("phone_number_id") != phone_number_id:
                continue
            for message in value.get("messages", []):
                text = (message.get("text", {}).get("body")
                        or message.get("button", {}).get("text"))
                if text and message.get("id") and message.get("from"):
                    found.append((str(message["id"]), str(message["from"]),
                                  str(text)))
    return found


def from_env() -> Optional[WhatsApp]:
    required = ("WHATSAPP_MERCHANT_ID", "WHATSAPP_PHONE_NUMBER_ID",
                "WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET",
                "WHATSAPP_VERIFY_TOKEN")
    values = [os.environ.get(n, "") for n in required]
    if not any(values):
        return None
    if not all(values):
        raise RuntimeError("WhatsApp needs all of: " + ", ".join(required))
    optional = {
        "address_template": "WHATSAPP_TEMPLATE_ADDRESS",
        "contact_template": "WHATSAPP_TEMPLATE_CONTACT",
        "payment_template": "WHATSAPP_TEMPLATE_PAYMENT",
        "language": "WHATSAPP_TEMPLATE_LANGUAGE"}
    return WhatsApp(*values, **{k: os.environ[v] for k, v in optional.items()
                                if os.environ.get(v)})
