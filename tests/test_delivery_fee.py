# -*- coding: utf-8 -*-
"""배달비 자동 계산(delivery_fee.py) · 지정 구역 API · /api/delivery-fee · /api/orders 배달비 합산."""

from __future__ import annotations

import json
import math
import sqlite3
import urllib.parse

import pytest

import delivery_fee
import notifications
import orders as orders_mod
import server
import shop_policy

SHOP_LAT = 10.729335
SHOP_LNG = 106.707028
SHOP_ADDRESS = "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000"
DEG_PER_KM = delivery_fee.EARTH_RADIUS_KM * math.pi / 180.0


def point_at_km(km: float) -> tuple[float, float]:
    """우리약국에서 정북으로 정확히 km 떨어진 좌표 (경도가 같아 haversine 거리 = km)."""
    return SHOP_LAT + km / DEG_PER_KM, SHOP_LNG


# 약국에서 약 4.3km 남쪽 (3km 초과 ~ 5km 구간)
FAR_LAT, FAR_LNG = 10.6950, 106.7200
FAR_3KM_LAT, FAR_3KM_LNG = 10.70, 106.72  # 약 3.56km (아래 ZONE_POLYGON·ZONE_CIRCLE 안)
OUTSIDE_LAT, OUTSIDE_LNG = 10.715, 106.745  # 약 4.44km (ZONE_POLYGON·ZONE_CIRCLE 밖)
NEAR_LAT, NEAR_LNG = 10.7298, 106.7075    # 약 0.05km

ZONE_POLYGON = {
    "name": "7군 남쪽",
    "type": "polygon",
    "points": [[10.68, 106.70], [10.68, 106.74], [10.71, 106.74], [10.71, 106.70]],
}
ZONE_CIRCLE = {"name": "7군 반경 2km", "type": "circle", "center": [10.70, 106.72], "radius_m": 2000}

ORDER_BASE = {
    "customer_name": "홍길동",
    "phone": "090 123 4567",
    "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
    "payment_method": "bank_transfer",
    "note": "",
    "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}],  # 120,000동
}


def login(client, password="woori7537"):
    return client.post("/api/admin/login", json={"password": password})


@pytest.fixture()
def logged_in(client):
    resp = login(client)
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


# ---------------------------------------------------------------------------
# 1. 정책 상수 · 약국 출발지
# ---------------------------------------------------------------------------

def test_shop_location_constants_match_exact_address():
    assert delivery_fee.SHOP_ADDRESS == SHOP_ADDRESS == shop_policy.SHOP_ADDRESS
    assert (delivery_fee.SHOP_LAT, delivery_fee.SHOP_LNG) == (SHOP_LAT, SHOP_LNG)
    assert delivery_fee.FREE_RADIUS_KM == 3.0
    assert delivery_fee.ZONE_FREE_MIN_SUBTOTAL_VND == 500_000
    assert delivery_fee.OVER_RADIUS_STEP_KM == 2.0
    assert delivery_fee.OVER_RADIUS_STEP_VND == 10_000


def test_policy_text_is_new_delivery_policy():
    text = shop_policy.DELIVERY_FEE_TEXT
    assert "호치민 전역 배달 가능" in text
    assert "3km 이내 무료" in text
    assert "지정 구역 500,000동 이상 무료" in text
    assert "그 외 3km 초과 시 2km당 10,000동 추가" in text
    assert "그랩" not in text
    assert "그랩(Grab) 요금 기준" not in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "500,000동 이상이어도 무료배송" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "2km당 10,000동씩 추가" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert shop_policy.SHOP_ADDRESS in shop_policy.POLICY_NOTE or "500,000동" in shop_policy.POLICY_NOTE


# ---------------------------------------------------------------------------
# 2. 거리 계산 (Haversine)
# ---------------------------------------------------------------------------

def test_haversine_known_distance_and_symmetry():
    # 우리약국(996 Nguyễn Văn Linh) → 벤탄시장 약 4.90km
    ben_thanh = delivery_fee.haversine_km(SHOP_LAT, SHOP_LNG, 10.7725, 106.6980)
    assert abs(ben_thanh - 4.90) < 0.05
    assert delivery_fee.haversine_km(10.7725, 106.6980, SHOP_LAT, SHOP_LNG) == pytest.approx(ben_thanh)
    assert delivery_fee.haversine_km(SHOP_LAT, SHOP_LNG, SHOP_LAT, SHOP_LNG) == pytest.approx(0.0)


def test_distance_km_from_shop():
    assert delivery_fee.distance_km(SHOP_LAT, SHOP_LNG) == pytest.approx(0.0, abs=1e-9)
    for km in (0.5, 1.0, 3.0, 4.3, 7.5):
        lat, lng = point_at_km(km)
        assert delivery_fee.distance_km(lat, lng) == pytest.approx(km, abs=1e-6)
    # 출발지를 바꾸면 그 지점 기준으로 계산한다
    assert delivery_fee.distance_km(10.70, 106.72, 10.70, 106.71) == pytest.approx(1.094, abs=0.01)


def test_parse_coords_rejects_invalid_values():
    assert delivery_fee.parse_coords("10.7298", "106.7075") == (10.7298, 106.7075)
    for bad in [(None, 106.7), ("abc", "106.7"), (91, 106.7), (10.7, 181), (0, 0), (True, 106.7), (float("nan"), 106.7)]:
        assert delivery_fee.parse_coords(*bad) is None


# ---------------------------------------------------------------------------
# 3. point-in-polygon / circle 판정
# ---------------------------------------------------------------------------

def test_point_in_polygon_inside_outside_and_concave():
    square = [[10.68, 106.70], [10.68, 106.74], [10.71, 106.74], [10.71, 106.70]]
    assert delivery_fee.point_in_polygon(10.695, 106.72, square) is True
    assert delivery_fee.point_in_polygon(10.72, 106.72, square) is False  # 북쪽 밖
    assert delivery_fee.point_in_polygon(10.695, 106.69, square) is False  # 서쪽 밖

    # ㄱ자(오목) 다각형: 오목하게 파인 곳은 밖
    l_shape = [[10.68, 106.70], [10.68, 106.74], [10.695, 106.74], [10.695, 106.72], [10.71, 106.72], [10.71, 106.70]]
    assert delivery_fee.point_in_polygon(10.685, 106.715, l_shape) is True   # 아래 넓은 가로획
    assert delivery_fee.point_in_polygon(10.685, 106.73, l_shape) is True    # 아래 가로획 오른쪽 끝
    assert delivery_fee.point_in_polygon(10.705, 106.71, l_shape) is True    # 위 세로획
    assert delivery_fee.point_in_polygon(10.705, 106.73, l_shape) is False   # 오목하게 파인 빈 곳
    # [lng, lat] 순서라면? (lat 이 106 범위 밖이므로) 배열 순서 [lat, lng] 를 따른다
    assert delivery_fee.point_in_polygon(106.72, 10.695, square) is False

    # 꼭짓점 3개 미만은 항상 False
    assert delivery_fee.point_in_polygon(10.695, 106.72, [[10.68, 106.70], [10.68, 106.74]]) is False
    # dict 좌표 형식도 지원
    dict_square = [{"lat": p[0], "lng": p[1]} for p in square]
    assert delivery_fee.point_in_polygon(10.695, 106.72, dict_square) is True


