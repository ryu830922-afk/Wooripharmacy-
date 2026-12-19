# -*- coding: utf-8 -*-
"""실제 배달K 데이터로 끝까지 검증하는 스크립트 (E2E).

1) 이 프로젝트의 MCP 서버를 로컬 테스트 포트에 uvicorn 하위 프로세스로 띄운다.
2) 실제 HTTP로 /mcp 에 MCP Streamable HTTP 요청(initialize → notifications/initialized →
   tools/list → tools/call)을 보낸다.
3) 실제 배달K 우리약국(shop 7537) 공개 데이터가 오류 없이 돌아오는지 확인한다.
4) MCP_AUTH_TOKEN 을 켠 서버도 띄워 401/200 동작을 확인한다.
5) 끝나면 로컬 테스트 서버를 반드시 종료한다.

실행:
    python3 verify_live.py            # 기본 포트 8765, 8766
    python3 verify_live.py --port 9000
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
PROTOCOL_VERSION = "2025-06-18"
EXPECTED_TOOLS = ["get_shop_info", "search_menu", "list_categories", "get_category_items", "get_sold_out_items"]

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


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def start_server(port: int, extra_env: dict | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.pop("MCP_AUTH_TOKEN", None)
    env.update({
        "PYTHONUNBUFFERED": "1",
        "LOG_LEVEL": "WARNING",
        "MCP_LOG_LEVEL": "WARNING",
    })
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 40
    last_err = None
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read().decode("utf-8", "ignore") if proc.stdout else ""
            raise RuntimeError(f"서버가 일찍 종료됨 (code {proc.returncode}):\n{out[-2000:]}")
        try:
            resp = httpx.get(f"http://127.0.0.1:{port}/health", timeout=3)
            if resp.status_code == 200:
                return proc
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.3)
    stop_server(proc)
    raise RuntimeError(f"서버가 제때 뜨지 않음: {last_err}")


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


class McpHttp:
    """MCP Streamable HTTP(JSON 응답) 클라이언트 — 실제 Claude 커넥터가 보내는 모양."""

    def __init__(self, port: int, token: str | None = None) -> None:
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.client = httpx.Client(timeout=90)
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self._id = 0

    def close(self) -> None:
        self.client.close()

    def post(self, payload: dict, headers: dict | None = None) -> httpx.Response:
        merged = dict(self.headers)
        if headers:
            merged.update(headers)
        return self.client.post(self.url, json=payload, headers=merged)

    def request(self, method: str, params: dict | None = None, *, expect_result: bool = True):
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        started = time.time()
        resp = self.post(payload)
        elapsed = time.time() - started
        if resp.status_code != 200:
            raise RuntimeError(f"{method}: HTTP {resp.status_code} {resp.text[:300]}")
        body = resp.json()
        if expect_result and "result" not in body:
            raise RuntimeError(f"{method}: unexpected response {json.dumps(body, ensure_ascii=False)[:500]}")
        return body, elapsed, resp

    def initialize(self) -> tuple[dict, float, httpx.Response]:
        return self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "woori-verify-live", "version": "1.0"},
        })

    def initialized(self) -> httpx.Response:
        return self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call_tool(self, name: str, arguments: dict | None = None):
        body, elapsed, resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        result = body["result"]
        if result.get("isError"):
            raise RuntimeError(f"tool {name} returned isError: {result}")
        texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
        text = "\n".join(texts)
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = {"_raw": text}
        return data, elapsed, result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    port = args.port
    auth_port = port + 1

    print(f"프로젝트: {ROOT}")
    print(f"로컬 테스트 서버 포트: {port} (인증 켬 테스트: {auth_port})")

    server_proc = None
    auth_proc = None
    mcp = None
    auth_mcp = None
    try:
        # ------------------------------------------------------------------
        section("1. 로컬 서버 기동 + /health")
        server_proc = start_server(port, {
            "DELIVERYK_SHOP_ID": "7537",
            "CACHE_TTL_SECONDS": "45",
        })
        health = httpx.get(f"http://127.0.0.1:{port}/health", timeout=10).json()
        print("  /health →", json.dumps(health, ensure_ascii=False))
        check(health.get("status") == "ok", "/health status=ok")
        check(health.get("shop_id") == "7537", "/health shop_id=7537")
        check(health.get("auth") == "none", "MCP_AUTH_TOKEN 미설정 → auth=none (로그인 없음)")
        check(health.get("tools") == EXPECTED_TOOLS, "도구 5개가 health에 표시")
        root = httpx.get(f"http://127.0.0.1:{port}/", timeout=10).json()
        check(root.get("mcp_endpoint") == "/mcp", "루트 안내에 /mcp 표시")

        # ------------------------------------------------------------------
        section("2. MCP HTTP: initialize")
        mcp = McpHttp(port)
        body, elapsed, resp = mcp.initialize()
        result = body["result"]
        print(f"  initialize ({elapsed:.2f}s) → serverInfo={result.get('serverInfo')} protocolVersion={result.get('protocolVersion')}")
        check(result.get("serverInfo", {}).get("name") == "woori-pharmacy-deliveryk", "serverInfo.name")
        check(result.get("protocolVersion") in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"), f"protocolVersion {result.get('protocolVersion')}")
        check("tools" in (result.get("capabilities") or {}), "capabilities.tools")
        print("  Mcp-Session-Id 헤더:", resp.headers.get("mcp-session-id"))

        note = mcp.initialized()
        check(note.status_code in (200, 202, 204), f"notifications/initialized → HTTP {note.status_code}")

        # ------------------------------------------------------------------
        section("3. MCP HTTP: tools/list")
        body, elapsed, _ = mcp.request("tools/list", {})
        tools = body["result"].get("tools", [])
        names = [t["name"] for t in tools]
        print(f"  tools/list ({elapsed:.2f}s) → {names}")
        check(names == EXPECTED_TOOLS, "도구 목록 정확히 5개")
        for tool in tools:
            prop_count = len((tool.get("inputSchema") or {}).get("properties", {}))
            desc = (tool.get("description") or "").split("\n")[0][:60]
            print(f"    - {tool['name']}(인자 {prop_count}개): {desc}")

        # ------------------------------------------------------------------
        section("4. tools/call: get_shop_info")
        info, elapsed, _ = mcp.call_tool("get_shop_info")
        print(f"  get_shop_info ({elapsed:.2f}s) → {info.get('status', {}).get('summary')}")
        check(info.get("shop", {}).get("name") == "우리약국(호치민)", "상호 우리약국(호치민)")
        check(info.get("shop", {}).get("id") == "7537", "shop id 7537")
        check(info.get("hours", {}).get("open") == "08:00" and info.get("hours", {}).get("close") == "22:00", "영업시간 08:00~22:00")
        check(isinstance(info.get("status", {}).get("is_open_now"), bool), "is_open_now 값 있음")
        check("notice" in info.get("status", {}), "상태 공지 필드")
        check("min_order_vnd" in info.get("delivery", {}), "최소주문금액 필드")
        check("delivery_fee_vnd" in info.get("delivery", {}) and "estimated_time_text" in info.get("delivery", {}), "배달 정보 필드")
        check(bool(info.get("notices", {}).get("order_notice")), "주문 안내문 포함")
        check("fetched_at" in info, "fetched_at 포함")
        print("  status:", json.dumps(info["status"], ensure_ascii=False))
        print("  hours/delivery:", json.dumps({"hours": info["hours"], "delivery": info["delivery"]}, ensure_ascii=False))

        # ------------------------------------------------------------------
        section("5. tools/call: search_menu('타이레놀')")
        search, elapsed, _ = mcp.call_tool("search_menu", {"query": "타이레놀"})
        print(f"  search_menu ({elapsed:.2f}s) → total_matches={search.get('total_matches')} returned={search.get('returned')}")
        check(search.get("query") == "타이레놀", "query 에코")
        check(search.get("total_matches", 0) >= 1 and search.get("returned", 0) >= 1, "타이레놀 검색 결과 있음")
        items = search.get("items") or []
        check(all("타이레놀" in it.get("name", "") for it in items), "결과 상품명에 타이레놀 포함")
        check(all(it.get("price_vnd", 0) > 0 and it.get("price_text") for it in items), "모든 상품 가격(VND) 있음")
        check(all(it.get("status") in ("판매중", "품절", "판매중지") for it in items), "모든 상품 상태 판정 있음")
        check(all(it.get("category_name") for it in items), "카테고리 이름 있음")
        check(all("orderable_now" in it and "stock" in it for it in items), "주문가능 여부·재고 필드 있음")
        for it in items:
            print(f"    - [{it['status']}] {it['name']} | {it['price_text']} | 재고 {it['stock']} | {it['category_name']} | 설명 {len(it.get('description',''))}자")
        print("  품목 상세 예시:", json.dumps(items[1] if len(items) > 1 else items[0], ensure_ascii=False)[:700])

        # 캐시 확인: 같은 검색을 바로 다시 하면 빨리 돌아와야 한다
        search_again, elapsed2, _ = mcp.call_tool("search_menu", {"query": "타이레놀"})
        check(search_again.get("from_cache") is True, f"두 번째 검색은 캐시 사용 ({elapsed2:.2f}s)")

        # 옵션이 있는 조제약 검색도 확인 (옵션·설명 포함)
        adult, elapsed3, _ = mcp.call_tool("search_menu", {"query": "감기약", "limit": 3})
        print(f"  search_menu('감기약', limit=3) ({elapsed3:.2f}s) → {adult.get('returned')}개")
        check(adult.get("returned", 0) >= 1, "감기약 검색 결과")
        adult_with_opt = next((it for it in adult.get("items", []) if it.get("has_options")), None)
        check(adult_with_opt is not None, "옵션 있는 상품(조제약) 포함")
        if adult_with_opt:
            check(bool(adult_with_opt.get("options_summary")) and bool(adult_with_opt.get("description")), "옵션 요약 + 설명 포함")
            print("    옵션 상품 예:", adult_with_opt["name"], "|", adult_with_opt["options_summary"][:140])

        # ------------------------------------------------------------------
        section("6. tools/call: get_sold_out_items")
        sold, elapsed, _ = mcp.call_tool("get_sold_out_items")
        print(f"  get_sold_out_items ({elapsed:.2f}s) → {sold.get('summary')}")
        check(sold.get("scanned_products", 0) >= 500, f"공개 상품 스캔 수 {sold.get('scanned_products')}")
        check(sold.get("sold_out_count") == len(sold.get("sold_out") or []), "sold_out_count == 목록 길이")
        check(sold.get("paused_count") == len(sold.get("paused") or []), "paused_count == 목록 길이")
        check(all(x["status"] == "품절" for x in sold.get("sold_out") or []), "sold_out 항목 상태=품절")
        check(all(x["status"] == "판매중지" for x in sold.get("paused") or []), "paused 항목 상태=판매중지")
        print("  품절:", [(x["name"][:26], x.get("stock")) for x in (sold.get("sold_out") or [])[:10]])
        print("  판매중지 수:", sold.get("paused_count"))

        # ------------------------------------------------------------------
        section("7. tools/call: list_categories / get_category_items")
        cats, elapsed, _ = mcp.call_tool("list_categories")
        print(f"  list_categories ({elapsed:.2f}s) → {cats.get('category_count')}개 / 상품 {cats.get('total_products')}개")
        check(cats.get("category_count", 0) >= 20, "카테고리 20개 이상")
        check(cats.get("total_products", 0) >= 500, "전체 상품 수 500개 이상")

        cat_items, elapsed, _ = mcp.call_tool("get_category_items", {"category_name": "진통해열/소염제"})
        print(f"  get_category_items('진통해열/소염제') ({elapsed:.2f}s) → {cat_items.get('returned')}개 / 상태 {cat_items.get('status_counts')}")
        check(cat_items.get("category", {}).get("id") == "75742", "카테고리 해석(진통해열/소염제 = 75742)")
        check(cat_items.get("returned") == cat_items.get("total_in_category") and cat_items.get("returned", 0) >= 1, "카테고리 상품 전체 반환")
        check(all(it.get("price_vnd", 0) > 0 and it.get("status") in ("판매중", "품절", "판매중지") for it in cat_items.get("items", [])), "카테고리 항목 가격·상태 있음")

        cat_grid, _, _ = mcp.call_tool("get_category_items", {"category_name": "증상별 조제약"})
        check(cat_grid.get("category", {}).get("id") == "52616", "짧은 표시명('증상별 조제약')으로 카테고리 해석")

        cat_missing, _, _ = mcp.call_tool("get_category_items", {"category_name": "없는카테고리xyz"})
        check("error" in cat_missing and isinstance(cat_missing.get("available_categories"), list), "없는 카테고리 → error + 전체 목록")

        # ------------------------------------------------------------------
        section("8. 선택 인증 모드 (MCP_AUTH_TOKEN)")
        auth_proc = start_server(auth_port, {"MCP_AUTH_TOKEN": "test-token-1234", "CACHE_TTL_SECONDS": "45"})
        health_auth = httpx.get(f"http://127.0.0.1:{auth_port}/health", timeout=10).json()
        check(health_auth.get("auth") == "bearer", "/health auth=bearer")
        no_token = httpx.post(f"http://127.0.0.1:{auth_port}/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}},
        }, headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}, timeout=15)
        check(no_token.status_code == 401, f"토큰 없이 /mcp → 401 (실제 {no_token.status_code})")
        wrong = httpx.post(f"http://127.0.0.1:{auth_port}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                                    "Authorization": "Bearer wrong-token"}, timeout=15)
        check(wrong.status_code == 401, f"틀린 토큰 → 401 (실제 {wrong.status_code})")
        auth_mcp = McpHttp(auth_port, token="test-token-1234")
        body, _, _ = auth_mcp.initialize()
        check(body.get("result", {}).get("serverInfo", {}).get("name") == "woori-pharmacy-deliveryk", "맞는 Bearer 토큰 → initialize 200")
        auth_mcp.initialized()
        body, _, _ = auth_mcp.request("tools/list", {})
        check(len(body["result"].get("tools", [])) == 5, "맞는 Bearer 토큰 → tools/list 5개")
        health_public = httpx.get(f"http://127.0.0.1:{auth_port}/health", timeout=10)
        check(health_public.status_code == 200, "/health 는 토큰 없이도 200 (Render 헬스체크)")
        auth_mcp.close()
        auth_mcp = None
        stop_server(auth_proc)
        auth_proc = None
        time.sleep(0.5)
        check(not port_open(auth_port), f"인증 테스트 서버 종료 확인 (포트 {auth_port} 닫힘)")

    except Exception as exc:  # noqa: BLE001
        RESULTS["fail"] += 1
        RESULTS["failures"].append(f"예외: {exc}")
        print(f"\n예외 발생: {exc!r}")
    finally:
        if mcp is not None:
            mcp.close()
        if auth_mcp is not None:
            auth_mcp.close()
        stop_server(server_proc)
        stop_server(auth_proc)
        time.sleep(0.5)
        if not port_open(port) and not port_open(auth_port):
            print(f"\n로컬 테스트 서버 종료 확인: 포트 {port}, {auth_port} 모두 닫힘")
            RESULTS["pass"] += 1
        else:
            RESULTS["fail"] += 1
            RESULTS["failures"].append("로컬 테스트 서버가 아직 떠 있음")
            print("\n경고: 로컬 테스트 포트가 아직 열려 있습니다")

    total = RESULTS["pass"] + RESULTS["fail"]
    print("=" * 55)
    print(f"실제 배달K E2E 검증: {RESULTS['pass']}/{total} 통과")
    if RESULTS["fail"]:
        print("실패 항목:")
        for label in RESULTS["failures"]:
            print("  -", label)
        return 1
    print("실제 배달K 데이터 E2E 검증 통과 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
