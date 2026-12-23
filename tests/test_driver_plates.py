# -*- coding: utf-8 -*-
"""🛵 기사 오토바이 번호 3칸 저장 + 배달 출발 클릭 선택 + 손님 자동 안내.

- GET/POST /api/admin/driver-plates (관리자 전용 · settings 테이블 driver_plates JSON)
- 배달 출발(delivering) 시 선택한 driver_plate 저장 → 손님 채팅 자동 안내 문구에
  "기사오토바이 번호 {번호}입니다." 줄 추가 (없으면 그 줄 생략)
- /admin 상단 [🛵 기사 번호 설정] 3칸 모달 + #deliverEtaModal 클릭 선택,
  /chat #deliverEtaModal 클릭 선택 + 인라인 진행 카드/주문 카드 표시
- /chat '배달기사가 도착했습니다.' 말풍선 옆 [확인했습니다] 버튼 → ack-arrival 연동
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

import orders as orders_mod

NOTICE_TAIL = (
    "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다. "
    "배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다."
)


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


def _driver_token(store, order_id):
    return store.get_order(order_id)["driver_token"]


# ---------------------------------------------------------------------------
# 1. GET/POST /api/admin/driver-plates — 관리자 전용 · 기본값 · 3칸 저장
# ---------------------------------------------------------------------------


def test_driver_plates_requires_admin_session(client, tmp_store, stub_dk):
    unauth_get = client.get("/api/admin/driver-plates")
    assert unauth_get.status_code == 401
    assert unauth_get.json()["code"] == "unauthorized"

    unauth_post = client.post("/api/admin/driver-plates", json={"plates": ["65HA-06273", "", ""]})
    assert unauth_post.status_code == 401
    assert unauth_post.json()["code"] == "unauthorized"


def test_driver_plates_default_is_65ha_06273_in_first_slot(client, tmp_store, stub_dk):
    assert orders_mod.DEFAULT_DRIVER_PLATES == ("65HA-06273", "", "")
    _admin_login(client)
    resp = client.get("/api/admin/driver-plates")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["plates"] == ["65HA-06273", "", ""]
    # 저장 전에는 DB settings 테이블에 driver_plates 키가 없다 (기본값으로 동작)
    assert tmp_store.get_driver_plates() == ["65HA-06273", "", ""]


def test_driver_plates_save_update_and_refetch(client, tmp_store, stub_dk):
    _admin_login(client)
    saved = client.post(
        "/api/admin/driver-plates",
        json={"plates": ["  65HA-06273 ", "59X1-12345", "62B2-777.88"]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["ok"] is True
    assert saved.json()["plates"] == ["65HA-06273", "59X1-12345", "62B2-777.88"]

    again = client.get("/api/admin/driver-plates")
    assert again.status_code == 200
    assert again.json()["plates"] == ["65HA-06273", "59X1-12345", "62B2-777.88"]

    # 2번 칸을 바꿔 저장하면 즉시 반영된다 (같은 DB settings 테이블)
    updated = client.post(
        "/api/admin/driver-plates",
        json={"plates": ["65HA-06273", "50H1-99999", ""]},
    )
    assert updated.status_code == 200
    assert updated.json()["plates"] == ["65HA-06273", "50H1-99999", ""]
    assert client.get("/api/admin/driver-plates").json()["plates"] == ["65HA-06273", "50H1-99999", ""]
    assert tmp_store.get_driver_plates() == ["65HA-06273", "50H1-99999", ""]

    # DB settings 테이블에 JSON 배열로 저장돼 있다
    conn = sqlite3.connect(tmp_store.db_path, timeout=10)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'driver_plates'").fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == '["65HA-06273", "50H1-99999", ""]'


def test_driver_plates_trims_dedupes_and_caps_at_three(client, tmp_store, stub_dk):
    _admin_login(client)
    resp = client.post(
        "/api/admin/driver-plates",
        json={"plates": [" A 1 ", "", "B 2", "A 1", "C 3", "D 4", "E 5"]},
    )
    assert resp.status_code == 200, resp.text
    # 빈 칸·중복 제거 후 앞에서 최대 3개만 저장
    assert resp.json()["plates"] == ["A 1", "B 2", "C 3"]
    assert client.get("/api/admin/driver-plates").json()["plates"] == ["A 1", "B 2", "C 3"]


def test_driver_plates_all_empty_is_saved_as_empty(client, tmp_store, stub_dk):
    _admin_login(client)
    resp = client.post("/api/admin/driver-plates", json={"plates": ["", "", ""]})
    assert resp.status_code == 200
    assert resp.json()["plates"] == ["", "", ""]
    # 한 번 저장하면 기본값으로 되돌아가지 않는다
    assert client.get("/api/admin/driver-plates").json()["plates"] == ["", "", ""]


def test_driver_plates_rejects_invalid_payloads(client, tmp_store, stub_dk):
    _admin_login(client)

    missing = client.post("/api/admin/driver-plates", json={})
    assert missing.status_code == 400
    assert missing.json()["code"] == "invalid_plates"

    not_list = client.post("/api/admin/driver-plates", json={"plates": "65HA-06273"})
    assert not_list.status_code == 400
    assert not_list.json()["code"] == "invalid_plates"

    too_long = client.post("/api/admin/driver-plates", json={"plates": ["X" * 31, "", ""]})
    assert too_long.status_code == 400
    assert too_long.json()["code"] == "invalid_driver_plate"

    bad_type = client.post("/api/admin/driver-plates", json={"plates": [123, "", ""]})
    assert bad_type.status_code == 400
    assert bad_type.json()["code"] == "invalid_driver_plate"

    # 실패한 저장은 기존 값(기본값)을 바꾸지 않는다
    assert client.get("/api/admin/driver-plates").json()["plates"] == ["65HA-06273", "", ""]


# ---------------------------------------------------------------------------
# 2. 배달 출발(delivering) — driver_plate 저장 + 손님 자동 안내 문구
# ---------------------------------------------------------------------------


def test_delivering_with_eta_and_driver_plate_sends_exact_notice(client, tmp_store, stub_dk):
    sid = "plate-delivering-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    token = created["order_token"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    r = client.post(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "delivering", "eta_minutes": 30, "driver_plate": "65HA-06273"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True
    assert body["delivering_notice_sent"] is True
    assert body["order"]["driver_plate"] == "65HA-06273"
    assert body["order"]["eta_minutes"] == 30

    stored = tmp_store.get_order(order_id)
    assert stored["driver_plate"] == "65HA-06273"
    assert stored["departed_at"] != ""
    hhmm = orders_mod.eta_arrival_hhmm(30, stored["departed_at"])

    # 손님 주문 조회(_public_order)에도 driver_plate·도착 예정 시각이 내려온다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "delivering"
    assert polled["driver_plate"] == "65HA-06273"
    assert polled["eta_arrival_hhmm"] == hhmm

    expected = (
        "🛵 배달이 출발했습니다!\n"
        f"도착 예정 시간: 약 30분 ({hhmm} 도착 예정)\n"
        "기사오토바이 번호 65HA-06273입니다.\n"
        + NOTICE_TAIL
    )
    msgs = _session_messages(client, sid)
    notices = [m for m in msgs if m["text"] == expected]
    assert len(notices) == 1
    assert msgs[-1]["text"] == expected


def test_delivering_with_plate_but_without_eta_has_no_eta_line(client, tmp_store, stub_dk):
    sid = "plate-delivering-noeta-01"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    r = client.post(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "delivering", "driver_plate": " 59X1-12345 "},
    )
    assert r.status_code == 200, r.text
    assert r.json()["order"]["driver_plate"] == "59X1-12345"
    assert r.json()["order"]["eta_minutes"] is None

    expected = (
        "🛵 배달이 출발했습니다!\n"
        "기사오토바이 번호 59X1-12345입니다.\n"
        + NOTICE_TAIL
    )
    msgs = _session_messages(client, sid)
    assert msgs[-1]["text"] == expected
    assert all("도착 예정 시간" not in m["text"] for m in msgs)


@pytest.mark.parametrize("extra", [{}, {"driver_plate": ""}, {"driver_plate": None}])
def test_delivering_without_driver_plate_omits_plate_line(client, tmp_store, stub_dk, extra):
    sid = "plate-delivering-none-01"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    payload = {"status": "delivering", "eta_minutes": 20}
    payload.update(extra)
    r = client.post(f"/api/admin/orders/{order_id}/status", json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["order"]["driver_plate"] == ""
    stored = tmp_store.get_order(order_id)
    hhmm = orders_mod.eta_arrival_hhmm(20, stored["departed_at"])

    expected = f"🛵 배달이 출발했습니다!\n도착 예정 시간: 약 20분 ({hhmm} 도착 예정)\n" + NOTICE_TAIL
    msgs = _session_messages(client, sid)
    assert msgs[-1]["text"] == expected
    assert all("기사오토바이" not in m["text"] for m in msgs)


def test_delivering_rejects_too_long_driver_plate(client, tmp_store, stub_dk):
    sid = "plate-delivering-bad-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    r = client.post(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "delivering", "driver_plate": "X" * 31},
    )
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "invalid_driver_plate"
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "preparing"
    assert stored["driver_plate"] == ""
    assert all("배달이 출발했습니다" not in m["text"] for m in _session_messages(client, sid))


def test_delivering_chat_notice_helper_with_plate_combinations():
    departed = "2026-12-23T21:34:00+07:00"
    assert orders_mod.delivering_chat_notice(30, "65HA-06273", departed) == (
        "🛵 배달이 출발했습니다!\n도착 예정 시간: 약 30분 (22:04 도착 예정)\n"
        "기사오토바이 번호 65HA-06273입니다.\n" + NOTICE_TAIL
    )
    assert orders_mod.delivering_chat_notice(None, "65HA-06273") == (
        "🛵 배달이 출발했습니다!\n기사오토바이 번호 65HA-06273입니다.\n" + NOTICE_TAIL
    )
    # 기존 호출(위치 인자 1개)과 호환 — 출발 시각이 없으면 현재 시각 기준으로 HH:MM 을 붙이고, 번호가 없으면 그 줄을 뺀다
    one_arg = orders_mod.delivering_chat_notice(30)
    assert re.fullmatch(
        r"🛵 배달이 출발했습니다!\n도착 예정 시간: 약 30분 \(\d{2}:\d{2} 도착 예정\)\n" + re.escape(NOTICE_TAIL),
        one_arg,
    )
    assert orders_mod.delivering_chat_notice(None) == "🛵 배달이 출발했습니다!\n" + NOTICE_TAIL
    assert orders_mod.delivering_chat_notice(30, "", departed) == (
        "🛵 배달이 출발했습니다!\n도착 예정 시간: 약 30분 (22:04 도착 예정)\n" + NOTICE_TAIL
    )
    assert "기사오토바이" not in orders_mod.delivering_chat_notice(30, "   ", departed)


def test_driver_plate_and_arrival_ack_flow_end_to_end(client, tmp_store, stub_dk):
    """배달 출발(기사 번호 포함) → 기사 도착 → 손님 [확인했습니다](ack-arrival) 1회."""
    sid = "plate-ack-flow-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    token = created["order_token"]
    dtoken = _driver_token(tmp_store, order_id)
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    delivered = client.post(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "delivering", "eta_minutes": 10, "driver_plate": "65HA-06273"},
    )
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["order"]["driver_plate"] == "65HA-06273"

    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200, arrived.text

    msgs = [m["text"] for m in _session_messages(client, sid)]
    assert any(orders_mod.is_driver_arrived_chat_message(t) for t in msgs)
    assert any("기사오토바이 번호 65HA-06273입니다." in t for t in msgs)

    ack = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert ack.status_code == 200, ack.text
    ack_body = ack.json()
    assert ack_body["ok"] is True
    assert ack_body["arrival_unanswered_5m"] is False
    assert ack_body["order"]["driver_plate"] == "65HA-06273"
    assert ack_body["order"]["customer_arrival_ack_at"] == ack_body["customer_arrival_ack_at"]

    # 새로고침(재조회)해도 확인 완료 상태가 유지되고, 다시 눌러도 중복 기록 없음
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["customer_arrival_ack_at"] != ""
    assert polled["arrival_unanswered_5m"] is False
    again = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert again.status_code == 200
    assert again.json()["changed"] is False


# ---------------------------------------------------------------------------
# 3. 화면(HTML) — /admin 기사 번호 설정 · #deliverEtaModal 클릭 선택 · 카드 표시
# ---------------------------------------------------------------------------


def test_admin_html_has_driver_plates_modal_and_eta_selection_ui(client):
    html = client.get("/admin").text
    # 상단 툴바 버튼 + 3칸 설정 모달
    assert 'id="driverPlatesBtn"' in html
    assert "🛵 기사 번호 설정" in html
    assert 'id="driverPlatesModal"' in html
    assert 'id="driverPlateInput1"' in html and 'id="driverPlateInput2"' in html and 'id="driverPlateInput3"' in html
    assert 'id="driverPlatesSave"' in html and 'id="driverPlatesCancel"' in html
    assert "function openDriverPlatesModal()" in html and "function saveDriverPlatesModal()" in html
    # 배달 출발 모달 안 클릭 선택 + 선택 안 함 + 직접 입력
    assert 'id="deliverEtaPlateChips"' in html
    assert 'id="deliverEtaPlateInput"' in html
    assert "🛵 기사 오토바이 번호 선택" in html
    assert 'addChip("", "선택 안 함")' in html
    assert 'api("/api/admin/driver-plates"' in html
    assert "function renderDeliverEtaPlateChips(plates, selected)" in html
    assert 'if (newStatus === "delivering" && deliverPlate) body.driver_plate = deliverPlate;' in html
    # 주문 카드에 기사 오토바이 번호 표시
    assert '🛵 기사 오토바이: ' in html
    assert "order.driver_plate" in html


def test_chat_html_has_driver_plate_selection_and_card_display(client):
    html = client.get("/chat").text
    assert 'id="deliverEtaPlateChips"' in html
    assert 'id="deliverEtaPlateInput"' in html
    assert "🛵 기사 오토바이 번호 선택" in html
    assert 'addChip("", "선택 안 함")' in html
    assert "/api/admin/driver-plates" in html
    assert "function renderDeliverEtaPlateChips(plates, selected)" in html
    assert 'if (!isArrived && action === "delivering" && !requestBody.driver_plate && deliverEta.plate) requestBody.driver_plate = deliverEta.plate;' in html
    # 인라인 진행 상태 카드에 기사 오토바이 번호 표시
    assert '🛵 기사 오토바이: ' in html
    assert "order.driver_plate" in html


def test_chat_html_has_arrival_ack_button_next_to_driver_arrived_bubble(client):
    html = client.get("/chat").text
    # '배달기사가 도착했습니다' 말풍선 옆 [확인했습니다] 버튼 → ack-arrival 연동
    assert 'String(text || "").indexOf("배달기사가 도착했습니다") >= 0' in html
    assert "buildArrivalAckButton()" in html
    # 📍 말풍선 아래 2버튼 — 주문장소가 맞습니다 / 주문 장소가 아니에요
    assert '"msg-ack-btn", "주문장소가 맞습니다"' in html
    assert '"msg-ack-btn wrong", "주문 장소가 아니에요"' in html
    assert "✅ 확인 완료" in html
    assert "function arrivalAckState()" in html
    assert "function syncArrivalAckButton(btn)" in html
    assert "function syncArrivalAckButtons()" in html
    assert "async function ackDriverArrivalFromBubble(btn)" in html
    assert '/ack-arrival' in html
    assert "도착 확인이 전달되었어요!" in html
    # 성공 시 5분 미응답 경고 해제·renderTracker 갱신
    assert "tracker.order = data.order;" in html
    assert "renderTracker();" in html
    # 완료·취소 주문이나 이미 확인한 주문은 다시 누를 수 없다
    assert 'const finished = status === "completed" || status === "cancelled";' in html
    assert "btn.disabled = !st.canAck;" in html
    # 진행 카드 갱신 때 말풍선 버튼도 상태 동기화
    assert "syncArrivalAckButtons();" in html
    run = html[html.index("async function ackDriverArrivalFromBubble("):html.index("async function ackDriverArrival()")]
    assert 'fetch("/api/orders/" + encodeURIComponent(orderId) + "/ack-arrival"' in run
    assert "JSON.stringify({ token: token, choice: pick })" in run


# ---------------------------------------------------------------------------
# 3-2. 배달 출발 주문 카드에서 기사 오토바이 번호 클릭 — POST /api/admin/orders/{id}/driver-plate
# ---------------------------------------------------------------------------


def _delivering_order(client, sid, **status_extra):
    """배달 출발(delivering)까지 진행한 주문을 만들고 order_id 를 돌려준다."""
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    delivering = {"status": "delivering", "eta_minutes": 20}
    delivering.update(status_extra)
    r = client.post(f"/api/admin/orders/{order_id}/status", json=delivering)
    assert r.status_code == 200, r.text
    return order_id, created["order_token"]


def _plate_notices(messages, plate):
    return [m for m in messages if m["text"] == f"🛵 기사오토바이 번호 {plate}입니다."]


def test_driver_plate_endpoint_requires_admin_session(client, tmp_store, stub_dk):
    sid = "plate-click-unauth-0001"
    order_id, _ = _delivering_order(client, sid)
    client.post("/api/admin/logout")
    r = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "65HA-06273"})
    assert r.status_code == 401
    assert r.json()["code"] == "unauthorized"
    # 인증 없이 보낸 요청은 저장·안내를 바꾸지 않는다
    assert tmp_store.get_order(order_id)["driver_plate"] == ""
    assert _plate_notices(_session_messages(client, sid), "65HA-06273") == []


def test_driver_plate_set_on_delivering_order_saves_and_notifies_once(client, tmp_store, stub_dk):
    sid = "plate-click-set-0001"
    order_id, token = _delivering_order(client, sid)
    msgs_before = _session_messages(client, sid)
    assert _plate_notices(msgs_before, "65HA-06273") == []
    assert all("기사오토바이" not in m["text"] for m in msgs_before)
    history_before = len(tmp_store.get_order(order_id)["history"])

    r = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": " 65HA-06273 "})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["changed"] is True
    assert body["driver_plate"] == "65HA-06273"
    assert body["chat_notice_sent"] is True
    assert body["order"]["order_id"] == order_id
    assert body["order"]["status"] == "delivering"
    assert body["order"]["driver_plate"] == "65HA-06273"

    stored = tmp_store.get_order(order_id)
    assert stored["driver_plate"] == "65HA-06273"
    # 기존 번호가 없었으니 order_events 가 한 줄 늘고 새 번호가 note 로 남는다
    assert len(stored["history"]) == history_before + 1
    assert stored["history"][-1]["note"] == "65HA-06273"

    # 손님 주문 조회에도 새 번호가 내려간다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["driver_plate"] == "65HA-06273"

    msgs = _session_messages(client, sid)
    exact = _plate_notices(msgs, "65HA-06273")
    assert len(exact) == 1
    assert exact[0]["role"] == "assistant"
    assert msgs[-1]["text"] == "🛵 기사오토바이 번호 65HA-06273입니다."


def test_driver_plate_same_number_again_is_noop_without_chat(client, tmp_store, stub_dk):
    sid = "plate-click-same-0001"
    order_id, _ = _delivering_order(client, sid)
    first = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "65HA-06273"})
    assert first.status_code == 200 and first.json()["changed"] is True
    msgs_after_first = _session_messages(client, sid)
    history_after_first = tmp_store.get_order(order_id)["history"]

    again = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "65HA-06273"})
    assert again.status_code == 200, again.text
    body = again.json()
    assert body["ok"] is True
    assert body["changed"] is False
    assert body["driver_plate"] == "65HA-06273"
    assert body["chat_notice_sent"] is False

    # 중복 채팅 없음 · 이력 추가 없음
    msgs = _session_messages(client, sid)
    assert len(msgs) == len(msgs_after_first)
    assert len(_plate_notices(msgs, "65HA-06273")) == 1
    assert len(tmp_store.get_order(order_id)["history"]) == len(history_after_first)


def test_driver_plate_change_to_other_number_updates_and_notifies_new_once(client, tmp_store, stub_dk):
    sid = "plate-click-change-01"
    order_id, _ = _delivering_order(client, sid)
    assert client.post(
        f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "65HA-06273"}
    ).status_code == 200

    r = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": " 59X1-12345 "})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True
    assert body["driver_plate"] == "59X1-12345"
    assert body["chat_notice_sent"] is True
    assert body["order"]["driver_plate"] == "59X1-12345"
    assert tmp_store.get_order(order_id)["driver_plate"] == "59X1-12345"

    msgs = _session_messages(client, sid)
    # 새 번호 안내는 1회, 예전 번호 안내도 그대로 1회만 남는다
    assert len(_plate_notices(msgs, "59X1-12345")) == 1
    assert len(_plate_notices(msgs, "65HA-06273")) == 1
    assert msgs[-1]["text"] == "🛵 기사오토바이 번호 59X1-12345입니다."
    history = tmp_store.get_order(order_id)["history"]
    assert [h.get("note") for h in history[-2:]] == ["65HA-06273", "59X1-12345"]


def test_driver_plate_empty_clears_without_chat_notice(client, tmp_store, stub_dk):
    sid = "plate-click-clear-001"
    order_id, _ = _delivering_order(client, sid, driver_plate="65HA-06273")
    msgs_before = _session_messages(client, sid)
    # 배달 출발 안내에 포함된 번호 줄은 이미 1회 있었지만, 카드 클릭용 단독 안내는 아직 없다
    assert any("기사오토바이 번호 65HA-06273입니다." in m["text"] for m in msgs_before)
    assert _plate_notices(msgs_before, "65HA-06273") == []
    history_before = len(tmp_store.get_order(order_id)["history"])

    r = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": ""})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["changed"] is True
    assert body["driver_plate"] == ""
    assert body["chat_notice_sent"] is False
    assert body["order"]["driver_plate"] == ""
    assert tmp_store.get_order(order_id)["driver_plate"] == ""

    # 빈 값으로 해제하면 손님 채팅에는 아무것도 보내지 않는다
    msgs_after = _session_messages(client, sid)
    assert len(msgs_after) == len(msgs_before)
    assert _plate_notices(msgs_after, "65HA-06273") == []
    assert all(m["text"] != "🛵 기사오토바이 번호 입니다." for m in msgs_after)
    # 해제 이력 1줄
    history = tmp_store.get_order(order_id)["history"]
    assert len(history) == history_before + 1
    assert history[-1]["label"] == "🛵 기사 번호 해제"
    assert history[-1].get("note", "") == ""

    # 이미 빈 상태에서 또 빈 값을 보내면 changed=False
    again = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "   "})
    assert again.status_code == 200
    assert again.json()["changed"] is False


@pytest.mark.parametrize("finished_status", ["completed", "cancelled"])
def test_driver_plate_finished_order_returns_409(client, tmp_store, stub_dk, finished_status):
    sid = f"plate-click-{finished_status}-01"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    if finished_status == "completed":
        assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"}).status_code == 200
        assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"}).status_code == 200
    else:
        assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    stored_before = tmp_store.get_order(order_id)
    msgs_before = _session_messages(client, sid)

    r = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "65HA-06273"})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "invalid_status_transition"
    assert tmp_store.get_order(order_id)["driver_plate"] == stored_before["driver_plate"]
    assert len(_session_messages(client, sid)) == len(msgs_before)


def test_driver_plate_missing_order_404_and_invalid_body_400(client, tmp_store, stub_dk):
    _admin_login(client)
    missing = client.post("/api/admin/orders/WR-20261223-999/driver-plate", json={"driver_plate": "65HA-06273"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"

    sid = "plate-click-invalid-02"
    order_id, _ = _delivering_order(client, sid)
    no_key = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={})
    assert no_key.status_code == 400
    assert no_key.json()["code"] == "invalid_driver_plate"
    too_long = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "X" * 31})
    assert too_long.status_code == 400
    assert too_long.json()["code"] == "invalid_driver_plate"
    wrong_type = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": 123})
    assert wrong_type.status_code == 400
    assert wrong_type.json()["code"] == "invalid_driver_plate"
    # 실패한 요청은 저장되지 않는다
    assert tmp_store.get_order(order_id)["driver_plate"] == ""
    assert all("🛵 기사오토바이 번호" not in m["text"] for m in _session_messages(client, sid))


def test_driver_plate_chat_notice_helper():
    assert orders_mod.driver_plate_chat_notice(" 65HA-06273 ") == "🛵 기사오토바이 번호 65HA-06273입니다."
    assert orders_mod.driver_plate_chat_notice("") == ""
    assert orders_mod.driver_plate_chat_notice(None) == ""
    assert orders_mod.driver_plate_chat_notice("   ") == ""


def test_full_flow_preparing_delivering_plate_change_arrived_completed(client, tmp_store, stub_dk):
    """한 흐름: 준비 중 → 배달 출발(ETA+오토바이 번호) → 오토바이 번호 변경 → 배달 도착 → 배달 완료."""
    sid = "plate-full-flow-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)

    # 1) 준비 중
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r.status_code == 200 and r.json()["order"]["status"] == "preparing"
    # 2) 배달 출발 — 도착 예정 시간 + 기사 오토바이 번호
    r = client.post(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "delivering", "eta_minutes": 25, "driver_plate": "65HA-06273"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["order"]["eta_minutes"] == 25
    assert r.json()["order"]["driver_plate"] == "65HA-06273"
    # 3) 배달 출발 후 오토바이 번호 변경
    r = client.post(f"/api/admin/orders/{order_id}/driver-plate", json={"driver_plate": "59X1-12345"})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True
    assert r.json()["order"]["driver_plate"] == "59X1-12345"
    # 4) 배달 도착
    r = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True
    assert r.json()["order"]["driver_arrived_at"] != ""
    # 5) 배달 완료
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert r.status_code == 200, r.text
    final = r.json()["order"]
    assert final["status"] == "completed"
    assert final["driver_plate"] == "59X1-12345"
    assert final["driver_arrived_at"] != ""

    texts_msgs = _session_messages(client, sid)
    texts = [m["text"] for m in texts_msgs]
    assert any("기사오토바이 번호 65HA-06273입니다." in t for t in texts)
    assert len(_plate_notices(texts_msgs, "59X1-12345")) == 1
    assert any(orders_mod.is_driver_arrived_chat_message(t) for t in texts)
    assert orders_mod.COMPLETION_THANKS_CHAT_MESSAGE in texts
    assert any("배달이 출발했습니다" in t and "도착 예정 시간: 약 25분" in t for t in texts)


# ---------------------------------------------------------------------------
# 3-3. /chat 🔒 사장님 전용 영역 — delivering 오토바이 번호 클릭 변경
# ---------------------------------------------------------------------------


def test_chat_admin_controls_has_delivering_driver_plate_chips(client):
    html = client.get("/chat").text
    start = html.index('<div id="trAdminControls"')
    end = html.index('<div id="trDriverArrival"', start)
    box = html[start:end]
    assert 'id="trAdminPlateBox"' in box
    assert 'id="trAdminPlateChips"' in box
    assert "🛵 기사 오토바이 번호" in box
    # 사장님 전용 4버튼 아래 · 도착 상태 박스 위에 붙는다
    assert box.index('class="tr-admin-row"') < box.index('id="trAdminPlateBox"') < box.index('id="trAdminHint"')
    assert "function loadAdminDriverPlates()" in html
    assert "function renderAdminPlateChips(order, box)" in html
    assert "async function saveTrackerDriverPlate(order, plate)" in html
    assert 'const showPlates = status === "delivering" && !isPickup;' in html
    assert 'plateBox.classList.toggle("hidden", !showPlates);' in html
    assert 'saveTrackerDriverPlate(order, plate)' in html
    assert '"/driver-plate"' in html
    assert 'body: JSON.stringify({ driver_plate: plate })' in html
    assert "저장·안내했어요!" in html
    assert "if (adminSession.isAdmin) await loadAdminDriverPlates();" in html
    assert "adminSession.driverPlates = data.plates.slice(0, 3);" in html
    assert "chip.disabled = !!adminSession.driverPlateSaving || adminSession.busy;" in html
    assert ".plate-chip.selected, .plate-chip.active" in html
    assert ".tr-admin-plates { border-top: 1px dashed #f59e0b; padding-top: 7px; }" in html


def test_admin_html_has_delivering_card_driver_plate_click_ui(client):
    html = client.get("/admin").text
    # 배달 출발(delivering) 카드 안 · 기사 위치 공유 섹션 바로 위의 기사 오토바이 번호 클릭 칩
    assert "function buildDeliveringDriverPlateBox(order)" in html
    assert "function saveOrderDriverPlate(order, plate)" in html
    assert 'if (status === "delivering") card.appendChild(buildDeliveringDriverPlateBox(order));' in html
    i_plate = html.index("card.appendChild(buildDeliveringDriverPlateBox(order))")
    i_share = html.index("card.appendChild(buildDriverShareBox(order))", i_plate)
    assert i_plate < i_share
    assert "delivering-plate-box" in html and "delivering-plate-chip" in html
    assert ".plate-chip.active" in html
    # 저장된 3칸 중 비어 있지 않은 번호만 칩으로 표시하고 현재 주문 번호와 일치하면 active
    assert 'const list = (state.driverPlates || []).map((p) => String(p || "").trim()).filter((p) => !!p);' in html
    assert 'const isActive = current === plate;' in html
    assert 'isActive ? " active" : ""' in html
    assert 'aria-pressed", isActive ? "true" : "false"' in html
    # 클릭 시 즉시 POST /api/admin/orders/{id}/driver-plate → 카드 갱신 + 토스트
    assert '"/driver-plate"' in html
    assert 'JSON.stringify({ driver_plate: plate })' in html
    assert "저장·안내했어요!" in html
    assert "🛵 기사오토바이 번호 " in html
    # 로그인 화면 진입 시 저장된 번호 3칸을 불러온다
    assert "loadDriverPlates().then((plates) => {" in html


# ---------------------------------------------------------------------------
# 4. 인라인 JS 문법 검사 (esprima)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


def test_sw_js_parses_with_esprima():
    esprima = pytest.importorskip("esprima")
    src = (Path(__file__).resolve().parent.parent / "web" / "sw.js").read_text(encoding="utf-8")
    esprima.parseScript(src)
