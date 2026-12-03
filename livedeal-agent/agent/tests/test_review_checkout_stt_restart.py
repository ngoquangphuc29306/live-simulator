"""Regression tests (TDD) for the 3 LiveDeal review findings:
1. Dual-method checkout (COD default + MoMo demo), backend persistence, retry/timeout without double payment,
   and accurate dashboard accounting (unpaid COD vs paid MoMo, dedup by order/tx ID).
2. Per-task listen authorization & revocation isolation when sharing LiveAudioHub STT.
3. Recovery RESTART gap invalidation (including seq=0 in same epoch & before USER_CONFIRMED) blocking both COD & MoMo.
"""
from __future__ import annotations

import array
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from langgraph.checkpoint.memory import MemorySaver

from livedeal.chat_orchestrator import _fallback_intent, build_worker_state_message

from livedeal.config import Settings
from livedeal.console_api import create_app
from livedeal.console_runtime import LiveConsoleRuntime, adapt_state_for_console
from livedeal.gateway import ToolGateway
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.listener import AudioChunk
from livedeal.models import (
    CartItem,
    ConfirmCard,
    Fact,
    GrantInfo,
    HardConstraints,
    InboxItem,
    MediaToken,
    Offer,
    Permissions,
    ProductQuery,
    SellerSpeech,
    ShoppingTask,
    SpecConstraint,
    TaskState,
    WorldModel,
)
from livedeal.payment_demo import MoMoDemoPaymentProvider
from livedeal.platform_client import PlatformError
from livedeal.runtime import LiveAudioHub, Supervisor, TaskWorker
from livedeal.stt import FakeSpeechToText
from tests.fakes import FakePlatform
from tests.test_recommender_and_chat import InMemoryTestDatabase

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
SHOP_ID = "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
K1_ID = "a1000000-0000-4000-8000-000000000001"


def _pcm(amp: int, ms: int = 300) -> bytes:
    return array.array("h", [amp] * int(16000 * ms / 1000)).tobytes()


class MutableClock:
    def __init__(self, start: datetime = T0):
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> datetime:
        self.t = self.t + timedelta(seconds=seconds)
        return self.t


def _make_task(task_id: str, *, with_spec: bool = False) -> ShoppingTask:
    specs = [SpecConstraint(key="capacity_liter", op=">=", value=5)] if with_spec else []
    return ShoppingTask(
        task_id=task_id,
        live_id=LIVE_ID,
        shop_id=SHOP_ID,
        product=ProductQuery(query="nồi chiên không dầu", category="noi_chien_khong_dau", target_live_product_id=AF500_ID),
        hard=HardConstraints(max_total_vnd=1_650_000, specs=specs),
        quantity=1,
        close_mode="confirm_first",
        permissions=Permissions(ask_seller=True, add_to_cart=True, place_order=True),
    )


def _prepare_platform_with_af500(clock: MutableClock, *, allowed_methods: set[str] | None = None) -> FakePlatform:
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {"capacity_liter": 5.5}, "is_pinned": True}
    )
    fp.allowed_payment_methods = set(allowed_methods or {"COD", "MoMo"})
    return fp


# ============================================================================
# 1. CHECKOUT: COD vs MoMo (demo), retry without double payment, card blocking
# ============================================================================


async def test_cod_checkout_persists_cod_unpaid_and_single_order():
    """Acceptance #1: COD succeeds, backend saves COD, 1 order code, paymentStatus is Pending (unpaid)."""
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    momo = MoMoDemoPaymentProvider(now=clock)
    task = _make_task("t_cod_ok")
    graph = build_graph(
        GraphDeps(
            client=fp,
            now=clock,
            allowed_payment_methods={"COD", "MoMo"},
            momo_provider=momo,
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    st = await graph.ainvoke(
        {**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())},
        cfg,
    )
    assert st["status"] == TaskState.AWAITING_CONFIRMATION
    card = st["card"]
    assert card is not None

    # Default (omitted payment_method) AND explicit COD both place COD with unpaid status
    st = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card.card_id}, received_at=clock())},
        cfg,
    )
    assert st["status"] == TaskState.ORDERED
    assert len(fp.order_requests) == 1
    assert fp.order_requests[0]["payment_method"] == "COD"
    assert st["order"]["paymentMethod"] == "COD"
    assert st["order"]["paymentStatus"] == "Pending"
    assert st["order"]["paymentTransactionId"] is None
    assert momo.charge_count == 0

    # Duplicate confirm must NOT place a second order
    st_dup = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card.card_id, "payment_method": "COD"}, received_at=clock())},
        cfg,
    )
    assert st_dup["status"] == TaskState.ORDERED
    assert len(fp.order_requests) == 1

    # Worker state message clearly indicates COD unpaid ("Thanh toán khi nhận hàng")
    view = adapt_state_for_console(st)
    msg = build_worker_state_message({"taskId": task.task_id}, view)
    assert msg is not None
    assert "Thanh toán khi nhận hàng" in msg["text"]
    assert msg["cards"][0]["paymentMethod"] == "COD"
    assert msg["cards"][0]["paymentStatus"] == "Pending"


async def test_momo_demo_checkout_success_persists_momo_and_tx_id():
    """Acceptance #2: MoMo demo succeeds -> backend stores MoMo, Paid status, demo tx id, single order."""
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    momo = MoMoDemoPaymentProvider(now=clock, auto_outcome="pending")
    task = _make_task("t_momo_ok")
    graph = build_graph(
        GraphDeps(
            client=fp,
            now=clock,
            allowed_payment_methods={"COD", "MoMo"},
            momo_provider=momo,
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    st = await graph.ainvoke(
        {**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())},
        cfg,
    )
    card = st["card"]
    assert card is not None

    # Step 1: buyer confirms with MoMo -> enters PENDING demo payment, NO order created yet!
    st = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_CONFIRMED", "card_id": card.card_id, "payment_method": "MoMo"},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert st["status"] == TaskState.ORDERING
    assert st["order"] is None
    assert len(fp.order_requests) == 0
    pending = st["pending_order"]
    assert pending is not None
    assert pending["payment_method"] == "MoMo"
    assert pending["card_id"] == card.card_id
    assert pending["payment"]["status"] == "PENDING"
    assert pending["payment"]["is_demo"] is True

    # Step 2: backend demo sandbox confirms PAID -> creates exactly 1 MoMo order
    op_id = pending["operation_id"]
    paid = await momo.complete(op_id, "paid")
    st = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_PAYMENT_RESULT", "operation_id": op_id, "payment": paid},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert st["status"] == TaskState.ORDERED
    assert len(fp.order_requests) == 1
    assert fp.order_requests[0]["payment_method"] == "MoMo"
    assert fp.order_requests[0]["payment_transaction_id"] == paid["transaction_id"]
    assert st["order"]["paymentMethod"] == "MoMo"
    assert st["order"]["paymentStatus"] == "Paid"
    assert st["order"]["paymentTransactionId"] == paid["transaction_id"]
    assert momo.charge_count == 1

    view = adapt_state_for_console(st)
    msg = build_worker_state_message({"taskId": task.task_id}, view)
    assert msg is not None
    assert "Thanh toán MoMo thành công" in msg["text"]
    assert "mô phỏng" not in msg["text"].lower()
    assert "(demo)" not in msg["text"].lower()
    assert msg["cards"][0]["paymentMethod"] == "MoMo"
    assert msg["cards"][0]["paymentStatus"] == "Paid"
    assert msg["cards"][0]["paymentTransactionId"] == paid["transaction_id"]


@pytest.mark.parametrize("outcome", ["cancelled", "failed", "expired"])
async def test_momo_demo_cancelled_failed_or_expired_does_not_create_order(outcome: str):
    """Acceptance #3a: MoMo cancelled / failed / expired never creates an order or reports success."""
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    momo = MoMoDemoPaymentProvider(now=clock, auto_outcome="pending")
    task = _make_task(f"t_momo_{outcome}")
    graph = build_graph(
        GraphDeps(
            client=fp,
            now=clock,
            allowed_payment_methods={"COD", "MoMo"},
            momo_provider=momo,
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    st = await graph.ainvoke(
        {**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())},
        cfg,
    )
    card = st["card"]

    st = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_CONFIRMED", "card_id": card.card_id, "payment_method": "MoMo"},
                received_at=clock(),
            )
        },
        cfg,
    )
    op_id = st["pending_order"]["operation_id"]
    res = await momo.complete(op_id, outcome)
    st = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_PAYMENT_RESULT", "operation_id": op_id, "payment": res},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert st["order"] is None
    assert st["pending_order"] is None
    assert len(fp.order_requests) == 0
    assert momo.charge_count == 0
    assert st["last_payment_outcome"]["status"] == outcome.upper()
    assert st["order_attempt"] == 2  # safe to retry fresh with a new attempt


