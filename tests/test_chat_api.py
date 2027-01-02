# -*- coding: utf-8 -*-
"""POST /api/chat — Anthropic 클라이언트를 가짜로 바꿔 Tool Use 루프를 검증."""

from __future__ import annotations

import base64
import copy
import json
from types import SimpleNamespace

import anthropic
import pytest

import ai_chat
import server
from conftest import StubDeliveryK, TOOL_NAMES
from rate_limit import SlidingWindowLimiter


# ---------------------------------------------------------------------------
# 가짜 Anthropic SDK
# ---------------------------------------------------------------------------

class TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "text", "text": self.text}


class ToolUseBlock:
    type = "tool_use"

    def __init__(self, id: str, name: str, input: dict) -> None:  # noqa: A002
        self.id = id
        self.name = name
        self.input = input

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}


class ThinkingBlock:
    type = "thinking"

    def __init__(self, thinking: str, signature: str = "sig_test") -> None:
        self.thinking = thinking
        self.signature = signature

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "thinking", "thinking": self.thinking, "signature": self.signature}


class FakeResponse:
    def __init__(self, content, stop_reason: str = "end_turn", input_tokens: int = 100, output_tokens: int = 20) -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens)


class FakeMessages:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        # api_messages 는 호출 사이에 이어 붙이므로 호출 시점의 스냅샷을 남긴다.
        self.calls.append(copy.deepcopy(kwargs))
        if not self.responses:
            raise AssertionError("가짜 응답이 모두 소진되었습니다.")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class FakeAnthropic:
    def __init__(self, responses: list) -> None:
        self.messages = FakeMessages(responses)
        self.init_kwargs: dict | None = None


@pytest.fixture()
def install_fake(monkeypatch):
    def _install(responses: list, *, api_key: str = "sk-ant-test-key") -> FakeAnthropic:
        fake = FakeAnthropic(responses)
        monkeypatch.setenv("ANTHROPIC_API_KEY", api_key)
        monkeypatch.delenv("CLAUDE_MODEL", raising=False)
        monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
        server.chat_service.reset_client()
        return fake

    return _install


def _user_msg(text: str = "안녕하세요") -> dict:
    return {"messages": [{"role": "user", "content": text}]}


# ---------------------------------------------------------------------------
# 키 없음 / 입력 검증
# ---------------------------------------------------------------------------

def test_missing_api_key_returns_friendly_json(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # ('영업해요?' 는 동적 영업시간 자동 답변으로 가므로 AI 를 부르는 일반 문의로 확인한다)
    resp = client.post("/api/chat", json=_user_msg("배달 언제 와요?"))
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "missing_api_key"
    assert data["configured"] is False
    assert data["products"] == []
    assert "ANTHROPIC_API_KEY" in data["reply"]
    assert "Render" in data["reply"]
    assert data["model"] == "claude-sonnet-5-5"


@pytest.mark.parametrize("payload", [
    {"messages": []},
    {},
    {"messages": "안녕"},
    {"messages": [{"role": "system", "content": "x"}]},
    {"messages": [{"role": "user", "content": 123}]},
    {"messages": [{"role": "user", "content": "   "}]},
    {"messages": [{"role": "user", "content": "안녕"}, {"role": "assistant", "content": "네"}]},
    {"messages": [{"role": "user", "content": "가" * 2001}]},
])
def test_chat_validation_errors(client, monkeypatch, payload):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    resp = client.post("/api/chat", json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "bad_request"
    assert data["reply"]


def test_chat_rejects_bad_json(client):
    resp = client.post("/api/chat", content=b"{not json", headers={"Content-Type": "application/json"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "bad_json"


# ---------------------------------------------------------------------------
# Tool Use 루프
# ---------------------------------------------------------------------------

def test_chat_tool_use_loop_calls_deliveryk_and_returns_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse(
            [
                ToolUseBlock("tu_1", "get_shop_info", {}),
                ToolUseBlock("tu_2", "search_menu", {"query": "타이레놀"}),
            ],
            stop_reason="tool_use",
            input_tokens=120,
            output_tokens=30,
        ),
        FakeResponse(
            [TextBlock("타이레놀 500mg은 15,000동이고 재고가 있어요. 타이레놀 160mg 어린이는 지금 품절이에요.")],
            input_tokens=200,
            output_tokens=40,
        ),
    ])

    resp = client.post("/api/chat", json=_user_msg("타이레놀 얼마예요?"))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["code"] == "ok"
    assert "타이레놀 500mg" in data["reply"]
    assert data["tools_used"] == ["get_shop_info", "search_menu"]
    assert data["model"] == "claude-sonnet-5-5"
    assert data["configured"] is True
    assert data["usage"] == {"input_tokens": 320, "output_tokens": 70}

    # 서버의 배달K 실시간 함수가 실제로 호출됐다 (server.client → StubDeliveryK)
    called = [c[0] for c in stub_dk.calls]
    assert called == ["get_shop_info", "search_products"]
    assert stub_dk.calls[1][1] == ("타이레놀", 10)

    # 상품 카드 — 재고 있는 약만 노출한다. 품절(재고 0) 상품 102는 카드에서 제외된다.
    cards = {c["id"]: c for c in data["products"]}
    assert set(cards) == {"101"}
    assert "102" not in cards
    card = cards["101"]
    assert card["name"] == "타이레놀 500mg"
    assert card["price_vnd"] == 15000
    assert card["price_text"] == "15,000동"
    assert card["image_url"] == "https://img.example.com/tylenol.jpg"
    assert card["available"] is True
    assert card["sold_out"] is False

    # shop 정보가 함께 돌아온다
    assert data["shop"]["is_open_now"] is True
    assert data["shop"]["open"] == "08:00"
    assert data["shop"]["summary"]
    # 우리약국 자체 주문 정책(호치민 전역 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동)이 shop 에 담긴다
    assert data["shop"]["min_order_vnd"] == 100000
    assert data["shop"]["delivery_fee_vnd"] == 0
    assert "호치민 전역" in data["shop"]["delivery_fee_text"]
    assert "2.5km 이내 무료" in data["shop"]["delivery_fee_text"]
    assert "지정 구역 500,000동 이상 무료" in data["shop"]["delivery_fee_text"]
    assert "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동" in data["shop"]["delivery_fee_text"]
    assert "그랩" not in data["shop"]["delivery_fee_text"]
    assert "100,000동" in data["shop"]["min_order_text"]
    assert "2.5km" in data["shop"]["policy_note"] and "500,000동" in data["shop"]["policy_note"]

    # Anthropic 호출 검증: 모델·도구·시스템 프롬프트·thinking between_tools
    assert len(fake.messages.calls) == 2
    first = fake.messages.calls[0]
    assert first["model"] == "claude-sonnet-5-5"
    assert [t["name"] for t in first["tools"]] == TOOL_NAMES + ["check_delivery_fee", "get_product_detail"]
    assert first["thinking"] == {"type": "between_tools"}
    assert "실시간" in first["system"] and "우리약국" in first["system"]
    assert first["messages"] == [{"role": "user", "content": "타이레놀 얼마예요?"}]

    second = fake.messages.calls[1]
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["user", "assistant", "user"]
    assistant_content = second["messages"][1]["content"]
    assert [b["type"] for b in assistant_content] == ["tool_use", "tool_use"]
    tool_results = second["messages"][2]["content"]
    assert [b["tool_use_id"] for b in tool_results] == ["tu_1", "tu_2"]
    assert all(b["type"] == "tool_result" for b in tool_results)
    assert "타이레놀 500mg" in tool_results[1]["content"]
    assert "is_error" not in tool_results[0]


def test_thinking_blocks_between_tools_are_passed_back_but_not_shown(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse(
            [
                ThinkingBlock("먼저 가격을 확인해 볼게요."),
                ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"}),
            ],
            stop_reason="tool_use",
        ),
        FakeResponse([
            ThinkingBlock("재고도 확인했어요."),
            TextBlock("타이레놀 500mg은 15,000동이고 재고가 있어요."),
        ]),
    ])
    data = client.post("/api/chat", json=_user_msg("타이레놀 얼마예요?")).json()
    assert data["ok"] is True
    assert data["reply"].startswith("타이레놀 500mg은 15,000동이고 재고가 있어요.")
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)
    assert "확인해 볼게요" not in data["reply"]
    assert "재고도 확인했어요" not in data["reply"]

    # thinking 블록은 도구 호출 이어가기용으로 그대로 되돌려 보낸다.
    second = fake.messages.calls[1]
    assistant_content = second["messages"][1]["content"]
    assert assistant_content[0] == {
        "type": "thinking",
        "thinking": "먼저 가격을 확인해 볼게요.",
        "signature": "sig_test",
    }
    assert assistant_content[1]["type"] == "tool_use"
    assert second["thinking"] == {"type": "between_tools"}


def test_cards_only_for_products_mentioned_in_reply(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "감기"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("감기 조제약 (성인)을 추천해요. 증상에 맞춰 베트남 약사가 조제합니다.")]),
    ])
    # 조제약을 직접 요청한 턴이어야 조제약 카드가 붙는다 (일반 증상 상담에서는 일반의약품만)
    data = client.post("/api/chat", json=_user_msg("감기 조제약 원해요")).json()
    assert data["ok"] is True
    assert len(data["products"]) == 1
    card = data["products"][0]
    assert card["id"] == "201"
    assert card["has_options"] is True
    assert "알러지" in card["options_summary"]
    assert card["price_text"] == "90,000동"
    assert card["available"] is True
    assert data["show_severe_symptom_button"] is False  # 조제약 추천 턴에는 버튼을 띄우지 않는다


def test_no_cards_when_reply_says_nothing_found(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("죄송해요, 지금 찾으시는 약은 메뉴에 없어요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("타이레놀 있어요?")).json()
    assert data["ok"] is True
    assert data["products"] == []


def test_get_category_items_products_become_cards(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("진통해열/소염제 카테고리에는 타이레놀 500mg과 타이레놀 160mg 어린이 제품이 있어요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("진통해열/소염제 뭐 있어요?")).json()
    # 재고 있는 101(판매중)만 카드로 붙고, 품절인 102(타이레놀 160mg 어린이)는 카드에서 제외된다
    assert [c["id"] for c in data["products"]] == ["101"]
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("진통해열/소염제",)


def test_tool_arguments_are_filtered_to_function_signature(monkeypatch):
    seen: list[dict] = []

    def fake_search(query, limit=10):
        seen.append({"query": query, "limit": limit})
        return json.dumps({"items": [{"id": "9", "name": "비타민C", "price_vnd": 50000, "status": "판매중"}]}, ensure_ascii=False)

    chat = ai_chat.PharmacyChat({"search_menu": fake_search})
    fake = FakeAnthropic([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "비타민", "limit": 3, "bogus": True})], stop_reason="tool_use"),
        FakeResponse([TextBlock("비타민C가 50,000동에 있어요.")]),
    ])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)

    result = chat.chat([{"role": "user", "content": "비타민 있어요?"}])
    assert result["ok"] is True
    assert seen == [{"query": "비타민", "limit": 3}]
    assert [c["name"] for c in result["products"]] == ["비타민C"]


