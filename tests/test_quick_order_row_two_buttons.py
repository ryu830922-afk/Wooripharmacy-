# -*- coding: utf-8 -*-
"""/chat 하단 주문 버튼 정리 (2026-12-24 연욱님 요청).

요청(화면 캡처):
    "전체 메뉴보기 (지금 눌러서 주문하기)
     이걸로 바꿔주고 밑에 지금주문하기는 지워줘"

검증:
- 큰 청록 버튼 문구 `📋 전체메뉴보기 (지금 눌러서 주문하기) ›` (+ aria-label)
- 하단 빠른 줄에서 `🛒 지금 주문할게요` 버튼 제거 → `📅 예약주문` · `👋 다음에 주문할게요` 2버튼만 같은 폭으로
- 제거된 버튼/핸들러 참조(`orderNowBtn`, `handleOrderNow`, `.menu-quick-btn.order`)가 남아 있지 않다
- 남은 주문 버튼 3개(전체메뉴보기 · 예약주문 · 다음에 주문할게요) 영업시간 외·일요일 비활성화 로직 유지
- `병원 안내` · `응급상황` 빠른질문 칩은 24시간 활성 유지
- 인라인 JS esprima 파싱
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client) -> str:
    resp = client.get("/chat")
    assert resp.status_code == 200
    return resp.text


def _quick_row(html: str) -> str:
    start = html.index('class="menu-quick-row"')
    end = html.index("</div>", start)
    return html[start:end]


def test_open_menu_button_has_new_label(client):
    html = _chat_html(client)
    assert ">📋 전체메뉴보기 (지금 눌러서 주문하기) ›</button>" in html
    assert 'aria-label="전체메뉴보기 — 지금 눌러서 주문하기, 배달K 카테고리별 약 바로 담기"' in html
    # 예전 문구는 남아 있지 않다
    assert "전체메뉴보기 (눌러서 주문하기)" not in html
    assert 'id="openMenuBtn"' in html
    assert '$("openMenuBtn").addEventListener("click", openMenu);' in html


def test_order_now_button_removed_and_two_buttons_share_row_equally(client):
    html = _chat_html(client)
    row = _quick_row(html)
    # 지금 주문할게요 버튼 제거
    assert 'id="orderNowBtn"' not in html
    assert "🛒 지금 주문할게요" not in html
    assert "menu-quick-btn order" not in html
    assert ".menu-quick-btn.order" not in html
    # 예약주문 · 다음에 주문할게요 2버튼만 남고 순서 유지
    assert row.count("<button") == 2
    assert 'id="scheduleOrderBtn"' in row and 'id="leaveChatBtn"' in row
    assert row.index("scheduleOrderBtn") < row.index("leaveChatBtn")
    assert "🛒" not in row
    # 두 버튼 같은 폭 — 기본 flex 1 1 0, 예약주문도 flex 1 1 0 (예전 .72 비율 제거)
    assert "flex: 1 1 0;" in html
    sched_css = html[html.index(".menu-quick-btn.schedule {"):html.index("}", html.index(".menu-quick-btn.schedule {"))]
    assert "flex: 1 1 0;" in sched_css
    assert "flex: .72" not in html
    # 제거된 버튼의 핸들러·상수·리스너 참조 없음 (null-reference·죽은 코드 방지)
    assert "handleOrderNow" not in html
    assert 'EMPTY_CART_ORDER_GUIDE' not in html
    assert '$("orderNowBtn")' not in html
    assert "먼저 원하시는 약을 장바구니에 담아 주세요!" not in html


def test_closed_hours_disabling_still_covers_three_remaining_order_buttons(client):
    html = _chat_html(client)
    quick = html[html.index("function syncQuickOrderButtons()"):html.index("// 🚚 주문 진행 중 — 전체메뉴보기 버튼을 회색으로")]
    # 남은 주문 버튼 2개(예약주문·다음에 주문할게요)가 닫힘 시 disabled + locked + aria-disabled
    assert '["scheduleOrderBtn", "leaveChatBtn"].forEach' in quick
    assert "const busy = isOrderInProgress();" in quick
    assert "const closed = isClosedByDeliveryHours();" in quick
    block = quick[quick.index("if (closed) {"):]
    assert "btn.disabled = true;" in block
    assert 'btn.classList.add("locked");' in block
    assert 'btn.setAttribute("aria-disabled", "true");' in block
    assert "if (!busy) btn.title = closedDeliveryHoursToast();" in block
    # 세 번째 — 전체메뉴보기 버튼도 닫힘 시 disabled + menu-blocked + 배지 숨김
    assert "syncMenuOrderButton();" in quick
    menu = html[html.index("function syncMenuOrderButton()"):html.index("// 📅 [예약주문]")]
    assert "const btn = $(\"openMenuBtn\");" in menu
    assert "const closed = isClosedByDeliveryHours();" in menu
    assert "btn.disabled = true;" in menu
    assert 'btn.classList.add("menu-blocked");' in menu
    assert 'if (closed && badge) badge.classList.add("hidden");' in menu
    # 클릭 가드 — 전체메뉴보기·예약주문·다음에 주문할게요
    open_fn = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert "if (!addToOrder && isClosedByDeliveryHours()) {" in open_fn
    sched_fn = html[html.index("function openScheduleModal()"):html.index("function closeScheduleModal()")]
    assert "if (isClosedByDeliveryHours()) { toast(closedDeliveryHoursToast()); return; }" in sched_fn
    leave_fn = html[html.index("async function leaveChat()"):html.index("function handlePolledMessage(")]
    assert "if (isClosedByDeliveryHours()) { toast(closedDeliveryHoursToast()); return; }" in leave_fn


def test_hospital_and_emergency_chips_stay_enabled_when_closed(client):
    html = _chat_html(client)
    sync = html[html.index("function syncQuickReplyChips() {"):html.index("// 📅 예약주문 · 👋 다음에 주문할게요 — 진행 중이거나")]
    assert sync.count("chip.disabled = false;") == 2
    assert 'chip.classList.add("hospital-guide-chip");' in sync
    assert 'chip.classList.add("emergency-guide-chip");' in sync
    assert "chip.disabled = closed;" in sync


def test_chat_inline_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
