# -*- coding: utf-8 -*-
"""우리약국(호치민) 자체 주문 배달비·최소주문금액 정책.

배달K 매장 설정의 배달비(ship_price)·최소주문금액(limit_price)은 0원/없음일 수 있지만,
우리약국 자체 웹 주문(/chat · AI 주문 상담 · POST /api/orders)과 매장 안내에서는
아래 정책을 기준으로 안내하고 검증한다.

- 배달비: 약국에서 3km 이내는 무료배송, 3km 이상은 그랩(Grab) 요금 기준으로 청구
- 최소 주문금액: 100,000동 이상
- 결제: 계좌이체(입금 확인 후 배달 진행) 권장, 만나서 현금결제는 배달시간이 지연될 수 있음 (결제수단은 계좌이체·만나서 현금결제 2종)
- 입금 계좌: (베트남계좌) SHINHAN BANK 700-027-731495 Ryu yeon wook /
            (한국계좌) 국민은행 574401-01-310736 류연욱 (네이버 환율로 입금)
- 주문 취소: 배송중에 개인적인 사정으로 주문취소 시 더이상 우리약국에서 주문 불가
"""

from __future__ import annotations

import copy

DELIVERY_FREE_RADIUS_KM = 3
MIN_ORDER_VND = 100_000

# 화면·안내에 그대로 쓰는 짧은 문구
DELIVERY_FEE_TEXT = "3km 이내 무료 (3km 이상 그랩비 기준)"
MIN_ORDER_TEXT = "100,000동 이상"

# AI·매장 안내용 문장
DELIVERY_FEE_POLICY_TEXT = "약국에서 3km 이내는 무료배송이고, 3km 이상은 그랩(Grab) 요금 기준으로 배달비가 청구됩니다."
MIN_ORDER_POLICY_TEXT = "최소 주문금액은 100,000동 이상입니다."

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
    "우리약국 자체 주문 정책: 배달비는 약국에서 3km 이내 무료배송, 3km 이상은 그랩(Grab) 요금 기준으로 청구됩니다. "
    "최소 주문금액은 100,000동 이상입니다. "
    "결제는 계좌이체(입금 확인 후 배달 진행) 또는 만나서 현금결제(배달 시간이 지연될 수 있음) 중 선택할 수 있습니다. "
    "배송중에 개인적인 사정으로 주문을 취소하는 경우 더이상 우리약국에서 주문하실 수 없습니다. "
    "(배달K 매장 설정값이 아니라 자체 주문 정책이 적용됩니다.)"
)


def apply_shop_policy(info: dict) -> dict:
    """배달K 매장 정보(dict)에 우리약국 자체 주문 정책을 덮어쓴 사본을 돌려준다.

    - delivery.delivery_fee_vnd = 0  (3km 이내 무료. 3km 이상은 그랩 요금 기준 별도 안내·청구)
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
            "delivery_free_radius_km": DELIVERY_FREE_RADIUS_KM,
            "delivery_fee_over_radius_text": "3km 이상은 그랩(Grab) 요금 기준 청구",
            "min_order_vnd": MIN_ORDER_VND,
            "min_order_text": MIN_ORDER_TEXT,
            "policy_note": POLICY_NOTE,
        }
    )
    out["delivery"] = delivery
    out["order_policy"] = {
        "delivery_free_radius_km": DELIVERY_FREE_RADIUS_KM,
        "delivery_fee_text": DELIVERY_FEE_TEXT,
        "delivery_fee_policy": DELIVERY_FEE_POLICY_TEXT,
        "min_order_vnd": MIN_ORDER_VND,
        "min_order_text": MIN_ORDER_TEXT,
        "min_order_policy": MIN_ORDER_POLICY_TEXT,
        "payment_policy": PAYMENT_POLICY_TEXT,
        "payment_accounts": copy.deepcopy(PAYMENT_ACCOUNTS),
        "cancellation_policy": CANCELLATION_POLICY_TEXT,
        "note": POLICY_NOTE,
    }
    return out
