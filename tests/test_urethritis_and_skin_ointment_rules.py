# -*- coding: utf-8 -*-
"""요도 관련 문의 → 요도염 조제약(L22)만 · 방광염약(L14) 제외 + 피부 벗겨짐·따가움·진물·염증 → 에스로반 연고 우선."""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, install_fake  # noqa: F401


def _user_msg(text: str) -> dict:
    return {"messages": [{"role": "user", "content": text}]}


L14_PRODUCT = {
    "id": "818909",
    "name": "방광염약 1일 2회 5일분 (L14)",
    "price_vnd": 520000,
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": None,
    "stock_tracked": False,
    "category_id": "52616",
    "category_name": "증상별15세이상성인조제약(전문의약품)",
    "has_options": True,
    "options_summary": "약물 알러지 유무(택1): 약물 알러지 없음, 약물 알러지 있음",
}
L22_PRODUCT = {
    "id": "1575874",
    "name": "요도염 1일 2회 5일분(항생제포함) (L22)",
    "price_vnd": 600000,
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": None,
    "stock_tracked": False,
    "category_id": "52616",
    "category_name": "증상별15세이상성인조제약(전문의약품)",
    "has_options": True,
    "options_summary": "약물 알러지 유무(택1): 약물 알러지 없음, 약물 알러지 있음",
}
OTHER_COMPOUNDED = {
    "id": "818592",
    "name": "감기약 1일 2회 아침/저녁 3일분 (L1)",
    "price_vnd": 350000,
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": None,
    "stock_tracked": False,
    "category_id": "52616",
    "category_name": "증상별15세이상성인조제약(전문의약품)",
    "has_options": True,
    "options_summary": "약물 알러지 유무(택1): 약물 알러지 없음, 약물 알러지 있음",
}
ESROBAN_PRODUCT = {
    "id": "2149163",
    "name": "에스로반 연고 10g",
    "price_vnd": 90000,
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": 10,
    "stock_tracked": True,
    "category_id": "52598",
    "category_name": "약성분연고및크림/무좀약/비판텐제품",
    "has_options": False,
}
MADECASSOL_PRODUCT = {
    "id": "2149173",
    "name": "마데카솔연고 10g(항생제포함)",
    "price_vnd": 180000,
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": 8,
    "stock_tracked": True,
    "category_id": "52598",
    "category_name": "약성분연고및크림/무좀약/비판텐제품",
    "has_options": False,
}

URETHRITIS_RULE = (
    "요도 관련 증상·문의는 반드시 요도염 1일 2회 5일분(항생제포함) (L22)만 추천하고, "
    "방광염약 (L14)은 함께 추천하거나 언급하지 말 것"
)


# ---------------------------------------------------------------------------
# 1) 요도 관련 문의 판별 — 방광염·방광 미언급일 때만 L22 단독
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    ["요도", "요도염", "요도가 따가워요", "요도 통증", "요도염 약", "요도 가려움", "요도 분비물", "요도염 약 추천해주세요"],
)
def test_is_urethritis_only_query_true_for_urethra_only(text):
    assert ai_chat.is_urethra_related_query(text) is True
    assert ai_chat.is_urethritis_only_query(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "방광염", "방광염약 추천해줘", "방광이 불편해요",
        "요도염이랑 방광염", "요도가 따가워요 방광염도 있어요", "요도염 방광염 약",
        "두통이 있어요", "필요도 있어요", "",
    ],
)
def test_is_urethritis_only_query_false_for_cystitis_or_other(text):
    assert ai_chat.is_urethritis_only_query(text) is False


