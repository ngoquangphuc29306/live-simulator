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
from typing import Any, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

from livedeal.constraints import evaluate as evaluate_constraints
from livedeal.gateway import ToolGateway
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
    may_change_a_spec,
    apply_event,
    apply_snapshot,
    extract_seller_observations,
    match_answer,
    merge_fact,
    resolve_product,
    switched_pin_with_open_question,
)
from livedeal.platform_client import PlatformError
from livedeal.policy import decide
from livedeal.pricing import choose_best_offers, drop_voucher

SEEN_EVENT_LIMIT = 500
RECONCILE_STOPPED_MAX_S = 120

ALLOWED_MSGPACK_MODULES = [
    ("livedeal.models", name)
    for name in (
        "ApproxObservation",
        "BuyerPreferences",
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
    reconcile_started_at: str | None
    listen_started_at: datetime | None
    recent_speech: list[str]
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
        "reconcile_started_at": None,
        "listen_started_at": None,
        "recent_speech": [],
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
        "skip_turn": False,
        "item": None,
        "decision": None,
        "reasons": [],
    }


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


def build_graph(deps: GraphDeps, checkpointer=None):
    """Builds the full LiveDeal StateGraph with separate prepare_order and send_order nodes."""
    gateway = deps.gateway or ToolGateway(deps.client, llm=deps.llm, trace=deps.trace, now=deps.now)

    async def perceive(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        item = state.get("item")
        now = deps.now()

        # Reset per-turn transient flags
        patch: dict[str, Any] = {
            "touched_ids": [],
            "confirmed_order": None,
            "cleanup_cart": False,
            "stop_after_cleanup": False,
            "cancel_order_id": None,
            "needs_resend": False,
            "skip_turn": False,
        }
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
            recent = [*list(state.get("recent_speech") or []), speech.text][-5:]
            patch["recent_speech"] = recent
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
            elif lp_id in world.cart:
                matched_q = match_answer(questions, lp_id, speech, reply_timeout_s=task.limits.reply_timeout_s)
                llm_calls = int(state.get("llm_calls") or 0)
                if deps.llm is not None and llm_calls < task.limits.max_llm_calls:
                    extracted, approx_obs = await extract_seller_observations(
                        deps.llm,
                        speech,
                        world.cart[lp_id],
                        speech_needs_confirm=deps.speech_needs_confirm,
                    )
                    patch["llm_calls"] = llm_calls + 1
                    for nf in extracted:
                        facts = merge_fact(facts, nf, speech_needs_confirm=deps.speech_needs_confirm)
                    patch["facts"] = facts
                    extracted_attrs = {f.attribute for f in extracted}
                    if approx_obs:
                        existing_approx = list(state.get("pending_approx") or [])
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
                                q.model_copy(update={"status": "answered"}) if q.question_id == matched_q.question_id else q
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
                patch["touched_ids"] = [lp_id]

        elif item.kind == "timer":
            payload = item.payload or {}
            t_type = payload.get("type")
            reason_code = f"TIMER_{t_type or 'UNKNOWN'}"
            if t_type == "QUESTION_TIMEOUT":
                qid = payload.get("question_id")
                updated_qs = []
                changed = False
                for q in questions:
                    if q.status == "waiting" and (qid is None or q.question_id == qid):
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
            elif t_type == "CONFIRM_TIMEOUT":
                card = state.get("card")
                cid = payload.get("card_id")
                if card is not None and (cid is None or card.card_id == cid):
                    dismissed = dict(state.get("dismissed_offers") or {})
                    dismissed[card.live_product_id] = card.total
                    patch["dismissed_offers"] = dismissed
                    patch["card"] = None
                    patch["cleanup_cart"] = True
                    if state.get("status") == TaskState.AWAITING_CONFIRMATION:
                        patch["status"] = TaskState.EVALUATING
                    reasons.append("CONFIRM_TIMEOUT")
            elif t_type == "TASK_DEADLINE":
                patch["stopped"] = True
                reasons.append("TASK_DEADLINE")
                if state.get("status") == TaskState.ORDERING and not state.get("reconcile_started_at"):
                    patch["reconcile_started_at"] = now.isoformat()
            elif t_type == "ORDER_RETRY":
                # Handled by reconcile_order node
                pass

        elif item.kind == "user":
            payload = item.payload or {}
            u_type = payload.get("type")
            reason_code = u_type or "USER_ACTION"

            if u_type == "USER_STOPPED":
                patch["stopped"] = True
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
                    patch["cleanup_cart"] = True
                    reasons.append("USER_REJECTED")
                    if payload.get("stop"):
                        patch["stop_after_cleanup"] = True
                    elif state.get("status") == TaskState.AWAITING_CONFIRMATION:
                        patch["status"] = TaskState.WATCHING

            elif u_type == "USER_ANSWERED" and payload.get("question_id") != (
                    state.get("user_question") or {}).get("question_id"):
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
                if grant_perm and hasattr(task.permissions, grant_perm):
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
                    obs = uq_data.get("observation") or {}
                    obs_id = obs.get("observation_id") or obs.get("observationId")
                    remaining_approx = [
                        o for o in (state.get("pending_approx") or [])
                        if (o.get("observation_id") or o.get("observationId")) != obs_id
                    ]
                    patch["pending_approx"] = remaining_approx
                    obs_lp = obs.get("live_product_id") or obs.get("liveProductId")
                    obs_attr = obs.get("attribute")
                    if choice in ("accept", "yes") and obs_lp and obs_attr:
                        confirmed_fact = Fact(
                            live_product_id=obs_lp,
                            attribute=obs_attr,
                            value=obs.get("value"),
                            source="user_confirmed_speech",
                            evidence_event_id=obs.get("speech_id") or obs.get("speechId") or "approx",
                            evidence_text=obs.get("quote"),
                            observed_at=now,
                            status="verified",
                        )
                        patch["facts"] = [*facts, confirmed_fact]
                        # Close any waiting question for this attribute so agent proceeds immediately
                        patch["questions"] = [
                            q.model_copy(update={"status": "answered"})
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

            elif u_type == "USER_CONFIRMED":
                card = state.get("card")
                cid = payload.get("card_id")
                fail_reason: str | None = None

                if card is None or (cid is not None and card.card_id != cid):
                    fail_reason = "CARD_NOT_FOUND"
                elif now >= card.expires_at:
                    fail_reason = "CARD_EXPIRED"
                elif state.get("stopped") or world.live_status != "live":
                    fail_reason = "TASK_OR_LIVE_STOPPED"
                elif not task.permissions.place_order:
                    fail_reason = "PERMISSION_DENIED"
                elif card.live_product_id not in world.cart:
                    fail_reason = "ITEM_REMOVED"
                else:
                    ci = world.cart[card.live_product_id]
                    re_eval = evaluate_constraints(task, ci, facts, None)
                    if (
                        re_eval.category != "PASS"
                        or re_eval.stock != "PASS"
                        or re_eval.missing
                        or any(v != "PASS" for v in re_eval.specs.values())
                    ):
                        fail_reason = "CONSTRAINT_NO_LONGER_MET"
                    else:
                        try:
                            fresh_quote = await deps.client.quote(
                                task.live_id,
                                [{"liveProductId": ci.live_product_id, "quantity": task.quantity}],
                                voucher_code=card.offer.voucher_code,
                            )
                        except PlatformError as exc:
                            fail_reason = f"QUOTE_ERROR:{exc.code}"
                            if exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED"):
                                patch["stopped"] = True
                        else:
                            voucher_broken = (
                                card.offer.voucher_code is not None
                                and (
                                    fresh_quote.voucher_applied != card.offer.voucher_code
                                    or any(r.startswith("VOUCHER_INVALID:") for r in fresh_quote.reasons)
                                )
                            )
                            if voucher_broken or fresh_quote.total != card.total or fresh_quote.total > task.hard.max_total_vnd:
                                fail_reason = "CONFIRM_TOTAL_CHANGED"
                                # Drop cached voucher / stale quote so evaluate re-quotes and builds a fresh card
                                if card.offer.voucher_code:
                                    drop_voucher(quote_cache, card.offer.voucher_code)
                                quote_cache.clear()
                                patch["quote_cache"] = quote_cache
                            else:
                                patch["confirmed_order"] = {
                                    "live_product_id": ci.live_product_id,
                                    "offer": Offer(quote=fresh_quote, voucher_code=card.offer.voucher_code),
                                }
                                reason_code = "CONFIRM_VERIFIED"

                if fail_reason is not None:
                    patch["card"] = None
                    if fail_reason in ("CARD_EXPIRED", "ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET", "TASK_OR_LIVE_STOPPED"):
                        patch["cleanup_cart"] = True
                    patch["touched_ids"] = list(world.cart.keys())
                    reasons.append(fail_reason)
                    reason_code = fail_reason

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
                patch["card"] = None
                patch["cleanup_cart"] = True
                existing_reasons = list(state.get("reasons") or [])
                if "CARD_INVALIDATED" not in existing_reasons:
                    patch["reasons"] = [*existing_reasons, "CARD_INVALIDATED"]

        patch["evaluations"] = evaluations
        patch["offers"] = offers
        patch["quote_cache"] = quote_cache
        await _log_trace(
            deps,
            task.task_id,
            "evaluate",
            "EVALUATED",
            [],
            {"evaluated": len(touched), "quoted": len(eligible_for_quote)},
            t0,
        )
        return patch

    async def decide_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        if state.get("skip_turn"):
            return {"decision": Decision(action="WAIT", reason_code="DUPLICATE_EVENT")}
        decision = decide(state, now=deps.now())
        await _log_trace(
            deps,
            task.task_id,
            "decide",
            decision.reason_code,
            [],
            {"action": decision.action, "live_product_id": decision.live_product_id, "attribute": decision.attribute},
            t0,
        )
        return {"decision": decision}

    def route_after_decide(state: AgentState) -> str:
        item = state.get("item")
        if (
            state.get("pending_order") is not None
            and item is not None
            and item.kind == "timer"
            and (item.payload or {}).get("type") == "ORDER_RETRY"
        ):
            return "reconcile_order"
        decision = state.get("decision")
        if decision is not None and decision.action == "PLACE_ORDER":
            return "prepare_order"
        return "act"

    async def prepare_order_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        decision = state.get("decision")
        if decision is None or decision.offer is None:
            return {"item": None, "confirmed_order": None}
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
        # Checked last: reading the cart takes time, and an overdue timer may still be waiting in the inbox.
        if task.deadline_at is not None and deps.now() >= task.deadline_at:
            fail_reason = "TASK_DEADLINE"
        if fail_reason is not None:
            await _log_trace(deps, task.task_id, "prepare_order", fail_reason, [], {}, t0)
            patch = {
                "item": None,
                "confirmed_order": None,
                "world": world,
                # A failed read proves nothing about the item, so it stays in the buyer's cart.
                "cleanup_cart": fail_reason in ("ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET"),
                "touched_ids": list(world.cart.keys()),
                "reasons": [*list(state.get("reasons") or []), fail_reason],
                "decision": Decision(action="WAIT", reason_code=fail_reason),
            }
            if revoked:
                patch["stopped"] = True
            # After a failed read the card stays, so the buyer can press confirm again.
            if fail_reason in ("ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET", "TASK_DEADLINE"):
                patch["card"] = None
            if fail_reason == "TASK_DEADLINE":
                patch.update(stopped=True, stop_after_cleanup=True, cleanup_cart=True)
            return patch

        patch = gateway.prepare_order(state, decision.offer, decision.live_product_id)
        patch["confirmed_order"] = None
        patch["world"] = world
        await _log_trace(
            deps,
            task.task_id,
            "prepare_order",
            "ORDER_PREPARED",
            [],
            {"operation_id": (patch.get("pending_order") or {}).get("operation_id")},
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
                        "reasons": ["ORDER_RESULT_UNKNOWN"],
                        "item": None,
                    }
            await _log_trace(deps, task.task_id, "reconcile_order", "RECONCILE_ERROR", [], {"code": exc.code}, t0)
            return {"reconcile_started_at": reconcile_start_iso, "needs_resend": False, "item": None}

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
                    "reasons": ["ORDER_RESULT_UNKNOWN"],
                    "item": None,
                }
            await _log_trace(deps, task.task_id, "reconcile_order", "RECONCILE_ONLY_STOPPED", [], {"operation_id": op_id}, t0)
            return {"reconcile_started_at": reconcile_start_iso, "needs_resend": False, "item": None}

        # Still active and not found on server -> safe to resend the exact saved pending_order request!
        await _log_trace(deps, task.task_id, "reconcile_order", "RECONCILE_RESEND", [], {"operation_id": op_id}, t0)
        return {"needs_resend": True}

    def route_after_reconcile(state: AgentState) -> str:
        return "send_order" if state.get("needs_resend") else END

    async def send_order_node(state: AgentState) -> dict[str, Any]:
        t0 = time.monotonic()
        task: ShoppingTask = state["task"]
        res, patch = await gateway.send_order(state)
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

        if decision.action == "ASK_SELLER" and decision.live_product_id and (decision.attributes or decision.attribute):
            ci = world.cart.get(decision.live_product_id)
            if ci is not None:
                attrs = decision.attributes if decision.attributes else [decision.attribute]
                res, apatch = await gateway.ask_seller(working_state, ci, attrs if len(attrs) > 1 else attrs[0])
                patch.update(apatch)
                await _log_trace(
                    deps,
                    task.task_id,
                    "act",
                    f"ASK_SELLER_{res.status}",
                    [],
                    {"live_product_id": ci.live_product_id, "attribute": decision.attribute, "attributes": attrs, "code": res.code},
                    t0,
                )
                return patch

        elif decision.action == "PROPOSE" and decision.live_product_id and decision.offer is not None:
            ci = world.cart.get(decision.live_product_id)
            if ci is not None:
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
                    evidence=_collect_evidence(ci, facts),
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
            patch["user_question"] = {
                "question_id": f"uq_{uuid.uuid4().hex[:8]}",
                "reason_code": decision.reason_code,
                "live_product_id": decision.live_product_id,
                "attribute": decision.attribute,
                "data": decision.data,
                "asked_at": now.isoformat(),
            }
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
            await _log_trace(deps, task.task_id, "act", decision.reason_code, [], {}, t0)
            return patch

        elif decision.action == "STOP":
            current = state.get("status", TaskState.WATCHING)
            next_status = current if current in (TaskState.ORDERED, TaskState.CANCELLED) else TaskState.ENDED
            patch["status"] = next_status
            if next_status == TaskState.ENDED and not state.get("order"):
                # Spec 8.6: summarize why each item was rejected when live ends without an order
                summary = list(state.get("reasons") or [])
                for lp_id, ev_dict in (state.get("evaluations") or {}).items():
                    ev_reasons = ev_dict.get("reasons") or []
                    if ev_reasons:
                        summary.append(f"{lp_id}:{','.join(ev_reasons)}")
                patch["reasons"] = summary
            await _log_trace(deps, task.task_id, "act", decision.reason_code, [], {"status": str(next_status)}, t0)
            return patch

        else:  # WAIT
            if decision.reason_code == "WAITING_LIVE_START":
                patch["status"] = TaskState.SCHEDULED
            elif state.get("card") is not None:
                patch["status"] = TaskState.AWAITING_CONFIRMATION
            elif state.get("user_question") is not None:
                patch["status"] = TaskState.ASKING_USER
            elif any(q.status == "waiting" for q in (state.get("questions") or [])):
                patch["status"] = TaskState.WAITING_REPLY
            elif state.get("status") not in (TaskState.ORDERING, TaskState.ORDERED, TaskState.CANCELLED, TaskState.ENDED):
                patch["status"] = TaskState.WATCHING
            await _log_trace(deps, task.task_id, "act", decision.reason_code, [], {}, t0)
            return patch

        return patch

    builder = StateGraph(AgentState)
    builder.add_node("perceive", perceive)
    builder.add_node("evaluate", evaluate_node)
    builder.add_node("decide", decide_node)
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
        {"prepare_order": "prepare_order", "reconcile_order": "reconcile_order", "act": "act"},
    )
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
    builder.add_edge("act", END)
    return builder.compile(checkpointer=checkpointer)