async def test_momo_paid_then_order_timeout_reconciles_without_second_payment():
    """Acceptance #3b: MoMo payment succeeds, then create-order response times out ->
    state separates PAID payment vs pending order, and retry creates/reconciles 1 order with ONLY 1 payment."""
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    # Case A: timeout BEFORE server committed order -> retry resends place_order WITHOUT second MoMo charge
    fp.order_side_effects.append(PlatformError("NETWORK_ERROR", 0))
    momo = MoMoDemoPaymentProvider(now=clock, auto_outcome="paid")
    task = _make_task("t_momo_timeout_resend")
    graph = build_graph(
        GraphDeps(
            client=fp,
            now=clock,
            allowed_payment_methods={"COD", "MoMo"},
            momo_provider=momo,
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    st = await graph.ainvoke(
        {**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())},
        cfg,
    )
    card = st["card"]

    st = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_CONFIRMED", "card_id": card.card_id, "payment_method": "MoMo"},
                received_at=clock(),
            )
        },
        cfg,
    )
    # Payment succeeded, order still pending!
    assert st["status"] == TaskState.ORDERING
    assert st["order"] is None
    assert st["pending_order"]["payment"]["status"] == "PAID"
    tx_id = st["pending_order"]["payment"]["transaction_id"]
    assert tx_id is not None
    assert momo.charge_count == 1
    assert len(fp.order_requests) == 1

    view_mid = adapt_state_for_console(st)
    assert view_mid["pending_order"]["payment"]["status"] == "PAID"
    assert view_mid["status"] == "ORDERING"

    # Retry reconciles via GET /orders/by-operation (404) -> resends exact request, ZERO second payment!
    st2 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=clock.advance(5))},
        cfg,
    )
    assert st2["status"] == TaskState.ORDERED
    assert st2["order"] is not None
    assert st2["order"]["paymentMethod"] == "MoMo"
    assert st2["order"]["paymentStatus"] == "Paid"
    assert st2["order"]["paymentTransactionId"] == tx_id
    assert momo.charge_count == 1  # CRITICAL: NEVER charged twice!
    assert len(fp.order_requests) == 2
    assert fp.order_requests[0]["operation_id"] == fp.order_requests[1]["operation_id"]
    assert fp.order_requests[0]["payment_method"] == fp.order_requests[1]["payment_method"] == "MoMo"
    assert len(fp.orders_by_op) == 1

    # Case B: CREATE_THEN_NETWORK_ERROR (server DID create order before timeout) -> reconcile finds it!
    fp2 = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    fp2.order_side_effects.append("CREATE_THEN_NETWORK_ERROR")
    momo2 = MoMoDemoPaymentProvider(now=clock, auto_outcome="paid")
    task2 = _make_task("t_momo_timeout_committed")
    graph2 = build_graph(
        GraphDeps(client=fp2, now=clock, allowed_payment_methods={"COD", "MoMo"}, momo_provider=momo2),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg2 = {"configurable": {"thread_id": task2.task_id}}
    st_b = await graph2.ainvoke(
        {**initial_state(task2), "item": InboxItem(kind="snapshot", payload=await fp2.get_snapshot(LIVE_ID), received_at=clock())},
        cfg2,
    )
    st_b = await graph2.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_CONFIRMED", "card_id": st_b["card"].card_id, "payment_method": "MoMo"},
                received_at=clock(),
            )
        },
        cfg2,
    )
    assert st_b["status"] == TaskState.ORDERING
    assert st_b["pending_order"]["payment"]["status"] == "PAID"
    assert momo2.charge_count == 1

    st_b2 = await graph2.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=clock.advance(5))},
        cfg2,
    )
    assert st_b2["status"] == TaskState.ORDERED
    assert st_b2["order"]["paymentMethod"] == "MoMo"
    assert st_b2["order"]["paymentStatus"] == "Paid"
    assert momo2.charge_count == 1
    assert len(fp2.order_requests) == 1  # reconciled directly without resending!


