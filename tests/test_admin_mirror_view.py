# -*- coding: utf-8 -*-
"""👁 /admin '손님 화면 보기'(/chat 실시간 미러 모드).

- GET /api/admin/orders/{order_id}/mirror — 관리자 인증 필수(무인증 401 · 없는 주문 404)
  반환: {ok, order, session_id, messages, staff_takeover, server_time} · ?after_id= 폴링 지원
- /admin 주문 카드 [👁 손님 화면 보기] 버튼 → /chat?admin_order={order_id} (새 탭)
- /chat?admin_order=... 미러 모드 — /api/admin/me 게이트(무인증은 즉시 일반 /chat 으로),
  손님 화면과 동일한 인라인 진행 카드 + 말풍선 + 🔒 사장님 전용 4버튼 + 기사 오토바이 번호 칩,
  손님 localStorage(session_id·장바구니·주문·리셋 플래그) 비오염, 하단 입력창은 직원 답장(POST /api/admin/chats/{sid}/reply)
"""

from __future__ import annotations

import re

import pytest

import server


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
# 1. GET /api/admin/orders/{order_id}/mirror — 관리자 인증 필수
# ---------------------------------------------------------------------------


def test_mirror_requires_admin_session(client, tmp_store, stub_dk):
    sid = "mirror-auth-session-0001"
    created = _create(client, session_id=sid)
    oid = created["order_id"]
    server.chat_session_store.append_message(sid, "user", "두통약 있나요?")

    unauth = client.get(f"/api/admin/orders/{oid}/mirror")
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "unauthorized"
    # 미인증 응답에는 주문·채팅 내용이 전혀 담기지 않는다
    assert "두통약" not in unauth.text
    assert "order" not in unauth.json()

    # 없는 주문도 무인증이면 401 (인증 검사가 먼저)
    assert client.get("/api/admin/orders/WR-20990101-999/mirror").status_code == 401


def test_mirror_returns_order_session_and_all_messages(client, tmp_store, stub_dk):
    sid = "mirror-detail-session-0001"
    created = _create(client, session_id=sid)
    oid = created["order_id"]

    store = server.chat_session_store
    store.append_message(sid, "user", "타이레놀 있나요?")
    store.append_message(sid, "assistant", "네, 타이레놀 500mg 있습니다.")

    _admin_login(client)
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": "배달 출발했습니다 :)"})
    assert reply.status_code == 200, reply.text

    resp = client.get(f"/api/admin/orders/{oid}/mirror")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["order_id"] == oid
    assert data["order"]["order_id"] == oid
    assert data["order"]["status"] == "pending"
    assert data["order"]["status_label"] == "접수 대기"
    assert data["order"]["items"][0]["name"] == "타이레놀 500mg"
    assert data["order"]["total_vnd"] == created["order"]["total_vnd"]
    # 사장님 주문판(_admin_order)과 같은 주문 정보 — 진행 이력·기사 위치 공유 경로 포함
    assert isinstance(data["order"]["history"], list) and data["order"]["history"]
    assert data["order"]["driver_share_path"].startswith(f"/driver/{oid}?token=")
    assert data["session_id"] == sid
    assert data["staff_takeover"] is True
    roles = [m["role"] for m in data["messages"]]
    texts = [m["text"] for m in data["messages"]]
    assert roles == ["assistant", "user", "assistant", "staff"]
    assert texts[1] == "타이레놀 있나요?"
    assert texts[2] == "네, 타이레놀 500mg 있습니다."
    assert texts[3] == "배달 출발했습니다 :)"
    assert isinstance(data["messages"][0]["id"], int)
    assert data["last_message_id"] == data["messages"][-1]["id"]
    assert data["server_time"]

    # ?after_id= 마지막 id 이후에는 새 메시지만 온다 (3초 폴링)
    last_id = data["last_message_id"]
    again = client.get(f"/api/admin/orders/{oid}/mirror", params={"after_id": last_id}).json()
    assert again["ok"] is True and again["messages"] == []
    store.append_message(sid, "user", "추가로 감기약도 주세요")
    after = client.get(f"/api/admin/orders/{oid}/mirror", params={"after_id": last_id}).json()
    assert [m["text"] for m in after["messages"]] == ["추가로 감기약도 주세요"]

    bad_after = client.get(f"/api/admin/orders/{oid}/mirror", params={"after_id": "abc"})
    assert bad_after.status_code == 400
    assert bad_after.json()["code"] == "invalid_after_id"


