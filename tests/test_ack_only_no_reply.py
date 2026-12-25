# -*- coding: utf-8 -*-
"""🤫 손님의 순수 짧은 확인·감사 메시지(네·감사합니다·알겠습니다 등) 무응답 처리.

- `ai_chat.is_ack_only_message(text)` — 문장부호·이모지를 걷어낸 뒤 확인·승낙·감사 표현만으로
  이뤄진 메시지만 True. 질문·요청·약 이름·숫자가 섞이면 절대 True 가 아니다.
- POST /api/chat — 순수 확인·감사 메시지는 대화 기록에만 저장하고
  AI 호출 0회 · "잠시만 기다려주세요..." 자동 답변 없음 · needs_staff/종 알람/관리자 푸시 없음.
- /chat — reply="" · no_reply · silent 응답에서 빈 말풍선(약 아바타만 있는 박스)을 그리지 않는다.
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


EXACT_GENERAL_MESSAGE = "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다."


# ---------------------------------------------------------------------------
# ① 판별 단위 테스트 — 순수 확인·감사 메시지
# ---------------------------------------------------------------------------

ACK_ONLY_MESSAGES = [
    "네",
    "네네",
    "네네네",
    "넵",
    "네엡",
    "예",
    "응",
    "ㅇㅇ",
    "ㅇㅋ",
    "ok",
    "OK!",
    "okay",
    "okey",
    "oki",
    "good",
    "Good!",
    "알겠습니다",
    "알겠어요",
    "알았어요",
    "알았습니다",
    "알겠습니당",
    "확인했습니다",
    "확인했어요",
    "확인",
    "좋아요",
    "좋습니다",
    "그래요",
    "네 알겠습니다",
    "네 확인했습니다",
    "네 감사합니다",
    "네 고맙습니다",
    "감사합니다",
    "감사해요",
    "감사",
    "감사합니당",
    "고맙습니다",
    "고마워요",
    "고맙",
    "땡큐",
    "thanks",
    "Thank you!",
    "thx",
    "ty",
    "네 감사합니다~",
    "네, 감사합니다!",
    "네 👍",
    "감사합니다!!",
    "감사합니다.",
    "네~",
]


@pytest.mark.parametrize("text", ACK_ONLY_MESSAGES)
def test_ack_only_message_returns_true_for_pure_ack_and_thanks(text):
    assert ai_chat.is_ack_only_message(text) is True


# 실질 내용(질문·요청·약 이름·증상·숫자·주소)이 함께 있는 문장은 절대 True 가 되면 안 된다.
COMPOUND_MESSAGES = [
    "네 그런데 타이레놀 있나요?",
    "네 그런데 감기약 있나요?",
    "감사합니다 배송 언제 와요?",
    "감사합니다 언제 와요?",
    "알겠습니다 취소해 주세요",
    "알겠습니다 취소할게요",
    "네 2개 주세요",
    "네네 주소 바꿀게요",
    "네 감기약 주세요",
    "네 배송 좀 빨리 해주세요",
    "ok 타이레놀 주세요",
    "네 두통약 추천해 주세요",
    "감사합니다! 그런데 주소를 바꿀게요",
    "확인했습니다 취소해 주세요",
    "네 2",
    "2",
    "네? 아 진짜요?",
    "응 아니야",
    "ㅇㅋ 주문할게요",
    "네 감사합니다. 그런데 배달비 얼마예요?",
    "안녕하세요",
    "",
    "   ",
    "~~~",
    "👍",
]


@pytest.mark.parametrize("text", COMPOUND_MESSAGES)
def test_ack_only_message_returns_false_when_real_content_is_mixed(text):
    assert ai_chat.is_ack_only_message(text) is False


def test_ack_only_helper_handles_non_string_input():
    assert ai_chat.is_ack_only_message(None) is False
    assert ai_chat.is_ack_only_message(123) is False


# ---------------------------------------------------------------------------
# ② AI 자동 답변 OFF(기본값) — 순수 확인·감사 메시지 무응답
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["네", "네네", "감사합니다", "알겠습니다", "넵", "OK!", "네 감사합니다~", "확인했습니다"])
def test_ack_only_message_in_ai_off_default_is_saved_silently_without_staff_alarm(
    client, ai_off_default, install_fake, stub_dk, admin_pushes, text
):
    fake = install_fake([])
    sid = "ack-off-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "ack_only"
    assert data["reply"] == ""
    assert data["skip_ai_reply"] is True
    assert data["no_reply"] is True
    assert data["silent"] is True
    assert data["needs_staff"] is False
    assert data["assistant_message_id"] is None
    assert data["products"] == []
    assert isinstance(data["user_message_id"], int)

    # AI 0회 · 배달K 0회 · 사장님 푸시 0회
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    assert admin_pushes == []

    # 손님 메시지는 세션 기록에 정상 저장되고, 자동 답변(assistant) 말풍선은 저장되지 않는다
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [("user", text)]
    assert all("잠시만 기다려주세요" not in m["text"] for m in msgs)

    # needs_staff · unread_by_staff 모두 올라가지 않는다 (🔔 종 알람 재료 없음)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == 0

    login(client)
    chats = client.get("/api/admin/chats").json()
    row = {s["session_id"]: s for s in chats["sessions"]}[sid]
    assert row["needs_staff"] is False
    assert int(row["unread_by_staff"] or 0) == 0


def test_ack_only_message_with_ai_auto_reply_on_does_not_call_ai(client, install_fake, stub_dk, admin_pushes):
    """전역 AI 자동 답변 ON 이어도 순수 확인·감사 메시지는 AI 를 부르지 않는다."""
    fake = install_fake([])
    sid = "ack-ai-on-0001"
    data = _post(client, "네 감사합니다", sid)

    assert data["code"] == "ack_only"
    assert data["reply"] == ""
    assert data["no_reply"] is True and data["silent"] is True
    assert data["ai_auto_reply_enabled"] is True
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert admin_pushes == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "네 감사합니다")]
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False and int(session["unread_by_staff"] or 0) == 0


def test_ack_only_message_without_session_returns_silent_response(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("감사합니다")).json()
    assert data["ok"] is True
    assert data["code"] == "ack_only"
    assert data["reply"] == ""
    assert data["skip_ai_reply"] is True
    assert data["no_reply"] is True and data["silent"] is True
    assert data["needs_staff"] is False
    assert data["session_id"] is None
    assert fake.messages.calls == []
    assert stub_dk.calls == []


# ---------------------------------------------------------------------------
# ③ 복합 문장은 기존처럼 정상 처리 (직원 대기 / AI 답변)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "네 그런데 감기약 있나요?",
        "감사합니다 언제 와요?",
        "알겠습니다 취소할게요",
        "네 2개 주세요",
        "네네 주소 바꿀게요",
    ],
)
def test_compound_message_still_gets_normal_staff_handoff_when_ai_is_off(
    client, ai_off_default, install_fake, stub_dk, admin_pushes, text
):
    fake = install_fake([])
    sid = "ack-compound-off-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] in ("staff_reply_off", "staff_waiting", "medicine_lookup_found")
    assert data["code"] != "ack_only"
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


def test_compound_message_still_calls_ai_when_ai_auto_reply_on(client, install_fake, stub_dk):
    fake = install_fake([_FakeResponse([_TextBlock("네, 타이레놀 500mg 있습니다.")])])
    sid = "ack-compound-on-0001"
    data = _post(client, "네 그런데 타이레놀 있나요?", sid)

    assert data["code"] == "ok"
    assert data["reply"] == "네, 타이레놀 500mg 있습니다."
    assert data["needs_staff"] is False
    assert len(fake.messages.calls) == 1


# ---------------------------------------------------------------------------
# ④ 직원 답장(staff_takeover) 이후 — '네·감사합니다' 로 종 알람이 다시 울리지 않는다
# ---------------------------------------------------------------------------

def test_ack_only_after_staff_reply_stays_silent_and_does_not_ring_bell(
    client, tmp_store, stub_dk, ai_off_default, install_fake, admin_pushes
):
    fake = install_fake([])
    sid = "ack-takeover-0001"
    created = _create_order(client, session_id=sid)
    oid = created["order_id"]

    # 손님 첫 문의 → 직원 대기 안내 + needs_staff
    first = _post(client, "빨리배송해 주세요", sid)
    assert first["code"] == "staff_reply_off" and first["reply"] == EXACT_GENERAL_MESSAGE
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True
    pushes_after_inquiry = len(admin_pushes)
    assert any(args and args[0] == "💬 새 손님 문의" for args, _ in admin_pushes)

    login(client)
    replied = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "출발했습니다."})
    assert replied.status_code == 200 and replied.json()["staff_takeover"] is True
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True
    assert session["needs_staff"] is False and int(session["unread_by_staff"] or 0) == 0
    pushes_before = len(admin_pushes)

    # 손님 '네 감사합니다' → 저장만, AI·자동 안내·종 알람·관리자 푸시 없음
    ack = _post(client, "네 감사합니다", sid)
    assert ack["ok"] is True
    assert ack["code"] == "ack_only"
    assert ack["reply"] == ""
    assert ack["skip_ai_reply"] is True and ack["no_reply"] is True and ack["silent"] is True
    assert ack["staff_takeover"] is True  # AI 일시정지 상태 유지
    assert ack["needs_staff"] is False
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before  # 새 푸시 없음

    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == 0

    # 대화 기록에는 손님 메시지가 그대로 남는다 (사장님이 미러 화면에서 읽을 수 있다)
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs[-4:]] == [
        ("user", "빨리배송해 주세요"),
        ("assistant", EXACT_GENERAL_MESSAGE),
        ("staff", "출발했습니다."),
        ("user", "네 감사합니다"),
    ]
    mirror = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert mirror["messages"][-1]["role"] == "user"
    assert mirror["messages"][-1]["text"] == "네 감사합니다"

    # 🔔 종 알람 재료 — 읽지 않은 수·직원 연결 요청 모두 0 이라 울리지 않는다
    card = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}[oid]
    assert int(card.get("chat_unread_count") or 0) == 0
    assert not card.get("chat_needs_staff")

    # 이어서 실질 문의를 보내면 기존처럼 직원 대기로 다시 올라간다
    real = _post(client, "언제 도착해요?", sid)
    assert real["code"] == "staff_takeover"
    assert real["needs_staff"] is True
    assert len(admin_pushes) == pushes_after_inquiry + 1


def test_ack_only_while_already_waiting_keeps_existing_state_and_adds_no_reply(
    client, ai_off_default, install_fake, stub_dk, admin_pushes
):
    fake = install_fake([])
    sid = "ack-waiting-0001"
    first = _post(client, "배송 확인 부탁해요", sid)
    assert first["needs_staff"] is True
    pushes_before = len(admin_pushes)

    ack = _post(client, "네", sid)
    assert ack["code"] == "ack_only"
    assert ack["reply"] == ""
    assert ack["needs_staff"] is True  # 이미 대기 중이던 상태는 그대로 (새로 올리지도, 끄지도 않는다)
    assert ack["assistant_message_id"] is None
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs][-1] == ("user", "네")
    # '네' 때문에 새 assistant 말풍선이 추가되지 않았다 (첫 문의 때의 안내 1개만 있다)
    assistants = [m for m in msgs if m["role"] == "assistant"]
    assert [m["text"] for m in assistants] == [EXACT_GENERAL_MESSAGE]


# ---------------------------------------------------------------------------
# ⑤ /chat 화면 — 빈 말풍선 없음 · 무응답 조용히 넘어감 · JS 파싱
# ---------------------------------------------------------------------------

def test_chat_html_skips_silent_and_empty_reply_without_bubble(client):
    html = client.get("/chat").text
    # no_reply / silent 응답은 말풍선 없이 조용히 넘어간다
    assert "if (data.no_reply || data.silent)" in html
    assert "// 🤫 무응답 처리(순수 확인·감사 메시지 등)" in html
    # reply 가 빈 문자열이면 오류 문구·빈 말풍선 없이 넘어간다
    assert 'const reply = String(data.reply || "").trim();' in html
    assert "if (!reply && !(Array.isArray(data.products) && data.products.length)) {" in html
    # addMessage 자체도 빈 assistant/staff 말풍선을 그리지 않는다
    add = html[html.index("function addMessage(role, text, products"):html.index("function buildProductCard(p)")]
    assert "// 🤫 빈 답변(무응답) — '약' 아바타만 있는 빈 말풍선을 그리지 않는다." in add
    assert "return null;" in add


def test_chat_html_inline_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
