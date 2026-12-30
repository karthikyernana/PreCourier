"""The website: landing page, sign-in pages, console and the buyer's page."""

from __future__ import annotations

import html
import os
import pathlib
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from ..domain import HOLDING_STATES, ActionKind
from ..store.accounts import resolve_link
from ..store.repo import DecisionRepo, OrderRepo, PaymentRepo
from ..tenancy import load_tenant
from . import channels, schemas
from .app_routes import google_ready, signup_open
from .deps import HTTP_422, state_of

router = APIRouter(include_in_schema=False)
WEB = pathlib.Path(__file__).parent.parent / "web"
_TYPES = {".css": "text/css", ".js": "text/javascript", ".woff2": "font/woff2"}


def _page(name: str, **values: str) -> HTMLResponse:
    text = (WEB / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{%s}}" % key, value)
    return HTMLResponse(text)


@router.get("/static/{name}")
def static(name: str) -> FileResponse:
    path = WEB / name
    # `name` has no slash; the listing check also rules out "..".
    if path.suffix not in _TYPES or name not in os.listdir(WEB):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return FileResponse(path, media_type=_TYPES[path.suffix], headers={
        "Cache-Control": "public, max-age=%d" % (
            31536000 if path.suffix == ".woff2" else 300)})


@router.get("/")
def landing() -> HTMLResponse:
    return _page("landing.html")


@router.get("/console")
def console() -> HTMLResponse:
    return _page("console.html")


def _account_page(name: str) -> Any:
    def show(request: Request) -> HTMLResponse:
        return _page("account.html", page=name,
                     google="1" if google_ready() else "",
                     signup="1" if signup_open(state_of(request)) else "")
    return show


for _name in ("login", "signup", "forgot", "reset", "invite", "verify"):
    router.add_api_route("/" + _name, _account_page(_name), methods=["GET"])


# ==========================================================================
# legal pages
# ==========================================================================

_PRIVACY = """
<p>{name} runs PreCourier. This page says what data it handles, and why.</p>
<h2>People who use the console</h2><p>We keep your email address, a scrambled
form of your password, and a record of what you changed. We use one cookie, to
keep you signed in.</p>
<h2>Buyers</h2><p>For each cash-on-delivery order, a store sends us the buyer's
phone number, email if given, delivery address and order value. The store decides
why this data is used; we process it on the store's instructions, to check
whether the order can be delivered and to ask the buyer about it.</p>
<p>We message a buyer only when the store records their consent, and never again
after they opt out. We do not sell data, and one store's data is never used for
another store.</p>
<h2>Who else receives it</h2><p>The providers a store connects, such as WhatsApp,
MSG91, Razorpay, Shopify or WooCommerce, and only what each needs.</p>
<h2>How long we keep it</h2><p>A store sets how long buyer data is kept, {days} by
default after the last order, and can erase a buyer at any time. Encrypted
backups are deleted after 14 days.</p>
<h2>Your rights</h2><p>Buyers can ask the store, or us, for a copy of their data
or to erase it. Contact {contact}.</p>"""

_TERMS = """
<p>These terms cover the use of PreCourier, run by {name}.</p>
<h2>What it does</h2><p>PreCourier estimates whether an order will come back and
can message buyers, hold orders and release them, within the limits you set. An
estimate can be wrong. You remain responsible for your orders and deliveries.</p>
<h2>What you agree to</h2><p>To send us only orders from your own store, to have
buyers' permission before messaging them, and to keep your sign-in details
private.</p>
<h2>If something breaks</h2><p>PreCourier is built to release orders when it
fails. Your store should also ship if it gets no answer from us.</p>
<h2>Ending</h2><p>You can stop at any time by disconnecting your store. Contact
{contact} to have your account deleted.</p>"""


