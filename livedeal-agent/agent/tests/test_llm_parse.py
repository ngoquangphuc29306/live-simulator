import asyncio

from langchain_core.messages import AIMessage
from pydantic import BaseModel

from livedeal.llm import (
    KNOWN_SPEC_KEYS,
    PARSE_REQUEST_PROMPT_ID,
    LlmGateway,
    extract_money_amounts_vnd,
    parse_request,
    parse_request_flexible,
)
from livedeal.models import CategorySummary
from tests.fakes import FakeLlm


class _SampleOut(BaseModel):
    value: int


class _FakeRunnable:
    def __init__(self, outcomes: list):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if callable(outcome):
            return await outcome(messages)
        return outcome


class _FakeChatModel:
    def __init__(self, outcomes: list):
        self.runnable = _FakeRunnable(outcomes)

    def with_structured_output(self, schema, include_raw=False):
        return self.runnable


async def test_valid_request_parses_cleanly():
    llm = FakeLlm({
        PARSE_REQUEST_PROMPT_ID: {
            "product_query": "nồi chiên không dầu",
            "category": "noi_chien_khong_dau",
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
            "soft": [{"key": "warranty_months", "op": ">=", "value": 12}],
            "clarifications": [],
        }
    })
    draft = await parse_request(llm, "nồi chiên không dầu ít nhất 5 lít, ưu tiên bảo hành 12 tháng", 1_500_000)
    assert draft.category == "noi_chien_khong_dau"
    assert len(draft.specs) == 1 and draft.specs[0].key == "capacity_liter"
    assert len(draft.soft) == 1 and draft.soft[0].key == "warranty_months"
    assert draft.clarifications == []


async def test_unknown_spec_key_goes_to_clarifications():
    llm = FakeLlm({
        PARSE_REQUEST_PROMPT_ID: {
            "product_query": "nồi chiên không dầu",
            "category": "noi_chien_khong_dau",
            "specs": [
                {"key": "capacity_liter", "op": ">=", "value": 5},
                {"key": "noise_db", "op": "<=", "value": 50},
            ],
            "soft": [{"key": "origin_country", "op": "==", "value": "Đức"}],
            "clarifications": [],
        }
    })
    draft = await parse_request(llm, "nồi chiên ≥ 5 lít, êm dưới 50dB, ưu tiên hàng Đức", 1_500_000)
    assert [s.key for s in draft.specs] == ["capacity_liter"]
    assert draft.soft == []
    assert any("noise_db" in c for c in draft.clarifications)
    assert any("origin_country" in c for c in draft.clarifications)


async def test_llm_none_returns_empty_draft_with_clarification():
    draft = await parse_request(FakeLlm(), "nồi chiên 5 lít", 1_500_000)
    assert draft.product_query == "" and draft.category == "" and draft.specs == []
    assert len(draft.clarifications) == 1


async def test_open_category_and_dynamic_platform_categories_are_not_blocked():
    llm = FakeLlm({
        PARSE_REQUEST_PROMPT_ID: {
            "product_query": "son môi Dior 999",
            "category": "son-moi",
            "specs": [],
            "soft": [],
            "clarifications": [],
        }
    })
    platform_cats = [
        CategorySummary(category_id="c1", name="Nồi chiên không dầu", slug="noi-chien-khong-dau"),
        CategorySummary(category_id="c2", name="Son môi", slug="son-moi"),
    ]
    draft = await parse_request(llm, "tìm son môi Dior 999 dưới 900k", 900_000, available_categories=platform_cats)
    assert draft.category == "son-moi"
    assert draft.product_query == "son môi Dior 999"
    assert draft.clarifications == []
    # Confirm dynamic platform categories from DB were injected into the prompt
    assert "son-moi (Son môi)" in llm.calls[0]["system"]
    assert "noi-chien-khong-dau (Nồi chiên không dầu)" in llm.calls[0]["system"]

    # Even a category outside the current DB list is accepted without blocking buyer intent
    llm_new = FakeLlm({
        PARSE_REQUEST_PROMPT_ID: {
            "product_query": "máy lạnh 1HP",
            "category": "may_lanh",
            "specs": [],
            "soft": [],
            "clarifications": [],
        }
    })
    draft_new = await parse_request(llm_new, "máy lạnh 1HP", 8_000_000, available_categories=platform_cats)
    assert draft_new.category == "may_lanh"
    assert draft_new.clarifications == []


async def test_money_in_text_differs_from_form_is_clarification():
    llm = FakeLlm({
        PARSE_REQUEST_PROMPT_ID: {
            "product_query": "nồi chiên không dầu",
            "category": "noi_chien_khong_dau",
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
            "soft": [],
            "clarifications": [],
        }
    })
    # Different money amount -> clarification
    draft_diff = await parse_request(llm, "nồi chiên ≥ 5 lít dưới 1,2 triệu", 1_500_000)
    assert len(draft_diff.clarifications) == 1

    # Matching money amount -> no clarification
    draft_same = await parse_request(llm, "nồi chiên ≥ 5 lít dưới 1,5 triệu", 1_500_000)
    assert draft_same.clarifications == []


