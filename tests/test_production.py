"""Roles, store intake, WhatsApp, request limits, backup and startup checks."""

import base64
import hashlib
import hmac
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from precourier.admin import main as admin
from precourier.api import create_app
from precourier.domain import Channel, Mode
from precourier.runtime import CountingIds, Runtime, SimClock
from precourier.serve import check
from precourier.store.db import Database
from precourier.stores import Store
from precourier.tenancy import issue_api_key, provision_merchant
from precourier.whatsapp import WhatsApp, recipient

from .test_bug_regressions import _app, _order


def _as(client, key):
    other = TestClient(client.app, raise_server_exceptions=False)
    other.headers["Authorization"] = "Bearer " + key
    return other


def test_roles_limit_what_a_key_can_do():
    tenant, owner = _app()
    order_id = _order(owner).json()["order_id"]
    viewer = _as(owner, issue_api_key(tenant, role="viewer")[0])
    ops = _as(owner, issue_api_key(tenant, role="ops")[0])

    assert viewer.get("/v1/orders").status_code == 200
    assert viewer.post("/v1/orders/%s/release" % order_id,
                       json={"reason": "x"}).status_code == 403
    assert ops.post("/v1/orders/%s/release" % order_id,
                    json={"reason": "x"}).status_code == 200
    assert ops.patch("/v1/merchant/config",
                     json={"mode": "shadow"}).status_code == 403
    assert ops.get("/v1/merchant/api-keys").status_code == 403
    assert ops.post("/v1/webhooks",
                    json={"url": "https://x.io"}).status_code == 403
    owner_id = [k for k in owner.get("/v1/merchant/api-keys").json()
                if k["role"] == "owner"][0]["id"]
    assert owner.post("/v1/merchant/api-keys/%s/revoke" % owner_id
                      ).status_code == 409


def _channel_app(channel=Channel.SIMULATED, **kwargs):
    db = Database.connect(":memory:")
    runtime = Runtime(clock=SimClock("2026-03-01T09:00:00Z"), ids=CountingIds())
    tenant = provision_merchant(
        db, runtime, "m", merchant_id="m1", mode=Mode.GATEWAY,
        default_channel=channel, monthly_incentive_budget_paise=10_000_00)
    key, _ = issue_api_key(tenant)
    client = TestClient(create_app(db=db, runtime=runtime, sweeper=False,
                                   **kwargs), raise_server_exceptions=False)
    client.headers["Authorization"] = "Bearer " + key
    return tenant, client


SHOPIFY = {"id": 77, "total_price": "1200.00",
           "payment_gateway_names": ["Cash on Delivery (COD)"],
           "created_at": "2026-03-01T14:00:00+05:30",
           "line_items": [{"quantity": 2}],
           "shipping_address": {"address1": "near temple", "city": "Bangalore",
                                "zip": "560001", "phone": "+91 98765 43210"}}
WOO = {"id": 12, "total": "900.00", "payment_method": "cod",
       "date_created_gmt": "2026-03-01T08:30:00",
       "billing": {"phone": "9876543210", "address_1": "near temple",
                   "city": "Bangalore", "postcode": "560001"}}


@pytest.mark.parametrize("platform, header, order", [
    ("shopify", "X-Shopify-Hmac-Sha256", SHOPIFY),
    ("woocommerce", "X-WC-Webhook-Signature", WOO)])
def test_a_signed_store_order_is_decided_once(platform, header, order):
    _, client = _channel_app(stores={platform: Store(platform, "m1", "shh")})
    url = "/v1/stores/%s/m1" % platform
    body = json.dumps(order).encode()
    signed = {header: base64.b64encode(hmac.new(
        b"shh", body, hashlib.sha256).digest()).decode()}

    assert client.post(url, content=body,
                       headers={header: "bad"}).status_code == 401
    first = client.post(url, content=body, headers=signed).json()
    assert first["result"] == "accepted"
    assert client.post(url, content=body,
                       headers=signed).json()["result"] == "duplicate"
    found = client.get("/v1/orders/%s" % first["order_id"]).json()
    assert found["external_id"] == "%s:%s" % (platform, order["id"])


