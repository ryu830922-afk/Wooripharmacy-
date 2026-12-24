# -*- coding: utf-8 -*-
"""📝 기사 공유 화면 맡겨주세요(leave_at_door) 배지 — 고객 추가 요청 메모를 베트남어로.

연욱님 요청(2026-12-24):
"문앞/맡기기 아니고 손님이 추가요청메모에 리셉션이나 경비실 이렇게 적어두면 문앞/맡기기 대신
 요청사항 메모 표시하고 요청사항 메모 없으면 맡겨주세요로 표시해줘 베트남 배달기사가 볼거니깐
 베트남어로 표시해줘"

- /api/driver/{order_id}: note(고객 추가 요청 메모 — '[수령: ...]' 줄 제외) · note_vi(베트남어) 노출
- driver.html: 보라색 배지가
    · 메모 있음 → '📝 {note_vi}' (원문 한글은 작게 함께, 번역과 다를 때만)
    · 메모 없음 → '📦 Hãy để hàng lại · 맡겨주세요'
  (예전 '문 앞/맡기기 · Để hàng tại cửa / lễ tân' 문구는 완전히 제거)
"""

from __future__ import annotations

import re

import pytest

import delivery_note_i18n as note_i18n


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "handoff_type": "leave_at_door",
        "room_number": "Block A",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _driver_summary(client, tmp_store, order_id):
    token = tmp_store.get_order(order_id)["driver_token"]
    resp = client.get(f"/api/driver/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    assert "no-store" in resp.headers.get("cache-control", "")
    return resp.json()["order"]


def _driver_html(client):
    resp = client.get("/driver/WR-20261224-003", params={"token": "abc"})
    assert resp.status_code == 200, resp.text
    return resp.text


def _block(html, start, end):
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


@pytest.fixture(autouse=True)
def _clear_note_translation_cache():
    note_i18n.clear_translation_cache()
    yield
    note_i18n.clear_translation_cache()


# ---------------------------------------------------------------------------
# 1. /api/driver/{order_id} — note(고객 메모) · note_vi(베트남어)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "note, expected_vi",
    [
        ("", ""),
        ("경비실에 맡겨주세요", "Vui lòng để hàng tại phòng bảo vệ"),
        ("리셉션에 맡겨주세요", "Vui lòng để hàng tại lễ tân"),
        ("택배 보관함에 부탁드립니다", "Vui lòng để hàng tại tủ giao hàng"),
        ("Vui lòng để hàng tại lễ tân", "Vui lòng để hàng tại lễ tân"),
        ("리셉션이나 경비실", "Lễ tân hoặc phòng bảo vệ"),
    ],
)
def test_driver_api_exposes_customer_note_and_vietnamese_note(
    client, tmp_store, stub_dk, note, expected_vi
):
    created = _create(client, note=note)
    order_id = created["order_id"]
    # 주문에 저장된 원본 note 에는 서버가 붙인 [수령: ...] 줄이 함께 들어 있다
    assert "[수령:" in created["order"]["note"]
    summary = _driver_summary(client, tmp_store, order_id)
    assert summary["handoff_type"] == "leave_at_door"
    assert summary["note"] == note
    assert "[수령:" not in summary["note"]
    assert summary["note_vi"] == expected_vi


def test_driver_location_response_carries_note_and_note_vi(client, tmp_store, stub_dk):
    created = _create(client, note="경비실에 맡겨주세요")
    order_id = created["order_id"]
    token = tmp_store.get_order(order_id)["driver_token"]
    loc = client.post(
        f"/api/driver/{order_id}/location", json={"token": token, "lat": 10.73, "lng": 106.71}
    )
    assert loc.status_code == 200, loc.text
    summary = loc.json()["order"]
    assert summary["note"] == "경비실에 맡겨주세요"
    assert summary["note_vi"] == "Vui lòng để hàng tại phòng bảo vệ"


def test_driver_api_direct_order_note_strips_handoff_prefix(client, tmp_store, stub_dk):
    created = _create(client, handoff_type="direct", room_number="", note="잔돈 필요해요")
    summary = _driver_summary(client, tmp_store, created["order_id"])
    assert summary["handoff_type"] == "direct"
    assert summary["note"] == "잔돈 필요해요"
    assert "[수령:" not in summary["note"]
    assert summary["note_vi"] == "Cần tiền lẻ"


