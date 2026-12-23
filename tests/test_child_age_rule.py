# -*- coding: utf-8 -*-
"""아이·어린이 문의 나이 먼저 묻기 규칙 · 소아 조제약(L25) 옵션 나이/몸무게 필수 입력 검증."""

from __future__ import annotations

import pytest

import ai_chat
import orders as orders_mod
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, _user_msg, install_fake  # noqa: F401

CHILD_QUESTION_MESSAGES = [
    "아이가 열이 나요",
    "아들 감기약 추천해주세요",
    "어린이 콧물약 있나요?",
    "소아 해열제 있나요?",
    "유아 설사약",
    "딸이 기침해요",
]


# ---------------------------------------------------------------------------
# 1) 아이 키워드 감지 · 나이 감지 · 나이 질문 필요 판단
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    CHILD_QUESTION_MESSAGES
    + [
        "우리아들 감기약",
        "우리딸이 열나요",
        "아이 열나요",
        "아이들이 아파요",
        "아이한테 먹여요",
        "어린이감기약",
        "소아용 해열제",
    ],
)
def test_mentions_child_keyword_true(text):
    assert ai_chat.mentions_child_keyword(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "프렌즈 아이엔젤 있나요?",
        "아이스팩 있나요?",
        "아이폰 충전기",
        "아이디 찾기",
        "아이패드",
        "아이비",
        "아이템",
        "아이돌",
        "딸기 주스",
        "소아과 어디 있어요?",
        "타이레놀 있나요?",
        "감기약 있어요?",
        "",
    ],
)
def test_mentions_child_keyword_false_no_false_positive(text):
    assert ai_chat.mentions_child_keyword(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "6살 아이가 열이 나요",
        "만 3세 유아 콧물",
        "아이가 18개월인데 콧물나요",
        "5살이에요",
        "초등학생",
        "초1",
        "초6학년",
        "중학생",
        "신생아",
        "돌",
        "돌이에요",
        "돌 아기",
        "백일 아기",
        "두 돌",
        "다섯 살 아이",
    ],
)
def test_has_child_age_true(text):
    assert ai_chat.has_child_age(text) is True


@pytest.mark.parametrize("text", ["아이가 열이 나요", "아들 감기약 추천해주세요", "딸이 기침해요", "열이 나요"])
def test_has_child_age_false(text):
    assert ai_chat.has_child_age(text) is False


@pytest.mark.parametrize("text", CHILD_QUESTION_MESSAGES + ["어린이 영양제 추천해줘"])
def test_needs_child_age_question_true_when_keyword_without_age(text):
    assert ai_chat.needs_child_age_question(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "6살 아이가 열이 나요",
        "만 3세 유아 콧물",
        "아이가 18개월인데 콧물나요",
        "초등학생 아이 감기약",
        "프렌즈 아이엔젤 있나요?",
        "아이스팩 있나요?",
        "타이레놀 있나요?",
        "텐텐츄정 있나요?",
        "어린이 타이레놀 있어요?",
        "",
    ],
)
def test_needs_child_age_question_false_when_age_known_or_unrelated(text):
    assert ai_chat.needs_child_age_question(text) is False


def test_needs_child_age_question_multiturn():
    # 1턴: 나이 없음 → 질문 필요 / 2턴: "5살이에요" → 나이 확인됨
    assert ai_chat.needs_child_age_question("아이가 열이 나요") is True
    assert ai_chat.needs_child_age_question("5살이에요", "아이가 열이 나요") is False
    assert ai_chat.needs_child_age_question("아이가 열이 나요", "아이가 열이 나요 5살이에요") is False
    # 나이를 아직 답하지 않은 후속 턴은 여전히 질문 필요
    assert ai_chat.needs_child_age_question("열이 38도예요", "아이가 열이 나요") is True


# ---------------------------------------------------------------------------
# 2) 시스템 프롬프트 · 미보유 가드 · 카드 · 버튼
# ---------------------------------------------------------------------------

