"""Cases found by review of the evidence, recheck and rejoin fixes."""
import asyncio

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import InboxItem
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID, extract_seller_facts
from livedeal.platform_client import PlatformError
from tests.fakes import FakeLlm, FakePlatform
from tests.test_graph import AF500_ID, LIVE_ID, T0, MutableClock, make_task
from tests.test_perception import af500, make_speech


@pytest.mark.parametrize(
    "text, is_statement",
    [
        # denials
        ("nồi này đâu phải 5 lít", False),
        ("nồi này đâu có 5 lít", False),
        ("nồi này làm gì có 5 lít", False),
        ("nồi này chẳng có 5 lít", False),
        ("nồi này chưa được 5 lít", False),
        ("ai bảo 5 lít, 4 lít thôi", False),
        ("5 lít không phải nồi này", False),
        ("nồi này 5 lít đó là nói đùa thôi", False),
        # questions as speech-to-text writes them, without "?"
        ("nồi này 5 lít không chị", False),
        ("nồi này có phải 5 lít không", False),
        ("nồi này 5 lít à", False),
        ("nồi này 5 lít sao", False),
        ("dung tích 5 lít chưa chị", False),
        # hedges
        ("hình như 5 lít đó chị", False),
        ("chắc là 5 lít", False),
        ("em nghĩ là 5 lít", False),
        ("nồi này 5 lít thì phải", False),
        # another item, or an old one
        ("5 lít là mẫu kia nha, nồi này 4 lít", False),
        ("mẫu bên cạnh mới là 5 lít", False),
        ("trước đây là 5 lít giờ đổi 4 lít", False),
        # true answers that were being dropped
        ("bạn hỏi dung tích thì 5 lít nha", True),
        ("bạn hỏi là mấy lít dạ 5 lít nha", True),
        ("nồi này dung tích 5 lít hơn nữa có chống dính", True),
        ("nồi 5 lít không dính đáy", True),
        ("nồi 5 lít chiên đồ ăn không cần dầu", True),
    ],
)
async def test_realistic_livestream_sentences(text, is_statement):
    llm = FakeLlm({EXTRACT_FACTS_PROMPT_ID: {"facts": [
        {"attribute": "capacity_liter", "value": 5, "quote": "5 lít", "certainty": "exact"}]}})
    facts = await extract_seller_facts(llm, make_speech(text), af500(), speech_needs_confirm=False)
    assert bool(facts) is is_statement


async def test_a_failed_recheck_keeps_the_card_so_the_buyer_can_confirm_again():
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000})
    fp.pin(AF500_ID)
    task = make_task("t_recheck_error")
    graph = build_graph(GraphDeps(client=fp, now=clock), checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    st = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    card_id = st["card"].card_id

    def confirm():
        return {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())}

    read = fp.get_cart

    async def broken(live_id):
        raise PlatformError("NETWORK_ERROR", 0)

    fp.get_cart = broken
    st = await graph.ainvoke(confirm(), cfg)
    assert fp.order_requests == []
    assert st["card"] is not None and st["card"].card_id == card_id
    assert st["confirmed_order"] is None
    assert "RECHECK_ERROR:NETWORK_ERROR" in st["reasons"]

    fp.get_cart = read
    clock.advance(5)
    st = await graph.ainvoke(confirm(), cfg)
    assert len(fp.order_requests) == 1


def test_the_buyer_is_told_why_the_recheck_stopped_the_order():
    from livedeal.console_api import describe

    for code in ("CONSTRAINT_NO_LONGER_MET", "ITEM_REMOVED", "RECHECK_ERROR:NETWORK_ERROR"):
        assert describe("prepare_order", code, [], {}).startswith("Chưa đặt đơn: ")
        assert describe("act", code, [], {}) is None
    assert describe("prepare_order", "ORDER_PREPARED", [], {}) is None
