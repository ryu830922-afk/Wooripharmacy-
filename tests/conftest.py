# -*- coding: utf-8 -*-
"""pytest 공통 준비 — 테스트 전용 임시 SQLite 경로와 환경변수."""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# server 모듈을 import 하기 전에 테스트용 환경을 만든다.
_TMP_DIR = tempfile.mkdtemp(prefix="woori-pharmacy-tests-")
os.environ["ORDERS_DB_PATH"] = str(Path(_TMP_DIR) / "orders.db")
for _key in (
    "ANTHROPIC_API_KEY",
    "ADMIN_PASSWORD",
    "MCP_AUTH_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "CLAUDE_MODEL",
    "GOONG_API_KEY",
):
    os.environ.pop(_key, None)
os.environ["DELIVERYK_SHOP_ID"] = "7537"
# 테스트에서는 서버 시작 프리워밍(환율·배달K 메뉴)이 실제 외부 네트워크로 나가지 않게 끈다.
os.environ["STARTUP_WARMUP"] = "0"

from starlette.testclient import TestClient  # noqa: E402

import admin_auth  # noqa: E402
import ai_chat  # noqa: E402
import ai_settings  # noqa: E402
import chat_sessions  # noqa: E402
import delivery_fee  # noqa: E402
import exchange_rate  # noqa: E402
import medicine_lookup  # noqa: E402
import orders as orders_mod  # noqa: E402
import server  # noqa: E402
import shop_policy  # noqa: E402
from deliveryk import DeliveryKError  # noqa: E402

TOOL_NAMES = [
    "get_shop_info",
    "search_menu",
    "list_categories",
    "get_category_items",
    "get_sold_out_items",
]


