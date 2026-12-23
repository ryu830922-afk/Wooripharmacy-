# -*- coding: utf-8 -*-
"""🎉 배달 완료 3초 뒤 감사 종료 화면 전환 (/chat).

연욱님 요청(2026-12-23): "배달 완료되었습니다 후 3초뒤에 우리약국을 이용해주셔서 감사합니다 하고 종료화면 전환해줘"

- `completed`(배달 완료) 감지 → `🎉 배달이 완료되었습니다!` 완료 팝업 표시 후 3초(3000ms) 뒤:
  - 화면 꺼짐 방지(Wake Lock) 즉시 해제(releaseWakeLock)
  - 채팅창 위를 덮는 감사 종료 화면(#completedThanksModal) 오버레이 표시
    · 로고 icon-192.png?v=2 + 🎉 배달이 완료되었습니다! + 우리약국을 이용해주셔서 감사합니다 + [새 주문하기]
  - [새 주문하기] → 오버레이 닫고 resetToFreshSession() 으로 새 세션 · 첫 인사말로 복귀
- 미러 모드(MIRROR_MODE · mirror.active)에서는 자동 전환하지 않는다.
- 취소(cancelled)에는 적용하지 않는다 (completed 전환에서만 예약).
- 중복 타이머 방지(clearTimeout · completedScreenTimer).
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


# ---------------------------------------------------------------------------
# 1. 종료 화면 오버레이 HTML · CSS
# ---------------------------------------------------------------------------

def test_completed_thanks_modal_markup(client):
    html = _chat_html(client)
    assert 'id="completedThanksModal"' in html
    block = _block(html, '<div id="completedThanksModal"', "<!-- 🔔 주문 접수 완료 직후")
    assert 'role="dialog"' in block and 'aria-modal="true"' in block
    assert "hidden" in block.split(">", 1)[0]                  # 기본은 숨김
    assert 'src="/icon-192.png?v=2"' in block
    assert 'id="completedThanksTitle"' in block and "🎉 배달이 완료되었습니다!" in block
    assert 'id="completedThanksDesc"' in block and "우리약국을 이용해주셔서 감사합니다" in block
    assert 'id="completedThanksNewOrder"' in block and "새 주문하기" in block
    assert '$("completedThanksNewOrder").addEventListener("click", handleCompletedThanksNewOrder);' in html


def test_completed_thanks_css_overlay_covers_chat(client):
    html = _chat_html(client)
    css = _block(html, "/* 🎉 배달 완료 3초 뒤 감사 종료 화면", "/* 🔔 주문 접수 완료 직후")
    assert "#completedThanksModal { z-index: 100;" in css
    assert "position: fixed" in html[html.index(".modal {"):html.index(".modal-card {")]
    assert ".completed-thanks-title" in css and ".completed-thanks-desc" in css
    assert ".completed-thanks-btn" in css
    # 상태 팝업(90) · 주문 알림 안내(95)보다 위에 뜬다
    assert "z-index: 90" in html and "z-index: 95" in html


# ---------------------------------------------------------------------------
# 2. 3초 지연 타이머 · 중복 방지 · 미러 모드 제외 · Wake Lock 해제
# ---------------------------------------------------------------------------

def test_completed_thanks_delay_is_3000ms_and_timer_is_single(client):
    html = _chat_html(client)
    assert 'const COMPLETED_THANKS_DELAY_MS = 3000;' in html
    assert "let completedScreenTimer = null;" in html
    clear = _block(html, "function clearCompletedScreenTimer() {", "function hideCompletedThanksScreen() {")
    assert "if (completedScreenTimer) {" in clear
    assert "clearTimeout(completedScreenTimer);" in clear
    assert "completedScreenTimer = null;" in clear
    sched = _block(html, "function scheduleCompletedThanksScreen(orderId) {", "function showCompletedThanksScreen(orderId) {")
    assert "if (MIRROR_MODE || mirror.active) return;" in sched
    assert "clearCompletedScreenTimer();" in sched                        # 중복 타이머 방지
    assert "completedScreenTimer = setTimeout(() => {" in sched
    assert "showCompletedThanksScreen(targetOrderId);" in sched
    assert "}, COMPLETED_THANKS_DELAY_MS);" in sched


def test_completed_thanks_screen_releases_wake_lock_and_replaces_completed_popup(client):
    html = _chat_html(client)
    show = _block(html, "function showCompletedThanksScreen(orderId) {", "function handleCompletedThanksNewOrder() {")
    assert "if (MIRROR_MODE || mirror.active) return;" in show
    assert 'if (statusPopup.open && statusPopup.kind === "completed") closeStatusPopup();' in show
    assert "releaseWakeLock();" in show
    assert 'modal.classList.remove("hidden");' in show
    assert "updateWakeLockBadge" not in show or "releaseWakeLock();" in show
    # releaseWakeLock 이 실제로 Wake Lock 을 해제한다
    rel = _block(html, "async function releaseWakeLock() {", "function updateWakeLock() {")
    assert "sentinel.release()" in rel and "updateWakeLockBadge();" in rel


def test_new_order_button_resets_to_fresh_session_and_hides_overlay(client):
    html = _chat_html(client)
    handler = _block(html, "function handleCompletedThanksNewOrder() {", "async function confirmStatusPopup() {")
    assert "if (mirror.active) return;" in handler
    assert "resetToFreshSession();" in handler
    reset = _block(html, "function resetToFreshSession(opts) {", "// 서버가 알려 준 세션 정보")
    assert "clearCompletedScreenTimer();" in reset
    assert "hideCompletedThanksScreen();" in reset
    hide = _block(html, "function hideCompletedThanksScreen() {", "function scheduleCompletedThanksScreen(orderId) {")
    assert 'modal.classList.add("hidden");' in hide
    assert "rotateSessionId();" in reset and "if (options.welcome !== false) addWelcome();" in reset


# ---------------------------------------------------------------------------
# 3. completed 전환에서만 예약 · cancelled 에는 적용하지 않는다
# ---------------------------------------------------------------------------

def test_completed_thanks_scheduled_only_on_completed_transition(client):
    html = _chat_html(client)
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🚨 10분 무응답 자동 취소")
    done = check[check.index('if (status === "completed" && tracker.lastNotifiedStatus !== "completed") {'):]
    assert 'showStatusPopup({ kind: "completed" });' in done
    assert "scheduleCompletedThanksScreen(orderId);" in done
    assert done.index('showStatusPopup({ kind: "completed" });') < done.index("scheduleCompletedThanksScreen(orderId);")
    # 취소·다른 상태 분기에는 예약 호출이 없다
    cancelled_call = 'if (status === "cancelled")'
    assert "scheduleCompletedThanksScreen" not in check.split('if (status === "completed" && tracker.lastNotifiedStatus !== "completed") {')[0]
    # handleTrackerFinished 는 완료·취소 공통이지만 감사 화면을 예약하지 않는다 (completed 전환에서만)
    finished = _block(html, "function handleTrackerFinished(order) {", "let trackerCheckedAt")
    assert "scheduleCompletedThanksScreen" not in finished
    assert "showCompletedThanksScreen" not in finished
    # 취소 안내 문구는 그대로
    assert 'const text = status === "completed" ? "🎉 배달이 완료되었습니다!" : "주문이 취소되었습니다.";' in finished


def test_new_order_start_clears_pending_thanks_timer(client):
    html = _chat_html(client)
    start = _block(html, "function startTracker(orderId, token, order) {", "function stopTracker(clearSaved) {")
    assert "clearCompletedScreenTimer();" in start
    assert "hideCompletedThanksScreen();" in start
    assert "closeStatusPopup();" in start


# ---------------------------------------------------------------------------
# 4. 인라인 JS 파싱
# ---------------------------------------------------------------------------

def test_inline_js_parses_with_esprima_completed_thanks(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
