# -*- coding: utf-8 -*-
"""호흡기 증상별 목감기 코너 우선 추천 · 병원 추천 · 미보유 약품 안내 규칙."""

from __future__ import annotations

import json

import pytest

import ai_chat
import server
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, install_fake  # noqa: F401


# ---------------------------------------------------------------------------
# 호흡기 증상 초점(respiratory_focus)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, focus",
    [
        ("목통증", "throat_cof"),
        ("목감기", "throat_cof"),
        ("기침,가래,목통증", "throat_cof"),
        ("기침,가래,두통이 있어요", "throat_cof"),
        ("편도염", "throat_raw"),
        ("인후통", "throat_raw"),
        ("목이 칼칼해요", "throat_raw"),
        ("목이 붓고 따가워요", "throat_raw"),
        ("가래가 많아요", "phlegm"),
        ("가래가 껴요", "phlegm"),
        ("누런 가래", "phlegm"),
        ("기침만 있어요", "cough_only"),
        ("마른기침이 나요", "cough_only"),
        ("기침만 있고 가래는 없어요", "cough_only"),
        ("두통이 있어요", ""),
        ("타이레놀 있어요?", ""),
        ("24개월 아이 조제약 가능해요?", ""),
        ("", ""),
    ],
)
def test_respiratory_focus_classifies_symptoms(text, focus):
    assert ai_chat.respiratory_focus(text) == focus


def test_cough_only_excludes_other_symptoms():
    assert ai_chat.is_cough_only_symptom("기침만 있어요") is True
    assert ai_chat.is_cough_only_symptom("기침,가래") is False
    assert ai_chat.is_cough_only_symptom("기침, 목통증") is False
    assert ai_chat.is_cough_only_symptom("기침, 두통") is False
    assert ai_chat.is_cough_only_symptom("기침, 열이 나요") is False
    assert ai_chat.is_cough_only_symptom("기침, 콧물") is False


