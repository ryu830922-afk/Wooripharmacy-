# -*- coding: utf-8 -*-
"""조제약 옵션(증상 체크·추가 약) — 배달K 옵션 파싱, 주문 금액 합산, /admin·알림·/chat 표시."""

from __future__ import annotations

import copy
import json

import httpx
import pytest

import ai_chat
import notifications
import orders as orders_mod
import server
import shop_policy
from conftest import StubDeliveryK
from deliveryk import DeliveryKClient, option_groups, product_item


# ---------------------------------------------------------------------------
# 배달K 실데이터 모양의 옵션 픽스처 (상품 818592 '감기약 L1' 구조를 축약)
# ---------------------------------------------------------------------------

REAL_LIKE_DETAIL = {
    "id": "818592",
    "name": "감기약 1일 2회 아침/저녁 3일분 (L1)",
    "shop_id": "7537",
    "price": 350000,
    "description": "<p>증상에 따라 옵션을 체크해 주세요.</p>",
    "category_id": "52616",
    "is_display": True,
    "is_order": True,
    "is_stock": False,
    "stock": 0,
    "thumb_url": "https://img.example.com/l1.jpg",
    "option_sets_count": 4,
    "option_sets": [
        {
            "id": "355178",
            "type": "single",
            "name": "약물 알러지 유무 체크",
            "options": [
                {"id": "1458581", "name": "약물 알러지 없음", "price": 0, "disabled": False},
                {"id": "1458582", "name": "약물 알러지 있음", "price": 0, "disabled": False},
            ],
        },
        {
            "id": "233799",
            "type": "multi",
            "name": "증상 및 약 추가",
            "options": [
                {"id": "962542", "name": "열(sốt)", "price": 0, "disabled": None},
                {"id": "994609", "name": "두통(đau đầu)", "price": 0, "disabled": None},
                {"id": "929758", "name": "몸살(nhức mỏi)", "price": 0, "disabled": False},
                {"id": "929759", "name": "기침(ho khan)", "price": 0, "disabled": True},
            ],
        },
        {
            "id": "436624",
            "type": "single",
            "name": "항생제 추가 체크",
            "options": [
                {"id": "1818997", "name": "항생제 추가 안함", "price": 0, "disabled": False},
                {"id": "1818998", "name": "항생제 추가함", "price": 200000, "disabled": False},
            ],
        },
        {
            "id": "247618",
            "type": "multi",
            "name": "필요 시 체크",
            "options": [
                {"id": "1257381", "name": "에키나포스정 1박스", "price": 170000, "disabled": False},
                {"id": "1247880", "name": "따뜻한 약국전용 쌍화탕 1병", "price": 30000, "disabled": False},
            ],
        },
    ],
}


