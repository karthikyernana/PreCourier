"""Razorpay prepaid conversion and the control group, ported from stage 1."""

import hashlib
import hmac
import json
import sqlite3

from fastapi.testclient import TestClient

from precourier import states
from precourier.api import create_app
from precourier.domain import ActionKind, Mode
from precourier.razorpay import Razorpay
from precourier.runtime import CountingIds, Runtime, SimClock
from precourier.store.db import Database
from precourier.store.repo import OutcomeRepo
from precourier.tenancy import issue_api_key, provision_merchant

from .test_bug_regressions import _app as _plain_app
from .test_bug_regressions import _order as _place

SECRET = "whsec_test"


class _Always(states.Decider):
    """Offers prepaid on every order, so the lifecycle can be tested."""

    def decide(self, tenant, order, buyer):
        return states.Verdict(action=ActionKind.PREPAID_CONVERSION,
                              incentive_paise=2_000, p_rto_ppm=800_000,
                              hold_minutes=240, reason="test")


def _app(post=None):
    calls = []

    def ok(url, body, headers):
        calls.append(json.loads(body))
        return {"id": "plink_%d" % len(calls), "short_url": "https://rzp.io/i/x"}

    db = Database.connect(":memory:")
    runtime = Runtime(clock=SimClock("2026-03-01T09:00:00Z"), ids=CountingIds())
    tenant = provision_merchant(
        db, runtime, "m", merchant_id="m1", mode=Mode.GATEWAY,
        prepaid_enabled=True, monthly_incentive_budget_paise=10_000_00)
    key, _ = issue_api_key(tenant)
    provider = Razorpay("m1", "rzp_test_x", "s", SECRET, post=post or ok)
    client = TestClient(create_app(
        db=db, runtime=runtime, actor=states.SimulatedActor(),
        decider=_Always(), payments=provider, sweeper=False),
        raise_server_exceptions=False)
    client.headers["Authorization"] = "Bearer " + key
    return tenant, client, calls


def _order(client):
    return client.post("/v1/orders", json={
        "phone": "+919876543210", "value": "1200",
        "consent": {"simulated": True},
        "address": {"raw": "12 MG Road", "pincode": "560001"}}).json()


def _paid(client, amount=118_000, secret=SECRET):
    body = json.dumps({"event": "payment_link.paid", "payload": {"payment_link": {
        "entity": {"id": "plink_1", "amount_paid": amount}}}}).encode()
    sign = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/v1/payments/razorpay/m1", content=body,
                       headers={"X-Razorpay-Signature": sign})


def test_a_paid_link_releases_the_order_as_prepaid_once():
    _, client, calls = _app()
    order = _order(client)
    assert order["state"] == "awaiting_buyer"
    assert calls[0]["amount"] == 118_000 and calls[0]["accept_partial"] is False
    assert calls[0]["customer"]["contact"].endswith("9876543210")
    sent = client.get("/v1/orders/%s/messages" % order["order_id"]).json()
    assert "https://rzp.io/i/x" in sent[0]["body"]

    assert _paid(client).json() == {"result": "paid"}
    assert _paid(client).json() == {"result": "duplicate"}
    detail = client.get("/v1/orders/%s" % order["order_id"]).json()
    assert detail["state"] == "released_for_dispatch"
    assert detail["payment"]["paid_at"]
    outcome = client.post("/v1/outcomes", json={
        "order_id": order["order_id"], "kind": "delivered"})
    assert outcome.json()["kind"] == "prepaid_delivered"


def test_bad_signature_and_short_payment_change_nothing():
    _, client, _ = _app()
    order_id = _order(client)["order_id"]
    assert _paid(client, secret="wrong").status_code == 401
    assert _paid(client, amount=100).json() == {"result": "underpaid"}
    state = client.get("/v1/orders/%s" % order_id).json()["state"]
    assert state == "awaiting_buyer"


def test_a_late_payment_is_still_recorded():
    _, client, _ = _app()
    order_id = _order(client)["order_id"]
    client.post("/v1/orders/%s/release" % order_id, json={"reason": "x"})
    assert _paid(client).json() == {"result": "paid_late"}
    assert client.get("/v1/orders/%s" % order_id).json()["payment"]["paid_at"]


def test_an_unpaid_offer_costs_no_discount():
    tenant, client, _ = _app()
    order_id = _order(client)["order_id"]
    client.post("/v1/orders/%s/release" % order_id, json={"reason": "x"})
    client.post("/v1/outcomes", json={"order_id": order_id, "kind": "delivered"})
    assert OutcomeRepo(tenant).incentive_spent(order_id) == 0


def test_a_provider_failure_releases_the_order():
    def down(url, body, headers):
        raise OSError("down")

    _, client, _ = _app(post=down)
    assert _order(client)["release"] is True


def test_the_control_group_is_left_alone_and_reported():
    _, client = _plain_app()
    assert client.patch("/v1/merchant/config",
                        json={"holdout_rate_percent": 50}).status_code == 200
    held = acted = 0
    for i in range(20):
        order = _place(client, phone="9%09d" % i).json()
        if order["state"] == "awaiting_buyer":
            acted += 1
        else:
            held += 1
        client.post("/v1/outcomes", json={"order_id": order["order_id"],
                                          "kind": "delivered"})
    assert held and acted
    report = client.get("/v1/reports/incrementality").json()
    assert (report["acted"]["orders"], report["control"]["orders"]) == (acted, held)
    assert report["enough_data"] is False


def test_an_older_database_gains_the_new_columns(tmp_path):
    path = str(tmp_path / "old.db")
    Database.connect(path).close()
    raw = sqlite3.connect(path)
    for column in ("holdout_rate_percent", "prepaid_enabled"):
        raw.execute("ALTER TABLE merchant_config DROP COLUMN " + column)
    raw.commit()
    raw.close()
    db = Database.connect(path)
    assert provision_merchant(db, Runtime.live(), "m").config.prepaid_enabled is False
