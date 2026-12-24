# -*- coding: utf-8 -*-
"""📍 손님 /chat 도착 팝업 2버튼 동작 세분화.

연욱님 요청(2026-12-24): "주문장소가 맞습니다 누르면 자동창 꺼지고, 주문장소가 아니에요 누르면
잠시만요 기사한테 확인해보겠습니다 하고 뜨워줘"

- [주문장소가 맞습니다](confirmed):
  · 기존 ack-arrival API 그대로 호출(customer_arrival_ack + 긴급 알람 중지 + 확인 완료 배지·기사 배너 유지)
  · 성공하면 #statusPopupModal 팝업을 즉시 자동 닫기
- [주문 장소가 아니에요](wrong):
  · 기존 ack-arrival API 그대로 호출(wrong 기록 + /driver '주소를 다시 확인해 주세요' 배너 + /admin 배지)
  · 팝업 본문을 정확한 문구 '잠시만요 기사한테 확인해보겠습니다' 로 바꾸고 [확인] 버튼만 남긴다
  · 같은 문구가 손님 채팅 답장에도 남는다 (서버가 ack-arrival 때 채팅 말풍선 1개 — 중복 말풍선은 없다)
- 인라인 카드·도착 말풍선의 2버튼도 같은 규칙(팝업이 열려 있으면 팝업에 안내, 아니면 토스트 안내)
"""

from __future__ import annotations

import pytest

import orders as orders_mod

EXACT_TEXT = "잠시만요 기사한테 확인해보겠습니다"


