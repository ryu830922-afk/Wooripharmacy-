# -*- coding: utf-8 -*-
"""🚚 이전 배달 주소 저장·자동입력 + 주문접수 직전 배달주소 확인 팝업 + 바뀐 주소 기준 배달료 재계산.

연욱님 요청(2026-12-29):
"손님이 주문접수할때 배달주소 저장하고 다음에 같은사람이 주문할때 전에 주문했던 주소 자동입력해주고
 주문접수 버튼 누르면 입력하신 배달주소가 맞나요? 안내창 뜨게하고 네 맞습니다/ 아니요 주소가 달라요 버튼 누르게해주고
 네 맞습니다 누르면 주문접수 하면되고 아니요 주소가 달라요 버튼 누르면 다시 주소 입력창에 주소 입력하게 표시해주고
 다시 입력하고 주문접수할때 다시한번 네 맞습니다/ 아니요 주소가달라요 버튼 누를수있게 만들어줘"
"배달비도 바뀐주소대로 변경해줘"

검증 범위:
- 배달 주문 접수 성공 시 주소·건물명/동호수·좌표를 localStorage(woori_last_delivery_address_v1)에 저장
  · 세션 초기화(resetToFreshSession)·완료/취소 때 지우지 않는다
- 다음 배달 주문 때 주소 칸이 비어 있으면 자동입력 + 저장 좌표로 배달료 재계산 (포장·방문예약 제외)
- 주문접수 클릭 → 필수 입력 검증 통과 → 배달비 재계산 → "입력하신 배달주소가 맞나요?" 팝업(네 맞습니다/아니에요)
  → [네 맞습니다] 3초 유예 → POST /api/orders, [아니에요] 주소 입력창 포커스 + 이전 좌표·배달료 무효화
  → 다시 입력하고 주문접수하면 같은 팝업이 다시 뜬다(1회 확인 플래그 없음), 미러 보기·포장 주문은 팝업 없음
- 주소를 바꾸면 그 주소에 묶여 있던 핀 좌표·배달료 캐시를 버리고 새 주소로 배달료·무료구역 안내를 갱신
- 서버: POST /api/orders 는 바뀐 좌표 기준으로 배달료를 다시 계산해 합계(total_vnd)에 반영
"""

from __future__ import annotations

import re

import pytest

ESTELLA = (10.8024, 106.7484)   # 무료구역 안 · 50만동 미만 80,000동
NEAR_SHOP = (10.7298, 106.7075)  # 2.5km 이내 무료
VINHOMES = (10.8430, 106.8407)   # 무료구역 밖 빈홈 그랜드파크 정액 80,000동

ORDER_BASE = {
    "customer_name": "홍길동",
    "phone": "090 123 4567",
    "address": "Estella Heights, 88 Song Hành, An Phú, Quận 2",
    "address_detail": "T2-1203호",
    "payment_method": "bank_transfer",
    "note": "",
    "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}],  # 120,000동
}


def _order_payload(**overrides):
    payload = dict(ORDER_BASE)
    payload.update(overrides)
    return payload


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. web/chat.html — 이전 배달 주소 저장·자동입력
# ---------------------------------------------------------------------------

def test_chat_stores_last_delivery_address_key_and_helpers(client):
    html = _chat_html(client)
    assert 'const LAST_DELIVERY_ADDRESS_KEY = "woori_last_delivery_address_v1";' in html
    read_fn = _block(html, "function readLastDeliveryAddress() {", "function saveLastDeliveryAddress(")
    assert 'localStorage.getItem(LAST_DELIVERY_ADDRESS_KEY)' in read_fn
    assert 'const address = String(raw.address || "").trim();' in read_fn
    assert 'address_detail: String(raw.address_detail || "").trim(),' in read_fn
    save_fn = _block(html, "function saveLastDeliveryAddress(address, addressDetail, lat, lng) {", "function restoreLastDeliveryAddress() {")
    assert "if (mirror.active) return null;" in save_fn   # 👁 미러 모드에서는 손님 기기 저장소를 건드리지 않는다
    assert "if (addr.length < 5) return null;" in save_fn
    assert "localStorage.setItem(LAST_DELIVERY_ADDRESS_KEY, JSON.stringify(record));" in save_fn
    assert "address: addr," in save_fn and "address_detail: String(addressDetail || \"\").trim()," in save_fn
    assert "lat: Number.isFinite(latNum) ? latNum : null," in save_fn
    assert "lng: Number.isFinite(lngNum) ? lngNum : null," in save_fn


