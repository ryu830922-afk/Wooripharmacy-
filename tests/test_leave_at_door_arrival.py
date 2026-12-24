# -*- coding: utf-8 -*-
"""📦 맡겨주세요(leave_at_door) 주문 도착 처리 — 도착 확인 팝업·2버튼 없이 '맡겼습니다 빠른 픽업 부탁드립니다' 안내만.

연욱님 요청(2026-12-24):
"맡겨주세요 선택하면 기사공유창에 도착후에 위치사진 전송때 주문장소가 맞습니다 / 주문장소가 아니에요
 팝업창 뜨지 않도록하고 맡겼습니다 빠른 픽업 부탁드립니다 안내멘트만 채팅창에 메세지보내줘"

- 맡겨주세요(leave_at_door) 도착/위치 사진 업로드 → 손님 채팅에 '맡겼습니다 빠른 픽업 부탁드립니다' 1회만 기록
  ('배달기사가 도착했습니다.' 도착 확인 문구·2버튼 없음, arrival_chat_notice_sent 플래그로 중복 방지)
- 맡겨주세요 주문은 5·7·10분 무응답 에스컬레이션·자동 취소 대상에서 제외 (문 앞에 두고 갔으므로)
- /chat: #statusPopupModal 도착 확인 팝업·인라인 카드/말풍선 2버튼 숨김, 브라우저 알림·토스트 본문도 같은 안내 문구
- 직접 받을게요(direct) 주문은 기존 동작(팝업·2버튼·5·7·10분 에스컬레이션·푸시 본문) 100% 유지
"""

from __future__ import annotations

import base64
import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import orders as orders_mod
import server as server_mod

VN_TZ = orders_mod.VN_TZ
LEAVE_MSG = orders_mod.LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE
MSG_5M = orders_mod.ARRIVAL_5M_CHAT_MESSAGE
MSG_10M = orders_mod.ARRIVAL_10M_CHAT_MESSAGE
TINY_PHOTO = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 120).decode("ascii")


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


def _to_delivering(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    )
    assert resp.status_code == 200, resp.text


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


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _assistant_texts(messages):
    return [m["text"] for m in messages if m.get("role") == "assistant"]


def _poll(client, order_id, token):
    resp = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


