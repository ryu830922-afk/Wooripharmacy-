# -*- coding: utf-8 -*-
"""🚚 주문가격 500,000동 이상 배달비 무료지역 안내 문구 (지도 핀 결과 박스 · 위치 확정 채팅 말풍선 · AI 지침).

연욱님 요청(2026-12-29, 지도에서 배달 위치 찍기 → Estella Heights 선택 시 하단에 "🚚 배달료 80,000동"만 보이던 화면):
"그럼 배달료 얼마,  주문가격 500,000동이상 배달비 무료지역입니다 이렇게 안내해줘"
"만약 주문가격 500,000동이상 배달비 무료지역이 아닙니다"

규칙:
- 무료구역 안(in_zone 또는 sunrise_complex_zone) + 아직 기준 금액 미만(delivery_fee_vnd > 0, fee_over_500k_vnd === 0)
  → "🚚 배달료 80,000동" + "주문가격 500,000동 이상 배달비 무료지역입니다."
- 무료구역 밖(in_zone·sunrise_complex_zone 모두 아님 · 빈홈 그랜드파크 정액 포함)
  → "🚚 배달료 80,000동" + "주문가격 500,000동 이상 배달비 무료지역이 아닙니다."
- 이미 무료(in_free_radius · zone_free_applied · delivery_fee_vnd === 0)
  → 기존대로 "배달료 무료"만 (안내 문구 없음)
- 거리(km)·기본 요금·추가 단가 같은 산정 사유는 고객에게 노출하지 않는다.
"""

from __future__ import annotations

import re

import pytest

# Estella Heights (연욱님 사진의 위치 — 기본 50만동 무료구역 안, 50만동 미만 80,000동)
ESTELLA = (10.8024, 106.7484)
# 빈홈 그랜드파크 — 무료구역 밖 정액 80,000동 (50만동 이상이어도 무료 아님)
VINHOMES = (10.8430, 106.8407)
# 약국 바로 근처 — 2.5km 이내 기본 무료
NEAR_SHOP = (10.7298, 106.7075)
# Sunrise Cityview — 단지 통일 요금(50만동 미만 30,000동 / 50만동 이상 무료)
SUNRISE_CITYVIEW = (10.7457, 106.7014)


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. /api/delivery-fee 응답 — 세 경우의 무료구역 플래그가 그대로 내려온다
# ---------------------------------------------------------------------------

def test_api_estella_heights_in_zone_under_500k(client):
    data = client.post("/api/delivery-fee", json={"lat": ESTELLA[0], "lng": ESTELLA[1], "subtotal_vnd": 0}).json()
    assert data["ok"] is True and data["estimated"] is True
    assert data["in_zone"] is True
    assert data["zone_min_order_vnd"] == 500_000
    assert data["zone_free_applied"] is False
    assert data["in_free_radius"] is False
    assert data["sunrise_complex_zone"] is False
    assert data["delivery_fee_vnd"] > 0 and data["fee_over_500k_vnd"] == 0


def test_api_estella_heights_over_500k_is_free(client):
    data = client.post("/api/delivery-fee", json={"lat": ESTELLA[0], "lng": ESTELLA[1], "subtotal_vnd": 500_000}).json()
    assert data["in_zone"] is True
    assert data["zone_free_applied"] is True
    assert data["delivery_fee_vnd"] == 0


def test_api_vinhomes_grand_park_outside_free_zone_even_over_500k(client):
    for subtotal in (0, 600_000):
        data = client.post("/api/delivery-fee", json={"lat": VINHOMES[0], "lng": VINHOMES[1], "subtotal_vnd": subtotal}).json()
        assert data["in_zone"] is False
        assert data["sunrise_complex_zone"] is False
        assert data["in_free_radius"] is False
        assert data["vinhomes_grand_park_fee_applied"] is True
        assert data["delivery_fee_vnd"] == 80_000
        assert data["fee_over_500k_vnd"] == 80_000


def test_api_near_shop_is_free_radius(client):
    data = client.post("/api/delivery-fee", json={"lat": NEAR_SHOP[0], "lng": NEAR_SHOP[1], "subtotal_vnd": 120_000}).json()
    assert data["in_free_radius"] is True
    assert data["delivery_fee_vnd"] == 0
    assert data["fee_over_500k_vnd"] == 0