def test_point_in_circle_radius_m():
    # 중심(10.70, 106.72), 반지름 2km — 위도 0.01도 ≈ 1.112km
    assert delivery_fee.point_in_circle(10.70, 106.72, 10.70, 106.72, 2000) is True
    assert delivery_fee.point_in_circle(10.71, 106.72, 10.70, 106.72, 2000) is True   # 약 1.11km
    assert delivery_fee.point_in_circle(10.72, 106.72, 10.70, 106.72, 2000) is False  # 약 2.22km
    assert delivery_fee.point_in_circle(10.71, 106.72, 10.70, 106.72, 500) is False
    assert delivery_fee.point_in_circle(10.71, 106.72, 10.70, 106.72, 0) is False
    assert delivery_fee.point_in_circle(10.71, 106.72, 10.70, 106.72, "bad") is False  # type: ignore[arg-type]


def test_zone_contains_and_find_zone_for_polygon_circle_and_center_keys():
    assert delivery_fee.zone_contains(10.695, 106.72, ZONE_POLYGON) is True
    assert delivery_fee.zone_contains(10.72, 106.72, ZONE_POLYGON) is False
    assert delivery_fee.zone_contains(10.705, 106.72, ZONE_CIRCLE) is True
    assert delivery_fee.zone_contains(10.73, 106.72, ZONE_CIRCLE) is False
    # type 없이 center_lat/center_lng + radius_m 만 있어도 원으로 판정
    loose = {"name": "원", "center_lat": 10.70, "center_lng": 106.72, "radius_m": 1000}
    assert delivery_fee.zone_contains(10.705, 106.72, loose) is True
    assert delivery_fee.zone_contains(10.73, 106.72, loose) is False
    assert delivery_fee.zone_contains(10.695, 106.72, {"name": "깨진 구역"}) is False

    # (10.683, 106.705) 는 ZONE_POLYGON 안이지만 반지름 2km 원 밖 → 폴리곤만 일치
    assert delivery_fee.zone_contains(10.683, 106.705, ZONE_POLYGON) is True
    assert delivery_fee.zone_contains(10.683, 106.705, ZONE_CIRCLE) is False
    found = delivery_fee.find_zone(10.683, 106.705, [ZONE_CIRCLE, ZONE_POLYGON])
    assert found is not None and found["name"] == "7군 남쪽"
    # 원+폴리곤 둘 다 품는 곳은 목록의 첫 구역
    assert delivery_fee.find_zone(10.70, 106.72, [ZONE_CIRCLE, ZONE_POLYGON])["name"] == "7군 반경 2km"
    assert delivery_fee.find_zone(10.75, 107.0, [ZONE_CIRCLE, ZONE_POLYGON]) is None
    assert delivery_fee.find_zone(10.683, 106.705, None) is None


# ---------------------------------------------------------------------------
# 4. 배달비 규칙 — 3km 이내 무료 · 2km당 10,000동 올림 · 지정 구역 50만동
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "km, expected_fee, expected_steps",
    [
        (0.0, 0, 0),
        (0.5, 0, 0),
        (2.999, 0, 0),
        (3.0, 0, 0),          # 정확히 3.0km 까지 무료
        (3.001, 10_000, 1),   # 3.1~5.0km = 10,000동
        (4.3, 10_000, 1),
        (4.99, 10_000, 1),
        (5.0, 10_000, 1),
        (5.00001, 20_000, 2),  # 5.1~7.0km = 20,000동
        (5.05, 20_000, 2),
        (6.99, 20_000, 2),
        (7.0, 20_000, 2),
        (7.00001, 30_000, 3),  # 7.1~9.0km = 30,000동
        (9.0, 30_000, 3),
        (9.00001, 40_000, 4),
        (11.0, 40_000, 4),
    ],
)
def test_fee_steps_of_2km_beyond_3km_with_ceil(km, expected_fee, expected_steps):
    lat, lng = point_at_km(km)
    result = delivery_fee.calculate_delivery_fee(lat, lng, 120_000, [])
    assert result["delivery_fee_vnd"] == expected_fee
    assert result["steps"] == expected_steps
    assert result["delivery_fee_vnd"] == (
        0 if km <= 3.0 else math.ceil((delivery_fee.distance_km(lat, lng) - 3.0) / 2.0) * 10_000
    )
    if km <= 3.0:
        assert result["in_free_radius"] is True and result["rule"] == "free_radius"
        assert "3km 이내 무료배송" in result["reason"] and "배달비 0동" in result["reason"]
    else:
        assert result["in_free_radius"] is False and result["rule"] == "over_radius"
        assert "3km 초과(2km당 10,000동)" in result["reason"]
        assert f"배달비 {expected_fee:,}동" in result["reason"]
    assert result["free_radius_km"] == 3.0
    assert result["step_km"] == 2.0 and result["step_vnd"] == 10_000


def test_fee_for_destination_4_3km_south_is_10000():
    result = delivery_fee.calculate_delivery_fee(FAR_LAT, FAR_LNG, 120_000, [])
    assert result["distance_km"] == pytest.approx(4.07, abs=0.01)
    assert result["delivery_fee_vnd"] == 10_000
    assert result["reason"] == "약국에서 약 4.07km · 3km 초과(2km당 10,000동) → 배달비 10,000동"


def test_zone_free_only_when_subtotal_at_least_500000():
    # 구역 안(약 3.56km, 3km 초과) + 500,000동 이상 → 무료
    big = delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 500_000, [ZONE_POLYGON])
    assert big["in_zone"] is True and big["zone_name"] == "7군 남쪽"
    assert big["zone_free_applied"] is True and big["rule"] == "free_zone"
    assert big["delivery_fee_vnd"] == 0 and big["steps"] == 0
    assert "지정 구역 '7군 남쪽'" in big["reason"] and "50만동 이상 무료 → 배달비 0동" in big["reason"]
    assert delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 1_000_000, [ZONE_POLYGON])["delivery_fee_vnd"] == 0

    # 구역 안이라도 500,000동 미만이고 3km 초과 → 3km 초과 요금
    small = delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 499_999, [ZONE_POLYGON])
    assert small["in_zone"] is True and small["zone_free_applied"] is False
    assert small["rule"] == "zone_under_min"
    assert small["delivery_fee_vnd"] == 10_000
    assert "500,000동 미만" in small["reason"] and "배달비 10,000동" in small["reason"]
    assert delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 0, [ZONE_POLYGON])["delivery_fee_vnd"] == 10_000

    # 원(circle) 구역도 같은 규칙
    circle_big = delivery_fee.calculate_delivery_fee(10.705, 106.72, 600_000, [ZONE_CIRCLE])
    assert circle_big["in_zone"] is True and circle_big["delivery_fee_vnd"] == 0
    circle_small = delivery_fee.calculate_delivery_fee(10.705, 106.72, 300_000, [ZONE_CIRCLE])
    assert circle_small["in_zone"] is True and circle_small["delivery_fee_vnd"] == 10_000

    # 구역 밖은 금액이 커도 3km 초과 요금 그대로 (약 4.44km)
    outside = delivery_fee.calculate_delivery_fee(OUTSIDE_LAT, OUTSIDE_LNG, 900_000, [])
    assert outside["in_zone"] is False and outside["delivery_fee_vnd"] == 10_000 and outside["rule"] == "over_radius"
    outside2 = delivery_fee.calculate_delivery_fee(OUTSIDE_LAT, OUTSIDE_LNG, 900_000, [ZONE_POLYGON, ZONE_CIRCLE])
    assert outside2["in_zone"] is False and outside2["delivery_fee_vnd"] == 10_000

    # 3km 이내면 구역·금액과 관계없이 무료 (규칙 1이 먼저)
    near = delivery_fee.calculate_delivery_fee(NEAR_LAT, NEAR_LNG, 0, [])
    assert near["in_free_radius"] is True and near["delivery_fee_vnd"] == 0 and near["rule"] == "free_radius"


