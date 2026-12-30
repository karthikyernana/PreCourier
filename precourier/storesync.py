"""Write decisions back to the merchant's store.

This is what actually stops a parcel: a held order is put on hold in Shopify or
WooCommerce, and taken off hold when it is released. Every push sets the store to
the order's state *now*, so a late or repeated event cannot leave it wrong.
"""

from __future__ import annotations

import re
import threading
import urllib.parse
from typing import Any, Callable, Dict, List, Optional

from . import http
from .delivery import check_url
from .domain import Order, OrderState
from .store.repo import OrderRepo, PaymentRepo
from .tenancy import Tenant

SHOPIFY_VERSION = "2026-10"
SHOPIFY_SCOPES = ("read_orders,write_orders,"
                  "read_merchant_managed_fulfillment_orders,"
                  "write_merchant_managed_fulfillment_orders")
HOLD = "precourier"
_SHOP = re.compile(r"[a-z0-9][a-z0-9-]*\.myshopify\.com")
_WAITING = (OrderState.AWAITING_BUYER, OrderState.ESCALATED)


def clean_shop(shop: str) -> str:
    shop = shop.strip().lower().removeprefix("https://").rstrip("/")
    if not _SHOP.fullmatch(shop):
        raise ValueError("enter the shop as your-store.myshopify.com")
    return shop


class Shopify:
    _refreshing = threading.Lock()

    def __init__(self, settings: Dict[str, Any], *, now: float,
                 save: Callable[[Dict[str, Any]], None],
                 app_key: str = "", app_secret: str = "",
                 call: Callable[..., Dict[str, Any]] = http.call) -> None:
        self._s, self._now, self._save = settings, now, save
        self._app, self._call = (app_key, app_secret), call
        self._shop = clean_shop(settings["shop"])

    def _token(self) -> str:
        expires = self._s.get("expires_at", 0)
        if not expires or expires > self._now + 300:
            return str(self._s["access_token"])
        with self._refreshing:
            found = self._call(
                "POST", "https://%s/admin/oauth/access_token" % self._shop,
                {"client_id": self._app[0], "client_secret": self._app[1],
                 "grant_type": "refresh_token",
                 "refresh_token": self._s["refresh_token"]})
            self._s = dict(self._s, **token_fields(found, self._now))
            self._save(self._s)
        return str(self._s["access_token"])

    def query(self, text: str, **variables: Any) -> Dict[str, Any]:
        found = self._call(
            "POST", "https://%s/admin/api/%s/graphql.json"
            % (self._shop, SHOPIFY_VERSION),
            {"query": text, "variables": variables},
            {"X-Shopify-Access-Token": self._token()})
        # GraphQL reports failure inside a 200.
        problems: List[Any] = list(found.get("errors") or [])
        data = found.get("data") or {}
        for value in data.values():
            if isinstance(value, dict):
                problems += value.get("userErrors") or []
                problems += value.get("orderCancelUserErrors") or []
        if problems:
            raise ValueError("Shopify: " + "; ".join(
                str(p.get("message", "")) for p in problems)[:200])
        return data

    def push(self, order: Order, *, repaired: bool, paid: bool) -> None:
        gid = "gid://shopify/Order/" + order.external_id.split(":", 1)[1]
        found = self.query(
            "query($id: ID!) { order(id: $id) { cancelledAt displayFinancialStatus "
            "shippingAddress { firstName lastName company phone countryCodeV2 "
            "provinceCode } fulfillmentOrders(first: 20) { nodes { id status "
            "fulfillmentHolds { id handle } } } } }", id=gid)["order"]
        if found is None or found["cancelledAt"]:
            return
        if order.state is OrderState.CANCELLED:
            self.query(
                "mutation($id: ID!) { orderCancel(orderId: $id, "
                "reason: CUSTOMER, restock: true, notifyCustomer: false, "
                "refundMethod: {originalPaymentMethodsRefund: false}, "
                "staffNote: \"Cancelled in PreCourier\") "
                "{ orderCancelUserErrors { message } } }", id=gid)
            return
        groups = found["fulfillmentOrders"]["nodes"]
        if order.state in _WAITING:
            for group in groups:
                ours = [h for h in group["fulfillmentHolds"]
                        if h["handle"] == HOLD]
                if group["status"] in ("OPEN", "SCHEDULED") and not ours:
                    self.query(
                        "mutation($id: ID!, $hold: FulfillmentOrderHoldInput!) {"
                        " fulfillmentOrderHold(id: $id, fulfillmentHold: $hold)"
                        " { userErrors { message } } }", id=group["id"],
                        hold={"reason": "OTHER", "handle": HOLD,
                              "reasonNotes": "Waiting for the buyer to confirm "
                                             "(PreCourier)"})
            return
        if order.state is not OrderState.RELEASED_FOR_DISPATCH:
            return
        # Correct the order before letting anyone print its label.
        if repaired:
            known = found["shippingAddress"] or {}
            address = order.address
            self.query(
                "mutation($input: OrderInput!) { orderUpdate(input: $input) "
                "{ userErrors { message } } }",
                input={"id": gid, "shippingAddress": {
                    "firstName": known.get("firstName"),
                    "lastName": known.get("lastName"),
                    "company": known.get("company"),
                    "phone": known.get("phone"),
                    "countryCode": known.get("countryCodeV2") or "IN",
                    "provinceCode": known.get("provinceCode"),
                    "address1": first_line(order), "address2": second_line(order),
                    "city": address.city, "zip": address.pincode}})
        if paid and found["displayFinancialStatus"] != "PAID":
            # Otherwise the courier collects cash for a paid parcel.
            self.query(
                "mutation($input: OrderMarkAsPaidInput!) { "
                "orderMarkAsPaid(input: $input) { userErrors { message } } }",
                input={"id": gid})
        for group in groups:
            ours = [h["id"] for h in group["fulfillmentHolds"]
                    if h["handle"] == HOLD]
            if ours:
                self.query(
                    "mutation($id: ID!, $holds: [ID!]) { "
                    "fulfillmentOrderReleaseHold(id: $id, holdIds: $holds) "
                    "{ userErrors { message } } }", id=group["id"], holds=ours)


