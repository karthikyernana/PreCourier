"""Inbound webhooks from stores and WhatsApp, authenticated by signature."""

from __future__ import annotations

import hmac
import json
import logging
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from .. import courier, stores, whatsapp
from ..domain import Channel
from ..pii import normalise_phone
from ..runtime import format_ts, parse_ts
from ..store.accounts import LinkRepo, PrivacyRepo
from ..store.repo import Conflict, OrderRepo, OutcomeRepo
from ..tenancy import Tenant, load_tenant
from ..webhooks import verify_payload
from . import schemas, v1
from .deps import HTTP_422, state_of

log = logging.getLogger("precourier.channels")
router = APIRouter(prefix="/v1", tags=["channels"])


@router.post("/stores/{platform}/{merchant_id}",
             summary="Shopify or WooCommerce 'order created' webhook")
async def store_order(request: Request, platform: str, merchant_id: str,
                      background: BackgroundTasks) -> Dict[str, Any]:
    app_state = state_of(request)
    store = (app_state.store_for(merchant_id, platform)
             if platform in stores.PLATFORMS else None)
    if store is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such store")
    body = await request.body()
    # WooCommerce tests a new webhook with an unsigned form post.
    if platform == "woocommerce" and body.startswith(b"webhook_id="):
        return {"result": "ping"}
    signature = request.headers.get(stores.SIGNATURE_HEADER[platform], "")
    if not signature or not store.verify(body, signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad signature")
    try:
        order = stores.parse(platform, json.loads(body))
        if order is not None:
            placed = (format_ts(parse_ts(order.placed_at))
                      if order.placed_at else None)
            if not normalise_phone(order.phone).digits:
                raise ValueError("order has no phone number")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(HTTP_422, "not a usable order")
    if order is None:
        return {"result": "ignored_prepaid"}

    def accept() -> Dict[str, Any]:
        with app_state.lock_for(merchant_id):
            tenant = load_tenant(app_state.db, app_state.runtime, merchant_id)
            consent = ({tenant.config.default_channel: True}
                       if store.checkout_consent else None)
            try:
                found = app_state.service(tenant).accept(
                    phone=order.phone, email=order.email,
                    address=order.address, value_paise=order.value_paise,
                    external_id=order.external_id, placed_at=placed,
                    mode=app_state.order_mode(tenant),
                    item_count=order.item_count, consent=consent)
            except Conflict:
                return {"result": "duplicate"}
            LinkRepo(tenant).add_ref(found.order_id, order.number)
            return {"result": "accepted", "order_id": found.order_id,
                    "release": found.release}

    result = await run_in_threadpool(accept)
    if result.get("release") is False:
        # Hold it in the store now, before anyone prints the label.
        from . import deliver_now
        background.add_task(deliver_now, app_state, merchant_id)
    return result


def _whatsapp(request: Request, merchant_id: str) -> Any:
    provider = state_of(request).whatsapp_for(merchant_id)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not configured")
    return provider


@router.get("/channels/whatsapp/{merchant_id}",
            response_class=PlainTextResponse,
            summary="Meta's webhook verification handshake")
def verify_whatsapp(request: Request, merchant_id: str) -> str:
    provider = _whatsapp(request, merchant_id)
    query = request.query_params
    if (query.get("hub.mode") != "subscribe" or not hmac.compare_digest(
            query.get("hub.verify_token", "").encode(),
            provider.verify_token.encode())):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "verification failed")
    return query.get("hub.challenge", "")


@router.post("/channels/whatsapp/{merchant_id}",
             summary="Buyer replies from WhatsApp")
