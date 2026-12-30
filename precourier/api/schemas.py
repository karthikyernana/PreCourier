"""Request and response shapes for the v1 API.

Two conventions here are load-bearing.

**Money arrives as a decimal string or as integer paise, never as a JSON number.**
`"value": "1200.00"` and `"value_paise": 120000` are both accepted; `"value":
1200.00` is refused with a 422. That looks pedantic until you notice that a JSON
number becomes a float, a float becomes 1199.9999999999998, and the difference
lands in a merchant's margin report. `money.to_paise` refuses floats at the bottom
of the stack; this refuses them at the top, so the error names the field.

**Every response carries `release`.** It is the field the merchant's integration
branches on: the decision on success, true on an internal failure, and false on a
rejected request, which is not an instruction to ship.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import (BaseModel, ConfigDict, Field, field_validator,
                      model_validator)

from ..money import Paise, to_paise
from ..runtime import format_ts, parse_ts


#: One crore rupees. Beyond this an order value is an integration bug.
MAX_ORDER_PAISE = 1_000_000_000


def _iso(value: Optional[str]) -> Optional[str]:
    """Normalise a timestamp to the stored UTC form, or refuse it."""
    if value is None or not value.strip():
        return None
    try:
        return format_ts(parse_ts(value))
    except (ValueError, OverflowError):
        raise ValueError("must be an ISO-8601 timestamp")


class _Strict(BaseModel):
    """Refuses unknown fields.

    A misspelled `pincode` silently ignored is a defective address delivered on
    purpose. Better to fail the request and name the field.
    """

    model_config = ConfigDict(extra="forbid")


# ==========================================================================
# requests
# ==========================================================================

class AddressIn(_Strict):
    raw: str = ""
    line1: str = ""
    line2: str = ""
    landmark: str = ""
    locality: str = ""
    city: str = ""
    state: str = ""
    pincode: str = ""

    @model_validator(mode="after")
    def _something_to_deliver_to(self) -> "AddressIn":
        if not any((self.raw, self.line1, self.line2, self.landmark,
                    self.locality, self.city, self.pincode)):
            raise ValueError(
                "an address needs at least one of raw, line1, line2, landmark, "
                "locality, city or pincode; an empty address is not a defect this "
                "system can diagnose, it is a missing field")
        return self


class OrderIn(_Strict):
    """A COD order awaiting a release decision."""

    address: AddressIn
    phone: str = ""
    email: str = ""
    value: Optional[str] = Field(
        default=None,
        description="Order value in rupees as a decimal string, e.g. \"1200.00\".")
    value_paise: Optional[int] = Field(
        default=None, ge=0, le=10 ** 14,
        description="Order value in integer paise. Use this or `value`, not both.")
    external_id: str = ""
    placed_at: Optional[str] = None
    payment_method: str = "cod"
    item_count: int = Field(default=1, ge=1)
    category: str = ""
    discount_bps: int = Field(default=0, ge=0, le=10_000)
    mode: Optional[str] = Field(
        default=None,
        description="Override the merchant's mode for this order: shadow, "
                    "advisory or gateway. Used to canary a slice of traffic.")
    consent: Dict[str, bool] = Field(
        default_factory=dict,
        description="Channel name to consent flag, as captured at checkout. "
                    "Without a flag for the merchant's channel, no message is "
                    "sent and the refusal is recorded.")

    @field_validator("placed_at")
    @classmethod
    def _placed_at_is_a_time(cls, value: Optional[str]) -> Optional[str]:
        return _iso(value)

    @model_validator(mode="after")
    def _exactly_one_money_field(self) -> "OrderIn":
        if (self.value is None) == (self.value_paise is None):
            raise ValueError(
                "supply exactly one of `value` (rupees as a decimal string) or "
                "`value_paise` (integer paise)")
        if not 0 <= self.paise() <= MAX_ORDER_PAISE:
            raise ValueError("order value must be between 0 and %d paise"
                             % MAX_ORDER_PAISE)
        return self

    def paise(self) -> Paise:
        if self.value_paise is not None:
            return int(self.value_paise)
        return to_paise(self.value or "0")


class OutcomeIn(_Strict):
    """What the carrier reported. One per order, ever."""

    kind: str = Field(
        description="delivered, rto, cancelled or prepaid_delivered.")
    order_id: Optional[str] = None
    external_id: Optional[str] = Field(
        default=None,
        description="The merchant's own order reference, if the order id is not "
                    "to hand. One of `order_id` or `external_id` is required.")
    carrier_reason: str = ""
    attempts: int = Field(default=0, ge=0)
    reported_at: Optional[str] = None

    @field_validator("reported_at")
    @classmethod
    def _reported_at_is_a_time(cls, value: Optional[str]) -> Optional[str]:
        return _iso(value)

    @model_validator(mode="after")
    def _identifies_an_order(self) -> "OutcomeIn":
        has_order_id = bool(self.order_id and self.order_id.strip())
        has_external_id = bool(self.external_id and self.external_id.strip())
        if has_order_id == has_external_id:
            raise ValueError(
                "supply exactly one of `order_id` or `external_id`")
        return self


class ResolutionIn(_Strict):
    """How a held order came back."""

    resolution: str = Field(
        description="address_corrected, address_confirmed, contact_confirmed, "
                    "converted_to_prepaid, cancelled_by_buyer, no_reply, "
                    "merchant_released or merchant_cancelled.")
    address: Optional[AddressIn] = None
    detail: str = ""


class ReplyIn(_Strict):
    body: str = Field(min_length=1, max_length=2000)


class InboundMessageIn(_Strict):
    """A buyer reply on the simulated channel.

    The optional address is the structured result of deterministic extraction. A
    future LLM may propose it, but the service still verifies it before patching.
    """

    body: str = Field(min_length=1, max_length=4000)
    channel: str
    address: Optional[AddressIn] = None
    detail: str = ""


class HistoricalBacktestIn(_Strict):
    """A provider-neutral historical CSV projection request."""

    csv_text: str = Field(min_length=1, max_length=20_000_000)
    effectiveness_ppm: int = Field(default=550_000, ge=0, le=1_000_000)


class MessageOut(BaseModel):
    id: str
    order_id: str
    direction: str
    channel: str
    body: str
    status: str
    created_at: str


class ReleaseIn(_Strict):
    reason: str = Field(min_length=1,
                        description="Recorded verbatim in the audit trail.")


class ConfigUpdateIn(_Strict):
    gross_margin_rate: Optional[str] = None
    packaging: Optional[str] = None
    forward_freight: Optional[str] = None
    failed_attempt_fee: Optional[str] = None
    return_freight: Optional[str] = None
    goodwill_cost: Optional[str] = None
    gateway_fee_rate: Optional[str] = None
    max_incentive: Optional[str] = None
    monthly_incentive_budget: Optional[str] = None
    auto_cancel_enabled: Optional[bool] = None
    value_review_threshold: Optional[str] = None
    mode: Optional[str] = None
    max_hold_minutes: Optional[int] = Field(default=None, gt=0, le=10_080)
    reply_window_hours: Optional[int] = Field(default=None, gt=0, le=168)
    decision_latency_budget_ms: Optional[int] = Field(default=None, gt=0,
                                                    le=600_000)
    quiet_hours_start: Optional[int] = Field(default=None, ge=0, le=23)
    quiet_hours_end: Optional[int] = Field(default=None, ge=0, le=23)
    tz_offset_minutes: Optional[int] = Field(default=None, ge=-720, le=840)
    max_paid_actions_per_order: Optional[int] = Field(default=None, ge=1,
                                                    le=100)
    max_messages_per_buyer_24h: Optional[int] = Field(default=None, ge=0,
                                                    le=100)
    default_channel: Optional[str] = None
    origin_pincode: Optional[str] = None
    holdout_rate_percent: Optional[int] = Field(default=None, ge=0, le=50)
    retention_days: Optional[int] = Field(default=None, ge=0, le=36_500)
    prepaid_enabled: Optional[bool] = None


class ConsentIn(_Strict):
    """Record a buyer's consent, withdrawal, or opt-out of all contact."""

    phone: str = Field(min_length=1)
    channel: Optional[str] = None
    granted: Optional[bool] = None
    never_contact: bool = False

    @model_validator(mode="after")
    def _says_something(self) -> "ConsentIn":
        if not self.never_contact and (self.channel is None
                                       or self.granted is None):
            raise ValueError("supply `channel` and `granted`, or "
                             "`never_contact: true`")
        return self