def test_last_delivery_address_survives_session_reset(client):
    html = _chat_html(client)
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    # 세션 초기화는 장바구니·주문·예약·리셋 플래그만 지운다 — 마지막 배달 주소(LAST_DELIVERY_ADDRESS_KEY)는 지우지 않는다
    assert "LAST_DELIVERY_ADDRESS_KEY" not in reset
    assert "localStorage.removeItem(ORDER_KEY);" in reset
    assert "localStorage.removeItem(CART_KEY);" in reset
    assert "localStorage.removeItem(LAST_DELIVERY_ADDRESS_KEY)" not in html
    # 전체 파일에서 마지막 배달 주소를 지우는 코드가 없다
    assert html.count("LAST_DELIVERY_ADDRESS_KEY") >= 4


def test_restore_last_delivery_address_only_for_empty_delivery_address(client):
    html = _chat_html(client)
    fn = _block(html, "function restoreLastDeliveryAddress() {", "function normalizeAddressText(")
    assert "if (mirror.active) return false;" in fn
    assert "if (isPickupOrder()) return false;" in fn          # 포장·방문예약에는 적용하지 않는다
    assert "if (!addressInput || addressInput.value.trim()) return false;" in fn   # 주소 칸이 비어 있을 때만
    assert "addressInput.value = saved.address;" in fn
    assert "if (detailInput && !detailInput.value.trim() && saved.address_detail) detailInput.value = saved.address_detail;" in fn
    # 저장 좌표가 있으면 그 좌표로 배달료 재계산, 없으면 주소로 계산
    assert "requestFeeByCoords(saved.lat, saved.lng, saved.address);" in fn
    assert "requestFeeByAddress(saved.address, { silent: true });" in fn


def test_restore_runs_on_init_and_when_drawer_opens(client):
    html = _chat_html(client)
    init_tail = html[html.index('setOrderType("delivery");'):html.index("renderQuickReplies(DEFAULT_QUICK_REPLIES);")]
    assert 'setOrderType("delivery");\n  restoreLastDeliveryAddress();' in init_tail
    drawer = _block(html, "function openDrawer() {", "function closeDrawer() {")
    assert "const restoredLastAddress = !isPickupOrder() ? restoreLastDeliveryAddress() : false;" in drawer
    assert "if (!restoredLastAddress && !deliveryQuote && !isPickupOrder()) {" in drawer
    # 복원 직후 renderCart 로 합계를 다시 그린다
    assert drawer.index("restoreLastDeliveryAddress()") < drawer.index("renderCart();")


def test_delivery_order_success_saves_last_address_not_pickup(client):
    html = _chat_html(client)
    submit = html[html.index("async function submitOrder()"):html.index("// ➕ 약 추가 모드 접수")]
    save_at = submit.index("saveLastDeliveryAddress(address, addressDetail, savedLat, savedLng);")
    fetch_at = submit.index('fetch("/api/orders"')
    assert fetch_at < save_at                                   # 접수 성공 뒤에만 저장
    save_block = submit[:save_at]
    assert save_block.rindex("if (!pickup) {") > fetch_at       # 포장·방문예약(pickup)은 저장하지 않는다
    assert "const savedLat = savedOrder.delivery_lat != null ? savedOrder.delivery_lat : deliveryFields.delivery_lat;" in submit
    assert "const savedLng = savedOrder.delivery_lng != null ? savedOrder.delivery_lng : deliveryFields.delivery_lng;" in submit