@pytest.mark.parametrize("method", ["COD", "MoMo"])
@pytest.mark.parametrize("failure_case", ["expired", "price_changed", "retracted"])
async def test_stale_expired_or_retracted_card_blocks_both_cod_and_momo(method: str, failure_case: str):
    """Acceptance #4: Expired card, price changed, or seller retraction blocks BOTH COD and MoMo before payment/order."""
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    if failure_case == "retracted":
        # Remove catalog capacity so card depends on seller_speech fact
        fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"attributes": {}})
    momo = MoMoDemoPaymentProvider(now=clock, auto_outcome="paid")
    task = _make_task(f"t_blk_{method}_{failure_case}", with_spec=(failure_case == "retracted"))
    graph = build_graph(
        GraphDeps(client=fp, now=clock, allowed_payment_methods={"COD", "MoMo"}, momo_provider=momo),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    st0 = initial_state(task)
    if failure_case == "retracted":
        st0["facts"] = [
            Fact(
                live_product_id=AF500_ID,
                attribute="capacity_liter",
                value=5.5,
                source="seller_speech",
                evidence_event_id="s_init",
                evidence_text="5,5 lít",
                observed_at=clock(),
                status="verified",
            )
        ]

    st = await graph.ainvoke({**st0, "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    card = st["card"]
    assert card is not None

    if failure_case == "expired":
        clock.advance(400)  # past 300s confirm_timeout_s
    elif failure_case == "price_changed":
        fp.update_item(AF500_ID, price=1_450_000)
    elif failure_case == "retracted":
        # Seller retracts/corrects spec via unread speech (LLM=None triggers conservative fallback)
        retract = SellerSpeech(
            speech_id="s_retract",
            text="nhầm rồi, mẫu này chỉ có 3 lít thôi nhé",
            started_at=clock.advance(2),
            ended_at=clock.advance(2),
            pinned_live_product_id=AF500_ID,
        )
        await graph.ainvoke({"item": InboxItem(kind="speech", payload=retract, received_at=clock())}, cfg)

    st_after = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_CONFIRMED", "card_id": card.card_id, "payment_method": method},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert st_after["order"] is None
    assert st_after["pending_order"] is None
    assert len(fp.order_requests) == 0
    assert momo.charge_count == 0


async def test_grant_without_momo_rejects_momo_checkout():
    """If grant only allows COD, confirming with MoMo must be blocked with PAYMENT_NOT_ALLOWED (no charge, no order)."""
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD"})
    momo = MoMoDemoPaymentProvider(now=clock, auto_outcome="paid")
    task = _make_task("t_momo_disallowed")
    graph = build_graph(
        GraphDeps(client=fp, now=clock, allowed_payment_methods={"COD"}, momo_provider=momo),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    st = await graph.ainvoke(
        {**initial_state(task), "item": InboxItem(kind="snapshot", payload=await fp.get_snapshot(LIVE_ID), received_at=clock())},
        cfg,
    )
    st2 = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_CONFIRMED", "card_id": st["card"].card_id, "payment_method": "MoMo"},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert st2["order"] is None
    assert st2["pending_order"] is None
    assert momo.charge_count == 0
    assert len(fp.order_requests) == 0
    assert "PAYMENT_NOT_ALLOWED" in (st2.get("reasons") or [])


# ============================================================================
# 2. SHARED STT: Per-task authorization before first transcript & isolated revocation
# ============================================================================


async def test_shared_stt_verifies_every_subscriber_and_isolates_revocation():
    """Acceptance #5a:
    - Unauthorized task joining an ALREADY-ACTIVE shared room MUST NOT receive any transcript.
    - When one authorized task's grant expires/revokes mid-stream, delivery stops ONLY for that task;
      the other authorized task continues receiving transcripts on the SAME shared STT stream.
    """
    clock = MutableClock(T0)
    fp1 = FakePlatform(now=clock)
    fp2_revoked = FakePlatform(now=clock)
    fp2_revoked.revoked = True
    fp3 = FakePlatform(now=clock)

    chunk_q: asyncio.Queue[AudioChunk | None] = asyncio.Queue()
    room_creations = 0
    host_identities: list[str] = []

    class _SharedRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            nonlocal room_creations
            room_creations += 1
            host_identities.append(token_info.host_identity)
            while True:
                ch = await chunk_q.get()
                if ch is None:
                    return
                yield AudioChunk(
                    pcm=ch.pcm,
                    sample_rate=ch.sample_rate,
                    timestamp=ch.timestamp,
                    participant_identity=token_info.host_identity,
                )

        async def close(self):
            pass

    stt1 = FakeSpeechToText(["câu số một 5,5 lít", "câu số hai bảo hành 24 tháng"])
    hub = LiveAudioHub(now=clock)
    got_1: list[SellerSpeech] = []
    got_2: list[SellerSpeech] = []
    got_3: list[SellerSpeech] = []
    status_2: list[str] = []
    status_1: list[str] = []

    async def _c1(sp: SellerSpeech):
        got_1.append(sp)

    async def _c2(sp: SellerSpeech):
        got_2.append(sp)

    async def _c3(sp: SellerSpeech):
        got_3.append(sp)

    # Task 1 (authorized) starts the shared room
    await hub.subscribe(
        live_id=LIVE_ID,
        task_id="t_auth_1",
        client=fp1,
        stt=stt1,
        room_factory=_SharedRoom,
        on_speech=_c1,
        on_status=status_1.append,
        prompt_provider=lambda: None,
        trace=None,
        listen_started_at=clock(),
        max_listen_minutes=60,
        segment_queue_max=8,
        stt_timeout_s=10.0,
    )
    # Wait for room to connect
    for _ in range(50):
        if room_creations >= 1:
            break
        await asyncio.sleep(0.01)
    assert room_creations == 1
    assert fp1.media_token_calls == 1

    # Task 2 (REVOKED grant) attempts to join existing room -> MUST be denied before first transcript!
    await hub.subscribe(
        live_id=LIVE_ID,
        task_id="t_auth_2_revoked",
        client=fp2_revoked,
        stt=FakeSpeechToText(["should never be called"]),
        room_factory=_SharedRoom,
        on_speech=_c2,
        on_status=status_2.append,
        prompt_provider=lambda: None,
        trace=None,
        listen_started_at=clock(),
        max_listen_minutes=60,
        segment_queue_max=8,
        stt_timeout_s=10.0,
    )
    assert "stopped" in status_2

    # Task 3 (authorized) joins the SAME shared room -> MUST verify its own media token too!
    await hub.subscribe(
        live_id=LIVE_ID,
        task_id="t_auth_3",
        client=fp3,
        stt=FakeSpeechToText(["should share stt1"]),
        room_factory=_SharedRoom,
        on_speech=_c3,
        on_status=lambda _s: None,
        prompt_provider=lambda: None,
        trace=None,
        listen_started_at=clock(),
        max_listen_minutes=60,
        segment_queue_max=8,
        stt_timeout_s=10.0,
    )
    assert fp3.media_token_calls == 1
    assert room_creations == 1  # STILL 1 room!

    # Emit utterance 1 -> Task 1 & Task 3 receive it; Task 2 (revoked) gets ZERO!
    await chunk_q.put(AudioChunk(pcm=_pcm(3000, 300), sample_rate=16000, timestamp=clock.advance(1)))
    await chunk_q.put(AudioChunk(pcm=_pcm(0, 700), sample_rate=16000, timestamp=clock.advance(1)))
    for _ in range(100):
        if got_1 and got_3:
            break
        await asyncio.sleep(0.01)

    assert len(got_1) == 1 and got_1[0].text == "câu số một 5,5 lít"
    assert len(got_3) == 1 and got_3[0].text == "câu số một 5,5 lít"
    assert got_2 == []  # Unauthorized task got NOTHING!
    assert len(stt1.calls) == 1  # Single shared STT call!

    # Now Task 1's media token expires AND its grant is revoked, while Task 3 stays valid!
    fp1.revoked = True
    clock.advance(11 * 60)  # past 10-minute media token TTL!

    # Emit utterance 2 -> Task 1 MUST NOT receive it; Task 3 MUST still receive it on SAME shared STT!
    await chunk_q.put(AudioChunk(pcm=_pcm(3000, 300), sample_rate=16000, timestamp=clock.advance(1)))
    await chunk_q.put(AudioChunk(pcm=_pcm(0, 700), sample_rate=16000, timestamp=clock.advance(1)))
    for _ in range(100):
        if len(got_3) >= 2:
            break
        await asyncio.sleep(0.01)

    assert len(got_1) == 1  # Task 1 stopped receiving after grant revoked/expired!
    assert "stopped" in status_1
    assert len(got_3) == 2 and got_3[1].text == "câu số hai bảo hành 24 tháng"
    assert room_creations == 1  # Same shared room kept running!
    assert len(stt1.calls) == 2  # Still 1 STT call per utterance!

    await chunk_q.put(None)
    await hub.stop_all()


# ============================================================================
# 3. RECOVERY AFTER GAP: RESTART (seq=0 in same epoch) invalidates old card for COD & MoMo
# ============================================================================


@pytest.mark.parametrize("method", ["COD", "MoMo"])
async def test_restart_rejoining_shared_room_applies_seq0_restart_gap_and_blocks_old_card(method: str):
    """Acceptance #5b:
    When Task 1 recovers and rejoins a room where Task 2 is STILL listening (same epoch, applied seq > 0):
    - The RESTART gap MUST NOT be dropped by dedup even with seq=0.
    - Spoken evidence from before the outage and the old ConfirmCard MUST be invalidated BEFORE
      any USER_CONFIRMED (COD or MoMo) can create an order or trigger payment!
    """
    from livedeal.payment_demo import MoMoDemoPaymentProvider

    clock = MutableClock(T0)
    fp1 = FakePlatform(now=clock)
    fp1.vouchers.clear()
    fp1.items[AF500_ID] = fp1.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {}, "is_pinned": True}
    )
    fp1.allowed_payment_methods = {"COD", "MoMo"}

    fp2 = FakePlatform(now=clock)
    fp2.vouchers.clear()
    fp2.items[AF500_ID] = fp2.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {}, "is_pinned": True}
    )

    saver = MemorySaver(serde=make_serde())
    momo = MoMoDemoPaymentProvider(now=clock, auto_outcome="paid")
    sup = Supervisor(checkpointer=saver, speech_needs_confirm=False, now=clock)

    chunk_q: asyncio.Queue[AudioChunk | None] = asyncio.Queue()

    class _KeepAliveRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            while True:
                ch = await chunk_q.get()
                if ch is None:
                    return
                yield AudioChunk(
                    pcm=ch.pcm,
                    sample_rate=ch.sample_rate,
                    timestamp=ch.timestamp,
                    participant_identity=token_info.host_identity,
                )

        async def close(self):
            pass

    # Start Task 2 so the shared LiveAudioHub channel stays alive across Task 1's crash/recovery!
    t2 = _make_task(f"t_keep_{method}", with_spec=True)
    await sup.start(
        t2,
        account_id="acc-keep",
        client=fp2,
        stt=FakeSpeechToText([]),
        room_factory=_KeepAliveRoom,
    )
    # Wait for shared channel to be up and know its epoch
    for _ in range(50):
        ch = sup._audio_hub._channels.get(LIVE_ID)
        if ch and ch.listener is not None:
            break
        await asyncio.sleep(0.01)
    ch = sup._audio_hub._channels[LIVE_ID]
    assert ch is not None and ch.listener is not None
    shared_epoch = ch.listener.epoch

    # Seed Task 1's checkpoint as if it previously heard seq=2 in the SAME shared_epoch and built a speech-backed card!
    t1 = _make_task(f"t_rec_{method}", with_spec=True)
    snap = await fp1.get_snapshot(LIVE_ID)
    quote = await fp1.quote(LIVE_ID, [{"liveProductId": AF500_ID, "quantity": 1}])
    old_card = ConfirmCard(
        card_id="card_old_before_outage",
        live_product_id=AF500_ID,
        offer=Offer(quote=quote, voucher_code=None),
        total=quote.total,
        expires_at=clock() + timedelta(minutes=5),
        evidence=["seller_speech:capacity_liter=5.5 (5,5 lít)"],
    )
    seed_world = WorldModel(
        live=snap.live,
        cart={i.live_product_id: i for i in snap.items},
        pinned=AF500_ID,
        live_status="live",
    )
    seed_state = {
        **initial_state(t1),
        "world": seed_world,
        "sse_cursor": snap.cursor,
        "status": TaskState.AWAITING_CONFIRMATION,
        "listen_started_at": clock(),
        "speech_applied": {"epoch": shared_epoch, "seq": 2, "ended_at": clock().isoformat()},
        "seen_speech": [f"{shared_epoch}:1", f"{shared_epoch}:2"],
        "facts": [
            Fact(
                live_product_id=AF500_ID,
                attribute="capacity_liter",
                value=5.5,
                source="seller_speech",
                evidence_event_id="s_2",
                evidence_text="5,5 lít",
                observed_at=clock(),
                status="verified",
            )
        ],
        "card": old_card,
    }
    seed_graph = build_graph(GraphDeps(client=fp1, now=clock), checkpointer=saver)
    await seed_graph.aupdate_state({"configurable": {"thread_id": t1.task_id}}, seed_state, as_node="act")

    # Advance time (outage gap) and recover Task 1 while Task 2 STILL holds the SAME shared_epoch!
    clock.advance(20)
    w1 = await sup.start(
        t1,
        account_id="acc-rec",
        client=fp1,
        stt=FakeSpeechToText([]),
        room_factory=_KeepAliveRoom,
        allowed_payment_methods={"COD", "MoMo"},
        momo_provider=momo,
    )
    await asyncio.wait_for(w1._started.wait(), timeout=2.0)

    # Buyer immediately clicks confirm on the OLD card (either COD or MoMo)!
    saved = await sup.submit_user_action(
        t1.task_id,
        {"type": "USER_CONFIRMED", "card_id": old_card.card_id, "payment_method": method},
    )
    await asyncio.wait_for(saved, timeout=3.0)
    await w1.wait_idle(timeout=3.0)

    s1 = await sup.get_state(t1.task_id)
    assert s1 is not None
    # Spoken fact MUST be stale, old card MUST be cleared, ZERO order & ZERO MoMo payment!
    speech_facts = [f for f in (s1.get("facts") or []) if f.source == "seller_speech"]
    assert speech_facts and all(f.status == "stale" for f in speech_facts)
    assert s1.get("card") is None
    assert s1.get("order") is None
    assert s1.get("pending_order") is None
    assert len(fp1.order_requests) == 0
    assert momo.charge_count == 0

    await chunk_q.put(None)
    await sup.stop_all()


