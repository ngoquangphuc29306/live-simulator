"""Shared data shapes. JSON on the wire is camelCase (spec 6.5, 8.1); money is int VND."""
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class SpecConstraint(Wire):
    key: str
    op: Literal[">=", "<=", "==", "in"]
    value: float | str | list[str]
    weight: float | None = None


class ProductQuery(Wire):
    query: str
    category: str


class HardConstraints(Wire):
    max_total_vnd: int = Field(gt=0)
    operator: Literal["lte"] = "lte"
    include_shipping: Literal[True] = True
    specs: list[SpecConstraint] = []


class Permissions(Wire):
    ask_seller: bool = False
    add_to_cart: bool = False
    place_order: bool = False
    claim_voucher: bool = False


class Limits(Wire):
    max_questions: int = 3
    question_cooldown_s: int = 30
    reply_timeout_s: int = 60
    confirm_timeout_s: int = 300
    max_llm_calls: int = 40


class ShoppingTask(Wire):
    task_id: str
    live_id: str
    shop_id: str | None = None
    product: ProductQuery
    hard: HardConstraints
    soft: list[SpecConstraint] = []
    quantity: int = Field(default=1, ge=1)
    close_mode: Literal["auto_order", "confirm_first"]
    permissions: Permissions
    limits: Limits = Limits()


class TaskState(StrEnum):
    DRAFT = "DRAFT"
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
    seq: int
    live_id: str
    type: str
    occurred_at: datetime
    entity_version: int | None = None
    payload: dict[str, Any] = {}


class Fact(Wire):
    product_id: str
    attribute: str
    value: float | str | list[str]
    source: Literal["cart", "shop_reply", "transcript", "viewer"]
    evidence_event_id: str
    evidence_text: str | None = None
    observed_at: datetime
    status: Literal["observed", "verified", "conflicted", "stale"]


class CartItem(Wire):
    live_product_id: str
    product_id: str
    variant_id: str | None = None
    name: str
    attributes: dict[str, Any] = {}
    price: int
    original_price: int
    stock: int
    is_pinned: bool = False
    version: int


class Quote(Wire):
    subtotal: int
    discount: int
    shipping_fee: int
    total: int
    voucher_applied: str | None = None
    reasons: list[str] = []
    price_version: str
    expires_at: datetime


class Question(Wire):
    question_id: str
    live_product_id: str
    attribute: str
    text: str
    comment_id: str | None = None
    asked_at: datetime
    status: Literal["waiting", "answered", "timeout"] = "waiting"


class ResolvedLink(Wire):
    type: Literal["live", "shop"]
    live_id: str | None = None
    shop_id: str
    status: str | None = None


class Order(Wire):
    order_id: str
    status: str
    total: int


class GrantInfo(Wire):
    grant_token: str
    account_id: str
    scopes: list[str]
    limits: dict[str, Any] = {}
    expires_at: datetime
