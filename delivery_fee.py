# -*- coding: utf-8 -*-
"""우리약국(호치민) 배달비 자동 계산 — 도로 주행거리(OSRM·폴백) · 지정 구역(폴리곤/원) · 배달비 규칙 · 내장 사전·Goong·Nominatim 지오코딩.

우리약국 배달비 정책
- 우리약국 위치: 996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000
  (좌표 10.729335, 106.707028 — Nominatim 지오코딩 확인값. 약국 지도·거리 계산의 기준점)
- 배달 가능 지역: 호치민 전역
- 배달비 규칙 (거리 = 실제 도로 주행거리)
    1) 약국에서 도로거리 2.5km 이내                    → 무료 (0동)
    2) 사장님이 지도에 지정한 구역 안 + 상품 합계 500,000동 이상 → 무료 (0동)
    3) 그 외(또는 지정 구역이라도 500,000동 미만이고 2.5km 초과) → 기본 30,000동 + 추가 2km당 10,000동
       steps = max(1, math.ceil((distance_km - 2.5) / 2.0))
       delivery_fee = 30_000 + (steps - 1) * 10_000
       (2.51~4.5km = 30,000동, 4.51~6.5km = 40,000동, 6.51~8.5km = 50,000동, 12.51~14.5km = 80,000동)
       · 사장님이 지도에 지정한 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만이면
         최대 배달료 100,000동 상한(max_delivery_fee_vnd)을 적용한다: delivery_fee = min(100_000, raw_fee)
       · 무료구역 밖에서는 상한을 두지 않고 거리 공식 그대로 계산한다.
    4) 빈홈 그랜드파크(Vinhomes Grand Park) 일대 → 주문금액과 관계없이 정액 80,000동 (구역 밖)
       rule = "vinhomes_grand_park_zone"
    5) Sunrise City · Sunrise Cityview 단지(두 건물 좌표 각각 반경 0.25km) → 같은 단지 동일 요금
       500,000동 미만 30,000동 / 500,000동 이상 무료 (2.5km 무료 반경·지정 구역보다 우선)
       rule = "sunrise_complex_zone"
       — 두 건물이 2.5km 무료 반경 안팎으로 갈려 같은 단지인데 배달료가 달라지던 문제를 막는다.
         건물 좌표는 그대로 두어 자동완성·거리 표시·기사님 지도 길찾기는 실제 건물을 가리킨다.
  · 그 외 구역별 예외 요금은 없습니다.

도로 주행거리
- OSRM 공개 API (https://router.project-osrm.org/route/v1/driving/{SHOP_LNG},{SHOP_LAT};{lng},{lat}?overview=false)
  · 타임아웃 3.5초, (round(lat, 4), round(lng, 4)) 키로 10분 캐시.
  · OSRM 호출 실패·타임아웃·응답 오류 시 안전 폴백: 직선거리(haversine) * 1.4 (도로 보정 계수, source="estimated_road").

저장
- 주문 저장소(orders.py)·AI 설정(ai_settings.py)과 같은 SQLite 파일(ORDERS_DB_PATH, 기본 orders.db)의
  settings 테이블에 `delivery_free_zones` (JSON 문자열) 로 저장한다.
- 사장님이 한 번도 저장한 적이 없으면(설정 키 없음) 코드에 내장된 기본 무료구역
  DEFAULT_DELIVERY_FREE_ZONES (빨간 테두리: 타오디엔·도심·7군·나베, 이름
  "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)", min_order_vnd 500000)이 자동 적용된다.
  /admin [🗺️ 배달 구역 설정] 에서 이 구역을 보고 수정·추가·삭제할 수 있고,
  한 번 저장하거나 삭제(빈 목록 [] 포함)하면 그 내용이 DB 에 남아 계속 유지된다.
- 지정 구역 모양
    · 폴리곤: {"id": "...", "name": "푸미흥", "type": "polygon", "points": [[lat, lng], ...], "min_order_vnd": 500000}
    · 원    : {"id": "...", "name": "7군 반경 4km", "type": "circle", "center": [lat, lng], "radius_m": 4000, "min_order_vnd": 500000}
    min_order_vnd 를 생략하면 500,000동이다.

지오코딩 (다단계 체인)
1) 내장 호치민 아파트·건물 사전 HCMC_LANDMARK_COORDS — 'sunrise city view', 'Happy Valley', '해피밸리' 같은
   아파트·건물명을 부분 문자열 매칭(가장 긴 키 우선)으로 바로 찾는다. 네트워크 요청 없음.
   · 라틴 문자 키는 단어 경계로만 매칭해 'sala' 가 'salad' 같은 단어에 걸리지 않게 한다.
   · 'phu my hung' / '푸미흥' 은 단독 검색(호치민·7군 같은 광역 한정어만 붙은 경우)일 때만 사용한다.
2) Goong Maps 지오코딩 (GOONG_API_KEY 가 설정돼 있을 때만) — 베트남 주소·건물 검색에 강하다.
   · Forward Geocode API https://rsapi.goong.io/Geocode?address={query}&api_key={key} (타임아웃 4초).
     results[0].geometry.location(lat, lng)·formatted_address 가 호치민 범위(lat 10.35~11.15, lng 106.35~107.05) 안이면
     source="goong" 으로 반환한다. 호치민 밖 결과는 무시한다.
   · Geocode 가 못 찾거나 실패하면 Place/AutoComplete → Place/Detail 로 한 번 더 찾아본다.
   · 모두 실패하면 예외 없이 다음 단계(Nominatim → Photon)로 안전 폴백한다.
   · GOONG_API_KEY 는 모듈 상수와 함께 호출 시점의 os.environ.get("GOONG_API_KEY") 도 읽는다(테스트·동적 반영).
3) Nominatim OpenStreetMap 검색 API (https://nominatim.openstreetmap.org/search)
   · 호치민시 viewbox 바이어스, countrycodes=vn, 타임아웃 4초, 실패(네트워크 오류·결과 없음) 시 예외 대신 None.
   · 원문 → 단순화 주소(_simplify_address) → 동·호수·블럭 토큰을 걷어낸 핵심 이름(strip_building_tokens) 순으로 재검색.
     예) 'Happy Valley Block I, B-12-05' → 'Happy Valley', 'Sunrise Cityview Block A 1205' → 'Sunrise Cityview'
     (손님이 입력한 원문 주소는 그대로 두고 지오코딩 검색어로만 토큰을 걷어낸다.)
   · 같은 주소는 10분 캐시하고, 외부 요청 간격은 Nominatim 이용 정책에 맞춰 최소 1.1초로 제한한다.
4) Photon (https://photon.komoot.io/api/) 폴백 — 'Ho Chi Minh' 을 붙이지 않고 q=원문, 약국 좌표 바이어스(lat/lon), limit=5.
   · 결과가 호치민 범위(lat 10.35~11.15, lng 106.35~107.05) 안에 있어야 하고,
     'Thành phố Hồ Chí Minh' 같은 도시명 자체(중심점)는 건너뛰며, 실제 장소/도로/건물을 우선 채택한다.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from orders import now_vn

# ---------------------------------------------------------------------------
# 상수 — 우리약국 위치 · 배달비 정책
# ---------------------------------------------------------------------------

SHOP_NAME = "우리약국(호치민)"
# 정확한 출발지: 996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000
# (Nominatim 지오코딩 결과 10.7293345, 106.7070283 → 소수점 6자리)
SHOP_ADDRESS = "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000"
SHOP_LAT = 10.729335
SHOP_LNG = 106.707028

FREE_RADIUS_KM = 2.5
ZONE_FREE_MIN_SUBTOTAL_VND = 500_000
# 2.5km 초과 시 기본 배달비 + 추가 2km당 10,000동
BASE_FEE_VND = 30_000
STEP_FEE_VND = 10_000
STEP_KM = 2.0

# 빈홈 그랜드파크(Vinhomes Grand Park) 정액 배달료 — 지정 무료구역 밖이므로 주문금액과 관계없이 80,000동
VINHOMES_GRAND_PARK_FEE_VND = 80_000
VINHOMES_GRAND_PARK_CENTER_LAT = 10.8430
VINHOMES_GRAND_PARK_CENTER_LNG = 106.8407
VINHOMES_GRAND_PARK_RADIUS_KM = 1.5
# lat_min, lat_max, lng_min, lng_max — 중심 반경 1.5km 와 합집합으로 판정한다
VINHOMES_GRAND_PARK_BOUNDS = (10.8300, 10.8560, 106.8280, 106.8560)

# 최대 배달료 상한 — 지정 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만일 때만 적용
# (무료구역 밖은 상한 없이 거리 공식 그대로)
MAX_DELIVERY_FEE_VND = 100_000

# 특수 요금 구역 없음 — 모든 지역이 단일 공식으로 계산된다
# (예전 Sunrise City / Midtown / Sunrise Riverside 구역별 예외 요금은 제거).
SPECIAL_ZONES: tuple[dict[str, Any], ...] = ()

# 도로 주행거리 (OSRM 공개 API) · 실패 시 직선거리 * 1.4 폴백
OSRM_ROUTE_URL = "https://router.project-osrm.org/route/v1/driving"
OSRM_TIMEOUT = 3.5
OSRM_USER_AGENT = "woori-pharmacy-order/1.0 (our pharmacy Ho Chi Minh delivery road distance lookup)"
ROAD_DISTANCE_CACHE_TTL = 600.0
ROAD_DISTANCE_FACTOR = 1.4

EARTH_RADIUS_KM = 6371.0088
# 경계값(정확히 2.5km·4.5km·6.5km)이 부동소수점 오차로 다음 구간으로 넘어가지 않도록 하는 여유값
RADIUS_EPS_KM = 1e-9

# 지정 구역 저장 제한
MAX_ZONES = 100
MAX_ZONE_NAME_LEN = 60
MAX_POLYGON_POINTS = 300
MIN_POLYGON_POINTS = 3
MIN_CIRCLE_RADIUS_M = 50.0
MAX_CIRCLE_RADIUS_M = 30_000.0

# 호치민시 대략적 범위 (Nominatim viewbox: left, top, right, bottom)
HCMC_VIEWBOX = (106.30, 11.20, 107.20, 10.30)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_TIMEOUT = 4.0
NOMINATIM_USER_AGENT = "woori-pharmacy-order/1.0 (our pharmacy Ho Chi Minh delivery fee lookup)"
NOMINATIM_MIN_INTERVAL = 1.1
GEOCODE_CACHE_TTL = 600.0

# Goong Maps 지오코딩 (베트남 전용) — GOONG_API_KEY 가 설정돼 있을 때만 Nominatim 앞 단계로 사용
# 모듈 상수와 별개로 호출 시점의 os.environ.get("GOONG_API_KEY") 도 읽는다(goong_api_key()).
GOONG_API_KEY = os.environ.get("GOONG_API_KEY", "").strip()
GOONG_GEOCODE_URL = "https://rsapi.goong.io/Geocode"
GOONG_AUTOCOMPLETE_URL = "https://rsapi.goong.io/Place/AutoComplete"
GOONG_PLACE_DETAIL_URL = "https://rsapi.goong.io/Place/Detail"
GOONG_TIMEOUT = 4.0
GOONG_USER_AGENT = NOMINATIM_USER_AGENT
GOONG_AUTOCOMPLETE_LIMIT = 3

# Photon (komoot) 지오코딩 폴백 — Nominatim 이 못 찾았을 때만
PHOTON_URL = "https://photon.komoot.io/api/"
PHOTON_TIMEOUT = NOMINATIM_TIMEOUT
PHOTON_USER_AGENT = NOMINATIM_USER_AGENT
PHOTON_LIMIT = 5
# Photon 결과는 호치민시 범위 안의 좌표만 채택
HCMC_LAT_RANGE = (10.35, 11.15)
HCMC_LNG_RANGE = (106.35, 107.05)
# 도시명 자체를 가리키는 결과(중심점)는 채택하지 않는다 — 예: 'Thành phố Hồ Chí Minh' (place=city)
PHOTON_CITY_SKIP_NAMES = {
    "thanh pho ho chi minh",
    "ho chi minh",
    "ho chi minh city",
    "tp hcm",
    "tphcm",
    "hcm",
    "sai gon",
    "saigon",
}
# 광역 지명(place=city/state/country 등)은 실제 장소·도로·건물보다 뒤로
PHOTON_BROAD_PLACE_VALUES = {"city", "state", "country", "county", "region", "province"}

# 내장 호치민 주요 아파트·건물 사전 (키: 소문자·악센트 제거 기준 지명 → (lat, lng, 표시 주소))
# 부분 문자열 매칭은 가장 긴 키 우선 — 'sunrise city view' 가 'sunrise city' 보다 먼저 잡힌다.
HCMC_LANDMARK_COORDS: dict[str, tuple[float, float, str]] = {
    "sunrise cityview": (10.7457, 106.7014, "Sunrise Cityview, Nguyễn Hữu Thọ, Tân Hưng, Quận 7"),
    "sunrise city view": (10.7457, 106.7014, "Sunrise Cityview, Nguyễn Hữu Thọ, Tân Hưng, Quận 7"),
    "선라이즈 시티뷰": (10.7457, 106.7014, "Sunrise Cityview, Nguyễn Hữu Thọ, Tân Hưng, Quận 7"),
    "sunrise city": (10.7393, 106.7001, "Sunrise City, Nguyễn Hữu Thọ, Tân Hưng, Quận 7"),
    "선라이즈 시티": (10.7393, 106.7001, "Sunrise City, Nguyễn Hữu Thọ, Tân Hưng, Quận 7"),
    "sunrise riverside": (10.6975, 106.7060, "Sunrise Riverside, Phước Kiển, Nhà Bè"),
    "선라이즈 리버사이드": (10.6975, 106.7060, "Sunrise Riverside, Phước Kiển, Nhà Bè"),
    # Happy Valley 단지 — 동·게이트별 좌표(GrabMaps 전체 동 위치 사진 핀)
    # 영문 'happy valley block X' / 'happy valley X', 한글 '해피밸리 X동' / '해피밸리 X' 모두 지원
    "happy valley block a": (10.7297, 106.7145, "Happy Valley Block A, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley a": (10.7297, 106.7145, "Happy Valley Block A, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 a동": (10.7297, 106.7145, "Happy Valley Block A, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 a": (10.7297, 106.7145, "Happy Valley Block A, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block b": (10.7289, 106.7140, "Happy Valley Block B, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley b": (10.7289, 106.7140, "Happy Valley Block B, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 b동": (10.7289, 106.7140, "Happy Valley Block B, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 b": (10.7289, 106.7140, "Happy Valley Block B, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block c": (10.7289, 106.7128, "Happy Valley Block C, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley c": (10.7289, 106.7128, "Happy Valley Block C, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 c동": (10.7289, 106.7128, "Happy Valley Block C, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 c": (10.7289, 106.7128, "Happy Valley Block C, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block h": (10.7299, 106.7141, "Happy Valley Block H, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley h": (10.7299, 106.7141, "Happy Valley Block H, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 h동": (10.7299, 106.7141, "Happy Valley Block H, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 h": (10.7299, 106.7141, "Happy Valley Block H, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block i": (10.7299, 106.7131, "Happy Valley Block I, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley i": (10.7299, 106.7131, "Happy Valley Block I, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 i동": (10.7299, 106.7131, "Happy Valley Block I, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 i": (10.7299, 106.7131, "Happy Valley Block I, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block k": (10.7299, 106.7125, "Happy Valley Block K, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley k": (10.7299, 106.7125, "Happy Valley Block K, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 k동": (10.7299, 106.7125, "Happy Valley Block K, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 k": (10.7299, 106.7125, "Happy Valley Block K, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block m": (10.7310, 106.7133, "Happy Valley Block M, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley m": (10.7310, 106.7133, "Happy Valley Block M, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 m동": (10.7310, 106.7133, "Happy Valley Block M, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 m": (10.7310, 106.7133, "Happy Valley Block M, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block n": (10.7308, 106.7124, "Happy Valley Block N, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley n": (10.7308, 106.7124, "Happy Valley Block N, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 n동": (10.7308, 106.7124, "Happy Valley Block N, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 n": (10.7308, 106.7124, "Happy Valley Block N, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley block p": (10.7316, 106.7121, "Happy Valley Block P, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley p": (10.7316, 106.7121, "Happy Valley Block P, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 p동": (10.7316, 106.7121, "Happy Valley Block P, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 p": (10.7316, 106.7121, "Happy Valley Block P, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley gate r15": (10.7304, 106.7121, "Happy Valley Gate R15, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley r15": (10.7304, 106.7121, "Happy Valley Gate R15, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 r15": (10.7304, 106.7121, "Happy Valley Gate R15, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley gate r18": (10.7293, 106.7121, "Happy Valley Gate R18, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley r18": (10.7293, 106.7121, "Happy Valley Gate R18, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리 r18": (10.7293, 106.7121, "Happy Valley Gate R18, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "happy valley": (10.7294, 106.7135, "Happy Valley, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "해피밸리": (10.7294, 106.7135, "Happy Valley, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "scenic valley": (10.7308, 106.7175, "Scenic Valley 1, Phú Mỹ Hưng, Tân Mỹ, Quận 7"),
    "scenic valley 1": (10.7308, 106.7175, "Scenic Valley 1, Phú Mỹ Hưng, Tân Mỹ, Quận 7"),
    "시닉밸리": (10.7308, 106.7175, "Scenic Valley 1, Phú Mỹ Hưng, Tân Mỹ, Quận 7"),
    "시닉밸리 1": (10.7308, 106.7175, "Scenic Valley 1, Phú Mỹ Hưng, Tân Mỹ, Quận 7"),
    "scenic valley 1 gate 1": (10.7302, 106.7177, "Scenic Valley 1 Gate 1, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 1번 게이트": (10.7302, 106.7177, "Scenic Valley 1 Gate 1, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 1 gate 2": (10.7315, 106.7164, "Scenic Valley 1 Gate 2, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 2번 게이트": (10.7315, 106.7164, "Scenic Valley 1 Gate 2, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 1 gate 3": (10.7312, 106.7185, "Scenic Valley 1 Gate 3, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 3번 게이트": (10.7312, 106.7185, "Scenic Valley 1 Gate 3, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block c": (10.7305, 106.7176, "Scenic Valley 1 Block C, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 c동": (10.7305, 106.7176, "Scenic Valley 1 Block C, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block f": (10.7308, 106.7175, "Scenic Valley 1 Block F, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 f동": (10.7308, 106.7175, "Scenic Valley 1 Block F, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block e": (10.7318, 106.7173, "Scenic Valley 1 Block E, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 e동": (10.7318, 106.7173, "Scenic Valley 1 Block E, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 1 block d": (10.7315, 106.7168, "Scenic Valley 1 Block D, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block d": (10.7315, 106.7168, "Scenic Valley 1 Block D, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 d동": (10.7315, 106.7168, "Scenic Valley 1 Block D, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block g": (10.7311, 106.7177, "Scenic Valley 1 Block G, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 g동": (10.7311, 106.7177, "Scenic Valley 1 Block G, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block h": (10.7303, 106.7174, "Scenic Valley 1 Block H, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 h동": (10.7303, 106.7174, "Scenic Valley 1 Block H, Phú Mỹ Hưng, Quận 7"),
    "scenic valley block i": (10.7306, 106.7179, "Scenic Valley 1 Block I, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 i동": (10.7306, 106.7179, "Scenic Valley 1 Block I, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 2": (10.7310, 106.7191, "Scenic Valley 2, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 2": (10.7310, 106.7191, "Scenic Valley 2, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 2 block a": (10.7308, 106.7186, "Scenic Valley 2 Block A, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 2 a동": (10.7308, 106.7186, "Scenic Valley 2 Block A, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 2 block b": (10.7310, 106.7191, "Scenic Valley 2 Block B, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 2 b동": (10.7310, 106.7191, "Scenic Valley 2 Block B, Phú Mỹ Hưng, Quận 7"),
    "scenic valley 2 block c": (10.7314, 106.7195, "Scenic Valley 2 Block C, Phú Mỹ Hưng, Quận 7"),
    "시닉밸리 2 c동": (10.7314, 106.7195, "Scenic Valley 2 Block C, Phú Mỹ Hưng, Quận 7"),
    "sky garden": (10.7312, 106.7076, "Sky Garden, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "스카이가든": (10.7312, 106.7076, "Sky Garden, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "midtown": (10.7248, 106.7285, "Midtown, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "미드타운": (10.7248, 106.7285, "Midtown, Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "crescent mall": (10.7291, 106.7191, "Crescent Mall, Tôn Dật Tiên, Tân Phú, Quận 7"),
    "크레센트몰": (10.7291, 106.7191, "Crescent Mall, Tôn Dật Tiên, Tân Phú, Quận 7"),
    "sc vivocity": (10.7302, 106.7037, "SC VivoCity, Nguyễn Văn Linh, Tân Phong, Quận 7"),
    "비보시티": (10.7302, 106.7037, "SC VivoCity, Nguyễn Văn Linh, Tân Phong, Quận 7"),
    "lotte mart": (10.7412, 106.7019, "Lotte Mart Nguyễn Thị Thập, Tân Phú, Quận 7"),
    "롯데마트": (10.7412, 106.7019, "Lotte Mart Nguyễn Thị Thập, Tân Phú, Quận 7"),
    "landmark 81": (10.7951, 106.7219, "Vinpearl Landmark 81, Vinhomes Central Park, Bình Thạnh"),
    "랜드마크81": (10.7951, 106.7219, "Vinpearl Landmark 81, Vinhomes Central Park, Bình Thạnh"),
    "vinhomes central park": (10.7951, 106.7219, "Vinhomes Central Park, Bình Thạnh"),
    "vinhomes grand park": (10.8430, 106.8407, "Vinhomes Grand Park, Long Bình, Thủ Đức, Hồ Chí Minh"),
    "빈홈 그랜드파크": (10.8430, 106.8407, "Vinhomes Grand Park, Long Bình, Thủ Đức, Hồ Chí Minh"),
    "빈홈그랜드파크": (10.8430, 106.8407, "Vinhomes Grand Park, Long Bình, Thủ Đức, Hồ Chí Minh"),
    # Masteri 단지들 — 'mas' 만 쳐도 Grab 스타일로 주르륵 (Goong Place/Detail 실측 좌표)
    "masteri an phu": (10.803612, 106.747184, "Masteri An Phú, Xa Lộ Hà Nội, Thảo Điền, Thủ Đức"),
    "masteri an phú": (10.803612, 106.747184, "Masteri An Phú, Xa Lộ Hà Nội, Thảo Điền, Thủ Đức"),
    "마스테리 안푸": (10.803612, 106.747184, "Masteri An Phú, Xa Lộ Hà Nội, Thảo Điền, Thủ Đức"),
    "masteri centre point": (10.799635, 106.750145, "Masteri Centre Point, An Phú, Thủ Đức"),
    "masteri center point": (10.799635, 106.750145, "Masteri Centre Point, An Phú, Thủ Đức"),
    "마스테리 센터포인트": (10.799635, 106.750145, "Masteri Centre Point, An Phú, Thủ Đức"),
    "masteri centre point vinhomes grand park": (10.840617, 106.840059, "Masteri Centre Point - Vinhomes Grand Park, Long Bình, Thủ Đức"),
    "masteri grand view": (10.803325, 106.777618, "Masteri Grand View, An Phú, Thủ Đức"),
    "masteri grandview": (10.803325, 106.777618, "Masteri Grand View, An Phú, Thủ Đức"),
    "마스테리 그랜드뷰": (10.803325, 106.777618, "Masteri Grand View, An Phú, Thủ Đức"),
    "masteri parkland": (10.803786, 106.748496, "Masteri Parkland, An Phú, Thủ Đức"),
    "마스테리 파크랜드": (10.803786, 106.748496, "Masteri Parkland, An Phú, Thủ Đức"),
    "masteri thao dien": (10.8023, 106.7412, "Masteri Thảo Điền, Xa Lộ Hà Nội, Thảo Điền, Quận 2"),
    "masteri thao dien tower 5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "masteri thao dien tower5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "masteri thao dien t5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "masteri thao dien - t5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "masteri thảo điền - t5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "materi thao dien tower 5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "materi thao dien tower5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "materi thao dien t5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "materi thao dien": (10.8023, 106.7412, "Masteri Thảo Điền, Xa Lộ Hà Nội, Thảo Điền, Quận 2"),
    "materi": (10.8023, 106.7412, "Masteri Thảo Điền, Xa Lộ Hà Nội, Thảo Điền, Quận 2"),
    "마스테리 타오디엔": (10.8023, 106.7412, "Masteri Thảo Điền, Xa Lộ Hà Nội, Thảo Điền, Quận 2"),
    "마스테리 타오디엔 5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "마스테리 타오디엔 t5": (10.8028, 106.7424, "Masteri Thảo Điền - T5"),
    "estella": (10.8018, 106.7484, "Estella Heights, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "estella heights": (10.8018, 106.7484, "Estella Heights, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "에스테라 하이츠": (10.8018, 106.7484, "Estella Heights, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "에스텔라 하이츠": (10.8018, 106.7484, "Estella Heights, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "에스텔라": (10.8018, 106.7484, "Estella Heights, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "the vista": (10.8026, 106.7524, "The Vista, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "더 비스타": (10.8026, 106.7524, "The Vista, Xa Lộ Hà Nội, An Phú, Quận 2"),
    "diamond island": (10.7810, 106.7453, "Diamond Island, Bình Trưng Tây, Quận 2"),
    "다이아몬드 아일랜드": (10.7810, 106.7453, "Diamond Island, Bình Trưng Tây, Quận 2"),
    "sala": (10.7720, 106.7240, "Sala Urban Area, An Lợi Đông, Quận 2"),
    "살라": (10.7720, 106.7240, "Sala Urban Area, An Lợi Đông, Quận 2"),
    "saigon pearl": (10.7905, 106.7186, "Saigon Pearl, Nguyễn Hữu Cảnh, Bình Thạnh"),
    "사이공펄": (10.7905, 106.7186, "Saigon Pearl, Nguyễn Hữu Cảnh, Bình Thạnh"),
    "phu my hung": (10.7293, 106.7070, "Phú Mỹ Hưng, Tân Phong, Quận 7"),
    "푸미흥": (10.7293, 106.7070, "Phú Mỹ Hưng, Tân Phong, Quận 7"),
}

# Sunrise City · Sunrise Cityview 단지 통일 요금 — 같은 단지인데 건물 위치에 따라 배달료가 달랐다.
#   Sunrise City(10.7393, 106.7001)  → 도로거리 약 1.88km (2.5km 이내 → 0동)
#   Sunrise Cityview(10.7457, 106.7014) → 도로거리 약 2.69km (2.5km 초과 → 30,000동, 50만동 이상 무료)
# 단지 안이면 두 건물 모두 같은 요금: 500,000동 미만 30,000동 / 500,000동 이상 무료 (rule="sunrise_complex_zone").
# 건물 좌표(HCMC_LANDMARK_COORDS)는 바꾸지 않아 자동완성·거리·기사님 구글지도 길찾기가 실제 건물을 가리킨다.
SUNRISE_COMPLEX_NAME = "Sunrise City · Sunrise Cityview"
SUNRISE_COMPLEX_FEE_VND = 30_000
SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND = 500_000
SUNRISE_COMPLEX_TEXT = (
    "Sunrise City · Sunrise Cityview 동일 요금: 50만동 미만 30,000동 / 50만동 이상 무료"
)
# 두 건물 좌표 각각 이 반경(km) 안이면 같은 단지로 본다. (가장 가까운 다른 건물 Lotte Mart 는 0.29km 밖)
SUNRISE_COMPLEX_RADIUS_KM = 0.25
SUNRISE_COMPLEX_CENTERS: tuple[tuple[float, float], ...] = (
    HCMC_LANDMARK_COORDS["sunrise city"][:2],
    HCMC_LANDMARK_COORDS["sunrise cityview"][:2],
)

# 단독 검색일 때만 쓰는 광역 지명 키 (예: '푸미흥', 'Phú Mỹ Hưng')
LANDMARK_STANDALONE_ONLY_KEYS = {"phu my hung", "푸미흥"}
# 단독 검색 판정에서 함께 지워 볼 광역 한정어 (도시·군·나라 이름)
LANDMARK_GENERIC_WORDS = (
    "thanh pho ho chi minh",
    "ho chi minh city",
    "ho chi minh",
    "tp hcm",
    "tphcm",
    "hcm",
    "viet nam",
    "vietnam",
    "district 7",
    "quan 7",
    "q7",
    "호치민시",
    "호치민",
    "베트남",
    "7군",
    "7구",
)

SETTINGS_KEY = "delivery_free_zones"
SETTINGS_UPDATED_KEY = "delivery_free_zones_updated_at"

# 내장 기본 무료구역 — 사장님이 보내 준 빨간 테두리 지도(타오디엔·안푸 에스테라 하이츠·도심·7군·나베) 꼭짓점 17개 (시계 방향, [lat, lng])
# 나베(Nhà Bè) 남쪽 삼각형(Phạm Hữu Lầu 이남, lat < 10.694 부근)은 50만동 무료구역에서 제외한다.
DEFAULT_ZONE_ID = "default-hcmc-500k"
DEFAULT_ZONE_NAME = "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"
DEFAULT_ZONE_POINTS: list[list[float]] = [
    [10.8125, 106.7340],  # 타오디엔 최북단 강변
    [10.8060, 106.7435],  # 타오디엔 동쪽
    [10.8045, 106.7510],  # 안푸 에스테라 하이츠 일대
    [10.7830, 106.7565],  # 안푸 / 레반틴 병원 서쪽
    [10.7680, 106.7680],  # 보찌꽁 / 깟라이 대교 인근
    [10.7420, 106.7540],  # 푸미 다리 동쪽
    [10.7395, 106.7455],  # 강 굽이 안쪽
    [10.7200, 106.7470],  # 푸투언 / 다오찌
    [10.6945, 106.7395],  # 나베 Phạm Hữu Lầu 동쪽
    [10.6940, 106.7150],  # 나베 Phạm Hữu Lầu · Nguyễn Hữu Thọ 교차점 (이남 제외)
    [10.6960, 106.6880],  # 나베 서쪽 / DT826C 인근
    [10.7250, 106.6675],  # 빈찬 읍4 / 응우옌반린 서쪽
    [10.7530, 106.6620],  # 5군·8군 서쪽 경계
    [10.7740, 106.6660],  # 10군 / 3/2 거리 서쪽
    [10.7850, 106.6820],  # 3군 / 까익망탕탐
    [10.7935, 106.6965],  # 옥황사 / 티응에
    [10.8045, 106.7160],  # 빈탄 / QL13 / 사이공 대교
]
DEFAULT_DELIVERY_FREE_ZONES: list[dict] = [
    {
        "id": DEFAULT_ZONE_ID,
        "name": DEFAULT_ZONE_NAME,
        "type": "polygon",
        "min_order_vnd": ZONE_FREE_MIN_SUBTOTAL_VND,
        "points": [list(p) for p in DEFAULT_ZONE_POINTS],
    }
]

MAX_ZONE_MIN_ORDER_VND = 50_000_000

# 화면·안내에 그대로 쓰는 짧은 배달비 안내 문구
ZONE_FREE_TEXT = "지정 구역 500,000동 이상 무료"
OVER_RADIUS_TEXT = "도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동"
MAX_DELIVERY_FEE_TEXT = f"지정 무료구역 500,000동 미만 시 최대 {MAX_DELIVERY_FEE_VND:,}동"
VINHOMES_GRAND_PARK_TEXT = f"빈홈 그랜드파크 정액 {VINHOMES_GRAND_PARK_FEE_VND:,}동"


class DeliveryZoneError(ValueError):
    """지정 구역 입력 오류."""

    def __init__(self, message: str, code: str = "invalid", status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


# ---------------------------------------------------------------------------
# 거리 · 포함 판정
# ---------------------------------------------------------------------------

def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """두 위도·경도 사이의 대원 거리(km)."""
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    d_phi = phi2 - phi1
    d_lambda = math.radians(float(lng2) - float(lng1))
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    a = min(1.0, max(0.0, a))
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def distance_km(
    lat: float,
    lng: float,
    origin_lat: float = SHOP_LAT,
    origin_lng: float = SHOP_LNG,
) -> float:
    """(lat, lng) 이 우리약국(기본값)에서 얼마나 떨어져 있는지 직선거리(haversine) km."""
    return haversine_km(origin_lat, origin_lng, lat, lng)


# ---------------------------------------------------------------------------
# 도로 주행거리 (OSRM 공개 API · 타임아웃 3.5초 · 4자리 반올림 키 10분 캐시 · 실패 시 직선*1.4)
# ---------------------------------------------------------------------------

_OSRM_LOCK = threading.Lock()
_OSRM_CACHE: dict[tuple[float, float], tuple[float, dict]] = {}


def clear_road_distance_cache() -> None:
    """도로 주행거리 캐시를 비운다(테스트용)."""
    with _OSRM_LOCK:
        _OSRM_CACHE.clear()


def _osrm_route_url(lat: float, lng: float) -> str:
    return f"{OSRM_ROUTE_URL}/{SHOP_LNG},{SHOP_LAT};{lng},{lat}?overview=false"


def _osrm_distance_km(lat: float, lng: float, timeout: float = OSRM_TIMEOUT) -> float | None:
    """OSRM 공개 API로 우리약국 → (lat, lng) 도로 주행거리(km). 실패·타임아웃 시 None."""
    url = _osrm_route_url(lat, lng)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": OSRM_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
            body = response.read().decode("utf-8", "ignore")
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 - OSRM 실패는 예외 대신 None (직선*1.4 폴백)
        return None
    if not isinstance(payload, dict) or payload.get("code") != "Ok":
        return None
    routes = payload.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        return None
    raw = routes[0].get("distance")
    if isinstance(raw, bool):
        return None
    try:
        meters = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(meters) or meters < 0:
        return None
    return meters / 1000.0


def get_road_distance_info(lat: float, lng: float, timeout: float = OSRM_TIMEOUT) -> dict:
    """도로 주행거리 정보를 돌려준다.

    반환: {"distance_km": 도로거리(km), "source": "osrm" | "estimated_road", "straight_distance_km": 직선거리(km)}
    OSRM 호출이 실패하거나 타임아웃되면 직선거리 * 1.4 (ROAD_DISTANCE_FACTOR) 로 폴백한다.
    """
    coords = parse_coords(lat, lng)
    if coords is None:
        raise DeliveryZoneError("배달 위치 좌표가 올바르지 않습니다.", code="invalid_coords")
    lat_f, lng_f = coords
    straight = haversine_km(SHOP_LAT, SHOP_LNG, lat_f, lng_f)
    key = (round(lat_f, 4), round(lng_f, 4))
    now = time.time()
    with _OSRM_LOCK:
        hit = _OSRM_CACHE.get(key)
        if hit and now - hit[0] < ROAD_DISTANCE_CACHE_TTL:
            return dict(hit[1])
    osrm_km = _osrm_distance_km(lat_f, lng_f, timeout)
    if osrm_km is not None and math.isfinite(osrm_km) and osrm_km >= 0:
        info = {"distance_km": round(osrm_km, 3), "source": "osrm", "straight_distance_km": round(straight, 3)}
    else:
        info = {
            "distance_km": round(straight * ROAD_DISTANCE_FACTOR, 3),
            "source": "estimated_road",
            "straight_distance_km": round(straight, 3),
        }
    with _OSRM_LOCK:
        _OSRM_CACHE[key] = (time.time(), info)
    return dict(info)


# ---------------------------------------------------------------------------
# 🛵 배달 도착 예정 시간(ETA) — Google Maps Distance Matrix(키 있으면) → OSRM 도로 주행시간
# ---------------------------------------------------------------------------

# Google Maps Platform API 키는 아래 환경변수 이름 중 하나로 둔다 (Render 대시보드 Environment).
GOOGLE_MAPS_API_KEY_ENV_NAMES = ("GOOGLE_MAPS_API_KEY", "GOOGLE_MAPS_KEY", "GOOGLE_MAP_API_KEY")
GOOGLE_DISTANCE_MATRIX_URL = "https://maps.googleapis.com/maps/api/distancematrix/json"


def google_maps_api_key() -> str:
    """설정된 Google Maps API 키 — 없으면 빈 문자열."""
    for name in GOOGLE_MAPS_API_KEY_ENV_NAMES:
        value = str(os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _finite_number(value: Any) -> float | None:
    """bool·비숫자·NaN·음수를 걸러내고 유한한 0 이상 숫자만 돌려준다."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _get_json_url(url: str, timeout: float) -> dict | None:
    """고정 https 주소에서 JSON 객체를 읽는다. 실패·타임아웃 시 None."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": OSRM_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
            body = response.read().decode("utf-8", "ignore")
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 - 외부 경로 API 실패는 예외 대신 None
        return None
    return payload if isinstance(payload, dict) else None


def _osrm_route(lat: float, lng: float, timeout: float = OSRM_TIMEOUT) -> dict | None:
    """OSRM 공개 API로 우리약국 → (lat, lng) 도로 주행거리(km)·주행시간(초). 실패 시 None."""
    payload = _get_json_url(_osrm_route_url(lat, lng), timeout)
    if payload is None or payload.get("code") != "Ok":
        return None
    routes = payload.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        return None
    route = routes[0]
    duration = _finite_number(route.get("duration"))
    if duration is None:
        return None
    distance = _finite_number(route.get("distance"))
    return {
        "distance_km": round(distance / 1000.0, 3) if distance is not None else None,
        "duration_seconds": duration,
    }


def _google_route(lat: float, lng: float, timeout: float = OSRM_TIMEOUT) -> dict | None:
    """Google Maps Distance Matrix(운전 · departure_time=now 로 실시간 교통 반영). 키 없음·실패 시 None."""
    api_key = google_maps_api_key()
    if not api_key:
        return None
    params = urllib.parse.urlencode(
        {
            "origins": f"{SHOP_LAT},{SHOP_LNG}",
            "destinations": f"{lat},{lng}",
            "mode": "driving",
            "departure_time": "now",
            "language": "ko",
            "key": api_key,
        }
    )
    payload = _get_json_url(f"{GOOGLE_DISTANCE_MATRIX_URL}?{params}", timeout)
    if payload is None or payload.get("status") != "OK":
        return None
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return None
    elements = rows[0].get("elements")
    if not isinstance(elements, list) or not elements or not isinstance(elements[0], dict):
        return None
    element = elements[0]
    if element.get("status") != "OK":
        return None
    duration_block = element.get("duration_in_traffic") or element.get("duration")
    duration = _finite_number(duration_block.get("value") if isinstance(duration_block, dict) else None)
    if duration is None:
        return None
    distance_block = element.get("distance")
    distance = _finite_number(distance_block.get("value") if isinstance(distance_block, dict) else None)
    return {
        "distance_km": round(distance / 1000.0, 3) if distance is not None else None,
        "duration_seconds": duration,
    }


def eta_minutes_from_seconds(seconds: Any) -> int | None:
    """주행시간(초) → 정수 분(반올림, 최소 1분). 숫자가 아니면 None."""
    sec = _finite_number(seconds)
    if sec is None:
        return None
    return max(1, int(sec / 60.0 + 0.5))


def estimate_eta(lat: Any, lng: Any, timeout: float = OSRM_TIMEOUT) -> dict:
    """약국 고정 좌표 → (lat, lng) 배달 예상 소요시간.

    1) Google Maps API 키(GOOGLE_MAPS_API_KEY 등)가 있으면 Distance Matrix(운전·실시간 교통) 우선
    2) 없거나 실패하면 OSRM 도로 주행시간(duration) 사용 — eta_minutes = max(1, round(duration_s / 60))
    3) 둘 다 실패하거나 좌표가 올바르지 않으면 가짜 숫자 없이 eta_minutes=None, source="none"
    반환: {"eta_minutes": int|None, "distance_km": float|None, "source": "google"|"osrm"|"none"}
    """
    coords = parse_coords(lat, lng)
    if coords is None:
        return {"eta_minutes": None, "distance_km": None, "source": "none"}
    lat_f, lng_f = coords
    google = _google_route(lat_f, lng_f, timeout)
    if google is not None:
        minutes = eta_minutes_from_seconds(google.get("duration_seconds"))
        if minutes is not None:
            return {"eta_minutes": minutes, "distance_km": google.get("distance_km"), "source": "google"}
    osrm = _osrm_route(lat_f, lng_f, timeout)
    if osrm is not None:
        minutes = eta_minutes_from_seconds(osrm.get("duration_seconds"))
        if minutes is not None:
            return {"eta_minutes": minutes, "distance_km": osrm.get("distance_km"), "source": "osrm"}
    # 외부 경로 API 가 모두 실패 — 참고 거리(직선 * 도로 보정계수)만 추정값으로 돌려주고 ETA 는 비운다
    distance_km = round(haversine_km(SHOP_LAT, SHOP_LNG, lat_f, lng_f) * ROAD_DISTANCE_FACTOR, 3)
    return {"eta_minutes": None, "distance_km": distance_km, "source": "none"}


# ---------------------------------------------------------------------------
# 주소·아파트 실시간 자동완성 (그랩 스타일) — 내장 랜드마크 + Goong Place/AutoComplete + Photon 폴백
# ---------------------------------------------------------------------------

ADDRESS_AUTOCOMPLETE_LIMIT = 6
ADDRESS_AUTOCOMPLETE_MIN_CHARS = 2
ADDRESS_AUTOCOMPLETE_LOCATION = "10.7293,106.7070"  # 푸미흥(약국) 기준
ADDRESS_AUTOCOMPLETE_RADIUS_M = 30000


def _split_landmark_display_name(display_name: str) -> tuple[str, str]:
    """'Happy Valley Block A, Phú Mỹ Hưng, ...' → ('Happy Valley Block A', 'Phú Mỹ Hưng, ...')."""
    text = str(display_name or "").strip()
    if "," in text:
        head, tail = text.split(",", 1)
        return head.strip(), tail.strip()
    return text, ""


def _landmark_autocomplete(query: str, limit: int) -> list[dict]:
    """내장 HCMC_LANDMARK_COORDS 에서 query 부분 일치 후보를 우선 추림."""
    norm_q = _normalize_landmark_text(query)
    if not norm_q:
        return []
    compact_q = norm_q.replace(" ", "")
    scored: list[tuple[int, int, int, str]] = []
    for idx, key in enumerate(HCMC_LANDMARK_COORDS):
        norm_key = _LANDMARK_NORM_KEYS[key]
        compact_key = norm_key.replace(" ", "")
        if norm_q in norm_key:
            rank = 0 if norm_key.startswith(norm_q) else 1
        elif compact_q and compact_q in compact_key:
            rank = 2 if compact_key.startswith(compact_q) else 3
        else:
            continue
        scored.append((rank, len(norm_key), idx, key))
    scored.sort()
    out: list[dict] = []
    seen: set[tuple] = set()
    for _, _, _, key in scored:
        lat, lng, display_name = HCMC_LANDMARK_COORDS[key]
        label, sublabel = _split_landmark_display_name(display_name)
        dedupe_key = (round(float(lat), 5), round(float(lng), 5), label.lower())
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append({
            "label": label,
            "sublabel": sublabel,
            "lat": lat,
            "lng": lng,
            "source": "landmark",
        })
        if len(out) >= limit:
            break
    return out


def _goong_autocomplete(query: str, api_key: str, limit: int, timeout: float) -> list[dict]:
    """Goong Place/AutoComplete → 후보 목록. 실패 시 빈 목록."""
    payload = _goong_get_json(
        GOONG_AUTOCOMPLETE_URL,
        {
            "input": query,
            "location": ADDRESS_AUTOCOMPLETE_LOCATION,
            "radius": str(ADDRESS_AUTOCOMPLETE_RADIUS_M),
            "limit": str(limit),
            "api_key": api_key,
        },
        timeout,
    )
    if not isinstance(payload, dict):
        return []
    predictions = payload.get("predictions")
    if not isinstance(predictions, list):
        return []
    out: list[dict] = []
    for item in predictions:
        if not isinstance(item, dict):
            continue
        description = str(item.get("description") or "").strip()
        formatting = item.get("structured_formatting") if isinstance(item.get("structured_formatting"), dict) else {}
        main_text = str(formatting.get("main_text") or "").strip()
        secondary_text = str(formatting.get("secondary_text") or "").strip()
        if not main_text and description:
            main_text = description.split(",")[0].strip()
        if not secondary_text and description:
            if description.startswith(main_text):
                secondary_text = description[len(main_text):].lstrip(", ").strip()
            else:
                secondary_text = description
        if not description:
            description = ", ".join(part for part in (main_text, secondary_text) if part)
        if not (main_text or description):
            continue
        out.append({
            "label": main_text or description,
            "sublabel": secondary_text,
            "main_text": main_text or description,
            "secondary_text": secondary_text,
            "description": description,
            "place_id": str(item.get("place_id") or "").strip(),
            "source": "goong",
        })
        if len(out) >= limit:
            break
    return out


def _photon_autocomplete(query: str, limit: int, timeout: float) -> list[dict]:
    """Photon(photon.komoot.io) 폴백 — 호치민 인근 후보 목록. 실패 시 빈 목록."""
    params = {
        "q": query,
        "lat": str(SHOP_LAT),
        "lon": str(SHOP_LNG),
        "limit": str(limit),
    }
    url = PHOTON_URL + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": PHOTON_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
            body = response.read().decode("utf-8", "ignore")
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 - 자동완성 실패는 예외 대신 빈 목록
        return []
    if not isinstance(payload, dict):
        return []
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        return []
    out: list[dict] = []
    seen: set[tuple] = set()
    for feature in features:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            continue
        # GeoJSON 좌표는 [경도(lon), 위도(lat)]
        pair = parse_coords(coords[1], coords[0])
        if pair is None:
            continue
        lat, lng = pair
        if not _in_hcmc_range(lat, lng):
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        osm_key = str(props.get("osm_key") or "")
        osm_value = str(props.get("osm_value") or "")
        norm_name = _normalize_landmark_text(props.get("name"))
        if norm_name in PHOTON_CITY_SKIP_NAMES and (osm_key == "place" or not osm_key):
            continue
        display_name = _photon_display_name(props)
        street = " ".join(
            part for part in (str(props.get("housenumber") or "").strip(), str(props.get("street") or "").strip()) if part
        )
        label = str(props.get("name") or "").strip() or street or str(props.get("district") or "").strip() or str(props.get("city") or "").strip() or display_name
        label, fallback_sub = _split_landmark_display_name(label)
        sub_parts: list[str] = []
        for part in (street if street != label else "", str(props.get("district") or "").strip(), str(props.get("city") or "").strip()):
            if part and part != label and part not in sub_parts:
                sub_parts.append(part)
        sublabel = ", ".join(sub_parts) if sub_parts else fallback_sub
        dedupe_key = (round(round(lat, 6), 5), round(round(lng, 6), 5), label.lower())
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append({
            "label": label,
            "sublabel": sublabel,
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "description": display_name,
            "source": "photon",
        })
        if len(out) >= limit:
            break
    return out


def autocomplete_address(query: str, limit: int = ADDRESS_AUTOCOMPLETE_LIMIT) -> list[dict]:
    """그랩 스타일 실시간 주소·아파트 후보 목록.

    1) 내장 랜드마크(HCMC_LANDMARK_COORDS) 부분 일치 우선
    2) GOONG_API_KEY 가 있으면 Goong Place/AutoComplete (location=10.7293,106.7070, radius=30000)
    3) 키가 없거나 Goong 실패·결과 없음 → Photon 폴백 (호치민 인근만)
    """
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    try:
        limit = max(1, min(int(limit), 12))
    except (TypeError, ValueError):
        limit = ADDRESS_AUTOCOMPLETE_LIMIT
    if len(q) < ADDRESS_AUTOCOMPLETE_MIN_CHARS:
        return []
    results = _landmark_autocomplete(q, limit)
    seen_labels: set[str] = {_normalize_landmark_text(item.get("label")) for item in results}
    seen_place_ids: set[str] = set()

    def _merge(items: list[dict]) -> None:
        for item in items:
            if len(results) >= limit:
                break
            label_key = _normalize_landmark_text(item.get("label") or item.get("main_text") or item.get("description"))
            place_id = str(item.get("place_id") or "").strip()
            if label_key and label_key in seen_labels:
                continue
            if place_id and place_id in seen_place_ids:
                continue
            if label_key:
                seen_labels.add(label_key)
            if place_id:
                seen_place_ids.add(place_id)
            results.append(item)

    api_key = goong_api_key()
    goong_items: list[dict] = []
    if api_key:
        goong_items = _goong_autocomplete(q, api_key, limit, GOONG_TIMEOUT)
        _merge(goong_items)
    if not goong_items and len(results) < limit:
        _merge(_photon_autocomplete(q, limit, PHOTON_TIMEOUT))
    return results[:limit]


def get_place_detail(place_id: str) -> dict | None:
    """Goong Place/Detail 로 place_id 좌표·주소 조회 → {lat, lng, formatted_address, name} 또는 None."""
    pid = str(place_id or "").strip()
    if not pid:
        return None
    api_key = goong_api_key()
    if not api_key:
        return None
    payload = _goong_get_json(
        GOONG_PLACE_DETAIL_URL,
        {"place_id": pid, "api_key": api_key},
        GOONG_TIMEOUT,
    )
    if not isinstance(payload, dict):
        return None
    item = payload.get("result")
    if not isinstance(item, dict):
        return None
    geometry = item.get("geometry")
    location = geometry.get("location") if isinstance(geometry, dict) else None
    if not isinstance(location, dict):
        return None
    coords = parse_coords(location.get("lat"), location.get("lng"))
    if coords is None:
        return None
    return {
        "lat": round(coords[0], 6),
        "lng": round(coords[1], 6),
        "formatted_address": str(item.get("formatted_address") or ""),
        "name": str(item.get("name") or ""),
    }


def get_road_distance_km(lat: float, lng: float, timeout: float = OSRM_TIMEOUT) -> float:
    """우리약국 → (lat, lng) 도로 주행거리(km). OSRM 실패 시 직선거리 * 1.4."""
    return float(get_road_distance_info(lat, lng, timeout)["distance_km"])


def parse_coords(lat: Any, lng: Any) -> tuple[float, float] | None:
    """위도·경도 입력을 검사해 (lat, lng) 실수 쌍으로. 잘못됐으면 None."""
    if lat is None or lng is None or isinstance(lat, bool) or isinstance(lng, bool):
        return None
    try:
        la = float(lat)
        ln = float(lng)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(la) and math.isfinite(ln)):
        return None
    if not (-90.0 <= la <= 90.0 and -180.0 <= ln <= 180.0):
        return None
    if abs(la) < 1e-9 and abs(ln) < 1e-9:  # (0, 0) 은 위치 없음으로 본다
        return None
    return la, ln


def _point_pair(raw: Any) -> tuple[float, float] | None:
    """[lat, lng] 또는 {"lat": .., "lng": ..} 에서 좌표를 읽는다."""
    if isinstance(raw, dict):
        return parse_coords(raw.get("lat", raw.get("latitude")), raw.get("lng", raw.get("lon", raw.get("longitude"))))
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        return parse_coords(raw[0], raw[1])
    return None


def _polygon_points(polygon: Any) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    if not isinstance(polygon, (list, tuple)):
        return points
    for raw in polygon:
        pair = _point_pair(raw)
        if pair is not None:
            points.append(pair)
    return points


def point_in_polygon(lat: float, lng: float, polygon: Any) -> bool:
    """Ray casting — (lat, lng) 이 다각형 안(경계 대략 포함)인지."""
    pts = _polygon_points(polygon)
    if len(pts) < MIN_POLYGON_POINTS:
        return False
    y = float(lat)
    x = float(lng)
    inside = False
    n = len(pts)
    j = n - 1
    for i in range(n):
        yi, xi = pts[i]
        yj, xj = pts[j]
        # 다각형 변 (xj, yj) -> (xi, yi) 가 y 를 지나고, 교점이 x 보다 오른쪽이면 뒤집기
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def point_in_circle(lat: float, lng: float, center_lat: float, center_lng: float, radius_m: float) -> bool:
    """(lat, lng) 이 중심(center_lat, center_lng) 반지름 radius_m(m) 원 안인지."""
    try:
        radius = float(radius_m)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(radius) or radius <= 0:
        return False
    return haversine_km(center_lat, center_lng, lat, lng) * 1000.0 <= radius


def find_special_zone(lat: float, lng: float) -> dict[str, Any] | None:
    """특수 요금 구역은 없어졌다 — 모든 지역이 단일 공식으로 계산되므로 항상 None."""
    coords = parse_coords(lat, lng)
    if coords is None:
        return None
    la, ln = coords
    for zone in SPECIAL_ZONES:
        lat_min, lat_max = zone["lat_range"]
        lng_min, lng_max = zone["lng_range"]
        if lat_min <= la <= lat_max and lng_min <= ln <= lng_max:
            return zone
        if any(point_in_circle(la, ln, c_lat, c_lng, zone["radius_m"]) for c_lat, c_lng in zone["centers"]):
            return zone
    return None


def zone_type(zone: Any) -> str:
    if not isinstance(zone, dict):
        return ""
    raw = str(zone.get("type") or "").strip().lower()
    if raw:
        if raw in ("polygon", "poly", "다각형", "폴리곤"):
            return "polygon"
        if raw in ("circle", "원", "circ"):
            return "circle"
        return raw  # 알 수 없는 type 은 그대로 돌려준다 (검증에서 거절)
    if zone.get("points"):
        return "polygon"
    if zone.get("center") is not None or (zone.get("center_lat") is not None and zone.get("center_lng") is not None):
        return "circle"
    return ""


def zone_contains(lat: float, lng: float, zone: Any) -> bool:
    """(lat, lng) 이 지정 구역(폴리곤 또는 원) 안인지."""
    if not isinstance(zone, dict):
        return False
    kind = zone_type(zone)
    if kind == "polygon":
        return point_in_polygon(lat, lng, zone.get("points"))
    if kind == "circle":
        center = _point_pair(zone.get("center"))
        if center is None:
            center = parse_coords(
                zone.get("center_lat", zone.get("lat")),
                zone.get("center_lng", zone.get("lng")),
            )
        if center is None:
            return False
        radius = zone.get("radius_m", zone.get("radius"))
        return point_in_circle(lat, lng, center[0], center[1], radius)  # type: ignore[arg-type]
    return False


def find_zone(lat: float, lng: float, zones: Any) -> dict | None:
    """(lat, lng) 을 포함하는 첫 번째 지정 구역을 돌려준다."""
    if not isinstance(zones, (list, tuple)):
        return None
    for zone in zones:
        if zone_contains(lat, lng, zone):
            return zone if isinstance(zone, dict) else None
    return None


# ---------------------------------------------------------------------------
# 배달비 계산
# ---------------------------------------------------------------------------

def _km_text(distance: float) -> str:
    """안내 문구용 거리 표기 — 소수 둘째 자리까지, 끝 0은 던다. (예: 4.30 → 4.3, 3.05 → 3.05)"""
    text = f"{float(distance):.2f}".rstrip("0").rstrip(".")
    return text or "0"


def default_zones() -> list[dict]:
    """내장 기본 무료구역의 새 사본 (설정이 저장된 적 없을 때 적용)."""
    return copy.deepcopy(DEFAULT_DELIVERY_FREE_ZONES)


def _zone_min_order(zone: dict | None) -> int:
    """구역의 무료배송 최소 주문금액 (없으면 500,000동)."""
    if not isinstance(zone, dict):
        return ZONE_FREE_MIN_SUBTOTAL_VND
    raw = zone.get("min_order_vnd", zone.get("min_subtotal_vnd"))
    try:
        value = int(raw) if raw is not None and not isinstance(raw, bool) else ZONE_FREE_MIN_SUBTOTAL_VND
    except (TypeError, ValueError):
        value = ZONE_FREE_MIN_SUBTOTAL_VND
    return value if value > 0 else ZONE_FREE_MIN_SUBTOTAL_VND


def _min_order_text(min_vnd: int) -> str:
    if min_vnd == ZONE_FREE_MIN_SUBTOTAL_VND:
        return "50만동 이상 무료"
    return f"{min_vnd:,}동 이상 무료"


def in_vinhomes_grand_park_zone(lat: float, lng: float) -> bool:
    """빈홈 그랜드파크(Vinhomes Grand Park) 일대 여부 — 사각형 범위(lat 10.8300~10.8560, lng 106.8280~106.8560)
    또는 중심(10.8430, 106.8407) 반경 1.5km 안이면 True."""
    try:
        lat_f, lng_f = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat_f) and math.isfinite(lng_f)):
        return False
    lat_min, lat_max, lng_min, lng_max = VINHOMES_GRAND_PARK_BOUNDS
    if lat_min <= lat_f <= lat_max and lng_min <= lng_f <= lng_max:
        return True
    return (
        haversine_km(VINHOMES_GRAND_PARK_CENTER_LAT, VINHOMES_GRAND_PARK_CENTER_LNG, lat_f, lng_f)
        <= VINHOMES_GRAND_PARK_RADIUS_KM
    )


def in_sunrise_complex_zone(lat: Any, lng: Any) -> bool:
    """Sunrise City · Sunrise Cityview 단지 여부 — 두 건물 좌표에서 각각 SUNRISE_COMPLEX_RADIUS_KM 이내면 True."""
    try:
        lat_f, lng_f = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat_f) and math.isfinite(lng_f)):
        return False
    return any(
        haversine_km(center_lat, center_lng, lat_f, lng_f) <= SUNRISE_COMPLEX_RADIUS_KM + RADIUS_EPS_KM
        for center_lat, center_lng in SUNRISE_COMPLEX_CENTERS
    )


def calculate_delivery_fee(
    lat: float,
    lng: float,
    subtotal_vnd: int,
    zones: Any = None,
    distance_km: float | None = None,
    distance_source: str | None = None,
    straight_distance_km: float | None = None,
) -> dict:
    """좌표·상품 합계·지정 구역·배달 거리로 배달비를 계산한다.

    - distance_km 를 주면 그 거리(도로 주행거리 등)로 계산한다. 생략하면 직선거리(haversine)로 계산한다.
      (단위테스트 호환 — API 엔드포인트는 get_road_distance_info 로 구한 도로거리를 distance_km 로 넘긴다.)
    - distance_source: "osrm" | "estimated_road" | "road" 이면 사유 문구에 "도로거리 약 Xkm" 로 표시한다.
    - straight_distance_km: 응답에 함께 돌려줄 직선거리(km). 생략하면 haversine 로 계산한다.

    반환(dict):
        distance_km, straight_distance_km, distance_source, in_free_radius, in_zone, zone_id, zone_name,
        zone_free_applied, vinhomes_grand_park_zone, vinhomes_grand_park_fee_applied, vinhomes_grand_park_fee_vnd,
        sunrise_complex_zone, sunrise_complex_fee_applied, sunrise_complex_free_applied,
        sunrise_complex_fee_vnd, sunrise_complex_free_min_subtotal_vnd, sunrise_complex_text,
        max_delivery_fee_vnd, max_fee_applied, subtotal_vnd, zone_min_order_vnd, steps(2km 초과 칸 수), base_fee_vnd,
        delivery_fee_vnd, rule, reason

    Sunrise City · Sunrise Cityview 단지 안이면 2.5km 무료 반경·지정 구역보다 먼저 단지 통일 요금을 적용한다:
    500,000동 미만 30,000동 / 500,000동 이상 무료 (rule="sunrise_complex_zone"). 이때 in_free_radius 는 False다.
    """
    coords = parse_coords(lat, lng)
    if coords is None:
        raise DeliveryZoneError("배달 위치 좌표가 올바르지 않습니다.", code="invalid_coords")
    lat_f, lng_f = coords
    try:
        subtotal = max(0, int(subtotal_vnd or 0))
    except (TypeError, ValueError):
        subtotal = 0

    straight: float | None = None
    if straight_distance_km is not None:
        if isinstance(straight_distance_km, bool):
            raise DeliveryZoneError("직선거리(straight_distance_km) 값이 올바르지 않습니다.", code="invalid_distance")
        try:
            straight = float(straight_distance_km)
        except (TypeError, ValueError):
            raise DeliveryZoneError("직선거리(straight_distance_km) 값이 올바르지 않습니다.", code="invalid_distance") from None
        if not math.isfinite(straight) or straight < 0:
            raise DeliveryZoneError("직선거리(straight_distance_km) 값이 올바르지 않습니다.", code="invalid_distance")
    if straight is None:
        straight = haversine_km(SHOP_LAT, SHOP_LNG, lat_f, lng_f)

    if distance_km is not None:
        if isinstance(distance_km, bool):
            raise DeliveryZoneError("배달 거리(distance_km) 값이 올바르지 않습니다.", code="invalid_distance")
        try:
            dist = float(distance_km)
        except (TypeError, ValueError):
            raise DeliveryZoneError("배달 거리(distance_km) 값이 올바르지 않습니다.", code="invalid_distance") from None
        if not math.isfinite(dist) or dist < 0:
            raise DeliveryZoneError("배달 거리(distance_km) 값이 올바르지 않습니다.", code="invalid_distance")
        source = str(distance_source or "road")
    else:
        dist = straight
        source = str(distance_source or "straight")

    km_text = _km_text(dist)
    road_based = source in ("osrm", "estimated_road", "road")
    where = f"도로거리 약 {km_text}km" if road_based else f"약국에서 약 {km_text}km"
    in_free_radius = dist <= FREE_RADIUS_KM + RADIUS_EPS_KM
    # Sunrise City · Sunrise Cityview 단지 — 두 건물이 2.5km 무료 반경 안팎으로 갈려 같은 단지인데
    # 배달료가 달라지던 문제를 막는다. 단지 안이면 반경·지정 구역보다 먼저 통일 요금을 적용한다.
    sunrise_zone = in_sunrise_complex_zone(lat_f, lng_f)
    if sunrise_zone:
        in_free_radius = False  # 2.5km 이내여도 단지 통일 요금(50만동 미만 30,000동)을 따른다

    zone = find_zone(lat_f, lng_f, zones or [])
    in_zone = zone is not None
    zone_id = str(zone.get("id") or "") if zone else ""
    zone_name = str(zone.get("name") or "").strip() if zone else ""
    zone_min = _zone_min_order(zone) if in_zone else ZONE_FREE_MIN_SUBTOTAL_VND
    zone_free = bool(in_zone and subtotal >= zone_min)
    # 빈홈 그랜드파크(Vinhomes Grand Park) 일대 — 주문금액과 관계없이 정액 80,000동
    vgp_zone = (not in_free_radius) and (not sunrise_zone) and in_vinhomes_grand_park_zone(lat_f, lng_f)
    vgp_fee_applied = bool(vgp_zone and not zone_free)
    sunrise_free_applied = bool(sunrise_zone and subtotal >= SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND)
    sunrise_fee_applied = bool(sunrise_zone and not sunrise_free_applied)

    radius_text = _km_text(FREE_RADIUS_KM)
    over_text = f"{radius_text}km 초과(기본 {BASE_FEE_VND:,}동 + 추가 {int(STEP_KM)}km당 {STEP_FEE_VND:,}동)"
    max_text = f"최대 {MAX_DELIVERY_FEE_VND:,}동"
    # 거리 공식 원요금 (상한 적용 전)
    raw_steps = 0
    raw_distance_fee = 0
    if not in_free_radius:
        raw_steps = max(1, int(math.ceil((dist - FREE_RADIUS_KM) / STEP_KM - RADIUS_EPS_KM)))
        raw_distance_fee = BASE_FEE_VND + (raw_steps - 1) * STEP_FEE_VND
    # 최대 배달료 100,000동 상한은 지정 무료구역(500,000동 이상 무료배달 지역) 안에서만 적용한다.
    # 무료구역 밖은 상한 없이 거리 공식 그대로 계산한다.
    capped_in_zone = bool(in_zone and not in_free_radius and raw_distance_fee > MAX_DELIVERY_FEE_VND)
    zone_distance_fee = min(MAX_DELIVERY_FEE_VND, raw_distance_fee) if in_zone else raw_distance_fee

    # 50만동 기준 참고용 요금
    if in_free_radius:
        fee_under_500k = 0
        fee_over_500k = 0
    elif sunrise_zone:
        # Sunrise City · Sunrise Cityview — 단지 통일 요금: 50만동 미만 30,000동 / 50만동 이상 무료
        fee_under_500k = SUNRISE_COMPLEX_FEE_VND
        fee_over_500k = 0
    elif vgp_fee_applied:
        # 빈홈 그랜드파크 — 무료구역 밖이므로 50만동 이상이어도 정액 80,000동
        fee_under_500k = VINHOMES_GRAND_PARK_FEE_VND
        fee_over_500k = VINHOMES_GRAND_PARK_FEE_VND
    elif in_zone:
        fee_under_500k = zone_distance_fee
        fee_over_500k = 0 if zone_min <= ZONE_FREE_MIN_SUBTOTAL_VND else zone_distance_fee
    else:
        fee_under_500k = raw_distance_fee
        fee_over_500k = raw_distance_fee
    km1 = f"{dist:.1f}"
    if in_free_radius:
        summary = f"현재 주소는 도로거리 약 {km1}km({radius_text}km 이내)로 주문금액과 무관하게 배달비 무료입니다."
    elif sunrise_zone:
        if sunrise_free_applied:
            now_text = "지금은 50만동 이상이라 배달비가 무료(0동)입니다."
        else:
            now_text = (
                f"지금은 50만동 미만({subtotal:,}동)이라 배달료 {SUNRISE_COMPLEX_FEE_VND:,}동이 청구됩니다."
            )
        summary = (
            f"현재 주소는 {SUNRISE_COMPLEX_NAME} 단지(도로거리 약 {km1}km)입니다. "
            f"{SUNRISE_COMPLEX_TEXT}. {now_text}"
        )
    elif vgp_fee_applied:
        summary = (
            f"현재 주소는 빈홈 그랜드파크(Vinhomes Grand Park) 일대(도로거리 약 {km1}km)로, "
            f"주문금액과 관계없이 정액 배달료 {VINHOMES_GRAND_PARK_FEE_VND:,}동이 청구됩니다."
        )
    elif in_zone:
        cap_note = f"({max_text} 상한 적용)" if capped_in_zone else ""
        summary = (
            f"현재 주소는 주문금액 {zone_min:,}동 이상 시 배달료 무료 지역이며, "
            f"{zone_min:,}동 미만 시에는 도로거리 약 {km1}km 기준 배달료 {fee_under_500k:,}동{cap_note}이 청구됩니다."
        )
    else:
        summary = (
            f"현재 주소는 50만동 무료구역 밖(도로거리 약 {km1}km)으로, "
            f"배달료 {fee_under_500k:,}동이 청구됩니다."
        )

    steps = 0
    max_fee_applied = False
    if in_free_radius:
        fee = 0
        rule = "free_radius"
        zone_free_applied = False
        reason = f"{where} · {radius_text}km 이내 무료배송 → 배달비 0동"
    elif sunrise_zone:
        fee = 0 if sunrise_free_applied else SUNRISE_COMPLEX_FEE_VND
        rule = "sunrise_complex_zone"
        zone_free_applied = False
        reason = f"{where} · {SUNRISE_COMPLEX_TEXT} → 배달비 {fee:,}동"
    elif zone_free:
        fee = 0
        rule = "free_zone"
        zone_free_applied = True
        label = f"지정 구역 '{zone_name}'" if zone_name else "지정 구역"
        reason = f"{label} · {_min_order_text(zone_min)} → 배달비 0동"
    elif vgp_fee_applied:
        fee = VINHOMES_GRAND_PARK_FEE_VND
        steps = 0
        rule = "vinhomes_grand_park_zone"
        zone_free_applied = False
        reason = f"{where} · 빈홈 그랜드파크(Vinhomes Grand Park) 정액 → 배달비 {fee:,}동"
    else:
        steps = raw_steps
        zone_free_applied = False
        if in_zone:
            rule = "zone_under_min"
            fee = zone_distance_fee
            max_fee_applied = capped_in_zone
            label = f"지정 구역 '{zone_name}'" if zone_name else "지정 구역"
            if max_fee_applied:
                reason = (
                    f"{where} · {label}이지만 {zone_min:,}동 미만 · {over_text} · "
                    f"{max_text} 상한 적용 → 배달비 {fee:,}동"
                )
            else:
                reason = (
                    f"{where} · {label}이지만 {zone_min:,}동 미만 · "
                    f"{over_text} → 배달비 {fee:,}동"
                )
        else:
            rule = "over_radius"
            fee = raw_distance_fee
            reason = f"{where} · {over_text} → 배달비 {fee:,}동"

    return {
        "distance_km": round(dist, 3),
        "straight_distance_km": round(straight, 3),
        "distance_source": source,
        "free_radius_km": FREE_RADIUS_KM,
        "in_free_radius": in_free_radius,
        "in_zone": in_zone,
        "zone_id": zone_id,
        "zone_name": zone_name,
        "zone_min_order_vnd": zone_min,
        "zone_free_applied": zone_free_applied,
        "vinhomes_grand_park_zone": bool(vgp_zone),
        "vinhomes_grand_park_fee_applied": vgp_fee_applied,
        "vinhomes_grand_park_fee_vnd": VINHOMES_GRAND_PARK_FEE_VND,
        "sunrise_complex_zone": bool(sunrise_zone),
        "sunrise_complex_fee_applied": sunrise_fee_applied,
        "sunrise_complex_free_applied": sunrise_free_applied,
        "sunrise_complex_fee_vnd": SUNRISE_COMPLEX_FEE_VND,
        "sunrise_complex_free_min_subtotal_vnd": SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND,
        "sunrise_complex_text": SUNRISE_COMPLEX_TEXT,
        "max_delivery_fee_vnd": MAX_DELIVERY_FEE_VND,
        "max_fee_applied": max_fee_applied,
        "subtotal_vnd": subtotal,
        "zone_free_min_subtotal_vnd": ZONE_FREE_MIN_SUBTOTAL_VND,
        "over_radius_km": round(max(0.0, dist - FREE_RADIUS_KM), 3),
        "steps": steps,
        "step_km": STEP_KM,
        "step_vnd": STEP_FEE_VND,
        "base_fee_vnd": BASE_FEE_VND,
        "fee_under_500k_vnd": int(fee_under_500k),
        "fee_over_500k_vnd": int(fee_over_500k),
        "summary_message": summary,
        "delivery_fee_vnd": int(fee),
        "rule": rule,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# 지정 구역 검증 · 저장 (SQLite settings 테이블)
# ---------------------------------------------------------------------------

def _default_db_path() -> str:
    env = (os.getenv("ORDERS_DB_PATH") or "").strip()
    if env:
        return env
    return str(Path(__file__).resolve().parent / "orders.db")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


def _clean_zone_name(value: Any, index: int) -> str:
    if not isinstance(value, str):
        raise DeliveryZoneError(f"{index}번째 구역 이름을 입력해 주세요.", code="invalid_zone_name")
    name = re.sub(r"\s+", " ", value).strip()
    if not name:
        raise DeliveryZoneError(f"{index}번째 구역 이름을 입력해 주세요.", code="invalid_zone_name")
    if len(name) > MAX_ZONE_NAME_LEN:
        raise DeliveryZoneError(
            f"구역 이름은 {MAX_ZONE_NAME_LEN}자까지 입력할 수 있습니다. ({index}번째 구역)",
            code="invalid_zone_name",
        )
    return name


def _clean_zone_id(value: Any, used: set[str]) -> str:
    raw = str(value or "").strip()
    if raw and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", raw) and raw not in used:
        return raw
    for _ in range(20):
        candidate = "z-" + secrets.token_hex(4)
        if candidate not in used:
            return candidate
    return "z-" + secrets.token_hex(8)


def _clean_zone_min_order(value: Any, name: str) -> int:
    if value is None:
        return ZONE_FREE_MIN_SUBTOTAL_VND
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        raise DeliveryZoneError(f"'{name}' 구역의 최소 주문금액(min_order_vnd)이 올바르지 않습니다.", code="invalid_min_order")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise DeliveryZoneError(f"'{name}' 구역의 최소 주문금액(min_order_vnd)이 올바르지 않습니다.", code="invalid_min_order") from None
    if number < 0 or number > MAX_ZONE_MIN_ORDER_VND:
        raise DeliveryZoneError(
            f"'{name}' 구역의 최소 주문금액은 0 ~ {MAX_ZONE_MIN_ORDER_VND:,}동 사이여야 합니다.", code="invalid_min_order"
        )
    return number


def clean_zones(raw: Any) -> list[dict]:
    """지정 구역 목록을 검증해 정규화한 사본을 돌려준다."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DeliveryZoneError("지정 구역 목록(zones)은 배열이어야 합니다.", code="invalid_zones")
    if len(raw) > MAX_ZONES:
        raise DeliveryZoneError(f"지정 구역은 최대 {MAX_ZONES}개까지 저장할 수 있습니다.", code="too_many_zones")

    zones: list[dict] = []
    used_ids: set[str] = set()
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise DeliveryZoneError(f"{index}번째 구역 형식이 올바르지 않습니다.", code="invalid_zone")
        name = _clean_zone_name(item.get("name"), index)
        kind = zone_type(item)
        if kind not in ("polygon", "circle"):
            raise DeliveryZoneError(
                f"'{name}' 구역은 폴리곤(polygon) 또는 원(circle)이어야 합니다.", code="invalid_zone_type"
            )
        zone_id = _clean_zone_id(item.get("id"), used_ids)
        used_ids.add(zone_id)
        min_order = _clean_zone_min_order(item.get("min_order_vnd", item.get("min_subtotal_vnd")), name)
        if kind == "polygon":
            raw_points = item.get("points")
            if not isinstance(raw_points, list):
                raise DeliveryZoneError(f"'{name}' 구역에 꼭짓점(points)이 없습니다.", code="invalid_polygon")
            points: list[list[float]] = []
            for p_index, raw_point in enumerate(raw_points, start=1):
                pair = _point_pair(raw_point)
                if pair is None:
                    raise DeliveryZoneError(
                        f"'{name}' 구역 {p_index}번째 꼭짓점 좌표가 올바르지 않습니다.", code="invalid_polygon"
                    )
                points.append([round(pair[0], 6), round(pair[1], 6)])
            if len(points) < MIN_POLYGON_POINTS:
                raise DeliveryZoneError(
                    f"'{name}' 구역은 꼭짓점이 {MIN_POLYGON_POINTS}개 이상이어야 합니다.", code="invalid_polygon"
                )
            if len(points) > MAX_POLYGON_POINTS:
                raise DeliveryZoneError(
                    f"'{name}' 구역 꼭짓점은 최대 {MAX_POLYGON_POINTS}개까지 저장할 수 있습니다.", code="invalid_polygon"
                )
            zones.append(
                {
                    "id": zone_id,
                    "name": name,
                    "type": "polygon",
                    "min_order_vnd": min_order,
                    "points": points,
                }
            )
        else:
            center = _point_pair(item.get("center"))
            if center is None:
                center = parse_coords(
                    item.get("center_lat", item.get("lat")),
                    item.get("center_lng", item.get("lng")),
                )
            if center is None:
                raise DeliveryZoneError(f"'{name}' 원 구역의 중심 좌표가 올바르지 않습니다.", code="invalid_circle")
            raw_radius = item.get("radius_m", item.get("radius"))
            if isinstance(raw_radius, bool):
                raw_radius = None
            try:
                radius = float(raw_radius)
            except (TypeError, ValueError):
                raise DeliveryZoneError(f"'{name}' 원 구역의 반지름(radius_m)이 올바르지 않습니다.", code="invalid_circle") from None
            if not math.isfinite(radius) or not (MIN_CIRCLE_RADIUS_M <= radius <= MAX_CIRCLE_RADIUS_M):
                raise DeliveryZoneError(
                    f"'{name}' 원 구역의 반지름은 {int(MIN_CIRCLE_RADIUS_M)}m ~ {int(MAX_CIRCLE_RADIUS_M)}m 사이여야 합니다.",
                    code="invalid_circle",
                )
            zones.append(
                {
                    "id": zone_id,
                    "name": name,
                    "type": "circle",
                    "min_order_vnd": min_order,
                    "center": [round(center[0], 6), round(center[1], 6)],
                    "radius_m": int(round(radius)),
                }
            )
    return zones