def test_calculate_delivery_fee_rejects_invalid_coords():
    with pytest.raises(delivery_fee.DeliveryZoneError):
        delivery_fee.calculate_delivery_fee("bad", 106.7, 120_000, [])


# ---------------------------------------------------------------------------
# 5. 지정 구역 저장 (SQLite settings 테이블 · delivery_free_zones JSON)
# ---------------------------------------------------------------------------

def test_store_defaults_to_builtin_zone_and_persists_saved_zones(tmp_path):
    db = str(tmp_path / "orders.db")
    store = delivery_fee.DeliveryZonesStore(db)
    try:
        # 저장된 적이 없으면 내장 기본 무료구역이 자동 적용된다
        assert store.meta()["is_default"] is True
        assert store.meta()["updated_at"] == ""
        zones0 = store.get()
        assert len(zones0) == 1
        z0 = zones0[0]
        assert z0["id"] == delivery_fee.DEFAULT_ZONE_ID == "default-hcmc-500k"
        assert z0["name"] == delivery_fee.DEFAULT_ZONE_NAME == "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"
        assert z0["type"] == "polygon" and z0["min_order_vnd"] == 500000
        assert len(z0["points"]) == 17 and z0["points"] == delivery_fee.DEFAULT_ZONE_POINTS
        # 돌려준 목록은 사본 — 고쳐도 내장 기본값은 그대로
        zones0[0]["points"].append([10.0, 106.0])
        zones0[0]["name"] = "바뀜"
        assert len(delivery_fee.DEFAULT_DELIVERY_FREE_ZONES[0]["points"]) == 17
        assert delivery_fee.DEFAULT_ZONE_NAME != "바뀜"

        # 아직 아무것도 저장하지 않아 DB 에 delivery_free_zones 키가 없다
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT key FROM settings WHERE key = 'delivery_free_zones'").fetchall() == []
        conn.close()

        meta = store.update({"zones": [ZONE_POLYGON, ZONE_CIRCLE]})
        assert len(meta["zones"]) == 2 and meta["updated_at"].endswith("+07:00")
        assert meta["is_default"] is False
        poly, circle = meta["zones"]
        assert poly["name"] == "7군 남쪽" and poly["type"] == "polygon" and len(poly["points"]) == 4
        assert poly["min_order_vnd"] == 500000 and circle["min_order_vnd"] == 500000
        assert poly["id"] and circle["id"] and poly["id"] != circle["id"]
        assert circle == {"id": circle["id"], "name": "7군 반경 2km", "type": "circle", "min_order_vnd": 500000,
                          "center": [10.7, 106.72], "radius_m": 2000}
        assert store.get() == meta["zones"]
        assert store.meta()["is_default"] is False
    finally:
        store.close()

    # 같은 DB 파일을 새로 열어도 유지 (서버 재시작)
    again = delivery_fee.DeliveryZonesStore(db)
    try:
        assert again.get() == meta["zones"]
        assert again.meta()["updated_at"] == meta["updated_at"]

        # settings 테이블에 delivery_free_zones JSON 문자열로 저장된다
        conn = sqlite3.connect(db)
        row = conn.execute("SELECT value FROM settings WHERE key = 'delivery_free_zones'").fetchone()
        conn.close()
        assert row is not None and json.loads(row[0]) == meta["zones"]

        # 넘겨준 id·최소 주문금액은 유지
        kept = again.update({"zones": [dict(ZONE_POLYGON, id=poly["id"], min_order_vnd=300000)]})
        assert kept["zones"][0]["id"] == poly["id"] and kept["zones"][0]["min_order_vnd"] == 300000
        # 빈 목록을 저장하면 기본 구역도 적용되지 않는다 (사장님이 모두 삭제한 상태)
        assert again.update({"zones": []})["zones"] == []
        assert again.get() == [] and again.meta()["is_default"] is False
        assert again.update([])["zones"] == []  # 리스트 본문도 허용
        with pytest.raises(delivery_fee.DeliveryZoneError) as exc:
            again.update({})
        assert exc.value.code == "empty_update"
        # reset() → 내장 기본 구역 상태로 되돌아간다
        again.reset()
        assert again.get() == delivery_fee.default_zones() and again.meta()["is_default"] is True
    finally:
        again.close()


@pytest.mark.parametrize(
    "payload, code",
    [
        ({"zones": "not-a-list"}, "invalid_zones"),
        ({"zones": [{"name": "", "type": "polygon", "points": [[10.7, 106.7], [10.71, 106.7], [10.71, 106.71]]}]}, "invalid_zone_name"),
        ({"zones": [{"name": "x", "type": "polygon", "points": [[10.7, 106.7], [10.71, 106.7]]}]}, "invalid_polygon"),
        ({"zones": [{"name": "x", "type": "polygon", "points": [[10.7, 106.7], [10.71, 106.7], ["bad", 106.71]]}]}, "invalid_polygon"),
        ({"zones": [{"name": "x", "type": "circle", "center": [10.7, 106.7], "radius_m": 10}]}, "invalid_circle"),
        ({"zones": [{"name": "x", "type": "circle", "center": [10.7, 106.7], "radius_m": 99999}]}, "invalid_circle"),
        ({"zones": [{"name": "x", "type": "square", "points": [[10.7, 106.7], [10.71, 106.7], [10.71, 106.71]]}]}, "invalid_zone_type"),
        ({"zones": [{"name": "가" * 61, "type": "circle", "center": [10.7, 106.7], "radius_m": 500}]}, "invalid_zone_name"),
        ({"zones": [{"name": "x", "type": "circle", "center": [10.7, 106.7], "radius_m": 500, "min_order_vnd": -1}]}, "invalid_min_order"),
        ({"zones": [{"name": "x", "type": "circle", "center": [10.7, 106.7], "radius_m": 500, "min_order_vnd": "많이"}]}, "invalid_min_order"),
        ({"zones": [dict(ZONE_CIRCLE, name=f"구역{i}") for i in range(delivery_fee.MAX_ZONES + 1)]}, "too_many_zones"),
    ],
)
def test_clean_zones_validation(payload, code):
    with pytest.raises(delivery_fee.DeliveryZoneError) as exc:
        delivery_fee.clean_zones(payload["zones"])
    assert exc.value.code == code


# ---------------------------------------------------------------------------
# 6. 관리자 API — 인증 · 조회 · 저장
# ---------------------------------------------------------------------------

def test_admin_delivery_zones_requires_login(client, tmp_zones):
    assert client.get("/api/admin/delivery-zones").status_code == 401
    assert client.put("/api/admin/delivery-zones", json={"zones": []}).status_code == 401
    client.cookies.set("woori_admin_session", "bad.cookie")
    assert client.get("/api/admin/delivery-zones").status_code == 401
    client.cookies.clear()