# ---------------------------------------------------------------------------
# 2. 주문접수 직전 배달주소 확인 팝업
# ---------------------------------------------------------------------------

def test_address_confirm_modal_markup_and_labels(client):
    html = _chat_html(client)
    assert 'const ADDRESS_CONFIRM_TITLE = "입력하신 배달주소가 맞나요?";' in html
    assert 'const ADDRESS_CONFIRM_YES_LABEL = "네 맞습니다";' in html
    assert 'const ADDRESS_CONFIRM_NO_LABEL = "아니에요";' in html
    assert 'const ADDRESS_CONFIRM_NO_LABEL = "아니요 주소가 달라요";' not in html
    assert '<div id="addrConfirmModal" class="addr-confirm-modal hidden" role="dialog" aria-modal="true" aria-labelledby="addrConfirmTitle">' in html
    assert '<h2 id="addrConfirmTitle" class="addr-confirm-title">입력하신 배달주소가 맞나요?</h2>' in html
    assert '<div id="addrConfirmAddress" class="addr-confirm-address"></div>' in html
    assert '<div id="addrConfirmDetail" class="addr-confirm-detail"></div>' in html
    assert '<div id="addrConfirmFee" class="addr-confirm-fee"></div>' in html
    assert '<div id="addrConfirmZone" class="addr-confirm-zone hidden"></div>' in html
    # 연욱님 요청(2026-12-29): 왼쪽 [네 맞습니다] · 오른쪽 [아니에요] 순서 · 문구
    assert '<button id="addrConfirmYes" class="addr-confirm-btn addr-confirm-yes" type="button">네 맞습니다</button>' in html
    assert '<button id="addrConfirmNo" class="addr-confirm-btn addr-confirm-no" type="button">아니에요</button>' in html
    actions = html[html.index('<div class="addr-confirm-actions">'):]
    actions = actions[:actions.index('</div>')]
    assert actions.index('addrConfirmYes') < actions.index('addrConfirmNo')   # 왼쪽=네 맞습니다, 오른쪽=아니에요
    # 공용 ghost-btn·primary-btn.slim 은 flex:1 1 auto·width:100% 규칙으로 50:50 레이아웃을 깨뜨렸다 — 더 이상 붙이지 않는다
    assert 'id="addrConfirmYes" class="primary-btn' not in html
    assert 'id="addrConfirmNo" class="ghost-btn' not in html
    assert 'class="addr-confirm-btn addr-confirm-yes"' in html
    assert 'class="addr-confirm-btn addr-confirm-no"' in html
    # 팝업이 주문서(#cartDrawer)·지도 모달 위에 뜨도록 z-index
    assert ".addr-confirm-modal { position: fixed; inset: 0; z-index: 88;" in html