def _parse_zones_json(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    try:
        return clean_zones(parsed)
    except DeliveryZoneError:
        return []


class DeliveryZonesStore:
    """settings 테이블(key/value)에 배달 무료 지정 구역을 JSON 으로 저장한다.

    저장된 적이 없으면(키 없음) 내장 기본 구역(DEFAULT_DELIVERY_FREE_ZONES)을 돌려준다.
    한 번 저장하면(빈 목록 [] 포함) DB 값이 그대로 적용된다.
    """

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = str(db_path or _default_db_path())
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # -- 연결 ---------------------------------------------------------------

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10)
            conn.row_factory = sqlite3.Row
            try:
                if self.db_path != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            conn.executescript(_SCHEMA)
            conn.commit()
            self._conn = conn
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    def reset(self) -> None:
        """저장된 지정 구역을 모두 지워 내장 기본 구역 상태로 되돌린다(테스트용)."""
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("DELETE FROM settings WHERE key IN (?, ?)", (SETTINGS_KEY, SETTINGS_UPDATED_KEY))

    # -- 읽기 ---------------------------------------------------------------

    def _read(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE key IN (?, ?)", (SETTINGS_KEY, SETTINGS_UPDATED_KEY)
        ).fetchall()
        data = {str(row["key"]): str(row["value"] or "") for row in rows}
        is_default = SETTINGS_KEY not in data
        if is_default:
            zones = default_zones()
        else:
            zones = _parse_zones_json(data.get(SETTINGS_KEY))
        return {
            "zones": zones,
            "updated_at": data.get(SETTINGS_UPDATED_KEY, ""),
            "is_default": is_default,
        }

    def get(self) -> list[dict]:
        """지정 구역 목록 (저장된 적이 없으면 내장 기본 구역)."""
        with self._lock:
            return self._read(self._db())["zones"]

    def meta(self) -> dict:
        """{"zones": [...], "updated_at": "...", "is_default": bool}"""
        with self._lock:
            return self._read(self._db())

    # -- 저장 ---------------------------------------------------------------

    def update(self, payload: Any) -> dict:
        """관리자 요청 본문({"zones": [...]} 또는 [...] )을 검증해 저장하고 {"zones", "updated_at"} 을 돌려준다."""
        if isinstance(payload, list):
            raw_zones: Any = payload
        elif isinstance(payload, dict) and "zones" in payload:
            raw_zones = payload.get("zones")
        else:
            raise DeliveryZoneError("저장할 구역 목록이 없습니다. (zones)", code="empty_update")
        zones = clean_zones(raw_zones)
        updated_at = now_vn()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (SETTINGS_KEY, json.dumps(zones, ensure_ascii=False)),
                )
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (SETTINGS_UPDATED_KEY, updated_at),
                )
            return self._read(conn)


