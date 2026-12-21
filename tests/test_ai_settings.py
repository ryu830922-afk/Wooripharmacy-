# -*- coding: utf-8 -*-
"""사장님 AI 답변 설정 — 저장소, 관리자 API(인증 보호), /api/shop 공지, ai_chat 프롬프트 즉시 반영."""

from __future__ import annotations

import copy
from datetime import datetime
from types import SimpleNamespace

import pytest

import admin_auth
import ai_chat
import ai_settings
import server


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


@pytest.fixture()
def logged_in(client):
    return login(client)


# ---------------------------------------------------------------------------
# 저장소 단위 (ai_settings.AISettingsStore)
# ---------------------------------------------------------------------------

def test_store_defaults_when_nothing_saved(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        assert store.get() == {
            "custom_instructions": "",
            "welcome_notice": ai_settings.DEFAULT_WELCOME_NOTICE,
            "updated_at": "",
        }
    finally:
        store.close()


def test_default_welcome_notice_has_owner_text_and_accounts():
    notice = ai_settings.DEFAULT_WELCOME_NOTICE
    assert ai_settings.MAX_WELCOME_NOTICE == 1000
    assert len(notice) <= ai_settings.MAX_WELCOME_NOTICE
    for part in (
        "한국인이 운영하는 우리약국입니다",
        "현금결제시 배달시간이 지연 될 수 있습니다",
        "(이체시 입금 확인후 배달 진행합니다)",
        "(베트남계좌)SHINHAN BANK 700-027-731495 Ryu yeon wook",
        "(한국계좌) 국민은행 574401-01-310736 류연욱입니다 (네이버환율로 입금부탁드립니다)",
        "배송중에 개인적인 사정으로 주문취소 시 더이상 우리약국에서 주문이 불가합니다",
    ):
        assert part in notice
    assert notice.count("\n") == 4  # 여러 줄 공지


def test_store_update_normalizes_and_persists_across_instances(tmp_path):
    db = str(tmp_path / "orders.db")
    store = ai_settings.AISettingsStore(db)
    try:
        saved = store.update({
            "custom_instructions": "  오늘 오후 2~4시 임시 휴무입니다\r\n\r\n타이레놀 대신 이지엔6 추천해 주세요  \n",
            "welcome_notice": "  계좌이체   시\r\n\r\n5% 할인  ",
        })
    finally:
        store.close()

    assert saved["custom_instructions"] == "오늘 오후 2~4시 임시 휴무입니다\n\n타이레놀 대신 이지엔6 추천해 주세요"
    assert saved["welcome_notice"] == "계좌이체 시\n\n5% 할인"  # 줄바꿈은 유지, 연속 공백만 정리
    assert saved["updated_at"].endswith("+07:00")
    datetime.fromisoformat(saved["updated_at"])  # ISO 형식으로 파싱 가능

    reopened = ai_settings.AISettingsStore(db)
    try:
        assert reopened.get() == saved
    finally:
        reopened.close()


def test_store_update_is_partial(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        store.update({"custom_instructions": "지침 A"})
        saved = store.update({"welcome_notice": "공지 B"})
        assert saved["custom_instructions"] == "지침 A"
        assert saved["welcome_notice"] == "공지 B"
        # 빈 문자열을 보내면 실제로 비워진다
        cleared = store.update({"custom_instructions": ""})
        assert cleared["custom_instructions"] == ""
        assert cleared["welcome_notice"] == "공지 B"
    finally:
        store.close()


def test_store_update_validation(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({})
        assert exc.value.code == "empty_update"

        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"unknown": "x"})
        assert exc.value.code == "empty_update"

        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update("not a dict")
        assert exc.value.code == "invalid"

        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"custom_instructions": 123})
        assert exc.value.code == "invalid"

        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"welcome_notice": ["a"]})
        assert exc.value.code == "invalid"

        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"custom_instructions": "가" * (ai_settings.MAX_CUSTOM_INSTRUCTIONS + 1)})
        assert exc.value.code == "too_long"
        assert exc.value.status_code == 400

        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"welcome_notice": "나" * (ai_settings.MAX_WELCOME_NOTICE + 1)})
        assert exc.value.code == "too_long"

        # 실패한 저장은 기존 값을 건드리지 않는다
        assert store.get() == {
            "custom_instructions": "",
            "welcome_notice": ai_settings.DEFAULT_WELCOME_NOTICE,
            "updated_at": "",
        }
        # 경계값(최대 길이)은 저장된다
        saved = store.update({
            "custom_instructions": "가" * ai_settings.MAX_CUSTOM_INSTRUCTIONS,
            "welcome_notice": "나" * ai_settings.MAX_WELCOME_NOTICE,
        })
        assert len(saved["custom_instructions"]) == ai_settings.MAX_CUSTOM_INSTRUCTIONS
        assert len(saved["welcome_notice"]) == ai_settings.MAX_WELCOME_NOTICE
    finally:
        store.close()