def token_fields(found: Dict[str, Any], now: float) -> Dict[str, Any]:
    fields = {"access_token": found["access_token"]}
    if found.get("refresh_token"):
        fields["refresh_token"] = found["refresh_token"]
        fields["expires_at"] = int(now) + int(found["expires_in"])
    return fields


def first_line(order: Order) -> str:
    a = order.address
    return a.line1 or a.raw or a.as_text()


def second_line(order: Order) -> str:
    a = order.address
    return ", ".join(p for p in (a.line2, a.landmark, a.locality) if p)


class WooCommerce:
    def __init__(self, settings: Dict[str, Any],
                 call: Callable[..., Dict[str, Any]] = http.call) -> None:
        self._s, self._call = settings, call

    def push(self, order: Order, *, repaired: bool, paid: bool,
             was_held: bool) -> None:
        body: Dict[str, Any] = {}
        if order.state in _WAITING:
            body["status"] = "on-hold"
        elif order.state is OrderState.CANCELLED:
            body["status"] = "cancelled"
        elif order.state is OrderState.RELEASED_FOR_DISPATCH:
            # Leave an order we never touched exactly as the shop had it.
            if was_held:
                body["status"] = "processing"
            if paid:
                body["set_paid"] = True
            if repaired:
                body["shipping"] = {
                    "address_1": first_line(order),
                    "address_2": second_line(order),
                    "city": order.address.city,
                    "postcode": order.address.pincode}
        if not body:
            return
        url = "%s/wp-json/wc/v3/orders/%s" % (
            self._s["url"].rstrip("/"),
            urllib.parse.quote(order.external_id.split(":", 1)[1], safe=""))
        check_url(url)
        self._call("PUT", url, body, {"Authorization": http.basic(
            self._s["consumer_key"], self._s["consumer_secret"])})


def push(tenant: Tenant, platform: str, client: Any, order_id: str) -> None:
    repo = OrderRepo(tenant)
    order = repo.find(order_id)
    if order is None or not order.external_id.startswith(platform + ":"):
        return
    link: Optional[Dict[str, Any]] = PaymentRepo(tenant).for_order(order_id)
    facts: Dict[str, Any] = {
        "repaired": repo.current_revision(order_id).source == "buyer_confirmed",
        "paid": bool(link and link["paid_at"] and not link["refunded_at"])}
    if platform == "woocommerce":
        facts["was_held"] = repo.was_held(order_id)
    client.push(order, **facts)
