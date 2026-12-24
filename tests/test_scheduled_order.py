# -*- coding: utf-8 -*-
"""📅 예약주문 — 손님 주문창 하단 2버튼(예약주문/다음에) · 예약 일시 저장·배지 · 사장님 예약주문건 탭.

2026-12-24 연욱님 요청: '🛒 지금 주문할게요' 버튼을 지우고 전체메뉴보기 버튼 문구를 '지금 눌러서 주문하기'로 바꿈.

검증 범위:
- orders.clean_scheduled_for / POST /api/orders scheduled_for 검증·저장
  · 유효한 평일·토요일 예약 접수, 일요일 차단(400), 시간 범위 밖(07:00 / 21:50 배달) 차단(400)
  · 오늘은 지금 이후 시간만, 지난 날짜 차단
  · 영업시간 외(밤·일요일 낮)에는 예약주문도 400 closed_hours 로 차단(영업시간 내에만 예약 접수)
  · 영업시간 내(월~토 08:00~21:40)에는 다음 영업일·미래 시각 예약주문 정상 접수
  · 포장·방문예약은 08:00~22:00
- orders 스키마·기존 DB 마이그레이션(scheduled_for 열 추가)
- /chat 2버튼 · #scheduleOrderModal · 예약 배지(변경/예약 해제) · 인라인 주문 상태 카드 배지
- /admin 📅 예약주문건 탭(건수 배지·예약 일시 빠른 순·미완료/미취소만) · 카드/검색 결과 배지
- 인라인 JS esprima 파싱
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import orders as orders_mod
import shop_policy
import server

VN_TZ = timezone(timedelta(hours=7))

# 2026-12-21 월요일 / 2026-12-22 화요일 / 2026-12-26 토요일 / 2026-12-27 일요일
MON = 21
TUE = 22
SAT = 26
SUN = 27

SUNDAY_MESSAGE = "일요일은 정기휴무예요. 월~토요일을 선택해 주세요."


def _vn(hour: int, minute: int = 0, second: int = 0, *, day: int = MON) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=VN_TZ)


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "예약주문 테스트",
        "items": [
            {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8},
        ],
    }
    payload.update(overrides)
    return payload


def admin_login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


# ---------------------------------------------------------------------------
# 1. 예약 일시 검증 — orders.clean_scheduled_for 단위
# ---------------------------------------------------------------------------


def test_clean_scheduled_for_accepts_valid_future_weekday_and_saturday():
    assert orders_mod.clean_scheduled_for("2026-12-22 10:00", "delivery", now=_vn(12)) == "2026-12-22 10:00"
    assert orders_mod.clean_scheduled_for("2026-12-26 15:30", "delivery", now=_vn(12)) == "2026-12-26 15:30"
    # T 구분자·초 포함도 같은 형식으로 정규화
    assert orders_mod.clean_scheduled_for("2026-12-22T09:30:00", "delivery", now=_vn(12)) == "2026-12-22 09:30"
    # 비어 있으면 예약 아님(지금 주문)
    assert orders_mod.clean_scheduled_for("", "delivery", now=_vn(12)) == ""
    assert orders_mod.clean_scheduled_for(None, "delivery", now=_vn(12)) == ""


@pytest.mark.parametrize(
    "value",
    ["2026-12-22 07:59", "2026-12-22 07:00", "2026-12-22 21:41", "2026-12-22 21:50", "2026-12-22 23:00"],
)
def test_clean_scheduled_for_rejects_delivery_time_outside_delivery_hours(value):
    with pytest.raises(orders_mod.OrderError) as exc_info:
        orders_mod.clean_scheduled_for(value, "delivery", now=_vn(12))
    assert exc_info.value.code == "invalid_scheduled_for"
    assert exc_info.value.status_code == 400
    assert "배달 가능 시간(월~토 08:00~21:40)" in exc_info.value.message


def test_clean_scheduled_for_accepts_delivery_boundaries():
    assert orders_mod.clean_scheduled_for("2026-12-22 08:00", "delivery", now=_vn(12)) == "2026-12-22 08:00"
    assert orders_mod.clean_scheduled_for("2026-12-22 21:40", "delivery", now=_vn(12)) == "2026-12-22 21:40"


def test_clean_scheduled_for_blocks_sunday_with_exact_message():
    with pytest.raises(orders_mod.OrderError) as exc_info:
        orders_mod.clean_scheduled_for("2026-12-27 10:00", "delivery", now=_vn(12, day=MON))
    assert exc_info.value.code == "invalid_scheduled_for"
    assert exc_info.value.message == SUNDAY_MESSAGE


def test_clean_scheduled_for_today_requires_future_time():
    # 오늘(2026-12-21 월) 12:00 기준 — 11:30·12:00은 거절, 12:01·12:30은 허용
    for past in ("2026-12-21 11:30", "2026-12-21 12:00", "2026-12-21 09:00"):
        with pytest.raises(orders_mod.OrderError) as exc_info:
            orders_mod.clean_scheduled_for(past, "delivery", now=_vn(12))
        assert exc_info.value.code == "invalid_scheduled_for"
        assert "지금 이후" in exc_info.value.message
    assert orders_mod.clean_scheduled_for("2026-12-21 12:30", "delivery", now=_vn(12)) == "2026-12-21 12:30"


def test_clean_scheduled_for_rejects_past_date_and_bad_format():
    with pytest.raises(orders_mod.OrderError) as past:
        orders_mod.clean_scheduled_for("2026-12-19 10:00", "delivery", now=_vn(12))
    assert past.value.code == "invalid_scheduled_for"
    assert "지난 날짜" in past.value.message
    for bad in ("2026-12-22", "tomorrow 10:00", "10:00"):
        with pytest.raises(orders_mod.OrderError) as exc_info:
            orders_mod.clean_scheduled_for(bad, "delivery", now=_vn(12))
        assert exc_info.value.code == "invalid_scheduled_for"


def test_clean_scheduled_for_pickup_uses_business_hours_until_2200():
    assert orders_mod.clean_scheduled_for("2026-12-22 21:50", "pickup", now=_vn(12)) == "2026-12-22 21:50"
    assert orders_mod.clean_scheduled_for("2026-12-22 22:00", "pickup", now=_vn(12)) == "2026-12-22 22:00"
    with pytest.raises(orders_mod.OrderError) as exc_info:
        orders_mod.clean_scheduled_for("2026-12-22 22:10", "pickup", now=_vn(12))
    assert exc_info.value.code == "invalid_scheduled_for"
    assert "영업시간(월~토 08:00~22:00)" in exc_info.value.message


# ---------------------------------------------------------------------------
# 2. POST /api/orders — 예약주문 접수
# ---------------------------------------------------------------------------


def test_create_scheduled_order_weekday_and_saturday(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-22 10:00"))
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["order"]["scheduled_for"] == "2026-12-22 10:00"
    assert data["order"]["total_vnd"] == 120000

    sat = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-26 15:30"))
    assert sat.status_code == 201, sat.text
    assert sat.json()["order"]["scheduled_for"] == "2026-12-26 15:30"

    # DB 에 저장됐고 주문 조회 응답에도 scheduled_for 가 있다
    order_id = data["order_id"]
    token = data["order_token"]
    fetched = client.get(f"/api/orders/{order_id}?token={token}").json()
    assert fetched["ok"] is True
    assert fetched["order"]["scheduled_for"] == "2026-12-22 10:00"
    assert len(tmp_store.list_orders()) == 2


def test_create_order_without_scheduled_for_keeps_empty_value(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["scheduled_for"] == ""


def test_create_scheduled_order_sunday_rejected_400(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-27 10:00"))
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "invalid_scheduled_for"
    assert data["message"] == SUNDAY_MESSAGE
    assert tmp_store.list_orders() == []


@pytest.mark.parametrize("time_text", ["07:00", "07:59", "21:50", "22:00"])
def test_create_scheduled_delivery_order_outside_hours_rejected_400(client, tmp_store, stub_dk, time_text):
    resp = client.post("/api/orders", json=order_payload(scheduled_for=f"2026-12-22 {time_text}"))
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "invalid_scheduled_for"
    assert "배달 가능 시간(월~토 08:00~21:40)" in data["message"]
    assert tmp_store.list_orders() == []


def test_create_scheduled_order_today_past_time_rejected(client, tmp_store, stub_dk):
    # 기본 고정 시각: 2026-12-21 월 12:00
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-21 11:00"))
    assert resp.status_code == 400 and resp.json()["code"] == "invalid_scheduled_for"
    assert "지금 이후" in resp.json()["message"]

    ok = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-21 13:00"))
    assert ok.status_code == 201, ok.text
    assert ok.json()["order"]["scheduled_for"] == "2026-12-21 13:00"


def test_scheduled_order_blocked_after_hours_night_for_next_business_day(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(23, 30, day=MON))
    # 예약 없이 지금 주문은 기존처럼 영업시간 외 차단
    closed = client.post("/api/orders", json=order_payload())
    assert closed.status_code == 400 and closed.json()["code"] == "closed_hours"
    # 📅 예약주문도 영업시간 외에는 차단 — 다음 영업일(화요일 10:00) 예약이어도 400 closed_hours
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-22 10:00"))
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "closed_hours"
    assert data["message"] == shop_policy.CLOSED_HOURS_MESSAGE
    assert data["is_open"] is False
    assert tmp_store.list_orders() == []


def test_scheduled_order_blocked_on_sunday_closed_day(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, day=SUN))
    closed = client.post("/api/orders", json=order_payload())
    assert closed.status_code == 400 and closed.json()["code"] == "closed_hours"
    # 일요일 정기휴무에는 다음 날(월요일) 예약주문도 접수하지 않는다
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-28 10:00"))
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "closed_hours"
    assert data["message"] == shop_policy.CLOSED_HOURS_MESSAGE
    assert tmp_store.list_orders() == []


@pytest.mark.parametrize(
    "now",
    [
        _vn(21, 40, 0),
        _vn(21, 45, 0),
        _vn(21, 59, 59),
        _vn(22, 0, 0),
        _vn(7, 59, 59),
        _vn(0, 0, 0),
        _vn(12, 0, 0, day=SUN),
        _vn(8, 0, 0, day=SUN),
    ],
)
def test_scheduled_order_blocked_outside_delivery_hours_and_sunday(client, tmp_store, stub_dk, monkeypatch, now):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: now)
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-29 10:00"))
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "closed_hours"
    assert data["message"] == shop_policy.CLOSED_HOURS_MESSAGE
    assert tmp_store.list_orders() == []
    # 포장·방문예약 예약주문(21:50)도 지금이 영업·배달 가능 시간(21:45 → 종료)이면 차단
    pickup = client.post(
        "/api/orders",
        json=order_payload(
            order_type="pickup",
            address="",
            visit_time="2026-12-29 21:50",
            scheduled_for="2026-12-29 21:50",
        ),
    )
    assert pickup.status_code == 400 and pickup.json()["code"] == "closed_hours"
    assert tmp_store.list_orders() == []


@pytest.mark.parametrize(
    "now",
    [
        _vn(8, 0, 0),
        _vn(12, 0, 0),
        _vn(21, 39, 59),
        _vn(8, 0, 0, day=SAT),
        _vn(21, 39, 59, day=SAT),
    ],
)
def test_scheduled_order_allowed_inside_delivery_hours(client, tmp_store, stub_dk, monkeypatch, now):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: now)
    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-29 10:00"))
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["scheduled_for"] == "2026-12-29 10:00"
    assert len(tmp_store.list_orders()) == 1

def test_scheduled_pickup_order_allows_until_2200(client, tmp_store, stub_dk):
    payload = order_payload(
        order_type="pickup",
        address="",
        visit_time="2026-12-22 21:50",
        scheduled_for="2026-12-22 21:50",
    )
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["scheduled_for"] == "2026-12-22 21:50"
    assert resp.json()["order"]["visit_time"] == "2026-12-22 21:50"


# ---------------------------------------------------------------------------
# 3. DB 마이그레이션 — 기존 orders.db 에 scheduled_for 열 추가
# ---------------------------------------------------------------------------


def test_orders_db_migration_adds_scheduled_for_column(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261201-001', 'tok', '홍길동', '090', 'addr', 'bank_transfer',
                '[]', 0, 0, 'pending', '2026-12-01T10:00:00+07:00', '2026-12-01T10:00:00+07:00')
        """
    )
    conn.commit()
    conn.close()
    store = orders_mod.OrderStore(str(db_path))
    try:
        db = store._db()
        cols = {row["name"] for row in db.execute("PRAGMA table_info(orders)").fetchall()}
        assert "scheduled_for" in cols
        row = db.execute("SELECT scheduled_for FROM orders WHERE order_id = 'WR-20261201-001'").fetchone()
        assert row["scheduled_for"] == ""
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. /api/admin/orders — scheduled_for · scheduled_count
# ---------------------------------------------------------------------------


