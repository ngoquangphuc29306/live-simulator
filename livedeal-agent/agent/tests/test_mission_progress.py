from datetime import timedelta

import pytest
import asyncio

from livedeal.gateway import ToolGateway
from livedeal.models import TaskState
from tests.fakes import FakePlatform
from tests.test_console_api import db
from tests.test_gateway import AF500_ID, T0, make_offer, make_state, make_task


@pytest.mark.parametrize("mismatch", [
    {"operation_id": "unrelated"}, {"total": 1}, {"status": "Cancelled"},
    {"payment_method": "MoMo"}, {"payment_status": "Failed"},
])
async def test_inconsistent_receipt_never_completes_mission(mismatch):
    platform = FakePlatform()
    platform.items[AF500_ID] = platform.items[AF500_ID].model_copy(update={"price": 1_390_000})
    post = platform.place_order

    async def inconsistent(*args, **kwargs):
        receipt = await post(*args, **kwargs)
        return receipt.model_copy(update=mismatch)

    platform.place_order = inconsistent
    gateway = ToolGateway(platform, now=lambda: T0)
    state = make_state(platform, make_task(close_mode="auto_order"))
    state.update(gateway.prepare_order(state, make_offer(total=1_410_000, voucher_code=None), AF500_ID))
    result, patch = await gateway.send_order(state)
    assert result.code == "ORDER_RECEIPT_UNVERIFIED"
    state.update(patch)
    assert state["status"] != TaskState.ORDERED and not state.get("order")
    assert len(platform.order_requests) == 1


def test_progress_unlocks_attempt_only_for_remaining_objective():
    from livedeal.constraints import evaluate
    from livedeal.models import Question, SpecConstraint
    from livedeal.policy import guard

    fp = FakePlatform()
    task = make_task(max_questions=1)
    task.limits.max_mission_questions = 2
    task.hard.specs.append(SpecConstraint(key="warranty_months", op=">=", value=6))
    prior = Question(question_id="q", text="?", asked_at=T0-timedelta(minutes=2), live_product_id=AF500_ID,
                     attribute="capacity_liter", attributes=["capacity_liter","warranty_months"], status="timeout")
    state = make_state(fp, task, adaptive_mission=True, questions=[prior])
    item = state["world"].cart[AF500_ID]
    state["evaluations"] = {AF500_ID: evaluate(task, item, [], None).model_dump()}
    assert guard(state, now=T0).questions_left == 0
    item.attributes = {"capacity_liter": 6}
    state["evaluations"][AF500_ID] = evaluate(task, item, [], None).model_dump()
    space = guard(state, now=T0)
    assert space.questions_left == 1
    assert [c.attributes_allowed for c in space.candidates if c.type == "ask_seller" and c.status == "available"] == [["warranty_months"]]
    state["open_question_count"] = 1
    assert guard(state, now=T0).questions_left == 0


async def test_unavailable_buyer_does_not_block_verified_automatic_checkout():
    from livedeal.graph import GraphDeps, build_graph, initial_state
    from livedeal.models import InboxItem, PaymentDelegation
    from livedeal.payment_demo import MoMoDemoPaymentProvider
    fp = FakePlatform()
    fp.pin(AF500_ID)
    fp.allowed_payment_methods.add("MoMo")
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 900000, "attributes": {"capacity_liter": 6}})
    task = make_task(close_mode="auto_order", max_questions=0)
    task.payment_delegation = PaymentDelegation(method="MoMo", max_amount_vnd=1000000, expires_at=T0+timedelta(minutes=2))
    pay = MoMoDemoPaymentProvider(now=lambda: T0, auto_outcome="paid")
    graph = build_graph(GraphDeps(client=fp, now=lambda: T0, dialogue_mode="adaptive", momo_provider=pay,
                                  allowed_payment_methods={"MoMo"}, grant_scopes={"order","live.read"}))
    state = {**initial_state(task), "user_question": {"question_id":"x", "reason_code":"SELLER_NEEDS_CONTEXT"},
             "status":TaskState.ASKING_USER}
    fp.order_side_effects = ["CREATE_THEN_NETWORK_ERROR"]
    state = await graph.ainvoke({**state, "item":InboxItem(kind="snapshot", payload=await fp.get_snapshot(task.live_id), received_at=T0)})
    assert state.get("pending_order") and not state.get("order")
    state = await graph.ainvoke({**state, "item":InboxItem(kind="timer",payload={"type":"ORDER_RETRY"},received_at=T0)})
    assert state["status"] == TaskState.ORDERED and state["order"]["paymentStatus"] == "Paid"
    assert not fp.comments and len(fp.order_requests) == pay.charge_count == 1


