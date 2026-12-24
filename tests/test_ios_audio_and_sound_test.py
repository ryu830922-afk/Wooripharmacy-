# -*- coding: utf-8 -*-
"""🔊 iOS 사파리 오디오 언락·인라인 WAV 백업 · 🔔 소리·알림 켜기 버튼 · Zalo/카톡 인앱 안내 · 🛵 주문 진행 상태 팝업.

- iOS Safari 는 제스처 안에서 AudioContext.resume() + 1샘플 무음 버퍼 재생 + <audio> 재생을 해야 소리 잠금이 풀린다.
- playDingSound()는 밝은 2음 차임(E6→A6) + WAV 백업, playArrivalAlert()는 audioCtx.resume() + 3음 차임 + WAV 백업 + 진동.
- 🔔 소리·알림 켜기 버튼: 오디오 잠금 해제 + Notification.requestPermission() + 테스트 차임 + 상태 토스트.
- 네이버·카카오톡·Zalo·페이스북·인스타그램·라인 등 인앱 브라우저에서만 얇은 안내 배너를 보여 준다.
- 🛵 주문 진행 상태 팝업(#statusPopupModal): 준비 중·배달 출발·기사 도착·수동 도착 알림·5/7분·10분 무응답 취소·배달 완료.
  미러 모드(mirror.active)와 첫 페이지 로드 첫 관측(snapshot)에서는 뜨지 않는다.
"""

from __future__ import annotations

import base64
import io
import re
import wave

import pytest


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def _wav_uri(html: str, const_name: str) -> str:
    m = re.search(r"const %s = \"(data:audio/wav;base64,[A-Za-z0-9+/=]+)\";" % const_name, html)
    assert m, const_name
    return m.group(1)


def _decode_wav(uri: str):
    raw = base64.b64decode(uri.split(",", 1)[1])
    return wave.open(io.BytesIO(raw), "rb")


# ---------------------------------------------------------------------------
# 1. iOS Safari 오디오 언락 — AudioContext.resume + 1샘플 무음 버퍼 + <audio> 재생
# ---------------------------------------------------------------------------

def test_ios_safari_unlock_uses_resume_silent_buffer_and_audio_element(client):
    html = _chat_html(client)
    fn = _block(html, "function unlockAudioOnGesture() {", "function unlockWavElements() {")
    assert "if (!audioCtx) audioCtx = new AC();" in fn
    assert 'if (audioCtx.state !== "running")' in fn
    assert "audioCtx.resume()" in fn
    # 1샘플 무음 버퍼 재생 (iOS Safari 필수 언락)
    assert "const buffer = audioCtx.createBuffer(1, 1, 22050);" in fn
    assert "const source = audioCtx.createBufferSource();" in fn
    assert "source.connect(audioCtx.destination);" in fn
    assert "source.start(0);" in fn
    assert "unlockWavElements();" in fn
    # 첫 제스처 이벤트는 touchstart / touchend / pointerdown / click 모두 잡는다
    assert '["pointerdown", "touchstart", "touchend", "click", "keydown"].forEach((evName) => {' in html
    assert "document.addEventListener(evName, unlockAudioOnGesture, { passive: true, capture: true });" in html
    # <audio> 엘리먼트는 제스처 안에서 무음 WAV 를 한 번 재생해 잠금을 푼 뒤 원래 차임으로 되돌린다
    unlock_wav = _block(html, "function unlockWavElements() {", "function playWavFallback(kind) {")
    assert "el.src = SILENT_WAV_DATA_URI;" in unlock_wav
    assert "p = el.play();" in unlock_wav
    assert "el.src = wavUriFor(kind);" in unlock_wav


def test_inline_wav_data_uris_are_valid_wav_files(client):
    html = _chat_html(client)
    ding = _decode_wav(_wav_uri(html, "DING_WAV_DATA_URI"))
    arrival = _decode_wav(_wav_uri(html, "ARRIVAL_WAV_DATA_URI"))
    silent = _decode_wav(_wav_uri(html, "SILENT_WAV_DATA_URI"))
    assert ding.getnchannels() == 1 and ding.getsampwidth() == 2 and ding.getframerate() == 11025
    assert 0.3 <= ding.getnframes() / ding.getframerate() <= 0.5        # 짧은 2음 띵동 차임
    assert arrival.getnchannels() == 1 and arrival.getsampwidth() == 2
    assert 0.6 <= arrival.getnframes() / arrival.getframerate() <= 0.8  # 더 강한 3음 도착 알림
    assert silent.getframerate() == 8000
    assert silent.readframes(silent.getnframes()) == b"\x00" * (silent.getnframes() * 2)  # 완전 무음
    # 인라인 <audio> 엘리먼트 + 프리로드
    assert 'id="dingWav"' in html and 'id="arrivalWav"' in html
    assert "function primeWavElements()" in html and "primeWavElements();" in html
    assert 'data:audio/wav;base64,' in html


