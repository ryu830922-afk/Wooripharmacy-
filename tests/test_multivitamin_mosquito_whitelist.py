# -*- coding: utf-8 -*-
"""종합영양제·멀티비타민 2단계(나이·성별) 맞춤 추천 · 어린이 영양제(텐텐츄정·챔큐 비타시럽) ·
모기 기피제·벌레 물림(조제약 금지) · '증상이 심한 경우' 버튼 화이트리스트(성인 조제약 24종) 검증."""

from __future__ import annotations

import json

import pytest

import ai_chat
import server
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, _user_msg, install_fake  # noqa: F401


# ---------------------------------------------------------------------------
# 종합영양제 · 멀티비타민 — 1단계 나이·성별 질문
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    ["종합영양제 추천해줘", "종합 영양제 있어요?", "종합비타민", "멀티비타민 뭐가 좋아", "멀티 비타민 추천"],
)
def test_multivitamin_request_detection(text):
    assert ai_chat.is_multivitamin_request(text) is True


@pytest.mark.parametrize("text", ["간영양제 추천해줘", "밀크씨슬", "비타민D 있어요?", "타이레놀 있어요?"])
def test_non_multivitamin_not_detected(text):
    assert ai_chat.is_multivitamin_request(text) is False


def test_multivitamin_first_turn_asks_age_sex_and_zero_cards():
    assert ai_chat.extract_age_sex_profile("종합영양제 추천해줘") is None
    prompt = ai_chat.build_system_prompt(user_message="종합영양제 추천해줘")
    assert "## 이번 손님 메시지 — 종합영양제/멀티비타민 (1단계: 나이·성별 먼저 확인)" in prompt
    assert (
        "복용하실 분의 나이와 성별을 알려주시면(예: 30대 여성, 50대 남성) 딱 맞는 멀티비타민을 추천해 드릴게요!"
        in prompt
    )
    assert "도구 호출 금지" in prompt
    products = [
        {
            "id": "921",
            "name": "Centrum Silver 50+   센트륨 50세이상 섭취  1박스 30정 (유통기한 2027-01-26)",
            "category_name": "건강기능식품/마시는수액",
            "status": "판매중",
            "in_stock": True,
        }
    ]
    question = ai_chat.MULTIVITAMIN_QUESTION_TEXT
    assert ai_chat.is_age_sex_profile_question(question) is True
    assert ai_chat.select_product_cards(products, question) == []
    assert ai_chat.should_show_severe_symptom_button("종합영양제 추천해줘", products, question) is False


@pytest.mark.parametrize(
    "message",
    ["종합영양제 있나요?", "종합 영양제 있어요?", "종합비타민 있나요?", "멀티비타민 있어요?", "멀티 비타민 가격"],
)
def test_multivitamin_generic_nouns_are_not_unavailable_guard(message):
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["get_category_items"]) is False


def test_chat_multivitamin_first_turn_returns_question_with_no_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "종합영양제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(ai_chat.MULTIVITAMIN_QUESTION_TEXT)]),
    ])
    data = client.post("/api/chat", json=_user_msg("종합영양제 추천해줘")).json()
    assert data["ok"] is True
    assert data["products"] == []
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "1단계: 나이·성별 먼저 확인" in system
    assert "복용하실 분의 나이와 성별을 알려주시면" in system


# ---------------------------------------------------------------------------
# 나이·성별 프로필 추출
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, age, gender, is_child, is_senior, actionable",
    [
        ("50대 남성", 50, "male", False, True, True),
        ("50대 남성 멀티비타민 추천해줘", 50, "male", False, True, True),
        ("30대 여자", 30, "female", False, False, True),
        ("30대 여성분께", 30, "female", False, False, True),
        ("60대 할머니", 60, "female", False, True, True),
        ("50세 이상 남편", 50, "male", False, True, True),
        ("7살 여아", 7, "female", True, False, True),
        ("초등학생", None, None, True, False, True),
        ("아이 종합비타민", None, None, True, False, True),
        ("50세", 50, None, False, True, False),
    ],
)
def test_extract_age_sex_profile(text, age, gender, is_child, is_senior, actionable):
    profile = ai_chat.extract_age_sex_profile(text)
    assert profile is not None
    assert profile["age"] == age
    assert profile["gender"] == gender
    assert profile["is_child"] is is_child
    assert profile["is_senior"] is is_senior
    assert profile["actionable"] is actionable