async def test_cod_lookup_miss_rechecks_changed_product_before_resend():
    from livedeal.graph import GraphDeps, build_graph, initial_state
    from livedeal.models import InboxItem
    from livedeal.platform_client import PlatformError

    fp = FakePlatform(now=lambda: T0)
    fp.pin(AF500_ID)
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 900000, "attributes": {"capacity_liter": 6}})
    fp.order_side_effects = [PlatformError("NETWORK_ERROR", 0)]
    task = make_task(close_mode="auto_order")
    graph = build_graph(GraphDeps(client=fp, now=lambda: T0))
    state = await graph.ainvoke({**initial_state(task), "item": InboxItem(
        kind="snapshot", payload=await fp.get_snapshot(task.live_id), received_at=T0)})
    assert state["pending_order"] and len(fp.order_requests) == 1
    fp.items[AF500_ID].attributes = {"capacity_liter": 2}
    state = await graph.ainvoke({**state, "item": InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=T0)})
    assert len(fp.order_requests) == 1 and not state.get("order") and state["stopped"]


@pytest.mark.parametrize("failure", ["expired","revoked","cap","unknown","wrong_amount"])
async def test_no_prepaid_order_without_valid_authorization_and_payment(failure):
    from livedeal.models import PaymentDelegation
    from livedeal.payment_demo import MoMoDemoPaymentProvider
    fp = FakePlatform()
    task = make_task(close_mode="auto_order")
    task.payment_delegation = PaymentDelegation(method="MoMo", max_amount_vnd=1500000, expires_at=T0+timedelta(minutes=1))
    pay = MoMoDemoPaymentProvider(now=lambda:T0, auto_outcome="paid")
    initiate = pay.initiate

    async def result(**kwargs):
        receipt = await initiate(**kwargs)
        if failure == "unknown":
            receipt["status"] = "UNKNOWN"
        if failure == "wrong_amount":
            receipt["amount"] += 1
        return receipt

    pay.initiate = result
    gateway = ToolGateway(fp, now=lambda:T0, momo_provider=pay)
    state = make_state(fp, task)
    state.update(gateway.prepare_order(state, make_offer(), AF500_ID, payment_method="MoMo"))
    if failure == "expired":
        task.payment_delegation.expires_at = T0
    elif failure == "revoked":
        task.payment_delegation.revoked = True
    elif failure == "cap":
        task.payment_delegation.max_amount_vnd = 1
    res, patch = await gateway.send_order(state)
    assert res.status != "SUCCESS" and patch.get("stopped")
    assert not fp.order_requests
    assert pay.charge_count == int(failure in ("unknown","wrong_amount"))


async def test_discovery_without_pin_is_bounded_to_one_live():
    from livedeal.policy import ProposedAction, guard, validate_dialogue_action
    fp = FakePlatform()
    state = make_state(fp, make_task(), pinned=None, adaptive_mission=True)
    space = guard(state, now=T0)
    dec, rejected = validate_dialogue_action(space, ProposedAction(type="request_recommendation"), state, now=T0)
    assert not rejected and dec.live_product_id is None
    gateway = ToolGateway(fp, now=lambda:T0)
    res, patch = await gateway.discuss_product(state, None, dec.data, context_pending=lambda:False)
    assert res.status == "SUCCESS"
    again, _ = await gateway.discuss_product({**state, **patch}, None, dec.data, context_pending=lambda:False)
    assert again.status == "REJECTED" and len(fp.comments) == 1


