# -*- coding: utf-8 -*-
"""/chat 손님 세션 · /admin [💬 손님 실시간 채팅] · AI 일시정지(직접 답변) 모드 · 어린이 조제약 나이 입력 플래그."""

from __future__ import annotations

import pytest

import ai_chat
import chat_sessions
import server
from test_chat_api import FakeResponse, TextBlock, install_fake  # noqa: F401


class _FixedDateTime:
    """now_vn(now) 에 넘길 고정 시각 헬퍼."""

    def __init__(self, hour: int, minute: int = 0, second: int = 0):
        from datetime import datetime, timedelta, timezone

        self._dt = datetime(2026, 12, 21, hour, minute, second, tzinfo=timezone(timedelta(hours=7)))

    def at(self, second: int):
        return self._dt.replace(second=second)


def _sid(n: int = 1) -> str:
    return f"test-session-{n:04d}"


def login(client, password: str = "woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


def _user_msg(text: str = "안녕하세요", session_id: str | None = None) -> dict:
    payload: dict = {"messages": [{"role": "user", "content": text}]}
    if session_id is not None:
        payload["session_id"] = session_id
    return payload


# ---------------------------------------------------------------------------
# ChatSessionStore 단위
# ---------------------------------------------------------------------------

def test_chat_session_store_saves_messages_and_tracks_flags(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "sessions.db"))
    sid = _sid(1)
    store.ensure_session(sid)

    m1 = store.append_message(sid, "user", "타이레놀 있나요?")
    assert m1["role"] == "user" and m1["session_id"] == sid
    assert m1["staff_takeover"] is False and m1["needs_staff"] is False
    session = store.get_session(sid)
    assert session["unread_by_staff"] == 1
    assert session["last_message"] == "타이레놀 있나요?"
    assert session["last_message_role"] == "user"
    assert session["staff_takeover"] is False and session["needs_staff"] is False

    m2 = store.append_message(sid, "assistant", "네, 타이레놀 500mg 재고 있어요.")
    session = store.get_session(sid)
    assert session["unread_by_staff"] == 1  # AI 답변은 직원이 안 읽은 수에 더하지 않는다
    assert session["last_message_role"] == "assistant"
    assert [m["id"] for m in store.messages(sid, after_id=m1["id"])] == [m2["id"]]
    assert [m["text"] for m in store.messages(sid, after_id=0)] == [
        "타이레놀 있나요?",
        "네, 타이레놀 500mg 재고 있어요.",
    ]
    store.close()


# ---------------------------------------------------------------------------
# append_message 3초 이내 동일 메시지 중복 저장 방지 (모바일 더블탭)
# ---------------------------------------------------------------------------

def test_append_message_dedups_same_message_within_3_seconds(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "sessions.db"))
    sid = _sid(31)
    base = _FixedDateTime(10)

    first = store.append_message(sid, "user", "타이레놀 있나요?", now=base.at(0))
    dup = store.append_message(sid, "user", "타이레놀 있나요?", now=base.at(2))  # 2초 뒤 동일 메시지
    assert dup["id"] == first["id"]
    msgs = store.messages(sid)
    assert len(msgs) == 1
    session = store.get_session(sid)
    assert session["unread_by_staff"] == 1  # 두 번 세지 않는다

    # 다른 내용·다른 역할은 3초 이내라도 따로 저장한다
    other_role = store.append_message(sid, "assistant", "타이레놀 있나요?", now=base.at(2))
    assert other_role["id"] != first["id"]
    other_text = store.append_message(sid, "user", "다른 질문이에요", now=base.at(2))
    assert other_text["id"] not in (first["id"], other_role["id"])

    # 3초를 넘긴 같은 메시지는 새 메시지로 저장한다
    later = store.append_message(sid, "user", "타이레놀 있나요?", now=base.at(4))
    assert later["id"] != first["id"]
    user_texts = [m["text"] for m in store.messages(sid) if m["role"] == "user"]
    assert user_texts.count("타이레놀 있나요?") == 2
    store.close()


