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


def expected_fee_for_km(distance_km_value: float) -> int:
    """정책 공식: 2.5km 이내 0동, 그 외 기본 30,000동 + 추가 2km당 10,000동."""
    if distance_km_value <= 2.5 + 1e-9:
        return 0
    steps = max(1, math.ceil((distance_km_value - 2.5) / 2.0 - 1e-9))
    return 30_000 + (steps - 1) * 10_000


def expected_steps_for_km(distance_km_value: float) -> int:
    if distance_km_value <= 2.5 + 1e-9:
        return 0
    return max(1, math.ceil((distance_km_value - 2.5) / 2.0 - 1e-9))


def estimated_road_km(lat: float, lng: float) -> float:
    """OSRM 실패 시 폴백(직선거리 * 1.4, 소수 셋째 자리 반올림)."""
    return round(delivery_fee.haversine_km(SHOP_LAT, SHOP_LNG, lat, lng) * delivery_fee.ROAD_DISTANCE_FACTOR, 3)


def _fake_urlopen_response(payload):
    class FakeResp:
        def __init__(self, data):
            self._body = json.dumps(data).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return FakeResp(payload)


# 약국에서 약 4.3km 남쪽 (2.5km 초과 ~ 4.5km 구간)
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
    "address_detail": "B-12-05",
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
    assert delivery_fee.FREE_RADIUS_KM == 2.5
    assert delivery_fee.ZONE_FREE_MIN_SUBTOTAL_VND == 500_000
    assert delivery_fee.BASE_FEE_VND == 30_000
    assert delivery_fee.STEP_FEE_VND == 10_000
    assert delivery_fee.STEP_KM == 2.0
    assert delivery_fee.MAX_DELIVERY_FEE_VND == 100_000
    assert delivery_fee.VINHOMES_GRAND_PARK_FEE_VND == 80_000
    assert delivery_fee.VINHOMES_GRAND_PARK_CENTER_LAT == 10.8430
    assert delivery_fee.VINHOMES_GRAND_PARK_CENTER_LNG == 106.8407
    assert delivery_fee.VINHOMES_GRAND_PARK_RADIUS_KM == 1.5
    assert delivery_fee.VINHOMES_GRAND_PARK_BOUNDS == (10.8300, 10.8560, 106.8280, 106.8560)
    assert delivery_fee.SPECIAL_ZONES == ()  # 특수 요금 구역 없음 — 모든 지역 단일 공식
    assert delivery_fee.ROAD_DISTANCE_FACTOR == 1.4
    assert delivery_fee.OSRM_TIMEOUT == 3.5
    assert delivery_fee.ROAD_DISTANCE_CACHE_TTL == 600.0
    assert delivery_fee.OSRM_ROUTE_URL == "https://router.project-osrm.org/route/v1/driving"


def test_policy_text_is_new_delivery_policy():
    text = shop_policy.DELIVERY_FEE_TEXT
    assert "호치민 전역 배달 가능" in text
    assert "2.5km 이내 무료" in text
    assert "지정 구역 500,000동 이상 무료" in text
    assert "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동" in text
    assert "그랩" not in text
    assert "그랩(Grab) 요금 기준" not in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "500,000동 이상이어도 무료배송" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "도로거리 2.5km 초과 시 기본 30,000동에 추가 2km당 10,000동씩 더해집니다" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "2.6~4.5km 30,000동" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "4.6~6.5km 40,000동" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "12.6~14.5km 80,000동" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "기본 30,000동 + 추가 2km당 10,000동" in shop_policy.POLICY_NOTE
    assert "빈홈 그랜드파크" in text and "80,000동" in text
    assert "최대 100,000동" in text
    assert "최대 100,000동" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "빈홈 그랜드파크(Vinhomes Grand Park)" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "80,000동" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "최대 100,000동" in shop_policy.POLICY_NOTE and "빈홈 그랜드파크" in shop_policy.POLICY_NOTE
    assert shop_policy.DELIVERY_MAX_FEE_VND == 100_000
    assert shop_policy.DELIVERY_VINHOMES_GRAND_PARK_FEE_VND == 80_000
    assert shop_policy.DELIVERY_BASE_FEE_VND == 30_000
    assert shop_policy.DELIVERY_FREE_RADIUS_KM == 2.5
    # Sunrise City · Sunrise Cityview 단지 통일 요금 문구
    assert "Sunrise City · Sunrise Cityview" in shop_policy.DELIVERY_FEE_POLICY_TEXT
    assert "Sunrise City · Sunrise Cityview" in shop_policy.POLICY_NOTE
    assert shop_policy.DELIVERY_SUNRISE_COMPLEX_FEE_VND == 30_000
    assert shop_policy.DELIVERY_SUNRISE_COMPLEX_FREE_MIN_VND == 500_000
    assert shop_policy.DELIVERY_SUNRISE_COMPLEX_TEXT == (
        "Sunrise City · Sunrise Cityview 동일 요금: 50만동 미만 30,000동 / 50만동 이상 무료"
    )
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
# 4. 배달비 규칙 — 2.5km 이내 무료 · 기본 30,000동 + 추가 2km당 10,000동 · 지정 구역 50만동
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "km, expected_fee, expected_steps",
    [
        (0.0, 0, 0),
        (0.5, 0, 0),
        (2.499, 0, 0),
        (2.5, 0, 0),            # 정확히 2.5km 까지 무료
        (2.50001, 30_000, 1),   # 2.51~4.5km = 30,000동
        (2.51, 30_000, 1),
        (3.0, 30_000, 1),
        (4.3, 30_000, 1),
        (4.5, 30_000, 1),
        (4.50001, 40_000, 2),   # 4.51~6.5km = 40,000동
        (4.51, 40_000, 2),
        (6.0, 40_000, 2),
        (6.5, 40_000, 2),
        (6.50001, 50_000, 3),   # 6.51~8.5km = 50,000동
        (6.51, 50_000, 3),
        (8.5, 50_000, 3),
        (8.50001, 60_000, 4),   # 8.51~10.5km = 60,000동
        (10.5, 60_000, 4),
        (10.50001, 70_000, 5),  # 10.51~12.5km = 70,000동
        (12.5, 70_000, 5),
        (12.51, 80_000, 6),     # 12.51~14.5km = 80,000동
        (14.5, 80_000, 6),
        (14.50001, 90_000, 7),
    ],
)
def test_fee_base_30k_plus_10k_per_2km_beyond_2_5km_with_ceil(km, expected_fee, expected_steps):
    lat, lng = point_at_km(km)
    result = delivery_fee.calculate_delivery_fee(lat, lng, 120_000, [])
    assert result["delivery_fee_vnd"] == expected_fee
    assert result["steps"] == expected_steps
    assert result["delivery_fee_vnd"] == expected_fee_for_km(delivery_fee.distance_km(lat, lng))
    assert result["straight_distance_km"] == result["distance_km"]
    assert result["distance_source"] == "straight"
    if km <= 2.5:
        assert result["in_free_radius"] is True and result["rule"] == "free_radius"
        assert "2.5km 이내 무료배송" in result["reason"] and "배달비 0동" in result["reason"]
    else:
        assert result["in_free_radius"] is False and result["rule"] == "over_radius"
        assert "2.5km 초과(기본 30,000동 + 추가 2km당 10,000동)" in result["reason"]
        assert f"배달비 {expected_fee:,}동" in result["reason"]
    assert result["free_radius_km"] == 2.5
    assert result["step_km"] == 2.0 and result["step_vnd"] == 10_000
    assert result["base_fee_vnd"] == 30_000


def test_fee_for_destination_4_3km_south_is_30000():
    result = delivery_fee.calculate_delivery_fee(FAR_LAT, FAR_LNG, 120_000, [])
    assert result["distance_km"] == pytest.approx(4.07, abs=0.01)
    assert result["delivery_fee_vnd"] == 30_000
    assert result["reason"] == "약국에서 약 4.07km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 30,000동"


@pytest.mark.parametrize(
    "road_km, expected_fee, expected_steps",
    [
        (0.0, 0, 0),
        (2.49, 0, 0),
        (2.5, 0, 0),
        (2.51, 30_000, 1),
        (4.5, 30_000, 1),
        (4.51, 40_000, 2),
        (6.5, 40_000, 2),
        (6.51, 50_000, 3),
        (8.5, 50_000, 3),
        (8.51, 60_000, 4),
        (10.5, 60_000, 4),
        (10.51, 70_000, 5),
        (12.5, 70_000, 5),
        (12.51, 80_000, 6),
        (14.36, 80_000, 6),
        (14.5, 80_000, 6),
        (14.51, 90_000, 7),
        (15.1, 90_000, 7),
    ],
)
def test_road_distance_argument_fee_table(road_km, expected_fee, expected_steps):
    lat, lng = point_at_km(2.0)  # 좌표 자체 거리와 무관하게 distance_km 인자로 계산한다
    result = delivery_fee.calculate_delivery_fee(
        lat, lng, 120_000, [], distance_km=road_km, distance_source="estimated_road"
    )
    assert result["distance_km"] == round(road_km, 3)
    assert result["distance_source"] == "estimated_road"
    assert result["delivery_fee_vnd"] == expected_fee
    assert result["steps"] == expected_steps


def test_road_distance_14_36km_reason_matches_new_formula_text():
    lat, lng = point_at_km(10.0)
    straight = round(delivery_fee.distance_km(lat, lng), 3)
    result = delivery_fee.calculate_delivery_fee(
        lat, lng, 120_000, [], distance_km=14.36, distance_source="osrm", straight_distance_km=straight
    )
    assert result["delivery_fee_vnd"] == 80_000 and result["steps"] == 6
    assert result["distance_km"] == 14.36 and result["straight_distance_km"] == straight
    assert result["distance_source"] == "osrm"
    assert result["reason"] == "도로거리 약 14.36km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 80,000동"
    assert result["over_radius_km"] == pytest.approx(11.86, abs=1e-6)
    assert result["base_fee_vnd"] == 30_000


def test_calculate_delivery_fee_rejects_invalid_distance_arguments():
    lat, lng = point_at_km(1.0)
    for bad in ("bad", -1, float("nan"), True):
        with pytest.raises(delivery_fee.DeliveryZoneError) as exc:
            delivery_fee.calculate_delivery_fee(lat, lng, 120_000, [], distance_km=bad)
        assert exc.value.code == "invalid_distance"
    with pytest.raises(delivery_fee.DeliveryZoneError) as exc:
        delivery_fee.calculate_delivery_fee(lat, lng, 120_000, [], straight_distance_km=-2)
    assert exc.value.code == "invalid_distance"



def test_zone_free_only_when_subtotal_at_least_500000():
    # 구역 안(약 3.56km, 2.5km 초과) + 500,000동 이상 → 무료
    big = delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 500_000, [ZONE_POLYGON])
    assert big["in_zone"] is True and big["zone_name"] == "7군 남쪽"
    assert big["zone_free_applied"] is True and big["rule"] == "free_zone"
    assert big["delivery_fee_vnd"] == 0 and big["steps"] == 0
    assert "지정 구역 '7군 남쪽'" in big["reason"] and "50만동 이상 무료 → 배달비 0동" in big["reason"]
    assert delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 1_000_000, [ZONE_POLYGON])["delivery_fee_vnd"] == 0

    # 구역 안이라도 500,000동 미만이고 2.5km 초과 → 2.5km 초과 요금 (직선 3.56km → 30,000동)
    small = delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 499_999, [ZONE_POLYGON])
    assert small["in_zone"] is True and small["zone_free_applied"] is False
    assert small["rule"] == "zone_under_min"
    assert small["delivery_fee_vnd"] == 30_000
    assert "500,000동 미만" in small["reason"] and "배달비 30,000동" in small["reason"]
    assert "2.5km 초과(기본 30,000동 + 추가 2km당 10,000동)" in small["reason"]
    assert delivery_fee.calculate_delivery_fee(FAR_3KM_LAT, FAR_3KM_LNG, 0, [ZONE_POLYGON])["delivery_fee_vnd"] == 30_000

    # 원(circle) 구역도 같은 규칙
    circle_big = delivery_fee.calculate_delivery_fee(10.705, 106.72, 600_000, [ZONE_CIRCLE])
    assert circle_big["in_zone"] is True and circle_big["delivery_fee_vnd"] == 0
    circle_small = delivery_fee.calculate_delivery_fee(10.705, 106.72, 300_000, [ZONE_CIRCLE])
    assert circle_small["in_zone"] is True and circle_small["delivery_fee_vnd"] == 30_000

    # 구역 밖은 금액이 커도 2.5km 초과 요금 그대로 (약 4.44km → 30,000동)
    outside = delivery_fee.calculate_delivery_fee(OUTSIDE_LAT, OUTSIDE_LNG, 900_000, [])
    assert outside["in_zone"] is False and outside["delivery_fee_vnd"] == 30_000 and outside["rule"] == "over_radius"
    outside2 = delivery_fee.calculate_delivery_fee(OUTSIDE_LAT, OUTSIDE_LNG, 900_000, [ZONE_POLYGON, ZONE_CIRCLE])
    assert outside2["in_zone"] is False and outside2["delivery_fee_vnd"] == 30_000

    # 2.5km 이내면 구역·금액과 관계없이 무료 (규칙 1이 먼저)
    near = delivery_fee.calculate_delivery_fee(NEAR_LAT, NEAR_LNG, 0, [])
    assert near["in_free_radius"] is True and near["delivery_fee_vnd"] == 0 and near["rule"] == "free_radius"


def test_calculate_delivery_fee_rejects_invalid_coords():
    with pytest.raises(delivery_fee.DeliveryZoneError):
        delivery_fee.calculate_delivery_fee("bad", 106.7, 120_000, [])


# ---------------------------------------------------------------------------
# 4-1. 도로 주행거리 — OSRM 호출 · 10분 캐시 · 실패 시 직선*1.4 폴백
# ---------------------------------------------------------------------------

