"""Turn Shopify and WooCommerce "order created" webhooks into PreCourier orders."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import os
from typing import Any, Dict, Mapping, Optional

from .domain import Address
from .money import Paise, to_paise

PLATFORMS = ("shopify", "woocommerce")
SIGNATURE_HEADER = {"shopify": "x-shopify-hmac-sha256",
                    "woocommerce": "x-wc-webhook-signature"}


@dataclasses.dataclass(frozen=True)
class Store:
    platform: str
    merchant_id: str
    secret: str = dataclasses.field(repr=False)
    #: The merchant states that checkout collects consent to message the buyer.
    checkout_consent: bool = False

    def verify(self, body: bytes, signature: str) -> bool:
        expected = base64.b64encode(hmac.new(
            self.secret.encode(), body, hashlib.sha256).digest()).decode()
        return hmac.compare_digest(expected.encode(), signature.encode())


@dataclasses.dataclass(frozen=True)
class StoreOrder:
    external_id: str
    value_paise: Paise
    phone: str
    email: str
    address: Address
    placed_at: str
    item_count: int
    #: The number the shopkeeper and the courier use, such as #1001.
    number: str = ""


def _address(data: Mapping[str, Any], line1: str, line2: str, state: str,
             pin: str) -> Address:
    def text(key: str) -> str:
        return str(data.get(key) or "")
    return Address(line1=text(line1), line2=text(line2), city=text("city"),
                   state=text(state), pincode=text(pin).replace(" ", ""))


def parse(platform: str, order: Mapping[str, Any]) -> Optional[StoreOrder]:
    """None for a prepaid order, which needs no COD decision."""
    items = sum(int(i.get("quantity") or 0)
                for i in order.get("line_items") or []) or 1
    if platform == "shopify":
        gateways = " ".join(order.get("payment_gateway_names") or []).lower()
        if "cod" not in gateways and "cash on delivery" not in gateways:
            return None
        ship = order.get("shipping_address") or {}
        return StoreOrder(
            external_id="shopify:%s" % order["id"],
            value_paise=to_paise(str(order["total_price"])),
            phone=str(ship.get("phone") or order.get("phone") or ""),
            email=str(order.get("email") or ""),
            address=_address(ship, "address1", "address2", "province", "zip"),
            placed_at=str(order.get("created_at") or ""), item_count=items,
            number=str(order.get("name") or ""))
    if str(order.get("payment_method", "")).lower() != "cod":
        return None
    ship = order.get("shipping") or {}
    billing = order.get("billing") or {}
    if not ship.get("address_1"):
        ship = billing
    placed = str(order.get("date_created_gmt") or "")
    return StoreOrder(
        external_id="woocommerce:%s" % order["id"],
        value_paise=to_paise(str(order["total"])),
        phone=str(ship.get("phone") or billing.get("phone") or ""),
        email=str(billing.get("email") or ""),
        address=_address(ship, "address_1", "address_2", "state", "postcode"),
        # WooCommerce's GMT field carries no zone suffix.
        placed_at=placed + "Z" if placed else "", item_count=items,
        number=str(order.get("number") or ""))


def from_env() -> Dict[str, Store]:
    stores = {}
    for platform in PLATFORMS:
        prefix = platform.upper()
        merchant = os.environ.get(prefix + "_MERCHANT_ID", "")
        secret = os.environ.get(prefix + "_WEBHOOK_SECRET", "")
        if bool(merchant) != bool(secret):
            raise RuntimeError("set both %s_MERCHANT_ID and %s_WEBHOOK_SECRET"
                               % (prefix, prefix))
        if merchant:
            stores[platform] = Store(
                platform, merchant, secret,
                os.environ.get(prefix + "_CHECKOUT_CONSENT") == "1")
    return stores