def test_unknown_tool_and_tool_exception_return_tool_errors_to_model(client):
    calls: list[tuple] = []

    def broken_tool(query=None):
        calls.append(query)
        raise RuntimeError("도구 폭발")

    chat = ai_chat.PharmacyChat({"search_menu": broken_tool})
    fake = FakeAnthropic([
        FakeResponse([
            ToolUseBlock("tu_1", "delete_everything", {}),
            ToolUseBlock("tu_2", "search_menu", {"query": "감기"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock("잠시 후 다시 시도해 주세요.")]),
    ])
    import os
    os.environ["ANTHROPIC_API_KEY"] = "sk-test"
    try:
        import ai_chat as ac
        old = ac.anthropic.Anthropic
        ac.anthropic.Anthropic = lambda **kwargs: fake
        try:
            result = chat.chat([{"role": "user", "content": "테스트"}])
        finally:
            ac.anthropic.Anthropic = old
    finally:
        os.environ.pop("ANTHROPIC_API_KEY", None)

    assert result["ok"] is True
    assert result["reply"] == "잠시 후 다시 시도해 주세요."
    assert calls == ["감기"]
    tool_results = fake.messages.calls[1]["messages"][2]["content"]
    assert tool_results[0]["is_error"] is True
    assert "알 수 없는 도구" in tool_results[0]["content"]
    assert tool_results[1]["is_error"] is True
    assert "도구 실행 실패" in tool_results[1]["content"]


def test_max_tool_rounds_falls_back_to_final_answer_without_tools(client, install_fake, stub_dk):
    responses = [
        FakeResponse([ToolUseBlock(f"tu_{i}", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use")
        for i in range(ai_chat.MAX_TOOL_ROUNDS)
    ]
    responses.append(FakeResponse([TextBlock("확인 결과 타이레놀 500mg이 15,000동에 있어요.")]))
    fake = install_fake(responses)

    data = client.post("/api/chat", json=_user_msg("타이레놀 있어요?")).json()
    assert data["ok"] is True
    assert data["reply"].startswith("확인 결과 타이레놀 500mg이 15,000동에 있어요.")
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)
    assert len(fake.messages.calls) == ai_chat.MAX_TOOL_ROUNDS + 1
    assert "tools" in fake.messages.calls[0]
    assert "tools" not in fake.messages.calls[-1]
    assert all(c["thinking"] == {"type": "between_tools"} for c in fake.messages.calls)
    # 마지막 호출 전에는 모든 tool_use 에 tool_result 가 채워져 있어야 한다
    last_messages = fake.messages.calls[-1]["messages"]
    assert last_messages[-1]["role"] == "user"
    assert last_messages[-1]["content"][0]["type"] == "tool_result"


def test_empty_reply_gets_fallback_message(client, install_fake, stub_dk):
    install_fake([FakeResponse([], stop_reason="end_turn")])
    # '안녕' 같은 순수 인사는 AI 를 부르지 않고 인사 안내(greeting)로, '영업해요?'는 동적 영업시간 답변으로 끊기므로 일반 문의로 확인한다
    data = client.post("/api/chat", json=_user_msg("배달 언제 와요?")).json()
    assert data["ok"] is True
    assert data["reply"]


# ---------------------------------------------------------------------------
# 오류 처리
# ---------------------------------------------------------------------------

def test_generic_exception_returns_friendly_api_error(client, install_fake, stub_dk):
    install_fake([RuntimeError("secret stack detail")])
    resp = client.post("/api/chat", json=_user_msg("배달 언제 와요?"))
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "api_error"
    assert "secret stack detail" not in data["reply"]
    assert "잠시 후" in data["reply"]


def test_anthropic_error_returns_friendly_api_error(client, install_fake, stub_dk):
    class Boom(anthropic.AnthropicError):
        pass

    install_fake([Boom("upstream boom")])
    data = client.post("/api/chat", json=_user_msg("배달 언제 와요?")).json()
    assert data["ok"] is False
    assert data["code"] == "api_error"
    assert "upstream boom" not in data["reply"]


# ---------------------------------------------------------------------------
# 요청 제한 · 대화 정리 · 장바구니 컨텍스트
# ---------------------------------------------------------------------------

def test_chat_rate_limit(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(server, "chat_limiter", SlidingWindowLimiter(2, 60))
    assert client.post("/api/chat", json=_user_msg("1")).status_code == 200
    assert client.post("/api/chat", json=_user_msg("2")).status_code == 200
    third = client.post("/api/chat", json=_user_msg("3"))
    assert third.status_code == 429
    assert third.json()["code"] == "rate_limited"
    assert "Retry-After" in third.headers


def test_validate_chat_messages_trims_merges_and_caps():
    with pytest.raises(ai_chat.ChatInputError):
        ai_chat.validate_chat_messages("nope")
    with pytest.raises(ai_chat.ChatInputError):
        ai_chat.validate_chat_messages([])

    merged = ai_chat.validate_chat_messages([
        {"role": "user", "content": " 첫 줄 "},
        {"role": "user", "content": "둘째 줄"},
        {"role": "assistant", "content": "네"},
        {"role": "user", "content": "질문"},
    ])
    assert merged[0] == {"role": "user", "content": "첫 줄\n둘째 줄"}
    assert [m["role"] for m in merged] == ["user", "assistant", "user"]

    # 앞의 assistant 메시지는 잘라내고, 최근 MAX_HISTORY_MESSAGES 개만 남긴다
    long_history = []
    for i in range(20):
        long_history.append({"role": "user", "content": f"질문 {i}"})
        long_history.append({"role": "assistant", "content": f"답 {i}"})
    long_history.append({"role": "user", "content": "마지막"})
    cleaned = ai_chat.validate_chat_messages(long_history)
    assert len(cleaned) <= ai_chat.MAX_HISTORY_MESSAGES
    assert len(cleaned) >= ai_chat.MAX_HISTORY_MESSAGES - 1
    assert cleaned[0]["role"] == "user"
    assert cleaned[-1] == {"role": "user", "content": "마지막"}


def test_chat_sends_cart_context_and_trimmed_history(client, install_fake, stub_dk):
    fake = install_fake([FakeResponse([TextBlock("장바구니에 타이레놀 500mg이 2개 담겨 있네요.")])])
    history = [{"role": "user", "content": "타이레놀"}] + [
        {"role": "assistant", "content": "네"} if i % 2 else {"role": "user", "content": f"메시지 {i}"} for i in range(1, 40)
    ]
    history.append({"role": "user", "content": "지금 장바구니 봐줘"})
    cart = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}]
    resp = client.post("/api/chat", json={"messages": history, "cart": cart})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["products"] == []  # 도구를 쓰지 않은 답변에는 상품 카드가 없다

    sent = fake.messages.calls[0]
    assert len(sent["messages"]) <= ai_chat.MAX_HISTORY_MESSAGES
    assert sent["messages"][-1]["content"] == "지금 장바구니 봐줘"
    assert sent["messages"][0]["role"] == "user"
    assert "현재 고객 장바구니" in sent["system"]
    assert "타이레놀 500mg ×2 (30,000동)" in sent["system"]


def test_system_prompt_contains_vietnamese_english_guidance():
    prompt = ai_chat.build_system_prompt()
    assert "Tiếng Việt" in prompt
    assert "115" in prompt
    assert "계좌이체" in prompt
    assert "호치민" in prompt
    assert "claude" not in prompt.lower()


def test_system_prompt_has_new_delivery_fee_and_min_order_policy():
    prompt = ai_chat.build_system_prompt()
    assert "호치민 전역" in prompt
    assert "2.5km 이내는 무료배송" in prompt
    assert "지정한 배달 구역 안이면서 상품 합계가 500,000동 이상이어도 무료배송" in prompt
    assert "도로거리 2.5km 초과 시 기본 30,000동에 추가 2km당 10,000동씩 더해집니다" in prompt
    assert "2.6~4.5km 30,000동" in prompt and "6.6~8.5km 50,000동" in prompt
    assert "12.6~14.5km 80,000동" in prompt
    assert "실제 도로 주행거리 기준" in prompt
    assert "그랩(Grab) 요금 기준" not in prompt  # 예전 정책 문구는 사라졌다
    assert "최소 주문금액: 100,000동 이상" in prompt
    assert "포장·방문예약 주문은 최소주문금액 제한이 없습니다" in prompt
    assert "500,000동 이상 구매 시" not in prompt
    assert "최소주문금액 없음" not in prompt


def test_system_prompt_has_payment_accounts_and_cancellation_policy():
    prompt = ai_chat.build_system_prompt()
    # 결제 계좌(베트남계좌·한국계좌)와 결제·취소 정책이 기본 안내에 들어 있다
    assert "SHINHAN BANK 700-027-731495 Ryu yeon wook" in prompt
    assert "국민은행 574401-01-310736 류연욱" in prompt
    assert "네이버 환율" in prompt
    assert "입금 확인 후 배달" in prompt
    assert "만나서 현금결제" in prompt and "배달 시간이 지연될 수" in prompt
    assert "배달 시 결제" not in prompt  # 결제수단은 계좌이체·만나서 현금결제 2종만 안내
    assert "주문을 취소하는 경우 더이상 우리약국에서 주문하실 수 없습니다" in prompt


def test_get_shop_info_tool_result_includes_shop_policy(stub_dk):
    data = json.loads(server.get_shop_info())
    delivery = data["delivery"]
    assert delivery["delivery_fee_vnd"] == 0
    assert delivery["delivery_fee_text"] == (
        "호치민 전역 배달 가능 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · "
        "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · "
        "빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동"
    )
    assert delivery["delivery_max_fee_vnd"] == 100000
    assert delivery["delivery_vinhomes_grand_park_fee_vnd"] == 80000
    assert delivery["delivery_free_radius_km"] == 2.5
    assert delivery["delivery_zone_free_min_vnd"] == 500000
    assert delivery["delivery_base_fee_vnd"] == 30000
    assert delivery["delivery_over_step_km"] == 2 and delivery["delivery_over_step_vnd"] == 10000
    assert delivery["min_order_vnd"] == 100000
    assert delivery["min_order_text"] == "100,000동 이상"
    assert "2.5km" in delivery["policy_note"] and "100,000동" in delivery["policy_note"]
    assert "500,000동" in delivery["policy_note"] and "기본 30,000동 + 추가 2km당 10,000동" in delivery["policy_note"]
    policy = data["order_policy"]
    assert policy["delivery_free_radius_km"] == 2.5
    assert policy["delivery_zone_free_min_vnd"] == 500000
    assert policy["delivery_base_fee_vnd"] == 30000
    assert policy["delivery_over_step_km"] == 2 and policy["delivery_over_step_vnd"] == 10000
    assert policy["delivery_scope"] == "호치민 전역"
    assert policy["min_order_vnd"] == 100000
    assert policy["pickup_min_order_vnd"] == 0
    assert policy["pickup_min_order_text"] == "제한 없음"
    assert "포장·방문예약" in policy["pickup_min_order_policy"]
    assert "포장·방문예약 주문은 최소 주문금액 제한이 없습니다" in delivery["policy_note"]
    assert "호치민 전역" in policy["delivery_fee_policy"] and "2km당 10,000동" in policy["delivery_fee_policy"]
    assert "기본 30,000동" in policy["delivery_fee_policy"]
    assert "최대 100,000동" in policy["delivery_fee_policy"]
    assert "빈홈 그랜드파크" in policy["delivery_fee_policy"] and "80,000동" in policy["delivery_fee_policy"]
    assert policy["delivery_max_fee_vnd"] == 100000
    assert policy["delivery_vinhomes_grand_park_fee_vnd"] == 80000
    assert "그랩" not in policy["delivery_fee_policy"]
    assert "100,000동" in policy["min_order_policy"]
    # 결제 계좌 · 취소 정책도 get_shop_info 결과에 포함된다
    assert policy["payment_accounts"]["vietnam"]["bank"] == "SHINHAN BANK"
    assert policy["payment_accounts"]["vietnam"]["account_number"] == "700-027-731495"
    assert policy["payment_accounts"]["vietnam"]["account_holder"] == "Ryu yeon wook"
    assert policy["payment_accounts"]["korea"]["bank"] == "국민은행"
    assert policy["payment_accounts"]["korea"]["account_number"] == "574401-01-310736"
    assert policy["payment_accounts"]["korea"]["account_holder"] == "류연욱"
    assert "700-027-731495" in policy["payment_policy"] and "574401-01-310736" in policy["payment_policy"]
    assert "취소" in policy["cancellation_policy"]


def test_select_product_cards_token_match_and_fallback():
    products = [
        {"id": "1", "name": "타이레놀 500mg", "price_vnd": 15000, "status": "판매중", "orderable_now": True, "stock": 12},
        {"id": "2", "name": "타이레놀 160mg 어린이", "price_vnd": 9000, "status": "품절", "orderable_now": False, "stock": 0},
        {"id": "3", "name": "판콜에이", "price_vnd": 12000, "status": "판매중지", "orderable_now": False},
        {"id": "4", "name": "타이레놀 우먼스", "price_vnd": 16000, "status": "판매중", "orderable_now": True},
    ]
    # 재고 있는 상품 카드는 답변에 이름이 나오면 그대로 붙는다 (토막 매칭 포함)
    cards = ai_chat.select_product_cards(products, "타이레놀 500mg과 타이레놀 우먼스를 추천해요.")
    assert [c["id"] for c in cards] == ["1", "4"]
    assert all(c["available"] is True for c in cards)

    # 품절·판매중지 상품은 답변에 이름이 있어도 카드에서 제외된다 (재고 있는 약만 [담기] 카드)
    cards = ai_chat.select_product_cards(products, "판콜에이는 판매중지예요. 타이레놀 160mg 어린이는 품절이에요.")
    assert cards == []

    # 이름이 전혀 닿지 않는데 '없다'는 말도 없으면, 재고 있는 상위 상품 카드로 폴백한다
    cards = ai_chat.select_product_cards(products, "이런 약들을 준비해 두었어요.")
    assert [c["id"] for c in cards] == ["1", "4"]
    assert "2" not in [c["id"] for c in cards] and "3" not in [c["id"] for c in cards]
    assert ai_chat.select_product_cards([], "안녕") == []
    # "없다"고 안내하는 답변에는 카드를 억지로 붙이지 않는다
    assert ai_chat.select_product_cards(products, "지금은 해당 약이 없어요.") == []

    # 손님이 품절을 물은 경우("품절", "재고 없", "매진")에만 품절 상품 카드도 보여준다
    cards = ai_chat.select_product_cards(
        products,
        "타이레놀 160mg 어린이와 판콜에이는 지금 품절·판매중지예요.",
        user_message="품절 약 있어요?",
    )
    assert [c["id"] for c in cards] == ["2", "3"]
    assert cards[0]["sold_out"] is True and cards[1]["paused"] is True
    for question in ("재고 없어요?", "매진된 약 있나요?", "타이레놀 품절이에요?"):
        asked = ai_chat.select_product_cards(products, "타이레놀 160mg 어린이는 품절이에요.", user_message=question)
        assert [c["id"] for c in asked] == ["2"]
    # 품절 질문이 아니면 같은 답변에도 품절 카드를 붙이지 않는다
    assert ai_chat.select_product_cards(products, "타이레놀 160mg 어린이는 품절이에요.", user_message="타이레놀 있어요?") == []


def test_is_in_stock_excludes_sold_out_paused_and_zero_stock():
    assert ai_chat._is_in_stock({"id": "1", "name": "A", "status": "판매중", "stock": 5}) is True
    assert ai_chat._is_in_stock({"id": "1", "name": "A", "status": "판매중", "stock": None}) is True
    assert ai_chat._is_in_stock({"id": "2", "name": "B", "status": "판매중", "stock": 0}) is False
    assert ai_chat._is_in_stock({"id": "3", "name": "C", "status": "품절", "stock": 0}) is False
    assert ai_chat._is_in_stock({"id": "4", "name": "D", "status": "판매중지"}) is False
    assert ai_chat._is_in_stock({"id": "5", "name": "E", "status": "판매중", "in_stock": False}) is False
    assert ai_chat._is_in_stock({"id": "6", "name": "F", "is_sold_out": True}) is False


# ---------------------------------------------------------------------------
# 조제약 2단계 증상 맞춤 추천
# ---------------------------------------------------------------------------

STEP1_SYMPTOM_QUESTION = (
    "어떤 증상인지 알려주세요! 증상을 적어주시면 딱 맞는 조제약으로 추천해 드릴게요. "
    "(예: 기침·목통증·콧물 / 속쓰림·소화불량 / 피부 두드러기·가려움 / 어린이 감기 등)"
)


def test_system_prompt_has_two_step_pharmacy_consultation_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 증상별 조제약 · 옵션 안내 (2단계 상담)" in prompt
    # 1단계: 증상 없이 조제약만 말하면 상품명을 나열하지 말고 증상을 묻는다
    assert '"조제약 원해요", "조제약"' in prompt
    assert "수십 개 조제약 카드를 한꺼번에 띄우지 말고" in prompt
    assert "어떤 증상인지 알려주세요! 증상을 적어주시면 딱 맞는 조제약으로 추천해 드릴게요." in prompt
    assert "(예: 기침·목통증·콧물 / 속쓰림·소화불량 / 피부 두드러기·가려움 / 어린이 감기 등)" in prompt
    assert "이 단계에서는 조제약 상품명을 답변에 적지 마세요" in prompt
    # 1단계: 증상을 말하면 일반의약품만 먼저 추천하고 조제약은 요청 전까지 띄우지 않는다
    assert "기침, 목통증, 콧물" in prompt and "배탈 났어요" in prompt
    assert "이 단계에서는 조제약을 조회하거나 추천하지 말고 조제약 상품명을 답변에 적지 마세요" in prompt
    # 2단계: "증상이 심한 경우" 버튼·조제약 요청 → 앞선 증상·연령에 맞는 조제약 1~3개만 추천
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE in prompt
    assert 'get_category_items(category_name="증상별 조제약")' in prompt
    assert "가장 잘 맞는 조제약 1~3개만 골라 추천하세요" in prompt
    assert "기침·목통증·콧물 → 감기약 조제약 위주" in prompt
    assert "이 요청에는 일반의약품을 다시 나열하지 말고 조제약만 추천하세요" in prompt
    assert "앞선 대화에서 증상을 알 수 없으면 조제약을 나열하지 말고 먼저 증상을 물어보세요" in prompt
    assert "추천한 상품명만 도구 결과에 나온 이름 그대로 답변에 적어 해당 상품 카드만 뜨게" in prompt
    assert "추천하지 않는 조제약 이름은 답변에 쓰지 마세요" in prompt
    # 옵션 선택 안내
    assert "[담기 · 옵션 선택]" in prompt
    assert "세부 증상·추가 약을 체크" in prompt


def test_select_product_cards_no_fallback_for_symptom_question():
    products = [
        {"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "status": "판매중", "orderable_now": True},
        {"id": "202", "name": "소화불량 조제약 (성인)", "price_vnd": 80000, "status": "판매중", "orderable_now": True},
        {"id": "203", "name": "두드러기 조제약 (성인)", "price_vnd": 70000, "status": "판매중", "orderable_now": True},
    ]
    # 1단계(증상 질문) 답변에는 도구로 찾은 상품이 있어도 카드를 띄우지 않는다
    assert ai_chat.select_product_cards(products, STEP1_SYMPTOM_QUESTION) == []
    # 2단계: 추천한 상품명만 답변에 적으면 그 카드만 붙는다
    reply = "기침·목통증·콧물에는 감기 조제약 (성인)을 추천해요. 상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상·추가 약을 체크하실 수 있어요."
    assert [c["id"] for c in ai_chat.select_product_cards(products, reply)] == ["201"]


def test_chat_symptom_only_request_shows_no_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(STEP1_SYMPTOM_QUESTION)]),
    ])
    data = client.post("/api/chat", json=_user_msg("조제약 원해요")).json()
    assert data["ok"] is True
    assert data["reply"] == STEP1_SYMPTOM_QUESTION
    assert data["products"] == []  # 수십 개 조제약 카드를 한꺼번에 띄우지 않는다
    assert data["show_severe_symptom_button"] is False
    # 시스템 프롬프트에 2단계 규칙이 실려 있다
    system = fake.messages.calls[0]["system"]
    assert "수십 개 조제약 카드를 한꺼번에 띄우지 말고" in system
    assert "이 단계에서는 조제약 상품명을 답변에 적지 마세요" in system


