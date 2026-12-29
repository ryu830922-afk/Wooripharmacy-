# -*- coding: utf-8 -*-
"""오타 약명 제안 — 배달K 등록 전체 602개 상품(숨김·준비중·품절 포함) 인덱싱 (2026-12-29 연욱님 신고).

연욱님 피드백:
- "이소티넌 있나요" → "해당 약은 저희 약국에 없습니다."
- "혹시 이소티논 말씀하시나요?" / "물어봐야지"

원인:
- 배달K shop 7537에 '이소티논 10mg 100캡슐'(id 2150518)이 등록돼 있으나
  is_display=false · is_order=false · 준비중 · stock=0 상태다.
- `_menu_suggestion_candidates()` 가 판매 중 상품만 인덱싱해서 숨김/준비중 상품 64개가
  오타 제안 후보에서 빠져 있었다.

수정:
- 오타 제안 후보에 배달K 전체 상품(602개)을 넣고, 같은 이름·카테고리의 판매 중 상품이 있으면 그쪽을 우선한다.
- 주문할 수 없는 상품(준비중·품절·판매중지)을 '네'로 확인하면 상태를 안내하고 직원 대기로 올린다.

검증은 2026-12-29 실제 배달K(shop 7537) product-search-v2 전체 스냅샷 602개를 그대로 쓴다
(tests/fixtures/deliveryk_menu_all_20261229.json).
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

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "deliveryk_menu_all_20261229.json"
PRESCRIPTION_MESSAGE = "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."
ISO_CATEGORY = "멀미/구충제/피지조절/다이어트약/치약"


class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump(self, exclude_none: bool = True) -> dict:
        return {"type": "text", "text": self.text}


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
    calls: list[tuple] = []

    def _fake_push_admin(*args, **kwargs):
        calls.append((args, kwargs))
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_admin", _fake_push_admin)
    return calls


def _compact_name(text: str) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


class _AllMenuDeliveryK:
    """2026-12-29 실제 배달K(shop 7537) 전체 상품 602개(숨김·준비중 64개 포함) 가짜 배달K.

    search_products 는 실제 배달K 검색처럼 숨김 상품도 포함한 상품명 부분 일치로 응답한다.
    """

    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.categories = [
            {"id": str(c["id"]), "name": c["name"], "description": "", "is_hidden": bool(c.get("is_hidden"))}
            for c in data["categories"]
        ]
        self.products = [dict(p) for p in data["products"]]

    def get_categories(self):
        return {"categories": [dict(c) for c in self.categories]}

    def get_all_products(self):
        return {"products": [dict(p) for p in self.products]}, 0.0, False

    def search_products(self, query, limit=10, *, with_description=True):
        q = _compact_name(query)
        items = []
        if q:
            for product in self.products:
                if q not in _compact_name(product["name"]):
                    continue
                status = "판매중지" if product.get("is_display") is False else "판매중"
                if status == "판매중" and product.get("is_stock") and int(product.get("stock") or 0) <= 0:
                    status = "품절"
                item = dict(product)
                item.update({
                    "status": status,
                    "in_stock": status == "판매중",
                    "is_sold_out": status == "품절",
                    "orderable_now": bool(product.get("is_order")),
                    "category_name": product.get("category") or "",
                })
                items.append(item)
                if len(items) >= limit:
                    break
        return {"items": items}

    def get_product_detail(self, product_id):
        return {"description": ""}

    def get_menu_description(self, product_id):
        return ""


@pytest.fixture()
def all_menu_dk(monkeypatch):
    dk = _AllMenuDeliveryK()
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


def test_fixture_is_real_full_menu_snapshot_with_hidden_products():
    dk = _AllMenuDeliveryK()
    assert len(dk.products) == 602
    hidden = [p for p in dk.products if p.get("is_display") is False or p.get("is_order") is False]
    assert len(hidden) == 64
    iso = [p for p in dk.products if "이소티논" in p["name"]]
    assert len(iso) == 1
    assert iso[0]["id"] == "2150518"
    assert iso[0]["is_display"] is False and iso[0]["is_order"] is False
    assert iso[0]["is_order_label"] == "준비중" and iso[0]["stock"] == 0


# ---------------------------------------------------------------------------
# 1) 핵심 신고 — '이소티넌 있나요?' → '혹시 이소티논 말씀하시나요?'
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected_reply",
    [
        ("이소티넌 있나요", "혹시 이소티논 말씀하시나요?"),
        ("이소티넌 있나요?", "혹시 이소티논 말씀하시나요?"),
        ("이소티넌", "혹시 이소티논 말씀하시나요?"),
        ("이소티눈 있나요?", "혹시 이소티논 말씀하시나요?"),
    ],
)
def test_isotonin_typo_suggests_hidden_preparing_product(
    client, ai_off_default, install_fake, all_menu_dk, text, expected_reply
):
    fake = install_fake([])
    sid = "alltypo-iso-" + str(abs(hash(text)) % 1000000)
    data = _post(client, text, sid)

    assert data["code"] == "medicine_lookup_did_you_mean", f"{text!r} → {data.get('reply')!r}"
    assert data["reply"] == expected_reply
    assert data["needs_staff"] is False
    assert data["medicine_lookup"] is True and data["medicine_lookup_found"] is False
    assert data["suggestions"][0]["product_name"] == "이소티논"
    assert data["suggestions"][0]["category_name"] == ISO_CATEGORY
    assert data["suggestions"][0]["availability"] == "준비중"
    assert fake.messages.calls == []


def test_exact_isotonin_lookup_currently_returns_category_guide(client, ai_off_default, install_fake, all_menu_dk):
    """정확 검색 '이소티논 있나요?' — 실제 배달K 검색이 숨김 상품을 찾아 기존처럼 카테고리 안내를 돌려준다."""
    fake = install_fake([])
    data = _post(client, "이소티논 있나요?", "alltypo-exact-iso")

    assert data["code"] == "medicine_lookup_found"
    assert ISO_CATEGORY in data["reply"]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_hidden_suggestion_confirm_reports_preparing_and_connects_staff(
    client, ai_off_default, install_fake, all_menu_dk, admin_pushes
):
    fake = install_fake([])
    sid = "alltypo-iso-confirm"
    first = _post(client, "이소티넌 있나요?", sid)
    assert first["code"] == "medicine_lookup_did_you_mean"
    pushes_before = len(admin_pushes)
    unread_before = int(server.chat_session_store.get_session(sid)["unread_by_staff"] or 0)

    data = _post(client, "네", sid)
    assert data["code"] == "medicine_typo_confirmed"
    assert data["reply"] == (
        "네! 이소티논은 현재 준비중이라 지금 주문하실 수 없어요. 필요하시면 직원에게 문의해 주세요."
    )
    assert data["needs_staff"] is True
    assert fake.messages.calls == []
    assert len(admin_pushes) == pushes_before + 1
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert int(session["unread_by_staff"] or 0) == unread_before + 1


# ---------------------------------------------------------------------------
# 2) 64개 숨김/준비중 상품 전체가 오타 제안 후보에 포함되는지
# ---------------------------------------------------------------------------

def _hidden_products() -> list[dict]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [p for p in data["products"] if p.get("is_display") is False or p.get("is_order") is False]


def test_all_64_hidden_products_are_represented_in_suggestion_candidates(all_menu_dk):
    candidates = medicine_lookup._menu_suggestion_candidates(all_menu_dk)
    hidden = _hidden_products()
    assert len(hidden) == 64

    def _covered(product: dict) -> bool:
        pid = str(product["id"])
        if any(c["product_id"] == pid for c in candidates):
            return True
        # 같은 이름·카테고리의 판매 중 상품이 후보로 있으면 그 이름으로 제안된다
        display = medicine_lookup._clean_display_name(product["name"]) or product["name"]
        category_norm = medicine_lookup._normalize_name(product.get("category") or "")
        for variant, _is_brand in medicine_lookup._suggestion_variants(display):
            norm = medicine_lookup._normalize_name(variant)
            if any(c["norm"] == norm and medicine_lookup._normalize_name(c["category"]) == category_norm for c in candidates):
                return True
        return False

    missing = [p["name"] for p in hidden if not _covered(p)]
    assert missing == []

    unavailable = [c for c in candidates if c.get("availability")]
    # 숨김 상품 중 판매 중 상품과 이름이 겹치지 않는 58개는 '준비중' 후보로 직접 들어간다
    hidden_ids = {str(p["id"]) for p in hidden}
    assert len({c["product_id"] for c in unavailable if c["product_id"] in hidden_ids}) >= 55
    assert all(c["availability"] == "준비중" for c in unavailable if c["product_id"] in hidden_ids)


@pytest.mark.parametrize(
    "text, expected_name",
    [
        ("이소티눈 있나요?", "이소티논"),
        ("니코레타 있나요?", "니코레트"),
        ("마운자루 있나요?", "마운자로"),
    ],
)
def test_other_hidden_product_typos_are_also_suggested(
    client, ai_off_default, install_fake, all_menu_dk, text, expected_name
):
    fake = install_fake([])
    data = _post(client, text, "alltypo-hidden-" + str(abs(hash(text)) % 1000000))

    assert data["code"] == "medicine_lookup_did_you_mean", f"{text!r} → {data.get('reply')!r}"
    assert data["reply"].startswith(f"혹시 {expected_name}")
    assert data["suggestions"][0]["product_name"] == expected_name
    assert fake.messages.calls == []


def test_on_sale_product_preferred_over_hidden_duplicate(all_menu_dk):
    """같은 이름·카테고리에 판매 중 상품이 있으면 준비중 상품보다 판매 중 상품을 제안한다."""
    parsed = medicine_lookup.parse_medicine_query("바셀론 있나요?")
    suggestions = medicine_lookup._find_typo_suggestions(parsed, all_menu_dk)
    assert suggestions
    # 바셀린: 판매 중 상품(14501…)이 있고 숨김 '바셀린 Vaseline 100ml'도 있다 → 판매 중 후보를 쓰므로 availability 없음
    assert suggestions[0]["product_name"] == "바셀린"
    assert "availability" not in suggestions[0]


# ---------------------------------------------------------------------------
# 3) 오탐 0건 — 일상어·증상어·대화어·일반 명사
# ---------------------------------------------------------------------------

FALSE_POSITIVE_TEXTS = [
    "네", "감사합니다", "안녕하세요", "영업시간", "배달비", "좋아요",
    "졸피뎀", "졸피뎀 있나요?", "독감약", "독감약 있나요?", "코로나약", "코로나약 있나요?",
    "감기", "두통", "복통", "알러지", "피부", "어린이", "성인", "약국",
    "처방전", "주문", "취소", "무릎", "비만", "어른", "임신", "아이",
    "배달료", "최소주문", "주차", "휴무", "직원연결", "영수증", "예약", "병원",
    "조제약", "증상", "추천", "가격", "파스", "소화제", "기침해요", "설사해요",
    "배고파요", "배송 언제 와요?", "영업시간 알려줘", "감기 몸살이 심해요",
    "크립토나이트 있나요?", "아무거나 있나요?", "없는약12345 있나요?", "없는신약정",
    "크립토나이트", "아무거나", "없는약12345",
]


@pytest.mark.parametrize("text", FALSE_POSITIVE_TEXTS)
def test_no_false_typo_suggestion_with_full_602_products(client, ai_off_default, install_fake, all_menu_dk, text):
    fake = install_fake([])
    data = _post(client, text, "alltypo-fp")

    assert data.get("code") != "medicine_lookup_did_you_mean", f"{text!r} → {data.get('reply')!r}"
    assert "혹시" not in str(data.get("reply") or ""), f"{text!r} → {data.get('reply')!r}"
    assert "suggestions" not in data
    assert fake.messages.calls == []


# ---------------------------------------------------------------------------
# 4) 기존 규칙 회귀 — 판매 중 상품 접두·전체 오타 제안 / 처방 안내 / 미보유 안내
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected_reply, expected_name",
    [
        ("헤머 있나요?", "혹시 해머캔디 말씀하시나요?", "해머캔디"),
        ("카마그라", "혹시 까마그라 말씀하시나요?", "까마그라"),
        ("라마실", "혹시 라미실 말씀하시나요?", "라미실"),
        ("테라프루", "혹시 테라플루 말씀하시나요?", "테라플루"),
    ],
)
def test_existing_on_sale_typo_suggestions_unchanged(
    client, ai_off_default, install_fake, all_menu_dk, text, expected_reply, expected_name
):
    fake = install_fake([])
    data = _post(client, text, "alltypo-reg-" + str(abs(hash(text)) % 1000000))

    assert data["code"] == "medicine_lookup_did_you_mean"
    assert data["reply"] == expected_reply
    assert data["suggestions"][0]["product_name"] == expected_name
    assert "availability" not in data["suggestions"][0]
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


@pytest.mark.parametrize("text", ["독감약 있나요?", "코로나약 있나요?", "독감조제약 있나요?", "코로나조제약 있나요?"])
def test_prescription_required_queries_unchanged(client, ai_off_default, install_fake, all_menu_dk, text):
    fake = install_fake([])
    data = _post(client, text, "alltypo-rx-" + str(abs(hash(text)) % 1000000))

    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == PRESCRIPTION_MESSAGE
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_zolpidem_still_not_found_without_suggestion(client, ai_off_default, install_fake, all_menu_dk):
    fake = install_fake([])
    data = _post(client, "졸피뎀 있나요?", "alltypo-zolpidem")

    assert data["code"] == "medicine_lookup_not_found"
    assert data["reply"] == "해당 약은 저희 약국에 없습니다."
    assert "suggestions" not in data
    assert fake.messages.calls == []


def test_on_sale_suggestion_confirm_still_guides_category(
    client, ai_off_default, install_fake, all_menu_dk, admin_pushes
):
    fake = install_fake([])
    sid = "alltypo-onsale-confirm"
    first = _post(client, "헤머 있나요?", sid)
    assert first["code"] == "medicine_lookup_did_you_mean"
    pushes_before = len(admin_pushes)

    data = _post(client, "네", sid)
    assert data["code"] == "medicine_typo_confirmed"
    assert data["reply"] == "네! 해머캔디는 전체메뉴보기 → 남성전용/ 탈모약/금연패치 카테고리에서 확인하실 수 있어요."
    assert data["needs_staff"] is False
    assert len(admin_pushes) == pushes_before
    assert fake.messages.calls == []
