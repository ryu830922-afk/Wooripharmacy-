# -*- coding: utf-8 -*-
"""📢 첫 인사말 본문(welcome_greeting) — /admin ⚙️ AI 답변 설정에서 수정.

연욱님 요청(2026-12-29): "약국공지 위에꺼는 사장이 수정할수 있는방법없어?" → "응" / "칸추가해줘"

- 기존 welcome_notice(노란 📢 약국 공지)와 같은 settings 테이블·같은 정리/길이 규칙(여러 줄, 최대 1,000자).
- 저장 전 또는 빈 값이면 DEFAULT_WELCOME_GREETING(기존 /chat addWelcome() 인사말 그대로).
- /chat addWelcome() 은 welcome_greeting 이 비어 있지 않으면 그 본문을 쓰고, 최소주문·영업시간·배달 예상 시간 줄과
  노란 welcomeNotice 박스는 기존처럼 그 아래에 붙인다.
"""

from __future__ import annotations

import re

import pytest

import ai_settings


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


@pytest.fixture()
def logged_in(client):
    return login(client)


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 기본값 · 저장소
# ---------------------------------------------------------------------------

def test_default_welcome_greeting_matches_original_chat_welcome_text():
    greeting = ai_settings.DEFAULT_WELCOME_GREETING
    assert ai_settings.MAX_WELCOME_GREETING == 1000
    assert len(greeting) <= ai_settings.MAX_WELCOME_GREETING
    assert greeting == (
        "안녕하세요! 우리약국(호치민)은 한국인이 운영하고 있는 약국입니다 💊\n\n"
        "✌️주문방법✌️\n"
        "- 전체메뉴에서 필요한 약 주문\n"
        "- 약국 직원 상담 통해 주문 (상담요청이 많을 시 답변이 다소 늦어질수 있는점 참고 부탁드립니다)\n"
        "💥배달 완료 후 약 주문내역이 모두 삭제됩니다💥"
    )