def test_extract_age_sex_profile_none_and_partial():
    assert ai_chat.extract_age_sex_profile("멀티비타민 추천해줘") is None
    profile = ai_chat.extract_age_sex_profile("여성 멀티비타민 있어요?")
    assert profile is not None and profile["gender"] == "female"
    assert profile["has_age"] is False and profile["actionable"] is False
    assert ai_chat.format_age_sex_profile(ai_chat.extract_age_sex_profile("50대 남성")) == "50대 남성"
    assert ai_chat.format_age_sex_profile(ai_chat.extract_age_sex_profile("30대 여자")) == "30대 여성"
    assert ai_chat.format_age_sex_profile(ai_chat.extract_age_sex_profile("7살 여아")) == "7세 여아"


# ---------------------------------------------------------------------------
# 2단계 — 나이·성별 맞춤 프롬프트 · 검색/정렬 · 카드 필터
# ---------------------------------------------------------------------------

def test_multivitamin_stage2_prompt_for_50s_male():
    prompt = ai_chat.build_system_prompt(user_message="50대 남성", symptom_context="종합영양제 추천해줘")
    assert "## 이번 손님 메시지 — 종합영양제/멀티비타민 맞춤 추천 (2단계: 나이·성별 확인됨)" in prompt
    assert "- 복용할 분: 50대 남성" in prompt
    assert "Centrum Silver 50+" in prompt
    assert "대상웰라이프 올인원 포맨 멀티팩" in prompt
    assert "여성용(여성·Women·우먼) 제품은 추천하지 마세요" in prompt
    # 정적 규칙도 들어 있다
    assert "## 종합영양제 · 멀티비타민 나이·성별 맞춤 추천 · 어린이 영양제 규칙" in prompt
    assert 'get_category_items(category_name="건강기능식품/마시는수액")' in prompt


def test_multivitamin_stage2_prompt_for_30s_female_excludes_senior():
    prompt = ai_chat.build_system_prompt(user_message="30대 여자", symptom_context="멀티비타민 추천해줘")
    assert "- 복용할 분: 30대 여성" in prompt
    assert "50대 미만이므로 50대 이상 전용(50+·Silver·50세이상 섭취) 제품은 추천하지 마세요" in prompt
    assert "여성 멀티비타민+프로바이오틱스Women's multivitamin" in prompt
    assert "남성용(포맨·남성·Men) 제품은 추천하지 마세요" in prompt


def test_search_menu_multivitamin_expands_health_supplements(stub_dk):
    result = json.loads(server.search_menu("멀티비타민", limit=30))
    assert result["matched_category"]["name"] == "건강기능식품/마시는수액"
    names = [it["name"] for it in result["items"]]
    assert any("Centrum Silver 50+" in n for n in names)
    assert any("Centrum 센트륨도" in n for n in names)
    assert any("여성 멀티비타민" in n for n in names)
    assert any("올인원 포맨" in n for n in names)
    assert any("올인원 우먼" in n for n in names)
    assert not any("비타민D3" in n for n in names)
    assert not any("밀크씨슬" in n or "밀크시슬" in n for n in names)
    # 판매중지 상품은 재고 있는 상품 뒤로 밀린다
    stock_flags = [it["in_stock"] for it in result["items"]]
    assert stock_flags == sorted(stock_flags, reverse=True)
    assert result["items"][-1]["name"].startswith("남성 멀티비타민") and result["items"][-1]["in_stock"] is False


def test_search_menu_multivitamin_profile_senior_male(stub_dk):
    result = json.loads(server.search_menu("50대 남성 멀티비타민"))
    assert result["profile"] == "50대 남성"
    names = [it["name"] for it in result["items"]]
    assert names[0].startswith("Centrum Silver 50+")
    assert any("올인원 포맨" in n for n in names)
    assert not any(("여성 멀티비타민" in n) or ("올인원 우먼" in n) for n in names)
    assert all(it["in_stock"] is True for it in result["items"][:5])


def test_search_menu_multivitamin_profile_adult_female(stub_dk):
    result = json.loads(server.search_menu("30대 여자 종합비타민"))
    assert result["profile"] == "30대 여성"
    names = [it["name"] for it in result["items"]]
    assert all(("올인원 우먼" in n) or ("여성 멀티비타민" in n) or ("포맨" not in n and "남성" not in n and "Silver 50+" not in n) for n in names)
    assert any("올인원 우먼" in n or "여성 멀티비타민" in n for n in names[:2])
    assert not any("포맨" in n or "남성 멀티비타민" in n for n in names)
    assert not any("Silver 50+" in n for n in names)


