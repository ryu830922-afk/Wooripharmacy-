# -*- coding: utf-8 -*-
"""📦 장바구니 수령 방법(직접 받을게요 / 맡겨주세요 + 방·호실) · 계좌이체 전용 검증."""

from __future__ import annotations

import sqlite3

import pytest

import orders as orders_mod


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
            {"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "qty": 1},
        ],
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    return client.post("/api/orders", json=order_payload(**overrides))


# ---------------------------------------------------------------------------
# 백엔드 — 수령 방법 + 방·호실 저장/검증
# ---------------------------------------------------------------------------

def test_delivery_direct_handoff_is_saved_and_memo_prefixed(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="direct")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "direct"
    assert order["handoff_type_label"] == "직접 받을게요"
    assert order["room_number"] == ""
    assert order["note"] == "[수령: 직접 받을게요]\n같은 약으로 부탁드려요"
    stored = tmp_store.get_order(order["order_id"])
    assert stored["handoff_type"] == "direct" and stored["room_number"] == ""


def test_delivery_leave_at_door_without_room_is_blocked_400(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="leave_at_door")
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "room_number_required"
    assert "방·호실" in data["error"]
    assert tmp_store.list_orders() == []


def test_delivery_leave_at_door_with_blank_room_is_blocked_400(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="leave_at_door", room_number="   ")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "room_number_required"
    assert tmp_store.list_orders() == []


def test_delivery_leave_at_door_with_bank_transfer_and_room_is_saved(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="leave_at_door", room_number="I동 502호")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "leave_at_door"
    assert order["handoff_type_label"] == "맡겨주세요"
    assert order["room_number"] == "I동 502호"
    assert order["payment_method"] == "bank_transfer"
    assert order["note"] == "[수령: 맡겨주세요 / 방·호실: I동 502호]\n같은 약으로 부탁드려요"
    # 고객 폴링과 사장님 주문 목록에도 그대로 내려온다
    token = resp.json()["order_token"]
    polled = client.get(f"/api/orders/{order['order_id']}", params={"token": token}).json()["order"]
    assert polled["handoff_type"] == "leave_at_door" and polled["room_number"] == "I동 502호"
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    listed = client.get("/api/admin/orders").json()["orders"][0]
    assert listed["handoff_type"] == "leave_at_door" and listed["room_number"] == "I동 502호"
    # 텔레그램 알림에 쓰는 주문 요약에도 반영된다
    import notifications
    msg = notifications.new_order_message(order)
    assert "[수령: 맡겨주세요 / 방·호실: I동 502호]" in msg


def test_delivery_cash_with_leave_at_door_is_blocked_400(client, tmp_store, stub_dk):
    resp = _create(client, payment_method="cash", handoff_type="leave_at_door", room_number="I동 502호")
    assert resp.status_code == 400, resp.text
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "handoff_payment_required"
    assert data["error"] == "맡겨주세요는 계좌이체 주문에서만 선택할 수 있습니다."
    assert tmp_store.list_orders() == []


def test_delivery_pay_on_delivery_with_leave_at_door_is_blocked_400(client, tmp_store, stub_dk):
    resp = _create(client, payment_method="pay_on_delivery", handoff_type="leave_at_door", room_number="I동 502호")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "handoff_payment_required"


def test_delivery_cash_without_room_and_leave_is_still_blocked_400(client, tmp_store, stub_dk):
    resp = _create(client, payment_method="cash", handoff_type="leave_at_door")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "handoff_payment_required"
    assert tmp_store.list_orders() == []


def test_delivery_cash_with_direct_handoff_is_accepted(client, tmp_store, stub_dk):
    resp = _create(client, payment_method="cash", handoff_type="direct")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "direct"
    assert order["note"] == "[수령: 직접 받을게요]\n같은 약으로 부탁드려요"


def test_delivery_handoff_korean_aliases_are_accepted(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="맡겨주세요", room_number="101동 1204호")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "leave_at_door" and order["room_number"] == "101동 1204호"
    resp2 = _create(client, handoff_type="직접 받을게요")
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["order"]["handoff_type"] == "direct"


def test_delivery_direct_ignores_room_number(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="direct", room_number="I동 502호")
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "direct" and order["room_number"] == ""
    assert "방·호실" not in order["note"]


def test_delivery_unknown_handoff_type_is_rejected_400(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="teleport")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_handoff_type"
    assert tmp_store.list_orders() == []


def test_delivery_room_number_too_long_is_rejected_400(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="leave_at_door", room_number="가" * 101)
    assert resp.status_code == 400, resp.text
    assert "방·호실" in resp.json()["error"]


def test_legacy_order_without_handoff_type_keeps_note_unchanged(client, tmp_store, stub_dk):
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "" and order["room_number"] == ""
    assert order["note"] == "같은 약으로 부탁드려요"


def test_handoff_note_is_not_duplicated_if_already_present(client, tmp_store, stub_dk):
    prefixed = "[수령: 직접 받을게요]\n같은 약으로 부탁드려요"
    resp = _create(client, handoff_type="direct", note=prefixed)
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["note"] == prefixed

    prefixed2 = "[수령: 맡겨주세요 / 방·호실: I동 502호]\n문 앞에 놔주세요"
    resp2 = _create(client, handoff_type="leave_at_door", room_number="I동 502호", note=prefixed2)
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["order"]["note"] == prefixed2


def test_handoff_with_empty_note_is_only_the_handoff_line(client, tmp_store, stub_dk):
    resp = _create(client, handoff_type="leave_at_door", room_number="101동 1204호", note="")
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["note"] == "[수령: 맡겨주세요 / 방·호실: 101동 1204호]"


