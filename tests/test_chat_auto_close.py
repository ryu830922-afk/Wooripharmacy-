# -*- coding: utf-8 -*-
"""⏱️ 미주문 채팅 30분 무응답 자동 종료 · 👋 [다음에 주문할게요] · 🛒 [지금 주문할게요]."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import chat_sessions
import orders as orders_mod
import server
from test_chat_api import FakeResponse, TextBlock, install_fake  # noqa: F401

VN_TZ = timezone(timedelta(hours=7))
BASE = datetime(2026, 12, 21, 12, 0, 0, tzinfo=VN_TZ)


def _sid(n: int) -> str:
    return f"auto-close-session-{n:04d}"


def _now_vn() -> datetime:
    return datetime.now(VN_TZ)


def _login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _validated_order(session_id: str) -> dict:
    return orders_mod.validate_order_payload({
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "session_id": session_id,
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    })


def _make_order(order_store, session_id: str, status: str, when: datetime) -> dict:
    order, _ = order_store.create_order(_validated_order(session_id), 0, now=when)
    order_id = order["order_id"]
    steps = {
        "pending": [],
        "preparing": ["preparing"],
        "delivering": ["preparing", "delivering"],
        "completed": ["preparing", "delivering", "completed"],
        "cancelled": ["cancelled"],
    }[status]
    for step in steps:
        order_store.update_status(order_id, step, now=when)
    return order_store.get_order(order_id)


# ---------------------------------------------------------------------------
# ⏱️ ChatSessionStore 단위 — 30분 무응답 자동 종료
# ---------------------------------------------------------------------------

def test_idle_29_minutes_stays_open_and_30_minutes_auto_closes(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "shared.db"))
    try:
        fresh = _sid(1)
        idle = _sid(2)
        store.append_message(fresh, "user", "29분 지난 문의", now=BASE - timedelta(minutes=29))
        store.append_message(idle, "user", "30분 지난 문의", mark_needs_staff=True, now=BASE - timedelta(minutes=30))

        closed_ids = store.auto_close_idle_sessions(now=BASE)
        assert closed_ids == [idle]

        assert store.get_session(fresh)["closed"] is False
        closed = store.get_session(idle)
        assert closed["closed"] is True
        assert closed["closed_at"] == orders_mod.now_vn(BASE)
        # 자동 종료 시 직원 연결 요청·안 읽은 수·직접 답변 상태도 정리된다
        assert closed["needs_staff"] is False
        assert closed["unread_by_staff"] == 0
        assert closed["staff_takeover"] is False

        # 활성 목록(종료된 문의 숨김)에서 빠지고, 종료된 문의 보기에는 나온다
        assert [s["session_id"] for s in store.list_sessions(now=BASE)] == [fresh]
        all_sessions = {s["session_id"]: s for s in store.list_sessions(include_closed=True, now=BASE)}
        assert set(all_sessions) == {fresh, idle}
        assert all_sessions[idle]["closed"] is True

        counts = store.counts(now=BASE)
        assert counts["closed"] == 1
        assert counts["needs_staff"] == 0
        assert counts["unread"] == 1  # fresh 세션의 손님 메시지 1개만 남는다
        assert counts["attention"] == 1
    finally:
        store.close()


def test_list_and_counts_trigger_auto_close_with_default_clock(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "shared.db"))
    try:
        idle = _sid(3)
        store.append_message(idle, "user", "질문만 하고 나갔어요", now=_now_vn() - timedelta(minutes=31))
        # list_sessions · counts(true) 어느 쪽을 먼저 불러도 자동 종료가 반영된다
        assert [s["session_id"] for s in store.list_sessions()] == []
        assert store.get_session(idle)["closed"] is True
        assert store.counts()["closed"] == 1

        recent = _sid(4)
        store.append_message(recent, "user", "방금 문의", now=_now_vn() - timedelta(minutes=5))
        assert [s["session_id"] for s in store.list_sessions()] == [recent]
        assert store.counts()["closed"] == 1
    finally:
        store.close()


def test_auto_close_keeps_sessions_with_active_order_and_closes_final_orders(tmp_path):
    db_path = str(tmp_path / "shared.db")
    store = chat_sessions.ChatSessionStore(db_path)
    order_store = orders_mod.OrderStore(db_path)
    try:
        statuses = {
            "pending": _sid(10),
            "preparing": _sid(11),
            "delivering": _sid(12),
            "completed": _sid(13),
            "cancelled": _sid(14),
        }
        no_order = _sid(15)
        old = BASE - timedelta(minutes=40)

        for status, sid in statuses.items():
            store.append_message(sid, "user", f"{status} 주문 문의", now=old)
            _make_order(order_store, sid, status, old)
        store.append_message(no_order, "user", "주문 없이 문의만", now=old)

        closed_ids = store.auto_close_idle_sessions(now=BASE)
        # 진행 중 주문(pending · preparing · delivering)이 연결된 세션은 자동 종료되지 않는다
        assert set(closed_ids) == {statuses["completed"], statuses["cancelled"], no_order}
        for status in ("pending", "preparing", "delivering"):
            sid = statuses[status]
            assert store.get_session(sid)["closed"] is False
            assert sid in [s["session_id"] for s in store.list_sessions(now=BASE)]
        for status in ("completed", "cancelled"):
            sid = statuses[status]
            assert store.get_session(sid)["closed"] is True
            assert sid not in [s["session_id"] for s in store.list_sessions(now=BASE)]
        assert store.get_session(no_order)["closed"] is True
    finally:
        store.close()
        order_store.close()


def test_auto_closed_session_reopens_when_guest_messages_again(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "shared.db"))
    try:
        sid = _sid(20)
        store.append_message(sid, "user", "질문만 하고 나갈게요", now=BASE - timedelta(minutes=40))
        assert store.auto_close_idle_sessions(now=BASE) == [sid]
        assert store.get_session(sid)["closed"] is True

        # AI 안내(assistant)만으로는 다시 열리지 않는다
        store.append_message(sid, "assistant", "추가 안내입니다", now=BASE)
        assert store.get_session(sid)["closed"] is True

        # 손님이 다시 메시지를 보내면 closed=0 · closed_at 초기화로 다시 활성
        store.append_message(sid, "user", "다시 문의드려요", now=BASE + timedelta(minutes=1))
        reopened = store.get_session(sid)
        assert reopened["closed"] is False
        assert reopened["closed_at"] == ""
        assert sid in [s["session_id"] for s in store.list_sessions(now=BASE + timedelta(minutes=1))]
        assert store.counts(now=BASE + timedelta(minutes=1))["closed"] == 0
    finally:
        store.close()


# ---------------------------------------------------------------------------
# /api/admin/chats · /api/chat API — 자동 종료 반영 · 다시 열림
# ---------------------------------------------------------------------------

def test_admin_chats_api_auto_closes_idle_and_excludes_from_active_and_badges(
    client, tmp_path, monkeypatch, stub_dk
):
    db_path = str(tmp_path / "shared.db")
    chat_store = chat_sessions.ChatSessionStore(db_path)
    order_store = orders_mod.OrderStore(db_path)
    monkeypatch.setattr(server, "chat_session_store", chat_store)
    monkeypatch.setattr(server, "order_store", order_store)
    try:
        old = _now_vn() - timedelta(minutes=31)
        idle = _sid(30)
        ordered = _sid(31)
        chat_store.append_message(idle, "user", "질문만 하고 나갈게요", mark_needs_staff=True, now=old)
        chat_store.append_message(ordered, "user", "주문할게요", now=old)
        _make_order(order_store, ordered, "pending", old)

        _login(client)
        chats = client.get("/api/admin/chats").json()
        assert chats["ok"] is True
        assert [s["session_id"] for s in chats["sessions"]] == [ordered]
        # 배지 카운트에서도 30분 지난 미주문 문의가 빠진다
        assert chats["counts"]["closed"] == 1
        assert chats["counts"]["needs_staff"] == 0
        assert chats["counts"]["unread"] == 1  # ordered 세션의 손님 메시지만
        assert chats["counts"]["attention"] == 1

        # [종료된 문의 보기]에는 자동 종료된 문의가 보인다
        with_closed = client.get("/api/admin/chats", params={"include_closed": 1}).json()
        by_id = {s["session_id"]: s for s in with_closed["sessions"]}
        assert set(by_id) == {idle, ordered}
        assert by_id[idle]["closed"] is True

        # 손님이 다시 메시지를 보내면(staff-request) 다시 활성 목록으로 돌아온다
        resp = client.post(f"/api/chat/session/{idle}/staff-request", json={"text": "약국 직원상담"})
        assert resp.status_code == 200 and resp.json()["ok"] is True
        relisted = client.get("/api/admin/chats").json()
        assert idle in [s["session_id"] for s in relisted["sessions"]]
        assert relisted["counts"]["closed"] == 0
    finally:
        chat_store.close()
        order_store.close()


def test_guest_chat_api_reopens_auto_closed_session(client, tmp_path, monkeypatch, install_fake, stub_dk):
    db_path = str(tmp_path / "shared.db")
    chat_store = chat_sessions.ChatSessionStore(db_path)
    monkeypatch.setattr(server, "chat_session_store", chat_store)
    try:
        sid = _sid(32)
        chat_store.append_message(sid, "user", "질문만 하고 나갔어요", now=_now_vn() - timedelta(minutes=45))
        _login(client)
        assert [s["session_id"] for s in client.get("/api/admin/chats").json()["sessions"]] == []
        assert chat_store.get_session(sid)["closed"] is True

        install_fake([FakeResponse([TextBlock("네, 타이레놀 500mg 재고 있어요.")])])
        data = client.post(
            "/api/chat", json={"session_id": sid, "messages": [{"role": "user", "content": "다시 문의해요"}]}
        ).json()
        assert data["ok"] is True and data["skip_ai_reply"] is False
        assert chat_store.get_session(sid)["closed"] is False
        assert sid in [s["session_id"] for s in client.get("/api/admin/chats").json()["sessions"]]
    finally:
        chat_store.close()


# ---------------------------------------------------------------------------
# 👋 [나가기] — POST /api/chat/session/{id}/leave
# ---------------------------------------------------------------------------

def test_leave_session_closes_and_records_order_ended_notice(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "shared.db"))
    try:
        sid = _sid(40)
        store.append_message(sid, "user", "물어만 볼게요", mark_needs_staff=True, now=BASE)
        out = store.leave_session(sid, now=BASE + timedelta(minutes=1))
        assert out["message"] == chat_sessions.LEAVE_MESSAGE
        assert "주문 종료" in out["message"]
        assert out["session"]["closed"] is True
        assert out["session"]["closed_at"] == orders_mod.now_vn(BASE + timedelta(minutes=1))
        assert out["session"]["needs_staff"] is False
        assert out["session"]["unread_by_staff"] == 0
        assert out["session"]["staff_takeover"] is False
        assert [m["role"] for m in out["messages"]] == ["assistant"]
        assert out["messages"][0]["text"] == chat_sessions.LEAVE_MESSAGE
        msgs = store.messages(sid)
        assert msgs[-1]["role"] == "assistant" and "주문 종료" in msgs[-1]["text"]

        now = BASE + timedelta(minutes=2)
        assert sid not in [s["session_id"] for s in store.list_sessions(now=now)]
        assert sid in [s["session_id"] for s in store.list_sessions(include_closed=True, now=now)]
        assert store.counts(now=now)["closed"] == 1

        # 나가기 후 손님이 다시 메시지를 보내면 다시 열린다
        store.append_message(sid, "user", "역시 하나 주문할게요", now=now)
        assert store.get_session(sid)["closed"] is False

        # 세션이 없으면(메시지 없이 나가기만) 새로 만들지 않고 안내만 돌려준다
        empty_out = store.leave_session(_sid(41), now=now)
        assert empty_out["session"] is None and empty_out["messages"] == []
        assert empty_out["message"] == chat_sessions.LEAVE_MESSAGE
        assert store.get_session(_sid(41)) is None
    finally:
        store.close()


def test_leave_endpoint_closes_session_and_returns_notice(client, stub_dk):
    sid = _sid(42)
    server.chat_session_store.append_message(sid, "user", "질문만 할게요", mark_needs_staff=True)

    assert client.post("/api/chat/session/bad id!/leave").status_code == 400
    assert client.post("/api/chat/session/bad id!/leave").json()["code"] == "invalid_session_id"

    resp = client.post(f"/api/chat/session/{sid}/leave", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["closed"] is True
    assert "주문 종료" in body["message"]
    assert body["message"] == chat_sessions.LEAVE_MESSAGE
    assert body["session"]["closed"] is True
    assert body["session"]["needs_staff"] is False
    assert [m["role"] for m in body["messages"]] == ["assistant"]
    assert "주문 종료" in body["messages"][0]["text"]
    assert body["last_message_id"] == body["messages"][0]["id"]

    # 본문이 비어 있어도 동작한다 (이미 종료된 세션이면 다시 안내만)
    again = client.post(f"/api/chat/session/{sid}/leave")
    assert again.status_code == 200 and again.json()["ok"] is True

    # 세션이 없어도 200 + 안내
    missing = client.post(f"/api/chat/session/{_sid(43)}/leave", json={})
    assert missing.status_code == 200
    assert missing.json()["ok"] is True and "주문 종료" in missing.json()["message"]

    # /admin 활성 목록에서 빠지고 [종료된 문의 보기]에는 보인다
    other = _sid(44)
    server.chat_session_store.append_message(other, "user", "다른 문의")
    _login(client)
    active = client.get("/api/admin/chats").json()
    assert [s["session_id"] for s in active["sessions"]] == [other]
    assert active["counts"]["closed"] == 1
    with_closed = {s["session_id"]: s for s in client.get("/api/admin/chats", params={"include_closed": 1}).json()["sessions"]}
    assert with_closed[sid]["closed"] is True

    # 다시 메시지를 보내면 새 문의로 다시 열린다
    client.post(f"/api/chat/session/{sid}/messages", json={"messages": [{"role": "user", "text": "다시 문의해요"}]})
    relisted = client.get("/api/admin/chats").json()
    assert sid in [s["session_id"] for s in relisted["sessions"]]
    assert relisted["counts"]["closed"] == 0


# ---------------------------------------------------------------------------
# 프론트엔드 — /chat HTML 버튼 · 안내
# ---------------------------------------------------------------------------

def test_chat_page_has_order_now_and_leave_buttons_and_order_end_notice(client):
    html = client.get("/chat").text
    assert 'id="orderNowBtn"' in html and "🛒 지금 주문할게요" in html
    assert 'id="leaveChatBtn"' in html and "👋 다음에 주문할게요" in html
    assert 'aria-label="지금 주문할게요 — 장바구니에 담긴 약으로 주문서 열기"' in html
    assert 'aria-label="다음에 주문할게요 — 주문 종료"' in html
    assert "menu-quick-row" in html and "menu-quick-btn order" in html and "menu-quick-btn leave" in html
    # 버튼 클릭 핸들러
    assert "function handleOrderNow()" in html and "handleOrderNow" in html
    assert '$("orderNowBtn").addEventListener("click", handleOrderNow);' in html
    assert "function leaveChat()" in html
    assert '$("leaveChatBtn").addEventListener("click", leaveChat);' in html
    # 빈 장바구니 안내 → 전체메뉴보기 모달
    assert "먼저 원하시는 약을 장바구니에 담아 주세요!" in html
    assert "openMenu();" in html
    assert "if (cart.length) { openDrawer(); return; }" in html
    # 나가기 → /leave 호출 · 주문 종료 안내 말풍선
    assert "/leave" in html
    assert 'encodeURIComponent(sessionId) + "/leave"' in html
    assert "주문 종료되었습니다. 이용해 주셔서 감사합니다! 필요하실 때 언제든 다시 문의해 주세요." in html
    assert "주문 종료" in html and "LEAVE_CHAT_MESSAGE" in html
    assert 'addMessage("assistant", message);' in html
    assert "toast(\"👋 주문 종료 — 이용해 주셔서 감사합니다!\")" in html