# ---------------------------------------------------------------------------
# 지오코딩 — 내장 아파트·건물 사전 → Nominatim → Photon (실패 시 None)
# ---------------------------------------------------------------------------

_GEO_LOCK = threading.Lock()
_GEO_CACHE: dict[str, tuple[float, dict]] = {}
_GEO_LAST_REQUEST = [0.0]


def clear_geocode_cache() -> None:
    with _GEO_LOCK:
        _GEO_CACHE.clear()


def _address_key(address: str) -> str:
    return re.sub(r"\s+", " ", str(address or "")).strip().lower()


def _simplify_address(query: str) -> str:
    """Nominatim 이 못 찾았을 때 다시 시도할 단순화 주소.

    'Đường ' · 'Khu đô thị ' 접두어와 끝 우편번호를 덠다.
    예) '996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000'
    → '996 Nguyễn Văn Linh, Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh'
    """
    text = re.sub(r"\bĐường\s+", "", query, flags=re.IGNORECASE)
    text = re.sub(r"\bKhu\s+đô\s+thị\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[\s,]*\b\d{5,6}\b\s*$", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ,")
    return text


# 동·호수·블럭·층 토큰 — 지오코딩 재검색용으로만 걷어낸다 (손님이 입력한 원문 주소는 그대로 둔다)
_BUILDING_TOKEN_RES = (
    re.compile(r"\bblock\s*[a-z0-9]+\b", re.IGNORECASE),                         # Block A / Block I / Block 3
    re.compile(r"\b[a-z0-9]{1,4}\s*동\b", re.IGNORECASE),                         # B동 / A동 / 12동
    re.compile(r"\b\d{1,4}\s*호\b", re.IGNORECASE),                              # 1205호
    re.compile(r"\b(?:tầng|tang|lầu|lau|floor)\s*\d{1,3}[a-z]?\b", re.IGNORECASE),  # Tầng 12 / Lầu 3 / Floor 5
    re.compile(r"\bcăn\s*hộ\b|\bcan\s*ho\b", re.IGNORECASE),                     # Căn hộ ...
    re.compile(r"\b[a-z]{1,2}\d{0,3}-\d{1,4}(?:-\d{1,4})?\b", re.IGNORECASE),   # B-12-05 / R1-502 / B-12
    re.compile(r"\b[a-z]\d{3,4}\b", re.IGNORECASE),                             # B1205
    re.compile(r"(?<=\S)\s+\d{3,4}\s*$", re.IGNORECASE),                        # 끝에 붙은 3~4자리 호수 (예: '... 1205')
)


def strip_building_tokens(query: str) -> str:
    """동·호수·블럭·층 토큰을 걷어낸 핵심 아파트·도로명 (예: 'Happy Valley Block I, B-12-05' → 'Happy Valley')."""
    text = re.sub(r"\s+", " ", str(query or "")).strip()
    for pattern in _BUILDING_TOKEN_RES:
        text = pattern.sub(" ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,/])", r"\1", text)
    text = re.sub(r"([,/])(?:\s*[,/])+", r"\1", text)
    return text.strip(" ,/-")


def _nominatim_search(query: str, timeout: float) -> dict | None:
    left, top, right, bottom = HCMC_VIEWBOX
    params = {
        "q": query,
        "format": "jsonv2",
        "limit": 1,
        "countrycodes": "vn",
        "viewbox": f"{left},{top},{right},{bottom}",
        "accept-language": "vi,ko,en",
    }
    url = NOMINATIM_URL + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": NOMINATIM_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
            body = response.read().decode("utf-8", "ignore")
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 - 지오코딩 실패는 예외 대신 None
        return None
    if not isinstance(payload, list) or not payload:
        return None
    first = payload[0]
    if not isinstance(first, dict):
        return None
    coords = parse_coords(first.get("lat"), first.get("lon"))
    if coords is None:
        return None
    return {
        "lat": round(coords[0], 6),
        "lng": round(coords[1], 6),
        "display_name": str(first.get("display_name") or "")[:300],
    }


def _normalize_landmark_text(text: Any) -> str:
    """지명 비교용 정규화 — 소문자, 베트남어 악센트(đ 포함) 제거, 구두점·기호를 공백으로."""
    decomposed = unicodedata.normalize("NFD", str(text or "").lower())
    without_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    # NFD 는 한글 음절도 자모로 풀어 놓으므로 다시 NFC 로 합친다.
    recomposed = unicodedata.normalize("NFC", without_marks).replace("đ", "d")
    cleaned = re.sub(r"[^0-9a-z가-힣ㄱ-ㅎㅏ-ㅣ]+", " ", recomposed)
    return re.sub(r"\s+", " ", cleaned).strip()


_LANDMARK_KEYS_SORTED: list[str] = sorted(
    HCMC_LANDMARK_COORDS, key=lambda k: len(_normalize_landmark_text(k)), reverse=True
)
_LANDMARK_NORM_KEYS: dict[str, str] = {k: _normalize_landmark_text(k) for k in HCMC_LANDMARK_COORDS}
_ASCII_KEY_RE = re.compile(r"[a-z0-9 ]+")


def _compact_key_matches(compact_query: str, compact_key: str) -> bool:
    """공백을 뗀 소문자 문자열에서 키를 찾는다 (예: 'sunrisecityviewb동1002호').

    라틴 문자로만 된 단어의 일부에 우연히 걸리는 것은 막는다:
    - 'saladshop' 안의 'sala' 는 탈락
    - 'happyvalleyb동1002호'(블럭 문자 B 가 동 앞에 붙은 경우)나 'sunrisecityview1205' 는 허용
    """
    if not compact_key:
        return False
    start = 0
    while True:
        idx = compact_query.find(compact_key, start)
        if idx < 0:
            return False
        before = compact_query[idx - 1] if idx > 0 else ""
        tail = compact_query[idx + len(compact_key):]
        ok_before = not (before.isascii() and before.isalpha())
        if not tail or not (tail[0].isascii() and tail[0].isalpha()):
            ok_after = True
        else:
            # 뒤에 영문 한 글자(블럭 B 등)가 붙고 그 뒤가 영문이 아니면 허용
            ok_after = len(tail) < 2 or not (tail[1].isascii() and tail[1].isalpha())
        if ok_before and ok_after:
            return True
        start = idx + 1


def _landmark_key_matches(norm_query: str, compact_query: str, norm_key: str) -> bool:
    if not norm_key:
        return False
    if _ASCII_KEY_RE.fullmatch(norm_key):
        # 라틴 문자 키는 단어 경계로 먼저 매칭 ('sala' 가 'salad' 등에 걸리지 않게)
        if re.search(r"(?<![a-z0-9])" + re.escape(norm_key) + r"(?![a-z0-9])", norm_query):
            return True
        # 공백을 뗀 문자열에서도 매칭 ('sunrise city view B동 1002호', 'Sunrise CityviewB1205' 등)
        compact_key = norm_key.replace(" ", "")
        return compact_key != norm_key and _compact_key_matches(compact_query, compact_key)
    # 한글 키는 부분 문자열로 매칭 (예: '해피밸리 I동', '해피밸리B동1205호')
    return norm_key in norm_query or norm_key.replace(" ", "") in compact_query


def _strip_words(norm_text: str, words: tuple[str, ...] | list[str]) -> str:
    text = norm_text
    for word in sorted(words, key=len, reverse=True):
        if not word:
            continue
        if _ASCII_KEY_RE.fullmatch(word):
            text = re.sub(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", " ", text)
        else:
            text = text.replace(word, " ")
    return re.sub(r"\s+", " ", text).strip()


def _landmark_is_standalone(norm_query: str, norm_key: str) -> bool:
    """'푸미흥' 처럼 광역 지명이 단독으로(또는 호치민·7군 같은 한정어와만) 검색됐는지."""
    rest = _strip_words(norm_query, [norm_key])
    rest = _strip_words(rest, list(LANDMARK_GENERIC_WORDS))
    return rest == ""


def match_landmark(address: str) -> dict | None:
    """내장 호치민 아파트·건물 사전 매칭 → {"lat", "lng", "display_name", "source": "landmark"} 또는 None."""
    norm = _normalize_landmark_text(address)
    if not norm:
        return None
    compact = norm.replace(" ", "")
    for key in _LANDMARK_KEYS_SORTED:
        norm_key = _LANDMARK_NORM_KEYS[key]
        if not _landmark_key_matches(norm, compact, norm_key):
            continue
        if key in LANDMARK_STANDALONE_ONLY_KEYS and not _landmark_is_standalone(norm, norm_key):
            continue
        lat, lng, display_name = HCMC_LANDMARK_COORDS[key]
        return {"lat": lat, "lng": lng, "display_name": display_name, "source": "landmark"}
    return None


def _photon_display_name(props: dict) -> str:
    street = " ".join(
        part for part in (str(props.get("housenumber") or "").strip(), str(props.get("street") or "").strip()) if part
    )
    parts = [
        str(props.get("name") or "").strip(),
        street,
        str(props.get("district") or "").strip(),
        str(props.get("city") or "").strip(),
        str(props.get("country") or "").strip(),
    ]
    out: list[str] = []
    for part in parts:
        if part and part not in out:
            out.append(part)
    return ", ".join(out)[:300]


def _photon_search(query: str, timeout: float) -> dict | None:
    """Photon 검색 — 호치민 범위 안의 '실제 장소'만 채택. 도시명 중심점(Thành phố Hồ Chí Minh)은 건너뛴다."""
    params = {
        "q": query,
        "lat": str(SHOP_LAT),
        "lon": str(SHOP_LNG),
        "limit": str(PHOTON_LIMIT),
    }
    url = PHOTON_URL + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": PHOTON_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
            body = response.read().decode("utf-8", "ignore")
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 - 지오코딩 실패는 예외 대신 None
        return None
    if not isinstance(payload, dict):
        return None
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        return None
    broad_candidate: dict | None = None
    for feature in features:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            continue
        # GeoJSON 좌표는 [경도(lon), 위도(lat)]
        pair = parse_coords(coords[1], coords[0])
        if pair is None:
            continue
        lat, lng = pair
        if not _in_hcmc_range(lat, lng):
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        osm_key = str(props.get("osm_key") or "")
        osm_value = str(props.get("osm_value") or "")
        norm_name = _normalize_landmark_text(props.get("name"))
        # 'Thành phố Hồ Chí Minh' 같은 도시명 자체(중심점) 결과는 건너뛴다
        if norm_name in PHOTON_CITY_SKIP_NAMES and (osm_key == "place" or not osm_key):
            continue
        candidate = {
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "display_name": _photon_display_name(props),
            "source": "photon",
        }
        if not (osm_key == "place" and osm_value in PHOTON_BROAD_PLACE_VALUES):
            return candidate
        if broad_candidate is None:
            broad_candidate = candidate
    return broad_candidate


def goong_api_key() -> str:
    """호출 시점의 Goong API 키 — 환경변수 GOONG_API_KEY 가 있으면 그 값, 없으면 모듈 상수."""
    live = os.environ.get("GOONG_API_KEY")
    if live is not None:
        return live.strip()
    return str(GOONG_API_KEY or "").strip()


def goong_geocoding_configured() -> bool:
    """Goong 지오코딩을 쓸 수 있는지 (/health 표시용)."""
    return bool(goong_api_key())


def _in_hcmc_range(lat: float, lng: float) -> bool:
    """호치민시 범위(lat 10.35~11.15, lng 106.35~107.05) 안인지."""
    return HCMC_LAT_RANGE[0] <= lat <= HCMC_LAT_RANGE[1] and HCMC_LNG_RANGE[0] <= lng <= HCMC_LNG_RANGE[1]


def _goong_get_json(url: str, params: dict[str, str], timeout: float) -> dict | None:
    """Goong API GET → JSON dict (실패·타임아웃·깨진 응답은 예외 대신 None)."""
    full_url = url + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        full_url,
        headers={"User-Agent": GOONG_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
            body = response.read().decode("utf-8", "ignore")
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 - Goong 실패는 예외 대신 None (다음 단계 폴백)
        return None
    return payload if isinstance(payload, dict) else None


def _goong_location_result(item: dict[str, Any], display_name: str) -> dict | None:
    """Goong 결과 항목의 geometry.location 이 호치민 범위 안이면 {"lat", "lng", "display_name", "source": "goong"}."""
    geometry = item.get("geometry")
    location = geometry.get("location") if isinstance(geometry, dict) else None
    if not isinstance(location, dict):
        return None
    coords = parse_coords(location.get("lat"), location.get("lng"))
    if coords is None or not _in_hcmc_range(coords[0], coords[1]):
        return None
    return {
        "lat": round(coords[0], 6),
        "lng": round(coords[1], 6),
        "display_name": display_name[:300],
        "source": "goong",
    }


def _parse_goong_geocode(payload: dict | None) -> dict | None:
    """Goong Forward Geocode 응답 → 결과 순서대로 호치민 범위 안의 첫 항목(source="goong") 또는 None."""
    if not isinstance(payload, dict):
        return None
    results = payload.get("results")
    if not isinstance(results, list):
        return None
    for item in results:
        if not isinstance(item, dict):
            continue
        result = _goong_location_result(item, str(item.get("formatted_address") or ""))
        if result is not None:
            return result
    return None


def _parse_goong_place_detail(payload: dict | None) -> dict | None:
    """Goong Place/Detail 응답 → 호치민 범위 안이면 source="goong" 결과 또는 None."""
    if not isinstance(payload, dict):
        return None
    item = payload.get("result")
    if not isinstance(item, dict):
        return None
    display_name = str(item.get("formatted_address") or item.get("name") or "")
    return _goong_location_result(item, display_name)


def _goong_geocode_search(query: str, api_key: str, timeout: float) -> dict | None:
    """Goong Forward Geocode — https://rsapi.goong.io/Geocode?address={query}&api_key={key}."""
    payload = _goong_get_json(GOONG_GEOCODE_URL, {"address": query, "api_key": api_key}, timeout)
    return _parse_goong_geocode(payload)


def _goong_autocomplete_detail_search(query: str, api_key: str, timeout: float) -> dict | None:
    """Goong Geocode 가 못 찾았을 때 Place/AutoComplete → Place/Detail 로 아파트·건물까지 찾아본다."""
    payload = _goong_get_json(
        GOONG_AUTOCOMPLETE_URL,
        {"input": query, "api_key": api_key, "limit": str(GOONG_AUTOCOMPLETE_LIMIT)},
        timeout,
    )
    if not isinstance(payload, dict):
        return None
    predictions = payload.get("predictions")
    if not isinstance(predictions, list):
        return None
    for prediction in predictions:
        if not isinstance(prediction, dict):
            continue
        place_id = str(prediction.get("place_id") or "").strip()
        if not place_id:
            continue
        detail = _goong_get_json(GOONG_PLACE_DETAIL_URL, {"place_id": place_id, "api_key": api_key}, timeout)
        result = _parse_goong_place_detail(detail)
        if result is not None:
            return result
    return None


def geocode_address(address: str, timeout: float = NOMINATIM_TIMEOUT) -> dict | None:
    """주소 문자열 → {"lat", "lng", "display_name", "source"} 또는 None (실패 시 안전 폴백).

    1) 내장 호치민 아파트·건물 사전(match_landmark) — 가장 긴 키 우선, 네트워크 없음
    2) Goong Maps 지오코딩 — GOONG_API_KEY 가 설정돼 있을 때만 (Forward Geocode → Place/AutoComplete+Detail)
    3) Nominatim — 원문 주소로 먼저, 못 찾으면 단순화 주소(_simplify_address)로 한 번 더
    4) Photon — 앞 단계에서 못 찾았을 때만, 같은 후보 주소들로 검색
    """
    query = re.sub(r"\s+", " ", str(address or "")).strip()
    if not query:
        return None
    key = _address_key(query)
    now = time.time()
    with _GEO_LOCK:
        hit = _GEO_CACHE.get(key)
        if hit and now - hit[0] < GEOCODE_CACHE_TTL:
            return dict(hit[1])
    # 1단계: 내장 호치민 아파트·건물 사전
    landmark = match_landmark(query)
    if landmark is not None:
        with _GEO_LOCK:
            _GEO_CACHE[key] = (time.time(), landmark)
        return dict(landmark)
    if len(query) < 3:
        return None
    candidates = [query]
    simplified = _simplify_address(query)
    if simplified and simplified != query and len(simplified) >= 3:
        candidates.append(simplified)
    # 동·호수·블럭 토큰을 걷어낸 핵심 아파트·도로명으로도 재검색
    for base in list(candidates):
        core = strip_building_tokens(base)
        if core and core != base and len(core) >= 3 and core not in candidates:
            candidates.append(core)

    result: dict | None = None
    # 2단계: Goong Maps 지오코딩 (GOONG_API_KEY 가 설정돼 있을 때만)
    api_key = goong_api_key()
    if api_key:
        for candidate in candidates:
            result = _goong_geocode_search(candidate, api_key, timeout)
            if result is not None:
                break
        if result is None:
            for candidate in candidates:
                result = _goong_autocomplete_detail_search(candidate, api_key, timeout)
                if result is not None:
                    break
    # 3단계: Nominatim OpenStreetMap 검색
    if result is None:
        for candidate in candidates:
            with _GEO_LOCK:
                # Nominatim 이용 정책: 초당 1회 이하
                wait = NOMINATIM_MIN_INTERVAL - (time.time() - _GEO_LAST_REQUEST[0])
                if wait > 0:
                    time.sleep(min(wait, NOMINATIM_MIN_INTERVAL))
                _GEO_LAST_REQUEST[0] = time.time()
            result = _nominatim_search(candidate, timeout)
            if result is not None:
                result["source"] = "nominatim"
                break
    # 4단계: Photon 폴백
    if result is None:
        for candidate in candidates:
            result = _photon_search(candidate, timeout)
            if result is not None:
                break
    if result is None:
        return None
    with _GEO_LOCK:
        _GEO_CACHE[key] = (time.time(), result)
    return dict(result)