# ---------------------------------------------------------------------------
# 목감기 코너 카테고리 조회 · search_menu 정렬
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", ["가래가 많아요", "가래가 껴요", "누런 가래"])
def test_search_menu_phlegm_ranks_mucodyne_first(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "기침,가래 목 감기약"
    assert stub_dk.calls[0][0] == "get_category_items"
    assert result["respiratory_focus"] == "phlegm"
    assert result["priority_keywords"] == ["뮤코다인"]
    assert "뮤코다인" in result["priority_note"]
    items = result["items"]
    assert items[0]["name"] == "뮤코다인캡슐 1박스 10캡슐(기관지염,천식,부비동염효과)"
    assert items[0]["in_stock"] is True
    names = [it["name"] for it in items]
    # 뮤코다인 다음으로 코프 계열이 인후통 제품보다 앞에 온다
    assert names.index("화이투벤 코프연질캡슐 1박스 10캡슐") < names.index("스트렙실 오리지널 트로키 Strepsils (1박스 24개)")


@pytest.mark.parametrize("query", ["기침만 있어요", "마른기침", "기침이 나요"])
def test_search_menu_cough_only_ranks_copu_and_prospan_first(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "기침,가래 목 감기약"
    assert result["respiratory_focus"] == "cough_only"
    assert result["priority_keywords"] == ["코푸시럽에스", "프로스판"]
    assert "코푸시럽에스" in result["priority_note"] and "프로스판" in result["priority_note"]
    names = [it["name"] for it in result["items"]]
    assert "코푸시럽에스" in names[0]
    assert any("프로스판" in n for n in names[1:3])
    # 프로스판은 단독 기침에서 코프 계열보다 앞에 온다
    assert max(i for i, n in enumerate(names) if "프로스판" in n) < names.index("화이투벤 코프연질캡슐 1박스 10캡슐")


@pytest.mark.parametrize("query", ["편도염", "인후통", "목이 칼칼해요"])
def test_search_menu_throat_raw_ranks_cof_cephaleksin_mogapaten(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "기침,가래 목 감기약"
    assert result["respiratory_focus"] == "throat_raw"
    assert result["priority_keywords"] == ["코프", "화이투벤", "쎄파렉신", "모가프텐"]
    assert "쎄파렉신" in result["priority_note"] and "모가프텐" in result["priority_note"]
    items = result["items"]
    assert items[0]["name"] == "화이투벤 코프연질캡슐 1박스 10캡슐"
    assert items[0]["in_stock"] is True
    names = [it["name"] for it in items]
    # 코프 계열 다음에 쎄파렉신·모가프텐이 오고, 일반 인후통 제품보다 앞에 온다
    assert names.index("모드코프S 한박스 10캡슐") < names.index("쎄파렉신  한박스 10캡슐")
    assert names.index("쎄파렉신  한박스 10캡슐") < names.index("모가프텐 한박스 12정 ( 레몬맛)")
    assert names.index("모가프텐 한박스 12정 ( 레몬맛)") < names.index("스트렙실 오리지널 트로키 Strepsils (1박스 24개)")


@pytest.mark.parametrize("query", ["기침,가래,목통증", "기침,가래,두통이 있어요"])
def test_search_menu_complex_cough_ranks_cof_first(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "기침,가래 목 감기약"
    assert result["respiratory_focus"] == "throat_cof"
    assert result["items"][0]["name"] == "화이투벤 코프연질캡슐 1박스 10캡슐"
    names = [it["name"] for it in result["items"]]
    assert names.index("모드코프S 한박스 10캡슐") < names.index("뮤코다인캡슐 1박스 10캡슐(기관지염,천식,부비동염효과)")


def test_get_category_items_throat_priority_note_covers_all_focus_rules(stub_dk):
    throat = json.loads(server.get_category_items("기침,가래 목 감기약"))
    assert throat["priority_keywords"] == ["코프", "화이투벤"]
    note = throat["priority_note"]
    for keyword in ("코프", "쎄파렉신", "모가프텐", "뮤코다인", "코푸시럽에스", "프로스판", "기침+가래+목통증"):
        assert keyword in note, keyword


# ---------------------------------------------------------------------------
# 시스템 프롬프트 · 동적 턴 힌트
# ---------------------------------------------------------------------------

def test_system_prompt_has_respiratory_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 목 통증 · 목감기 증상 추천 규칙" in prompt
    assert "편도염·인후통·목 칼칼함" in prompt
    assert "쎄파렉신" in prompt and "모가프텐" in prompt
    assert "기침+가래+목통증, 기침+가래+두통" in prompt
    assert "뮤코다인" in prompt and "뮤코다인캡슐" in prompt
    assert "코푸시럽에스" in prompt and "프로스판" in prompt
    assert "기침만" in prompt


def test_turn_hints_for_respiratory_focus():
    raw = ai_chat.build_system_prompt(user_message="편도염")
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" in raw
    assert "쎄파렉신" in raw and "모가프텐" in raw and "코프 계열" in raw

    phlegm = ai_chat.build_system_prompt(user_message="가래가 많아요")
    assert "## 이번 손님 메시지 — 가래 증상 감지" in phlegm
    assert "뮤코다인" in phlegm

    cough = ai_chat.build_system_prompt(user_message="기침만 있어요")
    assert "## 이번 손님 메시지 — 기침만 있는 증상 감지" in cough
    assert "코푸시럽에스" in cough and "프로스판" in cough

    complex_cough = ai_chat.build_system_prompt(user_message="기침,가래,두통이 있어요")
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" in complex_cough
    assert "코프 계열" in complex_cough

    # 어린이·조제약 요청·일반 두통에는 호흡기 동적 안내를 붙이지 않는다
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" not in ai_chat.build_system_prompt(user_message="아이 목이 아파요")
    assert "## 이번 손님 메시지 — 기침만 있는 증상 감지" not in ai_chat.build_system_prompt(user_message="기침만 있어요 조제약 원해요")
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" not in ai_chat.build_system_prompt(user_message="두통이 있어요")


@pytest.mark.parametrize("message, expect_category, expect_name, expect_focus", [
    ("기침,가래,두통이 있어요", "기침,가래 목 감기약", "화이투벤 코프연질캡슐 1박스 10캡슐", "throat_cof"),
    ("가래가 많아요", "기침,가래 목 감기약", "뮤코다인캡슐 1박스 10캡슐(기관지염,천식,부비동염효과)", "phlegm"),
    ("기침만 있어요", "기침,가래 목 감기약", "코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!)", "cough_only"),
    ("편도염이에요", "기침,가래 목 감기약", "화이투벤 코프연질캡슐 1박스 10캡슐", "throat_raw"),
])
def test_chat_expands_respiratory_symptom_to_throat_category(
    client, install_fake, stub_dk, message, expect_category, expect_name, expect_focus
):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": message})], stop_reason="tool_use"),
        FakeResponse([TextBlock(f"{expect_name}을 우선 추천해요.")]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": message}]}).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["search_menu"]
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == (expect_category,)
    assert data["products"] and data["products"][0]["name"] == expect_name
    system = fake.messages.calls[0]["system"]
    assert "get_category_items(category_name=\"기침,가래 목 감기약\")" in system
    # 도구 결과(원문)의 검색 응답에 증상 초점이 담긴다
    raw_tool_msg = fake.messages.calls[1]["messages"][-1]["content"][0]["content"]
    assert json.loads(raw_tool_msg)["respiratory_focus"] == expect_focus


# ---------------------------------------------------------------------------
# 미보유 약품 안내
# ---------------------------------------------------------------------------

def test_system_prompt_has_not_available_medicine_message():
    assert ai_chat.NOT_AVAILABLE_MESSAGE == "저희 약국에는 해당 약이 없습니다."
    prompt = ai_chat.build_system_prompt()
    # 미보유 약품은 오직 정확히 이 한 문장만 답하도록 지시한다
    assert "## 미보유 약품 (매장에 없는 약 — 최우선 규칙)" in prompt
    assert '오직 정확히 "저희 약국에는 해당 약이 없습니다." 이 한 문장만 답하세요' in prompt
    assert "다른 약을 그 약인 것처럼 돌려서 답하지 말고" in prompt
    assert '"매장 메뉴에 있는지 먼저 확인해 볼게요"·"매장 메뉴를 확인해 볼게요"처럼 확인 과정을 미리 말하거나 검색 과정을 설명하지 마세요' in prompt
    assert '검색 결과에 이름만 비슷하게 걸린 다른 제품' in prompt
    assert '"증상을 말씀해 주세요" 같은 추가 질문' in prompt
    assert "직원 상담·직원상담 버튼 안내 등 어떤 문장도 덧붙이지 마세요" in prompt
    # 단순 약 유무·재고 질문에는 병원 추천·불면증 진료 안내를 덧붙이지 않는다
    assert '"졸피뎀 있나요?"·"스틸녹스 있어요?"·"수면제 있나요?"처럼 약의 유무·재고만 묻는 질문에서는 병원 추천·불면증 진료 안내를 하지 마세요' in prompt
    assert "먼저 search_menu로 매장을 조회한 뒤, 없으면 정확히 \"저희 약국에는 해당 약이 없습니다.\" 한 문장만 답하세요" in prompt
    # 삭제된 빠른 질문 버튼 언급은 시스템 프롬프트에 없다
    assert "찾으시는 약이 없는 경우" not in prompt
    assert "[찾으시는 약이 없는 경우]" not in prompt
    assert "지금 메뉴에 없어요" in prompt  # 기존 문구도 유지


def test_normalize_chat_reply_missing_medicine_keeps_only_one_sentence():
    verbose = (
        "졸피뎀은 매장 메뉴에 있는지 먼저 확인해 볼게요.\n"
        "저희 약국에는 해당 약이 없습니다.\n"
        "졸피뎀 검색 결과로 나온 세타필·타다라필 제품은 이름만 비슷하게 걸린 것이라 관계없습니다.\n"
        "잡이 안 와서 찾으신다면 증상을 말씀해 주세요. 아래 [찾으시는 약이 없는 경우] 버튼으로 직원 상담을 요청하실 수 있어요."
    )
    assert ai_chat.normalize_chat_reply(verbose) == "저희 약국에는 해당 약이 없습니다."


def test_normalize_chat_reply_replaces_removed_button_with_current_staff_button():
    for removed in (
        "아래 [찾으시는 약이 없는 경우] 버튼으로 직원 상담을 요청하실 수 있어요.",
        '아래 "찾으시는 약이 없는 경우" 버튼으로 직원 상담을 요청하실 수 있어요.',
        "아래 '찾으시는 약이 없는 경우' 버튼으로 직원 상담을 요청하실 수 있어요.",
    ):
        normalized = ai_chat.normalize_chat_reply(removed)
        assert "찾으시는 약이 없는 경우" not in normalized
        assert "[약국 직원상담] 버튼으로 직원 상담을 요청하실 수 있어요." in normalized


def test_chat_specific_brand_missing_when_only_other_brands_returned(
    client, install_fake, stub_dk, monkeypatch
):
    # 손님은 '목앤스프레이'를 콕 집어 물었는데 검색 결과에 베타딘·유지카·프로폴리스 스프레이 같은
    # 다른 브랜드 제품만 돌아오고 AI가 '네, 있어요'라고 잘못 답해도,
    # 정확히 '저희 약국에는 해당 약이 없습니다.' 한 문장만 반환하고 상품 카드는 0개다.
    other_brand_sprays = [
        {
            "id": "901", "name": "베타딘 목 스프레이 1병", "price_vnd": 120000, "status": "판매중",
            "in_stock": True, "orderable_now": True, "stock": 10,
            "category_id": "75755", "category_name": "기침,가래 목 감기약",
        },
        {
            "id": "902", "name": "유지카 목 스프레이 30ml", "price_vnd": 110000, "status": "판매중",
            "in_stock": True, "orderable_now": True, "stock": 8,
            "category_id": "75755", "category_name": "기침,가래 목 감기약",
        },
        {
            "id": "903", "name": "프로폴리스 스프레이 Propolis spray 30ml", "price_vnd": 150000, "status": "판매중",
            "in_stock": True, "orderable_now": True, "stock": 5,
            "category_id": "75755", "category_name": "기침,가래 목 감기약",
        },
    ]

    def fuzzy_search(query, limit=10, *, with_description=True):
        # '목앤스프레이'든 '목 스프레이'든 단어 일부만 겹치는 다른 브랜드 제품만 돌려준다.
        items = list(other_brand_sprays[:limit])
        return {
            "shop_id": "7537", "query": query, "total_matches": len(items),
            "returned": len(items), "currency": "VND",
            "items": items,
        }

    monkeypatch.setattr(stub_dk, "search_products", fuzzy_search)
    fake = install_fake([
        # AI가 제품명을 '목 스프레이'로 바꿔 검색하고
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "목 스프레이"})], stop_reason="tool_use"),
        # 다른 브랜드 제품이 있다고 잘못 답하는 상황
        FakeResponse([TextBlock(
            "네, 있어요. 베타딘 목 스프레이, 유지카 목 스프레이, 프로폴리스 스프레이가 있어요."
        )]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "목앤스프레이 있나요?"}]}).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.NOT_AVAILABLE_MESSAGE == "저희 약국에는 해당 약이 없습니다."
    assert data["products"] == []  # 다른 브랜드 제품의 [담기] 카드도 붙지 않는다
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert '손님이 "목앤스프레이 있나요?"처럼 특정 브랜드·제품명을 콕 집어 물으면 그 제품명을 그대로 search_menu(query="목앤스프레이")로 검색하세요' in system
    assert '"목 스프레이"처럼 띄어 쓰거나 일반 명사로 바꿔 검색하지 마세요' in system
    assert '베타딘 목 스프레이·유지카 목 스프레이·프로폴리스 스프레이 등' in system
    assert '반드시 정확히 "저희 약국에는 해당 약이 없습니다." 한 문장만 답하세요' in system


