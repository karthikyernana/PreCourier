"""Inbound webhooks from stores and WhatsApp, authenticated by signature."""

from __future__ import annotations

import hmac
import json
import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from .. import stores, whatsapp
from ..domain import Channel
from ..pii import normalise_phone
from ..runtime import format_ts, parse_ts
from ..store.repo import BuyerRepo, Conflict, OrderRepo
from ..tenancy import load_tenant
from ..webhooks import verify_payload
from . import schemas, v1
from .deps import HTTP_422, state_of

log = logging.getLogger("precourier.channels")
router = APIRouter(prefix="/v1", tags=["channels"])


@router.post("/stores/{platform}/{merchant_id}",
             summary="Shopify or WooCommerce 'order created' webhook")
async def store_order(request: Request, platform: str,
                      merchant_id: str) -> Dict[str, Any]:
    app_state = state_of(request)
    store = app_state.stores.get(platform)
    if store is None or merchant_id != store.merchant_id:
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
        with app_state.lock:
            tenant = load_tenant(app_state.db, app_state.runtime, merchant_id)
            consent = ({tenant.config.default_channel: True}
                       if store.checkout_consent else None)
            try:
                found = app_state.service(tenant).accept(
                    phone=order.phone, email=order.email,
                    address=order.address, value_paise=order.value_paise,
                    external_id=order.external_id, placed_at=placed,
                    item_count=order.item_count, consent=consent)
            except Conflict:
                return {"result": "duplicate"}
            return {"result": "accepted", "order_id": found.order_id,
                    "release": found.release}

    return await run_in_threadpool(accept)


@router.get("/channels/whatsapp", response_class=PlainTextResponse,
            summary="Meta's webhook verification handshake")
def verify_whatsapp(request: Request) -> str:
    provider = state_of(request).whatsapp
    query = request.query_params
    if (provider is None or query.get("hub.mode") != "subscribe"
            or not hmac.compare_digest(
                query.get("hub.verify_token", "").encode(),
                provider.verify_token.encode())):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "verification failed")
    return query.get("hub.challenge", "")


@router.post("/channels/whatsapp", summary="Buyer replies from WhatsApp")
async def whatsapp_events(request: Request) -> Dict[str, int]:
    app_state = state_of(request)
    provider = app_state.whatsapp
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not configured")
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
        handled = 0
        for message_id, sender, text in messages:
            with app_state.lock:
                tenant = load_tenant(app_state.db, app_state.runtime,
                                     provider.merchant_id)
                # Hashing normalises the number, country code or not.
                order_id = OrderRepo(tenant).latest_replyable(sender)
            if order_id is None:
                continue
            try:
                v1.inbound_message(
                    request, order_id, schemas.InboundMessageIn(
                        body=text[:4000], channel=Channel.WHATSAPP.value),
                    tenant, "wa:" + message_id)
                handled += 1
            except HTTPException as exc:
                log.warning("reply not applied: %s", exc.detail)
                            # refused and recorded; Meta must not retry it
        return handled

    return {"handled": await run_in_threadpool(apply)}
