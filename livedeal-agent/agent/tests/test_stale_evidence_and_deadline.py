"""Words the agent could not analyse must not leave old evidence standing, and a deadline stops new orders."""
from datetime import timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.console_api import describe
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import InboxItem, SellerSpeech
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID
from tests.fakes import FakeLlm, FakePlatform
from tests.test_graph import AF500_ID, LIVE_ID, T0, MutableClock, make_task


async def started(task, clock, *, llm=None, attributes=None):
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"price": 1_300_000, **({"attributes": attributes} if attributes else {})})
    fp.pin(AF500_ID)
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, speech_needs_confirm=False),
                        checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    state = await graph.ainvoke(
        {**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    async def send(kind, payload):
        return await graph.ainvoke({"item": InboxItem(kind=kind, payload=payload, received_at=clock())}, cfg)

    return fp, state, send


def said(text, clock, speech_id):
    return SellerSpeech(speech_id=speech_id, text=text, started_at=clock(), ended_at=clock() + timedelta(seconds=1))


@pytest.mark.parametrize("later, still_trusted", [
    ("à nhầm, con này 4 lít thôi", False),
    ("không phải đâu nha", False),
    ("cảm ơn cả nhà đã ghé", True),
])
async def test_a_correction_the_model_budget_cannot_read_voids_the_old_evidence(later, still_trusted):
    clock = MutableClock(T0)
    llm = FakeLlm({EXTRACT_FACTS_PROMPT_ID: {"facts": [
        {"attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "5,5 lít", "certainty": "exact"}]}})
    task = make_task(f"t_budget_{still_trusted}_{len(later)}")
    task = task.model_copy(update={"limits": task.limits.model_copy(update={"max_llm_calls": 2})})
    fp, _, send = await started(task, clock, llm=llm)

    clock.advance(10)
    # one call went to wording the question to the seller, this one reads the answer: the budget is then spent
    state = await send("speech", said("con này 5,5 lít", clock, "s1"))
    assert state["card"] is not None
    card_id = state["card"].card_id

    clock.advance(10)
    state = await send("speech", said(later, clock, "s2"))
    assert (state["card"] is not None) is still_trusted

    clock.advance(5)
    await send("user", {"type": "USER_CONFIRMED", "card_id": card_id})
    assert len(fp.order_requests) == (1 if still_trusted else 0)


@pytest.mark.parametrize("close_mode", ["confirm_first", "auto_order"])
async def test_no_new_order_after_the_deadline(close_mode):
    clock = MutableClock(T0)
    task = make_task(f"t_late_{close_mode}", close_mode=close_mode, deadline_at=T0 + timedelta(seconds=60))
    if close_mode == "auto_order":
        clock.advance(120)
    fp, state, send = await started(task, clock, attributes={"capacity_liter": 5.5})
    if close_mode == "confirm_first":
        card_id = state["card"].card_id
        clock.advance(120)
        state = await send("user", {"type": "USER_CONFIRMED", "card_id": card_id})

    assert fp.order_requests == []
    assert state["stopped"] is True and state["card"] is None and state["pending_order"] is None
    assert "TASK_DEADLINE" in state["reasons"]


def test_the_buyer_is_told_the_deadline_stopped_the_order():
    assert describe("prepare_order", "TASK_DEADLINE", [], {}).startswith("Chưa đặt đơn: ")


def test_a_deadline_needs_a_timezone():
    from pydantic import ValidationError

    from livedeal.console_api import DraftBody
    from tests.test_console_api import draft

    with pytest.raises(ValidationError):
        DraftBody.model_validate(draft(deadline_at="2026-12-02T20:00:00"))
    assert DraftBody.model_validate(draft(deadline_at="2026-12-02T20:00:00+07:00")).deadline_at.tzinfo


async def test_the_timeline_says_the_deadline_stopped_it_not_the_buyer():
    clock = MutableClock(T0)
    task = make_task("t_trace", close_mode="auto_order", deadline_at=T0 + timedelta(seconds=60))
    clock.advance(120)
    rows = []

    class Trace:
        async def log(self, task_id, node, reason_code, evidence, data, started):
            rows.append((node, reason_code))

    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {"capacity_liter": 5.5}})
    fp.pin(AF500_ID)
    graph = build_graph(GraphDeps(client=fp, now=clock, trace=Trace()), checkpointer=MemorySaver(serde=make_serde()))
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())},
                        {"configurable": {"thread_id": task.task_id}})

    assert ("prepare_order", "TASK_DEADLINE") in rows
    assert ("act", "USER_REJECTED_STOP") not in rows
