# -*- coding: utf-8 -*-
"""혓바늘·구내염 / 잇몸 출혈·잇몸 염증 추천 규칙 — 구내염 코너 \"잇몸질환보조제/ 구내염약\".

- 혓바늘·구내염·입안 염증·입병·설염·구순염 → 페리톡겔 + 구내염겔 + 구내염약 이바내정
  (search_menu(\"구내염\") 결과에는 페리톡겔이 없으므로 카테고리/페리톡 검색으로 보장)
- 잇몸 출혈·잇몸 염증·치은염·치주염 → 히아로겔 + 덴트큐 + 인사돌정 (+ 판매중이면 이가탄)
  · '텐트큐'는 배달K 실제 등록명 '덴트큐'
  · '이가탄 1박스 60정'은 현재 판매중지(주문 불가) → 카드·추천 제외, 판매중지 안내
- 두 규칙은 서로 섞지 않는다.
(실제 배달K 공개 API 확인: 2026-12-22, shop 7537, 카테고리 \"잇몸질환보조제/ 구내염약\" id 52596, 10종)
"""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, _user_msg, install_fake  # noqa: F401


MOUTH_ULCER_IDS = ["3813795", "2472726", "2149186"]  # 페리톡겔 · 구내염겔 · 구내염약 이바내정
GUM_IN_STOCK_IDS = ["4496012", "2258053", "2149189"]  # 히아로겔 · 덴트큐 · 인사돌정
IGATAN_ID = "2149193"


def _mouth_reply_without_peritogel() -> str:
    return (
        "혓바늘은 입안 염증이라 구내염 코너의 약을 추천드려요.\n"
        "- 구내염겔 Gel Urgo Mouth Ulcers 6ml (유통기한 2028-03-31): 아픈 부위에 보호막을 만들어 주는 겔\n"
        "- 구내염약 이바내정 1박스 20정: 먹는 약, 1일 1회 1회 2정\n"
        "혓바늘이 1~2주 넘게 낫지 않거나 통증이 심하면 약사 확인 후 구매하시거나 병원 진료를 받아 보세요."
    )


def _gum_reply() -> str:
    return (
        "잇몸 출혈·염증에는 아래 약을 함께 추천드려요.\n"
        "- 히아로겔 15g: 치은염·잇몸출혈, 양치 후 1일 3~4회\n"
        "- 덴트큐 1박스 10캡슐: 치은염·치주염 보조치료, 성인 1일 3회 1회 1캡슐\n"
        "- 인사돌정  100정(1박스) 박스 손상있음 구매시 참고해주세요 (유통기한 2029-02-23): 잇몸질환 보조제\n"
        "이가탄 1박스 60정은 지금 판매중지라 주문이 어려워요."
    )


# ---------------------------------------------------------------------------
# 1) 문의 감지 — 혓바늘·구내염 vs 잇몸 출혈·염증 (서로 겹치지 않게)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "혓바늘 났어요",
        "구내염 약 추천해주세요",
        "입안 염증 있는데 뭐 발라요?",
        "입안이 헐었어요",
        "입병 났어요",
        "설염이에요",
        "구순염인데 약 추천해줘",
    ],
)
def test_is_mouth_ulcer_query_true(text):
    assert ai_chat.is_mouth_ulcer_query(text) is True
    assert ai_chat.is_gum_disease_query(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "잇몸에서 피가 나요",
        "잇몸 출혈",
        "잇몸 염증 약 추천해주세요",
        "잇몸이 붓고 아파요",
        "치은염",
        "치주염 약 추천해줘",
        "감기약 추천해줘",
        "입안이 건조해요",
        "",
    ],
)
def test_is_mouth_ulcer_query_false(text):
    assert ai_chat.is_mouth_ulcer_query(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "잇몸에서 피가 나요",
        "잇몸 출혈 있는데 약 있어요?",
        "잇몸 염증 약 추천해주세요",
        "잇몸이 붓고 아파요",
        "잇몸 피 나요",
        "치은염 약",
        "치주염 추천해줘",
        "이가탄 있어요?",
    ],
)
def test_is_gum_disease_query_true(text):
    assert ai_chat.is_gum_disease_query(text) is True


