# -*- coding: utf-8 -*-
"""🔁 재주문 손님 이전 주문내역 — 같은 이름+전화번호 매칭 · 관리자 전용 /previous API · /admin UI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import orders as orders_mod

VN_TZ = timezone(timedelta(hours=7))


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


def _admin_orders(client):
    resp = client.get("/api/admin/orders")
    assert resp.status_code == 200, resp.text
    return resp.json()["orders"]


def _count_by_id(client):
    return {o["order_id"]: o["previous_order_count"] for o in _admin_orders(client)}


# ---------------------------------------------------------------------------
# 1. 이름 정규화 — 앞뒤 공백 제거 + 연속 공백 1칸 + 소문자(casefold)
# ---------------------------------------------------------------------------

def test_normalize_name_trims_collapses_spaces_and_casefolds():
    assert orders_mod.normalize_name("  Kim  MinSu ") == "kim minsu"
    assert orders_mod.normalize_name("KIM\tMINSU") == "kim minsu"
    assert orders_mod.normalize_name("홍  길동") == "홍 길동"
    assert orders_mod.normalize_name("  홍길동  ") == "홍길동"
    assert orders_mod.normalize_name("") == ""
    assert orders_mod.normalize_name(None) == ""
    assert orders_mod.normalize_name("   ") == ""


# ---------------------------------------------------------------------------
# 2. first order 0 · 같은 이름+전화번호 재주문 1, 2 · 변형(공백/대소문자/하이픈/+84) 포함
# ---------------------------------------------------------------------------

def test_previous_order_count_and_previous_list_match_same_name_and_phone(client, tmp_store, stub_dk):
    first = _create(client, customer_name="홍길동", phone="090 123 4567")
    other_phone = _create(client, customer_name="홍길동", phone="090 999 8888")
    other_name = _create(client, customer_name="김철수", phone="090 123 4567")

    _admin_login(client)

    # 첫 주문은 이전 주문이 없다 — 같은 번호라도 다른 이름, 같은 이름이라도 다른 번호는 0건
    counts = _count_by_id(client)
    assert counts[first["order_id"]] == 0
    assert counts[other_phone["order_id"]] == 0
    assert counts[other_name["order_id"]] == 0

    # 2번째 주문 — 이름 앞뒤 공백 + +84 변형 전화번호 → 이전 주문 1건
    second = _create(client, customer_name="  홍길동  ", phone="+84 90 123 4567")
    # 3번째 주문 — 하이픈 변형 전화번호, 이름 중간 공백 2칸 → 이전 주문 2건
    third = _create(client, customer_name="홍길동", phone="090-123-4567")

    counts = _count_by_id(client)
    assert counts[first["order_id"]] == 0
    assert counts[second["order_id"]] == 1
    assert counts[third["order_id"]] == 2
    # 다른 손님들은 여전히 0건
    assert counts[other_phone["order_id"]] == 0
    assert counts[other_name["order_id"]] == 0

    # /previous — 3번째 주문 기준: 이전 주문은 최신순 바로 직전 1건(2번째)만 반환, 자기 자신·다른 손님·더 예전(1번째) 제외
    resp = client.get(f"/api/admin/orders/{third['order_id']}/previous")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["order_id"] == third["order_id"]
    assert data["count"] == 1
    assert data["total_count"] == 2
    prev = data["previous_orders"]
    assert [p["order_id"] for p in prev] == [second["order_id"]]
    assert third["order_id"] not in [p["order_id"] for p in prev]
    assert first["order_id"] not in [p["order_id"] for p in prev]
    assert other_phone["order_id"] not in [p["order_id"] for p in prev]
    assert other_name["order_id"] not in [p["order_id"] for p in prev]

    # 반환 필드 — 시간·주문번호·상태·품목(수량·옵션)·결제수단·총액
    p0 = prev[0]
    for field in (
        "order_id", "created_at", "status", "items", "subtotal", "delivery_fee",
        "total", "payment_method", "fulfillment_type", "address",
    ):
        assert field in p0, field
    assert p0["status"] == "pending"
    assert p0["fulfillment_type"] == "delivery"
    assert p0["payment_method"] == "bank_transfer"
    assert p0["items"][0]["name"] == "타이레놀 500mg"
    assert p0["items"][0]["qty"] == 7
    assert p0["subtotal"] == p0["total"] - p0["delivery_fee"]

    # 2번째 주문 기준 — 이전 주문은 1번째 1건뿐 (3번째 주문은 나중에 접수된 주문이라 제외)
    resp2 = client.get(f"/api/admin/orders/{second['order_id']}/previous")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["count"] == 1
    assert data2["total_count"] == 1
    assert [p["order_id"] for p in data2["previous_orders"]] == [first["order_id"]]

    # 1번째 주문(더 예전 주문)은 /previous 엔 안 나와도 DB·🔍 주문 내역 검색에는 그대로 남아 있다
    search = client.get("/api/admin/orders/search", params={"q": "090 123 4567"})
    assert search.status_code == 200
    search_ids = [o["order_id"] for o in search.json()["orders"]]
    for oid in (first["order_id"], second["order_id"], third["order_id"]):
        assert oid in search_ids, oid

    # 첫 주문 기준 — 이전 주문 0건
    resp_first = client.get(f"/api/admin/orders/{first['order_id']}/previous")
    assert resp_first.status_code == 200
    assert resp_first.json()["count"] == 0
    assert resp_first.json()["total_count"] == 0
    assert resp_first.json()["previous_orders"] == []


def test_previous_orders_match_english_name_case_and_double_space_variant(client, tmp_store, stub_dk):
    first = _create(client, customer_name="Kim MinSu", phone="090 555 1111")
    _admin_login(client)
    second = _create(client, customer_name="  kim   minsu ", phone="+84-90-555-1111")
    counts = _count_by_id(client)
    assert counts[first["order_id"]] == 0
    assert counts[second["order_id"]] == 1
    resp = client.get(f"/api/admin/orders/{second['order_id']}/previous")
    assert resp.status_code == 200
    assert [p["order_id"] for p in resp.json()["previous_orders"]] == [first["order_id"]]


# ---------------------------------------------------------------------------
# 3. 이름 또는 전화번호 하나라도 다르면 0건 · /previous 결과에서도 제외
# ---------------------------------------------------------------------------

def test_previous_orders_exclude_same_phone_different_name_or_same_name_different_phone(client, tmp_store, stub_dk):
    # 같은 번호 + 다른 이름
    base_phone = "090 777 6666"
    _create(client, customer_name="이영희", phone=base_phone)
    diff_name = _create(client, customer_name="박민수", phone=base_phone)

    # 같은 이름 + 다른 번호
    _create(client, customer_name="최지우", phone="090 111 2222")
    diff_phone = _create(client, customer_name="최지우", phone="090 333 4444")

    _admin_login(client)
    counts = _count_by_id(client)
    assert counts[diff_name["order_id"]] == 0
    assert counts[diff_phone["order_id"]] == 0

    r1 = client.get(f"/api/admin/orders/{diff_name['order_id']}/previous")
    assert r1.status_code == 200
    assert r1.json()["count"] == 0 and r1.json()["previous_orders"] == []

    r2 = client.get(f"/api/admin/orders/{diff_phone['order_id']}/previous")
    assert r2.status_code == 200
    assert r2.json()["count"] == 0 and r2.json()["previous_orders"] == []


# ---------------------------------------------------------------------------
# 4. 관리자 전용 — 무인증 401 · 없는 주문 404
# ---------------------------------------------------------------------------

def test_admin_previous_orders_requires_auth_and_404_for_unknown(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]

    # 로그인 전(무인증) → 401
    unauth = client.get(f"/api/admin/orders/{order_id}/previous")
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "unauthorized"

    # 관리자 목록 API 도 무인증 401
    assert client.get("/api/admin/orders").status_code == 401

    _admin_login(client)
    # 없는 주문 → 404
    missing = client.get("/api/admin/orders/WR-20000101-999/previous")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"


# ---------------------------------------------------------------------------
# 5. /admin HTML — 배지·모달·버튼·API 연동
# ---------------------------------------------------------------------------

def test_admin_html_has_previous_orders_badge_and_modal(client):
    html = client.get("/admin").text
    # 버튼 문구 — 건수 없이 깔끔하게 '이전 주문내역이 있습니다'
    assert 'el("button", "prev-orders-btn", "🔁 이전 주문내역이 있습니다")' in html
    assert 'id="previousOrdersModal"' in html
    assert "previousOrdersModal" in html and "previousOrdersList" in html
    assert "prev-orders-btn" in html
    assert "previous_order_count" in html
    assert "/previous" in html
    assert "openPreviousOrders" in html and "closePreviousOrders" in html
    assert "renderPreviousOrders" in html
    assert "이전 주문내역" in html
    # 모달에는 바로 직전 1건만 표시 + 더 예전 주문은 검색 안내 한 줄
    assert "바로 직전 주문 1건만 표시돼요. 더 예전 주문은 🔍 주문 내역 검색에서 볼 수 있어요." in html
    assert "rows.slice(0, 1).forEach((prev) => list.appendChild(buildHistoryOrderCard(prev, false)));" in html
    assert "total_count" in html
    # 첫 주문(0건)에는 배지를 그리지 않는다 — 0보다 클 때만 버튼을 붙인다
    assert "if (prevCount > 0)" in html
    # 🔍 주문 내역 검색 버튼 · 모달
    assert 'id="orderSearchBtn"' in html and "🔍 주문 내역 검색" in html
    assert 'id="orderSearchModal"' in html and "orderSearchInput" in html
    assert "/api/admin/orders/search" in html
    assert "openOrderSearch" in html and "submitOrderSearch" in html


# ---------------------------------------------------------------------------
# 6. 🔍 주문 내역 검색 API — 이름/전화번호/숫자 일부 · 모든 상태 · 무인증 401 · 빈 검색어
# ---------------------------------------------------------------------------

def test_admin_orders_search_requires_auth(client, tmp_store, stub_dk):
    _create(client)
    resp = client.get("/api/admin/orders/search", params={"q": "홍길동"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"


def test_admin_orders_search_by_name_phone_and_digits_all_statuses(client, tmp_store, stub_dk):
    # 같은 이름·전화번호 2건 (2번째는 취소 상태로 만든다)
    a = _create(client, customer_name="홍길동", phone="090 123 4567")
    b = _create(client, customer_name="홍길동", phone="090 123 4567")
    # 다른 이름 + 다른 번호
    c = _create(client, customer_name="김철수", phone="090 555 1234")
    # 같은 이름이지만 다른 번호
    d = _create(client, customer_name="홍길동", phone="090 999 0000")

    _admin_login(client)
    # b 를 취소 상태로 — [주문 취소건] 탭은 오늘(고정 2026-12-21) 취소분만 보여 주므로 취소 시각도 같은 날로 기록한다
    updated, _ = tmp_store.update_status(
        b["order_id"], "cancelled", reason="무응답",
        now=datetime(2026, 12, 21, 11, 0, tzinfo=VN_TZ),
    )
    assert updated["status"] == "cancelled"

    # 이름 검색 — 같은 이름인 a·b·d 모두, 최신순(d → b → a), 취소 상태(b)도 포함
    resp = client.get("/api/admin/orders/search", params={"q": "홍길동"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True and data["count"] == 3
    ids = [o["order_id"] for o in data["orders"]]
    assert ids == [d["order_id"], b["order_id"], a["order_id"]]
    by_id = {o["order_id"]: o for o in data["orders"]}
    assert by_id[b["order_id"]]["status"] == "cancelled"
    assert by_id[a["order_id"]]["status"] == "pending"
    # 검색 결과에 사장님이 볼 필드가 모두 있다
    for field in (
        "order_id", "created_at", "customer_name", "phone", "status", "status_label",
        "items", "payment_label", "total_vnd", "address", "order_type_label",
    ):
        assert field in by_id[a["order_id"]], field

    # 전화번호(하이픈/공백 변형) 검색 — 정확 일치하는 김철수 주문만
    resp_phone = client.get("/api/admin/orders/search", params={"q": "090-555-1234"})
    assert resp_phone.status_code == 200
    phone_data = resp_phone.json()
    assert phone_data["count"] == 1
    assert phone_data["orders"][0]["order_id"] == c["order_id"]

    # 숫자 일부 검색 — '555' 는 김철수 전화번호에만 포함
    resp_digits = client.get("/api/admin/orders/search", params={"q": "555"})
    assert resp_digits.status_code == 200
    assert [o["order_id"] for o in resp_digits.json()["orders"]] == [c["order_id"]]

    # 숫자 일부 '0901234' 는 홍길동(090 123 4567)의 a·b 두 건에만 포함
    resp_digits2 = client.get("/api/admin/orders/search", params={"q": "0901234"})
    assert resp_digits2.status_code == 200
    assert [o["order_id"] for o in resp_digits2.json()["orders"]] == [b["order_id"], a["order_id"]]

    # 빈 검색어 → 빈 리스트
    resp_empty = client.get("/api/admin/orders/search", params={"q": "   "})
    assert resp_empty.status_code == 200
    assert resp_empty.json()["orders"] == []

    # 🔁 재주문 배지 규칙(이름+전화번호 둘 다 동일)은 검색과 독립적이다
    counts = _count_by_id(client)
    assert counts[a["order_id"]] == 0
    assert counts[b["order_id"]] == 1
    assert counts[c["order_id"]] == 0
    assert counts[d["order_id"]] == 0  # 같은 이름이어도 번호가 다르면 0건
