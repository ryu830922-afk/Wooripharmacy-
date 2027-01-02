# -*- coding: utf-8 -*-
"""우리약국(호치민) 자체 주문 배달비·최소주문금액 정책.

배달K 매장 설정의 배달비(ship_price)·최소주문금액(limit_price)은 0원/없음일 수 있지만,
우리약국 자체 웹 주문(/chat · AI 주문 상담 · POST /api/orders)과 매장 안내에서는
아래 정책을 기준으로 안내하고 검증한다.

- 배달 가능 지역: 호치민 전역 (출발지: 996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000,
  좌표 10.729335, 106.707028 — delivery_fee.SHOP_ADDRESS 와 같은 주소)
- 배달비 (실제 도로 주행거리 기준):
    1) 약국에서 도로거리 2.5km 이내 → 무료 (0동)
    2) 사장님이 지도(/admin 🗺️ 배달 구역 설정)에 지정한 구역 안이고 상품 합계 500,000동 이상 → 무료 (0동)
    3) 그 외(또는 지정 구역이라도 500,000동 미만이고 2.5km 초과) → 기본 30,000동 + 추가 2km당 10,000동
       steps = max(1, math.ceil((distance_km - 2.5) / 2.0))
       delivery_fee = 30_000 + (steps - 1) * 10_000
       (2.51~4.5km = 30,000동, 4.51~6.5km = 40,000동, 6.51~8.5km = 50,000동, 12.51~14.5km = 80,000동)
       · 사장님이 지도에 지정한 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만이면
         최대 배달료 100,000동 상한 적용: delivery_fee = min(100_000, raw_fee)
       · 무료구역 밖은 상한 없이 거리 공식 그대로.
    4) 빈홈 그랜드파크(Vinhomes Grand Park) 일대 → 주문금액과 관계없이 정액 80,000동 (무료구역 밖)
    5) Sunrise City · Sunrise Cityview 단지 → 같은 단지 통일 요금(50만동 미만 30,000동 / 50만동 이상 무료).
       두 건물이 2.5km 무료 반경 안팎으로 갈려 배달료가 달라지던 문제를 막기 위해 2.5km 반경·지정 구역보다 우선한다.
  → 실제 계산은 delivery_fee.py 의 calculate_delivery_fee() 가 한다. (도로거리: OSRM, 실패 시 직선거리*1.4)
- 최소 주문금액: 배달 주문(delivery)은 100,000동 이상, 포장·방문예약 주문(pickup)은 최소 주문금액 제한 없음
- 결제: 계좌이체(입금 확인 후 배달 진행) 권장, 만나서 현금결제는 배달시간이 지연될 수 있음 (결제수단은 계좌이체·만나서 현금결제 2종)
- 입금 계좌: (베트남계좌) SHINHAN BANK 700-027-731495 Ryu yeon wook /
            (한국계좌) 국민은행 574401-01-310736 류연욱 (네이버 환율로 입금)
- 주문 취소: 배송중에 개인적인 사정으로 주문취소 시 더이상 우리약국에서 주문 불가
- 영업시간: 베트남 시간(Asia/Ho_Chi_Minh, UTC+7) 기준 월~토 08:00~22:00.
- 배달 가능·주문 접수 시간: 월~토 08:00~21:40 (08:00 <= now < 21:40 만 주문 접수 가능).
  매주 일요일은 정기휴무(주문 불가). 21:40~07:59 및 일요일에는 주문 접수(POST /api/orders)를 받지 않는다.
  📅 예약주문(scheduled_for)도 지금 영업·배달 가능 시간 안일 때만 접수한다(영업시간 외·일요일에는 예약주문도 차단).
  영업시간 외 및 일요일 정기휴무에는 주문이 어렵다(배달 가능 시간 월~토 08:00~21:40에만 주문 가능). 일요일 정기휴무는 2027년 1월 3일부터.
"""

from __future__ import annotations

import copy
import logging
from datetime import datetime, time as dt_time, timedelta, timezone

log = logging.getLogger("woori.shop_policy")

DELIVERY_SCOPE_TEXT = "호치민 전역 배달 가능"
# 우리약국 출발지 주소 (delivery_fee.SHOP_ADDRESS 와 동일·유지)
SHOP_ADDRESS = "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000"
DELIVERY_FREE_RADIUS_KM = 2.5
DELIVERY_ZONE_FREE_MIN_VND = 500_000
DELIVERY_BASE_FEE_VND = 30_000
DELIVERY_OVER_STEP_KM = 2
DELIVERY_OVER_STEP_VND = 10_000
# 지정 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만일 때의 최대 배달료 상한 (무료구역 밖은 상한 없음)
DELIVERY_MAX_FEE_VND = 100_000
# 빈홈 그랜드파크(Vinhomes Grand Park) 정액 배달료 (무료구역 밖이라 주문금액과 관계없이 80,000동)
DELIVERY_VINHOMES_GRAND_PARK_FEE_VND = 80_000
# Sunrise City · Sunrise Cityview 단지 통일 요금 (50만동 미만 30,000동 / 50만동 이상 무료)
DELIVERY_SUNRISE_COMPLEX_FEE_VND = 30_000
DELIVERY_SUNRISE_COMPLEX_FREE_MIN_VND = 500_000
MIN_ORDER_VND = 100_000
# 🛍️ 포장·방문예약(pickup) 주문은 최소 주문금액 제한이 없다 (0동 = 제한 없음).
PICKUP_MIN_ORDER_VND = 0

