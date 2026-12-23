# -*- coding: utf-8 -*-
"""🕒 추가 약 구매 유예(5분) — '추가 약 구매' 버튼을 누른 순간 고르는 동안은 10분이 지나도 주문할 수 있다.

- orders.add_items_grace_until TEXT NOT NULL DEFAULT '' 컬럼 (기존 DB 자동 마이그레이션)
- POST /api/orders/{order_id}/start-add-items (토큰 검증 필수)
  · pending/preparing 이고 현재 마감이 아직 남아 있을 때만 → 유예 마감 = max(기존 마감, now + 5분)
  · delivering/ready_for_pickup/completed/cancelled → 409 invalid_status_transition · 이미 마감 → 409 add_window_expired
- OrderStore.add_items: 상태 검사 1순위 유지 + 시간 마감 = max(created_at + 10분, add_items_grace_until)
- /chat: 추가 약 구매 버튼 → start-add-items 호출 후 유예 동안 카운트다운이 0이 되어도 모드 유지
  ("추가 약 구매 진행 중 (고르는 동안 주문 가능)"), 폴링으로 delivering 등 감지 시 즉시 마감
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import orders as orders_mod
import server

VN_TZ = timezone(timedelta(hours=7))


def order_payload(subtotal: int = 450000, **overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": subtotal, "qty": 1}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def add_payload(subtotal: int = 50000, **overrides):
    payload = {"items": [{"id": "102", "name": "추가약", "price_vnd": subtotal, "qty": 1}]}
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _backdate_created_at(store, order_id: str, seconds_ago: int) -> None:
    old = (datetime.now(VN_TZ) - timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute("UPDATE orders SET created_at = ? WHERE order_id = ?", (old, order_id))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. 스키마 — add_items_grace_until 컬럼 (기존 DB 자동 마이그레이션)
# ---------------------------------------------------------------------------


def test_grace_column_migrates_on_existing_db(tmp_path):
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE orders (order_id TEXT PRIMARY KEY, customer_name TEXT, phone TEXT, address TEXT,"
            " payment_method TEXT, note TEXT, items_json TEXT, subtotal_vnd INTEGER, delivery_fee_vnd INTEGER,"
            " total_vnd INTEGER, status TEXT, token TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.commit()
    finally:
        conn.close()
    store = orders_mod.OrderStore(str(db_path))
    try:
        cols = {row[1] for row in store._db().execute("PRAGMA table_info(orders)").fetchall()}
    finally:
        store.close()
    assert "add_items_grace_until" in cols


def test_order_dict_exposes_add_items_grace_until(client, tmp_store, stub_dk):
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    assert created["order"]["add_items_grace_until"] == ""
    polled = client.get(f"/api/orders/{oid}", params={"token": token}).json()["order"]
    assert polled["add_items_grace_until"] == ""


# ---------------------------------------------------------------------------
# 2. POST /api/orders/{order_id}/start-add-items
# ---------------------------------------------------------------------------


def test_start_add_items_requires_matching_token(client, tmp_store, stub_dk):
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    for bad in ("wrong-token", ""):
        resp = client.post(f"/api/orders/{oid}/start-add-items", json={"token": bad})
        assert resp.status_code == 404, resp.text
        assert resp.json()["code"] == "not_found"
    missing = client.post(f"/api/orders/{oid}/start-add-items", json={})
    assert missing.status_code == 404
    unknown = client.post("/api/orders/WR-20990101-999/start-add-items", json={"token": token})
    assert unknown.status_code == 404
    # 토큰이 틀리면 유예 기록도 남지 않는다
    assert tmp_store.get_order(oid, token=token)["add_items_grace_until"] == ""


def test_start_add_items_at_9m30s_extends_and_add_items_succeeds_at_10m30_and_12m(client, tmp_store, stub_dk):
    """주문 9분 30초 경과(30초 남음) → start-add-items → 10분 30초·12분 시점에도 add-items 200 OK."""
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    _backdate_created_at(tmp_store, oid, 9 * 60 + 30)

    started = client.post(f"/api/orders/{oid}/start-add-items", json={"token": token})
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["ok"] is True
    assert body["order_id"] == oid
    # 지금 + 5분 유예 (250~305초 남음)
    assert 250 <= body["remaining_seconds"] <= 305
    assert body["grace_until"]
    grace_dt = datetime.fromisoformat(body["grace_until"])
    assert grace_dt > datetime.now(VN_TZ) + timedelta(seconds=240)
    assert body["order"]["add_items_grace_until"] == body["grace_until"]

    # 고객 폴링에도 유예 마감이 내려온다
    polled = client.get(f"/api/orders/{oid}", params={"token": token}).json()["order"]
    assert polled["add_items_grace_until"] == body["grace_until"]

    # 10분 30초 경과 시점 — 유예 덕분에 추가 약 구매 성공
    _backdate_created_at(tmp_store, oid, 10 * 60 + 30)
    r1 = client.post(f"/api/orders/{oid}/add-items", json=add_payload(50000, token=token))
    assert r1.status_code == 200, r1.text
    assert r1.json()["order"]["subtotal_vnd"] == 500000
    assert r1.json()["breakdown"]["remaining_add_seconds"] > 0

    # preparing 상태에서 12분 경과 시점에도 유예가 남아 있으면 성공
    tmp_store.update_status(oid, "preparing")
    _backdate_created_at(tmp_store, oid, 12 * 60)
    r2 = client.post(f"/api/orders/{oid}/add-items", json=add_payload(25000, token=token))
    assert r2.status_code == 200, r2.text
    assert r2.json()["order"]["subtotal_vnd"] == 525000


def test_without_start_add_items_10m30s_is_blocked_with_add_window_expired(client, tmp_store, stub_dk):
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    _backdate_created_at(tmp_store, oid, 10 * 60 + 30)

    r = client.post(f"/api/orders/{oid}/add-items", json=add_payload(50000, token=token))
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "add_window_expired"
    assert r.json()["error"] == "주문 후 10분이 지나 약 추가가 마감되었습니다."

    # 이미 마감한 주문은 start-add-items 도 거부한다 (유예 시작 불가)
    late = client.post(f"/api/orders/{oid}/start-add-items", json={"token": token})
    assert late.status_code == 409, late.text
    assert late.json()["code"] == "add_window_expired"
    assert tmp_store.get_order(oid, token=token)["add_items_grace_until"] == ""


def test_delivering_during_grace_is_blocked_immediately(client, tmp_store, stub_dk):
    """유예 중이라도 delivering 으로 바뀌면 즉시 409 로 차단 — 상태 검사가 1순위."""
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    _backdate_created_at(tmp_store, oid, 9 * 60 + 30)
    assert client.post(f"/api/orders/{oid}/start-add-items", json={"token": token}).status_code == 200

    tmp_store.update_status(oid, "preparing")
    tmp_store.update_status(oid, "delivering")
    _backdate_created_at(tmp_store, oid, 11 * 60)   # 유예는 아직 한참 남아 있다

    r = client.post(f"/api/orders/{oid}/add-items", json=add_payload(50000, token=token))
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == "invalid_status_transition"
    assert body["error"] == "배달이 출발해 추가 약 구매가 마감되었어요."
    assert tmp_store.get_order(oid, token=token)["subtotal_vnd"] == 450000

    # delivering 상태에서는 start-add-items 도 409
    again = client.post(f"/api/orders/{oid}/start-add-items", json={"token": token})
    assert again.status_code == 409
    assert again.json()["code"] == "invalid_status_transition"


@pytest.mark.parametrize("final_status", ["ready_for_pickup", "completed", "cancelled"])
def test_start_add_items_rejected_for_final_or_pickup_ready_status(client, tmp_store, stub_dk, final_status):
    if final_status == "ready_for_pickup":
        created = client.post(
            "/api/orders",
            json=order_payload(450000, order_type="pickup", address="", visit_date="2026-12-24", visit_time="15:30"),
        )
        assert created.status_code == 201, created.text
        created = created.json()
        tmp_store.update_status(created["order_id"], "preparing")
        tmp_store.update_status(created["order_id"], "ready_for_pickup")
    else:
        created = _create(client)
        tmp_store.update_status(created["order_id"], "cancelled" if final_status == "cancelled" else "preparing")
        if final_status == "completed":
            tmp_store.update_status(created["order_id"], "delivering")
            tmp_store.update_status(created["order_id"], "completed")
    oid, token = created["order_id"], created["order_token"]
    _backdate_created_at(tmp_store, oid, 1 * 60)
    resp = client.post(f"/api/orders/{oid}/start-add-items", json={"token": token})
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "invalid_status_transition"
    assert tmp_store.get_order(oid, token=token)["add_items_grace_until"] == ""


def test_start_add_items_keeps_later_existing_deadline_and_boundary(tmp_store):
    """store 레벨 — 5분 유예가 기존 10분 마감보다 이르면 기존 마감 유지, 늦으면 연장."""
    validated = orders_mod.validate_order_payload(order_payload(450000))
    order, token = tmp_store.create_order(validated, 0, now=datetime(2026, 12, 23, 13, 0, 0, tzinfo=VN_TZ))
    oid = order["order_id"]
    # 13:02 → now+5분(13:07) < 10분 마감(13:10) → 기존 마감 유지
    early = tmp_store.start_add_items(oid, token, now=datetime(2026, 12, 23, 13, 2, 0, tzinfo=VN_TZ))
    assert early["grace_until"] == "2026-12-23T13:10:00+07:00"
    assert early["remaining_seconds"] == 480

    # 13:09:30 → now+5분(13:14:30) > 13:10 → 13:14:30 으로 연장
    late = tmp_store.start_add_items(oid, token, now=datetime(2026, 12, 23, 13, 9, 30, tzinfo=VN_TZ))
    assert late["grace_until"] == "2026-12-23T13:14:30+07:00"
    assert late["remaining_seconds"] == 300

    # 13:10:01 — 10분은 지났지만 유예 안이라 start-add-items 가 다시 5분 더 연장한다 (13:15:01)
    again = tmp_store.start_add_items(oid, token, now=datetime(2026, 12, 23, 13, 10, 1, tzinfo=VN_TZ))
    assert again["grace_until"] == "2026-12-23T13:15:01+07:00"
    assert again["remaining_seconds"] == 300

    add = orders_mod.validate_add_items_payload(add_payload(50000))
    # 유예 마감 정확히 13:15:01 까지는 허용
    updated, bd = tmp_store.add_items(
        oid, token, add["items"], now=datetime(2026, 12, 23, 13, 15, 1, tzinfo=VN_TZ)
    )
    assert updated["subtotal_vnd"] == 500000
    assert bd["remaining_add_seconds"] == 0

    # 1초라도 넘으면 거부
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.add_items(oid, token, add["items"], now=datetime(2026, 12, 23, 13, 15, 2, tzinfo=VN_TZ))
    assert exc.value.code == "add_window_expired" and exc.value.status_code == 409

    # 유예가 끝난 뒤에는 start-add-items 도 add_window_expired
    with pytest.raises(orders_mod.OrderError) as exc2:
        tmp_store.start_add_items(oid, token, now=datetime(2026, 12, 23, 13, 15, 2, tzinfo=VN_TZ))
    assert exc2.value.code == "add_window_expired" and exc2.value.status_code == 409


def test_add_items_window_remaining_seconds_accepts_grace_until():
    created_at = "2026-12-23T13:00:00+07:00"
    grace = "2026-12-23T13:14:30+07:00"
    now = datetime(2026, 12, 23, 13, 10, 30, tzinfo=VN_TZ)
    assert orders_mod.add_items_window_remaining_seconds(created_at, now) == 0
    assert orders_mod.add_items_window_remaining_seconds(created_at, now, grace) == 240
    # 유예가 10분 마감보다 이르면 무시된다
    assert orders_mod.add_items_window_remaining_seconds(created_at, now, "2026-12-23T13:07:00+07:00") == 0
    assert orders_mod.ADD_ITEMS_GRACE_SECONDS == 300


# ---------------------------------------------------------------------------
# 4. POST /api/orders/{order_id}/close-add-items — 추가 약 구매 종료(add_items_closed=1)
# ---------------------------------------------------------------------------


def test_close_add_items_requires_matching_token(client, tmp_store, stub_dk):
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    for bad in ("wrong-token", ""):
        resp = client.post(f"/api/orders/{oid}/close-add-items", json={"token": bad})
        assert resp.status_code == 404, resp.text
        assert resp.json()["code"] == "not_found"
    assert client.post(f"/api/orders/{oid}/close-add-items", json={}).status_code == 404
    assert client.post("/api/orders/WR-20990101-999/close-add-items", json={"token": token}).status_code == 404
    assert tmp_store.get_order(oid, token=token)["add_items_closed"] is False


def test_close_add_items_marks_closed_and_blocks_add_and_start(client, tmp_store, stub_dk):
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    assert created["order"]["add_items_closed"] is False

    closed = client.post(f"/api/orders/{oid}/close-add-items", json={"token": token})
    assert closed.status_code == 200, closed.text
    body = closed.json()
    assert body["ok"] is True
    assert body["add_items_closed"] is True
    assert body["order"]["add_items_closed"] is True

    # 고객 폴링(GET /api/orders/{id})에도 종료 표시가 내려온다 — 새로고침·재접속 시 카운트다운이 다시 켜지지 않는다
    polled = client.get(f"/api/orders/{oid}", params={"token": token}).json()["order"]
    assert polled["add_items_closed"] is True

    # 종료된 주문은 add-items · start-add-items 모두 409 add_items_closed 로 차단된다 (시간이 한참 남았어도)
    r_add = client.post(f"/api/orders/{oid}/add-items", json=add_payload(50000, token=token))
    assert r_add.status_code == 409, r_add.text
    assert r_add.json()["code"] == "add_items_closed"
    assert r_add.json()["error"] == "추가 약 구매가 종료되었어요."
    r_start = client.post(f"/api/orders/{oid}/start-add-items", json={"token": token})
    assert r_start.status_code == 409
    assert r_start.json()["code"] == "add_items_closed"
    order = tmp_store.get_order(oid, token=token)
    assert order["subtotal_vnd"] == 450000 and len(order["items"]) == 1

    # 다시 호출해도 그대로 성공 (멱등)
    again = client.post(f"/api/orders/{oid}/close-add-items", json={"token": token})
    assert again.status_code == 200 and again.json()["order"]["add_items_closed"] is True


def test_close_add_items_blocks_add_even_during_grace(client, tmp_store, stub_dk):
    """유예(add_items_grace_until)가 남아 있어도 종료(add_items_closed=1)됐으면 409 add_items_closed."""
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    _backdate_created_at(tmp_store, oid, 9 * 60 + 30)
    assert client.post(f"/api/orders/{oid}/start-add-items", json={"token": token}).status_code == 200
    assert client.post(f"/api/orders/{oid}/close-add-items", json={"token": token}).status_code == 200
    _backdate_created_at(tmp_store, oid, 11 * 60)
    r = client.post(f"/api/orders/{oid}/add-items", json=add_payload(50000, token=token))
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "add_items_closed"


def test_status_block_takes_priority_over_closed(client, tmp_store, stub_dk):
    """기존 상태 차단(delivering → invalid_status_transition)은 그대로 유지된다."""
    created = _create(client)
    oid, token = created["order_id"], created["order_token"]
    assert client.post(f"/api/orders/{oid}/close-add-items", json={"token": token}).status_code == 200
    tmp_store.update_status(oid, "preparing")
    tmp_store.update_status(oid, "delivering")
    r = client.post(f"/api/orders/{oid}/add-items", json=add_payload(50000, token=token))
    assert r.status_code == 409
    assert r.json()["code"] == "invalid_status_transition"
    assert r.json()["error"] == "배달이 출발해 추가 약 구매가 마감되었어요."
    r2 = client.post(f"/api/orders/{oid}/start-add-items", json={"token": token})
    assert r2.status_code == 409 and r2.json()["code"] == "invalid_status_transition"


def test_close_add_items_store_is_idempotent_and_keeps_grace(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload(450000))
    order, token = tmp_store.create_order(validated, 0, now=datetime(2026, 12, 23, 13, 0, 0, tzinfo=VN_TZ))
    oid = order["order_id"]
    started = tmp_store.start_add_items(oid, token, now=datetime(2026, 12, 23, 13, 9, 30, tzinfo=VN_TZ))
    closed = tmp_store.close_add_items(oid, token, now=datetime(2026, 12, 23, 13, 10, 0, tzinfo=VN_TZ))
    assert closed["add_items_closed"] is True
    assert closed["add_items_grace_until"] == started["grace_until"]
    assert tmp_store.close_add_items(oid, token)["add_items_closed"] is True
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.add_items(
            oid, token, orders_mod.validate_add_items_payload(add_payload(50000))["items"],
            now=datetime(2026, 12, 23, 13, 10, 30, tzinfo=VN_TZ),
        )
    assert exc.value.code == "add_items_closed" and exc.value.status_code == 409


# ---------------------------------------------------------------------------
# 5. /chat 프론트엔드 — start-add-items 호출 · 카운트다운 숨김 · 종료(close-add-items) · 상태 변경 시 즉시 마감
# ---------------------------------------------------------------------------


def _chat_html(client):
    return client.get("/chat").text


def test_chat_html_add_button_stops_countdown_and_calls_start_add_items(client):
    html = _chat_html(client)
    fn = html[html.index("async function handleTrackerAddMedicine()"):html.index("// ---- ➕ 약 추가 모드")]
    assert '"/api/orders/" + encodeURIComponent(tracker.orderId) + "/start-add-items"' in fn
    assert 'body: JSON.stringify({ token: tracker.token })' in fn
    assert "if (data.order) {" in fn and "tracker.order = data.order;" in fn
    assert "enterAddToOrder();" in fn
    # 버튼을 누른 순간 카운트다운 즉시 숨김/중지 + 버튼 문구 '추가 약 구매 진행 중'
    assert "stopTrackerAddTimer();" in fn
    assert 'startBtn.textContent = "추가 약 구매 진행 중";' in fn
    assert fn.index("stopTrackerAddTimer();") < fn.index("/start-add-items")
    # 서버 유예 응답을 받은 뒤에만 추가 약 구매 모드로 들어간다
    assert fn.index("/start-add-items") < fn.index("enterAddToOrder();")
    # 유예 마감(add_items_grace_until)을 남은 시간 계산에 반영
    assert "order.add_items_grace_until" in html
    assert "function orderAddGraceActive(order)" in html
    assert "const deadline = grace != null && grace > base ? grace : base;" in html
    # 종료(add_items_closed)된 주문은 버튼을 다시 눌러도 시작되지 않는다
    assert "if (tracker.order.add_items_closed) {" in fn


def test_chat_html_tracker_button_states_while_choosing_and_after_close(client):
    html = _chat_html(client)
    fn = html[html.index("function updateTrackerAddWindow()"):html.index("// '추가 약 구매' 클릭")]
    # 종료됨 → 버튼 비활성화 '추가 약 구매가 종료되었어요'
    assert 'if (order.add_items_closed) {' in fn
    assert 'btn.textContent = "추가 약 구매가 종료되었어요";' in fn
    # 고르는 중 → 카운트다운 숨김 + '추가 약 구매 진행 중'
    assert "if (addToOrder && addToOrder.orderNo === tracker.orderId) {" in fn
    assert 'btn.textContent = "추가 약 구매 진행 중";' in fn
    assert "stopTrackerAddTimer();" in fn
    # 새로고침·재접속 시에도 종료됐으면 카운트다운을 다시 켜지 않는다
    timer_fn = html[html.index("function startTrackerAddTimer()"):html.index("function updateTrackerAddWindow()")]
    assert "if (tracker.order && tracker.order.add_items_closed) { updateTrackerAddWindow(); return; }" in timer_fn
    assert "if (addToOrder && addToOrder.orderNo === tracker.orderId) { updateTrackerAddWindow(); return; }" in timer_fn


def test_chat_html_close_add_items_on_purchase_cancel_and_exit(client):
    html = _chat_html(client)
    # 서버 종료 API
    close_fn = html[html.index("async function closeAddItemsOnServer(orderNo, token)"):html.index("function exitAddToOrderWithoutPurchase(msg)")]
    assert '"/api/orders/" + encodeURIComponent(orderNo) + "/close-add-items"' in close_fn
    assert 'body: JSON.stringify({ token: token })' in close_fn
    # 구매하지 않고 나감 — 취소 버튼 · 메뉴 닫기 · 장바구니 닫기
    exit_fn = html[html.index("function exitAddToOrderWithoutPurchase(msg)"):html.index("function addOrderCombinedSubtotal()")]
    assert "closeAddItemsOnServer(mode.orderNo, mode.token)" in exit_fn
    assert "add_items_closed: true" in exit_fn
    assert "stopTrackerAddTimer();" in exit_fn
    cancel_fn = html[html.index("function cancelAddToOrder()"):html.index("function expireAddToOrder(msg)")]
    assert "exitAddToOrderWithoutPurchase();" in cancel_fn
    close_menu = html[html.index("function closeMenu()"):html.index("function setMenuSub(text)")]
    assert "if (addToOrder) {" in close_menu
    assert 'if (!$("cartDrawer").classList.contains("hidden")) return;   // 메뉴 → 장바구니로 이동한 경우' in close_menu
    assert "exitAddToOrderWithoutPurchase();" in close_menu
    assert '$("menuCartBtn").addEventListener("click", () => { closeMenu(); openDrawer(); });' in html
    close_drawer = html[html.index("function closeDrawer()"):html.index("// ---- 배달비 자동 계산")]
    assert "if (addToOrder) exitAddToOrderWithoutPurchase();" in close_drawer
    # 구매 완료(add-items 성공) → close-add-items 호출 후 추적 카드 갱신
    submit_fn = html[html.index("async function submitAddItems()"):html.index("function isActiveOrderStatus(status)")]
    assert "const closedOrder = await closeAddItemsOnServer(mode.orderNo, mode.token);" in submit_fn
    assert "if (closedOrder) updatedOrder = closedOrder;" in submit_fn
    assert "startTracker(mode.orderNo, mode.token, updatedOrder);" in submit_fn
    assert "stopTrackerAddTimer();" in submit_fn
    assert 'if (code === "add_items_closed") { expireAddToOrder(msg); return; }' in submit_fn


def test_chat_html_add_mode_banner_has_no_countdown_and_status_guard_remains(client):
    html = _chat_html(client)
    timer_fn = html[html.index("function startAddModeTimer()"):html.index("function renderAddModeBanner(box, remaining)")]
    # 폴링/타이머로 delivering/ready_for_pickup/completed/cancelled 가 감지되면 즉시 마감 (기존 로직 유지)
    assert "if (!addMedicineAllowedForStatus(addToOrder.order && addToOrder.order.status)) {" in timer_fn
    assert "expireAddToOrder(addMedicineBlockedMessage(addToOrder.order));" in timer_fn
    poll_fn = html[html.index("async function pollOrder()"):html.index("// ---- 🛵 배달 기사 실시간 위치")]
    assert "if (!addMedicineAllowedForStatus(data.order.status)) expireAddToOrder(addMedicineBlockedMessage(data.order));" in poll_fn
    banner_fn = html[html.index("function renderAddModeBanner(box, remaining)"):html.index("function updateAddModeBanners(")]
    assert '"➕ 주문번호 " + addToOrder.orderNo + "에 추가 약 구매 진행 중 (고르는 동안 주문 가능)"' in banner_fn
    assert "남은 시간" not in banner_fn
    assert "formatTrackerRemaining" not in banner_fn


def test_submit_add_items_still_uses_grace_aware_remaining_time(client):
    html = _chat_html(client)
    fn = html[html.index("async function submitAddItems()"):html.index("function isActiveOrderStatus(status)")]
    assert "const remaining = addToOrderRemainingMs();" in fn
    assert "if (remaining == null || remaining <= 0) { expireAddToOrder(); return; }" in fn
    assert "if (code === \"add_window_expired\") { expireAddToOrder(); return; }" in fn
    assert "if (code === \"invalid_status_transition\") { expireAddToOrder(msg); return; }" in fn
