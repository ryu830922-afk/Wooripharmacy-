# -*- coding: utf-8 -*-
"""🏢 건물명 또는 동/호수(address_detail) — 배달 주문 필수 상세 주소.

검증 범위:
- orders.validate_order_payload: 배달 주문은 address_detail 필수(없으면 400 address_detail_required,
  "건물명 또는 동/호수를 입력해 주세요."), 포장·방문예약(pickup)은 숨김·빈 값
- 저장(orders.address_detail 열 · 기존 DB 마이그레이션) · 고객 폴링 · 관리자 목록 · 이전 주문내역 ·
  주문 내역 검색 · 기사 화면 · 텔레그램 알림에 포함
- /chat 장바구니 입력칸(배달 주소 바로 아래 · 지도 버튼 위) · 주문 접수 전 검증 · 페이로드 · localStorage
- /admin 카드·이력 카드·공유 문구 · /driver 기사 화면 표시
"""

from __future__ import annotations

import sqlite3

import orders as orders_mod


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "Green Building, 144 Nam Hòa, Phước Long A, Thủ Đức, Hồ Chí Minh",
        "address_detail": "Happy Valley Block I 1203호",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    return client.post("/api/orders", json=order_payload(**overrides))


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _driver_token(store, order_id):
    with store._lock:
        row = store._db().execute("SELECT driver_token FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    return row["driver_token"]


# ---------------------------------------------------------------------------
# 1. 백엔드 — 배달 주문은 address_detail 필수, 저장·조회
# ---------------------------------------------------------------------------

def test_delivery_order_saves_address_detail(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    order = data["order"]
    assert order["address_detail"] == "Happy Valley Block I 1203호"
    assert order["address"] == order_payload()["address"]
    # SQLite 저장 + 고객 폴링에도 그대로
    stored = tmp_store.get_order(order["order_id"])
    assert stored["address_detail"] == "Happy Valley Block I 1203호"
    polled = client.get(f"/api/orders/{order['order_id']}", params={"token": data["order_token"]}).json()["order"]
    assert polled["address_detail"] == "Happy Valley Block I 1203호"


def test_delivery_order_without_address_detail_is_rejected_400(client, tmp_store, stub_dk):
    for overrides in ({"address_detail": ""}, {"address_detail": "   "}, {"address_detail": None}):
        resp = _create(client, **overrides)
        assert resp.status_code == 400, resp.text
        data = resp.json()
        assert data["ok"] is False
        assert data["code"] == "address_detail_required"
        assert data["error"] == "건물명 또는 동/호수를 입력해 주세요."
    # 키 자체가 없는 예전 형식의 요청도 막힌다
    payload = order_payload()
    payload.pop("address_detail")
    missing = client.post("/api/orders", json=payload)
    assert missing.status_code == 400
    assert missing.json()["code"] == "address_detail_required"
    assert tmp_store.list_orders() == []


def test_address_detail_too_long_or_bad_type_is_rejected(client, tmp_store, stub_dk):
    long_resp = _create(client, address_detail="가" * 121)
    assert long_resp.status_code == 400
    assert "120자" in long_resp.json()["error"]
    bad_type = _create(client, address_detail=123)
    assert bad_type.status_code == 400
    assert tmp_store.list_orders() == []


def test_address_detail_whitespace_is_normalized(client, tmp_store, stub_dk):
    resp = _create(client, address_detail="  Block   I   1203호  ")
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["address_detail"] == "Block I 1203호"


def test_pickup_order_hides_and_ignores_address_detail(client, tmp_store, stub_dk):
    resp = _create(client, order_type="pickup", address="", address_detail="", visit_date="2026-12-22", visit_time="15:30")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["order_type"] == "pickup"
    assert order["address_detail"] == ""
    # pickup 에는 address_detail 이 없어도 되고, 보내도 저장하지 않는다
    resp2 = _create(client, order_type="pickup", address="", address_detail="뭔가", visit_date="2026-12-22", visit_time="15:30")
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["order"]["address_detail"] == ""
    stored = tmp_store.get_order(order["order_id"])
    assert stored["address_detail"] == ""


def test_leave_at_door_room_number_and_address_detail_coexist(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="leave_at_door", room_number="I동 502호", address_detail="Happy Valley Block I 502호")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["address_detail"] == "Happy Valley Block I 502호"
    assert order["room_number"] == "I동 502호"
    # 방·호실이 비어 있으면 기존 규칙대로 막힌다
    blocked = _create(client, handoff_type="leave_at_door")
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "room_number_required"


def test_orders_db_migration_adds_address_detail_column(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261201-001', 'tok', '홍길동', '090', 'addr', 'bank_transfer',
                '[]', 0, 0, 'pending', '2026-12-01T10:00:00+07:00', '2026-12-01T10:00:00+07:00')
        """
    )
    conn.commit()
    conn.close()
    store = orders_mod.OrderStore(str(db_path))
    try:
        db = store._db()
        cols = {row["name"] for row in db.execute("PRAGMA table_info(orders)").fetchall()}
        assert "address_detail" in cols
        row = db.execute("SELECT address_detail FROM orders WHERE order_id = 'WR-20261201-001'").fetchone()
        assert row["address_detail"] == ""
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 2. 관리자·기사·알림 — address_detail 노출
# ---------------------------------------------------------------------------

def test_admin_list_previous_search_and_driver_include_address_detail(client, tmp_store, stub_dk):
    first = _create(client).json()
    second = _create(client, address_detail="Happy Valley Block I 1204호").json()
    order_id = second["order_id"]

    _admin_login(client)
    listed = client.get("/api/admin/orders").json()["orders"]
    card = next(o for o in listed if o["order_id"] == order_id)
    assert card["address_detail"] == "Happy Valley Block I 1204호"

    prev = client.get(f"/api/admin/orders/{order_id}/previous").json()["previous_orders"]
    assert prev and prev[0]["address_detail"] == "Happy Valley Block I 1203호"

    found = client.get("/api/admin/orders/search", params={"q": "홍길동"}).json()["orders"]
    by_id = {o["order_id"]: o for o in found}
    assert by_id[order_id]["address_detail"] == "Happy Valley Block I 1204호"
    assert by_id[first["order_id"]]["address_detail"] == "Happy Valley Block I 1203호"

    driver_token = _driver_token(tmp_store, order_id)
    driver = client.get(f"/api/driver/{order_id}", params={"token": driver_token}).json()["order"]
    assert driver["address_detail"] == "Happy Valley Block I 1204호"


def test_telegram_new_order_message_includes_address_detail():
    import notifications

    order = {
        "order_id": "WR-20261223-001",
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "Green Building, 144 Nam Hòa",
        "address_detail": "Happy Valley Block I 1203호",
        "payment_label": "계좌이체",
        "delivery_fee_vnd": 0,
        "total_vnd": 120000,
        "note": "",
        "created_at": "2026-12-23T10:00:00+07:00",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8, "line_total_vnd": 120000}],
    }
    msg = notifications.new_order_message(order)
    assert "🏢 건물명·동/호수: Happy Valley Block I 1203호" in msg
    # 예전 주문처럼 address_detail 이 없으면 줄도 없다
    legacy = dict(order)
    legacy.pop("address_detail")
    assert "건물명·동/호수" not in notifications.new_order_message(legacy)


# ---------------------------------------------------------------------------
# 3. 화면 — /chat · /admin · /driver
# ---------------------------------------------------------------------------

def test_chat_has_required_address_detail_field_below_address_and_above_pin_button(client):
    html = client.get("/chat").text
    assert '<label for="fAddressDetail">건물명 또는 동/호수 *</label>' in html
    assert (
        '<input id="fAddressDetail" name="address_detail" type="text" maxlength="120" '
        'placeholder="예: Happy Valley Block I 1203호 / 건물명·동·호수" autocomplete="off">'
    ) in html
    addr_pos = html.index('id="fAddress"')
    detail_pos = html.index('id="fAddressDetail"')
    pin_pos = html.index('id="openPinMap"')
    assert addr_pos < detail_pos < pin_pos
    # 배달 주소 필드(#deliveryAddressField) 안에 있어 포장·방문예약(pickup)에서는 함께 숨는다
    field_start = html.index('id="deliveryAddressField"')
    field_end = html.index('id="pickupInfoField"')
    assert field_start < detail_pos < field_end
    # 필수 검증 문구 · 페이로드 · localStorage 저장·복원
    assert 'const ADDRESS_DETAIL_REQUIRED_MESSAGE = "건물명 또는 동/호수를 입력해 주세요.";' in html
    assert "if (!pickup && !addressDetail) {" in html
    assert "address_detail: pickup ? \"\" : addressDetail," in html
    assert 'const ADDRESS_DETAIL_KEY = "woori_address_detail_v1";' in html
    assert "loadAddressDetail();" in html
    assert 'if ($("fAddressDetail")) $("fAddressDetail").addEventListener("input", saveAddressDetail);' in html
    # 인라인 진행 카드에 주소와 함께 표시
    assert 'deliveryDetail ? " · 🏢 " + deliveryDetail : ""' in html
    # 주문 접수 전 검증이 3초 카운트다운보다 먼저
    submit = html[html.index("async function submitOrder()"):]
    assert submit.index("if (!pickup && !addressDetail) {") < submit.index("await startOrderCountdown()")


def test_admin_shows_address_detail_on_card_history_and_share(client):
    html = client.get("/admin").text
    assert '.kv .addr-detail {' in html
    assert 'addrWrap.appendChild(el("div", "addr-detail", "🏢 건물명·동/호수: " + addressDetail));' in html
    assert 'if (addrDetailText) box.appendChild(el("div", "prev-order-addr", "🏢 건물명·동/호수: " + addrDetailText));' in html
    assert 'if (addressDetail) lines.push("🏢 건물명·동/호수: " + addressDetail);' in html


def test_driver_shows_address_detail_row(client):
    html = client.get("/driver/WR-20261223-001").text
    assert 'id="addressDetail"' in html
    assert '건물명 · 동/호수' in html
    assert 'if ($("addressDetail")) $("addressDetail").textContent = order.address_detail || "-";' in html
