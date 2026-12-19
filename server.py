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

import hmac
import json
import logging
import os

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from deliveryk import DeliveryKClient, DeliveryKError, now_iso

VERSION = "1.0.0"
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
    - delivery: 배달 여부, 배달 유형, 배달비, 최소주문금액(min_order_vnd), 배달 예상시간, 결제방법
    - shop: 상호·주소·전화번호·카카오톡 ID·평점
    - notices: 상태 공지, 주문 전 안내문(order_notice), 매장 소개

    배달K 공개 스토어프론트(shop 7537)를 최대 45초 캐시로 실시간 조회합니다. 읽기 전용입니다.
    """
    try:
        return _dumps(client.get_shop_info())
    except DeliveryKError as exc:
        return _error(f"배달K 매장 정보를 불러오지 못했습니다: {exc}")
    except Exception as exc:  # noqa: BLE001 - 도구는 예외 대신 메시지를 돌려준다
        log.exception("get_shop_info 실패")
        return _error(f"매장 정보를 불러오는 중 오류가 발생했습니다: {exc}")


@mcp.tool()
def search_menu(query: str, limit: int = 10) -> str:
    """우리약국(호치민) 배달K 메뉴에서 상품명·태그 키워드로 실시간 검색합니다.

    Args:
        query: 검색 키워드 (예: "타이레놀", "감기약", "비타민", "연고"). 상품명과 태그에서 찾습니다.
        limit: 돌려줄 최대 상품 수 (기본 10, 최대 30).

    각 상품에 id, 상품명(name), 가격(price_vnd, price_text), 판매 상태(status: 판매중/품절/판매중지),
    지금 바로 주문 가능한지(orderable_now), 재고(stock, stock_tracked), 카테고리(category_name),
    옵션 요약(options_summary)과 옵션 상세(options), 상품 설명(description), 사진(image_url)이 포함됩니다.
    가격은 베트남 동(VND)입니다.
    """
    query = (query or "").strip()
    if not query:
        return _error("검색어(query)를 입력해 주세요. 예: 타이레놀")
    try:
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
            예: "진통해열/소염제", "증상별 조제약", "감기", "다이어트주사제"
        on_sale_only: true 이면 현재 판매중인 상품만 돌려줍니다 (기본 false: 판매중지·품절 포함).

    여러 카테고리가 일치하면 candidates 목록을, 없으면 available_categories(전체 이름)를 돌려줍니다.
    각 상품에는 id, 상품명, 가격(price_vnd), 판매 상태(status), orderable_now, 재고(stock), 옵션 요약이 포함됩니다.
    """
    category_name = (category_name or "").strip()
    if not category_name:
        return _error("카테고리 이름(category_name)을 입력해 주세요. list_categories 로 목록을 먼저 확인할 수 있습니다.")
    try:
        result = client.get_category_items(category_name, on_sale_only=bool(on_sale_only))
        if result.get("error"):
            result["fetched_at"] = now_iso()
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
        "time": now_iso(),
    })


@mcp.custom_route("/", methods=["GET"])
async def index(request: Request) -> Response:
    return JSONResponse({
        "service": "우리약국(호치민) 배달K 실시간 MCP 서버",
        "version": VERSION,
        "mcp_endpoint": "/mcp",
        "health_endpoint": "/health",
        "auth": "Authorization: Bearer <MCP_AUTH_TOKEN>" if AUTH_TOKEN else "none (로그인 없음)",
        "tools": TOOL_NAMES,
    })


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


_base_app = mcp.streamable_http_app()
app = BearerAuthMiddleware(_base_app, AUTH_TOKEN)


if __name__ == "__main__":
    # 로컬에서 `python server.py` 로도 실행할 수 있게 한다 (기본 포트 8000).
    import uvicorn

    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")))