class WebhookIn(_Strict):
    url: str = Field(min_length=1, max_length=2000)


class ApiKeyCreateIn(_Strict):
    role: str = "owner"
    mode: str = "test"
    label: str = ""


class ConfigOut(BaseModel):
    merchant_id: str
    revision: int
    mode: str
    default_channel: str
    gross_margin_bps: int
    packaging_paise: int
    forward_freight_paise: int
    failed_attempt_fee_paise: int
    return_freight_paise: int
    goodwill_cost_paise: int
    gateway_fee_bps: int
    max_incentive_paise: int
    monthly_incentive_budget_paise: int
    max_hold_minutes: int
    reply_window_hours: int
    decision_latency_budget_ms: int
    max_paid_actions_per_order: int
    max_messages_per_buyer_24h: int
    auto_cancel_enabled: bool
    value_review_threshold_paise: int
    quiet_hours_start: int
    quiet_hours_end: int
    tz_offset_minutes: int
    origin_pincode: str
    holdout_rate_percent: int
    retention_days: int
    prepaid_enabled: bool


class ApiKeyOut(BaseModel):
    id: str
    key_prefix: str
    role: str = "owner"
    mode: str
    label: str
    created_at: str
    revoked_at: Optional[str] = None
    plaintext: Optional[str] = None


