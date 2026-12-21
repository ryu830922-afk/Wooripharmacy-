# -*- coding: utf-8 -*-
"""증상·질환 문의('어깨결림 있어요' 등)를 특정 제품 미보유로 오인해 차단하지 않는지 검증."""

from __future__ import annotations

import pytest

import ai_chat
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, install_fake  # noqa: F401


def _user_msg(text: str) -> dict:
    return {"messages": [{"role": "user", "content": text}]}


UNRELATED_ITEMS = [
    {"name": "베타딘 목 스프레이 1병", "category_name": "기침,가래 목 감기약"},
    {"name": "유지카 목 스프레이 30ml", "category_name": "기침,가래 목 감기약"},
]


@pytest.mark.parametrize(
    "message",
    [
        "어깨결림 있어요",
        "근육통 있어요",
        "편두통 있어요",
        "설사 있어요",
        "어깨결림이 있어요",
        "근육통이 있어요",
        "어지럼증 있어요",
        "두통 있어요",
        "복통 있어요",
        "목통증 있어요",
        "몸살 있어요",
        "빈혈 있어요",
        "생리통 있어요",
        "두드러기 있어요",
        "구내염 있어요",
    ],
)
def test_symptom_questions_are_not_treated_as_unavailable_specific_product(message):
    assert ai_chat.is_symptom_or_condition_query(message) is True
    # 검색 결과가 비어 있어도, 다른 제품만 돌아와도 미보유 특정 제품 가드에 걸리지 않는다.
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request(
        message, UNRELATED_ITEMS, ["get_category_items", "search_menu", "get_shop_info"]
    ) is False


@pytest.mark.parametrize(
    "message",
    ["목앤스프레이 있나요?", "졸피뎀 있나요?", "졸피뎀 있어요?", "스틸녹스 있어요?", "게보린 있어요?"],
)
def test_actual_product_availability_questions_still_trigger_guard(message):
    assert ai_chat.is_symptom_or_condition_query(message) is False
    assert ai_chat.is_unavailable_specific_product_request(message, UNRELATED_ITEMS, ["search_menu"]) is True
    assert ai_chat.is_unavailable_specific_product_request(message, [], ["search_menu"]) is True


DAM_REPLY = (
    "어깨결림·근육통에는 리렉스담정(진통+근육이완제), "
    "탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!, "
    "살롱파스 통증 완화 패치 Salonpas 1박스- 3매를 함께 추천해요. "
    "증상이 심한 경우 조제약으로 담·근육통약을 안내받을 수 있어요."
)
MIGRAINE_REPLY = (
    "편두통에는 타이레놀 500mg과 "
    "탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!를 추천해요. "
    "증상이 심한 경우 조제약으로 편두통약을 안내받을 수 있어요."
)
DIARRHEA_REPLY = (
    "설사 증상만 있으실 때는 재고 있는 지사제 중 "
    "스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16), "
    "로페스탑(지사제) 10캡슐 ( 9살부터 복용 가능), 듀오레플러스(지사제) 1박스 10정을 추천해요. "
    "증상이 심한 경우 조제약으로 장염약을 안내받을 수 있어요."
)


@pytest.mark.parametrize(
    "message, tools, reply_text",
    [
        (
            "어깨결림 있어요",
            [
                ("get_category_items", {"category_name": "근육이완제/파스류"}),
                ("search_menu", {"query": "어깨결림"}),
                ("get_category_items", {"category_name": "진통해열/소염제"}),
            ],
            DAM_REPLY,
        ),
        (
            "근육통 있어요",
            [
                ("get_category_items", {"category_name": "근육이완제/파스류"}),
                ("search_menu", {"query": "근육통"}),
                ("get_category_items", {"category_name": "진통해열/소염제"}),
            ],
            DAM_REPLY,
        ),
        (
            "편두통 있어요",
            [
                ("get_category_items", {"category_name": "진통해열/소염제"}),
                ("search_menu", {"query": "편두통"}),
            ],
            MIGRAINE_REPLY,
        ),
        (
            "설사 있어요",
            [
                ("get_category_items", {"category_name": "설사 지사제/위경련 및 복통약"}),
                ("search_menu", {"query": "설사"}),
            ],
            DIARRHEA_REPLY,
        ),
    ],
)
def test_chat_symptom_question_returns_recommendation_cards(client, install_fake, stub_dk, message, tools, reply_text):
    tool_blocks = [
        ToolUseBlock(f"tu_{i}", name, args) for i, (name, args) in enumerate(tools, start=1)
    ]
    fake = install_fake([
        FakeResponse(tool_blocks, stop_reason="tool_use"),
        FakeResponse([TextBlock(reply_text)]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    # 미보유 안내 문장으로 덮어쓰지 않고 추천 카드를 그대로 돌려준다.
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE
    assert data["products"], f"{message}: 추천 카드가 비어 있음"
    names = [p["name"] for p in data["products"]]

    if message in ("어깨결림 있어요", "근육통 있어요"):
        assert any("리렉스담정" in n for n in names)
        assert any("탁센 나프록센" in n for n in names)
        assert any(("파스" in n or "케토톱" in n) for n in names)
        system = fake.messages.calls[0]["system"]
        assert "## 이번 손님 메시지 — 근육통·담·결림 단독 증상 감지" in system
    elif message == "편두통 있어요":
        assert any("탁센 나프록센" in n for n in names)
        system = fake.messages.calls[0]["system"]
        assert "## 이번 손님 메시지 — 편두통 감지 (탁센 나프록센 · 진통소염제 코너 우선)" in system
    else:
        assert all("지사제" in n for n in names)
        assert set(p["id"] for p in data["products"]) >= {"811", "812", "813"}
        system = fake.messages.calls[0]["system"]
        assert "## 이번 손님 메시지 — 설사 단독 증상 감지 (지사제 일반의약품 우선)" in system
