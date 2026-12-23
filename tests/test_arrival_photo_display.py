# -*- coding: utf-8 -*-
"""📷 기사 도착 위치 사진이 손님 주문창에 안 뜨는 문제 수정 — 도착 팝업 사진 + 인라인 카드 사진 + no-store.

원인:
- 손님 /chat 의 '🛵 배달기사가 도착했습니다!' 중앙 팝업(#statusPopupModal)은 화면을 덮고 있고
  [확인했습니다] 를 눌러도 유지되는데(✅ 확인 완료 표시), 팝업 안에는 도착 위치 사진 요소가 없어
  기사가 도착 사진을 올려도 팝업이 떠 있는 동안 손님이 사진을 볼 수 없었다.
- 완료 팝업·인라인 카드에도 사진이 없거나 곧 카드가 숨겨져, 완료된 주문에서는 사진을 볼 수 없었다.
- 손님 주문 조회 GET /api/orders/{order_id} 에 Cache-Control 이 없어 인앱 브라우저(Zalo 등)가
  사진 업로드 전 응답을 캐시해 재사용할 여지가 있었다.

수정:
- #statusPopupModal 안에 #statusPopupPhoto·#statusPopupPhotoHint 추가(탭하면 크게 보기 — photoModal z-index 상향)
- arrivalPhotoUrlOf(order) / syncStatusPopupPhoto(): 도착·수동 도착·5분·7분·완료 팝업에 사진을 즉시 표시,
  renderTracker() 5초 폴링마다 호출해 사진이 팝업 뒤에 올라와도 바로 뜬다.
- 인라인 카드(#trDriverArrivalPhoto)도 같은 도우미 사용 + onerror 시 숨김(이미지 로드 실패 방지)
- GET /api/orders/{order_id} 응답에 Cache-Control: no-store
"""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest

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


def _driver_token(tmp_store, order_id):
    return tmp_store.get_order(order_id)["driver_token"]


def _block(html, start, end):
    return html[html.index(start):html.index(end)]


# ---------------------------------------------------------------------------
# 1. 손님 조회 API — 도착 사진 포함 + Cache-Control: no-store
# ---------------------------------------------------------------------------