def test_api_sunrise_cityview_under_and_over_500k(client):
    small = client.post("/api/delivery-fee", json={"lat": SUNRISE_CITYVIEW[0], "lng": SUNRISE_CITYVIEW[1], "subtotal_vnd": 0}).json()
    assert small["sunrise_complex_zone"] is True
    assert small["in_free_radius"] is False
    assert small["delivery_fee_vnd"] == 30_000 and small["fee_over_500k_vnd"] == 0
    assert small["sunrise_complex_free_min_subtotal_vnd"] == 500_000
    big = client.post("/api/delivery-fee", json={"lat": SUNRISE_CITYVIEW[0], "lng": SUNRISE_CITYVIEW[1], "subtotal_vnd": 500_000}).json()
    assert big["sunrise_complex_zone"] is True
    assert big["sunrise_complex_free_applied"] is True
    assert big["delivery_fee_vnd"] == 0


# ---------------------------------------------------------------------------
# 2. web/chat.html — 무료구역 안내 헬퍼 (세 경우 모두 구분)
# ---------------------------------------------------------------------------

def test_chat_has_free_zone_notice_helper_with_all_three_cases(client):
    html = _chat_html(client)
    fn = _block(html, "function deliveryFeeFreeZoneNotice(q) {", "const norm = (s) =>")
    # 기준 금액 기본값 500,000동
    assert "const ZONE_FREE_MIN_SUBTOTAL_VND = 500000;" in html
    # 이미 무료(2.5km 이내 · 50만동 이상 구역 무료 · 0동) → 문구 없음
    assert 'if (fee <= 0 || q.in_free_radius || q.zone_free_applied) return "";' in fn
    # 무료구역 안(아직 기준 미만) → 무료지역입니다 (기준 금액 동적 반영)
    assert "if (q.sunrise_complex_zone) {" in fn
    assert 'return "주문가격 " + fmtVnd(sunriseMin) + " 이상 배달비 무료지역입니다.";' in fn
    assert "if (q.in_zone) {" in fn
    assert "const zoneMin = Math.max(0, Number(q.zone_min_order_vnd || ZONE_FREE_MIN_SUBTOTAL_VND));" in fn
    assert 'if (Number(q.fee_over_500k_vnd || 0) === 0) return "주문가격 " + fmtVnd(zoneMin) + " 이상 배달비 무료지역입니다.";' in fn
    # 무료구역 밖(빈홈 그랜드파크 정액 등) → 무료지역이 아닙니다
    assert 'return "주문가격 " + fmtVnd(zoneMin) + " 이상 배달비 무료지역이 아닙니다.";' in fn
    assert 'return "주문가격 " + fmtVnd(ZONE_FREE_MIN_SUBTOTAL_VND) + " 이상 배달비 무료지역이 아닙니다.";' in fn
    # 거리·산정 사유 문구는 넣지 않는다
    assert "도로거리" not in fn
    assert "distance_km" not in fn
    assert "reason" not in fn


def test_chat_pin_result_box_stores_zone_fields_and_shows_notice(client):
    html = _chat_html(client)
    apply_pin = _block(html, "function applyPinData(data) {", "async function calculatePinFee(")
    # 세 경우 판정에 필요한 필드를 pinState.quote 에 보관한다
    assert "in_zone: !!data.in_zone, zone_min_order_vnd: Number(data.zone_min_order_vnd || ZONE_FREE_MIN_SUBTOTAL_VND)," in apply_pin
    assert "zone_free_applied: !!data.zone_free_applied," in apply_pin
    assert "sunrise_complex_zone: !!data.sunrise_complex_zone, sunrise_complex_free_applied: !!data.sunrise_complex_free_applied," in apply_pin
    assert "sunrise_complex_free_min_subtotal_vnd: Number(data.sunrise_complex_free_min_subtotal_vnd || ZONE_FREE_MIN_SUBTOTAL_VND)," in apply_pin
    # 금액 아래에 안내 한 줄 — 이미 무료면 zoneNotice 가 빈 문자열이라 표시되지 않는다
    assert 'const zoneNotice = deliveryFeeFreeZoneNotice(pinState.quote);' in apply_pin
    assert 'if (zoneNotice) box.appendChild(el("div", "pin-zone-notice", zoneNotice));' in apply_pin
    assert apply_pin.index('box.appendChild(el("div", "pin-summary", summaryText));') < apply_pin.index(
        'box.appendChild(el("div", "pin-zone-notice", zoneNotice));'
    )
    # 안내 줄 스타일
    assert ".pin-result .pin-zone-notice { font-size: 12.5px; font-weight: 700; margin-top: 4px; line-height: 1.4; }" in html
    assert "도로거리" not in apply_pin


