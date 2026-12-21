# -*- coding: utf-8 -*-
"""철분제(~제) 검색 확장 · 빈혈 → 바코민 헤비트 · 간영양제(밀크씨슬·우루사·아티소) ·
숙취해소제(+아티소) · 영양제 문의의 조제약 버튼 제외 규칙."""

from __future__ import annotations

import json

import pytest

import ai_chat
import server
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, _user_msg, install_fake  # noqa: F401


# ---------------------------------------------------------------------------
# ~제 · ~약 성분·효능 명사
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "query, base",
    [
        ("철분제", "철분"),
        ("칼슘제", "칼슘"),
        ("마그네슘제", "마그네슘"),
        ("비타민제", "비타민"),
        ("아연제", "아연"),
        ("유산균제", "유산균"),
        ("수면유도제", "수면유도"),
        ("해열제", "해열"),
        ("진통제", "진통"),
        ("변비약", "변비"),
        ("철분 제", "철분"),
        # 특정 브랜드·제품명은 ~제/~약 접미사가 아니다
        ("목앤스프레이", ""),
        ("졸피뎀", ""),
        ("타이레놀", ""),
        ("아티소", ""),
    ],
)
def test_ingredient_base_query(query, base):
    assert ai_chat.ingredient_base_query(query) == base


@pytest.mark.parametrize(
    "message",
    [
        "철분제 있나요?",
        "칼슘제 있어요?",
        "영양제 있나요?",
        "유산균 있나요?",
        "소화제 있나요?",
        "지사제 있나요?",
        "해열제 있나요?",
        "진통제 있나요?",
        "간영양제 있나요?",
        "숙취해소제 있나요?",
        "빈혈약 있나요?",
    ],
)
def test_generic_ingredient_nouns_are_not_specific_product_guard(message):
    # 일반 효능·성분·종류 명사(~제, ~약)는 특정 브랜드명이 아니므로 미보유 한 문장으로 차단하지 않는다.
    assert ai_chat.is_unavailable_specific_product_request(
        message, [{"name": "바코민 헤비트 (엽산, 철분, 멀티비타민 60정)", "category_name": "건강기능식품/마시는수액"}], ["search_menu"]
    ) is False
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is False