def test_static_prompt_and_dynamic_hint_for_child_age_question():
    static_prompt = ai_chat.build_system_prompt()
    assert "## 최우선 규칙 — 아이·어린이 문의는 나이 먼저 확인" in static_prompt
    assert "아이 나이가 어떻게 되나요?" in static_prompt
    assert "약 추천 전 반드시 먼저" in static_prompt
    assert "성인용 약·상품 카드를 미리 추천하지 말" in static_prompt

    prompt = ai_chat.build_system_prompt(user_message="아이가 열이 나요")
    assert ai_chat.CHILD_AGE_TURN_HINT in prompt
    assert ai_chat.CHILD_AGE_QUESTION_TEXT in prompt
    assert "나이를 듣기 전에는 성인용 약·상품 카드를 미리 추천하지 말 것" in prompt

    # 나이가 이미 있으면 나이 질문 힌트는 붙지 않는다
    aged = ai_chat.build_system_prompt(user_message="6살 아이가 열이 나요")
    assert ai_chat.CHILD_AGE_TURN_HINT not in aged
    # 후속 턴 "5살이에요" + 앞선 문맥 "아이가 열이 나요" → 나이 질문 힌트 없음
    follow = ai_chat.build_system_prompt(user_message="5살이에요", symptom_context="아이가 열이 나요")
    assert ai_chat.CHILD_AGE_TURN_HINT not in follow


@pytest.mark.parametrize("text", CHILD_QUESTION_MESSAGES)
def test_unavailable_specific_product_guard_does_not_block_child_questions(text):
    assert ai_chat.is_unavailable_specific_product_request(text, [], ["search_menu"]) is False
    assert ai_chat.is_unavailable_specific_product_request(text, [], ["get_category_items"]) is False


def test_select_product_cards_zero_when_child_age_unknown_and_normal_when_known():
    products = [
        {
            "id": "301",
            "name": "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml",
            "category_name": "어린이 일반의약품/어린이 제품",
            "status": "판매중",
            "in_stock": True,
        }
    ]
    reply = "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 추천해요."
    assert ai_chat.select_product_cards(products, reply, user_message="아이가 열이 나요") == []
    assert ai_chat.select_product_cards(products, reply, user_message="아들 감기약 추천해주세요") == []
    # 특정 어린이 제품 재고 질문("텐텐츄정 있나요?")은 막지 않는다
    tens = {
        "id": "932",
        "name": "챔큐 비타시럽 어린이 종합영양 1박스 10포",
        "category_name": "어린이영양제",
        "status": "판매중",
        "in_stock": True,
    }
    tens_reply = "챔큐 비타시럽 어린이 종합영양 1박스 10포가 있어요."
    assert ai_chat.select_product_cards([tens], tens_reply, user_message="텐텐츄정 있나요?")
    assert ai_chat.needs_child_age_question("텐텐츄정 있나요?") is False
    # 나이가 있으면 기존처럼 카드가 붙는다
    aged_cards = ai_chat.select_product_cards(products, reply, user_message="6살 아이가 열이 나요")
    assert [c["id"] for c in aged_cards] == ["301"]


def test_severe_symptom_button_hidden_on_child_age_question_turn():
    child_otc = {"id": "301", "name": "누로펜 시럽", "category_name": "어린이 일반의약품/어린이 제품"}
    assert ai_chat.should_show_severe_symptom_button("어린이 열이 나요", [child_otc], "누로펜 시럽을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("아이가 열이 나요", [], "아이 나이가 어떻게 되나요?") is False
    assert ai_chat.should_show_severe_symptom_button("6살 어린이 열이 나요", [child_otc], "누로펜 시럽을 추천해요.") is True


# ---------------------------------------------------------------------------
# 3) /api/chat — 나이 질문 강제 · 나이 있으면 정상 추천 · 멀티턴
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", CHILD_QUESTION_MESSAGES)
def test_chat_child_question_without_age_returns_age_question_and_no_cards(client, install_fake, stub_dk, text):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "감기약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("성인용 타이레놀 500mg과 감기 조제약 (성인)을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg(text)).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.CHILD_AGE_QUESTION_TEXT
    assert "아이 나이가 어떻게 되나요?" in data["reply"]
    assert data["reply"] != ai_chat.NOT_AVAILABLE_MESSAGE  # 미보유 가드에 막히지 않는다
    assert data["products"] == []
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert ai_chat.CHILD_AGE_TURN_HINT in system
    assert "아이 나이가 어떻게 되나요?" in system


