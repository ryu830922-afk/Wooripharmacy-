# -*- coding: utf-8 -*-
"""12세 이하 아이 — 시럽제(액상·스틱포) 우선 추천 · 기침·가래 문의 해열진통제 제외 규칙.

- is_child_12_or_under(age): 확인된 아이 나이가 만 12세 이하인지 (13세 이상·미확인은 False)
- child_syrup_first_turn(): 12세 이하 아이 + 알약 요청이 아닌 턴이면 True
  → 정적 프롬프트("## 최우선 규칙 — 12세 이하 아이는 시럽제 우선 추천")와
    동적 힌트(CHILD_SYRUP_FIRST_TURN_HINT)를 붙이고, select_product_cards 에서
    후보에 시럽제·액상·스틱포가 있으면 알약(정제·캡슐) 카드를 제외한다.
  → 보호자가 "알약으로 복용하고 싶어요"처럼 알약을 직접 요청한 턴에는 기존
    목감기 알약 규칙(is_throat_cold_pill_turn)대로 메뉴 설명의 나이를 확인해 알약만 추천한다.
- is_cough_phlegm_only_turn(): 기침·가래 문의인데 열·해열·두통·몸살·통증·인후통을
  직접 말하지 않은 턴 → 해열진통제 단독 상품(콜대원 펜시럽·챔프 해열제·챔프 이부프로펜·
  타이레놀 등)은 추천하지 않고 카드에서도 제외하며, 기침·가래 전용 약만 남긴다.
"""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, _user_msg, install_fake  # noqa: F401


# ── 실제 배달K 메뉴(2026-12-22 조회) 상품명·설명 발췌 ──────────────────────────
def _prod(
    pid: str,
    name: str,
    desc: str = "",
    price: int = 100000,
    stock: int = 10,
    category_name: str = "어린이 일반의약품/어린이 제품",
) -> dict:
    return {
        "id": pid,
        "name": name,
        "price_vnd": price,
        "price_text": f"{price:,}동",
        "status": "판매중",
        "in_stock": True,
        "is_sold_out": False,
        "orderable_now": True,
        "stock": stock,
        "stock_tracked": True,
        "category_name": category_name,
        "description": desc,
    }


CHAMP_COUGH = _prod("9201", "챔프 코프 (기침,가래) 5ML*10포 한박스", "어린이 목감기약", 130000, 11)
COLDAWON_COUGH = _prod("9202", "콜대원코프시럽(키즈) 딸기 향 5ml/포 x10ml", "어린이 기침,가래약", 120000, 8)
PROSPAN_CHILD = _prod(
    "9203",
    "프로스판 시럽 Prospan (유통기한 2028-01-31)",
    "기침, 가래 효과\n유아 및 어린이(6세 미만) : 1일 3회, 1회 2.5ml 복용\n6~10세 이상 : 1일 3회, 1회 5ml 복용",
    110000,
    5,
)
COLDAWON_PEN = _prod(
    "9204", "콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제)", "진통/해열제\n흔들어서 복용하세요", 135000, 6
)
CHAMP_FEVER = _prod(
    "9205", "챔프 해열제 아세트아미노펜 1박스 10포(진통해열제)", "4개월이상부터 복용가능\n아세트아미노펜 성분", 100000, 8
)
CHAMP_IBU = _prod("9206", "챔프 이부프로펜 1박스 10포(진통해열소염제)", "진통해열소염제", 100000, 9)
COLDAWON_COLD = _prod("9207", "콜대원키즈콜드시럽 종합감기약 1박스 10포", "종합감기약", 130000, 10)
CHAMP_COLD = _prod("9208", "챔프콜드(종합 감기) 5ML*10포 한박스 (유통기한 2027-09-03)", "어린이 종합감기약", 120000, 7)
NUROFEN_SYRUP = _prod(
    "9209", "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml", "해열, 진통, 소염 효과\n나이, 몸무게 따라 복용법 확인후 복용하세요", 60000, 12
)
SEOLMEOM_CHEW = _prod("9210", "설멈츄정 한박스 12정  (3세부터 복용가능)", "3세부터 복용가능", 90000, 5)

