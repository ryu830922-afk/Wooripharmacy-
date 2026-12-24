# -*- coding: utf-8 -*-
"""📷 도착 위치 사진 2장 + 📦 맡겨주세요(leave_at_door) 기사 화면 버튼 전환.

연욱님 요청(2026-12-24):
- "배달기사도착했습니다 버튼 안 눌렀는데 맡겼습니다 빠른픽업 부탁드립니다 자동으로 떴어
   사진을 2장정도 찍을수있게 만들어줘"
- "맡겨주세요 손님주문접수하면 배달기사 공유화면에 사진찍고나서 배달기사 도착했습니다 대신
   맡겼습니다 버튼 누를수 있도록하고 그리고 맡겼습니다 빠른 픽업 부탁드립니다 안내 나올수있게해줘"
"""

from __future__ import annotations

import base64
import os
import re
import sqlite3

import pytest

import orders as orders_mod
import server as server_mod

LEAVE_MSG = orders_mod.LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE


def _photo(tag: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + tag + b"0" * 120).decode("ascii")


PHOTO_A = _photo(b"AAAA")
PHOTO_B = _photo(b"BBBB")
PHOTO_C = _photo(b"CCCC")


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


def _arrive_pushes(captured_push):
    return [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]


# ---------------------------------------------------------------------------
# 1. /api/driver/{order_id} 에 handoff_type 포함
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "handoff_type",
    ["direct", "leave_at_door", ""],
)
def test_driver_api_exposes_handoff_type(client, tmp_store, stub_dk, handoff_type):
    overrides = {}
    if handoff_type:
        overrides["handoff_type"] = handoff_type
        if handoff_type == "leave_at_door":
            overrides["room_number"] = "I동 502호"
    created = _create(client, **overrides)
    order_id = created["order_id"]
    token = tmp_store.get_order(order_id)["driver_token"]
    summary = client.get(f"/api/driver/{order_id}", params={"token": token}).json()["order"]
    assert summary["handoff_type"] == handoff_type
    if handoff_type == "leave_at_door":
        assert summary["room_number"] == "I동 502호"
    # 위치 전송 응답의 order 에도 같은 값이 실린다
    loc = client.post(
        f"/api/driver/{order_id}/location", json={"token": token, "lat": 10.73, "lng": 106.71}
    )
    assert loc.status_code == 200, loc.text
    assert loc.json()["order"]["handoff_type"] == handoff_type


# ---------------------------------------------------------------------------
# 2. 사진 2장 — 두 번째 사진이 첫 사진을 덮어쓰지 않는다
# ---------------------------------------------------------------------------