def test_specific_brand_guard_still_blocks_missing_products():
    other = [{"name": "베타딘 목 스프레이", "category_name": "기침,가래 목 감기약"}]
    assert ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", other, ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", [], ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request("졸피뎀 있나요?", [], ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request(
        "졸피뎀 있나요?", [{"name": "타이레놀 500mg", "category_name": "진통해열/소염제"}], ["search_menu"]
    ) is True
    assert ai_chat.is_unavailable_specific_product_request(
        "목앤스프레이 있나요?", [{"name": "목앤스프레이", "category_name": "기침,가래 목 감기약"}], ["search_menu"]
    ) is False


def test_search_menu_expands_iron_suffix_query_to_ingredient(stub_dk):
    # 가짜 배달K는 '철분제' 전체 검색으로는 0개, '철분' 성분명 검색으로 바코민 헤비트를 돌려준다.
    result = json.loads(server.search_menu("철분제"))
    assert result["ingredient_query"] == "철분"
    names = [it["name"] for it in result["items"]]
    assert any("바코민 헤비트" in n for n in names)
    assert result["items"][0]["in_stock"] is True
    called_queries = [c[1][0] for c in stub_dk.calls if c[0] == "search_products"]
    assert "철분" in called_queries and "철분제" in called_queries


# ---------------------------------------------------------------------------
# 빈혈 → 철분제 바코민 헤비트
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", ["빈혈", "빈혈 증상", "어지럽고 빈혈", "철결핍"])
def test_search_menu_expands_anemia_to_bacomin_hevit(stub_dk, query):
    result = json.loads(server.search_menu(query))
    names = [it["name"] for it in result["items"]]
    assert names and names[0].startswith("바코민 헤비트")
    assert result["items"][0]["in_stock"] is True
    assert result["priority_keywords"][0] == "바코민 헤비트"


def test_anemia_turn_hint_and_prompt_rule():
    prompt = ai_chat.build_system_prompt(user_message="빈혈 증상")
    assert "## 이번 손님 메시지 — 빈혈 증상 감지 (철분제 · 바코민 헤비트 우선)" in prompt
    assert "바코민 헤비트 (엽산, 철분, 멀티비타민 60정)를 최우선으로 추천" in prompt
    assert "## 빈혈 · 간영양제 · 숙취해소제 추천 규칙" in prompt
    assert ai_chat.is_anemia_related("어지럽고 빈혈") is True
    assert ai_chat.is_anemia_related("두통이 있어요") is False


# ---------------------------------------------------------------------------
# 간영양제 → 밀크씨슬 · 우루사 · 아티소
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", ["간영양제", "간 영양제", "간 보호제", "간에 좋은 약", "숙취·피로 간약"])
def test_search_menu_expands_liver_supplement_queries(stub_dk, query):
    result = json.loads(server.search_menu(query, limit=10))
    assert result["priority_keywords"] == ["밀크씨슬", "우루사", "아티소"]
    assert result["matched_category"]["name"] == "건강기능식품/마시는수액"
    items = result["items"]
    names = [it["name"] for it in items]
    assert any("밀크씨슬" in n or "밀크시슬" in n for n in names)
    assert any("우루사" in n for n in names)
    assert any("아티소" in n for n in names)
    assert all(it["in_stock"] is True for it in items[:5])
    # 품절 우루사 200MG는 재고 있는 상품 뒤로 밀린다.
    assert items[-1]["name"].startswith("우루사 200MG") and items[-1]["in_stock"] is False


def test_liver_supplement_turn_hint_and_prompt_rule():
    prompt = ai_chat.build_system_prompt(user_message="간영양제 추천해줘")
    assert "## 이번 손님 메시지 — 간영양제 문의 (밀크씨슬 · 우루사 · 아티소 우선)" in prompt
    assert 'search_menu(query="간영양제")' in prompt
    assert ai_chat.is_liver_supplement_query("간에 좋은 영양제") is True
    assert ai_chat.is_liver_supplement_query("간 보호제") is True
    assert ai_chat.is_liver_supplement_query("두통이 있어요") is False


# ---------------------------------------------------------------------------
# 숙취해소제 · 숙취 → 숙취해소제 + 아티소
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", ["숙취해소제", "숙취", "숙취해소", "과음"])
def test_search_menu_expands_hangover_queries_including_artichoke(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "숙취해소제/아티소"
    assert result["priority_keywords"] == ["숙취해소제", "아티소"]
    names = [it["name"] for it in result["items"]]
    assert any("숙취해소제" in n for n in names)
    assert any("아티소" in n for n in names)
    assert result["items"][0]["in_stock"] is True
    assert all(it["in_stock"] is True for it in result["items"][:4])
    assert result["items"][-1]["name"].startswith("취어스액") and result["items"][-1]["in_stock"] is False


def test_direct_artichoke_query_stays_plain_search(stub_dk):
    # '아티소'만 콕 집어 물으면 숙취해소제 카테고리로 확장하지 않고 아티소만 돌려준다.
    result = json.loads(server.search_menu("아티소"))
    assert "matched_category" not in result
    names = [it["name"] for it in result["items"]]
    assert names and all("아티소" in n for n in names)


def test_hangover_turn_hint_and_prompt_rule():
    prompt = ai_chat.build_system_prompt(user_message="숙취해소제 추천해줘")
    assert "## 이번 손님 메시지 — 숙취해소제 문의 (숙취해소제 · 아티소 함께)" in prompt
    assert 'search_menu(query="숙취해소제")' in prompt
    assert "아티소(아티소 DHG·아티소 BMT PREMIUM)" in prompt


# ---------------------------------------------------------------------------
# 영양제·건강기능식품·음료·생활용품 문의에는 조제약 추천 버튼 금지
# ---------------------------------------------------------------------------

def test_severe_symptom_button_hidden_for_supplements():
    artichoke = {"id": "911", "name": "아티소 DHG 한 박스 (10개입) / actiso (유통기한 2028-09-22)", "category_name": "숙취해소제/아티소"}
    bacomin = {"id": "901", "name": "바코민 헤비트 (엽산, 철분, 멀티비타민 60정) (유통기한 2030-09-30)", "category_name": "건강기능식품/마시는수액"}
    milk = {"id": "904", "name": "밀크씨슬 SHINCARE LIVER  한박스 90정 (유통기한 2029-10-06)", "category_name": "건강기능식품/마시는수액"}
    urusa = {"id": "902", "name": "우루사 100MG  (30정)", "category_name": "건강기능식품/마시는수액"}
    combo = {"id": "913", "name": "숙취해소제 combo 1", "category_name": "숙취해소제/아티소"}

    assert ai_chat.should_show_severe_symptom_button("아티소 있나요?", [artichoke], "아티소 DHG 한 박스를 추천해요.") is False
    # 답변이 조제약 버튼 문구를 언급해도 영양제·성분 문의에는 버튼을 붙이지 않는다.
    assert ai_chat.should_show_severe_symptom_button(
        "아티소 있나요?", [artichoke], "아티소 DHG 한 박스가 있어요. 증상이 심한 경우 버튼을 눌러 조제약을 추천받으세요."
    ) is False
    assert ai_chat.should_show_severe_symptom_button("철분제 있나요?", [bacomin], "바코민 헤비트를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("간영양제 추천해줘", [milk, urusa, artichoke], "밀크씨슬, 우루사, 아티소를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("빈혈 증상", [bacomin], "바코민 헤비트를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("숙취해소제 있나요?", [combo, artichoke], "숙취해소제 combo 1과 아티소를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("밀크씨슬 추천해줘", [milk], "밀크씨슬을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("비타민D 있어요?", [{"id": "908", "name": "비타민D3 Solgar Vitamin D3", "category_name": "건강기능식품/마시는수액"}], "비타민D3를 추천해요.") is False


def test_severe_symptom_button_still_shown_for_otc_symptom_recommendations():
    otc = {"id": "101", "name": "타이레놀 500mg", "category_name": "진통해열/소염제"}
    throat = {"id": "501", "name": "화이투벤 코프연질캡슐 1박스 10캡슐", "category_name": "기침,가래 목 감기약"}
    naproxen = {"id": "605", "name": "탁센 나프록센 1박스 10캡슐(진통소염제)", "category_name": "진통해열/소염제"}
    assert ai_chat.should_show_severe_symptom_button("두통이 있어요", [otc], "타이레놀 500mg을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("목통증", [throat], "화이투벤 코프연질캡슐을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("몸살만 있어요", [naproxen], "탁센 나프록센을 추천해요.") is True


# ---------------------------------------------------------------------------
# /api/chat 통합
# ---------------------------------------------------------------------------

def test_chat_iron_question_returns_bacomin_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "철분제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "철분제로는 바코민 헤비트 (엽산, 철분, 멀티비타민 60정) (유통기한 2030-09-30)가 재고 있어요. "
            "빈혈·철분 보충에 도움이 되는 철분 함유 제품이에요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("철분제 있나요?")).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    assert data["products"] and "바코민 헤비트" in data["products"][0]["name"]
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "바코민 헤비트 (엽산, 철분, 멀티비타민 60정)를 최우선으로 추천" in system


def test_chat_artichoke_question_returns_card_without_severe_button(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "아티소"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "네, 아티소 DHG 한 박스 (10개입) / actiso (유통기한 2028-09-22)와 "
            "아티소 BMT PREMIUM 한박스 10개입 (유통기한 2028-03-20)이 재고 있어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("아티소 있나요?")).json()
    assert data["ok"] is True
    assert data["products"] and any("아티소" in p["name"] for p in data["products"])
    assert data["show_severe_symptom_button"] is False


def test_chat_liver_supplement_question_returns_cards_without_severe_button(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "간영양제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "간영양제로는 밀크씨슬 SHINCARE LIVER  한박스 90정 (유통기한 2029-10-06), "
            "우루사 100MG  (30정), 아티소 DHG 한 박스 (10개입) / actiso (유통기한 2028-09-22)를 추천드려요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("간영양제 추천해줘")).json()
    assert data["ok"] is True
    names = [p["name"] for p in data["products"]]
    assert any("밀크씨슬" in n for n in names)
    assert any("우루사" in n for n in names)
    assert any("아티소" in n for n in names)
    assert data["show_severe_symptom_button"] is False
