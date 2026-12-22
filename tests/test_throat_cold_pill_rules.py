# -*- coding: utf-8 -*-
"""목감기 알약(정제·캡슐) 요청 — 메뉴 설명(description) 나이 확인 추천 · 조제약 제외 규칙.

- is_pill_form_request(): '알약', '알약으로', '정제', '캡슐' 등 알약 제형 요청 감지 ('조제약' 동반 시 예외)
- 목감기/기침/인후통/어린이 감기 문맥에서 알약 요청 → 목감기 코너(기침,가래 목 감기약)의
  판매중 알약(정제·캡슐·연질캡슐)만 조회하고, get_product_detail 메뉴 설명의 복용 가능 나이를
  확인해 손님(아이) 나이에 맞는 알약만 카드로 보장한다. (시럽·액상·스틱포·트로키·스프레이·가글 제외)
- 알약 요청 턴에서는 조제약(성인·어린이 조제약 모두)을 카드로 넣지 않는다. '증상이 심한 경우' 버튼도 False.
- 진행 문구('확인해 볼게요')만 남은 답변은 추천 카드의 상품명·가격·나이로 결정론적으로 보강한다.
"""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, _user_msg, install_fake  # noqa: F401


# ── 실제 배달K 메뉴(2026-12-22 조회) 설명 발췌) ─────────────────────────────
DESC_HUYTUBEN = (
    "만 15세 이상 및 성인: 1일 3회, 1회 2캡슐 식후 30분에 복용\n"
    "만 8세 이상~ 만 15세 미만: 1일 3회, 1회 1캡슐 식후 30분에 복용"
)
DESC_PANTEC = (
    "인후통, 기침, 가래 목감기약\n"
    "- 만 15세 이상 및 성인 : 1일 3회, 1회 2캡슐 식후 30분에 복용\n"
    "- 만 7세 초과~만 15세 미만: 1일 3회, 1회 1캡슐 식후 30분에 복용"
)
DESC_CEPHALEK = "성인 1일 3회, 1회 2캡슐\n7~14세 1일 3회, 1회 1캡슐 식전 또는 식간에 복용합니다"
DESC_MOGAPATEN = (
    "성인, 12세 이상 어린이 및 청소년 :1회 1알을 입안에서 서서히 녹여서 복용합니다\n"
    "필요시 3 ~ 6시간 간격으로 1일 최대 5개 복용합니다. 되도록이면 3개까지만 드시는 것을 권장"
)
DESC_CAROLVYB = "효과 빠른 비타민 B2 함유 감기약\n성인 및 15세 이상: 1일 3회, 1회 1캡슐, 식후 복용"
DESC_MODECOUGH = ""
DESC_MUCODYNE = (
    "거담제는 누런 콧물 및 가래를 묽게 하여 배출 할 수 있도록 합니다\n"
    "묽어진 점액 상태는 기침반사 및 코를 푸는 과정을 통해 제거되고 배출하기 쉽게 도와주는 약입니다"
)
DESC_COPU = "기침, 가래치료제\n1일 3~4회 식후 및 취침시에 복용합니다\n만 2세이상부터 복용가능"
DESC_STREPSILS = "캔디\n인후염, 목 불편할때 빨아드세요 (향균작용)\n2~3시간 간격 1회 1알 하루에 5개까지 복용가능"
DESC_PROSPAN_SYRUP = "기침, 가래 효과\n12세 이상 : 1일 3회, 1회 5ml 복용"
DESC_PROSPAN_CANDY = "기침, 가래 빨아먹는 캔디약"
DESC_HATITUX = (
    "기침 완화 , 가래 감소, 인후염 통증 완화, 인두염으로 인한 쉰 목소리, 기관지염 완화에 도움이 됩니다.\n"
    "완전히 녹을 때까지 빨거나 삼키기 전에 씹어 먹습니다.\n"
    "6세 이상 어린이는 1회 1정 x 3~4회/일 복용하세요.\n"
    "12세 이상 어린이는 1회 1정 x 5~6회/일 복용하세요. - 성인 1회 1정 x 6회/1일 복용하세요.\n"
    "성인 및 12세 이상 어린이: 1~2정 x 4회/일"
)


def _throat_item(pid: str, name: str, desc: str, price: int = 80000) -> dict:
    return {
        "id": pid,
        "name": name,
        "price_vnd": price,
        "price_text": f"{price:,}동",
        "status": "판매중",
        "in_stock": True,
        "is_sold_out": False,
        "orderable_now": True,
        "stock": 10,
        "stock_tracked": True,
        "category_id": "75755",
        "category_name": "기침,가래 목 감기약",
        "description": desc,
    }