def test_mirror_reflects_status_changes_and_driver_plate(client, tmp_store, stub_dk):
    sid = "mirror-status-session-0001"
    created = _create(client, session_id=sid)
    oid = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{oid}/status", json={"status": "preparing"}).status_code == 200
    r = client.post(
        f"/api/admin/orders/{oid}/status",
        json={"status": "delivering", "eta_minutes": 20, "driver_plate": "65HA-06273"},
    )
    assert r.status_code == 200, r.text

    data = client.get(f"/api/admin/orders/{oid}/mirror").json()
    order = data["order"]
    assert order["status"] == "delivering"
    assert order["driver_plate"] == "65HA-06273"
    assert order["eta_minutes"] == 20
    # 자동 안내 말풍선('준비중입니다'·'배달이 출발했습니다')은 미러 메시지에 그대로 들어 있다
    texts = [m["text"] for m in data["messages"]]
    assert any("배달이 출발했습니다" in t for t in texts)
    assert any("기사오토바이 번호 65HA-06273입니다." in t for t in texts)


def test_mirror_404_for_unknown_order_and_empty_session_order(client, tmp_store, stub_dk):
    _admin_login(client)
    missing = client.get("/api/admin/orders/WR-20990101-999/mirror")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"

    created = _create(client)  # session_id 없음
    oid = created["order_id"]
    data = client.get(f"/api/admin/orders/{oid}/mirror")
    assert data.status_code == 200
    body = data.json()
    assert body["ok"] is True
    assert body["session_id"] == ""
    assert body["messages"] == []
    assert body["order"]["order_id"] == oid


# ---------------------------------------------------------------------------
# 2. /admin — [👁 손님 화면 보기] 버튼 + /chat?admin_order= 링크
# ---------------------------------------------------------------------------


def test_admin_html_has_customer_mirror_button_with_chat_alarm_bell(client):
    html = client.get("/admin").text
    assert "👁 손님 화면 보기" in html
    assert "/chat?admin_order=" in html
    assert 'mirrorLink.href = "/chat?admin_order=" + encodeURIComponent(order.order_id);' in html
    assert 'mirrorLink.target = "_blank";' in html
    assert 'mirrorLink.rel = "noopener";' in html
    # 💬 손님 채팅 버튼은 제거 — 손님 화면 보기(미러) 하나로 합쳐지고, 대기 문의는 🔔 종 알람으로 보여 준다
    assert "act chat-act" not in html and "actions.appendChild(chatBtn);" not in html
    mirror_idx = html.index("actions.appendChild(mirrorLink);")
    assert html.index("actions.appendChild(pingBtn);") < mirror_idx
    assert ".act.mirror-act" in html
    assert 'const mirrorLink = el("a", "act mirror-act", "👁 손님 화면 보기");' in html
    assert "if (chatUnread > 0 || chatNeedsStaff) {" in html
    assert 'mirrorLink.classList.add("chat-alarm");' in html
    assert 'el("span", "mirror-bell", "🔔"' in html
    assert "mirrorLink.appendChild(bell);" in html
    assert ".act.mirror-act.chat-alarm" in html and ".mirror-bell" in html
    assert "@media (prefers-reduced-motion: reduce) {" in html


# ---------------------------------------------------------------------------
# 3. /chat?admin_order= 미러 모드 — 인증 게이트 · localStorage 비오염 · 직원 답장 라우팅
# ---------------------------------------------------------------------------


def _chat_html(client):
    return client.get("/chat").text