def test_extract_money_amounts_handles_vietnamese_and_ignores_specs():
    assert extract_money_amounts_vnd("dưới 1,5 triệu") == [1_500_000]
    assert extract_money_amounts_vnd("tối đa 1tr2 nha") == [1_200_000]
    assert extract_money_amounts_vnd("tầm 800k hoặc 1.200.000đ") == [800_000, 1_200_000]
    assert extract_money_amounts_vnd("5 lít, nặng dưới 2kg, 1500W, bảo hành 12 tháng, màu đen") == []
    assert "capacity_liter" in KNOWN_SPEC_KEYS


async def test_flexible_parser_uses_dynamic_categories_and_preserves_custom_notes():
    from livedeal.llm import PARSE_FLEXIBLE_PROMPT_ID

    llm = FakeLlm({
        PARSE_FLEXIBLE_PROMPT_ID: {
            "product_query": "áo khoác gió Uniqlo",
            "category": "ao-khoac",
            "specs": [
                {"key": "size", "op": "==", "value": "L"},
                {"key": "waterproof", "op": "==", "value": "có"},
            ],
            "soft": [],
            "custom_notes": ["chống nắng"],
            "max_total_vnd": 650_000,
            "quantity": 1,
        }
    })
    cats = [CategorySummary(category_id="c3", name="Áo khoác", slug="ao-khoac")]
    draft = await parse_request_flexible(llm, "tìm áo khoác gió Uniqlo size L chống nước dưới 650k", available_categories=cats)
    assert draft.category == "ao-khoac"
    assert [s.key for s in draft.specs] == ["size"]
    assert any("waterproof" in n for n in draft.custom_notes)
    assert draft.max_total_vnd == 650_000
    assert "ao-khoac (Áo khoác)" in llm.calls[0]["system"]


def test_validate_chat_action_enforces_state_and_grant_permissions():
    from livedeal.chat_orchestrator import ChatTurnIntent, validate_chat_action
    from livedeal.db import Grant
    from datetime import UTC, datetime, timedelta

    grant_no_order = Grant(
        id="g1",
        account_id="acc1",
        token_enc="x",
        scopes=["live.read", "live.comment"],
        limits={"maxOrderTotalVnd": 1_500_000},
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    active_with_card = {"status": "AWAITING_CONFIRMATION", "card": {"card_id": "c1", "total": 1_200_000}}

    # confirm_card blocked when grant lacks "order" scope
    ok, msg, _ = validate_chat_action(
        ChatTurnIntent(intent="confirm_card"),
        active_state=active_with_card,
        active_task_id="t1",
        grant=grant_no_order,
    )
    assert not ok and msg and "order" in msg

    # confirm_card blocked when no active card exists
    grant_full = Grant(
        id="g2",
        account_id="acc1",
        token_enc="x",
        scopes=["live.read", "live.comment", "order"],
        limits={"maxOrderTotalVnd": 1_500_000},
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    ok_nocard, _, _ = validate_chat_action(
        ChatTurnIntent(intent="confirm_card"),
        active_state={"status": "WATCHING"},
        active_task_id="t1",
        grant=grant_full,
    )
    assert not ok_nocard

    # update_running_task blocked when proposed budget exceeds grant maxOrderTotalVnd
    ok_over, msg_over, _ = validate_chat_action(
        ChatTurnIntent(intent="update_running_task", budget_vnd=2_000_000),
        active_state={"status": "WATCHING"},
        active_task_id="t1",
        grant=grant_full,
    )
    assert not ok_over and msg_over and "vượt giới hạn" in msg_over

    # Valid confirm_card with active card + order scope passes
    ok_valid, _, _ = validate_chat_action(
        ChatTurnIntent(intent="confirm_card"),
        active_state=active_with_card,
        active_task_id="t1",
        grant=grant_full,
    )
    assert ok_valid


async def test_llm_gateway_retries_once_and_records_trace():
    traces = []
    raw_msg = AIMessage(content="", usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
    model = _FakeChatModel([
        RuntimeError("transient"),
        {"raw": raw_msg, "parsed": _SampleOut(value=42), "parsing_error": None},
    ])
    gw = LlmGateway(model, timeout_s=1.0, trace_cb=traces.append)
    out = await gw.json("test_prompt", "sys", "usr", _SampleOut)
    assert out == _SampleOut(value=42)
    assert model.runnable.calls == 2
    assert traces[0]["prompt_id"] == "test_prompt"
    assert traces[0]["tokens"]["total_tokens"] == 15
    assert traces[0]["ok"] is True


async def test_llm_gateway_returns_none_after_timeout_and_retry():
    async def hang(_messages):
        await asyncio.sleep(5)

    model = _FakeChatModel([hang, hang])
    gw = LlmGateway(model, timeout_s=0.05)
    out = await gw.json("slow_prompt", "sys", "usr", _SampleOut)
    assert out is None
    assert model.runnable.calls == 2
    assert gw.last_trace is not None and gw.last_trace["ok"] is False