async def test_graph_direct_seq0_restart_gap_is_not_dropped_as_duplicate_speech():
    """Unit regression: in graph.perceive, a RESTART gap with seq=0 in the same epoch as speech_applied(seq=3)
    must NEVER be skipped as DUPLICATE_SPEECH."""
    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"attributes": {}})
    task = _make_task("t_seq0_direct", with_spec=True)
    graph = build_graph(GraphDeps(client=fp, now=clock, speech_needs_confirm=False), checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    st0 = initial_state(task)
    st0["speech_applied"] = {"epoch": "ep_shared", "seq": 3, "ended_at": clock().isoformat()}
    st0["seen_speech"] = ["ep_shared:1", "ep_shared:2", "ep_shared:3"]
    st0["facts"] = [
        Fact(
            live_product_id=AF500_ID,
            attribute="capacity_liter",
            value=5.5,
            source="seller_speech",
            evidence_event_id="s_3",
            evidence_text="5,5 lít",
            observed_at=clock(),
            status="verified",
        )
    ]
    st = await graph.ainvoke({**st0, "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert st["card"] is not None

    gap = SellerSpeech(
        speech_id="g_restart_1",
        text="",
        started_at=clock(),
        ended_at=clock.advance(15),
        epoch="ep_shared",
        seq=0,
        gap=True,
        gap_reason="RESTART",
    )
    st2 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=gap, received_at=clock())}, cfg)
    assert st2.get("skip_turn") is False
    assert all(f.status == "stale" for f in st2["facts"] if f.source == "seller_speech")
    assert st2["card"] is None
    # speech_applied seq must not regress below 3
    assert st2["speech_applied"]["seq"] == 3