HUYTUBEN = _throat_item("9001", "화이투벤 코프연질캡슐 1박스 10캡슐", DESC_HUYTUBEN, 80000)
PANTEC = _throat_item("9002", "판텍큐 코프플러스연질캡슐 (유통기한 2027-07-21)", DESC_PANTEC, 100000)
CEPHALEK = _throat_item("9003", "쎄파렉신  한박스 10캡슐", DESC_CEPHALEK, 100000)
MOGAPATEN = _throat_item("9004", "모가프텐 한박스 12정 ( 레몬맛)", DESC_MOGAPATEN, 100000)
CAROLVYB = _throat_item("9005", "캐롤비B 코프 한박스 10캡슐", DESC_CAROLVYB, 90000)
MODECOUGH = _throat_item("9006", "모드코프S 한박스 10캡슐", DESC_MODECOUGH, 80000)
MUCODYNE = _throat_item("9007", "뮤코다인캡슐 1박스 10캡슐(기관지염,천식,부비동염효과)", DESC_MUCODYNE, 100000)
COPU_SYRUP = _throat_item("9008", "코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!)", DESC_COPU, 120000)
STREPSILS = _throat_item("9009", "스트렙실 오리지널 트로키 Strepsils (1박스 24개)", DESC_STREPSILS, 38000)
PROSPAN_SYRUP = _throat_item("9010", "프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31)", DESC_PROSPAN_SYRUP, 100000)
PROSPAN_CANDY = _throat_item("9011", "프로스판 Prospan  캔디약(기침,가래) (유통기한 2027-10-31)", DESC_PROSPAN_CANDY, 90000)
HATITUX = _throat_item("9012", "인후염 및 인후통 캔디 Hati-tux 1봉지(10알)", DESC_HATITUX, 12000)
PROPOLIS_SPRAY = _throat_item("9013", "프로폴리스 스프레이 Propolis spray 30ml ( 만 6세 이상)", "", 110000)
BETADINE_SPRAY = _throat_item("9014", "베타딘 목 스프레이 Betadine 50ml (유통기한 2028-08-29)", "", 110000)
BETADINE_GARGLE = _throat_item("9015", "베타딘 가글 Betadine 125ml/병 (유통기한 2028-09-11)", "", 80000)
THROAT_ALL = [
    HUYTUBEN, PANTEC, CEPHALEK, MOGAPATEN, CAROLVYB, MODECOUGH, MUCODYNE,
    COPU_SYRUP, STREPSILS, PROSPAN_SYRUP, PROSPAN_CANDY, HATITUX,
    PROPOLIS_SPRAY, BETADINE_SPRAY, BETADINE_GARGLE,
]

ADULT_COMPOUNDED = {
    "id": "201",
    "name": "감기 조제약 (성인)",
    "price_vnd": 90000,
    "price_text": "90,000동",
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": None,
    "stock_tracked": False,
    "category_id": "1",
    "category_name": "증상별 조제약",
    "has_options": True,
}
CHILD_COMPOUNDED = {
    "id": "821760",
    "name": "감기약 1일 2회 아침/저녁 3일분 (L25)",
    "price_vnd": 250000,
    "price_text": "250,000동",
    "status": "판매중",
    "in_stock": True,
    "is_sold_out": False,
    "orderable_now": True,
    "stock": None,
    "stock_tracked": False,
    "category_id": "52909",
    "category_name": "어린이조제약(만3세이상~만15세미만)",
    "has_options": True,
}


# ---------------------------------------------------------------------------
# 1) 알약 제형 요청 감지 (is_pill_form_request)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "알약으로된약 없나요?",
        "알약으로 주세요",
        "알약 추천해줘",
        "정제 있어요?",
        "캡슐로 추천해줘",
        "어린이용 알약 없나요?",
        "조제약 말고 알약으로 주세요",  # 조제약을 부정하면서 알약을 찾는 말
    ],
)
def test_is_pill_form_request_true(text):
    assert ai_chat.is_pill_form_request(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "알약 추천했는데 조제약 추천하지마",  # '조제약'을 직접 함께 말하면 예외
        "목감기 조제약 원해요",
        "먹는약 있나요?",
        "감기약 추천해줘",
        "증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.",
        "",
    ],
)
def test_is_pill_form_request_false(text):
    assert ai_chat.is_pill_form_request(text) is False


