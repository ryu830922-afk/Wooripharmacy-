# -*- coding: utf-8 -*-
"""📦 /admin [배달 종료건] 탭·건수 — 영업시간이 끝나면 탭에서만 비운다(DB 보관 유지).

연욱님 선택(2026-12-23): "배달 종료건 탭에서만 비우기 (이전 주문내역·검색 유지)".

- 베트남 시간 기준 월~토 22:00(영업 종료) 전: 오늘(YYYY-MM-DD) 완료된 completed 주문만 탭·건수에 표시
- 22:00 이후 · 일요일 · 어제 이전 완료 주문: 탭·건수에서 숨김(0건)
- DB 주문은 절대 삭제하지 않는다 — 이전 주문내역(/previous)·주문 내역 검색(/search)에서는 그대로 조회
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import orders as orders_mod
import shop_policy

VN_TZ = timezone(timedelta(hours=7))


def _vn(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, 0, tzinfo=VN_TZ)


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "Green Building, 144 Nam Hòa, Phước Long A, Thủ Đức",
        "address_detail": "Happy Valley Block I 1203호",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}],
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _set_status(store, order_id, status, at, reason=None):
    updated, _ = store.update_status(order_id, status, reason=reason, now=at)
    return updated


def _complete(store, order_id, at):
    for st in ("preparing", "delivering", "completed"):
        _set_status(store, order_id, st, at)
    return store.get_order(order_id)


# ---------------------------------------------------------------------------
# 1. 정책 경계 — shop_policy.completed_tab_visibility
# ---------------------------------------------------------------------------

def test_completed_tab_visibility_weekday_before_close_shows_only_today():
    info = shop_policy.completed_tab_visibility(_vn(2026, 12, 21, 12, 0))  # 월 12:00
    assert info["show_completed"] is True
    assert info["date"] == "2026-12-21"
    assert info["reason"] == ""
    assert info["after_close"] is False and info["weekly_holiday"] is False


def test_completed_tab_visibility_boundary_2159_and_2200():
    before = shop_policy.completed_tab_visibility(_vn(2026, 12, 21, 21, 59))
    assert before["show_completed"] is True
    at_close = shop_policy.completed_tab_visibility(_vn(2026, 12, 21, 22, 0))
    assert at_close["show_completed"] is False
    assert at_close["after_close"] is True
    assert at_close["reason"] == shop_policy.COMPLETED_TAB_HIDDEN_AFTER_CLOSE_REASON
    late = shop_policy.completed_tab_visibility(_vn(2026, 12, 23, 23, 30))
    assert late["show_completed"] is False


def test_completed_tab_visibility_sunday_is_hidden_and_saturday_is_shown():
    sat = shop_policy.completed_tab_visibility(_vn(2026, 12, 19, 12, 0))
    assert sat["show_completed"] is True
    sun = shop_policy.completed_tab_visibility(_vn(2026, 12, 20, 12, 0))
    assert sun["show_completed"] is False
    assert sun["weekly_holiday"] is True
    assert sun["reason"] == shop_policy.COMPLETED_TAB_HIDDEN_SUNDAY_REASON


def test_completed_local_date_prefers_completed_history_then_updated_at():
    assert orders_mod.completed_local_date({
        "updated_at": "2026-12-22T09:00:00+07:00",
        "history": [{"status": "pending", "at": "2026-12-21T10:00:00+07:00"},
                    {"status": "completed", "at": "2026-12-21T11:30:00+07:00"}],
    }) == "2026-12-21"
    # 완료 이력이 없는 예전 주문은 updated_at 날짜로 판단
    assert orders_mod.completed_local_date({"updated_at": "2026-12-21T15:00:00+07:00"}) == "2026-12-21"
    assert orders_mod.completed_local_date({}) == ""


# ---------------------------------------------------------------------------
# 2. /api/admin/orders — 탭·건수는 오늘 완료분만, 검색·이전 주문내역은 과거 완료 주문도 유지
# ---------------------------------------------------------------------------

def test_admin_orders_completed_tab_shows_only_today_completed_and_keeps_db_for_search_previous(
    client, tmp_store, stub_dk, monkeypatch
):
    _admin_login(client)
    # 저번 날(일 16:00) 완료된 주문 → 오늘(월 12:00) 기준 탭에서 숨김
    yesterday = _create(client, address_detail="어제 거 101호")
    _complete(tmp_store, yesterday["order_id"], _vn(2026, 12, 20, 16, 0))
    # 오늘(월 11:30) 완료된 주문 → 오늘 탭에 표시
    today = _create(client, address_detail="오늘 거 1203호")
    _complete(tmp_store, today["order_id"], _vn(2026, 12, 21, 11, 30))

    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 21, 12, 0))
    data = client.get("/api/admin/orders").json()
    assert data["ok"] is True
    ids = [o["order_id"] for o in data["orders"]]
    assert today["order_id"] in ids
    assert yesterday["order_id"] not in ids
    assert data["counts"]["completed"] == 1
    assert data["completed_tab"] == {"show": True, "date": "2026-12-21", "reason": "", "hidden": 1}

    # DB 에서는 지워지지 않는다 — 🔍 주문 내역 검색에는 어제 완료 주문도 그대로
    found = client.get("/api/admin/orders/search", params={"q": "홍길동"}).json()["orders"]
    by_id = {o["order_id"]: o for o in found}
    assert yesterday["order_id"] in by_id and today["order_id"] in by_id
    assert by_id[yesterday["order_id"]]["status"] == "completed"
    assert by_id[yesterday["order_id"]]["address_detail"] == "어제 거 101호"
    # 🔁 이전 주문내역(/previous)에도 어제 완료 주문이 그대로 조회된다
    prev = client.get(f"/api/admin/orders/{today['order_id']}/previous").json()
    assert prev["count"] == 1
    assert prev["previous_orders"][0]["order_id"] == yesterday["order_id"]
    assert prev["previous_orders"][0]["address_detail"] == "어제 거 101호"
    # 저장소 자체는 그대로 보관
    assert tmp_store.get_order(yesterday["order_id"])["status"] == "completed"


def test_admin_orders_completed_tab_empty_after_close_and_on_sunday_but_search_keeps_history(
    client, tmp_store, stub_dk, monkeypatch
):
    _admin_login(client)
    today = _create(client)
    _complete(tmp_store, today["order_id"], _vn(2026, 12, 21, 11, 30))

    # 영업 종료(22:00) 이후 → 배달 종료건 탭·건수 0건
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 21, 22, 0))
    late = client.get("/api/admin/orders").json()
    assert late["counts"]["completed"] == 0
    assert all(o["order_id"] != today["order_id"] for o in late["orders"])
    assert late["completed_tab"]["show"] is False
    assert late["completed_tab"]["reason"] == shop_policy.COMPLETED_TAB_HIDDEN_AFTER_CLOSE_REASON
    assert late["completed_tab"]["hidden"] == 1
    # 검색에서는 그대로 조회
    found = client.get("/api/admin/orders/search", params={"q": "0901234"}).json()["orders"]
    assert [o["order_id"] for o in found] == [today["order_id"]]

    # 일요일 → 역시 0건 (전날 토요일 완료 주문도 숨김)
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 20, 12, 0))
    sunday = client.get("/api/admin/orders", params={"status": "completed"}).json()
    assert sunday["counts"]["completed"] == 0
    assert sunday["orders"] == []
    assert sunday["completed_tab"]["show"] is False
    assert sunday["completed_tab"]["reason"] == shop_policy.COMPLETED_TAB_HIDDEN_SUNDAY_REASON
    # DB 보관은 그대로
    assert tmp_store.get_order(today["order_id"])["status"] == "completed"


def test_admin_orders_other_statuses_unaffected_by_completed_tab_filter(client, tmp_store, stub_dk, monkeypatch):
    _admin_login(client)
    pending = _create(client, phone="090 111 2222")
    cancelled = _create(client, phone="090 333 4444")
    _set_status(tmp_store, cancelled["order_id"], "cancelled", _vn(2026, 12, 20, 10, 0), reason="무응답")
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 21, 23, 0))
    data = client.get("/api/admin/orders").json()
    ids = [o["order_id"] for o in data["orders"]]
    # 진행 중 주문은 배달 종료건 탭 규칙(영업 종료 후 숨김)과 무관하게 그대로 표시된다
    assert pending["order_id"] in ids
    assert data["counts"]["pending"] == 1 and data["counts"]["completed"] == 0
    # 어제 취소 주문은 [주문 취소건] 자체 규칙(영업 종료 후 숨김)으로 숨김 — DB 보관은 그대로
    assert cancelled["order_id"] not in ids
    assert data["counts"]["cancelled"] == 0
    assert data["cancelled_tab"]["show"] is False
    assert tmp_store.get_order(cancelled["order_id"])["status"] == "cancelled"


# ---------------------------------------------------------------------------
# 3. /admin 화면 — 완료 탭 빈 목록 안내 · completed_tab 사용
# ---------------------------------------------------------------------------

def test_admin_completed_tab_empty_guide_and_state(client):
    html = client.get("/admin").text
    assert "state.completedTab = res.data.completed_tab || null;" in html
    assert "if (ct && ct.show === false) {" in html
    assert "영업시간이 끝나 배달 종료건 탭이 비워졌어요" in html
    assert "지난 완료 주문은 🔍 주문 내역 검색에서 볼 수 있어요." in html
    assert "오늘 완료된 배달 종료건이 없어요. 어제 이전 완료 주문은 🔍 주문 내역 검색에서 볼 수 있어요." in html
