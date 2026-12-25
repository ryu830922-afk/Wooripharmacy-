# -*- coding: utf-8 -*-
"""👋 순수 인사 자동안내 · [약국직원연결] 버튼 · 직원 연결 요청.

- `ai_chat.is_greeting_only_message(text)` — 문장부호·이모지를 걷어낸 뒤 순수 인사 표현만으로
  이뤄진 메시지만 True. 약 이름·증상·질문·요청·숫자가 섞이면 절대 True 가 아니다.
- POST /api/chat — 순수 인사는 AI 호출 0원 · 직원 연결 알람(needs_staff)/종 알람/관리자 푸시 없이
  안내 문구 + [약국직원연결] 버튼(action_buttons)만 보낸다.
- POST /api/chat + action "connect_staff" — [약국직원연결] 버튼 클릭. AI 호출 0원으로
  needs_staff=True · unread +1 · 관리자 푸시 1회 · "잠시만 기다려주세요. 직원을 연결해 드릴게요."
- /chat — 인라인 둥근 버튼 · 클릭 후 비활성화(중복 클릭 방지) · 미러 모드 보호 · 복원/폴링 표시.
"""

from __future__ import annotations

import copy
import re
from types import SimpleNamespace

import pytest

import ai_chat
import server


# ---------------------------------------------------------------------------
# 공통 도우미 (기존 테스트와 같은 방식의 가짜 Anthropic SDK)
# ---------------------------------------------------------------------------

class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "text", "text": self.text}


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
        return self.responses.pop(0)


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


@pytest.fixture()
def admin_pushes(monkeypatch):
    """사장님 기기 푸시(_push_admin) 호출 기록."""
    calls: list[tuple] = []

    def _fake_push_admin(*args, **kwargs):
        calls.append((args, kwargs))
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_admin", _fake_push_admin)
    return calls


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


EXACT_GREETING_MESSAGE = (
    "안녕하세요! 우리약국입니다. 약국 직원연결을 원하시면 약국직원연결 버튼을 눌러주세요."
)
EXACT_GREETING_ACTIVE_ORDER_MESSAGE = (
    "안녕하세요! 직원연결이 필요하신 경우 직원연결 버튼을 눌러서 말씀해주세요."
)
EXACT_CONNECT_REPLY = "잠시만 기다려주세요. 직원을 연결해 드릴게요."
EXACT_GREETING_BUTTONS = [{"id": "connect_staff", "label": "약국직원연결"}]
EXACT_GENERAL_MESSAGE = "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다."


# ---------------------------------------------------------------------------
# ① 판별 단위 테스트 — 순수 인사
# ---------------------------------------------------------------------------

GREETING_ONLY_MESSAGES = [
    "안녕하세요",
    "안녕하세요!",
    "안녕하세요~",
    "안녕하세요?",
    "안녕하세요.",
    "안녕하세요 👋",
    "안녕하세요 🙂",
    "안녕하세여",
    "안녕하세요요",
    "안녕하십니까",
    "안녕하십니까?",
    "안녕하세용",
    "안녕",
    "안녕!",
    "안뇽",
    "하이",
    "하이~",
    "헬로",
    "hello",
    "Hello!",
    "hi",
    "Hi~",
    "hey",
    "good morning",
    "Good Morning!",
    "반갑습니다",
    "반가워요",
    "수고하세요",
    "수고하십니다",
    "수고 많으세요",
    "좋은 아침입니다",
    "좋은 아침이에요",
    "좋은 하루",
    "좋은 하루 보내세요",
    "좋은 하루 되세요",
    "네 안녕하세요",
    "네, 안녕하세요!",
    "안녕하세요 네",
    "안녕하세요 감사합니다",
    "   안녕하세요   ",
]


@pytest.mark.parametrize("text", GREETING_ONLY_MESSAGES)
def test_greeting_only_message_returns_true_for_pure_greetings(text):
    assert ai_chat.is_greeting_only_message(text) is True