def test_throat_cold_pill_turn_requires_throat_context():
    assert ai_chat.is_throat_cold_pill_turn("알약으로된약 없나요?", "7살 아이 목감기약 추천해줘") is True
    assert ai_chat.is_throat_cold_pill_turn("기침약 알약으로 주세요") is True
    assert ai_chat.is_throat_cold_pill_turn("알약으로된약 없나요?", "두통약 추천해줘") is False
    # 아이 문의인데 나이가 아직 없으면 나이 질문 규칙이 우선 → 알약 턴으로 보지 않는다
    assert ai_chat.is_throat_cold_pill_turn("어린이용 알약 없나요?") is False
    assert ai_chat.is_throat_cold_pill_turn("어린이용 알약 없나요?", "아이 목감기약 추천해줘") is False
    # '조제약'을 직접 함께 말하면 알약 턴이 아니다
    assert ai_chat.is_throat_cold_pill_turn("목감기 조제약 알약으로 주세요") is False


# ---------------------------------------------------------------------------
# 2) 나이 추출 · 메뉴 설명 나이 제한 파싱
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, age",
    [
        ("7살 아이 목감기약 추천해줘 알약으로된약 없나요?", 7),
        ("10살 아이 목감기약 추천해줘", 10),
        ("만 13세 아이가 목감기", 13),
        ("아홉 살 아이 감기약", 9),
        ("24개월 아이가 기침해요", 2),
        ("초1 아이 목감기", 7),
        ("초등학생 아이 목감기알약", 9),
        ("목감기약 추천해줘", None),
        ("", None),
    ],
)
def test_extract_customer_age(text, age):
    assert ai_chat.extract_customer_age(text) == age


@pytest.mark.parametrize(
    "desc, min_age, max_age",
    [
        (DESC_HUYTUBEN, 8, None),        # 만 8세 이상~ 만 15세 미만 + 만 15세 이상 및 성인
        (DESC_PANTEC, 8, None),          # 만 7세 초과~ → 정수 나이로는 만 8세 이상
        (DESC_CEPHALEK, 7, None),        # 7~14세 + 성인
        (DESC_MOGAPATEN, 12, None),      # 성인, 12세 이상 어린이 및 청소년
        (DESC_CAROLVYB, 15, None),       # 성인 및 15세 이상
        (DESC_COPU, 2, None),            # 만 2세이상부터 복용가능
        (DESC_HATITUX, 6, None),         # 6세 이상 어린이 … 성인
        (DESC_PROSPAN_SYRUP, 12, None),  # 12세 이상
        (DESC_MODECOUGH, None, None),    # 나이 표기 없음
        (DESC_MUCODYNE, None, None),     # 나이 표기 없음
        ("2세~12세까지 복용", 2, 13),     # 성인 없음 → 상한 있음
    ],
)
def test_parse_description_age_limits(desc, min_age, max_age):
    limits = ai_chat.parse_description_age_limits(desc)
    assert limits["min_age"] == min_age
    assert limits["max_age"] == max_age


@pytest.mark.parametrize(
    "item, age, expected",
    [
        (HUYTUBEN, 7, False),
        (HUYTUBEN, 8, True),
        (HUYTUBEN, 14, True),
        (HUYTUBEN, 15, True),
        (PANTEC, 7, False),
        (PANTEC, 8, True),
        (CEPHALEK, 6, False),
        (CEPHALEK, 7, True),
        (CEPHALEK, 14, True),
        (CEPHALEK, 30, True),
        (MOGAPATEN, 11, False),
        (MOGAPATEN, 12, True),
        (CAROLVYB, 14, False),
        (CAROLVYB, 15, True),
        (MODECOUGH, 7, True),   # 나이 제한 표기가 없으면 나이로 제외하지 않는다
        (HUYTUBEN, None, True),
    ],
)
def test_product_allows_age(item, age, expected):
    assert ai_chat.product_allows_age(item, age) is expected


@pytest.mark.parametrize(
    "item, is_pill",
    [
        (HUYTUBEN, True),
        (PANTEC, True),
        (CEPHALEK, True),
        (MOGAPATEN, True),
        (CAROLVYB, True),
        (MODECOUGH, True),
        (MUCODYNE, True),
        (COPU_SYRUP, False),
        (PROSPAN_SYRUP, False),
        (STREPSILS, False),
        (PROSPAN_CANDY, False),
        (HATITUX, False),
        (PROPOLIS_SPRAY, False),
        (BETADINE_SPRAY, False),
        (BETADINE_GARGLE, False),
    ],
)
def test_is_pill_form_product(item, is_pill):
    assert ai_chat.is_pill_form_product(item) is is_pill


