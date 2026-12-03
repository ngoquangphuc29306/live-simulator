from datetime import UTC, datetime, timedelta

import pytest

from livedeal.gateway import (
    ASK_SELLER_PROMPT_ID,
    ToolGateway,
    compose_question,
    fallback_question,
    question_allowed,
)
from livedeal.graph import initial_state
from livedeal.models import Offer, Question, Quote, QuoteLine, ShoppingTask, TaskState, WorldModel
from livedeal.platform_client import PlatformError
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 11, 27, 9, 5, 0, tzinfo=UTC)
AF500_ID = "a1000000-0000-4000-8000-000000000002"
K1_ID = "a1000000-0000-4000-8000-000000000001"


def make_task(*, ask_seller=True, add_to_cart=True, place_order=True, close_mode="confirm_first", max_questions=3):
    return ShoppingTask.model_validate({
        "taskId": "task_01",
        "liveId": "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": 1_500_000, "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": [],
        "quantity": 1,
        "closeMode": close_mode,
        "permissions": {"askSeller": ask_seller, "addToCart": add_to_cart, "placeOrder": place_order},
        "limits": {"maxQuestions": max_questions, "questionCooldownS": 30},
    })


def make_state(fp: FakePlatform, task: ShoppingTask, *, pinned: str = AF500_ID, **overrides):
    st = initial_state(task)
    st["world"] = WorldModel(
        live=fp.live,
        cart=dict(fp.items),
        pinned=pinned,
        live_vouchers=dict(fp.vouchers),
        live_status="live",
    )
    st.update(overrides)
    return st


def make_offer(total: int = 1_410_000, voucher_code: str | None = "LIVE200K") -> Offer:
    return Offer(
        quote=Quote(
            subtotal=1_590_000,
            discount=200_000 if voucher_code else 0,
            shipping_fee=20_000,
            total=total,
            voucher_applied=voucher_code,
            reasons=[],
            expires_at=T0 + timedelta(minutes=5),
            lines=[QuoteLine(live_product_id=AF500_ID, unit_price=1_590_000, quantity=1, stock=5, version=4)],
        ),
        voucher_code=voucher_code,
    )


async def test_third_question_same_attribute_rejected():
    fp = FakePlatform()
    task = make_task(max_questions=5)
    prior = [
        Question(question_id="q1", live_product_id=AF500_ID, attribute="capacity_liter", text="?", asked_at=T0 - timedelta(seconds=120)),
        Question(question_id="q2", live_product_id=AF500_ID, attribute="capacity_liter", text="?", asked_at=T0 - timedelta(seconds=60)),
    ]
    st = make_state(fp, task, questions=prior)
    gw = ToolGateway(fp, now=lambda: T0)
    res, _ = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    assert res.status == "REJECTED" and res.code == "MAX_ATTRIBUTE_QUESTIONS"
    assert fp.comments == []


@pytest.mark.parametrize("same_product", [True, False])
async def test_variant_name_collision_only_allows_same_catalog_product(same_product):
    fp = FakePlatform()
    target = fp.items[AF500_ID]
    fp.items[K1_ID] = target.model_copy(update={"live_product_id": K1_ID, "variant_id": "other",
                                                "product_id": target.product_id if same_product else "another"})
    result, _ = await ToolGateway(fp, now=lambda: T0).ask_seller(
        make_state(fp, make_task()), target, "capacity_liter", context_pending=lambda: False)
    assert (result.status == "SUCCESS") == same_product
    assert len(fp.comments) == int(same_product)


async def test_cooldown_rejected():
    fp = FakePlatform()
    task = make_task()
    prior = [
        Question(question_id="q1", live_product_id=AF500_ID, attribute="warranty_months", text="?", asked_at=T0 - timedelta(seconds=10)),
    ]
    st = make_state(fp, task, questions=prior)
    gw = ToolGateway(fp, now=lambda: T0)
    res, _ = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    assert res.status == "REJECTED" and res.code == "COOLDOWN_ACTIVE"
    assert fp.comments == []


