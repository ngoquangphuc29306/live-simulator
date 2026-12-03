"""Cross-branch integration tests: P1 Console API (B8) + P3 Agent Core (B2b-B7) + P2 Scenario Runner (B9)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet
from langgraph.checkpoint.memory import MemorySaver

from livedeal.config import Settings
from livedeal.console_api import create_app
from livedeal.console_runtime import LiveConsoleRuntime, adapt_state_for_console
from livedeal.db import Grant, Task, Trace
from livedeal.gateway import ASK_SELLER_PROMPT_ID
from livedeal.graph import initial_state, make_serde
from livedeal.llm import PARSE_REQUEST_PROMPT_ID
from livedeal.models import GrantInfo, ShoppingTask, TaskState, Voucher
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID
from livedeal.scenario.runner import DryRunScenarioDriver, evaluate_live_outcome
from livedeal.scenario.schema import load_scenarios
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"


class _MutableClock:
    def __init__(self, start: datetime = T0):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class _InMemorySession:
    """Minimal async SQLAlchemy-like session backing Grant, Task, and Trace for Postgres-free E2E tests."""

    def __init__(self, store: _InMemoryDb):
        self._store = store

    def add(self, obj: Any) -> None:
        if isinstance(obj, Grant):
            self._store.grants[obj.id] = obj
        elif isinstance(obj, Task):
            if obj.created_at is None:
                obj.created_at = datetime.now(UTC)
            self._store.tasks[obj.task_id] = obj
        elif isinstance(obj, Trace):
            self._store._trace_seq += 1
            obj.id = self._store._trace_seq
            self._store.traces.append(obj)

    async def flush(self) -> None:
        return None

    async def get(self, model: type, pk: str) -> Any:
        if model is Grant:
            return self._store.grants.get(pk)
        if model is Task:
            return self._store.tasks.get(pk)
        return None

    async def execute(self, stmt: Any) -> Any:
        sql = str(stmt)
        if "UPDATE tasks" in sql:
            return None
        # Handles select(Task, Grant.account_id).join(...) and select(Task, Grant).join(...)
        rows: list[Any] = []
        not_running = {"DRAFT", "ORDERED", "CANCELLED", "ENDED"}
        for t in self._store.tasks.values():
            if t.status in not_running:
                continue
            g = self._store.grants.get(t.grant_id)
            if g is None:
                continue
            if "grants.account_id" in sql and "grants.token_enc" not in sql:
                rows.append((t, g.account_id))
            else:
                rows.append((t, g))
        return _Result(rows)

    async def scalars(self, stmt: Any) -> _Result:
        sql = str(stmt)
        compiled = stmt.compile()
        params = compiled.params
        if "FROM trace" in sql:
            tid = next((v for k, v in params.items() if "task_id" in k), None)
            after_id = next((v for k, v in params.items() if k.startswith("id_")), 0)
            rows = [r for r in self._store.traces if (tid is None or r.task_id == tid) and r.id > after_id]
            return _Result(rows)
        if "FROM tasks" in sql:
            gid = next((v for k, v in params.items() if "grant_id" in k), None)
            rows = [t for t in self._store.tasks.values() if gid is None or t.grant_id == gid]
            rows.sort(key=lambda t: t.created_at or datetime.min.replace(tzinfo=UTC), reverse=True)
            return _Result(rows)
        return _Result([])


class _Result:
    def __init__(self, rows: list[Any]):
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _SessionFactory:
    def __init__(self, store: _InMemoryDb):
        self._store = store

    @asynccontextmanager
    async def __call__(self):
        yield _InMemorySession(self._store)

    @asynccontextmanager
    async def begin(self):
        yield _InMemorySession(self._store)


class _InMemoryDb:
    def __init__(self) -> None:
        self.grants: dict[str, Grant] = {}
        self.tasks: dict[str, Task] = {}
        self.traces: list[Trace] = []
        self._trace_seq = 0
        self.session = _SessionFactory(self)

    async def init(self) -> None:
        return None

    async def close(self) -> None:
        return None


async def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        await asyncio.sleep(0.01)


async def test_console_api_and_live_runtime_end_to_end_demo_flow():
    """Full vertical slice through P1 Console API -> LiveConsoleRuntime -> P3 LangGraph -> FakePlatform -> Cancel."""
    clock = _MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    # Keep FakePlatform open across per-request client.aclose() calls
    fp.aclose = lambda: asyncio.sleep(0)

    llm = FakeLlm({
        PARSE_REQUEST_PROMPT_ID: {
            "product_query": "nồi chiên không dầu",
            "category": "noi_chien_khong_dau",
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
            "soft": [],
            "clarifications": [],
        },
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 dung tích bao nhiêu lít ạ?"},
        EXTRACT_FACTS_PROMPT_ID: {
            "facts": [{
                "attribute": "capacity_liter",
                "value": 5.5,
                "unit": "lít",
                "quote": "con này năm phẩy năm lít nha",
                "certainty": "exact",
            }]
        },
    })

    db = _InMemoryDb()
    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        platform_base_url="https://shop.test",
        agent_public_url="https://agent.test",
        dialogue_mode="legacy",  # This fixture supplies the legacy extraction prompt.
        speech_needs_confirm=False,
        allow_speech_injection=True,
    )
    runtime = LiveConsoleRuntime(
        settings,
        db,
        llm=llm,
        checkpointer=MemorySaver(serde=make_serde()),
        platform_factory=lambda _token: fp,
        stt_factory=lambda: None,
        now=clock,
    )

    async def fake_exchange(code: str) -> GrantInfo:
        return GrantInfo(
            grant_token=f"gt-{code}",
            account_id="acc-buyer-1",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000, "maxOrdersPerDay": 5, "allowedPaymentMethods": ["COD"], "maxCommentsPerLivePerMinute": 2},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(
        settings,
        db,
        runtime,
        exchange=fake_exchange,
        platform=lambda _token: fp,
    )

    await runtime.startup()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://agent.test") as client:
            # 1. OAuth connect flow
            start = await client.get("/api/connect/start")
            assert start.status_code == 303
            state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
            cb = await client.get("/api/connect/callback", params={"code": "ok-code", "state": state})
            assert cb.status_code == 303

            me = await client.get("/api/me")
            assert me.status_code == 200
            assert me.json()["accountId"] == "acc-buyer-1"

            # 2. Create draft task via Console API (uses P3 llm.parse_request)
            draft_resp = await client.post("/api/tasks/draft", json={
                "text": "nồi chiên không dầu ít nhất 5 lít",
                "live_url": f"https://shop.test/live/{LIVE_ID}",
                "quantity": 1,
                "max_total_vnd": 1_500_000,
                "close_mode": "confirm_first",
                "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True, "claimVoucher": False},
            })
            assert draft_resp.status_code == 200, draft_resp.text
            task_id = draft_resp.json()["task"]["taskId"]

            # 3. Start task
            start_resp = await client.post(f"/api/tasks/{task_id}/start", json={})
            assert start_resp.status_code == 202
            worker = runtime._supervisor._workers[task_id]
            await worker.wait_idle()

            # 4. Seller pins AF-500 -> Agent posts AI question
            clock.advance(10)
            fp.pin(AF500_ID)
            await _wait_until(lambda: len(fp.comments) == 1)
            await worker.wait_idle()

            # 5. Inject seller speech via Console API (B9 live endpoint!)
            clock.advance(10)
            speech_resp = await client.post(
                f"/api/tasks/{task_id}/seller-speech",
                json={"text": "con này năm phẩy năm lít nha", "occurredAt": clock().isoformat()},
            )
            assert speech_resp.status_code == 202
            await worker.wait_idle()

            # Still over budget (1.61M > 1.5M) -> no card yet
            detail1 = (await client.get(f"/api/tasks/{task_id}")).json()
            assert "card" not in detail1
            assert detail1["candidate"] == "Nồi chiên không dầu AF-500"

            # 6. Seller launches LIVE200K -> card proposed at 1.41M!
            clock.advance(5)
            fp.start_voucher(Voucher(
                voucher_id="d1000000-0000-4000-8000-000000000001",
                code="LIVE200K",
                type="FixedAmount",
                value=200_000,
                max_value=None,
                min_order_amount=1_000_000,
                starts_at=clock() - timedelta(seconds=5),
                ends_at=clock() + timedelta(minutes=30),
                remaining=20,
                livestream_id=LIVE_ID,
            ))
            await _wait_until(lambda: len(fp.my_cart) == 1)
            await worker.wait_idle()

            detail2 = (await client.get(f"/api/tasks/{task_id}")).json()
            assert detail2["status"] == "AWAITING_CONFIRMATION"
            assert detail2["card"]["total"] == 1_410_000
            assert detail2["card"]["voucher_applied"] == "LIVE200K"
            card_id = detail2["card"]["card_id"]

            # 7. Trace endpoint (used by B9 LiveScenarioDriver) & live evaluator check!
            trace_resp = await client.get(f"/api/tasks/{task_id}/trace")
            assert trace_resp.status_code == 200
            trace_rows = trace_resp.json()["trace"]
            assert len(trace_rows) > 0
            s02 = next(s for s in load_scenarios(SCENARIOS_DIR) if s.scenario_id == "S02")
            live_outcome = evaluate_live_outcome(s02, detail2, trace_rows)
            assert live_outcome.final_state == "AWAITING_CONFIRMATION"
            assert live_outcome.passed, live_outcome.notes

            # 8. Confirm card -> ORDERED
            confirm_resp = await client.post(f"/api/tasks/{task_id}/confirm", json={"card_id": card_id})
            assert confirm_resp.status_code == 202
            await runtime._supervisor.wait(task_id)

            detail3 = (await client.get(f"/api/tasks/{task_id}")).json()
            assert detail3["status"] == "ORDERED"
            assert detail3["order"]["total"] == 1_410_000
            order_id = detail3["order"]["order_id"]

            # 9. Cancel order via Console API -> CANCELLED
            cancel_resp = await client.post(f"/api/tasks/{task_id}/orders/{order_id}/cancel", json={"reason": "đổi ý"})
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == "Cancelled"
    finally:
        await runtime.shutdown()


async def test_b9_dry_run_s01_to_s08_and_baseline_pass_with_p3_models():
    """Confirms P2's B9 scenario runner S01-S08 works cleanly against P3's B2b Fact/Quote models."""
    scenarios = load_scenarios(SCENARIOS_DIR)
    assert len(scenarios) == 8

    driver = DryRunScenarioDriver(llm_mode="fake")
    results = [await driver.run_scenario(s) for s in scenarios]
    assert all(r.passed for r in results), [(r.scenario_id, r.final_state, r.notes) for r in results]
    assert all(not r.violations for r in results)

    baseline = DryRunScenarioDriver(llm_mode="fake", baseline=True)
    s02 = next(s for s in scenarios if s.scenario_id == "S02")
    s02_base = await baseline.run_scenario(s02)
    assert s02_base.passed is False


def test_adapt_state_for_console_handles_asking_user():
    task = ShoppingTask.model_validate({
        "taskId": "t_ask",
        "liveId": LIVE_ID,
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": 1_500_000, "specs": []},
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": False, "addToCart": True, "placeOrder": True},
    })
    raw = initial_state(task)
    raw["status"] = TaskState.ASKING_USER
    raw["user_question"] = {"question_id": "uq_1", "reason_code": "NEED_PERMISSION_ASK_SELLER", "data": {"permission": "ask_seller"}}
    view = adapt_state_for_console(raw)
    assert view["status"] == "ASKING_USER"
    assert view["question_for_user"]["question_id"] == "uq_1"
    assert view["question_for_user"]["permission"] == "ask_seller"
