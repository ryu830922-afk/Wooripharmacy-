# -*- coding: utf-8 -*-
"""렌즈(콘택트렌즈) 착용 문맥 — Sanlein(산레인) 전 제품 추천 제외 규칙 회귀 테스트.

배달K 공개 API 실시간 확인 (2026-12-22, shop 7537, 카테고리 "안약/안연고/안대(렌즈세척제포함)" id 52706):
- Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (id 3329056, 130,000동, 재고 9) — 메뉴 설명 없음.
  사장님 확인("이거는 렌즈착용시 넣으면 안되는거야") → 렌즈 착용 문맥에서 절대 추천 금지.
- Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (id 2284686, 75,000동, 재고 7)
  — 메뉴 설명 "콘택트렌즈를 사용 가능"이지만 사장님 확인("렌즈 사용 안된대") → 병 제품도 렌즈 착용 문맥에서 제외.
- 메뉴 설명에 렌즈 착용 가능이 명시된 제품(4종):
  인공눈물 큐티스(하드, 소프트렌즈 착용시에도 사용가능), 프렌즈 아이엔젤(모든렌즈 사용가능),
  시스테인 하이드레이션 SYSTANE HYDRATION(콘택트렌즈 착용자 사용 가능), 비줄라이즈 쿨링 &수딩 점안액(콘택트렌즈 착용자 사용 가능).
- 메뉴 설명(description)이 비어 있거나 렌즈 언급이 없는 제품: 산코바·로토 계열(V.ROHTO vitamin/Lycee/Dryeye·로토 드라이 에이드).
"""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, install_fake  # noqa: F401

EYE_CAT = "안약/안연고/안대(렌즈세척제포함)"
LENS_HINT_HEADER = "## 이번 손님 메시지 — 렌즈(콘택트렌즈) 착용 문맥 (Sanlein(산레인) 전 제품 절대 추천 금지)"
LENS_SAFE_PRODUCTS_LINE_PREFIX = "렌즈 착용 가능이 명시된 제품만 추천하세요:"
FORBIDDEN = "렌즈 착용 시에는 사용하시면 안 됩니다."


def _product(pid: str, name: str, price_vnd: int, description: str | None = None) -> dict:
    item = {
        "id": pid,
        "name": name,
        "price_vnd": price_vnd,
        "status": "판매중",
        "in_stock": True,
        "stock": 5,
        "category_name": EYE_CAT,
    }
    if description is not None:
        item["description"] = description
    return item