def test_chat_child_question_keeps_model_reply_when_it_already_asks_age(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([TextBlock("아이 나이가 어떻게 되나요? 나이를 알려주시면 딱 맞는 약을 추천해 드릴게요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("아이가 열이 나요")).json()
    assert "아이 나이가 어떻게 되나요?" in data["reply"]
    assert data["products"] == []


@pytest.mark.parametrize("text", ["6살 아이가 열이 나요", "만 3세 유아 콧물"])
def test_chat_child_question_with_age_recommends_normally(client, install_fake, stub_dk, text):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg(text)).json()
    assert data["ok"] is True
    assert ai_chat.CHILD_AGE_QUESTION_TEXT not in data["reply"]
    assert [c["id"] for c in data["products"]] == ["301"]
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert ai_chat.CHILD_AGE_TURN_HINT not in system


def test_chat_multiturn_age_answer_after_child_question_proceeds(client, install_fake, stub_dk):
    # 1턴: 나이 없음 → "아이 나이가 어떻게 되나요?"
    install_fake([
        FakeResponse([TextBlock("누로펜 시럽을 추천해요.")]),
    ])
    first = client.post("/api/chat", json=_user_msg("아이가 열이 나요")).json()
    assert first["reply"] == ai_chat.CHILD_AGE_QUESTION_TEXT
    assert first["products"] == []

    # 2턴: "5살이에요" → 정상 추천
    fake2 = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 추천해요.")]),
    ])
    history = [
        {"role": "user", "content": "아이가 열이 나요"},
        {"role": "assistant", "content": first["reply"]},
        {"role": "user", "content": "5살이에요"},
    ]
    second = client.post("/api/chat", json={"messages": history}).json()
    assert second["ok"] is True
    assert ai_chat.CHILD_AGE_QUESTION_TEXT not in second["reply"]
    assert [c["id"] for c in second["products"]] == ["301"]
    system = fake2.messages.calls[0]["system"]
    assert ai_chat.CHILD_AGE_TURN_HINT not in system


def test_chat_multiturn_child_supplement_age_answer_recommends_supplement(client, install_fake, stub_dk):
    # 어린이 영양제도 나이를 먼저 물어본다
    install_fake([FakeResponse([TextBlock("챔큐 비타시럽 어린이 종합영양 1박스 10포를 추천해요.")])])
    first = client.post("/api/chat", json=_user_msg("어린이 영양제 추천해줘")).json()
    assert first["reply"] == ai_chat.CHILD_AGE_QUESTION_TEXT
    assert first["products"] == []

    fake2 = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이영양제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "어린이 영양제로는 챔큐 비타시럽 어린이 종합영양 1박스 10포를 우선 추천해요. "
            "텐텐츄정 120정 (유통기한 2027-12-16)은 현재 판매중지라 주문이 어려워요."
        )]),
    ])
    history = [
        {"role": "user", "content": "어린이 영양제 추천해줘"},
        {"role": "assistant", "content": first["reply"]},
        {"role": "user", "content": "7살이에요"},
    ]
    second = client.post("/api/chat", json={"messages": history}).json()
    assert second["ok"] is True
    assert [c["id"] for c in second["products"]] == ["932"]
    assert second["show_severe_symptom_button"] is False
    system = fake2.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)" in system


def test_chat_no_false_positive_for_eye_angel_and_ice_pack(client, install_fake, stub_dk):
    install_fake([FakeResponse([TextBlock("프렌즈 아이엔젤 1박스 30개입이 있어요.")])])
    first = client.post("/api/chat", json=_user_msg("프렌즈 아이엔젤 있나요?")).json()
    assert ai_chat.CHILD_AGE_QUESTION_TEXT not in first["reply"]

    install_fake([FakeResponse([TextBlock("아이스팩은 판매하지 않아요.")])])
    second = client.post("/api/chat", json=_user_msg("아이스팩 있나요?")).json()
    assert ai_chat.CHILD_AGE_QUESTION_TEXT not in second["reply"]


# ---------------------------------------------------------------------------
# 4) 소아 조제약(L25) 판별 · 옵션 모달 나이/몸무게 필수 · option_note 포함
# ---------------------------------------------------------------------------

