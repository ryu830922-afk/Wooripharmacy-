# -*- coding: utf-8 -*-
"""🚨 10분 무응답 자동 취소 후 —
1. 창을 닫고 다시 열어도 초기화하지 않는다 (arrival_auto_cancelled)
2. [재주문] → 이전 배달료 2배 안내(80,000동 → 160,000동) + 전체메뉴보기·예약주문 다시 열기
   → 새 주문 접수 시 배달료 2배(160,000동) 적용 후 재주문 상태 소비
3. [다음에 주문할게요] → "개인사정으로 인한 주문취소시 더이상 우리약국에서 주문할수 없습니다"
   + 자동 주문 차단(blocked_customers · 세션 customer_blocked)
4. 다시 열어도 차단된 손님은 모든 버튼 비활성화 · POST /api/chat·/api/orders 403
5. 일반 수동 취소(재고소진 등)는 기존처럼 재주문 가능 (자동 차단·잠금 없음)
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

import pytest

import orders as orders_mod

VN_TZ = orders_mod.VN_TZ
MSG_10M = "🚨 10분 무응답으로 인해 배달 주문 취소하겠습니다. 재주문 시 배달료 추가 청구됩니다."
BLOCK_MESSAGE = "개인사정으로 인한 주문취소시 더이상 우리약국에서 주문할수 없습니다"
REORDER_MSG_80K = (
    "🔄 재주문 안내 — 지난 주문의 배달료 80,000동의 2배인 160,000동으로 재주문됩니다. "
    "아래 [📋 전체메뉴보기]에서 다시 주문해 주세요."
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


def _to_delivering(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    )
    assert resp.status_code == 200, resp.text


def _poll(client, order_id, token):
    resp = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


def _session_payload(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _assistant_texts(payload):
    return [m["text"] for m in payload["messages"] if m.get("role") == "assistant"]


def _make_auto_cancelled_order(client, store, sid, *, delivery_fee_vnd=None):
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, store, order_id)
    _backdate_driver_arrived(store, order_id, 601)
    order = _poll(client, order_id, token)
    assert order["status"] == "cancelled"
    assert order["arrival_auto_cancelled"] is True
    if delivery_fee_vnd is not None:
        _set_order_fields(store, order_id, delivery_fee_vnd=delivery_fee_vnd)
    return order_id, token


# ---------------------------------------------------------------------------
# 1. 🔄 [재주문] — 이전 배달료 2배 안내 (80,000동 → 160,000동) + 새 주문 접수 시 2배 적용
# ---------------------------------------------------------------------------

def test_reorder_doubles_previous_delivery_fee_in_message_and_new_order(client, tmp_store, stub_dk):
    sid = "acr-reorder-0001"
    order_id, _token = _make_auto_cancelled_order(client, tmp_store, sid, delivery_fee_vnd=80000)

    resp = client.post(
        f"/api/orders/{order_id}/auto-cancel-reorder", json={"session_id": sid}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["changed"] is True
    assert body["message"] == REORDER_MSG_80K
    assert "80,000동" in body["message"] and "160,000동" in body["message"]
    assert body["reorder"]["active"] is True
    assert body["reorder"]["from_order_id"] == order_id
    assert body["reorder"]["previous_delivery_fee_vnd"] == 80000
    assert body["reorder"]["fee_multiplier"] == 2
    assert body["reorder"]["reorder_delivery_fee_vnd"] == 160000

    payload = _session_payload(client, sid)
    texts = _assistant_texts(payload)
    assert texts.count(REORDER_MSG_80K) == 1
    assert payload["arrival_auto_cancelled"] is True
    assert payload["reorder"]["active"] is True
    assert payload["reorder"]["reorder_delivery_fee_vnd"] == 160000

    # 다시 눌러도 안내 채팅은 중복 추가되지 않는다
    again = client.post(f"/api/orders/{order_id}/auto-cancel-reorder", json={"session_id": sid})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert _assistant_texts(_session_payload(client, sid)).count(REORDER_MSG_80K) == 1

    # 🔄 재주문 새 주문 접수 — 이전 배달료 80,000동의 2배인 160,000동이 적용된다
    new_created = _create(client, session_id=sid)
    new_order = new_created["order"]
    assert new_order["delivery_fee_vnd"] == 160000
    assert new_order["subtotal_vnd"] == 105000
    assert new_order["total_vnd"] == 105000 + 160000
    assert "2배" in new_order["delivery_fee_reason"]
    assert "80,000동" in new_order["delivery_fee_reason"] and "160,000동" in new_order["delivery_fee_reason"]

    # 재주문 배율은 새 주문에 소비되어 초기화된다 — 다음 주문은 정상 배달료(좌표 없음 → 0동)
    after_payload = _session_payload(client, sid)
    assert after_payload["reorder"] is None
    assert after_payload["arrival_auto_cancelled"] is False
    assert after_payload["latest_order_id"] == new_created["order_id"]
    third = _create(client, session_id=sid)
    assert third["order"]["delivery_fee_vnd"] == 0


def test_reorder_rejects_wrong_session_and_non_auto_cancelled_order(client, tmp_store, stub_dk):
    sid = "acr-reorder-0002"
    order_id, _token = _make_auto_cancelled_order(client, tmp_store, sid, delivery_fee_vnd=80000)

    wrong = client.post(f"/api/orders/{order_id}/auto-cancel-reorder", json={"session_id": "other-session-0002"})
    assert wrong.status_code == 403
    assert wrong.json()["code"] == "forbidden"

    # 일반 수동 취소(재고소진) 주문은 재주문 대상이 아니다 — 409
    sid_manual = "acr-reorder-0003"
    created = _create(client, session_id=sid_manual)
    _admin_login(client)
    resp = client.post(
        f"/api/admin/orders/{created['order_id']}/status", json={"status": "cancelled", "reason": "재고소진"}
    )
    assert resp.status_code == 200, resp.text
    not_auto = client.post(
        f"/api/orders/{created['order_id']}/auto-cancel-reorder", json={"session_id": sid_manual}
    )
    assert not_auto.status_code == 409
    assert not_auto.json()["code"] == "not_auto_cancelled"


# ---------------------------------------------------------------------------
# 2. 👋 [다음에 주문할게요] — '개인사정으로 인한 주문취소' 자동 주문 차단
# ---------------------------------------------------------------------------

def test_decline_blocks_customer_and_returns_exact_message(client, tmp_store, stub_dk):
    sid = "acr-decline-0001"
    order_id, _token = _make_auto_cancelled_order(client, tmp_store, sid)

    wrong = client.post(f"/api/orders/{order_id}/auto-cancel-decline", json={"session_id": "other-session-0001"})
    assert wrong.status_code == 403

    resp = client.post(f"/api/orders/{order_id}/auto-cancel-decline", json={"session_id": sid})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["customer_blocked"] is True
    assert body["message"] == BLOCK_MESSAGE
    assert body["blocked_customer"]["phone_norm"] == "0901234567"
    assert "개인사정으로 인한 주문취소" in body["blocked_customer"]["reason"]
    assert body["blocked_customer"]["order_id"] == order_id

    # 차단 목록에 저장됐다
    _admin_login(client)
    blocked = client.get("/api/admin/blocked-customers").json()["blocked_customers"]
    assert any(b["phone_norm"] == "0901234567" for b in blocked)

    payload = _session_payload(client, sid)
    assert payload["customer_blocked"] is True
    texts = _assistant_texts(payload)
    assert texts.count(BLOCK_MESSAGE) == 1

    # 다시 열었을 때도 차단 — 새 세션 주소·다른 전화번호여도 세션 차단으로 403
    orders_resp = client.post(
        "/api/orders",
        json=order_payload(session_id=sid, phone="091 999 8888", customer_name="다른이름"),
    )
    assert orders_resp.status_code == 403
    assert orders_resp.json()["code"] == "customer_blocked"
    # 같은 전화번호는 다른 세션이어도 차단
    phone_resp = client.post(
        "/api/orders", json=order_payload(session_id="acr-decline-other-0002", phone="090 123 4567")
    )
    assert phone_resp.status_code == 403
    assert phone_resp.json()["code"] == "customer_blocked"

    # POST /api/chat 도 403 + 차단 문구
    chat_resp = client.post(
        "/api/chat",
        json={"session_id": sid, "messages": [{"role": "user", "content": "약 주문할게요"}]},
    )
    assert chat_resp.status_code == 403
    assert chat_resp.json()["code"] == "customer_blocked"
    assert chat_resp.json()["message"] == BLOCK_MESSAGE


def test_admin_unblock_clears_session_blocked_flag(client, tmp_store, stub_dk):
    sid = "acr-decline-0002"
    order_id, _token = _make_auto_cancelled_order(client, tmp_store, sid)
    assert client.post(f"/api/orders/{order_id}/auto-cancel-decline", json={"session_id": sid}).status_code == 200
    assert _session_payload(client, sid)["customer_blocked"] is True

    _admin_login(client)
    blocked = client.get("/api/admin/blocked-customers").json()["blocked_customers"]
    target = [b for b in blocked if b["phone_norm"] == "0901234567"][0]
    resp = client.delete(f"/api/admin/blocked-customers/{target['id']}")
    assert resp.status_code == 200, resp.text

    payload = _session_payload(client, sid)
    assert payload["customer_blocked"] is False
    # 차단 해제 후에는 주문도 다시 가능
    created = _create(client, session_id=sid)
    assert created["order_id"]


def test_manual_cancel_stays_reorderable_and_not_blocked(client, tmp_store, stub_dk):
    sid = "acr-manual-0001"
    created = _create(client, session_id=sid)
    _admin_login(client)
    resp = client.post(
        f"/api/admin/orders/{created['order_id']}/status", json={"status": "cancelled", "reason": "재고소진"}
    )
    assert resp.status_code == 200, resp.text
    payload = _session_payload(client, sid)
    assert payload["latest_order_status"] == "cancelled"
    assert payload["arrival_auto_cancelled"] is False
    assert payload["customer_blocked"] is False
    assert payload["reorder"] is None
    # 수동 취소 주문에는 [다음에 주문할게요] 차단도 동작하지 않는다
    decline = client.post(
        f"/api/orders/{created['order_id']}/auto-cancel-decline", json={"session_id": sid}
    )
    assert decline.status_code == 409
    assert _session_payload(client, sid)["customer_blocked"] is False
    # 수동 취소 뒤에도 새 주문 가능
    assert _create(client, session_id=sid)["order_id"]


# ---------------------------------------------------------------------------
# 3. /chat 화면 — [재주문] · [다음에 주문할게요] · 차단 시 모든 버튼 비활성화
# ---------------------------------------------------------------------------

def test_chat_page_has_reorder_and_decline_buttons_and_blocked_notice(client):
    html = client.get("/chat").text
    # 🚨 10분 무응답 자동 취소 — [재주문] · [다음에 주문할게요] 버튼
    assert 'id="autoCancelActions"' in html
    assert 'id="reorderBtn"' in html and "🔄 재주문" in html
    assert 'id="autoCancelDeclineBtn"' in html and "👋 다음에 주문할게요" in html
    # 🚫 자동 주문 차단 안내 배너 (정확한 문구)
    assert 'id="customerBlockedNotice"' in html
    assert BLOCK_MESSAGE in html
    # 🔄 재주문 배달료 안내 (장바구니)
    assert 'id="reorderFeeNotice"' in html
    assert "재주문 배달료: " in html
    # handlers — 서버에 session_id 와 함께 요청
    reorder_fn = html[html.index("async function handleAutoCancelReorder() {"):html.index("async function handleAutoCancelDecline() {")]
    assert '"/auto-cancel-reorder"' in reorder_fn
    assert "body: JSON.stringify({ session_id: sessionId })" in reorder_fn
    assert "applyReorderAcceptedState(data.reorder || {});" in reorder_fn
    decline_fn = html[html.index("async function handleAutoCancelDecline() {"):html.index("function isOrderInProgress() {")]
    assert '"/auto-cancel-decline"' in decline_fn
    assert "body: JSON.stringify({ session_id: sessionId })" in decline_fn
    assert "applyCustomerBlockedState(true);" in decline_fn
    assert "$(\"reorderBtn\").addEventListener(\"click\", handleAutoCancelReorder);" in html
    assert "$(\"autoCancelDeclineBtn\").addEventListener(\"click\", handleAutoCancelDecline);" in html


def test_chat_page_reorder_state_unlocks_menu_and_blocked_state_disables_everything(client):
    html = client.get("/chat").text
    # 상태 판정 — 차단 > 재주문 수락 > 자동 취소 잠금
    lock_fn = html[html.index("function isArrivalAutoCancelLocked() {"):html.index("function applyArrivalAutoCancelState(")]
    assert "if (customerBlocked) return true;" in lock_fn
    assert "if (reorderAccepted) return false;" in lock_fn
    assert "if (order && order.arrival_auto_cancelled === true);" in lock_fn or "order.arrival_auto_cancelled === true" in lock_fn
    # [재주문] 수락 → 배달료 2배 안내 + 전체메뉴보기·예약주문 다시 열림
    reorder_fn = html[html.index("function applyReorderAcceptedState(reorder) {"):html.index("function resetReorderFeeState() {")]
    assert "reorderAccepted = true;" in reorder_fn
    assert "previous_delivery_fee_vnd" in reorder_fn
    assert "fee_multiplier" in reorder_fn
    assert "reorder_delivery_fee_vnd" in reorder_fn
    assert "renderReorderFeeNotice();" in reorder_fn
    fee_fn = html[html.index("function renderReorderFeeNotice() {"):html.index("// 🚨 10분 무응답 자동 취소 — [재주문] · [다음에 주문할게요] 버튼 표시/숨김")]
    assert "이전 배달료 " in fee_fn and "의 " in fee_fn and "배)" in fee_fn
    # 로드 시 서버의 reorder 상태 복원 (새로고침해도 배달료 2배 안내 유지)
    restore = html[html.index("async function restoreChatSession("):html.index("// 🧾 주문접수 안내 말풍선")]
    assert "if (data.reorder && data.reorder.active) applyReorderAcceptedState(data.reorder);" in restore
    assert "applyCustomerBlockedState(data.customer_blocked === true);" in restore
    poll = html[html.index("async function pollSessionMessages()"):html.index("async function restoreChatSession(")]
    assert "applyCustomerBlockedState(data.customer_blocked === true);" in poll
    # 🚫 차단 상태 — 모든 버튼·입력 비활성화 + body.customer-blocked + CSS pointer-events:none
    blocked_fn = html[html.index("function applyCustomerBlockedState(flag) {"):html.index("async function handleAutoCancelReorder() {")]
    assert "document.body.classList.add(\"customer-blocked\");" in blocked_fn
    assert 'document.querySelectorAll("button, input, textarea, select")' in blocked_fn
    assert "node.disabled = true;" in blocked_fn
    assert 'const badge = $("menuHintBadge");' in blocked_fn
    assert "if (badge) badge.classList.add(\"hidden\");" in blocked_fn
    assert "body.customer-blocked button," in html
    assert "pointer-events: none !important;" in html
    # 차단 상태에서는 빠른질문(병원 안내·응급상황 포함)·재주문/다음에 버튼도 비활성화
    assert "const show = !customerBlocked && !reorderAccepted && isArrivalAutoCancelLocked();" in html
    chips = html[html.index("function syncQuickReplyChips() {"):html.index("// 📅 예약주문 · 👋 다음에 주문할게요")]
    assert "if (customerBlocked) {" in chips
    assert "chip.disabled = true;" in chips
    # 채팅 세션 폴링이 입력창을 다시 열지 않는다
    assert "} else if (!MIRROR_MODE && !mirror.active && !sending && !customerBlocked) {" in html
    # 새 세션 초기화 시 재주문·차단 상태도 초기화
    reset = html[html.index("function resetToFreshSession(opts) {"):html.index("// 서버가 알려 준 세션 정보")]
    assert "reorderAccepted = false;" in reset
    assert "customerBlocked = false;" in reset
    assert "document.body.classList.remove(\"customer-blocked\");" in reset
    # 차단된 손님은 재주문 안내도 받을 수 없다
    reorder_fn = html[html.index("async function handleAutoCancelReorder() {"):html.index("async function handleAutoCancelDecline() {")]
    assert "if (mirror.active || customerBlocked) return;" in reorder_fn


@pytest.mark.parametrize("name", ["chat.html", "admin.html"])
def test_inline_js_parses_with_esprima_auto_cancel_reorder_block(name):
    esprima = pytest.importorskip("esprima")
    from pathlib import Path

    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