# ---------------------------------------------------------------------------
# 2. playDingSound / playArrivalAlert — 이중 엔진 (AudioContext + WAV 백업)
# ---------------------------------------------------------------------------

def test_play_ding_and_arrival_alerts_have_wav_backup_and_vibrate(client):
    html = _chat_html(client)
    ding = _block(html, "function playDingSound() {", "// 👁 미러 모드·첫 페이지 로드 때는 울리지 않는다")
    assert 'playWavFallback("ding")' in ding
    arrival = _block(html, "function playArrivalAlert() {", "// 🔔 손님 화면 '띵' 알림")
    assert "if (mirror.active) return;" in arrival
    assert "resumeAudioContext();" in arrival
    assert "playPingChime();" in arrival
    assert 'playWavFallback("arrival");' in arrival
    assert "navigator.vibrate([220, 100, 220])" in arrival
    # WAV 백업 재생은 잠금 미해제/차단 시 조용히 무시하고, 미러 모드에서는 울리지 않는다
    wav = _block(html, "function playWavFallback(kind) {", "function resumeAudioContext() {")
    assert "if (mirror.active) return false;" in wav
    assert "p = el.play();" in wav
    assert "p.catch(() => {" in wav


# ---------------------------------------------------------------------------
# 3. 🔔 소리·알림 켜기 버튼 — 언락 + Notification.requestPermission() + 테스트 차임 + 토스트
# ---------------------------------------------------------------------------

def test_sound_alert_button_unlocks_audio_requests_permission_and_toasts(client):
    html = _chat_html(client)
    # 인라인 카드 상단(화면 꺼짐 방지 배지 아래)에 작은 버튼
    assert 'id="soundAlertBtn"' in html and "🔔 소리·알림 켜기" in html
    tracker = _block(html, '<section id="tracker"', "<!-- 📋 내 주문 찾기")
    assert 'id="soundAlertBtn"' in tracker
    assert '$("soundAlertBtn").addEventListener("click", handleSoundAlertClick);' in html
    fn = _block(html, "async function handleSoundAlertClick() {", "// 📱 인앱 브라우저 감지 안내 배너")
    assert "if (mirror.active) return;" in fn
    assert "unlockAudioOnGesture();" in fn          # ① 오디오 잠금 해제 (resume + silent buffer + WAV)
    assert "playDingSound();" in fn                  # ③ 테스트 차임 1회
    assert "await requestNotificationPermissionIfSupported();" in fn   # ② 권한 요청
    # ④ 상태 토스트
    assert "🔔 알림음·배너 알림이 켜졌어요!" in fn
    assert "배너 알림 권한이 차단돼 있어요" in fn
    assert "🔔 알림음은 켜졌어요" in fn
    assert "무음 스위치를 꺼 두시면 알림음이 들려요" in fn
    assert "isIOSDevice()" in fn
    # 권한 요청은 지원 브라우저에서만 (미지원은 unsupported 로 끝)
    req = _block(html, "function requestNotificationPermissionIfSupported() {", "// 🔔 주문 접수 시 배너 알림 권한 요청")
    assert 'typeof Notification.requestPermission !== "function"' in req
    assert 'resolve("unsupported")' in req
    assert "Notification.requestPermission(finish)" in req
    # 주문 접수 버튼 클릭(사용자 제스처) 안에서도 아직 묻지 않은(default) 경우에만 한 번 물어본다
    prime = _block(html, "function primeNotificationPermissionOnOrder() {", "function fireOrderAlert(")
    assert 'Notification.permission !== "default"' in prime
    assert 'Notification.requestPermission(() => {})' in prime
    submit = _block(html, "async function submitOrder() {", "// 배달비: 지도 핀 위치가 있으면")
    assert "primeNotificationPermissionOnOrder();" in submit


# ---------------------------------------------------------------------------
# 4. 📱 인앱 브라우저(네이버·카카오톡·Zalo·페이스북·인스타그램·라인 등) 안내 배너
# ---------------------------------------------------------------------------

