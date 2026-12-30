"""The model, learning, webhooks, extraction and demo, end to end."""

import hashlib
import hmac
import json
import random

from fastapi.testclient import TestClient

from precourier import delivery, ml, states
from precourier.demo import build
from precourier.extract import by_rules
from precourier.store.repo import ModelRepo

from .test_bug_regressions import _app, _order, _reply


def _examples(n=600):
    rng = random.Random(1)
    rows = []
    for _ in range(n):
        risky = rng.random() < 0.5
        payload = {"address_token_count": rng.randint(1, 12),
                   "has_house_number": not risky, "pincode_tier": "metro"}
        rows.append((payload, 500_000, int(rng.random() < (0.6 if risky else 0.1))))
    return rows


def test_training_beats_an_uninformative_rule_and_is_reproducible():
    first, second = ml.train(_examples()), ml.train(_examples())
    assert first == second
    assert first["winner"] != "rule"
    metrics = first["metrics"]
    assert metrics[first["winner"]]["brier_ppm"] < metrics["rule"]["brier_ppm"]
    assert metrics["rule"]["auc_ppm"] == 500_000          # ties share credit


def test_a_promoted_model_scores_live_orders_and_rolls_back():
    tenant, client = _app()
    result = ml.train(_examples())
    version = ModelRepo(tenant).register(result, promote=True)
    order_id = _order(client).json()["order_id"]
    scores = client.get("/v1/orders/%s" % order_id).json()["risk_scores"]
    assert scores[0]["model_version"] == version
    assert client.post("/v1/models/rollback").status_code == 200
    assert client.get("/v1/models").json()["fallback"] == "rule-v1"
    assert client.post("/v1/models/train").status_code == 409


def test_a_free_text_reply_repairs_the_address():
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    result = _reply(client, order_id, "Flat 402, Ashirvad Residency").json()
    assert result["release"] is True
    order = client.get("/v1/orders/%s" % order_id).json()
    assert "Flat 402" in order["address"]["text"]
    assert order["address"]["city"] == "Bangalore"


def test_extraction_proposes_nothing_from_chatter():
    assert by_rules("who is this?") is None


def test_webhooks_are_signed_retried_and_logged(monkeypatch):
    monkeypatch.setenv("PRECOURIER_ALLOW_LOCAL_WEBHOOKS", "1")
    tenant, client = _app()
    secret = client.post("/v1/webhooks",
                         json={"url": "http://127.0.0.1:9/h"}).json()["secret"]
    _order(client)
    seen = []

    def post(url, body, headers):
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        assert headers["X-PreCourier-Signature"] == "sha256=" + expected
        seen.append(json.loads(body)["event"])
        return 500 if len(seen) == 1 else 200

    first = delivery.deliver(tenant, post=post)
    assert "decision.made" in seen
    assert delivery.deliver(tenant, post=post) == 0        # backing off
    tenant.runtime.clock.advance(minutes=2)
    assert delivery.deliver(tenant, post=post) == 1        # the one retry
    assert first == len(seen) - 2
    assert delivery.deliver(tenant, post=post) == 0


def test_a_private_webhook_url_is_refused():
    _, client = _app()
    for url in ("http://example.com/h", "https://127.0.0.1/h",
                "https://169.254.169.254/h"):
        assert client.post("/v1/webhooks", json={"url": url}).status_code == 422


def test_the_demo_serves_a_working_shop(tmp_path):
    app, key = build(str(tmp_path / "demo.db"))
    client = TestClient(app)
    assert "Place COD order" in client.get("/shop").text
    client.headers["Authorization"] = "Bearer " + key
    assert _order(client).json()["state"] == "awaiting_buyer"


def test_the_simulated_carrier_makes_not_serviceable_diagnosable():
    from precourier.carrier import SimulatedCarrier
    from precourier.domain import Address

    carrier = SimulatedCarrier(blocked={"560001"})
    address = Address(raw="12 MG Road", pincode="560001")
    assert not carrier.check_serviceability(address,
                                            payment_method="cod").serviceable


def test_telegram_sends_reads_one_chat_and_fails_closed(tmp_path):
    from precourier.telegram import TelegramActor

    calls = []

    def call(token, method, payload):
        calls.append(method)
        if method == "sendMessage":
            return {"message_id": 7}
        return [{"update_id": 1, "message": {"chat": {"id": 99}, "text": "no"}},
                {"update_id": 2, "message": {"chat": {"id": 5}, "text": "YES"}}]

    actor = TelegramActor("t", "5", call=call)
    app, key = build(str(tmp_path / "t.db"), actor)
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + key
    order = _order(client).json()
    assert order["state"] == "awaiting_buyer"
    assert actor.last_order_id == order["order_id"]
    assert actor.replies() == ["YES"]

    def broken(token, method, payload):
        raise OSError("down")

    app, key = build(str(tmp_path / "u.db"), TelegramActor("t", "5", call=broken))
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + key
    assert _order(client).json()["release"] is True