def test_address_confirm_actions_layout_50_50_grid_and_no_wrap(client):
    """🎨 주소 확인 팝업 버튼 50:50 — 좁은 휴대폰에서도 글자 세로 찌그러짐·거대 박스가 나지 않는 CSS 회귀 검사."""
    html = _chat_html(client)
    css = _block(html, '/* 🚚 주문 접수 전 배달 주소 확인 팝업', '.fee-chat-btn {')
    # 1) 컨테이너는 1:1 두 칸 그리드
    assert ".addr-confirm-actions { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; align-items: stretch; }" in css
    # 예전 flex 규칙(특이도 충돌로 primary-btn.slim flex:1 1 auto 가 이겨 50:50 이 깨지던 원인)은 없다
    assert ".addr-confirm-actions { display: flex; gap: 8px; }" not in html
    assert ".addr-confirm-actions button { flex: 1 1 0; }" not in html
    # 2) 버튼 공통 — 줄바꿈 금지 · 한 글자씩 세로로 쪼개지지 않게 · 컴팩트한 높이
    btn = _block(css, ".addr-confirm-actions .addr-confirm-btn {", ".addr-confirm-actions .addr-confirm-yes {")
    for rule in [
        "min-width: 0;",
        "width: 100%;",
        "min-height: 48px;",
        "padding: 12px 14px;",
        "border-radius: 12px;",
        "font-size: 15px;",
        "font-weight: 700;",
        "white-space: nowrap;",
        "word-break: keep-all;",
    ]:
        assert rule in btn, rule
    # 3) 왼쪽 = 주 액션(초록/틸 배경 · 흰색 굵은 글씨)
    yes = _block(css, ".addr-confirm-actions .addr-confirm-yes {", ".addr-confirm-actions .addr-confirm-yes:active")
    assert "background: #0f766e;" in yes
    assert "color: #fff;" in yes
    assert "font-weight: 800;" in yes
    # 4) 오른쪽 = 보조 액션(연한 배경 · 얇은 테두리 · 진한 글씨)
    no = _block(css, ".addr-confirm-actions .addr-confirm-no {", ".addr-confirm-actions .addr-confirm-no:active")
    assert "border: 1px solid #cbd5e1;" in no
    assert "background: #f8fafc;" in no
    assert "color: #334155;" in no
    # 버튼 규칙이 ghost-btn/primary-btn 전역 규칙보다 뒤에 오고, 두 버튼 클래스 모두 전용 클래스로만 스타일된다
    assert html.index(".ghost-btn {") < html.index(".addr-confirm-actions .addr-confirm-btn {")
    assert html.index(".primary-btn.slim {") < html.index(".addr-confirm-actions .addr-confirm-btn {")
    assert "addr-confirm-actions .ghost-btn" not in html
    assert "addr-confirm-actions .primary-btn" not in html


def test_submit_order_shows_address_confirm_after_validation_and_before_countdown(client):
    html = _chat_html(client)
    submit = html[html.index("async function submitOrder()"):html.index("// ➕ 약 추가 모드 접수")]
    modal_at = submit.index("const addressConfirmed = await openAddressConfirmModal(address, addressDetail, confirmFeeText, confirmZoneNotice);")
    countdown_at = submit.index("const proceed = await startOrderCountdown();")
    fetch_at = submit.index('fetch("/api/orders"')
    # 필수 입력 검증·배달비 재계산 뒤 → 주소 확인 팝업 → 카운트다운 → POST
    assert submit.index("if (!pickup && !addressDetail) {") < modal_at
    assert submit.index("await requestFeeByAddress(address, { silent: true });") < modal_at
    assert modal_at < countdown_at < fetch_at
    assert "if (!addressConfirmed) return;" in submit
    modal_block = submit[submit.index("if (!pickup && !mirror.active) {"):countdown_at]
    assert "openAddressConfirmModal(address, addressDetail, confirmFeeText, confirmZoneNotice)" in modal_block
    # 팝업 안에 현재 주소·바뀐 배달료(+무료구역 안내)를 보여 준다
    assert '"🚚 " + formatCustomerDeliveryFeeText(deliveryFields.delivery_fee_vnd || 0)' in modal_block
    assert 'const confirmZoneNotice = hasDeliveryQuote ? deliveryFeeFreeZoneNotice(deliveryQuote) : "";' in modal_block