def test_chat_with_symptom_recommends_general_otc_only_and_sets_button(client, install_fake, stub_dk):
    # 증상만 말한 턴: 일반의약품만 추천되고, 조제약은 함께 띄우지 않으며, '증상이 심한 경우' 버튼 플래그가 true
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("기침·목통증·콧물에는 타이레놀 500mg을 먼저 추천해요. 감기 조제약 (성인)도 있어요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("기침, 목통증, 콧물")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("진통해열/소염제",)
    # AI가 답변에 조제약 이름까지 썼어도, 조제약 요청 전에는 일반의약품 카드만 붙는다
    assert [c["id"] for c in data["products"]] == ["101"]
    assert data["products"][0]["name"] == "타이레놀 500mg"
    assert all(c["category_name"] != "증상별 조제약" for c in data["products"])
    assert data["show_severe_symptom_button"] is True
    assert data["show_delivery_fee_button"] is False
    assert "2단계 상담" in fake.messages.calls[0]["system"]


def test_chat_severe_symptom_button_message_recommends_compounded_for_prior_symptoms(client, install_fake, stub_dk):
    # '증상이 심한 경우' 버튼이 보내는 메시지를 받으면, 앞선 대화의 증상·연령에 맞는 조제약을 추천하고
    # [담기 · 옵션 선택] 카드를 띄운다 (이 턴에는 버튼을 다시 띄우지 않는다).
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("기침·목통증·콧물에는 타이레놀 500mg을 먼저 추천해요.")]),
        FakeResponse([ToolUseBlock("tu_2", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("말씀하신 기침·목통증·콧물에는 감기 조제약 (성인)을 추천해요. 상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상·추가 약을 체크하실 수 있어요.")]),
    ])
    history = [{"role": "user", "content": "기침, 목통증, 콧물"}]
    first = client.post("/api/chat", json={"messages": history}).json()
    assert first["show_severe_symptom_button"] is True
    assert [c["id"] for c in first["products"]] == ["101"]

    history.append({"role": "assistant", "content": first["reply"]})
    history.append({"role": "user", "content": ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE})
    second = client.post("/api/chat", json={"messages": history}).json()
    assert second["ok"] is True
    assert second["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[1][0] == "get_category_items"
    assert stub_dk.calls[1][1] == ("증상별 조제약",)
    assert [c["id"] for c in second["products"]] == ["201"]
    card = second["products"][0]
    assert card["name"] == "감기 조제약 (성인)"
    assert card["has_options"] is True
    assert "담기 · 옵션 선택" in second["reply"]
    assert second["show_severe_symptom_button"] is False  # 조제약 추천 턴에는 버튼을 다시 띄우지 않는다
    # 두 번째 호출의 대화 기록에 앞선 증상 메시지가 그대로 실려 간다
    sent_messages = fake.messages.calls[2]["messages"]
    assert any(m.get("content") == "기침, 목통증, 콧물" for m in sent_messages)
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE in fake.messages.calls[2]["system"]


# ---------------------------------------------------------------------------
# 약 추천: 증상 없이 누르면 1단계 안내 멘트(카드 0개), 추천은 재고 있는 약만 + [담기] 카드 보장
# ---------------------------------------------------------------------------

def test_system_prompt_has_in_stock_only_recommendation_and_symptom_step1_rules():
    prompt = ai_chat.build_system_prompt()
    # 절대 규칙: 재고 있는 약만 추천, 정확한 상품명으로 [담기] 카드 보장
    assert "절대 규칙 — 약 추천은 재고 있는 약만" in prompt
    assert "in_stock: true" in prompt and "is_sold_out: true" in prompt and "stock == 0" in prompt
    assert "재고가 없는 약은 절대 추천하지 마세요" in prompt
    assert "정확한 상품명 그대로 답변 본문에 반드시 적으세요" in prompt
    assert "[담기] 버튼이 있는 상품 카드가 무조건 함께 뜹니다" in prompt
    # 1단계: 증상 없이 "약추천 (증상말씀해주세요)"을 누르면 도구 호출·상품 나열 없이 안내 멘트만
    assert '"약추천 (증상말씀해주세요)", "약 추천 (증상 말씀해주세요)", "약 추천(증상 말씀해주세요)", "약 추천해줘", "약 추천"' in prompt
    assert f'"{ai_chat.SYMPTOM_STEP1_MESSAGE}"' in prompt
    assert "도구를 호출하거나 상품을 나열하지 말고" in prompt
    assert "이 단계에서는 어떤 상품명도 답변에 적지 마세요" in prompt


def test_symptom_step1_message_is_symptom_question_without_cards():
    products = [
        {"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "status": "판매중", "orderable_now": True},
        {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "status": "판매중", "orderable_now": True, "stock": 12},
    ]
    assert ai_chat._is_symptom_question(ai_chat.SYMPTOM_STEP1_MESSAGE) is True
    assert ai_chat.select_product_cards(products, ai_chat.SYMPTOM_STEP1_MESSAGE) == []
    # 증상 예시 낱말(두통·기침·콧물…)이 답변에 있어도 1단계 멘트에는 카드가 0개다
    assert ai_chat.select_product_cards(
        products, ai_chat.SYMPTOM_STEP1_MESSAGE, user_message="약추천 (증상말씀해주세요)"
    ) == []
    # 증상을 말한 추천 답변까지 막지는 않는다
    assert ai_chat._is_symptom_question("두통 증상이 있으시면 타이레놀 500mg을 추천해요.") is False


def test_chat_symptom_less_recommend_request_shows_guide_message_only(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(ai_chat.SYMPTOM_STEP1_MESSAGE)]),
    ])
    # 새 빠른 질문 버튼 문구 그대로('약추천 (증상말씀해주세요)', '약추천' 붙여쓰기) 눌러도 1단계 안내가 동작한다
    data = client.post("/api/chat", json=_user_msg("약추천 (증상말씀해주세요)")).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.SYMPTOM_STEP1_MESSAGE
    assert data["products"] == []  # 안내 멘트만 나가고 상품 카드([담기] 버튼)는 0개
    system = fake.messages.calls[0]["system"]
    assert '"약추천 (증상말씀해주세요)", "약 추천 (증상 말씀해주세요)", "약 추천(증상 말씀해주세요)", "약 추천해줘", "약 추천"' in system
    assert ai_chat.SYMPTOM_STEP1_MESSAGE in system
    # 기본 빠른 질문 버튼 2개 (2026-12-23 사장님 요청) — '영업 및 배달시간'·'배달받을 장소 배달료 확인'만 남기고
    # '조제약 원해요'·'약국 직원상담'·'약추천 (증상말씀해주세요)' 칩은 빠졌다(직접 입력 시 규칙·감지는 유지)
    import ai_settings
    assert ai_settings.DEFAULT_QUICK_REPLIES == ["영업 및 배달시간", "배달받을 장소 배달료 확인"]
    assert "조제약 원해요" not in ai_settings.DEFAULT_QUICK_REPLIES
    assert "약국 직원상담" not in ai_settings.DEFAULT_QUICK_REPLIES
    assert "약추천 (증상말씀해주세요)" not in ai_settings.DEFAULT_QUICK_REPLIES
    assert "찾으시는 약이 없는 경우" not in ai_settings.DEFAULT_QUICK_REPLIES


# ---------------------------------------------------------------------------
# '약국 직원상담' → 직원 연결 멘트 (프롬프트·감지)
# (예전 빠른 질문 '찾으시는 약이 없는 경우'를 직접 입력한 경우의 감지도 유지)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("찾으시는 약이 없는 경우", True),
        ("찾으시는약이 없는경우", True),
        ("  찾으시는  약이  없는  경우  ", True),
        ("찾으시는 약이 없을 경우", True),
        ("찾으시는 약이 없는 경우 어떻게 하나요?", True),
        ("약국 직원상담", True),
        ("약국직원상담", True),
        ("약국 직원 상담", True),
        ("직원상담", True),
        ("직원 상담 요청합니다", True),
        ("타이레놀 재고가 없나요?", False),
        ("타이레놀 있어요?", False),
        ("지금 영업해요?", False),
        ("", False),
    ],
)
def test_is_pharmacist_connect_request_detects_spacing_variants(text, expected):
    assert ai_chat.is_pharmacist_connect_request(text) is expected


