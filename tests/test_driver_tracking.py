# -*- coding: utf-8 -*-
"""🛵 기사 실시간 위치 공유 · 그랩 추적 링크 · 기사님 전용 페이지."""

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
        "note": "문 앞에 놔주세요",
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


def _driver_token(tmp_store, order_id):
    return tmp_store.get_order(order_id)["driver_token"]


# ---------------------------------------------------------------------------
# driver_token 발급 · 고객 API 비공개 · admin driver_share_path
# ---------------------------------------------------------------------------

def test_order_creates_driver_token_and_never_exposes_it_to_customer(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    token = data["order_token"]
    order = data["order"]

    assert "driver_token" not in order
    assert order["driver_lat"] is None
    assert order["driver_lng"] is None
    assert order["driver_updated_at"] == ""
    assert order["tracking_url"] == ""

    stored_token = _driver_token(tmp_store, order_id)
    assert isinstance(stored_token, str) and len(stored_token) >= 20

    # 고객 폴링에도 driver_token 은 절대 나오지 않고 위치·추적 필드만 공개된다
    poll = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert poll.status_code == 200
    polled = poll.json()["order"]
    assert "driver_token" not in polled
    assert token not in poll.text and stored_token not in poll.text
    assert polled["driver_lat"] is None and polled["driver_lng"] is None
    assert polled["driver_updated_at"] == ""
    assert polled["tracking_url"] == ""
    assert "driver_share_path" not in polled

    # 각 주문마다 서로 다른 랜덤 토큰
    second = _create(client)
    assert _driver_token(tmp_store, second["order_id"]) != stored_token


def test_admin_orders_include_driver_share_path(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)

    _admin_login(client)
    listed = client.get("/api/admin/orders").json()["orders"]
    card = next(o for o in listed if o["order_id"] == order_id)
    assert card["driver_share_path"] == f"/driver/{order_id}?token={driver_token}"
    # 상태 변경 응답에도 driver_share_path 가 붙는다
    changed = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert changed.status_code == 200
    assert changed.json()["order"]["driver_share_path"] == f"/driver/{order_id}?token={driver_token}"


# ---------------------------------------------------------------------------
# 기사님 화면 API (/api/driver/{order_id} · /api/driver/{order_id}/location)
# ---------------------------------------------------------------------------

def test_driver_summary_requires_matching_token(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)

    assert client.get(f"/api/driver/{order_id}").status_code == 403
    wrong = client.get(f"/api/driver/{order_id}", params={"token": "wrong-token"})
    assert wrong.status_code == 403 and wrong.json()["code"] == "invalid_driver_token"
    # 고객 주문 토큰으로는 기사 화면에 접근할 수 없다
    customer_try = client.get(f"/api/driver/{order_id}", params={"token": data["order_token"]})
    assert customer_try.status_code == 403
    missing = client.get("/api/driver/WR-20990101-001", params={"token": driver_token})
    assert missing.status_code == 404

    ok = client.get(f"/api/driver/{order_id}", params={"token": driver_token})
    assert ok.status_code == 200
    assert "no-store" in ok.headers.get("cache-control", "")
    body = ok.json()
    assert body["ok"] is True
    summary = body["order"]
    assert summary["order_id"] == order_id
    assert summary["address"] == order_payload()["address"]
    assert summary["phone"] == "090 123 4567"
    assert summary["delivery_lat"] == 10.7295 and summary["delivery_lng"] == 106.7194
    assert summary["status"] == "pending" and summary["status_label"] == "접수 대기"
    assert summary["driver_lat"] is None and summary["driver_updated_at"] == ""
    assert summary["sharing"] is False
    assert "driver_token" not in summary and "token" not in summary


def test_driver_location_update_success_and_customer_poll_receives_it(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    driver_token = _driver_token(tmp_store, order_id)

    # 배달 출발 상태
    _admin_login(client)
    client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"})

    sent = client.post(
        f"/api/driver/{order_id}/location",
        json={"token": driver_token, "lat": 10.7301, "lng": 106.7215},
    )
    assert sent.status_code == 200, sent.text
    payload = sent.json()
    assert payload["ok"] is True
    assert payload["driver_lat"] == 10.7301 and payload["driver_lng"] == 106.7215
    assert payload["driver_updated_at"].endswith("+07:00")
    assert payload["status"] == "delivering"
    assert "driver_token" not in payload and "driver_token" not in payload["order"]

    # 손님 5초 폴링 응답에 기사 위치가 보인다 (driver_token 은 여전히 비공개)
    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert "driver_token" not in polled
    assert polled["driver_lat"] == 10.7301 and polled["driver_lng"] == 106.7215
    assert polled["driver_updated_at"] == payload["driver_updated_at"]

    # 기사 요약에도 공유 중 표시
    summary = client.get(f"/api/driver/{order_id}", params={"token": driver_token}).json()["order"]
    assert summary["driver_lat"] == 10.7301
    assert summary["sharing"] is True

    # 위치를 다시 보내면 최신 좌표·시각으로 갱신
    second = client.post(
        f"/api/driver/{order_id}/location",
        json={"token": driver_token, "lat": 10.7310, "lng": 106.7220},
    )
    assert second.status_code == 200
    assert second.json()["driver_lat"] == 10.7310
    assert tmp_store.get_order(order_id)["driver_lng"] == 106.7220


def test_driver_location_rejects_bad_token_and_bad_coords(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)

    bad_token = client.post(
        f"/api/driver/{order_id}/location",
        json={"token": "nope", "lat": 10.73, "lng": 106.72},
    )
    assert bad_token.status_code == 403
    assert bad_token.json()["code"] == "invalid_driver_token"

    missing_token = client.post(f"/api/driver/{order_id}/location", json={"lat": 10.73, "lng": 106.72})
    assert missing_token.status_code == 403

    for lat, lng in [
        (91, 106.72), (-91, 106.72), (10.73, 181), (10.73, -181),
        ("abc", 106.72), (None, 106.72), (10.73, None), (True, 106.72), ([10], 106.72),
    ]:
        resp = client.post(
            f"/api/driver/{order_id}/location",
            json={"token": driver_token, "lat": lat, "lng": lng},
        )
        assert resp.status_code == 400, (lat, lng, resp.text)
        assert resp.json()["code"] == "invalid_coordinates"

    bad_json = client.post(f"/api/driver/{order_id}/location", content=b"not-json", headers={"Content-Type": "application/json"})
    assert bad_json.status_code == 400

    stored = tmp_store.get_order(order_id)
    assert stored["driver_lat"] is None and stored["driver_lng"] is None
    assert stored["driver_updated_at"] == ""

    missing_order = client.post(
        "/api/driver/WR-20990101-001/location",
        json={"token": driver_token, "lat": 10.73, "lng": 106.72},
    )
    assert missing_order.status_code == 404


@pytest.mark.parametrize("final_status, path", [
    ("completed", ["preparing", "delivering", "completed"]),
    ("cancelled", ["cancelled"]),
])
def test_driver_location_blocked_for_finished_orders_and_hidden_from_customer(
    client, tmp_store, stub_dk, final_status, path
):
    data = _create(client)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    driver_token = _driver_token(tmp_store, order_id)

    _admin_login(client)
    # 배달 출발 중에는 위치를 공유할 수 있다
    for step in ("preparing", "delivering"):
        assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": step}).status_code == 200
    assert client.post(
        f"/api/driver/{order_id}/location",
        json={"token": driver_token, "lat": 10.7305, "lng": 106.7210},
    ).status_code == 200
    visible = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert visible["driver_lat"] == 10.7305

    if final_status == "cancelled":
        # delivering 에서는 취소 불가 → 새 주문을 취소 상태로 만든다
        other = _create(client)
        order_id = other["order_id"]
        customer_token = other["order_token"]
        driver_token = _driver_token(tmp_store, order_id)
        assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    else:
        for step in path[2:]:
            assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": step}).status_code == 200

    blocked = client.post(
        f"/api/driver/{order_id}/location",
        json={"token": driver_token, "lat": 10.7311, "lng": 106.7222},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"] == "이미 완료되거나 취소된 주문입니다."

    # 완료/취소된 주문은 손님 화면에서 기사 위치 공유를 숨긴다
    hidden = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert hidden["status"] == final_status
    assert hidden["driver_lat"] is None
    assert hidden["driver_lng"] is None
    assert hidden["driver_updated_at"] == ""
    # 기사 요약에는 주문 상태가 그대로 보인다
    summary = client.get(f"/api/driver/{order_id}", params={"token": driver_token}).json()["order"]
    assert summary["status"] == final_status


# ---------------------------------------------------------------------------
# 그랩 추적 링크 (/api/admin/orders/{order_id}/tracking)
# ---------------------------------------------------------------------------

def test_admin_tracking_url_requires_login_and_validates_url(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    customer_token = data["order_token"]

    assert client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": "https://track.grab.com/x"}).status_code == 401

    _admin_login(client)
    for bad in [
        "javascript:alert(1)", "ftp://example.com/x", "track.grab.com/abc",
        "https://", "http://", "https://exa mple.com", 12345, ["https://x.com"], True,
        "https://example.com/" + "a" * 600,
    ]:
        resp = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": bad})
        assert resp.status_code == 400, (bad, resp.text)
        assert resp.json()["code"] == "invalid_tracking_url"

    assert client.post(f"/api/admin/orders/{order_id}/tracking", json={}).status_code == 400
    bad_json = client.post(
        f"/api/admin/orders/{order_id}/tracking", content=b"nope", headers={"Content-Type": "application/json"}
    )
    assert bad_json.status_code == 400
    assert client.post("/api/admin/orders/WR-20990101-001/tracking", json={"tracking_url": "https://track.grab.com/x"}).status_code == 404

    # 유효한 https 링크 저장 → 관리자 응답·고객 폴링 모두에 반영 (driver_token 비공개 유지)
    link = "https://track.grab.com/abc123?foo=bar"
    saved = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": "  " + link + "  "})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["ok"] is True
    assert body["order"]["tracking_url"] == link
    assert body["order"]["driver_share_path"].startswith(f"/driver/{order_id}?token=")

    listed = client.get("/api/admin/orders").json()["orders"]
    assert next(o for o in listed if o["order_id"] == order_id)["tracking_url"] == link

    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert polled["tracking_url"] == link
    assert "driver_token" not in polled
    assert _driver_token(tmp_store, order_id) not in str(polled)

    # http 링크도 허용
    http_link = "http://track.grab.com/xyz"
    assert client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": http_link}).json()["order"]["tracking_url"] == http_link

    # 빈 문자열은 삭제 허용
    cleared = client.post(f"/api/admin/orders/{order_id}/tracking", json={"tracking_url": ""})
    assert cleared.status_code == 200 and cleared.json()["order"]["tracking_url"] == ""
    assert client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]["tracking_url"] == ""


# ---------------------------------------------------------------------------
# 저장소 단위 · 기존 DB 마이그레이션
# ---------------------------------------------------------------------------

def test_store_driver_location_and_tracking_url_methods(tmp_store):
    validated = orders_mod.validate_order_payload(order_payload())
    order, _ = tmp_store.create_order(validated, 0)
    oid = order["order_id"]
    driver_token = order["driver_token"]
    assert driver_token and len(driver_token) >= 20

    order = tmp_store.update_status(oid, "preparing")[0]
    order = tmp_store.update_status(oid, "delivering")[0]
    updated = tmp_store.update_driver_location(oid, driver_token, "10.7299", "106.7188")
    assert updated["driver_lat"] == 10.7299 and updated["driver_lng"] == 106.7188
    assert updated["driver_updated_at"].endswith("+07:00")
    assert updated["driver_token"] == driver_token

    # 잘못된 토큰 · 없는 주문
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_driver_location(oid, "bad", 10.7, 106.7)
    assert exc.value.status_code == 403 and exc.value.code == "invalid_driver_token"

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_driver_location("WR-20990101-001", driver_token, 10.7, 106.7)
    assert exc.value.status_code == 404

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_driver_location(oid, driver_token, float("nan"), 106.7)
    assert exc.value.status_code == 400 and exc.value.code == "invalid_coordinates"
    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_driver_location(oid, driver_token, 10.7, float("inf"))
    assert exc.value.status_code == 400 and exc.value.code == "invalid_coordinates"

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_tracking_url(oid, "javascript:alert(1)")
    assert exc.value.status_code == 400 and exc.value.code == "invalid_tracking_url"

    tracked = tmp_store.update_tracking_url(oid, "https://track.grab.com/abc")
    assert tracked["tracking_url"] == "https://track.grab.com/abc"
    assert tmp_store.update_tracking_url(oid, "")["tracking_url"] == ""

    with pytest.raises(orders_mod.OrderError) as exc:
        tmp_store.update_tracking_url("WR-20990101-001", "https://track.grab.com/abc")
    assert exc.value.status_code == 404


def test_order_migration_adds_driver_columns_and_assigns_legacy_token(tmp_path):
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
                '[]', 150000, 150000, 'delivering', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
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
        assert old["driver_lat"] is None and old["driver_lng"] is None
        assert old["driver_updated_at"] == ""
        assert old["tracking_url"] == ""
        legacy_token = old["driver_token"]
        assert legacy_token and len(legacy_token) >= 20

        moved = store.update_driver_location("WR-20261220-001", legacy_token, 10.728, 106.715)
        assert moved["driver_lat"] == 10.728 and moved["driver_lng"] == 106.715
        assert store.update_tracking_url("WR-20261220-001", "https://track.grab.com/legacy")["tracking_url"] == "https://track.grab.com/legacy"
        validated = orders_mod.validate_order_payload(order_payload())
        created, _ = store.create_order(validated, 0)
        assert created["driver_token"] and created["driver_token"] != legacy_token
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 기사님 페이지(/driver/{order_id}) · 주문판(/admin) · 손님 채팅(/chat) HTML
# ---------------------------------------------------------------------------

def test_driver_page_served_as_mobile_html_with_no_store(client):
    resp = client.get("/driver/WR-20261221-001", params={"token": "abc"})
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "charset=utf-8" in resp.headers["content-type"].lower()
    assert "no-store" in resp.headers.get("cache-control", "")
    html = resp.text

    # 한국어 + 베트남어 병기 제목 · 주문 정보
    assert "우리약국 배달 위치 공유" in html and "Chia sẻ vị trí giao hàng" in html
    assert 'name="viewport"' in html
    assert "주문번호" in html and "배달 주소" in html and "고객 연락처" in html
    assert "https://www.google.com/maps/dir/?api=1&destination=" in html
    assert "tel:" in html
    # 위치 공유 시작/중지 버튼 · watchPosition + 10초 폴백
    assert "📍 위치 공유 시작" in html and "Bắt đầu chia sẻ vị trí" in html
    assert "⏹ 공유 중지" in html
    assert "🟢 위치 공유 중" in html and "마지막 전송" in html
    assert "navigator.geolocation.watchPosition" in html
    assert "navigator.geolocation.clearWatch" in html
    assert "var SEND_INTERVAL_MS = 10000;" in html
    assert "setInterval" in html and "sendLocation" in html
    assert '"/api/driver/" + encodeURIComponent(ORDER_ID) + "/location"' in html
    assert 'apiUrl("/api/driver/" + encodeURIComponent(ORDER_ID))' in html
    assert "JSON.stringify({ token: TOKEN, lat: lat, lng: lng })" in html
    # 배달 완료/취소 → 자동 중지 + 완료 화면 + window.close() 시도 + [창 닫기] 버튼
    assert "✅ 배달이 완료되어 위치 공유가 종료되었습니다. 창을 닫으셔도 됩니다." in html
    assert "window.close()" in html
    assert "창 닫기" in html
    assert "function finishOrder()" in html
    assert "stopSharing();" in html and "stopPolling();" in html
    assert 'isFinalStatus(order.status)' in html
    assert "resp.status === 409" in html


def test_admin_page_has_driver_share_and_tracking_link_ui(client):
    html = client.get("/admin").text
    assert "🛵 기사 위치 공유" in html
    assert "🛵 기사 위치링크 복사" in html
    assert "🔗 그랩 추적 링크" in html
    assert "기사님 위치 공유 링크가 복사되었습니다. Zalo로 보내세요!" in html
    assert "🟢 기사 위치 수신 중 (" in html
    assert "order.driver_share_path" in html
    assert "location.origin + order.driver_share_path" in html
    assert '"/api/admin/orders/" + encodeURIComponent(orderId) + "/tracking"' in html
    assert "buildDriverShareBox" in html and "saveTrackingUrl" in html and "shareDriverLocationLink" in html
    assert 'status === "preparing" || status === "delivering"' in html
    assert "order.tracking_url" in html
    assert "navigator.share" in html and "navigator.clipboard.writeText" in html
    # 5초 자동 새로고침 중에도 추적 링크 입력 중인 칸을 지우지 않는다
    assert "if (state.trackingFocus && !manual) return;" in html


def test_chat_page_has_tracker_driver_map_and_tracking_link(client):
    html = client.get("/chat").text
    assert 'id="trTracking"' in html and 'id="trDriverMap"' in html
    assert 'id="trTrackingLink"' in html and 'id="trDriverUpdated"' in html
    assert "🛵 그랩/배달 기사 실시간 위치 보기" in html
    assert "function updateTrackerTracking(order)" in html
    assert "order.driver_lat != null && order.driver_lng != null" in html
    assert "order.tracking_url" in html
    assert "마지막 업데이트 " in html
    # 동일 출처 타일 프록시(/api/map-tile)를 쓰는 Leaflet 미니 지도 + 기사/목적지 핀
    assert "const MAP_TILE_URL_PROXY = \"/api/map-tile/{z}/{x}/{y}.png\";" in html
    assert "addLeafletTiles(trackerMap.map);" in html
    assert "📍 배달 목적지" in html and "🛵 기사님 현재 위치" in html
    assert "fitBounds([dPos, destPos]" in html
    # 배달 완료/취소 → 지도 정리 + 채팅/토스트 안내 + 1회 자동 닫힘
    assert "🎉 배달이 완료되었습니다!" in html
    assert "주문이 취소되었습니다." in html
    assert "function handleTrackerFinished(order)" in html
    assert "tracker.finishedNotified.has(key)" in html
    assert "handleTrackerFinished(data.order);" in html
    assert "destroyTrackerMap();" in html
    assert "stopTracker(true);" in html
    assert 'const text = status === "completed" ? "🎉 배달이 완료되었습니다!" : "주문이 취소되었습니다.";' in html
