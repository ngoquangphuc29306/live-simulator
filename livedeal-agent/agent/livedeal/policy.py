"""Guardrails, ActionSpace, unified ActionOutcome feedback, dialogue validator, and legacy fallback policy."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from livedeal.dialogue_memory import inquiry_objectives, pending_requests, permitted_clauses, public_facts, questions_remaining
from livedeal.constraints import Evaluation, _words
from livedeal.models import ConfirmCard, Decision, Fact, Offer, Question, QuestionIntent, ShoppingTask, TaskState, WorldModel
from livedeal.pricing import rank_candidates

MAX_WAIT_S = 60

VALID_INTENTS: tuple[str, ...] = get_args(QuestionIntent)

OUTCOME_RULES: dict[str, tuple[Literal["transient", "on_change", "permanent"], list[str]]] = {
    # guard
    "NO_PERMISSION": ("on_change", ["permission:ask_seller"]),
    "COOLDOWN": ("transient", []),
    "NO_QUESTIONS_LEFT": ("permanent", []),
    "ATTRIBUTE_ASKED_TWICE": ("permanent", []),
    # validator
    "NOT_IN_SPACE": ("on_change", ["space"]),
    "PARAM_OUT_OF_RANGE": ("on_change", ["space"]),
    "BLOCKED": ("on_change", ["space"]),
    # gateway
    "CONTEXT_CHANGED": ("transient", []),
    "COOLDOWN_ACTIVE": ("transient", []),
    "MAX_QUESTIONS_REACHED": ("permanent", []),
    "MAX_ATTRIBUTE_QUESTIONS": ("permanent", []),
    "TASK_STOPPED": ("permanent", []),
    "PERMISSION_DENIED": ("on_change", ["permission:ask_seller"]),
    "ITEM_NOT_PINNED": ("on_change", ["pinned"]),
    # platform (post_comment)
    "RATE_LIMITED": ("transient", []),
    "NETWORK_ERROR": ("transient", []),
    "LIVE_ENDED": ("permanent", []),
    "SCOPE_MISSING": ("permanent", []),
    "GRANT_REVOKED": ("permanent", []),
    "GRANT_EXPIRED": ("permanent", []),
    "GRANT_INVALID": ("permanent", []),
}


class EligibleProduct(BaseModel):
    live_product_id: str
    name: str
    why: Literal["target", "pinned", "allowed_unpinned"]
    missing: list[str] = Field(default_factory=list)
    askable: dict[str, int] = Field(default_factory=dict)
    open_questions: list[str] = Field(default_factory=list)
    observations: list[str] = Field(default_factory=list)


DialogueAction = Literal["answer_seller", "ask_buyer", "ask_product", "request_recommendation", "clarify_reference", "acknowledge", "ask_seller", "ask_buyer_observation", "drop_question", "ignore", "wait", "notify_buyer"]


class CandidateAction(BaseModel):
    action_key: str
    type: DialogueAction
    live_product_id: str | None = None
    attributes_allowed: list[str] = Field(default_factory=list)
    intents_allowed: list[str] = Field(default_factory=list)
    question_id: str | None = None
    observation_id: str | None = None
    status: Literal["available", "blocked"] = "available"
    outcome: dict[str, Any] | None = None


class ProposedAction(BaseModel):
    fact_ids: list[str] = Field(default_factory=list, max_length=4)
    message: str | None = Field(default=None, max_length=150)
    inquiry: str | None = Field(default=None, max_length=150, description="One standalone product question, without buyer claims or disclosures.")
    type: DialogueAction
    live_product_id: str | None = None
    attributes: list[str] = Field(default_factory=list)
    intent: QuestionIntent | None = None
    source_observation_id: str | None = None
    question_id: str | None = None
    wait_s: int | None = None
    reason: str = ""


class ActionSpace(BaseModel):
    products: list[EligibleProduct] = Field(default_factory=list)
    candidates: list[CandidateAction] = Field(default_factory=list)
    questions_left: int = 0
    cooldown_left_s: float = 0.0
    interactive: bool = False
    legacy_order: list[str] = Field(default_factory=list)
    # Compact state markers used purely for signature() computation (never persisted in checkpoint)
    pinned: str | None = None
    question_states: list[tuple[str, str]] = Field(default_factory=list)
    fact_states: list[tuple[str, str, str]] = Field(default_factory=list)
    observation_states: list[tuple[str, str, str]] = Field(default_factory=list)

    def signature(self) -> str:
        available = sorted((c.action_key, sorted(c.intents_allowed)) for c in self.candidates if c.status == "available")
        blocked = sorted(
            (
                c.action_key,
                str((c.outcome or {}).get("code") or ""),
                str((c.outcome or {}).get("retry") or ""),
                tuple(sorted((c.outcome or {}).get("clears_on") or [])),
            )
            for c in self.candidates
            if c.status == "blocked"
        )
        payload = {
            "available": available,
            "blocked": blocked,
            "pinned": self.pinned,
            "questions": sorted(self.question_states),
            "facts": sorted(self.fact_states),
            "observations": sorted(self.observation_states),
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def action_key(
    action_type: str,
    live_product_id: str | None = None,
    attributes: list[str] | None = None,
    ref: str | None = None,
) -> str:
    attrs_part = "+".join(sorted(a for a in (attributes or []) if a))
    tail = attrs_part or ref or "-"
    return f"{action_type}:{live_product_id or '-'}:{tail}"


def _parse_eval(raw: Evaluation | dict[str, Any]) -> Evaluation:
    return raw if isinstance(raw, Evaluation) else Evaluation.model_validate(raw)


def _parse_offer(raw: Offer | dict[str, Any]) -> Offer:
    return raw if isinstance(raw, Offer) else Offer.model_validate(raw)


def _q_attrs(q: Question) -> set[str]:
    return set(q.attributes) if q.attributes else {q.attribute}


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _cooldown_remaining_s(task: ShoppingTask, questions: list[Question], now: datetime) -> float:
    if not questions:
        return 0.0
    last_q = max(questions, key=lambda q: q.asked_at)
    cooldown = (
        task.limits.question_cooldown_after_answer_s
        if last_q.status == "answered"
        else task.limits.question_cooldown_s
    )
    elapsed = (_ensure_utc(now) - _ensure_utc(last_q.asked_at)).total_seconds()
    return max(0.0, cooldown - elapsed)


def _space_structural_sig(state: dict[str, Any]) -> str:
    """Lightweight signature of space-affecting state, independent of blocked_actions (avoids recursion)."""
    task: ShoppingTask | None = state.get("task")
    world: WorldModel = state.get("world") or WorldModel()
    questions: list[Question] = list(state.get("questions") or [])
    facts: list[Fact] = list(state.get("facts") or [])
    evals: dict[str, Any] = state.get("evaluations") or {}

    allowed_ids = {
        lp
        for lp in (
            [task.product.target_live_product_id] if task and task.product.target_live_product_id else []
        )
        + ([world.pinned] if world.pinned else [])
        + list(state.get("allowed_unpinned_ids") or [])
        if lp in world.cart
    }
    item_markers = sorted(
        (
            lp,
            bool(world.cart[lp].stock > 0),
            tuple(sorted((evals.get(lp) or {}).get("missing") or [])),
        )
        for lp in allowed_ids
    )
    q_markers = sorted((q.question_id, q.status) for q in questions)
    f_markers = sorted(
        (f.live_product_id, f.attribute, f.status)
        for f in facts
        if f.live_product_id in allowed_ids
    )
    obs_markers = sorted(
        (
            str(o.get("observation_id") or o.get("observationId") or ""),
            str(o.get("live_product_id") or o.get("liveProductId") or ""),
            str(o.get("confirm_quote") or ""),
        )
        for o in (state.get("pending_approx") or [])
    )
    payload = {
        "pinned": world.pinned,
        "perm_ask": bool(task.permissions.ask_seller) if task else False,
        "items": item_markers,
        "questions": q_markers,
        "facts": f_markers,
        "observations": obs_markers,
        "notified": bool(state.get("notified_out_of_questions")),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _read_clears_component(key: str, state: dict[str, Any]) -> Any:
    task: ShoppingTask | None = state.get("task")
    world: WorldModel = state.get("world") or WorldModel()
    if key == "pinned":
        return world.pinned
    if key.startswith("permission:"):
        perm_name = key.split(":", 1)[1]
        return bool(getattr(task.permissions, perm_name, False)) if task is not None else False
    if key.startswith("question:"):
        qid = key.split(":", 1)[1]
        for q in state.get("questions") or []:
            if q.question_id == qid:
                return q.status
        return "missing"
    if key.startswith("fact:"):
        parts = key.split(":", 2)
        if len(parts) == 3:
            _, lp_id, attr = parts
            matches = [
                (f.status, str(f.value))
                for f in (state.get("facts") or [])
                if f.live_product_id == lp_id and f.attribute == attr
            ]
            return sorted(matches)
        return []
    if key == "space":
        return _space_structural_sig(state)
    return None


def _clears_snapshot(clears_on: list[str], state: dict[str, Any]) -> dict[str, Any]:
    return {k: _read_clears_component(k, state) for k in clears_on}


def _classify_outcome_code(code: str) -> tuple[Literal["transient", "on_change", "permanent"], list[str]]:
    if code in OUTCOME_RULES:
        retry, clears = OUTCOME_RULES[code]
        return retry, list(clears)
    if code.startswith("GRANT_"):
        return "permanent", []
    if code.startswith("HTTP_5") or code in ("SERVER_ERROR", "INTERNAL_ERROR", "BAD_GATEWAY", "SERVICE_UNAVAILABLE", "GATEWAY_TIMEOUT"):
        return "transient", []
    return "on_change", ["space"]


def make_outcome(
    ak: str,
    source: Literal["guard", "validator", "gateway", "platform"],
    code: str,
    *,
    state: dict[str, Any],
    now: datetime | None = None,
    retry_after_s: int | None = None,
    status: Literal["accepted", "rejected", "failed"] | None = None,
    attempts: int | None = None,
) -> dict[str, Any]:
    """Builds a unified ActionOutcome dict (spec 4.8) used across guard, validator, gateway, and platform."""
    ts = _ensure_utc(now or datetime.now(UTC))
    task: ShoppingTask | None = state.get("task")
    world: WorldModel = state.get("world") or WorldModel()
    questions: list[Question] = list(state.get("questions") or [])

    retry, clears_on = _classify_outcome_code(code)
    if task and task.limits.max_mission_questions is not None and code in ("NO_QUESTIONS_LEFT", "MAX_QUESTIONS_REACHED"):
        retry, clears_on = "on_change", ["space"]

    # Platform transient errors (RATE_LIMITED, NETWORK_ERROR, 5xx): 3rd consecutive failure for same key -> on_change space
    eff_attempts = attempts
    if source == "platform" and retry == "transient":
        if eff_attempts is None:
            prior = 0
            existing_block = (state.get("blocked_actions") or {}).get(ak)
            if isinstance(existing_block, dict) and existing_block.get("source") == "platform":
                prior = int(existing_block.get("attempts") or 0)
            else:
                for prev in reversed(state.get("last_outcomes") or []):
                    if prev.get("action_key") != ak:
                        continue
                    if prev.get("status") == "accepted":
                        break
                    if prev.get("source") == "platform":
                        prior = int(prev.get("attempts") or 1)
                        break
            eff_attempts = prior + 1
        if eff_attempts >= 3:
            retry = "on_change"
            clears_on = ["space"]

    retry_at: str | None = None
    if retry == "transient":
        delay = retry_after_s if (retry_after_s is not None and retry_after_s > 0) else 5
        retry_at = (ts + timedelta(seconds=delay)).isoformat()

    if status is None:
        if source == "platform" and (code in ("RATE_LIMITED", "NETWORK_ERROR") or code.startswith("HTTP_5")):
            eff_status: Literal["accepted", "rejected", "failed"] = "failed"
        else:
            eff_status = "rejected"
    else:
        eff_status = status

    q_left = questions_remaining(state) if task is not None else 0
    cd_left = _cooldown_remaining_s(task, questions, ts) if task is not None else 0.0

    outcome: dict[str, Any] = {
        "action_key": ak,
        "source": source,
        "status": eff_status,
        "code": code,
        "retry": retry,
        "retry_at": retry_at,
        "clears_on": clears_on,
        "clears_snapshot": _clears_snapshot(clears_on, state) if retry == "on_change" else {},
        "state": {
            "pinned": world.pinned,
            "questions_left": q_left,
            "cooldown_left_s": round(cd_left, 2),
        },
        "at": ts.isoformat(),
    }
    if eff_attempts is not None:
        outcome["attempts"] = eff_attempts
    return outcome


def refresh_blocked(
    blocked: dict[str, dict[str, Any]],
    state: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Drops expired transient blocks and invalidated on_change blocks; retains permanent blocks."""
    if not blocked:
        return {}
    ts = _ensure_utc(now or datetime.now(UTC))
    kept: dict[str, dict[str, Any]] = {}
    for ak, outcome in blocked.items():
        if not isinstance(outcome, dict):
            continue
        retry = outcome.get("retry")
        # Earlier checkpoints counted a busy transcript as three failed platform requests.
        if retry == "on_change" and outcome.get("code") == "CONTEXT_CHANGED" and outcome.get("source") == "platform":
            continue
        if retry == "permanent":
            kept[ak] = outcome
        elif retry == "transient":
            raw_at = outcome.get("retry_at")
            if isinstance(raw_at, str):
                try:
                    due = _ensure_utc(datetime.fromisoformat(raw_at))
                    if ts >= due:
                        continue
                except ValueError:
                    continue
            else:
                continue
            kept[ak] = outcome
        elif retry == "on_change":
            clears_on = outcome.get("clears_on") or []
            snap = outcome.get("clears_snapshot") or {}
            changed = any(_read_clears_component(k, state) != snap.get(k) for k in clears_on)
            if not changed:
                kept[ak] = outcome
        else:
            kept[ak] = outcome
    return kept