CHILD_ALL = [
    CHAMP_COUGH, COLDAWON_COUGH, PROSPAN_CHILD, COLDAWON_PEN, CHAMP_FEVER,
    CHAMP_IBU, COLDAWON_COLD, CHAMP_COLD, NUROFEN_SYRUP, SEOLMEOM_CHEW,
]

# 목감기 코너(기침,가래 목 감기약)
HUYTUBEN_PILL = _prod(
    "9301",
    "화이투벤 코프연질캡슐 1박스 10캡슐",
    "만 15세 이상 및 성인: 1일 3회, 1회 2캡슐\n만 8세 이상~ 만 15세 미만: 1일 3회, 1회 1캡슐",
    80000,
    10,
    "기침,가래 목 감기약",
)
COPU_SYRUP = _prod(
    "9302",
    "코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!)",
    "기침, 가래치료제\n1일 3~4회 식후 및 취침시에 복용합니다\n만 2세이상부터 복용가능",
    85000,
    4,
    "기침,가래 목 감기약",
)
PROSPAN_FORTE = _prod(
    "9303",
    "프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31)",
    "기침, 가래 효과\n12세 이상 : 1일 3회, 1회 5ml 복용",
    150000,
    8,
    "기침,가래 목 감기약",
)
PROSPAN_CANDY = _prod(
    "9304", "프로스판 Prospan  캔디약(기침,가래) (유통기한 2027-10-31)", "기침, 가래 빨아먹는 캔디약", 60000, 1,
    "기침,가래 목 감기약",
)
STREPSILS = _prod(
    "9305", "스트렙실 오리지널 트로키 Strepsils (1박스 24개)",
    "캔디\n인후염, 목 불편할때 빨아드세요 (향균작용)", 38000, 10, "기침,가래 목 감기약",
)
CEPHALEK_PILL = _prod(
    "9306", "쎄파렉신  한박스 10캡슐", "성인 1일 3회, 1회 2캡슐\n7~14세 1일 3회, 1회 1캡슐 식전 또는 식간에 복용합니다",
    120000, 11, "기침,가래 목 감기약",
)
TYLENOL_PILL = _prod("9307", "타이레놀 500mg(진통해열제)", "", 60000, 20, "진통해열/소염제")
THROAT_ALL = [HUYTUBEN_PILL, COPU_SYRUP, PROSPAN_FORTE, PROSPAN_CANDY, STREPSILS, CEPHALEK_PILL]


def _child_product(pid: str, name: str, desc: str = "", price: int = 100000, stock: int = 10) -> dict:
    return {
        "id": pid,
        "name": name,
        "price_vnd": price,
        "price_text": f"{price:,}동",
        "status": "판매중",
        "in_stock": True,
        "is_sold_out": False,
        "orderable_now": True,
        "stock": stock,
        "stock_tracked": True,
        "category_id": "52605",
        "category_name": "어린이 일반의약품/어린이 제품",
        "description": desc,
    }


def _add_live_child_products(stub_dk) -> list[dict]:
    """테스트용 stub_dk 어린이 일반의약품 카테고리에 실제 배달K 상품을 추가한다."""
    live = [
        _child_product("2150608", "챔프 코프 (기침,가래) 5ML*10포 한박스", "어린이 목감기약", 130000, 11),
        _child_product("2150606", "콜대원코프시럽(키즈) 딸기 향 5ml/포 x10ml", "어린이 기침,가래약", 120000, 8),
        _child_product(
            "906959",
            "프로스판 시럽 Prospan (유통기한 2028-01-31)",
            "기침, 가래 효과\n유아 및 어린이(6세 미만) : 1일 3회, 1회 2.5ml 복용\n6~10세 이상 : 1일 3회, 1회 5ml 복용",
            110000, 5,
        ),
        _child_product(
            "2150630", "콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제)", "진통/해열제\n흔들어서 복용하세요", 135000, 6
        ),
        _child_product(
            "2303117", "챔프 해열제 아세트아미노펜 1박스 10포(진통해열제)",
            "4개월이상부터 복용가능\n아세트아미노펜 성분", 100000, 8,
        ),
        _child_product("2303123", "챔프 이부프로펜 1박스 10포(진통해열소염제)", "진통해열소염제", 100000, 9),
        _child_product("2150612", "콜대원키즈콜드시럽 종합감기약 1박스 10포", "종합감기약", 130000, 10),
        _child_product("2150614", "챔프콜드(종합 감기) 5ML*10포 한박스 (유통기한 2027-09-03)", "어린이 종합감기약", 120000, 7),
        _child_product("4469080", "설멈츄정 한박스 12정  (3세부터 복용가능)", "3세부터 복용가능", 90000, 5),
    ]
    stub_dk.child_products.extend(live)
    return live


