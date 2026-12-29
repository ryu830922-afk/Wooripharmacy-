# -*- coding: utf-8 -*-
"""💬 /admin [주문 전 문의] — 직원 연결 요청(needs_staff=1)만 · 손님 화면 그대로 미러 · [닫기]로만 닫힘 · 주문 접수 시 자동 닫힘.

- GET /api/admin/chats?pre_order_only=1 — 주문 없는 세션 중 needs_staff=1 · 미종료 · pre_order_closed=0 만 최신순
  · 인사만 / 약 이름 조회만 / '네' 확인만 한 세션은 제외
  · [약국직원연결] · 오타 '아니요' · 자유 문의로 직원 대기(needs_staff=1)가 된 세션만 포함
  · 주문이 연결된 세션은 제외
- GET /api/admin/chats/{sid}/mirror — session_id 만으로 손님 /chat 화면 그대로(주문 미러와 동일 구조 + after_id 폴링)
- POST /api/admin/chats/{sid}/close-inquiry — 사장님 [닫기] 명시 버튼: needs_staff=0 · unread=0 · pre_order_closed=1
  · 대화 기록·세션은 보존, 열기·읽기·답장(keep_needs_staff=true)으로는 닫히지 않음
- 닫힌 주문 전 문의는 /api/chat 이 409 pre_order_closed 로 막고, 손님 [약국직원연결](connect_staff)로 다시 요청하면
  같은 세션·기록 그대로 needs_staff=1 로 다시 열린다
- 문의 후 주문 접수(POST /api/orders) → 자동으로 주문 전 문의 닫힘(needs_staff=0 · pre_order_closed=1),
  손님은 주문이 연결된 채팅창에서 계속 메시지를 보낼 수 있다
- web/admin.html — 💬 주문 전 문의 탭 · 🔔 배지 · 손님 화면 그대로 미러 모달(iframe /chat?admin_session=...)
- web/chat.html — order 미러와 같은 손님 화면 + 상단 [닫기] 버튼 + 종료 안내·입력창 잠금
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest

import orders as orders_mod
import server

VN_TZ = orders_mod.VN_TZ


def order_payload(**overrides):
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


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _user_msg(text: str, session_id: str | None = None, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}]}
    if session_id:
        payload["session_id"] = session_id
    payload.update(extra)
    return payload


def _chat_post(client, text: str, sid: str | None = None, **extra):
    return client.post("/api/chat", json=_user_msg(text, sid, **extra))


def _post_inquiry(client, sid: str, text: str = "타투받고 진물나는데 약 있나요?") -> dict:
    """주문 전 손님 문의 — [약국직원연결]/직원상담 요청(needs_staff=True)을 세션에 저장."""
    resp = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": text})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pre_order(client) -> dict:
    resp = client.get("/api/admin/chats", params={"pre_order_only": 1})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _ids(data: dict) -> list[str]:
    return [s["session_id"] for s in data["sessions"]]


# ---------------------------------------------------------------------------
# 1. 주문 전 문의 목록 — needs_staff(직원 연결 요청) + 주문 없는 세션만
# ---------------------------------------------------------------------------


def test_pre_order_inquiries_list_only_sessions_without_orders_latest_first(client, stub_dk):
    store = server.chat_session_store
    now = datetime.now(VN_TZ)
    old_sid = "pre-order-old-0001"
    new_sid = "pre-order-new-0002"
    ordered_sid = "pre-order-with-order-0003"
    closed_sid = "pre-order-closed-0004"
    empty_sid = "pre-order-empty-0005"

    # 주문 전 문의 2건 (최신순 확인용) — 실제 손님 메시지 + needs_staff
    store.append_message(old_sid, "user", "항생제 파시나요?", mark_needs_staff=True, now=now - timedelta(minutes=5))
    store.append_message(old_sid, "assistant", "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다.", now=now - timedelta(minutes=5))
    store.append_message(new_sid, "user", "타투받고 진물나는데 약 있나요?", mark_needs_staff=True, now=now - timedelta(minutes=1))

    # 주문이 연결된 세션 — 손님 문의가 있어도 주문 전 문의 목록에서 완전히 제외
    _create(client, session_id=ordered_sid)
    store.append_message(ordered_sid, "user", "두통약 있나요?", mark_needs_staff=True, now=now - timedelta(minutes=2))

    # 종료된 문의 · 빈 세션(손님 메시지 없음)도 제외
    store.append_message(closed_sid, "user", "종료된 문의", mark_needs_staff=True, now=now - timedelta(minutes=3))
    store.close_session(closed_sid)
    store.ensure_session(empty_sid)

    _admin_login(client)
    data = _pre_order(client)
    assert data["ok"] is True
    assert data["pre_order_only"] is True
    ids = _ids(data)
    assert ids == [new_sid, old_sid]
    assert ordered_sid not in ids and closed_sid not in ids and empty_sid not in ids

    top = data["sessions"][0]
    assert top["session_id"] == new_sid
    assert top["last_message"] == "타투받고 진물나는데 약 있나요?"
    assert top["last_message_at"]
    assert top["last_user_message"] == "타투받고 진물나는데 약 있나요?"
    assert top["message_count"] == 1 and top["user_message_count"] == 1
    assert top["unread_count"] == top["unread_by_staff"] and top["unread_count"] >= 1
    assert top["needs_staff"] is True
    assert top["staff_takeover"] is False and top["ai_paused"] is False
    assert top["order_id"] == ""
    assert top["display_label"].startswith("손님 ")
    assert top["pre_order_closed"] is False

    older = data["sessions"][1]
    assert older["session_id"] == old_sid
    assert older["last_user_message"] == "항생제 파시나요?"
    assert older["message_count"] == 2 and older["user_message_count"] == 1

    # 배지용 카운트 — 직원 연결 요청(needs_staff) 문의 수
    assert data["pre_order_counts"]["total"] == 2
    assert data["pre_order_counts"]["needs_staff"] == 2
    assert data["pre_order_counts"]["attention"] == 2

    # 기존 전체 목록(주문 카드용)에는 주문 연결 세션도 그대로 — 두 목록은 분리돼 있다
    all_ids = [s["session_id"] for s in client.get("/api/admin/chats").json()["sessions"]]
    assert ordered_sid in all_ids and new_sid in all_ids


def test_pre_order_inquiries_excludes_order_linked_session_from_separate_order_store(
    client, tmp_store, stub_dk
):
    """/admin 주문 저장소(order_store)가 채팅 DB 와 다른 파일이어도 주문이 연결된 세션은 제외."""
    sid = "pre-order-tmpstore-0001"
    _create(client, session_id=sid)
    server.chat_session_store.append_message(sid, "user", "타이레놀 얼마예요?", mark_needs_staff=True)

    free_sid = "pre-order-tmpstore-0002"
    server.chat_session_store.append_message(free_sid, "user", "감기약 있나요?", mark_needs_staff=True)

    _admin_login(client)
    ids = _ids(_pre_order(client))
    assert sid not in ids
    assert free_sid in ids


def test_pre_order_inquiries_requires_admin_login(client):
    assert client.get("/api/admin/chats", params={"pre_order_only": 1}).status_code == 401


def test_greeting_only_medicine_lookup_only_ack_only_do_not_appear(client, ai_off_default, stub_dk):
    """인사만 · 약 이름 조회만 · '네' 확인만 한 주문 전 세션은 직원 연결 요청이 아니므로 목록·배지에 없다."""
    greet_sid = "pre-order-greet-only-0001"
    lookup_sid = "pre-order-lookup-only-0001"
    ack_sid = "pre-order-ack-only-0001"

    g = _chat_post(client, "안녕하세요", greet_sid)
    assert g.status_code == 200, g.text
    assert g.json()["code"] == "greeting"
    assert g.json()["needs_staff"] is False

    lk = _chat_post(client, "타이레놀 있나요?", lookup_sid)
    assert lk.status_code == 200, lk.text
    assert lk.json().get("medicine_lookup") is True
    assert lk.json()["needs_staff"] is False

    # '네' 확인만 저장되는 세션
    ak = _chat_post(client, "네", ack_sid)
    assert ak.status_code == 200, ak.text
    assert ak.json().get("needs_staff") is False

    store = server.chat_session_store
    for sid in (greet_sid, lookup_sid, ack_sid):
        s = store.get_session(sid)
        assert s is not None and s["needs_staff"] is False

    _admin_login(client)
    data = _pre_order(client)
    ids = _ids(data)
    for sid in (greet_sid, lookup_sid, ack_sid):
        assert sid not in ids
    assert data["pre_order_counts"]["total"] == 0
    assert data["pre_order_counts"]["attention"] == 0


def test_connect_staff_request_appears_in_pre_order_list_and_increments_badge(client, ai_off_default, stub_dk):
    sid = "pre-order-connect-0001"
    before = _pre_order_after_login(client)
    assert before["pre_order_counts"]["attention"] == 0

    resp = _chat_post(client, "약국직원연결", sid, action="connect_staff")
    assert resp.status_code == 200, resp.text
    assert resp.json()["code"] == "staff_connect_requested"
    assert resp.json()["needs_staff"] is True

    after = _pre_order(client)
    assert sid in _ids(after)
    item = [s for s in after["sessions"] if s["session_id"] == sid][0]
    assert item["needs_staff"] is True and item["unread_count"] >= 1
    assert after["pre_order_counts"]["needs_staff"] == 1
    assert after["pre_order_counts"]["attention"] == 1


def test_free_text_staff_question_appears_in_pre_order_list(client, ai_off_default, stub_dk):
    sid = "pre-order-freetext-0001"
    resp = _chat_post(client, "배송 언제 와요?", sid)
    assert resp.status_code == 200, resp.text
    assert resp.json()["needs_staff"] is True

    _admin_login(client)
    data = _pre_order(client)
    assert sid in _ids(data)
    item = [s for s in data["sessions"] if s["session_id"] == sid][0]
    assert item["needs_staff"] is True
    assert item["last_user_message"] == "배송 언제 와요?"
    assert data["pre_order_counts"]["attention"] == 1


def _pre_order_after_login(client):
    _admin_login(client)
    return _pre_order(client)


# ---------------------------------------------------------------------------
# 2. 손님 화면 그대로 미러 (session_id 만 · 주문 없음) + 열기/읽기/답장은 닫지 않는다
# ---------------------------------------------------------------------------


def test_chat_mirror_requires_admin_and_404_for_unknown_session(client, stub_dk):
    sid = "pre-order-mirror-auth-0001"
    _post_inquiry(client, sid)

    unauth = client.get(f"/api/admin/chats/{sid}/mirror")
    assert unauth.status_code == 401
    assert "타투" not in unauth.text

    _admin_login(client)
    missing = client.get("/api/admin/chats/pre-order-mirror-none-0001/mirror")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"


def test_chat_mirror_returns_customer_screen_data_with_session_id_only(client, stub_dk):
    sid = "pre-order-mirror-0001"
    store = server.chat_session_store
    store.append_message(sid, "user", "안녕하세요", mark_needs_staff=False)
    store.append_message(sid, "assistant", "안녕하세요! 우리약국입니다.", action_buttons=[{"id": "connect_staff", "label": "약국직원연결"}])
    _post_inquiry(client, sid, "타투받고 진물나는데 약 있나요?")

    _admin_login(client)
    resp = client.get(f"/api/admin/chats/{sid}/mirror")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["session_id"] == sid
    assert data["order"] is None and data["order_id"] == ""
    assert data["staff_takeover"] is False
    assert data["needs_staff"] is True
    assert data["unread_by_staff"] >= 1
    texts = [m["text"] for m in data["messages"]]
    assert texts[0] == "안녕하세요"
    assert "약국직원연결" in [b["label"] for b in data["messages"][1]["action_buttons"]]
    assert "타투받고 진물나는데 약 있나요?" in texts
    assert data["last_message_id"] == data["messages"][-1]["id"]

    # ?after_id= 마지막 id 이후에는 새 메시지만 (3초 폴링)
    last_id = data["last_message_id"]
    assert client.get(f"/api/admin/chats/{sid}/mirror", params={"after_id": last_id}).json()["messages"] == []
    store.append_message(sid, "user", "있나요?", mark_needs_staff=True)
    after = client.get(f"/api/admin/chats/{sid}/mirror", params={"after_id": last_id}).json()
    assert [m["text"] for m in after["messages"]] == ["있나요?"]
    # 서버에 저장된 needs_staff·unread 는 GET 만으로 바뀌지 않는다
    cur = store.get_session(sid)
    assert cur["needs_staff"] is True and cur["unread_by_staff"] >= 1

    bad = client.get(f"/api/admin/chats/{sid}/mirror", params={"after_id": "abc"})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_after_id"


def test_viewing_and_reading_do_not_close_or_remove_inquiry(client, stub_dk):
    sid = "pre-order-view-keep-0001"
    _post_inquiry(client, sid)
    _admin_login(client)

    # mirror GET 여러 번 · 일반 읽음(read) 도 needs_staff 를 지우지 않도록 clear_needs_staff=false 로만
    for _ in range(3):
        assert client.get(f"/api/admin/chats/{sid}/mirror").status_code == 200
    r = client.post(f"/api/admin/chats/{sid}/read", json={"clear_needs_staff": False})
    assert r.status_code == 200 and r.json()["session"]["needs_staff"] is True

    data = _pre_order(client)
    assert sid in _ids(data)
    assert data["pre_order_counts"]["attention"] == 1


def test_staff_reply_with_keep_needs_staff_keeps_inquiry_visible(client, stub_dk):
    sid = "pre-order-reply-keep-0001"
    _post_inquiry(client, sid)
    _admin_login(client)

    resp = client.post(
        f"/api/admin/chats/{sid}/reply",
        json={"text": "진물에는 항생제 연고를 바르고 소독 후 방문해 주세요.", "keep_needs_staff": True},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["staff_takeover"] is True
    assert data["needs_staff"] is True
    assert data["message"]["role"] == "staff"

    # 손님 /chat 에는 직원 답장이 저장되고, 문의는 [주문 전 문의]에 그대로 남아 있다
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    staff_msgs = [m for m in polled["messages"] if m["role"] == "staff"]
    assert len(staff_msgs) == 1
    assert polled["pre_order_closed"] is False

    listing = _pre_order(client)
    item = [s for s in listing["sessions"] if s["session_id"] == sid][0]
    assert item["needs_staff"] is True
    assert item["staff_takeover"] is True and item["ai_paused"] is True
    assert item["last_message"] == "진물에는 항생제 연고를 바르고 소독 후 방문해 주세요."
    assert listing["pre_order_counts"]["attention"] == 1


def test_default_reply_without_keep_still_clears_needs_staff_for_order_cards(client, stub_dk):
    """기존 주문 카드 답장 계약 유지 — keep_needs_staff 없이 보내면 needs_staff=False."""
    sid = "pre-order-reply-default-0001"
    _post_inquiry(client, sid)
    _admin_login(client)
    resp = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "네 안내드렸습니다."})
    assert resp.status_code == 200, resp.text
    assert resp.json()["needs_staff"] is False
    assert sid not in _ids(_pre_order(client))


# ---------------------------------------------------------------------------
# 3. 사장님 [닫기] — 명시적으로 눌렀을 때만 닫힘 · 기록 보존 · 손님 메시지 차단 · 재연결 시 다시 표시
# ---------------------------------------------------------------------------


def test_explicit_close_endpoint_clears_inquiry_keeps_history_and_blocks_customer_messages(client, ai_off_default, stub_dk):
    sid = "pre-order-close-0001"
    _post_inquiry(client, sid, "타투받고 진물나는데 약 있나요?")
    server.chat_session_store.append_message(sid, "assistant", "잠시만 기다려주세요. 직원을 연결해 드릴게요.")
    before = server.chat_session_store.messages(sid)
    assert len(before) == 3

    _admin_login(client)
    assert sid in _ids(_pre_order(client))
    resp = client.post(f"/api/admin/chats/{sid}/close-inquiry", json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True and data["closed"] is True and data["pre_order_closed"] is True
    assert data["session"]["needs_staff"] is False
    assert data["session"]["unread_by_staff"] == 0
    assert data["session"]["pre_order_closed"] is True
    assert data["session"]["closed"] is False   # 세션 삭제·closed 처리 아님

    # [주문 전 문의] 목록·배지에서 즉시 빠진다
    after = _pre_order(client)
    assert sid not in _ids(after)
    assert after["pre_order_counts"]["attention"] == 0

    # 대화 기록은 그대로 보존된다
    kept = server.chat_session_store.messages(sid)
    assert [m["id"] for m in kept] == [m["id"] for m in before]
    assert [m["text"] for m in kept] == [m["text"] for m in before]

    # 손님 /chat 폴링에 종료 상태가 내려온다
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["ok"] is True
    assert polled["pre_order_closed"] is True
    count_before = len(server.chat_session_store.messages(sid))

    # 닫힌 문의에 손님이 자유 메시지를 보내면 서버가 409 pre_order_closed 로 막고 저장하지 않는다
    blocked = _chat_post(client, "하나 더 여쭤볼게요", sid)
    assert blocked.status_code == 409
    body = blocked.json()
    assert body["ok"] is False and body["code"] == "pre_order_closed"
    assert body["pre_order_closed"] is True
    assert body["user_message_id"] is None
    assert len(server.chat_session_store.messages(sid)) == count_before
    assert sid not in _ids(_pre_order(client))


def test_close_inquiry_requires_admin_and_404_for_missing_session(client, stub_dk):
    sid = "pre-order-close-auth-0001"
    _post_inquiry(client, sid)
    assert client.post(f"/api/admin/chats/{sid}/close-inquiry", json={}).status_code == 401
    _admin_login(client)
    missing = client.post("/api/admin/chats/pre-order-close-none-0001/close-inquiry", json={})
    assert missing.status_code == 404


def test_explicit_connect_staff_reopens_closed_inquiry_with_full_history(client, ai_off_default, stub_dk):
    sid = "pre-order-reopen-0001"
    _chat_post(client, "안녕하세요", sid)
    _chat_post(client, "약국직원연결", sid, action="connect_staff")
    _admin_login(client)
    assert sid in _ids(_pre_order(client))
    # 사장님 답장(목록 유지) 후 [닫기]
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "안녕하세요, 무엇을 도와드릴까요?", "keep_needs_staff": True})
    assert reply.status_code == 200 and reply.json()["needs_staff"] is True
    closed = client.post(f"/api/admin/chats/{sid}/close-inquiry", json={})
    assert closed.status_code == 200
    history_before = [m["id"] for m in server.chat_session_store.messages(sid)]
    assert sid not in _ids(_pre_order(client))

    # 닫힌 동안 자유 메시지는 막힌다
    assert _chat_post(client, "질문 있어요", sid).status_code == 409

    # 손님이 [약국직원연결]을 명시적으로 다시 누르면 같은 세션·기록 그대로 다시 열린다
    reopen = _chat_post(client, "약국직원연결", sid, action="connect_staff")
    assert reopen.status_code == 200, reopen.text
    assert reopen.json()["code"] == "staff_connect_requested"
    assert reopen.json()["needs_staff"] is True

    s = server.chat_session_store.get_session(sid)
    assert s["needs_staff"] is True
    assert s["pre_order_closed"] is False
    assert s["unread_by_staff"] == 1
    history_after = [m["id"] for m in server.chat_session_store.messages(sid)]
    assert history_after[: len(history_before)] == history_before   # 기존 기록 전부 유지

    listing = _pre_order(client)
    assert sid in _ids(listing)
    assert listing["pre_order_counts"]["attention"] == 1
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["pre_order_closed"] is False


# ---------------------------------------------------------------------------
# 4. 문의 후 주문 접수 → 주문 전 문의 자동 닫힘 · 손님은 주문 채팅에서 계속 메시지 가능
# ---------------------------------------------------------------------------


def test_placing_order_auto_closes_pre_order_inquiry_and_customer_can_chat_in_order_chat(
    client, ai_off_default, stub_dk
):
    sid = "pre-order-then-order-0001"
    _chat_post(client, "약국직원연결", sid, action="connect_staff")
    _admin_login(client)
    assert sid in _ids(_pre_order(client))

    created = _create(client, session_id=sid)
    oid = created["order_id"]
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert session["unread_by_staff"] == 0
    assert session["pre_order_closed"] is True   # 자동 닫기 플래그
    assert session["closed"] is False

    # [주문 전 문의] 목록·배지에서 즉시 빠진다
    listing = _pre_order(client)
    assert sid not in _ids(listing)
    assert listing["pre_order_counts"]["attention"] == 0

    # 주문이 연결된 손님 /chat 폴링은 닫힘으로 보지 않는다 (주문접수한 채팅창에서 계속 대화)
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["latest_order_id"] == oid
    assert polled["pre_order_closed_session"] is True
    assert polled["pre_order_closed"] is False

    # 손님이 주문 채팅에서 보내는 메시지는 정상 저장된다 (차단되지 않음)
    sent = _chat_post(client, "사진에 있는 약으로 주세요", sid)
    assert sent.status_code == 200, sent.text
    assert sent.json().get("code") != "pre_order_closed"
    texts = [m["text"] for m in server.chat_session_store.messages(sid)]
    assert "사진에 있는 약으로 주세요" in texts


# ---------------------------------------------------------------------------
# 5. /admin HTML — 💬 주문 전 문의 탭 · 🔔 배지 · 손님 화면 그대로 미러 모달
# ---------------------------------------------------------------------------


def test_admin_html_has_pre_order_inquiries_tab_badge_and_mirror_modal(client):
    html = client.get("/admin").text

    # 상단 탭 바(기존 주문 탭들과 나란히)에 💬 주문 전 문의 탭 + 🔔 배지
    assert 'id="preOrderInquiriesTab"' in html
    assert 'id="preOrderInquiriesBadge"' in html
    assert '💬 주문 전 문의<span id="preOrderInquiriesBadge" class="tab-badge hidden"></span>' in html
    tabs_start = html.index('<div class="tabs" id="tabs"')
    tabs_html = html[tabs_start:html.index("</div>", tabs_start)]
    assert 'id="preOrderInquiriesTab"' in tabs_html

    # 전용 목록 + 손님 화면 그대로 미러 모달(iframe)
    assert 'id="preOrderInquiriesView"' in html
    assert 'id="preOrderInquiryList"' in html
    assert 'id="preOrderMirrorModal"' in html
    assert 'id="preOrderMirrorFrame"' in html
    assert "poi-mirror-modal" in html and "poi-mirror-frame" in html
    # 옛 텍스트 전용 대화 보기/답장 창은 제거 — 미러 화면에서 그대로 보고 답장한다
    assert 'id="preOrderInquiryConvHead"' not in html
    assert 'id="preOrderInquiryReplyForm"' not in html
    assert "submitPreOrderInquiryReply" not in html

    # 폴링은 기존 loadOrders(5초) 주기 재사용 · 탭 클릭 시 주문 카드 숨김 + 전용 목록 표시
    assert "function loadPreOrderInquiries(manual)" in html
    load_fn = html[html.index("async function loadOrders(manual)"):html.index("function isActiveScheduledOrder(o)")]
    assert "loadPreOrderInquiries(false);" in load_fn
    assert "function renderPreOrderInquiryList()" in html
    assert 'if (inquiryOpen) { renderPreOrderInquiryList(); return; }' in html
    assert 'poiView.classList.toggle("hidden", !inquiryOpen);' in html
    assert 'grid.classList.toggle("hidden", inquiryOpen);' in html
    assert 'if (tab.id === "preOrderInquiriesTab") {' in html

    # 배지 · 빈 상태 안내 · API 연결
    badge_fn = html[html.index("function renderPreOrderInquiryBadge()"):html.index("async function loadPreOrderInquiries(manual)")]
    assert 'badge.textContent = waiting > 0 ? "🔔 " + waiting : "";' in badge_fn
    assert 'badge.classList.toggle("hidden", waiting <= 0);' in badge_fn
    assert "현재 주문 전 문의가 없어요." in html
    assert '/api/admin/chats?pre_order_only=1' in html

    # 항목 클릭 → /chat?admin_session=SESSION_ID 미러 모달 (order_id 필요 없음)
    open_fn = html[html.index("function openPreOrderInquiry(sessionId)"):html.index("function closePreOrderMirrorModal()")]
    assert '"/chat?admin_session=" + encodeURIComponent(sid) + "&mirror_embed=1"' in open_fn
    assert 'state.preOrderInquirySelectedId = sid;' in open_fn
    assert 'modal.classList.remove("hidden")' in open_fn
    assert 'frame.src = "about:blank"' in html
    # 미러가 보내는 닫힘 postMessage → 모달 닫고 목록 갱신
    assert 'ev.data.type === "woori-pre-order-closed"' in html
    assert 'window.addEventListener("message"' in html
    # 열기·읽기로 자동 read/clear 하지 않는다 (닫기는 [닫기] 버튼만)
    assert '/read", {' not in open_fn
    assert "clear_needs_staff" not in open_fn

    # 주문 카드의 기존 [👁 손님 화면 보기 🔔] 기능은 그대로
    assert "👁 손님 화면 보기" in html
    assert 'const bell = el("span", "mirror-bell", "🔔" + (chatUnread > 0 ? " " + chatUnread : ""));' in html
    # 옛 [💬 손님 실시간 채팅] 탭은 되살리지 않는다
    assert 'id="chatsTab"' not in html and 'id="chatsView"' not in html
    assert "손님 실시간 채팅" not in html


def test_chat_html_has_pre_order_session_mirror_close_button_and_closed_input_lock(client):
    html = client.get("/chat").text

    # /chat?admin_session=... — 주문 없이 session_id 만으로 같은 손님 화면 미러
    assert 'get("admin_session")' in html
    assert 'const MIRROR_PRE_ORDER = !MIRROR_ORDER_ID && !!MIRROR_SESSION_ID;' in html
    assert '"/api/admin/chats/" + encodeURIComponent(MIRROR_SESSION_ID) + "/mirror?after_id="' in html
    assert 'mirror.preOrder = MIRROR_PRE_ORDER;' in html

    # 미러 상단 [닫기] 버튼 + close-inquiry 호출 + 부모 모달로 postMessage
    assert 'id="mirrorCloseInquiryBtn"' in html
    assert ">닫기</button>" in html
    close_fn = html[html.index("async function closePreOrderInquiry()"):html.index("// ---- init ----")]
    assert '"/api/admin/chats/" + encodeURIComponent(sid) + "/close-inquiry"' in close_fn
    assert "window.confirm(" in close_fn
    assert 'window.parent.postMessage({ type: "woori-pre-order-closed", session_id: sid }, "*")' in close_fn
    assert "window.close();" in close_fn
    # 열기·읽기·답장으로는 닫지 않는다
    mark_fn = html[html.index("async function markMirrorRead(data)"):html.index("async function pollMirror()")]
    assert "if (mirror.preOrder) return;" in mark_fn
    reply_fn = html[html.index("async function sendMirrorReply()"):html.index("// 🔒 주문 전 문의 [닫기]")]
    assert "keep_needs_staff: true" in reply_fn
    assert "/close-inquiry" not in reply_fn

    # 종료된 주문 전 문의 — 종료 안내(버튼 없음 · 3초 뒤 자동 숨김) + 입력창 잠금 + 서버 409 처리 + [약국직원연결] 재요청
    assert 'id="preOrderClosedNotice"' in html
    assert "✅ 문의가 종료되었습니다. 새 문의는 밑에 약국직원연결 버튼을 눌러 문의해주시면 됩니다." in html
    assert 'id="preOrderReconnectBtn"' not in html
    assert "function applyPreOrderClosedState(closed)" in html
    assert 'input.placeholder = "문의가 종료되었습니다.";' in html
    assert "if (preOrderInquiryClosed && action !== ACTION_BUTTON_CONNECT_STAFF_ACTION) {" in html
    assert 'data.code === "pre_order_closed"' in html
    assert 'if (data && data.code === "staff_connect_requested") applyPreOrderClosedState(false);' in html
    assert "applyPreOrderClosedState(!!data.pre_order_closed);" in html
    assert "if (data && data.pre_order_closed === true) return false;" in html


def test_admin_pre_order_inquiries_inline_js_parses(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/admin").text
    scripts = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)


def test_chat_pre_order_inquiries_inline_js_parses(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
