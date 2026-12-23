# -*- coding: utf-8 -*-
"""📍 도착 확인 2버튼(주문장소가 맞습니다 / 주문 장소가 아니에요) + 기사 공유창 한·베 실시간 알림.

- POST /api/orders/{order_id}/ack-arrival — 선택적 choice: "confirmed" | "wrong" (또는 status, 생략 시 기존 호환 "confirmed")
- 두 선택 모두 손님 응답 → customer_arrival_ack_at 기록 (10분 무응답 자동 취소 방지)
- arrival_location_status · arrival_location_responded_at 저장 + 손님 채팅 세션 안내 말풍선
- 손님(public) · 사장님(admin) · 기사(driver) 응답에 같은 필드 포함 · /api/driver/{id} 는 Cache-Control: no-store
- /chat 2버튼 · /driver 한국어+베트남어 배너(3~4초 폴링 + 알림음·진동) · /admin 주문 카드·채팅 모달 배지
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timedelta

import pytest

import orders as orders_mod

VN_TZ = orders_mod.VN_TZ

CONFIRMED_MSG = "✅ 주문 장소가 맞습니다. (기사님께 사진 장소에서 기다려 달라고 안내했습니다.)"
WRONG_MSG = "⚠️ 주문 장소가 아니라고 알려 주셨습니다. (기사님께 주소를 다시 확인해 달라고 안내했습니다.)"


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


def _arrive(client, tmp_store, order_id):
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200, resp.text
    return dtoken


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _assistant_texts(messages):
    return [m["text"] for m in messages if m.get("role") == "assistant"]


def _set_order_fields(store, order_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute(f"UPDATE orders SET {sets} WHERE order_id = ?", list(fields.values()) + [order_id])
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. confirmed — '주문장소가 맞습니다'
# ---------------------------------------------------------------------------

def test_ack_arrival_confirmed_saves_status_and_chat_message(client, tmp_store, stub_dk):
    sid = "arr-loc-conf-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = _arrive(client, tmp_store, order_id)

    resp = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "confirmed"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["choice"] == "confirmed"
    assert body["arrival_location_status"] == "confirmed"
    assert body["arrival_location_responded_at"].endswith("+07:00")
    assert body["customer_arrival_ack_at"].endswith("+07:00")
    assert body["chat_notice_sent"] is True
    assert body["arrival_unanswered_5m"] is False
    assert body["order"]["arrival_location_status"] == "confirmed"
    assert body["order"]["arrival_location_responded_at"] == body["arrival_location_responded_at"]

    stored = tmp_store.get_order(order_id)
    assert stored["arrival_location_status"] == "confirmed"
    assert stored["arrival_location_responded_at"] == body["arrival_location_responded_at"]
    assert stored["customer_arrival_ack_at"] == body["customer_arrival_ack_at"]

    # 손님 채팅 세션에 안내 말풍선 1개
    assert CONFIRMED_MSG in _assistant_texts(_session_messages(client, sid))

    # 손님 폴링 · 사장님 주문판 · 기사 공유 API 모두 같은 필드가 내려온다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["arrival_location_status"] == "confirmed"
    assert polled["arrival_location_responded_at"] == body["arrival_location_responded_at"]

    admin_card = [
        o for o in client.get("/api/admin/orders").json()["orders"] if o["order_id"] == order_id
    ][0]
    assert admin_card["arrival_location_status"] == "confirmed"
    assert admin_card["arrival_location_responded_at"] == body["arrival_location_responded_at"]

    driver_resp = client.get(f"/api/driver/{order_id}", params={"token": dtoken})
    assert driver_resp.status_code == 200
    assert "no-store" in driver_resp.headers.get("cache-control", "")
    driver_order = driver_resp.json()["order"]
    assert driver_order["arrival_location_status"] == "confirmed"
    assert driver_order["arrival_location_responded_at"] == body["arrival_location_responded_at"]

    # 채팅 모달용 /api/admin/chats/{sid} arrival 에도 포함
    detail = client.get(f"/api/admin/chats/{sid}").json()
    assert detail["arrival"]["arrival_location_status"] == "confirmed"
    assert detail["arrival"]["arrival_location_responded_at"] == body["arrival_location_responded_at"]


# ---------------------------------------------------------------------------
# 2. wrong — '주문 장소가 아니에요'
# ---------------------------------------------------------------------------

def test_ack_arrival_wrong_saves_status_and_chat_message(client, tmp_store, stub_dk):
    sid = "arr-loc-wrong-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = _arrive(client, tmp_store, order_id)

    resp = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "wrong"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["choice"] == "wrong"
    assert body["arrival_location_status"] == "wrong"
    # 두 선택 모두 손님 응답 → customer_arrival_ack_at 기록 (10분 무응답 자동 취소 방지)
    assert body["customer_arrival_ack_at"].endswith("+07:00")
    assert body["arrival_unanswered_5m"] is False
    assert body["chat_notice_sent"] is True

    # status 키로도 같은 선택을 받는다
    same = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "status": "wrong"})
    assert same.status_code == 200
    assert same.json()["changed"] is False
    assert same.json()["chat_notice_sent"] is False

    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(WRONG_MSG) == 1
    assert CONFIRMED_MSG not in texts

    # wrong 선택 이력
    history = tmp_store.get_order(order_id)["history"]
    assert any(h.get("label") == orders_mod.ARRIVAL_LOCATION_WRONG_EVENT_LABEL for h in history)

    driver_order = client.get(f"/api/driver/{order_id}", params={"token": dtoken}).json()["order"]
    assert driver_order["arrival_location_status"] == "wrong"
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["arrival_location_status"] == "wrong"


# ---------------------------------------------------------------------------
# 3. 기존 호출 호환 — choice 없이 부르면 confirmed
# ---------------------------------------------------------------------------

def test_ack_arrival_default_choice_is_confirmed_for_backward_compat(client, tmp_store, stub_dk):
    sid = "arr-loc-compat-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)

    resp = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["changed"] is True
    assert body["choice"] == "confirmed"
    assert body["arrival_location_status"] == "confirmed"
    assert body["order"]["arrival_location_status"] == "confirmed"

    # 같은 선택을 다시 눌러도 중복 이력·채팅 없음
    again = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "confirmed"})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(CONFIRMED_MSG) == 1


# ---------------------------------------------------------------------------
# 4. 선택 변경 (실수로 잘못 눌렀을 때) · 잘못된 선택값 · 도착 전 409
# ---------------------------------------------------------------------------

def test_ack_arrival_choice_switch_updates_status_and_adds_chat_notice(client, tmp_store, stub_dk):
    sid = "arr-loc-switch-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)

    first = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "confirmed"})
    assert first.status_code == 200
    first_at = first.json()["customer_arrival_ack_at"]

    second = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "wrong"})
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["changed"] is True
    assert body["arrival_location_status"] == "wrong"
    assert body["customer_arrival_ack_at"] == first_at   # 최초 응답 시각은 유지
    assert body["arrival_location_responded_at"] >= first_at
    texts = _assistant_texts(_session_messages(client, sid))
    assert CONFIRMED_MSG in texts and WRONG_MSG in texts

    # 다시 confirmed 로 되돌리기
    third = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "confirmed"})
    assert third.status_code == 200
    assert third.json()["changed"] is True
    assert third.json()["arrival_location_status"] == "confirmed"


def test_ack_arrival_rejects_invalid_choice_and_arrival_not_recorded(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]

    early = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "wrong"})
    assert early.status_code == 409
    assert early.json()["code"] == "arrival_not_recorded"

    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)

    bad = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "maybe"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_choice"
    assert tmp_store.get_order(order_id)["arrival_location_status"] == ""


# ---------------------------------------------------------------------------
# 5. wrong 선택도 10분 무응답 자동 취소를 막는다
# ---------------------------------------------------------------------------

def test_wrong_choice_still_blocks_10min_unanswered_auto_cancel(client, tmp_store, stub_dk):
    sid = "arr-loc-10m-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)

    old = (datetime.now(VN_TZ) - timedelta(seconds=660)).isoformat(timespec="seconds")
    _set_order_fields(tmp_store, order_id, driver_arrived_at=old)

    resp = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "wrong"})
    assert resp.status_code == 200, resp.text

    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "delivering"
    assert polled["arrival_auto_cancelled"] is False
    assert polled["arrival_location_status"] == "wrong"
    assert polled["customer_arrival_ack_at"] != ""
    assert tmp_store.get_order(order_id)["status"] == "delivering"


# ---------------------------------------------------------------------------
# 6. /chat 프론트 — 2버튼(인라인 카드 · 도착 팝업 · 말풍선)
# ---------------------------------------------------------------------------

def test_chat_html_has_two_arrival_location_buttons_everywhere(client):
    html = client.get("/chat").text

    # 인라인 도착 카드 2버튼
    assert 'id="trArrivalAckRow"' in html
    assert '<button id="trArrivalAckBtn" class="tr-ack-btn" type="button" data-choice="confirmed">주문장소가 맞습니다</button>' in html
    assert '<button id="trArrivalWrongBtn" class="tr-ack-btn wrong" type="button" data-choice="wrong">주문 장소가 아니에요</button>' in html
    # 도착 팝업 2버튼
    assert 'id="statusPopupAckRow"' in html
    assert '<button id="statusPopupAck" class="arrival-popup-ack" type="button" data-choice="confirmed">주문장소가 맞습니다</button>' in html
    assert '<button id="statusPopupWrong" class="arrival-popup-ack wrong" type="button" data-choice="wrong">주문 장소가 아니에요</button>' in html
    assert '$("statusPopupWrong").addEventListener("click", () => confirmStatusPopup("wrong"));' in html
    # 도착 말풍선 아래 2버튼
    assert '"msg-ack-btn", "주문장소가 맞습니다"' in html
    assert '"msg-ack-btn wrong", "주문 장소가 아니에요"' in html
    assert 'okBtn.dataset.choice = "confirmed";' in html
    assert 'wrongBtn.dataset.choice = "wrong";' in html

    # 상태 표시 문구 — 미응답 / confirmed / wrong
    assert 'pending: "⏳ 확인 전"' in html
    assert '"✅ 주문장소가 맞습니다"' in html
    assert '"⚠️ 주문 장소가 아니에요"' in html
    assert '" (확인 완료 "' in html
    assert '" (주소 재확인 요청 "' in html
    assert "function arrivalLocationStateText(order) {" in html

    # 세 경로 모두 choice 를 ack-arrival 로 보낸다
    assert "JSON.stringify({ token: tracker.token, choice: choice })" in html   # 인라인 카드
    assert "JSON.stringify({ token: tracker.token, choice: pick })" in html      # 도착 팝업
    assert "JSON.stringify({ token: token, choice: pick })" in html              # 말풍선
    assert '$("trArrivalWrongBtn").addEventListener("click", () => { ackDriverArrival("wrong"); });' in html
    assert "ackBtn.textContent = ackMode ? \"주문장소가 맞습니다\" : preset.ack;" in html

    # 선택된 쪽 강조 CSS
    assert ".tr-ack-btn.wrong.selected" in html
    assert ".arrival-popup-ack.selected" in html
    assert ".msg-ack-btn.wrong.selected" in html
    assert ".tr-ack-badge.wrong" in html


# ---------------------------------------------------------------------------
# 7. /driver 기사 공유창 — 한·베 실시간 알림 배너 + 3~4초 폴링 + 알림음·진동
# ---------------------------------------------------------------------------

def test_driver_html_has_bilingual_arrival_banner_and_fast_polling(client):
    html = client.get("/driver/WR-20261223-001", params={"token": "abc"}).text
    assert 'id="arrivalBanner"' in html
    assert 'class="arrival-banner hidden"' in html
    # 한국어 + 베트남어 문구
    assert '"✅ 사진 장소에서 기다려주세요"' in html
    assert '"Vui lòng chờ tại vị trí trong ảnh"' in html
    assert '"⚠️ 주소를 다시 확인해 주세요"' in html
    assert '"Vui lòng kiểm tra lại địa chỉ giao hàng"' in html
    assert "ARRIVAL_LOCATION_TEXT" in html
    # 3~4초 폴링
    assert "var POLL_INTERVAL_MS = 4000;" in html
    # 새 상태 감지 → 배너 + 짧은 알림음 + 진동
    assert "function renderArrivalBanner() {" in html
    assert "lastArrivalLocationStatus" in html
    assert "arrival_location_status" in html
    assert "arrival_location_responded_at" in html
    assert "function playDriverAlertSound() {" in html
    assert "navigator.vibrate([250, 120, 250, 120, 400])" in html
    assert 'banner.className = "arrival-banner " + status;' in html
    assert 'banner.classList.add("flash");' in html
    # 시각 표시 (HH:MM)
    assert "arrival-banner-time" in html


# ---------------------------------------------------------------------------
# 8. /admin 사장님 주문판 — 도착 줄·채팅 모달 배지
# ---------------------------------------------------------------------------

def test_admin_html_shows_arrival_location_status(client):
    html = client.get("/admin").text
    assert "function arrivalLocationBadgeInfo(src) {" in html
    assert "o.arrival_location_status" in html
    assert "o.arrival_location_responded_at" in html
    assert 'text: "✅ 주문장소가 맞습니다"' in html
    assert 'text: "⚠️ 주문 장소가 아니에요"' in html
    assert 'return { cls: "pending", text: "⏳ 손님 확인 전" };' in html
    assert ".arrival-ack-badge.wrong" in html
    assert ".amount-adj.arrival-ack.wrong" in html
    card = html[html.index("function buildOrderCard(order)"):html.index("function buildOrderSteps(order)")]
    assert "const locInfo = arrivalLocationBadgeInfo(order);" in card
    assert 'el("span", "arrival-ack-badge " + locInfo.cls, locInfo.text)' in card
    assert 'amount-adj arrival-ack ' in card


# ---------------------------------------------------------------------------
# 9. 인라인 JS 문법 검사 (chat · admin · driver)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima_arrival_location(name):
    esprima = pytest.importorskip("esprima")
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", name)
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