def test_search_menu_multivitamin_profile_senior_female(stub_dk):
    result = json.loads(server.search_menu("50대 여성 멀티비타민"))
    assert result["profile"] == "50대 여성"
    names = [it["name"] for it in result["items"]]
    assert names[0].startswith("Centrum Silver 50+")
    assert any("올인원 우먼" in n or "여성 멀티비타민" in n for n in names)
    assert not any("포맨" in n or "남성 멀티비타민" in n for n in names)


def test_select_product_cards_filters_wrong_gender_and_age_for_multivitamin():
    women = {"id": "923", "name": "여성 멀티비타민+프로바이오틱스Women's multivitamin 1박스 30정(1개월분)", "category_name": "건강기능식품/마시는수액", "status": "판매중", "in_stock": True}
    men = {"id": "925", "name": "대상웰라이프 올인원 포맨 멀티팩 1박스 28포", "category_name": "건강기능식품/마시는수액", "status": "판매중", "in_stock": True}
    senior = {"id": "921", "name": "Centrum Silver 50+   센트륨 50세이상 섭취  1박스 30정", "category_name": "건강기능식품/마시는수액", "status": "판매중", "in_stock": True}
    reply = f"{women['name']}과 {men['name']}을 추천해요."
    cards = ai_chat.select_product_cards([women, men], reply, user_message="50대 남성")
    assert [c["id"] for c in cards] == ["925"]
    # 30대 여성에게는 50대 이상 전용 제품 카드가 붙지 않는다
    assert ai_chat.select_product_cards(
        [senior], f"{senior['name']}을 추천해요.", user_message="30대 여자"
    ) == []
    assert ai_chat.is_multivitamin_profile_mismatch(women, ai_chat.extract_age_sex_profile("50대 남성")) is True
    assert ai_chat.is_multivitamin_profile_mismatch(men, ai_chat.extract_age_sex_profile("30대 여자")) is True
    assert ai_chat.is_multivitamin_profile_mismatch(senior, ai_chat.extract_age_sex_profile("30대 여자")) is True


def test_chat_multivitamin_stage2_recommends_matching_products(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "건강기능식품/마시는수액"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "50대 남성분께는 Centrum Silver 50+   센트륨 50세이상 섭취  1박스 30정 (유통기한 2027-01-26)과 "
            "대상웰라이프 올인원 포맨 멀티팩 1박스 28포 ( 박스손상있음 구매시 참고해주세요)를 추천해요. "
            "여성 멀티비타민+프로바이오틱스Women's multivitamin 1박스 30정(1개월분)은 여성용이에요."
        )]),
    ])
    history = [
        {"role": "user", "content": "종합영양제 추천해줘"},
        {"role": "assistant", "content": ai_chat.MULTIVITAMIN_QUESTION_TEXT},
        {"role": "user", "content": "50대 남성"},
    ]
    data = client.post("/api/chat", json={"messages": history}).json()
    assert data["ok"] is True
    ids = [p["id"] for p in data["products"]]
    assert "921" in ids and "925" in ids
    assert "923" not in ids and "926" not in ids
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "2단계: 나이·성별 확인됨" in system
    assert "- 복용할 분: 50대 남성" in system


# ---------------------------------------------------------------------------
# 어린이 영양제 — 텐텐츄정 · 챔큐 비타시럽('챔프비타')
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    ["어린이 영양제 추천해줘", "아이 영양제 뭐가 좋아", "어린이 종합비타민", "어린이영양제", "키즈 영양제"],
)
def test_child_supplement_request_detection(text):
    assert ai_chat.is_child_supplement_request(text) is True


@pytest.mark.parametrize("text", ["어린이 감기약", "어린이 비타민D", "아이 해열제", "종합영양제 추천해줘"])
def test_non_child_supplement_not_detected(text):
    assert ai_chat.is_child_supplement_request(text) is False


