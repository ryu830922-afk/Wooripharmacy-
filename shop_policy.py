# -*- coding: utf-8 -*-
"""우리약국(호치민) 자체 주문 배달비·최소주문금액 정책.

배달K 매장 설정의 배달비(ship_price)·최소주문금액(limit_price)은 0원/없음일 수 있지만,
우리약국 자체 웹 주문(/chat · AI 주문 상담 · POST /api/orders)과 매장 안내에서는
아래 정책을 기준으로 안내하고 검증한다.

- 배달비: 약국에서 3km 이내는 무료배송, 3km 이상은 그랩(Grab) 요금 기준으로 청구
- 최소 주문금액: 100,000동 이상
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

POLICY_NOTE = (
    "우리약국 자체 주문 정책: 배달비는 약국에서 3km 이내 무료배송, 3km 이상은 그랩(Grab) 요금 기준으로 청구됩니다. "
    "최소 주문금액은 100,000동 이상입니다. (배달K 매장 설정값이 아니라 자체 주문 정책이 적용됩니다.)"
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
        "note": POLICY_NOTE,
    }
    return out
