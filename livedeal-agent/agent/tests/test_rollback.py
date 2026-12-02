"""Phase 6 Task 6.3: Rollback drill from adaptive to legacy on a live checkpoint, and old-model serde compatibility."""
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Literal

from langgraph.checkpoint.memory import MemorySaver
from pydantic import Field

import livedeal.models as models_mod
from livedeal.context import PLAN_DIALOGUE_PROMPT_ID
from livedeal.gateway import ASK_SELLER_PROMPT_ID
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import Fact, InboxItem, Question, SellerSpeech, ShoppingTask, TaskState, Wire
from livedeal.perception import UNDERSTAND_PROMPT_ID
from livedeal.runtime import Supervisor
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
K1_ID = "a1000000-0000-4000-8000-000000000001"


def _task(task_id: str = "t_rb", *, interactive: bool = False) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": LIVE_ID,
        "shopId": "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": 1_500_000,
            "specs": [
                {"key": "capacity_liter", "op": ">=", "value": 5},
                {"key": "warranty_months", "op": ">=", "value": 12},
            ],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
        "limits": {"maxQuestions": 3, "questionCooldownS": 30, "replyTimeoutS": 60, "confirmTimeoutS": 300},
        "interactiveMode": interactive,
    })


async def test_adaptive_checkpoint_resumes_in_legacy():
    """Runs adaptive to populate every new field (Question.kind, extended reply_deadline, DIALOGUE_RETRY timer,
    multi-turn fact s_a+s_b, blocked_actions, pending_approx with confirm_quote), stops, and resumes in legacy."""
    now_ref = [datetime.now(UTC) - timedelta(seconds=20)]
    fp = FakePlatform(now=lambda: now_ref[0])
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)

    saver = MemorySaver(serde=make_serde())
    task = _task("t_rb_live")

    # Phase 1: run in adaptive mode
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["warranty_months"], "intent": "clarify", "reason": "clarify warranty"},
        ],
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, cho mình hỏi chính xác Nồi AF-500 bảo hành mấy tháng ạ?"},
        UNDERSTAND_PROMPT_ID: [
            # Multi-turn capacity fact (s_a+s_b) -> verified 5.5L + planned wait (schedules DIALOGUE_RETRY!)
            {
                "acts": [
                    {"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "Năm lít rưỡi", "speech_ids": ["s_a", "s_b"]},
                    {"kind": "wait_request", "live_product_id": AF500_ID, "quote": "đợi chị xem bảo hành", "speech_ids": ["s_b"]},
                ],
                "next_action": {"type": "wait", "wait_s": 25, "reason": "wait seller"},
            },
        ],
    })
    sup_ad = Supervisor(checkpointer=saver, llm=llm, dialogue_mode="adaptive", now=lambda: now_ref[0])
    w_ad = await sup_ad.start(task, account_id="acc-rb", client=fp)
    await w_ad.wait_idle()
    assert len(fp.comments) == 1

    # Advance clock by 20s to wall clock now (well outside 3s pin_window from initial snapshot)
    now = datetime.now(UTC)
    now_ref[0] = now
    st_ad = await sup_ad.get_state(task.task_id)
    q_clar = st_ad["questions"][0]
    assert q_clar.kind == "clarify"
    s_a_entry = {
        "speech_id": "s_a",
        "epoch": "ep1",
        "seq": 1,
        "text": "Năm",
        "started_at": (now - timedelta(seconds=1)).isoformat(),
        "ended_at": (now - timedelta(milliseconds=400)).isoformat(),
        "pinned_live_product_id": AF500_ID,
        "gap": False,
        "understood_class": "P0",
    }
    await w_ad.graph.aupdate_state(
        w_ad.config,
        {
            "speech_log": [s_a_entry],
            "blocked_actions": {
                f"ask_seller:{K1_ID}:capacity_liter": {
                    "action_key": f"ask_seller:{K1_ID}:capacity_liter",
                    "source": "validator",
                    "status": "rejected",
                    "code": "NOT_IN_SPACE",
                    "retry": "on_change",
                    "retry_at": None,
                    "clears_on": ["space"],
                    "clears_snapshot": {"space": "old"},
                    "state": {},
                    "at": now.isoformat(),
                }
            },
            "pending_approx": [{
                "observation_id": "obs_rb",
                "live_product_id": AF500_ID,
                "attribute": "warranty_months",
                "value": 12,
                "quote": "tầm 12 tháng",
                "confirm_quote": "đúng rồi em",
                "speech_id": "s_0",
                "observed_at": (now - timedelta(seconds=5)).isoformat(),
            }],
        },
        as_node="act",
    )

    # Submit s_b -> creates multi-turn fact s_a+s_b, extends question reply_deadline, schedules dialogue timer!
    sp_b = SellerSpeech(
        speech_id="s_b",
        text="lít rưỡi, đợi chị xem bảo hành",
        started_at=now,
        ended_at=now + timedelta(milliseconds=500),
        epoch="ep1",
        seq=2,
    )
    await sup_ad.submit_speech(task.task_id, sp_b)
    await w_ad.wait_idle()
    st_mid = await sup_ad.get_state(task.task_id)
    assert any(f.evidence_event_id == "s_a+s_b" and f.value == 5.5 for f in st_mid["facts"])
    assert st_mid["questions"][0].extended is True
    assert st_mid["next_dialogue_at"] is not None
    assert "dialogue" in w_ad._timers

    # Shorten the extended reply_deadline to 250ms from now so we can verify legacy timer respects reply_deadline
    short_ext = datetime.now(UTC) + timedelta(milliseconds=250)
    short_q = st_mid["questions"][0].model_copy(update={"reply_deadline": short_ext})
    await w_ad.graph.aupdate_state(w_ad.config, {"questions": [short_q]}, as_node="act")
    await sup_ad.stop_all()

    comments_before_rollback = len(fp.comments)

    # Phase 2: Resume the EXACT SAME checkpoint in legacy mode!
    sup_leg = Supervisor(checkpointer=saver, llm=FakeLlm(), dialogue_mode="legacy", now=lambda: datetime.now(UTC))
    restored = await sup_leg.recover([(task, "acc-rb", fp)])
    assert len(restored) == 1
    w_leg = restored[0]
    await w_leg.wait_idle()

    # 1. DIALOGUE_RETRY timer must NOT exist in legacy mode
    assert "dialogue" not in w_leg._timers

    # 2. Multi-turn fact (s_a+s_b) is used by evaluate -> capacity_liter is PASS
    st_leg0 = await sup_leg.get_state(task.task_id)
    assert st_leg0["evaluations"][AF500_ID]["specs"]["capacity_liter"] == "PASS"

    # 3. Question times out at its extended reply_deadline (not the original 60s asked_at + reply_timeout_s)
    deadline_wait = asyncio.get_running_loop().time() + 1.5
    while asyncio.get_running_loop().time() < deadline_wait:
        st_leg = await sup_leg.get_state(task.task_id)
        if st_leg["questions"][0].status == "timeout":
            break
        await asyncio.sleep(0.03)
    st_leg = await sup_leg.get_state(task.task_id)
    assert st_leg["questions"][0].status == "timeout"

    # 4. No duplicate comment sent while cooldown active right after rollback
    assert len(fp.comments) == comments_before_rollback
    await sup_leg.stop_all()


