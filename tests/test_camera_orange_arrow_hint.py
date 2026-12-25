# -*- coding: utf-8 -*-
"""📷 계좌이체 캡쳐본 안내 시 카메라 버튼(📷) 위 주황색 화살표 5초 표시.

연욱님 요청(2026-12-24):
"계좌이체선택하셨으므로 이체 후 캡쳐본 보내주세요 메세지 안내시 카메라 모양에
 누를수 있도록 화살표 주황색으로 3초만 표시해줘"

검증:
- 하단 입력창 카메라 버튼(#chatPhotoBtn) 바로 위에 주황색(#ea580c·#f97316) 화살표(#cameraHintArrow)가
  위치하고, 아래로 향하는 ▼ 와 '사진 첨부' 라벨, 위아래 바운스 애니메이션을 가진다.
- pointer-events: none · 높은 z-index · 카메라 버튼 주황 링 글로우(.camera-hint-ring).
- 표시 시간은 정확히 5000ms (CAMERA_HINT_DURATION_MS = 5000).
- 트리거 문구 '계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요' 와 맞춤법 변형(캡처본 등)을 잡는다.
- 폴링(handlePolledMessage)·복원(restoreChatSession)·AI 답변(sendMessage)에서 호출되며
  같은 메시지 id 는 다시 띄우지 않는다(메모리 Set + sessionStorage).
- 카메라 버튼을 누르면 남은 시간과 상관없이 즉시 숨긴다.
- 미러 모드(/chat?admin_order=...)에서는 표시하지 않는다.
- 인라인 JS esprima 문법 검사 통과.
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


def _js_regex_from_html(html: str) -> str:
    """isCameraTransferHintText 안의 JS 정규식 리터럴(이체 후 ... 보내 주세요)을 꺼낸다."""
    m = re.search(r"return /(이체.*?보내\\s\*주세요)/\.test\(s\);", html)
    assert m, "이체 후 캡쳐본 정규식을 찾지 못했다"
    return m.group(1)


# ---------------------------------------------------------------------------
# 1. 주황색 화살표 요소 · CSS
# ---------------------------------------------------------------------------

def test_arrow_element_sits_right_above_camera_button(client):
    html = _chat_html(client)
    row = _block(html, '<div class="composer-row">', '<textarea id="chatInput"')
    assert 'id="chatPhotoBtn"' in row
    arrow_at = row.index('id="cameraHintArrow"')
    btn_at = row.index('id="chatPhotoBtn"')
    assert btn_at < arrow_at   # 카메라 버튼 바로 뒤(같은 입력줄)에 붙어 있다
    arrow_tag = row[arrow_at:row.index("</div>", arrow_at)]
    assert "camera-hint-arrow hidden" in arrow_tag   # 처음에는 숨김
    assert 'class="camera-hint-pill">사진 첨부<' in arrow_tag
    assert 'class="camera-hint-tri"' in arrow_tag and "▼" in arrow_tag   # 아래를 향하는 화살표
    assert 'role="note"' in arrow_tag
    assert "계좌이체 캡쳐본" in arrow_tag


def test_arrow_css_is_orange_above_button_with_bounce(client):
    html = _chat_html(client)
    css = _block(html, "/* 📷 계좌이체 캡쳐본 안내 시 카메라 버튼 위 주황색 화살표", ".photo-input { display: none; }")
    # 입력줄을 기준으로 절대 배치 — 카메라 버튼(왼쪽 42px) 위, 아래를 향한다
    assert ".composer-row { display: flex; align-items: flex-end; gap: 8px; position: relative; overflow: visible; }" in html
    assert ".camera-hint-arrow {" in css
    assert "position: absolute;" in css
    assert "left: 21px;" in css
    assert "bottom: calc(100% + 6px);" in css
    assert "transform: translateX(-50%);" in css
    assert "pointer-events: none;" in css
    assert "z-index: 80;" in css
    # 주황색
    assert "background: #ea580c;" in css
    assert "color: #f97316;" in css
    assert "box-shadow: 0 3px 10px rgba(234,88,12,.45);" in css
    # 위아래로 살랑이는 바운스
    assert "@keyframes camera-hint-bounce" in css
    assert "animation: camera-hint-bounce 0.55s ease-in-out infinite alternate;" in css
    assert "translate(-50%, -7px)" in css
    # 카메라 버튼 자체에 주황 링 글로우
    assert ".composer-row .photo-btn.camera-hint-ring {" in css
    assert "border-color: #f97316;" in css
    assert "rgba(249,115,22,.55)" in css
    assert "@keyframes camera-hint-ring-pulse" in css
    assert "animation: camera-hint-ring-pulse 0.6s ease-in-out infinite alternate;" in css
    # 움직임 줄이기 설정 존중
    assert "prefers-reduced-motion: reduce" in css
    assert ".camera-hint-arrow, .composer-row .photo-btn.camera-hint-ring { animation: none !important; }" in css
    # hidden 을 떼면 display:flex 로 보이고, 붙이면 확실히 사라진다 (특이도 충돌 없음)
    assert ".camera-hint-arrow.hidden { display: none; }" in css


# ---------------------------------------------------------------------------
# 2. 표시 시간 정확히 5초
# ---------------------------------------------------------------------------

def test_camera_hint_duration_is_exactly_5000ms(client):
    html = _chat_html(client)
    assert "const CAMERA_HINT_DURATION_MS = 5000;" in html
    assert "const CAMERA_HINT_DURATION_MS = 3000;" not in html
    show = _block(html, "function showCameraTransferHint(opts) {", "function hideCameraTransferHint() {")
    assert "clearTimeout(cameraHintTimer);" in show
    assert "cameraHintTimer = setTimeout(hideCameraTransferHint, CAMERA_HINT_DURATION_MS);" in show
    assert "arrow.classList.remove(\"hidden\");" in show
    assert "btn.classList.add(\"camera-hint-ring\");" in show
    hide = _block(html, "function hideCameraTransferHint() {", "function maybeShowCameraTransferHint(")
    assert "clearTimeout(cameraHintTimer);" in hide
    assert "arrow.classList.add(\"hidden\");" in hide
    assert "btn.classList.remove(\"camera-hint-ring\");" in hide
    # 타이머가 어떤 다른 값으로 덮이지 않는다 (show 안에 setTimeout 은 이 하나뿐이고, 숫자 리터럴을 쓰지 않는다)
    assert show.count("setTimeout(") == 1
    assert "setTimeout(hideCameraTransferHint, 3000" not in show
    assert "setTimeout(hideCameraTransferHint, 5000" not in show
    assert "setTimeout" not in hide


# ---------------------------------------------------------------------------
# 3. 트리거 문구 매칭 (맞춤법 변형 포함)
# ---------------------------------------------------------------------------

def test_trigger_text_matches_notice_and_spelling_variants(client):
    html = _chat_html(client)
    assert 'const CAMERA_HINT_EXACT_TEXT = "계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요";' in html
    fn = _block(html, "function isCameraTransferHintText(text) {", "function cameraHintMessageKey(")
    assert "if (s.indexOf(CAMERA_HINT_EXACT_TEXT) !== -1) return true;" in fn
    pattern = _js_regex_from_html(html)
    positives = [
        "📦 준비중입니다.\n계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요.",
        "계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요",
        "이체 후 캡쳐본 보내주세요",
        "이체 후 캡처본 보내주세요.",
        "이체 후 캡춰본 보내주세요",
        "이체후 캡쳐본 보내 주세요",
    ]
    negatives = [
        "📦 준비중입니다.",
        "✅ 주문접수되었습니다. · 주문번호 WR-20261224-001",
        "배달기사가 도착했습니다.",
        "현금결제는 배달기사님께 주시면 됩니다.",
        "입금 후 캡쳐본을 채팅으로 보내 주세요",
        "",
        None,
    ]
    for text in positives:
        assert re.search(pattern, str(text or "")) is not None or "계좌이체 선택하셨으므로" in str(text), text
    for text in negatives:
        assert re.search(pattern, str(text or "")) is None, text
    # 서버가 실제로 보내는 문구(orders.py)와 정확히 같은 문장을 포함한다
    import orders as orders_mod
    notice = orders_mod.preparing_chat_notice("bank_transfer")
    assert notice == "📦 준비중입니다.\n계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요."
    assert "계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요" in notice
    # 현금결제 안내('📦 준비중입니다.'만)에는 화살표를 띄우지 않는다
    assert orders_mod.preparing_chat_notice("cash") == "📦 준비중입니다."
    assert "이체 후" not in orders_mod.preparing_chat_notice("cash")


# ---------------------------------------------------------------------------
# 4. 트리거 경로 · 중복 방지 · 즉시 숨김 · 미러 모드 비활성
# ---------------------------------------------------------------------------

def test_polled_assistant_message_triggers_hint_once_per_message_id(client):
    html = _chat_html(client)
    fn = _block(html, "function handlePolledMessage(msg) {", "async function pollSessionMessages() {")
    assistant_branch = fn[fn.index('if (msg.role === "assistant" && (!sending || isArrivalNotice || isArrival5mNotice || isArrival7mNotice || isArrival10mNotice)) {'):]
    assert "maybeShowCameraTransferHint(msg.text, msg.id);" in assistant_branch
    # 말풍선을 그린 뒤에 호출된다
    assert assistant_branch.index("addMessage(\"assistant\", msg.text") < assistant_branch.index("maybeShowCameraTransferHint(msg.text, msg.id);")
    maybe = _block(html, "function maybeShowCameraTransferHint(text, msgId) {", "// ---- 사진 첨부")
    assert "if (!isCameraTransferHintText(text)) return false;" in maybe
    assert "const key = cameraHintMessageKey(msgId, text);" in maybe
    assert "if (cameraHintShownIds.has(key)) return false;" in maybe   # 같은 메시지 id 로 다시 띄우지 않는다
    assert maybe.index("cameraHintShownIds.has(key)") < maybe.index("rememberCameraHintShownId(key);") < maybe.index("showCameraTransferHint();")
    # 화면에 그린 메시지 id 기준이라 3초 폴링마다 반복되지 않는다
    assert "if (typeof msgId === \"number\" && isFinite(msgId)) return \"msg-\" + msgId;" in html
    assert "sessionStorage.setItem(CAMERA_HINT_SEEN_KEY, JSON.stringify(list));" in html
    assert 'const CAMERA_HINT_SEEN_KEY = "woori_camera_hint_seen_v1";' in html


def test_restore_reuses_session_storage_so_reload_does_not_retrigger(client):
    html = _chat_html(client)
    restore = _block(html, "async function restoreChatSession(skipAutoReset)", "// ---- chat bubbles ----")
    assert "maybeShowCameraTransferHint(m.text, m.id);" in restore
    # 기록을 먼저 읽어 sessionStorage 에 남아 있으면 다시 띄우지 않는다
    loader = _block(html, "function loadCameraHintShownIds() {", "const cameraHintShownIds = loadCameraHintShownIds();")
    assert "sessionStorage.getItem(CAMERA_HINT_SEEN_KEY)" in loader
    assert "const cameraHintShownIds = loadCameraHintShownIds();" in html


def test_camera_button_click_hides_hint_immediately(client):
    html = _chat_html(client)
    listener = next(line for line in html.splitlines() if '$("chatPhotoBtn").addEventListener("click"' in line)
    assert "hideCameraTransferHint();" in listener
    assert listener.index("hideCameraTransferHint();") < listener.index('$("chatPhotoInput").click();')
    # 새 세션으로 초기화할 때도 숨긴다
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "hideCameraTransferHint();" in reset


def test_mirror_mode_never_shows_camera_hint(client):
    html = _chat_html(client)
    show = _block(html, "function showCameraTransferHint(opts) {", "function hideCameraTransferHint() {")
    assert "if (MIRROR_MODE || mirror.active) return;" in show
    maybe = _block(html, "function maybeShowCameraTransferHint(text, msgId) {", "// ---- 사진 첨부")
    assert "if (MIRROR_MODE || mirror.active) return false;" in maybe
    mirror_guard = maybe.index("if (MIRROR_MODE || mirror.active) return false;")
    assert mirror_guard < maybe.index("isCameraTransferHintText(text)")
    # 미러 메시지 복원(rememberMirrorMessage)은 화살표를 띄우지 않는다
    mirror_msg = _block(html, "function rememberMirrorMessage(m)", "function applyMirrorPayload(data, opts)")
    assert "maybeShowCameraTransferHint" not in mirror_msg
    assert "CAMERA_HINT" not in mirror_msg
    # 미러 모드 판별은 admin_order 쿼리에서 온다
    assert 'const MIRROR_ORDER_ID = (function () {' in html
    assert 'get("admin_order")' in html
    # 주문 카드 미러(admin_order) + 주문 전 문의 미러(admin_session) 모두 MIRROR_MODE
    assert "const MIRROR_MODE = !!MIRROR_ORDER_ID || MIRROR_PRE_ORDER;" in html


def test_chat_ai_reply_also_checks_camera_hint_text(client):
    html = _chat_html(client)
    send = _block(html, "async function sendMessage(text, options) {", "async function pollOrder()")
    assert "maybeShowCameraTransferHint(reply, data.assistant_message_id);" in send


# ---------------------------------------------------------------------------
# 5. 카메라 버튼과 화살표가 함께 보이도록 스크롤
# ---------------------------------------------------------------------------

def test_show_camera_hint_scrolls_camera_and_arrow_into_view(client):
    html = _chat_html(client)
    show = _block(html, "function showCameraTransferHint(opts) {", "function hideCameraTransferHint() {")
    # 기본은 화살표·주황 링을 켠 뒤 카메라 버튼이 보이게 스크롤 — 주문 직후에는 { scroll: false } 로 스크롤을 건드리지 않는다
    assert "if (options.scroll !== false) scrollCameraHintIntoView();" in show
    assert show.index('arrow.classList.remove("hidden");') < show.index("scrollCameraHintIntoView();")
    assert show.index("scrollCameraHintIntoView();") < show.index("cameraHintTimer = setTimeout(hideCameraTransferHint, CAMERA_HINT_DURATION_MS);")
    helper = _block(html, "function scrollCameraHintIntoView() {", "function showCameraTransferHint(opts) {")
    # 채팅 목록(#chatList)을 맨 아래로
    assert 'const list = $("chatList");' in helper
    assert "list.scrollTop = list.scrollHeight;" in helper
    # 카메라 버튼(#chatPhotoBtn)을 화면 안으로 (requestAnimationFrame + 120ms 안전 스크롤)
    assert 'const btn = $("chatPhotoBtn");' in helper
    assert 'target.scrollIntoView({ behavior: "smooth", block: "end", inline: "nearest" })' in helper
    assert "requestAnimationFrame" in helper
    assert "setTimeout(scrollNow, 120);" in helper
    assert "setTimeout(scrollNow, 320);" in helper
    # 화살표가 입력창 위로 솟아도 잘리지 않도록 composer 를 위로 올리고 overflow 를 열어 둔다
    assert "position: relative; z-index: 60; overflow: visible;" in html
    assert ".composer-row { display: flex; align-items: flex-end; gap: 8px; position: relative; overflow: visible; }" in html
    # 빠른질문 칩(.chips)·메뉴바(.menu-bar)·채팅목록(#chatList, z-index 없음)보다 composer(60)가 위
    assert ".chips {" in html and "z-index" not in _block(html, ".chips {", ".chip {")
    assert ".menu-bar {" in html and "z-index" not in _block(html, ".menu-bar {", ".menu-hint-badge {")
    # 장바구니 배경(61)·서랍(62)·메뉴 모달(68)·일반 모달(60, DOM 뒤)보다는 아래 또는 동률(DOM 뒤 우선)
    assert ".backdrop { position: fixed; inset: 0; background: rgba(15,23,42,.45); z-index: 61; }" in html
    assert "width: min(560px, 100%); max-height: 90dvh; background: var(--card); z-index: 62;" in html
    assert ".menu-modal { position: fixed; inset: 0; z-index: 68;" in html


# ---------------------------------------------------------------------------
# 6. 인라인 JS esprima 문법 검사
# ---------------------------------------------------------------------------

def test_chat_inline_js_parses_with_esprima_camera_hint(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


# ---------------------------------------------------------------------------
# 7. 주문 직후 알림 받기 팝업(z-index 95)이 화살표를 가리지 않는다 — 팝업을 닫은 뒤부터 5초
# ---------------------------------------------------------------------------

def test_order_created_hint_waits_until_push_prompt_modal_closes(client):
    html = _chat_html(client)
    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    assert "const pushPromptOpened = showOrderPushPrompt(data.order_id);" in submit
    assert "if (pushPromptOpened) pendingCameraHintOrderId = String(data.order_id || \"\");" in submit
    assert "else showOrderCreatedCameraHint(data.order_id);" in submit
    assert submit.index("const pushPromptOpened = showOrderPushPrompt(data.order_id);") < submit.index("if (pushPromptOpened) pendingCameraHintOrderId")
    # closeOrderPushPrompt 가 보관한 주문을 꺼내 화살표를 띄운다 (나중에·바깥 탭·Esc·알림 받기 완료 모두 이 함수로 닫힌다)
    close_fn = _block(html, "function closeOrderPushPrompt() {", "// 🔔 중앙 팝업 [🔔 알림 받기]")
    assert "const pendingOrderId = pendingCameraHintOrderId;" in close_fn
    assert "pendingCameraHintOrderId = \"\";" in close_fn
    assert "if (pendingOrderId) showOrderCreatedCameraHint(pendingOrderId);" in close_fn
    assert close_fn.index('modal.classList.add("hidden");') < close_fn.index("if (pendingOrderId) showOrderCreatedCameraHint(pendingOrderId);")
    # 팝업(z-index 95)이 화살표를 덮는 자리에 있고, 그래서 닫힌 뒤에 띄운다
    assert "#orderPushPromptModal { z-index: 95;" in html
    assert html.count("pendingCameraHintOrderId") >= 5
    # 새 세션으로 초기화하면 보관 중인 화살표도 지운다
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert 'pendingCameraHintOrderId = "";' in reset


# ---------------------------------------------------------------------------
# 8. 📦 '준비 중' 상태 팝업(z-index 90)을 닫은 뒤부터 카메라 화살표 5초 다시 표시
# ---------------------------------------------------------------------------

def test_hint_is_deferred_while_status_popup_open_and_starts_timer_on_close(client):
    html = _chat_html(client)
    # 덮고 있는 팝업 확인 — 알림 받기 팝업(z 95)·상태 팝업(z 90) 둘 다
    guard = _block(html, "function cameraHintBlockingModal() {", "function flushPendingCameraHint() {")
    assert '$("orderPushPromptModal")' in guard
    assert '$("statusPopupModal")' in guard
    assert 'classList.contains("hidden")' in guard
    flush = _block(html, "function flushPendingCameraHint() {", "function showCameraTransferHint(opts) {")
    assert "if (!pendingCameraHintOpts) return false;" in flush
    assert "if (cameraHintBlockingModal()) return false;" in flush
    assert "showCameraTransferHint(options);" in flush
    # 화살표 표시 요청이 팝업에 막히면 타이머를 시작하지 않고 보관만 한다
    show = _block(html, "function showCameraTransferHint(opts) {", "function hideCameraTransferHint() {")
    assert "if (cameraHintBlockingModal()) {" in show
    assert "pendingCameraHintOpts = { scroll: options.scroll };" in show
    assert "pendingCameraHintOpts = { scroll: options.scroll };" in show
    blk_at = show.index("if (cameraHintBlockingModal()) {")
    assert show.index("return;", blk_at) < show.index("cameraHintTimer = setTimeout(hideCameraTransferHint, CAMERA_HINT_DURATION_MS);")
    assert "let pendingCameraHintOpts = null;" in html
    # 상태 팝업(z-index 90)이 화살표(z-index 80)·입력창(composer z-index 60)을 덮는 자리에 있다
    assert "#statusPopupModal { z-index: 90;" in html
    # closeStatusPopup 이 모달을 숨긴 뒤 보관해 둔 화살표의 5초 타이머를 시작한다
    close_fn = _block(html, "function closeStatusPopup() {", "// 📍 '주문 장소가 아니에요' 선택")
    assert 'if (modal) modal.classList.add("hidden");' in close_fn
    assert "flushPendingCameraHint();" in close_fn
    assert close_fn.index('modal.classList.add("hidden");') < close_fn.index("flushPendingCameraHint();")
    # closeOrderPushPrompt 도 보관해 둔 화살표를 띄운다 (팝업이 둘 다 열려 있으면 남은 팝업이 닫힐 때까지 기다린다)
    close_push = _block(html, "function closeOrderPushPrompt() {", "// 🔔 중앙 팝업 [🔔 알림 받기]")
    assert "flushPendingCameraHint();" in close_push
    # 새 세션으로 초기화하면 보관 중인 화살표도 지운다
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "pendingCameraHintOpts = null;" in reset


def test_preparing_transition_triggers_arrow_again_with_separate_dedupe_key(client):
    html = _chat_html(client)
    fn = _block(html, "function showPreparingCameraHint(order) {", "// ---- 사진 첨부")
    assert 'if (String(o.payment_method || "") !== "bank_transfer") return false;' in fn
    assert 'const key = "preparing:" + id;' in fn
    assert "if (cameraHintShownIds.has(key)) return false;" in fn
    assert fn.index("rememberCameraHintShownId(key);") < fn.index("showCameraTransferHint();")
    # 주문 직후 키("order-created:")와 분리돼 같은 주문에서도 준비 중에 한 번 더 뜬다
    created = _block(html, "function showOrderCreatedCameraHint(orderId) {", "function showPreparingCameraHint(order) {")
    assert 'const key = "order-created:" + id;' in created
    assert '"preparing:"' not in created
    assert '"order-created:"' not in fn
    # preparing 상태 전환에서 상태 팝업을 먼저 연 뒤에 호출한다 (팝업이 열려 있으면 deferred → closeStatusPopup 에서 표시)
    poll = _block(html, 'if (status === "preparing") {', '} else if (status === "delivering") {')
    assert 'showStatusPopup({ kind: "preparing" });' in poll
    assert "showPreparingCameraHint(order);" in poll
    assert poll.index('showStatusPopup({ kind: "preparing" });') < poll.index("showPreparingCameraHint(order);")
    # 첫 관측(snapshot)이 아닌 실제 상태 전환에서만 뜬다
    assert "if (status && status !== prevStatus && !snapshot) {" in html


def test_preparing_hint_respects_mirror_mode_and_message_path_still_works(client):
    html = _chat_html(client)
    fn = _block(html, "function showPreparingCameraHint(order) {", "// ---- 사진 첨부")
    assert "if (MIRROR_MODE || mirror.active) return false;" in fn
    assert fn.index("if (MIRROR_MODE || mirror.active) return false;") < fn.index("showCameraTransferHint();")
    # 상태 전환 없이 메시지가 도착하는 경우에도 메시지 경로(maybeShowCameraTransferHint)가 그대로 뜬다
    maybe = _block(html, "function maybeShowCameraTransferHint(text, msgId) {", "// 📷 주문 접수 직후")
    assert "showCameraTransferHint();" in maybe
    assert "if (MIRROR_MODE || mirror.active) return false;" in maybe
    assert "maybeShowCameraTransferHint(msg.text, msg.id);" in html   # 폴링 경로 (미러 모드가 아니면 동작)
