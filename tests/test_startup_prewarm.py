# -*- coding: utf-8 -*-
"""서버 시작 프리워밍 — 환율(warm_cache_async) + 배달K 메뉴/매장 워커 + lifespan 미들웨어 가드."""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import exchange_rate
import medicine_lookup
import server
from conftest import StubDeliveryK


def test_server_app_wraps_startup_warmup_middleware():
    assert isinstance(server.app, server.BearerAuthMiddleware)
    assert isinstance(server.app.app, server.StartupWarmupMiddleware)


def test_startup_warmup_is_disabled_under_pytest_by_default(monkeypatch):
    # conftest 가 STARTUP_WARMUP=0 으로 두고 pytest 를 import 한 상태
    assert server._startup_warmup_enabled() is False
    called = []
    monkeypatch.setattr(exchange_rate, "warm_cache_async", lambda: called.append("fx") or True)
    assert server.warm_startup_caches(block=True) is False
    assert called == []


def test_startup_warmup_env_flag_controls_enabled(monkeypatch):
    monkeypatch.setenv("STARTUP_WARMUP", "1")
    assert server._startup_warmup_enabled() is True
    monkeypatch.setenv("STARTUP_WARMUP", "0")
    assert server._startup_warmup_enabled() is False
    monkeypatch.delenv("STARTUP_WARMUP", raising=False)
    assert server._startup_warmup_enabled() is False  # pytest 로 import 된 상태에서는 기본 꺼짐


def test_warm_startup_caches_prewarms_exchange_and_deliveryk(monkeypatch):
    monkeypatch.setenv("STARTUP_WARMUP", "1")
    fx_calls = []
    monkeypatch.setattr(exchange_rate, "warm_cache_async", lambda: fx_calls.append(True) or True)
    monkeypatch.setattr(server, "client", StubDeliveryK())

    assert server.warm_startup_caches(block=True) is True
    assert fx_calls == [True]
    names = [call[0] for call in server.client.calls]
    assert "get_shop_info" in names
    assert "get_categories" in names


def test_warm_startup_caches_swallows_deliveryk_network_errors(monkeypatch):
    """배달K 가 완전히 죽어 있어도 시작 프리워밍은 예외 없이 조용히 끝난다."""
    monkeypatch.setenv("STARTUP_WARMUP", "1")
    fx_calls = []
    monkeypatch.setattr(exchange_rate, "warm_cache_async", lambda: fx_calls.append(True) or True)
    broken = StubDeliveryK(fail=True)
    monkeypatch.setattr(server, "client", broken)

    assert server.warm_startup_caches(block=True) is True
    assert fx_calls == [True]
    names = [call[0] for call in broken.calls]
    assert "get_shop_info" in names
    assert "get_categories" in names
    # 메뉴 인덱스가 실패해도 로딩 플래그가 풀려 다음 요청이 다시 시도할 수 있다
    with medicine_lookup._MENU_INDEX_LOCK:
        assert medicine_lookup._MENU_INDEX["loading"] is False


def test_warm_startup_caches_swallows_exchange_rate_startup_errors(monkeypatch):
    monkeypatch.setenv("STARTUP_WARMUP", "1")

    def _boom():
        raise RuntimeError("fx warm failed")

    monkeypatch.setattr(exchange_rate, "warm_cache_async", _boom)
    monkeypatch.setattr(server, "client", StubDeliveryK())
    assert server.warm_startup_caches(block=True) is True


def test_startup_warmup_middleware_triggers_once_on_lifespan(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "warm_startup_caches", lambda **kw: calls.append(kw) or True)

    async def home(request):
        return PlainTextResponse("ok")

    inner = Starlette(routes=[Route("/", home)])
    wrapped = server.StartupWarmupMiddleware(inner)
    with TestClient(wrapped) as tc:
        assert tc.get("/").text == "ok"
        assert tc.get("/").status_code == 200
    assert len(calls) == 1
    assert wrapped._warmed is True


def test_startup_warmup_middleware_passes_non_lifespan_requests(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "warm_startup_caches", lambda **kw: calls.append(kw) or True)

    async def home(request):
        return PlainTextResponse("hello")

    wrapped = server.StartupWarmupMiddleware(Starlette(routes=[Route("/", home)]))
    # lifespan 없이 직접 HTTP 요청만 보내는 경우 → warm 호출 없음, 응답 그대로
    tc = TestClient(wrapped)
    assert tc.get("/").text == "hello"
    assert calls == []