def _whatsapp(sent):
    def post(url, body, headers):
        sent.append(json.loads(body))
        return {"messages": [{"id": "wamid.1"}]}

    return WhatsApp("m1", "555", "token", "appsecret", "verify", post=post)


def _event(text, message_id="wamid.in1", sender="919876543210"):
    return json.dumps({"entry": [{"changes": [{"value": {
        "metadata": {"phone_number_id": "555"},
        "messages": [{"id": message_id, "from": sender,
                      "text": {"body": text}}]}}]}]}).encode()


def _deliver(client, body, secret=b"appsecret"):
    sign = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return client.post("/v1/channels/whatsapp/m1", content=body,
                       headers={"X-Hub-Signature-256": "sha256=" + sign})


def test_whatsapp_sends_a_template_and_applies_the_reply():
    sent = []
    _, client = _channel_app(Channel.WHATSAPP, whatsapp=_whatsapp(sent))
    order = client.post("/v1/orders", json={
        "phone": "9876543210", "value": "1200",
        "consent": {"whatsapp": True},
        "address": {"raw": "near temple", "city": "Bangalore",
                    "pincode": "560001"}}).json()
    assert order["state"] == "awaiting_buyer", order
    assert sent[0]["to"] == "919876543210"
    assert sent[0]["template"]["name"] == "address_repair"

    body = _event("Flat 402, Ashirvad Residency")
    assert _deliver(client, body, b"wrong").status_code == 401
    assert _deliver(client, body).json() == {"handled": 1}
    assert _deliver(client, body).json() == {"handled": 1}      # redelivery
    found = client.get("/v1/orders/%s" % order["order_id"]).json()
    assert found["state"] == "released_for_dispatch"
    messages = client.get("/v1/orders/%s/messages" % order["order_id"]).json()
    assert sum(m["direction"] == "inbound" for m in messages) == 1


def test_whatsapp_handshake_and_number_format():
    _, client = _channel_app(Channel.WHATSAPP, whatsapp=_whatsapp([]))
    query = {"hub.mode": "subscribe", "hub.verify_token": "verify",
             "hub.challenge": "42"}
    assert client.get("/v1/channels/whatsapp/m1", params=query).text == "42"
    query["hub.verify_token"] = "no"
    assert client.get("/v1/channels/whatsapp/m1",
                      params=query).status_code == 403
    assert recipient("098765 43210") == "919876543210"


def test_rate_limit_size_limit_and_headers(monkeypatch):
    monkeypatch.setenv("PRECOURIER_RATE_LIMIT_PER_MINUTE", "3")
    _, client = _app()
    codes = [client.get("/v1/orders").status_code for _ in range(5)]
    assert codes[-1] == 429
    health = client.get("/health")
    assert health.status_code == 200
    assert health.headers["x-frame-options"] == "DENY"
    assert client.post("/v1/orders", content=b"x",
                       headers={"Content-Length": "99000000"}
                       ).status_code == 413


def test_production_refuses_unsafe_settings():
    with pytest.raises(SystemExit, match="PEPPER"):
        check({})
    check({"PRECOURIER_PEPPER": "x" * 32, "PRECOURIER_DB": "/data/p.db",
           "PRECOURIER_PUBLIC_URL": "https://x.example",
           "PRECOURIER_SIGNUP": "closed"})


def test_admin_creates_a_merchant_and_backs_it_up(tmp_path, monkeypatch,
                                                  capsys):
    path = str(tmp_path / "a.db")
    monkeypatch.setenv("PRECOURIER_DB", path)
    monkeypatch.setenv("PRECOURIER_PEPPER", "p" * 32)
    admin(["create-merchant", "shop1", "Shop One"])
    admin(["issue-key", "shop1", "--mode", "live"])
    assert "pk_live_" in capsys.readouterr().out
    admin(["backup", str(tmp_path / "copy.sealed")])
    assert b"shop1" not in (tmp_path / "copy.sealed").read_bytes()
    admin(["restore", str(tmp_path / "copy.sealed"), str(tmp_path / "copy.db")])
    copy = sqlite3.connect(str(tmp_path / "copy.db"))
    assert copy.execute("SELECT id FROM merchants").fetchone()[0] == "shop1"
