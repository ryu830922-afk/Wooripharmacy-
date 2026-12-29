# -*- coding: utf-8 -*-
"""🚫 주문 차단(customer_blocked) 손님 화면 — 3초 뒤 자동 창 닫기 + 다시 열면 깨끗한 차단 안내 상태.

연욱님 요청 (사진: 빨간 차단 배너 + 아래에 이전 `WR-20261229-002 · 준비 중` QR·채팅이 남아 있음):
- "주문차단되면 3초뒤 자동창 닫아주고 창닫고 다시 창열면 전부 다 비활성화로 만들어줘"

동작 계약:
1. 손님 /chat 에서 `customer_blocked` 가 새로 true 가 되면(미러 모드 제외 · 1회만 타이머):
   - 3000ms 뒤 `window.close()` 시도 → 브라우저가 막으면 150ms 뒤 `showCustomerBlockedCleanScreen()` 으로
     이전 주문 카드·입금 QR·채팅·장바구니를 지우고 빨간 차단 배너만 깔끔하게 남긴다(모든 컨트롤 비활성).
2. 차단된 상태로 /chat 을 다시 열면 서버 `customer_blocked=true` 를 받자마자
   - 저장된 이전 주문(restoreTracker)·주문 링크(startTracker)·이전 채팅(restoreChatSession 메시지 렌더)을 되살리지 않고
   - `showCustomerBlockedCleanScreen()` 으로 전부 비활성화 + 배너 최상단(#app 첫 자식) 상태를 보여 준다.
3. 사장님이 /admin 에서 차단을 해제하면(`customer_blocked=false`) 타이머를 취소하고 정상 상태로 복구한다.
4. 👁 사장님 미러 보기(`MIRROR_MODE || mirror.active`)에서는 창을 자동으로 닫지 않고 기록을 지우지 않는다.
"""

from __future__ import annotations

import pytest


def _chat_html(client) -> str:
    return client.get("/chat").text


def _fn(html: str, start_marker: str, end_marker: str) -> str:
    return html[html.index(start_marker):html.index(end_marker)]


# ---------------------------------------------------------------------------
# 1) 3초 뒤 자동 창 닫기 · 닫기 실패(150ms) 시 깔끔한 차단 화면
# ---------------------------------------------------------------------------

def test_customer_blocked_constants_and_auto_close_timer(client):
    html = _chat_html(client)
    assert "const CUSTOMER_BLOCKED_CLOSE_DELAY_MS = 3000;" in html
    assert "const CUSTOMER_BLOCKED_CLOSE_FALLBACK_MS = 150;" in html
    assert "let customerBlockedCloseTimer = null;" in html
    assert "let customerBlockedCloseFallbackTimer = null;" in html
    assert "let customerBlockedCleanScreenShown = false;" in html

    sched = _fn(
        html,
        "function scheduleCustomerBlockedAutoClose() {",
        "// 🚫 '개인사정으로 인한 주문취소' 자동 주문 차단 — 모든 버튼",
    )
    # 👁 미러 모드에서는 절대 자동으로 닫지 않는다
    assert 'if (MIRROR_MODE || mirror.active) return;' in sched
    # customer_blocked 가 새로 true 일 때 1회만 타이머 시작
    assert "if (!customerBlocked) return;" in sched
    assert "if (customerBlockedCloseTimer) return;" in sched
    assert "customerBlockedCloseTimer = setTimeout(() => {" in sched
    assert "}, CUSTOMER_BLOCKED_CLOSE_DELAY_MS);" in sched
    # 3초 뒤 window.close() → 실패(150ms)하면 깔끔한 차단 화면으로 전환
    assert "try { window.close(); } catch (_) {" in sched
    assert "customerBlockedCloseFallbackTimer = setTimeout(() => {" in sched
    assert "}, CUSTOMER_BLOCKED_CLOSE_FALLBACK_MS);" in sched
    assert "if (window.closed) return;" in sched
    assert "showCustomerBlockedCleanScreen();" in sched


