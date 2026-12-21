# -*- coding: utf-8 -*-
"""상품 카드 클릭 → 복용법·약 설명 모달.

- GET /api/product/{product_id}/guide : 배달K 상세 + Claude 생성 약 설명(+폴백) + 메모리 캐시
- /chat HTML : #productGuideModal · .pcard 클릭 핸들러 · /guide 호출
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import ai_chat
import server
from conftest import StubDeliveryK


# ---------------------------------------------------------------------------
# 가짜 Anthropic SDK
# ---------------------------------------------------------------------------

class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeMessages:
    def __init__(self, result: str = "", exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(
            content=[_TextBlock(self.result)],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=10),
        )


class _FakeAnthropic:
    def __init__(self, result: str = "", exc: Exception | None = None) -> None:
        self.messages = _FakeMessages(result, exc)


@pytest.fixture()
def fake_claude(monkeypatch):
    def _install(
        result: str = "• 효능·효과: 해열·진통제입니다.\n• 복용법: 성인 1회 1~2정, 4시간 이상 간격\n• 주의사항: 위장 장애가 있으면 식후 복용하세요.",
        *,
        exc: Exception | None = None,
        api_key: str = "sk-ant-test-key",
    ) -> _FakeAnthropic:
        fake = _FakeAnthropic(result, exc)
        monkeypatch.setenv("ANTHROPIC_API_KEY", api_key)
        monkeypatch.delenv("CLAUDE_MODEL", raising=False)
        monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
        server.chat_service.reset_client()
        return fake

    return _install


# ---------------------------------------------------------------------------
# 성공 · 캐시
# ---------------------------------------------------------------------------

def test_product_guide_returns_generated_guide_and_caches(client, stub_dk, fake_claude):
    fake = fake_claude()
    resp = client.get("/api/product/101/guide")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["product"]["id"] == "101"
    assert data["product"]["name"] == "타이레놀 500mg"
    assert data["product"]["category_name"] == "진통해열/소염제"
    assert data["product"]["price_vnd"] == 15000
    assert data["description"] == "해열·진통제"
    assert data["guide"].startswith("• 효능·효과")
    assert data["cached"] is False

    # Claude 호출: 짧은 시스템 프롬프트(효능·복용법·주의사항·조제약) + 상품 정보
    assert len(fake.messages.calls) == 1
    call = fake.messages.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    for keyword in ("효능·효과", "복용법", "주의사항", "조제약", "매장 안내"):
        assert keyword in call["system"]
    prompt = call["messages"][0]["content"]
    assert "타이레놀 500mg" in prompt
    assert "진통해열/소염제" in prompt
    assert "해열·진통제" in prompt

    # 동일 product_id 재요청 → 서버 메모리 캐시 즉시 반환 (배달K·Claude 재호출 없음)
    again = client.get("/api/product/101/guide").json()
    assert again["ok"] is True
    assert again["guide"] == data["guide"]
    assert again["cached"] is True
    assert [c[0] for c in stub_dk.calls].count("get_product_detail") == 1
    assert len(fake.messages.calls) == 1


def test_product_guide_prompt_marks_compounded_product_and_options(client, stub_dk, fake_claude):
    fake = fake_claude("• 효능·효과: 감기 조제약\n• 복용법: 약사 안내대로\n• 주의사항: 약사에게 확인")
    data = client.get("/api/product/201/guide").json()
    assert data["ok"] is True
    assert data["product"]["id"] == "201"
    assert data["guide"].startswith("• 효능·효과")
    prompt = fake.messages.calls[0]["messages"][0]["content"]
    assert "조제약" in prompt
    assert "약물 알러지" in prompt  # options_summary 가 프롬프트에 실린다


def test_product_guide_cache_is_capped_and_evicts_oldest(client, stub_dk, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # 기본 상한은 500개
    assert server._PRODUCT_GUIDE_CACHE_MAX == 500
    monkeypatch.setattr(server, "_PRODUCT_GUIDE_CACHE_MAX", 2)
    assert client.get("/api/product/101/guide").json()["cached"] is False
    assert client.get("/api/product/102/guide").json()["cached"] is False
    assert len(server._PRODUCT_GUIDE_CACHE) == 2
    assert client.get("/api/product/101/guide").json()["cached"] is True
    # 세 번째 상품을 넣으면 가장 먼저 들어온 항목이 밀려난다 (최대 500개와 같은 동작)
    assert client.get("/api/product/201/guide").json()["cached"] is False
    assert len(server._PRODUCT_GUIDE_CACHE) == 2
    assert "101" not in server._PRODUCT_GUIDE_CACHE
    assert "201" in server._PRODUCT_GUIDE_CACHE


# ---------------------------------------------------------------------------
# 폴백 (API 키 없음 · 호출 실패)
# ---------------------------------------------------------------------------

def test_product_guide_without_api_key_falls_back_to_description_and_category(client, stub_dk, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    server.chat_service.reset_client()
    resp = client.get("/api/product/101/guide")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    guide = data["guide"]
    assert "해열·진통제" in guide  # 배달K description
    assert "진통" in guide  # 카테고리 기반 기본 안내
    assert "• 복용법" in guide and "약사" in guide
    assert "• 주의사항" in guide


def test_product_guide_fallback_for_compounded_guides_pharmacist_check(client, stub_dk, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    server.chat_service.reset_client()
    data = client.get("/api/product/201/guide").json()
    assert data["ok"] is True
    guide = data["guide"]
    assert "조제약" in guide
    assert "약사" in guide and "증상" in guide
    assert "옵션 선택" in guide
    assert "• 주의사항" in guide


def test_product_guide_falls_back_when_claude_raises(client, stub_dk, fake_claude):
    fake_claude(exc=RuntimeError("anthropic boom"))
    resp = client.get("/api/product/101/guide")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert "해열·진통제" in data["guide"]
    assert "• 주의사항" in data["guide"]


def test_product_guide_falls_back_when_claude_returns_empty(client, stub_dk, fake_claude):
    fake_claude("   ")
    data = client.get("/api/product/101/guide").json()
    assert data["ok"] is True
    assert "해열·진통제" in data["guide"]
    assert "약사" in data["guide"]


# ---------------------------------------------------------------------------
# 오류 처리
# ---------------------------------------------------------------------------

def test_product_guide_unknown_product_returns_404(client, stub_dk, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    resp = client.get("/api/product/999999/guide")
    assert resp.status_code == 404
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "not_found"
    assert "찾을 수 없습니다" in data["error"]


@pytest.mark.parametrize("product_id", ["abc", "12x3", "1" * 21])
def test_product_guide_rejects_bad_product_id(client, stub_dk, product_id):
    resp = client.get(f"/api/product/{product_id}/guide")
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "bad_product_id"


def test_product_guide_deliveryk_failure_returns_502(client, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = client.get("/api/product/101/guide")
    assert resp.status_code == 502
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "deliveryk_error"


# ---------------------------------------------------------------------------
# /chat HTML — 모달 요소 · 클릭 핸들러
# ---------------------------------------------------------------------------

def test_chat_page_has_product_guide_modal(client):
    html = client.get("/chat").text
    # 모달 요소
    assert 'id="productGuideModal"' in html
    assert 'role="dialog"' in html and 'aria-modal="true"' in html and 'aria-labelledby="pgTitle"' in html
    for node_id in ("pgThumb", "pgCat", "pgTitle", "pgPrice", "pgDesc", "pgDescWrap", "pgGuide", "pgAdd", "pgClose", "pgCloseBtn"):
        assert f'id="{node_id}"' in html, node_id
    assert "복용법 및 약 설명" in html
    assert "로딩 중..." in html
    assert "ℹ️ 복용법 보기" in html
    assert "🛒 장바구니 담기" in html
    assert "옵션 선택 · 장바구니 담기" in html
    # 서버 API 호출
    assert 'fetch("/api/product/" + encodeURIComponent(p.id) + "/guide")' in html
    # 커서 포인터 (사진·상품명)
    assert ".pcard .thumb, .pcard .pname { cursor: pointer; }" in html
    # 닫기: X · 배경 클릭 · Esc
    assert '$("pgClose").addEventListener("click", closeProductGuide);' in html
    assert '$("pgCloseBtn").addEventListener("click", closeProductGuide);' in html
    assert '$("pgAdd").addEventListener("click", addFromProductGuide);' in html
    assert '$("productGuideModal").addEventListener("click", (ev) => { if (ev.target === $("productGuideModal")) closeProductGuide(); });' in html
    assert "else if (productGuide) closeProductGuide();" in html
    # 모달 동작 함수
    assert "function openProductGuide(p)" in html
    assert "function closeProductGuide()" in html
    assert "function addFromProductGuide()" in html
    assert "function renderProductGuide(p)" in html
    assert "function renderGuideAddButton(p)" in html
    # '🛒 장바구니 담기' → 옵션 상품은 옵션 선택 모달로, 일반 상품은 바로 담기
    add_fn = html[html.index("function addFromProductGuide()"):html.index("// ---- chat send ----")]
    assert "openOptionPicker(p, null);" in add_fn
    assert "addProductDirect(p);" in add_fn
    assert "closeProductGuide();" in add_fn


def test_chat_product_card_thumb_and_name_open_guide_but_add_button_does_not(client):
    html = client.get("/chat").text
    start = html.index("function buildProductCard(p)")
    end = html.index("// ---- 옵션 (증상 체크", start)
    card_js = html[start:end]
    # 사진(.thumb) · 상품명(.name.pname) · 힌트(.guide-hint) 모두 openProductGuide(p) 를 호출
    assert 'el("div", "name pname", p.name || "상품")' in card_js
    assert 'el("button", "guide-hint", "ℹ️ 복용법 보기")' in card_js
    assert card_js.count("openProductGuide(p)") >= 3
    assert 'guideHint.addEventListener("click", () => openProductGuide(p));' in card_js
    # 카드 전체가 아니라 사진·이름·힌트에만 클릭이 붙으므로 [담기] 버튼(add-btn)으로는 모달이 열리지 않는다
    add_js = card_js[card_js.index('const btn = el("button", "add-btn")'):]
    assert "openProductGuide" not in add_js
    assert "card.addEventListener(\"click\"" not in card_js
    # 모달 열 때 로딩 표시 후 가이드/매장 안내로 교체
    open_fn = html[html.index("function openProductGuide(p)"):html.index("function closeProductGuide()")]
    assert 'guideEl.textContent = "로딩 중...";' in open_fn
    assert "data.guide" in open_fn
    assert "data.description" in open_fn