def test_get_road_distance_km_uses_osrm_timeout_url_and_cache_key(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append({"url": request.full_url, "timeout": timeout, "ua": request.get_header("User-agent")})
        return _fake_urlopen_response({"code": "Ok", "routes": [{"distance": 14360.0}]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_road_distance_cache()
    lat, lng = 10.67, 106.80
    straight = delivery_fee.haversine_km(SHOP_LAT, SHOP_LNG, lat, lng)
    info = delivery_fee.get_road_distance_info(lat, lng)
    assert info == {"distance_km": 14.36, "source": "osrm", "straight_distance_km": round(straight, 3)}
    assert delivery_fee.get_road_distance_km(lat, lng) == 14.36
    assert len(calls) == 1  # 두 번째는 캐시
    assert calls[0]["url"] == (
        "https://router.project-osrm.org/route/v1/driving/106.707028,10.729335;106.8,10.67?overview=false"
    )
    assert calls[0]["timeout"] == 3.5
    assert calls[0]["ua"] and "woori" in calls[0]["ua"].lower()
    # (round(lat,4), round(lng,4)) 가 같은 좌표는 같은 캐시 키
    assert delivery_fee.get_road_distance_km(10.67004, 106.80004) == 14.36
    assert len(calls) == 1
    # 넷째 자리가 달라지면 새로 조회
    delivery_fee.get_road_distance_km(10.6704, 106.80)
    assert len(calls) == 2


def test_road_distance_cache_expires_after_10_minutes(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(delivery_fee.time, "time", lambda: clock[0])
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        return _fake_urlopen_response({"code": "Ok", "routes": [{"distance": 5000.0}]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_road_distance_cache()
    delivery_fee.get_road_distance_km(10.67, 106.80)
    clock[0] += 599.0
    delivery_fee.get_road_distance_km(10.67, 106.80)
    assert len(calls) == 1
    clock[0] += 2.0
    delivery_fee.get_road_distance_km(10.67, 106.80)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"code": "NoRoute", "routes": []},
        {"code": "Ok", "routes": []},
        {"code": "Ok", "routes": [{"distance": "bad"}]},
        {"code": "Ok", "routes": [{"distance": -5}]},
        {"code": "Ok", "routes": [{"distance": True}]},
        {"message": "unexpected"},
    ],
)
def test_get_road_distance_km_falls_back_when_osrm_response_is_unusable(payload, monkeypatch):
    monkeypatch.setattr(
        delivery_fee.urllib.request, "urlopen", lambda request, timeout=None: _fake_urlopen_response(payload)
    )
    delivery_fee.clear_road_distance_cache()
    lat, lng = 10.67, 106.80
    straight = delivery_fee.haversine_km(SHOP_LAT, SHOP_LNG, lat, lng)
    info = delivery_fee.get_road_distance_info(lat, lng)
    assert info["source"] == "estimated_road"
    assert info["distance_km"] == round(straight * 1.4, 3)
    assert info["straight_distance_km"] == round(straight, 3)
    assert delivery_fee.get_road_distance_km(lat, lng) == round(straight * 1.4, 3)


@pytest.mark.parametrize("exc", [OSError("network down"), TimeoutError("timed out")])
def test_get_road_distance_km_falls_back_on_network_error_or_timeout(exc, monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["timeout"] = timeout
        raise exc

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_road_distance_cache()
    lat, lng = 10.7725, 106.6980
    straight = delivery_fee.haversine_km(SHOP_LAT, SHOP_LNG, lat, lng)
    info = delivery_fee.get_road_distance_info(lat, lng)
    assert info["source"] == "estimated_road"
    assert info["distance_km"] == round(straight * 1.4, 3)
    assert seen["timeout"] == 3.5


def test_get_road_distance_km_rejects_invalid_coords():
    with pytest.raises(delivery_fee.DeliveryZoneError) as exc:
        delivery_fee.get_road_distance_km("bad", 106.7)
    assert exc.value.code == "invalid_coords"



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
        estella = delivery_fee.match_landmark("에스테라 하이츠")
        assert estella is not None and estella["lat"] == 10.8018 and estella["lng"] == 106.7484
        assert delivery_fee.find_zone(10.8018, 106.7484, delivery_fee.DEFAULT_DELIVERY_FREE_ZONES) is not None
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
    assert data["policy"]["free_radius_km"] == 2.5
    assert data["policy"]["zone_free_min_subtotal_vnd"] == 500000
    assert data["policy"]["base_fee_vnd"] == 30000
    assert data["policy"]["over_radius_step_km"] == 2.0
    assert data["policy"]["over_radius_step_vnd"] == 10000
    assert data["policy"]["road_distance_factor"] == 1.4
    assert "호치민 전역" in data["policy"]["text"]
    assert "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동" in data["policy"]["text"]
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

def test_delivery_fee_api_by_coords_2_5km_boundary(client, tmp_zones):
    tmp_zones.update({"zones": []})  # 지정 구역 없음 상태에서 2.5km 초과 요금만 확인
    # 오프라인 단위테스트 → OSRM 실패로 직선거리 * 1.4 폴백
    near = client.post("/api/delivery-fee", json={"lat": NEAR_LAT, "lng": NEAR_LNG, "subtotal_vnd": 120000})
    assert near.status_code == 200
    data = near.json()
    assert data["ok"] is True and data["estimated"] is True and data["source"] == "coords"
    assert data["delivery_fee_vnd"] == 0 and data["in_free_radius"] is True
    assert data["lat"] == NEAR_LAT and data["lng"] == NEAR_LNG
    assert "2.5km 이내 무료배송 → 배달비 0동" in data["reason"]
    assert data["free_radius_km"] == 2.5
    assert data["distance_source"] == "estimated_road"
    assert data["straight_distance_km"] == pytest.approx(delivery_fee.distance_km(NEAR_LAT, NEAR_LNG), abs=0.002)
    assert data["distance_km"] == pytest.approx(data["straight_distance_km"] * 1.4, abs=0.002)

    # 직선 약 4.07km → 도로 추정 5.70km (4.51~6.5km) → 40,000동
    far = client.post("/api/delivery-fee", json={"lat": FAR_LAT, "lng": FAR_LNG, "subtotal_vnd": 120000}).json()
    assert far["ok"] is True and far["estimated"] is True
    assert far["distance_source"] == "estimated_road"
    assert far["straight_distance_km"] == pytest.approx(4.07, abs=0.01)
    assert far["distance_km"] == pytest.approx(5.70, abs=0.01)
    assert far["delivery_fee_vnd"] == 40000 and far["in_free_radius"] is False and far["in_zone"] is False
    assert far["reason"] == "도로거리 약 5.7km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 40,000동"
    assert far["steps"] == 2 and far["over_radius_step_vnd"] == 10000 and far["over_radius_step_km"] == 2.0
    assert far["base_fee_vnd"] == 30000

    # 직선 5.05km → 도로 추정 7.07km (6.51~8.5km) → 50,000동
    lat, lng = point_at_km(5.05)
    farther = client.post("/api/delivery-fee", json={"lat": lat, "lng": lng, "subtotal_vnd": 120000}).json()
    assert farther["delivery_fee_vnd"] == expected_fee_for_km(estimated_road_km(lat, lng)) == 50000
    assert farther["steps"] == 3


def test_delivery_fee_api_uses_osrm_road_distance_when_available(client, tmp_zones, monkeypatch):
    tmp_zones.update({"zones": []})
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        return _fake_urlopen_response({"code": "Ok", "routes": [{"distance": 14360.0}]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_road_distance_cache()
    resp = client.post("/api/delivery-fee", json={"lat": 10.67, "lng": 106.80, "subtotal_vnd": 120000})
    data = resp.json()
    assert resp.status_code == 200 and data["ok"] is True and data["estimated"] is True
    assert calls == [
        "https://router.project-osrm.org/route/v1/driving/106.707028,10.729335;106.8,10.67?overview=false"
    ]
    assert data["distance_source"] == "osrm"
    assert data["distance_km"] == 14.36
    assert data["straight_distance_km"] == pytest.approx(delivery_fee.distance_km(10.67, 106.80), abs=0.002)
    assert data["delivery_fee_vnd"] == 80000 and data["steps"] == 6
    assert data["reason"] == "도로거리 약 14.36km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 80,000동"
    # 같은 반올림 좌표는 캐시에서 (외부 호출 없음)
    again = client.post("/api/delivery-fee", json={"lat": 10.67001, "lng": 106.80001, "subtotal_vnd": 120000}).json()
    assert again["distance_source"] == "osrm" and again["distance_km"] == 14.36
    assert len(calls) == 1


def test_delivery_fee_api_applies_saved_zone_and_subtotal_threshold(client, tmp_zones):
    tmp_zones.update({"zones": [ZONE_POLYGON]})

    big = client.post("/api/delivery-fee", json={"lat": FAR_3KM_LAT, "lng": FAR_3KM_LNG, "subtotal_vnd": 500000}).json()
    assert big["ok"] is True and big["estimated"] is True
    assert big["in_zone"] is True and big["zone_free_applied"] is True and big["zone_name"] == "7군 남쪽"
    assert big["delivery_fee_vnd"] == 0
    assert big["reason"] == "지정 구역 '7군 남쪽' · 50만동 이상 무료 → 배달비 0동"

    # 직선 3.56km → 도로 추정 4.98km (4.51~6.5km) → 40,000동
    small = client.post("/api/delivery-fee", json={"lat": FAR_3KM_LAT, "lng": FAR_3KM_LNG, "subtotal_vnd": 499999}).json()
    assert small["in_zone"] is True and small["zone_free_applied"] is False
    assert small["distance_km"] == pytest.approx(4.98, abs=0.01)
    assert small["delivery_fee_vnd"] == expected_fee_for_km(estimated_road_km(FAR_3KM_LAT, FAR_3KM_LNG)) == 40000
    assert "500,000동 미만" in small["reason"]
    assert "2.5km 초과(기본 30,000동 + 추가 2km당 10,000동)" in small["reason"]

    outside = client.post("/api/delivery-fee", json={"lat": 10.9, "lng": 106.8, "subtotal_vnd": 900000}).json()
    assert outside["in_zone"] is False and outside["delivery_fee_vnd"] == expected_fee_for_km(estimated_road_km(10.9, 106.8)) > 0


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
    assert data["delivery_fee_vnd"] == 40000
    assert data["distance_source"] == "estimated_road"
    assert data["lat"] == FAR_LAT and data["lng"] == FAR_LNG
    assert data["display_name"] == "Test Ward, District 7, Ho Chi Minh City"
    assert data["address"] == "Phu My Hung test address"
    assert "2.5km 초과" in data["reason"]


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
    assert data["straight_distance_km"] is None and data["distance_source"] == "none"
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
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append({
            "url": request.full_url,
            "timeout": timeout,
            "ua": request.get_header("User-agent"),
        })
        raise OSError("network down")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    # 내장 사전에 없는 주소 — Nominatim(원문 1회) → Photon(폴백 1회) 순서로 시도하고 둘 다 실패하면 None
    assert delivery_fee.geocode_address("123 Lê Lợi, Quận 1") is None
    assert len(seen) == 2
    assert seen[0]["timeout"] == 4.0
    assert "nominatim.openstreetmap.org/search" in seen[0]["url"]
    assert "viewbox=" in seen[0]["url"] and "countrycodes=vn" in seen[0]["url"]
    assert seen[0]["ua"] and "woori" in seen[0]["ua"].lower()
    # 3단계 Photon 폴백: q=원문 그대로, 약국 좌표 바이어스, limit=5
    assert "photon.komoot.io/api" in seen[1]["url"]
    photon_qs = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[1]["url"]).query)
    assert photon_qs["q"] == ["123 Lê Lợi, Quận 1"] and "Ho Chi Minh" not in photon_qs["q"][0]
    assert photon_qs["lat"] == [str(delivery_fee.SHOP_LAT)] and photon_qs["lon"] == [str(delivery_fee.SHOP_LNG)]
    assert photon_qs["limit"] == ["5"] and seen[1]["timeout"] == 4.0
    # 너무 짧은 주소는 외부 요청 없이 None
    assert delivery_fee.geocode_address("ab") is None
    assert len(seen) == 2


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
        assert "nominatim.openstreetmap.org" in url  # Nominatim 이 찾으면 Photon 폴백은 안 탄다
        if len(queries) == 1:
            return FakeResp([])  # 원문 주소로는 못 찾음
        return FakeResp([{"lat": "10.7293345", "lon": "106.7070283", "display_name": "996, Nguyễn Văn Linh, Tân Hưng"}])

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000")
    assert result == {"lat": 10.729335, "lng": 106.707028, "display_name": "996, Nguyễn Văn Linh, Tân Hưng", "source": "nominatim"}
    assert len(queries) == 2
    assert queries[0] == "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000"
    assert queries[1] == "996 Nguyễn Văn Linh, Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh"

    # 같은 주소는 캐시에서 바로 (외부 요청 없음)
    assert delivery_fee.geocode_address("996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000") == result
    assert len(queries) == 2


def _no_network(monkeypatch):
    def boom(request, timeout=None):
        raise AssertionError("내장 사전에서 찾으면 외부 요청을 하지 않는다")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", boom)
    delivery_fee.clear_geocode_cache()


@pytest.mark.parametrize(
    "query, expected_lat, expected_lng, expected_text",
    [
        ("sunrise city view", 10.7457, 106.7014, "Sunrise Cityview"),
        ("Sunrise City View", 10.7457, 106.7014, "Sunrise Cityview"),
        ("sunrise cityview", 10.7457, 106.7014, "Sunrise Cityview"),
        ("선라이즈 시티뷰", 10.7457, 106.7014, "Sunrise Cityview"),
        ("sunrise city", 10.7393, 106.7001, "Sunrise City,"),
        ("선라이즈 시티", 10.7393, 106.7001, "Sunrise City,"),
        ("sunrise riverside", 10.6975, 106.7060, "Sunrise Riverside, Phước Kiển, Nhà Bè"),
        ("Sunrise Riverside", 10.6975, 106.7060, "Sunrise Riverside, Phước Kiển, Nhà Bè"),
        ("선라이즈 리버사이드", 10.6975, 106.7060, "Sunrise Riverside, Phước Kiển, Nhà Bè"),
        ("Sunrise Riverside Block A 1205", 10.6975, 106.7060, "Sunrise Riverside"),
        ("Happy Valley", 10.7294, 106.7135, "Happy Valley"),
        ("Happy Valley Block A", 10.7297, 106.7145, "Happy Valley Block A"),
        ("Happy Valley A", 10.7297, 106.7145, "Happy Valley Block A"),
        ("Happy Valley Block B", 10.7289, 106.7140, "Happy Valley Block B"),
        ("Happy Valley B", 10.7289, 106.7140, "Happy Valley Block B"),
        ("Happy Valley Block C", 10.7289, 106.7128, "Happy Valley Block C"),
        ("Happy Valley C", 10.7289, 106.7128, "Happy Valley Block C"),
        ("Happy Valley Block H", 10.7299, 106.7141, "Happy Valley Block H"),
        ("Happy Valley H", 10.7299, 106.7141, "Happy Valley Block H"),
        ("Happy Valley Block I", 10.7299, 106.7131, "Happy Valley Block I"),
        ("Happy Valley I", 10.7299, 106.7131, "Happy Valley Block I"),
        ("Happy Valley Block I, B-12-05", 10.7299, 106.7131, "Happy Valley Block I"),
        ("Happy Valley Block K", 10.7299, 106.7125, "Happy Valley Block K"),
        ("Happy Valley K", 10.7299, 106.7125, "Happy Valley Block K"),
        ("Happy Valley Block M", 10.7310, 106.7133, "Happy Valley Block M"),
        ("Happy Valley M", 10.7310, 106.7133, "Happy Valley Block M"),
        ("Happy Valley Block N", 10.7308, 106.7124, "Happy Valley Block N"),
        ("Happy Valley N", 10.7308, 106.7124, "Happy Valley Block N"),
        ("Happy Valley Block P", 10.7316, 106.7121, "Happy Valley Block P"),
        ("Happy Valley P", 10.7316, 106.7121, "Happy Valley Block P"),
        ("Happy Valley Gate R15", 10.7304, 106.7121, "Happy Valley Gate R15"),
        ("Happy Valley R15", 10.7304, 106.7121, "Happy Valley Gate R15"),
        ("Happy Valley Gate R18", 10.7293, 106.7121, "Happy Valley Gate R18"),
        ("Happy Valley R18", 10.7293, 106.7121, "Happy Valley Gate R18"),
        ("해피밸리 A동", 10.7297, 106.7145, "Happy Valley Block A"),
        ("해피밸리 A", 10.7297, 106.7145, "Happy Valley Block A"),
        ("해피밸리A동 1205호", 10.7297, 106.7145, "Happy Valley Block A"),
        ("해피밸리 K동", 10.7299, 106.7125, "Happy Valley Block K"),
        ("해피밸리 K", 10.7299, 106.7125, "Happy Valley Block K"),
        ("해피밸리 P동", 10.7316, 106.7121, "Happy Valley Block P"),
        ("해피밸리 P", 10.7316, 106.7121, "Happy Valley Block P"),
        ("해피밸리 R15", 10.7304, 106.7121, "Happy Valley Gate R15"),
        ("해피밸리 R18", 10.7293, 106.7121, "Happy Valley Gate R18"),
        ("Sunrise Cityview Block A 1205", 10.7457, 106.7014, "Sunrise Cityview"),
        ("Sunrise Cityview Block B 1205호", 10.7457, 106.7014, "Sunrise Cityview"),
        ("Sunrise Cityview B1205", 10.7457, 106.7014, "Sunrise Cityview"),
        ("sunrise city view B동 1002호", 10.7457, 106.7014, "Sunrise Cityview"),
        ("Sky Garden 3 R1-502", 10.7312, 106.7076, "Sky Garden"),
        ("해피밸리 B동 1205호", 10.7289, 106.7140, "Happy Valley Block B"),
        ("해피밸리B동1205호", 10.7289, 106.7140, "Happy Valley Block B"),
        ("Căn hộ Sunrise City View Tầng 12", 10.7457, 106.7014, "Sunrise Cityview"),
        ("푸미흥 Happy Valley Block I, B-12-05, Quận 7", 10.7299, 106.7131, "Happy Valley Block I"),
        ("해피밸리 I동", 10.7299, 106.7131, "Happy Valley Block I"),
        ("Scenic Valley", 10.7308, 106.7175, "Scenic Valley"),
        ("Scenic Valley 2 Block B", 10.7310, 106.7191, "Scenic Valley 2 Block B"),
        ("시닉밸리", 10.7308, 106.7175, "Scenic Valley"),
        ("Sky Garden", 10.7312, 106.7076, "Sky Garden"),
        ("Midtown", 10.7248, 106.7285, "Midtown"),
        ("Crescent Mall", 10.7291, 106.7191, "Crescent Mall"),
        ("SC VivoCity", 10.7302, 106.7037, "SC VivoCity"),
        ("비보시티", 10.7302, 106.7037, "SC VivoCity"),
        ("Lotte Mart Quận 7", 10.7412, 106.7019, "Lotte Mart"),
        ("롯데마트", 10.7412, 106.7019, "Lotte Mart"),
        ("Landmark 81", 10.7951, 106.7219, "Landmark 81"),
        ("랜드마크81", 10.7951, 106.7219, "Landmark 81"),
        ("Vinhomes Central Park", 10.7951, 106.7219, "Central Park"),
        ("Vinhomes Grand Park", 10.8430, 106.8407, "Vinhomes Grand Park"),
        ("Vinhomes Grand Park, Long Bình, Thủ Đức", 10.8430, 106.8407, "Vinhomes Grand Park"),
        ("빈홈 그랜드파크", 10.8430, 106.8407, "Vinhomes Grand Park"),
        ("빈홈그랜드파크 101동", 10.8430, 106.8407, "Vinhomes Grand Park"),
        ("Masteri Thao Dien", 10.8023, 106.7412, "Masteri"),
        ("Materi thao dien tower5", 10.8028, 106.7424, "Masteri Thảo Điền - T5"),
        ("Masteri Thao Dien Tower 5", 10.8028, 106.7424, "Masteri Thảo Điền - T5"),
        ("Estella", 10.8018, 106.7484, "Estella"),
        ("에스텔라", 10.8018, 106.7484, "Estella"),
        ("The Vista", 10.8026, 106.7524, "The Vista"),
        ("Diamond Island", 10.7810, 106.7453, "Diamond Island"),
        ("Sala", 10.7720, 106.7240, "Sala"),
        ("Saigon Pearl", 10.7905, 106.7186, "Saigon Pearl"),
        # 광역 지명 '푸미흥' 은 단독(호치민·7군 같은 한정어 포함) 검색일 때만
        ("Phú Mỹ Hưng", 10.7293, 106.7070, "Phú Mỹ Hưng"),
        ("푸미흥", 10.7293, 106.7070, "Phú Mỹ Hưng"),
        ("푸미흥 7군", 10.7293, 106.7070, "Phú Mỹ Hưng"),
        ("Phu My Hung, Quận 7, Hồ Chí Minh", 10.7293, 106.7070, "Phú Mỹ Hưng"),
    ],
)
def test_geocode_address_matches_built_in_hcmc_landmarks_without_network(
    monkeypatch, query, expected_lat, expected_lng, expected_text
):
    _no_network(monkeypatch)
    result = delivery_fee.geocode_address(query)
    assert result is not None, query
    assert result["source"] == "landmark"
    assert result["lat"] == expected_lat and result["lng"] == expected_lng
    assert expected_text in result["display_name"]
    # 같은 지명은 캐시에서 바로
    assert delivery_fee.geocode_address(query) == result


def test_landmark_longest_key_first_and_standalone_rules():
    # 'sunrise city view' 가 'sunrise city' 보다 먼저 잡힌다
    assert delivery_fee.match_landmark("Sunrise City View, Quận 7")["lat"] == 10.7457
    assert delivery_fee.match_landmark("Sunrise City, Quận 7")["lat"] == 10.7393
    assert delivery_fee.match_landmark("Sunrise Riverside, Nhà Bè")["lat"] == 10.6975
    assert delivery_fee.match_landmark("선라이즈 리버사이드")["lat"] == 10.6975
    # 구체 주소가 붙은 '푸미흥' 은 광역 지명으로 먹지 않고 Nominatim/Photon 에 맡긴다
    assert delivery_fee.match_landmark("Phu My Hung, Tân Phong") is None
    assert delivery_fee.match_landmark("푸미흥 996 Nguyễn Văn Linh") is None


def test_happy_valley_blocks_have_explicit_landmark_coords():
    # GrabMaps 해피밸리 전체 동 위치 사진 핀 — 모든 블럭·동·게이트 좌표를 명시한다
    expected_blocks = {
        "a": (10.7297, 106.7145),
        "b": (10.7289, 106.7140),
        "c": (10.7289, 106.7128),
        "h": (10.7299, 106.7141),
        "i": (10.7299, 106.7131),
        "k": (10.7299, 106.7125),
        "m": (10.7310, 106.7133),
        "n": (10.7308, 106.7124),
        "p": (10.7316, 106.7121),
    }
    for letter, (lat, lng) in expected_blocks.items():
        for key in (
            f"happy valley block {letter}",
            f"happy valley {letter}",
            f"해피밸리 {letter}동",
            f"해피밸리 {letter}",
        ):
            assert delivery_fee.HCMC_LANDMARK_COORDS[key][:2] == (lat, lng), key
        # 영문/한글 주소 매칭도 해당 블럭 좌표를 돌려준다
        for query in (
            f"Happy Valley Block {letter.upper()} 1205",
            f"Happy Valley {letter.upper()}, Quận 7",
            f"해피밸리 {letter.upper()}동 1205호",
            f"해피밸리{letter.upper()}동1205호",
        ):
            hit = delivery_fee.match_landmark(query)
            assert hit is not None, query
            assert hit["lat"] == lat and hit["lng"] == lng, query
            assert f"Block {letter.upper()}" in hit["display_name"], query

    # 게이트 R15 · R18
    for key, (lat, lng) in {
        "happy valley gate r15": (10.7304, 106.7121),
        "happy valley r15": (10.7304, 106.7121),
        "해피밸리 r15": (10.7304, 106.7121),
        "happy valley gate r18": (10.7293, 106.7121),
        "happy valley r18": (10.7293, 106.7121),
        "해피밸리 r18": (10.7293, 106.7121),
    }.items():
        assert delivery_fee.HCMC_LANDMARK_COORDS[key][:2] == (lat, lng), key
    hit_r15 = delivery_fee.match_landmark("Happy Valley Gate R15")
    assert hit_r15["lat"] == 10.7304 and hit_r15["lng"] == 106.7121
    assert "Gate R15" in hit_r15["display_name"]
    hit_r18 = delivery_fee.match_landmark("해피밸리 R18")
    assert hit_r18["lat"] == 10.7293 and hit_r18["lng"] == 106.7121
    assert "Gate R18" in hit_r18["display_name"]

    hit_i = delivery_fee.match_landmark("Happy Valley Block I, B-12-05")
    assert hit_i["lat"] == 10.7299 and hit_i["lng"] == 106.7131
    assert "Block I" in hit_i["display_name"]
    hit_a = delivery_fee.match_landmark("Happy Valley Block A 1205")
    assert hit_a["lat"] == 10.7297 and hit_a["lng"] == 106.7145
    assert "Block A" in hit_a["display_name"]
    hit_a_ko = delivery_fee.match_landmark("해피밸리 A동")
    assert hit_a_ko["lat"] == 10.7297 and hit_a_ko["lng"] == 106.7145
    # 동을 지정하지 않은 'Happy Valley' 는 단지 중앙 좌표
    center = delivery_fee.match_landmark("Happy Valley")
    assert center["lat"] == 10.7294 and center["lng"] == 106.7135
    center_ko = delivery_fee.match_landmark("해피밸리")
    assert center_ko["lat"] == 10.7294 and center_ko["lng"] == 106.7135
    # '호치민 7군' 같은 광역어만으로는 사전에 걸리지 않는다
    assert delivery_fee.match_landmark("호치민 7군") is None
    assert delivery_fee.match_landmark("Ho Chi Minh, Quận 7") is None
    # 라틴 키는 단어 경계로만 ('sala' 가 'salad' 에 걸리지 않게)
    assert delivery_fee.match_landmark("salad shop") is None
    assert delivery_fee.match_landmark("Sala Urban Area")["source"] == "landmark"
    # 베트남어 악센트·대소문자·구두점은 무시하고 비교
    assert delivery_fee.match_landmark("HAPPY-VALLEY!")["lat"] == 10.7294
    assert delivery_fee.match_landmark("Phú Mỹ Hưng, Tân Hưng") is None


@pytest.mark.parametrize(
    "query, expected_core",
    [
        ("Sunrise Cityview Block A 1205", "Sunrise Cityview"),
        ("Sunrise Cityview Block B 1205호", "Sunrise Cityview"),
        ("Happy Valley Block I, B-12-05", "Happy Valley"),
        ("Sky Garden 3 R1-502", "Sky Garden 3"),
        ("sunrise city view B동 1002호", "sunrise city view"),
        ("Căn hộ Sunrise City View Tầng 12, Lầu 3", "Sunrise City View"),
        ("Chung cư Q7 Boulevard Block B 1205호", "Chung cư Q7 Boulevard"),
    ],
)
def test_strip_building_tokens_keeps_core_apartment_name(query, expected_core):
    assert delivery_fee.strip_building_tokens(query) == expected_core


def test_geocode_address_retries_with_core_name_after_stripping_unit_tokens(monkeypatch):
    """사전에 없는 아파트도 동·호수·블럭 토큰을 걷어낸 핵심 이름으로 Nominatim/Photon 재검색."""
    seen = []

    class FakeResp:
        def __init__(self, payload):
            self._body = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    feature = {
        "geometry": {"type": "Point", "coordinates": [106.733364, 10.708186]},
        "properties": {
            "name": "Chung cư Q7 Boulevard", "district": "Tân Mỹ",
            "city": "Thành phố Hồ Chí Minh", "country": "Việt Nam",
            "osm_key": "landuse", "osm_value": "residential",
        },
    }

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
        seen.append(("nominatim" if "nominatim" in url else "photon", q))
        if "nominatim" in url:
            return FakeResp([])  # Nominatim 은 원문·핵심 이름 모두 못 찾음
        if "Block" in q or "1205" in q:
            return FakeResp([])  # Photon 도 원문(동·호수 포함)으로는 못 찾음
        return FakeResp({"features": [feature]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chung cư Q7 Boulevard Block B 1205호")
    assert result is not None and result["source"] == "photon"
    assert result["lat"] == 10.708186 and result["lng"] == 106.733364
    # Nominatim: 원문 → 핵심 이름 순으로 시도, Photon: 원문은 실패하고 핵심 이름에서 찾음
    nominatim_qs = [q for kind, q in seen if kind == "nominatim"]
    photon_qs = [q for kind, q in seen if kind == "photon"]
    assert nominatim_qs == ["Chung cư Q7 Boulevard Block B 1205호", "Chung cư Q7 Boulevard"]
    assert photon_qs == ["Chung cư Q7 Boulevard Block B 1205호", "Chung cư Q7 Boulevard"]


def test_geocode_address_core_name_retry_hits_nominatim_first_when_available(monkeypatch):
    class FakeResp:
        def __init__(self, payload):
            self._body = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    queries = []

    def fake_urlopen(request, timeout=None):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["q"][0]
        queries.append(q)
        if "Block" in q or "1205" in q:
            return FakeResp([])
        return FakeResp([{"lat": "10.7082", "lon": "106.7334", "display_name": "Chung cư Q7 Boulevard, Tân Mỹ, Quận 7"}])

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chung cư Q7 Boulevard Block B 1205호")
    assert result == {
        "lat": 10.7082, "lng": 106.7334,
        "display_name": "Chung cư Q7 Boulevard, Tân Mỹ, Quận 7", "source": "nominatim",
    }
    assert queries == ["Chung cư Q7 Boulevard Block B 1205호", "Chung cư Q7 Boulevard"]


def test_geocode_address_photon_fallback_picks_hcmc_place_and_skips_city_center(monkeypatch):
    seen = []

    class FakeResp:
        def __init__(self, payload):
            self._body = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    photon_payload = {
        "type": "FeatureCollection",
        "features": [
            {   # 도시명 자체(중심점) — 건너뛴다
                "geometry": {"type": "Point", "coordinates": [106.7166, 10.7737]},
                "properties": {"name": "Thành phố Hồ Chí Minh", "osm_key": "place", "osm_value": "city"},
            },
            {   # 호치민 범위 밖 — 건너뛴다
                "geometry": {"type": "Point", "coordinates": [-122.497174, 45.428679]},
                "properties": {"name": "Happy Valley", "osm_key": "place", "osm_value": "town"},
            },
            {   # 실제 장소 — 채택
                "geometry": {"type": "Point", "coordinates": [106.7129902, 10.7306392]},
                "properties": {
                    "name": "Happy Valley Residence", "district": "Tân Hưng",
                    "city": "Thành phố Hồ Chí Minh", "country": "Việt Nam",
                    "osm_key": "landuse", "osm_value": "residential",
                },
            },
        ],
    }

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        seen.append(url)
        if "nominatim.openstreetmap.org" in url:
            return FakeResp([])  # Nominatim 은 못 찾음 → Photon 폴백
        assert "photon.komoot.io/api" in url
        return FakeResp(photon_payload)

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Happy Tower B, Quận 7")
    assert result is not None
    assert result["source"] == "photon"
    assert result["lat"] == 10.730639 and result["lng"] == 106.71299  # GeoJSON [lon, lat] 순서 변환
    assert result["display_name"] == "Happy Valley Residence, Tân Hưng, Thành phố Hồ Chí Minh, Việt Nam"
    # Nominatim 시도 뒤에 Photon 폴백이 호출됐고, Photon q 에 'Ho Chi Minh' 을 붙이지 않았다
    assert "nominatim.openstreetmap.org" in seen[0] and "photon.komoot.io" in seen[-1]
    photon_qs = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[-1]).query)
    assert photon_qs["q"] == ["Happy Tower B, Quận 7"]
    assert photon_qs["lat"] == [str(delivery_fee.SHOP_LAT)] and photon_qs["lon"] == [str(delivery_fee.SHOP_LNG)]
    assert photon_qs["limit"] == ["5"]
    # 결과는 캐시에 저장된다
    count = len(seen)
    assert delivery_fee.geocode_address("Happy Tower B, Quận 7") == result
    assert len(seen) == count


def test_geocode_address_photon_returns_none_when_only_city_center_or_out_of_range(monkeypatch):
    class FakeResp:
        def __init__(self, payload):
            self._body = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    city_only = {
        "features": [
            {
                "geometry": {"type": "Point", "coordinates": [106.7166, 10.7737]},
                "properties": {"name": "Thành phố Hồ Chí Minh", "osm_key": "place", "osm_value": "city"},
            },
            {
                "geometry": {"type": "Point", "coordinates": [-122.497174, 45.428679]},
                "properties": {"name": "Happy Valley", "osm_key": "place", "osm_value": "town"},
            },
        ]
    }

    def fake_urlopen(request, timeout=None):
        if "nominatim.openstreetmap.org" in request.full_url:
            return FakeResp([])
        return FakeResp(city_only)

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    # 도시 중심점·호치민 범위 밖 결과만 있으면 채택하지 않고 None
    assert delivery_fee.geocode_address("Happy Tower C, Quận 7") is None
    # Photon 응답이 깨져도 예외 없이 None
    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", lambda request, timeout=None: (_ for _ in ()).throw(ValueError("bad json")))
    delivery_fee.clear_geocode_cache()
    assert delivery_fee.geocode_address("Happy Tower D, Quận 7") is None


# ---------------------------------------------------------------------------
# 7-1. Goong Maps 지오코딩 (GOONG_API_KEY 설정 시 2순위 · 실패·범위 밖은 Nominatim 폴백)
# ---------------------------------------------------------------------------

GOONG_KEY = "test-goong-api-key"


def _goong_payload(lat, lng, formatted_address="123 Lê Lợi, Bến Nghé, Quận 1, Hồ Chí Minh"):
    return {
        "status": "OK",
        "results": [
            {
                "formatted_address": formatted_address,
                "geometry": {"location": {"lat": lat, "lng": lng}, "location_type": "ROOFTOP"},
            }
        ],
    }


def test_goong_api_key_module_constant_and_dynamic_env(monkeypatch):
    # 모듈 상수 지원 + 호출 시점 os.environ.get("GOONG_API_KEY") 반영
    assert isinstance(delivery_fee.GOONG_API_KEY, str)
    assert delivery_fee.GOONG_GEOCODE_URL == "https://rsapi.goong.io/Geocode"
    assert delivery_fee.GOONG_TIMEOUT == 4.0

    monkeypatch.delenv("GOONG_API_KEY", raising=False)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "  const-key  ")
    assert delivery_fee.goong_api_key() == "const-key"
    assert delivery_fee.goong_geocoding_configured() is True

    monkeypatch.setenv("GOONG_API_KEY", "  live-key  ")
    assert delivery_fee.goong_api_key() == "live-key"
    monkeypatch.setenv("GOONG_API_KEY", "   ")
    assert delivery_fee.goong_api_key() == "" and delivery_fee.goong_geocoding_configured() is False
    monkeypatch.setenv("GOONG_API_KEY", "")
    assert delivery_fee.goong_geocoding_configured() is False


def test_goong_geocoding_forward_geocode_success_returns_goong_source(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", "  " + GOONG_KEY + "  ")
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append({
            "url": request.full_url,
            "timeout": timeout,
            "ua": request.get_header("User-agent"),
        })
        return _fake_urlopen_response(_goong_payload(10.77251, 106.69802, "123 Lê Lợi, Quận 1, Hồ Chí Minh"))

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("123 Lê Lợi, Quận 1")
    assert result == {
        "lat": 10.77251,
        "lng": 106.69802,
        "display_name": "123 Lê Lợi, Quận 1, Hồ Chí Minh",
        "source": "goong",
    }
    assert len(seen) == 1  # Goong 이 찾으면 Nominatim·Photon 은 호출하지 않는다
    assert seen[0]["url"].startswith("https://rsapi.goong.io/Geocode?")
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0]["url"]).query)
    assert qs["address"] == ["123 Lê Lợi, Quận 1"]
    assert qs["api_key"] == [GOONG_KEY]
    assert seen[0]["timeout"] == 4.0
    assert seen[0]["ua"] and "woori" in seen[0]["ua"].lower()
    # 같은 주소는 캐시에서 바로 (외부 요청 없음)
    assert delivery_fee.geocode_address("123 Lê Lợi, Quận 1") == result
    assert len(seen) == 1


def test_goong_geocoding_uses_module_constant_when_env_missing(monkeypatch):
    monkeypatch.delenv("GOONG_API_KEY", raising=False)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "const-goong-key")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append(request.full_url)
        return _fake_urlopen_response(_goong_payload(10.7725, 106.6980))

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("123 Lê Lợi, Quận 1")
    assert result["source"] == "goong" and result["lat"] == 10.7725 and result["lng"] == 106.698
    assert len(seen) == 1
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0]).query)
    assert qs["api_key"] == ["const-goong-key"]


