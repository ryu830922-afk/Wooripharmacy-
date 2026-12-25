# -*- coding: utf-8 -*-
"""오타 유사 약명 제안(did_you_mean) + '네/아니요' 후속 응답.

연욱님 요청(2026-12-25):
- "테라프루 있나요?" (테라플루 오타) → "혹시 테라플루 말씀하시나요?"
- 이어서 "네/네네/맞아요" → "네! 테라플루는 전체메뉴보기 → {카테고리} 카테고리에서 확인하실 수 있어요." (AI 0원 · needs_staff=False)
- 이어서 "아니요" → "잠시만 기다려주세요. 직원을 연결하겠습니다." (needs_staff=True · unread +1 · 관리자 푸시 1회)
- 확인 후 다시 "네" → 기존 ack_only(무응답)로 복귀
- 완전히 없는 약("크립토나이트 있나요?" 등) → 기존 "해당 약은 저희 약국에 없습니다." 유지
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


@pytest.fixture()
def admin_pushes(monkeypatch):
    """사장님 기기 푸시(_push_admin) 호출 기록."""
    calls: list[tuple] = []

    def _fake_push_admin(*args, **kwargs):
        calls.append((args, kwargs))
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_admin", _fake_push_admin)
    return calls


class _TypoMenuDeliveryK:
    """테라플루·타이레놀·게보린이 판매 중인 가짜 배달K 메뉴."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.categories = [
            {"id": "75746", "name": "종합감기약/에키나포스(감기증상치료제)", "description": "", "is_hidden": False},
            {"id": "75742", "name": "진통해열/소염제", "description": "", "is_hidden": False},
        ]
        self.products = [
            {"id": "1", "name": "테라플루 데이타임 6개입 (박스손상 있음 구매시 참고해주세요!!)", "category_id": "75746", "is_display": True, "is_stock": False},
            {"id": "2", "name": "테라플루 나이트타임 6개입", "category_id": "75746", "is_display": True, "is_stock": False},
            {"id": "3", "name": "타이레놀 500mg(진통해열제)", "category_id": "75742", "is_display": True, "is_stock": False},
            {"id": "4", "name": "게보린정(두통,생리통,치통효과)", "category_id": "75742", "is_display": True, "is_stock": False},
            # 판매중지 상품 → 오타 제안 후보에서 제외되어야 한다
            {"id": "5", "name": "테라플루 데이타임 1박스", "category_id": "75746", "is_display": False, "is_stock": False},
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
            if q and q in product["name"].lower():
                item = dict(product)
                item["status"] = "판매중"
                item["in_stock"] = True
                item["is_sold_out"] = False
                item["category_name"] = self._category_name(product["category_id"])
                items.append(item)
        return {"items": items[:limit]}

    def get_product_detail(self, product_id):
        self._record("get_product_detail", product_id)
        return {"description": ""}

    def get_menu_description(self, product_id):
        return ""


@pytest.fixture()
def typo_dk(monkeypatch):
    dk = _TypoMenuDeliveryK()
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
# 1) 자모 유사도 · 문구 단위 테스트
# ---------------------------------------------------------------------------

def test_jamo_similarity_catches_common_korean_typos():
    assert medicine_lookup._jamo_similarity("테라프루", "테라플루") >= 0.9
    assert medicine_lookup._jamo_similarity("타이래놀", "타이레놀") >= 0.85
    assert medicine_lookup._jamo_similarity("개보린", "게보린") >= 0.85
    assert medicine_lookup._jamo_similarity("후시된", "후시딘") >= 0.85
    assert medicine_lookup._jamo_similarity("크립토나이트", "테라플루") < 0.5


def test_build_typo_confirmed_reply_picks_korean_particle():
    assert medicine_lookup.build_typo_confirmed_reply(
        {"product_name": "테라플루", "category_name": "종합감기약/에키나포스(감기증상치료제)"}
    ) == "네! 테라플루는 전체메뉴보기 → 종합감기약/에키나포스(감기증상치료제) 카테고리에서 확인하실 수 있어요."
    assert medicine_lookup.build_typo_confirmed_reply(
        {"product_name": "타이레놀", "category_name": "진통해열/소염제"}
    ) == "네! 타이레놀은 전체메뉴보기 → 진통해열/소염제 카테고리에서 확인하실 수 있어요."
    assert medicine_lookup.build_typo_confirmed_reply(
        {"product_name": "타이레놀", "category_name": ""}
    ) == "네! 전체메뉴보기에서 타이레놀을 확인하실 수 있어요."
    assert medicine_lookup.TYPO_REJECTED_MESSAGE == "잠시만 기다려주세요. 직원을 연결하겠습니다."


def test_suggestion_followup_yes_no_classifier():
    for text in ("네", "네네", "넵", "예", "응", "맞아요", "네 맞아요", "맞습니다", "그거예요", "그거요", "ㅇㅇ", "ok", "yes", "네!"):
        assert ai_chat.is_suggestion_confirm_message(text) is True, text
    for text in ("아니요", "아니오", "아뇨", "아닙니다", "아니에요", "아니", "아닌데요", "다른약", "다른거", "no", "아니요!"):
        assert ai_chat.is_suggestion_reject_message(text) is True, text
    # 새 질문·섞인 문장은 긍정/부정으로 보지 않는다
    for text in ("타이레놀", "네 타이레놀 있나요?", "아니요 그런데 배송 언제 와요?", "감사합니다"):
        assert ai_chat.is_suggestion_confirm_message(text) is False, text
        assert ai_chat.is_suggestion_reject_message(text) is False, text


# ---------------------------------------------------------------------------
# 2) 오타 유사 약명 제안 — AI 0원 · needs_staff=False
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected_reply, expected_name, expected_category",
    [
        ("테라프루 있나요?", "혹시 테라플루 말씀하시나요?", "테라플루", "종합감기약/에키나포스(감기증상치료제)"),
        ("안녕하세요 테라프루 있나요?", "혹시 테라플루 말씀하시나요?", "테라플루", "종합감기약/에키나포스(감기증상치료제)"),
        ("테라프루 있어요?", "혹시 테라플루 말씀하시나요?", "테라플루", "종합감기약/에키나포스(감기증상치료제)"),
        ("타이래놀 있어요?", "혹시 타이레놀 말씀하시나요?", "타이레놀", "진통해열/소염제"),
        ("타일레놀 있나요?", "혹시 타이레놀 말씀하시나요?", "타이레놀", "진통해열/소염제"),
        ("개보린 있어요?", "혹시 게보린 말씀하시나요?", "게보린", "진통해열/소염제"),
    ],
)
def test_off_typo_query_suggests_similar_medicine(
    client, ai_off_default, install_fake, typo_dk, text, expected_reply, expected_name, expected_category
):
    fake = install_fake([])
    sid = "typo-suggest-0001"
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

    # 대화 기록에 '혹시 ... 말씀하시나요?' + 제안 메타가 저장돼 후속 '네/아니요'를 판단할 수 있다
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert msgs[-1]["role"] == "assistant" and msgs[-1]["text"] == expected_reply
    assert msgs[-1]["suggestion"]["product_name"] == expected_name
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


