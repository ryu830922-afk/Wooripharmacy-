# -*- coding: utf-8 -*-
"""POST /api/orders · GET /api/orders/{id} · SQLite 주문 저장소."""

from __future__ import annotations

import base64
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import orders as orders_mod
import server
from conftest import StubDeliveryK
from rate_limit import SlidingWindowLimiter

VN_TZ = timezone(timedelta(hours=7))


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "같은 약으로 부탁드려요",
        "items": [
            {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2},
            {"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "qty": 1, "option_note": "약물 알러지 없음"},
        ],
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    return client.post("/api/orders", json=order_payload(**overrides))


def test_create_order_returns_id_token_and_polls_status(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["ok"] is True
    order_id = data["order_id"]
    token = data["order_token"]
    assert re.fullmatch(r"WR-\d{8}-001", order_id)
    assert len(token) >= 20

    order = data["order"]
    assert order["status"] == "pending"
    assert order["status_label"] == "접수 대기"
    assert order["customer_name"] == "홍길동"
    assert order["payment_method"] == "bank_transfer"
    assert order["payment_label"] == "계좌이체"
    assert order["subtotal_vnd"] == 120000
    assert order["delivery_fee_vnd"] == 0
    assert order["total_vnd"] == 120000
    assert order["items"][0]["line_total_vnd"] == 30000
    assert order["items"][1]["option_note"] == "약물 알러지 없음"
    assert [h["status"] for h in order["history"]] == ["pending"]
    assert "token" not in order

    # 고객 폴링
    poll = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert poll.status_code == 200
    polled = poll.json()["order"]
    assert polled["status"] == "pending"
    assert polled["status_label"] == "접수 대기"
    assert polled["total_vnd"] == 120000
    assert "server_time" in poll.json()

    # 토큰이 없거나 틀리면 404 (존재 여부를 알려주지 않는다)
    assert client.get(f"/api/orders/{order_id}").status_code == 404
    assert client.get(f"/api/orders/{order_id}", params={"token": "wrong"}).status_code == 404
    assert client.get("/api/orders/WR-20260101-999", params={"token": token}).status_code == 404


def test_order_numbers_increment_and_persist_in_sqlite(client, tmp_store, stub_dk):
    first = _create(client).json()
    second = _create(client, customer_name="김하늘").json()
    assert first["order_id"].endswith("-001")
    assert second["order_id"].endswith("-002")
    assert first["order_id"] != second["order_id"]

    db_path = tmp_store.db_path
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT order_id, status, total_vnd FROM orders ORDER BY seq").fetchall()
        events = conn.execute("SELECT order_id, status FROM order_events ORDER BY id").fetchall()
    finally:
        conn.close()
    assert [r[0] for r in rows] == [first["order_id"], second["order_id"]]
    assert all(r[1] == "pending" and r[2] == 120000 for r in rows)
    assert events == [(first["order_id"], "pending"), (second["order_id"], "pending")]

    # 새 저장소 인스턴스로 다시 열어도 주문이 남아 있다 (SQLite 영속성)
    reopened = orders_mod.OrderStore(db_path)
    try:
        loaded = reopened.get_order(first["order_id"], token=first["order_token"])
        assert loaded is not None
        assert loaded["customer_name"] == "홍길동"
        assert len(reopened.list_orders()) == 2
    finally:
        reopened.close()


def test_order_number_resets_per_day_and_uses_ho_chi_min_timezone(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    day1 = datetime(2026, 12, 21, 23, 55, tzinfo=VN_TZ)
    day2 = datetime(2026, 12, 22, 0, 5, tzinfo=VN_TZ)
    o1, _ = tmp_store.create_order(validated, 0, now=day1)
    o2, _ = tmp_store.create_order(validated, 0, now=day1)
    o3, _ = tmp_store.create_order(validated, 0, now=day2)
    assert o1["order_id"] == "WR-20261221-001"
    assert o2["order_id"] == "WR-20261221-002"
    assert o3["order_id"] == "WR-20261222-001"
    assert o1["created_at"].startswith("2026-12-21T23:55:00+07:00")
    assert o3["created_at"].startswith("2026-12-22T00:05:00+07:00")


@pytest.mark.parametrize("overrides, code_part", [
    ({"customer_name": ""}, "이름"),
    ({"customer_name": "가" * 61}, "60자"),
    ({"phone": ""}, "전화번호"),
    ({"phone": "abc-defg"}, "전화번호"),
    ({"phone": "1234"}, "전화번호"),
    ({"address": "abc"}, "배달 주소"),
    ({"address": ""}, "배달 주소"),
    ({"payment_method": "bitcoin"}, "결제 방법"),
    ({"payment_method": ""}, "결제 방법"),
    ({"items": []}, "장바구니"),
    ({"items": "not-a-list"}, "장바구니"),
    ({"note": "메모" * 300}, "500자"),
])
def test_order_validation_rejects_bad_input(client, tmp_store, stub_dk, overrides, code_part):
    resp = _create(client, **overrides)
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False
    assert code_part in data["error"]
    assert tmp_store.list_orders() == []


@pytest.mark.parametrize("item", [
    {"id": "1", "name": "", "price_vnd": 1000, "qty": 1},
    {"id": "1", "name": "약", "price_vnd": -1, "qty": 1},
    {"id": "1", "name": "약", "price_vnd": "abc", "qty": 1},
    {"id": "1", "name": "약", "price_vnd": 1000, "qty": 0},
    {"id": "1", "name": "약", "price_vnd": 1000, "qty": 100},
    {"id": "1", "name": "약", "price_vnd": 1000, "qty": 1.5},
    {"id": "1", "name": "약", "price_vnd": 1000, "qty": 1, "option_note": "옵" * 201},
    "not-a-dict",
])
def test_order_item_validation(client, tmp_store, stub_dk, item):
    resp = _create(client, items=[item])
    assert resp.status_code == 400, resp.text
    assert resp.json()["ok"] is False


def test_order_rejects_too_many_items(client, tmp_store, stub_dk):
    items = [{"id": str(i), "name": f"약 {i}", "price_vnd": 1000, "qty": 1} for i in range(31)]
    resp = _create(client, items=items)
    assert resp.status_code == 400
    assert "최대 30" in resp.json()["error"]


def test_payment_method_korean_labels_are_accepted(client, tmp_store, stub_dk):
    cases = [
        ("계좌이체", "bank_transfer", "계좌이체"),
        ("현금", "cash", "만나서 현금결제"),
        ("현금결제", "cash", "만나서 현금결제"),
        ("만나서 현금결제", "cash", "만나서 현금결제"),
        ("배달 시 결제", "pay_on_delivery", "배달 시 결제"),
    ]
    for label, code, expected_label in cases:
        resp = _create(client, payment_method=label)
        assert resp.status_code == 201, resp.text
        order = resp.json()["order"]
        assert order["payment_method"] == code
        assert order["payment_label"] == expected_label


def test_cash_and_bank_transfer_payment_methods_flow_to_admin_and_telegram(client, tmp_store, stub_dk, monkeypatch):
    login = client.post("/api/admin/login", json={"password": "woori7537"})
    assert login.status_code == 200
    sent: list[str] = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    monkeypatch.setattr(server, "send_telegram", lambda text: sent.append(text) or True)

    bank = _create(client, payment_method="bank_transfer")
    assert bank.status_code == 201, bank.text
    bank_order = bank.json()["order"]
    assert bank_order["payment_method"] == "bank_transfer" and bank_order["payment_label"] == "계좌이체"

    cash = _create(client, payment_method="cash")
    assert cash.status_code == 201, cash.text
    cash_order = cash.json()["order"]
    assert cash_order["payment_method"] == "cash"
    assert cash_order["payment_label"] == "만나서 현금결제"

    # /admin 주문 목록에 선택한 결제수단이 그대로 표시된다
    listed = client.get("/api/admin/orders").json()["orders"]
    by_id = {o["order_id"]: o for o in listed}
    assert by_id[bank_order["order_id"]]["payment_label"] == "계좌이체"
    assert by_id[cash_order["order_id"]]["payment_method"] == "cash"
    assert by_id[cash_order["order_id"]]["payment_label"] == "만나서 현금결제"

    # 텔레그램 새 주문 알림에도 결제수단이 그대로 표시된다
    assert len(sent) == 2
    assert "결제: 계좌이체" in sent[0]
    assert "결제: 만나서 현금결제" in sent[1]


def test_delivery_fee_follows_shop_policy_without_coords_is_zero(client, tmp_store, monkeypatch):
    # 배달K 매장 설정값(예: 10,000동)과 무관하게 자체 주문 정책이 적용된다.
    # 좌표가 없는 주문은 배달비를 계산할 수 없으므로 0동으로 저장된다.
    monkeypatch.setattr(server, "client", StubDeliveryK(fee=10000, min_order=500000))
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["subtotal_vnd"] == 120000
    assert order["delivery_fee_vnd"] == 0
    assert order["total_vnd"] == 120000


def test_min_order_amount_is_enforced(client, tmp_store, stub_dk):
    # 최소 주문금액 100,000동 미만은 배달K 설정(0동/없음)과 무관하게 거절한다.
    resp = _create(
        client,
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    )
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "min_order"
    assert "100,000동" in data["error"]
    assert "30,000동" in data["error"]
    assert "70,000동" in data["error"]
    assert tmp_store.list_orders() == []


def test_min_order_boundary_100000_vnd(client, tmp_store, stub_dk):
    below = _create(client, items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 99999, "qty": 1}])
    assert below.status_code == 400
    assert below.json()["code"] == "min_order"

    exact = _create(client, items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 50000, "qty": 2}])
    assert exact.status_code == 201, exact.text
    assert exact.json()["order"]["subtotal_vnd"] == 100000