def test_goong_geocoding_skipped_for_builtin_landmark_and_when_key_missing(monkeypatch):
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append(request.full_url)
        return _fake_urlopen_response([{"lat": "10.7725", "lon": "106.6980", "display_name": "Bến Thành, Quận 1"}])

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    delivery_fee.clear_geocode_cache()

    # 1순위 내장 사전 — GOONG_API_KEY 가 있어도 Goong 을 부르지 않는다
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    hit = delivery_fee.geocode_address("Happy Valley Block I, B-12-05")
    assert hit["source"] == "landmark" and hit["lat"] == 10.7299 and hit["lng"] == 106.7131
    assert seen == []

    # GOONG_API_KEY 가 없으면 Goong 없이 기존대로 Nominatim 을 먼저 부른다
    monkeypatch.setenv("GOONG_API_KEY", "   ")
    delivery_fee.clear_geocode_cache()
    res = delivery_fee.geocode_address("Chợ Bến Thành, Quận 1")
    assert res["source"] == "nominatim" and res["lat"] == 10.7725 and res["lng"] == 106.698
    assert len(seen) == 1 and "nominatim.openstreetmap.org/search" in seen[0]


def test_goong_geocoding_ignores_out_of_hcmc_result_and_falls_back_to_nominatim(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    seen = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "rsapi.goong.io/Geocode" in url:
            seen.append("goong_geocode")
            # 하노이(호치민 범위 밖 lat 21.0285, lng 105.8542) 결과 → 무시
            return _fake_urlopen_response(_goong_payload(21.0285, 105.8542, "Hồ Hoàn Kiếm, Hà Nội"))
        if "rsapi.goong.io/Place/AutoComplete" in url:
            seen.append("goong_autocomplete")
            return _fake_urlopen_response({"status": "ZERO_RESULTS", "predictions": []})
        if "nominatim.openstreetmap.org" in url:
            seen.append("nominatim")
            return _fake_urlopen_response([{"lat": "10.7725", "lon": "106.6980", "display_name": "Bến Thành, Quận 1, Hồ Chí Minh"}])
        raise AssertionError(url)

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chợ Bến Thành, Quận 1")
    assert result == {
        "lat": 10.7725,
        "lng": 106.698,
        "display_name": "Bến Thành, Quận 1, Hồ Chí Minh",
        "source": "nominatim",
    }
    assert seen == ["goong_geocode", "goong_autocomplete", "nominatim"]


def test_goong_geocode_picks_in_range_result_when_first_is_outside_hcmc(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    payload = {
        "status": "OK",
        "results": [
            {"formatted_address": "Đà Lạt, Lâm Đồng", "geometry": {"location": {"lat": 11.9404, "lng": 108.4583}}},
            {"formatted_address": "Phú Mỹ Hưng, Tân Phong, Quận 7", "geometry": {"location": {"lat": 10.7294, "lng": 106.7135}}},
        ],
    }
    monkeypatch.setattr(
        delivery_fee.urllib.request, "urlopen", lambda request, timeout=None: _fake_urlopen_response(payload)
    )
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chung cư Phú Mỹ Hưng, Quận 7")
    assert result["source"] == "goong" and result["lat"] == 10.7294 and result["lng"] == 106.7135
    assert result["display_name"] == "Phú Mỹ Hưng, Tân Phong, Quận 7"


@pytest.mark.parametrize("goong_error", ["network", "timeout", "bad_json"])
def test_goong_geocoding_failure_falls_back_to_nominatim(goong_error, monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    seen = []

    class FakeResp:
        def __init__(self, body: bytes):
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "rsapi.goong.io" in url:
            seen.append("goong")
            if goong_error == "network":
                raise OSError("goong down")
            if goong_error == "timeout":
                raise TimeoutError("goong timed out")
            return FakeResp(b"<html>not json</html>")
        assert "nominatim.openstreetmap.org" in url
        seen.append("nominatim")
        return _fake_urlopen_response([{"lat": "10.7725", "lon": "106.6980", "display_name": "Bến Thành, Quận 1"}])

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chợ Bến Thành, Quận 1")
    assert result == {
        "lat": 10.7725,
        "lng": 106.698,
        "display_name": "Bến Thành, Quận 1",
        "source": "nominatim",
    }
    # Goong Geocode → Goong AutoComplete 순으로 실패한 뒤 Nominatim 성공
    assert seen == ["goong", "goong", "nominatim"]


def test_goong_autocomplete_and_place_detail_fallback_when_geocode_empty(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    seen = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        seen.append((urllib.parse.urlsplit(url).path, qs))
        if "rsapi.goong.io/Geocode" in url:
            return _fake_urlopen_response({"status": "ZERO_RESULTS", "results": []})
        if "rsapi.goong.io/Place/AutoComplete" in url:
            return _fake_urlopen_response({
                "status": "OK",
                "predictions": [
                    {"place_id": "no_detail_place", "description": "빈 상세"},
                    {"place_id": "place_sb_01", "description": "Sunrise Boulevard, Phú Mỹ Hưng"},
                ],
            })
        if "rsapi.goong.io/Place/Detail" in url:
            if qs["place_id"] == ["no_detail_place"]:
                return _fake_urlopen_response({"status": "ZERO_RESULTS", "result": {}})
            return _fake_urlopen_response({
                "status": "OK",
                "result": {
                    "name": "Sunrise Boulevard",
                    "formatted_address": "Sunrise Boulevard, Tân Phong, Quận 7, Hồ Chí Minh",
                    "geometry": {"location": {"lat": 10.7301, "lng": 106.7152}},
                },
            })
        raise AssertionError(url)

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chung cư Sunrise Boulevard, Quận 7")
    assert result == {
        "lat": 10.7301,
        "lng": 106.7152,
        "display_name": "Sunrise Boulevard, Tân Phong, Quận 7, Hồ Chí Minh",
        "source": "goong",
    }
    # Goong Geocode(결과 없음) → AutoComplete → Detail(place_id) 순, Goong 이 찾으면 Nominatim 은 부르지 않는다
    assert [p for p, _ in seen] == ["/Geocode", "/Place/AutoComplete", "/Place/Detail", "/Place/Detail"]
    assert seen[0][1]["address"] == ["Chung cư Sunrise Boulevard, Quận 7"]
    assert seen[1][1]["input"] == ["Chung cư Sunrise Boulevard, Quận 7"]
    assert seen[1][1]["api_key"] == [GOONG_KEY]
    assert seen[2][1]["place_id"] == ["no_detail_place"] and seen[3][1]["place_id"] == ["place_sb_01"]
    assert seen[3][1]["api_key"] == [GOONG_KEY]


def test_goong_place_detail_out_of_hcmc_is_ignored_and_falls_back_to_nominatim(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "rsapi.goong.io/Geocode" in url:
            return _fake_urlopen_response({"status": "ZERO_RESULTS", "results": []})
        if "rsapi.goong.io/Place/AutoComplete" in url:
            return _fake_urlopen_response({"status": "OK", "predictions": [{"place_id": "hanoi_place"}]})
        if "rsapi.goong.io/Place/Detail" in url:
            return _fake_urlopen_response({
                "status": "OK",
                "result": {
                    "formatted_address": "Hồ Hoàn Kiếm, Hà Nội",
                    "geometry": {"location": {"lat": 21.0285, "lng": 105.8542}},
                },
            })
        assert "nominatim.openstreetmap.org" in url
        return _fake_urlopen_response([{"lat": "10.7725", "lon": "106.6980", "display_name": "Bến Thành, Quận 1"}])

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    result = delivery_fee.geocode_address("Chợ Bến Thành, Quận 1")
    assert result["source"] == "nominatim" and result["lat"] == 10.7725 and result["lng"] == 106.698


def test_delivery_fee_api_geocodes_via_goong_when_key_configured(client, tmp_zones, monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")

    def fake_urlopen(request, timeout=None):
        if "rsapi.goong.io/Geocode" in request.full_url:
            return _fake_urlopen_response(_goong_payload(10.7457, 106.7014, "Sunrise Cityview, Nguyễn Hữu Thọ, Quận 7"))
        raise OSError("offline test: other HTTP blocked")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_geocode_cache()
    data = client.post(
        "/api/delivery-fee", json={"address": "Chung cư Sunrise Boulevard, Quận 7", "subtotal_vnd": 300000}
    ).json()
    assert data["ok"] is True and data["estimated"] is True and data["source"] == "geocode"
    assert data["display_name"] == "Sunrise Cityview, Nguyễn Hữu Thọ, Quận 7"
    assert data["lat"] == 10.7457 and data["lng"] == 106.7014
    # 통일 공식: 직선 1.92km → 도로 추정 2.69km (2.51~4.5km) → 30,000동. 이 좌표는 Sunrise Cityview 단지라 단지 통일 요금
    assert data["rule"] == "sunrise_complex_zone" and data["delivery_fee_vnd"] == 30_000
    assert data["sunrise_complex_zone"] is True
    assert data["in_free_radius"] is False


def test_health_reports_goong_geocoding_status(client, monkeypatch):
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    monkeypatch.setenv("GOONG_API_KEY", "")
    assert client.get("/health").json()["goong_geocoding"] == "not_configured"
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    assert client.get("/health").json()["goong_geocoding"] == "configured"
    monkeypatch.delenv("GOONG_API_KEY", raising=False)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", GOONG_KEY)
    assert client.get("/health").json()["goong_geocoding"] == "configured"


# ---------------------------------------------------------------------------
# 8. POST /api/orders — 좌표와 함께 오면 서버에서 배달비 재계산 · 합산
# ---------------------------------------------------------------------------

def _order_payload(**overrides):
    payload = json.loads(json.dumps(ORDER_BASE))
    payload.update(overrides)
    return payload


def test_order_with_coords_recalculates_fee_and_adds_to_total(client, tmp_store, tmp_zones):
    tmp_zones.update({"zones": []})  # 지정 구역 없음 상태
    # 직선 4.07km → 도로 추정 5.70km → 40,000동
    resp = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG, delivery_fee_vnd=10000))
    assert resp.status_code == 201, resp.text
    order = resp.json()["order"]
    assert order["subtotal_vnd"] == 120000
    assert order["delivery_fee_vnd"] == 40000
    assert order["total_vnd"] == 160000
    assert order["delivery_lat"] == FAR_LAT and order["delivery_lng"] == FAR_LNG
    assert order["delivery_distance_km"] == pytest.approx(5.70, abs=0.01)
    assert order["delivery_fee_reason"] == "도로거리 약 5.7km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 40,000동"

    # 고객 폴링·관리자 목록에도 저장
    polled = client.get(f"/api/orders/{order['order_id']}", params={"token": resp.json()["order_token"]}).json()["order"]
    assert polled["delivery_fee_vnd"] == 40000 and polled["total_vnd"] == 160000
    assert polled["delivery_fee_reason"] == order["delivery_fee_reason"]
    stored = tmp_store.get_order(order["order_id"])
    assert stored["delivery_fee_vnd"] == 40000 and stored["delivery_distance_km"] == pytest.approx(5.70, abs=0.01)


def test_order_ignores_client_fee_and_uses_server_calculation(client, tmp_store, tmp_zones):
    tmp_zones.update({"zones": []})
    # 클라이언트가 0동이라고 보내도 좌표가 있으면 서버가 다시 계산한 값으로 저장
    zero = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG, delivery_fee_vnd=0)).json()["order"]
    assert zero["delivery_fee_vnd"] == 40000 and zero["total_vnd"] == 160000

    # 클라이언트가 큰 금액을 보내도 서버 계산값이 우선
    inflated = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_LAT, delivery_lng=FAR_LNG, delivery_fee_vnd=99000)).json()["order"]
    assert inflated["delivery_fee_vnd"] == 40000 and inflated["total_vnd"] == 160000

    # 좌표 없이 보낸 배달비 값은 믿지 않는다 (좌표 없으면 0동, 약사 확인)
    no_coords = client.post("/api/orders", json=_order_payload(delivery_fee_vnd=50000)).json()["order"]
    assert no_coords["delivery_fee_vnd"] == 0 and no_coords["total_vnd"] == 120000
    assert no_coords["delivery_lat"] is None and no_coords["delivery_fee_reason"] == ""


