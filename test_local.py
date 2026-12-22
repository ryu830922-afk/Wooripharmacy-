# -*- coding: utf-8 -*-
"""오프라인 자체 점검 (인터넷·배달K 접속 없이 동작).

가짜 배달K 공개 API 서버를 로컬에 띄워 두고, 실제 서버 코드(deliveryk.py, server.py)가
- 올바른 공개 엔드포인트만 GET으로 호출하는지
- 판매중 / 품절 / 판매중지 판정, 옵션 요약, 설명 평문 변환, 카테고리 매칭, 페이지네이션,
  전체 스캔(품절·판매중지), TTL 캐시, 오류 처리가 맞는지 점검합니다.

실행:
    python3 test_local.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from deliveryk import DeliveryKClient, DeliveryKError, derive_status  # noqa: E402

SHOP_ID = "7537"
PAGE_SIZE = 2  # 실제 배달K는 18개. 여러 페이지 로직을 시험하려고 작게 둔다.

# ---------------------------------------------------------------------------
# 가짜 배달K 데이터 (실제 매장 데이터가 아닌 시험용 가상 데이터)
# ---------------------------------------------------------------------------

SIMPLE = {
    "id": SHOP_ID,
    "name": "우리약국(호치민)",
    "calling_code": "84",
    "telephone": "366551106",
    "currency": "VND",
    "lat": 10.7293142,
    "lng": 106.7070642,
    "address": "Vietnam, Ho Chi Minh City, District 7, Test Street 1",
    "description": "<p>우리약국 소개 문장입니다.</p><p>한국 간호사가 상담합니다.</p>",
    "menu_description": "<p>-주문 전 꼭 읽어주세요-</p><p>계좌이체 부탁드립니다.</p>",
    "payment_methods": "meet-cash,bank-transfer",
    "limit_price": 0,
    "ship_price": 0,
    "sales_time_start_static": "2020-01-01 08:00:00",
    "sales_time_end_static": "2020-01-01 22:00:00",
    "break_time_start_static": "2020-01-01 00:00:00",
    "break_time_end_static": "2020-01-01 00:00:00",
    "delivery_time_start_static": "2020-01-01 08:00:00",
    "delivery_time_end_static": "2020-01-01 21:40:00",
    "delivery_time": 1815,
    "delivery_time_text": "26-34분",
    "is_delivery": True,
    "can_packing": True,
    "can_pickup": False,
    "is_order": True,
    "is_order_label": "지금배달가능",
    "delivery_btn_label": "배달주문",
    "rate": "5.00",
    "likes_count": 669,
    "kakaotalk_id": "wooriyak",
    "timezone": "Asia/Ho_Chi_Minh",
    "weekly_holiday": None,
    "is_holiday": False,
    "live_state": {
        "shop_id": 7537,
        "is_open_now": True,
        "is_break_now": False,
        "is_delivery_now": True,
        "is_holiday_now": False,
        "is_weekly_holiday_now": False,
        "last_status_updated_at": "2026-12-19T08:00:00.000000Z",
    },
}

BASE = {
    "id": SHOP_ID,
    "name": "우리약국(호치민)",
    "blackboard": "지금 영업 중입니다",
    "delivery_type_label": "무료출장",
    "promotions": [],
}

CATEGORIES = [
    {
        "id": "1",
        "name": "증상별15세이상성인조제약(전문의약품)",
        "grid_name": "증상별 조제약",
        "desc": "조제 후 교환/취소/환불 불가 합니다",
        "products_count": 2,
        "new_products_count": 1,
        "on_sale": True,
        "is_hidden": False,
    },
    {
        "id": "2",
        "name": "진통해열/소염제",
        "grid_name": "",
        "desc": "",
        "products_count": 3,
        "new_products_count": 0,
        "on_sale": True,
        "is_hidden": False,
    },
    {
        "id": "3",
        "name": "기침,가래 목 감기약",
        "grid_name": "",
        "desc": "",
        "products_count": 1,
        "new_products_count": 0,
        "on_sale": True,
        "is_hidden": False,
    },
]

OPTION_SETS_ADULT = [
    {
        "id": "10",
        "type": "single",
        "name": "약물 알러지 유무 체크",
        "options": [
            {"id": "101", "name": "약물 알러지 없음", "price": 0, "disabled": False},
            {"id": "102", "name": "약물 알러지 있음", "price": 0, "disabled": False},
        ],
    },
    {
        "id": "11",
        "type": "multi",
        "name": "항생제 추가 체크",
        "options": [
            {"id": "111", "name": "항생제 추가함", "price": 200000, "disabled": False},
            {"id": "112", "name": "항생제 안 함", "price": 0, "disabled": False},
        ],
    },
]


def _product(pid, name, price, category_id, *, is_display=True, is_stock=True, stock=10,
             is_order=True, option_sets=None, tags="", description=""):
    return {
        "id": pid,
        "name": name,
        "shop_id": SHOP_ID,
        "price": price,
        "category_id": category_id,
        "is_display": is_display,
        "is_order": is_order,
        "is_order_label": "지금배달가능" if is_order else "준비중",
        "is_stock": is_stock,
        "stock": stock,
        "tags": tags,
        "option_sets": option_sets or [],
        "option_sets_count": len(option_sets or []),
        "thumb_url": f"https://example.invalid/thumb/{pid}.jpg",
        "_description": description,
    }


PRODUCTS = [
    _product("101", "타이레놀 500mg(진통해열제)", 90000, "2", stock=21, tags="타이레놀,500mg",
             description="<p>1일 3회, 1회 1정 식후 복용</p>"),
    _product("102", "타이레놀 콜드 에스정", 100000, "3", stock=0, is_order=False, tags="타이레놀,감기",
             description="<p>종합감기약</p>"),
    _product("103", "타이레놀 우먼스 1박스 10정", 120000, "2", is_display=False, stock=5, is_order=False,
             tags="타이레놀,생리통"),
    _product("104", "감기약 1일 2회 아침/저녁 3일분 (L1)", 350000, "1", is_stock=False, stock=0,
             option_sets=OPTION_SETS_ADULT, tags="감기약,1일분",
             description="<p>증상에 따라 옵션 선택해주세요~</p><p>기본 3일분입니다.</p>"),
    _product("105", "장염약 1일 3회 2일분 (L2)", 300000, "1", is_stock=False, stock=0, tags="장염약",
             description="<p>장염 조제약</p>"),
    _product("106", "아스피린 500mg", 120000, "2", stock=3, tags="아스피린"),
]


def _public(product: dict) -> dict:
    """검색 응답에는 설명(description)이 없다 — 실제 API와 같은 모양으로 맞춘다."""
    return {k: v for k, v in product.items() if not k.startswith("_")}


# ---------------------------------------------------------------------------
# 가짜 HTTP 서버
# ---------------------------------------------------------------------------

class FakeDeliveryKHandler(BaseHTTPRequestHandler):
    server_version = "FakeDeliveryK/1.0"

    def log_message(self, fmt, *args):  # 조용히
        pass

    def _send(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 이름
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        self.server.requests.append({  # type: ignore[attr-defined]
            "method": "GET",
            "path": parsed.path,
            "query": {k: v[-1] for k, v in query.items()},
        })
        path = parsed.path

        if path.startswith("/api_fail/"):
            self._send(500, {"message": "simulated failure"})
            return

        if path == f"/api/shops/{SHOP_ID}/simple":
            self._send(200, SIMPLE)
            return
        if path == f"/api/shops/{SHOP_ID}/base":
            self._send(200, BASE)
            return
        if path == f"/api/shops/{SHOP_ID}/product-categories-products":
            self._send(200, CATEGORIES)
            return
        if path == f"/api/shops/{SHOP_ID}/product-search-v2":
            page = int(query.get("page", ["1"])[-1] or 1)
            search_text = (query.get("search_text", [""])[-1] or "").strip().lower()
            category_id = (query.get("category_id", [""])[-1] or "").strip()
            rows = [_public(p) for p in PRODUCTS]
            if category_id:
                rows = [r for r in rows if r["category_id"] == category_id]
            if search_text:
                rows = [
                    r for r in rows
                    if search_text in (r["name"] or "").lower() or search_text in (r.get("tags") or "").lower()
                ]
            total = len(rows)
            start = (page - 1) * PAGE_SIZE
            data = rows[start:start + PAGE_SIZE]
            self._send(200, {"data": data, "total": total, "row_count": PAGE_SIZE})
            return
        if path.startswith("/api/product-display-v2/"):
            pid = path.rsplit("/", 1)[-1]
            for product in PRODUCTS:
                if product["id"] == pid:
                    detail = _public(product)
                    detail["description"] = product.get("_description", "")
                    detail["files"] = []
                    self._send(200, detail)
                    return
            self._send(404, {"message": "not found"})
            return

        self._send(404, {"message": "unknown path"})

    def do_POST(self):  # noqa: N802 - 실수로 POST를 보내면 기록되고 405
        self.server.requests.append({  # type: ignore[attr-defined]
            "method": "POST", "path": self.path, "query": {},
        })
        self._send(405, {"message": "read only"})


def start_fake_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDeliveryKHandler)
    server.requests = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/api"


# ---------------------------------------------------------------------------
# 점검 도우미
# ---------------------------------------------------------------------------

RESULTS = {"pass": 0, "fail": 0, "failures": []}


def check(condition: bool, label: str) -> None:
    if condition:
        RESULTS["pass"] += 1
        print(f"  ✓ {label}")
    else:
        RESULTS["fail"] += 1
        RESULTS["failures"].append(label)
        print(f"  ✗ {label}")


def section(title: str) -> None:
    print(f"\n== {title}")


def main() -> int:
    fake, api_base = start_fake_server()
    print(f"가짜 배달K 서버: {api_base} (페이지당 {PAGE_SIZE}개)")
    client = DeliveryKClient(api_base=api_base, cache_ttl=60)

    try:
        # ------------------------------------------------------------------
        section("1. 매장 정보 (get_shop_info)")
        info = client.get_shop_info()
        check(info["shop"]["name"] == "우리약국(호치민)", "상호")
        check(info["shop"]["phone"] == "+84 366551106", "전화번호 형식(+84 ...)")
        check(info["status"]["is_open_now"] is True, "is_open_now")
        check(info["status"]["is_delivery_now"] is True, "is_delivery_now")
        check(info["status"]["is_accepting_orders"] is True, "is_accepting_orders")
        check("영업 중" in info["status"]["summary"] and "배달" in info["status"]["summary"], f"상태 요약: {info['status']['summary']}")
        check(info["status"]["notice"] == "지금 영업 중입니다", "공지(blackboard)")
        check(info["hours"]["open"] == "08:00" and info["hours"]["close"] == "22:00", "영업시간 08:00~22:00")
        check(info["hours"]["break_time"] is None, "브레이크타임 없음 → null")
        check(info["hours"]["delivery_start"] == "08:00" and info["hours"]["delivery_end"] == "21:40", "배달 시간 08:00~21:40")
        check(info["delivery"]["delivery_fee_vnd"] == 0, "배달비 0")
        check(info["delivery"]["min_order_vnd"] == 0 and "없음" in info["delivery"]["min_order_text"], "최소주문금액 없음")
        check(info["delivery"]["estimated_time_minutes"] == 30, "배달 예상 시간(분) 30")
        check(info["delivery"]["payment_methods"] == ["만나서 현금결제", "계좌이체"], "결제방법 한글 라벨")
        check(info["notices"]["order_notice"] == "-주문 전 꼭 읽어주세요-\n계좌이체 부탁드립니다.", "주문 안내 HTML→평문")
        check(info["notices"]["shop_description"].startswith("우리약국 소개"), "매장 소개 평문")
        check("owner" not in json.dumps(info, ensure_ascii=False).lower(), "계정·개인정보 필드 없음")
        check(info["from_cache"] is False, "첫 조회는 캐시 아님")
        info2 = client.get_shop_info()
        check(info2["from_cache"] is True, "두 번째 조회는 캐시")
        simple_calls = [r for r in fake.requests if r["path"] == f"/api/shops/{SHOP_ID}/simple"]
        check(len(simple_calls) == 1, "TTL 안에는 /simple 1회만 호출")

        # ------------------------------------------------------------------
        section("2. 판매 상태 판정")
        by_id = {str(p["id"]): p for p in PRODUCTS}
        check(derive_status(by_id["101"]) == "판매중", "재고 있음 → 판매중")
        check(derive_status(by_id["102"]) == "품절", "재고 0 → 품절")
        check(derive_status(by_id["103"]) == "판매중지", "is_display=false → 판매중지")
        check(derive_status(by_id["104"]) == "판매중", "재고 미관리(is_stock=false) → 판매중")

        # ------------------------------------------------------------------
        section("3. 메뉴 검색 (search_menu)")
        res = client.search_products("타이레놀", limit=10)
        check(res["total_matches"] == 3 and res["returned"] == 3, "타이레놀 3개 검색(여러 페이지 합침)")
        names = [it["name"] for it in res["items"]]
        check("타이레놀 500mg(진통해열제)" in names, "상품명 포함")
        statuses = {it["id"]: it["status"] for it in res["items"]}
        check(statuses == {"101": "판매중", "102": "품절", "103": "판매중지"}, f"상태별 분류 {statuses}")
        it101 = next(it for it in res["items"] if it["id"] == "101")
        check(it101["price_vnd"] == 90000 and it101["price_text"] == "90,000동", "가격 VND")
        check(it101["category_name"] == "진통해열/소염제", "카테고리 이름 연결")
        check(it101["description"] == "1일 3회, 1회 1정 식후 복용", "상품 설명(상세 API 평문) 포함")
        check(it101["stock"] == 21 and it101["stock_tracked"] is True, "재고 21")
        check(it101["orderable_now"] is True, "지금 주문 가능 여부")
        it102 = next(it for it in res["items"] if it["id"] == "102")
        check(it102["stock"] == 0 and it102["status"] == "품절", "품절 상품 재고 0")

        res2 = client.search_products("감기", limit=10)
        check(res2["total_matches"] >= 1, "부분 키워드 검색")
        adult = next((it for it in res2["items"] if it["id"] == "104"), None)
        check(adult is not None, "감기약 조제 상품 검색됨")
        if adult:
            check(adult.get("has_options") is True and len(adult.get("options", [])) == 2, "옵션 그룹 2개")
            summary = adult.get("options_summary", "")
            check("약물 알러지 유무 체크(택1)" in summary, "옵션 요약 택1")
            check("항생제 추가함 (+200,000동)" in summary, "옵션 추가금 표시")
            check(adult.get("options", [{}])[1]["options"][0]["extra_vnd"] == 200000, "옵션 구조화 금액")
            check(adult["options"][0].get("type_code") == "single" and adult["options"][1].get("type_code") == "multi", "옵션 그룹 type_code(single/multi)")
            check(adult["options"][0]["id"] == "10" and adult["options"][0]["options"][0]["id"] == "101", "옵션 그룹·항목 ID 보존")
            check("기본 3일분" in adult.get("description", ""), "조제약 설명")

        res3 = client.search_products("타이레놀", limit=2)
        check(res3["returned"] == 2 and res3["total_matches"] == 3, "limit=2 제한")
        res4 = client.search_products("없는약이름", limit=5)
        check(res4["total_matches"] == 0 and res4["returned"] == 0, "검색 결과 없음")
        try:
            client.search_products("   ", limit=5)
            check(False, "빈 검색어는 오류")
        except ValueError:
            check(True, "빈 검색어는 오류")

        # ------------------------------------------------------------------
        section("4. 카테고리 목록 (list_categories)")
        cats = client.get_categories()
        check(cats["category_count"] == 3, "카테고리 3개")
        check(cats["total_products"] == 6, "상품 수 합 6")
        check(cats["categories"][0]["grid_name"] == "증상별 조제약", "짧은 표시명 포함")
        check(cats["categories"][0]["description"] == "조제 후 교환/취소/환불 불가 합니다", "카테고리 설명(부제) 포함")
        check(cats["categories"][0]["new_products_count"] == 1 and cats["categories"][0]["has_new"] is True, "신규상품 배지(new_products_count·has_new)")
        check(cats["categories"][1]["has_new"] is False, "신규상품 없는 카테고리 has_new=False")
        check([c["id"] for c in cats["categories"]] == ["1", "2", "3"], "카테고리 원래 순서 보존")

        # ------------------------------------------------------------------
        section("5. 카테고리별 상품 (get_category_items)")
        cat_items = client.get_category_items("진통해열/소염제")
        check(cat_items["category"]["id"] == "2", "정확한 이름으로 카테고리 찾기")
        check(cat_items["total_in_category"] == 3 and cat_items["returned"] == 3, "카테고리 상품 3개(여러 페이지)")
        # 카테고리 2 상품: 101 판매중, 103 판매중지, 106 판매중 → 품절 0
        check(cat_items["status_counts"] == {"판매중": 2, "품절": 0, "판매중지": 1}, f"상태 집계 {cat_items['status_counts']}")
        only_sale = client.get_category_items("진통해열/소염제", on_sale_only=True)
        check(only_sale["returned"] == 2 and all(i["status"] == "판매중" for i in only_sale["items"]), "on_sale_only 필터")
        grid = client.get_category_items("증상별 조제약")
        check(grid["category"]["id"] == "1" and grid["returned"] == 2, "짧은 표시명(grid_name)으로 찾기")
        partial = client.get_category_items("기침")
        check(partial["category"]["id"] == "3", "부분 키워드로 찾기")
        by_id_cat = client.get_category_items("2")
        check(by_id_cat["category"]["id"] == "2", "카테고리 ID로 찾기")
        missing = client.get_category_items("없는카테고리")
        check("error" in missing and len(missing["available_categories"]) == 3, "없는 카테고리 → 안내 + 전체 목록")
        ambiguous = client.get_category_items("약")
        check("error" in ambiguous and len(ambiguous.get("candidates", [])) > 1, "여러 개 일치 → 후보 목록")

        # ------------------------------------------------------------------
        section("5-1. 상품 상세 옵션 (get_product_detail · /api/product/{id})")
        detail = client.get_product_detail("104")
        check(detail is not None and detail["id"] == "104" and detail["price_vnd"] == 350000, "상품 상세 가격·ID")
        check(detail.get("has_options") is True and len(detail.get("options", [])) == 2, "상세 옵션 그룹 2개")
        check([g["type_code"] for g in detail["options"]] == ["single", "multi"], "상세 옵션 그룹 single/multi")
        check(detail["options"][1]["options"][0] == {"id": "111", "name": "항생제 추가함", "extra_vnd": 200000}, "상세 옵션 추가 금액 200,000동")
        check(detail.get("category_name") == "증상별15세이상성인조제약(전문의약품)", "상세 카테고리 이름 연결")
        check(detail.get("from_cache") is True, "검색에서 받아 둔 상세 캐시 재사용")
        detail_again = client.get_product_detail("104")
        check(detail_again.get("from_cache") is True, "상세 옵션은 캐시(PRODUCT_DETAIL_TTL)에서 재사용")
        detail_calls = [r for r in fake.requests if r["path"].endswith("/product-display-v2/104")]
        check(len(detail_calls) == 1, "TTL 안에는 상세 API 1회만 호출")
        check(client.get_product_detail("999999") is None, "없는 상품 상세 → None")
        try:
            client.get_product_detail("  ")
            check(False, "빈 상품 ID는 오류")
        except ValueError:
            check(True, "빈 상품 ID는 오류")

        # ------------------------------------------------------------------
        section("6. 품절·판매중지 (get_sold_out_items)")
        sold = client.get_sold_out_items()
        check(sold["scanned_products"] == 6, "공개 상품 6개 스캔(페이지 합침)")
        check(sold["sold_out_count"] == 1 and sold["sold_out"][0]["id"] == "102", "품절 1개(102)")
        check(sold["paused_count"] == 1 and sold["paused"][0]["id"] == "103", "판매중지 1개(103)")
        check("품절" in sold["summary"] and "판매중지" in sold["summary"], "요약 문장")
        snap_calls = [r for r in fake.requests if r["path"].endswith("product-search-v2") and r["query"].get("page") == "1"]
        sold_again = client.get_sold_out_items()
        check(sold_again["from_cache"] is True, "전체 스캔은 캐시에서 재사용")

        # ------------------------------------------------------------------
        section("7. TTL 캐시 만료")
        short_client = DeliveryKClient(api_base=api_base, cache_ttl=1.0)
        before = len([r for r in fake.requests if r["path"] == f"/api/shops/{SHOP_ID}/base"])
        short_client.get_shop_info()
        short_client.get_shop_info()
        mid = len([r for r in fake.requests if r["path"] == f"/api/shops/{SHOP_ID}/base"])
        time.sleep(1.15)
        short_client.get_shop_info()
        after = len([r for r in fake.requests if r["path"] == f"/api/shops/{SHOP_ID}/base"])
        check(mid - before == 1, "1초 안 재조회는 캐시")
        check(after - mid == 1, "TTL(1초) 지나면 다시 조회")

        # ------------------------------------------------------------------
        section("8. 읽기 전용 · 오류 처리")
        check(all(r["method"] == "GET" for r in fake.requests), "보낸 요청 전부 GET (POST·수정 없음)")
        broken = DeliveryKClient(api_base=api_base.replace("/api", "/api_fail"), cache_ttl=60, http_timeout=5)
        try:
            broken.get_shop_info()
            check(False, "DeliveryK 500 오류는 예외로")
        except DeliveryKError as exc:
            check("500" in str(exc) or "연결" in str(exc), f"DeliveryK 오류 예외: {exc}")

        # ------------------------------------------------------------------
        section("9. MCP 도구 등록 및 래퍼 (server.py)")
        os.environ.setdefault("DELIVERYK_SHOP_ID", SHOP_ID)
        import server  # noqa: E402 - server 모듈은 import만으로 네트워크 호출 없음
        tool_names = [t.name for t in asyncio.run(server.mcp.list_tools())]
        check(tool_names == ["get_shop_info", "search_menu", "list_categories", "get_category_items", "get_sold_out_items"],
              f"도구 5개 등록: {tool_names}")
        server.client = DeliveryKClient(api_base=api_base, cache_ttl=60)  # 실제 배달K 대신 가짜 서버
        t_info = json.loads(server.get_shop_info())
        check(t_info["shop"]["id"] == SHOP_ID, "get_shop_info 도구 JSON 응답")
        check(t_info.get("business_hours_label") == "08:00~22:00", "get_shop_info 자체 영업시간 라벨 08:00~22:00")
        check(t_info.get("delivery_hours_label") == "08:00~21:40", "get_shop_info 배달 가능 시간 라벨 08:00~21:40")
        check(
            t_info.get("business_hours_full_label") == "영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무",
            "get_shop_info 영업·배달 가능 시간·일요일 정기휴무 라벨",
        )
        check(
            isinstance(t_info.get("is_open"), bool)
            and isinstance(t_info.get("is_delivery_open"), bool)
            and isinstance(t_info.get("business_hours", {}).get("is_open"), bool)
            and isinstance(t_info.get("business_hours", {}).get("is_delivery_open"), bool)
            and isinstance(t_info.get("status", {}).get("is_open"), bool),
            "get_shop_info 현재 영업·배달 가능 여부(is_open·is_delivery_open) 포함",
        )
        t_search = json.loads(server.search_menu("타이레놀"))
        check(t_search["returned"] == 3, "search_menu 도구 JSON 응답")
        t_empty = json.loads(server.search_menu(""))
        check("error" in t_empty, "search_menu 빈 검색어 → error JSON")
        # ~제 성분명 확장 검색: '철분제' → '철분'으로도 찾아 바코민 헤비트를 돌려준다.
        original_client = server.client

        class _IronSearchStub:
            shop_id = SHOP_ID

            def search_products(self, query, limit=10, *, with_description=True):
                items = []
                if query == "철분":
                    items = [{
                        "id": "823836",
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
                    }]
                return {
                    "shop_id": SHOP_ID,
                    "query": query,
                    "total_matches": len(items),
                    "returned": len(items[:limit]),
                    "currency": "VND",
                    "shop_open_now": True,
                    "shop_status_summary": "영업 중",
                    "items": items[:limit],
                    "fetched_at": "2026-12-21T08:00:00+07:00",
                    "from_cache": False,
                }

        server.client = _IronSearchStub()
        try:
            t_iron = json.loads(server.search_menu("철분제"))
        finally:
            server.client = original_client
        check(
            t_iron.get("ingredient_query") == "철분"
            and t_iron["items"] and "바코민 헤비트" in t_iron["items"][0]["name"],
            "search_menu('철분제') → '철분' 확장 검색으로 바코민 헤비트",
        )
        import ai_chat  # noqa: E402
        check(
            ai_chat.is_multivitamin_request("종합영양제 추천해줘")
            and ai_chat.MULTIVITAMIN_QUESTION_TEXT in ai_chat.build_system_prompt(user_message="종합영양제 추천해줘")
            and "## 이번 손님 메시지 — 종합영양제/멀티비타민 (1단계: 나이·성별 먼저 확인)"
            in ai_chat.build_system_prompt(user_message="종합영양제 추천해줘")
            and ai_chat.extract_age_sex_profile("50대 남성")["is_senior"]
            and "## 이번 손님 메시지 — 종합영양제/멀티비타민 맞춤 추천 (2단계: 나이·성별 확인됨)"
            in ai_chat.build_system_prompt(user_message="50대 남성", symptom_context="종합영양제 추천해줘")
            and ai_chat.is_child_supplement_request("어린이 영양제 추천해줘")
            and "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)"
            in ai_chat.build_system_prompt(user_message="7살 어린이 영양제 추천해줘")
            and ai_chat.needs_child_age_question("어린이 영양제 추천해줘")
            and ai_chat.CHILD_AGE_QUESTION_TEXT in ai_chat.build_system_prompt(user_message="어린이 영양제 추천해줘")
            and ai_chat.is_mosquito_query("모기 기피제 추천해줘")
            and "## 이번 손님 메시지 — 모기 기피제·벌레 물림 문의 (일반제품만 · 조제약 절대 금지)"
            in ai_chat.build_system_prompt(user_message="모기 기피제 추천해줘")
            and ai_chat.recovery_categories_for_turn("모기 물렸어요") == [ai_chat.MOSQUITO_CATEGORY_NAME]
            and ai_chat.should_show_severe_symptom_button(
                "모기 물렸을 때",
                [{"id": "1", "name": "버물리키드 25g", "category_name": "벌레물렸을때바르는약/모기기피제/개미약"}],
                "버물리키드를 추천해요.",
            ) is False
            and len(ai_chat.ADULT_COMPOUNDED_INDICATIONS) == 24
            and ai_chat.has_adult_compounded_indication("두통이 있어요")
            and not ai_chat.has_adult_compounded_indication("모기 기피제 추천해줘")
            and not ai_chat.has_adult_compounded_indication("상처연고 추천해줘")
            and not ai_chat.has_adult_compounded_indication("타이레놀 있어요?"),
            "종합영양제 2단계·어린이 영양제·모기/벌레 물림 조제약 금지·조제약 버튼 24종 화이트리스트(오프라인)",
        )
        t_cats = json.loads(server.list_categories())
        check(t_cats["category_count"] == 3, "list_categories 도구 JSON 응답")
        t_cat = json.loads(server.get_category_items("진통해열/소염제"))
        check(t_cat["returned"] == 3, "get_category_items 도구 JSON 응답")
        t_cat_err = json.loads(server.get_category_items("없는카테고리"))
        check("error" in t_cat_err and "fetched_at" in t_cat_err, "get_category_items 오류 JSON")
        t_sold = json.loads(server.get_sold_out_items())
        check(t_sold["sold_out_count"] == 1, "get_sold_out_items 도구 JSON 응답")
        # 도구 스키마(필수 인자)
        tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
        search_schema = tools["search_menu"].inputSchema
        check("query" in search_schema.get("properties", {}) and "query" in search_schema.get("required", []),
              "search_menu 스키마에 query 필수")
        cat_schema = tools["get_category_items"].inputSchema
        check("category_name" in cat_schema.get("properties", {}), "get_category_items 스키마에 category_name")
        # /api/chat 전용 상품 상세 도구 — get_category_items 에 없는 description 을 조회한다
        t_detail = json.loads(server.get_product_detail("104"))
        check(
            t_detail["product"]["id"] == "104" and "기본 3일분" in t_detail["product"].get("description", ""),
            "get_product_detail 도구 JSON 응답(description 포함)",
        )
        t_detail_err = json.loads(server.get_product_detail(""))
        check("error" in t_detail_err, "get_product_detail 빈 ID → error JSON")
        from datetime import date as _date  # noqa: E402
        check(
            ai_chat.is_expiry_within_months("네오덱스 안연고 5g (유통기한 2027-04-22)", _date(2026, 12, 22))
            and ai_chat.is_expiry_within_months("판텍큐 노즈연질캡슐 1박스 10캡슐 (유통기한 2027-06-19)", _date(2026, 12, 22))
            and not ai_chat.is_expiry_within_months("옵티마이 점안액(토브라마이신) (유통기한 2027-06-26)", _date(2026, 12, 22))
            and not ai_chat.is_expiry_within_months("V.Rohto Lycee V. 론토 리세 (유통기한 2027-11-25)", _date(2026, 12, 22))
            and ai_chat.EXPIRY_CHECK_NOTICE_TEXT in ai_chat.append_expiry_check_notice(
                "추천해요.", [{"name": "네오덱스 안연고 5g (유통기한 2027-04-22)"}], today=_date(2026, 12, 22)
            ),
            "유통기한 6개월 이하 확인 안내(오프라인)",
        )
        check(all(r["method"] == "GET" for r in fake.requests), "도구 실행 후에도 모든 요청 GET")

        # ------------------------------------------------------------------
        section("10. /chat 전체메뉴보기 API (/api/menu) — server.py")
        from starlette.testclient import TestClient  # noqa: E402
        with TestClient(server.app, base_url="http://testserver") as tc:
            m_list = tc.get("/api/menu")
            m_data = m_list.json()
            check(m_list.status_code == 200 and m_data.get("ok") is True, "/api/menu 200")
            check([c["id"] for c in m_data["categories"]] == ["1", "2", "3"], "/api/menu 카테고리 순서 = 배달K 순서")
            check(m_data["categories"][0]["description"] == "조제 후 교환/취소/환불 불가 합니다", "/api/menu 카테고리 설명 보존")
            check(m_data["categories"][0]["has_new"] is True and m_data["categories"][1]["has_new"] is False, "/api/menu 신규상품 배지")
            check(m_data["total_products"] == 6 and m_data["category_count"] == 3, "/api/menu 상품 수 합·카테고리 수")
            m_cat = tc.get("/api/menu?category_id=2")
            c_data = m_cat.json()
            check(m_cat.status_code == 200 and c_data.get("ok") is True, "/api/menu?category_id=2 200")
            check(c_data["category"]["name"] == "진통해열/소염제" and c_data["returned"] == 3, "카테고리 안 약 3개")
            c_by_id = {str(it["id"]): it for it in c_data["items"]}
            check(c_by_id["101"]["available"] is True and c_by_id["101"]["price_vnd"] == 90000, "판매중 약 카드(사진·이름·가격·available)")
            check(c_by_id["101"]["image_url"].startswith("https://"), "약 사진(image_url)")
            check(c_by_id["103"]["available"] is False and c_by_id["103"]["paused"] is True, "판매중지 약 카드(주문 불가)")
            check(c_data["status_counts"] == {"판매중": 2, "품절": 0, "판매중지": 1}, "/api/menu 상태 집계")
            c_opt = tc.get("/api/menu?category_id=1").json()
            opt_by_id = {str(it["id"]): it for it in c_opt["items"]}
            check(opt_by_id["104"]["has_options"] is True and "약물 알러지" in opt_by_id["104"]["options_summary"], "옵션 있는 조제약 has_options·options_summary")
            check(tc.get("/api/menu?category_id=abc").status_code == 400, "/api/menu 잘못된 category_id → 400")
            check(tc.get("/api/menu?category_id=999").status_code == 404, "/api/menu 없는 category_id → 404")
            chat_html = tc.get("/chat").text
            check('id="openMenuBtn"' in chat_html and "📋 전체메뉴보기" in chat_html and 'id="menuModal"' in chat_html, "/chat 전체메뉴보기 버튼·모달")
            check('fetch("/api/menu")' in chat_html and 'fetch("/api/menu?category_id="' in chat_html, "/chat 전체메뉴 API 호출")
            check("addProductDirect(p);" in chat_html and "openOptionPicker(p, btn);" in chat_html and 'thumb.addEventListener("click", () => openProductGuide(p));' in chat_html, "/chat 메뉴 약 [담기]·복용법 모달 연동")
            check('placeholder="필요한 약 및 증상 입력해주세요"' in chat_html and "약 이름이나 증상을 적어주세요" not in chat_html and ".composer textarea::placeholder { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }" in chat_html, "/chat 입력창 안내 문구 한 줄(필요한 약 및 증상 입력해주세요)")
            check(
                "isChildCompoundedProduct" in chat_html and "optChildAge" in chat_html and "optChildWeight" in chat_html
                and "나이 (필수)" in chat_html and "몸무게 (필수)" in chat_html
                and "나이와 몸무게를 모두 입력해야" in chat_html,
                "/chat 소아 조제약 옵션 나이·몸무게 필수 입력(L25)",
            )

    finally:
        fake.shutdown()
        fake.server_close()

    total = RESULTS["pass"] + RESULTS["fail"]
    print("\n" + "=" * 50)
    print(f"결과: {RESULTS['pass']}/{total} 통과")
    if RESULTS["fail"]:
        print("실패 항목:")
        for label in RESULTS["failures"]:
            print("  -", label)
        return 1
    print("모든 오프라인 점검 통과 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