def test_pickup_order_under_min_order_is_accepted(client, tmp_store, stub_dk):
    # 🛍️ 포장·방문예약(pickup)은 최소 주문금액 100,000동 제한 없이 100,000동 미만도 정상 접수(201)한다.
    resp = _create(
        client,
        order_type="pickup",
        address="",
        visit_date="2026-12-22",
        visit_time="15:30",
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    )
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["order_type"] == "pickup"
    assert order["subtotal_vnd"] == 30000
    assert order["delivery_fee_vnd"] == 0
    assert order["total_vnd"] == 30000
    assert order["status"] == "pending"
    assert order["visit_time"] == "2026-12-22 15:30"


def test_pickup_order_just_below_min_order_is_accepted_but_delivery_is_blocked(client, tmp_store, stub_dk):
    # 99,999동(100,000동 1동 미만) — pickup 은 201 접수, 같은 금액의 delivery 는 400 차단.
    items = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 99999, "qty": 1}]
    pickup = _create(client, order_type="pickup", address="", visit_time="2026-12-22 16:00", items=items)
    assert pickup.status_code == 201, pickup.text
    assert pickup.json()["order"]["subtotal_vnd"] == 99999

    delivery = _create(client, order_type="delivery", items=items)
    assert delivery.status_code == 400, delivery.text
    data = delivery.json()
    assert data["ok"] is False and data["code"] == "min_order"
    assert "100,000동" in data["error"] and "1동 부족해요" in data["error"]