# 약 이름·증상·질문·요청·숫자 등 실질 내용이 함께 있는 문장은 절대 True 가 되면 안 된다.
GREETING_WITH_CONTENT_MESSAGES = [
    "안녕하세요 타이레놀 있나요?",
    "안녕하세요 배송 언제 와요?",
    "안녕하세요 배송 언제 오나요?",
    "안녕하세요 주문 취소하고 싶어요",
    "안녕하세요 감기약 있나요?",
    "안녕하세요 영업시간 알려주세요",
    "안녕하세요 두통약 추천해 주세요",
    "안녕하세요 2개 주세요",
    "안녕하세요 주소 바꿀게요",
    "안녕하세요 카드 되나요?",
    "하이 타이레놀 있어요?",
    "hi 타이레놀",
    "hello 배달 언제 와요",
    "반갑습니다 두통약 있어요?",
    "좋은 하루 보내세요! 배송 언제 와요?",
    "좋은 아침입니다 오늘 영업하나요?",
    "안녕하세요? 혹시 약국이 몇 시까지 해요?",
    "네 안녕하세요 타이레놀 있나요?",
    "안녕하세요안녕하세요 타이레놀",
    "1",
    "2개 주세요",
    "네",
    "감사합니다",
    "",
    "   ",
    "~~~",
    "👋",
    "👍",
]


@pytest.mark.parametrize("text", GREETING_WITH_CONTENT_MESSAGES)
def test_greeting_only_message_returns_false_when_real_content_is_mixed(text):
    assert ai_chat.is_greeting_only_message(text) is False


def test_greeting_helper_handles_non_string_input():
    assert ai_chat.is_greeting_only_message(None) is False
    assert ai_chat.is_greeting_only_message(123) is False


def test_greeting_message_and_button_constants_exact():
    assert ai_chat.GREETING_GUIDE_MESSAGE == EXACT_GREETING_MESSAGE
    assert ai_chat.GREETING_ACTIVE_ORDER_MESSAGE == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert ai_chat.STAFF_CONNECT_REQUESTED_MESSAGE == EXACT_CONNECT_REPLY
    assert [dict(b) for b in ai_chat.CONNECT_STAFF_ACTION_BUTTONS] == EXACT_GREETING_BUTTONS


# ---------------------------------------------------------------------------
# ② 순수 인사 — AI 0원 · 직원 연결 알람 없음 · 안내 문구 + [약국직원연결] 버튼
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["안녕하세요", "안녕하세요!", "안녕", "하이", "hi", "네 안녕하세요"])
def test_greeting_in_ai_off_default_returns_guide_and_button_without_staff_alarm(
    client, ai_off_default, install_fake, stub_dk, admin_pushes, text
):
    fake = install_fake([])
    sid = "greet-off-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS
    assert data["needs_staff"] is False
    assert data["ai_auto_reply_enabled"] is False
    assert data["quick_reply"] is False
    assert data["skip_ai_reply"] is False
    assert data["products"] == []
    assert isinstance(data["user_message_id"], int)
    assert isinstance(data["assistant_message_id"], int)

    # AI 0회 · 배달K 0회 · 사장님 푸시 0회
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    assert admin_pushes == []

    # 손님 메시지·안내 문구 모두 대화 기록에 정상 저장 + 안내 말풍선에 버튼 정보 저장
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", text),
        ("assistant", EXACT_GREETING_MESSAGE),
    ]
    assert msgs[0]["needs_staff"] is False
    assert msgs[1]["action_buttons"] == EXACT_GREETING_BUTTONS

    # needs_staff · unread_by_staff 모두 올라가지 않는다 (🔔 종 알람 없음)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == 0

    login(client)
    chats = client.get("/api/admin/chats").json()
    row = {s["session_id"]: s for s in chats["sessions"]}[sid]
    assert row["needs_staff"] is False
    assert int(row["unread_by_staff"] or 0) == 0


def test_greeting_with_ai_auto_reply_on_does_not_call_ai(client, install_fake, stub_dk, admin_pushes):
    """전역 AI 자동 답변 ON 이어도 순수 인사는 AI 를 부르지 않는다."""
    fake = install_fake([])
    sid = "greet-ai-on-0001"
    data = _post(client, "안녕하세요", sid)

    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS
    assert data["ai_auto_reply_enabled"] is True
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert admin_pushes == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "안녕하세요"),
        ("assistant", EXACT_GREETING_MESSAGE),
    ]
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False and int(session["unread_by_staff"] or 0) == 0