SANLEIN_SINGLE = _product(
    "3329056",
    "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31)",
    130000,
)
SANLEIN_BOTTLE = _product(
    "2284686",
    "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (유통기한 2028-01-15)",
    75000,
    "눈의통증, 안구건조,시야 흐림 / 1회 1방울을 1일 5~6회 눈에 점안합니다 / 콘택트렌즈를 사용 가능",
)
CUTIS = _product(
    "3565846",
    "인공눈물 큐티스 1병 15ml",
    100000,
    "하드, 소프트렌즈 착용시에도 사용가능 / 눈의 피로, 눈의건조, 눈의 침침함등에 사용 / 1회 2~3방울 , 1일 5~6회 점안",
)
EYE_ANGEL = _product(
    "3565847",
    "프렌즈 아이엔젤 1박스 30개입 ( 박스손상 있음 구매시 참고해주세요)",
    220000,
    "모든렌즈 사용가능 / 안구건조증, 자극감, 불쾌감을 일시적으로 완화시킴 / 필요시 증상이 있는 눈에 1~2방울 점안후 남은 액과 용기는 버립니다",
)
SYSTANE = _product(
    "4613521",
    "시스테인 하이드레이션 SYSTANE HYDRATION 10ml",
    260000,
    "콘택트렌즈 착용자 사용 가능 / 1회 1~2방울을 눈에 점안한다. / 시스테인 하이드레이션 점안액은 수분을 유지하여 보습 및 윤활 효과를 높이고, 오래 지속되는 증상 완화를 제공합니다. / 사용 대상 / 안구건조증 증상(작열감 및 자극)이 있는 사람, 소프트 콘택트렌즈를 착용하고 렌즈를 다시 적셔야 하는 사람.",
)
VISULAISE = _product(
    "3789153",
    "비줄라이즈 쿨링 &수딩 점안액 (유통기한 2027-10-31)",
    130000,
    "콘택트렌즈 착용자 사용 가능 / PH 밸런스 조절 / 눈의 건조함, 불편함, 피로감을 줄여주고 상쾌한 기분을 선사 / 필요시 증상이 있는 눈에 1~2방울 점안하세요",
)
SANCOVA = _product(
    "4559496",
    "산코바 5ml",
    65000,
    "눈의 피로를 빠르게 완화하고 눈에 필요한 시아노코발라민(비타민 B12)을 보충 / 하루 3~5회, 1~2방울씩 점안",
)
ROHTO_DRYEYE = _product(
    "2284684",
    "V.Rohto Dryeye V.로토 드라이 (유통기한 2028-06-01)",
    63000,
    "V.Rohto Dryeye 점안액은 인공 눈물을 보충하고 각막 표면을 윤활 및 보호하여 건조하고 피곤한 눈에 수분을 공급하여 안구 건조증을 효과적으로 완화시킵니다. / 1회 1~2방울을 눈에 점안한다.",
)
ROHTO_DRY_AID = _product(
    "4378262",
    "로토 드라이 에이드 ROHTO 10ml",
    115000,
    "성인 및 6세 이상 어린이 사용 가능 / 1회 1~2방울씩 점안 , 수회 점안가능 / 안구건조 증상 완화 / 최대 12시간 지속되는 보습 효과",
)
ROHTO_VITAMIN = _product(
    "2288494",
    "V.ROHTO vitamin V.로토 비타민 (유통기한 2029-07-15)",
    66000,
)
ROHTO_LYCEE = _product(
    "2284683",
    "V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)",
    63000,
    "눈의 충혈, 눈의 가려움증, 눈의 피로를 치료하고, 안질환을 예방하고, 눈의 염증을 예방합니다 / 1일 5~6회 각 눈에 2~3방울 점안합니다",
)
LENS_SOLUTION = _product("3868495", "리뉴 프레시 Renu 60ml, 렌즈 보존액", 95000)

ALL_EYE_PRODUCTS = [
    SANCOVA, ROHTO_VITAMIN, ROHTO_LYCEE, ROHTO_DRYEYE, ROHTO_DRY_AID, CUTIS, VISULAISE,
    SANLEIN_BOTTLE, SANLEIN_SINGLE, EYE_ANGEL, SYSTANE, LENS_SOLUTION,
]
LENS_SAFE_DRY_IDS = ["3565846", "3565847", "4613521", "3789153"]  # 큐티스·프렌즈 아이엔젤·SYSTANE·비줄라이즈 (렌즈 가능 명시 4종)


# ---------------------------------------------------------------------------
# 1) 렌즈 착용 문맥 판별 — 렌즈 용품(세척액·보존액·케이스) 구매와 구분
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "렌즈 꼈는데 넣을 수 있는 인공눈물 있나요?",
        "렌즈 꼈어요",
        "렌즈 끼고 있어요",
        "콘택트렌즈 착용 중이에요",
        "소프트렌즈 착용 중 눈 건조해요",
        "하드렌즈 끼는데 안약 추천해줘",
        "Sanlein 0.1% 일회용 렌즈 끼고 넣어도 되나요?",
        "contact lens 쓰고 있는데 안약",
    ],
)
def test_contact_lens_wear_context_detected(text):
    assert ai_chat.is_contact_lens_context(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "렌즈세척액 있나요?",
        "렌즈 세척액 추천해줘",
        "렌즈 보존액 60ml 주세요",
        "리뉴 프레시 렌즈 보존액 있어요?",
        "렌즈 케이스 있나요?",
        "렌즈 집게랑 렌즈통 주세요",
        "눈이 건조하고 뻑뻑해요",
        "인공눈물 있나요?",
        "",
    ],
)
def test_lens_accessory_purchase_and_other_text_not_lens_context(text):
    assert ai_chat.is_contact_lens_context(text) is False


