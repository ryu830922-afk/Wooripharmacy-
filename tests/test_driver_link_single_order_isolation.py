# -*- coding: utf-8 -*-
"""🛵 배달기사 공유링크 1주문 1토큰 격리 — 한 주문의 링크는 그 주문 주소·연락처만 보여 준다.

연욱님 요청(2026-12-29): "주문배달이 여러주소로갈때 배달공유링크는 해당주소만 보이게해줘"

확인 기준:
- `driver_share_path` = `/driver/{order_id}?token={driver_token}` — 주문마다 다른 무작위 토큰(secrets.token_urlsafe(18))
- `/api/driver/{order_id}?token=...` 는 그 order_id 행 1건만 조회(`get_order_for_driver`)하고
  토큰이 그 행의 driver_token 과 다르면 403 → 다른 주문 주소·연락처·토큰은 응답에 전혀 없다
- `/driver/{order_id}` HTML 은 주문 데이터를 심지 않고 브라우저에서 `/api/driver/{ORDER_ID}` 1건만 호출한다
- 위치 전송·사진·도착·완료 등 모든 기사 API 도 같은 1주문 + 토큰 검증(`_require_driver_order`)
"""

from __future__ import annotations

import json

import pytest


ADDR_A = "푸미흥 Happy Valley Block I, B-12-05, Quận 7"
ADDR_B = "푸미흥 Sunrise City, C-2-1903, Quận 7"
PHONE_A = "090 111 2222"
PHONE_B = "090 333 4444"
NAME_A = "김주소"
NAME_B = "박다른"


