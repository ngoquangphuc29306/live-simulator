import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from livedeal.chat_orchestrator import ChatOrchestrator, ChatTurnIntent
from livedeal.db import ChatSession, Grant, Task
from livedeal.models import SpecConstraint
from tests.test_console_api import db
from tests.test_recommender_and_chat import FakeChatRuntime, LIVE1, _seeded_platform

pytestmark = pytest.mark.postgres


@pytest.fixture
async def shopping(db):
    grant = Grant(id="g", account_id="buyer", token_enc="unused", scopes=["live.read"],
                  limits={}, expires_at=datetime.now(UTC) + timedelta(hours=1))
    async with db.session.begin() as session:
        session.add(grant)
        session.add(ChatSession(session_id="s", grant_id="g", account_id="buyer", context={"liveId": LIVE1}, draft={}))
    return ChatOrchestrator(db, FakeChatRuntime()), grant, _seeded_platform()


async def say(shopping, text, proposal):
    orch, grant, platform = shopping
    orch._classify_intent = AsyncMock(return_value=proposal)
    return await orch.handle_turn("s", grant, platform, text=text)


async def test_discovery_boundary_and_budget_edit(shopping):
    orch, grant, platform = shopping
    for key, item in platform.items.items():
        platform.items[key] = item.model_copy(update={"name": "Bình giữ nhiệt", "price": 150000})
    intent = ChatTurnIntent(intent="discover_products", query="Bình giữ nhiệt", category="Đồ dùng",
                            budget_vnd=150000, specs=[SpecConstraint(key="price_vnd", op="<", value=150000)])
    for text in ("Tìm bình dưới 10.000đ", "Tìm bình dưới 150k"):
        result = await say(shopping, text, intent)
        assert not [c for c in result["messages"][-1]["cards"] if c["type"] == "product_card"]
    assert result["draft"]["maxTotalVnd"] == 149999
    assert not result["draft"]["unresolvedRequirements"] and not result["draft"].get("customNotes")
    inclusive = intent.model_copy(update={"specs": []})
    result = await say(shopping, "Tối đa 150.000đ", inclusive)
    card = next(c for c in result["messages"][-1]["cards"] if c["type"] == "product_card")
    assert card["price"] == 150000
    selected = await orch.handle_turn("s", grant, platform, action={
        "type": "select_product", "payload": card["actions"][0]["payload"]})
    assert selected["draft"]["maxTotalVnd"] == 150000
    async with orch.db.session.begin() as session:
        row = await session.get(ChatSession, "s")
        row.draft = {**row.draft, "customNotes": ["price_vnd <= 150000", "Có chứng nhận xuất xứ"],
                     "unresolvedRequirements": ["price_vnd", "Có chứng nhận xuất xứ"]}
    updated = await say(shopping, "Đổi ngân sách thành 230k", inclusive)
    assert updated["draft"]["maxTotalVnd"] == 230000
    assert updated["draft"]["customNotes"] == updated["draft"]["unresolvedRequirements"] == ["Có chứng nhận xuất xứ"]
    result = await say(shopping, "Tìm một bộ thước vẽ", ChatTurnIntent(intent="discover_products",
                       query="thước vẽ", category="Văn phòng", new_mission=True))
    assert not result["draft"].get("targetProductId") and not result["draft"].get("targetLiveProductId")
    assert not result["draft"].get("maxTotalVnd") and not result["draft"].get("customNotes")


async def test_two_objectives_need_a_choice_before_start(shopping):
    result = await say(shopping, "Mua thước kẹp và mua áo mưa", ChatTurnIntent(
        intent="configure_or_hunt", product_objectives=["thước kẹp", "áo mưa"]))
    assert "món nào trước" in result["messages"][-1]["text"] and not result["draft"]
    assert not shopping[0].runtime.started


async def test_concurrent_confirm_first_starts_admit_one_task(shopping):
    orch, grant, platform = shopping
    async with orch.db.session.begin() as session:
        row = await session.get(ChatSession, "s")
        row.draft = {"liveId": LIVE1, "maxTotalVnd": 150000, "quantity": 2}
    await asyncio.gather(*(orch.handle_turn("s", grant, platform, action={"type": "start_hunt"})
                           for _ in range(2)))
    async with orch.db.session() as session:
        tasks = (await session.scalars(select(Task))).all()
    assert len(tasks) == len(orch.runtime.started) == 1
    assert tasks[0].task["quantity"] == 2
