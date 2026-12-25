# -*- coding: utf-8 -*-
"""💬 /admin [주문 전 문의] 전용 탭 — 아직 주문이 없는 손님의 채팅 문의만 모아 보고 답장·읽음 처리.

- GET /api/admin/chats?pre_order_only=1 — 주문 없는 세션만(손님 메시지 1건 이상 · 종료/빈 세션 제외) 최신순
  · 주문이 연결된 세션은 주문 전 문의 목록에서 제외(주문 카드와 완전히 분리)
  · 각 항목: session_id · last_message · last_message_at · message_count · unread_count ·
    needs_staff · staff_takeover/ai_paused · order_id("") · last_user_message
- POST /api/admin/chats/{sid}/read — needs_staff=False, unread_count=0 (종 알람 해제)
- POST /api/admin/chats/{sid}/reply — 손님 세션에 staff 메시지 저장 + AI 끄기(staff_takeover) +
  needs_staff=False · unread=0, /chat 손님 폴링에 즉시 표시
- web/admin.html — 💬 주문 전 문의 탭 · 🔔 배지 · 전용 목록/대화 보기/답장 입력창 · 빈 상태 안내
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest

import orders as orders_mod
import server

VN_TZ = orders_mod.VN_TZ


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


def _post_inquiry(client, sid: str, text: str = "타투받고 진물나는데 약 있나요?") -> dict:
    """주문 전 손님 문의 — [약국직원연결]/직원상담 요청(needs_staff=True)을 세션에 저장."""
    resp = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": text})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pre_order(client) -> dict:
    resp = client.get("/api/admin/chats", params={"pre_order_only": 1})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. 주문 전 문의 목록 — 주문 없는 손님 문의만 최신순 · 주문 연결 세션은 제외
# ---------------------------------------------------------------------------


def test_pre_order_inquiries_list_only_sessions_without_orders_latest_first(client, stub_dk):
    store = server.chat_session_store
    now = datetime.now(VN_TZ)
    old_sid = "pre-order-old-0001"
    new_sid = "pre-order-new-0002"
    ordered_sid = "pre-order-with-order-0003"
    closed_sid = "pre-order-closed-0004"
    empty_sid = "pre-order-empty-0005"

    # 주문 전 문의 2건 (최신순 확인용) — 실제 손님 메시지 + needs_staff
    store.append_message(old_sid, "user", "항생제 파시나요?", mark_needs_staff=True, now=now - timedelta(minutes=5))
    store.append_message(old_sid, "assistant", "잠시만 기다려주세요. 약국 직원이 답변드리겠습니다.", now=now - timedelta(minutes=5))
    store.append_message(new_sid, "user", "타투받고 진물나는데 약 있나요?", mark_needs_staff=True, now=now - timedelta(minutes=1))

    # 주문이 연결된 세션 — 손님 문의가 있어도 주문 전 문의 목록에서 완전히 제외
    _create(client, session_id=ordered_sid)
    store.append_message(ordered_sid, "user", "두통약 있나요?", mark_needs_staff=True, now=now - timedelta(minutes=2))

    # 종료된 문의 · 빈 세션(손님 메시지 없음)도 제외
    store.append_message(closed_sid, "user", "종료된 문의", mark_needs_staff=True, now=now - timedelta(minutes=3))
    store.close_session(closed_sid)
    store.ensure_session(empty_sid)

    _admin_login(client)
    data = _pre_order(client)
    assert data["ok"] is True
    assert data["pre_order_only"] is True
    ids = [s["session_id"] for s in data["sessions"]]
    assert ids == [new_sid, old_sid]
    assert ordered_sid not in ids and closed_sid not in ids and empty_sid not in ids

    # 각 항목 필드 — session_id · last_message · last_message_at · message_count · unread_count ·
    #                needs_staff · staff_takeover/ai_paused · order_id("")
    top = data["sessions"][0]
    assert top["session_id"] == new_sid
    assert top["last_message"] == "타투받고 진물나는데 약 있나요?"
    assert top["last_message_at"]
    assert top["last_user_message"] == "타투받고 진물나는데 약 있나요?"
    assert top["message_count"] == 1 and top["user_message_count"] == 1
    assert top["unread_count"] == top["unread_by_staff"] and top["unread_count"] >= 1
    assert top["needs_staff"] is True
    assert top["staff_takeover"] is False and top["ai_paused"] is False
    assert top["order_id"] == ""
    assert top["display_label"].startswith("손님 ")

    older = data["sessions"][1]
    assert older["session_id"] == old_sid
    assert older["last_user_message"] == "항생제 파시나요?"
    assert older["message_count"] == 2 and older["user_message_count"] == 1

    # 배지용 카운트 — 답변 대기(needs_staff 또는 unread>0) 문의 수
    assert data["pre_order_counts"]["total"] == 2
    assert data["pre_order_counts"]["attention"] == 2

    # 기존 전체 목록(주문 카드용)에는 주문 연결 세션도 그대로 — 두 목록은 분리돼 있다
    all_ids = [s["session_id"] for s in client.get("/api/admin/chats").json()["sessions"]]
    assert ordered_sid in all_ids and new_sid in all_ids


def test_pre_order_inquiries_excludes_order_linked_session_from_separate_order_store(
    client, tmp_store, stub_dk
):
    """/admin 주문 저장소(order_store)가 채팅 DB 와 다른 파일이어도 주문이 연결된 세션은 제외."""
    sid = "pre-order-tmpstore-0001"
    _create(client, session_id=sid)
    server.chat_session_store.append_message(sid, "user", "타이레놀 얼마예요?", mark_needs_staff=True)

    free_sid = "pre-order-tmpstore-0002"
    server.chat_session_store.append_message(free_sid, "user", "감기약 있나요?", mark_needs_staff=True)

    _admin_login(client)
    ids = [s["session_id"] for s in _pre_order(client)["sessions"]]
    assert sid not in ids
    assert free_sid in ids


def test_pre_order_inquiries_requires_admin_login(client):
    assert client.get("/api/admin/chats", params={"pre_order_only": 1}).status_code == 401


# ---------------------------------------------------------------------------
# 2. 읽음 처리 · 답장 — 종 알람 해제 · AI 끄기 · 손님 세션에 저장
# ---------------------------------------------------------------------------


def test_pre_order_inquiry_read_clears_needs_staff_and_unread(client, stub_dk):
    sid = "pre-order-read-0001"
    _post_inquiry(client, sid)
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True and session["unread_by_staff"] >= 1

    _admin_login(client)
    before = _pre_order(client)
    assert before["pre_order_counts"]["attention"] == 1

    # 확인/읽음 → needs_staff=False · unread_count=0 (종 알람 해제)
    resp = client.post(f"/api/admin/chats/{sid}/read", json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["session"]["needs_staff"] is False
    assert data["session"]["unread_by_staff"] == 0

    after = _pre_order(client)
    item = [s for s in after["sessions"] if s["session_id"] == sid][0]
    assert item["needs_staff"] is False and item["unread_count"] == 0
    assert after["pre_order_counts"]["attention"] == 0


def test_pre_order_inquiry_reply_saves_staff_message_and_pauses_ai(client, stub_dk):
    sid = "pre-order-reply-0001"
    _post_inquiry(client, sid)
    before = server.chat_session_store.get_session(sid)
    assert before["needs_staff"] is True and before["staff_takeover"] is False

    _admin_login(client)
    resp = client.post(
        f"/api/admin/chats/{sid}/reply",
        json={"text": "진물에는 항생제 연고를 바르고 소독 후 방문해 주세요."},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["staff_takeover"] is True
    session = data["session"]
    assert session["staff_takeover"] is True and session["ai_paused"] is True
    assert session["needs_staff"] is False
    assert session["unread_by_staff"] == 0
    assert data["message"]["role"] == "staff"
    assert data["message"]["text"] == "진물에는 항생제 연고를 바르고 소독 후 방문해 주세요."

    # 손님 세션(/chat)에 저장돼 3초 폴링으로 즉시 표시된다
    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["staff_takeover"] is True
    staff_msgs = [m for m in polled["messages"] if m["role"] == "staff"]
    assert len(staff_msgs) == 1
    assert staff_msgs[0]["text"] == "진물에는 항생제 연고를 바르고 소독 후 방문해 주세요."

    # 주문 전 문의 목록 항목에도 반영 (답변 대기 해제 · 직원 답변 중)
    item = [s for s in _pre_order(client)["sessions"] if s["session_id"] == sid][0]
    assert item["needs_staff"] is False and item["unread_count"] == 0
    assert item["staff_takeover"] is True and item["ai_paused"] is True
    assert item["last_message"] == "진물에는 항생제 연고를 바르고 소독 후 방문해 주세요."


# ---------------------------------------------------------------------------
# 3. /admin HTML — 💬 주문 전 문의 탭 · 배지 · 목록/대화 보기/답장 입력창
# ---------------------------------------------------------------------------


def test_admin_html_has_pre_order_inquiries_tab_badge_and_reply_ui(client):
    html = client.get("/admin").text

    # 상단 탭 바(기존 주문 탭들과 나란히)에 💬 주문 전 문의 탭 + 🔔 배지
    assert 'id="preOrderInquiriesTab"' in html
    assert 'id="preOrderInquiriesBadge"' in html
    assert '💬 주문 전 문의<span id="preOrderInquiriesBadge" class="tab-badge hidden"></span>' in html
    tabs_start = html.index('<div class="tabs" id="tabs"')
    tabs_html = html[tabs_start:html.index("</div>", tabs_start)]
    assert 'id="preOrderInquiriesTab"' in tabs_html

    # 주문 카드 목록과 분리된 전용 목록 + 대화 보기 + 답장 입력창
    assert 'id="preOrderInquiriesView"' in html
    assert 'id="preOrderInquiryList"' in html
    assert 'id="preOrderInquiryConvHead"' in html
    assert 'id="preOrderInquiryMessages"' in html
    assert 'id="preOrderInquiryReplyForm"' in html
    assert 'id="preOrderInquiryReplyInput"' in html
    assert 'id="preOrderInquiryReplySend"' in html

    # 폴링은 기존 loadOrders(5초) 주기 재사용 · 탭 클릭 시 주문 카드 숨김 + 전용 목록 표시
    assert "function loadPreOrderInquiries(manual)" in html
    load_fn = html[html.index("async function loadOrders(manual)"):html.index("function isActiveScheduledOrder(o)")]
    assert "loadPreOrderInquiries(false);" in load_fn
    assert "function renderPreOrderInquiryList()" in html
    assert 'if (inquiryOpen) { renderPreOrderInquiryList(); return; }' in html
    assert 'poiView.classList.toggle("hidden", !inquiryOpen);' in html
    assert 'grid.classList.toggle("hidden", inquiryOpen);' in html
    assert 'if (tab.id === "preOrderInquiriesTab") {' in html

    # 배지 · 빈 상태 안내 · 읽음/답장 API 연결
    badge_fn = html[html.index("function renderPreOrderInquiryBadge()"):html.index("async function loadPreOrderInquiries(manual)")]
    assert 'badge.textContent = waiting > 0 ? "🔔 " + waiting : "";' in badge_fn
    assert 'badge.classList.toggle("hidden", waiting <= 0);' in badge_fn
    assert "현재 주문 전 문의가 없어요." in html
    assert '/api/admin/chats?pre_order_only=1' in html
    assert '"/read"' in html and '"/reply"' in html
    open_fn = html[html.index("async function openPreOrderInquiry(sessionId)"):html.index("async function loadPreOrderInquiryDetail(sessionId)")]
    assert 'JSON.stringify({ clear_needs_staff: true })' in open_fn
    assert "function submitPreOrderInquiryReply()" in html

    # 주문 카드의 기존 [👁 손님 화면 보기 🔔] 기능은 그대로
    assert "👁 손님 화면 보기" in html
    assert 'const bell = el("span", "mirror-bell", "🔔" + (chatUnread > 0 ? " " + chatUnread : ""));' in html
    # 옛 [💬 손님 실시간 채팅] 탭은 되살리지 않는다
    assert 'id="chatsTab"' not in html and 'id="chatsView"' not in html
    assert "손님 실시간 채팅" not in html


def test_admin_pre_order_inquiries_inline_js_parses(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/admin").text
    scripts = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