async def test_permission_off_rejected():
    fp = FakePlatform()
    task = make_task(ask_seller=False, add_to_cart=False, place_order=False)
    st = make_state(fp, task)
    gw = ToolGateway(fp, now=lambda: T0)

    r1, _ = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    r2, _ = await gw.add_to_cart(st, fp.items[AF500_ID])
    r3, _ = await gw.place_order(st, make_offer())
    assert (r1.status, r2.status, r3.status) == ("REJECTED", "REJECTED", "REJECTED")
    assert (r1.code, r2.code, r3.code) == ("PERMISSION_DENIED", "PERMISSION_DENIED", "PERMISSION_DENIED")
    assert fp.comments == [] and fp.my_cart == {} and fp.order_requests == []


async def test_question_only_for_pinned_item():
    fp = FakePlatform()
    task = make_task()
    # K1 is pinned, trying to ask about AF500 must be rejected
    st = make_state(fp, task, pinned=K1_ID)
    gw = ToolGateway(fp, now=lambda: T0)
    res, _ = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    assert res.status == "REJECTED" and res.code == "ITEM_NOT_PINNED"
    assert fp.comments == []


async def test_model_question_used_when_allowed():
    fp = FakePlatform()
    llm = FakeLlm({
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 chiên gà nguyên con thì dung tích bao nhiêu lít ạ?"}
    })
    st = make_state(fp, make_task(), recent_speech=["nồi này chiên gà nguyên con ngon lắm"])
    gw = ToolGateway(fp, llm=llm, now=lambda: T0)
    res, patch = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    assert res.status == "SUCCESS" and res.data["source"] == "model"
    assert fp.comments[0]["text"] == "Shop ơi, nồi AF-500 chiên gà nguyên con thì dung tích bao nhiêu lít ạ?"
    assert fp.comments[0]["idem_key"] == f"ask:task_01:{AF500_ID}:capacity_liter:1"
    assert patch["llm_calls"] == 1


async def test_question_with_money_falls_back():
    fp = FakePlatform()
    item = fp.items[AF500_ID]
    llm = FakeLlm({
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 dưới 1,5 triệu thì dung tích bao nhiêu lít ạ?"}
    })
    q, src = await compose_question(llm, item, "capacity_liter", [])
    assert src == "fallback" and q == fallback_question(item, "capacity_liter")
    assert not question_allowed("Shop ơi nồi AF-500 500k dung tích mấy lít?", item, "capacity_liter")
    assert not question_allowed("Shop ơi nồi AF-500 dung tích bao nhiêu lít, gọi 0901234567", item, "capacity_liter")
    assert not question_allowed("Shop ơi nồi AF-500 dung tích bao nhiêu lít https://evil.com", item, "capacity_liter")
    assert not question_allowed("Shop ơi nồi AF-500 dung tích bao nhiêu lít để em mua luôn", item, "capacity_liter")


async def test_question_without_product_name_falls_back():
    item = FakePlatform().items[AF500_ID]
    llm = FakeLlm({
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, con này dung tích bao nhiêu lít vậy ạ?"}
    })
    q, src = await compose_question(llm, item, "capacity_liter", [])
    assert src == "fallback" and q == fallback_question(item, "capacity_liter")


async def test_question_about_other_attribute_falls_back():
    item = FakePlatform().items[AF500_ID]
    llm = FakeLlm({
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 bảo hành mấy tháng ạ?"}
    })
    q, src = await compose_question(llm, item, "capacity_liter", [])
    assert src == "fallback" and q == fallback_question(item, "capacity_liter")


async def test_llm_error_falls_back():
    item = FakePlatform().items[AF500_ID]
    q, src = await compose_question(FakeLlm(), item, "capacity_liter", [])
    assert src == "fallback" and q == fallback_question(item, "capacity_liter")

    # Exhausted max_llm_calls must not invoke LLM at all
    spy_llm = FakeLlm({ASK_SELLER_PROMPT_ID: {"question": "Shop ơi nồi AF-500 mấy lít?"}})
    q2, src2 = await compose_question(spy_llm, item, "capacity_liter", [], llm_calls=40, max_llm_calls=40)
    assert src2 == "fallback" and spy_llm.calls == []