async def test_delegated_demo_charge_survives_restart_and_concurrent_retry(db):
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    first = MoMoDemoPaymentProvider(db=db, delegated_demo_paid=True)
    restarted = MoMoDemoPaymentProvider(db=db, delegated_demo_paid=True)
    args = dict(operation_id="order:restart:1", amount=180000, card_id=None)
    a, b = await asyncio.gather(first.initiate_delegated(**args), restarted.initiate_delegated(**args))
    assert a == b and a["transaction_id"] and a["status"] == "PAID"
    assert first.charge_count + restarted.charge_count == 1
    third = MoMoDemoPaymentProvider(db=db)
    assert await third.get_status(args["operation_id"]) == a
    # With confirm-first the same provider waits for explicit manual completion.
    manual = await first.initiate(operation_id="order:manual:1", amount=180000, card_id="card")
    assert manual["status"] == "PENDING"


async def test_recovery_without_a_provider_record_cannot_initiate_payment():
    from livedeal.payment_demo import MoMoDemoPaymentProvider
    fp = FakePlatform()
    provider = MoMoDemoPaymentProvider(auto_outcome="paid")
    gw = ToolGateway(fp, now=lambda: T0, momo_provider=provider)
    state = make_state(fp, make_task())
    state.update(gw.prepare_order(state, make_offer(), AF500_ID, card_id="card", payment_method="MoMo"))
    state["needs_resend"] = True
    result, patch = await gw.send_order(state)
    assert patch["stopped"] and result.code == "PAYMENT_RESULT_UNKNOWN"
    assert not fp.order_requests and provider.initiate_calls == 0


async def test_start_consent_can_only_create_one_paid_task(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from livedeal.chat_orchestrator import ChatOrchestrator, _draft_signature
    from livedeal.db import Grant, Task

    fp = FakePlatform()
    grant = Grant(id="g", account_id="buyer", scopes=["live.read", "order"],
                  limits={"allowedPaymentMethods": ["MoMo"]}, token_enc="unused", expires_at=T0)
    draft = {"liveId": make_task().live_id, "maxTotalVnd": 250000, "closeMode": "auto_order"}
    chat = SimpleNamespace(session_id="s", context={}, draft=draft)
    runtime = SimpleNamespace(start=AsyncMock(), supported_payment_methods=lambda _: ["MoMo"])
    orch = ChatOrchestrator(db, runtime)
    orch.append_message = orch.learn_from_hunt = AsyncMock()
    payload = {"draftSignature": _draft_signature(draft), "permissions": {"placeOrder": True}, "paymentMethod": "MoMo"}
    async with db.session.begin() as s:
        s.add(grant)
    await orch._handle_action(chat, grant, fp, "start_hunt", payload)
    async with db.session.begin() as s:
        first = (await s.scalars(select(Task))).one()
        first.status = "ORDERED"
    await orch._handle_action(chat, grant, fp, "start_hunt", payload)
    runtime.start.assert_awaited_once()
    async with db.session() as s:
        assert len((await s.scalars(select(Task))).all()) == 1


async def test_charge_rechecks_authorization_under_payment_lock(db):
    from sqlalchemy import text
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    provider = MoMoDemoPaymentProvider(now=lambda: T0, db=db)
    op = "order:expiry:1"
    await provider.initiate(operation_id=op, amount=50)
    valid = True
    async with db.session.begin() as session:
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:op, 0))"), {"op": op})
        waiting = asyncio.create_task(provider.complete(op, "paid", can_charge=lambda: valid))
        await asyncio.sleep(0.02)
        valid = False
    assert (await waiting)["status"] != "PAID"
    assert provider.charge_count == 0


