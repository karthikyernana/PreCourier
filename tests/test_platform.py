"""Accounts, teams, connections, the buyer's page, privacy, billing and jobs."""

import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import types

import pytest
from fastapi.testclient import TestClient

from precourier import billing, connections, courier, jobs, storesync
from precourier.accounts import totp
from precourier.api import create_app, sweep_all
from precourier.domain import Channel, Mode, OutcomeKind
from precourier.http import ProviderError
from precourier.runtime import CountingIds, Runtime, SimClock
from precourier.store.accounts import OpsRepo
from precourier.store.db import Database
from precourier.store.repo import OrderRepo
from precourier.tenancy import list_merchants, load_tenant

PASSWORD = "a long password"
APP = {"X-PreCourier-App": "1"}


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch):
    """The caller's environment must not decide what these tests see."""
    for name in list(os.environ):
        if name.startswith(("PRECOURIER_", "BILLING_", "GOOGLE_", "SHOPIFY_",
                            "SMTP_")):
            monkeypatch.delenv(name)


class Post:
    """A mailbox standing in for SMTP."""

    def __init__(self):
        self.sent = []

    def send(self, to, subject, text, sender_name=""):
        self.sent.append((to, subject, text))

    def link(self):
        return re.search(r"https://\S+", self.sent[-1][2]).group()


def _site(mailer=None, path=":memory:", **kwargs):
    db = Database.connect(path)
    runtime = Runtime(clock=SimClock("2026-03-01T09:00:00Z"), ids=CountingIds(),
                      pepper="p" * 32)
    app = create_app(db=db, runtime=runtime, sweeper=False, mailer=mailer,
                     public_url="https://pc.example", **kwargs)
    return app


def _browser(app):
    client = TestClient(app, base_url="https://pc.example",
                        raise_server_exceptions=False)
    client.headers.update(APP)
    return client


def _member(app, email="a@shop.in", store="Kolam"):
    client = _browser(app)
    assert client.post("/v1/account/signup", json={
        "email": email, "password": PASSWORD, "store": store}).status_code == 200
    assert client.post("/v1/account/login", json={
        "email": email, "password": PASSWORD}).json() == {"code_needed": False}
    return client


def _tenant(app, client):
    state = app.state.precourier
    return load_tenant(state.db, state.runtime,
                       client.get("/v1/account").json()["merchant_id"])


def _gateway(client, channel="email", **more):
    assert client.patch("/v1/merchant/config", json={
        "mode": "gateway", "default_channel": channel,
        "monthly_incentive_budget": "10000", **more}).status_code == 200


ORDER = {"phone": "9876543210", "value": "1200", "address": {
    "raw": "zebra crossing lane", "city": "Bangalore", "pincode": "560001"},
    "email": "buyer@mail.in", "consent": {"email": True, "sms": True,
                                          "whatsapp": True}}


def _order(client, **more):
    found = client.post("/v1/orders", json={**ORDER, **more})
    assert found.status_code < 300, found.text
    return found.json()


# ---- accounts

def test_sign_up_needs_a_confirmed_address_when_email_works():
    post = Post()
    app = _site(post)
    client = _browser(app)
    form = {"email": "A@Shop.in", "password": PASSWORD, "store": "Kolam"}
    assert client.post("/v1/account/signup", json=form).json() == {
        "check_email": True}
    login = {"email": "a@shop.in", "password": PASSWORD}
    assert client.post("/v1/account/login", json=login).status_code == 401
    token = post.link().split("#")[1]
    assert client.post("/v1/account/verify", json={"token": token}).status_code == 200
    assert client.post("/v1/account/verify", json={"token": token}).status_code == 422
    assert client.post("/v1/account/login", json=login).status_code == 200
    assert client.get("/v1/status").json()["mode"] == "shadow"

    # A second sign-up looks the same from outside and changes nothing.
    assert client.post("/v1/account/signup", json={
        **form, "password": "another password"}).json() == {"check_email": True}
    assert "already has an account" in post.sent[-1][2]
    assert client.post("/v1/account/login", json=login).status_code == 200