# 영업시간 — 베트남 시간(Asia/Ho_Chi_Minh, UTC+7) 기준 월~토 08:00~22:00
# 배달 가능·주문 접수 시간 — 월~토 08:00 <= now < 21:40 (21:40부터는 배달 주문 차단)
# 매주 일요일(weekday() == 6)은 정기휴무
VN_TZ = timezone(timedelta(hours=7))
BUSINESS_HOURS_START = dt_time(8, 0)
BUSINESS_HOURS_END = dt_time(22, 0)
DELIVERY_HOURS_START = dt_time(8, 0)
DELIVERY_HOURS_END = dt_time(21, 40)
BUSINESS_HOURS_START_TEXT = "08:00"
BUSINESS_HOURS_END_TEXT = "22:00"
DELIVERY_HOURS_START_TEXT = "08:00"
DELIVERY_HOURS_END_TEXT = "21:40"
BUSINESS_HOURS_LABEL = "08:00~22:00"
DELIVERY_HOURS_LABEL = "08:00~21:40"
BUSINESS_DAYS_LABEL = "월~토"
DELIVERY_DAYS_LABEL = "월~토"
WEEKLY_HOLIDAY_WEEKDAY = 6  # 일요일 (월=0 ... 일=6)
WEEKLY_HOLIDAY_LABEL = "일요일 정기휴무"
WEEKLY_HOLIDAY_START_DATE = "2027-01-03"
WEEKLY_HOLIDAY_START_TEXT = "2027년 1월 3일부터"
BUSINESS_DELIVERY_HOURS_SHORT_LABEL = "월~토 08:00~21:40"
BUSINESS_HOURS_FULL_LABEL = (
    "영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무"
)
BUSINESS_HOURS_TIMEZONE = "Asia/Ho_Chi_Minh"
CLOSED_HOURS_CODE = "closed_hours"
# 📅 임시 휴무일(사장님이 /admin 에서 등록) — 오늘·예약 날짜가 임시 휴무일이면 주문 차단
CUSTOM_HOLIDAY_CODE = "holiday_closed"
CLOSED_HOURS_MESSAGE = (
    "지금은 영업·배달 가능 시간이 아닙니다. "
    "(영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무)"
)
CLOSED_HOURS_FRONTEND_MESSAGE = CLOSED_HOURS_MESSAGE
CLOSED_HOURS_AI_GUIDE = (
    "지금은 영업·배달 가능 시간이 아닙니다. "
    "(영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무) "
    "지금은 바로 주문 접수는 어렵고, 영업·배달 가능 시간(월~토 08:00~21:40)에 다시 주문해 주세요"
)
ORDER_HOURS_GUIDE_TEXT = (
    "배달 가능 시간(월~토 08:00~21:40)에만 주문이 가능하며, 영업시간 외 및 일요일 정기휴무에는 주문이 어렵습니다."
)
BUSINESS_HOURS_POLICY_TEXT = (
    "영업시간은 베트남 시간(Asia/Ho_Chi_Minh) 기준 월~토 08:00~22:00이고, "
    "배달 가능 시간은 월~토 08:00~21:40입니다 (08:00 <= now < 21:40 까지만 배달 주문 접수 가능). "
    "매주 일요일은 정기휴무(2027년 1월 3일부터)입니다. "
    "21:40~07:59 및 일요일에는 주문 접수가 불가합니다. "
    + ORDER_HOURS_GUIDE_TEXT
)


def vn_now() -> datetime:
    """베트남 시간(Asia/Ho_Chi_Minh, UTC+7)의 현재 시각.

    테스트에서는 이 함수를 고정 시각으로 바꿔 영업시간 내/외를 재현한다.
    """
    return datetime.now(VN_TZ)


def vn_today_str(now: datetime | None = None) -> str:
    """베트남 현지 날짜 'YYYY-MM-DD'."""
    return _to_vn_datetime(now).date().isoformat()


# ---------------------------------------------------------------------------
# 📅 임시 휴무일 — 사장님이 /admin 에서 날짜 + 사유를 등록·삭제 (orders.shop_holidays)
# ---------------------------------------------------------------------------

_holidays_provider = None


def set_holidays_provider(provider) -> None:
    """임시 휴무일 목록([{'date','reason'}...])을 읽는 함수를 등록한다.

    server 가 order_store.list_shop_holidays 를 연결한다. 등록되지 않았으면 임시 휴무일 없음.
    """
    global _holidays_provider
    _holidays_provider = provider


def normalize_holidays(holidays) -> list[dict]:
    """holidays 를 [{'date': 'YYYY-MM-DD', 'reason': '...'}] 목록으로 정리한다."""
    out: list[dict] = []
    if not holidays:
        return out
    if isinstance(holidays, dict):
        for key, value in holidays.items():
            date_key = str(key or "").strip()
            if date_key:
                out.append({"date": date_key, "reason": str(value or "").strip()})
        return out
    for item in holidays:
        if isinstance(item, dict):
            date_key = str(item.get("date") or "").strip()
            reason = str(item.get("reason") or "").strip()
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            date_key = str(item[0] or "").strip()
            reason = str(item[1] or "").strip()
        else:
            date_key = str(item or "").strip()
            reason = ""
        if date_key:
            out.append({"date": date_key, "reason": reason})
    return out