def test_specific_brand_availability_guard_unit_cases():
    # 요청 제품명 추출
    assert ai_chat._requested_product_term("목앤스프레이 있나요?") == "목앤스프레이"
    assert ai_chat._requested_product_term("목앤 스프레이 재고 있나요?") == "목앤스프레이"
    assert ai_chat._requested_product_term("혹시 졸피뎀 있어요?") == "졸피뎀"

    other = [
        {"name": "베타딘 목 스프레이", "category_name": "기침,가래 목 감기약"},
        {"name": "유지카 목 스프레이", "category_name": "기침,가래 목 감기약"},
    ]
    exact = [{"name": "목앤스프레이 (목앤 스프레이)", "category_name": "기침,가래 목 감기약"}]
    assert ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", other, ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", exact, ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", [], ["search_menu"]) is True
    # 보유 중인 제품명·일반 명사·증상·카테고리 질문은 가드 대상이 아니다
    assert ai_chat.is_unavailable_specific_product_request("타이레놀 있나요?", [{"name": "타이레놀 500mg", "category_name": "진통해열/소염제"}], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request("비타민 있어요?", [{"name": "비타민C", "category_name": "건강기능식품"}], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request("두통약 있나요?", other, ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request("진통해열/소염제 뭐 있어요?", other, ["get_category_items"]) is False
    assert ai_chat.is_unavailable_specific_product_request("배송비 있나요?", other, ["get_shop_info"]) is False


def test_chat_missing_medicine_replies_only_not_available_message(
    client, install_fake, stub_dk, monkeypatch
):
    # 배달K 검색이 이름만 비슷한 다른 제품(타이레놀)을 돌려줬고 AI가 검색 과정을 장황하게 설명해도
    # 답변은 정확히 '저희 약국에는 해당 약이 없습니다.' 한 문장만 나가고 상품 카드도 붙지 않는다.
    original_search = stub_dk.search_products

    def fuzzy_search(query, limit=10, *, with_description=True):
        result = original_search(query, limit=limit, with_description=with_description)
        if not result.get("items"):
            result["items"] = [p for p in stub_dk.products if p["name"] == "타이레놀 500mg"]
            result["total_matches"] = len(result["items"])
            result["returned"] = len(result["items"])
        return result

    monkeypatch.setattr(stub_dk, "search_products", fuzzy_search)
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "졸피뎀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "졸피뎀은 매장 메뉴에 있는지 먼저 확인해 볼게요.\n"
            "저희 약국에는 해당 약이 없습니다.\n"
            "졸피뎀 검색 결과로 나온 타이레놀 500mg은 이름만 비슷하게 걸린 것이라 관계없습니다.\n"
            "증상을 말씀해 주세요. 아래 [찾으시는 약이 없는 경우] 버튼으로 직원 상담을 요청하실 수 있어요."
        )]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "졸피뎀 있나요?"}]}).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.NOT_AVAILABLE_MESSAGE == "저희 약국에는 해당 약이 없습니다."
    assert "찾으시는 약이 없는 경우" not in data["reply"]
    assert data["products"] == []  # 이름만 비슷하게 걸린 다른 약의 [담기] 카드도 붙지 않는다
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert '오직 정확히 "저희 약국에는 해당 약이 없습니다." 이 한 문장만 답하세요' in system
    assert "찾으시는 약이 없는 경우" not in system