def _mock_client(request_log: list[str] | None = None) -> DeliveryKClient:
    detail = copy.deepcopy(REAL_LIKE_DETAIL)

    def handler(request: httpx.Request) -> httpx.Response:
        if request_log is not None:
            request_log.append(str(request.url.path))
        if request.url.path == "/api/product-display-v2/818592":
            return httpx.Response(200, json=detail)
        if request.url.path == "/api/product-display-v2/999999":
            return httpx.Response(404, json={"message": "not found"})
        if request.url.path == "/api/product-display-v2/888888":
            # 배달K 상세 API는 실제로 없는 상품에 422("상품이 없습니다")를 돌려준다
            return httpx.Response(422, json={"message": "상품이 없습니다"})
        if request.url.path == "/api/shops/7537/product-categories-products":
            return httpx.Response(200, json=[{
                "id": "52616", "name": "증상별15세이상성인조제약(전문의약품)",
                "grid_name": "증상별 조제약", "products_count": 24, "on_sale": True, "is_hidden": False,
            }])
        return httpx.Response(404, json={"message": "unknown path"})

    return DeliveryKClient(api_base="https://api.deliveryk.test/api", cache_ttl=45, transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# 1. 배달K 옵션 파싱
# ---------------------------------------------------------------------------

def test_option_groups_parses_single_multi_and_extra_prices():
    groups = option_groups(REAL_LIKE_DETAIL)
    assert [g["name"] for g in groups] == [
        "약물 알러지 유무 체크", "증상 및 약 추가", "항생제 추가 체크", "필요 시 체크",
    ]
    assert groups[0]["type_code"] == "single" and groups[0]["type"] == "택1"
    assert groups[1]["type_code"] == "multi" and groups[1]["type"] == "복수선택"
    # 단일 선택(택1) 그룹과 이름에 '증상'이 든 복수 선택 그룹(증상 및 약 추가)은 필수,
    # '필요 시 체크' 같은 증상이 아닌 복수 선택은 선택형
    assert [g["required"] for g in groups] == [True, True, True, False]
    assert groups[1]["name"] == "증상 및 약 추가" and groups[1]["required"] is True
    assert groups[2]["name"] == "항생제 추가 체크" and groups[2]["required"] is True
    assert groups[3]["name"] == "필요 시 체크" and groups[3]["required"] is False
    assert groups[0]["id"] == "355178"
    assert groups[1]["option_count"] == 4
    assert groups[1]["options"][0] == {"id": "962542", "name": "열(sốt)", "extra_vnd": 0}
    assert groups[1]["options"][3]["disabled"] is True
    assert groups[2]["options"][1] == {"id": "1818998", "name": "항생제 추가함", "extra_vnd": 200000}
    assert groups[3]["options"][0]["extra_vnd"] == 170000


def test_option_groups_required_only_single_and_symptom_multi():
    """필수(required)는 단일 선택(택1)과 이름에 '증상'이 든 복수 선택 그룹에만 적용한다."""
    detail = {
        "id": "1",
        "name": "테스트 상품",
        "option_sets": [
            {"id": "1", "type": "multi", "name": "증상 및 약 추가", "options": [{"id": "a", "name": "열", "price": 0}]},
            {"id": "2", "type": "multi", "name": "필요 시 체크", "options": [{"id": "b", "name": "쌍화탕", "price": 0}]},
            {"id": "3", "type": "multi", "name": "추가 선택", "options": [{"id": "c", "name": "마스크", "price": 0}]},
            {"id": "4", "type": "multi", "name": "함께 구매", "options": [{"id": "d", "name": "물약컵", "price": 0}]},
            {"id": "5", "type": "single", "name": "항생제 추가 체크", "options": [{"id": "e", "name": "안함", "price": 0}]},
        ],
    }
    flags = {g["name"]: g["required"] for g in option_groups(detail)}
    assert flags == {
        "증상 및 약 추가": True,
        "필요 시 체크": False,
        "추가 선택": False,
        "함께 구매": False,
        "항생제 추가 체크": True,
    }


def test_product_item_has_structured_options_and_summary():
    item = product_item(REAL_LIKE_DETAIL, "증상별 조제약", include_options=True, description="설명")
    assert item["has_options"] is True
    assert len(item["options"]) == 4
    assert "항생제 추가함 (+200,000동)" in item["options_summary"]
    assert "열(sốt)" in item["options_summary"]
    assert "[선택불가]" in item["options_summary"]  # disabled 옵션 표시
    # 재고 미관리(is_stock=false) 상품은 재고 있음·판매중으로 본다
    assert item["in_stock"] is True and item["is_sold_out"] is False


def test_product_item_in_stock_and_is_sold_out_flags():
    on_sale = product_item({**REAL_LIKE_DETAIL, "id": "1", "is_display": True, "is_order": True, "is_stock": True, "stock": 5})
    assert on_sale["status"] == "판매중" and on_sale["in_stock"] is True and on_sale["is_sold_out"] is False
    sold_out = product_item({**REAL_LIKE_DETAIL, "id": "2", "is_display": True, "is_order": False, "is_stock": True, "stock": 0})
    assert sold_out["status"] == "품절" and sold_out["in_stock"] is False and sold_out["is_sold_out"] is True
    paused = product_item({**REAL_LIKE_DETAIL, "id": "3", "is_display": False, "is_order": False, "is_stock": True, "stock": 5})
    assert paused["status"] == "판매중지" and paused["in_stock"] is False and paused["is_sold_out"] is False


def test_get_product_detail_fetches_and_caches_deliveryk_options():
    calls: list[str] = []
    client = _mock_client(calls)
    detail = client.get_product_detail("818592")
    assert detail is not None
    assert detail["id"] == "818592"
    assert detail["price_vnd"] == 350000
    assert detail["category_name"] == "증상별15세이상성인조제약(전문의약품)"
    assert [g["type_code"] for g in detail["options"]] == ["single", "multi", "single", "multi"]
    assert detail["options"][2]["options"][1]["extra_vnd"] == 200000
    assert detail["description"] == "증상에 따라 옵션을 체크해 주세요."
    assert detail["from_cache"] is False

    detail_calls = [p for p in calls if p == "/api/product-display-v2/818592"]
    assert len(detail_calls) == 1

    again = client.get_product_detail("818592")
    assert again is not None and again["from_cache"] is True
    assert [p for p in calls if p == "/api/product-display-v2/818592"] == ["/api/product-display-v2/818592"]  # 캐시 재사용


def test_get_product_detail_returns_none_for_unknown_product():
    client = _mock_client()
    assert client.get_product_detail("999999") is None
    assert client.get_product_detail("888888") is None  # DeliveryK 422(상품이 없습니다)


# ---------------------------------------------------------------------------
# 2. 주문 검증 · 합계 계산
# ---------------------------------------------------------------------------

SELECTED_OPTIONS = [
    {"group": "약물 알러지 유무 체크", "type": "single", "options": [{"id": "1458581", "name": "약물 알러지 없음", "extra_vnd": 0}]},
    {
        "group": "증상 및 약 추가",
        "type": "multi",
        "options": [
            {"id": "962542", "name": "열(sốt)", "extra_vnd": 0},
            {"id": "994609", "name": "두통(đau đầu)", "extra_vnd": 0},
        ],
    },
    {"group": "항생제 추가 체크", "type": "single", "options": [{"id": "1818998", "name": "항생제 추가함", "extra_vnd": 200000}]},
]


def _order_payload(items, **overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": items,
    }
    payload.update(overrides)
    return payload


def test_validate_order_sums_selected_options_into_unit_price_and_subtotal():
    validated = orders_mod.validate_order_payload(_order_payload([{
        "id": "818592",
        "name": "감기약 1일 2회 아침/저녁 3일분 (L1)",
        "price_vnd": 350000,
        "qty": 1,
        "selected_options": SELECTED_OPTIONS,
        "unit_price_vnd": 550000,
        "options_extra_vnd": 200000,
        "options_text": "약물 알러지 유무 체크: 약물 알러지 없음 / 증상 및 약 추가: 열(sốt), 두통(đau đầu) / 항생제 추가 체크: 항생제 추가함 (+200,000동)",
    }]))
    item = validated["items"][0]
    assert item["price_vnd"] == 350000
    assert item["options_extra_vnd"] == 200000
    assert item["unit_price_vnd"] == 550000
    assert item["line_total_vnd"] == 550000
    assert validated["subtotal_vnd"] == 550000
    assert item["selected_options"][1]["options"][0]["name"] == "열(sốt)"
    assert "항생제 추가함 (+200,000동)" in item["options_text"]


def test_validate_order_generates_options_text_when_missing_and_scales_with_qty():
    validated = orders_mod.validate_order_payload(_order_payload([{
        "id": "818592", "name": "감기약 (L1)", "price_vnd": 350000, "qty": 2,
        "selected_options": SELECTED_OPTIONS,
    }]))
    item = validated["items"][0]
    assert item["unit_price_vnd"] == 550000
    assert item["line_total_vnd"] == 1100000
    assert validated["subtotal_vnd"] == 1100000
    assert item["options_text"] == (
        "약물 알러지 유무 체크: 약물 알러지 없음 / 증상 및 약 추가: 열(sốt), 두통(đau đầu) / "
        "항생제 추가 체크: 항생제 추가함 (+200,000동)"
    )


def test_validate_order_keeps_backward_compat_without_options():
    validated = orders_mod.validate_order_payload(_order_payload([
        {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2},
    ]))
    item = validated["items"][0]
    assert item["unit_price_vnd"] == 15000
    assert item["options_extra_vnd"] == 0
    assert item["line_total_vnd"] == 30000
    assert "selected_options" not in item and "options_text" not in item
    assert validated["subtotal_vnd"] == 30000


@pytest.mark.parametrize("selected_options, extra, message", [
    # 택1(single) 그룹에 2개 선택
    ([{"group": "알러지", "type": "single", "options": [
        {"name": "없음", "extra_vnd": 0}, {"name": "있음", "extra_vnd": 0}]}], None, "한 항목만"),
    # 옵션 항목이 비어 있음
    ([{"group": "증상", "type": "multi", "options": []}], None, "선택한 항목이 없습니다"),
    # 옵션 그룹 형식 오류
    (["not-a-dict"], None, "형식이 올바르지 않습니다"),
    # selected_options 자체가 리스트가 아님
    ({"group": "증상"}, None, "형식이 올바르지 않습니다"),
    # 옵션 추가 금액 합계 불일치
    (SELECTED_OPTIONS, 100000, "합계가 선택한 옵션과 맞지 않습니다"),
])
def test_validate_order_rejects_invalid_options(selected_options, extra, message):
    item = {
        "id": "818592", "name": "감기약 (L1)", "price_vnd": 350000, "qty": 1,
        "selected_options": selected_options,
    }
    if extra is not None:
        item["options_extra_vnd"] = extra
    with pytest.raises(orders_mod.OrderError) as exc:
        orders_mod.validate_order_payload(_order_payload([item]))
    assert exc.value.code == "invalid_options"
    assert message in exc.value.message


def test_validate_order_rejects_unit_price_mismatch():
    item = {
        "id": "818592", "name": "감기약 (L1)", "price_vnd": 350000, "qty": 1,
        "selected_options": SELECTED_OPTIONS, "unit_price_vnd": 350000,  # 550,000 이어야 함
    }
    with pytest.raises(orders_mod.OrderError) as exc:
        orders_mod.validate_order_payload(_order_payload([item]))
    assert exc.value.code == "invalid_unit_price"
    assert "550,000동" in exc.value.message


def test_validate_order_rejects_negative_option_extra():
    item = {
        "id": "818592", "name": "감기약 (L1)", "price_vnd": 350000, "qty": 1,
        "selected_options": [{"group": "추가", "type": "multi", "options": [{"name": "약", "extra_vnd": -1000}]}],
    }
    with pytest.raises(orders_mod.OrderError) as exc:
        orders_mod.validate_order_payload(_order_payload([item]))
    assert exc.value.code == "invalid_options" or "옵션 추가 금액" in exc.value.message


# ---------------------------------------------------------------------------
# 3. API · /admin · 텔레그램
# ---------------------------------------------------------------------------

def test_api_order_with_options_includes_extra_in_subtotal_and_min_order(client, tmp_store, stub_dk):
    # 기본 90,000동 + 옵션 20,000동 = 110,000동 → 최소주문 100,000동 충족
    resp = client.post("/api/orders", json=_order_payload([{
        "id": "201",
        "name": "감기 조제약 (성인)",
        "price_vnd": 90000,
        "qty": 1,
        "selected_options": [
            {"group": "약물 알러지 유무 체크", "type": "single", "options": [{"name": "약물 알러지 없음", "extra_vnd": 0}]},
            {"group": "증상 및 약 추가", "type": "multi", "options": [
                {"name": "열(sốt)", "extra_vnd": 0},
                {"name": "항생제 추가함", "extra_vnd": 20000},
            ]},
        ],
        "unit_price_vnd": 110000,
        "options_text": "약물 알러지 유무 체크: 약물 알러지 없음 / 증상 및 약 추가: 열(sốt), 항생제 추가함 (+20,000동)",
    }]))
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["subtotal_vnd"] == 110000
    assert order["total_vnd"] == 110000
    item = order["items"][0]
    assert item["options_extra_vnd"] == 20000
    assert item["unit_price_vnd"] == 110000
    assert item["line_total_vnd"] == 110000
    assert item["selected_options"][1]["options"][1]["name"] == "항생제 추가함"
    assert item["selected_options"][1]["options"][1]["extra_vnd"] == 20000
    assert "항생제 추가함" in item["options_text"]

    # 같은 상품을 옵션 없이(기본가만) 주문하면 90,000동 → 최소주문 미달로 거절
    below = client.post("/api/orders", json=_order_payload([{
        "id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "qty": 1,
    }]))
    assert below.status_code == 400
    assert below.json()["code"] == "min_order"


def test_admin_order_list_exposes_selected_options_for_owner_card(client, tmp_store, stub_dk):
    login = client.post("/api/admin/login", json={"password": "woori7537"})
    assert login.status_code == 200
    resp = client.post("/api/orders", json=_order_payload([{
        "id": "818592", "name": "감기약 (L1)", "price_vnd": 350000, "qty": 1,
        "selected_options": SELECTED_OPTIONS,
    }]))
    assert resp.status_code == 201, resp.text
    order_id = resp.json()["order_id"]

    listed = client.get("/api/admin/orders").json()["orders"]
    order = next(o for o in listed if o["order_id"] == order_id)
    item = order["items"][0]
    assert item["selected_options"][1]["options"] == [
        {"id": "962542", "name": "열(sốt)", "extra_vnd": 0},
        {"id": "994609", "name": "두통(đau đầu)", "extra_vnd": 0},
    ]
    assert "항생제 추가함 (+200,000동)" in item["options_text"]
    assert item["unit_price_vnd"] == 550000
    assert order["subtotal_vnd"] == 550000


def test_telegram_new_order_message_shows_symptoms_and_extra_meds():
    order = {
        "order_id": "WR-20261221-001",
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I",
        "payment_label": "계좌이체",
        "delivery_fee_vnd": 0,
        "total_vnd": 550000,
        "note": "",
        "created_at": "2026-12-21T10:00:00+07:00",
        "items": [{
            "id": "818592", "name": "감기약 (L1)", "price_vnd": 350000, "qty": 1,
            "unit_price_vnd": 550000, "options_extra_vnd": 200000, "line_total_vnd": 550000,
            "selected_options": SELECTED_OPTIONS,
        }],
    }
    message = notifications.new_order_message(order)
    assert "감기약 (L1) ×1 (550,000동)" in message
    assert "(기본 350,000동 + 옵션 200,000동)" in message
    assert "· 약물 알러지 유무 체크: 약물 알러지 없음" in message
    assert "· 증상 및 약 추가: 열(sốt), 두통(đau đầu)" in message
    assert "· 항생제 추가 체크: 항생제 추가함 (+200,000동)" in message
    assert "합계: 550,000동" in message


def test_telegram_message_keeps_legacy_option_note_format():
    order = {
        "order_id": "WR-20261221-002", "customer_name": "홍길동", "phone": "090 123 4567",
        "address": "푸미흥", "payment_label": "만나서 현금결제", "delivery_fee_vnd": 0,
        "total_vnd": 90000, "note": "", "created_at": "2026-12-21T10:00:00+07:00",
        "items": [{"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "qty": 1,
                   "line_total_vnd": 90000, "option_note": "약물 알러지 없음"}],
    }
    message = notifications.new_order_message(order)
    assert "감기 조제약 (성인) [약물 알러지 없음] ×1 (90,000동)" in message


# ---------------------------------------------------------------------------
# 4. /api/product/{id} · /chat · /admin HTML
# ---------------------------------------------------------------------------

def test_api_product_returns_options_for_chat_modal(client, stub_dk):
    resp = client.get("/api/product/201")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    product = data["product"]
    assert product["id"] == "201"
    assert product["price_vnd"] == 90000
    assert product["has_options"] is True
    groups = product["options"]
    assert [g["type_code"] for g in groups] == ["single", "multi"]
    assert groups[1]["options"][2] == {"id": "203", "name": "항생제 추가함", "extra_vnd": 200000}
    assert stub_dk.calls[-1][0] == "get_product_detail"


def test_api_product_handles_missing_and_bad_id(client, stub_dk):
    missing = client.get("/api/product/999")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"
    bad = client.get("/api/product/abc")
    assert bad.status_code == 400
    assert bad.json()["code"] == "bad_product_id"


def test_api_product_reports_deliveryk_error(client, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = client.get("/api/product/201")
    assert resp.status_code == 502
    assert resp.json()["code"] == "deliveryk_error"


def test_chat_page_has_option_modal_and_option_order_fields(client):
    html = client.get("/chat").text
    # 옵션 선택 시트(증상 체크 · 추가 약 · 추가 금액 합산)
    assert 'id="optionModal"' in html
    assert 'id="optBody"' in html and 'id="optAdd"' in html and "optSumTotal" in html and "optSumExtra" in html
    assert "복수 선택" in html and "택1" in html
    # 단일 선택(택1) 배지는 빨간 글씨 '필수', '증상' 복수 선택 그룹은 빨간 '1개 이상 체크 필수',
    # 그 외 복수 선택은 초록 '복수 선택' 유지(서버·배달K 원본 그룹 타입 '택1' 데이터는 그대로 유지)
    assert 'group.type === "single" ? "필수" : (group.required ? "1개 이상 체크 필수" : "복수 선택")' in html
    assert ".opt-badge.single { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; font-weight: 700; }" in html
    assert ".opt-badge.req { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; font-weight: 700; }" in html
    # 필수 검증: 단일 선택(택1) + 그룹명에 '증상'이 든 복수 선택 그룹만(증상 외 복수 선택은 제외)
    assert 'const multiRequired = type === "multi" && compactName.includes("증상");' in html
    assert '"약추가"' not in html.split("function normalizeOptionGroups")[1].split("function optionsTextFromGroups")[0]
    assert ".opt-group.missing { border-color: #dc2626; box-shadow: 0 0 0 2px rgba(220,38,38,.18); }" in html
    assert "function missingRequiredGroupIndexes(picker)" in html
    assert "if (!group.required) continue;" in html
    assert 'group.type === "single" && picker.single[gIdx] < 0' in html
    assert 'group.type === "multi" && picker.multi[gIdx].size === 0' in html
    assert "box.classList.add(\"missing\")" in html and "groupBox.classList.remove(\"missing\")" in html
    assert "firstBox.scrollIntoView({ behavior: \"smooth\", block: \"center\" })" in html
    assert "quotedWithObjectParticle(firstGroup.name) + \" 선택해 주세요.\"" in html
    assert '"‘" + firstGroup.name + "’ 항목을 1개 이상 선택해 주세요."' in html
    assert '"필수 옵션을 모두 선택해 주세요. ("' in html
    # 복수 선택(증상 및 약 추가·필요 시 체크)은 체크박스 다중 선택 유지
    assert "picker.multi[gIdx].add(oIdx)" in html
    assert "openOptionPicker" in html and "/api/product/" in html
    assert "selected_options" in html and "options_text" in html and "unit_price_vnd" in html
    assert "options_extra_vnd" in html and "증상·추가 약 선택" in html
    # 첫 인사 안내 문구 교체 후에도 옵션 선택 모달의 증상 체크 안내는 유지
    assert "증상 체크와 추가 약을 선택해 주세요" in html
    assert "증상과 추가 약을 체크하실 수 있어요" not in html
    # 결제수단은 계좌이체·만나서 현금결제 2종만 안내
    assert "만나서 현금결제" in html
    assert "배달 시 결제" not in html


def test_admin_page_renders_selected_options_and_unit_price_breakdown(client):
    html = client.get("/admin").text
    assert "selected_options" in html
    assert "opt-line" in html and "opt-note" in html
    assert "price-break" in html
    assert "기본 \" + fmtVnd(it.price_vnd) + \" + 옵션 \"" in html
    assert "배달 시 결제" not in html


def test_shop_policy_payment_methods_only_two_types():
    info = shop_policy.apply_shop_policy({"delivery": {}})
    policy = info["order_policy"]
    assert "계좌이체" in policy["payment_policy"] and "만나서 현금결제" in policy["payment_policy"]
    assert "배달 시 결제" not in policy["payment_policy"]
    assert "배달 시 결제" not in policy["note"]


# ---------------------------------------------------------------------------
# 5. AI 상담 — 조제약 카드 · 옵션 안내 · 긴 도구 결과에서도 카드 수집
# ---------------------------------------------------------------------------

def test_to_card_keeps_structured_options():
    card = ai_chat.to_card({
        "id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "status": "판매중",
        "orderable_now": True, "has_options": True,
        "options_summary": "약물 알러지 유무 체크(택1): ...",
        "options": [{"id": "10", "name": "약물 알러지 유무 체크", "type": "택1", "type_code": "single",
                     "options": [{"id": "101", "name": "약물 알러지 없음", "extra_vnd": 0}]}],
    })
    assert card["options"][0]["type_code"] == "single"
    assert card["options"][0]["options"][0]["name"] == "약물 알러지 없음"


def test_system_prompt_guides_syndrome_option_check_and_payment_types():
    prompt = ai_chat.build_system_prompt()
    assert "상품 카드의 [담기]를 누르면 증상과 추가 약을 체크하실 수 있어요" in prompt
    assert "증상별 조제약" in prompt
    assert "계좌이체" in prompt and "만나서 현금결제" in prompt
    assert "배달 시 결제" not in prompt


def test_category_items_tool_results_and_cards_include_options(client, monkeypatch, stub_dk):
    from test_chat_api import FakeAnthropic, FakeResponse, TextBlock, ToolUseBlock

    fake = FakeAnthropic([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("감기 조제약 (성인)이 있어요. 상품 카드의 [담기]를 누르면 증상과 추가 약을 체크하실 수 있어요.")]),
    ])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
    server.chat_service.reset_client()
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "조제약 있어요?"}]}).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["201"]
    card = data["products"][0]
    assert card["has_options"] is True
    assert card["options"][0]["type_code"] == "single"
    assert card["options"][1]["options"][2]["extra_vnd"] == 200000


