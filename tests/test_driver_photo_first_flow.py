# -*- coding: utf-8 -*-
"""📷 기사 공유 화면(/driver) 순서 변경 — 위치 사진 찍기 → 배달기사 도착했습니다 → 배달 완료.

연욱님 요청(2026-12-24):
"위치사진찍기를 배달기사 도착했습니다 위에 올려주고 위치사진 먼저 찍어야 배달기사도착했습니다 버튼 누를수있게 만들어줘"

- 버튼 순서: 📷 위치 사진 찍기 → 🛵 배달기사 도착했습니다 → ✅ 배달 완료
- 도착 위치 사진(driver_arrival_photo_data_url)이 없으면 '배달기사 도착했습니다' 버튼은 disabled(잠금)
- 사진이 올라오면(응답·폴링) 즉시 도착 버튼이 열린다. 이미 도착한 주문은 기존 '도착 완료' 상태 유지
- 도착 API·사장님 mark-arrived 는 막지 않는다 (사진 없는 사장님 수동 도착·기존 테스트·구버전 페이지 호환)
- 맡겨주세요(leave_at_door): 사진 먼저 → '맡겼습니다 빠른 픽업 부탁드립니다' 1회, 그다음 도착을 눌러도 중복 없음
"""

from __future__ import annotations

import base64
import os
import re

import pytest

import orders as orders_mod
import server as server_mod

LEAVE_MSG = orders_mod.LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE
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