def test_pharmacist_connect_message_exact_text():
    assert ai_chat.PHARMACIST_CONNECT_MESSAGE == "잠시만 기다려주세요. 직원분을 연결해 드리겠습니다."


def test_system_prompt_has_pharmacist_connect_rule_not_confused_with_no_stock():
    prompt = ai_chat.build_system_prompt()
    assert "## 약국 직원상담 (직원 연결)" in prompt
    assert '"약국 직원상담"' in prompt and '"직원상담"' in prompt
    assert '"잠시만 기다려주세요. 직원분을 연결해 드리겠습니다."' in prompt
    assert "도구를 호출하거나 상품을 안내하지 말고" in prompt
    assert "직원 연결을 요청한 것입니다" in prompt
    assert "재고가 없거나 품절인 약" in prompt and "혼동하지 마세요" in prompt
    # 삭제된 빠른 질문 버튼 '찾으시는 약이 없는 경우'는 시스템 프롬프트에서 언급하지 않는다
    assert "찾으시는 약이 없는 경우" not in prompt
    assert "[찾으시는 약이 없는 경우]" not in prompt
    # 직접 입력한 경우의 직원 연결 감지는 그대로 유지한다
    assert ai_chat.is_pharmacist_connect_request("찾으시는 약이 없는 경우") is True
    # 기존의 재고 없음·품절 안내 규칙은 그대로 유지된다
    assert "지금 메뉴에 없어요" in prompt


