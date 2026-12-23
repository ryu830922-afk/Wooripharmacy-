# -*- coding: utf-8 -*-
"""➕ 주문 후 10분 이내 '약 추가' — POST /api/orders/{order_id}/add-items · OrderStore.add_items."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import delivery_fee
import orders as orders_mod

VN_TZ = timezone(timedelta(hours=7))

# 기본 무료구역 안(타오디엔·도심·7군·나베) / 구역 밖 좌표
THAO_DIEN = (10.8030, 106.7350)
OUT_OF_ZONE = (10.9000, 106.8000)


def _payload(subtotal: int, **overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "Thao Dien, Quận 2",
        "payment_method": "bank_transfer",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": subtotal, "qty": 1}],
    }
    payload.update(overrides)
    return payload


def _add_payload(subtotal: int = 50000, **overrides):
    item = {"id": "102", "name": "추가약", "price_vnd": subtotal, "qty": 1}
    payload = {"items": [item]}
    payload.update(overrides)
    return payload


def _create_delivery(client, subtotal: int, lat: float, lng: float, **overrides):
    payload = _payload(subtotal, delivery_lat=lat, delivery_lng=lng, **overrides)
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _expected_fee(order: dict, subtotal: int) -> int:
    calc = delivery_fee.calculate_delivery_fee(
        order["delivery_lat"],
        order["delivery_lng"],
        subtotal,
        delivery_fee.default_zones(),
        distance_km=order["delivery_distance_km"],
        distance_source="road",
    )
    return int(calc["delivery_fee_vnd"])


def _backdate_created_at(store, order_id: str, minutes_ago: int) -> None:
    old = (datetime.now(VN_TZ) - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute("UPDATE orders SET created_at = ? WHERE order_id = ?", (old, order_id))
        conn.commit()
    finally:
        conn.close()


def test_add_items_450k_plus_50k_in_free_zone_becomes_500k_free_delivery(client, tmp_store, stub_dk):
    """450,000동(배달비 있음) + 50,000동 = 500,000동 → 무료배달 구역이라 배달비 0동·총액 500,000동(약값만)."""
    created = _create_delivery(client, 450000, *THAO_DIEN)
    order = created["order"]
    oid, token = created["order_id"], created["order_token"]
    assert order["subtotal_vnd"] == 450000
    # 무료구역 500,000동 미만 → 거리 배달비가 붙어 있다
    prev_fee = order["delivery_fee_vnd"]
    assert prev_fee > 0
    assert prev_fee == _expected_fee(order, 450000)

    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    bd = data["breakdown"]
    assert bd["previous_subtotal"] == 450000
    assert bd["added_subtotal"] == 50000
    assert bd["combined_subtotal"] == 500000
    assert bd["previous_delivery_fee"] == prev_fee
    assert bd["delivery_fee"] == 0
    assert bd["free_delivery_applied"] is True
    assert bd["total"] == 500000
    assert "무료" in bd["delivery_fee_note"]
    assert bd["remaining_add_seconds"] > 0

    updated = data["order"]
    assert updated["subtotal_vnd"] == 500000
    assert updated["delivery_fee_vnd"] == 0
    assert updated["total_vnd"] == 500000
    assert [it["name"] for it in updated["items"]] == ["타이레놀 500mg", "추가약"]
    assert updated["items"][1].get("added") is True
    assert "50,000동" in updated["added_note"]
    assert any("약 추가 (+50,000동)" in (h.get("label") or "") for h in updated["history"])

    # 고객 폴링·관리자 주문 목록에도 반영된다
    polled = client.get(f"/api/orders/{oid}", params={"token": token}).json()["order"]
    assert polled["subtotal_vnd"] == 500000 and polled["delivery_fee_vnd"] == 0 and polled["total_vnd"] == 500000
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    listed = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}
    card = listed[oid]
    assert card["added_note"] == updated["added_note"]
    assert card["total_vnd"] == 500000


def test_add_items_400k_plus_50k_keeps_delivery_fee_under_free_threshold(client, tmp_store, stub_dk):
    """400,000동 + 50,000동 = 450,000동 (무료배달 기준 50만동 미달) → 배달비는 그대로 유지된다."""
    created = _create_delivery(client, 400000, *THAO_DIEN)
    order = created["order"]
    oid, token = created["order_id"], created["order_token"]
    prev_fee = order["delivery_fee_vnd"]
    assert prev_fee > 0

    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 200, resp.text
    bd = resp.json()["breakdown"]
    expected = _expected_fee(order, 450000)
    assert bd["combined_subtotal"] == 450000
    assert expected > 0
    assert bd["delivery_fee"] == expected
    assert bd["delivery_fee"] > 0
    assert bd["free_delivery_applied"] is False
    assert bd["total"] == 450000 + expected
    assert resp.json()["order"]["total_vnd"] == 450000 + expected


def test_add_items_outside_free_zone_at_500k_still_charged(client, tmp_store, stub_dk):
    """무료배달 제외 지역은 50만동 이상이어도 기존 정책대로 거리 배달비를 받는다."""
    created = _create_delivery(client, 450000, *OUT_OF_ZONE)
    order = created["order"]
    oid, token = created["order_id"], created["order_token"]
    assert order["delivery_fee_vnd"] > 0

    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 200, resp.text
    bd = resp.json()["breakdown"]
    expected = _expected_fee(order, 500000)
    assert bd["combined_subtotal"] == 500000
    assert expected > 0
    assert bd["delivery_fee"] == expected
    assert bd["free_delivery_applied"] is False
    assert bd["total"] == 500000 + expected


def test_add_items_pickup_order_stays_zero_delivery_fee(client, tmp_store, stub_dk):
    created = client.post(
        "/api/orders",
        json=_payload(450000, order_type="pickup", address="", visit_date="2026-12-22", visit_time="15:30"),
    )
    assert created.status_code == 201, created.text
    data = created.json()
    oid, token = data["order_id"], data["order_token"]
    assert data["order"]["delivery_fee_vnd"] == 0

    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 200, resp.text
    bd = resp.json()["breakdown"]
    assert bd["combined_subtotal"] == 500000
    assert bd["delivery_fee"] == 0
    assert bd["free_delivery_applied"] is False
    assert bd["total"] == 500000
    assert "포장" in bd["delivery_fee_note"]
    assert resp.json()["order"]["order_type"] == "pickup"


def test_add_items_rejected_after_10_minutes(client, tmp_store, stub_dk):
    created = _create_delivery(client, 450000, *THAO_DIEN)
    oid, token = created["order_id"], created["order_token"]
    prev_fee = created["order"]["delivery_fee_vnd"]

    _backdate_created_at(tmp_store, oid, 11)
    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 409, resp.text
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "add_window_expired"
    assert data["error"] == "주문 후 10분이 지나 약 추가가 마감되었습니다."

    # 주문은 바뀌지 않았다
    order = tmp_store.get_order(oid, token=token)
    assert order["subtotal_vnd"] == 450000
    assert order["delivery_fee_vnd"] == prev_fee
    assert len(order["items"]) == 1
    assert order["added_note"] == ""


def test_add_items_window_boundary_10_minutes(monkeypatch):
    created_at = "2026-12-23T13:00:00+07:00"
    assert orders_mod.add_items_window_remaining_seconds(created_at, datetime(2026, 12, 23, 13, 0, 0, tzinfo=VN_TZ)) == 600
    assert orders_mod.add_items_window_remaining_seconds(created_at, datetime(2026, 12, 23, 13, 9, 59, tzinfo=VN_TZ)) == 1
    assert orders_mod.add_items_window_remaining_seconds(created_at, datetime(2026, 12, 23, 13, 10, 1, tzinfo=VN_TZ)) == 0
    assert orders_mod.add_items_window_remaining_seconds(created_at, datetime(2026, 12, 23, 13, 30, 0, tzinfo=VN_TZ)) == 0
    assert orders_mod.add_items_window_remaining_seconds("", None) is None


def test_add_items_store_enforces_window_with_now(tmp_store):
    validated = orders_mod.validate_order_payload(_payload(450000))
    order, token = tmp_store.create_order(
        validated, 0, now=datetime(2026, 12, 23, 13, 0, 0, tzinfo=VN_TZ)
    )
    add = orders_mod.validate_add_items_payload(_add_payload(50000))
    # 정확히 10분(600초)까지는 허용
    updated, bd = tmp_store.add_items(
        order["order_id"], token, add["items"], now=datetime(2026, 12, 23, 13, 10, 0, tzinfo=VN_TZ)
    )
    assert updated["subtotal_vnd"] == 500000 and bd["remaining_add_seconds"] == 0

    # 1초라도 넘으면 거부
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.add_items(
            order["order_id"], token, add["items"], now=datetime(2026, 12, 23, 13, 10, 1, tzinfo=VN_TZ)
        )
    assert exc.value.code == "add_window_expired" and exc.value.status_code == 409
    assert exc.value.message == "주문 후 10분이 지나 약 추가가 마감되었습니다."


def test_add_items_requires_matching_order_token(client, tmp_store, stub_dk):
    created = _create_delivery(client, 450000, *THAO_DIEN)
    oid, token = created["order_id"], created["order_token"]

    for bad in ("wrong-token", ""):
        resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=bad))
        assert resp.status_code == 404, resp.text
        assert resp.json()["code"] == "not_found"
    missing = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000))
    assert missing.status_code == 404
    unknown = client.post("/api/orders/WR-20990101-999/add-items", json=_add_payload(50000, token=token))
    assert unknown.status_code == 404

    order = tmp_store.get_order(oid, token=token)
    assert order["subtotal_vnd"] == 450000 and len(order["items"]) == 1


def test_add_items_rejected_for_completed_cancelled_delivering(client, tmp_store, stub_dk):
    oid, token = _order(client)
    tmp_store.update_status(oid, "preparing")
    tmp_store.update_status(oid, "delivering")
    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "invalid_status_transition"
    tmp_store.update_status(oid, "completed")
    resp = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(50000, token=token))
    assert resp.status_code == 409
    assert tmp_store.get_order(oid, token=token)["subtotal_vnd"] == 450000

    oid2, token2 = _order(client)
    tmp_store.update_status(oid2, "cancelled")
    resp2 = client.post(f"/api/orders/{oid2}/add-items", json=_add_payload(50000, token=token2))
    assert resp2.status_code == 409
    assert tmp_store.get_order(oid2, token=token2)["subtotal_vnd"] == 450000


def _order(client):
    created = _create_delivery(client, 450000, *THAO_DIEN)
    return created["order_id"], created["order_token"]


@pytest.mark.parametrize(
    "payload, status, code",
    [
        ({"items": []}, 400, "empty_items"),
        ({"items": [{"id": "102", "name": "추가약", "price_vnd": 50000, "qty": 1, "unit_price_vnd": 40000}]}, 400, "invalid_unit_price"),
        ({"items": [{"id": "102", "name": "추가약", "price_vnd": -1, "qty": 1}]}, 400, "invalid"),
        ({"items": [{"id": "102", "name": "", "price_vnd": 50000, "qty": 1}]}, 400, "invalid"),
    ],
)
def test_add_items_validates_items(client, tmp_store, stub_dk, payload, status, code):
    oid, token = _order(client)
    body = {"token": token, **payload}
    resp = client.post(f"/api/orders/{oid}/add-items", json=body)
    assert resp.status_code == status, resp.text
    assert resp.json()["code"] == code
    assert tmp_store.get_order(oid, token=token)["subtotal_vnd"] == 450000


def test_add_items_twice_accumulates_note_and_subtotal(client, tmp_store, stub_dk):
    oid, token = _order(client)
    r1 = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(25000, token=token))
    assert r1.status_code == 200, r1.text
    r2 = client.post(f"/api/orders/{oid}/add-items", json=_add_payload(25000, token=token))
    assert r2.status_code == 200, r2.text
    updated = r2.json()["order"]
    assert updated["subtotal_vnd"] == 500000
    assert updated["delivery_fee_vnd"] == 0
    assert updated["total_vnd"] == 500000
    assert len(updated["items"]) == 3
    assert updated["added_note"].count("+25,000동") == 2
    labels = [h.get("label") or "" for h in updated["history"]]
    assert labels.count("약 추가 (+25,000동)") == 2