def test_chat_session_store_needs_staff_first_takeover_and_read(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "sessions.db"))
    s1, s2, s3 = _sid(1), _sid(2), _sid(3)
    store.append_message(s1, "user", "일반 문의")
    store.append_message(s2, "user", "찾으시는 약이 없는 경우", mark_needs_staff=True)
    m3 = store.append_message(s3, "user", "직원 연결해 주세요")

    sessions = store.list_sessions()
    assert sessions[0]["session_id"] == s2
    assert sessions[0]["needs_staff"] is True
    assert store.counts()["needs_staff"] == 1
    assert store.counts()["unread"] == 3
    assert store.counts()["attention"] == 3

    # 직원이 직접 답변 모드로 전환하면 needs_staff 해제
    took = store.set_staff_takeover(s3, True)
    assert took["staff_takeover"] is True and took["needs_staff"] is False

    # 직원 답장 → staff 메시지 저장 · staff_takeover 유지 · 읽음 처리
    out = store.staff_reply(s2, "안녕하세요, 약사입니다.")
    assert out["message"]["role"] == "staff"
    assert out["message"]["staff_takeover"] is True
    assert out["session"]["staff_takeover"] is True
    assert out["session"]["needs_staff"] is False
    assert out["session"]["unread_by_staff"] == 0

    # AI 복귀
    resumed = store.set_staff_takeover(s3, False)
    assert resumed["staff_takeover"] is False

    # 읽음 처리
    store.mark_read(s3)
    assert store.get_session(s3)["unread_by_staff"] == 0
    assert store.messages(s3, after_id=m3["id"]) == []
    store.close()


# ---------------------------------------------------------------------------
# /api/chat — session_id 저장 · staff_takeover 시 AI 호출 차단
# ---------------------------------------------------------------------------

def test_api_chat_saves_session_messages_and_admin_lists_them(client, install_fake, stub_dk):
    install_fake([FakeResponse([TextBlock("타이레놀 500mg은 15,000동이고 재고가 있어요.")])])
    sid = _sid(11)
    resp = client.post("/api/chat", json=_user_msg("타이레놀 얼마예요?", session_id=sid))
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["session_id"] == sid
    assert data["staff_takeover"] is False
    assert data["skip_ai_reply"] is False
    assert isinstance(data["user_message_id"], int)
    assert isinstance(data["assistant_message_id"], int)
    assert data["needs_staff"] is False

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["ok"] is True
    assert polled["staff_takeover"] is False
    assert [(m["role"], m["text"]) for m in polled["messages"]] == [
        ("user", "타이레놀 얼마예요?"),
        ("assistant", "타이레놀 500mg은 15,000동이고 재고가 있어요."),
    ]
    after = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": data["user_message_id"]}).json()
    assert [m["role"] for m in after["messages"]] == ["assistant"]

    assert client.get("/api/admin/chats").status_code == 401
    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["ok"] is True
    assert chats["sessions"][0]["session_id"] == sid
    assert chats["sessions"][0]["unread_by_staff"] == 1
    assert "타이레놀" in chats["sessions"][0]["last_message"]
    assert chats["counts"]["total"] == 1


def test_api_chat_staff_takeover_blocks_ai_call_and_saves_guest_message(client, install_fake, stub_dk):
    sid = _sid(12)
    server.chat_session_store.ensure_session(sid)
    server.chat_session_store.set_staff_takeover(sid, True)

    fake = install_fake([])  # AI 호출이 일어나면 AssertionError
    resp = client.post("/api/chat", json=_user_msg("주문 문의드려요", session_id=sid))
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["staff_takeover"] is True
    assert data["skip_ai_reply"] is True
    assert data["reply"] == ""
    assert data["products"] == []
    assert isinstance(data["user_message_id"], int)
    assert fake.messages.calls == []
    assert stub_dk.calls == []

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["staff_takeover"] is True
    assert [(m["role"], m["text"]) for m in polled["messages"]] == [("user", "주문 문의드려요")]
    session = server.chat_session_store.get_session(sid)
    assert session["unread_by_staff"] == 1
    assert session["staff_takeover"] is True