def test_chat_pharmacist_connect_request_replies_exact_message_without_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock(ai_chat.PHARMACIST_CONNECT_MESSAGE)]),
    ])
    data = client.post("/api/chat", json=_user_msg("찾으시는 약이 없는 경우")).json()
    assert data["ok"] is True
    assert data["reply"] == "잠시만 기다려주세요. 직원분을 연결해 드리겠습니다."
    assert data["products"] == []  # 상품 카드 없이 안내 멘트만
    assert data["show_delivery_fee_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "## 약국 직원상담 (직원 연결)" in system
    assert "찾으시는 약이 없는 경우" not in system
    assert ai_chat.PHARMACIST_CONNECT_MESSAGE in system
    assert ai_chat.is_pharmacist_connect_request("찾으시는 약이 없는 경우") is True


def test_chat_pharmacist_connect_request_for_staff_consult_replies_exact_message(client, install_fake, stub_dk):
    """'약국 직원상담'을 보내면 직원 연결 멘트·needs_staff 로 처리한다."""
    fake = install_fake([
        FakeResponse([TextBlock(ai_chat.PHARMACIST_CONNECT_MESSAGE)]),
    ])
    sid = "staffconsult-session-0001"
    payload = _user_msg("약국 직원상담")
    payload["session_id"] = sid
    data = client.post("/api/chat", json=payload).json()
    assert data["ok"] is True
    assert data["reply"] == "잠시만 기다려주세요. 직원분을 연결해 드리겠습니다."
    assert data["products"] == []
    assert data["needs_staff"] is True
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True
    system = fake.messages.calls[0]["system"]
    assert '"약국 직원상담"' in system
    assert ai_chat.PHARMACIST_CONNECT_MESSAGE in system
    assert ai_chat.is_pharmacist_connect_request("약국 직원상담") is True
    assert ai_chat.is_pharmacist_connect_request("직원상담") is True


# ---------------------------------------------------------------------------
# "한국인인가요?" 등 한국인 운영·관리 질문 → 정해진 안내 멘트
# ---------------------------------------------------------------------------

def test_korean_owner_message_exact_text():
    assert ai_chat.KOREAN_OWNER_MESSAGE == "우리약국은 한국인이 운영하며 모든 주문과 상담을 관리합니다."


def test_system_prompt_has_korean_owner_rule_and_no_old_staff_wording():
    prompt = ai_chat.build_system_prompt()
    # 한국인 운영·관리 질문에는 정해진 문구로 안내한다
    assert "## 한국인 운영 안내" in prompt
    assert '"한국인인가요?", "한국인이 운영하나요?", "사장님이 한국분인가요?", "한국어 되나요?"' in prompt
    assert '"우리약국은 한국인이 운영하며 모든 주문과 상담을 관리합니다."' in prompt
    assert "핵심 문구는 반드시 그대로 포함하세요" in prompt
    # 기존 인력 구성 멘트(한국 약사·한국 간호사·베트남 약사가 조제)는 들어 있지 않다
    assert "한국 약사" not in prompt
    assert "한국 간호사" not in prompt
    assert "베트남 약사" not in prompt
    assert "한국인이 운영하며 모든 주문과 상담을 관리합니다." in prompt.splitlines()[1]


def test_chat_korean_owner_question_system_prompt_has_rule(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock("우리약국은 한국인이 운영하며 모든 주문과 상담을 관리합니다.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("한국인인가요?")).json()
    assert data["ok"] is True
    assert data["reply"] == "우리약국은 한국인이 운영하며 모든 주문과 상담을 관리합니다."
    assert data["products"] == []
    system = fake.messages.calls[0]["system"]
    assert "## 한국인 운영 안내" in system
    assert ai_chat.KOREAN_OWNER_MESSAGE in system
    assert "한국 약사" not in system and "한국 간호사" not in system and "베트남 약사" not in system


def test_chat_recommendation_returns_only_in_stock_cards_with_add_button(client, install_fake, stub_dk):
    # 도구 결과에 품절(102)이 섞여 있고 AI가 품절 약까지 이름으로 언급해도, 카드에는 재고 있는 101만 붙는다
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("두통에는 타이레놀 500mg을 추천해요. 타이레놀 160mg 어린이는 지금 품절이에요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("두통이 있어요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["101"]
    card = data["products"][0]
    assert card["available"] is True and card["sold_out"] is False and card["name"] == "타이레놀 500mg"


def test_chat_recommendation_fallback_card_when_name_match_misses(client, install_fake, stub_dk):
    # AI가 상품명을 정확히 쓰지 않아 본문 매칭이 0개여도, 재고 있는 상품 카드를 폴백으로 붙여 [담기] 버튼 보장
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("두통에 좋은 약으로 준비해 두었어요. 상품 카드의 [담기]를 눌러 장바구니에 담아 주세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("머리가 아파요")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "101" in ids  # 재고 있는 상위 상품 카드 폴백
    assert "102" not in ids  # 품절 상품은 카드에서 제외
    assert all(c["available"] is True for c in data["products"])


def test_chat_sold_out_question_may_show_sold_out_card(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("타이레놀 160mg 어린이는 지금 품절이에요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("타이레놀 중에 품절된 약 있어요?")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["102"]
    assert data["products"][0]["sold_out"] is True and data["products"][0]["available"] is False


def test_system_prompt_has_child_symptom_and_single_symptom_recommendation_rules():
    prompt = ai_chat.build_system_prompt()
    # 어린이 증상 → 어린이 일반의약품(실제 카테고리명 "어린이 일반의약품/어린이 제품")에서 재고 있는 약만
    assert "## 단일 증상 · 어린이 증상 추천 규칙 (반드시 지킬 것)" in prompt
    assert '"어린이 열", "아이가 열이 나요", "어린이 기침"' in prompt
    assert 'get_category_items(category_name="어린이 일반의약품")' in prompt
    assert "list_categories" in prompt
    assert "어린이 일반의약품/어린이 제품" in prompt
    assert "어린이·아이·아기·소아" in prompt
    # 15세 미만 어린이도 첫 추천은 어린이 일반의약품만, 조제약은 버튼·직접 요청 때만
    assert "어린이·아이·아기·소아·유아(15세 미만)" in prompt
    assert 'list_categories 또는 get_category_items(category_name="어린이 일반의약품")' in prompt
    assert "어린이 일반의약품 1~3개를 먼저 추천하세요" in prompt
    assert "어린이도 단일·복합 증상 모두 이 첫 추천에서는 어린이 일반의약품만 추천하고 어린이조제약은 추천하지 마세요" in prompt
    assert 'get_category_items(category_name="어린이조제약")' in prompt
    assert "어린이조제약은 만 3세 이상~만 15세 미만용이므로" in prompt
    # 단일 증상이든 복합 증상이든 조제약 요청 전에는 재고 있는 일반의약품만
    for example in ('"열나요"', '"두통만 있어요"', '"기침만 해요"', '"소화가 안 돼요"'):
        assert example in prompt
    assert "증상별 조제약·어린이조제약을 추천하지 마세요" in prompt
    assert "지금 재고 있는(in_stock: true) 일반의약품 중에서만 추천하세요" in prompt
    assert "손님이 직접 조제약을 요청하거나 \"증상이 심한 경우\" 버튼을 누르기 전까지는" in prompt
    assert "증상이 여러 개라도 손님이 요청하기 전에는 조제약을 함께 띄우지 마세요" in prompt
    assert "어린이 증상에 맞는 일반의약품이 품절·재고 없음이면 추천하지 말고" in prompt
    # 최우선 규칙: 성인이든 15세 미만 어린이든 일반의약품부터 먼저 (프롬프트 맨 앞쪽)
    assert "## 최우선 규칙 — 약 추천은 항상 일반의약품부터 (조제약은 \"증상이 심한 경우\" 버튼·직접 요청 때만)" in prompt
    assert prompt.index("최우선 규칙 — 약 추천은 항상 일반의약품부터") < prompt.index("## 절대 규칙 — 실시간 데이터")
    assert "성인이든 15세 미만 어린이·소아·유아든, 단일 증상이든 여러 증상이 겹치든" in prompt
    assert "손님이 직접 조제약을 요청하거나 \"증상이 심한 경우\" 버튼을 누르기 전까지는 지금 재고 있는 일반의약품만 먼저 추천하세요" in prompt
    assert "조제약(증상별 조제약 / 어린이조제약)은 이름을 언급하거나 상품명을 적지도 말고 함께 띄우지도 마세요" in prompt
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE in prompt


def test_chat_child_fever_recommends_in_stock_child_otc_only(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "어린이 열에는 누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 추천해요. "
            "바이바이 피버 어린이용(만 2세 이상) 16매입/1박스는 지금 품절이에요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("6살 어린이 열이 나요")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("어린이 일반의약품",)
    # 재고 있는 어린이 일반의약품만 카드로 ([담기]), 품절·판매중지 상품은 제외
    assert [c["id"] for c in data["products"]] == ["301"]
    assert data["products"][0]["available"] is True
    assert data["products"][0]["name"] == "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml"
    assert data["products"][0]["category_name"] == "어린이 일반의약품/어린이 제품"
    # 시스템 프롬프트에 어린이/단일 증상 규칙이 실려 있다
    system = fake.messages.calls[0]["system"]
    assert 'get_category_items(category_name="어린이 일반의약품")' in system
    assert "증상별 조제약·어린이조제약을 추천하지 마세요" in system


def test_chat_child_multiple_or_severe_symptoms_offer_child_compounded_after_otc(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"}),
            ToolUseBlock("tu_2", "get_category_items", {"category_name": "어린이조제약"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "아이 열과 기침에는 먼저 누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 추천해요. "
            "증상이 두 가지 이상이라면 감기약 1일 2회 아침/저녁 3일분 (L25) 조제약도 선택할 수 있어요. "
            "장염 조제약 (어린이)는 지금 품절이에요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("6살 아이가 열이 나고 기침도 해요")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items", "get_category_items"]
    assert stub_dk.calls[0][1] == ("어린이 일반의약품",)
    assert stub_dk.calls[1][1] == ("어린이조제약",)
    # 복합 증상이어도 손님이 조제약을 요청하기 전에는 어린이 일반의약품만 먼저 추천한다 (조제약 카드는 함께 띄우지 않음)
    ids = [c["id"] for c in data["products"]]
    assert ids == ["301"]  # 어린이 일반의약품만 (401 어린이조제약·품절 302/402·판매중지 303 제외)
    assert all(c["available"] is True for c in data["products"])
    assert data["show_severe_symptom_button"] is True  # '증상이 심한 경우' 버튼 표시


def test_chat_child_severe_symptom_button_recommends_child_compounded(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("아이 열과 기침에는 누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 먼저 추천해요.")]),
        FakeResponse([ToolUseBlock("tu_2", "get_category_items", {"category_name": "어린이조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "아이 열과 기침에는 감기약 1일 2회 아침/저녁 3일분 (L25) 조제약을 추천해요. "
            "상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상·추가 약을 체크하실 수 있어요. 장염 조제약 (어린이)는 지금 품절이에요."
        )]),
    ])
    history = [{"role": "user", "content": "6살 아이가 열이 나고 기침도 해요"}]
    first = client.post("/api/chat", json={"messages": history}).json()
    assert [c["id"] for c in first["products"]] == ["301"]
    assert first["show_severe_symptom_button"] is True

    history.append({"role": "assistant", "content": first["reply"]})
    history.append({"role": "user", "content": ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE})
    second = client.post("/api/chat", json={"messages": history}).json()
    assert second["ok"] is True
    assert stub_dk.calls[1][1] == ("어린이조제약",)
    # 15세 미만 어린이는 어린이조제약만, 재고 있는 것만 ([담기 · 옵션 선택] 카드)
    assert [c["id"] for c in second["products"]] == ["401"]
    assert "402" not in [c["id"] for c in second["products"]]
    assert second["products"][0]["has_options"] is True
    assert second["products"][0]["category_name"].startswith("어린이조제약")
    assert second["show_severe_symptom_button"] is False


def test_chat_single_symptom_uses_general_otc_not_compounded(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("두통에는 타이레놀 500mg을 추천해요. 수분을 충분히 드세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("두통만 있어요")).json()
    assert data["ok"] is True
    assert stub_dk.calls[0][0] == "search_products"
    assert [c["id"] for c in data["products"]] == ["101"]
    assert data["products"][0]["category_name"] == "진통해열/소염제"
    # 단일 증상 시 조제약 카테고리 상품은 붙지 않고, 프롬프트가 조제약 추천을 금지한다
    assert all(c["category_name"] != "증상별 조제약" for c in data["products"])
    assert "단일 증상만 말한 경우" in fake.messages.calls[0]["system"]


# ---------------------------------------------------------------------------
# '증상이 심한 경우' 버튼 표시 플래그(show_severe_symptom_button) · 조제약 요청 감지
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        (ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE, True),
        ("증상이 심한 경우", True),
        ("증상이심한경우", True),
        ("조제약 원해요", True),
        ("조제약 추가해 주세요", True),
        ("타이레놀 있어요?", False),
        ("두통이 있어요", False),
        ("배달비 얼마예요?", False),
        ("", False),
    ],
)
def test_is_compounded_request_detects_compounded_or_severe_symptom_request(text, expected):
    assert ai_chat.is_compounded_request(text) is expected


def test_severe_symptom_button_label_and_message_text():
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_LABEL == "💊 증상이 심한 경우 (조제약 추천)"
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE == "증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요."
    assert ai_chat.is_severe_symptom_request(ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE) is True


def test_should_show_severe_symptom_button_rules():
    otc = {"id": "101", "name": "타이레놀 500mg", "category_name": "진통해열/소염제"}
    child_otc = {"id": "301", "name": "누로펜 시럽", "category_name": "어린이 일반의약품/어린이 제품"}
    compounded = {"id": "201", "name": "감기 조제약 (성인)", "category_name": "증상별 조제약"}
    # 일반의약품 추천 카드가 있고 증상 문의면 true
    assert ai_chat.should_show_severe_symptom_button("두통이 있어요", [otc], "두통에는 타이레놀 500mg을 추천해요.") is True
    assert ai_chat.should_show_severe_symptom_button("6살 어린이 열이 나요", [child_otc], "누로펜 시럽을 추천해요.") is True
    # 카드 0개 → false
    assert ai_chat.should_show_severe_symptom_button("두통이 있어요", [], "타이레놀 500mg을 추천해요.") is False
    # 조제약 카드만 있는 턴 → false
    assert ai_chat.should_show_severe_symptom_button("기침, 목통증, 콧물", [compounded], "감기 조제약 (성인)을 추천해요.") is False
    # 조제약 추천 턴('조제약'/'증상이 심한 경우' 요청) → false
    assert ai_chat.should_show_severe_symptom_button("조제약 원해요", [otc], "타이레놀 500mg을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button(ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE, [otc], "타이레놀 500mg을 추천해요.") is False
    # 품절 질문·배달비 질문(check_delivery_fee 포함)·직원 연결 요청 → false
    assert ai_chat.should_show_severe_symptom_button("타이레놀 품절이에요?", [otc], "타이레놀 500mg은 판매중이에요.") is False
    assert ai_chat.should_show_severe_symptom_button("배달비 얼마예요?", [otc], "타이레놀 500mg을 추천해요.") is False
    assert ai_chat.should_show_severe_symptom_button("Happy Valley Block I", [otc], "타이레놀 500mg을 추천해요.", tools_used=["check_delivery_fee"]) is False
    assert ai_chat.should_show_severe_symptom_button("찾으시는 약이 없는 경우", [otc], "타이레놀 500mg을 추천해요.") is False
    # 1단계 증상 질문 답변 → false
    assert ai_chat.should_show_severe_symptom_button("약추천 (증상말씀해주세요)", [otc], ai_chat.SYMPTOM_STEP1_MESSAGE) is False


def test_chat_symptom_recommendation_sets_show_severe_symptom_button_true(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("두통에는 타이레놀 500mg을 추천해요. 수분을 충분히 드세요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("두통이 있어요")).json()
    assert data["ok"] is True
    assert [c["id"] for c in data["products"]] == ["101"]
    assert data["show_severe_symptom_button"] is True
    assert data["show_delivery_fee_button"] is False


def test_chat_show_severe_symptom_button_false_for_excluded_turns(client, install_fake, stub_dk):
    # 품절 질문: 품절 카드가 붙는 턴에는 버튼을 띄우지 않는다
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("타이레놀 160mg 어린이는 지금 품절이에요.")]),
    ])
    sold_out = client.post("/api/chat", json=_user_msg("타이레놀 중에 품절된 약 있어요?")).json()
    assert sold_out["products"] and sold_out["show_severe_symptom_button"] is False

    # 직원 연결 요청: 카드 없이 멘트만 → false
    install_fake([FakeResponse([TextBlock(ai_chat.PHARMACIST_CONNECT_MESSAGE)])])
    connect = client.post("/api/chat", json=_user_msg("찾으시는 약이 없는 경우")).json()
    assert connect["products"] == [] and connect["show_severe_symptom_button"] is False

    # 증상 없이 '약 추천' 1단계 멘트: 카드 0개 → false
    install_fake([FakeResponse([TextBlock(ai_chat.SYMPTOM_STEP1_MESSAGE)])])
    step1 = client.post("/api/chat", json=_user_msg("약추천 (증상말씀해주세요)")).json()
    assert step1["products"] == [] and step1["show_severe_symptom_button"] is False


def test_chat_show_severe_symptom_button_false_without_api_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    data = client.post("/api/chat", json=_user_msg("두통이 있어요")).json()
    assert data["ok"] is False and data["code"] == "missing_api_key"
    assert data["show_severe_symptom_button"] is False


# ---------------------------------------------------------------------------
# 배달비·배달료 확인 버튼 표시 + check_delivery_fee 도구
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("배달비 얼마예요?", True),
        ("배달료 얼마인가요?", True),  # 새 기본 빠른 질문 버튼
        ("배달료 확인", True),
        ("배달받을 장소 배달료 확인", True),  # 새 빠른 질문 버튼 문구
        ("배송비 있나요?", True),
        ("배달 요금 알려줘", True),
        ("Delivery fee please", True),
        ("phí ship bao nhiêu", True),
        ("지금 영업해요?", False),
        ("타이레놀 있어요?", False),
        ("", False),
    ],
)
def test_is_delivery_fee_question_detects_delivery_fee_questions(text, expected):
    assert ai_chat.is_delivery_fee_question(text) is expected


def test_chat_sets_show_delivery_fee_button_for_delivery_fee_question_without_api_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fee_q = client.post("/api/chat", json=_user_msg("배달비 얼마예요?")).json()
    assert fee_q["ok"] is False and fee_q["code"] == "missing_api_key"
    assert fee_q["show_delivery_fee_button"] is True

    # 새 기본 빠른 질문 버튼 '배달료 얼마인가요?' → 배달료 확인 버튼 표시
    fee_q_btn = client.post("/api/chat", json=_user_msg("배달료 얼마인가요?")).json()
    assert fee_q_btn["show_delivery_fee_button"] is True

    fee_q2 = client.post("/api/chat", json=_user_msg("배달료 확인")).json()
    assert fee_q2["show_delivery_fee_button"] is True

    fee_q3 = client.post("/api/chat", json=_user_msg("배달받을 장소 배달료 확인")).json()
    assert fee_q3["show_delivery_fee_button"] is True

    normal = client.post("/api/chat", json=_user_msg("타이레놀 있어요?")).json()
    assert normal["show_delivery_fee_button"] is False


def test_chat_calls_check_delivery_fee_tool_and_returns_summary(client, install_fake, tmp_zones, monkeypatch):
    import delivery_fee

    monkeypatch.setattr(
        delivery_fee, "geocode_address",
        lambda address, timeout=4.0: {"lat": 10.7725, "lng": 106.6980, "display_name": "Ben Thanh Market, District 1"},
    )
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "check_delivery_fee", {"address": "Chợ Bến Thành, Quận 1", "subtotal_vnd": 120000})], stop_reason="tool_use"),
        FakeResponse([TextBlock("벤탄시장은 주문금액 500,000동 이상 시 배달료 무료 지역이고, 500,000동 미만이면 50,000동이 청구됩니다.")]),
    ])
    resp = client.post("/api/chat", json=_user_msg("Chợ Bến Thành, Quận 1 배달료 확인해줘"))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["tools_used"] == ["check_delivery_fee"]
    assert data["show_delivery_fee_button"] is True
    assert "50,000동" in data["reply"]

    # 모델에 돌려준 tool_result 에 summary_message·50만동 기준 요금이 담긴다
    tool_result = fake.messages.calls[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result"
    result = json.loads(tool_result["content"])
    assert result["ok"] is True and result["estimated"] is True
    assert result["in_zone"] is True and result["distance_source"] == "estimated_road"
    assert result["fee_under_500k_vnd"] == 50000 and result["fee_over_500k_vnd"] == 0
    assert result["summary_message"] == (
        "현재 주소는 주문금액 500,000동 이상 시 배달료 무료 지역이며, "
        "500,000동 미만 시에는 도로거리 약 6.9km 기준 배달료 50,000동이 청구됩니다."
    )
    # 첫 호출 도구 목록에 check_delivery_fee 스펙이 포함된다
    assert "check_delivery_fee" in [t["name"] for t in fake.messages.calls[0]["tools"]]


def test_chat_sets_delivery_fee_button_when_tool_used_for_non_keyword_message(client, install_fake, tmp_zones, monkeypatch):
    import delivery_fee

    monkeypatch.setattr(
        delivery_fee, "geocode_address",
        lambda address, timeout=4.0: {"lat": 10.7298, "lng": 106.7075, "display_name": "Happy Valley Block I"},
    )
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "check_delivery_fee", {"address": "Happy Valley Block I, B-12-05"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("현재 주소는 도로거리 약 0.1km(2.5km 이내)로 주문금액과 무관하게 배달비 무료입니다.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("Happy Valley Block I, B-12-05")).json()
    assert data["ok"] is True and data["tools_used"] == ["check_delivery_fee"]
    assert data["show_delivery_fee_button"] is True


def test_system_prompt_has_delivery_fee_button_and_check_tool_guidance():
    prompt = ai_chat.build_system_prompt()
    assert "check_delivery_fee" in prompt
    assert "📍 배달 주소 입력 / 지도에서 배달료 확인" in prompt
    assert "summary_message" in prompt
    assert "500,000동 이상" in prompt and "500,000동 미만" in prompt
    tool_names = [t["name"] for t in ai_chat.TOOL_SPECS]
    assert tool_names == TOOL_NAMES + ["check_delivery_fee", "get_product_detail"]
    spec = next(t for t in ai_chat.TOOL_SPECS if t["name"] == "check_delivery_fee")
    assert set(spec["input_schema"]["properties"]) == {"address", "lat", "lng", "subtotal_vnd"}
    assert "summary_message" in spec["description"]


# ---------------------------------------------------------------------------
# 사진 첨부 (Claude Vision 멀티모달)
# ---------------------------------------------------------------------------

TINY_JPEG_B64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 60).decode("ascii")


def test_validate_chat_image_accepts_allowed_types_and_data_url():
    assert ai_chat.validate_chat_image(TINY_JPEG_B64, "image/jpeg") == (TINY_JPEG_B64, "image/jpeg")
    assert ai_chat.validate_chat_image(None, None) is None
    assert ai_chat.validate_chat_image("   ", "image/png") is None
    # data URL 로 보내면 media_type 을 접두사에서 읽는다
    data_url = "data:image/png;base64," + TINY_JPEG_B64
    assert ai_chat.validate_chat_image(data_url, None) == (TINY_JPEG_B64, "image/png")
    for media_type in ai_chat.ALLOWED_IMAGE_MEDIA_TYPES:
        assert ai_chat.validate_chat_image(TINY_JPEG_B64, media_type)[1] == media_type


@pytest.mark.parametrize("image_base64, media_type", [
    (TINY_JPEG_B64, "image/bmp"),
    (TINY_JPEG_B64, "application/pdf"),
    ("not-base64!!!", "image/jpeg"),
    (12345, "image/jpeg"),
    ("data:image/jpeg;base64", "image/jpeg"),
])
def test_validate_chat_image_rejects_bad_input(image_base64, media_type):
    with pytest.raises(ai_chat.ChatInputError):
        ai_chat.validate_chat_image(image_base64, media_type)


def test_validate_chat_image_rejects_too_large():
    big = base64.b64encode(b"\xff\xd8\xff" + b"0" * (ai_chat.MAX_IMAGE_BYTES + 10)).decode("ascii")
    with pytest.raises(ai_chat.ChatInputError) as exc:
        ai_chat.validate_chat_image(big, "image/jpeg")
    assert "2MB" in str(exc.value)


def test_build_user_content_with_image_blocks_and_placeholder():
    blocks = ai_chat.build_user_content_with_image("이 약 이름이 뭐예요?", TINY_JPEG_B64, "image/jpeg")
    assert blocks == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": TINY_JPEG_B64}},
        {"type": "text", "text": "이 약 이름이 뭐예요?"},
    ]
    # 텍스트가 없거나 history 표식만 남은 경우 기본 문구로 바꾼다
    for text in ("", "   ", "[사진 첨부]"):
        blocks = ai_chat.build_user_content_with_image(text, TINY_JPEG_B64, "image/png")
        assert blocks[0]["type"] == "image"
        assert blocks[1] == {"type": "text", "text": "첨부한 사진을 확인해 주세요."}


@pytest.mark.parametrize("payload", [
    {"messages": [{"role": "user", "content": "사진이에요"}], "image_base64": TINY_JPEG_B64, "image_media_type": "image/bmp"},
    {"messages": [{"role": "user", "content": "사진이에요"}], "image_base64": "!!!not-base64", "image_media_type": "image/jpeg"},
    {"messages": [{"role": "user", "content": "사진이에요"}], "image_base64": 12345, "image_media_type": "image/jpeg"},
])
def test_chat_api_rejects_invalid_image(client, monkeypatch, payload):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    resp = client.post("/api/chat", json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False and data["code"] == "bad_request"
    assert data["reply"]


def test_chat_with_image_sends_multimodal_content_to_claude(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([TextBlock("타이레놀 500mg으로 보여요. 재고가 있어요.")]),
    ])
    resp = client.post("/api/chat", json={
        "messages": [
            {"role": "user", "content": "이전 질문"},
            {"role": "assistant", "content": "이전 답변"},
            {"role": "user", "content": "이 약 이름이 뭐예요?"},
        ],
        "image_base64": TINY_JPEG_B64,
        "image_media_type": "image/jpeg",
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    sent_messages = fake.messages.calls[0]["messages"]
    # 이전 턴은 문자열 그대로, 마지막 사용자 메시지만 멀티모달 content 블록
    assert sent_messages[0] == {"role": "user", "content": "이전 질문"}
    assert sent_messages[1] == {"role": "assistant", "content": "이전 답변"}
    assert sent_messages[-1] == {
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": TINY_JPEG_B64}},
            {"type": "text", "text": "이 약 이름이 뭐예요?"},
        ],
    }


def test_chat_with_image_only_uses_placeholder_text(client, install_fake, stub_dk):
    fake = install_fake([FakeResponse([TextBlock("사진을 확인했어요.")])])
    resp = client.post("/api/chat", json={
        "messages": [{"role": "user", "content": "[사진 첨부]"}],
        "image_base64": TINY_JPEG_B64,
        "image_media_type": "image/jpeg",
    })
    assert resp.status_code == 200, resp.text
    content = fake.messages.calls[0]["messages"][-1]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["data"] == TINY_JPEG_B64
    assert content[1] == {"type": "text", "text": "첨부한 사진을 확인해 주세요."}


def test_chat_with_data_url_image_infers_media_type(client, install_fake, stub_dk):
    fake = install_fake([FakeResponse([TextBlock("확인했어요.")])])
    resp = client.post("/api/chat", json={
        "messages": [{"role": "user", "content": "계좌이체 확인증이에요"}],
        "image_base64": "data:image/png;base64," + TINY_JPEG_B64,
    })
    assert resp.status_code == 200, resp.text
    block = fake.messages.calls[0]["messages"][-1]["content"][0]
    assert block["source"]["media_type"] == "image/png"
    assert block["source"]["data"] == TINY_JPEG_B64


def test_system_prompt_has_photo_attachment_guidance():
    prompt = ai_chat.build_system_prompt()
    assert "사진 첨부 상담" in prompt
    assert "약 포장" in prompt and "처방전" in prompt
    assert "계좌이체 확인증" in prompt
    assert "search_menu" in prompt and "[담기]" in prompt
    assert "다시 찍어 보내" in prompt
    assert ai_chat.SEVERE_SYMPTOM_BUTTON_LABEL in prompt


# ---------------------------------------------------------------------------
# 목 통증·목감기 → '기침,가래 목 감기약'(목감기 코너) 코프류 일반의약품 우선
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("목통증", True),
        ("목 통증", True),
        ("목이 아파요", True),
        ("목 아파요", True),
        ("목이 아프다", True),
        ("목 따가워요", True),
        ("목이 따가워요", True),
        ("인후통", True),
        ("인후염", True),
        ("침 삼킬 때 아파요", True),
        ("목감기", True),
        ("목이 칼칼해요", True),
        ("sore throat", True),
        ("đau họng", True),
        ("두통이 있어요", False),
        ("허리 통증이 있어요", False),
        ("타이레놀 있어요?", False),
        ("", False),
    ],
)
def test_is_throat_pain_symptom_detects_signs(text, expected):
    assert ai_chat.is_throat_pain_symptom(text) is expected