def test_address_confirm_modal_yes_and_no_behaviour(client):
    html = _chat_html(client)
    open_fn = _block(html, "function openAddressConfirmModal(address, addressDetail, feeText, zoneNotice) {", "function closeAddressConfirmModal(")
    assert "if (addressConfirmResolver) { const prev = addressConfirmResolver; addressConfirmResolver = null; prev(false); }" in open_fn
    assert "addressConfirmResolver = resolve;" in open_fn
    assert '$("addrConfirmAddress").textContent = String(address || "");' in open_fn
    assert 'detailNode.textContent = addressDetail ? "🏢 " + addressDetail : "";' in open_fn
    assert '$("addrConfirmFee").textContent = feeText || "";' in open_fn
    assert "zoneNode.textContent = zoneNotice || \"\";" in open_fn
    assert '$("addrConfirmModal").classList.remove("hidden");' in open_fn
    close_fn = _block(html, "function closeAddressConfirmModal(confirmed) {", "function handleAddressConfirmNo() {")
    assert 'if (modal) modal.classList.add("hidden");' in close_fn
    assert "if (resolve) resolve(!!confirmed);" in close_fn
    # [네 맞습니다] → true 로 닫아 그대로 주문접수 진행
    assert '$("addrConfirmYes").addEventListener("click", () => { closeAddressConfirmModal(true); });' in html
    # [아니에요] → 닫고 · 이전 주소 좌표·배달료 무효화 · 주소 입력창 포커스/스크롤
    no_fn = _block(html, "function handleAddressConfirmNo() {", '$("addrConfirmYes").addEventListener')
    assert "closeAddressConfirmModal(false);" in no_fn
    assert "invalidateDeliveryQuoteForAddressEdit();" in no_fn
    assert 'const input = $("fAddress");' in no_fn
    assert "input.focus();" in no_fn
    assert 'input.scrollIntoView({ behavior: "smooth", block: "center" });' in no_fn
    assert "toast(ADDRESS_CONFIRM_NO_TOAST);" in no_fn
    assert '$("addrConfirmNo").addEventListener("click", handleAddressConfirmNo);' in html


def test_address_confirm_can_repeat_on_retry_and_skips_mirror_or_pickup(client):
    html = _chat_html(client)
    # 1회 확인 플래그를 저장하지 않는다 — 다시 입력한 뒤 주문접수하면 같은 팝업이 다시 뜬다
    assert "addressConfirmConfirmed" not in html
    assert "addrConfirmOnce" not in html
    assert "woori_addr_confirm" not in html
    submit = html[html.index("async function submitOrder()"):html.index("// ➕ 약 추가 모드 접수")]
    assert submit.count("openAddressConfirmModal(") == 1
    # 미러 보기·포장(방문예약)은 팝업 제외 — pickup 이면 if (!addressConfirmed) return; 앞에서 검사하지 않는다
    assert "if (!pickup && !mirror.active) {" in submit
    # closeDrawer·주문 성공 경로에서 팝업 상태를 초기화하지 않는다(매번 새로 묻는다)
    assert "closeAddressConfirmModal" in html


# ---------------------------------------------------------------------------
# 3. 주소를 바꾸면 배달료·무료구역 안내도 새 주소 기준으로 갱신
# ---------------------------------------------------------------------------