def test_describe_age_limit():
    assert ai_chat.describe_age_limit(DESC_HUYTUBEN) == "만 8세 이상"
    assert ai_chat.describe_age_limit(DESC_CEPHALEK) == "만 7세 이상"
    assert ai_chat.describe_age_limit(DESC_MOGAPATEN) == "만 12세 이상"
    assert ai_chat.describe_age_limit(DESC_MODECOUGH) == ""
    assert ai_chat.describe_age_limit("2세~12세까지 복용") == "만 2~12세"


# ---------------------------------------------------------------------------
# 3) 시스템 프롬프트 · 동적 힌트 · recovery · 조제약 버튼
# ---------------------------------------------------------------------------

def test_static_prompt_has_throat_cold_pill_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 목감기 알약(정제·캡슐) 요청 규칙 (메뉴 설명 나이 확인 · 조제약 금지)" in prompt
    assert "get_product_detail(product_id=상품 id)로 메뉴 설명(description)을 조회해 복용 가능 나이를 확인" in prompt
    assert "시럽·액상·스틱포·스프레이·가글·캔디(트로키)는 추천하지 마세요" in prompt
    assert "알약 요청 턴에서는 조제약(증상별 조제약·어린이조제약)을 조회하거나 추천하지 말고" in prompt
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_LABEL in prompt


def test_dynamic_throat_cold_pill_hint_only_for_pill_turn():
    prompt = ai_chat.build_system_prompt(
        user_message="알약으로된약 없나요?",
        symptom_context="7살 아이 목감기약 추천해줘",
    )
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT in prompt
    assert "확인된 손님(또는 아이) 나이: 만 7세" in prompt
    assert 'get_category_items(category_name="기침,가래 목 감기약")' in prompt
    assert "get_product_detail(product_id=상품 id)" in prompt

    # 목감기 문맥이 아니면 알약 동적 안내를 붙이지 않는다
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT not in ai_chat.build_system_prompt(
        user_message="알약으로된약 없나요?", symptom_context="두통약 추천해줘"
    )
    # 아이 나이가 아직 없으면 나이 질문 힌트가 우선이다
    child_no_age = ai_chat.build_system_prompt(
        user_message="어린이용 알약 없나요?", symptom_context="아이 목감기약 추천해줘"
    )
    assert ai_chat.CHILD_AGE_TURN_HINT in child_no_age
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT not in child_no_age


def test_recovery_categories_for_throat_cold_pill_turn():
    assert ai_chat.recovery_categories_for_turn(
        "알약으로된약 없나요?", "7살 아이 목감기약 추천해줘", is_compounded=True
    ) == [ai_chat.THROAT_CATEGORY_NAME]
    # 알약 요청 턴에서는 조제약 카테고리를 보강 조회하지 않는다
    assert "증상별 조제약" not in ai_chat.recovery_categories_for_turn(
        "알약으로 주세요", "목감기", is_compounded=True
    )
    # 어린이용 알약 (나이 미기재) → 나이 질문 턴이라 보강 조회 없음
    assert ai_chat.recovery_categories_for_turn("어린이용 알약 없나요?") == []


def test_severe_symptom_button_hidden_on_pill_turn():
    otc_card = ai_chat.to_card(HUYTUBEN)
    assert ai_chat.should_show_severe_symptom_button(
        "알약으로된약 없나요?", [otc_card], "화이투벤 코프연질캡슐을 추천해요."
    ) is False
    assert ai_chat.should_show_severe_symptom_button("알약으로 주세요", [otc_card], "추천해요.") is False
    # '조제약'을 직접 함께 말하면 알약 턴 예외 — 조제약 요청 자체라 버튼은 여전히 False
    assert ai_chat.should_show_severe_symptom_button(
        "목감기 알약 조제약으로 주세요", [otc_card], "조제약을 추천해요."
    ) is False
    # 일반 목감기 문의(알약 요청 아님)에는 기존처럼 버튼이 붙는다
    assert ai_chat.should_show_severe_symptom_button("목통증", [otc_card], "화이투벤 코프연질캡슐을 추천해요.") is True


# ---------------------------------------------------------------------------
# 4) select_product_cards — 나이에 맞는 알약만 · 시럽/조제약 제외
# ---------------------------------------------------------------------------