async def whatsapp_events(request: Request, merchant_id: str) -> Dict[str, int]:
    app_state = state_of(request)
    provider = _whatsapp(request, merchant_id)
    body = await request.body()
    signature = request.headers.get("x-hub-signature-256", "")
    if not signature or not verify_payload(provider.app_secret, body, signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad signature")
    try:
        messages = whatsapp.inbound_texts(json.loads(body),
                                          provider.phone_number_id)
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(HTTP_422, "not a WhatsApp event")

    def apply() -> int:
        tenant = load_tenant(app_state.db, app_state.runtime, merchant_id)
        return sum(receive(request, tenant, OrderRepo(tenant).latest_replyable(
            sender), Channel.WHATSAPP, text, "wa:" + message_id)
            for message_id, sender, text in messages)

    return {"handled": await run_in_threadpool(apply)}


def receive(request: Request, tenant: Tenant, order_id: Optional[str],
            channel: Channel, text: str, key: str,
            address: Optional[schemas.AddressIn] = None) -> bool:
    """Put a buyer's answer through the same path as every other reply."""
    if order_id is None:
        return False
    try:
        # Only the buyer's own page passes an address.
        v1.apply_reply(
            request, order_id, schemas.InboundMessageIn(
                body=text[:4000], channel=channel.value, address=address),
            tenant, key, typed_in_full=address is not None)
        return True
    except HTTPException as exc:
        # Refused and recorded; the provider must not retry it.
        log.warning("reply not applied: %s", exc.detail)
        return False


@router.post("/tracking/{merchant_id}", summary="Courier tracking updates")
async def tracking(request: Request, merchant_id: str) -> Dict[str, str]:
    app_state = state_of(request)
    settings = (app_state.connections.get(merchant_id, "courier")
                if app_state.connections is not None else None)
    if settings is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not configured")
    supplied = request.headers.get("x-api-key", "")
    if not hmac.compare_digest(supplied.encode(),
                               settings["webhook_token"].encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad token")
    try:
        names, text = courier.parse(json.loads(await request.body()))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(HTTP_422, "not a tracking update")
    kind = courier.outcome(text)
    if kind is None:
        return {"result": "ignored"}

    def apply() -> str:
        with app_state.lock_for(merchant_id):
            tenant = load_tenant(app_state.db, app_state.runtime, merchant_id)
            links, orders = LinkRepo(tenant), OrderRepo(tenant)
            for name in names:
                found = orders.by_external_id(name)
                order_id = found.id if found else links.order_for(name)
                if order_id is None:
                    continue
                try:
                    OutcomeRepo(tenant).record(order_id, kind, source="courier",
                                               carrier_reason=text)
                except Conflict:
                    return "conflict"
                return "recorded"
        return "unknown_order"

    # Always 200 once authenticated: couriers disable an endpoint that errors.
    return {"result": await run_in_threadpool(apply)}


@router.post("/shopify/compliance",
             summary="Shopify's required privacy webhooks")
async def shopify_compliance(request: Request) -> Dict[str, str]:
    """`customers/data_request`, `customers/redact` and `shop/redact`."""
    app_state = state_of(request)
    secret = os.environ.get("SHOPIFY_APP_SECRET", "")
    body = await request.body()
    signature = request.headers.get("x-shopify-hmac-sha256", "")
    if not secret or not signature or not stores.Store(
            "shopify", "", secret).verify(body, signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad signature")
    topic = request.headers.get("x-shopify-topic", "")
    try:
        event = json.loads(body)
        shop = str(event["shop_domain"])
        phone = str((event.get("customer") or {}).get("phone") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(HTTP_422, "not a privacy request")

    def apply() -> str:
        connections = app_state.connections
        merchant_id = (connections.merchant_for_shop(shop)
                       if connections is not None else None)
        if connections is None or merchant_id is None:
            return "unknown_shop"
        with app_state.lock_for(merchant_id):
            tenant = load_tenant(app_state.db, app_state.runtime, merchant_id)
            privacy = PrivacyRepo(tenant)
            if topic == "shop/redact":
                connections.remove(tenant, "shopify")
                for buyer_id in privacy.stale("9999"):
                    privacy.erase(buyer_id, reason="shopify shop/redact")
                return "erased"
            buyer_id = privacy.find(phone) if phone else None
            if buyer_id is None:
                return "no_such_buyer"
            if topic == "customers/redact":
                privacy.erase(buyer_id, reason="shopify customers/redact")
                return "erased"
            # The merchant answers it, from the Privacy page.
            tenant.audit.append(merchant_id, "buyer.data_requested",
                                {"buyer_id": buyer_id}, actor="shopify")
            return "recorded"

    return {"result": await run_in_threadpool(apply)}
