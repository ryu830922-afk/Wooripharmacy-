# -*- coding: utf-8 -*-
"""🎯 주문접수 안내 위치·스크롤 + 📦 포장 완료(픽업 대기) 팝업 + 📷 주문 직후 계좌이체 카메라 화살표
   + 추가 약 구매 버튼 문구.

연욱님 요청(2026-12-24):
- "주문접수 안내 메세지부터 주문진행상태 밑으로 보이게 해줘"
  + "메세지가 위에 뜨는데 스크롤이 안올라가니깐 메세지 확인이 안돼"
- "계좌이체는 주문후에 카메라에 화살표시 해주기로했는데 포장,방문예약은 왜 적용이 안되어있지?"
- "포장 완료했는데 손님창에 팝업이 안떠" (📦 포장 완료 · 픽업 대기)
- "추가 약 구매시 눌러주세요 이걸로 문구 바꿔줘"
- 입금 안내 카드 제목의 🏦🏦 중복 이모지 제거

검증:
1. 주문접수 안내 말풍선(✅ 주문접수되었습니다 / 📅 예약주문되었습니다)에 data-order-notice 를 붙이고,
   주문 진행 상태(#tracker) 카드를 그 말풍선 바로 위로 옮긴다. 입금 안내 카드는 맨 끝(아래)에 붙인다.
2. 주문 직후에는 scrollToBottom 이 아니라 scrollToOrderNotice 로 '주문접수 안내 메시지'가
   주문 진행 상태(고정 상태 바) 바로 아래에서 시작하도록 위로 맞춘다.
   - 말풍선을 그릴 때는 suppressAutoScroll 로 scrollToBottom 을 막는다.
   - 환율 상자가 뒤늦게 커질 때(renderKoreaTransferRateResult/Error)는 preserveOrderNoticeScroll 로
     안내 메시지 위치를 유지하고 맨 아래로 끌어내리지 않는다(손님이 직접 스크롤했으면 건드리지 않음).
   - #chatList 아래 64px 여백(2026-12-25: 36px + 하단 '여기를 눌러 주문하세요 ↓' 배지 높이·툼 여유분)으로
     입금 안내 카드의 [📋 계좌 복사]·[📋 금액 복사] 버튼과 인사 말풍선의 [약국직원연결] 버튼이 잘리지 않는다.
3. 입금 안내 카드 제목의 🏦 는 tg-icon 하나뿐 — 🏦🏦 없음.
4. 계좌이체 주문이면 배달·포장(방문예약) 모두 주문 직후 카메라 위 주황색 화살표 3초 —
   scroll:false 로 띄워 주문접수 안내 스크롤을 덮지 않는다. 현금결제는 띄우지 않는다.
   '준비 중' 안내 때 쓰는 키(msg-…)와 별도 키(order-created:주문번호)라 그때 한 번 더 뜬다.
5. ready_for_pickup(📦 포장 완료 · 픽업 대기) 전환 시 showStatusPopup({ kind: "ready_for_pickup" }) —
   제목 "📦 포장이 완료되었습니다!" · 본문 "우리약국(호치민)에서 픽업해 주세요." · 버튼 "확인",
   폴링마다 다시 뜨지 않는다.
6. 추가 약 구매 버튼 문구 — '추가 약 구매시 눌러주세요 (10분 이내 추가 가능 · M:SS)' (10분 창·마감 로직 유지).
7. 인라인 JS esprima 문법 검사.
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
# 1. 주문접수 안내 말풍선 표시 + 주문 진행 상태 카드가 그 위에
# ---------------------------------------------------------------------------

def test_order_received_notice_is_marked_and_tracker_placed_above_it(client):
    html = _chat_html(client)
    fn = _block(html, "function isOrderReceivedNoticeText(text) {", "// ---- chat bubbles ----")
    pattern = re.search(r"return /(.+?)/\.test\(s\);", fn)
    assert pattern, "isOrderReceivedNoticeText 정규식을 찾지 못했다"
    import orders as orders_mod
    positives = [
        orders_mod.order_received_chat_notice("WR-20261224-006"),
        orders_mod.order_received_chat_notice("WR-20261224-007", "2026-12-24 18:30"),
        "✅ 주문접수되었습니다. · 주문번호 WR-20261224-001",
    ]
    negatives = [
        "📦 준비중입니다.",
        "🛍️ 포장·방문예약 주문이 접수되었어요 · WR-20261224-006",
        "🛵 배달이 출발했습니다!",
        "✅ 확인했습니다",
        "",
    ]
    for text in positives:
        assert re.search(pattern.group(1), text) is not None, text
    for text in negatives:
        assert re.search(pattern.group(1), text) is None, text

    # addMessage — assistant 주문접수 안내 말풍선에 data-order-notice="1" 을 붙이고 row 를 돌려준다
    add = _block(html, "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {", "function buildProductCard(p) {")
    assert 'if (role === "assistant" && isOrderReceivedNoticeText(text)) row.setAttribute("data-order-notice", "1");' in add
    assert add.index('row.setAttribute("data-order-notice", "1")') < add.index('$("chatList").appendChild(row);')
    assert "return row;" in add
    # 🎯 주문 직후 말풍선을 그릴 때는 맨 아래 자동 스크롤을 막는다
    assert "if (!suppressAutoScroll) scrollToBottom();" in add
    assert 'let suppressAutoScroll = false;' in html

    # mountTrackerCard → placeTrackerAboveOrderNotice 로 #tracker 를 안내 말풍선 바로 위로 옮긴다
    mount = _block(html, "function mountTrackerCard(opts) {", "function scrollToTrackerCard(smooth) {")
    assert "placeTrackerAboveOrderNotice();" in mount
    find = _block(html, "function findLastOrderNoticeRow() {", "function placeTrackerAboveOrderNotice() {")
    assert 'list.querySelectorAll(\'.msg[data-order-notice="1"]\')' in find
    assert "return rows.length ? rows[rows.length - 1] : null;" in find
    place = _block(html, "function placeTrackerAboveOrderNotice() {", "const ORDER_NOTICE_SCROLL_OFFSET = 8;")
    assert "if (card.nextElementSibling === notice) return;" in place
    assert "list.insertBefore(card, notice);" in place

    # 입금 안내 카드는 '주문접수 안내' 말풍선 바로 아래에 고정한다 — 진행 상태 카드 바로 뒤·안내 말풍선 바로 뒤
    guide = _block(html, "function mountTransferGuideCard(card) {", "function scrollToTransferGuideCard(smooth) {")
    assert "placeTransferGuideCard(card);" in guide
    place = _block(html, "function placeTransferGuideCard(card) {", "function mountTransferGuideCard(card) {")
    assert "list.insertBefore(card, anchor.nextSibling);" in place
    anchor = _block(html, "function transferGuideAnchor() {", "function placeTransferGuideCard(card) {")
    assert "const notice = findLastOrderNoticeRow();" in anchor
    assert 'const trackerCard = $("tracker");' in anchor


# ---------------------------------------------------------------------------
# 2. 주문 직후 스크롤 — 주문접수 안내 메시지 위치로 (맨 아래 아님)
# ---------------------------------------------------------------------------

def test_submit_order_scrolls_to_order_notice_instead_of_bottom(client):
    html = _chat_html(client)
    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    # 안내 말풍선을 그리는 동안에는 scrollToBottom 을 막는다
    assert "suppressAutoScroll = true;" in submit
    assert "suppressAutoScroll = false;" in submit
    assert submit.index("suppressAutoScroll = true;") < submit.index("addMessage(\"assistant\", receivedText);")
    assert submit.index("} finally {\n        suppressAutoScroll = false;\n      }") < submit.index("startTracker(data.order_id, data.order_token, data.order);")
    # 주문 접수 후 — 맨 아래가 아니라 주문접수 안내 메시지 위치로
    assert "scrollToOrderNotice();" in submit
    assert submit.index("startTracker(data.order_id, data.order_token, data.order);") < submit.index("scrollToOrderNotice();")

    # scrollToTrackerCard(비부드러움) — scrollToOrderNotice 우선, 안내가 없을 때만 맨 아래
    scroll = _block(html, "function scrollToTrackerCard(smooth) {", "// 카드 숨김(완료 후 자동 정리")
    assert "} else if (!scrollToOrderNotice()) {" in scroll
    assert "requestAnimationFrame(() => { list.scrollTop = list.scrollHeight; });" in scroll

    # syncTransferGuideCard — 첫 생성 때만 스크롤, 금액 갱신 재장착 때는 건드리지 않는다
    sync = _block(html, "function syncTransferGuideCard(order) {", "// ---- ⏱️ 주문 후 3초 주문 취소 유예")
    assert "const hadCard = !!$(\"transferGuideCard\");" in sync
    assert "if (!hadCard) scrollToTransferGuideCard(true);" in sync

    # scrollToTransferGuideCard — 입금 카드가 아니라 주문접수 안내 메시지로 스크롤
    guide_scroll = _block(html, "function scrollToTransferGuideCard(smooth) {", "function buildTransferCardBase(title, order, type) {")
    assert "if (scrollToOrderNotice()) return;" in guide_scroll
    assert guide_scroll.index("if (scrollToOrderNotice()) return;") < guide_scroll.index("card.scrollIntoView({ behavior: \"smooth\", block: \"start\" })")


def test_scroll_to_order_notice_pins_top_and_preserves_anchor_on_rate_update(client):
    html = _chat_html(client)
    pin = _block(html, "function pinOrderNoticeScroll() {", "function scrollToOrderNotice(settle) {")
    assert 'const listRect = list.getBoundingClientRect();' in pin
    assert 'const noticeRect = notice.getBoundingClientRect();' in pin
    assert "const top = Math.max(0, list.scrollTop + (noticeRect.top - listRect.top) - ORDER_NOTICE_SCROLL_OFFSET);" in pin
    assert 'list.style.scrollBehavior = "auto";' in pin
    assert "list.scrollTop = top;" in pin
    assert "orderNoticeScroll.pinnedTop = list.scrollTop;" in pin
    assert "const ORDER_NOTICE_SCROLL_OFFSET = 8;" in html

    scroll = _block(html, "function scrollToOrderNotice(settle) {", "// 🏦 환율 상자가 뒤늦게 커질 때")
    assert "clearOrderNoticeScrollTimers();" in scroll
    assert "if (!pinOrderNoticeScroll()) return false;" in scroll
    assert "if (Math.abs(list.scrollTop - orderNoticeScroll.pinnedTop) > 60) return;" in scroll
    assert "requestAnimationFrame(() => { repin(); requestAnimationFrame(repin); });" in scroll
    assert "[120, 320, 640].forEach((ms) => orderNoticeScroll.timers.push(setTimeout(repin, ms)));" in scroll

    preserve = _block(html, "function preserveOrderNoticeScroll() {", "function scrollToTrackerCard(smooth) {")
    assert "if (Math.abs(list.scrollTop - orderNoticeScroll.pinnedTop) > 8) return;" in preserve
    assert "pinOrderNoticeScroll();" in preserve
    assert "scrollToBottom" not in preserve
    assert "scrollToTransferGuideCard" not in preserve

    # 환율 결과/오류가 와서 원화 상자 높이가 바뀌어도 — 맨 아래로 끌어내리지 않고 안내 메시지 위치를 유지
    result = _block(html, "function renderKoreaTransferRateResult(order, data) {", "function renderKoreaTransferRateError(order) {")
    assert "preserveOrderNoticeScroll();" in result
    assert "scrollToBottom" not in result and "scrollToTransferGuideCard" not in result
    error = _block(html, "function renderKoreaTransferRateError(order) {", "function loadKoreaTransferRate(order, seq) {")
    assert "preserveOrderNoticeScroll();" in error
    assert "scrollToBottom" not in error

    # 손님이 직접 스크롤(터치·휠·포인터)하면 남은 위치 고정 타이머를 취소한다
    assert '["touchstart", "wheel", "pointerdown"].forEach((evName) => {' in html
    assert 'clearOrderNoticeScrollTimers(); }, { passive: true });' in html


def test_chat_list_has_bottom_clearance_for_bank_card_copy_buttons(client):
    html = _chat_html(client)
    css = _block(html, ".chat-list {", "  .msg { display: flex;")
    # 아래 64px 여백 — 입금 안내 카드의 [📋 계좌 복사]·[📋 금액 복사] 버튼과 인사 말풍선의 [약국직원연결] 버튼이
    # 하단 주문 tray(전체메뉴보기 버튼·위로 튀어오르는 '여기를 눌러 주문하세요 ↓' 배지)에 잘리지 않는다
    assert "padding: 14px 12px 64px;" in css
    assert "scroll-padding-bottom: 64px;" in css
    # 계좌 복사·금액 복사 버튼은 입금 안내 카드 안에 있다
    kr = _block(html, "function buildKoreaTransferCard(order) {", "function renderKoreaTransferRateLoading() {")
    assert 'makeTransferCopyButton("📋 계좌 복사", KRW_ACCOUNT_NUMBER)' in kr
    assert 'el("button", "tg-copy-btn", "📋 금액 복사")' in kr


def test_bank_transfer_card_title_shows_single_bank_emoji(client):
    html = _chat_html(client)
    assert "🏦🏦" not in html
    base = _block(html, "function buildTransferCardBase(title, order, type) {", "function appendTransferAccountRow(card, label, value) {")
    assert base.count('"🏦"') == 1
    assert 'head.appendChild(el("span", "tg-icon", "🏦"));' in base
    vn = _block(html, "function buildVietnamTransferCard(order) {", "// 🇰🇷 한국계좌(국민)")
    kr = _block(html, "function buildKoreaTransferCard(order) {", "function renderKoreaTransferRateLoading() {")
    assert '"베트남계좌 (신한은행) 입금 안내"' in vn and "🏦" not in vn
    assert '"한국계좌 (국민은행) 입금 안내"' in kr and "🏦" not in kr


# ---------------------------------------------------------------------------
# 3. 📷 주문 직후 계좌이체 — 배달·포장 모두 카메라 화살표 5초 (스크롤은 안 건드림 · 팝업이 뜨면 닫은 뒤부터)
# ---------------------------------------------------------------------------

def test_camera_hint_shows_after_order_creation_for_bank_transfer_delivery_and_pickup(client):
    html = _chat_html(client)
    created = _block(html, "function showOrderCreatedCameraHint(orderId) {", "// ---- 사진 첨부")
    assert 'if (MIRROR_MODE || mirror.active) return false;' in created
    assert 'const key = "order-created:" + id;' in created
    assert "if (cameraHintShownIds.has(key)) return false;" in created
    assert "rememberCameraHintShownId(key);" in created
    assert "showCameraTransferHint({ scroll: false });" in created
    assert created.index("cameraHintShownIds.has(key)") < created.index("rememberCameraHintShownId(key);") < created.index("showCameraTransferHint({ scroll: false });")

    show = _block(html, "function showCameraTransferHint(opts) {", "function hideCameraTransferHint() {")
    assert "const options = opts || {};" in show
    assert "if (options.scroll !== false) scrollCameraHintIntoView();" in show
    assert "cameraHintTimer = setTimeout(hideCameraTransferHint, CAMERA_HINT_DURATION_MS);" in show

    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    # 계좌이체 판정 — 배달·포장 구분 없이(if (!pickup) 안이 아니다) 결제수단/계좌종류만 본다
    assert 'const isBankTransferOrder = payment === "bank_transfer" || payment === "transfer" || bankAccountType === BANK_ACCOUNT_VN || bankAccountType === BANK_ACCOUNT_KR;' in submit
    # 알림 받기 팝업이 뜨면(pushPromptOpened) 그 뒤에서 5초가 다 가지 않도록 보관했다가 팝업을 닫은 뒤 띄운다
    assert "const pushPromptOpened = showOrderPushPrompt(data.order_id);" in submit
    assert "if (isBankTransferOrder) {" in submit
    assert "if (pushPromptOpened) pendingCameraHintOrderId = String(data.order_id || \"\");" in submit
    assert "else showOrderCreatedCameraHint(data.order_id);" in submit
    assert "scrollToOrderNotice();" in submit
    bank_at = submit.index("const isBankTransferOrder =")
    pickup_at = submit.index("if (pickup) {", bank_at) if "if (pickup) {" in submit[bank_at:] else -1
    assert pickup_at == -1   # 계좌이체 판정은 포장 분기 밖(배달·포장 공통)
    # 포장·방문예약 주문도 같은 경로를 탄다 — pickup 분기 안에서 별도로 배제하지 않는다
    assert "showOrderCreatedCameraHint" in submit

    # 현금결제는 계좌이체 조건에 걸리지 않는다 (payment === "cash" 는 어느 항에도 없다)
    cond = submit[submit.index("const isBankTransferOrder ="):submit.index(";", submit.index("const isBankTransferOrder ="))]
    assert '"cash"' not in cond and "!isBankTransferOrder" not in cond

    # '준비 중' 안내(계좌이체 선택하셨으므로…)는 기존 키(msg-…)로 따로 동작 — 주문 직후 키(order-created:)와 겹치지 않는다
    maybe = _block(html, "function maybeShowCameraTransferHint(text, msgId) {", "// 📷 주문 접수 직후")
    assert "const key = cameraHintMessageKey(msgId, text);" in maybe
    assert "showCameraTransferHint();" in maybe
    assert 'if (typeof msgId === "number" && isFinite(msgId)) return "msg-" + msgId;' in html
    assert "order-created:" not in maybe


# ---------------------------------------------------------------------------
# 4. 📦 포장 완료(픽업 대기) 팝업
# ---------------------------------------------------------------------------

def test_ready_for_pickup_popup_on_status_transition(client):
    html = _chat_html(client)
    texts = _block(html, "const STATUS_POPUP_TEXT = {", "function statusPopupDescFor(kind, order) {")
    assert 'ready_for_pickup: { title: "📦 포장이 완료되었습니다!", desc: "우리약국(호치민)에서 픽업해 주세요.", ack: "확인" }' in texts

    desc = _block(html, "function statusPopupDescFor(kind, order) {", "// 🔔 팝업과 같은 제목·본문으로 함께 띄우는 브라우저 알림의 tag")
    assert 'if (kind === "ready_for_pickup") {' in desc
    assert 'const visit = formatVisitTime(o.visit_time || "");' in desc
    assert 'return visit ? preset.desc + " · 방문 예정 " + visit : preset.desc;' in desc

    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🚨 10분 무응답 자동 취소")
    assert "if (status && status !== prevStatus && !snapshot) {" in check
    pickup_branch = check[check.index('} else if (status === "ready_for_pickup") {'):check.index("if (status === \"completed\" && tracker.lastNotifiedStatus !== \"completed\") {")]
    assert 'tracker.notifiedKeys.add(orderId + ":status:ready_for_pickup");' in pickup_branch
    assert "playDingSound();" in pickup_branch
    assert 'showStatusPopup({ kind: "ready_for_pickup" });' in pickup_branch
    # 폴링마다 다시 뜨지 않게 상태 변경(prevStatus) + notifiedKeys 로 한 번만
    assert pickup_branch.index('tracker.notifiedKeys.add(orderId + ":status:ready_for_pickup");') < pickup_branch.index('showStatusPopup({ kind: "ready_for_pickup" });')

    # 확인 버튼 — ackMode 가 아니라 [확인]을 누르면 닫기만 한다 (준비 중·배달 출발 팝업과 동일)
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert 'const ackMode = kind === "arrived" || kind === "manual" || kind === "5m" || kind === "7m";' in show
    assert 'ackBtn.textContent = ackMode ? "주문장소가 맞습니다" : preset.ack;' in show
    confirm = _block(html, "async function confirmStatusPopup() {", "// ✅ 맡겨주세요(leave_at_door) 배달 완료 팝업의")
    assert "closeStatusPopup();" in confirm


# ---------------------------------------------------------------------------
# 5. 추가 약 구매 버튼 문구
# ---------------------------------------------------------------------------

def test_add_items_button_text_changed_while_window_logic_intact(client):
    html = _chat_html(client)
    start = html.index('<section id="tracker"')
    end = html.index("<!-- 📋 내 주문 찾기", start)
    tracker_html = html[start:end]
    assert '<button id="trAddBtn" class="primary-btn slim tr-add-btn" type="button" disabled>추가 약 구매시 눌러주세요 (10분 이내 추가 가능)</button>' in tracker_html

    upd = _block(html, "function updateTrackerAddWindow() {", "// '추가 약 구매' 클릭")
    assert '"추가 약 구매시 눌러주세요 (10분 이내 추가 가능 · " + formatTrackerRemaining(remaining) + ")"' in upd
    assert '"추가 약 구매시 눌러주세요 (10분 이내 추가 가능 · 확인 중…)"' in upd
    # 10분 창·마감 로직은 그대로
    assert "const ADD_MEDICINE_WINDOW_MS = 10 * 60 * 1000;" in html
    assert "if (remaining > 0) {" in upd and "btn.disabled = false;" in upd
    assert "btn.disabled = true;" in upd
    assert 'notice.textContent = "추가 약 구매 가능 시간(10분)이 지났어요";' in upd
    assert 'if (!addMedicineAllowedForStatus(order.status)) {' in upd


# ---------------------------------------------------------------------------
# 6. 🛵 배달 기사님 실시간 위치 — 마지막 채팅 메시지 밑 전용 카드
# ---------------------------------------------------------------------------

def test_driver_live_map_card_floats_below_last_chat_message(client):
    html = _chat_html(client)
    # 전용 카드 CSS — 채팅창(#chatList) 직접 자식으로 붙어도 카드 모양으로 보이게
    css = html[html.index(".tr-tracking.tr-tracking-float {"):html.index("}", html.index(".tr-tracking.tr-tracking-float {")) + 1]
    assert "flex: 0 0 auto;" in css and "width: 100%;" in css and "margin-top: 0;" in css

    mount = _block(html, "function mountDriverLiveCard(box) {", "function dockDriverLiveCardInTracker(box) {")
    assert 'const list = $("chatList");' in mount
    assert 'box.classList.add("tr-tracking-float");' in mount
    assert 'box.classList.remove("hidden");' in mount
    # 이미 맨 아래에 있으면 다시 옮기지 않고(반짝임·재생성 없음), 새 메시지 아래로 밀렸을 때만 맨 끝으로 옮긴다
    assert "if (box.parentNode !== list || box !== list.lastElementChild) list.appendChild(box);" in mount
    assert "destroyTrackerMap" not in mount   # 카드를 옮길 뿐 지도를 없앴다 다시 만들지 않는다
    assert "innerHTML" not in mount

    dock = _block(html, "function dockDriverLiveCardInTracker(box) {", "function scrollDriverLiveCardIntoView() {")
    assert 'box.classList.remove("tr-tracking-float");' in dock
    assert 'const card = $("tracker");' in dock
    assert "card.appendChild(box);" in dock

    track = _block(html, "function updateTrackerTracking(order) {", "// 🎉 배달 완료 · 주문 취소를 처음 감지하면")
    # 기사 GPS 위치가 있을 때만 채팅창 맨 아래로 띄우고, 없을 때는 진행 상태 카드 안(그랩 링크·안내)
    assert "if (hasDriverPos) mountDriverLiveCard(box);\n    else dockDriverLiveCardInTracker(box);" in track
    # 위치 공유 처음 시작된 순간에만 부드럽게 내림 — 이후 5초 갱신은 스크롤을 건드리지 않는다
    assert "if (!trackerMap.liveShown) {" in track
    assert track.index("if (!trackerMap.liveShown) {") < track.index("trackerMap.liveShown = true;") < track.index("scrollDriverLiveCardIntoView();")
    assert track.count("scrollDriverLiveCardIntoView();") == 1
    assert "scrollToBottom" not in track
    # 진행 중이 아니거나(완료·취소) 보여 줄 게 없으면 카드를 되돌리고 숨긴다 + 지도 정리
    for hidden_branch in (
        'if (order.order_type === "pickup") {',
        "if (!showBox) {",
    ):
        i = track.index(hidden_branch)
        branch = track[i:i + 260]
        assert "dockDriverLiveCardInTracker(box);" in branch
        assert 'box.classList.add("hidden");' in branch
        assert "destroyTrackerMap();" in branch
    # 기사 위치 공유가 멈추면(hasDriverPos=false) 지도 파괴 + liveShown=false (다음 공유 때 다시 스크롤)
    else_branch = track[track.index("} else {\n      mapBox.classList.add(\"hidden\");"):]
    assert "destroyTrackerMap();" in else_branch
    assert "const trackerMap = { map: null, driverMarker: null, destMarker: null, lastKey: \"\", liveShown: false };" in html
    destroy = _block(html, "function destroyTrackerMap() {", "function trackerPinIcon(emoji, cls) {")
    assert "trackerMap.liveShown = false;" in destroy

    scroll = _block(html, "function scrollDriverLiveCardIntoView() {", "function updateTrackerTracking(order) {")
    assert "list.scrollTop = list.scrollHeight;" in scroll
    assert "if (trackerMap.map) invalidateMapSoon(trackerMap.map);" in scroll

    # 새 채팅 메시지가 붙으면 실시간 위치 카드를 그 아래(맨 끝)로 다시 옮긴다 — 지도는 그대로
    add = _block(html, "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {", "function buildProductCard(p) {")
    assert 'const liveCard = $("trTracking");' in add
    assert 'if (liveCard && liveCard.parentNode === $("chatList") && !liveCard.classList.contains("hidden")) {' in add
    assert '$("chatList").appendChild(liveCard);' in add
    assert "if (trackerMap && trackerMap.map) invalidateMapSoon(trackerMap.map);" in add
    assert add.index('$("chatList").appendChild(row);') < add.index('$("chatList").appendChild(liveCard);')

    # 정리 — 주문 종료(완료·취소)·트래커 중지·새 세션 초기화 때 진행 상태 카드 안으로 되돌리고 숨긴다
    stop = _block(html, "function stopTracker(clearSaved) {", "// '약 추가' — 인라인 진행 상태 카드는")
    assert "if (trBox) { dockDriverLiveCardInTracker(trBox); trBox.classList.add(\"hidden\"); }" in stop
    finished = _block(html, "function handleTrackerFinished(order) {", "let trackerCheckedAt = \"\";")
    assert "if (trBox) { dockDriverLiveCardInTracker(trBox); trBox.classList.add(\"hidden\"); }" in finished
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "const liveCard = $(\"trTracking\");" in reset
    assert "if (child !== card && child !== liveCard) list.removeChild(child);" in reset
    assert "if (liveCard) { dockDriverLiveCardInTracker(liveCard); liveCard.classList.add(\"hidden\"); }" in reset


# ---------------------------------------------------------------------------
# 7. 인라인 JS esprima 문법 검사
# ---------------------------------------------------------------------------

def test_inline_js_parses_with_esprima_order_notice_scroll(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
