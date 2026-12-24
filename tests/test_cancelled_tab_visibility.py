# -*- coding: utf-8 -*-
"""🗂️ /admin [주문 취소건] 탭·건수 — [배달 종료건] 과 똑같이 영업시간이 끝나면 탭에서만 비운다(DB 보관 유지).

연욱님 선택(2026-12-24): "배달 종료건과 똑같이 영업 종료 후·다음 날 자동 비우기 (검색·DB 유지)".
(어제 취소된 WR-20261223-015 가 모바일 /admin [주문 취소건] 탭에 남아 있던 문제)

- 베트남 시간 기준 월~토 22:00(영업 종료) 전: 오늘(YYYY-MM-DD) 취소된 cancelled 주문만 탭·건수에 표시
- 22:00 이후 · 일요일 · 📅 임시 휴무일 · 어제 이전 취소 주문: 탭·건수에서 숨김(0건)
- DB 주문은 절대 삭제하지 않는다 — 주문 내역 검색(/search)에서는 과거 취소 주문 그대로 조회
"""

from __future__ import annotations

import re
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


def _cancel(store, order_id, at, reason="무응답"):
    updated, _ = store.update_status(order_id, "cancelled", reason=reason, now=at)
    return updated


# ---------------------------------------------------------------------------
# 1. 정책 경계 — shop_policy.cancelled_tab_visibility
# ---------------------------------------------------------------------------

def test_cancelled_tab_visibility_weekday_before_close_shows_only_today():
    info = shop_policy.cancelled_tab_visibility(_vn(2026, 12, 24, 12, 0))  # 목 12:00
    assert info["show_cancelled"] is True
    assert info["date"] == "2026-12-24"
    assert info["reason"] == ""
    assert info["after_close"] is False and info["weekly_holiday"] is False
    assert info["custom_holiday"] is False


def test_cancelled_tab_visibility_boundary_2159_and_2200():
    before = shop_policy.cancelled_tab_visibility(_vn(2026, 12, 24, 21, 59))
    assert before["show_cancelled"] is True
    at_close = shop_policy.cancelled_tab_visibility(_vn(2026, 12, 24, 22, 0))
    assert at_close["show_cancelled"] is False
    assert at_close["after_close"] is True
    assert at_close["reason"] == shop_policy.CANCELLED_TAB_HIDDEN_AFTER_CLOSE_REASON
    late = shop_policy.cancelled_tab_visibility(_vn(2026, 12, 23, 23, 30))
    assert late["show_cancelled"] is False


def test_cancelled_tab_visibility_sunday_is_hidden_and_saturday_is_shown():
    sat = shop_policy.cancelled_tab_visibility(_vn(2026, 12, 19, 12, 0))
    assert sat["show_cancelled"] is True
    sun = shop_policy.cancelled_tab_visibility(_vn(2026, 12, 20, 12, 0))
    assert sun["show_cancelled"] is False
    assert sun["weekly_holiday"] is True
    assert sun["reason"] == shop_policy.CANCELLED_TAB_HIDDEN_SUNDAY_REASON


def test_cancelled_tab_visibility_custom_holiday_is_hidden():
    info = shop_policy.cancelled_tab_visibility(
        _vn(2026, 12, 22, 12, 0), holidays=[{"date": "2026-12-22", "reason": "재고 정리"}]
    )
    assert info["show_cancelled"] is False
    assert info["custom_holiday"] is True
    assert info["holiday_reason"] == "재고 정리"
    assert info["reason"] == "임시 휴무일(재고 정리)"
    # 다른 날은 영향 없음
    other = shop_policy.cancelled_tab_visibility(
        _vn(2026, 12, 23, 12, 0), holidays=[{"date": "2026-12-22", "reason": "재고 정리"}]
    )
    assert other["show_cancelled"] is True


def test_cancelled_local_date_prefers_cancelled_history_then_updated_at():
    assert orders_mod.cancelled_local_date({
        "updated_at": "2026-12-24T09:00:00+07:00",
        "history": [{"status": "pending", "at": "2026-12-23T19:00:00+07:00"},
                    {"status": "cancelled", "at": "2026-12-23T20:29:00+07:00"}],
    }) == "2026-12-23"
    # 취소 이력이 없는 예전 주문은 updated_at 날짜로 판단
    assert orders_mod.cancelled_local_date({"updated_at": "2026-12-23T20:29:00+07:00"}) == "2026-12-23"
    assert orders_mod.cancelled_local_date({}) == ""


