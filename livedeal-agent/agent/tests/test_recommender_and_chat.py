"""Tests for KOL/KOC recommender, conversational orchestrator loop, LiveHunt Client API (/api/v1/*), and SDK serving."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from livedeal.chat_orchestrator import build_worker_state_message
from livedeal.config import Settings
from livedeal.console_api import create_app
from livedeal.db import Base
from livedeal.models import CartItem, FavoriteCreator, GrantInfo, Live
from livedeal.recommender import rank_lives, recommend_products_in_lives
from tests.fakes import FakePlatform

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE1 = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
LIVE2 = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6c"
SHOP1 = "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e"
SHOP2 = "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2f"
HOST1 = "4c2e1f7a-9b3d-4e6f-8a1c-2d3e4f5a6b7c"
HOST2 = "4c2e1f7a-9b3d-4e6f-8a1c-2d3e4f5a6b7d"
AF500_ID = "a1000000-0000-4000-8000-000000000002"


class _AsyncSessionAdapter:
    """Thin async wrapper around stdlib SQLite SQLAlchemy session for fast isolated tests."""

    def __init__(self, sync_session):
        self._s = sync_session

    async def get(self, model, pk):
        return self._s.get(model, pk)

    def add(self, obj):
        self._s.add(obj)

    async def flush(self):
        self._s.flush()

    async def scalars(self, stmt):
        return self._s.scalars(stmt)

    async def execute(self, stmt):
        return self._s.execute(stmt)


class _SessionFactoryAdapter:
    def __init__(self, maker):
        self._maker = maker

    @asynccontextmanager
    async def __call__(self):
        with self._maker() as s:
            yield _AsyncSessionAdapter(s)

    @asynccontextmanager
    async def begin(self):
        with self._maker.begin() as s:
            yield _AsyncSessionAdapter(s)


class InMemoryTestDatabase:
    """Runs real SQLAlchemy ORM tables from livedeal.db against stdlib in-memory SQLite."""

    def __init__(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self._maker = sessionmaker(self.engine, expire_on_commit=False)
        self.session = _SessionFactoryAdapter(self._maker)

    async def init(self) -> None:
        Base.metadata.create_all(self.engine)

    async def close(self) -> None:
        self.engine.dispose()


class FakeChatRuntime:
    def __init__(self):
        self.started = []
        self.actions = []
        self.states: dict[str, dict] = {}

    async def parse_request(self, text, max_total_vnd):
        raise AssertionError("legacy form parse should not be called by chatbot")

    async def start(self, task, grant_id, deadline_at):
        self.started.append(task)
        self.states[task.task_id] = {"status": "WATCHING", "candidate": task.product.query}

    async def submit_user_action(self, task_id, payload):
        self.actions.append((task_id, payload))
        if payload.get("type") == "USER_STOPPED":
            self.states[task_id] = {"status": "ENDED"}

    async def get_state(self, task_id):
        return self.states.get(task_id)


def _seeded_platform() -> FakePlatform:
    plat = FakePlatform(now=lambda: T0)
    plat.extra_lives = [
        Live(
            live_id=LIVE2,
            shop_id=SHOP2,
            shop_name="Tech Studio KOC",
            host_id=HOST2,
            host_name="Minh Tech KOC",
            title="Lịch live tối nay sale tai nghe & nồi chiên",
            status="scheduled",
            scheduled_start_time=T0 + timedelta(hours=1),
            tags=["tech", "noi-chien"],
        )
    ]
    plat.extra_carts[LIVE2] = [
        CartItem(
            live_product_id="a2000000-0000-4000-8000-000000000001",
            product_id="b2000000-0000-4000-8000-000000000001",
            name="Nồi chiên không dầu Pro 6L",
            category="Gia dụng",
            attributes={"capacity_liter": 6},
            price=1_350_000,
            original_price=1_750_000,
            stock=10,
            is_pinned=False,
            version=1,
        )
    ]
    return plat


# ---- Recommender tests ----------------------------------------------------

async def test_recommender_boosts_favorite_koc_and_ranks_products():
    plat = _seeded_platform()
    lives = await plat.list_lives()
    fav_minh = [FavoriteCreator(creator_id=HOST2, kind="host", name="Minh Tech KOC", shop_id=SHOP2, shop_name="Tech Studio KOC")]

    ranked = rank_lives(lives, fav_minh, now=T0)
    assert ranked[0].live.live_id == LIVE2
    assert ranked[0].is_favorite_creator is True

    fav_only = rank_lives(lives, fav_minh, now=T0, favorite_only=True)
    assert [r.live.live_id for r in fav_only] == [LIVE2]

    recs = await recommend_products_in_lives(plat, lives, fav_minh, query="nồi chiên", max_total_vnd=1_500_000, now=T0)
    assert recs and all(r.item.price <= 1_500_000 for r in recs)
    assert recs[0].live.live_id == LIVE2  # Favorite KOC + within budget + discount

    watch = await recommend_products_in_lives(plat, lives, fav_minh, query="nồi chiên", max_total_vnd=1_500_000, now=T0, hunt=True)
    above = [r for r in watch if r.item.price > 1_500_000]
    assert above and all("chờ deal" in r.match_reasons[0] for r in above)
    assert watch[:len(recs)] == recs


# ---- Worker-to-Chat message builder ---------------------------------------

def test_build_worker_state_messages_produce_actionable_buttons():
    task_dict = {"taskId": "task_1"}

    approx_msg = build_worker_state_message(task_dict, {
        "status": "ASKING_USER",
        "question_for_user": {
            "question_id": "uq_1",
            "reason_code": "CONFIRM_APPROX_FACT",
            "text": "Người bán nói tầm 5 lít",
            "data": {"observation": {"quote": "tầm 5 lít"}},
        },
    })
    assert approx_msg is not None
    assert [a["payload"]["choice"] for a in approx_msg["actions"]] == ["accept", "reask"]

    ob_msg = build_worker_state_message(task_dict, {
        "status": "ASKING_USER",
        "question_for_user": {
            "question_id": "uq_2",
            "reason_code": "OVER_BUDGET_OPTIONS",
            "text": "Vượt ngân sách 110.000đ",
            "data": {"total": 1_610_000, "delta": 110_000},
        },
    })
    assert ob_msg is not None
    assert any(a["payload"].get("maxTotalVnd") == 1_610_000 for a in ob_msg["actions"])

    card_msg = build_worker_state_message(task_dict, {
        "status": "AWAITING_CONFIRMATION",
        "card": {
            "card_id": "c_1",
            "name": "Nồi chiên AF-500",
            "total": 1_410_000,
            "voucher_applied": "LIVE200K",
            "evidence": ["seller_speech:capacity_liter=5.5 (năm phẩy năm lít)"],
        },
    })
    assert card_msg is not None
    assert card_msg["cards"][0]["type"] == "confirm_card"
    assert [a["actionType"] for a in card_msg["actions"]] == ["confirm_card", "reject_card"]


# ---- End-to-End LiveHunt Client API + Popup Auth + SDK + Loop -------------

async def test_livehunt_chat_api_full_conversational_loop_and_sdk():
    db = InMemoryTestDatabase()
    await db.init()
    plat = _seeded_platform()
    runtime = FakeChatRuntime()
    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
        allowed_embed_origins="http://localhost:3000,https://shop.test",
    )

    async def exchange(_code: str) -> GrantInfo:
        return GrantInfo(
            grant_token="gt-demo",
            account_id="buyer-1",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda _tok: plat)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://agent.test") as client:
        # 1. SDK script, widget page, legacy console page are all served
        assert "Mo:Live" in (await client.get("/")).text
        assert "Mo:Live" in (await client.get("/widget?mode=embed")).text
        assert (await client.get("/console")).status_code == 200
        sdk_resp = await client.get("/sdk/livehunt.js")
        assert sdk_resp.status_code == 200 and "LiveHuntClient" in sdk_resp.text

        # 2. CORS preflight for embedded platform origin works cleanly
        preflight = await client.options(
            "/api/v1/chat/sessions",
            headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"},
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "http://localhost:3000"

        # 3. Unauthenticated status reports connected=False
        assert (await client.get("/api/v1/auth/status")).json()["connected"] is False

        # 4. Popup connect flow issues same-origin postMessage HTML containing Bearer sessionToken
        start = await client.get("/api/connect/start?mode=popup")
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        cb = await client.get("/api/connect/callback", params={"code": "ok", "state": state})
        assert cb.status_code == 200 and "livehunt:connected" in cb.text
        marker = '"sessionToken": "'
        idx = cb.text.index(marker) + len(marker)
        bearer_token = cb.text[idx : cb.text.index('"', idx)]

    # 5. Use a fresh cookie-less HTTP client with ONLY Authorization: Bearer (proves cross-origin SDK works without 3rd-party cookies!)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://agent.test",
        headers={"Authorization": f"Bearer {bearer_token}", "Content-Type": "application/json"},
    ) as sdk_client:
        status = (await sdk_client.get("/api/v1/auth/status")).json()
        assert status["connected"] is True and status["accountId"] == "buyer-1"

        # Create session with live context -> receives context-aware greeting + live product cards
        sess = (await sdk_client.post("/api/v1/chat/sessions", json={"context": {"liveId": LIVE1}})).json()
        sid = sess["sessionId"]
        assert len(sess["messages"]) == 1
        assert any(c["type"] == "product_card" for c in sess["messages"][0]["cards"])

        # Personalize KOL/KOC favorites via API
        fav_res = (await sdk_client.post("/api/v1/me/favorites", json={
            "creatorId": HOST2, "kind": "host", "name": "Minh Tech KOC", "shopId": SHOP2, "shopName": "Tech Studio KOC",
        })).json()
        assert fav_res["added"] is True
        assert len(fav_res["preferences"]["favoriteCreators"]) == 1

        # Discovery respects KOL/KOC favorite ranking
        current_lives = (await sdk_client.get("/api/v1/discovery/lives")).json()["lives"]
        assert [live["liveId"] for live in current_lives] == [LIVE1]
        disc_lives = (await sdk_client.get("/api/v1/discovery/lives?status=live,scheduled")).json()["lives"]
        assert disc_lives[0]["liveId"] == LIVE2
        assert disc_lives[0]["isFavoriteCreator"] is True

        async def discover(payload):
            path = f"/api/v1/chat/sessions/{sid}/messages"
            sent = await sdk_client.post(path, json={"action": {"type": "discover_lives", "payload": payload}})
            assert sent.status_code == 200
            return (await sdk_client.get(path)).json()["messages"][-1]

        current = await discover({})
        assert [card["liveId"] for card in current["cards"]] == [LIVE1]
        plat.live.status = "ended"
        empty = await discover({})
        assert not empty["cards"] and not empty["actions"]
        scheduled = await discover({"status": "scheduled"})
        assert [card["liveId"] for card in scheduled["cards"]] == [LIVE2]
        plat.live.status = "live"

        # Conversational loop: select targeted product -> start hunt -> update budget mid-run -> stop
        turn_sel = (await sdk_client.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {
                "type": "select_product",
                "payload": {
                    "liveId": LIVE1, "shopId": SHOP1, "liveProductId": AF500_ID,
                    "name": "Nồi chiên không dầu AF-500", "price": 1_590_000,
                },
            }
        })).json()
        assert turn_sel["draft"]["targetLiveProductId"] == AF500_ID

        turn_start = (await sdk_client.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "start_hunt", "payload": {}}
        })).json()
        assert len(runtime.started) == 1
        started_task = runtime.started[0]
        assert started_task.interactive_mode is True
        assert started_task.product.target_live_product_id == AF500_ID
        assert turn_start["activeTask"]["taskId"] == started_task.task_id

        # Natural-language budget adjustment mid-run
        await sdk_client.post(f"/api/v1/chat/sessions/{sid}/messages", json={"text": "nâng ngân sách lên 1,7 triệu đi"})
        assert any(p.get("type") == "USER_UPDATE_TASK" and p.get("max_total_vnd") == 1_700_000 for _, p in runtime.actions)

        # Check GET /api/v1/tasks/active discovers the running task
        active_resp = await sdk_client.get("/api/v1/tasks/active")
        assert active_resp.status_code == 200
        assert active_resp.json()["activeTask"]["taskId"] == started_task.task_id

        # Natural-language "ngưng task" stops the task & clears activeTask
        stop_nl = (await sdk_client.post(f"/api/v1/chat/sessions/{sid}/messages", json={"text": "ngưng task đi"})).json()
        assert any(p.get("type") == "USER_STOPPED" for _, p in runtime.actions)
        assert stop_nl["activeTask"] is None
        assert (await sdk_client.get("/api/v1/tasks/active")).json()["activeTask"] is None

        # Start a second task -> stop directly via POST /api/v1/tasks/{id}/stop (independent of chat turn)
        turn_start2 = (await sdk_client.post(f"/api/v1/chat/sessions/{sid}/messages", json={
            "action": {"type": "start_hunt", "payload": {}}
        })).json()
        tid2 = turn_start2["activeTask"]["taskId"]
        direct_stop = (await sdk_client.post(f"/api/v1/tasks/{tid2}/stop", json={"sessionId": sid})).json()
        assert direct_stop["stopped"] is True
        assert direct_stop["activeTask"] is None
        assert direct_stop["message"] is not None
        assert "ngưng" in direct_stop["message"]["text"].lower()

        # Delete favorite via DELETE with Bearer (no JSON body required)
        del_resp = await sdk_client.delete(f"/api/v1/me/favorites/{HOST2}", headers={"Authorization": f"Bearer {bearer_token}"})
        assert del_resp.status_code == 200
        assert del_resp.json()["preferences"]["favoriteCreators"] == []

    await db.close()


def test_format_chat_trace_and_live_activity_visibility():
    from livedeal.chat_api import format_chat_trace
    from livedeal.console_runtime import adapt_state_for_console
    from livedeal.models import CartItem, HardConstraints, Permissions, ProductQuery, Question, ShoppingTask, TaskState, WorldModel

    # 1. Verify all live-watching & shop-reply traces produce clear Vietnamese messages
    assert "phòng live" in (format_chat_trace("perceive", "SNAPSHOT_APPLIED", [], {"live_title": "Sale", "live_status": "live", "pinned_name": "AF-500"}) or "")
    assert "nghe trực tiếp" in (format_chat_trace("listener", "LISTENER_CONNECTED", [], {}) or "")
    assert "hỏi shop" in (format_chat_trace("gateway", "ASK_SELLER_SENT", [], {"text": "Shop ơi, AF-500 mấy lít?"}) or "").lower()
    assert "Shop đã trả lời" in (format_chat_trace("perceive", "SPEECH_FACTS_EXTRACTED", ["s1:5,5 lít"], {"speech_text": "5,5 lít", "answered_question": "mấy lít?"}) or "")
    assert "Đang nghe live" in (format_chat_trace("perceive", "SPEECH_NO_FACTS", ["s2:đợi chị chút"], {"speech_text": "đợi chị chút"}) or "")
    assert "Hết thời gian chờ" in (format_chat_trace("perceive", "TIMER_QUESTION_TIMEOUT", [], {}) or "")
    assert format_chat_trace("act", "ANSWER_SELLER_SUCCESS", [], {"comment_id": "c1", "text": "Để đi làm ạ."}) == "Đã trả lời shop: “Để đi làm ạ.”"
    assert format_chat_trace("act", "ANSWER_SELLER_REJECTED", [], {}) is None

    # 2. Verify adapt_state_for_console exposes live_activity with pending_question countdown & recent speech
    now = datetime.now(UTC)
    item = CartItem(
        live_product_id="lp-1", product_id="p-1", name="Nồi chiên AF-500",
        category="noi_chien_khong_dau", price=1_500_000, original_price=1_800_000,
        stock=5, is_pinned=True, version=1,
    )
    world = WorldModel(live_status="live", pinned="lp-1", cart={"lp-1": item})
    task = ShoppingTask(
        task_id="t-1", live_id="lv-1", shop_id="sh-1", close_mode="confirm_first",
        product=ProductQuery(query="nồi chiên", category="noi_chien_khong_dau", target_live_product_id="lp-1"),
        hard=HardConstraints(max_total_vnd=1_600_000), permissions=Permissions(),
    )
    q = Question(question_id="q-1", live_product_id="lp-1", attribute="capacity_liter", text="Shop ơi, AF-500 mấy lít?", asked_at=now, status="waiting")
    view = adapt_state_for_console({
        "task": task, "world": world, "status": TaskState.WAITING_REPLY,
        "questions": [q], "recent_speech": ["Đợi shop xem lại hộp nha"],
    })
    assert view is not None
    act = view["live_activity"]
    assert act["pinned_name"] == "Nồi chiên AF-500"
    assert act["questions_asked"] == 1 and act["max_questions"] == 3
    assert act["pending_question"]["text"] == "Shop ơi, AF-500 mấy lít?"
    assert act["pending_question"]["timeout_at"] is not None
    assert act["last_seller_speech"] == "Đợi shop xem lại hộp nha"


async def test_personalized_recommender_ranks_categories_specs_budget_and_penalizes_recent_buy():
    from livedeal.models import BuyerPreferences

    plat = _seeded_platform()
    # Add a fashion live with an apparel item matching size M + color đen
    fashion_live = Live(
        live_id="3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a99",
        shop_id="9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d99",
        shop_name="Urban Wear",
        host_id="4c2e1f7a-9b3d-4e6f-8a1c-2d3e4f5a6b99",
        host_name="Minh Fashion",
        title="Xả kho thời trang thu đông",
        status="live",
        tags=["thời trang", "áo khoác"],
    )
    plat.extra_lives.append(fashion_live)
    plat.extra_carts[fashion_live.live_id] = [
        CartItem(
            live_product_id="lp-jacket-1",
            product_id="p-jacket-1",
            name="Áo khoác gió đen",
            category="thoi_trang",
            attributes={"size": "M", "color": "đen"},
            price=450_000,
            original_price=650_000,
            stock=12,
            is_pinned=True,
            version=1,
        )
    ]

    prefs = BuyerPreferences(
        account_id="buyer-p",
        preferred_categories=["Thời trang"],
        default_max_total_vnd=800_000,
        preferred_specs={"size": "M", "color": "đen"},
        recent_purchases=[{"orderId": "ord-old-1", "productId": "p-af-500", "name": "Nồi chiên không dầu AF-500"}],
    )

    lives = await plat.list_lives(status="live,scheduled")
    ranked_lives = rank_lives(lives, [], now=T0, preferences=prefs)
    assert ranked_lives[0].live.live_id == fashion_live.live_id
    assert any("Hợp gu: Thời trang" in r for r in ranked_lives[0].match_reasons)

    recs = await recommend_products_in_lives(plat, lives, [], now=T0, preferences=prefs)
    assert recs[0].item.live_product_id == "lp-jacket-1"
    assert any("Hợp gu: Thời trang" in r for r in recs[0].match_reasons)
    assert any("Khớp thông số đã lưu" in r for r in recs[0].match_reasons)
    assert any("Trong tầm giá quen thuộc" in r for r in recs[0].match_reasons)

    # Recently purchased item gets tagged clearly
    bought = [r for r in recs if r.item.live_product_id == AF500_ID]
    if bought:
        assert any("Bạn đã mua gần đây" in r for r in bought[0].match_reasons)


async def test_personalization_api_chat_memory_category_safe_prefill_and_passive_learning():
    db = InMemoryTestDatabase()
    await db.init()
    plat = _seeded_platform()
    runtime = FakeChatRuntime()
    settings = Settings(
        _env_file=None,
        token_enc_key=Fernet.generate_key().decode(),
        agent_public_url="https://agent.test",
        platform_base_url="https://shop.test",
    )

    async def exchange(_code: str) -> GrantInfo:
        return GrantInfo(
            grant_token="gt-pers",
            account_id="buyer-pers",
            scopes=["live.read", "live.comment", "cart.write", "order"],
            limits={"maxOrderTotalVnd": 2_000_000},
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )

    app = create_app(settings, db, runtime, exchange=exchange, platform=lambda _tok: plat)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://agent.test") as client:
        start = await client.get("/api/connect/start?mode=popup")
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        cb = await client.get("/api/connect/callback", params={"code": "ok", "state": state})
        marker = '"sessionToken": "'
        s_idx = cb.text.index(marker) + len(marker)
        bearer = cb.text[s_idx: cb.text.index('"', s_idx)]
        headers = {"Authorization": f"Bearer {bearer}"}

        # 1. Start session
        sess = (await client.post("/api/v1/chat/sessions", json={}, headers=headers)).json()
        sid = sess["sessionId"]
        assert "preferences" in sess

        denied = await client.post(
            f"/api/v1/chat/sessions/{sid}/messages",
            json={"text": "Nhớ giúp mình không tự động đặt và không dùng MoMo"},
            headers=headers,
        )
        assert denied.json()["preferences"]["defaultCloseMode"] == "confirm_first"
        assert denied.json()["preferences"]["preferredPaymentMethod"] != "MoMo"

        # 2. Natural-language memory via chat (works even without LLM)
        mem = (
            await client.post(
                f"/api/v1/chat/sessions/{sid}/messages",
                json={"text": "Nhớ giúp mình hay mặc size M, màu đen, thích thời trang, ngân sách tầm 900k, ưu tiên Ví MoMo"},
                headers=headers,
            )
        ).json()
        p = mem["preferences"]
        assert "Thời trang" in p["preferredCategories"]
        assert p["defaultMaxTotalVnd"] == 900_000
        assert p["preferredPaymentMethod"] == "MoMo"
        assert p["preferredSpecs"]["size"] == "M"
        assert p["preferredSpecs"]["color"] == "đen"
        assert any(c.get("type") == "profile_card" for m in mem["messages"] for c in m.get("cards", []))

        # 3. View preferences via chat
        view_res = (
            await client.post(
                f"/api/v1/chat/sessions/{sid}/messages",
                json={"text": "Xem hồ sơ của tôi"},
                headers=headers,
            )
        ).json()
        assert any(c.get("type") == "profile_card" for m in view_res["messages"] for c in m.get("cards", []))

        # 4. NEVER silently prefill draft; offer opt-in 1-click suggestion button instead!
        apparel_turn = (
            await client.post(
                f"/api/v1/chat/sessions/{sid}/messages",
                json={"text": "Tìm áo khoác đang live"},
                headers=headers,
            )
        ).json()
        # Draft stays clean until user explicitly clicks the suggestion
        assert apparel_turn["draft"].get("maxTotalVnd") is None
        assert not (apparel_turn["draft"].get("specs") or [])
        # Suggestion action is offered with category-safe specs (size + color + budget)
        apparel_actions = [a for m in apparel_turn["messages"] for a in m.get("actions", [])]
        apply_btn = next((a for a in apparel_actions if a.get("actionType") == "apply_profile_defaults"), None)
        assert apply_btn is not None
        assert apply_btn["payload"]["maxTotalVnd"] == 900_000
        assert {s["key"] for s in apply_btn["payload"]["specs"]} == {"size", "color"}

        # Clicking the suggestion button explicitly applies the saved preferences to draft
        applied = (
            await client.post(
                f"/api/v1/chat/sessions/{sid}/messages",
                json={"action": {"type": "apply_profile_defaults", "payload": apply_btn["payload"]}},
                headers=headers,
            )
        ).json()
        assert applied["draft"]["maxTotalVnd"] == 900_000
        assert {s["key"] for s in applied["draft"].get("specs") or []} == {"size", "color"}

        await client.post(f"/api/v1/chat/sessions/{sid}/messages", headers=headers,
                          json={"action": {"type": "set_budget", "payload": {"maxTotalVnd": 500_000}}})
        replay = await client.post(f"/api/v1/chat/sessions/{sid}/messages", headers=headers,
                                   json={"action": {"type": "apply_profile_defaults", "payload": apply_btn["payload"]}})
        assert replay.json()["draft"]["maxTotalVnd"] == 500_000
        stale = await client.post(f"/api/v1/chat/sessions/{sid}/messages", headers=headers,
                                  json={"action": {"type": "apply_profile_defaults", "payload": {
                                      "closeMode": "auto_order", "specs": [{"key": "size", "op": "==", "value": "XL"}],
                                  }}})
        assert stale.json()["draft"].get("closeMode") != "auto_order"
        assert next(s["value"] for s in stale.json()["draft"]["specs"] if s["key"] == "size") == "M"

        # Reset draft then ask for an air fryer: draft stays clean AND suggestion MUST NOT propose apparel size M!
        await client.post(f"/api/v1/chat/sessions/{sid}/messages", json={"action": {"type": "reset_draft", "payload": {}}}, headers=headers)
        fryer_turn = (
            await client.post(
                f"/api/v1/chat/sessions/{sid}/messages",
                json={"text": "Tìm nồi chiên không dầu"},
                headers=headers,
            )
        ).json()
        assert fryer_turn["draft"].get("maxTotalVnd") is None
        fryer_actions = [a for m in fryer_turn["messages"] for a in m.get("actions", [])]
        fryer_apply = next((a for a in fryer_actions if a.get("actionType") == "apply_profile_defaults"), None)
        assert fryer_apply is not None
        assert fryer_apply["payload"]["maxTotalVnd"] == 900_000
        assert "size" not in {s["key"] for s in fryer_apply["payload"].get("specs") or []}

        # 5. PUT /api/v1/me/preferences form update & DELETE /api/v1/me/preferences/profile keeps favorites intact
        await client.post("/api/v1/me/favorites", json={
            "creatorId": HOST2, "kind": "host", "name": "KOC Linh", "shopId": SHOP2, "shopName": "Shop Linh"
        }, headers=headers)
        put_res = await client.put("/api/v1/me/preferences", json={
            "preferredCategories": ["Gia dụng"],
            "defaultMaxTotalVnd": 1_200_000,
            "preferredPaymentMethod": "COD",
            "defaultCloseMode": "confirm_first",
            "preferredSpecs": {"capacity_liter": 5},
            "merge": False,
        }, headers=headers)
        assert put_res.status_code == 200
        assert put_res.json()["preferredCategories"] == ["Gia dụng"]
        assert put_res.json()["preferredSpecs"] == {"capacity_liter": 5}

        cleared = (await client.delete("/api/v1/me/preferences/profile", headers=headers)).json()
        assert cleared["preferredCategories"] == []
        assert cleared["defaultMaxTotalVnd"] is None
        assert cleared["preferredSpecs"] == {}
        assert len(cleared["favoriteCreators"]) == 1  # favorites preserved

    await db.close()


async def test_passive_learning_from_order_is_idempotent():
    from livedeal.chat_orchestrator import ChatOrchestrator

    db = InMemoryTestDatabase()
    await db.init()
    orch = ChatOrchestrator(db, FakeChatRuntime(), llm=None)

    p1 = await orch.learn_from_order(
        "buyer-learn",
        order_id="ord-1",
        product_id="p-1",
        name="Nồi chiên không dầu AF-500",
        category="noi_chien",
        total_vnd=1_200_000,
        payment_method="MoMo",
        shop_name="Gia Dụng A",
    )
    assert p1.learned_stats["totalOrders"] == 1
    assert p1.learned_stats["avgOrderVnd"] == 1_200_000
    assert p1.preferred_payment_method == "MoMo"
    assert "Gia dụng" in p1.preferred_categories
    assert len(p1.recent_purchases) == 1

    # Duplicate order_id MUST be idempotent
    p2 = await orch.learn_from_order(
        "buyer-learn",
        order_id="ord-1",
        product_id="p-1",
        name="Nồi chiên không dầu AF-500",
        category="noi_chien",
        total_vnd=1_200_000,
        payment_method="MoMo",
        shop_name="Gia Dụng A",
    )
    assert p2.learned_stats["totalOrders"] == 1
    assert len(p2.recent_purchases) == 1

    for i in range(2, 12):
        await orch.learn_from_order("buyer-learn", order_id=f"ord-{i}", total_vnd=100_000)
    before = await orch.get_preferences("buyer-learn")
    replay = await orch.learn_from_order("buyer-learn", order_id="ord-1", total_vnd=1_200_000)
    assert replay.learned_stats == before.learned_stats
    assert replay.recent_purchases == before.recent_purchases

    await db.close()


def test_profile_match_requires_exact_size_and_upper_bound_for_weight():
    from livedeal.recommender import _match_preferred_specs

    item = CartItem(live_product_id="lp", product_id="p", name="Áo size L", category="apparel",
                    attributes={"size": "XL", "weight_kg": 3}, price=100, original_price=100, stock=1, is_pinned=False, version=1)
    prefs = {"size": "L", "weight_kg": 2}
    assert _match_preferred_specs(item, prefs) == []
    for weight in (1, 2):
        item.attributes = {"size": "l", "weight_kg": weight}
        assert _match_preferred_specs(item, prefs) == ["Size L", "Cân nặng ≤ 2kg"]


def test_model_cannot_add_unmentioned_payment_or_auto_order_choices():
    from livedeal.chat_orchestrator import ChatTurnIntent, _extract_preference_patch, _needs_choice_confirmation

    text = "Nhớ giúp mình mặc size M"
    intent = ChatTurnIntent(intent="update_preferences", close_mode="auto_order", preferred_payment_method="MoMo")
    assert _needs_choice_confirmation(text, _extract_preference_patch(text), intent)
