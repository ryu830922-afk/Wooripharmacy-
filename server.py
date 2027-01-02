# -*- coding: utf-8 -*-
"""우리약국(호치민) 배달K 실시간 조회 — Claude Custom Connector용 Remote MCP 서버.

- 전송: MCP Streamable HTTP (stateless, JSON 응답) — 엔드포인트 `/mcp`
- 상태 확인: `GET /health`
- 도구 5개(모두 읽기 전용):
    get_shop_info, search_menu, list_categories, get_category_items, get_sold_out_items
- 환경변수 MCP_AUTH_TOKEN 이 설정돼 있으면 `/mcp` 요청에
  `Authorization: Bearer <MCP_AUTH_TOKEN>` 헤더를 요구한다. (비어 있으면 로그인 없음)

실행 (로컬):
    uvicorn server:app --host 127.0.0.1 --port 8000
실행 (Render):
    uvicorn server:app --host 0.0.0.0 --port $PORT
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

import admin_auth
import ai_chat
import ai_settings
import chat_sessions
import delivery_fee
import delivery_note_i18n
import deliveryk
import exchange_rate
import medicine_lookup
import orders
import shop_policy
import web_push
from ai_chat import PharmacyChat
from deliveryk import DeliveryKClient, DeliveryKError, now_iso
from notifications import new_order_message, send_telegram, telegram_configured
from rate_limit import SlidingWindowLimiter

VERSION = "1.2.0"
TOOL_NAMES = [
    "get_shop_info",
    "search_menu",
    "list_categories",
    "get_category_items",
    "get_sold_out_items",
]

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
log = logging.getLogger("woori.mcp")

AUTH_TOKEN = (os.getenv("MCP_AUTH_TOKEN") or "").strip()

client = DeliveryKClient()

mcp = FastMCP(
    "woori-pharmacy-deliveryk",
    instructions=(
        "우리약국(호치민)이 배달K(shop 7537)에 등록한 매장의 공개 데이터를 실시간(최대 45초 캐시)으로 조회하는 "
        "읽기 전용 도구 모음입니다. 가격 단위는 베트남 동(VND)입니다. "
        "get_shop_info 로 지금 영업 상태·영업시간·공지·배달 정보를, search_menu 로 메뉴 검색을, "
        "list_categories 와 get_category_items 로 카테고리별 메뉴를, get_sold_out_items 로 품절·판매중지 메뉴를 확인합니다. "
        "주문·결제·수정은 하지 않습니다."
    ),
    stateless_http=True,
    json_response=True,
    streamable_http_path="/mcp",
    # Render/프록시 뒤에서 외부 호스트(예: xxx.onrender.com)로 접근하므로 DNS 리바인딩 검사를 끈다.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    log_level=os.getenv("MCP_LOG_LEVEL", "INFO").upper(),
)


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _error(message: str, **extra) -> str:
    payload = {"error": message, "fetched_at": now_iso()}
    payload.update(extra)
    return _dumps(payload)


def is_shop_open(now=None) -> bool:
    """베트남 시간(Asia/Ho_Chi_Minh) 월~토 08:00~21:40(배달 주문 접수 가능 시간) 기준 현재 주문 가능 여부.

    shop_policy.is_shop_open 에 위임한다. (테스트에서 server.is_shop_open 또는
    shop_policy.is_shop_open / shop_policy.vn_now 를 바꾸면 주문 라우트에도 반영된다)
    """
    return shop_policy.is_shop_open(now)


def is_delivery_open(now=None) -> bool:
    """배달 주문 접수 가능 시간 여부 (shop_policy.is_delivery_open 위임)."""
    return shop_policy.is_delivery_open(now)


# ---------------------------------------------------------------------------
# 증상 → 카테고리/우선순위 확장 (목감기 코너 · 진통소염제 코너 · 단독 몸살)
# ---------------------------------------------------------------------------

def _compact_name(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _rank_items(items: list[dict], tier_fn) -> list[dict]:
    """재고 있는 상품(in_stock: true)을 먼저, 같은 재고 상태끼리는 tier_fn 순으로 정렬."""
    return sorted(
        (it for it in items if isinstance(it, dict)),
        key=lambda it: (
            0 if ai_chat._is_in_stock(it) else 1,
            int(tier_fn(it)),
            str(it.get("name") or ""),
        ),
    )


def _throat_item_tier(item: dict, focus: str = "") -> int:
    """목감기 코너 정렬 — 손님 증상(focus)에 따라 우선 약을 바꾼다.

    - focus == "throat_raw" (편도염·인후통·목 칼칼함): 화이투벤 코프 → 코프 계열 → 쎄파렉신 → 모가프텐 → 기타
    - focus == "phlegm" (가래가 많음/가래만): 뮤코다인 → 화이투벤 코프 → 코프 계열 → 기타
    - focus == "cough_only" (기침만): 코푸시럽에스 → 프로스판 → 화이투벤 코프 → 코프 계열 → 기타
    - 기본·"throat_cof" (목통증·목감기 · 기침+가래+목통증/두통 복합): 화이투벤 코프 → 코프 계열 → 인후통·목 일반의약품 → 기타
    """
    name = _compact_name(item.get("name"))
    is_cof = "코프" in name
    if focus == "phlegm":
        if "뮤코다인" in name:
            return 0
        if "화이투벤" in name:
            return 1
        if is_cof:
            return 2
        return 4
    if focus == "cough_only":
        if "코푸" in name:
            return 0
        if "프로스판" in name or "prospan" in name:
            return 1
        if "화이투벤" in name:
            return 2
        if is_cof:
            return 3
        return 5
    if focus == "throat_raw":
        if "화이투벤" in name:
            return 0
        if is_cof:
            return 1
        if "쎄파렉신" in name:
            return 2
        if "모가프텐" in name:
            return 3
        if any(k in name for k in ("인후", "스트렙실", "목스프레이", "가글", "트로키", "캔디", "프로폴리스", "스프레이", "세정액")):
            return 4
        return 5
    if "화이투벤" in name:
        return 0
    if is_cof:
        return 1
    if any(k in name for k in ("인후", "스트렙실", "목스프레이", "가글", "트로키", "캔디", "프로폴리스", "스프레이", "세정액")):
        return 2
    return 3


# 증상 초점(focus)별 목감기 코너 우선 키워드·안내
_THROAT_FOCUS_PRIORITY: dict[str, tuple[list[str], str]] = {
    "throat_raw": (
        ["코프", "화이투벤", "쎄파렉신", "모가프텐"],
        "편도염·인후통·목 칼칼함 손님에게는 재고 있는(in_stock: true) 코프 계열 일반의약품(화이투벤 코프연질캡슐·모드코프S·캐롤비B 코프 등) + "
        "쎄파렉신(쎄파렉신 한박스 10캡슐) + 모가프텐(모가프텐 한박스 12정)을 함께 우선 추천하세요. 품절·판매중지 상품은 추천하지 않습니다.",
    ),
    "throat_cof": (
        ["코프", "화이투벤"],
        "목 통증·목감기(기침+가래+목통증, 기침+가래+두통 복합 포함) 손님에게는 재고 있는(in_stock: true) 코프 계열 일반의약품"
        "(상품명에 '코프', 예: 화이투벤 코프연질캡슐)을 최우선으로 추천하세요. 품절·판매중지 상품은 추천하지 않습니다.",
    ),
    "phlegm": (
        ["뮤코다인"],
        "가래가 많거나 가래만 있는 손님에게는 재고 있는(in_stock: true) 뮤코다인(뮤코다인캡슐)을 최우선으로 추천하세요. "
        "재고가 없으면 코프 계열로 대체 안내하고, 품절·판매중지 상품은 추천하지 않습니다.",
    ),
    "cough_only": (
        ["코푸시럽에스", "프로스판"],
        "기침만 있는 손님에게는 재고 있는(in_stock: true) 코푸시럽에스와 프로스판 종류(프로스판 포르테 시럽·프로스판 캔디약 등)를 함께 우선 추천하세요. "
        "프로스판은 다른 복합 증상보다 단독 기침일 때 추천하고, 품절·판매중지 상품은 추천하지 않습니다.",
    ),
}

_THROAT_DEFAULT_NOTE = (
    "목감기 코너(기침,가래 목 감기약)입니다. 목 통증·목감기 손님에게는 재고 있는(in_stock: true) "
    "코프 계열 일반의약품(상품명에 '코프', 예: 화이투벤 코프연질캡슐)을 최우선으로, 다음으로 인후통·목감기 "
    "일반의약품을 1~2개 추천하세요. 편도염·인후통·목 칼칼함에는 코프 계열+쎄파렉신+모가프텐, "
    "가래가 많을 때는 뮤코다인캡슐, 기침만 있을 때는 코푸시럽에스+프로스판 종류를 우선 추천합니다. "
    "기침+가래+목통증/두통 복합 증상에는 코프 계열을 추천하세요. 품절·판매중지 상품은 추천하지 않습니다."
)


def _pain_item_tier(item: dict) -> int:
    """진통소염제 코너 정렬: 타이레놀 500mg → 타이레놀 이알 → 탁센 이부프로펜 → 탁센 덱시 → 탁센 나프록센 → 기타."""
    name = _compact_name(item.get("name"))
    if "타이레놀500mg" in name:
        return 0
    if "타이레놀이알" in name:
        return 1
    if "탁센" in name and "이부프로펜" in name:
        return 2
    if "탁센덱시" in name:
        return 3
    if "탁센나프록센" in name:
        return 4
    return 5


def _migraine_pain_item_tier(item: dict) -> int:
    """편두통 정렬: 탁센 나프록센 → 타이레놀 500mg → 타이레놀 이알 → 탁센 이부프로펜 → 탁센 덱시 → 기타."""
    name = _compact_name(item.get("name"))
    if "탁센나프록센" in name:
        return 0
    if "타이레놀500mg" in name:
        return 1
    if "타이레놀이알" in name:
        return 2
    if "탁센" in name and "이부프로펜" in name:
        return 3
    if "탁센덱시" in name:
        return 4
    return 5


def _is_muscle_relaxant_category_name(name: Any) -> bool:
    """카테고리 이름이 근육이완제/파스류(어깨결림·담 코너)인지."""
    compact = _compact_name(name)
    return "근육이완" in compact or ("파스" in compact and ("근육" in compact or "이완" in compact))


def _dam_item_tier(item: dict) -> int:
    """어깨결림·담 정렬: 리렉스담정(진통+근육이완제) → 파스류 → 기타 근육이완제."""
    name = _compact_name(item.get("name"))
    if ai_chat.DAM_RELIEF_PRODUCT_KEYWORD in name:
        return 0
    if any(
        k in name
        for k in (
            "케토톱", "살롱파스", "살론파스", "타이거", "타이거밤", "신신", "아렉스", "안티푸라민",
            "조아팝", "류파프", "볼타렌", "스타밤", "콜드겔", "이글", "코인", "동전", "파스", "스프레이",
        )
    ):
        return 1
    return 2


def _dam_shoulder_search(query: str, limit: int = 10, *, include_momsal_combo: bool = False) -> dict | None:
    """근육통·담·결림 검색어를 '근육이완제/파스류' 카테고리 조회(+탁센 나프록센)로 확장한다.

    재고 있는 리렉스담정(진통+근육이완제)을 맨 앞에, 그 다음 탁센 나프록센(기존 진통제)과
    파스류·근육이완제를 정렬한다. include_momsal_combo=True(몸살·근육통만)면 몸살감기약 combo도 뒤에 더한다.
    """
    limit = max(1, min(int(limit or 10), 30))
    muscle_res = client.get_category_items(ai_chat.MUSCLE_RELAXANT_CATEGORY_NAME)
    if muscle_res.get("error"):
        return None
    muscle_items = list(muscle_res.get("items") or [])
    ranked_muscle = _rank_items(muscle_items, _dam_item_tier)
    cat = muscle_res.get("category") or {}
    matched_categories = [{
        "id": cat.get("id") or "",
        "name": cat.get("name") or ai_chat.MUSCLE_RELAXANT_CATEGORY_NAME,
    }]
    head = [it for it in ranked_muscle if ai_chat.DAM_RELIEF_PRODUCT_KEYWORD in _compact_name(it.get("name"))]
    rest = [it for it in ranked_muscle if ai_chat.DAM_RELIEF_PRODUCT_KEYWORD not in _compact_name(it.get("name"))]
    napro: list[dict] = []
    pain_res = client.get_category_items(ai_chat.PAIN_CATEGORY_NAME)
    if not pain_res.get("error"):
        napro = [
            it for it in (pain_res.get("items") or [])
            if "탁센나프록센" in _compact_name(it.get("name"))
        ]
        napro = _rank_items(napro, lambda it: 0)
        if napro:
            pain_cat = pain_res.get("category") or {}
            matched_categories.append({
                "id": pain_cat.get("id") or "",
                "name": pain_cat.get("name") or ai_chat.PAIN_CATEGORY_NAME,
            })
    combo: list[dict] = []
    if include_momsal_combo:
        combo_res = client.get_category_items(ai_chat.MOMSAL_COMBO_CATEGORY_NAME)
        if not combo_res.get("error"):
            combo_items = list(combo_res.get("items") or [])
            combo = _rank_items(combo_items, lambda it: 0 if "몸살감기약" in _compact_name(it.get("name")) else 5)
            if combo:
                combo_cat = combo_res.get("category") or {}
                matched_categories.append({
                    "id": combo_cat.get("id") or "",
                    "name": combo_cat.get("name") or ai_chat.MOMSAL_COMBO_CATEGORY_NAME,
                })
    ranked: list[dict] = []
    seen: set[str] = set()
    for it in list(head) + list(napro) + list(rest) + list(combo):
        key = str(it.get("id") or "") or _compact_name(it.get("name"))
        if key and key not in seen:
            seen.add(key)
            ranked.append(it)
    if not ranked:
        return None
    return {
        "shop_id": muscle_res.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": matched_categories[0],
        "matched_categories": matched_categories,
        "priority_keywords": ["리렉스담정", "파스", "탁센 나프록센"],
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": muscle_res.get("shop_open_now"),
        "shop_status_summary": muscle_res.get("shop_status_summary"),
        "note": (
            "근육통·담·결림 검색어를 배달K '근육이완제/파스류' 카테고리(전체메뉴의 파스·스프레이 파스·근육이완제 모음) 조회로 확장했습니다. "
            "재고 있는(in_stock: true) 리렉스담정(진통+근육이완제)을 맨 앞에, 탁센 나프록센과 "
            "파스류(케토톱·살롱파스·신신아렉스파스·안티푸라민 파스·타이거 밤 파스 등)를 그 뒤에 정렬했으니, "
            "재고 있는 리렉스담정과 파스류 종류를 함께 추천하세요. "
            "담·근육통 조제약(L4 관절 염좌 및 근육통/담 걸렸을때)은 '증상이 심한 경우' 버튼·조제약 요청 때만 안내하세요."
        ),
        "items": ranked[:limit],
        "fetched_at": muscle_res.get("fetched_at"),
        "from_cache": muscle_res.get("from_cache"),
    }


def _throat_category_search(query: str, limit: int = 10) -> dict | None:
    """목 통증·목감기·인후통(또는 코프·화이투벤) 검색어를 '기침,가래 목 감기약' 카테고리 조회로 확장."""
    limit = max(1, min(int(limit or 10), 30))
    result = client.get_category_items(ai_chat.THROAT_CATEGORY_NAME)
    if result.get("error"):
        return None
    items = list(result.get("items") or [])
    focus = ai_chat.respiratory_focus(query)
    ranked = _rank_items(items, lambda it: _throat_item_tier(it, focus))
    cat = result.get("category") or {}
    priority_keywords, focus_note = _THROAT_FOCUS_PRIORITY.get(
        focus, (["코프", "화이투벤"], _THROAT_DEFAULT_NOTE)
    )
    return {
        "shop_id": result.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": {
            "id": cat.get("id") or "",
            "name": cat.get("name") or ai_chat.THROAT_CATEGORY_NAME,
        },
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": result.get("shop_open_now"),
        "shop_status_summary": result.get("shop_status_summary"),
        "respiratory_focus": focus,
        "priority_keywords": list(priority_keywords),
        "priority_note": focus_note,
        "note": (
            "손님의 목 통증·목감기·편도염·인후통·목 칼칼함이나 가래·기침 표현(또는 코프·화이투벤 검색어)을 "
            "배달K '기침,가래 목 감기약' 카테고리(목감기 코너) 조회로 확장했습니다. "
            f"{focus_note}"
        ),
        "items": ranked[:limit],
        "fetched_at": result.get("fetched_at"),
        "from_cache": result.get("from_cache"),
    }


def _pain_category_search(query: str, limit: int = 10, *, moms_only: bool = False, migraine: bool = False) -> dict | None:
    """두통·몸살·열 검색어를 '진통해열/소염제' 카테고리 조회로 확장.

    moms_only=True(단독 몸살·근육통)면 탁센 나프록센과 몸살감기약 combo를 맨 앞에 둔다.
    migraine=True(편두통·편두통약)면 탁센 나프록센을 맨 앞에, 타이레놀 500mg·타이레놀 이알을 그 뒤에 둔다.
    """
    limit = max(1, min(int(limit or 10), 30))
    pain_res = client.get_category_items(ai_chat.PAIN_CATEGORY_NAME)
    if pain_res.get("error"):
        return None
    pain_items = list(pain_res.get("items") or [])
    cat = pain_res.get("category") or {}
    combo_items: list[dict] = []
    combo_cat: dict = {}
    if moms_only:
        combo_res = client.get_category_items(ai_chat.MOMSAL_COMBO_CATEGORY_NAME)
        if not combo_res.get("error"):
            combo_items = list(combo_res.get("items") or [])
            combo_cat = combo_res.get("category") or {}
        ranked_pain = _rank_items(
            pain_items,
            lambda it: 0 if "탁센나프록센" in _compact_name(it.get("name")) else 5,
        )
        ranked_combo = _rank_items(
            combo_items,
            lambda it: 0 if "몸살감기약" in _compact_name(it.get("name")) else 5,
        )
        head = [it for it in ranked_pain if "탁센나프록센" in _compact_name(it.get("name")) and ai_chat._is_in_stock(it)]
        head += [it for it in ranked_combo if "몸살감기약" in _compact_name(it.get("name")) and ai_chat._is_in_stock(it)]
        head_ids = {str(it.get("id")) for it in head}
        rest = [it for it in ranked_pain + ranked_combo if str(it.get("id")) not in head_ids]
        ranked = head + _rank_items(rest, _pain_item_tier)
        matched_categories = [{"id": cat.get("id") or "", "name": cat.get("name") or ai_chat.PAIN_CATEGORY_NAME}]
        if combo_cat:
            matched_categories.append({"id": combo_cat.get("id") or "", "name": combo_cat.get("name") or ai_chat.MOMSAL_COMBO_CATEGORY_NAME})
        note = (
            "단독 몸살·몸살기운·근육통 검색어를 '진통해열/소염제'와 '감기/장염약 combo(일반의약품)' "
            "카테고리 조회로 확장했습니다. 재고 있는(in_stock: true) 탁센 나프록센과 몸살감기약 combo를 "
            "맨 앞에 정렬했으니, 재고 있는 약만 추천하세요."
        )
    else:
        if migraine:
            ranked = _rank_items(pain_items, _migraine_pain_item_tier)
            matched_categories = [{"id": cat.get("id") or "", "name": cat.get("name") or ai_chat.PAIN_CATEGORY_NAME}]
            note = (
                "편두통·편두통약 검색어를 배달K '진통해열/소염제'(진통소염제 코너) 카테고리 조회로 확장했습니다. "
                "재고 있는(in_stock: true) 탁센 나프록센(탁센 나프록센 1박스 10캡슐 · 1통 30캡슐)을 맨 앞에, "
                "타이레놀 500mg·타이레놀 이알을 그 뒤에 정렬했으니, 재고 있는 약만 정확한 상품명 그대로 추천하세요."
            )
        else:
            ranked = _rank_items(pain_items, _pain_item_tier)
            matched_categories = [{"id": cat.get("id") or "", "name": cat.get("name") or ai_chat.PAIN_CATEGORY_NAME}]
            note = (
                "두통·몸살·열 검색어를 배달K '진통해열/소염제'(진통소염제 코너) 카테고리 조회로 확장했습니다. "
                "재고 있는(in_stock: true) 타이레놀 500mg·타이레놀 이알·탁센 이부프로펜·탁센 덱시가 앞에 "
                "오도록 정렬했으니, 재고 있는 약만 추천하세요."
            )
    payload = {
        "shop_id": pain_res.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": matched_categories[0],
        "matched_categories": matched_categories,
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": pain_res.get("shop_open_now"),
        "shop_status_summary": pain_res.get("shop_status_summary"),
        "note": note,
        "items": ranked[:limit],
        "fetched_at": pain_res.get("fetched_at"),
        "from_cache": pain_res.get("from_cache"),
    }
    if migraine:
        payload["priority_keywords"] = ["탁센 나프록센", "타이레놀 500mg", "타이레놀 이알"]
        payload["migraine"] = True
    return payload


def _diarrhea_item_tier(item: dict) -> int:
    """설사 지사제 카테고리 정렬: 지사제(스멕타·로페스탑·듀오레플러스·스타빅·정로환) 먼저."""
    name = _compact_name(item.get("name"))
    if any(k in name for k in ("지사제", "스멕타", "로페스탑", "듀오레플러스", "스타빅", "정로환")):
        return 0
    if any(k in name for k in ("부스코판", "파네린", "위경련", "복통")):
        return 1
    return 2


def _stomach_item_tier(item: dict) -> int:
    """제산제/소화제 카테고리 정렬: 제산제·역류성식도염약을 먼저."""
    name = _compact_name(item.get("name"))
    if any(k in name for k in ("개비스콘", "알마겔", "겔포스", "역류", "파메딘", "카베진", "제산제")):
        return 0
    if any(k in name for k in ("소화제", "활명수", "베아제", "훼스탈", "까스")):
        return 1
    return 2


def _is_diarrhea_category_name(name: Any) -> bool:
    compact = _compact_name(name)
    return "설사" in compact and ("지사제" in compact or "복통" in compact or "위경련" in compact)


def _is_stomach_category_name(name: Any) -> bool:
    compact = _compact_name(name)
    return "제산제" in compact or ("역류" in compact and "소화제" in compact)


def _simple_category_search(
    query: str,
    category_name: str,
    tier_fn,
    note: str,
    limit: int = 10,
) -> dict | None:
    """증상 검색어를 해당 카테고리 조회로 확장한다(재고 있는 상품을 앞에 정렬)."""
    limit = max(1, min(int(limit or 10), 30))
    result = client.get_category_items(category_name)
    if result.get("error"):
        return None
    ranked = _rank_items(list(result.get("items") or []), tier_fn)
    cat = result.get("category") or {}
    return {
        "shop_id": result.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": {"id": cat.get("id") or "", "name": cat.get("name") or category_name},
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": result.get("shop_open_now"),
        "shop_status_summary": result.get("shop_status_summary"),
        "note": note,
        "items": ranked[:limit],
        "fetched_at": result.get("fetched_at"),
        "from_cache": result.get("from_cache"),
    }


HEALTH_SUPPLEMENT_CATEGORY_NAME = "건강기능식품/마시는수액"
HANGOVER_CATEGORY_NAME = "숙취해소제/아티소"
CHILD_OTC_CATEGORY_NAME = "어린이 일반의약품/어린이 제품"
CHILD_SUPPLEMENT_CATEGORY_NAME = "어린이영양제"
MOSQUITO_CATEGORY_NAME = "벌레물렸을때바르는약/모기기피제/개미약"
_STATUS_NOTE = (
    "status: 판매중=메뉴 노출·구매가능, 품절=재고 0, 판매중지=매장이 주문 스위치를 끔. "
    "orderable_now=true 는 지금(영업 중·주문 가능 시간) 바로 주문할 수 있다는 뜻입니다."
)


def _is_iron_product(item: dict) -> bool:
    """철분제·빈혈 보충제(철분·Iron·Feroglobin 등) 상품인지."""
    name = _compact_name(item.get("name"))
    return any(k in name for k in ("철분", "철결핍", "빈혈", "iron", "feroglobin", "헤모글로빈", "헤마틴"))


def _anemia_item_tier(item: dict) -> int:
    """빈혈 정렬: 바코민 헤비트 → 철분 → Iron·Feroglobin → 기타."""
    name = _compact_name(item.get("name"))
    if "바코민" in name and "헤비트" in name:
        return 0
    if "철분" in name:
        return 1
    if "iron" in name or "feroglobin" in name:
        return 2
    return 3


def _anemia_search(query: str, limit: int = 10) -> dict | None:
    """빈혈 검색어를 철분제(바코민 헤비트 우선) 조회로 확장한다."""
    limit = max(1, min(int(limit or 10), 30))
    collected: dict[str, dict] = {}
    categories: list[dict] = []
    meta: dict = {}

    def add_items(items: list[dict]) -> None:
        for it in items:
            if not isinstance(it, dict) or not it.get("name") or not _is_iron_product(it):
                continue
            key = str(it.get("id") or "") or _compact_name(it.get("name"))
            if key and key not in collected:
                collected[key] = it

    for cat_name in (HEALTH_SUPPLEMENT_CATEGORY_NAME, CHILD_OTC_CATEGORY_NAME):
        res = client.get_category_items(cat_name)
        if res.get("error"):
            continue
        if not meta:
            meta = res
        cat = res.get("category") or {}
        categories.append({"id": cat.get("id") or "", "name": cat.get("name") or cat_name})
        add_items(list(res.get("items") or []))

    for kw in ("철분제", "철분"):
        res = client.search_products(kw, limit=limit)
        if not meta:
            meta = res
        add_items(list(res.get("items") or []))

    if not collected:
        return None
    ranked = _rank_items(list(collected.values()), _anemia_item_tier)
    first_cat = categories[0] if categories else {"id": "", "name": HEALTH_SUPPLEMENT_CATEGORY_NAME}
    return {
        "shop_id": meta.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": first_cat,
        "matched_categories": categories,
        "priority_keywords": ["바코민 헤비트", "철분제"],
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": meta.get("shop_open_now"),
        "shop_status_summary": meta.get("shop_status_summary"),
        "note": (
            "빈혈 검색어를 철분제 조회로 확장했습니다. 재고 있는(in_stock: true) 철분제 중 "
            "'바코민 헤비트 (엽산, 철분, 멀티비타민 60정)'를 최우선으로 추천하고, 재고 있는 다른 철분제"
            "(Feroglobin B12 등)를 함께 안내해도 됩니다. 품절·판매중지 상품은 추천하지 않습니다. "
            + _STATUS_NOTE
        ),
        "items": ranked[:limit],
        "fetched_at": meta.get("fetched_at"),
        "from_cache": meta.get("from_cache"),
    }


_LIVER_SUPPLEMENT_ACCEPT = {
    "밀크씨슬": ("밀크씨슬", "밀크시슬", "실리마린"),
    "우루사": ("우루사",),
    "아티소": ("아티소", "actiso", "아티초크"),
}


def _is_liver_supplement_item(item: dict) -> bool:
    """간영양제 관련 상품(밀크씨슬·우루사·아티소·리버 등)인지."""
    name = _compact_name(item.get("name"))
    return any(
        k in name
        for k in ("밀크씨슬", "밀크시슬", "실리마린", "우루사", "아티소", "actiso", "아티초크", "리버", "liver", "간영양", "간보호")
    )


def _liver_supplement_item_tier(item: dict) -> int:
    """간영양제 정렬: 밀크씨슬 → 우루사 → 아티소 → 리버 → 기타."""
    name = _compact_name(item.get("name"))
    if "밀크씨슬" in name or "밀크시슬" in name or "실리마린" in name:
        return 0
    if "우루사" in name:
        return 1
    if "아티소" in name or "actiso" in name or "아티초크" in name:
        return 2
    if "리버" in name or "liver" in name:
        return 3
    return 4


def _liver_supplement_search(query: str, limit: int = 10) -> dict | None:
    """간영양제 검색어를 밀크씨슬·우루사·아티소 조회로 확장한다."""
    limit = max(1, min(int(limit or 10), 30))
    collected: dict[str, dict] = {}
    categories: list[dict] = []
    meta: dict = {}

    def add_item(it: dict, accept: tuple[str, ...] | None = None) -> None:
        if not isinstance(it, dict) or not it.get("name"):
            return
        name = _compact_name(it.get("name"))
        if accept is not None:
            if not any(k in name for k in accept):
                return
        elif not _is_liver_supplement_item(it):
            return
        key = str(it.get("id") or "") or name
        if key and key not in collected:
            collected[key] = it

    for cat_name in (HEALTH_SUPPLEMENT_CATEGORY_NAME, HANGOVER_CATEGORY_NAME):
        res = client.get_category_items(cat_name)
        if res.get("error"):
            continue
        if not meta:
            meta = res
        cat = res.get("category") or {}
        categories.append({"id": cat.get("id") or "", "name": cat.get("name") or cat_name})
        for it in res.get("items") or []:
            add_item(it)

    for kw, accept in _LIVER_SUPPLEMENT_ACCEPT.items():
        res = client.search_products(kw, limit=limit)
        if not meta:
            meta = res
        for it in res.get("items") or []:
            add_item(it, accept)

    if not collected:
        return None
    ranked = _rank_items(list(collected.values()), _liver_supplement_item_tier)
    first_cat = categories[0] if categories else {"id": "", "name": HEALTH_SUPPLEMENT_CATEGORY_NAME}
    return {
        "shop_id": meta.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": first_cat,
        "matched_categories": categories,
        "priority_keywords": ["밀크씨슬", "우루사", "아티소"],
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": meta.get("shop_open_now"),
        "shop_status_summary": meta.get("shop_status_summary"),
        "note": (
            "간영양제 검색어를 '건강기능식품/마시는수액'·'숙취해소제/아티소' 카테고리와 "
            "밀크씨슬·우루사·아티소 검색으로 확장했습니다. 재고 있는(in_stock: true) "
            "밀크씨슬, 우루사, 아티소를 함께 우선 추천하세요. 품절·판매중지 상품은 추천하지 않습니다. "
            + _STATUS_NOTE
        ),
        "items": ranked[:limit],
        "fetched_at": meta.get("fetched_at"),
        "from_cache": meta.get("from_cache"),
    }


def _hangover_item_tier(item: dict) -> int:
    """숙취 정렬: 숙취해소제 → 아티소 → 컨디션 → 기타."""
    name = _compact_name(item.get("name"))
    if "숙취해소제" in name:
        return 0
    if "아티소" in name or "actiso" in name or "아티초크" in name:
        return 1
    if "컨디션" in name:
        return 2
    return 3


def _hangover_search(query: str, limit: int = 10) -> dict | None:
    """숙취해소제·숙취 검색어를 '숙취해소제/아티소' 카테고리 조회로 확장한다(아티소 포함)."""
    limit = max(1, min(int(limit or 10), 30))
    res = client.get_category_items(HANGOVER_CATEGORY_NAME)
    if res.get("error"):
        return None
    collected: dict[str, dict] = {}
    for it in res.get("items") or []:
        if not isinstance(it, dict) or not it.get("name"):
            continue
        key = str(it.get("id") or "") or _compact_name(it.get("name"))
        if key and key not in collected:
            collected[key] = it
    try:
        arti = client.search_products("아티소", limit=limit)
    except DeliveryKError:
        arti = {}
    for it in arti.get("items") or []:
        if not isinstance(it, dict) or not it.get("name"):
            continue
        name = _compact_name(it.get("name"))
        if not any(k in name for k in ("아티소", "actiso", "아티초크")):
            continue
        key = str(it.get("id") or "") or name
        if key and key not in collected:
            collected[key] = it
    if not collected:
        return None
    ranked = _rank_items(list(collected.values()), _hangover_item_tier)
    cat = res.get("category") or {}
    return {
        "shop_id": res.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": {"id": cat.get("id") or "", "name": cat.get("name") or HANGOVER_CATEGORY_NAME},
        "priority_keywords": ["숙취해소제", "아티소"],
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": res.get("shop_open_now"),
        "shop_status_summary": res.get("shop_status_summary"),
        "note": (
            "숙취해소제·숙취 검색어를 배달K '숙취해소제/아티소' 카테고리 조회로 확장했습니다. "
            "재고 있는(in_stock: true) 숙취해소제와 아티소(아티소 DHG·아티소 BMT PREMIUM)를 함께 우선 "
            "추천하세요. 품절·판매중지 상품은 추천하지 않습니다. "
            + _STATUS_NOTE
        ),
        "items": ranked[:limit],
        "fetched_at": res.get("fetched_at"),
        "from_cache": res.get("from_cache"),
    }


# ---------------------------------------------------------------------------
# 종합영양제·멀티비타민 나이·성별 맞춤 / 어린이 영양제 / 모기 기피제·벌레 물림
# ---------------------------------------------------------------------------
_MULTIVITAMIN_ITEM_KEYWORDS = (
    "멀티비타민", "종합비타민", "멀티팩", "센트륨", "centrum", "컨디션멀티", "conditionmulti",
    "베로카", "berocca", "토코맥스", "tocomax",
)
_MULTIVITAMIN_FEMALE_KEYWORDS = ("여성", "여자", "우먼", "woman", "women", "걸스", "girls", "female")
_MULTIVITAMIN_MALE_KEYWORDS = ("남성", "남자", "포맨", "men's", "mens", "for men", "for man", "보이즈", "boys", "male")
_MULTIVITAMIN_SENIOR_KEYWORDS = ("50+", "50세이상", "실버", "silver", "시니어", "senior")
_MULTIVITAMIN_SEARCH_TERMS = ("멀티비타민", "종합비타민", "센트륨", "베로카")
_CHILD_SUPPLEMENT_SEARCH_TERMS = ("텐텐", "챔큐", "어린이 영양제")


def _item_text_for_match(item: dict) -> str:
    return _compact_name(f"{item.get('name') or ''} {item.get('tags') or ''} {item.get('description') or ''}").lower()


def _is_multivitamin_item(item: dict) -> bool:
    """멀티비타민·종합비타민·올인원 멀티팩·센트륨(Centrum)·컨디션멀티·베로카 등 종합비타민 상품인지."""
    if not isinstance(item, dict) or not item.get("name"):
        return False
    text = _item_text_for_match(item)
    return any(k.replace(" ", "").lower() in text for k in _MULTIVITAMIN_ITEM_KEYWORDS)


def _multivitamin_item_gender(item: dict) -> str:
    """상품명·태그·설명 기준 남성용/여성용/공용 구분."""
    text = _item_text_for_match(item)
    female = any(k.replace(" ", "").lower() in text for k in _MULTIVITAMIN_FEMALE_KEYWORDS)
    male_text = text
    for f in ("women's", "womens", "women", "woman", "female"):
        male_text = male_text.replace(f, " ")
    male = any(k.replace(" ", "").lower() in male_text for k in _MULTIVITAMIN_MALE_KEYWORDS)
    if female and not male:
        return "female"
    if male and not female:
        return "male"
    return "unisex"


def _is_senior_multivitamin_item(item: dict) -> bool:
    """50대 이상·시니어용(50+·Silver·50세이상 섭취) 멀티비타민인지."""
    text = _item_text_for_match(item)
    return any(k.replace(" ", "").lower() in text for k in _MULTIVITAMIN_SENIOR_KEYWORDS)


def _multivitamin_item_tier(item: dict, profile: dict | None = None) -> int:
    """나이·성별 프로필에 맞는 멀티비타민 순서(낮을수록 우선)."""
    senior = _is_senior_multivitamin_item(item)
    gender = _multivitamin_item_gender(item)
    if not profile:
        if senior:
            return 2
        return 0 if gender == "unisex" else 1
    if profile.get("is_child"):
        return 9
    p_gender = profile.get("gender")
    p_senior = bool(profile.get("is_senior"))
    if p_gender == "male" and gender == "female":
        return 50
    if p_gender == "female" and gender == "male":
        return 50
    if not p_senior and senior:
        return 40
    gender_match = p_gender in ("male", "female") and gender == p_gender
    if p_senior:
        if senior:
            return 0
        if gender_match:
            return 1
        return 2 if gender == "unisex" else 3
    if gender_match:
        return 0
    return 1


def _multivitamin_allowed_by_profile(item: dict, profile: dict | None) -> bool:
    if not profile:
        return True
    if profile.get("is_child"):
        return False
    gender = _multivitamin_item_gender(item)
    p_gender = profile.get("gender")
    if p_gender == "male" and gender == "female":
        return False
    if p_gender == "female" and gender == "male":
        return False
    if profile.get("has_age") and not profile.get("is_senior") and _is_senior_multivitamin_item(item):
        return False
    return True


def _is_child_supplement_item(item: dict) -> bool:
    """어린이 영양제(텐텐츄정·챔큐 비타시럽·어린이 멀티비타민·어린이 비타민 시럽 등) 상품인지."""
    if not isinstance(item, dict) or not item.get("name"):
        return False
    cat = _compact_name(item.get("category_name"))
    name = _compact_name(item.get("name"))
    if "어린이영양제" in cat:
        return True
    if "어린이일반의약품" in cat or "어린이제품" in cat:
        return "비타민" in name or "종합영양" in name or "영양제" in name
    return any(k in name for k in ("텐텐", "챔큐", "챔프비타", "비타시럽")) and (
        "어린이" in name or "키즈" in name or "비타시럽" in name or "텐텐" in name
    )


def _child_supplement_tier(item: dict) -> int:
    """어린이 영양제 정렬: 텐텐츄정 → 챔큐 비타시럽('챔프비타') → 기타 어린이영양제 → 어린이 비타민."""
    name = _compact_name(item.get("name"))
    cat = _compact_name(item.get("category_name"))
    if "텐텐" in name:
        return 0
    if any(k in name for k in ("챔큐", "챔프비타", "비타시럽")):
        return 1
    if "어린이영양제" in cat:
        return 2
    return 3


def _multivitamin_search(query: str, limit: int = 10) -> dict | None:
    """종합영양제·멀티비타민 검색어를 '건강기능식품/마시는수액'의 멀티비타민 상품으로 확장한다.
    검색어에 나이·성별(예: 50대 남성 멀티비타민)이 있으면 해당 프로필에 맞는 상품을 우선 정렬한다."""
    limit = max(1, min(int(limit or 10), 30))
    profile = ai_chat.extract_age_sex_profile(query)
    if profile and profile.get("is_child"):
        return _child_supplement_search(query, limit=limit)
    collected: dict[str, dict] = {}
    categories: list[dict] = []
    meta: dict = {}

    def add(it: dict) -> None:
        if not isinstance(it, dict) or not it.get("name"):
            return
        if not _is_multivitamin_item(it):
            return
        cat = _compact_name(it.get("category_name"))
        if cat and "건강기능식품" not in cat:
            return
        if not _multivitamin_allowed_by_profile(it, profile):
            return
        key = str(it.get("id") or "") or _compact_name(it.get("name"))
        if key and key not in collected:
            collected[key] = it

    res = client.get_category_items(HEALTH_SUPPLEMENT_CATEGORY_NAME)
    if not res.get("error"):
        meta = res
        cat = res.get("category") or {}
        categories.append({"id": cat.get("id") or "", "name": cat.get("name") or HEALTH_SUPPLEMENT_CATEGORY_NAME})
        for it in res.get("items") or []:
            add(it)
    for kw in _MULTIVITAMIN_SEARCH_TERMS:
        try:
            sr = client.search_products(kw, limit=limit)
        except DeliveryKError:
            continue
        if not meta:
            meta = sr
        for it in sr.get("items") or []:
            add(it)
    if not collected:
        return None
    ranked = _rank_items(list(collected.values()), lambda it: _multivitamin_item_tier(it, profile))
    first_cat = categories[0] if categories else {"id": "", "name": HEALTH_SUPPLEMENT_CATEGORY_NAME}
    label = ai_chat.format_age_sex_profile(profile)
    if profile and profile.get("is_senior"):
        keywords = ["Centrum Silver 50+", "50세이상 섭취", "포맨" if profile.get("gender") == "male" else "우먼"]
    elif profile and profile.get("gender") == "male":
        keywords = ["올인원 포맨", "남성", "Centrum 센트륨도"]
    elif profile and profile.get("gender") == "female":
        keywords = ["여성 멀티비타민", "올인원 우먼", "Centrum 센트륨도"]
    else:
        keywords = ["Centrum", "센트륨", "멀티비타민"]
    if label:
        note = (
            f"'{query}' 검색어에서 '{label}' 프로필을 확인해 '건강기능식품/마시는수액'의 멀티비타민·종합비타민 "
            "상품으로 추려 정렬했습니다. 남성용/여성용/50대 이상(50+·Silver·50세이상 섭취)/성인 공용을 구분해 "
            "프로필에 맞는 재고 있는(in_stock: true) 상품 1~3개만 추천하세요. 품절·판매중지 상품은 추천하지 마세요. "
            + _STATUS_NOTE
        )
    else:
        note = (
            "종합영양제·멀티비타민 검색어를 '건강기능식품/마시는수액'의 멀티비타민·종합비타민 상품으로 추려 "
            "정렬했습니다. 아직 나이·성별을 모르면 먼저 복용할 분의 나이와 성별(예: 30대 여성, 50대 남성)을 "
            "물어보고, 확인되면 남성용(포맨·남성)/여성용(우먼·여성 멀티비타민)/50대 이상(50+·Silver)/성인 공용을 "
            "구분해 재고 있는(in_stock: true) 상품 1~3개만 추천하세요. 품절·판매중지 상품은 추천하지 마세요. "
            + _STATUS_NOTE
        )
    return {
        "shop_id": meta.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "profile": label or None,
        "matched_category": first_cat,
        "matched_categories": categories,
        "priority_keywords": keywords,
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": meta.get("shop_open_now"),
        "shop_status_summary": meta.get("shop_status_summary"),
        "note": note,
        "items": ranked[:limit],
        "fetched_at": meta.get("fetched_at"),
        "from_cache": meta.get("from_cache"),
    }


def _child_supplement_search(query: str, limit: int = 10) -> dict | None:
    """어린이 영양제 검색어(어린이 영양제·아이 영양제·텐텐츄정·챔프비타 등)를
    '어린이영양제'·'어린이 일반의약품/어린이 제품'·'건강기능식품/마시는수액' 조회로 확장한다."""
    limit = max(1, min(int(limit or 10), 30))
    collected: dict[str, dict] = {}
    categories: list[dict] = []
    meta: dict = {}

    def add(it: dict) -> None:
        if not isinstance(it, dict) or not it.get("name"):
            return
        if not _is_child_supplement_item(it):
            return
        key = str(it.get("id") or "") or _compact_name(it.get("name"))
        if key and key not in collected:
            collected[key] = it

    for cat_name in (CHILD_SUPPLEMENT_CATEGORY_NAME, CHILD_OTC_CATEGORY_NAME, HEALTH_SUPPLEMENT_CATEGORY_NAME):
        res = client.get_category_items(cat_name)
        if res.get("error"):
            continue
        if not meta:
            meta = res
        cat = res.get("category") or {}
        categories.append({"id": cat.get("id") or "", "name": cat.get("name") or cat_name})
        for it in res.get("items") or []:
            add(it)
    for kw in _CHILD_SUPPLEMENT_SEARCH_TERMS:
        try:
            sr = client.search_products(kw, limit=limit)
        except DeliveryKError:
            continue
        if not meta:
            meta = sr
        for it in sr.get("items") or []:
            add(it)
    if not collected:
        return None
    ranked = _rank_items(list(collected.values()), _child_supplement_tier)
    first_cat = categories[0] if categories else {"id": "", "name": CHILD_SUPPLEMENT_CATEGORY_NAME}
    return {
        "shop_id": meta.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": first_cat,
        "matched_categories": categories,
        "priority_keywords": ["텐텐츄정", "챔큐 비타시럽"],
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": meta.get("shop_open_now"),
        "shop_status_summary": meta.get("shop_status_summary"),
        "note": (
            "어린이 영양제 검색어를 '어린이영양제'·'어린이 일반의약품/어린이 제품'·'건강기능식품/마시는수액' "
            "카테고리 조회로 확장했습니다. 재고 있는(in_stock: true) '텐텐츄정'과 '챔큐 비타시럽 어린이 종합영양 "
            "1박스 10포'(손님이 말하는 '챔프비타'의 배달K 실제 등록명)를 우선 추천하고, 판매중지·품절 상품은 "
            "추천하지 않습니다. 성인용 멀티비타민은 어린이에게 추천하지 마세요. "
            + _STATUS_NOTE
        ),
        "items": ranked[:limit],
        "fetched_at": meta.get("fetched_at"),
        "from_cache": meta.get("from_cache"),
    }


def _mosquito_item_tier(item: dict) -> int:
    """모기 기피제·벌레 물림 카테고리 정렬: 기피제 → 벌레 물림 제품 → 기타."""
    name = _compact_name(item.get("name"))
    if "기피" in name:
        return 0
    if any(k in name for k in ("버물리", "써버쿨", "물린", "벌레")):
        return 1
    return 2


def _mosquito_search(query: str, limit: int = 10) -> dict | None:
    """모기 기피제·모기약·벌레 물림 검색어를 '벌레물렸을때바르는약/모기기피제/개미약' 조회로 확장한다."""
    limit = max(1, min(int(limit or 10), 30))
    res = client.get_category_items(MOSQUITO_CATEGORY_NAME)
    if res.get("error"):
        return None
    ranked = _rank_items(list(res.get("items") or []), _mosquito_item_tier)
    cat = res.get("category") or {}
    return {
        "shop_id": res.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "matched_category": {"id": cat.get("id") or "", "name": cat.get("name") or MOSQUITO_CATEGORY_NAME},
        "priority_keywords": ["모기 기피제", "레모스", "소펠", "버물리"],
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": res.get("shop_open_now"),
        "shop_status_summary": res.get("shop_status_summary"),
        "note": (
            "모기 기피제·벌레 물림 검색어를 '벌레물렸을때바르는약/모기기피제/개미약' 카테고리 조회로 확장했습니다. "
            "재고 있는(in_stock: true) 일반제품(모기 기피제: 레모스·소펠, 벌레 물림: 버물리키드·둥근머리 버물리 "
            "에스겔·버물리에스액 등)만 추천하고, 조제약(증상별 조제약·어린이조제약)은 절대 추천하거나 언급하지 "
            "마세요. 품절·판매중지 상품은 추천하지 않습니다. "
            + _STATUS_NOTE
        ),
        "items": ranked[:limit],
        "fetched_at": res.get("fetched_at"),
        "from_cache": res.get("from_cache"),
    }


def _is_health_supplement_category(cat_name: Any) -> bool:
    compact = _compact_name(cat_name)
    return "건강기능식품" in compact or "마시는수액" in compact


def _is_child_supplement_category(cat_name: Any) -> bool:
    return "어린이영양제" in _compact_name(cat_name)


def _is_mosquito_category(cat_name: Any) -> bool:
    compact = _compact_name(cat_name)
    return "벌레물렸" in compact or "모기기피" in compact


def _health_supplement_item_tier(item: dict) -> int:
    """건강기능식품 카테고리 정렬: 멀티비타민·종합비타민 상품을 앞에."""
    return 0 if _is_multivitamin_item(item) else 1


def _ingredient_expanded_search(query: str, base: str, limit: int = 10) -> dict | None:
    """'철분제'→'철분'처럼 ~제·~약 성분·효능 명사 검색어를 기본 성분명으로도 함께 검색한다."""
    limit = max(1, min(int(limit or 10), 30))
    base_res = client.search_products(base, limit=limit)
    full_res = client.search_products(query, limit=limit)
    merged: list[dict] = []
    seen: set[str] = set()

    def add(item: dict) -> None:
        if not isinstance(item, dict) or not item.get("name"):
            return
        key = str(item.get("id") or "") or _compact_name(item.get("name"))
        if not key or key in seen:
            return
        name = _compact_name(item.get("name"))
        tags = _compact_name(item.get("tags"))
        if base not in name and base not in tags:
            return
        seen.add(key)
        merged.append(item)

    for item in base_res.get("items") or []:
        add(item)
    for item in full_res.get("items") or []:
        add(item)
    if not merged:
        return None
    # 재고 있는 상품을 먼저, 같은 재고 상태끼리는 성분 검색 결과 순서를 그대로 둔다.
    ranked = sorted(merged, key=lambda it: 0 if ai_chat._is_in_stock(it) else 1)
    return {
        "shop_id": full_res.get("shop_id"),
        "query": query,
        "expanded_from": query,
        "ingredient_query": base,
        "total_matches": len(ranked),
        "returned": len(ranked[:limit]),
        "currency": "VND",
        "shop_open_now": full_res.get("shop_open_now"),
        "shop_status_summary": full_res.get("shop_status_summary"),
        "note": (
            f"'{query}'에서 성분·효능·종류 명사를 나타내는 접미사('제'/'약')를 뗀 '{base}'로도 함께 검색했습니다. "
            "재고 있는(in_stock: true) 상품만 정확한 상품명 그대로 추천하세요. "
            + _STATUS_NOTE
        ),
        "items": ranked[:limit],
        "fetched_at": full_res.get("fetched_at"),
        "from_cache": full_res.get("from_cache"),
    }


def _expand_symptom_search(query: str, limit: int = 10) -> dict | None:
    """증상·성분명·영양제 검색어면 해당 카테고리/성분 조회로 확장한 결과를, 아니면 None을 돌려준다."""
    if ai_chat.is_mosquito_query(query):
        result = _mosquito_search(query, limit=limit)
        if result is not None:
            return result
    if ai_chat.is_dam_shoulder_symptom(query):
        result = _dam_shoulder_search(
            query, limit=limit, include_momsal_combo=ai_chat.is_momsal_only_symptom(query)
        )
        if result is not None:
            return result
    if ai_chat.is_child_supplement_request(query) or ai_chat.is_child_supplement_product_query(query):
        result = _child_supplement_search(query, limit=limit)
        if result is not None:
            return result
    if ai_chat.is_multivitamin_request(query):
        result = _multivitamin_search(query, limit=limit)
        if result is not None:
            return result
    if ai_chat.is_throat_search_term(query):
        return _throat_category_search(query, limit=limit)
    if ai_chat.is_momsal_only_symptom(query):
        return _pain_category_search(query, limit=limit, moms_only=True)
    if ai_chat.is_pain_fever_symptom(query):
        return _pain_category_search(
            query, limit=limit, moms_only=False, migraine=ai_chat.is_migraine_symptom(query)
        )
    if ai_chat.is_diarrhea_symptom(query):
        return _simple_category_search(
            query,
            ai_chat.DIARRHEA_CATEGORY_NAME,
            _diarrhea_item_tier,
            "설사 검색어를 배달K '설사 지사제/위경련 및 복통약' 카테고리 조회로 확장했습니다. "
            "재고 있는(in_stock: true) 지사제 일반의약품(스멕타·로페스탑·듀오레플러스·스타빅·정로환 등)이 앞에 "
            "오도록 정렬했으니, 재고 있는 약만 추천하세요. 설사가 포함된 증상의 조제약은 '증상별 조제약'에서 "
            "상품명에 '장염약'이 들어간 재고 있는 조제약을 우선 추천하세요.",
            limit=limit,
        )
    if ai_chat.is_stomach_symptom(query):
        return _simple_category_search(
            query,
            ai_chat.STOMACH_CATEGORY_NAME,
            _stomach_item_tier,
            "속쓰림·소화불량 검색어를 배달K '제산제/역류성식도염/소화제' 카테고리 조회로 확장했습니다. "
            "재고 있는(in_stock: true) 제산제·소화제가 앞에 오도록 정렬했으니, 재고 있는 약만 추천하세요.",
            limit=limit,
        )
    if ai_chat.is_anemia_related(query):
        result = _anemia_search(query, limit=limit)
        if result is not None:
            return result
    if ai_chat.is_liver_supplement_query(query):
        result = _liver_supplement_search(query, limit=limit)
        if result is not None:
            return result
    if ai_chat.is_hangover_query(query):
        result = _hangover_search(query, limit=limit)
        if result is not None:
            return result
    base = ai_chat.ingredient_base_query(query)
    if base:
        result = _ingredient_expanded_search(query, base, limit=limit)
        if result is not None:
            return result
    return None


# ---------------------------------------------------------------------------
# MCP 도구 (모두 읽기 전용)
# ---------------------------------------------------------------------------

@mcp.tool()
def get_shop_info() -> str:
    """우리약국(호치민) 매장의 실시간 상태·영업 정보를 조회합니다.

    반환 내용:
    - status: 지금 영업 중인지(is_open_now), 배달 가능 여부(is_delivery_now), 브레이크타임·휴무 여부,
      지금 주문을 받는지(is_accepting_orders), 상태 요약(summary), 공지(notice), 상태 갱신 시각
    - hours: 영업 시작/종료 시간(open/close), 브레이크타임, 배달 가능 시간, 정기휴무
    - delivery: 배달 여부, 배달 유형, 배달비 정책(호치민 전역 배달 가능 · 실제 도로거리 기준 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 ·
      그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동 상한 ·
      빈홈 그랜드파크(Vinhomes Grand Park) 정액 80,000동), 최소주문금액(배달 주문 100,000동 이상 · 포장·방문예약 주문은 최소주문금액 제한 없음), 배달 예상시간, 결제방법, 우리약국 자체 주문 정책(policy_note)
    - order_policy: 자체 주문 정책 원문 (호치민 전역 배달 / 도로거리 2.5km 이내 무료 / 지정 구역 500,000동 이상 무료 /
      그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 / 지정 무료구역 내 500,000동 미만 최대 100,000동 상한 /
      빈홈 그랜드파크 80,000동 / 최소주문 배달 주문 100,000동 이상·포장·방문예약 주문은 제한 없음 / 영업시간 08:00~22:00 / 결제·입금 계좌 / 배송중 주문취소 시 재주문 불가)
    - is_open / is_delivery_open: 우리약국 자체 기준(베트남 시간 월~토 08:00~21:40, 매주 일요일 정기휴무 · 2027년 1월 3일부터) 기준 지금 주문·배달 가능 여부
    - business_hours: {is_open, is_delivery_open, business_hours_label("08:00~22:00"), business_hours_full_label("영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무"), delivery_hours_label("08:00~21:40"), delivery_hours_full_label("월~토 08:00~21:40"), start, end, delivery_start, delivery_end, timezone, local_time, weekly_holiday, weekly_holiday_start_date}
    - shop: 상호·주소·전화번호·카카오톡 ID·평점
    - notices: 상태 공지, 주문 전 안내문(order_notice), 매장 소개

    배달K 공개 스토어프론트(shop 7537)를 최대 45초 캐시로 실시간 조회합니다. 읽기 전용입니다.
    """
    try:
        return _dumps(shop_policy.apply_shop_policy(client.get_shop_info()))
    except DeliveryKError as exc:
        return _error(f"배달K 매장 정보를 불러오지 못했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001 - 도구는 예외 대신 메시지를 돌려준다
        log.exception("get_shop_info 실패")
        return _error(f"매장 정보를 불러오는 중 오류가 발생했습니다: {exc}")


@mcp.tool()
def search_menu(query: str, limit: int = 10) -> str:
    """우리약국(호치민) 배달K 메뉴에서 상품명·태그 키워드로 실시간 검색합니다.

    목 통증·목감기·인후통('목통증', '목이 아파요', '인후통', '목감기', '코프', '화이투벤') 검색어는
    배달K '기침,가래 목 감기약'(목감기 코너) 카테고리 조회로 확장되어 재고 있는 코프 계열
    일반의약품(화이투벤 코프연질캡슐 등)이 우선 정렬됩니다.
    두통·몸살·열 검색어는 '진통해열/소염제'(진통소염제 코너) 조회로 확장되어 타이레놀 500mg·
    타이레놀 이알·탁센 이부프로펜·탁센 덱시가 우선 정렬되고, 단독 몸살('몸살만 있어요', '근육통만 있어요')은
    탁센 나프록센·몸살감기약 combo가 우선 정렬됩니다. 편두통('편두통', '편두통약')은 탁센 나프록센이
    타이레놀 500mg·타이레놀 이알과 함께 우선 정렬됩니다.
    어깨결림·담·근육통·결림('어깨결림', '어깨 뭉침', '근육통', '담', '담 걸렸어요', '목 담', '결림') 검색어는 '근육이완제/파스류' 카테고리
    조회로 확장되어 재고 있는 리렉스담정(진통+근육이완제)이 맨 앞에, 탁센 나프록센·파스류 종류가 그 뒤에 정렬됩니다.
    '설사해요'·'설사 증상만 있어요'·'설사약 추천해줘'·'지사제 종류 추천해줘' 같은 설사 단독 검색어는
    '설사 지사제/위경련 및 복통약' 조회로 확장되어 재고 있는 지사제 종류가 우선 정렬됩니다.
    '철분제'·'칼슘제'·'비타민제'·'유산균제'·'해열제'·'변비약'처럼 ~제·~약이 붙은 성분·효능 명사는
    접미사를 뗀 성분명('철분'·'칼슘'·'비타민'·'유산균'·'해열'·'변비')으로도 함께 검색합니다.
    빈혈 검색어는 철분제(바코민 헤비트 우선), 간영양제 검색어는 밀크씨슬·우루사·아티소,
    숙취해소제·숙취 검색어는 '숙취해소제/아티소' 카테고리(숙취해소제+아티소) 조회로 확장됩니다.
    종합영양제·종합비타민·멀티비타민 검색어는 '건강기능식품/마시는수액'의 멀티비타민 상품으로 추려 정렬하며,
    검색어에 나이·성별(예: 50대 남성 멀티비타민)이 있으면 남성용/여성용/50대 이상/성인 공용을 구분해 우선 정렬합니다.
    '어린이 영양제'·'아이 영양제'·'텐텐츄정'·'챔프비타'(배달K 등록명 '챔큐 비타시럽') 검색어는 '어린이영양제'·
    '어린이 일반의약품/어린이 제품'·'건강기능식품/마시는수액' 조회로 확장되어 텐텐츄정·챔큐 비타시럽을 우선 정렬합니다.
    '모기 기피제'·'모기약'·'벌레 물렸을 때'·'버물리' 검색어는 '벌레물렸을때바르는약/모기기피제/개미약' 카테고리 조회로
    확장됩니다(조제약 추천 금지).

    Args:
        query: 검색 키워드 (예: "타이레놀", "감기약", "비타민", "연고", "목통증", "두통"). 상품명과 태그에서 찾습니다.
        limit: 돌려줄 최대 상품 수 (기본 10, 최대 30).

    각 상품에 id, 상품명(name), 가격(price_vnd, price_text), 판매 상태(status: 판매중/품절/판매중지),
    재고 있음·판매중 여부(in_stock), 품절 여부(is_sold_out),
    지금 바로 주문 가능한지(orderable_now), 재고(stock, stock_tracked), 카테고리(category_name),
    옵션 요약(options_summary)과 옵션 상세(options), 상품 설명(description), 사진(image_url)이 포함됩니다.
    가격은 베트남 동(VND)입니다.
    """
    query = (query or "").strip()
    if not query:
        return _error("검색어(query)를 입력해 주세요. 예: 타이레놀")
    try:
        expanded = _expand_symptom_search(query, limit=limit)
        if expanded is not None:
            return _dumps(expanded)
        return _dumps(client.search_products(query, limit=limit))
    except DeliveryKError as exc:
        return _error(f"배달K 메뉴 검색에 실패했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("search_menu 실패")
        return _error(f"메뉴 검색 중 오류가 발생했습니다: {exc}")


@mcp.tool()
def list_categories() -> str:
    """우리약국(호치민) 배달K 메뉴의 전체 카테고리와 카테고리별 상품 수를 실시간으로 조회합니다.

    반환: category_count(카테고리 수), total_products(공개 상품 수 합), categories
    [{id, name(카테고리 이름), grid_name(짧은 표시명), description, products_count, on_sale, is_hidden}].
    카테고리 이름은 get_category_items(category_name) 에 그대로 넣어 쓸 수 있습니다.
    """
    try:
        return _dumps(client.get_categories())
    except DeliveryKError as exc:
        return _error(f"배달K 카테고리 목록을 불러오지 못했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("list_categories 실패")
        return _error(f"카테고리 목록을 불러오는 중 오류가 발생했습니다: {exc}")


@mcp.tool()
def get_category_items(category_name: str, on_sale_only: bool = False) -> str:
    """카테고리 하나에 속한 상품 전체를 실시간 가격·재고 상태와 함께 조회합니다.

    Args:
        category_name: 카테고리 이름(정확한 이름, 짧은 표시명, 일부 키워드 모두 가능).
            예: "진통해열/소염제", "기침,가래 목 감기약", "증상별 조제약", "어린이 일반의약품", "감기", "다이어트주사제"
        on_sale_only: true 이면 현재 판매중인 상품만 돌려줍니다 (기본 false: 판매중지·품절 포함).

    목감기 코너("기침,가래 목 감기약")는 재고 있는 코프 계열(화이투벤 코프연질캡슐 등)이,
    진통소염제 코너("진통해열/소염제")는 타이레놀 500mg·타이레놀 이알·탁센 이부프로펜·탁센 덱시가
    우선 정렬되고, priority_note 로 추천 기준을 함께 돌려줍니다.

    여러 카테고리가 일치하면 candidates 목록을, 없으면 available_categories(전체 이름)를 돌려줍니다.
    각 상품에는 id, 상품명, 가격(price_vnd), 판매 상태(status), 재고 있음·판매중 여부(in_stock), 품절 여부(is_sold_out), orderable_now, 재고(stock), 옵션 요약이 포함됩니다.
    """
    category_name = (category_name or "").strip()
    if not category_name:
        return _error("카테고리 이름(category_name)을 입력해 주세요. list_categories 로 목록을 먼저 확인할 수 있습니다.")
    try:
        result = client.get_category_items(category_name, on_sale_only=bool(on_sale_only))
        if result.get("error"):
            result["fetched_at"] = now_iso()
            return _dumps(result)
        category = result.get("category") or {}
        cat_name = category.get("name") or ""
        items = result.get("items")
        if isinstance(items, list):
            if ai_chat.is_throat_category_name(cat_name):
                result["items"] = _rank_items(items, lambda it: _throat_item_tier(it, ""))
                result["priority_keywords"] = ["코프", "화이투벤"]
                result["priority_note"] = _THROAT_DEFAULT_NOTE
            elif ai_chat.is_pain_category_name(cat_name):
                result["items"] = _rank_items(items, _pain_item_tier)
                result["priority_keywords"] = ["타이레놀 500mg", "타이레놀 이알", "탁센 이부프로펜", "탁센 덱시", "탁센 나프록센"]
                result["priority_note"] = (
                    "진통소염제 코너(진통해열/소염제)입니다. 성인 두통·몸살·열에는 재고 있는(in_stock: true) 타이레놀 500mg, "
                    "타이레놀 이알(8시간 이알), 탁센 이부프로펜, 탁센 덱시를 우선으로 추천하고, 단독 몸살과 편두통·편두통약에는 "
                    "탁센 나프록센을(단독 몸살은 몸살감기약 combo도) 함께 우선 추천하세요. 품절·판매중지 상품은 추천하지 않습니다."
                )
            elif _is_muscle_relaxant_category_name(cat_name):
                result["items"] = _rank_items(items, _dam_item_tier)
                result["priority_keywords"] = ["리렉스담정", "탁센 나프록센"]
                result["priority_note"] = (
                    "근육이완제/파스류 카테고리입니다. 어깨결림·어깨 뭉침·담 증상에는 재고 있는(in_stock: true) "
                    "리렉스담정(진통+근육이완제)을 최우선으로 추천하고, 재고 있는 파스류(케토톱·살롱파스·타이거 밤 파스 등)와 "
                    "탁센 나프록센을 1~2개 함께 추천하세요. 담·근육통 조제약(L4)은 '증상이 심한 경우' 버튼·조제약 요청 때만 안내하고, "
                    "품절·판매중지 상품은 추천하지 않습니다."
                )
            elif ai_chat.is_momsal_combo_category_name(cat_name):
                result["items"] = _rank_items(
                    items, lambda it: 0 if "몸살감기약" in _compact_name(it.get("name")) else 5
                )
                result["priority_keywords"] = ["몸살감기약 combo"]
                result["priority_note"] = (
                    "단독 몸살(열·두통 없이 몸살·몸살기운·근육통만) 손님에게는 이 카테고리의 재고 있는 '몸살감기약 combo'를 "
                    "탁센 나프록센과 함께 우선 추천하세요. 품절·판매중지 상품은 추천하지 않습니다."
                )
            elif _is_diarrhea_category_name(cat_name):
                result["items"] = _rank_items(items, _diarrhea_item_tier)
                result["priority_keywords"] = ["스멕타", "로페스탑", "듀오레플러스", "스타빅", "정로환"]
                result["priority_note"] = (
                    "설사 지사제 카테고리입니다. 설사 한 가지만 있을 때는 재고 있는(in_stock: true) 지사제 일반의약품"
                    "(스멕타·로페스탑·듀오레플러스·스타빅·정로환 F애프정) 종류를 2~3개 우선 추천하세요. 설사가 포함된 증상에서 조제약을 "
                    "요청하면 '증상별 조제약'에서 상품명에 '장염약'이 들어간 재고 있는 조제약을 우선 추천합니다."
                )
            elif _is_stomach_category_name(cat_name):
                result["items"] = _rank_items(items, _stomach_item_tier)
                result["priority_keywords"] = ["개비스콘", "알마겔", "겔포스", "역류", "제산제"]
                result["priority_note"] = (
                    "제산제/역류성식도염/소화제 카테고리입니다. 속쓰림·소화불량에는 재고 있는(in_stock: true) 제산제·"
                    "소화제를 우선 추천하고, 품절·판매중지 상품은 추천하지 않습니다."
                )
            elif _is_health_supplement_category(cat_name):
                result["items"] = _rank_items(items, _health_supplement_item_tier)
                result["priority_keywords"] = ["Centrum 센트륨도", "Centrum Silver 50+", "여성 멀티비타민", "올인원 포맨", "올인원 우먼"]
                result["priority_note"] = (
                    "건강기능식품/마시는수액 카테고리입니다. 종합영양제·멀티비타민 문의에는 먼저 복용할 분의 나이와 성별을 확인하세요. "
                    "남성용(상품명에 남성·Men·포맨, 예: 대상웰라이프 올인원 포맨 멀티팩)·여성용(여성·Women·우먼, 예: 여성 멀티비타민+프로바이오틱스, "
                    "대상웰라이프 올인원 우먼 멀티팩)·50대 이상(50+·Silver·50세이상 섭취, 예: Centrum Silver 50+   센트륨 50세이상 섭취  1박스 30정)·"
                    "성인 공용(Centrum 센트륨도, 올인원 이뮨비타 멀티팩, Vacomin ActiZ, 컨디션멀티)을 구분해 나이·성별에 맞는 재고 있는"
                    "(in_stock: true) 상품 1~3개만 추천하세요. 반대 성별·50세 미만에게 50+ 제품은 추천하지 마세요. 품절·판매중지 상품은 추천하지 않습니다."
                )
            elif _is_child_supplement_category(cat_name):
                result["items"] = _rank_items(items, _child_supplement_tier)
                result["priority_keywords"] = ["텐텐츄정", "챔큐 비타시럽"]
                result["priority_note"] = (
                    "어린이 영양제 카테고리입니다. 재고 있는(in_stock: true) '텐텐츄정'과 '챔큐 비타시럽 어린이 종합영양 1박스 10포'"
                    "(손님이 말하는 '챔프비타'의 배달K 실제 등록명)를 우선 추천하세요. 텐텐츄정이 판매중지·품절이면 그렇다고 안내하고 "
                    "재고 있는 챔큐 비타시럽을 추천하세요. 성인용 멀티비타민은 추천하지 마세요."
                )
            elif _is_mosquito_category(cat_name):
                result["items"] = _rank_items(items, _mosquito_item_tier)
                result["priority_keywords"] = ["모기 기피제", "레모스", "소펠", "버물리"]
                result["priority_note"] = (
                    "벌레물렸을때바르는약/모기기피제/개미약 카테고리입니다. 모기 기피제(레모스·소펠)와 벌레 물림 제품"
                    "(버물리키드·둥근머리 버물리 에스겔·버물리에스액 등)만 추천하고, 조제약(증상별 조제약·어린이조제약)은 절대 추천하거나 "
                    "언급하지 마세요. \"증상이 심한 경우\" 조제약 버튼도 안내하지 마세요."
                )
            elif "조제약" in cat_name and ("증상별" in cat_name or "어린이" in cat_name):
                result["priority_note"] = (
                    "조제약 카테고리입니다. 앞선 대화의 증상·연령에 맞는 재고 있는 조제약 1~3개만 추천하세요. "
                    "특히 설사가 포함된 증상이면 상품명에 '장염약'이 들어간 재고 있는 조제약을 최우선으로 추천합니다."
                )
        return _dumps(result)
    except DeliveryKError as exc:
        return _error(f"배달K 카테고리 상품을 불러오지 못했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("get_category_items 실패")
        return _error(f"카테고리 상품을 불러오는 중 오류가 발생했습니다: {exc}")


@mcp.tool()
def get_sold_out_items() -> str:
    """지금 품절이거나 판매중지된 상품 목록을 실시간으로 조회합니다.

    반환:
    - sold_out: 메뉴에 보이지만 재고가 0이라 주문할 수 없는 상품(품절)
    - paused: 매장이 주문 스위치를 꺼 둔 상품(판매중지)
    - 각 counts, scanned_products(스캔한 공개 상품 수), summary, shop_open_now

    배달K 공개 메뉴 전체를 페이지마다 나눠 조회해 모으므로(최대 45초 캐시) 첫 호출이 몇 초 걸릴 수 있습니다.
    숨김 상품은 배달K 공개 API에 나오지 않아 집계에서 빠집니다.
    """
    try:
        return _dumps(client.get_sold_out_items())
    except DeliveryKError as exc:
        return _error(f"배달K 품절·판매중지 목록을 불러오지 못했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("get_sold_out_items 실패")
        return _error(f"품절·판매중지 목록을 불러오는 중 오류가 발생했습니다: {exc}")


def get_product_detail(product_id: str = "") -> str:
    """채팅 상담용 상품 상세 도구 — 상품 id 의 실제 배달K 메뉴 설명(description)·옵션을 조회한다.

    get_category_items 결과에는 상품 설명(description)이 없으므로, 약을 추천하기 전에 이 도구로
    실제 메뉴 설명(효능·적응증·복용법·주의사항)을 확인해 손님 증상과 맞는 약인지 확인한다.
    (MCP 도구 목록이 아니라 /api/chat AI 상담 도구로만 등록된다 — check_delivery_fee 와 같다)
    """
    pid = str(product_id if isinstance(product_id, str) else (product_id or "")).strip()
    if not pid:
        return _error("상품 ID(product_id)를 입력해 주세요. search_menu·get_category_items 결과의 id 를 넣어 주세요.")
    try:
        item = client.get_product_detail(pid)
    except DeliveryKError as exc:
        return _error(f"배달K 상품 상세를 불러오지 못했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001 - 도구 오류는 메시지로 돌려준다
        log.exception("get_product_detail 실패")
        return _error(f"상품 상세를 불러오는 중 오류가 발생했습니다: {exc}")
    if not item:
        return _error(f"'{pid}' 상품을 찾지 못했습니다.")
    return _dumps({"product": item, "product_id": pid})


# ---------------------------------------------------------------------------
# 상태 확인용 HTTP 라우트
# ---------------------------------------------------------------------------

@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    """Render 헬스체크 · 배포 확인용."""
    return JSONResponse({
        "status": "ok",
        "service": "woori-pharmacy-deliveryk-mcp",
        "version": VERSION,
        "shop_id": client.shop_id,
        "mcp_endpoint": "/mcp",
        "auth": "bearer" if AUTH_TOKEN else "none",
        "cache_ttl_seconds": int(client.cache_ttl),
        "tools": TOOL_NAMES,
        "chat_endpoint": "/chat",
        "admin_endpoint": "/admin",
        "ai_chat": "configured" if chat_service.is_configured() else "missing_api_key",
        "goong_geocoding": "configured" if delivery_fee.goong_geocoding_configured() else "not_configured",
        "admin_password": "custom" if not admin_auth.using_default_password() else "default",
        "time": now_iso(),
    })


@mcp.custom_route("/", methods=["GET"])
async def index(request: Request) -> Response:
    # 브라우저로 들어오면 고객용 AI 주문 채팅(/chat)으로 보낸다.
    # API 클라이언트(*/* Accept)에는 기존처럼 JSON 안내를 돌려준다.
    if "text/html" in (request.headers.get("accept") or "").lower():
        return RedirectResponse(url="/chat", status_code=307)
    return JSONResponse({
        "service": "우리약국(호치민) 배달K 실시간 MCP 서버",
        "version": VERSION,
        "mcp_endpoint": "/mcp",
        "health_endpoint": "/health",
        "chat_endpoint": "/chat",
        "admin_endpoint": "/admin",
        "auth": "Authorization: Bearer <MCP_AUTH_TOKEN>" if AUTH_TOKEN else "none (로그인 없음)",
        "tools": TOOL_NAMES,
    })


# ---------------------------------------------------------------------------
# 우리약국 자체 웹 주문: AI 주문 상담(/chat) · 약사 주문판(/admin) · 주문 API
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"


def _env_int(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip() or default)
    except ValueError:
        return default


order_store = orders.OrderStore()
# 📅 임시 휴무일(shop_holidays 테이블) — shop_policy 가 현재 영업·주문 가능 여부에 바로 반영한다.
#    (lambda 로 두어 테스트에서 server.order_store 를 바꿔도 그대로 따라간다)
shop_policy.set_holidays_provider(lambda: order_store.list_shop_holidays())
# AI 답변 설정(사장님 추가 지침·첫 인사 공지) — 주문과 같은 SQLite 파일의 settings 테이블에 저장
ai_settings_store = ai_settings.AISettingsStore()
# 사장님이 지도에 지정한 무료배송 구역 — 같은 SQLite 파일의 settings 테이블(delivery_free_zones)에 JSON 으로 저장
delivery_zones_store = delivery_fee.DeliveryZonesStore()
chat_limiter = SlidingWindowLimiter(_env_int("CHAT_RATE_LIMIT", 30), 60.0)
order_limiter = SlidingWindowLimiter(_env_int("ORDER_RATE_LIMIT", 20), 60.0)
order_lookup_limiter = SlidingWindowLimiter(_env_int("ORDER_LOOKUP_RATE_LIMIT", 20), 60.0)
# 손님 /chat 세션·메시지 저장소 (AI 일시정지 · /admin [💬 손님 실시간 채팅]) — 주문과 같은 SQLite 파일
chat_session_store = chat_sessions.ChatSessionStore()


def _delivery_fee_calc_payload(
    lat: float,
    lng: float,
    subtotal: int,
    zones: Any,
    *,
    address: str = "",
    source: str = "coords",
    display_name: str = "",
) -> dict:
    """도로 주행거리로 배달비를 계산해 /api/delivery-fee · AI 도구 공통 응답(dict)을 만든다."""
    road = delivery_fee.get_road_distance_info(lat, lng)
    calc = delivery_fee.calculate_delivery_fee(
        lat, lng, subtotal, zones,
        distance_km=road["distance_km"],
        distance_source=road["source"],
        straight_distance_km=road["straight_distance_km"],
    )
    return {
        "ok": True,
        "estimated": True,
        "source": source,
        "subtotal_vnd": subtotal,
        "delivery_fee_vnd": calc["delivery_fee_vnd"],
        "fee_under_500k_vnd": calc["fee_under_500k_vnd"],
        "fee_over_500k_vnd": calc["fee_over_500k_vnd"],
        "summary_message": calc["summary_message"],
        "distance_km": calc["distance_km"],
        "straight_distance_km": calc["straight_distance_km"],
        "distance_source": calc["distance_source"],
        "in_free_radius": calc["in_free_radius"],
        "in_zone": calc["in_zone"],
        "zone_id": calc["zone_id"],
        "zone_name": calc["zone_name"],
        "zone_min_order_vnd": calc["zone_min_order_vnd"],
        "zone_free_applied": calc["zone_free_applied"],
        "vinhomes_grand_park_zone": calc["vinhomes_grand_park_zone"],
        "vinhomes_grand_park_fee_applied": calc["vinhomes_grand_park_fee_applied"],
        "vinhomes_grand_park_fee_vnd": calc["vinhomes_grand_park_fee_vnd"],
        "sunrise_complex_zone": calc["sunrise_complex_zone"],
        "sunrise_complex_fee_applied": calc["sunrise_complex_fee_applied"],
        "sunrise_complex_free_applied": calc["sunrise_complex_free_applied"],
        "sunrise_complex_fee_vnd": calc["sunrise_complex_fee_vnd"],
        "sunrise_complex_free_min_subtotal_vnd": calc["sunrise_complex_free_min_subtotal_vnd"],
        "sunrise_complex_text": calc["sunrise_complex_text"],
        "max_delivery_fee_vnd": calc["max_delivery_fee_vnd"],
        "max_fee_applied": calc["max_fee_applied"],
        "rule": calc["rule"],
        "reason": calc["reason"],
        "free_radius_km": calc["free_radius_km"],
        "zone_free_min_subtotal_vnd": calc["zone_free_min_subtotal_vnd"],
        "over_radius_km": calc["over_radius_km"],
        "steps": calc["steps"],
        "base_fee_vnd": calc["base_fee_vnd"],
        "over_radius_step_km": calc["step_km"],
        "over_radius_step_vnd": calc["step_vnd"],
        "policy_text": shop_policy.DELIVERY_FEE_TEXT,
        "address": address,
        "lat": round(lat, 6),
        "lng": round(lng, 6),
        "display_name": display_name,
    }


def check_delivery_fee(
    address: str = "",
    lat: float | None = None,
    lng: float | None = None,
    subtotal_vnd: int | None = None,
) -> str:
    """채팅 상담용 배달비 계산 도구 — 손님이 채팅에 직접 적은 주소/좌표로 배달료를 바로 계산한다.

    - 주소(address) 또는 좌표(lat, lng) 중 하나로 위치를 잡는다. 좌표가 있으면 좌표 우선.
    - 주소는 Nominatim 으로 지오코딩(호치민 바이어스, 타임아웃 4초), 실패 시 estimated:false 로 안내.
    - 거리는 OSRM 도로 주행거리(실패 시 직선거리*1.4 폴백), 배달비는 delivery_fee.calculate_delivery_fee 와 같은 규칙.
    - 응답에는 summary_message(주소 기준 배달료 안내), fee_under_500k_vnd, fee_over_500k_vnd,
      delivery_fee_vnd(현재 장바구니 합계 기준), distance_km, distance_source, in_zone, zone_free_applied,
      vinhomes_grand_park_zone, max_delivery_fee_vnd, max_fee_applied, reason 이 담긴다.
    """
    addr = (address or "").strip()[:300] if isinstance(address, str) else ""
    try:
        if subtotal_vnd is None or isinstance(subtotal_vnd, bool):
            subtotal = 0
        else:
            subtotal = max(0, min(200_000_000, int(subtotal_vnd)))
    except (TypeError, ValueError):
        subtotal = 0
    coords = delivery_fee.parse_coords(lat, lng)
    source = "coords"
    geocoded: dict | None = None
    if coords is None:
        source = "geocode"
        if len(addr) >= 3:
            geocoded = delivery_fee.geocode_address(addr)
            if geocoded:
                coords = delivery_fee.parse_coords(geocoded.get("lat"), geocoded.get("lng"))
    if coords is None:
        reason = "주소로 배달 위치를 찾지 못했어요. 채팅에 더 정확한 주소를 적거나 [📍 배달 주소 입력 / 지도에서 배달료 확인] 버튼에서 지도에 위치를 직접 찍어 주세요."
        return _dumps({
            "ok": True,
            "estimated": False,
            "source": "none",
            "subtotal_vnd": subtotal,
            "delivery_fee_vnd": 0,
            "fee_under_500k_vnd": 0,
            "fee_over_500k_vnd": 0,
            "summary_message": reason,
            "distance_km": None,
            "straight_distance_km": None,
            "distance_source": "none",
            "in_free_radius": False,
            "in_zone": False,
            "zone_free_applied": False,
            "vinhomes_grand_park_zone": False,
            "vinhomes_grand_park_fee_applied": False,
            "vinhomes_grand_park_fee_vnd": delivery_fee.VINHOMES_GRAND_PARK_FEE_VND,
            "sunrise_complex_zone": False,
            "sunrise_complex_fee_applied": False,
            "sunrise_complex_free_applied": False,
            "sunrise_complex_fee_vnd": delivery_fee.SUNRISE_COMPLEX_FEE_VND,
            "sunrise_complex_free_min_subtotal_vnd": delivery_fee.SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND,
            "sunrise_complex_text": delivery_fee.SUNRISE_COMPLEX_TEXT,
            "max_delivery_fee_vnd": delivery_fee.MAX_DELIVERY_FEE_VND,
            "max_fee_applied": False,
            "zone_name": "",
            "rule": "unknown",
            "reason": reason,
            "policy_text": shop_policy.DELIVERY_FEE_TEXT,
            "address": addr,
            "lat": None,
            "lng": None,
            "display_name": "",
        })
    try:
        zones = delivery_zones_store.get()
    except Exception:  # noqa: BLE001 - 구역을 못 읽어도 2.5km 규칙으로는 계산한다
        log.exception("배달 지정 구역을 읽지 못했습니다(기본 규칙으로 계산)")
        zones = []
    try:
        payload = _delivery_fee_calc_payload(
            coords[0], coords[1], subtotal, zones,
            address=addr, source=source, display_name=(geocoded or {}).get("display_name", ""),
        )
    except Exception as exc:  # noqa: BLE001 - 도구 오류는 모델에게 돌려준다
        log.exception("배달비 도구 계산 실패")
        return _error(f"배달비 계산 중 오류가 발생했습니다: {exc}")
    return _dumps(payload)


# Claude Tool Use 도구 → 이 파일의 배달K 실시간 조회 함수 그대로 연결
chat_service = PharmacyChat({
    "get_shop_info": get_shop_info,
    "search_menu": search_menu,
    "list_categories": list_categories,
    "get_category_items": get_category_items,
    "get_sold_out_items": get_sold_out_items,
    "check_delivery_fee": check_delivery_fee,
    "get_product_detail": get_product_detail,
})


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def _is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if proto:
        return proto == "https"
    return request.url.scheme == "https"


def _read_web(name: str) -> str:
    return (WEB_DIR / name).read_text(encoding="utf-8")


def _public_order(order: dict) -> dict:
    """고객 화면·API 용 주문 — 기사 전용 토큰(driver_token)은 절대 내보내지 않는다.

    완료·취소된 주문은 손님 화면에서 기사 위치 공유를 숨긴다.
    """
    public = dict(order)
    public.pop("driver_token", None)
    public.pop("arrival_chat_notice_sent", None)
    public.pop("thanks_notice_sent", None)
    public.pop("preparing_notice_sent", None)
    public.pop("delivering_notice_sent", None)
    public.pop("ready_for_pickup_notice_sent", None)
    # 📍 오도착('주문 장소가 아니에요') 뒤 재촬영·재도착 전까지는 손님 화면에 틀린 위치 사진을 다시 보여 주지 않는다
    #    (사진은 wrong 응답 때 DB에서 이미 삭제되고, 기사가 새 사진을 올려 다시 도착을 누르면 상태가 pending 으로 돌아와 새 사진만 보인다)
    if str(public.get("arrival_location_status") or "").strip() == orders.ARRIVAL_LOCATION_WRONG:
        public["driver_arrival_photos"] = []
        public["driver_arrival_photo_data_url"] = ""
        public["driver_arrival_photo_at"] = ""
    if public.get("status") in ("completed", "cancelled"):
        public["driver_lat"] = None
        public["driver_lng"] = None
        public["driver_updated_at"] = ""
    # 🕒 배달 도착 예정 시각(HH:MM) — 출발 시각(departed_at) + 도착 예정 시간(분), 호치민 현지시간
    public["eta_arrival_hhmm"] = orders.order_eta_arrival_hhmm(public)
    return public


def _lookup_summary(order: dict) -> dict:
    """📋 내 주문 찾기 응답용 최소 요약 — 전화번호가 정확히 일치한 주문의 진행 상태만 돌려준다.

    주소·사진·메모는 넣지 않고, 주문번호·진행 상태·품목 이름 개수·금액만 요약한다.
    """
    items = order.get("items") or []
    first_name = str(items[0].get("name") or "") if items else ""
    if len(items) > 1:
        items_text = f"{first_name} 외 {len(items) - 1}개"
    else:
        items_text = first_name
    return {
        "order_id": order.get("order_id", ""),
        "status": order.get("status", ""),
        "status_label": order.get("status_label", ""),
        "order_type": order.get("order_type", ""),
        "order_type_label": order.get("order_type_label", ""),
        "scheduled_for": order.get("scheduled_for", ""),
        "total_vnd": int(order.get("total_vnd") or 0),
        "item_count": len(items),
        "items_summary": items_text,
        "created_at": order.get("created_at", ""),
        "updated_at": order.get("updated_at", ""),
        "driver_arrived_at": order.get("driver_arrived_at", ""),
    }


def _admin_order(order: dict) -> dict:
    """약사 주문판용 주문 — 기사 위치 공유 링크 경로(driver_share_path)·차단 여부·이전 주문 수를 붙인다."""
    item = dict(order)
    token = str(item.get("driver_token") or "")
    order_id = str(item.get("order_id") or "")
    item["driver_share_path"] = f"/driver/{order_id}?token={token}" if token else ""
    # 🕒 배달 도착 예정 시각(HH:MM) — 출발 시각(departed_at) + 도착 예정 시간(분), 호치민 현지시간
    item["eta_arrival_hhmm"] = orders.order_eta_arrival_hhmm(item)
    try:
        item["customer_blocked"] = bool(order_store.is_customer_blocked(item.get("phone")))
    except Exception:  # noqa: BLE001 - 차단 조회를 못 해도 주문 목록은 내려준다
        item["customer_blocked"] = False
    # 🔁 재주문 손님 — 같은 이름+전화번호로 먼저 접수된 주문 수 (자기 자신 제외)
    if "previous_order_count" not in item:
        try:
            item["previous_order_count"] = int(order_store.previous_order_count(order_id))
        except Exception:  # noqa: BLE001 - 계산을 못 해도 주문 목록은 내려준다
            item["previous_order_count"] = 0
    return item


def _previous_order_summary(order: dict) -> dict:
    """🔁 재주문 손님 이전 주문내역 요약 — 시간·주문번호·상태·품목(수량·옵션)·결제수단·총액."""
    return {
        "order_id": order.get("order_id", ""),
        "created_at": order.get("created_at", ""),
        "status": order.get("status", ""),
        "status_label": order.get("status_label", ""),
        "order_type": order.get("order_type", ""),
        "order_type_label": order.get("order_type_label", ""),
        "fulfillment_type": order.get("order_type", ""),
        "fulfillment_type_label": order.get("order_type_label", ""),
        "scheduled_for": order.get("scheduled_for", ""),
        "items": order.get("items") or [],
        "subtotal": int(order.get("subtotal_vnd") or 0),
        "delivery_fee": int(order.get("delivery_fee_vnd") or 0),
        "total": int(order.get("total_vnd") or 0),
        "payment_method": order.get("payment_method", ""),
        "payment_label": order.get("payment_label", ""),
        "address": order.get("address", ""),
        "address_detail": order.get("address_detail", ""),
    }


def _driver_arrival_photos(order: dict) -> list:
    """주문에서 기사 도착 위치 사진 목록(최대 2장)을 꺼낸다 — 예전 단일 사진만 있는 주문도 1장 목록으로."""
    photos = order.get("driver_arrival_photos")
    out: list = []
    if isinstance(photos, list):
        for item in photos:
            text = str(item or "").strip()
            if text:
                out.append(text)
    if not out:
        single = str(order.get("driver_arrival_photo_data_url") or "").strip()
        if single:
            out.append(single)
    return out[: orders.MAX_DRIVER_ARRIVAL_PHOTOS]


def _driver_payment_method(order: dict) -> str:
    """기사님 화면용 결제수단 — 수금 여부만 구분한다.

    - 계좌이체(bank_transfer) → "bank_transfer" (기사가 돈을 받지 않는다)
    - 현금결제(cash) · 배달 시 결제(pay_on_delivery·COD) → "cash" (기사가 현금을 받는다)
    - 그 밖의 값·빈 값은 저장된 값을 그대로 돌려준다(기사 화면은 '확인 필요'로 표시).
    """
    raw = str(order.get("payment_method") or "").strip()
    if raw == "bank_transfer":
        return "bank_transfer"
    if raw in ("cash", "pay_on_delivery"):
        return "cash"
    return raw


def _driver_order(order: dict) -> dict:
    """기사님 모바일 화면용 주문 요약 — 주문번호·배달주소·목적지 좌표·연락처·상태·도착/사진·현재 공유 여부.

    💵 결제 정보 — 기사님이 '계좌이체(CK RỒI)'인지 '현금 결제(총금액 수금)'인지 바로 알 수 있게
    payment_method(정규화)와 총 결제 금액(total_vnd)·상품 합계·배달비를 함께 내려준다.
    total_vnd 는 사장님 주문판·손님 채팅의 '결제 예정' 금액과 같은 값(약 추가·금액 수정 반영).
    📝 note(고객 추가 요청 메모, 서버가 붙인 '[수령: ...]' 줄 제외)와 note_vi(베트남어 번역,
    메모가 없으면 "") — 맡겨주세요(leave_at_door) 기사 화면 배지에 베트남어로 보여준다.
    """
    customer_note = delivery_note_i18n.customer_request_note(order.get("note", ""))
    note_vi = delivery_note_i18n.translate_delivery_note_vi(customer_note) if customer_note else ""
    return {
        "order_id": order.get("order_id", ""),
        "customer_name": order.get("customer_name", ""),
        "phone": order.get("phone", ""),
        "address": order.get("address", ""),
        "address_detail": order.get("address_detail", ""),
        # 📦 수령 방식 — leave_at_door(맡겨주세요)면 기사 화면 버튼이 '📦 맡겼습니다 · Đã để hàng'로 바뀐다
        "handoff_type": order.get("handoff_type", ""),
        "handoff_type_label": order.get("handoff_type_label", ""),
        "room_number": order.get("room_number", ""),
        # 📝 고객 추가 요청 메모(베트남 배달기사용 베트남어 번역 포함) — 메모가 없으면 빈 문자열
        "note": customer_note,
        "note_vi": note_vi,
        "delivery_lat": order.get("delivery_lat"),
        "delivery_lng": order.get("delivery_lng"),
        "status": order.get("status", ""),
        "status_label": order.get("status_label", ""),
        "driver_lat": order.get("driver_lat"),
        "driver_lng": order.get("driver_lng"),
        "driver_updated_at": order.get("driver_updated_at", ""),
        "driver_arrived_at": order.get("driver_arrived_at", ""),
        "driver_arrival_photo_data_url": order.get("driver_arrival_photo_data_url", ""),
        "driver_arrival_photo_at": order.get("driver_arrival_photo_at", ""),
        # 📷 도착 위치 사진 목록 (최대 2장) — 첫 번째 사진은 driver_arrival_photo_data_url 에도 들어 있다
        "driver_arrival_photos": _driver_arrival_photos(order),
        # 📍 손님 도착 위치 확인 — '주문장소가 맞습니다'(confirmed) / '주문 장소가 아니에요'(wrong)
        "arrival_location_status": order.get("arrival_location_status", ""),
        "arrival_location_responded_at": order.get("arrival_location_responded_at", ""),
        # 🔁 도착 회차 — 기사 도착마다 +1 (오도착 뒤 재도착하면 2, 3…) · 기사 화면 재도착 대기 판단에 쓴다
        "arrival_round": int(order.get("arrival_round") or 0),
        # 💵 결제 — 계좌이체(bank_transfer)면 CK RỒI(수금 없음), 현금(cash)이면 total_vnd 수금
        "payment_method": _driver_payment_method(order),
        "payment_label": (
            order.get("payment_label")
            or orders.PAYMENT_METHODS.get(str(order.get("payment_method") or "").strip(), "")
        ),
        "subtotal_vnd": int(order.get("subtotal_vnd") or 0),
        "delivery_fee_vnd": int(order.get("delivery_fee_vnd") or 0),
        "total_vnd": int(order.get("total_vnd") or 0),
        "cancel_reason": order.get("cancel_reason", ""),
        "tracking_url": order.get("tracking_url", ""),
        "sharing": bool(order.get("driver_updated_at")),
        "shop": {
            "name": delivery_fee.SHOP_NAME,
            "address": delivery_fee.SHOP_ADDRESS,
            "lat": delivery_fee.SHOP_LAT,
            "lng": delivery_fee.SHOP_LNG,
        },
    }


def _admin_authed(request: Request) -> bool:
    return admin_auth.verify_session(request.cookies.get(admin_auth.COOKIE_NAME)) is not None


def _delivery_zones_payload() -> dict:
    """지정 구역 목록 + 지도에 표시할 우리약국 위치·배달비 정책."""
    meta = delivery_zones_store.meta()
    return {
        "ok": True,
        "zones": meta["zones"],
        "updated_at": meta["updated_at"],
        # 저장된 적이 없어 내장 기본 무료구역이 적용 중인지, 그리고 되돌릴 때 쓰는 기본 구역 원본
        "is_default": bool(meta.get("is_default")),
        "default_zones": delivery_fee.default_zones(),
        "shop": {
            "name": delivery_fee.SHOP_NAME,
            "address": delivery_fee.SHOP_ADDRESS,
            "lat": delivery_fee.SHOP_LAT,
            "lng": delivery_fee.SHOP_LNG,
        },
        "policy": {
            "free_radius_km": delivery_fee.FREE_RADIUS_KM,
            "zone_free_min_subtotal_vnd": delivery_fee.ZONE_FREE_MIN_SUBTOTAL_VND,
            "base_fee_vnd": delivery_fee.BASE_FEE_VND,
            "over_radius_step_km": delivery_fee.STEP_KM,
            "over_radius_step_vnd": delivery_fee.STEP_FEE_VND,
            "max_delivery_fee_vnd": delivery_fee.MAX_DELIVERY_FEE_VND,
            "vinhomes_grand_park_fee_vnd": delivery_fee.VINHOMES_GRAND_PARK_FEE_VND,
            "sunrise_complex_fee_vnd": delivery_fee.SUNRISE_COMPLEX_FEE_VND,
            "sunrise_complex_free_min_subtotal_vnd": delivery_fee.SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND,
            "sunrise_complex_text": delivery_fee.SUNRISE_COMPLEX_TEXT,
            "road_distance_factor": delivery_fee.ROAD_DISTANCE_FACTOR,
            "text": shop_policy.DELIVERY_FEE_TEXT,
        },
        "server_time": now_iso(),
    }


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"ok": False, "code": "unauthorized", "error": "관리자 로그인이 필요합니다."},
        status_code=401,
    )


# ---------------------------------------------------------------------------
# 📲 사장님 잠금화면 Web Push (VAPID) — 새 주문 · 새 손님 문의 · 10분 무응답 자동 취소
# ---------------------------------------------------------------------------

def _push_admin(title: str, body: str, *, url: str = "/admin", tag: str = "") -> dict:
    """저장된 사장님 기기 구독 전체에 Web Push 발송(백그라운드) — 키가 없으면 안전한 no-op.

    Render 로그에서 발송 누락 원인을 바로 볼 수 있도록 설정·구독 상태와 발송 결과를 남긴다
    (VAPID 비밀키·구독 endpoint 같은 민감 값은 기록하지 않는다).
    """
    try:
        summary = web_push.send_admin_push(order_store, title, body, url=url, tag=tag)
    except Exception as exc:  # noqa: BLE001 - 푸시 실패가 주문·채팅 흐름을 막지 않는다
        log.warning("사장님 Web Push 발송 실패(무시): %s | %s", title, body)
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}
    if not web_push.is_configured():
        log.warning("사장님 Web Push 발송 생략(not_configured: VAPID 키 미설정) — %s | %s", title, body)
    elif int(summary.get("subscriptions") or 0) <= 0:
        log.warning("사장님 Web Push 발송 생략(no_subscriptions: 등록된 사장님 기기 없음) — %s | %s", title, body)
    else:
        log.info(
            "사장님 Web Push 발송 시작: subscriptions=%s — %s | %s",
            summary.get("subscriptions"), title, body,
        )
    return summary


def _notify_admin_new_order(order: dict) -> None:
    """🆕 새 주문 접수 → 사장님 기기로 푸시.

    - 🚚 배달: "🆕 새 배달 주문" · "{order_id} · {name} · {total:,}동"
    - 🛍️ 포장·방문예약(pickup): "🛍️ 새 포장·방문예약 주문" · "{order_id} · {name} · {total:,}동 · 방문 {visit_time}"
    """
    order_id = str(order.get("order_id") or "")
    if not order_id:
        return
    name = str(order.get("customer_name") or "손님").strip() or "손님"
    try:
        total = int(order.get("total_vnd") or 0)
    except (TypeError, ValueError):
        total = 0
    is_pickup = str(order.get("order_type") or "").strip().lower() == orders.ORDER_TYPE_PICKUP
    body = f"{order_id} · {name} · {total:,}동"
    if is_pickup:
        title = "🛍️ 새 포장·방문예약 주문"
        visit_time = str(order.get("visit_time") or "").strip()
        if visit_time:
            body += f" · 방문 {visit_time}"
    else:
        title = "🆕 새 배달 주문"
    _push_admin(title, body, url="/admin", tag=f"order:{order_id}")


def _notify_admin_new_inquiry(session_id: str, text: Any, *, was_waiting: bool = False) -> None:
    """💬 손님 문의(새 문의·대기 중 후속 메시지 포함)를 사장님 기기로 푸시.

    같은 세션은 항상 같은 tag(inquiry:{session_id}) 로 보내 잠금화면 카드가 쌓이지 않고
    최신 메시지로 교체되며 다시 울린다(sw.js 의 renotify: true).
    was_waiting 인자는 예전 호환용 — 새 호출은 넘기지 않는다.
    """
    if was_waiting:
        return
    preview = str(text or "").strip().replace("\n", " ")[:60]
    _push_admin(
        "💬 새 손님 문의",
        preview or "새 손님이 상담을 요청했어요.",
        url="/admin",
        tag=f"inquiry:{session_id or ''}",
    )


def _notify_admin_arrival_auto_cancel(order: dict) -> None:
    """🚨 기사 도착 후 10분 무응답 자동 취소 → 사장님 기기로 푸시."""
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_admin(
        "🚨 10분 무응답 자동 취소",
        f"{order_id} 주문이 무응답으로 취소됐어요.",
        url="/admin",
        tag=f"auto-cancel:{order_id}",
    )


# ---------------------------------------------------------------------------
# 📲 손님 주문 진행 잠금화면 Web Push — 준비·배달 출발·기사 도착·5분/7분 경과·자동 취소·배달 완료
# ---------------------------------------------------------------------------

def _push_order(order_id: str, title: str, body: str, *, url: str = "/chat", tag: str = "") -> dict:
    """한 주문의 손님 기기 구독(order_push_subscriptions)에 Web Push 발송(백그라운드) — 키가 없으면 안전한 no-op."""
    try:
        return web_push.send_order_push(order_store, order_id, title, body, url=url, tag=tag)
    except Exception as exc:  # noqa: BLE001 - 푸시 실패가 주문·채팅 흐름을 막지 않는다
        log.warning("손님 Web Push 발송 실패(무시): %s", exc)
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}


def _order_push_tag(order_id: str, stage: str) -> str:
    return f"order:{order_id}:{stage}"


def _order_delivering_push_body(order: dict) -> str:
    """🛵 배달 출발 푸시 본문 — 주문번호 + 기사번호 + 도착예정 시간(있으면)"""
    order_id = str((order or {}).get("order_id") or "")
    plate = str((order or {}).get("driver_plate") or "").strip()
    try:
        eta_num = int((order or {}).get("eta_minutes"))
    except (TypeError, ValueError):
        eta_num = 0
    parts = [f"기사번호 {plate}" if plate else "기사번호 확인 중"]
    if eta_num > 0:
        hhmm = orders.eta_arrival_hhmm(eta_num, (order or {}).get("departed_at"))
        parts.append(f"도착예정 약 {eta_num}분" + (f" ({hhmm} 도착 예정)" if hhmm else ""))
    else:
        parts.append("도착예정 시간은 채팅에서 확인")
    return f"{order_id} · " + " · ".join(parts)


def _notify_order_preparing(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "📦 준비중입니다",
        f"{order_id} 약을 준비하고 있어요.",
        url="/chat",
        tag=_order_push_tag(order_id, "preparing"),
    )


def _notify_order_delivering(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "🛵 배달이 출발했습니다!",
        _order_delivering_push_body(order),
        url="/chat",
        tag=_order_push_tag(order_id, "delivering"),
    )


def _notify_order_arrived(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    # 📦 맡겨주세요(leave_at_door) — 도착 확인을 요구하지 않고 '맡겼습니다 빠른 픽업 부탁드립니다' 안내로 맞춘다
    if orders.is_leave_at_door_handoff(order):
        body = f"{order_id} {orders.LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE}"
    else:
        body = f"{order_id} 확인 후 받아 주세요."
    _push_order(
        order_id,
        "🛵 배달기사가 도착했습니다!",
        body,
        url="/chat",
        tag=_order_push_tag(order_id, "arrived"),
    )


def _notify_order_arrival_5m(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "🔔 배달기사 도착 후 5분 경과",
        "10분 이상 지연 시 배달주문 취소됩니다.",
        url="/chat",
        tag=_order_push_tag(order_id, "5m"),
    )


def _notify_order_arrival_7m(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "🔔 배달기사 도착 후 7분 경과",
        "10분째 무응답 시 배달주문이 취소됩니다.",
        url="/chat",
        tag=_order_push_tag(order_id, "7m"),
    )


def _notify_order_arrival_auto_cancel(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "🚨 10분째 무응답 자동 취소",
        "재주문 시 배달료 추가 청구됩니다.",
        url="/chat",
        tag=_order_push_tag(order_id, "10m"),
    )


def _notify_order_completed(order: dict) -> None:
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "🎉 배달이 완료되었습니다!",
        "우리약국을 이용해주셔서 감사합니다.",
        url="/chat",
        tag=_order_push_tag(order_id, "completed"),
    )


def _notify_order_tracking_url(order: dict) -> None:
    """🔗 그랩 추적 링크가 새로 공유되면 손님 기기로 잠금화면 Web Push(짧게) — 키가 없으면 no-op."""
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        orders.TRACKING_URL_CHAT_MESSAGE_PREFIX,
        f"{order_id} · 눌러서 실시간 배달 위치를 확인하세요.",
        url="/chat",
        tag=_order_push_tag(order_id, "tracking"),
    )


def _notify_order_ready_for_pickup(order: dict) -> None:
    """📦 포장·방문예약 주문이 '포장 완료'(ready_for_pickup)로 바뀌면 손님 기기로 잠금화면 Web Push."""
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    _push_order(
        order_id,
        "📦 포장이 완료되었습니다!",
        f"{order_id} 우리약국(호치민)에서 픽업해 주세요.",
        url="/chat",
        tag=_order_push_tag(order_id, "ready_for_pickup"),
    )


def _notify_order_staff_reply(order: dict, reply_text: Any) -> None:
    """💬 약국 직원이 손님 채팅에 답장하면 그 주문의 손님 기기로 잠금화면 Web Push(본문 미리보기 ≤80자)."""
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return
    preview = " ".join(str(reply_text or "").split())[:80]
    _push_order(
        order_id,
        "💬 약국 직원의 답변이 도착했습니다.",
        preview or "채팅에서 답변을 확인해 주세요.",
        url="/chat",
        tag=f"order-reply-{order_id}",
    )


async def _send_driver_arrived_notice(order: dict) -> bool:
    """기사 도착 알림('배달기사가 도착했습니다. (도착 HH:MM)')을 주문의 손님 채팅 세션에 딱 1회 저장한다.

    도착 시각은 driver_arrived_at(호치민 시간 HH:MM)을 붙이고, 없으면 현재 호치민 시각을 쓴다.
    기사 도착(/api/driver/{id}/arrive) · 사장님 배달 도착(mark-arrived) · 도착 알림(ping-arrival) ·
    기사 도착 위치 사진(/api/driver/{id}/photo) 어느 경로로 먼저 들어와도
    orders.arrival_chat_notice_sent 플래그로 원자적으로 1회만 기록한다.
    📦 맡겨주세요(leave_at_door) 주문은 도착 확인 팝업·2버튼 없이 '맡겼습니다 빠른 픽업 부탁드립니다'만 저장한다.
    """
    session_id = str(order.get("session_id") or "")
    order_id = str(order.get("order_id") or "")
    if not session_id or not order_id:
        return False
    try:
        first = await run_in_threadpool(order_store.mark_arrival_chat_notice_sent, order_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("기사 도착 채팅 알림 발송 표시 실패(무시): %s", exc)
        return False
    if not first:
        return False
    try:
        await run_in_threadpool(
            chat_session_store.append_message,
            session_id,
            "assistant",
            orders.driver_arrived_chat_message(
                order.get("driver_arrived_at"),
                handoff_type=order.get("handoff_type"),
                arrival_round=order.get("arrival_round"),
            ),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 채팅 알림 저장 실패로 도착 기록을 막지 않는다
        log.warning("기사 도착 채팅 알림 저장 실패(무시): %s", exc)
        try:
            await run_in_threadpool(order_store.reset_arrival_chat_notice_sent, order_id)
        except Exception:  # noqa: BLE001
            pass
        return False


async def _send_arrival_location_chat_notice(order: dict, choice: str) -> bool:
    """📍 도착 위치 확인 선택(confirmed/wrong)을 손님 채팅 세션에 안내 말풍선 1개로 남긴다."""
    session_id = str(order.get("session_id") or "")
    if not session_id:
        return False
    try:
        await run_in_threadpool(
            chat_session_store.append_message,
            session_id,
            "assistant",
            orders.arrival_location_chat_message(choice),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 채팅 안내 저장 실패로 도착 확인 응답을 막지 않는다
        log.warning("도착 위치 확인 안내 채팅 저장 실패(무시): %s", exc)
        return False


async def _send_order_completion_thanks(order: dict) -> bool:
    """배달 완료 감사 문구('우리약국을 이용해주셔서 감사합니다')를 손님 채팅 세션에 1회만 저장한다.

    orders.thanks_notice_sent 플래그로 원자적으로 1회만 발송한다 (기사 완료·관리자 완료 어느 쪽이든 중복 없음).
    """
    session_id = str(order.get("session_id") or "")
    order_id = str(order.get("order_id") or "")
    if not session_id or not order_id:
        return False
    try:
        first = await run_in_threadpool(order_store.mark_thanks_notice_sent, order_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("완료 감사 문구 발송 표시 실패(무시): %s", exc)
        return False
    if not first:
        return False
    try:
        await run_in_threadpool(
            chat_session_store.append_message, session_id, "assistant", orders.COMPLETION_THANKS_CHAT_MESSAGE
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 저장 실패 시 표시를 되돌려 다음에 다시 보낼 수 있게 한다
        log.warning("완료 감사 문구 채팅 저장 실패(무시): %s", exc)
        try:
            await run_in_threadpool(order_store.reset_thanks_notice_sent, order_id)
        except Exception:  # noqa: BLE001
            pass
        return False


async def _send_preparing_notice(order: dict) -> bool:
    """'준비 중'(preparing) 전환 안내를 손님 채팅 세션에 1회만 저장한다.

    계좌이체(bank_transfer) 주문이면 "계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요." 줄을 함께,
    현금결제 등은 "📦 준비중입니다."만 보낸다. orders.preparing_notice_sent 플래그로 원자적으로 1회만 발송한다.
    """
    session_id = str(order.get("session_id") or "")
    order_id = str(order.get("order_id") or "")
    if not session_id or not order_id:
        return False
    try:
        first = await run_in_threadpool(order_store.mark_preparing_notice_sent, order_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("준비 중 안내 발송 표시 실패(무시): %s", exc)
        return False
    if not first:
        return False
    try:
        await run_in_threadpool(
            chat_session_store.append_message,
            session_id,
            "assistant",
            orders.preparing_chat_notice(order.get("payment_method")),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 저장 실패 시 표시를 되돌려 다음에 다시 보낼 수 있게 한다
        log.warning("준비 중 안내 채팅 저장 실패(무시): %s", exc)
        try:
            await run_in_threadpool(order_store.reset_preparing_notice_sent, order_id)
        except Exception:  # noqa: BLE001
            pass
        return False


async def _send_delivering_notice(order: dict) -> bool:
    """'배달 출발'(delivering) 전환 안내를 손님 채팅 세션에 1회만 저장한다.

    도착 예정 시간(eta_minutes)이 있으면 "도착 예정 시간: 약 N분 (HH:MM 도착 예정)" 줄을 넣고,
    없으면(측정 실패·레거시) 그 줄 없이 출발 + 교통·날씨 지연 안내만 보낸다.
    도착 시각은 출발 시각(departed_at) 기준 호치민 현지시간으로 계산한다.
    delivering_notice_sent 플래그로 원자적으로 1회만 발송한다.
    """
    session_id = str(order.get("session_id") or "")
    order_id = str(order.get("order_id") or "")
    if not session_id or not order_id:
        return False
    try:
        first = await run_in_threadpool(order_store.mark_delivering_notice_sent, order_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("배달 출발 안내 발송 표시 실패(무시): %s", exc)
        return False
    if not first:
        return False
    try:
        await run_in_threadpool(
            chat_session_store.append_message,
            session_id,
            "assistant",
            orders.delivering_chat_notice(
                order.get("eta_minutes"), order.get("driver_plate"), order.get("departed_at")
            ),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 저장 실패 시 표시를 되돌려 다음에 다시 보낼 수 있게 한다
        log.warning("배달 출발 안내 채팅 저장 실패(무시): %s", exc)
        try:
            await run_in_threadpool(order_store.reset_delivering_notice_sent, order_id)
        except Exception:  # noqa: BLE001
            pass
        return False


async def _send_ready_for_pickup_notice(order: dict) -> bool:
    """'포장 완료'(ready_for_pickup) 전환 안내를 손님 채팅 세션에 1회만 저장한다.

    "📦 포장이 완료되었습니다!\n우리약국(호치민)에서 픽업해 주세요." 를 보내고,
    방문 예정 시간(visit_time)이 있으면 "방문 예정: {visit_time}" 줄을 붙인다.
    ready_for_pickup_notice_sent 플래그로 원자적으로 1회만 발송한다.
    """
    session_id = str(order.get("session_id") or "")
    order_id = str(order.get("order_id") or "")
    if not session_id or not order_id:
        return False
    try:
        first = await run_in_threadpool(order_store.mark_ready_for_pickup_notice_sent, order_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("포장 완료 안내 발송 표시 실패(무시): %s", exc)
        return False
    if not first:
        return False
    try:
        await run_in_threadpool(
            chat_session_store.append_message,
            session_id,
            "assistant",
            orders.ready_for_pickup_chat_notice(order.get("visit_time")),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 저장 실패 시 표시를 되돌려 다음에 다시 보낼 수 있게 한다
        log.warning("포장 완료 안내 채팅 저장 실패(무시): %s", exc)
        try:
            await run_in_threadpool(order_store.reset_ready_for_pickup_notice_sent, order_id)
        except Exception:  # noqa: BLE001
            pass
        return False


async def _send_driver_plate_notice(order: dict, driver_plate: str) -> bool:
    """🛵 기사 오토바이 번호 설정·변경 안내('🛵 기사오토바이 번호 …입니다.')를 손님 채팅 세션에 1회 저장한다."""
    session_id = str(order.get("session_id") or "")
    text = orders.driver_plate_chat_notice(driver_plate)
    if not session_id or not text:
        return False
    try:
        await run_in_threadpool(chat_session_store.append_message, session_id, "assistant", text)
        return True
    except Exception as exc:  # noqa: BLE001 - 채팅 안내 저장 실패로 번호 저장을 막지 않는다
        log.warning("기사 오토바이 번호 채팅 안내 저장 실패(무시): %s", exc)
        return False


async def _send_tracking_url_chat_notice(order: dict) -> bool:
    """🔗 그랩 추적 링크를 손님 채팅 세션에 안내 말풍선으로 1회 저장한다.

    서버가 바뀐 링크를 저장할 때만(같은 링크 재저장·삭제는 제외) 호출한다.
    말풍선 안 URL 은 /chat 이 자동으로 새 탭에서 열리는 링크로 바꿔 보여 준다.
    """
    session_id = str(order.get("session_id") or "")
    text = orders.tracking_url_chat_message(order.get("tracking_url"))
    if not session_id or not text:
        return False
    try:
        await run_in_threadpool(chat_session_store.append_message, session_id, "assistant", text)
        return True
    except Exception as exc:  # noqa: BLE001 - 채팅 안내 저장 실패로 링크 저장을 막지 않는다
        log.warning("그랩 추적 링크 채팅 안내 저장 실패(무시): %s", exc)
        return False


async def _send_arrival_escalation_notices(order_id: str) -> dict | None:
    """기사 도착 후 무응답 3단계 자동 처리 — 5분(알림음+안내+푸시) · 7분(알림음+안내+푸시) · 10분(취소 예고 안내+푸시).

    orders.claim_arrival_escalation 으로 도래한 단계를 원자적으로 1회만 선점한 뒤
    손님 채팅 세션에 assistant 메시지(5분·7분·10분)를 저장하고, 5분·7분 단계는
    manual_arrival_ping_count 증가(알림음 트리거)와 함께 손님 기기 Web Push 를 보낸다.
    한 번의 폴링에서 5분·7분이 함께 도래하면 두 단계의 안내 말풍선·푸시를 각각 1회씩 보낸다.
    """
    try:
        claimed = await run_in_threadpool(order_store.claim_arrival_escalation, order_id)
    except Exception as exc:  # noqa: BLE001 - 자동 안내 실패로 폴링 응답을 막지 않는다
        log.warning("도착 후 무응답 자동 처리 실패(무시): %s", exc)
        return None
    if not claimed:
        return None
    order = claimed["order"]
    session_id = str(order.get("session_id") or "")
    for stage in claimed["stages"]:
        message = str(stage.get("message") or "")
        if not message or not session_id:
            continue
        # 🚨 10분 무응답 자동 취소 안내 말풍선에는 [약국직원연결] 버튼만 붙인다 — /chat 에서 전체메뉴보기·예약주문을
        #    잠그고 손님은 이 버튼(또는 채팅 입력)으로만 약국 직원과 이야기할 수 있다.
        append_kwargs: dict[str, Any] = {}
        if stage.get("stage") == "10m":
            append_kwargs["action_buttons"] = [dict(btn) for btn in ai_chat.CONNECT_STAFF_ACTION_BUTTONS]
        try:
            await run_in_threadpool(
                chat_session_store.append_message, session_id, "assistant", message, **append_kwargs
            )
        except Exception as exc:  # noqa: BLE001 - 저장 실패 시 해당 단계 플래그를 되돌려 다음 폴링에 다시 시도
            log.warning("도착 후 %s 무응답 안내 채팅 저장 실패(무시): %s", stage.get("stage"), exc)
            try:
                await run_in_threadpool(order_store.reset_arrival_escalation, order_id, stage.get("stage"))
            except Exception:  # noqa: BLE001
                pass
            return None
    # 🔔 5분·7분 무응답 → 손님 기기로 잠금화면 푸시
    for stage in claimed["stages"]:
        if stage.get("stage") == "5m":
            _notify_order_arrival_5m(order)
        elif stage.get("stage") == "7m":
            _notify_order_arrival_7m(order)
    # 🚨 10분 무응답 자동 취소 → 사장님·손님 기기로 잠금화면 푸시
    if claimed.get("auto_cancelled"):
        _notify_admin_arrival_auto_cancel(order)
        _notify_order_arrival_auto_cancel(order)
    return claimed


async def _process_arrival_escalations(order_id: str | None = None) -> None:
    """폴링 요청 시점마다 기사 도착 후 무응답 주문의 자동 알림음·안내를 1회씩 처리한다.

    Render 단일 워커 + claim_arrival_escalation 의 원자적 UPDATE 로 중복 발송이 없다.
    """
    try:
        if order_id:
            ids = [str(order_id)]
        else:
            ids = await run_in_threadpool(order_store.pending_arrival_escalation_order_ids)
        for oid in ids:
            await _send_arrival_escalation_notices(oid)
    except Exception as exc:  # noqa: BLE001
        log.warning("도착 후 무응답 자동 처리 목록 조회 실패(무시): %s", exc)


def _blocked_customer_response() -> JSONResponse:
    """주문 차단 손님의 재주문 거부 응답 — 403 customer_blocked."""
    return JSONResponse(
        {
            "ok": False,
            "code": "customer_blocked",
            "error": orders.BLOCKED_CUSTOMER_MESSAGE,
            "message": orders.BLOCKED_CUSTOMER_MESSAGE,
        },
        status_code=403,
    )


@mcp.custom_route("/chat", methods=["GET"])
async def chat_page(request: Request) -> Response:
    """고객용 AI 주문 상담 페이지."""
    return HTMLResponse(
        _read_web("chat.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
    )


@mcp.custom_route("/admin", methods=["GET"])
async def admin_page(request: Request) -> Response:
    """약사용 주문판 페이지 (로그인은 /api/admin/login)."""
    return HTMLResponse(
        _read_web("admin.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
    )


@mcp.custom_route("/shinhan-qr.jpg", methods=["GET"])
async def shinhan_qr_image(request: Request) -> Response:
    """계좌이체 안내에 쓰는 신한베트남은행 VietQR 이미지 (web/shinhan-qr.jpg)."""
    path = WEB_DIR / "shinhan-qr.jpg"
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "QR 이미지를 찾을 수 없습니다."}, status_code=404)
    return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


# 🏥 빠른질문 '병원 안내' — 7군 병원 안내 사진(web/images/*.jpg). 허용 목록에 있는 파일만 제공한다.
HOSPITAL_GUIDE_IMAGES = (
    "samsung-sky-clinic.jpg",   # 삼성하늘병원 푸미흥점 (진료시간·진료과목)
    "samsung-sky-midtown-clinic.jpg", # 삼성하늘병원 미드타운점 (과별 진료시간)
    "seoul-barun-clinic.jpg",   # 서울 바른 병원 (소아청소년과 등·연락처)
    "cham-sarang-clinic.jpg",   # 참사랑병원 (진료과목·진료시간·연락처)
    "lian-oriental-clinic.jpg", # 7군 이안한방병원 (정기휴진 수요일 변경·진료시간·연락처)
    "on-you-clinic.jpg",        # 7군 온유클리닉 (진료일·휴진일·응급진료 연락처)
    "ace-dermatology-clinic.jpg", # 7군 에이스피부과 (최창민 원장·진료내용·주소)
    "samsung-sky-thaodien-clinic.jpg", # 2군 삼성하늘병원 타오디엔점 (과별 진료시간)
    "kim-eye-dasom-clinic.jpg", # 2군 김안과다솜병원 (진료과목·진료시간·연락처)
)


@mcp.custom_route("/images/{filename}", methods=["GET"])
async def hospital_guide_image(request: Request) -> Response:
    """🏥 병원 안내 사진 (web/images/*.jpg — HOSPITAL_GUIDE_IMAGES 허용 목록) — 빠른질문 '병원 안내' 사진 모달용."""
    filename = str(request.path_params.get("filename", ""))
    if filename not in HOSPITAL_GUIDE_IMAGES:
        return JSONResponse({"ok": False, "code": "not_found", "error": "이미지를 찾을 수 없습니다."}, status_code=404)
    path = WEB_DIR / "images" / filename
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "이미지를 찾을 수 없습니다."}, status_code=404)
    return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@mcp.custom_route("/manifest.json", methods=["GET"])
async def manifest_json(request: Request) -> Response:
    """표준 웹 앱 매니페스트 (web/manifest.json) — /chat 홈 화면 추가·앱 이름·테마색."""
    path = WEB_DIR / "manifest.json"
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "매니페스트를 찾을 수 없습니다."}, status_code=404)
    return Response(
        path.read_text(encoding="utf-8"),
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@mcp.custom_route("/sw.js", methods=["GET"])
async def service_worker(request: Request) -> Response:
    """경량 Service Worker (web/sw.js) — 도착 알림 표시(showNotification)·알림 클릭 시 주문창 열기."""
    path = WEB_DIR / "sw.js"
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "서비스 워커를 찾을 수 없습니다."}, status_code=404)
    return Response(
        path.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@mcp.custom_route("/icon.svg", methods=["GET"])
async def app_icon(request: Request) -> Response:
    """우리약국 앱 아이콘 (web/icon.svg) — 매니페스트·알림 아이콘."""
    path = WEB_DIR / "icon.svg"
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "아이콘을 찾을 수 없습니다."}, status_code=404)
    return Response(path.read_bytes(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@mcp.custom_route("/icon-192.png", methods=["GET"])
@mcp.custom_route("/icon-512.png", methods=["GET"])
@mcp.custom_route("/icon-maskable-512.png", methods=["GET"])
@mcp.custom_route("/apple-touch-icon.png", methods=["GET"])
async def app_icon_png(request: Request) -> Response:
    """우리약국 앱 아이콘 PNG (web/icon-192.png · icon-512.png · icon-maskable-512.png · apple-touch-icon.png) — 매니페스트·홈 화면 아이콘."""
    req_path = str(request.url.path)
    if req_path.endswith("apple-touch-icon.png"):
        name = "apple-touch-icon.png"
    elif req_path.endswith("512.png"):
        name = "icon-maskable-512.png" if "maskable" in req_path else "icon-512.png"
    else:
        name = "icon-192.png"
    path = WEB_DIR / name
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "아이콘을 찾을 수 없습니다."}, status_code=404)
    return Response(path.read_bytes(), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@mcp.custom_route("/api/status", methods=["GET"])
async def api_status(request: Request) -> Response:
    """웹 화면이 AI 상담 설정 여부 등을 확인한다."""
    try:
        ai_auto_reply_enabled = bool(
            ai_settings_store.get().get("ai_auto_reply_enabled", ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED)
        )
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 기본값(OFF)으로 응답한다
        ai_auto_reply_enabled = ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED
    hours_status = shop_policy.business_hours_status()
    return JSONResponse({
        "ok": True,
        "service": "woori-pharmacy-web-order",
        "version": VERSION,
        "shop_id": client.shop_id,
        "ai_configured": chat_service.is_configured(),
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "chat_model": chat_service.model,
        "chat_endpoint": "/chat",
        "admin_endpoint": "/admin",
        "is_open": is_shop_open(),
        "is_delivery_open": is_delivery_open(),
        "is_custom_holiday": hours_status["is_custom_holiday"],
        "holiday_reason": hours_status["holiday_reason"],
        "holiday_message": hours_status["holiday_message"],
        "business_hours_label": shop_policy.BUSINESS_HOURS_LABEL,
        "delivery_hours_label": shop_policy.DELIVERY_HOURS_LABEL,
        "business_hours_full_label": shop_policy.BUSINESS_HOURS_FULL_LABEL,
        "time": now_iso(),
    })


@mcp.custom_route("/api/exchange-rate/vnd-krw", methods=["GET"])
async def api_exchange_rate_vnd_krw(request: Request) -> Response:
    """네이버 환율(하나은행 고시 매매기준율)로 VND → KRW 원화 입금액을 계산한다.

    - GET /api/exchange-rate/vnd-krw             : 실시간 환율만 (100동 기준)
    - GET /api/exchange-rate/vnd-krw?vnd=<금액>  : 환율 + 원화 환산액
        raw_krw = vnd * rate_per_vnd
        rounded_krw = 100원 단위 반올림(50원 이상 올림: 4,549→4,500 / 4,550→4,600)
    - 네이버 조회 실패 시 마지막 성공 캐시가 있으면 stale: true 로 돌려주고,
      캐시조차 없으면 가짜 환율 없이 503 + 안내 문구를 돌려준다.
    """
    try:
        vnd = exchange_rate.parse_vnd_amount(request.query_params.get("vnd"))
    except ValueError:
        return JSONResponse(
            {"ok": False, "code": "bad_vnd", "error": "vnd 값이 올바르지 않습니다."},
            status_code=400,
        )
    try:
        rate = await run_in_threadpool(exchange_rate.get_rate)
    except exchange_rate.ExchangeRateError as exc:
        return JSONResponse(
            {"ok": False, "code": "exchange_rate_unavailable", "error": str(exc)},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    payload: dict[str, Any] = {
        "ok": True,
        "source": "naver",
        "rate_100vnd_krw": rate["rate_100vnd_krw"],
        "rate_per_vnd": rate["rate_per_vnd"],
        "fetched_at": rate["fetched_at"],
        "announced_at": rate.get("announced_at", ""),
        "date": rate.get("date", ""),
        "provider": rate.get("provider", ""),
        "cached": bool(rate["cached"]),
        "stale": bool(rate["stale"]),
        "rounding_unit_krw": exchange_rate.ROUNDING_UNIT_KRW,
        "vnd": vnd,
        "raw_krw": None,
        "rounded_krw": None,
    }
    if vnd is not None:
        raw_krw, rounded_krw = exchange_rate.convert_vnd_to_krw(vnd, rate["rate_100vnd_krw"])
        payload["raw_krw"] = raw_krw
        payload["rounded_krw"] = rounded_krw
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/shop", methods=["GET"])
async def api_shop(request: Request) -> Response:
    """매장 상태·영업시간·배달 정보 (배달K 실시간)."""
    try:
        info = await run_in_threadpool(client.get_shop_info)
    except DeliveryKError as exc:
        return JSONResponse({"ok": False, "code": "deliveryk_error", "error": f"매장 정보를 불러오지 못했습니다: {exc}"}, status_code=502)
    except Exception as exc:  # noqa: BLE001
        log.exception("api_shop 실패")
        return JSONResponse({"ok": False, "code": "deliveryk_error", "error": f"매장 정보를 불러오지 못했습니다: {exc}"}, status_code=502)
    try:
        holidays = await run_in_threadpool(order_store.list_shop_holidays)
    except Exception:  # noqa: BLE001 - 휴무일을 못 읽어도 매장 정보는 돌려준다
        log.exception("임시 휴무일 목록을 읽지 못했습니다")
        holidays = []
    info = shop_policy.apply_shop_policy(info, holidays=holidays)
    is_open = is_shop_open()
    delivery_open = is_delivery_open()
    business_hours = shop_policy.business_hours_info(holidays=holidays)
    business_hours["is_open"] = is_open
    business_hours["is_delivery_open"] = delivery_open
    try:
        settings = ai_settings_store.get()
        welcome_greeting = settings.get("welcome_greeting") or ai_settings.DEFAULT_WELCOME_GREETING
        welcome_notice = settings.get("welcome_notice", ai_settings.DEFAULT_WELCOME_NOTICE)
        quick_replies = settings.get("quick_replies") or list(ai_settings.DEFAULT_QUICK_REPLIES)
        ai_auto_reply_enabled = bool(settings.get("ai_auto_reply_enabled", ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED))
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 매장 정보는 돌려준다
        log.exception("AI 설정(welcome_greeting·welcome_notice·quick_replies)을 읽지 못했습니다")
        welcome_greeting = ai_settings.DEFAULT_WELCOME_GREETING
        welcome_notice = ai_settings.DEFAULT_WELCOME_NOTICE
        quick_replies = list(ai_settings.DEFAULT_QUICK_REPLIES)
        ai_auto_reply_enabled = ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED
    return JSONResponse({
        "ok": True,
        "shop": info.get("shop") or {},
        "status": info.get("status") or {},
        "hours": info.get("hours") or {},
        "delivery": info.get("delivery") or {},
        "order_policy": info.get("order_policy") or {},
        "is_open": is_open,
        "is_delivery_open": delivery_open,
        "business_hours_label": shop_policy.BUSINESS_HOURS_LABEL,
        "delivery_hours_label": shop_policy.DELIVERY_HOURS_LABEL,
        "business_hours_full_label": shop_policy.BUSINESS_HOURS_FULL_LABEL,
        "business_hours": business_hours,
        "weekly_holiday": "일요일",
        "is_custom_holiday": business_hours["is_custom_holiday"],
        "holiday_reason": business_hours["holiday_reason"],
        "holiday_message": business_hours["holiday_message"],
        "custom_holidays": business_hours["custom_holidays"],
        "closed_hours_message": shop_policy.CLOSED_HOURS_MESSAGE,
        "welcome_greeting": welcome_greeting,
        "welcome_notice": welcome_notice,
        "quick_replies": quick_replies,
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "fetched_at": info.get("fetched_at"),
    })


@mcp.custom_route("/api/product/{product_id}", methods=["GET"])
async def api_product(request: Request) -> Response:
    """상품 상세·옵션 그룹(증상 체크·추가 약·추가 금액) — /chat 옵션 선택 모달용.

    배달K 상품 상세(product-display-v2)를 5분 캐시로 읽어 옵션 groups 를 돌려준다.
    """
    product_id = str(request.path_params.get("product_id") or "").strip()
    if not product_id.isdigit() or len(product_id) > 20:
        return JSONResponse(
            {"ok": False, "code": "bad_product_id", "error": "상품 ID가 올바르지 않습니다."},
            status_code=400,
        )
    try:
        product = await run_in_threadpool(client.get_product_detail, product_id)
    except DeliveryKError as exc:
        return JSONResponse(
            {"ok": False, "code": "deliveryk_error", "error": f"상품 옵션을 불러오지 못했습니다: {exc}"},
            status_code=502,
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("api_product 실패")
        return JSONResponse(
            {"ok": False, "code": "deliveryk_error", "error": f"상품 옵션을 불러오지 못했습니다: {exc}"},
            status_code=502,
        )
    if product is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "상품을 찾을 수 없습니다."},
            status_code=404,
        )
    return JSONResponse({"ok": True, "product": product})


# 상품 카드 클릭 → 복용법·약 설명 모달 캐시 (상품 ID별, 최대 500개)
_PRODUCT_GUIDE_CACHE: dict[str, dict[str, Any]] = {}
_PRODUCT_GUIDE_CACHE_MAX = 500


@mcp.custom_route("/api/product/{product_id}/guide", methods=["GET"])
async def api_product_guide(request: Request) -> Response:
    """상품 상세·복용법 약 설명 — /chat 상품 카드(.pcard) 클릭 모달용.

    배달K 상세(이름·카테고리·가격·사진·재고·설명)를 읽고, Claude 로
    ① 효능·효과 ② 복용법 ③ 주의사항을 짧게 생성한다. 키가 없거나 실패하면
    배달K 설명 + 카테고리 기반 기본 안내를 돌려준다. 상품별 결과는 메모리 캐시.
    """
    product_id = str(request.path_params.get("product_id") or "").strip()
    if not product_id.isdigit() or len(product_id) > 20:
        return JSONResponse(
            {"ok": False, "code": "bad_product_id", "error": "상품 ID가 올바르지 않습니다."},
            status_code=400,
        )
    cached = _PRODUCT_GUIDE_CACHE.get(product_id)
    if cached is not None:
        return JSONResponse({
            "ok": True,
            "product": cached["product"],
            "guide": cached["guide"],
            "description": cached["description"],
            "cached": True,
        })
    try:
        product = await run_in_threadpool(client.get_product_detail, product_id)
    except DeliveryKError as exc:
        return JSONResponse(
            {"ok": False, "code": "deliveryk_error", "error": f"상품 정보를 불러오지 못했습니다: {exc}"},
            status_code=502,
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("api_product_guide 실패")
        return JSONResponse(
            {"ok": False, "code": "deliveryk_error", "error": f"상품 정보를 불러오지 못했습니다: {exc}"},
            status_code=502,
        )
    if product is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "상품을 찾을 수 없습니다."},
            status_code=404,
        )
    description = str(product.get("description") or "").strip()
    guide = await run_in_threadpool(chat_service.product_guide, product)
    payload = {"product": product, "guide": guide, "description": description}
    if len(_PRODUCT_GUIDE_CACHE) >= _PRODUCT_GUIDE_CACHE_MAX:
        _PRODUCT_GUIDE_CACHE.pop(next(iter(_PRODUCT_GUIDE_CACHE)))
    _PRODUCT_GUIDE_CACHE[product_id] = payload
    return JSONResponse({"ok": True, **payload, "cached": False})


def _menu_category_payload(cat: dict) -> dict:
    """배달K 카테고리 1개를 /chat [📋 전체메뉴보기] 응답용으로 정리한다 (순서·설명·신규 배지 보존)."""
    new_count = int(cat.get("new_products_count") or 0)
    description = str(cat.get("description") or "")
    return {
        "id": str(cat.get("id") or ""),
        "name": str(cat.get("name") or ""),
        "grid_name": str(cat.get("grid_name") or ""),
        "description": description,
        # 카테고리 설명이 증상 안내문이면 배달K 원문 그대로 (교환·환불·보관 안내문은 빈 문자열)
        "symptom_text": deliveryk.category_symptom_text(description),
        "products_count": int(cat.get("products_count") or 0),
        "new_products_count": new_count,
        "has_new": new_count > 0,
        "on_sale": bool(cat.get("on_sale", True)),
        "is_hidden": bool(cat.get("is_hidden", False)),
    }


@mcp.custom_route("/api/menu", methods=["GET"])
async def api_menu(request: Request) -> Response:
    """손님 /chat [📋 전체메뉴보기] — 배달K '전체' 화면의 카테고리와 카테고리별 약 목록.

    - GET /api/menu                  : 배달K '전체' 화면과 같은 순서의 카테고리 목록(설명·상품 수·신규상품 배지)
    - GET /api/menu?category_id=...  : 그 카테고리 안의 약 목록(사진·이름·가격·판매 상태·옵션 유무)

    기존 DeliveryKClient 캐시/조회 함수(get_categories · get_category_items)를 그대로 재사용한다.
    상품 카드는 /api/chat 상품 카드와 같은 모양(available·sold_out·paused·has_options·options_summary)
    이라 [담기]·옵션 선택 모달·복용법 모달(#productGuideModal)과 그대로 연동된다.
    """
    raw_category_id = str(request.query_params.get("category_id") or "").strip()
    if raw_category_id:
        if not raw_category_id.isdigit() or len(raw_category_id) > 20:
            return JSONResponse(
                {"ok": False, "code": "bad_category_id", "error": "카테고리 ID가 올바르지 않습니다."},
                status_code=400,
            )
        try:
            data = await run_in_threadpool(client.get_category_items, raw_category_id)
        except DeliveryKError as exc:
            return JSONResponse(
                {"ok": False, "code": "deliveryk_error", "error": f"약 목록을 불러오지 못했습니다: {exc}"},
                status_code=502,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("api_menu(category_id) 실패")
            return JSONResponse(
                {"ok": False, "code": "deliveryk_error", "error": f"약 목록을 불러오지 못했습니다: {exc}"},
                status_code=502,
            )
        if data.get("error"):
            return JSONResponse(
                {"ok": False, "code": "not_found", "error": str(data.get("error") or "카테고리를 찾을 수 없습니다.")},
                status_code=404,
            )
        cards = []
        status_counts: dict[str, int] = {"판매중": 0, "품절": 0, "판매중지": 0}
        category = _menu_category_payload(data.get("category") or {})
        category_description = str((data.get("category") or {}).get("description") or "")
        # 성능: 이미 메모리에 캐시된 상품 설명만 즉시 사용한다 (네트워크 대기 금지)
        if medicine_lookup.MENU_INDEX_AUTO_WARM:
            try:
                medicine_lookup.warm_menu_description_index(client, background=True)
            except Exception:  # noqa: BLE001 - 백그라운드 워밍 실패는 메뉴 표시에 영향 없음
                pass
        cached_descriptions = medicine_lookup.cached_menu_descriptions()
        peek_description = getattr(client, "peek_cached_menu_description", None)
        for item in data.get("items") or []:
            card = ai_chat.to_card(item)
            card["tags"] = str(item.get("tags") or "")  # /chat 검색 필터용
            product_id = str(card.get("id") or "")
            detail_description = cached_descriptions.get(product_id, "")
            if not detail_description and callable(peek_description):
                detail_description = str(peek_description(product_id) or "")
            symptom_text, symptom_source = deliveryk.resolve_symptom_text(
                str(card.get("name") or ""),
                category_description,
                detail_description,
            )
            # 배달K에 적힌 증상 문구를 원문 그대로 (기존 필드 전부 보존 + 아래 필드만 추가)
            card["symptom_text"] = symptom_text
            card["symptom_summary"] = symptom_text  # 이전 계획의 필드명 호환
            card["symptom_source"] = symptom_source
            cards.append(card)
            key = str(card.get("status") or "")
            if key:
                status_counts[key] = status_counts.get(key, 0) + 1
        return JSONResponse({
            "ok": True,
            "shop_id": str(data.get("shop_id") or client.shop_id),
            "category": category,
            "total_in_category": int(data.get("total_in_category") or len(cards)),
            "returned": len(cards),
            "status_counts": status_counts,
            "orderable_count": sum(1 for card in cards if card.get("available")),
            "currency": "VND",
            "items": cards,
            "fetched_at": data.get("fetched_at") or now_iso(),
            "from_cache": bool(data.get("from_cache")),
        })

    try:
        data = await run_in_threadpool(client.get_categories)
    except DeliveryKError as exc:
        return JSONResponse(
            {"ok": False, "code": "deliveryk_error", "error": f"메뉴를 불러오지 못했습니다: {exc}"},
            status_code=502,
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("api_menu 실패")
        return JSONResponse(
            {"ok": False, "code": "deliveryk_error", "error": f"메뉴를 불러오지 못했습니다: {exc}"},
            status_code=502,
        )
    # 배달K API 원래 순서 그대로, 숨김 카테고리만 뺀다 (배달K '전체' 화면과 동일).
    categories = [
        _menu_category_payload(cat)
        for cat in (data.get("categories") or [])
        if not bool(cat.get("is_hidden"))
    ]
    return JSONResponse({
        "ok": True,
        "shop_id": str(data.get("shop_id") or client.shop_id),
        "category_count": len(categories),
        "total_products": sum(cat["products_count"] for cat in categories),
        "currency": "VND",
        "categories": categories,
        "note": (
            "배달K '전체' 화면과 같은 카테고리 순서·설명이며, 상품 수는 배달K 공개 메뉴 기준입니다"
            "(품절·판매중지 상품 포함, 숨김 상품 제외)."
        ),
        "fetched_at": data.get("fetched_at") or now_iso(),
        "from_cache": bool(data.get("from_cache")),
    })


_MAP_TILE_CACHE: dict[tuple[int, int, int], tuple[bytes, str]] = {}
_MAP_TILE_CACHE_MAX = 512


def _fetch_map_tile_sync(z: int, x: int, y: int) -> tuple[bytes, str] | None:
    sources = (
        f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    )
    for url in sources:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "woori-pharmacy-claude-mcp/1.0 (+https://woori-pharmacy-claude-mcp.onrender.com)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = resp.read()
                if resp.status == 200 and data:
                    ctype = (resp.headers.get("Content-Type") or "image/png").split(";")[0].strip() or "image/png"
                    return data, ctype
        except Exception:  # noqa: BLE001
            continue
    return None


@mcp.custom_route("/api/map-tile/{z:int}/{x:int}/{y:int}.png", methods=["GET", "HEAD"])
async def api_map_tile(request: Request) -> Response:
    """모바일 인앱 WebView에서 외부 타일 서버가 막히는 문제를 피하기 위한 동일 출처 지도 타일 프록시.

    1순위: OpenStreetMap 공식 타일, 실패 시 2순위: ArcGIS World Street Map (무료 · API 키 불필요).
    """
    z = int(request.path_params.get("z", 0))
    x = int(request.path_params.get("x", 0))
    y = int(request.path_params.get("y", 0))
    if not (0 <= z <= 20) or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        return Response(status_code=404)
    key = (z, x, y)
    cached = _MAP_TILE_CACHE.get(key)
    if cached is not None:
        return Response(
            content=cached[0],
            media_type=cached[1],
            headers={"Cache-Control": "public, max-age=86400"},
        )
    fetched = await asyncio.to_thread(_fetch_map_tile_sync, z, x, y)
    if fetched is not None:
        if len(_MAP_TILE_CACHE) >= _MAP_TILE_CACHE_MAX:
            _MAP_TILE_CACHE.pop(next(iter(_MAP_TILE_CACHE)))
        _MAP_TILE_CACHE[key] = fetched
        return Response(
            content=fetched[0],
            media_type=fetched[1],
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return Response(status_code=502)


@mcp.custom_route("/api/delivery-fee", methods=["POST"])
async def api_delivery_fee(request: Request) -> Response:
    """손님 주소·지도 핀 좌표로 배달비를 계산한다. (계산 실패해도 주문을 막지 않도록 ok:true·0동 반환)

    입력: {address?, lat?, lng?, subtotal_vnd}
      - lat·lng 가 있으면 그 좌표로 계산 (지도 핀)
      - 없으면 address 를 Nominatim 으로 지오코딩 (호치민 바이어스, 타임아웃 4초)
      - 지오코딩 실패 → ok:true, estimated:false, delivery_fee_vnd:0 (약사가 확인)
      - 거리는 OSRM 도로 주행거리(get_road_distance_info, 실패 시 직선거리*1.4 폴백)를 쓴다.
    """
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)

    raw_subtotal = payload.get("subtotal_vnd", 0)
    if raw_subtotal is None:
        raw_subtotal = 0
    if isinstance(raw_subtotal, bool) or isinstance(raw_subtotal, float) and not raw_subtotal.is_integer():
        return JSONResponse({"ok": False, "code": "invalid_subtotal", "error": "상품 합계(subtotal_vnd) 값이 올바르지 않습니다."}, status_code=400)
    try:
        subtotal = int(raw_subtotal)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "code": "invalid_subtotal", "error": "상품 합계(subtotal_vnd) 값이 올바르지 않습니다."}, status_code=400)
    if subtotal < 0 or subtotal > 200_000_000:
        return JSONResponse({"ok": False, "code": "invalid_subtotal", "error": "상품 합계(subtotal_vnd) 값이 올바르지 않습니다."}, status_code=400)

    address = payload.get("address") if isinstance(payload.get("address"), str) else ""
    address = address.strip()[:300]
    coords = delivery_fee.parse_coords(payload.get("lat"), payload.get("lng"))
    source = "coords"
    geocoded: dict | None = None
    if coords is None:
        source = "geocode"
        if len(address) >= 3:
            geocoded = await run_in_threadpool(delivery_fee.geocode_address, address)
            if geocoded:
                coords = delivery_fee.parse_coords(geocoded.get("lat"), geocoded.get("lng"))
    if coords is None:
        reason = "주소로 배달 위치를 찾지 못했어요. 지도에서 위치를 직접 찍어 주세요. (약국에서 확인 후 안내)"
        return JSONResponse({
            "ok": True,
            "estimated": False,
            "source": "none",
            "subtotal_vnd": subtotal,
            "delivery_fee_vnd": 0,
            "fee_under_500k_vnd": 0,
            "fee_over_500k_vnd": 0,
            "summary_message": reason,
            "distance_km": None,
            "straight_distance_km": None,
            "distance_source": "none",
            "in_free_radius": False,
            "in_zone": False,
            "zone_free_applied": False,
            "vinhomes_grand_park_zone": False,
            "vinhomes_grand_park_fee_applied": False,
            "vinhomes_grand_park_fee_vnd": delivery_fee.VINHOMES_GRAND_PARK_FEE_VND,
            "sunrise_complex_zone": False,
            "sunrise_complex_fee_applied": False,
            "sunrise_complex_free_applied": False,
            "sunrise_complex_fee_vnd": delivery_fee.SUNRISE_COMPLEX_FEE_VND,
            "sunrise_complex_free_min_subtotal_vnd": delivery_fee.SUNRISE_COMPLEX_FREE_MIN_SUBTOTAL_VND,
            "sunrise_complex_text": delivery_fee.SUNRISE_COMPLEX_TEXT,
            "max_delivery_fee_vnd": delivery_fee.MAX_DELIVERY_FEE_VND,
            "max_fee_applied": False,
            "zone_name": "",
            "rule": "unknown",
            "reason": reason,
            "free_radius_km": delivery_fee.FREE_RADIUS_KM,
            "zone_free_min_subtotal_vnd": delivery_fee.ZONE_FREE_MIN_SUBTOTAL_VND,
            "base_fee_vnd": delivery_fee.BASE_FEE_VND,
            "over_radius_step_km": delivery_fee.STEP_KM,
            "over_radius_step_vnd": delivery_fee.STEP_FEE_VND,
            "policy_text": shop_policy.DELIVERY_FEE_TEXT,
            "address": address,
            "lat": None,
            "lng": None,
            "display_name": "",
            "server_time": now_iso(),
        })

    try:
        zones = await run_in_threadpool(delivery_zones_store.get)
    except Exception:  # noqa: BLE001 - 구역을 못 읽어도 2.5km 규칙으로는 계산한다
        log.exception("배달 지정 구역을 읽지 못했습니다(기본 규칙으로 계산)")
        zones = []
    result = await run_in_threadpool(
        lambda: _delivery_fee_calc_payload(
            coords[0], coords[1], subtotal, zones,
            address=address, source=source, display_name=(geocoded or {}).get("display_name", ""),
        )
    )
    result["server_time"] = now_iso()
    return JSONResponse(result)


@mcp.custom_route("/api/address-autocomplete", methods=["GET"])
async def api_address_autocomplete(request: Request) -> Response:
    """그랩 스타일 실시간 주소·아파트 자동완성 후보. GET /api/address-autocomplete?q=mas"""
    q = (request.query_params.get("q") or "").strip()[:200]
    if len(q) < delivery_fee.ADDRESS_AUTOCOMPLETE_MIN_CHARS:
        return JSONResponse({"ok": True, "suggestions": []}, headers={"Cache-Control": "no-store"})
    raw_limit = request.query_params.get("limit")
    try:
        limit = int(raw_limit) if raw_limit else delivery_fee.ADDRESS_AUTOCOMPLETE_LIMIT
    except (TypeError, ValueError):
        limit = delivery_fee.ADDRESS_AUTOCOMPLETE_LIMIT
    try:
        suggestions = await run_in_threadpool(delivery_fee.autocomplete_address, q, limit)
    except Exception:  # noqa: BLE001 - 자동완성 실패해도 입력을 막지 않는다
        log.exception("주소 자동완성 조회 실패")
        suggestions = []
    return JSONResponse({"ok": True, "suggestions": suggestions}, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/address-detail", methods=["GET"])
async def api_address_detail(request: Request) -> Response:
    """Goong place_id → 좌표·주소. GET /api/address-detail?place_id=..."""
    place_id = (request.query_params.get("place_id") or "").strip()[:300]
    if not place_id:
        return JSONResponse(
            {"ok": False, "code": "missing_place_id", "error": "place_id 가 필요합니다."},
            status_code=400,
        )
    try:
        detail = await run_in_threadpool(delivery_fee.get_place_detail, place_id)
    except Exception:  # noqa: BLE001
        log.exception("장소 상세 조회 실패")
        detail = None
    if not detail:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "장소 정보를 찾지 못했습니다."},
            status_code=404,
        )
    return JSONResponse({
        "ok": True,
        "lat": detail.get("lat"),
        "lng": detail.get("lng"),
        "address": detail.get("formatted_address") or detail.get("name") or "",
        "name": detail.get("name") or "",
        "formatted_address": detail.get("formatted_address") or "",
    }, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/admin/delivery-zones", methods=["GET", "PUT"])
async def admin_delivery_zones(request: Request) -> Response:
    """사장님 배달 무료 지정 구역 조회(GET) · 저장(PUT) — 관리자 세션 인증 필요."""
    if not _admin_authed(request):
        return _unauthorized()
    if request.method == "PUT":
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
        try:
            await run_in_threadpool(delivery_zones_store.update, payload)
        except delivery_fee.DeliveryZoneError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
        except Exception:  # noqa: BLE001
            log.exception("배달 지정 구역 저장 실패")
            return JSONResponse({"ok": False, "code": "zones_error", "error": "배달 구역을 저장하지 못했습니다."}, status_code=500)
    try:
        data = await run_in_threadpool(_delivery_zones_payload)
    except Exception:  # noqa: BLE001
        log.exception("배달 지정 구역 조회 실패")
        return JSONResponse({"ok": False, "code": "zones_error", "error": "배달 구역을 불러오지 못했습니다."}, status_code=500)
    return JSONResponse(data)


@mcp.custom_route("/api/chat", methods=["POST"])
async def api_chat(request: Request) -> Response:
    """Claude Tool Use 기반 AI 주문 상담.

    요청에 `session_id`(브라우저 localStorage)가 있으면 손님 메시지·AI 답변을 SQLite 세션에 저장한다.
    해당 세션이 staff_takeover(사장님 직접 답변 모드 · AI 일시정지)면 Claude AI 를 호출하지 않고
    손님 메시지만 저장한 뒤 skip_ai_reply=True 로 돌려준다.
    """
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "bad_json", "reply": "요청 형식이 올바르지 않습니다."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "code": "bad_json", "reply": "요청 형식이 올바르지 않습니다."}, status_code=400)
    try:
        messages = ai_chat.validate_chat_messages(payload.get("messages"))
    except ai_chat.ChatInputError as exc:
        return JSONResponse({"ok": False, "code": "bad_request", "reply": str(exc)}, status_code=400)
    try:
        session_id = chat_sessions.normalize_session_id(payload.get("session_id"))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
    # 선택적 사진 첨부 (마지막 사용자 메시지용): image_base64 + image_media_type
    try:
        image = ai_chat.validate_chat_image(payload.get("image_base64"), payload.get("image_media_type"))
    except ai_chat.ChatInputError as exc:
        return JSONResponse({"ok": False, "code": "bad_request", "reply": str(exc)}, status_code=400)
    image_base64 = image[0] if image else None
    image_media_type = image[1] if image else None

    # 🚫 '개인사정으로 인한 주문취소' 자동 주문 차단된 세션 — 새 메시지도 받지 않는다 (403)
    if session_id:
        try:
            chat_session_row = await run_in_threadpool(chat_session_store.get_session, session_id)
        except Exception as exc:  # noqa: BLE001 - 세션 조회 실패로 정상 채팅을 막지 않는다
            log.warning("채팅 세션 차단 조회 실패(무시): %s", exc)
            chat_session_row = None
        if chat_session_row and chat_session_row.get("customer_blocked"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "customer_blocked",
                    "error": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                    "message": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                    "reply": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                    "customer_blocked": True,
                },
                status_code=403,
            )

    allowed, retry_after = chat_limiter.allow(_client_ip(request))
    if not allowed:
        return JSONResponse(
            {"ok": False, "code": "rate_limited", "reply": "메시지를 너무 빠르게 보내고 있어요. 잠시 후 다시 시도해 주세요."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    # 이번 턴의 실제 새 손님 메시지 — 연속 user 메시지가 validate 단계에서 합쳐지기 전 원문 기준으로 잡는다.
    # (직원 직접 답변 모드에서 AI 답변이 없으면 손님 메시지가 연달아 쌓여 합쳐질 수 있으므로 중복 저장 방지)
    last_user = ""
    raw_messages = payload.get("messages")
    if isinstance(raw_messages, list):
        for item in reversed(raw_messages):
            if (
                isinstance(item, dict)
                and item.get("role") == "user"
                and isinstance(item.get("content"), str)
                and item.get("content").strip()
            ):
                last_user = item["content"].strip()
                break
    if not last_user:
        for item in reversed(messages):
            if item.get("role") == "user":
                last_user = item.get("content") or ""
                break
    user_text = last_user or "[사진 첨부]"

    # 👋 기사 도착 후 손님이 채팅으로 메시지를 보내면 '도착 확인'으로 기록한다 (자동 알림·취소 예고 즉시 중단).
    if session_id and (last_user or image_base64):
        try:
            await run_in_threadpool(order_store.ack_arrival_by_session, session_id)
        except Exception as exc:  # noqa: BLE001 - 도착 확인 기록 실패로 채팅 응답을 막지 않는다
            log.warning("도착 확인 자동 기록 실패(무시): %s", exc)

    # 전역 AI 자동 답변 스위치 (기본 OFF = 빠른질문만 자동·AI 답변 / 자유 질문은 직원 직접 답변)
    ai_auto_reply_enabled, configured_quick_replies = await run_in_threadpool(_read_ai_auto_reply_settings)
    is_quick_reply = ai_chat.is_quick_reply_request(
        payload, last_user, configured_quick_replies, has_image=bool(image_base64)
    )
    free_text_goes_to_staff = (not ai_auto_reply_enabled) and (not is_quick_reply)

    # 🔒 주문 전 문의가 사장님 [닫기](또는 주문 접수)로 닫혔으면 그 세션에 새 손님 메시지 저장을 막는다.
    #    단, [약국직원연결](action=connect_staff)로 손님이 명시적으로 다시 연결을 요청하면 통과시켜 문의를 다시 연다.
    #    주문이 연결된 세션(주문접수한 채팅창)은 최신 주문이 있으므로 막지 않는다.
    connect_staff_requested = (not image_base64) and _is_connect_staff_request(payload, last_user)
    if session_id and (last_user or image_base64) and not connect_staff_requested:
        try:
            locked_pre_order = await _pre_order_inquiry_locked_for_customer(session_id)
        except Exception as exc:  # noqa: BLE001 - 조회 실패로 정상 채팅을 막지 않는다
            log.warning("주문 전 문의 종료 상태 조회 실패(무시): %s", exc)
            locked_pre_order = False
        if locked_pre_order:
            locked_session = await run_in_threadpool(chat_session_store.get_session, session_id)
            return JSONResponse(
                {
                    "ok": False,
                    "code": "pre_order_closed",
                    "error": "문의가 종료되었습니다.",
                    "reply": "문의가 종료되었습니다.",
                    "products": [],
                    "shop": None,
                    "tools_used": [],
                    "configured": chat_service.is_configured(),
                    "model": chat_service.model,
                    "staff_takeover": bool(locked_session and locked_session.get("staff_takeover")),
                    "skip_ai_reply": True,
                    "ai_auto_reply_enabled": ai_auto_reply_enabled,
                    "quick_reply": False,
                    "show_delivery_fee_button": False,
                    "show_severe_symptom_button": False,
                    "show_child_info_button": False,
                    "session_id": session_id,
                    "user_message_id": None,
                    "assistant_message_id": None,
                    "needs_staff": False,
                    "pre_order_closed": True,
                    "server_time": now_iso(),
                },
                status_code=409,
            )

    # 🔎 오타 유사 약명 제안('혹시 테라플루 말씀하시나요?') 직후의 '네/맞아요' · '아니요' 후속 응답.
    #    직전 assistant 메시지가 did_you_mean 제안일 때만 동작하며, ack_only(무응답) 처리보다 먼저 본다.
    if session_id and (not image_base64) and (not is_quick_reply) and last_user:
        try:
            followup_session = await run_in_threadpool(chat_session_store.get_session, session_id)
        except chat_sessions.ChatSessionError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
        if followup_session and not followup_session.get("staff_takeover"):
            try:
                last_stored = await run_in_threadpool(chat_session_store.last_message, session_id)
            except chat_sessions.ChatSessionError:
                last_stored = None
            suggestion = (
                last_stored.get("suggestion")
                if last_stored and last_stored.get("role") == "assistant" and isinstance(last_stored.get("suggestion"), dict)
                else {}
            )
            if suggestion.get("product_name"):
                if ai_chat.is_suggestion_confirm_message(last_user):
                    confirmed_reply = medicine_lookup.build_typo_confirmed_reply(suggestion)
                    # 준비중·품절·판매중지 상품(availability)이면 직원 답변 대기로 올려 사장님이 후속 안내
                    unavailable = bool(str(suggestion.get("availability") or "").strip())
                    try:
                        saved_user = await run_in_threadpool(
                            chat_session_store.append_message,
                            session_id, "user", user_text,
                            mark_needs_staff=unavailable, increment_unread=unavailable,
                        )
                        saved_reply = await run_in_threadpool(
                            chat_session_store.append_message,
                            session_id, "assistant", confirmed_reply,
                        )
                    except chat_sessions.ChatSessionError as exc:
                        return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
                    if unavailable:
                        _notify_admin_new_inquiry(session_id, user_text)
                    category = str(suggestion.get("category_name") or "").strip()
                    return JSONResponse(_typo_followup_response(
                        code=medicine_lookup.CODE_TYPO_CONFIRMED,
                        reply=confirmed_reply,
                        session_id=session_id,
                        user_message_id=saved_user["id"],
                        assistant_message_id=saved_reply["id"],
                        needs_staff=unavailable,
                        staff_takeover=False,
                        ai_auto_reply_enabled=ai_auto_reply_enabled,
                        categories=[category] if category else [],
                    ))
                if ai_chat.is_suggestion_reject_message(last_user):
                    try:
                        saved_user = await run_in_threadpool(
                            chat_session_store.append_message,
                            session_id, "user", user_text,
                            mark_needs_staff=True, increment_unread=True,
                        )
                        saved_reply = await run_in_threadpool(
                            chat_session_store.append_message,
                            session_id, "assistant", medicine_lookup.TYPO_REJECTED_MESSAGE,
                        )
                    except chat_sessions.ChatSessionError as exc:
                        return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
                    # 💬 손님 새 메시지 → 이미 직원 대기 중이어도 사장님 기기로 푸시(같은 tag 로 교체 알림)
                    _notify_admin_new_inquiry(session_id, user_text)
                    return JSONResponse(_typo_followup_response(
                        code=medicine_lookup.CODE_TYPO_REJECTED,
                        reply=medicine_lookup.TYPO_REJECTED_MESSAGE,
                        session_id=session_id,
                        user_message_id=saved_user["id"],
                        assistant_message_id=saved_reply["id"],
                        needs_staff=True,
                        staff_takeover=False,
                        ai_auto_reply_enabled=ai_auto_reply_enabled,
                    ))

    # 🤫 손님의 순수 짧은 확인·감사 메시지(네, 네네, 감사합니다, 알겠습니다 등)
    #    — AI 호출·"잠시만 기다려주세요" 자동 답변·직원 연결 알람(needs_staff) 없이
    #    대화 기록에만 저장하고 조용히 넘어간다. (사장님 미러 화면에서는 손님 메시지를 그대로 읽는다)
    ack_only = (not image_base64) and (not is_quick_reply) and ai_chat.is_ack_only_message(last_user)
    if ack_only:
        if session_id:
            try:
                ack_session = await run_in_threadpool(chat_session_store.ensure_session, session_id)
                # mark_needs_staff=False · increment_unread=False → 종 알람/미읽음/관리자 푸시를 새로 올리지 않는다.
                # 이미 대기 중(needs_staff=True)이던 세션의 상태는 그대로 둔다(강제로 끄지도 않는다).
                ack_saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "user",
                    user_text,
                    mark_needs_staff=False,
                    increment_unread=False,
                )
            except chat_sessions.ChatSessionError as exc:
                return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
            return JSONResponse(_ack_only_response(
                session_id=session_id,
                user_message_id=ack_saved["id"],
                needs_staff=bool(ack_session.get("needs_staff")),
                staff_takeover=bool(ack_session.get("staff_takeover")),
                ai_auto_reply_enabled=ai_auto_reply_enabled,
            ))
        return JSONResponse(_ack_only_response(
            session_id=None,
            user_message_id=None,
            needs_staff=False,
            staff_takeover=False,
            ai_auto_reply_enabled=ai_auto_reply_enabled,
        ))

    # 👋 손님의 순수 인사 메시지("안녕하세요" 등) — AI 호출 0원 · 직원 연결 알람(needs_staff) 없이
    #    고정 안내 문구 + [약국직원연결] 버튼을 보낸다. 버튼을 눌렀을 때만 직원 연결을 켠다.
    greeting_only = (
        (not image_base64)
        and (not is_quick_reply)
        and ai_chat.is_greeting_only_message(last_user)
    )
    if greeting_only:
        greeting_buttons = [dict(btn) for btn in ai_chat.CONNECT_STAFF_ACTION_BUTTONS]
        # 👋 주문 접수 전 vs 주문 접수 후 문구 분기 — 요청 body 의 has_active_order 또는
        #    session_id 에 연결된 진행 중(미완료·미취소) 주문이 있으면 주문 접수 후 문구를 보낸다.
        greeting_has_active_order = _payload_has_active_order(payload)
        if (not greeting_has_active_order) and session_id:
            try:
                greeting_has_active_order = bool(
                    await run_in_threadpool(order_store.has_active_order_for_session, session_id)
                )
            except Exception as exc:  # noqa: BLE001 - 조회 실패로 인사 응답을 막지 않는다(주문 접수 전 문구로 응답)
                log.warning("진행 중 주문 확인 실패(무시): %s", exc)
        greeting_message = (
            ai_chat.GREETING_ACTIVE_ORDER_MESSAGE
            if greeting_has_active_order
            else ai_chat.GREETING_GUIDE_MESSAGE
        )
        if session_id:
            try:
                greeting_session = await run_in_threadpool(chat_session_store.ensure_session, session_id)
                # mark_needs_staff=False · increment_unread=False → 종 알람/미읽음/관리자 푸시를 새로 올리지 않는다.
                # (이미 대기 중(needs_staff=True)이던 세션의 상태는 그대로 둔다 — 강제로 끄지도 않는다)
                greeting_user_saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "user",
                    user_text,
                    mark_needs_staff=False,
                    increment_unread=False,
                )
                greeting_reply_saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "assistant",
                    greeting_message,
                    action_buttons=greeting_buttons,
                )
            except chat_sessions.ChatSessionError as exc:
                return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
            return JSONResponse(_greeting_response(
                session_id=session_id,
                user_message_id=greeting_user_saved["id"],
                assistant_message_id=greeting_reply_saved["id"],
                needs_staff=bool(greeting_session.get("needs_staff")),
                staff_takeover=bool(greeting_session.get("staff_takeover")),
                ai_auto_reply_enabled=ai_auto_reply_enabled,
                action_buttons=greeting_buttons,
                message=greeting_message,
            ))
        return JSONResponse(_greeting_response(
            session_id=None,
            user_message_id=None,
            assistant_message_id=None,
            needs_staff=False,
            staff_takeover=False,
            ai_auto_reply_enabled=ai_auto_reply_enabled,
            action_buttons=greeting_buttons,
            message=greeting_message,
        ))

    # 👋 [약국직원연결] 버튼 클릭(또는 '약국직원연결' 텍스트) — AI 호출 0원으로 직원 연결을 켠다:
    #    손님 메시지 저장(needs_staff=True · unread +1) · 관리자 푸시 · "잠시만 기다려주세요. 직원을 연결해 드릴게요."
    connect_staff_requested = (not image_base64) and _is_connect_staff_request(payload, last_user)
    if connect_staff_requested:
        connect_text = last_user or ai_chat.CONNECT_STAFF_BUTTON_LABEL
        if session_id:
            try:
                connect_session = await run_in_threadpool(chat_session_store.ensure_session, session_id)
                already_waiting = bool(connect_session.get("needs_staff"))
                connect_user_saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "user",
                    connect_text,
                    mark_needs_staff=True,
                    increment_unread=True,
                )
                connect_reply_saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "assistant",
                    ai_chat.STAFF_CONNECT_REQUESTED_MESSAGE,
                )
            except chat_sessions.ChatSessionError as exc:
                return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
            # 💬 직원 연결 요청 → 사장님 기기로 잠금화면 푸시 (이미 대기 중이면 중복 푸시 없음)
            if not already_waiting:
                _notify_admin_new_inquiry(session_id, connect_text)
            return JSONResponse(_staff_connect_response(
                session_id=session_id,
                user_message_id=connect_user_saved["id"],
                assistant_message_id=connect_reply_saved["id"],
                staff_takeover=bool(connect_session.get("staff_takeover")),
                ai_auto_reply_enabled=ai_auto_reply_enabled,
            ))
        return JSONResponse(_staff_connect_response(
            session_id=None,
            user_message_id=None,
            assistant_message_id=None,
            staff_takeover=False,
            ai_auto_reply_enabled=ai_auto_reply_enabled,
        ))

    if session_id:
        try:
            session = await run_in_threadpool(chat_session_store.ensure_session, session_id)
            if session.get("staff_takeover"):
                # 사장님 직접 답변 모드(AI 일시정지) — Claude AI 를 호출하지 않고 손님 메시지만 저장한다.
                # 2026-12-24 연욱님 요청: "내가 답변한 이후는 AI답변 자동 꺼질 수 있도록" —
                #   직원 답장 이후(staff_takeover=True)에는 이 세션에서 AI 답변·자동 직원대기 안내를 보내지 않는다.
                #   다만 손님 새 메시지는 저장하고 needs_staff·unread_by_staff 를 다시 올려
                #   [👁 손님 화면 보기] 종 알람(🔔)이 다시 켜지게 한다.
                saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "user",
                    user_text,
                    mark_needs_staff=True,
                )
                # 💬 손님 새 메시지 → 사장님 기기로 잠금화면 푸시 (이미 대기 중이어도 알린다 — 같은 tag 로 교체 알림)
                _notify_admin_new_inquiry(session_id, user_text)
                return JSONResponse({
                    "ok": True,
                    "code": "staff_takeover",
                    "reply": "",
                    "products": [],
                    "shop": None,
                    "tools_used": [],
                    "configured": chat_service.is_configured(),
                    "model": chat_service.model,
                    "staff_takeover": True,
                    "skip_ai_reply": True,
                    "ai_auto_reply_enabled": ai_auto_reply_enabled,
                    "quick_reply": is_quick_reply,
                    "show_delivery_fee_button": False,
                    "show_severe_symptom_button": False,
                    "show_child_info_button": False,
                    "session_id": session_id,
                    "user_message_id": saved["id"],
                    "assistant_message_id": None,
                    "needs_staff": True,
                    "server_time": now_iso(),
                })
            if (not image_base64) and ai_chat.is_store_hours_question(last_user):
                # 🕗 영업 여부·영업시간·배달 가능 시간 문의 — AI 미호출 · 직원 연결(needs_staff) 없이
                #    지금 베트남 시간과 임시 휴무일(shop_holidays)을 반영한 동적 자동 답변을 바로 보낸다.
                #    (사장님 직접 답변 모드 staff_takeover 는 위에서 이미 먼저 처리된다)
                hours = await run_in_threadpool(shop_policy.store_hours_auto_reply)
                saved_hours_user = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "user",
                    user_text,
                    mark_needs_staff=False,
                    increment_unread=False,
                )
                saved_hours_reply = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "assistant",
                    hours["reply"],
                )
                return JSONResponse(_store_hours_response(
                    hours,
                    session_id=session_id,
                    user_message_id=saved_hours_user["id"],
                    assistant_message_id=saved_hours_reply["id"],
                    needs_staff=bool(session.get("needs_staff")),
                    staff_takeover=False,
                    ai_auto_reply_enabled=ai_auto_reply_enabled,
                    quick_reply=is_quick_reply,
                ))
            if free_text_goes_to_staff:
                # ③ 전역 AI 자동 답변 OFF — 자유 질문·사진은 Claude AI 를 호출하지 않는다(크레딧 0).
                #    단, 사진 없는 텍스트가 '약 이름' 질문이면 배달K 실시간 메뉴로
                #    카테고리 위치·미보유를 안내한다 (Anthropic API 미호출 · needs_staff=False).
                if not image_base64:
                    lookup = await _run_medicine_lookup(last_user)
                    if lookup is not None:
                        saved_user = await run_in_threadpool(
                            chat_session_store.append_message,
                            session_id,
                            "user",
                            user_text,
                            mark_needs_staff=False,
                        )
                        saved_reply = await run_in_threadpool(
                            chat_session_store.append_message,
                            session_id,
                            "assistant",
                            lookup["reply"],
                            suggestion=lookup.get("suggestion"),
                        )
                        return JSONResponse(
                            _medicine_lookup_response(
                                lookup,
                                session_id=session_id,
                                user_message_id=saved_user["id"],
                                assistant_message_id=saved_reply["id"],
                            )
                        )
                # ④ 그 밖의 자유 문의·사진은 세션을 /admin [💬 손님 실시간 채팅]의
                #    직원 답변 대기(needs_staff)로 올린다.
                #    약제품·증상 관련 질문이면 기존 안내(📋 전체메뉴보기 포함)를,
                #    그 밖의 문의(배송·배달·결제·취소·일반 질문 등)는 '잠시만 기다려주세요. 약국 직원이 답변드리겠습니다.'만 보낸다.
                is_medicine_related = bool(image_base64) or ai_chat.is_medicine_or_symptom_inquiry(last_user)
                already_waiting = bool(session.get("needs_staff"))
                saved_user = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "user",
                    user_text,
                    mark_needs_staff=True,
                )
                # 💬 손님 새 문의 메시지 → 이미 직원 대기 중이어도 사장님 기기로 잠금화면 푸시(같은 tag 로 교체 알림)
                _notify_admin_new_inquiry(session_id, user_text)
                base_response = {
                    "ok": True,
                    "products": [],
                    "shop": None,
                    "tools_used": [],
                    "configured": chat_service.is_configured(),
                    "model": chat_service.model,
                    "staff_takeover": False,
                    "ai_auto_reply_enabled": False,
                    "quick_reply": False,
                    "show_delivery_fee_button": False,
                    "show_severe_symptom_button": False,
                    "show_child_info_button": False,
                    "session_id": session_id,
                    "user_message_id": saved_user["id"],
                    "needs_staff": True,
                    "server_time": now_iso(),
                }
                if already_waiting:
                    # 이미 직원 답변 대기 중이어도 무응답으로 두지 않는다 —
                    # 약제품·증상 문의는 짧은 접수 안내를, 그 밖의 문의는 직원 답변 안내 문구를 보내고 저장한다.
                    waiting_reply = (
                        ai_chat.STAFF_WAITING_ACK_MESSAGE
                        if is_medicine_related
                        else ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
                    )
                    saved_waiting = await run_in_threadpool(
                        chat_session_store.append_message,
                        session_id,
                        "assistant",
                        waiting_reply,
                    )
                    base_response.update({
                        "code": "staff_waiting",
                        "reply": waiting_reply,
                        "skip_ai_reply": True,
                        "assistant_message_id": saved_waiting["id"],
                    })
                    return JSONResponse(base_response)
                guide_reply = (
                    ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
                    if is_medicine_related
                    else ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
                )
                saved_guide = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "assistant",
                    guide_reply,
                )
                base_response.update({
                    "code": "staff_reply_off",
                    "reply": guide_reply,
                    "skip_ai_reply": False,
                    "assistant_message_id": saved_guide["id"],
                })
                return JSONResponse(base_response)
            user_saved = await run_in_threadpool(
                chat_session_store.append_message,
                session_id,
                "user",
                user_text,
                mark_needs_staff=ai_chat.is_pharmacist_connect_request(last_user),
            )
        except chat_sessions.ChatSessionError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "reply": exc.message}, status_code=exc.status_code)
    elif (not image_base64) and ai_chat.is_store_hours_question(last_user):
        # 🕗 session_id 없는 영업시간 문의 — 같은 동적 자동 답변만 돌려준다(저장할 세션 없음)
        hours = await run_in_threadpool(shop_policy.store_hours_auto_reply)
        return JSONResponse(_store_hours_response(
            hours,
            session_id=None,
            user_message_id=None,
            assistant_message_id=None,
            needs_staff=False,
            staff_takeover=False,
            ai_auto_reply_enabled=ai_auto_reply_enabled,
            quick_reply=is_quick_reply,
        ))
    elif free_text_goes_to_staff:
        # session_id 가 없는 자유 질문 요청 — AI 를 부르지 않고 같은 고정 안내만 돌려준다.
        # 사진 없는 약 이름 질문은 배달K 실시간 메뉴로 안내한다(저장할 세션이 없어 응답만 돌려준다).
        if not image_base64:
            lookup = await _run_medicine_lookup(last_user)
            if lookup is not None:
                return JSONResponse(_medicine_lookup_response(lookup))
        no_session_reply = (
            ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
            if (bool(image_base64) or ai_chat.is_medicine_or_symptom_inquiry(last_user))
            else ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
        )
        return JSONResponse({
            "ok": True,
            "code": "staff_reply_off",
            "reply": no_session_reply,
            "products": [],
            "shop": None,
            "tools_used": [],
            "configured": chat_service.is_configured(),
            "model": chat_service.model,
            "staff_takeover": False,
            "skip_ai_reply": False,
            "ai_auto_reply_enabled": False,
            "quick_reply": False,
            "show_delivery_fee_button": False,
            "show_severe_symptom_button": False,
            "show_child_info_button": False,
            "session_id": None,
            "user_message_id": None,
            "assistant_message_id": None,
            "needs_staff": False,
            "server_time": now_iso(),
        })
    else:
        user_saved = None

    cart = payload.get("cart") if isinstance(payload.get("cart"), list) else None
    result = await run_in_threadpool(
        _chat_with_owner_instructions, messages, cart, image_base64=image_base64, image_media_type=image_media_type
    )
    reply_text = result.get("reply") or ""
    result["show_delivery_fee_button"] = bool(
        ai_chat.is_delivery_fee_question(last_user)
        or "check_delivery_fee" in (result.get("tools_used") or [])
        or any(phrase in reply_text for phrase in ("배달 주소 입력", "지도에서 배달료 확인", "배달비가 궁금하시면"))
    )
    # 이번 턴에 일반의약품 추천 카드가 나왔고 조제약 추천 턴이 아니면
    # 답변 아래 '💊 증상이 심한 경우 (조제약 추천)' 버튼을 띄운다.
    result["show_severe_symptom_button"] = bool(
        ai_chat.should_show_severe_symptom_button(
            last_user,
            result.get("products") or [],
            reply_text=result.get("reply") or "",
            tools_used=result.get("tools_used") or [],
        )
    )
    # 나이·개월을 아직 밝히지 않고 '어린이 약 조제 가능한가요?'라고 물으면
    # /chat 에서 아이 나이·몸무게 입력창(show_child_info_button)을 띄운다.
    result["show_child_info_button"] = bool(ai_chat.should_show_child_info_button(last_user, messages))

    needs_staff_now = bool(
        ai_chat.is_pharmacist_connect_request(last_user)
        or ai_chat.reply_requests_staff(result.get("reply") or "")
    )
    if session_id:
        result["session_id"] = session_id
        result["staff_takeover"] = False
        result["skip_ai_reply"] = False
        result["ai_auto_reply_enabled"] = ai_auto_reply_enabled
        result["quick_reply"] = is_quick_reply
        result["needs_staff"] = needs_staff_now
        result["user_message_id"] = user_saved["id"] if user_saved else None
        result["assistant_message_id"] = None
        reply_text = str(result.get("reply") or "").strip()
        try:
            if reply_text:
                assistant_saved = await run_in_threadpool(
                    chat_session_store.append_message,
                    session_id,
                    "assistant",
                    reply_text,
                    mark_needs_staff=needs_staff_now,
                    products=result.get("products") or [],
                    show_delivery_fee_button=bool(result.get("show_delivery_fee_button")),
                    show_severe_symptom_button=bool(result.get("show_severe_symptom_button")),
                    show_child_info_button=bool(result.get("show_child_info_button")),
                )
                result["assistant_message_id"] = assistant_saved["id"]
            elif needs_staff_now:
                await run_in_threadpool(chat_session_store.set_needs_staff, session_id, True)
        except chat_sessions.ChatSessionError as exc:
            log.warning("채팅 세션 AI 답변 저장 실패: %s", exc)
        # 💬 이번 턴에 직원 답변 대기(needs_staff)로 올라오면 사장님 기기로 잠금화면 푸시(이미 대기 중이어도 알림)
        if needs_staff_now:
            _notify_admin_new_inquiry(session_id, user_text)
    else:
        result["ai_auto_reply_enabled"] = ai_auto_reply_enabled
        result["quick_reply"] = is_quick_reply
    return JSONResponse(result)


async def _run_medicine_lookup(text: str) -> dict | None:
    """배달K 실시간 메뉴 기준 약 이름 조회 (Claude API 미호출 · 크레딧 0).

    약 이름 질문이 아니면 None. 배달K 조회가 실패해도 None 을 돌려줘
    기존 직원 답변 대기(staff_reply_off)로 안전하게 넘긴다.
    """
    try:
        return await run_in_threadpool(medicine_lookup.lookup_medicine_message, text, client)
    except Exception:  # noqa: BLE001 - 배달K 오류가 나도 채팅은 직원 대기로 계속
        log.exception("약 이름 조회 실패 — 직원 답변 대기로 진행")
        return None


def _medicine_lookup_response(
    lookup: dict,
    *,
    session_id: str | None = None,
    user_message_id: int | None = None,
    assistant_message_id: int | None = None,
) -> dict:
    """약 이름 조회 응답 — Claude AI 미호출 · 직원 답변 대기 아님(needs_staff=False)."""
    response = {
        "ok": True,
        "code": lookup["code"],
        "reply": lookup["reply"],
        "products": [],
        "shop": None,
        "tools_used": [],
        "configured": chat_service.is_configured(),
        "model": chat_service.model,
        "staff_takeover": False,
        "skip_ai_reply": False,
        "ai_auto_reply_enabled": False,
        "quick_reply": False,
        "show_delivery_fee_button": False,
        "show_severe_symptom_button": False,
        "show_child_info_button": False,
        "session_id": session_id,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
        "needs_staff": False,
        "medicine_lookup": True,
        "medicine_lookup_found": bool(lookup["found"]),
        "categories": lookup.get("categories") or [],
        "server_time": now_iso(),
    }
    if lookup.get("suggestions"):
        response["suggestions"] = lookup["suggestions"]
    if lookup.get("suggestion"):
        response["suggestion"] = lookup["suggestion"]
    return response


def _typo_followup_response(
    *,
    code: str,
    reply: str,
    session_id: str | None,
    user_message_id: int | None,
    assistant_message_id: int | None,
    needs_staff: bool,
    staff_takeover: bool,
    ai_auto_reply_enabled: bool,
    categories: list | None = None,
) -> dict:
    """🔎 오타 유사 약명 제안 후속 응답 — AI 미호출. '네'는 카테고리 안내 · '아니요'는 직원 연결."""
    return {
        "ok": True,
        "code": code,
        "reply": reply,
        "products": [],
        "shop": None,
        "tools_used": [],
        "configured": chat_service.is_configured(),
        "model": chat_service.model,
        "staff_takeover": staff_takeover,
        "skip_ai_reply": False,
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "quick_reply": False,
        "show_delivery_fee_button": False,
        "show_severe_symptom_button": False,
        "show_child_info_button": False,
        "session_id": session_id,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
        "needs_staff": needs_staff,
        "categories": categories or [],
        "server_time": now_iso(),
    }


def _ack_only_response(
    *,
    session_id: str | None,
    user_message_id: int | None,
    needs_staff: bool,
    staff_takeover: bool,
    ai_auto_reply_enabled: bool,
) -> dict:
    """🤫 순수 확인·감사 메시지 무응답 응답 — AI 미호출 · 자동 답변 없음 · 종 알람 없음.

    reply="" 에 no_reply/silent=True 를 함께 돌려 /chat 이 빈 말풍선 없이 조용히 넘어가게 한다.
    """
    return {
        "ok": True,
        "code": "ack_only",
        "reply": "",
        "products": [],
        "shop": None,
        "tools_used": [],
        "configured": chat_service.is_configured(),
        "model": chat_service.model,
        "staff_takeover": staff_takeover,
        "skip_ai_reply": True,
        "no_reply": True,
        "silent": True,
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "quick_reply": False,
        "show_delivery_fee_button": False,
        "show_severe_symptom_button": False,
        "show_child_info_button": False,
        "session_id": session_id,
        "user_message_id": user_message_id,
        "assistant_message_id": None,
        "needs_staff": needs_staff,
        "server_time": now_iso(),
    }


def _pre_order_closed_is_effective(session: dict | None, has_active_order: bool) -> bool:
    """🔒 주문 전 문의 닫힘이 지금 손님 입력을 실제로 막아야 하는지.

    - pre_order_closed=0 → False
    - 주문 접수로 자동 닫힘(reason='order') → False (주문 채팅·주문 종료 후 새 세션 흐름이 처리)
    - 사장님 [닫기](reason='admin' 또는 사유 없는 예전 값) → 진행 중 주문이 없으면 True
      · 이전에 배달 완료·취소된 주문이 있어도 새로 연 주문 전 문의는 제대로 닫힌다.
    """
    if not session or not session.get("pre_order_closed"):
        return False
    if str(session.get("pre_order_closed_reason") or "") == "order":
        return False
    return not has_active_order


async def _pre_order_inquiry_locked_for_customer(session_id: str) -> bool:
    """🔒 손님 /chat 세션이 닫힌 주문 전 문의인지 — 사장님 [닫기] 로 닫혔고 진행 중 주문이 없을 때만 True.

    주문이 접수된 세션(주문접수한 채팅창)은 pre_order_closed 플래그가 생겨도 새 메시지를 계속 보낼 수 있다.
    배달 완료·취소된 예전 주문이 있어도 새로 연 주문 전 문의가 [닫기]로 제대로 닫히도록 활성 주문만 본다.
    """
    session = await run_in_threadpool(chat_session_store.get_session, session_id)
    if not session or not session.get("pre_order_closed"):
        return False
    if str(session.get("pre_order_closed_reason") or "") == "order":
        return False
    try:
        has_active_order = await run_in_threadpool(order_store.has_active_order_for_session, session_id)
    except Exception:  # noqa: BLE001 - 주문 조회 실패 시 닫힘 여부를 판단할 수 없으니 막지 않는다
        log.warning("주문 전 문의의 주문 연결 조회 실패(무시)")
        return False
    return not has_active_order


def _is_connect_staff_request(payload: dict, last_user: str) -> bool:
    """[약국직원연결] 인라인 버튼 클릭 신호인지 — action/connect_staff 필드 또는 정확히 '약국직원연결' 텍스트."""
    action = payload.get("action")
    if isinstance(action, str) and action.strip().lower() == ai_chat.CONNECT_STAFF_ACTION:
        return True
    flag = payload.get("connect_staff")
    if flag is True:
        return True
    if isinstance(flag, str) and flag.strip().lower() in ("1", "true", "yes"):
        return True
    compact = re.sub(r"\s+", "", str(last_user or "")).lower()
    return compact == ai_chat.CONNECT_STAFF_BUTTON_LABEL.lower()


def _payload_has_active_order(payload: dict) -> bool:
    """요청 body 의 has_active_order(진행 중 주문 여부)가 truthy 인지 — bool·문자열('true'/'1') 모두 허용."""
    flag = payload.get("has_active_order")
    if flag is True:
        return True
    if isinstance(flag, (int, float)) and not isinstance(flag, bool):
        return flag != 0
    if isinstance(flag, str):
        return flag.strip().lower() in ("1", "true", "yes")
    return False


def _greeting_response(
    *,
    session_id: str | None,
    user_message_id: int | None,
    assistant_message_id: int | None,
    needs_staff: bool,
    staff_takeover: bool,
    ai_auto_reply_enabled: bool,
    action_buttons: list[dict] | None = None,
    message: str | None = None,
) -> dict:
    """👋 순수 인사 응답 — AI 미호출 · 직원 연결 알람 없음 · 안내 문구 + [약국직원연결] 버튼."""
    buttons = action_buttons if action_buttons is not None else [dict(b) for b in ai_chat.CONNECT_STAFF_ACTION_BUTTONS]
    return {
        "ok": True,
        "code": "greeting",
        "reply": message if message else ai_chat.GREETING_GUIDE_MESSAGE,
        "products": [],
        "shop": None,
        "tools_used": [],
        "configured": chat_service.is_configured(),
        "model": chat_service.model,
        "staff_takeover": staff_takeover,
        "skip_ai_reply": False,
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "quick_reply": False,
        "show_delivery_fee_button": False,
        "show_severe_symptom_button": False,
        "show_child_info_button": False,
        "session_id": session_id,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
        "needs_staff": needs_staff,
        "action_buttons": [dict(b) for b in buttons],
        "server_time": now_iso(),
    }


def _store_hours_response(
    hours: dict,
    *,
    session_id: str | None,
    user_message_id: int | None,
    assistant_message_id: int | None,
    needs_staff: bool,
    staff_takeover: bool,
    ai_auto_reply_enabled: bool,
    quick_reply: bool,
) -> dict:
    """🕗 영업시간·영업 여부·배달 가능 시간 자동 답변 — AI 미호출 · 새 직원 알람(needs_staff) 없음.

    지금 베트남 시간과 임시 휴무일(shop_holidays)을 반영한 shop_policy.store_hours_auto_reply 문구를 그대로 보낸다.
    """
    return {
        "ok": True,
        "code": "store_hours",
        "reply": hours.get("reply") or "",
        "products": [],
        "shop": None,
        "tools_used": [],
        "configured": chat_service.is_configured(),
        "model": chat_service.model,
        "staff_takeover": staff_takeover,
        "skip_ai_reply": False,
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "quick_reply": quick_reply,
        "show_delivery_fee_button": False,
        "show_severe_symptom_button": False,
        "show_child_info_button": False,
        "session_id": session_id,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
        "needs_staff": needs_staff,
        "store_hours_state": hours.get("state") or "",
        "server_time": now_iso(),
    }


def _staff_connect_response(
    *,
    session_id: str | None,
    user_message_id: int | None,
    assistant_message_id: int | None,
    staff_takeover: bool,
    ai_auto_reply_enabled: bool,
) -> dict:
    """👋 [약국직원연결] 버튼 클릭 응답 — AI 미호출 · needs_staff=True · 종 알람·관리자 푸시."""
    return {
        "ok": True,
        "code": "staff_connect_requested",
        "reply": ai_chat.STAFF_CONNECT_REQUESTED_MESSAGE,
        "products": [],
        "shop": None,
        "tools_used": [],
        "configured": chat_service.is_configured(),
        "model": chat_service.model,
        "staff_takeover": staff_takeover,
        "skip_ai_reply": False,
        "ai_auto_reply_enabled": ai_auto_reply_enabled,
        "quick_reply": False,
        "show_delivery_fee_button": False,
        "show_severe_symptom_button": False,
        "show_child_info_button": False,
        "session_id": session_id,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
        "needs_staff": True,
        "action_buttons": [],
        "server_time": now_iso(),
    }


def _read_ai_auto_reply_settings() -> tuple[bool, list[str]]:
    """전역 AI 자동 답변 스위치와 빠른질문 목록을 읽는다. 읽지 못해도 기본값(OFF · 기본 버튼)으로 진행."""
    try:
        settings = ai_settings_store.get()
        enabled = bool(settings.get("ai_auto_reply_enabled", ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED))
        quick = settings.get("quick_replies") or list(ai_settings.DEFAULT_QUICK_REPLIES)
        if not isinstance(quick, list):
            quick = list(ai_settings.DEFAULT_QUICK_REPLIES)
        return enabled, [str(item) for item in quick if isinstance(item, str)]
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 기본값(OFF)으로 안전하게 동작
        log.exception("AI 자동 답변 설정을 읽지 못했습니다(기본값 OFF로 진행)")
        return bool(ai_settings.DEFAULT_AI_AUTO_REPLY_ENABLED), list(ai_settings.DEFAULT_QUICK_REPLIES)


async def _read_json_object(request: Request) -> dict | None:
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return None
    return payload if isinstance(payload, dict) else None


# -- 손님 /chat 세션 API (session_id 기반 · 3초 폴링) --------------------------

@mcp.custom_route("/api/chat/session/{session_id}/messages", methods=["GET"])
async def api_chat_session_messages(request: Request) -> Response:
    """손님 /chat 3초 폴링 — after_id 이후 메시지(약국 직원 답장 포함)와 staff_takeover 상태."""
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if not session_id:
        return JSONResponse({"ok": False, "code": "invalid_session_id", "error": "session_id가 필요합니다."}, status_code=400)
    raw_after = request.query_params.get("after_id") or "0"
    try:
        after_id = max(0, int(raw_after))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "code": "invalid_after_id", "error": "after_id 형식이 올바르지 않습니다."}, status_code=400)
    # 🔔 폴링 시점마다 기사 도착 후 무응답 자동 알림음·안내(5분→7분→10분)를 1회씩 처리한다 — 먼저 처리해
    #    이번 응답에 새 안내 메시지가 바로 포함되게 한다.
    await _process_arrival_escalations()
    session = await run_in_threadpool(chat_session_store.get_session, session_id)
    items = await run_in_threadpool(chat_session_store.messages, session_id, after_id)
    # 🧹 완료된 주문으로 끝난 세션인지 알려 준다 — /chat 새 접속 시에는 이전 기록 대신 깨끗한 새 세션으로 시작하도록.
    try:
        latest_order = await run_in_threadpool(order_store.latest_order_for_session, session_id)
    except Exception:  # noqa: BLE001 - 조회 실패로 채팅을 막지 않는다
        latest_order = None
    latest_status = str((latest_order or {}).get("status") or "")
    # ✅ 주문 전 문의가 사장님 [닫기] 또는 주문 접수로 닫혔는지 — 주문이 연결된 채팅(주문접수한 채팅창)은 열린 상태로 내려준다.
    #    사장님 [닫기]는 진행 중 주문이 없을 때만 적용한다 — 이전에 완료·취소된 주문이 있어도 새 문의는 닫힌다.
    try:
        has_active_order = await run_in_threadpool(order_store.has_active_order_for_session, session_id)
    except Exception:  # noqa: BLE001 - 조회 실패로 채팅을 막지 않는다
        has_active_order = False
    pre_order_closed_effective = _pre_order_closed_is_effective(session, has_active_order)
    arrival_auto_cancelled = bool((latest_order or {}).get("arrival_auto_cancelled"))
    # 🚫 '개인사정으로 인한 주문취소' 자동 주문 차단 — 세션 플래그 또는 최신 주문 전화번호가 차단 목록에 있으면 True
    session_blocked = bool(session and session.get("customer_blocked"))
    phone_blocked = False
    if not session_blocked and latest_order:
        try:
            phone_blocked = await run_in_threadpool(order_store.is_customer_blocked, latest_order.get("phone"))
        except Exception:  # noqa: BLE001 - 차단 조회 실패로 채팅을 막지 않는다
            phone_blocked = False
    customer_blocked = bool(session_blocked or phone_blocked)
    # 🔄 10분 무응답 자동 취소 후 [재주문] 수락 — 이전 배달료의 2배 배율이 새 주문 접수 전까지 유지된다
    reorder_info = None
    if session and int(session.get("reorder_fee_multiplier") or 0) > 0 and session.get("reorder_from_order_id"):
        reorder_base_fee = int(session.get("reorder_base_fee_vnd") or 0)
        reorder_multiplier = int(session.get("reorder_fee_multiplier") or 0)
        reorder_info = {
            "active": True,
            "from_order_id": str(session.get("reorder_from_order_id") or ""),
            "previous_delivery_fee_vnd": reorder_base_fee,
            "fee_multiplier": reorder_multiplier,
            "reorder_delivery_fee_vnd": max(0, reorder_base_fee * reorder_multiplier),
        }
    return JSONResponse({
        "ok": True,
        "session_id": session_id,
        "exists": session is not None,
        "needs_staff": bool(session and session["needs_staff"]),
        "staff_takeover": bool(session and session["staff_takeover"]),
        "pre_order_closed": pre_order_closed_effective,
        "pre_order_closed_session": bool(session and session.get("pre_order_closed")),
        # 🧹 세션 종료(closed=1) — 👋 [다음에 주문할게요](leave) · 사장님 [문의 종료] · 30분 무응답 자동 종료.
        #    /chat 새 접속 시 리셋 플래그가 없어도 이전 대화·잠금 화면을 되살리지 않고 새 세션으로 시작하도록 알려 준다.
        "session_closed": bool(session and session.get("closed")),
        "latest_order_id": str((latest_order or {}).get("order_id") or ""),
        "latest_order_status": latest_status,
        "session_finished": bool(latest_order) and latest_status == "completed",
        # 🚨 10분 무응답 자동 취소 — /chat 이 페이지를 다시 열어도 전체메뉴보기·예약주문을 잠그고
        #    [약국직원연결] 말풍선·버튼을 유지할 수 있도록 알려 준다 (일반 수동 취소는 False).
        "arrival_auto_cancelled": arrival_auto_cancelled,
        "customer_blocked": customer_blocked,
        "reorder": reorder_info,
        "messages": items,
        "last_message_id": items[-1]["id"] if items else after_id,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/chat/session/{session_id}/staff-request", methods=["POST"])
async def api_chat_session_staff_request(request: Request) -> Response:
    """[약국 직원상담] — 손님 메시지·직원 연결 안내를 저장하고 needs_staff=True 로 표시.

    (예전 빠른 질문 '찾으시는 약이 없는 경우'를 직접 입력해도 같은 직원 연결로 처리한다.)"""
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if not session_id:
        return JSONResponse({"ok": False, "code": "invalid_session_id", "error": "session_id가 필요합니다."}, status_code=400)
    payload = await _read_json_object(request) or {}
    raw_text = payload.get("text")
    user_text = raw_text.strip() if isinstance(raw_text, str) and raw_text.strip() else "약국 직원상담"
    # 👋 기사 도착 후 손님이 채팅으로 직원상담을 보내도 '도착 확인'으로 인정한다 (자동 알림·취소 예고 중단)
    try:
        await run_in_threadpool(order_store.ack_arrival_by_session, session_id)
    except Exception as exc:  # noqa: BLE001 - 도착 확인 기록 실패로 상담 접수를 막지 않는다
        log.warning("도착 확인 자동 기록 실패(무시): %s", exc)
    try:
        before = await run_in_threadpool(chat_session_store.get_session, session_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("상담 세션 조회 실패(무시): %s", exc)
        before = None
    already_waiting = bool(before and before.get("needs_staff"))
    try:
        saved = await run_in_threadpool(
            chat_session_store.record_messages,
            session_id,
            [
                {"role": "user", "text": user_text, "needs_staff": True},
                {"role": "assistant", "text": ai_chat.PHARMACIST_CONNECT_MESSAGE},
            ],
        )
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    session = saved["session"] or {}
    # 💬 새 손님 문의(직원 답변 대기 전환) → 사장님 기기로 잠금화면 푸시
    if not already_waiting:
        _notify_admin_new_inquiry(session_id, user_text)
    return JSONResponse({
        "ok": True,
        "session_id": session_id,
        "needs_staff": True,
        "staff_takeover": bool(session.get("staff_takeover")),
        "messages": saved["messages"],
        "last_message_id": saved["messages"][-1]["id"] if saved["messages"] else None,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/chat/session/{session_id}/leave", methods=["POST"])
async def api_chat_session_leave(request: Request) -> Response:
    """👋 손님 [나가기] — 주문 없이 나가면 세션을 종료(closed=1)하고 '주문 종료' 안내를 돌려준다.

    안내 멘트는 세션에 assistant 메시지로 남아 /admin [종료된 문의 보기]에서도 볼 수 있다.
    나중에 손님이 /chat 에서 다시 메시지를 보내면 closed=0 으로 다시 열린다.
    """
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if not session_id:
        return JSONResponse({"ok": False, "code": "invalid_session_id", "error": "session_id가 필요합니다."}, status_code=400)
    await _read_json_object(request)  # 본문은 비어 있어도 된다
    try:
        out = await run_in_threadpool(chat_session_store.leave_session, session_id)
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    return JSONResponse({
        "ok": True,
        "session_id": session_id,
        "closed": True,
        "message": out["message"],
        "messages": out["messages"],
        "session": out["session"],
        "last_message_id": out["messages"][-1]["id"] if out["messages"] else None,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/chat/session/{session_id}/messages", methods=["POST"])
async def api_chat_session_record_messages(request: Request) -> Response:
    """손님 화면에서 서버 AI 호출 없이 표시한 메시지(예: 만 3세 미만 어린이 조제약 안내)를 세션에 기록."""
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if not session_id:
        return JSONResponse({"ok": False, "code": "invalid_session_id", "error": "session_id가 필요합니다."}, status_code=400)
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    raw_messages = payload.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        return JSONResponse({"ok": False, "code": "empty_messages", "error": "저장할 메시지가 없습니다."}, status_code=400)
    entries: list[dict[str, Any]] = []
    for raw in raw_messages:
        if not isinstance(raw, dict):
            return JSONResponse({"ok": False, "code": "invalid_message", "error": "메시지 형식이 올바르지 않습니다."}, status_code=400)
        role = raw.get("role")
        if role not in ("user", "assistant"):
            return JSONResponse({"ok": False, "code": "invalid_role", "error": "손님 메시지 role 은 user 또는 assistant 여야 합니다."}, status_code=400)
        entry: dict[str, Any] = {"role": role, "text": raw.get("text")}
        if role == "assistant":
            # 말풍선 아래 상품 카드·버튼 메타데이터(선택) — /chat 재접속 시 복원용
            products = raw.get("products")
            if products is not None:
                if not isinstance(products, list) or any(not isinstance(p, dict) for p in products):
                    return JSONResponse(
                        {"ok": False, "code": "invalid_products", "error": "products 형식이 올바르지 않습니다."},
                        status_code=400,
                    )
                entry["products"] = products[:chat_sessions.MAX_STORED_PRODUCT_CARDS]
            for flag in ("show_delivery_fee_button", "show_severe_symptom_button", "show_child_info_button"):
                entry[flag] = bool(raw.get(flag))
            # 말풍선 아래 인라인 버튼([약국직원연결] 등) 메타데이터(선택) — 형식이 틀리면 빈 목록으로 무시
            action_buttons = raw.get("action_buttons")
            if isinstance(action_buttons, list) and all(isinstance(b, dict) for b in action_buttons):
                entry["action_buttons"] = action_buttons[:chat_sessions.MAX_STORED_ACTION_BUTTONS]
        entries.append(entry)
    # 👋 기사 도착 후 손님이 채팅창에 메시지(role=user)를 남기면 '도착 확인'으로 인정한다
    if any(entry.get("role") == "user" for entry in entries):
        try:
            await run_in_threadpool(order_store.ack_arrival_by_session, session_id)
        except Exception as exc:  # noqa: BLE001 - 도착 확인 기록 실패로 메시지 저장을 막지 않는다
            log.warning("도착 확인 자동 기록 실패(무시): %s", exc)
    try:
        saved = await run_in_threadpool(chat_session_store.record_messages, session_id, entries)
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    return JSONResponse({
        "ok": True,
        "session_id": session_id,
        "messages": saved["messages"],
        "last_message_id": saved["messages"][-1]["id"] if saved["messages"] else None,
        "server_time": now_iso(),
    })


def _chat_with_owner_instructions(
    messages: list[dict[str, str]],
    cart: list[dict] | None,
    image_base64: str | None = None,
    image_media_type: str | None = None,
) -> dict:
    """매 요청마다 저장된 사장님 지침을 새로 읽어 시스템 프롬프트에 반영한다."""
    try:
        custom_instructions = ai_settings_store.get().get("custom_instructions", "")
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 기본 지침으로 상담은 계속한다
        log.exception("AI 답변 설정을 읽지 못했습니다(기본 지침으로 진행)")
        custom_instructions = ""
    return chat_service.chat(
        messages,
        cart,
        custom_instructions=custom_instructions,
        image_base64=image_base64,
        image_media_type=image_media_type,
    )


@mcp.custom_route("/api/orders", methods=["POST"])
async def api_create_order(request: Request) -> Response:
    """고객 주문 접수 → SQLite 저장, 주문번호 + order_token 반환.

    영업·배달 가능 시간(베트남 시간 월~토 08:00~21:40 · 일요일 정기휴무 · 📅 임시 휴무일) 외에는
    주문을 생성하지 않고 400 closed_hours 를 돌려준다. 📅 예약주문 일시(scheduled_for)가 지정된
    예약주문도 지금 영업·배달 가능 시간 안일 때만 접수하며, 예약 날짜가 임시 휴무일이면
    400 holiday_closed 로 거절한다.
    """
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    try:
        clean = orders.validate_order_payload(payload)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message, "message": exc.message}, status_code=exc.status_code)
    # 📅 임시 휴무일 — 오늘(베트남 현지 날짜)이 임시 휴무일이면 사유와 함께 주문·예약주문을 거절한다.
    try:
        holidays = await run_in_threadpool(order_store.list_shop_holidays)
    except Exception:  # noqa: BLE001 - 휴무일 조회 실패로 정상 주문을 막지 않는다
        log.warning("임시 휴무일 조회 실패(무시)")
        holidays = []
    today_holiday = shop_policy.get_custom_holiday(shop_policy.vn_today_str(), holidays)

    # 일반 주문·📅 예약주문(scheduled_for) 모두 지금 영업·배달 가능 시간 안일 때만 접수한다.
    if not is_shop_open():
        if today_holiday is not None:
            holiday_message = shop_policy.custom_holiday_message(today_holiday["reason"])
            return JSONResponse(
                {
                    "ok": False,
                    "code": shop_policy.CLOSED_HOURS_CODE,
                    "message": holiday_message,
                    "error": holiday_message,
                    "reason": today_holiday["reason"],
                    "holiday_date": today_holiday["date"],
                    "is_custom_holiday": True,
                    "holiday_reason": today_holiday["reason"],
                    "business_hours_label": shop_policy.BUSINESS_HOURS_LABEL,
                    "delivery_hours_label": shop_policy.DELIVERY_HOURS_LABEL,
                    "business_hours_full_label": shop_policy.BUSINESS_HOURS_FULL_LABEL,
                    "is_open": False,
                    "is_delivery_open": False,
                },
                status_code=400,
            )
        return JSONResponse(
            {
                "ok": False,
                "code": shop_policy.CLOSED_HOURS_CODE,
                "message": shop_policy.CLOSED_HOURS_MESSAGE,
                "error": shop_policy.CLOSED_HOURS_MESSAGE,
                "business_hours_label": shop_policy.BUSINESS_HOURS_LABEL,
                "delivery_hours_label": shop_policy.DELIVERY_HOURS_LABEL,
                "business_hours_full_label": shop_policy.BUSINESS_HOURS_FULL_LABEL,
                "is_open": False,
                "is_delivery_open": False,
            },
            status_code=400,
        )

    # 📅 예약 날짜(scheduled_for · 포장 방문예약 visit_time)가 임시 휴무일이면 해당 예약주문도 거절한다.
    reserved_at = str(clean.get("scheduled_for") or clean.get("visit_time") or "").strip()
    reserved_date = reserved_at[:10]
    if reserved_date:
        reserved_holiday = shop_policy.get_custom_holiday(reserved_date, holidays)
        if reserved_holiday is not None:
            holiday_message = shop_policy.custom_holiday_schedule_message(
                reserved_date, reserved_holiday["reason"]
            )
            return JSONResponse(
                {
                    "ok": False,
                    "code": shop_policy.CUSTOM_HOLIDAY_CODE,
                    "message": holiday_message,
                    "error": holiday_message,
                    "date": reserved_date,
                    "holiday_date": reserved_date,
                    "is_custom_holiday": True,
                    "holiday_reason": reserved_holiday["reason"],
                },
                status_code=400,
            )

    # 🚫 주문 차단 리스트에 있는 전화번호(하이픈·+84 변형 포함)는 재주문을 받지 않는다.
    try:
        blocked = await run_in_threadpool(order_store.is_customer_blocked, clean.get("phone"))
    except Exception as exc:  # noqa: BLE001 - 차단 조회 실패로 정상 주문을 막지 않는다
        log.warning("주문 차단 여부 조회 실패(무시): %s", exc)
        blocked = False
    if blocked:
        return _blocked_customer_response()

    # 🚫 세션 단위 자동 주문 차단('개인사정으로 인한 주문취소' → [다음에 주문할게요]) — 전화번호를 아직 몰라도 차단된 세션이면 거절
    blocked_session_sid = str(clean.get("session_id") or "").strip()
    if blocked_session_sid:
        try:
            blocked_session = await run_in_threadpool(chat_session_store.get_session, blocked_session_sid)
        except Exception as exc:  # noqa: BLE001 - 차단 조회 실패로 정상 주문을 막지 않는다
            log.warning("세션 차단 여부 조회 실패(무시): %s", exc)
            blocked_session = None
        if blocked_session and blocked_session.get("customer_blocked"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "customer_blocked",
                    "error": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                    "message": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                    "customer_blocked": True,
                },
                status_code=403,
            )

    allowed, retry_after = order_limiter.allow(_client_ip(request))
    if not allowed:
        return JSONResponse(
            {"ok": False, "code": "rate_limited", "error": "주문 요청이 너무 많아요. 잠시 후 다시 시도해 주세요."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    # 우리약국 자체 주문 정책: 배달비는 도로거리 2.5km 이내 무료, 지정 구역 안이면서 500,000동 이상 무료,
    # 그 외는 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동.
    # 지정 무료구역 안에서 500,000동 미만이면 최대 100,000동 상한 적용(구역 밖은 상한 없음),
    # 빈홈 그랜드파크(Vinhomes Grand Park) 일대는 주문금액과 관계없이 정액 80,000동.
    # 손님이 지도 핀/지오코딩 좌표(delivery_lat·delivery_lng)를 보내면
    # 서버가 다시 계산해 검증한 값으로 저장한다. (좌표가 없으면 계산할 수 없으므로 0동, 클라이언트가 보낸 값은 믿지 않는다)
    delivery_fee_vnd = 0
    delivery_info: dict | None = None
    is_pickup_order = clean.get("order_type") == orders.ORDER_TYPE_PICKUP
    coords = None if is_pickup_order else delivery_fee.parse_coords(payload.get("delivery_lat"), payload.get("delivery_lng"))
    if coords is not None:
        try:
            zones = await run_in_threadpool(delivery_zones_store.get)
        except Exception:  # noqa: BLE001 - 구역을 못 읽어도 2.5km 규칙으로는 계산한다
            log.exception("배달 지정 구역을 읽지 못했습니다(기본 규칙으로 계산)")
            zones = []
        road = await run_in_threadpool(delivery_fee.get_road_distance_info, coords[0], coords[1])
        calc = delivery_fee.calculate_delivery_fee(
            coords[0], coords[1], clean["subtotal_vnd"], zones,
            distance_km=road["distance_km"],
            distance_source=road["source"],
            straight_distance_km=road["straight_distance_km"],
        )
        delivery_fee_vnd = int(calc["delivery_fee_vnd"])
        delivery_info = {
            "lat": round(coords[0], 6),
            "lng": round(coords[1], 6),
            "distance_km": calc["distance_km"],
            "reason": calc["reason"],
        }
    # 포장·방문예약 주문은 배달비 0동 (좌표가 와도 무시한다).
    if is_pickup_order:
        delivery_fee_vnd = 0
        delivery_info = None
    # 최소 주문금액 100,000동은 🚚 배달 주문(delivery)에만 적용한다.
    # 🛍️ 포장·방문예약(pickup) 주문은 금액 제한 없이 정상 접수(201)한다.
    min_order = shop_policy.min_order_vnd(clean.get("order_type"))
    if clean["subtotal_vnd"] < min_order:
        shortfall = min_order - clean["subtotal_vnd"]
        return JSONResponse(
            {
                "ok": False,
                "code": "min_order",
                "error": f"최소 주문금액은 {shop_policy.MIN_ORDER_TEXT}입니다. 현재 {clean['subtotal_vnd']:,}동으로 {shortfall:,}동 부족해요.",
            },
            status_code=400,
        )

    # 🔄 10분 무응답 자동 취소 후 [재주문] 수락 — 이전 주문 배달료의 2배(예: 80,000동 → 160,000동)를 적용하고,
    #    주문이 접수되면 세션의 재주문 배율을 소비(초기화)한다.
    reorder_applied = False
    if not is_pickup_order and blocked_session_sid:
        try:
            reorder_session = await run_in_threadpool(chat_session_store.get_session, blocked_session_sid)
        except Exception as exc:  # noqa: BLE001 - 조회 실패로 정상 주문을 막지 않는다
            log.warning("재주문 배달료 조회 실패(무시): %s", exc)
            reorder_session = None
        reorder_multiplier = int((reorder_session or {}).get("reorder_fee_multiplier") or 0)
        reorder_base_fee = int((reorder_session or {}).get("reorder_base_fee_vnd") or 0)
        if reorder_multiplier > 0 and (reorder_session or {}).get("reorder_from_order_id"):
            delivery_fee_vnd = max(0, reorder_base_fee * reorder_multiplier)
            delivery_info = dict(delivery_info or {})
            delivery_info["reason"] = (
                f"자동 취소 재주문 배달료 {reorder_multiplier}배 "
                f"({reorder_base_fee:,}동 → {delivery_fee_vnd:,}동)"
            )
            reorder_applied = True

    order, token = await run_in_threadpool(order_store.create_order, clean, delivery_fee_vnd, delivery_info)
    # 주문에 /chat 세션(session_id)이 연결되어 있으면 채팅 세션을 미리 만들어 둔다.
    # → 손님이 채팅을 한 번도 안 보내고 바로 주문했어도 /admin 주문 카드 [💬 손님 채팅]에서 바로 답장할 수 있다.
    order_session_id = clean.get("session_id") or ""
    if order_session_id:
        try:
            await run_in_threadpool(chat_session_store.ensure_session, order_session_id)
        except Exception as exc:  # noqa: BLE001 - 채팅 세션 연결 실패로 주문을 막지 않는다
            log.warning("주문의 채팅 세션 연결 실패(무시): %s", exc)
        # 🔄 재주문 배달료 배율은 이 주문으로 소비됐다 — 다음 주문부터는 정상 배달료로 계산된다
        if reorder_applied:
            try:
                await run_in_threadpool(chat_session_store.clear_auto_cancel_reorder, order_session_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("재주문 배달료 상태 초기화 실패(무시): %s", exc)
        # 🛒 문의 후 주문 접수한 손님 — 주문 전 문의 자동 닫기(needs_staff=0 · unread=0 · pre_order_closed=1).
        #    기록은 보존되고, 손님은 이제 주문접수한 채팅창(주문 연결 세션)에서 계속 메시지를 보낼 수 있다.
        try:
            await run_in_threadpool(chat_session_store.auto_close_pre_order_inquiry, order_session_id)
        except Exception as exc:  # noqa: BLE001 - 문의 자동 닫기 실패로 주문을 막지 않는다
            log.warning("주문 접수로 인한 주문 전 문의 자동 닫기 실패(무시): %s", exc)
    # ✅ 주문 접수 안내 말풍선은 주문당 딱 1개 — 세션이 있으면 지금 1회 저장하고 응답의 chat_notice 로 돌려준다.
    #    예약주문(scheduled_for)이면 "📅 예약주문되었습니다. · 주문번호 … / 예약 일시: …",
    #    일반 주문이면 "✅ 주문접수되었습니다. · 주문번호 …".
    #    계좌이체 캡쳐본 안내는 접수 시점이 아니라 사장님이 '준비 중'으로 바꿀 때 따로 보낸다(_send_preparing_notice).
    chat_notice = None
    if order_session_id:
        try:
            chat_notice = await run_in_threadpool(
                chat_session_store.append_message,
                order_session_id,
                "assistant",
                orders.order_received_chat_notice(order.get("order_id"), order.get("scheduled_for")),
            )
        except Exception as exc:  # noqa: BLE001 - 채팅 안내 저장 실패로 주문을 막지 않는다
            log.warning("주문 접수 채팅 안내 저장 실패(무시): %s", exc)
    if telegram_configured():
        try:
            await run_in_threadpool(send_telegram, new_order_message(order))
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram 알림 전송 실패(무시): %s", exc)
    # 📲 잠금화면 Web Push — 새 주문 접수 알림 (VAPID 키 있을 때만, 백그라운드)
    _notify_admin_new_order(order)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "order_token": token,
            "order": _public_order(order),
            "chat_notice": chat_notice,
        },
        status_code=201,
    )


@mcp.custom_route("/api/orders/lookup", methods=["POST", "GET"])
async def api_order_lookup(request: Request) -> Response:
    """📋 내 주문 찾기 — 전화번호(정규화 비교)로 최근 진행 중 주문(없으면 최근 24시간 내 완료)을 찾는다.

    POST {"phone": "..."} 또는 GET ?phone=... · 입력한 전화번호가 정확히 일치하는 주문만 돌려준다.
    응답: order_id + tracking_token(주문 진행 상태 조회용) + 최소 요약.
    """
    phone = ""
    if request.method == "POST":
        payload = await _read_json_object(request)
        if payload is None:
            return JSONResponse(
                {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400
            )
        phone = str(payload.get("phone") or "")
    else:
        phone = str(request.query_params.get("phone") or "")
    phone_key = orders.normalize_phone_key(phone)
    if len(phone_key) < 8:
        return JSONResponse(
            {
                "ok": False,
                "code": "invalid_phone",
                "error": "전화번호를 정확히 입력해 주세요. (예: +84 366 551 106)",
                "message": "전화번호를 정확히 입력해 주세요. (예: +84 366 551 106)",
            },
            status_code=400,
        )
    allowed, retry_after = order_lookup_limiter.allow(_client_ip(request))
    if not allowed:
        return JSONResponse(
            {"ok": False, "code": "rate_limited", "error": "요청이 너무 많아요. 잠시 후 다시 시도해 주세요."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    found = await run_in_threadpool(order_store.find_order_by_phone, phone)
    if found is None:
        return JSONResponse(
            {
                "ok": False,
                "code": "not_found",
                "error": "이 전화번호로 최근 주문을 찾지 못했어요. 전화번호를 확인해 주세요.",
                "message": "이 전화번호로 최근 주문을 찾지 못했어요. 전화번호를 확인해 주세요.",
            },
            status_code=404,
        )
    order, tracking_token = found
    order_id = order["order_id"]
    return JSONResponse({
        "ok": True,
        "order_id": order_id,
        "tracking_token": tracking_token,
        "track_path": f"/chat?order={order_id}&token={tracking_token}",
        "summary": _lookup_summary(order),
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/orders/{order_id}", methods=["GET"])
async def api_get_order(request: Request) -> Response:
    """고객이 주문번호 + 토큰으로 진행 상태를 5초마다 확인한다."""
    order_id = request.path_params.get("order_id", "")
    token = request.query_params.get("token", "")
    order = order_store.get_order(order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    # 🔔 기사 도착 후 무응답 자동 알림음·안내(5분→7분→10분) — 이 주문에서 도래한 단계를 1회씩 처리
    await _process_arrival_escalations(order_id)
    order = order_store.get_order(order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    return JSONResponse(
        {"ok": True, "order": _public_order(order), "server_time": now_iso()},
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/push/config", methods=["GET"])
async def api_push_config(request: Request) -> Response:
    """📲 손님 잠금화면 푸시 공개 설정 — VAPID 공개키만 내려 준다 (비밀키는 절대 노출하지 않는다).

    응답: {ok: true, configured: bool, public_key: str} — configured=false 면 public_key 는 빈 문자열.
    """
    configured = web_push.is_configured()
    return JSONResponse(
        {
            "ok": True,
            "configured": configured,
            "public_key": web_push.vapid_public_key() if configured else "",
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/orders/{order_id}/push/subscribe", methods=["POST"])
async def api_order_push_subscribe(request: Request) -> Response:
    """📲 손님 기기의 주문 진행 Web Push 구독 저장 — {token, endpoint, keys: {p256dh, auth}}.

    주문 생성 시 받은 order_token 이 일치해야만 저장할 수 있다 (없거나 틀리면 404).
    응답: {ok: true, order_id, subscription, subscription_count}
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400
        )
    token = str(payload.get("token") or "").strip() or request.query_params.get("token", "")
    order = await run_in_threadpool(order_store.get_order, order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    endpoint, p256dh, auth = _push_subscription_payload(payload)
    try:
        saved = await run_in_threadpool(
            order_store.save_order_push_subscription,
            order_id,
            endpoint,
            p256dh,
            auth,
            request.headers.get("user-agent", ""),
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    subscriptions = await run_in_threadpool(order_store.list_order_push_subscriptions, order_id)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "subscription": saved,
            "subscription_count": len(subscriptions),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/orders/{order_id}/push/test", methods=["POST"])
async def api_order_push_test(request: Request) -> Response:
    """🔔 손님 알림 소리 테스트 — 이 주문에 등록된 손님 Web Push 구독으로 테스트 알림 1건 발송.

    입력: {token} (또는 ?token=...). 주문 생성 시 받은 order_token 이 일치해야만 발송할 수 있다
    (없거나 틀리면 subscribe 와 동일하게 404, 본문이 JSON 객체가 아니면 400).
    응답: {ok: true, order_id, sent, failed, removed, subscriptions, server_time}
    — VAPID 키가 없으면 보낼 수 없으므로 sent=0 으로 조용히 반환한다(프론트는 로컬 알림 폴백 시도).
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400
        )
    token = str(payload.get("token") or "").strip() or request.query_params.get("token", "")
    order = await run_in_threadpool(order_store.get_order, order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    summary = await run_in_threadpool(
        lambda: web_push.send_order_push(
            order_store,
            order_id,
            "🔔 우리약국 알림 테스트",
            "이 알림이 소리와 함께 보이면 준비 완료입니다!",
            "/chat",
            "woori-test-" + order_id,
            background=False,
        )
    )
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "sent": int(summary.get("sent") or 0),
            "failed": int(summary.get("failed") or 0),
            "removed": int(summary.get("removed") or 0),
            "subscriptions": int(summary.get("subscriptions") or 0),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/orders/{order_id}/ack-arrival", methods=["POST"])
async def api_ack_arrival(request: Request) -> Response:
    """📍 손님 도착 위치 확인 — '주문장소가 맞습니다'(confirmed) / '주문 장소가 아니에요'(wrong).

    입력: {token, choice?} (choice/status 생략 시 기존 호환 'confirmed') 또는 ?token=...
    두 선택 모두 손님 응답이므로 customer_arrival_ack_at 을 기록하고(10분 무응답 자동 취소 방지),
    선택에 따라 arrival_location_status · arrival_location_responded_at 저장 + 손님 채팅에 안내 말풍선 1개.
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request) or {}
    token = payload.get("token")
    if token is None:
        token = request.query_params.get("token", "")
    raw_choice = payload.get("choice")
    if raw_choice is None:
        raw_choice = payload.get("status")
    try:
        order, changed = await run_in_threadpool(order_store.ack_arrival, order_id, token, raw_choice)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message, "message": exc.message},
            status_code=exc.status_code,
        )
    choice_value = str(order.get("arrival_location_status") or "").strip() or orders.ARRIVAL_LOCATION_CONFIRMED
    chat_notice_sent = False
    if changed:
        chat_notice_sent = await _send_arrival_location_chat_notice(order, choice_value)
    return JSONResponse({
        "ok": True,
        "order_id": order["order_id"],
        "changed": changed,
        "choice": choice_value,
        "customer_arrival_ack_at": order.get("customer_arrival_ack_at", ""),
        "arrival_location_status": order.get("arrival_location_status", ""),
        "arrival_location_responded_at": order.get("arrival_location_responded_at", ""),
        # 🗑 '주문 장소가 아니에요' — 틀린 위치의 도착 사진을 자동 삭제했다(사진이 있었으면 True 성격)
        "arrival_photos_deleted": bool(choice_value == orders.ARRIVAL_LOCATION_WRONG and changed),
        "arrival_round": int(order.get("arrival_round") or 0),
        "chat_notice_sent": chat_notice_sent,
        "arrival_elapsed_seconds": order.get("arrival_elapsed_seconds"),
        "arrival_unanswered_5m": bool(order.get("arrival_unanswered_5m")),
        "order": _public_order(order),
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/orders/{order_id}/auto-cancel-reorder", methods=["POST"])
async def api_orders_auto_cancel_reorder(request: Request) -> Response:
    """🔄 10분 무응답 자동 취소된 주문의 [재주문] — 이전 배달료의 2배를 세션에 저장하고 안내 말풍선을 남긴다.

    입력: {session_id} — 그 주문의 session_id 와 일치해야 한다.
    - 이전 주문의 delivery_fee_vnd × 2 (예: 80,000동 → 160,000동) 를 재주문 배달료로 안내하고
      세션에 배율(2)을 저장한다. 새 주문이 접수되면 POST /api/orders 가 그 배율을 적용하고 초기화한다.
    응답: {ok, order_id, changed, reorder: {active, from_order_id, previous_delivery_fee_vnd,
           fee_multiplier, reorder_delivery_fee_vnd}, message, chat_message}
    """
    order_id = str(request.path_params.get("order_id") or "").strip()
    payload = await _read_json_object(request) or {}
    try:
        session_id = chat_sessions.normalize_session_id(payload.get("session_id"))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if not session_id:
        return JSONResponse(
            {"ok": False, "code": "invalid_session_id", "error": "session_id가 필요합니다."}, status_code=400
        )
    order = await run_in_threadpool(order_store.get_order, order_id)
    if order is None:
        return JSONResponse({"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다."}, status_code=404)
    if str(order.get("session_id") or "") != session_id:
        return JSONResponse(
            {"ok": False, "code": "forbidden", "error": "이 주문의 채팅 세션이 아닙니다."}, status_code=403
        )
    if not order.get("arrival_auto_cancelled"):
        return JSONResponse(
            {
                "ok": False,
                "code": "not_auto_cancelled",
                "error": "10분 무응답 자동 취소된 주문만 재주문할 수 있습니다.",
                "message": "10분 무응답 자동 취소된 주문만 재주문할 수 있습니다.",
            },
            status_code=409,
        )
    # 🚫 차단된 손님은 재주문 안내를 받을 수 없다
    try:
        session_row = await run_in_threadpool(chat_session_store.get_session, session_id)
    except Exception:  # noqa: BLE001
        session_row = None
    blocked = bool(session_row and session_row.get("customer_blocked"))
    if not blocked:
        try:
            blocked = await run_in_threadpool(order_store.is_customer_blocked, order.get("phone"))
        except Exception:  # noqa: BLE001
            blocked = False
    if blocked:
        return JSONResponse(
            {
                "ok": False,
                "code": "customer_blocked",
                "error": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                "message": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
                "customer_blocked": True,
            },
            status_code=403,
        )
    base_fee = max(0, int(order.get("delivery_fee_vnd") or 0))
    multiplier = orders.AUTO_CANCEL_REORDER_FEE_MULTIPLIER
    reorder_fee = base_fee * multiplier if base_fee > 0 else 0
    message = orders.auto_cancel_reorder_chat_message(base_fee, multiplier)
    try:
        session_after, changed = await run_in_threadpool(
            chat_session_store.accept_auto_cancel_reorder, session_id, order_id, base_fee, multiplier
        )
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    chat_message = None
    if changed:
        try:
            chat_message = await run_in_threadpool(
                chat_session_store.append_message, session_id, "assistant", message
            )
        except Exception as exc:  # noqa: BLE001 - 안내 저장 실패로 재주문 수락을 막지 않는다
            log.warning("재주문 안내 채팅 저장 실패(무시): %s", exc)
    return JSONResponse({
        "ok": True,
        "order_id": order_id,
        "changed": changed,
        "reorder": {
            "active": True,
            "from_order_id": order_id,
            "previous_delivery_fee_vnd": base_fee,
            "fee_multiplier": multiplier,
            "reorder_delivery_fee_vnd": reorder_fee,
        },
        "message": message,
        "chat_message": chat_message,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/orders/{order_id}/auto-cancel-decline", methods=["POST"])
async def api_orders_auto_cancel_decline(request: Request) -> Response:
    """👋 10분 무응답 자동 취소된 주문의 [다음에 주문할게요] — '개인사정으로 인한 주문취소' 자동 주문 차단.

    입력: {session_id} — 그 주문의 session_id 와 일치해야 한다.
    - 손님 전화번호를 blocked_customers 에 사유 '개인사정으로 인한 주문취소 (10분 무응답 자동취소)' 로 차단하고
      세션(customer_blocked)도 차단 상태로 표시한다 (다시 열어도 모든 버튼 비활성화).
    - 안내 말풍선: "개인사정으로 인한 주문취소시 더이상 우리약국에서 주문할수 없습니다"
    """
    order_id = str(request.path_params.get("order_id") or "").strip()
    payload = await _read_json_object(request) or {}
    try:
        session_id = chat_sessions.normalize_session_id(payload.get("session_id"))
    except chat_sessions.ChatSessionError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if not session_id:
        return JSONResponse(
            {"ok": False, "code": "invalid_session_id", "error": "session_id가 필요합니다."}, status_code=400
        )
    order = await run_in_threadpool(order_store.get_order, order_id)
    if order is None:
        return JSONResponse({"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다."}, status_code=404)
    if str(order.get("session_id") or "") != session_id:
        return JSONResponse(
            {"ok": False, "code": "forbidden", "error": "이 주문의 채팅 세션이 아닙니다."}, status_code=403
        )
    if not order.get("arrival_auto_cancelled"):
        return JSONResponse(
            {
                "ok": False,
                "code": "not_auto_cancelled",
                "error": "10분 무응답 자동 취소된 주문에서만 주문 차단을 선택할 수 있습니다.",
                "message": "10분 무응답 자동 취소된 주문에서만 주문 차단을 선택할 수 있습니다.",
            },
            status_code=409,
        )
    try:
        blocked_customer, _created = await run_in_threadpool(
            order_store.add_blocked_customer,
            str(order.get("customer_name") or "손님"),
            str(order.get("phone") or ""),
            orders.AUTO_CANCEL_DECLINE_BLOCK_REASON,
            order_id,
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    try:
        await run_in_threadpool(chat_session_store.ensure_session, session_id)
        await run_in_threadpool(
            chat_session_store.set_customer_blocked,
            session_id,
            True,
            reason=orders.AUTO_CANCEL_DECLINE_BLOCK_REASON,
        )
    except Exception as exc:  # noqa: BLE001 - 세션 차단 표시 실패로 차단 자체를 막지 않는다
        log.warning("세션 차단 표시 실패(무시): %s", exc)
    chat_message = None
    try:
        chat_message = await run_in_threadpool(
            chat_session_store.append_message, session_id, "assistant", orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("주문 차단 안내 저장 실패(무시): %s", exc)
    return JSONResponse({
        "ok": True,
        "order_id": order_id,
        "customer_blocked": True,
        "message": orders.AUTO_CANCEL_DECLINE_BLOCK_MESSAGE,
        "blocked_customer": blocked_customer,
        "chat_message": chat_message,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/orders/{order_id}/start-add-items", methods=["POST"])
async def api_start_add_order_items(request: Request) -> Response:
    """🕒 '추가 약 구매' 버튼을 누른 순간 — 고르는 동안(유예 5분)에는 10분 창이 지나도 계속 주문할 수 있게 마감을 연장한다.

    입력: {token} (또는 ?token=...). token 은 주문 생성 시 받은 order_token.
    접수 대기(pending)·준비 중(preparing)이고 현재 마감이 아직 남아 있을 때만 허용 —
    이미 배달 출발·포장 완료·완료·취소 상태면 409 invalid_status_transition, 이미 마감했으면 409 add_window_expired.
    응답: {ok: true, grace_until, remaining_seconds, order: _public_order(order)}
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request) or {}
    token = str(payload.get("token") or "").strip() or request.query_params.get("token", "")
    order = await run_in_threadpool(order_store.get_order, order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    # 🚫 주문 차단된 전화번호의 주문에는 약을 추가할 수 없다.
    try:
        blocked = await run_in_threadpool(order_store.is_customer_blocked, order.get("phone"))
    except Exception as exc:  # noqa: BLE001
        log.warning("주문 차단 여부 조회 실패(무시): %s", exc)
        blocked = False
    if blocked:
        return _blocked_customer_response()
    try:
        out = await run_in_threadpool(order_store.start_add_items, order_id, token)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message, "message": exc.message},
            status_code=exc.status_code,
        )
    updated = out["order"]
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "grace_until": out["grace_until"],
            "remaining_seconds": out["remaining_seconds"],
            "order": _public_order(updated),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/orders/{order_id}/close-add-items", methods=["POST"])
async def api_close_add_order_items(request: Request) -> Response:
    """✕ 추가 약 구매 종료 — 구매를 마쳤거나(add-items 성공) 구매하지 않고 메뉴/장바구니에서 나올 때 add_items_closed=1 로 기록한다.

    입력: {token} (또는 ?token=...). token 은 주문 생성 시 받은 order_token.
    이후 add_items·start_add_items 는 409 add_items_closed 로 차단된다. 응답: {ok: true, add_items_closed: true, order: _public_order(order)}
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request) or {}
    token = str(payload.get("token") or "").strip() or request.query_params.get("token", "")
    order = await run_in_threadpool(order_store.get_order, order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    try:
        blocked = await run_in_threadpool(order_store.is_customer_blocked, order.get("phone"))
    except Exception as exc:  # noqa: BLE001
        log.warning("주문 차단 여부 조회 실패(무시): %s", exc)
        blocked = False
    if blocked:
        return _blocked_customer_response()
    try:
        updated = await run_in_threadpool(order_store.close_add_items, order_id, token)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message, "message": exc.message},
            status_code=exc.status_code,
        )
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "add_items_closed": True,
            "order": _public_order(updated),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/orders/{order_id}/add-items", methods=["POST"])
async def api_add_order_items(request: Request) -> Response:
    """➕ 약 추가 — 주문 후 10분 이내에 기존 주문에 약을 합산하고 배달비를 자동 재계산한다.

    입력: {token, items}. token 은 주문 생성 시 받은 order_token (다른 주문 무단 추가 방지).
    기존 주문의 수령 방식(pickup/delivery)·좌표·거리·구역을 그대로 써서 합산 금액 기준 배달비를 다시 계산한다.
    """
    order_id = request.path_params.get("order_id", "")
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    token = str(payload.get("token") or "").strip() or request.query_params.get("token", "")
    order = await run_in_threadpool(order_store.get_order, order_id, token=token)
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다. 주문번호와 토큰을 확인해 주세요."},
            status_code=404,
        )
    # 🚫 주문 차단된 전화번호의 주문에는 약을 추가할 수 없다.
    try:
        blocked = await run_in_threadpool(order_store.is_customer_blocked, order.get("phone"))
    except Exception as exc:  # noqa: BLE001
        log.warning("주문 차단 여부 조회 실패(무시): %s", exc)
        blocked = False
    if blocked:
        return _blocked_customer_response()
    try:
        clean = orders.validate_add_items_payload(payload)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message, "message": exc.message}, status_code=exc.status_code)

    # 새 합산 금액 기준으로 기존 주문의 배달 위치·거리·구역을 그대로 써서 배달비를 다시 계산한다.
    previous_subtotal = int(order["subtotal_vnd"])
    previous_fee = int(order["delivery_fee_vnd"])
    combined_subtotal = previous_subtotal + clean["added_subtotal_vnd"]
    is_pickup_order = order.get("order_type") == orders.ORDER_TYPE_PICKUP
    new_fee = 0
    delivery_info: dict = {}
    free_delivery_applied = False
    if is_pickup_order:
        new_fee = 0
        delivery_info = {"reason": order.get("delivery_fee_reason") or ""}
        delivery_fee_note = "포장·방문예약 주문 · 배달비 0동"
    else:
        coords = delivery_fee.parse_coords(order.get("delivery_lat"), order.get("delivery_lng"))
        if coords is None:
            # 배달 좌표가 없는 주문(구 주문 등)은 배달비를 다시 계산할 수 없어 주문 당시 값을 유지한다.
            new_fee = previous_fee
            delivery_info = {"reason": order.get("delivery_fee_reason") or ""}
            delivery_fee_note = "배달 위치 정보가 없어 주문 당시 배달비를 그대로 유지했어요."
        else:
            try:
                zones = await run_in_threadpool(delivery_zones_store.get)
            except Exception:  # noqa: BLE001 - 구역을 못 읽어도 2.5km 규칙으로는 계산한다
                log.exception("배달 지정 구역을 읽지 못했습니다(기본 규칙으로 계산)")
                zones = []
            stored_distance = order.get("delivery_distance_km")
            try:
                distance_km = float(stored_distance) if stored_distance is not None else None
            except (TypeError, ValueError):
                distance_km = None
            straight_km = None
            if distance_km is not None:
                distance_source = "road"   # 주문 당시 저장한 도로거리(또는 추정 도로거리)를 그대로 사용한다.
            else:
                road = await run_in_threadpool(delivery_fee.get_road_distance_info, coords[0], coords[1])
                distance_km = road["distance_km"]
                distance_source = road["source"]
                straight_km = road["straight_distance_km"]
            calc = delivery_fee.calculate_delivery_fee(
                coords[0], coords[1], combined_subtotal, zones,
                distance_km=distance_km,
                distance_source=distance_source,
                straight_distance_km=straight_km,
            )
            new_fee = int(calc["delivery_fee_vnd"])
            free_delivery_applied = bool(
                new_fee == 0 and (
                    calc.get("zone_free_applied")
                    or calc.get("in_free_radius")
                    or calc.get("sunrise_complex_free_applied")
                )
            )
            delivery_info = {"reason": calc["reason"], "distance_km": calc["distance_km"]}
            delivery_fee_note = calc["reason"]

    try:
        updated, breakdown = await run_in_threadpool(
            order_store.add_items,
            order_id,
            token,
            clean["items"],
            delivery_fee_vnd=new_fee,
            delivery=delivery_info,
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message, "message": exc.message}, status_code=exc.status_code)
    breakdown.update({"free_delivery_applied": free_delivery_applied, "delivery_fee_note": delivery_fee_note})
    # 💳 계좌이체(bank_transfer) 주문이면 약 추가 완료 안내(재계산 금액)에 베트남 계좌·한국 계좌를 함께 안내한다.
    # 💵 만나서 현금결제(cash) 주문이면 "배달기사한테 주시면 됩니다" 안내를 붙이고 계좌 안내는 넣지 않는다.
    payment_method = str(updated.get("payment_method") or order.get("payment_method") or "").strip()
    bank_account_notice = orders.add_items_bank_account_notice(payment_method)
    payment_notice = orders.add_items_payment_notice(payment_method)
    completion_text = orders.add_items_chat_message(
        updated.get("order_id") or order_id,
        breakdown,
        payment_notice,
        is_pickup=updated.get("order_type") == orders.ORDER_TYPE_PICKUP,
    )
    # 완료 말풍선과 같은 문구를 주문에 연결된 채팅 세션에도 저장한다(/admin 채팅 내역·재접속 시 복원).
    chat_notice = None
    add_session_id = str(updated.get("session_id") or order.get("session_id") or "").strip()
    if add_session_id:
        try:
            chat_notice = await run_in_threadpool(
                chat_session_store.append_message,
                add_session_id,
                "assistant",
                completion_text,
            )
        except Exception as exc:  # noqa: BLE001 - 채팅 안내 저장 실패로 약 추가를 막지 않는다
            log.warning("약 추가 완료 채팅 안내 저장 실패(무시): %s", exc)
    return JSONResponse(
        {
            "ok": True,
            "order": _public_order(updated),
            "breakdown": breakdown,
            "payment_method": payment_method,
            "bank_account_notice": bank_account_notice,
            "payment_notice": payment_notice,
            "chat_notice": chat_notice,
            "server_time": now_iso(),
        }
    )


# -- 기사님 실시간 위치 공유 (기사님 전용 모바일 페이지 · API) -----------------

@mcp.custom_route("/driver/{order_id}", methods=["GET"])
async def driver_page(request: Request) -> Response:
    """기사님 전용 모바일 위치 공유 페이지 (토큰 검증은 페이지가 /api/driver/{order_id} 로 한다)."""
    return HTMLResponse(
        _read_web("driver.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
    )


@mcp.custom_route("/api/driver/{order_id}", methods=["GET"])
async def api_driver_order(request: Request) -> Response:
    """기사님 화면용 주문 요약 — ?token=... (driver_token) 이 일치해야 돌려준다."""
    order_id = request.path_params.get("order_id", "")
    token = request.query_params.get("token", "")
    try:
        order = await run_in_threadpool(order_store.get_order_for_driver, order_id, token)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )
    # 🔔 기사 도착 후 무응답 자동 알림음·안내(5분→7분→10분) — 도래한 단계를 1회씩 처리
    await _process_arrival_escalations(order_id)
    return JSONResponse(
        {"ok": True, "order": await run_in_threadpool(_driver_order, order), "server_time": now_iso()},
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/driver/{order_id}/location", methods=["POST"])
async def api_driver_location(request: Request) -> Response:
    """기사님 실시간 위치 전송 — {"token": ..., "lat": float, "lng": float}."""
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    try:
        order = await run_in_threadpool(
            order_store.update_driver_location,
            order_id,
            payload.get("token"),
            payload.get("lat"),
            payload.get("lng"),
        )
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "status": order["status"],
            "status_label": order["status_label"],
            "driver_lat": order["driver_lat"],
            "driver_lng": order["driver_lng"],
            "driver_updated_at": order["driver_updated_at"],
            "order": await run_in_threadpool(_driver_order, order),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


def _driver_request_token(request: Request, payload: dict | None) -> Any:
    """기사 API 토큰 — JSON 본문의 token, 없으면 ?token= 쿼리에서 읽는다."""
    if isinstance(payload, dict) and "token" in payload:
        return payload.get("token")
    return request.query_params.get("token", "")


@mcp.custom_route("/api/driver/{order_id}/arrive", methods=["POST"])
async def api_driver_arrive(request: Request) -> Response:
    """🛵 기사 '배달기사 도착했습니다' — 도착 시각 기록 + 손님 채팅창에 '배달기사가 도착했습니다.' 1회 저장."""
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request) or {}
    token = _driver_request_token(request, payload)
    try:
        order, changed = await run_in_threadpool(order_store.mark_driver_arrived, order_id, token)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )
    chat_notice_sent = False
    if changed:
        # 📷 맡겨주세요 주문은 위치 사진을 먼저 올리면(/photo) 그때 도착 안내·푸시를 이미 보낸다.
        #    이어서 도착을 눌렀을 때 푸시를 또 보내지 않도록, 도착 안내 플래그를 미리 확인한다.
        arrival_notice_already_sent = bool(order.get("arrival_chat_notice_sent"))
        chat_notice_sent = await _send_driver_arrived_notice(order)
        if not arrival_notice_already_sent:
            _notify_order_arrived(order)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "changed": changed,
            "status": order["status"],
            "status_label": order["status_label"],
            "driver_arrived_at": order.get("driver_arrived_at", ""),
            "arrival_round": int(order.get("arrival_round") or 0),
            "chat_notice_sent": chat_notice_sent,
            "order": await run_in_threadpool(_driver_order, order),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/driver/{order_id}/photo", methods=["POST"])
async def api_driver_photo(request: Request) -> Response:
    """📷 기사 도착 위치 사진 업로드 — {"token": ..., "photo_data_url": "data:image/jpeg;base64,..."}.

    사진은 최대 2장까지 차례로 추가된다(두 번째 사진이 첫 사진을 덮어쓰지 않음).
    사진 업로드만으로는 손님 채팅 안내·푸시를 보내지 않는다 — 기사가 '배달기사 도착했습니다'를
    누를 때(/arrive) 안내 문구와 함께 사진 전부가 전달된다. 기사는 도착 전 사진을 지우고 다시 찍을 수 있다.
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    token = _driver_request_token(request, payload)
    photo = payload.get("photo_data_url")
    if photo is None:
        photo = payload.get("photo")
    try:
        order = await run_in_threadpool(order_store.save_driver_arrival_photo, order_id, token, photo)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )
    # 📷 사진 업로드는 저장만 한다 — 손님 채팅 안내('맡겼습니다…'·'배달기사가 도착했습니다.')·푸시는
    #    기사가 '배달기사 도착했습니다'를 누를 때(/arrive) 한 번만 보낸다.
    photos = _driver_arrival_photos(order)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "driver_arrived_at": order.get("driver_arrived_at", ""),
            "driver_arrival_photo_at": order.get("driver_arrival_photo_at", ""),
            "driver_arrival_photo_data_url": order.get("driver_arrival_photo_data_url", ""),
            "driver_arrival_photos": photos,
            "photo_count": len(photos),
            "max_photos": orders.MAX_DRIVER_ARRIVAL_PHOTOS,
            "chat_notice_sent": False,
            "order": await run_in_threadpool(_driver_order, order),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/driver/{order_id}/photo/delete", methods=["POST"])
async def api_driver_photo_delete(request: Request) -> Response:
    """🗑 기사 도착 위치 사진 삭제(도착 전에만) — {"token": ..., "index": 0}.

    지운 자리에 다시 찍어 최대 2장까지 올릴 수 있다. 도착을 누른 뒤에는 삭제할 수 없다(409 photo_locked).
    """
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    token = _driver_request_token(request, payload)
    index = payload.get("index")
    try:
        order = await run_in_threadpool(order_store.delete_driver_arrival_photo, order_id, token, index)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )
    photos = _driver_arrival_photos(order)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "driver_arrival_photo_at": order.get("driver_arrival_photo_at", ""),
            "driver_arrival_photo_data_url": order.get("driver_arrival_photo_data_url", ""),
            "driver_arrival_photos": photos,
            "photo_count": len(photos),
            "max_photos": orders.MAX_DRIVER_ARRIVAL_PHOTOS,
            "order": await run_in_threadpool(_driver_order, order),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/driver/{order_id}/complete", methods=["POST"])
async def api_driver_complete(request: Request) -> Response:
    """✅ 기사 '배달 완료' — 주문을 completed 로 바꾸고 손님 채팅창에 감사 문구를 1회 저장."""
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request) or {}
    token = _driver_request_token(request, payload)
    try:
        order, changed = await run_in_threadpool(order_store.complete_by_driver, order_id, token)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )
    thanks_sent = False
    if changed:
        thanks_sent = await _send_order_completion_thanks(order)
        _notify_order_completed(order)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "changed": changed,
            "status": order["status"],
            "status_label": order["status_label"],
            "thanks_notice_sent": thanks_sent,
            "order": await run_in_threadpool(_driver_order, order),
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


# -- 약사 관리자 API -------------------------------------------------------

@mcp.custom_route("/api/admin/login", methods=["POST"])
async def admin_login(request: Request) -> Response:
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = {}
    ip = _client_ip(request)
    locked, retry_after = admin_auth.is_locked_out(ip)
    if locked:
        return JSONResponse(
            {"ok": False, "code": "locked_out", "error": f"로그인 시도가 너무 많습니다. {retry_after}초 후 다시 시도해 주세요."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    password = payload.get("password") if isinstance(payload, dict) else None
    if not admin_auth.check_password(password):
        admin_auth.record_failure(ip)
        return JSONResponse({"ok": False, "code": "invalid_password", "error": "비밀번호가 올바르지 않습니다."}, status_code=401)
    admin_auth.clear_failures(ip)
    response = JSONResponse({
        "ok": True,
        "default_password": admin_auth.using_default_password(),
        "session_ttl_seconds": admin_auth.SESSION_TTL_SECONDS,
    })
    response.set_cookie(
        admin_auth.COOKIE_NAME,
        admin_auth.create_session(),
        max_age=admin_auth.SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )
    return response


@mcp.custom_route("/api/admin/logout", methods=["POST"])
async def admin_logout(request: Request) -> Response:
    response = JSONResponse({"ok": True})
    response.delete_cookie(admin_auth.COOKIE_NAME, path="/")
    return response


@mcp.custom_route("/api/admin/me", methods=["GET"])
async def admin_me(request: Request) -> Response:
    authed = _admin_authed(request)
    return JSONResponse({
        "ok": True,
        "authenticated": authed,
        "default_password": admin_auth.using_default_password() if authed else None,
        "session_ttl_seconds": admin_auth.SESSION_TTL_SECONDS,
        "ai_configured": chat_service.is_configured(),
    })


@mcp.custom_route("/api/admin/orders", methods=["GET"])
async def admin_orders(request: Request) -> Response:
    if not _admin_authed(request):
        return _unauthorized()
    status = request.query_params.get("status")
    try:
        limit = int(request.query_params.get("limit") or 200)
    except ValueError:
        limit = 200
    # 🔔 사장님 주문판 폴링마다 기사 도착 후 무응답 자동 알림음·안내(5분→7분→10분)를 1회씩 처리
    await _process_arrival_escalations()
    try:
        items = order_store.list_orders(status=status, limit=limit)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    # 🚫 이미 차단된 손님의 활성 주문(예: 이전에 차단된 뒤 pending·preparing 으로 남아 있던 주문)은
    #    조회 시점에 자동으로 닫는다 — 주문판 탭·건수에서 사라지고 '주문 차단 리스트'·주문 내역 검색에만 남는다.
    try:
        blocked_norms = await run_in_threadpool(order_store.blocked_phone_norms)
        if blocked_norms:
            closed_any = False
            for o in list(items):
                if (
                    str(o.get("status") or "") in orders.BLOCK_CANCELLABLE_STATUSES
                    and orders.normalize_phone_key(o.get("phone")) in blocked_norms
                ):
                    try:
                        await run_in_threadpool(
                            order_store.update_status, o["order_id"], "cancelled", reason=orders.BLOCK_CANCEL_REASON
                        )
                        closed_any = True
                    except orders.OrderError:
                        continue
            if closed_any:
                items = await run_in_threadpool(order_store.list_orders, status=status, limit=limit)
    except Exception as exc:  # noqa: BLE001 - 자동 종료 실패로 주문판을 막지 않는다
        log.warning("차단 손님 활성 주문 자동 종료 실패(무시): %s", exc)
    # 📦 [배달 종료건] 탭·건수 — 영업시간이 끝나면(베트남 시간 22:00 이후 · 일요일) 탭에서만 비운다.
    #    DB 주문은 절대 삭제하지 않는다 — /previous · /search 에서는 과거 완료 주문 그대로 조회된다.
    #    월~토 22:00 전에는 오늘(date) 날짜에 완료된 completed 주문만 탭·건수에 표시한다.
    try:
        completed_tab = shop_policy.completed_tab_visibility()
    except Exception:  # noqa: BLE001 - 정책 계산 실패 시 기존처럼 완료 주문을 그대로 보여 준다
        log.exception("배달 종료건 탭 표시 정책을 계산하지 못했습니다(기본 표시)")
        completed_tab = {"show_completed": True, "date": "", "reason": "", "after_close": False, "weekly_holiday": False}
    today_key = str(completed_tab.get("date") or "")
    if completed_tab.get("show_completed") and today_key:
        visible_completed = [
            o for o in items
            if o.get("status") == "completed" and orders.completed_local_date(o) == today_key
        ]
    else:
        visible_completed = []
    hidden_completed = sum(1 for o in items if o.get("status") == "completed") - len(visible_completed)
    if hidden_completed:
        visible_ids = {o.get("order_id") for o in visible_completed}
        items = [
            o for o in items
            if o.get("status") != "completed" or o.get("order_id") in visible_ids
        ]
    # 🗂️ [주문 취소건] 탭·건수 — [배달 종료건] 과 똑같이 영업시간이 끝나면(베트남 시간 22:00 이후 · 일요일 · 임시 휴무일) 탭에서만 비운다.
    #    DB 주문은 절대 삭제하지 않는다 — /search 에서는 과거 취소 주문 그대로 조회된다.
    #    월~토 22:00 전에는 오늘(date) 날짜에 취소된 cancelled 주문만 탭·건수에 표시한다.
    try:
        cancelled_tab = shop_policy.cancelled_tab_visibility()
    except Exception:  # noqa: BLE001 - 정책 계산 실패 시 기존처럼 취소 주문을 그대로 보여 준다
        log.exception("주문 취소건 탭 표시 정책을 계산하지 못했습니다(기본 표시)")
        cancelled_tab = {"show_cancelled": True, "date": "", "reason": "", "after_close": False, "weekly_holiday": False}
    cancelled_today_key = str(cancelled_tab.get("date") or "")
    if cancelled_tab.get("show_cancelled") and cancelled_today_key:
        visible_cancelled = [
            o for o in items
            if o.get("status") == "cancelled"
            and orders.cancelled_local_date(o) == cancelled_today_key
            and not orders.is_block_cancelled_order(o)
        ]
    else:
        visible_cancelled = []
    # 🚫 주문 차단으로 자동 종료된 주문은 주문 취소건 탭·건수에서도 뺀다 (차단 리스트·주문 내역 검색에만 보관)
    hidden_cancelled = sum(
        1 for o in items
        if o.get("status") == "cancelled" and not orders.is_block_cancelled_order(o)
    ) - len(visible_cancelled)
    if hidden_cancelled:
        visible_cancelled_ids = {o.get("order_id") for o in visible_cancelled}
        items = [
            o for o in items
            if o.get("status") != "cancelled" or o.get("order_id") in visible_cancelled_ids
        ]
    # 🚫 주문 차단으로 자동 종료된 주문은 주문판 탭·건수 어디에도 남기지 않는다 (주문 차단 리스트·주문 내역 검색에만 보관)
    block_cancelled_ids = {o.get("order_id") for o in items if orders.is_block_cancelled_order(o)}
    if block_cancelled_ids:
        items = [o for o in items if o.get("order_id") not in block_cancelled_ids]
    try:
        counts = order_store.status_counts()
        counts["completed"] = (
            int(await run_in_threadpool(order_store.completed_count_for_date, today_key))
            if (completed_tab.get("show_completed") and today_key) else 0
        )
        counts["cancelled"] = (
            int(await run_in_threadpool(order_store.cancelled_count_for_date, cancelled_today_key))
            if (cancelled_tab.get("show_cancelled") and cancelled_today_key) else 0
        )
    except Exception:  # noqa: BLE001 - 통계를 못 구해도 주문 목록은 내려준다
        log.exception("주문 상태 건수를 계산하지 못했습니다")
        counts = {}
    # 주문 카드의 [💬 손님 채팅] 배지용 — 주문에 연결된 채팅 세션이 있으면 요약 정보를 함께 싣는다.
    try:
        summaries = await run_in_threadpool(
            chat_session_store.session_summaries, [o.get("session_id") or "" for o in items]
        )
    except Exception:  # noqa: BLE001 - 채팅 요약을 못 읽어도 주문 목록은 내려준다
        log.exception("주문 목록의 채팅 세션 요약을 읽지 못했습니다")
        summaries = {}
    for item in items:
        sid = item.get("session_id") or ""
        summary = summaries.get(sid) if sid else None
        if summary:
            item["chat_unread_count"] = int(summary.get("unread_by_staff") or 0)
            item["chat_needs_staff"] = bool(summary.get("needs_staff"))
            item["chat_staff_takeover"] = bool(summary.get("staff_takeover"))
    # 🔁 재주문 손님 — 주문 카드 배지용 이전 주문 수 (이름+전화번호 둘 다 같은 먼저 접수된 주문)
    try:
        prev_counts = order_store.previous_order_counts([o.get("order_id") or "" for o in items])
    except Exception:  # noqa: BLE001 - 계산을 못 해도 주문 목록은 내려준다
        log.exception("주문 목록의 이전 주문 수를 계산하지 못했습니다")
        prev_counts = {}
    for item in items:
        item["previous_order_count"] = int(prev_counts.get(item.get("order_id") or "", 0))
    items = [_admin_order(item) for item in items]
    return JSONResponse({
        "ok": True,
        "orders": items,
        "counts": counts,
        "scheduled_count": order_store.active_scheduled_count(),
        "completed_tab": {
            "show": bool(completed_tab.get("show_completed")),
            "date": today_key,
            "reason": str(completed_tab.get("reason") or ""),
            "hidden": int(hidden_completed),
        },
        "cancelled_tab": {
            "show": bool(cancelled_tab.get("show_cancelled")),
            "date": cancelled_today_key,
            "reason": str(cancelled_tab.get("reason") or ""),
            "hidden": int(hidden_cancelled),
        },
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/admin/orders/search", methods=["GET"])
async def admin_orders_search(request: Request) -> Response:
    """🔍 사장님 주문판 주문 내역 검색 — 손님 이름 또는 전화번호(부분 일치 포함), 모든 상태 최신순."""
    if not _admin_authed(request):
        return _unauthorized()
    q = str(request.query_params.get("q") or "").strip()
    if not q:
        return JSONResponse({"ok": True, "query": "", "count": 0, "orders": [], "server_time": now_iso()})
    try:
        found = await run_in_threadpool(order_store.search_orders, q, limit=100)
    except Exception:  # noqa: BLE001 - 검색 실패를 500 대신 안내로 돌린다
        log.exception("주문 내역 검색 중 오류")
        return JSONResponse(
            {"ok": False, "code": "search_failed", "error": "주문 내역을 검색하지 못했어요. 잠시 후 다시 시도해 주세요."},
            status_code=500,
        )
    try:
        prev_counts = order_store.previous_order_counts([o.get("order_id") or "" for o in found])
    except Exception:  # noqa: BLE001
        prev_counts = {}
    for o in found:
        o["previous_order_count"] = int(prev_counts.get(o.get("order_id") or "", 0))
    items = [_admin_order(o) for o in found]
    return JSONResponse(
        {
            "ok": True,
            "query": q,
            "count": len(items),
            "orders": items,
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/orders/{order_id}/previous", methods=["GET"])
async def admin_order_previous(request: Request) -> Response:
    """🔁 재주문 손님의 바로 이전 주문 1건 — 같은 이름·전화번호의 이전 주문 중 최신순 1건만 돌려준다.

    (예전 주문은 DB 와 /api/admin/orders/search 에 그대로 보관 · 전체 건수는 total_count 로 알려 준다)
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        previous = await run_in_threadpool(order_store.previous_orders_for, order_id, limit=1)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    try:
        total_count = int(await run_in_threadpool(order_store.previous_order_count, order_id))
    except Exception:  # noqa: BLE001 - 건수 조회 실패로 이전 주문을 못 보여 주지 않는다
        total_count = len(previous)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "count": len(previous),
            "total_count": total_count,
            "previous_orders": [_previous_order_summary(o) for o in previous],
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/orders/{order_id}/estimate-eta", methods=["GET"])
async def admin_order_estimate_eta(request: Request) -> Response:
    """🛵 배달 출발 전 도착 예정 시간(분) 자동 측정 — 사장님 전용(관리자 세션 필수).

    출발지: 우리약국 고정 좌표(delivery_fee.SHOP_LAT/SHOP_LNG)
    도착지: 주문 배달 좌표(delivery_lat/lng) → 없으면 주소 지오코딩 → 그래도 없으면 eta_minutes=None
    측정: Google Maps(키 있으면) → OSRM 도로 주행시간(duration). 어떤 실패에도 500 없이 eta_minutes=None 폴백.
    응답: {"ok": true, "order_id": ..., "eta_minutes": int|None, "distance_km": float|None, "source": "google"|"osrm"|"none"}
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        order = await run_in_threadpool(order_store.get_order, order_id)
    except Exception:  # noqa: BLE001 - 예상 시간 조회 실패로 화면을 막지 않는다
        order = None
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다."},
            status_code=404,
        )
    result: dict = {"eta_minutes": None, "distance_km": None, "source": "none"}
    try:
        coords = delivery_fee.parse_coords(
            order.get("delivery_lat") if order.get("delivery_lat") is not None else order.get("lat"),
            order.get("delivery_lng") if order.get("delivery_lng") is not None else order.get("lng"),
        )
        if coords is None:
            address = " ".join(
                str(order.get(key) or "").strip() for key in ("address", "address_detail")
            ).strip()
            if address:
                geo = await run_in_threadpool(delivery_fee.geocode_address, address)
                if isinstance(geo, dict):
                    coords = delivery_fee.parse_coords(geo.get("lat"), geo.get("lng"))
        if coords is not None:
            measured = await run_in_threadpool(delivery_fee.estimate_eta, coords[0], coords[1])
            if isinstance(measured, dict):
                result = {
                    "eta_minutes": measured.get("eta_minutes"),
                    "distance_km": measured.get("distance_km"),
                    "source": measured.get("source") or "none",
                }
    except Exception as exc:  # noqa: BLE001 - 어떤 실패도 eta_minutes=None 으로 안전 폴백
        log.warning("도착 예정 시간 자동 측정 실패(무시): %s", exc)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "eta_minutes": result.get("eta_minutes"),
            "distance_km": result.get("distance_km"),
            "source": result.get("source") or "none",
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/admin/orders/{order_id}/mirror", methods=["GET"])
async def admin_order_mirror(request: Request) -> Response:
    """👁 사장님 '손님 화면 보기' — 주문에 연결된 손님 /chat 세션의 실제 화면 데이터(주문 + 채팅 내역).

    관리자 세션 필수(무인증 401 · 없는 주문 404).
    반환: {"ok": true, "order": _admin_order(...), "session_id": ..., "messages": [...], "staff_takeover": bool}
    messages 는 손님이 실제로 보고 있는 /chat 세션의 대화(user/assistant/staff) 그대로이고,
    ?after_id=N 이면 id > N 인 새 메시지만 돌려준다(3초 폴링용).
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        order = await run_in_threadpool(order_store.get_order, order_id)
    except Exception:  # noqa: BLE001 - 조회 실패도 없는 주문(404)으로 안내
        order = None
    if order is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "주문을 찾을 수 없습니다."},
            status_code=404,
        )
    raw_after = request.query_params.get("after_id") or "0"
    try:
        after_id = max(0, int(raw_after))
    except (TypeError, ValueError):
        return JSONResponse(
            {"ok": False, "code": "invalid_after_id", "error": "after_id 형식이 올바르지 않습니다."},
            status_code=400,
        )
    session_id = str(order.get("session_id") or "").strip()
    messages: list = []
    staff_takeover = False
    # 🔔 /admin 주문 카드 종 알람 해제 판단용 — 미러 화면이 읽음 처리(POST .../read)를 보낼지 알 수 있게 함께 내려준다.
    #    (이 GET 자체는 읽음 처리하지 않는다 — 백그라운드 폴링·기존 테스트의 읽기 전용 동작 유지)
    unread_by_staff = 0
    needs_staff = False
    if session_id:
        try:
            session = await run_in_threadpool(chat_session_store.get_session, session_id)
            staff_takeover = bool(session and session["staff_takeover"])
            unread_by_staff = int((session or {}).get("unread_by_staff") or 0)
            needs_staff = bool((session or {}).get("needs_staff"))
            messages = await run_in_threadpool(chat_session_store.messages, session_id, after_id)
        except Exception as exc:  # noqa: BLE001 - 채팅 세션 조회 실패가 주문 미러를 막지 않는다
            log.warning("미러 채팅 세션 조회 실패(무시): %s", exc)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order_id,
            "order": _admin_order(order),
            "session_id": session_id,
            "staff_takeover": staff_takeover,
            "unread_by_staff": unread_by_staff,
            "needs_staff": needs_staff,
            "messages": messages,
            "last_message_id": messages[-1]["id"] if messages else after_id,
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/admin/orders/{order_id}/status", methods=["POST"])
async def admin_order_status(request: Request) -> Response:
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = {}
    new_status = payload.get("status") if isinstance(payload, dict) else None
    # 🚫 주문 취소 사유 — reason(또는 cancel_reason/note) 을 함께 받아 기록한다.
    cancel_reason = None
    if isinstance(payload, dict):
        for key in ("reason", "cancel_reason", "note"):
            if payload.get(key) not in (None, ""):
                cancel_reason = payload.get(key)
                break
    # 🛵 배달 출발 시 사장님이 확인·수정한 도착 예정 시간(분) — 없으면 시간 없이 출발 안내만 보낸다
    eta_minutes = payload.get("eta_minutes") if isinstance(payload, dict) else None
    # 🛵 배달 출발 때 선택한 기사 오토바이 번호 — 없으면 번호 줄 없이 안내한다
    driver_plate = payload.get("driver_plate") if isinstance(payload, dict) else None
    try:
        order, changed = order_store.update_status(
            order_id, new_status, reason=cancel_reason, eta_minutes=eta_minutes, driver_plate=driver_plate
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    thanks_sent = False
    if changed and order.get("status") == "completed":
        thanks_sent = await _send_order_completion_thanks(order)
        _notify_order_completed(order)
    # 📦 사장님이 '준비 중'(preparing)으로 바꿀 때 손님 채팅창에 1회 자동 안내(계좌이체면 캡쳐본 안내 포함)
    preparing_notice_sent = False
    if changed and order.get("status") == "preparing":
        preparing_notice_sent = await _send_preparing_notice(order)
        _notify_order_preparing(order)
    # 🛵 사장님이 '배달 출발'(delivering)로 바꿀 때 손님 채팅창에 1회 자동 안내(도착 예정 시간 포함/생략)
    delivering_notice_sent = False
    if changed and order.get("status") == "delivering":
        delivering_notice_sent = await _send_delivering_notice(order)
        _notify_order_delivering(order)
    # 📦 사장님이 '포장 완료'(ready_for_pickup)로 바꿀 때 손님 채팅창에 1회 자동 안내 + 손님 기기로 잠금화면 푸시
    ready_for_pickup_notice_sent = False
    if changed and order.get("status") == "ready_for_pickup":
        ready_for_pickup_notice_sent = await _send_ready_for_pickup_notice(order)
        _notify_order_ready_for_pickup(order)
    return JSONResponse(
        {
            "ok": True,
            "changed": changed,
            "thanks_notice_sent": thanks_sent,
            "preparing_notice_sent": preparing_notice_sent,
            "delivering_notice_sent": delivering_notice_sent,
            "ready_for_pickup_notice_sent": ready_for_pickup_notice_sent,
            "order": _admin_order(order),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/orders/{order_id}/driver-plate", methods=["POST"])
async def admin_order_driver_plate(request: Request) -> Response:
    """🛵 사장님이 '배달 출발'한 주문 카드에서 기사 오토바이 번호를 클릭해 설정·변경한다.

    body: {"driver_plate": "65HA-06273"} — 앞뒤 공백 정리·최대 30자, 빈 문자열이면 해제.
    관리자 인증 없으면 401, 없는 주문 404, 완료·취소 주문 409.
    기존과 다른 새 번호로 바뀐 경우에만 orders.driver_plate 저장 + order_events 1건 +
    손님 채팅 세션에 '🛵 기사오토바이 번호 {번호}입니다.' 1회 안내. 빈 값으로 해제하면 안내 없음.
    응답: {"ok": true, "changed": bool, "driver_plate": str, "chat_notice_sent": bool, "order": {...}}
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None or "driver_plate" not in payload:
        return JSONResponse(
            {"ok": False, "code": "invalid_driver_plate", "error": orders.INVALID_DRIVER_PLATE_MESSAGE},
            status_code=400,
        )
    try:
        order, changed = await run_in_threadpool(
            order_store.update_driver_plate, order_id, payload.get("driver_plate")
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    chat_notice_sent = False
    if changed:
        chat_notice_sent = await _send_driver_plate_notice(order, order.get("driver_plate", ""))
    return JSONResponse(
        {
            "ok": True,
            "changed": changed,
            "driver_plate": order.get("driver_plate", ""),
            "chat_notice_sent": chat_notice_sent,
            "order": _admin_order(order),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/orders/{order_id}/mark-arrived", methods=["POST"])
async def admin_order_mark_arrived(request: Request) -> Response:
    """🛵 사장님이 /chat 주문 진행 카드에서 '배달 도착'을 누른다.

    기사 도착(/api/driver/{order_id}/arrive)과 같은 흐름 — driver_arrived_at 기록 + order_events 1건 +
    손님 채팅 세션에 '배달기사가 도착했습니다.' 알림 1회 저장.
    관리자 인증 없으면 401, 없는 주문 404, 완료·취소 주문 409, 이미 도착 기록이 있으면 changed=False.
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        order, changed = await run_in_threadpool(order_store.mark_driver_arrived_by_admin, order_id)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    chat_notice_sent = False
    if changed:
        chat_notice_sent = await _send_driver_arrived_notice(order)
        _notify_order_arrived(order)
    return JSONResponse(
        {
            "ok": True,
            "order_id": order["order_id"],
            "changed": changed,
            "driver_arrived_at": order.get("driver_arrived_at", ""),
            "chat_notice_sent": chat_notice_sent,
            "order": _admin_order(order),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/orders/{order_id}/amount", methods=["POST"])
async def admin_order_amount(request: Request) -> Response:
    """사장님이 주문 총 결제 금액을 수정한다 (약 추가 등)."""
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        order = await run_in_threadpool(
            order_store.update_total_amount,
            order_id,
            payload.get("total_vnd"),
            payload.get("reason", ""),
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    return JSONResponse({"ok": True, "order": _admin_order(order), "server_time": now_iso()})


@mcp.custom_route("/api/admin/orders/{order_id}/tracking", methods=["POST"])
async def admin_order_tracking(request: Request) -> Response:
    """사장님이 그랩 등 외부 배달 추적 링크를 저장/삭제한다 — {"tracking_url": ...}.

    그랩 공유 문구 전체를 붙여넣어도 그 안의 https:// 주소만 뽑아 저장한다(orders.clean_tracking_url).
    새 링크가 기존과 달라 바뀐 경우(빈 값 삭제 제외)에만 손님 채팅 세션에
    '🛵 실시간 배달 위치 추적 링크가 공유되었어요!\n{url}' assistant 말풍선을 1회 저장하고
    잠금화면 Web Push 를 보낸다. 같은 링크를 다시 저장하면 changed=False, chat_notice_sent=False (중복 없음).
    응답: {"ok": true, "changed": bool, "chat_notice_sent": bool, "tracking_url": str, "order": {...}}
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    payload = await _read_json_object(request)
    if payload is None or "tracking_url" not in payload:
        return JSONResponse(
            {
                "ok": False,
                "code": "invalid_tracking_url",
                "error": "그랩 추적 링크는 http:// 또는 https:// 로 시작하는 URL 이어야 합니다.",
            },
            status_code=400,
        )
    try:
        order, changed = await run_in_threadpool(
            order_store.set_tracking_url, order_id, payload.get("tracking_url")
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    tracking_url = str(order.get("tracking_url") or "")
    chat_notice_sent = False
    if changed and tracking_url:
        chat_notice_sent = await _send_tracking_url_chat_notice(order)
        if chat_notice_sent:
            _notify_order_tracking_url(order)
    return JSONResponse(
        {
            "ok": True,
            "changed": changed,
            "chat_notice_sent": chat_notice_sent,
            "tracking_url": tracking_url,
            "order": _admin_order(order),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/orders/{order_id}/ping-arrival", methods=["POST"])
async def admin_order_ping_arrival(request: Request) -> Response:
    """🔔 사장님이 손님 /chat 으로 도착 알림을 보낸다 — manual_arrival_ping_at·count 갱신.

    손님 화면은 5초 폴링에서 manual_arrival_ping_count 가 늘어난 것을 보고 알림음·진동으로 알린다.
    🛵 기사 도착(mark-arrived)을 이미 기록한 주문이 아니면 손님 채팅 세션에도
    '배달기사가 도착했습니다.' 를 1회 기록한다(orders.arrival_chat_notice_sent 플래그로 중복 방지).
    완료·취소된 주문이면 409, 없는 주문이면 404, 관리자 인증이 없으면 401.
    """
    if not _admin_authed(request):
        return _unauthorized()
    order_id = request.path_params.get("order_id", "")
    try:
        order, changed = await run_in_threadpool(order_store.ping_arrival, order_id)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    chat_notice_sent = False
    if changed:
        chat_notice_sent = await _send_driver_arrived_notice(order)
        _notify_order_arrived(order)
    return JSONResponse(
        {
            "ok": True,
            "changed": changed,
            "chat_notice_sent": chat_notice_sent,
            "order": _admin_order(order),
            "manual_arrival_ping_at": order.get("manual_arrival_ping_at", ""),
            "manual_arrival_ping_count": int(order.get("manual_arrival_ping_count") or 0),
            "server_time": now_iso(),
        }
    )


# -- 🚫 주문 차단 손님 관리자 API (관리자 세션 인증 필수) -----------------------

@mcp.custom_route("/api/admin/blocked-customers", methods=["GET", "POST"])
async def admin_blocked_customers(request: Request) -> Response:
    """차단 손님 목록 조회(GET) · 차단 추가(POST) — 이름·전화번호·차단 이유만 보관한다."""
    if not _admin_authed(request):
        return _unauthorized()
    if request.method == "GET":
        items = await run_in_threadpool(order_store.list_blocked_customers)
        return JSONResponse(
            {"ok": True, "blocked_customers": items, "count": len(items), "server_time": now_iso()}
        )
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
            status_code=400,
        )
    name = payload.get("name")
    if name is None:
        name = payload.get("customer_name")
    phone = payload.get("phone")
    if phone is None:
        phone = payload.get("phone_raw")
    try:
        item, created = await run_in_threadpool(
            order_store.add_blocked_customer,
            name,
            phone,
            payload.get("reason", ""),
            payload.get("order_id", ""),
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    # 🚫 차단된 손님의 진행 중 주문(pending·preparing·delivering·ready_for_pickup)은 자동으로 취소한다 —
    #    사장님 주문판(전체·접수 대기·준비 중·배달 출발·포장 완료)에서 즉시 사라지고
    #    '주문 차단 리스트'·주문 내역 검색에만 남는다 (취소 사유 '주문 차단' → 주문 취소건 탭에도 올리지 않는다).
    cancelled_orders: list[dict] = []
    try:
        cancelled_orders = await run_in_threadpool(
            order_store.cancel_active_orders_for_phone, item.get("phone_norm") or phone, orders.BLOCK_CANCEL_REASON
        )
    except Exception as exc:  # noqa: BLE001 - 주문 자동 종료 실패로 차단 저장을 막지 않는다
        log.warning("차단 손님 활성 주문 자동 취소 실패(무시): %s", exc)
    # 💬 연결된 채팅 세션도 차단 상태로 표시 — 손님 /chat 화면이 3초 뒤 닫기·전체 비활성화로 전환된다
    try:
        blocked_session_ids = await run_in_threadpool(order_store.session_ids_for_phone, item.get("phone_norm") or phone)
        for sid in blocked_session_ids:
            try:
                await run_in_threadpool(chat_session_store.ensure_session, sid)
                await run_in_threadpool(
                    chat_session_store.set_customer_blocked,
                    sid,
                    True,
                    reason=str(item.get("reason") or orders.BLOCK_CANCEL_REASON),
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("차단 세션 표시 실패(무시) %s: %s", sid, exc)
    except Exception as exc:  # noqa: BLE001
        log.warning("차단 손님 세션 조회 실패(무시): %s", exc)
    items = await run_in_threadpool(order_store.list_blocked_customers)
    return JSONResponse(
        {
            "ok": True,
            "created": created,
            "customer": item,
            "blocked_customers": items,
            "count": len(items),
            "cancelled_orders": [
                {
                    "order_id": str(o.get("order_id") or ""),
                    "status": str(o.get("status") or ""),
                    "cancel_reason": str(o.get("cancel_reason") or ""),
                }
                for o in cancelled_orders
            ],
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/blocked-customers/{blocked_id}", methods=["PATCH", "DELETE"])
async def admin_blocked_customer_item(request: Request) -> Response:
    """차단 손님 메모 수정(PATCH — {reason}) · 차단 해제(DELETE)."""
    if not _admin_authed(request):
        return _unauthorized()
    blocked_id = request.path_params.get("blocked_id", "")
    if request.method == "PATCH":
        payload = await _read_json_object(request)
        if payload is None:
            return JSONResponse(
                {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
                status_code=400,
            )
        try:
            item = await run_in_threadpool(
                order_store.update_blocked_customer_reason, blocked_id, payload.get("reason", "")
            )
        except orders.OrderError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
        items = await run_in_threadpool(order_store.list_blocked_customers)
        return JSONResponse(
            {
                "ok": True,
                "customer": item,
                "blocked_customers": items,
                "count": len(items),
                "server_time": now_iso(),
            }
        )
    # 🚫 차단 해제 전에 대상 전화번호를 찾아 두고, 해제 후 그 번호로 연결된 세션들의 자동 차단 플래그도 함께 푼다.
    blocked_row = None
    try:
        for item in await run_in_threadpool(order_store.list_blocked_customers):
            if str(item.get("id")) == str(blocked_id):
                blocked_row = item
                break
    except Exception:  # noqa: BLE001
        blocked_row = None
    try:
        await run_in_threadpool(order_store.remove_blocked_customer, blocked_id)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    if blocked_row:
        try:
            blocked_session_ids = await run_in_threadpool(
                order_store.session_ids_for_phone, blocked_row.get("phone_raw")
            )
            if blocked_session_ids:
                await run_in_threadpool(chat_session_store.clear_customer_blocked_for_sessions, blocked_session_ids)
        except Exception as exc:  # noqa: BLE001 - 세션 차단 해제 동기화 실패로 관리자 작업을 막지 않는다
            log.warning("세션 차단 해제 동기화 실패(무시): %s", exc)
    items = await run_in_threadpool(order_store.list_blocked_customers)
    return JSONResponse(
        {
            "ok": True,
            "removed": True,
            "blocked_customers": items,
            "count": len(items),
            "server_time": now_iso(),
        }
    )


# -- 📅 임시 휴무일 관리자 API (관리자 세션 인증 필수) -------------------------

@mcp.custom_route("/api/admin/holidays", methods=["GET", "POST"])
async def admin_shop_holidays(request: Request) -> Response:
    """📅 임시 휴무일 목록 조회(GET) · 추가/수정(POST {date, reason}) — 관리자 세션 인증 필요.

    date 는 'YYYY-MM-DD'(베트남 현지 날짜) · reason 은 선택(최대 60자).
    같은 날짜를 다시 추가하면 사유를 바꿔 저장한다(upsert).
    """
    if not _admin_authed(request):
        return _unauthorized()
    if request.method == "GET":
        try:
            holidays = await run_in_threadpool(order_store.list_shop_holidays)
        except Exception:  # noqa: BLE001
            log.exception("임시 휴무일 조회 실패")
            return JSONResponse(
                {"ok": False, "code": "holidays_error", "error": "임시 휴무일을 불러오지 못했습니다."},
                status_code=500,
            )
        return JSONResponse(
            {"ok": True, "holidays": holidays, "count": len(holidays), "server_time": now_iso()},
            headers={"Cache-Control": "no-store"},
        )
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400
        )
    try:
        holiday, created = await run_in_threadpool(
            order_store.add_shop_holiday, payload.get("date"), payload.get("reason", "")
        )
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message, "message": exc.message},
            status_code=exc.status_code,
        )
    except Exception:  # noqa: BLE001
        log.exception("임시 휴무일 저장 실패")
        return JSONResponse(
            {"ok": False, "code": "holidays_error", "error": "임시 휴무일을 저장하지 못했습니다."},
            status_code=500,
        )
    holidays = await run_in_threadpool(order_store.list_shop_holidays)
    return JSONResponse(
        {
            "ok": True,
            "created": created,
            "holiday": holiday,
            "holidays": holidays,
            "count": len(holidays),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/holidays/{date_str}", methods=["DELETE"])
async def admin_shop_holiday_item(request: Request) -> Response:
    """📅 임시 휴무일 삭제(DELETE /api/admin/holidays/YYYY-MM-DD) — 관리자 세션 인증 필요."""
    if not _admin_authed(request):
        return _unauthorized()
    date_str = request.path_params.get("date_str", "")
    try:
        removed = await run_in_threadpool(order_store.delete_shop_holiday, date_str)
    except orders.OrderError as exc:
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.message, "message": exc.message},
            status_code=exc.status_code,
        )
    except Exception:  # noqa: BLE001
        log.exception("임시 휴무일 삭제 실패")
        return JSONResponse(
            {"ok": False, "code": "holidays_error", "error": "임시 휴무일을 삭제하지 못했습니다."},
            status_code=500,
        )
    holidays = await run_in_threadpool(order_store.list_shop_holidays)
    return JSONResponse(
        {
            "ok": True,
            "removed": removed,
            "date": date_str,
            "holidays": holidays,
            "count": len(holidays),
            "server_time": now_iso(),
        }
    )


# -- 🛵 기사 오토바이 번호 3칸 설정 (관리자 세션 인증 필수) ---------------------

@mcp.custom_route("/api/admin/driver-plates", methods=["GET", "POST"])
async def admin_driver_plates(request: Request) -> Response:
    """사장님 기사 오토바이 번호 3칸 조회(GET) · 저장(POST {plates: [...]}) — 관리자 세션 인증 필요.

    저장은 settings 테이블(driver_plates, JSON 배열)에 하며 최대 3개·중복 제거·빈 칸 제거 후
    항상 길이 3 목록으로 돌려준다. 저장된 적이 없으면 기본값 ["65HA-06273", "", ""].
    """
    if not _admin_authed(request):
        return _unauthorized()
    if request.method == "GET":
        try:
            plates = await run_in_threadpool(order_store.get_driver_plates)
        except Exception:  # noqa: BLE001
            log.exception("기사 오토바이 번호 조회 실패")
            return JSONResponse(
                {"ok": False, "code": "driver_plates_error", "error": "기사 오토바이 번호를 불러오지 못했습니다."},
                status_code=500,
            )
        return JSONResponse(
            {"ok": True, "plates": plates, "server_time": now_iso()},
            headers={"Cache-Control": "no-store"},
        )
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
            status_code=400,
        )
    if not isinstance(payload, dict) or "plates" not in payload:
        return JSONResponse(
            {"ok": False, "code": "invalid_plates", "error": orders.INVALID_DRIVER_PLATES_MESSAGE},
            status_code=400,
        )
    try:
        plates = await run_in_threadpool(order_store.set_driver_plates, payload.get("plates"))
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    except Exception:  # noqa: BLE001
        log.exception("기사 오토바이 번호 저장 실패")
        return JSONResponse(
            {"ok": False, "code": "driver_plates_error", "error": "기사 오토바이 번호를 저장하지 못했습니다."},
            status_code=500,
        )
    return JSONResponse({"ok": True, "plates": plates, "server_time": now_iso()})


@mcp.custom_route("/api/admin/ai-settings", methods=["GET", "PUT"])
async def admin_ai_settings(request: Request) -> Response:
    """사장님 AI 답변 설정 조회(GET) · 저장(PUT) — 관리자 세션 인증 필요."""
    if not _admin_authed(request):
        return _unauthorized()
    if request.method == "GET":
        try:
            settings = await run_in_threadpool(ai_settings_store.get)
        except Exception:  # noqa: BLE001
            log.exception("AI 답변 설정 조회 실패")
            return JSONResponse(
                {"ok": False, "code": "settings_error", "error": "AI 답변 설정을 불러오지 못했습니다."},
                status_code=500,
            )
        return JSONResponse({"ok": True, "settings": settings, "server_time": now_iso()})

    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."},
            status_code=400,
        )
    try:
        settings = await run_in_threadpool(ai_settings_store.update, payload)
    except ai_settings.AISettingsError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    except Exception:  # noqa: BLE001
        log.exception("AI 답변 설정 저장 실패")
        return JSONResponse(
            {"ok": False, "code": "settings_error", "error": "AI 답변 설정을 저장하지 못했습니다."},
            status_code=500,
        )
    return JSONResponse({"ok": True, "settings": settings, "server_time": now_iso()})


# -- 💬 손님 실시간 채팅 관리자 API (관리자 세션 인증 필수) -------------------

def _invalid_chat_session(exc: chat_sessions.ChatSessionError) -> JSONResponse:
    return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)


def _chat_display_label(session_id: str) -> str:
    """관리자 채팅 카드 제목용 손님 이름 — session_id 앞 8글자가 겹쳐도(verify_nc_* 등) 구분되게 앞4·뒤4."""
    sid = str(session_id or "")
    if not sid:
        return "손님"
    if len(sid) <= 8:
        return "손님 " + sid
    return "손님 " + sid[:4] + "…" + sid[-4:]


def _with_chat_display_labels(sessions: list[dict]) -> list[dict]:
    """세션 목록에 고유 display_label 을 붙인다 (동일 session_id 는 항상 1개 카드, 라벨 충돌 시 번호)."""
    used: dict[str, int] = {}
    seen_ids: set[str] = set()
    out: list[dict] = []
    for s in sessions:
        sid = str(s.get("session_id") or "")
        if not sid or sid in seen_ids:
            continue
        seen_ids.add(sid)
        base = _chat_display_label(sid)
        n = used.get(base, 0) + 1
        used[base] = n
        item = dict(s)
        item["display_label"] = base if n == 1 else f"{base} ({n})"
        out.append(item)
    return out


@mcp.custom_route("/api/admin/chats", methods=["GET"])
async def admin_chats(request: Request) -> Response:
    """손님 채팅 세션 목록 — needs_staff(직원 연결 요청) 최상단, 최근 활동 순 · 배지 카운트.

    ?pre_order_only=1 이면 아직 주문이 없는 손님의 채팅 문의만 최신순으로 돌려준다
    (주문 카드에 속한 세션은 제외 — [💬 주문 전 문의] 탭 전용).
    """
    if not _admin_authed(request):
        return _unauthorized()
    try:
        limit = int(request.query_params.get("limit") or 100)
    except ValueError:
        limit = 100
    include_closed = (request.query_params.get("include_closed") or "").strip().lower() in ("1", "true", "yes")
    pre_order_only = (request.query_params.get("pre_order_only") or "").strip().lower() in ("1", "true", "yes")
    if pre_order_only:
        try:
            # 🚚 진행 중(완료·취소 아님) 주문이 연결된 세션만 제외 — 이전에 배달 완료·취소된 주문이 있는
            #    손님이 다시 주문 전 문의를 해도 [주문 전 문의] 목록·배지에 보이도록 한다.
            order_session_ids = await run_in_threadpool(order_store.active_session_ids_with_orders)
        except Exception:  # noqa: BLE001 - 주문 세션 조회 실패로 문의 목록을 막지 않는다
            log.exception("주문 연결 세션 목록을 읽지 못했습니다")
            order_session_ids = set()
        sessions = await run_in_threadpool(
            chat_session_store.list_pre_order_sessions, limit, order_session_ids
        )
        sessions = _with_chat_display_labels(sessions)
        counts = await run_in_threadpool(chat_session_store.counts)
        pre_order_counts = {
            "total": len(sessions),
            "needs_staff": sum(1 for s in sessions if s.get("needs_staff")),
            "unread": sum(1 for s in sessions if int(s.get("unread_count") or 0) > 0),
            "attention": sum(
                1
                for s in sessions
                if s.get("needs_staff") or int(s.get("unread_count") or 0) > 0
            ),
        }
        return JSONResponse({
            "ok": True,
            "sessions": sessions,
            "pre_order_only": True,
            "counts": counts,
            "pre_order_counts": pre_order_counts,
            "server_time": now_iso(),
        })
    sessions = await run_in_threadpool(chat_session_store.list_sessions, limit, include_closed)
    sessions = _with_chat_display_labels(sessions)
    counts = await run_in_threadpool(chat_session_store.counts)
    return JSONResponse({
        "ok": True,
        "sessions": sessions,
        "include_closed": include_closed,
        "counts": counts,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/admin/chats/{session_id}", methods=["GET"])
async def admin_chat_detail(request: Request) -> Response:
    """손님 세션 상세 — 전체 대화 내역(user/assistant/staff) · mark_read=1 이면 읽음 처리."""
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    session = await run_in_threadpool(chat_session_store.get_session, session_id)
    if session is None:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    if (request.query_params.get("mark_read") or "").strip().lower() in ("1", "true", "yes"):
        try:
            session = await run_in_threadpool(chat_session_store.mark_read, session_id)
        except chat_sessions.ChatSessionError as exc:
            return _invalid_chat_session(exc)
    items = await run_in_threadpool(chat_session_store.messages, session_id, 0, 500)
    # 🛵 기사 도착 · 손님 확인 상태 — 채팅 모달의 '배달기사가 도착했습니다.' 말풍선 옆 '확인 전 / 확인 완료' 배지용
    #    (customer_arrival_ack_at 기준 · 주문의 가장 최근 도착 정보를 내려준다)
    arrival = {
        "order_id": "",
        "driver_arrived_at": "",
        "customer_arrival_ack_at": "",
        "arrival_location_status": "",
        "arrival_location_responded_at": "",
        "order_status": "",
        "handoff_type": "",
    }
    try:
        latest_order = await run_in_threadpool(order_store.latest_order_for_session, session_id)
        if latest_order:
            arrival = {
                "order_id": str(latest_order.get("order_id") or ""),
                "driver_arrived_at": str(latest_order.get("driver_arrived_at") or ""),
                "customer_arrival_ack_at": str(latest_order.get("customer_arrival_ack_at") or ""),
                "arrival_location_status": str(latest_order.get("arrival_location_status") or ""),
                "arrival_location_responded_at": str(
                    latest_order.get("arrival_location_responded_at") or ""
                ),
                "order_status": str(latest_order.get("status") or ""),
                "handoff_type": str(latest_order.get("handoff_type") or ""),
            }
    except Exception:  # noqa: BLE001 - 도착 정보 조회 실패로 대화 내역을 막지 않는다
        log.exception("채팅 세션의 주문 도착 확인 상태를 읽지 못했습니다")
    return JSONResponse({
        "ok": True,
        "session": session,
        "messages": items,
        "arrival": arrival,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/admin/chats/{session_id}/mirror", methods=["GET"])
async def admin_chat_mirror(request: Request) -> Response:
    """👁 주문 전 문의 '손님 화면 그대로 보기' — session_id 만으로 손님 /chat 세션의 실제 화면 데이터를 돌려준다.

    관리자 세션 필수(무인증 401 · 없는 세션 404).
    반환: {"ok": true, "session_id": ..., "order": null, "session": {...}, "messages": [...],
          "staff_takeover": bool, "needs_staff": bool, "unread_by_staff": int,
          "last_message_id": int, "server_time": ...}
    messages 는 손님이 실제로 보고 있는 /chat 세션의 대화(user/assistant/staff + 상품 카드·버튼 메타) 그대로이고,
    ?after_id=N 이면 id > N 인 새 메시지만 돌려준다(3초 폴링용). 이 GET 자체는 읽음/needs_staff 해제를 하지 않는다.
    """
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    raw_after = request.query_params.get("after_id") or "0"
    try:
        after_id = max(0, int(raw_after))
    except (TypeError, ValueError):
        return JSONResponse(
            {"ok": False, "code": "invalid_after_id", "error": "after_id 형식이 올바르지 않습니다."},
            status_code=400,
        )
    session = await run_in_threadpool(chat_session_store.get_session, session_id)
    if session is None:
        return JSONResponse(
            {"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."},
            status_code=404,
        )
    items = await run_in_threadpool(chat_session_store.messages, session_id, after_id)
    return JSONResponse(
        {
            "ok": True,
            "session_id": session_id,
            "order_id": "",
            "order": None,
            "session": session,
            "staff_takeover": bool(session.get("staff_takeover")),
            "needs_staff": bool(session.get("needs_staff")),
            "unread_by_staff": int(session.get("unread_by_staff") or 0),
            "messages": items,
            "last_message_id": items[-1]["id"] if items else after_id,
            "server_time": now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/admin/chats/{session_id}/close-inquiry", methods=["POST"])
async def admin_chat_close_inquiry(request: Request) -> Response:
    """🔒 주문 전 문의 [닫기] — 사장님이 명시적으로 눌렀을 때만 닫는다.

    - needs_staff=0 · unread_by_staff=0 · pre_order_closed=1 (대화 기록·세션·staff_takeover 는 그대로 보존).
    - 세션을 삭제하거나 closed=1 로 닫지 않는다 → 손님이 [약국직원연결]로 다시 요청하면 같은 기록 그대로 다시 나타난다.
    - 닫힌 뒤 손님 /chat 은 이 세션에 새 메시지를 보낼 수 없고(pre_order_closed), 주문을 접수하면 주문 채팅에서 계속 대화한다.
    """
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    try:
        session = await run_in_threadpool(chat_session_store.close_pre_order_inquiry, session_id)
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    counts = await run_in_threadpool(chat_session_store.counts)
    return JSONResponse(
        {
            "ok": True,
            "closed": True,
            "session_id": session_id,
            "session": session,
            "needs_staff": False,
            "unread_by_staff": 0,
            "pre_order_closed": True,
            "counts": counts,
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/chats/{session_id}/read", methods=["POST"])
async def admin_chat_read(request: Request) -> Response:
    """관리자가 손님 세션을 확인함 — 읽지 않은 메시지 수를 0으로."""
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    payload = await _read_json_object(request) or {}
    # 확인/읽음 → 읽지 않은 수 0 · needs_staff 도 해제(종 알람 사라짐).
    # clear_needs_staff=false 를 명시적으로 보낸 경우에만 needs_staff 를 유지한다.
    clear_raw = payload.get("clear_needs_staff")
    clear_needs_staff = True if clear_raw is None else bool(clear_raw)
    try:
        session = await run_in_threadpool(
            chat_session_store.mark_read, session_id, clear_needs_staff=clear_needs_staff
        )
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    counts = await run_in_threadpool(chat_session_store.counts)
    return JSONResponse({"ok": True, "session": session, "counts": counts, "server_time": now_iso()})


@mcp.custom_route("/api/admin/chats/{session_id}/reply", methods=["POST"])
async def admin_chat_reply(request: Request) -> Response:
    """사장님 답장 전송 — staff 메시지 저장 + staff_takeover=True(AI 일시정지) + needs_staff 읽음 처리."""
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    # 💬 주문 전 문의 미러 답장은 keep_needs_staff=true 로 보내 목록에서 사라지지 않게 한다(닫기는 [닫기] 버튼으로만)
    keep_flag = payload.get("keep_needs_staff")
    keep_needs_staff = bool(keep_flag) if isinstance(keep_flag, bool) else str(keep_flag or "").strip().lower() in ("1", "true", "yes")
    try:
        out = await run_in_threadpool(
            chat_session_store.staff_reply, session_id, payload.get("text"), keep_needs_staff=keep_needs_staff
        )
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    # 💬 직원 답장 → 이 세션에 연결된 진행 중 주문이 있으면 손님 기기로 잠금화면 푸시
    try:
        latest_order = await run_in_threadpool(order_store.latest_order_for_session, session_id)
    except Exception:  # noqa: BLE001 - 주문 조회 실패로 답장 전송을 막지 않는다
        latest_order = None
    if latest_order and str(latest_order.get("status") or "") in orders.ACTIVE_ORDER_STATUSES:
        reply_text = (out.get("message") or {}).get("text") or payload.get("text")
        _notify_order_staff_reply(latest_order, reply_text)
    counts = await run_in_threadpool(chat_session_store.counts)
    reply_session = dict(out["session"])
    reply_session["ai_paused"] = bool(reply_session.get("staff_takeover"))
    reply_session["unread_count"] = int(reply_session.get("unread_by_staff") or 0)
    return JSONResponse({
        "ok": True,
        "session": reply_session,
        "message": out["message"],
        "staff_takeover": True,
        "ai_paused": True,
        "needs_staff": bool(reply_session.get("needs_staff")),
        "counts": counts,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/admin/chats/{session_id}/takeover", methods=["POST"])
async def admin_chat_takeover(request: Request) -> Response:
    """직접 답변 모드(AI 일시정지) 켜기/끄기 — {"staff_takeover": true|false}."""
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    payload = await _read_json_object(request)
    if payload is None or "staff_takeover" not in payload:
        return JSONResponse(
            {"ok": False, "code": "bad_request", "error": "staff_takeover 값(true/false)이 필요합니다."},
            status_code=400,
        )
    flag = payload.get("staff_takeover")
    if not isinstance(flag, bool):
        return JSONResponse(
            {"ok": False, "code": "bad_request", "error": "staff_takeover 값(true/false)이 필요합니다."},
            status_code=400,
        )
    try:
        session = await run_in_threadpool(chat_session_store.set_staff_takeover, session_id, flag)
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    counts = await run_in_threadpool(chat_session_store.counts)
    return JSONResponse({
        "ok": True,
        "session": session,
        "staff_takeover": bool(session["staff_takeover"]),
        "counts": counts,
        "server_time": now_iso(),
    })


@mcp.custom_route("/api/admin/chats/{session_id}/close", methods=["POST"])
async def admin_chat_close(request: Request) -> Response:
    """문의 종료 — 주문 없이 문의만 하는 손님 세션을 종료(closed=1)하고 활성 목록에서 뺀다."""
    if not _admin_authed(request):
        return _unauthorized()
    try:
        session_id = chat_sessions.normalize_session_id(request.path_params.get("session_id", ""))
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    if not session_id:
        return JSONResponse({"ok": False, "code": "not_found", "error": "손님 채팅 세션을 찾을 수 없습니다."}, status_code=404)
    try:
        session = await run_in_threadpool(chat_session_store.close_session, session_id)
    except chat_sessions.ChatSessionError as exc:
        return _invalid_chat_session(exc)
    counts = await run_in_threadpool(chat_session_store.counts)
    return JSONResponse({
        "ok": True,
        "session": session,
        "closed": True,
        "counts": counts,
        "server_time": now_iso(),
    })


# ---------------------------------------------------------------------------
# 📲 사장님 잠금화면 Web Push (VAPID) — 상태 · 구독 · 해지 · 테스트 발송
#   모두 관리자 세션(_admin_authed) 필수. VAPID 키가 없으면 configured=False 로 안전하게 동작한다.
# ---------------------------------------------------------------------------

def _push_subscription_payload(payload: dict) -> tuple[str, str, str]:
    """구독 저장 요청 본문에서 endpoint · p256dh · auth 를 꺼낸다.

    클라이언트가 {endpoint, keys: {p256dh, auth}} 를 그대로 보내거나 {subscription: {...}} 로 감싸도 된다.
    """
    sub = payload.get("subscription") if isinstance(payload.get("subscription"), dict) else payload
    endpoint = sub.get("endpoint")
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    p256dh = keys.get("p256dh") if isinstance(keys, dict) else None
    auth = keys.get("auth") if isinstance(keys, dict) else None
    return endpoint, p256dh, auth


@mcp.custom_route("/api/admin/push/status", methods=["GET"])
async def admin_push_status(request: Request) -> Response:
    """📲 잠금화면 푸시 상태 — VAPID 설정 여부·공개키·구독 수. 관리자 인증 필수."""
    if not _admin_authed(request):
        return _unauthorized()
    try:
        subscriptions = await run_in_threadpool(order_store.list_push_subscriptions)
    except Exception as exc:  # noqa: BLE001 - 상태 조회 실패로 주문판을 막지 않는다
        log.warning("푸시 구독 목록 조회 실패(무시): %s", exc)
        subscriptions = []
    configured = web_push.is_configured()
    return JSONResponse(
        {
            "ok": True,
            "configured": configured,
            "public_key": web_push.vapid_public_key() if configured else "",
            "subscription_count": len(subscriptions),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/push/subscribe", methods=["POST"])
async def admin_push_subscribe(request: Request) -> Response:
    """📲 사장님 기기의 Web Push 구독 저장 — {endpoint, keys: {p256dh, auth}}. 관리자 인증 필수."""
    if not _admin_authed(request):
        return _unauthorized()
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400
        )
    endpoint, p256dh, auth = _push_subscription_payload(payload)
    try:
        saved = await run_in_threadpool(
            order_store.save_push_subscription,
            endpoint,
            p256dh,
            auth,
            request.headers.get("user-agent", ""),
        )
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    subscriptions = await run_in_threadpool(order_store.list_push_subscriptions)
    return JSONResponse(
        {
            "ok": True,
            "subscription": saved,
            "subscription_count": len(subscriptions),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/push/unsubscribe", methods=["POST"])
async def admin_push_unsubscribe(request: Request) -> Response:
    """📲 사장님 기기의 Web Push 구독 삭제 — {endpoint}. 관리자 인증 필수."""
    if not _admin_authed(request):
        return _unauthorized()
    payload = await _read_json_object(request)
    if payload is None:
        return JSONResponse(
            {"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400
        )
    sub = payload.get("subscription") if isinstance(payload.get("subscription"), dict) else payload
    endpoint = sub.get("endpoint")
    if not str(endpoint or "").strip():
        return JSONResponse(
            {"ok": False, "code": "invalid_subscription", "error": "푸시 구독 주소(endpoint)가 필요합니다."},
            status_code=400,
        )
    removed = await run_in_threadpool(order_store.delete_push_subscription, endpoint)
    subscriptions = await run_in_threadpool(order_store.list_push_subscriptions)
    return JSONResponse(
        {
            "ok": True,
            "removed": bool(removed),
            "subscription_count": len(subscriptions),
            "server_time": now_iso(),
        }
    )


@mcp.custom_route("/api/admin/push/test", methods=["POST"])
async def admin_push_test(request: Request) -> Response:
    """📲 구독된 사장님 기기로 테스트 푸시 1회 발송. 관리자 인증 필수."""
    if not _admin_authed(request):
        return _unauthorized()
    if not web_push.is_configured():
        return JSONResponse(
            {
                "ok": False,
                "code": "push_not_configured",
                "error": "Web Push VAPID 키(VAPID_PUBLIC_KEY·VAPID_PRIVATE_KEY)가 설정되지 않았습니다.",
            },
            status_code=400,
        )
    subscriptions = await run_in_threadpool(order_store.list_push_subscriptions)
    if not subscriptions:
        return JSONResponse(
            {"ok": False, "code": "no_subscriptions", "error": "먼저 [📲 잠금화면 푸시 켜기]를 눌러 이 기기를 등록해 주세요."},
            status_code=400,
        )
    summary = await run_in_threadpool(
        lambda: web_push.send_admin_push(
            order_store,
            "🔔 우리약국 주문판 테스트 알림",
            "잠금화면 푸시가 정상적으로 동작합니다!",
            "/admin",
            "push-test",
            background=False,
        )
    )
    return JSONResponse(
        {
            "ok": True,
            "sent": int(summary.get("sent") or 0),
            "failed": int(summary.get("failed") or 0),
            "removed": int(summary.get("removed") or 0),
            "subscription_count": len(subscriptions),
            "server_time": now_iso(),
        }
    )


# ---------------------------------------------------------------------------
# 선택적 Bearer 토큰 검사 (MCP_AUTH_TOKEN 이 설정된 경우에만 /mcp 에 적용)
# ---------------------------------------------------------------------------

class BearerAuthMiddleware:
    """MCP_AUTH_TOKEN 이 있으면 /mcp 요청에 Authorization: Bearer <token> 을 요구한다."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode("utf-8") if token else b""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http" and self._expected:
            path = scope.get("path") or ""
            if path == "/mcp" or path.startswith("/mcp/"):
                headers = Headers(scope=scope)
                provided = headers.get("authorization", "").encode("utf-8", "ignore")
                if not hmac.compare_digest(provided, self._expected):
                    response = JSONResponse(
                        {
                            "error": "unauthorized",
                            "detail": "Authorization: Bearer <MCP_AUTH_TOKEN> 헤더가 필요합니다.",
                        },
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# 서버 시작 프리워밍 — 환율 · 배달K 메뉴/매장 캐시를 백그라운드에서 미리 데운다
# ---------------------------------------------------------------------------

def _startup_warmup_enabled() -> bool:
    """STARTUP_WARMUP 환경변수로 시작 프리워밍을 켜고 끈다.

    - 기본값: 운영(uvicorn)에서는 켜짐, pytest 로 import 된 경우에는 꺼짐(실제 외부 네트워크 금지).
    - "1" 이면 pytest 중에도 강제로 켜고, "0" 이면 항상 끈다.
    """
    raw = (os.getenv("STARTUP_WARMUP") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return "pytest" not in sys.modules and "PYTEST_CURRENT_TEST" not in os.environ


def _deliveryk_prewarm_worker() -> None:
    """배달K 매장 정보·카테고리·전체 메뉴 스냅샷·메뉴 설명 인덱스를 미리 받아 캐시를 채운다.

    각 단계는 따로 try/except — 하나가 실패해도 나머지 프리워밍은 계속한다.
    """
    for name, call in (
        ("get_shop_info", lambda: client.get_shop_info()),
        ("get_categories", lambda: client.get_categories()),
        (
            "get_all_products",
            lambda: client.get_all_products() if callable(getattr(client, "get_all_products", None)) else None,
        ),
    ):
        try:
            call()
        except Exception as exc:  # noqa: BLE001 - 프리워밍 실패는 첫 요청에서 다시 시도된다
            log.warning("배달K 프리워밍(%s) 실패: %s", name, exc)
    try:
        medicine_lookup.warm_menu_description_index(client, background=False)
    except Exception as exc:  # noqa: BLE001
        log.warning("배달K 메뉴 설명 인덱스 프리워밍 실패: %s", exc)


def warm_startup_caches(*, block: bool = False) -> bool:
    """서버 시작 직후 환율·배달K 메뉴 캐시를 미리 데운다 (데몬 스레드 · 실패해도 조용히 로그만).

    - exchange_rate.warm_cache_async(): 환율 캐시가 없거나 만료됐을 때 백그라운드로 미리 조회
    - 배달K get_shop_info/get_categories/get_all_products + 메뉴 설명 인덱스 프리워밍
    - block=True 는 단위 테스트에서 워커 완료를 기다릴 때만 쓴다.
    """
    if not _startup_warmup_enabled():
        return False
    try:
        exchange_rate.warm_cache_async()
    except Exception as exc:  # noqa: BLE001 - 환율 워밍 실패가 서버 시작을 막지 않는다
        log.warning("환율 캐시 프리워밍 시작 실패(무시): %s", exc)
    thread = threading.Thread(
        target=_deliveryk_prewarm_worker,
        name="woori-deliveryk-prewarm",
        daemon=True,
    )
    thread.start()
    if block:
        thread.join(timeout=15.0)
    return True


class StartupWarmupMiddleware:
    """ASGI lifespan 시작(lifespan.startup) 시 warm_startup_caches() 를 한 번만 호출한다."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._warmed = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "lifespan":
            await self.app(scope, receive, send)
            return

        async def _receive():
            message = await receive()
            if message.get("type") == "lifespan.startup" and not self._warmed:
                self._warmed = True
                try:
                    warm_startup_caches()
                except Exception as exc:  # noqa: BLE001 - 프리워밍 때문에 서버 시작이 막히면 안 된다
                    log.warning("시작 프리워밍 시작 실패(무시): %s", exc)
            return message

        await self.app(scope, _receive, send)


_base_app = mcp.streamable_http_app()
app = BearerAuthMiddleware(StartupWarmupMiddleware(_base_app), AUTH_TOKEN)


if __name__ == "__main__":
    # 로컬에서 `python server.py` 로도 실행할 수 있게 한다 (기본 포트 8000).
    import uvicorn

    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")))
