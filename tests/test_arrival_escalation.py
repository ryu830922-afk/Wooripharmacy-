# -*- coding: utf-8 -*-
"""🔔 기사 도착 후 무응답 자동 에스컬레이션 — 5분(알림음+안내+푸시) · 7분(알림음+안내+푸시) · 10분(취소 예고+자동 취소).

- 5분(>=300초) 무응답: 알림음 트리거(+1) + 손님 채팅 안내 1회 + Web Push
- 7분(>=420초, 추가 2분 뒤): 알림음 트리거(+1) + 손님 채팅 안내 1회 + Web Push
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
MSG_7M = "🔔 배달기사 도착 후 7분이 지났습니다. 10분째 무응답 시 배달주문이 취소됩니다."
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


def _session_payload(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()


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
# 3. 7분(추가 2분) 경과 무응답 — 알림음 1회 + 7분 안내 1회 · 중복 폴링 재발송 없음
# ---------------------------------------------------------------------------

def test_7min_unanswered_sends_notice_once_and_rings(client, tmp_store, stub_dk):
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
    assert MSG_7M not in before

    # 추가 2분 뒤(총 7분) — 알림음 + 7분 안내 채팅 메시지가 1회 저장된다
    _backdate_driver_arrived(tmp_store, order_id, 421)
    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is True
    assert order["arrival_notice_10m_sent"] is False
    assert order["manual_arrival_ping_count"] == 2
    after = _assistant_texts(_session_messages(client, sid))
    assert after.count(MSG_5M) == 1
    assert after.count(MSG_7M) == 1
    assert after.index(MSG_5M) < after.index(MSG_7M)

    # 중복 폴링에도 알림음 카운트·메시지 변화 없음
    _poll(client, order_id, token)
    _poll(client, order_id, token)
    stored = tmp_store.get_order(order_id)
    assert stored["manual_arrival_ping_count"] == 2
    assert stored["status"] == "delivering"
    assert _assistant_texts(_session_messages(client, sid)).count(MSG_7M) == 1
    assert len([h for h in stored["history"] if h.get("label") == orders_mod.ARRIVAL_7M_PING_EVENT_LABEL]) == 1


def test_claim_arrival_escalation_7m_stage_has_message_and_ping(client, tmp_store, stub_dk):
    """420초 경과(5분 이미 발송) — claim_arrival_escalation 이 7분 단계를 message=ARRIVAL_7M_CHAT_MESSAGE · ping=True 로 돌려준다."""
    sid = "arr-esc-0003c"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 301)
    first = tmp_store.claim_arrival_escalation(order_id)
    assert first is not None
    assert [s["stage"] for s in first["stages"]] == ["5m"]
    assert first["stages"][0]["message"] == orders_mod.ARRIVAL_5M_CHAT_MESSAGE

    _backdate_driver_arrived(tmp_store, order_id, 421)
    claimed = tmp_store.claim_arrival_escalation(order_id)
    assert claimed is not None
    assert [s["stage"] for s in claimed["stages"]] == ["7m"]
    stage = claimed["stages"][0]
    assert stage["message"] == orders_mod.ARRIVAL_7M_CHAT_MESSAGE == MSG_7M
    assert stage["ping"] is True
    assert claimed["ping_count"] == 2
    assert claimed["auto_cancelled"] is False


def test_7min_jump_from_zero_sends_5m_notice_and_rings_twice_once(client, tmp_store, stub_dk):
    """5분 폴링이 없었어도 7분 시점 첫 폴링이면 5분·7분 안내 1회씩 + 알림음 2회(5분·7분)가 1회씩만 처리된다."""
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
    assert texts.count(MSG_7M) == 1
    assert texts.index(MSG_5M) < texts.index(MSG_7M)
    assert MSG_10M not in texts
    _poll(client, order_id, token)
    assert tmp_store.get_order(order_id)["manual_arrival_ping_count"] == 2
    assert _assistant_texts(_session_messages(client, sid)).count(MSG_7M) == 1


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


def test_10min_auto_cancel_chat_message_has_connect_staff_button(client, tmp_store, stub_dk):
    """10분 무응답 자동 취소 안내 말풍선에는 [약국직원연결] 버튼만 붙는다 (action_buttons: connect_staff)."""
    import server as server_mod

    sid = "arr-esc-0004c"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 601)

    order = _poll(client, order_id, token)
    assert order["status"] == "cancelled"
    assert order["arrival_auto_cancelled"] is True

    msgs = _session_messages(client, sid)
    ten = [m for m in msgs if m.get("role") == "assistant" and m.get("text") == MSG_10M]
    assert len(ten) == 1
    buttons = ten[0].get("action_buttons") or []
    assert buttons == [{"id": "connect_staff", "label": "약국직원연결"}]
    assert buttons[0]["id"] == "connect_staff"
    assert buttons[0]["label"] == "약국직원연결"
    # 5분·7분 안내 말풍선에는 버튼이 붙지 않는다
    for m in msgs:
        if m.get("role") == "assistant" and m.get("text") in (MSG_5M, MSG_7M):
            assert (m.get("action_buttons") or []) == []

    # [약국직원연결] 버튼 클릭(action:"connect_staff") → 직원 연결(needs_staff · unread +1)이 그대로 동작한다
    server_mod.chat_session_store.set_staff_takeover(sid, False)
    resp = client.post(
        "/api/chat",
        json={"session_id": sid, "messages": [{"role": "user", "content": "약국직원연결"}], "action": "connect_staff"},
    )
    assert resp.status_code == 200, resp.text
    sess = server_mod.chat_session_store.get_session(sid)
    assert sess["needs_staff"] is True
    assert sess["unread_by_staff"] >= 1


def test_session_messages_reports_arrival_auto_cancelled_flag(client, tmp_store, stub_dk):
    """GET /api/chat/session/{sid}/messages — 자동 취소만 arrival_auto_cancelled=True (진행 중·수동 취소는 False)."""
    sid_active = "arr-esc-0004d"
    created = _create(client, session_id=sid_active)
    _to_delivering(client, created["order_id"])
    _arrive(client, tmp_store, created["order_id"])
    assert _session_payload(client, sid_active)["arrival_auto_cancelled"] is False

    _backdate_driver_arrived(tmp_store, created["order_id"], 601)
    _poll(client, created["order_id"], created["order_token"])
    data = _session_payload(client, sid_active)
    assert data["latest_order_status"] == "cancelled"
    assert data["arrival_auto_cancelled"] is True

    # 일반 수동 취소(재고소진)는 arrival_auto_cancelled=False — 기존처럼 재주문 가능
    sid_manual = "arr-esc-0004e"
    created2 = _create(client, session_id=sid_manual)
    _admin_login(client)
    resp = client.post(
        f"/api/admin/orders/{created2['order_id']}/status", json={"status": "cancelled", "reason": "재고소진"}
    )
    assert resp.status_code == 200, resp.text
    manual = _session_payload(client, sid_manual)
    assert manual["latest_order_status"] == "cancelled"
    assert manual["arrival_auto_cancelled"] is False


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
    assert "도착 후 7분이 지났습니다" in html
    assert "function isArrival7mNoticeMessage(msg)" in html
    assert "function fireArrival7mAlertFromChatMessage()" in html
    assert "function playArrivalAlert()" in html
    assert "arrival_notice_5m_sent" in html
    assert "arrival_ping_7m_sent" in html
    assert "arrival_notice_10m_sent" in html
    assert "arrival_unanswered_10m" in html
    # 7분 단계도 알림음+안내+푸시 — 주문 폴링과 같은 키로 중복 울림 방지
    assert 'fireArrivalAutoAlert(orderId, "7m");' in html
    assert "syncArrivalAckAfterCustomerMessage" in html


def test_chat_page_detects_7m_arrival_notice_message(client):
    html = client.get("/chat").text
    start = html.index("function isArrival7mNoticeMessage(msg) {")
    end = html.index("}", start)
    helper = html[start:end]
    assert 'msg.role === "assistant"' in helper
    assert 'indexOf("도착 후 7분이 지났습니다") >= 0' in helper
    # 서버가 저장하는 7분 안내 문구가 감지 부분문자열을 포함한다
    assert "도착 후 7분이 지났습니다" in orders_mod.ARRIVAL_7M_CHAT_MESSAGE
    assert orders_mod.ARRIVAL_7M_CHAT_MESSAGE == MSG_7M
    # 7분 채팅 안내 수신 시 3초 긴급 알람 + 7분 팝업 (주문 폴링과 같은 키로 중복 방지)
    fn_start = html.index("function fireArrival7mAlertFromChatMessage() {")
    fn_end = html.index("// 👋 기사 도착 후 손님이 채팅 메시지를 보내면", fn_start)
    fn = html[fn_start:fn_end]
    assert "if (mirror.active) return;" in fn
    assert "customer_arrival_ack_at" in fn
    assert 'status === "completed" || status === "cancelled"' in fn
    assert 'fireArrivalAutoAlert(orderId, "7m");' in fn


def test_chat_page_locks_menu_and_schedule_when_arrival_auto_cancelled(client):
    """🚨 10분 무응답 자동 취소 — 전체메뉴보기·예약주문·주문서를 잠그고 '여기를 눌러 주문하세요 ↓' 배지를 숨긴다."""
    html = client.get("/chat").text
    assert "let arrivalAutoCancelLocked = false;" in html
    assert "function isArrivalAutoCancelLocked()" in html
    assert "function applyArrivalAutoCancelState(flag, orderId)" in html
    assert "function isArrival10mNoticeMessage(msg)" in html
    assert "ARRIVAL_AUTO_CANCEL_LOCK_TIP" in html

    # 📋 전체메뉴보기 — 자동 취소 잠금이면 차단 + '여기를 눌러 주문하세요 ↓' 배지 숨김
    menu_blocked = html[html.index("function isMenuBlockedByOrder()"):html.index("function syncMenuOrderButton()")]
    assert "if (isArrivalAutoCancelLocked()) return true;" in menu_blocked
    menu_sync = html[html.index("function syncMenuOrderButton()"):html.index("// 📅 [예약주문]")]
    assert 'const badge = $("menuHintBadge");' in menu_sync
    assert 'if (badge) badge.classList.add("hidden");' in menu_sync

    # 📅 예약주문 · 👋 다음에 주문할게요 — 자동 취소 잠금이면 disabled + 회색 locked + aria-disabled
    quick = html[html.index("function syncQuickOrderButtons()"):html.index("// 🚚 주문 진행 중 — 전체메뉴보기 버튼을 회색으로")]
    assert "const autoCancelLocked = isArrivalAutoCancelLocked();" in quick
    lock_block = quick[quick.index("if (autoCancelLocked) {"):quick.index("// 🕗 배달 가능 시간")]
    assert "btn.disabled = true;" in lock_block
    assert 'btn.classList.add("locked");' in lock_block
    assert 'btn.setAttribute("aria-disabled", "true");' in lock_block

    # 클릭 가드 — 예약주문 · 나가기 · 주문서 · 주문 접수
    sched = html[html.index("function openScheduleModal()"):html.index("function closeScheduleModal()")]
    assert "if (isArrivalAutoCancelLocked()) { toast(ARRIVAL_AUTO_CANCEL_LOCK_TIP); return; }" in sched
    leave = html[html.index("async function leaveChat()"):html.index("function handlePolledMessage(msg)")]
    assert "if (isArrivalAutoCancelLocked()) { toast(ARRIVAL_AUTO_CANCEL_LOCK_TIP); return; }" in leave
    drawer = html[html.index("function openDrawer()"):html.index("function closeDrawer()")]
    assert "if (isArrivalAutoCancelLocked()) { toast(ARRIVAL_AUTO_CANCEL_LOCK_TIP); return; }" in drawer
    submit = html[html.index("async function submitOrder()"):html.index("// ➕ 약 추가 모드 접수")]
    assert "if (isArrivalAutoCancelLocked()) { showFormError(ARRIVAL_AUTO_CANCEL_LOCK_TIP); return; }" in submit

    # 세션 폴링·복원 응답의 arrival_auto_cancelled 로도 잠금 · 새 세션 초기화 시 해제
    poll = html[html.index("async function pollSessionMessages()"):html.index("async function restoreChatSession(")]
    assert "applyArrivalAutoCancelState(data.arrival_auto_cancelled === true, data.latest_order_id);" in poll
    restore = html[html.index("async function restoreChatSession("):html.index("// 🧾 주문접수 안내 말풍선")]
    assert "applyArrivalAutoCancelState(data.arrival_auto_cancelled === true, data.latest_order_id);" in restore
    reset = html[html.index("function resetToFreshSession(opts) {"):html.index("// 서버가 알려 준 세션 정보")]
    assert "arrivalAutoCancelLocked = false;" in reset

    # 페이지를 다시 열어도 자동 취소된 세션은 새 세션으로 지우지 않는다 (일반 수동 취소는 그대로 초기화)
    finished = html[html.index("function isFinishedChatSession(data, msgs) {"):html.index("function updateStaffTakeover(flag)")]
    assert "if (data && data.arrival_auto_cancelled === true) return false;" in finished
    assert finished.index("if (data && data.arrival_auto_cancelled === true) return false;") < finished.index(
        'if (latestStatus === "completed" || latestStatus === "cancelled") return true;'
    )
    set_reset = html[html.index("function setResetSessionOnLoad() {"):html.index("function takeResetSessionFlag() {")]
    assert "if (isArrivalAutoCancelLocked()) return;" in set_reset

    # 10분 자동 취소 안내 말풍선을 받으면 즉시 잠금 · [약국직원연결] 버튼은 그대로 누를 수 있다
    fn = html[html.index("function handlePolledMessage(msg) {"):html.index("async function pollSessionMessages()")]
    assert "const isArrival10mNotice = isArrival10mNoticeMessage(msg);" in fn
    ten_block = fn[fn.index("} else if (isArrival10mNotice) {"):fn.index("} else if (!isArrivalNotice) {")]
    assert "scrollToBottom(true);" in ten_block
    assert "applyArrivalAutoCancelState(true);" in ten_block
    assert 'if (actionId === ACTION_BUTTON_CONNECT_STAFF_ACTION) {' in html
    assert "sendMessage(ACTION_BUTTON_CONNECT_STAFF_TEXT, { action: ACTION_BUTTON_CONNECT_STAFF_ACTION });" in html
    # 자동 취소된 주문 추적에서도 잠금 상태 유지 (handleTrackerFinished · pollOrder)
    handle = html[html.index("function handleTrackerFinished(order) {"):html.index("let trackerCheckedAt")]
    assert "if (status === \"cancelled\" && order && order.arrival_auto_cancelled === true) {" in handle
    assert "arrivalAutoCancelLocked = true;" in handle
    poll_order = html[html.index("async function pollOrder() {"):html.index("// ---- 🛵 배달 기사 실시간 위치")]
    assert "if (data.order && data.order.arrival_auto_cancelled === true) applyArrivalAutoCancelState(true, data.order.order_id);" in poll_order


def test_admin_page_has_10min_unanswered_badge_and_cancel_button(client):
    html = client.get("/admin").text
    assert "arrival_unanswered_10m" in html
    assert "arrival_auto_cancelled" in html
    assert "🚨 10분 무응답 — 취소 사유(무응답) 확인 필요" in html
    assert "주문 취소(무응답)" in html
    assert "arrival-10m-badge" in html


def test_chat_quick_order_buttons_disabled_while_order_in_progress(client):
    """주문 진행 중에는 하단 2버튼(예약주문·다음에) + 전체메뉴보기 버튼 비활성화, 종료·없음이면 재활성화."""
    html = client.get("/chat").text
    assert "function isOrderInProgress()" in html
    assert "function syncQuickOrderButtons()" in html
    assert "주문 진행 중에는 이용할 수 없어요" in html
    assert '["scheduleOrderBtn", "leaveChatBtn"].forEach' in html
    assert "btn.disabled = busy;" in html
    assert 'btn.classList.toggle("locked", busy);' in html
    assert ".menu-quick-btn:disabled, .menu-quick-btn.locked" in html
    # 진행 중 판정 — 활성 상태 4개(pending/preparing/delivering/ready_for_pickup) + 주문 접수 직후 트래커 열린 상태
    fn = html[html.index("function isOrderInProgress()"):html.index("function syncQuickOrderButtons()")]
    assert "if (!tracker.orderId || !tracker.token) return false;" in fn
    assert "if (!order) return true;" in fn
    assert "return isActiveOrderStatus(order.status);" in fn
    # 2버튼 클릭 핸들러 내부 가드 (지금 주문할게요 버튼은 2026-12-24 제거)
    assert "function handleOrderNow" not in html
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
    assert 'id="orderNowBtn"' not in html and 'id="scheduleOrderBtn"' in html and 'id="leaveChatBtn"' in html


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima_arrival_escalation(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