def test_admin_delivery_zones_get_and_put(client, logged_in, tmp_zones):
    data = client.get("/api/admin/delivery-zones").json()
    assert data["ok"] is True and data["updated_at"] == ""
    # 저장된 적이 없으면 내장 기본 무료구역 1개가 바로 내려온다 (관리자 지도에 바로 표시)
    assert data["is_default"] is True and len(data["zones"]) == 1
    assert data["zones"][0]["id"] == "default-hcmc-500k"
    assert data["zones"][0]["name"] == "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"
    assert data["default_zones"] == data["zones"]
    assert data["shop"] == {
        "name": "우리약국(호치민)",
        "address": SHOP_ADDRESS,
        "lat": SHOP_LAT,
        "lng": SHOP_LNG,
    }
    assert data["policy"]["free_radius_km"] == 3.0
    assert data["policy"]["zone_free_min_subtotal_vnd"] == 500000
    assert data["policy"]["over_radius_step_km"] == 2.0
    assert data["policy"]["over_radius_step_vnd"] == 10000
    assert "호치민 전역" in data["policy"]["text"]
    assert data["server_time"]

    resp = client.put("/api/admin/delivery-zones", json={"zones": [ZONE_POLYGON]})
    assert resp.status_code == 200, resp.text
    saved = resp.json()
    assert saved["ok"] is True and len(saved["zones"]) == 1 and saved["is_default"] is False
    zone = saved["zones"][0]
    assert zone["name"] == "7군 남쪽" and zone["type"] == "polygon"
    assert zone["points"] == [[10.68, 106.7], [10.68, 106.74], [10.71, 106.74], [10.71, 106.7]]
    assert zone["id"] and zone["min_order_vnd"] == 500000
    assert saved["updated_at"].endswith("+07:00")

    # 다시 조회해도 그대로 (tmp_zones 저장소에 저장)
    again = client.get("/api/admin/delivery-zones").json()
    assert again["zones"] == saved["zones"] and again["updated_at"] == saved["updated_at"]
    assert tmp_zones.get() == saved["zones"]

    # 잘못된 구역 → 400, 기존 값 유지
    bad = client.put("/api/admin/delivery-zones", json={"zones": [{"name": "x", "type": "polygon", "points": [[10.7, 106.7]]}]})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_polygon"
    assert client.put("/api/admin/delivery-zones", json={}).status_code == 400
    assert client.get("/api/admin/delivery-zones").json()["zones"] == saved["zones"]

    # 지우기 — 빈 목록도 저장되어 기본 구역이 적용되지 않는다
    cleared = client.put("/api/admin/delivery-zones", json={"zones": []}).json()
    assert cleared["zones"] == [] and cleared["is_default"] is False and tmp_zones.get() == []
    assert client.get("/api/admin/delivery-zones").json()["zones"] == []
    # reset(저장 기록 삭제)하면 내장 기본 구역으로 돌아간다
    tmp_zones.reset()
    back = client.get("/api/admin/delivery-zones").json()
    assert back["is_default"] is True and len(back["zones"]) == 1 and back["zones"][0]["id"] == "default-hcmc-500k"


def test_admin_delivery_zones_bad_json_body(client, logged_in, tmp_zones):
    resp = client.put("/api/admin/delivery-zones", content=b"{not-json", headers={"Content-Type": "application/json"})
    assert resp.status_code == 400 and resp.json()["code"] == "bad_json"


# ---------------------------------------------------------------------------
# 7. POST /api/delivery-fee
# ---------------------------------------------------------------------------

def test_delivery_fee_api_by_coords_3km_boundary(client, tmp_zones):
    tmp_zones.update({"zones": []})  # 지정 구역 없음 상태에서 3km 초과 요금만 확인
    near = client.post("/api/delivery-fee", json={"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": 120000})
    assert near.status_code == 200
    data = near.json()
    assert data["ok"] is True and data["estimated"] is True and data["source"] == "coords"
    assert data["delivery_fee_vnd"] == 0 and data["in_free_radius"] is True
    assert data["lat"] == NEAR_LAT and data["lng"] == NEAR_LNG
    assert "3km 이내 무료배송 → 배달비 0동" in data["reason"]
    assert data["free_radius_km"] == 3.0

    # 약 4.07km — 3km 초과 ~ 5km → 10,000동
    far = client.post("/api/delivery-fee", json={"lat": FAR_LAT, "lng": FAR_LNG, "subtotal_vnd": 120000}).json()
    assert far["ok"] is True and far["estimated"] is True
    assert far["distance_km"] == pytest.approx(4.07, abs=0.01)
    assert far["delivery_fee_vnd"] == 10000 and far["in_free_radius"] is False and far["in_zone"] is False
    assert far["reason"] == "약국에서 약 4.07km · 3km 초과(2km당 10,000동) → 배달비 10,000동"
    assert far["steps"] == 1 and far["over_radius_step_vnd"] == 10000 and far["over_radius_step_km"] == 2.0

    # 더 먼 곳(~5.05km) → 20,000동
    lat, lng = point_at_km(5.05)
    farther = client.post("/api/delivery-fee", json={"lat": lat, "lng": lng, "subtotal_vnd": 120000}).json()
    assert farther["delivery_fee_vnd"] == 20000 and farther["steps"] == 2


def test_delivery_fee_api_applies_saved_zone_and_subtotal_threshold(client, tmp_zones):
    tmp_zones.update({"zones": [ZONE_POLYGON]})

    big = client.post("/api/delivery-fee", json={"lat": FAR_3KM_LAT, "lng": FAR_3KM_LNG, "subtotal_vnd": 500000}).json()
    assert big["ok"] is True and big["estimated"] is True
    assert big["in_zone"] is True and big["zone_free_applied"] is True and big["zone_name"] == "7군 남쪽"
    assert big["delivery_fee_vnd"] == 0
    assert big["reason"] == "지정 구역 '7군 남쪽' · 50만동 이상 무료 → 배달비 0동"

    small = client.post("/api/delivery-fee", json={"lat": FAR_3KM_LAT, "lng": FAR_3KM_LNG, "subtotal_vnd": 499999}).json()
    assert small["in_zone"] is True and small["zone_free_applied"] is False
    assert small["delivery_fee_vnd"] == 10000
    assert "500,000동 미만" in small["reason"]

    outside = client.post("/api/delivery-fee", json={"lat": 10.9, "lng": 106.8, "subtotal_vnd": 900000}).json()
    assert outside["in_zone"] is False and outside["delivery_fee_vnd"] > 0


def test_delivery_fee_api_geocodes_address_when_no_coords(client, tmp_zones, monkeypatch):
    calls = []

    def fake_geocode(address, timeout=4.0):
        calls.append(address)
        return {"lat": FAR_LAT, "lng": FAR_LNG, "display_name": "Test Ward, District 7, Ho Chi Minh City"}

    monkeypatch.setattr(delivery_fee, "geocode_address", fake_geocode)
    resp = client.post("/api/delivery-fee", json={"address": "  Phu My Hung test address  ", "subtotal_vnd": 120000})
    assert resp.status_code == 200
    data = resp.json()
    assert calls == ["Phu My Hung test address"]
    assert data["ok"] is True and data["estimated"] is True and data["source"] == "geocode"
    assert data["delivery_fee_vnd"] == 10000
    assert data["lat"] == FAR_LAT and data["lng"] == FAR_LNG
    assert data["display_name"] == "Test Ward, District 7, Ho Chi Minh City"
    assert data["address"] == "Phu My Hung test address"
    assert "3km 초과" in data["reason"]


