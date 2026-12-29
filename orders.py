# -*- coding: utf-8 -*-
"""우리약국(호치민) 자체 웹 주문 저장소 — SQLite.

- 주문 번호: WR-YYYYMMDD-NNN (호치민 시간 기준, 날짜별 3자리 일련번호)
- 고객은 주문 생성 시 받은 order_token 으로만 자기 주문 상태를 조회할 수 있다.
- 수령 방식(order_type): delivery(배달 주문, 기본값) / pickup(포장·방문예약)
  - pickup 주문은 배달비 0동 · 배달 주소 불필요 · 방문 일시(visit_time, 'YYYY-MM-DD HH:MM') 필수
- 상태: pending(접수 대기) -> preparing(준비 중) -> delivering(배달 출발) -> completed(배달 완료)
  - pickup 주문: pending -> preparing -> ready_for_pickup(📦 포장 완료 · 픽업 대기) -> completed(수령 완료)
        언제든 (최종 상태 전까지) cancelled(취소)
- DB 경로: ORDERS_DB_PATH 환경변수, 기본값은 이 파일과 같은 폴더의 orders.db
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

VN_TZ = timezone(timedelta(hours=7))

log = logging.getLogger("woori.orders")

STATUS_FLOW: dict[str, dict[str, Any]] = {
    "pending": {"label": "접수 대기", "next": ["preparing", "cancelled"]},
    "preparing": {"label": "준비 중", "next": ["delivering", "cancelled"]},
    "delivering": {"label": "배달 출발", "next": ["completed"]},
    "ready_for_pickup": {"label": "📦 포장 완료 (픽업 대기)", "next": ["completed", "cancelled"]},
    "completed": {"label": "배달 완료", "next": []},
    "cancelled": {"label": "취소", "next": []},
}
# 포장·방문예약(pickup) 주문 전용 상태 전이 — 배달 출발(delivering) 대신 포장 완료(ready_for_pickup)를 거친다.
PICKUP_STATUS_FLOW: dict[str, dict[str, Any]] = {
    "pending": {"label": "접수 대기", "next": ["preparing", "cancelled"]},
    "preparing": {"label": "준비 중", "next": ["ready_for_pickup", "cancelled"]},
    "ready_for_pickup": {"label": "📦 포장 완료 (픽업 대기)", "next": ["completed", "cancelled"]},
    "completed": {"label": "수령 완료", "next": []},
    "cancelled": {"label": "취소", "next": []},
}
STATUS_ORDER = ["pending", "preparing", "delivering", "ready_for_pickup", "completed", "cancelled"]
STATUS_ALIASES = {
    "pending": "pending",
    "접수 대기": "pending",
    "접수대기": "pending",
    "preparing": "preparing",
    "accepted": "preparing",
    "accept": "preparing",
    "접수 확인": "preparing",
    "접수확인": "preparing",
    "주문 확인": "preparing",
    "주문확인": "preparing",
    "준비 중": "preparing",
    "준비중": "preparing",
    "delivering": "delivering",
    "배달 출발": "delivering",
    "배달출발": "delivering",
    "ready_for_pickup": "ready_for_pickup",
    "ready-for-pickup": "ready_for_pickup",
    "readyforpickup": "ready_for_pickup",
    "포장 완료": "ready_for_pickup",
    "포장완료": "ready_for_pickup",
    "픽업 대기": "ready_for_pickup",
    "픽업대기": "ready_for_pickup",
    "포장": "ready_for_pickup",
    "completed": "completed",
    "배달 완료": "completed",
    "배달완료": "completed",
    "수령 완료": "completed",
    "수령완료": "completed",
    "완료": "completed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "취소": "cancelled",
}

ORDER_TYPE_DELIVERY = "delivery"
ORDER_TYPE_PICKUP = "pickup"
ORDER_TYPE_LABELS: dict[str, str] = {
    "delivery": "🚚 배달 주문",
    "pickup": "🛍️ 포장·방문예약",
}
ORDER_TYPE_ALIASES = {
    "delivery": "delivery",
    "deliver": "delivery",
    "배달": "delivery",
    "배달 주문": "delivery",
    "배달주문": "delivery",
    "pickup": "pickup",
    "pick-up": "pickup",
    "takeout": "pickup",
    "포장": "pickup",
    "포장 주문": "pickup",
    "방문예약": "pickup",
    "방문 예약": "pickup",
    "포장·방문예약": "pickup",
    "포장·방문 예약": "pickup",
    "포장.방문예약": "pickup",
    "포장/방문예약": "pickup",
    "픽업": "pickup",
}
PICKUP_ADDRESS_LABEL = "약국 방문 포장"
VISIT_OPEN_TIME = "08:00"
VISIT_CLOSE_TIME = "22:00"
# 📅 예약주문 일시(scheduled_for) — 배달은 배달 가능 시간(08:00~21:40), 포장·방문예약은 영업시간(08:00~22:00) 안에서 고른다.
SCHEDULE_DELIVERY_OPEN_TIME = "08:00"
SCHEDULE_DELIVERY_CLOSE_TIME = "21:40"
SCHEDULE_PICKUP_OPEN_TIME = "08:00"
SCHEDULE_PICKUP_CLOSE_TIME = "22:00"
SCHEDULE_SUNDAY_MESSAGE = "일요일은 정기휴무예요. 월~토요일을 선택해 주세요."
_VISIT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_VISIT_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_VISIT_DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::\d{2})?$")

PAYMENT_METHODS: dict[str, str] = {
    "bank_transfer": "계좌이체",
    "cash": "만나서 현금결제",
    "pay_on_delivery": "배달 시 결제",
}

# ✅ 주문 접수 직후 손님 채팅창에 1개만 뜨는 안내 말풍선 — 예약주문(scheduled_for)이면 예약주문 문구
# (/api/orders 성공 시 세션이 있으면 채팅 세션에 assistant 메시지로 1회 저장하고 응답의 chat_notice 로 돌려준다)
ORDER_RECEIVED_CHAT_NOTICE_TEMPLATE = "✅ 주문접수되었습니다. · 주문번호 {order_id}"
SCHEDULED_ORDER_RECEIVED_CHAT_NOTICE_TEMPLATE = (
    "📅 예약주문되었습니다. · 주문번호 {order_id}\n"
    "예약 일시: {scheduled_for}"
)


def order_received_chat_notice(order_id: Any, scheduled_for: Any = "") -> str:
    """주문 접수 안내 말풍선 문구 — 예약 일시가 있으면 예약주문되었습니다, 없으면 주문접수되었습니다."""
    oid = str(order_id or "").strip()
    when = str(scheduled_for or "").strip().replace("T", " ")[:16]
    if when:
        return SCHEDULED_ORDER_RECEIVED_CHAT_NOTICE_TEMPLATE.format(order_id=oid, scheduled_for=when)
    return ORDER_RECEIVED_CHAT_NOTICE_TEMPLATE.format(order_id=oid)


# 📦 사장님이 '준비 중'(preparing)으로 바꿀 때 손님 채팅창에 1회 자동 발송하는 안내
# (계좌이체 주문이면 이체 후 캡쳐본 안내 줄을 덧붙인다 · 현금결제 등은 준비중입니다.만)
PREPARING_CHAT_NOTICE = "📦 준비중입니다."
PREPARING_BANK_TRANSFER_CHAT_NOTICE = (
    "📦 준비중입니다.\n"
    "계좌이체 선택하셨으므로 이체 후 캡쳐본 보내주세요."
)


def preparing_chat_notice(payment_method: Any) -> str:
    """'준비 중' 전환 시 자동 안내 문구 — 계좌이체(bank_transfer)만 캡쳐본 안내를 함께 보낸다."""
    if str(payment_method or "").strip() == "bank_transfer":
        return PREPARING_BANK_TRANSFER_CHAT_NOTICE
    return PREPARING_CHAT_NOTICE


# 📦 사장님이 '포장 완료'(ready_for_pickup)로 바꿀 때 손님 채팅창에 1회 자동 발송하는 안내
# (방문 예정 시간(visit_time)이 있으면 마지막 줄에 '방문 예정: …'을 붙이고, 없으면 뺀다)
READY_FOR_PICKUP_CHAT_NOTICE = (
    "📦 포장이 완료되었습니다!\n"
    "우리약국(호치민)에서 픽업해 주세요."
)
READY_FOR_PICKUP_CHAT_NOTICE_WITH_VISIT_TEMPLATE = (
    "📦 포장이 완료되었습니다!\n"
    "우리약국(호치민)에서 픽업해 주세요.\n"
    "방문 예정: {visit_time}"
)


def ready_for_pickup_chat_notice(visit_time: Any = "") -> str:
    """'포장 완료' 전환 시 자동 안내 문구 — 방문 예정 시간이 있으면 '방문 예정: {visit_time}' 줄을 붙인다."""
    when = str(visit_time or "").strip().replace("T", " ")[:16]
    if when:
        return READY_FOR_PICKUP_CHAT_NOTICE_WITH_VISIT_TEMPLATE.format(visit_time=when)
    return READY_FOR_PICKUP_CHAT_NOTICE


# 🛵 '배달 출발'(delivering) 전환 시 손님 채팅창에 1회 자동 발송하는 안내
# (도착 예정 시간(분)이 있으면 2번째 줄에, 기사 오토바이 번호가 있으면 그다음 줄에 넣고,
#  없으면 그 줄을 각각 빼고 보낸다)
DELIVERING_CHAT_NOTICE_WITH_ETA_TEMPLATE = (
    "🛵 배달이 출발했습니다!\n"
    # 🕒 연욱님 요청(2026-12-23): 도착 예정 시간(분) 옆에 계산된 실제 도착 시각(HH:MM) 표시
    "도착 예정 시간: 약 {eta_minutes}분 ({eta_hhmm} 도착 예정)\n"
    "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다. 배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다."
)
DELIVERING_CHAT_NOTICE_WITHOUT_ETA = (
    "🛵 배달이 출발했습니다!\n"
    "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다. 배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다."
)
# 🛵 배달 출발 안내에 기사 오토바이 번호가 있으면 넣는 줄 (마지막 교통·날씨 안내 줄 바로 위)
DELIVERING_CHAT_NOTICE_DRIVER_PLATE_TEMPLATE = "기사오토바이 번호 {driver_plate}입니다."
# 🛵 이미 '배달 출발'한 주문에서 기사 오토바이 번호를 새 번호로 바꿀 때 손님 채팅에 1회 보내는 안내
DRIVER_PLATE_CHAT_NOTICE_TEMPLATE = "🛵 기사오토바이 번호 {driver_plate}입니다."


def driver_plate_chat_notice(driver_plate: Any) -> str:
    """기사 오토바이 번호 설정·변경 안내 — 번호가 비어 있으면(해제) 빈 문자열을 돌려준다(발송 안 함)."""
    try:
        plate = clean_driver_plate(driver_plate)
    except OrderError:
        plate = ""
    if not plate:
        return ""
    return DRIVER_PLATE_CHAT_NOTICE_TEMPLATE.format(driver_plate=plate)


def eta_arrival_hhmm(eta_minutes: Any, departed_at: Any = "", now: datetime | None = None) -> str:
    """🕒 배달 도착 예정 시각(HH:MM) — 출발 시각(departed_at) + 도착 예정 시간(분)을 호치민 현지시간으로 계산.

    - departed_at 이 비었거나 해석할 수 없으면 now(기본 현재 호치민 시각) 기준
    - 자정을 넘어가면 다음날 시각으로 자연스럽게 넘어간다 (예: 23:50 + 30분 → 00:20)
    - 도착 예정 시간이 없거나 잘못됐으면 빈 문자열
    """
    try:
        minutes = clean_eta_minutes(eta_minutes)
    except OrderError:
        minutes = None
    if minutes is None:
        return ""
    base = _parse_iso_dt(departed_at)
    if base is None:
        base = now or datetime.now(VN_TZ)
        if base.tzinfo is None:
            base = base.replace(tzinfo=VN_TZ)
        base = base.astimezone(VN_TZ)
    return (base + timedelta(minutes=minutes)).strftime("%H:%M")


def order_eta_arrival_hhmm(order: Any) -> str:
    """주문 dict 의 배달 도착 예정 시각(HH:MM) — 출발 시각(departed_at)이 기록된 주문만 계산한다."""
    if not isinstance(order, dict):
        return ""
    departed_at = order.get("departed_at")
    if _parse_iso_dt(departed_at) is None:
        return ""
    try:
        minutes = clean_eta_minutes(order.get("eta_minutes"))
    except OrderError:
        return ""
    if minutes is None:
        return ""
    return eta_arrival_hhmm(minutes, departed_at)


def delivering_chat_notice(
    eta_minutes: Any = None,
    driver_plate: Any = None,
    departed_at: Any = "",
    now: datetime | None = None,
) -> str:
    """'배달 출발' 전환 안내 — 도착 예정 시간(분)·기사 오토바이 번호가 있으면 각 줄을 넣고, 없으면 뺀다.

    도착 예정 시간이 있으면 출발 시각(departed_at, 없으면 현재 시각) 기준 호치민 현지시간 HH:MM 을
    '도착 예정 시간: 약 {eta_minutes}분 ({eta_hhmm} 도착 예정)' 형식으로 함께 붙인다.
    """
    try:
        minutes = clean_eta_minutes(eta_minutes)
    except OrderError:
        minutes = None
    if minutes is not None:
        hhmm = eta_arrival_hhmm(minutes, departed_at, now)
        text = DELIVERING_CHAT_NOTICE_WITH_ETA_TEMPLATE.format(eta_minutes=minutes, eta_hhmm=hhmm)
    else:
        text = DELIVERING_CHAT_NOTICE_WITHOUT_ETA
    try:
        plate = clean_driver_plate(driver_plate)
    except OrderError:
        plate = ""
    if plate:
        lines = text.split("\n")
        lines.insert(len(lines) - 1, DELIVERING_CHAT_NOTICE_DRIVER_PLATE_TEMPLATE.format(driver_plate=plate))
        text = "\n".join(lines)
    return text


def add_items_bank_account_notice(payment_method: Any) -> str:
    """➕ 약 추가 완료 안내에 함께 붙이는 입금 계좌 안내.

    💳 계좌이체(bank_transfer) 주문일 때만 베트남 계좌·한국 계좌(shop_policy.PAYMENT_ACCOUNTS 원문)와
    "입금 후 캡쳐본 보내주세요" 안내를 돌려준다. 현금결제 등 다른 결제 방식은 빈 문자열.
    """
    method = str(payment_method or "").strip()
    if method != "bank_transfer":
        return ""
    import shop_policy  # 순환 import 방지를 위해 함수 안에서 불러온다

    accounts = shop_policy.PAYMENT_ACCOUNTS
    vn = accounts["vietnam"]
    kr = accounts["korea"]
    lines = [
        "💳 계좌이체 주문이므로 변경된 금액을 아래 계좌로 입금해 주세요.",
        f"  · ({vn['label']}) {vn['bank']} {vn['account_number']} {vn['account_holder']}",
        f"  · ({kr['label']}) {kr['bank']} {kr['account_number']} {kr['account_holder']} ({kr['note']})",
        "입금 후 캡쳐본 보내주세요.",
    ]
    return "\n".join(lines)


# 💵 만나서 현금결제 주문이 약 추가되었을 때 — 총금액 안내와 함께 붙이는 문구
ADD_ITEMS_CASH_NOTICE = (
    "💵 만나서 현금결제 주문이므로 약 추가 후 변경된 총 금액을 확인해 주세요.\n"
    "배달기사한테 주시면 됩니다."
)


def add_items_payment_notice(payment_method: Any) -> str:
    """➕ 약 추가 완료 안내에 함께 붙이는 결제수단별 안내.

    - bank_transfer: 베트남 계좌·한국 계좌 + 입금 후 캡쳐본 보내주세요
    - cash: 배달기사한테 주시면 됩니다 (계좌 안내 없음)
    - 그 외: 빈 문자열
    """
    method = str(payment_method or "").strip()
    if method == "bank_transfer":
        return add_items_bank_account_notice(method)
    if method == "cash":
        return ADD_ITEMS_CASH_NOTICE
    return ""


def add_items_chat_message(
    order_id: Any,
    breakdown: dict[str, Any],
    payment_notice: str = "",
    *,
    is_pickup: bool = False,
) -> str:
    """➕ 약 추가 완료 말풍선 문구 — /chat 화면 말풍선과 채팅 세션 저장에 같은 문구를 쓴다."""
    def _fmt(amount: Any) -> str:
        return f"{int(amount or 0):,}동"

    fee = int(breakdown.get("delivery_fee") or 0)
    if fee > 0:
        fee_text = _fmt(fee)
    elif is_pickup:
        fee_text = "0동 (포장·방문예약)"
    else:
        fee_text = "0동 (무료 적용!)"
    lines = [
        f"➕ 약 추가가 접수되었습니다 · 주문번호 {str(order_id or '').strip()}",
        f"기존 약값 {_fmt(breakdown.get('previous_subtotal'))} + 추가 약값 {_fmt(breakdown.get('added_subtotal'))} = 합산 약값 {_fmt(breakdown.get('combined_subtotal'))}",
        f"배달비 {fee_text}",
        f"총 금액 {_fmt(breakdown.get('total'))}",
    ]
    if fee == 0 and not is_pickup:
        lines.append("🎉 배달비 무료 적용 — 약값만 결제하세요!")
    if payment_notice:
        lines.append(payment_notice)
    return "\n".join(lines)

# 배달 주문 수령 방법(handoff_type) — 직접 받을게요 / 문 앞(방·호실)에 맡겨주세요.
# 맡겨주세요는 계좌이체 주문에서만 선택할 수 있고 방·호실 입력이 필수다.
HANDOFF_TYPE_DIRECT = "direct"
HANDOFF_TYPE_LEAVE = "leave_at_door"
HANDOFF_TYPE_LABELS: dict[str, str] = {
    "direct": "직접 받을게요",
    "leave_at_door": "맡겨주세요",
}
HANDOFF_TYPE_ALIASES = {
    "direct": "direct",
    "self": "direct",
    "수령": "direct",
    "직접": "direct",
    "직접 받을게요": "direct",
    "직접받을게요": "direct",
    "leave_at_door": "leave_at_door",
    "leave-at-door": "leave_at_door",
    "leave": "leave_at_door",
    "door": "leave_at_door",
    "맡겨주세요": "leave_at_door",
    "맡기기": "leave_at_door",
    "문앞": "leave_at_door",
    "문 앞": "leave_at_door",
}
MAX_ROOM_NUMBER = 100
# 🏢 건물명 또는 동/호수 — 배달 주문이면 누구나 필수로 적어야 하는 상세 주소(2026-12-23 연욱님 요청).
# 기존 주문·포장·방문예약 주문은 빈 문자열이다.
MAX_ADDRESS_DETAIL = 120
ADDRESS_DETAIL_REQUIRED_MESSAGE = "건물명 또는 동/호수를 입력해 주세요."
HANDOFF_NOTE_PREFIX = "[수령:"
ROOM_NUMBER_REQUIRED_MESSAGE = "맡겨주세요를 선택하시면 방·호실을 꼭 입력해 주세요. (예: 101동 1204호 / I동 502호)"
HANDOFF_PAYMENT_REQUIRED_MESSAGE = "맡겨주세요는 계좌이체 주문에서만 선택할 수 있습니다."
# 🏦 계좌이체 입금 계좌 선택(선택 사항 · /chat 화면에서 필수 선택) — ""(구 주문·미선택), "vn"(베트남계좌 신한), "kr"(한국계좌 국민)
BANK_ACCOUNT_TYPE_VN = "vn"
BANK_ACCOUNT_TYPE_KR = "kr"
BANK_ACCOUNT_TYPE_LABELS: dict[str, str] = {
    BANK_ACCOUNT_TYPE_VN: "베트남계좌(신한)",
    BANK_ACCOUNT_TYPE_KR: "한국계좌(국민)",
}
INVALID_BANK_ACCOUNT_TYPE_MESSAGE = "입금 계좌 선택 값이 올바르지 않습니다. (vn: 베트남계좌 / kr: 한국계좌)"
PAYMENT_ALIASES = {
    "bank_transfer": "bank_transfer",
    "bank-transfer": "bank_transfer",
    "banktransfer": "bank_transfer",
    "transfer": "bank_transfer",
    "계좌이체": "bank_transfer",
    "계좌 이체": "bank_transfer",
    "cash": "cash",
    "현금": "cash",
    "현금결제": "cash",
    "현금 결제": "cash",
    "만나서 현금결제": "cash",
    "만나서현금결제": "cash",
    "pay_on_delivery": "pay_on_delivery",
    "pay-on-delivery": "pay_on_delivery",
    "cod": "pay_on_delivery",
    "배달 시 결제": "pay_on_delivery",
    "배달시결제": "pay_on_delivery",
    "배달 시 현금결제": "pay_on_delivery",
}

MAX_ITEMS = 30
MAX_QTY = 99
MAX_OPTION_GROUPS = 12
MAX_OPTIONS_PER_GROUP = 40
MAX_OPTION_EXTRA_VND = 50_000_000
MAX_OPTIONS_TEXT = 500
MAX_TOTAL_VND = 100_000_000  # 사장님이 수정할 수 있는 총 결제 금액 상한
MAX_AMOUNT_REASON = 200
# 🛵 배달 출발 시 사장님이 입력하는 도착 예정 시간(분) 범위
MAX_ETA_MINUTES = 600
INVALID_ETA_MINUTES_MESSAGE = "도착 예정 시간은 1~600분 사이의 정수로 입력해 주세요."
# 📅 임시 휴무일(shop_holidays 테이블) — 날짜(YYYY-MM-DD, 베트남 현지시간 기준) + 사유
MAX_SHOP_HOLIDAY_REASON = 60
SHOP_HOLIDAY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INVALID_SHOP_HOLIDAY_DATE_MESSAGE = "임시 휴무일 날짜는 YYYY-MM-DD 형식으로 입력해 주세요. (예: 2027-01-01)"
INVALID_SHOP_HOLIDAY_REASON_MESSAGE = f"임시 휴무일 사유는 {MAX_SHOP_HOLIDAY_REASON}자까지 입력할 수 있습니다."
# 🛵 기사 오토바이 번호 3칸 — settings 테이블(driver_plates, JSON 배열)에 저장.
# 저장된 적이 없으면 1번 칸에 연욱님이 알려 준 번호(65HA-06273)를 기본값으로 쓴다.
MAX_DRIVER_PLATES = 3
MAX_DRIVER_PLATE_LEN = 30
DEFAULT_DRIVER_PLATES: tuple[str, ...] = ("65HA-06273", "", "")
DRIVER_PLATES_SETTING_KEY = "driver_plates"
DRIVER_PLATES_UPDATED_KEY = "driver_plates_updated_at"
INVALID_DRIVER_PLATE_MESSAGE = f"기사 오토바이 번호는 {MAX_DRIVER_PLATE_LEN}자 이하의 문자로 입력해 주세요."
INVALID_DRIVER_PLATES_MESSAGE = "기사 오토바이 번호는 목록(plates)으로 보내 주세요."
# ➕ 약 추가 — 주문 시각(created_at) 기준 10분 이내 + 접수 대기/준비 중 상태에서만 가능
ADD_ITEMS_WINDOW_SECONDS = 10 * 60
# 🕒 '추가 약 구매' 버튼을 누른 순간 주는 유예(5분) — 고르는 동안에는 10분이 다 돼도 계속 주문할 수 있다
ADD_ITEMS_GRACE_SECONDS = 5 * 60
ADD_ITEMS_EXPIRED_MESSAGE = "주문 후 10분이 지나 약 추가가 마감되었습니다."
# ✕ 추가 약 구매를 하지 않고 메뉴/장바구니에서 나왔거나 구매를 마쳤을 때 — add_items_closed=1 로 종료
ADD_ITEMS_CLOSED_MESSAGE = "추가 약 구매가 종료되었어요."
# 접수 대기(pending)·준비 중(preparing)만 허용 — 배달 출발·포장 완료·완료·취소는 10분이 남아 있어도 즉시 차단
ADD_ITEMS_ALLOWED_STATUSES = ("pending", "preparing")
ADD_ITEMS_BLOCKED_STATUSES = ("delivering", "ready_for_pickup", "completed", "cancelled")
# 상태별 '추가 약 구매 마감' 안내
ADD_ITEMS_BLOCKED_MESSAGES = {
    "delivering": "배달이 출발해 추가 약 구매가 마감되었어요.",
    "ready_for_pickup": "포장이 완료되어 추가 약 구매가 마감되었어요.",
    "completed": "배달이 완료되어 추가 약 구매가 마감되었어요.",
    "cancelled": "취소된 주문에는 추가 약 구매를 할 수 없어요.",
}
MAX_ADDED_NOTE = 300
MAX_PHOTO_BYTES = 2 * 1024 * 1024  # 주문서 첨부 사진(리사이즈 후) 최대 2MB
# 📷 기사 도착 위치 사진 — 최대 2장까지 보관한다(두 번째 사진이 첫 번째를 덮어쓰지 않는다)
MAX_DRIVER_ARRIVAL_PHOTOS = 2
DRIVER_ARRIVAL_PHOTOS_LIMIT_MESSAGE = "도착 위치 사진은 최대 2장까지 등록할 수 있습니다. · Chỉ được đăng tối đa 2 ảnh."
DRIVER_ARRIVAL_PHOTO_LOCKED_MESSAGE = "배달기사 도착 후에는 사진을 삭제할 수 없습니다. · Không thể xóa ảnh sau khi báo đã đến nơi."
ALLOWED_PHOTO_MEDIA_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
_PHOTO_DATA_URL_RE = re.compile(r"^data:(image/(?:jpeg|png|webp|gif));base64,(.*)$", re.IGNORECASE | re.DOTALL)
# 주문 ↔ 손님 채팅 세션 연결 (/chat 브라우저 session_id 와 같은 형식 — 영문·숫자·-·_, 8~80자)
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
# 그랩 등 외부 배달 추적 링크 — http:// 또는 https:// URL 만 허용 (최대 500자)
MAX_TRACKING_URL = 500
_TRACKING_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
# 그랩 공유 문구 전체를 붙여넣었을 때 그 안에서 첫 http(s) 주소를 찾는다 (예: 'Track the journey https://...')
_TRACKING_URL_SEARCH_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_TRACKING_URL_TRAILING_PUNCT = ".,;:!?…"
_TRACKING_URL_CLOSING_PAIRS = {")": "(", "]": "[", "}": "{"}
# 🛵 그랩 추적 링크 공유 채팅 안내 — 링크가 새로 저장·변경됐을 때 손님 채팅 세션에 1회 기록
TRACKING_URL_CHAT_MESSAGE_PREFIX = "🛵 실시간 배달 위치 추적 링크가 공유되었어요!"
TRACKING_URL_CHAT_MESSAGE_TEMPLATE = TRACKING_URL_CHAT_MESSAGE_PREFIX + "\n{tracking_url}"

# 🛵 배달기사 도착·위치 사진·완료 + 손님 알림 문구
DRIVER_ARRIVED_EVENT_LABEL = "🛵 배달기사 도착"
DRIVER_ARRIVED_PHOTO_EVENT_LABEL = "📷 도착 위치 사진"
DRIVER_ARRIVED_CHAT_MESSAGE = "배달기사가 도착했습니다."
COMPLETION_THANKS_CHAT_MESSAGE = "우리약국을 이용해주셔서 감사합니다"
# 🕒 연욱님 요청(2026-12-23): '배달기사가 도착했습니다.' 말풍선 옆에 도착 시각 표시 — '배달기사가 도착했습니다. (도착 HH:MM)'
DRIVER_ARRIVED_CHAT_MESSAGE_TEMPLATE = "배달기사가 도착했습니다. (도착 {hhmm})"
# 🔁 오도착('주문 장소가 아니에요') 뒤 재도착(2회차 이상) — 같은 분에 다시 도착해도 새 말풍선으로 구분되도록 표시
DRIVER_ARRIVED_CHAT_MESSAGE_REDO_SUFFIX = " · 재도착"
# 📦 맡겨주세요(leave_at_door) 도착 안내 — 도착 확인 팝업·2버튼 없이 이 안내멘트만 채팅으로 보낸다
LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE = "맡겼습니다 빠른 픽업 부탁드립니다"


def is_leave_at_door_handoff(value: Any) -> bool:
    """📦 수령 방법이 맡겨주세요(leave_at_door)인지 — 주문 dict 나 handoff_type 문자열 모두 받는다."""
    if isinstance(value, dict):
        value = value.get("handoff_type")
    return str(value or "").strip() == HANDOFF_TYPE_LEAVE


def driver_arrived_chat_message(
    arrived_at: Any = "",
    now: datetime | None = None,
    handoff_type: Any = "",
    arrival_round: Any = None,
) -> str:
    """🛵 기사 도착 채팅 안내 문구 — '배달기사가 도착했습니다. (도착 HH:MM)'.

    도착 시각(driver_arrived_at)을 호치민 현지시간(UTC+7) HH:MM 으로 붙인다.
    driver_arrived_at 이 비었거나 해석할 수 없으면 now(기본 현재 호치민 시각)을 쓴다.
    📦 맡겨주세요(leave_at_door) 주문은 도착 확인 팝업 없이 '맡겼습니다 빠른 픽업 부탁드립니다' 안내만 보낸다.
    🔁 arrival_round 가 2 이상(오도착 뒤 재도착)이면 끝에 ' · 재도착'을 붙여 새 도착 말풍선으로 구분한다.
    """
    if is_leave_at_door_handoff(handoff_type):
        return LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE
    dt = _parse_iso_dt(arrived_at)
    if dt is None:
        base = now or datetime.now(VN_TZ)
        if base.tzinfo is None:
            base = base.replace(tzinfo=VN_TZ)
        dt = base.astimezone(VN_TZ)
    text = DRIVER_ARRIVED_CHAT_MESSAGE_TEMPLATE.format(hhmm=dt.strftime("%H:%M"))
    try:
        round_no = int(arrival_round or 1)
    except (TypeError, ValueError):
        round_no = 1
    if round_no >= 2:
        text += DRIVER_ARRIVED_CHAT_MESSAGE_REDO_SUFFIX
    return text


def is_driver_arrived_chat_message(text: Any) -> bool:
    """'배달기사가 도착했습니다.' 도착 안내인지 — 새 형식 '(도착 HH:MM)' 과 예전 형식 모두."""
    return str(text or "").strip().startswith(DRIVER_ARRIVED_CHAT_MESSAGE)


def is_arrival_notice_chat_message(text: Any) -> bool:
    """🛵 손님 채팅의 기사 도착 안내인지 — 직접 수령('배달기사가 도착했습니다…') 또는 맡겨주세요('맡겼습니다 빠른 픽업 부탁드립니다')."""
    return is_driver_arrived_chat_message(text) or str(text or "").strip() == LEAVE_AT_DOOR_ARRIVED_CHAT_MESSAGE


# 📍 손님 도착 위치 확인 2버튼 — '주문장소가 맞습니다'(confirmed) / '주문 장소가 아니에요'(wrong)
ARRIVAL_LOCATION_CONFIRMED = "confirmed"
ARRIVAL_LOCATION_WRONG = "wrong"
ARRIVAL_LOCATION_STATUSES = (ARRIVAL_LOCATION_CONFIRMED, ARRIVAL_LOCATION_WRONG)
ARRIVAL_LOCATION_CONFIRMED_CHAT_MESSAGE = "✅ 주문 장소가 맞습니다. (기사님께 사진 장소에서 기다려 달라고 안내했습니다.)"
ARRIVAL_LOCATION_WRONG_CHAT_MESSAGE = "잠시만요 기사한테 확인해보겠습니다. (기사님께 주소를 다시 확인해 달라고 안내했습니다.)"
ARRIVAL_LOCATION_WRONG_EVENT_LABEL = "⚠️ 주문 장소가 아니에요 (손님 응답)"
# 🗑 오도착('주문 장소가 아니에요') 시 틀린 위치의 도착 사진을 자동 삭제 — 이력에 남기는 라벨
ARRIVAL_LOCATION_WRONG_PHOTO_DELETED_EVENT_LABEL = "🗑 오도착 도착 사진 자동 삭제 (주문 장소가 아니에요)"
# 🔁 오도착 후 기사님이 새 위치에서 다시 '배달기사 도착했습니다'를 누른 재도착 이력 메모
DRIVER_REARRIVED_EVENT_NOTE = "재도착"


def normalize_arrival_location_choice(value: Any) -> str:
    """📍 도착 위치 확인 선택값 — 빈 값(기존 호출 포함)은 'confirmed', 그 외 잘못된 값은 400."""
    raw = str(value or "").strip().lower()
    if not raw:
        return ARRIVAL_LOCATION_CONFIRMED
    if raw in ARRIVAL_LOCATION_STATUSES:
        return raw
    raise OrderError("도착 위치 확인 선택값이 올바르지 않습니다.", code="invalid_choice", status_code=400)


def arrival_location_chat_message(choice: Any) -> str:
    """📍 손님 선택에 따라 손님 채팅 세션에 남기는 안내 말풍선 문구."""
    if str(choice or "").strip().lower() == ARRIVAL_LOCATION_WRONG:
        return ARRIVAL_LOCATION_WRONG_CHAT_MESSAGE
    return ARRIVAL_LOCATION_CONFIRMED_CHAT_MESSAGE


# 👋 기사 도착 후 손님 응답(확인) · 5분 미응답 경고
CUSTOMER_ARRIVAL_ACK_EVENT_LABEL = "✅ 도착 확인"
ARRIVAL_UNANSWERED_SECONDS = 300  # 기사 도착 후 5분 동안 손님 확인·메시지가 없으면 빨간 경고
# 🔔 기사 도착 후 무응답 자동 에스컬레이션 — 5분(알림음+안내+푸시) → 7분(알림음+안내+푸시) → 10분(취소 예고 안내+자동 취소)
ARRIVAL_NOTICE_5M_SECONDS = ARRIVAL_UNANSWERED_SECONDS  # 300초
ARRIVAL_PING_7M_SECONDS = 420  # 도착 후 총 7분 (추가 2분 뒤) — 알림음+안내+푸시
ARRIVAL_NOTICE_10M_SECONDS = 600  # 도착 후 총 10분 무응답 — 취소 예고 안내 + /admin 빨간 배지
ARRIVAL_UNANSWERED_10M_SECONDS = ARRIVAL_NOTICE_10M_SECONDS
ARRIVAL_5M_CHAT_MESSAGE = "🔔 배달기사 도착 후 5분이 지났습니다. 10분 이상 지연 시 배달주문 취소됩니다."
ARRIVAL_7M_CHAT_MESSAGE = "🔔 배달기사 도착 후 7분이 지났습니다. 10분째 무응답 시 배달주문이 취소됩니다."
ARRIVAL_10M_CHAT_MESSAGE = "🚨 10분째 무응답으로 인해 배달 주문 취소하겠습니다. 재주문 시 배달료 추가 청구됩니다."
ARRIVAL_5M_NOTICE_EVENT_LABEL = "🔔 도착 후 5분 무응답 자동 안내"
ARRIVAL_7M_PING_EVENT_LABEL = "🔔 도착 후 7분 무응답 자동 안내"
ARRIVAL_10M_NOTICE_EVENT_LABEL = "🚨 도착 후 10분 무응답 취소 예고 안내"
ARRIVAL_AUTO_CANCEL_EVENT_LABEL = "자동 취소 (10분 무응답)"
ARRIVAL_AUTO_CANCEL_REASON = "무응답"

# 🔄 10분 무응답 자동 취소 후 [재주문] — 이전 배달료의 2배(예: 80,000동 → 160,000동)
AUTO_CANCEL_REORDER_FEE_MULTIPLIER = 2
# 👋 10분 무응답 자동 취소 후 [다음에 주문할게요] — '개인사정으로 인한 주문취소' 자동 주문 차단
AUTO_CANCEL_DECLINE_BLOCK_MESSAGE = "개인사정으로 인한 주문취소시 더이상 우리약국에서 주문할수 없습니다"
AUTO_CANCEL_DECLINE_BLOCK_REASON = "개인사정으로 인한 주문취소 (10분 무응답 자동취소)"
# 🚫 사장님이 /admin 에서 '주문 차단'할 때 그 손님의 진행 중 주문을 자동 취소하며 남기는 취소 사유.
#    이 사유로 취소된 주문은 '주문 취소건' 탭·건수에 올리지 않고(주문 차단 리스트·주문 내역 검색에만 보관)
#    사장님 주문판에서 즉시 사라지게 한다.
BLOCK_CANCEL_REASON = "주문 차단"
BLOCK_CANCELLABLE_STATUSES = ("pending", "preparing", "delivering", "ready_for_pickup")


def is_block_cancelled_order(order: Any) -> bool:
    """주문 차단으로 자동 종료(취소)된 주문인지 — 주문 취소건 탭·건수에서 제외한다 (검색에는 보관)."""
    if not isinstance(order, dict):
        return False
    return (
        str(order.get("status") or "") == "cancelled"
        and str(order.get("cancel_reason") or "").strip() == BLOCK_CANCEL_REASON
    )


def auto_cancel_reorder_chat_message(
    previous_delivery_fee_vnd: Any, multiplier: int = AUTO_CANCEL_REORDER_FEE_MULTIPLIER
) -> str:
    """🔄 자동 취소된 주문의 [재주문] 안내 문구 — 이전 배달료의 2배(예: 80,000동 → 160,000동)를 명시한다."""
    try:
        base = max(0, int(previous_delivery_fee_vnd or 0))
    except (TypeError, ValueError):
        base = 0
    try:
        mult = max(1, int(multiplier or AUTO_CANCEL_REORDER_FEE_MULTIPLIER))
    except (TypeError, ValueError):
        mult = AUTO_CANCEL_REORDER_FEE_MULTIPLIER
    if base > 0:
        doubled = base * mult
        return (
            f"🔄 재주문 안내 — 지난 주문의 배달료 {base:,}동의 {mult}배인 {doubled:,}동으로 재주문됩니다. "
            "아래 [📋 전체메뉴보기]에서 다시 주문해 주세요."
        )
    return "🔄 재주문 안내 — 지난 주문은 배달료가 무료였어요. 아래 [📋 전체메뉴보기]에서 다시 주문해 주세요."

# 🔔 사장님 주문판 '도착 알림' — 누르면 손님 /chat 카드에서 알림음·진동이 울린다.
MANUAL_ARRIVAL_PING_EVENT_LABEL = "🔔 도착 알림 발송"

# 진행 중인 주문 상태 — 화면 꺼짐 방지·닫기 경고·내 주문 찾기에서 '진행 중'으로 본다.
ACTIVE_ORDER_STATUSES = ("pending", "preparing", "delivering", "ready_for_pickup")
# 내 주문 찾기 — 진행 중 주문이 없을 때 최근 완료 주문을 찾아 주는 시간(24시간)
LOOKUP_RECENT_COMPLETED_HOURS = 24

# 🚫 주문 취소 사유 (사장님 주문판 [주문 취소] — 무응답 / 재고소진)
CANCEL_REASONS = ("무응답", "재고소진")
MAX_CANCEL_REASON = 20
INVALID_CANCEL_REASON_MESSAGE = "주문 취소 사유는 '무응답' 또는 '재고소진' 중 하나를 선택해 주세요."

# 🚫 주문 차단 손님 (이름·전화번호·차단 이유만 별도 보관 — 주소 등 다른 개인정보는 저장하지 않는다)
BLOCKED_CUSTOMER_MESSAGE = "주문이 제한된 연락처입니다. 약국에 직접 문의해 주세요."
MAX_BLOCKED_NAME = 60
MAX_BLOCKED_REASON = 300


def normalize_phone_key(value: Any) -> str:
    """전화번호 비교 키 — 숫자만 남기고 베트남 +84/84/0084·한국 +82/0082 시작은 0 으로 맞춘다.

    예: '+84 366 551 106' → '0366551106', '090 123 4567' → '0901234567',
    '+82 10-5154-2208' → '01051542208'. 숫자가 없으면 빈 문자열.
    """
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return ""
    if digits.startswith("0084"):
        digits = "0" + digits[4:]
    elif digits.startswith("84") and len(digits) >= 10:
        digits = "0" + digits[2:]
    elif digits.startswith("0082"):
        digits = "0" + digits[4:]
    elif digits.startswith("82") and len(digits) >= 11:
        # 한국 휴대폰(+82 10-xxxx-xxxx → 8210xxxxxxxx)만 010… 으로 맞춘다.
        rest = digits[2:]
        if rest.startswith("10"):
            digits = "0" + rest
    return digits


def normalize_name(value: Any) -> str:
    """이름 비교 키 — 앞뒤 공백 제거 + 연속 공백 1칸 축소 + 소문자(casefold).

    예: '  Kim  MinSu ' → 'kim minsu', '홍  길동' → '홍 길동'. 비어 있으면 ''.
    """
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def customer_identity_key(name: Any, phone: Any) -> tuple[str, str]:
    """🔁 재주문 손님 매칭 키 — (정규화 이름, 정규화 전화번호).

    이름·전화번호 둘 다 있어야 매칭한다. 하나라도 비어 있으면 ('', '') → 매칭 안 한다.
    """
    name_key = normalize_name(name)
    phone_key = normalize_phone_key(phone)
    if not name_key or not phone_key:
        return ("", "")
    return (name_key, phone_key)


def arrival_answer_state(
    driver_arrived_at: Any,
    customer_arrival_ack_at: Any,
    status: Any,
    *,
    now: datetime | None = None,
    handoff_type: Any = None,
) -> tuple[int | None, bool]:
    """기사 도착 후 경과 초(arrival_elapsed_seconds)와 '5분 미응답'(arrival_unanswered_5m) 여부.

    - 기사 도착 기록이 없으면 (None, False)
    - 완료·취소된 주문은 경과 초만 계산하고 미응답은 False
    - 손님 확인(customer_arrival_ack_at)이 기록돼 있으면 미응답 False
    - 도착 후 ARRIVAL_UNANSWERED_SECONDS(300초) 이상이고 확인이 없으면 True
    - 📦 맡겨주세요(leave_at_door) 주문은 물건을 문 앞에 두고 가므로 손님 확인이 필요 없다 — 미응답 False
    """
    arrived = _parse_iso_dt(driver_arrived_at)
    if arrived is None:
        return None, False
    current = now or datetime.now(VN_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=VN_TZ)
    elapsed = max(0, int((current.astimezone(VN_TZ) - arrived).total_seconds()))
    unanswered = (
        not is_leave_at_door_handoff(handoff_type)
        and not str(customer_arrival_ack_at or "").strip()
        and str(status or "") not in ("completed", "cancelled")
        and elapsed >= ARRIVAL_UNANSWERED_SECONDS
    )
    return elapsed, unanswered


def clean_cancel_reason(raw: Any) -> str:
    """주문 취소 사유 검증 — 비어 있으면 '', '무응답'/'재고소진' 만 허용."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OrderError(INVALID_CANCEL_REASON_MESSAGE, code="invalid_cancel_reason", status_code=400)
    text = raw.strip()
    if not text:
        return ""
    if text == BLOCK_CANCEL_REASON:
        return text   # 🚫 주문 차단 자동 종료 전용 내부 사유 (손님 화면·주문 취소건 탭에는 올리지 않는다)
    if len(text) > MAX_CANCEL_REASON or text not in CANCEL_REASONS:
        raise OrderError(INVALID_CANCEL_REASON_MESSAGE, code="invalid_cancel_reason", status_code=400)
    return text