def test_chat_html_mirror_badge_bar_and_back_link(client):
    html = _chat_html(client)
    assert 'id="mirrorBar"' in html
    assert "👁 사장님 미러 보기" in html
    assert "(손님 화면과 동일)" in html
    assert 'id="mirrorOrderId"' in html
    assert 'href="/admin"' in html and "← 주문판" in html
    assert "body.mirror-mode" in html
    assert ".mirror-bar" in html


def test_chat_html_mirror_mode_parses_admin_order_and_gates_with_admin_me(client):
    html = _chat_html(client)
    assert 'get("admin_order")' in html
    assert 'get("admin_session")' in html
    assert "const MIRROR_PRE_ORDER = !MIRROR_ORDER_ID && !!MIRROR_SESSION_ID;" in html
    assert "const MIRROR_MODE = !!MIRROR_ORDER_ID || MIRROR_PRE_ORDER;" in html
    start = html.index("async function startMirrorMode()")
    end = html.index("async function sendMirrorReply()")
    fn = html[start:end]
    # 1) 관리자 인증 확인 — /api/admin/me
    assert 'fetch("/api/admin/me"' in fn
    assert "data && data.ok && data.authenticated" in fn
    # 미인증이면 주문·채팅을 불러오지 않고 즉시 일반 /chat 으로
    assert 'location.replace("/chat")' in fn
    redirect_idx = fn.index('location.replace("/chat")')
    mirror_fetch_idx = fn.index("await loadMirrorOnce(true);")
    assert redirect_idx < mirror_fetch_idx
    # 2) 미러 API 호출
    assert '"/api/admin/orders/" + encodeURIComponent(mirror.orderId) + "/mirror?after_id="' in html
    assert "setInterval(pollMirror, 3000);" in fn
    # 3) 손님 화면과 동일한 인라인 진행 카드 + 🔒 사장님 전용 4버튼 재사용
    assert "mountTrackerCard({ silentScroll: true });" in html
    payload_fn = html[html.index("function applyMirrorPayload(data, opts)"):html.index("async function loadMirrorOnce(initial)")]
    assert "renderTracker();" in payload_fn
    assert "tracker.order = data.order;" in payload_fn
    assert 'tracker.token = "";' in payload_fn
    msg_fn = html[html.index("function rememberMirrorMessage(m)"):html.index("function applyMirrorPayload(data, opts)")]
    assert 'addMessage("assistant", m.text, m.products || [], null, !!m.show_delivery_fee_button, !!m.show_severe_symptom_button, m.action_buttons || []);' in msg_fn
    assert 'addMessage("staff", m.text);' in msg_fn
    assert 'addMessage("user", m.text);' in msg_fn


def test_chat_html_mirror_mode_skips_customer_state_and_protects_local_storage(client):
    html = _chat_html(client)
    init = html[html.index("// ---- init ----"):]
    # 미러 모드 분기가 getOrCreateSessionId / takeResetSessionFlag / loadCart 전에 early return
    branch = init.index("if (MIRROR_MODE) {")
    assert branch < init.index('sessionId = getOrCreateSessionId();')
    assert branch < init.index("takeResetSessionFlag();")
    assert branch < init.index("loadCart();")
    assert "startMirrorMode();" in init[branch:init.index('sessionId = getOrCreateSessionId();')]
    assert "return;" in init[branch:init.index("setPaymentMethod(\"bank_transfer\");")]
    # localStorage 를 쓰는 함수들은 미러 모드에서 아무것도 하지 않는다
    assert 'if (mirror.active) return;   // 👁 미러 모드에서는 손님 브라우저의 리셋 플래그(localStorage)를 건드리지 않는다' in html
    assert 'if (mirror.active) return;   // 👁 미러 모드에서는 세션 회전·localStorage 정리를 하지 않는다' in html
    assert 'if (mirror.active) return;   // 👁 미러 모드에서는 사장님 브라우저의 주문 추적(localStorage)을 건드리지 않는다' in html
    assert 'if (mirror.active) return;   // 👁 미러 모드에서는 사장님 브라우저의 장바구니(localStorage)를 건드리지 않는다' in html
    # 미러 모드 동안 손님 전용 동작(주문·메시지 전송·도착 확인)은 막힌다
    assert 'toast("👁 손님 화면 미러 보기에서는 손님 대신 메시지를 보낼 수 없어요. 아래 입력창에서 직원 답장을 보내세요.");' in html
    assert 'toast("👁 손님 화면 미러 보기에서는 손님이 직접 확인합니다.");' in html
    assert 'toast("👁 손님 화면 미러 보기에서는 주문을 바꿀 수 없어요. 사장님 주문판에서 처리해 주세요.");' in html