def test_contact_lens_context_uses_previous_conversation_history():
    assert ai_chat.is_contact_lens_context("눈이 건조해요", "소프트렌즈 착용 중이에요") is True
    assert ai_chat.is_contact_lens_context("눈이 건조해요", "콘택트렌즈 끼고 있어요") is True
    # 앞선 대화가 렌즈 용품 구매뿐이면 착용 문맥이 아니다.
    assert ai_chat.is_contact_lens_context("눈이 건조해요", "렌즈세척액 있나요?") is False
    # 앞선 대화가 렌즈 착용 + 용품 구매여도 착용 문맥이다.
    assert ai_chat.is_contact_lens_context("렌즈 보존액도 주세요", "소프트렌즈 착용 중이에요") is True


def test_sanlein_product_and_lens_safe_product_predicates():
    # Sanlein(산레인) 전 제품 — 일회용(3329056)·병 제품(2284686) 모두 잡는다.
    assert ai_chat.is_sanlein_product(SANLEIN_SINGLE) is True
    assert ai_chat.is_sanlein_product(SANLEIN_BOTTLE) is True
    # 한글 상품명('산레인')만 있어도 Sanlein 제품으로 본다.
    assert ai_chat.is_sanlein_product({"name": "산레인 0.1% 점안액"}) is True
    assert ai_chat.is_sanlein_product(CUTIS) is False
    assert ai_chat.is_sanlein_product(LENS_SOLUTION) is False
    assert ai_chat.is_sanlein_product({}) is False
    # 메뉴 설명에 렌즈 착용 가능이 명시된 제품만 렌즈 안전으로 본다.
    # 단, Sanlein(산레인) 전 제품은 설명에 '콘택트렌즈를 사용 가능'이라고 적혀 있어도 무조건 렌즈 안전이 아니다.
    for item in (CUTIS, EYE_ANGEL, SYSTANE, VISULAISE):
        assert ai_chat.is_contact_lens_safe_product(item) is True, item["name"]
    assert "콘택트렌즈를 사용 가능" in SANLEIN_BOTTLE["description"]
    for item in (
        SANLEIN_SINGLE, SANLEIN_BOTTLE, ROHTO_DRYEYE, ROHTO_DRY_AID, ROHTO_LYCEE,
        ROHTO_VITAMIN, SANCOVA, LENS_SOLUTION,
    ):
        assert ai_chat.is_contact_lens_safe_product(item) is False, item["name"]
    # 눈에 넣는 점안액·인공눈물 판별 (안연고·안대·렌즈 보존액은 제외)
    for item in (CUTIS, EYE_ANGEL, SYSTANE, VISULAISE, SANLEIN_BOTTLE, SANLEIN_SINGLE, ROHTO_DRYEYE):
        assert ai_chat.is_eye_medication_product(item) is True, item["name"]
    assert ai_chat.is_eye_medication_product(LENS_SOLUTION) is False


# ---------------------------------------------------------------------------
# 2) 정적 프롬프트 · 동적 힌트
# ---------------------------------------------------------------------------

def _lens_safe_recommendation_line(hint_text: str) -> str:
    """힌트에서 '렌즈 착용 가능이 명시된 제품만 추천하세요:'가 적힌 한 줄만 뽑는다."""
    for line in hint_text.splitlines():
        if LENS_SAFE_PRODUCTS_LINE_PREFIX in line:
            return line
    raise AssertionError("렌즈 착용 가능 명시 제품 안내 줄이 힌트에 없습니다")