def load_custom_holidays() -> list[dict]:
    """등록된 임시 휴무일 목록을 읽는다 (provider 미등록·오류 시 빈 목록)."""
    provider = _holidays_provider
    if provider is None:
        return []
    try:
        return normalize_holidays(provider())
    except Exception:  # noqa: BLE001 - 휴무일 조회 실패로 앱이 멈추지 않게 한다
        log.exception("임시 휴무일 목록을 읽지 못했습니다")
        return []


def get_custom_holiday(date_str: str, holidays=None) -> dict | None:
    """date_str('YYYY-MM-DD')이 임시 휴무일이면 {'date','reason'}, 아니면 None.

    holidays 를 넘기지 않으면 등록된 임시 휴무일 전체를 읽는다.
    """
    key = str(date_str or "").strip()[:10]
    if not key:
        return None
    items = normalize_holidays(holidays) if holidays is not None else load_custom_holidays()
    for item in items:
        if item["date"] == key:
            return item
    return None


def is_custom_holiday_date(date_str: str, holidays=None) -> bool:
    """date_str('YYYY-MM-DD')이 임시 휴무일인지."""
    return get_custom_holiday(date_str, holidays) is not None


def custom_holiday_reason(date_str: str, holidays=None) -> str:
    """date_str('YYYY-MM-DD')의 임시 휴무 사유 (없으면 '')."""
    holiday = get_custom_holiday(date_str, holidays)
    return holiday["reason"] if holiday else ""


def custom_holiday_message(reason: str = "") -> str:
    """오늘 임시 휴무일 주문 차단 안내 문구."""
    reason_text = str(reason or "").strip()
    if reason_text:
        return f"오늘은 임시 휴무일({reason_text})입니다."
    return "오늘은 임시 휴무일입니다."


def custom_holiday_ai_guide(reason: str = "") -> str:
    """AI 상담용 오늘 임시 휴무일 안내 문구."""
    return (
        f"{custom_holiday_message(reason)} "
        "오늘은 주문 접수를 받지 않습니다. "
        "영업·배달 가능 시간(월~토 08:00~21:40)에 다시 주문해 주세요."
    )


def custom_holiday_schedule_message(date_str: str, reason: str = "") -> str:
    """예약 날짜가 임시 휴무일일 때 예약주문 거절 문구."""
    reason_text = str(reason or "").strip()
    if reason_text:
        return (
            f"{date_str}은(는) 임시 휴무일({reason_text})이어서 예약주문을 받지 않아요. "
            "다른 날짜를 선택해 주세요."
        )
    return f"{date_str}은(는) 임시 휴무일이어서 예약주문을 받지 않아요. 다른 날짜를 선택해 주세요."


def _to_vn_datetime(now: datetime | None = None) -> datetime:
    """now(없으면 vn_now())를 베트남 시간대의 aware datetime 으로 바꾼다."""
    dt = now if now is not None else vn_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    return dt.astimezone(VN_TZ)


def business_hours_status(now: datetime | None = None, holidays=None) -> dict:
    """지금 주문 접수 가능 상태 (임시 휴무일 포함).

    - 📅 오늘(베트남 현지 날짜)이 임시 휴무일 → is_open=False, is_delivery_open=False,
      is_custom_holiday=True, holiday_reason=사유
    - 일요일 정기휴무 → False
    - 월~토 08:00 <= now < 21:40 → True
    """
    local = _to_vn_datetime(now)
    date_key = local.date().isoformat()
    items = normalize_holidays(holidays) if holidays is not None else load_custom_holidays()
    holiday = None
    for item in items:
        if item["date"] == date_key:
            holiday = item
            break
    weekly = local.weekday() == WEEKLY_HOLIDAY_WEEKDAY
    in_hours = (not weekly) and (DELIVERY_HOURS_START <= local.time() < DELIVERY_HOURS_END)
    is_custom = holiday is not None
    open_now = bool(in_hours and not is_custom)
    reason = holiday["reason"] if holiday else ""
    return {
        "date": date_key,
        "is_open": open_now,
        "is_delivery_open": open_now,
        "is_weekly_holiday": weekly,
        "is_custom_holiday": is_custom,
        "holiday_reason": reason,
        "holiday_message": custom_holiday_message(reason) if is_custom else "",
        "local_time": local.isoformat(timespec="seconds"),
    }


def is_shop_open(now: datetime | None = None, holidays=None) -> bool:
    """베트남 시간(Asia/Ho_Chi_Minh) 기준 지금 주문 접수 가능(영업·배달 가능 시간) 여부.

    - 📅 오늘이 임시 휴무일이면 항상 False
    - 일요일(weekday() == 6)은 정기휴무 → 항상 False
    - 월~토요일 08:00 <= now < 21:40 이면 True, 그 외(21:40~07:59)는 False
    """
    return business_hours_status(now, holidays)["is_open"]


def is_delivery_open(now: datetime | None = None, holidays=None) -> bool:
    """배달 주문 접수 가능 시간 여부 — is_shop_open 과 같은 기준(월~토 08:00~21:40 · 임시 휴무일)."""
    return is_shop_open(now, holidays)