def test_select_cards_throat_pill_turn_age_7_excludes_adult_pills_syrups_and_compounded():
    reply = (
        "알약 형태로 된 어린이 약을 확인해 볼게요.\n"
        "감기 조제약 (성인), 감기약 1일 2회 아침/저녁 3일분 (L25), 코푸시럽에스, "
        "화이투벤 코프연질캡슐, 모가프텐 한박스 12정 ( 레몬맛)도 있어요."
    )
    cards = ai_chat.select_product_cards(
        THROAT_ALL + [ADULT_COMPOUNDED, CHILD_COMPOUNDED],
        reply,
        user_message="알약으로된약 없나요?",
        symptom_context="7살 아이 목감기약 추천해줘",
        is_compounded=True,
    )
    ids = [c["id"] for c in cards]
    assert ids == ["9003"], cards  # 7살: 쎄파렉신(7~14세)만
    assert cards[0]["name"] == "쎄파렉신  한박스 10캡슐"
    assert all("시럽" not in c["name"] for c in cards)
    assert all("조제약" not in (c["name"] + c["category_name"]) for c in cards)


def test_select_cards_throat_pill_turn_age_10():
    reply = "알약으로 추천해요."
    cards = ai_chat.select_product_cards(
        THROAT_ALL + [ADULT_COMPOUNDED, CHILD_COMPOUNDED],
        reply,
        user_message="알약으로된약 없나요?",
        symptom_context="10살 아이 목감기약 추천해줘",
    )
    ids = [c["id"] for c in cards]
    assert ids == ["9001", "9002", "9003"], cards  # 화이투벤(8+) · 판텍큐(7세 초과→8+) · 쎄파렉신(7+)
    names = " ".join(c["name"] for c in cards)
    assert "시럽" not in names and "조제약" not in names
    assert "모가프텐" not in names   # 12세 이상
    assert "캐롤비" not in names      # 15세 이상


def test_select_cards_throat_pill_turn_age_13_includes_mogapaten():
    cards = ai_chat.select_product_cards(
        THROAT_ALL,
        "알약으로 추천해요.",
        user_message="알약으로된약 없나요?",
        symptom_context="13살 아이 목감기약 추천해줘",
    )
    ids = [c["id"] for c in cards]
    assert ids == ["9001", "9002", "9003", "9004"], cards
    assert any("모가프텐" in c["name"] for c in cards)


def test_select_cards_throat_pill_turn_without_age_keeps_cough_pills_only():
    cards = ai_chat.select_product_cards(
        THROAT_ALL + [ADULT_COMPOUNDED],
        "알약 형태로 된 약을 확인해 볼게요.",
        user_message="알약으로된약 없나요?",
        symptom_context="목감기약 추천해줘",
    )
    assert cards
    assert all(ai_chat.is_pill_form_product(c) for c in cards)
    assert all("코프" in c["name"] or "쎄파렉신" in c["name"] or "모가프텐" in c["name"] for c in cards)


def test_select_cards_throat_pill_turn_explicit_compounded_still_allowed():
    # 손님이 '조제약'을 직접 함께 말하면 알약 턴 예외 — 기존 조제약 추천 흐름을 따른다.
    reply = "감기 조제약 (성인)을 추천해요."
    cards = ai_chat.select_product_cards(
        [ADULT_COMPOUNDED, HUYTUBEN],
        reply,
        user_message="목감기 조제약 알약으로 주세요",
        symptom_context="목감기",
        is_compounded=True,
    )
    assert [c["id"] for c in cards] == ["201"]


def test_select_cards_negated_compounded_phrase_still_pill_turn():
    # '조제약 말고 알약으로 주세요' → 조제약 제외, 알약 턴으로 처리
    assert ai_chat.is_compounded_request("조제약 말고 알약으로 주세요") is False
    cards = ai_chat.select_product_cards(
        [ADULT_COMPOUNDED, HUYTUBEN],
        "감기 조제약 (성인)과 화이투벤 코프연질캡슐을 추천해요.",
        user_message="조제약 말고 알약으로 주세요",
        symptom_context="목감기",
    )
    assert [c["id"] for c in cards] == ["9001"]