def test_order_with_coords_inside_zone_and_subtotal_threshold(client, tmp_store, tmp_zones):
    tmp_zones.update({"zones": [ZONE_POLYGON]})

    # 구역 안 + 120,000동 (500,000동 미만) → 도로 추정 4.98km → 40,000동
    small = client.post("/api/orders", json=_order_payload(delivery_lat=FAR_3KM_LAT, delivery_lng=FAR_3KM_LNG)).json()["order"]
    assert small["subtotal_vnd"] == 120000
    assert small["delivery_fee_vnd"] == 40000
    assert small["total_vnd"] == 160000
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

    # 구역 밖 + 510,000동 → 요금 부과 (직선 4.44km → 도로 추정 6.22km → 40,000동)
    out = client.post("/api/orders", json=_order_payload(
        delivery_lat=OUTSIDE_LAT, delivery_lng=OUTSIDE_LNG,
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}],
    )).json()["order"]
    assert out["delivery_fee_vnd"] == 40000 and out["total_vnd"] == 550000
    assert "2.5km 초과" in out["delivery_fee_reason"]


def test_order_within_2_5km_is_free_and_invalid_coords_fall_back_to_zero(client, tmp_store, tmp_zones):
    near = client.post("/api/orders", json=_order_payload(delivery_lat=NEAR_LAT, delivery_lng=NEAR_LNG)).json()["order"]
    assert near["delivery_fee_vnd"] == 0 and near["total_vnd"] == 120000
    assert near["delivery_distance_km"] < 0.2 and "2.5km 이내 무료배송" in near["delivery_fee_reason"]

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
    assert item["delivery_fee_vnd"] == 40000
    assert item["delivery_lat"] == FAR_LAT and item["delivery_lng"] == FAR_LNG
    assert item["delivery_distance_km"] == pytest.approx(5.70, abs=0.01)
    assert "2.5km 초과" in item["delivery_fee_reason"]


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
            validated, 30000,
            {"lat": FAR_LAT, "lng": FAR_LNG, "distance_km": 4.072, "reason": "약국에서 약 4.07km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 30,000동"},
        )
        assert new_order["subtotal_vnd"] == 120000 and new_order["delivery_fee_vnd"] == 30000
        assert new_order["total_vnd"] == 150000
        assert new_order["delivery_lat"] == FAR_LAT and new_order["delivery_distance_km"] == 4.072
        assert "2.5km 초과" in new_order["delivery_fee_reason"]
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
    assert "2.5km 이내 무료" in msg and "2km당 10,000동" in msg and "기본 30,000동" in msg
    order["delivery_fee_reason"] = "도로거리 약 14.36km · 2.5km 초과(기본 30,000동 + 추가 2km당 10,000동) → 배달비 80,000동"
    assert "2.5km 초과(기본 30,000동 + 추가 2km당 10,000동)" in notifications.new_order_message(order)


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
    assert "도로거리 2.5km 이내" in html and "500,000동 이상" in html and "기본 30,000동" in html and "2km당 10,000동" in html
    assert "const FREE_RADIUS_KM = 2.5;" in html
    # 예전 그랩식 배달비 문구는 없고, 🛵 기사 위치 공유(그랩 추적 링크 입력)만 남긴다
    assert "그랩 3km" not in html and "3km 이상" not in html
    assert "🔗 그랩 추적 링크" in html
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
    assert "3km 이상" not in html and "15,000동" not in html
    assert "🛵 그랩/배달 기사 실시간 위치 보기" in html
    assert shop_policy.DELIVERY_FEE_TEXT in html  # DELIVERY_FEE_TEXT 상수·안내 문구
    assert "지정 구역 500,000동 이상 무료" in html
    assert "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동" in html
    assert "const FREE_RADIUS_KM = 2.5;" in html
    assert "distance_source" in html and "straight_distance_km" in html


# ---------------------------------------------------------------------------
# 10. 내장 기본 무료구역 (빨간 테두리: 타오디엔·도심·7군·나베) — 저장 전 자동 적용
# ---------------------------------------------------------------------------

BEN_THANH = (10.7725, 106.6980)   # 1군 벤탄시장
THAO_DIEN = (10.8030, 106.7350)    # 2군 타오디엔
PHU_MY_HUNG = (10.7298, 106.7075)  # 푸미흥 (약국 근처)
DISTRICT7_SOUTH = (10.6950, 106.7200)  # 7군 남쪽 / 나베 방향
OUT_OF_ZONE = (10.9000, 106.8000)  # 호치민 동쪽 외곽 (기본 구역 밖)