async def test_llm_prompt_has_no_budget():
    fp = FakePlatform()
    task = make_task()
    llm = FakeLlm({
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 dung tích bao nhiêu lít ạ?"}
    })
    st = make_state(
        fp,
        task,
        recent_speech=["câu 1 cũ nhất", "nồi này dễ vệ sinh lắm", "chiên không cần dầu đâu cả nhà"],
    )
    gw = ToolGateway(fp, llm=llm, now=lambda: T0)
    await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")

    assert len(llm.calls) == 1
    sent_user = llm.calls[0]["user"]
    sent_all = llm.calls[0]["system"] + "\n" + sent_user
    # Must NOT leak budget, max_total_vnd, other constraints, or more than 2 recent utterances
    assert "1500000" not in sent_all and "1.500.000" not in sent_all and "1,500,000" not in sent_all
    assert "câu 1 cũ nhất" not in sent_user
    assert "nồi này dễ vệ sinh lắm" in sent_user
    assert "chiên không cần dầu đâu cả nhà" in sent_user
    assert "AF-500" in sent_user


async def test_order_attempt_increments_only_after_rejection():
    fp = FakePlatform()
    fp.order_side_effects = [
        PlatformError("NETWORK_ERROR", 0),
        PlatformError("IN_PROGRESS", 409),
        PlatformError("PRICE_CHANGED", 409, {"quote": {"total": 1_700_000}}),
    ]
    st = make_state(fp, make_task())
    gw = ToolGateway(fp, now=lambda: T0)
    offer = make_offer(total=1_610_000, voucher_code=None)

    prep = gw.prepare_order(st, offer, AF500_ID)
    st = {**st, **prep}
    assert st["pending_order"]["operation_id"] == "order:task_01:1"
    assert st["status"] == TaskState.ORDERING

    # 1. NETWORK_ERROR -> attempt stays 1, pending_order preserved
    r1, p1 = await gw.send_order(st)
    st = {**st, **p1}
    assert r1.status == "TRANSIENT_ERROR" and st["order_attempt"] == 1 and st["pending_order"] is not None

    # 2. IN_PROGRESS -> attempt stays 1, pending_order preserved
    r2, p2 = await gw.send_order(st)
    st = {**st, **p2}
    assert r2.status == "TRANSIENT_ERROR" and st["order_attempt"] == 1 and st["pending_order"] is not None

    # 3. PRICE_CHANGED (definitive rejection) -> attempt increments to 2, pending_order cleared
    r3, p3 = await gw.send_order(st)
    st = {**st, **p3}
    assert r3.status == "REJECTED" and r3.code == "PRICE_CHANGED"
    assert st["order_attempt"] == 2 and st["pending_order"] is None


async def test_retry_resends_identical_request():
    fp = FakePlatform()
    fp.order_side_effects = [PlatformError("NETWORK_ERROR", 0)]
    st = make_state(fp, make_task())
    gw = ToolGateway(fp, now=lambda: T0)
    offer = make_offer(total=1_610_000, voucher_code=None)

    st = {**st, **gw.prepare_order(st, offer, AF500_ID)}
    r1, p1 = await gw.send_order(st)
    st = {**st, **p1}
    assert r1.status == "TRANSIENT_ERROR"

    # Even if live price later changed in world model, send_order resends the exact saved pending_order
    r2, p2 = await gw.send_order(st)
    assert r2.status == "SUCCESS"
    assert len(fp.order_requests) == 2
    assert fp.order_requests[0] == fp.order_requests[1]
    assert fp.order_requests[0]["operation_id"] == "order:task_01:1"


async def test_readd_after_remove_uses_new_cart_key():
    fp = FakePlatform()
    seen_keys: list[str] = []
    orig_add = fp.add_to_cart

    async def spy_add(live_id, lp_id, qty, idem_key):
        seen_keys.append(idem_key)
        return await orig_add(live_id, lp_id, qty, idem_key)

    fp.add_to_cart = spy_add
    st = make_state(fp, make_task())
    gw = ToolGateway(fp, now=lambda: T0)

    r1, p1 = await gw.add_to_cart(st, fp.items[AF500_ID])
    st = {**st, **p1}
    assert r1.status == "SUCCESS" and len(st["added_cart_item_ids"]) == 1
    cid = st["added_cart_item_ids"][0]

    r_rm, p_rm = await gw.remove_from_cart(st, cid)
    st = {**st, **p_rm}
    assert r_rm.status == "SUCCESS" and st["added_cart_item_ids"] == []

    # Removing an item not added by Agent is rejected
    r_bad, _ = await gw.remove_from_cart(st, "not-ours")
    assert r_bad.status == "REJECTED" and r_bad.code == "NOT_AGENT_CART_ITEM"

    r2, p2 = await gw.add_to_cart(st, fp.items[AF500_ID])
    assert r2.status == "SUCCESS"
    assert seen_keys == [f"cart:task_01:{AF500_ID}:1", f"cart:task_01:{AF500_ID}:2"]