# ---------------------------------------------------------------------------
# 1) 나이·제형 판별 헬퍼
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "age, expected",
    [(0, True), (2, True), (4, True), (7, True), (10, True), (12, True), (13, False), (15, False), (30, False), (None, False), ("", False)],
)
def test_is_child_12_or_under(age, expected):
    assert ai_chat.is_child_12_or_under(age) is expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("4살 아이", True),
        ("7살 아이", True),
        ("10살 아이", True),
        ("12살 아이", True),
        ("만 12세 아이", True),
        ("초1 아이", True),
        ("초6 아이", True),
        ("13살 아이", False),
        ("만 13세 아이", False),
        ("중1 아이", False),
        ("", False),
    ],
)
def test_is_child_12_or_under_from_extracted_age(text, expected):
    assert ai_chat.is_child_12_or_under(ai_chat.extract_customer_age(text)) is expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("7살 아이 목감기약 추천해줘", True),
        ("10살 아이 열나고 기침해요", True),
        ("12살 아이 감기약 추천해줘", True),
        ("13살 아이 감기약 추천해줘", False),
        ("7살 아이 목감기약 추천해줘", True),
        ("아이 감기약 추천해줘", False),  # 나이 미확인
        ("7살 아이 눈이 가려워요", False),  # 점안액 문의 — 기존 눈 규칙 유지
    ],
)
def test_child_syrup_first_turn(text, expected):
    assert ai_chat.child_syrup_first_turn(text) is expected


def test_child_syrup_first_turn_false_on_pill_request_and_supplement():
    assert ai_chat.child_syrup_first_turn("알약으로 복용하고 싶어요", "10살 아이 목감기약 추천해줘") is False
    assert ai_chat.child_syrup_first_turn("알약으로된약 없나요?", "7살 아이 목감기약 추천해줘") is False
    assert ai_chat.child_syrup_first_turn("10살 아이 영양제 추천해줘") is False
    assert ai_chat.child_syrup_first_turn("7살 아이 챔프 코프 있나요?") is False


@pytest.mark.parametrize(
    "item, expected",
    [
        (CHAMP_COUGH, True),
        (COLDAWON_COUGH, True),
        (PROSPAN_CHILD, True),
        (COLDAWON_PEN, True),
        (CHAMP_FEVER, True),
        (COPU_SYRUP, True),
        (PROSPAN_FORTE, True),
        (PROSPAN_CANDY, False),  # 캔디약
        (HUYTUBEN_PILL, False),
        (TYLENOL_PILL, False),
        (_prod("x1", "프로스판 포르테 5ml × 21개 (1박스)"), False),  # '포르테' 글자는 포 제형이 아니다
    ],
)
def test_is_syrup_form_product(item, expected):
    assert ai_chat.is_syrup_form_product(item) is expected