# ---------------------------------------------------------------------------
# 병원 추천 규칙
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("병원 추천해줘", True),
        ("내과 병원 어디가 좋아요?", True),
        ("소아과 병원 알려주세요", True),
        ("피부과 병원 추천해 주세요", True),
        ("비뇨기과 병원 어디에 있어요?", True),
        ("두통이 있어요", False),
        ("타이레놀 있어요?", False),
        ("", False),
    ],
)
def test_is_hospital_recommendation_question(text, expected):
    assert ai_chat.is_hospital_recommendation_question(text) is expected


def test_system_prompt_has_hospital_recommendation_guide():
    prompt = ai_chat.build_system_prompt()
    assert "## 병원 추천 안내" in prompt
    for name in ("삼성하늘병원", "참사랑병원", "이안한방병원", "서울바른병원", "에이스피부과"):
        assert name in prompt, name
    assert "2군·7군" in prompt and "7군" in prompt and "소아 진료" in prompt
    assert "피부과·비뇨기과" in prompt
    # 심한 불면증·수면제(졸피뎀 등) 처방 관련 병원 안내는 신경과·정신과로
    assert ai_chat.INSOMNIA_HOSPITAL_MESSAGE == "심한 불면증은 신경과나 정신과 진료 보시고 약 처방 받으세요"
    assert ai_chat.INSOMNIA_HOSPITAL_MESSAGE in prompt
    assert "내과·일반·소아·피부과 병원을 권하지 말고" in prompt
    assert "신경과·정신과 병원 이름은 지어내지 마세요" in prompt
    # 병원·진료·처방 안내는 손님이 병원·의원·진료·처방·어느 과를 직접 물을 때만
    assert "심한 불면증·수면제(졸피뎀 등) 처방 관련 병원·진료 안내는 손님이 병원·의원·진료·처방·어느 과를 직접 물은 경우에만 적용하세요" in prompt
    assert '"졸피뎀 있나요?"·"스틸녹스 있어요?"·"수면제 있나요?"처럼 약의 유무·재고만 묻는 질문에서는 병원 추천·불면증 진료 안내를 하지 마세요' in prompt
    assert "없으면 정확히 \"저희 약국에는 해당 약이 없습니다.\" 한 문장만 답하고 \"" + ai_chat.INSOMNIA_HOSPITAL_MESSAGE + "\" 문구를 덧붙이지 마세요" in prompt
    assert "병원·의원·진료·처방·어느 과를 물을 때만 하세요" in prompt
    # 만 3세 미만 영유아 조제약 불가 안내는 기존 문구 그대로 유지
    assert ai_chat.UNDER3_COMPOUNDED_MESSAGE in prompt
    assert ai_chat.UNDER3_COMPOUNDED_MESSAGE == (
        "저희 약국은 만 3세 이상부터 조제약이 가능하여, 만 3세 미만 아이는 약국에서 조제약이 불가능합니다. "
        "병원에서 의사 진료를 받아보시길 바랍니다."
    )


