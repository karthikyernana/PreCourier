"""Run a working demo: `python -m precourier.demo`.

Creates a throwaway merchant with the simulated message channel and serves the
shop at /shop and the console at /console.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import urllib.request

from . import razorpay, states
from .api import create_app
from .carrier import SimulatedCarrier
from .config import kolam_config
from .domain import Mode
from .runtime import Runtime
from .store.db import Database
from .telegram import TelegramActor
from .tenancy import issue_api_key, provision_merchant

log = logging.getLogger("precourier.demo")


def build(path: str, actor: states.Actor = None):
    db = Database.connect(path)
    runtime = Runtime.live(pepper="demo-only")
    # Quiet hours off, or an evening demo sends nothing.
    config = kolam_config(merchant_id="demo").replace(
        mode=Mode.GATEWAY, quiet_hours_start=0, quiet_hours_end=0,
        max_messages_per_buyer_24h=50,
        prepaid_enabled=razorpay.from_env() is not None)
    tenant = provision_merchant(db, runtime, "Demo shop", merchant_id="demo",
                                config=config)
    key, _ = issue_api_key(tenant, label="demo")
    app = create_app(
        db=db, runtime=runtime, actor=actor or states.SimulatedActor(),
        decider=states.RuleDecider(carrier=SimulatedCarrier(),
                                   payments=razorpay.from_env() is not None),
        synthetic=True)
    return app, key


def _relay(actor: TelegramActor, key: str) -> None:
    """Feed Telegram replies into the same endpoint every channel uses."""
    while True:
        time.sleep(3)
        try:
            for text in actor.replies():
                if actor.last_order_id is None:
                    continue
                request = urllib.request.Request(
                    "http://127.0.0.1:8000/v1/orders/%s/messages/inbound"
                    % actor.last_order_id,
                    data=json.dumps({"channel": "telegram",
                                     "body": text}).encode(),
                    headers={"Authorization": "Bearer " + key,
                             "Content-Type": "application/json"})
                urllib.request.urlopen(request, timeout=10).close()
        except Exception as exc:                  # noqa: BLE001
            log.warning("telegram relay: %s", type(exc).__name__)


def main() -> int:
    import uvicorn
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    actor = TelegramActor(token, chat) if token and chat else None
    with tempfile.TemporaryDirectory() as directory:
        app, key = build(os.path.join(directory, "demo.db"), actor)
        if actor is not None:
            threading.Thread(target=_relay, args=(actor, key),
                             daemon=True).start()
        print("\nDemo API key: %s\nShop:    http://127.0.0.1:8000/shop\n"
              "Console: http://127.0.0.1:8000/console\nMessages: %s\n"
              % (key, "Telegram" if actor else "simulated"), flush=True)
        uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