def test_greeting_without_session_returns_guide_and_button(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("안녕하세요")).json()
    assert data["ok"] is True
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS
    assert data["needs_staff"] is False
    assert data["session_id"] is None
    assert data["user_message_id"] is None
    assert data["assistant_message_id"] is None
    assert fake.messages.calls == []
    assert stub_dk.calls == []


def test_greeting_while_already_waiting_keeps_existing_needs_staff_and_adds_no_push(
    client, ai_off_default, install_fake, stub_dk, admin_pushes
):
    fake = install_fake([])
    sid = "greet-waiting-0001"
    first = _post(client, "배송 확인 부탁해요", sid)
    assert first["needs_staff"] is True
    pushes_before = len(admin_pushes)
    unread_before = int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0)

    greet = _post(client, "안녕하세요", sid)
    assert greet["code"] == "greeting"
    assert greet["reply"] == EXACT_GREETING_MESSAGE
    assert greet["action_buttons"] == EXACT_GREETING_BUTTONS
    assert greet["needs_staff"] is True   # 이미 대기 중이던 상태는 그대로 (새로 올리지도, 끄지도 않는다)
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before
    assert int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0) == unread_before


def test_greeting_after_staff_reply_does_not_ring_bell_or_call_ai(
    client, tmp_store, stub_dk, ai_off_default, install_fake, admin_pushes
):
    fake = install_fake([])
    sid = "greet-takeover-0001"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]

    first = _post(client, "빨리배송해 주세요", sid)
    assert first["code"] == "staff_reply_off" and first["reply"] == EXACT_GENERAL_MESSAGE
    login(client)
    replied = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "출발했습니다."})
    assert replied.status_code == 200 and replied.json()["staff_takeover"] is True
    pushes_before = len(admin_pushes)
    unread_before = int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0)

    greet = _post(client, "안녕하세요", sid)
    assert greet["code"] == "greeting"
    assert greet["reply"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE   # 진행 중 주문이 있는 세션 → 주문 접수 후 문구
    assert greet["action_buttons"] == EXACT_GREETING_BUTTONS
    assert greet["staff_takeover"] is True   # AI 일시정지 상태 유지
    assert greet["needs_staff"] is False
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == unread_before

    # 🔔 종 알람 재료 — 읽지 않은 수·직원 연결 요청 모두 0 이라 울리지 않는다
    card = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}[oid]
    assert int(card.get("chat_unread_count") or 0) == 0
    assert not card.get("chat_needs_staff")


def test_greeting_via_quick_reply_source_still_goes_to_ai(client, install_fake, stub_dk):
    """빠른질문(source=quick_reply)으로 보낸 인사는 기존 빠른질문 자동응대 흐름을 유지한다."""
    fake = install_fake([_FakeResponse([_TextBlock("안녕하세요! 무엇을 도와드릴까요?")])])
    sid = "greet-quick-0001"
    data = _post(client, "안녕하세요", sid, source="quick_reply")
    assert data["code"] != "greeting"
    assert data["quick_reply"] is True
    assert len(fake.messages.calls) == 1


# ---------------------------------------------------------------------------
# ③ 복합 문장은 인사 무알림 분기를 타지 않고 기존처럼 정상 응대
# ---------------------------------------------------------------------------

# '안녕하세요 타이레놀 있나요?'는 2026-12-25부터 인사말을 떼고 약 이름 조회(카테고리 안내 · needs_staff=False)로 처리한다.
# (tests/test_medicine_lookup.py::test_off_greeting_prefixed_tylenol_question_guides_category 참고)
@pytest.mark.parametrize("text", ["안녕하세요 배송 언제 와요?", "안녕하세요 주문 취소할래요"])
def test_compound_greeting_message_does_not_use_greeting_branch_when_ai_off(
    client, ai_off_default, install_fake, stub_dk, admin_pushes, text
):
    fake = install_fake([])
    sid = "greet-compound-off-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] != "greeting"
    assert data["reply"] != EXACT_GREETING_MESSAGE
    assert "action_buttons" not in data
    assert data["needs_staff"] is True
    assert data["reply"] != ""
    assert fake.messages.calls == []  # AI 자동 답변 OFF 이므로 AI 미호출 (기존 흐름 유지)

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert msgs[0]["role"] == "user" and msgs[0]["text"] == text
    assert any(m["role"] == "assistant" and m["text"] for m in msgs)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) >= 1
    assert len(admin_pushes) == 1