def clean_eta_minutes(raw: Any) -> int | None:
    """🛵 배달 도착 예정 시간(분) 검증 — 비어 있으면 None, 1~MAX_ETA_MINUTES 정수만 허용."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise OrderError(INVALID_ETA_MINUTES_MESSAGE, code="invalid_eta_minutes", status_code=400)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = int(text)
        except ValueError:
            raise OrderError(INVALID_ETA_MINUTES_MESSAGE, code="invalid_eta_minutes", status_code=400) from None
    elif isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise OrderError(INVALID_ETA_MINUTES_MESSAGE, code="invalid_eta_minutes", status_code=400)
        value = int(raw)
    else:
        raise OrderError(INVALID_ETA_MINUTES_MESSAGE, code="invalid_eta_minutes", status_code=400)
    if value < 1 or value > MAX_ETA_MINUTES:
        raise OrderError(INVALID_ETA_MINUTES_MESSAGE, code="invalid_eta_minutes", status_code=400)
    return value


def clean_driver_plate(raw: Any) -> str:
    """🛵 기사 오토바이 번호 1칸 정리 — None/빈 값은 '', 앞뒤·연속 공백 정리, 30자 초과는 400."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OrderError(INVALID_DRIVER_PLATE_MESSAGE, code="invalid_driver_plate", status_code=400)
    text = re.sub(r"\s+", " ", raw.replace("\r", " ").replace("\n", " ")).strip()
    if len(text) > MAX_DRIVER_PLATE_LEN:
        raise OrderError(INVALID_DRIVER_PLATE_MESSAGE, code="invalid_driver_plate", status_code=400)
    return text


def clean_driver_plates(raw: Any) -> list[str]:
    """🛵 기사 오토바이 번호 3칸 정리 — 빈 칸·중복 제거 후 앞에서 최대 3개, 남는 칸은 '' 로 채운다."""
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise OrderError(INVALID_DRIVER_PLATES_MESSAGE, code="invalid_plates", status_code=400)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        plate = clean_driver_plate(item)
        if not plate or plate in seen:
            continue
        seen.add(plate)
        out.append(plate)
        if len(out) >= MAX_DRIVER_PLATES:
            break
    while len(out) < MAX_DRIVER_PLATES:
        out.append("")
    return out


def _parse_driver_plates(raw: Any) -> list[str]:
    """settings 테이블에 JSON 으로 저장된 기사 오토바이 번호 3칸을 읽는다 — 없거나 깨졌으면 기본값."""
    try:
        parsed = json.loads(str(raw or ""))
    except (TypeError, ValueError):
        return list(DEFAULT_DRIVER_PLATES)
    if not isinstance(parsed, list):
        return list(DEFAULT_DRIVER_PLATES)
    out: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, str):
            continue
        text = re.sub(r"\s+", " ", item).strip()[:MAX_DRIVER_PLATE_LEN]
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= MAX_DRIVER_PLATES:
            break
    while len(out) < MAX_DRIVER_PLATES:
        out.append("")
    return out


def clean_shop_holiday_date(value: Any) -> str:
    """📅 임시 휴무일 날짜를 'YYYY-MM-DD' 로 검증한다 (형식·달력 날짜 모두)."""
    if not isinstance(value, str):
        raise OrderError(INVALID_SHOP_HOLIDAY_DATE_MESSAGE, code="invalid_holiday_date", status_code=400)
    raw = value.strip()
    if not SHOP_HOLIDAY_DATE_RE.fullmatch(raw):
        raise OrderError(INVALID_SHOP_HOLIDAY_DATE_MESSAGE, code="invalid_holiday_date", status_code=400)
    try:
        datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        raise OrderError(INVALID_SHOP_HOLIDAY_DATE_MESSAGE, code="invalid_holiday_date", status_code=400) from None
    return raw


def clean_shop_holiday_reason(value: Any) -> str:
    """📅 임시 휴무일 사유를 정리한다 (선택 입력·최대 60자)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise OrderError(INVALID_SHOP_HOLIDAY_REASON_MESSAGE, code="invalid_holiday_reason", status_code=400)
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) > MAX_SHOP_HOLIDAY_REASON:
        raise OrderError(INVALID_SHOP_HOLIDAY_REASON_MESSAGE, code="invalid_holiday_reason", status_code=400)
    return text


class OrderError(ValueError):
    """주문 입력/상태 오류."""

    def __init__(self, message: str, code: str = "invalid", status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


def now_vn(now: datetime | None = None) -> str:
    """호치민 시간(UTC+7) ISO 문자열."""
    dt = now or datetime.now(VN_TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    return dt.astimezone(VN_TZ).isoformat(timespec="seconds")


def _parse_iso_dt(value: Any) -> datetime | None:
    """ISO 시각 문자열을 호치민 시간대 datetime 으로 바꾼다 (파싱 실패 시 None)."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    return dt.astimezone(VN_TZ)


