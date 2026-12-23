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
from types import SimpleNamespace

import pytest

import ai_chat
import medicine_lookup
import server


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


SINGLE_CATEGORY_REPLY = "전체메뉴에 카테고리 진통해열/소염제 클릭하시면 해당 약 및 가격 확인 가능합니다."
# stub_dk 의 '타이레놀' 검색 결과: 한 카테고리(진통해열/소염제) 안에 상품 3개
#   - 타이레놀 500mg(진통해열제) → 타이레놀 500mg
#   - 타이레놀 160mg 어린이 → 타이레놀 160mg 어린이
#   - 타이레놀 이알 650mg(진통해열제) 박스 손상있음 ... → 타이레놀 이알
TYLENOL_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 해당 약 및 가격 확인 가능합니다.\n"
    "• 진통해열/소염제: 타이레놀 500mg, 타이레놀 160mg 어린이, 타이레놀 이알"
)
# 실제 배달K '타이레놀' 검색 결과 기준 복수 카테고리 출력 예시
TYLENOL_MULTI_CATEGORY_REPLY = (
    "전체메뉴에 아래 카테고리 클릭하시면 해당 약 및 가격 확인 가능합니다.\n"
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
    "안녕하세요",
    "입금했어요",
    "언제 도착해요?",
    "언제 도착하나요",
    "계좌번호 알려주세요",
    "주문 취소해주세요",
    "주소 바꿀게요",
    "배달비 얼마예요",
    "감사합니다",
    "카드 되나요?",
    "주차 되나요",
    "포장 되나요",
    "영수증 되나요",
    "할인 되나요",
    "머리가 아파요",
    "열이 나요",
    "기침해요",
    "설사해요",
    "눈이 건조해요",
    "두통약 추천해줘",
    "감기약 있어요",
    "수면제 있나요",
    "조제약 원해요",
]


@pytest.mark.parametrize("text", GENERAL_INQUIRIES)
def test_off_general_inquiry_goes_to_staff_not_not_found(client, ai_off_default, install_fake, stub_dk, text):
    fake = install_fake([])
    sid = "med-staff-" + str(abs(hash(text)) % 100000)
    data = _post(client, text, sid)

    assert data["ok"] is True
    assert data["code"] == "staff_reply_off", f"{text!r} 가 직원 대기 대신 {data.get('code')} 로 처리됨"
    assert data["reply"] == ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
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

def test_off_quick_reply_business_hours_still_runs_ai(client, ai_off_default, install_fake, stub_dk):
    fake = install_fake([
        _FakeResponse([_TextBlock("영업시간은 월~토 08:00~22:00, 일요일 정기휴무입니다.")])
    ])
    data = _post(client, "영업 및 배달시간", "med-quick-0001", source="quick_reply")
    assert data["ok"] is True
    assert data["code"] == "ok"
    assert data["quick_reply"] is True
    assert data["ai_auto_reply_enabled"] is False
    assert "08:00~22:00" in data["reply"]
    assert len(fake.messages.calls) == 1
    # 빠른질문은 약 이름 조회를 거치지 않는다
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
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert stub_dk.calls == []
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "타이레놀 있나요?")]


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
        "네",
        "",
    ],
)
def test_parse_medicine_query_excludes_general_inquiries(text):
    assert medicine_lookup.parse_medicine_query(text) is None


def test_build_found_reply_single_and_multi():
    # 1개 카테고리 + 상품 정보 없음 → 기존 한 줄 안내 (하위 호환)
    assert medicine_lookup.build_found_reply(["진통해열/소염제"]) == (
        "전체메뉴에 카테고리 진통해열/소염제 클릭하시면 해당 약 및 가격 확인 가능합니다."
    )
    assert medicine_lookup.build_found_reply(["진통해열/소염제", "종합감기약/에키나포스(감기증상치료제)"]) == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 약 및 가격 확인 가능합니다.\n"
        "• 진통해열/소염제\n"
        "• 종합감기약/에키나포스(감기증상치료제)"
    )
    # 2개 이상 상품이면 카테고리 옆에 약 이름을 함께 보여준다
    assert medicine_lookup.build_found_reply([
        {"category": "진통해열/소염제", "products": ["타이레놀 500mg", "타이레놀 우먼스"]},
        {"category": "종합감기약/에키나포스(감기증상치료제)", "products": ["타이레놀 콜드 에스정"]},
    ]) == (
        "전체메뉴에 아래 카테고리 클릭하시면 해당 약 및 가격 확인 가능합니다.\n"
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
    for text in ("안녕하세요", "입금했어요", "머리가 아파요", "감기약 있어요", "카드 되나요?"):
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
