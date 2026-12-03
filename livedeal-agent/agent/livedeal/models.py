"""Shared data shapes. JSON on the wire is camelCase (spec 6.5, 8.1); money is int VND."""
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictFloat, StrictStr
from pydantic.alias_generators import to_camel


class Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class SpecConstraint(Wire):
    key: str
    op: Literal[">=", "<=", ">", "<", "==", "in"]
    value: StrictFloat | StrictStr | list[StrictStr]


class ProductQuery(Wire):
    query: str
    category: str | None = None
    target_live_product_id: str | None = None
    target_product_id: str | None = None


class HardConstraints(Wire):
    max_unit_price_vnd: int | None = Field(default=None, gt=0)
    max_total_vnd: int = Field(gt=0)
    operator: Literal["lte"] = "lte"
    include_shipping: Literal[True] = True
    specs: list[SpecConstraint] = Field(default_factory=list)


class Permissions(Wire):
    ask_seller: bool = False
    add_to_cart: bool = False
    place_order: bool = False
    claim_voucher: bool = False


class Limits(Wire):
    reply_cooldown_s: int = Field(default=3, ge=0)
    max_questions: int = Field(default=3, ge=0)
    max_mission_questions: int | None = Field(default=None, ge=0, le=32)
    max_objective_attempts: int = Field(default=2, ge=1, le=4)
    question_cooldown_s: int = 30
    question_cooldown_after_answer_s: int = 5
    reply_timeout_s: int = 60
    confirm_timeout_s: int = 300
    max_llm_calls: int = 40
    max_listen_minutes: int = 60
    over_budget_ask_margin_pct: float = 0.20


class CandidateBuyerFact(Wire):
    shopping_context: bool = Field(default=False, description=(
        "True only for a minimal verbatim phrase explicitly stating a non-sensitive product preference, "
        "purpose, quantity or requirement. Preserve negation. False for inferred facts, private details, "
        "financial limits, identity, credentials, health, addresses, employers or contact details."
    ))
    content: str = Field(min_length=1, max_length=180)
    quote: str = Field(min_length=1, max_length=240)
    kind: Literal["explicit", "inferred"] = "explicit"


class BuyerFact(CandidateBuyerFact):
    fact_id: str
    provenance: Literal["request", "buyer", "legacy"]
    public_text: str | None = Field(default=None, max_length=150)


class PaymentDelegation(Wire):
    method: Literal["COD", "MoMo"]
    max_amount_vnd: int = Field(gt=0)
    expires_at: AwareDatetime
    revoked: bool = False

    def permits(self, method: str, total: int, now: datetime) -> bool:
        return not self.revoked and self.method == method and 0 < total <= self.max_amount_vnd and now < self.expires_at


class ShoppingTask(Wire):
    payment_delegation: PaymentDelegation | None = None
    buyer_facts: list[BuyerFact] = Field(default_factory=list, max_length=32)
    unresolved_requirements: list[str] = Field(default_factory=list)

    shared_household_size: int | None = Field(default=None, ge=1, le=99, strict=True)
    task_id: str
    live_id: str
    shop_id: str | None = None
    product: ProductQuery
    hard: HardConstraints
    soft: list[SpecConstraint] = Field(default_factory=list)
    quantity: int = Field(default=1, ge=1)
    close_mode: Literal["auto_order", "confirm_first"]
    permissions: Permissions
    limits: Limits = Field(default_factory=Limits)
    deadline_at: datetime | None = None
    interactive_mode: bool = False


class TaskState(StrEnum):
    DRAFT = "DRAFT"
    SCHEDULED = "SCHEDULED"
    WATCHING = "WATCHING"
    EVALUATING = "EVALUATING"
    WAITING_REPLY = "WAITING_REPLY"
    ASKING_USER = "ASKING_USER"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    ORDERING = "ORDERING"
    ORDERED = "ORDERED"
    CANCELLED = "CANCELLED"
    ENDED = "ENDED"


class Event(Wire):
    schema_version: str
    event_id: str
    seq: int | None = None
    cursor: str | None = None
    live_id: str
    type: str
    occurred_at: datetime
    entity_version: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class Fact(Wire):
    live_product_id: str
    attribute: str
    value: float | str | list[str]
    source: Literal["cart", "seller_speech", "description", "user_confirmed_speech"]
    evidence_event_id: str
    evidence_text: str | None = None
    observed_at: datetime
    status: Literal["observed", "verified", "conflicted", "stale"]


class ApproxObservation(Wire):
    observation_id: str
    live_product_id: str
    attribute: str
    value: float | str
    quote: str
    speech_id: str
    observed_at: datetime


class Live(Wire):
    live_id: str
    shop_id: str
    shop_name: str
    host_id: str | None = None
    host_name: str | None = None
    title: str
    status: Literal["scheduled", "live", "ended"]
    scheduled_start_time: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    thumbnail_url: str | None = None
    tags: list[str] = Field(default_factory=list)


class Creator(Wire):
    creator_id: str
    kind: Literal["host", "shop"]
    name: str
    shop_id: str
    shop_name: str
    avatar_url: str | None = None
    rating: float | None = None
    active_live_count: int = 0
    upcoming_live_count: int = 0
    tags: list[str] = Field(default_factory=list)


class CategorySummary(Wire):
    category_id: str = ""
    name: str
    slug: str = ""
    parent_category_id: str | None = None