def test_two_arrival_photos_are_kept_and_third_is_rejected(client, tmp_store, stub_dk):
    created = _create(client, handoff_type="leave_at_door", room_number="I동 502호")
    order_id = created["order_id"]
    order_token = created["order_token"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    first = client.post(f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": PHOTO_A})
    assert first.status_code == 200, first.text
    assert first.json()["photo_count"] == 1
    assert first.json()["max_photos"] == 2
    assert first.json()["driver_arrival_photos"] == [PHOTO_A]
    assert first.json()["driver_arrival_photo_data_url"] == PHOTO_A

    second = client.post(f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": PHOTO_B})
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["photo_count"] == 2
    # 두 번째 사진이 첫 번째 사진을 덮어쓰지 않는다
    assert body["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]
    assert body["driver_arrival_photo_data_url"] == PHOTO_A  # 기존 단일 필드는 첫 번째 사진
    assert [p["src"] if "src" in p else p for p in body["order"]["driver_arrival_photos"]] == [PHOTO_A, PHOTO_B]

    third = client.post(f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": PHOTO_C})
    assert third.status_code == 409
    assert third.json()["code"] == "photo_limit"
    assert "최대 2장" in third.json()["error"]

    # 손님 폴링·기사 요약·사장님 주문판·DB 모두 사진 2장을 같은 순서로 본다
    polled = client.get(f"/api/orders/{order_id}", params={"token": order_token}).json()["order"]
    assert polled["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]
    assert polled["driver_arrival_photo_data_url"] == PHOTO_A
    driver = client.get(f"/api/driver/{order_id}", params={"token": dtoken}).json()["order"]
    assert driver["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]
    _admin_login(client)
    card = next(o for o in client.get("/api/admin/orders").json()["orders"] if o["order_id"] == order_id)
    assert card["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]
    stored = tmp_store.get_order(order_id)
    assert stored["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]

    # 사진만 2장 올라간 상태 — 아직 도착하지 않았다
    assert stored["driver_arrived_at"] == ""


def test_legacy_single_photo_row_reads_as_one_item_list(tmp_store):
    """예전 주문(단일 사진 필드만 있고 JSON 목록 없음)도 1장 목록으로 읽힌다."""
    row = {"driver_arrival_photo_data_url": PHOTO_A, "driver_arrival_photo_at": "2026-12-24T10:00:00+07:00"}
    assert orders_mod.load_driver_arrival_photos(row) == [PHOTO_A]
    row_with_json = {"driver_arrival_photo_data_url": PHOTO_A, "driver_arrival_photos_json": "[]"}
    assert orders_mod.load_driver_arrival_photos(row_with_json) == [PHOTO_A]
    broken_json = {"driver_arrival_photo_data_url": PHOTO_A, "driver_arrival_photos_json": "not-json"}
    assert orders_mod.load_driver_arrival_photos(broken_json) == [PHOTO_A]


# ---------------------------------------------------------------------------
# 3. 사진 삭제(다시 찍기) — 도착 전에만
# ---------------------------------------------------------------------------

def test_delete_arrival_photo_before_arrival_then_retake(client, tmp_store, stub_dk):
    created = _create(client, handoff_type="direct")
    order_id = created["order_id"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    for photo in (PHOTO_A, PHOTO_B):
        assert client.post(
            f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": photo}
        ).status_code == 200

    # 1번째 사진 삭제 → 남은 사진(B)이 첫 번째 사진이 된다
    deleted = client.post(f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 0})
    assert deleted.status_code == 200, deleted.text
    body = deleted.json()
    assert body["photo_count"] == 1
    assert body["driver_arrival_photos"] == [PHOTO_B]
    assert body["driver_arrival_photo_data_url"] == PHOTO_B

    # 다시 찍어 2/2 로 채운다
    retake = client.post(f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": PHOTO_C})
    assert retake.status_code == 200, retake.text
    assert retake.json()["driver_arrival_photos"] == [PHOTO_B, PHOTO_C]
    assert retake.json()["photo_count"] == 2

    # 잘못된 번호·토큰
    assert client.post(
        f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 5}
    ).status_code == 404
    assert client.post(
        f"/api/driver/{order_id}/photo/delete", json={"token": "bad", "index": 0}
    ).status_code == 403

    # 도착을 누른 뒤에는 삭제할 수 없다 (손님에게 보여 준 사진 보호)
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    locked = client.post(f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 0})
    assert locked.status_code == 409
    assert locked.json()["code"] == "photo_locked"
    assert tmp_store.get_order(order_id)["driver_arrival_photos"] == [PHOTO_B, PHOTO_C]


def test_delete_all_photos_before_arrival_locks_arrive_again(client, tmp_store, stub_dk):
    created = _create(client, handoff_type="direct")
    order_id = created["order_id"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(
        f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": PHOTO_A}
    ).status_code == 200
    deleted = client.post(f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 0})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["driver_arrival_photos"] == []
    assert deleted.json()["driver_arrival_photo_data_url"] == ""
    summary = client.get(f"/api/driver/{order_id}", params={"token": dtoken}).json()["order"]
    assert summary["driver_arrival_photos"] == []
    assert summary["driver_arrival_photo_data_url"] == ""


# ---------------------------------------------------------------------------
# 4. 사진 업로드만으로는 안내·푸시 없음 — 도착/맡겼습니다를 누를 때 사진 전부와 1회
# ---------------------------------------------------------------------------

def test_photo_upload_sends_nothing_then_arrive_sends_notice_once_with_two_photos(
    client, tmp_store, stub_dk, captured_push
):
    sid = "two-photo-leave-0001"
    created = _create(client, session_id=sid, handoff_type="leave_at_door", room_number="I동 502호")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    for photo in (PHOTO_A, PHOTO_B):
        resp = client.post(f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": photo})
        assert resp.status_code == 200, resp.text
        assert resp.json()["chat_notice_sent"] is False

    # 사진 2장만 올라온 상태: 도착/맡겼습니다 채팅 안내 0개, 도착 푸시 0개
    texts_before = _assistant_texts(_session_messages(client, sid))
    assert LEAVE_MSG not in texts_before
    assert not any("배달기사가 도착했습니다" in t for t in texts_before)
    assert _arrive_pushes(captured_push) == []
    polled = client.get(f"/api/orders/{order_id}", params={"token": created["order_token"]}).json()["order"]
    assert polled["driver_arrived_at"] == ""
    assert polled["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]

    # '맡겼습니다'(/arrive) — 안내 문구 + 사진 2장 + 푸시 1회
    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200, arrived.text
    assert arrived.json()["changed"] is True
    assert arrived.json()["chat_notice_sent"] is True
    order = arrived.json()["order"]
    assert order["driver_arrived_at"] != ""
    assert order["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(LEAVE_MSG) == 1
    assert not any("배달기사가 도착했습니다" in t for t in texts)
    pushes = _arrive_pushes(captured_push)
    assert len(pushes) == 1 and pushes[0]["body"] == f"{order_id} {LEAVE_MSG}"
    # 손님 조회 응답에도 도착 시각·사진 2장이 함께 온다 (채팅 말풍선·카드·팝업이 모두 이 목록을 그린다)
    polled = client.get(f"/api/orders/{order_id}", params={"token": created["order_token"]}).json()["order"]
    assert polled["driver_arrived_at"] != ""
    assert polled["driver_arrival_photos"] == [PHOTO_A, PHOTO_B]

    # 다시 눌러도 안내·푸시 중복 없음
    again = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    assert _assistant_texts(_session_messages(client, sid)).count(LEAVE_MSG) == 1
    assert len(_arrive_pushes(captured_push)) == 1


def test_direct_photo_upload_sends_nothing_then_arrive_sends_driver_arrived_once(
    client, tmp_store, stub_dk, captured_push
):
    sid = "two-photo-direct-0001"
    created = _create(client, session_id=sid, handoff_type="direct")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    for photo in (PHOTO_A, PHOTO_B):
        assert client.post(
            f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": photo}
        ).status_code == 200
    texts_before = _assistant_texts(_session_messages(client, sid))
    assert not any("배달기사가 도착했습니다" in t for t in texts_before)
    assert _arrive_pushes(captured_push) == []

    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200
    assert arrived.json()["chat_notice_sent"] is True
    texts = _assistant_texts(_session_messages(client, sid))
    assert sum(1 for t in texts if "배달기사가 도착했습니다. (도착 " in t) == 1
    pushes = _arrive_pushes(captured_push)
    assert len(pushes) == 1 and pushes[0]["body"] == f"{order_id} 확인 후 받아 주세요."


def test_admin_mark_arrived_still_works_without_photos(client, tmp_store, stub_dk, captured_push):
    sid = "admin-no-photo-0001"
    created = _create(client, session_id=sid, handoff_type="leave_at_door", room_number="I동 502호")
    order_id = created["order_id"]
    _to_delivering(client, order_id)
    _admin_login(client)
    resp = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["driver_arrived_at"] != ""
    assert order["driver_arrival_photos"] == []
    assert order["driver_arrival_photo_data_url"] == ""
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(LEAVE_MSG) == 1
    assert len(_arrive_pushes(captured_push)) == 1


# ---------------------------------------------------------------------------
# 5. 기사 화면 HTML — 버튼 2 '📦 맡겼습니다' 전환 + 안내 배지 + 사진 2장 UI
# ---------------------------------------------------------------------------

def _driver_html(client) -> str:
    return client.get("/driver/WR-20261224-002", params={"token": "abc"}).text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def test_driver_html_switches_button2_for_leave_at_door_and_keeps_direct(client):
    html = _driver_html(client)
    ui = _block(html, "function updateActionUI() {", "function stopSharing() {")
    assert "var leaveAtDoor = isLeaveAtDoor();" in ui
    # 📦 맡겨주세요 — 도착/도착 완료 대신 '맡겼습니다' 버튼
    assert '"📦 맡겼습니다<span>Đã để hàng</span>"' in ui
    assert '"📦 맡겼습니다<span>📷 먼저 위치 사진을 찍어 주세요 · Chụp ảnh trước</span>"' in ui
    assert '"✅ 맡겼습니다 완료<span>Đã để hàng</span>"' in ui
    assert '"📦 맡겼습니다 완료 " + shortTime(arrivedAt) + " · Đã để hàng (" + shortTime(arrivedAt) + ")"' in ui
    # 직접 받을게요 — 기존 '배달기사 도착했습니다' 유지
    assert '"🛵 배달기사 도착했습니다<span>Đã đến nơi</span>"' in ui
    assert '"🛵 배달기사 도착했습니다<span>📷 먼저 위치 사진을 찍어 주세요 · Chụp ảnh trước</span>"' in ui
    assert '"✅ 배달기사 도착 완료<span>Đã đến nơi</span>"' in ui
    # 같은 사진 선행 잠금 조건
    assert "arriveBtn.disabled = busy.arrive || final || !hasPhoto;" in ui


def test_driver_html_handoff_helper_texts_for_both_types(client):
    html = _driver_html(client)
    assert "function actionHintHtml(handoff) {" in html
    assert "사진 찍기 → 맡겼습니다 → 배달 완료 순서로 눌러 주세요.<br>Nhấn theo thứ tự: Chụp ảnh → Đã để hàng → Đã giao hàng." in html
    assert "사진 찍기 → 도착 → 배달 완료 순서로 눌러 주세요.<br>Nhấn theo thứ tự: Chụp ảnh → Đã đến nơi → Đã giao hàng." in html
    render = _block(html, "function renderOrder() {", "// 📷 도착 위치 사진 목록(최대 2장)")
    assert 'var handoff = String(order.handoff_type || "").trim();' in render
    assert '$("actionHint").innerHTML = actionHintHtml(handoff);' in render


def test_driver_html_shows_leave_at_door_badge_in_info_card(client):
    html = _driver_html(client)
    info = _block(html, '<section id="infoCard"', "<!-- 📷 배달 처리")
    assert 'id="handoffBanner"' in info
    assert html.index('id="handoffBanner"') > -1
    assert "function renderHandoffBadge() {" in html
    is_fn = _block(html, "function isLeaveAtDoor() {", "function actionHintHtml(handoff) {")
    assert 'String(order.handoff_type || "").trim() === "leave_at_door"' in is_fn
    badge_fn = _block(html, "function renderHandoffBadge() {", "var lastPhotoThumbsKey")
    assert "if (!isLeaveAtDoor()) {" in badge_fn
    assert '"📦 Hãy để hàng lại · 맡겨주세요"' in badge_fn
    assert '"📝 " + noteVi' in badge_fn
    assert "문 앞/맡기기" not in badge_fn
    assert ".handoff-banner {" in html
    render = _block(html, "function renderOrder() {", "// 📷 도착 위치 사진 목록(최대 2장)")
    assert "renderHandoffBadge();" in render


def test_driver_html_has_two_photo_ui_with_delete_and_count(client):
    html = _driver_html(client)
    assert "var MAX_ARRIVAL_PHOTOS = 2;" in html
    assert 'id="photoThumbs"' in html
    assert ".photo-thumbs.two { grid-template-columns: 1fr 1fr; }" in html
    assert ".photo-del-btn {" in html
    ui = _block(html, "function updateActionUI() {", "function stopSharing() {")
    assert '"📷 위치 사진 찍기 (1/2)<span>Chụp ảnh giao hàng</span>"' in ui
    assert '"📷 사진 추가 찍기 (2/2)<span>Chụp thêm ảnh giao hàng</span>"' in ui
    assert 'photoBtn.classList.toggle("hidden", photoCount >= MAX_ARRIVAL_PHOTOS);' in ui
    assert '"📷 도착 위치 사진 (" + photoCount + "/" + MAX_ARRIVAL_PHOTOS + ") 등록됨 "' in ui
    thumbs = _block(html, "function renderPhotoThumbs(photos) {", "// 📷 사진(최대 2장)")
    assert 'del.textContent = "✕";' in thumbs
    assert "handleDeletePhoto(idx);" in thumbs
    assert "if (!locked) {" in thumbs
    delete_fn = _block(html, "async function handleDeletePhoto(idx) {", "function toastHint(text) {")
    assert '"/photo/delete"' in delete_fn
    assert "JSON.stringify({ token: TOKEN, index: idx })" in delete_fn
    assert "if (String(order.driver_arrived_at || \"\").trim()) return;" in delete_fn
    # 썸네일 탭 → 크게 보기(몇 번째 사진이든)
    modal = _block(html, "function openPhotoModal(idx) {", "function closePhotoModal() {")
    assert "var photos = arrivalPhotoList(order);" in modal
    assert "$(\"photoModalImg\").src = src;" in modal


def test_chat_and_admin_html_render_both_arrival_photos(client):
    chat = client.get("/chat").text
    assert 'id="trDriverArrivalPhoto2"' in chat and 'id="statusPopupPhoto2"' in chat
    assert "function arrivalPhotoUrlsOf(order)" in chat
    assert ".arrival-photo-grid.two { grid-template-columns: 1fr 1fr; }" in chat
    assert ".arrival-popup-photo-grid.two { grid-template-columns: 1fr 1fr; }" in chat
    assert ".chat-arrival-photos.two .chat-arrival-photo" in chat
    assert "order.driver_arrival_photos" in chat
    sync = _block(chat, "function syncArrivalChatPhoto(order) {", "// 🔔 #statusPopupModal 이 열려 있을 때")
    assert "photoUrls.forEach((src, idx) => {" in sync
    assert 'wrap.className = "chat-arrival-photos";' in sync

    admin = client.get("/admin").text
    assert "order.driver_arrival_photos" in admin
    assert "arrivalPhotoList.forEach((url, idx) => {" in admin
    assert 'el("div", "driver-arrival-photo-row" + (arrivalPhotoList.length > 1 ? " two" : ""))' in admin
    assert "openPhotoModal(url)" in admin


@pytest.mark.parametrize("path", ["/chat", "/admin", "/driver/WR-20261224-002"])
def test_inline_js_parses_with_esprima_two_photos_and_handoff(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path, params={"token": "abc"} if "driver" in path else None).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