@pytest.mark.parametrize(
    "item, expected",
    [
        (COLDAWON_PEN, True),
        (CHAMP_FEVER, True),
        (CHAMP_IBU, True),
        (NUROFEN_SYRUP, True),
        (TYLENOL_PILL, True),
        (CHAMP_COUGH, False),
        (COLDAWON_COUGH, False),
        (PROSPAN_CHILD, False),
        (CHAMP_COLD, False),
        (COLDAWON_COLD, False),
        (_prod("x2", "판피린타임 이부 노즈시럽(1박스*6포)", "1포(20mL)당 이부프로펜 150mg 함유", category_name="코감기약/알러지비염/알러지약/코세척제"), False),
    ],
)
def test_is_antipyretic_analgesic_product(item, expected):
    assert ai_chat.is_antipyretic_analgesic_product(item) is expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("7살 아이 기침 가래 있어요", True),
        ("기침 가래 있어요", True),
        ("기침만 있어요", True),
        ("가래가 많아요", True),
        ("열은 없고 기침 가래 있어요", True),
        ("기침 가래 열이 있어요", False),
        ("기침 가래 두통이 있어요", False),
        ("기침 가래 목이 아파요", False),
        ("기침 가래 인후통", False),
        ("기침 가래 몸살", False),
        ("기침 가래 통증", False),
        ("감기약 추천해줘", False),
        ("", False),
    ],
)
def test_is_cough_phlegm_only_turn(text, expected):
    assert ai_chat.is_cough_phlegm_only_turn(text) is expected


# ---------------------------------------------------------------------------
# 2) 정적 프롬프트 · 동적 힌트
# ---------------------------------------------------------------------------

def test_static_prompt_has_child_syrup_first_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 최우선 규칙 — 12세 이하 아이는 시럽제 우선 추천 (알약은 알약 요청 때만)" in prompt
    assert "12세 이하 아이는 반드시 시럽제·액상·스틱포 형태 약부터 우선 추천하고, 알약(정제·캡슐)은 미리 추천하지 말 것" in prompt
    assert "보호자가 '알약으로 된 약 없나요?'처럼 따로 요청했을 때만 메뉴 설명의 복용 가능 나이를 확인해 추천한다" in prompt
    assert "기침·가래 문의에는 해열진통제(콜대원 펜시럽·챔프 해열제 아세트아미노펜·챔프 이부프로펜·누로펜 시럽·타이레놀 등)를 섞지 말고 기침·가래 전용 약만 추천할 것" in prompt
    assert "챔프 코프(기침,가래), 콜대원코프시럽, 코푸시럽에스, 프로스판 시럽·프로스판 포르테 시럽" in prompt
    assert "13세 이상은 이 시럽제 우선 규칙을 적용하지 않습니다" in prompt


def test_dynamic_child_syrup_first_hint_only_for_child_12_or_under_non_pill_turn():
    prompt = ai_chat.build_system_prompt(user_message="7살 아이 목감기약 추천해줘")
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT in prompt
    assert "확인된 아이 나이: 만 7세" in prompt
    assert "알약 복용 가능 여부는 보호자가 '알약으로 된 약 없나요?'처럼 따로 요청했을 때만" in prompt
    assert "기침·가래 문의에는 해열진통제(콜대원 펜시럽·챔프 해열제·챔프 이부프로펜 등)를 섞지 말고 기침·가래 전용 약만 추천할 것" in prompt

    # 13세 이상은 시럽제 우선 힌트를 붙이지 않는다
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT not in ai_chat.build_system_prompt(user_message="13살 아이 목감기약 추천해줘")
    # 알약 요청 턴은 기존 목감기 알약 힌트만 붙는다
    pill_turn = ai_chat.build_system_prompt(
        user_message="알약으로 복용하고 싶어요", symptom_context="10살 아이 목감기약 추천해줘"
    )
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT not in pill_turn
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT in pill_turn
    assert "확인된 손님(또는 아이) 나이: 만 10세" in pill_turn

    # 나이를 아직 모르면 나이 질문 힌트가 우선이다
    no_age = ai_chat.build_system_prompt(user_message="아이 목감기약 추천해줘")
    assert ai_chat.CHILD_AGE_TURN_HINT in no_age
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT not in no_age


def test_dynamic_cough_phlegm_only_hint_for_adult_cough_phlegm_turn():
    prompt = ai_chat.build_system_prompt(user_message="기침 가래 있어요")
    assert ai_chat.COUGH_PHLEGM_ONLY_TURN_HINT in prompt
    assert "기침·가래 문의에는 해열진통제(콜대원 펜시럽·챔프 해열제·챔프 이부프로펜·타이레놀 등)를 섞지 말고 기침·가래 전용 약만 추천할 것" in prompt
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT not in prompt

    # 열·두통·인후통을 함께 말하면 해열진통제 제외 힌트를 붙이지 않는다
    for text in ("기침 가래 열이 있어요", "기침 가래 두통이 있어요", "기침 가래 인후통이 있어요", "기침 가래 몸살이 있어요"):
        assert ai_chat.COUGH_PHLEGM_ONLY_TURN_HINT not in ai_chat.build_system_prompt(user_message=text)