@pytest.mark.parametrize(
    "text",
    ["안녕하세요 타이레놀 있나요?", "안녕하세요 배송 언제 오나요?", "안녕하세요 주문 취소하고 싶어요"],
)
def test_compound_greeting_message_still_calls_ai_when_ai_auto_reply_on(client, install_fake, stub_dk, text):
    fake = install_fake([_FakeResponse([_TextBlock("네, 안내드릴게요.")])])
    sid = "greet-compound-on-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["code"] == "ok"
    assert data["reply"] == "네, 안내드릴게요."
    assert "action_buttons" not in data
    assert len(fake.messages.calls) == 1


# ---------------------------------------------------------------------------
# ③-2 주문 접수 전 vs 주문 접수 후 인사 문구 분기
# ---------------------------------------------------------------------------

def test_greeting_with_active_order_flag_uses_active_order_message(
    client, ai_off_default, install_fake, stub_dk, admin_pushes
):
    """요청 body has_active_order=true → 주문 접수 후 인사 문구 · AI 0회 · 직원 연결 알람 없음."""
    fake = install_fake([])
    sid = "greet-active-flag-0001"
    data = _post(client, "안녕하세요", sid, has_active_order=True)

    assert data["ok"] is True
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    assert admin_pushes == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "안녕하세요"),
        ("assistant", EXACT_GREETING_ACTIVE_ORDER_MESSAGE),
    ]
    assert msgs[1]["action_buttons"] == EXACT_GREETING_BUTTONS
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == 0


def test_greeting_with_active_order_flag_string_true_also_uses_active_order_message(
    client, ai_off_default, install_fake, stub_dk
):
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("안녕하세요", has_active_order="true")).json()
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS
    assert fake.messages.calls == []


def test_greeting_with_active_order_flag_false_uses_pre_order_message(
    client, ai_off_default, install_fake, stub_dk
):
    fake = install_fake([])
    sid = "greet-inactive-flag-0001"
    data = _post(client, "안녕하세요", sid, has_active_order=False)
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS


@pytest.mark.parametrize("status", ["pending", "preparing", "delivering"])
def test_greeting_detects_active_order_by_session_id_without_flag(
    client, tmp_store, ai_off_default, install_fake, stub_dk, admin_pushes, status
):
    """프론트가 플래그를 안 보내도 session_id 로 연결된 진행 중 주문이 있으면 주문 접수 후 문구."""
    fake = install_fake([])
    sid = f"greet-active-session-{status}"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]
    if status != "pending":
        if status == "preparing":
            tmp_store.update_status(oid, "preparing")
        elif status == "delivering":
            tmp_store.update_status(oid, "preparing")
            tmp_store.update_status(oid, "delivering")
    pushes_before = len(admin_pushes)   # 주문 생성 푸시는 제외 — 인사가 새 푸시를 보내지 않는지만 본다

    data = _post(client, "안녕하세요", sid)
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    assert len(admin_pushes) == pushes_before
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == 0


def test_greeting_uses_pre_order_message_after_order_completed(
    client, tmp_store, ai_off_default, install_fake, stub_dk
):
    fake = install_fake([])
    sid = "greet-order-completed-0001"
    oid = _create_order(client, session_id=sid)["order_id"]
    tmp_store.update_status(oid, "preparing")
    tmp_store.update_status(oid, "delivering")
    tmp_store.update_status(oid, "completed")

    data = _post(client, "안녕하세요", sid)
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS


def test_greeting_uses_pre_order_message_after_order_cancelled(
    client, tmp_store, ai_off_default, install_fake, stub_dk
):
    fake = install_fake([])
    sid = "greet-order-cancelled-0001"
    oid = _create_order(client, session_id=sid)["order_id"]
    tmp_store.update_status(oid, "cancelled", reason="무응답")

    data = _post(client, "안녕하세요", sid)
    assert data["code"] == "greeting"
    assert data["reply"] == EXACT_GREETING_MESSAGE
    assert data["action_buttons"] == EXACT_GREETING_BUTTONS