def test_admin_reply_sets_takeover_and_guest_poll_receives_staff_message(client, install_fake, stub_dk):
    install_fake([FakeResponse([TextBlock("안녕하세요! 무엇을 도와드릴까요?")])])
    sid = _sid(13)
    first = client.post("/api/chat", json=_user_msg("뭐가 있나요?", session_id=sid)).json()
    assert first["ok"] is True

    login(client)
    reply = client.post(
        f"/api/admin/chats/{sid}/reply",
        json={"text": "안녕하세요, 약국 직원입니다. 찾으시는 약 이름을 알려주세요."},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["ok"] is True
    assert body["staff_takeover"] is True
    assert body["message"]["role"] == "staff"
    assert body["message"]["text"] == "안녕하세요, 약국 직원입니다. 찾으시는 약 이름을 알려주세요."
    assert body["session"]["staff_takeover"] is True

    polled = client.get(
        f"/api/chat/session/{sid}/messages", params={"after_id": first["assistant_message_id"]}
    ).json()
    assert polled["staff_takeover"] is True
    assert [(m["role"], m["text"]) for m in polled["messages"]] == [
        ("staff", "안녕하세요, 약국 직원입니다. 찾으시는 약 이름을 알려주세요.")
    ]

    # 답장 이후 손님 메시지에는 AI가 끼어들지 않는다
    no_ai = install_fake([])
    after = client.post("/api/chat", json=_user_msg("타이레놀 있어요?", session_id=sid)).json()
    assert after["skip_ai_reply"] is True and after["staff_takeover"] is True
    assert no_ai.messages.calls == []
    assert server.chat_session_store.get_session(sid)["unread_by_staff"] == 1


def test_staff_takeover_multiple_guest_messages_save_each_message_once(client, install_fake, stub_dk):
    sid = _sid(21)
    server.chat_session_store.ensure_session(sid)
    server.chat_session_store.set_staff_takeover(sid, True)
    install_fake([])
    first = client.post(
        "/api/chat", json={"session_id": sid, "messages": [{"role": "user", "content": "첫 메시지"}]}
    ).json()
    assert first["skip_ai_reply"] is True
    second = client.post(
        "/api/chat",
        json={
            "session_id": sid,
            "messages": [{"role": "user", "content": "첫 메시지"}, {"role": "user", "content": "두 번째 메시지"}],
        },
    ).json()
    assert second["skip_ai_reply"] is True
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [m["text"] for m in msgs] == ["첫 메시지", "두 번째 메시지"]


def test_admin_resume_ai_takeover_false_calls_ai_again(client, install_fake, stub_dk):
    sid = _sid(14)
    server.chat_session_store.ensure_session(sid)
    server.chat_session_store.set_staff_takeover(sid, True)
    install_fake([])
    blocked = client.post("/api/chat", json=_user_msg("상담할게요", session_id=sid)).json()
    assert blocked["skip_ai_reply"] is True

    login(client)
    resumed = client.post(f"/api/admin/chats/{sid}/takeover", json={"staff_takeover": False})
    assert resumed.status_code == 200
    assert resumed.json()["ok"] is True
    assert resumed.json()["staff_takeover"] is False
    assert resumed.json()["session"]["staff_takeover"] is False

    fake = install_fake([FakeResponse([TextBlock("AI 상담으로 다시 안내드릴게요. 타이레놀 500mg이 있어요.")])])
    again = client.post("/api/chat", json=_user_msg("타이레놀 있나요?", session_id=sid)).json()
    assert again["ok"] is True
    assert again["staff_takeover"] is False
    assert again["skip_ai_reply"] is False
    assert "타이레놀 500mg" in again["reply"]
    assert len(fake.messages.calls) == 1


def test_admin_takeover_true_pauses_ai(client, install_fake, stub_dk):
    install_fake([FakeResponse([TextBlock("네, 안내드릴게요.")])])
    sid = _sid(15)
    client.post("/api/chat", json=_user_msg("안녕하세요", session_id=sid))
    login(client)
    resp = client.post(f"/api/admin/chats/{sid}/takeover", json={"staff_takeover": True})
    assert resp.status_code == 200 and resp.json()["staff_takeover"] is True
    assert resp.json()["session"]["staff_takeover"] is True
    bad = client.post(f"/api/admin/chats/{sid}/takeover", json={"staff_takeover": "yes"})
    assert bad.status_code == 400
    no_body = client.post(f"/api/admin/chats/{sid}/takeover", json={})
    assert no_body.status_code == 400


def test_staff_request_endpoint_marks_needs_staff_and_admin_reply_clears_it(client, stub_dk):
    sid = _sid(16)
    resp = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "찾으시는 약이 없는 경우"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["needs_staff"] is True
    assert [(m["role"], m["text"]) for m in data["messages"]] == [
        ("user", "찾으시는 약이 없는 경우"),
        ("assistant", ai_chat.PHARMACIST_CONNECT_MESSAGE),
    ]
    assert data["messages"][0]["needs_staff"] is True

    # 다른 일반 세션보다 needs_staff 세션이 목록 최상단
    other = _sid(17)
    client.post(f"/api/chat/session/{other}/messages", json={"messages": [{"role": "user", "text": "안녕하세요"}]})

    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["sessions"][0]["session_id"] == sid
    assert chats["sessions"][0]["needs_staff"] is True
    assert chats["counts"]["needs_staff"] == 1
    assert chats["counts"]["unread"] == 2

    # 상세 조회 (mark_read=1) → 안 읽은 수만 0, needs_staff 유지
    detail = client.get(f"/api/admin/chats/{sid}", params={"mark_read": 1}).json()
    assert detail["ok"] is True
    assert detail["session"]["unread_by_staff"] == 0
    assert detail["session"]["needs_staff"] is True
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]

    # 답장하면 needs_staff 알림 읽음(해제)
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "어떤 약을 찾으세요?"}).json()
    assert reply["ok"] is True
    assert reply["session"]["needs_staff"] is False
    assert reply["session"]["staff_takeover"] is True
    assert reply["session"]["unread_by_staff"] == 0