def test_static_prompt_contains_contact_lens_sanlein_all_products_rule():
    static = ai_chat.build_system_prompt()
    assert "렌즈(콘택트렌즈·소프트렌즈·하드렌즈) 착용 중 문의" in static
    # Sanlein(산레인) 전 제품 — 병 제품·일회용 모두 렌즈 착용 시 금지
    assert "Sanlein(산레인) 전 제품" in static
    assert "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%)" in static
    assert "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개)" in static
    assert "콘택트렌즈를 사용 가능" in static  # 설명에는 적혀 있어도 쓰면 안 된다고 안내
    assert ai_chat.CONTACT_LENS_FORBIDDEN_MESSAGE in static
    assert FORBIDDEN in static
    assert "절대 추천하거나 언급하지 마세요" in static
    assert "렌즈세척액·렌즈 보존액·렌즈 케이스처럼 렌즈 용품만 찾는 문의는 렌즈 착용 문맥이 아니므로" in static
    # 정적 프롬프트의 렌즈 가능 명시 제품 예시는 4종만 — Sanlein 산레인 병 제품은 빠졌다.
    assert "'콘택트렌즈 착용자 사용 가능' 시스테인 하이드레이션 SYSTANE HYDRATION·비줄라이즈 쿨링 &수딩 점안액)만 안전하게 추천하고" in static
    # 기존 눈 안약 규칙 헤더·문구는 그대로 유지된다.
    assert "## 눈 안약 규칙 — 눈 피로·건조·불편감·충혈·가려움·이물감 (로토(Rohto) · 인공눈물 종류) · 눈 옆·눈가 상처 (네오덱스 안연고)" in static
    # 일반(렌즈 미언급) 눈 건조 규칙에는 Sanlein 두 제품이 그대로 남아 있다.
    assert "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%), Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개)" in static


@pytest.mark.parametrize(
    "message",
    [
        "렌즈 꼈는데 넣을 수 있는 인공눈물 있나요?",
        "소프트렌즈 착용 중 눈 건조해요",
        "Sanlein 0.1% 일회용 렌즈 끼고 넣어도 되나요?",
    ],
)
def test_lens_wear_message_adds_contact_lens_turn_hint(message):
    prompt = ai_chat.build_system_prompt(user_message=message)
    assert LENS_HINT_HEADER in prompt
    assert "Sanlein 0.1% santen 점안액 일회용" in prompt
    assert "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%)" in prompt
    assert FORBIDDEN in prompt
    assert "절대 추천하거나 언급하지 마세요" in prompt
    assert "렌즈 착용 가능이 명시된 제품만 추천하세요" in prompt
    assert ai_chat.contact_lens_turn_hint(message) == ai_chat.CONTACT_LENS_TURN_HINT


def test_contact_lens_hint_recommends_only_four_lens_safe_products():
    hint = ai_chat.CONTACT_LENS_TURN_HINT
    # 힌트의 '렌즈 착용 가능이 명시된 제품' 목록에는 4종만 남는다(Sanlein 산레인 병 제품 제거).
    line = _lens_safe_recommendation_line(hint)
    for name in ("인공눈물 큐티스", "프렌즈 아이엔젤", "SYSTANE HYDRATION", "비줄라이즈"):
        assert name in line, line
    assert "Sanlein" not in line and "산레인" not in line, line
    # Sanlein(산레인) 전 제품은 절대 추천·언급 금지 대상으로 안내한다.
    assert "Sanlein(산레인) 전 제품" in hint
    assert "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%)" in hint
    assert "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개)" in hint
    assert FORBIDDEN in hint


def test_contact_lens_hint_follows_previous_message_context():
    prompt = ai_chat.build_system_prompt(user_message="눈이 건조해요", symptom_context="소프트렌즈 착용 중이에요")
    assert LENS_HINT_HEADER in prompt
    assert FORBIDDEN in prompt
    # 기존 눈 건조 힌트도 함께 붙는다.
    assert "## 이번 손님 메시지 — 눈 건조·뻑뻑·불편감 증상 안약 문의 (인공눈물 종류 최우선)" in prompt