def test_admin_orders_api_exposes_scheduled_for_and_scheduled_count(client, tmp_store, stub_dk, monkeypatch):
    # 📦 [배달 종료건] 탭은 베트남 ‘오늘’ 완료된 주문만 보여 준다 — 테스트의 고정 시각(2026-12-21 12:00 월)과 완료 시각을 맞춘다.
    monkeypatch.setattr(orders_mod, "now_vn", lambda now=None: "2026-12-21T12:00:00+07:00")
    admin_login(client)
    a = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-22 10:00")).json()
    b = client.post("/api/orders", json=order_payload(phone="090 999 0001", scheduled_for="2026-12-23 09:00")).json()
    c = client.post("/api/orders", json=order_payload(phone="090 999 0002", scheduled_for="2026-12-24 14:00")).json()
    client.post("/api/orders", json=order_payload(phone="090 999 0003"))  # 일반 주문

    # b → 완료, c → 취소 → 활성 예약주문은 a 하나만 남는다
    assert client.post(
        f"/api/admin/orders/{b['order_id']}/status", json={"status": "preparing"}
    ).status_code == 200
    assert client.post(
        f"/api/admin/orders/{b['order_id']}/status", json={"status": "delivering"}
    ).status_code == 200
    assert client.post(
        f"/api/admin/orders/{b['order_id']}/status", json={"status": "completed"}
    ).status_code == 200
    assert client.post(
        f"/api/admin/orders/{c['order_id']}/status", json={"status": "cancelled", "reason": "무응답"}
    ).status_code == 200

    data = client.get("/api/admin/orders").json()
    assert data["ok"] is True
    assert data["scheduled_count"] == 1
    by_id = {o["order_id"]: o for o in data["orders"]}
    assert by_id[a["order_id"]]["scheduled_for"] == "2026-12-22 10:00"
    assert by_id[b["order_id"]]["scheduled_for"] == "2026-12-23 09:00"
    assert by_id[b["order_id"]]["status"] == "completed"
    assert by_id[c["order_id"]]["status"] == "cancelled"
    # 기존 counts 딕셔너리 모양은 유지(상태별 6키)
    assert set(data["counts"].keys()) == {"pending", "preparing", "delivering", "ready_for_pickup", "completed", "cancelled"}

    # 🔍 주문 내역 검색 결과에도 scheduled_for 가 실린다
    found = client.get("/api/admin/orders/search?q=090%20123%204567").json()
    assert found["ok"] is True
    hit = next(o for o in found["orders"] if o["order_id"] == a["order_id"])
    assert hit["scheduled_for"] == "2026-12-22 10:00"


