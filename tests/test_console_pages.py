"""Hindi replies and the console's supporting report."""

import pytest

from precourier import states

from .test_bug_regressions import _app, _order, _reply


@pytest.mark.parametrize("body, intent", [
    ("हाँ", "confirm"), ("हां जी।", "confirm"), ("sahi hai", "confirm"),
    ("रद्द करें", "cancel"), ("nahi chahiye", "cancel"),
    ("cancel mat karo", "unknown"), ("mat cancel karna", "unknown"),
    ("रद्द मत करो", "unknown")])
def test_hindi_replies(body, intent):
    assert states.read_reply(body)[1] == intent


def test_the_message_carries_hindi_and_a_hindi_yes_releases():
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    sent = client.get("/v1/orders/%s/messages" % order_id).json()[0]["body"]
    assert "please reply" in sent and "कृपया" in sent
    assert _reply(client, order_id, "हाँ").json()["release"] is True


def test_mistakes_lists_returned_orders_with_the_decision():
    _, client = _app()
    order_id = _order(client).json()["order_id"]
    _reply(client, order_id, "YES")
    client.post("/v1/outcomes", json={"order_id": order_id, "kind": "rto"})
    found = client.get("/v1/reports/mistakes").json()["orders"]
    assert [o["order_id"] for o in found] == [order_id]
    assert found[0]["net_paise"] < 0 and found[0]["action"] == "address_repair"