def test_address_edit_invalidates_old_coords_and_fee(client):
    html = _chat_html(client)
    inv = _block(html, "function invalidateDeliveryQuoteForAddressEdit() {", "function cartKey(item)")
    assert "deliveryQuote = null;" in inv
    assert "pinState.quote = null;" in inv
    assert "feeLookupSeq += 1;" in inv
    assert "if (feeTimer) { clearTimeout(feeTimer); feeTimer = null; }" in inv
    assert 'if (box) box.classList.add("hidden");' in inv
    assert "pinState.marker = null;" in inv
    assert "renderCart();" in inv
    # 주소 입력창을 고치면(핀 포함) 그 주소에 묶인 좌표·배달료를 즉시 무효화한다
    listener = _block(html, '$("fAddress").addEventListener("input", () => {', "if ($(\"fAddressDetail\"))")
    assert 'if (deliveryQuote && !deliveryQuoteMatchesAddress($("fAddress").value.trim())) {' in listener
    assert "invalidateDeliveryQuoteForAddressEdit();" in listener
    assert listener.index("invalidateDeliveryQuoteForAddressEdit();") < listener.index("clearTimeout(addressTimer);")
    # 주소 자동완성 추천을 고를 때도 같은 주소가 아니면 기존 핀·배달료를 버린다
    pick = _block(html, "async function pickAddressSuggestion(item) {", "function showFormError(message) {")
    assert pick.count("if (deliveryQuote && !deliveryQuoteMatchesAddress(addr)) invalidateDeliveryQuoteForAddressEdit();") == 3
    # 주문접수 시에도 지금 입력된 주소와 다른 주소에 묶인 핀·배달료가 남아 있으면 버리고 다시 계산한다
    submit = html[html.index("async function submitOrder()"):html.index("// ➕ 약 추가 모드 접수")]
    assert "if (deliveryQuote && !deliveryQuoteMatchesAddress(address)) invalidateDeliveryQuoteForAddressEdit();" in submit
    assert submit.index("if (deliveryQuote && !deliveryQuoteMatchesAddress(address)) invalidateDeliveryQuoteForAddressEdit();") < submit.index("await requestFeeByAddress(address, { silent: true });")
    # 저장 주소를 자동입력할 때도 다른 주소의 핀·배달료가 남아 있으면 버린다
    restore = _block(html, "function restoreLastDeliveryAddress() {", "function normalizeAddressText(")
    assert "if (deliveryQuote && !deliveryQuoteMatchesAddress(saved.address)) invalidateDeliveryQuoteForAddressEdit();" in restore


def test_active_quote_rejects_stale_pin_after_address_change(client):
    html = _chat_html(client)
    fn = _block(html, "function activeQuoteFor(address) {", "function showFeeResult(")
    assert 'if (deliveryQuote.mode === "pin") return deliveryQuoteMatchesAddress(text) ? deliveryQuote : null;' in fn
    assert 'if (deliveryQuote.mode === "address" && deliveryQuote.address === text) return deliveryQuote;' in fn
    match_fn = _block(html, "function deliveryQuoteMatchesAddress(text) {", "function invalidateDeliveryQuoteForAddressEdit()")
    assert "const bound = normalizeAddressText(deliveryQuote.address);" in match_fn
    assert "return bound === normalizeAddressText(text);" in match_fn


def test_fee_result_box_shows_free_zone_notice_for_current_address(client):
    html = _chat_html(client)
    show = _block(html, "function showFeeResult(kind, text, allowRetry, allowUnpin, note) {", "function applyFeeQuote(")
    assert 'if (note) box.appendChild(el("div", "fee-zone-notice", note));' in show
    assert ".fee-result .fee-zone-notice {" in html
    apply = _block(html, "function applyFeeQuote(data, mode, addressText) {", "async function requestFeeByAddress(")
    assert "deliveryFeeFreeZoneNotice(deliveryQuote)" in apply
    refresh = _block(html, "async function refreshFeeForSubtotal() {", "function clearPinQuote() {")
    assert "deliveryFeeFreeZoneNotice(deliveryQuote)" in refresh


def test_confirm_modal_shows_changed_fee_and_free_zone_notice(client):
    html = _chat_html(client)
    submit = html[html.index("async function submitOrder()"):html.index("// ➕ 약 추가 모드 접수")]
    # 배달비 재계산(바뀐 주소 기준)이 팝업보다 먼저 끝난다
    assert submit.index("await refreshFeeForSubtotal();") < submit.index("openAddressConfirmModal(")
    assert "const hasDeliveryQuote = deliveryFields.delivery_lat != null && deliveryFields.delivery_lng != null;" in submit
    assert 'const confirmZoneNotice = hasDeliveryQuote ? deliveryFeeFreeZoneNotice(deliveryQuote) : "";' in submit
    assert ": \"🚚 배달료: 주소로 계산하지 못했어요 (약국에서 확인 후 안내)\";" in submit
    # 부분 갱신 때도 배달료·무료구역 안내가 새 주소 기준으로 다시 계산된다
    refresh = _block(html, "async function refreshFeeForSubtotal() {", "function clearPinQuote() {")
    assert "deliveryQuote = Object.assign({}, q, {" in refresh
    assert "in_zone: data.in_zone !== undefined ? !!data.in_zone : q.in_zone," in refresh
    assert "showFeeResult(free ? \"ok\" : \"\", \"🚚 \" + formatCustomerDeliveryFeeText(data.delivery_fee_vnd), true, q.mode === \"pin\", deliveryFeeFreeZoneNotice(deliveryQuote));" in refresh