# ---------------------------------------------------------------------------
# 3) select_product_cards — 12세 이하 시럽제 우선 · 기침·가래 해열진통제 제외
# ---------------------------------------------------------------------------

def test_select_cards_age_7_syrup_first_excludes_pills_and_age_inappropriate():
    reply = (
        "챔프 코프 (기침,가래) 5ML*10포 한박스, 콜대원코프시럽(키즈) 딸기 향 5ml/포 x10ml, "
        "프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31), "
        "화이투벤 코프연질캡슐 1박스 10캡슐, 쎄파렉신  한박스 10캡슐도 있어요."
    )
    cards = ai_chat.select_product_cards(
        CHILD_ALL + THROAT_ALL,
        reply,
        user_message="7살 아이 목감기약 추천해줘",
    )
    ids = [c["id"] for c in cards]
    assert "9201" in ids and "9202" in ids, cards          # 챔프 코프 · 콜대원코프시럽
    assert "9303" not in ids                                 # 프로스판 포르테 시럽(12세 이상) → 7살 제외
    assert "9301" not in ids and "9306" not in ids          # 알약(화이투벤·쎄파렉신) 미포함
    assert "9210" not in ids                                 # 알약(츄정) 미포함
    assert "9204" not in ids and "9205" not in ids and "9206" not in ids  # 해열진통제 단독 시럽 제외
    assert all(not ai_chat.is_pill_form_product(c) for c in cards), cards


def test_select_cards_age_10_cough_fever_keeps_syrups_excludes_pills():
    reply = (
        "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml, 챔프 코프 (기침,가래) 5ML*10포 한박스, "
        "콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제), 화이투벤 코프연질캡슐 1박스 10캡슐을 추천해요."
    )
    cards = ai_chat.select_product_cards(
        CHILD_ALL + THROAT_ALL,
        reply,
        user_message="10살 아이 열나고 기침해요",
    )
    ids = [c["id"] for c in cards]
    assert "9209" in ids and "9201" in ids and "9204" in ids, cards  # 해열 시럽 포함 · 시럽 추천
    assert "9301" not in ids                                  # 알약(화이투벤) 제외
    assert all(not ai_chat.is_pill_form_product(c) for c in cards), cards


def test_select_cards_age_12_감기약_keeps_syrups_and_excludes_pills():
    reply = (
        "챔프 코프 (기침,가래) 5ML*10포 한박스, 프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31), "
        "설멈츄정 한박스 12정  (3세부터 복용가능)을 추천해요."
    )
    cards = ai_chat.select_product_cards(
        CHILD_ALL + THROAT_ALL,
        reply,
        user_message="12살 아이 감기약 추천해줘",
    )
    ids = [c["id"] for c in cards]
    assert "9201" in ids and "9303" in ids, cards  # 12세: 프로스판 포르테 시럽 허용
    assert "9210" not in ids                       # 츄정(알약) 제외
    assert all(not ai_chat.is_pill_form_product(c) for c in cards), cards


def test_select_cards_age_13_does_not_apply_syrup_first():
    reply = (
        "챔프 코프 (기침,가래) 5ML*10포 한박스, 설멈츄정 한박스 12정  (3세부터 복용가능), "
        "화이투벤 코프연질캡슐 1박스 10캡슐을 추천해요."
    )
    cards = ai_chat.select_product_cards(
        CHILD_ALL + THROAT_ALL,
        reply,
        user_message="13살 아이 감기약 추천해줘",
    )
    ids = [c["id"] for c in cards]
    assert "9201" in ids and "9210" in ids and "9301" in ids, cards


