# -*- coding: utf-8 -*-
"""🔔 손님 주문창 '띵' 알림 — 새 채팅 메시지 · 주문 상태 변경 시 가벼운 차임 + 짧은 진동.

- playDingSound(): 가벼운 단일 '띵' 차임 + navigator.vibrate(120) — 도착 알림(playArrivalAlert)의 큰 소리와 구분
- notifyCustomerDing(): 미러 모드(mirror.active)와 첫 페이지 로드(customerDingArmed=false) 때는 울리지 않는다
- 트리거 ①: 폴링으로 새 assistant / staff 메시지 추가 (단, 도착 알림 메시지는 기존 도착 알림음과 중복 금지)
- 트리거 ②: 폴링으로 주문 상태(order.status)가 이전과 바뀌었을 때 — 이미 도착·완료 알림음을 울린 경우엔 중복 금지
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client):
    return client.get("/chat").text


def test_play_ding_sound_is_light_single_chime_with_short_vibrate(client):
    html = _chat_html(client)
    assert "function playDingSound()" in html
    fn = html[html.index("function playDingSound()"):html.index("// 👁 미러 모드·첫 페이지 로드 때는 울리지 않는다")]
    assert "navigator.vibrate(120)" in fn
    assert "audioCtx" in fn and "AudioContext" in fn
    # 단일 가벼운 음(도착 알림의 3음 차임·큰 게인과 구분)
    assert 'osc.type = "sine";' in fn
    assert "osc.frequency.value = 1318.51;" in fn
    assert "gain.gain.exponentialRampToValueAtTime(0.18, now + 0.015);" in fn
    assert fn.count("createOscillator()") == 1


def test_notify_customer_ding_skips_mirror_and_first_page_load(client):
    html = _chat_html(client)
    fn = html[html.index("function notifyCustomerDing()"):html.index("const ARRIVAL_5M_TOAST")]
    assert "if (mirror.active) return;" in fn
    assert "if (!customerDingArmed) return;" in fn
    assert "playDingSound();" in fn
    # 첫 로드(초기 복원)가 끝난 뒤에만 armed — init 체인의 마지막에 세팅
    assert "let customerDingArmed = false;" in html
    assert "customerDingArmed = true;" in html
    init = html[html.index("loadShop()\n    .then("):html.index("// 3초마다 새 메시지")]
    assert "syncQuickOrderButtons();\n      customerDingArmed = true;" in init


def test_polled_staff_and_assistant_messages_ding_except_arrival_notice(client):
    html = _chat_html(client)
    fn = html[html.index("function handlePolledMessage(msg)"):html.index("async function pollSessionMessages()")]
    # ① 직원 답장(staff) → 띵
    staff_branch = fn[fn.index('if (msg.role === "staff") {'):fn.index('if (msg.role === "user") {')]
    assert "notifyCustomerDing();" in staff_branch
    # ② 새 assistant 메시지 → 띵, 단 도착 알림 메시지(기존 도착 알림음)는 중복 금지
    assert "if (isArrivalNotice) scrollToBottom(true);" in fn
    assert "if (!isArrivalNotice) notifyCustomerDing();" in fn
    assert fn.index("if (!isArrivalNotice) notifyCustomerDing();") > fn.index('if (msg.role === "assistant" && (!sending || isArrivalNotice)) {')
    # 미러 모드의 메시지 복원(rememberMirrorMessage)은 띵을 울리지 않는다
    mirror_msg = html[html.index("function rememberMirrorMessage(m)"):html.index("function applyMirrorPayload(data, opts)")]
    assert "playDingSound" not in mirror_msg and "notifyCustomerDing" not in mirror_msg


def test_polled_order_status_change_dings_without_duplicate_alert(client):
    html = _chat_html(client)
    poll = html[html.index("async function pollOrder()"):html.index("// ---- 🛵 배달 기사 실시간 위치")]
    assert 'const prevStatus = String((tracker.order && tracker.order.status) || "");' in poll
    assert "checkOrderAlertTransitions(data.order);" in poll
    assert 'const nextStatus = String(data.order.status || "");' in poll
    assert "if (prevStatus && nextStatus && prevStatus !== nextStatus && tracker.notifiedKeys.size === keysBefore) {" in poll
    assert "notifyCustomerDing();" in poll
    # 첫 폴링(prevStatus 없음)에는 울리지 않는다
    assert poll.index("const prevStatus") < poll.index("notifyCustomerDing();")


@pytest.mark.parametrize("path", ["/chat", "/admin", "/driver/WR-20261223-001"])
def test_inline_js_parses_with_esprima_customer_ding(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
