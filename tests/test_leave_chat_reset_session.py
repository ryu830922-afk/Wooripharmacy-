# -*- coding: utf-8 -*-
"""👋 [다음에 주문할게요](leaveChat) 후 /chat 재접속 시 새 세션 초기화 — 회귀 테스트.

연욱님 보고(2026-12-29): "다음에 주문할게요 눌렀는데 다시 창 열어도 전에 내용이 나와"
- leaveChat() 이 서버 /leave 를 호출해 세션을 closed=1 로 닫았지만, 다음 /chat 접속을 위한 리셋 플래그를
  남기지 않았다(배달 완료·주문 취소 경로와 달리 setResetSessionOnLoad() 누락).
- 게다가 사장님 [닫기]로 pre_order_closed=1 이었던 세션은 leave 후에도 pre_order_closed 가 남아
  isFinishedChatSession 이 '복원'으로 판단해 이전 대화·'문의가 종료되었습니다' 잠금 화면을 그대로 다시 그렸다.

검증:
1. leaveChat 이 서버 응답 성공/실패와 무관하게 setResetSessionOnLoad() 를 호출하고,
   지금 화면의 '주문 종료' 말풍선은 그대로 보여 준다. mirror.active · isArrivalAutoCancelLocked 가드 유지.
   10분 무응답 자동 취소의 [다음에 주문할게요](handleAutoCancelDecline) 경로는 건드리지 않는다.
2. 리셋 경로 전체 — setResetSessionOnLoad → takeResetSessionFlag → resetToFreshSession →
   rotateSessionId 가 localStorage 와 쿠키(woori_chat_sid) 둘 다 새 sessionId 로 덮어쓰고,
   이전 대화·입력창 잠금(pre_order_closed)·장바구니·예약·주문 추적을 모두 정리한다.
3. isFinishedChatSession 이 세션 종료(closed=1 · session_closed)면 pre_order_closed 가 남아 있어도 초기화하고,
   10분 자동 취소 잠금(arrival_auto_cancelled)은 session_closed 보다 먼저 유지한다.
4. 서버 — GET /api/chat/session/{id}/messages 의 session_closed 계약.
   leave 후 True · 사장님 [닫기](close-inquiry)만 한 세션은 False(종료 안내 유지) · 새 메시지로 다시 열면 False.
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _poll(client, sid):
    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. leaveChat() — 성공/실패와 무관하게 리셋 플래그 · 가드 유지
# ---------------------------------------------------------------------------

def test_leave_chat_sets_reset_flag_unconditionally_after_leave_call(client):
    html = _chat_html(client)
    leave = _block(html, "async function leaveChat() {", "function handlePolledMessage(msg) {")
    # 서버 응답 try/catch 뒤에 성공/실패와 무관하게 setResetSessionOnLoad() 를 부른다
    catch_line = "} catch (e) { /* 서버 응답이 없어도 안내 말풍선은 보여준다 */ }"
    after_catch = leave[leave.index(catch_line):]
    assert "setResetSessionOnLoad();" in after_catch
    assert after_catch.index("setResetSessionOnLoad();") < after_catch.index('addMessage("assistant", message);')
    # if (data && data.ok) 블록 안(성공 시에만)이 아니다 — 서버 응답이 없어도 다음 접속은 새 세션
    ok_block = leave[leave.index("if (data && data.ok) {"):leave.index(catch_line)]
    assert "setResetSessionOnLoad" not in ok_block
    # 서버 /leave 호출은 그대로
    assert 'encodeURIComponent(sessionId) + "/leave"' in leave
    # 지금 화면의 '주문 종료' 말풍선은 그대로 보여 준다 — 즉시 초기화하지 않는다
    assert "resetToFreshSession" not in leave
    assert "rotateSessionId" not in leave
    # 가드 유지 — 미러 모드 · 10분 무응답 자동 취소 잠금 · 주문 진행 중
    assert leave.index("if (mirror.active) return;") < leave.index("setResetSessionOnLoad();")
    assert "if (isArrivalAutoCancelLocked()) { toast(ARRIVAL_AUTO_CANCEL_LOCK_TIP); return; }" in leave
    assert "if (isOrderInProgress()) return;" in leave
    # 기존 계약: leaveChat 안에서 세션 id 를 새로 만들거나 저장소를 직접 만지지 않는다
    assert "getOrCreateSessionId" not in leave
    assert "localStorage" not in leave


def test_auto_cancel_decline_path_never_sets_reset_flag(client):
    html = _chat_html(client)
    decline = _block(html, "async function handleAutoCancelDecline() {", "function isOrderInProgress() {")
    # 10분 무응답 자동 취소의 [다음에 주문할게요] — 자동 주문 차단 경로는 리셋 플래그를 남기지 않는다
    assert "/auto-cancel-decline" in decline
    assert "setResetSessionOnLoad" not in decline
    assert "RESET_SESSION_FLAG_KEY" not in decline
    assert "resetToFreshSession" not in decline
    assert "setResetSessionOnLoad" not in _block(
        html, '$("autoCancelDeclineBtn").addEventListener("click", handleAutoCancelDecline);',
        '$("scheduleOrderBtn").addEventListener("click", openScheduleModal);',
    )
    # 두 버튼은 서로 다른 핸들러에 연결돼 있다
    assert '$("autoCancelDeclineBtn").addEventListener("click", handleAutoCancelDecline);' in html
    assert '$("leaveChatBtn").addEventListener("click", leaveChat);' in html


def test_set_reset_session_on_load_keeps_all_guards(client):
    html = _chat_html(client)
    fn = _block(html, "function setResetSessionOnLoad() {", "function takeResetSessionFlag() {")
    assert "if (mirror.active) return;" in fn
    assert "if (isArrivalAutoCancelLocked()) return;" in fn
    assert "isLeaveAtDoorCompletedConfirmed" in fn
    assert 'localStorage.setItem(RESET_SESSION_FLAG_KEY, "1")' in fn


# ---------------------------------------------------------------------------
# 2. 리셋 경로 전체 — 플래그 → 초기화 → 새 sessionId (localStorage + 쿠키)
# ---------------------------------------------------------------------------

def test_reset_rotates_session_in_both_local_storage_and_cookie(client):
    html = _chat_html(client)
    rotate = _block(html, "function rotateSessionId() {", "function getOrCreateSessionId() {")
    assert "const fresh = generateSessionId();" in rotate
    assert "localStorage.setItem(SESSION_KEY, fresh);" in rotate
    assert "writeSessionCookie(fresh);" in rotate
    assert "sessionId = fresh;" in rotate
    # 새 id 를 localStorage 와 쿠키(woori_chat_sid) 둘 다에 즉시 덮어쓴다 → 옛 세션이 되살아나지 않는다
    assert rotate.index("localStorage.setItem(SESSION_KEY, fresh);") < rotate.index("writeSessionCookie(fresh);") \
        < rotate.index("sessionId = fresh;")
    cookie = _block(html, "function writeSessionCookie(value) {", "function generateSessionId() {")
    assert 'SESSION_COOKIE + "=" + encodeURIComponent(value) + "; max-age=31536000; path=/; SameSite=Lax"' in cookie
    # 쿠키를 지우는 대신 같은 이름으로 새 id 를 써서 덮어쓴다
    assert "localStorage.removeItem(SESSION_KEY)" not in html
    assert "sessionStorage.removeItem(SESSION_KEY)" not in html


def test_reset_to_fresh_session_clears_everything_and_unlocks_closed_input(client):
    html = _chat_html(client)
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    for snippet in (
        "localStorage.removeItem(ORDER_KEY);",
        "localStorage.removeItem(SCHEDULE_KEY);",
        "localStorage.removeItem(CART_KEY);",
        "localStorage.removeItem(RESET_SESSION_FLAG_KEY);",
        "cart = [];",
        'scheduledFor = "";',
        "history = [];",
        "renderedIds.clear();",
        "lastMessageId = 0;",
        "applyPreOrderClosedState(false);",
        "arrivalAutoCancelLocked = false;",
        "customerBlocked = false;",
        "rotateSessionId();",
        "if (mirror.active) return;",
    ):
        assert snippet in reset, snippet
    # 리셋은 새로고침 후의 '이전 대화'를 지운다 — #chatList 말풍선 제거
    assert "Array.from(list.children).forEach((child) => { if (child !== card && child !== liveCard) list.removeChild(child); });" in reset
    # 입력창 잠금('문의가 종료되었습니다.') 해제는 applyPreOrderClosedState(false) 가 맡는다
    unlock = _block(html, "function applyPreOrderClosedState(closed) {", "function rememberServerMessage(msg) {")
    assert "notice.classList.add(\"hidden\");" in unlock
    assert "preOrderClosedNoticeDismissed = false;" in unlock
    assert 'input.placeholder = "필요한 약 및 증상 입력해주세요";' in unlock
    assert "if (send) send.disabled = false;" in unlock
    # 로드 순서 — 플래그를 먼저 취해 새 세션으로 회전한 뒤에야 서버 세션 복원을 부른다
    init = html[html.index("// ---- init ----"):]
    assert init.index("const resetOnLoad = !orderFromUrl && takeResetSessionFlag();") \
        < init.index("if (resetOnLoad) resetToFreshSession({ welcome: false });") \
        < init.index("restoreChatSession(!!orderFromUrl)")
    # 미러 모드 early return 이 플래그 소비보다 먼저다
    assert init.index("if (MIRROR_MODE) {") < init.index("takeResetSessionFlag();")


def test_is_finished_chat_session_treats_closed_session_as_finished_even_with_pre_order_closed(client):
    html = _chat_html(client)
    fn = _block(html, "function isFinishedChatSession(data, msgs) {", "function updateStaffTakeover(flag)")
    assert "if (data && data.session_closed === true) return true;" in fn
    assert "if (data && data.pre_order_closed === true) return false;" in fn
    assert "if (data && data.arrival_auto_cancelled === true) return false;" in fn
    # 완료된 주문(session_finished)은 그대로 가장 먼저 초기화
    assert fn.index("if (data && data.session_finished === true) return true;") \
        < fn.index("if (data && data.session_closed === true) return true;")
    # 10분 자동 취소 잠금이 우선 — 세션이 closed=1 이 돼도 잠금 화면 유지
    assert fn.index("if (data && data.arrival_auto_cancelled === true) return false;") \
        < fn.index("if (data && data.session_closed === true) return true;")
    # [다음에 주문할게요] 후 남은 pre_order_closed(사장님 [닫기]) 보다 session_closed 가 먼저다
    assert fn.index("if (data && data.session_closed === true) return true;") \
        < fn.index("if (data && data.pre_order_closed === true) return false;")
    # 진행 중 주문·저장된 추적 주문 가드는 그대로
    assert "if (data && data.latest_order_id) return false;" in fn
    assert "if (hasSavedTrackerOrder()) return false;" in fn


# ---------------------------------------------------------------------------
# 3. 서버 — GET /api/chat/session/{id}/messages 의 session_closed 계약
# ---------------------------------------------------------------------------

def test_messages_reports_session_closed_after_leave_even_with_pre_order_closed(client, stub_dk):
    sid = "leave-reset-closed-0001"
    assert client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "응급상황 문의"}).status_code == 200
    _admin_login(client)
    closed = client.post(f"/api/admin/chats/{sid}/close-inquiry", json={})
    assert closed.status_code == 200, closed.text
    assert closed.json()["pre_order_closed"] is True

    # 사장님 [닫기]만 한 세션(closed=0) — 손님에게 종료 안내·잠금을 그대로 보여 준다(기존 계약)
    before = _poll(client, sid)
    assert before["pre_order_closed"] is True
    assert before["session_closed"] is False

    # 손님이 [다음에 주문할게요] → closed=1 (pre_order_closed 는 남아 있다)
    left = client.post(f"/api/chat/session/{sid}/leave", json={})
    assert left.status_code == 200 and left.json()["ok"] is True and left.json()["closed"] is True
    after = _poll(client, sid)
    assert after["session_closed"] is True
    assert after["pre_order_closed"] is True   # 남아 있지만 /chat 은 session_closed 로 새 세션 초기화
    # 서버 기록은 그대로 보관한다 (삭제 아님)
    assert any("주문 종료" in m["text"] for m in after["messages"])


def test_messages_session_closed_false_until_left_and_false_after_reopen(client, stub_dk):
    sid = "leave-reset-reopen-0001"
    client.post(
        f"/api/chat/session/{sid}/messages",
        json={"messages": [{"role": "user", "text": "안녕하세요"}]},
    )
    active = _poll(client, sid)
    assert active["session_closed"] is False
    assert active["pre_order_closed"] is False

    assert client.post(f"/api/chat/session/{sid}/leave", json={}).status_code == 200
    assert _poll(client, sid)["session_closed"] is True

    # 나간 뒤 손님이 다시 메시지를 보내면 같은 세션이 다시 열린다 (closed=0 → session_closed False)
    client.post(
        f"/api/chat/session/{sid}/messages",
        json={"messages": [{"role": "user", "text": "다시 문의해요"}]},
    )
    reopened = _poll(client, sid)
    assert reopened["session_closed"] is False
    assert [m for m in reopened["messages"] if m["role"] == "user"][-1]["text"] == "다시 문의해요"


def test_messages_fresh_session_reports_session_closed_false(client, stub_dk):
    data = _poll(client, "leave-reset-fresh-0001")
    assert data["ok"] is True
    assert data["session_closed"] is False
    assert data["pre_order_closed"] is False


def test_inline_js_parses_with_esprima_leave_reset(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
