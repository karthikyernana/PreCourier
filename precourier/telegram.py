"""A real phone for demonstrations, through the Telegram Bot API (PRD section 11).

A bot cannot message a phone number: the recipient must first message the bot.
So this sends every demo message to one chat, `TELEGRAM_CHAT_ID`, and applies
that chat's replies to the order most recently messaged. It is a demo channel,
not a way to reach real buyers.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from .domain import Buyer, Channel, Order
from .states import Actor, Dispatch, Verdict, _simulated_message
from .tenancy import Tenant

log = logging.getLogger("precourier.telegram")


def bot_call(token: str, method: str, payload: Dict[str, Any]) -> Any:
    request = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (token, method),
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=8) as response:
        body = json.load(response)
    if not body.get("ok"):
        raise RuntimeError("telegram refused %s" % method)
    return body["result"]


class TelegramActor(Actor):
    def __init__(self, token: str, chat_id: str,
                 call: Callable[[str, str, Dict[str, Any]], Any] = bot_call
                 ) -> None:
        self._token, self._chat_id, self._call = token, str(chat_id), call
        self._offset = 0
        self.last_order_id: Optional[str] = None

    def perform(self, tenant: Tenant, order: Order, buyer: Buyer,
                verdict: Verdict) -> Dispatch:
        text = _simulated_message(order, verdict).replace(
            "PreCourier simulated message", "PreCourier demo")
        try:
            sent = self._call(self._token, "sendMessage",
                              {"chat_id": self._chat_id, "text": text})
        except Exception as exc:                  # noqa: BLE001
            # The URL holds the token, so log the type only.
            log.warning("telegram send failed: %s", type(exc).__name__)
            return Dispatch(sent=False, channel=Channel.TELEGRAM,
                            blocked_reason="channel_error",
                            detail="telegram send failed")
        self.last_order_id = order.id
        return Dispatch(sent=True, channel=Channel.TELEGRAM,
                        detail="sent by telegram",
                        message_id=str(sent.get("message_id", "")),
                        body=text, template_id="address_repair_v1")

    def replies(self) -> List[str]:
        """New texts from the configured chat. Other chats are ignored."""
        updates = self._call(self._token, "getUpdates",
                             {"offset": self._offset, "timeout": 0})
        texts = []
        for update in updates:
            self._offset = int(update["update_id"]) + 1
            message = update.get("message") or {}
            if (str(message.get("chat", {}).get("id")) == self._chat_id
                    and message.get("text")):
                texts.append(str(message["text"]))
        return texts


def main(call: Callable[[str, str, Dict[str, Any]], Any] = bot_call) -> int:
    """Print the chat ids that have messaged the bot: `python -m precourier.telegram`."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Set TELEGRAM_BOT_TOKEN first.")
        return 1
    try:
        updates = call(token, "getUpdates", {"timeout": 0})
    except Exception as exc:                      # noqa: BLE001
        # The URL holds the token, so print the type only.
        print("Telegram call failed (%s). Check the token and your connection."
              % type(exc).__name__)
        return 1
    chats = {}
    for update in updates:
        chat = (update.get("message") or {}).get("chat") or {}
        if "id" in chat:
            chats[chat["id"]] = chat.get("first_name") or chat.get("title") or ""
    if not chats:
        print("No messages yet. Send your bot any message, then run this again.")
        return 1
    for chat_id, name in chats.items():
        print("TELEGRAM_CHAT_ID=%s  (%s)" % (chat_id, name))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