def add_items_deadline(created_at: Any, grace_until: Any = "") -> datetime | None:
    """추가 약 구매 마감 시각 = max(주문 시각 + 10분, add_items_grace_until).

    add_items_grace_until 은 손님이 '추가 약 구매' 버튼을 누른 순간의 5분 유예 마감 시각이다.
    비어 있거나 주문 시각 + 10분보다 이르면 기존과 똑같이 주문 시각 + 10분이 마감이다.
    """
    created = _parse_iso_dt(created_at)
    if created is None:
        return None
    deadline = created + timedelta(seconds=ADD_ITEMS_WINDOW_SECONDS)
    grace = _parse_iso_dt(grace_until)
    if grace is not None and grace > deadline:
        deadline = grace
    return deadline


def add_items_window_remaining_seconds(
    created_at: Any, now: datetime | None = None, grace_until: Any = ""
) -> int | None:
    """주문 시각 기준 약 추가 가능 긴로 남은 시간(초). created_at 을 해석할 수 없으면 None.

    grace_until(추가 약 구매 버튼을 누른 순간 연장된 마감 시각)이 있으면 그 시각까지를 마감으로 본다.
    """
    deadline = add_items_deadline(created_at, grace_until)
    if deadline is None:
        return None
    current = now or datetime.now(VN_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=VN_TZ)
    return max(0, int((deadline - current.astimezone(VN_TZ)).total_seconds()))


def _default_db_path() -> str:
    env = (os.getenv("ORDERS_DB_PATH") or "").strip()
    if env:
        return env
    return str(Path(__file__).resolve().parent / "orders.db")


def status_label(status: str, order_type: str = ORDER_TYPE_DELIVERY) -> str:
    flow = PICKUP_STATUS_FLOW if order_type == ORDER_TYPE_PICKUP else STATUS_FLOW
    return (flow.get(status) or STATUS_FLOW.get(status) or {}).get("label", status)


def add_items_blocked_message(status: str, order_type: str = ORDER_TYPE_DELIVERY) -> str:
    """➕ 약 추가가 안 되는 주문 상태를 손님에게 알려 주는 한국어 안내."""
    status = str(status or "").strip()
    if status == "completed" and order_type == ORDER_TYPE_PICKUP:
        return "수령이 완료되어 추가 약 구매가 마감되었어요."
    if status in ADD_ITEMS_BLOCKED_MESSAGES:
        return ADD_ITEMS_BLOCKED_MESSAGES[status]
    return f"'{status_label(status, order_type)}' 상태에서는 추가 약 구매를 할 수 없어요."


def allowed_next_statuses(current: str, order_type: str = ORDER_TYPE_DELIVERY) -> list[str]:
    flow = PICKUP_STATUS_FLOW if order_type == ORDER_TYPE_PICKUP else STATUS_FLOW
    return list((flow.get(current) or {}).get("next", []))


def completed_local_date(order: dict) -> str:
    """📦 completed 주문이 완료된 베트남 날짜(YYYY-MM-DD) — 완료 이력(completed_at) 우선, 없으면 updated_at 기준.

    /admin [배달 종료건] 탭은 영업일(베트남 시간)이 지나면 탭에서만 숨기고 DB 는 보관한다.
    """
    if not isinstance(order, dict):
        return ""
    raw = ""
    for h in order.get("history") or []:
        if isinstance(h, dict) and h.get("status") == "completed" and h.get("at"):
            raw = str(h.get("at"))
    if not raw:
        raw = str(order.get("updated_at") or order.get("created_at") or "")
    dt = _parse_iso_dt(raw)
    return dt.date().isoformat() if dt is not None else ""


def cancelled_local_date(order: dict) -> str:
    """🗂️ cancelled 주문이 취소된 베트남 날짜(YYYY-MM-DD) — 취소 이력(at) 우선, 없으면 updated_at 기준.

    /admin [주문 취소건] 탭은 [배달 종료건] 과 같이 영업일(베트남 시간)이 지나면 탭에서만 숨기고 DB 는 보관한다.
    """
    if not isinstance(order, dict):
        return ""
    raw = ""
    for h in order.get("history") or []:
        if isinstance(h, dict) and h.get("status") == "cancelled" and h.get("at"):
            raw = str(h.get("at"))
    if not raw:
        raw = str(order.get("updated_at") or order.get("created_at") or "")
    dt = _parse_iso_dt(raw)
    return dt.date().isoformat() if dt is not None else ""


def normalize_status(value: Any) -> str:
    key = str(value or "").strip()
    code = STATUS_ALIASES.get(key) or STATUS_ALIASES.get(key.lower())
    if not code or code not in STATUS_FLOW:
        raise OrderError(
            f"알 수 없는 주문 상태입니다: '{key}'. 사용 가능: preparing, delivering, ready_for_pickup, completed, cancelled",
            code="invalid_status",
        )
    return code


def normalize_order_type(value: Any) -> str:
    """수령 방식(order_type) — 비어 있으면 기본값 delivery(배달 주문)."""
    key = str(value or "").strip()
    if not key:
        return ORDER_TYPE_DELIVERY
    code = ORDER_TYPE_ALIASES.get(key) or ORDER_TYPE_ALIASES.get(key.lower())
    if not code:
        raise OrderError(
            "수령 방식이 올바르지 않습니다. (delivery: 배달 주문 / pickup: 포장·방문예약)",
            code="invalid_order_type",
        )
    return code


def normalize_handoff_type(value: Any) -> str:
    """수령 방법(handoff_type) — 비어 있으면 빈 문자열(구 주문·미선택 = 검증/표시 없음)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise OrderError(
            "수령 방법이 올바르지 않습니다. (direct: 직접 받을게요 / leave_at_door: 맡겨주세요)",
            code="invalid_handoff_type",
        )
    key = value.strip()
    if not key:
        return ""
    code = HANDOFF_TYPE_ALIASES.get(key) or HANDOFF_TYPE_ALIASES.get(key.lower())
    if not code or code not in HANDOFF_TYPE_LABELS:
        raise OrderError(
            "수령 방법이 올바르지 않습니다. (direct: 직접 받을게요 / leave_at_door: 맡겨주세요)",
            code="invalid_handoff_type",
        )
    return code


def handoff_note_line(handoff_type: str, room_number: str = "") -> str:
    """memo 맨 앞에 붙일 [수령: ...] 한 줄."""
    if handoff_type == HANDOFF_TYPE_DIRECT:
        return "[수령: 직접 받을게요]"
    if handoff_type == HANDOFF_TYPE_LEAVE:
        room = str(room_number or "").strip()
        return f"[수령: 맡겨주세요 / 방·호실: {room}]" if room else "[수령: 맡겨주세요]"
    return ""


def compose_note_with_handoff(note: str, handoff_type: str, room_number: str = "") -> str:
    """요청 메모에 수령 방법을 반영한다. 이미 [수령: ...]이 들어 있으면 중복 삽입하지 않는다."""
    line = handoff_note_line(handoff_type, room_number)
    base = str(note or "").strip()
    if not line:
        return base
    if base.startswith(HANDOFF_NOTE_PREFIX) or HANDOFF_NOTE_PREFIX in base:
        return base
    return f"{line}\n{base}" if base else line


def clean_visit_time(visit_time: Any, visit_date: Any = None) -> str:
    """포장·방문예약 방문 일시를 'YYYY-MM-DD HH:MM' 으로 검증·정규화한다.

    - visit_time 에 'YYYY-MM-DD HH:MM' 이 이미 들어 있어도 되고, visit_date('YYYY-MM-DD') 와
      visit_time('HH:MM') 을 따로 보내도 된다.
    - 날짜·시간 중 하나라도 비어 있으면 400(invalid_visit_time).
    - 일요일 정기휴무 · 영업시간(월~토 08:00~22:00) 밖은 거절한다.
    """
    if visit_time is not None and not isinstance(visit_time, str):
        raise OrderError("방문 시간 형식이 올바르지 않습니다. (예: 2026-12-22 15:30)", code="invalid_visit_time")
    if visit_date is not None and not isinstance(visit_date, str):
        raise OrderError("방문 날짜 형식이 올바르지 않습니다. (예: 2026-12-22)", code="invalid_visit_time")
    raw_time = (visit_time or "").strip()
    date_part = (visit_date or "").strip()
    time_part = ""
    if raw_time:
        match = _VISIT_DATETIME_RE.fullmatch(raw_time)
        if match:
            dt_date, dt_time = match.group(1), match.group(2)
            if date_part and date_part != dt_date:
                raise OrderError("방문 날짜와 시간이 서로 맞지 않습니다.", code="invalid_visit_time")
            date_part, time_part = dt_date, dt_time
        elif _VISIT_TIME_RE.fullmatch(raw_time):
            time_part = raw_time
        else:
            raise OrderError(
                "방문 시간은 날짜와 시간을 함께 'YYYY-MM-DD HH:MM' 형식으로 입력해 주세요. (예: 2026-12-22 15:30)",
                code="invalid_visit_time",
            )
    if not date_part and not time_part:
        raise OrderError("방문 날짜와 시간을 입력해 주세요.", code="invalid_visit_time")
    if not date_part:
        raise OrderError("방문 날짜를 입력해 주세요.", code="invalid_visit_time")
    if not time_part:
        raise OrderError("방문 시간을 입력해 주세요.", code="invalid_visit_time")
    if not _VISIT_DATE_RE.fullmatch(date_part):
        raise OrderError("방문 날짜는 YYYY-MM-DD 형식으로 입력해 주세요. (예: 2026-12-22)", code="invalid_visit_time")
    try:
        day = datetime.strptime(date_part, "%Y-%m-%d")
    except ValueError:
        raise OrderError("방문 날짜가 올바르지 않습니다.", code="invalid_visit_time") from None
    hour_text, minute_text = time_part.split(":")
    if not (0 <= int(hour_text) <= 23 and 0 <= int(minute_text) <= 59):
        raise OrderError("방문 시간이 올바르지 않습니다.", code="invalid_visit_time")
    if day.weekday() == 6:
        raise OrderError("일요일은 정기휴무라 방문예약을 받지 않아요. 다른 날짜를 선택해 주세요.", code="invalid_visit_time")
    if not (VISIT_OPEN_TIME <= time_part <= VISIT_CLOSE_TIME):
        raise OrderError("방문 시간은 영업시간(월~토 08:00~22:00) 안에서 선택해 주세요.", code="invalid_visit_time")
    return f"{date_part} {time_part}"


def clean_scheduled_for(
    scheduled_for: Any,
    order_type: str = ORDER_TYPE_DELIVERY,
    now: datetime | None = None,
) -> str:
    """📅 예약주문 일시를 'YYYY-MM-DD HH:MM' 으로 검증·정규화한다.

    - 비어 있으면 지금 주문(예약 아님) → 빈 문자열.
    - 일요일 정기휴무 · 배달(08:00~21:40)/포장·방문예약(08:00~22:00) 시간 밖은 400(invalid_scheduled_for).
    - 지난 날짜·이미 지난 오늘 시간은 400.
    - 예약주문도 지금 영업·배달 가능 시간(월~토 08:00~21:40) 안일 때만 접수된다(영업시간 외·일요일은
      유효한 scheduled_for 가 있어도 server 가 400 closed_hours 로 차단한다).
    """
    if scheduled_for is None:
        return ""
    if not isinstance(scheduled_for, str):
        raise OrderError("예약 일시 형식이 올바르지 않습니다. (예: 2026-12-22 15:30)", code="invalid_scheduled_for")
    raw = scheduled_for.strip()
    if not raw:
        return ""
    match = _VISIT_DATETIME_RE.fullmatch(raw)
    if not match:
        raise OrderError(
            "예약 일시는 날짜와 시간을 함께 'YYYY-MM-DD HH:MM' 형식으로 입력해 주세요. (예: 2026-12-22 15:30)",
            code="invalid_scheduled_for",
        )
    date_part, time_part = match.group(1), match.group(2)
    try:
        day = datetime.strptime(date_part, "%Y-%m-%d")
    except ValueError:
        raise OrderError("예약 날짜가 올바르지 않습니다.", code="invalid_scheduled_for") from None
    hour_text, minute_text = time_part.split(":")
    if not (0 <= int(hour_text) <= 23 and 0 <= int(minute_text) <= 59):
        raise OrderError("예약 시간이 올바르지 않습니다.", code="invalid_scheduled_for")
    if day.weekday() == 6:
        raise OrderError(SCHEDULE_SUNDAY_MESSAGE, code="invalid_scheduled_for")
    pickup = str(order_type or "").strip().lower() == ORDER_TYPE_PICKUP
    open_time = SCHEDULE_PICKUP_OPEN_TIME if pickup else SCHEDULE_DELIVERY_OPEN_TIME
    close_time = SCHEDULE_PICKUP_CLOSE_TIME if pickup else SCHEDULE_DELIVERY_CLOSE_TIME
    if not (open_time <= time_part <= close_time):
        if pickup:
            raise OrderError(
                "예약 시간은 영업시간(월~토 08:00~22:00) 안에서 선택해 주세요.",
                code="invalid_scheduled_for",
            )
        raise OrderError(
            "예약 시간은 배달 가능 시간(월~토 08:00~21:40) 안에서 선택해 주세요.",
            code="invalid_scheduled_for",
        )
    # 오늘·지난 날짜 — 베트남 시간(Asia/Ho_Chi_Minh) 기준 지금 이후만 예약할 수 있다.
    if now is None:
        try:
            import shop_policy  # 지연 import — 테스트에서 shop_policy.vn_now 를 바꾸면 그대로 반영된다

            local_now = shop_policy.vn_now()
        except Exception:  # noqa: BLE001 - shop_policy 를 못 읽어도 기본 시계로 검사한다
            local_now = datetime.now(VN_TZ)
    else:
        local_now = now
    if local_now.tzinfo is None:
        local_now = local_now.replace(tzinfo=VN_TZ)
    local_now = local_now.astimezone(VN_TZ)
    today_text = local_now.strftime("%Y-%m-%d")
    now_hm = local_now.strftime("%H:%M")
    if date_part < today_text:
        raise OrderError("지난 날짜는 예약할 수 없어요. 오늘 이후 날짜를 선택해 주세요.", code="invalid_scheduled_for")
    if date_part == today_text and time_part <= now_hm:
        raise OrderError("오늘 예약은 지금 이후 시간만 선택할 수 있어요.", code="invalid_scheduled_for")
    return f"{date_part} {time_part}"


def normalize_payment(value: Any) -> str:
    key = str(value or "").strip()
    code = PAYMENT_ALIASES.get(key) or PAYMENT_ALIASES.get(key.lower())
    if not code or code not in PAYMENT_METHODS:
        raise OrderError(
            "결제 방법을 선택해 주세요. (계좌이체 / 현금결제)",
            code="invalid_payment",
        )
    return code


def normalize_bank_account_type(value: Any) -> str:
    """🏦 입금 계좌 선택(bank_account_type) — 비어 있으면 ""(구 주문·미선택), "vn"/"kr" 만 허용한다.

    백엔드에서는 선택 사항으로 두어 기존 API 호출·테스트를 깨지 않는다. (/chat 화면에서만 필수 선택)
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise OrderError(INVALID_BANK_ACCOUNT_TYPE_MESSAGE, code="invalid_bank_account_type")
    key = value.strip().lower()
    if not key:
        return ""
    if key not in BANK_ACCOUNT_TYPE_LABELS:
        raise OrderError(INVALID_BANK_ACCOUNT_TYPE_MESSAGE, code="invalid_bank_account_type")
    return key


# ---------------------------------------------------------------------------
# 입력 검증
# ---------------------------------------------------------------------------

def _text(
    value: Any,
    *,
    field: str,
    min_len: int = 0,
    max_len: int,
    required: bool = True,
    multiline: bool = False,
) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise OrderError(f"{field} 형식이 올바르지 않습니다.")
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if multiline:
        text = "\n".join(line.strip() for line in text.split("\n") if line.strip())
    else:
        text = re.sub(r"\s+", " ", text)
    if required and len(text) < max(1, min_len):
        raise OrderError(f"{field}을(를) 입력해 주세요.")
    if len(text) > max_len:
        raise OrderError(f"{field}은(는) {max_len}자까지 입력할 수 있습니다.")
    return text


