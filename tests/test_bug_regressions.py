"""One test per defect found in the December 2026 review."""

import threading

import pytest
from fastapi.testclient import TestClient

from precourier import states
from precourier.api import create_app
from precourier.domain import Address, Buyer, Mode, Order
from precourier.intelligence import build_features
from precourier.runtime import CountingIds, Runtime, SimClock
from precourier.store.db import Database
from precourier.tenancy import issue_api_key, provision_merchant


def _app(mode=Mode.GATEWAY, path=":memory:", runtime=None):
    db = Database.connect(path)
    runtime = runtime or Runtime(clock=SimClock("2026-03-01T09:00:00Z"),
                                 ids=CountingIds())
    tenant = provision_merchant(db, runtime, "m", mode=mode,
                                monthly_incentive_budget_paise=10_000_00)
    key, _ = issue_api_key(tenant)
    client = TestClient(
        create_app(db=db, runtime=runtime, actor=states.SimulatedActor(),
                   sweeper=False), raise_server_exceptions=False)
    client.headers["Authorization"] = "Bearer " + key
    return tenant, client


def _order(client, **extra):
    body = {"phone": "+919876543210", "value": "1200",
            "consent": {"simulated": True},
            "address": {"raw": "near temple", "city": "Bangalore",
                        "pincode": "560001"}}
    body.update(extra)
    return client.post("/v1/orders", json=body)


def _reply(client, order_id, body, **extra):
    return client.post("/v1/orders/%s/messages/inbound" % order_id,
                       json={"channel": "simulated", "body": body, **extra})


@pytest.mark.parametrize("body, state, release", [
    ("STOP. Cancel my order, I do not want it", "cancelled", False),
    ("please cancel", "cancelled", False),
    ("YES", "released_for_dispatch", True),
    ("don't cancel, call me", "awaiting_buyer", False),
    ("who is this?", "awaiting_buyer", False),
    ("stop", "released_for_dispatch", True),
])
def test_a_reply_moves_the_order_only_as_far_as_it_says(body, state, release):
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    result = _reply(client, order_id, body).json()
    assert (result["state"], result["release"]) == (state, release)


def test_advisory_mode_honours_a_cancellation_after_release():
    _, client = _app(Mode.ADVISORY)
    order_id = _order(client).json()["order_id"]
    result = _reply(client, order_id, "cancel").json()
    assert (result["state"], result["release"]) == ("cancelled", False)


def test_a_carrier_can_report_cancelled_after_release():
    _, client = _app(Mode.SHADOW)
    order_id = _order(client).json()["order_id"]
    response = client.post("/v1/outcomes", json={"order_id": order_id,
                                                 "kind": "cancelled"})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("route", ["inbound", "resolve"])
@pytest.mark.parametrize("patch", [{"pincode": "110001"},
                                   {"raw": "zzz", "pincode": "000000"}])
def test_both_routes_refuse_a_bad_patch_and_keep_the_address(route, patch):
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    if route == "inbound":
        response = _reply(client, order_id, "new address", address=patch)
    else:
        response = client.post(
            "/v1/orders/%s/resolve" % order_id,
            json={"resolution": "address_corrected", "address": patch})
    assert response.status_code == 422, response.text
    address = client.get("/v1/orders/%s" % order_id).json()["address"]
    assert address["city"] == "Bangalore"


def test_a_retried_rejected_reply_is_stored_once():
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    body = {"channel": "simulated", "body": "new",
            "address": {"pincode": "000000"}}
    url = "/v1/orders/%s/messages/inbound" % order_id
    codes = [client.post(url, json=body,
                         headers={"Idempotency-Key": "k"}).status_code
             for _ in range(2)]
    assert codes == [422, 422]
    messages = client.get("/v1/orders/%s/messages" % order_id).json()
    assert sum(m["direction"] == "inbound" for m in messages) == 1


def _features(address="near temple", pin="560001",
              placed="2026-01-01T06:00:00Z"):
    order = Order(id="o", merchant_id="m", buyer_id="b", value_paise=1,
                  address=Address(raw=address, city="Bangalore", pincode=pin),
                  placed_at=placed)
    return build_features(order, Buyer(id="b", merchant_id="m", phone_hash="h",
                                       phone="9876543210"))


def test_the_pin_is_neither_a_house_number_nor_repeated_characters():
    features = _features()
    assert not features.has_house_number
    assert not features.repeated_characters
    assert _features("12 near temple").has_house_number


@pytest.mark.parametrize("placed, late", [
    ("2026-01-01T02:00:00+05:30", True), ("2026-01-01T03:00:00Z", False)])
