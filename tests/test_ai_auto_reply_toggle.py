# -*- coding: utf-8 -*-
"""전역 AI 자동 답변 스위치(ai_auto_reply_enabled, 기본 OFF = 빠른질문만 AI 답변)
· 주문 접수 1회 말풍선·예약주문 문구·준비 중 전환 시 계좌이체 캡쳐본 안내 검증.
"""

from __future__ import annotations

import base64
import copy
import sqlite3
from types import SimpleNamespace

import pytest

import ai_chat
import ai_settings
import orders as orders_mod
import server
import shop_policy


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


@pytest.fixture()
def logged_in(client):
    return login(client)


# ---------------------------------------------------------------------------
# 가짜 Anthropic SDK — 호출되면 calls 에 기록한다 (OFF 자유 질문에서는 calls == [] 확인)
# ---------------------------------------------------------------------------

class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "text", "text": self.text}


class _ToolUseBlock:
    type = "tool_use"

    def __init__(self, id: str, name: str, input: dict) -> None:  # noqa: A002
        self.id = id
        self.name = name
        self.input = input

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}


class _FakeResponse:
    def __init__(self, content, stop_reason: str = "end_turn") -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.usage = SimpleNamespace(input_tokens=10, output_tokens=5)


class _FakeMessages:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.responses:
            raise AssertionError("AI 가 호출되지 않아야 하는 테스트인데 호출되었습니다.")
        nxt = self.responses.pop(0)
        if callable(nxt):
            return nxt(kwargs)
        return nxt


class _FakeAnthropic:
    def __init__(self, responses: list) -> None:
        self.messages = _FakeMessages(responses)


@pytest.fixture()
def install_fake(monkeypatch):
    def _install(responses: list) -> _FakeAnthropic:
        fake = _FakeAnthropic(responses)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
        monkeypatch.delenv("CLAUDE_MODEL", raising=False)
        monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
        server.chat_service.reset_client()
        return fake

    return _install


def _user_msg(text: str, session_id: str | None = None, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}]}
    if session_id:
        payload["session_id"] = session_id
    payload.update(extra)
    return payload


# ---------------------------------------------------------------------------
# ① 기본값 OFF — 저장소·관리자 API·/api/shop
# ---------------------------------------------------------------------------