class FavoriteCreator(Wire):
    creator_id: str
    kind: Literal["host", "shop"] = "host"
    name: str
    shop_id: str
    shop_name: str
    added_at: datetime | None = None


class BuyerPreferences(Wire):
    account_id: str
    favorite_creators: list[FavoriteCreator] = Field(default_factory=list)
    preferred_categories: list[str] = Field(default_factory=list)
    default_max_total_vnd: int | None = None
    default_close_mode: Literal["auto_order", "confirm_first"] = "confirm_first"
    preferred_payment_method: Literal["COD", "MoMo"] = "COD"
    preferred_specs: dict[str, str | int | float] = Field(default_factory=dict)
    style_notes: list[str] = Field(default_factory=list)
    recent_purchases: list[dict[str, Any]] = Field(default_factory=list)
    learned_stats: dict[str, Any] = Field(default_factory=dict)


class CartItem(Wire):
    live_product_id: str
    product_id: str
    variant_id: str | None = None
    name: str
    category: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    price: int
    original_price: int
    stock: int
    is_pinned: bool = False
    version: int


class Voucher(Wire):
    voucher_id: str
    code: str
    type: Literal["FixedAmount", "Percentage"]
    value: int
    max_value: int | None = None
    min_order_amount: int
    starts_at: datetime
    ends_at: datetime
    remaining: int
    livestream_id: str | None = None
    target_account_id: str | None = None
    in_wallet: bool | None = None


class Snapshot(Wire):
    cursor: str
    live: Live
    items: list[CartItem] = Field(default_factory=list)
    vouchers: list[Voucher] = Field(default_factory=list)


class QuoteLine(Wire):
    live_product_id: str
    unit_price: int
    quantity: int
    stock: int
    version: int


class Quote(Wire):
    subtotal: int
    discount: int
    shipping_fee: int
    total: int
    voucher_applied: str | None = None
    reasons: list[str] = Field(default_factory=list)
    expires_at: datetime
    lines: list[QuoteLine] = Field(default_factory=list)


QuestionIntent = Literal["ask", "clarify", "reask_with_name", "answer_seller", "resolve_reference", "follow_up", "request_recommendation"]


class Question(Wire):
    question_id: str
    live_product_id: str
    attribute: str
    attributes: list[str] = Field(default_factory=list)
    text: str
    reply_to_speech_id: str | None = None
    answered_attributes: list[str] = Field(default_factory=list)
    comment_id: str | None = None
    asked_at: datetime
    status: Literal["waiting", "answered", "timeout"] = "waiting"
    kind: QuestionIntent = "ask"
    source_observation_id: str | None = None
    reply_deadline: datetime | None = None
    extended: bool = False

    def record_answers(self, attributes: set[str]) -> "Question":
        requested = set(self.attributes or [self.attribute])
        answered = set(self.answered_attributes) | (requested & attributes)
        return self.model_copy(update={
            "answered_attributes": sorted(answered),
            "status": "answered" if requested <= answered else "waiting",
        })

    def deadline(self, reply_timeout_s: int) -> datetime:
        if self.reply_deadline is not None:
            return self.reply_deadline
        return self.asked_at + timedelta(seconds=reply_timeout_s)


class ResolvedLink(Wire):
    type: Literal["live", "shop"]
    live_id: str | None = None
    shop_id: str
    status: str | None = None


class Order(Wire):
    order_id: str
    order_code: str
    operation_id: str
    status: str
    total: int
    payment_method: str = "COD"
    payment_status: str = "Pending"
    payment_transaction_id: str | None = None
    created_at: datetime


class GrantInfo(Wire):
    grant_token: str
    account_id: str
    scopes: list[str]
    limits: dict[str, Any] = Field(default_factory=dict)
    expires_at: datetime


class MediaToken(Wire):
    url: str
    token: str
    identity: str
    host_identity: str
    expires_at: datetime


class SellerSpeech(Wire):
    speech_id: str
    text: str
    started_at: datetime
    ended_at: datetime
    pinned_live_product_id: str | None = None
    epoch: str | None = None
    seq: int | None = None
    gap: bool = False
    gap_reason: Literal["OVERFLOW", "STT_FAILED", "STT_TIMEOUT", "DISCONNECTED", "RESTART"] | None = None


class Offer(Wire):
    quote: Quote
    voucher_code: str | None = None


class ConfirmCard(Wire):
    card_id: str
    live_product_id: str
    offer: Offer
    total: int
    expires_at: datetime
    evidence: list[str] = Field(default_factory=list)


class WorldModel(Wire):
    live: Live | None = None
    cart: dict[str, CartItem] = Field(default_factory=dict)
    pinned: str | None = None
    pinned_history: list[tuple[datetime, str | None]] = Field(default_factory=list)
    live_vouchers: dict[str, Voucher] = Field(default_factory=dict)
    live_status: str = "live"


class InboxItem(Wire):
    kind: Literal["snapshot", "event", "speech", "timer", "user"]
    payload: Any
    received_at: datetime


class Decision(Wire):
    action: Literal["STOP", "WAIT", "ASK_SELLER", "ANSWER_SELLER", "DISCUSS_PRODUCT", "ASK_USER", "PROPOSE", "PLACE_ORDER", "NOTIFY"]
    live_product_id: str | None = None
    attribute: str | None = None
    attributes: list[str] = Field(default_factory=list)
    offer: Offer | None = None
    reason_code: str
    data: dict[str, Any] = Field(default_factory=dict)