@pytest.mark.parametrize(
    "text",
    ["크립토나이트 있나요?", "아무거나 있나요?", "없는약12345 있나요?", "졸피뎀 있나요?", "없는신약정"],
)
def test_off_unrelated_unknown_medicine_keeps_not_found_message(client, ai_off_default, install_fake, typo_dk, text):
    fake = install_fake([])
    data = _post(client, text, "typo-unknown-0001")
    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == "해당 약은 저희 약국에 없습니다."
    assert data["needs_staff"] is False
    assert "suggestions" not in data
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# 3) 후속 '네/맞아요' → 카테고리 안내 (AI 0원 · 푸시 0회) · 다음 '네'는 ack_only 복귀
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("confirm", ["네", "네네", "맞아요", "네 맞아요", "그거예요", "ㅇㅇ", "ok", "yes"])
def test_typo_suggestion_confirm_guides_category_and_consumes_context(
    client, ai_off_default, install_fake, typo_dk, admin_pushes, confirm
):
    fake = install_fake([])
    sid = "typo-confirm-0001"
    first = _post(client, "테라프루 있나요?", sid)
    assert first["code"] == "medicine_lookup_did_you_mean"
    pushes_before = len(admin_pushes)
    unread_before = int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0)

    data = _post(client, confirm, sid)
    assert data["ok"] is True
    assert data["code"] == "medicine_typo_confirmed"
    assert data["reply"] == "네! 테라플루는 전체메뉴보기 → 종합감기약/에키나포스(감기증상치료제) 카테고리에서 확인하실 수 있어요."
    assert data["categories"] == ["종합감기약/에키나포스(감기증상치료제)"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert int(session["unread_by_staff"] or 0) == unread_before

    # 확인 후에는 제안 컨텍스트가 소비돼 다음 '네'는 기존 ack_only(무응답)로 돌아간다
    again = _post(client, "네", sid)
    assert again["code"] == "ack_only"
    assert again["reply"] == ""
    assert again.get("no_reply") is True
    assert again["needs_staff"] is False
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before


def test_typo_suggestion_followup_new_question_uses_normal_lookup(
    client, ai_off_default, install_fake, typo_dk
):
    fake = install_fake([])
    sid = "typo-newq-0001"
    assert _post(client, "테라프루 있나요?", sid)["code"] == "medicine_lookup_did_you_mean"
    data = _post(client, "타이레놀 있나요?", sid)
    assert data["code"] == "medicine_lookup_found"
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# 4) 후속 '아니요/아뇨/다른약' → 직원 연결 (needs_staff=True · unread +1 · 관리자 푸시 1회)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("reject", ["아니요", "아뇨", "아니", "아닙니다", "다른약", "no"])
def test_typo_suggestion_reject_connects_staff(
    client, ai_off_default, install_fake, typo_dk, admin_pushes, reject
):
    fake = install_fake([])
    sid = "typo-reject-0001"
    first = _post(client, "테라프루 있나요?", sid)
    assert first["code"] == "medicine_lookup_did_you_mean"
    unread_before = int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0)
    pushes_before = len(admin_pushes)

    data = _post(client, reject, sid)
    assert data["ok"] is True
    assert data["code"] == "medicine_typo_rejected"
    assert data["reply"] == "잠시만 기다려주세요. 직원을 연결하겠습니다."
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) == unread_before + 1
    assert len(admin_pushes) == pushes_before + 1

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert msgs[-2]["role"] == "user" and msgs[-2]["text"] == reject
    assert msgs[-2]["needs_staff"] is True
    assert msgs[-1]["role"] == "assistant" and msgs[-1]["text"] == "잠시만 기다려주세요. 직원을 연결하겠습니다."