def test_select_cards_age_7_cough_phlegm_only_excludes_antipyretics_and_non_cough_syrups():
    reply = (
        "챔프 코프 (기침,가래) 5ML*10포 한박스, 콜대원코프시럽(키즈) 딸기 향 5ml/포 x10ml, "
        "프로스판 시럽 Prospan (유통기한 2028-01-31), 코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!), "
        "콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제), 챔프 해열제 아세트아미노펜 1박스 10포(진통해열제), "
        "챔프 이부프로펜 1박스 10포(진통해열소염제), 프로스판 포르테 Prospan Forte 시럽 100ml, "
        "챔프콜드(종합 감기) 5ML*10포 한박스, 콜대원키즈콜드시럽 종합감기약 1박스 10포, "
        "화이투벤 코프연질캡슐 1박스 10캡슐, 스트렙실 오리지널 트로키 Strepsils (1박스 24개)을 추천해요."
    )
    cards = ai_chat.select_product_cards(
        CHILD_ALL + THROAT_ALL,
        reply,
        user_message="7살 아이 기침 가래 있어요",
    )
    names = " ".join(c["name"] for c in cards)
    ids = [c["id"] for c in cards]
    # 기침·가래 전용 시럽만: 챔프 코프 · 콜대원코프시럽 · 프로스판 시럽 · 코푸시럽에스 (+ 기침·가래 캔디약)
    assert set(ids) == {"9201", "9202", "9203", "9302", "9304"}, cards
    assert "챔프 해열제" not in names and "이부프로펜" not in names and "펜시럽" not in names
    assert "프로스판 포르테" not in names    # 12세 이상 → 7살 제외
    assert "챔프콜드" not in names and "콜대원키즈콜드" not in names
    assert all(not ai_chat.is_pill_form_product(c) for c in cards)


def test_select_cards_age_7_cough_phlegm_fallback_returns_cough_syrups_only():
    # 모델이 해열진통제·알약만 언급해도 카드에는 기침·가래 시럽제만 붙는다.
    reply = "콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제), 챔프 해열제 아세트아미노펜 1박스 10포(진통해열제), 화이투벤 코프연질캡슐 1박스 10캡슐이에요."
    cards = ai_chat.select_product_cards(
        CHILD_ALL + THROAT_ALL,
        reply,
        user_message="7살 아이 기침 가래 있어요",
    )
    ids = [c["id"] for c in cards]
    assert ids and set(ids) <= {"9201", "9202", "9203", "9302"}, cards
    assert "9204" not in ids and "9205" not in ids and "9206" not in ids


def test_select_cards_adult_cough_phlegm_excludes_antipyretics_and_keeps_cough_products():
    reply = (
        "타이레놀 500mg(진통해열제), 화이투벤 코프연질캡슐 1박스 10캡슐, "
        "코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!), 스트렙실 오리지널 트로키 Strepsils (1박스 24개)를 추천해요."
    )
    cards = ai_chat.select_product_cards(
        THROAT_ALL + [TYLENOL_PILL],
        reply,
        user_message="기침 가래 있어요",
    )
    ids = [c["id"] for c in cards]
    assert ids == ["9301", "9302"], cards
    assert all(c["id"] != "9307" for c in cards)


def test_select_cards_cough_with_fever_keeps_antipyretic():
    reply = "타이레놀 500mg(진통해열제)과 화이투벤 코프연질캡슐 1박스 10캡슐을 추천해요."
    cards = ai_chat.select_product_cards(
        THROAT_ALL + [TYLENOL_PILL],
        reply,
        user_message="기침 가래 열이 있어요",
    )
    ids = [c["id"] for c in cards]
    assert "9307" in ids and "9301" in ids, cards


def test_select_cards_child_eye_query_unaffected_by_syrup_first():
    eye = _prod("9401", "V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)", "눈의 충혈, 눈의 가려움증", 63000, 8, "안약/안연고/안대(렌즈세척제포함)")
    cards = ai_chat.select_product_cards(
        [eye],
        "V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)를 추천해요.",
        user_message="7살 아이 눈이 가려워요",
    )
    assert [c["id"] for c in cards] == ["9401"]


# ---------------------------------------------------------------------------
# 4) /api/chat — 시럽제 우선 · 기침·가래 해열진통제 제외 · 알약 멀티턴
# ---------------------------------------------------------------------------