# ---------------------------------------------------------------------------
# 5. /chat 화면 — 하단 2버튼 · 예약 모달 · 배지
# ---------------------------------------------------------------------------


def test_chat_has_two_bottom_buttons_without_order_now(client):
    html = client.get("/chat").text
    for text in ("📅 예약주문", "👋 다음에 주문할게요"):
        assert text in html
    # 2026-12-24 연욱님 요청 — '🛒 지금 주문할게요' 버튼은 제거
    assert "🛒 지금 주문할게요" not in html
    assert 'id="orderNowBtn"' not in html
    row_start = html.index('class="menu-quick-row"')
    row_end = html.index("</div>", row_start)
    row = html[row_start:row_end]
    assert 'id="scheduleOrderBtn"' in row and 'id="leaveChatBtn"' in row
    assert row.count("<button") == 2
    assert row.index("scheduleOrderBtn") < row.index("leaveChatBtn")
    # 버튼 aria-label + 예약주문 버튼
    assert 'aria-label="다음에 주문할게요 — 주문 종료"' in html
    assert 'id="scheduleOrderBtn" class="menu-quick-btn schedule"' in html
    # 모바일 360px 한 줄 — 두 버튼은 같은 폭(flex: 1 1 0)으로 나란히, 폰트·여백 조정 유지
    assert ".menu-quick-btn.schedule {" in html
    sched_css = html[html.index(".menu-quick-btn.schedule {"):html.index("}", html.index(".menu-quick-btn.schedule {"))]
    assert "flex: 1 1 0;" in sched_css
    assert "font-size: clamp(10px, 3.3vw, 14px);" in html
    assert '$("scheduleOrderBtn").addEventListener("click", openScheduleModal);' in html
    assert '$("leaveChatBtn").addEventListener("click", leaveChat);' in html
    # 제거된 '지금 주문할게요' 핸들러·참조도 남아 있지 않다
    assert "handleOrderNow" not in html
    assert '$("orderNowBtn")' not in html