# ============================================================================
# 4. FULL CONSOLE / CHAT API ENTRY-POINT REGRESSION (Widget -> Chat API -> Runtime -> Platform)
# ============================================================================


async def _connect_app_client(app, *, code: str = "ok") -> str:
    from urllib.parse import parse_qs, urlparse

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://agent.test") as c:
        start = await c.get("/api/connect/start?mode=popup")
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        cb = await c.get("/api/connect/callback", params={"code": code, "state": state})
        assert cb.status_code == 200
        marker = '"sessionToken": "'
        idx = cb.text.index(marker) + len(marker)
        return cb.text[idx : cb.text.index('"', idx)]


from tests.test_console_api import db as payment_database


async def test_widget_api_entrypoint_cod_and_momo_demo_end_to_end_and_reload(payment_database):
    """End-to-end through the real FastAPI /api/v1/* entry points used by widget.js:
    - Verifies supportedPaymentMethods mirrors grant limits.
    - Exercises COD checkout -> Pending/unpaid order.
    - Exercises MoMo demo checkout -> PENDING -> complete(paid) -> Paid order with tx id, and reload consistency.
    """
    clock = MutableClock(T0)
    db = payment_database

    fp_cod = _prepare_platform_with_af500(clock, allowed_methods={"COD"})
    fp_momo = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    clients = {"gt-cod": fp_cod, "gt-momo": fp_momo}

    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
    )
    runtime = LiveConsoleRuntime(
        settings,
        db,
        checkpointer=MemorySaver(serde=make_serde()),
        platform_factory=lambda tok: clients[tok],
        stt_factory=lambda: None,
        now=clock,
    )

    async def exchange(code: str) -> GrantInfo:
        if code == "cod-only":
            return GrantInfo(
                grant_token="gt-cod",
                account_id="buyer-cod",
                scopes=["live.read", "live.comment", "cart.write", "order"],
                limits={"maxOrderTotalVnd": 2_000_000, "allowedPaymentMethods": ["COD"]},
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )
        return GrantInfo(
            grant_token="gt-momo",
            account_id="buyer-momo",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000, "allowedPaymentMethods": ["COD", "MoMo"]},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda tok: clients[tok])

    # ---- Account 1: COD-only grant ----
    tok_cod = await _connect_app_client(app, code="cod-only")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {tok_cod}", "Content-Type": "application/json"},
    ) as c1:
        st_cod = (await c1.get("/api/v1/auth/status")).json()
        assert st_cod["connected"] is True
        assert st_cod["supportedPaymentMethods"] == ["COD"]

        sess = (await c1.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE_ID}})).json()
        sid = sess["sessionId"]
        await c1.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {
                "type": "select_product",
                "payload": {
                    "liveId": LIVE_ID, "shopId": SHOP_ID, "liveProductId": AF500_ID,
                    "name": "Nồi chiên không dầu AF-500", "price": 1_300_000,
                },
            }
        })
        await c1.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "start_hunt", "payload": {"permissions": {"placeOrder": True, "addToCart": True}}}})
        # Wait until confirm card is ready
        card_id = None
        tid_cod = None
        for _ in range(80):
            act = (await c1.get("/api/v1/tasks/active")).json()["activeTask"]
            if act and act.get("card"):
                card_id = act["card"]["card_id"]
                tid_cod = act["taskId"]
                break
            await asyncio.sleep(0.02)
        assert card_id is not None and tid_cod is not None

        # Attempting MoMo on COD-only grant MUST be refused!
        bad_resp = (await c1.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "confirm_card", "payload": {"taskId": tid_cod, "cardId": card_id, "paymentMethod": "MoMo"}}
        })).json()
        assert len(fp_cod.order_requests) == 0
        assert any("COD" in (m.get("text") or "") or "không" in (m.get("text") or "").lower() for m in bad_resp["messages"])

        # Confirm with COD -> backend stores COD, unpaid Pending
        ok_resp = (await c1.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "confirm_card", "payload": {"taskId": tid_cod, "cardId": card_id, "paymentMethod": "COD"}}
        })).json()
        assert len(fp_cod.order_requests) == 1
        assert fp_cod.order_requests[0]["payment_method"] == "COD"
        order_cards = [c for m in ok_resp["messages"] for c in (m.get("cards") or []) if c.get("type") == "order_card"]
        assert len(order_cards) == 1
        assert order_cards[0]["paymentMethod"] == "COD"
        assert order_cards[0]["paymentStatus"] == "Pending"

    # ---- Account 2: COD + MoMo (demo) grant ----
    tok_momo = await _connect_app_client(app, code="momo-enabled")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {tok_momo}", "Content-Type": "application/json"},
    ) as c2:
        st_momo = (await c2.get("/api/v1/auth/status")).json()
        assert st_momo["supportedPaymentMethods"] == ["COD", "MoMo"]

        sess2 = (await c2.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE_ID}})).json()
        sid2 = sess2["sessionId"]
        await c2.post(f"/api/v1/chat/sessions/{sid2}/messages", json={
            "action": {
                "type": "select_product",
                "payload": {
                    "liveId": LIVE_ID, "shopId": SHOP_ID, "liveProductId": AF500_ID,
                    "name": "Nồi chiên không dầu AF-500", "price": 1_300_000,
                },
            }
        })
        await c2.post(f"/api/v1/chat/sessions/{sid2}/messages", json={"action": {"type": "start_hunt", "payload": {"permissions": {"placeOrder": True, "addToCart": True}}}})
        card_id2 = None
        tid_momo = None
        for _ in range(80):
            act2 = (await c2.get("/api/v1/tasks/active")).json()["activeTask"]
            if act2 and act2.get("card"):
                card_id2 = act2["card"]["card_id"]
                tid_momo = act2["taskId"]
                break
            await asyncio.sleep(0.02)
        assert card_id2 is not None and tid_momo is not None

        # Step 1: confirm with MoMo -> enters PENDING demo payment, 0 orders yet
        momo_start = (await c2.post(f"/api/v1/chat/sessions/{sid2}/messages", json={
            "action": {"type": "confirm_card", "payload": {"taskId": tid_momo, "cardId": card_id2, "paymentMethod": "MoMo"}}
        })).json()
        assert len(fp_momo.order_requests) == 0
        pending_order = (momo_start.get("activeTask") or {}).get("pending_order")
        assert pending_order is not None
        assert pending_order["payment_method"] == "MoMo"
        assert pending_order["payment"]["status"] == "PENDING"
        op_id = pending_order["operation_id"]

        # Step 2: complete MoMo demo payment via dedicated endpoint -> creates 1 MoMo Paid order
        paid_resp = await c2.post(
            f"/api/v1/tasks/{tid_momo}/payment/momo-demo",
            json={"operationId": op_id, "outcome": "paid", "sessionId": sid2},
        )
        assert paid_resp.status_code == 200
        paid_data = paid_resp.json()
        assert len(fp_momo.order_requests) == 1
        assert fp_momo.order_requests[0]["payment_method"] == "MoMo"
        assert paid_data["order"]["payment_method"] == "MoMo"
        assert paid_data["order"]["payment_status"] == "Paid"
        assert paid_data["order"]["payment_transaction_id"]

        # Reload session -> still shows persisted order & MoMo Paid status (no duplicate!)
        reloaded = (await c2.post("/api/v1/chat/sessions", json={"sessionId": sid2})).json()
        reloaded_orders = [c for m in reloaded["messages"] for c in (m.get("cards") or []) if c.get("type") == "order_card"]
        assert len(reloaded_orders) == 1
        assert reloaded_orders[0]["paymentMethod"] == "MoMo"
        assert reloaded_orders[0]["paymentStatus"] == "Paid"
        assert reloaded_orders[0]["paymentTransactionId"] == paid_data["order"]["payment_transaction_id"]

    await runtime.shutdown()
    await db.close()


