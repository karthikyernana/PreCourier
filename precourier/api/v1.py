"""The v1 API. Five endpoints, one of which is the product.

`POST /v1/orders` is the product. Everything else exists to support it: outcomes
supply the labels that make the model honest, resolutions close holds, and the read
endpoints let a human check the machine's working.

Every mutating route holds `AppState.lock` for the whole of its database work and
runs inside `Idempotent`, in that order. Taking the lock first matters: two
concurrent retries of the same key must not both miss the lookup and both create an
order.
"""

from __future__ import annotations

import dataclasses
import json
import secrets
from typing import Any, Dict, List, Optional

from fastapi.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, HTTPException, Request, status

from .. import states
from ..domain import ActionKind, Address, Channel, Mode, OutcomeKind
from ..config import MerchantConfig
from ..geo import REFERENCE
from ..ledger import breakdown as ledger_breakdown
from ..money import format_paise, to_bps, to_paise
from ..pii import normalise_phone
from ..runtime import format_ts, parse_ts
from ..verify import merge_address, verify_address_patch
from .. import delivery
from ..webhooks import verify_payload
from ..extract import extract_address
from ..reporting import incrementality, roi_report
from ..historical import HistoricalImportError, project_csv
from ..store.repo import (ActionRepo, BuyerRepo, Conflict, DecisionRepo,
                          MessageRepo, ModelRepo, NotFound, OrderRepo,
                          OutcomeRepo, PaymentRepo, ReasoningRepo,
                          WebhookRepo)
from ..tenancy import (ApiKeyRecord, Tenant, issue_api_key, list_api_keys,
                       save_config, revoke_api_key, load_tenant, ROLES)
from . import schemas
from .. import jobs
from ..whatsapp import recipient as whatsapp_number
from .deps import (HTTP_422, Idempotent, get_tenant, idempotency_key,
                   state_of)

router = APIRouter(prefix="/v1", tags=["v1"])


def _config_out(tenant: Tenant) -> Dict[str, Any]:
    config = tenant.config
    return schemas.ConfigOut(
        merchant_id=tenant.merchant_id, revision=tenant.config_revision,
        mode=config.mode.value, default_channel=config.default_channel.value,
        gross_margin_bps=config.gross_margin_bps,
        packaging_paise=config.packaging_paise,
        forward_freight_paise=config.forward_freight_paise,
        failed_attempt_fee_paise=config.failed_attempt_fee_paise,
        return_freight_paise=config.return_freight_paise,
        goodwill_cost_paise=config.goodwill_cost_paise,
        gateway_fee_bps=config.gateway_fee_bps,
        max_incentive_paise=config.max_incentive_paise,
        monthly_incentive_budget_paise=config.monthly_incentive_budget_paise,
        max_hold_minutes=config.max_hold_minutes,
        reply_window_hours=config.reply_window_hours,
        decision_latency_budget_ms=config.decision_latency_budget_ms,
        max_paid_actions_per_order=config.max_paid_actions_per_order,
        max_messages_per_buyer_24h=config.max_messages_per_buyer_24h,
        auto_cancel_enabled=config.auto_cancel_enabled,
        value_review_threshold_paise=config.value_review_threshold_paise,
        quiet_hours_start=config.quiet_hours_start,
        quiet_hours_end=config.quiet_hours_end,
        tz_offset_minutes=config.tz_offset_minutes,
        origin_pincode=config.origin_pincode,
        holdout_rate_percent=config.holdout_rate_percent,
        retention_days=config.retention_days,
        prepaid_enabled=config.prepaid_enabled).model_dump()


def _key_out(record: ApiKeyRecord, plaintext: Optional[str] = None) -> Dict[str, Any]:
    return schemas.ApiKeyOut(
        id=record.id, key_prefix=record.key_prefix, mode=record.mode,
        role=record.role,
        label=record.label, created_at=record.created_at,
        revoked_at=record.revoked_at, plaintext=plaintext).model_dump()


