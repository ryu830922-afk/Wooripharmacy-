# -*- coding: utf-8 -*-
"""독감약·코로나약(치료제·처방약) — 미보유·병원 처방 안내 규칙 (2026-12-29 연욱님 요청).

요청 원문:
  "키트가 아니라 독감약 있냐고 물어보면 해당약은 저희약국에 없습니다 병원에서 처방 받으세요
   독감약이랑 코로나약 물어볼때 이렇게 안내해줘"

검증 항목
- 독감약·코로나약·치료제·처방약·타미플루·팍스로비드 → "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."
  (키트·카테고리 설명글·오타 제안보다 먼저 · 배달K 조회 없이 · needs_staff=False · Claude 0회)
- 키트 질문(독감키트·코로나키트·독감/코로나 키트·독감 코로나 키트 있나요?)은 기존 키트 카테고리 안내 유지
- '키트가 아니라 독감약'처럼 키트를 부정하며 약을 묻는 문맥은 처방 안내
- 감기약·몸살약·종합감기약 등 일반 감기 문의와 일반 미보유 문구(MEDICINE_NOT_FOUND_MESSAGE)는 그대로
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import ai_chat
import medicine_lookup
import server

PRESCRIPTION_MESSAGE = "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."
KIT_CATEGORY = "코로나독감 / 독감/코로나 키트"


class _NoCallDeliveryK:
    """처방 안내는 배달K 를 조회하지 않고 바로 응답해야 한다."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def _fail(self, name, *args, **kwargs):
        self.calls.append((name, args))
        raise AssertionError(f"처방 안내에서 배달K 호출이 일어났습니다: {name}")

    def search_products(self, *args, **kwargs):
        return self._fail("search_products", *args, **kwargs)

    def get_categories(self, *args, **kwargs):
        return self._fail("get_categories", *args, **kwargs)

    def get_all_products(self, *args, **kwargs):
        return self._fail("get_all_products", *args, **kwargs)

    def get_category_items(self, *args, **kwargs):
        return self._fail("get_category_items", *args, **kwargs)

    def get_product_detail(self, *args, **kwargs):
        return self._fail("get_product_detail", *args, **kwargs)


