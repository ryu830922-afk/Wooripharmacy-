# -*- coding: utf-8 -*-
"""🎉 배달 완료 1초 뒤 감사 종료 화면 전환 (/chat).

연욱님 요청(2026-12-23): "배달 완료되었습니다 후 3초뒤에 우리약국을 이용해주셔서 감사합니다 하고 종료화면 전환해줘"
연욱님 요청(2026-12-24): "새주문하기는 없애줘 그냥 위에 문구만 나오게해줘 그리고 1초안에 팝업창 자동꺼지게해줘"
                       "완료 팝업창 후에는 주문창 초기화 되면서 자동꺼지게해줘"
                       "우리약국을 이용해주셔서 감사합니다 밑에 닫기버튼 누를수있게해줘 닫기누르면 창꺼지게해줘"

- `completed`(배달 완료) 감지 → `🎉 배달이 완료되었습니다!` 완료 팝업 표시 후 1초(1000ms) 뒤:
  - 완료 팝업(#statusPopupModal) 즉시 닫기
  - 화면 꺼짐 방지(Wake Lock) 즉시 해제(releaseWakeLock)
  - 주문창을 백그라운드에서 새 세션으로 초기화(resetToFreshSession: 장바구니·주문 토큰·채팅 세션 정리 + 첫 인사)
  - 가능하면 window.close() 시도 (브라우저가 막으면 아래 감사 종료 화면 유지)
  - 채팅창 위를 덮는 감사 종료 화면(#completedThanksModal) 오버레이 표시
    · 로고 icon-192.png?v=2 + 🎉 배달이 완료되었습니다! + 우리약국을 이용해주셔서 감사합니다 + [닫기]
    · [새 주문하기] 버튼은 없다
  - [닫기] → 주문창을 한 번 더 초기화(멱등) + window.close() 시도 → 150ms 뒤 창이 열려 있으면 감사 화면을 닫아 새 /chat 화면을 보여 준다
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

def test_completed_thanks_modal_markup_has_close_button_and_no_new_order_button(client):
    html = _chat_html(client)
    assert 'id="completedThanksModal"' in html
    block = _block(html, '<div id="completedThanksModal"', "<!-- 🔔 주문 접수 완료 직후")
    assert 'role="dialog"' in block and 'aria-modal="true"' in block
    assert "hidden" in block.split(">", 1)[0]                  # 기본은 숨김
    assert 'src="/icon-192.png?v=2"' in block
    assert 'id="completedThanksTitle"' in block and "🎉 배달이 완료되었습니다!" in block
    assert 'id="completedThanksDesc"' in block and "우리약국을 이용해주셔서 감사합니다" in block
    # 🚪 우리약국을 이용해주셔서 감사합니다 밑에 [닫기] 버튼 하나만 — [새 주문하기] 는 없다
    assert 'id="completedThanksClose"' in block and ">닫기</button>" in block
    assert "새 주문하기" not in block
    assert "completedThanksNewOrder" not in block
    assert "completedThanksNewOrder" not in html
    assert "handleCompletedThanksNewOrder" not in html
    assert '$("completedThanksClose").addEventListener("click", handleCompletedThanksClose);' in html


def test_completed_thanks_css_overlay_covers_chat(client):
    html = _chat_html(client)
    css = _block(html, "/* 🎉 배달 완료 1초 뒤 감사 종료 화면", "/* 🔔 주문 접수 완료 직후")
    assert "#completedThanksModal { z-index: 100;" in css
    assert "position: fixed" in html[html.index(".modal {"):html.index(".modal-card {")]
    assert ".completed-thanks-title" in css and ".completed-thanks-desc" in css
    assert ".completed-thanks-close" in css
    assert ".completed-thanks-btn" not in html
    # 상태 팝업(90) · 주문 알림 안내(95)보다 위에 뜬다
    assert "z-index: 90" in html and "z-index: 95" in html


# ---------------------------------------------------------------------------
# 2. 1초 지연 타이머 · 중복 방지 · 미러 모드 제외 · Wake Lock 해제
# ---------------------------------------------------------------------------

def test_completed_thanks_delay_is_1000ms_and_timer_is_single(client):
    html = _chat_html(client)
    assert 'const COMPLETED_THANKS_DELAY_MS = 1000;' in html
    assert 'const COMPLETED_THANKS_DELAY_MS = 3000;' not in html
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


def test_completed_thanks_screen_closes_popup_resets_background_and_attempts_window_close(client):
    html = _chat_html(client)
    show = _block(html, "function showCompletedThanksScreen(orderId) {", "// 🚪 감사 종료 화면 [닫기]")
    assert "if (MIRROR_MODE || mirror.active) return;" in show
    # 🎉 완료 팝업이 떠 있으면 감사 종료 화면으로 대체하며 즉시 닫는다 (팝업이 뒤에 남지 않는다)
    assert "if (statusPopup.open) closeStatusPopup();" in show
    assert "releaseWakeLock();" in show
    # 🧹 완료 팝업 뒤 주문창을 백그라운드에서 초기화 (장바구니·주문 토큰·채팅 세션 + 첫 인사)
    assert "resetToFreshSession();" in show
    assert "modal.classList.remove(\"hidden\");" in show
    # 🪟 가능하면 창을 닫고, 브라우저가 막으면 감사 종료 화면을 유지한다
    assert "try { window.close(); } catch (_) {" in show
    assert show.index("closeStatusPopup();") < show.index("resetToFreshSession();") < show.index("modal.classList.remove(\"hidden\");")
    # releaseWakeLock 이 실제로 Wake Lock 을 해제한다
    rel = _block(html, "async function releaseWakeLock() {", "function updateWakeLock() {")
    assert "sentinel.release()" in rel and "updateWakeLockBadge();" in rel


def test_completed_thanks_close_button_resets_and_hides_after_150ms_fallback(client):
    html = _chat_html(client)
    handler = _block(html, "function handleCompletedThanksClose() {", "async function confirmStatusPopup() {")
    assert "if (mirror.active) return;" in handler
    # ① 주문 화면·장바구니·저장된 주문 토큰·채팅 세션 초기화 (이미 초기화됐어도 멱등)
    assert "resetToFreshSession({ keepThanksScreen: true });" in handler
    # ② 창 닫기 시도 (브라우저가 막아도 오류 없음)
    assert "try { window.close(); } catch (_) {" in handler
    # ③ 150ms 뒤 창이 열려 있으면 감사 화면을 닫아 새 /chat 화면을 보여 준다
    assert handler.index("resetToFreshSession({ keepThanksScreen: true });") < handler.index("try { window.close(); }")
    assert handler.index("try { window.close(); }") < handler.index("setTimeout(() => {")
    assert "}, 150);" in handler
    assert "hideCompletedThanksScreen();" in handler
    # 감사 화면을 유지한 채 초기화할 수 있도록 keepThanksScreen 옵션을 지원한다
    reset = _block(html, "function resetToFreshSession(opts) {", "// 서버가 알려 준 세션 정보")
    assert "if (!options.keepThanksScreen) hideCompletedThanksScreen();" in reset
    hide = _block(html, "function hideCompletedThanksScreen() {", "function scheduleCompletedThanksScreen(orderId) {")
    assert 'modal.classList.add("hidden");' in hide
    # 감사 화면을 닫을 때 남은 150ms 타이머도 정리한다
    assert "if (completedCloseTimer) {" in hide and "clearTimeout(completedCloseTimer);" in hide


def test_reset_to_fresh_session_clears_cart_tracker_token_and_rotates_session(client):
    html = _chat_html(client)
    reset = _block(html, "function resetToFreshSession(opts) {", "// 서버가 알려 준 세션 정보")
    assert "clearCompletedScreenTimer();" in reset
    assert "hideCompletedThanksScreen();" in reset
    assert "localStorage.removeItem(ORDER_KEY);" in reset
    assert "localStorage.removeItem(CART_KEY);" in reset
    assert "cart = [];" in reset
    assert "tracker.orderId = null;" in reset
    assert "tracker.token = null;" in reset
    assert "rotateSessionId();" in reset
    assert "if (options.welcome !== false) addWelcome();" in reset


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
