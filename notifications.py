# -*- coding: utf-8 -*-
"""선택적 Telegram 새 주문 알림.

TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 가 모두 설정된 경우에만 동작한다.
설정이 없으면 아무 것도 하지 않는다.
"""

from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger("woori.notify")


def telegram_configured() -> bool:
    return bool((os.getenv("TELEGRAM_BOT_TOKEN") or "").strip() and (os.getenv("TELEGRAM_CHAT_ID") or "").strip())


def send_telegram(text: str) -> bool:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return False
    try:
        response = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            timeout=4.0,
        )
        if response.status_code != 200:
            log.warning("Telegram 알림 실패: HTTP %s", response.status_code)
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - 알림 실패가 주문을 막지 않는다
        log.warning("Telegram 알림 오류: %s", exc)
        return False


def new_order_message(order: dict) -> str:
    lines = [
        f"🛒 새 주문 {order['order_id']}",
        f"고객: {order['customer_name']} / {order['phone']}",
        f"주소: {order['address']}",
        f"결제: {order['payment_label']}",
        "상품:",
    ]
    for item in order.get("items") or []:
        option = f" [{item['option_note']}]" if item.get("option_note") else ""
        lines.append(f"- {item['name']}{option} ×{item['qty']} ({item['line_total_vnd']:,}동)")
    lines.append(
        f"배달비: {order['delivery_fee_vnd']:,}동 (3km 이내 무료 · 3km 이상은 그랩 요금 기준) / 합계: {order['total_vnd']:,}동"
    )
    if order.get("note"):
        lines.append(f"메모: {order['note']}")
    lines.append(f"접수: {order['created_at']}")
    return "\n".join(lines)