def _updated_config(tenant: Tenant, payload: schemas.ConfigUpdateIn) -> MerchantConfig:
    current = tenant.config
    changes: Dict[str, Any] = {}
    money_fields = {
        "packaging": "packaging_paise", "forward_freight": "forward_freight_paise",
        "failed_attempt_fee": "failed_attempt_fee_paise",
        "return_freight": "return_freight_paise", "goodwill_cost": "goodwill_cost_paise",
        "max_incentive": "max_incentive_paise",
        "monthly_incentive_budget": "monthly_incentive_budget_paise",
        "value_review_threshold": "value_review_threshold_paise",
    }
    for source, target in money_fields.items():
        value = getattr(payload, source)
        if value is not None:
            changes[target] = to_paise(value)
    if payload.gross_margin_rate is not None:
        changes["gross_margin_bps"] = to_bps(payload.gross_margin_rate)
    if payload.gateway_fee_rate is not None:
        changes["gateway_fee_bps"] = to_bps(payload.gateway_fee_rate)
    direct = (
        "auto_cancel_enabled", "max_hold_minutes", "reply_window_hours",
        "decision_latency_budget_ms", "quiet_hours_start", "quiet_hours_end",
        "tz_offset_minutes", "max_paid_actions_per_order",
        "max_messages_per_buyer_24h", "origin_pincode",
        "holdout_rate_percent", "prepaid_enabled", "retention_days")
    for name in direct:
        value = getattr(payload, name)
        if value is not None:
            changes[name] = value
    if payload.mode is not None:
        changes["mode"] = _enum(Mode, payload.mode, "mode")
    if payload.default_channel is not None:
        changes["default_channel"] = _enum(Channel, payload.default_channel,
                                            "default_channel")
    return current.replace(**changes).validate()


# ==========================================================================
# helpers
# ==========================================================================

def _address(payload: schemas.AddressIn) -> Address:
    return Address(raw=payload.raw, line1=payload.line1, line2=payload.line2,
                   landmark=payload.landmark, locality=payload.locality,
                   city=payload.city, state=payload.state,
                   pincode=payload.pincode)


def _enum(cls: Any, value: str, field: str) -> Any:
    """Parse an enum member, or 422 with the legal values spelled out.

    Pydantic could do this with a `Literal`, but then adding a state to the domain
    would require editing the schema too, and the two would drift. Reading the legal
    values off the enum means the API's contract is derived from the domain rather
    than restated alongside it.
    """
    try:
        return cls(value)
    except ValueError:
        raise HTTPException(
            HTTP_422,
            "%s must be one of: %s" % (
                field, ", ".join(sorted(m.value for m in cls))))


def _decision_out(d: states.Disposition) -> Dict[str, Any]:
    return schemas.DecisionOut(
        order_id=d.order_id, state=d.state.value, mode=d.mode.value,
        release=d.release, held_until=d.held_until, action=d.action.value,
        recommended=d.recommended.value, suppressed=d.suppressed,
        blocked_reason=d.blocked_reason, p_rto_ppm=d.p_rto_ppm,
        threshold_ppm=d.threshold_ppm, cause=d.cause.value, reason=d.reason,
        decision_id=d.decision_id, action_id=d.action_id,
        degraded=d.degraded).model_dump()


def _verified_address(tenant: Tenant, order: Any,
                      payload: schemas.AddressIn, *,
                      typed_in_full: bool = False) -> Address:
    """The patched address, or a 422 after recording why it was refused."""
    patch = _address(payload)
    if typed_in_full:
        # Replaces the old street rather than adding to it.
        merged = dataclasses.replace(
            patch, city=patch.city or order.address.city,
            state=patch.state or order.address.state)
    else:
        merged = merge_address(order.address, patch)
    # A patch with a new PIN must still agree with the city it ends up with.
    verification = verify_address_patch(order.address, merged,
                                        reference=REFERENCE,
                                        typed_in_full=typed_in_full)
    if not verification.accepted:
        tenant.audit.append(
            tenant.merchant_id, "address.patch_rejected",
            {"order_id": order.id, "code": verification.code,
             "detail": verification.detail},
            order_id=order.id, actor="verifier")
        raise HTTPException(
            HTTP_422, "%s: %s" % (verification.code, verification.detail))
    return merged


def _payment_out(link: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if link is None:
        return None
    return {"url": link["url"], "amount_paise": link["amount_paise"],
            "paid_at": link["paid_at"]}


def _resolve_order_id(tenant: Tenant, order_id: Optional[str],
                      external_id: Optional[str]) -> str:
    if order_id:
        return order_id
    order = OrderRepo(tenant).by_external_id(external_id or "")
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            "no order with that reference")
    return order.id


# ==========================================================================
# the decision endpoint
# ==========================================================================

@router.post("/orders", response_model=schemas.DecisionOut,
             summary="Submit an order and get a release decision")