def test_apply_customer_blocked_state_starts_timer_only_on_new_transition(client):
    html = _chat_html(client)
    blocked_fn = _fn(
        html,
        "function applyCustomerBlockedState(flag) {",
        "// 🔄 [재주문] — 10분 무응답 자동 취소된 주문",
    )
    # 차단 해제(false) → 타이머 취소·정상 복구
    assert "if (!flag) {" in blocked_fn
    assert "restoreFromCustomerBlockedState();" in blocked_fn
    # 이미 차단 상태면 다시 타이머를 걸지 않는다 (새로 true 전환 순간에만)
    assert "if (customerBlocked) return;" in blocked_fn
    assert "customerBlocked = true;" in blocked_fn
    assert "bringCustomerBlockedBannerToTop();" in blocked_fn
    assert "scheduleCustomerBlockedAutoClose();" in blocked_fn
    # 기존 — 모든 버튼·입력 비활성화 + body.customer-blocked + 배지 숨김
    assert 'document.body.classList.add("customer-blocked");' in blocked_fn
    assert 'document.querySelectorAll("button, input, textarea, select")' in blocked_fn
    assert "node.disabled = true;" in blocked_fn
    assert 'node.setAttribute("aria-disabled", "true");' in blocked_fn
    assert 'const badge = $("menuHintBadge");' in blocked_fn
    assert 'if (badge) badge.classList.add("hidden");' in blocked_fn


def test_customer_blocked_clean_screen_clears_previous_order_qr_chat_and_disables_all(client):
    html = _chat_html(client)
    clean = _fn(
        html,
        "function showCustomerBlockedCleanScreen() {",
        "// 🔓 사장님이 /admin 에서 주문 차단을 해제하면",
    )
    # 👁 미러 모드에서는 손님 화면·기록을 지우지 않는다
    assert "if (MIRROR_MODE || mirror.active) return;" in clean
    assert "customerBlockedCleanScreenShown = true;" in clean
    # 진행 중 주문 폴링·추적 카드·입금 QR 카드·이전 채팅 제거
    assert "if (tracker.timer) clearInterval(tracker.timer);" in clean
    assert "tracker.orderId = null;" in clean and "tracker.token = null;" in clean and "tracker.order = null;" in clean
    assert 'localStorage.removeItem(ORDER_KEY);' in clean
    assert 'localStorage.removeItem(CART_KEY);' in clean
    assert "cart = [];" in clean
    assert "renderCart();" in clean
    assert "Array.from(list.children).forEach((child) => { if (child !== card && child !== liveCard) list.removeChild(child); });" in clean
    assert 'if (card) card.classList.add("hidden");' in clean
    assert "removeTransferGuideCard();" in clean
    assert "updateOrderStatusBar(null);" in clean
    # 빨간 차단 배너를 최상단(#app 첫 자식)에 두고 모든 컨트롤 비활성화
    assert "bringCustomerBlockedBannerToTop();" in clean
    assert 'document.body.classList.add("customer-blocked");' in clean
    assert 'document.querySelectorAll("button, input, textarea, select")' in clean
    assert "node.disabled = true;" in clean
    banner_top = _fn(html, "function bringCustomerBlockedBannerToTop() {", "// 🚫 차단된 손님 — 이전 주문 카드")
    assert "const app = $(\"app\");" in banner_top
    assert "if (app && app.firstChild !== banner) app.insertBefore(banner, app.firstChild);" in banner_top


def test_customer_unblocked_restores_timer_and_controls(client):
    html = _chat_html(client)
    restore = _fn(
        html,
        "function restoreFromCustomerBlockedState() {",
        "// 🪟 주문 차단이 새로 켜진 순간",
    )
    assert "clearCustomerBlockedCloseTimers();" in restore
    assert "customerBlocked = false;" in restore
    assert "customerBlockedCleanScreenShown = false;" in restore
    assert 'if (banner) banner.classList.add("hidden");' in restore
    assert 'document.body.classList.remove("customer-blocked");' in restore
    assert "resetToFreshSession();" in restore
    assert "node.disabled = false;" in restore
    assert "syncQuickOrderButtons();" in restore
    assert "applyPreOrderClosedState(preOrderInquiryClosed);" in restore
    # 타이머 정리 helper
    clear_fn = _fn(html, "function clearCustomerBlockedCloseTimers() {", "// 🚫 차단 배너를 화면 맨 위")
    assert "clearTimeout(customerBlockedCloseTimer);" in clear_fn
    assert "clearTimeout(customerBlockedCloseFallbackTimer);" in clear_fn