def _legal(title: str, text: str) -> HTMLResponse:
    name = os.environ.get("PRECOURIER_OPERATOR", "")
    contact = os.environ.get("PRECOURIER_CONTACT", "")
    reviewed = os.environ.get("PRECOURIER_LEGAL_REVIEWED") == "1"
    draft = "" if name and contact and reviewed else (
        '<p class="draft"><b>Draft.</b> The operator has not completed or '
        "reviewed this page.</p>")
    return _page("legal.html", title=title, draft=draft, text=text.format(
        name=html.escape(name or "[operator name]"),
        contact=html.escape(contact or "[contact address]"), days="two years"))


@router.get("/privacy")
def privacy() -> HTMLResponse:
    return _legal("Privacy", _PRIVACY)


@router.get("/terms")
def terms() -> HTMLResponse:
    return _legal("Terms", _TERMS)


# ==========================================================================
# the buyer's page
# ==========================================================================

class BuyerAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str
    line1: str = Field(default="", max_length=200)
    locality: str = Field(default="", max_length=200)
    landmark: str = Field(default="", max_length=200)
    pincode: str = Field(default="", max_length=10)


def _link(request: Request, token: str) -> Dict[str, str]:
    app_state = state_of(request)
    found = resolve_link(app_state.db, app_state.runtime, token)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this link has expired")
    return found


@router.get("/b/{token}")
def buyer_page(token: str) -> HTMLResponse:
    return _page("buyer.html")


@router.get("/v1/buyer/{token}")
def buyer_order(request: Request, token: str) -> Dict[str, Any]:
    """Only what the buyer needs to recognise the order: a link can be forwarded,
    so the street address is never shown back."""
    app_state, found = state_of(request), _link(request, token)
    with app_state.lock_for(found["merchant_id"]):
        tenant = load_tenant(app_state.db, app_state.runtime,
                             found["merchant_id"])
        order = OrderRepo(tenant).get(found["order_id"])
        link = PaymentRepo(tenant).for_order(order.id)
        decision = DecisionRepo(tenant).latest(order.id)
    pay: Optional[str] = (link["url"] if link and not link["paid_at"]
                          and link["url"].startswith("https://") else None)
    return {"shop": tenant.name,
            "reference": order.external_id.split(":", 1)[-1],
            "value_paise": order.value_paise, "city": order.address.city,
            "pincode": order.address.pincode, "pay_url": pay,
            "needs_address": decision is not None
            and decision.action is ActionKind.ADDRESS_REPAIR,
            "open": order.state in HOLDING_STATES}


@router.post("/v1/buyer/{token}")
def buyer_answer(request: Request, token: str,
                 payload: BuyerAnswer) -> Dict[str, bool]:
    app_state, found = state_of(request), _link(request, token)
    tenant = load_tenant(app_state.db, app_state.runtime, found["merchant_id"])
    texts = {"confirm": "YES", "cancel": "CANCEL", "stop": "STOP"}
    address = None
    if payload.answer == "address":
        text = ", ".join(p for p in (payload.line1, payload.locality,
                                     payload.landmark, payload.pincode) if p)
        if not payload.line1 or not payload.locality:
            raise HTTPException(HTTP_422, "the address is incomplete")
        address = schemas.AddressIn(
            line1=payload.line1, locality=payload.locality,
            landmark=payload.landmark, pincode=payload.pincode)
    elif payload.answer in texts:
        text = texts[payload.answer]
    else:
        raise HTTPException(HTTP_422, "unknown answer")
    with app_state.lock_for(tenant):
        if payload.answer != "stop" and OrderRepo(tenant).get(
                found["order_id"]).state not in HOLDING_STATES:
            raise HTTPException(status.HTTP_409_CONFLICT, "already handled")
        # No replay key: a repeated tap finds the order already handled.
        if not channels.receive(request, tenant, found["order_id"],
                                tenant.config.default_channel, text, "",
                                address):
            raise HTTPException(HTTP_422, "that address could not be used")
    return {"received": True}
