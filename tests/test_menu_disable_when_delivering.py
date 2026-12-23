# -*- coding: utf-8 -*-
"""🚚 주문 진행 중(접수 대기·준비 중·배달 출발·포장 완료) — [📋 전체메뉴보기] 비활성화 + '여기를 눌러 주문하세요 ↓' 배지 숨김.

- 활성 주문이 pending(접수 대기) · preparing(준비 중) · delivering(배달 출발) · ready_for_pickup(포장 완료)이면
  `#openMenuBtn` disabled = true · 회색 비활성 스타일 · title="주문 진행 중에는 전체메뉴보기를 이용할 수 없어요"
- 바로 위 menuHintBadge 도 함께 숨김
- openMenu() 안에도 가드 (클릭·말풍선 링크로도 열리지 않음)
- 단, 진행 카드의 [추가 약 구매](handleTrackerAddMedicine → enterAddToOrder)로 들어온 addToOrder 모드에서는
  openMenu() 가드가 허용해 메뉴 모달로 약을 고를 수 있다.
- completed / cancelled 거나 활성 주문이 없으면 즉시 다시 활성화
"""

from __future__ import annotations

import re


def _chat_html(client):
    return client.get("/chat").text


def test_chat_html_blocks_full_menu_button_for_every_active_order_status(client):
    html = _chat_html(client)
    assert "function isMenuBlockedByOrder()" in html
    fn = html[html.index("function isMenuBlockedByOrder()"):html.index("function syncMenuOrderButton()")]
    assert 'const status = String(tracker.order.status || "");' in fn
    # 접수 대기·준비 중·배달 출발·포장 완료 — 활성 주문이면 모두 차단 (isOrderInProgress 와 동일 기준)
    assert 'return status === "pending" || status === "preparing" || status === "delivering" || status === "ready_for_pickup";' in fn
    # 완료·취소·주문 없음은 false (즉시 다시 활성화)
    assert "if (!tracker.orderId || !tracker.order) return false;" in fn
    assert "if (mirror.active) return false;" in fn
    # isOrderInProgress 와 같은 4개 활성 상태를 막는다
    assert 'ACTIVE_ORDER_STATUSES = ["pending", "preparing", "delivering", "ready_for_pickup"]' in html

    sync = html[html.index("function syncMenuOrderButton()"):]
    sync = sync[:sync.index("// 🛒 [지금 주문할게요]")]
    assert 'const btn = $("openMenuBtn");' in sync
    assert "const blocked = isMenuBlockedByOrder();" in sync
    assert "btn.disabled = blocked;" in sync
    assert 'btn.classList.toggle("menu-blocked", blocked);' in sync
    assert 'btn.title = blocked ? MENU_BLOCKED_MESSAGE : "";' in sync
    assert 'btn.setAttribute("aria-disabled", blocked ? "true" : "false");' in sync
    # 노란 '여기를 눌러 주문하세요 ↓' 말풍선 배지도 함께 숨김
    assert 'const badge = $("menuHintBadge");' in sync
    assert 'if (badge) badge.classList.add("hidden");' in sync
    assert "applyMenuHintState();" in sync
    assert 'const MENU_BLOCKED_MESSAGE = "주문 진행 중에는 전체메뉴보기를 이용할 수 없어요";' in html


def test_chat_html_menu_button_sync_runs_on_every_tracker_state_change(client):
    html = _chat_html(client)
    quick = html[html.index("function syncQuickOrderButtons()"):html.index("function isMenuBlockedByOrder()")]
    assert "syncMenuOrderButton();" in quick
    # renderTracker · stopTracker · resetToFreshSession · startTracker 모두 syncQuickOrderButtons 를 호출한다
    render = html[html.index("function renderTracker()"):html.index("function updateOrderStatusBar(order)")]
    assert "syncQuickOrderButtons();" in render
    stop = html[html.index("function stopTracker(clearSaved)"):html.index("// '약 추가' — 인라인 진행 상태 카드는")]
    assert "syncQuickOrderButtons();" in stop
    reset = html[html.index("function resetToFreshSession(opts)"):html.index("// 서버가 알려 준 세션 정보")]
    assert "updateOrderStatusBar(null);" in reset and "renderCart();" in reset
    assert "hideTrackerCard();" in reset


def test_chat_html_open_menu_guard_allows_add_to_order_mode(client):
    html = _chat_html(client)
    open_fn = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert 'if (mirror.active) return;' in open_fn
    # 🕒 추가 약 구매 모드(addToOrder)에서는 가드를 통과한다 — enterAddToOrder 가 addToOrder 를 세팅한 뒤 openMenu() 를 부른다
    assert "if (!addToOrder && isMenuBlockedByOrder()) {" in open_fn
    assert "toast(MENU_BLOCKED_MESSAGE);" in open_fn
    assert open_fn.index("if (!addToOrder && isMenuBlockedByOrder()) {") < open_fn.index("hideMenuHint();")
    # 클릭 핸들러는 그대로 openMenu 를 부른다 (가드는 openMenu 내부)
    assert '$("openMenuBtn").addEventListener("click", openMenu);' in html
    # 말풍선 속 카테고리 버튼으로도 열리지 않는다 (추가 약 구매 모드는 허용)
    cat_fn = html[html.index("async function openMenuCategoryByName(rawName)"):html.index("function renderMenuCategoryView()")]
    assert "if (!addToOrder && isMenuBlockedByOrder()) {" in cat_fn
    # 회색 비활성 스타일
    assert ".menu-open-btn:disabled, .menu-open-btn.menu-blocked {" in html
    assert "background: #cbd5e1; color: #64748b; cursor: default;" in html
    assert ".menu-open-btn:disabled::after, .menu-open-btn.menu-blocked::after { display: none; }" in html


def test_chat_html_add_medicine_then_open_menu_is_allowed(client):
    html = _chat_html(client)
    # 카드의 [추가 약 구매] → 서버 유예 요청 → enterAddToOrder() 가 addToOrder 를 세팅한 뒤 openMenu() 를 호출
    enter = html[html.index("function enterAddToOrder()"):html.index("function clearAddToOrderMode(msg)")]
    assert "addToOrder = {" in enter
    assert "addToOrder = {" in enter and enter.index("addToOrder = {") < enter.index("openMenu();")
    assert "openMenu();" in enter
    # openMenu 가드가 addToOrder 를 예외로 둔다
    open_fn = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert "if (!addToOrder && isMenuBlockedByOrder()) {" in open_fn
    # handleTrackerAddMedicine → enterAddToOrder
    add_fn = html[html.index("async function handleTrackerAddMedicine()"):html.index("// ---- ➕ 약 추가 모드 (주문 후 10분 이내) ----")]
    assert "enterAddToOrder();" in add_fn


def test_chat_html_inline_js_parses_after_menu_disable(client):
    esprima = __import__("pytest").importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