def test_chat_age_7_목감기약_recommends_syrups_not_pills(client, install_fake, stub_dk):
    _add_live_child_products(stub_dk)
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "7살 아이 목감기에는 챔프 코프 (기침,가래) 5ML*10포 한박스와 "
            "콜대원코프시럽(키즈) 딸기 향 5ml/포 x10ml를 추천해요. "
            "화이투벤 코프연질캡슐 1박스 10캡슐도 있지만 시럽제부터 안내드릴게요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("7살 아이 목감기약 추천해줘")).json()
    assert data["ok"] is True
    names = [c["name"] for c in data["products"]]
    ids = [c["id"] for c in data["products"]]
    assert "2150608" in ids and any("챔프 코프" in n for n in names), data["products"]
    assert all("시럽" in n or "코프 (" in n for n in names), names
    assert all("캡슐" not in n and "정" not in n for n in names), names
    assert "화이투벤" not in " ".join(names)
    system = fake.messages.calls[0]["system"]
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT in system
    assert "확인된 아이 나이: 만 7세" in system


def test_chat_age_10_열_기침_recommends_syrup_only(client, install_fake, stub_dk):
    _add_live_child_products(stub_dk)
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "10살 아이 열과 기침에는 누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml, "
            "챔프 코프 (기침,가래) 5ML*10포 한박스, 콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제)를 추천해요. "
            "화이투벤 코프연질캡슐 1박스 10캡슐은 알약이라 이번에는 안내하지 않을게요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("10살 아이 열나고 기침해요")).json()
    assert data["ok"] is True
    names = [c["name"] for c in data["products"]]
    assert any("누로펜 시럽" in n for n in names), names
    assert any("챔프 코프" in n for n in names), names
    assert all("캡슐" not in n and "정" not in n for n in names), names
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT in fake.messages.calls[0]["system"]


def test_chat_age_12_감기약_recommends_syrups(client, install_fake, stub_dk):
    _add_live_child_products(stub_dk)
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "12살 아이 감기에는 챔프 코프 (기침,가래) 5ML*10포 한박스, "
            "프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31), "
            "설멈츄정 한박스 12정  (3세부터 복용가능)이 있어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("12살 아이 감기약 추천해줘")).json()
    assert data["ok"] is True
    names = [c["name"] for c in data["products"]]
    assert any("챔프 코프" in n for n in names), names
    assert all("설멈츄정" not in n for n in names), names
    assert all("정" not in n and "캡슐" not in n for n in names), names
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT in fake.messages.calls[0]["system"]
    assert "확인된 아이 나이: 만 12세" in fake.messages.calls[0]["system"]


def test_chat_multiturn_age_10_목감기약_then_알약_복용_요청_returns_pills(client, install_fake, stub_dk):
    _add_live_child_products(stub_dk)
    history = [
        {"role": "user", "content": "10살 아이 목감기약 추천해줘"},
        {"role": "assistant", "content": "챔프 코프 (기침,가래) 5ML*10포 한박스와 콜대원코프시럽(키즈)을 추천해요."},
        {"role": "user", "content": "알약으로 복용하고 싶어요"},
    ]
    fake = install_fake([
        FakeResponse([TextBlock(
            "알약 형태로는 화이투벤 코프연질캡슐 1박스 10캡슐과 쎄파렉신  한박스 10캡슐을 추천해요. "
            "더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요"
        )]),
    ])
    data = client.post("/api/chat", json={"messages": history}).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids == ["501", "510"], data["products"]  # 화이투벤(8+) · 쎄파렉신(7~14)
    assert all("시럽" not in c["name"] and "조제약" not in (c["name"] + c["category_name"]) for c in data["products"])
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert ai_chat.THROAT_COLD_PILL_TURN_HINT in system
    assert "나이: 만 10세" in system
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT not in system


