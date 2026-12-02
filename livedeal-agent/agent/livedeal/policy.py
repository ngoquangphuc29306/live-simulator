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

    # 4b. Interactive mode: surface approximate seller utterances immediately instead of hanging until timeout
    if task.interactive_mode:
        for obs in list(state.get("pending_approx") or []):
            obs_lp = obs.get("live_product_id") or obs.get("liveProductId")
            obs_attr = obs.get("attribute")
            if obs_lp in world.cart and obs_lp in eval_map:
                ev = eval_map[obs_lp]
                has_fail = ev.category == "FAIL" or ev.stock == "FAIL" or any(v == "FAIL" for v in ev.specs.values())
                if not has_fail and obs_attr in ev.missing:
                    return Decision(
                        action="ASK_USER",
                        live_product_id=obs_lp,
                        attribute=obs_attr,
                        reason_code="CONFIRM_APPROX_FACT",
                        data={"observation": obs, "item_name": world.cart[obs_lp].name},
                    )

    # 5. No passing candidate -> choose item to ask about:
    #    1) explicitly targeted product (works even if unpinned!)
    #    2) currently pinned item
    #    3) interactive mode: explicitly approved unpinned item, else ask buyer to pick among matching cart items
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

    ask_target_id: str | None = None
    target_lp = task.product.target_live_product_id
    pinned_id = world.pinned
    allowed_unpinned = list(state.get("allowed_unpinned_ids") or [])

    if target_lp and _eligible_for_ask(target_lp):
        ask_target_id = target_lp
    elif pinned_id and _eligible_for_ask(pinned_id):
        ask_target_id = pinned_id
    elif task.interactive_mode:
        approved_eligible = [lp_id for lp_id in allowed_unpinned if _eligible_for_ask(lp_id)]
        if approved_eligible:
            ask_target_id = min(approved_eligible, key=lambda lid: world.cart[lid].price)
        else:
            matching_unpinned = sorted(
                [lp_id for lp_id in world.cart if _eligible_for_ask(lp_id)],
                key=lambda lid: world.cart[lid].price,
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

    if ask_target_id:
        target_eval = eval_map[ask_target_id]
        questions: list[Question] = list(state.get("questions") or [])

        def _q_attrs(q: Question) -> set[str]:
            return set(q.attributes) if q.attributes else {q.attribute}

        # If we're already waiting on a reply for one of the missing attributes of this item, wait.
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
            attr
            for attr in target_eval.missing
            if sum(1 for q in questions if q.live_product_id == ask_target_id and attr in _q_attrs(q)) < 2
        ]
        askable_attr = askable_attrs[0] if askable_attrs else None

        # Check question permission before checking limits or cooldown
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

        # 6. Out of question budget (total or per-attribute) -> notify/ask ONCE, then keep listening
        if len(questions) >= task.limits.max_questions or askable_attr is None:
            if not state.get("notified_out_of_questions"):
                if task.interactive_mode:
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

        # Cooldown check: shorter cooldown when the previous question was already answered
        if questions:
            last_q = max(questions, key=lambda q: q.asked_at)
            cooldown = (
                task.limits.question_cooldown_after_answer_s
                if last_q.status == "answered"
                else task.limits.question_cooldown_s
            )
            if (ts - last_q.asked_at).total_seconds() < cooldown:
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

    # 7. Over budget -> interactive mode asks buyer once per (item, total); legacy mode waits silently
    over_budget_items = [
        (lp_id, offer_map[lp_id])
        for lp_id, ev in eval_map.items()
        if lp_id in offer_map
        and ev.category == "PASS"
        and ev.stock == "PASS"
        and not ev.missing
        and all(v == "PASS" for v in ev.specs.values())
        and ev.budget == "FAIL"
    ]
    if over_budget_items:
        if task.interactive_mode:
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

    # 8. Nothing actionable
    return Decision(action="WAIT", reason_code="WATCHING")
