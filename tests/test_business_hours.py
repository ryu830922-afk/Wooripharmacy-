# -*- coding: utf-8 -*-
"""영업·배달 가능 시간 기준 주문 차단.

기준 (베트남 시간 Asia/Ho_Chi_Minh):
- 영업시간: 월~토 08:00~22:00
- 배달 가능·주문 접수 시간: 월~토 08:00~21:40 (08:00 <= now < 21:40 만 허용, 21:40부터 차단)
- 매주 일요일 정기휴무 (2027년 1월 3일부터, is_shop_open 은 모든 일요일 False)

검증:
- shop_policy.is_shop_open(now) 경계: 08:00/21:39 허용, 21:40/07:59 차단, 일요일 차단
- GET /api/shop 의 is_open · is_delivery_open · 영업/배달시간 라벨
- POST /api/orders 영업시간 외·일요일 400 closed_hours
- AI 시스템 프롬프트 영업·배달 가능 시간 및 영업 여부 반영
- web/chat.html 상태 배지·주문 접수 차단 안내
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import ai_chat
import shop_policy
import server

VN_TZ = timezone(timedelta(hours=7))

# 2026-12-19 토요일 / 2026-12-20 일요일 / 2026-12-21 월요일 / 2027-01-03 일요일
SAT_DAY = 19
SUN_DAY = 20
MON_DAY = 21

CLOSED_MESSAGE = (
    "지금은 영업·배달 가능 시간이 아닙니다. "
    "(영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무)"
)
FULL_LABEL = "영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무"


def _vn(hour: int, minute: int = 0, second: int = 0, day: int = MON_DAY, *, year: int = 2026) -> datetime:
    return datetime(year, 12 if year == 2026 else 1, day, hour, minute, second, tzinfo=VN_TZ)


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "영업시간 테스트",
        "items": [
            {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8},
        ],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. is_shop_open / is_delivery_open 경계 — 월~토 08:00~21:40, 일요일 정기휴무
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "now, expected",
    [
        # 월요일 경계 — 08:00 허용, 21:39 허용, 21:40 차단, 07:59 차단
        (_vn(8, 0, 0), True),
        (_vn(8, 0, 1), True),
        (_vn(12, 0, 0), True),
        (_vn(21, 39, 59), True),
        (_vn(21, 40, 0), False),
        (_vn(21, 40, 1), False),
        (_vn(21, 59, 59), False),
        (_vn(22, 0, 0), False),
        (_vn(7, 59, 59), False),
        (_vn(0, 0, 0), False),
        # 토요일은 영업·배달함
        (_vn(8, 0, 0, day=SAT_DAY), True),
        (_vn(21, 39, 59, day=SAT_DAY), True),
        (_vn(21, 40, 0, day=SAT_DAY), False),
        (_vn(7, 59, 59, day=SAT_DAY), False),
        # 일요일은 영업·배달 시간 안이어도 정기휴무
        (_vn(8, 0, 0, day=SUN_DAY), False),
        (_vn(12, 0, 0, day=SUN_DAY), False),
        (_vn(21, 39, 59, day=SUN_DAY), False),
        # 2027-01-03(일) 정기휴무 시작일도 일요일이라 차단
        (_vn(12, 0, 0, day=3, year=2027), False),
    ],
)
def test_is_shop_open_and_delivery_open_boundaries(now, expected):
    assert shop_policy.is_shop_open(now) is expected
    assert shop_policy.is_delivery_open(now) is expected


def test_is_shop_open_converts_timezones_and_treats_naive_as_vietnam_time():
    # UTC 01:00 = 호치민 월요일 08:00 → 허용
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)) is True
    # UTC 14:39:59 = 호치민 월요일 21:39:59 → 허용
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 14, 39, 59, tzinfo=timezone.utc)) is True
    # UTC 14:40 = 호치민 월요일 21:40 → 차단
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc)) is False
    # UTC 15:00 = 호치민 월요일 22:00 → 차단
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)) is False
    # UTC 05:00 = 호치민 일요일 12:00 → 일요일 정기휴무
    assert shop_policy.is_shop_open(datetime(2026, 12, 20, 5, 0, tzinfo=timezone.utc)) is False
    # 타임존 없는 시각은 호치민 시간으로 간주
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 7, 59)) is False
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 8, 0)) is True
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 21, 39)) is True
    assert shop_policy.is_shop_open(datetime(2026, 12, 21, 21, 40)) is False
    assert shop_policy.is_shop_open(datetime(2026, 12, 20, 12, 0)) is False


def test_is_shop_open_default_uses_vn_now(monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 39, 59))
    assert shop_policy.is_shop_open() is True
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 40, 0))
    assert shop_policy.is_shop_open() is False
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(22, 0, 0))
    assert shop_policy.is_shop_open() is False
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(7, 59, 59))
    assert shop_policy.is_shop_open() is False
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(8, 0, 0))
    assert shop_policy.is_shop_open() is True
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=SUN_DAY))
    assert shop_policy.is_shop_open() is False


def test_business_hours_constants_include_delivery_cutoff_and_sunday_holiday():
    assert shop_policy.BUSINESS_HOURS_LABEL == "08:00~22:00"
    assert shop_policy.DELIVERY_HOURS_LABEL == "08:00~21:40"
    assert shop_policy.BUSINESS_HOURS_START_TEXT == "08:00"
    assert shop_policy.BUSINESS_HOURS_END_TEXT == "22:00"
    assert shop_policy.DELIVERY_HOURS_START_TEXT == "08:00"
    assert shop_policy.DELIVERY_HOURS_END_TEXT == "21:40"
    assert shop_policy.BUSINESS_DAYS_LABEL == "월~토"
    assert shop_policy.DELIVERY_DAYS_LABEL == "월~토"
    assert shop_policy.WEEKLY_HOLIDAY_WEEKDAY == 6
    assert shop_policy.WEEKLY_HOLIDAY_START_DATE == "2027-01-03"
    assert shop_policy.BUSINESS_HOURS_FULL_LABEL == FULL_LABEL
    assert shop_policy.CLOSED_HOURS_MESSAGE == CLOSED_MESSAGE
    assert shop_policy.CLOSED_HOURS_MESSAGE.startswith("지금은 영업·배달 가능 시간이 아닙니다.")
    assert "영업시간: 월~토 08:00~22:00" in shop_policy.CLOSED_HOURS_MESSAGE
    assert "배달 가능 시간: 08:00~21:40" in shop_policy.CLOSED_HOURS_MESSAGE
    assert "일요일 정기휴무" in shop_policy.CLOSED_HOURS_MESSAGE
    assert "배달 가능 시간" in shop_policy.CLOSED_HOURS_AI_GUIDE
    assert "08:00~21:40" in shop_policy.CLOSED_HOURS_AI_GUIDE
    assert "일요일 정기휴무" in shop_policy.CLOSED_HOURS_AI_GUIDE
    assert shop_policy.ORDER_HOURS_GUIDE_TEXT == (
        "배달 가능 시간(월~토 08:00~21:40)에만 주문이 가능하며, 영업시간 외 및 일요일 정기휴무에는 주문이 어렵습니다."
    )
    assert shop_policy.ORDER_HOURS_GUIDE_TEXT in shop_policy.BUSINESS_HOURS_POLICY_TEXT
    assert "상담·증상" not in shop_policy.BUSINESS_HOURS_POLICY_TEXT
    assert "장바구니 담기는 가능" not in shop_policy.BUSINESS_HOURS_POLICY_TEXT
    assert "언제든" not in shop_policy.BUSINESS_HOURS_POLICY_TEXT


# ---------------------------------------------------------------------------
# 2. GET /api/shop · MCP get_shop_info
# ---------------------------------------------------------------------------


def test_api_shop_reports_is_open_is_delivery_open_and_hours(client, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0))
    data = client.get("/api/shop").json()
    assert data["ok"] is True
    assert data["is_open"] is True
    assert data["is_delivery_open"] is True
    assert data["business_hours_label"] == "08:00~22:00"
    assert data["delivery_hours_label"] == "08:00~21:40"
    assert data["business_hours_full_label"] == FULL_LABEL
    assert data["business_hours"]["is_open"] is True
    assert data["business_hours"]["is_delivery_open"] is True
    assert data["business_hours"]["start"] == "08:00"
    assert data["business_hours"]["end"] == "22:00"
    assert data["business_hours"]["delivery_start"] == "08:00"
    assert data["business_hours"]["delivery_end"] == "21:40"
    assert data["business_hours"]["delivery_hours_label"] == "08:00~21:40"
    assert data["business_hours"]["delivery_hours_full_label"] == "월~토 08:00~21:40"
    assert data["business_hours"]["weekly_holiday_text"] == "일요일 정기휴무"
    assert data["business_hours"]["weekly_holiday_start_date"] == "2027-01-03"
    assert data["business_hours"]["timezone"] == "Asia/Ho_Chi_Minh"
    assert data["order_policy"]["business_hours_label"] == "08:00~22:00"
    assert data["order_policy"]["delivery_hours_label"] == "08:00~21:40"
    assert data["order_policy"]["weekly_holiday_start_date"] == "2027-01-03"
    assert data["hours"]["open"] == "08:00" and data["hours"]["close"] == "22:00"

    # 21:40(월요일) → 배달 주문 차단
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 40, 0))
    closed = client.get("/api/shop").json()
    assert closed["is_open"] is False
    assert closed["is_delivery_open"] is False
    assert closed["business_hours"]["is_open"] is False
    assert closed["business_hours"]["is_delivery_open"] is False
    assert closed["business_hours_label"] == "08:00~22:00"
    assert closed["delivery_hours_label"] == "08:00~21:40"
    assert closed["closed_hours_message"] == CLOSED_MESSAGE

    # 일요일 12:00 → 정기휴무
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=SUN_DAY))
    sunday = client.get("/api/shop").json()
    assert sunday["is_open"] is False
    assert sunday["is_delivery_open"] is False
    assert sunday["business_hours"]["is_weekly_holiday"] is True


def test_api_shop_is_open_reflects_boundary_times(client, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(7, 59, 59))
    assert client.get("/api/shop").json()["is_open"] is False
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(8, 0, 0))
    assert client.get("/api/shop").json()["is_open"] is True
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 39, 59))
    assert client.get("/api/shop").json()["is_open"] is True
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 40, 0))
    assert client.get("/api/shop").json()["is_open"] is False
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=SAT_DAY))
    assert client.get("/api/shop").json()["is_open"] is True
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=SUN_DAY))
    assert client.get("/api/shop").json()["is_open"] is False


def test_mcp_get_shop_info_includes_business_hours_state(client, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 40, 0))
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_shop_info", "arguments": {}}},
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
    data = json.loads(resp.json()["result"]["content"][0]["text"])
    assert data["is_open"] is False
    assert data["is_delivery_open"] is False
    assert data["business_hours_label"] == "08:00~22:00"
    assert data["delivery_hours_label"] == "08:00~21:40"
    assert data["business_hours_full_label"] == FULL_LABEL
    assert data["business_hours"]["is_open"] is False
    assert data["business_hours"]["is_delivery_open"] is False
    assert data["business_hours"]["delivery_hours_label"] == "08:00~21:40"
    assert data["business_hours"]["weekly_holiday_text"] == "일요일 정기휴무"
    assert data["status"]["is_open"] is False
    assert data["status"]["is_delivery_open"] is False


# ---------------------------------------------------------------------------
# 3. POST /api/orders 영업시간 외·일요일 차단
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "now",
    [
        _vn(21, 40, 0),
        _vn(21, 40, 1),
        _vn(21, 59, 59),
        _vn(22, 0, 0),
        _vn(23, 30, 0),
        _vn(7, 59, 59),
        _vn(0, 0, 0),
        _vn(12, 0, 0, day=SUN_DAY),
        _vn(8, 0, 0, day=SUN_DAY),
        _vn(21, 39, 59, day=SUN_DAY),
    ],
)
def test_create_order_blocked_outside_delivery_hours_and_sunday(client, tmp_store, stub_dk, monkeypatch, now):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: now)
    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "closed_hours"
    assert data["message"] == CLOSED_MESSAGE
    assert data["message"].startswith("지금은 영업·배달 가능 시간이 아닙니다.")
    assert data["error"] == data["message"]
    assert data["is_open"] is False
    assert data["is_delivery_open"] is False
    assert data["business_hours_label"] == "08:00~22:00"
    assert data["delivery_hours_label"] == "08:00~21:40"
    assert data["business_hours_full_label"] == FULL_LABEL
    # 주문이 실제로 생성되지 않았다
    assert tmp_store.list_orders() == []


@pytest.mark.parametrize(
    "now",
    [
        _vn(8, 0, 0),
        _vn(12, 0, 0),
        _vn(21, 39, 59),
        _vn(8, 0, 0, day=SAT_DAY),
        _vn(21, 39, 59, day=SAT_DAY),
    ],
)
def test_create_order_allowed_inside_delivery_hours_mon_to_sat(client, tmp_store, stub_dk, monkeypatch, now):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: now)
    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["order"]["total_vnd"] == 120000
    assert len(tmp_store.list_orders()) == 1


def test_create_order_closed_does_not_create_or_consume_order_number(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 40, 0))
    closed = client.post("/api/orders", json=order_payload())
    assert closed.status_code == 400 and closed.json()["code"] == "closed_hours"
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=SUN_DAY))
    closed_sun = client.post("/api/orders", json=order_payload())
    assert closed_sun.status_code == 400 and closed_sun.json()["code"] == "closed_hours"
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(9, 0, 0))
    created = client.post("/api/orders", json=order_payload()).json()
    assert created["ok"] is True
    assert created["order_id"].endswith("-001")


def test_create_order_closed_check_works_when_patching_server_is_shop_open(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(server, "is_shop_open", lambda now=None: False)
    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 400 and resp.json()["code"] == "closed_hours"
    assert tmp_store.list_orders() == []


# ---------------------------------------------------------------------------
# 4. AI 상담 프롬프트
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("now", [_vn(21, 40, 0), _vn(23, 0, 0), _vn(12, 0, 0, day=SUN_DAY)])
def test_system_prompt_reflects_closed_hours_and_sunday(now):
    prompt = ai_chat.build_system_prompt(now=now)
    assert "영업·배달 가능 시간 외" in prompt
    assert shop_policy.CLOSED_HOURS_AI_GUIDE in prompt
    assert CLOSED_MESSAGE in prompt
    assert prompt.count("지금은 영업·배달 가능 시간이 아닙니다.") >= 2
    assert "영업시간: 월~토 08:00~22:00" in prompt
    assert "배달 가능 시간: 08:00~21:40" in prompt
    assert "08:00~21:40" in prompt
    assert "21:40부터는 배달 주문 차단" in prompt
    assert "일요일 정기휴무" in prompt
    assert "2027년 1월 3일부터" in prompt
    assert shop_policy.ORDER_HOURS_GUIDE_TEXT in prompt
    assert "영업·배달 가능 시간 외와 일요일 정기휴무에는 약 상담이나 장바구니 담기가 가능하다는 표현을 절대 쓰지 말고" in prompt
    assert "장바구니 담기는 계속 가능" not in prompt
    assert "AI 약 상담·증상 질문·장바구니 담기는 가능합니다" not in prompt
    assert "약 상담과 장바구니 담기는 언제든" not in prompt
    assert "언제든 가능" not in prompt
    assert "지금 주문이나 배달이 바로 된다고 말하지 마세요" in prompt


def test_system_prompt_reflects_open_hours_and_always_shows_delivery_hours():
    prompt = ai_chat.build_system_prompt(now=_vn(12, 0, 0))
    assert "지금은 배달 주문 접수 가능 시간(월~토 08:00~21:40) 안입니다" in prompt
    assert "영업시간은 월~토 08:00~22:00입니다" in prompt
    assert shop_policy.CLOSED_HOURS_AI_GUIDE not in prompt
    # 영업 중이어도 영업시간·배달 가능 시간·일요일 정기휴무 안내는 항상 포함
    assert "영업시간: 월~토 08:00~22:00" in prompt
    assert "배달 가능 시간: 월~토 08:00~21:40" in prompt
    assert "매주 일요일 정기휴무" in prompt
    assert "2027년 1월 3일부터" in prompt
    assert shop_policy.ORDER_HOURS_GUIDE_TEXT in prompt
    assert "약 상담과 장바구니 담기는 언제든" not in prompt
    assert "언제든 가능" not in prompt
    assert "AI 약 상담·증상 질문·장바구니 담기는 가능합니다" not in prompt


def test_system_prompt_uses_vn_now_when_now_omitted(monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(21, 40, 0))
    assert shop_policy.CLOSED_HOURS_AI_GUIDE in ai_chat.build_system_prompt()
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(7, 59, 59))
    assert shop_policy.CLOSED_HOURS_AI_GUIDE in ai_chat.build_system_prompt()
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=SUN_DAY))
    assert shop_policy.CLOSED_HOURS_AI_GUIDE in ai_chat.build_system_prompt()
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(8, 0, 0))
    assert shop_policy.CLOSED_HOURS_AI_GUIDE not in ai_chat.build_system_prompt()


# ---------------------------------------------------------------------------
# 5. web/chat.html 문구 · 동작
# ---------------------------------------------------------------------------


def test_chat_html_has_business_delivery_hours_badge_and_closed_hours_guard(client):
    html = client.get("/chat").text
    # 상단 매장 상태 배지 문구 · 영업시간 + 배달 가능 시간 + 일요일 정기휴무
    assert 'const BUSINESS_HOURS_LABEL = "08:00~22:00";' in html
    assert 'const DELIVERY_HOURS_LABEL = "08:00~21:40";' in html
    assert f'const BUSINESS_HOURS_FULL_LABEL = "{FULL_LABEL}";' in html
    assert "지금 영업 중 · 배달 " in html
    assert "영업 종료 · " in html
    # 영업·배달 가능 시간 외 주문 접수 차단 안내 문구 (팝업/폼 오류)
    assert CLOSED_MESSAGE in html
    assert "CLOSED_HOURS_ORDER_MESSAGE" in html
    assert "resolveShopOpen" in html and "info.is_open" in html and "is_delivery_open" in html
    assert "business_hours_full_label" in html

    # 주문 접수 함수 안에서 fetch("/api/orders") 전에 차단 검사 + closed_hours 처리
    start = html.index("async function submitOrder()")
    end = html.index("// ---- order tracker ----", start)
    submit = html[start:end]
    assert "shopOpen === false" in submit
    assert "CLOSED_HOURS_ORDER_MESSAGE" in submit
    assert 'data.code === "closed_hours"' in submit
    assert submit.index("shopOpen === false") < submit.index('fetch("/api/orders"')
    assert submit.index('data.code === "closed_hours"') < submit.index("startTracker(data.order_id")

    # 장바구니(주문서)를 열 때도 차단 안내
    drawer_start = html.index("function openDrawer()")
    drawer_end = html.index("function closeDrawer()", drawer_start)
    drawer = html[drawer_start:drawer_end]
    assert "CLOSED_HOURS_ORDER_MESSAGE" in drawer


def test_chat_html_keeps_ai_and_cart_available_and_updates_badge_from_is_open(client):
    html = client.get("/chat").text
    # 배지: 정책 주문 가능 여부(info.is_open) 우선 → 열림/종료 문구
    badge_start = html.index("function renderShopBadge()")
    badge_end = html.index("function applyShopInfo(info)", badge_start)
    badge = html[badge_start:badge_end]
    assert "shopOpen === true" in badge
    assert '"지금 영업 중 · 배달 " + DELIVERY_HOURS_LABEL' in badge
    assert '"영업 종료 · " + label' in badge
    assert "지금은 영업·배달 가능 시간이 아닙니다" in badge
    # 배지 라벨에 월~토 08:00~22:00 · 배달 08:00~21:40 · 일요일 정기휴무가 함께 표시된다
    label_start = html.index("function shopHoursLabel(info)")
    label_end = html.index("function resolveShopOpen(info)", label_start)
    label = html[label_start:label_end]
    assert "영업시간: 월~토 " in label and "배달 가능 시간: " in label and "일요일 정기휴무" in label
    assert "business_hours_full_label" in label
    # 장바구니 담기 버튼 동작 자체에는 영업시간 차단(shopOpen)을 걸지 않는다 (주문 접수 때만 막는다)
    add_start = html.index("function addToCart(item)")
    add_end = html.index("function itemOptionLines(it)", add_start)
    add = html[add_start:add_end]
    assert "shopOpen" not in add
    assert "CLOSED_HOURS_ORDER_MESSAGE" not in add