def test_staff_request_endpoint_accepts_staff_consult_label(client, stub_dk):
    """'약국 직원상담' 빠른 질문 → /admin 손님 실시간 채팅에 needs_staff 로 바로 뜨고 안내 멘트가 저장된다."""
    sid = _sid(24)
    resp = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "약국 직원상담"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["needs_staff"] is True
    assert [(m["role"], m["text"]) for m in data["messages"]] == [
        ("user", "약국 직원상담"),
        ("assistant", ai_chat.PHARMACIST_CONNECT_MESSAGE),
    ]
    assert data["messages"][0]["needs_staff"] is True

    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["sessions"][0]["session_id"] == sid
    assert chats["sessions"][0]["needs_staff"] is True
    assert chats["counts"]["needs_staff"] >= 1


def test_chat_ai_reply_with_staff_guidance_marks_needs_staff(client, install_fake, stub_dk):
    install_fake([FakeResponse([TextBlock(ai_chat.PHARMACIST_CONNECT_MESSAGE)])])
    sid = _sid(18)
    data = client.post("/api/chat", json=_user_msg("찾으시는 약이 없는 경우", session_id=sid)).json()
    assert data["ok"] is True
    assert data["needs_staff"] is True
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True
    msgs = server.chat_session_store.messages(sid)
    assert msgs[0]["needs_staff"] is True
    assert msgs[1]["role"] == "assistant" and msgs[1]["needs_staff"] is True