def test_system_prompt_has_throat_pain_category_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 목 통증 · 목감기 증상 추천 규칙" in prompt
    assert 'get_category_items(category_name="기침,가래 목 감기약")' in prompt
    assert 'search_menu(query="목통증")' in prompt
    assert "화이투벤 코프연질캡슐" in prompt
    assert "코프 계열 일반의약품을 최우선으로" in prompt
    assert "살롱파스·타이레놀" in prompt
    assert "15세 미만 어린이의 목 통증·목감기" in prompt


def test_build_system_prompt_adds_throat_turn_hint_only_for_adult_throat_symptoms():
    throat = ai_chat.build_system_prompt(user_message="목통증")
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" in throat
    assert 'get_category_items(category_name="기침,가래 목 감기약")' in throat
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" not in ai_chat.build_system_prompt(user_message="두통이 있어요")
    # 어린이·조제약 요청 턴에는 성인 목감기 동적 안내를 붙이지 않는다
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" not in ai_chat.build_system_prompt(user_message="아이 목이 아파요")
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" not in ai_chat.build_system_prompt(user_message="목통증 조제약 원해요")


@pytest.mark.parametrize("query", ["목통증", "목이 아파요", "목 따가워요", "인후통", "침 삼킬 때 아파요", "목감기", "코프", "화이투벤"])
def test_search_menu_expands_throat_queries_to_throat_category(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "기침,가래 목 감기약"
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("기침,가래 목 감기약",)
    items = result["items"]
    # 재고 있는 화이투벤 코프가 맨 앞, 코프 계열이 인후통 제품보다 우선
    assert items[0]["name"] == "화이투벤 코프연질캡슐 1박스 10캡슐"
    assert items[0]["category_name"] == "기침,가래 목 감기약"
    assert items[0]["in_stock"] is True
    in_stock_flags = [bool(it.get("in_stock")) for it in items]
    assert in_stock_flags == sorted(in_stock_flags, reverse=True)  # 재고 있는 약만 앞에
    names = [it["name"] for it in items]
    assert names.index("모드코프S 한박스 10캡슐") < names.index("스트렙실 오리지널 트로키 Strepsils (1박스 24개)")
    assert all(it["status"] == "판매중" for it in items[:3])


def test_search_menu_leaves_unrelated_query_on_normal_search(stub_dk):
    result = json.loads(server.search_menu("타이레놀"))
    assert stub_dk.calls[0][0] == "search_products"
    assert result["query"] == "타이레놀"
    assert "matched_category" not in result


def test_get_category_items_ranks_throat_and_pain_categories(stub_dk):
    throat = json.loads(server.get_category_items("기침,가래 목 감기약"))
    assert throat["priority_note"] and throat["priority_keywords"] == ["코프", "화이투벤"]
    assert throat["items"][0]["name"] == "화이투벤 코프연질캡슐 1박스 10캡슐"
    # 재고 있는 약 11개(501~505 + 뮤코다인·코푸시럽에스·쎄파렉신·모가프텐·프로스판 2종)가 먼저, 품절·판매중지 2개가 뒤
    assert [it["in_stock"] for it in throat["items"]] == [True] * 11 + [False, False]

    pain = json.loads(server.get_category_items("진통해열/소염제"))
    assert pain["priority_note"] and "타이레놀 500mg" in pain["priority_keywords"]
    names = [it["name"] for it in pain["items"]]
    assert names[:4] == [
        "타이레놀 500mg",
        "타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!",
        "탁센 400 이부프로펜(진통해열소염제)",
        "탁센 덱시연질캡슐(진통해열소염제)",
    ]
    # 품절·판매중지 상품은 뒤로
    tail = pain["items"][-2:]
    assert {it["name"] for it in tail} == {"타이레놀 160mg 어린이", "애드빌 1박스 10캡슐(진통해열소염제)"}
    assert all(it["in_stock"] is False for it in tail)
    assert names.index("탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!") < names.index("타이레놀 160mg 어린이")


@pytest.mark.parametrize("message", ["목통증", "목이 아파요", "인후통", "침 삼킬 때 아파요"])
def test_chat_throat_pain_queries_throat_category_and_recommends_cough_otc(client, install_fake, stub_dk, message):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "기침,가래 목 감기약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "목통증에는 화이투벤 코프연질캡슐 1박스 10캡슐과 모드코프S 한박스 10캡슐을 우선 추천해요. "
            "인후통에는 스트렙실 오리지널 트로키 Strepsils (1박스 24개)도 도움이 돼요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("기침,가래 목 감기약",)
    assert [c["id"] for c in data["products"]] == ["501", "502", "504"]
    assert all(c["category_name"] == "기침,가래 목 감기약" for c in data["products"])
    assert all(c["available"] is True for c in data["products"])
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert 'get_category_items(category_name="기침,가래 목 감기약")' in system
    assert "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" in system


def test_chat_throat_pain_via_search_menu_returns_ranked_throat_category(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "목통증"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("목통증에는 화이투벤 코프연질캡슐 1박스 10캡슐을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("목통증")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["search_menu"]
    assert [c["id"] for c in data["products"]] == ["501"]
    assert data["products"][0]["category_name"] == "기침,가래 목 감기약"
    assert data["show_severe_symptom_button"] is True


# ---------------------------------------------------------------------------
# 두통·몸살·열 → 진통소염제 코너(타이레놀 500mg·타이레놀 이알·탁센 이부프로펜·탁센 덱시)
# 단독 몸살 → 탁센 나프록센 또는 몸살감기약 combo
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, pain_fever, momsal_only",
    [
        ("두통", True, False),
        ("두통이 있어요", True, False),
        ("머리가 아파요", True, False),
        ("열이 나요", True, False),
        ("고열이에요", True, False),
        ("몸살에 열도 나요", True, False),
        ("몸살하고 두통이 있어요", True, False),
        ("몸살만 있어요", False, True),
        ("몸살기운만 있어요", False, True),
        ("근육통만 있어요", False, True),
        ("몸살인데 열은 없고 두통도 없어요", False, True),
        ("허리 통증이 있어요", False, False),
        ("타이레놀 있어요?", False, False),
    ],
)
def test_pain_fever_and_momsal_only_classification(text, pain_fever, momsal_only):
    assert ai_chat.is_pain_fever_symptom(text) is pain_fever
    assert ai_chat.is_momsal_only_symptom(text) is momsal_only


def test_system_prompt_has_pain_fever_and_momsal_only_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 두통 · 몸살 · 열 증상 추천 규칙" in prompt
    assert 'get_category_items(category_name="진통해열/소염제")' in prompt
    for name in ("타이레놀 500mg", "타이레놀 이알", "탁센 이부프로펜", "탁센 덱시"):
        assert name in prompt
    assert "단독 몸살" in prompt
    assert "탁센 나프록센" in prompt and "몸살감기약 combo" in prompt
    assert 'get_category_items(category_name="감기/장염약 combo(일반의약품)")' in prompt
    assert "15세 미만 어린이·소아·유아의 두통·열·몸살" in prompt


def test_build_system_prompt_adds_pain_or_momsal_turn_hint_for_adults_only():
    pain = ai_chat.build_system_prompt(user_message="두통이 있어요")
    assert "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" in pain
    assert "타이레놀 500mg, 타이레놀 이알" in pain
    assert "## 이번 손님 메시지 — 단독 몸살·몸살기운 감지" not in pain

    momsal = ai_chat.build_system_prompt(user_message="몸살만 있어요")
    assert "## 이번 손님 메시지 — 단독 몸살·몸살기운 감지" in momsal
    assert "탁센 나프록센" in momsal and "몸살감기약 combo" in momsal
    assert "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" not in momsal

    # 어린이 증상은 기존 어린이 일반의약품 규칙 유지 — 어른용 동적 안내를 붙이지 않는다
    child = ai_chat.build_system_prompt(user_message="아이 열이 나요")
    assert "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" not in child
    assert "## 이번 손님 메시지 — 단독 몸살·몸살기운 감지" not in child


@pytest.mark.parametrize("query", ["두통", "두통이 있어요", "머리가 아파요", "열이 나요", "몸살에 열도 나요"])
def test_search_menu_expands_pain_fever_queries_to_pain_category(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "진통해열/소염제"
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("진통해열/소염제",)
    names = [it["name"] for it in result["items"]]
    assert names[:4] == [
        "타이레놀 500mg",
        "타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!",
        "탁센 400 이부프로펜(진통해열소염제)",
        "탁센 덱시연질캡슐(진통해열소염제)",
    ]
    assert result["items"][0]["in_stock"] is True
    assert all(it["in_stock"] is True for it in result["items"][:9])
    assert result["items"][-1]["status"] in {"품절", "판매중지"}


# '근육통만 있어요'는 근육이완제/파스류(리렉스담정·파스류) 규칙으로 확장된다 — test_chat_restore_and_recommend_rules.py 참고
@pytest.mark.parametrize("query", ["몸살만 있어요", "몸살기운만 있어요"])
def test_search_menu_expands_momsal_only_queries_to_naproxen_and_combo(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert [c["name"] for c in result["matched_categories"]] == [
        "진통해열/소염제",
        "감기/장염약 combo(일반의약품)",
    ]
    assert [c[0] for c in stub_dk.calls] == ["get_category_items", "get_category_items"]
    assert stub_dk.calls[0][1] == ("진통해열/소염제",)
    assert stub_dk.calls[1][1] == ("감기/장염약 combo(일반의약품)",)
    names = [it["name"] for it in result["items"]]
    assert names[0].startswith("탁센 나프록센")
    assert names[1].startswith("탁센 나프록센")
    assert names[2] == "몸살감기약 combo"
    assert all(it["in_stock"] is True for it in result["items"][:3])


@pytest.mark.parametrize("message", ["두통이 있어요", "열이 나요", "몸살에 열도 나요"])
def test_chat_pain_fever_recommends_pain_category_first_line_without_sold_out(client, install_fake, stub_dk, message):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "말씀하신 증상에는 타이레놀 500mg, 타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!, "
            "탁센 400 이부프로펜(진통해열소염제), 탁센 덱시연질캡슐(진통해열소염제)을 우선 추천해요. "
            "애드빌 1박스 10캡슐(진통해열소염제)은 지금 판매중지예요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("진통해열/소염제",)
    # 재고 있는 타이레놀 500mg·타이레놀 이알·탁센 이부프로펜·탁센 덱시만 카드로, 판매중지 애드빌은 제외
    assert [c["id"] for c in data["products"]] == ["101", "602", "603", "604"]
    assert all(c["category_name"] == "진통해열/소염제" for c in data["products"])
    assert all(c["available"] is True for c in data["products"])
    assert "608" not in [c["id"] for c in data["products"]]
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert 'get_category_items(category_name="진통해열/소염제")' in system
    assert "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" in system


def test_chat_momsal_only_recommends_naproxen_or_momsal_combo(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "몸살만 있어요"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "몸살만 있으실 때는 탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요! 또는 "
            "몸살감기약 combo를 우선 추천해요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("몸살만 있어요")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["search_menu"]
    assert [c[0] for c in stub_dk.calls] == ["get_category_items", "get_category_items"]
    assert stub_dk.calls[0][1] == ("진통해열/소염제",)
    assert stub_dk.calls[1][1] == ("감기/장염약 combo(일반의약품)",)
    assert [c["id"] for c in data["products"]] == ["605", "701"]
    assert data["products"][0]["category_name"] == "진통해열/소염제"
    assert data["products"][1]["name"] == "몸살감기약 combo"
    assert all(c["available"] is True for c in data["products"])
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 단독 몸살·몸살기운 감지" in system
    assert "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" not in system


def test_chat_child_fever_keeps_child_rule_without_adult_pain_turn_hint(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("아이 열에는 누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 먼저 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("6살 아이 열이 나요")).json()
    assert data["ok"] is True
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("어린이 일반의약품",)
    assert [c["id"] for c in data["products"]] == ["301"]
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert "## 두통 · 몸살 · 열 증상 추천 규칙" in system  # 정적 규칙은 있음
    assert "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" not in system  # 어른용 동적 안내는 없음


# ---------------------------------------------------------------------------
# 회귀: 복합 증상(속쓰림, 설사, 열) 상품 카드 누락·'증상이 심한 경우' 버튼 누락 방지
# ---------------------------------------------------------------------------

def test_select_product_cards_matches_bold_and_abbreviated_names_without_siblings():
    products = [
        {"id": "801", "name": "개비스콘 듀얼 액션 Gaviscon 1포 10ml (유통기한 2028-02-19)", "price_vnd": 10000, "status": "판매중", "in_stock": True, "stock": 364},
        {"id": "803", "name": "개비스콘 Gaviscon 1포 10ml (유통기한 2027-09-13)", "price_vnd": 9000, "status": "판매중", "in_stock": True, "stock": 249},
        {"id": "811", "name": "스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16)", "price_vnd": 12000, "status": "판매중", "in_stock": True, "stock": 160},
        {"id": "101", "name": "타이레놀 500mg(진통해열제)", "price_vnd": 90000, "status": "판매중", "in_stock": True, "stock": 20},
        {"id": "602", "name": "타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!", "price_vnd": 80000, "status": "판매중", "in_stock": True, "stock": 9},
    ]
    reply = (
        "**속쓰림**에는 **개비스콘 듀얼 액션 Gaviscon 1포 10ml**, "
        "**설사**에는 **스멕타(지사제) Smecta Go 1포**, "
        "**열**에는 **타이레놀 500mg**을 추천해요. 아래 '증상이 심한 경우' 버튼을 눌러 주세요."
    )
    cards = ai_chat.select_product_cards(products, reply)
    assert {c["id"] for c in cards} == {"801", "811", "101"}
    assert "803" not in [c["id"] for c in cards]  # '개비스콘' 기본형은 언급되지 않아 카드에서 빠진다

    # 브랜드만 짧게 쓴 답변도 해당 브랜드 제품 카드로 이어진다.
    cards = ai_chat.select_product_cards(products, "속쓰림에는 개비스콘, 설사에는 스멕타를 추천해요.")
    assert {c["id"] for c in cards} == {"801", "803", "811"} or {c["id"] for c in cards} >= {"811"}
    assert any(c["id"] == "811" for c in cards)
    # 추천 긍정 문구가 있으면 '없는' 표현이 섞여도 폴백 카드를 막지 않는다.
    cards = ai_chat.select_product_cards(products[:1], "재고가 없는 약은 빼고 준비했어요.")
    assert [c["id"] for c in cards] == ["801"]


def test_system_prompt_has_diarrhea_and_gastro_rules():
    prompt = ai_chat.build_system_prompt()
    assert "## 설사 · 소화기 증상 추천 규칙" in prompt
    assert 'get_category_items(category_name="설사 지사제/위경련 및 복통약")' in prompt
    assert 'get_category_items(category_name="제산제/역류성식도염/소화제")' in prompt
    assert "스멕타" in prompt and "로페스탑" in prompt
    assert "장염약 1일 3회/2일분 (증상체크필수)(L9)" in prompt
    assert "설사가 포함된" in prompt or "설사 증상이 있는 대화에서" in prompt
    assert "설사 단독이든 다른 증상과 복합이든" in prompt
    assert 'get_category_items(category_name="어린이조제약")' in prompt and "장염" in prompt


@pytest.mark.parametrize(
    "text, diarrhea_only",
    [
        ("설사만 있어요", True),
        ("설사", True),
        ("설사가 나요", True),
        ("물변이에요", True),
        ("설사하고 열도 나요", False),
        ("속쓰림, 설사, 열", False),
        ("설사랑 복통이 있어요", False),
        ("설사 없고 속쓰림만 있어요", False),
        ("두통이 있어요", False),
    ],
)
def test_is_diarrhea_only_symptom(text, diarrhea_only):
    assert ai_chat.is_diarrhea_only_symptom(text) is diarrhea_only


def test_build_system_prompt_adds_diarrhea_only_and_compounded_hints():
    only = ai_chat.build_system_prompt(user_message="설사만 있어요")
    assert "## 이번 손님 메시지 — 설사 단독 증상 감지 (지사제 일반의약품 우선)" in only
    assert 'get_category_items(category_name="설사 지사제/위경련 및 복통약")' in only
    assert "## 이번 손님 메시지 — 설사가 있는 조제약 추천" not in only
    # 어린이 설사에는 성인용 동적 안내를 붙이지 않는다
    assert "## 이번 손님 메시지 — 설사 단독 증상 감지" not in ai_chat.build_system_prompt(user_message="아이 설사")
    # 조제약 요청 + 앞선 설사 증상 → 장염약 동적 안내
    compounded = ai_chat.build_system_prompt(
        user_message="조제약 추천이 없는데", symptom_context="속쓰림, 설사, 열 조제약 추천이 없는데"
    )
    assert "## 이번 손님 메시지 — 설사가 있는 조제약 추천 (장염약 우선)" in compounded
    assert "상품명에 \"장염약\"이 들어간 재고 있는 조제약" in compounded


def test_search_menu_expands_diarrhea_and_stomach_queries(stub_dk):
    stool = json.loads(server.search_menu("설사"))
    assert stool["matched_category"]["name"] == "설사 지사제/위경련 및 복통약"
    assert stub_dk.calls[0][0] == "get_category_items"
    assert stub_dk.calls[0][1] == ("설사 지사제/위경련 및 복통약",)
    names = [it["name"] for it in stool["items"]]
    assert all(it["in_stock"] is True for it in stool["items"])
    assert any("스멕타" in n for n in names[:3])
    assert names.index("로페스탑(지사제) 10캡슐 ( 9살부터 복용 가능)") < names.index("부스코판플러스 1박스 10정")

    stomach = json.loads(server.search_menu("속쓰림"))
    assert stomach["matched_category"]["name"] == "제산제/역류성식도염/소화제"
    assert stub_dk.calls[1][1] == ("제산제/역류성식도염/소화제",)
    assert stomach["items"][0]["in_stock"] is True
    assert stomach["items"][-1]["name"] == "훼스탈플러스 1박스 20정"  # 품절은 뒤로


def test_get_category_items_ranks_diarrhea_and_stomach_categories(stub_dk):
    diarrhea = json.loads(server.get_category_items("설사 지사제/위경련 및 복통약"))
    assert "지사제" in diarrhea["priority_note"] and "장염약" in diarrhea["priority_note"]
    names = [it["name"] for it in diarrhea["items"]]
    assert names.index("부스코판플러스 1박스 10정") == len(names) - 1  # 지사제 다음(부스코판)은 뒤
    for expected in ("스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16)", "로페스탑(지사제) 10캡슐 ( 9살부터 복용 가능)", "듀오레플러스(지사제) 1박스 10정"):
        assert expected in names[:4]

    stomach = json.loads(server.get_category_items("제산제/역류성식도염/소화제"))
    assert "제산제" in stomach["priority_note"]
    assert stomach["items"][-1]["name"] == "훼스탈플러스 1박스 20정"
    assert stomach["items"][-1]["in_stock"] is False
    assert all(it["in_stock"] is True for it in stomach["items"][:-1])

    compounded = json.loads(server.get_category_items("증상별 조제약"))
    assert "장염약" in compounded["priority_note"]


def test_chat_composite_stomach_diarrhea_fever_returns_cards_and_severe_button(client, install_fake, stub_dk):
    reply = (
        "속쓰림, 설사, 열이 함께 있으시군요. 지금 재고 있는 일반의약품으로 증상별로 골라 봤어요.\n\n"
        "**속쓰림**\n"
        "- **개비스콘 듀얼 액션 Gaviscon 1포 10ml**: 10,000동\n"
        "- **알마겔현탁액 1포(제산제)**: 5,000동\n\n"
        "**설사**\n"
        "- **스멕타(지사제) Smecta Go 1포**: 12,000동\n\n"
        "**열**\n"
        "- **타이레놀 500mg(진통해열제)**: 90,000동\n\n"
        "상품 카드의 [담기]를 눌러 주문하실 수 있어요. 아래 '증상이 심한 경우' 버튼을 눌러 주세요."
    )
    fake = install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "get_category_items", {"category_name": "제산제/역류성식도염/소화제"}),
            ToolUseBlock("tu_2", "get_category_items", {"category_name": "설사 지사제/위경련 및 복통약"}),
            ToolUseBlock("tu_3", "get_category_items", {"category_name": "진통해열/소염제"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(reply)]),
    ])
    data = client.post("/api/chat", json=_user_msg("속쓰림, 설사, 열")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items", "get_category_items", "get_category_items"]
    ids = [c["id"] for c in data["products"]]
    # 속쓰림(제산제), 설사(지사제), 열(진통제) 카드가 모두 내려온다
    assert {"801", "802", "811", "101"} <= set(ids)
    assert all(c["available"] is True for c in data["products"])
    # 품절·판매중지 상품은 카드에 없다
    assert "804" not in ids and "102" not in ids and "608" not in ids
    assert data["show_severe_symptom_button"] is True
    assert data["show_delivery_fee_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "## 설사 · 소화기 증상 추천 규칙" in system


def test_chat_composite_without_tool_calls_recovers_product_cards_and_button(client, install_fake, stub_dk):
    # AI가 도구 호출 없이 답변만 적은(또는 결과를 못 받은) 경우에도,
    # 답변에 언급된 재고 상품을 카테고리 재조회로 보강해 카드와 버튼이 누락되지 않는다.
    reply = (
        "속쓰림에는 개비스콘 듀얼 액션 Gaviscon 1포 10ml, 설사에는 스멕타(지사제) Smecta Go 1포, "
        "열에는 타이레놀 500mg을 추천해요. 상품 카드의 [담기]를 눌러 주문하실 수 있어요. "
        "아래 '💊 증상이 심한 경우 (조제약 추천)' 버튼을 눌러 주세요."
    )
    install_fake([FakeResponse([TextBlock(reply)])])
    data = client.post("/api/chat", json=_user_msg("속쓰림, 설사, 열")).json()
    assert data["ok"] is True
    assert data["tools_used"] == []
    # 보강 조회: 진통해열/소염제, 설사 지사제, 제산제/소화제 카테고리
    called_categories = [c[1][0] for c in stub_dk.calls if c[0] == "get_category_items"]
    assert set(called_categories) == {"진통해열/소염제", "설사 지사제/위경련 및 복통약", "제산제/역류성식도염/소화제"}
    ids = [c["id"] for c in data["products"]]
    assert {"801", "811", "101"} <= set(ids)
    assert data["show_severe_symptom_button"] is True


def test_chat_severe_button_message_recovers_enteritis_compounded_card(client, install_fake, stub_dk):
    history = [
        {"role": "user", "content": "속쓰림, 설사, 열"},
        {"role": "assistant", "content": "속쓰림에는 개비스콘, 설사에는 스멕타, 열에는 타이레놀 500mg을 추천해요."},
    ]
    fake = install_fake([
        FakeResponse([TextBlock(
            "말씀하신 설사 증상에는 장염약 1일 3회/2일분 (증상체크필수)(L9)을 추천해요. "
            "상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상을 체크하실 수 있어요."
        )]),
    ])
    history.append({"role": "user", "content": "조제약 추천이 없는데"})
    data = client.post("/api/chat", json={"messages": history}).json()
    assert data["ok"] is True
    assert data["tools_used"] == []
    # 조제약 요청 + 앞선 설사 증상 → 증상별 조제약 보강 조회 → 장염약 카드
    assert [c[0] for c in stub_dk.calls] == ["get_category_items"]
    assert stub_dk.calls[0][1] == ("증상별 조제약",)
    assert [c["id"] for c in data["products"]] == ["202"]
    card = data["products"][0]
    assert card["name"] == "장염약 1일 3회/2일분 (증상체크필수)(L9)"
    assert card["category_name"].startswith("증상별")
    assert card["has_options"] is True
    assert data["show_severe_symptom_button"] is False
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 설사가 있는 조제약 추천 (장염약 우선)" in system


def test_chat_diarrhea_only_recommends_antidiarrheal_otc_and_button(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "설사 지사제/위경련 및 복통약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "설사만 있으실 때는 스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16)과 "
            "로페스탑(지사제) 10캡슐 ( 9살부터 복용 가능)을 우선 추천해요. "
            "상품 카드의 [담기]를 눌러 주문하실 수 있어요. 아래 '증상이 심한 경우' 버튼을 눌러 주세요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("설사만 있어요")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[0][1] == ("설사 지사제/위경련 및 복통약",)
    assert set(c["id"] for c in data["products"]) == {"811", "812"}
    assert all(c["category_name"] == "설사 지사제/위경련 및 복통약" for c in data["products"])
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 설사 단독 증상 감지 (지사제 일반의약품 우선)" in system


def test_chat_diarrhea_severe_button_message_recommends_enteritis_compounded(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "증상별 조제약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "말씀하신 설사에는 장염약 1일 3회/2일분 (증상체크필수)(L9)을 추천해요. "
            "상품 카드의 [담기 · 옵션 선택]을 누르면 세부 증상을 체크하실 수 있어요."
        )]),
    ])
    history = [
        {"role": "user", "content": "설사만 있어요"},
        {"role": "assistant", "content": "설사에는 스멕타(지사제) Smecta Go 1포를 추천해요."},
        {"role": "user", "content": ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE},
    ]
    data = client.post("/api/chat", json={"messages": history}).json()
    assert data["ok"] is True
    assert stub_dk.calls[0][1] == ("증상별 조제약",)
    # 설사가 포함된 증상의 조제약은 장염약을 우선 추천 (감기 조제약 201·위경련 약 203 카드 없음)
    assert [c["id"] for c in data["products"]] == ["202"]
    assert data["products"][0]["has_options"] is True
    assert data["show_severe_symptom_button"] is False


def test_should_show_severe_symptom_button_when_reply_mentions_button_even_without_cards():
    reply = "아래 '💊 증상이 심한 경우 (조제약 추천)' 버튼을 눌러 주세요."
    assert ai_chat.should_show_severe_symptom_button("속쓰림, 설사, 열", [], reply) is True
    assert ai_chat.should_show_severe_symptom_button("설사만 있어요", [], "증상이 심한 경우 버튼을 눌러 조제약을 추천받으세요.") is True
    # 카드가 없고 버튼 안내도 없으면 기존처럼 버튼을 띄우지 않는다
    assert ai_chat.should_show_severe_symptom_button("두통이 있어요", [], "두통에는 타이레놀 500mg을 추천해요.") is False
    # 조제약 추천 턴·증상 질문·배달비 질문 등에는 띄우지 않는다
    assert ai_chat.should_show_severe_symptom_button("조제약 추천이 없는데", [], reply) is False
    assert ai_chat.should_show_severe_symptom_button("속쓰림, 설사, 열", [], "어떤 증상이신지 알려주세요. " + reply) is False
    assert ai_chat.should_show_severe_symptom_button("배달비 얼마예요?", [], reply) is False


def test_recovery_categories_for_turn_maps_symptoms():
    assert ai_chat.recovery_categories_for_turn("목통증") == ["기침,가래 목 감기약"]
    assert ai_chat.recovery_categories_for_turn("두통이 있어요") == ["진통해열/소염제"]
    assert ai_chat.recovery_categories_for_turn("몸살만 있어요") == ["진통해열/소염제", "감기/장염약 combo(일반의약품)"]
    assert ai_chat.recovery_categories_for_turn("설사만 있어요") == ["설사 지사제/위경련 및 복통약"]
    assert set(ai_chat.recovery_categories_for_turn("속쓰림, 설사, 열")) == {
        "진통해열/소염제", "설사 지사제/위경련 및 복통약", "제산제/역류성식도염/소화제",
    }
    assert ai_chat.recovery_categories_for_turn("조제약 추천이 없는데", "속쓰림, 설사, 열") == ["증상별 조제약"]
    assert ai_chat.recovery_categories_for_turn("조제약 추천이 없는데", "6살 아이 설사") == ["어린이조제약"]


# ---------------------------------------------------------------------------
# 만 3세 미만 영유아 문의 → 조제약 불가 안내 멘트 (상품·버튼 없음)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("24개월", True),
        ("24개월 아이 조제약 가능해요?", True),
        ("만 2세", True),
        ("만 2세 아이가 열이 나요", True),
        ("만 3세 미만", True),
        ("36개월 미만 아이", True),
        ("돌 아기 감기", True),
        ("18개월 아기 조제약 문의", True),
        ("생후 6개월", True),
        ("두 돌 아이", True),
        ("만 3세 이상", False),
        ("만 3세 아이 열이 나요", False),
        ("36개월", False),
        ("12세 아이 열", False),
        ("두통이 있어요", False),
        ("타이레놀 있어요?", False),
        ("", False),
    ],
)
def test_is_under3_child_inquiry(text, expected):
    assert ai_chat.is_under3_child_inquiry(text) is expected


