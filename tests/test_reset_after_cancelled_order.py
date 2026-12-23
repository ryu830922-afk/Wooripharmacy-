# -*- coding: utf-8 -*-
"""🧹 주문 취소(10분 무응답 자동 취소 포함) 뒤 /chat 재접속 — 이전 대화 기록·장바구니 초기화.

연욱님 첨부 사진: 🚨 10분째 무응답으로 인해 배달 주문 취소하겠습니다. 안내가 찍혀 취소가 끝난 세션인데,
홈 화면 '우리약국' 앱(/chat)을 다시 켰더니 이전 대화 기록과 '장바구니 2'가 그대로 남아 있었다.

수정 내용 (web/chat.html + 테스트):
- handleTrackerFinished() · renderTracker() · pollOrder() 에서 주문이 completed OR cancelled 로 끝나면
  setResetSessionOnLoad() 를 반드시 호출한다 (10분 무응답 자동 취소 arrival_auto_cancelled 포함).
- 일반 진입(?order=...&token=... 직접 링크 제외, 미러 모드 제외)에서 resetFlag 가 켜져 있거나
  서버가 알려 준 저장 세션의 최근 주문이 completed/cancelled 로 끝났으면 새 session_id 발급 +
  tracker 정리 + 장바구니 비우기(localStorage CART_KEY 제거, 장바구니 0).
- 주문이 아직 진행 중(pending/preparing/delivering/ready_for_pickup)이면 기존대로 그대로 복원한다.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

import pytest

import orders as orders_mod

VN_TZ = orders_mod.VN_TZ
MSG_10M = "🚨 10분째 무응답으로 인해 배달 주문 취소하겠습니다. 재주문 시 배달료 추가 청구됩니다."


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


def _set_order_fields(store, order_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute(f"UPDATE orders SET {sets} WHERE order_id = ?", list(fields.values()) + [order_id])
        conn.commit()
    finally:
        conn.close()


def _backdate_driver_arrived(store, order_id, seconds_ago):
    old = (datetime.now(VN_TZ) - timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
    _set_order_fields(store, order_id, driver_arrived_at=old)


def _arrive(client, store, order_id):
    dtoken = store.get_order(order_id)["driver_token"]
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _to_delivering(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    )
    assert resp.status_code == 200, resp.text


def _poll(client, order_id, token):
    resp = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


def _messages(client, sid):
    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. 서버 — 취소(10분 무응답 자동 취소 포함)로 끝난 세션 정보
# ---------------------------------------------------------------------------

def test_session_messages_after_10min_auto_cancel_report_cancelled_status(client, tmp_store, stub_dk):
    sid = "reset-cancel-auto-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    _arrive(client, tmp_store, order_id)
    _backdate_driver_arrived(tmp_store, order_id, 601)

    order = _poll(client, order_id, token)
    assert order["status"] == "cancelled"
    assert order["cancel_reason"] == "무응답"
    assert order["arrival_auto_cancelled"] is True

    data = _messages(client, sid)
    assert data["latest_order_id"] == order_id
    assert data["latest_order_status"] == "cancelled"
    # 서버 session_finished 는 completed 전용(그대로) — /chat 이 latest_order_status 의 cancelled 도 함께 본다
    assert data["session_finished"] is False
    texts = [m["text"] for m in data["messages"] if m.get("role") == "assistant"]
    assert texts.count(MSG_10M) == 1


def test_session_messages_after_manual_cancel_report_cancelled_status(client, tmp_store, stub_dk):
    sid = "reset-cancel-manual-0001"
    created = _create(client, session_id=sid)
    _admin_login(client)
    resp = client.post(
        f"/api/admin/orders/{created['order_id']}/status", json={"status": "cancelled", "reason": "재고소진"}
    )
    assert resp.status_code == 200, resp.text

    data = _messages(client, sid)
    assert data["latest_order_id"] == created["order_id"]
    assert data["latest_order_status"] == "cancelled"
    assert data["session_finished"] is False


def test_in_progress_order_is_not_a_finished_session(client, tmp_store, stub_dk):
    sid = "reset-cancel-active-0001"
    created = _create(client, session_id=sid)
    data = _messages(client, sid)
    assert data["latest_order_id"] == created["order_id"]
    assert data["latest_order_status"] == "pending"
    assert data["session_finished"] is False

    _admin_login(client)
    assert client.post(f"/api/admin/orders/{created['order_id']}/status", json={"status": "preparing"}).status_code == 200
    assert _messages(client, sid)["latest_order_status"] == "preparing"
    assert client.post(
        f"/api/admin/orders/{created['order_id']}/status", json={"status": "delivering", "eta_minutes": 10}
    ).status_code == 200
    assert _messages(client, sid)["latest_order_status"] == "delivering"


def test_new_active_order_after_cancelled_order_is_not_finished(client, tmp_store, stub_dk):
    sid = "reset-cancel-reorder-0001"
    first = _create(client, session_id=sid)
    _admin_login(client)
    assert client.post(
        f"/api/admin/orders/{first['order_id']}/status", json={"status": "cancelled", "reason": "무응답"}
    ).status_code == 200
    assert _messages(client, sid)["latest_order_status"] == "cancelled"

    second = _create(client, session_id=sid)
    latest = _messages(client, sid)
    assert latest["latest_order_id"] == second["order_id"]
    assert latest["latest_order_status"] == "pending"
    assert latest["session_finished"] is False


# ---------------------------------------------------------------------------
# 2. /chat 화면 — 취소 종료 시 리셋 플래그 (handleTrackerFinished · renderTracker · pollOrder)
# ---------------------------------------------------------------------------

def test_handle_tracker_finished_sets_reset_flag_for_completed_and_cancelled(client):
    html = _chat_html(client)
    fn = _block(html, "function handleTrackerFinished(order) {", "let trackerCheckedAt")
    # 완료·취소 모두 처리 대상
    assert 'if (status !== "completed" && status !== "cancelled") return;' in fn
    # 10분 무응답 자동 취소도 status === "cancelled" 이므로 같은 경로로 들어온다
    assert "setResetSessionOnLoad();" in fn
    # finishedNotified 등록 직후 · 카드 숨김 early-return 전에 공통으로 남긴다
    assert fn.index("tracker.finishedNotified.add(key);") < fn.index("setResetSessionOnLoad();")
    assert fn.index("setResetSessionOnLoad();") < fn.index('if ($("tracker").classList.contains("hidden")) return;')
    # completed 분기 안이 아니라 분기 전에 호출 — cancelled 도 반드시 플래그가 남는다
    assert fn.index("setResetSessionOnLoad();") < fn.index('if (status === "completed") {')
    assert "stopTracker(true);" in fn


def test_render_tracker_sets_reset_flag_when_finished(client):
    html = _chat_html(client)
    render = _block(html, "function renderTracker() {", "function updateOrderStatusBar(order)")
    assert 'const status = order.status || "pending";' in render
    assert 'if (status === "completed" || status === "cancelled") setResetSessionOnLoad();' in render


def test_poll_order_sets_reset_flag_when_finished(client):
    html = _chat_html(client)
    poll = _block(html, "async function pollOrder() {", "// ---- 🛵 배달 기사 실시간 위치")
    fin = poll[poll.index('if (data.order.status === "completed" || data.order.status === "cancelled") {'):]
    assert "setResetSessionOnLoad();" in fin
    assert fin.index("setResetSessionOnLoad();") < fin.index("handleTrackerFinished(data.order);")


def test_set_reset_session_on_load_skips_mirror_mode(client):
    html = _chat_html(client)
    fn = _block(html, "function setResetSessionOnLoad() {", "function takeResetSessionFlag() {")
    assert "if (mirror.active) return;" in fn
    assert 'localStorage.setItem(RESET_SESSION_FLAG_KEY, "1")' in fn


# ---------------------------------------------------------------------------
# 3. /chat 화면 — 다음 일반 로드 시 새 세션 + 장바구니 비우기 · 진행 중/링크/미러 예외
# ---------------------------------------------------------------------------

def test_is_finished_chat_session_handles_cancelled_and_keeps_in_progress(client):
    html = _chat_html(client)
    fn = _block(html, "function isFinishedChatSession(data, msgs) {", "function updateStaffTakeover(flag)")
    assert "if (data && data.session_finished === true) return true;" in fn
    assert 'const latestStatus = String((data && data.latest_order_status) || "");' in fn
    assert 'if (latestStatus === "completed" || latestStatus === "cancelled") return true;' in fn
    assert "if (data && data.latest_order_id) return false;" in fn
    # 완료·취소 판정이 진행 중 주문 판정보다 먼저다 — pending/preparing/delivering/ready_for_pickup 은 true 가 되지 않는다
    assert fn.index('if (latestStatus === "completed" || latestStatus === "cancelled") return true;') < fn.index(
        "if (data && data.latest_order_id) return false;"
    )
    for active in ("pending", "preparing", "delivering", "ready_for_pickup"):
        assert f'latestStatus === "{active}"' not in fn


def test_reset_to_fresh_session_rotates_session_and_clears_cart(client):
    html = _chat_html(client)
    reset = _block(html, "function resetToFreshSession(opts) {", "// 서버가 알려 준 세션 정보")
    assert "if (mirror.active) return;" in reset
    for snippet in (
        "localStorage.removeItem(ORDER_KEY);",
        "localStorage.removeItem(SCHEDULE_KEY);",
        "localStorage.removeItem(CART_KEY);",
        "localStorage.removeItem(RESET_SESSION_FLAG_KEY);",
        "cart = [];",
        "renderCart();",
        "rotateSessionId();",
        "renderedIds.clear();",
        "lastMessageId = 0;",
        "history = [];",
        "hideTrackerCard();",
        "tracker.orderId = null;",
        "tracker.token = null;",
        "tracker.order = null;",
    ):
        assert snippet in reset, snippet


def test_general_load_resets_after_cancelled_order_and_excludes_link_and_mirror(client):
    html = _chat_html(client)
    init_all = html[html.index("// ---- init ----"):]
    init = init_all[init_all.index("const orderFromUrl = readOrderFromUrl();"):]
    # 장바구니를 먼저 읽어도 resetToFreshSession 이 CART_KEY 를 지우고 cart=[] · renderCart() 로 '장바구니 0' 으로 만든다
    assert "loadCart();" in init_all
    assert init_all.index("loadCart();") < init_all.index("if (resetOnLoad) resetToFreshSession({ welcome: false });")
    # 플래그 또는 서버의 완료·취소 판정(isFinishedChatSession) → resetToFreshSession()
    assert "const resetOnLoad = !orderFromUrl && takeResetSessionFlag();" in init
    assert "if (resetOnLoad) resetToFreshSession({ welcome: false });" in init
    assert "else if (!resetOnLoad) {" in init and "restoreTracker();" in init
    restore = _block(html, "async function restoreChatSession(skipAutoReset)", "// ---- chat bubbles ----")
    assert "if (!skipAutoReset && isFinishedChatSession(data, data.messages || [])) {" in restore
    assert "resetToFreshSession();" in restore
    # ?order=...&token=... 직접 링크 로드 — 자동 초기화 건너뛰고 그 주문 추적을 보여 준다
    assert "restoreChatSession(!!orderFromUrl)" in init
    link_branch = init[init.index("if (orderFromUrl) {"):]
    assert "startTracker(orderFromUrl.order_id, orderFromUrl.token, null);" in link_branch
    # 미러 모드(MIRROR_MODE)는 early return — 손님 localStorage(세션·장바구니·리셋 플래그)를 건드리지 않는다
    assert "if (MIRROR_MODE) {" in init_all
    assert init_all.index("if (MIRROR_MODE) {") < init_all.index("takeResetSessionFlag();")
    assert init_all.index("if (MIRROR_MODE) {") < init_all.index("loadCart();")


def test_inline_js_parses_with_esprima_reset_after_cancelled(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