def test_child_supplement_prompt_and_static_rule():
    # 어린이 키워드가 있는데 나이가 아직 없으면 나이를 먼저 묻는 규칙이 최우선으로 붙는다
    no_age = ai_chat.build_system_prompt(user_message="어린이 영양제 추천해줘")
    assert ai_chat.CHILD_AGE_TURN_HINT in no_age
    assert ai_chat.CHILD_AGE_QUESTION_TEXT in no_age
    assert "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)" not in no_age
    assert 'get_category_items(category_name="어린이영양제")' in no_age  # 정적 규칙은 그대로
    # 나이가 함께 나오면(7살) 어린이 영양제 추천 안내가 붙는다
    prompt = ai_chat.build_system_prompt(user_message="7살 어린이 영양제 추천해줘")
    assert "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)" in prompt
    assert "텐텐츄정" in prompt and "챔큐 비타시럽" in prompt and "챔프비타" in prompt
    assert 'get_category_items(category_name="어린이영양제")' in prompt
    assert "성인용 멀티비타민(Centrum, 포맨, 우먼 등)은 어린이에게 추천하지 마세요" in prompt
    # 어린이 영양제를 묻고 나이를 답한 후속 턴에도 어린이 영양제 안내로 이어진다
    prompt_follow = ai_chat.build_system_prompt(user_message="7살이에요", symptom_context="어린이 영양제 추천해줘")
    assert "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)" in prompt_follow
    assert "- 복용할 어린이: 7세" in prompt_follow
    # 나이·성별 질문에 어린이(7살 여아)를 답하면 어린이 영양제 안내로 이어진다
    prompt2 = ai_chat.build_system_prompt(user_message="7살 여아", symptom_context="종합영양제 추천해줘")
    assert "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)" in prompt2
    assert "- 복용할 어린이: 7세 여아" in prompt2


@pytest.mark.parametrize("query", ["어린이 영양제", "아이 영양제", "어린이 종합비타민", "챔프비타", "텐텐츄정", "챔큐"])
def test_search_menu_child_supplement_expansion(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "어린이영양제"
    assert result["priority_keywords"] == ["텐텐츄정", "챔큐 비타시럽"]
    items = result["items"]
    names = [it["name"] for it in items]
    assert any("챔큐 비타시럽" in n for n in names)
    assert any("텐텐츄정" in n for n in names)
    stock_flags = [it["in_stock"] for it in items]
    assert stock_flags == sorted(stock_flags, reverse=True)
    # 재고 있는 챔큐 비타시럽이 먼저, 판매중지 텐텐츄정은 뒤로 밀린다
    assert items[0]["name"].startswith("챔큐 비타시럽") and items[0]["in_stock"] is True
    assert items[-1]["name"].startswith("텐텐츄정") and items[-1]["in_stock"] is False


def test_child_supplement_alias_guard_and_button(stub_dk):
    result = json.loads(server.search_menu("챔프비타"))
    assert ai_chat.is_unavailable_specific_product_request("챔프비타 있나요?", result["items"], ["search_menu"]) is False
    result2 = json.loads(server.search_menu("텐텐츄정"))
    assert ai_chat.is_unavailable_specific_product_request("텐텐츄정 있나요?", result2["items"], ["search_menu"]) is False
    child_card = {"id": "932", "name": "챔큐 비타시럽 어린이 종합영양 1박스 10포", "category_name": "어린이영양제"}
    assert ai_chat.should_show_severe_symptom_button("어린이 영양제 추천해줘", [child_card], "챔큐 비타시럽 어린이 종합영양 1박스 10포를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("7살 여아 영양제", [child_card], "챔큐 비타시럽을 추천해요.") is False


def test_chat_child_supplement_returns_cards_without_severe_button(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이영양제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "어린이 영양제로는 챔큐 비타시럽 어린이 종합영양 1박스 10포를 우선 추천해요. "
            "텐텐츄정 120정 (유통기한 2027-12-16)은 현재 판매중지라 주문이 어려워요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("7살 어린이 영양제 추천해줘")).json()
    assert data["ok"] is True
    ids = [p["id"] for p in data["products"]]
    assert ids == ["932"]
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)" in system


# ---------------------------------------------------------------------------
# 모기 기피제 · 벌레 물림 — 일반제품만, 조제약·조제약 버튼 금지
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "모기 기피제 추천해줘", "모기약 있어요?", "모기 퇴치", "벌레 물렸을 때", "모기 물렸을 때",
        "벌레 물린 데 뭐 발라요", "버물리 있나요?", "개미에 물렸어요", "챔프비타",
    ],
)
def test_mosquito_query_detection(text):
    if text == "챔프비타":
        assert ai_chat.is_mosquito_query(text) is False  # 챔프비타는 어린이 영양제
    else:
        assert ai_chat.is_mosquito_query(text) is True


@pytest.mark.parametrize("text", ["감기약 있어요?", "두통이 있어요", "어린이 영양제 추천해줘", "모기지 대출"])
def test_non_mosquito_query(text):
    assert ai_chat.is_mosquito_query(text) is False