@pytest.mark.parametrize("status", [401, 503])
async def test_unknown_order_preserves_durable_payment_outcome(status):
    from livedeal.graph import GraphDeps, build_graph
    from livedeal.models import InboxItem
    from livedeal.payment_demo import MoMoDemoPaymentProvider
    from livedeal.platform_client import PlatformError

    fp = FakePlatform()
    provider = MoMoDemoPaymentProvider(now=lambda: T0, auto_outcome="paid")
    gw = ToolGateway(fp, now=lambda: T0, momo_provider=provider)
    state = make_state(fp, make_task())
    state.update(gw.prepare_order(state, make_offer(), AF500_ID, card_id="card", payment_method="MoMo"))
    op = state["pending_order"]["operation_id"]
    req = state["pending_order"]["request"]
    proof = await provider.initiate(operation_id=op, amount=req["expected_total"], card_id="card")
    async def unavailable(_):
        raise PlatformError("NETWORK_ERROR" if status == 503 else "GRANT_REVOKED", status)
    fp.get_order_by_operation = unavailable
    graph = build_graph(GraphDeps(client=fp, now=lambda: T0, momo_provider=provider))
    state.update(stopped=True, status=TaskState.ORDERING, reconcile_started_at=(T0-timedelta(minutes=3)).isoformat(),
                 item=InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=T0))
    final = await graph.ainvoke(state)
    assert final["status"] == TaskState.ENDED and "ORDER_RESULT_UNKNOWN" in final["reasons"]
    assert final["last_payment_outcome"]["transaction_id"] == proof["transaction_id"]
    assert final["last_payment_outcome"]["status"] == "PAID" and not fp.order_requests


def test_no_audio_coverage_blocks_only_audio_dependent_evidence():
    from livedeal.graph import GraphDeps, gate_check
    from livedeal.models import Fact
    fp = FakePlatform()
    state = make_state(fp, make_task())
    deps = GraphDeps(client=fp, audio_mode="on", now=lambda:T0)
    assert gate_check(state, deps, T0) is None
    state["facts"] = [Fact(live_product_id=AF500_ID, attribute="capacity_liter", value=6,
                           source="seller_speech", status="verified", evidence_event_id="s", evidence_text="6 l", observed_at=T0)]
    assert gate_check(state, deps, T0) == "SPEECH_NOT_CAUGHT_UP"
    state["gate_since"] = (T0-timedelta(minutes=1)).isoformat()
    assert gate_check(state, deps, T0) == "AUDIO_NOT_CAUGHT_UP"


@pytest.mark.parametrize("bad", [
    {"key":"color","op":">","value":1}, {"key":"color","op":"in","value":"blue"},
    {"key":"power_w","op":"in","value":["15"]}, {"key":"power_w","op":"==","value":"powerful"},
])
def test_invalid_constraint_cannot_pass(bad):
    from livedeal.constraints import evaluate
    from livedeal.models import SpecConstraint
    fp = FakePlatform()
    task = make_task()
    task.hard.specs = [SpecConstraint.model_validate(bad)]
    item = fp.items[AF500_ID].model_copy(update={"attributes":{"color":"blue","power_w":15}})
    assert evaluate(task,item,[],None).specs[bad["key"]] == "UNKNOWN"


@pytest.mark.parametrize("wanted,actual", [("赤", "青"), ("S+", "S-"), ("02", "2")])
def test_distinct_catalog_choices_do_not_satisfy_hard_requirement(wanted, actual):
    from livedeal.constraints import evaluate
    from livedeal.models import SpecConstraint

    task = make_task()
    task.hard.specs = [SpecConstraint(key="size", op="==", value=wanted)]
    item = FakePlatform().items[AF500_ID].model_copy(update={"attributes": {"size": actual}})
    assert evaluate(task, item, [], None).specs["size"] == "FAIL"


def test_pending_question_id_binds_reply_to_its_product():
    from livedeal.policy import ProposedAction, guard, validate_dialogue_action
    from tests.test_goal_dialogue import setup_context

    _, state, public, _ = setup_context()
    space = guard(state, now=T0)
    reply = ProposedAction(type="answer_seller", question_id="turn/0", fact_ids=[public.fact_id])
    decision, rejection = validate_dialogue_action(space, reply, state, now=T0)
    assert rejection is None and decision.live_product_id == AF500_ID
    wrong = reply.model_copy(update={"live_product_id": "different"})
    assert validate_dialogue_action(space, wrong, state, now=T0)[1]
