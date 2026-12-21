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
from pathlib import Path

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
import orders
import shop_policy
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
    - delivery: 배달 여부, 배달 유형, 배달비(3km 이내 무료, 3km 이상 그랩 요금 기준), 최소주문금액(100,000동 이상),
      배달 예상시간, 결제방법, 우리약국 자체 주문 정책(policy_note)
    - order_policy: 자체 주문 정책 원문 (3km 이내 무료배송 / 3km 이상 그랩비 기준 / 최소주문 100,000동 이상 /
      결제·입금 계좌 / 배송중 주문취소 시 재주문 불가)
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
        "chat_endpoint": "/chat",
        "admin_endpoint": "/admin",
        "ai_chat": "configured" if chat_service.is_configured() else "missing_api_key",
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
# AI 답변 설정(사장님 추가 지침·첫 인사 공지) — 주문과 같은 SQLite 파일의 settings 테이블에 저장
ai_settings_store = ai_settings.AISettingsStore()
chat_limiter = SlidingWindowLimiter(_env_int("CHAT_RATE_LIMIT", 30), 60.0)
order_limiter = SlidingWindowLimiter(_env_int("ORDER_RATE_LIMIT", 20), 60.0)

# Claude Tool Use 도구 → 이 파일의 배달K 실시간 조회 함수 그대로 연결
chat_service = PharmacyChat({
    "get_shop_info": get_shop_info,
    "search_menu": search_menu,
    "list_categories": list_categories,
    "get_category_items": get_category_items,
    "get_sold_out_items": get_sold_out_items,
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


def _admin_authed(request: Request) -> bool:
    return admin_auth.verify_session(request.cookies.get(admin_auth.COOKIE_NAME)) is not None


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"ok": False, "code": "unauthorized", "error": "관리자 로그인이 필요합니다."},
        status_code=401,
    )


@mcp.custom_route("/chat", methods=["GET"])
async def chat_page(request: Request) -> Response:
    """고객용 AI 주문 상담 페이지."""
    return HTMLResponse(_read_web("chat.html"), headers={"Cache-Control": "no-cache"})


@mcp.custom_route("/admin", methods=["GET"])
async def admin_page(request: Request) -> Response:
    """약사용 주문판 페이지 (로그인은 /api/admin/login)."""
    return HTMLResponse(_read_web("admin.html"), headers={"Cache-Control": "no-cache"})


@mcp.custom_route("/shinhan-qr.jpg", methods=["GET"])
async def shinhan_qr_image(request: Request) -> Response:
    """계좌이체 안내에 쓰는 신한베트남은행 VietQR 이미지 (web/shinhan-qr.jpg)."""
    path = WEB_DIR / "shinhan-qr.jpg"
    if not path.is_file():
        return JSONResponse({"ok": False, "code": "not_found", "error": "QR 이미지를 찾을 수 없습니다."}, status_code=404)
    return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@mcp.custom_route("/api/status", methods=["GET"])
async def api_status(request: Request) -> Response:
    """웹 화면이 AI 상담 설정 여부 등을 확인한다."""
    return JSONResponse({
        "ok": True,
        "service": "woori-pharmacy-web-order",
        "version": VERSION,
        "shop_id": client.shop_id,
        "ai_configured": chat_service.is_configured(),
        "chat_model": chat_service.model,
        "chat_endpoint": "/chat",
        "admin_endpoint": "/admin",
        "time": now_iso(),
    })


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
    info = shop_policy.apply_shop_policy(info)
    try:
        settings = ai_settings_store.get()
        welcome_notice = settings.get("welcome_notice", ai_settings.DEFAULT_WELCOME_NOTICE)
        quick_replies = settings.get("quick_replies") or list(ai_settings.DEFAULT_QUICK_REPLIES)
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 매장 정보는 돌려준다
        log.exception("AI 설정(welcome_notice·quick_replies)을 읽지 못했습니다")
        welcome_notice = ai_settings.DEFAULT_WELCOME_NOTICE
        quick_replies = list(ai_settings.DEFAULT_QUICK_REPLIES)
    return JSONResponse({
        "ok": True,
        "shop": info.get("shop") or {},
        "status": info.get("status") or {},
        "hours": info.get("hours") or {},
        "delivery": info.get("delivery") or {},
        "order_policy": info.get("order_policy") or {},
        "welcome_notice": welcome_notice,
        "quick_replies": quick_replies,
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


@mcp.custom_route("/api/chat", methods=["POST"])
async def api_chat(request: Request) -> Response:
    """Claude Tool Use 기반 AI 주문 상담."""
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

    allowed, retry_after = chat_limiter.allow(_client_ip(request))
    if not allowed:
        return JSONResponse(
            {"ok": False, "code": "rate_limited", "reply": "메시지를 너무 빠르게 보내고 있어요. 잠시 후 다시 시도해 주세요."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    cart = payload.get("cart") if isinstance(payload.get("cart"), list) else None
    result = await run_in_threadpool(_chat_with_owner_instructions, messages, cart)
    return JSONResponse(result)


def _chat_with_owner_instructions(messages: list[dict[str, str]], cart: list[dict] | None) -> dict:
    """매 요청마다 저장된 사장님 지침을 새로 읽어 시스템 프롬프트에 반영한다."""
    try:
        custom_instructions = ai_settings_store.get().get("custom_instructions", "")
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 기본 지침으로 상담은 계속한다
        log.exception("AI 답변 설정을 읽지 못했습니다(기본 지침으로 진행)")
        custom_instructions = ""
    return chat_service.chat(messages, cart, custom_instructions=custom_instructions)


@mcp.custom_route("/api/orders", methods=["POST"])
async def api_create_order(request: Request) -> Response:
    """고객 주문 접수 → SQLite 저장, 주문번호 + order_token 반환."""
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "code": "bad_json", "error": "요청 형식이 올바르지 않습니다."}, status_code=400)
    try:
        clean = orders.validate_order_payload(payload)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)

    allowed, retry_after = order_limiter.allow(_client_ip(request))
    if not allowed:
        return JSONResponse(
            {"ok": False, "code": "rate_limited", "error": "주문 요청이 너무 많아요. 잠시 후 다시 시도해 주세요."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    # 우리약국 자체 주문 정책: 배달비는 3km 이내 무료(3km 이상은 그랩 요금 기준 별도 안내·청구)이므로
    # 주문 접수 시 배달비 0동으로 저장하고, 최소 주문금액 100,000동 이상을 검증한다.
    delivery_fee = 0
    min_order = shop_policy.MIN_ORDER_VND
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

    order, token = await run_in_threadpool(order_store.create_order, clean, delivery_fee)
    if telegram_configured():
        try:
            await run_in_threadpool(send_telegram, new_order_message(order))
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram 알림 전송 실패(무시): %s", exc)
    return JSONResponse(
        {"ok": True, "order_id": order["order_id"], "order_token": token, "order": order},
        status_code=201,
    )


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
    return JSONResponse({"ok": True, "order": order, "server_time": now_iso()})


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
    try:
        items = order_store.list_orders(status=status, limit=limit)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    return JSONResponse({
        "ok": True,
        "orders": items,
        "counts": order_store.status_counts(),
        "server_time": now_iso(),
    })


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
    try:
        order, changed = order_store.update_status(order_id, new_status)
    except orders.OrderError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": exc.message}, status_code=exc.status_code)
    return JSONResponse({"ok": True, "changed": changed, "order": order, "server_time": now_iso()})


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
