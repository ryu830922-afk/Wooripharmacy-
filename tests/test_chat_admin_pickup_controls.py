# -*- coding: utf-8 -*-
"""🛍️ /chat 🔒 사장님 전용 상태 버튼 — 포장·방문예약 주문은 3버튼(준비 중 · 포장 완료 · 수령 완료)만 보여 준다.

연욱님 신고 (WR-20261229-002, 포장·방문예약 · 사장님 미러 보기 화면):
- "포장주문인데 왜 배달출발이렇게 되어있어"
- 위 진행 바는 정상(접수 대기 → 준비 중 → 📦 포장 완료 (픽업 대기) → 수령 완료)인데
  아래 🔒 사장님 전용 박스는 포장 주문인데도 `준비 중 · 배달 출발 · 배달 도착 · 배달 완료` 4버튼이 그대로 보였다.

수정:
- `updateAdminControls(order)` 에서 `isPickup` 이면 /admin 카드(`buildAdminStatusBar` 의 포장 분기)와 같은 3단계로 바꾼다.
  · `trAdminPreparing` = 준비 중 (pending 에서 활성)
  · `trAdminDelivering` 칸을 `포장 완료`(data-admin-action=`ready_for_pickup`, preparing 에서 활성)로 바꿔 쓰고
  · `trAdminArrived` 는 hidden 처리 (배달 도착 미노출)
  · `trAdminCompleted` = `수령 완료` (data-admin-action=`completed`, ready_for_pickup 에서 활성)
- `trAdminHint` 의 "포장 완료는 사장님 주문판에서 처리해 주세요." 문구 제거.
- 일반 배달 주문(`!isPickup`)의 4버튼(준비 중 · 배달 출발 · 배달 도착 · 배달 완료)은 기존 그대로.
- 클릭 시 `runAdminStateAction` 이 보낸 action(`ready_for_pickup`·`completed`)이 기존 `/api/admin/orders/{id}/status` 로
  포장 주문을 3단계로 전환하는지 백엔드 계약도 함께 확인한다.
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client) -> str:
    return client.get("/chat").text


def _update_block(html: str) -> str:
    return html[
        html.index("function updateAdminControls(order) {"):
        html.index("async function runAdminStateAction(action, btn, extraBody, skipDeliverEtaModal)")
    ]


def _pickup_branch(upd: str) -> str:
    return upd[upd.index("if (isPickup) {"):upd.index("} else {")]


def _delivery_branch(upd: str) -> str:
    return upd[upd.index("} else {") : upd.index("const hint = $(\"trAdminHint\")")]


# ---------------------------------------------------------------------------
# 1. /chat HTML — 포장 주문 사장님 버튼 3단계
# ---------------------------------------------------------------------------

def test_chat_admin_controls_pickup_branch_uses_three_pickup_buttons(client):
    html = _chat_html(client)
    upd = _update_block(html)
    pickup = _pickup_branch(upd)

    # /admin 카드와 같은 포장 라벨 상수
    assert 'const ADMIN_PICKUP_STATUS_LABELS = { preparing: "준비 중", ready_for_pickup: "포장 완료", completed: "수령 완료" };' in html

    # 1) 준비 중 — 그대로
    assert 'configureBtn("trAdminPreparing", "준비 중", "preparing");' in pickup
    assert 'setBtn("trAdminPreparing", status === "pending", status === "preparing" ? "current" : "");' in pickup
    # 2) 둘째 칸(trAdminDelivering)을 [포장 완료]로 바꿔 ready_for_pickup 전환
    assert 'configureBtn("trAdminDelivering", "포장 완료", "ready_for_pickup");' in pickup
    assert 'setBtn("trAdminDelivering", status === "preparing", status === "ready_for_pickup" ? "current" : "");' in pickup
    # 3) [배달 도착] 칸은 숨긴다
    assert 'arrivedBtn.classList.add("hidden");' in pickup
    assert "arrivedBtn.hidden = true;" in pickup
    assert "arrivedBtn.disabled = true;" in pickup
    # 4) 넷째 칸(trAdminCompleted)은 [수령 완료]
    assert 'configureBtn("trAdminCompleted", "수령 완료", "completed");' in pickup
    assert 'setBtn("trAdminCompleted", status === "ready_for_pickup", status === "completed" ? "current" : "");' in pickup
    # 포장 분기 안에는 배달 버튼 라벨이 남아 있지 않다 (미노출)
    assert "배달 출발" not in pickup
    assert "배달 도착" not in pickup
    assert "배달 완료" not in pickup
    # 포장 분기에는 ajax/모달 등 배달 전용 동작이 없다
    assert "openDeliverEtaModal" not in pickup
    assert "mark-arrived" not in pickup


def test_chat_admin_controls_delivery_branch_keeps_four_delivery_buttons(client):
    """/🚚 배달 주문은 기존 4버튼(준비 중 · 배달 출발 · 배달 도착 · 배달 완료) 동작을 그대로 유지한다."""
    html = _chat_html(client)
    upd = _update_block(html)
    delivery = _delivery_branch(upd)

    assert 'configureBtn("trAdminPreparing", "준비 중", "preparing");' in delivery
    assert 'configureBtn("trAdminDelivering", "배달 출발", "delivering");' in delivery
    assert 'configureBtn("trAdminArrived", "배달 도착", "mark-arrived");' in delivery
    assert 'configureBtn("trAdminCompleted", "배달 완료", "completed");' in delivery
    # 기존 활성/비활성 규칙 그대로
    assert 'setBtn("trAdminPreparing", status === "pending", status === "preparing" ? "current" : "");' in delivery
    assert 'setBtn("trAdminDelivering", status === "preparing" && !isPickup, status === "delivering" ? "current" : "");' in delivery
    assert 'setBtn("trAdminArrived", status === "delivering" && !isPickup && !arrived, arrived && !isPickup && status !== "cancelled" ? "arrived" : "");' in delivery
    assert 'setBtn("trAdminCompleted", status === "delivering" || status === "ready_for_pickup", status === "completed" ? "current" : "");' in delivery
    # configureBtn 이 배달 버튼에서 hidden 을 해제하므로 다른 주문(포장)을 본 뒤에도 배달 4버튼이 복원된다
    assert 'btn.classList.remove("hidden");' in upd
    assert "btn.hidden = false;" in upd

    # 정적 마크업 기본값(배달 4버튼)은 그대로
    start = html.index('<div id="trAdminControls"')
    box = html[start:html.index('<div id="trDriverArrival"', start)]
    for btn_id, label, action in [
        ("trAdminPreparing", "준비 중", "preparing"),
        ("trAdminDelivering", "배달 출발", "delivering"),
        ("trAdminArrived", "배달 도착", "mark-arrived"),
        ("trAdminCompleted", "배달 완료", "completed"),
    ]:
        m = re.search(r'<button id="%s"[^>]*>([^<]*)</button>' % btn_id, box)
        assert m, btn_id
        assert m.group(1).strip() == label
        assert f'data-admin-action="{action}"' in m.group(0)


def test_chat_pickup_hint_no_longer_points_to_admin_order_board(client):
    html = _chat_html(client)
    upd = _update_block(html)
    assert "포장·방문예약 주문의 포장 완료는 사장님 주문판에서 처리해 주세요." not in html
    # 포장 주문 안내 문구는 비우고, 완료·취소 안내는 그대로
    assert 'if (status === "completed" || status === "cancelled") hint.textContent = "완료·취소된 주문은 상태를 바꿀 수 없어요.";' in upd
    assert 'else if (isPickup) hint.textContent = "";' in upd


def test_chat_run_admin_state_action_uses_pickup_labels_for_toast(client):
    html = _chat_html(client)
    run = html[
        html.index("async function runAdminStateAction(action, btn, extraBody, skipDeliverEtaModal)"):
        html.index("// ---- 🛵 배달 출발 · 도착 예정 시간(분) 확인 모달")
    ]
    assert 'const pickupOrder = !!(tracker.order && tracker.order.order_type === "pickup");' in run
    assert 'const label = (pickupOrder ? ADMIN_PICKUP_STATUS_LABELS[action] : ADMIN_STATUS_LABELS[action]) || action;' in run
    # 클릭 위임 리스너는 버튼의 data-admin-action 을 그대로 보낸다 (포장이면 ready_for_pickup·completed)
    assert 'runAdminStateAction(btn.getAttribute("data-admin-action") || "", btn);' in html


# ---------------------------------------------------------------------------
# 2. 백엔드 계약 — 포장 주문 3단계 상태 전환 API (/api/admin/orders/{id}/status)
# ---------------------------------------------------------------------------

VISIT_TIME = "2026-12-29 15:44"


def _create_pickup(client, **overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "",
        "address_detail": "",
        "order_type": "pickup",
        "visit_time": VISIT_TIME,
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    }
    payload.update(overrides)
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_pickup_order_three_step_status_api_matches_chat_pickup_buttons(client, tmp_store, stub_dk):
    """포장 주문 버튼이 보내는 preparing → ready_for_pickup → completed 가 백엔드에서 동작한다."""
    created = _create_pickup(client, session_id="pickup-chat-ui-0001")
    order_id = created["order_id"]
    assert created["order"]["order_type"] == "pickup"
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200

    prep = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert prep.status_code == 200, prep.text
    assert prep.json()["order"]["status"] == "preparing"

    # 포장 주문은 배달 출발(delivering)로 갈 수 없다 — 화면에서도 그 버튼을 쓰지 않는다
    deliver = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"})
    assert deliver.status_code == 409, deliver.text

    ready = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert ready.status_code == 200, ready.text
    assert ready.json()["order"]["status"] == "ready_for_pickup"
    assert ready.json()["order"]["status_label"] == "📦 포장 완료 (픽업 대기)"

    done = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert done.status_code == 200, done.text
    assert done.json()["order"]["status"] == "completed"
    assert done.json()["order"]["status_label"] == "수령 완료"
    assert tmp_store.get_order(order_id)["status"] == "completed"
