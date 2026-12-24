# -*- coding: utf-8 -*-
"""🔗 그랩 추적 공유 문구 자동 추출 · 손님창 바로 클릭 링크 연결.

- orders.clean_tracking_url: 'Track the journey https://...' 처럼 공유 문구 전체를 붙여넣어도
  그 안의 첫 http(s) 주소만 뽑아 저장한다. 'https://exa mple.com' 같은 불완전한 주소는 계속 거부.
- /api/admin/orders/{order_id}/tracking: 새 링크가 저장되면 손님 채팅 세션에
  '🛵 실시간 배달 위치 추적 링크가 공유되었어요!\\n{url}' assistant 말풍선을 1회 저장.
  같은 링크를 다시 저장하면 중복 저장하지 않는다.
- /chat: 추적 링크 버튼(target=_blank, noopener) + 말풍선 안 https:// 주소를 DOM createElement 로 링크화.
- /admin: 저장 후 깨끗한 주소 표시 + '손님창에 보냈어요' 토스트.
"""

from __future__ import annotations

import re

import pytest

import orders as orders_mod


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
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


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _tracking_notices(client, session_id):
    return [
        m for m in _session_messages(client, session_id)
        if orders_mod.is_tracking_url_chat_message(m["text"])
    ]


# ---------------------------------------------------------------------------
# 1. clean_tracking_url — 공유 문구에서 URL 추출
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "Track the journey https://tracking.green-express.vn/abc?x=1",
            "https://tracking.green-express.vn/abc?x=1",
        ),
        (
            "Follow my Grab ride: https://tracking.green-express.vn/ride/9988",
            "https://tracking.green-express.vn/ride/9988",
        ),
        (
            "  Track the journey https://track.grab.com/abc123  ",
            "https://track.grab.com/abc123",
        ),
        (
            "Track the journey https://tracking.green-express.vn/abc.\nLink valid for 24h.",
            "https://tracking.green-express.vn/abc",
        ),
        (
            "Theo dõi hành trình: (https://tracking.green-express.vn/abc?x=1)",
            "https://tracking.green-express.vn/abc?x=1",
        ),
        (
            "<https://track.grab.com/abc>",
            "https://track.grab.com/abc",
        ),
        (
            "https://track.grab.com/abc123?foo=bar",
            "https://track.grab.com/abc123?foo=bar",
        ),
        ("", ""),
        ("   ", ""),
        (None, ""),
    ],
)
def test_clean_tracking_url_extracts_url_from_share_text(raw, expected):
    assert orders_mod.clean_tracking_url(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "javascript:alert(1)",
        "ftp://example.com/x",
        "track.grab.com/abc",
        "https://",
        "http://",
        "https://exa mple.com",
        "https://localhost/abc",
        "https://example.com/" + "a" * 600,
        "Track the journey https://exa mple.com/path",
        "그냥 공유 문구만 있고 주소가 없어요",
        "See https://example.com/" + "a" * 600,
        12345,
        ["https://x.com"],
        True,
    ],
)
def test_clean_tracking_url_still_rejects_invalid_inputs(bad):
    with pytest.raises(orders_mod.OrderError) as exc:
        orders_mod.clean_tracking_url(bad)
    assert exc.value.code == "invalid_tracking_url"
    assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# 2. 저장 API — 공유 문구 붙여넣기 → URL 저장 + 손님 채팅 말풍선 1회
# ---------------------------------------------------------------------------

def test_save_share_text_extracts_url_and_appends_one_chat_message(client, tmp_store, stub_dk):
    sid = "track-share-chat-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)

    raw = "Track the journey https://tracking.green-express.vn/abc?x=1"
    saved = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": raw})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["ok"] is True
    assert body["order"]["tracking_url"] == "https://tracking.green-express.vn/abc?x=1"
    assert body["tracking_url"] == "https://tracking.green-express.vn/abc?x=1"
    assert body["changed"] is True
    assert body["chat_notice_sent"] is True

    notices = _tracking_notices(client, sid)
    assert len(notices) == 1
    assert notices[0]["role"] == "assistant"
    assert notices[0]["text"] == (
        "🛵 실시간 배달 위치 추적 링크가 공유되었어요!\nhttps://tracking.green-express.vn/abc?x=1"
    )
    # 다른 주문 안내 말풍선에 섞여 들어가지 않는다
    assert sum(1 for m in _session_messages(client, sid) if "tracking.green-express.vn" in m["text"]) == 1


