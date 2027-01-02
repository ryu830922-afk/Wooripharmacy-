# -*- coding: utf-8 -*-
"""배달K 실시간 메뉴 기준 약 이름 조회 (AI 자동 답변 OFF · Claude API 미호출).

검증 항목
- OFF 상태에서 "타이레놀" / "타이레놀 있나요?" → Claude 0회, 배달K 실제 카테고리 안내, needs_staff=False
- 복수 카테고리 매칭 → 모든 카테고리 안내 (관련도 순)
- OFF 상태에서 "졸피뎀 있나요?" / "없는신약정" → Claude 0회, "해당 약은 저희 약국에 없습니다.", needs_staff=False
- OFF 상태에서 일반 문의(입금·도착·인사·카드·증상 등) → 미보유 오탐 없이 기존 staff_reply_off(needs_staff=True)
- OFF 상태에서 사진 첨부 → 기존 staff_reply_off
- OFF 상태에서 빠른질문 → 기존 빠른질문 정상 응답(AI)
- staff_takeover=True → 기존처럼 직원 직접 답변 우선
- AI 자동 답변 ON → 기존 AI 전체 상담 경로 유지 (약 이름 조회 미호출)
"""

from __future__ import annotations

import base64
import copy
import re
from types import SimpleNamespace

import pytest

import ai_chat
import medicine_lookup
import server
import shop_policy


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


@pytest.fixture()
def logged_in(client):
    return login(client)


# ---------------------------------------------------------------------------
# 가짜 Anthropic SDK — 호출되면 AssertionError (OFF·약 이름 조회에서는 0회여야 한다)
# ---------------------------------------------------------------------------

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


def _post(client, text: str, sid: str | None = None, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}]}
    if sid:
        payload["session_id"] = sid
    payload.update(extra)
    resp = client.post("/api/chat", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


SINGLE_CATEGORY_REPLY = "전체메뉴에 카테고리 진통해열/소염제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
# stub_dk 의 '타이레놀' 검색 결과: 한 카테고리(진통해열/소염제) 안에 상품 3개
#   - 타이레놀 500mg(진통해열제) → 타이레놀 500mg
#   - 타이레놀 160mg 어린이 → 타이레놀 160mg 어린이
#   - 타이레놀 이알 650mg(진통해열제) 박스 손상있음 ... → 타이레놀 이알
TYLENOL_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
    "• 진통해열/소염제: 타이레놀 500mg, 타이레놀 160mg 어린이, 타이레놀 이알"
)
# 실제 배달K '타이레놀' 검색 결과 기준 복수 카테고리 출력 예시
TYLENOL_MULTI_CATEGORY_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
    "• 진통해열/소염제: 타이레놀 500mg, 타이레놀 우먼스, 타이레놀 이알\n"
    "• 종합감기약/에키나포스(감기증상치료제): 타이레놀 콜드 에스정"
)
# 이부프로펜 계열 동의어 조회 출력 예시 (가짜 배달K 검색 결과 기준)
IBUPROFEN_FAMILY_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 이부프로펜 계열 약 및 가격 확인 가능합니다.\n"
    "• 진통해열/소염제: 탁센레이디연질캡슐, 탁센 400 이부프로펜, 이지엔 6 이브, 이지엔 6 애니, 탁센 이지연질캡슐\n"
    "• 어린이 일반의약품/어린이 제품: 챔프 이부프로펜, 콜대원키즈이부펜시럽, 누로펜 시럽 100MG/5ML 60ml"
)


# ---------------------------------------------------------------------------
# ① OFF — 배달K 에 있는 약 이름 → 카테고리 위치 안내 (Claude 0회 · needs_staff=False)
# ---------------------------------------------------------------------------

def test_off_bare_tylenol_guides_deliveryk_category(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])  # 호출되면 AssertionError
    sid = "med-lookup-0001"
    data = _post(client, "타이레놀", sid)

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == TYLENOL_REPLY
    assert data["categories"] == ["진통해열/소염제"]
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is True
    assert data["needs_staff"] is False
    assert data["staff_takeover"] is False
    assert data["skip_ai_reply"] is False
    assert data["ai_auto_reply_enabled"] is False
    assert data["quick_reply"] is False
    assert isinstance(data["user_message_id"], int) and isinstance(data["assistant_message_id"], int)

    # Claude API 0회 · 배달K 실시간 메뉴 검색 사용 (검색어는 '타이레놀'로 정제)
    assert fake.messages.calls == []
    search_calls = [c for c in stub_dk.calls if c[0] == "search_products"]
    assert search_calls and search_calls[0][1][0] == "타이레놀"

    # 세션: needs_staff=False → 직원이 굳이 다시 답하지 않아도 된다
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "타이레놀"),
        ("assistant", TYLENOL_REPLY),
    ]
    assert all(m["needs_staff"] is False for m in msgs)

    # /admin 직원 답변 대기 목록에 올라가지 않는다
    login(client)
    chats = client.get("/api/admin/chats").json()
    assert chats["counts"]["needs_staff"] == 0
    assert all(s["session_id"] != sid for s in chats["sessions"] if s["needs_staff"])


def test_off_tylenol_question_gets_same_guidance(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    data = _post(client, "타이레놀 있나요?", "med-lookup-0002")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == TYLENOL_REPLY
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    search_calls = [c for c in stub_dk.calls if c[0] == "search_products"]
    # 질문 어미를 떼고 '타이레놀' 로 검색한다
    assert search_calls and search_calls[0][1][0] == "타이레놀"
    assert "?" not in search_calls[0][1][0]


@pytest.mark.parametrize(
    "text",
    [
        "타이레놀 있어요",
        "타이레놀 있을까요",
        "타이레놀 파나요?",
        "타이레놀 취급하나요",
        "혹시 저희 약국에 타이레놀이 있나요?",
        "타이레놀 가격 알려주세요",
        "타이레놀정",
    ],
)
def test_off_tylenol_variants_all_find_same_category(client, ai_off_default, install_fake, stub_dk, text):
    fake = install_fake([])
    data = _post(client, text, "med-lookup-var")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == TYLENOL_REPLY
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_off_greeting_prefixed_tylenol_question_guides_category(client, ai_off_default, install_fake, stub_dk):
    """'안녕하세요 타이레놀 있나요?'처럼 앞에 인사말이 붙어도 약 이름 질문으로 인식해 카테고리 안내."""
    fake = install_fake([])
    sid = "med-lookup-greet-0001"
    data = _post(client, "안녕하세요 타이레놀 있나요?", sid)

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == TYLENOL_REPLY
    assert data["categories"] == ["진통해열/소염제"]
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is True
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    search_calls = [c for c in stub_dk.calls if c[0] == "search_products"]
    assert search_calls and search_calls[0][1][0] == "타이레놀"
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


@pytest.mark.parametrize(
    "text, expected_category",
    [
        ("안녕하세요, 탁센 있나요?", "진통해열/소염제"),
        ("혹시 게보린 있어요?", "진통해열/소염제"),
        ("저기요 타이레놀 500mg 파나요?", "진통해열/소염제"),
        ("사장님 타이레놀 있어요?", "진통해열/소염제"),
        ("약사님 타이레놀 있나요", "진통해열/소염제"),
    ],
)
def test_off_greeting_prefixed_variants_find_category(
    client, ai_off_default, install_fake, stub_dk, text, expected_category
):
    fake = install_fake([])
    data = _post(client, text, "med-lookup-greet-var")
    assert data["code"] == "medicine_lookup_found"
    assert expected_category in data["categories"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


class _MultiCategoryDeliveryK:
    """실제 배달K 처럼 '타이레놀' 이 여러 카테고리에 걸쳐 있는 검색 결과를 돌려주는 스텁."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        return {
            "items": [
                {"id": "1", "name": "타이레놀 500mg(진통해열제)", "category_name": "진통해열/소염제", "status": "판매중"},
                {"id": "2", "name": "타이레놀 우먼스 1박스 10정", "category_name": "진통해열/소염제", "status": "판매중"},
                {"id": "3", "name": "타이레놀 콜드 에스정", "category_name": "종합감기약/에키나포스(감기증상치료제)", "status": "판매중"},
                {"id": "4", "name": "타이레놀 이알 650mg", "category_name": "진통해열/소염제", "status": "판매중"},
                # 검색어가 상품명에 없으면 관련 없는 카테고리로 오인하지 않는다
                {"id": "5", "name": "완전 다른 약", "category_name": "제산제/역류성식도염/소화제", "status": "판매중"},
            ]
        }


def test_off_multiple_categories_are_all_listed(client, ai_off_default, install_fake, monkeypatch):
    fake = install_fake([])
    dk = _MultiCategoryDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, "타이레놀 있나요?", "med-lookup-multi")

    assert data["code"] == "medicine_lookup_found"
    assert data["categories"] == ["진통해열/소염제", "종합감기약/에키나포스(감기증상치료제)"]
    assert data["reply"] == TYLENOL_MULTI_CATEGORY_REPLY
    # 상품명에 검색어가 없는 상품의 카테고리(제산제...)는 안내하지 않는다
    assert "제산제" not in data["reply"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


class _SingleProductDeliveryK:
    """한 카테고리에 상품이 1개만 있는 검색 결과 스텁 — 기존처럼 짧은 한 줄 안내를 유지한다."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        return {
            "items": [
                {"id": "1", "name": "타이레놀 우먼스 1박스 10정(생리전증후군완화 및 진통제)", "category_name": "진통해열/소염제", "status": "판매중"},
            ]
        }


def test_off_single_category_single_product_keeps_concise_reply(client, ai_off_default, install_fake, monkeypatch):
    fake = install_fake([])
    monkeypatch.setattr(server, "client", _SingleProductDeliveryK())
    data = _post(client, "타이레놀 우먼스 있나요?", "med-lookup-single-product")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == SINGLE_CATEGORY_REPLY
    assert data["categories"] == ["진통해열/소염제"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_off_lookup_without_session_returns_reply_only(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    data = _post(client, "타이레놀 있나요?")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == TYLENOL_REPLY
    assert data["session_id"] is None
    assert data["user_message_id"] is None and data["assistant_message_id"] is None
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_off_medicine_lookup_still_answers_when_session_is_waiting(client, ai_off_default, install_fake, stub_dk):
    """직원 직접 답변(staff_takeover)이 아닌 단순 대기(needs_staff=True) 상태에서도 약 이름은 바로 안내한다."""
    fake = install_fake([])
    sid = "med-lookup-waiting"
    first = _post(client, "두통약 추천해줘", sid)
    assert first["code"] == "staff_reply_off"
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True

    second = _post(client, "타이레놀 있나요?", sid)
    assert second["code"] == "medicine_lookup_found"
    assert second["reply"] == TYLENOL_REPLY
    assert second["needs_staff"] is False
    assert fake.messages.calls == []
    # 먼저 접수된 직원 대기 문의는 그대로 남는다 (임의로 해제하지 않는다)
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


# ---------------------------------------------------------------------------
# ② OFF — 배달K 에 없는 약 → "해당 약은 저희 약국에 없습니다." (Claude 0회 · needs_staff=False)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["졸피뎀 있나요?", "없는신약정"])
def test_off_unavailable_medicine_returns_not_found_message(client, ai_off_default, install_fake, stub_dk, text):
    fake = install_fake([])
    sid = "med-lookup-none"
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == "해당 약은 저희 약국에 없습니다."
    assert data["categories"] == []
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is False
    assert data["needs_staff"] is False
    assert data["skip_ai_reply"] is False
    assert isinstance(data["user_message_id"], int) and isinstance(data["assistant_message_id"], int)
    assert fake.messages.calls == []
    assert any(c[0] == "search_products" for c in stub_dk.calls)

    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", text),
        ("assistant", "해당 약은 저희 약국에 없습니다."),
    ]


def test_off_not_found_message_matches_user_wording():
    assert medicine_lookup.MEDICINE_NOT_FOUND_MESSAGE == "해당 약은 저희 약국에 없습니다."


# ---------------------------------------------------------------------------
# ③ OFF — 일반 문의·증상 설명은 미보유로 오인하지 않고 기존 직원 대기(staff_reply_off)
# ---------------------------------------------------------------------------

GENERAL_INQUIRIES = [
    # '안녕하세요' 같은 순수 인사 메시지는 2026-12-25부터 안내 문구+[약국직원연결] 버튼(greeting)으로 처리한다
    # (tests/test_greeting_and_staff_connect.py 참고)
    "입금했어요",
    "언제 도착해요?",
    "언제 도착하나요",
    "계좌번호 알려주세요",
    "주문 취소해주세요",
    "주소 바꿀게요",
    "배달비 얼마예요",
    # 인사말이 앞에 붙은 일반 문의도 약 이름으로 오인하지 않고 기존 직원 대기로 간다
    # ('안녕하세요 영업시간 언제예요?' 는 2027-01-02부터 동적 영업시간 자동 답변 → tests/test_store_hours_auto_reply.py)
    "안녕하세요 배송 언제 와요?",
    "안녕하세요 주문 취소할래요",
    # '감사합니다' 같은 순수 짧은 확인·감사 메시지는 2026-12-25부터 무응답(ack_only) 처리한다
    # (tests/test_ack_only_no_reply.py 참고)
    "카드 되나요?",
    "주차 되나요",
    "포장 되나요",
    "영수증 되나요",
    "할인 되나요",
    "기침해요",
    "설사해요",
    "눈이 건조해요",
    "두통약 추천해줘",
]

# 2026-12-24 연욱님 요청: 약제품·증상 관련 질문이 아닌 자유 문의(배송·배달·입금·취소·인사 등)는
# 기존 전체메뉴보기 안내 대신 '잠시만 기다려주세요. 약국 직원이 답변드리겠습니다.'로 안내한다.
MEDICINE_OR_SYMPTOM_IN_GENERAL = {
    "기침해요",
    "설사해요",
    "눈이 건조해요",
    "두통약 추천해줘",
}


# '감기약 있어요'·'수면제 있나요'는 2026-12-23부터 배달K 실시간 카테고리명 매칭으로 안내한다(아래 ⑪ 참고)


# 조제약·제조약 문의는 2026-12-23부터 직원 대기 대신 카테고리 안내를 먼저 응답한다 (아래 ⑩ 참고)
COMPOUNDED_INQUIRIES = [
    "조제약",
    "제조약",
    "조제약 있나요?",
    "조제약 원해요",
    "조제약 주문",
    "조제약 주문하고 싶어요",
    "제조약 있나요?",
    "제조약 원해요",
]


@pytest.mark.parametrize("text", GENERAL_INQUIRIES)
def test_off_general_inquiry_goes_to_staff_not_not_found(client, ai_off_default, install_fake, stub_dk, text):
    fake = install_fake([])
    sid = "med-staff-" + str(abs(hash(text)) % 100000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "staff_reply_off", f"{text!r} 가 직원 대기 대신 {data.get('code')} 로 처리됨"
    if text in MEDICINE_OR_SYMPTOM_IN_GENERAL:
        assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
        assert "전체메뉴보기" in data["reply"]
    else:
        assert data["reply"] == ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
        assert data["reply"] == "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다."
        assert "전체메뉴보기" not in data["reply"]
    assert data["needs_staff"] is True
    assert "medicine_lookup" not in data
    assert fake.messages.calls == []
    # 약 이름 조회 대상이 아니므로 배달K 검색도 하지 않는다
    assert stub_dk.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


def test_off_photo_with_medicine_name_still_goes_to_staff(client, ai_off_default, install_fake, stub_dk):
    """사진이 첨부된 메시지는 약 이름이 있어도 약 이름 조회를 하지 않고 기존 staff_reply_off."""
    fake = install_fake([])
    image_b64 = base64.b64encode(b"\xff\xd8\xff\xe0fakejpegdata").decode("ascii")
    sid = "med-photo-0001"
    data = _post(
        client,
        "타이레놀 있나요?",
        sid,
        image_base64=image_b64,
        image_media_type="image/jpeg",
    )
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert data["needs_staff"] is True
    assert data["quick_reply"] is False
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


# ---------------------------------------------------------------------------
# ④ 기존 기능 보존 — 빠른질문 · staff_takeover · AI 자동 답변 ON · 배달K 오류 폴백
# ---------------------------------------------------------------------------

def test_off_quick_reply_business_hours_uses_dynamic_store_hours_reply(client, ai_off_default, install_fake, stub_dk):
    """'영업 및 배달시간' 빠른질문 — 2027-01-02부터 AI 대신 동적 영업시간 자동 답변(영업 중이라면 영업·배달 가능 문구)."""
    fake = install_fake([
        _FakeResponse([_TextBlock("영업시간은 월~토 08:00~22:00, 일요일 정기휴무입니다.")])
    ])
    data = _post(client, "영업 및 배달시간", "med-quick-0001", source="quick_reply")
    assert data["ok"] is True
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "open"
    assert data["quick_reply"] is True
    assert data["ai_auto_reply_enabled"] is False
    assert data["needs_staff"] is False
    assert "08:00~22:00" in data["reply"] and "08:00~21:40" in data["reply"]
    assert data["reply"] == shop_policy.STORE_HOURS_REPLY_OPEN
    # AI 를 부르지 않고 빠른질문은 약 이름 조회도 거치지 않는다
    assert fake.messages.calls == []
    assert stub_dk.calls == []


def test_staff_takeover_still_wins_over_medicine_lookup(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([])
    sid = "med-takeover-0001"
    server.chat_session_store.ensure_session(sid)
    server.chat_session_store.set_staff_takeover(sid, True)
    data = _post(client, "타이레놀 있나요?", sid)
    assert data["code"] == "staff_takeover"
    assert data["reply"] == ""
    assert data["staff_takeover"] is True
    assert data["skip_ai_reply"] is True
    # 2026-12-24 — 직원이 직접 답변하는 중에도 손님 새 메시지는 직원 알림(🔔) 대상으로 다시 올라간다
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "타이레놀 있나요?")]
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True and session["needs_staff"] is True and session["unread_by_staff"] == 1


def test_switch_on_free_text_uses_ai_not_medicine_lookup(client, ai_off_default, install_fake, stub_dk, logged_in):
    client.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": True})
    fake = install_fake([_FakeResponse([_TextBlock("타이레놀 500mg은 15,000동이고 재고가 있어요.")])])
    data = _post(client, "타이레놀 있나요?", "med-on-0001")
    assert data["ok"] is True
    assert data["code"] == "ok"
    assert data["ai_auto_reply_enabled"] is True
    assert data["quick_reply"] is False
    assert "타이레놀 500mg" in data["reply"]
    assert len(fake.messages.calls) == 1
    # ON 상태에서는 약 이름 조회(배달K 직접 검색)를 끼워 넣지 않는다
    assert stub_dk.calls == []


def test_off_deliveryk_error_falls_back_to_staff_reply(client, ai_off_default, install_fake, stub_dk):
    """배달K 조회가 실패해도 채팅은 끊기지 않고 기존 직원 답변 대기로 넘어간다."""
    fake = install_fake([])
    stub_dk.fail = True
    sid = "med-dk-fail-0001"
    data = _post(client, "타이레놀 있나요?", sid)
    assert data["ok"] is True
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


# ---------------------------------------------------------------------------
# ⑤ 단위 테스트 — 검색어 정제 · 문구 · 대상 판별
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("타이레놀", "타이레놀"),
        ("타이레놀 있나요?", "타이레놀"),
        ("타이레놀 있어요", "타이레놀"),
        ("타이레놀 있을까요", "타이레놀"),
        ("타이레놀 있습니까", "타이레놀"),
        ("타이레놀 파나요?", "타이레놀"),
        ("타이레놀 팔아요", "타이레놀"),
        ("타이레놀 취급하나요", "타이레놀"),
        ("타이레놀 구할 수 있나요", "타이레놀"),
        ("타이레놀 얼마예요", "타이레놀"),
        ("타이레놀 가격 알려주세요", "타이레놀"),
        ("타이레놀 찾아요", "타이레놀"),
        ("타이레놀 재고", "타이레놀"),
        ("혹시 저희 약국에 타이레놀이 있나요?", "타이레놀"),
        ("타이레놀 우먼스", "타이레놀 우먼스"),
        ("타이레놀 500mg", "타이레놀 500mg"),
        # 앞에 붙은 인사말·호출어는 떼고 약 이름만 남긴다
        ("안녕하세요 타이레놀 있나요?", "타이레놀"),
        ("안녕하세요, 탁센 있나요?", "탁센"),
        ("혹시 게보린 있어요?", "게보린"),
        ("저기요 타이레놀 500mg 파나요?", "타이레놀 500mg"),
        ("안녕하세여 타이레놀 있나요?", "타이레놀"),
        ("안녕하십니까 타이레놀 있나요?", "타이레놀"),
        ("안녕 타이레놀 있어요", "타이레놀"),
        ("하이 타이레놀 있나요?", "타이레놀"),
        ("헬로 타이레놀 있나요?", "타이레놀"),
        ("hi 타이레놀 있나요?", "타이레놀"),
        ("hello 타이레놀 있나요?", "타이레놀"),
        ("네 타이레놀 있나요?", "타이레놀"),
        ("죄송하지만 타이레놀 있나요?", "타이레놀"),
        ("실례지만 탁센 있나요?", "탁센"),
        ("실례합니다 타이레놀 있나요", "타이레놀"),
        ("사장님 타이레놀 있어요?", "타이레놀"),
        ("약사님 타이레놀 있나요", "타이레놀"),
        ("선생님 타이레놀 있어요", "타이레놀"),
        ("문의드립니다 타이레놀 있나요?", "타이레놀"),
        ("안녕하세요, 혹시 타이레놀 있나요?", "타이레놀"),
    ],
)
def test_parse_medicine_query_cleans_question_words(text, expected):
    parsed = medicine_lookup.parse_medicine_query(text)
    assert parsed is not None
    assert parsed["query"] == expected


