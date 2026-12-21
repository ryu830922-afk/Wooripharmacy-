# -*- coding: utf-8 -*-
"""상품 카드 매칭 회귀 — 조제약의 '1일 N회 N일분' 복용 토막만 겹쳐 다른 질환 약이 붙지 않게.

제보: "목 칼칼하고 목이 아파요" 상담에서 AI가 `감기약 1일 2회 아침/저녁 3일분 (L1)`만 추천했는데
아래 상품 카드에 `눈다래끼약 1일 2회 3일분 (L17)` 카드가 함께 붙었다.
`get_category_items("증상별 조제약")` 후보 24개가 모두 `1일·2회·3일분` 같은 복용·단위 토막을
공유해서, 토막 매칭(2번 규칙)이 약 이름이 전혀 없는 다른 조제약까지 카드로 붙인 것이 원인이다.
"""

from __future__ import annotations

import ai_chat
import server

COMPOUNDED_CATEGORY = "증상별15세이상성인조제약(전문의약품)"


def _compounded(pid: str, name: str, price: int = 300000) -> dict:
    return {
        "id": pid,
        "name": name,
        "price_vnd": price,
        "price_text": f"{price:,}동",
        "status": "판매중",
        "in_stock": True,
        "is_sold_out": False,
        "orderable_now": True,
        "stock": None,
        "stock_tracked": False,
        "category_id": "52616",
        "category_name": COMPOUNDED_CATEGORY,
        "has_options": True,
        "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음",
    }


COMPOUNDED_PRODUCTS = [
    _compounded("1001", "감기약 1일 2회 아침/저녁 3일분 (L1)", 350000),
    _compounded("1017", "눈다래끼약 1일 2회 3일분 (L17)", 300000),
    _compounded("1009", "장염약 1일 3회/2일분 (증상체크필수)(L9)", 270000),
    _compounded("1008", "위경련/복통/소화불량 1일 3회 2일 (L8)", 270000),
    _compounded("1012", "결막염약 1일 3회 3일분 (L12)", 280000),
    _compounded("1014", "방광염약 1일 2회 3일분 (L14)", 300000),
]

COMPOUNDED_REQUEST = "증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요."


def test_dosage_only_tokens_are_recognized():
    for token in ("1일", "2회", "3회", "1일분", "2일분", "3일분", "아침", "저녁", "1일3회"):
        assert ai_chat._is_dosage_token(token) is True, token
    for token in ("감기약", "눈다래끼약", "장염약", "타이레놀", "타이레놀500mg"):
        assert ai_chat._is_dosage_token(token) is False, token


def test_cold_compounded_reply_does_not_pull_eye_stye_compounded_card():
    reply = (
        "목이 칼칼하고 아프시군요. 말씀하신 증상에는 감기약 1일 2회 아침/저녁 3일분 (L1) 조제약을 추천드려요. "
        "상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상과 추가 약을 체크하실 수 있어요."
    )
    cards = ai_chat.select_product_cards(COMPOUNDED_PRODUCTS, reply, user_message=COMPOUNDED_REQUEST)
    ids = [c["id"] for c in cards]
    assert ids == ["1001"], ids
    assert all("눈다래끼약" not in c["name"] for c in cards)


def test_eye_stye_reply_only_returns_eye_stye_card():
    reply = (
        "눈에 다래끼가 생겼군요. 눈다래끼약 1일 2회 3일분 (L17) 조제약을 추천드려요. "
        "상품 카드의 [담기 · 옵션 선택]을 눌러 주세요."
    )
    cards = ai_chat.select_product_cards(COMPOUNDED_PRODUCTS, reply, user_message=COMPOUNDED_REQUEST)
    ids = [c["id"] for c in cards]
    assert ids == ["1017"], ids
    assert all("감기약" not in c["name"] for c in cards)