def _chat(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. 팝업 [주문장소가 맞습니다] → 자동 닫기
# ---------------------------------------------------------------------------

def test_popup_confirmed_auto_closes_after_success(client):
    html = _chat(client)
    assert '$("statusPopupAck").addEventListener("click", confirmStatusPopup);' in html
    assert '$("statusPopupWrong").addEventListener("click", () => confirmStatusPopup("wrong"));' in html
    ack = _block(html, "async function confirmArrivalAckFromPopup() {", "// 🔔 '소리·알림 켜기' 버튼")
    # 기존 API 호출·긴급 알람 중지·카드/말풍선 동기화는 그대로
    assert "stopUrgentAlarm();" in ack
    assert '"/api/orders/" + encodeURIComponent(tracker.orderId) + "/ack-arrival"' in ack
    assert "JSON.stringify({ token: tracker.token, choice: pick })" in ack
    assert "renderTracker();" in ack
    assert "syncArrivalAckButtons();" in ack
    # 성공(sentAck || alreadySame) 분기
    success = ack[ack.index("if (sentAck || alreadySame) {"):ack.index("closeStatusPopup();\n      toast(\"✅ 확인했습니다\");")]
    # confirmed → closeStatusPopup() 로 팝업 자동 닫기
    assert 'if (pick === "wrong") {' in success
    assert "} else {" in success
    else_branch = success[success.index("} else {"):]
    assert "closeStatusPopup();" in else_branch
    assert 'toast("✅ 도착 확인을 알렸어요");' in else_branch
    # wrong 분기에는 팝업을 닫는 closeStatusPopup() 이 없다 (안내를 읽고 [확인]으로 닫는다)
    wrong_branch = success[success.index('if (pick === "wrong") {'):success.index("} else {")]
    assert "closeStatusPopup();" not in wrong_branch
    assert "showArrivalWrongNoticeInPopup();" in wrong_branch
    assert 'toast("잠시만요 기사한테 확인해보겠습니다");' in wrong_branch
    # 확인 완료 배지·드라이버 배너는 서버 상태(arrival_location_status)로 유지된다
    assert "tracker.order = data.order;" in ack
    assert "data.order" in ack


# ---------------------------------------------------------------------------
# 2. 팝업 [주문 장소가 아니에요] → '잠시만요 기사한테 확인해보겠습니다' 안내
# ---------------------------------------------------------------------------

def test_popup_wrong_shows_exact_notice_with_confirm_button(client):
    html = _chat(client)
    assert f'const ARRIVAL_WRONG_NOTICE_TEXT = "{EXACT_TEXT}";' in html
    notice = _block(html, "function showArrivalWrongNoticeInPopup() {", "// 🎉 배달 완료")
    # 팝업이 열려 있을 때만 동작 (닫혀 있으면 false)
    assert 'if (!modal || modal.classList.contains("hidden")) return false;' in notice
    assert "statusPopup.wrongNotice = true;" in notice
    # 본문을 정확한 문구로 교체 + 빨간 강조 박스
    assert "desc.textContent = ARRIVAL_WRONG_NOTICE_TEXT;" in notice
    assert 'desc.classList.add("wrong-notice");' in notice
    # 선택 버튼 2개는 숨기고 [확인] 버튼 하나만 크게
    assert 'ackRow.classList.add("hidden");' in notice
    assert 'closeBtn.textContent = "확인";' in notice
    assert 'closeBtn.classList.add("confirm");' in notice
    assert "return true;" in notice
    # CSS — 본문 강조 + [확인] 버튼 스타일
    assert ".arrival-popup-desc.wrong-notice {" in html
    assert ".arrival-popup-close.confirm {" in html
    assert "background: #0f766e; color: #fff; font-size: 17px; font-weight: 900;" in html


def test_popup_resets_wrong_notice_state_when_reopened_or_closed(client):
    html = _chat(client)
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "statusPopup.wrongNotice = false;" in show
    assert 'if (desc) desc.textContent = descText;' in show
    assert 'if (desc) desc.classList.remove("wrong-notice");' in show
    assert 'ackRow.classList.remove("has-choice", "hidden");' in show
    assert 'closeBtn.classList.remove("confirm"); closeBtn.textContent = "닫기";' in show
    close = _block(html, "function closeStatusPopup() {", "// 📍 '주문 장소가 아니에요' 선택 — 팝업 본문을")
    assert "statusPopup.wrongNotice = false;" in close
    assert 'if (modal) modal.classList.add("hidden");' in close


# ---------------------------------------------------------------------------
# 3. 인라인 카드 · 도착 말풍선 버튼도 같은 규칙
# ---------------------------------------------------------------------------

def test_inline_card_and_bubble_buttons_follow_same_rule(client):
    html = _chat(client)
    bubble = _block(html, "async function ackDriverArrivalFromBubble(btn) {", "async function ackDriverArrival() {")
    card = _block(html, "async function ackDriverArrival() {", "// 📋 내 주문 — 진행 중 주문이 있으면")
    for fn in (bubble, card):
        assert 'pick === "wrong"' in fn or 'choice === "wrong"' in fn
        # 팝업이 열려 있으면 같은 팝업 안내, 아니면 토스트로 정확한 문구
        assert 'if (!showArrivalWrongNoticeInPopup()) toast("잠시만요 기사한테 확인해보겠습니다");' in fn
        # confirmed → 열려 있는 팝업이 있으면 닫는다
        assert "if (statusPopup.open) closeStatusPopup();" in fn
    # 인라인 카드 버튼 리스너는 그대로
    assert '$("trArrivalAckBtn").addEventListener("click", () => { ackDriverArrival("confirmed"); });' in html
    assert '$("trArrivalWrongBtn").addEventListener("click", () => { ackDriverArrival("wrong"); });' in html


# ---------------------------------------------------------------------------
# 4. 채팅 말풍선 — 서버가 wrong 선택 시 정확한 문구를 1개만 남긴다 (중복 없음)
# ---------------------------------------------------------------------------

def test_wrong_choice_chat_message_contains_exact_phrase_once(client, tmp_store, stub_dk):
    # 서버 상수
    assert orders_mod.ARRIVAL_LOCATION_WRONG_CHAT_MESSAGE.startswith(EXACT_TEXT)
    assert orders_mod.arrival_location_chat_message("wrong").startswith(EXACT_TEXT)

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
        "session_id": "arr-wrong-msg-0001",
    }
    created = client.post("/api/orders", json=payload)
    assert created.status_code == 201, created.text
    order_id, token = created.json()["order_id"], created.json()["order_token"]
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"}).status_code == 200
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200

    resp = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "wrong"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["chat_notice_sent"] is True
    assert body["arrival_location_status"] == "wrong"
    # ack-arrival 응답의 order 에도 wrong 상태 + 시각이 실려 온다 (팝업 안내·배지 유지)
    assert body["order"]["arrival_location_status"] == "wrong"
    assert body["order"]["arrival_location_responded_at"]

    messages = client.get("/api/chat/session/arr-wrong-msg-0001/messages", params={"after_id": 0}).json()["messages"]
    assistant_texts = [m["text"] for m in messages if m.get("role") == "assistant"]
    wrong_bubbles = [t for t in assistant_texts if EXACT_TEXT in t]
    # 정확한 문구가 들어간 말풍선은 딱 1개 (중복 말풍선 없음)
    assert len(wrong_bubbles) == 1
    assert wrong_bubbles[0] == orders_mod.ARRIVAL_LOCATION_WRONG_CHAT_MESSAGE
    # 같은 선택을 다시 보내도 채팅 말풍선이 늘지 않는다
    again = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": "wrong"})
    assert again.status_code == 200
    assert again.json()["chat_notice_sent"] is False
    messages2 = client.get("/api/chat/session/arr-wrong-msg-0001/messages", params={"after_id": 0}).json()["messages"]
    assert sum(1 for m in messages2 if m.get("role") == "assistant" and EXACT_TEXT in m["text"]) == 1


# ---------------------------------------------------------------------------
# 5. 인라인 JS 문법 검사
# ---------------------------------------------------------------------------

def test_inline_js_parses_with_esprima_wrong_notice(client):
    esprima = pytest.importorskip("esprima")
    import re

    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
