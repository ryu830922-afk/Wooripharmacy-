# -*- coding: utf-8 -*-
"""📷 기사 도착 팝업 — 도착 위치 사진이 있을 때만 [주문장소가 맞습니다 / 주문 장소가 아니에요] 2버튼·⏳ 확인 전 배지 표시.

연욱님 요청(2026-12-24):
"사장주문판에서 배달도착 버튼 누를시 배달기사가 도착했습니다 내려가서 받아주세요 이문구만 뜨게하고
 주문장소가 맞습니다, 주문장소가 아니에요는 배달기사가 위치 사진 보낼시 뜨게해줘"

검증:
- Case A (사진 없음 — 사장님 주문판 [배달 도착] 버튼만 누른 경우):
  · 제목 '🛵 배달기사가 도착했습니다!' · 본문 '내려가서 받아주세요'
  · ⏳ 확인 전 배지·[주문장소가 맞습니다]·[주문 장소가 아니에요] 숨김 · [확인] 버튼 하나만
  · [확인] 은 ack 없이 팝업만 닫는다 (statusPopup.ackMode = false)
- Case B (사진 있음 — 기사님이 도착 위치 사진을 올린 경우):
  · 사진·⏳ 확인 전 배지·2버튼을 기존대로 보여 준다
- 팝업이 Case A 로 열린 뒤 폴링으로 사진이 올라오면 syncStatusPopupAckState() 가 Case B 로 바꾼다
- 맡겨주세요(leave_at_door) 기존 동작은 그대로
- 인라인 JS esprima 문법 검사 통과
"""

from __future__ import annotations

import re

import pytest

# (테스트는 /chat 응답 HTML 안의 인라인 JS 를 그대로 검사한다)

NO_PHOTO_DESC = "내려가서 받아주세요"


