# -*- coding: utf-8 -*-
"""🛵 '배달기사가 도착했습니다.' 도착 메시지 — 채팅창에 반드시 기록·표시되고 자동 스크롤.

- 백엔드: mark-arrived · driver arrive · ping-arrival 세 경로 모두 손님 채팅 세션(session_id)에
  '배달기사가 도착했습니다.' assistant 메시지를 기록하고, 주문당 딱 1회만 남긴다
  (orders.arrival_chat_notice_sent 플래그).
- 프론트: /chat(손님·미러 모드) 폴링으로 도착 메시지가 새로 들어오면 인라인 카드에 머물지 않고
  채팅창 맨 아래(도착 말풍선 + [확인했습니다] 버튼)로 강제 스크롤한다 — scrollToBottom(true).
"""

from __future__ import annotations

import sqlite3

import pytest

import orders as orders_mod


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


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _arrival_notices(client, session_id):
    return [
        m for m in _session_messages(client, session_id)
        if orders_mod.is_driver_arrived_chat_message(m["text"])
    ]


def _to_delivering(client, order_id):
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    ).status_code == 200


# ---------------------------------------------------------------------------
# 1. 세 경로 모두 도착 메시지를 채팅 세션에 기록한다 (주문당 1회)
# ---------------------------------------------------------------------------

def test_mark_arrived_records_arrival_chat_message_once(client, tmp_store, stub_dk):
    sid = "arr-chat-mark-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)

    first = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["changed"] is True
    assert body["chat_notice_sent"] is True
    notices = _arrival_notices(client, sid)
    assert len(notices) == 1 and notices[0]["role"] == "assistant"

    again = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert again.status_code == 200
    assert again.json()["chat_notice_sent"] is False
    assert len(_arrival_notices(client, sid)) == 1


def test_driver_arrive_records_arrival_chat_message_once(client, tmp_store, stub_dk):
    sid = "arr-chat-driver-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200, arrived.text
    assert arrived.json()["chat_notice_sent"] is True
    notices = _arrival_notices(client, sid)
    assert len(notices) == 1 and notices[0]["role"] == "assistant"

    again = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert again.json()["chat_notice_sent"] is False
    assert len(_arrival_notices(client, sid)) == 1


def test_ping_arrival_records_arrival_chat_message_once(client, tmp_store, stub_dk):
    """🔔 도착 알림(ping-arrival)도 손님 채팅 세션에 '배달기사가 도착했습니다.' 를 1회 기록한다."""
    sid = "arr-chat-ping-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)

    first = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["manual_arrival_ping_count"] == 1
    assert body["chat_notice_sent"] is True
    notices = _arrival_notices(client, sid)
    assert len(notices) == 1 and notices[0]["role"] == "assistant"

    # 다시 알림을 보내도(소리·진동) 채팅 메시지는 중복 저장되지 않는다
    second = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert second.status_code == 200
    assert second.json()["manual_arrival_ping_count"] == 2
    assert second.json()["chat_notice_sent"] is False
    assert len(_arrival_notices(client, sid)) == 1


def test_ping_arrival_then_mark_arrived_does_not_duplicate_chat_message(client, tmp_store, stub_dk):
    sid = "arr-chat-ping-then-mark-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)

    ping = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert ping.status_code == 200 and ping.json()["chat_notice_sent"] is True
    mark = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert mark.status_code == 200
    assert mark.json()["changed"] is True
    assert mark.json()["chat_notice_sent"] is False
    assert len(_arrival_notices(client, sid)) == 1


def test_mark_arrived_then_ping_does_not_duplicate_chat_message(client, tmp_store, stub_dk):
    sid = "arr-chat-mark-then-ping-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)

    assert client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={}).json()["chat_notice_sent"] is True
    ping = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert ping.status_code == 200
    assert ping.json()["chat_notice_sent"] is False
    assert len(_arrival_notices(client, sid)) == 1


def test_arrival_chat_notice_flag_hidden_from_public_order(client, tmp_store, stub_dk):
    sid = "arr-chat-hidden-flag-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    assert client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={}).status_code == 200
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).text
    assert "arrival_chat_notice_sent" not in polled
    stored = tmp_store.get_order(order_id)
    assert stored["arrival_chat_notice_sent"] is True


def test_arrival_chat_notice_flag_migrates_existing_db(tmp_path):
    db_path = tmp_path / "old_orders.db"
    store = orders_mod.OrderStore(str(db_path))
    store.list_push_subscriptions()  # DB 파일·표 생성
    store.close()
    conn = sqlite3.connect(db_path)
    conn.execute("ALTER TABLE orders DROP COLUMN arrival_chat_notice_sent")
    conn.commit()
    conn.close()
    reopened = orders_mod.OrderStore(str(db_path))
    reopened.list_push_subscriptions()
    reopened.close()
    conn = sqlite3.connect(db_path)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
    conn.close()
    assert "arrival_chat_notice_sent" in cols