def test_saving_same_url_twice_does_not_duplicate_chat_message(client, tmp_store, stub_dk):
    sid = "track-share-dup-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    link = "https://tracking.green-express.vn/dup"

    first = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": "Track: " + link})
    assert first.status_code == 200 and first.json()["chat_notice_sent"] is True
    assert len(_tracking_notices(client, sid)) == 1

    # 같은 주소를 다시 저장(공유 문구째로 다시 붙여넣어도) → 중복 말풍선 없음
    again = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": link})
    assert again.status_code == 200, again.text
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    assert len(_tracking_notices(client, sid)) == 1

    # 다른 주소로 바꾸면 새 말풍선 1개 추가
    changed = client.post(
        f"/api/admin/orders/{order_id}/tracking",
        json={"tracking_url": "Follow my Grab ride: https://tracking.green-express.vn/next"},
    )
    assert changed.status_code == 200
    assert changed.json()["changed"] is True
    assert changed.json()["chat_notice_sent"] is True
    notices = _tracking_notices(client, sid)
    assert len(notices) == 2
    assert notices[-1]["text"].endswith("https://tracking.green-express.vn/next")

    # 빈 문자열로 삭제 → 말풍선 추가 없음
    cleared = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": ""})
    assert cleared.status_code == 200
    assert cleared.json()["order"]["tracking_url"] == ""
    assert cleared.json()["chat_notice_sent"] is False
    assert len(_tracking_notices(client, sid)) == 2


def test_save_share_text_still_rejects_invalid_and_works_without_session(client, tmp_store, stub_dk):
    created = _create(client)  # session_id 없음
    order_id = created["order_id"]
    _admin_login(client)

    bad = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": "https://exa mple.com"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_tracking_url"

    ok = client.post(
        f"/api/admin/orders/{order_id}/tracking",
        json={"tracking_url": "Track the journey https://tracking.green-express.vn/nosession"},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["order"]["tracking_url"] == "https://tracking.green-express.vn/nosession"
    assert body["chat_notice_sent"] is False


# ---------------------------------------------------------------------------
# 3. /chat · /admin 프론트 — 클릭 링크 · 말풍선 링크화 · 토스트
# ---------------------------------------------------------------------------

def test_chat_page_has_clickable_tracking_button_and_safe_linkify(client):
    html = client.get("/chat").text
    # 인라인 진행 카드의 그랩 위치 버튼 — 새 탭에서 열리고 원래 /chat 창은 유지
    assert 'id="trTrackingLink"' in html
    assert "🛵 그랩 실시간 위치 보기" in html
    assert 'target="_blank" rel="noopener noreferrer"' in html

    # 말풍선 안 https:// 주소 → DOM createElement 로만 링크 생성 (innerHTML 주입 없음)
    assert "function linkifyBubbleUrls(bubble)" in html
    assert 'document.createElement("a")' in html
    assert 'a.target = "_blank"' in html
    assert 'a.rel = "noopener noreferrer"' in html
    assert "a.textContent = url;" in html
    assert "linkifyBubbleUrls(bubble);" in html
    assert "const CHAT_URL_RE = /https?:\\/\\/[^\\s<>\"']+/gi;" in html
    assert ".bubble a.chat-url-link" in html
    # 그랩 추적 링크가 걸린 활성 주문은 준비 중이어도 추적 영역을 보여 준다
    assert 'const showBox = active && (status === "delivering" || !!trackingUrl || (status === "preparing" && hasDriverPos));' in html


def test_admin_page_shows_clean_url_and_sent_toast(client):
    html = client.get("/admin").text
    assert "✅ 그랩 추적 링크를 저장하고 손님창에 보냈어요!" in html
    assert "res.data.chat_notice_sent" in html
    assert "updated && updated.tracking_url" in html
    assert "input.maxLength = 2000;" in html
    assert "그랩 공유 문구 붙여넣기" in html


@pytest.mark.parametrize("path", ["/chat", "/admin"])
def test_inline_js_parses_with_esprima_tracking_share(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