def test_chat_has_schedule_modal_with_date_time_cancel_and_sunday_block(client):
    html = client.get("/chat").text
    assert 'id="scheduleOrderModal"' in html
    assert 'id="scheduleDate"' in html and 'type="date"' in html
    assert 'id="scheduleTime"' in html and 'type="time"' in html
    assert 'id="scheduleTime" type="time" min="08:00" max="21:40" step="600"' in html
    assert 'id="scheduleClose"' in html and 'aria-label="예약주문 닫기"' in html
    assert 'id="scheduleCancel" class="ghost-btn" type="button">취소</button>' in html
    assert ">예약시간 확정 후 메뉴 보기</button>" in html
    assert ">일요일은 정기휴무예요. 월~토요일을 선택해 주세요.</div>" in html
    assert 'const SCHEDULE_SUNDAY_MESSAGE = "일요일은 정기휴무예요. 월~토요일을 선택해 주세요.";' in html
    # 닫기: 취소 버튼 · ✕ · 바깥 클릭 · ESC
    assert '$("scheduleCancel").addEventListener("click", closeScheduleModal);' in html
    assert '$("scheduleClose").addEventListener("click", closeScheduleModal);' in html
    assert '$("scheduleOrderModal").addEventListener("click", (ev) => { if (ev.target === $("scheduleOrderModal")) closeScheduleModal(); });' in html
    assert 'else if (!$("scheduleOrderModal").classList.contains("hidden")) closeScheduleModal();' in html
    # 14일 이내 · 일요일 선택 차단 · 오늘은 지금 이후만
    assert "const SCHEDULE_MAX_DAYS = 14;" in html
    assert "dateInput.max = maxDate;" in html
    assert "if (isSundayDate(date)) {" in html
    assert '$("scheduleDate").value = "";' in html
    assert "if (date === today && time <= vnNowHm()) {" in html
    assert "if (scheduledFor) payload.scheduled_for = scheduledFor;" in html