def test_inapp_browser_banner_detects_inapp_uas_and_excludes_normal_browsers(client):
    html = _chat_html(client)
    assert '<div id="inappBrowserBanner" class="inapp-banner hidden" role="note">' in html
    assert 'id="inappBrowserText"' in html
    assert 'id="inappBrowserCopy"' in html and "링크 복사" in html
    assert 'id="inappBrowserClose"' in html and "닫기" in html
    assert "📱 주문 유지·도착 알림을 위해 Safari로 열어 주세요." in html
    assert "📱 주문 유지·도착 알림을 위해 Chrome으로 열어 주세요." in html
    assert "복사됐어요! Safari/Chrome에 붙여넣어 주세요" in html

    detect = _block(html, "function detectInAppBrowser(uaOverride) {", "function isIosNonStandalone() {")
    for marker in (
        "/NAVER/i.test(ua)",
        "/KAKAOTALK/i.test(ua)",
        "/Zalo/i.test(ua)",
        "/Line\\//i.test(ua)",
        "/FBAN|FBAV/i.test(ua)",
        "/Instagram/i.test(ua)",
    ):
        assert marker in detect, marker
    assert 'if (isStandaloneMode()) return "";' in detect   # 홈 화면 앱 standalone 제외
    assert 'return "";' in detect                            # 일반 Chrome·Safari·삼성 인터넷은 감지 안 됨

    fn = _block(html, "function setupInAppBrowserBanner() {", "const ARRIVAL_5M_TOAST")
    assert "const inApp = detectInAppBrowser();" in fn
    assert "if (!banner || !inApp) return;" in fn          # 일반 크롬·사파리·QR 손님에겐 아예 보이지 않음
    assert "if (MIRROR_MODE || mirror.active) return;" in fn
    assert "sessionStorage.getItem(INAPP_BANNER_CLOSED_KEY)" in fn
    assert 'banner.classList.remove("hidden")' in fn
    assert "setupInAppBrowserBanner();" in html


# ---------------------------------------------------------------------------
# 5. 미러 모드에서는 소리·테스트·팝업이 방해되지 않는다
# ---------------------------------------------------------------------------

def test_mirror_mode_never_plays_sound_or_status_popup(client):
    html = _chat_html(client)
    assert "body.mirror-mode #soundAlertBtn { display: none !important; }" in html
    assert "if (mirror.active) return;" in _block(html, "function playDingSound() {", "// 👁 미러 모드·첫 페이지 로드 때는 울리지 않는다")
    assert "if (mirror.active) return;" in _block(html, "function playArrivalAlert() {", "// 🔔 손님 화면 '띵' 알림")
    assert "if (mirror.active) return;" in _block(html, "async function handleSoundAlertClick() {", "// 📱 인앱 브라우저 감지 안내 배너")
    popup = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "if (mirror.active) return;" in popup
    assert "if (mirror.active) return false;" in _block(html, "function showBrowserNotification(title, body, tag) {", "function requestNotificationPermissionIfSupported() {")


# ---------------------------------------------------------------------------
# 6. 사장님 수동 '도착 알림' — playArrivalAlert 경유 + 첫 1회 건너뛰기 버그 수정
# ---------------------------------------------------------------------------

def test_manual_arrival_ping_uses_play_arrival_alert_and_first_ping_is_not_skipped(client):
    html = _chat_html(client)
    fn = _block(html, "function fireManualArrivalPing(orderId, count, pingAt, alreadySounded) {", "// 🔔 도착 알림(수동 '도착 알림'")
    assert "if (mirror.active) return;" in fn
    assert "if (!alreadySounded) playArrivalAlert();" in fn   # audioCtx.resume() + WAV 백업 + 진동
    assert 'showStatusPopup({ kind: "manual" });' in fn
    # 자동 에스컬레이션과 겹쳐도 매뉴얼 알림을 통째로 건너뛰지 않는다(소리만 겹치지 않게)
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🔔 '이 화면에서 주문 추적을 시작한 뒤'에 들어온 도착 알림인지")
    assert "if (!autoAlertFired) fireManualArrivalPing" not in check
    assert "fireManualArrivalPing(orderId, pingCount, order.manual_arrival_ping_at, autoSoundFired);" in check
    assert "manualPingIsFreshSinceWatch(order.manual_arrival_ping_at)" in check
    # 첫 관측(기준값 설정) 때도 이 화면을 열어 둔 뒤 들어온 알림이면 울린다 — 묵은 알림은 건너뛴다
    fresh = _block(html, "function manualPingIsFreshSinceWatch(pingAt) {", "// 👋 기사 도착 후 손님이 채팅 메시지를 보내면")
    assert "tracker.watchStartedServerMs" in fresh
    assert "return pingMs >= startedMs - 3000;" in fresh
    # 추적 시작 시각을 서버 시각 기준으로 환산 (첫 폴링 지연·실패 사이에 온 알림도 놓치지 않는다)
    poll = _block(html, "async function pollOrder() {", "// ---- 🛵 배달 기사 실시간 위치")
    assert "tracker.watchStartedServerMs = serverNowMs - Math.max(0, Date.now() - tracker.watchStartedAt);" in poll
    assert "tracker.watchStartedAt = Date.now();" in html
    assert "tracker.watchStartedAt = Date.now();" in _block(html, "function restoreTracker() {", "// ---- welcome ----")