def sole_cart_inquiry(state: dict[str, Any]) -> str | None:
    """An interactive mission may ask about an unambiguous match even before it is pinned."""
    if not state["task"].interactive_mode:
        return None
    cart = state["world"].cart
    matches = [
        lp for lp, ev in (state.get("evaluations") or {}).items()
        if lp in cart and ev["category"] == "PASS" and ev["stock"] == "PASS"
        and "FAIL" not in ev["specs"].values() and ev["missing"]
    ]
    return matches[0] if len(matches) == 1 else None


def guard(state: dict[str, Any], *, now: datetime | None = None) -> Decision | ActionSpace:
    ts = _ensure_utc(now or datetime.now(UTC))
    result = _shopping_guard(state, now=ts)
    if isinstance(result, Decision) and result.reason_code not in ("WATCHING", "OVER_BUDGET_WAITING"):
        return result
    task = state["task"]
    if task.deadline_at is not None and task.deadline_at <= ts:
        return Decision(action="STOP", reason_code="TASK_DEADLINE")
    if (state.get("adaptive_mission") and task.deadline_at is not None
            and (task.deadline_at - ts).total_seconds() < min(task.limits.reply_timeout_s, max(1, task.limits.reply_cooldown_s))):
        return Decision(action="WAIT", reason_code="MONITOR_UNTIL_DEADLINE")
    world = state.get("world")
    if not world or world.live_status != "live":
        return result
    rows = pending_requests(state, ts)
    candidates = []
    for row in rows:
        if (permitted_clauses(state, row) or (not row["fact_ids"] and public_facts(state))) and task.permissions.ask_seller:
            candidates.append(("answer_seller", row["product"], row["id"]))
        known = permitted_clauses(state, row)
        essential = (not state.get("adaptive_mission") or bool(task.unresolved_requirements))
        if essential and not state.get("user_question") and (not known or set(row["fact_ids"]) - known.keys() or row.get("uncertain_fact_ids")) and task.interactive_mode and not row.get("asked_buyer"):
            candidates.append(("ask_buyer", row["product"], row["id"]))

    target = task.product.target_live_product_id or world.pinned
    target_eval = (state.get("evaluations") or {}).get(target) or {}
    unsuitable = target not in world.cart or target_eval.get("category") == "FAIL" or target_eval.get("stock") == "FAIL" or "FAIL" in target_eval.get("specs", {}).values()
    known_alternative = any(ev.get("category") == "PASS" and ev.get("stock") == "PASS" and "FAIL" not in ev.get("specs", {}).values()
                            for lp, ev in (state.get("evaluations") or {}).items() if lp in world.cart)
    if (state.get("adaptive_mission") and unsuitable and not known_alternative and task.permissions.ask_seller
            and not task.product.target_live_product_id):
        candidates.append(("request_recommendation", None, f"discovery:{task.live_id}"))
    history = state.get("agent_comments", [])
    last_speech = (state.get("speech_log") or [{}])[-1]
    if not unsuitable and task.permissions.ask_seller:
        if (task.buyer_facts or task.unresolved_requirements or rows):
            candidates.append(("request_recommendation", target, f"recommend:{target}"))
        for objective in inquiry_objectives(state, target, ts):
            if not objective.startswith("spec:"):
                candidates.append(("ask_product", target, objective))
        if last_speech.get("turn_state") == "ambiguous" and last_speech.get("pinned_live_product_id") == target:
            candidates.append(("clarify_reference", target, last_speech["speech_id"]))
        for commitment in state.get("seller_commitments", [])[-1:]:
            if commitment["product"] == target and (ts - datetime.fromisoformat(commitment["at"])).total_seconds() <= task.limits.reply_timeout_s:
                candidates.append(("acknowledge", target, commitment["speech_ids"][-1]))

    if not candidates:
        return result
    space = result if isinstance(result, ActionSpace) else ActionSpace(candidates=[
        CandidateAction(type="wait", action_key=action_key("wait")),
        CandidateAction(type="ignore", action_key=action_key("ignore")),
    ])
    blocked_map = refresh_blocked(state.get("blocked_actions") or {}, state, now=ts)
    for kind, lp, ref in candidates:
        attempts = [c for c in history if c["kind"] == kind and c["product"] == lp and c["reference"] == ref]
        if attempts and (kind != "ask_product" or len(attempts) >= task.limits.max_objective_attempts
                         or attempts[-1].get("progress") != "partial"):
            continue
        if kind in ("ask_product", "request_recommendation", "clarify_reference") and (
                questions_remaining(state) <= 0):
            continue
        if state.get("adaptive_mission") and kind in ("ask_product", "request_recommendation", "clarify_reference"):
            if any(q.live_product_id == lp and q.status == "waiting" and ts < q.deadline(task.limits.reply_timeout_s)
                   for q in state.get("questions", [])):
                continue
            if any(c.get("product") == lp and c.get("awaiting_until") and datetime.fromisoformat(c["awaiting_until"]) > ts
                   for c in history):
                continue
        key = action_key(kind, lp, ref=ref)
        if attempts:
            key += f":{len(attempts) + 1}"
        blocked = blocked_map.get(key)
        cooldown = reply_cooldown_remaining(state, ts)
        if kind in ("ask_product", "request_recommendation", "clarify_reference"):
            cooldown = max(cooldown, _cooldown_remaining_s(task, state.get("questions", []), ts))
            if history:
                cooldown = max(cooldown, task.limits.question_cooldown_s - (ts - datetime.fromisoformat(history[-1]["at"])).total_seconds())
        if not blocked and cooldown > 0 and kind != "ask_buyer":
            blocked = make_outcome(key, "guard", "COOLDOWN", state=state, now=ts, retry_after_s=math.ceil(cooldown))
        space.candidates.append(CandidateAction(action_key=key, type=kind, live_product_id=lp, question_id=ref,
                                               status="blocked" if blocked else "available", outcome=blocked))
    if state.get("adaptive_mission") and any(c.type == "answer_seller" and c.status == "available" for c in space.candidates):
        space.candidates = [c for c in space.candidates if c.type != "notify_buyer"]
    return space