def test_greeting_active_order_flag_wins_even_if_session_has_no_order(
    client, ai_off_default, install_fake, stub_dk
):
    """활성 주문이 서버에 없어도 요청의 has_active_order 가 truthy 면 주문 접수 후 문구."""
    fake = install_fake([])
    sid = "greet-flag-only-0001"
    assert server.order_store.has_active_order_for_session(sid) is False
    data = _post(client, "안녕하세요", sid, has_active_order=1)
    assert data["reply"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE


def test_active_greeting_connect_staff_button_still_connects_staff(
    client, tmp_store, ai_off_default, install_fake, stub_dk, admin_pushes
):
    """주문 접수 후 인사에서도 [약국직원연결] 버튼은 기존과 동일하게 동작한다."""
    fake = install_fake([])
    sid = "greet-active-connect-0001"
    _create_order(client, session_id=sid)
    pushes_before = len(admin_pushes)   # 주문 생성 푸시는 제외

    greet = _post(client, "안녕하세요", sid)
    assert greet["code"] == "greeting"
    assert greet["reply"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert greet["action_buttons"] == EXACT_GREETING_BUTTONS
    assert len(admin_pushes) == pushes_before

    clicked = _post(client, "약국직원연결", sid, action="connect_staff")
    assert clicked["code"] == "staff_connect_requested"
    assert clicked["reply"] == EXACT_CONNECT_REPLY
    assert clicked["needs_staff"] is True
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before + 1
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) == 1


def test_has_active_order_for_session_helper(tmp_store):
    assert tmp_store.has_active_order_for_session("") is False
    assert tmp_store.has_active_order_for_session("no-such-session") is False


# ---------------------------------------------------------------------------
# ④ [약국직원연결] 버튼 클릭 — AI 0원 · needs_staff · unread +1 · 관리자 푸시 1회
# ---------------------------------------------------------------------------

def test_connect_staff_action_returns_waiting_reply_and_rings_admin_bell(
    client, ai_off_default, install_fake, stub_dk, admin_pushes
):
    fake = install_fake([])
    sid = "connect-staff-0001"
    # 먼저 인사 → 알람 없음
    greet = _post(client, "안녕하세요", sid)
    assert greet["code"] == "greeting" and greet["needs_staff"] is False and admin_pushes == []
    assert int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0) == 0

    # [약국직원연결] 버튼 클릭 신호
    data = _post(client, "약국직원연결", sid, action="connect_staff")

    assert data["ok"] is True
    assert data["code"] == "staff_connect_requested"
    assert data["reply"] == EXACT_CONNECT_REPLY
    assert data["needs_staff"] is True
    assert data["skip_ai_reply"] is False
    assert data["products"] == []
    assert isinstance(data["user_message_id"], int)
    assert isinstance(data["assistant_message_id"], int)

    # AI 0회 · 배달K 0회 · 관리자 푸시 1회
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    assert len(admin_pushes) == 1
    args, _kwargs = admin_pushes[0]
    assert args and args[0] == "💬 새 손님 문의"

    # 대화 기록: 손님 '약국직원연결'(needs_staff=True) + 어시스턴트 안내 문구
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "안녕하세요"),
        ("assistant", EXACT_GREETING_MESSAGE),
        ("user", "약국직원연결"),
        ("assistant", EXACT_CONNECT_REPLY),
    ]
    assert msgs[2]["needs_staff"] is True
    assert msgs[3]["action_buttons"] == []

    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) == 1

    # /admin 🔔 종 알람 재료 — needs_staff · unread 1 로 즉시 올라온다
    login(client)
    chats = client.get("/api/admin/chats").json()
    row = {s["session_id"]: s for s in chats["sessions"]}[sid]
    assert row["needs_staff"] is True
    assert int(row["unread_by_staff"] or 0) == 1


def test_connect_staff_boolean_flag_is_also_accepted(client, ai_off_default, install_fake, stub_dk, admin_pushes):
    fake = install_fake([])
    sid = "connect-staff-flag-0001"
    data = _post(client, "약국직원연결", sid, connect_staff=True)
    assert data["code"] == "staff_connect_requested"
    assert data["reply"] == EXACT_CONNECT_REPLY
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert len(admin_pushes) == 1
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) == 1


