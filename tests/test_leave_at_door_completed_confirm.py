# -*- coding: utf-8 -*-
"""📦 맡겨주세요(leave_at_door) 배달 완료 팝업 — '✅ 확인했습니다' 누를 때까지 유지.

연욱님 승인 요청: 맡겨주세요 배달이 완료되면 1초 자동 종료·자동 초기화 대신
드롭오프 사진(1~2장) + '맡겼습니다 빠른 픽업 부탁드립니다' + '✅ 확인했습니다' 팝업을
손님이 확인할 때까지 유지한다. 확인 전에는 새로고침·재접속·20분 뒤에도 사진과 버튼이 그대로 보인다.

- direct(직접 받을게요) 완료: 기존 1000ms 뒤 감사 종료 화면 흐름 100% 유지.
- leave_at_door 완료: 확인 전에는 자동 초기화 플래그·ORDER_KEY·세션을 지우지 않고
  localStorage(woori_leave_at_door_pending_v1)에 주문번호·사진을 보관해 다시 띄운다.
- [✅ 확인했습니다] → 확인 완료 기록(woori_leave_at_door_confirmed_v1) + 팝업 닫기 +
  resetToFreshSession(채팅 세션·장바구니·주문 토큰 정리) + #completedThanksModal 감사 화면/창 닫기.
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


def test_leave_at_door_completed_popup_markup_and_constants(client):
    html = _chat_html(client)
    assert 'const LEAVE_AT_DOOR_PENDING_KEY = "woori_leave_at_door_pending_v1";' in html
    assert 'const LEAVE_AT_DOOR_CONFIRMED_KEY = "woori_leave_at_door_confirmed_v1";' in html
    assert 'const LEAVE_AT_DOOR_COMPLETED_KIND = "leave_at_door_completed";' in html
    assert 'const LEAVE_AT_DOOR_COMPLETED_TITLE = "📦 배달 완료 · 맡겼습니다";' in html
    assert 'const LEAVE_AT_DOOR_COMPLETED_DESC = "맡겼습니다 빠른 픽업 부탁드립니다\\n약품을 수령하신 뒤 아래 확인 버튼을 눌러 주세요.";' in html
    assert 'const LEAVE_AT_DOOR_COMPLETED_ACK_LABEL = "✅ 확인했습니다";' in html
    # 팝업 사진·버튼 요소는 기존 #statusPopupModal 안에 그대로 있다 (사진 2장 나란히 · 확인 버튼 하나)
    assert 'id="statusPopupPhotoGrid"' in html and 'id="statusPopupPhoto"' in html and 'id="statusPopupPhoto2"' in html
    assert 'id="statusPopupAck"' in html
    assert "#statusPopupModal.leave-completed .arrival-popup-card" in html
    assert "#statusPopupModal.leave-completed .arrival-popup-ack" in html
    assert "white-space: pre-line;" in html


def test_leave_at_door_completed_popup_holds_photos_and_confirm_button_until_tapped(client):
    html = _chat_html(client)
    show = _block(html, "function showLeaveAtDoorCompletedPopup(order) {", "// 📦 맡겨주세요 배달 완료 미확인 기록이 localStorage")
    assert "if (mirror.active) return;" in show
    assert "saveLeaveAtDoorPending(orderId, arrivalPhotoUrlsOf(o));" in show
    assert "statusPopup.kind = LEAVE_AT_DOOR_COMPLETED_KIND;" in show
    assert "statusPopup.locked = true;" in show
    assert "title.textContent = LEAVE_AT_DOOR_COMPLETED_TITLE;" in show
    assert "desc.textContent = LEAVE_AT_DOOR_COMPLETED_DESC;" in show
    assert "ackBtn.textContent = LEAVE_AT_DOOR_COMPLETED_ACK_LABEL;" in show
    assert 'closeBtn.classList.add("hidden");' in show                 # 닫기 버튼 숨김 — 우회 불가
    assert 'wrongBtn.classList.add("hidden");' in show                 # 오답 버튼 없음 — 버튼 하나만
    assert "syncStatusPopupPhoto();" in show
    # 자동 닫힘·자동 초기화 없음
    assert "setTimeout" not in show
    assert "scheduleCompletedThanksScreen" not in show
    assert "resetToFreshSession" not in show


def test_leave_at_door_completed_skips_one_second_auto_close_and_auto_reset(client):
    html = _chat_html(client)
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🚨 10분 무응답 자동 취소")
    done = check[check.index('if (status === "completed" && tracker.lastNotifiedStatus !== "completed") {'):]
    # 맡겨주세요 완료 → 사진·확인 팝업 유지 (감사 화면 자동 예약 없음)
    assert "if (isLeaveAtDoorOrder(order) && isLeaveAtDoorPendingCompletion(order)) {" in done
    leave_branch = done[done.index("if (isLeaveAtDoorOrder(order) && isLeaveAtDoorPendingCompletion(order)) {"):done.index("} else {")]
    assert "showLeaveAtDoorCompletedPopup(order);" in leave_branch
    assert "scheduleCompletedThanksScreen" not in leave_branch
    assert 'showStatusPopup({ kind: "completed" });' not in leave_branch
    # direct(직접 받을게요) 완료 → 기존 그대로 1000ms 뒤 감사 종료 화면
    else_branch = done[done.index("} else {"):]
    assert 'showStatusPopup({ kind: "completed" });' in else_branch
    assert "scheduleCompletedThanksScreen(orderId);" in else_branch
    assert else_branch.index('showStatusPopup({ kind: "completed" });') < else_branch.index("scheduleCompletedThanksScreen(orderId);")
    # 기존 1000ms 상수·타이머는 그대로
    assert "const COMPLETED_THANKS_DELAY_MS = 1000;" in html
    assert "let completedScreenTimer = null;" in html


def test_handle_tracker_finished_keeps_tracker_for_unconfirmed_leave_at_door(client):
    html = _chat_html(client)
    fn = _block(html, "function handleTrackerFinished(order) {", "let trackerCheckedAt")
    assert "const leaveAtDoorPending = isLeaveAtDoorOrder(order) && isLeaveAtDoorPendingCompletion(order);" in fn
    assert "rememberLeaveAtDoorPendingCompletion(order);" in fn
    assert "showLeaveAtDoorCompletedPopup(order);" in fn
    # 확인 전에는 stopTracker·자동 종료로 넘어가지 않는다
    assert "if (leaveAtDoorPending) return;" in fn
    assert fn.index("if (leaveAtDoorPending) return;") < fn.index('if (status === "completed") {')
    # cancelled(10분 무응답 자동 취소 포함)는 기존처럼 바로 정리
    assert "stopTracker(true);" in fn
    assert "setResetSessionOnLoad();" in fn


def test_reset_session_flag_and_chat_restore_wait_for_confirm(client):
    html = _chat_html(client)
    setter = _block(html, "function setResetSessionOnLoad() {", "function takeResetSessionFlag() {")
    assert "if (mirror.active) return;" in setter
    assert "isLeaveAtDoorOrder(o)" in setter
    assert "isLeaveAtDoorCompletedConfirmed(" in setter
    assert setter.index("isLeaveAtDoorCompletedConfirmed(") < setter.index('localStorage.setItem(RESET_SESSION_FLAG_KEY, "1")')
    # renderTracker · pollOrder · handleTrackerFinished 의 기존 호출 줄은 그대로
    assert 'if (status === "completed" || status === "cancelled") setResetSessionOnLoad();' in html

    restore = _block(html, "async function restoreChatSession(skipAutoReset) {", "// ---- chat bubbles ----")
    assert "if (!skipAutoReset && isFinishedChatSession(data, data.messages || [])) {" in restore
    finished = _block(html, "function isFinishedChatSession(data, msgs) {", "function updateStaffTakeover(flag)")
    assert "const pendingLeave = readLeaveAtDoorPending();" in finished
    assert "!isLeaveAtDoorCompletedConfirmed(pendingLatestId)) return false;" in finished
    assert finished.index("pendingLatestId") < finished.index("if (data && data.session_finished === true) return true;")
    # 기존 규칙(완료·취소 → 초기화, 진행 중 주문 → 복원) 유지
    assert 'if (latestStatus === "completed" || latestStatus === "cancelled") return true;' in finished
    assert "if (data && data.latest_order_id) return false;" in finished

    # 재접속·새로고침 때 저장된 사진·확인 팝업을 다시 띄운다
    assert "function restoreLeaveAtDoorCompletedPopup() {" in html
    restore_fn = _block(html, "function restoreLeaveAtDoorCompletedPopup() {", "// 📦 맡겨주세요(leave_at_door) 도착")
    assert "readLeaveAtDoorPending();" in restore_fn
    assert "showLeaveAtDoorCompletedPopup(snapshot);" in restore_fn
    init = html[html.index("const resetOnLoad = !orderFromUrl && takeResetSessionFlag();"):]
    assert "restoreLeaveAtDoorCompletedPopup();" in init


def test_confirm_button_marks_confirmed_resets_session_and_shows_thanks(client):
    html = _chat_html(client)
    confirm = _block(html, "function handleLeaveAtDoorCompletedConfirm() {", "async function confirmArrivalAckFromPopup()")
    assert "markLeaveAtDoorCompletedConfirmed(orderId);" in confirm
    assert "statusPopup.locked = false;" in confirm
    assert "showCompletedThanksScreen(orderId);" in confirm
    # 누르기 전에는 closeStatusPopup 이 막고, 확인 후에는 기존 감사 화면 흐름이 팝업을 닫고 세션을 초기화한다
    close_fn = _block(html, "function closeStatusPopup() {", "// 📍 '주문 장소가 아니에요' 선택")
    assert "if (statusPopup.kind === LEAVE_AT_DOOR_COMPLETED_KIND && statusPopup.locked) return;" in close_fn
    assert '$("statusPopupAck").addEventListener("click", confirmStatusPopup);' in html
    popup = _block(html, "async function confirmStatusPopup() {", "async function confirmArrivalAckFromPopup()")
    assert "if (statusPopup.kind === LEAVE_AT_DOOR_COMPLETED_KIND) { handleLeaveAtDoorCompletedConfirm(); return; }" in popup
    thanks = _block(html, "function showCompletedThanksScreen(orderId) {", "// 🚪 감사 종료 화면 [닫기]")
    assert "if (statusPopup.open) closeStatusPopup();" in thanks
    assert "resetToFreshSession();" in thanks
    assert 'modal.classList.remove("hidden");' in thanks
    assert "try { window.close(); } catch (_) {" in thanks
    # 확인 완료 기록 → pending 삭제
    mark = _block(html, "function markLeaveAtDoorCompletedConfirmed(orderId) {", "function leaveAtDoorPendingPhotos()")
    assert "localStorage.setItem(LEAVE_AT_DOOR_CONFIRMED_KEY" in mark
    assert "clearLeaveAtDoorPending(id);" in mark


def test_popup_photo_sync_uses_persisted_photos_for_leave_at_door_completed(client):
    html = _chat_html(client)
    sync = _block(html, "function syncStatusPopupPhoto() {", "// 🔔 #statusPopupModal 이 열려 있을 때")
    assert "kind === LEAVE_AT_DOOR_COMPLETED_KIND" in sync
    assert "leaveAtDoorPendingPhotos()" in sync
    ack = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    assert "if (statusPopup.kind === LEAVE_AT_DOOR_COMPLETED_KIND) {" in ack
    assert "btn.textContent = LEAVE_AT_DOOR_COMPLETED_ACK_LABEL;" in ack
    assert 'if (row) row.classList.remove("hidden", "has-choice");' in ack
    assert ack.index("statusPopup.kind === LEAVE_AT_DOOR_COMPLETED_KIND") < ack.index("const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);")


@pytest.mark.parametrize("path", ["/chat"])
def test_inline_js_parses_with_esprima_leave_at_door_completed(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
