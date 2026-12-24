# -*- coding: utf-8 -*-
"""/chat 주문창을 새로 열 때마다 초기화 — 진행 중 주문이 없으면 이전 대화가 남아 있어도 새 세션으로 시작.

연욱님 요청(2026-12-24): "주문창 새로 열 때마다 항상 초기화".
- 2026-12-24 08:24 사진: 주문을 넣지 않았는데 어제의 '배달받을 장소 배달료 확인' 대화가 /chat 에 그대로 남아 있었다.
- 진행 중 주문(pending·preparing·delivering·ready_for_pickup)이 있으면 그대로 복원한다.
- 미러 모드(/chat?admin_order=...) · 주문 링크(/chat?order=...&token=...) · 탭 전환/visibilitychange 에서는 초기화하지 않는다.
- 서버 DB(채팅·주문 기록)는 지우지 않고 브라우저의 session_id 만 새로 발급한다.

검증:
- GET /api/chat/session/{id}/messages — 주문 없이 대화만 있는 세션은 latest_order_id="" · latest_order_status="" · session_finished=False,
  메시지는 그대로 남아 있어 /chat 이 '주문 없음 + 이전 대화 있음'을 판별할 수 있다.
- web/chat.html — isFinishedChatSession 이 주문 없는 세션에 메시지가 1건이라도 있으면 True(초기화),
  빈 세션은 False(첫 인사 한 번만), 진행 중 주문은 False(복원).
"""

from __future__ import annotations

import re

import pytest


def _msgs(client, sid):
    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. 서버 — 주문 없이 대화만 남은 세션 (사진 속 상황)
# ---------------------------------------------------------------------------

def test_session_with_only_delivery_fee_chat_and_no_order(client, tmp_store, stub_dk):
    sid = "reopen-fee-check-0001"
    resp = client.post(
        f"/api/chat/session/{sid}/messages",
        json={
            "messages": [
                {"role": "user", "text": "배달받을 장소 배달료 확인"},
                {
                    "role": "assistant",
                    "text": "배달 받으실 주소나 아파트 이름을 입력하시거나 지도에서 위치를 찍어 주세요!",
                    "show_delivery_fee_button": True,
                },
            ]
        },
    )
    assert resp.status_code == 200 and resp.json()["ok"] is True

    data = _msgs(client, sid)
    # 서버 기록은 그대로 남아 있다 (DB 삭제 없음)
    assert len(data["messages"]) == 2
    # 주문은 한 건도 없다 → /chat 이 새 세션으로 초기화해야 하는 상태
    assert data["latest_order_id"] == ""
    assert data["latest_order_status"] == ""
    assert data["session_finished"] is False
    assert data["staff_takeover"] is False


def test_fresh_empty_session_reports_no_messages_and_no_order(client, tmp_store, stub_dk):
    data = _msgs(client, "reopen-empty-0001")
    assert data["ok"] is True
    assert data["messages"] == []
    assert data["latest_order_id"] == ""
    assert data["latest_order_status"] == ""
    assert data["session_finished"] is False