# ---------------------------------------------------------------------------
# 4. 서버 — 바뀐 주소 좌표 기준으로 배달료·합계를 다시 계산해 저장
# ---------------------------------------------------------------------------

def test_order_fee_and_total_follow_changed_address(client, tmp_store):
    # Estella Heights(무료구역 안 · 50만동 미만) → 120,000동 + 80,000동 = 200,000동
    first = client.post("/api/orders", json=_order_payload(delivery_lat=ESTELLA[0], delivery_lng=ESTELLA[1])).json()["order"]
    assert first["delivery_fee_vnd"] == 80_000 and first["total_vnd"] == 200_000
    # "아니에요" 뒤 약국 근처(2.5km 이내)로 바꿔 접수 → 배달료 0동 · 합계도 바뀐다
    changed = client.post("/api/orders", json=_order_payload(delivery_lat=NEAR_SHOP[0], delivery_lng=NEAR_SHOP[1])).json()["order"]
    assert changed["delivery_fee_vnd"] == 0 and changed["total_vnd"] == 120_000
    assert changed["delivery_lat"] == NEAR_SHOP[0] and changed["delivery_lng"] == NEAR_SHOP[1]
    # 클라이언트가 옛 주소의 배달료(80,000동)를 그대로 보내도 서버가 바뀐 좌표로 다시 계산한다
    stale = client.post(
        "/api/orders",
        json=_order_payload(delivery_lat=NEAR_SHOP[0], delivery_lng=NEAR_SHOP[1], delivery_fee_vnd=80_000),
    ).json()["order"]
    assert stale["delivery_fee_vnd"] == 0 and stale["total_vnd"] == 120_000
    stored = tmp_store.get_order(stale["order_id"])
    assert stored["delivery_fee_vnd"] == 0 and stored["total_vnd"] == 120_000


def test_order_fee_for_changed_address_outside_zone_and_over_500k(client, tmp_store):
    # 무료구역 밖(빈홈 그랜드파크) 정액 80,000동
    vg = client.post("/api/orders", json=_order_payload(delivery_lat=VINHOMES[0], delivery_lng=VINHOMES[1])).json()["order"]
    assert vg["delivery_fee_vnd"] == 80_000 and vg["total_vnd"] == 200_000
    # 같은 Estella Heights 라도 500,000동 이상이면 무료 → 합계 = 상품 합계
    big_items = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}]
    free = client.post(
        "/api/orders",
        json=_order_payload(delivery_lat=ESTELLA[0], delivery_lng=ESTELLA[1], items=big_items),
    ).json()["order"]
    assert free["subtotal_vnd"] == 510_000 and free["delivery_fee_vnd"] == 0 and free["total_vnd"] == 510_000
    # 포장(pickup)은 좌표·배달료 없이 0동
    pickup = client.post(
        "/api/orders",
        json=_order_payload(order_type="pickup", visit_date="2026-12-30", visit_time="2026-12-30 10:00",
                             delivery_lat=ESTELLA[0], delivery_lng=ESTELLA[1], delivery_fee_vnd=80_000),
    ).json()["order"]
    assert pickup["delivery_fee_vnd"] == 0 and pickup["total_vnd"] == 120_000


# ---------------------------------------------------------------------------
# 5. 인라인 JS esprima 문법 검사
# ---------------------------------------------------------------------------

def test_chat_inline_js_parses_with_esprima_last_address_confirm(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