EXPECTED_DEFAULT_POINTS = [
    [10.8125, 106.7340], [10.8060, 106.7435], [10.8045, 106.7510], [10.7830, 106.7565], [10.7680, 106.7680], [10.7420, 106.7540],
    [10.7395, 106.7455], [10.7200, 106.7470], [10.6945, 106.7395], [10.6940, 106.7150],
    [10.6960, 106.6880], [10.7250, 106.6675], [10.7530, 106.6620], [10.7740, 106.6660], [10.7850, 106.6820],
    [10.7935, 106.6965], [10.8045, 106.7160],
]


def expected_over_fee(distance_km_value: float) -> int:
    """정책 공식: 2.5km 이내 0동, 그 외 기본 30,000동 + 추가 2km당 10,000동."""
    return expected_fee_for_km(distance_km_value)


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
    "name, lat, lng, in_zone, beyond_2_5km",
    [
        ("벤탄시장", BEN_THANH[0], BEN_THANH[1], True, True),
        ("타오디엔", THAO_DIEN[0], THAO_DIEN[1], True, True),
        ("7군 남쪽", DISTRICT7_SOUTH[0], DISTRICT7_SOUTH[1], True, True),
        ("푸미흥", PHU_MY_HUNG[0], PHU_MY_HUNG[1], True, False),
        ("구역 밖", OUT_OF_ZONE[0], OUT_OF_ZONE[1], False, True),
    ],
)
def test_default_zone_rule_500k_or_more_free_under_500k_charged_by_formula(name, lat, lng, in_zone, beyond_2_5km):
    zones = delivery_fee.default_zones()
    dist = delivery_fee.distance_km(lat, lng)

    # 500,000동 이상: 구역 안이면 무료 (2.5km 이내는 금액과 관계없이 무료)
    big = delivery_fee.calculate_delivery_fee(lat, lng, 500_000, zones)
    assert big["in_zone"] is in_zone
    assert big["delivery_fee_vnd"] == (0 if in_zone else expected_over_fee(dist))
    if in_zone and beyond_2_5km:
        assert big["zone_free_applied"] is True and big["rule"] == "free_zone"
        assert big["zone_id"] == "default-hcmc-500k"
        assert big["zone_name"] == delivery_fee.DEFAULT_ZONE_NAME
        assert big["zone_min_order_vnd"] == 500000
        assert "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)" in big["reason"]
        assert "50만동 이상 무료 → 배달비 0동" in big["reason"]

    # 500,000동 미만: 2.5km 초과 구역 내 → 30,000동 + 추가 2km당 10,000동 / 2.5km 이내 → 무료
    small = delivery_fee.calculate_delivery_fee(lat, lng, 499_999, zones)
    if in_zone and beyond_2_5km:
        assert small["rule"] == "zone_under_min" and small["zone_free_applied"] is False
        assert small["delivery_fee_vnd"] == expected_over_fee(dist)
        assert f"{expected_over_fee(dist):,}동" in small["reason"] and "500,000동 미만" in small["reason"]
    elif not beyond_2_5km:
        assert small["in_free_radius"] is True and small["delivery_fee_vnd"] == 0 and small["rule"] == "free_radius"
    else:
        assert small["rule"] == "over_radius" and small["delivery_fee_vnd"] == expected_over_fee(dist)


def test_default_zone_concrete_examples_ben_thanh_thao_dien_phu_my_hung():
    zones = delivery_fee.default_zones()

    # 1군 벤탄시장 (직선 약 4.9km): 500,000동 이상 무료 / 미만 40,000동 (ceil((4.9-2.5)/2)=2)
    bt = delivery_fee.calculate_delivery_fee(*BEN_THANH, 500_000, zones)
    assert bt["in_zone"] is True and bt["delivery_fee_vnd"] == 0
    assert bt["distance_km"] == pytest.approx(4.90, abs=0.02)
    assert delivery_fee.calculate_delivery_fee(*BEN_THANH, 120_000, zones)["delivery_fee_vnd"] == 40_000
    assert delivery_fee.calculate_delivery_fee(*BEN_THANH, 499_999, zones)["delivery_fee_vnd"] == 40_000

    # 타오디엔 (직선 약 8.7km): 500,000동 이상 무료 / 미만 60,000동 (ceil((8.74-2.5)/2)=4)
    td = delivery_fee.calculate_delivery_fee(*THAO_DIEN, 500_000, zones)
    assert td["in_zone"] is True and td["delivery_fee_vnd"] == 0
    assert td["distance_km"] == pytest.approx(8.74, abs=0.05)
    assert delivery_fee.calculate_delivery_fee(*THAO_DIEN, 499_999, zones)["delivery_fee_vnd"] == 60_000
    assert delivery_fee.calculate_delivery_fee(*THAO_DIEN, 120_000, zones)["delivery_fee_vnd"] == 60_000

    # 푸미흥 (약국 근처, 2.5km 이내): 금액과 관계없이 무료 (규칙 1)
    pmh = delivery_fee.calculate_delivery_fee(*PHU_MY_HUNG, 0, zones)
    assert pmh["in_zone"] is True and pmh["in_free_radius"] is True
    assert pmh["delivery_fee_vnd"] == 0 and pmh["rule"] == "free_radius"

    # 구역 밖은 500,000동 이상이어도 2.5km 초과 요금 그대로
    out = delivery_fee.calculate_delivery_fee(*OUT_OF_ZONE, 900_000, zones)
    assert out["in_zone"] is False and out["delivery_fee_vnd"] == expected_over_fee(out["distance_km"]) > 0


def test_default_zone_excludes_nha_be_south_of_pham_huu_lau():
    """냐베(Nhà Bè) 남쪽 삼각형(Phạm Hữu Lầu 이남, lat < 10.694 부근)은 50만동 무료구역에서 제외."""
    zones = delivery_fee.default_zones()
    lat, lng = 10.6800, 106.7200
    assert delivery_fee.zone_contains(lat, lng, zones[0]) is False

    # 500,000동 이상이어도 무료가 아니고 거리 요금이 적용된다
    big = delivery_fee.calculate_delivery_fee(lat, lng, 500_000, zones)
    assert big["in_zone"] is False and big["zone_free_applied"] is False
    assert big["rule"] == "over_radius"
    assert big["delivery_fee_vnd"] == expected_over_fee(big["distance_km"]) > 0
    assert delivery_fee.calculate_delivery_fee(lat, lng, 120_000, zones)["delivery_fee_vnd"] == big["delivery_fee_vnd"]

    # 도로거리를 주면 그 거리 기준 도로거리 배달료가 적용된다 (직선 5.7km → 도로 7.4km: 50,000동)
    road = delivery_fee.calculate_delivery_fee(lat, lng, 900_000, zones, distance_km=7.4, distance_source="osrm")
    assert road["in_zone"] is False and road["zone_free_applied"] is False
    assert road["delivery_fee_vnd"] == expected_fee_for_km(7.4) == 50000
    assert road["rule"] == "over_radius"
    assert "도로거리 약 7.4km" in road["reason"]
    assert "배달비 50,000동" in road["reason"]

    # 새 경계선(Phạm Hữu Lầu) 북쪽인 나베(10.6950, 106.7200)는 여전히 무료구역 안
    north = delivery_fee.calculate_delivery_fee(10.6950, 106.7200, 500_000, zones)
    assert north["in_zone"] is True and north["zone_free_applied"] is True and north["delivery_fee_vnd"] == 0


def test_builtin_default_zone_applies_through_api_without_any_saved_zones(client, tmp_zones):
    assert tmp_zones.meta()["is_default"] is True  # 저장된 적 없음 → 내장 기본 구역

    # 벤탄시장: 500,000동 이상 무료, 미만은 도로 추정 거리(직선 4.90km * 1.4 = 6.86km) 기준 50,000동
    big = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert big["ok"] is True and big["estimated"] is True
    assert big["in_zone"] is True and big["zone_free_applied"] is True
    assert big["zone_id"] == "default-hcmc-500k" and big["zone_name"] == delivery_fee.DEFAULT_ZONE_NAME
    assert big["delivery_fee_vnd"] == 0 and big["zone_min_order_vnd"] == 500000
    assert "50만동 이상 무료 → 배달비 0동" in big["reason"]
    small = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 499999}).json()
    assert small["in_zone"] is True and small["zone_free_applied"] is False
    assert small["distance_source"] == "estimated_road"
    assert small["straight_distance_km"] == pytest.approx(delivery_fee.distance_km(*BEN_THANH), abs=0.01)
    assert small["distance_km"] == pytest.approx(estimated_road_km(*BEN_THANH), abs=0.002)
    assert small["delivery_fee_vnd"] == expected_fee_for_km(small["distance_km"]) == 50000
    assert "도로거리 약 6.86km · 지정 구역" in small["reason"]

    # 타오디엔: 500,000동 이상 무료, 미만은 도로 추정 거리(직선 8.74km * 1.4 = 12.24km) 기준 70,000동
    td_big = client.post("/api/delivery-fee", json={"lat": THAO_DIEN[0], "lng": THAO_DIEN[1], "subtotal_vnd": 500000}).json()
    td_small = client.post("/api/delivery-fee", json={"lat": THAO_DIEN[0], "lng": THAO_DIEN[1], "subtotal_vnd": 200000}).json()
    assert td_big["delivery_fee_vnd"] == 0 and td_big["in_zone"] is True
    assert td_small["delivery_fee_vnd"] == expected_fee_for_km(td_small["distance_km"]) == 70000

    # 푸미흥: 2.5km 이내 → 0동
    pmh = client.post("/api/delivery-fee", json={"lat": PHU_MY_HUNG[0], "lng": PHU_MY_HUNG[1], "subtotal_vnd": 120000}).json()
    assert pmh["delivery_fee_vnd"] == 0 and pmh["in_free_radius"] is True and pmh["in_zone"] is True


def test_default_zone_orders_and_deletion_changes_fee(client, tmp_store, tmp_zones):
    items_big = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}]  # 510,000동
    items_small = [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}]   # 120,000동

    # 기본 구역 안(벤탄시장) + 510,000동 → 배달비 0동
    big = client.post("/api/orders", json=_order_payload(delivery_lat=BEN_THANH[0], delivery_lng=BEN_THANH[1], items=items_big)).json()["order"]
    assert big["subtotal_vnd"] == 510000 and big["delivery_fee_vnd"] == 0 and big["total_vnd"] == 510000
    assert big["delivery_fee_reason"] == "지정 구역 '기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)' · 50만동 이상 무료 → 배달비 0동"

    # 기본 구역 안(벤탄시장) + 120,000동 (미만) → 도로 추정 6.86km 기준 50,000동 합산
    small = client.post("/api/orders", json=_order_payload(delivery_lat=BEN_THANH[0], delivery_lng=BEN_THANH[1], items=items_small)).json()["order"]
    bt_fee = expected_fee_for_km(estimated_road_km(*BEN_THANH))
    assert bt_fee == 50000
    assert small["delivery_fee_vnd"] == bt_fee and small["total_vnd"] == 120000 + bt_fee
    assert "500,000동 미만" in small["delivery_fee_reason"]

    # 기본 구역 안(타오디엔) + 120,000동 → 도로 추정 12.24km 기준 70,000동 합산
    td = client.post("/api/orders", json=_order_payload(delivery_lat=THAO_DIEN[0], delivery_lng=THAO_DIEN[1], items=items_small)).json()["order"]
    td_fee = expected_fee_for_km(estimated_road_km(*THAO_DIEN))
    assert td_fee == 70000
    assert td["delivery_fee_vnd"] == td_fee and td["total_vnd"] == 120000 + td_fee

    # 사장님이 기본 구역을 삭제(빈 목록 저장)하면 벤탄시장도 2.5km 초과 요금만 적용
    tmp_zones.update({"zones": []})
    after = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert after["in_zone"] is False and after["delivery_fee_vnd"] == bt_fee
    order_after = client.post("/api/orders", json=_order_payload(delivery_lat=BEN_THANH[0], delivery_lng=BEN_THANH[1], items=items_big)).json()["order"]
    assert order_after["delivery_fee_vnd"] == bt_fee and order_after["total_vnd"] == 510000 + bt_fee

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


# ---------------------------------------------------------------------------
# 11. 50만동 기준 참고 요금 · summary_message 안내 문구 · check_delivery_fee 도구
# ---------------------------------------------------------------------------

def test_summary_message_and_50k_threshold_fees_for_each_zone_case():
    # 2.5km 이내 (직선 0.073km → 도로 추정 0.102km) — 금액과 무관하게 무료
    near = delivery_fee.calculate_delivery_fee(*PHU_MY_HUNG, 120_000, delivery_fee.default_zones(),
                                               distance_km=0.102, distance_source="estimated_road")
    assert near["delivery_fee_vnd"] == 0
    assert near["fee_under_500k_vnd"] == 0 and near["fee_over_500k_vnd"] == 0
    assert near["summary_message"] == "현재 주소는 도로거리 약 0.1km(2.5km 이내)로 주문금액과 무관하게 배달비 무료입니다."

    # 지정 무료구역(벤탄시장) 안, 2.5km 초과 — 50만동 이상 무료 / 미만은 거리 기준 요금
    zones = delivery_fee.default_zones()
    small = delivery_fee.calculate_delivery_fee(*BEN_THANH, 120_000, zones,
                                                distance_km=6.86, distance_source="estimated_road")
    assert small["in_zone"] is True and small["delivery_fee_vnd"] == 50_000
    assert small["fee_under_500k_vnd"] == 50_000 and small["fee_over_500k_vnd"] == 0
    assert small["summary_message"] == (
        "현재 주소는 주문금액 500,000동 이상 시 배달료 무료 지역이며, "
        "500,000동 미만 시에는 도로거리 약 6.9km 기준 배달료 50,000동이 청구됩니다."
    )
    big = delivery_fee.calculate_delivery_fee(*BEN_THANH, 500_000, zones,
                                              distance_km=6.86, distance_source="estimated_road")
    assert big["delivery_fee_vnd"] == 0 and big["zone_free_applied"] is True
    assert big["fee_under_500k_vnd"] == 50_000 and big["fee_over_500k_vnd"] == 0
    assert big["summary_message"] == small["summary_message"]

    # 무료구역 밖, 2.5km 초과 — 금액과 무관하게 거리 기준 요금
    outside = delivery_fee.calculate_delivery_fee(*OUT_OF_ZONE, 900_000, zones,
                                                  distance_km=30.132, distance_source="estimated_road")
    assert outside["in_zone"] is False and outside["delivery_fee_vnd"] == 160_000
    assert outside["fee_under_500k_vnd"] == 160_000 and outside["fee_over_500k_vnd"] == 160_000
    assert outside["summary_message"] == (
        "현재 주소는 50만동 무료구역 밖(도로거리 약 30.1km)으로, 배달료 160,000동이 청구됩니다."
    )