def test_chat_has_schedule_badge_in_menu_bar_and_drawer_with_change_and_clear(client):
    html = client.get("/chat").text
    assert 'id="scheduleBadge"' in html and 'id="drawerScheduleBadge"' in html
    assert 'id="scheduleBadgeText"' in html and 'id="drawerScheduleBadgeText"' in html
    assert 'id="scheduleChangeBtn" type="button" aria-label="예약주문 일시 변경">변경</button>' in html
    assert 'id="scheduleClearBtn" class="schedule-clear" type="button" aria-label="예약주문 해제">예약 해제</button>' in html
    assert 'id="drawerScheduleChangeBtn" type="button" aria-label="예약주문 일시 변경">변경</button>' in html
    assert 'id="drawerScheduleClearBtn" class="schedule-clear" type="button" aria-label="예약주문 해제">예약 해제</button>' in html
    assert 'const text = scheduledFor ? ("📅 예약주문: " + scheduledFor) : "";' in html
    assert '$("scheduleChangeBtn").addEventListener("click", openScheduleModal);' in html
    assert '$("scheduleClearBtn").addEventListener("click", () => clearSchedule(false));' in html
    assert '$("drawerScheduleChangeBtn").addEventListener("click", openScheduleModal);' in html
    assert '$("drawerScheduleClearBtn").addEventListener("click", () => clearSchedule(false));' in html
    # 확인 후 장바구니에 약이 있으면 장바구니로, 없으면 전체메뉴로
    confirm_start = html.index("function confirmSchedule()")
    confirm_end = html.index("async function leaveChat()", confirm_start)
    confirm = html[confirm_start:confirm_end]
    assert "if (cart.length) openDrawer();" in confirm and "else openMenu();" in confirm
    assert 'toast("📅 예약주문 시간이 설정됐어요 · " + scheduledFor);' in confirm