# ---------------------------------------------------------------------------
# 🕗 영업시간 자동 답변 — /chat 에서 '영업하나요'·'몇 시까지 하나요' 같은 질문에
#    지금 베트남 시간과 임시 휴무일(shop_holidays)을 반영해 바로 답하는 4가지 문구.
#    (2027-01-02 연욱님 '이대로 적용' 승인 문구 그대로)
# ---------------------------------------------------------------------------
STORE_HOURS_STATE_OPEN = "open"                          # 영업·배달 가능 (월~토 08:00~21:40)
STORE_HOURS_STATE_DELIVERY_CLOSED = "delivery_closed"    # 매장은 영업 중, 배달만 마감 (월~토 21:40~22:00)
STORE_HOURS_STATE_CLOSED = "closed"                      # 영업시간 외 (월~토 22:00~08:00)
STORE_HOURS_STATE_HOLIDAY = "holiday"                    # 일요일 정기휴무 또는 임시 휴무일
WEEKDAY_KO_LABELS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")
# 승인 문구의 배달 예상 시간 안내
STORE_HOURS_DELIVERY_ETA_TEXT = "26~34분"

STORE_HOURS_REPLY_OPEN = (
    "네, 지금 영업 중입니다! 😊\n"
    f"• 영업시간: {BUSINESS_DAYS_LABEL} {BUSINESS_HOURS_LABEL}\n"
    f"• 배달 가능: {DELIVERY_HOURS_LABEL} (예상 {STORE_HOURS_DELIVERY_ETA_TEXT})\n"
    f"• {WEEKLY_HOLIDAY_LABEL}\n"
    "\n"
    "아래 [전체메뉴보기]에서 바로 주문하실 수 있어요."
)
STORE_HOURS_REPLY_CLOSED = (
    "지금은 영업시간이 아닙니다.\n"
    f"• 영업시간: {BUSINESS_DAYS_LABEL} {BUSINESS_HOURS_LABEL}\n"
    f"• 배달 가능: {DELIVERY_HOURS_LABEL} · {WEEKLY_HOLIDAY_LABEL}\n"
    "\n"
    "병원이나 응급상황이시면 아래 [병원 안내]·[응급상황] 버튼을 눌러 주세요."
)
# 배달만 마감(21:40~22:00) — 바로 다음 영업일이 내일(월~금)일 때의 승인 문구
STORE_HOURS_REPLY_DELIVERY_CLOSED = (
    f"매장은 {BUSINESS_HOURS_END_TEXT}까지 열려 있지만, 오늘 배달 주문은 마감({DELIVERY_HOURS_END_TEXT})되었습니다.\n"
    "방문 구매는 가능하며, 배달은 내일(일요일 제외) 08:00부터 다시 받습니다."
)
STORE_HOURS_REPLY_HOLIDAY_TEMPLATE = (
    "오늘은 휴무일({label})입니다.\n"
    "다음 영업일({next_day} 08:00)에 다시 문 엽니다!"
)
STORE_HOURS_EMPTY_HOLIDAY_REASON_LABEL = "임시 휴무"


def _holiday_for_date(items: list[dict], date_key: str) -> dict | None:
    for item in items:
        if item["date"] == date_key:
            return item
    return None


def next_business_day(now: datetime | None = None, holidays=None):
    """오늘 다음의 첫 영업일(일요일 정기휴무·임시 휴무일 제외)의 날짜(date).

    임시 휴무일이 연달아 있으면 그만큼 건너뛴다.
    """
    local = _to_vn_datetime(now)
    items = normalize_holidays(holidays) if holidays is not None else load_custom_holidays()
    holiday_dates = {item["date"] for item in items}
    day = local.date()
    for _ in range(370):
        day = day + timedelta(days=1)
        if day.weekday() == WEEKLY_HOLIDAY_WEEKDAY:
            continue
        if day.isoformat() in holiday_dates:
            continue
        return day
    return day  # pragma: no cover - 1년 넘게 휴무일이 채워진 비정상 데이터 방어


def _store_hours_day_label(from_date, target_date) -> str:
    """다음 영업일 표기 — 가까우면 '월요일', 7일 이상 뒤면 'M월 D일(월요일)'."""
    weekday_label = WEEKDAY_KO_LABELS[target_date.weekday()]
    if (target_date - from_date).days <= 6:
        return weekday_label
    return f"{target_date.month}월 {target_date.day}일({weekday_label})"


def _store_hours_delivery_closed_reply(local: datetime, items: list[dict]) -> str:
    next_day = next_business_day(local, items)
    days_ahead = (next_day - local.date()).days
    if days_ahead == 1:
        # 내일이 바로 영업일(월~금, 임시 휴무일 아님) → 승인 문구 그대로
        return STORE_HOURS_REPLY_DELIVERY_CLOSED
    next_label = _store_hours_day_label(local.date(), next_day)
    return (
        f"매장은 {BUSINESS_HOURS_END_TEXT}까지 열려 있지만, 오늘 배달 주문은 마감({DELIVERY_HOURS_END_TEXT})되었습니다.\n"
        f"방문 구매는 가능하며, 배달은 {next_label} 08:00부터 다시 받습니다."
    )


