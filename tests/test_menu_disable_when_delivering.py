# -*- coding: utf-8 -*-
"""🚚 배달 출발·포장 완료 상태 — [📋 전체메뉴보기] 비활성화 + '여기를 눌러 주문하세요 ↓' 배지 숨김.

- 활성 주문이 delivering(배달 출발) 또는 ready_for_pickup(포장 완료)이면
  `#openMenuBtn` disabled = true · 회색 비활성 스타일 · title="배달 출발 후에는 메뉴 주문을 이용할 수 없어요"
- 바로 위 menuHintBadge 도 함께 숨김
- openMenu() 안에도 가드 (클릭·말풍선 링크로도 열리지 않음)
- completed / cancelled 거나 활성 주문이 없으면 즉시 다시 활성화 (pending·preparing 은 '추가 약 구매'가 가능하므로 열어 둠)
"""

from __future__ import annotations

import re


def _chat_html(client):
    return client.get("/chat").text


def test_chat_html_blocks_full_menu_button_when_delivering_or_ready_for_pickup(client):
    html = _chat_html(client)
    assert "function isMenuBlockedByOrder()" in html
    fn = html[html.index("function isMenuBlockedByOrder()"):html.index("function syncMenuOrderButton()")]
    assert 'const status = String(tracker.order.status || "");' in fn
    assert 'return status === "delivering" || status === "ready_for_pickup";' in fn
    # pending·preparing 은 막지 않는다 — '추가 약 구매'가 가능하므로 열어 둠
    assert '"pending"' not in fn and '"preparing"' not in fn
    # 완료·취소·주문 없음은 false (즉시 다시 활성화)
    assert "if (!tracker.orderId || !tracker.order) return false;" in fn
    assert "if (mirror.active) return false;" in fn

    sync = html[html.index("function syncMenuOrderButton()"):]
    sync = sync[:sync.index("// 🛒 [지금 주문할게요]")]
    assert 'const btn = $("openMenuBtn");' in sync
    assert "const blocked = isMenuBlockedByOrder();" in sync
    assert "btn.disabled = blocked;" in sync
    assert 'btn.classList.toggle("menu-blocked", blocked);' in sync
    assert 'btn.title = blocked ? "배달 출발 후에는 메뉴 주문을 이용할 수 없어요" : "";' in sync
    assert 'btn.setAttribute("aria-disabled", blocked ? "true" : "false");' in sync
    # 노란 '여기를 눌러 주문하세요 ↓' 말풍선 배지도 함께 숨김
    assert 'const badge = $("menuHintBadge");' in sync
    assert 'if (badge) badge.classList.add("hidden");' in sync
    assert "applyMenuHintState();" in sync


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


def test_chat_html_open_menu_has_internal_guard_and_disabled_style(client):
    html = _chat_html(client)
    open_fn = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert 'if (mirror.active) return;' in open_fn
    assert "if (isMenuBlockedByOrder()) {" in open_fn
    assert 'toast("배달 출발 후에는 메뉴 주문을 이용할 수 없어요");' in open_fn
    assert open_fn.index("if (isMenuBlockedByOrder()) {") < open_fn.index("hideMenuHint();")
    # 클릭 핸들러는 그대로 openMenu 를 부른다 (가드는 openMenu 내부)
    assert '$("openMenuBtn").addEventListener("click", openMenu);' in html
    # 말풍선 속 카테고리 버튼으로도 열리지 않는다
    cat_fn = html[html.index("async function openMenuCategoryByName(rawName)"):html.index("function renderMenuCategoryView()")]
    assert "if (isMenuBlockedByOrder()) {" in cat_fn
    # 회색 비활성 스타일
    assert ".menu-open-btn:disabled, .menu-open-btn.menu-blocked {" in html
    assert "background: #cbd5e1; color: #64748b; cursor: default;" in html
    assert ".menu-open-btn:disabled::after, .menu-open-btn.menu-blocked::after { display: none; }" in html


def test_chat_html_inline_js_parses_after_menu_disable(client):
    esprima = __import__("pytest").importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