def test_under3_compounded_message_exact_text_and_prompt_rule():
    assert ai_chat.UNDER3_COMPOUNDED_MESSAGE == (
        "저희 약국은 만 3세 이상부터 조제약이 가능하여, 만 3세 미만 아이는 약국에서 조제약이 불가능합니다. "
        "병원에서 의사 진료를 받아보시길 바랍니다."
    )
    prompt = ai_chat.build_system_prompt()
    assert "## 만 3세 미만 영유아 문의 안내 (조제약 불가)" in prompt
    assert ai_chat.UNDER3_COMPOUNDED_MESSAGE in prompt
    assert "만 3세 미만 아이 이야기를 하면" in prompt
    assert ai_chat.should_show_severe_symptom_button("24개월 아이 조제약", [], "증상이 심한 경우 버튼") is False


@pytest.mark.parametrize(
    "message",
    [
        "24개월 아이 조제약 가능해요?",
        "만 2세 아이가 열이 나요",
        "만 3세 미만 조제약 되나요?",
        "36개월 미만 아이 감기약",
        "돌 아기 조제약 문의",
    ],
)
def test_chat_under3_child_inquiry_returns_fixed_message_without_products_or_button(client, install_fake, stub_dk, message):
    fake = install_fake([])  # Anthropic 호출이 일어나면 AssertionError
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.UNDER3_COMPOUNDED_MESSAGE
    assert data["products"] == []
    assert data["tools_used"] == []
    assert data["show_severe_symptom_button"] is False
    assert data["show_delivery_fee_button"] is False
    assert fake.messages.calls == []
    assert stub_dk.calls == []