def test_guest_local_messages_endpoint_records_under3_notice_without_ai(client, stub_dk):
    sid = _sid(19)
    payload = {
        "messages": [
            {"role": "user", "text": "만 2세 (24개월) · 12kg 어린이 조제약 문의"},
            {"role": "assistant", "text": ai_chat.CHILD_UNDER3_MESSAGE},
        ]
    }
    resp = client.post(f"/api/chat/session/{sid}/messages", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert [m["role"] for m in data["messages"]] == ["user", "assistant"]
    assert stub_dk.calls == []

    # 손님 API 로는 staff 메시지를 저장할 수 없다
    bad = client.post(f"/api/chat/session/{sid}/messages", json={"messages": [{"role": "staff", "text": "x"}]})
    assert bad.status_code == 400
    bad_sid = client.get("/api/chat/session/bad id!/messages")
    assert bad_sid.status_code == 400
    bad_after = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": "abc"})
    assert bad_after.status_code == 400


def test_admin_chat_endpoints_require_login_and_validate(client, stub_dk):
    sid = _sid(20)
    assert client.get("/api/admin/chats").status_code == 401
    assert client.get(f"/api/admin/chats/{sid}").status_code == 401
    assert client.post(f"/api/admin/chats/{sid}/read", json={}).status_code == 401
    assert client.post(f"/api/admin/chats/{sid}/reply", json={"text": "hi"}).status_code == 401
    assert client.post(f"/api/admin/chats/{sid}/takeover", json={"staff_takeover": True}).status_code == 401

    login(client)
    assert client.get("/api/admin/chats/bad id!").status_code == 400
    assert client.get(f"/api/admin/chats/{sid}").status_code == 404
    assert client.post(f"/api/admin/chats/{sid}/reply", json={"text": "hi"}).status_code == 404
    assert client.post(f"/api/admin/chats/{sid}/takeover", json={"staff_takeover": True}).status_code == 404
    assert client.post(f"/api/admin/chats/{sid}/read", json={}).status_code == 404

    # 세션을 만든 뒤 잘못된 입력
    server.chat_session_store.ensure_session(sid)
    assert client.post(f"/api/admin/chats/{sid}/reply", json={"text": "   "}).status_code == 400
    assert client.post(f"/api/admin/chats/{sid}/reply", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post(f"/api/admin/chats/{sid}/reply", json={"text": "가" * 2001}).status_code == 400


def test_chat_invalid_session_id_rejected(client, stub_dk):
    resp = client.post("/api/chat", json=_user_msg("안녕", session_id="bad id!"))
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_session_id"


# ---------------------------------------------------------------------------
# 👶 어린이 조제약 나이·몸무게 입력 플래그
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("아기 약 조제 가능한가요?", True),
        ("어린이 조제약 되나요?", True),
        ("아이 조제약 돼요?", True),
        ("어린이 약도 조제해주나요?", True),
        ("애기 조제약 가능해요?", True),
        ("만 5세 어린이 조제약 가능할까요? 증상도 같이 말씀드릴게요.", False),
        ("24개월 아이 조제약 가능해요?", False),
        ("어린이 열이 나요", False),
        ("타이레놀 있나요?", False),
        ("찾으시는 약이 없는 경우", False),
        ("", False),
    ],
)
def test_is_child_compounding_question(text, expected):
    assert ai_chat.is_child_compounding_question(text) is expected


def test_child_age_notice_and_under3_message_text():
    assert ai_chat.CHILD_AGE_NOTICE == "※ 만 3세(36개월) 이상부터 어린이 조제약 조제가 가능합니다."
    assert ai_chat.CHILD_UNDER3_MESSAGE == (
        "저희 약국은 만 3세 이상부터 조제약이 가능하여, 만 3세 미만 아이는 약국에서 조제약이 불가능합니다. "
        "병원에서 의사 진료를 받아보시길 바랍니다."
    )
    assert ai_chat.CHILD_UNDER3_MESSAGE == ai_chat.UNDER3_COMPOUNDED_MESSAGE


def test_should_show_child_info_button_skips_when_age_already_given():
    assert ai_chat.should_show_child_info_button("어린이 조제약 되나요?") is True
    # 앞선 대화(모달 전송 "만 5세 · 18kg ...")에서 이미 나이를 밝혔으면 다시 띄우지 않는다
    history = [
        {"role": "user", "content": "만 5세 · 18kg 어린이 조제약 가능할까요? 증상도 같이 말씀드릴게요."},
        {"role": "assistant", "content": "감기약 1일 2회 아침/저녁 3일분 (L25) 조제약을 추천해요."},
        {"role": "user", "content": "어린이 조제약 되나요?"},
    ]
    assert ai_chat.should_show_child_info_button("어린이 조제약 되나요?", history) is False
    assert ai_chat.should_show_child_info_button("24개월 아이 조제약 가능해요?") is False