def test_late_night_is_judged_in_india_time(placed, late):
    assert _features(placed=placed).impulse_hour is late


@pytest.mark.parametrize("extra", [
    {"value": "abc"}, {"value": "-5"}, {"value": "Infinity"},
    {"placed_at": "yesterday"}])
def test_bad_input_is_a_422(extra):
    _, client = _app()
    response = _order(client, **extra)
    assert response.status_code == 422, response.text
    assert response.json()["release"] is False


def test_bad_config_is_a_422_and_the_response_shows_every_setting():
    _, client = _app()
    assert client.patch("/v1/merchant/config",
                        json={"packaging": "Infinity"}).status_code == 422
    body = client.patch("/v1/merchant/config",
                        json={"quiet_hours_start": 22}).json()
    assert body["quiet_hours_start"] == 22
    assert body["auto_cancel_enabled"] is False


def test_a_test_key_cannot_mint_live_keys_or_revoke_the_last_key():
    _, client = _app()
    assert client.post("/v1/merchant/api-keys",
                       json={"mode": "live"}).status_code == 403
    only = client.get("/v1/merchant/api-keys").json()[0]["id"]
    assert client.post("/v1/merchant/api-keys/%s/revoke" % only
                       ).status_code == 409


def test_an_opt_out_can_be_recorded_and_blocks_contact():
    _, client = _app()
    assert client.post("/v1/buyers/consent", json={
        "phone": "+919876543210", "never_contact": True}).status_code == 200
    assert _order(client).json()["blocked_reason"] == "never_contact"


def test_since_filters_money_as_well_as_counts():
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    client.post("/v1/outcomes", json={"order_id": order_id, "kind": "delivered"})
    report = client.get("/v1/reports/roi",
                        params={"since": "2030-01-01T00:00:00Z"}).json()
    assert report["net_paise"] == 0


def test_the_audit_export_holds_no_address_text_or_reply_text():
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    _reply(client, order_id, "Flat 9 Secretname Towers", address={
        "line1": "Flat 9 Secretname Towers"})
    exported = client.get("/v1/audit").json()
    assert exported["verification"]["ok"]
    assert "Secretname" not in str(exported)
    assert "near temple" not in str(exported)


def test_an_order_stranded_mid_send_is_released_by_the_sweep():
    class Crash(BaseException):
        pass

    class Dies(states.Actor):
        def perform(self, *args):
            raise Crash()

    db = Database.connect(":memory:")
    clock = SimClock("2026-03-01T09:00:00Z")
    tenant = provision_merchant(
        db, Runtime(clock=clock, ids=CountingIds()), "m", mode=Mode.GATEWAY,
        monthly_incentive_budget_paise=10_000_00)
    service = states.OrderService(tenant, decider=states.RuleDecider(),
                                  actor=Dies())
    with pytest.raises(Crash):
        service.accept(phone="9876543210", value_paise=120_000,
                       address=Address(raw="near temple", city="Bangalore",
                                       pincode="560001"),
                       consent=_consent())
    clock.advance(minutes=10)
    released = service.sweep()
    assert [d.release for d in released] == [True]


def _consent():
    from precourier.domain import Channel
    return {Channel.SIMULATED: True}


def test_concurrent_writes_leave_the_audit_chain_intact(tmp_path):
    tenant, client = _app(path=str(tmp_path / "a.db"), runtime=Runtime.live())
    codes = []

    def config():
        for i in range(40):
            codes.append(client.patch(
                "/v1/merchant/config",
                json={"max_hold_minutes": 100 + i % 5}).status_code)

    def orders():
        for i in range(40):
            codes.append(_order(client, phone="9%09d" % i).status_code)

    threads = [threading.Thread(target=f)
               for f in (config, config, orders, orders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(codes) == {200}
    assert tenant.audit.verify(tenant.merchant_id).ok


def test_an_order_that_was_never_held_cannot_be_resolved():
    """Found by the earlier stage 0 review (pull request 1)."""
    from precourier.store.repo import OrderRepo

    tenant, client = _app()
    first = OrderRepo(tenant).get(_order(client).json()["order_id"])
    raw = OrderRepo(tenant).create(
        buyer_id=first.buyer_id, value_paise=120_000,
        address=Address(line1="Flat 1"), mode=Mode.GATEWAY)
    response = client.post("/v1/orders/%s/resolve" % raw.id,
                           json={"resolution": "address_confirmed"})
    assert response.status_code == 422, response.text