def _shopping_guard(state: dict[str, Any], *, now: datetime | None = None) -> Decision | ActionSpace:
    """Enforces transactional and permission guardrails; returns a forced Decision or the valid dialogue ActionSpace."""
    ts = _ensure_utc(now or datetime.now(UTC))
    task: ShoppingTask = state["task"]
    world: WorldModel = state.get("world") or WorldModel()
    status = state.get("status", TaskState.WATCHING)

    # 0. Ordering in progress (must reconcile before stopping even if stopped=True)
    if status == TaskState.ORDERING or state.get("pending_order") is not None:
        return Decision(action="WAIT", reason_code="ORDERING_IN_PROGRESS")

    # 1. Stop / terminal / already ordered
    if state.get("order") is not None or status in (TaskState.ORDERED, TaskState.CANCELLED):
        return Decision(action="STOP", reason_code="ALREADY_ORDERED")
    if state.get("stopped") or world.live_status == "ended" or status == TaskState.ENDED:
        reason = "LIVE_ENDED" if world.live_status == "ended" else "STOPPED"
        return Decision(action="STOP", reason_code=reason)

    # 1b. Scheduled live not started yet -> wait cleanly for LIVE_STARTED
    if world.live_status == "scheduled" or status == TaskState.SCHEDULED:
        return Decision(action="WAIT", reason_code="WAITING_LIVE_START")

    # 2a. Explicit validated user confirmation ready to place order
    confirmed = state.get("confirmed_order")
    if confirmed:
        offer = _parse_offer(confirmed["offer"])
        return Decision(
            action="PLACE_ORDER",
            live_product_id=confirmed["live_product_id"],
            offer=offer,
            reason_code="USER_CONFIRMED",
            data={
                "card_id": confirmed.get("card_id"),
                "payment_method": confirmed.get("payment_method") or "COD",
            },
        )

    # 2b. Waiting for user answer on a permission/clarification prompt
    advisory = (state.get("user_question") or {}).get("reason_code") in (
        "SELLER_NEEDS_CONTEXT", "OUT_OF_QUESTIONS_OPTIONS", "OVER_BUDGET_OPTIONS", "PICK_TARGET_PRODUCT")
    if (state.get("user_question") is not None or status == TaskState.ASKING_USER) and not (state.get("adaptive_mission") and advisory):
        return Decision(action="WAIT", reason_code="ASKING_USER")

    # Gather evaluated items and offers
    raw_evals: dict[str, Any] = state.get("evaluations") or {}
    raw_offers: dict[str, Any] = state.get("offers") or {}
    eval_map: dict[str, Evaluation] = {
        lp_id: _parse_eval(ev) for lp_id, ev in raw_evals.items() if lp_id in world.cart
    }
    offer_map: dict[str, Offer] = {
        lp_id: _parse_offer(off) for lp_id, off in raw_offers.items() if lp_id in world.cart
    }

    dismissed: dict[str, int] = dict(state.get("dismissed_offers") or {})
    candidate_tuples = [
        (world.cart[lp_id], eval_map[lp_id], offer_map[lp_id])
        for lp_id in world.cart
        if lp_id in eval_map
        and lp_id in offer_map
        and dismissed.get(lp_id) != offer_map[lp_id].quote.total
    ]
    ranked = rank_candidates(candidate_tuples)

    # 2c. Active confirmation card: keep waiting if still valid & unchanged
    card: ConfirmCard | None = state.get("card")
    if card is not None:
        if ts < _ensure_utc(card.expires_at) and ranked:
            best_item, _, best_offer = ranked[0]
            if best_item.live_product_id == card.live_product_id and best_offer.quote.total == card.total:
                return Decision(
                    action="WAIT",
                    live_product_id=card.live_product_id,
                    offer=card.offer,
                    reason_code="AWAITING_CONFIRMATION",
                )
        elif ts < _ensure_utc(card.expires_at) and card.live_product_id in eval_map and card.live_product_id in offer_map:
            ev = eval_map[card.live_product_id]
            off = offer_map[card.live_product_id]
            if (
                ev.category == "PASS"
                and ev.stock == "PASS"
                and ev.budget == "PASS"
                and not ev.missing
                and all(v == "PASS" for v in ev.specs.values())
                and off.quote.total == card.total
            ):
                return Decision(
                    action="WAIT",
                    live_product_id=card.live_product_id,
                    offer=card.offer,
                    reason_code="AWAITING_CONFIRMATION",
                )

    # 4. Passing candidate exists -> close BEFORE asking about any other item
    if ranked:
        best_item, _, best_offer = ranked[0]
        # A requirement code cannot verify is never waived: the buyer checks it on the card instead.
        if task.close_mode == "auto_order" and not task.unresolved_requirements:
            if task.permissions.place_order:
                return Decision(
                    action="PLACE_ORDER",
                    live_product_id=best_item.live_product_id,
                    offer=best_offer,
                    reason_code="AUTO_ORDER_MATCH",
                    data={"payment_method": task.payment_delegation.method if task.payment_delegation else "COD"},
                )
            if "place_order" in (state.get("declined_permissions") or []):
                return Decision(action="WAIT", live_product_id=best_item.live_product_id, reason_code="DECLINED_PLACE_ORDER")
            return Decision(
                action="ASK_USER",
                live_product_id=best_item.live_product_id,
                reason_code="NEED_PERMISSION_PLACE_ORDER",
                data={"permission": "place_order"},
            )
        return Decision(
            action="PROPOSE",
            live_product_id=best_item.live_product_id,
            offer=best_offer,
            reason_code="CONFIRM_FIRST_MATCH",
        )

    # Helper matching legacy _eligible_for_ask
    def _eligible_for_ask(lp_id: str) -> bool:
        if lp_id not in world.cart or lp_id not in eval_map:
            return False
        ev = eval_map[lp_id]
        return (
            ev.category != "FAIL"
            and ev.stock != "FAIL"
            and not any(v == "FAIL" for v in ev.specs.values())
            and bool(ev.missing)
        )

    # Valid pending observations (step 4b in interactive mode)
    valid_obs: list[dict[str, Any]] = []
    for obs in list(state.get("pending_approx") or []):
        obs_lp = obs.get("live_product_id") or obs.get("liveProductId")
        obs_attr = obs.get("attribute")
        if obs_lp in world.cart and obs_lp in eval_map:
            ev = eval_map[obs_lp]
            has_fail = ev.category == "FAIL" or ev.stock == "FAIL" or any(v == "FAIL" for v in ev.specs.values())
            if not has_fail and obs_attr in ev.missing:
                valid_obs.append(obs)

    questions: list[Question] = list(state.get("questions") or [])
    waiting_questions = [q for q in questions if q.status == "waiting"]

    # Collect eligible products in the permitted set: {target, pinned, allowed_unpinned}
    target_lp = task.product.target_live_product_id
    pinned_id = world.pinned
    allowed_unpinned = list(state.get("allowed_unpinned_ids") or [])
    if not allowed_unpinned:
        inferred = sole_cart_inquiry(state)
        if inferred:
            allowed_unpinned.append(inferred)

    eligible_entries: list[tuple[str, Literal["target", "pinned", "allowed_unpinned"]]] = []
    seen_lps: set[str] = set()
    if target_lp and _eligible_for_ask(target_lp):
        eligible_entries.append((target_lp, "target"))
        seen_lps.add(target_lp)
    if pinned_id and pinned_id not in seen_lps and _eligible_for_ask(pinned_id):
        eligible_entries.append((pinned_id, "pinned"))
        seen_lps.add(pinned_id)
    for lp_id in sorted(
        [lp for lp in allowed_unpinned if lp not in seen_lps and _eligible_for_ask(lp)],
        key=lambda lid: world.cart[lid].price,
    ):
        eligible_entries.append((lp_id, "allowed_unpinned"))
        seen_lps.add(lp_id)

    # If no eligible products and no interactive observations:
    if not eligible_entries and not (task.interactive_mode and valid_obs):
        # Interactive mode: ask buyer to pick target among matching unpinned items
        if task.interactive_mode:
            matching_unpinned = sorted(
                [lp_id for lp_id in world.cart if _eligible_for_ask(lp_id)],
                key=lambda lid: world.cart[lid].price,
            )
            if not matching_unpinned and task.unresolved_requirements and not target_lp:
                open_matches = [
                    lp for lp, ev in eval_map.items() if lp in world.cart and ev.category == "PASS"
                    and ev.stock == "PASS" and "FAIL" not in ev.specs.values()
                ]
                if pinned_id not in open_matches:
                    matching_unpinned = sorted(open_matches, key=lambda lp: world.cart[lp].price)
            if not matching_unpinned and not (target_lp or task.product.target_product_id) and not any(
                ev.category == "PASS" for ev in eval_map.values()
            ):
                # An exact product-name prefix can suggest a choice, never authorize an order.
                query = _words(task.product.query)
                if len(query) >= 2:
                    matching_unpinned = sorted(
                        (lp for lp, ci in world.cart.items() if lp in eval_map and ci.stock >= task.quantity
                         and _words(ci.name)[:len(query)] == query and "FAIL" not in eval_map[lp].specs.values()),
                        key=lambda lp: world.cart[lp].price,
                    )
            if matching_unpinned:
                sig = ",".join(matching_unpinned)
                if state.get("asked_pick_signature") != sig:
                    return Decision(
                        action="ASK_USER",
                        live_product_id=matching_unpinned[0],
                        reason_code="PICK_TARGET_PRODUCT",
                        data={
                            "signature": sig,
                            "candidates": [
                                {
                                    "liveProductId": lid,
                                    "name": world.cart[lid].name,
                                    "price": world.cart[lid].price,
                                    "stock": world.cart[lid].stock,
                                    "isPinned": world.cart[lid].is_pinned,
                                    "missing": list(eval_map[lid].missing),
                                }
                                for lid in matching_unpinned[:5]
                            ],
                        },
                    )

        # Over-budget items (step 7)
        over_budget_items = [
            (lp_id, offer_map[lp_id])
            for lp_id, ev in eval_map.items()
            if lp_id in offer_map
            and ev.category == "PASS"
            and ev.stock == "PASS"
            and not ev.missing
            and all(v == "PASS" for v in ev.specs.values())
            and ev.budget == "FAIL"
            and not {"OVER_UNIT_PRICE", "UNIT_PRICE_UNVERIFIED"}.intersection(ev.reasons)
        ]
        if over_budget_items:
            if task.interactive_mode and not (task.close_mode == "auto_order" and task.payment_delegation):
                best_lp, best_off = min(over_budget_items, key=lambda pair: pair[1].quote.total)
                asked_ob: dict[str, int] = dict(state.get("asked_over_budget") or {})
                if asked_ob.get(best_lp) != best_off.quote.total:
                    return Decision(
                        action="ASK_USER",
                        live_product_id=best_lp,
                        offer=best_off,
                        reason_code="OVER_BUDGET_OPTIONS",
                        data={
                            "live_product_id": best_lp,
                            "name": world.cart[best_lp].name,
                            "total": best_off.quote.total,
                            "max_total_vnd": task.hard.max_total_vnd,
                            "delta": best_off.quote.total - task.hard.max_total_vnd,
                            "voucher_code": best_off.voucher_code,
                        },
                    )
            return Decision(action="WAIT", reason_code="OVER_BUDGET_WAITING")

        # If there are no open waiting questions either, nothing for dialogue planner to do
        if not waiting_questions:
            return Decision(action="WAIT", reason_code="WATCHING")

    # Permission guardrail for ask_seller: if we have eligible products, no interactive observation takes precedence,
    # and no waiting question on the primary product, enforce ask_seller permission right in guard().
    if eligible_entries and not task.permissions.ask_seller and not (task.interactive_mode and valid_obs):
        primary_lp = eligible_entries[0][0]
        primary_eval = eval_map[primary_lp]
        waiting_on_primary = [
            q for q in waiting_questions
            if q.live_product_id == primary_lp and (_q_attrs(q) & set(primary_eval.missing))
        ]
        if not waiting_on_primary:
            if "ask_seller" in (state.get("declined_permissions") or []):
                return Decision(action="WAIT", live_product_id=primary_lp, reason_code="DECLINED_ASK_SELLER")
            askable_first = next(
                (
                    attr for attr in primary_eval.missing
                    if sum(1 for q in questions if q.live_product_id == primary_lp and attr in _q_attrs(q)) < task.limits.max_objective_attempts
                ),
                primary_eval.missing[0],
            )
            return Decision(
                action="ASK_USER",
                live_product_id=primary_lp,
                attribute=askable_first,
                reason_code="NEED_PERMISSION_ASK_SELLER",
                data={"permission": "ask_seller"},
            )

    # Build ActionSpace
    questions_left = questions_remaining(state)
    cooldown_left_s = _cooldown_remaining_s(task, questions, ts)
    blocked_map: dict[str, dict[str, Any]] = refresh_blocked(dict(state.get("blocked_actions") or {}), state, now=ts)

    products: list[EligibleProduct] = []
    candidates: list[CandidateAction] = []
    legacy_order: list[str] = []

    # Interactive buyer observation candidates come first in legacy order (step 4b)
    if task.interactive_mode:
        for obs in valid_obs:
            obs_id = str(obs.get("observation_id") or obs.get("observationId") or "")
            obs_lp = str(obs.get("live_product_id") or obs.get("liveProductId") or "")
            if not obs_id or not obs_lp:
                continue
            ak = action_key("ask_buyer_observation", obs_lp, ref=obs_id)
            if ak in blocked_map:
                candidates.append(
                    CandidateAction(
                        action_key=ak,
                        type="ask_buyer_observation",
                        live_product_id=obs_lp,
                        observation_id=obs_id,
                        status="blocked",
                        outcome=blocked_map[ak],
                    )
                )
            else:
                candidates.append(
                    CandidateAction(
                        action_key=ak,
                        type="ask_buyer_observation",
                        live_product_id=obs_lp,
                        observation_id=obs_id,
                        status="available",
                    )
                )
            legacy_order.append(ak)

    any_exhausted_product = False
    for lp_id, why in eligible_entries:
        ci = world.cart[lp_id]
        ev = eval_map[lp_id]
        missing = list(ev.missing)
        attr_counts = {
            attr: sum(1 for q in questions if q.live_product_id == lp_id and attr in _q_attrs(q))
            for attr in missing
        }
        askable = {attr: cnt for attr, cnt in attr_counts.items() if cnt < task.limits.max_objective_attempts}
        if not askable:
            any_exhausted_product = True
        open_q_ids = [q.question_id for q in waiting_questions if q.live_product_id == lp_id]
        obs_ids = [
            str(o.get("observation_id") or o.get("observationId"))
            for o in valid_obs
            if (o.get("live_product_id") or o.get("liveProductId")) == lp_id
            and (o.get("observation_id") or o.get("observationId"))
        ]
        products.append(
            EligibleProduct(
                live_product_id=lp_id,
                name=ci.name,
                why=why,
                missing=missing,
                askable=askable,
                open_questions=open_q_ids,
                observations=obs_ids,
            )
        )

        intents = [intent for intent in VALID_INTENTS if intent != "answer_seller"]
        for attr in missing:
            ak = action_key("ask_seller", lp_id, [attr])
            cnt = attr_counts[attr]
            c_status: Literal["available", "blocked"] = "available"
            c_outcome: dict[str, Any] | None = None

            if not task.permissions.ask_seller:
                c_status = "blocked"
                c_outcome = make_outcome(ak, "guard", "NO_PERMISSION", state=state, now=ts)
            elif cnt >= task.limits.max_objective_attempts:
                c_status = "blocked"
                c_outcome = make_outcome(ak, "guard", "ATTRIBUTE_ASKED_TWICE", state=state, now=ts)
            elif questions_left <= 0:
                c_status = "blocked"
                c_outcome = make_outcome(ak, "guard", "NO_QUESTIONS_LEFT", state=state, now=ts)
            elif state.get("adaptive_mission") and any(q.live_product_id == lp_id and q.status == "waiting"
                    and attr in _q_attrs(q) and ts < q.deadline(task.limits.reply_timeout_s) for q in questions):
                q_due = max(q.deadline(task.limits.reply_timeout_s) for q in waiting_questions
                            if q.live_product_id == lp_id and attr in _q_attrs(q))
                c_status = "blocked"
                c_outcome = make_outcome(ak, "guard", "COOLDOWN", state=state, now=ts,
                                         retry_after_s=max(1, math.ceil((q_due - ts).total_seconds())))
            elif cooldown_left_s > 0:
                c_status = "blocked"
                c_outcome = make_outcome(
                    ak,
                    "guard",
                    "COOLDOWN",
                    state=state,
                    now=ts,
                    retry_after_s=max(1, math.ceil(cooldown_left_s)),
                )
            elif ak in blocked_map:
                c_status = "blocked"
                c_outcome = blocked_map[ak]

            candidates.append(
                CandidateAction(
                    action_key=ak,
                    type="ask_seller",
                    live_product_id=lp_id,
                    attributes_allowed=list(askable.keys()),
                    intents_allowed=intents,
                    status=c_status,
                    outcome=c_outcome,
                )
            )
            legacy_order.append(ak)

    # Also surface any explicit blocked bundled ask_seller keys for products in space
    existing_keys = {c.action_key for c in candidates}
    product_ids = {p.live_product_id for p in products}
    for ak, out in blocked_map.items():
        if ak in existing_keys:
            continue
        if ak.startswith("ask_seller:"):
            parts = ak.split(":", 2)
            if len(parts) == 3 and parts[1] in product_ids:
                candidates.append(
                    CandidateAction(
                        action_key=ak,
                        type="ask_seller",
                        live_product_id=parts[1],
                        attributes_allowed=parts[2].split("+") if parts[2] != "-" else [],
                        intents_allowed=list(VALID_INTENTS),
                        status="blocked",
                        outcome=out,
                    )
                )

    # drop_question candidates for every waiting question
    for q in waiting_questions:
        ak = action_key("drop_question", q.live_product_id, ref=q.question_id)
        if ak in blocked_map:
            candidates.append(
                CandidateAction(
                    action_key=ak,
                    type="drop_question",
                    live_product_id=q.live_product_id,
                    question_id=q.question_id,
                    status="blocked",
                    outcome=blocked_map[ak],
                )
            )
        else:
            candidates.append(
                CandidateAction(
                    action_key=ak,
                    type="drop_question",
                    live_product_id=q.live_product_id,
                    question_id=q.question_id,
                    status="available",
                )
            )

    # notify_buyer candidate when out of questions and not yet notified
    if products and (questions_left <= 0 or any_exhausted_product) and not state.get("notified_out_of_questions"):
        ak = action_key("notify_buyer", None, ref="OUT_OF_QUESTIONS")
        if ak in blocked_map:
            candidates.append(
                CandidateAction(
                    action_key=ak,
                    type="notify_buyer",
                    live_product_id=products[0].live_product_id,
                    status="blocked",
                    outcome=blocked_map[ak],
                )
            )
        else:
            candidates.append(
                CandidateAction(
                    action_key=ak,
                    type="notify_buyer",
                    live_product_id=products[0].live_product_id,
                    status="available",
                )
            )
        legacy_order.append(ak)

    # wait is always available
    candidates.append(CandidateAction(action_key=action_key("ignore"), type="ignore", status="available"))
    wait_ak = action_key("wait")
    candidates.append(CandidateAction(action_key=wait_ak, type="wait", status="available"))
    legacy_order.append(wait_ak)

    # Compute signature markers strictly scoped to items in space (plus open questions / observations)
    space_lps = product_ids | {q.live_product_id for q in waiting_questions} | {
        str(o.get("live_product_id") or o.get("liveProductId") or "") for o in valid_obs
    }
    facts: list[Fact] = list(state.get("facts") or [])
    fact_states = sorted(
        (f.live_product_id, f.attribute, f.status)
        for f in facts
        if f.live_product_id in space_lps
    )
    question_states = sorted((q.question_id, q.status) for q in questions)
    obs_states = sorted(
        (
            str(o.get("observation_id") or o.get("observationId") or ""),
            str(o.get("live_product_id") or o.get("liveProductId") or ""),
            str(o.get("confirm_quote") or ""),
        )
        for o in valid_obs
    )

    return ActionSpace(
        products=products,
        candidates=candidates,
        questions_left=questions_left,
        cooldown_left_s=cooldown_left_s,
        interactive=task.interactive_mode,
        legacy_order=legacy_order,
        pinned=world.pinned,
        question_states=question_states,
        fact_states=fact_states,
        observation_states=obs_states,
    )