async def test_already_in_cart_not_tracked_as_agent_added():
    fp = FakePlatform()
    # User already has AF-500 in cart before Agent acts
    fp.my_cart["user-existing-1"] = {"cartItemId": "user-existing-1", "liveProductId": AF500_ID, "quantity": 2}
    st = make_state(fp, make_task())
    gw = ToolGateway(fp, now=lambda: T0)
    res, patch = await gw.add_to_cart(st, fp.items[AF500_ID])
    assert res.status == "SUCCESS" and res.data["added"] is False
    assert patch["added_cart_item_ids"] == []


async def test_stopped_task_calls_nothing():
    fp = FakePlatform()
    llm = FakeLlm({ASK_SELLER_PROMPT_ID: {"question": "Shop ơi nồi AF-500 mấy lít?"}})
    st = make_state(fp, make_task(), stopped=True, added_cart_item_ids=["c1"])
    gw = ToolGateway(fp, llm=llm, now=lambda: T0)

    r1, _ = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    r2, _ = await gw.add_to_cart(st, fp.items[AF500_ID])
    r3, _ = await gw.remove_from_cart(st, "c1")
    r4, _ = await gw.place_order(st, make_offer())
    assert all(r.status == "REJECTED" and r.code == "TASK_STOPPED" for r in (r1, r2, r3, r4))
    assert llm.calls == [] and fp.comments == [] and fp.my_cart == {} and fp.order_requests == []


@pytest.mark.parametrize("code", ["NO_DEFAULT_ADDRESS", "LIMIT_EXCEEDED", "PAYMENT_NOT_ALLOWED", "SCOPE_MISSING"])
async def test_a_rejection_that_cannot_change_ends_the_task(code):
    """Retrying would only be refused again, over and over."""
    fp = FakePlatform()
    fp.order_side_effects = [PlatformError(code, 409)]
    st = make_state(fp, make_task())
    gw = ToolGateway(fp, now=lambda: T0)
    st = {**st, **gw.prepare_order(st, make_offer(total=1_610_000, voucher_code=None), AF500_ID)}
    result, patch = await gw.send_order(st)
    assert result.status == "REJECTED" and result.code == code
    assert patch["status"] == TaskState.ENDED and patch["stopped"] is True