def test_chat_tracker_shows_scheduled_for_badge(client):
    html = client.get("/chat").text
    assert 'if (order.scheduled_for) {' in html
    assert 'summary.appendChild(el("div", "t-scheduled", "📅 예약주문: " + formatVisitTime(order.scheduled_for)));' in html
    # 예약 모드에서도 영업시간 외에는 주문 접수 차단 (일반 주문과 같은 shopOpen 가드)
    submit_start = html.index("async function submitOrder()")
    submit_end = html.index("// ---- order tracker ----", submit_start)
    submit = html[submit_start:submit_end]
    assert "if (shopOpen === false) { showFormError(CLOSED_HOURS_ORDER_MESSAGE); return; }" in submit
    assert "&& !scheduledFor" not in submit
    assert "if (scheduledFor) payload.scheduled_for = scheduledFor;" in submit
    assert "if (scheduledFor) clearSchedule(true);" in submit


def test_chat_schedule_button_blocked_outside_business_hours(client):
    html = client.get("/chat").text
    assert (
        'const SCHEDULE_CLOSED_HOURS_MESSAGE = "지금은 영업·배달 시간이 아닙니다. '
        '영업시간(월~토 08:00~22:00, 배달 08:00~21:40) 내에 예약주문해 주세요.";'
    ) in html
    # [📅 예약주문] 버튼 → openScheduleModal: 영업시간 외에는 안내만 띄우고 모달을 열지 않는다
    open_start = html.index("function openScheduleModal()")
    open_end = html.index("function closeScheduleModal()", open_start)
    open_fn = html[open_start:open_end]
    assert "if (shopOpen === false) {" in open_fn
    assert 'toast(SCHEDULE_CLOSED_HOURS_MESSAGE);' in open_fn
    assert 'addMessage("assistant", SCHEDULE_CLOSED_HOURS_MESSAGE);' in open_fn
    assert "return;" in open_fn
    assert open_fn.index("if (shopOpen === false) {") < open_fn.index('modal.classList.remove("hidden");')
    # 예약 확정에서도 영업시간 외면 다시 한 번 안내하고 막는다
    confirm_start = html.index("function confirmSchedule()")
    confirm_end = html.index("async function leaveChat()", confirm_start)
    confirm = html[confirm_start:confirm_end]
    assert "if (shopOpen === false) { showScheduleError(SCHEDULE_CLOSED_HOURS_MESSAGE); return; }" in confirm
    # 장바구니를 열 때도 예약 모드와 무관하게 영업시간 외 안내를 보여준다
    drawer_start = html.index("function openDrawer()")
    drawer_end = html.index("function closeDrawer()", drawer_start)
    drawer = html[drawer_start:drawer_end]
    assert 'showFormError(shopOpen === false ? CLOSED_HOURS_ORDER_MESSAGE : "");' in drawer
    assert "&& !scheduledFor" not in drawer


# ---------------------------------------------------------------------------
# 6. /admin 화면 — 📅 예약주문건 탭 · 건수 배지 · 카드/검색 배지
# ---------------------------------------------------------------------------