def test_lens_accessory_purchase_does_not_add_contact_lens_hint():
    prompt = ai_chat.build_system_prompt(user_message="렌즈세척액 있나요?")
    assert LENS_HINT_HEADER not in prompt
    assert ai_chat.contact_lens_turn_hint("렌즈세척액 있나요?") == ""


# ---------------------------------------------------------------------------
# 3) select_product_cards — 렌즈 착용 문맥에서 Sanlein 일회용 결정론적 제외
# ---------------------------------------------------------------------------

def test_select_cards_lens_wear_artificial_tear_query_excludes_sanlein_single():
    msg = "렌즈 꼈는데 넣을 수 있는 인공눈물 있나요?"
    assert ai_chat.is_contact_lens_context(msg) is True
    reply = (
        "렌즈 착용 중에는 Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31), "
        "인공눈물 큐티스 1병 15ml, 프렌즈 아이엔젤 1박스 30개입 ( 박스손상 있음 구매시 참고해주세요), "
        "시스테인 하이드레이션 SYSTANE HYDRATION 10ml를 추천해요."
    )
    cards = ai_chat.select_product_cards(ALL_EYE_PRODUCTS, reply, user_message=msg)
    ids = [c["id"] for c in cards]
    assert "3329056" not in ids, ids
    assert "3565846" in ids and "3565847" in ids and "4613521" in ids, ids
    # 렌즈 착용 가능이 설명에 명시된 제품(4종)만 카드로 남는다 — Sanlein 병(2284686)도 제외.
    assert set(ids) <= {"3565846", "3565847", "4613521", "3789153"}, ids
    assert "2284686" not in ids, ids
    # 설명 없는 로토 계열·산코바는 카드로 붙지 않는다.
    for excluded in ("2284684", "4378262", "2284683", "2288494", "4559496"):
        assert excluded not in ids, ids


def test_select_cards_lens_wear_never_returns_sanlein_products_even_if_reply_mentions_only_them():
    msg = "렌즈 꼈는데 넣을 수 있는 인공눈물 있나요?"
    for reply in (
        "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31)이 있어요.",
        "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (유통기한 2028-01-15) 병 제품이 있어요.",
    ):
        cards = ai_chat.select_product_cards(ALL_EYE_PRODUCTS, reply, user_message=msg)
        ids = [c["id"] for c in cards]
        assert "3329056" not in ids, ids
        assert "2284686" not in ids, ids
        # 남는 카드가 있더라도 렌즈 착용 가능이 설명에 명시된 4종뿐이다.
        assert set(ids) <= {"3565846", "3565847", "4613521", "3789153"}, ids


def test_select_cards_soft_lens_dry_eye_excludes_sanlein_products_and_unmarked_products():
    msg = "소프트렌즈 착용 중 눈 건조해요"
    assert ai_chat.is_contact_lens_context(msg) is True
    assert ai_chat.eye_symptom_kind(msg) == "dry"
    reply = (
        "눈이 건조할 때는 인공눈물 큐티스 1병 15ml, Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (유통기한 2028-01-15), "
        "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31), "
        "프렌즈 아이엔젤 1박스 30개입 ( 박스손상 있음 구매시 참고해주세요), "
        "시스테인 하이드레이션 SYSTANE HYDRATION 10ml, V.Rohto Dryeye V.로토 드라이 (유통기한 2028-06-01)를 추천해요."
    )
    cards = ai_chat.select_product_cards(ALL_EYE_PRODUCTS, reply, user_message=msg)
    ids = [c["id"] for c in cards]
    assert "3329056" not in ids, ids
    assert "2284686" not in ids, ids  # Sanlein 산레인 병 제품도 렌즈 착용 시 제외
    # 인공눈물(렌즈 가능 명시 4종)만 우선순위대로 — 로토(설명 없음)·Sanlein 2종 제외
    assert ids == LENS_SAFE_DRY_IDS, ids
    assert ids == ["3565846", "3565847", "4613521", "3789153"], ids


