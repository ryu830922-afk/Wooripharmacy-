# -*- coding: utf-8 -*-
"""선택적 Telegram 새 주문 알림.

TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 가 모두 설정된 경우에만 동작한다.
설정이 없으면 아무 것도 하지 않는다.
"""

from __future__ import annotations

import logging
import os

import httpx

import shop_policy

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


def item_option_lines(item: dict) -> list[str]:
    """주문 상품에 선택한 옵션(증상 체크·추가 약 등)을 그룹별 한 줄로 정리한다."""
    lines: list[str] = []
    groups = item.get("selected_options")
    if isinstance(groups, list) and groups:
        for group in groups:
            if not isinstance(group, dict):
                continue
            label = str(group.get("group") or group.get("name") or "옵션")
            names: list[str] = []
            for opt in group.get("options") or []:
                if not isinstance(opt, dict):
                    continue
                name = str(opt.get("name") or "")
                extra = int(opt.get("extra_vnd") or 0)
                if extra:
                    name += f" (+{extra:,}동)"
                if name:
                    names.append(name)
            if names:
                lines.append(f"{label}: {', '.join(names)}")
    elif item.get("options_text"):
        lines.extend(p.strip() for p in str(item["options_text"]).split(" / ") if p.strip())
    return lines


def new_order_message(order: dict) -> str:
    is_pickup = str(order.get("order_type") or "") == "pickup"
    if is_pickup:
        lines = [
            f"🛍️ 새 포장·방문예약 주문 {order['order_id']}",
            f"고객: {order['customer_name']} / {order['phone']}",
            f"방문 예정: {order.get('visit_time') or '-'} (약국 방문 포장)",
            f"결제: {order['payment_label']}",
            "상품:",
        ]
    else:
        lines = [
            f"🛒 새 주문 {order['order_id']}",
            f"고객: {order['customer_name']} / {order['phone']}",
            f"주소: {order['address']}",
        ]
        address_detail = str(order.get("address_detail") or "").strip()
        if address_detail:
            lines.append(f"🏢 건물명·동/호수: {address_detail}")
        lines += [
            f"결제: {order['payment_label']}",
            "상품:",
        ]
    for item in order.get("items") or []:
        option = f" [{item['option_note']}]" if item.get("option_note") else ""
        lines.append(f"- {item['name']}{option} ×{item['qty']} ({item['line_total_vnd']:,}동)")
        extra = int(item.get("options_extra_vnd") or 0)
        if extra:
            base = int(item.get("price_vnd") or 0)
            lines.append(f"    (기본 {base:,}동 + 옵션 {extra:,}동)")
        for opt_line in item_option_lines(item):
            lines.append(f"    · {opt_line}")
    fee = int(order.get("delivery_fee_vnd") or 0)
    if is_pickup:
        lines.append(f"배달비: 0동 (포장·방문예약) / 합계: {order['total_vnd']:,}동")
    else:
        fee_note = str(order.get("delivery_fee_reason") or "").strip() or shop_policy.DELIVERY_FEE_TEXT
        lines.append(f"배달비: {fee:,}동 ({fee_note}) / 합계: {order['total_vnd']:,}동")
    if order.get("note"):
        lines.append(f"메모: {order['note']}")
    if order.get("photo_data_url"):
        lines.append("📷 첨부 사진 있음 — 주문판(/admin)에서 확인")
    lines.append(f"접수: {order['created_at']}")
    return "\n".join(lines)
