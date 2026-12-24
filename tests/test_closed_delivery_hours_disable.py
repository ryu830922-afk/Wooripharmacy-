# -*- coding: utf-8 -*-
"""🕗 배달 가능 시간(월~토 08:00~21:40) 외·일요일 — /chat 하단 주문 관련 3개 버튼 전부 비활성화 + 노란 배지 숨김.

요청(2026-12-23 21:57 화면): 헤더는 '영업 종료'인데 아래
`여기를 눌러 주문하세요 ↓` · `📋 전체메뉴보기` · `📅 예약주문` · `👋 다음에 주문할게요`
가 모두 활성화되어 있었다.
(2026-12-24 연욱님 요청으로 `🛒 지금 주문할게요` 버튼은 제거됨 — 남은 주문 버튼은 전체메뉴보기·예약주문·다음에 주문할게요 3개)

검증:
- GET /api/shop 의 is_open·is_delivery_open 이 21:41 / 21:57 / 00:30 / 일요일 → False, 월~토 09:00 → True
- chat.html: deliveryOpen 상태 · resolveDeliveryOpen · isClosedByDeliveryHours() · isOutsideDeliveryHoursNow()
- syncQuickOrderButtons(): 예약주문·다음에 2버튼 disabled + aria-disabled=true + 회색 locked
- syncMenuOrderButton(): 전체메뉴보기 disabled + menu-blocked + aria-disabled=true + menuHintBadge 숨김
- /api/shop 로드 직후(applyShopInfo) 즉시 syncQuickOrderButtons() 반영
- 클릭 가드: openMenu · openMenuCategoryByName · openScheduleModal · leaveChat
  (addToOrder 모드와 정보 버튼 '영업 및 배달시간'/'배달받을 장소 배달료 확인'은 그대로 유지)
- 인라인 JS esprima 파싱
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

import shop_policy

VN_TZ = timezone(timedelta(hours=7))
MON_DAY = 21   # 2026-12-21 월요일
SAT_DAY = 26   # 2026-12-26 토요일
SUN_DAY = 27   # 2026-12-27 일요일

TOAST = "현재 배달 가능 시간(월~토 08:00~21:40)이 지나 주문할 수 없어요. 내일 08:00 이후 이용해 주세요!"


def _vn(hour: int, minute: int = 0, second: int = 0, *, day: int = MON_DAY) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=VN_TZ)


def _chat_html(client) -> str:
    return client.get("/chat").text


# ---------------------------------------------------------------------------
# 1. 서버 /api/shop 응답 — 21:41 · 21:57 · 00:30 · 일요일 → 닫힘, 월~토 09:00 → 열림
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "now",
    [
        _vn(21, 41, 0),
        _vn(21, 57, 0),
        _vn(0, 30, 0),
        _vn(12, 0, 0, day=SUN_DAY),
    ],
)
def test_api_shop_closed_outside_delivery_hours(client, stub_dk, monkeypatch, now):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: now)
    data = client.get("/api/shop").json()
    assert data["ok"] is True
    assert data["is_open"] is False
    assert data["is_delivery_open"] is False
    assert data["business_hours"]["is_open"] is False
    assert data["business_hours"]["is_delivery_open"] is False


@pytest.mark.parametrize("now", [_vn(9, 0, 0), _vn(9, 0, 0, day=SAT_DAY)])
def test_api_shop_open_mon_to_sat_0900(client, stub_dk, monkeypatch, now):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: now)
    data = client.get("/api/shop").json()
    assert data["ok"] is True
    assert data["is_open"] is True
    assert data["is_delivery_open"] is True


# ---------------------------------------------------------------------------
# 2. chat.html — 배달시간 외 판정 헬퍼
# ---------------------------------------------------------------------------


def test_chat_html_has_closed_delivery_hours_helper(client):
    html = _chat_html(client)
    # /api/shop 의 is_delivery_open(is_delivery_open) · is_open 상태를 따로 기억한다
    assert "let deliveryOpen = null;" in html
    assert f'const CLOSED_DELIVERY_HOURS_TOAST = "{TOAST}";' in html

    helper = html[html.index("function isOutsideDeliveryHoursNow()"):html.index("function isClosedByDeliveryHours()")]
    # 호치민(Asia/Ho_Chi_Minh, UTC+7) 시각 · 일요일 정기휴무 · 08:00 <= hm < 21:40
    assert "new Date(Date.now() + 7 * 3600 * 1000)" in helper
    assert "if (vn.getUTCDay() === 0) return true;" in helper
    assert "const hm = vn.toISOString().slice(11, 16);" in helper
    assert "return hm < SCHEDULE_OPEN_TIME || hm >= SCHEDULE_DELIVERY_CLOSE_TIME;" in helper
    assert 'const SCHEDULE_OPEN_TIME = "08:00";' in html
    assert 'const SCHEDULE_DELIVERY_CLOSE_TIME = "21:40";' in html

    closed = html[html.index("function isClosedByDeliveryHours()"):html.index("// 📅 예약주문 · 👋 다음에 주문할게요 — 진행 중이거나")]
    # /api/shop 응답 기준: deliveryOpen === false || shopOpen === false → 닫힘
    assert "if (deliveryOpen === false || shopOpen === false) return true;" in closed
    assert "if (deliveryOpen === true && shopOpen === true) return false;" in closed
    # 구버전/모킹 등으로 내려오지 않으면 호치민 시각 기준으로 안전 판정
    assert "return isOutsideDeliveryHoursNow();" in closed

    # /api/shop 응답의 is_delivery_open 을 읽는 리졸버
    resolver = html[html.index("function resolveDeliveryOpen(info)"):html.index("function renderShopBadge()")]
    assert 'if (info && typeof info.is_delivery_open === "boolean") return info.is_delivery_open;' in resolver
    assert 'if (typeof hours.is_delivery_open === "boolean") return hours.is_delivery_open;' in resolver
    assert 'if (typeof status.is_delivery_open === "boolean") return status.is_delivery_open;' in resolver


# ---------------------------------------------------------------------------
# 3. chat.html — 3개 버튼 비활성화 + 노란 배지 숨김
# ---------------------------------------------------------------------------


def test_chat_html_quick_order_buttons_disabled_outside_delivery_hours(client):
    html = _chat_html(client)
    # 대상 3개 버튼이 모두 있다 (지금 주문할게요 버튼은 2026-12-24 제거)
    for btn_id in ("openMenuBtn", "scheduleOrderBtn", "leaveChatBtn"):
        assert f'id="{btn_id}"' in html
    assert 'id="orderNowBtn"' not in html
    assert 'id="menuHintBadge"' in html and "여기를 눌러 주문하세요 ↓" in html

    quick = html[html.index("function syncQuickOrderButtons()"):html.index("// 🚚 주문 진행 중 — 전체메뉴보기 버튼을 회색으로")]
    assert '["scheduleOrderBtn", "leaveChatBtn"].forEach' in quick
    assert "const busy = isOrderInProgress();" in quick
    assert "const closed = isClosedByDeliveryHours();" in quick
    # 진행 중이 아니어도 배달시간 외면 2버튼 모두 disabled + 회색 locked + aria-disabled=true
    block = quick[quick.index("if (closed) {"):]
    assert "btn.disabled = true;" in block
    assert 'btn.classList.add("locked");' in block
    assert 'btn.setAttribute("aria-disabled", "true");' in block
    assert "if (!busy) btn.title = closedDeliveryHoursToast();" in block
    assert "syncMenuOrderButton();" in quick

    menu = html[html.index("function syncMenuOrderButton()"):html.index("// 📅 [예약주문]")]
    assert "const blocked = isMenuBlockedByOrder();" in menu
    assert "const closed = isClosedByDeliveryHours();" in menu
    assert "btn.disabled = blocked;" in menu
    # 배달시간 외 — 전체메뉴보기 회색 비활성화 + aria-disabled=true
    assert "if (closed) {" in menu
    assert "btn.disabled = true;" in menu
    assert 'btn.classList.add("menu-blocked");' in menu
    assert 'btn.setAttribute("aria-disabled", "true");' in menu
    assert "if (!blocked) btn.title = closedDeliveryHoursToast();" in menu
    # 노란 '여기를 눌러 주문하세요 ↓' 배지 숨김
    assert 'const badge = $("menuHintBadge");' in menu
    assert "if (closed && badge) badge.classList.add(\"hidden\");" in menu

    # 회색 비활성 스타일 (기존 진행 중 잠금 스타일 재사용)
    assert ".menu-open-btn:disabled, .menu-open-btn.menu-blocked {" in html
    assert ".menu-quick-btn:disabled, .menu-quick-btn.locked {" in html


def test_chat_html_apply_shop_info_syncs_buttons_immediately(client):
    html = _chat_html(client)
    apply_fn = html[html.index("function applyShopInfo(info)"):html.index("async function loadShop()")]
    assert "const resolved = resolveShopOpen(info);" in apply_fn
    assert "if (typeof resolved === \"boolean\") shopOpen = resolved;" in apply_fn
    assert "const resolvedDelivery = resolveDeliveryOpen(info);" in apply_fn
    assert "if (typeof resolvedDelivery === \"boolean\") deliveryOpen = resolvedDelivery;" in apply_fn
    assert "renderShopBadge();" in apply_fn
    assert "syncQuickOrderButtons();" in apply_fn
    # /api/shop 로드 직후(loadShop → applyShopInfo) 즉시 반영
    load_fn = html[html.index("async function loadShop()"):html.index("async function loadStatus()")]
    assert 'const resp = await fetch("/api/shop");' in load_fn
    assert "applyShopInfo(data);" in load_fn

    # 서버가 closed_hours 로 거절하면 shopOpen·deliveryOpen false + 즉시 동기화
    submit = html[html.index("async function submitOrder()"):html.index("// ---- order tracker ----")]
    assert 'if (data && data.code === "closed_hours") {' in submit
    branch = submit[submit.index('if (data && data.code === "closed_hours") {'):]
    branch = branch[:branch.index("return;")]
    assert "shopOpen = false;" in branch
    assert "deliveryOpen = false;" in branch
    assert "syncQuickOrderButtons();" in branch

    # 앱을 다시 켰을 때(visibilitychange) 매장 상태를 다시 읽어 버튼 동기화
    vis = html[html.index('document.addEventListener("visibilitychange"'):]
    vis = vis[:vis.index("});") + 3]
    assert "if (!mirror.active) loadShop()" in vis


# ---------------------------------------------------------------------------
# 4. chat.html — 클릭 가드 · 유지 대상
# ---------------------------------------------------------------------------


def test_chat_html_click_guards_block_outside_delivery_hours(client):
    html = _chat_html(client)
    toast_guard = "if (isClosedByDeliveryHours()) { toast(closedDeliveryHoursToast()); return; }"

    # 📋 전체메뉴보기 — addToOrder(추가 약 구매) 모드는 예외, 그 외에는 열지 않는다
    open_fn = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert "if (!addToOrder && isClosedByDeliveryHours()) {" in open_fn
    assert "toast(closedDeliveryHoursToast());" in open_fn
    assert open_fn.index("if (!addToOrder && isClosedByDeliveryHours()) {") < open_fn.index("hideMenuHint();")

    # 말풍선 속 카테고리 버튼도 막는다
    cat_fn = html[html.index("async function openMenuCategoryByName(rawName)"):html.index("function renderMenuCategoryView()")]
    assert "if (!addToOrder && isClosedByDeliveryHours()) {" in cat_fn

    # 📅 예약주문 · 👋 다음에 주문할게요 (🛒 지금 주문할게요는 2026-12-24 제거)
    assert "function handleOrderNow" not in html
    sched_fn = html[html.index("function openScheduleModal()"):html.index("function closeScheduleModal()")]
    assert toast_guard in sched_fn
    leave_fn = html[html.index("async function leaveChat()"):html.index("function handlePolledMessage(")]
    assert toast_guard in leave_fn

    # 정보 버튼(영업 및 배달시간 · 배달받을 장소 배달료 확인)은 그대로 유지
    assert 'const DEFAULT_QUICK_REPLIES = ["영업 및 배달시간", "배달받을 장소 배달료 확인"];' in html


def test_chat_html_inline_js_parses_after_closed_delivery_hours_disable(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
