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


def test_play_ding_sound_is_bright_two_tone_chime_with_wav_backup(client):
    html = _chat_html(client)
    assert "function playDingSound()" in html
    fn = html[html.index("function playDingSound()"):html.index("// 👁 미러 모드·첫 페이지 로드 때는 울리지 않는다")]
    assert "if (mirror.active) return;" in fn   # 미러 모드에서는 소리가 나지 않는다
    assert "navigator.vibrate(120)" in fn
    assert "audioCtx" in html and "AudioContext" in html
    # 2음 밝은 차임 E6(1318.51Hz) → A6(1760Hz), 게인 0.35 — 도착 알림의 3음 큰 소리와 구분
    assert "[1318.51, 1760.0].forEach" in fn
    assert 'osc.type = "sine";' in fn
    assert "osc.frequency.value = freq;" in fn
    assert "gain.gain.exponentialRampToValueAtTime(0.35, start + 0.015);" in fn
    assert fn.count("createOscillator()") == 1
    # AudioContext 가 running 이 아니거나 에러가 나면 인라인 <audio> WAV 백업으로 즉시 재생
    assert 'playWavFallback("ding")' in fn
    assert 'ctx.state !== "running"' in fn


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
    # ② 새 assistant 메시지 → 띵, 단 도착 알림 메시지(기존 도착 알림음)·5분 무응답 안내(3초 긴급 알람+5분 팝업)는 중복 금지
    assert "if (isArrivalNotice) scrollToBottom(true);" in fn
    assert "} else if (!isArrivalNotice) {" in fn
    assert "notifyCustomerDing();" in fn
    assert fn.index("} else if (!isArrivalNotice) {") > fn.index('if (msg.role === "assistant" && (!sending || isArrivalNotice || isArrival5mNotice || isArrival7mNotice || isArrival10mNotice)) {')
    # 미러 모드의 메시지 복원(rememberMirrorMessage)은 띵을 울리지 않는다
    mirror_msg = html[html.index("function rememberMirrorMessage(m)"):html.index("function applyMirrorPayload(data, opts)")]
    assert "playDingSound" not in mirror_msg and "notifyCustomerDing" not in mirror_msg


def test_polled_order_status_change_dings_without_duplicate_alert(client):
    html = _chat_html(client)
    poll = html[html.index("async function pollOrder()"):html.index("// ---- 🛵 배달 기사 실시간 위치")]
    assert 'const prevStatus = String((tracker.order && tracker.order.status) || "");' in poll
    assert "checkOrderAlertTransitions(data.order, snapshot);" in poll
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