def test_customer_order_poll_returns_arrival_photo_with_no_store_header(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    driver_token = _driver_token(tmp_store, order_id)

    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": driver_token}).status_code == 200
    uploaded = client.post(
        f"/api/driver/{order_id}/photo",
        json={"token": driver_token, "photo_data_url": TINY_PHOTO},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["driver_arrival_photo_data_url"] == TINY_PHOTO

    resp = client.get(f"/api/orders/{order_id}", params={"token": customer_token})
    assert resp.status_code == 200, resp.text
    # 📷 인앱 브라우저가 사진 없는 예전 응답을 캐시해 쓰지 않도록 no-store
    assert resp.headers.get("cache-control") == "no-store"
    order = resp.json()["order"]
    assert order["driver_arrived_at"] != ""
    assert order["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert order["driver_arrival_photo_at"] != ""
    assert "driver_token" not in order


def test_customer_order_poll_works_without_photo_with_no_store_header(client, stub_dk):
    data = _create(client)
    resp = client.get(f"/api/orders/{data['order_id']}", params={"token": data["order_token"]})
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.json()["order"]["driver_arrival_photo_data_url"] == ""


# ---------------------------------------------------------------------------
# 2. /chat 도착 팝업 — 도착 위치 사진 표시 + 크게 보기
# ---------------------------------------------------------------------------

def test_chat_status_popup_has_arrival_photo_element_and_css(client):
    html = client.get("/chat").text
    assert 'id="statusPopupPhoto"' in html
    assert 'id="statusPopupPhotoHint"' in html
    assert 'class="arrival-popup-photo hidden"' in html
    assert ".arrival-popup-photo {" in html
    # 팝업(z-index 90)·감사 종료 화면(100)보다 위에 떠야 '크게 보기'가 팝업 뒤에 가리지 않는다
    photo_modal_css = html[html.index(".photo-modal {"):html.index(".photo-modal img")]
    assert "z-index: 110;" in photo_modal_css
    # 도착 팝업 본문 바로 아래(버튼 위)에 사진이 들어간다
    popup = _block(html, '<div id="statusPopupModal"', "<!-- 🎉 배달 완료 3초 뒤 감사 종료 화면")
    assert popup.index('id="statusPopupDesc"') < popup.index('id="statusPopupPhoto"') < popup.index('id="statusPopupAck"')


def test_chat_sync_status_popup_photo_shows_photo_for_arrival_popups(client):
    html = client.get("/chat").text
    assert "function arrivalPhotoUrlOf(order)" in html
    assert "function syncStatusPopupPhoto()" in html
    sync = _block(html, "function syncStatusPopupPhoto() {", "// 🔔 #statusPopupModal 이 열려 있을 때")
    assert '["arrived", "manual", "5m", "7m", "completed"]' in sync
    assert "arrivalPhotoUrlOf(tracker.order)" in sync
    assert 'img.classList.remove("hidden")' in sync
    assert 'if (img.getAttribute("src") !== photoUrl) img.src = photoUrl;' in sync
    assert "img.onerror" in sync
    # 팝업을 열 때 + 5초 주문 폴링(renderTracker)마다 사진을 즉시 맞춘다
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "syncStatusPopupPhoto();" in show
    render = _block(html, "function renderTracker() {", "// 채팅창 위 얇은 고정 상태 바")
    assert "syncStatusPopupPhoto();" in render
    # 닫을 때는 사진을 숨긴다
    close = _block(html, "function closeStatusPopup() {", "// 🎉 배달 완료 3초 뒤 감사 종료 화면")
    assert "syncStatusPopupPhoto();" in close


def test_chat_popup_photo_click_opens_large_photo_modal(client):
    html = client.get("/chat").text
    assert '$("statusPopupPhoto").addEventListener("click", () => {' in html
    block = _block(html, '$("statusPopupPhoto").addEventListener("click", () => {', "    if (chip) sendMessage(chip.textContent, { quickReply: true });")
    assert 'openPhotoModal(img ? img.getAttribute("src") || "" : "");' in block


def test_chat_inline_arrival_card_photo_uses_same_helper_and_error_fallback(client):
    html = client.get("/chat").text
    fn = _block(html, "function updateTrackerArrival(order) {", "// ---- 🔒 사장님 전용 상태 버튼 (인라인 카드 안")
    assert "const photoUrl = arrivalPhotoUrlOf(order);" in fn
    assert "img.onerror" in fn
    assert 'img.classList.remove("hidden")' in fn
    assert 'if (img.getAttribute("src") !== photoUrl) img.src = photoUrl;' in fn
    # 크게 보기 클릭은 그대로 유지
    assert '$("trDriverArrivalPhoto").addEventListener("click", () => {' in html


def test_chat_arrival_message_bubble_gets_photo_too(client):
    html = client.get("/chat").text
    assert ".chat-arrival-photo {" in html
    assert "function syncArrivalChatPhoto(order)" in html
    fn = _block(html, "function syncArrivalChatPhoto(order) {", "// 🔔 #statusPopupModal 이 열려 있을 때")
    assert 'querySelectorAll("#chatList .msg.assistant .bubble")' in fn
    assert 'indexOf("배달기사가 도착했습니다") >= 0' in fn
    assert "arrivalPhotoUrlOf(order)" in fn
    assert "openPhotoModal(img.getAttribute(\"src\") || \"\")" in fn
    # renderTracker() 5초 폴링마다 사진이 늦게 올라와도 말풍선에 바로 붙는다
    render = _block(html, "function renderTracker() {", "// 채팅창 위 얇은 고정 상태 바")
    assert "updateTrackerArrival(order);" in render
    assert "syncArrivalChatPhoto(order);" in render


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