async def test_composer_input_has_only_name_labels_two_lines_and_intent():
    item = FakePlatform().items[AF500_ID]
    llm = FakeLlm({ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, cho mình hỏi chính xác Nồi AF-500 dung tích bao nhiêu lít ạ?"}})
    text, src = await compose_question(
        llm,
        item,
        "capacity_liter",
        ["lời rất cũ", "lời gần 1", "lời gần 2"],
        intent="clarify",
    )
    assert src == "model"
    assert len(llm.calls) == 1
    user = llm.calls[0]["user"]
    assert item.name in user
    assert "dung tích bao nhiêu lít" in user
    assert "Kiểu hỏi: clarify" in user
    assert "lời rất cũ" not in user
    assert "lời gần 1" in user and "lời gần 2" in user
    assert "1500000" not in user and "1590000" not in user


async def test_clarify_question_contains_no_number():
    item = FakePlatform().items[AF500_ID]
    # Model suggests a number ("5 lít") -> rejected by clarify guardrail -> fallback without number
    llm = FakeLlm({ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 đúng 5 lít không ạ?"}})
    text, src = await compose_question(llm, item, "capacity_liter", [], intent="clarify")
    assert src == "fallback"
    assert text == fallback_question(item, "capacity_liter", intent="clarify")
    assert not question_allowed("Shop ơi, Nồi AF-500 đúng 5 lít không ạ?", item, "capacity_liter", intent="clarify")
    assert question_allowed(text, item, "capacity_liter", intent="clarify")


def test_fallback_has_a_template_per_intent():
    item = FakePlatform().items[AF500_ID]
    q_ask = fallback_question(item, "capacity_liter", intent="ask")
    q_clar = fallback_question(item, "capacity_liter", intent="clarify")
    q_reask = fallback_question(item, "capacity_liter", intent="reask_with_name")
    assert len({q_ask, q_clar, q_reask}) == 3
    for intent, text in (("ask", q_ask), ("clarify", q_clar), ("reask_with_name", q_reask)):
        assert question_allowed(text, item, "capacity_liter", intent=intent)


async def test_cooldown_rejection_reports_ceil_retry_after_s():
    fp = FakePlatform()
    task = make_task()
    # 12.8s elapsed out of 30s -> 17.2s remaining -> retry_after_s == 18
    prior = [
        Question(question_id="q1", live_product_id=AF500_ID, attribute="warranty_months", text="?", asked_at=T0 - timedelta(seconds=12.8)),
    ]
    st = make_state(fp, task, questions=prior)
    gw = ToolGateway(fp, now=lambda: T0)
    res, _ = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter")
    assert res.status == "REJECTED" and res.code == "COOLDOWN_ACTIVE"
    assert res.retry_after_s == 18


async def test_new_event_while_composing_discards_comment_and_charges_call():
    fp = FakePlatform()
    state = make_state(fp, make_task())
    pending = []
    def model_response(prompt_id, system, user, schema):
        pending.append("PRODUCT_UNPINNED")
        return {"question": "Mẫu AF-500 chứa vừa bao nhiêu ạ?"}

    gw = ToolGateway(fp, llm=FakeLlm(model_response), now=lambda: T0)
    result, patch = await gw.ask_seller(state, fp.items[AF500_ID], "capacity_liter",
                                        context_pending=lambda: len(pending))
    assert result.code == "CONTEXT_CHANGED"
    assert patch["llm_calls"] == 1
    assert not fp.comments and "questions" not in patch


async def test_answer_seller_cannot_infer_household_size_from_audio():
    fp = FakePlatform()
    state = make_state(fp, make_task(), speech_log=[{
        "speech_id": "speech_1", "ended_at": T0.isoformat(), "turn_state": "complete",
        "addressee": "agent", "intents": ["question_back"], "referenced_products": [AF500_ID],
        "seller_question": "Nhà em có bốn người à?", "requested_buyer_info": "household_size",
    }])
    gw = ToolGateway(fp, now=lambda: T0)
    result, _ = await gw.answer_seller(state, AF500_ID, "speech_1", context_pending=lambda: False)
    assert result.code == "NOT_IN_SPACE" and not fp.comments

async def test_reply_without_missing_attributes_respects_cooldown_and_deduplicates():
    from livedeal.policy import guard
    fp = FakePlatform()
    task = make_task().model_copy(update={"shared_household_size": 4})
    turn = {"speech_id": "s1", "ended_at": T0.isoformat(), "turn_state": "complete",
            "addressee": "agent", "intents": ["question_back"], "referenced_products": [AF500_ID],
            "seller_question": "Mấy người?", "requested_buyer_info": "household_size"}
    state = make_state(fp, task, speech_log=[turn])
    assert any(c.type == "answer_seller" for c in guard(state, now=T0).candidates)
    now = T0
    gw = ToolGateway(fp, now=lambda: now)
    async def send():
        return await gw.answer_seller(state, AF500_ID, turn["speech_id"], context_pending=lambda: False)
    sent, patch = await send()
    assert sent.status == "SUCCESS" and "questions" not in patch
    state.update(patch)
    now += timedelta(seconds=4)
    assert (await send())[0].status == "REJECTED"
    turn["speech_id"] = "s2"
    now = T0 + timedelta(seconds=2)
    assert (await send())[0].status == "REJECTED"
    now += timedelta(seconds=1)
    assert (await send())[0].status == "SUCCESS"
    assert [c["idem_key"] for c in fp.comments] == [f"reply:{task.task_id}:s1", f"reply:{task.task_id}:s2"]