# ---------------------------------------------------------------------------
# 2. /chat 프론트 — 도착 메시지 수신 시 강제 스크롤 (손님 · 미러 모드)
# ---------------------------------------------------------------------------

def test_chat_html_scroll_to_bottom_force_mode(client):
    html = client.get("/chat").text
    fn = html[html.index("function scrollToBottom(force)"):html.index("function isArrivalNoticeMessage(msg)")]
    assert "if (force) {" in fn
    # 스무스 스크롤(scroll-behavior: smooth)을 무시하고 즉시 맨 아래로 고정
    assert 'list.style.scrollBehavior = "auto";' in fn
    assert "list.scrollTop = list.scrollHeight;" in fn
    # 레이아웃 직후 · 다음 프레임 · 카드가 늦게 커지는 경우까지 다시 고정
    assert "requestAnimationFrame(() => { pin(); requestAnimationFrame(pin); });" in fn
    assert "setTimeout(pin, 160);" in fn
    assert "setTimeout(pin, 420);" in fn


def test_chat_html_polled_arrival_message_renders_even_while_sending_and_force_scrolls(client):
    html = client.get("/chat").text
    assert "function isArrivalNoticeMessage(msg)" in html
    helper = html[html.index("function isArrivalNoticeMessage(msg)"):html.index("function isSessionIdFormat(value)")]
    assert 'msg.role === "assistant"' in helper
    assert 'String(msg.text || "").indexOf("배달기사가 도착했습니다") >= 0' in helper

    fn = html[html.index("function handlePolledMessage(msg)"):html.index("async function pollSessionMessages()")]
    assert "const isArrivalNotice = isArrivalNoticeMessage(msg);" in fn
    # 전송 중(sending)이어도 도착 메시지·5분·7분·10분 무응답 안내는 절대 건너뛰지 않는다
    assert 'if (msg.role === "assistant" && (!sending || isArrivalNotice || isArrival5mNotice || isArrival7mNotice || isArrival10mNotice)) {' in fn
    # 도착 말풍선을 그린 직후 채팅창 맨 아래로 강제 스크롤
    assert "if (isArrivalNotice) scrollToBottom(true);" in fn
    assert fn.index('addMessage("assistant", msg.text') < fn.index("if (isArrivalNotice) scrollToBottom(true);")
    # 전송 중 건너뛴 AI 답변은 lastMessageId 를 올리지 않는다 — user 분기에서만 올리고, 그린 assistant 는 rememberServerMessage 가 올린다
    assert fn.count("lastMessageId = msg.id") == 1
    assert 'if (msg.id > lastMessageId) lastMessageId = msg.id;' in fn
    assert 'if (msg.role === "user") {' in fn


def test_chat_html_mirror_mode_force_scrolls_on_arrival_message(client):
    html = client.get("/chat").text
    mirror = html[html.index("function applyMirrorPayload(data, opts)"):html.index("async function loadMirrorOnce(initial)")]
    assert "let arrivalAdded = false;" in mirror
    assert "if (isArrivalNoticeMessage(m)) arrivalAdded = true;" in mirror
    assert "if (options.scroll !== false && arrivalAdded) scrollToBottom(true);" in mirror
    assert "else if (options.scroll !== false && (added || options.initial)) scrollToBottom();" in mirror


def test_chat_html_ack_buttons_stay_synced_between_card_and_bubble(client):
    html = client.get("/chat").text
    render = html[html.index("function renderTracker()"):html.index("function updateOrderStatusBar(order)")]
    assert "syncArrivalAckButtons();" in render
    bubble_ack = html[html.index("async function ackDriverArrivalFromBubble(btn)"):html.index("// 👋 기사 도착 확인 ('확인했어요')")]
    assert "renderTracker();" in bubble_ack and "syncArrivalAckButtons();" in bubble_ack
    card_ack = html[html.index("async function ackDriverArrival() {"):html.index("// 📋 내 주문 — 진행 중 주문이 있으면")]
    assert "renderTracker();" in card_ack
    # 말풍선 [확인했습니다] 버튼은 '배달기사가 도착했습니다' 말풍선에 붙는다
    add = html[html.index("function addMessage(role, text, products"):html.index("function buildProductCard(p)")]
    assert 'String(text || "").indexOf("배달기사가 도착했습니다") >= 0' in add
    assert "body.appendChild(buildArrivalAckButton());" in add


@pytest.mark.parametrize("path", ["/chat", "/admin", "/driver/WR-20261223-001"])
def test_inline_js_parses_with_esprima_arrival_chat_notice(client, path):
    esprima = pytest.importorskip("esprima")
    import re

    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