def _chat(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. Case A/B 판단 기준 — 기사 도착 위치 사진 유무
# ---------------------------------------------------------------------------

def test_arrival_popup_photo_constants_and_detector(client):
    html = _chat(client)
    assert f'const ARRIVAL_NO_PHOTO_DESC = "{NO_PHOTO_DESC}";' in html
    assert 'const ARRIVAL_PHOTO_POPUP_KINDS = ["arrived", "manual", "5m", "7m"];' in html
    fn = _block(html, "function hasArrivalLocationPhoto(order) {", "function statusPopupDescFor(kind, order) {")
    # driver_arrival_photos 목록(또는 예전 단일 사진 driver_arrival_photo_data_url)을 모두 보는 도우미
    assert "return arrivalPhotoUrlsOf(order || tracker.order).length > 0;" in fn
    photo_helper = _block(html, "function arrivalPhotoUrlsOf(order) {", "function arrivalPhotoUrlOf(order) {")
    assert "driver_arrival_photos" in photo_helper
    assert "driver_arrival_photo_data_url" in photo_helper
    # 도착 팝업 4종의 제목은 모두 '🛵 배달기사가 도착했습니다!' 그대로다
    texts = _block(html, "const STATUS_POPUP_TEXT = {", "function statusPopupDescFor(kind, order) {")
    for kind in ("arrived", "manual", "5m", "7m"):
        line = next(l for l in texts.splitlines() if l.strip().startswith(kind + ":") or l.strip().startswith('"' + kind + '":'))
        assert 'title: "🛵 배달기사가 도착했습니다!"' in line
    # Case B(사진 있음)의 기존 본문 문구는 그대로 남아 있다
    assert "기사님이 도착했어요 · 1층에서 받아 주세요" in texts


def test_status_popup_desc_for_returns_no_photo_notice_only_when_no_photo(client):
    html = _chat(client)
    desc = _block(html, "function statusPopupDescFor(kind, order) {", "// 🔔 팝업과 같은 제목·본문으로 함께 띄우는 브라우저 알림의 tag")
    # 맡겨주세요(leave_at_door) 분기 뒤에 사진 없는 도착 팝업 안내가 온다 — 맡겨주세요 동작은 그대로
    leave_at = desc.index('String(o.handoff_type || "") === "leave_at_door"')
    gate = desc.index('if (ARRIVAL_PHOTO_POPUP_KINDS.indexOf(kind) >= 0 && !hasArrivalLocationPhoto(o)) {')
    assert leave_at < gate
    assert "return ARRIVAL_NO_PHOTO_DESC;" in desc[gate:]
    assert desc.index("return ARRIVAL_NO_PHOTO_DESC;") < desc.index("return preset.desc;")


# ---------------------------------------------------------------------------
# 2. Case A — 사진 없음: '내려가서 받아주세요' + [확인] 하나만, 배지·2버튼 숨김
# ---------------------------------------------------------------------------

def test_case_a_no_photo_hides_badge_and_two_buttons(client):
    html = _chat(client)
    sync = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    # 맡겨주세요 분기 뒤에서 도착 팝업 4종을 사진 유무로 가른다
    leave_branch = sync.index("const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);")
    gate = sync.index("if (ARRIVAL_PHOTO_POPUP_KINDS.indexOf(popupKind) >= 0) {")
    assert leave_branch < gate
    assert "const hasPhoto = hasArrivalLocationPhoto(tracker.order);" in sync
    assert "statusPopup.ackMode = hasPhoto;" in sync
    block = sync[gate:sync.index("if (!statusPopup.ackMode) {")]
    # 제목·본문을 Case A/B 로 맞춘다
    assert "if (title) title.textContent = preset.title;" in block
    assert "if (desc && !statusPopup.wrongNotice) desc.textContent = hasPhoto ? statusPopupDescFor(popupKind, tracker.order) : ARRIVAL_NO_PHOTO_DESC;" in block
    # Case A(사진 없음): ⏳ 확인 전 배지·[주문 장소가 아니에요] 숨김, [확인] 하나만 두고 return
    a = block.index("if (!hasPhoto) {")
    case_a = block[a:block.index("if (wrongBtn) wrongBtn.classList.remove(\"hidden\");")]
    assert 'if (stateBox) stateBox.classList.add("hidden");' in case_a
    assert 'if (wrongBtn) wrongBtn.classList.add("hidden");' in case_a
    assert "btn.textContent = \"확인\";" in case_a
    assert "return;" in case_a
    # ackMode=false 라서 [확인]은 confirmArrivalAckFromPopup 을 부르지 않고 팝업만 닫는다
    confirm = _block(html, "async function confirmStatusPopup() {", "async function handleSoundAlertClick() {")
    assert "if (statusPopup.ackMode) { await confirmArrivalAckFromPopup(typeof arguments[0] === \"string\" ? arguments[0] : \"confirmed\"); return; }" in confirm
    assert "closeStatusPopup();" in confirm


# ---------------------------------------------------------------------------
# 3. Case B — 사진 있음: 사진·⏳ 확인 전 배지·2버튼 그대로
# ---------------------------------------------------------------------------

def test_case_b_with_photo_shows_badge_and_two_buttons_as_before(client):
    html = _chat(client)
    sync = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    gate = sync.index("if (ARRIVAL_PHOTO_POPUP_KINDS.indexOf(popupKind) >= 0) {")
    block = sync[gate:sync.index("if (!statusPopup.ackMode) {")]
    # Case B: 사진이 있으면 [주문 장소가 아니에요] 버튼을 다시 보여 주고 아래 ack 분기로 내려간다
    assert 'if (wrongBtn) wrongBtn.classList.remove("hidden");' in block
    assert block.index("if (!hasPhoto) {") < block.index('if (wrongBtn) wrongBtn.classList.remove("hidden");')
    after = sync[sync.index("if (!statusPopup.ackMode) {"):]
    # ⏳ 확인 전 배지 표시 + 2버튼 문구
    assert "const info = arrivalAckStateText(tracker.order);" in after
    assert "stateBox.classList.remove(\"hidden\");" in after
    assert 'b.textContent = pair[1] === "wrong" ? "주문 장소가 아니에요" : "주문장소가 맞습니다";' in after
    # 팝업을 열 때 사진을 먼저 보여 주는 syncStatusPopupPhoto 도 그대로 호출된다
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "syncStatusPopupAckState();" in show
    assert "syncStatusPopupPhoto();" in show


# ---------------------------------------------------------------------------
# 4. Case A 로 열린 뒤 사진이 폴링으로 올라오면 Case B 로 전환
# ---------------------------------------------------------------------------

def test_photo_arriving_later_on_poll_switches_popup_to_case_b(client):
    html = _chat(client)
    # 5초 주문 폴링(renderTracker)마다 syncStatusPopupAckState + syncStatusPopupPhoto 가 다시 불린다
    render = _block(html, "function renderTracker() {", "// 채팅창 위 얇은 고정 상태 바")
    assert "syncStatusPopupAckState();" in render
    assert "syncStatusPopupPhoto();" in render
    # 사진이 생기면 hasPhoto 가 true 가 되어 ackMode·2버튼·배지·원래 본문으로 되돌아간다 (하드코딩 없이 매번 계산)
    sync = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    assert "const hasPhoto = hasArrivalLocationPhoto(tracker.order);" in sync
    assert "statusPopup.ackMode = hasPhoto;" in sync
    # 사진 표시 함수도 도착 팝업 4종의 사진을 그대로 보여 준다
    photo = _block(html, "function syncStatusPopupPhoto() {", "// 📷 도착 안내 말풍선")
    assert '["arrived", "manual", "5m", "7m", "completed"]' in photo


# ---------------------------------------------------------------------------
# 5. 맡겨주세요(leave_at_door) 기존 동작 유지 · 인라인 JS 문법 검사
# ---------------------------------------------------------------------------

def test_leave_at_door_behavior_unchanged(client):
    html = _chat(client)
    sync = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    leave = sync[sync.index("const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);"):sync.index("const popupKind = String(statusPopup.kind || \"\");")]
    assert 'if (stateBox) stateBox.classList.add("hidden");' in leave
    assert 'if (row) row.classList.add("hidden");' in leave
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "if (ackMode && isLeaveAtDoorOrder(order)) {" in show
    assert "showLeaveAtDoorArrivalNotice(order, kind);" in show


# ---------------------------------------------------------------------------
# 6. 말풍선 2버튼(.msg-ack-row) · 인라인 카드 2버튼(#trArrivalAckRow) · ⏳ 확인 전 배지 — 사진 없으면 숨김
#    연욱님(2026-12-24): "사장 주문판에서 배달도착누르고 사진 안보냈는데 주문장소 맞습니다 이 문구 뜨잖아 빼라고"
# ---------------------------------------------------------------------------

def test_chat_bubble_ack_row_hidden_without_arrival_location_photo(client):
    html = _chat(client)
    # buildArrivalAckButton() 이 사진 없으면 hidden 행으로 만든다 (addMessage 는 그대로 붙인다)
    build = _block(html, "function buildArrivalAckButton() {", "async function ackDriverArrivalFromBubble(btn) {")
    assert 'const row = el("div", "msg-ack-row");' in build
    assert 'if (!hasArrivalLocationPhoto(tracker.order)) row.classList.add("hidden");' in build
    assert build.index('const row = el("div", "msg-ack-row");') < build.index('if (!hasArrivalLocationPhoto(tracker.order)) row.classList.add("hidden");')
    # addMessage — 맡겨주세요가 아닐 때 2버튼 행을 붙이되 사진이 없으면 숨김 상태로 붙는다
    add = _block(html, "function addMessage(role, text, products", "function buildProductCard(p)")
    assert 'String(text || "").indexOf("배달기사가 도착했습니다") >= 0' in add
    assert "body.appendChild(buildArrivalAckButton());" in add


def test_sync_arrival_ack_buttons_gates_msg_ack_row_on_photo(client):
    html = _chat(client)
    sync_btns = _block(html, "function syncArrivalAckButtons() {", "function buildArrivalAckButton() {")
    assert "const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);" in sync_btns
    assert "const noPhoto = !hasArrivalLocationPhoto(tracker.order);" in sync_btns
    assert 'if (row) row.classList.toggle("hidden", noPhoto);' in sync_btns
    # 맡겨주세요 분기는 기존 그대로
    assert 'if (row) row.classList.toggle("hidden", leaveAtDoor);' in sync_btns
    # 폴링(renderTracker)마다 다시 불려 사진이 나중에 올라오면 즉시 드러난다
    render = _block(html, "function renderTracker() {", "// 채팅창 위 얇은 고정 상태 바")
    assert "syncArrivalAckButtons();" in render


def test_inline_tracker_ack_row_and_pending_badge_hidden_without_photo(client):
    html = _chat(client)
    arrival = _block(html, "function updateTrackerArrival(order) {", "// ---- 🔒 사장님 전용 상태 버튼")
    assert "const hasPhoto = hasArrivalLocationPhoto(order);" in arrival
    # 2버튼 행: 맡겨주세요 숨김 뒤에 사진 없으면 숨김
    toggle_at = arrival.index('ackRow.classList.toggle("hidden", leaveAtDoor);')
    no_photo_at = arrival.index('if (!hasPhoto) ackRow.classList.add("hidden");')
    assert toggle_at < no_photo_at
    # ⏳ 확인 전 배지: 사진 없으면 숨김 · 손님이 이미 응답한 ackBadge 는 기존 그대로 보여 준다
    assert 'if (pendingBadge) pendingBadge.classList.toggle("hidden", ackInfo.acked);' in arrival
    assert arrival.index('if (!hasPhoto && pendingBadge) pendingBadge.classList.add("hidden");') > arrival.index('if (leaveAtDoor) {')
    assert 'ackBadge.classList.toggle("hidden", !ackInfo.acked);' in arrival
    # 사진 유무와 무관하게 문구·요소는 그대로 남아 있다
    assert 'id="trArrivalAckRow"' in html
    assert 'id="trArrivalPendingBadge"' in html
    assert '"msg-ack-btn", "주문장소가 맞습니다"' in html
    assert '"msg-ack-btn wrong", "주문 장소가 아니에요"' in html


def test_inline_js_parses_with_esprima_arrival_photo_gate(client):
    esprima = pytest.importorskip("esprima")
    html = _chat(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