def test_the_session_is_a_safe_cookie_and_ends():
    app = _site()
    client = _member(app)
    cookie = client.post("/v1/account/login", json={
        "email": "a@shop.in", "password": PASSWORD}).headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    # A form on another site can send the cookie but not the header.
    client.headers.pop("X-PreCourier-App")
    assert client.patch("/v1/merchant/config",
                        json={"mode": "gateway"}).status_code == 403
    assert client.get("/v1/orders").status_code == 200
    client.headers.update(APP)
    app.state.precourier.runtime.clock.advance(days=8)
    assert client.get("/v1/orders").status_code == 401


def test_password_reset_signs_out_every_browser():
    post = Post()
    app = _site(post)
    client = _browser(app)
    client.post("/v1/account/signup", json={
        "email": "a@shop.in", "password": PASSWORD, "store": "Kolam"})
    client.post("/v1/account/verify", json={"token": post.link().split("#")[1]})
    client.post("/v1/account/login", json={"email": "a@shop.in",
                                           "password": PASSWORD})
    sent = len(post.sent)
    assert client.post("/v1/account/forgot", json={"email": "no@one.in"}
                       ).json() == {"sent": True}
    assert len(post.sent) == sent
    client.post("/v1/account/forgot", json={"email": "a@shop.in"})
    token = post.link().split("#")[1]
    assert client.post("/v1/account/reset", json={
        "token": token, "password": "short"}).status_code == 422
    assert client.post("/v1/account/reset", json={
        "token": token, "password": "brand new password"}).status_code == 200
    assert client.get("/v1/orders").status_code == 401
    assert client.post("/v1/account/login", json={
        "email": "a@shop.in", "password": PASSWORD}).status_code == 401


def test_guessing_is_throttled():
    client = _member(_site())
    wrong = {"email": "a@shop.in", "password": "not the password"}
    answers = [client.post("/v1/account/login", json=wrong).json()["detail"]
               for _ in range(12)]
    assert answers[0] == "wrong email or password"
    assert "too many" in answers[-1]


