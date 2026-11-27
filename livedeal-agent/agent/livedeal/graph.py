"""LangGraph StateGraph for a single shopping task (B7a skeleton; full nodes completed in B7)."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

from livedeal.models import (
    CartItem,
    ConfirmCard,
    Decision,
    Event,
    Fact,
    HardConstraints,
    InboxItem,
    Limits,
    Live,
    MediaToken,
    Offer,
    Order,
    Permissions,
    ProductQuery,
    Question,
    Quote,
    QuoteLine,
    ShoppingTask,
    Snapshot,
    SpecConstraint,
    TaskState,
    Voucher,
    WorldModel,
)

SEEN_EVENT_LIMIT = 500

ALLOWED_MSGPACK_MODULES = [
    ("livedeal.models", name)
    for name in (
        "CartItem",
        "ConfirmCard",
        "Decision",
        "Event",
        "Fact",
        "HardConstraints",
        "InboxItem",
        "Limits",
        "Live",
        "MediaToken",
        "Offer",
        "Order",
        "Permissions",
        "ProductQuery",
        "Question",
        "Quote",
        "QuoteLine",
        "SellerSpeech",
        "ShoppingTask",
        "Snapshot",
        "SpecConstraint",
        "TaskState",
        "Voucher",
        "WorldModel",
    )
]


def make_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_MSGPACK_MODULES)


class AgentState(TypedDict, total=False):
    task: ShoppingTask
    status: TaskState
    world: WorldModel
    facts: list[Fact]
    questions: list[Question]
    card: ConfirmCard | None
    user_question: dict[str, Any] | None
    order: dict[str, Any] | None
    stopped: bool
    sse_cursor: str | None
    seen_event_ids: list[str]
    llm_calls: int
    quote_cache: dict[str, Any]
    added_cart_item_ids: list[str]
    cart_add_counts: dict[str, int]
    order_attempt: int
    pending_order: dict[str, Any] | None
    listen_started_at: datetime | None
    recent_speech: list[str]
    notified_out_of_questions: bool
    reask_with_name: list[str]
    evaluations: dict[str, dict[str, Any]]
    offers: dict[str, Offer]
    item: InboxItem | None
    decision: Decision | None
    reasons: list[str]


@dataclass
class GraphDeps:
    client: Any
    llm: Any = None
    gateway: Any = None
    trace: Any = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


def initial_state(task: ShoppingTask) -> AgentState:
    return {
        "task": task,
        "status": TaskState.WATCHING,
        "world": WorldModel(),
        "facts": [],
        "questions": [],
        "card": None,
        "user_question": None,
        "order": None,
        "stopped": False,
        "sse_cursor": None,
        "seen_event_ids": [],
        "llm_calls": 0,
        "quote_cache": {},
        "added_cart_item_ids": [],
        "cart_add_counts": {},
        "order_attempt": 1,
        "pending_order": None,
        "listen_started_at": None,
        "recent_speech": [],
        "notified_out_of_questions": False,
        "reask_with_name": [],
        "evaluations": {},
        "offers": {},
        "item": None,
        "decision": None,
        "reasons": [],
    }


def _record_seen(seen: list[str], event_id: str) -> list[str]:
    updated = [*seen, event_id]
    if len(updated) > SEEN_EVENT_LIMIT:
        updated = updated[-SEEN_EVENT_LIMIT:]
    return updated


def _apply_snapshot_basic(world: WorldModel, snap: Snapshot, received_at: datetime) -> WorldModel:
    cart = {i.live_product_id: i for i in snap.items}
    pinned = next((i.live_product_id for i in snap.items if i.is_pinned), None)
    history = list(world.pinned_history)
    if pinned != world.pinned or not history:
        history.append((received_at, pinned))
    return WorldModel(
        live=snap.live,
        cart=cart,
        pinned=pinned,
        pinned_history=history,
        live_vouchers={v.code: v for v in snap.vouchers},
        live_status=snap.live.status,
    )


def _apply_event_basic(world: WorldModel, ev: Event, received_at: datetime) -> WorldModel:
    cart = dict(world.cart)
    vouchers = dict(world.live_vouchers)
    pinned = world.pinned
    history = list(world.pinned_history)
    live_status = world.live_status
    live = world.live

    if ev.type == "LIVE_STARTED":
        live_status = "live"
        if live is not None:
            live = live.model_copy(update={"status": "live"})
    elif ev.type == "LIVE_ENDED":
        live_status = "ended"
        if live is not None:
            live = live.model_copy(update={"status": "ended"})
    elif ev.type in ("LIVE_PRODUCT_ADDED", "LIVE_PRODUCT_CHANGED"):
        raw_item = ev.payload.get("item")
        if raw_item:
            ci = CartItem.model_validate(raw_item)
            existing = cart.get(ci.live_product_id)
            if existing is None or ci.version > existing.version:
                cart[ci.live_product_id] = ci
                if ci.is_pinned:
                    if pinned != ci.live_product_id:
                        pinned = ci.live_product_id
                        history.append((received_at, pinned))
                elif pinned == ci.live_product_id:
                    pinned = None
                    history.append((received_at, None))
    elif ev.type == "LIVE_PRODUCT_REMOVED":
        lp_id = ev.payload.get("liveProductId")
        if lp_id:
            cart.pop(lp_id, None)
            if pinned == lp_id:
                pinned = None
                history.append((received_at, None))
    elif ev.type == "LIVE_VOUCHER_STARTED":
        raw_v = ev.payload.get("voucher")
        if raw_v:
            v = Voucher.model_validate(raw_v)
            vouchers[v.code] = v
    elif ev.type == "LIVE_VOUCHER_ENDED":
        code = ev.payload.get("code")
        if code:
            vouchers.pop(code, None)

    return WorldModel(
        live=live,
        cart=cart,
        pinned=pinned,
        pinned_history=history,
        live_vouchers=vouchers,
        live_status=live_status,
    )


def build_graph(deps: GraphDeps, checkpointer=None):
    """Builds the perceive -> evaluate -> decide -> act StateGraph (B7a skeleton)."""

    async def perceive(state: AgentState) -> dict[str, Any]:
        item = state.get("item")
        if item is None:
            return {}
        world = state.get("world") or WorldModel()
        patch: dict[str, Any] = {}

        if item.kind == "snapshot":
            snap = item.payload if isinstance(item.payload, Snapshot) else Snapshot.model_validate(item.payload)
            patch["world"] = _apply_snapshot_basic(world, snap, item.received_at)
            patch["sse_cursor"] = snap.cursor
            if snap.live.status == "ended":
                patch["stopped"] = True
        elif item.kind == "event":
            ev = item.payload if isinstance(item.payload, Event) else Event.model_validate(item.payload)
            seen = list(state.get("seen_event_ids") or [])
            if ev.event_id in seen:
                return {"reasons": ["DUPLICATE_EVENT"]}
            patch["seen_event_ids"] = _record_seen(seen, ev.event_id)
            if ev.cursor is not None:
                patch["sse_cursor"] = ev.cursor
            patch["world"] = _apply_event_basic(world, ev, item.received_at)
            if ev.type in ("LIVE_ENDED", "GRANT_REVOKED"):
                patch["stopped"] = True
        elif item.kind == "user":
            payload = item.payload or {}
            if payload.get("type") == "USER_STOPPED":
                patch["stopped"] = True
        elif item.kind == "timer":
            payload = item.payload or {}
            if payload.get("type") == "TASK_DEADLINE":
                patch["stopped"] = True

        return patch

    async def evaluate_node(state: AgentState) -> dict[str, Any]:
        return {}

    async def decide_node(state: AgentState) -> dict[str, Any]:
        if state.get("stopped"):
            return {"decision": Decision(action="STOP", reason_code="STOPPED")}
        return {"decision": Decision(action="WAIT", reason_code="WATCHING")}

    async def act_node(state: AgentState) -> dict[str, Any]:
        decision = state.get("decision")
        if decision and decision.action == "STOP":
            current = state.get("status", TaskState.WATCHING)
            next_status = current if current in (TaskState.ORDERED, TaskState.CANCELLED) else TaskState.ENDED
            return {"status": next_status, "item": None}
        return {"item": None}

    builder = StateGraph(AgentState)
    builder.add_node("perceive", perceive)
    builder.add_node("evaluate", evaluate_node)
    builder.add_node("decide", decide_node)
    builder.add_node("act", act_node)
    builder.add_edge(START, "perceive")
    builder.add_edge("perceive", "evaluate")
    builder.add_edge("evaluate", "decide")
    builder.add_edge("decide", "act")
    builder.add_edge("act", END)
    return builder.compile(checkpointer=checkpointer)