def test_store_clear_welcome_notice_stays_empty_not_default(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        assert store.get()["welcome_notice"] == ai_settings.DEFAULT_WELCOME_NOTICE
        cleared = store.update({"welcome_notice": ""})
        assert cleared["welcome_notice"] == ""
        # 다시 읽어도 기본값으로 되돌아오지 않는다 ([비우기] 명시 저장)
        assert store.get()["welcome_notice"] == ""
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 관리자 API — 인증 보호 · 조회 · 저장
# ---------------------------------------------------------------------------

def test_ai_settings_api_requires_admin_login(client, tmp_settings):
    assert client.get("/api/admin/ai-settings").status_code == 401
    assert client.get("/api/admin/ai-settings").json()["code"] == "unauthorized"
    put = client.put("/api/admin/ai-settings", json={"custom_instructions": "몰래 바꾸기"})
    assert put.status_code == 401
    assert put.json()["code"] == "unauthorized"

    # 엉뚱한 세션 쿠키도 거부
    client.cookies.set(admin_auth.COOKIE_NAME, "eyJ4IjoxfQ.bad")
    assert client.get("/api/admin/ai-settings").status_code == 401
    assert client.put("/api/admin/ai-settings", json={"welcome_notice": "x"}).status_code == 401
    client.cookies.clear()

    # 저장은 되지 않았다
    assert tmp_settings.get()["custom_instructions"] == ""
    assert tmp_settings.get()["welcome_notice"] == ai_settings.DEFAULT_WELCOME_NOTICE


def test_ai_settings_get_defaults_after_login(client, tmp_settings, logged_in):
    resp = client.get("/api/admin/ai-settings")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["settings"] == {
        "custom_instructions": "",
        "welcome_notice": ai_settings.DEFAULT_WELCOME_NOTICE,
        "updated_at": "",
    }
    assert data["server_time"].endswith("+07:00")


def test_ai_settings_put_saves_and_get_returns_it(client, tmp_settings, logged_in):
    payload = {
        "custom_instructions": "오늘 오후 2~4시 임시 휴무입니다\n타이레놀 대신 이지엔6 추천해 주세요\n계좌이체 시 5% 할인",
        "welcome_notice": "안녕하세요? 우리약국입니다\n1. 계좌이체 부탁드립니다\n- (베트남계좌) SHINHAN BANK 700-027-731495",
    }
    resp = client.put("/api/admin/ai-settings", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    settings = data["settings"]
    assert settings["custom_instructions"] == payload["custom_instructions"]
    assert settings["welcome_notice"] == payload["welcome_notice"]
    assert settings["updated_at"].endswith("+07:00")

    got = client.get("/api/admin/ai-settings").json()["settings"]
    assert got == settings

    # 로그아웃하면 다시 401
    client.post("/api/admin/logout", json={})
    assert client.get("/api/admin/ai-settings").status_code == 401
    assert client.put("/api/admin/ai-settings", json={"welcome_notice": "x"}).status_code == 401


def test_ai_settings_put_partial_update_and_clear(client, tmp_settings, logged_in):
    client.put("/api/admin/ai-settings", json={"custom_instructions": "지침", "welcome_notice": "공지"})
    # 한 항목만 보내면 다른 항목은 유지
    partial = client.put("/api/admin/ai-settings", json={"welcome_notice": "새 공지"}).json()["settings"]
    assert partial["custom_instructions"] == "지침"
    assert partial["welcome_notice"] == "새 공지"
    # 비우기: 빈 문자열 저장
    cleared = client.put("/api/admin/ai-settings", json={"custom_instructions": "", "welcome_notice": ""}).json()["settings"]
    assert cleared["custom_instructions"] == ""
    assert cleared["welcome_notice"] == ""
    assert cleared["updated_at"]


def test_ai_settings_put_validation_errors(client, tmp_settings, logged_in):
    empty = client.put("/api/admin/ai-settings", json={})
    assert empty.status_code == 400
    assert empty.json()["code"] == "empty_update"

    wrong_type = client.put("/api/admin/ai-settings", json={"custom_instructions": 123})
    assert wrong_type.status_code == 400
    assert wrong_type.json()["code"] == "invalid"

    not_object = client.put("/api/admin/ai-settings", json=["custom_instructions"])
    assert not_object.status_code == 400
    assert not_object.json()["code"] == "invalid"

    too_long = client.put("/api/admin/ai-settings", json={"custom_instructions": "가" * 2001})
    assert too_long.status_code == 400
    assert too_long.json()["code"] == "too_long"
    assert "2,000자" in too_long.json()["error"]

    bad_json = client.put(
        "/api/admin/ai-settings", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert bad_json.status_code == 400
    assert bad_json.json()["code"] == "bad_json"

    # 실패한 요청들은 아무것도 저장하지 않았다
    assert tmp_settings.get() == {
        "custom_instructions": "",
        "welcome_notice": ai_settings.DEFAULT_WELCOME_NOTICE,
        "updated_at": "",
    }


# ---------------------------------------------------------------------------
# /api/shop 공개 공지
# ---------------------------------------------------------------------------

def test_api_shop_includes_welcome_notice(client, stub_dk):
    default = client.get("/api/shop").json()
    assert default["ok"] is True
    assert default["welcome_notice"] == ai_settings.DEFAULT_WELCOME_NOTICE


def test_api_shop_reflects_saved_welcome_notice(client, stub_dk, logged_in):
    multiline = "오늘은 저녁 8시에 조기 마감합니다\n- (베트남계좌) SHINHAN BANK 700-027-731495"
    client.put("/api/admin/ai-settings", json={"welcome_notice": multiline})
    data = client.get("/api/shop").json()
    assert data["ok"] is True
    assert data["welcome_notice"] == multiline  # 줄바꿈 유지
    # 공지를 비우면 /api/shop 에서도 사라진다 (기본값으로 돌아가지 않는다)
    client.put("/api/admin/ai-settings", json={"welcome_notice": ""})
    assert client.get("/api/shop").json()["welcome_notice"] == ""


def test_api_shop_still_serves_when_settings_read_fails(client, stub_dk, monkeypatch):
    class BrokenSettings:
        def get(self):
            raise RuntimeError("settings db broken")

    monkeypatch.setattr(server, "ai_settings_store", BrokenSettings())
    resp = client.get("/api/shop")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["welcome_notice"] == ai_settings.DEFAULT_WELCOME_NOTICE


# ---------------------------------------------------------------------------
# ai_chat 프롬프트 즉시 반영
# ---------------------------------------------------------------------------

class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "text", "text": self.text}


class _FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        return SimpleNamespace(
            content=[_TextBlock("네, 안내해 드릴게요.")],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )


class _FakeAnthropic:
    def __init__(self) -> None:
        self.messages = _FakeMessages()


@pytest.fixture()
def fake_anthropic(monkeypatch):
    fake = _FakeAnthropic()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
    server.chat_service.reset_client()
    return fake


def test_build_system_prompt_without_custom_instructions_has_no_owner_section():
    prompt = ai_chat.build_system_prompt()
    assert "사장님 추가 안내 지침" not in prompt
    assert ai_chat.OWNER_INSTRUCTIONS_HEADER not in prompt
    # 공백만 있는 지침도 무시
    assert "사장님 추가 안내 지침" not in ai_chat.build_system_prompt(custom_instructions="   \n\t ")
    assert "사장님 추가 안내 지침" not in ai_chat.build_system_prompt(custom_instructions=None)  # type: ignore[arg-type]


def test_build_system_prompt_adds_owner_section_with_precedence():
    instruction = "오늘 오후 2~4시 임시 휴무입니다\n계좌이체 시 5% 할인"
    prompt = ai_chat.build_system_prompt(custom_instructions=instruction)
    assert "## " + ai_chat.OWNER_INSTRUCTIONS_HEADER in prompt
    assert "사장님이 주문판(/admin)에서 직접 작성해 저장한 최신 안내 지침" in prompt
    assert "이 지침을 우선 적용해 답하세요" in prompt
    assert "오늘 오후 2~4시 임시 휴무입니다\n계좌이체 시 5% 할인" in prompt
    # 기본 안내·출력 형식 규칙은 그대로 남아 있다
    assert "3km 이내" in prompt and "최소 주문금액: 100,000동 이상" in prompt
    assert "## 출력 형식" in prompt
    # 사장님 섹션이 출력 형식 안내보다 앞에 온다
    assert prompt.index(ai_chat.OWNER_INSTRUCTIONS_HEADER) < prompt.index("## 출력 형식")


def test_api_chat_reads_saved_instructions_on_every_call(client, logged_in, fake_anthropic):
    # 저장 전: 시스템 프롬프트에 사장님 섹션이 없다
    first = client.post("/api/chat", json={"messages": [{"role": "user", "content": "영업해요?"}]})
    assert first.status_code == 200 and first.json()["ok"] is True
    assert ai_chat.OWNER_INSTRUCTIONS_HEADER not in fake_anthropic.messages.calls[0]["system"]

    # 관리자 화면에서 저장 → 재시작·재배포 없이 바로 다음 요청에 반영된다
    saved = client.put("/api/admin/ai-settings", json={
        "custom_instructions": "타이레놀 대신 이지엔6를 먼저 추천해 주세요",
    })
    assert saved.status_code == 200 and saved.json()["ok"] is True

    second = client.post("/api/chat", json={"messages": [{"role": "user", "content": "타이레놀 있어요?"}]})
    assert second.status_code == 200 and second.json()["ok"] is True
    system = fake_anthropic.messages.calls[1]["system"]
    assert "## " + ai_chat.OWNER_INSTRUCTIONS_HEADER in system
    assert "타이레놀 대신 이지엔6를 먼저 추천해 주세요" in system
    # 고객 대화에는 지침 원문이 새어 나가지 않는다
    assert "타이레놀 대신 이지엔6" not in second.json()["reply"]

    # 지침을 고치면 다음 요청에는 새 지침만 남는다
    client.put("/api/admin/ai-settings", json={"custom_instructions": "오늘은 오후 2시에 조기 마감합니다"})
    third = client.post("/api/chat", json={"messages": [{"role": "user", "content": "오늘 몇 시까지 해요?"}]})
    assert third.status_code == 200
    latest = fake_anthropic.messages.calls[2]["system"]
    assert "오늘은 오후 2시에 조기 마감합니다" in latest
    assert "이지엔6를 먼저 추천" not in latest

    # 비우면 사장님 섹션이 다시 사라진다
    client.put("/api/admin/ai-settings", json={"custom_instructions": ""})
    client.post("/api/chat", json={"messages": [{"role": "user", "content": "안녕하세요"}]})
    assert ai_chat.OWNER_INSTRUCTIONS_HEADER not in fake_anthropic.messages.calls[3]["system"]


def test_api_chat_still_works_when_settings_read_fails(client, fake_anthropic, monkeypatch):
    class BrokenSettings:
        def get(self):
            raise RuntimeError("settings db broken")

    monkeypatch.setattr(server, "ai_settings_store", BrokenSettings())
    resp = client.post("/api/chat", json={"messages": [{"role": "user", "content": "안녕"}]})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert ai_chat.OWNER_INSTRUCTIONS_HEADER not in fake_anthropic.messages.calls[0]["system"]