def test_select_cards_direct_sanlein_single_question_with_lens_excludes_card():
    msg = "Sanlein 0.1% 일회용 렌즈 끼고 넣어도 되나요?"
    assert ai_chat.is_contact_lens_context(msg) is True
    # 금지 안내만 있는 답변에는 상품 카드가 붙지 않는다.
    assert ai_chat.select_product_cards(ALL_EYE_PRODUCTS, FORBIDDEN, user_message=msg) == []
    # 답변이 Sanlein 일회용을 이름으로 언급해도 그 카드(3329056)는 절대 붙지 않는다.
    cards = ai_chat.select_product_cards(
        ALL_EYE_PRODUCTS,
        "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31)은 렌즈 착용 시에는 사용하시면 안 됩니다.",
        user_message=msg,
    )
    ids = [c["id"] for c in cards]
    assert "3329056" not in ids, ids
    assert "2284686" not in ids, ids
    assert set(ids) <= {"3565846", "3565847", "4613521", "3789153"}, ids


def test_select_cards_direct_sanlein_bottle_question_with_lens_excludes_card_and_adds_forbidden_hint():
    msg = "Sanlein 산레인 0.1% 병 제품 렌즈 끼고 넣어도 되나요?"
    assert ai_chat.is_contact_lens_context(msg) is True
    # 금지 안내만 있는 답변에는 상품 카드가 붙지 않는다 (병 제품 카드 2284686 포함 0개).
    assert ai_chat.select_product_cards(ALL_EYE_PRODUCTS, FORBIDDEN, user_message=msg) == []
    # 답변이 Sanlein 산레인 병 제품을 이름으로 언급해도 그 카드(2284686)는 절대 붙지 않는다.
    cards = ai_chat.select_product_cards(
        ALL_EYE_PRODUCTS,
        "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (유통기한 2028-01-15)은 렌즈 착용 시에는 사용하시면 안 됩니다.",
        user_message=msg,
    )
    ids = [c["id"] for c in cards]
    assert "2284686" not in ids, ids
    assert "3329056" not in ids, ids
    assert set(ids) <= {"3565846", "3565847", "4613521", "3789153"}, ids
    # 동적 힌트 — 병 제품은 설명에 '콘택트렌즈를 사용 가능'이라고 적혀 있어도 금지, 4종만 추천
    hint = ai_chat.contact_lens_turn_hint(msg)
    assert hint == ai_chat.CONTACT_LENS_TURN_HINT
    assert "Sanlein(산레인) 전 제품" in hint
    assert "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%)" in hint
    assert FORBIDDEN in hint
    assert "Sanlein" not in _lens_safe_recommendation_line(hint)


def test_select_cards_multiturn_lens_context_from_previous_message_excludes_sanlein_single():
    cards = ai_chat.select_product_cards(
        ALL_EYE_PRODUCTS, "인공눈물을 추천해요.", user_message="눈이 건조해요", symptom_context="소프트렌즈 착용 중이에요"
    )
    ids = [c["id"] for c in cards]
    assert "3329056" not in ids, ids
    assert "2284686" not in ids, ids
    assert ids == LENS_SAFE_DRY_IDS, ids


def test_select_cards_lens_wear_redness_with_no_lens_safe_product_returns_no_cards():
    # 로토 계열(설명에 렌즈 언급 없음)은 렌즈 착용 문맥에서 카드로 붙지 않는다.
    cards = ai_chat.select_product_cards(
        ALL_EYE_PRODUCTS, "눈이 충혈될 때는 V.Rohto Lycee V. 론토 리세를 추천해요.", user_message="소프트렌즈 착용 중 눈이 충혈됐어요"
    )
    assert cards == [], [c["id"] for c in cards]