def test_chat_html_mirror_reply_is_sent_as_staff_message(client):
    html = _chat_html(client)
    fn = html[html.index("async function sendMirrorReply()"):html.index("function closePreOrderInquiry()")]
    assert '"/api/admin/chats/" + encodeURIComponent(mirror.sessionId) + "/reply"' in fn
    # 주문 미러 답장은 기존 그대로 { text }, 주문 전 문의 미러 답장은 keep_needs_staff: true 로 목록 유지
    assert 'JSON.stringify({ text: text })' in fn
    assert 'JSON.stringify({ text: text, keep_needs_staff: true })' in fn
    assert 'body: replyBodyText' in fn
    assert 'rememberMirrorMessage(Object.assign({ role: "staff" }, data.message))' in fn
    # closePreOrderInquiry() 분리 — 기존 미러 테스트 범위는 sendMirrorReply 까지
    assert 'async function closePreOrderInquiry()' in html
    # 하단 입력창 submit / Enter → 미러 모드에서는 sendMessage 대신 sendMirrorReply
    assert 'if (mirror.active) { sendMirrorReply(); return; }' in html
    assert html.count('if (mirror.active) { sendMirrorReply(); return; }') >= 2
    # 미러 모드의 입력창은 직원 답장용 — 사진 첨부 버튼 숨김
    assert "body.mirror-mode #chatPhotoBtn { display: none !important; }" in html
    assert 'input.placeholder = "손님에게 보낼 답장을 입력하세요 (약국 직원 · 사장님)";' in html


# ---------------------------------------------------------------------------
# 4. 인라인 JS 문법 검사 (esprima)
# ---------------------------------------------------------------------------


def _inline_scripts(html: str) -> list[str]:
    return re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)


@pytest.mark.parametrize("path", ["/chat", "/admin", "/driver/WR-20261223-001"])
def test_inline_js_parses_with_esprima_mirror(client, path):
    esprima = pytest.importorskip("esprima")
    resp = client.get(path)
    assert resp.status_code == 200
    scripts = _inline_scripts(resp.text)
    assert scripts, f"{path} has no inline script"
    for src in scripts:
        esprima.parseScript(src)


def test_sw_js_parses_with_esprima_mirror(client):
    esprima = pytest.importorskip("esprima")
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    esprima.parseScript(resp.text)


# ---------------------------------------------------------------------------
# 5. 🔕 손님 문의 확인 시 종 알람(🔔) 해제 — 미러 응답 unread/needs_staff + 읽음 처리
# ---------------------------------------------------------------------------


def _order_card(client, oid):
    listed = client.get("/api/admin/orders").json()["orders"]
    return {o["order_id"]: o for o in listed}[oid]


def test_mirror_response_includes_unread_and_needs_staff(client, tmp_store, stub_dk):
    sid = "mirror-alarm-session-0001"
    oid = _create(client, session_id=sid)["order_id"]
    store = server.chat_session_store
    store.append_message(sid, "user", "직원 연결해 주세요", mark_needs_staff=True)
    _admin_login(client)
    data = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert data["unread_by_staff"] == 1
    assert data["needs_staff"] is True
    # GET mirror 는 읽기 전용 — 종 알람이 GET 만으로 꺼지지 않는다
    assert _order_card(client, oid)["chat_unread_count"] == 1
    assert _order_card(client, oid)["chat_needs_staff"] is True