def test_delivery_fee_api_coords_take_priority_over_address(client, tmp_zones, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("좌표가 있으면 지오코딩하지 않는다")

    monkeypatch.setattr(delivery_fee, "geocode_address", boom)
    data = client.post("/api/delivery-fee", json={"lat": NEAR_LAT, "lng": NEAR_LNG, "address": "somewhere", "subtotal_vnd": 120000}).json()
    assert data["ok"] is True and data["estimated"] is True and data["source"] == "coords" and data["delivery_fee_vnd"] == 0


def test_delivery_fee_api_geocode_failure_is_safe_fallback(client, tmp_zones, monkeypatch):
    monkeypatch.setattr(delivery_fee, "geocode_address", lambda address, timeout=4.0: None)
    resp = client.post("/api/delivery-fee", json={"address": "Happy Valley Block I, B-12-05", "subtotal_vnd": 120000})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["estimated"] is False and data["source"] == "none"
    assert data["delivery_fee_vnd"] == 0 and data["distance_km"] is None
    assert data["lat"] is None and data["lng"] is None
    assert "지도에서 위치를 직접 찍어" in data["reason"]
    assert data["policy_text"] == shop_policy.DELIVERY_FEE_TEXT

    # 주소도 좌표도 없어도 주문을 막지 않는 응답
    empty = client.post("/api/delivery-fee", json={"subtotal_vnd": 120000}).json()
    assert empty["ok"] is True and empty["estimated"] is False and empty["delivery_fee_vnd"] == 0

    # 좌표가 깨졌으면 주소로 시도
    seen = []
    monkeypatch.setattr(delivery_fee, "geocode_address", lambda address, timeout=4.0: seen.append(address) or None)
    broken = client.post("/api/delivery-fee", json={"lat": "bad", "lng": None, "address": "Happy Valley", "subtotal_vnd": 1}).json()
    assert broken["ok"] is True and broken["estimated"] is False and seen == ["Happy Valley"]


@pytest.mark.parametrize(
    "body",
    [
        {"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": -1},
        {"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": "많이"},
        {"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": True},
        {"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": 100.5},
        {"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": 900_000_000},
    ],
)
def test_delivery_fee_api_rejects_bad_subtotal(client, tmp_zones, body):
    resp = client.post("/api/delivery-fee", json=body)
    assert resp.status_code == 400 and resp.json()["code"] == "invalid_subtotal"


def test_delivery_fee_api_bad_json(client, tmp_zones):
    resp = client.post("/api/delivery-fee", content=b"oops", headers={"Content-Type": "application/json"})
    assert resp.status_code == 400 and resp.json()["code"] == "bad_json"
    resp = client.post("/api/delivery-fee", json=[1, 2, 3])
    assert resp.status_code == 400


def test_geocode_address_handles_network_error_and_uses_timeout(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        seen["ua"] = request.get_header("User-agent")
        raise OSError("network down")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    assert delivery_fee.geocode_address("Happy Valley Block I, Tan Phong") is None
    assert seen["timeout"] == 4.0
    assert "nominatim.openstreetmap.org/search" in seen["url"]
    assert "viewbox=" in seen["url"] and "countrycodes=vn" in seen["url"]
    assert seen["ua"] and "woori" in seen["ua"].lower()
    # 너무 짧은 주소는 외부 요청 없이 None
    assert delivery_fee.geocode_address("ab") is None


def test_geocode_address_simplifies_and_parses_nominatim_response(monkeypatch):
    queries = []

    class FakeResp:
        def __init__(self, payload):
            self._body = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
        queries.append(q)
        if len(queries) == 1:
            return FakeResp([])  # 원문 주소로는 못 찾음
        return FakeResp([{"lat": "10.7293345", "lon": "106.7070283", "display_name": "996, Nguyễn Văn Linh, Tân Hưng"}])

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000")
    assert result == {"lat": 10.729335, "lng": 106.707028, "display_name": "996, Nguyễn Văn Linh, Tân Hưng"}
    assert len(queries) == 2
    assert queries[0] == "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000"
    assert queries[1] == "996 Nguyễn Văn Linh, Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh"

    # 같은 주소는 캐시에서 바로 (외부 요청 없음)
    assert delivery_fee.geocode_address("996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000") == result
    assert len(queries) == 2


# ---------------------------------------------------------------------------
# 8. POST /api/orders — 좌표와 함께 오면 서버에서 배달비 재계산 · 합산
# ---------------------------------------------------------------------------

def _order_payload(**overrides):
    payload = json.loads(json.dumps(ORDER_BASE))
    payload.update(overrides)
    return payload


def test_order_with_coords_recalculates_fee_and_adds_to_total(client, tmp_store, tmp_zones):
    tmp_zones.update({"zones": []})  # 지정 구역 없음 상태
    resp = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG, delivery_fee_vnd=10000))
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["subtotal_vnd"] == 120000
    assert order["delivery_fee_vnd"] == 10000
    assert order["total_vnd"] == 130000
    assert order["delivery_lat"] == FAR_LAT and order["delivery_lng"] == FAR_LNG
    assert order["delivery_distance_km"] == pytest.approx(4.07, abs=0.01)
    assert order["delivery_fee_reason"] == "약국에서 약 4.07km · 3km 초과(2km당 10,000동) → 배달비 10,000동"

    # 고객 폴링·관리자 목록에도 저장
    polled = client.get(f"/api/orders/{order['order_id']}", params={"token": resp.json()["order_token"]}).json()["order"]
    assert polled["delivery_fee_vnd"] == 10000 and polled["total_vnd"] == 130000
    assert polled["delivery_fee_reason"] == order["delivery_fee_reason"]
    stored = tmp_store.get_order(order["order_id"])
    assert stored["delivery_fee_vnd"] == 10000 and stored["delivery_distance_km"] == pytest.approx(4.07, abs=0.01)


def test_order_ignores_client_fee_and_uses_server_calculation(client, tmp_store, tmp_zones):
    tmp_zones.update({"zones": []})
    # 클라이언트가 0동이라고 보내도 좌표가 있으면 서버가 다시 계산한 값으로 저장
    zero = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG, delivery_fee_vnd=0)).json()["order"]
    assert zero["delivery_fee_vnd"] == 10000 and zero["total_vnd"] == 130000

    # 클라이언트가 큰 금액을 보내도 서버 계산값이 우선
    inflated = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG, delivery_fee_vnd=99000)).json()["order"]
    assert inflated["delivery_fee_vnd"] == 10000 and inflated["total_vnd"] == 130000

    # 좌표 없이 보낸 배달비 값은 믿지 않는다 (좌표 없으면 0동, 약사 확인)
    no_coords = client.post("/api/orders", json=_order_payload(delivery_fee_vnd=50000)).json()["order"]
    assert no_coords["delivery_fee_vnd"] == 0 and no_coords["total_vnd"] == 120000
    assert no_coords["delivery_lat"] is None and no_coords["delivery_fee_reason"] == ""