def test_shared_dosage_tokens_alone_never_match_other_compounded_names():
    # '1일 3회' '2일분' '3일분' 같은 복용 토막이 본문에 다 있어도, 약 이름이 없는 상품은 토막 매칭으로 붙지 않는다.
    # (본문 '장염약'만 추천 → 장염약 카드만, 같은 '1일'·'3회'를 공유하는 감기약·눈다래끼약·결막염약은 빠진다)
    reply = (
        "설사 증상에는 장염약 1일 3회/2일분 (증상체크필수)(L9) 조제약을 추천해요. "
        "1일 3회 식후 복용이고 3일분이에요."
    )
    cards = ai_chat.select_product_cards(COMPOUNDED_PRODUCTS, reply, user_message=COMPOUNDED_REQUEST)
    ids = [c["id"] for c in cards]
    assert ids == ["1009"], ids

    # 약 이름 없이 복용법 문구만 적힌 답변 — 복용 토막(1일·2회·3일분·아침·저녁)만으로는 어떤 조제약도 매칭되지 않는다.
    for product in COMPOUNDED_PRODUCTS:
        info_tokens = ai_chat._name_tokens(product["name"])
        assert any(not ai_chat._is_dosage_token(t) for t in info_tokens), product["name"]
        name_tokens_hit = [
            t for t in info_tokens
            if not ai_chat._is_dosage_token(t) and t in ai_chat._norm("1일 2회 3회 3일분 2일분 1일분 아침 저녁")
        ]
        assert name_tokens_hit == [], (product["name"], name_tokens_hit)


def test_dosage_tokens_are_not_used_as_lead_hit():
    # 상품명 첫 토막이 '1일' 같은 복용 토막인 경우 브랜드(lead) 매칭으로 끌려오지 않는다.
    products = [
        _compounded("2001", "1일 2회 3일분 (L99)", 200000),
        _compounded("1001", "감기약 1일 2회 아침/저녁 3일분 (L1)", 350000),
    ]
    reply = "감기약 1일 2회 아침/저녁 3일분 (L1) 조제약을 추천해요."
    cards = ai_chat.select_product_cards(products, reply, user_message=COMPOUNDED_REQUEST)
    assert [c["id"] for c in cards] == ["1001"]


def test_general_medicine_matching_still_works_with_lead_or_name_token():
    # 복용 토막 규칙이 일반의약품 매칭(브랜드 일치·토막 매칭)을 막지 않는다.
    products = [
        {"id": "101", "name": "타이레놀 500mg(진통해열제)", "price_vnd": 90000, "status": "판매중", "in_stock": True, "stock": 20},
        {"id": "602", "name": "타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!", "price_vnd": 80000, "status": "판매중", "in_stock": True, "stock": 9},
        {"id": "607", "name": "게보린정(두통,생리통,치통효과)", "price_vnd": 105000, "status": "판매중", "in_stock": True, "stock": 12},
    ]
    cards = ai_chat.select_product_cards(products, "두통에는 **타이레놀 500mg**과 게보린정을 추천해요.")
    assert {c["id"] for c in cards} == {"101", "607"}
    cards = ai_chat.select_product_cards(products, "두통에는 타이레놀, 게보린정을 추천해요.")
    assert {c["id"] for c in cards} == {"101", "607"}


def _live_style_compounded(pid: str, name: str, price: int) -> dict:
    return {
        "id": pid,
        "name": name,
        "price_vnd": price,
        "price_text": f"{price:,}동",
        "status": "판매중",
        "in_stock": True,
        "is_sold_out": False,
        "orderable_now": True,
        "stock": None,
        "stock_tracked": False,
        "category_id": "52616",
        "category_name": COMPOUNDED_CATEGORY,
        "has_options": True,
        "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음",
    }


def test_chat_api_compounded_turn_does_not_attach_eye_stye_card(client, stub_dk, monkeypatch):
    """제보 재현: '목 칼칼하고 목이 아파요' 조제약 추천 턴에서 감기약(L1)만 추천 → 카드도 감기약만."""
    from test_chat_api import FakeAnthropic, FakeResponse, TextBlock, ToolUseBlock

    stub_dk.extra_compounded_products.extend([
        _live_style_compounded("204", "감기약 1일 2회 아침/저녁 3일분 (L1)", 350000),
        _live_style_compounded("205", "눈다래끼약 1일 2회 3일분 (L17)", 300000),
    ])
    fake = FakeAnthropic([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "목이 칼칼하고 아프시군요. 감기약 1일 2회 아침/저녁 3일분 (L1) 조제약을 추천드려요. "
            "상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상과 추가 약을 체크하실 수 있어요."
        )]),
    ])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
    server.chat_service.reset_client()

    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": COMPOUNDED_REQUEST}]}).json()
    assert data["ok"] is True
    assert "get_category_items" in data["tools_used"]
    ids = [c["id"] for c in data["products"]]
    assert "204" in ids, ids
    assert "205" not in ids, ids
    assert all("눈다래끼약" not in c["name"] for c in data["products"])
    assert all(c["has_options"] is True for c in data["products"] if c["id"] == "204")