def _payload(**overrides):
    payload = {
        "customer_name": NAME_A,
        "phone": PHONE_A,
        "address": ADDR_A,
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
    resp = client.post("/api/orders", json=_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _two_orders(client, tmp_store):
    a = _create(client, session_id="iso-order-a-0001")
    b = _create(
        client,
        session_id="iso-order-b-0001",
        customer_name=NAME_B,
        phone=PHONE_B,
        address=ADDR_B,
        address_detail="C-2-1903",
        delivery_lat=10.7288,
        delivery_lng=106.7212,
    )
    a_id, a_token = a["order_id"], a["order_token"]
    b_id, b_token = b["order_id"], b["order_token"]
    a_dtoken = tmp_store.get_order(a_id)["driver_token"]
    b_dtoken = tmp_store.get_order(b_id)["driver_token"]
    return a_id, a_token, a_dtoken, b_id, b_token, b_dtoken


def _admin_share_paths(client):
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    orders_list = client.get("/api/admin/orders").json()["orders"]
    return {o["order_id"]: o["driver_share_path"] for o in orders_list}


# ---------------------------------------------------------------------------
# 1. 주문마다 다른 토큰 · 공유링크 경로는 자기 주문번호만 담는다
# ---------------------------------------------------------------------------

def test_each_order_gets_its_own_driver_token_and_share_path(client, tmp_store, stub_dk):
    a_id, _a_token, a_dtoken, b_id, _b_token, b_dtoken = _two_orders(client, tmp_store)
    assert a_dtoken and b_dtoken
    assert a_dtoken != b_dtoken

    paths = _admin_share_paths(client)
    path_a = paths[a_id]
    path_b = paths[b_id]
    assert path_a == f"/driver/{a_id}?token={a_dtoken}"
    assert path_b == f"/driver/{b_id}?token={b_dtoken}"
    assert b_id not in path_a and b_dtoken not in path_a
    assert a_id not in path_b and a_dtoken not in path_b


# ---------------------------------------------------------------------------
# 2. 기사 API 응답에는 그 주문 1건의 주소·연락처만 (다른 주문 정보 없음)
# ---------------------------------------------------------------------------

def test_driver_api_returns_only_its_own_order_address_and_contact(client, tmp_store, stub_dk):
    a_id, a_token, a_dtoken, b_id, b_token, b_dtoken = _two_orders(client, tmp_store)

    resp_a = client.get(f"/api/driver/{a_id}", params={"token": a_dtoken})
    assert resp_a.status_code == 200, resp_a.text
    body_a = resp_a.json()
    assert body_a["ok"] is True
    order_a = body_a["order"]
    assert order_a["order_id"] == a_id
    assert order_a["address"] == ADDR_A
    assert order_a["address_detail"] == "B-12-05"
    assert order_a["phone"] == PHONE_A
    assert order_a["customer_name"] == NAME_A
    assert order_a["delivery_lat"] == 10.7295
    assert order_a["delivery_lng"] == 106.7194

    raw_a = json.dumps(body_a, ensure_ascii=False)
    assert ADDR_B not in raw_a
    assert PHONE_B not in raw_a
    assert NAME_B not in raw_a
    assert b_id not in raw_a
    assert b_dtoken not in raw_a
    # 주문 목록·다른 주문을 담는 키 자체가 없다
    assert "orders" not in body_a and "orders" not in order_a
    assert set(body_a.keys()) == {"ok", "order", "server_time"}

    resp_b = client.get(f"/api/driver/{b_id}", params={"token": b_dtoken})
    assert resp_b.status_code == 200, resp_b.text
    body_b = resp_b.json()
    assert body_b["order"]["address"] == ADDR_B
    assert body_b["order"]["phone"] == PHONE_B
    assert body_b["order"]["customer_name"] == NAME_B
    raw_b = json.dumps(body_b, ensure_ascii=False)
    assert ADDR_A not in raw_b
    assert PHONE_A not in raw_b
    assert NAME_A not in raw_b
    assert a_id not in raw_b
    assert a_dtoken not in raw_b


# ---------------------------------------------------------------------------
# 3. 다른 주문의 토큰으로는 조회·동작 불가 (링크 간 섞임 차단)
# ---------------------------------------------------------------------------

def test_driver_token_of_another_order_is_rejected_everywhere(client, tmp_store, stub_dk):
    a_id, _a_token, a_dtoken, b_id, _b_token, b_dtoken = _two_orders(client, tmp_store)
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    for oid in (a_id, b_id):
        assert client.post(f"/api/admin/orders/{oid}/status", json={"status": "preparing"}).status_code == 200
        assert client.post(
            f"/api/admin/orders/{oid}/status", json={"status": "delivering", "eta_minutes": 10}
        ).status_code == 200

    # A 주문 번호 + B 토큰 / B 주문 번호 + A 토큰 → 모두 403
    for oid, wrong_token in ((a_id, b_dtoken), (b_id, a_dtoken)):
        get_resp = client.get(f"/api/driver/{oid}", params={"token": wrong_token})
        assert get_resp.status_code == 403
        assert get_resp.json()["code"] == "invalid_driver_token"
        assert ADDR_A not in get_resp.text and ADDR_B not in get_resp.text
        assert client.post(
            f"/api/driver/{oid}/location", json={"token": wrong_token, "lat": 10.72, "lng": 106.7}
        ).status_code == 403
        assert client.post(f"/api/driver/{oid}/arrive", json={"token": wrong_token}).status_code == 403
        assert client.post(
            f"/api/driver/{oid}/photo",
            json={"token": wrong_token, "photo_data_url": "data:image/jpeg;base64,/9j/4AAQ"},
        ).status_code == 403
        assert client.post(f"/api/driver/{oid}/complete", json={"token": wrong_token}).status_code == 403

    # 토큰 없이도 403
    assert client.get(f"/api/driver/{a_id}").status_code == 403

    # 올바른 토큰으로 위치 전송 → 응답에도 그 주문 주소만 + 다른 주문 주소 없음
    loc = client.post(
        f"/api/driver/{a_id}/location", json={"token": a_dtoken, "lat": 10.7291, "lng": 106.7071}
    )
    assert loc.status_code == 200, loc.text
    assert loc.json()["order"]["address"] == ADDR_A
    assert ADDR_B not in loc.text

    # 위치 전송이 다른 주문(B)에 섞이지 않는다
    b_view = client.get(f"/api/driver/{b_id}", params={"token": b_dtoken}).json()["order"]
    assert b_view["driver_lat"] is None and b_view["driver_lng"] is None
    assert b_view["address"] == ADDR_B


# ---------------------------------------------------------------------------
# 4. /driver HTML 은 정적 페이지 — 주소를 심지 않고 ORDER_ID 1건만 조회한다
# ---------------------------------------------------------------------------

def test_driver_page_html_has_no_embedded_order_data_and_fetches_only_its_order(client, tmp_store, stub_dk):
    a_id, _a_token, a_dtoken, b_id, _b_token, b_dtoken = _two_orders(client, tmp_store)
    page = client.get(f"/driver/{a_id}", params={"token": a_dtoken})
    assert page.status_code == 200
    html = page.text
    # 페이지 자체에는 어떤 주문 주소·연락처도 박혀 있지 않다 (데이터는 토큰 검증 API 로만)
    assert ADDR_A not in html
    assert ADDR_B not in html
    assert PHONE_A not in html
    assert PHONE_B not in html
    assert a_id not in html and b_id not in html
    # 페이지의 모든 API 호출은 현재 주문 ORDER_ID 1건 기준 경로뿐이다
    assert 'var ORDER_ID = decodeURIComponent(pathParts[pathParts.length - 1] || "");' in html
    assert 'var TOKEN = new URLSearchParams(location.search).get("token") || "";' in html
    assert '"/api/driver/" + encodeURIComponent(ORDER_ID)' in html
    assert '"/api/driver/" + encodeURIComponent(ORDER_ID) + "/location"' in html
    assert '"/api/driver/" + encodeURIComponent(ORDER_ID) + "/" + path' in html
    assert '"/api/driver/" + encodeURIComponent(ORDER_ID) + "/photo/delete"' in html
    # 목록 조회용 호출이 없다
    assert "/api/admin/orders" not in html
    assert '"/api/driver"' not in html
    assert '"/api/orders"' not in html


# ---------------------------------------------------------------------------
# 5. 손님·기사 응답에 다른 주문의 driver_token 이 새지 않는다
# ---------------------------------------------------------------------------

def test_customer_public_order_never_exposes_driver_tokens(client, tmp_store, stub_dk):
    a_id, a_token, a_dtoken, b_id, b_token, b_dtoken = _two_orders(client, tmp_store)
    pub_a = client.get(f"/api/orders/{a_id}", params={"token": a_token})
    assert pub_a.status_code == 200
    assert "driver_token" not in pub_a.json()["order"]
    raw = json.dumps(pub_a.json(), ensure_ascii=False)
    assert a_dtoken not in raw and b_dtoken not in raw
    assert b_id not in raw and ADDR_B not in raw