# ---------------------------------------------------------------------------
# 7. 배너 알림(Notification) — 권한 granted 일 때 SW showNotification 우선, 안드로이드 크롬 대응
# ---------------------------------------------------------------------------

def test_show_browser_notification_uses_service_worker_ready_and_permission(client):
    html = _chat_html(client)
    fn = _block(html, "function showBrowserNotification(title, body, tag) {", "function requestNotificationPermissionIfSupported() {")
    assert 'if (!notificationSupported() || Notification.permission !== "granted") return false;' in fn
    assert "swRegistration.showNotification(title, options);" in fn
    assert "navigator.serviceWorker.ready.then(finishSw).catch(() => finishSw(null));" in fn
    assert "new Notification(title," in fn                      # 데스크톱 폴백
    assert 'data: { url: "/chat" }' in fn


# ---------------------------------------------------------------------------
# 8. 🛵 주문 진행 상태 팝업 — 모든 전환 순간 팝업 + 소리
# ---------------------------------------------------------------------------

def test_status_popup_modal_exists_with_ack_and_close_buttons(client):
    html = _chat_html(client)
    assert 'id="statusPopupModal"' in html and 'role="alertdialog"' in html
    for marker in ['id="statusPopupTitle"', 'id="statusPopupDesc"', 'id="statusPopupAck"', 'id="statusPopupClose"']:
        assert marker in html, marker
    assert '$("statusPopupAck").addEventListener("click", confirmStatusPopup);' in html
    assert '$("statusPopupClose").addEventListener("click", closeStatusPopup);' in html
    # 상태별 문구
    assert 'preparing: { title: "📦 준비중입니다."' in html
    assert 'delivering: { title: "🛵 배달이 출발했습니다!"' in html
    assert 'arrived: { title: "🛵 배달기사가 도착했습니다!"' in html
    assert '"10m": { title: "🚨 무응답으로 주문 취소합니다.", desc: "재주문 시 배달료 청구됩니다."' in html
    assert 'completed: { title: "🎉 배달이 완료되었습니다!", desc: "우리약국을 이용해주셔서 감사합니다"' in html
    assert "10분 이상 지연 시 배달주문 취소됩니다" in html
    assert "✅ 확인했습니다" in html


def test_status_popup_respects_first_page_load_and_ack_state(client):
    html = _chat_html(client)
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "if (!customerDingArmed) return;" in show                    # 첫 페이지 로드 중에는 뜨지 않는다
    assert 'if (ackMode && order && String(order.customer_arrival_ack_at || "").trim()) return;' in show
    assert 'const ackMode = kind === "arrived" || kind === "manual" || kind === "5m" || kind === "7m";' in show
    # 첫 관측(snapshot)에서는 기존 상태를 기준값으로만 저장하고 팝업·소리를 내지 않는다
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🔔 '이 화면에서 주문 추적을 시작한 뒤'에 들어온 도착 알림인지")
    assert "const snapshot = !!isFirstSnapshot;" in check
    assert "if (!snapshot && !tracker.notifiedKeys.has(arrivedKey)) {" in check
    assert "if (status && status !== prevStatus && !snapshot) {" in check
    assert "if (!snapshot && !tracker.notifiedKeys.has(completedKey)) {" in check
    assert "if (!snapshot && order.arrival_auto_cancelled) notifyUnanswered10m(orderId);" in check
    assert "tracker.firstSnapshot = true;" in html                      # restoreTracker
    assert "tracker.firstSnapshot = !order;" in html                    # startTracker(order 없이 시작)
    poll = _block(html, "async function pollOrder() {", "// ---- 🛵 배달 기사 실시간 위치")
    assert "const snapshot = !!tracker.firstSnapshot;" in poll
    assert "checkOrderAlertTransitions(data.order, snapshot);" in poll