def test_chat_fee_quote_stores_zone_fields_for_confirm_bubble(client):
    html = _chat_html(client)
    apply = _block(html, "function applyFeeQuote(data, mode, addressText) {", "async function requestFeeByAddress(")
    assert "in_zone: !!data.in_zone, zone_min_order_vnd: Number(data.zone_min_order_vnd || ZONE_FREE_MIN_SUBTOTAL_VND)," in apply
    assert "zone_free_applied: !!data.zone_free_applied," in apply
    assert "sunrise_complex_zone: !!data.sunrise_complex_zone, sunrise_complex_free_applied: !!data.sunrise_complex_free_applied," in apply
    refresh = _block(html, "async function refreshFeeForSubtotal() {", "function clearPinQuote() {")
    assert "in_zone: data.in_zone !== undefined ? !!data.in_zone : q.in_zone," in refresh
    assert "zone_free_applied: !!data.zone_free_applied," in refresh
    assert "sunrise_complex_zone: data.sunrise_complex_zone !== undefined ? !!data.sunrise_complex_zone : q.sunrise_complex_zone," in refresh


def test_chat_confirm_pin_bubble_adds_zone_notice_on_second_line(client):
    html = _chat_html(client)
    confirm = _block(html, "function confirmPin() {", "\n  let addressTimer = null;")
    assert "const zoneNotice = deliveryFeeFreeZoneNotice(deliveryQuote);" in confirm
    assert (
        'const confirmText = "🚚 " + formatCustomerDeliveryFeeText(q.delivery_fee_vnd) + (zoneNotice ? "\\n" + zoneNotice : "");'
        in confirm
    )
    # 줄바꿈은 formatReply 에서 문단으로 바뀌어 두 줄로 보인다
    assert "const lines = raw.split(\"\\n\");" in html
    # 금액·안내 문구만 — 거리·산정 사유는 그대로 금지
    assert "도로거리 약" not in confirm
    assert "q.summary_message || q.reason" not in confirm


# ---------------------------------------------------------------------------
# 3. ai_chat.py 지침 — 같은 세 경우 규칙
# ---------------------------------------------------------------------------

def test_ai_prompt_has_free_zone_and_non_free_zone_notices():
    import ai_chat

    prompt = ai_chat.build_system_prompt()
    assert "도구 결과의 delivery_fee_vnd(현재 장바구니 합계 기준)와 무료구역 여부를 다음 규칙대로 짧게 안내하세요." in prompt
    # (1) 이미 무료
    assert "(1) delivery_fee_vnd === 0이거나 in_free_radius: true·zone_free_applied: true이면 → \"배달료 무료\"." in prompt
    # (2) 무료구역 안 + 기준 미만
    assert "(2) delivery_fee_vnd > 0이고 무료구역 안(in_zone: true 또는 sunrise_complex_zone: true)이면서 fee_over_500k_vnd === 0이면 → \"배달료 80,000동 (주문가격 500,000동 이상 배달비 무료지역입니다.)\"" in prompt
    assert "zone_min_order_vnd" in prompt and "sunrise_complex_free_min_subtotal_vnd" in prompt
    # (3) 무료구역 밖
    assert "(3) delivery_fee_vnd > 0이고 무료구역 밖(in_zone: false이면서 sunrise_complex_zone: false이고 in_free_radius: false — 빈홈 그랜드파크 정액 80,000동 포함)이면 → \"배달료 80,000동 (주문가격 500,000동 이상 배달비 무료지역이 아닙니다.)\"." in prompt
    # 거리·기본 요금·추가 단가 산정 사유는 여전히 금지
    assert "도로거리(km)·2.5km 초과·기본 요금·추가 단가 같은 요금 산정 사유(summary_message·reason의 거리/단가 문구)는 고객에게 적지 마세요." in prompt


# ---------------------------------------------------------------------------
# 4. 인라인 JS esprima 문법 검사
# ---------------------------------------------------------------------------

def test_chat_inline_js_parses_with_esprima_free_zone_notice(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