def legacy_dialogue(space: ActionSpace, state: dict[str, Any], *, now: datetime | None = None) -> Decision:
    """Reproduces the exact original Spec 8.6 steps 4b–6 dialogue selection over an ActionSpace."""
    ts = _ensure_utc(now or datetime.now(UTC))
    task: ShoppingTask = state["task"]
    world: WorldModel = state.get("world") or WorldModel()
    raw_evals: dict[str, Any] = state.get("evaluations") or {}
    eval_map: dict[str, Evaluation] = {
        lp_id: _parse_eval(ev) for lp_id, ev in raw_evals.items() if lp_id in world.cart
    }

    # 4b. Interactive mode: surface first valid approximate observation immediately
    if space.interactive:
        for obs in list(state.get("pending_approx") or []):
            obs_lp = obs.get("live_product_id") or obs.get("liveProductId")
            obs_attr = obs.get("attribute")
            if obs_lp in world.cart and obs_lp in eval_map:
                ev = eval_map[obs_lp]
                has_fail = ev.category == "FAIL" or ev.stock == "FAIL" or any(v == "FAIL" for v in ev.specs.values())
                if not has_fail and obs_attr in ev.missing:
                    obs_data: dict[str, Any] = {"observation": obs, "item_name": world.cart[obs_lp].name}
                    if obs.get("confirm_quote"):
                        obs_data["confirm_quote"] = obs["confirm_quote"]
                    return Decision(
                        action="ASK_USER",
                        live_product_id=obs_lp,
                        attribute=obs_attr,
                        reason_code="CONFIRM_APPROX_FACT",
                        data=obs_data,
                    )

    # 5. Select single legacy ask target: target -> pinned -> cheapest allowed_unpinned (interactive only)
    ask_target: EligibleProduct | None = None
    for why in ("target", "pinned"):
        match = next((p for p in space.products if p.why == why), None)
        if match is not None:
            ask_target = match
            break
    if ask_target is None and space.interactive:
        unpinned = [p for p in space.products if p.why == "allowed_unpinned"]
        if unpinned:
            ask_target = min(unpinned, key=lambda p: world.cart[p.live_product_id].price)

    if ask_target is not None:
        ask_target_id = ask_target.live_product_id
        target_eval = eval_map[ask_target_id]
        questions: list[Question] = list(state.get("questions") or [])

        waiting_for_target = [
            q for q in questions
            if q.status == "waiting"
            and q.live_product_id == ask_target_id
            and (_q_attrs(q) & set(target_eval.missing))
        ]
        if waiting_for_target:
            return Decision(
                action="WAIT",
                live_product_id=ask_target_id,
                attribute=waiting_for_target[-1].attribute,
                reason_code="WAITING_REPLY",
            )

        askable_attrs = [
            attr for attr in target_eval.missing
            if sum(1 for q in questions if q.live_product_id == ask_target_id and attr in _q_attrs(q)) < task.limits.max_objective_attempts
        ]
        askable_attr = askable_attrs[0] if askable_attrs else None

        if not task.permissions.ask_seller:
            if "ask_seller" in (state.get("declined_permissions") or []):
                return Decision(action="WAIT", live_product_id=ask_target_id, reason_code="DECLINED_ASK_SELLER")
            return Decision(
                action="ASK_USER",
                live_product_id=ask_target_id,
                attribute=askable_attr or target_eval.missing[0],
                reason_code="NEED_PERMISSION_ASK_SELLER",
                data={"permission": "ask_seller"},
            )

        if questions_remaining(state) <= 0 or askable_attr is None:
            if not state.get("notified_out_of_questions"):
                if task.interactive_mode and not state.get("adaptive_mission"):
                    return Decision(
                        action="ASK_USER",
                        live_product_id=ask_target_id,
                        reason_code="OUT_OF_QUESTIONS_OPTIONS",
                        data={
                            "live_product_id": ask_target_id,
                            "name": world.cart[ask_target_id].name,
                            "missing": list(target_eval.missing),
                        },
                    )
                return Decision(
                    action="NOTIFY",
                    live_product_id=ask_target_id,
                    reason_code="OUT_OF_QUESTIONS",
                )
            return Decision(action="WAIT", live_product_id=ask_target_id, reason_code="OUT_OF_QUESTIONS_WAITING")

        if _cooldown_remaining_s(task, questions, ts) > 0:
            return Decision(
                action="WAIT",
                live_product_id=ask_target_id,
                attribute=askable_attr,
                reason_code="QUESTION_COOLDOWN",
            )

        bundled = askable_attrs[:2] if task.interactive_mode else [askable_attr]
        return Decision(
            action="ASK_SELLER",
            live_product_id=ask_target_id,
            attribute=bundled[0],
            attributes=bundled,
            reason_code="MISSING_HARD_SPEC",
        )

    return Decision(action="WAIT", reason_code="WATCHING")