def test_two_step_login():
    app = _site()
    client = _member(app)
    clock = app.state.precourier.runtime.clock

    def code(secret):
        return totp(secret, int(clock.now().timestamp()) // 30)

    begun = client.post("/v1/account/two-step/begin").json()
    assert begun["qr"].startswith("data:image/svg+xml")
    codes = client.post("/v1/account/two-step/confirm", json={
        "code": code(begun["secret"])}).json()["recovery_codes"]
    login = {"email": "a@shop.in", "password": PASSWORD}
    other = _browser(app)
    assert other.post("/v1/account/login", json=login).json()["code_needed"]
    assert other.get("/v1/orders").status_code == 401
    # The code that switched it on cannot be used again.
    assert other.post("/v1/account/login", json={
        **login, "code": code(begun["secret"])}).status_code == 401
    clock.advance(minutes=1)
    assert other.post("/v1/account/login", json={
        **login, "code": code(begun["secret"])}).status_code == 200
    for expected in (200, 401):
        assert _browser(app).post("/v1/account/login", json={
            **login, "code": codes[0]}).status_code == expected


def test_team_roles_and_removal():
    app = _site()
    owner = _member(app)
    invited = owner.post("/v1/team/invite", json={"email": "b@shop.in",
                                                  "role": "viewer"}).json()
    token = invited["link"].split("#")[1]
    other = _browser(app)
    assert other.post("/v1/account/accept-invite", json={
        "token": token, "password": PASSWORD}).status_code == 200
    other.post("/v1/account/login", json={"email": "b@shop.in",
                                          "password": PASSWORD})
    assert other.get("/v1/orders").status_code == 200
    for path in ("/v1/team", "/v1/connections", "/v1/billing"):
        # Reading connections is allowed; it never shows a secret.
        assert other.get(path).status_code == (403 if path == "/v1/team" else 200)
    assert other.patch("/v1/merchant/config",
                       json={"mode": "gateway"}).status_code == 403
    assert other.post("/v1/privacy/export",
                      json={"phone": "9"}).status_code == 403
    members = {m["email"]: m["id"] for m in owner.get("/v1/team").json()["members"]}
    assert owner.post("/v1/team/" + members["a@shop.in"],
                      json={"role": None}).status_code == 422     # the last owner
    owner.post("/v1/team/" + members["b@shop.in"], json={"role": None})
    assert other.get("/v1/orders").status_code == 401


def test_stores_are_separate_and_switchable():
    app = _site()
    first, second = _member(app), _member(app, "z@other.in", "Other")
    _order(first)
    assert second.get("/v1/orders").json()["orders"] == []
    mine = first.get("/v1/account").json()["merchant_id"]
    assert second.post("/v1/account/switch",
                       json={"merchant_id": mine}).status_code == 422
    first.post("/v1/account/stores", json={"name": "Second shop"})
    assert first.get("/v1/orders").json()["orders"] == []
    first.post("/v1/account/switch", json={"merchant_id": mine})
    assert len(first.get("/v1/orders").json()["orders"]) == 1


def test_sign_up_can_be_closed(monkeypatch):
    monkeypatch.setenv("PRECOURIER_SIGNUP", "closed")
    client = _browser(_site())
    assert client.post("/v1/account/signup", json={
        "email": "a@b.in", "password": PASSWORD, "store": "x y"}
        ).status_code == 403
    assert 'data-signup=""' in client.get("/signup").text


def test_google_sign_in_takes_only_a_verified_address(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    who = {"email": "g@shop.in", "email_verified": False}
    monkeypatch.setattr("precourier.http.call", lambda method, url, *a:
                        who if method == "GET" else {"access_token": "t"})
    client = _browser(_site())

    def go():
        started = client.get("/auth/google", follow_redirects=False)
        state = re.search(r"state=([^&]+)", started.headers["location"]).group(1)
        return client.get("/auth/google/callback", follow_redirects=False,
                          params={"code": "c", "state": state}).headers["location"]

    assert go() == "/login#google"
    who["email_verified"] = True
    assert go() == "/console"
    assert client.get("/v1/account").json()["stores"] == []
    assert client.get("/auth/google/callback", params={
        "code": "c", "state": "forged"}, follow_redirects=False
        ).headers["location"] == "/login#google"


def test_every_page_loads_with_a_script_policy():
    client = _browser(_site())
    for path in ("/", "/login", "/signup", "/console", "/privacy", "/terms",
                 "/b/anything", "/static/site.css", "/static/anek-latin.woff2"):
        found = client.get(path)
        assert found.status_code == 200, path
        assert "script-src" not in found.headers["content-security-policy"]
        if path.startswith("/static") is False:
            assert not re.search(r"<script(?! src)", found.text)
    assert "Draft" in client.get("/terms").text
    assert client.get("/static/..%2f__init__.py").status_code == 404
    assert client.get("/static/console.html").status_code == 404


# ---- connections

WHATSAPP = {"phone_number_id": "555", "token": "wa-token",
            "app_secret": "appsecret", "verify_token": "verify",
            "address_template": "fix_address"}


def test_connections_are_encrypted_and_never_shown(tmp_path):
    app = _site(path=str(tmp_path / "p.db"))
    client = _member(app)
    assert client.put("/v1/connections/whatsapp", json={
        "token": "x"}).status_code == 422
    assert client.put("/v1/connections/whatsapp", json=WHATSAPP).status_code == 200
    text = client.get("/v1/connections").text
    assert "wa-token" not in text and "appsecret" not in text and "555" in text
    # A blank secret keeps the saved one.
    client.put("/v1/connections/whatsapp", json={"token": "",
                                                 "phone_number_id": "556"})
    merchant = client.get("/v1/account").json()["merchant_id"]
    saved = app.state.precourier.connections.get(merchant, "whatsapp")
    assert (saved["token"], saved["phone_number_id"]) == ("wa-token", "556")
    app.state.precourier.db.close()
    raw = b"".join(p.read_bytes() for p in tmp_path.iterdir())
    assert b"wa-token" not in raw and PASSWORD.encode() not in raw


def test_each_store_has_its_own_whatsapp(monkeypatch):
    sent = []
    monkeypatch.setattr("precourier.whatsapp.WhatsApp.send",
                        lambda self, *a, **k: sent.append(self.merchant_id) or "wamid.1")
    app = _site()
    one, two = _member(app), _member(app, "z@other.in", "Other")
    for client in (one, two):
        _gateway(client, "whatsapp")
    one.put("/v1/connections/whatsapp", json=WHATSAPP)
    held = _order(one)
    _order(two)
    merchant = one.get("/v1/account").json()["merchant_id"]
    assert sent == [merchant]

    url = "/v1/channels/whatsapp/" + merchant
    assert one.get(url, params={"hub.mode": "subscribe", "hub.challenge": "7",
                                "hub.verify_token": "verify"}).text == "7"
    body = json.dumps({"entry": [{"changes": [{"value": {
        "metadata": {"phone_number_id": "555"}, "messages": [{
            "id": "m1", "from": "919876543210",
            "text": {"body": "why do you ask?"}}]}}]}]}).encode()
    signed = {"X-Hub-Signature-256": "sha256=" + hmac.new(
        b"appsecret", body, hashlib.sha256).hexdigest()}
    assert one.post(url, content=body, headers={
        "X-Hub-Signature-256": "sha256=00"}).status_code == 401
    assert one.post(url, content=body, headers=signed).json() == {"handled": 1}

    # A person may answer for a day after the buyer writes.
    texts = []
    monkeypatch.setattr("precourier.whatsapp.WhatsApp.send_text",
                        lambda self, to, text: texts.append((to, text)) or "w2")
    reply = "/v1/orders/%s/messages" % held["order_id"]
    assert one.post(reply, json={"body": "To deliver it"}).status_code == 200
    assert texts == [("919876543210", "To deliver it")]
    assert one.get("/v1/conversations").json()["conversations"]
    app.state.precourier.runtime.clock.advance(hours=25)
    assert one.post(reply, json={"body": "Hello?"}).status_code == 409


def test_a_failing_provider_is_skipped():
    breaker = connections.Breaker()
    for _ in range(5):
        assert breaker.allows("x")
        breaker.record("x", False)
    assert not breaker.allows("x") and breaker.open() == ["x"]


class Shop:
    """Records what is asked of Shopify's API and answers like it."""

    def __init__(self, status="OPEN"):
        self.asked, self.holds, self.status = [], [], status

    def __call__(self, method, url, body=None, headers=None):
        text = body["query"]
        name = re.search(r"\) \{ ?(\w+)", text).group(1)
        self.asked.append((name, body["variables"]))
        if name == "order":
            return {"data": {"order": {
                "cancelledAt": None, "displayFinancialStatus": "PENDING",
                "shippingAddress": {"firstName": "A", "countryCodeV2": "IN"},
                "fulfillmentOrders": {"nodes": [{
                    "id": "fo1", "status": self.status,
                    "fulfillmentHolds": self.holds}]}}}}
        if name == "fulfillmentOrderHold":
            self.holds = [{"id": "h1", "handle": "precourier"}]
        return {"data": {name: {"userErrors": []}}}


def _shopify_order(client, merchant, number="#1001"):
    body = json.dumps({
        "id": 77, "name": number, "total_price": "1200.00",
        "payment_gateway_names": ["Cash on Delivery (COD)"],
        "email": "buyer@mail.in", "line_items": [{"quantity": 1}],
        "created_at": "2026-03-01T14:00:00+05:30",
        "shipping_address": {"address1": "opp school", "city": "Bangalore",
                             "zip": "560001", "phone": "+919876543210"}}).encode()
    return client.post("/v1/stores/shopify/" + merchant, content=body, headers={
        "X-Shopify-Hmac-Sha256": base64.b64encode(hmac.new(
            b"hook", body, hashlib.sha256).digest()).decode()})


def test_a_shopify_order_is_held_fixed_and_released(monkeypatch):
    shop, post = Shop(), Post()
    monkeypatch.setattr(storesync.Shopify.__init__, "__kwdefaults__", {
        **storesync.Shopify.__init__.__kwdefaults__, "call": shop})
    app = _site(post)
    client = _browser(app)
    client.post("/v1/account/signup", json={
        "email": "a@shop.in", "password": PASSWORD, "store": "Kolam"})
    client.post("/v1/account/verify", json={"token": post.link().split("#")[1]})
    client.post("/v1/account/login", json={"email": "a@shop.in",
                                           "password": PASSWORD})
    _gateway(client)
    assert client.put("/v1/connections/shopify", json={
        "shop": "https://Kolam.myshopify.com/", "access_token": "t",
        "webhook_secret": "hook", "checkout_consent": True}).status_code == 200
    merchant = client.get("/v1/account").json()["merchant_id"]
    found = _shopify_order(client, merchant).json()
    assert found["result"] == "accepted" and found["release"] is False
    # Held in the store before the webhook call has even finished.
    assert shop.asked[-1][0] == "fulfillmentOrderHold"

    page = "/v1/buyer/" + post.link().rsplit("/", 1)[1]
    stranger = TestClient(app, raise_server_exceptions=False)
    shown = stranger.get(page).json()
    assert shown["open"] and shown["shop"] == "Kolam"
    assert "school" not in json.dumps(shown) and shown["needs_address"]
    assert stranger.post(page, json={"answer": "address"}).status_code == 422
    assert stranger.post(page, json={
        "answer": "address", "line1": "Flat 402, Ashirvad Residency",
        "locality": "5th Cross, Indiranagar", "landmark": "near Ganesha temple",
        "pincode": "560001"}).status_code == 200
    assert stranger.post(page, json={"answer": "cancel"}).status_code == 409
    shop.asked.clear()
    sweep_all(app.state.precourier)
    names = [name for name, _ in shop.asked]
    assert names.index("orderUpdate") < names.index("fulfillmentOrderReleaseHold")
    update = dict(shop.asked)["orderUpdate"]["input"]["shippingAddress"]
    assert update["address1"].startswith("Flat 402")
    assert "school" not in json.dumps(update)

    # The courier knows the order by its Shopify name.
    client.put("/v1/connections/courier", json={"webhook_token": "tok"})
    event = {"order_id": "1001", "current_status": "Delivered"}
    track = "/v1/tracking/" + merchant
    assert stranger.post(track, json=event).status_code == 401
    key = {"x-api-key": "tok"}
    assert stranger.post(track, json={**event, "current_status":
                                      "In Transit"}, headers=key
                         ).json()["result"] == "ignored"
    for _ in range(2):
        assert stranger.post(track, json=event, headers=key
                             ).json()["result"] == "recorded"


def test_an_expired_shopify_token_is_refreshed_and_saved():
    saved, calls = [], []

    def call(method, url, body=None, headers=None):
        calls.append((url, headers))
        if url.endswith("access_token"):
            assert body["grant_type"] == "refresh_token"
            return {"access_token": "new", "refresh_token": "r2",
                    "expires_in": 3600}
        return {"data": {}}

    client = storesync.Shopify(
        {"shop": "a.myshopify.com", "access_token": "old", "refresh_token": "r1",
         "expires_at": 1000}, now=990, save=saved.append, call=call)
    client.query("query { shop { id } }")
    assert calls[-1][1]["X-Shopify-Access-Token"] == "new"
    assert saved[0]["refresh_token"] == "r2" and saved[0]["expires_at"] == 4590


def test_shopify_sign_in_checks_who_started_it(monkeypatch):
    monkeypatch.setenv("SHOPIFY_APP_KEY", "key")
    monkeypatch.setenv("SHOPIFY_APP_SECRET", "secret")
    asked = []

    def call(method, url, body=None, headers=None):
        asked.append(body)
        if url.endswith("access_token"):
            return {"access_token": "t", "refresh_token": "r", "expires_in": 3600}
        return {"data": {"webhookSubscriptionCreate": {"userErrors": []}}}

    monkeypatch.setattr("precourier.http.call", call)
    monkeypatch.setattr(storesync.Shopify.__init__, "__kwdefaults__", {
        **storesync.Shopify.__init__.__kwdefaults__, "call": call})
    app = _site()
    client, thief = _member(app), _member(app, "z@other.in", "Other")
    url = client.post("/v1/connections/shopify/start",
                      json={"shop": "kolam.myshopify.com"}).json()["url"]
    state = re.search(r"state=([^&]+)", url).group(1)
    query = {"code": "c", "shop": "kolam.myshopify.com", "state": state,
             "timestamp": "1"}
    query["hmac"] = hmac.new(b"secret", "&".join(
        "%s=%s" % kv for kv in sorted(query.items())).encode(),
        hashlib.sha256).hexdigest()

    def back(who, **change):
        return who.get("/connect/shopify/callback", params={**query, **change},
                       follow_redirects=False).headers["location"]

    assert back(client, hmac="00").endswith("failed")
    assert back(thief).endswith("failed")
    assert back(client) == "/console#connections"
    assert asked[-1]["variables"]["hook"]["uri"].startswith(
        "https://pc.example/v1/stores/shopify/mch_")

    # Shopify asks us to forget a customer.
    merchant = client.get("/v1/account").json()["merchant_id"]
    order = _order(client)
    client.post("/v1/orders/%s/release" % order["order_id"],
                json={"reason": "x"})
    body = json.dumps({"shop_domain": "kolam.myshopify.com",
                       "customer": {"phone": "9876543210"}}).encode()
    signed = {"X-Shopify-Topic": "customers/redact",
              "X-Shopify-Hmac-Sha256": base64.b64encode(hmac.new(
                  b"secret", body, hashlib.sha256).digest()).decode()}
    assert client.post("/v1/shopify/compliance", content=body, headers={
        **signed, "X-Shopify-Hmac-Sha256": "x"}).status_code == 401
    assert client.post("/v1/shopify/compliance", content=body,
                       headers=signed).json() == {"result": "erased"}
    assert app.state.precourier.connections.get(merchant, "shopify")


def test_courier_statuses():
    assert courier.outcome(courier.parse(
        {"Shipment": {"AWB": "1", "ReferenceNo": "9", "Status": {
            "Status": "RTO", "StatusType": "DL"}}})[1]) is OutcomeKind.RTO
    for text in ("RTO Initiated", "Undelivered", "In Transit", "RTO_IN_TRANSIT"):
        assert courier.outcome(courier.parse({"status": text})[1]) is None


def test_online_payment_and_refund(monkeypatch):
    calls = []

    def refund(self, payment_id, order_id):
        calls.append(payment_id)
        return "rfnd_1"

    monkeypatch.setattr("precourier.razorpay.Razorpay.refund", refund)
    app = _site()
    client = _member(app)
    _gateway(client)
    client.put("/v1/connections/razorpay", json={
        "key_id": "k", "key_secret": "s", "webhook_secret": "hook"})
    order = _order(client)
    tenant = _tenant(app, client)
    tenant.db.insert("payment_links", {
        "id": "plink_1", "merchant_id": tenant.merchant_id,
        "order_id": order["order_id"], "url": "https://rzp.io/i/x",
        "amount_paise": 120000, "created_at": tenant.runtime.stamp()})
    refund_url = "/v1/orders/%s/refund" % order["order_id"]
    assert client.post(refund_url).status_code == 409
    body = json.dumps({"event": "payment_link.paid", "payload": {
        "payment_link": {"entity": {"id": "plink_1", "amount_paid": 120000}},
        "payment": {"entity": {"id": "pay_1"}}}}).encode()
    assert client.post(
        "/v1/payments/razorpay/" + tenant.merchant_id, content=body, headers={
            "X-Razorpay-Signature": hmac.new(b"hook", body, hashlib.sha256
                                             ).hexdigest()}).status_code == 200
    for _ in range(2):
        assert client.post(refund_url).json()["refunded"] is True
    assert calls == ["pay_1"]                              # refunded once


# ---- privacy

def _everything(db):
    tables = [r["name"] for r in db.all(
        "SELECT name FROM sqlite_master WHERE type = 'table'")]
    return json.dumps([[str(v) for v in dict(r).values()] for t in tables
                       for r in db.all("SELECT * FROM " + t)])


def test_erasing_a_buyer_leaves_nothing_behind():
    app = _site()
    client = _member(app)
    _gateway(client)
    client.post("/v1/webhooks", json={"url": "https://93.184.216.34/h"})
    client.headers["Idempotency-Key"] = "k1"
    order = _order(client)
    client.headers.pop("Idempotency-Key")
    client.post("/v1/orders/%s/messages/inbound" % order["order_id"], json={
        "body": "Flat 9 walrus residency", "channel": "email"})
    phone = {"phone": "+91 98765 43210"}
    exported = client.post("/v1/privacy/export", json=phone).json()
    assert exported["buyer"]["email"] == "buyer@mail.in"
    state = client.get("/v1/orders/%s" % order["order_id"]).json()["state"]
    if state in ("awaiting_buyer", "escalated"):
        assert client.post("/v1/privacy/erase", json=phone).status_code == 409
        client.post("/v1/orders/%s/release" % order["order_id"],
                    json={"reason": "x"})
    assert client.post("/v1/privacy/erase", json=phone).status_code == 200
    left = _everything(app.state.precourier.db).lower()
    for secret in ("9876543210", "buyer@mail.in", "zebra", "walrus"):
        assert secret not in left, secret
    assert client.post("/v1/privacy/export", json=phone).status_code == 404
    assert _tenant(app, client).audit.verify(
        client.get("/v1/account").json()["merchant_id"]).ok


def test_an_opt_out_survives_erasure():
    app = _site()
    client = _member(app)
    _gateway(client)
    first = _order(client)
    client.post("/v1/orders/%s/release" % first["order_id"], json={"reason": "x"})
    client.post("/v1/buyers/consent", json={"phone": "9876543210",
                                            "never_contact": True})
    client.post("/v1/privacy/erase", json={"phone": "9876543210"})
    order = client.get("/v1/orders/%s" % _order(client)["order_id"]).json()
    assert not [m for m in order["messages"] if m["direction"] == "outbound"]


def test_old_buyers_are_erased_on_schedule():
    app = _site()
    client = _member(app)
    client.patch("/v1/merchant/config", json={"retention_days": 30})
    _order(client)
    state = app.state.precourier
    assert jobs.retire_buyers(state) == "0 erased"
    state.runtime.clock.advance(days=31)
    assert jobs.retire_buyers(state) == "1 erased"
    assert jobs.retire_buyers(state) == "0 erased"


# ---- billing

def test_an_unpaid_store_only_watches(monkeypatch):
    for name, value in {"KEY_ID": "k", "KEY_SECRET": "s", "WEBHOOK_SECRET": "hook",
                        "PLAN_ID": "plan_1", "PRICE_TEXT": "Test plan"}.items():
        monkeypatch.setenv("BILLING_" + name, value)
    app = _site(actor=None)
    client = _member(app)
    _gateway(client)
    assert client.get("/v1/billing").json()["plan"]["in_trial"] is True
    app.state.precourier.runtime.clock.advance(days=6)
    client.post("/v1/account/login", json={"email": "a@shop.in",
                                           "password": PASSWORD})
    app.state.precourier.runtime.clock.advance(days=6)
    client.post("/v1/account/login", json={"email": "a@shop.in",
                                           "password": PASSWORD})
    app.state.precourier.runtime.clock.advance(days=3)
    found = _order(client, mode="gateway")
    assert found["release"] is True
    assert client.get("/v1/orders/%s" % found["order_id"]
                      ).json()["mode"] == "shadow"

    end = int(app.state.precourier.runtime.clock.now().timestamp()) + 30 * 86400
    body = json.dumps({"event": "subscription.charged", "payload": {
        "subscription": {"entity": {
            "id": "sub_1", "status": "active", "current_end": end, "notes": {
                "merchant_id": client.get("/v1/account").json()["merchant_id"]
            }}}}}).encode()
    assert client.post("/v1/billing-events", content=body, headers={
        "X-Razorpay-Signature": "00"}).status_code == 401
    assert client.post("/v1/billing-events", content=body, headers={
        "X-Razorpay-Signature": hmac.new(b"hook", body, hashlib.sha256
                                         ).hexdigest()}).json()["result"] == "ok"
    plan = client.get("/v1/billing").json()["plan"]
    assert plan["active"] and not plan["in_trial"]
    provider = app.state.precourier.billing
    asked = []
    paid = billing.Billing("k", "s", "h", "plan_1", "x", call=lambda *a: asked.append(a)
                           or {"id": "sub_2", "short_url": "https://rzp.io/s"})
    assert paid.subscribe(_tenant(app, client)) == "https://rzp.io/s"
    assert asked[0][2]["plan_id"] == provider.plan_id


# ---- operations

def test_the_daily_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("PRECOURIER_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(jobs, "KEEP_BACKUPS", 2)
    app = _site(path=str(tmp_path / "p.db"))
    client = _member(app)
    _order(client)
    state = app.state.precourier
    for _ in range(4):
        jobs.tick(state)
        jobs.tick(state)                                   # not due again
        state.runtime.clock.advance(hours=25)
    kept = sorted((tmp_path / "backups").iterdir())
    assert len(kept) == 2
    assert b"SQLite" not in kept[0].read_bytes()
    jobs.restore_backup(str(kept[0]), str(tmp_path / "back.db"), state.vault)
    assert len(list_merchants(Database.connect(str(tmp_path / "back.db")))) == 1
    ops = OpsRepo(state.db, state.runtime)
    assert {n: ops.last_run(n)["detail"] for n in (
        "backup", "integrity", "purge", "retention")} == {
            "backup": "ok", "integrity": "ok", "purge": "ok",
            "retention": "0 erased"}
    assert client.get("/health").json()["status"] == "ok"
    ops.mark_run("integrity", "database damaged")
    assert client.get("/health").json()["status"] == "degraded"


def test_alerts_are_sent_once(monkeypatch):
    monkeypatch.setenv("PRECOURIER_ALERT_WEBHOOK", "https://hooks.example/x")
    app = _site()
    state = app.state.precourier
    OpsRepo(state.db, state.runtime).mark_run("backup", "failed: OSError")
    told = []

    def post(url, text):
        told.append(text)

    jobs.alert(state, post)
    jobs.alert(state, post)
    assert len(told) == 1 and "backup: failed" in told[0]
    state.runtime.clock.advance(hours=7)
    jobs.alert(state, post)
    assert len(told) == 2


def test_a_webhook_that_gives_up_raises_an_alert(monkeypatch):
    app = _site()
    client = _member(app)
    client.post("/v1/webhooks", json={"url": "https://93.184.216.34/h"})
    _order(client)
    monkeypatch.setattr("precourier.delivery.deliver.__kwdefaults__", {
        "lock": None, "push": None, "post": lambda *a: 500})
    for _ in range(8):
        sweep_all(app.state.precourier)
        app.state.precourier.runtime.clock.advance(minutes=130)
    assert any("could not be delivered" in p
               for p in jobs.problems(app.state.precourier))


def test_metrics_need_their_token(monkeypatch):
    client = _browser(_site())
    assert client.get("/metrics").status_code == 404
    monkeypatch.setenv("PRECOURIER_METRICS_TOKEN", "m")
    assert client.get("/metrics").status_code == 401
    text = client.get("/metrics", headers={"Authorization": "Bearer m"}).text
    assert "precourier_orders_waiting 0" in text


def test_a_drifted_model_is_replaced_or_retired(monkeypatch):
    app = _site()
    client = _member(app)
    tenant = _tenant(app, client)
    active = types.SimpleNamespace(value=["v1"])
    monkeypatch.setattr("precourier.jobs.ModelRepo", lambda t: types.SimpleNamespace(
        active=lambda: active.value, training_examples=lambda: [0] * 1000,
        all=lambda: [{"n_labels": 1000}], retire=lambda: setattr(active, "value", None)))
    sample = [(100_000, 0)] * 150 + [(100_000, 1)] * 150
    monkeypatch.setattr("precourier.store.repo.OrderRepo.calibration_sample",
                        lambda self, version: sample)
    monkeypatch.setattr(jobs, "train", lambda t, lock: {"promoted": False})
    assert jobs.drift(tenant)["state"] == "drifted"
    assert jobs.maintain_models(app.state.precourier) == "1 trained, 1 retired"
    assert jobs.drift(tenant)["state"] == "no_model"
    active.value = ["v1"]
    sample[:] = [(500_000, i % 2) for i in range(300)]
    assert jobs.maintain_models(app.state.precourier) == "0 trained, 0 retired"


def test_one_slow_provider_does_not_delay_another_store(monkeypatch):
    app = _site()
    one, two = _member(app), _member(app, "z@other.in", "Other")
    _gateway(one, "whatsapp")
    one.put("/v1/connections/whatsapp", json=WHATSAPP)
    started, finish = threading.Event(), threading.Event()

    def send(self, *a, **k):
        started.set()
        finish.wait(10)
        return "w"

    monkeypatch.setattr("precourier.whatsapp.WhatsApp.send", send)
    slow = threading.Thread(target=_order, args=(one,))
    slow.start()
    assert started.wait(5)
    begun = time.monotonic()
    other = threading.Thread(target=_order, args=(two,))
    other.start()
    other.join(4)
    blocked = other.is_alive()
    finish.set()
    slow.join()
    other.join()
    assert not blocked and time.monotonic() - begun < 5


def test_a_database_from_the_first_release_opens(tmp_path):
    """Built with the schema as merged in the first release."""
    try:
        old = subprocess.run(
            ["git", "show", "f42b25c:precourier/store/schema.sql"],
            capture_output=True, check=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("needs the repository's history")
    path = str(tmp_path / "old.db")
    raw = sqlite3.connect(path)
    raw.executescript(old)
    raw.close()
    client = _member(_site(path=path))
    _gateway(client)
    assert _order(client)["order_id"]
    Database.connect(path)                                 # and opens again


def test_provider_errors_never_carry_the_response():
    assert "secret" not in str(ProviderError(401))
    assert Channel.EMAIL.value == "email" and Mode.SHADOW and OrderRepo