def test_order_with_coords_inside_zone_and_subtotal_threshold(client, tmp_store, tmp_zones):
    tmp_zones.update({"zones": [ZONE_POLYGON]})

    # 구역 안 + 120,000동 (500,000동 미만) → 3km 초과 요금
    small = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_3KM_LAT, delivery_lng=FAR_3KM_LNG)).json()["order"]
    assert small["subtotal_vnd"] == 120000
    assert small["delivery_fee_vnd"] == 10000
    assert small["total_vnd"] == 130000
    assert "500,000동 미만" in small["delivery_fee_reason"]

    # 구역 안 + 510,000동 이상 → 무료
    big_resp = client.post("/api/orders", json=_order_payload(
        delivery_lat=FAR_3KM_LAT, delivery_lng=FAR_3KM_LNG,
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}],
    ))
    big = big_resp.json()["order"]
    assert big["subtotal_vnd"] == 510000
    assert big["delivery_fee_vnd"] == 0 and big["total_vnd"] == 510000
    assert big["delivery_fee_reason"] == "지정 구역 '7군 남쪽' · 50만동 이상 무료 → 배달비 0동"

    # 구역 밖 + 510,000동 → 요금 부과 (약 4.44km)
    out = client.post("/api/orders", json=_order_payload(
        delivery_lat=OUTSIDE_LAT, delivery_lng=OUTSIDE_LNG,
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}],
    )).json()["order"]
    assert out["delivery_fee_vnd"] == 10000 and out["total_vnd"] == 520000
    assert "3km 초과" in out["delivery_fee_reason"]


def test_order_within_3km_is_free_and_invalid_coords_fall_back_to_zero(client, tmp_store, tmp_zones):
    near = client.post("/api/orders", json=_order_payload(delivery_lat=NEAR_LAT, delivery_lng=NEAR_LNG)).json()["order"]
    assert near["delivery_fee_vnd"] == 0 and near["total_vnd"] == 120000
    assert near["delivery_distance_km"] < 0.1 and "3km 이내 무료배송" in near["delivery_fee_reason"]

    # 깨진 좌표(문자열·NaN·한쪽만) → 좌표 없음으로 보고 0동으로 접수 (주문은 막지 않는다)
    for bad in ({"delivery_lat": "abc", "delivery_lng": "def"}, {"delivery_lat": FAR_LAT}, {"delivery_lat": None, "delivery_lng": FAR_LNG}):
        order = client.post("/api/orders", json=_order_payload(**bad)).json()["order"]
        assert order["delivery_fee_vnd"] == 0 and order["total_vnd"] == 120000
        assert order["delivery_lat"] is None


def test_order_min_order_still_enforced_with_coords(client, tmp_store, tmp_zones):
    resp = client.post("/api/orders", json=_order_payload(
        delivery_lat=FAR_LAT, delivery_lng=FAR_LNG,
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    ))
    assert resp.status_code == 400 and resp.json()["code"] == "min_order"
    assert tmp_store.list_orders() == []


def test_order_response_and_admin_list_expose_delivery_fields(client, logged_in, tmp_store, tmp_zones):
    created = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG)).json()
    order_id = created["order_id"]
    listed = client.get("/api/admin/orders").json()["orders"]
    item = next(o for o in listed if o["order_id"] == order_id)
    assert item["delivery_fee_vnd"] == 10000
    assert item["delivery_lat"] == FAR_LAT and item["delivery_lng"] == FAR_LNG
    assert item["delivery_distance_km"] == pytest.approx(4.07, abs=0.01)
    assert "3km 초과" in item["delivery_fee_reason"]


def test_order_store_migrates_old_orders_db_and_saves_delivery_columns(tmp_path):
    """예전 스키마(배달 위치·거리·사유 열 없음)로 만든 orders.db 도 열을 더해 그대로 읽고 쓴다."""
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL UNIQUE, token TEXT NOT NULL,
            customer_name TEXT NOT NULL, phone TEXT NOT NULL, address TEXT NOT NULL,
            payment_method TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL, delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
            total_vnd INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE order_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL, status TEXT NOT NULL, at TEXT NOT NULL
        );
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method, note, items_json,
            subtotal_vnd, delivery_fee_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261220-001', 'tok', '예전 고객', '090 000 0000', '푸미흥', 'bank_transfer', '', '[]',
            120000, 0, 120000, 'completed', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
        INSERT INTO order_events (order_id, status, at) VALUES ('WR-20261220-001', 'pending', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db)
    try:
        old = store.get_order("WR-20261220-001")
        assert old is not None
        assert old["total_vnd"] == 120000
        assert old["delivery_lat"] is None and old["delivery_lng"] is None
        assert old["delivery_distance_km"] is None and old["delivery_fee_reason"] == ""

        validated = orders_mod.validate_order_payload(ORDER_BASE)
        new_order, _ = store.create_order(
            validated, 10000,
            {"lat": FAR_LAT, "lng": FAR_LNG, "distance_km": 4.072, "reason": "약국에서 약 4.07km · 3km 초과(2km당 10,000동) → 배달비 10,000동"},
        )
        assert new_order["subtotal_vnd"] == 120000 and new_order["delivery_fee_vnd"] == 10000
        assert new_order["total_vnd"] == 130000
        assert new_order["delivery_lat"] == FAR_LAT and new_order["delivery_distance_km"] == 4.072
        assert "3km 초과" in new_order["delivery_fee_reason"]
        assert store.get_order("WR-20261220-001")["total_vnd"] == 120000  # 예전 주문은 그대로
    finally:
        store.close()


def test_telegram_new_order_message_uses_new_policy_text_and_reason():
    order = {
        "order_id": "WR-20261221-009", "customer_name": "홍길동", "phone": "090 123 4567",
        "address": "Phu My Hung", "payment_label": "계좌이체", "delivery_fee_vnd": 10000,
        "total_vnd": 130000, "note": "", "created_at": "2026-12-21T10:00:00+07:00",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8, "line_total_vnd": 120000}],
    }
    msg = notifications.new_order_message(order)
    assert "배달비: 10,000동" in msg and "합계: 130,000동" in msg
    assert "그랩" not in msg
    assert "3km 이내 무료" in msg and "2km당 10,000동" in msg
    order["delivery_fee_reason"] = "약국에서 약 4.07km · 3km 초과(2km당 10,000동) → 배달비 10,000동"
    assert "3km 초과(2km당 10,000동)" in notifications.new_order_message(order)


# ---------------------------------------------------------------------------
# 9. 화면(HTML) — 🗺️ 배달 구역 설정(admin) · 지도 핀 배달비 계산(chat)
# ---------------------------------------------------------------------------