def create_order(request: Request, payload: schemas.OrderIn,
                 tenant: Tenant = Depends(get_tenant),
                 key: Optional[str] = Depends(idempotency_key)
                 ) -> Dict[str, Any]:
    """Decide whether this order's label may be printed.

    In gateway mode a `release: false` response means hold the label until
    `held_until`, or until `/v1/orders/{id}` says otherwise. In advisory and shadow
    modes the response is always `release: true` -- those modes never block
    fulfilment, by definition.

    **Integration contract:** if this endpoint returns a 5xx status, or times
    out, print the label. A system that stops a merchant shipping when it is broken
    is worse than no system. A 4xx means the request itself was rejected.
    """
    app_state = state_of(request)
    mode = _enum(Mode, payload.mode, "mode") if payload.mode else None

    with app_state.lock_for(tenant):
        with Idempotent(tenant, "POST /v1/orders", key,
                        payload.model_dump(mode="json")) as slot:
            if slot.replayed:
                return slot.response

            consent = {_enum(Channel, name, "consent channel"): granted
                       for name, granted in payload.consent.items()}

            service = app_state.service(tenant)
            try:
                disposition = service.accept(
                    phone=payload.phone, email=payload.email,
                    address=_address(payload.address),
                    value_paise=payload.paise(), external_id=payload.external_id,
                    placed_at=payload.placed_at,
                    payment_method=payload.payment_method,
                    item_count=payload.item_count, category=payload.category,
                    discount_bps=payload.discount_bps,
                    mode=app_state.order_mode(tenant, mode),
                    consent=consent)
            except Conflict as exc:
                # A duplicate `external_id`. Not fail-open territory: the order
                # already exists and already has a decision, so the right answer is
                # to point at it rather than to create a second one.
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc))

            body = _decision_out(disposition)
            slot.store(body)
            return body


@router.get("/orders/{order_id}", response_model=schemas.OrderOut,
            summary="An order, its history, and every decision made about it")