def decide(state: dict[str, Any], *, now: datetime | None = None) -> Decision:
    """Chooses exactly one next action per turn (Spec 8.6). Pure function — no I/O."""
    res = guard(state, now=now)
    if isinstance(res, Decision):
        return res
    return legacy_dialogue(res, state, now=now)


def reply_cooldown_remaining(state: dict[str, Any], now: datetime) -> float:
    last = state.get("last_seller_reply")
    if not last:
        return 0
    elapsed = (now - datetime.fromisoformat(last["sent_at"])).total_seconds()
    return max(0, state["task"].limits.reply_cooldown_s - elapsed)


def reply_request(state: dict, product_id: str, request_id: str, now: datetime) -> dict | None:
    world = state.get("world")
    if (state.get("stopped") or (state["task"].deadline_at and state["task"].deadline_at <= now)
            or not state["task"].permissions.ask_seller or not world
            or world.live_status != "live" or reply_cooldown_remaining(state, now) > 0):
        return None
    return next((row for row in pending_requests(state, now)
                 if row["product"] == product_id and row["id"] == request_id), None)


def validate_dialogue_action(
    space: ActionSpace,
    action: ProposedAction | None,
    state: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[Decision, dict[str, Any] | None]:
    """Validates an LLM-proposed dialogue action strictly against ActionSpace.

    Never returns PLACE_ORDER, PROPOSE, or permission ASK_USER decisions.
    Returns (Decision, None) when accepted, or (WAIT Decision, ActionOutcome) when rejected.
    """
    ts = _ensure_utc(now or datetime.now(UTC))
    world: WorldModel = state.get("world") or WorldModel()

    def _reject(ak: str, code: str, blocking_outcome: dict[str, Any] | None = None) -> tuple[Decision, dict[str, Any]]:
        if blocking_outcome is not None:
            return Decision(action="WAIT", reason_code="ACTION_BLOCKED", data={"action_key": ak}), dict(blocking_outcome)
        out = make_outcome(ak, "validator", code, state=state, now=ts)
        return Decision(action="WAIT", reason_code="VALIDATION_REJECTED", data={"action_key": ak, "code": code}), out

    if action is None:
        return _reject("none:-:-", "NOT_IN_SPACE")

    reason_text = (action.reason or "")[:120]
    cand_by_key = {c.action_key: c for c in space.candidates}
    products_by_id = {p.live_product_id: p for p in space.products}

    kind = "answer_seller" if action.type == "ask_seller" and action.intent == "answer_seller" else action.type
    if kind in ("answer_seller", "ask_buyer", "ask_product", "request_recommendation", "clarify_reference", "acknowledge"):
        question_binds_product = kind == "answer_seller" and action.live_product_id is None and action.question_id is not None
        matches = [c for c in space.candidates if c.type == kind and (question_binds_product or c.live_product_id == action.live_product_id)
                   and c.status == "available" and (action.question_id is None or c.question_id == action.question_id)]
        if len(matches) != 1:
            return _reject(kind, "NOT_IN_SPACE")
        c = matches[0]
        row = next((r for r in pending_requests(state, ts) if r["id"] == c.question_id), None)
        if kind == "answer_seller" and (not row or (not row["fact_ids"] and not action.fact_ids)):
            return _reject(c.action_key, "NOT_IN_SPACE")
        allowed = permitted_clauses(state, row) if row and row["fact_ids"] else public_facts(state)
        selected = [key for key in action.fact_ids if key in allowed and (not row or key not in row.get("uncertain_fact_ids", []))]
        if action.fact_ids and not selected:
            return _reject(c.action_key, "PARAM_OUT_OF_RANGE")
        data = {"inquiry": action.inquiry, "kind": kind, "action_key": c.action_key, "request_id": c.question_id,
                "fact_ids": selected, "message": action.message}
        if kind == "ask_buyer" and row:
            return Decision(action="ASK_USER", live_product_id=c.live_product_id, reason_code="SELLER_NEEDS_CONTEXT",
                            data={**data, "quote": row["quote"]}), None
        return Decision(action="ANSWER_SELLER" if kind == "answer_seller" else "DISCUSS_PRODUCT",
                        reason_code="PLANNED_DIALOGUE", live_product_id=c.live_product_id, data=data), None

    if action.type in ("wait", "ignore") and not any(c.type == action.type and c.status == "available" for c in space.candidates):
        return _reject(action_key(action.type), "NOT_IN_SPACE")
    if action.type == "ignore":
        return Decision(action="WAIT", reason_code="DIALOGUE_IGNORED"), None

    if action.type == "wait":
        w = 0 if action.wait_s is None else max(0, min(MAX_WAIT_S, int(action.wait_s)))
        return (
            Decision(action="WAIT", reason_code="PLANNED_WAIT", data={"wait_s": w, "reason": reason_text}),
            None,
        )

    if action.type == "ask_seller":
        lp_id = action.live_product_id
        attrs = [a for a in (action.attributes or []) if a]
        ak = action_key("ask_seller", lp_id, attrs)

        if not lp_id or not attrs or len(attrs) > 2 or len(set(attrs)) != len(attrs):
            return _reject(ak, "PARAM_OUT_OF_RANGE")

        # Check exact bundled/single action_key against blocked candidates first
        exact_cand = cand_by_key.get(ak)
        if exact_cand is not None and exact_cand.status == "blocked":
            return _reject(ak, "BLOCKED", exact_cand.outcome)

        prod = products_by_id.get(lp_id)
        if prod is None:
            return _reject(ak, "NOT_IN_SPACE")

        for attr in attrs:
            sub_ak = action_key("ask_seller", lp_id, [attr])
            sub_cand = cand_by_key.get(sub_ak)
            if sub_cand is None:
                return _reject(ak, "NOT_IN_SPACE")
            if sub_cand.status == "blocked":
                return _reject(ak, "BLOCKED", sub_cand.outcome)
            if attr not in prod.askable:
                return _reject(ak, "NOT_IN_SPACE")

        intent = action.intent or "ask"
        if intent not in VALID_INTENTS:
            return _reject(ak, "PARAM_OUT_OF_RANGE")
        if action.source_observation_id is not None and action.source_observation_id not in prod.observations:
            return _reject(ak, "PARAM_OUT_OF_RANGE")

        return (
            Decision(
                action="ASK_SELLER",
                live_product_id=lp_id,
                attribute=attrs[0],
                attributes=attrs,
                reason_code="PLANNED_ASK_SELLER",
                data={
                    "intent": intent,
                    "source_observation_id": action.source_observation_id,
                    "action_key": ak,
                    "reason": reason_text,
                },
            ),
            None,
        )

    if action.type == "ask_buyer_observation":
        obs_id = action.source_observation_id
        if not obs_id:
            return _reject(action_key("ask_buyer_observation", action.live_product_id), "PARAM_OUT_OF_RANGE")
        matched_cand = next(
            (
                c for c in space.candidates
                if c.type == "ask_buyer_observation"
                and c.observation_id == obs_id
                and (action.live_product_id is None or c.live_product_id == action.live_product_id)
            ),
            None,
        )
        if matched_cand is None:
            return _reject(action_key("ask_buyer_observation", action.live_product_id, ref=obs_id), "NOT_IN_SPACE")
        if matched_cand.status == "blocked":
            return _reject(matched_cand.action_key, "BLOCKED", matched_cand.outcome)

        obs = next(
            (
                o for o in (state.get("pending_approx") or [])
                if (o.get("observation_id") or o.get("observationId")) == obs_id
            ),
            None,
        )
        if obs is None:
            return _reject(matched_cand.action_key, "NOT_IN_SPACE")
        obs_lp = str(obs.get("live_product_id") or obs.get("liveProductId") or matched_cand.live_product_id or "")
        obs_attr = obs.get("attribute")
        item_name = world.cart[obs_lp].name if obs_lp in world.cart else obs_lp
        obs_data: dict[str, Any] = {
            "observation": obs,
            "item_name": item_name,
            "action_key": matched_cand.action_key,
            "reason": reason_text,
        }
        if obs.get("confirm_quote"):
            obs_data["confirm_quote"] = obs["confirm_quote"]
        return (
            Decision(
                action="ASK_USER",
                live_product_id=obs_lp,
                attribute=obs_attr,
                reason_code="CONFIRM_APPROX_FACT",
                data=obs_data,
            ),
            None,
        )

    if action.type == "drop_question":
        qid = action.question_id
        if not qid:
            return _reject(action_key("drop_question", action.live_product_id), "PARAM_OUT_OF_RANGE")
        matched_cand = next(
            (c for c in space.candidates if c.type == "drop_question" and c.question_id == qid),
            None,
        )
        if matched_cand is None:
            return _reject(action_key("drop_question", action.live_product_id, ref=qid), "NOT_IN_SPACE")
        if matched_cand.status == "blocked":
            return _reject(matched_cand.action_key, "BLOCKED", matched_cand.outcome)
        return (
            Decision(
                action="WAIT",
                live_product_id=matched_cand.live_product_id,
                reason_code="QUESTION_DROPPED",
                data={"question_id": qid, "action_key": matched_cand.action_key, "reason": reason_text},
            ),
            None,
        )

    if action.type == "notify_buyer":
        matched_cand = next((c for c in space.candidates if c.type == "notify_buyer"), None)
        if matched_cand is None:
            return _reject(action_key("notify_buyer", action.live_product_id, ref="OUT_OF_QUESTIONS"), "NOT_IN_SPACE")
        if matched_cand.status == "blocked":
            return _reject(matched_cand.action_key, "BLOCKED", matched_cand.outcome)
        lp_id = action.live_product_id or matched_cand.live_product_id
        return (
            Decision(
                action="NOTIFY",
                live_product_id=lp_id,
                reason_code="OUT_OF_QUESTIONS",
                data={"action_key": matched_cand.action_key, "reason": reason_text},
            ),
            None,
        )

    return _reject(action_key(str(action.type), action.live_product_id), "NOT_IN_SPACE")
