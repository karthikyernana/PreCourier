"""Routes behind the website: accounts, team, connections, privacy, billing."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import urllib.parse
from typing import Any, Dict, List, Optional

import segno
from fastapi import (APIRouter, BackgroundTasks, Depends, HTTPException, Request,
                     Response, status)
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import http, jobs, mailer, storesync
from ..accounts import AccountError, Accounts, SecondStepNeeded, SignedIn
from ..connections import KINDS
from ..pii import normalise_phone
from ..store.accounts import BillingRepo, PrivacyRepo
from ..tenancy import AuthError, Tenant, load_tenant
from .deps import (HTTP_422, SESSION_COOKIE, UNAUTHORIZED, AppState, get_tenant,
                   session_token, state_of)

router = APIRouter()


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignUpIn(_In):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)
    store: str = Field(max_length=80)


class SignInIn(_In):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)
    code: str = Field(default="", max_length=20)


class EmailIn(_In):
    email: str = Field(max_length=254)


class TokenIn(_In):
    token: str = Field(max_length=100)
    password: str = Field(default="", max_length=200)


class CodeIn(_In):
    code: str = Field(default="", max_length=20)


class StoreIn(_In):
    name: str = Field(min_length=2, max_length=80)


class SwitchIn(_In):
    merchant_id: str = Field(max_length=80)


class InviteIn(_In):
    email: str = Field(max_length=254)
    role: str


class RoleIn(_In):
    role: Optional[str] = None


class PhoneIn(_In):
    phone: str = Field(max_length=40)


class ShopIn(_In):
    shop: str = Field(max_length=200)


# ==========================================================================
# helpers
# ==========================================================================

def _accounts(request: Request) -> Accounts:
    found = state_of(request).accounts
    if found is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "accounts need PRECOURIER_PEPPER on the server")
    return found


def _from_app(request: Request) -> None:
    """Also on sign-in: another site must not be able to sign a visitor in."""
    if request.headers.get("x-precourier-app") != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "this request did not come from the app")


def _person(request: Request) -> SignedIn:
    try:
        return _accounts(request).current(session_token(request))
    except AuthError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, UNAUTHORIZED)


def _say(exc: AccountError) -> HTTPException:
    return HTTPException(HTTP_422, str(exc))


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


def _base(request: Request) -> str:
    connections = state_of(request).connections
    configured = connections.public_url if connections is not None else ""
    # Without a configured address the Host header decides, which is only safe
    # because `serve` insists on one before it will send email.
    return configured or str(request.base_url).rstrip("/")


def _secure(request: Request) -> bool:
    return _base(request).startswith("https://")


def _set_session(request: Request, response: Response, person: SignedIn) -> None:
    response.set_cookie(
        SESSION_COOKIE, person.token, max_age=7 * 24 * 3600, httponly=True,
        secure=_secure(request), samesite="lax", path="/")


def signup_open(app_state: AppState) -> bool:
    return app_state.accounts is not None and \
        os.environ.get("PRECOURIER_SIGNUP", "open") == "open"


# ==========================================================================
# accounts
# ==========================================================================

@router.post("/v1/account/signup", tags=["account"])
def sign_up(request: Request, payload: SignUpIn,
            background: BackgroundTasks) -> Dict[str, Any]:
    _from_app(request)
    app_state, accounts = state_of(request), _accounts(request)
    if not signup_open(app_state):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "sign-up is by invitation")
    try:
        accounts._by_address.hit("signup:" + _address(request))
        token, email = accounts.sign_up(payload.email, payload.password,
                                        payload.store)
    except AccountError as exc:
        raise _say(exc)
    if token is not None:
        text = ("Welcome to PreCourier. Confirm your email address:\n%s/verify"
                "#%s\n\nThe link works for 48 hours." % (_base(request), token))
    else:
        text = ("Someone tried to sign up to PreCourier with this address, which "
                "already has an account. Sign in at %s/login, or ignore this."
                % _base(request))
    background.add_task(mailer.quietly, app_state.mailer, email,
                        "Your PreCourier account", text)
    # The same answer either way, so nobody can test who has an account.
    return {"check_email": app_state.mailer is not None}


@router.post("/v1/account/verify", tags=["account"])
def verify_email(request: Request, payload: TokenIn) -> Dict[str, bool]:
    _from_app(request)
    try:
        _accounts(request).verify(payload.token)
    except AccountError as exc:
        raise _say(exc)
    return {"verified": True}


@router.post("/v1/account/login", tags=["account"])
def sign_in(request: Request, payload: SignInIn,
            response: Response) -> Dict[str, Any]:
    _from_app(request)
    try:
        person = _accounts(request).sign_in(
            payload.email, payload.password, payload.code,
            address=_address(request),
            need_verified=state_of(request).mailer is not None)
    except SecondStepNeeded:
        return {"code_needed": True}
    except AccountError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc))
    _set_session(request, response, person)
    return {"code_needed": False}


@router.post("/v1/account/logout", tags=["account"])
def sign_out(request: Request, response: Response) -> Dict[str, bool]:
    token = session_token(request)
    if token:
        _accounts(request).repo.end_session(token)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"signed_out": True}


@router.post("/v1/account/forgot", tags=["account"])
def forgot(request: Request, payload: EmailIn,
           background: BackgroundTasks) -> Dict[str, bool]:
    _from_app(request)
    app_state = state_of(request)
    try:
        token = _accounts(request).request_reset(payload.email,
                                                 _address(request))
    except AccountError as exc:
        raise _say(exc)
    if token is not None:
        background.add_task(
            mailer.quietly, app_state.mailer, payload.email.strip().lower(),
            "Reset your PreCourier password",
            "Choose a new password:\n%s/reset#%s\n\nThe link works for an hour. "
            "If you did not ask for this, ignore it." % (_base(request), token))
    return {"sent": app_state.mailer is not None}


@router.post("/v1/account/reset", tags=["account"])
def reset(request: Request, payload: TokenIn) -> Dict[str, bool]:
    _from_app(request)
    try:
        _accounts(request).reset(payload.token, payload.password)
    except AccountError as exc:
        raise _say(exc)
    return {"changed": True}


@router.post("/v1/account/accept-invite", tags=["account"])
def accept_invite(request: Request, payload: TokenIn) -> Dict[str, str]:
    _from_app(request)
    try:
        return {"email": _accounts(request).accept_invite(payload.token,
                                                          payload.password)}
    except AccountError as exc:
        raise _say(exc)


@router.get("/v1/account", tags=["account"])
def me(request: Request) -> Dict[str, Any]:
    person, accounts = _person(request), _accounts(request)
    return {"email": person.email, "merchant_id": person.merchant_id,
            "two_step": bool(accounts.repo.get(person.account_id)["totp_enabled"]),
            "stores": accounts.repo.memberships(person.email)}


@router.post("/v1/account/stores", tags=["account"])
def add_store(request: Request, payload: StoreIn) -> Dict[str, str]:
    person, accounts = _person(request), _accounts(request)
    if not signup_open(state_of(request)):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "new stores are set up by the operator")
    if len(accounts.repo.memberships(person.email)) >= 20:
        raise HTTPException(HTTP_422, "that is the most stores one account can have")
    tenant = accounts.create_store(person.email, payload.name)
    accounts.switch(person, tenant.merchant_id)
    return {"merchant_id": tenant.merchant_id}


@router.post("/v1/account/switch", tags=["account"])
def switch(request: Request, payload: SwitchIn) -> Dict[str, bool]:
    person = _person(request)
    try:
        _accounts(request).switch(person, payload.merchant_id)
    except AccountError as exc:
        raise _say(exc)
    return {"switched": True}


@router.post("/v1/account/two-step/begin", tags=["account"])
def begin_two_step(request: Request) -> Dict[str, str]:
    try:
        secret, uri = _accounts(request).begin_two_step(_person(request))
    except AccountError as exc:
        raise _say(exc)
    return {"secret": secret,
            "qr": segno.make(uri, micro=False).svg_data_uri(scale=4)}


@router.post("/v1/account/two-step/confirm", tags=["account"])
def confirm_two_step(request: Request, payload: CodeIn) -> Dict[str, List[str]]:
    try:
        return {"recovery_codes": _accounts(request).confirm_two_step(
            _person(request), payload.code)}
    except AccountError as exc:
        raise _say(exc)


@router.post("/v1/account/two-step/end", tags=["account"])
def end_two_step(request: Request, payload: CodeIn) -> Dict[str, bool]:
    try:
        _accounts(request).end_two_step(_person(request), payload.code)
    except AccountError as exc:
        raise _say(exc)
    return {"two_step": False}


# ---- signing in with Google

_GOOGLE_COOKIE = "precourier_google"


def google_ready() -> bool:
    return bool(os.environ.get("GOOGLE_CLIENT_ID")
                and os.environ.get("GOOGLE_CLIENT_SECRET"))


@router.get("/auth/google", include_in_schema=False)
def google_start(request: Request) -> Response:
    if not google_ready():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not enabled")
    state = secrets.token_urlsafe(24)
    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
            "client_id": os.environ["GOOGLE_CLIENT_ID"], "response_type": "code",
            "scope": "openid email", "state": state,
            "redirect_uri": _base(request) + "/auth/google/callback"}))
    response.set_cookie(_GOOGLE_COOKIE, state, max_age=600, httponly=True,
                        secure=_secure(request), samesite="lax")
    return response


@router.get("/auth/google/callback", include_in_schema=False)
def google_finish(request: Request, code: str = "", state: str = "") -> Response:
    expected = request.cookies.get(_GOOGLE_COOKIE, "")
    if not google_ready() or not code or not expected or \
            not hmac.compare_digest(expected.encode(), state.encode()):
        return RedirectResponse("/login#google", 303)
    accounts, app_state = _accounts(request), state_of(request)
    try:
        found = http.call("POST", "https://oauth2.googleapis.com/token", {
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_CLIENT_SECRET"], "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": _base(request) + "/auth/google/callback"})
        who = http.call("GET", "https://openidconnect.googleapis.com/v1/userinfo",
                        None, {"Authorization": "Bearer " + found["access_token"]})
        if who.get("email_verified") is not True:
            raise AccountError("Google has not verified that address")
        known = accounts.repo.by_email(str(who["email"]).lower())
        if known is None and not signup_open(app_state):
            raise AccountError("sign-up is by invitation")
        if known is not None and known["totp_enabled"]:
            # The second step needs a page of its own; the password form has it.
            return RedirectResponse("/login#two-step", 303)
        person = accounts.sign_in_verified(str(who["email"]))
    except (AccountError, http.ProviderError, OSError, KeyError, ValueError):
        return RedirectResponse("/login#google", 303)
    response = RedirectResponse("/console", 303)
    _set_session(request, response, person)
    response.delete_cookie(_GOOGLE_COOKIE)
    return response


# ==========================================================================
# the team
# ==========================================================================

@router.get("/v1/team", tags=["team"])
def team(request: Request, tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    repo = _accounts(request).repo
    return {"members": repo.members(tenant.merchant_id),
            "invitations": repo.invitations(tenant.merchant_id)}


@router.post("/v1/team/invite", tags=["team"])
def invite(request: Request, payload: InviteIn, background: BackgroundTasks,
           tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    app_state = state_of(request)
    try:
        token = _accounts(request).invite(tenant, payload.email, payload.role)
    except AccountError as exc:
        raise _say(exc)
    link = "%s/invite#%s" % (_base(request), token)
    background.add_task(
        mailer.quietly, app_state.mailer, payload.email.strip().lower(),
        "You have been invited to PreCourier",
        "Join %s on PreCourier:\n%s\n\nThe link works for 7 days."
        % (tenant.name, link))
    # Without email, the owner passes the link on.
    return {"emailed": app_state.mailer is not None,
            "link": None if app_state.mailer is not None else link}


@router.post("/v1/team/{user_id}", tags=["team"])
def change_member(request: Request, user_id: str, payload: RoleIn,
                  tenant: Tenant = Depends(get_tenant)) -> Dict[str, bool]:
    """Send `role: null` to remove someone."""
    try:
        with state_of(request).lock_for(tenant):
            _accounts(request).change_member(tenant, user_id, payload.role)
    except AccountError as exc:
        raise _say(exc)
    return {"changed": True}


# ==========================================================================
# connections
# ==========================================================================

def _connections(request: Request) -> Any:
    found = state_of(request).connections
    if found is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "connections need PRECOURIER_PEPPER on the server")
    return found


@router.get("/v1/connections", tags=["connections"])
def list_connections(request: Request, tenant: Tenant = Depends(get_tenant)
                     ) -> Dict[str, Any]:
    base, merchant = _base(request), tenant.merchant_id
    found = _connections(request).listing(merchant)
    urls = {"whatsapp": "/v1/channels/whatsapp/", "razorpay":
            "/v1/payments/razorpay/", "shopify": "/v1/stores/shopify/",
            "woocommerce": "/v1/stores/woocommerce/", "courier": "/v1/tracking/"}
    for item in found:
        path = urls.get(item["kind"])
        item["webhook_url"] = base + path + merchant if path else None
    return {"connections": found, "shopify_sign_in": bool(
        os.environ.get("SHOPIFY_APP_KEY") and os.environ.get("SHOPIFY_APP_SECRET")),
        "email_ready": state_of(request).mailer is not None}


@router.put("/v1/connections/{kind}", tags=["connections"])
def save_connection(request: Request, kind: str, payload: Dict[str, Any],
                    tenant: Tenant = Depends(get_tenant)) -> Dict[str, bool]:
    if kind not in KINDS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such connection")
    if any(not isinstance(v, (str, bool)) or len(str(v)) > 2000
           for v in payload.values()):
        raise HTTPException(HTTP_422, "settings must be short text")
    try:
        with state_of(request).lock_for(tenant):
            _connections(request).save(tenant, kind, payload)
    except ValueError as exc:
        raise HTTPException(HTTP_422, str(exc))
    return {"connected": True}


@router.delete("/v1/connections/{kind}", tags=["connections"])
def remove_connection(request: Request, kind: str,
                      tenant: Tenant = Depends(get_tenant)) -> Dict[str, bool]:
    with state_of(request).lock_for(tenant):
        if not _connections(request).remove(tenant, kind):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not connected")
    return {"connected": False}


def _shopify_state(request: Request, merchant_id: str, shop: str,
                   expires: int) -> str:
    text = "%s|%s|%d" % (merchant_id, shop, expires)
    pepper = state_of(request).runtime.pepper
    return "%d.%s" % (expires, hmac.new(
        ("shopify-state:" + pepper).encode(), text.encode(),
        hashlib.sha256).hexdigest())


@router.post("/v1/connections/shopify/start", tags=["connections"])
def shopify_start(request: Request, payload: ShopIn,
                  tenant: Tenant = Depends(get_tenant)) -> Dict[str, str]:
    key = os.environ.get("SHOPIFY_APP_KEY", "")
    if not key or not os.environ.get("SHOPIFY_APP_SECRET"):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Shopify sign-in is not set up on this server")
    try:
        shop = storesync.clean_shop(payload.shop)
    except ValueError as exc:
        raise HTTPException(HTTP_422, str(exc))
    state = _shopify_state(request, tenant.merchant_id, shop,
                           int(time.time()) + 600)
    return {"url": "https://%s/admin/oauth/authorize?%s" % (
        shop, urllib.parse.urlencode({
            "client_id": key, "scope": storesync.SHOPIFY_SCOPES, "state": state,
            "redirect_uri": _base(request) + "/connect/shopify/callback"}))}


@router.get("/connect/shopify/callback", include_in_schema=False)
def shopify_finish(request: Request) -> Response:
    """The merchant comes back from Shopify, still signed in here."""
    failed = RedirectResponse("/console#connections:shopify-failed", 303)
    query = dict(request.query_params)
    secret = os.environ.get("SHOPIFY_APP_SECRET", "")
    signature = query.pop("hmac", "")
    signed = "&".join("%s=%s" % kv for kv in sorted(query.items()))
    if not secret or not hmac.compare_digest(hmac.new(
            secret.encode(), signed.encode(),
            hashlib.sha256).hexdigest().encode(), signature.encode()):
        return failed
    app_state = state_of(request)
    try:
        # The session names the store; the state proves it began this.
        tenant = _accounts(request).tenant(session_token(request))
        shop = storesync.clean_shop(query["shop"])
        expires = int(query["state"].split(".")[0])
        if tenant.role != "owner" or expires < time.time() or \
                not hmac.compare_digest(
                    query["state"].encode(), _shopify_state(
                        request, tenant.merchant_id, shop, expires).encode()):
            return failed
        now = time.time()
        key = os.environ["SHOPIFY_APP_KEY"]
        found = http.call(
            "POST", "https://%s/admin/oauth/access_token" % shop,
            {"client_id": key, "client_secret": secret, "code": query["code"],
             "expiring": "1"})
        settings = {"shop": shop, "webhook_secret": secret,
                    **storesync.token_fields(found, now)}
        connections = _connections(request)
        client = storesync.Shopify(settings, now=now, save=lambda s: None,
                                   app_key=key, app_secret=secret)
        client.query(
            "mutation($topic: WebhookSubscriptionTopic!, "
            "$hook: WebhookSubscriptionInput!) { webhookSubscriptionCreate("
            "topic: $topic, webhookSubscription: $hook) "
            "{ userErrors { message } } }", topic="ORDERS_CREATE",
            hook={"format": "JSON", "uri": "%s/v1/stores/shopify/%s"
                  % (_base(request), tenant.merchant_id)})
        with app_state.lock_for(tenant):
            connections.store(tenant.merchant_id, "shopify", settings, shop)
            connections.subscribe(tenant, "shopify")
            tenant.audit.append(tenant.merchant_id, "connection.saved",
                                {"kind": "shopify"}, actor="merchant")
    except (AuthError, http.ProviderError, OSError, KeyError, ValueError):
        return failed
    return RedirectResponse("/console#connections", 303)


# ==========================================================================
# privacy
# ==========================================================================

def _buyer(tenant: Tenant, phone: str) -> str:
    if not normalise_phone(phone).digits:
        raise HTTPException(HTTP_422, "enter a phone number")
    buyer_id = PrivacyRepo(tenant).find(phone)
    if buyer_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no buyer with that number")
    return buyer_id


@router.post("/v1/privacy/export", tags=["privacy"],
             summary="Everything held about one buyer")
def export_buyer(request: Request, payload: PhoneIn,
                 tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        buyer_id = _buyer(tenant, payload.phone)
        tenant.audit.append(tenant.merchant_id, "buyer.exported",
                            {"buyer_id": buyer_id}, actor="merchant")
        return PrivacyRepo(tenant).export(buyer_id)


@router.post("/v1/privacy/erase", tags=["privacy"],
             summary="Erase one buyer's personal data, permanently")
def erase_buyer(request: Request, payload: PhoneIn,
                tenant: Tenant = Depends(get_tenant)) -> Dict[str, bool]:
    with state_of(request).lock_for(tenant):
        buyer_id = _buyer(tenant, payload.phone)
        privacy = PrivacyRepo(tenant)
        if privacy.has_open_order(buyer_id):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "this buyer has an order waiting; release or cancel it first")
        privacy.erase(buyer_id, reason="request")
    return {"erased": True}


# ==========================================================================
# billing and status
# ==========================================================================

@router.get("/v1/billing", tags=["billing"])
def billing(request: Request, tenant: Tenant = Depends(get_tenant)
            ) -> Dict[str, Any]:
    provider = state_of(request).billing
    month = tenant.runtime.stamp()[:7] + "-01T00:00:00Z"
    return {"orders_this_month": BillingRepo(tenant).orders_since(month),
            "plan": provider.status(tenant) if provider is not None else None}


@router.post("/v1/billing/subscribe", tags=["billing"])
def subscribe(request: Request, tenant: Tenant = Depends(get_tenant)
              ) -> Dict[str, str]:
    provider = state_of(request).billing
    if provider is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "billing is not enabled")
    try:
        return {"url": provider.subscribe(tenant)}
    except (http.ProviderError, OSError, KeyError, ValueError):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                            "the payment provider did not answer; try again")


@router.post("/v1/billing-events", tags=["billing"], include_in_schema=False)
async def billing_events(request: Request) -> Dict[str, str]:
    app_state = state_of(request)
    if app_state.billing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not enabled")
    try:
        event = app_state.billing.read_event(
            await request.body(), request.headers.get("x-razorpay-signature", ""))
    except PermissionError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad signature")
    except (ValueError, KeyError, TypeError):
        raise HTTPException(HTTP_422, "not a subscription event")
    if event is None:
        return {"result": "ignored"}
    try:
        tenant = load_tenant(app_state.db, app_state.runtime,
                             event["merchant_id"])
    except Exception:                             # noqa: BLE001
        return {"result": "unknown_merchant"}
    BillingRepo(tenant).update(event["id"], event["status"], event["paid_until"])
    return {"result": "ok"}


@router.get("/v1/status", tags=["ops"],
            summary="Counts for the top of the console")
def store_status(request: Request, tenant: Tenant = Depends(get_tenant)
                 ) -> Dict[str, Any]:
    last = jobs.OpsRepo(tenant.db, tenant.runtime).last_run("integrity")
    return {"store": tenant.name, "role": tenant.role, "mode": tenant.mode.value,
            # Another store's trouble is not this store's to read about.
            "audit": "not checked yet" if last is None else "problem found"
            if last["detail"].startswith("database")
            or tenant.merchant_id in last["detail"] else "verified",
            "audit_checked_at": last["ran_at"] if last else None}


