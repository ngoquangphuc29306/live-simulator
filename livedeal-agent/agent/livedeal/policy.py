"""Pure deterministic decision policy following Spec 8.6 priority order."""
from datetime import UTC, datetime
from typing import Any

from livedeal.constraints import Evaluation
from livedeal.models import ConfirmCard, Decision, Offer, Question, ShoppingTask, TaskState, WorldModel
from livedeal.pricing import rank_candidates


def _parse_eval(raw: Evaluation | dict[str, Any]) -> Evaluation:
    return raw if isinstance(raw, Evaluation) else Evaluation.model_validate(raw)


def _parse_offer(raw: Offer | dict[str, Any]) -> Offer:
    return raw if isinstance(raw, Offer) else Offer.model_validate(raw)


def decide(state: dict[str, Any], *, now: datetime | None = None) -> Decision:
    """Chooses exactly one next action per turn (Spec 8.6). Pure function — no I/O."""
    ts = now or datetime.now(UTC)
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

    # 2a. Explicit validated user confirmation ready to place order
    confirmed = state.get("confirmed_order")
    if confirmed:
        offer = _parse_offer(confirmed["offer"])
        return Decision(
            action="PLACE_ORDER",
            live_product_id=confirmed["live_product_id"],
            offer=offer,
            reason_code="USER_CONFIRMED",
        )

    # 2b. Waiting for user answer on a permission/clarification prompt
    if state.get("user_question") is not None or status == TaskState.ASKING_USER:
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

    # Build ranked passing candidates (all hard specs, category, stock, budget PASS),
    # excluding offers already dismissed (rejected or timed out) at the exact same total.
    dismissed: dict[str, int] = dict(state.get("dismissed_offers") or {})
    candidate_tuples = [
        (world.cart[lp_id], eval_map[lp_id], offer_map[lp_id])
        for lp_id in world.cart
        if lp_id in eval_map
        and lp_id in offer_map
        and dismissed.get(lp_id) != offer_map[lp_id].quote.total
    ]
    ranked = rank_candidates(candidate_tuples)

    # 2c. Active confirmation card: keep waiting if still valid & unchanged; only replace if offer changed
    card: ConfirmCard | None = state.get("card")
    if card is not None:
        if ts < card.expires_at and ranked:
            best_item, _, best_offer = ranked[0]
            if best_item.live_product_id == card.live_product_id and best_offer.quote.total == card.total:
                return Decision(
                    action="WAIT",
                    live_product_id=card.live_product_id,
                    offer=card.offer,
                    reason_code="AWAITING_CONFIRMATION",
                )
        elif ts < card.expires_at and card.live_product_id in eval_map and card.live_product_id in offer_map:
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

    # 4. Passing candidate exists -> close BEFORE asking about any other item (Spec 8.6 step 4)
    if ranked:
        best_item, _, best_offer = ranked[0]
        if task.close_mode == "auto_order":
            if task.permissions.place_order:
                return Decision(
                    action="PLACE_ORDER",
                    live_product_id=best_item.live_product_id,
                    offer=best_offer,
                    reason_code="AUTO_ORDER_MATCH",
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

    # 5. No passing candidate -> ONLY ask about the currently PINNED item (Spec 8.6 step 5)
    pinned_id = world.pinned
    if pinned_id and pinned_id in world.cart and pinned_id in eval_map:
        pinned_eval = eval_map[pinned_id]
        has_hard_fail = (
            pinned_eval.category == "FAIL"
            or pinned_eval.stock == "FAIL"
            or any(v == "FAIL" for v in pinned_eval.specs.values())
        )
        if not has_hard_fail and pinned_eval.missing:
            questions: list[Question] = list(state.get("questions") or [])

            # If we're already waiting on a reply for one of the missing attributes of this item, wait.
            waiting_for_pinned = [
                q for q in questions
                if q.status == "waiting" and q.live_product_id == pinned_id and q.attribute in pinned_eval.missing
            ]
            if waiting_for_pinned:
                return Decision(
                    action="WAIT",
                    live_product_id=pinned_id,
                    attribute=waiting_for_pinned[-1].attribute,
                    reason_code="WAITING_REPLY",
                )

            askable_attr = next(
                (
                    attr
                    for attr in pinned_eval.missing
                    if sum(1 for q in questions if q.live_product_id == pinned_id and q.attribute == attr) < 2
                ),
                None,
            )

            # Check question permission before checking limits or cooldown
            if not task.permissions.ask_seller:
                if "ask_seller" in (state.get("declined_permissions") or []):
                    return Decision(action="WAIT", live_product_id=pinned_id, reason_code="DECLINED_ASK_SELLER")
                return Decision(
                    action="ASK_USER",
                    live_product_id=pinned_id,
                    attribute=askable_attr or pinned_eval.missing[0],
                    reason_code="NEED_PERMISSION_ASK_SELLER",
                    data={"permission": "ask_seller"},
                )

            # 6. Out of question budget (total or per-attribute) -> notify ONCE, then keep listening
            if len(questions) >= task.limits.max_questions or askable_attr is None:
                if not state.get("notified_out_of_questions"):
                    return Decision(
                        action="NOTIFY",
                        live_product_id=pinned_id,
                        reason_code="OUT_OF_QUESTIONS",
                    )
                return Decision(action="WAIT", live_product_id=pinned_id, reason_code="OUT_OF_QUESTIONS_WAITING")

            # Cooldown check
            if questions:
                last_asked = max(q.asked_at for q in questions)
                if (ts - last_asked).total_seconds() < task.limits.question_cooldown_s:
                    return Decision(
                        action="WAIT",
                        live_product_id=pinned_id,
                        attribute=askable_attr,
                        reason_code="QUESTION_COOLDOWN",
                    )

            return Decision(
                action="ASK_SELLER",
                live_product_id=pinned_id,
                attribute=askable_attr,
                reason_code="MISSING_HARD_SPEC",
            )

    # 7. Over budget -> keep watching for price drop or live voucher
    if any(
        ev.category == "PASS"
        and ev.stock == "PASS"
        and not ev.missing
        and all(v == "PASS" for v in ev.specs.values())
        and ev.budget == "FAIL"
        for ev in eval_map.values()
    ):
        return Decision(action="WAIT", reason_code="OVER_BUDGET_WAITING")

    # 8. Nothing actionable
    return Decision(action="WAIT", reason_code="WATCHING")