# ---------------------------------------------------------------------------
# 2. /api/admin/orders — 탭·건수는 오늘 취소분만, 검색은 과거 취소 주문도 유지
# ---------------------------------------------------------------------------

def test_admin_orders_cancelled_tab_hides_yesterday_and_shows_today(
    client, tmp_store, stub_dk, monkeypatch
):
    _admin_login(client)
    # 어제(12-23 20:29) 취소된 주문 (WR-20261223-015 와 같은 상황) → 오늘(목 12-24 10:00) 탭에서 숨김
    yesterday = _create(client, address_detail="어제 취소 101호")
    _cancel(tmp_store, yesterday["order_id"], _vn(2026, 12, 23, 20, 29), reason="무응답")
    # 오늘(12-24 09:30) 취소된 주문 → 오늘 탭에 표시
    today = _create(client, address_detail="오늘 취소 1203호")
    _cancel(tmp_store, today["order_id"], _vn(2026, 12, 24, 9, 30), reason="재고소진")

    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 24, 10, 0))
    data = client.get("/api/admin/orders").json()
    assert data["ok"] is True
    ids = [o["order_id"] for o in data["orders"]]
    assert today["order_id"] in ids
    assert yesterday["order_id"] not in ids
    assert data["counts"]["cancelled"] == 1
    assert data["cancelled_tab"] == {"show": True, "date": "2026-12-24", "reason": "", "hidden": 1}

    # 탭 필터(status=cancelled)로 불러도 오늘 취소분만 온다
    only = client.get("/api/admin/orders", params={"status": "cancelled"}).json()
    assert [o["order_id"] for o in only["orders"]] == [today["order_id"]]
    assert only["counts"]["cancelled"] == 1
    assert only["cancelled_tab"]["hidden"] == 1

    # DB 에서는 지워지지 않는다 — 🔍 주문 내역 검색에는 어제 취소 주문도 그대로 (WR-20261223-015)
    found = client.get("/api/admin/orders/search", params={"q": "홍길동"}).json()["orders"]
    by_id = {o["order_id"]: o for o in found}
    assert yesterday["order_id"] in by_id and today["order_id"] in by_id
    assert by_id[yesterday["order_id"]]["status"] == "cancelled"
    assert by_id[yesterday["order_id"]]["cancel_reason"] == "무응답"
    assert by_id[yesterday["order_id"]]["address_detail"] == "어제 취소 101호"
    # 저장소 자체는 그대로 보관
    assert tmp_store.get_order(yesterday["order_id"])["status"] == "cancelled"


def test_admin_orders_cancelled_tab_empty_after_close_sunday_holiday_but_search_keeps_history(
    client, tmp_store, stub_dk, monkeypatch
):
    _admin_login(client)
    today = _create(client)
    _cancel(tmp_store, today["order_id"], _vn(2026, 12, 24, 9, 30), reason="무응답")

    # 영업 종료(22:00) 이후 → 주문 취소건 탭·건수 0건
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 24, 22, 0))
    late = client.get("/api/admin/orders").json()
    assert late["counts"]["cancelled"] == 0
    assert all(o["order_id"] != today["order_id"] for o in late["orders"])
    assert late["cancelled_tab"]["show"] is False
    assert late["cancelled_tab"]["reason"] == shop_policy.CANCELLED_TAB_HIDDEN_AFTER_CLOSE_REASON
    assert late["cancelled_tab"]["hidden"] == 1
    # 검색에서는 그대로 조회
    found = client.get("/api/admin/orders/search", params={"q": "0901234"}).json()["orders"]
    assert [o["order_id"] for o in found] == [today["order_id"]]

    # 일요일 → 역시 0건 (전날 토요일 취소 주문도 숨김)
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 20, 12, 0))
    sunday = client.get("/api/admin/orders", params={"status": "cancelled"}).json()
    assert sunday["counts"]["cancelled"] == 0
    assert sunday["orders"] == []
    assert sunday["cancelled_tab"]["show"] is False
    assert sunday["cancelled_tab"]["reason"] == shop_policy.CANCELLED_TAB_HIDDEN_SUNDAY_REASON

    # 📅 임시 휴무일(12-24 재고 정리) → 평일 낮에도 탭 비움
    tmp_store.add_shop_holiday("2026-12-24", "재고 정리")
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 24, 12, 0))
    holiday = client.get("/api/admin/orders", params={"status": "cancelled"}).json()
    assert holiday["counts"]["cancelled"] == 0
    assert holiday["orders"] == []
    assert holiday["cancelled_tab"]["show"] is False
    assert holiday["cancelled_tab"]["reason"] == "임시 휴무일(재고 정리)"
    assert holiday["cancelled_tab"]["hidden"] == 1
    # DB 보관·검색은 그대로
    assert tmp_store.get_order(today["order_id"])["status"] == "cancelled"
    found2 = client.get("/api/admin/orders/search", params={"q": "홍길동"}).json()["orders"]
    assert [o["order_id"] for o in found2] == [today["order_id"]]