@pytest.mark.parametrize(
    "text",
    GENERAL_INQUIRIES
    + [
        "약국 직원상담",
        "영업 및 배달시간",
        "진통해열/소염제 있어요?",
        "두통에 좋은 약 뭐 있어요?",
        "어린이 타이레놀 있나요?",
        "인공눈물 있나요",
        "진통제 있어요",
        "조제약 원해요",
        "네",
        "",
        # 인사말이 앞에 붙어도 일반 문의·순수 인사는 약 이름으로 오인하지 않는다
        "안녕하세요 배송 언제 와요?",
        "안녕하세요 영업시간 언제예요?",
        "안녕하세요 주문 취소할래요",
        "혹시 배달비 얼마예요?",
        "안녕하세요",
        "안녕하세요!",
        "안녕하세여",
        "안녕하세요 사장님",
        "안녕하세요 약사님",
        # 인사말 뒤에 약 이름이 아닌 증상·일반 명사가 오면 여전히 제외
        "안녕하세요 두통이 심해요",
        "안녕하세요 기침나요",
        "안녕하세요 감기약 있나요?",
    ],
)
def test_parse_medicine_query_excludes_general_inquiries(text):
    assert medicine_lookup.parse_medicine_query(text) is None


def test_build_found_reply_single_and_multi():
    # 1개 카테고리 + 상품 정보 없음 → 기존 한 줄 안내 (하위 호환)
    assert medicine_lookup.build_found_reply(["진통해열/소염제"]) == (
        "전체메뉴에 카테고리 진통해열/소염제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )
    assert medicine_lookup.build_found_reply(["진통해열/소염제", "종합감기약/에키나포스(감기증상치료제)"]) == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
        "• 진통해열/소염제\n"
        "• 종합감기약/에키나포스(감기증상치료제)"
    )
    # 2개 이상 상품이면 카테고리 옆에 약 이름을 함께 보여준다
    assert medicine_lookup.build_found_reply([
        {"category": "진통해열/소염제", "products": ["타이레놀 500mg", "타이레놀 우먼스"]},
        {"category": "종합감기약/에키나포스(감기증상치료제)", "products": ["타이레놀 콜드 에스정"]},
    ]) == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
        "• 진통해열/소염제: 타이레놀 500mg, 타이레놀 우먼스\n"
        "• 종합감기약/에키나포스(감기증상치료제): 타이레놀 콜드 에스정"
    )
    # 1개 카테고리 + 1개 상품 → 기존처럼 짧은 한 줄
    assert medicine_lookup.build_found_reply([
        {"category": "진통해열/소염제", "products": ["타이레놀 우먼스"]},
    ]) == SINGLE_CATEGORY_REPLY


@pytest.mark.parametrize(
    "raw, query_tokens, expected",
    [
        ("타이레놀 500mg(진통해열제)", ["타이레놀"], "타이레놀 500mg"),
        ("타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!", ["타이레놀"], "타이레놀 이알"),
        ("타이레놀 우먼스 1박스 10정(생리전증후군완화 및 진통제)", ["타이레놀"], "타이레놀 우먼스"),
        ("타이레놀 콜드 에스정", ["타이레놀"], "타이레놀 콜드 에스정"),
        ("탁센 400 이부프로펜(진통해열소염제)", ["이부프로펜"], "탁센 400 이부프로펜"),
        ("탁센레이디연질캡슐(생리통효과) (유통기한 2027-06-18)", ["이부펜"], "탁센레이디연질캡슐"),
        ("이지엔 6 이브 1박스 10캡슐 (생리통효과)", ["이부프로펜"], "이지엔 6 이브"),
        ("누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml (유통기한 2029-05-09)", ["이부프로펜"], "누로펜 시럽 100MG/5ML 60ml"),
        ("콜대원키즈이부펜시럽 (5ml/포 x 10)(진통해열소염제)", ["이부펜"], "콜대원키즈이부펜시럽"),
        ("챔프 이부프로펜 1박스 10포(진통해열소염제)", ["이부프로펜"], "챔프 이부프로펜"),
    ],
)
def test_clean_display_name(raw, query_tokens, expected):
    assert medicine_lookup._clean_display_name(raw, query_tokens) == expected