# ---------------------------------------------------------------------------
# 2) 피부·포피·표피·요도 피부 벗겨짐·따가움·진물·염증 → 에스로반 연고
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "포피 벗겨지고 따가워요 바를만한 연고 있나요?",
        "표피 벗겨지고 따가워요",
        "요도 피부 벗겨지고 따가워요",
        "피부 벗겨지고 따가워요",
        "피부가 벗겨지고 따끔해요",
        "포피가 까져서 따가워요",
        "피부에 진물 나요",
        "피부 염증에 바를 연고 있나요?",
        "피부에 진물이 나고 곪아요",
    ],
)
def test_is_skin_damage_ointment_query_true(text):
    assert ai_chat.is_skin_damage_ointment_query(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "요도가 따가워요", "요도염 약 추천해주세요", "목 따가워요", "피부 가려움", "피부염",
        "두통이 있어요", "타이레놀 있나요?", "",
    ],
)
def test_is_skin_damage_ointment_query_false_for_other(text):
    assert ai_chat.is_skin_damage_ointment_query(text) is False


def test_build_system_prompt_includes_urethritis_and_esroban_rules():
    static = ai_chat.build_system_prompt()
    assert URETHRITIS_RULE in static
    assert "## 요도 관련 증상 추천 규칙 (요도염 조제약 L22만 · 방광염약 L14 금지)" in static
    assert "## 피부 벗겨짐 · 따가움 · 진물 · 염증 · 포피/표피/요도 피부 연고 규칙 (에스로반 연고 우선)" in static
    assert "에스로반 연고 10g" in static

    urethra = ai_chat.build_system_prompt(user_message="요도가 따가워요")
    assert "## 이번 손님 메시지 — 요도 관련 증상 감지 (요도염 조제약 L22만 · 방광염약 L14 금지)" in urethra
    assert URETHRITIS_RULE in urethra
    assert "방광염약 1일 2회 5일분 (L14)" in urethra
    assert "에스로반" not in urethra.split("## 이번 손님 메시지 — 요도 관련 증상 감지")[1]

    # 방광염만 또는 둘 다 직접 말하면 요도 전용 동적 안내를 붙이지 않는다 (기존 동작 유지)
    assert "이번 손님 메시지 — 요도 관련 증상 감지" not in ai_chat.build_system_prompt(user_message="방광염")
    assert "이번 손님 메시지 — 요도 관련 증상 감지" not in ai_chat.build_system_prompt(user_message="요도염이랑 방광염")

    # 조제약 요청(버튼) 턴 — 앞선 증상 문맥이 요도면 L22 단독 조제약 안내
    follow = ai_chat.build_system_prompt(
        user_message="증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.",
        symptom_context="요도가 따가워요",
    )
    assert "## 이번 손님 메시지 — 요도 관련 조제약 추천 (요도염 L22만 · 방광염약 L14 금지)" in follow
    assert URETHRITIS_RULE in follow

    skin = ai_chat.build_system_prompt(user_message="포피 벗겨지고 따가워요 바를만한 연고 있나요?")
    assert "## 이번 손님 메시지 — 피부 벗겨짐·따가움·진물·염증 연고 문의 (에스로반 연고 우선)" in skin
    assert "에스로반 연고 10g" in skin
    assert "이번 손님 메시지 — 요도 관련 증상 감지" not in skin

    # 요도 피부 벗겨짐도 연고 규칙이 우선한다
    urethra_skin = ai_chat.build_system_prompt(user_message="요도 피부 벗겨지고 따가워요")
    assert "## 이번 손님 메시지 — 피부 벗겨짐·따가움·진물·염증 연고 문의 (에스로반 연고 우선)" in urethra_skin
    assert "이번 손님 메시지 — 요도 관련 증상 감지" not in urethra_skin


# ---------------------------------------------------------------------------
# 3) 오인 차단(미보유 안내) 방지 — 포피·표피·벗겨짐·따가움·진물·연고
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "message",
    [
        "포피 벗겨지고 따가워요 바를만한 연고 있나요?",
        "표피 벗겨지고 따가워요",
        "요도 피부 벗겨지고 따가워요",
        "피부에 진물 나요",
        "피부 염증에 바를 연고 있나요?",
        "요도가 따가워요",
        "요도염 약 추천해주세요",
    ],
)
def test_skin_and_urethra_questions_are_not_blocked_as_unavailable_product(message):
    assert ai_chat.is_symptom_or_condition_query(message) is True
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request(message, [MADECASSOL_PRODUCT], ["get_category_items", "search_menu"]) is False