# ---------------------------------------------------------------------------
# 2. 결정론적 번역 규칙 (delivery_note_i18n)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "ko, vi",
    [
        ("경비실에 맡겨주세요", "Vui lòng để hàng tại phòng bảo vệ"),
        ("리셉션에 맡겨주세요", "Vui lòng để hàng tại lễ tân"),
        ("프론트에 맡겨주세요", "Vui lòng để hàng tại lễ tân"),
        ("로비에 맡겨주세요", "Vui lòng để hàng tại lễ tân"),
        ("택배 보관함에 부탁드립니다", "Vui lòng để hàng tại tủ giao hàng"),
        ("보관함에 맡겨주세요", "Vui lòng để hàng tại tủ giao hàng"),
        ("문 앞에 놔주세요", "Vui lòng để hàng trước cửa"),
        ("문앞", "Trước cửa"),
        ("집 앞에 두고 가세요", "Vui lòng để hàng trước cửa"),
        ("현관 앞에 두고 가세요", "Vui lòng để hàng trước cửa chính"),
        ("현관", "Cửa chính"),
        ("1층 우편함에 넣어주세요", "Vui lòng để hàng vào hộp thư tầng 1"),
        ("우편함", "Hộp thư"),
        ("1층", "Tầng 1"),
        ("리셉션이나 경비실", "Lễ tân hoặc phòng bảo vệ"),
        ("리셉션이나 경비실에 맡겨주세요", "Vui lòng để hàng tại lễ tân hoặc phòng bảo vệ"),
        ("경비실", "Phòng bảo vệ"),
        ("도착시 연락주세요", "Vui lòng liên hệ khi đến nơi"),
        ("도착하면 전화주세요", "Vui lòng gọi điện khi đến nơi"),
        ("전화주세요", "Vui lòng gọi điện"),
        ("연락주세요", "Vui lòng liên hệ"),
        ("벨 누르지 마세요", "Không bấm chuông"),
        ("초인종 x", "Không bấm chuông"),
        ("노크하지 마세요", "Không gõ cửa"),
        ("잔돈 필요해요", "Cần tiền lẻ"),
        ("잔돈", "Tiền lẻ"),
        ("문 열어주세요", "Vui lòng mở cửa"),
        ("맡겨주세요", "Vui lòng để hàng lại"),
        ("부탁드립니다", "Vui lòng để hàng lại"),
        ("놔주세요", "Vui lòng để hàng lại"),
        ("두고 가세요", "Vui lòng để hàng lại"),
        ("경비실에 맡겨주세요 / 택배 보관함에 부탁드립니다",
         "Vui lòng để hàng tại phòng bảo vệ · Vui lòng để hàng tại tủ giao hàng"),
        ("도착시 연락주세요. 벨 누르지 마세요.", "Vui lòng liên hệ khi đến nơi · Không bấm chuông"),
        ("경비실에 맡기지 마세요", "Đừng để hàng tại phòng bảo vệ"),
    ],
)
def test_translate_delivery_note_vi_rules(ko, vi):
    assert note_i18n.translate_delivery_note_vi(ko) == vi


def test_translate_delivery_note_vi_keeps_vietnamese_or_english_as_is():
    assert note_i18n.translate_delivery_note_vi("Giao cho lễ tân giúp em") == "Giao cho lễ tân giúp em"
    assert note_i18n.translate_delivery_note_vi("Leave at reception") == "Leave at reception"
    assert note_i18n.translate_delivery_note_vi("") == ""
    assert note_i18n.translate_delivery_note_vi(None) == ""


def test_customer_request_note_strips_only_server_handoff_line():
    assert note_i18n.customer_request_note(
        "[수령: 맡겨주세요 / 방·호실: I동 502호]\n경비실에 맡겨주세요"
    ) == "경비실에 맡겨주세요"
    assert note_i18n.customer_request_note("[수령: 맡겨주세요 / 방·호실: I동 502호]") == ""
    assert note_i18n.customer_request_note("[수령: 직접 받을게요]\n잔돈 필요해요") == "잔돈 필요해요"
    assert note_i18n.customer_request_note("경비실에 맡겨주세요") == "경비실에 맡겨주세요"
    assert note_i18n.customer_request_note("") == ""
    assert note_i18n.customer_request_note(None) == ""