class _KitDeliveryK:
    """코로나독감 / 독감/코로나 키트 카테고리와 키트 상품만 있는 가짜 배달K."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.categories = [
            {"id": "52608", "name": KIT_CATEGORY, "is_hidden": False, "description": ""},
            {"id": "75746", "name": "종합감기약/에키나포스(감기증상치료제)", "is_hidden": False, "description": ""},
            {"id": "75755", "name": "기침,가래 목 감기약", "is_hidden": False, "description": ""},
            {"id": "52593", "name": "코감기약/알러지비염/알러지약/코세척제", "is_hidden": False, "description": ""},
            {"id": "75742", "name": "진통해열/소염제", "is_hidden": False, "description": ""},
        ]
        self.products = [
            {
                "id": "9001",
                "name": "코로나+독감키트",
                "price_vnd": 150000,
                "status": "판매중",
                "in_stock": True,
                "category_id": "52608",
                "category_name": KIT_CATEGORY,
            },
            {
                "id": "9002",
                "name": "독감키트 influenza A/B",
                "price_vnd": 120000,
                "status": "판매중",
                "in_stock": True,
                "category_id": "52608",
                "category_name": KIT_CATEGORY,
            },
        ]

    def get_categories(self):
        self.calls.append(("get_categories",))
        return {"shop_id": self.shop_id, "categories": [dict(c) for c in self.categories]}

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query))
        q = str(query or "").lower().replace(" ", "")
        items = [
            p for p in self.products
            if q and (q in p["name"].lower().replace(" ", ""))
        ]
        return {"items": [dict(p) for p in items[:limit]]}

    def get_all_products(self):
        self.calls.append(("get_all_products",))
        return {"products": [dict(p) for p in self.products]}, 0.0, False

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for product in self.products:
            if str(product.get("id")) == str(product_id):
                return dict(product)
        return None

    def get_category_items(self, category_name, *, on_sale_only=False):
        self.calls.append(("get_category_items", category_name))
        return {
            "shop_id": self.shop_id,
            "category": {"id": "52608", "name": category_name},
            "items": [dict(p) for p in self.products if p["category_name"] == category_name],
        }


# ---------------------------------------------------------------------------
# ① 처방 안내 대상 — 정확한 문구 · 미보유 코드 · 직원 대기 아님 · 배달K 호출 0회
# ---------------------------------------------------------------------------

PRESCRIPTION_QUERIES = [
    "독감약",
    "독감약 있나요?",
    "안녕하세요 독감약 있어요?",
    "코로나약",
    "코로나약 있나요?",
    "코로나 치료제",
    "독감 치료제",
    "타미플루",
    "타미플루 있나요?",
    "팍스로비드",
    "독감치료제 있어요?",
    "독감 처방약 주세요",
    "코로나처방약 있나요?",
    "코로나19약",
    "인플루엔자약",
    "독감약 얼마예요?",
    "코로나약 취급하나요?",
    "독감약 파나요?",
    "키트가 아니라 독감약",
    "키트 말고 독감약 있어요?",
]


@pytest.mark.parametrize("text", PRESCRIPTION_QUERIES)
def test_prescription_only_inquiry_returns_fixed_message_without_deliveryk_call(text):
    dk = _NoCallDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)

    assert result is not None
    assert result["found"] is False
    assert result["code"] == medicine_lookup.CODE_NOT_FOUND
    assert result["reply"] == PRESCRIPTION_MESSAGE
    assert result["categories"] == []
    assert dk.calls == []


def test_prescription_message_constant_matches_user_wording():
    assert medicine_lookup.PRESCRIPTION_REQUIRED_MESSAGE == (
        "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."
    )
    # 일반 미보유 안내 문구는 바뀌지 않는다
    assert medicine_lookup.MEDICINE_NOT_FOUND_MESSAGE == "해당 약은 저희 약국에 없습니다."


def test_prescription_detector_matches_before_typo_suggestion():
    # '타미플루'는 오타 제안(테라플루)보다 처방 안내가 먼저다
    assert medicine_lookup._is_prescription_only_inquiry("타미플루 있나요?") is True
    assert medicine_lookup._is_prescription_only_inquiry("팍스로비드 있나요?") is True
    # 키트를 부정하며 묻는 문맥은 처방 안내
    assert medicine_lookup._is_prescription_only_inquiry("키트가 아니라 독감약") is True
    assert medicine_lookup._is_prescription_only_inquiry("키트 말고 독감약 있어요?") is True


# ---------------------------------------------------------------------------
# ② 제외 대상 — 키트 질문은 기존 키트 카테고리 안내 유지
# ---------------------------------------------------------------------------

KIT_QUERIES = [
    "독감키트",
    "독감 키트",
    "코로나키트",
    "코로나 키트",
    "독감/코로나 키트",
    "코로나독감키트",
    "독감 코로나 키트 있나요?",
    "검사키트",
    "자가키트",
]


@pytest.mark.parametrize("text", KIT_QUERIES)
def test_kit_queries_are_not_treated_as_prescription_drugs(text):
    assert medicine_lookup._is_prescription_only_inquiry(text) is False


@pytest.mark.parametrize(
    "text",
    ["독감키트", "코로나키트", "코로나 키트", "독감/코로나 키트", "독감 코로나 키트 있나요?"],
)
def test_kit_queries_keep_kit_category_guide(text):
    dk = _KitDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)

    assert result is not None
    assert result["found"] is True
    assert result["code"] == medicine_lookup.CODE_FOUND
    assert KIT_CATEGORY in result["reply"]
    assert PRESCRIPTION_MESSAGE not in result["reply"]
    assert result["categories"] == [KIT_CATEGORY]


# ---------------------------------------------------------------------------
# ③ 일반 감기 문의는 기존 규칙 유지
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["감기약", "감기약 있어요?", "몸살약", "종합감기약", "코로나19", "독감"])
def test_general_cold_and_bare_words_keep_existing_behavior(text):
    assert medicine_lookup._is_prescription_only_inquiry(text) is False
    dk = _KitDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is None or result["reply"] != PRESCRIPTION_MESSAGE


# ---------------------------------------------------------------------------
# ④ /api/chat — 직원 대기로 넘기지 않고 바로 처방 안내만 응답 (Claude 0회)
# ---------------------------------------------------------------------------

class _FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        raise AssertionError("AI 가 호출되지 않아야 하는 테스트인데 호출되었습니다.")


class _FakeAnthropic:
    def __init__(self) -> None:
        self.messages = _FakeMessages()


@pytest.fixture()
def install_fake(monkeypatch):
    fake = _FakeAnthropic()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
    server.chat_service.reset_client()
    return fake


def _post(client, text: str, sid: str) -> dict:
    payload = {"messages": [{"role": "user", "content": text}], "session_id": sid}
    resp = client.post("/api/chat", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.parametrize(
    "text",
    ["독감약 있나요?", "코로나약 있나요?", "안녕하세요 독감약 있어요?", "타미플루", "팍스로비드"],
)
def test_chat_api_returns_prescription_guide_without_staff_wait(
    client, ai_off_default, install_fake, stub_dk, text
):
    fake = install_fake
    sid = "rx-only-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == PRESCRIPTION_MESSAGE
    assert data["needs_staff"] is False
    assert data["skip_ai_reply"] is False
    assert data["medicine_lookup"] is True
    assert data["medicine_lookup_found"] is False
    assert data["categories"] == []
    assert isinstance(data["user_message_id"], int)
    assert isinstance(data["assistant_message_id"], int)
    assert fake.messages.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", text),
        ("assistant", PRESCRIPTION_MESSAGE),
    ]


def test_chat_api_kit_question_still_returns_kit_category(client, ai_off_default, install_fake, monkeypatch):
    fake = install_fake
    monkeypatch.setattr(server, "client", _KitDeliveryK())
    sid = "rx-kit-0001"
    data = _post(client, "코로나 키트", sid)

    assert data["code"] == "medicine_lookup_found"
    assert KIT_CATEGORY in data["reply"]
    assert data["reply"] != PRESCRIPTION_MESSAGE
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# ⑤ 독감조제약·코로나조제약·인플루엔자조제약 — 독감/코로나 + 조제약·수식 조합 (2026-12-29 추가 신고)
#    "독감조제약 있나요?" → 일반 조제약 안내로 잘못 안내되던 문제
# ---------------------------------------------------------------------------

PRESCRIPTION_COMPOUNDED_QUERIES = [
    "독감조제약 있나요?",
    "독감조제약",
    "독감 조제약 있나요?",
    "어린이 독감조제약",
    "아기 독감 조제약",
    "성인 독감조제약",
    "독감 먹는약",
    "코로나조제약",
    "코로나조제약 있나요?",
    "어린이 코로나조제약",
    "인플루엔자조제약",
    "인플루엔자 조제약",
    "독감 처방 조제약",
    "독감 경구약",
    "독감 항바이러스 조제약",
]


@pytest.mark.parametrize("text", PRESCRIPTION_COMPOUNDED_QUERIES)
def test_flu_covid_compounded_inquiry_returns_prescription_message_without_deliveryk_call(text):
    dk = _NoCallDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)

    assert result is not None
    assert result["found"] is False
    assert result["code"] == medicine_lookup.CODE_NOT_FOUND
    assert result["reply"] == PRESCRIPTION_MESSAGE
    assert dk.calls == []


@pytest.mark.parametrize(
    "text",
    ["감기조제약", "코감기조제약", "기침조제약", "몸살조제약", "조제약", "어린이 조제약", "성인 조제약"],
)
def test_non_flu_compounded_inquiry_keeps_compounded_guide(text):
    assert medicine_lookup._is_prescription_only_inquiry(text) is False
    dk = _KitDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None
    assert result["found"] is True
    assert PRESCRIPTION_MESSAGE not in result["reply"]
    assert "조제약" in result["reply"]


@pytest.mark.parametrize("text", ["독감 검사키트", "독감조제약 키트"])
def test_flu_compounded_with_positive_kit_stays_kit_question(text):
    # 키트가 긍정 문맥으로 들어가면 처방 안내가 아니라 기존 키트 흐름 유지
    assert medicine_lookup._is_prescription_only_inquiry(text) is False


@pytest.mark.parametrize("text", ["독감조제약 있나요?", "코로나조제약 있나요?", "독감 조제약", "어린이 독감조제약", "감기조제약"])
def test_chat_api_flu_compounded_vs_general_compounded(client, ai_off_default, install_fake, monkeypatch, text):
    fake = install_fake
    monkeypatch.setattr(server, "client", _KitDeliveryK())
    sid = "rx-comp-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    if text == "감기조제약":
        assert data["code"] == "medicine_lookup_found"
        assert PRESCRIPTION_MESSAGE not in data["reply"]
    else:
        assert data["code"] == "medicine_lookup_not_found"
        assert data["reply"] == PRESCRIPTION_MESSAGE
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