def store_hours_auto_reply(now: datetime | None = None, holidays=None) -> dict:
    """🕗 지금 영업 상태(4가지)와 영업시간 문의 자동 답변 문구를 돌려준다.

    - state: open / delivery_closed / closed / holiday
    - reply: /chat 에 그대로 보낼 승인 문구
    - 임시 휴무일(shop_holidays)이 일요일과 겹치면 임시 휴무 사유를 먼저 보여준다.
    """
    local = _to_vn_datetime(now)
    items = normalize_holidays(holidays) if holidays is not None else load_custom_holidays()
    date_key = local.date().isoformat()
    holiday = _holiday_for_date(items, date_key)
    weekly = local.weekday() == WEEKLY_HOLIDAY_WEEKDAY
    is_custom = holiday is not None
    holiday_reason = str(holiday.get("reason") or "").strip() if holiday else ""
    local_time = local.time()

    if is_custom or weekly:
        state = STORE_HOURS_STATE_HOLIDAY
        if is_custom:
            label = holiday_reason or STORE_HOURS_EMPTY_HOLIDAY_REASON_LABEL
        else:
            label = WEEKLY_HOLIDAY_LABEL
        next_day = next_business_day(local, items)
        reply = STORE_HOURS_REPLY_HOLIDAY_TEMPLATE.format(
            label=label,
            next_day=_store_hours_day_label(local.date(), next_day),
        )
    elif DELIVERY_HOURS_START <= local_time < DELIVERY_HOURS_END:
        state = STORE_HOURS_STATE_OPEN
        next_day = local.date()
        reply = STORE_HOURS_REPLY_OPEN
    elif BUSINESS_HOURS_START <= local_time < BUSINESS_HOURS_END:
        state = STORE_HOURS_STATE_DELIVERY_CLOSED
        next_day = next_business_day(local, items)
        reply = _store_hours_delivery_closed_reply(local, items)
    else:
        state = STORE_HOURS_STATE_CLOSED
        next_day = next_business_day(local, items)
        reply = STORE_HOURS_REPLY_CLOSED

    return {
        "state": state,
        "reply": reply,
        "date": date_key,
        "local_time": local.isoformat(timespec="seconds"),
        "is_open": state == STORE_HOURS_STATE_OPEN,
        "is_delivery_open": state == STORE_HOURS_STATE_OPEN,
        "is_weekly_holiday": weekly,
        "is_custom_holiday": is_custom,
        "holiday_reason": holiday_reason,
        "next_open_date": next_day.isoformat(),
    }


# 📦 /admin [배달 종료건] 탭·건수 — 영업시간이 끝나면 탭에서만 비우고 DB 는 그대로 보관한다.
COMPLETED_TAB_HIDDEN_AFTER_CLOSE_REASON = "영업 종료(22:00) 후"
COMPLETED_TAB_HIDDEN_SUNDAY_REASON = "일요일 정기휴무"


def completed_tab_visibility(now: datetime | None = None) -> dict:
    """📦 /admin [배달 종료건] 탭·건수 표시 창 — 영업시간이 끝나면 탭에서만 자동으로 빈다.

    베트남 시간(Asia/Ho_Chi_Minh) 기준:
    - 월~토 22:00(영업 종료) 전: 오늘(date) 날짜에 완료된 completed 주문만 탭·건수에 표시
    - 22:00 이후 또는 일요일: completed 주문을 탭·건수에서 숨긴다(0건)
    DB 의 주문 데이터는 절대 삭제하지 않는다(이전 주문내역·주문 내역 검색에서 과거 완료 주문 그대로 조회).
    """
    local = _to_vn_datetime(now)
    date_key = local.date().isoformat()
    sunday = local.weekday() == WEEKLY_HOLIDAY_WEEKDAY
    after_close = local.time() >= BUSINESS_HOURS_END
    show = not (after_close or sunday)
    reason = ""
    if after_close:
        reason = COMPLETED_TAB_HIDDEN_AFTER_CLOSE_REASON
    elif sunday:
        reason = COMPLETED_TAB_HIDDEN_SUNDAY_REASON
    return {
        "show_completed": show,
        "date": date_key,
        "after_close": after_close,
        "weekly_holiday": sunday,
        "reason": reason,
    }


# 🗂️ /admin [주문 취소건] 탭·건수 — [배달 종료건] 과 똑같이 영업시간이 끝나면 탭에서만 비우고 DB 는 그대로 보관한다.
CANCELLED_TAB_HIDDEN_AFTER_CLOSE_REASON = COMPLETED_TAB_HIDDEN_AFTER_CLOSE_REASON
CANCELLED_TAB_HIDDEN_SUNDAY_REASON = COMPLETED_TAB_HIDDEN_SUNDAY_REASON
CANCELLED_TAB_HIDDEN_HOLIDAY_REASON = "임시 휴무일"


def cancelled_tab_visibility(now: datetime | None = None, holidays=None) -> dict:
    """🗂️ /admin [주문 취소건] 탭·건수 표시 창 — [배달 종료건] 과 같은 규칙으로 영업시간이 끝나면 탭에서만 자동으로 빈다.

    베트남 시간(Asia/Ho_Chi_Minh) 기준 — completed_tab_visibility 와 같은 기준:
    - 월~토 22:00(영업 종료) 전: 오늘(date) 날짜에 취소된 cancelled 주문만 탭·건수에 표시
    - 22:00 이후 · 일요일 · 📅 임시 휴무일: cancelled 주문을 탭·건수에서 숨긴다(0건)
    DB 의 주문 데이터는 절대 삭제하지 않는다(주문 내역 검색에서 과거 취소 주문 그대로 조회).
    """
    base = completed_tab_visibility(now)
    date_key = base["date"]
    after_close = bool(base["after_close"])
    sunday = bool(base["weekly_holiday"])
    items = normalize_holidays(holidays) if holidays is not None else load_custom_holidays()
    holiday = None
    for item in items:
        if item["date"] == date_key:
            holiday = item
            break
    custom_holiday = holiday is not None
    show = not (after_close or sunday or custom_holiday)
    reason = ""
    if after_close:
        reason = CANCELLED_TAB_HIDDEN_AFTER_CLOSE_REASON
    elif sunday:
        reason = CANCELLED_TAB_HIDDEN_SUNDAY_REASON
    elif custom_holiday:
        holiday_reason = str((holiday or {}).get("reason") or "").strip()
        reason = f"{CANCELLED_TAB_HIDDEN_HOLIDAY_REASON}({holiday_reason})" if holiday_reason else CANCELLED_TAB_HIDDEN_HOLIDAY_REASON
    return {
        "show_cancelled": show,
        "date": date_key,
        "after_close": after_close,
        "weekly_holiday": sunday,
        "custom_holiday": custom_holiday,
        "holiday_reason": str((holiday or {}).get("reason") or "").strip(),
        "reason": reason,
    }