async def test_cancel_order_checks_existence_blocks_repeat_cancel_and_updates_persisted_card():
    """Regression for cancel_order bug:
    - First cancel succeeds, marks order Cancelled, removes cancel_order action from persisted card, returns orderUpdate.
    - Second cancel on the SAME order MUST NOT call platform cancel_order again or falsely report cancel success again.
    - Cancelling a non-existent order (404) MUST clearly say the order does not exist and remove cancel button.
    - Cancelling an order already cancelled externally on platform MUST detect Cancelled via GET /orders/{id}.
    - Reloading the session MUST show status=Cancelled and NO cancel_order action button!
    """
    clock = MutableClock(T0)
    db = InMemoryTestDatabase()
    await db.init()

    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    cancel_calls: list[str] = []
    orig_cancel = fp.cancel_order

    async def tracked_cancel(order_id: str, idem_key: str, reason: str = "") -> dict[str, Any]:
        cancel_calls.append(order_id)
        return await orig_cancel(order_id, idem_key, reason=reason)

    fp.cancel_order = tracked_cancel  # type: ignore[method-assign]

    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
    )
    runtime = LiveConsoleRuntime(
        settings,
        db,
        checkpointer=MemorySaver(serde=make_serde()),
        platform_factory=lambda _tok: fp,
        stt_factory=lambda: None,
        now=clock,
    )

    async def exchange(_code: str) -> GrantInfo:
        return GrantInfo(
            grant_token="gt-cancel",
            account_id="buyer-cancel",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000, "allowedPaymentMethods": ["COD", "MoMo"]},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda _tok: fp)
    tok = await _connect_app_client(app, code="cancel")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        cookies={"session": tok},
    ) as c:
        sess = (await c.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE_ID}})).json()
        sid = sess["sessionId"]
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {
                "type": "select_product",
                "payload": {
                    "liveId": LIVE_ID, "shopId": SHOP_ID, "liveProductId": AF500_ID,
                    "name": "Nồi chiên không dầu AF-500", "price": 1_300_000,
                },
            }
        })
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "start_hunt", "payload": {"permissions": {"placeOrder": True, "addToCart": True}}}})
        card_id = None
        tid = None
        for _ in range(80):
            act = (await c.get("/api/v1/tasks/active")).json()["activeTask"]
            if act and act.get("card"):
                card_id = act["card"]["card_id"]
                tid = act["taskId"]
                break
            await asyncio.sleep(0.02)
        assert card_id and tid

        # Place COD order
        ok_resp = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "confirm_card", "payload": {"taskId": tid, "cardId": card_id, "paymentMethod": "COD"}}
        })).json()
        order_card = [cd for m in ok_resp["messages"] for cd in (m.get("cards") or []) if cd.get("type") == "order_card"][0]
        oid = order_card["orderId"]
        assert oid

        # 1st cancel -> succeeds, calls platform cancel_order ONCE, returns orderUpdate
        c1 = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "cancel_order", "payload": {"taskId": tid, "orderId": oid}}
        })).json()
        assert len(cancel_calls) == 1
        assert c1.get("orderUpdate") == {"orderId": oid, "status": "Cancelled", "cancellable": False}
        assert "hoàn kho thành công" in c1["messages"][-1]["text"].lower()

        # 2nd cancel on SAME order -> MUST NOT call platform cancel_order again or falsely report success!
        c2 = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "cancel_order", "payload": {"taskId": tid, "orderId": oid}}
        })).json()
        assert len(cancel_calls) == 1  # NOT called a second time!
        assert c2.get("orderUpdate") == {"orderId": oid, "status": "Cancelled", "cancellable": False}
        assert "trước đó" in c2["messages"][-1]["text"].lower() or "đã được hủy" in c2["messages"][-1]["text"].lower() or "đã được huỷ" in c2["messages"][-1]["text"].lower()
        assert "hoàn kho thành công" not in c2["messages"][-1]["text"].lower()

        # Reload session -> persisted order_card MUST show Cancelled and MUST NOT have cancel_order action!
        reloaded = (await c.post("/api/v1/chat/sessions", json={"sessionId": sid})).json()
        order_msgs = [m for m in reloaded["messages"] if any(cd.get("type") == "order_card" and cd.get("orderId") == oid for cd in (m.get("cards") or []))]
        assert len(order_msgs) == 1
        assert order_msgs[0]["cards"][0]["status"] == "Cancelled"
        assert not any(a.get("actionType") == "cancel_order" for a in (order_msgs[0].get("actions") or []))

        # Non-existent order (404) -> MUST clearly report not found and NOT call platform cancel_order!
        ghost_id = "00000000-0000-4000-8000-000000009999"
        c_ghost = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "cancel_order", "payload": {"orderId": ghost_id}}
        })).json()
        assert len(cancel_calls) == 1  # NOT called for missing order!
        assert c_ghost.get("orderUpdate") == {"orderId": ghost_id, "status": "NotFound", "cancellable": False}
        assert "không" in c_ghost["messages"][-1]["text"].lower() and "tồn tại" in c_ghost["messages"][-1]["text"].lower()

        # Console API direct /cancel on already-cancelled task MUST return 409 ORDER_ALREADY_CANCELLED
        r_api = await c.post(f"/api/tasks/{tid}/orders/{oid}/cancel", json={})
        assert r_api.status_code == 409
        assert r_api.json()["code"] == "ORDER_ALREADY_CANCELLED"

        # External platform cancellation / shipped status detection on reload + cancel attempt:
        # Place a second order, then mark it Shipped on platform -> reload & cancel_order MUST refuse without calling POST /cancel!
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "start_hunt", "payload": {"permissions": {"placeOrder": True, "addToCart": True}}}})
        card_id2 = None
        tid2 = None
        for _ in range(80):
            act2 = (await c.get("/api/v1/tasks/active")).json()["activeTask"]
            if act2 and act2.get("card"):
                card_id2 = act2["card"]["card_id"]
                tid2 = act2["taskId"]
                break
            await asyncio.sleep(0.02)
        assert card_id2 and tid2
        ok2 = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "confirm_card", "payload": {"taskId": tid2, "cardId": card_id2, "paymentMethod": "COD"}}
        })).json()
        oid2 = [cd for m in ok2["messages"] for cd in (m.get("cards") or []) if cd.get("type") == "order_card"][0]["orderId"]
        # Mark Shipped directly on platform (outside Agent)
        fp.orders_by_id[oid2] = fp.orders_by_id[oid2].model_copy(update={"status": "Shipped"})
        # Direct Console API check on Shipped order -> 409 ORDER_NOT_CANCELLABLE
        r_api_shipped = await c.post(f"/api/tasks/{tid2}/orders/{oid2}/cancel", json={})
        assert r_api_shipped.status_code == 409
        assert r_api_shipped.json()["code"] == "ORDER_NOT_CANCELLABLE"
        # Direct Console API check on non-existent order -> 404 ORDER_NOT_FOUND
        r_api_ghost = await c.post(f"/api/tasks/{tid2}/orders/{ghost_id}/cancel", json={})
        assert r_api_ghost.status_code == 404
        assert r_api_ghost.json()["code"] == "ORDER_NOT_FOUND"
        # Chat cancel_order on Shipped order -> refuses cleanly without calling POST /cancel
        c_shipped = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "cancel_order", "payload": {"taskId": tid2, "orderId": oid2}}
        })).json()
        assert len(cancel_calls) == 1  # NEVER called cancel on Shipped order!
        assert c_shipped.get("orderUpdate") == {"orderId": oid2, "status": "Shipped", "cancellable": False}
        assert "shipped" in c_shipped["messages"][-1]["text"].lower()
        # Reloading session reflects Shipped and removes cancel button
        reloaded2 = (await c.post("/api/v1/chat/sessions", json={"sessionId": sid})).json()
        order_msgs2 = [m for m in reloaded2["messages"] if any(cd.get("type") == "order_card" and cd.get("orderId") == oid2 for cd in (m.get("cards") or []))]
        assert len(order_msgs2) == 1
        assert order_msgs2[0]["cards"][0]["status"] == "Shipped"
        assert not any(a.get("actionType") == "cancel_order" for a in (order_msgs2[0].get("actions") or []))

    await runtime.shutdown()
    await db.close()