def test_admin_html_has_delivery_zone_map_and_exact_shop_origin(client):
    html = client.get("/admin").text
    assert "🗺️ 배달 구역 설정" in html
    assert "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" in html
    assert "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" in html
    assert 'id="zoneMap"' in html and "/api/admin/delivery-zones" in html
    assert "구역 그리기" in html and "구역 완료·저장" in html and "마지막 점 지우기" in html
    assert "bindTooltip" in html and "L.polygon" in html and "L.circle" in html and "dashArray" in html
    # 약국 기준점: 정확한 주소·좌표 (지도 마커, Google Maps 출발지)
    assert f'const SHOP_MAP_ORIGIN = "{SHOP_ADDRESS}";' in html
    assert "const SHOP_LAT = 10.729335;" in html and "const SHOP_LNG = 106.707028;" in html
    assert "3km 이내" in html and "500,000동 이상" in html and "2km당 10,000동" in html
    assert "그랩" not in html
    # 주문 카드: 배달 위치·거리·사유 표시
    assert "delivery_fee_reason" in html and "delivery_distance_km" in html and "지도에서 배달 위치 보기" in html
    # 내장 기본 무료구역 — 지도에 빨간 테두리로 표시, 삭제·복원 버튼
    assert "default-hcmc-500k" in html and "zoneRestoreDefaultBtn" in html and "기본 구역 복원" in html
    assert 'id="zoneDrawBtn"' in html and 'id="zoneFinishBtn"' in html and 'id="zoneName"' in html


def test_chat_html_has_pin_map_delivery_fee_calculation(client):
    html = client.get("/chat").text
    assert "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" in html and "leaflet.css" in html
    assert "📍 지도에서 위치 찍기 / 배달비 계산" in html
    assert 'id="openPinMap"' in html and 'id="pinModal"' in html and 'id="pinMap"' in html and "/api/delivery-fee" in html
    assert "delivery_lat" in html and "delivery_lng" in html and "delivery_fee_vnd" in html
    assert "const SHOP_LAT = 10.729335;" in html and "const SHOP_LNG = 106.707028;" in html
    assert "결제 예정 금액" in html
    assert "주소 입력·지도 핀으로 계산" in html
    assert "그랩" not in html and "3km 이상" not in html
    assert shop_policy.DELIVERY_FEE_TEXT in html  # DELIVERY_FEE_TEXT 상수·안내 문구
    assert "지정 구역 500,000동 이상 무료" in html


# ---------------------------------------------------------------------------
# 10. 내장 기본 무료구역 (빨간 테두리: 타오디엔·도심·7군·나베) — 저장 전 자동 적용
# ---------------------------------------------------------------------------

BEN_THANH = (10.7725, 106.6980)   # 1군 벤탄시장
THAO_DIEN = (10.8030, 106.7350)    # 2군 타오디엔
PHU_MY_HUNG = (10.7298, 106.7075)  # 푸미흥 (약국 근처)
DISTRICT7_SOUTH = (10.6950, 106.7200)  # 7군 남쪽 / 나베 방향
OUT_OF_ZONE = (10.9000, 106.8000)  # 호치민 동쪽 외곽 (기본 구역 밖)

EXPECTED_DEFAULT_POINTS = [
    [10.8125, 106.7340], [10.8060, 106.7435], [10.7830, 106.7565], [10.7680, 106.7680], [10.7420, 106.7540],
    [10.7395, 106.7455], [10.7200, 106.7470], [10.6920, 106.7395], [10.6740, 106.7260], [10.6730, 106.7090],
    [10.6960, 106.6880], [10.7250, 106.6675], [10.7530, 106.6620], [10.7740, 106.6660], [10.7850, 106.6820],
    [10.7935, 106.6965], [10.8045, 106.7160],
]


def expected_over_fee(distance_km_value: float) -> int:
    """정책 공식: 3km 이내 0동, 그 외 math.ceil((dist - 3.0) / 2.0) * 10,000동."""
    return 0 if distance_km_value <= 3.0 else math.ceil((distance_km_value - 3.0) / 2.0) * 10_000


def test_builtin_default_zone_is_the_red_border_polygon():
    assert delivery_fee.DEFAULT_ZONE_ID == "default-hcmc-500k"
    assert delivery_fee.DEFAULT_ZONE_NAME == "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"
    assert delivery_fee.DEFAULT_ZONE_POINTS == EXPECTED_DEFAULT_POINTS
    zones = delivery_fee.default_zones()
    assert len(zones) == 1
    zone = zones[0]
    assert zone["id"] == "default-hcmc-500k" and zone["type"] == "polygon"
    assert zone["name"] == "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"
    assert zone["min_order_vnd"] == 500000
    assert len(zone["points"]) == 17 and zone["points"] == EXPECTED_DEFAULT_POINTS
    # 기본 구역은 clean_zones 검증을 그대로 통과한다
    assert delivery_fee.clean_zones(zones) == zones
    # 시계 방향(부호 있는 면적 < 0, lat 을 y 로 본 경우)으로 닫힌 면
    pts = zone["points"]
    area2 = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
    assert area2 != 0


@pytest.mark.parametrize(
    "name, lat, lng, in_zone, beyond_3km",
    [
        ("벤탄시장", BEN_THANH[0], BEN_THANH[1], True, True),
        ("타오디엔", THAO_DIEN[0], THAO_DIEN[1], True, True),
        ("7군 남쪽", DISTRICT7_SOUTH[0], DISTRICT7_SOUTH[1], True, True),
        ("푸미흥", PHU_MY_HUNG[0], PHU_MY_HUNG[1], True, False),
        ("구역 밖", OUT_OF_ZONE[0], OUT_OF_ZONE[1], False, True),
    ],
)
def test_default_zone_rule_500k_or_more_free_under_500k_charged_by_formula(name, lat, lng, in_zone, beyond_3km):
    zones = delivery_fee.default_zones()
    dist = delivery_fee.distance_km(lat, lng)

    # 500,000동 이상: 구역 안이면 무료 (3km 이내는 금액과 관계없이 무료)
    big = delivery_fee.calculate_delivery_fee(lat, lng, 500_000, zones)
    assert big["in_zone"] is in_zone
    assert big["delivery_fee_vnd"] == (0 if in_zone else expected_over_fee(dist))
    if in_zone and beyond_3km:
        assert big["zone_free_applied"] is True and big["rule"] == "free_zone"
        assert big["zone_id"] == "default-hcmc-500k"
        assert big["zone_name"] == delivery_fee.DEFAULT_ZONE_NAME
        assert big["zone_min_order_vnd"] == 500000
        assert "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)" in big["reason"]
        assert "50만동 이상 무료 → 배달비 0동" in big["reason"]

    # 500,000동 미만: 3km 초과 구역 내 → ceil((dist-3)/2) * 10,000동 / 3km 이내 → 무료
    small = delivery_fee.calculate_delivery_fee(lat, lng, 499_999, zones)
    if in_zone and beyond_3km:
        assert small["rule"] == "zone_under_min" and small["zone_free_applied"] is False
        assert small["delivery_fee_vnd"] == expected_over_fee(dist)
        assert f"{expected_over_fee(dist):,}동" in small["reason"] and "500,000동 미만" in small["reason"]
    elif not beyond_3km:
        assert small["in_free_radius"] is True and small["delivery_fee_vnd"] == 0 and small["rule"] == "free_radius"
    else:
        assert small["rule"] == "over_radius" and small["delivery_fee_vnd"] == expected_over_fee(dist)


