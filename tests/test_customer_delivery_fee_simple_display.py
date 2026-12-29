# -*- coding: utf-8 -*-
"""🚚 /chat 손님 화면 배달료 표시 — 도로거리·산정 사유 문구 없이 '배달료 XX,XXX동 / 배달료 무료'만.

연욱님 요청(2026-12-24):
"도로거리 나오는부분 다 없애고 배달료 얼마 이렇게만 표시해줘"

검증:
- formatCustomerDeliveryFeeText(feeVnd) → 0동이면 "배달료 무료", 그 외 "배달료 80,000동".
- /chat 주문서 배달비 결과 박스(#feeResult) · 장바구니 합계 힌트 · 지도 핀 결과(pin-summary) ·
  핀 확정 채팅 말풍선/토스트 · 약 추가 미리보기 · 주문 진행 카드(#trSummary) 모두 금액만 표시.
- 고객 화면 어디에도 계산된 '도로거리 약 ...km' 문구를 출력하지 않는다.
- 정적 정책 안내(feePolicyNote·DELIVERY_FEE_TEXT)와 백엔드 계산 로직·/admin 사장님 화면은 그대로.
- 인라인 JS esprima 문법 검사 통과.
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. 손님 배달료 표시 헬퍼
# ---------------------------------------------------------------------------

def test_customer_delivery_fee_formatter_returns_amount_only(client):
    html = _chat_html(client)
    fn = _block(html, "function formatCustomerDeliveryFeeText(feeVnd) {", "const norm = (s) =>")
    assert "const fee = Math.max(0, Number(feeVnd || 0));" in fn
    assert 'return fee > 0 ? "배달료 " + fmtVnd(fee) : "배달료 무료";' in fn
    # fmtVnd(80000) → "80,000동" 이므로 "배달료 80,000동" / 0동이면 "배달료 무료"
    assert 'const fmtVnd = (n) => Number(n || 0).toLocaleString("ko-KR") + "동";' in html
    assert '"배달료 "' in fn and '"배달료 무료"' in fn


# ---------------------------------------------------------------------------
# 2. 주문서 배달비 결과 박스 · 장바구니 힌트 · 지도 핀 결과
# ---------------------------------------------------------------------------

def test_customer_fee_result_box_shows_only_delivery_fee_amount(client):
    html = _chat_html(client)
    apply = _block(html, "function applyFeeQuote(data, mode, addressText) {", "async function requestFeeByAddress(")
    assert '"🚚 " + formatCustomerDeliveryFeeText(data.delivery_fee_vnd)' in apply
    assert '"🚚 " + (data.reason' not in apply
    assert '"배달비 " + fmtVnd(data.delivery_fee_vnd)' not in apply
    # 위치를 못 찾았을 때의 안내 문구(거리 표시 아님)는 그대로 남는다
    assert 'showFeeResult("warn", "📍 " + (data.reason || "주소로 위치를 찾지 못했어요' in apply
    # 수량 변경 후 재계산 결과 박스도 금액만
    refresh = _block(html, "async function refreshFeeForSubtotal() {", "function clearPinQuote() {")
    # 2026-12-29: 금액 옆에 무료구역 안내 한 줄(deliveryFeeFreeZoneNotice)이 붙는다 — 금액 부분은 그대로
    assert 'showFeeResult(free ? "ok" : "", "🚚 " + formatCustomerDeliveryFeeText(data.delivery_fee_vnd), true, q.mode === "pin", deliveryFeeFreeZoneNotice(deliveryQuote));' in refresh
    # 지도 핀 모달 결과(pin-summary)도 금액만 — 거리·사유 상세줄(pin-detail)은 출력하지 않는다
    apply_pin = _block(html, "function applyPinData(data) {", "async function calculatePinFee(")
    assert 'const summaryText = "🚚 " + formatCustomerDeliveryFeeText(data.delivery_fee_vnd);' in apply_pin
    assert 'box.appendChild(el("div", "pin-summary", summaryText));' in apply_pin
    assert 'el("div", "pin-detail"' not in html
    assert "data.summary_message || data.reason" not in apply_pin


def test_order_form_and_tracker_show_only_short_delivery_fee(client):
    html = _chat_html(client)
    render_cart = _block(html, "function renderCart() {", "function openDrawer() {")
    assert 'totals.appendChild(el("div", "hint", "🚚 " + formatCustomerDeliveryFeeText(fee)));' in render_cart
    assert "deliveryQuote.reason" not in render_cart
    # 주문 진행 카드 — 배달 주문만 🚚 배달료 XX,XXX동 / 🚚 배달료 무료 (포장·방문예약은 표시하지 않음)
    tracker = _block(html, "function renderTracker() {", "function updateTrackerArrival(order) {")
    assert (
        'if (!isPickup && (order.delivery_fee_reason || feeNum > 0)) '
        'summary.appendChild(el("div", "t-opt", "🚚 " + formatCustomerDeliveryFeeText(feeNum)));' in tracker
    )
    assert '"🚚 " + order.delivery_fee_reason' not in tracker
    assert "도로거리 약" not in tracker


def test_pin_confirm_bubble_and_toast_show_only_short_delivery_fee(client):
    html = _chat_html(client)
    confirm = _block(html, "function confirmPin() {", "\n  let addressTimer = null;")
    assert 'showFeeResult(free ? "ok" : "", "🚚 " + formatCustomerDeliveryFeeText(q.delivery_fee_vnd), true, true, deliveryFeeFreeZoneNotice(deliveryQuote));' in confirm
    # 2026-12-29: 무료구역 안/밖 안내 한 줄(deliveryFeeFreeZoneNotice)이 금액 뒤에 붙는다 — 금액 부분은 그대로
    assert 'const confirmText = "🚚 " + formatCustomerDeliveryFeeText(q.delivery_fee_vnd) + (zoneNotice ? "\\n" + zoneNotice : "");' in confirm
    assert 'const zoneNotice = deliveryFeeFreeZoneNotice(deliveryQuote);' in confirm
    assert 'toast(inFreeRadius ? "📍 배달 위치를 저장했어요" : "📍 배달 위치를 저장했어요 · " + formatCustomerDeliveryFeeText(q.delivery_fee_vnd));' in confirm
    assert "q.summary_message || q.reason" not in confirm
    assert '"📍 " + q.summary_message' not in confirm
    assert "도로거리 약" not in confirm


def test_add_order_preview_shows_only_short_delivery_fee(client):
    html = _chat_html(client)
    ensure = _block(html, "function ensureAddOrderPreview() {", "function renderAddOrderPreview() {")
    assert "reason: formatCustomerDeliveryFeeText(fee)" in ensure
    assert 'reason: data.reason || ""' not in ensure
    preview = _block(html, "function renderAddOrderPreview() {", "function renderTracker() {")
    assert 'if (!loading && addPreview.reason) box.appendChild(el("div", "ap-note", "🚚 " + addPreview.reason));' in preview


# ---------------------------------------------------------------------------
# 3. 고객 화면에 도로거리 약 ...km 문구 없음 · 정적 정책/사장님 화면 유지
# ---------------------------------------------------------------------------

def test_customer_chat_html_never_renders_road_distance_fee_reason(client):
    html = _chat_html(client)
    assert "도로거리 약" not in html
    assert '"🚚 " + order.delivery_fee_reason' not in html
    assert '"🚚 " + deliveryQuote.reason' not in html
    assert '"🚚 " + data.reason' not in html
    assert '"📍 " + q.summary_message' not in html
    # 회색 정적 정책 안내(#feePolicyNote · DELIVERY_FEE_TEXT)는 그대로 유지
    assert 'id="feePolicyNote"' in html
    assert "호치민 전역 배달 가능" in html
    assert "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동" in html
    assert "지정 구역 500,000동 이상 무료" in html


def test_admin_keeps_full_delivery_fee_reason_and_distance(client):
    admin = client.get("/admin").text
    assert "delivery_fee_reason" in admin and "delivery_distance_km" in admin
    assert 'if (order.delivery_distance_km != null) text += "약국에서 약 " + Number(order.delivery_distance_km).toFixed(1) + "km · ";' in admin
    assert "text += order.delivery_fee_reason" in admin
    assert "도로거리 2.5km 이내" in admin
    assert "지도에서 배달 위치 보기" in admin


def test_backend_delivery_fee_reason_and_distance_fields_stay_intact():
    """백엔드 계산 로직·응답 필드는 그대로 — 손님 화면 표시만 바뀐다."""
    import delivery_fee

    assert hasattr(delivery_fee, "calculate_delivery_fee")
    assert delivery_fee.FREE_RADIUS_KM == 2.5
    assert delivery_fee.BASE_FEE_VND == 30000
    assert delivery_fee.STEP_KM == 2.0
    assert delivery_fee.STEP_FEE_VND == 10000
    assert delivery_fee.MAX_DELIVERY_FEE_VND == 100000


def test_ai_prompt_asks_for_amount_only_customer_reply():
    import ai_chat

    prompt = ai_chat.build_system_prompt()
    # 2026-12-29: 금액 + 무료구역 안/밖 안내 한 줄 (거리·산정 사유는 여전히 금지)
    assert '도구 결과의 delivery_fee_vnd(현재 장바구니 합계 기준)와 무료구역 여부를 다음 규칙대로 짧게 안내하세요.' in prompt
    assert '"배달료 80,000동 (주문가격 500,000동 이상 배달비 무료지역입니다.)"' in prompt
    assert '"배달료 80,000동 (주문가격 500,000동 이상 배달비 무료지역이 아닙니다.)"' in prompt
    assert '"배달료 무료"' in prompt
    assert "도로거리(km)·2.5km 초과·기본 요금·추가 단가 같은 요금 산정 사유" in prompt
    # 기존 테스트가 기대하는 도구 결과 안내(summary_message)는 남아 있다
    assert "summary_message" in prompt


# ---------------------------------------------------------------------------
# 4. 인라인 JS esprima 문법 검사
# ---------------------------------------------------------------------------

def test_chat_inline_js_parses_with_esprima_customer_fee_display(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