def test_connect_staff_with_ai_auto_reply_on_does_not_call_ai(client, install_fake, stub_dk, admin_pushes):
    fake = install_fake([])
    sid = "connect-staff-ai-on-0001"
    data = _post(client, "약국직원연결", sid, action="connect_staff")
    assert data["code"] == "staff_connect_requested"
    assert data["reply"] == EXACT_CONNECT_REPLY
    assert data["ai_auto_reply_enabled"] is True
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert len(admin_pushes) == 1


def test_connect_staff_without_session_returns_reply_without_pushes(client, ai_off_default, install_fake, admin_pushes):
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("약국직원연결", action="connect_staff")).json()
    assert data["ok"] is True
    assert data["code"] == "staff_connect_requested"
    assert data["reply"] == EXACT_CONNECT_REPLY
    assert data["needs_staff"] is True
    assert data["session_id"] is None
    assert data["user_message_id"] is None
    assert data["assistant_message_id"] is None
    assert fake.messages.calls == []
    assert admin_pushes == []


def test_connect_staff_direct_text_is_treated_as_connect(client, ai_off_default, install_fake, stub_dk, admin_pushes):
    """버튼 신호 없이 '약국직원연결'(공백 변형 포함) 텍스트만 와도 직원 연결로 처리한다."""
    fake = install_fake([])
    sid = "connect-staff-text-0001"
    data = _post(client, "약국 직원 연결", sid)
    assert data["code"] == "staff_connect_requested"
    assert data["reply"] == EXACT_CONNECT_REPLY
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert len(admin_pushes) == 1


def test_connect_staff_does_not_match_sentence_with_extra_content(client, ai_off_default, install_fake, stub_dk, admin_pushes):
    fake = install_fake([])
    sid = "connect-staff-sentence-0001"
    data = _post(client, "약국직원연결이 뭐예요?", sid)
    assert data["code"] != "staff_connect_requested"
    assert data["needs_staff"] is True  # 기존 일반 문의 흐름(직원 답변 대기)
    assert fake.messages.calls == []


def test_connect_staff_after_staff_reply_rings_bell_again(client, tmp_store, stub_dk, ai_off_default, install_fake, admin_pushes):
    fake = install_fake([])
    sid = "connect-staff-takeover-0001"
    _create_order(client, session_id=sid)
    _post(client, "빨리배송해 주세요", sid)
    login(client)
    replied = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "출발했습니다."})
    assert replied.status_code == 200 and replied.json()["staff_takeover"] is True
    pushes_before = len(admin_pushes)

    data = _post(client, "약국직원연결", sid, action="connect_staff")
    assert data["code"] == "staff_connect_requested"
    assert data["reply"] == EXACT_CONNECT_REPLY
    assert data["staff_takeover"] is True   # 직원 직접 답변 모드 유지
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before + 1
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) == 1


def test_greeting_flow_connect_staff_then_normal_inquiry_pushes_again_with_same_tag(
    client, ai_off_default, install_fake, stub_dk, admin_pushes
):
    fake = install_fake([])
    sid = "connect-staff-flow-0001"
    assert _post(client, "안녕하세요", sid)["code"] == "greeting"
    clicked = _post(client, "약국직원연결", sid, action="connect_staff")
    assert clicked["code"] == "staff_connect_requested"
    assert len(admin_pushes) == 1

    waiting = _post(client, "배송 언제 와요?", sid)
    assert waiting["code"] == "staff_waiting"
    assert waiting["needs_staff"] is True
    assert waiting["reply"] == EXACT_GENERAL_MESSAGE
    # 🔔 이미 직원 대기 중이어도 손님의 새 메시지는 사장님 기기로 다시 푸시(같은 tag 로 교체 알림)
    assert len(admin_pushes) == 2
    args, kwargs = admin_pushes[1]
    assert args[0] == "💬 새 손님 문의"
    assert kwargs.get("tag") == "inquiry:" + sid
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# ⑤ 세션 복원·폴링·미러에서 action_buttons 유지
# ---------------------------------------------------------------------------

