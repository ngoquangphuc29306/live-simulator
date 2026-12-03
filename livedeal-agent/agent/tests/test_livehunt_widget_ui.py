"""Run with uv run --with playwright pytest -q tests/test_livehunt_widget_ui.py.

Uses installed Chrome by default. Set LIVEHUNT_BROWSER_CHANNEL=chromium for
a Playwright-managed Chromium installation.
"""
import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
STATIC = Path(__file__).resolve().parents[1] / "livedeal" / "static"


@pytest.fixture(scope="module")
def browser():
    policy = asyncio.get_event_loop_policy()
    try:
        # Chrome needs subprocess support, while the DB tests use a selector loop.
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        with pw.sync_playwright() as runner:
            browser = runner.chromium.launch(channel=os.getenv("LIVEHUNT_BROWSER_CHANNEL", "chrome"))
            yield browser
            browser.close()
    finally:
        asyncio.set_event_loop_policy(policy)


@pytest.mark.parametrize("embed", [False, True], ids=["standalone", "embed"])
def test_workspace(browser, embed):
    context = browser.new_context(viewport={"width": 390 if embed else 1280, "height": 800})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    messages = [{
        "id": 1, "role": "assistant", "text": "Xin chào! Mình là **Mo:Live**.",
        "cards": [{"type": "product_card", "name": "Nồi AF-500", "price": 1500000,
                   "stock": 3, "attributes": {"capacity_liter": 5.5, "warranty_months": 12,
                   "material": "Inox", "internal_vendor_id": "secret-id", "color": {"raw": "internal"},
                   "size": ["internal"], "power_w": None},
                   "reasons": ["Giá hiện tại vượt mức yêu cầu · chờ deal đủ điều kiện", "rank_boost", {"unexpected": 1}, "Đang ghim trên live"]},
                  {"type": "live_card", "title": "Live gia dụng", "status": "live",
                   "reasons": ["Nội dung tự do", "debug_score", "Đang phát trực tiếp"]}],
    }]

    active_buyer = "sample-buyer"

    def route(request):
        nonlocal active_buyer
        path = urlsplit(request.request.url).path
        if path == "/host":
            return request.fulfill(content_type="text/html", body=(
                '<iframe title="Widget" style="width:100%;height:740px;border:0" '
                'src="/widget?mode=embed"></iframe>'))
        if path in ("/", "/widget"):
            return request.fulfill(path=STATIC / "widget.html", content_type="text/html; charset=utf-8")
        if path.startswith("/static/"):
            return request.fulfill(path=STATIC / Path(path).name)
        if path == "/api/v1/auth/status":
            return request.fulfill(json={"connected": True, "accountId": active_buyer, "hasDefaultAddress": True})
        if path == "/api/v1/auth/accounts":
            return request.fulfill(json={"accounts": ["second-buyer"]})
        if path == "/api/v1/auth/switch":
            assert request.request.post_data_json == {"accountId": "second-buyer"}
            active_buyer = "second-buyer"
            return request.fulfill(json={"accountId": active_buyer})
        if path == "/api/v1/chat/sessions":
            return request.fulfill(json={"sessionId": "sample", "messages": messages})
        if path.endswith("/stream"):
            return request.fulfill(content_type="text/event-stream", body=": ready\n\n")
        if path.startswith("/api/"):
            return request.fulfill(json={"orders": [], "items": [], "hasScope": True, "creators": []})
        return request.abort()

    context.route("**/*", route)
    try:
        page.goto("http://livehunt.test/host" if embed else "http://livehunt.test/")
        ui = page.frame_locator("iframe") if embed else page
        expect = pw.expect
        expect(ui.locator("#messages .bubble")).to_have_text("Xin chào! Mình là Mo:Live.")
        expect(ui.locator(".brand-wordmark")).to_have_attribute("alt", "Mo:Live")
        expect(ui.locator("#reset-btn")).to_have_text("Đặt lại yêu cầu mua sắm")
        ui.locator("#account-menu summary").click()
        expect(ui.locator("#account-identity")).to_contain_text("sample-buyer")
        expect(ui.locator("#conn-text")).to_be_visible()
        ui.locator("#account-menu summary").click()
        expect(ui.locator(".brand-wordmark")).to_have_js_property("naturalWidth", 451)
        avatar = ui.locator(".msg-avatar").first
        expect(avatar).to_have_js_property("naturalWidth", 320)
        expect(avatar).to_have_css("border-radius", "50%")
        expect(ui.locator(".card-row").first.locator(".tag-row .tag")).to_have_text([
            "Giá hiện tại vượt mức yêu cầu · chờ deal đủ điều kiện", "Đang ghim trên live", "Dung tích: 5,5 lít", "Bảo hành: 12 tháng", "Chất liệu: Inox"])
        expect(ui.locator(".card-row").nth(1).locator(".tag-row .tag")).to_have_text(["Đang phát trực tiếp"])
        expect(ui.locator("#messages")).to_contain_text("chờ deal đủ điều kiện")
        expect(ui.locator("#workspace")).to_contain_text("Mỗi nhiệm vụ theo dõi một mục tiêu mua sắm")
        expect(ui.locator("#workspace")).to_have_attribute("data-drawer", "closed" if embed else "sdk")
        if embed:
            ui.locator("#tools-toggle").click()
        expect(ui.locator("#side-pane .panel-nav button")).to_have_count(4)
        chat = ui.locator("#chat-pane").bounding_box()
        header = ui.locator(".topbar").bounding_box()
        assert abs(chat["y"] - header["y"] - header["height"]) <= 1
        for mode, button, panel in [("orders", "toggle-orders-btn", "orders-panel"),
                                    ("profile", "toggle-profile-btn", "profile-panel"),
                                    ("koc", "toggle-koc-btn", "koc-panel"),
                                    ("sdk", "toggle-sdk-btn", "sdk-panel")]:
            control = ui.locator(f"#{button}")
            control.click()
            expect(control).to_have_attribute("aria-expanded", "true")
            expect(ui.locator("#workspace")).to_have_attribute("data-drawer", mode)
            expect(ui.locator(f"#{panel}")).to_be_visible()
            expect(ui.locator(".drawer-panel:visible")).to_have_count(1)
        control.click()
        expect(control).to_have_attribute("aria-expanded", "false")
        expect(ui.locator("#side-pane")).to_be_hidden()
        expect(ui.locator("#composer")).to_be_visible()
        ui.locator("#tools-toggle").click()
        expect(ui.locator("#sdk-panel")).to_be_visible()
        ui.locator("#toggle-sdk-btn").press("Escape")
        expect(ui.locator("#tools-toggle")).to_be_focused()
        ui.locator("#account-menu summary").click()
        if embed:
            expect(ui.locator("#switch-account")).to_have_text("Đổi tài khoản trên nền tảng")
            expect(ui.locator("#saved-accounts button")).to_have_count(0)
        else:
            ui.get_by_role("button", name="Khách hàng second-buyer").click()
            ui.locator("#account-menu summary").click()
            expect(ui.locator("#account-identity")).to_have_text("Khách hàng second-buyer")
        ui.locator("#account-menu summary").press("Escape")
        expect(ui.locator("#account-identity")).to_be_hidden()
        assert not errors
    finally:
        context.close()
