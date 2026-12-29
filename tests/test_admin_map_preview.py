# -*- coding: utf-8 -*-
"""🗺️ /admin 주문 카드 배달 주소 지도 미리보기 + ♻️ 카드 키 기반 재사용(폴링 깜빡임 방지).

연욱님 요청(2026-12-29): "배달주소가 많이 헷가려서 미리보기 띄워줘"

요구사항:
- 배달 주문(order_type !== "pickup") 이면서 좌표(delivery_lat·delivery_lng)가 있는 카드 안에
  컴팩트한 지도 미리보기(구글 지도 임베드 iframe · height 160px · border-radius 10px · 얇은 테두리)
  + '📍 구글 지도에서 크게 보기' 링크(좌표 delivery_lat,delivery_lng)
- 포장·방문예약(pickup) 주문이나 좌표가 없는 주문에는 표시하지 않는다
- /admin 은 5초마다 주문 목록을 다시 그리므로, 좌표·주문 데이터가 그대로면 카드 DOM(iframe 포함)을
  그대로 유지해 지도가 매 폴링마다 깜빡이지 않게 한다 (키 기반 재사용 + CSS order 정렬)
"""

from __future__ import annotations

import os
import re

import pytest


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def _admin(client) -> str:
    return client.get("/admin").text


# ---------------------------------------------------------------------------
# 1. 지도 미리보기 CSS · 빌더
# ---------------------------------------------------------------------------

def test_admin_has_compact_map_preview_css(client):
    html = _admin(client)
    assert ".order-map-preview {" in html
    assert ".order-map-frame {" in html
    frame_css = html[html.index(".order-map-frame {"):html.index(".order-map-foot {")]
    assert "width: 100%;" in frame_css
    assert "height: 160px;" in frame_css
    assert "border: 1px solid var(--line);" in frame_css
    assert "border-radius: 10px;" in frame_css
    assert ".order-map-open {" in html


def test_admin_map_preview_builder_uses_google_embed_iframe_and_open_link(client):
    html = _admin(client)
    assert "function buildOrderMapPreview(order) {" in html
    fn = _block(html, "function buildOrderMapPreview(order) {", "function buildOrderCard(order) {")
    # 좌표 고정(핀) — delivery_lat,delivery_lng
    assert 'const coord = String(order.delivery_lat) + "," + String(order.delivery_lng);' in fn
    # 구글 지도 임베드 iframe (지연 로드)
    assert '"https://maps.google.com/maps?q=" + encodeURIComponent(coord) + "&z=16&output=embed"' in fn
    assert 'frame.loading = "lazy";' in fn
    assert 'frame.className = "order-map-frame";' in fn
    assert 'frame.title = "배달 주소 지도 미리보기 (" + coord + ")";' in fn
    # 크게 보기 링크 — 핀 좌표 그대로
    assert 'el("a", "order-map-open", "📍 구글 지도에서 크게 보기")' in fn
    assert '"https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(coord)' in fn
    assert 'openLink.target = "_blank";' in fn
    assert 'openLink.rel = "noopener noreferrer";' in fn


def test_admin_card_embeds_map_preview_only_for_delivery_orders_with_coords(client):
    html = _admin(client)
    card = _block(html, "function buildOrderCard(order) {", "function buildDriverShareBox(order) {")
    # 배달 좌표 판정 + 지도 미리보기 삽입(배달 주문 · 좌표 있을 때만)
    assert "const hasDeliveryCoords = order.delivery_lat != null && order.delivery_lng != null" in card
    assert 'if (!isPickup && hasDeliveryCoords) card.appendChild(buildOrderMapPreview(order));' in card
    # 삽입 위치 — 주소·결제 정보(kv) 바로 아래
    assert card.index("card.appendChild(kv);") < card.index("card.appendChild(buildOrderMapPreview(order));")
    # 기존 주소 클릭 · 길찾기 링크는 그대로 유지
    assert 'el("a", "addr-link"' in card
    assert 'el("a", "dir-link", "📍 약국에서 거리·경로")' in card
    assert 'https://www.google.com/maps/dir/?api=1&origin=' in card