def test_chat_read_endpoint_clears_bell_and_new_message_relights_it(client, tmp_store, stub_dk):
    sid = "mirror-alarm-clear-0001"
    oid = _create(client, session_id=sid)["order_id"]
    store = server.chat_session_store
    store.append_message(sid, "user", "문의드립니다", mark_needs_staff=True)
    _admin_login(client)
    card = _order_card(client, oid)
    assert card["chat_unread_count"] == 1 and card["chat_needs_staff"] is True

    # [👁 손님 화면 보기] 클릭·미러 화면이 보내는 읽음 처리
    resp = client.post(f"/api/admin/chats/{sid}/read", json={"clear_needs_staff": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["session"]["unread_by_staff"] == 0
    card = _order_card(client, oid)
    assert card["chat_unread_count"] == 0 and card["chat_needs_staff"] is False
    mirror = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert mirror["unread_by_staff"] == 0 and mirror["needs_staff"] is False

    # 읽은 뒤 새 손님 메시지가 오면 🔔 종 알람이 다시 켜진다
    store.append_message(sid, "user", "하나 더 여쭤볼게요", mark_needs_staff=True)
    card = _order_card(client, oid)
    assert card["chat_unread_count"] == 1 and card["chat_needs_staff"] is True
    mirror = client.get(f"/api/admin/orders/{oid}/mirror").json()
    assert mirror["unread_by_staff"] == 1 and mirror["needs_staff"] is True


def test_chat_read_endpoint_requires_admin(client, tmp_store, stub_dk):
    sid = "mirror-alarm-auth-0001"
    _create(client, session_id=sid)
    resp = client.post(f"/api/admin/chats/{sid}/read", json={"clear_needs_staff": True})
    assert resp.status_code == 401


def test_admin_click_on_mirror_link_clears_bell_and_marks_read(client):
    html = client.get("/admin").text
    card = html[html.index("function buildOrderCard(order)"):html.index("function buildOrderSteps(order)")]
    handler_idx = card.index('mirrorLink.addEventListener("click", () => {')
    handler = card[handler_idx:card.index("actions.appendChild(mirrorLink);")]
    # 클릭 즉시 화면에서 종 알람 제거 (낙관적 업데이트)
    assert "order.chat_unread_count = 0;" in handler
    assert "order.chat_needs_staff = false;" in handler
    assert 'mirrorLink.classList.remove("chat-alarm");' in handler
    assert 'delete mirrorLink.dataset.chatAlarm;' in handler
    assert 'mirrorLink.querySelector(".mirror-bell")' in handler
    # 서버에도 읽음 처리 — clear_needs_staff: true · 새 탭 이동을 막지 않게 keepalive · 응답을 기다리지 않는다
    assert 'fetch("/api/admin/chats/" + encodeURIComponent(order.session_id) + "/read", {' in handler
    assert 'body: JSON.stringify({ clear_needs_staff: true })' in handler
    assert "keepalive: true" in handler
    assert "await " not in handler
    assert "state.chatReadPending.add(order.session_id);" in handler
    # 5초 폴링이 읽음 요청 중 종 알람을 되살리지 않게 로컬 잠금
    assert "chatReadPending: new Set()," in html
    assert "if (o && o.session_id && state.chatReadPending.has(o.session_id)) {" in html


def test_chat_mirror_mode_marks_read_when_visible(client):
    html = client.get("/chat").text
    fn = html[html.index("async function markMirrorRead(data) {"):html.index("async function startMirrorMode() {")]
    assert "if (document.visibilityState === \"hidden\") return;" in fn
    assert 'fetch("/api/admin/chats/" + encodeURIComponent(mirror.sessionId) + "/read", {' in fn
    assert 'body: JSON.stringify({ clear_needs_staff: true })' in fn
    # 같은 상태는 한 번만 — 3초 폴링마다 반복 요청하지 않는다
    assert "if (key === mirror.readKey) return;" in fn
    assert "if (resp.ok) mirror.readKey = key;" in fn
    # 미러 응답을 받을 때마다(최초 로드·폴링·탭 복귀) 읽음 판단
    load = html[html.index("async function loadMirrorOnce(initial) {"):html.index("async function pollMirror() {")]
    assert "markMirrorRead(data);" in load

