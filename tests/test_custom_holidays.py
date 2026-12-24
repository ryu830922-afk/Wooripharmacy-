# -*- coding: utf-8 -*-
"""📅 admin 임시 휴무일 등록·삭제 및 주문·예약·4버튼 자동 차단.

검증 범위:
- orders.py shop_holidays 테이블 · OrderStore CRUD(list/get/add/delete · upsert · 날짜 오름차순)
- 잘못된 날짜/사유 400, 무인증 관리자 API 401
- GET/POST /api/admin/holidays · DELETE /api/admin/holidays/{date}
- 오늘이 임시 휴무일일 때 /api/shop (is_open=False · is_delivery_open=False · is_custom_holiday=True · holiday_reason/custom_holidays)
- POST /api/orders 당일 임시 휴무 closed_hours(사유 포함) · 예약 날짜(scheduled_for/visit_time)가 임시 휴무일이면 holiday_closed
- 삭제 후 즉시 정상 허용 · AI 시스템 프롬프트 임시 휴무 안내
- /admin UI 요소(📅 임시 휴무일 관리 · 날짜/사유/추가/목록/삭제)
- /chat 헤더 배지(휴무 · 사유) · 4버튼 비활성화(isClosedByDeliveryHours) · 예약 모달 임시 휴무일 차단
- 인라인 JS esprima 파싱
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

import ai_chat
import orders
import shop_policy

VN_TZ = timezone(timedelta(hours=7))

# 2026-12-21 월요일 · 2026-12-24 목요일 · 2026-12-25 금요일
MON_DAY = 21
THU_DAY = 24
FRI_DAY = 25

TODAY_HOLIDAY_MESSAGE = "오늘은 임시 휴무일(신정 휴무)입니다."
TODAY_HOLIDAY_MESSAGE_NO_REASON = "오늘은 임시 휴무일입니다."


def _vn(hour: int, minute: int = 0, second: int = 0, *, day: int = MON_DAY) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=VN_TZ)


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "임시 휴무일 테스트",
        "items": [
            {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8},
        ],
    }
    payload.update(overrides)
    return payload


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


# ---------------------------------------------------------------------------
# 1. orders.py — shop_holidays 테이블 · CRUD
# ---------------------------------------------------------------------------


def test_shop_holiday_db_crud_and_upsert(tmp_path):
    store = orders.OrderStore(str(tmp_path / "orders.db"))
    try:
        assert store.list_shop_holidays() == []
        assert store.get_shop_holiday("2027-01-01") is None

        item, created = store.add_shop_holiday("2027-01-01", "신정 휴무")
        assert created is True
        assert item["date"] == "2027-01-01"
        assert item["reason"] == "신정 휴무"
        assert item["created_at"]

        # 날짜 오름차순 정렬
        store.add_shop_holiday("2026-12-25", "")
        assert [h["date"] for h in store.list_shop_holidays()] == ["2026-12-25", "2027-01-01"]
        assert store.get_shop_holiday("2026-12-25")["reason"] == ""

        # 같은 날짜를 다시 추가하면 사유만 바뀐다 (upsert)
        updated, created_again = store.add_shop_holiday("2027-01-01", "신정 연휴")
        assert created_again is False
        assert updated["reason"] == "신정 연휴"
        assert updated["created_at"] == item["created_at"]
        assert len(store.list_shop_holidays()) == 2

        assert store.delete_shop_holiday("2026-12-25") is True
        assert store.delete_shop_holiday("2026-12-25") is False
        assert [h["date"] for h in store.list_shop_holidays()] == ["2027-01-01"]
    finally:
        store.close()


@pytest.mark.parametrize(
    "bad_date",
    ["2027-1-1", "2027-13-01", "2027-02-30", "20270101", "abc", "", None, 20270101],
)
def test_shop_holiday_invalid_date_rejected_400(tmp_path, bad_date):
    store = orders.OrderStore(str(tmp_path / "orders.db"))
    try:
        with pytest.raises(orders.OrderError) as exc_info:
            store.add_shop_holiday(bad_date, "")
        assert exc_info.value.code == "invalid_holiday_date"
        assert exc_info.value.status_code == 400
        assert "YYYY-MM-DD" in exc_info.value.message
    finally:
        store.close()


def test_shop_holiday_reason_max_length(tmp_path):
    store = orders.OrderStore(str(tmp_path / "orders.db"))
    try:
        with pytest.raises(orders.OrderError) as exc_info:
            store.add_shop_holiday("2027-01-01", "가" * 61)
        assert exc_info.value.code == "invalid_holiday_reason"
        assert exc_info.value.status_code == 400
        # 60자는 허용 · 공백 정리
        item, _ = store.add_shop_holiday("2027-01-01", "  설   연휴  ")
        assert item["reason"] == "설 연휴"
        assert len(item["reason"]) <= 60
    finally:
        store.close()


def test_shop_holiday_module_level_helpers():
    """orders.list_shop_holidays / get_shop_holiday / add_shop_holiday / delete_shop_holiday."""
    try:
        item, created = orders.add_shop_holiday("2027-02-14", "테스트 휴무")
        assert created is True and item["date"] == "2027-02-14"
        assert orders.get_shop_holiday("2027-02-14")["reason"] == "테스트 휴무"
        assert any(h["date"] == "2027-02-14" for h in orders.list_shop_holidays())
        assert orders.delete_shop_holiday("2027-02-14") is True
        assert orders.get_shop_holiday("2027-02-14") is None
    finally:
        try:
            orders.delete_shop_holiday("2027-02-14")
        except orders.OrderError:
            pass


# ---------------------------------------------------------------------------
# 2. 관리자 API — 무인증 401 · 등록/수정/삭제 · 잘못된 날짜 400
# ---------------------------------------------------------------------------


def test_admin_holidays_api_requires_login(client, tmp_store):
    resp = client.get("/api/admin/holidays")
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"

    resp = client.post("/api/admin/holidays", json={"date": "2027-01-01", "reason": "신정 휴무"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"

    resp = client.delete("/api/admin/holidays/2027-01-01")
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"
    assert tmp_store.list_shop_holidays() == []


def test_admin_holidays_api_crud(client, tmp_store):
    login(client)

    empty = client.get("/api/admin/holidays").json()
    assert empty["ok"] is True
    assert empty["holidays"] == []
    assert empty["count"] == 0

    created = client.post("/api/admin/holidays", json={"date": "2027-01-01", "reason": "신정 휴무"})
    assert created.status_code == 200, created.text
    data = created.json()
    assert data["ok"] is True
    assert data["created"] is True
    assert data["holiday"]["date"] == "2027-01-01"
    assert data["holiday"]["reason"] == "신정 휴무"
    assert data["count"] == 1

    # 같은 날짜를 다시 추가하면 사유만 바뀐다
    again = client.post("/api/admin/holidays", json={"date": "2027-01-01", "reason": "신정 연휴"})
    assert again.status_code == 200
    assert again.json()["created"] is False
    assert again.json()["holiday"]["reason"] == "신정 연휴"
    assert again.json()["count"] == 1

    # 두 번째 날짜(사유 없음) → 날짜 오름차순
    client.post("/api/admin/holidays", json={"date": "2026-12-25", "reason": ""})
    listed = client.get("/api/admin/holidays").json()
    assert [h["date"] for h in listed["holidays"]] == ["2026-12-25", "2027-01-01"]
    assert listed["holidays"][0]["reason"] == ""

    # 잘못된 날짜 → 400
    bad = client.post("/api/admin/holidays", json={"date": "2027-02-30", "reason": "x"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_holiday_date"
    assert "YYYY-MM-DD" in bad.json()["error"]

    # 사유 60자 초과 → 400
    bad_reason = client.post("/api/admin/holidays", json={"date": "2027-03-01", "reason": "가" * 61})
    assert bad_reason.status_code == 400
    assert bad_reason.json()["code"] == "invalid_holiday_reason"

    # 삭제
    removed = client.delete("/api/admin/holidays/2027-01-01")
    assert removed.status_code == 200
    assert removed.json()["ok"] is True
    assert removed.json()["removed"] is True
    assert [h["date"] for h in removed.json()["holidays"]] == ["2026-12-25"]

    # 없는 날짜 삭제 → removed False
    missing = client.delete("/api/admin/holidays/2027-01-01")
    assert missing.status_code == 200
    assert missing.json()["removed"] is False

    # 잘못된 날짜 삭제 → 400
    bad_delete = client.delete("/api/admin/holidays/not-a-date")
    assert bad_delete.status_code == 400
    assert bad_delete.json()["code"] == "invalid_holiday_date"


# ---------------------------------------------------------------------------
# 3. shop_policy — 임시 휴무일 반영 · /api/shop 응답
# ---------------------------------------------------------------------------


def test_business_hours_status_custom_holiday_flags():
    holidays = [{"date": "2026-12-21", "reason": "신정 휴무"}]
    status = shop_policy.business_hours_status(_vn(12, 0, 0), holidays=holidays)
    assert status["is_open"] is False
    assert status["is_delivery_open"] is False
    assert status["is_custom_holiday"] is True
    assert status["holiday_reason"] == "신정 휴무"
    assert status["holiday_message"] == TODAY_HOLIDAY_MESSAGE
    assert shop_policy.is_shop_open(_vn(12, 0, 0), holidays=holidays) is False
    assert shop_policy.is_delivery_open(_vn(12, 0, 0), holidays=holidays) is False

    # 사유가 비어 있으면 기본 문구
    no_reason = shop_policy.business_hours_status(
        _vn(12, 0, 0), holidays=[{"date": "2026-12-21", "reason": ""}]
    )
    assert no_reason["is_custom_holiday"] is True
    assert no_reason["holiday_message"] == TODAY_HOLIDAY_MESSAGE_NO_REASON

    # 다른 날짜의 임시 휴무일은 오늘과 관계없다
    other_day = shop_policy.business_hours_status(
        _vn(12, 0, 0), holidays=[{"date": "2026-12-24", "reason": "성탄 전야"}]
    )
    assert other_day["is_open"] is True
    assert other_day["is_custom_holiday"] is False
    assert shop_policy.is_shop_open(_vn(12, 0, 0), holidays=holidays) is False
    assert shop_policy.is_shop_open(_vn(12, 0, 0, day=THU_DAY), holidays=holidays) is True

    # 잔여 21:40 경계 동작은 임시 휴무일이 없으면 그대로
    assert shop_policy.is_shop_open(_vn(21, 39, 59)) is True
    assert shop_policy.is_shop_open(_vn(21, 40, 0)) is False


def test_api_shop_reflects_custom_holiday(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0))
    tmp_store.add_shop_holiday("2026-12-21", "신정 휴무")

    data = client.get("/api/shop").json()
    assert data["ok"] is True
    assert data["is_open"] is False
    assert data["is_delivery_open"] is False
    assert data["is_custom_holiday"] is True
    assert data["holiday_reason"] == "신정 휴무"
    assert data["holiday_message"] == TODAY_HOLIDAY_MESSAGE
    assert data["custom_holidays"] == [{"date": "2026-12-21", "reason": "신정 휴무"}]
    assert data["business_hours"]["is_custom_holiday"] is True
    assert data["business_hours"]["is_open"] is False
    assert data["business_hours"]["is_delivery_open"] is False
    assert data["business_hours"]["holiday_reason"] == "신정 휴무"
    assert data["status"]["is_open"] is False
    assert data["status"]["is_delivery_open"] is False
    assert data["status"]["is_custom_holiday"] is True

    # 삭제하면 즉시 다시 영업 중으로 돌아온다
    tmp_store.delete_shop_holiday("2026-12-21")
    reopened = client.get("/api/shop").json()
    assert reopened["is_open"] is True
    assert reopened["is_delivery_open"] is True
    assert reopened["is_custom_holiday"] is False
    assert reopened["holiday_reason"] == ""
    assert reopened["custom_holidays"] == []


def test_api_status_reflects_custom_holiday(client, tmp_store, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0, day=THU_DAY))
    tmp_store.add_shop_holiday("2026-12-24", "성탄 전야 휴무")
    data = client.get("/api/status").json()
    assert data["is_open"] is False
    assert data["is_delivery_open"] is False
    assert data["is_custom_holiday"] is True
    assert data["holiday_reason"] == "성탄 전야 휴무"
    assert data["holiday_message"] == "오늘은 임시 휴무일(성탄 전야 휴무)입니다."


# ---------------------------------------------------------------------------
# 4. POST /api/orders — 당일 임시 휴무 · 예약 날짜 임시 휴무 차단
# ---------------------------------------------------------------------------


def test_create_order_blocked_on_today_custom_holiday(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0))
    tmp_store.add_shop_holiday("2026-12-21", "신정 휴무")

    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "closed_hours"
    assert data["message"] == TODAY_HOLIDAY_MESSAGE
    assert data["error"] == data["message"]
    assert data["reason"] == "신정 휴무"
    assert data["holiday_reason"] == "신정 휴무"
    assert data["holiday_date"] == "2026-12-21"
    assert data["is_custom_holiday"] is True
    assert data["is_open"] is False
    assert data["is_delivery_open"] is False
    assert tmp_store.list_orders() == []

    # 임시 휴무일 삭제 후 즉시 정상 접수
    tmp_store.delete_shop_holiday("2026-12-21")
    ok = client.post("/api/orders", json=order_payload())
    assert ok.status_code == 201, ok.text
    assert ok.json()["ok"] is True
    assert len(tmp_store.list_orders()) == 1


def test_create_order_today_custom_holiday_without_reason_message(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(9, 0, 0, day=THU_DAY))
    tmp_store.add_shop_holiday("2026-12-24", "")
    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 400
    data = resp.json()
    assert data["code"] == "closed_hours"
    assert data["message"] == TODAY_HOLIDAY_MESSAGE_NO_REASON
    assert data["holiday_reason"] == ""


def test_create_order_scheduled_for_custom_holiday_blocked(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0))
    tmp_store.add_shop_holiday("2026-12-24", "성탄 전야 휴무")

    resp = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-24 15:30"))
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "holiday_closed"
    assert data["holiday_reason"] == "성탄 전야 휴무"
    assert data["date"] == "2026-12-24"
    assert data["is_custom_holiday"] is True
    assert "2026-12-24" in data["message"]
    assert "성탄 전야 휴무" in data["message"]
    assert tmp_store.list_orders() == []

    # 다른 날짜 예약은 정상 접수
    ok = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-25 15:30"))
    assert ok.status_code == 201, ok.text
    assert ok.json()["order"]["scheduled_for"] == "2026-12-25 15:30"

    # 임시 휴무일 삭제 후 그 날짜 예약도 즉시 정상 접수
    tmp_store.delete_shop_holiday("2026-12-24")
    after = client.post("/api/orders", json=order_payload(scheduled_for="2026-12-24 15:30"))
    assert after.status_code == 201, after.text


def test_create_order_pickup_visit_on_custom_holiday_blocked(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(12, 0, 0))
    tmp_store.add_shop_holiday("2026-12-24", "임시 휴무")
    payload = order_payload(
        order_type="pickup",
        address="",
        visit_time="2026-12-24 15:30",
        scheduled_for="2026-12-24 15:30",
    )
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["code"] == "holiday_closed"
    assert TARGET_REASON in data["message"]
    assert tmp_store.list_orders() == []


TARGET_REASON = "임시 휴무"


# ---------------------------------------------------------------------------
# 5. AI 시스템 프롬프트 — 오늘 임시 휴무일 안내
# ---------------------------------------------------------------------------


def test_system_prompt_reflects_today_custom_holiday(tmp_store):
    tmp_store.add_shop_holiday("2026-12-21", "신정 휴무")
    prompt = ai_chat.build_system_prompt(now=_vn(12, 0, 0))
    assert "오늘 임시 휴무일" in prompt
    assert TODAY_HOLIDAY_MESSAGE in prompt
    assert shop_policy.custom_holiday_ai_guide("신정 휴무") in prompt
    assert "지금은 바로 주문 접수가 불가능합니다" in prompt

    # 다음 날(임시 휴무일 아님)은 평소 영업 중 안내
    next_day = ai_chat.build_system_prompt(now=_vn(12, 0, 0, day=THU_DAY))
    assert "오늘 임시 휴무일" not in next_day
    assert "지금은 배달 주문 접수 가능 시간(월~토 08:00~21:40) 안입니다" in next_day


# ---------------------------------------------------------------------------
# 6. /admin UI — 📅 임시 휴무일 관리
# ---------------------------------------------------------------------------


def test_admin_html_has_shop_holidays_section(client):
    html = client.get("/admin").text
    # 설정 영역(customInstructions 근처)에 📅 임시 휴무일 관리 섹션
    assert "📅 임시 휴무일 관리" in html
    assert 'id="holidaysField"' in html
    custom_idx = html.index('id="customInstructions"')
    holidays_idx = html.index('id="holidaysField"')
    assert custom_idx < holidays_idx
    assert holidays_idx < html.index('id="welcomeNotice"')

    # 날짜 선택 + 사유(선택·maxlength 60) + 추가 버튼
    assert 'id="holidayDate" type="date"' in html
    assert 'id="holidayReason"' in html
    assert 'maxlength="60"' in html
    assert 'placeholder="사유 (선택 · 예: 신정 휴무)"' in html
    assert 'id="holidayAddBtn" class="act primary" type="button">추가</button>' in html

    # 등록된 휴무일 목록 · 빈 목록 안내 · 삭제 버튼
    assert 'id="holidayList"' in html
    assert "등록된 임시 휴무일이 없어요." in html
    assert "임시 휴무일 삭제" in html

    # JS — API 연동 · 추가/삭제 즉시 저장 + 토스트 + 목록 새로고침
    assert 'api("/api/admin/holidays"' in html
    assert 'api("/api/admin/holidays/" + encodeURIComponent(date)' in html
    assert 'method: "DELETE"' in html
    assert "function loadShopHolidays()" in html
    assert "function renderShopHolidays()" in html
    assert "async function addShopHoliday()" in html
    assert "async function deleteShopHoliday(date)" in html
    assert '$("holidayAddBtn").addEventListener("click", addShopHoliday);' in html
    assert "loadShopHolidays();" in html
    assert "toast(msg);" in html


# ---------------------------------------------------------------------------
# 7. /chat UI — 헤더 배지(휴무 · 사유) · 4버튼 비활성화 · 예약 모달 날짜 차단
# ---------------------------------------------------------------------------


def test_chat_html_custom_holiday_state_and_badge(client):
    html = client.get("/chat").text
    assert "let customHolidays = [];" in html
    assert "function findCustomHoliday(value)" in html
    assert "function isCustomHolidayDate(value)" in html
    assert "function todayCustomHolidayInfo()" in html
    assert "function customHolidayOrderMessage(holiday)" in html
    assert "function customHolidayScheduleMessage(date, holiday)" in html

    # 헤더 상태 배지: 휴무 · {사유} (사유 없으면 임시 휴무)
    badge = html[html.index("function renderShopBadge()"):html.index("function applyShopInfo(info)")]
    assert "const holiday = todayCustomHolidayInfo();" in badge
    assert '"휴무 · " + reason' in badge
    assert '"임시 휴무"' in badge
    assert 'dot.classList.add("holiday");' in badge
    assert ".dot.holiday { background: #ef4444; }" in html

    # /api/shop 의 custom_holidays · is_custom_holiday · holiday_reason 반영
    apply_fn = html[html.index("function applyShopInfo(info)"):html.index("async function loadShop()")]
    assert "info.custom_holidays" in apply_fn
    assert "info.is_custom_holiday" in apply_fn
    assert "info.holiday_reason" in apply_fn
    assert "customHolidays = rawHolidays" in apply_fn


def test_chat_html_custom_holiday_disables_four_buttons_and_shows_reason(client):
    html = client.get("/chat").text

    # isClosedByDeliveryHours() → 오늘 임시 휴무일이면 닫힘 판정 (주문 버튼 3개 비활성화·노란 배지 숨김 그대로 동작)
    closed_fn = html[html.index("function isClosedByDeliveryHours()"):html.index("function syncQuickOrderButtons()")]
    assert "if (todayCustomHolidayInfo()) return true;" in closed_fn
    assert "function closedDeliveryHoursToast()" in html
    assert "if (holiday) return customHolidayOrderMessage(holiday);" in html
    assert "return CLOSED_DELIVERY_HOURS_TOAST;" in html

    # 3개 버튼(전체메뉴보기·예약주문·다음에 주문할게요 — 지금 주문할게요는 2026-12-24 제거) + 노란 배지 숨김은 기존 closed 로직을 그대로 탄다
    quick = html[html.index("function syncQuickOrderButtons()"):html.index("// 🚚 주문 진행 중 — 전체메뉴보기 버튼을 회색으로")]
    assert '["scheduleOrderBtn", "leaveChatBtn"].forEach' in quick
    assert 'id="orderNowBtn"' not in html
    assert "const closed = isClosedByDeliveryHours();" in quick
    menu = html[html.index("function syncMenuOrderButton()"):html.index("// 📅 [예약주문]")]
    assert "const closed = isClosedByDeliveryHours();" in menu
    assert 'if (closed && badge) badge.classList.add("hidden");' in menu

    # 클릭 가드 토스트에도 임시 휴무 사유 표시
    assert "오늘은 임시 휴무일(" in html
    assert "이라 주문할 수 없어요." in html
    for fn_name in ("function openScheduleModal()", "async function leaveChat()"):
        start = html.index(fn_name)
        chunk = html[start:start + 900]
        assert "toast(closedDeliveryHoursToast());" in chunk


def test_chat_html_schedule_modal_blocks_custom_holiday_dates(client):
    html = client.get("/chat").text
    assert 'id="scheduleHolidayNotice" class="schedule-notice hidden" role="alert"></div>' in html

    # openScheduleModal — 기본 날짜가 일요일·임시 휴무일이면 다음 날로 넘긴다
    open_fn = html[html.index("function openScheduleModal()"):html.index("function closeScheduleModal()")]
    assert "isSundayDate(defaultDate) || isCustomHolidayDate(defaultDate)" in open_fn
    assert "findCustomHoliday(dateInput.value)" in open_fn
    assert "customHolidayScheduleMessage(dateInput.value, holiday)" in open_fn

    # confirmSchedule — 임시 휴무일이면 예약 차단 + 사유 표기
    confirm_fn = html[html.index("function confirmSchedule()"):html.index("async function leaveChat()")]
    assert "const holiday = findCustomHoliday(date);" in confirm_fn
    assert "customHolidayScheduleMessage(date, holiday)" in confirm_fn
    assert "showScheduleError(holidayMessage);" in confirm_fn

    # 예약 날짜 change 핸들러 — 임시 휴무일 선택 시 비우고 사유 안내
    change_idx = html.index('$("scheduleDate").addEventListener("change"')
    change = html[change_idx:change_idx + 1200]
    assert "const holiday = !sunday ? findCustomHoliday(val) : null;" in change
    assert 'holidayNotice.classList.remove("hidden")' in change
    assert 'holidayNotice.classList.add("hidden")' in change
    assert '$("scheduleDate").value = "";' in change
    assert "customHolidayScheduleMessage(val, holiday)" in change

    # 포장·방문예약 날짜(visitDate)도 임시 휴무일 차단 + 기본 날짜 건너뛰기
    assert "const visitHoliday = findCustomHoliday(visitDate);" in html
    ensure_fn = html[html.index("function ensureDefaultVisitDate()"):html.index("function setOrderType(value)")]
    assert "isSundayDate(minDate) || isCustomHolidayDate(minDate)" in ensure_fn


# ---------------------------------------------------------------------------
# 8. 인라인 JS esprima 파싱 — /admin · /chat
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/chat", "/admin"])
def test_inline_js_parses_with_esprima_custom_holidays(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