def test_admin_orders_cancelled_tab_filter_does_not_touch_other_statuses(
    client, tmp_store, stub_dk, monkeypatch
):
    _admin_login(client)
    pending = _create(client, phone="090 111 2222")
    preparing = _create(client, phone="090 222 3333")
    tmp_store.update_status(preparing["order_id"], "preparing", now=_vn(2026, 12, 24, 9, 0))
    completed = _create(client, phone="090 555 6666")
    for st in ("preparing", "delivering", "completed"):
        tmp_store.update_status(completed["order_id"], st, now=_vn(2026, 12, 24, 9, 30))
    yesterday_cancelled = _create(client, phone="090 333 4444")
    _cancel(tmp_store, yesterday_cancelled["order_id"], _vn(2026, 12, 23, 20, 29), reason="무응답")

    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 24, 10, 0))
    data = client.get("/api/admin/orders").json()
    ids = [o["order_id"] for o in data["orders"]]
    # 진행 중·완료 주문은 그대로 보이고, 어제 취소 주문만 빠진다
    assert pending["order_id"] in ids
    assert preparing["order_id"] in ids
    assert completed["order_id"] in ids
    assert yesterday_cancelled["order_id"] not in ids
    assert data["counts"]["pending"] == 1 and data["counts"]["preparing"] == 1
    assert data["counts"]["completed"] == 1 and data["counts"]["cancelled"] == 0


def test_admin_orders_cancelled_auto_cancel_counts_as_cancelled_today(
    client, tmp_store, stub_dk, monkeypatch
):
    """10분 무응답 자동 취소도 cancelled 이력이 남아 오늘 탭·건수에 포함된다."""
    _admin_login(client)
    order = _create(client, phone="090 777 8888")
    tmp_store.update_status(order["order_id"], "preparing", now=_vn(2026, 12, 24, 9, 0))
    tmp_store.update_status(order["order_id"], "delivering", now=_vn(2026, 12, 24, 9, 5))
    tmp_store.mark_driver_arrived_by_admin(order["order_id"], now=_vn(2026, 12, 24, 9, 10))
    # 도착 10분 뒤 자동 취소
    result = tmp_store.claim_arrival_escalation(order["order_id"], now=_vn(2026, 12, 24, 9, 21))
    assert result and result["auto_cancelled"] is True

    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 24, 9, 30))
    data = client.get("/api/admin/orders").json()
    by_id = {o["order_id"]: o for o in data["orders"]}
    assert by_id[order["order_id"]]["status"] == "cancelled"
    assert by_id[order["order_id"]]["arrival_auto_cancelled"] is True
    assert data["counts"]["cancelled"] == 1
    assert data["cancelled_tab"] == {"show": True, "date": "2026-12-24", "reason": "", "hidden": 0}


# ---------------------------------------------------------------------------
# 3. /admin 화면 — 취소건 탭 빈 목록 안내 · cancelled_tab 사용
# ---------------------------------------------------------------------------

def test_admin_cancelled_tab_empty_guide_and_state(client):
    html = client.get("/admin").text
    assert "state.cancelledTab = res.data.cancelled_tab || null;" in html
    assert "cancelledTab: null," in html
    assert "if (ct2 && ct2.show === false) {" in html
    assert "영업시간이 끝나 주문 취소건 탭이 비워졌어요" in html
    assert "지난 취소 주문은 🔍 주문 내역 검색에서 볼 수 있어요." in html
    assert "오늘 취소된 주문이 없어요. 어제 이전 취소 주문은 🔍 주문 내역 검색에서 볼 수 있어요." in html
    assert "주문 취소건이 없어요. 취소된 주문(10분 무응답 자동 취소 포함)은 여기에 보관돼요." in html


def test_inline_js_parses_with_esprima_cancelled_tab(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/admin").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