def test_gum_disease_turn_followup_uses_context():
    assert ai_chat.gum_disease_turn("약 추천해줘", "잇몸에서 피가 나요") is True
    # 조제약 요청 턴은 기존 조제약 흐름을 따른다
    assert ai_chat.gum_disease_turn("조제약 원해요", "잇몸에서 피가 나요") is False
    # 혓바늘 문맥은 잇몸 규칙이 아니다
    assert ai_chat.gum_disease_turn("약 추천해줘", "혓바늘 났어요") is False


# ---------------------------------------------------------------------------
# 2) 정적 프롬프트 · 동적 힌트
# ---------------------------------------------------------------------------

def test_static_prompt_has_mouth_ulcer_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 혓바늘 · 구내염 · 입안 염증 규칙 (페리톡겔 · 구내염겔 · 구내염약 이바내정)" in prompt
    assert 'get_category_items(category_name="잇몸질환보조제/ 구내염약")' in prompt
    assert "페리톡겔 (유통기한 2027-10-22)" in prompt
    assert "구내염겔 Gel Urgo Mouth Ulcers 6ml (유통기한 2028-03-31)" in prompt
    assert "구내염약 이바내정 1박스 20정" in prompt
    assert "페리톡겔은 나오지 않으므로" in prompt


def test_static_prompt_has_gum_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 잇몸 출혈 · 잇몸 염증 규칙 (히아로겔 · 덴트큐 · 인사돌정 · 이가탄)" in prompt
    assert "히아로겔 15g" in prompt
    assert "덴트큐 1박스 10캡슐" in prompt
    assert "인사돌정  100정(1박스) 박스 손상있음 구매시 참고해주세요 (유통기한 2029-02-23)" in prompt
    assert "이가탄 1박스 60정" in prompt
    assert "판매중지" in prompt
    assert "텐트큐" in prompt


def test_dynamic_hint_separates_mouth_ulcer_and_gum():
    mouth_prompt = ai_chat.build_system_prompt(user_message="혓바늘 났어요")
    assert ai_chat.MOUTH_ULCER_TURN_HINT in mouth_prompt
    assert ai_chat.GUM_DISEASE_TURN_HINT not in mouth_prompt
    assert "페리톡겔 (유통기한 2027-10-22)" in mouth_prompt
    assert "구내염겔 Gel Urgo Mouth Ulcers 6ml (유통기한 2028-03-31)" in mouth_prompt

    gum_prompt = ai_chat.build_system_prompt(user_message="잇몸에서 피가 나요")
    assert ai_chat.GUM_DISEASE_TURN_HINT in gum_prompt
    assert ai_chat.MOUTH_ULCER_TURN_HINT not in gum_prompt
    assert "히아로겔 15g" in gum_prompt
    assert "덴트큐 1박스 10캡슐" in gum_prompt
    assert "인사돌정  100정(1박스) 박스 손상있음 구매시 참고해주세요 (유통기한 2029-02-23)" in gum_prompt
    assert "이가탄 1박스 60정" in gum_prompt

    other_prompt = ai_chat.build_system_prompt(user_message="두통이 있어요")
    assert ai_chat.MOUTH_ULCER_TURN_HINT not in other_prompt
    assert ai_chat.GUM_DISEASE_TURN_HINT not in other_prompt


# ---------------------------------------------------------------------------
# 3) recovery_categories_for_turn · 미보유 가드
# ---------------------------------------------------------------------------

