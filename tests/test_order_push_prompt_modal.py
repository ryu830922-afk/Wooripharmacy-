# -*- coding: utf-8 -*-
"""🔔 주문 접수 완료 직후 중앙 팝업(#orderPushPromptModal) — 도착·진행 알림 받기 안내.

- 주문 성공(POST /api/orders) 직후 startTracker 다음에 showOrderPushPrompt(order_id) 호출
- Push 지원 브라우저: 제목 '🔔 배달 도착·진행 알림 받기' · 설명 · 초록 [🔔 알림 받기] / [나중에]
- iOS 사파리 일반 탭(isIOSDevice() && !isStandaloneMode()): '📱 잠금화면 알림 받기 안내' · [확인]
- 미러 모드·이미 구독된 주문(woori_order_push_order_v1 === order_id) 제외 · 같은 주문 1회 가드
- 🛵 주문 진행 상태 팝업(#statusPopupModal)이 뜰 때마다 같은 제목·본문으로 브라우저 알림도 함께
  띄우고(preparing · delivering · arrived/manual/5m/7m · 10m · completed 전부), tag 로 중복을 억제한다.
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
# 1. 모달 HTML/CSS
# ---------------------------------------------------------------------------

def test_order_push_prompt_modal_html_css_and_buttons(client):
    html = _chat_html(client)
    assert 'id="orderPushPromptModal"' in html
    assert 'role="dialog"' in html and 'aria-modal="true"' in html
    for marker in (
        'id="orderPushPromptTitle"',
        'id="orderPushPromptDesc"',
        'id="orderPushPromptAllow"',
        'id="orderPushPromptLater"',
    ):
        assert marker in html, marker

    # Push 지원 브라우저 기본 문구
    assert "🔔 배달 도착·진행 알림 받기" in html
    assert "화면이 꺼져 있어도 준비중 · 배달 출발 · 기사 도착 알림을 바로 보내드려요!" in html
    assert "🔔 알림 받기" in html
    assert "나중에" in html

    # 기존 #statusPopupModal 스타일과 통일된 중앙 카드 + 큰 초록 버튼
    assert "#orderPushPromptModal { z-index: 95; background: rgba(15,23,42,.62); }" in html
    assert ".order-push-prompt-card" in html
    assert "background: #16a34a;" in html
    assert ".order-push-prompt-allow" in html
    assert ".order-push-prompt-later" in html

    # 미러 모드에서는 숨김
    assert "body.mirror-mode #orderPushPromptModal { display: none !important; }" in html

    # 버튼 이벤트 바인딩
    assert '$("orderPushPromptAllow").addEventListener("click", handleOrderPushPromptAllow);' in html
    assert '$("orderPushPromptLater").addEventListener("click", closeOrderPushPrompt);' in html
    assert 'if (!$("orderPushPromptModal").classList.contains("hidden")) closeOrderPushPrompt();' in html


# ---------------------------------------------------------------------------
# 1-b. ⚠️ 주문창 임의 닫기 금지 — 빨간 강조 경고 박스 (설명 아래, 버튼 위)
# ---------------------------------------------------------------------------

def test_order_push_prompt_red_warning_box_html_order_and_styles(client):
    html = _chat_html(client)
    modal = _block(html, '<div id="orderPushPromptModal"', '<!-- 🔔 iOS 사파리 오디오 백업용 인라인 WAV')

    # 경고 박스 마크업 — 강한 빨간 강조 문구
    assert (
        '<div class="order-push-warn">\n'
        "      <strong>⚠️ 주문창을 임의로 닫지 마세요!</strong>\n"
        "      <span>주문창을 닫을 시 주문 진행 상황을 확인 할 수 없습니다.</span>\n"
        "    </div>"
    ) in modal
    assert "<span>주문창을 닫을 시 주문 진행 상황을 확인 할 수 없습니다.</span>" in modal
    assert "확인 할 수 없습니다" in modal
    assert "<span>주문창을 닫을 시 주문 진행 상황을 알 수 없습니다.</span>" not in html

    # 배치: 설명 바로 아래, [🔔 알림 받기] 버튼 바로 위 (어느 모드든 같은 정적 마크업 = 동일하게 표시)
    assert modal.index('id="orderPushPromptDesc"') < modal.index('class="order-push-warn"') < modal.index('id="orderPushPromptAllow"')
    assert modal.index('class="order-push-warn"') < modal.index('id="orderPushPromptLater"')

    # CSS — 연빨간 배경 · 빨간 테두리 · 좌측 강조 바 · 진한 빨간 글씨 · 굵은 strong
    css = _block(html, ".order-push-warn {", ".order-push-prompt-allow {")
    assert "background: #fef2f2;" in css
    assert "border: 1.5px solid #dc2626;" in css
    assert "border-left: 4px solid #dc2626;" in css
    assert "border-radius:" in css
    assert "color: #991b1b;" in css
    assert ".order-push-warn strong" in css
    assert "color: #b91c1c;" in css
    assert "font-weight: 800;" in css
    assert "padding: 12px" in css
    assert "line-height: 1.5;" in css

    # 두 모드 모두에서 경고 박스를 숨기거나 문구를 바꾸지 않는다 (Push/iOS 분기 코드에 손대지 않음)
    fn = _block(html, "function showOrderPushPrompt(orderId) {", "function closeOrderPushPrompt() {")
    assert "orderPushWarn" not in fn
    assert "order-push-warn" not in fn


# ---------------------------------------------------------------------------
# 2. 모드 분기 · 제외/1회 가드
# ---------------------------------------------------------------------------

def test_order_push_prompt_modes_and_exclusions(client):
    html = _chat_html(client)
    assert 'let pushPromptShownForOrderId = "";' in html

    fn = _block(html, "function orderPushPromptMode() {", "function closeOrderPushPrompt() {")
    # Push 지원 브라우저 vs iOS 사파리 일반 탭
    assert 'if (isIOSDevice() && !isStandaloneMode()) return "ios";' in fn
    assert 'if (orderPushSupported()) return "push";' in fn

    # 미러 모드 제외 · 같은 주문 1회 가드 · 이미 구독된 주문 제외
    assert "if (mirror.active) return false;" in fn
    assert "if (pushPromptShownForOrderId === id) return false;" in fn
    assert "if (orderPushEnabledFor(id)) return false;" in fn
    assert "pushPromptShownForOrderId = id;" in fn
    assert 'if (!modal) return false;' in fn

    # iOS Safari 일반 탭 안내 문구
    assert "📱 잠금화면 알림 받기 안내" in fn
    assert "아이폰은 화면 아래 [공유] → [홈 화면에 추가]를 누르시면 잠금화면 알림을 받으실 수 있어요." in fn
    assert 'allow.textContent = "확인";' in fn
    assert 'later.classList.add("hidden");' in fn

    # Push 지원 브라우저 문구
    assert 'title.textContent = "🔔 배달 도착·진행 알림 받기";' in fn
    assert 'desc.textContent = "화면이 꺼져 있어도 준비중 · 배달 출발 · 기사 도착 알림을 바로 보내드려요!";' in fn
    assert 'allow.textContent = "🔔 알림 받기";' in fn
    assert 'later.classList.remove("hidden");' in fn

    close_fn = _block(html, "function closeOrderPushPrompt() {", "// 🔔 중앙 팝업 [🔔 알림 받기]")
    assert 'orderPushPrompt.open = false;' in close_fn
    assert 'modal.classList.add("hidden");' in close_fn


def test_order_push_prompt_allow_runs_subscribe_unlock_closes_and_toasts(client):
    html = _chat_html(client)
    fn = _block(html, "async function handleOrderPushPromptAllow() {", "// 🔔 인라인 WAV data URI")
    assert "if (mirror.active) return;" in fn
    assert 'if (mode === "ios") { closeOrderPushPrompt(); return; }' in fn
    assert "unlockAudioOnGesture();" in fn
    assert "subscribed = await handleOrderPushClick({ silent: true });" in fn
    assert "closeOrderPushPrompt();" in fn
    assert "🔔 잠금화면 알림이 켜졌어요!" in fn
    assert "toast(" in fn

    # 기존 VAPID 구독 플로우는 그대로 유지 — [🔔 알림 받기]가 이 플로우를 재사용
    flow = _block(html, "async function handleOrderPushClick() {", "function isIOSDevice() {")
    assert "unlockAudioOnGesture();" in flow
    assert "requestNotificationPermissionIfSupported()" in flow
    assert "getOrderPushRegistration()" in flow
    assert 'fetch("/api/push/config"' in flow
    assert "reg.pushManager.subscribe({" in flow
    assert "userVisibleOnly: true" in flow
    assert "applicationServerKey: urlBase64ToUint8Array(cfg.public_key)" in flow
    assert '"/push/subscribe"' in flow
    assert "body.token = token" in flow
    assert "return true;" in flow and "return false;" in flow
    assert "if (!silent) toast(" in flow
    assert '$("orderPushBtn").addEventListener("click", handleOrderPushClick);' in html


# ---------------------------------------------------------------------------
# 3. 표시 시점 — 새 주문 접수 성공 직후(startTracker 다음), 약 추가 접수에서는 제외
# ---------------------------------------------------------------------------

def test_order_push_prompt_called_right_after_new_order_success(client):
    html = _chat_html(client)
    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    call = "startTracker(data.order_id, data.order_token, data.order);\n      // 🔔 주문 접수 완료 직후 — 도착·진행 잠금화면 알림 받기 중앙 팝업 (미러 모드·이미 켠 주문 제외, 같은 주문 1회만)\n      const pushPromptOpened = showOrderPushPrompt(data.order_id);"
    assert call in submit
    assert submit.index("startTracker(data.order_id, data.order_token, data.order);") < submit.index("showOrderPushPrompt(data.order_id);")
    # 실패·다른 경로에서는 부르지 않는다 (주문 성공 경로의 startTracker 바로 다음 한 곳뿐)
    assert submit.count("showOrderPushPrompt(") == 1

    add_items = _block(html, "async function submitAddItems() {", "// ---- 🛡️ 화면 꺼짐 방지")
    assert "showOrderPushPrompt(" not in add_items


# ---------------------------------------------------------------------------
# 4. 🛵 팝업이 뜰 때마다 같은 제목·본문으로 브라우저 알림 + tag 중복 억제
# ---------------------------------------------------------------------------

def test_status_popup_sends_matching_browser_notification_for_every_kind(client):
    html = _chat_html(client)
    popup = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "if (mirror.active) return;" in popup
    assert "if (!customerDingArmed) return;" in popup
    assert "const titleText = preset.title;" in popup
    assert "const descText = statusPopupDescFor(kind, order);" in popup
    assert "if (title) title.textContent = titleText;" in popup
    assert "if (desc) desc.textContent = descText;" in popup
    assert "showBrowserNotification(titleText, descText, statusPopupNotificationTag(kind, order));" in popup
    # 모달을 붙이기 전(ack 완료 등)에 return 되면 알림도 뜨지 않는다 — 알림 호출은 마지막에 한 번
    assert popup.count("showBrowserNotification(") == 1
    assert popup.index("modal.classList.remove(\"hidden\");") < popup.index("showBrowserNotification(")

    # 대상 단계 전부 — preparing · delivering · arrived/manual/5m/7m · 10m · completed
    for key in ("preparing:", "delivering:", "arrived:", "manual:", '"5m":', '"7m":', '"10m":', "completed:"):
        assert key in html, key
    for marker in (
        'showStatusPopup({ kind: "preparing" });',
        'showStatusPopup({ kind: "delivering" });',
        'showStatusPopup({ kind: "arrived" });',
        'showStatusPopup({ kind: "manual" });',
        'showStatusPopup({ kind: stage });',
        'showStatusPopup({ kind: "10m" });',
        'showStatusPopup({ kind: "completed" });',
    ):
        assert marker in html, marker

    # tag — 단계·주문·발생 시각으로 구분해 같은 폴링에서 두 번 호출되지 않게
    tag_fn = _block(html, "function statusPopupNotificationTag(kind, order) {", "function showStatusPopup(opts) {")
    assert 'if (kind === "arrived") return orderId + ":popup:arrived:"' in tag_fn
    assert 'if (kind === "manual") return orderId + ":popup:manual:"' in tag_fn
    assert 'if (kind === "5m" || kind === "7m") return orderId + ":popup:" + kind + ":"' in tag_fn
    assert 'if (kind === "10m") return orderId + ":popup:10m";' in tag_fn
    assert 'if (kind === "completed") return orderId + ":popup:completed";' in tag_fn
    assert 'return orderId + ":popup:" + kind;' in tag_fn

    # showBrowserNotification — 권한 granted 일 때만 · 같은 tag 중복 억제
    notif = _block(html, "function showBrowserNotification(title, body, tag) {", "function requestNotificationPermissionIfSupported() {")
    assert "if (mirror.active) return false;" in notif
    assert 'if (!notificationSupported() || Notification.permission !== "granted") return false;' in notif
    assert "if (sentBrowserNotificationTags.has(notifTag)) return false;" in notif
    assert "sentBrowserNotificationTags.add(notifTag);" in notif
    assert "const sentBrowserNotificationTags = new Set();" in html

    # 예전 팝업 뒷부분의 개별 showBrowserNotification 호출은 제거 — 같은 폴링에 알림이 2번 뜨지 않는다
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🚨 10분 무응답 자동 취소")
    assert "showBrowserNotification(" not in check
    manual = _block(html, "function fireManualArrivalPing(", "// 🔔 도착 알림(수동")
    assert "showBrowserNotification(" not in manual
    auto = _block(html, "function fireArrivalAutoAlert(orderId, stage) {", "function renderManualPingNotice(count, pingAt) {")
    assert "showBrowserNotification(" not in auto
    ten = _block(html, "function notifyUnanswered10m(orderId) {", "// 🔔 '이 화면에서 주문 추적을 시작한 뒤'")
    assert 'showStatusPopup({ kind: "10m" });' in ten


# ---------------------------------------------------------------------------
# 5. 인라인 JS 파싱
# ---------------------------------------------------------------------------

def test_inline_js_parses_with_esprima_order_push_prompt(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
