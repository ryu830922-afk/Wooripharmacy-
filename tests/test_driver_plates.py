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

    # 손님 주문 조회(_public_order)에도 driver_plate 가 내려온다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "delivering"
    assert polled["driver_plate"] == "65HA-06273"

    expected = (
        "🛵 배달이 출발했습니다!\n"
        "도착 예정 시간: 약 30분\n"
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

    expected = "🛵 배달이 출발했습니다!\n도착 예정 시간: 약 20분\n" + NOTICE_TAIL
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
    assert orders_mod.delivering_chat_notice(30, "65HA-06273") == (
        "🛵 배달이 출발했습니다!\n도착 예정 시간: 약 30분\n"
        "기사오토바이 번호 65HA-06273입니다.\n" + NOTICE_TAIL
    )
    assert orders_mod.delivering_chat_notice(None, "65HA-06273") == (
        "🛵 배달이 출발했습니다!\n기사오토바이 번호 65HA-06273입니다.\n" + NOTICE_TAIL
    )
    # 기존 호출(위치 인자 1개)과 100% 호환 — 번호가 없으면 그 줄을 뺀다
    assert orders_mod.delivering_chat_notice(30) == (
        "🛵 배달이 출발했습니다!\n도착 예정 시간: 약 30분\n" + NOTICE_TAIL
    )
    assert orders_mod.delivering_chat_notice(None) == "🛵 배달이 출발했습니다!\n" + NOTICE_TAIL
    assert orders_mod.delivering_chat_notice(30, "") == (
        "🛵 배달이 출발했습니다!\n도착 예정 시간: 약 30분\n" + NOTICE_TAIL
    )
    assert "기사오토바이" not in orders_mod.delivering_chat_notice(30, "   ")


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
    assert orders_mod.DRIVER_ARRIVED_CHAT_MESSAGE in msgs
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
    assert '"msg-ack-btn", "확인했습니다"' in html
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
    assert "JSON.stringify({ token: token })" in run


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