def get_order(request: Request, order_id: str,
              tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    """The full paper trail for one order.

    Returns the address history rather than just the current address, because the
    question a merchant actually asks is "what did you change and on whose word",
    and a single current address cannot answer it.
    """
    app_state = state_of(request)
    with app_state.lock_for(tenant):
        orders = OrderRepo(tenant)
        try:
            order = orders.get(order_id)
        except NotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")

        revisions = orders.address_history(order_id)
        transitions = tenant.db.all(
            "SELECT from_state, to_state, reason, created_at "
            "FROM order_state_transitions "
            "WHERE merchant_id = :merchant_id AND order_id = :o "
            "ORDER BY created_at, id", tenant.scope(o=order_id))
        decisions = DecisionRepo(tenant).for_order(order_id)
        actions = ActionRepo(tenant).for_order(order_id)
        messages = MessageRepo(tenant).for_order(order_id)
        reasoning = ReasoningRepo(tenant).for_order(order_id)
        outcome = OutcomeRepo(tenant).find(order_id)

        return schemas.OrderOut(
            order_id=order.id, external_id=order.external_id,
            state=order.state.value, mode=order.mode.value,
            value_paise=order.value_paise,
            payment_method=order.payment_method, placed_at=order.placed_at,
            held_until=order.held_until,
            address={"text": order.address.as_text(),
                     "pincode": order.address.pincode,
                     "city": order.address.city},
            address_revisions=[
                {"revision": r.revision, "source": r.source,
                 "text": r.address.as_text(), "created_at": r.created_at}
                for r in revisions],
            transitions=[
                {"from": str(r["from_state"]), "to": str(r["to_state"]),
                 "reason": str(r["reason"]), "at": str(r["created_at"])}
                for r in transitions],
            decisions=[
                {"id": d.id, "action": d.action.value, "reason": d.reason,
                 "threshold_ppm": d.threshold_ppm,
                 "expected_delta_micro": d.expected_delta_micro,
                 "gate_inputs": d.gate_inputs,
                 "config_revision": d.config_revision, "at": d.created_at}
                for d in decisions],
            features=reasoning["features"],
            risk_scores=reasoning["risk_scores"],
            diagnoses=reasoning["diagnoses"],
            actions=[
                {"id": a.id, "kind": a.kind.value, "status": a.status,
                 "blocked_reason": a.blocked_reason,
                 "cost_paise": a.cost_paise,
                 "incentive_paise": a.incentive_paise, "at": a.created_at}
                for a in actions],
            messages=messages,
            payment=_payment_out(PaymentRepo(tenant).for_order(order_id)),
            outcome=None if outcome is None else {
                "kind": outcome.kind.value, "reported_at": outcome.reported_at,
                "carrier_reason": outcome.carrier_reason,
                "attempts": outcome.attempts}).model_dump()


@router.post("/orders/{order_id}/resolve", response_model=schemas.DecisionOut,
             summary="Close a hold: the buyer replied, or a human decided")
def resolve_order(request: Request, order_id: str,
                  payload: schemas.ResolutionIn,
                  tenant: Tenant = Depends(get_tenant),
                  key: Optional[str] = Depends(idempotency_key)
                  ) -> Dict[str, Any]:
    app_state = state_of(request)
    resolution = _enum(states.Resolution, payload.resolution, "resolution")
    with app_state.lock_for(tenant):
        with Idempotent(tenant, "POST /v1/orders/resolve", key,
                        {"order_id": order_id,
                         **payload.model_dump(mode="json")}) as slot:
            if slot.replayed:
                return slot.response
            service = app_state.service(tenant)
            try:
                address = None
                if payload.address is not None:
                    address = _verified_address(
                        tenant, OrderRepo(tenant).get(order_id), payload.address)
                disposition = service.resolve(
                    order_id, resolution, address=address,
                    detail=payload.detail)
            except NotFound:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
            except ValueError as exc:
                slot.store({"detail": str(exc)}, status_code=HTTP_422)
                raise HTTPException(HTTP_422, str(exc))
            body = _decision_out(disposition)
            slot.store(body)
            return body


@router.post("/orders/{order_id}/messages/inbound",
             response_model=schemas.DecisionOut,
             summary="Record a buyer reply and optionally resolve an address hold")
def inbound_message(request: Request, order_id: str,
                    payload: schemas.InboundMessageIn,
                    tenant: Tenant = Depends(get_tenant),
                    key: Optional[str] = Depends(idempotency_key)
                    ) -> Dict[str, Any]:
    """Persist a buyer reply before applying its verified structured proposal."""
    return apply_reply(request, order_id, payload, tenant, key)


def apply_reply(request: Request, order_id: str,
                payload: schemas.InboundMessageIn, tenant: Tenant,
                key: Optional[str], *,
                typed_in_full: bool = False) -> Dict[str, Any]:
    app_state = state_of(request)
    channel = _enum(Channel, payload.channel, "channel")
    # Extraction may call a model, so it happens before the lock is taken.
    proposed = None
    if payload.address is None and states.read_reply(payload.body)[1] == "unknown":
        found = extract_address(payload.body)
        if found:
            proposed = schemas.AddressIn(**found)
    with app_state.lock_for(tenant):
        with Idempotent(tenant, "POST /v1/orders/messages/inbound", key,
                        {"order_id": order_id,
                         **payload.model_dump(mode="json")}) as slot:
            if slot.replayed:
                if slot.status_code >= 400:
                    raise HTTPException(slot.status_code,
                                        str(slot.response["detail"]))
                return slot.response
            service = app_state.service(tenant)
            try:
                order = OrderRepo(tenant).get(order_id)
                MessageRepo(tenant).record_inbound(
                    order.id, order.buyer_id, channel=channel,
                    body=payload.body)
                opted_out, intent = states.read_reply(payload.body)
                if opted_out:
                    BuyerRepo(tenant).set_never_contact(order.buyer_id)

                resolution = None
                address = None
                patch = payload.address
                if patch is None and proposed is not None:
                    latest = DecisionRepo(tenant).latest(order.id)
                    if (order.state.value == "awaiting_buyer" and latest
                            and latest.action is ActionKind.ADDRESS_REPAIR):
                        patch = proposed
                if intent == "cancel":
                    resolution = states.Resolution.CANCELLED_BY_BUYER
                elif patch is not None:
                    address = _verified_address(
                        tenant, order, patch, typed_in_full=typed_in_full)
                    resolution = states.Resolution.ADDRESS_CORRECTED
                elif intent == "confirm":
                    latest = DecisionRepo(tenant).latest(order.id)
                    resolution = (
                        states.Resolution.CONTACT_CONFIRMED
                        if latest is not None
                        and latest.action is ActionKind.CONTACT_VERIFY
                        else states.Resolution.ADDRESS_CONFIRMED)

                if resolution is not None:
                    disposition = service.resolve(
                        order_id, resolution, address=address,
                        detail=payload.detail)
                elif opted_out:
                    # Pending contact is over; the parcel carries on.
                    disposition = service.release(
                        order_id, reason="buyer opted out", actor="buyer")
                else:
                    disposition = service.current(
                        order_id, reason="reply not understood; still waiting")
            except NotFound:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
            except HTTPException as exc:
                # Remember the refusal, so a retry does not store the reply twice.
                slot.store({"detail": exc.detail}, status_code=exc.status_code)
                raise
            except ValueError as exc:
                raise HTTPException(HTTP_422, str(exc))
            body = _decision_out(disposition)
            slot.store(body)
            return body


@router.get("/orders/{order_id}/messages",
            response_model=list[schemas.MessageOut],
            summary="Read the persisted buyer conversation")
def list_messages(request: Request, order_id: str,
                  tenant: Tenant = Depends(get_tenant)) -> Any:
    app_state = state_of(request)
    with app_state.lock_for(tenant):
        try:
            OrderRepo(tenant).get(order_id)
        except NotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
        return [schemas.MessageOut(**row).model_dump()
                for row in MessageRepo(tenant).for_order(order_id)]


@router.post("/orders/{order_id}/release", response_model=schemas.DecisionOut,
             summary="Release now, overriding any hold")
def release_order(request: Request, order_id: str, payload: schemas.ReleaseIn,
                  tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    """The merchant's override. Always available, never refused for an open order.

    Deliberately not idempotency-keyed: releasing an already-released order is a
    no-op that returns the same body, so replay protection would add a failure mode
    without preventing one.
    """
    app_state = state_of(request)
    with app_state.lock_for(tenant):
        try:
            disposition = app_state.service(tenant).release(
                order_id, reason=payload.reason, actor="merchant")
        except NotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
    return _decision_out(disposition)


@router.post("/orders/{order_id}/cancel", response_model=schemas.DecisionOut,
             summary="Cancel before packing")
def cancel_order(request: Request, order_id: str, payload: schemas.ReleaseIn,
                 tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    app_state = state_of(request)
    with app_state.lock_for(tenant):
        try:
            disposition = app_state.service(tenant).cancel(
                order_id, reason=payload.reason, actor="merchant")
        except NotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
        except ValueError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return _decision_out(disposition)


# ==========================================================================
# outcomes
# ==========================================================================

@router.post("/outcomes", response_model=schemas.OutcomeOut,
             summary="Report what the carrier did")
def create_outcome(request: Request, payload: schemas.OutcomeIn,
                   tenant: Tenant = Depends(get_tenant),
                   key: Optional[str] = Depends(idempotency_key)
                   ) -> Dict[str, Any]:
    """Ingest a terminal outcome: the label that makes everything else honest.

    The response itemises what the outcome did to the balance, line by line, because
    a merchant should be able to see *why* an RTO cost them Rs 195 rather than being
    told a total. Repeating the same outcome returns the same body; reporting a
    *different* one is a 409 -- a reversal is posted as a correction, deliberately,
    not by overwriting what the ledger already believes.
    """
    app_state = state_of(request)
    kind = _enum(OutcomeKind, payload.kind, "kind")
    with app_state.lock_for(tenant):
        with Idempotent(tenant, "POST /v1/outcomes", key,
                        payload.model_dump(mode="json")) as slot:
            if slot.replayed:
                return slot.response

            order_id = _resolve_order_id(tenant, payload.order_id,
                                         payload.external_id)
            outcomes = OutcomeRepo(tenant)
            try:
                outcome = outcomes.record(
                    order_id, kind, reported_at=payload.reported_at,
                    carrier_reason=payload.carrier_reason,
                    attempts=payload.attempts, source="api")
            except NotFound:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
            except Conflict as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc))

            order = OrderRepo(tenant).get(order_id)
            itemised = ledger_breakdown(
                tenant.config, order.value_paise, outcome.kind,
                incentive_paise=outcomes.incentive_spent(order_id))

            body = schemas.OutcomeOut(
                order_id=order_id, kind=outcome.kind.value,
                reported_at=outcome.reported_at,
                net_paise=itemised.net_paise,
                net_rupees=format_paise(itemised.net_paise, sign=True),
                lines=[{"reason": line.reason.value,
                        "amount_paise": line.amount_paise,
                        "amount_rupees": format_paise(line.amount_paise,
                                                      sign=True),
                        "note": line.note}
                        for line in itemised.lines]).model_dump()
            body["release"] = order.state.value in {
                "released_for_dispatch", "shipped", "delivered", "rto"}
            slot.store(body)
            return body


# ==========================================================================
# operations
# ==========================================================================

@router.post("/holds/sweep", summary="Release every order whose hold has expired")
def sweep_holds(request: Request,
                tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    """The auto-release timer, exposed so it can be driven by cron or by a test.

    Also runs on a background task inside the app, so a deployment that never calls
    this still honours `max_hold_minutes`. Exposed anyway because an operator needs
    to be able to force it, and because a promise you cannot trigger on demand is
    hard to believe.
    """
    app_state = state_of(request)
    with app_state.lock_for(tenant):
        released = app_state.service(tenant).sweep()
    return {"released": len(released),
            "orders": [_decision_out(d) for d in released]}


@router.get("/orders", summary="Orders currently inside the decision window")
def list_open_orders(request: Request,
                     tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    app_state = state_of(request)
    with app_state.lock_for(tenant):
        orders = OrderRepo(tenant)
        held = orders.expired_holds(tenant.runtime.stamp(), limit=50)
        counts = orders.count_by_state()
        pending = app_state.service(tenant).pending_holds()
        recent = orders.recent(limit=100)
    return {
        "by_state": counts,
        "orders": [{"order_id": o.id, "external_id": o.external_id,
                    "state": o.state.value,
                    "held_until": o.held_until, "value_paise": o.value_paise,
                    "mode": o.mode.value} for o in recent],
        "awaiting": [{"order_id": o.id, "state": o.state.value,
                      "held_until": o.held_until,
                      "value_paise": o.value_paise} for o in pending],
        "overdue": [{"order_id": o.id, "held_until": o.held_until}
                     for o in held],
    }


@router.post("/backtest", summary="Run the deterministic synthetic ROI backtest")
def run_backtest(request: Request, payload: Optional[schemas.HistoricalBacktestIn] = None,
                 tenant: Tenant = Depends(get_tenant),
                 seed: int = 42, orders: int = 500,
                 sensitivity: bool = False) -> Dict[str, Any]:
    """Run the same zero-network evaluation used by merchant onboarding.

    Query parameters keep the endpoint dependency-free for the MVP. Historical CSV
    ingestion is a later adapter; synthetic provenance is always explicit here.
    """
    if payload is not None:
        try:
            return project_csv(tenant, payload.csv_text,
                               effectiveness_ppm=payload.effectiveness_ppm)
        except HistoricalImportError as exc:
            raise HTTPException(HTTP_422, str(exc))
    if orders < 1 or orders > 50_000:
        raise HTTPException(HTTP_422, "orders must be between 1 and 50000")
    from ..backtest import run
    return run(seed=seed, n_orders=orders, include_sensitivity=sensitivity)


@router.get("/reports/mistakes",
            summary="Where it was wrong: the costliest returned orders")
def mistakes(request: Request,
             tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        return {"orders": OrderRepo(tenant).costliest_returns()}


@router.get("/reports/incrementality",
            summary="Acted-on orders against the control group")
def read_incrementality(request: Request,
                        tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        return incrementality(tenant)


@router.get("/reports/roi", summary="Read the merchant ROI report")
def get_roi_report(request: Request, tenant: Tenant = Depends(get_tenant),
                   arm: str = "live", since: Optional[str] = None
                   ) -> Dict[str, Any]:
    if not arm or len(arm) > 40:
        raise HTTPException(HTTP_422, "arm must be a non-empty short name")
    if since is not None:
        try:
            since = format_ts(parse_ts(since))
        except (ValueError, OverflowError):
            raise HTTPException(HTTP_422, "since must be an ISO-8601 timestamp")
    with state_of(request).lock_for(tenant):
        return roi_report(tenant, arm=arm, since=since)


@router.get("/audit", summary="Export the tenant audit chain")
def export_audit(request: Request, tenant: Tenant = Depends(get_tenant)
                 ) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        verification = tenant.audit.verify(tenant.merchant_id)
        exported = tenant.audit.export(tenant.merchant_id)
    exported["verification"] = {
        "ok": verification.ok,
        "entries_checked": verification.entries_checked,
        "first_bad_seq": verification.first_bad_seq,
        "detail": verification.detail,
    }
    return exported


@router.get("/merchant/config", response_model=schemas.ConfigOut,
            summary="Read merchant decision and economic configuration")
def get_config(request: Request,
               tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        return _config_out(tenant)


@router.patch("/merchant/config", response_model=schemas.ConfigOut,
              summary="Update merchant decision and economic configuration")
def update_config(request: Request, payload: schemas.ConfigUpdateIn,
                  tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        try:
            updated = save_config(tenant, _updated_config(tenant, payload))
        except (ValueError, TypeError, OverflowError) as exc:
            raise HTTPException(HTTP_422, str(exc))
        return _config_out(updated)


@router.get("/merchant/api-keys", response_model=list[schemas.ApiKeyOut],
            summary="List merchant API-key metadata")
def get_api_keys(request: Request,
                 tenant: Tenant = Depends(get_tenant)) -> List[Dict[str, Any]]:
    with state_of(request).lock_for(tenant):
        return [_key_out(record) for record in list_api_keys(tenant)]


@router.post("/merchant/api-keys", response_model=schemas.ApiKeyOut,
             summary="Issue a merchant API key; plaintext is returned once")
def create_api_key(request: Request, payload: schemas.ApiKeyCreateIn,
                   tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    if payload.mode not in ("test", "live"):
        raise HTTPException(HTTP_422, "mode must be test or live")
    if payload.role not in ROLES:
        raise HTTPException(HTTP_422, "role must be owner, ops or viewer")
    if payload.mode == "live" and not tenant.is_live:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "a test key cannot issue a live key")
    with state_of(request).lock_for(tenant):
        plaintext, record = issue_api_key(tenant, mode=payload.mode,
                                          role=payload.role,
                                          label=payload.label)
    return _key_out(record, plaintext)


@router.post("/merchant/api-keys/{api_key_id}/revoke",
             summary="Revoke a merchant API key")
def delete_api_key(request: Request, api_key_id: str,
                   tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        active = {r.id: r for r in list_api_keys(tenant) if r.active}
        target = active.get(api_key_id)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                "no active key with that id")
        if target.mode == "live" and not tenant.is_live:
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                "a test key cannot revoke a live key")
        if target.role == "owner" and sum(
                r.role == "owner" for r in active.values()) == 1:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "cannot revoke the last active owner key")
        revoke_api_key(tenant, api_key_id)
    return {"revoked": True, "api_key_id": api_key_id}


@router.post("/buyers/consent",
             summary="Record consent, withdrawal or opt-out for a buyer")
def set_buyer_consent(request: Request, payload: schemas.ConsentIn,
                      tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    channel = (_enum(Channel, payload.channel, "channel")
               if payload.channel is not None else None)
    with state_of(request).lock_for(tenant):
        buyers = BuyerRepo(tenant)
        # Upsert, so an opt-out arriving before the first order still sticks.
        if not normalise_phone(payload.phone).digits:
            raise HTTPException(HTTP_422, "phone has no digits")
        buyer = buyers.upsert(phone=payload.phone)
        if payload.never_contact:
            buyers.set_never_contact(buyer.id, source="merchant")
        if channel is not None and payload.granted is not None:
            buyers.set_consent(buyer.id, channel, payload.granted,
                               source="merchant")
        buyer = buyers.get(buyer.id)
    return {"buyer_id": buyer.id, "consent": buyer.consent,
            "never_contact": buyer.never_contact}


# ==========================================================================
# the model
# ==========================================================================

@router.get("/models", summary="Model registry, calibration and active version")
def list_models(request: Request,
                tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        repo = ModelRepo(tenant)
        return {"models": repo.all(),
                "labels_available": len(repo.training_examples()),
                "labels_required": tenant.config.min_labels_to_train,
                "drift": jobs.drift(tenant),
                "fallback": "rule-v1" if repo.active() is None else None}


@router.post("/models/train",
             summary="Train on this merchant's outcomes; promote if calibrated")
def train_model(request: Request,
                tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    try:
        return jobs.train(tenant, state_of(request).lock_for(tenant))
    except LookupError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except ValueError as exc:
        raise HTTPException(HTTP_422, str(exc))


@router.post("/models/rollback", summary="Return to the rule score")
def rollback_model(request: Request,
                   tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        ModelRepo(tenant).retire()
    return {"active": "rule-v1"}


# ==========================================================================
# webhooks
# ==========================================================================

@router.post("/webhooks", summary="Register an endpoint; the secret is shown once")
def add_webhook(request: Request, payload: schemas.WebhookIn,
                tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    try:
        url = delivery.check_url(payload.url)
    except ValueError as exc:
        raise HTTPException(HTTP_422, str(exc))
    secret = "whsec_" + secrets.token_hex(24)
    with state_of(request).lock_for(tenant):
        endpoint_id = WebhookRepo(tenant).add(url, secret)
    return {"id": endpoint_id, "url": url, "secret": secret}


@router.get("/webhooks", summary="Endpoints and recent deliveries")
def list_webhooks(request: Request,
                  tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        repo = WebhookRepo(tenant)
        return {"endpoints": [{"id": e["id"], "url": e["url"]}
                              for e in repo.endpoints()],
                "deliveries": repo.log()}


@router.delete("/webhooks/{endpoint_id}", summary="Stop delivering to an endpoint")
def remove_webhook(request: Request, endpoint_id: str,
                   tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        if not WebhookRepo(tenant).remove(endpoint_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such endpoint")
    return {"removed": True}


@router.post("/webhooks/deliver", summary="Deliver pending events now")
def deliver_webhooks(request: Request,
                     tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    return {"delivered": delivery.deliver(tenant, lock=state_of(request).lock_for(tenant),
                                          push=_store_push(request))}


@router.post("/webhooks/deliveries/{delivery_id}/replay",
             summary="Queue one delivery again")
def replay_webhook(request: Request, delivery_id: str,
                   tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        if not WebhookRepo(tenant).replay(delivery_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such delivery")
    return {"queued": True}


# ==========================================================================
# payments
# ==========================================================================

@router.post("/payments/razorpay/{merchant_id}",
             summary="Razorpay webhook, authenticated by its signature")
async def razorpay_webhook(request: Request,
                           merchant_id: str) -> Dict[str, str]:
    """No API key: Razorpay signs the body. No time window: it retries for a day,
    and applying the same payment twice does nothing."""
    app_state = state_of(request)
    provider = app_state.payments_for(merchant_id)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no payment account")
    body = await request.body()
    signature = request.headers.get("x-razorpay-signature", "")
    if not signature or not verify_payload(provider.webhook_secret, body,
                                           signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad signature")
    try:
        event = json.loads(body)
        if event["event"] != "payment_link.paid":
            return {"result": "ignored"}
        link = event["payload"]["payment_link"]["entity"]
        link_id, amount = str(link["id"]), int(link["amount_paid"])
        payment = event["payload"].get("payment") or {}
        payment_id = str((payment.get("entity") or {}).get("id") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(HTTP_422, "not a payment link event")

    def apply() -> str:
        with app_state.lock_for(merchant_id):
            tenant = load_tenant(app_state.db, app_state.runtime, merchant_id)
            result = app_state.service(tenant).record_payment(link_id, amount)
            if payment_id:
                PaymentRepo(tenant).set_payment_id(link_id, payment_id)
            return result

    return {"result": await run_in_threadpool(apply)}


@router.post("/orders/{order_id}/refund", summary="Refund an online payment in full")
def refund_order(request: Request, order_id: str,
                 tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    app_state = state_of(request)
    provider = app_state.payments_for(tenant.merchant_id)
    if provider is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no payment account")
    with app_state.lock_for(tenant):
        payments = PaymentRepo(tenant)
        link = payments.for_order(order_id)
        if link is None or not link["paid_at"]:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "this order has no online payment")
        if link["refunded_at"]:
            return {"refunded": True, "amount_paise": link["amount_paise"]}
        try:
            payment_id = link["payment_id"] or provider.payment_for(link["id"])
            if not payment_id:
                raise ValueError("no captured payment")
            refund_id = provider.refund(payment_id, order_id)
        except Exception as exc:                  # noqa: BLE001
            raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                                "Razorpay did not accept the refund (%s)"
                                % type(exc).__name__)
        with tenant.db.tx():
            payments.mark_refunded(link["id"])
            tenant.audit.append(
                tenant.merchant_id, "payment.refunded",
                {"order_id": order_id, "amount_paise": link["amount_paise"],
                 "refund_id": refund_id}, order_id=order_id, actor="merchant")
    return {"refunded": True, "amount_paise": link["amount_paise"]}


@router.get("/conversations", summary="Recent buyer conversations, newest first")
def conversations(request: Request,
                  tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    with state_of(request).lock_for(tenant):
        return {"conversations": OrderRepo(tenant).conversations()}


@router.post("/orders/{order_id}/messages",
             summary="Answer a buyer on WhatsApp, within 24 hours of their message")
def reply_to_buyer(request: Request, order_id: str, payload: schemas.ReplyIn,
                   tenant: Tenant = Depends(get_tenant)) -> Dict[str, Any]:
    app_state = state_of(request)
    provider = app_state.whatsapp_for(tenant.merchant_id)
    if provider is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "WhatsApp is not connected")
    with app_state.lock_for(tenant):
        try:
            order = OrderRepo(tenant).get(order_id)
        except NotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such order")
        buyer = BuyerRepo(tenant).get(order.buyer_id)
        since = tenant.runtime.clock.plus_hours(-24)
        wrote = any(m["direction"] == "inbound" and m["channel"] == "whatsapp"
                    and m["created_at"] > since
                    for m in MessageRepo(tenant).for_order(order_id))
        if buyer.never_contact or not wrote or not buyer.phone:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "WhatsApp only allows a reply within 24 hours of the buyer's "
                "last message, and never after an opt-out")
        try:
            ref = provider.send_text(whatsapp_number(buyer.phone), payload.body)
        except Exception:                         # noqa: BLE001
            raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                                "WhatsApp did not accept the message")
        MessageRepo(tenant).record_reply(order.id, buyer.id, body=payload.body,
                                         provider_ref=ref)
    return {"sent": True}


def _store_push(request: Request) -> Any:
    found = state_of(request).connections
    return found.push if found is not None else None