def business_hours_info(now: datetime | None = None, holidays=None) -> dict:
    """화면·API 용 현재 영업 상태 요약 (임시 휴무일 포함)."""
    local = _to_vn_datetime(now)
    items = normalize_holidays(holidays) if holidays is not None else load_custom_holidays()
    status = business_hours_status(local, items)
    open_now = status["is_open"]
    return {
        "is_open": open_now,
        "is_delivery_open": status["is_delivery_open"],
        "business_hours_label": BUSINESS_HOURS_LABEL,
        "business_hours_full_label": BUSINESS_HOURS_FULL_LABEL,
        "business_days_label": BUSINESS_DAYS_LABEL,
        "delivery_hours_label": DELIVERY_HOURS_LABEL,
        "delivery_hours_full_label": DELIVERY_DAYS_LABEL + " " + DELIVERY_HOURS_LABEL,
        "delivery_days_label": DELIVERY_DAYS_LABEL,
        "delivery_start": DELIVERY_HOURS_START_TEXT,
        "delivery_end": DELIVERY_HOURS_END_TEXT,
        "weekly_holiday": "일요일",
        "weekly_holiday_text": WEEKLY_HOLIDAY_LABEL,
        "weekly_holiday_start_date": WEEKLY_HOLIDAY_START_DATE,
        "is_weekly_holiday": status["is_weekly_holiday"],
        "is_custom_holiday": status["is_custom_holiday"],
        "holiday_reason": status["holiday_reason"],
        "holiday_message": status["holiday_message"],
        "date": status["date"],
        "custom_holidays": [{"date": item["date"], "reason": item["reason"]} for item in items],
        "start": BUSINESS_HOURS_START_TEXT,
        "end": BUSINESS_HOURS_END_TEXT,
        "timezone": BUSINESS_HOURS_TIMEZONE,
        "local_time": local.isoformat(timespec="seconds"),
    }


def apply_business_hours_to_shop(info: dict, now: datetime | None = None, holidays=None) -> dict:
    """매장 정보 dict 에 현재 영업 상태(일요일 정기휴무·임시 휴무일 포함)를 반영한다."""
    if not isinstance(info, dict):
        return info
    hours = business_hours_info(now, holidays)
    info["is_open"] = hours["is_open"]
    info["is_delivery_open"] = hours["is_delivery_open"]
    info["is_custom_holiday"] = hours["is_custom_holiday"]
    info["holiday_reason"] = hours["holiday_reason"]
    info["holiday_message"] = hours["holiday_message"]
    info["custom_holidays"] = hours["custom_holidays"]
    info["business_hours_label"] = BUSINESS_HOURS_LABEL
    info["business_hours_full_label"] = BUSINESS_HOURS_FULL_LABEL
    info["delivery_hours_label"] = DELIVERY_HOURS_LABEL
    info["business_hours"] = hours
    status = dict(info.get("status") or {})
    status["is_open"] = hours["is_open"]
    status["is_delivery_open"] = hours["is_delivery_open"]
    status["is_custom_holiday"] = hours["is_custom_holiday"]
    status["holiday_reason"] = hours["holiday_reason"]
    info["status"] = status
    return info


# 화면·안내에 그대로 쓰는 짧은 문구
DELIVERY_FEE_TEXT = (
    "호치민 전역 배달 가능 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · "
    "그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · "
    "빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동"
)
DELIVERY_FEE_OVER_RADIUS_TEXT = "도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동"
DELIVERY_MAX_FEE_TEXT = "지정 무료구역 500,000동 미만 시 최대 100,000동 상한"
DELIVERY_VINHOMES_GRAND_PARK_TEXT = "빈홈 그랜드파크(Vinhomes Grand Park) 정액 80,000동"
DELIVERY_SUNRISE_COMPLEX_TEXT = (
    "Sunrise City · Sunrise Cityview 동일 요금: 50만동 미만 30,000동 / 50만동 이상 무료"
)
MIN_ORDER_TEXT = "100,000동 이상"
PICKUP_MIN_ORDER_TEXT = "제한 없음"