def test_store_default_ai_auto_reply_is_off(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        assert ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED is False
        settings = store.get()
        assert settings["ai_auto_reply_enabled"] is False
    finally:
        store.close()


def test_store_existing_db_without_flag_key_behaves_as_off(tmp_path):
    """기존 DB(ai_auto_reply_enabled 키 없음)도 안전하게 OFF 로 동작한다."""
    db = str(tmp_path / "orders.db")
    store = ai_settings.AISettingsStore(db)
    try:
        store.update({"custom_instructions": "기존 지침", "welcome_notice": "기존 공지"})
        # 키가 저장되지 않았는지 직접 확인
        conn = sqlite3.connect(db)
        try:
            keys = {row[0] for row in conn.execute("SELECT key FROM settings").fetchall()}
        finally:
            conn.close()
        assert "ai_auto_reply_enabled" not in keys
        assert store.get()["ai_auto_reply_enabled"] is False
        assert store.get()["custom_instructions"] == "기존 지침"
    finally:
        store.close()


def test_store_toggle_ai_auto_reply_and_validation(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    try:
        saved = store.update({"ai_auto_reply_enabled": True})
        assert saved["ai_auto_reply_enabled"] is True
        assert saved["updated_at"]
        assert store.get()["ai_auto_reply_enabled"] is True
        # 다른 항목을 저장해도 스위치 유지 (부분 수정)
        kept = store.update({"custom_instructions": "지침"})
        assert kept["ai_auto_reply_enabled"] is True
        assert store.update({"ai_auto_reply_enabled": False})["ai_auto_reply_enabled"] is False
        assert store.get()["ai_auto_reply_enabled"] is False
        # 문자열 true/false 도 받는다
        assert store.update({"ai_auto_reply_enabled": "true"})["ai_auto_reply_enabled"] is True
        assert store.update({"ai_auto_reply_enabled": "0"})["ai_auto_reply_enabled"] is False
        # 잘못된 값은 400(invalid)이고 기존 값 유지
        with pytest.raises(ai_settings.AISettingsError) as exc:
            store.update({"ai_auto_reply_enabled": "maybe"})
        assert exc.value.code == "invalid"
        assert store.get()["ai_auto_reply_enabled"] is False
    finally:
        store.close()


def test_admin_api_default_off_and_toggle(client, tmp_settings, logged_in):
    got = client.get("/api/admin/ai-settings").json()["settings"]
    assert got["ai_auto_reply_enabled"] is False

    on = client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": True})
    assert on.status_code == 200 and on.json()["settings"]["ai_auto_reply_enabled"] is True
    assert client.get("/api/admin/ai-settings").json()["settings"]["ai_auto_reply_enabled"] is True

    off = client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": False})
    assert off.status_code == 200 and off.json()["settings"]["ai_auto_reply_enabled"] is False

    bad = client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": "maybe"})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid"
    assert client.get("/api/admin/ai-settings").json()["settings"]["ai_auto_reply_enabled"] is False


def test_api_shop_and_status_expose_ai_auto_reply_flag(client, stub_dk, tmp_settings, logged_in):
    shop = client.get("/api/shop").json()
    assert shop["ok"] is True and shop["ai_auto_reply_enabled"] is False
    assert client.get("/api/status").json()["ai_auto_reply_enabled"] is False

    client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": True})
    assert client.get("/api/shop").json()["ai_auto_reply_enabled"] is True
    assert client.get("/api/status").json()["ai_auto_reply_enabled"] is True

    client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": False})
    assert client.get("/api/shop").json()["ai_auto_reply_enabled"] is False


# ---------------------------------------------------------------------------
# ② OFF(기본) 자유 질문 → Claude 미호출 + 직원 대기 등록 + 고정 안내
# ---------------------------------------------------------------------------

def test_off_free_text_skips_claude_and_registers_staff_waiting(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])  # 호출되면 AssertionError
    sid = "auto-off-free-0001"
    resp = client.post("/api/chat", json=_user_msg("두통약 추천해줘", session_id=sid))
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["ai_auto_reply_enabled"] is False
    assert data["quick_reply"] is False
    assert data["skip_ai_reply"] is False
    assert data["staff_takeover"] is False
    assert data["needs_staff"] is True
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert "문의가 접수되었습니다" in data["reply"] and "전체메뉴보기" in data["reply"]
    # 2026-12-23 연욱님 요청 — 바로 전체메뉴보기를 누르게 하는 문구
    assert data["reply"] == (
        "문의가 접수되었습니다. 약국 직원이 확인 후 곧 답변드리겠습니다.\n"
        "바로 주문하시려면 [📋 전체메뉴보기] 눌러 이용해 주세요."
    )
    assert "아래 [📋 전체메뉴보기]를 이용해 주세요" not in data["reply"]
    assert isinstance(data["user_message_id"], int) and isinstance(data["assistant_message_id"], int)
    # Claude·배달K 어느 쪽도 호출되지 않는다 (크레딧 소모 0)
    assert fake.messages.calls == []
    assert stub_dk.calls == []

    # 세션 메시지: 손님 메시지(needs_staff) + 고정 안내 assistant
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert [(m["role"], m["text"]) for m in polled["messages"]] == [
        ("user", "두통약 추천해줘"),
        ("assistant", ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE),
    ]
    assert polled["messages"][0]["needs_staff"] is True
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True and session["unread_by_staff"] == 1

    # /admin [💬 손님 실시간 채팅] 목록에 직원 답변 대기(needs_staff)로 최상단 등록
    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["sessions"][0]["session_id"] == sid
    assert chats["sessions"][0]["needs_staff"] is True
    assert chats["counts"]["needs_staff"] == 1


def test_off_second_free_text_does_not_repeat_guide(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    sid = "auto-off-repeat-0002"
    first = client.post("/api/chat", json=_user_msg("두통약 추천해줘", session_id=sid)).json()
    assert first["code"] == "staff_reply_off"

    second = client.post(
        "/api/chat",
        json={
            "session_id": sid,
            "messages": [
                {"role": "user", "content": "두통약 추천해줘"},
                {"role": "assistant", "content": first["reply"]},
                {"role": "user", "content": "배도 아파요"},
            ],
        },
    ).json()
    assert second["ok"] is True
    assert second["code"] == "staff_waiting"
    assert second["skip_ai_reply"] is True
    # 2026-12-23 사장님 지시 — 이미 직원 대기 중이어도 무응답(reply="")으로 두지 않는다.
    assert second["reply"] == ai_chat.STAFF_WAITING_ACK_MESSAGE
    assert second["reply"] == "약국 직원이 확인 후 답변드리겠습니다."
    assert second["needs_staff"] is True
    assert isinstance(second["user_message_id"], int) and isinstance(second["assistant_message_id"], int)
    assert fake.messages.calls == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [m["text"] for m in msgs] == [
        "두통약 추천해줘",
        ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE,
        "배도 아파요",
        ai_chat.STAFF_WAITING_ACK_MESSAGE,
    ]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True and session["unread_by_staff"] == 2


def test_off_free_text_without_session_returns_guide_without_claude(client, ai_off_default, install_fake):
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("두통약 추천해줘")).json()
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert data["ai_auto_reply_enabled"] is False
    assert fake.messages.calls == []


def test_off_photo_free_message_skips_claude_and_registers_staff_waiting(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    image_b64 = base64.b64encode(b"\xff\xd8\xff\xe0fakejpegdata").decode("ascii")
    sid = "auto-off-photo-0003"
    payload = {
        "session_id": sid,
        "messages": [{"role": "user", "content": "이 약 먹어도 돼요?"}],
        "image_base64": image_b64,
        "image_media_type": "image/jpeg",
    }
    data = client.post("/api/chat", json=payload).json()
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["quick_reply"] is False
    assert data["needs_staff"] is True
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True


def test_off_photo_with_quick_reply_flag_is_still_treated_as_free_text(client, ai_off_default, install_fake):
    """사진 첨부는 source=quick_reply 표시가 있어도 빠른질문이 아니다."""
    assert (
        ai_chat.is_quick_reply_request(
            {"source": "quick_reply"}, "영업 및 배달시간", ai_settings.DEFAULT_QUICK_REPLIES, has_image=True
        )
        is False
    )


# ---------------------------------------------------------------------------
# ③ OFF(기본) 빠른질문 → 기존 규칙·AI 정상 답변
# ---------------------------------------------------------------------------

def test_off_quick_reply_business_hours_uses_dynamic_store_hours_reply(client, ai_off_default, install_fake, stub_dk):
    """'영업 및 배달시간' 빠른질문 — AI 호출 없이 지금 영업 상태에 맞는 동적 자동 답변(2027-01-02 승인)."""
    fake = install_fake([
        _FakeResponse([_TextBlock("영업시간은 월~토 08:00~22:00, 배달 가능 시간은 08:00~21:40, 일요일 정기휴무입니다.")])
    ])
    sid = "auto-off-quick-0001"
    # /chat 빠른질문 칩 클릭처럼 source="quick_reply" 표시를 보낸다 (기본 vn_now = 월요일 12:00 영업·배달 중)
    data = client.post(
        "/api/chat", json=_user_msg("영업 및 배달시간", session_id=sid, source="quick_reply")
    ).json()
    assert data["ok"] is True
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "open"
    assert data["ai_auto_reply_enabled"] is False
    assert data["quick_reply"] is True
    assert data["skip_ai_reply"] is False
    assert data["reply"] == shop_policy.STORE_HOURS_REPLY_OPEN
    assert "08:00~22:00" in data["reply"] and "08:00~21:40" in data["reply"]
    assert fake.messages.calls == []
    assert data["needs_staff"] is False
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_off_default_quick_reply_text_without_source_flag_is_recognized(client, ai_off_default, install_fake, stub_dk):
    """source 표시가 없어도 설정된 빠른질문 문구와 정확히 일치하면 빠른질문으로 인정한다."""
    fake = install_fake([
        _FakeResponse([_TextBlock("영업시간은 월~토 08:00~22:00입니다.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("영업 및 배달시간")).json()
    assert data["ok"] is True
    assert data["code"] == "store_hours"
    assert data["quick_reply"] is True
    assert data["reply"] == shop_policy.STORE_HOURS_REPLY_OPEN
    assert "08:00~22:00" in data["reply"]
    # 영업시간 질문은 AI 를 부르지 않고 동적 자동 답변으로 바로 답한다
    assert fake.messages.calls == []


def test_off_removed_quick_reply_text_goes_to_staff_when_no_source_flag(client, ai_off_default, install_fake, stub_dk):
    """기본 목록에서 빠진 '약추천 (증상말씀해주세요)'은 source 표시 없이 입력하면 OFF 자유질문 → 직원 답변 대기로 간다.
    ('조제약 원해요'는 2026-12-23부터 조제약 카테고리 안내를 먼저 응답한다)"""
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("약추천 (증상말씀해주세요)")).json()
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["quick_reply"] is False
    assert fake.messages.calls == []


def test_off_quick_reply_compounded_flow_returns_rules_reply_and_cards(client, ai_off_default, install_fake, stub_dk):
    """'조제약 원해요' 빠른질문 — 기존 규칙대로 1단계 증상 질문(카드 없음)이 정상 동작한다."""
    step1 = "어떤 증상이신지 알려주세요! 증상을 적어주시면 딱 맞는 조제약으로 추천해 드릴게요."
    fake = install_fake([
        _FakeResponse([_ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        _FakeResponse([_TextBlock(step1)]),
    ])
    sid = "auto-off-quick-0002"
    data = client.post(
        "/api/chat", json=_user_msg("조제약 원해요", session_id=sid, source="quick_reply")
    ).json()
    assert data["ok"] is True and data["quick_reply"] is True
    assert data["reply"] == step1
    assert data["products"] == []
    assert any(c[0] == "get_category_items" for c in stub_dk.calls)
    assert len(fake.messages.calls) == 2


def test_off_quick_reply_delivery_fee_shows_fee_button(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([
        _FakeResponse([_ToolUseBlock("tu_1", "get_shop_info", {})], stop_reason="tool_use"),
        _FakeResponse([_TextBlock("배달 주소를 입력하시거나 지도에서 배달료 확인을 눌러 주세요.")]),
    ])
    data = client.post(
        "/api/chat", json=_user_msg("배달받을 장소 배달료 확인", source="quick_reply")
    ).json()
    assert data["ok"] is True and data["quick_reply"] is True
    assert data["show_delivery_fee_button"] is True
    assert len(fake.messages.calls) == 2


def test_off_custom_quick_reply_from_admin_runs_ai(client, ai_off_default, install_fake, stub_dk, logged_in):
    saved = client.put("/api/admin/ai-settings", json={"quick_replies": ["주차 돼요?"]})
    assert saved.status_code == 200
    fake = install_fake([_FakeResponse([_TextBlock("네, 매장 앞 주차가 가능합니다.")])])
    data = client.post(
        "/api/chat", json=_user_msg("주차 돼요?", session_id="auto-off-quick-0003", source="quick_reply")
    ).json()
    assert data["ok"] is True and data["code"] == "ok"
    assert data["quick_reply"] is True
    assert "주차" in data["reply"]
    assert len(fake.messages.calls) == 1

    # 커스텀 빠른질문도 source 없이 정확히 일치하면 빠른질문으로 인정
    fake2 = install_fake([_FakeResponse([_TextBlock("주차 안내입니다.")])])
    data2 = client.post("/api/chat", json=_user_msg("주차 돼요?")).json()
    assert data2["ok"] is True and data2["quick_reply"] is True
    assert len(fake2.messages.calls) == 1

    # 현재 quick_replies 목록에 없는 예전 문구는 빠른질문으로 인정하지 않는다 (OFF 자유 질문 흐름)
    # — 단 '영업 및 배달시간'은 영업시간 동적 자동 답변으로 가 AI 를 부르지 않는다.
    fake3 = install_fake([])
    data3 = client.post("/api/chat", json=_user_msg("영업 및 배달시간")).json()
    assert data3["ok"] is True and data3["code"] == "store_hours"
    assert data3["quick_reply"] is False
    assert data3["needs_staff"] is False
    assert fake3.messages.calls == []

    # 빠른질문 목록에서 빠진 다른 문구('약추천 (증상말씀해주세요)')는 기존처럼 OFF 자유 질문 → 직원 답변 대기
    fake4 = install_fake([])
    data4 = client.post("/api/chat", json=_user_msg("약추천 (증상말씀해주세요)")).json()
    assert data4["ok"] is True and data4["code"] == "staff_reply_off"
    assert data4["quick_reply"] is False
    assert fake4.messages.calls == []


def test_off_quick_reply_staff_consult_existing_flow(client, ai_off_default, stub_dk):
    """'약국 직원상담' 은 기존 직원 상담 연결(AI 일시정지 + /admin 실시간 채팅 대기) 그대로."""
    sid = "auto-off-staff-0004"
    resp = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "약국 직원상담"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["needs_staff"] is True
    assert [m["text"] for m in data["messages"]] == ["약국 직원상담", ai_chat.PHARMACIST_CONNECT_MESSAGE]
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["sessions"][0]["session_id"] == sid and chats["sessions"][0]["needs_staff"] is True


def test_off_quick_reply_staff_consult_via_api_chat_marks_needs_staff(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([
        _FakeResponse([_TextBlock(ai_chat.PHARMACIST_CONNECT_MESSAGE)]),
    ])
    sid = "auto-off-staff-0005"
    data = client.post(
        "/api/chat", json=_user_msg("약국 직원상담", session_id=sid, source="quick_reply")
    ).json()
    assert data["ok"] is True and data["quick_reply"] is True
    assert data["needs_staff"] is True
    assert data["ai_auto_reply_enabled"] is False
    assert len(fake.messages.calls) == 1
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


# ---------------------------------------------------------------------------
# ④ ON 전환 시 자유 질문도 기존 AI 상담 정상 동작
# ---------------------------------------------------------------------------

def test_switch_on_free_text_calls_ai_and_returns_reply(client, ai_off_default, install_fake, stub_dk, logged_in):
    client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": True})
    fake = install_fake([_FakeResponse([_TextBlock("타이레놀 500mg은 15,000동이고 재고가 있어요.")])])
    sid = "auto-on-free-0001"
    data = client.post("/api/chat", json=_user_msg("타이레놀 얼마예요?", session_id=sid)).json()
    assert data["ok"] is True
    assert data["code"] == "ok"
    assert data["ai_auto_reply_enabled"] is True
    assert data["quick_reply"] is False
    assert data["skip_ai_reply"] is False
    assert "타이레놀 500mg" in data["reply"]
    assert data["needs_staff"] is False
    assert len(fake.messages.calls) == 1
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "타이레놀 얼마예요?"),
        ("assistant", "타이레놀 500mg은 15,000동이고 재고가 있어요."),
    ]


def test_switch_off_after_on_returns_to_staff_waiting(client, ai_off_default, install_fake, stub_dk, logged_in):
    client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": True})
    install_fake([_FakeResponse([_TextBlock("AI 답변")])])
    first = client.post("/api/chat", json=_user_msg("타이레놀 얼마예요?", session_id="auto-toggle-0001")).json()
    assert first["code"] == "ok"

    client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": False})
    fake_off = install_fake([])
    second = client.post("/api/chat", json=_user_msg("두통약 뭐가 좋아요?", session_id="auto-toggle-0002")).json()
    assert second["code"] == "staff_reply_off"
    assert second["ai_auto_reply_enabled"] is False
    assert fake_off.messages.calls == []


# ---------------------------------------------------------------------------
# ⑤ quick reply 판정 헬퍼 단위 테스트
# ---------------------------------------------------------------------------

def test_is_quick_reply_request_helper():
    replies = ["영업 및 배달시간", "조제약 원해요", "배달받을 장소 배달료 확인", "약국 직원상담"]
    # 정확히 일치하는 단일 텍스트 (공백 차이만 허용)
    assert ai_chat.is_quick_reply_request({}, "영업 및 배달시간", replies) is True
    assert ai_chat.is_quick_reply_request({}, " 영업 및  배달시간 ", replies) is True
    assert ai_chat.is_quick_reply_request({}, "영업 및 배달시간 알려줘", replies) is False
    assert ai_chat.is_quick_reply_request({}, "두통약 추천해줘", replies) is False
    # 명시 표시
    assert ai_chat.is_quick_reply_request({"source": "quick_reply"}, "안녕", replies) is True
    assert ai_chat.is_quick_reply_request({"source": "QUICK_REPLY"}, "안녕", replies) is True
    assert ai_chat.is_quick_reply_request({"is_quick_reply": True}, "안녕", replies) is True
    assert ai_chat.is_quick_reply_request({"is_quick_reply": "true"}, "안녕", replies) is False
    # 사진 첨부는 빠른질문이 아니다
    assert ai_chat.is_quick_reply_request({"source": "quick_reply"}, "영업 및 배달시간", replies, has_image=True) is False
    # 빈 메시지·잘못된 목록
    assert ai_chat.is_quick_reply_request({}, "", replies) is False
    assert ai_chat.is_quick_reply_request({}, "영업 및 배달시간", None) is False


# ---------------------------------------------------------------------------
# ⑥ HTML — /chat 빠른질문 source 표시 · /admin 스위치
# ---------------------------------------------------------------------------

def test_chat_html_quick_reply_sends_source_and_handles_ai_auto_flag(client):
    html = client.get("/chat").text
    assert "sendMessage(chip.textContent, { quickReply: true })" in html
    assert 'if (isQuickReply) body.source = "quick_reply";' in html
    assert "async function sendMessage(text, options)" in html
    assert "ai_auto_reply_enabled" in html
    assert "문의 내용이나 필요한 약을 입력해주세요" in html
    # 정적 입력창 placeholder 는 그대로 유지 (기존 테스트 계약)
    assert 'placeholder="필요한 약 및 증상 입력해주세요"' in html
    # 기존 즉시 분기(배달료 확인·직원상담)는 그대로 유지
    assert 'if (isDeliveryFeeCheckMessage(message)) { openDeliveryFeeAddressPrompt(message); return; }' in html
    assert 'if (isPharmacistConnectMessage(message)) { openPharmacistConnectPrompt(message); return; }' in html


def test_admin_html_has_ai_auto_reply_switch(client):
    html = client.get("/admin").text
    assert 'id="aiAutoReplyEnabled"' in html
    assert 'id="aiAutoReplyState"' in html
    assert "OFF — 빠른질문만 자동·AI 답변 (자유 질문은 직원 직접 답변)" in html
    assert "ON — 전체 AI 자동 답변 (자유 질문도 AI가 답변)" in html
    assert "ai_auto_reply_enabled" in html
    assert 'body: JSON.stringify({ ai_auto_reply_enabled: wanted })' in html


# ---------------------------------------------------------------------------
# ⑦ 주문 접수/준비 중 자동 채팅 안내 — 접수 말풍선 1개 · 예약주문 전용 문구 · 준비 중 전환 시 계좌이체 캡쳐본 안내
# ---------------------------------------------------------------------------

def _order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [
            {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2},
            {"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "qty": 1, "option_note": "약물 알러지 없음"},
        ],
    }
    payload.update(overrides)
    return payload


def _session_msgs(client, sid):
    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


PREPARING_BANK_TEXT = "📦 준비중입니다.\n계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요."
PREPARING_TEXT = "📦 준비중입니다."


def test_general_order_saves_single_received_chat_notice_and_admin_sees_it(client, tmp_store, stub_dk):
    """일반 주문(계좌이체) 접수 — '주문접수되었습니다.' 말풍선 딱 1개만 저장·반환(계좌이체 캡쳐본 문구는 아직 없음)."""
    sid = "order-bank-transfer-0001"
    resp = client.post("/api/orders", json=_order_payload(session_id=sid))
    assert resp.status_code == 201, resp.text
    data = resp.json()
    order_id = data["order_id"]
    notice = data.get("chat_notice")
    assert isinstance(notice, dict)
    assert notice["role"] == "assistant"
    assert isinstance(notice["id"], int)
    assert notice["text"] == f"✅ 주문접수되었습니다. · 주문번호 {order_id}"
    assert "캡쳐본" not in notice["text"]

    # 채팅 세션에도 딱 1개만 저장 → 손님 폴링·재접속 복원에 보이고 /admin 에서도 보인다
    polled = _session_msgs(client, sid)
    assert [(m["role"], m["text"]) for m in polled] == [("assistant", notice["text"])]
    assert polled[0]["id"] == notice["id"]

    login(client)
    detail = client.get(f"/api/admin/chats/{sid}").json()
    assert detail["ok"] is True
    assert [m["text"] for m in detail["messages"] if m["role"] == "assistant"] == [notice["text"]]


def test_scheduled_order_saves_single_scheduled_received_chat_notice(client, tmp_store, stub_dk):
    """예약주문(scheduled_for) 접수 — '예약주문되었습니다.' + 예약 일시 말풍선 딱 1개만 저장·반환."""
    sid = "order-scheduled-0001"
    resp = client.post(
        "/api/orders", json=_order_payload(session_id=sid, scheduled_for="2026-12-22 10:00")
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    order_id = data["order_id"]
    notice = data.get("chat_notice")
    assert isinstance(notice, dict) and isinstance(notice["id"], int)
    assert notice["text"] == (
        f"📅 예약주문되었습니다. · 주문번호 {order_id}\n예약 일시: 2026-12-22 10:00"
    )
    assert "캡쳐본" not in notice["text"]
    assert "주문접수되었습니다" not in notice["text"]

    polled = _session_msgs(client, sid)
    assert [(m["role"], m["text"]) for m in polled] == [("assistant", notice["text"])]


def test_cash_order_gets_only_received_notice_without_bank_transfer_line(client, tmp_store, stub_dk):
    sid = "order-cash-0002"
    resp = client.post("/api/orders", json=_order_payload(session_id=sid, payment_method="cash"))
    assert resp.status_code == 201, resp.text
    data = resp.json()
    order_id = data["order_id"]
    notice = data.get("chat_notice")
    assert isinstance(notice, dict)
    assert notice["text"] == f"✅ 주문접수되었습니다. · 주문번호 {order_id}"
    polled = _session_msgs(client, sid)
    assert [m["text"] for m in polled] == [notice["text"]]
    assert all("캡쳐본" not in m["text"] for m in polled)


def test_order_without_session_has_no_chat_notice(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=_order_payload(payment_method="bank_transfer"))
    assert resp.status_code == 201, resp.text
    assert resp.json().get("chat_notice") is None


def test_order_received_and_preparing_chat_notice_helpers():
    assert orders_mod.order_received_chat_notice("WR-20261223-001") == (
        "✅ 주문접수되었습니다. · 주문번호 WR-20261223-001"
    )
    assert orders_mod.order_received_chat_notice("WR-20261223-002", "2026-12-23 18:55") == (
        "📅 예약주문되었습니다. · 주문번호 WR-20261223-002\n예약 일시: 2026-12-23 18:55"
    )
    # T 구분자·초가 와도 'YYYY-MM-DD HH:MM' 으로 맞춘다
    assert orders_mod.order_received_chat_notice("WR-20261223-003", "2026-12-23T18:55:00") == (
        "📅 예약주문되었습니다. · 주문번호 WR-20261223-003\n예약 일시: 2026-12-23 18:55"
    )
    assert orders_mod.preparing_chat_notice("bank_transfer") == PREPARING_BANK_TEXT
    assert orders_mod.preparing_chat_notice("cash") == PREPARING_TEXT
    assert orders_mod.preparing_chat_notice("pay_on_delivery") == PREPARING_TEXT
    assert orders_mod.preparing_chat_notice("") == PREPARING_TEXT


def test_preparing_status_sends_bank_transfer_capture_notice_once(client, tmp_store, stub_dk):
    """사장님이 '준비 중'으로 바꿀 때 — 계좌이체는 준비중입니다. + 이체 후 캡쳐본 안내 1회 자동 발송."""
    sid = "prep-bank-transfer-0001"
    data = client.post("/api/orders", json=_order_payload(session_id=sid)).json()
    order_id = data["order_id"]
    login(client)

    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True
    assert body["order"]["status"] == "preparing"
    assert body["preparing_notice_sent"] is True

    msgs = _session_msgs(client, sid)
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("assistant", f"✅ 주문접수되었습니다. · 주문번호 {order_id}"),
        ("assistant", PREPARING_BANK_TEXT),
    ]
    assert tmp_store.get_order(order_id)["preparing_notice_sent"] is True

    # 같은 주문에 다시 '준비 중'을 눌러도(이미 준비 중) 중복 발송 없음
    again = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["preparing_notice_sent"] is False
    assert len(_session_msgs(client, sid)) == 2


def test_preparing_status_sends_only_preparing_notice_for_cash(client, tmp_store, stub_dk):
    sid = "prep-cash-0001"
    data = client.post(
        "/api/orders", json=_order_payload(session_id=sid, payment_method="cash")
    ).json()
    order_id = data["order_id"]
    login(client)
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r.status_code == 200, r.text
    assert r.json()["preparing_notice_sent"] is True
    msgs = _session_msgs(client, sid)
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("assistant", f"✅ 주문접수되었습니다. · 주문번호 {order_id}"),
        ("assistant", PREPARING_TEXT),
    ]
    assert all("캡쳐본" not in m["text"] for m in msgs)


def test_preparing_status_without_session_changes_status_without_notice(client, tmp_store, stub_dk):
    data = client.post("/api/orders", json=_order_payload(payment_method="bank_transfer")).json()
    order_id = data["order_id"]
    login(client)
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True
    assert r.json()["preparing_notice_sent"] is False
    assert tmp_store.get_order(order_id)["status"] == "preparing"
    assert tmp_store.get_order(order_id)["preparing_notice_sent"] is False


def test_chat_html_shows_single_order_received_chat_notice(client):
    html = client.get("/chat").text
    submit = html[html.index("async function submitOrder()"):html.index("// ---- order tracker ----")]
    # 서버 chat_notice 를 그대로 보여 주고 기억한다 — 세션이 없을 때만 같은 문구를 화면에서 직접 만든다
    assert "data.chat_notice && data.chat_notice.text" in submit
    assert "rememberServerMessage(data.chat_notice);" in submit
    assert 'addMessage("assistant", receivedText);' in submit
    assert '"📅 예약주문되었습니다. · 주문번호 "' in submit
    assert '"✅ 주문접수되었습니다. · 주문번호 "' in submit
    # 접수 말풍선은 1개만 — chat_notice 를 별도 말풍선으로 또 그리지 않는다
    assert 'addMessage("assistant", data.chat_notice.text);' not in html
    assert submit.count('addMessage("assistant", receivedText);') == 1


# ---------------------------------------------------------------------------
# OFF 자유질문 연속 시나리오 — 알러지약 → 백초시럽 → 모르는 문의(첫 직원 대기)
#   → 조제약(카테고리 안내) → 모르는 문의(2차 직원 대기) — 절대 무응답으로 두지 않는다 (2026-12-23)
# ---------------------------------------------------------------------------

class _ScenarioDeliveryK:
    """한 세션에서 알러지약·백초시럽·조제약·모르는 문의를 연속 검증하는 스텁."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.items = [
            {"id": "1", "name": "탁센 400 이부프로펜(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중", "description": ""},
            {"id": "2", "name": "시로제노 1박스 10캡슐 알러지약", "category_name": "코감기약/알러지비염/알러지약/코세척제", "status": "판매중", "description": "알레르기성 비염"},
            {"id": "3", "name": "지르텍 Zyrtec 10mg 1박스 10정", "category_name": "코감기약/알러지비염/알러지약/코세척제", "status": "판매중", "description": ""},
            {"id": "4", "name": "백초시럽 1박스 10포", "category_name": "기침,가래 목 감기약", "status": "판매중", "description": ""},
        ]

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        q = str(query or "").lower().replace(" ", "")
        if not q:
            return {"items": []}
        out = []
        for item in self.items:
            name = item["name"].lower().replace(" ", "")
            tokens = [tok for tok in str(query or "").lower().split() if len(tok) >= 2]
            if q in name or any(tok in name for tok in tokens):
                out.append(dict(item))
        return {"items": out[:limit]}

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for item in self.items:
            if str(item["id"]) == str(product_id):
                return dict(item)
        return None

    def get_categories(self):
        self.calls.append(("get_categories",))
        return {"categories": [
            {"id": "1", "name": "증상별15세이상성인조제약(전문의약품)", "is_hidden": False},
            {"id": "52909", "name": "어린이조제약(만3세이상~만15세미만)", "is_hidden": False},
        ]}


def test_off_sequence_allergy_backcho_unknown_compounded_never_silent(client, ai_off_default, install_fake, monkeypatch):
    fake = install_fake([])
    dk = _ScenarioDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "auto-off-seq-0001"

    # 1) 알러지약 → 시로제노·지르텍 카테고리 안내 (자동 응답 · 직원 대기 아님)
    r1 = client.post("/api/chat", json=_user_msg("알러지약", session_id=sid)).json()
    assert r1["code"] == "medicine_lookup_found" and r1["needs_staff"] is False
    assert "시로제노" in r1["reply"] and "지르텍" in r1["reply"]
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False

    # 2) 백초시럽 → 약 이름 조회 자동 안내
    r2 = client.post("/api/chat", json=_user_msg("백초시럽", session_id=sid)).json()
    assert r2["code"] == "medicine_lookup_found" and r2["needs_staff"] is False
    assert "기침,가래 목 감기약" in r2["reply"]

    # 3) 모르는 문의(코로나 키트) → 첫 직원 대기: 기존 긴 안내
    r3 = client.post("/api/chat", json=_user_msg("코로나 키트", session_id=sid)).json()
    assert r3["code"] == "staff_reply_off"
    assert r3["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert r3["needs_staff"] is True

    # 4) 조제약 → 직원 대기 중이어도 카테고리 안내가 우선 응답 (직원 대기로 빠지지 않는다)
    r4 = client.post("/api/chat", json=_user_msg("조제약", session_id=sid)).json()
    assert r4["code"] == "medicine_lookup_found"
    assert r4["reply"] == "전체메뉴에 카테고리 증상별15세이상성인조제약(전문의약품)에서 보시고 해당 증상 조제약으로 주문하시면 됩니다."
    assert r4["needs_staff"] is False

    # 5) 이미 직원 대기 중인데 또 모르는 문의 → 무응답이 아니라 짧은 접수 안내를 반드시 보낸다
    r5 = client.post("/api/chat", json=_user_msg("독감 키트", session_id=sid)).json()
    assert r5["code"] == "staff_waiting"
    assert r5["reply"] == "약국 직원이 확인 후 답변드리겠습니다."
    assert r5["reply"] != ""
    assert r5["skip_ai_reply"] is True
    assert r5["needs_staff"] is True
    assert isinstance(r5["assistant_message_id"], int)
    assert fake.messages.calls == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert msgs[-2]["role"] == "user" and msgs[-2]["text"] == "독감 키트"
    assert msgs[-1]["role"] == "assistant" and msgs[-1]["text"] == "약국 직원이 확인 후 답변드리겠습니다."

    # 6) 직원 직접 답변(staff_takeover) 중에는 자동 응답이 끼어들지 않는다 (기존 유지)
    server.chat_session_store.set_staff_takeover(sid, True)
    r6 = client.post("/api/chat", json=_user_msg("코로나 키트", session_id=sid)).json()
    assert r6["code"] == "staff_takeover"
    assert r6["reply"] == ""
    assert r6["skip_ai_reply"] is True


def test_chat_html_renders_staff_waiting_ack_even_when_skip_ai_reply(client):
    """skip_ai_reply 응답이라도 reply 가 있으면(2차 직원 대기 접수 안내) 말풍선을 그린다."""
    html = client.get("/chat").text
    assert "if (data.skip_ai_reply)" in html
    assert "if (data.reply) {" in html
    assert 'addMessage("assistant", data.reply);' in html