L25_NAME = "감기약 1일 2회 아침/저녁 3일분 (L25)"
L25_CATEGORY = "어린이조제약(만3세이상~만15세미만)"
ADULT_NAME = "감기약 1일 2회 아침/저녁 3일분 (L1)"
ADULT_CATEGORY = "증상별15세이상성인조제약(전문의약품)"
L25_SELECTED = [
    {
        "group": "증상 체크",
        "type": "multi",
        "options": [{"id": "930636", "name": "열", "extra_vnd": 0}],
    },
    {
        "group": "증상 체크",
        "type": "multi",
        "options": [{"id": "930999", "name": "한국항생제알약(30kg이상 알약복용)", "extra_vnd": 200000}],
    },
]
ADULT_SELECTED = [
    {
        "group": "증상 및 약 추가",
        "type": "multi",
        "options": [{"id": "201", "name": "열(sốt)", "extra_vnd": 0}],
    }
]


def test_is_child_compounded_item_detection():
    assert orders_mod.is_child_compounded_item(L25_NAME, L25_CATEGORY, L25_SELECTED, "") is True
    assert orders_mod.is_child_compounded_item(L25_NAME, "", L25_SELECTED, "") is True  # (L25) 코드만으로도 판별
    assert orders_mod.is_child_compounded_item("감기약", L25_CATEGORY, [], "") is True  # 카테고리만으로도 판별
    # 어린이/소아/유아 옵션·kg 기준 옵션 (카테고리 정보가 없어도)
    assert orders_mod.is_child_compounded_item(
        "감기약", "", [], "증상 체크: 한국항생제알약(30kg이상 알약복용) (+200,000동)"
    ) is True
    assert orders_mod.is_child_compounded_item("소아용 감기 조제약", "", [{"group": "증상", "options": [{"name": "열"}]}], "증상: 열") is True
    # 성인 조제약은 해당 없음
    assert orders_mod.is_child_compounded_item(ADULT_NAME, ADULT_CATEGORY, ADULT_SELECTED, "증상 및 약 추가: 열(sốt)") is False
    # 옵션이 없는 일반 어린이 제품은 해당 없음
    assert orders_mod.is_child_compounded_item("어린이 타이레놀 시럽", "어린이 일반의약품/어린이 제품", [], "") is False
    # 'Ginkgo' 같은 단어 속 kg 는 오탐하지 않는다
    assert orders_mod.is_child_compounded_item(
        "징코 Ginkgo and Brahmi 3000 1박스 30캡슐", "건강기능식품/마시는수액", [{"group": "옵션", "options": [{"name": "30정"}]}], "옵션: 30정"
    ) is False


def test_option_note_has_child_age_weight():
    assert orders_mod.option_note_has_child_age_weight("나이: 6살 / 몸무게: 20kg") is True
    assert orders_mod.option_note_has_child_age_weight("나이: 24개월 / 몸무게: 12.5kg / 메모: 가루약으로") is True
    assert orders_mod.option_note_has_child_age_weight("6살 20kg") is True
    assert orders_mod.option_note_has_child_age_weight("나이: 6살") is False
    assert orders_mod.option_note_has_child_age_weight("몸무게: 20kg") is False
    assert orders_mod.option_note_has_child_age_weight("") is False
    assert orders_mod.option_note_has_child_age_weight("같은 약으로 부탁드려요") is False


def test_chat_page_has_child_option_age_weight_fields(client):
    html = client.get("/chat").text
    assert "function isChildCompoundedProduct(product, groups)" in html
    assert "childCompounded: isChildCompoundedProduct(product, groups)" in html
    assert "function composeOptionNote(isChild, age, weight, memo)" in html
    assert "function updateOptionAddState()" in html
    assert "optChildAge" in html and "optChildWeight" in html
    assert "나이 (필수)" in html and "몸무게 (필수)" in html
    assert "예: 6살 / 24개월" in html and "예: 20kg" in html
    assert "추가 요청 메모 (선택)" in html and "옵션 메모 (선택)" in html
    assert "나이와 몸무게를 모두 입력해야" in html
    assert "btn.disabled = !ok" in html
    assert 'parts.push("나이: " + String(age || "").trim());' in html
    assert 'parts.push("몸무게: " + String(weight || "").trim());' in html
    assert "category_name: it.category_name || \"\"" in html
    # 소아 조제약 판별 조건 — 어린이조제약 카테고리·kg 옵션
    assert "어린이조제약|소아조제약|유아조제약" in html
    assert "(?:[0-9]\\s*kg)|(?:^|[^a-z])kg(?![a-z])" in html


