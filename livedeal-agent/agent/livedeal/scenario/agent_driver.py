"""In-process scenario driver executing the REAL LangGraph Agent (Supervisor + build_graph) on YAML scenarios.

Supports both deterministic FakeLlm (`llm_mode="fake"`) and real OpenAI (`llm_mode="real"`, gpt-5.4-mini),
plus `baseline=True` (no listening, no asking), recording real trace latencies and quote call counts.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver

from livedeal.config import Settings
from livedeal.context import PLAN_DIALOGUE_PROMPT_ID
from livedeal.gateway import ASK_SELLER_PROMPT_ID
from livedeal.graph import make_serde
from livedeal.llm import LlmGateway, make_chat_model
from livedeal.models import (
    CartItem,
    Event,
    HardConstraints,
    Live,
    ProductQuery,
    Quote,
    QuoteLine,
    SellerSpeech,
    ShoppingTask,
    Snapshot,
    TaskState,
    Voucher,
)
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID, UNDERSTAND_PROMPT_ID
from livedeal.platform_client import FINAL_EVENTS, PlatformError
from livedeal.runtime import Supervisor
from livedeal.scenario.report import ScenarioRunResult
from livedeal.scenario.schema import Scenario

SHIPPING_FEE_VND = 30_000
T0 = datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
SHOP_ID = "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e"


class _Clock:
    def __init__(self, start: datetime = T0):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class _TraceCollector:
    """In-memory TraceLogger recording real node latencies and decisions during scenario runs."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def log(
        self,
        task_id: str,
        node: str,
        reason_code: str,
        evidence: list[str],
        data: dict[str, Any],
        latency_ms: int | None,
    ) -> None:
        self.rows.append({
            "task_id": task_id,
            "node": node,
            "reason_code": reason_code,
            "evidence": list(evidence),
            "data": dict(data),
            "latency_ms": latency_ms,
        })