def test_poll_and_mirror_return_greeting_action_buttons(client, tmp_store, stub_dk, ai_off_default, install_fake):
    fake = install_fake([])
    sid = "greet-restore-0001"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]

    greet = _post(client, "안녕하세요", sid)
    assert greet["code"] == "greeting"

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assistant = [m for m in polled["messages"] if m["role"] == "assistant"][-1]
    assert assistant["text"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert assistant["action_buttons"] == EXACT_GREETING_BUTTONS

    # after_id 폴링에서도 같은 필드가 실려 온다
    after = client.get(
        f"/api/chat/session/{sid}/messages", params={"after_id": greet["user_message_id"]}
    ).json()
    assert after["messages"][0]["action_buttons"] == EXACT_GREETING_BUTTONS

    # 👁 사장님 미러(손님 화면 보기) — 같은 메시지·버튼 정보가 내려온다
    login(client)
    mirror = client.get(f"/api/admin/orders/{oid}/mirror").json()
    mirror_assistant = [m for m in mirror["messages"] if m["role"] == "assistant"][-1]
    assert mirror_assistant["text"] == EXACT_GREETING_ACTIVE_ORDER_MESSAGE
    assert mirror_assistant["action_buttons"] == EXACT_GREETING_BUTTONS


def test_chat_session_store_persists_action_buttons_and_ignores_on_user_message(tmp_path):
    import chat_sessions

    store = chat_sessions.ChatSessionStore(str(tmp_path / "s.db"))
    sid = "store-action-btn-0001"
    user_msg = store.append_message(
        sid, "user", "안녕하세요", action_buttons=[{"id": "connect_staff", "label": "약국직원연결"}],
    )
    assert user_msg["action_buttons"] == []   # 버튼은 assistant 메시지에만 저장
    ai_msg = store.append_message(
        sid, "assistant", EXACT_GREETING_MESSAGE, action_buttons=[{"id": "connect_staff", "label": "약국직원연결"}],
    )
    assert ai_msg["action_buttons"] == EXACT_GREETING_BUTTONS

    restored = store.messages(sid)
    assert restored[0]["action_buttons"] == []
    assert restored[1]["action_buttons"] == EXACT_GREETING_BUTTONS
    # 잘못된 버튼 항목은 걸러진다
    bad = store.append_message(sid, "assistant", "안내", action_buttons=[{"id": "", "label": "x"}, "nope", {"id": "a", "label": "라벨"}])
    assert bad["action_buttons"] == [{"id": "a", "label": "라벨"}]
    store.close()


# ---------------------------------------------------------------------------
# ⑥ /chat 화면 — 인라인 둥근 버튼 · 중복 클릭 방지 · 미러 보호 · JS 파싱
# ---------------------------------------------------------------------------

def test_chat_html_has_action_button_rendering_and_styles(client):
    html = client.get("/chat").text
    # 버튼 스타일 (둥근 버튼)
    assert ".action-buttons {" in html
    assert ".action-btn {" in html
    assert "border-radius: 999px;" in html
    assert ".action-btn:disabled" in html
    assert ".action-btn.is-clicked" in html

    # 상수·클릭 신호
    assert 'const ACTION_BUTTON_CONNECT_STAFF_TEXT = "약국직원연결";' in html
    assert 'const ACTION_BUTTON_CONNECT_STAFF_ACTION = "connect_staff";' in html
    assert "if (action) body.action = action;" in html
    # 👋 인사 문구 분기 — /api/chat 요청 body 에 진행 중 주문 여부를 함께 보낸다
    assert "body.has_active_order = hasActiveTrackedOrder();" in html

    # addMessage — 7번째 인자 actionButtons · 인라인 버튼 부착
    assert "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {" in html
    assert "function attachActionButtons(body, buttons) {" in html
    assert "function handleActionButtonClick(btn, wrap, actionId) {" in html
    assert 'if (role === "assistant" && hasActionButtons) {' in html
    assert "attachActionButtons(body, actionButtons);" in html
    assert 'btn.setAttribute("data-action-id", actionId);' in html

    # 클릭 후 중복 클릭 방지 (비활성화 + 클릭됨 표시)
    click_fn = html[html.index("function handleActionButtonClick(btn, wrap, actionId) {"):html.index("function buildProductCard(p)")]
    assert 'btn.getAttribute("data-clicked") === "1"' in click_fn
    assert "btn.disabled = true;" in click_fn
    assert 'btn.classList.add("is-clicked");' in click_fn
    assert "sendMessage(ACTION_BUTTON_CONNECT_STAFF_TEXT, { action: ACTION_BUTTON_CONNECT_STAFF_ACTION });" in click_fn

    # 👁 미러 모드 보호 — 버튼 비활성화 + 클릭 핸들러에서도 차단
    attach_fn = html[html.index("function attachActionButtons(body, buttons) {"):html.index("function handleActionButtonClick(btn, wrap, actionId) {")]
    assert "if (MIRROR_MODE || mirror.active) {" in attach_fn
    assert "btn.disabled = true;" in attach_fn
    assert "if (MIRROR_MODE || mirror.active) return;" in click_fn

    # 응답·복원·폴링·미러 모두 action_buttons 를 전달
    assert 'addMessage("assistant", reply, data.products || [], null, !!data.show_delivery_fee_button, !!data.show_severe_symptom_button, data.action_buttons || []);' in html
    assert 'addMessage("assistant", m.text, m.products || [], null, !!m.show_delivery_fee_button, !!m.show_severe_symptom_button, m.action_buttons || []);' in html
    assert 'addMessage("assistant", msg.text, msg.products || [], null, !!msg.show_delivery_fee_button, !!msg.show_severe_symptom_button, msg.action_buttons || []);' in html


def test_chat_html_action_button_clears_bottom_tray_and_badge(client):
    """연욱님 사진(2026-12-25) — '안녕하세요' 답변 말풍선 바로 아래 [약국직원연결] 버튼이
    하단 '여기를 눌러 주문하세요 ↓' 배지/트레이에 반쯤 가려져 잘리던 문제 수정."""
    html = client.get("/chat").text
    css = html[html.index(".chat-list {"):html.index("  .msg { display: flex;")]
    # 하단 주문 tray(전체메뉴보기 버튼·위로 튀어오르는 '여기를 눌러 주문하세요 ↓' 배지)에
    # [약국직원연결] 버튼이 반쯤 잘리지 않도록 .chat-list 아래 여백을 64px 로 늘렸다 (기존 36px + 배지 높이·툼 여유분)
    assert "padding: 14px 12px 64px;" in css
    assert "scroll-padding-bottom: 64px;" in css
    # .menu-bar 는 채팅 목록과 형제(flow)라 배지가 내용을 덮지 않지만, 위로 튀어오르는 배지·그림자가
    # 목록 맨 위에 걸리지 않을 만큼 여유를 둔 것이다
    tray_css = html[html.index(".menu-bar {"):html.index(".menu-hint-badge {")]
    assert "flex: 0 0 auto;" in tray_css

    # attachActionButtons — 버튼 행을 말풍선에 붙인 직후 맨 아래로 고정한다
    attach_fn = html[html.index("function attachActionButtons(body, buttons) {"):html.index("function handleActionButtonClick(btn, wrap, actionId) {")]
    assert "body.appendChild(wrap);" in attach_fn
    assert "revealActionButtons(wrap);" in attach_fn
    assert attach_fn.index("body.appendChild(wrap);") < attach_fn.index("revealActionButtons(wrap);")

    reveal = html[html.index("function revealActionButtons(wrap) {"):html.index("function attachActionButtons(body, buttons) {")]
    assert "pinChatListBottom(list);" in reveal
    assert "requestAnimationFrame(() => { reveal(); requestAnimationFrame(reveal); });" in reveal
    assert "setTimeout(reveal, 160);" in reveal

    # scrollToBottom — 스무스 스크롤(scroll-behavior: smooth)에 맡기지 않고 즉시 맨 아래로 고정하고,
    # 레이아웃이 늦게 바뀌어도(키보드·빠른질문·배지) 한 번 더 고정한다. 손님이 위로 스크롤해 읽고 있으면 건드리지 않는다
    scroll_fn = html[html.index("function pinChatListBottom(list) {"):html.index("// 🛵 '배달기사가 도착했습니다.' 도착 안내 말풍선인지")]
    assert 'list.style.scrollBehavior = "auto";' in scroll_fn
    assert "list.scrollTop = list.scrollHeight;" in scroll_fn
    assert "requestAnimationFrame(() => { pin(true); requestAnimationFrame(() => pin(true)); });" in scroll_fn
    assert "CHAT_LIST_PIN_SETTLE_MS.forEach((ms) => setTimeout(() => pin(false), ms));" in scroll_fn
    assert "CHAT_LIST_MANUAL_SCROLL_GUARD_PX" in scroll_fn


def test_chat_html_inline_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
