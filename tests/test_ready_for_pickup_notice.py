# -*- coding: utf-8 -*-
"""📦 포장 완료(ready_for_pickup) 전환 — 손님 채팅창 자동 안내 말풍선 저장.

- 사장님이 포장·방문예약 주문을 '포장 완료'로 바꾸면 손님 채팅 세션(chat_session_store)에
  assistant 메시지 \"📦 포장이 완료되었습니다!\\n우리약국(호치민)에서 픽업해 주세요.\" 가 1회만 저장된다.
- 방문 예정 시간(visit_time)이 있으면 \"방문 예정: {visit_time}\" 줄이 붙는다.
- 같은 상태로 다시 바꾸면(changed=False) 또는 같은 주문에 대해 다시 호출해도 중복 저장되지 않는다.
- 기존 Web Push(_notify_order_ready_for_pickup)도 그대로 함께 발송된다.
- /chat 폴링·복원은 서버가 저장한 assistant 메시지를 그대로 표시한다 (기존 ready_for_pickup 팝업과 별개).
"""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

import orders as orders_mod
import server

READY_BASE = (
    "📦 포장이 완료되었습니다!\n"
    "우리약국(호치민)에서 픽업해 주세요."
)
VISIT_TIME = "2027-01-05 15:30"


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "",
        "address_detail": "",
        "order_type": "pickup",
        "visit_time": VISIT_TIME,
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    }
    payload.update(overrides)
    return payload


def _create_pickup(client, **overrides):
    payload = order_payload(**overrides)
    payload.pop("delivery_lat", None)
    payload.pop("delivery_lng", None)
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


