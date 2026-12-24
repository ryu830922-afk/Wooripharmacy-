# -*- coding: utf-8 -*-
"""🔔 기사 도착 후 무응답 자동 에스컬레이션 — 5분(알림음+안내) · 7분(알림음만) · 10분(취소 예고+자동 취소).

- 5분(>=300초) 무응답: 알림음 트리거(+1) + 손님 채팅 안내 1회
- 7분(>=420초, 추가 2분 뒤): 알림음 트리거(+1)만 — 채팅 메시지 없음
- 10분(>=600초): 손님 채팅 취소 예고 안내 1회 + 주문 자동 취소(status=cancelled · cancel_reason=무응답)
  + order_events '자동 취소 (10분 무응답)' + /admin 빨간 배지
- 응답 인정(확인했습니다 클릭 · 채팅 메시지 · 배달 완료 · 취소) 하나라도 있으면 이후 단계 전부 즉시 중단.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import orders as orders_mod

VN_TZ = orders_mod.VN_TZ
MSG_5M = "🔔 배달기사 도착 후 5분이 지났습니다. 10분 이상 지연 시 배달주문 취소됩니다."
MSG_10M = "🚨 10분째 무응답으로 인해 배달 주문 취소하겠습니다. 재주문 시 배달료 추가 청구됩니다."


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


def _set_order_fields(store, order_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute(f"UPDATE orders SET {sets} WHERE order_id = ?", list(fields.values()) + [order_id])
        conn.commit()
    finally:
        conn.close()


def _backdate_driver_arrived(store, order_id, seconds_ago):
    old = (datetime.now(VN_TZ) - timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
    _set_order_fields(store, order_id, driver_arrived_at=old)


def _arrive(client, store, order_id):
    dtoken = store.get_order(order_id)["driver_token"]
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _session_messages(client, session_id, after_id=0):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": after_id})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _assistant_texts(messages):
    return [m["text"] for m in messages if m.get("role") == "assistant"]


def _poll(client, order_id, token):
    resp = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


def _to_delivering(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    )
    assert resp.status_code == 200, resp.text


def _auto_cancel_events(store, order_id):
    return [
        h for h in store.get_order(order_id)["history"] if h.get("label") == orders_mod.ARRIVAL_AUTO_CANCEL_EVENT_LABEL
    ]


# ---------------------------------------------------------------------------
# 1. 4분 — 아직 아무것도 보내지 않는다
# ---------------------------------------------------------------------------


def test_before_5_minutes_no_notice_no_ping(client, tmp_store, stub_dk):
    sid = "arr-esc-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 240)

    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["arrival_notice_5m_sent"] is False
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    assert order["arrival_unanswered_5m"] is False
    assert order["manual_arrival_ping_count"] == 0
    texts = _assistant_texts(_session_messages(client, sid))
    assert MSG_5M not in texts and MSG_10M not in texts


# ---------------------------------------------------------------------------
# 2. 5분 경과 무응답 — 알림음 1회 + 5분 안내 1회 · 중복 폴링 재발송 없음
# ---------------------------------------------------------------------------


def test_5min_unanswered_sends_notice_once_and_rings(client, tmp_store, stub_dk):
    sid = "arr-esc-0002"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 301)

    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    assert order["arrival_unanswered_5m"] is True
    assert order["manual_arrival_ping_count"] == 1
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(MSG_5M) == 1
    assert MSG_10M not in texts

    # 중복 폴링(고객 주문 조회 · 사장님 주문판 · 세션 메시지)에도 재발송 없음
    _poll(client, order_id, token)
    _admin_login(client)
    client.get("/api/admin/orders")
    _session_messages(client, sid)
    _session_messages(client, sid)
    stored = tmp_store.get_order(order_id)
    assert stored["manual_arrival_ping_count"] == 1
    assert _assistant_texts(_session_messages(client, sid)).count(MSG_5M) == 1
    assert len([h for h in stored["history"] if h.get("label") == orders_mod.ARRIVAL_5M_NOTICE_EVENT_LABEL]) == 1


# ---------------------------------------------------------------------------
# 3. 7분(추가 2분) 경과 무응답 — 알림음 1회만 · 채팅 메시지 없음
# ---------------------------------------------------------------------------


def test_7min_unanswered_rings_only_without_chat_message(client, tmp_store, stub_dk):
    sid = "arr-esc-0003"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)

    _backdate_driver_arrived(tmp_store, order_id, 301)
    order = _poll(client, order_id, token)
    assert order["manual_arrival_ping_count"] == 1
    before = _assistant_texts(_session_messages(client, sid))
    assert before.count(MSG_5M) == 1

    # 추가 2분 뒤(총 7분) — 알림음만 울리고 채팅 메시지는 보내지 않는다
    _backdate_driver_arrived(tmp_store, order_id, 421)
    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is True
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 2
    after = _assistant_texts(_session_messages(client, sid))
    assert after == before  # 새 채팅 메시지 없음

    # 중복 폴링에도 알림음 카운트·메시지 변화 없음
    _poll(client, order_id, token)
    _poll(client, order_id, token)
    stored = tmp_store.get_order(order_id)
    assert stored["manual_arrival_ping_count"] == 2
    assert stored["status"] == "delivering"
    assert _assistant_texts(_session_messages(client, sid)) == before
    assert len([h for h in stored["history"] if h.get("label") == orders_mod.ARRIVAL_7M_PING_EVENT_LABEL]) == 1


def test_7min_jump_from_zero_sends_5m_notice_and_rings_twice_once(client, tmp_store, stub_dk):
    """5분 폴링이 없었어도 7분 시점 첫 폴링이면 5분 안내 1회 + 알림음 2회(5분·7분)가 1회씩만 처리된다."""
    sid = "arr-esc-0003b"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 421)

    order = _poll(client, order_id, token)
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is True
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 2
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(MSG_5M) == 1
    assert MSG_10M not in texts
    _poll(client, order_id, token)
    assert tmp_store.get_order(order_id)["manual_arrival_ping_count"] == 2


# ---------------------------------------------------------------------------
# 4. 10분 경과 무응답 — 취소 예고 안내 1회 + 자동 취소(사유: 무응답)
# ---------------------------------------------------------------------------


def test_10min_unanswered_sends_cancel_notice_and_auto_cancels(client, tmp_store, stub_dk):
    sid = "arr-esc-0004"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 601)

    order = _poll(client, order_id, token)
    assert order["status"] == "cancelled"
    assert order["status_label"] == "취소"
    assert order["cancel_reason"] == "무응답"
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is True
    assert order["arrival_notice_10m_sent"] is True
    assert order["arrival_auto_cancelled"] is True
    assert order["arrival_unanswered_5m"] is False
    assert order["manual_arrival_ping_count"] == 2  # 5분 + 7분 알림음

    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(MSG_5M) == 1
    assert texts.count(MSG_10M) == 1
    events = _auto_cancel_events(tmp_store, order_id)
    assert len(events) == 1
    assert events[0].get("status") == "cancelled"

    # 중복 폴링 — 추가 메시지·이벤트·상태 변화 없음
    _poll(client, order_id, token)
    # [주문 취소건] 탭은 취소한 날(베트남 날짜)이 오늘인 취소 주문만 보여 준다 —
    # 자동 취소는 실제 시계(datetime.now)로 기록되므로, 테스트가 고정한 오늘(2026-12-21)에 맞춰 취소 이력 시각을 맞춘다.
    conn = sqlite3.connect(tmp_store.db_path, timeout=10)
    try:
        conn.execute(
            "UPDATE order_events SET at = ? WHERE order_id = ? AND status = 'cancelled'",
            ("2026-12-21T09:59:00+07:00", order_id),
        )
        conn.commit()
    finally:
        conn.close()
    _admin_login(client)
    cards = client.get("/api/admin/orders").json()["orders"]
    card = [o for o in cards if o["order_id"] == order_id][0]
    assert card["status"] == "cancelled"
    assert card["cancel_reason"] == "무응답"
    assert card["arrival_auto_cancelled"] is True
    assert card["arrival_notice_10m_sent"] is True
    _session_messages(client, sid)
    stored = tmp_store.get_order(order_id)
    assert len(_auto_cancel_events(tmp_store, order_id)) == 1
    assert _assistant_texts(_session_messages(client, sid)).count(MSG_10M) == 1
    assert stored["manual_arrival_ping_count"] == 2


def test_delivering_manual_cancel_is_still_blocked(client, tmp_store, stub_dk):
    """기존 '배달 출발 이후 수동 취소 불가' 정책은 그대로 — 10분 무응답 자동 취소만 예외."""
    created = _create(client, session_id="arr-esc-0004b")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "cancelled", "reason": "무응답"}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "invalid_transition"


# ---------------------------------------------------------------------------
# 5. 응답 인정 — 하나라도 있으면 이후 단계 전부 즉시 중단 (자동 취소도 절대 안 함)
# ---------------------------------------------------------------------------


def test_customer_chat_message_after_arrival_blocks_escalation(client, tmp_store, stub_dk):
    import server as server_mod

    sid = "arr-esc-0005"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 350)

    server_mod.chat_session_store.ensure_session(sid)
    server_mod.chat_session_store.set_staff_takeover(sid, True)
    chat = client.post(
        "/api/chat", json={"session_id": sid, "messages": [{"role": "user", "content": "내려갑니다"}]}
    )
    assert chat.status_code == 200, chat.text
    assert tmp_store.get_order(order_id)["customer_arrival_ack_at"] != ""

    # 10분을 넘겨도 자동 안내·자동 취소 없음
    _backdate_driver_arrived(tmp_store, order_id, 650)
    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["cancel_reason"] == ""
    assert order["arrival_notice_5m_sent"] is False
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 0
    texts = _assistant_texts(_session_messages(client, sid))
    assert MSG_5M not in texts and MSG_10M not in texts
    assert _auto_cancel_events(tmp_store, order_id) == []


def test_ack_arrival_click_blocks_escalation(client, tmp_store, stub_dk):
    sid = "arr-esc-0006"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 350)

    ack = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert ack.status_code == 200 and ack.json()["changed"] is True

    _backdate_driver_arrived(tmp_store, order_id, 650)
    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["customer_arrival_ack_at"] != ""
    assert order["arrival_notice_5m_sent"] is False
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 0
    texts = _assistant_texts(_session_messages(client, sid))
    assert MSG_5M not in texts and MSG_10M not in texts


def test_completed_order_blocks_escalation(client, tmp_store, stub_dk):
    sid = "arr-esc-0007"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 350)

    dtoken = tmp_store.get_order(order_id)["driver_token"]
    done = client.post(f"/api/driver/{order_id}/complete", json={"token": dtoken})
    assert done.status_code == 200, done.text
    assert done.json()["order"]["status"] == "completed"

    _backdate_driver_arrived(tmp_store, order_id, 650)
    order = _poll(client, order_id, token)
    assert order["status"] == "completed"
    assert order["cancel_reason"] == ""
    assert order["arrival_notice_5m_sent"] is False
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 0
    texts = _assistant_texts(_session_messages(client, sid))
    assert MSG_5M not in texts and MSG_10M not in texts
    assert _auto_cancel_events(tmp_store, order_id) == []


def test_cancelled_order_blocks_escalation(client, tmp_store, stub_dk):
    sid = "arr-esc-0008"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    _arrive(client, tmp_store, order_id)
    cancelled = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "cancelled", "reason": "재고소진"}
    )
    assert cancelled.status_code == 200, cancelled.text

    _backdate_driver_arrived(tmp_store, order_id, 650)
    order = _poll(client, order_id, token)
    assert order["status"] == "cancelled"
    assert order["cancel_reason"] == "재고소진"
    assert order["arrival_notice_5m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    texts = _assistant_texts(_session_messages(client, sid))
    assert MSG_10M not in texts
    assert _auto_cancel_events(tmp_store, order_id) == []


# ---------------------------------------------------------------------------
# 6. 트리거 경로 — 세션 메시지 폴링 · 사장님 주문판 폴링
# ---------------------------------------------------------------------------


def test_chat_messages_poll_triggers_escalation(client, tmp_store, stub_dk):
    sid = "arr-esc-0010"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 301)

    msgs = _session_messages(client, sid)
    assert _assistant_texts(msgs).count(MSG_5M) == 1
    assert tmp_store.get_order(order_id)["manual_arrival_ping_count"] == 1

    _backdate_driver_arrived(tmp_store, order_id, 601)
    msgs = _session_messages(client, sid)
    assert _assistant_texts(msgs).count(MSG_10M) == 1
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "cancelled"
    assert stored["cancel_reason"] == "무응답"


def test_admin_orders_poll_triggers_5m_notice(client, tmp_store, stub_dk):
    sid = "arr-esc-0011"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 301)

    _admin_login(client)
    cards = client.get("/api/admin/orders").json()["orders"]
    card = [o for o in cards if o["order_id"] == order_id][0]
    assert card["arrival_notice_5m_sent"] is True
    assert card["arrival_unanswered_5m"] is True
    assert card["manual_arrival_ping_count"] == 1
    assert _assistant_texts(_session_messages(client, sid)).count(MSG_5M) == 1


# ---------------------------------------------------------------------------
# 7. 자동 마이그레이션 — 기존 DB 에도 3개 컬럼이 더해진다
# ---------------------------------------------------------------------------


def test_escalation_columns_migrate_existing_db(tmp_path):
    db_path = tmp_path / "old_orders.db"
    store = orders_mod.OrderStore(str(db_path))
    created, _order = store.create_order(
        {
            "customer_name": "홍길동",
            "phone": "090 123 4567",
            "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
            "payment_method": "bank_transfer",
            "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
            "subtotal_vnd": 105000,
        }
    )
    order_id = created["order_id"]
    driver_token = store.get_order(order_id)["driver_token"]
    store.mark_driver_arrived(order_id, driver_token)  # type: ignore[arg-type]
    old = (datetime.now(VN_TZ) - timedelta(seconds=301)).isoformat(timespec="seconds")
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE orders SET driver_arrived_at = ? WHERE order_id = ?", (old, order_id))
    conn.execute("ALTER TABLE orders DROP COLUMN arrival_notice_5m_sent")
    conn.execute("ALTER TABLE orders DROP COLUMN arrival_ping_7m_sent")
    conn.execute("ALTER TABLE orders DROP COLUMN arrival_notice_10m_sent")
    conn.commit()
    conn.close()

    migrated = orders_mod.OrderStore(str(db_path))
    claimed = migrated.claim_arrival_escalation(order_id)
    assert claimed is not None
    assert [s["stage"] for s in claimed["stages"]] == ["5m"]
    order = migrated.get_order(order_id)
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 1


# ---------------------------------------------------------------------------
# 8. 화면(HTML) — /chat 자동 알림음·안내 · /admin 10분 무응답 빨간 배지
# ---------------------------------------------------------------------------


def test_chat_page_has_arrival_escalation_alert(client):
    html = client.get("/chat").text
    assert MSG_5M in html
    assert MSG_10M in html
    assert "function playArrivalAlert()" in html
    assert "arrival_notice_5m_sent" in html
    assert "arrival_ping_7m_sent" in html
    assert "arrival_notice_10m_sent" in html
    assert "arrival_unanswered_10m" in html
    # 7분 단계는 알림음만 — 채팅 메시지 없음 안내
    assert "7분 단계는 알림음만 — 채팅 메시지는 보내지 않는다" in html
    assert "syncArrivalAckAfterCustomerMessage" in html


def test_admin_page_has_10min_unanswered_badge_and_cancel_button(client):
    html = client.get("/admin").text
    assert "arrival_unanswered_10m" in html
    assert "arrival_auto_cancelled" in html
    assert "🚨 10분 무응답 — 취소 사유(무응답) 확인 필요" in html
    assert "주문 취소(무응답)" in html
    assert "arrival-10m-badge" in html


def test_chat_quick_order_buttons_disabled_while_order_in_progress(client):
    """주문 진행 중에는 하단 3버튼(지금 주문·예약주문·다음에) 비활성화, 종료·없음이면 재활성화."""
    html = client.get("/chat").text
    assert "function isOrderInProgress()" in html
    assert "function syncQuickOrderButtons()" in html
    assert "주문 진행 중에는 이용할 수 없어요" in html
    assert '["orderNowBtn", "scheduleOrderBtn", "leaveChatBtn"].forEach' in html
    assert "btn.disabled = busy;" in html
    assert 'btn.classList.toggle("locked", busy);' in html
    assert ".menu-quick-btn:disabled, .menu-quick-btn.locked" in html
    # 진행 중 판정 — 활성 상태 4개(pending/preparing/delivering/ready_for_pickup) + 주문 접수 직후 트래커 열린 상태
    fn = html[html.index("function isOrderInProgress()"):html.index("function syncQuickOrderButtons()")]
    assert "if (!tracker.orderId || !tracker.token) return false;" in fn
    assert "if (!order) return true;" in fn
    assert "return isActiveOrderStatus(order.status);" in fn
    # 3버튼 클릭 핸들러 내부 가드
    now_block = html[html.index("function handleOrderNow()"):html.index("function openScheduleModal()")]
    assert "if (isOrderInProgress()) return;" in now_block
    sched_block = html[html.index("function openScheduleModal()"):html.index("function closeScheduleModal()")]
    assert "if (isOrderInProgress()) return;" in sched_block
    leave_block = html[html.index("async function leaveChat()"):html.index("function handlePolledMessage(")]
    assert "if (isOrderInProgress()) return;" in leave_block
    # renderTracker·startTracker·stopTracker·404 정리·초기화에서 동기화 호출
    render_block = html[html.index("function renderTracker()"):html.index("function updateOrderStatusBar(order)")]
    assert "syncQuickOrderButtons();" in render_block
    start_block = html[html.index("function startTracker("):html.index("function stopTracker(")]
    assert "syncQuickOrderButtons();" in start_block
    stop_block = html[html.index("function stopTracker("):html.index("function hideTrackerForAddMedicine(")]
    assert "syncQuickOrderButtons();" in stop_block
    # 자유 채팅 입력·추가 약 구매 버튼은 그대로 유지
    assert 'id="chatInput"' in html and 'id="trAddBtn"' in html
    assert 'id="orderNowBtn"' in html and 'id="scheduleOrderBtn"' in html and 'id="leaveChatBtn"' in html


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima_arrival_escalation(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