# ---------------------------------------------------------------------------
# 2. ♻️ 카드 키 기반 재사용 — 5초 폴링에도 iframe 이 다시 로드되지 않는다
# ---------------------------------------------------------------------------

def test_admin_render_orders_reuses_unchanged_cards_in_place(client):
    html = _admin(client)
    render = _block(html, "function renderOrders() {", "function buildOrderMapPreview(order) {")
    assert "const existing = new Map();" in render
    assert "existing.set(String(id), node);" in render
    assert "const key = orderCardRenderKey(order);" in render
    assert "if (card && card.isConnected && card.dataset.renderKey === key) {" in render
    assert "refreshKeptOrderCard(card, order);" in render
    assert "card.dataset.renderKey = key;" in render
    # DOM 이동 없이 CSS order 로 표시 순서 정렬 (iframe 재로드 방지)
    assert "card.style.order = String(idx);" in render
    # 지우고 다시 그리기(innerHTML="")는 주문 전 문의 탭·빈 목록에서만 — 주문 카드 목록 경로에는 없다
    assert render.count('grid.innerHTML = "";') == 2
    list_loop = render[render.index("const existing = new Map();"):]
    assert "innerHTML" not in list_loop


def test_admin_card_render_key_ignores_volatile_fields_and_includes_ui_state(client):
    html = _admin(client)
    assert "function orderCardRenderKey(order) {" in html
    key_fn = _block(html, "function orderCardRenderKey(order) {", "function refreshKeptOrderCard(card, order) {")
    # 매 초/10초마다 바뀌는 값은 키에서 빼서 폴링마다 재빌드되지 않게
    assert "delete copy.arrival_elapsed_seconds;" in key_fn
    assert "delete copy.driver_lat;" in key_fn
    assert "delete copy.driver_lng;" in key_fn
    assert "delete copy.driver_updated_at;" in key_fn
    assert "copy.__hasDriverLoc = hasDriverLoc ? 1 : 0;" in key_fn
    # 주문이 바뀌면(상태·사진·금액 등) 키가 달라져 새 카드로 다시 그린다
    assert "body = JSON.stringify(copy);" in key_fn
    assert "orderCardUiSignature(o)" in key_fn

    ui_fn = _block(html, "function orderCardUiSignature(order) {", "function orderCardRenderKey(order) {")
    for field in ("state.amountEdit", "state.updating", "state.pinging", "state.trackingDraft", "state.trackingSaving", "state.chatReadPending"):
        assert field in ui_fn, field

    # 재사용 카드에서 바뀌는 짧은 문구만 새로 맞춘다 (주문 시각·기사 위치 수신 시각)
    refresh = _block(html, "function refreshKeptOrderCard(card, order) {", "function renderOrders() {")
    assert 'card.querySelector(".oc-head .otime")' in refresh
    assert 'shortTime(order.created_at) + " · " + relativeTime(order.created_at)' in refresh
    assert 'card.querySelector(".driver-live-badge")' in refresh
    assert '"🟢 기사 위치 수신 중 (" + hhmm + ")"' in refresh


# ---------------------------------------------------------------------------
# 3. 기존 /admin 기능 마커 유지
# ---------------------------------------------------------------------------

def test_admin_existing_features_still_present(client):
    html = _admin(client)
    assert 'id="ordersGrid" class="grid"' in html
    assert "function buildOrderCard(order) {" in html
    assert "function buildOrderSteps(order) {" in html
    assert "function buildAdminStatusBar(order) {" in html
    assert "function buildOrderMapPreview(order) {" in html
    # 기사 위치 공유 · 도착 사진 · 차단 배지 · 주소 링크 유지
    assert "function buildDriverShareBox(order) {" in html
    assert "🛵 배달기사 도착 위치 사진" in html
    assert 'el("span", "blocked-badge", "🚫 차단됨")' in html
    assert 'el("a", "addr-link"' in html
    # 폴링 5초 유지
    assert "state.timer = setInterval(() => loadOrders(false), 5000);" in html


@pytest.mark.parametrize("name", ["admin.html"])
def test_admin_inline_js_parses_with_esprima_map_preview(name):
    esprima = pytest.importorskip("esprima")
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", name)
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