def test_chat_age_7_기침_가래_without_tool_call_falls_back_to_cough_syrups(client, install_fake, stub_dk):
    _add_live_child_products(stub_dk)
    fake = install_fake([FakeResponse([TextBlock("기침·가래 약을 확인해 볼게요.")])])
    data = client.post("/api/chat", json=_user_msg("7살 아이 기침 가래 있어요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids == ["2150608", "2150606", "906959", "509"], data["products"]
    names = " ".join(c["name"] for c in data["products"])
    assert "펜시럽" not in names and "해열제" not in names and "이부프로펜" not in names
    assert all(not ai_chat.is_pill_form_product(c) for c in data["products"])
    calls = [(c[0], c[1]) for c in stub_dk.calls]
    assert ("get_category_items", (ai_chat.CHILD_OTC_CATEGORY_NAME,)) in calls
    assert ("get_category_items", ("기침,가래 목 감기약",)) in calls


def test_recovery_categories_include_child_otc_for_child_syrup_first_turn():
    assert ai_chat.recovery_categories_for_turn("7살 아이 목감기약 추천해줘") == [
        ai_chat.CHILD_OTC_CATEGORY_NAME, ai_chat.THROAT_CATEGORY_NAME
    ]
    assert ai_chat.recovery_categories_for_turn("7살 아이 기침 가래 있어요") == [
        ai_chat.CHILD_OTC_CATEGORY_NAME, ai_chat.THROAT_CATEGORY_NAME
    ]
    assert ai_chat.recovery_categories_for_turn("12살 아이 감기약 추천해줘") == [ai_chat.CHILD_OTC_CATEGORY_NAME]
    # 알약 요청 턴·13세 이상은 기존 recovery 그대로
    assert ai_chat.recovery_categories_for_turn("알약으로 복용하고 싶어요", "10살 아이 목감기약 추천해줘") == [
        ai_chat.THROAT_CATEGORY_NAME
    ]
    assert ai_chat.recovery_categories_for_turn("13살 아이 감기약 추천해줘") == []


def test_chat_age_7_기침_가래_excludes_antipyretic_syrup_cards(client, install_fake, stub_dk):
    _add_live_child_products(stub_dk)
    fake = install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"}),
            ToolUseBlock("tu_2", "get_category_items", {"category_name": "기침,가래 목 감기약"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "7살 아이 기침·가래에는 챔프 코프 (기침,가래) 5ML*10포 한박스, "
            "콜대원코프시럽(키즈) 딸기 향 5ml/포 x10ml, 코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!), "
            "프로스판 시럽 Prospan (유통기한 2028-01-31)을 추천해요. "
            "콜대원 펜시럽 (아세트아미노펜) 5ml *10포(진통해열제), "
            "챔프 해열제 아세트아미노펜 1박스 10포(진통해열제), 챔프 이부프로펜 1박스 10포(진통해열소염제), "
            "프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31), "
            "화이투벤 코프연질캡슐 1박스 10캡슐은 아이 나이·증상에 맞지 않아 제외했어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("7살 아이 기침 가래 있어요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    names = " ".join(c["name"] for c in data["products"])
    assert set(ids) == {"2150608", "2150606", "906959", "509", "513"}, data["products"]
    assert "펜시럽" not in names and "챔프 해열제" not in names and "이부프로펜" not in names
    assert "프로스판 포르테" not in names
    assert "화이투벤" not in names
    assert all(not ai_chat.is_pill_form_product(c) for c in data["products"])
    system = fake.messages.calls[0]["system"]
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT in system
    assert "기침·가래 문의에는 해열진통제(콜대원 펜시럽·챔프 해열제·챔프 이부프로펜 등)를 섞지 말고 기침·가래 전용 약만 추천할 것" in system


def test_chat_adult_기침_가래_excludes_tylenol_card(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "get_category_items", {"category_name": "기침,가래 목 감기약"}),
            ToolUseBlock("tu_2", "get_category_items", {"category_name": "진통해열/소염제"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "기침·가래에는 화이투벤 코프연질캡슐 1박스 10캡슐과 "
            "코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!)를 추천해요. "
            "타이레놀 500mg(진통해열제)은 해열진통제라 이번에는 제외할게요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("기침 가래 있어요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert ids == ["501", "509"], data["products"]
    assert all("타이레놀" not in c["name"] for c in data["products"])
    system = fake.messages.calls[0]["system"]
    assert ai_chat.COUGH_PHLEGM_ONLY_TURN_HINT in system
    assert ai_chat.CHILD_SYRUP_FIRST_TURN_HINT not in system