@pytest.fixture
def captured_order_push(monkeypatch):
    calls = []

    def fake_push(order_id, title, body, *, url="/chat", tag=""):
        calls.append({"order_id": order_id, "title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_order", fake_push)
    return calls


# ---------------------------------------------------------------------------
# 1. 문구 헬퍼
# ---------------------------------------------------------------------------

def test_ready_for_pickup_chat_notice_text_helper():
    assert orders_mod.ready_for_pickup_chat_notice(VISIT_TIME) == (
        "📦 포장이 완료되었습니다!\n"
        "우리약국(호치민)에서 픽업해 주세요.\n"
        f"방문 예정: {VISIT_TIME}"
    )
    assert orders_mod.ready_for_pickup_chat_notice(f"{VISIT_TIME}:00") == (
        "📦 포장이 완료되었습니다!\n"
        "우리약국(호치민)에서 픽업해 주세요.\n"
        f"방문 예정: {VISIT_TIME}"
    )
    for empty in (None, "", "   "):
        assert orders_mod.ready_for_pickup_chat_notice(empty) == READY_BASE


# ---------------------------------------------------------------------------
# 2. preparing → ready_for_pickup — 채팅 메시지 저장 + 방문 예정 시간 + Web Push 동시 발송
# ---------------------------------------------------------------------------

def test_ready_for_pickup_with_visit_time_saves_chat_notice_once_and_pushes(
    client, tmp_store, stub_dk, captured_order_push
):
    sid = "pickup-notice-0001"
    created = _create_pickup(client, session_id=sid)
    order_id = created["order_id"]
    token = created["order_token"]
    _admin_login(client)

    prep = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert prep.status_code == 200, prep.text
    captured_order_push.clear()

    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["changed"] is True
    assert body["order"]["status"] == "ready_for_pickup"
    assert body["ready_for_pickup_notice_sent"] is True
    # 기존 응답 키 유지
    assert "preparing_notice_sent" in body and "delivering_notice_sent" in body

    stored = tmp_store.get_order(order_id)
    assert stored["ready_for_pickup_notice_sent"] is True
    assert stored["visit_time"] == VISIT_TIME

    expected = (
        "📦 포장이 완료되었습니다!\n"
        "우리약국(호치민)에서 픽업해 주세요.\n"
        f"방문 예정: {VISIT_TIME}"
    )
    msgs = _session_messages(client, sid)
    notices = [m for m in msgs if m["text"] == expected]
    assert len(notices) == 1
    assert notices[0]["role"] == "assistant"
    assert msgs[-1]["text"] == expected

    # 손님 주문 조회에는 내부 발송 플래그가 나가지 않는다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "ready_for_pickup"
    assert "ready_for_pickup_notice_sent" not in polled
    assert "preparing_notice_sent" not in polled
    assert "delivering_notice_sent" not in polled

    # 기존 Web Push 도 그대로 1회
    ready = [c for c in captured_order_push if c["title"] == "📦 포장이 완료되었습니다!"]
    assert len(ready) == 1
    assert ready[0]["order_id"] == order_id
    assert ready[0]["tag"] == f"order:{order_id}:ready_for_pickup"
    assert ready[0]["url"] == "/chat"


def test_ready_for_pickup_without_visit_time_saves_base_notice(client, tmp_store, stub_dk):
    sid = "pickup-notice-0002"
    created = _create_pickup(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    # visit_time 이 비어 있는 레거시·특수 주문을 가정
    conn = sqlite3.connect(tmp_store.db_path)
    conn.execute("UPDATE orders SET visit_time = '' WHERE order_id = ?", (order_id,))
    conn.commit()
    conn.close()

    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["ready_for_pickup_notice_sent"] is True

    msgs = _session_messages(client, sid)
    notices = [m for m in msgs if m["text"] == READY_BASE]
    assert len(notices) == 1
    assert notices[0]["role"] == "assistant"
    assert msgs[-1]["text"] == READY_BASE
    assert all("방문 예정:" not in m["text"] for m in msgs)


# ---------------------------------------------------------------------------
# 3. 중복 발송 방지
# ---------------------------------------------------------------------------

def test_ready_for_pickup_duplicate_transition_and_repeat_call_does_not_duplicate(
    client, tmp_store, stub_dk, captured_order_push
):
    sid = "pickup-notice-0003"
    created = _create_pickup(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    first = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert first.status_code == 200
    assert first.json()["ready_for_pickup_notice_sent"] is True
    expected = (
        "📦 포장이 완료되었습니다!\n"
        "우리약국(호치민)에서 픽업해 주세요.\n"
        f"방문 예정: {VISIT_TIME}"
    )
    assert len([m for m in _session_messages(client, sid) if m["text"] == expected]) == 1

    # 같은 상태로 다시 POST — changed=False, 중복 저장·중복 푸시 없음
    again = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["ready_for_pickup_notice_sent"] is False
    assert len([m for m in _session_messages(client, sid) if m["text"] == expected]) == 1
    assert len([c for c in captured_order_push if c["title"] == "📦 포장이 완료되었습니다!"]) == 1

    # 같은 주문에 대해 안내 함수를 직접 다시 불러도 원자적 플래그로 중복 저장되지 않는다
    stored = tmp_store.get_order(order_id)
    import server

    assert asyncio.run(server._send_ready_for_pickup_notice(stored)) is False
    assert len([m for m in _session_messages(client, sid) if m["text"] == expected]) == 1


def test_ready_for_pickup_without_session_changes_status_without_notice(client, tmp_store, stub_dk):
    created = _create_pickup(client)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True
    assert resp.json()["ready_for_pickup_notice_sent"] is False
    assert tmp_store.get_order(order_id)["ready_for_pickup_notice_sent"] is False


def test_ready_for_pickup_notice_saved_for_mirror_and_restore(client, tmp_store, stub_dk):
    """미러·복원이 읽는 세션 메시지 목록에 안내 말풍선이 그대로 들어 있다 (폴링/복원 표시용)."""
    sid = "pickup-notice-0004"
    created = _create_pickup(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"}).status_code == 200

    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert resp.status_code == 200
    texts = [m["text"] for m in resp.json()["messages"]]
    assert any(t.startswith("📦 포장이 완료되었습니다!\n우리약국(호치민)에서 픽업해 주세요.") for t in texts)
    # 폴링(after_id)으로도 새 메시지에 포함된다
    first_id = resp.json()["messages"][-1]["id"] - 1
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": first_id}).json()["messages"]
    assert any("방문 예정: " + VISIT_TIME in m["text"] for m in polled)

    mirror = client.get(f"/api/admin/orders/{order_id}/mirror")
    assert mirror.status_code == 200
    assert any("📦 포장이 완료되었습니다!" in m["text"] for m in mirror.json()["messages"])


# ---------------------------------------------------------------------------
# 4. web/chat.html — 폴링·복원 표시 경로 + 기존 팝업 유지 (충돌·중복 없음)
# ---------------------------------------------------------------------------

def test_chat_html_polling_and_restore_display_saved_ready_notice(client):
    html = client.get("/chat").text

    # 폴링(handlePolledMessage)·복원(restoreChatSession) 모두 assistant 메시지를 그대로 말풍선으로 그린다
    poll_start = html.index("function handlePolledMessage(msg) {")
    poll_end = html.index("async function pollSessionMessages() {", poll_start)
    poll_fn = html[poll_start:poll_end]
    assert 'if (msg.role === "assistant" && (!sending || isArrivalNotice || isArrival5mNotice || isArrival7mNotice || isArrival10mNotice)) {' in poll_fn
    assert 'addMessage("assistant", msg.text, msg.products || []' in poll_fn
    assert "포장이 완료되었습니다" not in poll_fn  # 별도 필터로 숨기거나 다른 문구로 바꾸지 않는다

    restore_start = html.index("async function restoreChatSession(skipAutoReset) {")
    restore_end = html.index("// 🧾 주문접수 안내 말풍선", restore_start)
    restore_fn = html[restore_start:restore_end]
    assert '} else if (m.role === "assistant") {' in restore_fn
    assert 'addMessage("assistant", m.text, m.products || []' in restore_fn
    assert "포장이 완료되었습니다" not in restore_fn

    # 기존 ready_for_pickup 팝업은 상태 전환 때만 1회 — 채팅 말풍선과 중복 팝업 없이 유지
    assert 'ready_for_pickup: { title: "📦 포장이 완료되었습니다!", desc: "우리약국(호치민)에서 픽업해 주세요.", ack: "확인" }' in html
    assert 'tracker.notifiedKeys.add(orderId + ":status:ready_for_pickup");' in html
    assert 'showStatusPopup({ kind: "ready_for_pickup" });' in html
    check_start = html.index("function checkOrderAlertTransitions(order, isFirstSnapshot) {")
    check_end = html.index('if (status === "completed" && tracker.lastNotifiedStatus !== "completed")', check_start)
    pickup_branch = html[html.index('} else if (status === "ready_for_pickup") {', check_start):check_end]
    assert pickup_branch.count('showStatusPopup({ kind: "ready_for_pickup" });') == 1
