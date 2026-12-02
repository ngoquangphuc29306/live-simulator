"""Tests for Phase 4 Task 4.2: Token-bucket LLM budget with P0 reserve and composer charging."""
from datetime import UTC, datetime

from livedeal.config import Settings
from livedeal.gateway import ASK_SELLER_PROMPT_ID, ToolGateway
from livedeal.graph import initial_state
from livedeal.llm import budget_allows, budget_refill, budget_spend, new_budget
from livedeal.models import ShoppingTask, WorldModel
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
AF500_ID = "a1000000-0000-4000-8000-000000000002"


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def test_p1_stops_at_reserve_but_p0_can_spend_it():
    b = new_budget(_settings(llm_budget_capacity=12, llm_budget_reserve_p0=10), now=T0)
    assert budget_allows(b, "P1")
    b = budget_spend(b, "P1")  # 11
    assert budget_allows(b, "P1")
    b = budget_spend(b, "P1")  # 10 == reserve_p0
    assert not budget_allows(b, "P1")
    assert budget_allows(b, "P0")

    for _ in range(10):
        assert budget_allows(b, "P0")
        b = budget_spend(b, "P0")
    assert b["tokens"] == 0.0
    assert not budget_allows(b, "P0")
    assert b["spent"] == {"P0": 10, "P1": 2}


def test_refill_counts_listening_time_only():
    b = new_budget(_settings(llm_budget_capacity=30, llm_budget_refill_per_min=6.0, llm_budget_reserve_p0=10), now=T0)
    b["tokens"] = 5.0
    # Idle time (listening_s = 0) refills nothing
    same = budget_refill(b, listening_s=0.0)
    assert same["tokens"] == 5.0
    # 30s of listening refills 3.0 tokens
    refilled = budget_refill(b, listening_s=30.0)
    assert refilled["tokens"] == 8.0
    # Capped at capacity
    capped = budget_refill(b, listening_s=600.0)
    assert capped["tokens"] == 30.0


def test_shadow_spending_never_touches_live_budget_or_llm_calls():
    live_b = new_budget(_settings(), now=T0)
    shadow_b = new_budget(_settings(), shadow=True, now=T0)
    live_before = dict(live_b)
    shadow_after = budget_spend(shadow_b, "P2")
    assert shadow_after["tokens"] == shadow_b["tokens"] - 1.0
    assert shadow_after["spent"]["P2"] == 1
    assert live_b == live_before


async def test_composer_call_is_charged():
    fp = FakePlatform(now=lambda: T0)
    fp.pin(AF500_ID)
    task = ShoppingTask.model_validate({
        "taskId": "task_bud",
        "liveId": fp.live.live_id,
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": 1_500_000, "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
    })
    st = initial_state(task)
    st["world"] = WorldModel(live=fp.live, cart=dict(fp.items), pinned=AF500_ID, live_status="live")
    st["llm_budget"] = new_budget(_settings(llm_budget_capacity=15, llm_budget_reserve_p0=10), now=T0)

    llm = FakeLlm({ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 dung tích bao nhiêu lít ạ?"}})
    gw = ToolGateway(fp, llm=llm, now=lambda: T0)
    res, patch = await gw.ask_seller(st, fp.items[AF500_ID], "capacity_liter", budget_cls="P1")
    assert res.status == "SUCCESS"
    assert patch["llm_calls"] == 1
    assert patch["turn_llm_calls"] == 1
    assert patch["llm_budget"]["tokens"] == 14.0
    assert patch["llm_budget"]["spent"]["P1"] == 1


async def test_out_of_budget_correction_falls_back_to_legacy_stale_rule():
    from datetime import timedelta
    from langgraph.checkpoint.memory import MemorySaver
    from livedeal.graph import GraphDeps, build_graph, make_serde
    from livedeal.models import Fact, InboxItem, SellerSpeech

    fp = FakePlatform(now=lambda: T0)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    task = ShoppingTask.model_validate({
        "taskId": "task_oob",
        "liveId": fp.live.live_id,
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": 1_500_000, "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
    })
    llm = FakeLlm()
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, now=lambda: T0 + timedelta(seconds=20), speech_needs_confirm=False, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(fp.live.live_id)

    st0 = initial_state(task)
    st0["facts"] = [
        Fact(
            live_product_id=AF500_ID,
            attribute="capacity_liter",
            value=5.5,
            source="seller_speech",
            evidence_event_id="s1",
            evidence_text="5,5 lít",
            observed_at=T0 + timedelta(seconds=5),
            status="verified",
        )
    ]
    # Exhaust budget completely (tokens = 0)
    st0["llm_budget"] = {"tokens": 0.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10, "spent": {"P0": 10, "P1": 20}}
    await graph.ainvoke({**st0, "item": InboxItem(kind="snapshot", payload=snap, received_at=T0)}, cfg)

    corr = SellerSpeech(
        speech_id="s2",
        text="à nhầm con này 4 lít thôi",
        started_at=T0 + timedelta(seconds=18),
        ended_at=T0 + timedelta(seconds=20),
        epoch="ep1",
        seq=2,
    )
    st1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=corr, received_at=T0 + timedelta(seconds=20))}, cfg)
    old_speech_facts = [f for f in st1["facts"] if f.source == "seller_speech"]
    new_verified = [f for f in st1["facts"] if f.status == "verified" and f.source == "seller_speech"]
    assert old_speech_facts and all(f.status == "stale" for f in old_speech_facts)
    assert not new_verified
    assert st1["card"] is None