def test_long_tool_result_is_truncated_for_model_but_cards_still_collected(monkeypatch):
    from test_chat_api import FakeAnthropic, FakeResponse, TextBlock, ToolUseBlock

    big_item = {
        "id": "818592", "name": "감기약 1일 2회 아침/저녁 3일분 (L1)", "price_vnd": 350000,
        "status": "판매중", "orderable_now": True, "has_options": True,
        "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음",
        "options": [{"id": "355178", "name": "약물 알러지 유무 체크", "type": "택1", "type_code": "single",
                     "options": [{"id": "1458581", "name": "약물 알러지 없음", "extra_vnd": 0}]}],
        "pad": "가" * 500,
    }
    payload = json.dumps({"items": [big_item], "returned": 1}, ensure_ascii=False, indent=2)

    def big_tool(category_name=None):
        return payload

    chat = ai_chat.PharmacyChat({"get_category_items": big_tool})
    fake = FakeAnthropic([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("감기약 1일 2회 아침/저녁 3일분 (L1)을 추천해요.")]),
    ])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
    monkeypatch.setattr(ai_chat, "MAX_TOOL_RESULT_CHARS", 120)

    result = chat.chat([{"role": "user", "content": "조제약 있어요?"}])
    assert result["ok"] is True
    assert [c["id"] for c in result["products"]] == ["818592"]
    assert result["products"][0]["options"][0]["type_code"] == "single"
    # 모델에게 넘어간 tool_result 는 잘려 있어도 안내 문구가 붙는다
    tool_result = fake.messages.calls[1]["messages"][2]["content"][0]["content"]
    assert "결과가 길어 일부만 표시했습니다" in tool_result


def test_cart_context_includes_selected_options_and_unit_price():
    text = ai_chat._cart_context([{
        "id": "818592", "name": "감기약 (L1)", "qty": 1, "price_vnd": 350000,
        "unit_price_vnd": 550000,
        "options_text": "약물 알러지 유무 체크: 약물 알러지 없음 / 항생제 추가 체크: 항생제 추가함 (+200,000동)",
    }])
    assert "감기약 (L1) [약물 알러지 유무 체크: 약물 알러지 없음" in text
    assert "×1 (550,000동)" in text
    assert "장바구니 상품 합계: 550,000동" in text
