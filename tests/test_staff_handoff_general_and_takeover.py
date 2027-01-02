# -*- coding: utf-8 -*-
"""직원 답변 대기 자동 안내 문구 분기 + 직원 답장 후 AI 자동 꺼짐(staff_takeover).

2026-12-24 연욱님 요청
1) "약제품, 증상 관련 질문이외에는 잠시만 기다려주세요 약국직원이 답변 드리겠습니다 문구로 안내해줘"
   - AI 자동 답변 OFF(기본값)에서 자유 문의가 직원 답변 대기로 넘어갈 때
     * 약제품·증상 관련 질문 → 기존 STAFF_REPLY_OFF_GUIDE_MESSAGE (📋 전체메뉴보기 안내 포함)
     * 그 밖의 문의(배송·배달·입금·취소·인사 등) → STAFF_HANDOFF_GENERAL_MESSAGE
       "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다." (전체메뉴보기 없음)
   - 빠른질문 칩(영업 및 배달시간 · 배달받을 장소 배달료 확인 · 병원 안내 · 응급상황)은 기존 그대로.
2) "그리고 내가 답변한 이후는 Ai답변 자동꺼질수 있도록해줘"
   - 직원 답장(POST /api/admin/chats/{sid}/reply) 즉시 staff_takeover=True(AI 일시정지),
     needs_staff=False · unread_by_staff=0.
   - 이후 손님 자유 메시지는 AI 답변도 자동 직원대기 안내도 없이 저장만 되고,
     needs_staff · unread_by_staff 가 다시 올라가 [👁 손님 화면 보기] 🔔 종 알람이 켜진다.
   - 버튼으로 보내는 안내문구(주문접수·준비 중·배달 출발·빠른질문 안내 등)는 그대로 유지된다.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import ai_chat
import ai_settings
import chat_sessions
import orders as orders_mod
import server
import shop_policy


# ---------------------------------------------------------------------------
# 공통 도우미 (기존 테스트와 같은 방식의 가짜 Anthropic SDK)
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


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


def _user_msg(text: str, session_id: str | None = None, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}]}
    if session_id:
        payload["session_id"] = session_id
    payload.update(extra)
    return payload


def _post(client, text: str, sid: str | None = None, **extra) -> dict:
    resp = client.post("/api/chat", json=_user_msg(text, sid, **extra))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _order_payload(**overrides) -> dict:
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create_order(client, **overrides) -> dict:
    resp = client.post("/api/orders", json=_order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


EXACT_GENERAL_MESSAGE = "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다."

GENERAL_FREE_TEXTS = [
    "빨리배송해 주세요",
    "지금 배송해주세요",
    "언제 배송되나요",
    "배달 언제 와요",
    "배송 확인 부탁해요",
    "입금했어요",
    "계좌이체 했어요",
    "계좌번호 알려주세요",
    "주문 취소해주세요",
    "환불해주세요",
    "카드 되나요?",
    "주차 되나요",
    # ('영업시간 알려주세요' 는 2027-01-02부터 동적 영업시간 자동 답변 → tests/test_store_hours_auto_reply.py)
    # '안녕하세요' 같은 순수 인사 메시지는 2026-12-25부터 안내 문구+[약국직원연결] 버튼(greeting)으로 처리한다
    # (tests/test_greeting_and_staff_connect.py 참고)
]

# 약 이름 조회(자동 응답)가 아니라 직원 대기로 남는 약제품·증상 문의 — 기존 전체메뉴보기 안내 유지
MEDICINE_OR_SYMPTOM_FREE_TEXTS = [
    "기침해요",
    "두통약 추천해줘",
    "온몸에 두드러기가 나고 간지러워요",
    "이 약 먹어도 돼요?",
    "코로나 키트",
]


# ---------------------------------------------------------------------------
# ① 약제품·증상 질문 판별 단위 테스트
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", GENERAL_FREE_TEXTS + ["약국 전화번호 알려주세요", "예약 변경해주세요", "출발했나요?"])
def test_classifier_returns_false_for_general_service_questions(text):
    assert ai_chat.is_medicine_or_symptom_inquiry(text) is False


@pytest.mark.parametrize(
    "text",
    MEDICINE_OR_SYMPTOM_FREE_TEXTS
    + ["위가 아파요", "타이레놀 있나요?", "감기약 있어요?", "아이 해열제 있나요?", "연고 추천해줘", "마스크 있나요"],
)
def test_classifier_returns_true_for_medicine_or_symptom_questions(text):
    assert ai_chat.is_medicine_or_symptom_inquiry(text) is True


def test_new_handoff_message_constant_exact():
    assert ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE == EXACT_GENERAL_MESSAGE
    assert "전체메뉴보기" not in ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
    # 기존 전체메뉴보기 안내는 그대로 남아 있다 (약제품·증상 질문용)
    assert "전체메뉴보기" in ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE


# ---------------------------------------------------------------------------
# ② AI 자동 답변 OFF — 일반 자유 문의 → 짧은 직원 답변 안내(전체메뉴보기 없음)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", GENERAL_FREE_TEXTS)
def test_general_free_text_gets_short_handoff_message_without_menu_link(
    client, ai_off_default, install_fake, stub_dk, text
):
    fake = install_fake([])
    sid = "handoff-gen-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["quick_reply"] is False
    assert data["ai_auto_reply_enabled"] is False
    assert data["needs_staff"] is True
    assert data["skip_ai_reply"] is False
    assert data["reply"] == EXACT_GENERAL_MESSAGE
    assert data["reply"] == ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
    assert "전체메뉴보기" not in data["reply"]
    assert "문의가 접수되었습니다" not in data["reply"]
    # Claude·배달K 어느 쪽도 호출되지 않는다
    assert fake.messages.calls == []
    assert stub_dk.calls == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", text),
        ("assistant", EXACT_GENERAL_MESSAGE),
    ]
    assert msgs[0]["needs_staff"] is True
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True and session["unread_by_staff"] == 1

    # 🔔 [👁 손님 화면 보기] 종 알람 재료 — 관리자 주문/채팅 목록에 needs_staff 로 올라간다
    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["sessions"][0]["session_id"] == sid
    assert chats["sessions"][0]["needs_staff"] is True
    assert chats["sessions"][0]["unread_by_staff"] == 1


def test_general_free_text_without_session_returns_short_handoff_message(client, ai_off_default, install_fake):
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("빨리배송해 주세요")).json()
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == EXACT_GENERAL_MESSAGE
    assert "전체메뉴보기" not in data["reply"]
    assert fake.messages.calls == []


def test_already_waiting_general_inquiry_gets_exact_short_message(
    client, ai_off_default, install_fake, stub_dk, monkeypatch
):
    # 같은 고정 안내가 연달아 나갈 때 3초 중복 저장 방지(모바일 더블탭)에 묶이지 않게 한다
    monkeypatch.setattr(chat_sessions, "DEDUP_WINDOW_SECONDS", -1)
    fake = install_fake([])
    sid = "handoff-repeat-gen"
    first = _post(client, "배달 언제 와요", sid)
    assert first["code"] == "staff_reply_off" and first["reply"] == EXACT_GENERAL_MESSAGE

    second = _post(client, "빨리 배송해주세요", sid)
    assert second["code"] == "staff_waiting"
    assert second["skip_ai_reply"] is True
    assert second["reply"] == EXACT_GENERAL_MESSAGE
    assert "전체메뉴보기" not in second["reply"]
    assert second["needs_staff"] is True

    # 약제품·증상 문의를 이미 기다리는 중에 추가로 보내면 기존 짧은 접수 안내(반복 전체메뉴보기 없음)
    third = _post(client, "두통약 추천해줘", sid)
    assert third["code"] == "staff_waiting"
    assert third["reply"] == ai_chat.STAFF_WAITING_ACK_MESSAGE
    assert third["reply"] == "약국 직원이 확인 후 답변드리겠습니다."
    assert fake.messages.calls == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [m["text"] for m in msgs] == [
        "배달 언제 와요",
        EXACT_GENERAL_MESSAGE,
        "빨리 배송해주세요",
        EXACT_GENERAL_MESSAGE,
        "두통약 추천해줘",
        ai_chat.STAFF_WAITING_ACK_MESSAGE,
    ]


# ---------------------------------------------------------------------------
# ③ 약제품·증상 관련 질문 — 기존 전체메뉴보기 안내 · 약 이름 조회 경로 그대로
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", MEDICINE_OR_SYMPTOM_FREE_TEXTS)
def test_medicine_or_symptom_free_text_keeps_existing_menu_guide_message(
    client, ai_off_default, install_fake, stub_dk, text
):
    fake = install_fake([])
    sid = "handoff-med-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert "전체메뉴보기" in data["reply"]
    assert data["needs_staff"] is True
    assert fake.messages.calls == []


def test_medicine_name_lookup_still_routes_without_staff_handoff(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    sid = "handoff-med-lookup"
    data = _post(client, "타이레놀 있나요?", sid)
    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_found"
    assert data["needs_staff"] is False
    assert "진통해열/소염제" in data["reply"]
    assert "전체메뉴보기" not in data["reply"]
    assert fake.messages.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_quick_reply_chips_keep_existing_routes(client, ai_off_default, install_fake, stub_dk):
    # 칩 문구는 정확히 일치하면 빠른질문으로 인정된다 (기존 규칙 그대로)
    for chip in ("영업 및 배달시간", "배달받을 장소 배달료 확인"):
        assert ai_chat.is_quick_reply_request({}, chip, ai_settings.DEFAULT_QUICK_REPLIES) is True

    # '영업 및 배달시간' — 2027-01-02부터 AI 대신 지금 영업 상태에 맞는 동적 자동 답변 (직원 대기 아님 · AI 호출 0회)
    fake = install_fake([_FakeResponse([_TextBlock("영업시간은 월~토 08:00~22:00입니다.")])])
    hours = _post(client, "영업 및 배달시간", "handoff-chip-hours", source="quick_reply")
    assert hours["ok"] is True and hours["code"] == "store_hours"
    assert hours["store_hours_state"] == "open"
    assert hours["quick_reply"] is True
    assert hours["needs_staff"] is False
    assert hours["reply"] == shop_policy.STORE_HOURS_REPLY_OPEN
    assert "08:00~22:00" in hours["reply"]
    assert fake.messages.calls == []
    assert stub_dk.calls == []

    # '배달받을 장소 배달료 확인' — 기존처럼 배달료 확인 버튼 표시 (직원 대기 아님)
    fake2 = install_fake([
        _FakeResponse([_ToolUseBlock("tu_1", "get_shop_info", {})], stop_reason="tool_use"),
        _FakeResponse([_TextBlock("배달 주소를 입력하시거나 지도에서 배달료 확인을 눌러 주세요.")]),
    ])
    fee = _post(client, "배달받을 장소 배달료 확인", "handoff-chip-fee", source="quick_reply")
    assert fee["ok"] is True and fee["quick_reply"] is True
    assert fee["show_delivery_fee_button"] is True
    assert fee["needs_staff"] is False
    assert len(fake2.messages.calls) == 2


# ---------------------------------------------------------------------------
# ④ 직원 답장 후 AI 자동 꺼짐(staff_takeover) + 🔔 알람 + 버튼 안내 유지
# ---------------------------------------------------------------------------

def test_staff_reply_sets_takeover_clears_flags_and_suppresses_followup_auto_replies(
    client, ai_off_default, install_fake, stub_dk
):
    fake = install_fake([])
    sid = "takeover-admin-reply-0001"
    first = _post(client, "빨리배송해 주세요", sid)
    assert first["code"] == "staff_reply_off" and first["reply"] == EXACT_GENERAL_MESSAGE
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True

    login(client)
    replied = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "지금 출발합니다."})
    assert replied.status_code == 200, replied.text
    body = replied.json()
    assert body["ok"] is True and body["staff_takeover"] is True
    assert body["message"]["role"] == "staff" and body["message"]["text"] == "지금 출발합니다."
    assert body["session"]["staff_takeover"] is True
    assert body["session"]["needs_staff"] is False
    assert body["session"]["unread_by_staff"] == 0
    assert body["counts"]["needs_staff"] == 0

    # 직원 답장 이후 손님 자유 메시지 — AI 답변도, 자동 직원대기 안내도 없이 저장만 된다
    calls_before = list(stub_dk.calls)
    after = _post(client, "지금 어디쯤인가요?", sid)
    assert after["ok"] is True
    assert after["code"] == "staff_takeover"
    assert after["reply"] == ""
    assert after["skip_ai_reply"] is True
    assert after["staff_takeover"] is True
    assert after["needs_staff"] is True
    assert fake.messages.calls == []  # AI 호출 0회
    assert stub_dk.calls == calls_before  # 약/카테고리 조회 0회
    # 자동 안내 문구가 assistant 말풍선으로 저장되지 않는다
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "빨리배송해 주세요"),
        ("assistant", EXACT_GENERAL_MESSAGE),
        ("staff", "지금 출발합니다."),
        ("user", "지금 어디쯤인가요?"),
    ]
    assert all(EXACT_GENERAL_MESSAGE not in m["text"] for m in msgs if m["role"] == "assistant" and m["id"] > msgs[1]["id"])

    # 🔔 알람 재료 — needs_staff·unread_by_staff 가 다시 올라간다
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True
    assert session["needs_staff"] is True
    assert session["unread_by_staff"] == 1

    # 또 답장하면 다시 읽음 처리 + staff_takeover 유지
    replied2 = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "곧 도착해요."}).json()
    assert replied2["staff_takeover"] is True
    assert replied2["session"]["staff_takeover"] is True
    assert replied2["session"]["needs_staff"] is False
    assert replied2["session"]["unread_by_staff"] == 0

    # 이후에도 여전히 AI·자동 직원대기 안내 없음, 손님 메시지는 저장 + 알람 재점등
    third = _post(client, "언제 도착하나요?", sid)
    assert third["code"] == "staff_takeover" and third["reply"] == "" and third["skip_ai_reply"] is True
    assert third["needs_staff"] is True
    assert fake.messages.calls == []
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True and session["unread_by_staff"] == 1 and session["needs_staff"] is True


def test_mirror_view_reply_sets_takeover_and_followup_lights_bell_without_auto_reply(
    client, tmp_store, stub_dk, ai_off_default, install_fake
):
    fake = install_fake([])
    sid = "takeover-mirror-0001"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]

    # 손님 첫 문의 → 일반 문의 안내(짧은 문구) + needs_staff
    first = _post(client, "빨리배송해 주세요", sid)
    assert first["code"] == "staff_reply_off" and first["reply"] == EXACT_GENERAL_MESSAGE
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True

    login(client)
    # [👁 손님 화면 보기] 하단 입력창도 같은 /api/admin/chats/{sid}/reply 로 직원 답장을 보낸다
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "출발했습니다."})
    assert reply.status_code == 200 and reply.json()["staff_takeover"] is True

    mirror = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert mirror["ok"] is True
    assert mirror["staff_takeover"] is True
    assert [m["role"] for m in mirror["messages"]][-1] == "staff"

    # 손님 후속 자유 메시지 → 미러/채팅에 저장되고 종 알람이 다시 켜진다. AI·자동 안내 없음.
    followup = _post(client, "언제 도착해요?", sid)
    assert followup["code"] == "staff_takeover"
    assert followup["reply"] == ""
    assert followup["skip_ai_reply"] is True
    assert followup["staff_takeover"] is True
    assert followup["needs_staff"] is True
    assert fake.messages.calls == []

    mirror2 = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert mirror2["staff_takeover"] is True
    assert mirror2["messages"][-1]["role"] == "user"
    assert mirror2["messages"][-1]["text"] == "언제 도착해요?"
    assert all(m["role"] != "assistant" for m in mirror2["messages"] if m["id"] > reply.json()["message"]["id"])

    # 🔔 [👁 손님 화면 보기] 종 알람이 켜지는 조건 — 관리자 주문 목록 요약
    card = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}[oid]
    assert card["chat_unread_count"] == 1
    assert card["chat_needs_staff"] is True
    assert card["chat_staff_takeover"] is True


def test_global_ai_auto_reply_on_still_paused_after_staff_reply(client, tmp_store, stub_dk, install_fake):
    """전역 AI 자동 답변 ON 이어도 직원이 답장한 세션은 이후 AI 답변·자동 안내가 꺼진다."""
    sid = "takeover-ai-on-0001"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]

    # 전역 ON — 첫 자유 문의는 AI 가 답변한다
    fake = install_fake([_FakeResponse([_TextBlock("네, 타이레놀 500mg 있습니다.")])])
    first = _post(client, "타이레놀 있나요?", sid)
    assert first["code"] == "ok" and first["ai_auto_reply_enabled"] is True
    assert len(fake.messages.calls) == 1

    login(client)
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "네, 바로 준비해 드릴게요."})
    assert reply.status_code == 200 and reply.json()["staff_takeover"] is True
    mirror = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert mirror["staff_takeover"] is True

    # 직원 답장 후 — AI 가 호출되면 AssertionError 나는 가짜로 교체
    no_ai = install_fake([])
    after = _post(client, "빨리배송해 주세요", sid)
    assert after["ok"] is True
    assert after["code"] == "staff_takeover"
    assert after["reply"] == ""
    assert after["skip_ai_reply"] is True
    assert after["ai_auto_reply_enabled"] is True  # 전역 스위치는 켜져 있어도
    assert after["staff_takeover"] is True  # 이 세션은 AI 일시정지
    assert no_ai.messages.calls == []
    assert stub_dk.calls == []
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True
    assert session["needs_staff"] is True and session["unread_by_staff"] == 1


def test_button_triggered_notices_stay_intact_after_staff_reply(
    client, tmp_store, stub_dk, ai_off_default, install_fake
):
    """직원 답장(AI 일시정지) 이후에도 버튼으로 보내는 안내문구는 그대로 나간다."""
    fake = install_fake([])
    sid = "takeover-notices-0001"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]

    login(client)
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "확인했습니다."})
    assert reply.status_code == 200 and reply.json()["staff_takeover"] is True

    # 1) 사장님 상태 버튼 — '준비 중'(계좌이체 안내 포함)
    prep = client.post(f"/api/admin/orders/{oid}/status", json={"status": "preparing"})
    assert prep.status_code == 200, prep.text
    assert prep.json()["preparing_notice_sent"] is True

    # 2) 사장님 상태 버튼 — '배달 출발'(예상 시간 포함 안내)
    dep = client.post(f"/api/admin/orders/{oid}/status", json={"status": "delivering", "eta_minutes": 20})
    assert dep.status_code == 200, dep.text
    assert dep.json()["delivering_notice_sent"] is True

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    texts = [m["text"] for m in msgs]
    assert any(t == orders_mod.PREPARING_BANK_TRANSFER_CHAT_NOTICE for t in texts)
    assert any(t.startswith("🛵 배달이 출발했습니다!") for t in texts)
    # 직원 답장 이후에도 세션은 여전히 AI 일시정지 상태
    assert server.chat_session_store.get_session(sid)["staff_takeover"] is True

    # 3) 주문 접수 안내 — 같은 세션으로 새 주문이 들어와도 그대로 저장된다
    second = _create_order(client, session_id=sid)
    assert "✅ 주문접수되었습니다" in (second.get("chat_notice") or {}).get("text", "")
    msgs2 = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert any("✅ 주문접수되었습니다" in m["text"] for m in msgs2)

    # 4) 손님 화면에서 버튼 없이(클라이언트 로컬) 기록하는 안내문 — 병원 안내 등은 그대로 기록된다
    local = client.post(
        f"/api/chat/session/{sid}/messages",
        json={"messages": [
            {"role": "user", "text": "병원 안내"},
            {"role": "assistant", "text": "🏥 병원 안내입니다"},
        ]},
    )
    assert local.status_code == 200 and local.json()["ok"] is True
    assert server.chat_session_store.get_session(sid)["staff_takeover"] is True