class _IbuprofenFamilyDeliveryK:
    """실제 배달K 처럼 이부프로펜 계열 상품과 다른 성분(덱시부프로펜·나프록센 등) 상품이 섞여 나오는 스텁."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.items = [
            {"id": "1", "name": "챔프 이부프로펜 1박스 10포(진통해열소염제)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            {"id": "2", "name": "콜대원키즈이부펜시럽 (5ml/포 x 10)(진통해열소염제)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            {"id": "3", "name": "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml (유통기한 2029-05-09)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            {"id": "4", "name": "탁센레이디연질캡슐(생리통효과) (유통기한 2027-06-18)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "5", "name": "탁센 400 이부프로펜(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "6", "name": "이지엔 6 이브 1박스 10캡슐 (생리통효과)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "7", "name": "이지엔 6 애니(진통해열소염제) (유통기한 2027-10-09)", "category_name": "진통해열/소염제", "status": "판매중"},
            # 이름에는 성분이 없고 배달K 상품설명에만 이부프로펜이 있는 상품 → 설명으로 확인해 포함
            {"id": "8", "name": "탁센 이지연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            # ↓ 다른 성분이라 제외되어야 하는 상품들
            {"id": "9", "name": "탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "10", "name": "탁센 덱시연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "11", "name": "이지엔 6 프로 1박스 10캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "12", "name": "맥시부 키즈 (6ml x 10포)(진통해열소염제)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            {"id": "13", "name": "캐롤비B 코프 한박스 10캡슐", "category_name": "기침,가래 목 감기약", "status": "판매중"},
            {"id": "14", "name": "케토톱 (케토프로펜 30mg) 7매", "category_name": "근육이완제/파스류", "status": "판매중"},
            {"id": "15", "name": "부스코판플러스 1박스 10정", "category_name": "설사 지사제/위경련 및 복통약", "status": "판매중"},
            # 숨김(판매중지) 상품은 노출하지 않는다
            {"id": "16", "name": "이부프로펜정 1박스 10정", "category_name": "진통해열/소염제", "status": "판매중지"},
        ]
        self.descriptions = {
            "8": "이부프로펜 200mg / 성인 1회 1캡슐",
            "10": "덱시부프로펜 300mg",
            "11": "덱시부프로펜 300mg / 성인 1회 1캡슐",
            "12": "덱시부프로펜 시럽",
            "13": "아세트아미노펜 180mg / 감기약",
        }

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        # 검색어와 상관없이 후보 전체를 돌려주는 스텁 (실제 필터·성분 판정은 medicine_lookup 이 한다)
        return {"items": [dict(item) for item in self.items]}

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for item in self.items:
            if str(item["id"]) == str(product_id):
                detail = dict(item)
                detail["description"] = self.descriptions.get(str(product_id), "")
                return detail
        return None


@pytest.mark.parametrize("text", ["이부펜", "부르펜 있나요?", "이부프로펜", "이부프로펜 계열 약", "부루펜 있어요"])
def test_off_ibuprofen_family_synonyms_list_only_ibuprofen_by_category(
    client, ai_off_default, install_fake, monkeypatch, text
):
    """'이부펜·부르펜·이부프로펜' 동의어 → 이부프로펜 계열로 묶어 카테고리별로 안내 (Claude 0회)."""
    fake = install_fake([])
    dk = _IbuprofenFamilyDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, text, "med-family-ibuprofen")

    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == IBUPROFEN_FAMILY_REPLY
    assert "이부프로펜 계열" in data["reply"]
    assert data["categories"] == ["진통해열/소염제", "어린이 일반의약품/어린이 제품"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []

    # 실제 이부프로펜 계열 상품은 포함
    for name in (
        "탁센레이디연질캡슐", "탁센 400 이부프로펜", "이지엔 6 이브", "이지엔 6 애니",
        "탁센 이지연질캡슐", "챔프 이부프로펜", "콜대원키즈이부펜시럽", "누로펜 시럽",
    ):
        assert name in data["reply"], name
    # 다른 성분(덱시부프로펜·나프록센 등)·숨김 상품은 제외
    for excluded in ("나프록센", "탁센 덱시", "이지엔 6 프로", "맥시부", "캐롤비", "케토톱", "부스코판", "이부프로펜정"):
        assert excluded not in data["reply"], excluded
    # 배달K 실시간 검색을 계열 검색어로 돌렸다
    queries = [call[1] for call in dk.calls if call[0] == "search_products"]
    assert "이부프로펜" in queries and "탁센" in queries and "이지엔" in queries
    # 이름에 성분이 없는 상품은 배달K 상세 설명까지 확인했다 (id 8)
    assert ("get_product_detail", "8") in dk.calls


def test_off_ibuprofen_family_returns_none_for_recommendation_question():
    """추천·부작용 같은 의도 질문은 계열 안내로 넘기지 않는다 (오탐 차단)."""
    assert medicine_lookup._parse_family_query("이부프로펜 부작용 있나요?") is None
    assert medicine_lookup._parse_family_query("이부프로펜 걱정돼요") is None
    assert medicine_lookup._parse_family_query("이부프로펜 계열 약") is not None


def test_off_ibuprofen_family_not_found(monkeypatch):
    class _NaproxenOnlyDeliveryK:
        def search_products(self, query, limit=10, *, with_description=True):
            return {"items": [
                {"id": "1", "name": "탁센 나프록센 1박스 10캡슐(진통소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
                {"id": "2", "name": "이지엔 6 프로 1박스 10캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            ]}

        def get_product_detail(self, product_id):
            return None

    dk = _NaproxenOnlyDeliveryK()
    # 질문 표현이 있으면 미보유 안내, 맨 단어만 있으면 직원 대기(None)
    result = medicine_lookup.lookup_medicine_message("부르펜 있나요?", dk)
    assert result is not None and result["found"] is False
    assert result["reply"] == "해당 약은 저희 약국에 없습니다."
    assert medicine_lookup.lookup_medicine_message("이부펜", dk) is None


class _ExplodingDeliveryK:
    def search_products(self, *args, **kwargs):  # noqa: D401
        raise AssertionError("약 이름 조회 대상이 아니면 배달K 를 조회하지 않아야 합니다.")


def test_lookup_returns_none_without_deliveryk_call_for_non_medicine_messages():
    dk = _ExplodingDeliveryK()
    for text in ("안녕하세요", "입금했어요", "기침이 심해요", "감기약 있어요", "카드 되나요?"):
        assert medicine_lookup.lookup_medicine_message(text, dk) is None


def test_lookup_tries_suffix_stripped_query_once():
    """'타이레놀정' → '타이레놀정' 검색 실패 시 제형 접미사를 뗀 '타이레놀' 로 한 번 더 찾는다."""

    class _DK:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def search_products(self, query, limit=10, *, with_description=True):
            self.queries.append(query)
            if query == "타이레놀":
                return {"items": [
                    {"id": "1", "name": "타이레놀 500mg(진통해열제)", "category_name": "진통해열/소염제"},
                ]}
            return {"items": []}

    dk = _DK()
    result = medicine_lookup.lookup_medicine_message("타이레놀정", dk)
    assert result is not None and result["found"] is True
    assert result["categories"] == ["진통해열/소염제"]
    assert dk.queries == ["타이레놀정", "타이레놀"]


# ---------------------------------------------------------------------------
# ⑥ 덱시부프로펜 계열 — 성인/어린이 구분 안내 (2026-12-23)
# ---------------------------------------------------------------------------

DEXIBUPROFEN_HEADER = "전체메뉴에 아래 카테고리 클릭하시면 덱시부프로펜 계열 약 및 가격 확인 가능합니다."
DEXIBUPROFEN_ADULT_LINE = "• 성인 (진통해열/소염제): 이지엔 6 프로, 탁센 덱시연질캡슐"
DEXIBUPROFEN_CHILD_LINE = "• 어린이 (어린이 일반의약품/어린이 제품): 맥시부 키즈"
DEXIBUPROFEN_FAMILY_REPLY = DEXIBUPROFEN_HEADER + "\n" + DEXIBUPROFEN_ADULT_LINE + "\n" + DEXIBUPROFEN_CHILD_LINE
DEXIBUPROFEN_ADULT_REPLY = DEXIBUPROFEN_HEADER + "\n" + DEXIBUPROFEN_ADULT_LINE
DEXIBUPROFEN_CHILD_REPLY = DEXIBUPROFEN_HEADER + "\n" + DEXIBUPROFEN_CHILD_LINE


class _DexibuprofenFamilyDeliveryK:
    """실제 배달K 처럼 덱시부프로펜 계열 상품과 다른 성분(이부프로펜·나프록센 등) 상품이 섞여 나오는 스텁.

    실제 배달K 등록 상품명·설명(2026-12-23 공개 API 확인) 기준:
    - 이지엔 6 프로: 덱시부프로펜 300mg (진통해열/소염제) — 성인
    - 탁센 덱시연질캡슐: 덱시부프로펜 300mg (진통해열/소염제) — 성인
    - 맥시부 키즈: 덱시부프로펜 시럽 (어린이 일반의약품/어린이 제품) — 어린이
    """

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.items = [
            {"id": "2147920", "name": "이지엔 6 프로 1박스 10캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147016", "name": "탁센 덱시연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2150618", "name": "맥시부 키즈 (6ml x 10포)(진통해열소염제)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            # ↓ 다른 성분이라 제외되어야 하는 상품들 (이부프로펜·나프록센)
            {"id": "2147928", "name": "이지엔 6 이브 1박스 10캡슐 (생리통효과)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147923", "name": "이지엔 6 애니(진통해열소염제) (유통기한 2027-10-09)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147915", "name": "탁센레이디연질캡슐(생리통효과) (유통기한 2027-06-18)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147907", "name": "탁센 400 이부프로펜(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "8", "name": "탁센 이지연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2154531", "name": "탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2267566", "name": "탁센 나프록센 1통 30캡슐 (진통소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            # 숨김(판매중지) 덱시부프로펜 상품은 노출하지 않는다
            {"id": "99", "name": "덱시부프로펜정 1박스 10정", "category_name": "진통해열/소염제", "status": "판매중지"},
        ]
        self.descriptions = {
            "2147920": "덱시부프로펜 300mg / 성인 : 1회 1캡슐, 1일 2~4회복용",
            "2147016": "덱시부프로펜 300mg",
            "2150618": "진통/해열/소염제 / 자세한 설명은 상품 뒷면을 참조하세요",
            "2147928": "이부프로펜 200mg / 생리통, 배란통, 생리전증후군 효과",
            "2147923": "이부프로펜 200mg / 성인 : 1회 1~3캡슐, 1일 3~4회 복용",
            "2147907": "",
            "8": "이부프로펜 200mg / 성인 1회 1캡슐",
        }

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        # 검색어와 상관없이 후보 전체를 돌려주는 스텁 (실제 필터·성분 판정은 medicine_lookup 이 한다)
        return {"items": [dict(item) for item in self.items]}

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for item in self.items:
            if str(item["id"]) == str(product_id):
                detail = dict(item)
                detail["description"] = self.descriptions.get(str(product_id), "")
                return detail
        return None


@pytest.mark.parametrize(
    "text",
    [
        "덱시부프로펜",
        "덱시부프펜 계열",
        "덱시부프로펜 있나요?",
        "덱시부펜",
        "덱시펜",
        "dexibuprofen",
        "이지엔 프로",
        "탁센덱시",
    ],
)
def test_off_dexibuprofen_family_lists_adult_and_child_by_category(
    client, ai_off_default, install_fake, monkeypatch, text
):
    """'덱시부프로펜·덱시부프펜 계열·맥시부·dexibuprofen' → 성인/어린이로 나눠 카테고리 안내 (Claude 0회)."""
    fake = install_fake([])
    dk = _DexibuprofenFamilyDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, text, "med-family-dexibuprofen")

    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == DEXIBUPROFEN_FAMILY_REPLY
    assert "덱시부프로펜 계열" in data["reply"]
    assert data["categories"] == ["진통해열/소염제", "어린이 일반의약품/어린이 제품"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert "이지엔 6 프로" in data["reply"] and "탁센 덱시연질캡슐" in data["reply"] and "맥시부 키즈" in data["reply"]
    # 다른 성분(이부프로펜·나프록센)·숨김 상품은 제외
    for excluded in ("이지엔 6 이브", "이지엔 6 애니", "탁센레이디", "탁센 400", "탁센 이지", "탁센 나프록센", "덱시부프로펜정"):
        assert excluded not in data["reply"], excluded
    # 배달K 실시간 검색을 계열 검색어로 돌렸다
    queries = [call[1] for call in dk.calls if call[0] == "search_products"]
    assert "이지엔" in queries and "탁센" in queries and "맥시부" in queries


@pytest.mark.parametrize("text", ["맥시부키즈", "어린이 덱시부프로펜", "어린이 덱시부프로펜 있나요?"])
def test_off_dexibuprofen_child_input_shows_child_only(client, ai_off_default, install_fake, monkeypatch, text):
    """어린이/키즈가 명시된 입력은 어린이 대상만 먼저 보여준다."""
    fake = install_fake([])
    monkeypatch.setattr(server, "client", _DexibuprofenFamilyDeliveryK())
    data = _post(client, text, "med-family-dex-child")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == DEXIBUPROFEN_CHILD_REPLY
    assert data["categories"] == ["어린이 일반의약품/어린이 제품"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


@pytest.mark.parametrize("text", ["성인 덱시부프로펜", "성인기준 덱시부프로펜"])
def test_off_dexibuprofen_adult_input_shows_adult_only(client, ai_off_default, install_fake, monkeypatch, text):
    """성인이 명시된 입력은 성인 대상만 먼저 보여준다."""
    fake = install_fake([])
    monkeypatch.setattr(server, "client", _DexibuprofenFamilyDeliveryK())
    data = _post(client, text, "med-family-dex-adult")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == DEXIBUPROFEN_ADULT_REPLY
    assert data["categories"] == ["진통해열/소염제"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# ⑦ 나프록센 계열 — 성인 탁센 나프록센만 안내 (다른 성분 탁센 제외, 2026-12-23)
# ---------------------------------------------------------------------------

NAPROXEN_FAMILY_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 나프록센 계열 약 및 가격 확인 가능합니다.\n"
    "• 성인 (진통해열/소염제): 탁센 나프록센"
)


class _NaproxenFamilyDeliveryK:
    """실제 배달K 처럼 탁센 나프록센 2개(1박스 10캡슐·1통 30캡슐)와 다른 성분 탁센이 섞여 나오는 스텁."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.items = [
            {"id": "2154531", "name": "탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2267566", "name": "탁센 나프록센 1통 30캡슐 (진통소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            # ↓ 다른 성분 탁센 — 나프록센 계열에서 제외되어야 한다
            {"id": "2147907", "name": "탁센 400 이부프로펜(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147915", "name": "탁센레이디연질캡슐(생리통효과) (유통기한 2027-06-18)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147016", "name": "탁센 덱시연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "8", "name": "탁센 이지연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            {"id": "2147920", "name": "이지엔 6 프로 1박스 10캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            # 숨김(판매중지) 상품은 노출하지 않는다
            {"id": "99", "name": "탁센 나프록센정 1박스 10정", "category_name": "진통해열/소염제", "status": "판매중지"},
        ]
        self.descriptions = {
            "2154531": "진통소염제\n성인: 나프록센으로서 1회 250~500mg 1일 2회(12시간마다) 경구투여하십시오",
            "2267566": "진통소염제\n성인: 나프록센으로서 1회 250~500mg 1일 2회(12시간마다) 경구투여하십시오",
            "2147016": "덱시부프로펜 300mg",
            "2147920": "덱시부프로펜 300mg / 성인 : 1회 1캡슐, 1일 2~4회복용",
            "8": "이부프로펜 200mg / 성인 1회 1캡슐",
        }

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        return {"items": [dict(item) for item in self.items]}

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for item in self.items:
            if str(item["id"]) == str(product_id):
                detail = dict(item)
                detail["description"] = self.descriptions.get(str(product_id), "")
                return detail
        return None


@pytest.mark.parametrize(
    "text",
    ["나프록센", "나프록센 계열", "나프록센 있나요?", "성인 나프록센", "탁센나프록센", "naproxen"],
)
def test_off_naproxen_family_lists_only_naproxen_products(client, ai_off_default, install_fake, monkeypatch, text):
    """'나프록센·탁센나프록센·naproxen' → 성인 (진통해열/소염제): 탁센 나프록센 (Claude 0회)."""
    fake = install_fake([])
    dk = _NaproxenFamilyDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, text, "med-family-naproxen")

    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == NAPROXEN_FAMILY_REPLY
    assert "나프록센 계열" in data["reply"]
    assert data["categories"] == ["진통해열/소염제"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    # 1박스 10캡슐·1통 30캡슐 두 상품 → 같은 이름 '탁센 나프록센'으로 정리해 한 번만 표시
    assert data["reply"].count("탁센 나프록센") == 1
    # 다른 성분 탁센(이부프로펜·덱시부프로펜·나프록센 아님)은 제외
    for excluded in ("탁센 400", "탁센레이디", "탁센 덱시", "탁센 이지", "이지엔 6 프로", "탁센 나프록센정"):
        assert excluded not in data["reply"], excluded
    queries = [call[1] for call in dk.calls if call[0] == "search_products"]
    assert "나프록센" in queries and "탁센" in queries


def test_detect_ingredient_family_priority_and_target_parsing():
    # 덱시부프로펜·나프록센이 이부프로펜보다 먼저 판별된다 (부분 문자열 겹침 방지)
    assert medicine_lookup._detect_ingredient_family("덱시부프로펜")["key"] == "dexibuprofen"
    assert medicine_lookup._detect_ingredient_family("덱시부프펜 계열")["key"] == "dexibuprofen"
    assert medicine_lookup._detect_ingredient_family("나프록센 계열")["key"] == "naproxen"
    assert medicine_lookup._detect_ingredient_family("이부프로펜")["key"] == "ibuprofen"
    # '어린이/성인' 대상 지정어
    assert medicine_lookup._parse_family_query("어린이 덱시부프로펜")["target"] == "child"
    assert medicine_lookup._parse_family_query("맥시부키즈")["target"] == "child"
    assert medicine_lookup._parse_family_query("성인 덱시부프로펜")["target"] == "adult"
    assert medicine_lookup._parse_family_query("나프록센 계열")["target"] is None
    # 추천·부작용 질문은 계열 안내로 넘기지 않는다 (오탐 차단)
    assert medicine_lookup._parse_family_query("나프록센 추천해줘") is None
    assert medicine_lookup._parse_family_query("덱시부프로펜 부작용 있나요?") is None


def test_off_naproxen_family_not_found(monkeypatch):
    class _NoNaproxenDeliveryK:
        def search_products(self, query, limit=10, *, with_description=True):
            return {"items": [
                {"id": "1", "name": "탁센 400 이부프로펜(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
                {"id": "2", "name": "탁센 덱시연질캡슐(진통해열소염제)", "category_name": "진통해열/소염제", "status": "판매중"},
            ]}

        def get_product_detail(self, product_id):
            return None

    dk = _NoNaproxenDeliveryK()
    result = medicine_lookup.lookup_medicine_message("나프록센 있나요?", dk)
    assert result is not None and result["found"] is False
    assert result["reply"] == "해당 약은 저희 약국에 없습니다."
    assert medicine_lookup.lookup_medicine_message("나프록센", dk) is None


# ---------------------------------------------------------------------------
# ⑧ /chat 약 이름 조회 응답 강조 — '전체메뉴' 빨간 큰 글씨 · 카테고리명 진한 글씨
# ---------------------------------------------------------------------------

def test_chat_html_has_lookup_emphasis_css_and_safe_renderer(client):
    html = client.get("/chat").text
    # CSS — 전체메뉴는 한 사이즈 큰 빨간 글씨, 카테고리명은 진한 검은 글씨
    assert ".bubble .lookup-menu-emph { font-size: 1.15em; color: #dc2626; font-weight: 700; }" in html
    # 카테고리명은 그대로 검은 볼드 + 누를 수 있다는 표시(손가락 커서·밑줄)
    assert (
        ".bubble .lookup-cat-emph { color: #111827; font-weight: 700; cursor: pointer; "
        "text-decoration: underline; text-underline-offset: 2px;"
    ) in html
    assert ".bubble .lookup-cat-emph:hover { color: #0f766e; }" in html
    assert ".bubble .lookup-cat-emph:focus-visible {" in html
    # 말풍선 안 빨간 [전체메뉴] 는 누르면 전체메뉴 모달이 열리는 버튼 — 클릭 가능 표시(밑줄·손가락 커서)
    assert ".bubble button.lookup-menu-emph {" in html
    assert "cursor: pointer; text-decoration: underline; text-underline-offset: 2px;" in html
    # 어시스턴트 말풍선에서만 적용 (사용자·직원 말풍선은 그대로)
    assert 'bubble.innerHTML = formatReply(text, { lookupEmphasis: role === "assistant" });' in html
    assert "function emphasizeLookupReply(escapedLine, isBullet, isLookupReply)" in html
    # esc(escapeHtml) 적용 뒤에만 치환하고, '전체메뉴보기' 버튼 문구는 건드리지 않는다
    assert "esc(line)" in html
    assert "전체메뉴(?!보기)" in html
    assert (
        'const LOOKUP_MENU_BTN_HTML = \'<button type="button" class="lookup-menu-emph" '
        'aria-label="전체메뉴 열기 — 눌러서 약 목록 보기">전체메뉴</button>\';'
    ) in html
    assert "escapedLine.replace(/전체메뉴(?!보기)/g, LOOKUP_MENU_BTN_HTML)" in html
    # 카테고리명 → 누르면 해당 카테고리 상품 목록으로 바로 이동하는 버튼 (role=button · tabindex · data-cat)
    assert "function lookupCatButtonHtml(escapedCat)" in html
    assert (
        "return '<strong class=\"lookup-cat-emph\" role=\"button\" tabindex=\"0\" data-cat=\"' + cat"
        ' + \'\" aria-label=\"\' + cat + \' 카테고리 상품 바로 보기\">\' + cat + "</strong>";'
    ) in html
    assert "return target[1] + lookupCatButtonHtml(target[2]) + target[3] + out.slice(target[0].length);" in html
    assert "return lookupCatButtonHtml(plain[1].trim()) + plain[2] + out.slice(plain[0].length);" in html
    assert "return lookupCatButtonHtml(out);" in html
    assert "return pre + lookupCatButtonHtml(cat.trim()) + post;" in html
    # 말풍선 안 [전체메뉴] 버튼 클릭 → 기존 전체메뉴보기 버튼과 같은 openMenu() 모달 열림
    assert '$("chatList").addEventListener("click", (ev) => {' in html
    assert 'ev.target.closest(".lookup-menu-emph, .menu-inline-btn")' in html
    assert "if (menuLink) openMenu();" in html
    # 말풍선 속 카테고리명 클릭 → 전체메뉴 모달에서 그 카테고리 상품으로 바로 이동
    assert 'ev.target.closest(".lookup-cat-emph[data-cat]")' in html
    assert 'openMenuCategoryByName(catLink.getAttribute("data-cat") || "");' in html
    # 접근성 — Enter/Space 키로도 같은 이동
    assert '$("chatList").addEventListener("keydown", (ev) => {' in html
    assert 'if (ev.key !== "Enter" && ev.key !== " ") return;' in html
    assert "ev.preventDefault();" in html
    # 카테고리명 → 카테고리 찾기(정확 일치 → 정규화 일치 → 부분 포함) + 로딩 완료 후 자동 이동
    assert "function normCategoryName(value)" in html
    assert "function findMenuCategoryByName(rawName)" in html
    assert "async function openMenuCategoryByName(rawName)" in html
    assert "let menuCategoriesPromise = null;" in html
    assert "let menuJumpSeq = 0;" in html
    assert "if (menuCategoriesPromise) return menuCategoriesPromise;" in html
    assert "await loadMenuCategories();" in html
    assert "await openMenuCategory(cat);" in html
    assert "if (!cat) return;" in html
    assert 'body.querySelector(".menu-cat-head")' in html
    assert 'head.scrollIntoView({ block: "start" })' in html
    # 약 이름 조회 응답 형태(첫 줄 '전체메뉴에 아래 카테고리...' / '전체메뉴에 카테고리...')에만 카테고리 강조
    assert "isLookupReply = allowLookupEmphasis && /^전체메뉴에\\s*(?:아래\\s*카테고리|카테고리)/.test(raw);" in html
    # 한 줄 안내는 '... 클릭하시면'과 '... 에서 보시고'(조제약 안내)·'... 에서 확인하시면' 둘 다 카테고리명을 강조한다
    assert "(?:클릭하시면|에서\\s*보시고|에서\\s*확인하시면)" in html
    # '• 카테고리명' (콜론 없이 카테고리명만 있는 목록 줄) → 줄 전체를 진한 검은 볼드로
    assert "if (out.trim() && out.indexOf(\"<button\") === -1) {" in html
    assert "return lookupCatButtonHtml(out);" in html


LOOKUP_MENU_BTN = (
    '<button type="button" class="lookup-menu-emph" aria-label="전체메뉴 열기 — 눌러서 약 목록 보기">전체메뉴</button>'
)


def _lookup_cat_html(cat: str) -> str:
    """web/chat.html lookupCatButtonHtml 와 같은 HTML — 이미 esc() 된 카테고리명을 받는다."""
    cat = cat.strip()
    return (
        '<strong class="lookup-cat-emph" role="button" tabindex="0" data-cat="' + cat
        + '" aria-label="' + cat + ' 카테고리 상품 바로 보기">' + cat + "</strong>"
    )


def _render_lookup_line_js_port(line: str, is_bullet: bool) -> str:
    """web/chat.html emphasizeLookupReply 를 파이썬으로 옮긴 테스트용 렌더러 (같은 정규식 사용)."""
    escaped = (
        line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;").replace("'", "&#39;")
    )
    out = re.sub(r"전체메뉴(?!보기)", LOOKUP_MENU_BTN, escaped)
    if is_bullet:
        target = re.match(r"^((?:성인|어린이)\s*\()(.+)(\)\s*:)", out)
        if target:
            return (
                target.group(1) + _lookup_cat_html(target.group(2))
                + target.group(3) + out[target.end():]
            )
        plain = re.match(r"^([^:<>{}\[\]]+?)(\s*:)(?=\s|$)", out)
        if plain:
            return _lookup_cat_html(plain.group(1)) + plain.group(2) + out[plain.end():]
        # '• 카테고리명' (콜론 없이 카테고리명만 있는 목록 줄) → 줄 전체를 진한 검은 볼드로
        if out.strip() and "<button" not in out:
            return _lookup_cat_html(out)
        return out
    return re.sub(
        r"(카테고리\s+)(.+?)(\s*(?:클릭하시면|에서\s*보시고|에서\s*확인하시면))",
        lambda m: m.group(1) + _lookup_cat_html(m.group(2)) + m.group(3),
        out,
    )


def test_lookup_emphasis_rendering_matches_requested_style():
    # 덱시부프로펜 계열 — 카테고리별 두 줄
    assert _render_lookup_line_js_port(DEXIBUPROFEN_HEADER, False) == (
        LOOKUP_MENU_BTN + "에 아래 카테고리 클릭하시면 덱시부프로펜 계열 약 및 가격 확인 가능합니다."
    )
    assert _render_lookup_line_js_port("성인 (진통해열/소염제): 이지엔 6 프로, 탁센 덱시연질캡슐", True) == (
        '성인 (' + _lookup_cat_html("진통해열/소염제") + '): 이지엔 6 프로, 탁센 덱시연질캡슐'
    )
    assert _render_lookup_line_js_port("어린이 (어린이 일반의약품/어린이 제품): 맥시부 키즈", True) == (
        '어린이 (' + _lookup_cat_html("어린이 일반의약품/어린이 제품") + '): 맥시부 키즈'
    )
    # 이부프로펜 계열 — '• 카테고리명: 약' 형태
    assert _render_lookup_line_js_port("진통해열/소염제: 탁센레이디연질캡슐, 탁센 400 이부프로펜", True) == (
        _lookup_cat_html("진통해열/소염제") + ': 탁센레이디연질캡슐, 탁센 400 이부프로펜'
    )
    # 한 줄 안내 — '전체메뉴에 카테고리 {카테고리명} 클릭하시면 ...'
    assert _render_lookup_line_js_port(
        "전체메뉴에 카테고리 진통해열/소염제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.", False
    ) == (
        LOOKUP_MENU_BTN + "에 카테고리 "
        + _lookup_cat_html("진통해열/소염제") + " 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )
    # 조제약 안내 한 줄 — '전체메뉴에 카테고리 {카테고리명}에서 보시고 ...' 도 카테고리명 검은 볼드
    assert _render_lookup_line_js_port(
        "전체메뉴에 카테고리 증상별15세이상성인조제약(전문의약품)에서 보시고 해당 증상 조제약으로 주문하시면 됩니다.", False
    ) == (
        LOOKUP_MENU_BTN + "에 카테고리 "
        + _lookup_cat_html("증상별15세이상성인조제약(전문의약품)") + "에서 보시고 해당 증상 조제약으로 주문하시면 됩니다."
    )
    # '전체메뉴보기' 버튼 문구는 강조하지 않는다
    assert _render_lookup_line_js_port("📋 전체메뉴보기", False) == "📋 전체메뉴보기"
    # XSS — 이스케이프 후에만 치환하므로 태그가 그대로 살아나지 않는다
    evil = '<img src=x onerror=alert(1)>: 약'
    rendered = _render_lookup_line_js_port(evil, True)
    assert "<img" not in rendered and "&lt;img" in rendered
    evil_header = "전체메뉴에 아래 카테고리 클릭하시면 <script>alert(1)</script> 약 및 가격 확인 가능합니다."
    rendered_header = _render_lookup_line_js_port(evil_header, False)
    assert "<script" not in rendered_header and "&lt;script&gt;" in rendered_header


def test_lookup_category_button_escapes_quotes_in_data_cat():
    """카테고리명에 따옴표·태그가 섞여도 data-cat 속성 안에 안전하게 이스케이프된다 (XSS 없음)."""
    evil_line = (
        '전체메뉴에 카테고리 <img src=x onerror=alert(1)>" onmouseover="alert(1) 클릭하시면 '
        '해당 증상/약 및 가격 확인이 가능합니다.'
    )
    rendered = _render_lookup_line_js_port(evil_line, False)
    assert "<img" not in rendered
    # 원문 " 는 &quot; 로 이스케이프되어 data-cat 속성을 빠져나오지 못한다
    assert 'data-cat="&lt;img src=x onerror=alert(1)&gt;&quot; onmouseover=&quot;alert(1)"' in rendered
    assert ' onmouseover="' not in rendered


def test_lookup_category_button_renders_in_bullet_list_too():
    """목록 줄의 카테고리명도 같은 버튼형(.lookup-cat-emph[data-cat])으로 렌더된다."""
    assert _render_lookup_line_js_port("진통해열/소염제: 약1, 약2", True) == (
        _lookup_cat_html("진통해열/소염제") + ": 약1, 약2"
    )
    assert "data-cat=\"진통해열/소염제\"" in _render_lookup_line_js_port("진통해열/소염제: 약1, 약2", True)
    assert "role=\"button\" tabindex=\"0\"" in _render_lookup_line_js_port("진통해열/소염제: 약1, 약2", True)
    assert "role=\"button\" tabindex=\"0\"" in _render_lookup_line_js_port("설사 지사제/위경련 및 복통약", True)


# ---------------------------------------------------------------------------
# ⑨ 알러지약 안내 — 시로제노·지르텍을 판매 카테고리별로 안내 (2026-12-23)
# ---------------------------------------------------------------------------

ALLERGY_FAMILY_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 알러지 약 및 가격 확인 가능합니다.\n"
    "• 코감기약/알러지비염/알러지약/코세척제: 시로제노, 지르텍 10mg, 한국 지르텍 정\n"
    "• 어린이 일반의약품/어린이 제품: 지르텍 시럽"
)


class _AllergyFamilyDeliveryK:
    """실제 배달K 등록명·카테고리(2026-12-23 공개 API 확인) 기준 알러지약 스텁.

    - 시로제노 1박스 10캡슐 알러지약 (코감기약/알러지비염/알러지약/코세척제)
    - 지르텍 Zyrtec 10mg … 1박스 10정 (코감기약/…)
    - 한국 지르텍 정 1 박스10정 (코감기약/…)
    - 지르텍 Zyrtec 시럽 60ml (어린이 일반의약품/어린이 제품)
    - 조제약 '알러지약 1일 3회 1일분 (L17)'·챔프 알러논 등은 포함하지 않는다
    """

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.items = [
            {"id": "2148158", "name": "시로제노 1박스 10캡슐 알러지약", "category_name": "코감기약/알러지비염/알러지약/코세척제", "status": "판매중"},
            {"id": "2148169", "name": "한국 지르텍 정 1 박스10정", "category_name": "코감기약/알러지비염/알러지약/코세척제", "status": "판매중"},
            {"id": "825059", "name": "지르텍 Zyrtec 10mg (세티리진 10mg) 1박스 10정 (유통기한 2030-01-08)", "category_name": "코감기약/알러지비염/알러지약/코세척제", "status": "판매중"},
            {"id": "825043", "name": "지르텍 Zyrtec 시럽 (세티리진 0.1%) 60ml (유통기한 2028-11-24)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            # ↓ 알러지약 안내에서 빠져야 하는 상품들
            {"id": "818880", "name": "알러지약 1일 3회 1일분 (L17)", "category_name": "증상별15세이상성인조제약(전문의약품)", "status": "판매중"},
            {"id": "2303114", "name": "챔프 알러논 1 박스 10포(알러지비염,두드러기,결막염)", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            {"id": "825036", "name": "에리우스 Aerius 시럽 0.5mg/ml (데스로라타딘) 60ml", "category_name": "어린이 일반의약품/어린이 제품", "status": "판매중"},
            {"id": "99", "name": "지르텍 Zyrtec 10mg 1박스 10정", "category_name": "코감기약/알러지비염/알러지약/코세척제", "status": "판매중지"},
        ]
        self.descriptions = {
            "2148158": "성인 및 6세이상의 소아 : 취침전 1일 1회 1캡슐\n알레르기성 비염(코염), 결막염, 두드러기, 피부가려움 효과",
            "825043": "2세~12세까지 복용",
            "2303114": "알레르기성 비염, 결막염, 두드러기 등 알러지 증상 완화\n만 2세이상 복용가능",
        }

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query, limit))
        return {"items": [dict(item) for item in self.items]}

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for item in self.items:
            if str(item["id"]) == str(product_id):
                detail = dict(item)
                detail["description"] = self.descriptions.get(str(product_id), "")
                return detail
        return None


@pytest.mark.parametrize(
    "text",
    ["알러지약", "알레르기약 있나요?", "알러지약 있나요?", "알레르기약", "알러지", "알레르기", "지르텍", "시로제노"],
)
def test_off_allergy_query_lists_sirozeno_and_zyrtec_by_category(
    client, ai_off_default, install_fake, monkeypatch, text
):
    """'알러지약·알레르기약·지르텍·시로제노' → 시로제노·지르텍을 카테고리별로 안내 (Claude 0회)."""
    fake = install_fake([])
    dk = _AllergyFamilyDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, text, "med-family-allergy")

    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == ALLERGY_FAMILY_REPLY
    assert data["categories"] == ["코감기약/알러지비염/알러지약/코세척제", "어린이 일반의약품/어린이 제품"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    # 조제약(L17)·챔프 알러논·에리우스·숨김 상품은 포함하지 않는다
    for excluded in ("L17", "알러지약 1일", "챔프 알러논", "에리우스"):
        assert excluded not in data["reply"], excluded
    queries = [call[1] for call in dk.calls if call[0] == "search_products"]
    assert "시로제노" in queries and "지르텍" in queries


@pytest.mark.parametrize("text", ["온몸에 두드러기가 나고 간지러워요", "눈이 가려워요", "알러지 때문에 온몸이 가려워요"])
def test_off_allergy_symptom_description_still_goes_to_staff(client, ai_off_default, install_fake, stub_dk, text):
    """증상 설명(두드러기·가려움 등)은 알러지약 안내가 아니라 기존 직원 답변 대기로 간다."""
    fake = install_fake([])
    data = _post(client, text, "med-allergy-symptom")
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []


# ---------------------------------------------------------------------------
# ⑩ 조제약·제조약 안내 — '전체메뉴 > 증상별15세이상성인조제약' (2026-12-23)
# ---------------------------------------------------------------------------

COMPOUNDED_CATEGORY = "증상별15세이상성인조제약(전문의약품)"
COMPOUNDED_REPLY = (
    "전체메뉴에 카테고리 증상별15세이상성인조제약(전문의약품)에서 보시고 해당 증상 조제약으로 주문하시면 됩니다."
)
COMPOUNDED_CHILD_REPLY = (
    "전체메뉴에 카테고리 어린이조제약(만3세이상~만15세미만)에서 보시고 해당 증상 조제약으로 주문하시면 됩니다."
)


@pytest.mark.parametrize("text", COMPOUNDED_INQUIRIES)
def test_off_compounded_query_guides_deliveryk_category(client, ai_off_default, install_fake, stub_dk, text):
    """'조제약·제조약' 문의 → '전체메뉴 > 증상별15세이상성인조제약' 안내 (Claude 0회 · 직원 대기 아님)."""
    fake = install_fake([])
    sid = "med-compounded-0001"
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == COMPOUNDED_REPLY
    assert data["categories"] == [COMPOUNDED_CATEGORY]
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is True
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    # 배달K 실시간 카테고리 목록에서 실제 등록명을 확인해 안내한다
    assert any(call[0] == "get_categories" for call in stub_dk.calls)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False


@pytest.mark.parametrize("text", ["어린이 조제약", "아이 조제약 있나요?"])
def test_off_child_compounded_query_guides_child_category(client, ai_off_default, install_fake, stub_dk, text):
    fake = install_fake([])
    data = _post(client, text, "med-compounded-child")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == COMPOUNDED_CHILD_REPLY
    assert data["categories"] == ["어린이조제약(만3세이상~만15세미만)"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_off_compounded_query_falls_back_to_default_category_name(monkeypatch):
    class _NoCategoriesDK:
        def search_products(self, query, limit=10, *, with_description=True):
            return {"items": []}

    result = medicine_lookup.lookup_medicine_message("조제약 있나요?", _NoCategoriesDK())
    assert result is not None and result["found"] is True
    assert result["reply"] == (
        "전체메뉴에 카테고리 증상별15세이상성인조제약에서 보시고 해당 증상 조제약으로 주문하시면 됩니다."
    )


def test_off_negated_compounded_query_is_not_compounded_guidance():
    assert medicine_lookup._parse_compounded_query("조제약 말고 알약으로 주세요") is None
    assert medicine_lookup._parse_compounded_query("두통약 추천해줘") is None


# ---------------------------------------------------------------------------
# ⑪ 배달K 실시간 카테고리명 · 메뉴 설명 매칭 (2026-12-23 연욱님 요청)
#   "카테고리에 있는 문구 손님이 치면 바로 안내해줘야지"
#   "전체메뉴 상품, 메뉴설명글씨 다 스캔해놔 콧물약하면 전체메뉴에 카테고리 코감기로 안내해야지"
# ---------------------------------------------------------------------------

# 실제 배달K 카테고리 목록 (2026-12-23 배포 /api/menu 실시간 확인 · 31개 · 순서 그대로)
LIVE_DELIVERYK_CATEGORIES = [
    ("52616", "증상별15세이상성인조제약(전문의약품)"),
    ("92026", "감기/장염약 combo(일반의약품)"),
    ("52909", "어린이조제약(만3세이상~만15세미만)"),
    ("52605", "어린이 일반의약품/어린이 제품"),
    ("75742", "진통해열/소염제"),
    ("52608", "코로나독감 / 독감/코로나 키트"),
    ("75746", "종합감기약/에키나포스(감기증상치료제)"),
    ("75755", "기침,가래 목 감기약"),
    ("52593", "코감기약/알러지비염/알러지약/코세척제"),
    ("52589", "제산제/역류성식도염/소화제"),
    ("75769", "설사 지사제/위경련 및 복통약"),
    ("52598", "약성분연고및크림/무좀약/비판텐제품"),
    ("52609", "치질약/변비약"),
    ("52596", "잇몸질환보조제/ 구내염약"),
    ("52599", "근육이완제/파스류"),
    ("52597", "상처치료용/멸균생리식염수/소독용알코올"),
    ("52603", "피로회복제"),
    ("52615", "숙취해소제/아티소"),
    ("52613", "벌레물렸을때바르는약/모기기피제/개미약"),
    ("52604", "건강기능식품/마시는수액"),
    ("52706", "안약/안연고/안대(렌즈세척제포함)"),
    ("112727", "다이어트주사제/마운자로,위고비한국제품"),
    ("52767", "멀미/구충제/피지조절/다이어트약/치약"),
    ("66134", "선크림/로션/립밤/피부미용제품"),
    ("53239", "체온계,혈압기,혈당기,네블라이져,바늘"),
    ("52707", "수면유도보조제/우황청심원"),
    ("52610", "남성전용/ 탈모약/금연패치"),
    ("52611", "여성전용/임신테스트기"),
    ("52620", "통증보호대"),
    ("52606", "어린이영양제"),
    ("79591", "마스크 (성인용)"),
]


class _CategoryListDeliveryK:
    """배달K 실시간 카테고리 목록(31개) 스텁 — 외부 HTTP 없음."""

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.products: list[dict] = []
        self.categories = [
            {"id": cid, "name": name, "is_hidden": False} for cid, name in LIVE_DELIVERYK_CATEGORIES
        ]

    def get_categories(self):
        self.calls.append(("get_categories",))
        return {"shop_id": self.shop_id, "categories": [dict(c) for c in self.categories]}

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query))
        return {"items": []}

    def get_all_products(self):
        self.calls.append(("get_all_products",))
        return {"products": [dict(p) for p in self.products]}, 0.0, False

    def get_product_detail(self, product_id):
        self.calls.append(("get_product_detail", product_id))
        for product in self.products:
            if str(product.get("id")) == str(product_id):
                return dict(product)
        return None


@pytest.mark.parametrize(
    "text, expected_categories",
    [
        # '설사'·'설사약'은 1순위 위통·복통 맞춤 규칙(⑭)이 먼저 안내한다(같은 카테고리)
        ("지사제", ["설사 지사제/위경련 및 복통약"]),
        ("지사제 있나요?", ["설사 지사제/위경련 및 복통약"]),
        ("지사제있나요", ["설사 지사제/위경련 및 복통약"]),
        ("설사지사제", ["설사 지사제/위경련 및 복통약"]),
        ("지사제약", ["설사 지사제/위경련 및 복통약"]),
        ("소화제", ["제산제/역류성식도염/소화제"]),
        ("변비약", ["치질약/변비약"]),
        ("진통제", ["진통해열/소염제"]),
        ("진통제 있어요", ["진통해열/소염제"]),
        ("해열제", ["진통해열/소염제"]),
        ("진통해열/소염제 있어요?", ["진통해열/소염제"]),
        ("안약", ["안약/안연고/안대(렌즈세척제포함)"]),
        ("파스", ["근육이완제/파스류"]),
        ("구내염약", ["잇몸질환보조제/ 구내염약"]),
        ("코세척제", ["코감기약/알러지비염/알러지약/코세척제"]),
        ("수면제 있나요", ["수면유도보조제/우황청심원"]),
        ("연고", ["약성분연고및크림/무좀약/비판텐제품", "안약/안연고/안대(렌즈세척제포함)"]),
        (
            "감기약",
            [
                "종합감기약/에키나포스(감기증상치료제)",
                "기침,가래 목 감기약",
                "코감기약/알러지비염/알러지약/코세척제",
            ],
        ),
        (
            "감기약 있어요",
            [
                "종합감기약/에키나포스(감기증상치료제)",
                "기침,가래 목 감기약",
                "코감기약/알러지비염/알러지약/코세척제",
            ],
        ),
    ],
)
def test_category_name_matching_guides_live_deliveryk_categories(text, expected_categories):
    """배달K 실시간 카테고리명에 있는 문구(지사제·설사약·감기약·소화제·변비약·파스…) → 바로 카테고리 안내."""
    dk = _CategoryListDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True
    assert result["code"] == "medicine_lookup_found"
    assert result["categories"] == expected_categories
    assert result.get("match_source") == "category_name"
    assert any(call[0] == "get_categories" for call in dk.calls)
    if len(expected_categories) == 1:
        assert result["reply"] == (
            f"전체메뉴에 카테고리 {expected_categories[0]} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
        )
    else:
        assert result["reply"] == "\n".join(
            ["전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."]
            + [f"• {name}" for name in expected_categories]
        )


# 실제 배달K 카테고리 설명글(desc 필드) — 2026-12-23 공개 API(/shops/7537/product-categories-products, locale: ko) 확인
LIVE_DELIVERYK_CATEGORY_DESCRIPTIONS = {
    "제산제/역류성식도염/소화제": "속쓰림, 소화불량, 복부팽만,구토,구역 증상",
    "설사 지사제/위경련 및 복통약": "설사, 위경련, 복통 증상",
    "기침,가래 목 감기약": "기침, 가래, 인후통, 목 불편함 증상",
    "코감기약/알러지비염/알러지약/코세척제": "콧물, 코막힘, 재채기, 알러지 증상",
    "종합감기약/에키나포스(감기증상치료제)": "열, 두통, 몸살, 기침, 가래, 콧물, 코막힘, 재채기 종합적인 증상일때",
    "치질약/변비약": "치질, 변비 증상",
    "잇몸질환보조제/ 구내염약": "잇몸염증, 잇몸출혈, 혓바늘, 구내염증상",
    "근육이완제/파스류": "근육통 증상",
    "안약/안연고/안대(렌즈세척제포함)": "인공눈물, 다래끼, 눈 충혈, 피로, 건조 증상",
    "증상별15세이상성인조제약(전문의약품)": "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다",
    "감기/장염약 combo(일반의약품)": "상비약 추천",
    "어린이조제약(만3세이상~만15세미만)": "만3세미만은 의사 진료 보세요/항생제는 가루약은 조제 불가,알약(30kg이상)만 가능합니다",
    "다이어트주사제/마운자로,위고비한국제품": "냉장보관 필수!문의상담가능/예약주문시 선불필수! 환불 및 취소 불가 신중하게 주문해주세요",
}


class _CategoryDescriptionDeliveryK(_CategoryListDeliveryK):
    """실제 배달K 카테고리명 + 카테고리 아래 증상 설명글(desc) 스텁 — 외부 HTTP 없음."""

    def __init__(self) -> None:
        super().__init__()
        for category in self.categories:
            category["description"] = LIVE_DELIVERYK_CATEGORY_DESCRIPTIONS.get(category["name"], "")


@pytest.mark.parametrize(
    "text, expected_category",
    [
        # 카테고리 이름에는 없지만 카테고리 아래 증상 설명글에 있어 바로 안내되는 단어들
        # ('속쓰림·소화불량·복부팽만·구토·구역'은 1순위 위염·소화기 맞춤 규칙(⑮)이 먼저 안내한다)
        ("다래끼", "안약/안연고/안대(렌즈세척제포함)"),
        ("인공눈물", "안약/안연고/안대(렌즈세척제포함)"),
        ("근육통", "근육이완제/파스류"),
        ("혓바늘", "잇몸질환보조제/ 구내염약"),
    ],
)
def test_category_description_matching_guides_live_deliveryk_categories(text, expected_category):
    """'다래끼·인공눈물·근육통' 등 → 이름에 없어도 카테고리 아래 증상 설명글(desc)로 즉시 안내 (배포 직후·인덱스 없이)."""
    dk = _CategoryDescriptionDeliveryK()
    # 설명 인덱스를 준비하지 않은 상태(배포 직후)에도 바로 동작해야 한다
    medicine_lookup.reset_menu_index()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["categories"] == [expected_category]
    assert result.get("match_source") == "category_description"
    assert result["reply"] == (
        f"전체메뉴에 카테고리 {expected_category} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )
    assert any(call[0] == "get_categories" for call in dk.calls)


@pytest.mark.parametrize(
    "text",
    ["치질", "변비", "구내염", "가래"],
)
def test_category_name_match_has_priority_over_description(text):
    """카테고리 이름에 있는 단어는 이름 일치(category_name)가 설명 일치보다 먼저다."""
    dk = _CategoryDescriptionDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True
    assert result.get("match_source") == "category_name"
    assert result["reply"].startswith("전체메뉴에 카테고리 ")
    assert "해당 증상/약 및 가격 확인이 가능합니다." in result["reply"]


def test_category_description_matching_keeps_existing_first_priority_rules():
    """설명 매칭이 생겨도 기존 1순위 맞춤 규칙(코감기·목감기·종합감기·알러지 등)은 그대로 최우선이다."""
    dk = _CategoryDescriptionDeliveryK()
    nose = medicine_lookup.lookup_medicine_message("콧물", dk)
    assert nose is not None and nose.get("match_source") == "nose_cold_keyword"
    assert nose["categories"] == ["코감기약/알러지비염/알러지약/코세척제"]
    for kw in ("코막힘", "재채기"):
        r = medicine_lookup.lookup_medicine_message(kw, dk)
        assert r.get("match_source") == "nose_cold_keyword", kw
    throat = medicine_lookup.lookup_medicine_message("기침,가래,목아픔", dk)
    assert throat.get("match_source") == "throat_cough_keyword"
    assert throat["categories"] == ["기침,가래 목 감기약"]
    # 인후통 → 목·기침 규칙(설명글에도 있지만 1순위 규칙이 먼저)
    sore = medicine_lookup.lookup_medicine_message("인후통", dk)
    assert sore.get("match_source") == "throat_cough_keyword"
    assert sore["categories"] == ["기침,가래 목 감기약"]
    comprehensive = medicine_lookup.lookup_medicine_message("콧물, 기침, 목아픔", dk)
    assert comprehensive.get("match_source") == "comprehensive_cold_keyword"
    assert comprehensive["categories"] == ["종합감기약/에키나포스(감기증상치료제)"]


@pytest.mark.parametrize(
    "generic",
    [
        "조제", "교환", "취소", "환불", "불가", "증상", "증상별", "증상별로", "가격", "정해진", "금액",
        "추천", "상비약", "의사", "진료", "항생제", "가루약", "알약", "가능", "불편함", "종합", "적인", "때", "등",
    ],
)
def test_generic_category_description_words_do_not_match(generic):
    """카테고리 설명글의 일반 안내어(조제·교환·가격·상비약 등)는 설명 매칭을 타지 않는다."""
    dk = _CategoryDescriptionDeliveryK()
    result = medicine_lookup.lookup_medicine_message(generic, dk)
    assert result is None or result.get("match_source") != "category_description", generic


def test_category_description_chunks_strip_generic_words():
    """설명글에서 증상 키워드만 남기고 일반 안내어 조각은 버린다."""
    chunks = medicine_lookup._category_description_symptom_chunks(
        "속쓰림, 소화불량, 복부팽만,구토,구역 증상"
    )
    assert chunks == ["속쓰림", "소화불량", "복부팽만", "구토", "구역"]
    assert medicine_lookup._category_description_symptom_chunks(
        "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다"
    ) == []
    assert medicine_lookup._category_description_symptom_chunks("상비약 추천") == []
    assert medicine_lookup._category_description_symptom_chunks(
        "만3세미만은 의사 진료 보세요/항생제는 가루약은 조제 불가,알약(30kg이상)만 가능합니다"
    ) == []
    assert medicine_lookup._category_description_symptom_chunks(
        "냉장보관 필수!문의상담가능/예약주문시 선불필수! 환불 및 취소 불가 신중하게 주문해주세요"
    ) == []
    # 증상 키워드 뒤의 '종합적인 증상일때' 같은 꼬리도 떼고 증상만 남긴다
    chunks = medicine_lookup._category_description_symptom_chunks(
        "열, 두통, 몸살, 기침, 가래, 콧물, 코막힘, 재채기 종합적인 증상일때"
    )
    assert "재채기" in chunks and "두통" in chunks
    assert medicine_lookup._category_description_symptom_chunks("기침, 가래, 인후통, 목 불편함 증상") == [
        "기침", "가래", "인후통",
    ]


def test_generic_category_term_detection_keeps_symptom_words():
    """일반 안내어 판별이 '가래'·'피로'·'복부팽만' 같은 진짜 증상 단어를 막지 않는다."""
    assert medicine_lookup._is_generic_category_term("증상별로") is True
    assert medicine_lookup._is_generic_category_term("가격이") is True
    assert medicine_lookup._is_generic_category_term("가래") is False
    assert medicine_lookup._is_generic_category_term("피로") is False
    assert medicine_lookup._is_generic_category_term("복부팽만") is False
    assert medicine_lookup._is_generic_category_term("속쓰림") is False


def test_visible_categories_keep_description_from_get_categories():
    """_visible_categories 가 get_categories 의 description(카테고리 설명글)을 그대로 가져온다."""
    cats = medicine_lookup._visible_categories(_CategoryDescriptionDeliveryK())
    by_name = {c["name"]: c for c in cats}
    assert by_name["제산제/역류성식도염/소화제"]["description"] == "속쓰림, 소화불량, 복부팽만,구토,구역 증상"
    assert by_name["진통해열/소염제"]["description"] == ""


def test_deliverykclient_categories_maps_api_desc_to_description():
    """배달K 공개 API 응답의 desc 필드가 get_categories() description 으로 그대로 온다."""
    import httpx
    from deliveryk import DeliveryKClient

    def handler(request):
        return httpx.Response(200, json=[
            {
                "id": 52589, "name": "제산제/역류성식도염/소화제",
                "desc": "속쓰림, 소화불량, 복부팽만,구토,구역 증상",
                "grid_name": None, "products_count": 22, "new_products_count": 0,
                "on_sale": True, "is_hidden": False,
            },
            {
                "id": 75742, "name": "진통해열/소염제",
                "desc": None,
                "grid_name": None, "products_count": 19, "new_products_count": 0,
                "on_sale": True, "is_hidden": False,
            },
        ])

    dk = DeliveryKClient(api_base="https://api.deliveryk.test/api", cache_ttl=45,
                         transport=httpx.MockTransport(handler))
    data = dk.get_categories()
    cats = data["categories"]
    assert cats[0]["description"] == "속쓰림, 소화불량, 복부팽만,구토,구역 증상"
    assert cats[1]["description"] == ""


@pytest.mark.parametrize(
    "text",
    [
        "설사가 멈추지 않아요",
        "배가 너무 아프고 설사해요",
        "배가 너무 아파요",
        "위통이 너무 심해서 피가 나요",
        "위가 쪼이듯이 아픈가요?",
        "목이 칼칼하고 목이 아파요",
        "설사해요",
        "온몸에 두드러기가 나고 간지러워요",
        "눈이 가려워요",
        # ('영업시간 알려주세요' 는 2027-01-02부터 동적 영업시간 자동 답변 → tests/test_store_hours_auto_reply.py)
        "카드 되나요?",
        "주차 되나요",
        "직원 상담",
    ],
)
def test_symptom_sentences_and_service_questions_stay_staff(client, ai_off_default, install_fake, stub_dk, text):
    """문장형 증상 설명·서비스 문의는 카테고리명/설명 매칭으로 보내지 않고 기존 직원 대기로."""
    fake = install_fake([])
    data = _post(client, text, "med-cat-symptom")
    assert data["code"] == "staff_reply_off", f"{text!r} → {data.get('code')}"
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []


def test_category_name_matching_skips_generic_fragments():
    """너무 포괄적인 조각 단어 1개(약·성인·어린이·시간·제품·추천 등)는 카테고리 안내 대상이 아니다."""
    for text in ("약", "성인", "어린이", "시간", "제품", "추천", "증상", "일반", "기타", "포함", "전용", "세"):
        assert medicine_lookup._parse_category_terms(text) is None, text
    # 아이(어린이) 관련 문의는 기존 어린이 규칙으로
    assert medicine_lookup._parse_category_terms("어린이 감기약") is None


class _DescriptionIndexDeliveryK(_CategoryListDeliveryK):
    """메뉴 설명글 인덱스 테스트용 — 실제 카테고리명 + 상품 설명 스텁."""

    def __init__(self) -> None:
        super().__init__()
        self.products = [
            # 코감기약/알러지비염/알러지약/코세척제 — 설명에 '콧물' 3개
            {"id": "1", "name": "노즈클리어 1박스 10정", "category_id": "52593", "description": "콧물, 재채기, 코막힘에 효과", "tags": ""},
            {"id": "2", "name": "콘택 600 노즈 1박스 10정", "category_id": "52593", "description": "콧물과 재채기를 동반한 감기에", "tags": ""},
            {"id": "3", "name": "코앤쿨 스프레이", "category_id": "52593", "description": "콧물·코막힘 완화", "tags": ""},
            # 종합감기약 — 설명에 '콧물' 1개
            {"id": "4", "name": "종합감기 콜드에스", "category_id": "75746", "description": "콧물, 재채기, 기침에", "tags": ""},
            # 조제약 코너 — '콧물' 1개지만 일반약 카테고리보다 뒤로
            {"id": "5", "name": "콧물 조제약 1일 3회 1일분 (L3)", "category_id": "52616", "description": "콧물, 재채기 조제", "tags": ""},
            # 제산제/역류성식도염/소화제 — '속쓰림' 2개
            {"id": "6", "name": "개비스콘더블액션 1박스", "category_id": "52589", "description": "속쓰림, 위산 과다, 역류성 식도염", "tags": ""},
            {"id": "7", "name": "겔포스엠 1박스", "category_id": "52589", "description": "속쓰림과 위산 과다에", "tags": ""},
            # 기침,가래 목 감기약 — '가래' 2개
            {"id": "8", "name": "목감기 시럽", "category_id": "75755", "description": "가래, 기침, 목 통증에", "tags": ""},
            {"id": "9", "name": "가래크린 1박스", "category_id": "75755", "description": "가래 삭히는 데 도움", "tags": ""},
            # 진통해열/소염제 · 근육이완제/파스류 — '근육통'
            {"id": "10", "name": "타이레놀 500mg", "category_id": "75742", "description": "두통, 근육통, 관절통", "tags": ""},
            {"id": "11", "name": "케토톱 7매", "category_id": "52599", "description": "근육통, 관절통에 붙이는 파스", "tags": ""},
            # 숙취해소제/아티소
            {"id": "12", "name": "숙취해소제 1박스", "category_id": "52615", "description": "숙취 해소에 도움", "tags": ""},
            # 판매중지 상품은 인덱스에서 제외
            {"id": "13", "name": "콧물 판매중지약", "category_id": "75746", "description": "콧물 콧물 콧물", "tags": "", "is_display": False},
        ]


def test_menu_description_index_ranks_matching_categories_normal_first(client, ai_off_default, install_fake, monkeypatch):
    """'위산' → 메뉴 설명글 인덱스에서 '위산' 상품이 많은 제산제/소화제 카테고리가 안내된다."""
    fake = install_fake([])
    dk = _DescriptionIndexDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    # 인덱스가 아직 없을 때 첫 요청: 백그라운드 워밍만 트리거 목록에 없고 이번 요청은 직원 대기(폴백)
    first = _post(client, "위산", "med-desc-stomach-0")
    assert first["code"] == "staff_reply_off"
    # 인덱스 준비(동기 워밍 — 실제로는 백그라운드 데몬 스레드가 15분마다 준비)
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True

    data = _post(client, "위산", "med-desc-stomach-1")
    assert data["code"] == "medicine_lookup_found"
    assert data["categories"] == ["제산제/역류성식도염/소화제"]
    assert data["reply"] == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
        "• 제산제/역류성식도염/소화제: 개비스콘더블액션, 겔포스엠"
    )
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# ⑫ 코감기(콧물·코막힘·재채기) 키워드는 코감기약 카테고리 1개만 (2026-12-23 연욱님 요청)
#   "콧물, 코막힘, 재채기에 관련된거는 코감기약 카테고리만 알려줘"
# ---------------------------------------------------------------------------

NOSE_COLD_CATEGORY = "코감기약/알러지비염/알러지약/코세척제"
NOSE_COLD_SINGLE_REPLY = (
    "전체메뉴에 카테고리 코감기약/알러지비염/알러지약/코세척제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
)


@pytest.mark.parametrize(
    "text",
    [
        "콧물",
        "콧물약",
        "콧물약 있나요?",
        "콧물약있어요",
        "코막힘",
        "코막힘약",
        "코막힘 약",
        "재채기",
        "재채기약",
        "재채기 있나요",
        "코감기",
        "코감기약",
        "콧물, 코막힘, 재채기",
    ],
)
def test_nose_cold_keywords_guide_only_cold_rhinitis_category(text):
    """콧물·코막힘·재채기·코감기 키워드 → 설명글 인덱스(3개 카테고리)로 넘기지 않고 코감기약 카테고리 1개만 안내."""
    dk = _DescriptionIndexDeliveryK()
    # 설명 인덱스가 준비돼 있어도(원래 '콧물'이면 3개 카테고리가 나오던 상태) 코감기약 1개만
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["match_source"] == "nose_cold_keyword"
    assert result["categories"] == [NOSE_COLD_CATEGORY]
    assert [g["category"] for g in result["category_products"]] == [NOSE_COLD_CATEGORY]
    assert result["reply"] == NOSE_COLD_SINGLE_REPLY
    # 종합감기약·기침,가래 목 감기약은 포함하지 않는다
    assert "종합감기약" not in result["reply"]
    assert "기침,가래" not in result["reply"]
    # 설명 인덱스 스캔 상품으로 3개 카테고리가 나온 흔적이 없어야 한다
    assert "menu_description" != result.get("match_source")


def test_nose_cold_keyword_http_single_category(client, ai_off_default, install_fake, monkeypatch):
    """HTTP /api/chat — '콧물약 있나요?' → 코감기약 카테고리 1개만(Claude 0회 · 직원 대기 아님)."""
    fake = install_fake([])
    dk = _CategoryListDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, "콧물약 있나요?", "med-nose-cold-0")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == NOSE_COLD_SINGLE_REPLY
    assert data["categories"] == [NOSE_COLD_CATEGORY]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert any(call[0] == "get_categories" for call in dk.calls)


@pytest.mark.parametrize(
    "text",
    [
        "콧물이 계속 나고 머리가 아파요",
        "콧물 나요",
        "재채기가 나고 목이 아파요",
        "코막힘이 심해서 잠을 못 자요",
    ],
)
def test_nose_cold_symptom_narrative_stays_staff(text):
    """'콧물이 계속 나고 머리가 아파요' 같은 문장형 증상 설명은 코감기 키워드 규칙을 쓰지 않고 직원 대기로."""
    assert medicine_lookup._parse_nose_cold_query(text) is None


def test_other_rules_unchanged_by_nose_cold_rule():
    """기존 규칙(알러지약·조제약·지사제·감기약·설명 인덱스)은 그대로 동작한다."""
    dk = _DescriptionIndexDeliveryK()
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    # 알러지약은 코감기 규칙에 걸리지 않고 기존 알러지 패밀리 규칙으로 간다
    assert medicine_lookup._parse_nose_cold_query("알러지약") is None
    assert medicine_lookup._detect_ingredient_family("알러지약")["key"] == "allergy"
    # 조제약 → 기존 조제약 카테고리 안내
    compounded = medicine_lookup.lookup_medicine_message("조제약", dk)
    assert compounded is not None and compounded["ingredient_family"] == "조제약"
    # 감기약 → 기존 카테고리명 매칭(3개 카테고리)
    cold = medicine_lookup.lookup_medicine_message("감기약", dk)
    assert cold is not None and cold.get("match_source") == "category_name"
    assert len(cold["categories"]) == 3
    # 지사제 → 기존 카테고리명 매칭
    diarrhea = medicine_lookup.lookup_medicine_message("지사제", dk)
    assert diarrhea is not None and diarrhea["categories"] == ["설사 지사제/위경련 및 복통약"]
    # 설명 인덱스 키워드(위산·근육통) → 기존처럼 설명 매칭 ('속쓰림'은 위염·소화기 맞춤 규칙이 먼저)
    for keyword in ("위산", "근육통"):
        desc = medicine_lookup.lookup_medicine_message(keyword, dk)
        assert desc is not None and desc.get("match_source") == "menu_description"
    stomach = medicine_lookup.lookup_medicine_message("속쓰림", dk)
    assert stomach is not None and stomach.get("match_source") == "stomach_inflammation_keyword"
    assert stomach["categories"] == ["제산제/역류성식도염/소화제"]


@pytest.mark.parametrize(
    "text, expected_first_category, expected_source",
    [
        ("위산", "제산제/역류성식도염/소화제", "menu_description"),
        # '가래약'·'숙취'는 카테고리명에 이미 들어 있어 카테고리명 매칭(3순위)이 먼저 잡는다 — 결과 카테고리는 같다
        ("가래약", "기침,가래 목 감기약", "category_name"),
        ("숙취", "숙취해소제/아티소", "category_name"),
        ("근육통", "진통해열/소염제", "menu_description"),
    ],
)
def test_menu_description_index_matches_description_keywords(text, expected_first_category, expected_source):
    dk = _DescriptionIndexDeliveryK()
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True
    assert result.get("match_source") == expected_source
    assert result["categories"][0] == expected_first_category
    assert expected_first_category in result["reply"]
    assert "전체메뉴에" in result["reply"] and "카테고리" in result["reply"]


def test_menu_description_index_ttl_reset_and_background_warm(monkeypatch):
    dk = _DescriptionIndexDeliveryK()
    assert medicine_lookup._menu_index_is_ready(dk) is False
    # 백그라운드 데몬 스레드 워밍 → 잠시 후 준비 완료
    assert medicine_lookup.warm_menu_description_index(dk, background=True) is False
    import time as _time

    for _ in range(100):
        if medicine_lookup._menu_index_is_ready(dk):
            break
        _time.sleep(0.02)
    assert medicine_lookup._menu_index_is_ready(dk) is True
    # TTL 지나면 다시 준비 필요
    assert medicine_lookup.MENU_INDEX_TTL == 300.0
    with medicine_lookup._MENU_INDEX_LOCK:
        medicine_lookup._MENU_INDEX["built_at"] -= (medicine_lookup.MENU_INDEX_TTL + 1)
    assert medicine_lookup._menu_index_is_ready(dk) is False
    medicine_lookup.reset_menu_index()
    assert medicine_lookup._menu_index_is_ready(dk) is False


def test_category_bullet_without_colon_gets_dark_bold_style():
    """'• 설사 지사제/위경련 및 복통약'처럼 콜론 없는 카테고리 목록 줄도 진한 검은 볼드로 강조(누를 수 있는 버튼)."""
    assert _render_lookup_line_js_port("설사 지사제/위경련 및 복통약", True) == (
        _lookup_cat_html("설사 지사제/위경련 및 복통약")
    )
    assert _render_lookup_line_js_port(
        "전체메뉴에 카테고리 설사 지사제/위경련 및 복통약 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.", False
    ) == (
        LOOKUP_MENU_BTN + "에 카테고리 "
        + _lookup_cat_html("설사 지사제/위경련 및 복통약") + " 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )


# ---------------------------------------------------------------------------
# ⑬ 복합 감기 증상 → 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
#   "콧물,기침,목아픔이면 전체메뉴에서 카테고리 종합감기약으로 추천해야지"
#   "기침,가래,목아픔이면 카테고리 목감기코너로 추천해주고"
# ---------------------------------------------------------------------------

COMPREHENSIVE_COLD_CATEGORY = "종합감기약/에키나포스(감기증상치료제)"
COMPREHENSIVE_COLD_SINGLE_REPLY = (
    "전체메뉴에 카테고리 종합감기약/에키나포스(감기증상치료제) 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
)
THROAT_COUGH_CATEGORY = "기침,가래 목 감기약"
THROAT_COUGH_SINGLE_REPLY = (
    "전체메뉴에 카테고리 기침,가래 목 감기약 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
)


@pytest.mark.parametrize(
    "text",
    [
        "콧물, 기침",
        "콧물, 기침, 목아픔",
        "콧물,기침,목아픔",
        "콧물,기침,목아픔 약",
        "콧물 기침",
        "코막힘 기침",
        "콧물 열",
        "기침 목아픔 열",
        "기침, 열",
        "코감기 기침",
    ],
)
def test_comprehensive_cold_combo_guides_only_comprehensive_cold_category(text):
    """서로 다른 2개 이상 증상 그룹(코+목/기침, 코+전신, 목/기침+전신) → 종합감기약 카테고리 1개만."""
    dk = _DescriptionIndexDeliveryK()
    # 설명 인덱스(원래 콧물→3개 카테고리)가 준비돼 있어도 종합감기약 1개만 안내한다
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result.get("match_source") == "comprehensive_cold_keyword"
    assert result["categories"] == [COMPREHENSIVE_COLD_CATEGORY]
    assert [g["category"] for g in result["category_products"]] == [COMPREHENSIVE_COLD_CATEGORY]
    assert result["reply"] == COMPREHENSIVE_COLD_SINGLE_REPLY
    assert any(call[0] == "get_categories" for call in dk.calls)
    assert "코감기약" not in result["reply"] and "기침,가래" not in result["reply"]


@pytest.mark.parametrize(
    "text",
    [
        "기침,가래,목아픔",
        "기침, 가래, 목아픔",
        "기침, 목아픔",
        "가래, 목아픔",
        "기침, 가래",
        "목아픔",
        "인후통",
        "목통증",
        "기침,가래,목아픔 약",
    ],
)
def test_throat_cough_combo_guides_only_throat_cold_category(text):
    """목·기침 그룹만 있는 조합(기침,가래,목아픔 등) → 기침,가래 목 감기약 카테고리 1개만."""
    dk = _DescriptionIndexDeliveryK()
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result.get("match_source") == "throat_cough_keyword"
    assert result["categories"] == [THROAT_COUGH_CATEGORY]
    assert result["reply"] == THROAT_COUGH_SINGLE_REPLY
    assert "종합감기약" not in result["reply"] and "코감기약" not in result["reply"]


@pytest.mark.parametrize(
    "text, expected_category, expected_reply, expected_source",
    [
        ("콧물", NOSE_COLD_CATEGORY, NOSE_COLD_SINGLE_REPLY, "nose_cold_keyword"),
        ("콧물, 코막힘, 재채기", NOSE_COLD_CATEGORY, NOSE_COLD_SINGLE_REPLY, "nose_cold_keyword"),
        ("기침", THROAT_COUGH_CATEGORY, THROAT_COUGH_SINGLE_REPLY, "category_name"),
        ("가래약", THROAT_COUGH_CATEGORY, THROAT_COUGH_SINGLE_REPLY, "category_name"),
    ],
)
def test_single_group_cold_keywords_keep_existing_category(text, expected_category, expected_reply, expected_source):
    """단일 영역 증상(코만 / 목·기침만 키워드 1개)은 기존 카테고리 그대로 유지된다."""
    dk = _DescriptionIndexDeliveryK()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["categories"] == [expected_category]
    assert result["reply"] == expected_reply
    assert result.get("match_source") == expected_source
    # 복합 규칙이 단일 증상까지 가로채지 않는다
    combo = medicine_lookup._parse_cold_symptom_combo(text)
    assert combo is not None
    assert combo["multi_group"] is False
    assert combo["throat_combo"] is (expected_source == "throat_cough_keyword")


@pytest.mark.parametrize(
    "text",
    [
        "콧물이 계속 나고 머리가 너무 아파서 병원 가야 할까요?",
        "콧물이 계속 나고 머리가 아파요",
        "콧물 나요",
        "재채기가 나고 목이 아파요",
        "코막힘이 심해서 잠을 못 자요",
        "오한이 들고 몸살이 났어요",
        "콧물, 기침, 열이 나요",
    ],
)
def test_comprehensive_cold_long_narrative_stays_staff(client, ai_off_default, install_fake, stub_dk, text):
    """질문·의사상담·아이 나이 등이 섞인 긴 상담 문장은 기존처럼 직원 대기로 보낸다."""
    assert medicine_lookup._parse_cold_symptom_combo(text) is None
    fake = install_fake([])
    data = _post(client, text, "med-cold-combo-narrative")
    assert data["code"] == "staff_reply_off", f"{text!r} → {data.get('code')}"
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []


def test_comprehensive_cold_combo_http_guides_category_without_claude(client, ai_off_default, install_fake, monkeypatch):
    """HTTP /api/chat — '콧물, 기침, 목아픔' → 종합감기약 카테고리 1개만(Claude 0회 · needs_staff=False)."""
    fake = install_fake([])
    dk = _CategoryListDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "med-cold-combo-http"
    data = _post(client, "콧물, 기침, 목아픔", sid)
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == COMPREHENSIVE_COLD_SINGLE_REPLY
    assert data["categories"] == [COMPREHENSIVE_COLD_CATEGORY]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert any(call[0] == "get_categories" for call in dk.calls)
    # 자동 안내 세션은 직원 답변 대기(needs_staff)로 올라가지 않는다
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False


def test_throat_cough_combo_http_guides_throat_category_without_claude(client, ai_off_default, install_fake, monkeypatch):
    """HTTP /api/chat — '기침,가래,목아픔' → 기침,가래 목 감기약 카테고리 1개만(Claude 0회 · needs_staff=False)."""
    fake = install_fake([])
    dk = _CategoryListDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    data = _post(client, "기침,가래,목아픔", "med-throat-combo-http")
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == THROAT_COUGH_SINGLE_REPLY
    assert data["categories"] == [THROAT_COUGH_CATEGORY]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# ⑭ 위통·복통 → '설사 지사제/위경련 및 복통약' 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
#   "위통,복통은 카테고리 설사지사제/위경련 및 복통약 추천해줘"
# ---------------------------------------------------------------------------

STOMACH_PAIN_CATEGORY = "설사 지사제/위경련 및 복통약"
STOMACH_PAIN_SINGLE_REPLY = (
    "전체메뉴에 카테고리 설사 지사제/위경련 및 복통약 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
)


@pytest.mark.parametrize(
    "text",
    [
        "위통",
        "복통",
        "위통,복통",
        "위통, 복통",
        "위통 복통",
        "위통약",
        "복통약",
        "위경련",
        "설사",
        "설사약",
        "복통, 설사",
    ],
)
def test_stomach_pain_keywords_guide_only_diarrhea_pain_category(text):
    """위통·복통·위경련·설사 키워드 → 다른 카테고리로 넘기지 않고 '설사 지사제/위경련 및 복통약' 1개만 안내."""
    dk = _DescriptionIndexDeliveryK()
    # 설명 인덱스가 준비돼 있어도 1순위 맞춤 규칙이 먼저 처리한다
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["match_source"] == "stomach_pain_keyword"
    assert result["categories"] == [STOMACH_PAIN_CATEGORY]
    assert [g["category"] for g in result["category_products"]] == [STOMACH_PAIN_CATEGORY]
    assert result["reply"] == STOMACH_PAIN_SINGLE_REPLY
    # 제산제/소화제 카테고리는 포함하지 않는다
    assert "제산제" not in result["reply"]
    assert "menu_description" != result.get("match_source")


def test_stomach_pain_keyword_http_single_category(client, ai_off_default, install_fake, monkeypatch):
    """HTTP /api/chat — '위통,복통' → 설사 지사제/위경련 및 복통약 카테고리 1개만(Claude 0회 · 직원 대기 아님)."""
    fake = install_fake([])
    dk = _CategoryListDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "med-stomach-pain-http"
    data = _post(client, "위통,복통", sid)
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == STOMACH_PAIN_SINGLE_REPLY
    assert data["categories"] == [STOMACH_PAIN_CATEGORY]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert any(call[0] == "get_categories" for call in dk.calls)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False


@pytest.mark.parametrize(
    "text",
    [
        "위통이 너무 심해서 피가 나요",
        "복통이 며칠째 계속돼요",
        "설사가 멈추지 않아요",
        "배가 너무 아프고 설사해요",
        "위통이 있어서 병원 가야 하나요?",
    ],
)
def test_stomach_pain_symptom_narrative_stays_staff(text):
    """'위통이 너무 심해서 피가 나요' 같은 문장형 증상 설명은 위통·복통 키워드 규칙을 쓰지 않고 직원 대기로."""
    assert medicine_lookup._parse_stomach_pain_query(text) is None


def test_stomach_pain_narrative_http_stays_staff(client, ai_off_default, install_fake, stub_dk):
    """HTTP /api/chat — '복통이 며칠째 계속돼요' → 직원 대기(needs_staff=True · Claude 0회)."""
    fake = install_fake([])
    data = _post(client, "복통이 며칠째 계속돼요", "med-stomach-pain-narrative")
    assert data["code"] == "staff_reply_off"
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []


# ---------------------------------------------------------------------------
# ⑮ 위염·속쓰림·소화불량 → '제산제/역류성식도염/소화제' 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
#   "위염증상은 카테고리 제산제/역류성식도염/소화제 추천해줘"
# ---------------------------------------------------------------------------

STOMACH_INFLAMMATION_CATEGORY = "제산제/역류성식도염/소화제"
STOMACH_INFLAMMATION_SINGLE_REPLY = (
    "전체메뉴에 카테고리 제산제/역류성식도염/소화제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
)


@pytest.mark.parametrize(
    "text",
    [
        "위염",
        "위염증상",
        "위염 증상",
        "위염약",
        "역류성식도염",
        "속쓰림",
        "속쓰림약",
        "소화불량",
        "복부팽만",
        "체함",
        "체했을때",
        "구역",
        "구토",
        "위염, 속쓰림",
        "소화불량, 복부팽만",
    ],
)
def test_stomach_inflammation_keywords_guide_only_antacid_category(text):
    """위염·속쓰림·소화불량·역류성식도염 키워드 → '제산제/역류성식도염/소화제' 카테고리 1개만 안내."""
    dk = _DescriptionIndexDeliveryK()
    # 설명 인덱스가 준비돼 있어도 1순위 맞춤 규칙이 먼저 처리한다
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["match_source"] == "stomach_inflammation_keyword"
    assert result["categories"] == [STOMACH_INFLAMMATION_CATEGORY]
    assert [g["category"] for g in result["category_products"]] == [STOMACH_INFLAMMATION_CATEGORY]
    assert result["reply"] == STOMACH_INFLAMMATION_SINGLE_REPLY
    # 설사 지사제/복통약 카테고리는 포함하지 않는다
    assert "지사제" not in result["reply"]
    assert "menu_description" != result.get("match_source")


def test_stomach_inflammation_keyword_http_single_category(client, ai_off_default, install_fake, monkeypatch):
    """HTTP /api/chat — '위염증상' → 제산제/역류성식도염/소화제 카테고리 1개만(Claude 0회 · 직원 대기 아님)."""
    fake = install_fake([])
    dk = _CategoryListDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "med-stomach-inflam-http"
    data = _post(client, "위염증상", sid)
    assert data["code"] == "medicine_lookup_found"
    assert data["reply"] == STOMACH_INFLAMMATION_SINGLE_REPLY
    assert data["categories"] == [STOMACH_INFLAMMATION_CATEGORY]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert any(call[0] == "get_categories" for call in dk.calls)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False


@pytest.mark.parametrize(
    "text",
    [
        "위염이 있어서 약 먹는데 어떤 게 좋을까요?",
        "속쓰림이 너무 심해요",
        "소화불량이 며칠째 계속돼요",
        "구토를 했어요",
    ],
)
def test_stomach_inflammation_narrative_stays_staff(text):
    """'위염이 있어서 약 먹는데 어떤 게 좋을까요?' 같은 문장형 복합 상담은 직원 대기로."""
    assert medicine_lookup._parse_stomach_inflammation_query(text) is None


def test_stomach_inflammation_narrative_http_stays_staff(client, ai_off_default, install_fake, stub_dk):
    """HTTP /api/chat — '위염이 있어서 약 먹는데 어떤 게 좋을까요?' → 직원 대기(needs_staff=True · Claude 0회)."""
    fake = install_fake([])
    data = _post(client, "위염이 있어서 약 먹는데 어떤 게 좋을까요?", "med-stomach-inflam-narrative")
    assert data["code"] == "staff_reply_off"
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []


def test_digestive_category_rules_keep_existing_rules():
    """새 위통·복통 / 위염·소화기 규칙이 기존 규칙(알러지약·조제약·감기약·지사제·설명 인덱스)을 가로채지 않는다."""
    dk = _DescriptionIndexDeliveryK()
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    # 알러지약은 기존 알러지 패밀리 규칙 그대로 (새 위·복부 규칙에 걸리지 않는다)
    assert medicine_lookup._parse_stomach_pain_query("알러지약") is None
    assert medicine_lookup._parse_stomach_inflammation_query("알러지약") is None
    assert medicine_lookup._detect_ingredient_family("알러지약")["key"] == "allergy"
    # 조제약 → 기존 조제약 카테고리 안내
    compounded = medicine_lookup.lookup_medicine_message("조제약", dk)
    assert compounded is not None and compounded["ingredient_family"] == "조제약"
    # 감기약 → 기존 카테고리명 매칭(3개 카테고리)
    cold = medicine_lookup.lookup_medicine_message("감기약", dk)
    assert cold is not None and cold.get("match_source") == "category_name"
    assert len(cold["categories"]) == 3
    # 지사제 → 기존 카테고리명 매칭 그대로
    diarrhea = medicine_lookup.lookup_medicine_message("지사제", dk)
    assert diarrhea is not None and diarrhea.get("match_source") == "category_name"
    assert diarrhea["categories"] == [STOMACH_PAIN_CATEGORY]
    # 코감기 맞춤 규칙 그대로
    nose = medicine_lookup.lookup_medicine_message("콧물", dk)
    assert nose is not None and nose.get("match_source") == "nose_cold_keyword"
    # 설명 인덱스 키워드(위산·근육통) → 기존처럼 설명 매칭
    for keyword in ("위산", "근육통"):
        desc = medicine_lookup.lookup_medicine_message(keyword, dk)
        assert desc is not None and desc.get("match_source") == "menu_description"


# ---------------------------------------------------------------------------
# ⑯ 위통증 오분류 수정 · 짧은 자연어 증상 문장 매칭 (2026-12-23 연욱님 실서버 스크린샷)
#   - '위통' → 설사 지사제/위경련 및 복통약 (정상) / '위통증' → 역류성식도염/소화제/ 위장장애약 (오분류)
#   - '위가 아파요'·'명치쪽이 아파요'·'목이 칼칼해요' → '약국 직원이 확인 후 답변드리겠습니다.' (미인식)
# ---------------------------------------------------------------------------

PAIN_FEVER_CATEGORY = "진통해열/소염제"
LIVE_INFLAMMATION_CATEGORY = "역류성식도염/소화제/ 위장장애약"


class _CurrentLiveCategoryDeliveryK(_DescriptionIndexDeliveryK):
    """2026-12-23 실서버 배달K 카테고리 — '역류성식도염/소화제/ 위장장애약' 설명글에 '위염, 위통' 포함."""

    def __init__(self) -> None:
        super().__init__()
        for category in self.categories:
            if category["id"] == "52589":
                category["name"] = LIVE_INFLAMMATION_CATEGORY
                category["description"] = "속쓰림, 소화불량, 복부팽만,구토,구역, 위염, 위통 증상"


@pytest.mark.parametrize(
    "text",
    ["위통", "위통증", "위 통증", "위장 통증", "위장통증", "위통증상", "위통증이", "위 통증이"],
)
def test_stomach_pain_variants_do_not_leak_to_inflammation_category(text):
    """'위통증'·'위 통증'·'위장 통증' → 위염 카테고리 설명글의 '위통' 조각에 새지 않고 위통·복통약 1개만."""
    dk = _CurrentLiveCategoryDeliveryK()
    medicine_lookup.reset_menu_index()
    # 설명 인덱스가 준비돼 있어도 1순위 맞춤 규칙이 먼저 처리한다
    assert medicine_lookup.warm_menu_description_index(dk, background=False) is True
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["match_source"] == "stomach_pain_keyword"
    assert result["categories"] == [STOMACH_PAIN_CATEGORY]
    assert result["reply"] == STOMACH_PAIN_SINGLE_REPLY
    assert "역류성식도염" not in result["reply"]
    assert "위장장애" not in result["reply"]


NATURAL_SYMPTOM_SENTENCE_CASES = [
    # (입력, match_source, 기대 카테고리) — _CategoryDescriptionDeliveryK 기준
    ("목이 칼칼해요", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목 칼칼", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목이 따가워요", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목 따가", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목이 아파요", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목 아파요", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목이 부었어요", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목 부음", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목 쉼", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("기침이 나요", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("가래가", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("목감기", "throat_cough_sentence", THROAT_COUGH_CATEGORY),
    ("콧물이 나요", "nose_cold_sentence", NOSE_COLD_CATEGORY),
    ("코가 막혀요", "nose_cold_sentence", NOSE_COLD_CATEGORY),
    ("코 막혀", "nose_cold_sentence", NOSE_COLD_CATEGORY),
    ("재채기가 나요", "nose_cold_sentence", NOSE_COLD_CATEGORY),
    ("코가 간질", "nose_cold_sentence", NOSE_COLD_CATEGORY),
    ("비염", "nose_cold_sentence", NOSE_COLD_CATEGORY),
    ("위가 아파요", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("위 아파요", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("위가 아프", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("명치쪽이 아파요", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("명치가 아파요", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("명치 아파", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("명치 통증", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("배가 아파요", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("배 아파요", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("배탈", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("배가 살살", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("윗배", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("아랫배", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("묽은변", "stomach_pain_sentence", STOMACH_PAIN_CATEGORY),
    ("역류", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("신물", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("속이 쓰려요", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("속쓰려", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("속 쓰림", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("속이 더부룩", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("더부룩", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("소화가 안돼요", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("소화 안돼", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("체했어요", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("체한", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("울렁", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("메스꺼", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("토할 것 같아요", "stomach_inflammation_sentence", STOMACH_INFLAMMATION_CATEGORY),
    ("감기 기운", "comprehensive_cold_sentence", COMPREHENSIVE_COLD_CATEGORY),
    # '몸살' → 종합감기약 + 진통해열/소염제 두 카테고리 (별도 테스트: test_momsal_guides_comprehensive_and_pain_fever_together)
    ("몸이 으슬으슬", "comprehensive_cold_sentence", COMPREHENSIVE_COLD_CATEGORY),
    ("으슬으슬", "comprehensive_cold_sentence", COMPREHENSIVE_COLD_CATEGORY),
    ("오한", "comprehensive_cold_sentence", COMPREHENSIVE_COLD_CATEGORY),
    ("머리가 아파요", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("머리 아파요", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("열이 나요", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("미열", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("고열", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("생리통", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("치통", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("이가 아파요", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("이 아파", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
    ("관절이 아파요", "pain_fever_sentence", PAIN_FEVER_CATEGORY),
]


@pytest.mark.parametrize("text, expected_source, expected_category", NATURAL_SYMPTOM_SENTENCE_CASES)
def test_natural_symptom_sentence_guides_single_category(text, expected_source, expected_category):
    """짧은 자연어 증상 문장 → 증상 카테고리 1개만 한 줄로 안내(Claude 0회 · 직원 대기 아님)."""
    dk = _CategoryDescriptionDeliveryK()
    medicine_lookup.reset_menu_index()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["match_source"] == expected_source, text
    assert result["categories"] == [expected_category], text
    assert [g["category"] for g in result["category_products"]] == [expected_category]
    assert result["reply"] == (
        f"전체메뉴에 카테고리 {expected_category} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )


@pytest.mark.parametrize("text", ["몸살", "몸살약", "몸살이 나요", "몸살, 두통", "두통, 몸살", "두통,몸살"])
def test_momsal_guides_comprehensive_and_pain_fever_together(text):
    """'몸살'·'몸살약'·'몸살, 두통' 등 → 종합감기약 + 진통해열/소염제 두 카테고리를 함께 안내한다."""
    dk = _CategoryDescriptionDeliveryK()
    medicine_lookup.reset_menu_index()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["categories"] == [COMPREHENSIVE_COLD_CATEGORY, PAIN_FEVER_CATEGORY], text
    assert [g["category"] for g in result["category_products"]] == [
        COMPREHENSIVE_COLD_CATEGORY, PAIN_FEVER_CATEGORY
    ]
    assert result["reply"] == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
        f"• {COMPREHENSIVE_COLD_CATEGORY}\n"
        f"• {PAIN_FEVER_CATEGORY}"
    )


@pytest.mark.parametrize("text", ["두통", "두통약", "두통이 있어요", "머리가 아파요"])
def test_headache_alone_stays_pain_fever_single_category(text):
    """두통·두통약 단독 문의는 진통해열/소염제 단일 카테고리만 안내한다."""
    dk = _CategoryDescriptionDeliveryK()
    medicine_lookup.reset_menu_index()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["categories"] == [PAIN_FEVER_CATEGORY], text
    assert result["reply"] == (
        f"전체메뉴에 카테고리 {PAIN_FEVER_CATEGORY} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )


@pytest.mark.parametrize(
    "text, expected_category",
    [
        ("속이 쓰려요", LIVE_INFLAMMATION_CATEGORY),
        ("소화가 안돼요", LIVE_INFLAMMATION_CATEGORY),
        ("체했어요", LIVE_INFLAMMATION_CATEGORY),
        ("목이 칼칼해요", THROAT_COUGH_CATEGORY),
        ("콧물이 나요", NOSE_COLD_CATEGORY),
        ("머리가 아파요", PAIN_FEVER_CATEGORY),
        ("오한", COMPREHENSIVE_COLD_CATEGORY),
    ],
)
def test_natural_symptom_sentence_uses_live_category_name(text, expected_category):
    """실서버 카테고리명(예: '역류성식도염/소화제/ 위장장애약')을 그대로 써서 안내한다."""
    dk = _CurrentLiveCategoryDeliveryK()
    medicine_lookup.reset_menu_index()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["categories"] == [expected_category]
    assert expected_category in result["reply"]


@pytest.mark.parametrize(
    "text",
    [
        "위통이 너무 심해서 피가 나요",
        "복통이 며칠째 계속돼요",
        "설사가 멈추지 않아요",
        "배가 너무 아프고 설사해요",
        "배가 너무 아파요",
        "위가 쪼이듯이 아픈가요?",
        "위염이 있어서 약 먹는데 어떤 게 좋을까요?",
        "속쓰림이 너무 심해요",
        "소화불량이 며칠째 계속돼요",
        "구토를 했어요",
        "콧물이 계속 나고 머리가 아파요",
        "콧물 나요",
        "재채기가 나고 목이 아파요",
        "코막힘이 심해서 잠을 못 자요",
        "오한이 들고 몸살이 났어요",
        "콧물, 기침, 열이 나요",
        "목이 칼칼하고 목이 아파요",
        "설사해요",
        "기침해요",
        "아이 열이 나요",
    ],
)
def test_natural_symptom_narratives_stay_staff(text):
    """서술형·복합 상담 문장은 짧은 증상 문장 규칙을 쓰지 않고 기존 직원 대기로."""
    assert medicine_lookup._parse_symptom_sentence(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "위가 쪼이듯이 아픈가요? 아니면 통증만 있나요?",
        "콧물이 계속 나고 머리가 아파요",
        "배가 너무 아파요",
        "위염이 있어서 약 먹는데 어떤 게 좋을까요?",
    ],
)
def test_natural_symptom_narrative_http_stays_staff(client, ai_off_default, install_fake, stub_dk, text):
    """HTTP /api/chat — 서술형·복합 상담은 직원 대기(needs_staff=True · Claude 0회 · 배달K 조회 없음)."""
    fake = install_fake([])
    data = _post(client, text, "med-natural-narrative")
    assert data["code"] == "staff_reply_off", f"{text!r} → {data.get('code')}"
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert stub_dk.calls == []


@pytest.mark.parametrize(
    "text, expected_category",
    [
        ("위통증", STOMACH_PAIN_CATEGORY),
        ("위가 아파요", STOMACH_PAIN_CATEGORY),
        ("명치쪽이 아파요", STOMACH_PAIN_CATEGORY),
        ("목이 칼칼해요", THROAT_COUGH_CATEGORY),
        ("속이 쓰려요", LIVE_INFLAMMATION_CATEGORY),
        ("소화가 안돼요", LIVE_INFLAMMATION_CATEGORY),
        ("머리가 아파요", PAIN_FEVER_CATEGORY),
        ("콧물이 나요", NOSE_COLD_CATEGORY),
        ("배가 아파요", STOMACH_PAIN_CATEGORY),
        ("오한", COMPREHENSIVE_COLD_CATEGORY),
    ],
)
def test_natural_symptom_sentence_http_single_category(
    client, ai_off_default, install_fake, monkeypatch, text, expected_category
):
    """HTTP /api/chat — 스크린샷의 미인식 문장 → 증상 카테고리 1개 안내(Claude 0회 · 직원 대기 아님)."""
    fake = install_fake([])
    dk = _CurrentLiveCategoryDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "med-natural-sentence-http"
    data = _post(client, text, sid)
    assert data["code"] == "medicine_lookup_found", f"{text!r} → {data.get('code')}"
    assert data["categories"] == [expected_category]
    assert data["reply"] == (
        f"전체메뉴에 카테고리 {expected_category} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert any(call[0] == "get_categories" for call in dk.calls)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False


@pytest.mark.parametrize("text", ["몸살", "몸살약", "몸살이 나요", "몸살, 두통", "두통, 몸살"])
def test_natural_symptom_sentence_http_momsal_guides_two_categories(
    client, ai_off_default, install_fake, monkeypatch, text
):
    """HTTP /api/chat — 몸살·몸살, 두통 → 종합감기약 + 진통해열/소염제 두 카테고리 안내(Claude 0회)."""
    fake = install_fake([])
    dk = _CurrentLiveCategoryDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "med-momsal-two-cat-http"
    data = _post(client, text, sid)
    assert data["code"] == "medicine_lookup_found", f"{text!r} → {data.get('code')}"
    assert data["categories"] == [COMPREHENSIVE_COLD_CATEGORY, PAIN_FEVER_CATEGORY]
    assert data["reply"] == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.\n"
        f"• {COMPREHENSIVE_COLD_CATEGORY}\n"
        f"• {PAIN_FEVER_CATEGORY}"
    )
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_staff_reply_takeover_skips_lookup_and_leaves_guest_message_for_staff(
    client, ai_off_default, install_fake, monkeypatch
):
    """직원 답변 후(staff_takeover) 손님 메시지는 봇이 끼어들지 않는다 — 스크린샷의 '목이 칼칼해요' 무응답 원인.

    /admin 에서 직원이 답장하면 세션이 staff_takeover=True(직원 직접 상담)가 되고,
    /api/chat 은 약 이름·증상 조회조차 하지 않고 code='staff_takeover' · reply='' · skip_ai_reply=True 로
    손님 메시지만 저장한다(직원이 /admin 에서 확인해 답변). 이후 손님 말풍선에 봇 응답이 없어 화면상 무응답이 된다.
    """
    fake = install_fake([])
    dk = _CurrentLiveCategoryDeliveryK()
    monkeypatch.setattr(server, "client", dk)
    sid = "med-staff-takeover-after-reply"
    first = _post(client, "위가 아파요", sid)
    assert first["code"] == "medicine_lookup_found"

    login(client)
    reply = client.post(
        f"/api/admin/chats/{sid}/reply",
        json={"text": "위가 쪼이듯이 아픈가요? 아니면 통증만 있나요?"},
    )
    assert reply.status_code == 200 and reply.json()["staff_takeover"] is True
    calls_before = len(dk.calls)

    # 직원 상담 중 손님이 '목이 칼칼해요' → 봇/카테고리 조회 없이 손님 메시지만 저장된다
    after = _post(client, "목이 칼칼해요", sid)
    assert after["ok"] is True
    assert after["code"] == "staff_takeover"
    assert after["reply"] == ""
    assert after["skip_ai_reply"] is True
    assert after["staff_takeover"] is True
    assert fake.messages.calls == []
    assert len(dk.calls) == calls_before  # 약/카테고리 조회조차 하지 않는다
    session = server.chat_session_store.get_session(sid)
    assert session["staff_takeover"] is True and session["unread_by_staff"] == 1
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["staff_takeover"] is True
    pairs = [(m["role"], m["text"]) for m in polled["messages"]]
    assert pairs[0] == ("user", "위가 아파요")
    assert pairs[1][0] == "assistant"
    assert pairs[2] == ("staff", "위가 쪼이듯이 아픈가요? 아니면 통증만 있나요?")
    assert pairs[-1] == ("user", "목이 칼칼해요")
    # 봇 응답은 더 저장되지 않는다 — '목이 칼칼해요' 뒤에 assistant 말풍선이 없다
    assert [p for p in pairs if p[0] == "assistant"] == [pairs[1]]