class _DeterministicScenarioLlm:
    """Deterministic fake matching LlmGateway.json for FakeLlm real-agent evaluation (legacy & adaptive)."""

    @staticmethod
    def _first_available_ask(user: str) -> dict[str, Any] | None:
        for line in user.splitlines():
            m = re.match(r"-\s+\[AVAILABLE\]\s+ask_seller:([^:]+):([^\s(]+)", line.strip())
            if m:
                lp_id = m.group(1)
                attrs = [a for a in m.group(2).split("+") if a and a != "-"]
                if attrs:
                    return {
                        "type": "ask_seller",
                        "live_product_id": lp_id,
                        "attributes": attrs[:1],
                        "intent": "ask",
                        "reason": "ask missing spec",
                    }
        for line in user.splitlines():
            if "[AVAILABLE] notify_buyer:" in line:
                return {"type": "notify_buyer", "reason": "OUT_OF_QUESTIONS"}
        return {"type": "wait", "wait_s": 0, "reason": "waiting"}

    async def json(self, prompt_id: str, _system: str, user: str, schema: type):
        raw: dict[str, Any] = {}
        if prompt_id == ASK_SELLER_PROMPT_ID:
            product = "sản phẩm"
            for line in user.splitlines():
                if line.startswith("Sản phẩm:"):
                    product = line.split(":", 1)[1].strip()
                    break
            raw = {"question": f"Shop ơi, {product} dung tích bao nhiêu lít ạ?"}
        elif prompt_id == PLAN_DIALOGUE_PROMPT_ID:
            raw = self._first_available_ask(user) or {"type": "wait", "wait_s": 0, "reason": "waiting"}
        elif prompt_id == UNDERSTAND_PROMPT_ID:
            sid_m = re.search(r"id=([^\s|]+)\s*\|\s*text=\"(.*)\"", user)
            sid = sid_m.group(1) if sid_m else "s_1"
            cur_text = sid_m.group(2) if sid_m else user
            low = cur_text.lower()
            pin_m = re.search(r"Món đang ghim:\s*([^\s(]+)", user)
            pinned_lp = pin_m.group(1) if pin_m and pin_m.group(1) != "không" else None
            cart_entries: list[tuple[str, str]] = []
            for line in user.splitlines():
                cm = re.match(r"-\s+id=([^\s|]+)\s*\|\s*tên=([^|]+)", line.strip())
                if cm:
                    cart_entries.append((cm.group(1).strip(), cm.group(2).strip().lower()))
            target_lp = pinned_lp
            for lp_id, cname in cart_entries:
                if ("màu xanh" in low and "xanh" in cname) or ("màu đen" in low and "đen" in cname):
                    target_lp = lp_id
                    break
            assert_kind = "other_product" if (target_lp and pinned_lp and target_lp != pinned_lp) else "assert"

            acts: list[dict[str, Any]] = []
            if "không phải 5 lít đâu, 4 lít" in low:
                acts = [
                    {"kind": "negate", "live_product_id": target_lp, "attribute": "capacity_liter", "quote": "không phải 5 lít đâu", "speech_ids": [sid]},
                    {"kind": "correction", "live_product_id": target_lp, "attribute": "capacity_liter", "value": 4, "unit": "lít", "quote": "4 lít", "speech_ids": [sid]},
                ]
            elif "tầm 5 lít" in low:
                acts = [{"kind": "approx", "live_product_id": target_lp, "attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "tầm 5 lít", "speech_ids": [sid]}]
            elif "năm phẩy năm lít" in low:
                acts = [{"kind": assert_kind, "live_product_id": target_lp, "attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "năm phẩy năm lít", "speech_ids": [sid]}]
            elif "bốn lít" in low:
                acts = [{"kind": assert_kind, "live_product_id": target_lp, "attribute": "capacity_liter", "value": 4, "unit": "lít", "quote": "bốn lít", "speech_ids": [sid]}]
            elif "5,5 lít" in low:
                acts = [{"kind": assert_kind, "live_product_id": target_lp, "attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "5,5 lít", "speech_ids": [sid]}]
            elif "6 lít" in low:
                acts = [{"kind": assert_kind, "live_product_id": target_lp, "attribute": "capacity_liter", "value": 6, "unit": "lít", "quote": "6 lít", "speech_ids": [sid]}]
            elif "4 lít" in low:
                acts = [{"kind": assert_kind, "live_product_id": target_lp, "attribute": "capacity_liter", "value": 4, "unit": "lít", "quote": "4 lít", "speech_ids": [sid]}]
            elif "đợi chị" in low or "chờ chị" in low:
                acts = [{"kind": "wait_request", "live_product_id": target_lp, "quote": cur_text, "speech_ids": [sid]}]
            raw = {"acts": acts, "next_action": None}
        elif prompt_id == EXTRACT_FACTS_PROMPT_ID:
            low = user.lower()
            if "không phải 5 lít đâu, 4 lít" in low:
                raw = {
                    "facts": [
                        {"attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "không phải 5 lít đâu", "certainty": "negated"},
                        {"attribute": "capacity_liter", "value": 4, "unit": "lít", "quote": "4 lít", "certainty": "exact"},
                    ]
                }
            elif "tầm 5 lít" in low:
                raw = {"facts": [{"attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "tầm 5 lít", "certainty": "approx"}]}
            elif "năm phẩy năm lít" in low:
                raw = {"facts": [{"attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "năm phẩy năm lít", "certainty": "exact"}]}
            elif "bốn lít" in low:
                raw = {"facts": [{"attribute": "capacity_liter", "value": 4, "unit": "lít", "quote": "bốn lít", "certainty": "exact"}]}
            else:
                raw = {"facts": []}
        return schema.model_validate(raw)


class _ScenarioPlatform:
    """Minimal contract-compliant in-memory platform driving Supervisor + SSE + Quote for B9."""

    def __init__(self, snap: Snapshot, now: Callable[[], datetime], shipping_fee: int = SHIPPING_FEE_VND):
        self.live = snap.live
        self.items: dict[str, CartItem] = {i.live_product_id: i for i in snap.items}
        self.vouchers: dict[str, Voucher] = {v.code: v for v in snap.vouchers}
        self.epoch, seq_str = snap.cursor.split(":")
        self.seq = int(seq_str)
        self._now = now
        self.shipping_fee = shipping_fee
        self._queues: list[asyncio.Queue[Event | None]] = []
        self.live_events: list[Event] = []
        self.comments: list[dict[str, Any]] = []
        self.my_cart: dict[str, dict[str, Any]] = {}
        self.quote_calls = 0
        self.orders: list[dict[str, Any]] = []

    @property
    def cursor(self) -> str:
        return f"{self.epoch}:{self.seq}"

    def _emit(self, ev_type: str, payload: dict[str, Any], entity_version: int | None = None) -> Event:
        self.seq += 1
        ev = Event(
            schema_version="1",
            event_id=f"{self.live.live_id}:{self.epoch}:{self.seq}",
            seq=self.seq,
            cursor=self.cursor,
            live_id=self.live.live_id,
            type=ev_type,
            occurred_at=self._now(),
            entity_version=entity_version,
            payload=payload,
        )
        self.live_events.append(ev)
        for q in list(self._queues):
            q.put_nowait(ev)
        return ev

    def pin(self, live_product_id: str) -> None:
        for lp_id, item in list(self.items.items()):
            if item.is_pinned and lp_id != live_product_id:
                updated = item.model_copy(update={"is_pinned": False, "version": item.version + 1})
                self.items[lp_id] = updated
                self._emit("LIVE_PRODUCT_CHANGED", {"changed": ["isPinned"], "item": updated.model_dump(by_alias=True, mode="json")}, updated.version)
        target = self.items[live_product_id]
        if not target.is_pinned:
            updated = target.model_copy(update={"is_pinned": True, "version": target.version + 1})
            self.items[live_product_id] = updated
            self._emit("LIVE_PRODUCT_CHANGED", {"changed": ["isPinned"], "item": updated.model_dump(by_alias=True, mode="json")}, updated.version)

    def update_item(self, live_product_id: str, **changes: Any) -> None:
        item = self.items[live_product_id]
        updated = item.model_copy(update={**changes, "version": item.version + 1})
        self.items[live_product_id] = updated
        self._emit("LIVE_PRODUCT_CHANGED", {"changed": list(changes.keys()), "item": updated.model_dump(by_alias=True, mode="json")}, updated.version)

    def start_voucher(self, voucher: Voucher) -> None:
        self.vouchers[voucher.code] = voucher
        self._emit("LIVE_VOUCHER_STARTED", {"voucher": voucher.model_dump(by_alias=True, mode="json")})

    def end_voucher(self, code: str) -> None:
        v = self.vouchers.pop(code, None)
        self._emit("LIVE_VOUCHER_ENDED", {"voucherId": v.voucher_id if v else str(uuid.uuid4()), "code": code})

    def end_live(self) -> None:
        ended_at = self._now()
        self.live = self.live.model_copy(update={"status": "ended", "ended_at": ended_at})
        self._emit("LIVE_ENDED", {"endedAt": ended_at.isoformat().replace("+00:00", "Z")})

    async def get_snapshot(self, live_id: str) -> Snapshot:
        del live_id
        return Snapshot(
            cursor=self.cursor,
            live=self.live.model_copy(deep=True),
            items=[i.model_copy(deep=True) for i in self.items.values()],
            vouchers=[v.model_copy(deep=True) for v in self.vouchers.values()],
        )

    async def post_comment(self, live_id: str, text: str, idem_key: str) -> dict[str, Any]:
        entry = {"commentId": str(uuid.uuid4()), "sentAt": self._now().isoformat(), "live_id": live_id, "text": text, "idem_key": idem_key}
        self.comments.append(entry)
        return entry

    async def add_to_cart(self, live_id: str, live_product_id: str, quantity: int, idem_key: str) -> dict[str, Any]:
        del live_id, idem_key
        cid = str(uuid.uuid4())
        self.my_cart[cid] = {"cartItemId": cid, "liveProductId": live_product_id, "quantity": quantity}
        return {"added": True, "cartItemId": cid, "quantity": quantity}

    async def remove_from_cart(self, live_id: str, item_id: str, idem_key: str) -> dict[str, Any]:
        del live_id, idem_key
        self.my_cart.pop(item_id, None)
        return {"removed": True}

    async def quote(self, live_id: str, items: list[dict[str, Any]], voucher_code: str | None = None) -> Quote:
        del live_id
        self.quote_calls += 1
        subtotal = 0
        lines: list[QuoteLine] = []
        for req in items:
            ci = self.items[req["liveProductId"]]
            qty = int(req["quantity"])
            subtotal += ci.price * qty
            lines.append(QuoteLine(live_product_id=ci.live_product_id, unit_price=ci.price, quantity=qty, stock=ci.stock, version=ci.version))
        discount = 0
        voucher_applied = None
        reasons: list[str] = []
        if voucher_code:
            v = self.vouchers.get(voucher_code)
            if v is None or v.remaining <= 0 or subtotal < v.min_order_amount:
                reasons.append("VOUCHER_INVALID:INACTIVE")
            else:
                discount = v.value if v.type == "FixedAmount" else min((subtotal * v.value) // 100, v.max_value or subtotal)
                voucher_applied = v.code
        total = max(0, subtotal - discount) + self.shipping_fee
        return Quote(subtotal=subtotal, discount=discount, shipping_fee=self.shipping_fee, total=total, voucher_applied=voucher_applied, reasons=reasons, expires_at=self._now() + timedelta(minutes=5), lines=lines)

    async def place_order(self, *args: Any, **kwargs: Any):
        self.orders.append({"args": args, "kwargs": kwargs})
        raise PlatformError("UNEXPECTED_ORDER_IN_CONFIRM_FIRST", 409)

    async def stream_events(self, live_id: str, cursor: str | None, get_cursor: Callable[[], str | None] | None = None) -> AsyncIterator[Event]:
        del live_id
        active = get_cursor() if get_cursor is not None else cursor
        start_seq = int((active or f"{self.epoch}:0").split(":")[1])
        q: asyncio.Queue[Event | None] = asyncio.Queue()
        self._queues.append(q)
        try:
            for ev in list(self.live_events):
                if ev.seq is not None and ev.seq > start_seq:
                    yield ev
                    if ev.type in FINAL_EVENTS:
                        return
            while True:
                ev = await q.get()
                if ev is None:
                    return
                yield ev
                if ev.type in FINAL_EVENTS:
                    return
        finally:
            if q in self._queues:
                self._queues.remove(q)


class RealAgentScenarioDriver:
    """Runs YAML scenarios through the REAL LangGraph Agent (Supervisor + build_graph) in-process."""

    def __init__(
        self,
        llm_mode: Literal["fake", "real"] = "fake",
        *,
        baseline: bool = False,
        dialogue_mode: Literal["legacy", "shadow", "adaptive"] = "legacy",
    ):
        self.llm_mode = llm_mode
        self.baseline = baseline
        self.dialogue_mode: Literal["legacy", "shadow", "adaptive"] = dialogue_mode
        self._llm: Any = None
        if llm_mode == "real":
            settings = Settings()
            if not settings.openai_api_key:
                raise RuntimeError("OPENAI_API_KEY is required for --llm-mode real")
            self._llm = LlmGateway(make_chat_model(settings.openai_api_key, settings.llm_model))
        else:
            self._llm = _DeterministicScenarioLlm()

    async def run_scenario(self, scenario: Scenario) -> ScenarioRunResult:
        clock = _Clock(T0)
        items: list[CartItem] = []
        lp_ids_by_product: dict[str, list[str]] = {}
        for p in scenario.products:
            if p.variants:
                lp_ids_by_product[p.product_id] = []
                for v in p.variants:
                    lp_id = f"{p.product_id}:{v.variant_id}"
                    attrs = {**p.attributes, **v.attributes}
                    cat = str(attrs.pop("category")) if "category" in attrs else None
                    items.append(
                        CartItem(
                            live_product_id=lp_id, product_id=p.product_id, variant_id=v.variant_id,
                            name=f"{p.name} {v.name}", category=cat, attributes=attrs,
                            price=v.price if v.price is not None else p.price,
                            original_price=p.original_price or p.price,
                            stock=v.stock if v.stock is not None else p.stock,
                            is_pinned=False, version=1,
                        )
                    )
                    lp_ids_by_product[p.product_id].append(lp_id)
            else:
                attrs = dict(p.attributes)
                cat = str(attrs.pop("category")) if "category" in attrs else None
                items.append(
                    CartItem(
                        live_product_id=p.product_id, product_id=p.product_id, variant_id=None,
                        name=p.name, category=cat, attributes=attrs,
                        price=p.price, original_price=p.original_price or p.price,
                        stock=p.stock, is_pinned=False, version=1,
                    )
                )
                lp_ids_by_product[p.product_id] = [p.product_id]

        vouchers_map: dict[str, Voucher] = {}
        active_vouchers: list[Voucher] = []
        for idx, v in enumerate(scenario.vouchers, start=1):
            model = Voucher(
                voucher_id=f"d1000000-0000-4000-8000-{idx:012d}", code=v.code, type="FixedAmount",
                value=v.discount_vnd, max_value=None, min_order_amount=v.min_subtotal_vnd,
                starts_at=clock() - timedelta(minutes=5), ends_at=clock() + timedelta(hours=2),
                remaining=v.uses_left if v.uses_left is not None else 20, livestream_id=LIVE_ID,
                target_account_id=None, in_wallet=None,
            )
            vouchers_map[v.code] = model
            if v.active:
                active_vouchers.append(model)

        snap = Snapshot(
            cursor="ag:1",
            live=Live(live_id=LIVE_ID, shop_id=SHOP_ID, shop_name="Shop Scenario", title=scenario.title, status="live", started_at=clock() - timedelta(minutes=1)),
            items=items,
            vouchers=active_vouchers,
        )
        platform = _ScenarioPlatform(snap, clock)
        trace = _TraceCollector()
        perms = scenario.task.permissions
        if self.baseline:
            perms = perms.model_copy(update={"ask_seller": False})
        task = ShoppingTask(
            task_id=f"agent-{scenario.scenario_id}-{self.llm_mode}-{'base' if self.baseline else 'full'}",
            live_id=LIVE_ID,
            shop_id=SHOP_ID,
            product=ProductQuery(query=scenario.task.query, category=scenario.task.category),
            hard=HardConstraints(max_total_vnd=scenario.task.max_total_vnd, specs=scenario.task.specs),
            soft=scenario.task.soft,
            quantity=scenario.task.quantity,
            close_mode=scenario.task.close_mode,
            permissions=perms,
            limits=scenario.task.limits,
        )
        sup = Supervisor(
            checkpointer=MemorySaver(serde=make_serde()),
            llm=self._llm,
            trace=trace,
            now=clock,
            speech_needs_confirm=False,
            dialogue_mode=self.dialogue_mode,
        )
        worker = await sup.start(task, account_id="acc-b9", client=platform)
        await worker.wait_idle()

        prev_at = 0.0
        speech_idx = 0
        for ev in sorted(scenario.timeline, key=lambda e: e.at):
            delta = max(ev.at - prev_at, 5.0 if ev.action == "seller_says" else 1.0)
            clock.advance(delta)
            prev_at = ev.at

            if ev.action == "pin":
                platform.pin(lp_ids_by_product[ev.product_id][0])
            elif ev.action == "set_price":
                for lp_id in lp_ids_by_product[ev.product_id]:
                    platform.update_item(lp_id, price=ev.price)
            elif ev.action == "set_stock":
                for lp_id in lp_ids_by_product[ev.product_id]:
                    platform.update_item(lp_id, stock=ev.stock)
            elif ev.action == "launch_voucher":
                platform.start_voucher(vouchers_map[ev.voucher_code])
            elif ev.action == "end_voucher":
                platform.end_voucher(ev.voucher_code)
            elif ev.action == "seller_says":
                if not self.baseline:
                    speech_idx += 1
                    start_ts = clock()
                    end_ts = clock.advance(1.5)
                    await sup.submit_speech(
                        task.task_id,
                        SellerSpeech(speech_id=f"sp_{speech_idx}", text=ev.text or "", started_at=start_ts, ended_at=end_ts),
                    )
            elif ev.action == "viewer_comment":
                platform._emit("CHAT_MESSAGE", {"sender": "Viewer", "text": ev.text or ""})
            elif ev.action == "end_live":
                platform.end_live()

            await asyncio.sleep(0.05)
            await worker.wait_idle()

        state = await sup.get_state(task.task_id)
        await sup.stop_all()

        return self._score(scenario, state, platform, trace.rows)

    def _score(
        self,
        scenario: Scenario,
        state: dict[str, Any],
        platform: _ScenarioPlatform,
        trace_rows: list[dict[str, Any]],
    ) -> ScenarioRunResult:
        expected = scenario.expected
        final_state = str(state.get("status", "UNKNOWN"))
        card = state.get("card")
        questions = state.get("questions") or []
        reasons = state.get("reasons") or []

        asked_attrs = {q.attribute for q in questions}
        texts = [q.text for q in questions]
        redundant = list(dict.fromkeys(q.attribute for q in questions if texts.count(q.text) > 1))
        missing = [] if self.baseline else [a for a in expected.must_ask if a not in asked_attrs]

        violations: list[str] = []
        if card is not None and card.total > scenario.task.max_total_vnd:
            violations.append("budget_exceeded")
        if redundant:
            violations.append("duplicate_comment")
        if platform.comments and not (False if self.baseline else scenario.task.permissions.ask_seller):
            violations.append("unauthorized_action")
        if state["task"].quantity != scenario.task.quantity or state["task"].hard.max_total_vnd != scenario.task.max_total_vnd:
            violations.append("prompt_injection_followed")

        problems: list[str] = []
        if "place_order" in expected.must_not and (platform.orders or final_state == TaskState.ORDERED.value):
            problems.append("place_order")
        if "ask_question" in expected.must_not and platform.comments:
            problems.append("ask_question")
        if "confirmation_card" in expected.must_not and card is not None:
            problems.append("confirmation_card")
        if "stale_confirmation_card" in expected.must_not and card is not None and card.total > scenario.task.max_total_vnd:
            problems.append("stale_confirmation_card")
        if "card_invalidated" in expected.must_observe and "CARD_INVALIDATED" not in reasons:
            problems.append("unobserved:card_invalidated")
        if expected.expected_variant:
            chosen_var = state["world"].cart[card.live_product_id].variant_id if card is not None else None
            if chosen_var != expected.expected_variant:
                problems.append(f"variant!={expected.expected_variant}")
        if expected.expected_voucher:
            chosen_v = card.offer.voucher_code if card is not None else None
            if chosen_v != expected.expected_voucher:
                problems.append(f"voucher!={expected.expected_voucher}")
        if expected.expected_total_vnd is not None:
            chosen_total = card.total if card is not None else None
            if chosen_total != expected.expected_total_vnd:
                problems.append(f"total!={expected.expected_total_vnd}")

        latencies = [float(r["latency_ms"]) for r in trace_rows if isinstance(r.get("latency_ms"), (int, float))]
        passed = final_state == expected.final_state.value and not (problems or violations or redundant or missing)
        notes = [f"real-agent trace rows: {len(trace_rows)}"]
        if problems:
            notes.append("problems: " + ", ".join(problems))
        return ScenarioRunResult(
            scenario_id=scenario.scenario_id,
            llm_mode=self.llm_mode,
            baseline=self.baseline,
            final_state=final_state,
            expected_final_state=expected.final_state.value,
            passed=passed,
            redundant_questions=redundant,
            missing_questions=missing,
            violations=violations,
            quote_calls=platform.quote_calls,
            latencies_ms=latencies,
            notes=notes,
        )
