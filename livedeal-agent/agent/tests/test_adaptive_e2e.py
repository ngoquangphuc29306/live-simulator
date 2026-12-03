"""Phase 6 Task 6.1 (Build First minimal E2E): S01-S08 in adaptive mode + conversational live scenarios."""
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.context import PLAN_DIALOGUE_PROMPT_ID
from livedeal.gateway import ASK_SELLER_PROMPT_ID
from livedeal.graph import make_serde
from livedeal.models import SellerSpeech, ShoppingTask, TaskState
from livedeal.perception import UNDERSTAND_PROMPT_ID
from livedeal.runtime import Supervisor
from livedeal.scenario.agent_driver import RealAgentScenarioDriver
from livedeal.scenario.schema import load_scenarios
from tests.fakes import FakeLlm, FakePlatform

SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"
_SCENARIOS_BY_ID = {s.scenario_id: s for s in load_scenarios(SCENARIOS_DIR)}
T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"


class _Clock:
    def __init__(self, start: datetime = T0):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _task(task_id: str, *, interactive: bool = False, max_total: int = 1_500_000, max_questions: int = 3) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": LIVE_ID,
        "shopId": "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": max_total, "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
        "limits": {"maxQuestions": max_questions, "questionCooldownS": 30, "replyTimeoutS": 60, "confirmTimeoutS": 300},
        "interactiveMode": interactive,
    })


@pytest.mark.parametrize("scenario_id", ["S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08"])
async def test_yaml_scenarios_s01_to_s08_pass_in_adaptive_mode(scenario_id: str):
    driver = RealAgentScenarioDriver(llm_mode="fake", baseline=False, dialogue_mode="adaptive")
    res = await driver.run_scenario(_SCENARIOS_BY_ID[scenario_id])
    assert res.passed, f"{scenario_id} failed in adaptive mode: {res.notes}, violations={res.violations}"


async def test_initial_wrong_pin_triggers_shop_comment_even_when_planner_waits():
    clock = _Clock()
    platform = FakePlatform(now=clock)
    platform.pin(next(lp for lp in platform.items if lp != AF500_ID))
    llm = FakeLlm({PLAN_DIALOGUE_PROMPT_ID: {"type": "wait"}})
    supervisor = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, dialogue_mode="adaptive")
    task = _task("e2e_wrong_pin", interactive=True)
    task.product.target_live_product_id = AF500_ID
    try:
        worker = await supervisor.start(task, account_id="buyer", client=platform)
        await worker.wait_idle()
        state = await supervisor.get_state(task.task_id)
        assert len(platform.comments) == 1
        question = state["questions"][0]
        assert question.live_product_id == AF500_ID and "ghim" in question.text
        assert not platform.orders_by_op
    finally:
        await supervisor.stop_all()