def test_default_zone_concrete_examples_ben_thanh_thao_dien_phu_my_hung():
    zones = delivery_fee.default_zones()

    # 1군 벤탄시장 (약 4.9km): 500,000동 이상 무료 / 미만 10,000동
    bt = delivery_fee.calculate_delivery_fee(*BEN_THANH, 500_000, zones)
    assert bt["in_zone"] is True and bt["delivery_fee_vnd"] == 0
    assert bt["distance_km"] == pytest.approx(4.90, abs=0.02)
    assert delivery_fee.calculate_delivery_fee(*BEN_THANH, 120_000, zones)["delivery_fee_vnd"] == 10_000
    assert delivery_fee.calculate_delivery_fee(*BEN_THANH, 499_999, zones)["delivery_fee_vnd"] == 10_000

    # 타오디엔 (약 8.7km): 500,000동 이상 무료 / 미만 30,000동 (ceil(5.74/2)=3)
    td = delivery_fee.calculate_delivery_fee(*THAO_DIEN, 500_000, zones)
    assert td["in_zone"] is True and td["delivery_fee_vnd"] == 0
    assert td["distance_km"] == pytest.approx(8.74, abs=0.05)
    assert delivery_fee.calculate_delivery_fee(*THAO_DIEN, 499_999, zones)["delivery_fee_vnd"] == 30_000
    assert delivery_fee.calculate_delivery_fee(*THAO_DIEN, 120_000, zones)["delivery_fee_vnd"] == 30_000

    # 푸미흥 (약국 근처, 3km 이내): 금액과 관계없이 무료 (규칙 1)
    pmh = delivery_fee.calculate_delivery_fee(*PHU_MY_HUNG, 0, zones)
    assert pmh["in_zone"] is True and pmh["in_free_radius"] is True
    assert pmh["delivery_fee_vnd"] == 0 and pmh["rule"] == "free_radius"

    # 구역 밖은 500,000동 이상이어도 3km 초과 요금 그대로
    out = delivery_fee.calculate_delivery_fee(*OUT_OF_ZONE, 900_000, zones)
    assert out["in_zone"] is False and out["delivery_fee_vnd"] == expected_over_fee(out["distance_km"]) > 0


def test_builtin_default_zone_applies_through_api_without_any_saved_zones(client, tmp_zones):
    assert tmp_zones.meta()["is_default"] is True  # 저장된 적 없음 → 내장 기본 구역

    # 벤탄시장: 500,000동 이상 무료, 미만 10,000동
    big = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert big["ok"] is True and big["estimated"] is True
    assert big["in_zone"] is True and big["zone_free_applied"] is True
    assert big["zone_id"] == "default-hcmc-500k" and big["zone_name"] == delivery_fee.DEFAULT_ZONE_NAME
    assert big["delivery_fee_vnd"] == 0 and big["zone_min_order_vnd"] == 500000
    assert "50만동 이상 무료 → 배달비 0동" in big["reason"]
    small = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 499999}).json()
    assert small["in_zone"] is True and small["zone_free_applied"] is False
    assert small["delivery_fee_vnd"] == expected_over_fee(small["distance_km"]) == 10000

    # 타오디엔: 500,000동 이상 무료, 미만 30,000동
    td_big = client.post("/api/delivery-fee", json={"lat": THAO_DIEN[0], "lng": THAO_DIEN[1], "subtotal_vnd": 500000}).json()
    td_small = client.post("/api/delivery-fee", json={"lat": THAO_DIEN[0], "lng": THAO_DIEN[1], "subtotal_vnd": 200000}).json()
    assert td_big["delivery_fee_vnd"] == 0 and td_big["in_zone"] is True
    assert td_small["delivery_fee_vnd"] == 30000 == expected_over_fee(td_small["distance_km"])

    # 푸미흥: 3km 이내 → 0동
    pmh = client.post("/api/delivery-fee", json={"lat": PHU_MY_HUNG[0], "lng": PHU_MY_HUNG[1], "subtotal_vnd": 120000}).json()
    assert pmh["delivery_fee_vnd"] == 0 and pmh["in_free_radius"] is True and pmh["in_zone"] is True


def test_default_zone_orders_and_deletion_changes_fee(client, tmp_store, tmp_zones):
    items_big = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}]  # 510,000동
    items_small = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}]   # 120,000동

    # 기본 구역 안(벤탄시장) + 510,000동 → 배달비 0동
    big = client.post("/api/orders", json=_order_payload(delivery_lat=BEN_THANH[0], delivery_lng=BEN_THANH[1], items=items_big)).json()["order"]
    assert big["subtotal_vnd"] == 510000 and big["delivery_fee_vnd"] == 0 and big["total_vnd"] == 510000
    assert big["delivery_fee_reason"] == "지정 구역 '기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)' · 50만동 이상 무료 → 배달비 0동"

    # 기본 구역 안(벤탄시장) + 120,000동 (미만) → 3km 초과 요금 10,000동 합산
    small = client.post("/api/orders", json=_order_payload(delivery_lat=BEN_THANH[0], delivery_lng=BEN_THANH[1], items=items_small)).json()["order"]
    assert small["delivery_fee_vnd"] == 10000 and small["total_vnd"] == 130000
    assert "500,000동 미만" in small["delivery_fee_reason"]

    # 기본 구역 안(타오디엔) + 120,000동 → 30,000동 합산
    td = client.post("/api/orders", json=_order_payload(delivery_lat=THAO_DIEN[0], delivery_lng=THAO_DIEN[1], items=items_small)).json()["order"]
    assert td["delivery_fee_vnd"] == 30000 and td["total_vnd"] == 150000

    # 사장님이 기본 구역을 삭제(빈 목록 저장)하면 벤탄시장도 3km 초과 요금만 적용
    tmp_zones.update({"zones": []})
    after = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert after["in_zone"] is False and after["delivery_fee_vnd"] == 10000
    order_after = client.post("/api/orders", json=_order_payload(delivery_lat=BEN_THANH[0], delivery_lng=BEN_THANH[1], items=items_big)).json()["order"]
    assert order_after["delivery_fee_vnd"] == 10000 and order_after["total_vnd"] == 520000

    # reset(저장 기록 없음) = 내장 기본 구역 다시 적용 → 510,000동 벤탄시장 무료
    tmp_zones.reset()
    again = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert again["in_zone"] is True and again["delivery_fee_vnd"] == 0 and again["zone_id"] == "default-hcmc-500k"


def test_admin_can_see_delete_and_restore_default_zone(client, logged_in, tmp_zones):
    default_id = delivery_fee.DEFAULT_ZONE_ID
    first = client.get("/api/admin/delivery-zones").json()
    assert first["is_default"] is True and [z["id"] for z in first["zones"]] == [default_id]
    assert first["zones"][0]["points"] == EXPECTED_DEFAULT_POINTS
    saved_default = first["default_zones"]

    # 지도에서 기본 구역을 삭제
    assert client.put("/api/admin/delivery-zones", json={"zones": []}).json()["zones"] == []
    # 지도에서 기본 구역을 다시 복원 (default_zones 를 그대로 PUT)
    restored = client.put("/api/admin/delivery-zones", json={"zones": saved_default}).json()
    assert [z["id"] for z in restored["zones"]] == [default_id]
    assert restored["zones"][0]["points"] == EXPECTED_DEFAULT_POINTS and restored["is_default"] is False
    # 복원된 기본 구역이 실제 배달비 계산에 적용된다
    calc = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert calc["delivery_fee_vnd"] == 0 and calc["zone_free_applied"] is True
