"""Full LangGraph StateGraph for a single shopping task (Spec 8.2, 8.3, 8.6; Plan B Task B7).

Node layout:
  START -> perceive -> evaluate -> decide
    - PLACE_ORDER -> prepare_order -> send_order -> END  (2 nodes so pending_order is checkpointed before HTTP!)
    - RECONCILE   -> reconcile_order -> (send_order -> END | END)
    - else        -> act -> END
"""
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

from livedeal.dialogue_memory import outgoing, pending_requests, public_facts
from livedeal.buyer_context import buyer_statement, task_facts
from livedeal.config import Settings
from livedeal.constraints import evaluate as evaluate_constraints
from livedeal.constraints import quote_budget_failure
from livedeal.context import build_dialogue_context, plan_dialogue
from livedeal.gateway import MAX_LLM_CALLS_PER_TURN, ToolGateway, payment_authorized, verified_receipt
from livedeal.llm import LlmCallMeter, budget_refill, new_budget as create_llm_budget
from livedeal.models import (
    CartItem,
    ConfirmCard,
    Decision,
    Event,
    Fact,
    InboxItem,
    Offer,
    Question,
    SellerSpeech,
    ShoppingTask,
    Snapshot,
    TaskState,
    WorldModel,
)
from livedeal.perception import (
    _named_items_in_text,
    apply_event,
    apply_snapshot,
    extract_seller_observations,
    match_answer,
    may_change_a_spec,
    merge_fact,
    resolve_product,
    should_understand,
    transcript_turn,
    dialogue_quote_sources,
    switched_pin_with_open_question,
    understand_seller_turn,
    verify_understanding,
)
from livedeal.platform_client import PlatformError
from livedeal.policy import (
    ActionSpace,
    ProposedAction,
    action_key,
    guard,
    legacy_dialogue,
    make_outcome,
    refresh_blocked,
    validate_dialogue_action,
)
from livedeal.pricing import choose_best_offers, drop_voucher

SEEN_EVENT_LIMIT = 500
SEEN_SPEECH_LIMIT = 500
SPEECH_LOG_MAX = 8
WAIT_EXTENSION_S = 30
MAX_REPLANS_PER_TURN = 1
RECONCILE_STOPPED_MAX_S = 120
BACKLOG_RECHECK_S = 1.0
AUDIO_CATCHUP_MAX_S = 45

_GATEWAY_CODES = frozenset({
    "CONTEXT_CHANGED",
    "TASK_STOPPED",
    "PERMISSION_DENIED",
    "ITEM_NOT_PINNED",
    "NO_ATTRIBUTE",
    "MAX_QUESTIONS_REACHED",
    "MAX_ATTRIBUTE_QUESTIONS",
    "COOLDOWN_ACTIVE",
})

ALLOWED_MSGPACK_MODULES = [
    ("livedeal.models", name)
    for name in (
        "ApproxObservation",
        "BuyerPreferences",
        "BuyerFact",
        "PaymentDelegation",
        "CartItem",
        "ConfirmCard",
        "Creator",
        "Decision",
        "Event",
        "Fact",
        "FavoriteCreator",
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

PERMISSION_TO_SCOPE = {
    "ask_seller": "live.comment",
    "add_to_cart": "cart.write",
    "place_order": "order",
    "claim_voucher": "voucher.claim",
}


def make_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_MSGPACK_MODULES)


class AgentState(TypedDict, total=False):
    adaptive_mission: bool
    task: ShoppingTask
    status: TaskState
    world: WorldModel
    facts: list[Fact]
    seller_requests: list[dict[str, Any]]
    seller_commitments: list[dict[str, Any]]
    agent_comments: list[dict[str, Any]]
    open_question_count: int
    last_seller_reply: dict[str, str] | None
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
    last_payment_outcome: dict[str, Any] | None
    reconcile_started_at: str | None
    listen_started_at: datetime | None
    recent_speech: list[str]
    speech_log: list[dict[str, Any]]
    speech_applied: dict[str, Any] | None
    seen_speech: list[str]
    blocked_actions: dict[str, dict[str, Any]]
    last_outcomes: list[dict[str, Any]]
    plan_signature: str | None
    replan_pending: bool
    llm_budget: dict[str, Any]
    shadow_budget: dict[str, Any]
    gate_since: str | None
    gated_confirm: dict[str, Any] | None
    next_dialogue_at: str | None
    proposed_action: dict[str, Any] | None
    replans_this_turn: int
    turn_llm_calls: int
    notified_out_of_questions: bool
    declined_permissions: list[str]
    reask_with_name: list[str]
    pending_approx: list[dict[str, Any]]
    allowed_unpinned_ids: list[str]
    asked_pick_signature: str | None
    asked_over_budget: dict[str, int]
    evaluations: dict[str, dict[str, Any]]
    offers: dict[str, Offer]
    touched_ids: list[str]
    confirmed_order: dict[str, Any] | None
    dismissed_offers: dict[str, int]
    cleanup_cart: bool
    stop_after_cleanup: bool
    cancel_order_id: str | None
    needs_resend: bool
    needs_dialogue: bool
    needs_replan: bool
    skip_turn: bool
    item: InboxItem | None
    decision: Decision | None
    reasons: list[str]


@dataclass
class GraphDeps:
    client: Any
    llm: Any = None
    gateway: ToolGateway | None = None
    trace: Any = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    speech_needs_confirm: bool | None = None
    grant_scopes: set[str] | None = None
    audio_watermark: Callable[[dict[str, Any]], datetime | None] = lambda _s: None
    audio_mode: Literal["off", "on"] = "off"
    dialogue_mode: Literal["legacy", "shadow", "adaptive"] = "legacy"
    transcript_pending: Callable[[dict[str, Any]], bool] = lambda _s: False
    audio_pending: Callable[[dict[str, Any]], bool] = lambda _s: False
    inbox_pending: Callable[[], int] = lambda: 0
    llm_budget_capacity: int = 30
    llm_budget_refill_per_min: float = 4.0
    llm_budget_reserve_p0: int = 10
    allowed_payment_methods: set[str] | None = None
    momo_provider: Any = None


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def gate_check(state: dict[str, Any], deps: GraphDeps, now: datetime) -> str | None:
    """Transaction gate: ensures all audio earlier than decision time T0 (gate_since) is applied before acting."""
    if deps.audio_mode == "off":
        return None
    watermark = deps.audio_watermark(state)
    if watermark is None:
        target = (state.get("decision") or Decision(action="WAIT", reason_code="WATCHING")).live_product_id
        depends_on_audio = any(f.source in ("seller_speech", "user_confirmed_speech") and f.status == "verified"
                               and (not target or f.live_product_id == target) for f in state.get("facts", []))
        if not depends_on_audio:
            return None
    now_utc = _ensure_utc(now)
    w_utc = _ensure_utc(watermark) if watermark else None
    raw_since = state.get("gate_since")
    t0 = _ensure_utc(datetime.fromisoformat(raw_since)) if raw_since else now_utc
    if w_utc is not None and w_utc >= t0:
        return None
    if (now_utc - t0).total_seconds() >= AUDIO_CATCHUP_MAX_S:
        return "AUDIO_NOT_CAUGHT_UP"
    return "SPEECH_NOT_CAUGHT_UP"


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
        "last_payment_outcome": None,
        "reconcile_started_at": None,
        "listen_started_at": None,
        "recent_speech": [],
        "speech_log": [],
        "speech_applied": None,
        "seen_speech": [],
        "blocked_actions": {},
        "last_outcomes": [],
        "plan_signature": None,
        "replan_pending": False,
        "llm_budget": {},
        "shadow_budget": {},
        "gate_since": None,
        "gated_confirm": None,
        "next_dialogue_at": None,
        "proposed_action": None,
        "replans_this_turn": 0,
        "turn_llm_calls": 0,
        "notified_out_of_questions": False,
        "declined_permissions": [],
        "reask_with_name": [],
        "pending_approx": [],
        "allowed_unpinned_ids": [],
        "asked_pick_signature": None,
        "asked_over_budget": {},
        "evaluations": {},
        "offers": {},
        "touched_ids": [],
        "confirmed_order": None,
        "dismissed_offers": {},
        "cleanup_cart": False,
        "stop_after_cleanup": False,
        "cancel_order_id": None,
        "needs_resend": False,
        "needs_dialogue": False,
        "needs_replan": False,
        "skip_turn": False,
        "item": None,
        "decision": None,
        "reasons": [],
    }


def _append_outcome(outcomes: list[dict[str, Any]], outcome: dict[str, Any]) -> list[dict[str, Any]]:
    return [*outcomes, outcome][-5:]


def _compute_next_dialogue_at(
    space: ActionSpace | None,
    blocked: dict[str, dict[str, Any]],
    *,
    wait_s: int | None = None,
    keep_existing_at: str | None = None,
    now: datetime,
) -> str | None:
    now_utc = _ensure_utc(now)
    candidates: list[datetime] = []
    if space is not None:
        space_keys = {c.action_key for c in space.candidates}
        for c in space.candidates:
            out = c.outcome
            if c.status == "blocked" and isinstance(out, dict) and out.get("retry") == "transient" and out.get("retry_at"):
                try:
                    candidates.append(_ensure_utc(datetime.fromisoformat(out["retry_at"])))
                except ValueError:
                    pass
        for ak, out in (blocked or {}).items():
            if ak in space_keys and isinstance(out, dict) and out.get("retry") == "transient" and out.get("retry_at"):
                try:
                    candidates.append(_ensure_utc(datetime.fromisoformat(out["retry_at"])))
                except ValueError:
                    pass
    if wait_s is not None and wait_s > 0:
        candidates.append(now_utc + timedelta(seconds=wait_s))
    if keep_existing_at:
        try:
            existing_dt = _ensure_utc(datetime.fromisoformat(keep_existing_at))
            if existing_dt > now_utc:
                candidates.append(existing_dt)
        except ValueError:
            pass
    if not candidates:
        return None
    return min(candidates).isoformat()


def _record_seen(seen: list[str], event_id: str) -> list[str]:
    updated = [*seen, event_id]
    if len(updated) > SEEN_EVENT_LIMIT:
        updated = updated[-SEEN_EVENT_LIMIT:]
    return updated


async def _log_trace(
    deps: GraphDeps,
    task_id: str,
    node: str,
    reason_code: str,
    evidence: list[str],
    data: dict[str, Any],
    started_mono: float,
) -> None:
    if deps.trace is None:
        return
    latency_ms = int((time.monotonic() - started_mono) * 1000)
    try:
        await deps.trace.log(task_id, node, reason_code, evidence, data, latency_ms)
    except Exception:
        pass


def _collect_evidence(item: CartItem, facts: list[Fact]) -> list[str]:
    evidence: list[str] = []
    for k, v in item.attributes.items():
        evidence.append(f"catalog:{k}={v}")
    for f in facts:
        if f.live_product_id == item.live_product_id and f.status == "verified" and f.source in ("seller_speech", "user_confirmed_speech"):
            quote = f.evidence_text or str(f.value)
            evidence.append(f"seller_speech:{f.attribute}={f.value} ({quote})")
    return evidence


def _all_non_budget_pass(ev_dict: dict[str, Any]) -> bool:
    return (
        ev_dict.get("category") == "PASS"
        and ev_dict.get("stock") == "PASS"
        and not ev_dict.get("missing")
        and all(v == "PASS" for v in (ev_dict.get("specs") or {}).values())
    )


def _offer_economics(quote):
    lines = [(line.live_product_id, line.quantity, line.unit_price) for line in quote.lines]
    return lines, quote.subtotal, quote.discount, quote.shipping_fee, quote.voucher_applied, quote.total


async def _revalidate_confirm_card(
    *,
    deps: GraphDeps,
    task: ShoppingTask,
    world: WorldModel,
    facts: list[Fact],
    quote_cache: dict[str, Any],
    card: ConfirmCard,
    now: datetime,
    stopped: bool,
    expected_total: int | None = None,
) -> tuple[dict[str, Any] | None, str | None, bool, bool]:
    """Revalidates an active ConfirmCard against expiry, live/task state, permissions, constraints, and a fresh quote."""
    if _ensure_utc(now) >= _ensure_utc(card.expires_at):
        return None, "CARD_EXPIRED", False, False
    if expected_total is not None and card.total != expected_total:
        return None, "CONFIRM_TOTAL_CHANGED", False, False
    if stopped or world.live_status != "live":
        return None, "TASK_OR_LIVE_STOPPED", False, False
    if not task.permissions.place_order:
        return None, "PERMISSION_DENIED", False, False
    if card.live_product_id not in world.cart:
        return None, "ITEM_REMOVED", False, False

    ci = world.cart[card.live_product_id]
    re_eval = evaluate_constraints(task, ci, facts, None)
    if (
        re_eval.category != "PASS"
        or re_eval.stock != "PASS"
        or re_eval.missing
        or any(v != "PASS" for v in re_eval.specs.values())
    ):
        return None, "CONSTRAINT_NO_LONGER_MET", False, False

    try:
        fresh_quote = await deps.client.quote(
            task.live_id,
            [{"liveProductId": ci.live_product_id, "quantity": task.quantity}],
            voucher_code=card.offer.voucher_code,
        )
    except PlatformError as exc:
        stop_auth = exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED")
        return None, f"QUOTE_ERROR:{exc.code}", stop_auth, False

    voucher_broken = card.offer.voucher_code is not None and (
        fresh_quote.voucher_applied != card.offer.voucher_code
        or any(r.startswith("VOUCHER_INVALID:") for r in fresh_quote.reasons)
    )
    authorized = card.offer.quote
    if (
        voucher_broken
        or _offer_economics(fresh_quote) != _offer_economics(authorized)
        or _ensure_utc(now) >= _ensure_utc(fresh_quote.expires_at)
        or fresh_quote.total != card.total
        or quote_budget_failure(task, ci.live_product_id, fresh_quote)
    ):
        if card.offer.voucher_code:
            drop_voucher(quote_cache, card.offer.voucher_code)
        quote_cache.clear()
        return None, "CONFIRM_TOTAL_CHANGED", False, True

    return (
        {
            "card_id": card.card_id,
            "live_product_id": ci.live_product_id,
            "offer": Offer(quote=fresh_quote, voucher_code=card.offer.voucher_code),
        },
        None,
        False,
        False,
    )