async def test_momo_paid_after_pending_schedules_fast_retry_on_503_with_non_dict_error():
    """Regression: MoMo PENDING installs a 5-min expiry timer; when Paid hits transient 503 (even with non-dict error data),
    runtime MUST cancel the 5-min expiry timer and schedule fast order_retry so split-state order recovers immediately
    with 1 order and 1 payment."""
    clock = MutableClock(T0)
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    attempts = {"n": 0}
    orig_place = fp.place_order

    async def flaky_place(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            # Non-dict 3rd argument simulates malformed downstream error data
            raise PlatformError("SERVICE_UNAVAILABLE", 503, "temporary outage")  # type: ignore[arg-type]
        return await orig_place(*args, **kwargs)

    fp.place_order = flaky_place  # type: ignore[method-assign]

    task = _make_task("t_momo_timer_retry")
    momo = MoMoDemoPaymentProvider(now=clock)
    graph = build_graph(
        GraphDeps(
            client=fp,
            now=clock,
            speech_needs_confirm=False,
            allowed_payment_methods={"COD", "MoMo"},
            momo_provider=momo,
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    worker = TaskWorker(task, graph, fp, order_retry_s=0.05, now=clock)
    run_task = asyncio.create_task(worker.run())
    try:
        card_id = None
        for _ in range(100):
            st = worker._last_state
            if st and st.get("card"):
                card_id = st["card"].card_id
                break
            await asyncio.sleep(0.02)
        assert card_id

        # Confirm with MoMo -> PENDING -> schedules order_payment_expiry (NOT order_retry)
        ack1 = await worker.submit_user_action({"type": "USER_CONFIRMED", "card_id": card_id, "payment_method": "MoMo"})
        assert await asyncio.wait_for(ack1, timeout=3.0)
        st_pend = worker._last_state
        assert st_pend["status"] == TaskState.ORDERING
        assert "order_payment_expiry" in worker._timers
        assert "order_retry" not in worker._timers
        op_id = st_pend["pending_order"]["operation_id"]

        # Complete MoMo demo payment -> 1st place_order gets 503 -> fast order_retry recovers within <1s!
        pay = await momo.complete(op_id, "paid")
        ack2 = await worker.submit_user_action({"type": "USER_PAYMENT_RESULT", "operation_id": op_id, "payment": pay})
        assert await asyncio.wait_for(ack2, timeout=3.0)
        assert "order_payment_expiry" not in worker._timers
        assert "order_retry" in worker._timers

        final_st = await asyncio.wait_for(run_task, timeout=3.0)
        assert final_st["status"] == TaskState.ORDERED
        assert attempts["n"] == 2
        assert momo.charge_count == 1  # NEVER charged twice!
        assert len(fp.orders_by_op) == 1
        order = next(iter(fp.orders_by_op.values()))
        assert order.payment_method == "MoMo"
        assert order.payment_status == "Paid"
        assert order.payment_transaction_id is not None
    finally:
        if not run_task.done():
            run_task.cancel()
            await asyncio.gather(run_task, return_exceptions=True)


async def test_me_cart_and_me_orders_endpoints_sync_live_cart_and_cancel_state():
    """Verifies /api/v1/me/cart and /api/v1/me/orders return enriched live cart items and live-reconciled orders."""
    clock = MutableClock(T0)
    db = InMemoryTestDatabase()
    await db.init()

    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
    )
    runtime = LiveConsoleRuntime(
        settings,
        db,
        checkpointer=MemorySaver(serde=make_serde()),
        platform_factory=lambda _tok: fp,
        stt_factory=lambda: None,
        now=clock,
    )

    async def exchange(_code: str) -> GrantInfo:
        return GrantInfo(
            grant_token="gt-cart-orders",
            account_id="buyer-cart-orders",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000, "allowedPaymentMethods": ["COD", "MoMo"]},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda _tok: fp)
    tok = await _connect_app_client(app, code="cart-orders")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        cookies={"session": tok},
    ) as c:
        sess = (await c.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE_ID}})).json()
        sid = sess["sessionId"]

        # Select AF-500 & hunt -> Agent adds AF-500 to buyer's live cart when proposing card
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {
                "type": "select_product",
                "payload": {
                    "liveId": LIVE_ID, "shopId": SHOP_ID, "liveProductId": AF500_ID,
                    "name": "Nồi chiên không dầu AF-500", "price": 1_300_000,
                },
            }
        })
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "start_hunt", "payload": {"permissions": {"placeOrder": True, "addToCart": True}}}})
        card_id = None
        tid = None
        for _ in range(80):
            act = (await c.get("/api/v1/tasks/active")).json()["activeTask"]
            if act and act.get("card"):
                card_id = act["card"]["card_id"]
                tid = act["taskId"]
                break
            await asyncio.sleep(0.02)
        assert card_id and tid

        # 1) /api/v1/me/cart shows enriched AF-500 in live cart!
        cart_res = (await c.get(f"/api/v1/me/cart?liveId={LIVE_ID}")).json()
        assert cart_res["liveId"] == LIVE_ID
        assert cart_res["totalItems"] == 1
        assert cart_res["totalAmount"] == 1_300_000
        assert cart_res["items"][0]["liveProductId"] == AF500_ID
        assert "AF-500" in cart_res["items"][0]["name"]

        # 2) Confirm COD -> /api/v1/me/orders lists the placed order as cancellable Pending!
        ok = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "confirm_card", "payload": {"taskId": tid, "cardId": card_id, "paymentMethod": "COD"}}
        })).json()
        oid = [cd for m in ok["messages"] for cd in (m.get("cards") or []) if cd.get("type") == "order_card"][0]["orderId"]

        orders_before = (await c.get("/api/v1/me/orders")).json()["orders"]
        assert len(orders_before) == 1
        assert orders_before[0]["orderId"] == oid
        assert orders_before[0]["status"] == "Pending"
        assert orders_before[0]["cancellable"] is True
        assert orders_before[0]["paymentMethod"] == "COD"

        # 3) Cancel order -> /api/v1/me/orders IMMEDIATELY shows Cancelled & cancellable=False!
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "cancel_order", "payload": {"taskId": tid, "orderId": oid}}
        })
        orders_after = (await c.get("/api/v1/me/orders")).json()["orders"]
        assert len(orders_after) == 1
        assert orders_after[0]["status"] == "Cancelled"
        assert orders_after[0]["cancellable"] is False

    await runtime.shutdown()
    await db.close()