# ---------------------------------------------------------------------------
# 2) 차단된 상태로 다시 열기 — 이전 주문·QR·채팅 복원 차단
# ---------------------------------------------------------------------------

def test_blocked_reopen_skips_restoring_order_qr_and_chat(client):
    html = _chat_html(client)
    restore = _fn(html, "async function restoreChatSession(", "// 🧾 주문접수 안내 말풍선")
    assert "applyCustomerBlockedState(data.customer_blocked === true);" in restore
    assert "if (data.customer_blocked === true) {" in restore
    assert "showCustomerBlockedCleanScreen();" in restore
    # 차단 분기에서 바로 return — 이전 메시지·주문 카드를 그리지 않는다
    branch = restore[restore.index("if (data.customer_blocked === true) {"):]
    assert branch.index("showCustomerBlockedCleanScreen();") < branch.index("return;")
    assert branch.index("return;") < branch.index("isFinishedChatSession(data, data.messages || [])")

    # 저장된 주문 복원·주문 링크 추적 모두 차단 상태면 건너뛴다
    restore_tracker = _fn(html, "function restoreTracker() {", "// ---- welcome ----")
    assert "if (customerBlocked) return;" in restore_tracker
    start_tracker = _fn(html, "function startTracker(orderId, token, order) {", "function stopTracker(clearSaved) {")
    assert "if (customerBlocked && !mirror.active) return;" in start_tracker
    assert "} else if (!resetOnLoad) {" in html
    assert "if (!customerBlocked) restoreTracker();" in html
    assert "if (!customerBlocked) startTracker(orderFromUrl.order_id, orderFromUrl.token, null);" in html

    # 폴링으로 받은 메시지도 차단 중에는 다시 그리지 않는다
    polled = _fn(html, "function handlePolledMessage(msg) {", "async function pollSessionMessages() {")
    assert "if (customerBlocked && !mirror.active) {" in polled
    assert "lastMessageId = Math.max(lastMessageId, msg.id);" in polled

    # 새 세션 초기화 시에도 차단 타이머·화면 상태를 정리
    reset = _fn(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "clearCustomerBlockedCloseTimers();" in reset
    assert "customerBlockedCleanScreenShown = false;" in reset


# ---------------------------------------------------------------------------
# 3) 백엔드 계약 — 주문이 진행 중(preparing)인데 차단된 경우에도 customer_blocked=true
# ---------------------------------------------------------------------------

def test_session_messages_reports_blocked_even_with_order_in_progress(client, tmp_store, stub_dk):
    """WR-20261229-002 처럼 '준비 중' 주문이 남아 있어도 차단된 전화번호면 customer_blocked=true 를 내려준다."""
    sid = "blocked-clean-0001"
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "",
        "address_detail": "",
        "order_type": "pickup",
        "visit_time": "2026-12-29 15:44",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
        "session_id": sid,
    }
    created = client.post("/api/orders", json=payload)
    assert created.status_code == 201, created.text
    order_id = created.json()["order_id"]
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    # 예전 데이터처럼 차단 목록에 번호만 먼저 등록된 상태(아직 주문은 준비 중으로 남아 있음)를 재현
    tmp_store.add_blocked_customer("홍길동", "090 123 4567", "개인사정으로 인한 주문취소", order_id)

    session = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert session["customer_blocked"] is True
    assert session["latest_order_id"] == order_id
    assert session["latest_order_status"] == "preparing"   # 주문이 진행 중이어도 차단이 우선한다
    # 다시 열었을 때 화면은 이 응답으로 즉시 차단 상태·이전 주문 제거를 판단한다
    html = _chat_html(client)
    assert "if (data.customer_blocked === true) {" in html
    assert "showCustomerBlockedCleanScreen();" in html