def test_store_defaults_welcome_greeting_when_nothing_saved(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        assert store.get()["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING
    finally:
        store.close()


def test_store_welcome_greeting_normalizes_persists_and_resets_on_empty(tmp_path):
    db = str(tmp_path / "orders.db")
    store = ai_settings.AISettingsStore(db)
    try:
        saved = store.update({"welcome_greeting": "  안녕하세요!   우리약국입니다\r\n\r\n✌️주문방법✌️  "})
        assert saved["welcome_greeting"] == "안녕하세요! 우리약국입니다\n\n✌️주문방법✌️"  # 줄바꿈 유지·연속 공백 정리
        # 다른 항목은 그대로 (부분 수정)
        assert saved["welcome_notice"] == ai_settings.DEFAULT_WELCOME_NOTICE
        assert saved["custom_instructions"] == ""
    finally:
        store.close()

    reopened = ai_settings.AISettingsStore(db)
    try:
        assert reopened.get()["welcome_greeting"] == "안녕하세요! 우리약국입니다\n\n✌️주문방법✌️"
        # 빈 값으로 저장하면 기본 인사말로 되돌아간다 ([기본값으로 되돌리기])
        cleared = reopened.update({"welcome_greeting": "   "})
        assert cleared["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING
        assert reopened.get()["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING
    finally:
        reopened.close()


def test_store_welcome_greeting_validation(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"welcome_greeting": ["a"]})
        assert exc.value.code == "invalid"
        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"welcome_greeting": "가" * (ai_settings.MAX_WELCOME_GREETING + 1)})
        assert exc.value.code == "too_long"
        assert "1,000자" in exc.value.message
        # 실패한 저장은 기본값을 유지
        assert store.get()["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING
        # 경계값은 저장된다
        saved = store.update({"welcome_greeting": "나" * ai_settings.MAX_WELCOME_GREETING})
        assert len(saved["welcome_greeting"]) == ai_settings.MAX_WELCOME_GREETING
    finally:
        store.close()


# ---------------------------------------------------------------------------
# API — /api/admin/ai-settings · /api/shop
# ---------------------------------------------------------------------------

def test_admin_ai_settings_includes_welcome_greeting(client, tmp_settings, logged_in):
    got = client.get("/api/admin/ai-settings").json()["settings"]
    assert got["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING

    payload = "안녕하세요! 우리약국(호치민)입니다 💊\n\n오늘은 저녁 8시에 조기 마감합니다."
    resp = client.put("/api/admin/ai-settings", json={"welcome_greeting": payload})
    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"]["welcome_greeting"] == payload
    assert client.get("/api/admin/ai-settings").json()["settings"]["welcome_greeting"] == payload

    # 다른 항목만 저장해도 인사말은 유지
    partial = client.put("/api/admin/ai-settings", json={"welcome_notice": "공지"}).json()["settings"]
    assert partial["welcome_greeting"] == payload

    # 빈 값 저장 → 기본값으로 복원
    cleared = client.put("/api/admin/ai-settings", json={"welcome_greeting": ""}).json()["settings"]
    assert cleared["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING


def test_admin_ai_settings_welcome_greeting_requires_login_and_validates(client, tmp_settings):
    assert client.put("/api/admin/ai-settings", json={"welcome_greeting": "x"}).status_code == 401
    login(client)
    too_long = client.put(
        "/api/admin/ai-settings", json={"welcome_greeting": "나" * (ai_settings.MAX_WELCOME_GREETING + 1)}
    )
    assert too_long.status_code == 400
    assert too_long.json()["code"] == "too_long"


def test_api_shop_includes_welcome_greeting_default_and_saved(client, stub_dk, logged_in):
    default = client.get("/api/shop").json()
    assert default["ok"] is True
    assert default["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING

    multiline = "안녕하세요! 우리약국(호치민)입니다 💊\n\n✌️주문방법✌️\n- 전체메뉴에서 주문"
    client.put("/api/admin/ai-settings", json={"welcome_greeting": multiline})
    assert client.get("/api/shop").json()["welcome_greeting"] == multiline

    # 빈 값 → 기본 인사말
    client.put("/api/admin/ai-settings", json={"welcome_greeting": ""})
    assert client.get("/api/shop").json()["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING


def test_api_shop_welcome_greeting_fallback_when_settings_read_fails(client, stub_dk, monkeypatch):
    class BrokenSettings:
        def get(self):
            raise RuntimeError("settings db broken")

    monkeypatch.setattr(server_module(), "ai_settings_store", BrokenSettings())
    data = client.get("/api/shop").json()
    assert data["ok"] is True
    assert data["welcome_greeting"] == ai_settings.DEFAULT_WELCOME_GREETING


def server_module():
    import server

    return server


# ---------------------------------------------------------------------------
# /admin 화면 — 첫 인사말 본문 입력 칸 (약국 공지 위)
# ---------------------------------------------------------------------------

def test_admin_html_has_welcome_greeting_field_above_welcome_notice(client):
    html = client.get("/admin").text
    assert 'id="welcomeGreeting"' in html
    assert "<label for=\"welcomeGreeting\">첫 인사말 본문 (약국 공지 위쪽)</label>" in html
    field = _block(html, 'id="welcomeGreeting"', 'id="welcomeNotice"')
    assert 'maxlength="1000"' in field
    assert 'id="welcomeGreetingCount"' in field
    assert 'id="welcomeGreetingResetBtn"' in field
    assert "기본값으로 되돌리기" in field
    # 기존 첫 인사 공지 칸은 그대로 아래에 있다
    assert '<label for="welcomeNotice">첫 인사 공지</label>' in html
    assert html.index('id="welcomeGreeting"') < html.index('id="welcomeNotice"')

    # 로드·저장·초기화 연결
    apply = _block(html, "function applyAISettings(settings) {", "async function loadAISettings() {")
    assert '$("welcomeGreeting").value = s.welcome_greeting || "";' in apply
    assert "updateWelcomeGreetingCount();" in apply
    save = _block(html, '$("saveSettingsBtn").addEventListener("click"', '$("clearSettingsBtn").addEventListener("click"')
    assert 'welcome_greeting: $("welcomeGreeting").value,' in save
    assert '$("welcomeGreeting").addEventListener("input", () => { state.settingsDirty = true; updateWelcomeGreetingCount(); });' in html
    reset = _block(html, '$("welcomeGreetingResetBtn").addEventListener("click"', "// ---- 📅 임시 휴무일 관리")
    assert '$("welcomeGreeting").value = "";' in reset
    assert 'saveAISettings({ welcome_greeting: "" }' in reset
    assert '$("welcomeGreeting").value = "";' in _block(html, "function showLogin(message) {", "function showBoard(me) {")


# ---------------------------------------------------------------------------
# /chat 화면 — welcome_greeting 사용 (비어 있으면 기본값)
# ---------------------------------------------------------------------------

def test_chat_html_uses_shop_welcome_greeting_and_keeps_dynamic_lines_and_notice(client):
    html = client.get("/chat").text
    assert 'let welcomeGreeting = "";' in html
    assert 'if (typeof info.welcome_greeting === "string") welcomeGreeting = info.welcome_greeting.trim();' in html

    welcome = _block(html, "function addWelcome() {", "// ---- events ----")
    # 기본 인사말 본문 그대로 + 저장된 인사말이 있으면 교체
    assert 'let text = "안녕하세요! 우리약국(호치민)은 한국인이 운영하고 있는 약국입니다 💊\\n\\n" +' in welcome
    assert "if (welcomeGreeting) text = welcomeGreeting;" in welcome
    assert welcome.index("if (welcomeGreeting) text = welcomeGreeting;") < welcome.index('text += "\\n\\n- 최소주문 "')
    # 최소주문·영업시간·배달 예상 시간 동적 줄과 노란 공지 박스는 그대로 유지
    assert 'text += "\\n\\n- 최소주문 "' in welcome
    assert 'text += "\\n- 영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무";' in welcome
    assert 'if (d.estimated_time_text) text += " · 배달 예상 " + d.estimated_time_text;' in welcome
    assert 'addMessage("assistant", text, null, welcomeNotice);' in welcome


@pytest.mark.parametrize("path", ["/admin", "/chat"])
def test_inline_js_parses_with_esprima_welcome_greeting(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