def test_mosquito_prompt_rules_and_hint():
    prompt = ai_chat.build_system_prompt()
    assert "## 모기 기피제 · 벌레 물림 규칙 (일반제품만 · 조제약 절대 금지)" in prompt
    assert 'get_category_items(category_name="벌레물렸을때바르는약/모기기피제/개미약")' in prompt
    hint = ai_chat.build_system_prompt(user_message="모기 기피제 추천해줘")
    assert "## 이번 손님 메시지 — 모기 기피제·벌레 물림 문의 (일반제품만 · 조제약 절대 금지)" in hint
    assert "조제약(증상별 조제약·어린이조제약)은 절대 추천하거나 이름·상품명을 언급하지 말고" in hint


def test_search_menu_mosquito_expands_to_mosquito_category(stub_dk):
    result = json.loads(server.search_menu("모기약"))
    assert result["matched_category"]["name"] == "벌레물렸을때바르는약/모기기피제/개미약"
    names = [it["name"] for it in result["items"]]
    assert any("모기 기피제" in n or "모기기피제" in n for n in names)
    assert any("버물리" in n for n in names)
    assert not any("감기약" in n for n in names)  # 일반 검색의 감기약 잡음 제거
    stock_flags = [it["in_stock"] for it in result["items"]]
    assert stock_flags == sorted(stock_flags, reverse=True)
    assert result["items"][-1]["name"].startswith("Soffell 소펠") and result["items"][-1]["in_stock"] is False


def test_mosquito_button_hidden_and_never_compounded():
    repellent = {"id": "941", "name": "레모스 라벤더 모기 기피제 스프레이 150ml/병", "category_name": "벌레물렸을때바르는약/모기기피제/개미약"}
    bite = {"id": "944", "name": "버물리키드 25g", "category_name": "벌레물렸을때바르는약/모기기피제/개미약"}
    ointment = {"id": "2699136", "name": "Fucicort 15g (후시딘+스테로이드 복합연고) 벌레물림 효과", "category_name": "약성분연고및크림/무좀약/비판텐제품"}
    for msg, card in (
        ("모기 기피제 추천해줘", repellent),
        ("벌레 물렸을 때", bite),
        ("모기 물렸을 때", ointment),
        ("모기약 있어요?", repellent),
    ):
        assert ai_chat.should_show_severe_symptom_button(msg, [card], f"{card['name']}을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button(
        "모기 물렸을 때", [bite], "버물리키드를 추천해요. 증상이 심한 경우 버튼을 눌러 조제약을 추천받으세요."
    ) is False


def test_mosquito_recovery_uses_mosquito_category_not_compounded():
    assert ai_chat.recovery_categories_for_turn("모기 물렸어요") == [ai_chat.MOSQUITO_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("벌레 물렸을 때", reply_text=ai_chat.MULTIVITAMIN_QUESTION_TEXT) == [
        ai_chat.MOSQUITO_CATEGORY_NAME
    ]
    # 모기 문의 뒤에 '증상이 심한 경우' 조제약 버튼을 눌러도 조제약이 아니라 모기/벌레 카테고리로 보강한다
    assert ai_chat.recovery_categories_for_turn(
        ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE, symptom_context="모기 물렸어요", is_compounded=True
    ) == [ai_chat.MOSQUITO_CATEGORY_NAME]
    assert ai_chat.is_mosquito_conversation(ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE, "모기 물렸어요") is True
    assert ai_chat.is_mosquito_conversation("두통이 있어요", "두통이 있어요") is False


def test_chat_mosquito_never_returns_compounded_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "모기 물림에는 버물리키드 25g을 추천해요. 감기 조제약 (성인)도 함께 안내해요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("모기 물렸는데 조제약 추천해줘")).json()
    assert data["ok"] is True
    ids = [p["id"] for p in data["products"]]
    assert ids == ["944"]
    assert all("조제약" not in (p.get("category_name") or "") for p in data["products"])
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "모기 기피제·벌레 물림 문의 (일반제품만 · 조제약 절대 금지)" in system
    called = [c[1][0] for c in stub_dk.calls if c[0] == "get_category_items"]
    assert "증상별 조제약" in called  # 모델이 먼저 조제약 카테고리를 조회해도 카드로는 붙지 않는다
    assert ai_chat.MOSQUITO_CATEGORY_NAME in called  # 카드 0개 → 모기/벌레 카테고리로 보강


def test_chat_mosquito_severe_button_followup_only_mosquito_products(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": ai_chat.MOSQUITO_CATEGORY_NAME})], stop_reason="tool_use"),
        FakeResponse([TextBlock("모기 물림에는 버물리키드 25g과 둥근머리 버물리 에스겔 35g을 추천해요.")]),
    ])
    history = [
        {"role": "user", "content": "모기 물렸어요"},
        {"role": "assistant", "content": "버물리키드를 추천해요."},
        {"role": "user", "content": ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE},
    ]
    data = client.post("/api/chat", json={"messages": history}).json()
    assert data["ok"] is True
    names = [p["name"] for p in data["products"]]
    assert any("버물리키드" in n for n in names)
    assert all("조제약" not in (p.get("category_name") or "") for p in data["products"])
    assert data["show_severe_symptom_button"] is False