# AI·매장 안내용 문장
DELIVERY_FEE_POLICY_TEXT = (
    "호치민 전역으로 배달하며, 실제 도로 주행거리 기준으로 약국에서 2.5km 이내는 무료배송입니다. "
    "사장님이 지도에 지정한 배달 구역 안이면서 상품 합계가 500,000동 이상이어도 무료배송입니다. "
    "그 외 지역(또는 지정 구역이라도 500,000동 미만이고 도로거리 2.5km를 넘는 경우)은 "
    "도로거리 2.5km 초과 시 기본 30,000동에 추가 2km당 10,000동씩 더해집니다 "
    "(예: 2.6~4.5km 30,000동, 4.6~6.5km 40,000동, 6.6~8.5km 50,000동, 12.6~14.5km 80,000동). "
    "사장님이 지도에 지정한 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만이면 "
    "배달료가 최대 100,000동을 넘지 않습니다. 무료구역 밖은 상한 없이 거리 공식 그대로 계산합니다. "
    "빈홈 그랜드파크(Vinhomes Grand Park) 일대는 무료구역 밖으로, 주문금액과 관계없이 정액 80,000동입니다. "
    "Sunrise City · Sunrise Cityview 단지는 같은 단지 통일 요금으로 50만동 미만 30,000동, 50만동 이상 무료입니다. "
    "손님 주문서에서 주소를 입력하거나 지도에서 위치를 찍으면 배달비가 자동으로 계산됩니다."
)
MIN_ORDER_POLICY_TEXT = "최소 주문금액은 배달 주문 100,000동 이상입니다. 포장·방문예약 주문은 최소 주문금액 제한이 없습니다."
PICKUP_MIN_ORDER_POLICY_TEXT = "포장·방문예약 주문은 최소 주문금액 제한이 없습니다."


def min_order_vnd(order_type: str = "delivery") -> int:
    """수령 방식별 최소 주문금액 — 🚚 배달 주문은 100,000동, 🛍️ 포장·방문예약(pickup)은 0동(제한 없음)."""
    return PICKUP_MIN_ORDER_VND if str(order_type or "").strip().lower() == "pickup" else MIN_ORDER_VND

# 결제 · 입금 계좌 안내 (첫 인사 공지와 같은 내용)
PAYMENT_ACCOUNTS: dict[str, dict[str, str]] = {
    "vietnam": {
        "label": "베트남계좌",
        "bank": "SHINHAN BANK",
        "account_number": "700-027-731495",
        "account_holder": "Ryu yeon wook",
    },
    "korea": {
        "label": "한국계좌",
        "bank": "국민은행",
        "account_number": "574401-01-310736",
        "account_holder": "류연욱",
        "note": "네이버 환율로 입금",
    },
}
PAYMENT_POLICY_TEXT = (
    "결제 방법은 계좌이체와 만나서 현금결제 두 가지이며, 계좌이체를 권장합니다. "
    "계좌이체는 입금 확인 후 배달을 진행하고, 만나서 현금결제는 배달 시간이 지연될 수 있습니다.\n"
    "  · (베트남계좌) SHINHAN BANK 700-027-731495 Ryu yeon wook\n"
    "  · (한국계좌) 국민은행 574401-01-310736 류연욱 (네이버 환율로 입금)"
)
CANCELLATION_POLICY_TEXT = "배송중에 개인적인 사정으로 주문을 취소하는 경우 더이상 우리약국에서 주문하실 수 없습니다."

POLICY_NOTE = (
    "우리약국 자체 주문 정책: 호치민 전역 배달 가능. 배달비는 실제 도로 주행거리 기준으로 약국에서 2.5km 이내 무료, "
    "사장님이 지도에 지정한 구역 안이면서 상품 합계 500,000동 이상이면 무료, "
    "그 외(또는 지정 구역이라도 500,000동 미만이고 도로거리 2.5km 초과)는 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동이 더해집니다. "
    "지정 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만이면 최대 100,000동 상한이 적용되고(무료구역 밖은 상한 없음), "
    "빈홈 그랜드파크(Vinhomes Grand Park) 일대는 정액 80,000동입니다. "
    "Sunrise City · Sunrise Cityview 단지는 50만동 미만 30,000동 / 50만동 이상 무료입니다. "
    "최소 주문금액은 배달 주문 100,000동 이상이며, 포장·방문예약 주문은 최소 주문금액 제한이 없습니다. "
    "영업시간은 베트남 시간 기준 월~토 08:00~22:00, 배달 가능 시간은 월~토 08:00~21:40(21:40부터 배달 주문 차단)이며 매주 일요일은 정기휴무(2027년 1월 3일부터)로, 21:40~07:59 및 일요일에는 주문을 접수하지 않습니다. "
    "결제는 계좌이체(입금 확인 후 배달 진행) 또는 만나서 현금결제(배달 시간이 지연될 수 있음) 중 선택할 수 있습니다. "
    "배송중에 개인적인 사정으로 주문을 취소하는 경우 더이상 우리약국에서 주문하실 수 없습니다. "
    "(배달K 매장 설정값이 아니라 자체 주문 정책이 적용됩니다.)"
)


