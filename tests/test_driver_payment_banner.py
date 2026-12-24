# -*- coding: utf-8 -*-
"""💵 기사 공유 화면(/driver/{order_id}) 결제 표시 — 계좌이체면 CK RỒI(수금 없음), 현금결제면 받을 총금액.

- /api/driver/{order_id} 가 payment_method(정규화)·total_vnd·subtotal_vnd·delivery_fee_vnd 를 돌려준다
- 계좌이체(bank_transfer) → CK RỒI / 현금결제(cash·pay_on_delivery) → 현금 결제 · 총금액
- 약 추가·금액 수정이 반영된 total_vnd 가 사장님 주문판·손님 채팅의 '결제 예정' 금액과 같다
"""

from __future__ import annotations

import os
import re

import pytest

import server

VN_TZ_OFFSET = "+07:00"
# 무료배달 구역(타오디엔) 안이지만 500,000동 미만이라 거리 배달비가 붙는 좌표
THAO_DIEN = (10.8030, 106.7350)


def _payload(subtotal: int = 450000, **overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "Thao Dien, Quận 2",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": subtotal, "qty": 1}],
        "delivery_lat": THAO_DIEN[0],
        "delivery_lng": THAO_DIEN[1],
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _driver_summary(client, tmp_store, order_id):
    token = tmp_store.get_order(order_id)["driver_token"]
    resp = client.get(f"/api/driver/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    assert "no-store" in resp.headers.get("cache-control", "")
    return resp.json()["order"]


def _admin_card(client, order_id):
    listed = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}
    return listed[order_id]


# ---------------------------------------------------------------------------
# 1. /api/driver/{order_id} 결제 필드 — 계좌이체
# ---------------------------------------------------------------------------

def test_driver_api_bank_transfer_has_payment_method_and_total(client, tmp_store, stub_dk):
    created = _create(client, payment_method="bank_transfer")
    order_id = created["order_id"]
    order = created["order"]
    # 450,000동(무료구역 500,000동 미만) → 거리 배달비가 붙는다
    assert order["subtotal_vnd"] == 450000
    assert order["delivery_fee_vnd"] > 0
    assert order["total_vnd"] == order["subtotal_vnd"] + order["delivery_fee_vnd"]

    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["payment_method"] == "bank_transfer"
    assert summary["payment_label"] == "계좌이체"
    assert summary["subtotal_vnd"] == 450000
    assert summary["delivery_fee_vnd"] == order["delivery_fee_vnd"]
    assert summary["total_vnd"] == order["subtotal_vnd"] + order["delivery_fee_vnd"]
    assert summary["total_vnd"] == order["total_vnd"]

    # 손님 채팅·사장님 주문판의 '결제 예정' 금액과 같은 total_vnd
    _admin_login(client)
    card = _admin_card(client, order_id)
    assert card["total_vnd"] == summary["total_vnd"]
    public = client.get(f"/api/orders/{order_id}", params={"token": created["order_token"]}).json()["order"]
    assert public["total_vnd"] == summary["total_vnd"]


# ---------------------------------------------------------------------------
# 2. /api/driver/{order_id} 결제 필드 — 현금결제
# ---------------------------------------------------------------------------

def test_driver_api_cash_has_payment_method_and_total(client, tmp_store, stub_dk):
    created = _create(client, payment_method="cash")
    order_id = created["order_id"]
    order = created["order"]
    assert order["payment_method"] == "cash"
    assert order["delivery_fee_vnd"] > 0

    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["payment_method"] == "cash"
    assert summary["payment_label"] == "만나서 현금결제"
    assert summary["subtotal_vnd"] == 450000
    assert summary["delivery_fee_vnd"] == order["delivery_fee_vnd"]
    assert summary["total_vnd"] == 450000 + order["delivery_fee_vnd"]
    assert summary["total_vnd"] == order["total_vnd"]

    _admin_login(client)
    card = _admin_card(client, order_id)
    assert card["total_vnd"] == summary["total_vnd"]


def test_driver_api_delivery_reply_also_carries_payment_fields(client, tmp_store, stub_dk):
    """위치 전송 응답의 order 에도 같은 결제 필드가 실린다(폴링 없이도 갱신)."""
    created = _create(client, payment_method="cash")
    order_id = created["order_id"]
    token = tmp_store.get_order(order_id)["driver_token"]
    resp = client.post(
        f"/api/driver/{order_id}/location",
        json={"token": token, "lat": 10.73, "lng": 106.71},
    )
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["payment_method"] == "cash"
    assert order["total_vnd"] == created["order"]["total_vnd"]


# ---------------------------------------------------------------------------
# 3. 약 추가·금액 수정이 기사 화면 총금액에 반영된다
# ---------------------------------------------------------------------------

def test_driver_cash_total_updates_after_add_items_and_amount_adjustment(client, tmp_store, stub_dk):
    created = _create(client, payment_method="cash")
    order_id = created["order_id"]
    order_token = created["order_token"]
    first_fee = created["order"]["delivery_fee_vnd"]
    assert first_fee > 0

    # 약 추가: 450,000 + 50,000 = 500,000동 → 무료배달 구역이라 배달비 0동
    added = client.post(
        f"/api/orders/{order_id}/add-items",
        json={"token": order_token, "items": [{"id": "102", "name": "추가약", "price_vnd": 50000, "qty": 1}]},
    )
    assert added.status_code == 200, added.text
    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["payment_method"] == "cash"
    assert summary["subtotal_vnd"] == 500000
    assert summary["delivery_fee_vnd"] == 0
    assert summary["total_vnd"] == 500000

    # 사장님이 총 결제 금액을 수정하면 기사 화면 total_vnd 도 그 값과 같아진다
    _admin_login(client)
    adjusted = client.post(
        f"/api/admin/orders/{order_id}/amount",
        json={"total_vnd": 123456, "reason": "추가 약 구매"},
    )
    assert adjusted.status_code == 200, adjusted.text
    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["total_vnd"] == 123456
    assert summary["total_vnd"] == _admin_card(client, order_id)["total_vnd"]


# ---------------------------------------------------------------------------
# 4. 결제수단 정규화 — 배달 시 결제(COD)는 현금 수금, 모르는 값은 그대로
# ---------------------------------------------------------------------------

def test_driver_api_pay_on_delivery_is_normalized_to_cash(client, tmp_store, stub_dk):
    created = _create(client, payment_method="pay_on_delivery")
    order_id = created["order_id"]
    assert created["order"]["payment_method"] == "pay_on_delivery"

    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["payment_method"] == "cash"
    assert summary["payment_label"] == "배달 시 결제"
    assert summary["total_vnd"] == created["order"]["total_vnd"]


def test_driver_payment_method_helper_keeps_unknown_and_empty():
    assert server._driver_payment_method({"payment_method": "bank_transfer"}) == "bank_transfer"
    assert server._driver_payment_method({"payment_method": "cash"}) == "cash"
    assert server._driver_payment_method({"payment_method": "pay_on_delivery"}) == "cash"
    assert server._driver_payment_method({"payment_method": "vietqr"}) == "vietqr"
    assert server._driver_payment_method({"payment_method": ""}) == ""
    assert server._driver_payment_method({}) == ""


def test_driver_order_with_unknown_payment_keeps_total_and_does_not_claim_cash():
    built = server._driver_order({"order_id": "WR-20261224-999", "payment_method": "", "total_vnd": 99000})
    assert built["payment_method"] == ""
    assert built["total_vnd"] == 99000


# ---------------------------------------------------------------------------
# 5. 기사 화면(HTML) — 결제 배너 자리·문구·폴링 갱신·esprima
# ---------------------------------------------------------------------------

def _driver_html(client) -> str:
    return client.get("/driver/WR-20261224-002", params={"token": "abc"}).text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def test_driver_html_payment_banner_sits_in_top_card_right_below_status(client):
    html = _driver_html(client)
    assert 'id="payBanner"' in html
    info = _block(html, '<section id="infoCard"', "<!-- 📷 배달 처리")
    # 정보 카드 안, 상태 줄 바로 아래·주소/길찾기보다 위 → 스크롤 없이 바로 보인다
    assert info.index('id="orderStatus"') < info.index('id="payBanner"') < info.index('id="address"')
    assert info.index('id="payBanner"') < info.index('id="directionsBtn"')
    # 결제 배너 색·큰 글씨 CSS
    assert ".pay-banner.bank { background: var(--green-soft); border-color: var(--green); color: #14532d; }" in html
    assert ".pay-banner.cash { background: #ffedd5; border-color: #ea580c; color: #7c2d12; }" in html
    assert ".pay-amount { font-size: 30px; font-weight: 900;" in html


def test_driver_html_renders_ck_roi_for_bank_transfer(client):
    html = _driver_html(client)
    fn = _block(html, "function renderPaymentBanner() {", "function renderOrder() {")
    bank = _block(fn, 'if (kind === "bank") {', 'if (kind === "cash") {')
    assert 'badge.textContent = "CK RỒI";' in bank
    assert 'bankSub.textContent = "계좌이체 완료 · Không thu tiền";' in bank
    # 계좌이체일 때는 금액·현금 안내를 넣지 않는다
    assert "총금액" not in bank
    assert "Thu tiền" not in bank
    # 결제수단 판정: bank_transfer → bank
    kind_fn = _block(html, "function paymentKind(orderData) {", "function renderPaymentBanner() {")
    assert 'if (method === "bank_transfer" || method === "bank-transfer" || method === "transfer") return "bank";' in kind_fn
    assert 'if (method === "cash" || method === "pay_on_delivery" || method === "pay-on-delivery" || method === "cod") return "cash";' in kind_fn


def test_driver_html_renders_total_vnd_for_cash(client):
    html = _driver_html(client)
    fn = _block(html, "function renderPaymentBanner() {", "function renderOrder() {")
    cash = _block(fn, 'if (kind === "cash") {', "// 결제수단을 알 수 없는 옛 주문")
    assert 'badge.textContent = "현금 결제 · Tiền mặt";' in cash
    assert 'amount.textContent = "총금액 " + fmtVnd(total) + "đ";' in cash
    assert 'cashSub.textContent = "Thu tiền: " + fmtVnd(total) + "đ";' in cash
    assert "총금액" in cash and "Thu tiền" in cash
    # 천 단위 쉼표 — 105,000đ 형식
    assert 'return String(num).replace(/\\B(?=(\\d{3})+(?!\\d))/g, ",");' in html
    assert re.sub(r"\B(?=(\d{3})+(?!\d))", ",", str(105000)) == "105,000"
    # 배달비가 있으면 상품 + 배달비 내역을 작게 (총액이 상품+배달비와 같을 때만)
    assert 'breakdown.textContent = "상품 " + fmtVnd(subtotal) + "đ + 배달비 " + fmtVnd(fee) + "đ";' in cash
    assert "subtotal + fee === total" in cash


def test_driver_html_unknown_payment_asks_to_check_instead_of_cash(client):
    html = _driver_html(client)
    fn = _block(html, "function renderPaymentBanner() {", "function renderOrder() {")
    unknown = fn[fn.index("// 결제수단을 알 수 없는 옛 주문"):]
    assert 'badge.textContent = "결제 확인 필요 · Kiểm tra";' in unknown
    assert "총금액" not in unknown and "CK RỒI" not in unknown


def test_driver_html_payment_banner_refreshes_on_every_poll(client):
    """loadSummary(4초 폴링) → renderOrder 가 매번 renderPaymentBanner() 를 다시 그린다."""
    html = _driver_html(client)
    assert "var POLL_INTERVAL_MS = 4000;" in html
    render_order = _block(html, "function renderOrder() {", "// 📷 도착 위치 사진 목록(최대 2장)")
    assert "renderPaymentBanner();" in render_order
    load = _block(html, "async function loadSummary(options) {", "function setSharingStatus()")
    assert "renderOrder();" in load
    # 값이 그대로면 다시 그리지 않고, 금액·결제수단이 바뀌면 즉시 다시 그린다
    fn = _block(html, "function renderPaymentBanner() {", "function renderOrder() {")
    assert "if (key === lastPaymentKey && !box.classList.contains(\"hidden\")) return;" in fn
    assert 'box.className = "pay-banner " + kind;' in fn
    # 도착/사진 응답의 order 로도 renderOrder() 가 불린다
    assert "renderOrder();" in _block(html, "async function handleArrive() {", "function compressImageFile(file) {")


@pytest.mark.parametrize("name", ["driver.html"])
def test_driver_inline_js_parses_with_esprima_payment(name):
    esprima = pytest.importorskip("esprima")
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", name)
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