def test_hospital_turn_hint_only_for_hospital_question():
    internal = ai_chat.build_system_prompt(user_message="내과 병원 추천해줘")
    assert "## 이번 손님 메시지 — 병원 추천 문의" in internal
    assert "삼성하늘병원" in internal and "참사랑병원" in internal and "이안한방병원" in internal and "서울바른병원" in internal
    assert "에이스피부과" in internal

    derm = ai_chat.build_system_prompt(user_message="피부과 및 비뇨기과 병원 추천해줘")
    assert "## 이번 손님 메시지 — 병원 추천 문의" in derm
    assert "에이스피부과" in derm

    assert "## 이번 손님 메시지 — 병원 추천 문의" not in ai_chat.build_system_prompt(user_message="두통이 있어요")
    assert "## 이번 손님 메시지 — 병원 추천 문의" not in ai_chat.build_system_prompt(user_message="타이레놀 얼마예요?")


@pytest.mark.parametrize("text", ["불면증", "심한 불면증이에요", "잠이 안 와요", "수면제", "졸피뎀 있나요?", "스틸녹스", "mất ngủ"])
def test_is_insomnia_related(text):
    assert ai_chat.is_insomnia_related(text) is True


@pytest.mark.parametrize("text", ["두통이 있어요", "타이레놀 있나요?", "피부과 병원 추천해줘", ""])
def test_is_insomnia_related_false(text):
    assert ai_chat.is_insomnia_related(text) is False


