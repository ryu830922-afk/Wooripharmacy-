# -*- coding: utf-8 -*-
"""✅ 문의 종료 — 주문 없이 문의만 하는 손님 세션 닫기 · 종료된 문의 보기."""

from __future__ import annotations

import sqlite3

import pytest

import chat_sessions
import server


def _sid(n: int) -> str:
    return f"close-test-session-{n:04d}"


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def test_store_close_session_clears_flags_and_hides_from_default_list(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "sessions.db"))
    try:
        active = _sid(1)
        closed = _sid(2)
        store.append_message(active, "user", "타이레놀 있나요?")
        store.append_message(closed, "user", "영업시간 문의", mark_needs_staff=True)
        store.set_staff_takeover(closed, True)
        store.append_message(closed, "user", "답변 주세요?", mark_needs_staff=True)
        assert store.get_session(closed)["unread_by_staff"] >= 1
        assert store.get_session(closed)["closed"] is False
        store.mark_read(active)

        result = store.close_session(closed)
        assert result["session_id"] == closed
        assert result["closed"] is True
        assert result["needs_staff"] is False
        assert result["unread_by_staff"] == 0
        assert result["staff_takeover"] is False

        # 기본 목록은 활성 문의만 · include_closed=True 면 종료된 문의도
        default_list = store.list_sessions()
        assert [s["session_id"] for s in default_list] == [active]
        all_list = store.list_sessions(include_closed=True)
        assert {s["session_id"] for s in all_list} == {active, closed}
        assert next(s for s in all_list if s["session_id"] == closed)["closed"] is True

        counts = store.counts()
        assert counts["closed"] == 1
        assert counts["needs_staff"] == 0
        assert counts["unread"] == 0
        assert counts["attention"] == 0
        assert counts["total"] == 2

        # 손님의 새 메시지(role=user)가 오면 자동으로 다시 열린다
        store.append_message(closed, "user", "그럼 하나 더 여쭤볼게요")
        reopened = store.get_session(closed)
        assert reopened["closed"] is False
        assert closed in [s["session_id"] for s in store.list_sessions()]
        assert store.counts()["closed"] == 0

        # AI 답변(assistant)은 다시 열지 않는다
        store.close_session(active)
        store.append_message(active, "assistant", "자동 안내입니다")
        assert store.get_session(active)["closed"] is True

        with pytest.raises(chat_sessions.ChatSessionError) as exc:
            store.close_session("missing-session-id")
        assert exc.value.status_code == 404 and exc.value.code == "not_found"

        with pytest.raises(chat_sessions.ChatSessionError):
            store.close_session("")
    finally:
        store.close()


def test_chat_sessions_migration_adds_closed_column_to_existing_db(tmp_path):
    db_path = str(tmp_path / "old_chat.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE chat_sessions (
            session_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            needs_staff INTEGER NOT NULL DEFAULT 0,
            staff_takeover INTEGER NOT NULL DEFAULT 0,
            unread_by_staff INTEGER NOT NULL DEFAULT 0,
            last_message TEXT NOT NULL DEFAULT '',
            last_message_role TEXT NOT NULL DEFAULT '',
            last_message_at TEXT NOT NULL DEFAULT '',
            needs_staff_at TEXT NOT NULL DEFAULT '',
            staff_takeover_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            staff_takeover INTEGER NOT NULL DEFAULT 0,
            needs_staff INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO chat_sessions (session_id, created_at, updated_at, needs_staff, unread_by_staff, last_message)
        VALUES ('legacy-session-0001', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00', 1, 2, '문의합니다');
        """
    )
    conn.commit()
    conn.close()

    store = chat_sessions.ChatSessionStore(db_path)
    try:
        legacy = store.get_session("legacy-session-0001")
        assert legacy is not None and legacy["closed"] is False
        # 30분 자동 종료에 걸리지 않도록 최근 시각으로 바꾼 뒤 활성 목록 확인 (마이그레이션 검증 목적)
        old_at = "2026-12-20T10:00:00+07:00"
        recent_at = chat_sessions.now_vn()
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE chat_sessions SET created_at = ?, updated_at = ?, last_message_at = ? WHERE session_id = ?",
            (recent_at, recent_at, recent_at, "legacy-session-0001"),
        )
        conn.commit()
        conn.close()
        assert old_at != recent_at
        assert "legacy-session-0001" in [s["session_id"] for s in store.list_sessions()]
        closed = store.close_session("legacy-session-0001")
        assert closed["closed"] is True and closed["needs_staff"] is False and closed["unread_by_staff"] == 0
        assert store.list_sessions() == []
        assert store.counts()["closed"] == 1
    finally:
        store.close()


def test_admin_close_api_requires_login_and_closes_session(client):
    active = _sid(11)
    target = _sid(12)
    server.chat_session_store.append_message(active, "user", "약 추천해 주세요")
    server.chat_session_store.append_message(target, "user", "그냥 문의만 할게요", mark_needs_staff=True)

    # 로그인 없이 → 401
    assert client.post(f"/api/admin/chats/{target}/close").status_code == 401
    assert client.post("/api/admin/chats/bad!session/close").status_code == 401

    _admin_login(client)
    assert client.post("/api/admin/chats/bad!session/close").status_code == 400
    assert client.post("/api/admin/chats/missing-session-id/close").status_code == 404

    closed = client.post(f"/api/admin/chats/{target}/close")
    assert closed.status_code == 200, closed.text
    body = closed.json()
    assert body["ok"] is True and body["closed"] is True
    assert body["session"]["session_id"] == target
    assert body["session"]["closed"] is True
    assert body["session"]["needs_staff"] is False
    assert body["session"]["unread_by_staff"] == 0
    assert body["session"]["staff_takeover"] is False
    assert body["counts"]["closed"] == 1

    # 기본 목록에서 즉시 빠진다
    listed = client.get("/api/admin/chats").json()
    assert [s["session_id"] for s in listed["sessions"]] == [active]
    assert listed["counts"]["closed"] == 1

    # ?include_closed=1 이면 종료된 문의도 조회된다
    with_closed = client.get("/api/admin/chats", params={"include_closed": 1}).json()
    ids = {s["session_id"] for s in with_closed["sessions"]}
    assert ids == {active, target}
    assert with_closed["include_closed"] is True

    # 손님이 새 메시지를 보내면 다시 활성 목록으로 돌아온다
    server.chat_session_store.append_message(target, "user", "아 하나 더 있어요")
    relisted = client.get("/api/admin/chats").json()
    assert target in [s["session_id"] for s in relisted["sessions"]]
    assert relisted["counts"]["closed"] == 0


def test_admin_page_chat_tab_close_ui_removed_but_close_api_intact(client):
    """2026-12-24 — [💬 손님 실시간 채팅] 탭(문의 종료 버튼·종료된 문의 보기 포함)은 /admin 화면에서 완전히 제거.
    서버 /api/admin/chats/{sid}/close API 와 ?include_closed=1 조회는 그대로 남는다(위 API 테스트에서 검증)."""
    html = client.get("/admin").text
    assert 'id="chatCloseBtn"' not in html
    assert 'id="chatShowClosedBtn"' not in html
    assert 'id="chatsView"' not in html
    assert "✅ 문의 종료" not in html
    assert "종료된 문의 보기" not in html and "종료된 문의 숨기기" not in html
    assert "function closeSelectedChat()" not in html
    assert "function toggleClosedChatsView()" not in html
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
    assert "include_closed=1" not in html
    assert 'id="orderChatCloseBtn"' not in html
    assert "function closeOrderChatInquiry()" not in html