async def test_e2e_wait_request_extends_deadline_and_accepts_late_reply():
    """Ask -> seller says 'đợi chị xem' (+30s extension) -> answers after 75s (>60s default, <90s extended) -> card."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
        UNDERSTAND_PROMPT_ID: [
            {"acts": [{"kind": "wait_request", "live_product_id": AF500_ID, "quote": "đợi chị xem", "speech_ids": ["s1"]}], "next_action": {"type": "wait", "wait_s": 30, "reason": "wait seller"}},
            {"acts": [{"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "5,5 lít", "speech_ids": ["s2"]}], "next_action": None},
        ],
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, speech_needs_confirm=False, dialogue_mode="adaptive")
    task = _task("e2e_wait_ext")
    w = await sup.start(task, account_id="acc-e1", client=fp)
    await w.wait_idle()
    assert len(fp.comments) == 1

    # Seller asks to wait at +15s -> extends deadline from +60s to +90s
    clock.advance(15)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s1", text="đợi chị xem lại hộp nha", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1))
    await w.wait_idle()
    st1 = await sup.get_state(task.task_id)
    assert st1["questions"][0].extended is True

    # Seller answers at +75s (within 90s extended deadline!) -> answered & card proposed
    clock.advance(60)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s2", text="con này 5,5 lít nha em", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=2))
    await w.wait_idle()
    st2 = await sup.get_state(task.task_id)
    assert st2["questions"][0].status == "answered"
    assert st2["card"] is not None and st2["status"] == TaskState.AWAITING_CONFIRMATION
    await sup.stop_all()


async def test_e2e_correction_after_exact_invalidates_card_no_order():
    """'5 lít' -> card -> 'à nhầm 4 lít' -> card invalidated, no order."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
        UNDERSTAND_PROMPT_ID: [
            {"acts": [{"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "5 lít", "speech_ids": ["s1"]}], "next_action": None},
            {"acts": [{"kind": "correction", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 4, "unit": "lít", "quote": "4 lít", "speech_ids": ["s2"]}], "next_action": None},
        ],
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, speech_needs_confirm=False, dialogue_mode="adaptive")
    task = _task("e2e_corr")
    w = await sup.start(task, account_id="acc-e2", client=fp)
    await w.wait_idle()

    clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s1", text="con này 5 lít nha", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1))
    await w.wait_idle()
    st1 = await sup.get_state(task.task_id)
    assert st1["card"] is not None

    clock.advance(5)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s2", text="à nhầm 4 lít thôi nha", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=2))
    await w.wait_idle()
    st2 = await sup.get_state(task.task_id)
    assert st2["card"] is None and fp.orders_by_op == {}
    assert "CARD_INVALIDATED" in st2["reasons"]
    await sup.stop_all()


async def test_e2e_approx_then_clarify_then_exact_creates_card():
    """'tầm 5 lít' -> clarify question (no number) -> '5 lít nha' -> card."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "listen first"},
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [{"kind": "approx", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "tầm 5 lít", "speech_ids": ["s1"]}],
                "next_action": {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "clarify", "reason": "ask exact capacity"},
            },
            {
                "acts": [{"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "5 lít nha", "speech_ids": ["s2"]}],
                "next_action": None,
            },
        ],
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, cho mình hỏi chính xác Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, speech_needs_confirm=False, dialogue_mode="adaptive")
    task = _task("e2e_clarify")
    w = await sup.start(task, account_id="acc-e3", client=fp)
    await w.wait_idle()

    clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s1", text="nồi này tầm 5 lít", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1))
    await w.wait_idle()
    st1 = await sup.get_state(task.task_id)
    assert st1["card"] is None and len(fp.comments) == 1
    assert st1["questions"][0].kind == "clarify"
    assert "5 lít" not in fp.comments[0]["text"]

    clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s2", text="5 lít nha em ơi", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=2))
    await w.wait_idle()
    st2 = await sup.get_state(task.task_id)
    assert st2["card"] is not None and st2["status"] == TaskState.AWAITING_CONFIRMATION
    await sup.stop_all()


async def test_e2e_two_chunk_split_utterance_and_disconnect_gap():
    """'Năm...' + 'lít rưỡi nha em' -> 5.5L card -> DISCONNECTED gap voids spoken evidence -> card invalidated."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "listen"},
        UNDERSTAND_PROMPT_ID: [
            {"acts": [], "next_action": {"type": "wait", "wait_s": 5, "reason": "partial utterance"}},
            {"acts": [{"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "Năm... lít rưỡi", "speech_ids": ["s1", "s2"]}], "next_action": None},
        ],
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, speech_needs_confirm=False, dialogue_mode="adaptive")
    task = _task("e2e_split_gap")
    w = await sup.start(task, account_id="acc-e4", client=fp)
    await w.wait_idle()

    t1 = clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s1", text="Năm...", started_at=t1, ended_at=t1 + timedelta(seconds=1), epoch="ep1", seq=1))
    await w.wait_idle()

    t2 = clock.advance(1.5)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s2", text="lít rưỡi nha em", started_at=t2, ended_at=t2 + timedelta(seconds=1), epoch="ep1", seq=2))
    await w.wait_idle()
    st_card = await sup.get_state(task.task_id)
    assert st_card["card"] is not None

    # Network disconnect gap after s2 voids spoken evidence -> card invalidated
    t_gap = clock.advance(5)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="g3", text="", started_at=t_gap, ended_at=t_gap + timedelta(seconds=4), epoch="ep1", seq=3, gap=True, gap_reason="DISCONNECTED"))
    await w.wait_idle()
    st_after = await sup.get_state(task.task_id)
    assert st_after["card"] is None
    assert all(f.status == "stale" for f in st_after["facts"] if f.source == "seller_speech")
    await sup.stop_all()


@pytest.mark.parametrize("new_transcript_pending", [False, True])
async def test_host_audio_partial_counter_question_to_authorized_comment(new_transcript_pending):
    from unittest.mock import Mock
    from livedeal.listener import AudioChunk, AudioProgress, Listener
    from livedeal.stt import FakeSpeechToText
    from tests.test_listener import FakeRoom, _pcm, no_sleep

    clock = _Clock()
    platform = FakePlatform(now=clock)
    platform.pin(AF500_ID)
    ask = {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"]}
    question = "Bên em có mấy người dùng vậy?"
    reply = {"type": "answer_seller", "live_product_id": AF500_ID}
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [ask, reply],
        UNDERSTAND_PROMPT_ID: [
            {"acts": [], "turn_state": "partial"},
            {"acts": [{"kind": "question_back"}], "seller_question": question, "addressee": "agent",
             "requested_buyer_info": "household_size", "referenced_product_ids": [AF500_ID],
             "next_action": {"type": "wait"}},
        ],
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, dialogue_mode="adaptive")
    task = _task("audio-counter", max_questions=1).model_copy(update={"shared_household_size": 4})
    worker = await sup.start(task, account_id="acc-audio", client=platform)
    try:
        await worker.wait_idle()
        assert len(platform.comments) == 1
        clock.advance(3)
        chunks = []
        for offset in (0, 1):
            at = clock() + timedelta(seconds=offset)
            chunks.extend([AudioChunk(_pcm(2000, 300), 16000, at),
                           AudioChunk(_pcm(0, 700), 16000, at + timedelta(milliseconds=300))])
        host = (await platform.get_media_token(task.live_id)).host_identity
        stop = asyncio.Event()
        heard = []
        async def receive(segment):
            heard.append(segment)
            clock.current = max(clock(), segment.ended_at)
            if len(heard) == 2:
                # The next utterance is still inside VAD; no newer transcript exists.
                worker._listener = Mock()
                worker._listener.progress.return_value = AudioProgress(
                    epoch=segment.epoch, listening=True, heard_until=clock(),
                    vad_open_since=clock(), pending={3: clock()} if new_transcript_pending else {}, emitted={}, gaps=0)
                assert worker.audio_pending({})
            await sup.submit_speech(task.task_id, segment)
            await worker.wait_idle()
            if len(heard) == 1:
                assert len(platform.comments) == 1
            else:
                stop.set()

        listener = Listener(platform, FakeSpeechToText(["Bên em có", "mấy người dùng vậy?"]), receive,
                            room_factory=lambda: FakeRoom({host: chunks}), now=clock, sleep=no_sleep)
        await asyncio.wait_for(listener.run(task.live_id, stop_event=stop), 5)
        if new_transcript_pending:
            assert len(platform.comments) == 1
            assert not (await sup.get_state(task.task_id)).get("last_seller_reply")
            return
        assert len(platform.comments) == 2
        assert "4 người" in platform.comments[-1]["text"] and "?" not in platform.comments[-1]["text"]
        state = await sup.get_state(task.task_id)
        assert state["speech_log"][-1]["turn_segments"] == [s.speech_id for s in heard]
        assert len(state["questions"]) == 1 and state["questions"][0].status == "waiting"
        assert state["last_seller_reply"]["speech_id"] == heard[-1].speech_id
        assert state["speech_log"][-1]["seller_question_speech_ids"] == [s.speech_id for s in heard]
        assert "answer_seller" in [c["user"] for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID][-1]
    finally:
        worker._listener = None
        await sup.stop_all()