def test_placeholder_reply_replaced_with_card_summary():
    cards = [ai_chat.to_card(CEPHALEK), ai_chat.to_card(HUYTUBEN)]
    # 화이투벤은 7살에 맞지 않지만, 요약문이 카드의 나이·가격을 그대로 안내하는지 확인
    placeholder = "알약 형태로 된 어린이 약을 확인해 볼게요.\n더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요"
    assert ai_chat.should_replace_with_throat_pill_summary(placeholder, cards) is True
    assert ai_chat.should_replace_with_throat_pill_summary("쎄파렉신  한박스 10캡슐을 추천해요. 만 7세 이상 복용 가능해요.", cards) is False

    summary = ai_chat.build_throat_pill_fallback_reply([cards[0]], age=7)
    assert "7세 아이가 복용할 수 있는 목감기 알약이에요." in summary
    assert "쎄파렉신  한박스 10캡슐" in summary
    assert "100,000동" in summary
    assert "만 7세 이상" in summary


# ---------------------------------------------------------------------------
# 5) /api/chat 멀티턴 — "7살 아이 목감기약 추천해줘" → "알약으로된약 없나요?"
# ---------------------------------------------------------------------------

def _history(age: int) -> list[dict]:
    return [
        {"role": "user", "content": f"{age}살 아이 목감기약 추천해줘"},
        {"role": "assistant", "content": "챔프 코프 (기침,가래) 5ML*10포 한박스와 콜대원 펜시럽 (아세트아미노펜) 5ml *10포를 추천해요."},
        {"role": "user", "content": "알약으로된약 없나요?"},
    ]


@pytest.mark.parametrize(
    "age, expect_ids, expect_names, absent_names",
    [
        (7, ["510"], ["쎄파렉신"], ["화이투벤", "모가프텐", "캐롤비", "시럽", "조제약"]),
        (10, ["501", "510"], ["화이투벤", "쎄파렉신"], ["모가프텐", "캐롤비", "시럽", "조제약"]),
        (13, ["501", "510", "511"], ["화이투벤", "쎄파렉신", "모가프텐"], ["캐롤비", "시럽", "조제약"]),
    ],
)
def test_chat_multiturn_throat_cold_pill_uses_age_from_menu_description(
    client, install_fake, stub_dk, age, expect_ids, expect_names, absent_names
):
    fake = install_fake([
        # 모델이 어린이조제약을 조회하고 진행 문구만 남기는(캡처와 같은) 상황을 재현
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "알약 형태로 된 어린이 약을 확인해 볼게요.\n더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요"
        )]),
    ])
    data = client.post("/api/chat", json={"messages": _history(age)}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids == expect_ids, data["products"]
    assert all(c["available"] is True for c in data["products"])
    # 조제약·시럽은 카드에 없다
    for c in data["products"]:
        assert "조제약" not in (c["name"] + c["category_name"])
        assert "시럽" not in c["name"]
    reply = data["reply"]
    for name in expect_names:
        assert name in reply
    for absent in absent_names:
        assert absent not in reply
    # 진행 문구만 남지 않고 상품명·가격·나이를 안내한다
    assert "확인해 볼게요" not in reply
    assert "동)" in reply  # 가격 표기
    assert f"만 {age}세" in reply or "만 7세 이상" in reply or "만 8세 이상" in reply or "만 12세 이상" in reply
    assert "더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요" in reply
    # '증상이 심한 경우' 조제약 버튼 숨김
    assert data["show_severe_symptom_button"] is False
    # 시스템 프롬프트에 알약 동적 힌트 + 나이
    system = fake.messages.calls[0]["system"]
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT in system
    assert f"나이: 만 {age}세" in system
    # 모델이 목감기 코너를 조회하지 않았어도 결정론적으로 목감기 코너·상품 설명을 보강 조회한다
    calls = [(c[0], c[1]) for c in stub_dk.calls]
    assert ("get_category_items", ("기침,가래 목 감기약",)) in calls
    assert any(c[0] == "get_product_detail" for c in calls)


def test_chat_child_pill_without_age_keeps_age_question(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock("알약 형태로 된 어린이 약을 확인해 볼게요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("어린이용 알약 없나요?")).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.CHILD_AGE_QUESTION_TEXT
    assert data["products"] == []
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert ai_chat.CHILD_AGE_TURN_HINT in system
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT not in system


def test_chat_throat_pill_turn_drops_compounded_cards_from_model_reply(client, install_fake, stub_dk):
    """모델이 조제약만 조회·언급해도 알약 턴에서는 조제약 카드를 넣지 않는다."""
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("감기 조제약 (성인)을 추천해요.")]),
    ])
    data = client.post("/api/chat", json={"messages": _history(10)}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "201" not in ids
    assert ids == ["501", "510"], data["products"]
    assert all("조제약" not in (c["name"] + c["category_name"]) for c in data["products"])
    assert data["show_severe_symptom_button"] is False
