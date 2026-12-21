# -*- coding: utf-8 -*-
"""기존 /health · /mcp · 루트 안내가 그대로 동작하는지 (회귀 방지)."""

from __future__ import annotations

import asyncio

import pytest
from starlette.testclient import TestClient

import server
from conftest import TOOL_NAMES

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def _mcp_post(client, body):
    return client.post("/mcp", json=body, headers=MCP_HEADERS)


def test_health_ok_and_existing_fields(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["service"] == "woori-pharmacy-deliveryk-mcp"
    assert data["shop_id"] == "7537"
    assert data["mcp_endpoint"] == "/mcp"
    assert data["auth"] == "none"
    assert data["tools"] == TOOL_NAMES
    assert data["cache_ttl_seconds"] == 45


def test_health_reports_new_web_endpoints(client):
    data = client.get("/health").json()
    assert data["chat_endpoint"] == "/chat"
    assert data["admin_endpoint"] == "/admin"
    assert data["ai_chat"] == "missing_api_key"
    assert data["admin_password"] == "default"
    assert data["version"] == "1.2.0"


def test_root_json_for_api_clients(client):
    resp = client.get("/", headers={"Accept": "*/*"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["mcp_endpoint"] == "/mcp"
    assert data["health_endpoint"] == "/health"
    assert data["chat_endpoint"] == "/chat"
    assert data["admin_endpoint"] == "/admin"
    assert data["tools"] == TOOL_NAMES


def test_root_redirects_browser_to_chat(client):
    resp = client.get("/", headers={"Accept": "text/html,application/xhtml+xml"}, follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "/chat"


def test_mcp_initialize_and_tools_list_still_work(client):
    init = _mcp_post(client, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    })
    assert init.status_code == 200, init.text
    payload = init.json()
    result = payload["result"]
    assert result["serverInfo"]["name"] == "woori-pharmacy-deliveryk"
    assert "tools" in result["capabilities"]

    tools = _mcp_post(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert tools.status_code == 200, tools.text
    names = [t["name"] for t in tools.json()["result"]["tools"]]
    assert names == TOOL_NAMES


def test_mcp_registered_tools_exactly_five():
    names = [t.name for t in asyncio.run(server.mcp.list_tools())]
    assert names == TOOL_NAMES


def test_mcp_bearer_auth_still_guards_only_mcp(client):
    guarded = TestClient(server.BearerAuthMiddleware(server._base_app, "secret-token"))
    body = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    }
    assert guarded.post("/mcp", json=body, headers=MCP_HEADERS).status_code == 401
    assert guarded.post("/mcp", json=body, headers={**MCP_HEADERS, "Authorization": "Bearer wrong"}).status_code == 401
    ok = guarded.post("/mcp", json=body, headers={**MCP_HEADERS, "Authorization": "Bearer secret-token"})
    assert ok.status_code == 200
    # /health 와 /chat 은 토큰 없이 열린다
    assert guarded.get("/health").status_code == 200
    assert guarded.get("/chat").status_code == 200


def test_first_message_is_still_stateless_json(client, stub_dk):
    """기존 MCP 도구는 그대로 배달K 클라이언트(server.client)를 쓴다."""
    resp = _mcp_post(client, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "get_shop_info", "arguments": {}},
    })
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    import json
    data = json.loads(result["content"][0]["text"])
    assert data["shop"]["name"] == "우리약국(호치민)"
    assert stub_dk.calls and stub_dk.calls[0][0] == "get_shop_info"
    # 우리약국 자체 주문 정책이 MCP get_shop_info 결과에도 반영된다
    assert data["delivery"]["min_order_vnd"] == 100000
    assert data["delivery"]["delivery_fee_text"] == (
        "호치민 전역 배달 가능 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · "
        "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · "
        "빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동"
    )
    assert data["delivery"]["delivery_zone_free_min_vnd"] == 500000
    assert data["order_policy"]["delivery_free_radius_km"] == 2.5