async def test_stale_dialogue_retry_timer_in_inbox_is_a_noop_in_legacy():
    fp = FakePlatform(now=lambda: T0)
    fp.pin(AF500_ID)
    task = _task("t_stale_dial")
    traces: list[str] = []

    class Spy:
        async def log(self, task_id, node, reason_code, evidence, data, latency_ms):
            traces.append(reason_code)

    graph = build_graph(
        GraphDeps(client=fp, llm=FakeLlm(), trace=Spy(), now=lambda: T0, dialogue_mode="legacy"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=T0)}, cfg)
    comments_before = len(fp.comments)

    # A stale DIALOGUE_RETRY timer already sitting in inbox when switched to legacy is a safe no-op
    s1 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "DIALOGUE_RETRY"}, received_at=T0 + timedelta(seconds=1))},
        cfg,
    )
    assert "TIMER_DIALOGUE_RETRY" in traces
    assert len(fp.comments) == comments_before
    assert s1["questions"] == s0["questions"]


def test_checkpoint_written_by_new_code_loads_with_old_models(monkeypatch):
    """Full AgentState written by new code deserializes cleanly when livedeal.models is rolled back."""
    task = _task("t_old_models")
    st = initial_state(task)
    st["questions"] = [
        Question(
            question_id="q1",
            live_product_id=AF500_ID,
            attribute="capacity_liter",
            attributes=["capacity_liter"],
            text="Shop ơi mấy lít?",
            asked_at=T0,
            status="waiting",
            kind="reask_with_name",
            source_observation_id="obs_1",
            reply_deadline=T0 + timedelta(seconds=90),
            extended=True,
        )
    ]
    st["facts"] = [
        Fact(
            live_product_id=AF500_ID,
            attribute="capacity_liter",
            value=5.5,
            source="seller_speech",
            evidence_event_id="s_a+s_b",
            evidence_text="Năm lít rưỡi",
            observed_at=T0,
            status="verified",
        )
    ]
    st["speech_log"] = [{"speech_id": "s_a", "epoch": "ep1", "seq": 1, "text": "Năm", "gap": False}]
    st["blocked_actions"] = {"ask_seller:lp1:capacity_liter": {"code": "COOLDOWN", "retry": "transient"}}
    st["last_outcomes"] = [{"action_key": "ask_seller:lp1:capacity_liter", "status": "rejected"}]
    st["llm_budget"] = {"tokens": 20.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10}
    st["next_dialogue_at"] = (T0 + timedelta(seconds=20)).isoformat()

    blob = make_serde().dumps_typed(st)

    class OldQuestion(Wire):
        question_id: str
        live_product_id: str
        attribute: str
        attributes: list[str] = Field(default_factory=list)
        text: str
        comment_id: str | None = None
        asked_at: datetime
        status: Literal["waiting", "answered", "timeout"] = "waiting"

    class OldSellerSpeech(Wire):
        speech_id: str
        text: str
        started_at: datetime
        ended_at: datetime
        pinned_live_product_id: str | None = None

    monkeypatch.setattr(models_mod, "Question", OldQuestion)
    monkeypatch.setattr(models_mod, "SellerSpeech", OldSellerSpeech)

    loaded = make_serde().loads_typed(blob)
    assert isinstance(loaded["questions"][0], OldQuestion)
    assert loaded["questions"][0].question_id == "q1"
    assert loaded["facts"][0].evidence_event_id == "s_a+s_b"
    assert loaded["speech_log"][0]["speech_id"] == "s_a"
