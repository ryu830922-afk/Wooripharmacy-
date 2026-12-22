# -*- coding: utf-8 -*-
"""유통기한 6개월 이하 약품 확인 안내 + 약 추천 전 메뉴 설명(description) 확인 회귀 테스트.

- 유통기한 파싱(YYYY-MM-DD · YYYY.MM.DD · YYYY/MM/DD · YYYY-MM 말일 · YYYY년 M월 D일 · description)
- 오늘(호치민) 2026-12-22 고정 기준 6개월 이하 판정(지난 날짜 포함, 경계 2027-06-22)
- /api/chat 추천 카드에 6개월 이하 약이 있으면 '※ 유통기한 확인부탁드립니다: 상품명 (유통기한 YYYY-MM-DD)'을
  전체메뉴보기 멘트 바로 위에 한 번만 붙인다 (6개월 초과·표기 없음 → 미부착, 중복 미부착)
- 시스템 프롬프트의 '약 추천 전 메뉴 설명 확인 · get_product_detail' 규칙과 도구 스펙
- 상품 카드·상품 정보 조립 시 description 보존 및 get_product_detail 결과 병합
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

import ai_chat
import server
import shop_policy
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, install_fake  # noqa: F401

VN_TZ = timezone(timedelta(hours=7))
TODAY = date(2026, 12, 22)

NEODEX_NAME = "네오덱스 안연고 5g (유통기한 2027-04-22)"
PANTEC_NAME = "판텍큐 노즈연질캡슐 1박스 10캡슐 (유통기한 2027-06-19)"
OPTIMY_NAME = "옵티마이 점안액(토브라마이신) (유통기한 2027-06-26)"
ROHTO_LYCEE_NAME = "V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)"

NOTICE = ai_chat.EXPIRY_CHECK_NOTICE_TEXT  # "유통기한 확인부탁드립니다"


@pytest.fixture()
def vn_today_2026_12_22(monkeypatch):
    """오늘(호치민) 2026-12-22 12:00 고정 — 유통기한 6개월 경계를 2027-06-22 로 맞춘다."""
    fixed = datetime(2026, 12, 22, 12, 0, 0, tzinfo=VN_TZ)
    monkeypatch.setattr(shop_policy, "vn_now", lambda: fixed)
    return fixed


def _user_msg(text: str) -> dict:
    return {"messages": [{"role": "user", "content": text}]}


# ---------------------------------------------------------------------------
# 1) 유통기한 파싱 · 6개월 이하 판정
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "name, expected",
    [
        (NEODEX_NAME, date(2027, 4, 22)),
        (PANTEC_NAME, date(2027, 6, 19)),
        (OPTIMY_NAME, date(2027, 6, 26)),
        (ROHTO_LYCEE_NAME, date(2027, 11, 25)),
        ("테스트약 유통기한 2027-05-31", date(2027, 5, 31)),
        ("테스트약 유통기한 2027.05.31", date(2027, 5, 31)),
        ("테스트약 유통기한 2027/05/01", date(2027, 5, 1)),
        ("테스트약 유통기한 2027. 5. 31", date(2027, 5, 31)),
        ("테스트약 유통기한 2027년 5월 31일", date(2027, 5, 31)),
        # 연·월만 있으면 그 달 말일 기준 (2027-02 → 2027-02-28)
        ("테스트약 유통기한 2027-02", date(2027, 2, 28)),
        ("테스트약 유통기한 2027-05", date(2027, 5, 31)),
        ("인공눈물 큐티스 1병 15ml", None),
        ("유통기한 2027-13-01", None),  # 없는 달은 파싱 실패
    ],
)
def test_extract_expiry_date_parses_supported_formats(name, expected):
    assert ai_chat.extract_expiry_date(name) == expected


def test_extract_expiry_date_reads_description_when_name_has_none():
    assert ai_chat.extract_expiry_date("테스트 약", "눈 건조에 사용 (유통기한 2027-05-31)") == date(2027, 5, 31)
    assert ai_chat.extract_expiry_date("테스트 약 (유통기한 2027-04-22)", "유통기한 2027-06-19") == date(2027, 4, 22)


@pytest.mark.parametrize(
    "name, expected",
    [
        (NEODEX_NAME, True),           # 2027-04-22 (4개월 남음)
        (PANTEC_NAME, True),           # 2027-06-19 (약 5.9개월 남음)
        (OPTIMY_NAME, False),          # 2027-06-26 (6개월 초과)
        (ROHTO_LYCEE_NAME, False),     # 2027-11-25 (11개월 남음)
        ("인공눈물 큐티스 1병 15ml", False),  # 유통기한 표기 없음
        # 경계: 오늘 2026-12-22 + 6개월 = 2027-06-22
        ("경계약 (유통기한 2027-06-22)", True),
        ("경계약 (유통기한 2027-06-23)", False),
        # 이미 지난 날짜도 확인 안내 대상
        ("지난약 (유통기한 2026-01-01)", True),
        # 연·월만 있는 표기는 말일 기준: 2027-06-30 > 2027-06-22
        ("연월약 (유통기한 2027-06)", False),
        ("연월약 (유통기한 2027-05)", True),
    ],
)
def test_is_expiry_within_months_fixed_today_2026_12_22(name, expected):
    assert ai_chat.is_expiry_within_months(name, TODAY, months=6) is expected


def test_is_expiry_within_months_checks_description_and_product_dict():
    assert ai_chat.is_expiry_within_months(
        "테스트 약", TODAY, description="효능 설명 (유통기한 2027-05-31)"
    ) is True
    card = {"name": "테스트 약", "description": "효능 설명 (유통기한 2027-05-31)"}
    assert ai_chat.is_expiry_within_months(card, TODAY) is True
    over = {"name": "테스트 약", "description": "효능 설명 (유통기한 2027-08-01)"}
    assert ai_chat.is_expiry_within_months(over, TODAY) is False


def test_is_expiry_within_months_default_today_uses_ho_chi_minh_date(vn_today_2026_12_22):
    assert ai_chat.is_expiry_within_months("경계약 (유통기한 2027-06-22)") is True
    assert ai_chat.is_expiry_within_months("경계약 (유통기한 2027-06-23)") is False
    # UTC 2026-12-21 18:00 = 호치민 2026-12-22 01:00 → 호치민 날짜(12-22) 기준으로 판정
    utc_dt = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)
    assert ai_chat.is_expiry_within_months("경계약 (유통기한 2027-06-22)", utc_dt) is True
    assert ai_chat.is_expiry_within_months("경계약 (유통기한 2027-06-23)", utc_dt) is False


def test_add_months_clamps_to_month_end():
    assert ai_chat.add_months(date(2026, 12, 22), 6) == date(2027, 6, 22)
    assert ai_chat.add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)
    assert ai_chat.add_months(date(2027, 12, 31), 6) == date(2028, 6, 30)


# ---------------------------------------------------------------------------
# 2) 유통기한 확인 안내 문구 부착 · 위치 · 중복 방지
# ---------------------------------------------------------------------------

def test_append_expiry_check_notice_attaches_for_within_six_months():
    cards = [{"name": NEODEX_NAME}]
    out = ai_chat.append_expiry_check_notice("추천해요.", cards, today=TODAY)
    assert out == (
        "추천해요.\n\n"
        f"※ {NOTICE}: {NEODEX_NAME}"
    )


def test_append_expiry_check_notice_lists_only_qualifying_products(vn_today_2026_12_22):
    cards = [
        {"name": NEODEX_NAME},
        {"name": OPTIMY_NAME},
        {"name": ROHTO_LYCEE_NAME},
        {"name": "인공눈물 큐티스 1병 15ml"},
        {"name": PANTEC_NAME},
    ]
    out = ai_chat.append_expiry_check_notice("추천해요.", cards)
    assert f"※ {NOTICE}: {NEODEX_NAME}, {PANTEC_NAME}" in out
    assert OPTIMY_NAME not in out and ROHTO_LYCEE_NAME not in out and "큐티스" not in out


def test_append_expiry_check_notice_none_for_over_six_months_or_no_expiry():
    cards = [{"name": OPTIMY_NAME}, {"name": ROHTO_LYCEE_NAME}, {"name": "인공눈물 큐티스 1병 15ml"}]
    text = "옵티마이 점안액(토브라마이신) (유통기한 2027-06-26)을 추천해요."
    out = ai_chat.append_expiry_check_notice(text, cards, today=TODAY)
    assert out == text
    assert NOTICE not in out


def test_append_expiry_check_notice_uses_description_expiry():
    cards = [{"name": "테스트 안약 10ml", "description": "눈 건조증 치료 (유통기한 2027.05.31)"}]
    out = ai_chat.append_expiry_check_notice("추천해요.", cards, today=TODAY)
    assert f"※ {NOTICE}: 테스트 안약 10ml (유통기한 2027-05-31)" in out


def test_append_expiry_check_notice_does_not_duplicate_existing_notice():
    for existing in (
        f"추천해요.\n\n※ {NOTICE}: {NEODEX_NAME}",
        "추천해요. 유통기한 확인 부탁드립니다.",
        "추천해요(유통기한확인부탁드립니다)",
    ):
        out = ai_chat.append_expiry_check_notice(existing, [{"name": NEODEX_NAME}], today=TODAY)
        assert out == existing


def test_expiry_notice_is_placed_right_above_more_menu_footer():
    cards = [{"name": NEODEX_NAME}]
    out = ai_chat.append_expiry_check_notice("추천해요.", cards, today=TODAY)
    out = ai_chat.append_more_menu_footer(out)
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[-1] == ai_chat.MORE_MENU_FOOTER_TEXT
    assert lines[-2] == f"※ {NOTICE}: {NEODEX_NAME}"
    assert out.endswith(ai_chat.MORE_MENU_FOOTER_TEXT)


def test_expiry_notice_inserted_above_footer_when_model_already_wrote_footer():
    text = "추천해요.\n\n" + ai_chat.MORE_MENU_FOOTER_TEXT
    out = ai_chat.append_expiry_check_notice(text, [{"name": NEODEX_NAME}], today=TODAY)
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines == ["추천해요.", f"※ {NOTICE}: {NEODEX_NAME}", ai_chat.MORE_MENU_FOOTER_TEXT]
    # append_more_menu_footer 는 이미 있는 멘트를 중복으로 붙이지 않는다
    assert ai_chat.append_more_menu_footer(out) == out


# ---------------------------------------------------------------------------
# 3) 시스템 프롬프트 · 도구 스펙 — 메뉴 설명 확인 · 유통기한 안내 규칙
# ---------------------------------------------------------------------------

def test_static_prompt_requires_menu_description_check_before_recommending():
    prompt = ai_chat.build_system_prompt()
    assert "## 최우선 규칙 — 약 추천 전 메뉴 설명(description)으로 증상 일치 확인" in prompt
    assert "약을 추천하기 전에는 반드시 메뉴 설명(description: 효능·적응증·증상 안내)을 확인해" in prompt
    assert "get_category_items 결과에는 상품 설명(description)이 없습니다" in prompt
    assert "get_product_detail(product_id=상품 id)로 실제 메뉴 설명을 조회해" in prompt
    assert "설명 없이 상품명만 보고 효능을 추측하지 마세요" in prompt


def test_static_prompt_includes_expiry_six_month_notice_rule():
    prompt = ai_chat.build_system_prompt()
    assert "유통기한 확인부탁드립니다" in prompt
    assert "6개월 이하로 남았으면" in prompt
    assert "전체메뉴보기 안내 바로 위에" in prompt


def test_tool_specs_include_get_product_detail_and_category_points_to_it():
    names = [t["name"] for t in ai_chat.TOOL_SPECS]
    assert "get_product_detail" in names
    spec = next(t for t in ai_chat.TOOL_SPECS if t["name"] == "get_product_detail")
    assert spec["input_schema"]["required"] == ["product_id"]
    assert set(spec["input_schema"]["properties"]) == {"product_id"}
    assert "description" in spec["description"]
    cat_spec = next(t for t in ai_chat.TOOL_SPECS if t["name"] == "get_category_items")
    assert "get_product_detail" in cat_spec["description"]
    assert callable(server.chat_service.tools.get("get_product_detail"))


def test_server_get_product_detail_tool_returns_description(stub_dk):
    data = json.loads(server.get_product_detail("101"))
    assert data["product"]["id"] == "101"
    assert data["product"]["description"] == "해열·진통제"
    assert stub_dk.calls[-1][0] == "get_product_detail"
    assert "error" in json.loads(server.get_product_detail(""))
    assert "error" in json.loads(server.get_product_detail("999999"))
    # MCP 도구 목록(5개)은 그대로 — get_product_detail 은 /api/chat 전용 도구다.
    assert server.TOOL_NAMES == [
        "get_shop_info", "search_menu", "list_categories", "get_category_items", "get_sold_out_items"
    ]


def test_collect_products_merges_description_from_get_product_detail():
    found: dict[str, dict] = {}
    shop_box: dict = {}
    ai_chat._collect_products(
        "get_category_items",
        json.dumps({"items": [{"id": "1", "name": "테스트 약", "price_vnd": 1000}]}, ensure_ascii=False),
        found, shop_box,
    )
    assert "description" not in found["1"]
    ai_chat._collect_products(
        "get_product_detail",
        json.dumps(
            {"product": {"id": "1", "name": "테스트 약", "description": "효능 설명 (유통기한 2027-05-31)"}},
            ensure_ascii=False,
        ),
        found, shop_box,
    )
    assert found["1"]["description"] == "효능 설명 (유통기한 2027-05-31)"


# ---------------------------------------------------------------------------
# 4) /api/chat 통합 — 오늘 2026-12-22 고정
# ---------------------------------------------------------------------------

def test_chat_adds_expiry_notice_for_neodex_before_footer(client, install_fake, stub_dk, vn_today_2026_12_22):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": ai_chat.EYE_CATEGORY_NAME})], stop_reason="tool_use"),
        FakeResponse([TextBlock(f"눈 옆 상처에는 {NEODEX_NAME}을 추천해요. 사용 전 약사 확인 후 사용하시는 게 안전해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈옆에 상처났어요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["2150502"]
    reply = data["reply"]
    assert f"※ {NOTICE}: {NEODEX_NAME}" in reply
    lines = [line for line in reply.splitlines() if line.strip()]
    assert lines[-2] == f"※ {NOTICE}: {NEODEX_NAME}"
    assert lines[-1] == ai_chat.MORE_MENU_FOOTER_TEXT
    assert reply.index(NOTICE) < reply.index(ai_chat.MORE_MENU_FOOTER_TEXT)


def test_chat_adds_expiry_notice_for_pantec_within_six_months(client, install_fake, stub_dk, vn_today_2026_12_22):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "판텍큐"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(f"콧물·코막힘에는 {PANTEC_NAME}을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("판텍큐 노즈연질캡슐 어떤 약이에요")).json()
    assert data["ok"] is True
    assert "2257683" in [c["id"] for c in data["products"]]
    assert f"※ {NOTICE}: {PANTEC_NAME}" in data["reply"]
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)


@pytest.mark.parametrize(
    "query, reply_name, product_id",
    [
        ("옵티마이", OPTIMY_NAME, "2150495"),        # 2027-06-26 → 6개월 초과
        ("리세", ROHTO_LYCEE_NAME, "2284683"),       # 2027-11-25 → 11개월 남음
        ("큐티스", "인공눈물 큐티스 1병 15ml", "3565846"),  # 유통기한 표기 없음
    ],
)
def test_chat_no_expiry_notice_for_over_six_months_or_no_expiry(
    client, install_fake, stub_dk, vn_today_2026_12_22, query, reply_name, product_id
):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": query})], stop_reason="tool_use"),
        FakeResponse([TextBlock(f"{reply_name}을 추천해요. 사용 전 약사 확인 후 사용하시는 게 안전해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg(f"{query} 제품 정보 알려줘")).json()
    assert data["ok"] is True
    assert product_id in [c["id"] for c in data["products"]]
    assert NOTICE not in data["reply"]
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)


def test_chat_expiry_notice_lists_only_products_within_six_months(client, install_fake, stub_dk, vn_today_2026_12_22):
    install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "search_menu", {"query": "네오덱스"}),
            ToolUseBlock("tu_2", "search_menu", {"query": "옵티마이"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(f"{NEODEX_NAME}과 {OPTIMY_NAME} 두 가지가 있어요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("네오덱스랑 옵티마이 보여줘")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "2150502" in ids and "2150495" in ids
    assert f"※ {NOTICE}: {NEODEX_NAME}" in data["reply"]
    assert f"{OPTIMY_NAME} (유통기한" not in data["reply"]
    assert data["reply"].count(NOTICE) == 1


def test_chat_expiry_notice_not_duplicated_when_reply_already_has_it(client, install_fake, stub_dk, vn_today_2026_12_22):
    reply = (
        f"눈 옆 상처에는 {NEODEX_NAME}을 추천해요.\n\n"
        f"※ {NOTICE}: {NEODEX_NAME}"
    )
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": ai_chat.EYE_CATEGORY_NAME})], stop_reason="tool_use"),
        FakeResponse([TextBlock(reply)]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈옆에 상처났어요")).json()
    assert data["ok"] is True
    assert data["reply"].count(NOTICE) == 1
    assert data["reply"].count(ai_chat.MORE_MENU_FOOTER_TEXT) == 1
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)


def test_chat_expiry_notice_from_description_only_expiry_and_card_keeps_description(
    client, install_fake, stub_dk, vn_today_2026_12_22
):
    desc = "눈 건조증에 사용하는 점안액 (유통기한 2027.05.31)"
    stub_dk.eye_products.append({
        "id": "900001",
        "name": "테스트 점안액 10ml",
        "price_vnd": 50000,
        "price_text": "50,000동",
        "status": "판매중",
        "in_stock": True,
        "is_sold_out": False,
        "orderable_now": True,
        "stock": 5,
        "stock_tracked": True,
        "category_id": "52706",
        "category_name": "안약/안연고/안대(렌즈세척제포함)",
        "has_options": False,
        "description": desc,
    })
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "테스트 점안액"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("테스트 점안액 10ml을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("테스트 점안액 있어요")).json()
    assert data["ok"] is True
    card = next(c for c in data["products"] if c["id"] == "900001")
    assert card["description"] == desc
    assert f"※ {NOTICE}: 테스트 점안액 10ml (유통기한 2027-05-31)" in data["reply"]
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)


def test_chat_get_product_detail_tool_returns_menu_description_to_model(
    client, install_fake, stub_dk, vn_today_2026_12_22, monkeypatch
):
    """get_category_items 결과(설명 없음) 뒤 get_product_detail 로 실제 메뉴 설명을 확인하는 흐름."""
    original = stub_dk.get_product_detail

    def detail_lookup(pid):
        for pool in (stub_dk.products, stub_dk.eye_products, stub_dk.rhinitis_products):
            for product in pool:
                if str(product.get("id")) == str(pid):
                    stub_dk._record("get_product_detail", pid)
                    return dict(product)
        return original(pid)

    monkeypatch.setattr(stub_dk, "get_product_detail", detail_lookup)
    # get_category_items 결과에는 설명이 없다는 실제 API 동작을 재현한다.
    original_category = stub_dk.get_category_items

    def category_without_description(category_name, *, on_sale_only=False):
        result = original_category(category_name, on_sale_only=on_sale_only)
        # 원본 stub 상품을 건드리지 않도록 설명만 뗀 사본을 돌려준다.
        result["items"] = [
            {k: v for k, v in item.items() if k != "description"}
            for item in (result.get("items") or [])
        ]
        return result

    monkeypatch.setattr(stub_dk, "get_category_items", category_without_description)

    fake = install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "get_category_items", {"category_name": ai_chat.EYE_CATEGORY_NAME}),
            ToolUseBlock("tu_2", "get_product_detail", {"product_id": "2150502"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(f"눈 옆 상처에는 {NEODEX_NAME}을 추천해요. 사용 전 약사 확인 후 사용하시는 게 안전해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("눈옆에 상처났어요")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items", "get_product_detail"]
    # 두 번째 호출에서 모델이 받은 get_product_detail 결과에 실제 메뉴 설명이 들어 있다
    tool_results = fake.messages.calls[1]["messages"][-1]["content"]
    detail_result = next(b for b in tool_results if b["tool_use_id"] == "tu_2")
    detail_payload = json.loads(detail_result["content"])
    assert "감수성균에 의한 결막염" in detail_payload["product"]["description"]
    # 추천 카드에도 description 이 보존된다
    card = next(c for c in data["products"] if c["id"] == "2150502")
    assert "감수성균에 의한 결막염" in card["description"]
    # description 확인을 마친 뒤에도 6개월 이하 유통기한 안내가 붙는다
    assert f"※ {NOTICE}: {NEODEX_NAME}" in data["reply"]
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)