def test_admin_has_scheduled_tab_with_count_badge_and_sorting(client):
    html = client.get("/admin").text
    assert (
        '<button class="tab" data-filter="scheduled" type="button">📅 예약주문건'
        '<span id="scheduledBadge" class="tab-badge hidden"></span></button>'
    ) in html
    assert 'id="scheduledBadge" class="tab-badge hidden"' in html
    # 기존 탭·통계는 그대로 (전체 탭에는 진행 중 주문 건수 배지 allBadge 가 붙는다)
    assert (
        '<button class="tab active" data-filter="all" type="button">전체'
        '<span id="allBadge" class="tab-badge hidden"></span></button>'
    ) in html
    assert '<button class="tab" data-filter="completed" type="button">배달 종료건</button>' in html
    # 탭 순서: 📅 예약주문건은 주문 취소건 바로 오른쪽, 📦 포장 완료는 📅 예약주문건 바로 오른쪽(마지막)
    # (2026-12-24 — 그 사이에 있던 [💬 손님 실시간 채팅] 탭은 완전히 제거됐다)
    tabs_start = html.index('<div class="tabs" id="tabs"')
    tabs_html = html[tabs_start:html.index("</div>", tabs_start)]
    assert 'id="chatsTab"' not in tabs_html and "손님 실시간 채팅" not in tabs_html
    order = [
        'data-filter="all"',
        'data-filter="pending"',
        'data-filter="preparing"',
        'data-filter="delivering"',
        'data-filter="completed"',
        'data-filter="cancelled"',
        'data-filter="scheduled"',
        'data-filter="ready_for_pickup"',
    ]
    positions = [tabs_html.index(marker) for marker in order]
    assert positions == sorted(positions)
    assert tabs_html.rstrip().endswith(
        '<button class="tab" data-filter="ready_for_pickup" type="button">📦 포장 완료</button>'
    )
    # 주문 취소건 버튼 바로 다음 버튼이 예약주문건(사이에 다른 버튼 없음)
    assert re.search(
        r'data-filter="cancelled".*?</button>\s*<button class="tab" data-filter="scheduled"',
        tabs_html,
        flags=re.S,
    )
    # 예약주문건 버튼 바로 다음 버튼이 📦 포장 완료(사이에 다른 버튼 없음)
    assert re.search(
        r'data-filter="scheduled".*?</button>\s*<button class="tab" data-filter="ready_for_pickup"',
        tabs_html,
        flags=re.S,
    )
    # 탭 줄에는 📦 포장 완료 버튼이 하나만 있다(중복 없음)
    assert tabs_html.count('data-filter="ready_for_pickup"') == 1
    # 예약주문건 탭: scheduled_for 가 있고 미완료·미취소만, 예약 일시 빠른 순 정렬
    assert "function isActiveScheduledOrder(o) {" in html
    assert 'o.status !== "completed" && o.status !== "cancelled"' in html
    assert 'if (state.filter === "scheduled") {' in html
    assert '.sort((a, b) => String(a.scheduled_for || "").localeCompare(String(b.scheduled_for || "")))' in html
    # 건수 배지 — 서버 scheduled_count · 상태 변경 후 recomputeCounts 반영
    assert "state.scheduledCount = res.data.scheduled_count !== undefined" in html
    assert 'const schedBadge = $("scheduledBadge");' in html
    assert "schedBadge.textContent = String(scheduledCount);" in html
    assert "state.scheduledCount = state.orders.filter((o) => isActiveScheduledOrder(o)).length;" in html
    # 예약주문건 빈 목록 안내
    assert "예약주문건이 없어요." in html


def test_admin_order_cards_and_history_show_scheduled_badge(client):
    html = client.get("/admin").text
    # 활성·종료·검색 결과 카드 공통 배지
    assert 'card.appendChild(el("div", "scheduled-badge", "📅 예약주문: " + formatVisitTime(order.scheduled_for)));' in html
    assert 'box.appendChild(el("div", "scheduled-badge", "📅 예약주문: " + formatVisitTime(raw.scheduled_for)));' in html
    assert ".scheduled-badge {" in html
    # 검색 결과는 buildHistoryOrderCard 로 그린다
    assert "rows.forEach((o) => list.appendChild(buildHistoryOrderCard(o, true)));" in html


# ---------------------------------------------------------------------------
# 7. 인라인 JS 문법 검사 (esprima)
# ---------------------------------------------------------------------------


def _inline_scripts(html: str) -> list[str]:
    return [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)]


@pytest.mark.parametrize("path", ["/chat", "/admin"])
def test_inline_js_parses_with_esprima(client, path):
    esprima = pytest.importorskip("esprima")
    resp = client.get(path)
    assert resp.status_code == 200
    scripts = _inline_scripts(resp.text)
    assert scripts, f"{path} has no inline script"
    for src in scripts:
        esprima.parseScript(src)


def test_driver_html_inline_js_parses_with_esprima():
    esprima = pytest.importorskip("esprima")
    html = (server.WEB_DIR / "driver.html").read_text(encoding="utf-8")
    for src in _inline_scripts(html):
        esprima.parseScript(src)


def test_sw_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    esprima.parseScript(resp.text)