def test_delivery_fee_api_returns_50k_threshold_fees_and_summary_message(client, tmp_zones):
    # 저장된 구역 없음(내장 기본 무료구역 적용)
    assert tmp_zones.meta()["is_default"] is True

    near = client.post("/api/delivery-fee", json={"lat": PHU_MY_HUNG[0], "lng": PHU_MY_HUNG[1], "subtotal_vnd": 120000}).json()
    assert near["fee_under_500k_vnd"] == 0 and near["fee_over_500k_vnd"] == 0
    assert near["summary_message"] == "현재 주소는 도로거리 약 0.1km(2.5km 이내)로 주문금액과 무관하게 배달비 무료입니다."

    # 벤탄시장(기본 무료구역 안) + 120,000동 → 미만 기준 50,000동, 50만동 이상은 무료
    bt_small = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 120000}).json()
    assert bt_small["delivery_fee_vnd"] == 50_000
    assert bt_small["fee_under_500k_vnd"] == 50_000 and bt_small["fee_over_500k_vnd"] == 0
    assert bt_small["summary_message"] == (
        "현재 주소는 주문금액 500,000동 이상 시 배달료 무료 지역이며, "
        "500,000동 미만 시에는 도로거리 약 6.9km 기준 배달료 50,000동이 청구됩니다."
    )
    bt_big = client.post("/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500000}).json()
    assert bt_big["delivery_fee_vnd"] == 0 and bt_big["fee_over_500k_vnd"] == 0 and bt_big["fee_under_500k_vnd"] == 50_000
    assert bt_big["summary_message"] == bt_small["summary_message"]

    # 무료구역 밖(외곽) → 50만동 이상이어도 거리 기준 요금
    out = client.post("/api/delivery-fee", json={"lat": OUT_OF_ZONE[0], "lng": OUT_OF_ZONE[1], "subtotal_vnd": 900000}).json()
    assert out["in_zone"] is False and out["fee_under_500k_vnd"] == out["fee_over_500k_vnd"] == out["delivery_fee_vnd"] > 0
    assert out["summary_message"].startswith("현재 주소는 50만동 무료구역 밖(도로거리 약 ")
    assert out["summary_message"].endswith(f"으로, 배달료 {out['delivery_fee_vnd']:,}동이 청구됩니다.")

    # 위치를 못 찾으면 0동 + summary_message 안내
    none = client.post("/api/delivery-fee", json={"subtotal_vnd": 120000}).json()
    assert none["estimated"] is False and none["fee_under_500k_vnd"] == 0 and none["fee_over_500k_vnd"] == 0
    assert "지도에서 위치를 직접 찍어" in none["summary_message"]


def test_check_delivery_fee_tool_returns_summary_and_fees(client, tmp_zones, monkeypatch):
    monkeypatch.setattr(
        delivery_fee, "geocode_address",
        lambda address, timeout=4.0: {"lat": BEN_THANH[0], "lng": BEN_THANH[1], "display_name": "Ben Thanh Market"},
    )
    data = json.loads(server.check_delivery_fee(address="Chợ Bến Thành, Quận 1", subtotal_vnd=120000))
    assert data["ok"] is True and data["estimated"] is True and data["source"] == "geocode"
    assert data["address"] == "Chợ Bến Thành, Quận 1" and data["display_name"] == "Ben Thanh Market"
    assert data["distance_source"] == "estimated_road"
    assert data["straight_distance_km"] == pytest.approx(delivery_fee.distance_km(*BEN_THANH), abs=0.01)
    assert data["distance_km"] == pytest.approx(estimated_road_km(*BEN_THANH), abs=0.002)
    assert data["in_zone"] is True and data["delivery_fee_vnd"] == 50_000
    assert data["fee_under_500k_vnd"] == 50_000 and data["fee_over_500k_vnd"] == 0
    assert data["summary_message"] == (
        "현재 주소는 주문금액 500,000동 이상 시 배달료 무료 지역이며, "
        "500,000동 미만 시에는 도로거리 약 6.9km 기준 배달료 50,000동이 청구됩니다."
    )
    assert "도로거리 약 6.86km" in data["reason"]

    # 좌표로 바로 조회(지오코딩 없이) — 2.5km 이내
    near = json.loads(server.check_delivery_fee(lat=PHU_MY_HUNG[0], lng=PHU_MY_HUNG[1], subtotal_vnd=120000))
    assert near["source"] == "coords" and near["delivery_fee_vnd"] == 0
    assert near["summary_message"].endswith("(2.5km 이내)로 주문금액과 무관하게 배달비 무료입니다.")

    # 주소를 못 찾으면 estimated:false
    monkeypatch.setattr(delivery_fee, "geocode_address", lambda address, timeout=4.0: None)
    missing = json.loads(server.check_delivery_fee(address="아무데나 알 수 없는 주소"))
    assert missing["ok"] is True and missing["estimated"] is False and missing["delivery_fee_vnd"] == 0
    assert "지도에서 배달료 확인" in missing["summary_message"]


# ---------------------------------------------------------------------------
# 12. 구역별 예외 요금 없음 — 예전 Sunrise City / Sunrise Cityview · Midtown · Sunrise Riverside 의
#     구역별 예외 요금은 폐지되고 단일 공식(2.5km 이내 무료 · 2.5km 초과 기본 30,000동 + 추가 2km당 10,000동)으로
#     계산된다. 단, Sunrise City · Sunrise Cityview 는 같은 단지 통일 요금(50만동 미만 30,000동 / 50만동 이상 무료)을 쓴다.
# ---------------------------------------------------------------------------

SUNRISE_CITYVIEW = (10.7457, 106.7014)
SUNRISE_CITY = (10.7393, 106.7001)
MIDTOWN = (10.7248, 106.7285)
SUNRISE_RIVERSIDE = (10.6975, 106.7060)
SUNRISE_COMPLEX_TEXT = "Sunrise City · Sunrise Cityview 동일 요금: 50만동 미만 30,000동 / 50만동 이상 무료"


def test_special_zones_are_removed_and_always_none():
    assert delivery_fee.SPECIAL_ZONES == ()
    for lat, lng in (
        SUNRISE_CITYVIEW, SUNRISE_CITY, MIDTOWN, SUNRISE_RIVERSIDE,
        PHU_MY_HUNG, (SHOP_LAT, SHOP_LNG), (10.7299, 106.7131), BEN_THANH, (10.7180, 106.7285), (FAR_LAT, FAR_LNG),
    ):
        assert delivery_fee.find_special_zone(lat, lng) is None, (lat, lng)
    # 예전 구역별 rule 문자열은 더 이상 계산 결과에 나오지 않는다
    zones = delivery_fee.default_zones()
    for lat, lng in (SUNRISE_CITYVIEW, SUNRISE_CITY, MIDTOWN, SUNRISE_RIVERSIDE):
        rule = delivery_fee.calculate_delivery_fee(lat, lng, 300_000, zones)["rule"]
        assert rule not in ("sunrise_city_zone", "midtown_zone", "sunrise_riverside_zone"), rule


@pytest.mark.parametrize("lat, lng", [MIDTOWN, SUNRISE_RIVERSIDE])
def test_former_special_zone_within_2_5km_is_free(lat, lng):
    zones = delivery_fee.default_zones()
    # 도로거리 2.0km(2.5km 이내) → 금액과 관계없이 무료, in_free_radius=True
    for subtotal in (0, 300_000, 500_000):
        res = delivery_fee.calculate_delivery_fee(lat, lng, subtotal, zones, distance_km=2.0, distance_source="osrm")
        assert res["in_free_radius"] is True
        assert res["rule"] == "free_radius" and res["delivery_fee_vnd"] == 0
        assert res["steps"] == 0
        assert res["summary_message"] == "현재 주소는 도로거리 약 2.0km(2.5km 이내)로 주문금액과 무관하게 배달비 무료입니다."
        assert res["reason"] == "도로거리 약 2km · 2.5km 이내 무료배송 → 배달비 0동"


@pytest.mark.parametrize(
    "lat, lng, distance_km, expected_fee, expected_steps",
    [
        (MIDTOWN[0], MIDTOWN[1], 3.359, 30_000, 1),                      # 직선 2.40km → 도로 추정 3.36km
        (SUNRISE_RIVERSIDE[0], SUNRISE_RIVERSIDE[1], 4.958, 40_000, 2),  # 직선 3.54km → 도로 추정 4.96km
    ],
)
def test_former_special_zones_follow_unified_formula(lat, lng, distance_km, expected_fee, expected_steps):
    zones = delivery_fee.default_zones()
    assert estimated_road_km(lat, lng) == pytest.approx(distance_km, abs=0.002)
    assert expected_fee_for_km(distance_km) == expected_fee

    small = delivery_fee.calculate_delivery_fee(lat, lng, 300_000, zones, distance_km=distance_km, distance_source="estimated_road")
    assert small["delivery_fee_vnd"] == expected_fee and small["steps"] == expected_steps
    if expected_fee == 0:
        assert small["in_free_radius"] is True and small["rule"] == "free_radius"
    else:
        assert small["in_free_radius"] is False and small["rule"] == "zone_under_min"
        assert "500,000동 미만" in small["reason"] and f"배달비 {expected_fee:,}동" in small["reason"]
        assert "2.5km 초과(기본 30,000동 + 추가 2km당 10,000동)" in small["reason"]
        assert small["fee_under_500k_vnd"] == expected_fee and small["fee_over_500k_vnd"] == 0

    # 500,000동 이상: 지정 구역(기본 무료구역) 안이므로 무료 — 예외 요금이 아니라 50만동 무료 적용
    big = delivery_fee.calculate_delivery_fee(lat, lng, 500_000, zones, distance_km=distance_km, distance_source="estimated_road")
    assert big["delivery_fee_vnd"] == 0
    if expected_fee == 0:
        assert big["rule"] == "free_radius" and big["in_free_radius"] is True
    else:
        assert big["rule"] == "free_zone" and big["zone_free_applied"] is True and big["in_free_radius"] is False
    assert delivery_fee.calculate_delivery_fee(lat, lng, 900_000, zones)["delivery_fee_vnd"] == 0


def test_former_special_zones_api_uses_single_formula(client, tmp_zones):
    assert tmp_zones.meta()["is_default"] is True

    # Midtown: 도로 추정 3.36km → 30,000동
    mt_small = client.post(
        "/api/delivery-fee", json={"lat": MIDTOWN[0], "lng": MIDTOWN[1], "subtotal_vnd": 300000}
    ).json()
    assert mt_small["rule"] == "zone_under_min" and mt_small["delivery_fee_vnd"] == 30_000
    assert "배달비 30,000동" in mt_small["reason"]
    mt_big = client.post(
        "/api/delivery-fee", json={"lat": MIDTOWN[0], "lng": MIDTOWN[1], "subtotal_vnd": 500000}
    ).json()
    assert mt_big["delivery_fee_vnd"] == 0 and mt_big["rule"] == "free_zone"

    # Sunrise Riverside: 도로 추정 4.96km (4.51~6.5km) → 40,000동 (예전 25,000동 특수 요금 폐지, 단지 통일 대상 아님)
    sr_small = client.post(
        "/api/delivery-fee", json={"lat": SUNRISE_RIVERSIDE[0], "lng": SUNRISE_RIVERSIDE[1], "subtotal_vnd": 300000}
    ).json()
    assert sr_small["rule"] == "zone_under_min" and sr_small["delivery_fee_vnd"] == 40_000
    assert sr_small["sunrise_complex_zone"] is False
    assert "배달비 40,000동" in sr_small["reason"]
    sr_big = client.post(
        "/api/delivery-fee", json={"lat": SUNRISE_RIVERSIDE[0], "lng": SUNRISE_RIVERSIDE[1], "subtotal_vnd": 500000}
    ).json()
    assert sr_big["delivery_fee_vnd"] == 0 and sr_big["rule"] == "free_zone"

    # 주소("Sunrise Riverside Block A") → 내장 사전 좌표(10.6975, 106.7060) → 40,000동
    sr_addr = client.post(
        "/api/delivery-fee", json={"address": "Sunrise Riverside Block A 1205", "subtotal_vnd": 300000}
    ).json()
    assert sr_addr["ok"] is True and sr_addr["estimated"] is True
    assert sr_addr["rule"] == "zone_under_min" and sr_addr["in_free_radius"] is False
    assert sr_addr["delivery_fee_vnd"] == 40_000


# ---------------------------------------------------------------------------
# 12-1. Sunrise City · Sunrise Cityview 단지 통일 요금
#     — 같은 단지인데 건물 좌표가 2.5km 무료 반경 안팎으로 갈려 배달료가 달라지던 문제.
#     — 두 건물 모두: 500,000동 미만 30,000동 / 500,000동 이상 무료 (rule="sunrise_complex_zone").
#     — 건물 좌표는 그대로 두어 자동완성·거리·기사님 지도 길찾기는 실제 건물을 가리킨다.
# ---------------------------------------------------------------------------

def test_sunrise_complex_constants_and_landmark_coords_unchanged():
    assert delivery_fee.SUNRISE_COMPLEX_NAME == "Sunrise City · Sunrise Cityview"
    assert delivery_fee.SUNRISE_COMPLEX_FEE_VND == 30_000
    assert delivery_fee.SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND == 500_000
    assert delivery_fee.SUNRISE_COMPLEX_TEXT == SUNRISE_COMPLEX_TEXT
    assert delivery_fee.SUNRISE_COMPLEX_RADIUS_KM == 0.25
    assert tuple(delivery_fee.SUNRISE_COMPLEX_CENTERS) == (SUNRISE_CITY, SUNRISE_CITYVIEW)
    # 건물 좌표는 실제 건물 위치 그대로
    assert delivery_fee.HCMC_LANDMARK_COORDS["sunrise city"][:2] == SUNRISE_CITY
    assert delivery_fee.HCMC_LANDMARK_COORDS["선라이즈 시티"][:2] == SUNRISE_CITY
    assert delivery_fee.HCMC_LANDMARK_COORDS["sunrise cityview"][:2] == SUNRISE_CITYVIEW
    assert delivery_fee.HCMC_LANDMARK_COORDS["선라이즈 시티뷰"][:2] == SUNRISE_CITYVIEW
    # 가까운 다른 건물 Lotte Mart(약 0.29km)는 단지 반경(0.25km) 밖
    assert delivery_fee.haversine_km(*SUNRISE_CITY, 10.7412, 106.7019) > delivery_fee.SUNRISE_COMPLEX_RADIUS_KM


def test_in_sunrise_complex_zone_by_coords():
    assert delivery_fee.in_sunrise_complex_zone(*SUNRISE_CITY) is True
    assert delivery_fee.in_sunrise_complex_zone(*SUNRISE_CITYVIEW) is True
    # 건물 중심에서 반경 안쪽(핀·지오코딩 오차)도 같은 단지 — 약 0.17km 북쪽
    assert delivery_fee.in_sunrise_complex_zone(SUNRISE_CITY[0] + 0.0015, SUNRISE_CITY[1]) is True
    # 반경 밖: Lotte Mart(약 0.29km)·Midtown·약국
    assert delivery_fee.in_sunrise_complex_zone(10.7412, 106.7019) is False
    assert delivery_fee.in_sunrise_complex_zone(*MIDTOWN) is False
    assert delivery_fee.in_sunrise_complex_zone(SHOP_LAT, SHOP_LNG) is False
    for bad in (("abc", 106.7), (None, 106.7), (float("nan"), 106.7), (10.7, "x")):
        assert delivery_fee.in_sunrise_complex_zone(*bad) is False  # type: ignore[arg-type]


@pytest.mark.parametrize("lat, lng", [SUNRISE_CITY, SUNRISE_CITYVIEW])
@pytest.mark.parametrize(
    "subtotal, expected_fee, free_applied",
    [
        (0, 30_000, False),
        (120_000, 30_000, False),
        (300_000, 30_000, False),
        (499_999, 30_000, False),
        (500_000, 0, True),
        (900_000, 0, True),
    ],
)
def test_sunrise_complex_unified_fee_by_coords(lat, lng, subtotal, expected_fee, free_applied):
    zones = delivery_fee.default_zones()
    res = delivery_fee.calculate_delivery_fee(lat, lng, subtotal, zones)
    assert res["rule"] == "sunrise_complex_zone"
    assert res["sunrise_complex_zone"] is True
    assert res["delivery_fee_vnd"] == expected_fee
    assert res["fee_under_500k_vnd"] == 30_000 and res["fee_over_500k_vnd"] == 0
    assert res["sunrise_complex_fee_applied"] is (expected_fee > 0)
    assert res["sunrise_complex_free_applied"] is free_applied
    assert res["zone_free_applied"] is False
    assert res["in_free_radius"] is False  # Sunrise City(1.88km)처럼 2.5km 이내여도 단지 통일 요금이 우선
    assert res["steps"] == 0 and res["max_fee_applied"] is False
    assert res["sunrise_complex_fee_vnd"] == 30_000
    assert res["sunrise_complex_free_min_subtotal_vnd"] == 500_000
    assert res["sunrise_complex_text"] == SUNRISE_COMPLEX_TEXT
    assert SUNRISE_COMPLEX_TEXT in res["summary_message"]
    assert SUNRISE_COMPLEX_TEXT in res["reason"]
    assert f"배달비 {expected_fee:,}동" in res["reason"]


@pytest.mark.parametrize("lat, lng", [SUNRISE_CITY, SUNRISE_CITYVIEW])
def test_sunrise_complex_unified_fee_independent_of_zone_and_distance(lat, lng):
    # 지정 구역이 비어 있어도(구역 없음)·기본 구역이어도 같은 단지 통일 요금
    for zones in ([], delivery_fee.default_zones()):
        small = delivery_fee.calculate_delivery_fee(lat, lng, 300_000, zones, distance_km=1.0, distance_source="osrm")
        big = delivery_fee.calculate_delivery_fee(lat, lng, 500_000, zones, distance_km=1.0, distance_source="osrm")
        assert small["delivery_fee_vnd"] == 30_000 and small["rule"] == "sunrise_complex_zone"
        assert big["delivery_fee_vnd"] == 0 and big["rule"] == "sunrise_complex_zone"
    # 도로거리가 5km 로 나와도 단지 통일 요금은 그대로 30,000동(거리 단계 없음)
    far_calc = delivery_fee.calculate_delivery_fee(lat, lng, 300_000, [], distance_km=5.0, distance_source="osrm")
    assert far_calc["delivery_fee_vnd"] == 30_000 and far_calc["steps"] == 0


@pytest.mark.parametrize(
    "address, expected_lat, expected_lng",
    [
        ("Sunrise City", 10.7393, 106.7001),
        ("선라이즈 시티", 10.7393, 106.7001),
        ("Sunrise City Block W1 1205", 10.7393, 106.7001),
        ("선라이즈 시티 W1동 1205호", 10.7393, 106.7001),
        ("Sunrise Cityview", 10.7457, 106.7014),
        ("Sunrise City View", 10.7457, 106.7014),
        ("선라이즈 시티뷰", 10.7457, 106.7014),
        ("sunrise city view", 10.7457, 106.7014),
        ("Sunrise Cityview Block A 1205", 10.7457, 106.7014),
        ("선라이즈 시티뷰 A동 1205호", 10.7457, 106.7014),
    ],
)
def test_sunrise_city_and_cityview_addresses_match_same_complex(address, expected_lat, expected_lng):
    landmark = delivery_fee.match_landmark(address)
    assert landmark is not None and landmark["source"] == "landmark"
    assert (landmark["lat"], landmark["lng"]) == (expected_lat, expected_lng)
    assert delivery_fee.in_sunrise_complex_zone(landmark["lat"], landmark["lng"]) is True
    zones = delivery_fee.default_zones()
    small = delivery_fee.calculate_delivery_fee(landmark["lat"], landmark["lng"], 300_000, zones)
    big = delivery_fee.calculate_delivery_fee(landmark["lat"], landmark["lng"], 500_000, zones)
    assert small["delivery_fee_vnd"] == 30_000 and small["rule"] == "sunrise_complex_zone"
    assert big["delivery_fee_vnd"] == 0 and big["rule"] == "sunrise_complex_zone"


def test_sunrise_complex_api_by_coords_and_address(client, tmp_zones):
    assert tmp_zones.meta()["is_default"] is True

    for lat, lng in (SUNRISE_CITY, SUNRISE_CITYVIEW):
        small = client.post(
            "/api/delivery-fee", json={"lat": lat, "lng": lng, "subtotal_vnd": 300000}
        ).json()
        assert small["ok"] is True and small["estimated"] is True
        assert small["rule"] == "sunrise_complex_zone"
        assert small["delivery_fee_vnd"] == 30_000 == small["fee_under_500k_vnd"]
        assert small["fee_over_500k_vnd"] == 0
        assert small["sunrise_complex_zone"] is True
        assert small["sunrise_complex_fee_applied"] is True and small["sunrise_complex_free_applied"] is False
        assert small["sunrise_complex_fee_vnd"] == 30_000
        assert small["sunrise_complex_free_min_subtotal_vnd"] == 500_000
        assert small["sunrise_complex_text"] == SUNRISE_COMPLEX_TEXT
        assert SUNRISE_COMPLEX_TEXT in small["reason"] and SUNRISE_COMPLEX_TEXT in small["summary_message"]
        assert "배달비 30,000동" in small["reason"]
        assert small["in_free_radius"] is False

        big = client.post(
            "/api/delivery-fee", json={"lat": lat, "lng": lng, "subtotal_vnd": 500000}
        ).json()
        assert big["rule"] == "sunrise_complex_zone"
        assert big["delivery_fee_vnd"] == 0 and big["fee_under_500k_vnd"] == 30_000 and big["fee_over_500k_vnd"] == 0
        assert big["sunrise_complex_zone"] is True
        assert big["sunrise_complex_free_applied"] is True and big["sunrise_complex_fee_applied"] is False
        assert SUNRISE_COMPLEX_TEXT in big["summary_message"] and "50만동 이상" in big["summary_message"]

    # 주소(한글 별칭·동/호수 포함)로도 같은 단지 통일 요금 — 두 건물이어도 같은 금액
    for address in (
        "Sunrise City", "선라이즈 시티", "Sunrise City Block W1 1205", "선라이즈 시티 W1동 1205호",
        "Sunrise Cityview", "Sunrise City View", "선라이즈 시티뷰", "sunrise city view", "Sunrise Cityview Block A 1205",
    ):
        small = client.post("/api/delivery-fee", json={"address": address, "subtotal_vnd": 300000}).json()
        big = client.post("/api/delivery-fee", json={"address": address, "subtotal_vnd": 500000}).json()
        assert small["ok"] is True and small["estimated"] is True and small["source"] == "geocode", address
        assert small["rule"] == "sunrise_complex_zone" and small["delivery_fee_vnd"] == 30_000, address
        assert SUNRISE_COMPLEX_TEXT in small["reason"], address
        assert big["rule"] == "sunrise_complex_zone" and big["delivery_fee_vnd"] == 0, address


def test_order_at_sunrise_complex_uses_unified_fee(client, tmp_store, tmp_zones):
    # Sunrise City(도로 추정 1.88km, 2.5km 이내) 120,000동 주문 → 단지 통일 요금 30,000동
    small = client.post("/api/orders", json=_order_payload(
        delivery_lat=SUNRISE_CITY[0], delivery_lng=SUNRISE_CITY[1],
    )).json()["order"]
    assert small["delivery_fee_vnd"] == 30_000 and small["total_vnd"] == 150_000
    assert small["delivery_distance_km"] == pytest.approx(1.879, abs=0.01)
    assert SUNRISE_COMPLEX_TEXT in small["delivery_fee_reason"]
    assert small["delivery_fee_reason"].endswith("배달비 30,000동")

    # Sunrise Cityview 510,000동 주문 → 단지 통일 요금 50만동 이상 무료
    big = client.post("/api/orders", json=_order_payload(
        delivery_lat=SUNRISE_CITYVIEW[0], delivery_lng=SUNRISE_CITYVIEW[1],
        items=[{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 34}],
    )).json()["order"]
    assert big["subtotal_vnd"] == 510_000
    assert big["delivery_fee_vnd"] == 0 and big["total_vnd"] == 510_000
    assert big["delivery_fee_reason"] == "도로거리 약 2.69km · " + SUNRISE_COMPLEX_TEXT + " → 배달비 0동"


def test_phu_my_hung_and_happy_valley_are_free_within_2_5km():
    zones = delivery_fee.default_zones()
    for lat, lng in (PHU_MY_HUNG, (10.7299, 106.7131)):
        res = delivery_fee.calculate_delivery_fee(lat, lng, 120_000, zones)
        assert res["in_free_radius"] is True and res["rule"] == "free_radius" and res["delivery_fee_vnd"] == 0
    # 4.2km 지점(2.5km 초과)은 일반 요금 공식 그대로 → 30,000동
    south = delivery_fee.calculate_delivery_fee(10.7180, 106.7285, 300_000, [], distance_km=4.2, distance_source="osrm")
    assert south["in_free_radius"] is False and south["rule"] == "over_radius" and south["delivery_fee_vnd"] == 30_000


# ---------------------------------------------------------------------------
# 13. 빈홈 그랜드파크 정액 80,000동 · 지정 무료구역 안 최대 100,000동 상한
#     (상한은 50만동 이상 무료배달되는 지정 무료구역 안에서만 적용, 무료구역 밖은 상한 없음)
# ---------------------------------------------------------------------------

VINHOMES_GRAND_PARK_CENTER = (10.8430, 106.8407)
VINHOMES_GRAND_PARK_BOX_CORNER = (10.8555, 106.8550)   # 사각형 범위 안(중심 반경 1.5km 밖)
VINHOMES_GRAND_PARK_CIRCLE_EDGE = (10.8296, 106.8407)  # 사각형 남쪽 밖, 중심 반경 1.5km 안
NOT_VGP_SOUTH = (10.8250, 106.8407)                    # 빈홈 그랜드파크 일대 밖(중심에서 약 2km 남쪽)


def test_vinhomes_grand_park_fixed_80000_for_any_subtotal():
    zones = delivery_fee.default_zones()  # 저장 전 기본 빨간 무료구역(빈홈 그랜드파크는 구역 밖)
    for subtotal in (0, 120_000, 300_000, 499_999, 500_000, 600_000, 900_000):
        res = delivery_fee.calculate_delivery_fee(
            VINHOMES_GRAND_PARK_CENTER[0], VINHOMES_GRAND_PARK_CENTER[1], subtotal, zones,
            distance_km=27.0, distance_source="osrm",
        )
        assert res["in_free_radius"] is False and res["in_zone"] is False
        assert res["vinhomes_grand_park_zone"] is True and res["vinhomes_grand_park_fee_applied"] is True
        assert res["rule"] == "vinhomes_grand_park_zone"
        assert res["delivery_fee_vnd"] == 80_000 == res["vinhomes_grand_park_fee_vnd"]
        assert res["fee_under_500k_vnd"] == 80_000 and res["fee_over_500k_vnd"] == 80_000
        assert res["steps"] == 0 and res["max_fee_applied"] is False
        assert "빈홈 그랜드파크(Vinhomes Grand Park) 정액" in res["reason"]
        assert "배달비 80,000동" in res["reason"]
        assert "빈홈 그랜드파크(Vinhomes Grand Park)" in res["summary_message"]
        assert "정액 배달료 80,000동" in res["summary_message"]


def test_vinhomes_grand_park_zone_bounds_and_circle():
    # 사각형 범위(lat 10.8300~10.8560, lng 106.8280~106.8560)
    assert delivery_fee.in_vinhomes_grand_park_zone(*VINHOMES_GRAND_PARK_CENTER) is True
    assert delivery_fee.in_vinhomes_grand_park_zone(*VINHOMES_GRAND_PARK_BOX_CORNER) is True
    assert delivery_fee.in_vinhomes_grand_park_zone(10.8300, 106.8280) is True
    assert delivery_fee.in_vinhomes_grand_park_zone(10.8560, 106.8560) is True
    # 중심 반경 1.5km (사각형 밖으로 살짝 튀어나온 남쪽 가장자리)
    assert delivery_fee.in_vinhomes_grand_park_zone(*VINHOMES_GRAND_PARK_CIRCLE_EDGE) is True
    # 구역 밖
    assert delivery_fee.in_vinhomes_grand_park_zone(*NOT_VGP_SOUTH) is False
    assert delivery_fee.in_vinhomes_grand_park_zone(10.8290, 106.8407) is False  # 중심에서 약 1.55km 남쪽
    assert delivery_fee.in_vinhomes_grand_park_zone(SHOP_LAT, SHOP_LNG) is False
    assert delivery_fee.in_vinhomes_grand_park_zone("bad", "coords") is False

    # 사각형 모서리·원 가장자리 모두 80,000동 정액
    for lat, lng in (VINHOMES_GRAND_PARK_BOX_CORNER, VINHOMES_GRAND_PARK_CIRCLE_EDGE):
        res = delivery_fee.calculate_delivery_fee(lat, lng, 300_000, delivery_fee.default_zones(), distance_km=28.0)
        assert res["rule"] == "vinhomes_grand_park_zone" and res["delivery_fee_vnd"] == 80_000
    # 빈홈 그랜드파크 일대 밖(2km 남쪽)은 정액이 아니라 무료구역 밖 일반 공식 — 상한 없음
    outside = delivery_fee.calculate_delivery_fee(*NOT_VGP_SOUTH, 300_000, delivery_fee.default_zones(), distance_km=26.0)
    assert outside["vinhomes_grand_park_zone"] is False and outside["rule"] == "over_radius"
    assert outside["in_zone"] is False and outside["max_fee_applied"] is False
    assert outside["delivery_fee_vnd"] == 140_000  # steps=ceil((26-2.5)/2)=12 → 30,000 + 11*10,000


def test_vinhomes_grand_park_landmark_matching():
    for query in (
        "Vinhomes Grand Park",
        "Vinhomes Grand Park, Long Bình, Thủ Đức",
        "빈홈 그랜드파크",
        "빈홈그랜드파크 101동 1205호",
    ):
        hit = delivery_fee.match_landmark(query)
        assert hit is not None, query
        assert hit["source"] == "landmark"
        assert (hit["lat"], hit["lng"]) == VINHOMES_GRAND_PARK_CENTER
        assert "Vinhomes Grand Park" in hit["display_name"]
    assert delivery_fee.HCMC_LANDMARK_COORDS["vinhomes grand park"][2] == "Vinhomes Grand Park, Long Bình, Thủ Đức, Hồ Chí Minh"
    assert delivery_fee.HCMC_LANDMARK_COORDS["빈홈 그랜드파크"][:2] == VINHOMES_GRAND_PARK_CENTER
    assert delivery_fee.HCMC_LANDMARK_COORDS["빈홈그랜드파크"][:2] == VINHOMES_GRAND_PARK_CENTER


def test_in_zone_under_500k_long_distance_capped_at_100000():
    # 지정 무료구역(ZONE_POLYGON) 안, 500,000동 미만, 도로거리 25km:
    # 공식 원요금 = 30,000 + ceil((25-2.5)/2 - eps)=12 → 30,000 + 11*10,000 = 140,000동 → 상한 100,000동
    res = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 120_000, [ZONE_POLYGON], distance_km=25.0, distance_source="osrm"
    )
    assert res["in_zone"] is True and res["zone_free_applied"] is False
    assert res["rule"] == "zone_under_min"
    assert res["delivery_fee_vnd"] == 100_000 == res["max_delivery_fee_vnd"]
    assert res["max_fee_applied"] is True
    assert res["fee_under_500k_vnd"] == 100_000 and res["fee_over_500k_vnd"] == 0
    assert res["steps"] == 12  # 거리 칸 수는 그대로
    assert "최대 100,000동 상한 적용" in res["reason"]
    assert "배달비 100,000동" in res["reason"]
    assert "500,000동 미만 시에는 도로거리 약 25.0km 기준 배달료 100,000동(최대 100,000동 상한 적용)이 청구됩니다." in res["summary_message"]

    # 같은 구역 + 500,000동 이상 → 기존과 동일하게 0동 무료
    big = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 500_000, [ZONE_POLYGON], distance_km=25.0, distance_source="osrm"
    )
    assert big["rule"] == "free_zone" and big["zone_free_applied"] is True
    assert big["delivery_fee_vnd"] == 0 and big["max_fee_applied"] is False
    assert big["fee_under_500k_vnd"] == 100_000 and big["fee_over_500k_vnd"] == 0

    # 상한 미만 구간은 공식 그대로 (16km → 90,000동)
    under = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 120_000, [ZONE_POLYGON], distance_km=16.0, distance_source="osrm"
    )
    assert under["rule"] == "zone_under_min" and under["delivery_fee_vnd"] == 90_000
    assert under["steps"] == 7 and under["max_fee_applied"] is False
    assert "상한" not in under["reason"]

    # 딱 100,000동(17km → steps 8 → 30,000 + 7*10,000)은 상한 적용 표시 없음
    exact = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 120_000, [ZONE_POLYGON], distance_km=17.0, distance_source="osrm"
    )
    assert exact["delivery_fee_vnd"] == 100_000 and exact["max_fee_applied"] is False
    assert "상한" not in exact["reason"]

    # 18.6km → 원요금 110,000동 → 상한 100,000동
    over = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 120_000, [ZONE_POLYGON], distance_km=18.6, distance_source="osrm"
    )
    assert over["delivery_fee_vnd"] == 100_000 and over["max_fee_applied"] is True
    assert over["steps"] == 9

    # 기본 빨간 무료구역(벤탄시장) 안에서도 같은 상한이 적용된다
    bt = delivery_fee.calculate_delivery_fee(
        *BEN_THANH, 120_000, delivery_fee.default_zones(), distance_km=25.0, distance_source="osrm"
    )
    assert bt["in_zone"] is True and bt["rule"] == "zone_under_min"
    assert bt["delivery_fee_vnd"] == 100_000 and bt["max_fee_applied"] is True