# ---------------------------------------------------------------------------
# '증상이 심한 경우' 버튼 — 배달K 성인 조제약 24종 화이트리스트
# ---------------------------------------------------------------------------

def test_adult_compounded_indications_are_24_products():
    indications = ai_chat.ADULT_COMPOUNDED_INDICATIONS
    assert len(indications) == 24
    codes = [code for code, _name, _kw in indications]
    assert codes == [f"L{i}" for i in range(1, 25)]
    joined = " ".join(name for _code, name, _kw in indications)
    for expected in ("감기약", "장염약", "편두통", "방광염약", "치질약", "통풍약", "디스크약", "눈 다래끼", "축농증", "아킬레스건염"):
        assert expected in joined


@pytest.mark.parametrize(
    "text",
    [
        "감기", "몸살이 나요", "기침이 나요", "가래가 있어요", "콧물", "코막힘", "목통증", "인후통", "열이 나요",
        "두통이 있어요", "편두통", "장염", "설사만 있어요", "복통", "위경련", "소화불량", "속쓰림", "구내염",
        "눈다래끼", "결막염", "방광염", "질염", "피부염", "두드러기", "대상포진", "여드름", "치질", "관절염좌",
        "근육통", "담 걸렸어요", "허리디스크", "통풍", "중이염", "외이도염", "아킬레스건염", "축농증",
        "요도염", "헤르페스", "성병", "해피벌룬", "아이가 열이 나고 기침도 해요",
    ],
)
def test_severe_button_whitelist_true_for_24_indications(text):
    assert ai_chat.has_adult_compounded_indication(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "모기 기피제 추천해줘", "벌레 물렸어요", "모기 물렸을 때", "모기약 있어요?", "버물리 있나요?",
        "아티소 있나요?", "비타민D 있어요?", "종합영양제 추천해줘", "어린이 영양제 추천해줘",
        "상처연고 추천해줘", "타이레놀 있어요?", "배달비 얼마예요?", "생수 있어요?", "마스크 있어요?",
    ],
)
def test_severe_button_whitelist_false_for_non_indications(text):
    assert ai_chat.has_adult_compounded_indication(text) is False


def test_severe_symptom_button_requires_whitelist_symptom():
    otc = {"id": "101", "name": "타이레놀 500mg", "category_name": "진통해열/소염제"}
    ointment = {"id": "2699136", "name": "마데카솔연고", "category_name": "약성분연고 및 크림/무좀약/비판텐제품"}
    repellent = {"id": "941", "name": "레모스 라벤더 모기 기피제 스프레이 150ml/병", "category_name": "벌레물렸을때바르는약/모기기피제/개미약"}

    # 24종 증상에 해당하면 True (단순 제품 구매·상처연고·영양제·모기 문의는 False)
    assert ai_chat.should_show_severe_symptom_button("두통이 있어요", [otc], "타이레놀 500mg을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("관절염좌로 아파요", [otc], "타이레놀 500mg을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("방광염 증상이에요", [otc], "타이레놀 500mg을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("편두통이 있어요", [otc], "타이레놀 500mg을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("타이레놀 있어요?", [otc], "타이레놀 500mg을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("상처연고 추천해줘", [ointment], "마데카솔연고를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("모기 기피제 추천해줘", [repellent], "레모스 모기 기피제를 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("생수 있어요?", [otc], "생수를 안내해요.") is False
    # 정적 프롬프트에도 화이트리스트 기준이 있다
    prompt = ai_chat.build_system_prompt()
    assert '## "증상이 심한 경우" 조제약 버튼 표시 기준' in prompt
    assert "증상별15세이상성인조제약(전문의약품)" in prompt
    assert "24종" in prompt