def test_delivery_order_under_min_order_is_blocked_with_explicit_order_type(client, tmp_store, stub_dk):
    # 🚚 배달 주문(order_type=delivery)은 기존처럼 100,000동 미만 차단(400 min_order)을 유지한다.
    resp = _create(
        client,
        order_type="delivery",
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    )
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False and data["code"] == "min_order"
    assert "100,000동" in data["error"] and "30,000동" in data["error"] and "70,000동" in data["error"]
    assert tmp_store.list_orders() == []


def test_order_still_succeeds_when_deliveryk_is_down(client, tmp_store, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = _create(client)
    assert resp.status_code == 201
    order = resp.json()["order"]
    assert order["delivery_fee_vnd"] == 0
    assert order["total_vnd"] == 120000


def test_order_rate_limit(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(server, "order_limiter", SlidingWindowLimiter(2, 60))
    assert _create(client).status_code == 201
    assert _create(client).status_code == 201
    third = _create(client)
    assert third.status_code == 429
    assert third.json()["code"] == "rate_limited"
    assert "Retry-After" in third.headers


def test_telegram_notification_is_sent_when_configured(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    sent: list[str] = []
    monkeypatch.setattr(server, "send_telegram", lambda text: sent.append(text) or True)

    resp = _create(client)
    assert resp.status_code == 201
    order_id = resp.json()["order_id"]
    assert len(sent) == 1
    message = sent[0]
    assert order_id in message
    assert "홍길동" in message
    assert "090 123 4567" in message
    assert "타이레놀 500mg ×2" in message
    assert "약물 알러지 없음" in message
    assert "120,000동" in message
    assert "계좌이체" in message


def test_telegram_not_called_when_not_configured(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    sent: list[str] = []
    monkeypatch.setattr(server, "send_telegram", lambda text: sent.append(text) or True)
    assert _create(client).status_code == 201
    assert sent == []


def test_store_status_flow_and_invalid_transitions(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]

    updated, changed = tmp_store.update_status(oid, "preparing")
    assert changed is True and updated["status"] == "preparing" and updated["status_label"] == "준비 중"
    # 같은 상태로 다시 바꾸면 changed=False, 이력은 늘지 않는다
    same, changed = tmp_store.update_status(oid, "preparing")
    assert changed is False and len(same["history"]) == 2

    updated, _ = tmp_store.update_status(oid, "배달 출발")  # 한국어 별칭 허용
    assert updated["status"] == "delivering"
    updated, _ = tmp_store.update_status(oid, "completed")
    assert updated["status"] == "completed"
    assert [h["status"] for h in updated["history"]] == ["pending", "preparing", "delivering", "completed"]

    for bad in ("preparing", "delivering", "cancelled"):
        with pytest.raises(orders_mod.OrderError) as exc:
            tmp_store.update_status(oid, bad)
        assert exc.value.status_code == 409
        assert exc.value.code == "invalid_transition"

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_status(oid, "teleported")
    assert exc.value.status_code == 400 and exc.value.code == "invalid_status"

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_status("WR-20000101-001", "preparing")
    assert exc.value.status_code == 404


def test_store_can_cancel_until_final(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    cancelled, changed = tmp_store.update_status(order["order_id"], "cancelled")
    assert changed is True
    assert cancelled["status"] == "cancelled" and cancelled["status_label"] == "취소"
    assert cancelled["history"][-1]["status"] == "cancelled"
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_status(order["order_id"], "preparing")
    assert exc.value.status_code == 409


def test_store_cannot_cancel_after_delivering(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    tmp_store.update_status(order["order_id"], "preparing")
    tmp_store.update_status(order["order_id"], "delivering")
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_status(order["order_id"], "cancelled")
    assert exc.value.status_code == 409


# ---------------------------------------------------------------------------
# 주문서 사진 첨부 (photo_data_url)
# ---------------------------------------------------------------------------

TINY_PHOTO = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 120).decode("ascii")


def test_order_saves_photo_data_url_and_admin_list_returns_it(client, tmp_store, stub_dk):
    resp = _create(client, photo_data_url=TINY_PHOTO)
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["photo_data_url"] == TINY_PHOTO

    # 고객 폴링에도 그대로 들어온다
    polled = client.get(f"/api/orders/{order['order_id']}", params={"token": resp.json()["order_token"]}).json()
    assert polled["order"]["photo_data_url"] == TINY_PHOTO

    # 관리자 주문 목록에 첨부 사진이 포함된다
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    listed = client.get("/api/admin/orders").json()["orders"]
    assert listed[0]["photo_data_url"] == TINY_PHOTO


def test_order_without_photo_has_empty_photo_data_url(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201
    assert resp.json()["order"]["photo_data_url"] == ""
    # 빈 문자열·공백은 "첨부 없음"으로 처리한다
    assert _create(client, photo_data_url="   ").json()["order"]["photo_data_url"] == ""


@pytest.mark.parametrize("photo", [
    "https://evil.example.com/photo.jpg",
    "data:text/html;base64,PGh0bWw+",
    "data:image/svg+xml;base64,PHN2Zy8+",
    "data:image/jpeg;base64,!!!not-base64",
    "data:image/jpeg;base64,",
    12345,
    {"data": "x"},
])
def test_order_rejects_invalid_photo_data_url(client, tmp_store, stub_dk, photo):
    resp = _create(client, photo_data_url=photo)
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False and data["code"] == "invalid_photo"
    assert tmp_store.list_orders() == []


def test_order_rejects_too_large_photo(client, tmp_store, stub_dk):
    big = "data:image/jpeg;base64," + base64.b64encode(b"0" * (orders_mod.MAX_PHOTO_BYTES + 10)).decode("ascii")
    resp = _create(client, photo_data_url=big)
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_photo"
    assert "2MB" in resp.json()["error"]


def test_order_migration_adds_photo_data_url_column_to_existing_db(tmp_path):
    db_path = str(tmp_path / "old_orders.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method, note,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261220-001', 'tok', '기존손님', '0901234567', '푸미흥 주소', 'bank_transfer', '',
                '[]', 150000, 150000, 'pending', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db_path)
    try:
        old = store.get_order("WR-20261220-001")
        assert old is not None and old["photo_data_url"] == ""
        validated = orders_mod.validate_order_payload(order_payload(photo_data_url=TINY_PHOTO))
        created, _ = store.create_order(validated, 0)
        assert created["photo_data_url"] == TINY_PHOTO
    finally:
        store.close()


def test_telegram_message_mentions_photo_when_attached(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    sent: list[str] = []
    monkeypatch.setattr(server, "send_telegram", lambda text: sent.append(text) or True)
    resp = _create(client, photo_data_url=TINY_PHOTO)
    assert resp.status_code == 201
    assert len(sent) == 1 and "첨부 사진 있음" in sent[0]


# ---------------------------------------------------------------------------
# 주문 ↔ 손님 채팅 세션 연결 (session_id)
# ---------------------------------------------------------------------------

CHAT_SESSION_ID = "chat-session-order-0001"


def test_order_saves_session_id_and_admin_orders_has_chat_summary(client, tmp_store, stub_dk):
    resp = _create(client, session_id=CHAT_SESSION_ID)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    order = data["order"]
    assert order["session_id"] == CHAT_SESSION_ID
    # 응답 order 외에 고객 폴링·SQLite 저장소에서도 유지된다
    polled = client.get(f"/api/orders/{data['order_id']}", params={"token": data["order_token"]}).json()
    assert polled["order"]["session_id"] == CHAT_SESSION_ID
    assert tmp_store.get_order(data["order_id"])["session_id"] == CHAT_SESSION_ID
    # 주문 시 해당 채팅 세션이 미리 만들어져 있어야 /admin 카드에서 바로 답장할 수 있다
    assert server.chat_session_store.get_session(CHAT_SESSION_ID) is not None

    # 손님이 주문 후 보낸 메시지 → /admin 주문 목록에 채팅 요약 배지 정보가 붙는다
    server.chat_session_store.append_message(CHAT_SESSION_ID, "user", "언제 배달돼요?", mark_needs_staff=True)

    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    listed = client.get("/api/admin/orders").json()["orders"]
    by_id = {o["order_id"]: o for o in listed}
    card = by_id[data["order_id"]]
    assert card["session_id"] == CHAT_SESSION_ID
    assert card["chat_unread_count"] == 1
    assert card["chat_needs_staff"] is True
    assert card["chat_staff_takeover"] is False

    # 사장님이 답장하면 직접답변중(takeover)·읽음 처리로 요약이 바뀐다
    reply = client.post(f"/api/admin/chats/{CHAT_SESSION_ID}/reply", json={"text": "곧 출발합니다."})
    assert reply.status_code == 200 and reply.json()["ok"] is True
    card = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}[data["order_id"]]
    assert card["chat_unread_count"] == 0
    assert card["chat_needs_staff"] is False
    assert card["chat_staff_takeover"] is True


def test_order_without_session_id_has_empty_session_and_no_chat_summary(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["session_id"] == ""
    # 공백만 보내면 미연결로 저장
    assert _create(client, session_id="   ").json()["order"]["session_id"] == ""

    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    listed = client.get("/api/admin/orders").json()["orders"]
    for item in listed:
        assert item["session_id"] == ""
        assert "chat_unread_count" not in item
        assert "chat_needs_staff" not in item
        assert "chat_staff_takeover" not in item


@pytest.mark.parametrize("bad", ["bad id!", "short", "가" * 12, "x" * 81, 12345, ["a"]])
def test_order_rejects_invalid_session_id(client, tmp_store, stub_dk, bad):
    resp = _create(client, session_id=bad)
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False and data["code"] == "invalid_session_id"
    assert tmp_store.list_orders() == []


def test_order_migration_adds_session_id_column_to_existing_db(tmp_path):
    db_path = str(tmp_path / "old_orders.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method, note,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261220-001', 'tok', '기존손님', '0901234567', '푸미흥 주소', 'bank_transfer', '',
                '[]', 150000, 150000, 'pending', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db_path)
    try:
        old = store.get_order("WR-20261220-001")
        assert old is not None and old["session_id"] == ""
        validated = orders_mod.validate_order_payload(order_payload(session_id=CHAT_SESSION_ID))
        created, _ = store.create_order(validated, 0)
        assert created["session_id"] == CHAT_SESSION_ID
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 총금액 수정 (update_total_amount) — 약 추가 등
# ---------------------------------------------------------------------------

def test_order_has_amount_adjustment_fields_by_default(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201
    order = resp.json()["order"]
    assert order["original_total_vnd"] is None
    assert order["amount_adjustment_reason"] == ""
    assert order["total_vnd"] == 120000


def test_store_update_total_amount_preserves_original_reason_and_history(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]
    assert order["total_vnd"] == 120000

    updated = tmp_store.update_total_amount(oid, 170000, reason="약 추가 +50,000동")
    assert updated["total_vnd"] == 170000
    assert updated["original_total_vnd"] == 120000
    assert updated["amount_adjustment_reason"] == "약 추가 +50,000동"
    last = updated["history"][-1]
    assert last["status"] == "pending"
    assert last["label"] == "금액 수정 (170,000동)"
    assert last["note"] == "약 추가 +50,000동"
    assert last["at"].endswith("+07:00")
    # 기존 상태 이력은 그대로 남아 있다
    assert [h["status"] for h in updated["history"]] == ["pending", "pending"]
    assert updated["history"][0]["label"] == "접수 대기"

    # 다시 조회해도 유지
    again = tmp_store.get_order(oid)
    assert again["total_vnd"] == 170000 and again["original_total_vnd"] == 120000

    # 두 번째 수정 — original_total_vnd 는 첫 수정 전 금액을 계속 보존한다
    second = tmp_store.update_total_amount(oid, 190000, reason="약 추가 +20,000동")
    assert second["total_vnd"] == 190000
    assert second["original_total_vnd"] == 120000
    assert second["amount_adjustment_reason"] == "약 추가 +20,000동"
    assert [h["label"] for h in second["history"]] == [
        "접수 대기", "금액 수정 (170,000동)", "금액 수정 (190,000동)"
    ]


def test_store_update_total_amount_without_reason(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    updated = tmp_store.update_total_amount(order["order_id"], 130000)
    assert updated["total_vnd"] == 130000
    assert updated["original_total_vnd"] == 120000
    assert updated["amount_adjustment_reason"] == ""
    assert updated["history"][-1]["label"] == "금액 수정 (130,000동)"
    assert "note" not in updated["history"][-1]


def test_store_update_total_amount_same_amount_is_noop(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]
    same = tmp_store.update_total_amount(oid, 120000, "사유만 입력")
    assert same["total_vnd"] == 120000
    assert same["original_total_vnd"] is None
    assert len(same["history"]) == 1


@pytest.mark.parametrize("bad", [-1, 100_000_001, "abc", 1.5, True, None, "150,000", [], {}])
def test_store_update_total_amount_rejects_invalid_amount(tmp_store, bad):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_total_amount(oid, bad)
    assert exc.value.status_code == 400
    assert exc.value.code == "invalid_amount"
    assert tmp_store.get_order(oid)["total_vnd"] == 120000


def test_store_update_total_amount_blocked_for_final_statuses(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    completed_order, _ = tmp_store.create_order(validated, 0)
    oid = completed_order["order_id"]
    for status in ("preparing", "delivering", "completed"):
        tmp_store.update_status(oid, status)
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_total_amount(oid, 130000, "약 추가")
    assert exc.value.status_code == 409
    assert exc.value.code == "invalid_status_transition"
    assert "배달 완료" in exc.value.message
    assert tmp_store.get_order(oid)["total_vnd"] == 120000

    cancelled_order, _ = tmp_store.create_order(validated, 0)
    tmp_store.update_status(cancelled_order["order_id"], "cancelled")
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_total_amount(cancelled_order["order_id"], 130000)
    assert exc.value.status_code == 409
    assert exc.value.code == "invalid_status_transition"

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_total_amount("WR-20990101-001", 130000)
    assert exc.value.status_code == 404 and exc.value.code == "not_found"


def test_store_update_total_amount_allowed_while_delivering(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]
    tmp_store.update_status(oid, "preparing")
    tmp_store.update_status(oid, "delivering")
    updated = tmp_store.update_total_amount(oid, 140000, "약 추가")
    assert updated["status"] == "delivering"
    assert updated["total_vnd"] == 140000
    assert updated["history"][-1]["status"] == "delivering"
    assert updated["history"][-1]["label"] == "금액 수정 (140,000동)"


def test_order_migration_adds_amount_adjustment_columns_to_existing_db(tmp_path):
    db_path = str(tmp_path / "old_orders.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE order_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL,
            status TEXT NOT NULL,
            at TEXT NOT NULL
        );
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method, note,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261220-001', 'tok', '기존손님', '0901234567', '푸미흥 주소', 'bank_transfer', '',
                '[]', 150000, 150000, 'pending', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
        INSERT INTO order_events (order_id, status, at)
        VALUES ('WR-20261220-001', 'pending', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db_path)
    try:
        old = store.get_order("WR-20261220-001")
        assert old is not None
        assert old["original_total_vnd"] is None
        assert old["amount_adjustment_reason"] == ""
        assert old["history"] == [
            {"status": "pending", "label": "접수 대기", "at": "2026-12-20T10:00:00+07:00"}
        ]
        updated = store.update_total_amount("WR-20261220-001", 180000, "약 추가")
        assert updated["total_vnd"] == 180000
        assert updated["original_total_vnd"] == 150000
        assert updated["amount_adjustment_reason"] == "약 추가"
        assert updated["history"][-1]["label"] == "금액 수정 (180,000동)"
        assert updated["history"][-1]["note"] == "약 추가"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 🛍️ 포장·방문예약 (order_type=pickup) + 방문 날짜·시간 (visit_time)
# ---------------------------------------------------------------------------

def test_pickup_order_needs_no_address_and_has_zero_delivery_fee_with_visit_datetime(client, tmp_store, stub_dk):
    resp = _create(client, order_type="pickup", address=None, visit_date="2026-12-22", visit_time="15:30")
    assert resp.status_code == 201, resp.text
    data = resp.json()
    order = data["order"]
    assert order["order_type"] == "pickup"
    assert order["order_type_label"] == "🛍️ 포장·방문예약"
    assert order["visit_time"] == "2026-12-22 15:30"
    assert order["address"] == "약국 방문 포장"
    assert order["delivery_fee_vnd"] == 0
    assert order["delivery_lat"] is None and order["delivery_lng"] is None
    assert order["delivery_fee_reason"] == ""
    assert order["subtotal_vnd"] == 120000 and order["total_vnd"] == 120000
    assert order["status"] == "pending"

    # 고객 폴링과 SQLite 에도 그대로 저장된다
    polled = client.get(f"/api/orders/{data['order_id']}", params={"token": data["order_token"]}).json()["order"]
    assert polled["order_type"] == "pickup" and polled["visit_time"] == "2026-12-22 15:30"
    stored = tmp_store.get_order(data["order_id"])
    assert stored["order_type"] == "pickup" and stored["visit_time"] == "2026-12-22 15:30"


def test_pickup_order_accepts_combined_visit_time_and_korean_type_alias(client, tmp_store, stub_dk):
    resp = _create(client, order_type="포장·방문예약", address="", visit_time="2026-12-22 16:00")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["order_type"] == "pickup" and order["visit_time"] == "2026-12-22 16:00"


def test_delivery_order_defaults_to_delivery_with_empty_visit_time(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["order_type"] == "delivery"
    assert order["visit_time"] == ""
    assert order["status_label"] == "접수 대기"


@pytest.mark.parametrize("overrides, message_part", [
    ({}, "방문 날짜와 시간"),
    ({"visit_date": "2026-12-22"}, "방문 시간"),
    ({"visit_time": "15:30"}, "방문 날짜"),
    ({"visit_time": "오늘 오후"}, "방문 시간"),
    ({"visit_time": "2026-02-30 10:00"}, "방문 날짜"),
    ({"visit_time": "2026-12-27 15:30"}, "일요일"),  # 일요일 정기휴무
    ({"visit_time": "2026-12-22 23:00"}, "영업시간"),
    ({"visit_time": "2026-12-22 07:30"}, "영업시간"),
    ({"visit_date": "2026-12-22", "visit_time": "2026-12-23 15:30"}, "맞지 않습니다"),
])
def test_pickup_order_requires_valid_visit_date_and_time(client, tmp_store, stub_dk, overrides, message_part):
    payload = {"order_type": "pickup", "address": ""}
    payload.update(overrides)
    resp = _create(client, **payload)
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False and data["code"] == "invalid_visit_time"
    assert message_part in data["error"]
    assert tmp_store.list_orders() == []


def test_order_rejects_unknown_order_type(client, tmp_store, stub_dk):
    resp = _create(client, order_type="drone")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_order_type"
    assert tmp_store.list_orders() == []


def test_pickup_order_ignores_delivery_coords_and_keeps_fee_zero(client, tmp_store, stub_dk):
    # 좌표를 함께 보내도 포장·방문예약은 배달비 계산을 하지 않고 0동으로 저장한다.
    resp = _create(
        client,
        order_type="pickup",
        address="",
        visit_time="2026-12-22 15:30",
        delivery_lat=10.7725,
        delivery_lng=106.6980,
    )
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["delivery_fee_vnd"] == 0 and order["total_vnd"] == 120000
    assert order["delivery_lat"] is None and order["delivery_lng"] is None
    assert order["delivery_fee_reason"] == ""


def test_pickup_order_status_flow_uses_ready_for_pickup(client, tmp_store, stub_dk):
    login = client.post("/api/admin/login", json={"password": "woori7537"})
    assert login.status_code == 200
    created = _create(client, order_type="pickup", address="", visit_date="2026-12-22", visit_time="15:30").json()
    order_id, token = created["order_id"], created["order_token"]

    r1 = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r1.status_code == 200 and r1.json()["order"]["status"] == "preparing"

    # 포장·방문예약 주문은 배달 출발(delivering)로 보낼 수 없다.
    blocked = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"})
    assert blocked.status_code == 409 and blocked.json()["code"] == "invalid_transition"

    # [📦 포장 완료] → ready_for_pickup
    r2 = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "포장 완료"})
    assert r2.status_code == 200, r2.text
    d2 = r2.json()["order"]
    assert d2["status"] == "ready_for_pickup"
    assert "포장 완료" in d2["status_label"] and "픽업 대기" in d2["status_label"]

    # 고객 폴링에도 📦 포장 완료(픽업 대기)가 보인다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "ready_for_pickup" and "픽업 대기" in polled["status_label"]

    # 카운트·필터에도 ready_for_pickup 이 잡힌다
    listed = client.get("/api/admin/orders", params={"status": "ready_for_pickup"}).json()
    assert [o["order_id"] for o in listed["orders"]] == [order_id]
    assert listed["counts"]["ready_for_pickup"] == 1
    card = listed["orders"][0]
    assert card["order_type"] == "pickup" and card["visit_time"] == "2026-12-22 15:30"

    # ✅ 수령 완료 → completed (pickup 은 '수령 완료' 라벨)
    r3 = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "수령 완료"})
    assert r3.status_code == 200, r3.text
    d3 = r3.json()["order"]
    assert d3["status"] == "completed" and d3["status_label"] == "수령 완료"
    assert [h["status"] for h in d3["history"]] == ["pending", "preparing", "ready_for_pickup", "completed"]
    assert [h["label"] for h in d3["history"]] == [
        "접수 대기", "준비 중", "📦 포장 완료 (픽업 대기)", "수령 완료"
    ]


def test_pickup_order_can_be_cancelled_from_ready_for_pickup(tmp_store):
    validated = orders_mod.validate_order_payload(
        order_payload(order_type="pickup", address="", visit_time="2026-12-22 15:30")
    )
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]
    assert order["order_type"] == "pickup" and order["visit_time"] == "2026-12-22 15:30"
    tmp_store.update_status(oid, "preparing")
    tmp_store.update_status(oid, "ready_for_pickup")
    cancelled, changed = tmp_store.update_status(oid, "cancelled")
    assert changed is True and cancelled["status"] == "cancelled"
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_status(oid, "completed")
    assert exc.value.status_code == 409


def test_delivery_order_cannot_use_ready_for_pickup(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    tmp_store.update_status(order["order_id"], "preparing")
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_status(order["order_id"], "ready_for_pickup")
    assert exc.value.status_code == 409 and exc.value.code == "invalid_transition"


def test_pickup_order_telegram_message_includes_visit_time(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    sent: list[str] = []
    monkeypatch.setattr(server, "send_telegram", lambda text: sent.append(text) or True)
    resp = _create(client, order_type="pickup", address="", visit_date="2026-12-22", visit_time="15:30")
    assert resp.status_code == 201, resp.text
    assert len(sent) == 1
    message = sent[0]
    assert "포장·방문예약" in message
    assert "방문 예정: 2026-12-22 15:30" in message
    assert "배달비: 0동 (포장·방문예약)" in message
    assert "120,000동" in message


def test_order_migration_adds_order_type_and_visit_time_columns_to_existing_db(tmp_path):
    db_path = str(tmp_path / "old_orders.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method, note,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261220-001', 'tok', '기존손님', '0901234567', '푸미흥 주소', 'bank_transfer', '',
                '[]', 150000, 150000, 'pending', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db_path)
    try:
        old = store.get_order("WR-20261220-001")
        assert old is not None
        assert old["order_type"] == "delivery" and old["visit_time"] == ""
        validated = orders_mod.validate_order_payload(
            order_payload(order_type="pickup", address="", visit_time="2026-12-22 15:30")
        )
        created, _ = store.create_order(validated, 0)
        assert created["order_type"] == "pickup" and created["visit_time"] == "2026-12-22 15:30"
    finally:
        store.close()
