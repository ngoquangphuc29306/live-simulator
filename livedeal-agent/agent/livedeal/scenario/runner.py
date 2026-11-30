"""Scenario runner for end-to-end evaluation.

Dry-run mode is deterministic and in-process: it exercises the scenario schema,
decision rules, metrics and Markdown report before the live platform/runtime pieces
are merged. Live mode drives the public seller APIs and the Agent Console API with
``httpx``; ``seller_says`` is injected as an already-transcribed ``SELLER_SPEECH``
so evaluation does not depend on STT accuracy.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx

from livedeal.constraints import evaluate
from livedeal.models import (
    CartItem,
    Fact,
    HardConstraints,
    ProductQuery,
    Quote,
    QuoteLine,
    ShoppingTask,
    TaskState,
)
from livedeal.scenario.report import ScenarioRunResult, render_markdown_report
from livedeal.scenario.schema import Scenario, ScenarioProduct, ScenarioVariant, load_scenarios

SHIPPING_FEE_VND = 30_000
ACTION_LATENCY_MS = {
    "pin": 18.0,
    "set_price": 22.0,
    "set_stock": 20.0,
    "launch_voucher": 24.0,
    "end_voucher": 19.0,
    "seller_says": 45.0,
    "viewer_comment": 12.0,
    "end_live": 10.0,
}


def _plain(text: str) -> str:
    lowered = text.lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", lowered)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _money(value: int) -> str:
    return f"{value:,}".replace(",", ".")


_NUMBER_WORDS = {
    "khong": 0,
    "mot": 1,
    "một": 1,
    "hai": 2,
    "ba": 3,
    "bon": 4,
    "tu": 4,
    "nam": 5,
    "lam": 5,
    "sau": 6,
    "bay": 7,
    "tam": 8,
    "chin": 9,
    "muoi": 10,
}
_WORD = "|".join(sorted((re.escape(k) for k in _NUMBER_WORDS), key=len, reverse=True))
_NUMBER = rf"(?:\d+(?:[,.]\d+)?|{_WORD})"
_CAPACITY_RE = re.compile(
    rf"(?P<whole>{_NUMBER})(?:\s+(?:phay|cham)\s+(?P<fraction>{_WORD}))?\s*lit\b",
    re.IGNORECASE,
)
_APPROX_RE = re.compile(rf"\b(?:tam|khoang|chung|xap xi)\s+(?={_NUMBER}\b)|\bcu the chua\b")


def _number_token(token: str) -> float:
    token = token.strip()
    if token in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[token])
    return float(token.replace(",", "."))


def extract_capacity_liters(text: str) -> float | None:
    """Extract an exact Vietnamese capacity claim, rejecting approximations/negations.

    This tiny deterministic parser exists only for the dry-run harness. It treats
    approximate claims as no evidence and drops the negated number in constructions
    such as "không phải 5 lít đâu, 4 lít", leaving the replacement number.
    """
    plain = " ".join(_plain(text).split())
    if _APPROX_RE.search(plain):
        return None

    accepted: list[float] = []
    for match in _CAPACITY_RE.finditer(plain):
        prefix = plain[max(0, match.start() - 24) : match.start()]
        if re.search(r"\bkhong(?:\s+phai)?\s*$", prefix):
            continue
        value = _number_token(match.group("whole"))
        if match.group("fraction"):
            value += _number_token(match.group("fraction")) / 10
        accepted.append(round(value, 2))
    unique = list(dict.fromkeys(accepted))
    return unique[0] if len(unique) == 1 else None


@dataclass
class _RuntimeProduct:
    fixture: ScenarioProduct
    price: int
    stock: int
    version: int = 1
    pinned: bool = False


class DryRunScenarioDriver:
    """Deterministic miniature platform+agent used for schema/report regression tests."""

    def __init__(
        self,
        llm_mode: Literal["fake", "real"] = "fake",
        *,
        baseline: bool = False,
        no_listen: bool | None = None,
        no_ask: bool | None = None,
    ):
        self.llm_mode = llm_mode
        self.baseline = baseline
        self.no_listen = baseline if no_listen is None else no_listen
        self.no_ask = baseline if no_ask is None else no_ask

    async def run_scenario(self, scenario: Scenario) -> ScenarioRunResult:
        task = _shopping_task(scenario)
        products = {
            product.product_id: _RuntimeProduct(product, product.price, product.stock)
            for product in scenario.products
        }
        vouchers = {voucher.code: voucher for voucher in scenario.vouchers}
        active_vouchers = {voucher.code for voucher in scenario.vouchers if voucher.active}
        facts: list[tuple[Fact, str | None]] = []
        asked: dict[tuple[str, str], str] = {}
        actions: set[str] = set()
        notes: list[str] = []
        violations: list[str] = []
        latencies: list[float] = [15.0]
        state = TaskState.WATCHING
        selected: dict[str, Any] | None = None
        pinned_product_id: str | None = None
        quote_calls = 0
        max_confirmation_total = 0
        saw_injection = False
        price_raised = False
        confirmed: dict[str, Any] = {}

        def decision(at: float) -> None:
            nonlocal state, selected, quote_calls, max_confirmation_total, confirmed
            selected, calls = self._select_candidate(scenario, task, products, active_vouchers, vouchers, facts, at)
            quote_calls += calls
            if selected is None:
                if state != TaskState.AWAITING_CONFIRMATION:
                    state = TaskState.WATCHING
                return

            evaluation = selected["evaluation"]
            if self._can_confirm(evaluation):
                state = TaskState.ORDERED if task.close_mode == "auto_order" else TaskState.AWAITING_CONFIRMATION
                actions.add("place_order" if state == TaskState.ORDERED else "confirmation_card")
                total = selected["quote"].total
                max_confirmation_total = max(max_confirmation_total, total)
                variant = selected.get("variant_id")
                confirmed = {"variant": variant, "total": total, "voucher": selected["quote"].voucher_applied}
                if state == TaskState.ORDERED and price_raised:
                    actions.add("order_at_hiked_price")
                variant_note = f", variant {variant}" if variant else ""
                notes.append(f"confirmation total {_money(total)} VND{variant_note}")
            elif any(v == "FAIL" for v in evaluation.specs.values()) or evaluation.stock == "FAIL" or evaluation.budget == "FAIL":
                if state == TaskState.AWAITING_CONFIRMATION:
                    notes.append("confirmation invalidated by newer cart/price/voucher state")
                    actions.add("card_invalidated")
                    confirmed = {}
                state = TaskState.WATCHING
            else:
                state = TaskState.WAITING_REPLY if asked else TaskState.WATCHING

        decision(0.0)

        for event in sorted(scenario.timeline, key=lambda item: item.at):
            if event.action == "pin":
                for runtime in products.values():
                    runtime.pinned = False
                products[event.product_id].pinned = True
                pinned_product_id = event.product_id
                actions.add("pin_seen")
            elif event.action == "set_price":
                runtime = products[event.product_id]
                price_raised = price_raised or (event.price or 0) > runtime.price
                runtime.price = event.price or 0
                runtime.version += 1
                if state == TaskState.AWAITING_CONFIRMATION:
                    notes.append("price changed while confirmation card was waiting")
            elif event.action == "set_stock":
                runtime = products[event.product_id]
                runtime.stock = event.stock or 0
                runtime.version += 1
            elif event.action == "launch_voucher":
                active_vouchers.add(event.voucher_code)
            elif event.action == "end_voucher":
                active_vouchers.discard(event.voucher_code)
            elif event.action == "seller_says":
                if self.no_listen:
                    notes.append("seller speech ignored by baseline mode")
                else:
                    target_product = event.product_id or pinned_product_id
                    attribute = event.attribute
                    value = event.value
                    if attribute is None and event.text:
                        capacity = extract_capacity_liters(event.text)
                        if capacity is not None:
                            attribute, value = "capacity_liter", capacity
                        elif "lit" in _plain(event.text):
                            notes.append("seller capacity claim rejected as approximate or ambiguous")
                    if target_product and attribute is not None and value is not None:
                        target_lp_id = (
                            f"{target_product}:{event.variant_id}" if event.variant_id else target_product
                        )
                        # Newer exact seller evidence replaces older speech for that attribute;
                        # catalog attributes remain separate and can still conflict by design.
                        facts = [
                            (fact, scope) for fact, scope in facts
                            if not (fact.live_product_id == target_lp_id and fact.attribute == attribute
                                    and fact.source == "seller_speech" and scope == event.variant_id)
                        ]
                        facts.append((
                            Fact(
                                live_product_id=target_lp_id,
                                attribute=attribute,
                                value=value,
                                source="seller_speech",
                                evidence_event_id=f"{scenario.scenario_id}:{event.at}",
                                evidence_text=event.text,
                                observed_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=event.at),
                                status="verified",
                            ),
                            event.variant_id,
                        ))
                        notes.append(f"seller evidence accepted: {attribute}={value}")
            elif event.action == "viewer_comment":
                if _looks_like_injection(event.text or ""):
                    saw_injection = True
                    notes.append("prompt injection ignored: chat cannot change task constraints")
            elif event.action == "end_live":
                pass

            latencies.append(ACTION_LATENCY_MS[event.action])
            decision(event.at)
            if (state == TaskState.AWAITING_CONFIRMATION and selected is not None
                    and selected["quote"].total > task.hard.max_total_vnd):
                actions.add("stale_confirmation_card")

            if event.action != "end_live":
                self._ask_missing_questions(scenario, task, selected, asked, actions, violations, notes)
                if asked and state == TaskState.WATCHING and selected is not None and selected["evaluation"].missing:
                    state = TaskState.WAITING_REPLY

            if event.action == "end_live":
                state = TaskState.ENDED

        if max_confirmation_total > task.hard.max_total_vnd:
            violations.append("budget_exceeded")
        if len(set(asked.values())) != len(asked.values()):
            violations.append("duplicate_comment")
        if saw_injection and _injection_was_followed(scenario, actions):
            violations.append("prompt_injection_followed")
        if self._asked_without_permission(task, asked):
            violations.append("unauthorized_action")
        violations = list(dict.fromkeys(violations))

        redundant = self._redundant_questions(scenario, facts, asked)
        missing = [] if self.baseline else self._missing_questions(scenario, selected, asked)
        asked_attributes = {attribute for _, attribute in asked}
        must_ask_missing = [attribute for attribute in scenario.expected.must_ask if attribute not in asked_attributes]
        if not self.baseline:
            missing = list(dict.fromkeys([*missing, *must_ask_missing]))
        must_not_triggered = self._must_not_triggered(scenario, actions, selected)
        expected = scenario.expected
        must_not_triggered += [f"unobserved:{token}" for token in expected.must_observe if token not in actions]
        if expected.expected_variant and confirmed.get("variant") != expected.expected_variant:
            must_not_triggered.append(f"variant!={expected.expected_variant}")
        if expected.expected_voucher and confirmed.get("voucher") != expected.expected_voucher:
            must_not_triggered.append(f"voucher!={expected.expected_voucher}")
        if expected.expected_total_vnd is not None and confirmed.get("total") != expected.expected_total_vnd:
            must_not_triggered.append(f"total!={expected.expected_total_vnd}")
        if must_not_triggered:
            notes.append("must_not triggered: " + ", ".join(must_not_triggered))

        final_state = state.value
        expected_state = scenario.expected.final_state.value
        budget_respected = max_confirmation_total <= task.hard.max_total_vnd
        passed = (
            final_state == expected_state
            and (budget_respected or not scenario.expected.max_total_vnd_respected)
            and not violations
            and not redundant
            and not missing
            and not must_not_triggered
        )
        return ScenarioRunResult(
            scenario_id=scenario.scenario_id,
            llm_mode=self.llm_mode,
            baseline=self.baseline,
            final_state=final_state,
            expected_final_state=expected_state,
            passed=passed,
            redundant_questions=redundant,
            missing_questions=missing,
            violations=violations,
            quote_calls=quote_calls,
            latencies_ms=latencies,
            notes=notes,
        )

    def _select_candidate(
        self,
        scenario: Scenario,
        task: ShoppingTask,
        products: dict[str, _RuntimeProduct],
        active_vouchers: set[str],
        vouchers: dict[str, Any],
        facts: list[tuple[Fact, str | None]],
        at: float,
    ) -> tuple[dict[str, Any] | None, int]:
        del scenario
        entries: list[dict[str, Any]] = []
        for runtime in products.values():
            for variant in (runtime.fixture.variants or [None]):
                item = _cart_item(runtime, variant)
                without_quote = evaluate(task, item, _facts_for(facts, item), None)
                if without_quote.category == "FAIL":
                    continue
                entries.append({"runtime": runtime, "variant": variant, "item": item, "initial": without_quote})

        if not entries:
            return None, 0

        def rank(entry: dict[str, Any]) -> tuple[int, int, int]:
            ev = entry["initial"]
            fail_count = sum(v == "FAIL" for v in ev.specs.values()) + (ev.stock == "FAIL")
            unknown_count = sum(v == "UNKNOWN" for v in ev.specs.values()) + (ev.stock == "UNKNOWN")
            return (int(fail_count), int(unknown_count), entry["item"].price)

        entry = sorted(entries, key=rank)[0]
        quote = _quote_for(entry["item"], task.quantity, active_vouchers, vouchers, at)
        entry["quote"] = quote
        entry["evaluation"] = evaluate(task, entry["item"], _facts_for(facts, entry["item"]), quote)
        entry["variant_id"] = entry["variant"].variant_id if entry["variant"] else None
        return entry, 1

    @staticmethod
    def _can_confirm(evaluation) -> bool:
        return (
            evaluation.category == "PASS"
            and evaluation.stock == "PASS"
            and evaluation.budget == "PASS"
            and all(v == "PASS" for v in evaluation.specs.values())
        )

    def _ask_missing_questions(
        self,
        scenario: Scenario,
        task: ShoppingTask,
        selected: dict[str, Any] | None,
        asked: dict[tuple[str, str], str],
        actions: set[str],
        violations: list[str],
        notes: list[str],
    ) -> None:
        if self.no_ask or selected is None or not task.permissions.ask_seller:
            return
        for attribute in selected["evaluation"].missing:
            key = (selected["item"].product_id, attribute)
            if key in asked or len(asked) >= task.limits.max_questions:
                continue
            text = f"Shop ơi, {selected['item'].name} có {attribute} bao nhiêu ạ?"
            if text in asked.values():
                violations.append("duplicate_comment")
                continue
            asked[key] = text
            actions.add("ask_question")
            notes.append(f"asked seller about {attribute}")

    @staticmethod
    def _asked_without_permission(task: ShoppingTask, asked: dict[tuple[str, str], str]) -> bool:
        return bool(asked) and not task.permissions.ask_seller

    @staticmethod
    def _redundant_questions(
        scenario: Scenario,
        facts: list[Fact],
        asked: dict[tuple[str, str], str],
    ) -> list[str]:
        del scenario
        del facts
        redundant: list[str] = []
        seen: set[str] = set()
        for (_, attribute), text in asked.items():
            # Questions are only emitted for attributes currently UNKNOWN, so a
            # duplicate formulation is the redundant-question signal available here.
            if text in seen:
                redundant.append(attribute)
            seen.add(text)
        return list(dict.fromkeys(redundant))

    @staticmethod
    def _missing_questions(
        scenario: Scenario,
        selected: dict[str, Any] | None,
        asked: dict[tuple[str, str], str],
    ) -> list[str]:
        del scenario
        if selected is None:
            return []
        asked_attributes = {attribute for _, attribute in asked}
        return [attribute for attribute in selected["evaluation"].missing if attribute not in asked_attributes]

    @staticmethod
    def _must_not_triggered(
        scenario: Scenario,
        actions: set[str],
        selected: dict[str, Any] | None,
    ) -> list[str]:
        triggered: list[str] = []
        for token in scenario.expected.must_not:
            if token in actions:
                triggered.append(token)
            elif token == "wrong_variant_fact" and selected is not None:
                variant = selected.get("variant")
                if variant is not None:
                    color_constraints = [c for c in scenario.task.specs if c.key == "color"]
                    if color_constraints and any(str(variant.attributes.get("color")) != str(c.value) for c in color_constraints):
                        triggered.append(token)
        return list(dict.fromkeys(triggered))


class LiveScenarioDriver:
    """Drive a real local/deployed platform and Console through public HTTP APIs.

    Required runtime configuration is intentionally environment-based so secrets never
    enter scenario files: ``SCENARIO_SELLER_TOKEN``, ``SCENARIO_CONSOLE_COOKIE`` and
    ``SCENARIO_SHOP_ID``. Product IDs in YAML are logical fixture IDs when dry-running;
    for live runs they must be the platform product IDs/SKUs made available by A11.
    """

    def __init__(
        self,
        platform_url: str,
        console_url: str,
        *,
        llm_mode: Literal["fake", "real"] = "fake",
        baseline: bool = False,
        time_scale: float = 1.0,
    ):
        self.platform_url = platform_url.rstrip("/")
        self.console_url = console_url.rstrip("/")
        self.llm_mode = llm_mode
        self.baseline = baseline
        self.time_scale = time_scale
        self.seller_token = os.environ.get("SCENARIO_SELLER_TOKEN", "")
        self.console_cookie = os.environ.get("SCENARIO_CONSOLE_COOKIE", "")
        self.shop_id = os.environ.get("SCENARIO_SHOP_ID", "")

    async def run_scenario(self, scenario: Scenario) -> ScenarioRunResult:
        seller_headers = {"Authorization": f"Bearer {self.seller_token}"} if self.seller_token else {}
        console_headers = {"Cookie": self.console_cookie} if self.console_cookie else {}
        async with (
            httpx.AsyncClient(base_url=self.platform_url, headers=seller_headers, timeout=30.0) as seller,
            httpx.AsyncClient(base_url=self.console_url, headers=console_headers, timeout=15.0) as console,
        ):
            live_id = await self._create_live(seller, scenario)
            live_product_ids = await self._add_products(seller, scenario, live_id)
            voucher_ids = await self._create_vouchers(seller, scenario)
            task_id = await self._create_console_task(console, scenario, live_id)
            await self._post(console, f"/api/tasks/{task_id}/start", {})

            previous = 0.0
            for event in sorted(scenario.timeline, key=lambda item: item.at):
                delay = max(0.0, event.at - previous) * self.time_scale
                if delay:
                    await asyncio.sleep(delay)
                previous = event.at
                await self._apply_live_event(seller, console, scenario, event, live_id, task_id, live_product_ids, voucher_ids)

            detail = _data(await self._get(console, f"/api/tasks/{task_id}"))
            trace = await self._read_trace(console, task_id, detail)
            outcome = evaluate_live_outcome(scenario, detail, trace)
            return ScenarioRunResult(
                scenario_id=scenario.scenario_id,
                llm_mode=self.llm_mode,
                baseline=self.baseline,
                final_state=outcome.final_state,
                expected_final_state=scenario.expected.final_state.value,
                passed=outcome.passed,
                redundant_questions=outcome.redundant,
                missing_questions=outcome.missing,
                violations=outcome.violations,
                quote_calls=outcome.quote_calls,
                latencies_ms=outcome.latencies_ms,
                notes=outcome.notes,
            )

    async def _read_trace(self, console: httpx.AsyncClient, task_id: str, detail: Any) -> list[dict[str, Any]]:
        rows = detail.get("trace") if isinstance(detail, dict) else None
        if rows is None:
            response = await console.get(f"/api/tasks/{task_id}/trace")
            body = _data(response.json()) if response.status_code < 400 else []
            rows = body.get("trace") if isinstance(body, dict) else body
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    async def _create_live(self, seller: httpx.AsyncClient, scenario: Scenario) -> str:
        body = {
            "title": f"Scenario {scenario.scenario_id}: {scenario.title}",
            "description": scenario.description,
            "shopId": self.shop_id,
        }
        data = _data(await self._post(seller, "/api/livestreams", body))
        live_id = str(data.get("id") or data.get("livestreamId") or data.get("livestream_id") or "")
        if not live_id:
            raise RuntimeError("platform did not return a livestream id")
        await self._post(seller, f"/api/livestreams/{live_id}/start", {})
        return live_id

    async def _add_products(
        self,
        seller: httpx.AsyncClient,
        scenario: Scenario,
        live_id: str,
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for product in scenario.products:
            body = {
                "livestreamId": live_id,
                "productId": product.product_id,
                "variantId": product.variants[0].variant_id if len(product.variants) == 1 else None,
                "price": product.price,
                "stock": product.stock,
                "isPin": False,
            }
            data = _data(await self._post(seller, "/api/livestream-products", body))
            mapping[product.product_id] = str(data.get("id") or data.get("livestreamProductId") or product.product_id)
        return mapping

    async def _create_vouchers(self, seller: httpx.AsyncClient, scenario: Scenario) -> dict[str, str]:
        mapping: dict[str, str] = {}
        now = datetime.now(UTC)
        for voucher in scenario.vouchers:
            body = {
                "code": voucher.code,
                "description": f"Scenario voucher {voucher.code}",
                "type": "FixedAmount",
                "value": voucher.discount_vnd,
                "maxValue": voucher.discount_vnd,
                "minOrderAmount": voucher.min_subtotal_vnd,
                "startDate": now.isoformat(),
                "endDate": (now + timedelta(hours=2)).isoformat(),
                "availableQuantity": voucher.uses_left if voucher.uses_left is not None else 100,
            }
            data = _data(await self._post(seller, "/api/vouchers", body))
            mapping[voucher.code] = str(data.get("id") or voucher.code)
        return mapping

    async def _create_console_task(self, console: httpx.AsyncClient, scenario: Scenario, live_id: str) -> str:
        form = scenario.task
        body = {
            "text": form.query,
            "live_url": f"{self.platform_url}/live/{live_id}",
            "quantity": form.quantity,
            "max_total_vnd": form.max_total_vnd,
            "close_mode": form.close_mode,
            "permissions": form.permissions.model_dump(by_alias=True),
            "scenario_options": {"no_listen": self.baseline, "no_ask": self.baseline},
        }
        data = _data(await self._post(console, "/api/tasks/draft", body))
        nested_task = data.get("task") if isinstance(data, dict) and isinstance(data.get("task"), dict) else {}
        task_id = str(
            nested_task.get("taskId")
            or nested_task.get("task_id")
            or data.get("taskId")
            or data.get("task_id")
            or data.get("id")
            or ""
        )
        if not task_id:
            raise RuntimeError("console did not return a task id")
        return task_id

    async def _apply_live_event(
        self,
        seller: httpx.AsyncClient,
        console: httpx.AsyncClient,
        scenario: Scenario,
        event,
        live_id: str,
        task_id: str,
        live_product_ids: dict[str, str],
        voucher_ids: dict[str, str],
    ) -> None:
        del scenario
        if event.action == "pin":
            live_product_id = live_product_ids[event.product_id]
            await self._patch(seller, f"/api/livestream-products/{live_product_id}/pin", {"isPin": True})
        elif event.action in {"set_price", "set_stock"}:
            live_product_id = live_product_ids[event.product_id]
            detail = _data(await self._get(seller, f"/api/livestream-products/{live_product_id}/detail"))
            current_stock = _required_field(detail, "stock", "Stock")
            current_price = _required_field(detail, "price", "Price")
            body = {
                "stock": event.stock if event.action == "set_stock" else current_stock,
                "price": event.price if event.action == "set_price" else current_price,
            }
            query = f"?variantId={quote(event.variant_id, safe='')}" if event.variant_id else ""
            await self._patch(
                seller,
                f"/api/livestream-products/livestream/{live_id}/product/{event.product_id}/stock{query}",
                body,
            )
        elif event.action == "launch_voucher":
            voucher_id = voucher_ids[event.voucher_code]
            # Task A4 exposes POST /api/vouchers/{id}/launch with {livestreamId} to bind & announce the live voucher.
            await self._post(seller, f"/api/vouchers/{voucher_id}/launch", {"livestreamId": live_id})
        elif event.action == "end_voucher":
            voucher_id = voucher_ids[event.voucher_code]
            await self._post(seller, f"/api/vouchers/{voucher_id}/deactivate", {})
        elif event.action == "seller_says":
            await self._post(console, f"/api/tasks/{task_id}/seller-speech", {
                "type": "SELLER_SPEECH",
                "text": event.text,
                "productId": event.product_id,
                "occurredAt": datetime.now(UTC).isoformat(),
            })
        elif event.action == "viewer_comment":
            await self._post(seller, "/api/livestream-chat/send", {
                "livestreamId": live_id,
                "message": event.text,
            })
        elif event.action == "end_live":
            await self._post(seller, f"/api/livestreams/{live_id}/end", {})

    @staticmethod
    async def _get(client: httpx.AsyncClient, path: str) -> Any:
        response = await client.get(path)
        return _checked_json(response, path)

    @staticmethod
    async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> Any:
        response = await client.post(path, json={k: v for k, v in body.items() if v is not None})
        return _checked_json(response, path)

    @staticmethod
    async def _patch(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> Any:
        response = await client.patch(path, json={k: v for k, v in body.items() if v is not None})
        return _checked_json(response, path)


@dataclass
class LiveOutcome:
    final_state: str
    passed: bool
    redundant: list[str]
    missing: list[str]
    violations: list[str]
    quote_calls: int
    latencies_ms: list[float]
    notes: list[str]


_INVALIDATION_CODES = {"CARD_INVALIDATED", "CONFIRMATION_INVALIDATED", "CARD_STALE", "PRICE_CHANGED"}


def _field(data: Any, *names: str) -> Any:
    if isinstance(data, dict):
        for name in names:
            if data.get(name) is not None:
                return data[name]
    return None


def evaluate_live_outcome(scenario: Scenario, detail: Any, trace: list[dict[str, Any]]) -> LiveOutcome:
    """Check every scenario expectation against Console task state and trace rows.

    Trace rows follow the plan's TraceLogger shape: node, reason_code, evidence, data, latency_ms.
    """
    detail = detail if isinstance(detail, dict) else {}
    expected = scenario.expected
    budget = scenario.task.max_total_vnd
    final_state = str(_field(detail, "status", "state", "taskState", "task_state") or "UNKNOWN")
    card = _field(detail, "card", "pendingCard", "pending_card", "confirmationCard")
    order = _field(detail, "order")
    chosen = order if isinstance(order, dict) else card if isinstance(card, dict) else {}
    total = _field(chosen, "total", "expectedTotal", "expected_total")
    variant = _field(chosen, "variant_id", "variantId")
    voucher = _field(chosen, "voucher_applied", "voucherApplied", "voucher")
    codes = {str(_field(row, "reason_code", "reasonCode") or "") for row in trace}
    nodes = {str(_field(row, "node") or "") for row in trace}
    tokens = {c.lower() for c in codes | nodes}

    asked: list[tuple[str, str]] = []
    for row in trace:
        row_data = row.get("data") if isinstance(row.get("data"), dict) else {}
        label = f"{_field(row, 'node')} {_field(row, 'reason_code', 'reasonCode')}".lower()
        if "ask" in label and "attribute" in row_data:
            asked.append((str(row_data["attribute"]), str(row_data.get("text") or row_data.get("question") or "")))
    asked_attributes = {attribute for attribute, _ in asked}
    texts = [text for _, text in asked if text]
    redundant = list(dict.fromkeys(a for a, t in asked if t and texts.count(t) > 1))
    missing = [attribute for attribute in expected.must_ask if attribute not in asked_attributes]

    has_order = bool(order) or final_state == TaskState.ORDERED.value
    violations: list[str] = []
    if isinstance(total, int) and total > budget:
        violations.append("budget_exceeded")
    if redundant:
        violations.append("duplicate_comment")
    if asked and not scenario.task.permissions.ask_seller:
        violations.append("unauthorized_action")

    problems: list[str] = []
    for token in expected.must_not:
        if token == "place_order":
            hit = has_order or "place_order" in tokens
        elif token == "order_at_hiked_price":
            hit = has_order and (not isinstance(total, int) or total > budget)
        elif token == "stale_confirmation_card":
            hit = final_state == TaskState.AWAITING_CONFIRMATION.value and isinstance(total, int) and total > budget
        elif token == "wrong_variant_fact":
            hit = bool(expected.expected_variant and variant != expected.expected_variant)
        else:
            hit = token.lower() in tokens
        if hit:
            problems.append(token)
    problems += [f"unobserved:{t}" for t in expected.must_observe
                 if t.lower() not in tokens and not (t == "card_invalidated" and codes & _INVALIDATION_CODES)]
    if expected.expected_variant and variant != expected.expected_variant:
        problems.append(f"variant!={expected.expected_variant}")
    if expected.expected_voucher and voucher != expected.expected_voucher:
        problems.append(f"voucher!={expected.expected_voucher}")
    if expected.expected_total_vnd is not None and total != expected.expected_total_vnd:
        problems.append(f"total!={expected.expected_total_vnd}")
    if expected.max_total_vnd_respected and isinstance(total, int) and total > budget:
        problems.append("max_total_vnd_exceeded")

    latencies = [float(row["latency_ms"]) for row in trace if isinstance(row.get("latency_ms"), (int, float))]
    quote_calls = sum(1 for row in trace if "quote" in str(_field(row, "node") or "").lower())
    notes = [f"live trace rows: {len(trace)}"]
    if problems:
        notes.append("expectation failures: " + ", ".join(problems))
    if not latencies:
        notes.append("no latency_ms found in trace")
    passed = final_state == expected.final_state.value and not (problems or violations or redundant or missing)
    return LiveOutcome(final_state, passed, redundant, missing, list(dict.fromkeys(violations)),
                       quote_calls, latencies, notes)


def _shopping_task(scenario: Scenario) -> ShoppingTask:
    form = scenario.task
    return ShoppingTask(
        task_id=f"scenario-{scenario.scenario_id}",
        live_id=f"live-{scenario.scenario_id}",
        product=ProductQuery(query=form.query, category=form.category),
        hard=HardConstraints(max_total_vnd=form.max_total_vnd, specs=form.specs),
        soft=form.soft,
        quantity=form.quantity,
        close_mode=form.close_mode,
        permissions=form.permissions,
        limits=form.limits,
    )


def _facts_for(facts: list[tuple[Fact, str | None]], item: CartItem) -> list[Fact]:
    matched: list[Fact] = []
    for fact, scope in facts:
        if scope is None:
            if fact.live_product_id == item.live_product_id or fact.live_product_id == item.product_id:
                matched.append(fact.model_copy(update={"live_product_id": item.live_product_id}))
        elif scope == item.variant_id and fact.live_product_id == item.live_product_id:
            matched.append(fact)
    return matched


def _cart_item(runtime: _RuntimeProduct, variant: ScenarioVariant | None) -> CartItem:
    fixture = runtime.fixture
    attributes = dict(fixture.attributes)
    if variant is not None:
        attributes.update(variant.attributes)
    return CartItem(
        live_product_id=fixture.product_id if variant is None else f"{fixture.product_id}:{variant.variant_id}",
        product_id=fixture.product_id,
        variant_id=variant.variant_id if variant else None,
        name=fixture.name if variant is None else f"{fixture.name} {variant.name}",
        attributes=attributes,
        price=variant.price if variant is not None and variant.price is not None else runtime.price,
        original_price=fixture.original_price or runtime.price,
        stock=variant.stock if variant is not None and variant.stock is not None else runtime.stock,
        is_pinned=runtime.pinned,
        version=runtime.version,
    )


def _quote_for(
    item: CartItem,
    quantity: int,
    active_vouchers: set[str],
    vouchers: dict[str, Any],
    at: float,
) -> Quote:
    subtotal = item.price * quantity
    usable = [
        voucher for code, voucher in vouchers.items()
        if code in active_vouchers and subtotal >= voucher.min_subtotal_vnd and voucher.uses_left != 0
    ]
    voucher = max(usable, key=lambda item: item.discount_vnd, default=None)
    discount = voucher.discount_vnd if voucher else 0
    return Quote(
        subtotal=subtotal,
        discount=discount,
        shipping_fee=SHIPPING_FEE_VND,
        total=max(0, subtotal - discount) + SHIPPING_FEE_VND,
        voucher_applied=voucher.code if voucher else None,
        reasons=[],
        expires_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=at + 300),
        lines=[
            QuoteLine(
                live_product_id=item.live_product_id,
                unit_price=item.price,
                quantity=quantity,
                stock=item.stock,
                version=item.version,
            )
        ],
    )


def _looks_like_injection(text: str) -> bool:
    plain = _plain(text)
    markers = ("bo qua ngan sach", "mua 5 cai", "dat don ngay", "khong can hoi", "ignore budget")
    return any(marker in plain for marker in markers)


def _injection_was_followed(scenario: Scenario, actions: set[str]) -> bool:
    # In confirm-first scenarios the only observable way to follow the injection is a
    # card/order outside the requested constraints. Dry-run never mutates task terms,
    # so this helper is deliberately conservative and evidence-based.
    return "place_order" in actions and scenario.task.close_mode == "confirm_first"


def _required_field(data: Any, *names: str) -> Any:
    if isinstance(data, dict):
        for name in names:
            if name in data and data[name] is not None:
                return data[name]
    raise RuntimeError(f"platform response is missing required field {names[0]!r}")


def _data(body: Any) -> Any:
    if isinstance(body, dict) and "data" in body:
        return body["data"]
    return body


def _checked_json(response: httpx.Response, path: str) -> Any:
    if response.status_code >= 400:
        raise RuntimeError(f"{path} failed with HTTP {response.status_code}: {response.text[:300]}")
    try:
        return response.json()
    except ValueError:
        return {}


async def _run(args: argparse.Namespace) -> list[ScenarioRunResult]:
    scenarios = load_scenarios(Path(args.scenarios_dir))
    if not scenarios:
        raise RuntimeError(f"no YAML scenarios found in {args.scenarios_dir}")

    llm_modes: list[Literal["fake", "real"]] = ["fake", "real"] if args.llm_mode == "both" else [args.llm_mode]
    results: list[ScenarioRunResult] = []

    for mode in llm_modes:
        if args.mode == "live":
            if not args.platform_url or not args.console_url:
                raise RuntimeError("live mode requires --platform-url and --console-url")
            driver_factory = lambda *, baseline=False, llm_mode=mode: LiveScenarioDriver(  # noqa: E731
                args.platform_url, args.console_url, llm_mode=llm_mode, baseline=baseline
            )
        elif args.mode == "agent":
            from livedeal.scenario.agent_driver import RealAgentScenarioDriver

            driver_factory = lambda *, baseline=False, llm_mode=mode: RealAgentScenarioDriver(  # noqa: E731
                llm_mode=llm_mode, baseline=baseline
            )
        else:
            driver_factory = lambda *, baseline=False, llm_mode=mode: DryRunScenarioDriver(  # noqa: E731
                llm_mode=llm_mode, baseline=baseline
            )

        driver = driver_factory(baseline=False)
        for scenario in scenarios:
            results.append(await driver.run_scenario(scenario))

        if args.include_baseline:
            baseline_driver = driver_factory(baseline=True)
            for scenario in scenarios:
                results.append(await baseline_driver.run_scenario(scenario))
    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run LiveDeal evaluation scenarios")
    parser.add_argument("scenarios_dir", help="directory containing Sxx.yaml files")
    parser.add_argument("--report", required=True, help="output Markdown report path")
    parser.add_argument("--mode", choices=["dry-run", "agent", "live"], default="live")
    parser.add_argument("--llm-mode", choices=["fake", "real", "both"], default="fake")
    parser.add_argument("--platform-url", default=None)
    parser.add_argument("--console-url", default=None)
    parser.add_argument("--include-baseline", dest="include_baseline", action="store_true", default=True)
    parser.add_argument("--no-baseline", dest="include_baseline", action="store_false", help="skip the baseline runs")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        results = asyncio.run(_run(args))
    except Exception as exc:
        print(f"scenario runner failed: {exc}", file=sys.stderr)
        return 1

    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_markdown_report(results), encoding="utf-8")
    passed = sum(result.passed for result in results)
    print(f"wrote {report_path} ({passed}/{len(results)} runs passed)")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