def test_select_cards_non_lens_dry_eye_keeps_sanlein_single_recommendation():
    """렌즈를 말하지 않은 일반 눈 건조 문의는 기존 규칙 그대로 Sanlein 일회용을 추천한다."""
    msg = "눈이 건조하고 뻑뻑해요"
    assert ai_chat.is_contact_lens_context(msg) is False
    prompt = ai_chat.build_system_prompt(user_message=msg)
    assert LENS_HINT_HEADER not in prompt
    assert "## 이번 손님 메시지 — 눈 건조·뻑뻑·불편감 증상 안약 문의 (인공눈물 종류 최우선)" in prompt
    cards = ai_chat.select_product_cards(ALL_EYE_PRODUCTS, "눈이 건조할 때는 인공눈물을 추천해요.", user_message=msg)
    ids = [c["id"] for c in cards]
    assert ids[:5] == ["3565846", "2284686", "3329056", "3565847", "4613521"], ids
    assert "2284684" in ids  # 건조용 로토도 기존처럼 포함
    # 일반 문의에서는 Sanlein(산레인) 두 제품(병 2284686·일회용 3329056) 모두 기존대로 추천된다.
    assert "2284686" in ids and "3329056" in ids


def test_select_cards_lens_solution_only_purchase_is_not_lens_wear_context():
    # '렌즈 보존액'만 찾는 문의는 착용 문맥이 아니므로 Sanlein 일회용을 제외하지 않는다.
    cards = ai_chat.select_product_cards(
        ALL_EYE_PRODUCTS, "리뉴 프레시 Renu 60ml, 렌즈 보존액이 있어요.", user_message="리뉴 프레시 렌즈 보존액 있어요?"
    )
    assert "3868495" in [c["id"] for c in cards]


def test_select_cards_lens_context_unrelated_symptom_keeps_normal_selection():
    # 렌즈 착용 문맥이 앞선 대화에 있어도 눈 안약 문의가 아니면 다른 증상 카드 선택은 기존대로 동작한다.
    tylenol = {
        "id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "status": "판매중",
        "in_stock": True, "stock": 12, "category_name": "진통해열/소염제",
    }
    cards = ai_chat.select_product_cards(
        [tylenol] + ALL_EYE_PRODUCTS, "타이레놀 500mg을 추천해요.",
        user_message="두통 있어요", symptom_context="소프트렌즈 착용 중이에요",
    )
    ids = [c["id"] for c in cards]
    assert "101" in ids, ids
    assert "3329056" not in ids, ids


# ---------------------------------------------------------------------------
# 4) /api/chat 통합 — 동적 힌트 전달 · 카드 제외
# ---------------------------------------------------------------------------

def test_chat_soft_lens_dry_eye_passes_contact_lens_hint_and_excludes_sanlein_single(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(
            "소프트렌즈 착용 중에는 인공눈물 큐티스 1병 15ml, 프렌즈 아이엔젤 1박스 30개입 ( 박스손상 있음 구매시 참고해주세요), "
            "시스테인 하이드레이션 SYSTANE HYDRATION 10ml를 추천해요. "
            "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31)은 렌즈 착용 시에는 사용하시면 안 됩니다."
        )]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "소프트렌즈 착용 중 눈 건조해요"}]}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "3329056" not in ids, ids
    assert set(LENS_SAFE_DRY_IDS) <= set(ids), ids
    system = fake.messages.calls[0]["system"]
    assert LENS_HINT_HEADER in system
    assert "Sanlein 0.1% santen 점안액 일회용" in system
    assert FORBIDDEN in system
    # 기존 눈 건조 힌트도 함께 전달된다.
    assert "## 이번 손님 메시지 — 눈 건조·뻑뻑·불편감 증상 안약 문의 (인공눈물 종류 최우선)" in system


def test_chat_direct_sanlein_single_lens_question_returns_no_product_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock("렌즈 착용 시에는 사용하시면 안 됩니다.")]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Sanlein 0.1% 일회용 렌즈 끼고 넣어도 되나요?"}]}).json()
    assert data["ok"] is True
    assert data["reply"] == "렌즈 착용 시에는 사용하시면 안 됩니다."
    assert data["products"] == []
    system = fake.messages.calls[0]["system"]
    assert LENS_HINT_HEADER in system
    assert FORBIDDEN in system