def test_actual_product_availability_guard_still_works():
    assert ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", [], ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request("졸피뎀 있나요?", [], ["search_menu"]) is True


# ---------------------------------------------------------------------------
# 4) select_product_cards 결정론적 필터
# ---------------------------------------------------------------------------

def test_select_cards_urethra_only_drops_l14_and_keeps_only_l22():
    products = [L14_PRODUCT, L22_PRODUCT, OTHER_COMPOUNDED]
    reply = (
        "요도염에는 요도염 1일 2회 5일분(항생제포함) (L22)을 추천해요. "
        "정정: 방광염약 1일 2회 5일분 (L14)도 있습니다."
    )
    for msg in ("요도가 따가워요", "요도염 약 추천해주세요", "요도 통증", "요도 분비물"):
        cards = ai_chat.select_product_cards(products, reply, user_message=msg)
        assert [c["id"] for c in cards] == ["1575874"], (msg, cards)
        assert all("방광염" not in c["name"] for c in cards)


def test_select_cards_urethra_only_attaches_l22_even_if_reply_omits_name():
    products = [L14_PRODUCT, L22_PRODUCT, OTHER_COMPOUNDED]
    reply = "말씀하신 요도 증상에는 요도염 조제약을 추천해요. 상품 카드의 [담기 · 옵션 선택]을 눌러 주세요."
    cards = ai_chat.select_product_cards(products, reply, user_message="요도가 따가워요")
    assert [c["id"] for c in cards] == ["1575874"]


def test_select_cards_urethra_severe_button_turn_uses_symptom_context():
    products = [L14_PRODUCT, L22_PRODUCT, OTHER_COMPOUNDED]
    reply = "요도염이랑 방광염약 두 개 다 있어요: 요도염 1일 2회 5일분(항생제포함) (L22), 방광염약 1일 2회 5일분 (L14)"
    cards = ai_chat.select_product_cards(
        products,
        reply,
        user_message="증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.",
        is_compounded=True,
        symptom_context="요도가 따가워요",
    )
    assert [c["id"] for c in cards] == ["1575874"]


def test_select_cards_cystitis_only_or_both_keeps_existing_behavior():
    products = [L14_PRODUCT, L22_PRODUCT]
    both_reply = "요도염 1일 2회 5일분(항생제포함) (L22)과 방광염약 1일 2회 5일분 (L14)을 추천해요."
    both = ai_chat.select_product_cards(products, both_reply, user_message="요도염이랑 방광염", is_compounded=True)
    assert {c["id"] for c in both} == {"1575874", "818909"}

    cystitis = ai_chat.select_product_cards(
        products, "방광염약 1일 2회 5일분 (L14)을 추천해요.", user_message="방광염", is_compounded=True
    )
    assert [c["id"] for c in cystitis] == ["818909"]


def test_select_cards_skin_peeling_returns_only_esroban():
    products = [ESROBAN_PRODUCT, MADECASSOL_PRODUCT, L14_PRODUCT, L22_PRODUCT]
    reply = (
        "표피가 벗겨지고 따가울 때는 에스로반 연고 10g을 추천해요. "
        "마데카솔연고 10g(항생제포함)도 있고, 방광염약 1일 2회 5일분 (L14), 요도염 1일 2회 5일분(항생제포함) (L22)도 있어요."
    )
    for msg in ("표피 벗겨지고 따가워요", "포피 벗겨지고 따가워요 바를만한 연고 있나요?", "요도 피부 벗겨지고 따가워요", "피부에 진물 나요", "피부 염증에 바를 연고 있나요?"):
        cards = ai_chat.select_product_cards(products, reply, user_message=msg)
        assert [c["id"] for c in cards] == ["2149163"], (msg, cards)


