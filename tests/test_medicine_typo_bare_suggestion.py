# -*- coding: utf-8 -*-
"""질문 표현 없는 짧은 약명 오타도 유사 약명을 제안한다 (2026-12-29 연욱님 신고).

연욱님 보고:
- "배달k에 등록된 약 이름 비슷한거 나오면 혹시 까마그라 말씀하시나요? 이런식으로 물어봐달라고했는데 또 원상복구시켰어? 왜안돼"
- 사진 속 실제 테스트: `라마실` → 직원 대기 / `카마그라` → 카테고리 설명글 안내 / `해모캔디` → 직원 대기

원인:
1) `_lookup_did_you_mean()` 이 `has_marker`(있나요? 등)·`dosage_suffix`·`known_unavailable` 안에서만 호출돼
   질문 표현 없이 약 이름만 보낸 `라마실`·`해모캔디`가 직원 대기(None)로 떨어졌다.
2) `카마그라` 는 배달K 상품 태그(`카마그라 100mg 경구 젤리 ...`)가 전체메뉴 설명글 인덱스에 들어 있어
   `_lookup_menu_description()` 이 먼저 잡고 카테고리 안내를 돌려줬다.

수정: 정확 상품명 검색(②)·카테고리명 일치(③ 이름)가 안 맞으면 설명글 매칭(⑤)보다 먼저
오타 유사 약명 제안(④)을 실행한다. 오타 후보가 없을 때만 기존 조건(질문 표현·제형 접미사·알려진 미보유)으로
'해당 약은 없습니다'를 답하고, 그 밖의 짧은 단어는 기존처럼 직원 대기(None)로 남긴다.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import ai_chat
import medicine_lookup
import server


class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "text", "text": self.text}


class _FakeResponse:
    def __init__(self, content, stop_reason: str = "end_turn") -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.usage = SimpleNamespace(input_tokens=10, output_tokens=5)


class _FakeMessages:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.responses:
            raise AssertionError("AI 가 호출되지 않아야 하는 테스트인데 호출되었습니다.")
        return self.responses.pop(0)


class _FakeAnthropic:
    def __init__(self, responses: list) -> None:
        self.messages = _FakeMessages(responses)


@pytest.fixture()
def install_fake(monkeypatch):
    def _install(responses: list) -> _FakeAnthropic:
        fake = _FakeAnthropic(responses)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
        monkeypatch.delenv("CLAUDE_MODEL", raising=False)
        monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
        server.chat_service.reset_client()
        return fake

    return _install


class _LiveTypoMenuDeliveryK:
    """실제 배달K 메뉴(2026-12-29 확인 · locale=ko)를 그대로 옮긴 가짜 메뉴.

    - 까마그라 4종(+ 태그에 `카마그라` 가 들어 있는 젤리 2종) → 남성전용/ 탈모약/금연패치
    - 라미실 크림(판매중) · 라미실 원스(판매중지) → 약성분연고및크림/무좀약/비판텐제품
    - 해머캔디 3종 → 남성전용/ 탈모약/금연패치
    - 테라플루 2종 → 종합감기약/에키나포스(감기증상치료제)
    """

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.categories = [
            {"id": "52610", "name": "남성전용/ 탈모약/금연패치", "description": "", "is_hidden": False},
            {"id": "52598", "name": "약성분연고및크림/무좀약/비판텐제품", "description": "", "is_hidden": False},
            {"id": "75746", "name": "종합감기약/에키나포스(감기증상치료제)", "description": "", "is_hidden": False},
        ]
        self.products = [
            {"id": "2150182", "name": "까마그라 100mg  1포", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 14, "status": "판매중", "tags": "까마그라,100mg,,1포"},
            {"id": "2146911", "name": "까마그라 젤리 100mg (1박스 49포)", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 6, "status": "판매중", "tags": "카마그라 100mg 경구용 젤리 1박스(49포)"},
            {"id": "2146918", "name": "까마그라 젤리 100mg (1박스 7포)", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 12, "status": "판매중", "tags": "카마그라 100mg 경구 젤리 1박스(7포)"},
            {"id": "4156789", "name": "까마그라 츄어블 100mg 4가지 과일맛 (1판 4정)", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 11, "status": "판매중", "tags": "까마그라,100mg,츄어블"},
            {"id": "3435716", "name": "라미실 크림 1%/ 15g ( 박스손상있음 구매시 참고해주세요)", "category_id": "52598", "is_display": True, "is_stock": True, "stock": 6, "status": "판매중", "tags": "라미실,무좀,크림"},
            {"id": "2149151", "name": "무좀 치료제 라미실 원스 4g(박스손상있음 구매시 참고해주세요)", "category_id": "52598", "is_display": False, "is_stock": False, "stock": 0, "status": "판매중지", "tags": ""},
            {"id": "2150166", "name": "해머캔디 오리지널 1박스 8개", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 2, "status": "판매중", "tags": "해머캔디,오리지널,1박스,5개"},
            {"id": "2150158", "name": "해머캔디 1박스 32개- 스프레이미포함", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 3, "status": "판매중", "tags": "해머캔디,오리지널,1박스,32개"},
            {"id": "2150181", "name": "해머캔디 1개", "category_id": "52610", "is_display": True, "is_stock": True, "stock": 16, "status": "판매중", "tags": "해머캔디"},
            {"id": "9001", "name": "테라플루 데이타임 6개입", "category_id": "75746", "is_display": True, "is_stock": True, "stock": 5, "status": "판매중", "tags": "테라플루,감기약"},
            {"id": "9002", "name": "테라플루 나이트타임 6개입", "category_id": "75746", "is_display": True, "is_stock": True, "stock": 5, "status": "판매중", "tags": "테라플루,감기약"},
        ]

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    def _category_name(self, category_id):
        for category in self.categories:
            if category["id"] == category_id:
                return category["name"]
        return ""

    def get_categories(self):
        self._record("get_categories")
        return {"categories": [dict(c) for c in self.categories]}

    def get_all_products(self):
        self._record("get_all_products")
        return {"products": [dict(p) for p in self.products]}, 0.0, False

    def search_products(self, query, limit=10, *, with_description=True):
        self._record("search_products", query)
        q = str(query or "").lower()
        items = []
        for product in self.products:
            if not product.get("is_display", True):
                continue
            name = product["name"].lower()
            # 실제 배달K 검색처럼 '카마그라' 로도 '까마그라 젤리'(태그에 카마그라)가 걸려 온다
            if q and (q in name or (q == "카마그라" and "젤리" in name)):
                item = dict(product)
                item["category_name"] = self._category_name(product["category_id"])
                items.append(item)
        return {"items": items[:limit]}

    def get_product_detail(self, product_id):
        self._record("get_product_detail", product_id)
        for product in self.products:
            if str(product.get("id")) == str(product_id):
                return {"description": ""}
        return {"description": ""}

    def get_menu_description(self, product_id):
        return ""


@pytest.fixture()
def live_typo_dk(monkeypatch):
    dk = _LiveTypoMenuDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    return dk


def _post(client, text: str, sid: str | None = None, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}]}
    if sid:
        payload["session_id"] = sid
    payload.update(extra)
    resp = client.post("/api/chat", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1) 질문 표현 없이 약 이름만 보낸 오타 → 유사 약명 제안 (AI 0원 · needs_staff=False)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected_reply, expected_name, expected_category",
    [
        ("라마실", "혹시 라미실 말씀하시나요?", "라미실", "약성분연고및크림/무좀약/비판텐제품"),
        ("카마그라", "혹시 까마그라 말씀하시나요?", "까마그라", "남성전용/ 탈모약/금연패치"),
        ("해모캔디", "혹시 해머캔디 말씀하시나요?", "해머캔디", "남성전용/ 탈모약/금연패치"),
        ("테라프루", "혹시 테라플루 말씀하시나요?", "테라플루", "종합감기약/에키나포스(감기증상치료제)"),
    ],
)
def test_bare_typo_without_question_words_suggests_similar_name(
    client, ai_off_default, install_fake, live_typo_dk, text, expected_reply, expected_name, expected_category
):
    fake = install_fake([])
    sid = "bare-typo-0001"
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_did_you_mean"
    assert data["reply"] == expected_reply
    assert data["needs_staff"] is False
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is False
    assert data["suggestions"][0]["product_name"] == expected_name
    assert data["suggestions"][0]["category_name"] == expected_category
    assert data["suggestion"] == data["suggestions"][0]
    assert fake.messages.calls == []

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert msgs[-1]["role"] == "assistant" and msgs[-1]["text"] == expected_reply
    assert msgs[-1]["suggestion"]["product_name"] == expected_name
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_kamagra_typo_preferred_over_menu_description_tag_match():
    """'카마그라' 는 상품 태그(`카마그라 ...`) 설명글 매칭보다 오타 제안이 먼저다.

    설명글 인덱스가 준비돼(실서버처럼) 있어도 '까마그라' 를 먼저 물어봐야 한다.
    """
    dk = _LiveTypoMenuDeliveryK()
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True

    # 전제: 설명글 인덱스에는 '카마그라' 가 들어 있어 예전 순서라면 설명글 매칭이 먼저 잡혔다
    category_terms = medicine_lookup._parse_category_terms("카마그라")
    assert category_terms is not None
    description_hit = medicine_lookup._lookup_menu_description(category_terms, dk)
    assert description_hit is not None and description_hit.get("match_source") == "menu_description"
    assert "남성전용/ 탈모약/금연패치" in description_hit["reply"]

    result = medicine_lookup.lookup_medicine_message("카마그라", dk)
    assert result is not None
    assert result["code"] == medicine_lookup.CODE_DID_YOU_MEAN
    assert result["reply"] == "혹시 까마그라 말씀하시나요?"
    assert result["suggestion"]["product_name"] == "까마그라"
    assert result["suggestion"]["category_name"] == "남성전용/ 탈모약/금연패치"
    assert result.get("match_source") != "menu_description"


def test_kamagra_question_with_marker_also_suggests_before_menu_description():
    dk = _LiveTypoMenuDeliveryK()
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message("카마그라 있나요?", dk)
    assert result is not None and result["code"] == medicine_lookup.CODE_DID_YOU_MEAN
    assert result["reply"] == "혹시 까마그라 말씀하시나요?"


def test_exact_kamagra_name_still_finds_products():
    """정확한 이름 '까마그라' 는 기존처럼 상품을 찾아 카테고리를 안내한다."""
    dk = _LiveTypoMenuDeliveryK()
    result = medicine_lookup.lookup_medicine_message("까마그라", dk)
    assert result is not None and result["found"] is True
    assert result["code"] == medicine_lookup.CODE_FOUND
    assert result["categories"] == ["남성전용/ 탈모약/금연패치"]
    assert "까마그라 100mg" in result["reply"]


def test_bare_typo_suggestion_followup_yes_guides_category(
    client, ai_off_default, install_fake, live_typo_dk
):
    """'라마실' → '혹시 라미실 말씀하시나요?' → '네' → 라미실 카테고리 안내."""
    fake = install_fake([])
    sid = "bare-typo-confirm-0001"
    first = _post(client, "라마실", sid)
    assert first["code"] == "medicine_lookup_did_you_mean"

    data = _post(client, "네", sid)
    assert data["code"] == "medicine_typo_confirmed"
    assert data["reply"] == "네! 라미실은 전체메뉴보기 → 약성분연고및크림/무좀약/비판텐제품 카테고리에서 확인하실 수 있어요."
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# 2) 오타 후보가 없는 입력 — 오탐 없음
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["크립토나이트", "아무거나", "없는약12345"])
def test_bare_unknown_word_keeps_staff_wait_not_not_found(
    client, ai_off_default, install_fake, live_typo_dk, text
):
    """질문 표현 없는 모르는 단어는 기존처럼 직원 대기(미보유 안내 아님 · 오타 제안 없음)."""
    fake = install_fake([])
    data = _post(client, text, "bare-unknown-0001")
    assert data["code"] == "staff_reply_off"
    assert data["needs_staff"] is True
    assert "혹시" not in data["reply"]
    assert "suggestions" not in data
    assert fake.messages.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "감기",
        "두통",
        "파스",
        "소화제",
        "기침해요",
        "설사해요",
        "좋아요",
        "배고파요",
        "성인",
        "배송 언제 와요?",
        "영업시간 알려줘",
        "감기 몸살이 심해요",
    ],
)
def test_generic_symptoms_and_chat_sentences_have_no_false_typo_suggestion(
    client, ai_off_default, install_fake, live_typo_dk, text
):
    fake = install_fake([])
    data = _post(client, text, "bare-generic-0001")
    assert data.get("code") != "medicine_lookup_did_you_mean", f"{text!r} → {data.get('reply')!r}"
    assert "혹시" not in str(data.get("reply") or "")
    assert "suggestions" not in data
    assert fake.messages.calls == []


def test_should_try_bare_typo_suggestion_guards():
    """대화 표현·일반 안내어는 질문 표현 없는 오타 제안 대상에서 빼고, 약 이름 오타는 포함한다."""
    for text, expected in (
        ("라마실", True),
        ("카마그라", True),
        ("해모캔디", True),
        ("테라프루", True),
        ("성인", False),
        ("좋아요", False),
        ("배고파요", False),
    ):
        parsed = medicine_lookup.parse_medicine_query(text)
        assert parsed is not None, text
        assert medicine_lookup._should_try_bare_typo_suggestion(parsed) is expected, text


def test_question_word_typo_still_not_found_when_no_similar_candidate(
    client, ai_off_default, install_fake, live_typo_dk
):
    """기존 동작 유지 — 질문 표현이 있고 비슷한 약이 없으면 '해당 약은 없습니다.'"""
    fake = install_fake([])
    data = _post(client, "크립토나이트 있나요?", "bare-notfound-0001")
    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == "해당 약은 저희 약국에 없습니다."
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