def _driver_summary(client, tmp_store, order_id):
    token = tmp_store.get_order(order_id)["driver_token"]
    resp = client.get(f"/api/driver/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _assistant_texts(messages):
    return [m["text"] for m in messages if m.get("role") == "assistant"]


@pytest.fixture
def captured_push(monkeypatch):
    calls = []

    def fake_push(order_id, title, body, *, url="/chat", tag=""):
        calls.append({"order_id": order_id, "title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server_mod, "_push_order", fake_push)
    return calls


# ---------------------------------------------------------------------------
# 1. 기사 화면 HTML — 버튼 순서·안내 문구
# ---------------------------------------------------------------------------

def _driver_html(client) -> str:
    return client.get("/driver/WR-20261224-002", params={"token": "abc"}).text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def test_driver_action_buttons_are_photo_then_arrive_then_complete(client):
    html = _driver_html(client)
    card = _block(html, '<section id="actionCard"', "<!-- 📤" if "<!-- 📤" in html else '<section id="shareCard"')
    assert card.index('id="photoBtn"') < card.index('id="arriveBtn"') < card.index('id="completeBtn"')
    # 사진 입력·미리보기도 도착 버튼 위에 함께 있어 사진이 첫 단계임을 보여 준다
    assert card.index('id="photoBtn"') < card.index('id="arrivalPhotoInput"') < card.index('id="arriveBtn"')
    assert card.index('id="photoPreviewBox"') < card.index('id="arriveBtn"')
    # 각 버튼 한국어 + 베트남어 라벨 유지
    photo = _block(card, 'id="photoBtn"', "</button>")
    arrive = _block(card, 'id="arriveBtn"', "</button>")
    complete = _block(card, 'id="completeBtn"', "</button>")
    assert "📷 위치 사진 찍기" in photo and "Chụp ảnh giao hàng" in photo
    assert "🛵 배달기사 도착했습니다" in arrive and "Đã đến nơi" in arrive
    assert "✅ 배달 완료" in complete and "Đã giao hàng" in complete


def test_driver_helper_text_is_photo_arrive_complete(client):
    html = _driver_html(client)
    assert "사진 찍기 → 도착 → 배달 완료 순서로 눌러 주세요.<br>Nhấn theo thứ tự: Chụp ảnh → Đã đến nơi → Đã giao hàng." in html
    assert "도착 → 사진 찍기" not in html
    assert "Đã đến nơi → Chụp ảnh" not in html


# ---------------------------------------------------------------------------
# 2. 기사 화면 JS — 사진이 없으면 도착 버튼 잠금, 사진이 생기면 즉시 열림
# ---------------------------------------------------------------------------

def test_driver_arrive_button_disabled_until_photo(client):
    html = _driver_html(client)
    assert "function hasArrivalPhoto(orderData) {" in html
    assert "function arrivalPhotoList(orderData) {" in html
    has_fn = _block(html, "function arrivalPhotoList(orderData) {", "function hasArrivalPhoto(orderData) {")
    assert "orderData.driver_arrival_photos" in has_fn
    assert "orderData.driver_arrival_photo_data_url" in has_fn
    assert "function hasArrivalPhoto(orderData) {\n    return arrivalPhotoList(orderData).length > 0;" in html

    ui = _block(html, "function updateActionUI() {", "function stopSharing() {")
    assert "var photos = arrivalPhotoList(order);" in ui
    assert "var photoCount = photos.length;" in ui
    assert "var hasPhoto = photoCount > 0;" in ui
    assert "arriveBtn.disabled = busy.arrive || final || !hasPhoto;" in ui
    assert 'arriveBtn.className = "big-btn arrive" + (!hasPhoto ? " locked" : "");' in ui
    assert "🛵 배달기사 도착했습니다<span>📷 먼저 위치 사진을 찍어 주세요 · Chụp ảnh trước</span>" in ui
    # 사진이 있으면 원래 라벨(Đã đến nơi)로 열리고, 이미 도착한 주문은 기존 '도착 완료' 상태 그대로
    assert '"🛵 배달기사 도착했습니다<span>Đã đến nơi</span>"' in ui
    assert '"✅ 배달기사 도착 완료<span>Đã đến nơi</span>"' in ui
    assert "if (arrived) {" in ui
    # 잠긴 버튼은 시각적으로도 분명히 구분 + 사진 버튼·완료 버튼은 그대로 동작
    assert ".big-btn.locked:disabled { background: #e2e8f0; color: #64748b; border: 2px dashed #94a3b8; }" in html
    assert "photoBtn.disabled = busy.photo || final || photoCount >= MAX_ARRIVAL_PHOTOS;" in ui
    assert "completeBtn.disabled = busy.complete || final;" in ui


def test_driver_arrive_click_handler_guards_without_photo(client):
    html = _driver_html(client)
    fn = _block(html, "async function handleArrive() {", "function compressImageFile(file) {")
    guard = 'if (!hasArrivalPhoto(order)) {'
    assert guard in fn
    assert 'toastHint("먼저 위치 사진을 찍어 주세요. / Vui lòng chụp ảnh giao hàng trước.");' in fn
    assert fn.index(guard) < fn.index("busy.arrive = true;")
    # 가드에서 돌아올 때 버튼 상태를 다시 맞춘다
    assert "updateActionUI();\n      return;" in fn


def test_driver_photo_upload_enables_arrive_immediately(client):
    html = _driver_html(client)
    photo_fn = _block(html, "async function handleArrivalPhotoFile(file) {", "function toastHint(text) {")
    assert "order = out.data.order;" in photo_fn
    assert "renderOrder();" in photo_fn
    render = _block(html, "function renderOrder() {", "// 📷 도착 위치 사진 목록(최대 2장)")
    assert "updateActionUI();" in render
    # 4초 폴링으로도 사진이 늦게 확인되면 renderOrder → updateActionUI 로 버튼이 열린다
    assert "var POLL_INTERVAL_MS = 4000;" in html
    load = _block(html, "async function loadSummary(options) {", "function setSharingStatus()")
    assert "renderOrder();" in load
    # 위치 전송 응답·도착/사진 응답의 order 로도 renderOrder 가 불린다
    assert "renderOrder();" in _block(html, "async function handleArrive() {", "function compressImageFile(file) {")


# ---------------------------------------------------------------------------
# 3. 서버 흐름 — 사진 먼저 → 도착 → 완료 (직접 받을게요)
# ---------------------------------------------------------------------------

def test_direct_order_photo_first_then_arrive_then_complete(client, tmp_store, stub_dk):
    created = _create(client, session_id="photo-first-direct-0001", handoff_type="direct")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    # 사진 전 — API 요약에 사진 없음
    before = _driver_summary(client, tmp_store, order_id)
    assert before["driver_arrival_photo_data_url"] == ""
    assert before["driver_arrived_at"] == ""

    uploaded = client.post(
        f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": TINY_PHOTO}
    )
    assert uploaded.status_code == 200, uploaded.text
    uploaded_order = uploaded.json()["order"]
    assert uploaded_order["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert uploaded_order["driver_arrived_at"] == ""
    # 직접 받을게요 주문은 사진만 올렸을 때 도착 알림을 보내지 않는다
    assert uploaded.json()["chat_notice_sent"] is False

    # 사진이 있으면 도착 — 손님 채팅에 '배달기사가 도착했습니다.' 1회
    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200, arrived.text
    arrived_order = arrived.json()["order"]
    assert arrived.json()["changed"] is True
    assert arrived.json()["chat_notice_sent"] is True
    assert arrived_order["driver_arrived_at"] != ""
    assert arrived_order["driver_arrival_photo_data_url"] == TINY_PHOTO
    texts = _assistant_texts(_session_messages(client, "photo-first-direct-0001"))
    assert sum(1 for t in texts if "배달기사가 도착했습니다. (도착 " in t) == 1

    # 새로고침·폴링해도 사진과 도착 상태가 함께 남아 있다 (도착 완료 상태 유지)
    reloaded = _driver_summary(client, tmp_store, order_id)
    assert reloaded["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert reloaded["driver_arrived_at"] == arrived_order["driver_arrived_at"]

    # 도착을 다시 눌러도 중복 알림 없음
    again = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    texts = _assistant_texts(_session_messages(client, "photo-first-direct-0001"))
    assert sum(1 for t in texts if "배달기사가 도착했습니다. (도착 " in t) == 1

    # 배달 완료도 그대로 동작
    done = client.post(f"/api/driver/{order_id}/complete", json={"token": dtoken})
    assert done.status_code == 200, done.text
    assert done.json()["order"]["status"] == "completed"


# ---------------------------------------------------------------------------
# 4. 맡겨주세요(leave_at_door) — 사진 먼저 → 안내 1회, 이어서 도착을 눌러도 중복 없음
# ---------------------------------------------------------------------------

def test_leave_at_door_photo_first_then_arrive_sends_notice_exactly_once(client, tmp_store, stub_dk, captured_push):
    created = _create(
        client,
        session_id="photo-first-leave-0001",
        handoff_type="leave_at_door",
        room_number="I동 502호",
    )
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    # 새 UI 순서: 1) 사진 먼저
    uploaded = client.post(
        f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": TINY_PHOTO}
    )
    assert uploaded.status_code == 200, uploaded.text
    # 📷 사진 업로드만으로는 손님 채팅 안내·푸시가 가지 않는다 (도착/맡겼습니다를 누르기 전)
    assert uploaded.json()["chat_notice_sent"] is False
    assert _assistant_texts(_session_messages(client, "photo-first-leave-0001")).count(LEAVE_MSG) == 0
    assert [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"] == []

    # 2) '맡겼습니다'(/arrive) 버튼 — 이때 '맡겼습니다 빠른 픽업 부탁드립니다' + 사진 + 푸시 1회
    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200
    assert arrived.json()["changed"] is True
    assert arrived.json()["chat_notice_sent"] is True
    order = arrived.json()["order"]
    assert order["driver_arrived_at"] != ""
    assert order["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert order["driver_arrival_photos"] == [TINY_PHOTO]

    texts = _assistant_texts(_session_messages(client, "photo-first-leave-0001"))
    assert texts.count(LEAVE_MSG) == 1
    assert not any("배달기사가 도착했습니다" in t for t in texts)
    # 푸시도 '배달기사가 도착했습니다!' 1회만
    arrives = [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert len(arrives) == 1 and arrives[0]["body"] == f"{order_id} {LEAVE_MSG}"

    # 3) 배달 완료 — 완료 후에도 안내 말풍선은 그대로 1개
    done = client.post(f"/api/driver/{order_id}/complete", json={"token": dtoken})
    assert done.status_code == 200, done.text
    texts = _assistant_texts(_session_messages(client, "photo-first-leave-0001"))
    assert texts.count(LEAVE_MSG) == 1


# ---------------------------------------------------------------------------
# 5. 사진 없는 도착 경로는 막지 않는다 — 사장님 수동 도착·기존 기사 API 호환
# ---------------------------------------------------------------------------

def test_admin_mark_arrived_without_photo_still_works(client, tmp_store, stub_dk, captured_push):
    created = _create(client, session_id="photo-first-admin-0001", handoff_type="direct")
    order_id = created["order_id"]
    _to_delivering(client, order_id)

    _admin_login(client)
    resp = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["order"]["driver_arrived_at"] != ""
    assert resp.json()["order"]["driver_arrival_photo_data_url"] == ""
    # 화면은 사진 없이 도착 기록이 있으면 '도착 완료' 상태를 그대로 보여 준다 (arrived 분기)
    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["driver_arrived_at"] != ""
    assert summary["driver_arrival_photo_data_url"] == ""


def test_backend_driver_arrive_api_unchanged_without_photo(client, tmp_store, stub_dk):
    """백엔드 /api/driver/{id}/arrive 는 사진 없이도 받는다 — 순서 강제는 /driver 화면에서만.

    구버전 캐시 페이지·기존 테스트·다른 도착 경로(mark-arrived·ping-arrival)를 깨지 않기 위해서다.
    """
    created = _create(client, session_id="photo-first-legacy-0001", handoff_type="direct")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200, resp.text
    assert resp.json()["order"]["driver_arrived_at"] != ""


@pytest.mark.parametrize("name", ["driver.html"])
def test_driver_inline_js_parses_with_esprima_photo_first(name):
    esprima = pytest.importorskip("esprima")
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", name)
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
