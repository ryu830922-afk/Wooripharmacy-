# -*- coding: utf-8 -*-
"""✅ 주문 전 문의 종료 안내 — 문구 변경 · 약국직원연결 버튼 제거 · 3초 뒤 자동 숨김 회귀 테스트.

연욱님 요청(2026-12-29):
"문의가 종료되었습니다.새문의는 밑에 약국직원연결 버튼을 눌러 문의해주시면됩니다 3초뒤 메세지 없애줘 약국직원연결버튼은 빼줘"

1. 종료 안내 문구를 `✅ 문의가 종료되었습니다. 새 문의는 밑에 약국직원연결 버튼을 눌러 문의해주시면 됩니다.` 로 바꾼다.
2. 종료 안내에 붙어 있던 `약국직원연결` 버튼(#preOrderReconnectBtn)을 제거한다.
   - 인사 응답 등 다른 말풍선의 [약국직원연결] 버튼(action_buttons · connect_staff)은 그대로 둔다.
3. 손님 /chat 화면에서 종료 안내가 표시된 뒤 3초(3000ms) 뒤 자동으로 숨는다.
   - 폴링이 같은 종료 상태(pre_order_closed=true)를 반복해서 내려도 다시 나타나지 않는다(1회만 표시).
   - 사장님 미러 보기에서는 자동으로 숨기지 않는다.
"""

from __future__ import annotations

import pytest

import ai_chat
import server


NEW_NOTICE_TEXT = "✅ 문의가 종료되었습니다. 새 문의는 밑에 약국직원연결 버튼을 눌러 문의해주시면 됩니다."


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


def test_closed_notice_wording_matches_user_request(client):
    html = _chat_html(client)
    notice = _block(html, 'id="preOrderClosedNotice"', "</div>")
    assert NEW_NOTICE_TEXT in notice
    # 예전 문구(전체메뉴보기 언급 · [약국직원연결] 대괄호 링크 표현)는 남아 있지 않다
    assert "새 문의는 <b>[약국직원연결]</b>을 누르거나" not in html
    assert "전체메뉴보기</b>에서 주문해 주세요" not in html


def test_closed_notice_has_no_reconnect_button_but_greeting_button_kept(client):
    html = _chat_html(client)
    notice = _block(html, 'id="preOrderClosedNotice"', "</div>")
    assert "<button" not in notice
    assert "preOrderReconnectBtn" not in html
    assert "pre-order-reconnect-btn" not in html
    # 인사 말풍선 등 다른 메시지의 [약국직원연결] 인라인 버튼(action_buttons)은 그대로 동작한다
    assert 'const ACTION_BUTTON_CONNECT_STAFF_TEXT = "약국직원연결";' in html
    assert 'const ACTION_BUTTON_CONNECT_STAFF_ACTION = "connect_staff";' in html
    assert "function attachActionButtons(body, buttons) {" in html
    assert [dict(b) for b in ai_chat.CONNECT_STAFF_ACTION_BUTTONS] == [
        {"id": "connect_staff", "label": "약국직원연결"}
    ]


def test_closed_notice_hides_after_3_seconds_once_only(client):
    html = _chat_html(client)
    assert "const PRE_ORDER_CLOSED_NOTICE_MS = 3000;" in html
    assert "let preOrderClosedNoticeTimer = null;" in html
    assert "let preOrderClosedNoticeDismissed = false;" in html
    fn = _block(html, "function applyPreOrderClosedState(closed) {", "function rememberServerMessage(msg) {")
    # 3초 타이머 — 한 번만 걸고, 끝나면 hidden + dismissed 로 폴링 재표시를 막는다
    assert "preOrderClosedNoticeTimer = setTimeout(() => {" in fn
    assert "}, PRE_ORDER_CLOSED_NOTICE_MS);" in fn
    assert "preOrderClosedNoticeDismissed = true;" in fn
    assert 'if (n) n.classList.add("hidden");' in fn
    # 폴링으로 같은 종료 상태가 반복돼도 다시 표시하지 않는다 (타이머 중복 생성 없음)
    assert "} else if (!preOrderClosedNoticeDismissed) {" in fn
    assert "if (!preOrderClosedNoticeTimer) {" in fn
    # 종료가 풀리면(새 문의 재연결) 타이머·숨김 상태를 초기화한다
    assert "clearTimeout(preOrderClosedNoticeTimer); preOrderClosedNoticeTimer = null;" in fn
    assert "preOrderClosedNoticeDismissed = false;" in fn
    # 사장님 미러 보기에서는 자동으로 숨기지 않는다
    assert "} else if (MIRROR_MODE || mirror.active) {" in fn
    assert 'notice.classList.remove("hidden");' in fn
    # 안내가 사라져도 입력창 잠금은 유지된다 (문의 종료 상태)
    assert 'input.placeholder = "문의가 종료되었습니다.";' in fn
    assert "if (send) send.disabled = true;" in fn


def test_closed_notice_flow_poll_reports_closed_until_connect_staff_reopens(client, stub_dk):
    """서버 계약 — 문의가 닫히면 폴링이 pre_order_closed=true, [약국직원연결](connect_staff)로 다시 열면 false."""
    sid = "notice-autohide-0001"
    assert client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "진물 문의"}).status_code == 200
    _admin_login(client)
    closed = client.post(f"/api/admin/chats/{sid}/close-inquiry", json={})
    assert closed.status_code == 200 and closed.json()["pre_order_closed"] is True

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["ok"] is True and polled["pre_order_closed"] is True

    # 닫힌 동안 자유 메시지는 409 pre_order_closed
    blocked = client.post("/api/chat", json={"messages": [{"role": "user", "content": "다시 문의"}], "session_id": sid})
    assert blocked.status_code == 409 and blocked.json()["code"] == "pre_order_closed"

    # 인사 말풍선의 [약국직원연결] 버튼 신호로 다시 연결하면 종료 상태가 풀린다
    reopen = client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "약국직원연결"}], "session_id": sid, "action": "connect_staff"},
    )
    assert reopen.status_code == 200 and reopen.json()["code"] == "staff_connect_requested"
    after = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert after["pre_order_closed"] is False


def test_chat_inline_js_parses_with_esprima_after_notice_change(client):
    import re

    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
