# -*- coding: utf-8 -*-
"""🔧 2026-12-29 수정 2건 회귀 테스트.

1. 📦 맡겨주세요(leave_at_door) 주문의 '준비 중'·'배달 출발' 팝업에서 초록색 [확인] 버튼이 사라지던 버그.
   - syncStatusPopupAckState() 가 도착 팝업(ARRIVAL_PHOTO_POPUP_KINDS)이 아닌 팝업에서도
     #statusPopupAckRow 를 통째로 숨기고 return 하던 문제.
   - 도착 팝업(도착·수동 도착·5분·7분)에서만 2버튼·상태 배지를 숨기고,
     preparing·delivering 등 비도착 상태 팝업에서는 초록색 [확인](#statusPopupAck)이 보여야 한다.

2. 👁 사장님 미러 보기 화면(/chat?admin_order=...)에도 🛵 기사 위치링크 복사 버튼 추가.
   - 🔒 사장님 전용 박스 안, /admin 카드와 같은 조건(배달 주문의 준비 중·배달 출발 + driver_share_path 존재).
   - driver_share_path 는 관리자 인증 미러 API 에서만 내려오고 손님 조회 응답에는 절대 없어야 한다.
   - 클릭 시 location.origin + order.driver_share_path 를 클립보드로 복사(execCommand 폴백 포함) +
     toast("기사님 위치 공유 링크가 복사되었습니다. Zalo로 보내세요!").
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


# ---------------------------------------------------------------------------
# 1. 맡겨주세요 준비 중·배달 출발 팝업 — 초록색 [확인] 버튼 유지
# ---------------------------------------------------------------------------

def test_leave_at_door_popup_ack_only_hidden_for_arrival_popups(client):
    html = _chat_html(client)
    sync = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    # 맡겨주세요 분기가 도착 팝업 종류(ARRIVAL_PHOTO_POPUP_KINDS)일 때만 숨긴다 — 모든 팝업에서 숨기지 않는다
    assert 'if (leaveAtDoor && ARRIVAL_PHOTO_POPUP_KINDS.indexOf(String(statusPopup.kind || "")) >= 0) {' in sync
    assert "if (leaveAtDoor) {\n      if (stateBox) stateBox.classList.add(\"hidden\");\n      if (row) row.classList.add(\"hidden\");\n      return;\n    }" not in sync
    branch = sync[sync.index("const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);"):]
    guard = branch[branch.index("if (leaveAtDoor && ARRIVAL_PHOTO_POPUP_KINDS"):branch.index("// 📷 도착 팝업은")]
    assert 'if (stateBox) stateBox.classList.add("hidden");' in guard
    assert 'if (row) row.classList.add("hidden");' in guard
    assert "return;" in guard
    # preparing · delivering 팝업은 ackMode=false 분기로 내려가 상태 배지·오답 버튼만 숨기고
    # [확인] 버튼은 row 안에 그대로 보이며 문구는 preset.ack('확인') 으로 맞춰진다
    non_ack = sync[sync.index("if (!statusPopup.ackMode) {"):]
    assert 'btn.textContent = (STATUS_POPUP_TEXT[statusPopup.kind] || STATUS_POPUP_TEXT.arrived).ack;' in non_ack
    assert 'if (row) row.classList.remove("has-choice");' in non_ack
    assert 'if (row) row.classList.add("hidden");' not in non_ack
    assert 'preparing: { title: "📦 준비중입니다.", desc: "약을 준비하고 있어요 · 잠시만 기다려 주세요", ack: "확인" }' in html
    assert 'delivering: { title: "🛵 배달이 출발했습니다!", desc: "기사님이 곧 출발해요 · 조금만 기다려 주세요", ack: "확인" }' in html
    # 상태 팝업을 열 때 ackRow 의 hidden 을 벗겨 두고, 초록색은 .arrival-popup-ack 기본 배경(#0f766e)
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert 'if (ackRow) ackRow.classList.remove("has-choice", "hidden");' in show
    assert ".arrival-popup-ack {" in html
    assert "background: #0f766e;" in html


def test_leave_at_door_arrival_and_completed_popups_unchanged(client):
    html = _chat_html(client)
    # 도착 팝업(도착·수동·5분·7분)은 기존처럼 맡겨주세요 안내만 (팝업·2버튼 없음)
    show = _block(html, "function showStatusPopup(opts) {", "function closeStatusPopup() {")
    assert "if (ackMode && isLeaveAtDoorOrder(order)) {" in show
    assert "showLeaveAtDoorArrivalNotice(order, kind);" in show
    # 완료 확인 팝업(✅ 확인했습니다) 분기는 그대로 맡겨주세요 분기보다 먼저 처리
    sync = _block(html, "function syncStatusPopupAckState() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    assert sync.index("statusPopup.kind === LEAVE_AT_DOOR_COMPLETED_KIND") < sync.index("const leaveAtDoor = isLeaveAtDoorOrder(tracker.order);")
    assert 'if (row) row.classList.remove("hidden", "has-choice");' in sync


# ---------------------------------------------------------------------------
# 2. 사장님 미러 보기 — 🛵 기사 위치링크 복사 버튼
# ---------------------------------------------------------------------------

def test_mirror_share_button_markup_inside_admin_only_box(client):
    html = _chat_html(client)
    box = _block(html, 'id="trAdminControls"', '<div id="trDriverArrival"')
    assert 'id="trAdminShareRow"' in box
    assert 'id="trAdminDriverShareBtn"' in box
    assert ">🛵 기사 위치링크 복사</button>" in box
    # 기존 기사 오토바이 번호 박스 아래, 안내 문구 위
    assert box.index('id="trAdminPlateBox"') < box.index('id="trAdminShareRow"') < box.index('id="trAdminHint"')
    # 사장님 전용 영역은 관리자 세션이 있을 때만 보인다
    update = _block(html, "function updateAdminControls(order) {", "async function runAdminStateAction")
    assert "const show = !!(adminSession.isAdmin && order);" in update
    assert 'box.classList.toggle("hidden", !show);' in update


def test_mirror_share_button_visibility_matches_admin_card_conditions(client):
    html = _chat_html(client)
    update = _block(html, "function updateAdminControls(order) {", "async function runAdminStateAction")
    assert 'const sharePath = String(order.driver_share_path || "").trim();' in update
    assert 'const showShare = !!adminSession.isAdmin && !isPickup && (status === "preparing" || status === "delivering") && !!sharePath;' in update
    assert 'shareRow.classList.toggle("hidden", !showShare);' in update
    assert 'shareBtn.classList.toggle("hidden", !showShare);' in update
    assert 'shareBtn.disabled = !showShare || !!adminSession.busy;' in update
    # /admin 카드와 같은 조건: 배달 주문(!isPickup)의 preparing · delivering
    admin_html = client.get("/admin").text
    assert 'if (!isPickup && (status === "preparing" || status === "delivering")) {' in admin_html


def test_mirror_share_copy_uses_driver_share_path_clipboard_fallback_and_toast(client):
    html = _chat_html(client)
    fn = _block(html, "function copyMirrorDriverShareLink(order) {", "function updateAdminControls(order) {")
    assert "if (!adminSession.isAdmin) return false;" in fn
    assert 'const path = String((order && order.driver_share_path) || "").trim();' in fn
    assert "const url = location.origin + path;" in fn
    assert 'copyAndToast(url, "기사님 위치 공유 링크가 복사되었습니다. Zalo로 보내세요!"' in fn
    # 클립보드 API + textarea/execCommand 폴백
    copy = _block(html, "async function copyAndToast(text, okMessage, failMessage) {", "function renderKrwCalcLoading() {")
    assert "navigator.clipboard && navigator.clipboard.writeText" in copy
    assert 'document.execCommand("copy")' in copy
    # 사장님 로그인 상태에서만 클릭 동작 (버튼은 사장님 전용 박스 안에 있다)
    assert 'if (mirrorDriverShareBtn) mirrorDriverShareBtn.addEventListener("click", () => { copyMirrorDriverShareLink(tracker.order || null); });' in html
    # 손님 /chat 응답 조회·화면에는 driver_share_path 를 노출하지 않는다 (미러 API 전용)
    mirror_payload = _block(html, "function applyMirrorPayload(data, opts) {", "async function loadMirrorOnce(initial) {")
    assert "driver_share_path" not in mirror_payload   # 별도 렌더 없이 order 객체 그대로 사용


def test_driver_share_path_only_in_admin_authenticated_mirror_not_customer_api(client, tmp_store, stub_dk):
    sid = "mirror-share-regress-0001"
    created = _create(client, session_id=sid, handoff_type="leave_at_door", room_number="I동 502호")
    oid = created["order_id"]
    token = created["order_token"]

    # 손님 주문 조회 응답에는 driver_share_path·기사 토큰이 없다
    polled = client.get(f"/api/orders/{oid}", params={"token": token})
    assert polled.status_code == 200
    assert "driver_share_path" not in polled.json()["order"]
    assert "driver_token" not in polled.json()["order"]

    # 미인증 미러 조회는 401
    assert client.get(f"/api/admin/orders/{oid}/mirror").status_code == 401

    # 사장님 로그인 후 미러 API — 준비 중·배달 출발 상태에서 driver_share_path 가 내려온다
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{oid}/status", json={"status": "preparing"}).status_code == 200
    data = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert data["ok"] is True
    share_path = data["order"]["driver_share_path"]
    assert share_path.startswith(f"/driver/{oid}?token=")

    assert client.post(f"/api/admin/orders/{oid}/status", json={"status": "delivering", "eta_minutes": 10}).status_code == 200
    data = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert data["order"]["status"] == "delivering"
    assert data["order"]["driver_share_path"] == share_path

    # 손님 조회에는 계속 없음
    polled2 = client.get(f"/api/orders/{oid}", params={"token": token}).json()["order"]
    assert "driver_share_path" not in polled2


def test_inline_js_parses_with_esprima_mirror_share(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
