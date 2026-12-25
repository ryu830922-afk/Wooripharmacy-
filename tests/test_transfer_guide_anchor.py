# -*- coding: utf-8 -*-
"""🏦 입금 안내 카드(#transferGuideCard) 위치 — '주문접수 안내' 말풍선 바로 아래 고정.

2026-12-24 사장님 보고: 새로고침·미러 복원 때 입금 안내가 채팅 맨 끝(배달 출발 말풍선 밑)으로 내려갔다.
- mountTransferGuideCard 는 list.appendChild(card) 로 맨 끝에 붙이지 않고,
  transferGuideAnchor()(= 마지막 주문접수 안내 말풍선, 없으면 #tracker) 바로 뒤에 insertBefore 로 끼운다.
- 새 주문접수 안내 말풍선이 추가되면 입금 안내 카드를 그 바로 뒤로 다시 옮긴다.
- scrollToOrderNotice() · mountDriverLiveCard()(기사 위치 지도는 맨 아래)는 그대로 동작한다.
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


def test_transfer_guide_anchor_is_after_order_received_notice_not_list_end(client):
    html = _chat_html(client)
    anchor = _block(html, "function transferGuideAnchor() {", "function placeTransferGuideCard(card) {")
    # 1순위: 마지막 '주문접수 안내' 말풍선(.msg[data-order-notice="1"]) — findLastOrderNoticeRow
    assert "const notice = findLastOrderNoticeRow();" in anchor
    assert "if (notice && notice.parentNode === list) return notice;" in anchor
    # 2순위: 진행 상태 카드(#tracker)
    assert 'const trackerCard = $("tracker");' in anchor
    assert "if (trackerCard && trackerCard.parentNode === list) return trackerCard;" in anchor
    assert "return null;" in anchor

    place = _block(html, "function placeTransferGuideCard(card) {", "function mountTransferGuideCard(card) {")
    # 기준 노드 바로 뒤에 insertBefore — 그 뒤 채팅(준비중입니다·배달 출발·손님 메시지)은 입금 안내 밑으로 쌓인다
    assert "if (anchor.nextElementSibling !== card) list.insertBefore(card, anchor.nextSibling);" in place
    # 기준 노드가 없을 때만 맨 끝
    assert "if (list.lastElementChild !== card) list.appendChild(card);" in place


def test_mount_transfer_guide_replaces_existing_and_uses_anchor(client):
    html = _chat_html(client)
    mount = _block(html, "function mountTransferGuideCard(card) {", "function scrollToTransferGuideCard(smooth) {")
    # 예전처럼 무조건 list.appendChild(card) 로 맨 끝에 붙이지 않는다
    assert "list.appendChild(card);" not in mount
    assert "existing.replaceWith(card);" not in mount
    assert "placeTransferGuideCard(card);" in mount
    # 기존 카드(먼저 붙어 있던 같은 id 노드)는 새 카드로 교체 전에 제거한다 (중복 id 방지)
    assert "if (existing && existing !== card && existing.parentNode) existing.parentNode.removeChild(existing);" in mount


def test_add_message_reanchors_transfer_guide_when_new_order_notice_appended(client):
    html = _chat_html(client)
    fn = html[html.index("function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {"):html.index("function buildProductCard(p) {")]
    assert 'if (role === "assistant" && row.getAttribute("data-order-notice") === "1") {' in fn
    reanchor = fn[fn.index('if (role === "assistant" && row.getAttribute("data-order-notice") === "1") {'):]
    assert 'const guide = $("transferGuideCard");' in reanchor
    assert "if (guide && guide.parentNode === $(\"chatList\")) placeTransferGuideCard(guide);" in reanchor
    # 주문접수 안내가 나중에 새로 붙어도 입금 안내 카드가 그 바로 아래로 다시 옮겨진다
    assert fn.index('$("chatList").appendChild(row);') < fn.index('placeTransferGuideCard(guide);')


def test_scroll_and_driver_live_card_behaviour_preserved(client):
    html = _chat_html(client)
    # 주문 직후 스크롤은 여전히 '주문접수 안내 메시지' 기준
    guide_scroll = _block(html, "function scrollToTransferGuideCard(smooth) {", "function buildTransferCardBase(title, order, type) {")
    assert "if (scrollToOrderNotice()) return;" in guide_scroll
    # 기사 위치 지도 카드는 여전히 채팅 맨 아래로 옮긴다
    live = _block(html, "function mountDriverLiveCard(box) {", "function dockDriverLiveCardInTracker(box) {")
    assert "if (box.parentNode !== list || box !== list.lastElementChild) list.appendChild(box);" in live
    # 새 메시지가 붙으면 기사 위치 카드를 맨 아래로 다시 옮긴다
    fn = html[html.index("function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {"):html.index("function buildProductCard(p) {")]
    assert '$("chatList").appendChild(liveCard);' in fn


def test_transfer_guide_anchor_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
