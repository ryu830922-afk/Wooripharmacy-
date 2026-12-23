# -*- coding: utf-8 -*-
"""🧹 배달 완료된 주문 뒤 /chat 재접속 — 이전 채팅 기록 대신 깨끗한 새 세션으로 시작.

서버 DB(주문·채팅 기록)는 그대로 보관하고, 손님 브라우저 화면만 새 세션으로 초기화한다.

검증:
- GET /api/chat/session/{id}/messages — session_finished · latest_order_status · latest_order_id
  (최근 주문 completed → True, 진행 중 → False, 취소만 → False, 주문 없음 → False)
- web/chat.html — handleTrackerFinished 에서 완료·취소 시 localStorage 플래그(woori_reset_session_on_load) 설정,
  페이지 로드 시(?order=...&token=... 링크가 아닐 때) 플래그 또는 서버 session_finished/latest_order_status(완료·취소)/감사 문구로
  새 session_id 로 교체 + 채팅/트래커/예약/장바구니 정리 + 첫 인사만 표시
- ?order=...&token=... 링크로 들어온 경우는 기존처럼 해당 주문 내역을 보여 준다
"""

from __future__ import annotations

import orders as orders_mod


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "Green Building, 144 Nam Hòa, Phước Long A, Thủ Đức",
        "address_detail": "Happy Valley Block I 1203호",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}],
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


def _messages(client, sid, **params):
    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0, **params})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _complete_via_admin(client, order_id):
    for st in ("preparing", "delivering", "completed"):
        resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": st})
        assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. 서버 — 세션 최근 주문 상태
# ---------------------------------------------------------------------------

def test_session_messages_reports_finished_when_latest_order_completed(client, tmp_store, stub_dk):
    sid = "reset-session-completed-0001"
    created = _create(client, session_id=sid)
    # 접수 직후에는 아직 진행 중 → 새 세션으로 바꾸지 않는다
    active = _messages(client, sid)
    assert active["latest_order_id"] == created["order_id"]
    assert active["latest_order_status"] == "pending"
    assert active["session_finished"] is False

    _admin_login(client)
    _complete_via_admin(client, created["order_id"])

    done = _messages(client, sid)
    assert done["latest_order_id"] == created["order_id"]
    assert done["latest_order_status"] == "completed"
    assert done["session_finished"] is True
    # 완료 감사 문구가 서버 세션 기록에 남아 있다 (DB 보관)
    texts = [m["text"] for m in done["messages"]]
    assert orders_mod.COMPLETION_THANKS_CHAT_MESSAGE in texts


def test_session_messages_not_finished_for_no_order_or_cancelled(client, tmp_store, stub_dk):
    sid = "reset-session-none-0001"
    none = _messages(client, sid)
    assert none["latest_order_id"] == ""
    assert none["latest_order_status"] == ""
    assert none["session_finished"] is False

    cancelled_sid = "reset-session-cancel-0001"
    created = _create(client, session_id=cancelled_sid)
    _admin_login(client)
    resp = client.post(f"/api/admin/orders/{created['order_id']}/status", json={"status": "cancelled", "reason": "무응답"})
    assert resp.status_code == 200
    cancelled = _messages(client, cancelled_sid)
    assert cancelled["latest_order_status"] == "cancelled"
    assert cancelled["session_finished"] is False


def test_session_not_finished_when_new_active_order_follows_completed_order(client, tmp_store, stub_dk):
    sid = "reset-session-followup-0001"
    first = _create(client, session_id=sid)
    _admin_login(client)
    _complete_via_admin(client, first["order_id"])
    assert _messages(client, sid)["session_finished"] is True

    second = _create(client, session_id=sid)
    latest = _messages(client, sid)
    assert latest["latest_order_id"] == second["order_id"]
    assert latest["latest_order_status"] == "pending"
    assert latest["session_finished"] is False


# ---------------------------------------------------------------------------
# 2. /chat 화면 — 완료 플래그 · 새 세션 초기화 · 주문 링크 예외
# ---------------------------------------------------------------------------

def test_chat_sets_reset_flag_when_order_completed(client):
    html = client.get("/chat").text
    assert 'const RESET_SESSION_FLAG_KEY = "woori_reset_session_on_load";' in html
    assert 'const COMPLETION_THANKS_TEXT = "우리약국을 이용해주셔서 감사합니다";' in html
    assert "function setResetSessionOnLoad() {" in html
    assert 'localStorage.setItem(RESET_SESSION_FLAG_KEY, "1")' in html
    # handleTrackerFinished — 완료(completed)·취소(cancelled) 공통으로 플래그를 남긴다 (분기 전에 호출)
    fn = html[html.index("function handleTrackerFinished(order) {"):html.index("let trackerCheckedAt")]
    assert fn.index("tracker.finishedNotified.add(key);") < fn.index("setResetSessionOnLoad();")
    assert fn.index("setResetSessionOnLoad();") < fn.index('if (status === "completed") {')
    assert fn.index('if (status === "completed") {') < fn.index("}, 1800);")


def test_chat_load_resets_session_when_flag_or_server_says_finished(client):
    html = client.get("/chat").text
    # 새 세션 ID 발급 · 플래그 읽고 지우기 · 잔재 청소
    assert "function rotateSessionId() {" in html
    assert "function takeResetSessionFlag() {" in html
    assert "function resetToFreshSession(opts) {" in html
    assert "function isFinishedChatSession(data, msgs) {" in html
    for snippet in (
        "localStorage.removeItem(ORDER_KEY);",
        "localStorage.removeItem(SCHEDULE_KEY);",
        "localStorage.removeItem(CART_KEY);",
        "localStorage.removeItem(RESET_SESSION_FLAG_KEY);",
        "rotateSessionId();",
        "renderedIds.clear();",
        "lastMessageId = 0;",
        "history = [];",
    ):
        assert snippet in html, snippet
    # 페이지 로드: ?order=...&token=... 링크가 아닐 때만 플래그로 새 세션 시작
    init = html[html.index("const orderFromUrl = readOrderFromUrl();"):]
    assert "const resetOnLoad = !orderFromUrl && takeResetSessionFlag();" in init
    assert "if (resetOnLoad) resetToFreshSession({ welcome: false });" in init
    assert "restoreChatSession(!!orderFromUrl)" in init
    assert "else if (!resetOnLoad) {" in init and "restoreTracker();" in init
    # 플래그가 없어도 서버 session_finished / 감사 문구면 자동 새 세션
    restore = html[html.index("async function restoreChatSession(skipAutoReset)"):html.index("// ---- chat bubbles ----")]
    assert "if (!skipAutoReset && isFinishedChatSession(data, data.messages || [])) {" in restore
    assert "resetToFreshSession();" in restore
    assert "if (data && data.session_finished === true) return true;" in html
    assert "if (data && data.latest_order_id) return false;" in html


def test_chat_order_link_still_shows_that_order_history(client):
    html = client.get("/chat").text
    init = html[html.index("const orderFromUrl = readOrderFromUrl();"):]
    link_branch = init[init.index("if (orderFromUrl) {"):]
    assert "startTracker(orderFromUrl.order_id, orderFromUrl.token, null);" in link_branch
    # 링크로 들어오면 자동 초기화(restoreChatSession 의 skipAutoReset)를 건너뛴다
    assert "restoreChatSession(!!orderFromUrl)" in init
