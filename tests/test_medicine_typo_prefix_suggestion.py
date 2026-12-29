# -*- coding: utf-8 -*-
"""접두(앞부분) 오타 약명 제안 — 붙여 쓴 합성 상품명의 앞부분만 짧게 친 오타 (2026-12-29 연욱님 신고).

연욱님 보고:
- "헤머 있나요?" → "해당 약은 저희 약국에 없습니다." (실제 판매 상품: 해머캔디)

원인:
- `_find_typo_suggestions()` 가 검색어와 후보 이름의 **전체 길이** 자모 유사도만 봤다.
  '헤머'(ㅎㅔㅁㅓ) vs '해머캔디'(ㅎㅐㅁㅓㅋㅐㄴㄷㅣ) = 0.4615 → 임계값(0.75) 미달 → 미보유 오판.

수정:
- 후보 이름의 앞 len(query) 글자와 비교하는 **접두 자모 유사도**를 함께 본다(둘 중 높은 점수).
  - 2글자 검색어: 첫 글자 초성이 같거나 같은 소리 계열(ㄱ/ㄲ/ㅋ, ㄷ/ㄸ/ㅌ, ㅂ/ㅃ/ㅍ, ㅅ/ㅆ, ㅈ/ㅉ/ㅊ)일 때만, 접두 유사도 >= 0.75
  - 3글자 이상: 접두 유사도 >= 0.78
  - 증상·신체 부위·대상어·일반 명사·알려진 미보유 약·처방약(독감약·코로나약)은 접두 비교 금지

검증은 2026-12-29 실제 배달K(shop 7537) **판매 중 메뉴 538개** 스냅샷을 그대로 쓴다
(tests/fixtures/deliveryk_menu_onsale_20261229.json · get_all_products 결과에서 판매 중 상품만 추림).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import ai_chat
import medicine_lookup
import server

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "deliveryk_menu_onsale_20261229.json"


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


def _compact_name(text: str) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


class _RealMenuDeliveryK:
    """2026-12-29 실제 배달K(shop 7537) 판매 중 메뉴 538개를 그대로 옮긴 가짜 배달K.

    search_products 는 실제 배달K 검색처럼 상품명 부분 일치로 응답한다(띄어쓰기·기호 무시).
    """

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.categories = [
            {"id": str(c["id"]), "name": c["name"], "description": "", "is_hidden": False}
            for c in data["categories"]
        ]
        self.category_name_by_id = {c["id"]: c["name"] for c in self.categories}
        self.products = []
        for p in data["products"]:
            category = p.get("category") or self.category_name_by_id.get(str(p.get("id")), "")
            self.products.append({
                "id": str(p["id"]),
                "name": p["name"],
                "category_id": "",
                "category_name": p.get("category") or "",
                "is_display": True,
                "is_stock": True,
                "stock": 5,
                "status": "판매중",
            })

    def get_categories(self):
        return {"categories": [dict(c) for c in self.categories]}

    def get_all_products(self):
        return {"products": [dict(p) for p in self.products]}, 0.0, False

    def search_products(self, query, limit=10, *, with_description=True):
        q = _compact_name(query)
        items = []
        if q:
            for product in self.products:
                if q in _compact_name(product["name"]):
                    items.append(dict(product))
                    if len(items) >= limit:
                        break
        return {"items": items}

    def get_product_detail(self, product_id):
        return {"description": ""}

    def get_menu_description(self, product_id):
        return ""


@pytest.fixture()
def real_menu_dk(monkeypatch):
    dk = _RealMenuDeliveryK()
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


def test_fixture_is_real_on_sale_menu_snapshot():
    dk = _RealMenuDeliveryK()
    assert len(dk.products) >= 500
    names = " ".join(p["name"] for p in dk.products)
    for must in ("해머캔디", "까마그라", "라미실", "테라플루", "타이레놀", "비판텐", "판피린", "케토톱", "마데카솔"):
        assert must in names, must


# ---------------------------------------------------------------------------
# 1) 접두 오타 — "혹시 OO 말씀하시나요?" 제안 (AI 0원 · needs_staff=False)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected_reply, expected_name",
    [
        ("헤머 있나요?", "혹시 해머캔디 말씀하시나요?", "해머캔디"),  # 연욱님 신고 원문
        ("헤머", "혹시 해머캔디 말씀하시나요?", "해머캔디"),
        ("해모", "혹시 해머캔디 말씀하시나요?", "해머캔디"),
        ("해모캔디", "혹시 해머캔디 말씀하시나요?", "해머캔디"),
        ("해모캔디 있나요?", "혹시 해머캔디 말씀하시나요?", "해머캔디"),
        ("카마그라", "혹시 까마그라 말씀하시나요?", "까마그라"),
        ("라마실", "혹시 라미실 말씀하시나요?", "라미실"),
        ("테라프루", "혹시 테라플루 말씀하시나요?", "테라플루"),
        ("타이래놀", "혹시 타이레놀 말씀하시나요?", "타이레놀"),
        ("타이래", "혹시 타이레놀 말씀하시나요?", "타이레놀"),
        ("비판탠", "혹시 비판텐 말씀하시나요?", "비판텐"),
    ],
)
def test_prefix_typo_suggests_similar_on_sale_medicine(
    client, ai_off_default, install_fake, real_menu_dk, text, expected_reply, expected_name
):
    fake = install_fake([])
    data = _post(client, text, "prefix-typo-0001")

    assert data["ok"] is True
    assert data["code"] == "medicine_lookup_did_you_mean", f"{text!r} → {data.get('reply')!r}"
    assert data["reply"] == expected_reply
    assert data["needs_staff"] is False
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is False
    assert data["suggestions"][0]["product_name"] == expected_name
    # 같은 약의 다른 표기(예: 까마그라 100mg·해머캔디 오리지널)가 두 번째 후보로 또 나오지 않는다
    assert len(data["suggestions"]) == 1
    assert fake.messages.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "해머",      # 상품명에 '해머'가 들어 있어 정상 검색으로 찾는다
        "케토",
        "마데",
        "까마",
        "까마그",
        "타이레",
        "판피",
        "판피린큐",
    ],
)
def test_prefix_like_short_name_still_found_by_normal_search(
    client, ai_off_default, install_fake, real_menu_dk, text
):
    """앞부분만 친 이름이 실제 상품명·카테고리에 걸리면 제안이 아니라 정상 검색 안내."""
    fake = install_fake([])
    data = _post(client, text, "prefix-found-0001")
    assert data["code"] == "medicine_lookup_found", f"{text!r} → {data.get('reply')!r}"
    assert "혹시" not in data["reply"]
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# 2) 오탐 방지 — 일상어·인사말·증상어·앞부분이 겹치는 일반 단어는 접두 제안 금지
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        # 브리프 지정 오탐 목록
        "네", "감사합니다", "안녕하세요", "영업시간", "배달비", "좋아요",
        "졸피뎀", "졸피뎀 있나요?", "독감약", "독감약 있나요?", "코로나약", "코로나약 있나요?",
        "감기", "두통", "복통", "알러지", "피부", "어린이", "성인", "약국", "처방전", "주문", "취소",
        # 접두가 겹치는 실제 상품이 있어 접두 비교를 막아야 하는 일반 단어
        "무릎", "비만", "어른", "다이어트", "탈모", "임신", "아이", "배달료", "최소주문",
        "주차", "휴무", "영수증", "예약", "병원", "조제약", "증상", "추천", "가격",
        # 알려진 미보유 약·처방약
        "멜라토닌", "타미플루 있나요?", "팍스로비드 있나요?",
    ],
)
def test_no_prefix_false_typo_suggestion_for_daily_words_and_unknown_medicines(
    client, ai_off_default, install_fake, real_menu_dk, text
):
    fake = install_fake([])
    data = _post(client, text, "prefix-false-0001")
    assert data.get("code") != "medicine_lookup_did_you_mean", f"{text!r} → {data.get('reply')!r}"
    assert "혹시" not in str(data.get("reply") or ""), f"{text!r} → {data.get('reply')!r}"
    assert "suggestions" not in data
    assert fake.messages.calls == []


@pytest.mark.parametrize("text", ["졸피뎀", "졸피뎀 있나요?"])
def test_known_unavailable_medicine_keeps_not_found_message(
    client, ai_off_default, install_fake, real_menu_dk, text
):
    fake = install_fake([])
    data = _post(client, text, "prefix-known-unavailable-0001")
    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == "해당 약은 저희 약국에 없습니다."
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


@pytest.mark.parametrize(
    "text, expected_reply",
    [
        ("독감약 있나요?", "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."),
        ("코로나약 있나요?", "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."),
        ("타미플루 있나요?", "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."),
        ("팍스로비드 있나요?", "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."),
    ],
)
def test_prescription_only_medicine_keeps_hospital_message(
    client, ai_off_default, install_fake, real_menu_dk, text, expected_reply
):
    """처방약 문의는 접두 오타 제안보다 먼저 — 기존 '병원 처방' 안내 유지."""
    fake = install_fake([])
    data = _post(client, text, "prefix-prescription-0001")
    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == expected_reply
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_influenza_kit_question_is_not_treated_as_prescription_medicine(
    client, ai_off_default, install_fake, real_menu_dk
):
    """'독감키트'는 처방약이 아니라 키트 카테고리 안내 유지."""
    fake = install_fake([])
    data = _post(client, "독감키트", "prefix-kit-0001")
    assert data["code"] == "medicine_lookup_found"
    assert "코로나독감 / 독감/코로나 키트" in data["reply"]
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# 3) 단위 테스트 — 접두 유사도 기준·계열 초성·가드
# ---------------------------------------------------------------------------

def _cand(norm: str) -> dict:
    return {"norm": norm, "jamo": medicine_lookup._decompose_hangul_jamo(norm)}


def test_prefix_similarity_catches_short_prefix_typos():
    # '헤머'(ㅎㅔㅁㅓ) vs '해머캔디' 앞 2글자 '해머'(ㅎㅐㅁㅓ) = 0.75 → 통과 (연욱님 신고 원문)
    qn = "헤머"
    qj = medicine_lookup._decompose_hangul_jamo(qn)
    assert medicine_lookup._prefix_typo_similarity(qn, qj, _cand("해머캔디")) == pytest.approx(0.75)
    # 전체 이름 유사도는 0.4615 로 임계값 미달이었다
    assert medicine_lookup._jamo_similarity("헤머", "해머캔디") == pytest.approx(0.4615, abs=1e-3)

    for qn, cand, expected in (
        ("해머", "해머캔디", 1.0),
        ("해모", "해머캔디", 0.75),
        ("케토", "케토톱", 1.0),
        ("마데", "마데카솔", 1.0),
        ("까마", "까마그라", 1.0),
        ("타이래", "타이레놀", pytest.approx(0.8333, abs=1e-3)),
        ("까마그", "까마그라", 1.0),
    ):
        qj = medicine_lookup._decompose_hangul_jamo(qn)
        assert medicine_lookup._prefix_typo_similarity(qn, qj, _cand(cand)) == expected, (qn, cand)


def test_prefix_similarity_requires_same_or_same_family_first_choseong_for_two_letters():
    # '대머' vs '해머' 는 자모 유사도 0.75 지만 첫 초성 ㄷ/ㅎ 이 달라 접두 제안하지 않는다
    qn = "대머"
    qj = medicine_lookup._decompose_hangul_jamo(qn)
    assert medicine_lookup._jamo_similarity("대머", "해머") == pytest.approx(0.75)
    assert medicine_lookup._prefix_typo_similarity(qn, qj, _cand("해머캔디")) == 0.0
    # 같은 소리 계열(ㅋ/ㄲ)은 허용
    assert medicine_lookup._same_choseong_family("ㅋ", "ㄲ") is True
    assert medicine_lookup._same_choseong_family("ㅋ", "ㄱ") is True
    assert medicine_lookup._same_choseong_family("ㅂ", "ㅍ") is True
    assert medicine_lookup._same_choseong_family("ㅅ", "ㅆ") is True
    assert medicine_lookup._same_choseong_family("ㅈ", "ㅊ") is True
    assert medicine_lookup._same_choseong_family("ㄷ", "ㅎ") is False
    assert medicine_lookup._same_choseong_family("a", "b") is False
    qn = "카마"
    qj = medicine_lookup._decompose_hangul_jamo(qn)
    # ㅋ/ㄲ 은 같은 계열이라 허용 (자모 유사도 0.75 로 통과)
    assert medicine_lookup._prefix_typo_similarity(qn, qj, _cand("까마그라")) == pytest.approx(0.75)


def test_prefix_similarity_only_for_longer_candidate_and_three_letter_threshold():
    qn = "타이래"  # 3글자
    qj = medicine_lookup._decompose_hangul_jamo(qn)
    # 후보 이름이 검색어보다 길지 않으면 접두 비교 대상이 아니다
    assert medicine_lookup._prefix_typo_similarity(qn, qj, _cand("타이래")) == 0.0
    # 3글자 이상은 0.78 이상만 (타이래↔타이레 0.8333 통과)
    assert medicine_lookup._prefix_typo_similarity(qn, qj, _cand("타이레놀")) == pytest.approx(0.8333, abs=1e-3)


@pytest.mark.parametrize(
    "word, candidate_norm",
    [
        ("무릎", "무릎보호대"),        # 실제 판매 상품이 있지만 증상·부위 단어
        ("비만", "비판텐"),            # 자모 유사도 0.8 이지만 일반 명사
        ("어른", "어린이용"),          # 대상어
        ("다이어트", "다이어트약올리스타트120mg"),
        ("탈모", "탈모약fpecia"),
        ("감기", "감기조제약"),
        ("임신", "임신테스트기"),
        ("성인", "성인마스크"),
    ],
)
def test_prefix_similarity_guard_blocks_general_words(word, candidate_norm):
    qj = medicine_lookup._decompose_hangul_jamo(word)
    assert medicine_lookup._prefix_typo_similarity(word, qj, _cand(candidate_norm)) == 0.0


def test_find_typo_suggestions_skips_known_unavailable_and_prescription_medicines(real_menu_dk):
    parsed = medicine_lookup.parse_medicine_query("졸피뎀")
    assert parsed is not None
    assert medicine_lookup._find_typo_suggestions(parsed, real_menu_dk) == []
    parsed = medicine_lookup.parse_medicine_query("타미플루")
    if parsed is not None:
        assert medicine_lookup._find_typo_suggestions(parsed, real_menu_dk) == []


def test_same_suggestion_name_dedupe_for_variant_product_names(real_menu_dk):
    """'카마그라' → '까마그라' 한 개만 (까마그라 100mg·젤리 등을 두 번째 후보로 나열하지 않는다)."""
    parsed = medicine_lookup.parse_medicine_query("카마그라")
    suggestions = medicine_lookup._find_typo_suggestions(parsed, real_menu_dk)
    assert [s["product_name"] for s in suggestions] == ["까마그라"]
    assert medicine_lookup._is_same_suggestion_name({"norm": "까마그라100mg"}, {"norm": "까마그라"}) is True
    assert medicine_lookup._is_same_suggestion_name({"norm": "까마그라"}, {"norm": "비아그라"}) is False


def test_prefix_typo_full_flow_confirm_guides_category(client, ai_off_default, install_fake, real_menu_dk):
    """'헤머 있나요?' → '혹시 해머캔디 말씀하시나요?' → '네' → 해머캔디 카테고리 안내."""
    fake = install_fake([])
    sid = "prefix-confirm-0001"
    first = _post(client, "헤머 있나요?", sid)
    assert first["code"] == "medicine_lookup_did_you_mean"
    assert first["suggestion"]["product_name"] == "해머캔디"
    assert first["suggestion"]["category_name"] == "남성전용/ 탈모약/금연패치"

    data = _post(client, "네", sid)
    assert data["code"] == "medicine_typo_confirmed"
    assert data["reply"] == "네! 해머캔디는 전체메뉴보기 → 남성전용/ 탈모약/금연패치 카테고리에서 확인하실 수 있어요."
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