def test_status_popup_triggers_for_every_transition_with_sound(client):
    html = _chat_html(client)
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🔔 '이 화면에서 주문 추적을 시작한 뒤'에 들어온 도착 알림인지")
    # 1) preparing — 띵 + 팝업
    prep = check[check.index('if (status === "preparing") {'):check.index('} else if (status === "delivering") {')]
    assert "playDingSound();" in prep and 'showStatusPopup({ kind: "preparing" });' in prep
    # 2) delivering — 띵 + 팝업 (기사 번호/ETA 1줄)
    deliv = check[check.index('} else if (status === "delivering") {'):check.index('if (status === "completed" && tracker.lastNotifiedStatus !== "completed") {')]
    assert "playDingSound();" in deliv and 'showStatusPopup({ kind: "delivering" });' in deliv
    desc = _block(html, "function statusPopupDescFor(kind, order) {", "function showStatusPopup(opts) {")
    assert "o.driver_plate" in desc and "o.eta_minutes" in desc and '"도착 예정: 약 " + eta + "분"' in desc
    # 3) 기사 도착 — playArrivalAlert + 팝업
    arrived = check[check.index("if (arrivedAt && arrivedAt !== tracker.lastArrivedAt) {"):check.index("// 🔔 기사 도착 후 무응답 자동 에스컬레이션")]
    assert "playArrivalAlert();" in arrived and 'showStatusPopup({ kind: "arrived" });' in arrived
    # 4) 5분/7분 자동 알림 — 약 3초 긴급 알람(playUrgent3sAlarm) + 팝업
    auto = _block(html, "function fireArrivalAutoAlert(orderId, stage) {", "function renderManualPingNotice(count, pingAt) {")
    assert "playUrgent3sAlarm();" in auto and "showStatusPopup({ kind: stage });" in auto
    # 5) 10분 무응답 자동 취소 — 띵 + 팝업
    assert 'if (stage === "10m") {' in auto and "notifyUnanswered10m(orderId);" in auto
    ten = _block(html, "function notifyUnanswered10m(orderId) {", "// 🔔 '이 화면에서 주문 추적을 시작한 뒤'")
    assert "playDingSound();" in ten and 'showStatusPopup({ kind: "10m" });' in ten
    # 6) completed — 띵 + 팝업
    done = check[check.index('if (status === "completed" && tracker.lastNotifiedStatus !== "completed") {'):check.index("// 🚨 10분 무응답 자동 취소")]
    assert "playDingSound();" in done and 'showStatusPopup({ kind: "completed" });' in done
    assert "우리약국을 이용해주셔서 감사합니다" in done


def test_status_popup_ack_button_sends_ack_arrival_and_syncs_cards(client):
    html = _chat_html(client)
    confirm = _block(html, "async function confirmStatusPopup() {", "async function handleSoundAlertClick() {")
    assert 'if (statusPopup.ackMode) { await confirmArrivalAckFromPopup(typeof arguments[0] === "string" ? arguments[0] : "confirmed"); return; }' in confirm
    assert "closeStatusPopup();" in confirm
    ack = _block(html, "async function confirmArrivalAckFromPopup() {", "// 🔔 '소리·알림 켜기' 버튼")
    assert '"/ack-arrival"' in ack
    assert "closeStatusPopup();" in ack
    assert "renderTracker();" in ack
    assert "syncArrivalAckButtons();" in ack
    assert "tracker.order = data.order;" in ack
    # 완료·취소로 트래커가 멈춰도 방금 띄운 팝업은 닫지 않는다 (새 주문 추적을 시작할 때만 닫는다)
    stop = _block(html, "function stopTracker(clearSaved) {", "function hideTrackerForAddMedicine() {")
    assert "closeStatusPopup" not in stop
    start = _block(html, "function startTracker(orderId, token, order) {", "function stopTracker(clearSaved) {")
    assert "closeStatusPopup();" in start


@pytest.mark.parametrize("path", ["/chat"])
def test_inline_js_parses_with_esprima_ios_audio(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