def test_pickup_hides_and_skips_handoff_validation(client, tmp_store, stub_dk):
    # 포장·방문예약은 수령 방법·방·호실·계좌이체 조건을 모두 적용하지 않는다.
    resp = _create(
        client,
        order_type="pickup",
        address="",
        visit_time="2026-12-22 15:30",
        payment_method="cash",
        handoff_type="leave_at_door",
        room_number="",
    )
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["order_type"] == "pickup"
    assert order["handoff_type"] == "" and order["room_number"] == ""
    assert order["note"] == "같은 약으로 부탁드려요"


def test_pickup_ignores_any_room_number_and_note_prefix(client, tmp_store, stub_dk):
    resp = _create(
        client,
        order_type="pickup",
        address="",
        visit_time="2026-12-22 15:30",
        handoff_type="leave_at_door",
        room_number="I동 502호",
    )
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["handoff_type"] == "" and order["room_number"] == ""
    assert order["note"] == "같은 약으로 부탁드려요"


def test_order_migration_adds_handoff_columns_to_existing_db(tmp_path):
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
        assert old["handoff_type"] == "" and old["room_number"] == ""
        validated = orders_mod.validate_order_payload(
            order_payload(handoff_type="leave_at_door", room_number="I동 502호")
        )
        created, _ = store.create_order(validated, 0)
        assert created["handoff_type"] == "leave_at_door" and created["room_number"] == "I동 502호"
        assert created["note"].startswith("[수령: 맡겨주세요 / 방·호실: I동 502호]")
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 프런트 — /chat 장바구니 수령 방법 UI · /admin 카드·Zalo 공유
# ---------------------------------------------------------------------------

def test_chat_page_has_handoff_buttons_room_field_and_payment_gate(client):
    html = client.get("/chat").text
    assert 'id="handoffField"' in html
    assert 'id="fHandoffType" name="handoff_type" type="hidden" value="direct"' in html
    assert 'id="handoffDirect"' in html and 'data-handoff="direct"' in html and "직접 받을게요" in html
    assert 'id="handoffLeave"' in html and 'data-handoff="leave_at_door"' in html and "맡겨주세요" in html
    assert 'id="roomNumberWrap"' in html and 'id="fRoomNumber" name="room_number"' in html
    assert "예: 101동 1204호 / I동 502호" in html
    assert 'id="handoffNote"' in html and "계좌이체 선택 시 [맡겨주세요]를 이용할 수 있어요." in html
    assert 'for="fNote">추가 요청 메모 (선택)' in html
    # 계좌이체일 때만 [맡겨주세요] 활성화 · 현금이면 비활성 + [직접 받을게요]로 되돌림
    assert "function currentHandoffType()" in html
    assert "function isBankTransferPayment()" in html
    assert "function setHandoffType(value)" in html
    assert "if (leaveBtn) leaveBtn.disabled = !canLeave;" in html
    assert 'const selected = (value === "leave_at_door" && canLeave) ? "leave_at_door" : "direct";' in html
    assert "setHandoffType(currentHandoffType());" in html
    assert "if (btn.disabled) return;" in html
    assert '.type-btn:disabled' in html
    # 포장·방문예약에서는 수령 방법 영역 숨김
    assert '$("handoffField").classList.toggle("hidden", selected === "pickup");' in html
    # 제출 검증 — 방·호실 필수 · 계좌이체 조건 · 포커스 이동
    submit_start = html.index("async function submitOrder()")
    submit = html[submit_start:html.index("// ---- order tracker ----", submit_start)]
    assert "const handoffType = pickup ? \"\" : currentHandoffType();" in submit
    assert "if (!pickup && handoffType === \"leave_at_door\") {" in submit
    assert 'if (payment !== "bank_transfer") {' in submit
    assert "맡겨주세요는 계좌이체 주문에서만 선택할 수 있습니다." in submit
    assert "방·호실을 꼭 입력해 주세요." in submit
    assert '$("fRoomNumber").focus();' in submit
    assert "payload.handoff_type = handoffType;" in submit
    assert 'payload.room_number = handoffType === "leave_at_door" ? roomNumber : "";' in submit
    # 주문 완료 후 방·호실 비우고 직접 받을게요로 초기화
    assert '$("fRoomNumber").value = "";' in submit
    assert 'setHandoffType("direct");' in submit


def test_admin_page_shows_handoff_in_order_card_and_zalo_share(client):
    html = client.get("/admin").text
    assert "function handoffLabel(order)" in html
    assert "function stripHandoffNotePrefix(note)" in html
    assert 'return "맡겨주세요 (방·호실: " + (order.room_number || "-") + ")";' in html
    assert 'if (order.handoff_type === "direct") return "직접 받을게요";' in html
    assert "handoff-box" in html and ".handoff-box.leave" in html
    assert '? "📦 수령 방법: " : "🏠 수령 방법: "' in html
    share_start = html.index("function buildOrderShareText(order)")
    share = html[share_start:html.index("async function copyTextToClipboard(text)", share_start)]
    assert "const hLabel = handoffLabel(order);" in share
    assert 'if (hLabel) lines.push((order.handoff_type === "leave_at_door" ? "📦 수령 방법: " : "🏠 수령 방법: ") + hLabel);' in share
    assert "const noteBody = stripHandoffNotePrefix(order.note);" in share
    assert 'lines.push("📝 요청사항: " + noteBody);' in share
    card_start = html.index("function buildOrderCard(order)")
    card = html[card_start:]
    assert "const handoffText = handoffLabel(order);" in card
    assert "handoff-box" in card
    assert "const noteBody = stripHandoffNotePrefix(order.note);" in card