def test_hospital_turn_hint_for_insomnia_uses_neurology_psychiatry_only():
    # 직접 불면증 병원 질문
    hint = ai_chat.hospital_turn_hint("불면증 병원 추천해줘")
    assert hint == ai_chat.INSOMNIA_HOSPITAL_TURN_HINT
    assert "심한 불면증은 신경과나 정신과 진료 보시고 약 처방 받으세요" in hint
    assert "내과·일반·소아·피부과·비뇨기과 병원" in hint and "권하지 마세요" in hint
    assert "삼성하늘병원" not in hint and "에이스피부과" not in hint

    # 졸피뎀·수면제 문의 뒤 이어지는 병원 추천 질문 (직전 문맥으로 감지)
    followup = ai_chat.build_system_prompt(
        user_message="병원 추천해줘",
        symptom_context="졸피뎀 있나요? 병원 추천해줘",
    )
    assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" in followup
    assert "## 이번 손님 메시지 — 병원 추천 문의" not in followup
    assert ai_chat.INSOMNIA_HOSPITAL_MESSAGE in followup

    # 수면제 처방·진료를 어디서 받을지 묻는 표현도 잡는다
    care = ai_chat.build_system_prompt(user_message="수면제 처방 받으려면 어디 가야 해요?")
    assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" in care

    # 단순 졸피뎀 재고 문의에는 병원 힌트를 붙이지 않는다
    availability = ai_chat.build_system_prompt(user_message="졸피뎀 있나요?")
    assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" not in availability
    assert "## 이번 손님 메시지 — 병원 추천 문의" not in availability

    # 불면증이 아닌 일반 병원 질문은 기존 힌트 그대로
    assert ai_chat.hospital_turn_hint("피부과 병원 추천해줘") == ai_chat.HOSPITAL_RECOMMEND_TURN_HINT