def _int_in(value: Any, lo: int, hi: int, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise OrderError(f"{field} 값이 올바르지 않습니다.")
    if isinstance(value, float) and not value.is_integer():
        raise OrderError(f"{field} 값이 올바르지 않습니다.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise OrderError(f"{field} 값이 올바르지 않습니다.") from None
    if number < lo or number > hi:
        raise OrderError(f"{field}은(는) {lo}에서 {hi} 사이여야 합니다.")
    return number


def _clean_selected_options(raw: Any, item_name: str) -> list[dict]:
    """주문 상품의 선택 옵션(증상 체크·추가 약 등)을 검증해 정규화한다.

    입력 예 (배달K option_sets 구조를 그대로 줄여 보낸 모양):
        [{"group": "증상 및 약 추가", "type": "multi",
          "options": [{"name": "열(sốt)", "extra_vnd": 0}, {"name": "항생제 추가", "extra_vnd": 200000}]}]
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise OrderError(f"'{item_name}' 옵션 형식이 올바르지 않습니다.", code="invalid_options")
    if len(raw) > MAX_OPTION_GROUPS:
        raise OrderError(
            f"'{item_name}' 옵션은 최대 {MAX_OPTION_GROUPS}개 그룹까지 선택할 수 있습니다.",
            code="invalid_options",
        )
    groups: list[dict] = []
    for g_idx, raw_group in enumerate(raw, start=1):
        if not isinstance(raw_group, dict):
            raise OrderError(f"'{item_name}' {g_idx}번째 옵션 그룹 형식이 올바르지 않습니다.", code="invalid_options")
        group_name = _text(
            raw_group.get("group") or raw_group.get("group_name") or raw_group.get("name") or f"옵션 {g_idx}",
            field=f"'{item_name}' {g_idx}번째 옵션 그룹 이름",
            min_len=1,
            max_len=120,
        )
        type_raw = str(raw_group.get("type") or raw_group.get("type_code") or "").strip().lower()
        type_code = "single" if type_raw in ("single", "택1", "radio", "one") else "multi"
        raw_options = raw_group.get("options")
        if not isinstance(raw_options, list) or not raw_options:
            raise OrderError(
                f"'{item_name}'의 '{group_name}' 옵션에 선택한 항목이 없습니다.",
                code="invalid_options",
            )
        if len(raw_options) > MAX_OPTIONS_PER_GROUP:
            raise OrderError(
                f"'{item_name}'의 '{group_name}' 옵션은 한 그룹당 최대 {MAX_OPTIONS_PER_GROUP}개까지 선택할 수 있습니다.",
                code="invalid_options",
            )
        if type_code == "single" and len(raw_options) > 1:
            raise OrderError(
                f"'{item_name}'의 '{group_name}'은(는) 한 항목만 선택할 수 있습니다.",
                code="invalid_options",
            )
        options: list[dict] = []
        for o_idx, raw_opt in enumerate(raw_options, start=1):
            if not isinstance(raw_opt, dict):
                raise OrderError(
                    f"'{item_name}'의 '{group_name}' {o_idx}번째 옵션 항목 형식이 올바르지 않습니다.",
                    code="invalid_options",
                )
            opt_name = _text(
                raw_opt.get("name"),
                field=f"'{item_name}'의 '{group_name}' {o_idx}번째 옵션 이름",
                min_len=1,
                max_len=160,
            )
            extra_raw = raw_opt.get("extra_vnd", raw_opt.get("price_vnd", raw_opt.get("price", 0)))
            extra = _int_in(0 if extra_raw is None else extra_raw, 0, MAX_OPTION_EXTRA_VND, "옵션 추가 금액")
            entry: dict[str, Any] = {"name": opt_name, "extra_vnd": extra}
            opt_id = str(raw_opt.get("id") or "").strip()[:64]
            if opt_id:
                entry["id"] = opt_id
            options.append(entry)
        groups.append({"group": group_name, "type": type_code, "options": options})
    return groups


def selected_options_extra(groups: list[dict]) -> int:
    """선택한 옵션들의 추가 금액 합계(단위: 동)."""
    return sum(int(o.get("extra_vnd") or 0) for g in groups for o in (g.get("options") or []))


def options_text_from_groups(groups: list[dict]) -> str:
    """선택 옵션을 사람이 읽는 한 줄 텍스트로 만든다.

    예: '증상 및 약 추가: 열(sốt), 두통(đau đầu) / 항생제 추가 체크: 항생제 추가함 (+200,000동)'
    """
    parts: list[str] = []
    for group in groups:
        labels: list[str] = []
        for opt in group.get("options") or []:
            label = str(opt.get("name") or "")
            extra = int(opt.get("extra_vnd") or 0)
            if extra:
                label += f" (+{extra:,}동)"
            labels.append(label)
        parts.append(f"{group.get('group') or '옵션'}: " + ", ".join(labels))
    text = " / ".join(parts)
    if len(text) > MAX_OPTIONS_TEXT:
        text = text[: MAX_OPTIONS_TEXT - 1].rstrip() + "…"
    return text


# ---------------------------------------------------------------------------
# 소아·어린이 조제약 — 나이·몸무게 필수 입력 검증
#   예: "감기약 1일 2회 아침/저녁 3일분 (L25)" (카테고리 "어린이조제약(만3세이상~만15세미만)",
#       옵션 "한국항생제알약(30kg이상 알약복용)") → 옵션 메모에 "나이: 6살 / 몸무게: 20kg" 필수.
#   성인 조제약("증상별15세이상성인조제약"·L1 등)은 해당 없음(옵션 메모 선택 유지).
# ---------------------------------------------------------------------------
_CHILD_COMPOUNDED_CATEGORY_MARKERS = ("어린이조제약", "소아조제약", "유아조제약", "15세미만", "14세이하")
_CHILD_AGE_NOTE_RE = re.compile(r"나이\s*[:：]\s*\S+|\d+\s*(?:살|세|개월)")
_CHILD_WEIGHT_NOTE_RE = re.compile(r"몸무게\s*[:：]\s*\S+|\d+(?:\.\d+)?\s*(?:kg|킬로그램|킬로)", re.IGNORECASE)
# '30kg이상' 같은 몸무게 기준 옵션 (Ginkgo 같은 단어 속 kg 는 제외)
_KG_OPTION_RE = re.compile(r"(?:[0-9]\s*kg)|(?:^|[^a-z])kg(?![a-z])", re.IGNORECASE)
CHILD_AGE_WEIGHT_REQUIRED_MESSAGE = "소아 조제약은 나이와 몸무게를 모두 입력해 주세요. (예: 나이: 6살 / 몸무게: 20kg)"


def is_child_compounded_item(
    name: Any,
    category_name: Any = "",
    selected_options: Any = None,
    options_text: Any = "",
) -> bool:
    """주문 상품이 소아·어린이 조제약(나이·몸무게 필수)인지 판별한다."""
    cat = re.sub(r"\s+", "", str(category_name or ""))
    if any(marker in cat for marker in _CHILD_COMPOUNDED_CATEGORY_MARKERS):
        return True
    name_text = str(name or "")
    if re.search(r"어린이\s*조제약|소아\s*조제약|유아\s*조제약", name_text):
        return True
    if "(l25)" in re.sub(r"\s+", "", name_text).lower():
        return True
    has_options = bool(str(options_text or "").strip()) or bool(
        isinstance(selected_options, list) and selected_options
    )
    if not has_options:
        return False
    parts = [name_text, str(options_text or "")]
    if isinstance(selected_options, list):
        for group in selected_options:
            if not isinstance(group, dict):
                continue
            parts.append(str(group.get("group") or group.get("name") or ""))
            for opt in group.get("options") or []:
                if isinstance(opt, dict):
                    parts.append(str(opt.get("name") or ""))
    opt_blob = " ".join(parts)
    if re.search(r"어린이|소아|유아", opt_blob):
        return True
    return bool(_KG_OPTION_RE.search(opt_blob))


def option_note_has_child_age_weight(option_note: Any) -> bool:
    """소아 조제약 옵션 메모에 나이와 몸무게가 모두 들어 있는지 (예: '나이: 6살 / 몸무게: 20kg')."""
    text = str(option_note or "")
    return bool(_CHILD_AGE_NOTE_RE.search(text)) and bool(_CHILD_WEIGHT_NOTE_RE.search(text))


def _trim_tracking_url_tail(candidate: str) -> str:
    """URL 끝에 붙은 문장 부호(., ; : ! ? …)와 짝 없는 닫는 괄호를 떼어 낸다."""
    url = str(candidate or "")
    while url:
        last = url[-1]
        if last in _TRACKING_URL_TRAILING_PUNCT:
            url = url[:-1]
            continue
        opener = _TRACKING_URL_CLOSING_PAIRS.get(last)
        if opener and url.count(last) > url.count(opener):
            url = url[:-1]
            continue
        break
    return url


def _is_valid_tracking_url(value: str) -> bool:
    """http(s) URL 이고 길이·호스트(점이 있는 도메인)가 올바른지 확인한다."""
    if not value or len(value) > MAX_TRACKING_URL:
        return False
    if not _TRACKING_URL_RE.fullmatch(value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    netloc = parts.netloc or ""
    if not netloc or any(ch.isspace() for ch in netloc):
        return False
    host = parts.hostname or ""
    if not host or "." not in host or host.startswith(".") or host.endswith(".") or ".." in host:
        return False
    labels = host.split(".")
    if any(not label for label in labels) or len(labels[-1]) < 2:
        return False
    return True


def clean_tracking_url(raw: Any) -> str:
    """그랩 등 외부 배달 추적 링크를 검증한다. 빈 문자열은 삭제(허용), 그 외에는 http(s) URL 만 허용.

    그랩 공유 문구 전체를 붙여넣어도 된다 — 예: 'Track the journey https://tracking.green-express.vn/abc'
    처럼 주변 문구가 있으면 그 안의 첫 http(s) 주소만 뽑아 끝 문장 부호를 정리한 뒤 검증한다.
    'https://exa mple.com' 처럼 공백이 낀 불완전한 주소는 그대로 invalid_tracking_url 로 거부한다.
    """
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OrderError(
            "그랩 추적 링크는 http:// 또는 https:// 로 시작하는 URL 이어야 합니다.",
            code="invalid_tracking_url",
            status_code=400,
        )
    value = raw.strip()
    if not value:
        return ""
    candidate = ""
    if _TRACKING_URL_RE.fullmatch(value):
        candidate = _trim_tracking_url_tail(value)
    else:
        match = _TRACKING_URL_SEARCH_RE.search(value)
        if match:
            candidate = _trim_tracking_url_tail(match.group(0))
    if not _is_valid_tracking_url(candidate):
        raise OrderError(
            "그랩 추적 링크는 http:// 또는 https:// 로 시작하는 올바른 URL 이어야 합니다.",
            code="invalid_tracking_url",
            status_code=400,
        )
    return candidate


def tracking_url_chat_message(tracking_url: Any) -> str:
    """🛵 그랩 추적 링크 공유 채팅 안내 문구 — 링크가 비어 있으면 빈 문자열(발송 안 함)."""
    url = str(tracking_url or "").strip()
    if not url:
        return ""
    return TRACKING_URL_CHAT_MESSAGE_TEMPLATE.format(tracking_url=url)


def is_tracking_url_chat_message(text: Any) -> bool:
    """손님 채팅의 그랩 추적 링크 공유 안내인지."""
    return str(text or "").strip().startswith(TRACKING_URL_CHAT_MESSAGE_PREFIX)


def _clean_coords(lat: Any, lng: Any) -> tuple[float, float]:
    """기사 위치 좌표 검증 — 위도 -90~90, 경도 -180~180 의 유한한 숫자."""
    if isinstance(lat, bool) or isinstance(lng, bool) or lat is None or lng is None:
        raise OrderError("위치 좌표가 올바르지 않습니다.", code="invalid_coordinates", status_code=400)
    try:
        flat = float(lat)
        flng = float(lng)
    except (TypeError, ValueError):
        raise OrderError("위치 좌표가 올바르지 않습니다.", code="invalid_coordinates", status_code=400) from None
    if not (math.isfinite(flat) and math.isfinite(flng)):
        raise OrderError("위치 좌표가 올바르지 않습니다.", code="invalid_coordinates", status_code=400)
    if not (-90.0 <= flat <= 90.0) or not (-180.0 <= flng <= 180.0):
        raise OrderError(
            "위치 좌표가 올바르지 않습니다. (위도 -90~90, 경도 -180~180)",
            code="invalid_coordinates",
            status_code=400,
        )
    return round(flat, 6), round(flng, 6)


def _clean_session_id(raw: Any) -> str:
    """주문에 연결할 손님 채팅 session_id 를 검증한다.

    /chat 이 localStorage 에 만드는 session_id 와 같은 형식(영문·숫자·-·_, 8~80자)만 허용한다.
    비어 있으면 빈 문자열(채팅 세션 미연결 — 구 주문과 동일하게 취급).
    """
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OrderError("session_id 형식이 올바르지 않습니다.", code="invalid_session_id")
    text = raw.strip()
    if not text:
        return ""
    if not SESSION_ID_RE.fullmatch(text):
        raise OrderError(
            "session_id 형식이 올바르지 않습니다. (영문·숫자·-·_ 8~80자)",
            code="invalid_session_id",
        )
    return text


def load_driver_arrival_photos(row: sqlite3.Row | dict) -> list[str]:
    """주문 행에서 기사 도착 위치 사진 목록(최대 2장, data URL)을 읽는다.

    - 새 저장 방식: driver_arrival_photos_json (JSON 배열)
    - 예전 주문(단일 사진만 있음): driver_arrival_photo_data_url 1장을 목록으로 돌려준다
    """
    keys = row.keys() if hasattr(row, "keys") else []
    photos: list[str] = []
    raw_json = (row["driver_arrival_photos_json"] or "") if "driver_arrival_photos_json" in keys else ""
    if raw_json:
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            parsed = []
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, str) and item.strip():
                    photos.append(item.strip())
    if not photos and "driver_arrival_photo_data_url" in keys:
        legacy = str(row["driver_arrival_photo_data_url"] or "").strip()
        if legacy:
            photos = [legacy]
    return photos[:MAX_DRIVER_ARRIVAL_PHOTOS]


def _clean_photo_data_url(raw: Any) -> str:
    """주문서 첨부 사진(photo_data_url)을 검증한다. 비어 있으면 빈 문자열, 아니면 data URL 전체를 돌려준다."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OrderError("첨부 사진 형식이 올바르지 않습니다.", code="invalid_photo")
    value = raw.strip()
    if not value:
        return ""
    match = _PHOTO_DATA_URL_RE.match(value)
    if not match:
        raise OrderError(
            "첨부 사진은 JPEG·PNG·WEBP·GIF 이미지(data URL)만 보낼 수 있습니다.", code="invalid_photo"
        )
    media_type = match.group(1).lower()
    data = re.sub(r"\s+", "", match.group(2))
    if media_type not in ALLOWED_PHOTO_MEDIA_TYPES or not data:
        raise OrderError("첨부 사진 데이터가 올바르지 않습니다.", code="invalid_photo")
    if len(data) > (MAX_PHOTO_BYTES * 4) // 3 + 16:
        raise OrderError("첨부 사진은 2MB 이하만 보낼 수 있습니다.", code="invalid_photo")
    try:
        decoded = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise OrderError("첨부 사진 데이터(base64)가 올바르지 않습니다.", code="invalid_photo") from None
    if not decoded or len(decoded) > MAX_PHOTO_BYTES:
        raise OrderError("첨부 사진은 2MB 이하만 보낼 수 있습니다.", code="invalid_photo")
    return f"data:{media_type};base64,{data}"


def validate_items(raw_items: Any) -> tuple[list[dict], int]:
    """주문·약 추가 요청의 상품 목록을 검증하고 (정규화된 items, 합계)를 돌려준다."""
    if not isinstance(raw_items, list) or not raw_items:
        raise OrderError("장바구니가 비어 있습니다. 상품을 먼저 담아주세요.", code="empty_items")
    if len(raw_items) > MAX_ITEMS:
        raise OrderError(f"한 번에 최대 {MAX_ITEMS}종류까지 주문할 수 있습니다.", code="too_many_items")

    items: list[dict] = []
    subtotal = 0
    for idx, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            raise OrderError(f"{idx}번째 상품 형식이 올바르지 않습니다.")
        pid = str(raw.get("id") or "").strip()[:64]
        name = _text(raw.get("name"), field=f"{idx}번째 상품 이름", min_len=1, max_len=200)
        price = _int_in(raw.get("price_vnd"), 0, 50_000_000, "상품 가격")
        qty = _int_in(raw.get("qty", 1), 1, MAX_QTY, "수량")
        option_note = _text(
            raw.get("option_note"), field=f"'{name}' 옵션 메모", max_len=200, required=False
        )
        selected_options = _clean_selected_options(raw.get("selected_options"), name)
        options_extra = selected_options_extra(selected_options)
        raw_extra = raw.get("options_extra_vnd")
        if raw_extra is not None:
            provided_extra = _int_in(raw_extra, 0, MAX_OPTION_EXTRA_VND, "옵션 추가 금액")
            if selected_options and provided_extra != options_extra:
                raise OrderError(
                    f"'{name}' 옵션 추가 금액 합계가 선택한 옵션과 맞지 않습니다.",
                    code="invalid_options",
                )
            if not selected_options:
                options_extra = provided_extra
        options_text = _text(
            raw.get("options_text"),
            field=f"'{name}' 옵션 내용",
            max_len=MAX_OPTIONS_TEXT,
            required=False,
        )
        if selected_options and not options_text:
            options_text = options_text_from_groups(selected_options)
        category_name = _text(
            raw.get("category_name"), field=f"'{name}' 카테고리", max_len=120, required=False
        )
        # 소아·어린이 조제약은 나이와 몸무게가 옵션 메모(option_note)에 모두 있어야 주문을 받는다.
        if is_child_compounded_item(name, category_name, selected_options, options_text):
            if not option_note_has_child_age_weight(option_note):
                raise OrderError(
                    f"'{name}' · {CHILD_AGE_WEIGHT_REQUIRED_MESSAGE}",
                    code="child_age_weight_required",
                    status_code=400,
                )
        unit_price = price + options_extra
        raw_unit_price = raw.get("unit_price_vnd", raw.get("unit_price"))
        if raw_unit_price is not None:
            provided_unit = _int_in(raw_unit_price, 0, 100_000_000, "상품 단가")
            if provided_unit != unit_price:
                raise OrderError(
                    f"'{name}' 단가가 상품 가격과 옵션 추가 금액의 합({unit_price:,}동)과 맞지 않습니다.",
                    code="invalid_unit_price",
                )
        item: dict[str, Any] = {
            "id": pid,
            "name": name,
            "price_vnd": price,
            "qty": qty,
            "unit_price_vnd": unit_price,
            "options_extra_vnd": options_extra,
            "line_total_vnd": unit_price * qty,
        }
        if selected_options:
            item["selected_options"] = selected_options
        if options_text:
            item["options_text"] = options_text
        if option_note:
            item["option_note"] = option_note
        items.append(item)
        subtotal += unit_price * qty
        if subtotal > 200_000_000:
            raise OrderError("주문 금액이 너무 큽니다.", code="amount_too_large")
    return items, subtotal


def validate_add_items_payload(payload: Any) -> dict:
    """약 추가 요청의 상품 목록을 검증한다 — 응답: {"items", "added_subtotal_vnd"}."""
    if not isinstance(payload, dict):
        raise OrderError("요청 형식이 올바르지 않습니다.", code="invalid_request")
    items, subtotal = validate_items(payload.get("items"))
    return {"items": items, "added_subtotal_vnd": subtotal}


def validate_order_payload(payload: Any) -> dict:
    """주문 요청 본문을 검증하고 정규화한 dict를 돌려준다."""
    if not isinstance(payload, dict):
        raise OrderError("주문 형식이 올바르지 않습니다.")

    customer_name = _text(payload.get("customer_name"), field="주문자 이름", min_len=1, max_len=60)
    phone = _text(payload.get("phone"), field="전화번호", min_len=8, max_len=25)
    if not re.fullmatch(r"[0-9+\-\s().]+", phone):
        raise OrderError("전화번호는 숫자와 +, -, 공백만 입력할 수 있습니다.", code="invalid_phone")
    digits = re.sub(r"\D", "", phone)
    if not (8 <= len(digits) <= 15):
        raise OrderError("전화번호를 정확히 입력해 주세요. (예: +84 366 551 106)", code="invalid_phone")

    order_type = normalize_order_type(payload.get("order_type"))
    if order_type == ORDER_TYPE_PICKUP:
        # 포장·방문예약은 배달 주소가 필수가 아니고, 방문 날짜·시간이 필수다.
        address = _text(payload.get("address"), field="배달 주소", max_len=300, required=False)
        if not address:
            address = PICKUP_ADDRESS_LABEL
        visit_time = clean_visit_time(payload.get("visit_time"), payload.get("visit_date"))
    else:
        address = _text(payload.get("address"), field="배달 주소", min_len=5, max_len=300)
        visit_time = ""
    # 🏢 건물명 또는 동/호수 — 배달 주문은 필수(누락 시 400 address_detail_required), 포장·방문예약은 숨김·빈 값.
    address_detail = _text(
        payload.get("address_detail"), field="건물명 또는 동/호수", max_len=MAX_ADDRESS_DETAIL, required=False
    )
    if order_type == ORDER_TYPE_PICKUP:
        address_detail = ""
    elif not address_detail:
        raise OrderError(ADDRESS_DETAIL_REQUIRED_MESSAGE, code="address_detail_required")
    # 📅 예약주문 일시(선택) — 비어 있으면 지금 주문.
    scheduled_for = clean_scheduled_for(payload.get("scheduled_for"), order_type)
    payment_method = normalize_payment(payload.get("payment_method"))
    # 🏦 입금 계좌 선택(선택 사항) — 값은 항상 검증하고, 계좌이체가 아니면 저장하지 않는다(빈 문자열).
    bank_account_type = normalize_bank_account_type(payload.get("bank_account_type"))
    if payment_method != "bank_transfer":
        bank_account_type = ""
    note = _text(payload.get("note"), field="요청 메모", max_len=500, required=False, multiline=True)

    # 수령 방법(직접 받을게요 / 맡겨주세요) + 방·호실 — 배달 주문에만 적용한다.
    # 포장·방문예약(pickup)은 배달 수령 방법을 숨기고 검증에서 제외한다.
    handoff_type = normalize_handoff_type(payload.get("handoff_type"))
    room_number = _text(payload.get("room_number"), field="방·호실", max_len=MAX_ROOM_NUMBER, required=False)
    if order_type == ORDER_TYPE_PICKUP:
        handoff_type = ""
        room_number = ""
    elif handoff_type == HANDOFF_TYPE_LEAVE:
        if payment_method != "bank_transfer":
            raise OrderError(HANDOFF_PAYMENT_REQUIRED_MESSAGE, code="handoff_payment_required")
        if not room_number:
            raise OrderError(ROOM_NUMBER_REQUIRED_MESSAGE, code="room_number_required")
    elif handoff_type == HANDOFF_TYPE_DIRECT:
        room_number = ""
    if handoff_type:
        note = compose_note_with_handoff(note, handoff_type, room_number)

    items, subtotal = validate_items(payload.get("items"))

    return {
        "customer_name": customer_name,
        "phone": phone,
        "order_type": order_type,
        "order_type_label": ORDER_TYPE_LABELS.get(order_type, order_type),
        "visit_time": visit_time,
        "scheduled_for": scheduled_for,
        "address": address,
        "address_detail": address_detail,
        "payment_method": payment_method,
        "bank_account_type": bank_account_type,
        "bank_account_type_label": BANK_ACCOUNT_TYPE_LABELS.get(bank_account_type, ""),
        "handoff_type": handoff_type,
        "handoff_type_label": HANDOFF_TYPE_LABELS.get(handoff_type, ""),
        "room_number": room_number,
        "note": note,
        "photo_data_url": _clean_photo_data_url(payload.get("photo_data_url")),
        "session_id": _clean_session_id(payload.get("session_id")),
        "items": items,
        "subtotal_vnd": subtotal,
    }


# ---------------------------------------------------------------------------
# SQLite 저장소
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    order_type TEXT NOT NULL DEFAULT 'delivery',
    visit_time TEXT NOT NULL DEFAULT '',
    scheduled_for TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL,
    address_detail TEXT NOT NULL DEFAULT '',
    payment_method TEXT NOT NULL,
    bank_account_type TEXT NOT NULL DEFAULT '',
    handoff_type TEXT NOT NULL DEFAULT '',
    room_number TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    photo_data_url TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    items_json TEXT NOT NULL,
    subtotal_vnd INTEGER NOT NULL,
    delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
    delivery_lat REAL,
    delivery_lng REAL,
    delivery_distance_km REAL,
    delivery_fee_reason TEXT NOT NULL DEFAULT '',
    total_vnd INTEGER NOT NULL,
    original_total_vnd INTEGER,
    amount_adjustment_reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    driver_token TEXT NOT NULL DEFAULT '',
    driver_lat REAL,
    driver_lng REAL,
    driver_updated_at TEXT NOT NULL DEFAULT '',
    driver_arrived_at TEXT NOT NULL DEFAULT '',
    driver_arrival_photo_data_url TEXT NOT NULL DEFAULT '',
    driver_arrival_photo_at TEXT NOT NULL DEFAULT '',
    driver_arrival_photos_json TEXT NOT NULL DEFAULT '',
    customer_arrival_ack_at TEXT NOT NULL DEFAULT '',
    arrival_location_status TEXT NOT NULL DEFAULT '',
    arrival_location_responded_at TEXT NOT NULL DEFAULT '',
    arrival_round INTEGER NOT NULL DEFAULT 0,
    arrival_notice_5m_sent INTEGER NOT NULL DEFAULT 0,
    arrival_ping_7m_sent INTEGER NOT NULL DEFAULT 0,
    arrival_notice_10m_sent INTEGER NOT NULL DEFAULT 0,
    manual_arrival_ping_at TEXT NOT NULL DEFAULT '',
    manual_arrival_ping_count INTEGER NOT NULL DEFAULT 0,
    cancel_reason TEXT NOT NULL DEFAULT '',
    arrival_chat_notice_sent INTEGER NOT NULL DEFAULT 0,
    thanks_notice_sent INTEGER NOT NULL DEFAULT 0,
    preparing_notice_sent INTEGER NOT NULL DEFAULT 0,
    delivering_notice_sent INTEGER NOT NULL DEFAULT 0,
    ready_for_pickup_notice_sent INTEGER NOT NULL DEFAULT 0,
    eta_minutes INTEGER,
    driver_plate TEXT NOT NULL DEFAULT '',
    departed_at TEXT NOT NULL DEFAULT '',
    tracking_url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS order_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    status TEXT NOT NULL,
    at TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS blocked_customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT NOT NULL DEFAULT '',
    phone_raw TEXT NOT NULL DEFAULT '',
    phone_norm TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL DEFAULT '',
    blocked_at TEXT NOT NULL,
    order_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at);
CREATE INDEX IF NOT EXISTS idx_events_order ON order_events(order_id);
CREATE INDEX IF NOT EXISTS idx_blocked_phone ON blocked_customers(phone_norm);
"""

# 📲 잠금화면 Web Push — 사장님 기기 구독(브라우저 PushSubscription) 저장소.
_PUSH_SUBSCRIPTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_push_subscriptions (
    endpoint TEXT PRIMARY KEY,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
"""

# 📅 임시 휴무일 — 사장님이 /admin 에서 날짜 + 사유를 직접 등록·삭제한다.
_SHOP_HOLIDAYS_SCHEMA = """
CREATE TABLE IF NOT EXISTS shop_holidays (
    date TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

# 📲 손님 주문 진행 Web Push — 주문별 손님 기기 구독(브라우저 PushSubscription) 저장소.
_ORDER_PUSH_SUBSCRIPTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS order_push_subscriptions (
    endpoint TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_push_order ON order_push_subscriptions(order_id);
"""

# 이미 있던 orders.db 에도 배달 위치·거리·사유 열을 더한다 (ALTER TABLE 마이그레이션).
_ORDER_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("delivery_lat", "REAL"),
    ("delivery_lng", "REAL"),
    ("delivery_distance_km", "REAL"),
    ("delivery_fee_reason", "TEXT NOT NULL DEFAULT ''"),
    ("photo_data_url", "TEXT NOT NULL DEFAULT ''"),
    ("session_id", "TEXT NOT NULL DEFAULT ''"),
    ("original_total_vnd", "INTEGER"),
    ("amount_adjustment_reason", "TEXT NOT NULL DEFAULT ''"),
    ("driver_token", "TEXT NOT NULL DEFAULT ''"),
    ("driver_lat", "REAL"),
    ("driver_lng", "REAL"),
    ("driver_updated_at", "TEXT NOT NULL DEFAULT ''"),
    ("tracking_url", "TEXT NOT NULL DEFAULT ''"),
    ("order_type", "TEXT NOT NULL DEFAULT 'delivery'"),
    ("visit_time", "TEXT NOT NULL DEFAULT ''"),
    ("scheduled_for", "TEXT NOT NULL DEFAULT ''"),
    ("address_detail", "TEXT NOT NULL DEFAULT ''"),
    ("bank_account_type", "TEXT NOT NULL DEFAULT ''"),
    ("handoff_type", "TEXT NOT NULL DEFAULT ''"),
    ("room_number", "TEXT NOT NULL DEFAULT ''"),
    ("added_note", "TEXT NOT NULL DEFAULT ''"),
    ("add_items_grace_until", "TEXT NOT NULL DEFAULT ''"),
    ("add_items_closed", "INTEGER NOT NULL DEFAULT 0"),
    ("driver_arrived_at", "TEXT NOT NULL DEFAULT ''"),
    ("driver_arrival_photo_data_url", "TEXT NOT NULL DEFAULT ''"),
    ("driver_arrival_photo_at", "TEXT NOT NULL DEFAULT ''"),
    ("driver_arrival_photos_json", "TEXT NOT NULL DEFAULT ''"),
    ("customer_arrival_ack_at", "TEXT NOT NULL DEFAULT ''"),
    ("arrival_location_status", "TEXT NOT NULL DEFAULT ''"),
    ("arrival_location_responded_at", "TEXT NOT NULL DEFAULT ''"),
    ("arrival_round", "INTEGER NOT NULL DEFAULT 0"),
    ("arrival_notice_5m_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("arrival_ping_7m_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("arrival_notice_10m_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("manual_arrival_ping_at", "TEXT NOT NULL DEFAULT ''"),
    ("manual_arrival_ping_count", "INTEGER NOT NULL DEFAULT 0"),
    ("cancel_reason", "TEXT NOT NULL DEFAULT ''"),
    ("arrival_chat_notice_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("thanks_notice_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("preparing_notice_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("delivering_notice_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("ready_for_pickup_notice_sent", "INTEGER NOT NULL DEFAULT 0"),
    ("eta_minutes", "INTEGER"),
    ("driver_plate", "TEXT NOT NULL DEFAULT ''"),
    ("departed_at", "TEXT NOT NULL DEFAULT ''"),
)

# blocked_customers 표에 차단 이유 메모(reason) 열이 없는 예전 DB 도 안전하게 올린다.
_BLOCKED_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("reason", "TEXT NOT NULL DEFAULT ''"),
    ("order_id", "TEXT NOT NULL DEFAULT ''"),
)

# 기존 order_events 표에도 이력 라벨·메모 열을 더한다 (금액 수정 이력용).
_ORDER_EVENT_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("label", "TEXT NOT NULL DEFAULT ''"),
    ("note", "TEXT NOT NULL DEFAULT ''"),
)


class OrderStore:
    """주문 1건 = orders 행 1개 + order_events 상태 이력."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = str(db_path or _default_db_path())
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # -- 연결 ---------------------------------------------------------------

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10)
            conn.row_factory = sqlite3.Row
            try:
                if self.db_path != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            conn.executescript(_SCHEMA)
            self._migrate(conn)
            conn.commit()
            self._conn = conn
        return self._conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
        for column, ddl in _ORDER_EXTRA_COLUMNS:
            if column not in existing:
                conn.execute(f"ALTER TABLE orders ADD COLUMN {column} {ddl}")
        event_existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(order_events)").fetchall()}
        for column, ddl in _ORDER_EVENT_EXTRA_COLUMNS:
            if column not in event_existing:
                conn.execute(f"ALTER TABLE order_events ADD COLUMN {column} {ddl}")
        # blocked_customers 표는 이 기능이 생기기 전 DB 에는 없다 — 없으면 만들고, reason 열이 없으면 더한다.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS blocked_customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_name TEXT NOT NULL DEFAULT '',
                phone_raw TEXT NOT NULL DEFAULT '',
                phone_norm TEXT NOT NULL UNIQUE,
                reason TEXT NOT NULL DEFAULT '',
                blocked_at TEXT NOT NULL,
                order_id TEXT NOT NULL DEFAULT ''
            )
            """
        )
        blocked_existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(blocked_customers)").fetchall()}
        for column, ddl in _BLOCKED_EXTRA_COLUMNS:
            if column not in blocked_existing:
                conn.execute(f"ALTER TABLE blocked_customers ADD COLUMN {column} {ddl}")
        # 📲 잠금화면 Web Push 구독 표 — 이 기능이 생기기 전 DB 에는 없으므로 없으면 만든다.
        conn.executescript(_PUSH_SUBSCRIPTIONS_SCHEMA)
        # 📲 손님 주문 진행 Web Push 구독 표 — 이 기능이 생기기 전 DB 에는 없으므로 없으면 만든다.
        conn.executescript(_ORDER_PUSH_SUBSCRIPTIONS_SCHEMA)
        # 📅 임시 휴무일 표 — 이 기능이 생기기 전 DB 에는 없으므로 없으면 만든다.
        conn.executescript(_SHOP_HOLIDAYS_SCHEMA)
        # 기사 위치 공유 토큰이 비어 있는 기존 주문에도 토큰을 발급해 둔다.
        legacy_rows = conn.execute(
            "SELECT order_id FROM orders WHERE driver_token IS NULL OR driver_token = ''"
        ).fetchall()
        for legacy in legacy_rows:
            conn.execute(
                "UPDATE orders SET driver_token = ? WHERE order_id = ?",
                (secrets.token_urlsafe(18), legacy["order_id"]),
            )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    # -- 생성 ---------------------------------------------------------------

    def create_order(
        self,
        validated: dict,
        delivery_fee_vnd: int = 0,
        delivery: dict | None = None,
        *,
        now: datetime | None = None,
    ) -> tuple[dict, str]:
        """검증된 주문을 저장하고 (주문 dict, order_token)을 돌려준다.

        delivery: 배달 위치·거리·배달비 사유 (선택) — {"lat", "lng", "distance_km", "reason"}
        합계(total_vnd)는 항상 상품 합계 + 배달비로 계산한다.
        """
        order_type = validated.get("order_type") or ORDER_TYPE_DELIVERY
        if order_type not in ORDER_TYPE_LABELS:
            order_type = ORDER_TYPE_DELIVERY
        visit_time = (validated.get("visit_time") or "") if order_type == ORDER_TYPE_PICKUP else ""
        scheduled_for = str(validated.get("scheduled_for") or "").strip()[:16]
        handoff_type = (validated.get("handoff_type") or "") if order_type != ORDER_TYPE_PICKUP else ""
        if handoff_type not in HANDOFF_TYPE_LABELS:
            handoff_type = ""
        room_number = (validated.get("room_number") or "") if handoff_type == HANDOFF_TYPE_LEAVE else ""
        address_detail = (
            str(validated.get("address_detail") or "").strip()[:MAX_ADDRESS_DETAIL]
            if order_type != ORDER_TYPE_PICKUP else ""
        )
        fee = max(0, int(delivery_fee_vnd or 0))
        # 포장·방문예약 주문은 배달비 0동 · 배달 위치 없음.
        geo = delivery if (isinstance(delivery, dict) and order_type != ORDER_TYPE_PICKUP) else {}
        if order_type == ORDER_TYPE_PICKUP:
            fee = 0
        subtotal = int(validated["subtotal_vnd"])
        total = subtotal + fee
        try:
            d_lat = float(geo["lat"]) if geo.get("lat") is not None else None
        except (TypeError, ValueError):
            d_lat = None
        try:
            d_lng = float(geo["lng"]) if geo.get("lng") is not None else None
        except (TypeError, ValueError):
            d_lng = None
        try:
            d_distance = float(geo["distance_km"]) if geo.get("distance_km") is not None else None
        except (TypeError, ValueError):
            d_distance = None
        d_reason = str(geo.get("reason") or "")[:300]
        created_at = now_vn(now)
        date_key = datetime.fromisoformat(created_at).astimezone(VN_TZ).strftime("%Y%m%d")
        prefix = f"WR-{date_key}-"
        token = secrets.token_urlsafe(24)
        driver_token = secrets.token_urlsafe(18)

        with self._lock:
            conn = self._db()
            with conn:
                row = conn.execute(
                    "SELECT order_id FROM orders WHERE order_id LIKE ? ORDER BY order_id DESC LIMIT 1",
                    (prefix + "%",),
                ).fetchone()
                seq = 1
                if row is not None:
                    try:
                        seq = int(str(row["order_id"]).rsplit("-", 1)[-1]) + 1
                    except ValueError:
                        seq = 1
                order_id = f"{prefix}{seq:03d}"
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_id, token, driver_token, customer_name, phone, order_type, visit_time, scheduled_for,
                        address, address_detail, payment_method, bank_account_type, note, photo_data_url,
                        handoff_type, room_number,
                        session_id, items_json, subtotal_vnd, delivery_fee_vnd, delivery_lat, delivery_lng,
                        delivery_distance_km, delivery_fee_reason, total_vnd, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        order_id,
                        token,
                        driver_token,
                        validated["customer_name"],
                        validated["phone"],
                        order_type,
                        visit_time,
                        scheduled_for,
                        validated["address"],
                        address_detail,
                        validated["payment_method"],
                        validated.get("bank_account_type") or "",
                        validated.get("note") or "",
                        validated.get("photo_data_url") or "",
                        handoff_type,
                        room_number,
                        validated.get("session_id") or "",
                        json.dumps(validated["items"], ensure_ascii=False),
                        subtotal,
                        fee,
                        d_lat,
                        d_lng,
                        d_distance,
                        d_reason,
                        total,
                        created_at,
                        created_at,
                    ),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at) VALUES (?, 'pending', ?)",
                    (order_id, created_at),
                )
            order = self._fetch(conn, order_id)
        assert order is not None
        return order, token

    # -- 조회 ---------------------------------------------------------------

    def _row_to_order(self, conn: sqlite3.Connection, row: sqlite3.Row, *, now: datetime | None = None) -> dict:
        arrival_photos = load_driver_arrival_photos(row)
        arrival_photo_first = arrival_photos[0] if arrival_photos else ""
        events = conn.execute(
            "SELECT status, at, label, note FROM order_events WHERE order_id = ? ORDER BY id ASC",
            (row["order_id"],),
        ).fetchall()
        status = row["status"]
        order_type = ((row["order_type"] or ORDER_TYPE_DELIVERY) if "order_type" in row.keys() else ORDER_TYPE_DELIVERY)
        if order_type not in ORDER_TYPE_LABELS:
            order_type = ORDER_TYPE_DELIVERY
        visit_time = (row["visit_time"] or "") if "visit_time" in row.keys() else ""
        scheduled_for = (row["scheduled_for"] or "") if "scheduled_for" in row.keys() else ""
        handoff_type = (row["handoff_type"] or "") if "handoff_type" in row.keys() else ""
        if handoff_type not in HANDOFF_TYPE_LABELS:
            handoff_type = ""
        room_number = ((row["room_number"] or "") if "room_number" in row.keys() else "") if handoff_type == HANDOFF_TYPE_LEAVE else ""
        address_detail = ((row["address_detail"] or "") if "address_detail" in row.keys() else "") if order_type != ORDER_TYPE_PICKUP else ""
        try:
            items = json.loads(row["items_json"] or "[]")
        except json.JSONDecodeError:
            items = []
        history: list[dict[str, Any]] = []
        for e in events:
            entry: dict[str, Any] = {
                "status": e["status"],
                "label": (e["label"] or "") if "label" in e.keys() else "",
                "at": e["at"],
            }
            if not entry["label"]:
                entry["label"] = status_label(e["status"], order_type)
            if "note" in e.keys() and e["note"]:
                entry["note"] = e["note"]
            history.append(entry)
        original_total = row["original_total_vnd"] if "original_total_vnd" in row.keys() else None
        arrived_at = (row["driver_arrived_at"] or "") if "driver_arrived_at" in row.keys() else ""
        ack_at = (row["customer_arrival_ack_at"] or "") if "customer_arrival_ack_at" in row.keys() else ""
        arrival_elapsed_seconds, arrival_unanswered_5m = arrival_answer_state(
            arrived_at, ack_at, status, now=now, handoff_type=handoff_type
        )
        arrival_unanswered_10m = bool(
            arrival_unanswered_5m
            and arrival_elapsed_seconds is not None
            and arrival_elapsed_seconds >= ARRIVAL_UNANSWERED_10M_SECONDS
        )
        arrival_notice_5m_sent = bool(row["arrival_notice_5m_sent"]) if "arrival_notice_5m_sent" in row.keys() else False
        arrival_ping_7m_sent = bool(row["arrival_ping_7m_sent"]) if "arrival_ping_7m_sent" in row.keys() else False
        arrival_notice_10m_sent = bool(row["arrival_notice_10m_sent"]) if "arrival_notice_10m_sent" in row.keys() else False
        cancel_reason_value = (row["cancel_reason"] or "") if "cancel_reason" in row.keys() else ""
        # 도착 후 10분 무응답으로 자동 취소된 주문 — /admin 카드 빨간 배지용
        arrival_auto_cancelled = bool(
            status == "cancelled"
            and arrival_notice_10m_sent
            and str(cancel_reason_value).strip() == ARRIVAL_AUTO_CANCEL_REASON
        )
        return {
            "order_id": row["order_id"],
            "customer_name": row["customer_name"],
            "phone": row["phone"],
            "order_type": order_type,
            "order_type_label": ORDER_TYPE_LABELS.get(order_type, order_type),
            "visit_time": visit_time,
            "scheduled_for": scheduled_for,
            "address": row["address"],
            "address_detail": address_detail,
            "payment_method": row["payment_method"],
            "payment_label": PAYMENT_METHODS.get(row["payment_method"], row["payment_method"]),
            "bank_account_type": (
                (row["bank_account_type"] or "") if "bank_account_type" in row.keys() else ""
            ),
            "bank_account_type_label": BANK_ACCOUNT_TYPE_LABELS.get(
                ((row["bank_account_type"] or "") if "bank_account_type" in row.keys() else ""), ""
            ),
            "handoff_type": handoff_type,
            "handoff_type_label": HANDOFF_TYPE_LABELS.get(handoff_type, ""),
            "room_number": room_number,
            "note": row["note"] or "",
            "photo_data_url": row["photo_data_url"] or "",
            "session_id": (row["session_id"] or "") if "session_id" in row.keys() else "",
            "items": items,
            "subtotal_vnd": int(row["subtotal_vnd"]),
            "delivery_fee_vnd": int(row["delivery_fee_vnd"]),
            "delivery_lat": row["delivery_lat"],
            "delivery_lng": row["delivery_lng"],
            "delivery_distance_km": row["delivery_distance_km"],
            "delivery_fee_reason": row["delivery_fee_reason"] or "",
            "total_vnd": int(row["total_vnd"]),
            "original_total_vnd": int(original_total) if original_total is not None else None,
            "amount_adjustment_reason": (row["amount_adjustment_reason"] or "") if "amount_adjustment_reason" in row.keys() else "",
            "added_note": (row["added_note"] or "") if "added_note" in row.keys() else "",
            "add_items_grace_until": (
                (row["add_items_grace_until"] or "") if "add_items_grace_until" in row.keys() else ""
            ),
            "add_items_closed": bool(row["add_items_closed"]) if "add_items_closed" in row.keys() else False,
            "status": status,
            "status_label": status_label(status, order_type),
            "driver_token": (row["driver_token"] or "") if "driver_token" in row.keys() else "",
            "driver_lat": row["driver_lat"] if "driver_lat" in row.keys() else None,
            "driver_lng": row["driver_lng"] if "driver_lng" in row.keys() else None,
            "driver_updated_at": (row["driver_updated_at"] or "") if "driver_updated_at" in row.keys() else "",
            "driver_arrived_at": (row["driver_arrived_at"] or "") if "driver_arrived_at" in row.keys() else "",
            "driver_arrival_photo_data_url": arrival_photo_first,
            "driver_arrival_photo_at": (
                (row["driver_arrival_photo_at"] or "") if "driver_arrival_photo_at" in row.keys() else ""
            ),
            # 📷 기사 도착 위치 사진 목록 (최대 2장) — driver_arrival_photo_data_url 은 그중 첫 번째 사진
            "driver_arrival_photos": arrival_photos,
            "customer_arrival_ack_at": (
                (row["customer_arrival_ack_at"] or "") if "customer_arrival_ack_at" in row.keys() else ""
            ),
            "arrival_location_status": (
                (row["arrival_location_status"] or "") if "arrival_location_status" in row.keys() else ""
            ),
            "arrival_location_responded_at": (
                (row["arrival_location_responded_at"] or "")
                if "arrival_location_responded_at" in row.keys()
                else ""
            ),
            # 🔁 도착 회차 — 기사 도착마다 +1 (오도착 후 재도착하면 2, 3…). 손님 화면 팝업·알림 구분 키
            "arrival_round": (
                int(row["arrival_round"] or 0) if "arrival_round" in row.keys() else 0
            ),
            "arrival_elapsed_seconds": arrival_elapsed_seconds,
            "arrival_unanswered_5m": arrival_unanswered_5m,
            "arrival_unanswered_10m": arrival_unanswered_10m,
            "arrival_auto_cancelled": arrival_auto_cancelled,
            "arrival_notice_5m_sent": arrival_notice_5m_sent,
            "arrival_ping_7m_sent": arrival_ping_7m_sent,
            "arrival_notice_10m_sent": arrival_notice_10m_sent,
            "manual_arrival_ping_at": (
                (row["manual_arrival_ping_at"] or "") if "manual_arrival_ping_at" in row.keys() else ""
            ),
            "manual_arrival_ping_count": (
                int(row["manual_arrival_ping_count"] or 0) if "manual_arrival_ping_count" in row.keys() else 0
            ),
            "cancel_reason": (row["cancel_reason"] or "") if "cancel_reason" in row.keys() else "",
            "arrival_chat_notice_sent": (
                bool(row["arrival_chat_notice_sent"]) if "arrival_chat_notice_sent" in row.keys() else False
            ),
            "thanks_notice_sent": bool(row["thanks_notice_sent"]) if "thanks_notice_sent" in row.keys() else False,
            "preparing_notice_sent": (
                bool(row["preparing_notice_sent"]) if "preparing_notice_sent" in row.keys() else False
            ),
            "delivering_notice_sent": (
                bool(row["delivering_notice_sent"]) if "delivering_notice_sent" in row.keys() else False
            ),
            "ready_for_pickup_notice_sent": (
                bool(row["ready_for_pickup_notice_sent"])
                if "ready_for_pickup_notice_sent" in row.keys()
                else False
            ),
            "eta_minutes": (
                int(row["eta_minutes"])
                if "eta_minutes" in row.keys() and row["eta_minutes"] is not None
                else None
            ),
            "driver_plate": (row["driver_plate"] or "") if "driver_plate" in row.keys() else "",
            "departed_at": (row["departed_at"] or "") if "departed_at" in row.keys() else "",
            "tracking_url": (row["tracking_url"] or "") if "tracking_url" in row.keys() else "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "history": history,
        }

    def _fetch(self, conn: sqlite3.Connection, order_id: str, *, now: datetime | None = None) -> dict | None:
        row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return self._row_to_order(conn, row, now=now) if row is not None else None

    def get_order(self, order_id: str, token: str | None = None) -> dict | None:
        """주문 조회. token 이 주어지면(빈 문자열 포함) 토큰도 일치해야 돌려준다."""
        order_id = str(order_id or "").strip()
        if not order_id:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                return None
            if token is not None:
                provided = str(token or "").encode("utf-8")
                expected = str(row["token"]).encode("utf-8")
                if not hmac.compare_digest(provided, expected):
                    return None
            return self._row_to_order(conn, row)

    def ensure_driver_token(self, order_id: str) -> str:
        """기사 위치 공유 토큰이 비어 있는 주문(구 주문)에 토큰을 만들어 돌려준다."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT order_id, driver_token FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            token = (row["driver_token"] or "").strip()
            if token:
                return token
            token = secrets.token_urlsafe(18)
            with conn:
                conn.execute("UPDATE orders SET driver_token = ? WHERE order_id = ?", (token, order_id))
            return token

    def get_order_for_driver(self, order_id: str, driver_token: Any) -> dict:
        """기사님 화면용 주문 조회 — driver_token 이 일치해야만 돌려준다 (없음 404 · 불일치 403)."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            expected = (row["driver_token"] or "").strip()
            provided = driver_token.strip() if isinstance(driver_token, str) else ""
            if not expected or not provided or not hmac.compare_digest(
                provided.encode("utf-8"), expected.encode("utf-8")
            ):
                raise OrderError(
                    "기사님 위치 공유 링크가 올바르지 않습니다.",
                    code="invalid_driver_token",
                    status_code=403,
                )
            return self._row_to_order(conn, row)

    def update_driver_location(
        self,
        order_id: str,
        driver_token: Any,
        lat: Any,
        lng: Any,
        *,
        now: datetime | None = None,
    ) -> dict:
        """기사님 실시간 위치를 저장한다.

        - driver_token 불일치 → 403 invalid_driver_token
        - completed / cancelled 주문 → 409 "이미 완료되거나 취소된 주문입니다"
        - 좌표 범위(위도 -90~90, 경도 -180~180) 밖 → 400 invalid_coordinates
        """
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            expected = (row["driver_token"] or "").strip()
            provided = driver_token.strip() if isinstance(driver_token, str) else ""
            if not expected or not provided or not hmac.compare_digest(
                provided.encode("utf-8"), expected.encode("utf-8")
            ):
                raise OrderError(
                    "기사님 위치 공유 링크가 올바르지 않습니다.",
                    code="invalid_driver_token",
                    status_code=403,
                )
            status = row["status"]
            if status in ("completed", "cancelled"):
                raise OrderError(
                    "이미 완료되거나 취소된 주문입니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            flat, flng = _clean_coords(lat, lng)
            at = now_vn(now)
            with conn:
                conn.execute(
                    "UPDATE orders SET driver_lat = ?, driver_lng = ?, driver_updated_at = ? WHERE order_id = ?",
                    (flat, flng, at, order_id),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated

    # -- 🛵 배달기사 도착 · 위치 사진 · 완료 -------------------------------

    def _require_driver_order(self, conn: sqlite3.Connection, order_id: str, driver_token: Any) -> sqlite3.Row:
        """기사 토큰 검증 후 주문 행을 돌려준다 (없음 404 · 불일치 403)."""
        row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if row is None:
            raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
        expected = (row["driver_token"] or "").strip()
        provided = driver_token.strip() if isinstance(driver_token, str) else ""
        if not expected or not provided or not hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        ):
            raise OrderError(
                "기사님 위치 공유 링크가 올바르지 않습니다.",
                code="invalid_driver_token",
                status_code=403,
            )
        return row

    def _record_arrival(
        self, conn: sqlite3.Connection, order_id: str, status: str, at: str, *, redo_after_wrong: bool
    ) -> None:
        """🛵 도착 기록 1회 — 새 도착이면 회차+1, 오도착 뒤 재도착이면 확인 상태를 pending 으로 되돌린다.

        - 일반 도착: driver_arrived_at·arrival_round 갱신 + '배달기사 도착' 이력 1건
        - 오도착('주문 장소가 아니에요') 뒤 재도착: 새 도착 시각·회차로 갱신 + 이전 wrong 응답
          (arrival_location_status·arrival_location_responded_at·customer_arrival_ack_at)과
          지난 회차의 알림·에스컬레이션 플래그를 초기화해 손님 확인 대기(pending)로 되돌린다.
          → 손님 /chat 에 새 사진 + '주문장소가 맞습니다 / 주문 장소가 아니에요' 버튼·팝업이 다시 뜬다.
        """
        if redo_after_wrong:
            conn.execute(
                """
                UPDATE orders
                   SET driver_arrived_at = ?, arrival_location_status = '',
                       arrival_location_responded_at = '', customer_arrival_ack_at = '',
                       arrival_chat_notice_sent = 0, arrival_notice_5m_sent = 0,
                       arrival_ping_7m_sent = 0, arrival_notice_10m_sent = 0,
                       arrival_round = COALESCE(arrival_round, 0) + 1, updated_at = ?
                 WHERE order_id = ?
                """,
                (at, at, order_id),
            )
            conn.execute(
                "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                (order_id, status, at, DRIVER_ARRIVED_EVENT_LABEL, DRIVER_REARRIVED_EVENT_NOTE),
            )
        else:
            conn.execute(
                "UPDATE orders SET driver_arrived_at = ?, arrival_round = COALESCE(arrival_round, 0) + 1, "
                "updated_at = ? WHERE order_id = ?",
                (at, at, order_id),
            )
            conn.execute(
                "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                (order_id, status, at, DRIVER_ARRIVED_EVENT_LABEL, ""),
            )

    def mark_driver_arrived(
        self, order_id: str, driver_token: Any, *, now: datetime | None = None
    ) -> tuple[dict, bool]:
        """기사가 '배달기사 도착했습니다'를 누름 — 도착 시각 기록 + 이력 1건.

        - driver_token 불일치 → 403 invalid_driver_token · 없는 주문 404
        - completed / cancelled 주문 → 409 invalid_status_transition
        - 이미 도착 기록이 있으면 changed=False (중복 이력·중복 알림 없음)
        - 🔁 단, 손님이 '주문 장소가 아니에요'(wrong)를 눌러 도착 사진이 자동 삭제된 뒤에는
          새 사진을 찍고 다시 누를 수 있다 — 새 도착 시각·회차로 갱신하고 손님 확인 대기로 되돌린다.
        """
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = self._require_driver_order(conn, order_id, driver_token)
            status = row["status"]
            if status in ("completed", "cancelled"):
                raise OrderError(
                    "이미 완료되거나 취소된 주문입니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            prev_arrived = (row["driver_arrived_at"] or "").strip()
            prev_loc = (
                (row["arrival_location_status"] or "").strip()
                if "arrival_location_status" in row.keys()
                else ""
            )
            redo_after_wrong = bool(prev_arrived) and prev_loc == ARRIVAL_LOCATION_WRONG
            if prev_arrived and not redo_after_wrong:
                return self._row_to_order(conn, row), False
            at = now_vn(now)
            with conn:
                self._record_arrival(conn, order_id, status, at, redo_after_wrong=redo_after_wrong)
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated, True

    def mark_driver_arrived_by_admin(
        self, order_id: str, *, now: datetime | None = None
    ) -> tuple[dict, bool]:
        """🛵 사장님(관리자)이 /chat 주문 진행 카드에서 '배달 도착'을 누름 — 기사 도착과 같은 기록·이력.

        - 관리자 세션 인증은 server.py 라우트(_admin_authed)에서 확인한다.
        - 없는 주문 404 not_found · completed / cancelled 주문 409 invalid_status_transition
        - 이미 도착 기록이 있으면 changed=False (중복 이력·중복 알림 없음)
        - 🔁 오도착('주문 장소가 아니에요') 뒤에는 기사 도착과 같은 재도착 규칙을 따른다.
        """
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            status = row["status"]
            if status in ("completed", "cancelled"):
                raise OrderError(
                    "이미 완료되거나 취소된 주문입니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            prev_arrived = (row["driver_arrived_at"] or "").strip()
            prev_loc = (
                (row["arrival_location_status"] or "").strip()
                if "arrival_location_status" in row.keys()
                else ""
            )
            redo_after_wrong = bool(prev_arrived) and prev_loc == ARRIVAL_LOCATION_WRONG
            if prev_arrived and not redo_after_wrong:
                return self._row_to_order(conn, row), False
            at = now_vn(now)
            with conn:
                self._record_arrival(conn, order_id, status, at, redo_after_wrong=redo_after_wrong)
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated, True

    def save_driver_arrival_photo(
        self, order_id: str, driver_token: Any, photo_data_url: Any, *, now: datetime | None = None
    ) -> dict:
        """기사가 찍은 도착 위치 사진(data URL)을 저장한다 — 최대 2장까지 차례대로 추가된다.

        - 첫 사진은 driver_arrival_photo_data_url(기존 단일 사진 호환 필드)에도 저장된다
        - 두 번째 사진은 첫 번째 사진을 덮어쓰지 않고 driver_arrival_photos_json 목록에 이어 붙인다
        - 이미 2장이면 409 photo_limit — 화면에서 삭제(✕) 후 다시 찍는다
        """
        order_id = str(order_id or "").strip()
        try:
            clean = _clean_photo_data_url(photo_data_url)
        except OrderError:
            raise
        if not clean:
            raise OrderError("도착 위치 사진이 필요합니다.", code="invalid_photo", status_code=400)
        with self._lock:
            conn = self._db()
            row = self._require_driver_order(conn, order_id, driver_token)
            status = row["status"]
            if status in ("completed", "cancelled"):
                raise OrderError(
                    "이미 완료되거나 취소된 주문입니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            photos = load_driver_arrival_photos(row)
            if len(photos) >= MAX_DRIVER_ARRIVAL_PHOTOS:
                raise OrderError(
                    DRIVER_ARRIVAL_PHOTOS_LIMIT_MESSAGE,
                    code="photo_limit",
                    status_code=409,
                )
            photos = photos + [clean]
            first = photos[0]
            at = now_vn(now)
            with conn:
                conn.execute(
                    """
                    UPDATE orders
                       SET driver_arrival_photos_json = ?, driver_arrival_photo_data_url = ?,
                           driver_arrival_photo_at = ?, updated_at = ?
                     WHERE order_id = ?
                    """,
                    (json.dumps(photos, ensure_ascii=False), first, at, at, order_id),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                    (order_id, status, at, DRIVER_ARRIVED_PHOTO_EVENT_LABEL, f"{len(photos)}/{MAX_DRIVER_ARRIVAL_PHOTOS}"),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated

    def delete_driver_arrival_photo(
        self, order_id: str, driver_token: Any, index: Any, *, now: datetime | None = None
    ) -> dict:
        """기사가 도착하기 전에 도착 위치 사진 1장을 지우고 다시 찍을 수 있다.

        - index: 0 또는 1 (목록 순서) — 범위 밖이면 404 photo_not_found
        - completed / cancelled → 409 invalid_status_transition
        - 이미 배달기사 도착을 누른 뒤 → 409 photo_locked (손님에게 보여 준 사진은 지우지 않는다)
        """
        order_id = str(order_id or "").strip()
        try:
            idx = int(index)
        except (TypeError, ValueError):
            raise OrderError("삭제할 사진 번호가 올바르지 않습니다.", code="invalid_photo_index", status_code=400) from None
        with self._lock:
            conn = self._db()
            row = self._require_driver_order(conn, order_id, driver_token)
            status = row["status"]
            if status in ("completed", "cancelled"):
                raise OrderError(
                    "이미 완료되거나 취소된 주문입니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            # 🔁 오도착('주문 장소가 아니에요') 후 재촬영 대기 중에는 도착 기록이 있어도 새 사진을 지울 수 있다
            loc_status = (
                (row["arrival_location_status"] or "").strip()
                if "arrival_location_status" in row.keys()
                else ""
            )
            if (row["driver_arrived_at"] or "").strip() and loc_status != ARRIVAL_LOCATION_WRONG:
                raise OrderError(
                    DRIVER_ARRIVAL_PHOTO_LOCKED_MESSAGE,
                    code="photo_locked",
                    status_code=409,
                )
            photos = load_driver_arrival_photos(row)
            if idx < 0 or idx >= len(photos):
                raise OrderError("삭제할 사진을 찾을 수 없습니다.", code="photo_not_found", status_code=404)
            remaining = photos[:idx] + photos[idx + 1:]
            first = remaining[0] if remaining else ""
            photo_at = (row["driver_arrival_photo_at"] or "") if remaining else ""
            at = now_vn(now)
            with conn:
                conn.execute(
                    """
                    UPDATE orders
                       SET driver_arrival_photos_json = ?, driver_arrival_photo_data_url = ?,
                           driver_arrival_photo_at = ?, updated_at = ?
                     WHERE order_id = ?
                    """,
                    (json.dumps(remaining, ensure_ascii=False), first, photo_at, at, order_id),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated

    def complete_by_driver(
        self, order_id: str, driver_token: Any, *, now: datetime | None = None
    ) -> tuple[dict, bool]:
        """기사가 '배달 완료'를 누름 — 주문 상태를 completed(배달 완료)로 바꾸고 이력을 남긴다.

        - driver_token 불일치 → 403 · 없는 주문 404
        - cancelled 주문 → 409 invalid_status_transition
        - 이미 completed 이면 changed=False (중복 완료 처리 없음)
        """
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = self._require_driver_order(conn, order_id, driver_token)
            status = row["status"]
            if status == "completed":
                return self._row_to_order(conn, row), False
            if status == "cancelled":
                raise OrderError(
                    "'취소' 주문은 '배달 완료'(으)로 바꿀 수 없습니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            at = now_vn(now)
            with conn:
                conn.execute(
                    "UPDATE orders SET status = 'completed', updated_at = ? WHERE order_id = ?",
                    (at, order_id),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at) VALUES (?, 'completed', ?)",
                    (order_id, at),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated, True

    # -- 🛵 '배달기사가 도착했습니다.' 채팅 안내 1회 발송 표시 ----------------------

    def mark_arrival_chat_notice_sent(self, order_id: str) -> bool:
        """'배달기사가 도착했습니다.' 채팅 안내를 보낼 차례인지 원자적으로 표시한다 (주문당 처음 1회만 True).

        기사 도착(/api/driver/{id}/arrive) · 사장님 배달 도착(mark-arrived) · 도착 알림(ping-arrival)
        어느 경로로 먼저 도착해도 손님 채팅 세션에는 딱 1번만 기록되도록 주문별 플래그로 막는다.
        """
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            cur = conn.execute(
                "UPDATE orders SET arrival_chat_notice_sent = 1 "
                "WHERE order_id = ? AND COALESCE(arrival_chat_notice_sent, 0) = 0",
                (order_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def reset_arrival_chat_notice_sent(self, order_id: str) -> None:
        """도착 채팅 안내 저장이 실패했을 때 다시 보낼 수 있게 표시를 되돌린다."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("UPDATE orders SET arrival_chat_notice_sent = 0 WHERE order_id = ?", (order_id,))

    # -- 💌 완료 감사 문구 1회 발송 표시 ----------------------------------

    def mark_thanks_notice_sent(self, order_id: str) -> bool:
        """완료 감사 문구를 채팅 세션에 보낼 차례인지 원자적으로 표시한다 (처음 1회만 True)."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            cur = conn.execute(
                "UPDATE orders SET thanks_notice_sent = 1 WHERE order_id = ? AND COALESCE(thanks_notice_sent, 0) = 0",
                (order_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def reset_thanks_notice_sent(self, order_id: str) -> None:
        """감사 문구 저장이 실패했을 때 다시 보낼 수 있게 표시를 되돌린다."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("UPDATE orders SET thanks_notice_sent = 0 WHERE order_id = ?", (order_id,))

    # -- 📦 준비 중 안내 1회 발송 표시 --------------------------------------

    def mark_preparing_notice_sent(self, order_id: str) -> bool:
        """'준비 중' 안내를 채팅 세션에 보낼 차례인지 원자적으로 표시한다 (처음 1회만 True)."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            cur = conn.execute(
                "UPDATE orders SET preparing_notice_sent = 1 WHERE order_id = ? AND COALESCE(preparing_notice_sent, 0) = 0",
                (order_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def reset_preparing_notice_sent(self, order_id: str) -> None:
        """준비 중 안내 저장이 실패했을 때 다시 보낼 수 있게 표시를 되돌린다."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("UPDATE orders SET preparing_notice_sent = 0 WHERE order_id = ?", (order_id,))

    # -- 🛵 배달 출발 안내 1회 발송 표시 --------------------------------------

    def mark_delivering_notice_sent(self, order_id: str) -> bool:
        """'배달 출발' 안내를 채팅 세션에 보낼 차례인지 원자적으로 표시한다 (처음 1회만 True)."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            cur = conn.execute(
                "UPDATE orders SET delivering_notice_sent = 1 WHERE order_id = ? AND COALESCE(delivering_notice_sent, 0) = 0",
                (order_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def reset_delivering_notice_sent(self, order_id: str) -> None:
        """배달 출발 안내 저장이 실패했을 때 다시 보낼 수 있게 표시를 되돌린다."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("UPDATE orders SET delivering_notice_sent = 0 WHERE order_id = ?", (order_id,))

    # -- 📦 포장 완료 안내 1회 발송 표시 --------------------------------------

    def mark_ready_for_pickup_notice_sent(self, order_id: str) -> bool:
        """'포장 완료' 안내를 채팅 세션에 보낼 차례인지 원자적으로 표시한다 (처음 1회만 True)."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            cur = conn.execute(
                "UPDATE orders SET ready_for_pickup_notice_sent = 1 WHERE order_id = ? AND COALESCE(ready_for_pickup_notice_sent, 0) = 0",
                (order_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def reset_ready_for_pickup_notice_sent(self, order_id: str) -> None:
        """포장 완료 안내 저장이 실패했을 때 다시 보낼 수 있게 표시를 되돌린다."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("UPDATE orders SET ready_for_pickup_notice_sent = 0 WHERE order_id = ?", (order_id,))

    # -- 📋 내 주문 찾기 (전화번호 조회) ------------------------------------

    def find_order_by_phone(
        self,
        phone: Any,
        *,
        within_hours: int = LOOKUP_RECENT_COMPLETED_HOURS,
        now: datetime | None = None,
    ) -> tuple[dict, str] | None:
        """전화번호(정규화 비교)로 '내 주문 찾기' — (주문 dict, order_token)을 돌려준다.

        - 입력한 정확한 전화번호(숫자·+84/+82 변형 포함)가 일치하는 주문만 돌려준다.
        - 진행 중(pending·preparing·delivering·ready_for_pickup) 주문을 가장 최근 것부터 우선한다.
        - 진행 중 주문이 없으면 최근 within_hours 시간 안에 완료된 주문 중 가장 최근 것 1건.
        - 취소된 주문은 돌려주지 않는다.
        """
        key = normalize_phone_key(phone)
        if len(key) < 8:
            return None
        current = now or datetime.now(VN_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=VN_TZ)
        cutoff = current.astimezone(VN_TZ) - timedelta(hours=max(1, int(within_hours)))
        with self._lock:
            conn = self._db()
            rows = conn.execute("SELECT * FROM orders ORDER BY seq DESC LIMIT 2000").fetchall()
            active: tuple[dict, str] | None = None
            recent_completed: tuple[dict, str] | None = None
            for row in rows:
                if normalize_phone_key(row["phone"]) != key:
                    continue
                status = row["status"]
                if status in ACTIVE_ORDER_STATUSES:
                    active = (self._row_to_order(conn, row, now=now), str(row["token"]))
                    break
                if status == "completed" and recent_completed is None:
                    done_at = _parse_iso_dt(row["updated_at"]) or _parse_iso_dt(row["created_at"])
                    if done_at is not None and done_at >= cutoff:
                        recent_completed = (self._row_to_order(conn, row, now=now), str(row["token"]))
            return active or recent_completed

    def previous_orders_for(self, order_id: str, *, limit: int | None = None, now: datetime | None = None) -> list[dict]:
        """🔁 재주문 손님의 이전 주문 목록 — 이 주문보다 먼저 접수된 같은 손님 주문만, 최신순.

        - 같은 손님 기준: 이름(normalize_name)과 전화번호(normalize_phone_key)가 **둘 다** 같은 주문.
        - 자기 자신과 이 주문보다 나중에 접수된 주문은 제외한다.
        - limit 이 있으면 최신순 앞에서 그 개수만큼만 돌려준다(예: limit=1 → 바로 직전 주문 1건).
        - 없는 주문이면 OrderError(404 not_found).
        """
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT seq, customer_name, phone FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            key = customer_identity_key(row["customer_name"], row["phone"])
            if key == ("", ""):
                return []
            rows = conn.execute("SELECT * FROM orders WHERE seq < ? ORDER BY seq DESC", (row["seq"],)).fetchall()
            matched = [
                self._row_to_order(conn, r, now=now)
                for r in rows
                if customer_identity_key(r["customer_name"], r["phone"]) == key
            ]
            if limit is not None:
                return matched[: max(0, int(limit))]
            return matched

    def previous_order_count(self, order_id: str) -> int:
        """🔁 이 주문보다 먼저 접수된 같은 손님(이름+전화번호 동일) 주문 수 — 자기 자신 제외."""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT seq, customer_name, phone FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                return 0
            key = customer_identity_key(row["customer_name"], row["phone"])
            if key == ("", ""):
                return 0
            rows = conn.execute(
                "SELECT customer_name, phone FROM orders WHERE seq < ?", (row["seq"],)
            ).fetchall()
            return sum(1 for r in rows if customer_identity_key(r["customer_name"], r["phone"]) == key)

    def previous_order_counts(self, order_ids: list[str]) -> dict[str, int]:
        """관리자 주문 목록용 — 주문별 이전 주문 수를 한 번의 전체 스캔으로 계산한다."""
        wanted = {str(oid) for oid in (order_ids or []) if oid}
        if not wanted:
            return {}
        counts: dict[str, int] = {}
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT seq, order_id, customer_name, phone FROM orders ORDER BY seq ASC"
            ).fetchall()
            seen: dict[tuple[str, str], int] = {}
            for r in rows:
                key = customer_identity_key(r["customer_name"], r["phone"])
                if r["order_id"] in wanted:
                    counts[str(r["order_id"])] = seen.get(key, 0) if key != ("", "") else 0
                if key != ("", ""):
                    seen[key] = seen.get(key, 0) + 1
        return counts

    def search_orders(self, query: Any, *, limit: int = 100) -> list[dict]:
        """🔍 사장님 주문판 주문 내역 검색 — 손님 이름(부분 일치, casefold·공백 정리) 또는
        전화번호(정규화 일치 · 숫자만 부분 일치)로 모든 상태의 주문을 최신순으로 찾는다.

        - 이름과 전화번호 중 하나라도 맞으면 포함한다 (재주문 배지의 '이름+전화번호 둘 다' 규칙과는 별개).
        - 최대 limit(기본 100, 상한 100)건 · 빈 검색어는 빈 리스트.
        """
        raw = str(query or "").strip()
        if not raw:
            return []
        name_key = normalize_name(raw)
        phone_key = normalize_phone_key(raw)
        digits = re.sub(r"\D", "", raw)
        try:
            max_rows = max(1, min(int(limit or 100), 100))
        except (TypeError, ValueError):
            max_rows = 100
        with self._lock:
            conn = self._db()
            rows = conn.execute("SELECT * FROM orders ORDER BY seq DESC").fetchall()
            found: list[dict] = []
            for row in rows:
                matched = bool(name_key) and name_key in normalize_name(row["customer_name"])
                if not matched:
                    row_phone_key = normalize_phone_key(row["phone"])
                    if phone_key and row_phone_key == phone_key:
                        matched = True
                    elif digits and len(digits) >= 2 and digits in row_phone_key:
                        matched = True
                if matched:
                    found.append(self._row_to_order(conn, row))
                    if len(found) >= max_rows:
                        break
            return found

    # -- 👋 기사 도착 확인 (손님 응답) ----------------------------------------

    def ack_arrival(
        self,
        order_id: str,
        token: Any,
        choice: Any = ARRIVAL_LOCATION_CONFIRMED,
        *,
        now: datetime | None = None,
    ) -> tuple[dict, bool]:
        """📍 손님 도착 위치 확인 — '주문장소가 맞습니다'(confirmed) / '주문 장소가 아니에요'(wrong).

        - choice 를 생략하면(기존 호출) 'confirmed' 로 처리한다.
        - 두 선택 모두 손님이 응답한 것이므로 customer_arrival_ack_at 을 기록한다 (10분 무응답 자동 취소 방지).
        - arrival_location_status · arrival_location_responded_at 저장 + 이력 1건.
        - 선택을 바꾸면(confirmed ↔ wrong) 상태·시각을 갱신하고 이력을 1건 남긴다.
        - 🗑 '주문 장소가 아니에요'(wrong) 를 누르면 틀린 위치의 도착 사진을 즉시 자동 삭제한다
          (driver_arrival_photos_json = '[]' · driver_arrival_photo_data_url · driver_arrival_photo_at 비움).
          안내 문구·wrong 응답 기록·이력은 그대로 유지하고, 기사가 새 사진을 찍어 다시 도착을 누르면
          재도착(새 도착 시각·회차)으로 확인 대기 상태가 된다.
        - token 은 주문 생성 시 받은 order_token 과 일치해야 한다 (없거나 틀리면 404).
        - 아직 기사 도착 기록이 없는 주문 → 409 arrival_not_recorded
        - 같은 선택을 다시 눌렀으면 changed=False (중복 이력 없음)
        """
        order_id = str(order_id or "").strip()
        choice_value = normalize_arrival_location_choice(choice)
        provided = str(token or "").encode("utf-8")
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            expected = str(row["token"]).encode("utf-8")
            if not hmac.compare_digest(provided, expected):
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            if not (row["driver_arrived_at"] or "").strip():
                raise OrderError(
                    "아직 배달기사님이 도착하지 않았습니다.",
                    code="arrival_not_recorded",
                    status_code=409,
                )
            keys = set(row.keys())
            prev_ack = (row["customer_arrival_ack_at"] or "").strip()
            prev_status = (row["arrival_location_status"] or "").strip() if "arrival_location_status" in keys else ""
            prev_responded = (
                (row["arrival_location_responded_at"] or "").strip()
                if "arrival_location_responded_at" in keys
                else ""
            )
            if prev_ack and prev_status == choice_value and prev_responded:
                # 🗑 이미 오도착 상태여도 그 사이 새로 올라온 도착 사진이 있으면 자동 삭제한다
                if choice_value == ARRIVAL_LOCATION_WRONG and load_driver_arrival_photos(row):
                    at_now = now_vn(now)
                    self._clear_arrival_photos_for_wrong(conn, row, order_id, at_now)
                    return self._fetch(conn, order_id, now=now), False
                return self._row_to_order(conn, row, now=now), False
            at = now_vn(now)
            event_label = (
                CUSTOMER_ARRIVAL_ACK_EVENT_LABEL
                if choice_value == ARRIVAL_LOCATION_CONFIRMED
                else ARRIVAL_LOCATION_WRONG_EVENT_LABEL
            )
            with conn:
                if choice_value == ARRIVAL_LOCATION_WRONG:
                    # 🗑 오도착 — 틀린 위치의 도착 사진을 즉시 자동 삭제 (파일이 아니라 DB data URL 이라 행 비우기)
                    self._clear_arrival_photos_for_wrong(conn, row, order_id, at)
                if prev_ack:
                    conn.execute(
                        "UPDATE orders SET arrival_location_status = ?, arrival_location_responded_at = ?, updated_at = ? "
                        "WHERE order_id = ?",
                        (choice_value, at, at, order_id),
                    )
                else:
                    conn.execute(
                        "UPDATE orders SET customer_arrival_ack_at = ?, arrival_location_status = ?, "
                        "arrival_location_responded_at = ?, updated_at = ? WHERE order_id = ?",
                        (at, choice_value, at, at, order_id),
                    )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                    (order_id, row["status"], at, event_label, ""),
                )
            updated = self._fetch(conn, order_id, now=now)
        assert updated is not None
        return updated, True

    def _clear_arrival_photos_for_wrong(
        self, conn: sqlite3.Connection, row: sqlite3.Row, order_id: str, at: str
    ) -> None:
        """🗑 오도착('주문 장소가 아니에요') — 도착 위치 사진을 저장소에서 즉시 삭제한다.

        도착 사진은 디스크 파일이 아니라 orders 행의 data URL(JSON 목록·호환 단일 열)로만 저장되므로
        목록을 '[]' 로, 호환 단일 열·촬영 시각을 빈 값으로 지우면 어떤 API 응답에도 사진이 남지 않는다.
        주문 상태·도착 기록·wrong 응답·안내 문구는 건드리지 않고, 사진 삭제 이력 1건만 남긴다.
        """
        deleted_count = len(load_driver_arrival_photos(row))
        with conn:
            conn.execute(
                """
                UPDATE orders
                   SET driver_arrival_photos_json = '[]',
                       driver_arrival_photo_data_url = '',
                       driver_arrival_photo_at = '',
                       updated_at = ?
                 WHERE order_id = ?
                """,
                (at, order_id),
            )
            conn.execute(
                "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                (
                    order_id,
                    row["status"],
                    at,
                    ARRIVAL_LOCATION_WRONG_PHOTO_DELETED_EVENT_LABEL,
                    f"{deleted_count}장",
                ),
            )

    def ack_arrival_by_session(self, session_id: Any, *, now: datetime | None = None) -> dict | None:
        """손님이 /chat 에서 기사 도착 후 메시지를 보내면 응답으로 인정해 도착 확인 시각을 기록한다."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT * FROM orders WHERE session_id = ? ORDER BY seq DESC LIMIT 20", (sid,)
            ).fetchall()
            for row in rows:
                if str(row["status"]) in ("completed", "cancelled"):
                    continue
                if not (row["driver_arrived_at"] or "").strip():
                    continue
                if (row["customer_arrival_ack_at"] or "").strip():
                    continue
                at = now_vn(now)
                with conn:
                    conn.execute(
                        "UPDATE orders SET customer_arrival_ack_at = ?, updated_at = ? WHERE order_id = ?",
                        (at, at, row["order_id"]),
                    )
                    conn.execute(
                        "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                        (row["order_id"], row["status"], at, CUSTOMER_ARRIVAL_ACK_EVENT_LABEL, ""),
                    )
                return self._fetch(conn, row["order_id"], now=now)
        return None

    # -- 🔔 기사 도착 후 무응답 자동 에스컬레이션 (5분 안내 → 7분 안내 → 10분 취소 예고) ---------

    def pending_arrival_escalation_order_ids(self) -> list[str]:
        """자동 에스컬레이션 확인 대상 — 기사 도착 기록이 있고 손님 확인 전이며 5분/7분/10분 단계가 아직 안 끝난 진행 중 주문."""
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                """
                SELECT order_id FROM orders
                 WHERE TRIM(COALESCE(driver_arrived_at, '')) <> ''
                   AND TRIM(COALESCE(customer_arrival_ack_at, '')) = ''
                   AND COALESCE(handoff_type, '') <> ?
                   AND status NOT IN ('completed', 'cancelled')
                   AND (COALESCE(arrival_notice_5m_sent, 0) = 0
                        OR COALESCE(arrival_ping_7m_sent, 0) = 0
                        OR COALESCE(arrival_notice_10m_sent, 0) = 0)
                 ORDER BY seq DESC
                """,
                (HANDOFF_TYPE_LEAVE,),
            ).fetchall()
            return [str(r["order_id"]) for r in rows]

    def claim_arrival_escalation(self, order_id: str, *, now: datetime | None = None) -> dict | None:
        """기사 도착 후 무응답 3단계(5분 → 7분 → 10분 취소 예고+자동 취소)를 원자적으로 1회씩 선점한다.

        - 5분(>=300초): 알림음 트리거(+1) + 손님 채팅 안내 1회 + Web Push
        - 7분(>=420초): 알림음 트리거(+1) + 손님 채팅 안내 1회 + Web Push
        - 10분(>=600초): 손님 채팅 취소 예고 안내 1회 + 주문을 cancelled(사유: 무응답)로 자동 전환
          (order_events 에 '자동 취소 (10분 무응답)' 기록). 기존 '배달 출발 후 수동 취소 불가' 정책은 그대로 두고
          이 자동 취소만 예외로 한다.
        - 응답 인정(손님 확인·채팅 메시지·완료·취소)이 하나라도 있으면 None.
        - 이미 선점한 단계는 다시 보내지 않는다(중복 폴링 안전).
        반환: {"order": 갱신된 주문, "stages": [{"stage": "5m"|"7m"|"10m", "message": str, "ping": bool}], "ping_count": int, "auto_cancelled": bool} 또는 None
        """
        order_id = str(order_id or "").strip()
        if not order_id:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                return None
            if str(row["status"]) in ("completed", "cancelled"):
                return None
            if not (row["driver_arrived_at"] or "").strip():
                return None
            if (row["customer_arrival_ack_at"] or "").strip():
                return None
            keys = set(row.keys())
            # 📦 맡겨주세요(leave_at_door) — 물건을 문 앞에 두고 갔으므로 5·7·10분 무응답 알림·자동 취소 대상이 아니다
            if "handoff_type" in keys and is_leave_at_door_handoff(row["handoff_type"]):
                return None
            elapsed, unanswered_5m = arrival_answer_state(
                row["driver_arrived_at"],
                row["customer_arrival_ack_at"],
                row["status"],
                now=now,
                handoff_type=row["handoff_type"] if "handoff_type" in keys else "",
            )
            if elapsed is None or not unanswered_5m or elapsed < ARRIVAL_NOTICE_5M_SECONDS:
                return None
            sent5 = bool(row["arrival_notice_5m_sent"]) if "arrival_notice_5m_sent" in keys else False
            ping7 = bool(row["arrival_ping_7m_sent"]) if "arrival_ping_7m_sent" in keys else False
            sent10 = bool(row["arrival_notice_10m_sent"]) if "arrival_notice_10m_sent" in keys else False
            stages: list[dict[str, Any]] = []
            if elapsed >= ARRIVAL_NOTICE_5M_SECONDS and not sent5:
                sent5 = True
                stages.append({"stage": "5m", "message": ARRIVAL_5M_CHAT_MESSAGE, "ping": True})
            if elapsed >= ARRIVAL_PING_7M_SECONDS and not ping7:
                ping7 = True
                stages.append({"stage": "7m", "message": ARRIVAL_7M_CHAT_MESSAGE, "ping": True})
            auto_cancel = False
            if elapsed >= ARRIVAL_NOTICE_10M_SECONDS and not sent10:
                sent10 = True
                auto_cancel = True
                stages.append({"stage": "10m", "message": ARRIVAL_10M_CHAT_MESSAGE, "ping": False})
            if not stages:
                return None
            at = now_vn(now)
            prev_count = int(row["manual_arrival_ping_count"] or 0) if "manual_arrival_ping_count" in keys else 0
            pings = sum(1 for s in stages if s["ping"])
            count = prev_count + pings
            new_status = "cancelled" if auto_cancel else row["status"]
            with conn:
                conn.execute(
                    """
                    UPDATE orders
                       SET arrival_notice_5m_sent = ?, arrival_ping_7m_sent = ?, arrival_notice_10m_sent = ?,
                           manual_arrival_ping_at = ?, manual_arrival_ping_count = ?, updated_at = ?
                     WHERE order_id = ?
                    """,
                    (
                        1 if sent5 else 0,
                        1 if ping7 else 0,
                        1 if sent10 else 0,
                        at if pings else (row["manual_arrival_ping_at"] or ""),
                        count,
                        at,
                        order_id,
                    ),
                )
                if auto_cancel:
                    conn.execute(
                        "UPDATE orders SET status = ?, cancel_reason = ? WHERE order_id = ?",
                        (new_status, ARRIVAL_AUTO_CANCEL_REASON, order_id),
                    )
                labels = {
                    "5m": ARRIVAL_5M_NOTICE_EVENT_LABEL,
                    "7m": ARRIVAL_7M_PING_EVENT_LABEL,
                    "10m": ARRIVAL_AUTO_CANCEL_EVENT_LABEL,
                }
                for s in stages:
                    if s["stage"] == "10m":
                        conn.execute(
                            "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                            (order_id, "cancelled", at, labels["10m"], ARRIVAL_AUTO_CANCEL_REASON),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                            (order_id, new_status, at, labels[s["stage"]], ""),
                        )
            updated = self._fetch(conn, order_id, now=now)
        if updated is None:
            return None
        return {"order": updated, "stages": stages, "ping_count": count, "auto_cancelled": auto_cancel}

    def reset_arrival_escalation(self, order_id: str, stage: str) -> None:
        """채팅 저장 실패 시 해당 단계 발송 플래그를 되돌려 다음 폴링에 다시 보낼 수 있게 한다."""
        columns = {
            "5m": "arrival_notice_5m_sent",
            "7m": "arrival_ping_7m_sent",
            "10m": "arrival_notice_10m_sent",
        }
        column = columns.get(str(stage), "arrival_notice_5m_sent")
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(f"UPDATE orders SET {column} = 0 WHERE order_id = ?", (str(order_id or "").strip(),))

    # -- 🔔 사장님 도착 알림 (손님 /chat 에서 소리·진동으로 울림) -----------------

    def ping_arrival(self, order_id: str, *, now: datetime | None = None) -> tuple[dict, bool]:
        """사장님이 주문판에서 '도착 알림'을 누름 — manual_arrival_ping_at·count 갱신 + 이력 1건.

        손님 /chat 은 주문 폴링에서 manual_arrival_ping_count 가 늘어난 것을 보고
        알림음·진동·카드 내 도착 안내를 띄운다. 누를 때마다 count 가 1씩 늘어 다시 울릴 수 있다.
        - 없는 주문 404
        - completed / cancelled 주문 → 409 invalid_status_transition
        """
        order_id = str(order_id or "").strip()
        if not order_id:
            raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            status = row["status"]
            if status in ("completed", "cancelled"):
                raise OrderError(
                    "이미 완료되거나 취소된 주문입니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            at = now_vn(now)
            prev_count = int(row["manual_arrival_ping_count"] or 0) if "manual_arrival_ping_count" in row.keys() else 0
            count = prev_count + 1
            with conn:
                conn.execute(
                    """
                    UPDATE orders
                       SET manual_arrival_ping_at = ?, manual_arrival_ping_count = ?, updated_at = ?
                     WHERE order_id = ?
                    """,
                    (at, count, at, order_id),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                    (order_id, status, at, MANUAL_ARRIVAL_PING_EVENT_LABEL + f" ({count}회)", ""),
                )
            updated = self._fetch(conn, order_id, now=now)
        assert updated is not None
        return updated, True

    def update_tracking_url(self, order_id: str, tracking_url: Any) -> dict:
        """그랩 등 외부 배달 추적 링크를 저장한다. 빈 문자열이면 삭제."""
        updated, _changed = self.set_tracking_url(order_id, tracking_url)
        return updated

    def set_tracking_url(self, order_id: str, tracking_url: Any) -> tuple[dict, bool]:
        """그랩 등 외부 배달 추적 링크를 저장하고 (주문, 바뀌었는지) 를 돌려준다.

        - 빈 문자열이면 삭제(허용). 같은 링크를 다시 저장하면 changed=False (손님 채팅 중복 안내 방지).
        - 새 링크가 기존과 다르면 changed=True.
        """
        url = clean_tracking_url(tracking_url)
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT order_id, tracking_url FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            previous = str(row["tracking_url"] or "").strip()
            changed = url != previous
            if changed:
                with conn:
                    conn.execute("UPDATE orders SET tracking_url = ? WHERE order_id = ?", (url, order_id))
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated, changed

    def update_driver_plate(
        self, order_id: str, driver_plate: Any, *, now: datetime | None = None
    ) -> tuple[dict, bool]:
        """🛵 이미 '배달 출발'(delivering)한 주문의 기사 오토바이 번호를 설정·변경·해제한다.

        - driver_plate: 앞뒤 공백 정리, 30자 초과·문자열이 아니면 400 invalid_driver_plate, 빈 값은 해제.
        - 없는 주문 404 not_found, 완료·취소 주문 409 invalid_status_transition.
        - 기존 번호와 같으면 (주문, False) — DB·이력·손님 안내 모두 그대로.
        - 다른 번호로 바뀌면 orders.driver_plate 갱신 + order_events 한 줄 기록 후 (주문, True).
          손님 채팅 안내 발송 여부는 호출한 쪽(server)이 driver_plate_chat_notice 로 판단한다.
        """
        plate = clean_driver_plate(driver_plate)
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            current_status = row["status"]
            order_type = ((row["order_type"] or ORDER_TYPE_DELIVERY) if "order_type" in row.keys() else ORDER_TYPE_DELIVERY)
            if order_type not in ORDER_TYPE_LABELS:
                order_type = ORDER_TYPE_DELIVERY
            if current_status in ("completed", "cancelled"):
                raise OrderError(
                    f"'{status_label(current_status, order_type)}' 주문은 기사 오토바이 번호를 변경할 수 없습니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            current_plate = str(row["driver_plate"] or "").strip()
            if plate == current_plate:
                return self._row_to_order(conn, row), False
            at = now_vn(now)
            label = "🛵 기사 번호 변경" if plate else "🛵 기사 번호 해제"
            with conn:
                conn.execute(
                    "UPDATE orders SET driver_plate = ?, updated_at = ? WHERE order_id = ?",
                    (plate, at, order_id),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                    (order_id, current_status, at, label, plate),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated, True

    # -- ➕ 약 추가 (주문 후 10분 이내) ------------------------------------

    def add_items(
        self,
        order_id: str,
        token: Any,
        new_items: list[dict],
        *,
        delivery_fee_vnd: int | None = None,
        delivery: dict | None = None,
        now: datetime | None = None,
    ) -> tuple[dict, dict]:
        """진행 중인 주문에 약을 추가하고 (갱신된 주문, 계산 내역)을 돌려준다.

        - token 은 주문 생성 시 받은 order_token 과 일치해야 한다 (다른 주문에 무단 추가 방지).
        - 주문 시각(created_at) 기준 10분(600초)을 넘으면 409 add_window_expired 로 거부.
        - 접수 대기·준비 중 상태에서만 허용 — 배달 출발·포장 완료·완료·취소 상태면
          10분이 남아 있어도 409 invalid_status_transition 로 거부.
        - 기존 items 뒤에 추가 품목(added=True)을 붙이고 subtotal·delivery_fee·total 을 다시 계산한다.
          delivery: {"reason": str, "distance_km": float|None} — 새 합산 금액 기준 배달비 계산 결과.
        """
        order_id = str(order_id or "").strip()
        provided = str(token or "").encode("utf-8")
        if not isinstance(new_items, list) or not new_items:
            raise OrderError("추가할 약이 없습니다. 상품을 먼저 담아주세요.", code="empty_items")
        added_subtotal = sum(int(it.get("line_total_vnd") or 0) for it in new_items)
        if added_subtotal <= 0:
            raise OrderError("추가할 약의 금액이 올바르지 않습니다.", code="invalid_amount")
        now_dt = now or datetime.now(VN_TZ)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=VN_TZ)
        now_dt = now_dt.astimezone(VN_TZ)
        at = now_vn(now_dt)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            expected = str(row["token"]).encode("utf-8")
            if not hmac.compare_digest(provided, expected):
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            order_type = ((row["order_type"] or ORDER_TYPE_DELIVERY) if "order_type" in row.keys() else ORDER_TYPE_DELIVERY)
            if order_type not in ORDER_TYPE_LABELS:
                order_type = ORDER_TYPE_DELIVERY
            current_status = row["status"]
            if current_status not in ADD_ITEMS_ALLOWED_STATUSES:
                raise OrderError(
                    add_items_blocked_message(current_status, order_type),
                    code="invalid_status_transition",
                    status_code=409,
                )
            # ✕ 추가 약 구매 종료(add_items_closed=1)된 주문에는 약을 더할 수 없다
            if "add_items_closed" in row.keys() and bool(row["add_items_closed"]):
                raise OrderError(ADD_ITEMS_CLOSED_MESSAGE, code="add_items_closed", status_code=409)
            grace_until_raw = (
                (row["add_items_grace_until"] or "") if "add_items_grace_until" in row.keys() else ""
            )
            deadline = add_items_deadline(row["created_at"], grace_until_raw)
            if deadline is None:
                raise OrderError(ADD_ITEMS_EXPIRED_MESSAGE, code="add_window_expired", status_code=409)
            if now_dt > deadline:
                raise OrderError(ADD_ITEMS_EXPIRED_MESSAGE, code="add_window_expired", status_code=409)
            try:
                existing_items = json.loads(row["items_json"] or "[]")
            except json.JSONDecodeError:
                existing_items = []
            if not isinstance(existing_items, list):
                existing_items = []
            previous_subtotal = int(row["subtotal_vnd"])
            combined_subtotal = previous_subtotal + added_subtotal
            if combined_subtotal > 200_000_000:
                raise OrderError("주문 금액이 너무 큽니다.", code="amount_too_large")
            previous_fee = int(row["delivery_fee_vnd"])
            if order_type == ORDER_TYPE_PICKUP:
                new_fee = 0
            elif delivery_fee_vnd is None:
                new_fee = previous_fee
            else:
                new_fee = max(0, int(delivery_fee_vnd))
            total = combined_subtotal + new_fee
            info = delivery if isinstance(delivery, dict) else {}
            d_distance = row["delivery_distance_km"] if "delivery_distance_km" in row.keys() else None
            if info.get("distance_km") is not None:
                try:
                    d_distance = float(info["distance_km"])
                except (TypeError, ValueError):
                    pass
            d_reason = (row["delivery_fee_reason"] or "") if "delivery_fee_reason" in row.keys() else ""
            if isinstance(info.get("reason"), str) and info["reason"]:
                d_reason = info["reason"][:300]
            added_items: list[dict] = []
            for it in new_items:
                item = dict(it)
                item["added"] = True
                added_items.append(item)
            merged_items = existing_items + added_items
            names = ", ".join(f"{it.get('name', '')} ×{int(it.get('qty', 1))}" for it in new_items[:3])
            if len(new_items) > 3:
                names += f" 외 {len(new_items) - 3}종"
            event_label = f"약 추가 (+{added_subtotal:,}동)"
            event_note = names[:200]
            prev_added_note = (row["added_note"] or "") if "added_note" in row.keys() else ""
            new_line = f"+{added_subtotal:,}동 · {names}"
            added_note = (prev_added_note + " / " + new_line).strip(" /") if prev_added_note else new_line
            added_note = added_note[-MAX_ADDED_NOTE:]
            with conn:
                conn.execute(
                    """
                    UPDATE orders
                       SET items_json = ?, subtotal_vnd = ?, delivery_fee_vnd = ?,
                           delivery_distance_km = ?, delivery_fee_reason = ?, total_vnd = ?,
                           added_note = ?, updated_at = ?
                     WHERE order_id = ?
                    """,
                    (
                        json.dumps(merged_items, ensure_ascii=False),
                        combined_subtotal,
                        new_fee,
                        d_distance,
                        d_reason,
                        total,
                        added_note,
                        at,
                        order_id,
                    ),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                    (order_id, current_status, at, event_label, event_note),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        breakdown = {
            "previous_subtotal": previous_subtotal,
            "added_subtotal": added_subtotal,
            "combined_subtotal": combined_subtotal,
            "previous_delivery_fee": previous_fee,
            "delivery_fee": new_fee,
            "total": total,
            "remaining_add_seconds": max(0, int((deadline - now_dt).total_seconds())),
            "add_items_grace_until": grace_until_raw if grace_until_raw else "",
        }
        return updated, breakdown

    def start_add_items(
        self,
        order_id: str,
        token: Any,
        *,
        now: datetime | None = None,
    ) -> dict:
        """🕒 손님이 '추가 약 구매' 버튼을 누른 순간 — 고르는 동안(5분 유예)에는 10분 창이 지나도 계속 주문할 수 있게 마감을 연장한다.

        - token 은 주문 생성 시 받은 order_token 과 일치해야 한다 (없는 주문·다른 토큰은 404).
        - 접수 대기(pending)·준비 중(preparing)이 아니면 409 invalid_status_transition.
        - 지금 마감(주문 시각 + 10분 또는 이미 연장된 유예)이 아직 남아 있을 때만 허용 — 지났으면 409 add_window_expired.
        - 새 유예 마감 = max(기존 마감, 지금 + 5분) — 더 늦을 때만 연장한다.
        """
        order_id = str(order_id or "").strip()
        provided = str(token or "").encode("utf-8")
        now_dt = now or datetime.now(VN_TZ)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=VN_TZ)
        now_dt = now_dt.astimezone(VN_TZ)
        at = now_vn(now_dt)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            expected = str(row["token"]).encode("utf-8")
            if not hmac.compare_digest(provided, expected):
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            order_type = (
                (row["order_type"] or ORDER_TYPE_DELIVERY) if "order_type" in row.keys() else ORDER_TYPE_DELIVERY
            )
            if order_type not in ORDER_TYPE_LABELS:
                order_type = ORDER_TYPE_DELIVERY
            current_status = row["status"]
            if current_status not in ADD_ITEMS_ALLOWED_STATUSES:
                raise OrderError(
                    add_items_blocked_message(current_status, order_type),
                    code="invalid_status_transition",
                    status_code=409,
                )
            if "add_items_closed" in row.keys() and bool(row["add_items_closed"]):
                raise OrderError(ADD_ITEMS_CLOSED_MESSAGE, code="add_items_closed", status_code=409)
            grace_raw = (
                (row["add_items_grace_until"] or "") if "add_items_grace_until" in row.keys() else ""
            )
            deadline = add_items_deadline(row["created_at"], grace_raw)
            if deadline is None or now_dt > deadline:
                raise OrderError(ADD_ITEMS_EXPIRED_MESSAGE, code="add_window_expired", status_code=409)
            extended = now_dt + timedelta(seconds=ADD_ITEMS_GRACE_SECONDS)
            new_deadline = extended if extended > deadline else deadline
            grace_until = new_deadline.isoformat(timespec="seconds")
            with conn:
                conn.execute(
                    "UPDATE orders SET add_items_grace_until = ?, updated_at = ? WHERE order_id = ?",
                    (grace_until, at, order_id),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return {
            "order": updated,
            "grace_until": grace_until,
            "remaining_seconds": max(0, int((new_deadline - now_dt).total_seconds())),
        }

    def close_add_items(
        self,
        order_id: str,
        token: Any,
        *,
        now: datetime | None = None,
    ) -> dict:
        """✕ 추가 약 구매 종료 — 구매 완료(add-items 성공) 또는 구매하지 않고 메뉴/장바구니에서 나올 때 add_items_closed=1 로 기록한다.

        - token 은 주문 생성 시 받은 order_token 과 일치해야 한다 (없는 주문·다른 토큰 404).
        - 이미 종료된 주문에 다시 호출해도 200 으로 성공한다(멱등). 상태와 무관하게 종료 표시만 남긴다.
        - 종료된 주문은 add_items·start_add_items 모두 409 add_items_closed 로 차단된다.
        """
        order_id = str(order_id or "").strip()
        provided = str(token or "").encode("utf-8")
        now_dt = now or datetime.now(VN_TZ)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=VN_TZ)
        now_dt = now_dt.astimezone(VN_TZ)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            expected = str(row["token"]).encode("utf-8")
            if not hmac.compare_digest(provided, expected):
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            with conn:
                conn.execute(
                    "UPDATE orders SET add_items_closed = 1 WHERE order_id = ?",
                    (order_id,),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated

    def list_orders(self, status: str | None = None, limit: int = 200) -> list[dict]:
        status_filter: str | None = None
        if status not in (None, "", "all", "전체"):
            status_filter = normalize_status(status)
        try:
            limit = max(1, min(int(limit or 200), 500))
        except (TypeError, ValueError):
            limit = 200
        with self._lock:
            conn = self._db()
            if status_filter:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE status = ? ORDER BY seq DESC LIMIT ?",
                    (status_filter, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM orders ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
            return [self._row_to_order(conn, row) for row in rows]

    def status_counts(self) -> dict[str, int]:
        counts = {code: 0 for code in STATUS_ORDER}
        with self._lock:
            conn = self._db()
            for row in conn.execute("SELECT status, COUNT(*) AS c FROM orders GROUP BY status").fetchall():
                counts[row["status"]] = int(row["c"])
        return counts

    def completed_count_for_date(self, date_key: str) -> int:
        """📦 [배달 종료건] 탭·건수용 — 베트남 날짜(YYYY-MM-DD)에 완료된 completed 주문 수."""
        key = str(date_key or "").strip()
        if not key:
            return 0
        with self._lock:
            conn = self._db()
            rows = conn.execute("SELECT * FROM orders WHERE status = 'completed'").fetchall()
            return sum(1 for row in rows if completed_local_date(self._row_to_order(conn, row)) == key)

    def cancelled_count_for_date(self, date_key: str) -> int:
        """🗂️ [주문 취소건] 탭·건수용 — 베트남 날짜(YYYY-MM-DD)에 취소된 cancelled 주문 수.

        🚫 '주문 차단'으로 자동 종료된 주문은 주문 취소건 탭·건수에서 뺀다 (주문 차단 리스트·주문 내역 검색에만 보관).
        """
        key = str(date_key or "").strip()
        if not key:
            return 0
        with self._lock:
            conn = self._db()
            rows = conn.execute("SELECT * FROM orders WHERE status = 'cancelled'").fetchall()
            total = 0
            for row in rows:
                order = self._row_to_order(conn, row)
                if is_block_cancelled_order(order):
                    continue
                if cancelled_local_date(order) == key:
                    total += 1
            return total

    def active_scheduled_count(self) -> int:
        """📅 예약주문건 — scheduled_for 가 있고 아직 완료·취소되지 않은 주문 수."""
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM orders WHERE scheduled_for != '' AND status NOT IN ('completed', 'cancelled')"
            ).fetchone()
            return int(row["c"]) if row is not None else 0

    def latest_order_for_session(self, session_id: str) -> dict | None:
        """💬 손님 채팅 세션(session_id)에 연결된 가장 최근 주문 1건 — 세션 종료(완료) 여부 판단용."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT * FROM orders WHERE session_id = ? ORDER BY seq DESC LIMIT 1", (sid,)
            ).fetchone()
            return self._row_to_order(conn, row) if row is not None else None

    def session_ids_with_orders(self) -> set[str]:
        """💬 orders 테이블에 session_id 로 연결된 모든 주문(완료·취소 포함)의 세션 id 집합."""
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT DISTINCT session_id FROM orders WHERE session_id IS NOT NULL AND session_id != ''"
            ).fetchall()
        return {str(row["session_id"]) for row in rows}

    def session_ids_for_phone(self, phone: Any) -> list[str]:
        """전화번호(정규화 비교)로 연결된 주문들의 session_id 목록 — 관리자 차단 해제 시 세션 차단 플래그를 풀 때 쓴다."""
        key = normalize_phone_key(phone)
        if not key:
            return []
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT DISTINCT session_id, phone FROM orders "
                "WHERE session_id IS NOT NULL AND session_id != ''"
            ).fetchall()
        return [str(row["session_id"]) for row in rows if normalize_phone_key(row["phone"]) == key]

    def active_session_ids_with_orders(self) -> set[str]:
        """💬 주문 전 문의 필터용 — 완료·취소되지 않은 **진행 중** 주문이 연결된 세션 id 집합.

        이전에 배달 완료·취소된 주문이 있는 손님이 다시 주문 전 문의를 해도
        [주문 전 문의] 목록에서 사라지지 않도록 활성 주문만 제외한다(has_active_order_for_session 과 같은 기준).
        """
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT DISTINCT session_id FROM orders WHERE session_id IS NOT NULL AND session_id != '' "
                "AND status NOT IN ('completed', 'cancelled')"
            ).fetchall()
        return {str(row["session_id"]) for row in rows}

    def has_active_order_for_session(self, session_id: str) -> bool:
        """👋 인사 문구 분기용 — 채팅 세션(session_id)에 완료·취소되지 않은(진행 중) 주문이 있는지."""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT 1 FROM orders WHERE session_id = ? AND status NOT IN ('completed', 'cancelled') LIMIT 1",
                (sid,),
            ).fetchone()
            return row is not None

    # -- 상태 변경 ----------------------------------------------------------

    def update_status(
        self,
        order_id: str,
        new_status: Any,
        *,
        reason: Any = None,
        eta_minutes: Any = None,
        driver_plate: Any = None,
        now: datetime | None = None,
    ) -> tuple[dict, bool]:
        """상태를 바꾸고 (주문 dict, 실제로 바뀌었는지)를 돌려준다.

        cancelled 로 바꿀 때 reason('무응답' / '재고소진')을 주면 orders.cancel_reason 과
        order_events.note 에 함께 저장하고 이력 라벨을 '취소 (사유)'로 남긴다.
        delivering 으로 바꿀 때 eta_minutes(양의 정수, 선택)·driver_plate(기사 오토바이 번호, 선택)를
        주면 orders.eta_minutes·orders.driver_plate 에 저장하고, 출발 시각 departed_at 도 함께 기록한다.
        """
        code = normalize_status(new_status)
        cancel_reason = ""
        if code == "cancelled":
            cancel_reason = clean_cancel_reason(reason)
        eta_value = clean_eta_minutes(eta_minutes) if code == "delivering" else None
        plate_value = clean_driver_plate(driver_plate) if code == "delivering" else ""
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            current = row["status"]
            order_type = ((row["order_type"] or ORDER_TYPE_DELIVERY) if "order_type" in row.keys() else ORDER_TYPE_DELIVERY)
            if order_type not in ORDER_TYPE_LABELS:
                order_type = ORDER_TYPE_DELIVERY
            if code == current:
                return self._row_to_order(conn, row), False
            allowed = allowed_next_statuses(current, order_type)
            # 🚫 주문 차단 자동 종료 — 배달 출발(delivering) 중인 활성 주문도 차단 시 닫는다 (완료·취소 주문은 대상 아님)
            if code == "cancelled" and cancel_reason == BLOCK_CANCEL_REASON and current in BLOCK_CANCELLABLE_STATUSES:
                allowed = list(dict.fromkeys(allowed + ["cancelled"]))
            if code not in allowed:
                raise OrderError(
                    f"'{status_label(current, order_type)}' 주문은 '{status_label(code, order_type)}'(으)로 바꿀 수 없습니다.",
                    code="invalid_transition",
                    status_code=409,
                )
            at = now_vn(now)
            with conn:
                if code == "cancelled":
                    conn.execute(
                        "UPDATE orders SET status = ?, updated_at = ?, cancel_reason = ? WHERE order_id = ?",
                        (code, at, cancel_reason, order_id),
                    )
                    if cancel_reason:
                        conn.execute(
                            "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                            (order_id, code, at, f"취소 ({cancel_reason})", cancel_reason),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO order_events (order_id, status, at) VALUES (?, ?, ?)",
                            (order_id, code, at),
                        )
                else:
                    if code == "delivering":
                        conn.execute(
                            "UPDATE orders SET status = ?, updated_at = ?, eta_minutes = ?, driver_plate = ?, departed_at = ? WHERE order_id = ?",
                            (code, at, eta_value, plate_value, at, order_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
                            (code, at, order_id),
                        )
                    conn.execute(
                        "INSERT INTO order_events (order_id, status, at) VALUES (?, ?, ?)",
                        (order_id, code, at),
                    )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated, True

    # -- 🛵 기사 오토바이 번호 3칸 (settings 테이블 · driver_plates JSON) ----------

    def get_driver_plates(self) -> list[str]:
        """기사 오토바이 번호 3칸 — 저장된 적이 없으면 기본값 ["65HA-06273", "", ""]."""
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (DRIVER_PLATES_SETTING_KEY,)
            ).fetchone()
            if row is None:
                return list(DEFAULT_DRIVER_PLATES)
            return _parse_driver_plates(row["value"])

    def set_driver_plates(self, plates: Any) -> list[str]:
        """기사 오토바이 번호 3칸을 정리해 저장하고 저장된 3칸 목록을 돌려준다."""
        cleaned = clean_driver_plates(plates)
        at = now_vn()
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (DRIVER_PLATES_SETTING_KEY, json.dumps(cleaned, ensure_ascii=False)),
                )
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (DRIVER_PLATES_UPDATED_KEY, at),
                )
        return cleaned

    # -- 📅 임시 휴무일 (shop_holidays 테이블) ---------------------------------

    @staticmethod
    def _shop_holiday_row(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "date": str(row["date"]),
            "reason": str(row["reason"] or ""),
            "created_at": str(row["created_at"] or ""),
        }

    def list_shop_holidays(self) -> list[dict]:
        """📅 등록된 임시 휴무일 목록 (날짜 오름차순)."""
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT date, reason, created_at FROM shop_holidays ORDER BY date ASC"
            ).fetchall()
        return [self._shop_holiday_row(row) for row in rows if row is not None]

    def get_shop_holiday(self, date_str: Any) -> dict | None:
        """📅 date_str('YYYY-MM-DD')이 임시 휴무일이면 {date, reason, created_at}, 아니면 None."""
        clean_date = clean_shop_holiday_date(date_str)
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT date, reason, created_at FROM shop_holidays WHERE date = ?", (clean_date,)
            ).fetchone()
        return self._shop_holiday_row(row)

    def add_shop_holiday(self, date_str: Any, reason: Any = "") -> tuple[dict, bool]:
        """📅 임시 휴무일을 추가하거나 같은 날짜의 사유를 바꿔 저장한다 (upsert).

        돌려주는 값: (저장된 휴무일 dict, 새로 추가되었으면 True / 이미 있던 날짜면 False)
        """
        clean_date = clean_shop_holiday_date(date_str)
        clean_reason = clean_shop_holiday_reason(reason)
        at = now_vn()
        with self._lock:
            conn = self._db()
            with conn:
                existing = conn.execute(
                    "SELECT date FROM shop_holidays WHERE date = ?", (clean_date,)
                ).fetchone()
                created = existing is None
                if created:
                    conn.execute(
                        "INSERT INTO shop_holidays (date, reason, created_at) VALUES (?, ?, ?)",
                        (clean_date, clean_reason, at),
                    )
                else:
                    conn.execute(
                        "UPDATE shop_holidays SET reason = ? WHERE date = ?", (clean_reason, clean_date)
                    )
            row = conn.execute(
                "SELECT date, reason, created_at FROM shop_holidays WHERE date = ?", (clean_date,)
            ).fetchone()
        item = self._shop_holiday_row(row)
        assert item is not None
        return item, created

    def delete_shop_holiday(self, date_str: Any) -> bool:
        """📅 임시 휴무일을 삭제한다 — 실제로 지워졌으면 True."""
        clean_date = clean_shop_holiday_date(date_str)
        with self._lock:
            conn = self._db()
            with conn:
                cur = conn.execute("DELETE FROM shop_holidays WHERE date = ?", (clean_date,))
            return cur.rowcount > 0

    # -- 금액 수정 ----------------------------------------------------------

    def update_total_amount(
        self, order_id: str, new_total_vnd: Any, reason: Any = "", *, now: datetime | None = None
    ) -> dict:
        """총 결제 금액을 수정한다 (약 추가 등).

        - new_total_vnd: 0 이상 100,000,000 이하 정수 — 아니면 400 invalid_amount
        - 완료(completed)·취소(cancelled) 주문은 409 invalid_status_transition
        - 처음 수정할 때 수정 전 total_vnd 를 original_total_vnd 에 보존한다.
        - amount_adjustment_reason 에 사유를 저장하고 history 에 '금액 수정 (…동)' 을 한 줄 남긴다.
        """
        try:
            amount = _int_in(new_total_vnd, 0, MAX_TOTAL_VND, "총 결제 금액")
        except OrderError:
            raise OrderError(
                f"총 결제 금액은 0동 이상 {MAX_TOTAL_VND:,}동 이하의 정수로 입력해 주세요.",
                code="invalid_amount",
                status_code=400,
            ) from None
        reason_text = _text(reason if reason is not None else "", field="금액 수정 사유", max_len=MAX_AMOUNT_REASON, required=False)
        order_id = str(order_id or "").strip()
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                raise OrderError("주문을 찾을 수 없습니다.", code="not_found", status_code=404)
            current_status = row["status"]
            order_type = ((row["order_type"] or ORDER_TYPE_DELIVERY) if "order_type" in row.keys() else ORDER_TYPE_DELIVERY)
            if current_status in ("completed", "cancelled"):
                raise OrderError(
                    f"'{status_label(current_status, order_type)}' 주문은 총 금액을 수정할 수 없습니다.",
                    code="invalid_status_transition",
                    status_code=409,
                )
            current_total = int(row["total_vnd"])
            current_original = row["original_total_vnd"]
            current_reason = row["amount_adjustment_reason"] or ""
            # 금액이 그대로이고(아직 수정 이력도 없거나, 사유도 그대로)라면 아무것도 바꾸지 않는다.
            if amount == current_total and (current_original is None or reason_text == current_reason):
                return self._row_to_order(conn, row)
            at = now_vn(now)
            original_total = int(current_original) if current_original is not None else current_total
            label = f"금액 수정 ({amount:,}동)"
            with conn:
                conn.execute(
                    """
                    UPDATE orders
                       SET total_vnd = ?, original_total_vnd = ?, amount_adjustment_reason = ?, updated_at = ?
                     WHERE order_id = ?
                    """,
                    (amount, original_total, reason_text, at, order_id),
                )
                conn.execute(
                    "INSERT INTO order_events (order_id, status, at, label, note) VALUES (?, ?, ?, ?, ?)",
                    (order_id, current_status, at, label, reason_text),
                )
            updated = self._fetch(conn, order_id)
        assert updated is not None
        return updated

    # -- 🚫 주문 차단 손님 (이름·전화번호·차단 이유만 별도 보관) ---------------

    @staticmethod
    def _blocked_row(row: sqlite3.Row) -> dict:
        return {
            "id": int(row["id"]),
            "customer_name": row["customer_name"] or "",
            "phone_raw": row["phone_raw"] or "",
            "phone_norm": row["phone_norm"] or "",
            "reason": (row["reason"] or "") if "reason" in row.keys() else "",
            "blocked_at": row["blocked_at"] or "",
            "order_id": (row["order_id"] or "") if "order_id" in row.keys() else "",
        }

    def list_blocked_customers(self) -> list[dict]:
        """차단된 손님 목록 (최신순) — 이름·전화번호·차단 이유·차단 시각만 있다."""
        with self._lock:
            conn = self._db()
            rows = conn.execute("SELECT * FROM blocked_customers ORDER BY id DESC").fetchall()
            return [self._blocked_row(row) for row in rows]

    def blocked_phone_norms(self) -> set[str]:
        """차단된 전화번호 비교 키(phone_norm) 집합."""
        with self._lock:
            conn = self._db()
            rows = conn.execute("SELECT phone_norm FROM blocked_customers").fetchall()
            return {str(row["phone_norm"] or "") for row in rows if row["phone_norm"]}

    def find_blocked_customer(self, phone: Any) -> dict | None:
        """전화번호(어떤 표기든)로 차단된 손님을 찾는다 — 없으면 None."""
        key = normalize_phone_key(phone)
        if not key:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM blocked_customers WHERE phone_norm = ?", (key,)).fetchone()
            return self._blocked_row(row) if row is not None else None

    def is_customer_blocked(self, phone: Any) -> bool:
        return self.find_blocked_customer(phone) is not None

    def active_orders_for_phone(self, phone: Any) -> list[dict]:
        """전화번호가 같은 진행 중(활성) 주문 목록 — 주문 차단 시 자동 종료 대상."""
        key = normalize_phone_key(phone)
        if not key:
            return []
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT * FROM orders WHERE status NOT IN ('completed', 'cancelled') ORDER BY seq DESC"
            ).fetchall()
            result: list[dict] = []
            for row in rows:
                order = self._row_to_order(conn, row)
                if normalize_phone_key(order.get("phone")) == key:
                    result.append(order)
            return result

    def cancel_active_orders_for_phone(self, phone: Any, reason: str = BLOCK_CANCEL_REASON) -> list[dict]:
        """🚫 주문 차단된 손님의 진행 중 주문(pending·preparing·delivering·ready_for_pickup)을 모두 취소한다.

        취소 사유는 기본 '주문 차단' — 주문 취소건 탭에는 올리지 않고 주문 내역 검색·차단 리스트에만 남긴다.
        실제로 상태가 바뀐 주문 목록을 돌려준다.
        """
        cancelled: list[dict] = []
        for order in self.active_orders_for_phone(phone):
            try:
                updated, changed = self.update_status(order["order_id"], "cancelled", reason=reason)
            except OrderError as exc:
                log.warning("차단 손님 주문 자동 취소 실패 %s: %s", order.get("order_id"), exc)
                continue
            if changed:
                cancelled.append(updated)
        return cancelled

    def add_blocked_customer(
        self, name: Any, phone: Any, reason: Any = "", order_id: Any = "", *, now: datetime | None = None
    ) -> tuple[dict, bool]:
        """주문 차단 손님을 저장한다 — (저장된 항목, 새로 추가됐는지).

        - 이름·전화번호 필수, 차단 이유는 선택 메모(최대 300자).
        - 이미 차단된 번호(하이픈·+84 변형 포함)면 새 행을 만들지 않고 이름·메모를 갱신한다.
        - 전화번호는 phone_raw(원본)와 phone_norm(비교 키)만 보관하며 주소 등은 저장하지 않는다.
        """
        if not isinstance(name, str) or not name.strip():
            raise OrderError("차단할 손님 이름을 입력해 주세요.", code="invalid_name", status_code=400)
        clean_name = re.sub(r"\s+", " ", name.strip())
        if len(clean_name) > MAX_BLOCKED_NAME:
            raise OrderError(f"이름은 {MAX_BLOCKED_NAME}자까지 입력할 수 있습니다.", code="invalid_name", status_code=400)
        if not isinstance(phone, str) or not phone.strip():
            raise OrderError("차단할 손님 전화번호를 입력해 주세요.", code="invalid_phone", status_code=400)
        raw_phone = re.sub(r"\s+", " ", phone.strip())[:40]
        norm = normalize_phone_key(raw_phone)
        if not (8 <= len(norm) <= 15):
            raise OrderError("전화번호를 정확히 입력해 주세요. (예: 090 123 4567)", code="invalid_phone", status_code=400)
        if reason is None:
            reason = ""
        if not isinstance(reason, str):
            raise OrderError("차단 이유 형식이 올바르지 않습니다.", code="invalid_reason", status_code=400)
        clean_reason = reason.strip()
        if len(clean_reason) > MAX_BLOCKED_REASON:
            raise OrderError(f"차단 이유는 {MAX_BLOCKED_REASON}자까지 입력할 수 있습니다.", code="invalid_reason", status_code=400)
        clean_order_id = str(order_id or "").strip()[:40]
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            existing = conn.execute("SELECT * FROM blocked_customers WHERE phone_norm = ?", (norm,)).fetchone()
            if existing is not None:
                new_reason = clean_reason if clean_reason else (existing["reason"] or "")
                new_order_id = clean_order_id or ((existing["order_id"] or "") if "order_id" in existing.keys() else "")
                with conn:
                    conn.execute(
                        """
                        UPDATE blocked_customers
                           SET customer_name = ?, phone_raw = ?, reason = ?, order_id = ?
                         WHERE id = ?
                        """,
                        (clean_name, raw_phone, new_reason, new_order_id, existing["id"]),
                    )
                row = conn.execute("SELECT * FROM blocked_customers WHERE id = ?", (existing["id"],)).fetchone()
                return self._blocked_row(row), False
            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO blocked_customers (customer_name, phone_raw, phone_norm, reason, blocked_at, order_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (clean_name, raw_phone, norm, clean_reason, at, clean_order_id),
                )
            row = conn.execute("SELECT * FROM blocked_customers WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._blocked_row(row), True

    def update_blocked_customer_reason(self, blocked_id: Any, reason: Any) -> dict:
        """차단 손님의 차단 이유 메모를 수정한다 (빈 문자열이면 메모 삭제)."""
        try:
            bid = int(blocked_id)
        except (TypeError, ValueError):
            raise OrderError("차단 손님 번호가 올바르지 않습니다.", code="invalid_id", status_code=400) from None
        if reason is None:
            reason = ""
        if not isinstance(reason, str):
            raise OrderError("차단 이유 형식이 올바르지 않습니다.", code="invalid_reason", status_code=400)
        clean_reason = reason.strip()
        if len(clean_reason) > MAX_BLOCKED_REASON:
            raise OrderError(f"차단 이유는 {MAX_BLOCKED_REASON}자까지 입력할 수 있습니다.", code="invalid_reason", status_code=400)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT id FROM blocked_customers WHERE id = ?", (bid,)).fetchone()
            if row is None:
                raise OrderError("차단 손님을 찾을 수 없습니다.", code="not_found", status_code=404)
            with conn:
                conn.execute("UPDATE blocked_customers SET reason = ? WHERE id = ?", (clean_reason, bid))
            updated = conn.execute("SELECT * FROM blocked_customers WHERE id = ?", (bid,)).fetchone()
            return self._blocked_row(updated)

    def remove_blocked_customer(self, blocked_id: Any) -> None:
        """주문 차단을 해제한다 (없는 번호는 404)."""
        try:
            bid = int(blocked_id)
        except (TypeError, ValueError):
            raise OrderError("차단 손님 번호가 올바르지 않습니다.", code="invalid_id", status_code=400) from None
        with self._lock:
            conn = self._db()
            with conn:
                cur = conn.execute("DELETE FROM blocked_customers WHERE id = ?", (bid,))
            if cur.rowcount == 0:
                raise OrderError("차단 손님을 찾을 수 없습니다.", code="not_found", status_code=404)

    # -- 📲 잠금화면 Web Push — 사장님 기기 구독 ---------------------------------

    @staticmethod
    def _push_row(row: sqlite3.Row) -> dict:
        return {
            "endpoint": row["endpoint"] or "",
            "p256dh": row["p256dh"] or "",
            "auth": row["auth"] or "",
            "user_agent": (row["user_agent"] or "") if "user_agent" in row.keys() else "",
            "created_at": row["created_at"] or "",
        }

    def save_push_subscription(
        self, endpoint: Any, p256dh: Any, auth: Any, user_agent: Any = "", *, now: datetime | None = None
    ) -> dict:
        """📲 사장님 기기의 Web Push 구독을 저장한다 (같은 endpoint 면 키를 갱신).

        endpoint 는 https://… , p256dh·auth 는 빈 값이 아닌 문자열이어야 한다.
        """
        clean_endpoint = str(endpoint or "").strip()
        if not re.match(r"^https?://", clean_endpoint) or len(clean_endpoint) < 12:
            raise OrderError(
                "푸시 구독 주소(endpoint) 형식이 올바르지 않습니다.", code="invalid_subscription", status_code=400
            )
        clean_p256dh = str(p256dh or "").strip()
        clean_auth = str(auth or "").strip()
        if not clean_p256dh or not clean_auth:
            raise OrderError(
                "푸시 구독 키(p256dh·auth)가 필요합니다.", code="invalid_subscription", status_code=400
            )
        clean_ua = str(user_agent or "").strip()[:300]
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    """
                    INSERT INTO admin_push_subscriptions (endpoint, p256dh, auth, user_agent, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(endpoint) DO UPDATE SET
                        p256dh = excluded.p256dh,
                        auth = excluded.auth,
                        user_agent = excluded.user_agent
                    """,
                    (clean_endpoint, clean_p256dh, clean_auth, clean_ua, at),
                )
            row = conn.execute(
                "SELECT * FROM admin_push_subscriptions WHERE endpoint = ?", (clean_endpoint,)
            ).fetchone()
            return self._push_row(row)

    def delete_push_subscription(self, endpoint: Any) -> bool:
        """📲 사장님 기기 Web Push 구독을 지운다 — 실제로 지워졌으면 True."""
        clean_endpoint = str(endpoint or "").strip()
        if not clean_endpoint:
            return False
        with self._lock:
            conn = self._db()
            with conn:
                cur = conn.execute(
                    "DELETE FROM admin_push_subscriptions WHERE endpoint = ?", (clean_endpoint,)
                )
            return cur.rowcount > 0

    def list_push_subscriptions(self) -> list[dict]:
        """📲 저장된 사장님 기기 Web Push 구독 목록 (최신순)."""
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT * FROM admin_push_subscriptions ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            return [self._push_row(row) for row in rows]

    # -- 📲 잠금화면 Web Push — 손님 주문 진행 알림 구독 ------------------------------

    @staticmethod
    def _order_push_row(row: sqlite3.Row) -> dict:
        return {
            "endpoint": row["endpoint"] or "",
            "order_id": row["order_id"] or "",
            "p256dh": row["p256dh"] or "",
            "auth": row["auth"] or "",
            "user_agent": (row["user_agent"] or "") if "user_agent" in row.keys() else "",
            "created_at": row["created_at"] or "",
        }

    def save_order_push_subscription(
        self,
        order_id: Any,
        endpoint: Any,
        p256dh: Any,
        auth: Any,
        user_agent: Any = "",
        *,
        now: datetime | None = None,
    ) -> dict:
        """📲 손님 기기의 주문 진행 Web Push 구독을 저장한다 (같은 endpoint 면 주문·키를 갱신).

        endpoint 는 https://… , p256dh·auth 는 빈 값이 아닌 문자열이어야 한다.
        """
        clean_order_id = str(order_id or "").strip()
        if not clean_order_id:
            raise OrderError("주문번호가 필요합니다.", code="invalid_subscription", status_code=400)
        clean_endpoint = str(endpoint or "").strip()
        if not re.match(r"^https?://", clean_endpoint) or len(clean_endpoint) < 12:
            raise OrderError(
                "푸시 구독 주소(endpoint) 형식이 올바르지 않습니다.", code="invalid_subscription", status_code=400
            )
        clean_p256dh = str(p256dh or "").strip()
        clean_auth = str(auth or "").strip()
        if not clean_p256dh or not clean_auth:
            raise OrderError(
                "푸시 구독 키(p256dh·auth)가 필요합니다.", code="invalid_subscription", status_code=400
            )
        clean_ua = str(user_agent or "").strip()[:300]
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    """
                    INSERT INTO order_push_subscriptions (endpoint, order_id, p256dh, auth, user_agent, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(endpoint) DO UPDATE SET
                        order_id = excluded.order_id,
                        p256dh = excluded.p256dh,
                        auth = excluded.auth,
                        user_agent = excluded.user_agent,
                        created_at = excluded.created_at
                    """,
                    (clean_endpoint, clean_order_id, clean_p256dh, clean_auth, clean_ua, at),
                )
            row = conn.execute(
                "SELECT * FROM order_push_subscriptions WHERE endpoint = ?", (clean_endpoint,)
            ).fetchone()
            return self._order_push_row(row)

    def delete_order_push_subscription(self, endpoint: Any) -> bool:
        """📲 손님 기기 Web Push 구독을 지운다 — 실제로 지워졌으면 True."""
        clean_endpoint = str(endpoint or "").strip()
        if not clean_endpoint:
            return False
        with self._lock:
            conn = self._db()
            with conn:
                cur = conn.execute(
                    "DELETE FROM order_push_subscriptions WHERE endpoint = ?", (clean_endpoint,)
                )
            return cur.rowcount > 0

    def list_order_push_subscriptions(self, order_id: Any) -> list[dict]:
        """📲 한 주문의 손님 기기 Web Push 구독 목록 (최신순)."""
        clean_order_id = str(order_id or "").strip()
        if not clean_order_id:
            return []
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT * FROM order_push_subscriptions WHERE order_id = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (clean_order_id,),
            ).fetchall()
            return [self._order_push_row(row) for row in rows]


# ---------------------------------------------------------------------------
# 📅 임시 휴무일 편의 함수 — 기본 DB(ORDERS_DB_PATH)의 OrderStore 를 사용한다.
# ---------------------------------------------------------------------------
_default_holiday_store: "OrderStore | None" = None


def _holiday_store() -> OrderStore:
    global _default_holiday_store
    if _default_holiday_store is None:
        _default_holiday_store = OrderStore(_default_db_path())
    return _default_holiday_store


def list_shop_holidays() -> list[dict]:
    """📅 임시 휴무일 목록 (날짜 오름차순)."""
    return _holiday_store().list_shop_holidays()


def get_shop_holiday(date_str: Any) -> dict | None:
    """📅 date_str('YYYY-MM-DD')이 임시 휴무일이면 {date, reason, created_at}, 아니면 None."""
    return _holiday_store().get_shop_holiday(date_str)


def add_shop_holiday(date_str: Any, reason: Any = "") -> tuple[dict, bool]:
    """📅 임시 휴무일 추가/수정 (upsert) — (휴무일 dict, 새로 추가 여부)."""
    return _holiday_store().add_shop_holiday(date_str, reason)


def delete_shop_holiday(date_str: Any) -> bool:
    """📅 임시 휴무일 삭제 — 실제로 지워졌으면 True."""
    return _holiday_store().delete_shop_holiday(date_str)