def build_graph(deps: GraphDeps, checkpointer=None):
    """Builds the full LiveDeal StateGraph with separate prepare_order and send_order nodes."""
    gateway = deps.gateway or ToolGateway(
        deps.client,
        llm=deps.llm,
        trace=deps.trace,
        momo_provider=deps.momo_provider,
        allowed_payment_methods=deps.allowed_payment_methods,
        now=deps.now,
    )
    effective_allowed_methods = (
        gateway.allowed_payment_methods
        if gateway.allowed_payment_methods is not None
        else deps.allowed_payment_methods
    )

    async def perceive(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        item = state.get("item")
        now = deps.now()

        # Reset per-turn transient flags & refresh blocked_actions lifecycle at start of turn
        patch: dict[str, Any] = {
            "touched_ids": [],
            "confirmed_order": None,
            "cleanup_cart": False,
            "stop_after_cleanup": False,
            "cancel_order_id": None,
            "needs_resend": False,
            "needs_dialogue": False,
            "needs_replan": False,
            "skip_turn": False,
            "proposed_action": None,
            "replans_this_turn": 0,
            "turn_llm_calls": 0,
            "adaptive_mission": deps.dialogue_mode == "adaptive",
        }
        if deps.grant_scopes is not None:
            restrictions = {name: False for name, scope in PERMISSION_TO_SCOPE.items()
                            if getattr(task.permissions, name) and scope not in deps.grant_scopes}
            if restrictions:
                task = task.model_copy(update={"permissions": task.permissions.model_copy(update=restrictions)})
                patch["task"] = task
        prev_blocked = dict(state.get("blocked_actions") or {})
        if prev_blocked:
            refreshed = refresh_blocked(prev_blocked, state, now=now)
            if refreshed != prev_blocked:
                patch["blocked_actions"] = refreshed
        if item is None:
            return patch

        world = (state.get("world") or WorldModel()).model_copy(deep=True)
        facts = list(state.get("facts") or [])
        questions = list(state.get("questions") or [])
        quote_cache = dict(state.get("quote_cache") or {})
        reasons: list[str] = []
        reason_code = f"PERCEIVE_{item.kind.upper()}"
        evidence: list[str] = []
        trace_data: dict[str, Any] = {"kind": item.kind}

        if item.kind == "snapshot":
            snap = item.payload if isinstance(item.payload, Snapshot) else Snapshot.model_validate(item.payload)
            apply_snapshot(world, snap, item.received_at)
            if deps.dialogue_mode == "adaptive" and task.deadline_at is None:
                start = max(now, snap.live.scheduled_start_time or now)
                task = task.model_copy(update={"deadline_at": start + timedelta(minutes=task.limits.max_listen_minutes)})
                patch["task"] = task
            patch["world"] = world
            patch["sse_cursor"] = snap.cursor
            patch["touched_ids"] = list(world.cart.keys())
            pinned_ci = world.cart.get(world.pinned) if world.pinned else None
            trace_data.update({
                "live_title": snap.live.title,
                "live_status": snap.live.status,
                "cart_count": len(world.cart),
                "pinned_name": pinned_ci.name if pinned_ci else None,
            })
            if snap.live.status == "scheduled":
                patch["status"] = TaskState.SCHEDULED
            elif snap.live.status == "ended":
                patch["stopped"] = True
                if state.get("status") == TaskState.ORDERING and not state.get("reconcile_started_at"):
                    patch["reconcile_started_at"] = now.isoformat()
            reason_code = "SNAPSHOT_APPLIED"

        elif item.kind == "event":
            ev = item.payload if isinstance(item.payload, Event) else Event.model_validate(item.payload)
            seen = list(state.get("seen_event_ids") or [])
            if ev.event_id in seen:
                patch["skip_turn"] = True
                patch["reasons"] = ["DUPLICATE_EVENT"]
                await _log_trace(deps, task.task_id, "perceive", "DUPLICATE_EVENT", [ev.event_id], {}, t0)
                return patch

            patch["seen_event_ids"] = _record_seen(seen, ev.event_id)
            if ev.cursor is not None:
                patch["sse_cursor"] = ev.cursor

            if ev.type == "LIVE_VOUCHER_STARTED":
                raw_v = ev.payload.get("voucher") or {}
                code = raw_v.get("code")
                if code:
                    drop_voucher(quote_cache, code)
                    patch["quote_cache"] = quote_cache
            elif ev.type == "LIVE_VOUCHER_ENDED":
                code = ev.payload.get("code")
                if code:
                    drop_voucher(quote_cache, code)
                    patch["quote_cache"] = quote_cache
            elif ev.type == "ORDER_STATUS_CHANGED":
                order = dict(state["order"]) if state.get("order") else None
                if order is not None and (
                    order.get("orderId") == ev.payload.get("orderId")
                    or order.get("operationId") == ev.payload.get("operationId")
                ):
                    new_st = ev.payload.get("newStatus")
                    if new_st:
                        order["status"] = new_st
                        patch["order"] = order
                        if new_st == "Cancelled":
                            patch["status"] = TaskState.CANCELLED
            elif ev.type in ("LIVE_ENDED", "GRANT_REVOKED"):
                patch["stopped"] = True
                patch["gate_since"] = None
                patch["gated_confirm"] = None
                if state.get("status") == TaskState.ORDERING and not state.get("reconcile_started_at"):
                    patch["reconcile_started_at"] = now.isoformat()
            elif ev.type == "LIVE_STARTED" and state.get("status") == TaskState.SCHEDULED:
                patch["status"] = TaskState.WATCHING

            touched = apply_event(world, ev, item.received_at)
            if ev.type == "LIVE_STARTED":
                touched = list(world.cart.keys())
            if ev.type in ("LIVE_PRODUCT_ADDED", "LIVE_PRODUCT_CHANGED", "LIVE_PRODUCT_REMOVED"):
                pinned_ci = world.cart.get(world.pinned) if world.pinned else None
                trace_data["pinned_name"] = pinned_ci.name if pinned_ci else None
                if touched and touched[0] in world.cart:
                    trace_data["item_name"] = world.cart[touched[0]].name
            patch["world"] = world
            patch["touched_ids"] = touched
            reason_code = ev.type
            evidence.append(ev.event_id)

        elif item.kind == "speech":
            speech = item.payload if isinstance(item.payload, SellerSpeech) else SellerSpeech.model_validate(item.payload)

            seen_speech = list(state.get("seen_speech") or [])
            applied = state.get("speech_applied")
            is_restart_gap = bool(speech.gap and speech.gap_reason == "RESTART")
            if is_restart_gap:
                # Recovery RESTART gaps MUST NOT be dropped by same-epoch seq<=applied dedup
                # (e.g. rejoining a shared room whose listener stayed on the same epoch with seq>0).
                rkey = f"restart:{speech.speech_id}"
                if rkey in seen_speech:
                    patch["skip_turn"] = True
                    patch["reasons"] = ["DUPLICATE_SPEECH"]
                    await _log_trace(
                        deps,
                        task.task_id,
                        "perceive",
                        "DUPLICATE_SPEECH",
                        [rkey],
                        {"epoch": speech.epoch, "seq": speech.seq, "gap_reason": speech.gap_reason},
                        t0,
                    )
                    return patch
                updated_seen = [*seen_speech, rkey]
                if len(updated_seen) > SEEN_SPEECH_LIMIT:
                    updated_seen = updated_seen[-SEEN_SPEECH_LIMIT:]
                patch["seen_speech"] = updated_seen
                if isinstance(applied, dict) and applied.get("epoch") == speech.epoch and applied.get("seq") is not None:
                    prev_seq = int(applied["seq"])
                    new_seq = max(prev_seq, int(speech.seq or 0))
                    new_end = speech.ended_at
                    prev_end_raw = applied.get("ended_at")
                    if isinstance(prev_end_raw, str):
                        try:
                            prev_end = _ensure_utc(datetime.fromisoformat(prev_end_raw))
                            if prev_end > _ensure_utc(new_end):
                                new_end = prev_end
                        except ValueError:
                            pass
                    patch["speech_applied"] = {
                        "epoch": applied.get("epoch"),
                        "seq": new_seq,
                        "ended_at": new_end.isoformat(),
                    }
                elif speech.epoch is not None and speech.seq is not None and (
                    not isinstance(applied, dict)
                    or applied.get("epoch") != speech.epoch
                    or applied.get("seq") is None
                    or speech.seq > int(applied["seq"])
                ):
                    patch["speech_applied"] = {
                        "epoch": speech.epoch,
                        "seq": speech.seq,
                        "ended_at": speech.ended_at.isoformat(),
                    }
            elif speech.epoch is not None and speech.seq is not None:
                skey = f"{speech.epoch}:{speech.seq}"
                same_epoch_old = (
                    isinstance(applied, dict)
                    and applied.get("epoch") == speech.epoch
                    and applied.get("seq") is not None
                    and speech.seq <= int(applied["seq"])
                )
                if skey in seen_speech or same_epoch_old:
                    patch["skip_turn"] = True
                    patch["reasons"] = ["DUPLICATE_SPEECH"]
                    await _log_trace(
                        deps,
                        task.task_id,
                        "perceive",
                        "DUPLICATE_SPEECH",
                        [skey],
                        {"epoch": speech.epoch, "seq": speech.seq},
                        t0,
                    )
                    return patch
                updated_seen = [*seen_speech, skey]
                if len(updated_seen) > SEEN_SPEECH_LIMIT:
                    updated_seen = updated_seen[-SEEN_SPEECH_LIMIT:]
                patch["seen_speech"] = updated_seen
                if (
                    not isinstance(applied, dict)
                    or applied.get("epoch") != speech.epoch
                    or applied.get("seq") is None
                    or speech.seq > int(applied["seq"])
                ):
                    patch["speech_applied"] = {
                        "epoch": speech.epoch,
                        "seq": speech.seq,
                        "ended_at": speech.ended_at.isoformat(),
                    }

            await _log_trace(
                deps,
                task.task_id,
                "perceive",
                "SPEECH",
                [speech.speech_id],
                {
                    "epoch": speech.epoch,
                    "seq": speech.seq,
                    "text": speech.text,
                    "gap": speech.gap,
                    "gap_reason": speech.gap_reason,
                },
                t0,
            )

            prev_speech_log = list(state.get("speech_log") or [])
            speech_pin = speech.pinned_live_product_id if speech.pinned_live_product_id is not None else world.pinned
            log_entry = {
                "speech_id": speech.speech_id,
                "epoch": speech.epoch,
                "seq": speech.seq,
                "text": speech.text,
                "started_at": speech.started_at.isoformat(),
                "ended_at": speech.ended_at.isoformat(),
                "pinned_live_product_id": speech_pin,
                "gap": speech.gap,
                "gap_reason": speech.gap_reason,
            }
            log_entry["turn_segments"] = transcript_turn(prev_speech_log, log_entry)
            speech_log = [*prev_speech_log, log_entry][-SPEECH_LOG_MAX:]
            patch["speech_log"] = speech_log
            if not prev_speech_log and state.get("recent_speech") and not speech.gap:
                patch["recent_speech"] = [*list(state.get("recent_speech") or []), speech.text][-5:]
            else:
                patch["recent_speech"] = [
                    e["text"] for e in speech_log if not e.get("gap") and (e.get("text") or "").strip()
                ][-5:]

            if speech.gap:
                patch["seller_requests"] = []
                patch["seller_commitments"] = []
                gap_end = _ensure_utc(speech.ended_at)
                voided = 0
                voided_lps: set[str] = set()
                updated_facts: list[Fact] = []
                for f in facts:
                    if (
                        f.source == "seller_speech"
                        and f.status != "stale"
                        and _ensure_utc(f.observed_at) <= gap_end
                    ):
                        updated_facts.append(f.model_copy(update={"status": "stale"}))
                        voided += 1
                        voided_lps.add(f.live_product_id)
                    else:
                        updated_facts.append(f)
                patch["facts"] = updated_facts

                active_card = state.get("card")
                if active_card is not None:
                    card_uses_speech = any(
                        isinstance(e, str) and e.startswith("seller_speech:")
                        for e in (active_card.evidence or [])
                    )
                    if active_card.live_product_id in voided_lps or (voided > 0 and card_uses_speech):
                        patch["card"] = None
                        patch["gated_confirm"] = None
                        patch["gate_since"] = None
                        patch["cleanup_cart"] = True
                        if state.get("status") == TaskState.AWAITING_CONFIRMATION:
                            patch["status"] = TaskState.EVALUATING
                        reasons.append("CARD_INVALIDATED_SPEECH_GAP")

                remaining_approx: list[dict[str, Any]] = []
                for obs in list(state.get("pending_approx") or []):
                    raw_obs_at = obs.get("observed_at") or obs.get("observedAt")
                    keep = True
                    if isinstance(raw_obs_at, str):
                        try:
                            if _ensure_utc(datetime.fromisoformat(raw_obs_at)) <= gap_end:
                                keep = False
                        except ValueError:
                            pass
                    elif isinstance(raw_obs_at, datetime):
                        if _ensure_utc(raw_obs_at) <= gap_end:
                            keep = False
                    if keep:
                        remaining_approx.append(obs)
                patch["pending_approx"] = remaining_approx
                patch["touched_ids"] = list(world.cart.keys())
                reason_code = "SPEECH_GAP"
                trace_data.update({
                    "gap_reason": speech.gap_reason,
                    "started_at": speech.started_at.isoformat(),
                    "ended_at": speech.ended_at.isoformat(),
                    "voided_facts": voided,
                })
            elif deps.dialogue_mode == "adaptive":
                evidence.append(f"{speech.speech_id}:{speech.text}")
                trace_data["speech_text"] = speech.text

                budget = dict(state.get("llm_budget") or {}) or create_llm_budget(
                    capacity=deps.llm_budget_capacity,
                    refill_per_min=deps.llm_budget_refill_per_min,
                    reserve_p0=deps.llm_budget_reserve_p0,
                    now=now,
                )
                if state.get("llm_budget") and budget.get("updated_at"):
                    try:
                        upd_at = _ensure_utc(datetime.fromisoformat(str(budget["updated_at"])))
                        cur_start = _ensure_utc(speech.started_at)
                        cur_end = _ensure_utc(speech.ended_at)
                        listen_s = 0.0
                        if prev_speech_log:
                            prev_e = prev_speech_log[-1]
                            same_ep = (
                                speech.epoch is None
                                or prev_e.get("epoch") is None
                                or speech.epoch == prev_e.get("epoch")
                            )
                            if not prev_e.get("gap") and same_ep and prev_e.get("ended_at"):
                                prev_end = _ensure_utc(datetime.fromisoformat(str(prev_e["ended_at"])))
                                listen_s = max(0.0, (cur_end - max(prev_end, upd_at)).total_seconds())
                        if listen_s <= 0.0:
                            listen_s = max(0.0, (cur_end - max(cur_start, upd_at)).total_seconds())
                        if listen_s > 0.0:
                            budget = {**budget_refill(budget, listening_s=listen_s), "updated_at": cur_end.isoformat()}
                            patch["llm_budget"] = budget
                    except ValueError:
                        pass
                active_card = state.get("card")
                has_speech_backed_card = active_card is not None and any(
                    f.live_product_id == active_card.live_product_id
                    and f.source == "seller_speech"
                    and f.status in ("verified", "observed")
                    for f in facts
                )
                has_card_or_cand = active_card is not None or any(
                    ev_d.get("category") == "PASS"
                    and ev_d.get("stock") == "PASS"
                    and not ev_d.get("missing")
                    and all(v == "PASS" for v in (ev_d.get("specs") or {}).values())
                    for ev_d in (state.get("evaluations") or {}).values()
                )
                priority = should_understand(
                    speech,
                    world=world,
                    questions=questions,
                    facts=facts,
                    speech_log=speech_log,
                    has_card_or_candidate=has_card_or_cand,
                    now=now,
                    reply_timeout_s=task.limits.reply_timeout_s,
                    has_speech_backed_card=has_speech_backed_card,
                )

                def _apply_unread_correction_fallback() -> None:
                    nonlocal facts
                    patch["seller_requests"] = []
                    # When a ConfirmCard depends on seller speech, ANY unread or unparseable seller turn
                    # could be a retraction/correction phrased outside regex heuristics -> invalidate
                    # the card's spoken evidence conservatively so stale evidence can never place an order.
                    if not any(f.source == "seller_speech" and f.status in ("verified", "observed") for f in facts) and not state.get("pending_approx"):
                        return
                    lp_id = resolve_product(world, speech, questions)
                    target_lps: set[str] | None
                    if lp_id is None:
                        target_lps = None
                    else:
                        target_lps = {lp_id}
                        if has_speech_backed_card and active_card is not None:
                            target_lps.add(active_card.live_product_id)
                    facts = [
                        f.model_copy(update={"status": "stale"})
                        if f.source == "seller_speech" and (target_lps is None or f.live_product_id in target_lps)
                        else f
                        for f in facts
                    ]
                    patch["facts"] = facts
                    patch["pending_approx"] = [
                        o for o in patch.get("pending_approx", state.get("pending_approx") or [])
                        if target_lps is not None
                        and (o.get("live_product_id") or o.get("liveProductId")) not in target_lps
                    ]
                    patch["touched_ids"] = sorted(set(patch.get("touched_ids") or []) | (target_lps if target_lps is not None else set(world.cart)))

                if priority is None:
                    reason_code = "SPEECH_IGNORED"
                else:
                    speech_log[-1] = {**speech_log[-1], "understood_class": priority, "turn_state": "unread"}
                    patch["speech_log"] = speech_log
                    llm_calls = int(state.get("llm_calls") or 0)
                    turn_llm_calls = int(patch.get("turn_llm_calls", 0))
                    meter = LlmCallMeter(
                        llm_calls=llm_calls,
                        max_llm_calls=task.limits.max_llm_calls,
                        turn_llm_calls=turn_llm_calls,
                        max_turn_calls=MAX_LLM_CALLS_PER_TURN,
                        budget=budget,
                        budget_cls=priority,
                    )
                    if deps.llm is None or not meter.can_spend():
                        await _log_trace(
                            deps,
                            task.task_id,
                            "perceive",
                            "BUDGET_FALLBACK",
                            [speech.speech_id],
                            {"priority": priority, "tokens": budget.get("tokens"), "llm_calls": llm_calls},
                            t0,
                        )
                        reason_code = "SPEECH_LLM_SKIPPED"
                        _apply_unread_correction_fallback()
                    else:
                        ctx_state = {**state, "world": world, "facts": facts, "questions": questions, "speech_log": speech_log}
                        cur_guard = guard(ctx_state, now=now)
                        cur_space = cur_guard if isinstance(cur_guard, ActionSpace) else None
                        ctx = build_dialogue_context(ctx_state, space=cur_space, now=now, current_speech=speech)
                        rendered_understand_msg = ctx.render()
                        await _log_trace(
                            deps,
                            task.task_id,
                            "perceive",
                            "DIALOGUE_CONTEXT",
                            [speech.speech_id],
                            {"stage": "understand", "priority": priority, "context": rendered_understand_msg},
                            t0,
                        )
                        understanding = await understand_seller_turn(
                            deps.llm,
                            ctx,
                            speech,
                            rendered_user_msg=rendered_understand_msg,
                            before_request=meter.try_spend,
                        )
                        budget = meter.budget
                        patch["llm_budget"] = budget
                        patch["llm_calls"] = meter.llm_calls
                        patch["turn_llm_calls"] = meter.turn_llm_calls
                        if understanding is None:
                            reason_code = "SPEECH_LLM_SKIPPED"
                            _apply_unread_correction_fallback()
                        else:
                            segments = speech_log[-len(log_entry["turn_segments"]):]
                            question_ids = dialogue_quote_sources(segments, understanding.seller_question)
                            commitment_ids = dialogue_quote_sources(segments, understanding.seller_commitment)
                            speech_log[-1].update({
                                "seller_question": understanding.seller_question if question_ids else None,
                                "seller_question_speech_ids": question_ids,
                                "seller_commitment": understanding.seller_commitment if commitment_ids else None,
                                "seller_commitment_speech_ids": commitment_ids,
                                "requested_buyer_info": understanding.requested_buyer_info,
                                "referenced_products": [lp for lp in understanding.referenced_product_ids if lp in world.cart],
                                "related_questions": [q.question_id for q in questions if q.question_id in understanding.related_question_ids],
                                "relevance": understanding.relevance,
                                "ambiguity": [reason[:100] for reason in understanding.ambiguity],
                                "addressee": understanding.addressee,
                                "turn_state": understanding.turn_state,
                                "intents": sorted({a.kind for a in understanding.acts}),
                            })
                            comments = list(state.get("agent_comments", []))
                            for answer in understanding.inquiry_answers:
                                ids = dialogue_quote_sources(segments, answer.quote)
                                if not ids or ids != answer.speech_ids or answer.addressee != "agent":
                                    continue
                                for i, comment in enumerate(comments):
                                    until = comment.get("awaiting_until")
                                    lp = comment["product"]
                                    at = datetime.fromisoformat(comment["at"])
                                    if (comment.get("comment_id") != answer.comment_id or not until
                                            or speech.started_at > datetime.fromisoformat(until) or speech.ended_at < at
                                            or (lp and (answer.live_product_id != lp or lp not in world.cart
                                                or any(switch > at for switch, _ in world.pinned_history)))):
                                        continue
                                    comments[i] = {**comment, "progress": answer.progress, "answer_quote": answer.quote,
                                                   "answer_speech_ids": ids, "awaiting_until": None}
                            if understanding.inquiry_answers:
                                patch["agent_comments"] = comments
                            rows = pending_requests(state, now)
                            refs = understanding.referenced_product_ids or [speech_pin]
                            known_lp = refs[0] if len(refs) == 1 and refs[0] in world.cart else None
                            incoming = []
                            if understanding.turn_state == "complete" or any(r.complete for r in understanding.information_requests):
                                for idx, req in enumerate(understanding.information_requests):
                                    if understanding.turn_state != "complete" and not req.complete:
                                        continue
                                    if (req.addressee or understanding.addressee) != "agent":
                                        continue
                                    ids = dialogue_quote_sources(segments, req.quote)
                                    lp = req.live_product_id or known_lp
                                    if (not ids or ids != req.speech_ids or lp not in world.cart or (refs and lp not in refs)
                                            or _named_items_in_text(world, req.quote) - {lp}):
                                        continue
                                    rows = [row for row in rows if row["product"] != lp or row["id"] not in req.supersedes]
                                    incoming.append({"id": f"{speech.speech_id}/{idx}", "speech_id": speech.speech_id,
                                        "speech_ids": ids, "epoch": speech.epoch, "at": speech.ended_at.isoformat(), "product": lp,
                                        "quote": req.quote, "meaning": req.meaning, "fact_ids": req.fact_ids,
                                        "uncertain_fact_ids": req.uncertain_fact_ids, "semantic_request": True})
                                if (not understanding.information_requests and question_ids and known_lp
                                        and understanding.addressee == "agent"
                                        and all(a.addressee in (None, "agent") for a in understanding.acts if a.kind == "question_back")):
                                    suggested_ids = [understanding.requested_buyer_info] if understanding.requested_buyer_info else []
                                    incoming.append({"id": speech.speech_id, "speech_id": speech.speech_id,
                                        "speech_ids": question_ids, "epoch": speech.epoch, "at": speech.ended_at.isoformat(), "product": known_lp,
                                        "quote": understanding.seller_question, "meaning": understanding.seller_question,
                                        "fact_ids": suggested_ids})
                            if understanding.relevance != "irrelevant" and known_lp and understanding.referenced_product_ids:
                                rows = [row for row in rows if row["product"] == known_lp]
                            patch["seller_requests"] = [*rows, *incoming][-16:]
                            if commitment_ids and known_lp:
                                commitment = {"quote": understanding.seller_commitment, "speech_ids": commitment_ids,
                                              "product": known_lp, "at": speech.ended_at.isoformat()}
                                patch["seller_commitments"] = [*state.get("seller_commitments", []), commitment][-8:]
                            if understanding.turn_state != "complete":
                                _apply_unread_correction_fallback()
                                patch["seller_requests"] = [*rows, *incoming][-16:]
                            eff_needs_confirm = (
                                Settings().speech_needs_confirm
                                if deps.speech_needs_confirm is None
                                else deps.speech_needs_confirm
                            )
                            existing_approx = patch.get("pending_approx", state.get("pending_approx") or [])
                            verified = verify_understanding(
                                understanding,
                                current=speech,
                                world=world,
                                speech_log=speech_log,
                                questions=questions,
                                facts=facts,
                                observations=existing_approx,
                                now=now,
                                reply_timeout_s=task.limits.reply_timeout_s,
                                speech_needs_confirm=eff_needs_confirm,
                            )
                            await _log_trace(
                                deps,
                                task.task_id,
                                "perceive",
                                "UNDERSTOOD",
                                [speech.speech_id],
                                {
                                    "priority": priority,
                                    "acts": [a.model_dump(mode="json") for a in understanding.acts],
                                    "facts": [f"{f.live_product_id}:{f.attribute}={f.value}" for f in verified.facts],
                                    "invalidate": [list(p) for p in verified.invalidate],
                                    "rejected": [list(r) for r in verified.rejected],
                                    "vetoed": list(verified.vetoed),
                                    "confirm_quotes": dict(verified.confirm_quotes),
                                    "extend": list(verified.extend),
                                },
                                t0,
                            )
                            if verified.rejected or verified.vetoed:
                                speech_log[-1]["disputed"] = True
                                if any(a.kind in ("negate", "correction", "deny", "past") for a in understanding.acts):
                                    _apply_unread_correction_fallback()
                            if verified.vetoed:
                                await _log_trace(
                                    deps,
                                    task.task_id,
                                    "perceive",
                                    "SEMANTIC_VETO",
                                    [speech.speech_id],
                                    {"vetoed_indices": list(verified.vetoed)},
                                    t0,
                                )

                            if understanding.turn_state != "complete":
                                speech_log[-1]["complete_observations"] = [
                                    {"product": fact.live_product_id, "attribute": fact.attribute, "quote": fact.evidence_text}
                                    for fact in verified.facts]
                                verified.facts.clear()
                                verified.answered.clear()
                                verified.confirm_quotes.clear()
                            existing_approx = patch.get("pending_approx", existing_approx)
                            touched_set = set(patch.get("touched_ids") or [])
                            # 1. Safe invalidations (negate / past)
                            if verified.invalidate:
                                inv_pairs = set(verified.invalidate)
                                facts = [
                                    f.model_copy(update={"status": "stale"})
                                    if f.source == "seller_speech" and (f.live_product_id, f.attribute) in inv_pairs
                                    else f
                                    for f in facts
                                ]
                                for inv_lp, _ in inv_pairs:
                                    touched_set.add(inv_lp)

                            # 2. Grounded verified/observed facts
                            for nf in verified.facts:
                                facts = merge_fact(facts, nf, speech_needs_confirm=deps.speech_needs_confirm)
                                touched_set.add(nf.live_product_id)
                            patch["facts"] = facts

                            # 3. Observations: drop superseded/denied/invalidated, attach confirm_quotes (D3), append new approx
                            inv_pairs_obs = set(verified.invalidate)
                            drop_obs_ids = set(verified.drop_observations)
                            extracted_lp_attrs = {(f.live_product_id, f.attribute) for f in verified.facts}
                            updated_approx: list[dict[str, Any]] = []
                            for obs in existing_approx:
                                oid = str(obs.get("observation_id") or obs.get("observationId") or "")
                                obs_lp = str(obs.get("live_product_id") or obs.get("liveProductId") or "")
                                obs_attr = obs.get("attribute")
                                if oid in drop_obs_ids or (obs_lp, obs_attr) in inv_pairs_obs or (obs_lp, obs_attr) in extracted_lp_attrs:
                                    if obs_lp:
                                        touched_set.add(obs_lp)
                                    continue
                                if oid in verified.confirm_quotes:
                                    obs_copy = {**obs, "confirm_quote": verified.confirm_quotes[oid]}
                                    updated_approx.append(obs_copy)
                                    if obs_lp:
                                        touched_set.add(obs_lp)
                                else:
                                    updated_approx.append(obs)
                            existing_keys = {
                                (o.get("live_product_id") or o.get("liveProductId"), o.get("attribute"), str(o.get("value")))
                                for o in updated_approx
                            }
                            for obs in verified.observations:
                                if (obs.live_product_id, obs.attribute) in extracted_lp_attrs:
                                    continue
                                k = (obs.live_product_id, obs.attribute, str(obs.value))
                                if k not in existing_keys:
                                    updated_approx.append(obs.model_dump(mode="json"))
                                    existing_keys.add(k)
                                    touched_set.add(obs.live_product_id)
                            patch["pending_approx"] = updated_approx

                            # 4. Questions: answered or extended once (+WAIT_EXTENSION_S)
                            if verified.answered or verified.extend or verified.invalidate:
                                ans_set = set(verified.answered)
                                ext_set = set(verified.extend)
                                updated_qs: list[Question] = []
                                for q in questions:
                                    withdrawn = {attr for lp, attr in verified.invalidate if lp == q.live_product_id and (lp, attr) not in extracted_lp_attrs}
                                    previous_answers = set(q.answered_attributes or ((q.attributes or [q.attribute]) if q.status == "answered" else []))
                                    if q.status != "timeout" and withdrawn & previous_answers:
                                        q = q.model_copy(update={"answered_attributes": sorted(previous_answers - withdrawn), "status": "waiting"})
                                    if q.question_id in ans_set and q.status == "waiting":
                                        slots = {attr for lp, attr in extracted_lp_attrs if lp == q.live_product_id}
                                        if not slots and len(q.attributes) <= 1:
                                            slots.add(q.attribute)
                                        updated_qs.append(q.record_answers(slots))
                                        touched_set.add(q.live_product_id)
                                    elif q.question_id in ext_set and q.status == "waiting" and not q.extended:
                                        new_dl = q.deadline(task.limits.reply_timeout_s) + timedelta(seconds=WAIT_EXTENSION_S)
                                        updated_qs.append(q.model_copy(update={"reply_deadline": new_dl, "extended": True}))
                                    else:
                                        updated_qs.append(q)
                                patch["questions"] = updated_qs

                            # 5. Carry single-turn proposed_action from understand into dialogue_node
                            if understanding.turn_state == "partial":
                                patch["proposed_action"] = {"type": "ignore"}
                            elif not incoming and (understanding.addressee == "other_viewer" or understanding.turn_state == "partial" or understanding.relevance == "irrelevant"):
                                patch["proposed_action"] = {"type": "ignore"}
                            elif incoming:
                                patch["needs_replan"] = True
                            elif understanding.next_action is not None:
                                patch["proposed_action"] = understanding.next_action.model_dump(mode="json")

                            patch["touched_ids"] = sorted(touched_set)
                            if verified.facts:
                                trace_data["extracted"] = [f"{f.live_product_id}:{f.attribute}={f.value}" for f in verified.facts]
                                reason_code = "SPEECH_FACTS_EXTRACTED"
                            elif verified.invalidate:
                                trace_data["invalidated"] = [f"{lp}:{attr}" for lp, attr in verified.invalidate]
                                reason_code = "SPEECH_INVALIDATED"
                            elif verified.observations or verified.confirm_quotes:
                                reason_code = "SPEECH_APPROX_OBSERVED"
                            elif verified.extend:
                                reason_code = "SPEECH_WAIT_EXTENDED"
                            else:
                                reason_code = "SPEECH_NO_FACTS"
            else:
                evidence.append(f"{speech.speech_id}:{speech.text}")
                trace_data["speech_text"] = speech.text

                lp_id = resolve_product(world, speech, questions)
                if lp_id is None:
                    conflict_q = switched_pin_with_open_question(world, speech, questions)
                    if conflict_q is not None:
                        reask = list(state.get("reask_with_name") or [])
                        if conflict_q.live_product_id not in reask:
                            reask.append(conflict_q.live_product_id)
                        patch["reask_with_name"] = reask
                        questions = [
                            q.model_copy(update={"status": "timeout"}) if q.question_id == conflict_q.question_id else q
                            for q in questions
                        ]
                        patch["questions"] = questions
                        reasons.append("SWITCHED_PIN_REASK_WITH_NAME")
                        reason_code = "SPEECH_SWITCHED_PIN"
                    else:
                        reasons.append("SPEECH_UNRESOLVED")
                        reason_code = "SPEECH_UNRESOLVED"
                        active_card = state.get("card")
                        has_speech_card = active_card is not None and any(
                            f.live_product_id == active_card.live_product_id
                            and f.source == "seller_speech"
                            and f.status in ("verified", "observed")
                            for f in facts
                        )
                        if (deps.llm is None or has_speech_card) and may_change_a_spec(speech.text):
                            facts = [
                                f.model_copy(update={"status": "stale"})
                                if f.source == "seller_speech"
                                else f
                                for f in facts
                            ]
                            patch["facts"] = facts
                            patch["pending_approx"] = []
                            patch["touched_ids"] = list(world.cart.keys())
                elif lp_id in world.cart:
                    matched_q = match_answer(questions, lp_id, speech, reply_timeout_s=task.limits.reply_timeout_s)
                    llm_calls = int(state.get("llm_calls") or 0)
                    turn_llm_calls = int(patch.get("turn_llm_calls", 0))
                    legacy_meter = LlmCallMeter(
                        llm_calls=llm_calls,
                        max_llm_calls=task.limits.max_llm_calls,
                        turn_llm_calls=turn_llm_calls,
                        max_turn_calls=MAX_LLM_CALLS_PER_TURN,
                    )
                    if deps.llm is not None and legacy_meter.can_spend():
                        extracted, approx_obs = await extract_seller_observations(
                            deps.llm,
                            speech,
                            world.cart[lp_id],
                            speech_needs_confirm=deps.speech_needs_confirm,
                            before_request=legacy_meter.try_spend,
                        )
                        patch["llm_calls"] = legacy_meter.llm_calls
                        patch["turn_llm_calls"] = legacy_meter.turn_llm_calls
                        for nf in extracted:
                            facts = merge_fact(facts, nf, speech_needs_confirm=deps.speech_needs_confirm)
                        patch["facts"] = facts
                        extracted_attrs = {f.attribute for f in extracted}
                        existing_approx = list(state.get("pending_approx") or [])
                        if extracted_attrs:
                            existing_approx = [
                                o for o in existing_approx
                                if not (
                                    (o.get("live_product_id") or o.get("liveProductId")) == lp_id
                                    and o.get("attribute") in extracted_attrs
                                )
                            ]
                            patch["pending_approx"] = existing_approx
                        if approx_obs:
                            existing_keys = {
                                (o.get("live_product_id"), o.get("attribute"), str(o.get("value")))
                                for o in existing_approx
                            }
                            for obs in approx_obs:
                                if obs.attribute in extracted_attrs:
                                    continue
                                k = (obs.live_product_id, obs.attribute, str(obs.value))
                                if k not in existing_keys:
                                    existing_approx.append(obs.model_dump(mode="json"))
                                    existing_keys.add(k)
                            patch["pending_approx"] = existing_approx
                        if matched_q is not None and extracted_attrs:
                            q_attrs = set(matched_q.attributes) if matched_q.attributes else {matched_q.attribute}
                            if q_attrs & extracted_attrs:
                                questions = [
                                    q.record_answers(extracted_attrs) if q.question_id == matched_q.question_id else q
                                    for q in questions
                                ]
                                patch["questions"] = questions
                                trace_data["answered_question"] = matched_q.text
                        if extracted:
                            trace_data["extracted"] = [f"{f.attribute}={f.value}" for f in extracted]
                            trace_data["item_name"] = world.cart[lp_id].name
                            reason_code = "SPEECH_FACTS_EXTRACTED"
                        elif approx_obs:
                            trace_data["item_name"] = world.cart[lp_id].name
                            reason_code = "SPEECH_APPROX_OBSERVED"
                        else:
                            trace_data["item_name"] = world.cart[lp_id].name
                            reason_code = "SPEECH_NO_FACTS"
                    else:
                        reason_code = "SPEECH_LLM_SKIPPED"
                        # Unread words may be a correction: what was heard before has to be confirmed again.
                        if may_change_a_spec(speech.text):
                            facts = [f.model_copy(update={"status": "stale"})
                                     if f.live_product_id == lp_id and f.source == "seller_speech" else f
                                     for f in facts]
                            patch["facts"] = facts
                            patch["pending_approx"] = [
                                o for o in list(state.get("pending_approx") or [])
                                if (o.get("live_product_id") or o.get("liveProductId")) != lp_id
                            ]
                    patch["touched_ids"] = [lp_id]

        elif item.kind == "timer":
            payload = item.payload or {}
            t_type = payload.get("type")
            reason_code = f"TIMER_{t_type or 'UNKNOWN'}"
            if t_type == "QUESTION_TIMEOUT":
                qid = payload.get("question_id")
                updated_qs = []
                changed = False
                now_utc = _ensure_utc(now)
                for q in questions:
                    if (
                        q.status == "waiting"
                        and (qid is None or q.question_id == qid)
                        and now_utc >= _ensure_utc(q.deadline(task.limits.reply_timeout_s))
                    ):
                        updated_qs.append(q.model_copy(update={"status": "timeout"}))
                        changed = True
                    else:
                        updated_qs.append(q)
                if changed:
                    patch["questions"] = updated_qs
                    if state.get("status") == TaskState.WAITING_REPLY:
                        patch["status"] = TaskState.EVALUATING
                    if world.pinned:
                        patch["touched_ids"] = [world.pinned]
                else:
                    reason_code = "STALE_QUESTION_TIMEOUT"
                    patch["skip_turn"] = True
            elif t_type == "BUYER_REPLY_TIMEOUT":
                uq = state.get("user_question") or {}
                if uq.get("question_id") == payload.get("question_id") and uq.get("expires_at") and now >= datetime.fromisoformat(uq["expires_at"]):
                    patch["user_question"] = None
                    if state.get("status") == TaskState.ASKING_USER:
                        patch["status"] = TaskState.WATCHING
            elif t_type == "CONFIRM_TIMEOUT":
                card = state.get("card")
                cid = payload.get("card_id")
                if card is not None and (cid is None or card.card_id == cid):
                    dismissed = dict(state.get("dismissed_offers") or {})
                    dismissed[card.live_product_id] = card.total
                    patch["dismissed_offers"] = dismissed
                    patch["card"] = None
                    patch["gate_since"] = None
                    patch["gated_confirm"] = None
                    patch["cleanup_cart"] = True
                    if state.get("status") == TaskState.AWAITING_CONFIRMATION:
                        patch["status"] = TaskState.EVALUATING
                    reasons.append("CONFIRM_TIMEOUT")
            elif t_type == "TASK_DEADLINE":
                patch["stopped"] = True
                patch["gate_since"] = None
                patch["gated_confirm"] = None
                reasons.append("TASK_DEADLINE")
                if state.get("status") == TaskState.ORDERING and not state.get("reconcile_started_at"):
                    patch["reconcile_started_at"] = now.isoformat()
            elif t_type == "BACKLOG_RECHECK":
                gc = state.get("gated_confirm")
                if state.get("pending_order") is not None or state.get("order") is not None:
                    if gc is not None or state.get("gate_since") is not None:
                        patch["gated_confirm"] = None
                        patch["gate_since"] = None
                elif gc:
                    card = state.get("card")
                    gc_cid = gc.get("card_id")
                    gc_lp = gc.get("live_product_id")
                    gc_offer_raw = gc.get("offer")
                    gc_total = ((gc_offer_raw or {}).get("quote") or {}).get("total") if isinstance(gc_offer_raw, dict) else None
                    if card is None or (gc_cid is not None and card.card_id != gc_cid) or (gc_lp and card.live_product_id != gc_lp):
                        # Original card was cleared or replaced by a newer card -> drop stale confirmation without touching new card
                        patch["gated_confirm"] = None
                        patch["gate_since"] = None
                        patch["touched_ids"] = list(world.cart.keys())
                        reason_code = "GATED_CONFIRM_STALE"
                    else:
                        confirmed_gc, fail_reason_gc, stop_auth_gc, cache_dirty_gc = await _revalidate_confirm_card(
                            deps=deps,
                            task=task,
                            world=world,
                            facts=facts,
                            quote_cache=quote_cache,
                            card=card,
                            now=now,
                            stopped=bool(state.get("stopped")),
                            expected_total=gc_total,
                        )
                        if stop_auth_gc:
                            patch["stopped"] = True
                        if cache_dirty_gc:
                            patch["quote_cache"] = quote_cache
                        if confirmed_gc is not None:
                            confirmed_gc["payment_method"] = gc.get("payment_method") or "COD"
                            patch["confirmed_order"] = confirmed_gc
                            reason_code = "CONFIRM_VERIFIED"
                        elif fail_reason_gc is not None:
                            patch["gated_confirm"] = None
                            patch["gate_since"] = None
                            patch["card"] = None
                            if fail_reason_gc == "CARD_EXPIRED":
                                dismissed = dict(state.get("dismissed_offers") or {})
                                dismissed[card.live_product_id] = card.total
                                patch["dismissed_offers"] = dismissed
                            if fail_reason_gc in ("CARD_EXPIRED", "ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET", "TASK_OR_LIVE_STOPPED"):
                                patch["cleanup_cart"] = True
                            if state.get("status") == TaskState.AWAITING_CONFIRMATION and not patch.get("stopped"):
                                patch["status"] = TaskState.EVALUATING
                            patch["touched_ids"] = list(world.cart.keys())
                            reasons.append(fail_reason_gc)
                            reason_code = fail_reason_gc
                else:
                    patch["touched_ids"] = list(world.cart.keys())
            elif t_type == "DIALOGUE_RETRY":
                # In legacy mode this is a harmless no-op; in adaptive mode refresh_blocked + dialogue_node handle it.
                pass
            elif t_type == "ORDER_RETRY":
                # Handled by reconcile_order node
                pass

        elif item.kind == "user":
            payload = item.payload or {}
            u_type = payload.get("type")
            reason_code = u_type or "USER_ACTION"

            if u_type == "BUYER_DISCLOSURE_CHANGED":
                owned = task_facts(task)
                fact = owned.get(payload.get("fact_id"))
                if fact:
                    owned[fact.fact_id] = fact.model_copy(update={"public_text": payload.get("public_text")})
                    patch["task"] = task.model_copy(update={"buyer_facts": list(owned.values())})
                    patch["needs_replan"] = True
            elif u_type == "USER_STOPPED":
                patch["stopped"] = True
                patch["gate_since"] = None
                patch["gated_confirm"] = None
                reasons.append("USER_STOPPED")
                if state.get("status") == TaskState.ORDERING and not state.get("reconcile_started_at"):
                    patch["reconcile_started_at"] = now.isoformat()

            elif u_type == "USER_REJECTED":
                card = state.get("card")
                cid = payload.get("card_id")
                if card is None or cid is None or card.card_id == cid:
                    if card is not None:
                        dismissed = dict(state.get("dismissed_offers") or {})
                        dismissed[card.live_product_id] = card.total
                        patch["dismissed_offers"] = dismissed
                    patch["card"] = None
                    patch["gate_since"] = None
                    patch["gated_confirm"] = None
                    patch["cleanup_cart"] = True
                    reasons.append("USER_REJECTED")
                    if payload.get("stop"):
                        patch["stop_after_cleanup"] = True
                    elif state.get("status") == TaskState.AWAITING_CONFIRMATION:
                        patch["status"] = TaskState.WATCHING

            elif u_type == "USER_ANSWERED" and (not payload.get("question_id") or payload["question_id"] != (
                    state.get("user_question") or {}).get("question_id")):
                # An answer to an older or already answered question must not change this one.
                reason_code = "STALE_ANSWER"

            elif u_type == "USER_ANSWERED":
                uq = state.get("user_question") or {}
                uq_reason = uq.get("reason_code")
                uq_data = uq.get("data") or {}
                patch["user_question"] = None
                grant_perm = payload.get("grant_permission")
                asked_perm = uq_data.get("permission")
                declined = asked_perm is not None and not grant_perm
                if grant_perm and grant_perm == asked_perm and grant_perm in PERMISSION_TO_SCOPE:
                    required_scope = PERMISSION_TO_SCOPE.get(grant_perm)
                    allowed_by_grant = (
                        deps.grant_scopes is None
                        or required_scope is None
                        or required_scope in deps.grant_scopes
                    )
                    if allowed_by_grant:
                        new_perms = task.permissions.model_copy(update={grant_perm: True})
                        patch["task"] = task.model_copy(update={"permissions": new_perms})
                    else:
                        reasons.append("PERMISSION_EXCEEDS_GRANT_SCOPE")
                        declined = asked_perm is not None
                if declined:
                    # Otherwise the very next turn asks the same thing again.
                    patch["declined_permissions"] = sorted({*(state.get("declined_permissions") or []), asked_perm})
                    reason_code = "PERMISSION_DECLINED"

                # Handle rich interactive user prompt resolutions
                choice = payload.get("choice") or payload.get("answer")
                if uq_reason == "PICK_TARGET_PRODUCT":
                    chosen_lp = payload.get("live_product_id") or (choice if choice in world.cart else None)
                    if chosen_lp and chosen_lp in world.cart:
                        new_prod = task.product.model_copy(update={"target_live_product_id": chosen_lp})
                        patch["task"] = (patch.get("task") or task).model_copy(update={"product": new_prod})
                        patch["allowed_unpinned_ids"] = sorted({*(state.get("allowed_unpinned_ids") or []), chosen_lp})
                        patch["touched_ids"] = list(world.cart.keys())
                        reason_code = "TARGET_PRODUCT_SELECTED"
                elif uq_reason == "CONFIRM_APPROX_FACT":
                    uq_obs = uq_data.get("observation") or {}
                    obs_id = str(uq_obs.get("observation_id") or uq_obs.get("observationId") or "")
                    open_approx = list(state.get("pending_approx") or [])
                    live_obs = (
                        next(
                            (
                                o for o in open_approx
                                if str(o.get("observation_id") or o.get("observationId") or "") == obs_id
                            ),
                            None,
                        )
                        if obs_id
                        else None
                    )
                    if live_obs is None:
                        reason_code = "OBSERVATION_REVOKED"
                        patch["touched_ids"] = list(world.cart.keys())
                    else:
                        remaining_approx = [
                            o for o in open_approx
                            if str(o.get("observation_id") or o.get("observationId") or "") != obs_id
                        ]
                        patch["pending_approx"] = remaining_approx
                        obs_lp = live_obs.get("live_product_id") or live_obs.get("liveProductId")
                        obs_attr = live_obs.get("attribute")
                        if choice in ("accept", "yes") and obs_lp and obs_attr and obs_lp in world.cart:
                            confirmed_fact = Fact(
                                live_product_id=obs_lp,
                                attribute=obs_attr,
                                value=live_obs.get("value"),
                                source="user_confirmed_speech",
                                evidence_event_id=live_obs.get("speech_id") or live_obs.get("speechId") or "approx",
                                evidence_text=live_obs.get("quote"),
                                observed_at=now,
                                status="verified",
                            )
                            patch["facts"] = [*facts, confirmed_fact]
                            # Close any waiting question for this attribute so agent proceeds immediately
                            patch["questions"] = [
                                q.record_answers({obs_attr})
                                if q.status == "waiting" and q.live_product_id == obs_lp
                                and obs_attr in (q.attributes or [q.attribute])
                                else q
                                for q in questions
                            ]
                            patch["touched_ids"] = [obs_lp]
                            reason_code = "APPROX_FACT_ACCEPTED"
                        elif choice in ("reask", "no") and obs_lp and obs_attr:
                            # Expire waiting question immediately so agent can re-ask without waiting 60s
                            patch["questions"] = [
                                q.model_copy(update={"status": "timeout"})
                                if q.status == "waiting" and q.live_product_id == obs_lp
                                and obs_attr in (q.attributes or [q.attribute])
                                else q
                                for q in questions
                            ]
                            patch["touched_ids"] = [obs_lp]
                            reason_code = "APPROX_FACT_REASK"
                elif uq_reason == "SELLER_NEEDS_CONTEXT" and task.permissions.ask_seller and payload.get("public_reply"):
                    fact = buyer_statement(payload["public_reply"])
                    owned = task_facts(task)
                    if len(owned) < 32 or fact.fact_id in owned:
                        owned[fact.fact_id] = fact
                        patch["task"] = task.model_copy(update={"buyer_facts": list(owned.values())})
                        patch["seller_requests"] = [{**r, "fact_ids": [fact.fact_id], "uncertain_fact_ids": []} if r["id"] == uq_data.get("request_id") else r
                                                    for r in pending_requests(state, now)]
                        patch["needs_replan"] = True
                elif uq_reason == "OVER_BUDGET_OPTIONS":
                    new_budget = payload.get("max_total_vnd")
                    if isinstance(new_budget, int) and new_budget > 0:
                        new_hard = task.hard.model_copy(update={"max_total_vnd": new_budget})
                        patch["task"] = (patch.get("task") or task).model_copy(update={"hard": new_hard})
                        patch["quote_cache"] = {}
                        patch["touched_ids"] = list(world.cart.keys())
                        reason_code = "BUDGET_UPDATED"
                    elif choice == "stop":
                        patch["stopped"] = True
                        reason_code = "USER_STOPPED"
                elif uq_reason == "OUT_OF_QUESTIONS_OPTIONS":
                    if choice == "stop":
                        patch["stopped"] = True
                        reason_code = "USER_STOPPED"

                if state.get("status") == TaskState.ASKING_USER and not patch.get("stopped"):
                    patch["status"] = TaskState.EVALUATING
                if not patch.get("touched_ids"):
                    if task.product.target_live_product_id and task.product.target_live_product_id in world.cart:
                        patch["touched_ids"] = [task.product.target_live_product_id]
                    elif world.pinned:
                        patch["touched_ids"] = [world.pinned]

            elif u_type == "USER_UPDATE_TASK":
                updated_task = task
                if isinstance(payload.get("max_total_vnd"), int) and payload["max_total_vnd"] > 0:
                    updated_task = updated_task.model_copy(
                        update={"hard": updated_task.hard.model_copy(update={"max_total_vnd": payload["max_total_vnd"]})}
                    )
                if "target_live_product_id" in payload:
                    tlp = payload.get("target_live_product_id")
                    updated_task = updated_task.model_copy(
                        update={"product": updated_task.product.model_copy(update={"target_live_product_id": tlp})}
                    )
                    if tlp:
                        patch["allowed_unpinned_ids"] = sorted({*(state.get("allowed_unpinned_ids") or []), tlp})
                if isinstance(payload.get("quantity"), int) and payload["quantity"] >= 1:
                    updated_task = updated_task.model_copy(update={"quantity": payload["quantity"]})
                if payload.get("close_mode") in ("auto_order", "confirm_first"):
                    updated_task = updated_task.model_copy(update={"close_mode": payload["close_mode"]})
                patch["task"] = updated_task
                patch["quote_cache"] = {}
                patch["dismissed_offers"] = {}
                patch["asked_over_budget"] = {}
                patch["user_question"] = None
                patch["card"] = None
                patch["gated_confirm"] = None
                patch["gate_since"] = None
                patch["touched_ids"] = list(world.cart.keys())
                if state.get("status") in (TaskState.ASKING_USER, TaskState.AWAITING_CONFIRMATION, TaskState.WATCHING):
                    patch["status"] = TaskState.EVALUATING
                reason_code = "TASK_UPDATED"

            elif u_type == "USER_ALLOW_UNPINNED_ASK":
                lp_allow = payload.get("live_product_id")
                if lp_allow and lp_allow in world.cart:
                    patch["allowed_unpinned_ids"] = sorted({*(state.get("allowed_unpinned_ids") or []), lp_allow})
                    patch["user_question"] = None
                    patch["touched_ids"] = [lp_allow]
                    if state.get("status") == TaskState.ASKING_USER:
                        patch["status"] = TaskState.EVALUATING
                    reason_code = "UNPINNED_ASK_ALLOWED"

            elif u_type == "USER_CANCEL_ORDER":
                oid = payload.get("order_id") or ((state.get("order") or {}).get("orderId"))
                if oid:
                    patch["cancel_order_id"] = oid

            elif u_type == "REVOKE_PAYMENT_DELEGATION" and task.payment_delegation:
                patch["task"] = task.model_copy(update={
                    "payment_delegation": task.payment_delegation.model_copy(update={"revoked": True})})
                if state.get("pending_order"):
                    patch.update(stopped=True, reconcile_started_at=now.isoformat())
                reason_code = "PAYMENT_DELEGATION_REVOKED"
            elif u_type == "USER_CONFIRMED":
                if state.get("pending_order") is not None or state.get("order") is not None:
                    patch["skip_turn"] = True
                    reasons.append("ALREADY_ORDERING")
                    reason_code = "ALREADY_ORDERING"
                else:
                    card = state.get("card")
                    cid = payload.get("card_id")
                    payment_method = str(payload.get("payment_method") or payload.get("paymentMethod") or "COD")
                    fail_reason: str | None = None
                    keep_card_on_fail = False

                    if card is None or card.card_id != cid:
                        fail_reason = "CARD_NOT_FOUND"
                    elif (
                        payment_method not in ("COD", "MoMo")
                        or (effective_allowed_methods is not None and payment_method not in effective_allowed_methods)
                        or (payment_method == "MoMo" and gateway.momo_provider is None)
                    ):
                        fail_reason = "PAYMENT_NOT_ALLOWED"
                        keep_card_on_fail = True
                    else:
                        confirmed_uc, fail_reason, stop_auth_uc, cache_dirty_uc = await _revalidate_confirm_card(
                            deps=deps,
                            task=task,
                            world=world,
                            facts=facts,
                            quote_cache=quote_cache,
                            card=card,
                            now=now,
                            stopped=bool(state.get("stopped")),
                        )
                        if stop_auth_uc:
                            patch["stopped"] = True
                        if cache_dirty_uc:
                            patch["quote_cache"] = quote_cache
                        if confirmed_uc is not None:
                            confirmed_uc["payment_method"] = payment_method
                            patch["confirmed_order"] = confirmed_uc
                            reason_code = "CONFIRM_VERIFIED"

                    if fail_reason is not None:
                        if not keep_card_on_fail:
                            patch["card"] = None
                            patch["gated_confirm"] = None
                            patch["gate_since"] = None
                            if fail_reason in ("CARD_EXPIRED", "ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET", "TASK_OR_LIVE_STOPPED"):
                                patch["cleanup_cart"] = True
                            patch["touched_ids"] = list(world.cart.keys())
                        reasons.append(fail_reason)
                        reason_code = fail_reason

            elif u_type == "USER_PAYMENT_RESULT":
                pending = state.get("pending_order")
                op_id = payload.get("operation_id") or payload.get("operationId")
                pay = {}
                if pending and op_id == pending.get("operation_id") and gateway.momo_provider is not None:
                    pay = await gateway.momo_provider.get_status(op_id) or {}
                    outcome = payload.get("demo_outcome")
                    req = pending["request"]
                    if (pay.get("status") == "PENDING" and outcome in ("paid", "failed", "cancelled", "expired")
                            and pay.get("amount") == req["expected_total"] and pay.get("card_id") == pending.get("card_id")
                            and not deps.inbox_pending() and not state.get("stopped") and world.live_status == "live" and task.permissions.place_order
                            and (not task.deadline_at or deps.now() < task.deadline_at)
                            and payment_authorized(task, "MoMo", pending["request"]["expected_total"], deps.now())):
                        patch["pending_order"] = {**pending, "demo_outcome": outcome}
                        patch["needs_resend"] = True
                pay_status = str(pay.get("status") or "").upper()
                if (
                    not pending
                    or pending.get("payment_method") != "MoMo"
                    or not pay or pending.get("operation_id") != op_id
                ):
                    patch["skip_turn"] = True
                    reasons.append("STALE_PAYMENT_UPDATE")
                    reason_code = "STALE_PAYMENT_UPDATE"
                elif pay_status == "PAID":
                    req = dict(pending.get("request") or {})
                    if pay.get("transaction_id"):
                        req["payment_transaction_id"] = pay["transaction_id"]
                    patch["pending_order"] = {**pending, "request": req, "payment": pay}
                    patch["needs_resend"] = True
                    reason_code = "MOMO_PAID"
                elif pay_status in ("FAILED", "EXPIRED", "CANCELLED"):
                    next_attempt = int(state.get("order_attempt") or 1) + 1
                    cur_card = state.get("card")
                    keep_card = cur_card is not None and _ensure_utc(now) < _ensure_utc(cur_card.expires_at)
                    patch["order_attempt"] = next_attempt
                    patch["pending_order"] = None
                    patch["last_payment_outcome"] = pay
                    patch["status"] = TaskState.AWAITING_CONFIRMATION if keep_card else TaskState.EVALUATING
                    if not keep_card:
                        patch["card"] = None
                    reasons.append(f"MOMO_{pay_status}")
                    reason_code = f"MOMO_{pay_status}"
                elif not patch.get("needs_resend"):
                    patch["pending_order"] = {**pending, "payment": pay} if pay else pending
                    patch["skip_turn"] = True
                    reason_code = "MOMO_PENDING"

        # Revoke any open CONFIRM_APPROX_FACT user question whose observation was removed, denied, or superseded.
        eff_approx = patch["pending_approx"] if "pending_approx" in patch else list(state.get("pending_approx") or [])
        filtered_approx = [
            o for o in eff_approx
            if (o.get("live_product_id") or o.get("liveProductId")) in world.cart
        ]
        if len(filtered_approx) != len(eff_approx):
            patch["pending_approx"] = filtered_approx
            eff_approx = filtered_approx
        open_approx_ids = {
            str(o.get("observation_id") or o.get("observationId") or "")
            for o in eff_approx
        }
        eff_uq = patch["user_question"] if "user_question" in patch else state.get("user_question")
        if isinstance(eff_uq, dict) and eff_uq.get("reason_code") == "CONFIRM_APPROX_FACT":
            uq_obs = (eff_uq.get("data") or {}).get("observation") or {}
            uq_obs_id = str(uq_obs.get("observation_id") or uq_obs.get("observationId") or "")
            if not uq_obs_id or uq_obs_id not in open_approx_ids:
                patch["user_question"] = None
                if state.get("status") == TaskState.ASKING_USER and not patch.get("stopped"):
                    patch["status"] = TaskState.EVALUATING
                uq_lp = uq_obs.get("live_product_id") or uq_obs.get("liveProductId")
                existing_touched = set(patch.get("touched_ids") or [])
                if uq_lp and uq_lp in world.cart:
                    existing_touched.add(str(uq_lp))
                else:
                    existing_touched.update(world.cart.keys())
                patch["touched_ids"] = sorted(existing_touched)

        current_blocked = patch.get("blocked_actions", prev_blocked)
        if current_blocked:
            merged_for_refresh = {**state, **patch}
            after_refresh = refresh_blocked(current_blocked, merged_for_refresh, now=now)
            if after_refresh != current_blocked:
                patch["blocked_actions"] = after_refresh

        if reasons:
            patch["reasons"] = reasons
        await _log_trace(deps, task.task_id, "perceive", reason_code, evidence, trace_data, t0)
        return patch

    async def evaluate_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        if (
            state.get("skip_turn")
            or state.get("stopped")
            or state.get("status") == TaskState.ORDERING
            or state.get("pending_order") is not None
            or state.get("order") is not None
            or state.get("confirmed_order") is not None
            or state.get("cancel_order_id") is not None
        ):
            return {}

        world: WorldModel = state.get("world") or WorldModel()
        facts: list[Fact] = list(state.get("facts") or [])
        evaluations: dict[str, dict[str, Any]] = dict(state.get("evaluations") or {})
        offers: dict[str, Offer] = dict(state.get("offers") or {})
        quote_cache: dict[str, Any] = dict(state.get("quote_cache") or {})
        card: ConfirmCard | None = state.get("card")
        now = deps.now()

        # Drop items removed from cart
        for stale_id in [lp_id for lp_id in list(evaluations.keys()) if lp_id not in world.cart]:
            evaluations.pop(stale_id, None)
            offers.pop(stale_id, None)

        touched = set(state.get("touched_ids") or [])
        # Always include items not yet evaluated and the active card's item
        for lp_id in world.cart:
            if lp_id not in evaluations:
                touched.add(lp_id)
        if card is not None:
            touched.add(card.live_product_id)

        eligible_for_quote: list[CartItem] = []
        for lp_id in touched:
            if lp_id not in world.cart:
                evaluations.pop(lp_id, None)
                offers.pop(lp_id, None)
                continue
            ci = world.cart[lp_id]
            ev = evaluate_constraints(task, ci, facts, None)
            ev_dict = ev.model_dump(mode="json")
            evaluations[lp_id] = ev_dict
            if _all_non_budget_pass(ev_dict):
                eligible_for_quote.append(ci)
            else:
                offers.pop(lp_id, None)

        patch: dict[str, Any] = {}
        if eligible_for_quote and deps.client is not None:
            vouchers = list(world.live_vouchers.values())
            try:
                new_offers = await choose_best_offers(
                    deps.client,
                    task,
                    eligible_for_quote,
                    vouchers,
                    quote_cache,
                    now,
                    budget=5,
                )
            except PlatformError as exc:
                if exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED"):
                    patch["stopped"] = True
                    patch["reasons"] = [exc.code]
                    return patch
                new_offers = {}

            for lp_id, offer in new_offers.items():
                offers[lp_id] = offer
                ci = world.cart[lp_id]
                ev_with_quote = evaluate_constraints(task, ci, facts, offer.quote)
                evaluations[lp_id] = ev_with_quote.model_dump(mode="json")

        # Invalidate active confirmation card if expired, item removed/failing, or total changed
        eval_trace: dict[str, Any] = {"evaluated": len(touched), "quoted": len(eligible_for_quote)}
        if card is not None:
            card_lp = card.live_product_id
            card_ev = evaluations.get(card_lp)
            card_off = offers.get(card_lp)
            invalid = (
                now >= card.expires_at
                or card_lp not in world.cart
                or card_ev is None
                or card_off is None
                or not _all_non_budget_pass(card_ev)
                or card_ev.get("budget") != "PASS"
                or card_off.quote.total != card.total
            )
            if invalid:
                if now >= card.expires_at:
                    inv_reason = "CARD_EXPIRED"
                elif card_lp not in world.cart:
                    inv_reason = "ITEM_REMOVED"
                elif card_ev is None or not _all_non_budget_pass(card_ev):
                    inv_reason = "CONSTRAINT_NO_LONGER_MET"
                else:
                    inv_reason = "CONFIRM_TOTAL_CHANGED"
                patch["card"] = None
                patch["gated_confirm"] = None
                patch["gate_since"] = None
                patch["cleanup_cart"] = True
                existing_reasons = list(state.get("reasons") or [])
                if "CARD_INVALIDATED" not in existing_reasons:
                    existing_reasons.append("CARD_INVALIDATED")
                if state.get("gated_confirm") is not None and inv_reason not in existing_reasons:
                    existing_reasons.append(inv_reason)
                patch["reasons"] = existing_reasons
                eval_trace["card_invalidated"] = True
                eval_trace["invalidated_card_id"] = card.card_id
                eval_trace["invalidated_live_product_id"] = card_lp
                eval_trace["invalidated_reason"] = inv_reason

        patch["evaluations"] = evaluations
        patch["offers"] = offers
        patch["quote_cache"] = quote_cache
        await _log_trace(
            deps,
            task.task_id,
            "evaluate",
            "EVALUATED",
            [],
            eval_trace,
            t0,
        )
        return patch

    async def decide_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        if state.get("skip_turn"):
            skip_reasons = state.get("reasons") or []
            return {
                "decision": Decision(action="WAIT", reason_code=skip_reasons[-1] if skip_reasons else "DUPLICATE_EVENT"),
                "needs_dialogue": False,
            }
        res = guard(state, now=deps.now())
        if isinstance(res, Decision):
            await _log_trace(
                deps,
                task.task_id,
                "decide",
                res.reason_code,
                [],
                {"action": res.action, "live_product_id": res.live_product_id, "attribute": res.attribute},
                t0,
            )
            return {"decision": res, "needs_dialogue": False, "next_dialogue_at": None}
        await _log_trace(
            deps,
            task.task_id,
            "decide",
            "ACTION_SPACE_READY",
            [],
            {"products": [p.live_product_id for p in res.products], "signature": res.signature()},
            t0,
        )
        return {"decision": None, "needs_dialogue": True}

    def route_after_decide(state: AgentState) -> str:
        item = state.get("item")
        pending = state.get("pending_order")
        if pending is not None and item is not None:
            if (
                item.kind == "user"
                and (item.payload or {}).get("type") == "USER_PAYMENT_RESULT"
                and state.get("needs_resend")
            ):
                return "send_order"
            if item.kind == "timer" and (item.payload or {}).get("type") == "ORDER_RETRY":
                if not state.get("stopped") and pending.get("payment_method") == "MoMo" and (pending.get("payment") or {}).get("status") == "PENDING":
                    return "send_order"
                return "reconcile_order"
        if state.get("needs_dialogue"):
            return "dialogue"
        decision = state.get("decision")
        if decision is not None and decision.action == "PLACE_ORDER":
            return "prepare_order"
        return "act"

    async def dialogue_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        now = deps.now()
        is_replan = bool(state.get("needs_replan"))
        patch: dict[str, Any] = {
            "needs_dialogue": False,
            "needs_replan": False,
            "proposed_action": None,
        }

        working = dict(state)
        working["needs_replan"] = False
        working["proposed_action"] = None

        res = guard(working, now=now)
        if isinstance(res, Decision):
            patch["decision"] = res
            patch["next_dialogue_at"] = None
            return patch
        space: ActionSpace = res

        if deps.dialogue_mode != "adaptive":
            dec = legacy_dialogue(space, working, now=now)
            await _log_trace(
                deps,
                task.task_id,
                "decide",
                dec.reason_code,
                [],
                {"action": dec.action, "live_product_id": dec.live_product_id, "attribute": dec.attribute},
                t0,
            )
            patch["decision"] = dec
            return patch

        sig = space.signature()
        item = state.get("item")
        budget = dict(working.get("llm_budget") or {}) or create_llm_budget(
            capacity=deps.llm_budget_capacity,
            refill_per_min=deps.llm_budget_refill_per_min,
            reserve_p0=deps.llm_budget_reserve_p0,
            now=now,
        )
        llm_calls = int(working.get("llm_calls") or 0)
        turn_llm_calls = int(working.get("turn_llm_calls") or 0)
        replans = int(working.get("replans_this_turn") or 0)
        blocked = dict(working.get("blocked_actions") or {})
        outcomes = list(working.get("last_outcomes") or [])

        async def _call_planner(cur_space: ActionSpace, stage: str) -> ProposedAction | None:
            nonlocal budget, llm_calls, turn_llm_calls
            meter = LlmCallMeter(
                llm_calls=llm_calls,
                max_llm_calls=task.limits.max_llm_calls,
                turn_llm_calls=turn_llm_calls,
                max_turn_calls=MAX_LLM_CALLS_PER_TURN,
                budget=budget,
                budget_cls="P1",
            )
            if deps.llm is None or not meter.can_spend():
                await _log_trace(
                    deps,
                    task.task_id,
                    "dialogue",
                    "BUDGET_FALLBACK",
                    [],
                    {"stage": stage, "tokens": budget.get("tokens"), "llm_calls": llm_calls, "turn_llm_calls": turn_llm_calls},
                    t0,
                )
                return None
            ctx = build_dialogue_context(working, space=cur_space, now=now)
            rendered_ctx = ctx.render()
            await _log_trace(
                deps,
                task.task_id,
                "dialogue",
                "DIALOGUE_CONTEXT",
                [],
                {"stage": stage, "context": rendered_ctx},
                t0,
            )
            if stage == "replan":
                await _log_trace(
                    deps,
                    task.task_id,
                    "dialogue",
                    "REPLANNED",
                    [],
                    {"replans_this_turn": replans, "last_outcome": outcomes[-1] if outcomes else None},
                    t0,
                )
            planned_out = await plan_dialogue(
                deps.llm,
                ctx,
                rendered_user_msg=rendered_ctx,
                before_request=meter.try_spend,
            )
            budget = meter.budget
            llm_calls = meter.llm_calls
            turn_llm_calls = meter.turn_llm_calls
            working["llm_budget"] = budget
            working["llm_calls"] = llm_calls
            working["turn_llm_calls"] = turn_llm_calls
            patch["llm_budget"] = budget
            patch["llm_calls"] = llm_calls
            patch["turn_llm_calls"] = turn_llm_calls
            return planned_out

        async def _record_rejection(outcome: dict[str, Any]) -> None:
            nonlocal blocked, outcomes
            ak = outcome.get("action_key")
            if ak:
                blocked[ak] = outcome
            outcomes = _append_outcome(outcomes, outcome)
            working["blocked_actions"] = blocked
            working["last_outcomes"] = outcomes
            patch["blocked_actions"] = blocked
            patch["last_outcomes"] = outcomes
            await _log_trace(deps, task.task_id, "dialogue", "DIALOGUE_OUTCOME", [], outcome, t0)

        async def _validate_with_replan(cur_space: ActionSpace, proposed: ProposedAction, source_label: str) -> Decision:
            nonlocal replans, space
            await _log_trace(
                deps,
                task.task_id,
                "dialogue",
                "DIALOGUE_PROPOSED",
                [],
                {"source": source_label, "action": proposed.model_dump(mode="json")},
                t0,
            )
            dec, outcome = validate_dialogue_action(cur_space, proposed, working, now=now)
            if outcome is None:
                return dec
            await _record_rejection(outcome)
            if replans >= MAX_REPLANS_PER_TURN:
                return Decision(action="WAIT", reason_code="ACTION_REJECTED", data={"outcome": outcome})

            # One replan with refreshed ActionSpace and freshly built context
            replans += 1
            patch["replans_this_turn"] = replans
            working["replans_this_turn"] = replans
            rebuilt = guard(working, now=now)
            if isinstance(rebuilt, Decision):
                return rebuilt
            space = rebuilt
            replan_prop = await _call_planner(space, "replan")
            if replan_prop is None:
                return Decision(action="WAIT", reason_code="ACTION_REJECTED", data={"outcome": outcome})
            await _log_trace(
                deps,
                task.task_id,
                "dialogue",
                "DIALOGUE_PROPOSED",
                [],
                {"source": "replan", "action": replan_prop.model_dump(mode="json")},
                t0,
            )
            dec2, outcome2 = validate_dialogue_action(space, replan_prop, working, now=now)
            if outcome2 is None:
                return dec2
            await _record_rejection(outcome2)
            return Decision(action="WAIT", reason_code="ACTION_REJECTED", data={"outcome": outcome2})

        # Entry 1: Replan triggered by gateway/platform rejection in act_node
        if is_replan:
            replan_prop = await _call_planner(space, "replan")
            if replan_prop is None:
                dec = Decision(action="WAIT", reason_code="ACTION_REJECTED", data={"outcome": outcomes[-1] if outcomes else None})
            else:
                await _log_trace(
                    deps,
                    task.task_id,
                    "dialogue",
                    "DIALOGUE_PROPOSED",
                    [],
                    {"source": "replan", "action": replan_prop.model_dump(mode="json")},
                    t0,
                )
                dec, outcome = validate_dialogue_action(space, replan_prop, working, now=now)
                if outcome is not None:
                    await _record_rejection(outcome)
                    dec = Decision(action="WAIT", reason_code="ACTION_REJECTED", data={"outcome": outcome})
            patch["decision"] = dec
            patch["plan_signature"] = space.signature()
            patch["replan_pending"] = False
            patch["next_dialogue_at"] = _compute_next_dialogue_at(
                space,
                blocked,
                wait_s=dec.data.get("wait_s") if dec.reason_code == "PLANNED_WAIT" else None,
                now=now,
            )
            return patch

        # Entry 2: Action already proposed by understand_seller_turn on this turn (0 extra LLM calls)
        raw_proposed = state.get("proposed_action")
        if raw_proposed is not None:
            proposed = ProposedAction.model_validate(raw_proposed)
            dec = await _validate_with_replan(space, proposed, "understand")
            patch["decision"] = dec
            patch["plan_signature"] = space.signature()
            patch["replan_pending"] = False
            patch["next_dialogue_at"] = _compute_next_dialogue_at(
                space,
                blocked,
                wait_s=dec.data.get("wait_s") if dec.reason_code == "PLANNED_WAIT" else None,
                now=now,
            )
            return patch

        # Entry 3: Event-triggered planner (Spec 4.9)
        t_type = (item.payload or {}).get("type") if (item is not None and item.kind == "timer") else None
        sig_changed = sig != state.get("plan_signature")
        is_q_timeout = t_type == "QUESTION_TIMEOUT"
        is_dialogue_retry = t_type == "DIALOGUE_RETRY"
        was_deferred = bool(state.get("replan_pending"))
        triggered = sig_changed or is_q_timeout or is_dialogue_retry or was_deferred

        if not triggered:
            await _log_trace(deps, task.task_id, "dialogue", "PLAN_UNCHANGED", [], {"signature": sig}, t0)
            patch["decision"] = Decision(action="WAIT", reason_code="PLAN_UNCHANGED")
            patch["plan_signature"] = sig
            patch["replan_pending"] = False
            patch["next_dialogue_at"] = _compute_next_dialogue_at(
                space,
                blocked,
                keep_existing_at=state.get("next_dialogue_at"),
                now=now,
            )
            return patch

        # Coalesce rapid bursts of events while more items are still queued in TaskInbox (Review Focus 2)
        if item is not None and item.kind == "event" and deps.inbox_pending() > 0:
            await _log_trace(deps, task.task_id, "dialogue", "PLAN_DEFERRED", [], {"pending": deps.inbox_pending()}, t0)
            patch["decision"] = Decision(action="WAIT", reason_code="PLAN_DEFERRED")
            patch["replan_pending"] = True
            return patch

        planned = await _call_planner(space, "plan")
        # On first contact a wrong pin is actionable even when the planner elects to wait.
        if (planned is None or planned.type in ("wait", "ignore")) and not (
            working.get("questions") or working.get("agent_comments") or working.get("speech_log")
        ):
            first_ask = next(((c, attr) for c in space.candidates if c.status == "available" and
                              c.type == "ask_seller" and c.live_product_id != space.pinned
                              for attr in c.attributes_allowed if c.action_key == action_key("ask_seller", c.live_product_id, [attr])), None)
            discovery = next((c for c in space.candidates if c.status == "available" and
                              c.type == "request_recommendation" and c.live_product_id is None), None)
            if first_ask:
                candidate, attribute = first_ask
                planned = ProposedAction(type="ask_seller", live_product_id=candidate.live_product_id,
                                         attributes=[attribute])
            elif discovery:
                planned = ProposedAction(type="request_recommendation", question_id=discovery.question_id)
        if planned is None:
            dec = legacy_dialogue(space, working, now=now)
        else:
            dec = await _validate_with_replan(space, planned, "planner")

        patch["decision"] = dec
        patch["plan_signature"] = space.signature()
        patch["replan_pending"] = False
        patch["next_dialogue_at"] = _compute_next_dialogue_at(
            space,
            blocked,
            wait_s=dec.data.get("wait_s") if dec.reason_code == "PLANNED_WAIT" else None,
            now=now,
        )
        return patch

    async def prepare_order_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        decision = state.get("decision")
        if decision is None or decision.offer is None:
            return {"item": None, "confirmed_order": None}

        now = deps.now()
        gate_res = gate_check(state, deps, now)
        if gate_res is not None:
            await _log_trace(deps, task.task_id, "prepare_order", gate_res, [], {}, t0)
            gpatch: dict[str, Any] = {
                "item": None,
                "confirmed_order": None,
                "decision": Decision(action="WAIT", reason_code=gate_res),
            }
            if gate_res == "SPEECH_NOT_CAUGHT_UP":
                gpatch["gate_since"] = state.get("gate_since") or now.isoformat()
                if decision.reason_code == "USER_CONFIRMED":
                    card = state.get("card")
                    gpatch["gated_confirm"] = {
                        "card_id": card.card_id if card is not None else None,
                        "live_product_id": decision.live_product_id,
                        "offer": decision.offer.model_dump(mode="json"),
                        "payment_method": (decision.data or {}).get("payment_method") or "COD",
                    }
            else:
                gpatch["gate_since"] = None
                gpatch["gated_confirm"] = None
                gpatch["reasons"] = [*list(state.get("reasons") or []), gate_res]
            return gpatch

        # Catalog edits change attributes without raising the item version, so their event is
        # dropped and the quote cannot see them: read the item again right before ordering.
        world: WorldModel = state["world"]
        fail_reason: str | None = None
        revoked = False
        try:
            fresh = {i.live_product_id: i for i in await deps.client.get_cart(task.live_id)}
        except PlatformError as exc:
            fail_reason = f"RECHECK_ERROR:{exc.code}"
            revoked = exc.status == 401
        else:
            ci = fresh.get(decision.live_product_id)
            if ci is None:
                world.cart.pop(decision.live_product_id, None)
                fail_reason = "ITEM_REMOVED"
            else:
                world.cart[ci.live_product_id] = ci
                check = evaluate_constraints(task, ci, state.get("facts") or [], None)
                if (
                    check.category != "PASS"
                    or check.stock != "PASS"
                    or check.missing
                    or any(v != "PASS" for v in check.specs.values())
                ):
                    fail_reason = "CONSTRAINT_NO_LONGER_MET"
        if fail_reason is None and decision.reason_code == "AUTO_ORDER_MATCH" and task.unresolved_requirements:
            fail_reason = "UNVERIFIED_REQUIREMENT"
        if fail_reason is None and decision.reason_code == "AUTO_ORDER_MATCH":
            offer = decision.offer
            try:
                fresh_quote = await deps.client.quote(task.live_id, [
                    {"liveProductId": decision.live_product_id, "quantity": task.quantity}], voucher_code=offer.voucher_code)
            except PlatformError as exc:
                fail_reason = f"RECHECK_ERROR:{exc.code}"
                revoked = exc.status == 401
            else:
                if (fresh_quote.total != offer.quote.total or quote_budget_failure(task, decision.live_product_id, fresh_quote)
                        or fresh_quote.voucher_applied != offer.voucher_code
                        or deps.now() >= fresh_quote.expires_at):
                    fail_reason = "AUTO_QUOTE_CHANGED"
        # Checked last: reading the cart takes time, and an overdue timer may still be waiting in the inbox.
        if decision.reason_code == "USER_CONFIRMED" and fail_reason is None:
            cur_card = state.get("card")
            expected_cid = (state.get("confirmed_order") or {}).get("card_id")
            if (cur_card is None or cur_card.card_id != expected_cid or cur_card.live_product_id != decision.live_product_id
                    or cur_card.total != decision.offer.quote.total or cur_card.offer.voucher_code != decision.offer.voucher_code):
                fail_reason = "CARD_NOT_FOUND"
            elif _ensure_utc(deps.now()) >= _ensure_utc(cur_card.expires_at):
                fail_reason = "CARD_EXPIRED"
        if task.deadline_at is not None and deps.now() >= task.deadline_at:
            fail_reason = "TASK_DEADLINE"
        if fail_reason is not None:
            await _log_trace(deps, task.task_id, "prepare_order", fail_reason, [], {}, t0)
            patch = {
                "item": None,
                "confirmed_order": None,
                "gate_since": None,
                "gated_confirm": None,
                "world": world,
                # A failed read proves nothing about the item, so it stays in the buyer's cart.
                "cleanup_cart": fail_reason in ("ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET", "CARD_EXPIRED"),
                "touched_ids": list(world.cart.keys()),
                "reasons": [*list(state.get("reasons") or []), fail_reason],
                "decision": Decision(action="WAIT", reason_code=fail_reason),
            }
            if revoked:
                patch["stopped"] = True
            if fail_reason == "AUTO_QUOTE_CHANGED":
                patch["quote_cache"] = {}
            # After a failed read the card stays, so the buyer can press confirm again.
            if fail_reason in ("ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET", "TASK_DEADLINE", "CARD_EXPIRED"):
                patch["card"] = None
            if fail_reason == "TASK_DEADLINE":
                patch.update(stopped=True, stop_after_cleanup=True, cleanup_cart=True)
            return patch

        selected_method = str((decision.data or {}).get("payment_method") or "COD")
        selected_card_id = (decision.data or {}).get("card_id") or (
            state["card"].card_id if state.get("card") is not None else None
        )
        patch = gateway.prepare_order(
            state,
            decision.offer,
            decision.live_product_id,
            card_id=selected_card_id,
            payment_method=selected_method,
        )
        if not patch:
            await _log_trace(
                deps,
                task.task_id,
                "prepare_order",
                "PAYMENT_NOT_ALLOWED",
                [],
                {"payment_method": selected_method},
                t0,
            )
            return {
                "item": None,
                "confirmed_order": None,
                "gate_since": None,
                "gated_confirm": None,
                "world": world,
                "reasons": [*list(state.get("reasons") or []), "PAYMENT_NOT_ALLOWED"],
                "decision": Decision(action="WAIT", reason_code="PAYMENT_NOT_ALLOWED"),
            }
        patch["confirmed_order"] = None
        patch["gate_since"] = None
        patch["gated_confirm"] = None
        patch["world"] = world
        await _log_trace(
            deps,
            task.task_id,
            "prepare_order",
            "ORDER_PREPARED",
            [],
            {
                "operation_id": (patch.get("pending_order") or {}).get("operation_id"),
                "payment_method": selected_method,
            },
            t0,
        )
        return patch

    async def reconcile_order_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        pending = state.get("pending_order")
        now = deps.now()
        if not pending:
            return {"needs_resend": False, "item": None}

        op_id = pending["operation_id"]
        stopped = bool(state.get("stopped")) or (state.get("world") or WorldModel()).live_status == "ended"

        reconcile_start_iso = state.get("reconcile_started_at")
        if stopped and not reconcile_start_iso:
            reconcile_start_iso = now.isoformat()

        if (pending.get("payment_method") == "MoMo" and gateway.momo_provider is not None
                and not pending["request"].get("payment_transaction_id")):
            proof = await gateway.momo_provider.get_status(op_id)
            if (proof and proof.get("status") == "PAID" and proof.get("operation_id") == op_id
                    and proof.get("amount") == pending["request"]["expected_total"] and proof.get("transaction_id")
                    and proof.get("card_id") == pending.get("card_id")):
                pending = {**pending, "payment": proof,
                           "request": {**pending["request"], "payment_transaction_id": proof["transaction_id"]}}

        try:
            existing_order = await deps.client.get_order_by_operation(op_id)
        except PlatformError as exc:
            if exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED"):
                await _log_trace(deps, task.task_id, "reconcile_order", exc.code, [], {"operation_id": op_id}, t0)
                return {
                    "pending_order": None,
                    "status": TaskState.ENDED,
                    "stopped": True,
                    "needs_resend": False,
                    "last_payment_outcome": pending.get("payment"),
                    "reasons": ["ORDER_RESULT_UNKNOWN", exc.code],
                    "item": None,
                }
            # Network/5xx on by-operation check: check 2-minute cap if stopped
            if stopped and reconcile_start_iso:
                started_dt = datetime.fromisoformat(reconcile_start_iso)
                if (now - started_dt).total_seconds() >= RECONCILE_STOPPED_MAX_S:
                    await _log_trace(deps, task.task_id, "reconcile_order", "ORDER_RESULT_UNKNOWN", [], {"operation_id": op_id}, t0)
                    return {
                        "pending_order": None,
                        "status": TaskState.ENDED,
                        "needs_resend": False,
                        "last_payment_outcome": pending.get("payment"),
                        "reasons": ["ORDER_RESULT_UNKNOWN"],
                        "item": None,
                    }
            await _log_trace(deps, task.task_id, "reconcile_order", "RECONCILE_ERROR", [], {"code": exc.code}, t0)
            return {"reconcile_started_at": reconcile_start_iso, "needs_resend": False, "item": None}

        if existing_order is not None and not verified_receipt(existing_order, pending):
            since = reconcile_start_iso or now.isoformat()
            if (now - datetime.fromisoformat(since)).total_seconds() >= RECONCILE_STOPPED_MAX_S:
                return {"pending_order": None, "stopped": True, "status": TaskState.ENDED,
                        "last_payment_outcome": pending.get("payment"), "needs_resend": False,
                        "reasons": ["ORDER_RECEIPT_UNVERIFIED", "ORDER_RESULT_UNKNOWN"], "item": None}
            return {"stopped": True, "status": TaskState.ORDERING, "reconcile_started_at": since,
                    "needs_resend": False, "reasons": ["ORDER_RECEIPT_UNVERIFIED"], "item": None}
        if existing_order is not None:
            order_dict = existing_order.model_dump(by_alias=True, mode="json")
            await _log_trace(
                deps,
                task.task_id,
                "reconcile_order",
                "ORDER_RECONCILED_FOUND",
                [],
                {"order_id": existing_order.order_id, "operation_id": op_id},
                t0,
            )
            return {
                "order": order_dict,
                "pending_order": None,
                "card": None,
                "last_payment_outcome": None,
                "status": TaskState.ORDERED,
                "needs_resend": False,
                "item": None,
            }

        # Order not found on server:
        # If task stopped/ended -> NEVER resend; reconcile up to 2 minutes, then report ORDER_RESULT_UNKNOWN.
        if stopped:
            started_dt = datetime.fromisoformat(reconcile_start_iso) if reconcile_start_iso else now
            if (now - started_dt).total_seconds() >= RECONCILE_STOPPED_MAX_S:
                await _log_trace(deps, task.task_id, "reconcile_order", "ORDER_RESULT_UNKNOWN", [], {"operation_id": op_id}, t0)
                return {
                    "pending_order": None,
                    "status": TaskState.ENDED,
                    "needs_resend": False,
                    "last_payment_outcome": pending.get("payment"),
                    "reasons": ["ORDER_RESULT_UNKNOWN"],
                    "item": None,
                }
            await _log_trace(deps, task.task_id, "reconcile_order", "RECONCILE_ONLY_STOPPED", [], {"operation_id": op_id}, t0)
            return {"reconcile_started_at": reconcile_start_iso, "needs_resend": False, "item": None}

        # Still active and not found on server -> safe to resend the exact saved pending_order request!
        await _log_trace(deps, task.task_id, "reconcile_order", "RECONCILE_RESEND", [], {"operation_id": op_id}, t0)
        return {"needs_resend": True, "pending_order": pending}

    def route_after_reconcile(state: AgentState) -> str:
        return "send_order" if state.get("needs_resend") else END

    async def send_order_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        pending = state.get("pending_order") or {}
        req = pending.get("request") or {}
        lines = req.get("items") or []
        lp = lines[0].get("liveProductId") if len(lines) == 1 else None
        if lp and (state.get("needs_resend") or (pending.get("payment") or {}).get("status") in ("PAID", "PENDING")):
            try:
                item = next((item for item in await deps.client.get_cart(task.live_id) if item.live_product_id == lp), None)
                quote = await deps.client.quote(task.live_id, lines, voucher_code=req.get("voucher_code")) if item else None
            except PlatformError as exc:
                return {"needs_resend": False, "item": None, "reasons": [f"RECHECK_ERROR:{exc.code}"]}
            check = evaluate_constraints(task, item, state.get("facts") or [], quote) if item else None
            card = state.get("card")
            card_changed = pending.get("card_id") and (not card or card.card_id != pending["card_id"]
                            or deps.now() >= card.expires_at or not quote
                            or _offer_economics(quote) != _offer_economics(card.offer.quote))
            if (not check or check.category != "PASS" or check.stock != "PASS" or check.budget != "PASS"
                    or card_changed or any(v != "PASS" for v in check.specs.values()) or quote.total != req["expected_total"]
                    or quote.voucher_applied != req.get("voucher_code") or deps.now() >= quote.expires_at):
                return {"stopped": True, "status": TaskState.ORDERING, "needs_resend": False, "item": None,
                        "reasons": ["CHECKOUT_CONTEXT_CHANGED"], "reconcile_started_at": deps.now().isoformat()}
        coverage = {**state, "gate_since": pending.get("audio_cutoff") or pending.get("created_at")}
        res, patch = await gateway.send_order(state, context_changed=lambda: bool(
            deps.inbox_pending() or (deps.audio_mode == "on" and gate_check(coverage, deps, deps.now()))))
        if task.close_mode == "auto_order" and res.status == "REJECTED" and (patch.get("last_payment_outcome") or {}).get("status") in ("FAILED", "EXPIRED", "CANCELLED"):
            patch.update(status=TaskState.ENDED, stopped=True)
        patch["needs_resend"] = False
        patch["item"] = None
        if res.status == "REJECTED" and res.code:
            patch["reasons"] = [*list(state.get("reasons") or []), f"ORDER_REJECTED:{res.code}"]
            # If rejected because price/voucher changed, clear quote cache so next evaluation re-quotes fresh
            if res.code in ("PRICE_CHANGED", "VOUCHER_INVALID", "VOUCHER_EXHAUSTED"):
                patch["quote_cache"] = {}
        await _log_trace(
            deps,
            task.task_id,
            "send_order",
            f"ORDER_{res.status}",
            [],
            {"code": res.code},
            t0,
        )
        return patch

    async def act_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        world: WorldModel = state.get("world") or WorldModel()
        facts: list[Fact] = list(state.get("facts") or [])
        decision = state.get("decision")
        now = deps.now()
        patch: dict[str, Any] = {"item": None, "cleanup_cart": False, "stop_after_cleanup": False, "cancel_order_id": None}

        # Handle explicit user order cancellation
        cancel_id = state.get("cancel_order_id")
        if cancel_id:
            res, cpatch = await gateway.cancel_order(state, cancel_id)
            patch.update(cpatch)
            await _log_trace(deps, task.task_id, "act", f"CANCEL_{res.status}", [], {"order_id": cancel_id}, t0)
            return patch

        # Cleanup agent-added cart items if a card expired, was rejected, or was invalidated without replacement
        working_state = dict(state)
        if state.get("cleanup_cart") and (state.get("stop_after_cleanup") or not (decision and decision.action == "PROPOSE")):
            for cid in list(working_state.get("added_cart_item_ids") or []):
                _, rpatch = await gateway.remove_from_cart(working_state, cid)
                working_state.update(rpatch)
                patch.update(rpatch)

        if state.get("stop_after_cleanup"):
            patch["stopped"] = True
            patch["status"] = TaskState.ENDED
            # The deadline refusal has its own line from prepare_order.
            late = decision is not None and decision.reason_code == "TASK_DEADLINE"
            await _log_trace(deps, task.task_id, "act", "TASK_DEADLINE" if late else "USER_REJECTED_STOP", [], {}, t0)
            return patch

        if decision is None:
            return patch

        def _post_dialogue_meta(merged: dict[str, Any], *, wait_s: int | None = None) -> dict[str, Any]:
            if deps.dialogue_mode != "adaptive":
                return {}
            post_res = guard(merged, now=now)
            if isinstance(post_res, ActionSpace):
                return {
                    "plan_signature": post_res.signature(),
                    "next_dialogue_at": _compute_next_dialogue_at(
                        post_res,
                        merged.get("blocked_actions") or {},
                        wait_s=wait_s,
                        now=now,
                    ),
                }
            return {"next_dialogue_at": None}

        if decision.action == "DISCUSS_PRODUCT" or (decision.action == "ANSWER_SELLER" and decision.live_product_id):
            ref = decision.data["request_id"]
            if decision.action == "ANSWER_SELLER":
                row = next((q for q in pending_requests(working_state, now) if q["id"] == ref), {})
                # A literal buyer disclosure is stable during a new VAD segment. A follow-up
                # question or a response to an older turn depends on the current conversation.
                latest = (working_state.get("speech_log") or [{}])[-1]
                approved = public_facts(working_state)
                disclosures = [approved[key] for key in (decision.data["fact_ids"] or row.get("fact_ids", []))
                               if key in approved]
                needs_current_turn = (bool(decision.data.get("inquiry"))
                                      or latest.get("speech_id") != row.get("speech_id")
                                      or any(_named_items_in_text(world, text) or "?" in text for text in disclosures))
                pending = deps.audio_pending if needs_current_turn else deps.transcript_pending
                result, reply_patch = await gateway.answer_seller(
                    working_state, decision.live_product_id, ref, fact_ids=decision.data["fact_ids"],
                    message=decision.data.get("message"), inquiry=decision.data.get("inquiry"),
                    context_pending=lambda: bool(deps.inbox_pending() or pending(working_state)),
                )
            else:
                result, reply_patch = await gateway.discuss_product(
                    working_state, decision.live_product_id, decision.data,
                    context_pending=lambda: bool(deps.inbox_pending() or (
                        deps.transcript_pending(working_state) if decision.live_product_id is None else deps.audio_pending(working_state)
                    )),
                )
            patch.update(reply_patch)
            if result.status != "SUCCESS":
                key = decision.data["action_key"]
                outcome = make_outcome(key, "gateway", result.code or "UNKNOWN", state=working_state,
                                       now=now, retry_after_s=result.retry_after_s)
                patch["blocked_actions"] = {**(working_state.get("blocked_actions") or {}), key: outcome}
                patch["last_outcomes"] = _append_outcome(list(working_state.get("last_outcomes") or []), outcome)
            trace_data = {"code": result.code}
            if decision.action == "ANSWER_SELLER" and result.status == "SUCCESS" and reply_patch.get("agent_comments"):
                sent = reply_patch["agent_comments"][-1]
                trace_data.update(comment_id=sent.get("comment_id"), text=sent["text"])
            await _log_trace(deps, task.task_id, "act", f"{decision.action}_{result.status}",
                             [ref], trace_data, t0)
            patch.update(_post_dialogue_meta({**working_state, **patch}))
            return patch

        if decision.action == "ASK_SELLER" and decision.live_product_id and (decision.attributes or decision.attribute):
            ci = world.cart.get(decision.live_product_id)
            if ci is not None:
                attrs = decision.attributes if decision.attributes else [decision.attribute]
                intent = decision.data.get("intent") or "ask"
                src_obs_id = decision.data.get("source_observation_id")
                res, apatch = await gateway.ask_seller(
                    working_state,
                    ci,
                    attrs if len(attrs) > 1 else attrs[0],
                    intent=intent,
                    source_observation_id=src_obs_id,
                    budget_cls="P1",
                    context_pending=(lambda: deps.inbox_pending() or (
                        deps.transcript_pending(working_state) if intent == "ask" else deps.audio_pending(working_state)
                    ))
                    if deps.dialogue_mode == "adaptive" else None,
                )
                patch.update(apatch)
                working_state.update(apatch)
                await _log_trace(
                    deps,
                    task.task_id,
                    "act",
                    f"ASK_SELLER_{res.status}",
                    [],
                    {
                        "live_product_id": ci.live_product_id,
                        "attribute": decision.attribute,
                        "attributes": attrs,
                        "intent": intent,
                        "code": res.code,
                    },
                    t0,
                )
                if deps.dialogue_mode == "adaptive":
                    ak = decision.data.get("action_key") or action_key("ask_seller", ci.live_product_id, attrs)
                    blocked = dict(working_state.get("blocked_actions") or {})
                    outcomes = list(working_state.get("last_outcomes") or [])
                    if res.status == "SUCCESS":
                        ok_out = make_outcome(ak, "gateway", "OK", state=working_state, now=now, status="accepted")
                        blocked.pop(ak, None)
                        outcomes = _append_outcome(outcomes, ok_out)
                        patch["blocked_actions"] = blocked
                        patch["last_outcomes"] = outcomes
                        working_state["blocked_actions"] = blocked
                        working_state["last_outcomes"] = outcomes
                        await _log_trace(deps, task.task_id, "act", "DIALOGUE_OUTCOME", [], ok_out, t0)
                        patch.update(_post_dialogue_meta({**working_state, **patch}))
                    else:
                        code = res.code or "UNKNOWN"
                        src: Literal["gateway", "platform"] = "gateway" if code in _GATEWAY_CODES else "platform"
                        out = make_outcome(
                            ak,
                            src,
                            code,
                            state=working_state,
                            now=now,
                            retry_after_s=res.retry_after_s,
                        )
                        blocked[ak] = out
                        outcomes = _append_outcome(outcomes, out)
                        patch["blocked_actions"] = blocked
                        patch["last_outcomes"] = outcomes
                        working_state["blocked_actions"] = blocked
                        working_state["last_outcomes"] = outcomes
                        await _log_trace(deps, task.task_id, "act", "DIALOGUE_OUTCOME", [], out, t0)

                        replans = int(state.get("replans_this_turn") or 0)
                        if code != "CONTEXT_CHANGED" and decision.reason_code == "PLANNED_ASK_SELLER" and replans < MAX_REPLANS_PER_TURN:
                            patch.pop("item", None)  # keep item for replan turn
                            patch["needs_replan"] = True
                            patch["proposed_action"] = None
                            patch["replans_this_turn"] = replans + 1
                            return patch

                        patch["decision"] = Decision(action="WAIT", reason_code="ACTION_REJECTED", data={"outcome": out})
                        patch.update(_post_dialogue_meta({**working_state, **patch}))
                return patch

        elif decision.action == "PROPOSE" and decision.live_product_id and decision.offer is not None:
            ci = world.cart.get(decision.live_product_id)
            if ci is not None:
                gate_res = gate_check(state, deps, now)
                if gate_res is not None:
                    await _log_trace(deps, task.task_id, "act", gate_res, [], {}, t0)
                    patch["decision"] = Decision(action="WAIT", reason_code=gate_res)
                    if gate_res == "SPEECH_NOT_CAUGHT_UP":
                        patch["gate_since"] = state.get("gate_since") or now.isoformat()
                    else:
                        patch["gate_since"] = None
                        patch["reasons"] = [*list(state.get("reasons") or []), gate_res]
                    return patch
                patch["gate_since"] = None
                patch["gated_confirm"] = None
                if task.close_mode == "confirm_first" and task.permissions.add_to_cart:
                    _, cpatch = await gateway.add_to_cart(working_state, ci)
                    working_state.update(cpatch)
                    patch.update(cpatch)
                expires = min(now + timedelta(seconds=task.limits.confirm_timeout_s), decision.offer.quote.expires_at)
                card = ConfirmCard(
                    card_id=f"card_{uuid.uuid4().hex[:8]}",
                    live_product_id=ci.live_product_id,
                    offer=decision.offer,
                    total=decision.offer.quote.total,
                    expires_at=expires,
                    evidence=[*_collect_evidence(ci, facts), *(f"buyer_check:{r}" for r in task.unresolved_requirements)],
                )
                patch["card"] = card
                patch["status"] = TaskState.AWAITING_CONFIRMATION
                await _log_trace(
                    deps,
                    task.task_id,
                    "act",
                    "PROPOSE_CARD",
                    card.evidence,
                    {"card_id": card.card_id, "total": card.total, "voucher": decision.offer.voucher_code},
                    t0,
                )
                return patch

        elif decision.action == "ASK_USER":
            if decision.reason_code == "SELLER_NEEDS_CONTEXT":
                patch["seller_requests"] = [{**r, "asked_buyer": True} if r["id"] == decision.data["request_id"] else r
                                            for r in pending_requests(working_state, now)]
            patch["user_question"] = {
                "question_id": f"uq_{uuid.uuid4().hex[:8]}",
                "reason_code": decision.reason_code,
                "live_product_id": decision.live_product_id,
                "attribute": decision.attribute,
                "data": decision.data,
                "asked_at": now.isoformat(),
            }
            if decision.reason_code in ("SELLER_NEEDS_CONTEXT", "PICK_TARGET_PRODUCT", "OVER_BUDGET_OPTIONS", "OUT_OF_QUESTIONS_OPTIONS"):
                patch["user_question"]["expires_at"] = (now + timedelta(seconds=task.limits.reply_timeout_s)).isoformat()
            if decision.reason_code == "PICK_TARGET_PRODUCT" and decision.data.get("signature"):
                patch["asked_pick_signature"] = decision.data["signature"]
            elif decision.reason_code == "OVER_BUDGET_OPTIONS" and decision.live_product_id and decision.data.get("total"):
                asked_ob = dict(state.get("asked_over_budget") or {})
                asked_ob[decision.live_product_id] = int(decision.data["total"])
                patch["asked_over_budget"] = asked_ob
            elif decision.reason_code == "OUT_OF_QUESTIONS_OPTIONS":
                patch["notified_out_of_questions"] = True
            patch["status"] = TaskState.ASKING_USER
            await _log_trace(deps, task.task_id, "act", "ASK_USER", [], {"reason": decision.reason_code}, t0)
            return patch

        elif decision.action == "NOTIFY":
            if decision.reason_code == "OUT_OF_QUESTIONS":
                patch["notified_out_of_questions"] = True
            patch["status"] = TaskState.WATCHING
            patch["reasons"] = [*list(state.get("reasons") or []), decision.reason_code]
            patch.update(_post_dialogue_meta({**working_state, **patch}))
            await _log_trace(deps, task.task_id, "act", decision.reason_code, [], {}, t0)
            return patch

        elif decision.action == "STOP":
            current = state.get("status", TaskState.WATCHING)
            next_status = current if current in (TaskState.ORDERED, TaskState.CANCELLED) else TaskState.ENDED
            patch["status"] = next_status
            if decision.reason_code == "TASK_DEADLINE":
                patch.update(stopped=True, card=None, user_question=None)
            patch["next_dialogue_at"] = None
            if next_status == TaskState.ENDED and not state.get("order"):
                # Spec 8.6: summarize why each item was rejected when live ends without an order
                summary = [*list(state.get("reasons") or []), decision.reason_code]
                for lp_id, ev_dict in (state.get("evaluations") or {}).items():
                    ev_reasons = ev_dict.get("reasons") or []
                    if ev_reasons:
                        summary.append(f"{lp_id}:{','.join(ev_reasons)}")
                summary.extend(task.unresolved_requirements)
                if not state.get("evaluations"):
                    summary.extend(f"UNVERIFIED:{spec.key}" for spec in task.hard.specs)
                    summary.append("NO_VERIFIED_OFFER")
                patch["reasons"] = list(dict.fromkeys(summary))
            await _log_trace(deps, task.task_id, "act", decision.reason_code, [], {"status": str(next_status)}, t0)
            return patch

        else:  # WAIT
            if decision.reason_code == "QUESTION_DROPPED" and decision.data.get("question_id"):
                qid = decision.data["question_id"]
                updated_qs = [
                    q.model_copy(update={"status": "timeout"}) if q.question_id == qid and q.status == "waiting" else q
                    for q in (state.get("questions") or [])
                ]
                patch["questions"] = updated_qs
            if state.get("pending_order"):
                patch["status"] = TaskState.ORDERING
                return patch
            eff_questions = patch["questions"] if "questions" in patch else (state.get("questions") or [])
            if decision.reason_code == "WAITING_LIVE_START":
                patch["status"] = TaskState.SCHEDULED
            elif state.get("card") is not None:
                patch["status"] = TaskState.AWAITING_CONFIRMATION
            elif state.get("user_question") is not None:
                patch["status"] = TaskState.ASKING_USER
            elif any(q.status == "waiting" for q in eff_questions):
                patch["status"] = TaskState.WAITING_REPLY
            elif state.get("status") not in (TaskState.ORDERING, TaskState.ORDERED, TaskState.CANCELLED, TaskState.ENDED):
                patch["status"] = TaskState.WATCHING
            if decision.reason_code in ("QUESTION_DROPPED", "PLANNED_WAIT", "ACTION_REJECTED", "ACTION_BLOCKED", "VALIDATION_REJECTED"):
                wait_s = decision.data.get("wait_s") if decision.reason_code == "PLANNED_WAIT" else None
                patch.update(_post_dialogue_meta({**working_state, **patch}, wait_s=wait_s))
            await _log_trace(deps, task.task_id, "act", decision.reason_code, [], {}, t0)
            return patch

        return patch

    def route_after_act(state: AgentState) -> str:
        return "dialogue" if state.get("needs_replan") else END

    builder = StateGraph(AgentState)
    builder.add_node("perceive", perceive)
    builder.add_node("evaluate", evaluate_node)
    builder.add_node("decide", decide_node)
    builder.add_node("dialogue", dialogue_node)
    builder.add_node("prepare_order", prepare_order_node)
    builder.add_node("reconcile_order", reconcile_order_node)
    builder.add_node("send_order", send_order_node)
    builder.add_node("act", act_node)

    builder.add_edge(START, "perceive")
    builder.add_edge("perceive", "evaluate")
    builder.add_edge("evaluate", "decide")
    builder.add_conditional_edges(
        "decide",
        route_after_decide,
        {
            "dialogue": "dialogue",
            "prepare_order": "prepare_order",
            "reconcile_order": "reconcile_order",
            "send_order": "send_order",
            "act": "act",
        },
    )
    builder.add_edge("dialogue", "act")
    builder.add_conditional_edges(
        "prepare_order",
        lambda state: "send_order" if state.get("pending_order") else "act",
        {"send_order": "send_order", "act": "act"},
    )
    builder.add_conditional_edges(
        "reconcile_order",
        route_after_reconcile,
        {"send_order": "send_order", END: END},
    )
    builder.add_edge("send_order", END)
    builder.add_conditional_edges("act", route_after_act, {"dialogue": "dialogue", END: END})
    return builder.compile(checkpointer=checkpointer)