def _child_order_payload(option_note: str | None = None, **item_overrides):
    item = {
        "id": "821760",
        "name": L25_NAME,
        "price_vnd": 250000,
        "qty": 1,
        "unit_price_vnd": 450000,
        "options_extra_vnd": 200000,
        "selected_options": L25_SELECTED,
        "options_text": "증상 체크: 열, 한국항생제알약(30kg이상 알약복용) (+200,000동)",
        "category_name": L25_CATEGORY,
    }
    if option_note is not None:
        item["option_note"] = option_note
    item.update(item_overrides)
    return {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [item],
    }


def test_order_child_compounded_without_age_weight_is_rejected(client, tmp_store, stub_dk):
    no_note = client.post("/api/orders", json=_child_order_payload())
    assert no_note.status_code == 400
    body = no_note.json()
    assert body["ok"] is False
    assert body["code"] == "child_age_weight_required"
    assert "나이와 몸무게" in body["error"]

    age_only = client.post("/api/orders", json=_child_order_payload("나이: 6살"))
    assert age_only.status_code == 400
    assert age_only.json()["code"] == "child_age_weight_required"

    weight_only = client.post("/api/orders", json=_child_order_payload("몸무게: 20kg"))
    assert weight_only.status_code == 400
    assert weight_only.json()["code"] == "child_age_weight_required"


def test_order_child_compounded_with_age_and_weight_keeps_option_note_for_admin_and_zalo(client, tmp_store, stub_dk):
    note = "나이: 6살 / 몸무게: 20kg"
    resp = client.post("/api/orders", json=_child_order_payload(note))
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["ok"] is True
    order = data["order"]
    assert order["items"][0]["option_note"] == note
    assert order["items"][0]["name"] == L25_NAME
    assert order["total_vnd"] == 450000

    # 저장·조회 후에도 그대로 남는다 (사장님 /admin 주문 카드 · Zalo 공유 문구가 이 값을 읽는다)
    poll = client.get(f"/api/orders/{data['order_id']}", params={"token": data["order_token"]}).json()
    assert poll["order"]["items"][0]["option_note"] == note

    import notifications

    text = notifications.new_order_message({**order, "payment_label": order.get("payment_label", "계좌이체")})
    assert note in text

    # 사장님 /admin 주문 카드 · Zalo 공유 문구는 주문 상품의 option_note 를 그대로 표시한다
    admin_html = client.get("/admin").text
    assert 'lines.push("  · 옵션 메모: " + it.option_note);' in admin_html
    assert 'left.appendChild(el("span", "opt-note", "옵션 메모: " + it.option_note));' in admin_html


def test_order_adult_compounded_keeps_optional_memo(client, tmp_store, stub_dk):
    payload = _child_order_payload("기존 메모")
    item = payload["items"][0]
    item.update({
        "id": "818592",
        "name": ADULT_NAME,
        "price_vnd": 350000,
        "unit_price_vnd": 350000,
        "options_extra_vnd": 0,
        "selected_options": ADULT_SELECTED,
        "options_text": "증상 및 약 추가: 열(sốt)",
        "category_name": ADULT_CATEGORY,
    })
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["items"][0]["option_note"] == "기존 메모"

    # 성인 조제약은 옵션 메모가 없어도 막지 않는다
    payload2 = _child_order_payload()
    payload2["items"][0].update({
        "id": "818592",
        "name": ADULT_NAME,
        "price_vnd": 350000,
        "unit_price_vnd": 350000,
        "options_extra_vnd": 0,
        "selected_options": ADULT_SELECTED,
        "options_text": "증상 및 약 추가: 열(sốt)",
        "category_name": ADULT_CATEGORY,
    })
    assert client.post("/api/orders", json=payload2).status_code == 201