def test_chat_under3_followup_compounded_request_keeps_fixed_message(client, install_fake, stub_dk):
    install_fake([])
    history = [
        {"role": "user", "content": "만 2세 아이가 열이 나요"},
        {"role": "assistant", "content": ai_chat.UNDER3_COMPOUNDED_MESSAGE},
        {"role": "user", "content": "조제약 추천해줘"},
    ]
    data = client.post("/api/chat", json={"messages": history}).json()
    assert data["ok"] is True
    assert data["reply"] == ai_chat.UNDER3_COMPOUNDED_MESSAGE
    assert data["products"] == []
    assert data["show_severe_symptom_button"] is False
    assert stub_dk.calls == []


def test_under3_detection_does_not_block_three_year_old_child_flow(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "어린이 일반의약품"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("만 3세 아이 열에는 누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml을 먼저 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("만 3세 아이가 열이 나요")).json()
    assert data["ok"] is True
    assert stub_dk.calls[0][0] == "get_category_items"
    assert [c["id"] for c in data["products"]] == ["301"]
    assert data["show_severe_symptom_button"] is True


# ---------------------------------------------------------------------------
# 상품 추천 답변 끝 — '더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요' 안내 멘트
# ---------------------------------------------------------------------------

def test_chat_recommendation_reply_ends_with_more_menu_footer(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("타이레놀 500mg을 추천해요.")]),
    ])
    data = client.post("/api/chat", json=_user_msg("타이레놀 추천해주세요")).json()
    assert data["ok"] is True
    assert data["products"]
    assert data["reply"].endswith(ai_chat.MORE_MENU_FOOTER_TEXT)
    assert data["reply"].count("더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요") == 1


def test_chat_recommendation_reply_does_not_duplicate_more_menu_footer(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "타이레놀"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("타이레놀 500mg을 추천해요.\n\n더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요")]),
    ])
    data = client.post("/api/chat", json=_user_msg("타이레놀 추천해주세요")).json()
    assert data["ok"] is True
    assert data["products"]
    assert data["reply"].count("더 많은 약 종류 확인은 전체메뉴보기에서 확인해주세요") == 1


def test_chat_no_recommendation_reply_has_no_more_menu_footer(client, install_fake, stub_dk):
    # 미보유 안내 — 추천 상품 카드가 0개이므로 전체메뉴보기 멘트를 붙이지 않는다.
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "search_menu", {"query": "목앤스프레이"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(ai_chat.NOT_AVAILABLE_MESSAGE)]),
    ])
    data = client.post("/api/chat", json=_user_msg("목앤스프레이 있나요?")).json()
    assert data["ok"] is True
    assert data["products"] == []
    assert data["reply"] == ai_chat.NOT_AVAILABLE_MESSAGE
    assert "전체메뉴보기" not in data["reply"]

    # 1단계 증상 질문(카드 0개)에도 붙이지 않는다.
    install_fake([
        FakeResponse([TextBlock(ai_chat.SYMPTOM_STEP1_MESSAGE)]),
    ])
    data2 = client.post("/api/chat", json=_user_msg("감기 증상이 있어요")).json()
    assert data2["products"] == []
    assert "전체메뉴보기" not in data2["reply"]


def test_append_more_menu_footer_unit():
    assert ai_chat.append_more_menu_footer("타이레놀 500mg을 추천해요.") == (
        "타이레놀 500mg을 추천해요.\n\n" + ai_chat.MORE_MENU_FOOTER_TEXT
    )
    already = "타이레놀 500mg을 추천해요.\n\n" + ai_chat.MORE_MENU_FOOTER_TEXT
    assert ai_chat.append_more_menu_footer(already) == already