async def test_fallback_intent_never_confirms_or_accepts_approx_on_negation_or_free_text():
    """Audit P1 regression: fallback classifier MUST NEVER turn negated or free text into confirm_card/accept_approx."""
    awaiting = {"status": "AWAITING_CONFIRMATION", "card": {"card_id": "c1"}}
    for phrase in ("Tôi chưa xác nhận", "Đừng chốt đơn", "Không chốt", "chốt đi", "xác nhận"):
        assert _fallback_intent(phrase, active_state=awaiting).intent != "confirm_card", phrase
    assert _fallback_intent("Thôi không mua đâu", active_state=awaiting).intent == "reject_card"

    asking_approx = {
        "status": "ASKING_USER",
        "question_for_user": {"question_id": "q1", "reason_code": "CONFIRM_APPROX_FACT"},
    }
    for phrase in ("Tôi không đồng ý", "Chưa đồng ý", "ok đồng ý"):
        assert _fallback_intent(phrase, active_state=asking_approx).intent != "accept_approx", phrase
    assert _fallback_intent("Tôi không đồng ý", active_state=asking_approx).intent == "reask_approx"

    # End-to-end check with LLM unavailable (llm=None): sending "Tôi chưa xác nhận" / "Đừng chốt đơn" places 0 orders!
    clock = MutableClock(T0)
    db = InMemoryTestDatabase()
    await db.init()
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
    )
    runtime = LiveConsoleRuntime(
        settings,
        db,
        checkpointer=MemorySaver(serde=make_serde()),
        platform_factory=lambda _tok: fp,
        stt_factory=lambda: None,
        now=clock,
    )

    async def exchange(_code: str) -> GrantInfo:
        return GrantInfo(
            grant_token="gt-neg",
            account_id="buyer-neg",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000, "allowedPaymentMethods": ["COD", "MoMo"]},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda _tok: fp)
    tok = await _connect_app_client(app, code="neg")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        cookies={"session": tok},
    ) as c:
        sess = (await c.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE_ID}})).json()
        sid = sess["sessionId"]
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {
                "type": "select_product",
                "payload": {"liveId": LIVE_ID, "shopId": SHOP_ID, "liveProductId": AF500_ID, "name": "AF-500", "price": 1_300_000},
            }
        })
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "start_hunt", "payload": {}}})
        for _ in range(80):
            act = (await c.get("/api/v1/tasks/active")).json()["activeTask"]
            if act and act.get("card"):
                break
            await asyncio.sleep(0.02)

        for phrase in ("Tôi chưa xác nhận", "Đừng chốt đơn"):
            resp = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={"text": phrase})).json()
            assert len(fp.orders_by_op) == 0, f"Order placed on negated phrase: {phrase}"
            assert "bấm trực tiếp nút" in resp["messages"][-1]["text"].lower()

    await runtime.shutdown()
    await db.close()


async def test_start_hunt_blocks_unacknowledged_custom_notes_and_forces_confirm_first():
    """Audit P1 regression: unsupported mandatory customNotes MUST be warned & acknowledged before hunting,
    and MUST force confirm_first (never auto_order)."""
    clock = MutableClock(T0)
    db = InMemoryTestDatabase()
    await db.init()
    fp = _prepare_platform_with_af500(clock, allowed_methods={"COD", "MoMo"})
    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
    )
    runtime = LiveConsoleRuntime(
        settings,
        db,
        checkpointer=MemorySaver(serde=make_serde()),
        platform_factory=lambda _tok: fp,
        stt_factory=lambda: None,
        now=clock,
    )

    async def exchange(_code: str) -> GrantInfo:
        return GrantInfo(
            grant_token="gt-notes",
            account_id="buyer-notes",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000, "allowedPaymentMethods": ["COD", "MoMo"]},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda _tok: fp)
    tok = await _connect_app_client(app, code="notes")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        cookies={"session": tok},
    ) as c:
        sess = (await c.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE_ID}})).json()
        sid = sess["sessionId"]
        # Seed a draft with unsupported customNotes + auto_order directly via DB session
        from livedeal.db import ChatSession as _CS
        async with db.session.begin() as s:
            cs = await s.get(_CS, sid)
            cs.draft = {
                "liveId": LIVE_ID,
                "shopId": SHOP_ID,
                "targetLiveProductId": AF500_ID,
                "targetProductName": "AF-500",
                "maxTotalVnd": 1_500_000,
                "closeMode": "auto_order",
                "customNotes": ["chỉ mua nếu là cotton 100%"],
            }

        # 1st start_hunt -> MUST block & warn explicitly about unsupported condition!
        r1 = (await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "start_hunt", "payload": {}}})).json()
        assert (await c.get("/api/v1/tasks/active")).json()["activeTask"] is None
        last_msg = r1["messages"][-1]
        assert "cotton 100%" in last_msg["text"].lower()
        ack_actions = [a for a in (last_msg.get("actions") or []) if (a.get("payload") or {}).get("acknowledgeCustomNotes")]
        assert len(ack_actions) == 1

        # 2nd start_hunt WITH acknowledgeCustomNotes=True -> starts task, forced to confirm_first (0 auto orders!)
        await c.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "start_hunt", "payload": {"acknowledgeCustomNotes": True}}
        })
        act = None
        for _ in range(80):
            act = (await c.get("/api/v1/tasks/active")).json()["activeTask"]
            if act and act.get("card"):
                break
            await asyncio.sleep(0.02)
        assert act is not None and act.get("card") is not None
        assert len(fp.orders_by_op) == 0  # Forced confirm_first, NEVER auto-ordered!

    await runtime.shutdown()
    await db.close()


@pytest.mark.parametrize("payment_status", [None, "Pending", "Failed", "Paid", "Refunded"])
def test_order_card_requires_explicit_momo_payment_status(payment_status):
    order = {"order_id": "receipt", "total": 70000, "payment_method": "MoMo"}
    if payment_status:
        order["payment_status"] = payment_status
    message = build_worker_state_message({"taskId": "task"}, {"status": "ORDERED", "order": order})
    assert message["cards"][0]["paymentStatus"] == payment_status
    assert ("Thanh toán MoMo thành công" in message["text"]) == (payment_status == "Paid")