def apply_shop_policy(info: dict, now: datetime | None = None, holidays=None) -> dict:
    """배달K 매장 정보(dict)에 우리약국 자체 주문 정책을 덮어쓴 사본을 돌려준다.

    - delivery.delivery_fee_vnd = 0  (기본 배달비 — 실제 배달비는 주소·좌표로 delivery_fee.calculate_delivery_fee 가 계산)
    - delivery.min_order_vnd = 100,000 (최소 주문금액)
    - order_policy 에 정책 원문을 함께 실어 AI·화면이 그대로 인용할 수 있게 한다.
    """
    if not isinstance(info, dict):
        return info
    out = copy.deepcopy(info)
    delivery = dict(out.get("delivery") or {})
    delivery.update(
        {
            "delivery_fee_vnd": 0,
            "delivery_fee_text": DELIVERY_FEE_TEXT,
            "delivery_scope": "호치민 전역",
            "delivery_scope_text": DELIVERY_SCOPE_TEXT,
            "shop_address": SHOP_ADDRESS,
            "delivery_free_radius_km": DELIVERY_FREE_RADIUS_KM,
            "delivery_fee_over_radius_text": DELIVERY_FEE_OVER_RADIUS_TEXT,
            "delivery_zone_free_min_vnd": DELIVERY_ZONE_FREE_MIN_VND,
            "delivery_base_fee_vnd": DELIVERY_BASE_FEE_VND,
            "delivery_over_step_km": DELIVERY_OVER_STEP_KM,
            "delivery_over_step_vnd": DELIVERY_OVER_STEP_VND,
            "delivery_max_fee_vnd": DELIVERY_MAX_FEE_VND,
            "delivery_vinhomes_grand_park_fee_vnd": DELIVERY_VINHOMES_GRAND_PARK_FEE_VND,
            "delivery_sunrise_complex_fee_vnd": DELIVERY_SUNRISE_COMPLEX_FEE_VND,
            "delivery_sunrise_complex_free_min_vnd": DELIVERY_SUNRISE_COMPLEX_FREE_MIN_VND,
            "delivery_sunrise_complex_text": DELIVERY_SUNRISE_COMPLEX_TEXT,
            "delivery_max_fee_text": DELIVERY_MAX_FEE_TEXT,
            "delivery_vinhomes_grand_park_text": DELIVERY_VINHOMES_GRAND_PARK_TEXT,
            "min_order_vnd": MIN_ORDER_VND,
            "min_order_text": MIN_ORDER_TEXT,
            "policy_note": POLICY_NOTE,
        }
    )
    out["delivery"] = delivery
    out["order_policy"] = {
        "delivery_scope": "호치민 전역",
        "delivery_scope_text": DELIVERY_SCOPE_TEXT,
        "shop_address": SHOP_ADDRESS,
        "delivery_free_radius_km": DELIVERY_FREE_RADIUS_KM,
        "delivery_fee_text": DELIVERY_FEE_TEXT,
        "delivery_fee_policy": DELIVERY_FEE_POLICY_TEXT,
        "delivery_zone_free_min_vnd": DELIVERY_ZONE_FREE_MIN_VND,
        "delivery_base_fee_vnd": DELIVERY_BASE_FEE_VND,
        "delivery_over_step_km": DELIVERY_OVER_STEP_KM,
        "delivery_over_step_vnd": DELIVERY_OVER_STEP_VND,
        "delivery_max_fee_vnd": DELIVERY_MAX_FEE_VND,
        "delivery_vinhomes_grand_park_fee_vnd": DELIVERY_VINHOMES_GRAND_PARK_FEE_VND,
        "delivery_sunrise_complex_fee_vnd": DELIVERY_SUNRISE_COMPLEX_FEE_VND,
        "delivery_sunrise_complex_free_min_vnd": DELIVERY_SUNRISE_COMPLEX_FREE_MIN_VND,
        "delivery_sunrise_complex_text": DELIVERY_SUNRISE_COMPLEX_TEXT,
        "delivery_max_fee_text": DELIVERY_MAX_FEE_TEXT,
        "delivery_vinhomes_grand_park_text": DELIVERY_VINHOMES_GRAND_PARK_TEXT,
        "delivery_over_radius_text": DELIVERY_FEE_OVER_RADIUS_TEXT,
        "min_order_vnd": MIN_ORDER_VND,
        "min_order_text": MIN_ORDER_TEXT,
        "min_order_policy": MIN_ORDER_POLICY_TEXT,
        "pickup_min_order_vnd": PICKUP_MIN_ORDER_VND,
        "pickup_min_order_text": PICKUP_MIN_ORDER_TEXT,
        "pickup_min_order_policy": PICKUP_MIN_ORDER_POLICY_TEXT,
        "business_hours_start": BUSINESS_HOURS_START_TEXT,
        "business_hours_end": BUSINESS_HOURS_END_TEXT,
        "business_hours_label": BUSINESS_HOURS_LABEL,
        "business_hours_full_label": BUSINESS_HOURS_FULL_LABEL,
        "business_days_label": BUSINESS_DAYS_LABEL,
        "delivery_hours_start": DELIVERY_HOURS_START_TEXT,
        "delivery_hours_end": DELIVERY_HOURS_END_TEXT,
        "delivery_hours_label": DELIVERY_HOURS_LABEL,
        "delivery_hours_full_label": DELIVERY_DAYS_LABEL + " " + DELIVERY_HOURS_LABEL,
        "delivery_days_label": DELIVERY_DAYS_LABEL,
        "weekly_holiday": "일요일",
        "weekly_holiday_text": WEEKLY_HOLIDAY_LABEL,
        "weekly_holiday_start_date": WEEKLY_HOLIDAY_START_DATE,
        "business_hours_timezone": BUSINESS_HOURS_TIMEZONE,
        "business_hours_policy": BUSINESS_HOURS_POLICY_TEXT,
        "payment_policy": PAYMENT_POLICY_TEXT,
        "payment_accounts": copy.deepcopy(PAYMENT_ACCOUNTS),
        "cancellation_policy": CANCELLATION_POLICY_TEXT,
        "note": POLICY_NOTE,
    }
    # 현재 영업 여부 (베트남 시간 08:00~22:00 · 임시 휴무일) — AI·화면이 함께 쓴다.
    apply_business_hours_to_shop(out, now=now, holidays=holidays)
    return out
