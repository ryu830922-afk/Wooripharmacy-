# -*- coding: utf-8 -*-
"""눈 안약·눈가 상처·코감기 콤보 규칙 회귀 테스트.

- 포괄적 증상 질문('눈안이 불편한데 넣을수 있는 안약이 있나요?')이 미보유 특정 제품으로 오인 차단되지 않을 것
- 눈 피로 → 로토(Rohto) 눈피로용 + 인공눈물 큐티스 / 눈 건조·뻑뻑 → 인공눈물 종류 + 건조용 로토
- 인공눈물·Rohto 종류만 말하고 증상이 없으면 먼저 증상을 되묻기
- 눈 옆·눈가 상처 → 네오덱스 안연고 우선 (에스로반·인플라정보다 우선)
- 콧물·재채기·코막힘 → 코감기 콤보도 함께 추천
- '졸피뎀 있나요?'·'목앤스프레이 있나요?' 같은 실제 미보유 제품명 문의는 기존처럼 차단 유지
"""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, install_fake  # noqa: F401


def _user_msg(text: str) -> dict:
    return {"messages": [{"role": "user", "content": text}]}


# 실제 배달K "안약/안연고/안대(렌즈세척제포함)" 카테고리 상품 (2026-12-22 공개 API 확인, 설명 없이 상품명만)
SANCOVA = {"id": "4559496", "name": "산코바 5ml", "price_vnd": 65000, "status": "판매중", "in_stock": True, "stock": 10, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ROHTO_VITAMIN = {"id": "2288494", "name": "V.ROHTO vitamin V.로토 비타민 (유통기한 2029-07-15)", "price_vnd": 66000, "status": "판매중", "in_stock": True, "stock": 2, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ROHTO_LYCEE = {"id": "2284683", "name": "V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)", "price_vnd": 63000, "status": "판매중", "in_stock": True, "stock": 8, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ROHTO_DRYEYE = {"id": "2284684", "name": "V.Rohto Dryeye V.로토 드라이 (유통기한 2028-06-01)", "price_vnd": 63000, "status": "판매중", "in_stock": True, "stock": 9, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
CUTIS = {"id": "3565846", "name": "인공눈물 큐티스 1병 15ml", "price_vnd": 100000, "status": "판매중", "in_stock": True, "stock": 6, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
VISULAISE = {"id": "3789153", "name": "비줄라이즈 쿨링 &수딩 점안액 (유통기한 2027-10-31)", "price_vnd": 130000, "status": "판매중", "in_stock": True, "stock": 12, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ROHTO_DRY_AID = {"id": "4378262", "name": "로토 드라이 에이드 ROHTO 10ml", "price_vnd": 115000, "status": "판매중", "in_stock": True, "stock": 9, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
SANLEIN = {"id": "2284686", "name": "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (유통기한 2028-01-15)", "price_vnd": 75000, "status": "판매중", "in_stock": True, "stock": 7, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
SANLEIN_SINGLE = {"id": "3329056", "name": "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31)", "price_vnd": 130000, "status": "판매중", "in_stock": True, "stock": 9, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
EYE_ANGEL = {"id": "3565847", "name": "프렌즈 아이엔젤 1박스 30개입 ( 박스손상 있음 구매시 참고해주세요)", "price_vnd": 220000, "status": "판매중", "in_stock": True, "stock": 4, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
SYSTANE = {"id": "4613521", "name": "시스테인 하이드레이션 SYSTANE HYDRATION 10ml", "price_vnd": 260000, "status": "판매중", "in_stock": True, "stock": 1, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
NEODEX = {"id": "2150502", "name": "네오덱스 안연고 5g (유통기한 2027-04-22)", "price_vnd": 100000, "status": "판매중", "in_stock": True, "stock": 13, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ROHTO_MINERAL_STOPPED = {"id": "2284675", "name": "V.Rohto Mineral Tear V.로토 미네랄 티어 13ml (유통기한 2028-05-04)", "price_vnd": 63000, "status": "판매중지", "in_stock": False, "stock": None, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ROHTO_NEW_STOPPED = {"id": "2284681", "name": "V.Rohto New V.로토 뉴 (유통기한 2029-07-14)", "price_vnd": 63000, "status": "판매중지", "in_stock": False, "stock": None, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
OPTIMY = {"id": "2150495", "name": "옵티마이 점안액(토브라마이신) (유통기한 2027-06-26)", "price_vnd": 180000, "status": "판매중", "in_stock": True, "stock": 8, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
CIKLIN = {"id": "2459099", "name": "시크린원 점안액 14ml ( 박스 손상있음 구매시 참고해주세요)", "price_vnd": 110000, "status": "판매중", "in_stock": True, "stock": 6, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
LENS_SOLUTION = {"id": "3868495", "name": "리뉴 프레시 Renu 60ml, 렌즈 보존액", "price_vnd": 95000, "status": "판매중", "in_stock": True, "stock": 1, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
EYE_PATCH = {"id": "846162", "name": "서울 안대 플러스(돌출형)", "price_vnd": 70000, "status": "판매중", "in_stock": True, "stock": 20, "category_name": "안약/안연고/안대(렌즈세척제포함)"}
ESROBAN = {"id": "2149163", "name": "에스로반 연고 10g", "price_vnd": 90000, "status": "판매중", "in_stock": True, "stock": 10, "category_name": "약성분연고및크림/무좀약/비판텐제품"}
INPLA = {"id": "2147941", "name": "인플라정  1박스 10정 (소염제)", "price_vnd": 100000, "status": "판매중", "in_stock": True, "stock": 10, "category_name": "진통해열/소염제"}
COLD_COMBO = {"id": "3749435", "name": "코감기 콤보", "price_vnd": 280000, "status": "판매중", "in_stock": True, "stock": 12, "category_name": "감기/장염약 combo(일반의약품)"}
MOMSAL_COMBO = {"id": "2568735", "name": "몸살감기약 combo", "price_vnd": 315000, "status": "판매중", "in_stock": True, "stock": 10, "category_name": "감기/장염약 combo(일반의약품)"}

EYE_PRODUCTS = [
    OPTIMY, CIKLIN, SANCOVA, ROHTO_VITAMIN, ROHTO_LYCEE, ROHTO_DRYEYE, CUTIS, VISULAISE,
    ROHTO_DRY_AID, SANLEIN, SANLEIN_SINGLE, EYE_ANGEL, SYSTANE, NEODEX,
    ROHTO_MINERAL_STOPPED, ROHTO_NEW_STOPPED, LENS_SOLUTION, EYE_PATCH,
]
FATIGUE_IDS = ["4559496", "2288494", "2284683", "2284684", "3565846", "3789153"]
DRY_IDS = ["3565846", "2284686", "3329056", "3565847", "4613521", "2284684"]

UNRELATED_ITEMS = [
    {"name": "베타딘 목 스프레이 1병", "category_name": "기침,가래 목 감기약"},
    {"name": "타이레놀 500mg", "category_name": "진통해열/소염제"},
]


# ---------------------------------------------------------------------------
# 1) 미보유 특정 제품 가드 — 포괄적 증상·제형 질문은 절대 차단하지 않는다
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "message",
    [
        "눈안이 불편한데 넣을수 있는 안약이 있나요?",
        "눈이 좀 불편해요",
        "귀가 먹먹한데 넣는 약 있나요?",
        "속이 불편한데 먹을 수 있는 약 있나요?",
        "눈이 피로해요 안약 추천해주세요",
        "눈피로 안약 있나요?",
        "눈이 건조해요",
        "눈이 뻑뻑해요 안약 있나요?",
        "인공눈물 종류랑 Rohto 종류중에 증상에 맞는약 추천해줘",
        "인공눈물 있나요?",
        "눈옆에 상처났어요",
        "눈 근처 긁혀서 바를 연고 있나요?",
        "눈꺼풀 벗겨지고 따가워요",
    ],
)
def test_broad_symptom_and_formulation_queries_are_not_blocked_as_unavailable(message):
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request(
        message, UNRELATED_ITEMS, ["get_category_items", "search_menu"]
    ) is False


@pytest.mark.parametrize(
    "message",
    [
        "눈안이 불편한데 넣을수 있는 안약이 있나요?",
        "눈이 좀 불편해요",
        "귀가 먹먹한데 넣는 약 있나요?",
        "속이 불편한데 먹을 수 있는 약 있나요?",
    ],
)
def test_symptom_or_condition_query_true_for_broad_discomfort(message):
    assert ai_chat.is_symptom_or_condition_query(message) is True


@pytest.mark.parametrize(
    "message",
    ["졸피뎀 있나요?", "목앤스프레이 있나요?", "아모잘탄 있어요?", "타세놀 있어요?", "스틸녹스 있어요?", "게보린 있어요?"],
)
def test_actual_missing_product_questions_still_trigger_guard(message):
    assert ai_chat.is_symptom_or_condition_query(message) is False
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request(message, UNRELATED_ITEMS, ["search_menu"]) is True


# ---------------------------------------------------------------------------
# 2) 눈 증상 분류 · 상품 판별
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    ["눈이 피로해요 안약 추천해주세요", "눈피로 안약 있나요?", "눈이 피곤해요", "눈이 침침해요", "눈이 뻐근하고 안약 찾아요", "안약 종류에서 눈피로 이런증상에 넣는 안약 추천해줘"],
)
def test_eye_fatigue_query_detected(text):
    assert ai_chat.is_eye_fatigue_query(text) is True
    assert ai_chat.eye_symptom_kind(text) == "fatigue"


@pytest.mark.parametrize(
    "text",
    ["눈이 건조해요", "눈이 뻑뻑해요 안약 있나요?", "눈이 건조하고 뻑뻑해요", "안구건조에 좋은 안약 추천해줘", "눈에 불편감이 있어요"],
)
def test_eye_dry_query_detected(text):
    assert ai_chat.is_eye_dry_query(text) is True
    assert ai_chat.eye_symptom_kind(text) == "dry"


@pytest.mark.parametrize(
    "text",
    ["눈이 충혈됐어요", "눈 충혈됐어요", "눈이 가려워요", "눈이 충혈되고 가려워요", "눈 가려우면 어떤 약을 써요?"],
)
def test_eye_redness_query_detected_and_rohto_kind(text):
    assert ai_chat.is_eye_redness_query(text) is True
    assert ai_chat.eye_symptom_kind(text) == "redness"
    assert ai_chat.is_eye_symptom_unspecified_query(text) is False


@pytest.mark.parametrize("text", ["눈에 이물감 있어요", "눈이 이물감이 느껴져요", "눈에 이물질이 있는 느낌이에요"])
def test_eye_irritation_query_detected_and_rohto_kind(text):
    assert ai_chat.is_eye_irritation_query(text) is True
    assert ai_chat.eye_symptom_kind(text) == "irritation"
    assert ai_chat.is_eye_symptom_unspecified_query(text) is False


@pytest.mark.parametrize(
    "reply,symptom",
    [("충혈", "redness"), ("충혈됐어요", "redness"), ("이물감", "irritation"), ("이물감 있어요", "irritation"), ("건조해요", "dry"), ("불편감", "dry"), ("피곤해요", "fatigue")],
)
def test_eye_followup_symptom_inherits_eye_context(reply, symptom):
    # 눈 포괄 질문('눈안이 불편해요') 뒤의 짧은 증상 답변도 앞선 눈 문맥을 이어받아 분류된다.
    context = "눈안이 불편해요"
    assert ai_chat.eye_symptom_kind(reply, context) == symptom


def test_eye_redness_and_irritation_are_distinct_from_broad_ask_back():
    # 포괄 '눈안이 불편해요'는 기존대로 먼저 증상을 되묻고
    assert ai_chat.eye_symptom_kind("눈안이 불편해요") == ""
    assert ai_chat.is_eye_symptom_unspecified_query("눈안이 불편해요") is True
    # 충혈·이물감은 구체 증상이므로 되묻지 않고 로토(Rohto) 계열로 간다
    assert ai_chat.is_eye_symptom_unspecified_query("눈이 충혈됐어요") is False
    assert ai_chat.is_eye_symptom_unspecified_query("눈에 이물감 있어요") is False


def test_eye_dry_and_fatigue_distinguish_rohto_products():
    # 눈 피로: 로토 계열 눈피로용 + 인공눈물 큐티스, 비줄라이즈
    for p in (SANCOVA, ROHTO_VITAMIN, ROHTO_LYCEE, ROHTO_DRYEYE, CUTIS, VISULAISE):
        assert ai_chat.is_eye_fatigue_product(p) is True, p["name"]
    # 다래끼·항생제 점안액·안대·렌즈 보존액·판매중지 로토는 눈 피로/건조 대상이 아니다
    for p in (OPTIMY, CIKLIN, NEODEX, EYE_PATCH, LENS_SOLUTION, ROHTO_MINERAL_STOPPED):
        assert ai_chat.is_eye_fatigue_product(p) is False, p["name"]
        assert ai_chat.is_eye_dry_product(p) is False, p["name"]
    # 눈 건조: 인공눈물 종류 + 건조용 로토
    for p in (CUTIS, SANLEIN, SANLEIN_SINGLE, EYE_ANGEL, SYSTANE, ROHTO_DRYEYE, ROHTO_DRY_AID):
        assert ai_chat.is_eye_dry_product(p) is True, p["name"]
    # 인공눈물 종류 판별
    for p in (CUTIS, SANLEIN, SANLEIN_SINGLE, EYE_ANGEL, SYSTANE):
        assert ai_chat.is_artificial_tear_product(p) is True, p["name"]
    assert ai_chat.is_artificial_tear_product(ROHTO_LYCEE) is False
    # 로토 계열 판별
    for p in (ROHTO_VITAMIN, ROHTO_LYCEE, ROHTO_DRYEYE, ROHTO_DRY_AID):
        assert ai_chat.is_rohto_product(p) is True, p["name"]
    assert ai_chat.is_rohto_product(CUTIS) is False


def test_eye_family_query_without_symptom_asks_back():
    msg = "인공눈물 종류랑 Rohto 종류중에 증상에 맞는약 추천해줘"
    assert ai_chat.is_eye_family_query(msg) is True
    assert ai_chat.eye_symptom_kind(msg) == ""
    assert ai_chat.is_eye_symptom_unspecified_query(msg) is True


def test_eye_family_query_inherits_previous_symptom_context():
    assert ai_chat.eye_symptom_kind("인공눈물 종류랑 Rohto 종류중에 증상에 맞는약 추천해줘", "눈이 피곤해요") == "fatigue"
    assert ai_chat.eye_symptom_kind("인공눈물 종류랑 Rohto 종류중에 증상에 맞는약 추천해줘", "눈이 건조해요") == "dry"


def test_broad_eye_discomfort_query_detected_and_stye_not_hijacked():
    assert ai_chat.is_broad_eye_discomfort_query("눈안이 불편한데 넣을수 있는 안약이 있나요?") is True
    assert ai_chat.is_eye_symptom_unspecified_query("눈안이 불편한데 넣을수 있는 안약이 있나요?") is True
    # 다래끼는 기존 다래끼 규칙 유지 — 눈 피로/건조/포괄 문의로 잡지 않는다
    assert ai_chat.is_stye_query("눈다래끼 났는데 약 있나요?") is True
    assert ai_chat.eye_symptom_kind("눈다래끼 났는데 약 있나요?") == ""
    assert ai_chat.is_eye_fatigue_query("다래끼 있나요?") is False


@pytest.mark.parametrize(
    "text",
    ["눈옆에 상처났어요", "눈 근처 긁혀서 바를 연고 있나요?", "눈꺼풀에 상처가 났어요", "눈가가 까져서 따가워요", "눈 옆이 찢어졌어요"],
)
def test_eye_area_wound_query_detected(text):
    assert ai_chat.is_eye_area_wound_query(text) is True
    assert ai_chat.eye_symptom_kind(text) == ""
    assert ai_chat.skin_damage_turn_mode(text) == ""  # 일반 피부 벗겨짐 규칙(에스로반·인플라정)보다 우선


@pytest.mark.parametrize(
    "text",
    ["눈이 따가워요", "눈이 충혈돼요", "포피 벗겨지고 따가워요", "눈이 건조해요", "다래끼 났어요", ""],
)
def test_eye_area_wound_query_false_for_other(text):
    assert ai_chat.is_eye_area_wound_query(text) is False


def test_neodex_and_cold_combo_product_predicates():
    assert ai_chat.is_neodex_product(NEODEX) is True
    assert ai_chat.is_neodex_product(ESROBAN) is False
    assert ai_chat.is_cold_combo_product(COLD_COMBO) is True
    assert ai_chat.is_cold_combo_product({"name": "코감기 combo"}) is True
    assert ai_chat.is_cold_combo_product(MOMSAL_COMBO) is False


# ---------------------------------------------------------------------------
# 3) 프롬프트 · 동적 힌트
# ---------------------------------------------------------------------------

def test_static_prompt_contains_broad_symptom_and_eye_rules():
    static = ai_chat.build_system_prompt()
    assert "## 포괄적 증상 문의 — 먼저 구체 증상 되묻기 (미보유 안내 금지)" in static
    assert "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요." in static
    assert "되묻는 문구에는 특정 제품명·브랜드명을 미리 넣지 말고 증상만 물어보세요." in static
    assert "## 눈 안약 규칙 — 눈 피로·건조·불편감·충혈·가려움·이물감 (로토(Rohto) · 인공눈물 종류) · 눈 옆·눈가 상처 (네오덱스 안연고)" in static
    assert "V.Rohto Lycee V. 론토 리세(충혈·가려움·눈의 피로)를 최우선 1순위로" in static
    assert "눈 건조·뻑뻑·불편감: 인공눈물 종류" in static and "항상 최우선(1순위)으로 먼저 추천" in static
    assert "네오덱스 안연고 5g (유통기한 2027-04-22)" in static
    assert "코감기 콤보" in static


def test_prompt_broad_eye_query_adds_ask_back_hint():
    prompt = ai_chat.build_system_prompt(user_message="눈안이 불편한데 넣을수 있는 안약이 있나요?")
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의 (구체 증상 먼저 되묻기 · 미보유 안내 금지)" in prompt
    assert "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요." in prompt
    assert "절대 \"저희 약국에는 해당 약이 없습니다.\"라고 답하지 마세요" in prompt
    # 되묻기 힌트에는 제품명·브랜드명이 미리 노출되지 않는다.
    hint = ai_chat.EYE_EMPTY_SYMPTOM_TURN_HINT
    for name in ("인공눈물", "로토", "Rohto"):
        assert name not in hint
    assert "인공눈물이나 로토" not in prompt and "인공눈물·로토 제품" not in prompt


def test_prompt_family_query_without_symptom_adds_ask_back_hint():
    prompt = ai_chat.build_system_prompt(user_message="인공눈물 종류랑 Rohto 종류중에 증상에 맞는약 추천해줘")
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의 (구체 증상 먼저 되묻기 · 미보유 안내 금지)" in prompt
    assert "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요." in prompt
    assert "눈 안약 종류만 말하고 어떤 증상인지 말하지 않았습니다." in prompt
    hint = ai_chat.EYE_EMPTY_SYMPTOM_TURN_HINT
    for name in ("인공눈물", "로토", "Rohto"):
        assert name not in hint


@pytest.mark.parametrize("message", ["눈이 피로해요 안약 추천해주세요", "눈피로 안약 있나요?"])
def test_prompt_eye_fatigue_adds_rohto_and_artificial_tear_hint(message):
    prompt = ai_chat.build_system_prompt(user_message=message)
    assert "## 이번 손님 메시지 — 눈 피로 증상 안약 문의 (로토(Rohto) 계열 · 인공눈물 중 눈 피로용)" in prompt
    assert "산코바 5ml" in prompt and "V.ROHTO vitamin V.로토 비타민" in prompt
    assert "인공눈물 큐티스 1병 15ml" in prompt
    assert "V.Rohto New·V.Rohto Mineral Tear·V.Rohto antibacterial" in prompt


@pytest.mark.parametrize("message", ["눈이 건조해요", "눈이 뻑뻑해요 안약 있나요?", "눈에 불편감이 있어요"])
def test_prompt_eye_dry_adds_artificial_tear_and_dry_rohto_hint(message):
    prompt = ai_chat.build_system_prompt(user_message=message)
    assert "## 이번 손님 메시지 — 눈 건조·뻑뻑·불편감 증상 안약 문의 (인공눈물 종류 최우선)" in prompt
    assert "인공눈물 큐티스 1병 15ml" in prompt
    assert "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%)" in prompt
    assert "V.Rohto Dryeye V.로토 드라이" in prompt
    assert "로토 드라이 에이드 ROHTO 10ml" in prompt
    assert "인공눈물 종류를 최우선(1순위)으로 추천" in prompt
    assert "인공눈물보다 먼저 추천하지 마세요" in prompt


@pytest.mark.parametrize("message", ["눈이 충혈됐어요", "눈 충혈됐어요", "눈이 가려워요"])
def test_prompt_eye_redness_adds_rohto_lycee_first_hint(message):
    prompt = ai_chat.build_system_prompt(user_message=message)
    assert "## 이번 손님 메시지 — 눈 충혈·가려움 증상 안약 문의 (로토(Rohto) 계열 · V.Rohto Lycee 최우선)" in prompt
    assert "V.Rohto Lycee V. 론토 리세(충혈·가려움·눈의 피로)를 최우선 1순위로" in prompt
    assert "V.ROHTO vitamin V.로토 비타민" in prompt
    assert "V.Rohto Dryeye V.로토 드라이" in prompt
    assert "로토 드라이 에이드 ROHTO 10ml" in prompt
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의" not in prompt


@pytest.mark.parametrize("message", ["눈에 이물감 있어요", "눈이 이물감이 느껴져요"])
def test_prompt_eye_irritation_adds_rohto_hint(message):
    prompt = ai_chat.build_system_prompt(user_message=message)
    assert "## 이번 손님 메시지 — 눈 이물감 증상 안약 문의 (로토(Rohto) 계열)" in prompt
    assert "V.Rohto Dryeye V.로토 드라이" in prompt
    assert "로토 드라이 에이드 ROHTO 10ml" in prompt
    assert "V.Rohto Lycee V. 론토 리세" in prompt
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의" not in prompt


@pytest.mark.parametrize("reply,header", [("충혈", "눈 충혈·가려움 증상 안약 문의"), ("이물감", "눈 이물감 증상 안약 문의"), ("건조해요", "눈 건조·뻑뻑·불편감 증상 안약 문의")])
def test_prompt_eye_followup_after_broad_query_adds_symptom_hint(reply, header):
    prompt = ai_chat.build_system_prompt(user_message=reply, symptom_context="눈안이 불편해요")
    assert header in prompt
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의" not in prompt


@pytest.mark.parametrize("message", ["눈옆에 상처났어요", "눈 근처 긁혀서 바를 연고 있나요?"])
def test_prompt_eye_area_wound_adds_neodex_hint(message):
    prompt = ai_chat.build_system_prompt(user_message=message)
    assert "## 이번 손님 메시지 — 눈 옆·눈가 상처 문의 (네오덱스 안연고 우선)" in prompt
    assert "네오덱스 안연고 5g (유통기한 2027-04-22)" in prompt
    assert "이번 손님 메시지 — 피부 벗겨짐" not in prompt


def test_prompt_stye_rule_not_hijacked_by_eye_rules():
    prompt = ai_chat.build_system_prompt(user_message="눈다래끼 났는데 약 있나요?")
    assert "## 이번 손님 메시지 — 다래끼(눈다래끼) 문의 (배노신캡슐 · 옵티마이 · 시크린원 점안액)" in prompt
    assert "이번 손님 메시지 — 눈 피로" not in prompt
    assert "이번 손님 메시지 — 눈 건조" not in prompt
    assert "이번 손님 메시지 — 눈 옆·눈가 상처" not in prompt


def test_prompt_cold_nose_hint_includes_cold_combo():
    prompt = ai_chat.build_system_prompt(user_message="콧물 나고 재채기해요")
    assert "코감기 콤보" in prompt
    assert "감기/장염약 combo(일반의약품)" in prompt


# ---------------------------------------------------------------------------
# 4) select_product_cards · recovery_categories_for_turn
# ---------------------------------------------------------------------------

def test_select_cards_eye_fatigue_guarantees_rohto_and_cutis_cards():
    reply = "눈이 피로할 때는 산코바 5ml와 V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)를 추천해요."
    for msg in ("눈이 피로해요 안약 추천해주세요", "눈피로 안약 있나요?"):
        cards = ai_chat.select_product_cards(
            EYE_PRODUCTS + [ROHTO_MINERAL_STOPPED, ROHTO_NEW_STOPPED], reply, user_message=msg
        )
        ids = [c["id"] for c in cards]
        assert set(ids) == set(FATIGUE_IDS), (msg, ids)
        # 옵티마이·시크린원(다래끼 규칙)·판매중지 로토·렌즈 보존액·안대는 빠진다
        for excluded in ("2150495", "2459099", "2284675", "2284681", "3868495", "846162"):
            assert excluded not in ids
        assert ids[0] == "4559496"  # 답변에 언급된 산코바가 맨 앞


def test_select_cards_eye_dry_guarantees_artificial_tears_and_dry_rohto():
    reply = "눈이 건조할 때는 인공눈물을 추천해요."
    cards = ai_chat.select_product_cards(EYE_PRODUCTS, reply, user_message="눈이 건조해요")
    ids = [c["id"] for c in cards]
    assert set(ids) == set(DRY_IDS), ids
    assert "3565846" in ids and "2284686" in ids  # 인공눈물 큐티스 · 산레인
    assert "2284684" in ids  # 건조용 로토 (V.Rohto Dryeye)
    assert "2150495" not in ids and "2459099" not in ids


def test_select_cards_eye_dry_for_buddy_query_returns_artificial_tears_first():
    cards = ai_chat.select_product_cards(EYE_PRODUCTS, "재고 있는 인공눈물을 추천해요.", user_message="눈이 뻑뻑해요 안약 있나요?")
    assert cards[0]["id"] == "3565846"  # 인공눈물 큐티스가 앞


def test_select_cards_eye_dry_puts_all_artificial_tears_before_dry_rohto():
    # 건조·뻑뻑·불편감 → 인공눈물 종류가 항상 앞순위(5종), 건조용 로토는 그다음.
    for msg in ("눈이 건조해요", "눈이 뻑뻑해요", "눈에 불편감이 있어요"):
        for reply in ("인공눈물을 추천해요.", "V.Rohto Dryeye V.로토 드라이와 인공눈물 큐티스 1병 15ml를 추천해요."):
            cards = ai_chat.select_product_cards(EYE_PRODUCTS, reply, user_message=msg)
            ids = [c["id"] for c in cards]
            assert ids[:5] == ["3565846", "2284686", "3329056", "3565847", "4613521"], (msg, reply, ids)
            assert "2284684" in ids[5:], (msg, reply, ids)  # 건조용 로토는 인공눈물 다음
            assert ids[5] == "2284684"


def test_select_cards_eye_dry_keeps_tears_first_even_if_reply_mentions_dry_rohto_only():
    cards = ai_chat.select_product_cards(EYE_PRODUCTS, "로토 드라이 에이드 ROHTO 10ml를 추천해요.", user_message="눈이 건조해요")
    ids = [c["id"] for c in cards]
    assert ids[:5] == ["3565846", "2284686", "3329056", "3565847", "4613521"], ids
    assert "4378262" in ids  # 답변에 언급된 건조용 로토도 카드로 포함
    assert len(ids) == 6


@pytest.mark.parametrize("message", ["눈이 충혈됐어요", "눈 충혈됐어요", "눈이 가려워요"])
def test_select_cards_eye_redness_returns_rohto_with_lycee_first(message):
    cards = ai_chat.select_product_cards(
        EYE_PRODUCTS + [ROHTO_MINERAL_STOPPED, ROHTO_NEW_STOPPED],
        "눈이 충혈될 때는 V.Rohto Lycee V. 론토 리세를 추천해요.",
        user_message=message,
    )
    ids = [c["id"] for c in cards]
    assert ids[0] == "2284683", ids  # V.Rohto Lycee 최우선 1순위
    assert ids == ["2284683", "2288494", "2284684", "4378262"], ids
    for excluded in ("2284675", "2284681", "4559496", "3565846", "3789153", "2150495", "2459099"):
        assert excluded not in ids, ids


@pytest.mark.parametrize("message", ["눈에 이물감 있어요", "눈이 이물감이 느껴져요"])
def test_select_cards_eye_irritation_returns_rohto_only(message):
    cards = ai_chat.select_product_cards(
        EYE_PRODUCTS + [ROHTO_MINERAL_STOPPED, ROHTO_NEW_STOPPED],
        "이물감에는 V.Rohto Dryeye V.로토 드라이를 추천해요.",
        user_message=message,
    )
    ids = [c["id"] for c in cards]
    assert ids == ["2284684", "4378262", "2284683", "2288494"], ids
    for excluded in ("2284675", "2284681", "4559496", "3565846", "3789153", "2150495", "2459099"):
        assert excluded not in ids, ids


def test_select_cards_eye_area_wound_returns_neodex_only_over_skin_ointment():
    products = EYE_PRODUCTS + [ESROBAN, INPLA]
    for msg in ("눈옆에 상처났어요", "눈 근처 긁혀서 바를 연고 있나요?"):
        cards = ai_chat.select_product_cards(
            products, "에스로반 연고 10g과 인플라정  1박스 10정 (소염제)을 추천해요.", user_message=msg
        )
        assert [c["id"] for c in cards] == ["2150502"], (msg, cards)
        assert cards[0]["name"] == "네오덱스 안연고 5g (유통기한 2027-04-22)"


def test_select_cards_ask_back_question_returns_no_cards():
    reply = (
        "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 "
        "어떤 증상인지 알려주세요."
    )
    assert "인공눈물" not in reply and "로토" not in reply and "Rohto" not in reply
    assert ai_chat.select_product_cards(EYE_PRODUCTS, reply, user_message="눈안이 불편한데 넣을수 있는 안약이 있나요?") == []


def test_recovery_categories_for_eye_and_wound_queries():
    assert ai_chat.recovery_categories_for_turn("눈이 피로해요 안약 추천해주세요") == [ai_chat.EYE_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("눈피로 안약 있나요?") == [ai_chat.EYE_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("눈이 건조해요") == [ai_chat.EYE_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("눈옆에 상처났어요") == [ai_chat.EYE_CATEGORY_NAME]
    assert ai_chat.recovery_categories_for_turn("눈 근처 긁혀서 바를 연고 있나요?") == [ai_chat.EYE_CATEGORY_NAME]
    # 눈가 상처라도 일반 피부 연고 카테고리(에스로반)를 보강하지 않는다
    assert ai_chat.recovery_categories_for_turn("눈 근처 긁혀서 바를 연고 있나요?") != [ai_chat.SKIN_OINTMENT_CATEGORY_NAME]


def test_severe_symptom_button_hidden_for_eye_area_wound():
    cards = [{"id": "2150502", "name": NEODEX["name"], "category_name": NEODEX["category_name"]}]
    assert ai_chat.should_show_severe_symptom_button(
        "눈 근처 긁혀서 바를 연고 있나요?", cards, "네오덱스 안연고 5g (유통기한 2027-04-22)를 추천해요."
    ) is False


# ---------------------------------------------------------------------------
# 5) /api/chat 통합
# ---------------------------------------------------------------------------

def test_chat_broad_eye_query_not_blocked_and_asks_back(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(
            "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 "
            "어떤 증상인지 알려주세요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈안이 불편한데 넣을수 있는 안약이 있나요?")).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    assert "해당 약이 없습니다" not in data["reply"]
    assert "눈 안이 어떤 식으로 불편하신가요?" in data["reply"]
    assert "인공눈물" not in data["reply"] and "로토" not in data["reply"] and "Rohto" not in data["reply"]
    assert data["products"] == []
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의 (구체 증상 먼저 되묻기 · 미보유 안내 금지)" in system
    assert "## 포괄적 증상 문의 — 먼저 구체 증상 되묻기 (미보유 안내 금지)" in system
    for name in ("인공눈물", "로토", "Rohto"):
        assert name not in ai_chat.EYE_EMPTY_SYMPTOM_TURN_HINT


def test_chat_family_query_without_symptom_asks_back(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(
            "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 "
            "어떤 증상인지 알려주시면 맞는 안약을 추천해 드릴게요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("인공눈물 종류랑 Rohto 종류중에 증상에 맞는약 추천해줘")).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    assert "해당 약이 없습니다" not in data["reply"]
    assert data["products"] == []
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 불편 포괄 문의 (구체 증상 먼저 되묻기 · 미보유 안내 금지)" in system
    assert "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요." in system


@pytest.mark.parametrize("message", ["눈이 피로해요 안약 추천해주세요", "눈피로 안약 있나요?"])
def test_chat_eye_fatigue_query_returns_rohto_and_cutis_cards(client, install_fake, stub_dk, message):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": ai_chat.EYE_CATEGORY_NAME})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "눈이 피로하실 때는 산코바 5ml, V.ROHTO vitamin V.로토 비타민 (유통기한 2029-07-15), "
            "인공눈물 큐티스 1병 15ml를 추천해요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    ids = [c["id"] for c in data["products"]]
    assert ids, data["products"]
    for expected in FATIGUE_IDS:
        assert expected in ids, data["products"]
    assert "2150495" not in ids and "2459099" not in ids
    assert "2284675" not in ids and "2284681" not in ids
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 피로 증상 안약 문의 (로토(Rohto) 계열 · 인공눈물 중 눈 피로용)" in system


def test_chat_eye_fatigue_recovers_eye_cards_when_model_omits_tools(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([TextBlock("눈이 피로하실 때는 재고 있는 눈 피로용 안약을 추천드려요. 상품 카드의 [담기]를 눌러 주세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈피로 안약 있나요?")).json()
    assert data["ok"] is True
    assert any(c[0] == "get_category_items" and ai_chat.EYE_CATEGORY_NAME in c[1] for c in stub_dk.calls)
    ids = [c["id"] for c in data["products"]]
    for expected in FATIGUE_IDS:
        assert expected in ids, data["products"]


@pytest.mark.parametrize("message", ["눈이 건조해요", "눈이 뻑뻑해요 안약 있나요?"])
def test_chat_eye_dry_query_returns_artificial_tear_and_dry_rohto_cards(client, install_fake, stub_dk, message):
    install_fake([
        FakeResponse([TextBlock("눈이 건조하거나 뻑뻑할 때는 인공눈물 종류를 추천드려요. 상품 카드의 [담기]를 눌러 주세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    ids = [c["id"] for c in data["products"]]
    for expected in DRY_IDS:
        assert expected in ids, data["products"]
    assert "2150495" not in ids and "2459099" not in ids


@pytest.mark.parametrize("message", ["눈옆에 상처났어요", "눈 근처 긁혀서 바를 연고 있나요?"])
def test_chat_eye_area_wound_query_returns_neodex_card(client, install_fake, stub_dk, message):
    fake = install_fake([
        FakeResponse([TextBlock(
            "눈 옆 상처에는 네오덱스 안연고 5g (유통기한 2027-04-22)을 추천해요. "
            "사용 전 약사 확인 후 사용하시는 게 안전해요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    ids = [c["id"] for c in data["products"]]
    assert ids == ["2150502"], data["products"]
    assert data["products"][0]["name"] == "네오덱스 안연고 5g (유통기한 2027-04-22)"
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 옆·눈가 상처 문의 (네오덱스 안연고 우선)" in system


def test_chat_eye_area_wound_overrides_generic_skin_ointment_choice(client, install_fake, stub_dk):
    """모델이 피부 연고 규칙대로 에스로반만 조회・언급해도 눈 옆 상처면 네오덱스 안연고 카드로 보장한다."""
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": ai_chat.SKIN_OINTMENT_CATEGORY_NAME})], stop_reason="tool_use"),
        FakeResponse([TextBlock("상처에는 에스로반 연고 10g을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈 근처 긁혀서 바를 연고 있나요?")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids == ["2150502"], data["products"]
    assert any(c[0] == "search_products" and "네오덱스" in str(c[1]) for c in stub_dk.calls)


def test_chat_eye_redness_returns_rohto_lycee_first_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock("눈이 충혈될 때는 V.Rohto Lycee V. 론토 리세를 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈 충혈됐어요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids[0] == "2284683", ids
    assert "3565846" not in ids and "4559496" not in ids
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 충혈·가려움 증상 안약 문의 (로토(Rohto) 계열 · V.Rohto Lycee 최우선)" in system


def test_chat_eye_irritation_returns_rohto_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock("눈에 이물감이 있을 때는 V.Rohto Dryeye V.로토 드라이를 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈에 이물감 있어요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids and all(i in ("2284683", "2288494", "2284684", "4378262") for i in ids), ids
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 이물감 증상 안약 문의 (로토(Rohto) 계열)" in system


def test_chat_eye_followup_after_broad_query_recommends_rohto(client, install_fake, stub_dk):
    """'눈안이 불편해요' → 증상 되묻기 → '충혈' 답변 시 로토(Rohto) 계열(V.Rohto Lycee 1순위) 카드 보장."""
    messages = [
        {"role": "user", "content": "눈안이 불편해요"},
        {"role": "assistant", "content": "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요."},
        {"role": "user", "content": "충혈"},
    ]
    fake = install_fake([
        FakeResponse([TextBlock("충혈에는 V.Rohto Lycee V. 론토 리세를 추천해요.")]),
    ])
    data = client.post("/api/chat", json={"messages": messages}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids[0] == "2284683", ids
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 충혈·가려움 증상 안약 문의 (로토(Rohto) 계열 · V.Rohto Lycee 최우선)" in system


def test_chat_eye_followup_irritation_after_broad_query_recommends_rohto(client, install_fake, stub_dk):
    messages = [
        {"role": "user", "content": "눈안이 불편해요"},
        {"role": "assistant", "content": "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요."},
        {"role": "user", "content": "이물감"},
    ]
    fake = install_fake([
        FakeResponse([TextBlock("눈 이물감에는 V.Rohto Dryeye V.로토 드라이를 추천해요.")]),
    ])
    data = client.post("/api/chat", json={"messages": messages}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids and ids[0] == "2284684", ids
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 이물감 증상 안약 문의 (로토(Rohto) 계열)" in system


def test_chat_eye_followup_dry_after_broad_query_recommends_artificial_tears_first(client, install_fake, stub_dk):
    messages = [
        {"role": "user", "content": "눈안이 불편해요"},
        {"role": "assistant", "content": "눈 안이 어떤 식으로 불편하신가요? 피로·건조·충혈·가려움·눈곱·이물감·통증 중 어떤 증상인지 알려주세요."},
        {"role": "user", "content": "건조해요"},
    ]
    fake = install_fake([
        FakeResponse([TextBlock("눈이 건조할 때는 인공눈물 큐티스 1병 15ml를 추천해요.")]),
    ])
    data = client.post("/api/chat", json={"messages": messages}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids[:5] == ["3565846", "2284686", "3329056", "3565847", "4613521"], ids
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 눈 건조·뻑뻑·불편감 증상 안약 문의 (인공눈물 종류 최우선)" in system


def test_chat_cold_nose_query_includes_cold_combo_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(
            "콧물·재채기·코막힘에는 캐롤비B 노즈 한박스 10캡슐, 콘택 콜드 1박스 10캡슐, 코감기 콤보를 함께 추천해요. "
            "상품 카드의 [담기]를 눌러 주세요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("콧물 나고 재채기해요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "3749435" in ids, data["products"]  # 코감기 콤보
    assert "2149110" in ids  # 콘택 콜드
    for expected in ("4615369", "3625873", "2149111", "2257683", "2257848"):
        assert expected in ids, data["products"]
    assert "3565848" not in ids  # 판매중지 모드코S노즈 제외
    assert len(ids) == 7, ids
    system = fake.messages.calls[0]["system"]
    assert "코감기 콤보" in system


def test_chat_missing_specific_product_still_blocked(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "졸피뎀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("졸피뎀은 매장에 없어요. 대신 타이레놀 500mg이 있어요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("졸피뎀 있나요?")).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.NOT_AVAILABLE_MESSAGE
    assert data["products"] == []


def test_cold_combo_query_detected():
    assert ai_chat.is_cold_combo_query("코감기 comb도 같이 추천해줘") is True
    assert ai_chat.is_cold_combo_query("코감기 콤보도 같이 추천해줘") is True
    assert ai_chat.is_cold_combo_query("코감기 콤보 있어요?") is True
    assert ai_chat.is_cold_combo_query("콧물 나고 재채기해요") is False
    assert ai_chat.is_cold_combo_query("몸살감기약 combo 있어요?") is False
    assert ai_chat.recovery_categories_for_turn("코감기 comb도 같이 추천해줘") == [
        ai_chat.COLD_RHINITIS_CATEGORY_NAME, ai_chat.MOMSAL_COMBO_CATEGORY_NAME,
    ]
    assert "코감기 콤보" in ai_chat.build_system_prompt(user_message="코감기 comb도 같이 추천해줘")


def test_chat_cold_combo_followup_includes_cold_combo_card(client, install_fake, stub_dk):
    messages = [
        {"role": "user", "content": "콧물 나고 재채기해요"},
        {"role": "assistant", "content": "콧물·재채기에는 캐롤비B 노즈 한박스 10캡슐을 추천해요."},
        {"role": "user", "content": "코감기 comb도 같이 추천해줘"},
    ]
    fake = install_fake([
        FakeResponse([TextBlock("코감기 콤보도 함께 추천해요. 콘택 콜드 1박스 10캡슐, 캐롤비B 노즈 한박스 10캡슐도 있어요.")]),
    ])
    data = client.post("/api/chat", json={"messages": messages}).json()
    assert data["ok"] is True
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    ids = [c["id"] for c in data["products"]]
    assert "3749435" in ids, data["products"]  # 코감기 콤보
    assert "2149110" in ids  # 콘택 콜드
    assert len(ids) == 7, ids
    system = fake.messages.calls[0]["system"]
    assert "코감기 콤보" in system