def test_insomnia_stock_question_does_not_get_hospital_guidance_unless_asked():
    # 단순 약 유무·재고 질문에는 불면증 병원 힌트를 붙이지 않는다
    for question in ("졸피뎀 있나요?", "스틸녹스 있어요?", "수면제 있나요?", "졸피뎀 재고 있나요?"):
        assert ai_chat.is_insomnia_related(question) is True
        assert ai_chat.hospital_turn_hint(question) == "", question
        prompt = ai_chat.build_system_prompt(user_message=question)
        assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" not in prompt
        # 기본 규칙에는 여전히 구분 지침이 들어 있다
        assert "## 미보유 약품 (매장에 없는 약 — 최우선 규칙)" in prompt
        assert "병원 추천·불면증 진료 안내를 하지 마세요" in prompt

    # 병원·의원·진료·처방·어느 과를 물을 때만 신경과·정신과 안내 힌트가 붙는다
    for question in (
        "졸피뎀 처방 받을 수 있나요?",
        "수면제는 어느 과에서 처방받나요?",
        "불면증 병원 추천해줘",
        "수면제 처방 받으려면 어디 가야 해요?",
    ):
        assert ai_chat.hospital_turn_hint(question) == ai_chat.INSOMNIA_HOSPITAL_TURN_HINT, question
        assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" in ai_chat.build_system_prompt(user_message=question)


def test_chat_insomnia_stock_question_prompt_has_no_hospital_turn_hint(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(ai_chat.NOT_AVAILABLE_MESSAGE)]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "졸피뎀 있나요?"}]}).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.NOT_AVAILABLE_MESSAGE == "저희 약국에는 해당 약이 없습니다."
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" not in system
    assert "## 이번 손님 메시지 — 병원 추천 문의" not in system
    assert "\"졸피뎀 있나요?\"·\"스틸녹스 있어요?\"·\"수면제 있나요?\"처럼 약의 유무·재고만 묻는 질문에서는 병원 추천·불면증 진료 안내를 하지 마세요" in system
    assert "먼저 search_menu로 매장을 조회한 뒤, 없으면 정확히 \"저희 약국에는 해당 약이 없습니다.\" 한 문장만 답하세요" in system


def test_chat_insomnia_hospital_followup_gets_neurology_psychiatry_hint(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(ai_chat.INSOMNIA_HOSPITAL_MESSAGE + ".")]),
    ])
    data = client.post("/api/chat", json={"messages": [
        {"role": "user", "content": "졸피뎀 있나요?"},
        {"role": "assistant", "content": "저희 약국에는 해당 약이 없습니다."},
        {"role": "user", "content": "병원 추천해줘"},
    ]}).json()
    assert data["ok"] is True
    assert data["tools_used"] == []
    assert stub_dk.calls == []
    assert data["reply"] == ai_chat.INSOMNIA_HOSPITAL_MESSAGE + "."
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" in system
    assert "## 이번 손님 메시지 — 병원 추천 문의" not in system
    assert ai_chat.INSOMNIA_HOSPITAL_MESSAGE in system
    assert "내과·일반·소아·피부과·비뇨기과 병원" in system and "권하지 마세요" in system


def test_chat_hospital_question_gets_hospital_hint_without_tools(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(
            "내과 질환은 2군·7군 삼성하늘병원, 7군 참사랑병원, 이안한방병원, 서울바른병원(소아 진료)을 추천해요. "
            "피부과·비뇨기과 질환은 에이스피부과를 추천해요."
        )]),
    ])
    data = client.post("/api/chat", json={"messages": [{"role": "user", "content": "추천하는 병원 알려줘"}]}).json()
    assert data["ok"] is True
    assert data["tools_used"] == []
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 병원 추천 문의" in system
    assert "삼성하늘병원" in system and "에이스피부과" in system
    assert stub_dk.calls == []
