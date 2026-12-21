# -*- coding: utf-8 -*-
"""/chat · /admin HTML 페이지와 /api/status · /api/shop."""

from __future__ import annotations

import pytest

import server
from conftest import StubDeliveryK
from deliveryk import DeliveryKError


def test_chat_page_served_as_mobile_html(client):
    resp = client.get("/chat")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "charset=utf-8" in resp.headers["content-type"].lower()
    html = resp.text
    assert "우리약국" in html
    assert 'name="viewport"' in html
    assert "/api/chat" in html
    assert "/api/orders" in html
    assert "/api/shop" in html
    assert "담기" in html
    assert "계좌이체" in html
    assert "5초" in html or "5000" in html
    # 배달비·최소주문금액 정책 안내 (첫 인사·장바구니·주문서)
    assert "3km 이내 무료 (3km 이상 그랩비 기준)" in html
    assert "100,000동 이상" in html
    assert "MIN_ORDER_VND = 100000" in html
    assert "최소 주문금액은 " in html and "이상이에요" in html
    # 사장님 첫 인사 공지(welcome_notice) → 첫 인사 말풍선 안 공지 박스
    assert "welcome_notice" in html
    assert "welcome-notice" in html
    assert "wn-head" in html and "wn-text" in html


def test_admin_page_served_as_html(client):
    resp = client.get("/admin")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    html = resp.text
    assert "우리약국(호치민) 주문판" in html
    assert "/api/admin/login" in html
    assert "/api/admin/orders" in html
    assert "알림음 테스트" in html
    assert "AudioContext" in html
    assert "noindex" in html
    # ⚙️ AI 답변 설정 섹션 (지침·첫 인사 공지 입력 + 저장·비우기 + API)
    assert "AI 답변 설정" in html
    assert "/api/admin/ai-settings" in html
    assert "customInstructions" in html and "custom_instructions" in html
    assert "welcomeNotice" in html and "welcome_notice" in html
    assert "사장님 추가 안내 지침" in html
    assert "첫 인사 공지" in html
    assert "비우기" in html
    assert "오늘 오후 2~4시 임시 휴무입니다" in html  # placeholder 예시


def test_api_status_without_api_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    data = client.get("/api/status").json()
    assert data["ok"] is True
    assert data["ai_configured"] is False
    assert data["chat_model"] == "claude-sonnet-5-5"
    assert data["chat_endpoint"] == "/chat"
    assert data["admin_endpoint"] == "/admin"
    assert data["shop_id"] == "7537"


def test_api_status_with_api_key_and_custom_model(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CLAUDE_MODEL", "claude-haiku-5-5")
    data = client.get("/api/status").json()
    assert data["ai_configured"] is True
    assert data["chat_model"] == "claude-haiku-5-5"


def test_api_shop_returns_live_fields_from_deliveryk_client(client, stub_dk):
    resp = client.get("/api/shop")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["shop"]["name"] == "우리약국(호치민)"
    assert data["status"]["is_open_now"] is True
    assert data["hours"]["open"] == "08:00"
    assert data["delivery"]["delivery_fee_vnd"] == 0
    assert data["delivery"]["delivery_fee_text"] == "3km 이내 무료 (3km 이상 그랩비 기준)"
    assert data["delivery"]["delivery_free_radius_km"] == 3
    assert data["delivery"]["min_order_vnd"] == 100000
    assert data["delivery"]["min_order_text"] == "100,000동 이상"
    assert data["order_policy"]["min_order_vnd"] == 100000
    assert "3km" in data["order_policy"]["delivery_fee_policy"]
    assert "phone" in data["shop"]
    assert data["welcome_notice"] == ""  # 사장님 첫 인사 공지 (기본은 비어 있음)


def test_api_shop_reports_delivery_error_friendly(client, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = client.get("/api/shop")
    assert resp.status_code == 502
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "deliveryk_error"
    assert "불러오지 못했습니다" in data["error"]


def test_api_shop_unexpected_exception_is_handled(client, monkeypatch):
    class Boom:
        shop_id = "7537"
        def get_shop_info(self):
            raise RuntimeError("kaboom")
    monkeypatch.setattr(server, "client", Boom())
    resp = client.get("/api/shop")
    assert resp.status_code == 502
    assert resp.json()["ok"] is False