# ==========================================================================
# responses
# ==========================================================================

class DecisionOut(BaseModel):
    """The answer to "may I print this label", and the arithmetic behind it."""

    order_id: str
    state: str
    mode: str

    #: The field to branch on. True means print the label now.
    release: bool
    held_until: Optional[str] = None

    action: str
    recommended: str
    suppressed: bool = False
    blocked_reason: str = ""

    p_rto_ppm: int = 0
    threshold_ppm: int = 0
    cause: str = "uncertain"
    reason: str = ""
    decision_id: Optional[str] = None
    action_id: Optional[str] = None

    #: True when the release happened because this system failed rather than
    #: because it decided. Surfaced, not hidden: an order that shipped without a
    #: decision must not be counted as one the agent chose to leave alone.
    degraded: bool = False


class OutcomeOut(BaseModel):
    order_id: str
    kind: str
    reported_at: str
    net_paise: int
    net_rupees: str
    lines: List[Dict[str, Any]]
    release: bool = True


class OrderOut(BaseModel):
    """An order and its history, for the console and for support."""

    order_id: str
    external_id: str = ""
    state: str
    mode: str
    value_paise: int
    payment_method: str
    placed_at: str
    held_until: Optional[str] = None
    address: Dict[str, str]
    address_revisions: List[Dict[str, Any]] = Field(default_factory=list)
    transitions: List[Dict[str, Any]] = Field(default_factory=list)
    decisions: List[Dict[str, Any]] = Field(default_factory=list)
    features: List[Dict[str, Any]] = Field(default_factory=list)
    risk_scores: List[Dict[str, Any]] = Field(default_factory=list)
    diagnoses: List[Dict[str, Any]] = Field(default_factory=list)
    actions: List[Dict[str, Any]] = Field(default_factory=list)
    messages: List[Dict[str, Any]] = Field(default_factory=list)
    payment: Optional[Dict[str, Any]] = None
    outcome: Optional[Dict[str, Any]] = None


class ErrorOut(BaseModel):
    """Every error body, including the fail-open one.

    `release` is true only when this system failed (5xx). A rejected request
    (bad key, bad body, unknown order) says nothing about any parcel, so it is
    false: see `docs/API-CONTRACTS.md`, "Release semantics".
    """

    error: str
    detail: str = ""
    release: bool = False
    order_id: Optional[str] = None


class HealthOut(BaseModel):
    status: str
    schema_version: int
    mode: str
    synthetic_data: bool
    build: str