def test_out_of_zone_long_distance_has_no_cap():
    # 무료구역 밖(빈홈 그랜드파크 제외)은 상한 없이 거리 공식 그대로
    for distance_km, expected_fee, expected_steps in (
        (18.6, 110_000, 9),
        (25.0, 140_000, 12),
        (30.132, 160_000, 14),
    ):
        res = delivery_fee.calculate_delivery_fee(
            NOT_VGP_SOUTH[0], NOT_VGP_SOUTH[1], 900_000, [], distance_km=distance_km, distance_source="osrm"
        )
        assert res["in_zone"] is False and res["rule"] == "over_radius"
        assert res["max_fee_applied"] is False
        assert res["delivery_fee_vnd"] == expected_fee == res["fee_under_500k_vnd"] == res["fee_over_500k_vnd"]
        assert res["steps"] == expected_steps
        assert "상한" not in res["reason"]
        assert f"배달비 {expected_fee:,}동" in res["reason"]

    # 같은 25km 라도 지정 무료구역 안(50만동 미만)이면 상한 100,000동 — 구역 안/밖 차이
    in_zone = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 120_000, [ZONE_POLYGON], distance_km=25.0, distance_source="osrm"
    )
    out_zone = delivery_fee.calculate_delivery_fee(
        FAR_3KM_LAT, FAR_3KM_LNG, 120_000, [], distance_km=25.0, distance_source="osrm"
    )
    assert in_zone["delivery_fee_vnd"] == 100_000 and out_zone["delivery_fee_vnd"] == 140_000