def test_chat_api_returns_show_child_info_button_flag(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([TextBlock("어린이 조제약은 만 3세 이상부터 조제가 가능해요. 아이 나이와 몸무게를 알려주세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("어린이 조제약 되나요?")).json()
    assert data["ok"] is True
    assert data["show_child_info_button"] is True

    install_fake([FakeResponse([TextBlock("만 5세 어린이 감기 조제약을 확인해 드릴게요.")])])
    with_age = client.post(
        "/api/chat", json=_user_msg("만 5세 · 18kg 어린이 조제약 가능할까요? 증상도 같이 말씀드릴게요.")
    ).json()
    assert with_age["ok"] is True
    assert with_age["show_child_info_button"] is False

    install_fake([FakeResponse([TextBlock("타이레놀 500mg은 15,000동이에요.")])])
    normal = client.post("/api/chat", json=_user_msg("타이레놀 얼마예요?")).json()
    assert normal["show_child_info_button"] is False


def test_chat_api_under3_message_does_not_show_child_modal(client, install_fake, stub_dk):
    install_fake([])
    data = client.post("/api/chat", json=_user_msg("24개월 아이 조제약 가능해요?")).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.CHILD_UNDER3_MESSAGE
    assert data["show_child_info_button"] is False


# ---------------------------------------------------------------------------
# HTML — /chat 세션 폴링 · 직원 답장 · 나이·몸무게 모달 / /admin 채팅 탭
# ---------------------------------------------------------------------------

def test_chat_page_has_session_polling_staff_banner_and_child_modal(client):
    html = client.get("/chat").text
    assert "woori_chat_session_v1" in html and "getOrCreateSessionId" in html
    assert "/api/chat/session/" in html and "pollSessionMessages" in html
    assert "setInterval(pollSessionMessages, 3000)" in html
    assert 'id="staffBanner"' in html
    assert "👨‍⚕️ 현재 약국 직원과 직접 상담 중입니다" in html
    assert "session_id: sessionId" in html
    assert "data.skip_ai_reply" in html
    assert "staff-label" in html and "STAFF_MESSAGE_LABEL" in html
    assert "notifyStaffRequest" in html and "/staff-request" in html
    assert "recordLocalSessionMessages" in html
    assert "restoreChatSession" in html
    # 👶 어린이 조제약 나이·몸무게 입력 모달
    assert 'id="childModal"' in html
    assert 'id="childAgeValue"' in html and 'id="childAgeUnit"' in html and 'id="childWeight"' in html
    assert '<option value="years">세</option>' in html and '<option value="months">개월</option>' in html
    assert "※ 만 3세(36개월) 이상부터 어린이 조제약 조제가 가능합니다." in html
    assert "CHILD_AGE_NOTICE" in html and "CHILD_UNDER3_MESSAGE" in html
    assert "저희 약국은 만 3세 이상부터 조제약이 가능하여, 만 3세 미만 아이는 약국에서 조제약이 불가능합니다. 병원에서 의사 진료를 받아보시길 바랍니다." in html
    assert "show_child_info_button" in html and "showChildInfoPrompt" in html
    assert "👶 아이 나이·몸무게 입력" in html
    assert "function confirmChildInfo()" in html and "function childAgeSentence(unit, value, weight)" in html
    assert "만 \" + years + \"세 (\" + months + \"개월) · \" + weight + \"kg 어린이 조제약 문의" in html
    assert 'const ageText = unit === "months" ? "만 " + years + "세 (" + months + "개월)" : "만 " + value + "세";' in html
    assert 'text: ageText + " · " + weight + "kg 어린이 조제약 가능할까요? 증상도 같이 말씀드릴게요."' in html
    assert "if (age.under3)" in html
    # 기존 AI 호출 버튼 플래그 라인은 그대로 유지된다 (+ 2026-12-25 인사 안내 [약국직원연결] 인라인 버튼 action_buttons 추가)
    assert 'addMessage("assistant", reply, data.products || [], null, !!data.show_delivery_fee_button, !!data.show_severe_symptom_button, data.action_buttons || []);' in html


def test_chat_page_order_payload_sends_session_id(client):
    html = client.get("/chat").text
    submit_start = html.index("async function submitOrder()")
    submit_end = html.index("// ---- order tracker ----", submit_start)
    submit = html[submit_start:submit_end]
    assert "session_id: sessionId," in submit
    assert submit.index("session_id: sessionId,") < submit.index('fetch("/api/orders"')


def test_admin_order_card_removes_chat_button_and_mirror_has_bell_alarm(client):
    html = client.get("/admin").text
    # 주문 카드의 별도 [💬 손님 채팅] 버튼·모달은 제거 — 손님 화면 보기(/chat 미러)에서 바로 채팅한다
    assert "act chat-act" not in html
    assert "orderChatModal" not in html
    assert "openOrderChat" not in html
    assert "💬 손님 채팅" not in html
    card = html[html.index("function buildOrderCard(order)"):html.index("function buildOrderSteps(order)")]
    assert "💬 손님 채팅" not in card
    assert "chat-act" not in card and "chatBtn" not in card
    # 👁 손님 화면 보기 버튼에 🔔 종 알람 배지 — 직원 연결 요청(needs_staff)·읽지 않은 손님 메시지(unread)가 있을 때만
    assert "const chatUnread = Number(order.chat_unread_count || 0);" in card
    assert "const chatNeedsStaff = !!order.chat_needs_staff;" in card
    assert "if (chatUnread > 0 || chatNeedsStaff) {" in card
    assert 'mirrorLink.classList.add("chat-alarm");' in card
    assert 'const bell = el("span", "mirror-bell", "🔔" + (chatUnread > 0 ? " " + chatUnread : ""));' in card
    assert "mirrorLink.appendChild(bell);" in card
    # 배지 생성·부착은 알람 조건 블록 안에서만 일어난다 (둘 다 없으면 종 알람 없음)
    alarm_idx = card.index("if (chatUnread > 0 || chatNeedsStaff) {")
    bell_idx = card.index('el("span", "mirror-bell"')
    append_idx = card.index("mirrorLink.appendChild(bell);")
    title_idx = card.index("mirrorLink.title =", append_idx)
    assert alarm_idx < bell_idx < append_idx < title_idx
    assert card.count('el("span", "mirror-bell"') == 1
    assert card.count("mirrorLink.appendChild(bell);") == 1
    # 종 알람 스타일 + 움직임 최소화 설정 존중
    assert ".act.mirror-act.chat-alarm" in html and ".mirror-bell" in html
    assert "@keyframes mirror-bell-pulse" in html and "@keyframes mirror-bell-ring" in html
    assert "@media (prefers-reduced-motion: reduce) {" in html
    assert ".act.mirror-act.chat-alarm, .mirror-bell { animation: none; }" in html
    # 2026-12-24 — 손님과의 채팅은 [👁 손님 화면 보기] 미러(/chat?admin_order=)에서만 한다.
    # [💬 손님 실시간 채팅] 탭·패널은 완전히 제거됐다.
    assert "💬 손님 실시간 채팅" not in html
    assert "손님 실시간 채팅" not in html
    assert 'id="chatsView"' not in html and 'id="chatsTab"' not in html and 'id="chatsBtn"' not in html
    assert 'id="chatReplyForm"' not in html and 'id="chatReplySend"' not in html


def test_admin_page_chat_tab_removed_but_mirror_alarm_and_order_polling_kept(client):
    html = client.get("/admin").text
    # [💬 손님 실시간 채팅] 탭·패널·전용 JS 제거
    assert 'id="chatsTab"' not in html and 'id="chatsView"' not in html
    assert 'id="chatsBtn"' not in html and 'id="pendingChatsBanner"' not in html
    assert 'id="chatSessionList"' not in html and 'id="chatConvMessages"' not in html
    assert 'id="chatReplyForm"' not in html and 'id="chatReplyInput"' not in html and 'id="chatReplySend"' not in html
    assert 'id="chatTakeoverBtn"' not in html and 'id="chatCloseBtn"' not in html
    # 2026-12-25 — [💬 주문 전 문의] 탭이 추가돼 주문 전 문의 전용 호출(목록·상세·읽음·답장)이 생겼고,
    # [💬 손님 실시간 채팅] 탭은 여전히 없다. 주문 카드 종 알람 해제용 read 호출도 그대로 남는다.
    chat_api_lines = [ln.strip() for ln in html.splitlines() if "/api/admin/chats" in ln]
    assert any(
        ln.startswith('fetch("/api/admin/chats/"') and ln.endswith('"/read", {')
        for ln in chat_api_lines
    )
    for ln in chat_api_lines:
        assert (
            ln.startswith('fetch("/api/admin/chats/"')
            or 'api("/api/admin/chats?pre_order_only=1' in ln
            or 'api("/api/admin/chats/"' in ln
        ), ln
    assert "👨‍⚕️ 직접 답변하기 (AI 일시정지)" not in html
    assert "🤖 AI 상담 다시 켜기" not in html
    assert "selectChat" not in html and "loadChats" not in html and "chatTick" not in html
    assert "setInterval(() => chatTick(), 3000)" not in html
    assert "직접상담중" not in html and "AI응대중" not in html
    # 주문 알림음·5초 주문 폴링·주문 카드 종 알람 배지는 그대로
    assert "playChime" in html
    assert "state.timer = setInterval(() => loadOrders(false), 5000);" in html
    assert "const chatUnread = Number(order.chat_unread_count || 0);" in html
    assert 'mirrorLink.classList.add("chat-alarm");' in html
    assert 'el("span", "mirror-bell", "🔔"' in html
    assert "👁 손님 화면 보기" in html