# ---------------------------------------------------------------------------
# 3. 규칙으로 못 옮긴 한글 → 선택적 AI 번역(캐시 · 실패 폴백 · 테스트는 오프라인)
# ---------------------------------------------------------------------------

def test_ai_fallback_translates_remaining_hangul_and_caches(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    def fake_call(text):
        calls.append(text)
        return "Bé uống thuốc nhé"

    monkeypatch.setattr(note_i18n, "_call_anthropic_vi", fake_call)
    assert note_i18n.translate_delivery_note_vi("아이 약이에요") == "Bé uống thuốc nhé"
    # 폴링으로 다시 불려도 API 를 또 부르지 않는다(메모리 캐시)
    assert note_i18n.translate_delivery_note_vi("아이 약이에요") == "Bé uống thuốc nhé"
    assert calls == ["아이 약이에요"]


def test_ai_fallback_failure_falls_back_and_does_not_retry(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    def failing_call(text):
        calls.append(text)
        return ""

    monkeypatch.setattr(note_i18n, "_call_anthropic_vi", failing_call)
    assert note_i18n.translate_delivery_note_vi("아이 약이에요") == "아이 약이에요"
    assert note_i18n.translate_delivery_note_vi("아이 약이에요") == "아이 약이에요"
    assert len(calls) == 1


def test_ai_result_with_hangul_is_rejected(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(note_i18n, "_call_anthropic_vi", lambda text: "아직 한국어")
    assert note_i18n.translate_delivery_note_vi("아이 약이에요") == "아이 약이에요"


def test_ai_not_called_when_rule_translation_is_complete(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []
    monkeypatch.setattr(
        note_i18n, "_call_anthropic_vi", lambda text: calls.append(text) or "SHOULD NOT USE"
    )
    assert note_i18n.translate_delivery_note_vi("경비실에 맡겨주세요") == "Vui lòng để hàng tại phòng bảo vệ"
    assert calls == []


def test_ai_not_called_without_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    calls = []
    monkeypatch.setattr(
        note_i18n, "_call_anthropic_vi", lambda text: calls.append(text) or "SHOULD NOT USE"
    )
    assert note_i18n.translate_delivery_note_vi("아이 약이에요") == "아이 약이에요"
    assert calls == []


# ---------------------------------------------------------------------------
# 4. 기사 화면(HTML) — 예전 '문 앞/맡기기' 배지 제거 + 베트남어 메모 배지
# ---------------------------------------------------------------------------

def test_driver_html_removes_old_generic_handoff_badge(client):
    html = _driver_html(client)
    assert "문 앞/맡기기" not in html
    assert "Để hàng tại cửa / lễ tân" not in html
    assert ".handoff-banner-main {" in html
    assert ".handoff-banner-sub {" in html


def test_driver_html_badge_shows_vietnamese_note_with_korean_subtitle(client):
    html = _driver_html(client)
    helpers = _block(html, "function handoffNote() {", "function renderHandoffBadge() {")
    assert 'String((order && order.note) || "").trim()' in helpers
    assert 'String((order && order.note_vi) || "").trim()' in helpers
    assert "return vi || handoffNote();" in helpers
    fn = _block(html, "function renderHandoffBadge() {", "var lastPhotoThumbsKey")
    assert "if (!isLeaveAtDoor()) {" in fn
    assert 'main.textContent = "📝 " + noteVi;' in fn
    assert 'if (noteVi !== note) {' in fn
    assert 'sub.className = "handoff-banner-sub";' in fn
    assert "sub.textContent = note;" in fn
    assert 'main.textContent = "📦 Hãy để hàng lại · 맡겨주세요";' in fn
    render = _block(html, "function renderOrder() {", "// 📷 도착 위치 사진 목록(최대 2장)")
    assert "renderHandoffBadge();" in render


def test_driver_html_inline_js_parses_with_esprima_handoff_note(client):
    esprima = pytest.importorskip("esprima")
    html = _driver_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