def test_vinhomes_grand_park_and_cap_through_api(client, tmp_zones, monkeypatch):
    # 기본 빨간 무료구역이 자동 적용되는 상태
    assert tmp_zones.meta()["is_default"] is True

    def fake_urlopen(request, timeout=None):
        # 모든 OSRM 도로거리 조회를 25km 로 돌려준다
        return _fake_urlopen_response({"code": "Ok", "routes": [{"distance": 25000.0}]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    delivery_fee.clear_road_distance_cache()

    # 빈홈 그랜드파크 좌표 — 300,000동/600,000동 모두 80,000동 정액
    for subtotal in (300_000, 600_000):
        vgp = client.post(
            "/api/delivery-fee",
            json={"lat": VINHOMES_GRAND_PARK_CENTER[0], "lng": VINHOMES_GRAND_PARK_CENTER[1], "subtotal_vnd": subtotal},
        ).json()
        assert vgp["ok"] is True and vgp["estimated"] is True
        assert vgp["distance_km"] == 25.0 and vgp["distance_source"] == "osrm"
        assert vgp["in_zone"] is False
        assert vgp["rule"] == "vinhomes_grand_park_zone"
        assert vgp["vinhomes_grand_park_zone"] is True and vgp["vinhomes_grand_park_fee_applied"] is True
        assert vgp["delivery_fee_vnd"] == 80_000 and vgp["fee_under_500k_vnd"] == 80_000 and vgp["fee_over_500k_vnd"] == 80_000
        assert vgp["max_fee_applied"] is False and vgp["max_delivery_fee_vnd"] == 100_000
        assert "빈홈 그랜드파크" in vgp["summary_message"] and "80,000동" in vgp["summary_message"]
        assert "빈홈 그랜드파크(Vinhomes Grand Park) 정액" in vgp["reason"]

    # 주소 "빈홈그랜드파크" → 내장 사전(10.8430, 106.8407) → 80,000동
    by_addr = client.post(
        "/api/delivery-fee", json={"address": "빈홈그랜드파크 101동", "subtotal_vnd": 300_000}
    ).json()
    assert by_addr["ok"] is True and by_addr["estimated"] is True and by_addr["source"] == "geocode"
    assert by_addr["lat"] == 10.843 and by_addr["lng"] == 106.8407
    assert by_addr["rule"] == "vinhomes_grand_park_zone" and by_addr["delivery_fee_vnd"] == 80_000

    # 빨간 지정 무료구역 안(벤탄시장) + 500,000동 미만 + 25km → 최대 100,000동 상한
    bt_small = client.post(
        "/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 120_000}
    ).json()
    assert bt_small["in_zone"] is True and bt_small["rule"] == "zone_under_min"
    assert bt_small["delivery_fee_vnd"] == 100_000 and bt_small["max_fee_applied"] is True
    assert "최대 100,000동 상한 적용" in bt_small["reason"]
    bt_big = client.post(
        "/api/delivery-fee", json={"lat": BEN_THANH[0], "lng": BEN_THANH[1], "subtotal_vnd": 500_000}
    ).json()
    assert bt_big["rule"] == "free_zone" and bt_big["delivery_fee_vnd"] == 0

    # 무료구역 밖(빈홈 그랜드파크 제외) + 25km → 상한 없이 140,000동
    out = client.post(
        "/api/delivery-fee", json={"lat": 10.9000, "lng": 106.8000, "subtotal_vnd": 900_000}
    ).json()
    assert out["in_zone"] is False and out["vinhomes_grand_park_zone"] is False
    assert out["rule"] == "over_radius" and out["max_fee_applied"] is False
    assert out["delivery_fee_vnd"] == 140_000
    assert out["fee_under_500k_vnd"] == out["fee_over_500k_vnd"] == 140_000


def test_pin_and_zone_maps_use_carto_fallback_and_invalidate_size(client):
    """모바일 WebView 지도 타일 회색 문제 — CartoDB Voyager 폴백 + invalidateSize 100/300/600ms."""
    chat_html = client.get("/chat").text
    admin_html = client.get("/admin").text
    for html in (chat_html, admin_html):
        assert "/api/map-tile/{z}/{x}/{y}.png" in html
        assert "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}" in html
        assert "carto.com" not in html
        assert "function addLeafletTiles(map)" in html
        assert 'primaryTiles.on("tileerror"' in html
        assert 'primaryTiles.on("tileload"' in html
        assert "setTimeout(() => { if (!anyLoaded) switchToFallback(); }, 4000);" in html
        assert "function switchToFallback()" in html and "fallbackTiles.addTo(map)" in html
        assert "function invalidateMapSoon(map)" in html
        assert "[100, 300, 600].forEach((ms) => setTimeout(() => { try { if (map) map.invalidateSize(); } catch (e) { /* ignore */ } }, ms));" in html
        assert "addLeafletTiles(map);" in html
    assert "invalidateMapSoon(pinState.map);" in chat_html
    assert "invalidateMapSoon(state.zoneMap);" in admin_html
    bad_tile = client.get("/api/map-tile/99/0/0.png")
    assert bad_tile.status_code == 404


# ---------------------------------------------------------------------------
# 12. 그랩 스타일 실시간 주소·아파트 자동완성 (내장 랜드마크 + Goong + Photon 폴백)
# ---------------------------------------------------------------------------

def test_autocomplete_address_prefers_builtin_landmarks_without_network(monkeypatch):
    monkeypatch.delenv("GOONG_API_KEY", raising=False)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    def boom(request, timeout=None):
        raise AssertionError("랜드마크로 limit 을 채우면 외부 요청을 하지 않는다")
    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", boom)

    # 'mas' 만 쳐도 Masteri 단지들이 Grab 스타일로 나온다
    mas = delivery_fee.autocomplete_address("mas")
    assert 1 <= len(mas) <= 6
    labels = [item["label"] for item in mas]
    assert any("Masteri An Phú" in label for label in labels)
    assert any("Masteri Thảo Điền" in label and "T5" not in label for label in labels)
    assert any("Masteri Centre Point" in label for label in labels)
    assert any("Masteri Thảo Điền - T5" in label for label in labels)
    for item in mas:
        assert item["source"] == "landmark"
        assert item["label"] and isinstance(item["sublabel"], str)
        assert isinstance(item["lat"], float) and isinstance(item["lng"], float)

    # 한글 부분 일치 — '해피' → 해피밸리(해피밸리=Happy Valley)
    happy = delivery_fee.autocomplete_address("해피")
    assert happy and happy[0]["source"] == "landmark"
    assert happy[0]["label"].startswith("Happy Valley")
    assert happy[0]["lat"] == 10.7294 or any(abs(h["lat"] - 10.7299) < 1e-6 for h in happy)

    # '선라이즈' 부분 일치
    sunrise = delivery_fee.autocomplete_address("선라이즈")
    assert len(sunrise) >= 2 and all(item["source"] == "landmark" for item in sunrise)

    # 2글자 미만은 빈 목록, limit 준수
    assert delivery_fee.autocomplete_address("m") == []
    assert delivery_fee.autocomplete_address("  ") == []
    assert len(delivery_fee.autocomplete_address("mas", limit=2)) == 2


def test_autocomplete_address_goong_api_params_and_dedupe(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    seen = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        parts = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parts.query)
        seen.append((parts.path, qs, request.get_header("User-agent")))
        assert parts.netloc == "rsapi.goong.io" and parts.path == "/Place/AutoComplete"
        return _fake_urlopen_response({
            "status": "OK",
            "predictions": [
                {
                    "place_id": "dup_landmark",
                    "description": "Masteri Centre Point, An Phú, Thủ Đức, Hồ Chí Minh",
                    "structured_formatting": {
                        "main_text": "Masteri Centre Point",
                        "secondary_text": "An Phú, Thủ Đức, Hồ Chí Minh",
                    },
                },
                {
                    "place_id": "goong_mcp_c",
                    "description": "Masteri Centre Point - Tòa C, An Phú, Thủ Đức, Hồ Chí Minh",
                    "structured_formatting": {
                        "main_text": "Masteri Centre Point - Tòa C",
                        "secondary_text": "An Phú, Thủ Đức, Hồ Chí Minh",
                    },
                },
                {
                    "place_id": "goong_mcp_c_dup",
                    "description": "Masteri Centre Point - Tòa C, An Phú, Thủ Đức, Hồ Chí Minh",
                    "structured_formatting": {
                        "main_text": "Masteri Centre Point - Tòa C",
                        "secondary_text": "An Phú, Thủ Đức, Hồ Chí Minh",
                    },
                },
            ],
        })

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    result = delivery_fee.autocomplete_address("masteri centre")
    # 내장 랜드마크가 먼저, 이어서 Goong 후보(중복 place_id·랜드마크 중복은 제거)
    assert result[0]["source"] == "landmark" and "Masteri Centre Point" in result[0]["label"]
    goong_items = [item for item in result if item["source"] == "goong"]
    assert len(goong_items) == 1
    g = goong_items[0]
    assert g["label"] == "Masteri Centre Point - Tòa C"
    assert g["main_text"] == "Masteri Centre Point - Tòa C"
    assert g["secondary_text"] == "An Phú, Thủ Đức, Hồ Chí Minh"
    assert g["description"].startswith("Masteri Centre Point - Tòa C")
    assert g["place_id"] == "goong_mcp_c"

    path, qs, ua = seen[0]
    assert qs["input"] == ["masteri centre"]
    assert qs["location"] == ["10.7293,106.7070"]
    assert qs["radius"] == ["30000"]
    assert qs["limit"] == ["6"]
    assert qs["api_key"] == [GOONG_KEY]
    assert ua and "woori" in ua.lower()


def test_autocomplete_address_goong_failure_and_missing_key_fall_back_to_photon(monkeypatch):
    photon_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [106.7014, 10.7457]},
                "properties": {
                    "name": "Sunrise Boulevard",
                    "street": "Nguyễn Hữu Thọ",
                    "district": "Tân Hưng",
                    "city": "Hồ Chí Minh",
                    "osm_key": "building",
                    "osm_value": "apartments",
                },
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [105.8542, 21.0285]},  # 하노이 → 제외
                "properties": {"name": "Hà Nội Landmark", "city": "Hà Nội"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [106.7001, 10.7393]},
                "properties": {"name": "Sunrise Park", "district": "Tân Hưng", "city": "Hồ Chí Minh"},
            },
        ],
    }
    calls = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        parts = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parts.query)
        calls.append((parts.netloc + parts.path, qs, request.get_header("User-agent")))
        if parts.netloc == "rsapi.goong.io":
            raise OSError("goong down")
        assert parts.netloc == "photon.komoot.io" and parts.path == "/api/"
        return _fake_urlopen_response(photon_payload)

    # Goong 키가 있어도 실패하면 Photon 폴백
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    result = delivery_fee.autocomplete_address("sunrise")
    photon_items = [item for item in result if item["source"] == "photon"]
    assert len(photon_items) == 2
    assert photon_items[0]["label"] == "Sunrise Boulevard"
    assert photon_items[0]["lat"] == 10.7457 and photon_items[0]["lng"] == 106.7014
    assert "Tân Hưng" in photon_items[0]["sublabel"]
    assert calls[0][0] == "rsapi.goong.io/Place/AutoComplete"
    photon_call = [c for c in calls if c[0] == "photon.komoot.io/api/"][0]
    assert photon_call[1]["q"] == ["sunrise"]
    assert "lat" in photon_call[1] and "lon" in photon_call[1] and photon_call[1]["limit"] == ["6"]
    assert photon_call[2]

    # Goong 키가 없으면 곧바로 Photon 폴백
    monkeypatch.delenv("GOONG_API_KEY", raising=False)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    calls.clear()
    result2 = delivery_fee.autocomplete_address("sunrise")
    assert [item["source"] for item in result2 if item["source"] == "photon"]
    assert all(call[0] != "rsapi.goong.io/Place/AutoComplete" for call in calls)


def test_get_place_detail_calls_goong_with_user_agent(monkeypatch):
    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    seen = []

    def fake_urlopen(request, timeout=None):
        parts = urllib.parse.urlsplit(request.full_url)
        seen.append((parts.netloc, parts.path, urllib.parse.parse_qs(parts.query), request.get_header("User-agent")))
        return _fake_urlopen_response({
            "status": "OK",
            "result": {
                "name": "Masteri Thảo Điền - T5",
                "formatted_address": "Masteri Thảo Điền - T5, Thảo Điền, Thủ Đức, Hồ Chí Minh",
                "geometry": {"location": {"lat": 10.8028, "lng": 106.7424}},
            },
        })

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    detail = delivery_fee.get_place_detail("place_abc123")
    assert detail == {
        "lat": 10.8028,
        "lng": 106.7424,
        "formatted_address": "Masteri Thảo Điền - T5, Thảo Điền, Thủ Đức, Hồ Chí Minh",
        "name": "Masteri Thảo Điền - T5",
    }
    assert seen[0][0] == "rsapi.goong.io" and seen[0][1] == "/Place/Detail"
    assert seen[0][2]["place_id"] == ["place_abc123"] and seen[0][2]["api_key"] == [GOONG_KEY]
    assert seen[0][3] and "woori" in seen[0][3].lower()

    # 빈 place_id · 키 없음 · 결과 없음은 None
    assert delivery_fee.get_place_detail("") is None
    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call")))
    monkeypatch.delenv("GOONG_API_KEY", raising=False)
    monkeypatch.setattr(delivery_fee, "GOONG_API_KEY", "")
    assert delivery_fee.get_place_detail("place_abc123") is None

    monkeypatch.setenv("GOONG_API_KEY", GOONG_KEY)
    monkeypatch.setattr(
        delivery_fee.urllib.request, "urlopen",
        lambda request, timeout=None: _fake_urlopen_response({"status": "ZERO_RESULTS", "result": {}}),
    )
    assert delivery_fee.get_place_detail("missing") is None


def test_address_autocomplete_and_detail_api(client, monkeypatch):
    calls = []

    def fake_autocomplete(q, limit=6):
        calls.append((q, limit))
        return [{
            "label": "Masteri Thảo Điền", "sublabel": "Xa Lộ Hà Nội, Thảo Điền, Thủ Đức",
            "lat": 10.8023, "lng": 106.7412, "source": "landmark",
        }]

    monkeypatch.setattr(delivery_fee, "autocomplete_address", fake_autocomplete)
    resp = client.get("/api/address-autocomplete", params={"q": "mas"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["suggestions"][0]["label"] == "Masteri Thảo Điền"
    assert body["suggestions"][0]["source"] == "landmark"
    assert resp.headers.get("cache-control") == "no-store"
    assert calls == [("mas", 6)]

    # 2글자 미만이면 서버가 빈 목록 (autocomplete_address 호출 안 함)
    calls.clear()
    short = client.get("/api/address-autocomplete", params={"q": "m"}).json()
    assert short == {"ok": True, "suggestions": []} and calls == []
    assert client.get("/api/address-autocomplete").json() == {"ok": True, "suggestions": []}

    # 장소 상세
    monkeypatch.setattr(
        delivery_fee, "get_place_detail",
        lambda place_id: {
            "lat": 10.8028, "lng": 106.7424,
            "formatted_address": "Masteri Thảo Điền - T5, Thảo Điền, Thủ Đức, Hồ Chí Minh",
            "name": "Masteri Thảo Điền - T5",
        } if place_id == "p_t5" else None,
    )
    detail = client.get("/api/address-detail", params={"place_id": "p_t5"})
    assert detail.status_code == 200
    d = detail.json()
    assert d["ok"] is True and d["lat"] == 10.8028 and d["lng"] == 106.7424
    assert d["address"].startswith("Masteri Thảo Điền - T5")
    assert d["name"] == "Masteri Thảo Điền - T5"

    missing = client.get("/api/address-detail")
    assert missing.status_code == 400 and missing.json()["ok"] is False
    unknown = client.get("/api/address-detail", params={"place_id": "nope"})
    assert unknown.status_code == 404 and unknown.json()["ok"] is False


def test_chat_page_has_grab_style_address_autocomplete_dropdown(client):
    html = client.get("/chat").text
    # 드롭다운 컨테이너 (지도 모달 검색창 + 주문서 주소 입력창)
    assert 'id="pinSuggestions"' in html and 'id="addressSuggestions"' in html
    assert 'id="pinSearchInput"' in html and 'id="fAddress"' in html
    assert 'class="addr-suggestions hidden"' in html
    assert ".addr-suggestions" in html and ".addr-suggestion-main" in html and ".addr-suggestion-sub" in html
    # 250ms 디바운스 · 2글자 이상 · 두 API 호출 · 바깥 클릭 닫기
    assert "const ADDRESS_SUGGEST_DEBOUNCE_MS = 250;" in html
    assert "const ADDRESS_SUGGEST_MIN_CHARS = 2;" in html
    assert 'fetch("/api/address-autocomplete?q=" + encodeURIComponent(q))' in html
    assert 'fetch("/api/address-detail?place_id=" + encodeURIComponent(placeId))' in html
    assert 'setupAddressSuggestions("pinSearchInput", "pinSuggestions", pickPinSuggestion);' in html
    assert 'setupAddressSuggestions("fAddress", "addressSuggestions", pickAddressSuggestion);' in html
    assert "function pickPinSuggestion(item)" in html and "function pickAddressSuggestion(item)" in html
    assert "document.addEventListener(\"click\", (ev) => {" in html
    assert "hideAddressSuggestions(listId);" in html
    assert "requestFeeByCoords(lat, lng, addr);" in html
    assert "placePinAt(lat, lng, null, desc);" in html