def test_recovery_categories_for_mouth_ulcer_and_gum():
    assert ai_chat.recovery_categories_for_turn("혓바늘 났어요") == [ai_chat.MOUTH_ULCER_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("구내염 약 추천해주세요") == [ai_chat.MOUTH_ULCER_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("잇몸에서 피가 나요") == [ai_chat.GUM_DISEASE_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("잇몸 염증 약 추천해주세요") == [ai_chat.GUM_DISEASE_CATEGORY_NAME]
    # 조제약 요청 턴은 증상별 조제약을 보강한다
    assert ai_chat.recovery_categories_for_turn("구내염 약 추천해주세요", is_compounded=True) == ["증상별 조제약"]
    assert ai_chat.recovery_categories_for_turn("잇몸에서 피가 나요", is_compounded=True) == ["증상별 조제약"]


def test_unavailable_specific_product_guard_not_triggered_for_symptoms(stub_dk):
    for text in (
        "혓바늘 났어요",
        "구내염 약 추천해주세요",
        "입안 염증 있는데 뭐 발라요?",
        "입안이 헐었어요",
        "잇몸에서 피가 나요",
        "잇몸 염증 약 추천해주세요",
        "치은염 약 있어요?",
    ):
        assert ai_chat.is_unavailable_specific_product_request(text, [], ["search_menu"]) is False, text

    by_name = {p["name"]: p for p in stub_dk.mouth_ulcer_products}
    peritogel = by_name["페리톡겔 (유통기한 2027-10-22)"]
    dentcue = by_name["덴트큐 1박스 10캡슐"]
    assert ai_chat.is_unavailable_specific_product_request("페리톡 있나요?", [peritogel], ["search_menu"]) is False
    # 손님 표기 '텐트큐' → 실제 등록명 '덴트큐'를 보유 중이면 미보유로 보지 않는다
    assert ai_chat.is_unavailable_specific_product_request("텐트큐 있나요?", [dentcue], ["search_menu"]) is False


# ---------------------------------------------------------------------------
# 4) select_product_cards — 카드 보장 · 서로 섞지 않음 · 판매중지 제외
# ---------------------------------------------------------------------------

def test_select_cards_mouth_ulcer_includes_peritogel_even_if_reply_omits_it(stub_dk):
    cards = ai_chat.select_product_cards(
        list(stub_dk.mouth_ulcer_products),
        _mouth_reply_without_peritogel(),
        user_message="혓바늘 났어요",
        symptom_context="혓바늘 났어요",
    )
    assert [c["id"] for c in cards] == MOUTH_ULCER_IDS, cards
    assert all(c["available"] is True for c in cards)
    assert "히아로겔" not in " ".join(c["name"] for c in cards)
    assert "덴트큐" not in " ".join(c["name"] for c in cards)


def test_select_cards_gum_excludes_paused_igatan_and_keeps_three_in_stock(stub_dk):
    cards = ai_chat.select_product_cards(
        list(stub_dk.mouth_ulcer_products),
        _gum_reply(),
        user_message="잇몸에서 피가 나요",
        symptom_context="잇몸에서 피가 나요",
    )
    assert [c["id"] for c in cards] == GUM_IN_STOCK_IDS, cards
    assert all(c["available"] is True for c in cards)
    names = " ".join(c["name"] for c in cards)
    assert "이가탄" not in names
    assert "페리톡" not in names and "구내염겔" not in names and "이바내정" not in names


def test_select_cards_gum_includes_igatan_when_it_is_on_sale(stub_dk):
    items = [dict(p) for p in stub_dk.mouth_ulcer_products]
    for item in items:
        if item["id"] == IGATAN_ID:
            item.update(status="판매중", in_stock=True, orderable_now=True, stock=3)
    reply = _gum_reply().replace("판매중지라 주문이 어려워요", "함께 추천해요")
    cards = ai_chat.select_product_cards(
        items,
        reply,
        user_message="잇몸 염증 약 추천해주세요",
        symptom_context="잇몸 염증 약 추천해주세요",
    )
    assert [c["id"] for c in cards] == GUM_IN_STOCK_IDS + [IGATAN_ID], cards


def test_mouth_ulcer_and_gum_rules_do_not_mix(stub_dk):
    mixed_reply = (
        "페리톡겔 (유통기한 2027-10-22), 구내염겔 Gel Urgo Mouth Ulcers 6ml (유통기한 2028-03-31), "
        "구내염약 이바내정 1박스 20정, 히아로겔 15g, 덴트큐 1박스 10캡슐, "
        "인사돌정  100정(1박스) 박스 손상있음 구매시 참고해주세요 (유통기한 2029-02-23)"
    )
    mouth_cards = ai_chat.select_product_cards(
        list(stub_dk.mouth_ulcer_products), mixed_reply,
        user_message="구내염 약 추천해주세요", symptom_context="구내염 약 추천해주세요",
    )
    assert [c["id"] for c in mouth_cards] == MOUTH_ULCER_IDS
    gum_cards = ai_chat.select_product_cards(
        list(stub_dk.mouth_ulcer_products), mixed_reply,
        user_message="잇몸 염증 약 추천해주세요", symptom_context="잇몸 염증 약 추천해주세요",
    )
    assert [c["id"] for c in gum_cards] == GUM_IN_STOCK_IDS


# ---------------------------------------------------------------------------
# 5) /api/chat 멀티턴 — 모델이 페리톡겔/일부 상품을 누락해도 카드 보장
# ---------------------------------------------------------------------------

def test_chat_mouth_ulcer_guarantees_peritogel_when_model_only_searched_mouth_ulcer(client, install_fake, stub_dk):
    fake = install_fake([
        # 실제 캡처처럼 모델이 search_menu('구내염')만 조회 → 구내염겔·이바내정만 나오는 상황
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "구내염"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(_mouth_reply_without_peritogel())]),
    ])
    data = client.post("/api/chat", json=_user_msg("혓바늘 났어요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == MOUTH_ULCER_IDS, data["products"]
    assert all(c["available"] is True for c in data["products"])
    system = fake.messages.calls[0]["system"]
    assert ai_chat.MOUTH_ULCER_TURN_HINT in system
    assert ai_chat.GUM_DISEASE_TURN_HINT not in system
    # 페리톡겔을 보강 조회했다 (search_menu('페리톡') 또는 카테고리 조회)
    calls = [(c[0], c[1]) for c in stub_dk.calls]
    assert (
        ("get_category_items", ("잇몸질환보조제/ 구내염약",)) in calls
        or any(c[0] == "search_products" and c[1] and c[1][0] == "페리톡" for c in calls)
    )


def test_chat_mouth_ulcer_category_query_returns_three_cards(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "잇몸질환보조제/ 구내염약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "구내염에는 페리톡겔 (유통기한 2027-10-22), 구내염겔 Gel Urgo Mouth Ulcers 6ml (유통기한 2028-03-31), "
            "구내염약 이바내정 1박스 20정을 함께 추천드려요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("구내염 약 추천해주세요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == MOUTH_ULCER_IDS, data["products"]
    assert "구내염약 이바내정" in data["reply"]


def test_chat_mouth_ulcer_recovery_fetches_category_without_model_tool(client, install_fake, stub_dk):
    install_fake([FakeResponse([TextBlock("구내염 코너의 약을 확인해 볼게요.")])])
    data = client.post("/api/chat", json=_user_msg("구내염 약 추천해주세요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == MOUTH_ULCER_IDS
    calls = [(c[0], c[1]) for c in stub_dk.calls]
    assert ("get_category_items", ("잇몸질환보조제/ 구내염약",)) in calls


def test_chat_gum_bleeding_guarantees_three_in_stock_cards(client, install_fake, stub_dk):
    fake = install_fake([
        # 모델이 히아로겔만 조회하고 나머지는 답변에만 적은 상황
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "히아로겔"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(_gum_reply())]),
    ])
    data = client.post("/api/chat", json=_user_msg("잇몸에서 피가 나요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == GUM_IN_STOCK_IDS, data["products"]
    assert all(c["available"] is True for c in data["products"])
    assert all("이가탄" not in c["name"] for c in data["products"])
    system = fake.messages.calls[0]["system"]
    assert ai_chat.GUM_DISEASE_TURN_HINT in system
    assert ai_chat.MOUTH_ULCER_TURN_HINT not in system
    calls = [(c[0], c[1]) for c in stub_dk.calls]
    assert (
        ("get_category_items", ("잇몸질환보조제/ 구내염약",)) in calls
        or any(c[0] == "search_products" and c[1] and c[1][0] == "덴트큐" for c in calls)
    )
    assert any(c[0] == "search_products" and c[1] and c[1][0] == "인사돌" for c in calls)


def test_chat_gum_inflammation_category_query_returns_three_cards(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "잇몸질환보조제/ 구내염약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(_gum_reply())]),
    ])
    data = client.post("/api/chat", json=_user_msg("잇몸 염증 약 추천해주세요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == GUM_IN_STOCK_IDS, data["products"]
    assert all("이가탄" not in c["name"] for c in data["products"])