@pytest.fixture
def captured_push(monkeypatch):
    calls = []

    def fake_push(order_id, title, body, *, url="/chat", tag=""):
        calls.append({"order_id": order_id, "title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server_mod, "_push_order", fake_push)
    return calls


def _leave_order(client, sid, **overrides):
    payload = {"session_id": sid, "handoff_type": "leave_at_door", "room_number": "I동 502호"}
    payload.update(overrides)
    created = _create(client, **payload)
    return created["order_id"], created["order_token"]


# ---------------------------------------------------------------------------
# 1. 기사 도착 — 맡겨주세요 안내 문구만 1회, 도착 확인 문구·2버튼 없음
# ---------------------------------------------------------------------------

def test_leave_at_door_driver_arrive_sends_only_leave_notice_once(client, tmp_store, stub_dk, captured_push):
    sid = "leave-arrive-0001"
    order_id, token = _leave_order(client, sid)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["changed"] is True
    assert body["chat_notice_sent"] is True
    assert body["driver_arrived_at"] != ""

    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(LEAVE_MSG) == 1
    assert not any("배달기사가 도착했습니다" in t for t in texts)
    assert MSG_5M not in texts and MSG_10M not in texts

    # 같은 도착 요청을 다시 보내도 채팅·푸시 중복 없음
    again = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    assert _assistant_texts(_session_messages(client, sid)).count(LEAVE_MSG) == 1

    # 도착 푸시 본문도 '맡겼습니다 빠른 픽업 부탁드립니다' 로 맞춘다
    arrived_pushes = [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert len(arrived_pushes) == 1
    assert arrived_pushes[0]["body"] == f"{order_id} {LEAVE_MSG}"
    assert arrived_pushes[0]["url"] == "/chat"

    # 손님 조회 응답에는 맡겨주세요(handoff_type) 가 그대로 내려온다
    polled = _poll(client, order_id, token)
    assert polled["handoff_type"] == "leave_at_door"
    assert polled["status"] == "delivering"
    assert polled["arrival_unanswered_5m"] is False


def test_leave_at_door_driver_arrive_chat_notice_is_not_driver_arrived_message(client, tmp_store, stub_dk):
    sid = "leave-arrive-0002"
    order_id, _token = _leave_order(client, sid)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200

    texts = _assistant_texts(_session_messages(client, sid))
    # 도착 확인 2버튼이 붙는 문구('배달기사가 도착했습니다')는 남기지 않는다
    assert not any(orders_mod.is_driver_arrived_chat_message(t) for t in texts)
    assert any(orders_mod.is_arrival_notice_chat_message(t) for t in texts)
    assert orders_mod.is_driver_arrived_chat_message(LEAVE_MSG) is False
    assert orders_mod.is_arrival_notice_chat_message(LEAVE_MSG) is True
    assert orders_mod.driver_arrived_chat_message("2026-12-24T10:00:00+07:00", handoff_type="leave_at_door") == LEAVE_MSG
    assert orders_mod.driver_arrived_chat_message("2026-12-24T10:00:00+07:00", handoff_type="direct") == (
        "배달기사가 도착했습니다. (도착 10:00)"
    )


# ---------------------------------------------------------------------------
# 2. 위치 사진 업로드 — 도착 후 사진: 채팅 중복 없음 · 사진 저장 · 도착 전 사진: 안내 1회
# ---------------------------------------------------------------------------

def test_leave_at_door_photo_after_arrive_does_not_duplicate_chat_message(client, tmp_store, stub_dk, captured_push):
    sid = "leave-photo-0001"
    order_id, token = _leave_order(client, sid)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200

    uploaded = client.post(
        f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": TINY_PHOTO}
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["chat_notice_sent"] is False
    assert uploaded.json()["driver_arrival_photo_data_url"] == TINY_PHOTO

    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(LEAVE_MSG) == 1
    assert not any("배달기사가 도착했습니다" in t for t in texts)

    # 사진이 손님 주문 폴링 응답에 실려 온다 (채팅 말풍선 사진 미리보기·인라인 카드용)
    polled = _poll(client, order_id, token)
    assert polled["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert polled["driver_arrival_photo_at"] != ""
    assert polled["arrival_unanswered_5m"] is False
    # 푸시는 도착 때 1회만
    assert len([c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]) == 1


def test_leave_at_door_photo_before_arrive_sends_leave_notice_only_when_arrive_pressed(
    client, tmp_store, stub_dk, captured_push
):
    """📷 사진 먼저 찍기(새 기사 화면 순서) — 사진 업로드만으로는 안내·푸시를 보내지 않고
    기사가 '맡겼습니다'(/arrive)를 누를 때 '맡겼습니다 빠른 픽업 부탁드립니다' 1회만 보낸다."""
    sid = "leave-photo-0002"
    order_id, _token = _leave_order(client, sid)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    uploaded = client.post(
        f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": TINY_PHOTO}
    )
    assert uploaded.status_code == 200, uploaded.text
    # 사진 업로드만으로는 손님 채팅 안내·푸시 없음 (기사가 아직 도착/맡겼습니다를 누르지 않았다)
    assert uploaded.json()["chat_notice_sent"] is False
    assert _assistant_texts(_session_messages(client, sid)).count(LEAVE_MSG) == 0
    assert [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"] == []

    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200
    assert arrived.json()["chat_notice_sent"] is True
    assert _assistant_texts(_session_messages(client, sid)).count(LEAVE_MSG) == 1
    pushes = [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert len(pushes) == 1 and pushes[0]["body"] == f"{order_id} {LEAVE_MSG}"
    # 사진은 도착 안내와 함께 손님 조회 응답에 남아 있다
    assert arrived.json()["order"]["driver_arrival_photos"] == [TINY_PHOTO]
    assert arrived.json()["order"]["driver_arrival_photo_data_url"] == TINY_PHOTO


def test_direct_order_photo_upload_does_not_send_leave_notice(client, tmp_store, stub_dk):
    sid = "direct-photo-0001"
    created = _create(client, session_id=sid, handoff_type="direct")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    uploaded = client.post(
        f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": TINY_PHOTO}
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["chat_notice_sent"] is False
    texts = _assistant_texts(_session_messages(client, sid))
    assert LEAVE_MSG not in texts
    assert any("배달기사가 도착했습니다. (도착 " in t for t in texts)


# ---------------------------------------------------------------------------
# 3. 사장님 mark-arrived · ping-arrival — 맡겨주세요도 같은 문구 1회
# ---------------------------------------------------------------------------

def test_leave_at_door_admin_mark_arrived_and_ping_arrival_send_leave_notice_once(client, tmp_store, stub_dk, captured_push):
    sid = "leave-admin-0001"
    order_id, _token = _leave_order(client, sid)
    _to_delivering(client, order_id)
    _admin_login(client)

    mark = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert mark.status_code == 200, mark.text
    assert mark.json()["chat_notice_sent"] is True
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(LEAVE_MSG) == 1
    assert not any("배달기사가 도착했습니다" in t for t in texts)

    ping = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert ping.status_code == 200, ping.text
    assert ping.json()["chat_notice_sent"] is False
    assert _assistant_texts(_session_messages(client, sid)).count(LEAVE_MSG) == 1

    # 사장님 주문판 카드에도 맡겨주세요 표시가 내려온다
    card = [o for o in client.get("/api/admin/orders").json()["orders"] if o["order_id"] == order_id][0]
    assert card["handoff_type"] == "leave_at_door"
    assert card["arrival_unanswered_5m"] is False

    # 채팅 모달용 arrival 정보에도 handoff_type 이 실린다
    detail = client.get(f"/api/admin/chats/{sid}").json()
    assert detail["arrival"]["handoff_type"] == "leave_at_door"


# ---------------------------------------------------------------------------
# 4. 5·7·10분 무응답 에스컬레이션·자동 취소 제외 (맡겨주세요)
# ---------------------------------------------------------------------------

def test_leave_at_door_excluded_from_5_7_10m_escalation_and_auto_cancel(client, tmp_store, stub_dk, captured_push):
    sid = "leave-esc-0001"
    order_id, token = _leave_order(client, sid)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    captured_push.clear()

    # 5분
    _backdate_driver_arrived(tmp_store, order_id, 301)
    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["arrival_notice_5m_sent"] is False
    assert order["arrival_unanswered_5m"] is False
    assert order["manual_arrival_ping_count"] == 0
    # 7분
    _backdate_driver_arrived(tmp_store, order_id, 421)
    order = _poll(client, order_id, token)
    assert order["arrival_ping_7m_sent"] is False
    assert order["manual_arrival_ping_count"] == 0
    # 10분
    _backdate_driver_arrived(tmp_store, order_id, 601)
    order = _poll(client, order_id, token)
    assert order["status"] == "delivering"
    assert order["cancel_reason"] == ""
    assert order["arrival_notice_10m_sent"] is False
    assert order["arrival_auto_cancelled"] is False
    assert order["arrival_unanswered_5m"] is False
    assert order["arrival_unanswered_10m"] is False
    assert order["manual_arrival_ping_count"] == 0

    # 사장님 주문판·기사 공유·세션 메시지 폴링 경로도 모두 에스컬레이션하지 않는다
    _admin_login(client)
    cards = client.get("/api/admin/orders").json()["orders"]
    card = [o for o in cards if o["order_id"] == order_id][0]
    assert card["status"] == "delivering"
    assert card["arrival_notice_5m_sent"] is False
    assert card["arrival_ping_7m_sent"] is False
    assert card["arrival_notice_10m_sent"] is False
    assert card["arrival_unanswered_5m"] is False
    assert card["manual_arrival_ping_count"] == 0
    assert client.get(f"/api/driver/{order_id}", params={"token": dtoken}).status_code == 200
    _session_messages(client, sid)

    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(LEAVE_MSG) == 1
    assert MSG_5M not in texts and MSG_10M not in texts
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "delivering"
    assert [h for h in stored["history"] if h.get("label") == orders_mod.ARRIVAL_AUTO_CANCEL_EVENT_LABEL] == []
    assert order_id not in tmp_store.pending_arrival_escalation_order_ids()
    assert tmp_store.claim_arrival_escalation(order_id) is None
    assert captured_push == []


def test_direct_order_still_gets_5_7_10m_escalation(client, tmp_store, stub_dk, captured_push):
    sid = "direct-esc-0001"
    created = _create(client, session_id=sid, handoff_type="direct")
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    arrive = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrive.status_code == 200 and arrive.json()["chat_notice_sent"] is True
    texts = _assistant_texts(_session_messages(client, sid))
    assert any("배달기사가 도착했습니다. (도착 " in t for t in texts)
    assert LEAVE_MSG not in texts
    arrived_pushes = [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert arrived_pushes and arrived_pushes[0]["body"] == f"{order_id} 확인 후 받아 주세요."

    _backdate_driver_arrived(tmp_store, order_id, 301)
    order = _poll(client, order_id, token)
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_unanswered_5m"] is True
    assert order["manual_arrival_ping_count"] == 1

    _backdate_driver_arrived(tmp_store, order_id, 421)
    order = _poll(client, order_id, token)
    assert order["arrival_ping_7m_sent"] is True
    assert order["manual_arrival_ping_count"] == 2

    _backdate_driver_arrived(tmp_store, order_id, 601)
    order = _poll(client, order_id, token)
    assert order["status"] == "cancelled"
    assert order["cancel_reason"] == "무응답"
    assert order["arrival_auto_cancelled"] is True
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(MSG_5M) == 1 and texts.count(MSG_10M) == 1
    assert LEAVE_MSG not in texts


def test_arrival_answer_state_leave_at_door_never_unanswered():
    arrived = (datetime.now(VN_TZ) - timedelta(seconds=650)).isoformat(timespec="seconds")
    elapsed, unanswered = orders_mod.arrival_answer_state(arrived, "", "delivering", handoff_type="leave_at_door")
    assert elapsed is not None and elapsed >= 600
    assert unanswered is False
    _, direct_unanswered = orders_mod.arrival_answer_state(arrived, "", "delivering", handoff_type="direct")
    assert direct_unanswered is True
    _, legacy_unanswered = orders_mod.arrival_answer_state(arrived, "", "delivering")
    assert legacy_unanswered is True


def test_notify_order_arrived_push_body_aligned_for_leave_at_door(captured_push):
    server_mod._notify_order_arrived({"order_id": "WR-20261224-001", "handoff_type": "leave_at_door"})
    server_mod._notify_order_arrived({"order_id": "WR-20261224-002", "handoff_type": "direct"})
    assert captured_push[0]["title"] == "🛵 배달기사가 도착했습니다!"
    assert captured_push[0]["body"] == f"WR-20261224-001 {LEAVE_MSG}"
    assert captured_push[1]["body"] == "WR-20261224-002 확인 후 받아 주세요."


# ---------------------------------------------------------------------------
# 5. /chat · /admin 화면 — 팝업·2버튼 숨김, 사진·5단계 스테퍼 유지
# ---------------------------------------------------------------------------

def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def test_chat_html_leave_at_door_suppresses_arrival_confirm_popup_and_buttons(client):
    html = client.get("/chat").text
    assert f'const LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE = "{LEAVE_MSG}";' in html
    assert "function isLeaveAtDoorOrder(order) {" in html

    # 팝업: showStatusPopup — 맡겨주세요 도착 팝업은 열지 않고 안내 알림·토스트만 보낸다
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert 'if (ackMode && isLeaveAtDoorOrder(order)) {' in show
    assert "showLeaveAtDoorArrivalNotice(order, kind);" in show
    assert show.index('if (ackMode && isLeaveAtDoorOrder(order)) {') < show.index("statusPopup.open = true;")
    helper = _block(html, "function showLeaveAtDoorArrivalNotice(order, kind) {", "function showStatusPopup(opts) {")
    assert 'showBrowserNotification("📦 맡겼습니다", noticeBody, statusPopupNotificationTag(kind || "arrived", o));' in helper
    assert 'toast("📦 " + LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE);' in helper

    # 인라인 카드 — 도착 확인 2버튼 행 · 확인 전/완료 배지 숨김
    arrival_fn = _block(html, "function updateTrackerArrival(order) {", "// ---- 🔒 사장님 전용 상태 버튼")
    assert "const leaveAtDoor = isLeaveAtDoorOrder(order);" in arrival_fn
    assert 'ackRow.classList.toggle("hidden", leaveAtDoor);' in arrival_fn
    assert '? "📦 " + LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE' in arrival_fn
    assert 'if (leaveAtDoor) {\n      if (pendingBadge) pendingBadge.classList.add("hidden");' in arrival_fn
    assert 'const urgent = !!(order && order.arrival_unanswered_5m) && !leaveAtDoor;' in arrival_fn

    # 도착 말풍선 2버튼 — 맡겨주세요 주문이면 붙이지 않고, 기존 버튼 행도 숨긴다
    add = _block(html, "function addMessage(role, text, products", "function buildProductCard(p)")
    assert "if (!isLeaveAtDoorOrder(tracker.order)) {" in add
    assert "body.appendChild(buildArrivalAckButton());" in add
    sync_btns = _block(html, "function syncArrivalAckButtons() {", "function buildArrivalAckButton() {")
    assert "const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);" in sync_btns
    assert 'if (row) row.classList.toggle("hidden", leaveAtDoor);' in sync_btns

    # 맡겨주세요 도착 안내 말풍선도 도착 안내로 보고 강제 스크롤 + 위치 사진 미리보기 연결
    notice_fn = _block(html, "function isArrivalNoticeMessage(msg) {", "function isArrival5mNoticeMessage(msg) {")
    assert 'String(msg.text || "").indexOf("배달기사가 도착했습니다") >= 0' in notice_fn
    assert 'String(msg.text || "").indexOf(LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE) >= 0' in notice_fn
    photo_fn = _block(html, "function syncArrivalChatPhoto(order) {", "// 🔔 #statusPopupModal 이 열려 있을 때")
    assert 'bubbleText.indexOf("배달기사가 도착했습니다") >= 0' in photo_fn
    assert "bubbleText.indexOf(LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE) >= 0" in photo_fn

    # 수동 도착 알림 안내도 맡겨주세요는 '지금 확인해 주세요' 대신 같은 안내 문구
    ping_fn = _block(html, "function renderManualPingNotice(count, pingAt) {", "function flashManualPingNotice(count, pingAt) {")
    assert "if (order && isLeaveAtDoorOrder(order)) {" in ping_fn
    assert 'box.textContent = "📦 " + LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE' in ping_fn

    # 직접 받을게요(direct)용 기존 팝업·2버튼 문구·구조는 그대로 남아 있다
    assert 'id="statusPopupAck"' in html and 'id="statusPopupWrong"' in html
    assert '$("trArrivalAckBtn")' in html and '$("trArrivalWrongBtn")' in html
    assert "const ackMode = kind === \"arrived\" || kind === \"manual\" || kind === \"5m\" || kind === \"7m\";" in show
    assert "syncStatusPopupAckState();" in show and "syncStatusPopupPhoto();" in show


def test_admin_html_shows_leave_at_door_arrival_badge_instead_of_pending(client):
    html = client.get("/admin").text
    fn = _block(html, "function arrivalLocationBadgeInfo(src) {", "function arrivalAckBadgeNode(arrival) {")
    assert 'if (String(o.handoff_type || "") === "leave_at_door") {' in fn
    assert 'return { cls: "acked", text: "📦 맡겼습니다 (빠른 픽업 안내)" };' in fn
    # 기존 직접 받을게요 배지·5단계 스테퍼는 그대로
    assert 'return { cls: "pending", text: "⏳ 손님 확인 전" };' in fn
    assert 'const STEP_FLOW = ["pending", "preparing", "delivering", "arrived", "completed"];' in html
    assert 'arrived: "배달 도착"' in html


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima_leave_at_door(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