class StubDeliveryK:
    """실제 배달K 대신 고정 응답을 돌려주는 테스트용 클라이언트."""

    def __init__(self, *, fee: int = 0, min_order: int = 0, fail: bool = False) -> None:
        self.shop_id = "7537"
        self.cache_ttl = 45.0
        self.fee = fee
        self.min_order = min_order
        self.fail = fail
        self.calls: list[tuple[str, tuple, dict]] = []
        self.products = [
            {
                "id": "101",
                "name": "타이레놀 500mg",
                "price_vnd": 15000,
                "price_text": "15,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "2",
                "category_name": "진통해열/소염제",
                "image_url": "https://img.example.com/tylenol.jpg",
                "description": "해열·진통제",
                "has_options": False,
            },
            {
                "id": "102",
                "name": "타이레놀 160mg 어린이",
                "price_vnd": 9000,
                "price_text": "9,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "2",
                "category_name": "진통해열/소염제",
                "image_url": "https://img.example.com/tylenol-kids.jpg",
            },
            {
                "id": "201",
                "name": "감기 조제약 (성인)",
                "price_vnd": 90000,
                "price_text": "90,000동",
                "status": "판매중",
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "1",
                "category_name": "증상별 조제약",
                "has_options": True,
                "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음 / 증상 및 약 추가(복수선택): 열(sốt), 두통(đau đầu), 항생제 추가함 (+200,000동)",
                "options": [
                    {
                        "id": "10", "name": "약물 알러지 유무 체크", "type": "택1", "type_code": "single", "option_count": 2,
                        "options": [
                            {"id": "101", "name": "약물 알러지 없음", "extra_vnd": 0},
                            {"id": "102", "name": "약물 알러지 있음", "extra_vnd": 0},
                        ],
                    },
                    {
                        "id": "11", "name": "증상 및 약 추가", "type": "복수선택", "type_code": "multi", "option_count": 3,
                        "options": [
                            {"id": "201", "name": "열(sốt)", "extra_vnd": 0},
                            {"id": "202", "name": "두통(đau đầu)", "extra_vnd": 0},
                            {"id": "203", "name": "항생제 추가함", "extra_vnd": 200000},
                        ],
                    },
                ],
                "image_url": "",
            },
        ]
        # 어린이 일반의약품 카테고리 상품 (재고 있음·품절·판매중지)
        self.child_products = [
            {
                "id": "301",
                "name": "누로펜 시럽(이부프로펜) 100MG/5ML 1병 60ml",
                "price_vnd": 60000,
                "price_text": "60,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "52605",
                "category_name": "어린이 일반의약품/어린이 제품",
                "has_options": False,
            },
            {
                "id": "302",
                "name": "바이바이 피버 어린이용(만 2세 이상) 16매입/1박스",
                "price_vnd": 127000,
                "price_text": "127,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52605",
                "category_name": "어린이 일반의약품/어린이 제품",
                "has_options": False,
            },
            {
                "id": "303",
                "name": "어린이 타이레놀 시럽",
                "price_vnd": 75000,
                "price_text": "75,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "52605",
                "category_name": "어린이 일반의약품/어린이 제품",
                "has_options": False,
            },
        ]
        # 어린이조제약 카테고리 상품 (재고 있음·품절)
        self.child_compounded_products = [
            {
                "id": "401",
                "name": "감기약 1일 2회 아침/저녁 3일분 (L25)",
                "price_vnd": 250000,
                "price_text": "250,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52909",
                "category_name": "어린이조제약(만3세이상~만15세미만)",
                "has_options": True,
                "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음",
            },
            {
                "id": "402",
                "name": "장염 조제약 (어린이)",
                "price_vnd": 180000,
                "price_text": "180,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52909",
                "category_name": "어린이조제약(만3세이상~만15세미만)",
                "has_options": True,
            },
        ]
        # 진통해열/소염제 코너 상품 (타이레놀 500mg은 self.products[0], 품절 어린이 타이레놀은 self.products[1])
        self.pain_products = [
            {
                "id": "602",
                "name": "타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            {
                "id": "603",
                "name": "탁센 400 이부프로펜(진통해열소염제)",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            {
                "id": "604",
                "name": "탁센 덱시연질캡슐(진통해열소염제)",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 14,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            {
                "id": "605",
                "name": "탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 17,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            {
                "id": "606",
                "name": "탁센 나프록센 1통 30캡슐 (진통소염제)",
                "price_vnd": 225000,
                "price_text": "225,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            {
                "id": "607",
                "name": "게보린정(두통,생리통,치통효과)",
                "price_vnd": 105000,
                "price_text": "105,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            {
                "id": "608",
                "name": "애드빌 1박스 10캡슐(진통해열소염제)",
                "price_vnd": 90000,
                "price_text": "90,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
            },
            # 실제 배달K 등록명 그대로의 인플라정 (포피 벗겨짐 + 먹는약 → 인플라정)
            {
                "id": "2147941",
                "name": "인플라정  1박스 10정 (소염제)",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
                "has_options": False,
            },
            # 실제 배달K 등록명: 배노신 (다래끼약 3종 중 하나 → 진통해열/소염제)
            {
                "id": "2147940",
                "name": "배노신 10캡슐 1박스(소염제)",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "75742",
                "category_name": "진통해열/소염제",
                "has_options": False,
            },
        ]
        # 감기/장염약 combo 카테고리 (단독 몸살 → 몸살감기약 combo)
        self.momsal_products = [
            {
                "id": "701",
                "name": "몸살감기약 combo",
                "price_vnd": 315000,
                "price_text": "315,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "92026",
                "category_name": "감기/장염약 combo(일반의약품)",
            },
            {
                "id": "3749435",
                "name": "코감기 콤보",
                "price_vnd": 280000,
                "price_text": "280,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "92026",
                "category_name": "감기/장염약 combo(일반의약품)",
                "description": "코감기 콤보 (콘택콜드 10캡슐 1일 3회, 1회 1캡슐 식후 복용) + (정비산과립 10포 1일 3회, 1회 1포 식전 복용)",
            },
            {
                "id": "703",
                "name": "장염약COMBO 1일 3회 1일분(만12세이상복용가능)",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "92026",
                "category_name": "감기/장염약 combo(일반의약품)",
            },
            {
                "id": "704",
                "name": "오래된 기침증상 감기약 combo",
                "price_vnd": 400000,
                "price_text": "400,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "92026",
                "category_name": "감기/장염약 combo(일반의약품)",
            },
        ]
        # 목감기 코너(기침,가래 목 감기약) 상품
        self.throat_products = [
            {
                "id": "501",
                "name": "화이투벤 코프연질캡슐 1박스 10캡슐",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "tags": "화이투벤,코프연질캡슐,1박스",
                "description": "만 15세 이상 및 성인: 1일 3회, 1회 2캡슐 식후 30분에 복용\n만 8세 이상~ 만 15세 미만: 1일 3회, 1회 1캡슐 식후 30분에 복용",
            },
            {
                "id": "502",
                "name": "모드코프S 한박스 10캡슐",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
            },
            {
                "id": "503",
                "name": "캐롤비B 코프 한박스 10캡슐",
                "price_vnd": 90000,
                "price_text": "90,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 15,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "효과 빠른 비타민 B2 함유 감기약\n성인 및 15세 이상: 1일 3회, 1회 2캡슐, 식후 복용",
            },
            {
                "id": "504",
                "name": "스트렙실 오리지널 트로키 Strepsils (1박스 24개)",
                "price_vnd": 38000,
                "price_text": "38,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "캔디\n인후염, 목 불편할때 빨아드세요 (향균작용)\n2~3시간 간격 1회 1알 하루에 5개까지 복용가능",
            },
            {
                "id": "505",
                "name": "프로폴리스 스프레이 Propolis spray 30ml ( 만 6세 이상)",
                "price_vnd": 110000,
                "price_text": "110,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 11,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
            },
            {
                "id": "506",
                "name": "콜대원코프큐시럽 20ml*5포",
                "price_vnd": 130000,
                "price_text": "130,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
            },
            {
                "id": "507",
                "name": "용각산 25g",
                "price_vnd": 200000,
                "price_text": "200,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
            },
            # 호흡기 증상별 우선 추천 약품 (실제 매장 상품명 기준)
            {
                "id": "508",
                "name": "뮤코다인캡슐 1박스 10캡슐(기관지염,천식,부비동염효과)",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 13,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "거담제는 누런 콧물 및 가래를 묽게 하여 배출 할 수 있도록 합니다\n묽어진 점액 상태는 기침반사 및 코를 푸는 과정을 통해 제거되고 배출하기 쉽게 도와주는 약입니다",
            },
            {
                "id": "509",
                "name": "코푸시럽에스 20ml *6(박스손상있음 구매시 참고해주세요!!)",
                "price_vnd": 85000,
                "price_text": "85,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "기침, 가래치료제\n1일 3~4회 식후 및 취침시에 복용합니다\n만 2세이상부터 복용가능",
            },
            {
                "id": "510",
                "name": "쎄파렉신  한박스 10캡슐",
                "price_vnd": 120000,
                "price_text": "120,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 11,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "성인 1일 3회, 1회 2캡슐\n7~14세 1일 3회, 1회 1캡슐 식전 또는 식간에 복용합니다",
            },
            {
                "id": "511",
                "name": "모가프텐 한박스 12정 ( 레몬맛)",
                "price_vnd": 70000,
                "price_text": "70,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 1,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "성인, 12세 이상 어린이 및 청소년 :1회 1알을 입안에서 서서히 녹여서 복용합니다\n필요시 3 ~ 6시간 간격으로 1일 최대 5개 복용합니다. 되도록이면 3개까지만 드시는 것을 권장",
            },
            {
                "id": "512",
                "name": "프로스판 포르테 Prospan Forte 시럽 100ml (유통기한 2028-01-31)",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "기침, 가래 효과\n12세 이상 : 1일 3회, 1회 5ml 복용",
            },
            {
                "id": "513",
                "name": "프로스판 Prospan  캔디약(기침,가래) (유통기한 2027-10-31)",
                "price_vnd": 60000,
                "price_text": "60,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 1,
                "stock_tracked": True,
                "category_id": "75755",
                "category_name": "기침,가래 목 감기약",
                "description": "기침, 가래 빨아먹는 캔디약",
            },
        ]
        # 제산제/역류성식도염/소화제 카테고리 (속쓰림)
        self.stomach_products = [
            {
                "id": "801",
                "name": "개비스콘 듀얼 액션 Gaviscon 1포 10ml (유통기한 2028-02-19)",
                "price_vnd": 10000,
                "price_text": "10,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 364,
                "stock_tracked": True,
                "category_id": "52589",
                "category_name": "제산제/역류성식도염/소화제",
            },
            {
                "id": "802",
                "name": "알마겔현탁액 1포(제산제)",
                "price_vnd": 5000,
                "price_text": "5,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 73,
                "stock_tracked": True,
                "category_id": "52589",
                "category_name": "제산제/역류성식도염/소화제",
            },
            {
                "id": "803",
                "name": "개비스콘 Gaviscon 1포 10ml (유통기한 2027-09-13)",
                "price_vnd": 9000,
                "price_text": "9,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 249,
                "stock_tracked": True,
                "category_id": "52589",
                "category_name": "제산제/역류성식도염/소화제",
            },
            {
                "id": "804",
                "name": "훼스탈플러스 1박스 20정",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52589",
                "category_name": "제산제/역류성식도염/소화제",
            },
        ]
        # 설사 지사제/위경련 및 복통약 카테고리
        self.diarrhea_products = [
            {
                "id": "811",
                "name": "스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16)",
                "price_vnd": 12000,
                "price_text": "12,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 160,
                "stock_tracked": True,
                "category_id": "75769",
                "category_name": "설사 지사제/위경련 및 복통약",
            },
            {
                "id": "812",
                "name": "로페스탑(지사제) 10캡슐 ( 9살부터 복용 가능)",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "75769",
                "category_name": "설사 지사제/위경련 및 복통약",
            },
            {
                "id": "813",
                "name": "듀오레플러스(지사제) 1박스 10정",
                "price_vnd": 120000,
                "price_text": "120,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "75769",
                "category_name": "설사 지사제/위경련 및 복통약",
            },
            {
                "id": "814",
                "name": "부스코판플러스 1박스 10정",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "75769",
                "category_name": "설사 지사제/위경련 및 복통약",
            },
            {
                "id": "815",
                "name": "스타빅(지사제) 1포 20ml(만 19세이상 복용가능)",
                "price_vnd": 25000,
                "price_text": "25,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 130,
                "stock_tracked": True,
                "category_id": "75769",
                "category_name": "설사 지사제/위경련 및 복통약",
            },
        ]
        # 근육이완제/파스류 카테고리 (어깨결림·담 → 리렉스담정 우선)
        self.muscle_products = [
            {
                "id": "2224028",
                "name": "리렉스담정(진통+근육이완제)",
                "price_vnd": 110000,
                "price_text": "110,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "52599",
                "category_name": "근육이완제/파스류",
            },
            {
                "id": "4294251",
                "name": "케토톱 (케토프로펜 30mg) 7매",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 66,
                "stock_tracked": True,
                "category_id": "52599",
                "category_name": "근육이완제/파스류",
            },
            {
                "id": "816315",
                "name": "살롱파스 통증 완화 패치 Salonpas 1박스- 3매 (유통기한 2029-03-10)",
                "price_vnd": 36000,
                "price_text": "36,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 13,
                "stock_tracked": True,
                "category_id": "52599",
                "category_name": "근육이완제/파스류",
            },
            {
                "id": "2224099",
                "name": "타이거 밤 파스 Tiger Balm 7cm*10cm (유통기한 2026-01-01)",
                "price_vnd": 48000,
                "price_text": "48,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52599",
                "category_name": "근육이완제/파스류",
            },
        ]
        # 성인 조제약 추가 상품 (설사 → 장염약 우선)
        self.extra_compounded_products = [
            {
                "id": "202",
                "name": "장염약 1일 3회/2일분 (증상체크필수)(L9)",
                "price_vnd": 270000,
                "price_text": "270,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52616",
                "category_name": "증상별15세이상성인조제약(전문의약품)",
                "has_options": True,
                "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음 / 증상 체크(복수선택): 설사, 복통, 구토, 열",
            },
            {
                "id": "203",
                "name": "위경련/복통/소화불량 1일 3회 2일 (L8)",
                "price_vnd": 270000,
                "price_text": "270,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52616",
                "category_name": "증상별15세이상성인조제약(전문의약품)",
                "has_options": True,
                "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음",
            },
            # 실제 배달K 등록명 그대로의 요도염(L22)·방광염(L14) 조제약
            {
                "id": "1575874",
                "name": "요도염 1일 2회 5일분(항생제포함) (L22)",
                "price_vnd": 600000,
                "price_text": "600,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52616",
                "category_name": "증상별15세이상성인조제약(전문의약품)",
                "has_options": True,
                "options_summary": "약물 알러지 유무(택1): 약물 알러지 없음, 약물 알러지 있음",
            },
            {
                "id": "818909",
                "name": "방광염약 1일 2회 5일분 (L14)",
                "price_vnd": 520000,
                "price_text": "520,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52616",
                "category_name": "증상별15세이상성인조제약(전문의약품)",
                "has_options": True,
                "options_summary": "약물 알러지 유무(택1): 약물 알러지 없음, 약물 알러지 있음",
            },
            # 실제 배달K 등록명 그대로의 눈 다래끼 조제약 (L12 — 조제약 직접 요청 시에만)
            {
                "id": "819040",
                "name": "눈 다래끼 1일 2회 3일분 (L12)",
                "price_vnd": 330000,
                "price_text": "330,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52616",
                "category_name": "증상별15세이상성인조제약(전문의약품)",
                "has_options": True,
                "options_summary": "약물 알러지 유/무 체크(택1): 약물 알러지 없음, 약물 알러지 있음 / 증상 체크(복수선택): 염증( bị viêm), 결절(bị cộm), 통증(đau)",
            },
        ]
        # 약성분 연고·크림 (피부 벗겨짐·따가움·진물·염증 → 에스로반 연고 우선)
        self.ointment_products = [
            {
                "id": "2149163",
                "name": "에스로반 연고 10g",
                "price_vnd": 90000,
                "price_text": "90,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52598",
                "category_name": "약성분연고및크림/무좀약/비판텐제품",
                "tags": "에스로반,연고,10g",
                "has_options": False,
            },
            {
                "id": "2149173",
                "name": "마데카솔연고 10g(항생제포함)",
                "price_vnd": 180000,
                "price_text": "180,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52598",
                "category_name": "약성분연고및크림/무좀약/비판텐제품",
                "has_options": False,
            },
            # 실제 배달K 등록명: 후시딘(항생제 연고) 2종 + 스테로이드 복합연고 Fucicort(제외 대상)
            {
                "id": "2149178",
                "name": "후시딘항생제",
                "price_vnd": 170000,
                "price_text": "170,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "52598",
                "category_name": "약성분연고및크림/무좀약/비판텐제품",
                "has_options": False,
            },
            {
                "id": "3730021",
                "name": "Fucidin 2% 후시딘(항생제성분) 크림 15g",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "category_id": "52598",
                "category_name": "약성분연고및크림/무좀약/비판텐제품",
                "has_options": False,
            },
            {
                "id": "2699136",
                "name": "Fucicort 15g (후시딘(항생제성분)+스테로이드성분 복합연고) 벌레물림 효과 (유통기한 2028-07-03)",
                "price_vnd": 113000,
                "price_text": "113,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52598",
                "category_name": "약성분연고및크림/무좀약/비판텐제품",
                "has_options": False,
            },
        ]
        # 안약/안연고/안대 (다래끼 → 옵티마이·시크린원 점안액)
        self.eye_products = [
            {
                "id": "2150495",
                "name": "옵티마이 점안액(토브라마이신) (유통기한 2027-06-26)",
                "price_vnd": 180000,
                "price_text": "180,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
            {
                "id": "2459099",
                "name": "시크린원 점안액 14ml ( 박스 손상있음 구매시 참고해주세요)",
                "price_vnd": 110000,
                "price_text": "110,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 6,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
        ]
        # 실제 배달K "안약/안연고/안대(렌즈세척제포함)" 카테고리 상품 (2026-12-22 공개 API 확인)
        # — 눈 피로·건조(인공눈물·로토) · 눈 옆·눈가 상처(네오덱스 안연고) · 판매중지 로토 제외용
        self.eye_products += [
            {
                "id": "4559496",
                "name": "산코바 5ml",
                "price_vnd": 65000,
                "price_text": "65,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "눈의 피로를 빠르게 완화하고 눈에 필요한 시아노코발라민(비타민 B12)을 보충",
            },
            {
                "id": "2288494",
                "name": "V.ROHTO vitamin V.로토 비타민 (유통기한 2029-07-15)",
                "price_vnd": 66000,
                "price_text": "66,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "tags": "브이로토 비타민",
            },
            {
                "id": "2284683",
                "name": "V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)",
                "price_vnd": 63000,
                "price_text": "63,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "눈의 충혈, 눈의 가려움증, 눈의 피로를 치료하고, 안질환을 예방하고, 눈의 염증을 예방합니다",
            },
            {
                "id": "2284684",
                "name": "V.Rohto Dryeye V.로토 드라이 (유통기한 2028-06-01)",
                "price_vnd": 63000,
                "price_text": "63,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "건조하고 피곤한 눈에 수분을 공급하여 안구 건조증을 완화, 눈의 피로",
            },
            {
                "id": "3565846",
                "name": "인공눈물 큐티스 1병 15ml",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 6,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "하드, 소프트렌즈 착용시에도 사용가능 / 눈의 피로, 눈의건조, 눈의 침침함등에 사용 / 1회 2~3방울 , 1일 5~6회 점안",
            },
            {
                "id": "3789153",
                "name": "비줄라이즈 쿨링 &수딩 점안액 (유통기한 2027-10-31)",
                "price_vnd": 130000,
                "price_text": "130,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "콘택트렌즈 착용자 사용 가능 / PH 밸런스 조절 / 눈의 건조함, 불편함, 피로감을 줄여주고 상쾌한 기분을 선사 / 필요시 증상이 있는 눈에 1~2방울 점안하세요",
            },
            {
                "id": "4378262",
                "name": "로토 드라이 에이드 ROHTO 10ml",
                "price_vnd": 115000,
                "price_text": "115,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "안구건조 증상 완화, 최대 12시간 지속되는 보습 효과",
            },
            {
                "id": "2284686",
                "name": "Sanlein 산레인 0,1% (나트리 히알루로네이트 0,1%) (유통기한 2028-01-15)",
                "price_vnd": 75000,
                "price_text": "75,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "눈의통증, 안구건조,시야 흐림 / 1회 1방울을 1일 5~6회 눈에 점안합니다 / 콘택트렌즈를 사용 가능",
            },
            {
                "id": "3329056",
                "name": "Sanlein 0.1% santen 점안액 일회용 (0.4ml*30개) (유통기한 2028-05-31)",
                "price_vnd": 130000,
                "price_text": "130,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
            {
                "id": "3565847",
                "name": "프렌즈 아이엔젤 1박스 30개입 ( 박스손상 있음 구매시 참고해주세요)",
                "price_vnd": 220000,
                "price_text": "220,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "모든렌즈 사용가능 / 안구건조증, 자극감, 불쾌감을 일시적으로 완화시킴 / 필요시 증상이 있는 눈에 1~2방울 점안후 남은 액과 용기는 버립니다",
            },
            {
                "id": "4613521",
                "name": "시스테인 하이드레이션 SYSTANE HYDRATION 10ml",
                "price_vnd": 260000,
                "price_text": "260,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 1,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "콘택트렌즈 착용자 사용 가능 / 1회 1~2방울을 눈에 점안한다. / 시스테인 하이드레이션 점안액은 수분을 유지하여 보습 및 윤활 효과를 높이고, 오래 지속되는 증상 완화를 제공합니다. / 사용 대상 / 안구건조증 증상(작열감 및 자극)이 있는 사람, 소프트 콘택트렌즈를 착용하고 렌즈를 다시 적셔야 하는 사람.",
            },
            {
                "id": "2150502",
                "name": "네오덱스 안연고 5g (유통기한 2027-04-22)",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 13,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
                "description": "감수성균에 의한 결막염, 안검염, 각막염",
            },
            {
                "id": "2284675",
                "name": "V.Rohto Mineral Tear V.로토 미네랄 티어 13ml (유통기한 2028-05-04)",
                "price_vnd": 63000,
                "price_text": "63,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
            {
                "id": "3169691",
                "name": "V.Rohto antibacterial V.로토 항균제 (유통기한 2028-07-12)",
                "price_vnd": 65000,
                "price_text": "65,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
            {
                "id": "2284681",
                "name": "V.Rohto New V.로토 뉴 (유통기한 2029-07-14)",
                "price_vnd": 63000,
                "price_text": "63,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
            {
                "id": "3868495",
                "name": "리뉴 프레시 Renu 60ml, 렌즈 보존액",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 1,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
            {
                "id": "846162",
                "name": "서울 안대 플러스(돌출형)",
                "price_vnd": 70000,
                "price_text": "70,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 20,
                "stock_tracked": True,
                "category_id": "52706",
                "category_name": "안약/안연고/안대(렌즈세척제포함)",
                "has_options": False,
            },
        ]
        # 코감기 코너 (코감기약/알러지비염/알러지약/코세척제) — 노즈약·콘택콜드·코앤쿨·오트리빈
        self.rhinitis_products = [
            {
                "id": "4615369",
                "name": "판피린타임 이부 노즈시럽(1박스*6포)",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "3625873",
                "name": "캐롤비B 노즈 한박스 10캡슐",
                "price_vnd": 90000,
                "price_text": "90,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 13,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2149111",
                "name": "콜대원 노즈큐 시럽 20ml 1박스 5포",
                "price_vnd": 130000,
                "price_text": "130,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2257683",
                "name": "판텍큐 노즈연질캡슐 1박스 10캡슐 (유통기한 2027-06-19)",
                "price_vnd": 100000,
                "price_text": "100,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2257848",
                "name": "화이투벤 노즈연질캡슐 1박스 10캡슐",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "3565848",
                "name": "모드코S노즈 1박스 10캡슐",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2149110",
                "name": "콘택 콜드 1박스 10캡슐",
                "price_vnd": 120000,
                "price_text": "120,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2148156",
                "name": "코앤쿨 나잘스프레이 20ml 시원한멘톨향",
                "price_vnd": 200000,
                "price_text": "200,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "4496007",
                "name": "코앤쿨에스 나잘스프레이 ( 박스 손상있음 구매시 참고해주세요)",
                "price_vnd": 250000,
                "price_text": "250,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2250001",
                "name": "오트리빈 Otrivin 0.05 % (xylometazoline) (유통기한 2028-03-31)",
                "price_vnd": 60000,
                "price_text": "60,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2250005",
                "name": "오트리빈 Otrivin 0.1% ( xylometazone) (유통기한 2028-05-31)",
                "price_vnd": 60000,
                "price_text": "60,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2148163",
                "name": "오트리빈 상쾌한 멘톨향 (박스손상있음  구매시 참고 해 주세요)",
                "price_vnd": 300000,
                "price_text": "300,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
            {
                "id": "2148166",
                "name": "오트리빈 s 에스",
                "price_vnd": 350000,
                "price_text": "350,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 6,
                "stock_tracked": True,
                "category_id": "52593",
                "category_name": "코감기약/알러지비염/알러지약/코세척제",
                "has_options": False,
            },
        ]
        # 건강기능식품/마시는수액 (철분제·간영양제·비타민 등)
        self.health_products = [
            {
                "id": "901",
                "name": "바코민 헤비트 (엽산, 철분, 멀티비타민 60정) (유통기한 2030-09-30)",
                "price_vnd": 200000,
                "price_text": "200,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "902",
                "name": "우루사 100MG  (30정)",
                "price_vnd": 180000,
                "price_text": "180,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 1,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "903",
                "name": "우루사 200MG 1통 100정(박스손상있음)",
                "price_vnd": 850000,
                "price_text": "850,000동",
                "status": "품절",
                "in_stock": False,
                "is_sold_out": True,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "904",
                "name": "밀크씨슬 SHINCARE LIVER  한박스 90정 (유통기한 2029-10-06)",
                "price_vnd": 700000,
                "price_text": "700,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "905",
                "name": "신케어 리버 밀크씨슬 (1박스 30정) (유통기한 2029-09-29)",
                "price_vnd": 250000,
                "price_text": "250,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "906",
                "name": "컨디션 리버 Condition Liver 1박스90알 (유통기한 2027-08-07)",
                "price_vnd": 550000,
                "price_text": "550,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "907",
                "name": "Feroglobin B12( Iron,Folic ,Vitamin B12,B6& ZinC) (유통기한 2027-12-31)",
                "price_vnd": 363000,
                "price_text": "363,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "908",
                "name": "비타민D3 Solgar Vitamin D3 25mcg (1000IU) 90캡슐",
                "price_vnd": 553000,
                "price_text": "553,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            # 종합영양제·멀티비타민 (50대 이상 · 남성용 · 여성용 · 일반 공용)
            {
                "id": "921",
                "name": "Centrum Silver 50+   센트륨 50세이상 섭취  1박스 30정 (유통기한 2027-01-26)",
                "price_vnd": 290000,
                "price_text": "290,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "922",
                "name": "Centrum 센트륨도 1박스 30정 (유통기한 2027-08-08)",
                "price_vnd": 260000,
                "price_text": "260,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "923",
                "name": "여성 멀티비타민+프로바이오틱스Women's multivitamin 1박스 30정(1개월분)",
                "price_vnd": 590000,
                "price_text": "590,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "tags": "프로바이오틱스, 여성용, 종합비타민",
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "924",
                "name": "남성 멀티비타민+프로바이오틱스  Men's Multivitamin 1박스 30정(1개월분) (유통기한 2026-11-30)",
                "price_vnd": 590000,
                "price_text": "590,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "tags": "프로바이오틱스, 남성용, 종합비타민",
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "925",
                "name": "대상웰라이프 올인원 포맨 멀티팩 1박스 28포 ( 박스손상있음 구매시 참고해주세요)",
                "price_vnd": 1090000,
                "price_text": "1,090,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "description": "남성을 위한 맞춤 설계 한포 / 하루 한포로 올인원",
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "926",
                "name": "대상웰라이프 올인원 우먼 멀티팩 1박스 28포 ( 박스손상있음 구매시 참고해주세요)",
                "price_vnd": 1090000,
                "price_text": "1,090,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "description": "피부, 항산화, 혈행, 간, 눈 건강까지 5종 기능성 원료 / 하루 1포 복용",
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "927",
                "name": "올인원 이뮨비타 멀티팩 한박스 28포 ( 박스손상있음 구매시 참고해주세요) (유통기한 2028-05-26)",
                "price_vnd": 890000,
                "price_text": "890,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 14,
                "stock_tracked": True,
                "description": "남녀 다 복용가능. 1일 1회, 1회 1포 복용",
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "928",
                "name": "Vacomin ActiZ( 멀티비타민,아연 60정) (유통기한 2029-09-27)",
                "price_vnd": 250000,
                "price_text": "250,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 9,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "929",
                "name": "컨디션멀티 Condition Multi 한박스 90정 (유통기한 2028-04-24)",
                "price_vnd": 360000,
                "price_text": "360,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
            {
                "id": "930",
                "name": "베로카 Berocca performance 오렌지맛 (1박스 10정) (유통기한 2028-06-15)",
                "price_vnd": 85000,
                "price_text": "85,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 23,
                "stock_tracked": True,
                "description": "멀티비타민 발포정 / 물에 넣어서 녹여서 드세요",
                "category_id": "52604",
                "category_name": "건강기능식품/마시는수액",
            },
        ]
        # 어린이 영양제 카테고리(어린이영양제) + 어린이 비타민 시럽
        self.child_supplement_products = [
            {
                "id": "931",
                "name": "Vitatree Kids Immunity Support 60정 ( 4살부터) (유통기한 2027-07-31)",
                "price_vnd": 286000,
                "price_text": "286,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52606",
                "category_name": "어린이영양제",
            },
            {
                "id": "932",
                "name": "챔큐 비타시럽 어린이 종합영양 1박스 10포",
                "price_vnd": 300000,
                "price_text": "300,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "category_id": "52606",
                "category_name": "어린이영양제",
            },
            {
                "id": "933",
                "name": "텐텐츄정 120정 (유통기한 2027-12-16)",
                "price_vnd": 600000,
                "price_text": "600,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "description": "성장.발육에 텐텐츄정 / 만 8세이상 : 1일 2회 /1회 2정 / 만 36개월이상~ 만 8세미만: 1일 2회 /1회 1정",
                "category_id": "52606",
                "category_name": "어린이영양제",
            },
            {
                "id": "934",
                "name": "Ceelin + Z 60ml (비타민 C+ Zin) (유통기한 2027-09-04)",
                "price_vnd": 72000,
                "price_text": "72,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52605",
                "category_name": "어린이 일반의약품/어린이 제품",
            },
        ]
        # 벌레물렸을때바르는약/모기기피제/개미약 카테고리
        self.mosquito_products = [
            {
                "id": "941",
                "name": "레모스 라벤더 모기 기피제 스프레이 150ml/병 (유통기한 2028-09-12)",
                "price_vnd": 80000,
                "price_text": "80,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "942",
                "name": "모기기피제 Remos lavender 스프레이 70ml/병 (유통기한 2028-09-23)",
                "price_vnd": 50000,
                "price_text": "50,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "943",
                "name": "모기기피제 Soffell 크림 꽃향 60ml/병 (유통기한 2029-06-21)",
                "price_vnd": 35000,
                "price_text": "35,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "944",
                "name": "버물리키드 25g",
                "price_vnd": 130000,
                "price_text": "130,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "945",
                "name": "둥근머리 버물리 에스겔 35g",
                "price_vnd": 160000,
                "price_text": "160,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "946",
                "name": "버물리에스액 50ml ( 박스손상있음 구매시 참고해주세요)",
                "price_vnd": 115000,
                "price_text": "115,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 10,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "947",
                "name": "Soffell 소펠 플로럴 향 (병) 30ml (유통기한 2027-11-25)",
                "price_vnd": 25000,
                "price_text": "25,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
            {
                "id": "948",
                "name": "맥스포스 개미약  0.03% 12g",
                "price_vnd": 270000,
                "price_text": "270,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 12,
                "stock_tracked": True,
                "category_id": "52618",
                "category_name": "벌레물렸을때바르는약/모기기피제/개미약",
            },
        ]
        # 숙취해소제/아티소 카테고리
        self.hangover_products = [
            {
                "id": "911",
                "name": "아티소 DHG 한 박스 (10개입) / actiso (유통기한 2028-09-22)",
                "price_vnd": 50000,
                "price_text": "50,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 55,
                "stock_tracked": True,
                "category_id": "52615",
                "category_name": "숙취해소제/아티소",
            },
            {
                "id": "912",
                "name": "아티소 BMT PREMIUM 한박스 10개입 (유통기한 2028-03-20)",
                "price_vnd": 98000,
                "price_text": "98,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 17,
                "stock_tracked": True,
                "category_id": "52615",
                "category_name": "숙취해소제/아티소",
            },
            {
                "id": "913",
                "name": "숙취해소제 combo 1",
                "price_vnd": 250000,
                "price_text": "250,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "52615",
                "category_name": "숙취해소제/아티소",
            },
            {
                "id": "914",
                "name": "숙취해소제 combo 2",
                "price_vnd": 180000,
                "price_text": "180,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52615",
                "category_name": "숙취해소제/아티소",
            },
            {
                "id": "915",
                "name": "컨디션 스틱 1포 (유통기한 2028-03-31)",
                "price_vnd": 30000,
                "price_text": "30,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 50,
                "stock_tracked": True,
                "category_id": "52615",
                "category_name": "숙취해소제/아티소",
            },
            {
                "id": "916",
                "name": "취어스액(숙취해소 일반의약품)삼두해정탕",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": 0,
                "stock_tracked": True,
                "category_id": "52615",
                "category_name": "숙취해소제/아티소",
            },
        ]
        # 잇몸질환보조제/ 구내염약 카테고리 (실제 배달K 공개 API 확인 — 2026-12-22, id 52596, 10종 · 판매중 9 · 판매중지 1)
        #  — 혓바늘·구내염: 페리톡겔 · 구내염겔 · 구내염약 이바내정
        #  — 잇몸 출혈·염증: 히아로겔 · 덴트큐 · 인사돌정 (이가탄은 판매중지)
        self.mouth_ulcer_products = [
            {
                "id": "4496012",
                "name": "히아로겔 15g",
                "price_vnd": 240000,
                "price_text": "240,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
                "description": "효능: 치은염, 잇몸출혈 등 염증 상태나 스케일링·발치·외과적 처치 후의 외상성 상태 치료\n특징: 스테로이드가 없는 비(非)스테로이드 제품으로, 잇몸 점막의 보호·보습·회복 환경 조성에 초점을 맞춥니다\n사용 방법\n횟수: 양치 후 1일 3~4회(식사 후) 사용합니다.\n방법: 잇몸 조직에 도포한 뒤 점막 표면에 잘 분포하도록 손가락으로 가볍게 마사지합니다.\n기간: 모든 증상이 소실될 때까지 3~4주간 지속적으로 사용합니다",
            },
            {
                "id": "2472726",
                "name": "구내염겔 Gel Urgo Mouth Ulcers 6ml (유통기한 2028-03-31)",
                "price_vnd": 120000,
                "price_text": "120,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 2,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
                "description": "구강 내 궤양이나 작은 상처를 치료하는 데 도움이 되는 제품입니다. 하루에 3~4회 식사 전에 바르는 것이 가장 좋습니다.",
            },
            {
                "id": "3813795",
                "name": "페리톡겔 (유통기한 2027-10-22)",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
                "description": "6개월아이부터 사용가능\n국소 마취제인 리도카인이 들어있어 구내염으로 인한 통증이 너무너무 심할 때 통증을 빠르게 없애주는 효과가 있습니다. 다만, 사용 후 입 안이 얼얼한 느낌이 들 수 있습니다. 감각이 둔해지는 것이므로 음식을 씹을 때 혀나 입을 씹지 않도록 주의가 필요한 제품이에요.",
            },
            {
                "id": "2149186",
                "name": "구내염약 이바내정 1박스 20정",
                "price_vnd": 120000,
                "price_text": "120,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 4,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
                "description": "1일 1회, 1회 2정 복용",
            },
            {
                "id": "2149188",
                "name": "알보칠 5ml",
                "price_vnd": 180000,
                "price_text": "180,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 5,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
            },
            {
                "id": "2258053",
                "name": "덴트큐 1박스 10캡슐",
                "price_vnd": 95000,
                "price_text": "95,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 7,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
                "description": "효능 · 효과 치주(치아주위조직) 치료 후 치은염(잇몸염), 경·중등도 치주(치아주위조직)염의 보조치료\n성인 : 1일 3회, 1회 1캡슐 복용",
            },
            {
                "id": "2149189",
                "name": "인사돌정  100정(1박스) 박스 손상있음 구매시 참고해주세요 (유통기한 2029-02-23)",
                "price_vnd": 800000,
                "price_text": "800,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
            },
            {
                "id": "2149190",
                "name": "아프니벤큐액 15ml * 12포",
                "price_vnd": 300000,
                "price_text": "300,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 3,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
            },
            {
                "id": "2149192",
                "name": "오라메디연고",
                "price_vnd": 150000,
                "price_text": "150,000동",
                "status": "판매중",
                "in_stock": True,
                "is_sold_out": False,
                "orderable_now": True,
                "stock": 8,
                "stock_tracked": True,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
            },
            {
                "id": "2149193",
                "name": "이가탄 1박스 60정",
                "price_vnd": 500000,
                "price_text": "500,000동",
                "status": "판매중지",
                "in_stock": False,
                "is_sold_out": False,
                "orderable_now": False,
                "stock": None,
                "stock_tracked": False,
                "category_id": "52596",
                "category_name": "잇몸질환보조제/ 구내염약",
            },
        ]
        self.supplement_products = (
            self.health_products + self.hangover_products
            + self.child_supplement_products + self.mosquito_products
        )

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        if self.fail:
            raise DeliveryKError("DeliveryK HTTP 500 (/stub)")

    def get_shop_info(self):
        self._record("get_shop_info")
        return {
            "shop": {
                "id": "7537",
                "name": "우리약국(호치민)",
                "address": "Ho Chi Minh City, District 7, Phu My Hung",
                "phone": "+84 366551106",
                "kakaotalk_id": "wooriyak",
                "rating": 5.0,
            },
            "status": {
                "is_open_now": True,
                "is_delivery_now": True,
                "is_break_now": False,
                "is_holiday_now": False,
                "is_weekly_holiday_now": False,
                "is_accepting_orders": True,
                "summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "notice": "테스트 공지",
            },
            "hours": {
                "timezone": "Asia/Ho_Chi_Minh",
                "open": "08:00",
                "close": "22:00",
                "break_time": None,
                "delivery_start": "08:00",
                "delivery_end": "21:40",
                "weekly_holiday": None,
            },
            "delivery": {
                "is_delivery": True,
                "delivery_fee_vnd": self.fee,
                "delivery_fee_text": "무료" if self.fee == 0 else f"{self.fee:,}동",
                "min_order_vnd": self.min_order,
                "min_order_text": "최소주문금액 없음" if self.min_order == 0 else f"{self.min_order:,}동",
                "estimated_time_text": "24-32분",
                "payment_methods": ["만나서 현금결제", "계좌이체"],
            },
            "notices": {
                "status_notice": "테스트 공지",
                "order_notice": "계좌이체 부탁드립니다",
                "shop_description": "우리약국 소개",
            },
            "fetched_at": "2026-12-21T08:00:00+07:00",
            "cache_ttl_seconds": 45,
            "from_cache": False,
        }

    def search_products(self, query, limit=10, *, with_description=True):
        self._record("search_products", query, limit)
        q = (query or "").lower()
        items = [p for p in self.products if q in p["name"].lower() or q in "감기약 타이레놀"]
        # 영양제·건강기능식품·숙취해소제는 이름에 검색어가 실제로 들어간 상품만 돌려준다.
        items += [p for p in self.supplement_products if q and q in p["name"].lower()]
        # 연고 상품도 이름에 검색어가 들어간 것만 돌려준다 (예: '에스로반' → '에스로반 연고 10g').
        items += [p for p in self.ointment_products if q and q in p["name"].lower()]
        # 안약(옵티마이·시크린원)과 코감기 코너(노즈·콘택 콜드·코앤쿨·오트리빈)도 이름 매칭으로 돌려준다.
        items += [p for p in self.eye_products if q and q in p["name"].lower()]
        items += [p for p in self.rhinitis_products if q and q in p["name"].lower()]
        # 감기/장염약 combo 카테고리(코감기 콤보·몸살감기약 combo 등)도 이름 매칭으로 돌려준다.
        items += [p for p in self.momsal_products if q and q in p["name"].lower()]
        # 진통해열/소염제 코너 상품도 이름에 검색어가 들어간 것만 돌려준다 (예: '인플라' → '인플라정  1박스 10정 (소염제)').
        items += [p for p in self.pain_products if q and q in p["name"].lower()]
        # 잇몸질환보조제/ 구내염약 코너 상품도 이름 매칭으로 돌려준다.
        # (실제 배달K처럼 search_menu('구내염') 결과에는 구내염겔·이바내정만 나오고 페리톡겔은 나오지 않는다)
        items += [p for p in self.mouth_ulcer_products if q and q in p["name"].lower()]
        return {
            "shop_id": "7537",
            "query": query,
            "total_matches": len(items),
            "returned": len(items[:limit]),
            "currency": "VND",
            "shop_open_now": True,
            "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
            "items": items[:limit],
        }

    def get_product_detail(self, product_id):
        self._record("get_product_detail", product_id)
        for product in self.products + self.mouth_ulcer_products + self.eye_products:
            if str(product.get("id")) == str(product_id):
                return dict(product)
        return None

    # /api/menu?category_id=... 는 카테고리 ID 로 조회한다 (배달K_client.resolve_category 와 같은 매핑)
    CATEGORY_ID_ALIASES = {
        "1": "증상별 조제약",
        "2": "진통해열/소염제",
        "52605": "어린이 일반의약품/어린이 제품",
        "52909": "어린이조제약(만3세이상~만15세미만)",
        "52596": "잇몸질환보조제/ 구내염약",
    }

    def get_categories(self):
        self._record("get_categories")
        return {
            "shop_id": "7537",
            "category_count": 4,
            "total_products": 8,
            "categories": [
                {
                    "id": "1", "name": "증상별15세이상성인조제약(전문의약품)", "grid_name": "증상별 조제약",
                    "description": "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다",
                    "products_count": 1, "new_products_count": 0, "has_new": False, "on_sale": True, "is_hidden": False,
                },
                {
                    "id": "2", "name": "진통해열/소염제", "grid_name": "",
                    "description": "",
                    "products_count": 2, "new_products_count": 1, "has_new": True, "on_sale": True, "is_hidden": False,
                },
                {
                    "id": "52605", "name": "어린이 일반의약품/어린이 제품", "grid_name": "",
                    "description": "",
                    "products_count": 3, "new_products_count": 0, "has_new": False, "on_sale": True, "is_hidden": False,
                },
                {
                    "id": "52909", "name": "어린이조제약(만3세이상~만15세미만)", "grid_name": "",
                    "description": "만3세미만은 의사 진료 보세요/항생제는 가루약은 조제 불가,알약(30kg이상)만 가능합니다",
                    "products_count": 2, "new_products_count": 0, "has_new": False, "on_sale": True, "is_hidden": False,
                },
            ],
            "fetched_at": "2026-12-21T08:00:00+07:00",
            "from_cache": False,
        }

    def get_category_items(self, category_name, *, on_sale_only=False):
        self._record("get_category_items", category_name)
        category_name = self.CATEGORY_ID_ALIASES.get(str(category_name), category_name)
        if category_name == "진통해열/소염제":
            items = [self.products[0], self.products[1]] + list(self.pain_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock", it.get("status") == "판매중")]
            return {
                "shop_id": "7537",
                "category": {"id": "75742", "name": "진통해열/소염제", "products_count": len(items)},
                "total_in_category": len(items),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("기침,가래 목 감기약", "목감기", "목감기 코너"):
            items = list(self.throat_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "75755", "name": "기침,가래 목 감기약", "grid_name": "", "products_count": len(self.throat_products)},
                "total_in_category": len(self.throat_products),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("감기/장염약 combo(일반의약품)", "감기/장염약 combo", "몸살감기약"):
            items = list(self.momsal_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "92026", "name": "감기/장염약 combo(일반의약품)", "grid_name": "", "products_count": len(self.momsal_products)},
                "total_in_category": len(self.momsal_products),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("제산제/역류성식도염/소화제", "제산제", "속쓰림"):
            items = list(self.stomach_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52589", "name": "제산제/역류성식도염/소화제", "grid_name": "", "products_count": len(self.stomach_products)},
                "total_in_category": len(self.stomach_products),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("설사 지사제/위경련 및 복통약", "설사", "지사제"):
            items = list(self.diarrhea_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "75769", "name": "설사 지사제/위경련 및 복통약", "grid_name": "", "products_count": len(self.diarrhea_products)},
                "total_in_category": len(self.diarrhea_products),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("근육이완제/파스류", "파스", "근육이완제"):
            items = list(self.muscle_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52599", "name": "근육이완제/파스류", "grid_name": "", "products_count": len(self.muscle_products)},
                "total_in_category": len(self.muscle_products),
                "returned": len(items),
                "items": items,
            }
        if category_name == "증상별 조제약":
            items = [self.products[2]] + list(self.extra_compounded_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52616", "name": "증상별15세이상성인조제약(전문의약품)", "grid_name": "증상별 조제약", "products_count": len(items)},
                "total_in_category": len(items),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("약성분연고및크림/무좀약/비판텐제품", "약성분연고 및 크림/무좀약/비판텐제품", "연고"):
            items = list(self.ointment_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52598", "name": "약성분연고및크림/무좀약/비판텐제품", "grid_name": "", "products_count": len(self.ointment_products)},
                "total_in_category": len(self.ointment_products),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name in ("안약/안연고/안대(렌즈세척제포함)", "안약", "안연고"):
            items = list(self.eye_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52706", "name": "안약/안연고/안대(렌즈세척제포함)", "grid_name": "", "products_count": len(self.eye_products)},
                "total_in_category": len(self.eye_products),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name in ("코감기약/알러지비염/알러지약/코세척제", "코감기", "코감기 코너"):
            items = list(self.rhinitis_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52593", "name": "코감기약/알러지비염/알러지약/코세척제", "grid_name": "", "products_count": len(self.rhinitis_products)},
                "total_in_category": len(self.rhinitis_products),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name in ("어린이 일반의약품", "어린이 일반의약품/어린이 제품"):
            items = list(self.child_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52605", "name": "어린이 일반의약품/어린이 제품", "grid_name": "", "products_count": len(self.child_products)},
                "total_in_category": len(self.child_products),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("어린이조제약", "어린이조제약(만3세이상~만15세미만)"):
            items = list(self.child_compounded_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52909", "name": "어린이조제약(만3세이상~만15세미만)", "grid_name": "", "products_count": len(self.child_compounded_products)},
                "total_in_category": len(self.child_compounded_products),
                "returned": len(items),
                "items": items,
            }
        if category_name in ("건강기능식품/마시는수액", "건강기능식품"):
            items = list(self.health_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52604", "name": "건강기능식품/마시는수액", "grid_name": "", "products_count": len(self.health_products)},
                "total_in_category": len(items),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name in ("숙취해소제/아티소", "숙취해소제"):
            items = list(self.hangover_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52615", "name": "숙취해소제/아티소", "grid_name": "", "products_count": len(self.hangover_products)},
                "total_in_category": len(items),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name == "어린이영양제":
            items = [it for it in self.child_supplement_products if it.get("category_name") == "어린이영양제"]
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52606", "name": "어린이영양제", "grid_name": "", "products_count": len(items)},
                "total_in_category": len(items),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name in ("잇몸질환보조제/ 구내염약", "잇몸질환보조제", "구내염", "구내염약", "잇몸"):
            items = list(self.mouth_ulcer_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52596", "name": "잇몸질환보조제/ 구내염약", "grid_name": "", "products_count": len(self.mouth_ulcer_products)},
                "total_in_category": len(self.mouth_ulcer_products),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        if category_name in ("벌레물렸을때바르는약/모기기피제/개미약", "모기기피제", "벌레물림"):
            items = list(self.mosquito_products)
            if on_sale_only:
                items = [it for it in items if it.get("in_stock")]
            return {
                "shop_id": "7537",
                "category": {"id": "52618", "name": "벌레물렸을때바르는약/모기기피제/개미약", "grid_name": "", "products_count": len(self.mosquito_products)},
                "total_in_category": len(self.mosquito_products),
                "returned": len(items),
                "items": items,
                "shop_open_now": True,
                "shop_status_summary": "지금 영업 중이고 배달 주문을 받고 있습니다",
                "fetched_at": "2026-12-21T08:00:00+07:00",
                "from_cache": False,
            }
        return {"error": f"'{category_name}' 카테고리를 찾지 못했습니다.", "available_categories": ["진통해열/소염제", "증상별 조제약", "어린이 일반의약품"]}

    def get_sold_out_items(self):
        self._record("get_sold_out_items")
        return {
            "shop_id": "7537",
            "scanned_products": 3,
            "sold_out_count": 1,
            "paused_count": 0,
            "sold_out": [self.products[1]],
            "paused": [],
            "summary": "품절 1개, 판매중지 0개",
        }


@pytest.fixture(scope="session")
def client():
    with TestClient(server.app, base_url="http://testserver") as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _default_vn_noon(monkeypatch):
    """기존 pytest 테스트는 실제 호치민 시각과 무관하게 영업 중(12:00)을 기본값으로 쓴다.

    영업시간 경계·영업시간 외 동작을 시험하는 테스트는 explicit now= 를 넘기거나
    이 테스트 안에서 monkeypatch.setattr(shop_policy, "vn_now", ...) 로 덮어쓴다.
    """
    noon = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone(timedelta(hours=7)))
    monkeypatch.setattr(shop_policy, "vn_now", lambda: noon)


@pytest.fixture(autouse=True)
def _clean_state(client):
    """매 테스트 전: 쿠키·요청 제한·로그인 실패 기록·AI 답변 설정 초기화."""
    client.cookies.clear()
    server.chat_limiter.reset()
    server.order_limiter.reset()
    server.order_lookup_limiter.reset()
    admin_auth.reset_rate_limits()
    server.chat_service.reset_client()
    server.ai_settings_store.reset()
    server.delivery_zones_store.reset()
    server.chat_session_store.reset()
    server._PRODUCT_GUIDE_CACHE.clear()
    delivery_fee.clear_geocode_cache()
    delivery_fee.clear_road_distance_cache()
    # exchange_rate: 메모리 + SQLite 저장 환율까지 함께 비워 테스트 간 오염을 막는다.
    exchange_rate.reset_cache(clear_db=True)
    # 📅 임시 휴무일 — 테스트가 남긴 임시 휴무일이 다음 테스트의 영업 상태에 영향을 주지 않게 비운다.
    try:
        for _holiday in server.order_store.list_shop_holidays():
            server.order_store.delete_shop_holiday(_holiday["date"])
    except Exception:  # noqa: BLE001
        pass
    # 전체메뉴 설명 인덱스: 테스트에서는 자동 백그라운드 스캔(새 스레드) 없이 깨끗하게 시작
    medicine_lookup.reset_menu_index()
    _old_auto_warm = medicine_lookup.MENU_INDEX_AUTO_WARM
    _old_scan_delay = medicine_lookup.MENU_INDEX_SCAN_DELAY
    medicine_lookup.MENU_INDEX_AUTO_WARM = False
    medicine_lookup.MENU_INDEX_SCAN_DELAY = 0.0
    yield
    medicine_lookup.MENU_INDEX_AUTO_WARM = _old_auto_warm
    medicine_lookup.MENU_INDEX_SCAN_DELAY = _old_scan_delay
    medicine_lookup.reset_menu_index()
    server.ai_settings_store.reset()
    server.delivery_zones_store.reset()
    server.chat_session_store.reset()
    delivery_fee.clear_geocode_cache()
    delivery_fee.clear_road_distance_cache()
    exchange_rate.reset_cache(clear_db=True)
    try:
        for _holiday in server.order_store.list_shop_holidays():
            server.order_store.delete_shop_holiday(_holiday["date"])
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def _legacy_ai_auto_reply_on(_clean_state):
    """기존 /api/chat AI 테스트들은 전역 AI 자동 답변 ON 상태(자유 질문도 AI 답변)를 전제로 한다.

    제품 기본값은 OFF(빠른질문만 AI 답변 · 자유 질문은 직원 직접 답변)이므로,
    전역 스위치 OFF 기본값·동작을 검증하는 테스트는 ai_off_default 픽스처를 함께 요청한다.
    """
    server.ai_settings_store.update({"ai_auto_reply_enabled": True})
    yield


@pytest.fixture()
def ai_off_default():
    """전역 AI 자동 답변을 제품 기본값(OFF)으로 되돌린다 — 기본값 검증·OFF 동작 테스트용."""
    server.ai_settings_store.reset()
    yield


@pytest.fixture(autouse=True)
def _offline_external_http(monkeypatch):
    """오프라인 단위테스트 — 실제 OSRM/Nominatim 로 나가지 않도록 외부 HTTP 호출을 막는다.

    (도로거리는 직선거리 * 1.4 폴백이 쓰인다. 개별 테스트에서 urlopen 을 가짜로 바꾸면 그 가짜가 우선한다.)
    """

    def _blocked_urlopen(request, *args, **kwargs):
        raise OSError("offline test: external HTTP blocked")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", _blocked_urlopen)


@pytest.fixture()
def tmp_store(tmp_path):
    store = orders_mod.OrderStore(str(tmp_path / "orders.db"))
    previous = server.order_store
    server.order_store = store
    yield store
    server.order_store = previous
    store.close()


@pytest.fixture()
def tmp_settings(tmp_path):
    store = ai_settings.AISettingsStore(str(tmp_path / "orders.db"))
    previous = server.ai_settings_store
    server.ai_settings_store = store
    yield store
    server.ai_settings_store = previous
    store.close()


@pytest.fixture()
def tmp_zones(tmp_path):
    store = delivery_fee.DeliveryZonesStore(str(tmp_path / "orders.db"))
    previous = server.delivery_zones_store
    server.delivery_zones_store = store
    yield store
    server.delivery_zones_store = previous
    store.close()


@pytest.fixture()
def stub_dk(monkeypatch):
    stub = StubDeliveryK()
    monkeypatch.setattr(server, "client", stub)
    return stub