def test_active_order_session_still_reports_in_progress_order(client, tmp_store, stub_dk):
    sid = "reopen-active-order-0001"
    resp = client.post(
        "/api/orders",
        json={
            "session_id": sid,
            "customer_name": "홍길동",
            "phone": "090 123 4567",
            "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
            "address_detail": "B-12-05",
            "payment_method": "bank_transfer",
            "note": "",
            "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
            "delivery_lat": 10.7295,
            "delivery_lng": 106.7194,
        },
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    data = _msgs(client, sid)
    assert data["latest_order_id"] == created["order_id"]
    assert data["latest_order_status"] == "pending"
    assert data["session_finished"] is False


# ---------------------------------------------------------------------------
# 2. /chat 화면 — 주문 없으면 이전 대화가 있어도 새 세션으로 초기화
# ---------------------------------------------------------------------------

def test_is_finished_chat_session_resets_message_only_session_without_order(client):
    html = _chat_html(client)
    fn = _block(html, "function isFinishedChatSession(data, msgs) {", "function updateStaffTakeover(flag)")
    # 주문 없는 세션: 이전 대화가 1건이라도 있으면 초기화한다 (어제 '배달료 확인' 대화 등)
    assert 'const list = Array.isArray(msgs) ? msgs : [];' in fn
    assert "if (list.length > 0) return true;" in fn
    # 예전의 '마지막 도우미 메시지에 감사 문구가 있어야만 초기화' 규칙은 없어졌다
    assert "COMPLETION_THANKS_TEXT" not in fn
    # 메시지도 주문도 없는 빈 세션은 회전하지 않는다 → 첫 인사는 한 번만
    assert "return !!(data && data.staff_takeover);" in fn
    assert "staff_takeover" in fn


def test_active_order_and_browser_tracker_guards_come_before_message_only_reset(client):
    html = _chat_html(client)
    fn = _block(html, "function isFinishedChatSession(data, msgs) {", "function updateStaffTakeover(flag)")
    # 완료·취소 → 초기화, 진행 중 주문(latest_order_id 있음) → 복원이 먼저다
    assert fn.index('if (latestStatus === "completed" || latestStatus === "cancelled") return true;') < fn.index(
        "if (data && data.latest_order_id) return false;"
    )
    # 이 브라우저가 추적 중인 주문이 저장돼 있으면(ORDER_KEY) 복원
    assert "if (hasSavedTrackerOrder()) return false;" in fn
    assert fn.index("if (data && data.latest_order_id) return false;") < fn.index(
        "if (hasSavedTrackerOrder()) return false;"
    ) < fn.index("if (list.length > 0) return true;")
    # 진행 중 상태 이름으로 초기화하지 않는다
    for active in ("pending", "preparing", "delivering", "ready_for_pickup"):
        assert f'latestStatus === "{active}"' not in fn
    # 브라우저 주문 추적 저장값(ORDER_KEY) 확인 도우미
    helper = _block(html, "function hasSavedTrackerOrder() {", "// 서버가 알려 준 세션 정보")
    assert 'JSON.parse(localStorage.getItem(ORDER_KEY) || "null")' in helper
    assert "return !!(saved && saved.order_id && saved.token);" in helper


def test_reset_only_rotates_browser_session_and_keeps_server_records(client):
    html = _chat_html(client)
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    # 서버로 삭제·변경 요청을 보내지 않는다 (브라우저 화면·session_id 만 새로)
    assert "fetch(" not in reset
    assert "DELETE" not in reset
    assert "rotateSessionId();" in reset
    assert "if (options.welcome !== false) addWelcome();" in reset
    assert "if (mirror.active) return;" in reset


def test_restore_chat_session_resets_on_initial_load_with_guards(client):
    html = _chat_html(client)
    restore = _block(html, "async function restoreChatSession(skipAutoReset)", "// ---- chat bubbles ----")
    assert "if (!skipAutoReset && isFinishedChatSession(data, data.messages || [])) {" in restore
    assert "resetToFreshSession();" in restore
    # 초기화 뒤에는 이전 메시지를 다시 그리지 않고 바로 끝낸다
    guard = restore[restore.index("if (!skipAutoReset && isFinishedChatSession(data, data.messages || [])) {"):]
    assert guard.index("resetToFreshSession();") < guard.index("return;") < guard.index("updateStaffTakeover")
    init = html[html.index("// ---- init ----"):]
    # 미러 모드(/chat?admin_order=...)는 early return — 손님 localStorage 를 건드리지 않는다
    assert init.index("if (MIRROR_MODE) {") < init.index("takeResetSessionFlag();")
    # 주문 링크(/chat?order=...&token=...)는 자동 초기화(skipAutoReset)를 건너뛴다
    assert "restoreChatSession(!!orderFromUrl)" in init
    assert "if (orderFromUrl) {" in init and "startTracker(orderFromUrl.order_id, orderFromUrl.token, null);" in init


def test_visibilitychange_never_resets_chat(client):
    html = _chat_html(client)
    # restoreChatSession 은 정의 1회 + init 의 1회 호출뿐이다 (탭 전환·화면 복귀 때 다시 부르지 않는다)
    assert html.count("restoreChatSession(") == 2
    vis = _block(
        html,
        '// 🛡️ 화면이 다시 보이면(숨김 시 브라우저가 wake lock 을 자동 해제) 진행 중일 때 다시 요청한다.',
        '$("optClose").addEventListener("click", closeOptionPicker);',
    )
    assert "resetToFreshSession" not in vis
    assert "restoreChatSession" not in vis
    assert "rotateSessionId" not in vis


def test_inline_js_parses_with_esprima_reset_every_open(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