def test_select_cards_skin_peeling_attaches_esroban_even_if_reply_omits_name():
    products = [ESROBAN_PRODUCT, MADECASSOL_PRODUCT]
    reply = "벗겨지고 따가운 피부에는 연고를 발라 주세요."
    cards = ai_chat.select_product_cards(products, reply, user_message="포피 벗겨지고 따가워요 바를만한 연고 있나요?")
    assert [c["id"] for c in cards] == ["2149163"]


def test_severe_symptom_button_hidden_for_skin_peeling_queries():
    cards = [{"id": "2149163", "name": "에스로반 연고 10g", "category_name": "약성분연고및크림/무좀약/비판텐제품"}]
    assert ai_chat.should_show_severe_symptom_button("요도 피부 벗겨지고 따가워요", cards, "에스로반 연고 10g을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("포피 벗겨지고 따가워요", cards, "에스로반 연고 10g을 추천해요.") is False


# ---------------------------------------------------------------------------
# 5) /api/chat 통합 — 요도(L22만) · 피부/포피/표피/요도 피부(에스로반)
# ---------------------------------------------------------------------------

def test_chat_urethra_query_recommends_only_l22_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "요도염에는 요도염 1일 2회 5일분(항생제포함) (L22)을 추천해요. "
            "정정: 위에서 '방염약'이라고 잘못 적었습니다. 정확한 상품명은 방광염약 1일 2회 5일분 (L14) 입니다."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("요도가 따가워요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids == ["1575874"], data["products"]
    assert all("방광염" not in c["name"] for c in data["products"])
    system = fake.messages.calls[0]["system"]
    assert URETHRITIS_RULE in system
    assert "## 이번 손님 메시지 — 요도 관련 증상 감지 (요도염 조제약 L22만 · 방광염약 L14 금지)" in system


def test_chat_urethritis_medicine_request_recommends_only_l22_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "요도염 1일 2회 5일분(항생제포함) (L22)과 방광염약 1일 2회 5일분 (L14)을 추천해요. "
            "상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상·추가 약을 체크하실 수 있어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("요도염 약 추천해주세요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["1575874"]


@pytest.mark.parametrize(
    "message",
    [
        "포피 벗겨지고 따가워요 바를만한 연고 있나요?",
        "표피 벗겨지고 따가워요",
        "요도 피부 벗겨지고 따가워요",
        "피부에 진물 나요",
        "피부 염증에 바를 연고 있나요?",
    ],
)
def test_chat_skin_peeling_query_not_blocked_and_recommends_esroban(client, install_fake, stub_dk, message):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "약성분연고및크림/무좀약/비판텐제품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "에스로반 연고 10g을 발라 주세요. 마데카솔연고 10g(항생제포함)도 있지만 에스로반 연고 10g을 추천해요. "
            "방광염약 1일 2회 5일분 (L14)은 해당 없습니다."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    assert "해당 약이 없습니다" not in data["reply"]
    assert [c["id"] for c in data["products"]] == ["2149163"], data["products"]
    assert data["products"][0]["name"] == "에스로반 연고 10g"
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 피부 벗겨짐·따가움·진물·염증 연고 문의 (에스로반 연고 우선)" in system
    assert "에스로반 연고 10g" in system


def test_chat_foreskin_peeling_with_search_menu_esroban_recommends_esroban(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "에스로반"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("포피가 벗겨지고 따가울 때는 재고 있는 에스로반 연고 10g을 바르세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("포피 벗겨지고 따가워요 바를만한 연고 있나요?")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["2149163"]
    assert ("search_products", "에스로반") in [(c[0], c[1][0]) for c in stub_dk.calls if c[0] == "search_products"]


def test_chat_skin_peeling_recovers_esroban_when_tools_returned_nothing(client, install_fake, stub_dk):
    """/api/chat 후처리: 모델이 도구를 안 불러도 연고 카테고리 보강 조회로 에스로반 카드를 붙인다."""
    fake = install_fake([
        FakeResponse([TextBlock("에스로반 연고 10g을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("피부에 진물 나요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["2149163"]
    assert any(c[0] == "get_category_items" and "약성분연고및크림/무좀약/비판텐제품" in c[1] for c in stub_dk.calls)


# ---------------------------------------------------------------------------
# 6) 포피·피부 벗겨짐 + 먹는약 → 인플라정 (에스로반 연고·요도염 L22와 구분)
# ---------------------------------------------------------------------------

INPLA_PRODUCT = {
    "id": "2147941",
    "name": "인플라정  1박스 10정 (소염제)",
    "price_vnd": 100000,
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": 10,
    "stock_tracked": True,
    "category_id": "75742",
    "category_name": "진통해열/소염제",
    "has_options": False,
}


@pytest.mark.parametrize(
    "text",
    ["먹는약도 있나요?", "먹는약 추천해줘", "복용하는 약도 있나요?", "경구약 있어요?", "알약으로 주세요", "조제약 원해요", "내복약 있어요?"],
)
def test_is_oral_or_compounded_followup_true(text):
    assert ai_chat.is_oral_or_compounded_followup(text) is True


@pytest.mark.parametrize(
    "text",
    ["포피 벗겨지고 따가워요 바를만한 연고 있나요?", "요도가 따가워요", "에스로반 연고 있어요?", "피부에 진물 나요", ""],
)
def test_is_oral_or_compounded_followup_false(text):
    assert ai_chat.is_oral_or_compounded_followup(text) is False


@pytest.mark.parametrize(
    "message,context",
    [
        ("포피 벗겨졌는데 먹는약 있나요?", "포피 벗겨졌는데 먹는약 있나요?"),
        ("먹는약도 있나요?", "요도 가려움 포피 벗겨지고 따가워요 먹는약도 있나요?"),
        ("먹는약도 있나요?", "포피 벗겨지고 따가워요 먹는약도 있나요?"),
        ("복용하는 약도 있나요?", "표피 벗겨지고 따가워요 복용하는 약도 있나요?"),
        ("조제약 원해요", "포피 벗겨지고 따가워요 조제약 원해요"),
    ],
)
def test_skin_peeling_oral_medicine_context_true(message, context):
    assert ai_chat.is_skin_peeling_oral_medicine_context(message, context) is True
    assert ai_chat._skin_ointment_context(message, context) is False


@pytest.mark.parametrize(
    "message,context",
    [
        ("포피 벗겨지고 따가워요 바를만한 연고 있나요?", "포피 벗겨지고 따가워요 바를만한 연고 있나요?"),
        ("표피 벗겨지고 따가워요", "표피 벗겨지고 따가워요"),
        ("요도가 따가워요", "요도가 따가워요"),
        ("먹는약도 있나요?", "요도 가려움 먹는약도 있나요?"),
        ("에스로반 연고 있어요?", "포피 벗겨지고 따가워요 에스로반 연고 있어요?"),
    ],
)
def test_skin_peeling_oral_medicine_context_false(message, context):
    assert ai_chat.is_skin_peeling_oral_medicine_context(message, context) is False


def test_select_cards_peeling_oral_medicine_returns_inpla():
    products = [INPLA_PRODUCT, ESROBAN_PRODUCT, MADECASSOL_PRODUCT, L22_PRODUCT, L14_PRODUCT]
    reply = (
        "포피가 벗겨졌을 때는 먹는약으로 **인플라정  1박스 10정 (소염제)** (100,000동)을 추천드려요. "
        "상품 카드의 [담기] 버튼을 눌러 주세요."
    )
    cards = ai_chat.select_product_cards(products, reply, user_message="포피 벗겨졌는데 먹는약 있나요?")
    assert [c["id"] for c in cards] == ["2147941"]
    assert cards[0]["name"] == "인플라정  1박스 10정 (소염제)"


def test_select_cards_peeling_oral_medicine_attaches_inpla_even_if_reply_omits_name():
    products = [INPLA_PRODUCT, ESROBAN_PRODUCT, L22_PRODUCT, L14_PRODUCT]
    reply = "포피가 벗겨졌을 때는 먹는 소염제를 추천해요. 상품 카드의 [담기] 버튼을 눌러 주세요."
    cards = ai_chat.select_product_cards(products, reply, user_message="포피 벗겨졌는데 먹는약 있나요?")
    assert "2147941" in [c["id"] for c in cards]
    assert all("방광염" not in c["name"] for c in cards)


def test_select_cards_peeling_followup_medicine_returns_inpla():
    messages = [
        {"role": "user", "content": "포피 벗겨지고 따가워요"},
        {"role": "assistant", "content": "에스로반 연고 10g을 추천해요."},
        {"role": "user", "content": "먹는약도 있나요?"},
    ]
    ctx = ai_chat.conversation_symptom_context(messages, "먹는약도 있나요?")
    products = [INPLA_PRODUCT, ESROBAN_PRODUCT, L22_PRODUCT, L14_PRODUCT]
    reply = "먹는약으로 **인플라정  1박스 10정 (소염제)**을 추천드려요. 상품 카드의 [담기]를 눌러 주세요."
    cards = ai_chat.select_product_cards(products, reply, user_message="먹는약도 있나요?", symptom_context=ctx)
    assert [c["id"] for c in cards] == ["2147941"]


def test_select_cards_urethra_and_peeling_then_oral_keeps_inpla_and_drops_l14():
    messages = [
        {"role": "user", "content": "요도 가려움"},
        {"role": "assistant", "content": "요도염 조제약을 확인해 볼게요."},
        {"role": "user", "content": "포피 벗겨지고 따가워요"},
        {"role": "assistant", "content": "에스로반 연고 10g을 추천해요."},
        {"role": "user", "content": "먹는약도 있나요?"},
    ]
    ctx = ai_chat.conversation_symptom_context(messages, "먹는약도 있나요?")
    products = [INPLA_PRODUCT, ESROBAN_PRODUCT, L22_PRODUCT, L14_PRODUCT]
    reply = (
        "먹는약으로 **인플라정  1박스 10정 (소염제)**을 우선 추천드려요. "
        "앞서 말씀하신 요도 증상에는 **요도염 1일 2회 5일분(항생제포함) (L22)**도 있어요."
    )
    cards = ai_chat.select_product_cards(products, reply, user_message="먹는약도 있나요?", symptom_context=ctx)
    ids = [c["id"] for c in cards]
    assert "2147941" in ids
    assert "1575874" in ids
    assert "818909" not in ids
    assert ids[0] == "2147941"

    # 본문에 L22·L14만 언급해도 인플라정 카드는 반드시 붙고 L14는 빠진다.
    cards2 = ai_chat.select_product_cards(
        products,
        "먹는약(조제약)도 있어요. **요도염 1일 2회 5일분(항생제포함) (L22)**, **방광염약 1일 2회 5일분 (L14)** 있어요.",
        user_message="먹는약도 있나요?",
        symptom_context=ctx,
    )
    ids2 = [c["id"] for c in cards2]
    assert "2147941" in ids2
    assert "1575874" in ids2
    assert "818909" not in ids2


def test_select_cards_standalone_urethra_unchanged_without_peeling():
    products = [INPLA_PRODUCT, ESROBAN_PRODUCT, L22_PRODUCT, L14_PRODUCT]
    cards = ai_chat.select_product_cards(
        products,
        "요도염에는 **요도염 1일 2회 5일분(항생제포함) (L22)**을 추천해요.",
        user_message="요도가 따가워요",
    )
    assert [c["id"] for c in cards] == ["1575874"]


def test_prompt_and_recovery_include_inpla_for_peeling_oral_medicine():
    static = ai_chat.build_system_prompt()
    assert "인플라정  1박스 10정 (소염제)" in static
    assert "## 포피·피부 벗겨짐 + 먹는약 규칙 (인플라정 우선)" in static

    prompt = ai_chat.build_system_prompt(user_message="포피 벗겨졌는데 먹는약 있나요?")
    assert "## 이번 손님 메시지 — 포피/피부 벗겨짐 + 먹는약 문의 (인플라정 우선)" in prompt
    assert "인플라정  1박스 10정 (소염제)" in prompt
    assert "## 이번 손님 메시지 — 피부 벗겨짐·따가움·진물·염증 연고 문의" not in prompt

    follow = ai_chat.build_system_prompt(
        user_message="먹는약도 있나요?",
        symptom_context="요도 가려움 포피 벗겨지고 따가워요 먹는약도 있나요?",
    )
    assert "## 이번 손님 메시지 — 포피/피부 벗겨짐 + 먹는약 문의 (인플라정 우선)" in follow
    assert "인플라정  1박스 10정 (소염제)" in follow
    assert "## 이번 손님 메시지 — 요도 관련" not in follow

    skin = ai_chat.build_system_prompt(user_message="포피 벗겨지고 따가워요 바를만한 연고 있나요?")
    assert "인플라정" not in skin.split("## 이번 손님 메시지 — 피부 벗겨짐")[1]
    urethra = ai_chat.build_system_prompt(user_message="요도가 따가워요")
    assert "## 이번 손님 메시지 — 요도 관련 증상 감지" in urethra
    assert "인플라정" not in urethra.split("## 이번 손님 메시지 — 요도 관련 증상 감지")[1]

    assert ai_chat.recovery_categories_for_turn("포피 벗겨졌는데 먹는약 있나요?") == ["진통해열/소염제"]
    assert ai_chat.recovery_categories_for_turn("먹는약도 있나요?", "포피 벗겨지고 따가워요") == ["진통해열/소염제"]
    assert ai_chat.recovery_categories_for_turn("먹는약도 있나요?", "요도 가려움 포피 벗겨지고 따가워요") == ["진통해열/소염제", "증상별 조제약"]
    assert ai_chat.recovery_categories_for_turn("포피 벗겨지고 따가워요 바를만한 연고 있나요?") == ["약성분연고및크림/무좀약/비판텐제품"]


def test_chat_peeling_oral_medicine_returns_inpla_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "포피가 벗겨졌을 때는 먹는약으로 **인플라정  1박스 10정 (소염제)**을 추천드려요. "
            "상품 카드의 [담기] 버튼을 눌러 주세요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("포피 벗겨졌는데 먹는약 있나요?")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["2147941"]
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 포피/피부 벗겨짐 + 먹는약 문의 (인플라정 우선)" in system
    assert "인플라정  1박스 10정 (소염제)" in system


def test_chat_peeling_oral_medicine_recovers_inpla_when_model_only_looks_up_compounded(client, install_fake, stub_dk):
    """모델이 증상별 조제약만 조회하고 L22를 추천해도 포피 벗겨짐 + 먹는약이면 인플라정 카드를 복구해 붙인다."""
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "먹는약(조제약)도 있어요. **요도염 1일 2회 5일분(항생제포함) (L22)** · 600,000동을 추천드려요. "
            "상품 카드의 [담기 · 옵션 선택]을 누르세요."
        )]),
    ])
    messages = [
        {"role": "user", "content": "요도 가려움"},
        {"role": "assistant", "content": "요도 증상에 맞는 조제약을 확인해 볼게요."},
        {"role": "user", "content": "포피 벗겨지고 따가워요"},
        {"role": "assistant", "content": "에스로반 연고 10g을 추천해요."},
        {"role": "user", "content": "먹는약도 있나요?"},
    ]
    data = client.post("/api/chat", json={"messages": messages}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "2147941" in ids
    assert "1575874" in ids
    assert "818909" not in ids
    assert any(c[0] == "search_products" and "인플라" in str(c[1]) for c in stub_dk.calls)


def test_chat_peeling_oral_medicine_recovers_inpla_when_tools_omitted(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([TextBlock("포피가 벗겨졌을 때는 먹는약으로 인플라정을 추천드려요. 상품 카드의 [담기]를 눌러 주세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("포피 벗겨졌는데 먹는약 있나요?")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["2147941"]
    assert any(c[0] == "get_category_items" and "진통해열/소염제" in str(c[1]) for c in stub_dk.calls)
