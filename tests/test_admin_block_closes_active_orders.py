# -*- coding: utf-8 -*-
"""🚫 /admin 주문 차단 — 진행 중 주문은 자동으로 닫고 '주문 차단 리스트'·주문 내역 검색에만 남긴다.

연욱님 요청 (사진: `전체 1`·`준비 중 1` 탭에 `🚫 차단됨` 배지가 붙은 `WR-20261229-002` 가 남아 있음):
- "차단되면 주문차단리스트에만 표시되고 사장주문판 접수되어있는거 닫아줘"

동작 계약:
1. POST /api/admin/blocked-customers (주문 차단)
   - 차단 기록은 기존처럼 주문 차단 리스트에 저장·표시.
   - 해당 전화번호의 활성 주문(pending·preparing·delivering·ready_for_pickup)을 자동 취소
     (cancel_reason='주문 차단') → 사장님 주문판(전체·접수 대기·준비 중·배달 출발·포장 완료)과
     '주문 취소건' 탭·건수에서 즉시 사라진다.
   - 응답의 cancelled_orders 로 /admin 이 즉시 그 주문을 목록에서 빼고 새로 불러온다.
   - 연결된 채팅 세션도 customer_blocked=True 로 표시되어 손님 /chat 이 차단 화면으로 전환된다.
2. 이미 차단된 손님의 활성 주문이 남아 있는 예전 데이터(예: WR-20261229-002)는
   GET /api/admin/orders 시점에 자동으로 닫히고 주문판에서 사라진다 (주문 내역 검색에는 보존).
3. 차단을 해제해도 이미 닫힌 주문은 부활하지 않는다.
"""

from __future__ import annotations

import orders as orders_mod

BLOCK_REASON = "주문 차단"


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _block(client, phone="090 123 4567", order_id=""):
    return client.post(
        "/api/admin/blocked-customers",
        json={"name": "홍길동", "phone": phone, "reason": "반복 취소", "order_id": order_id},
    )


def _board_ids(payload, status):
    return [o["order_id"] for o in payload["orders"] if o["status"] == status]


def _search(client, q="090 123 4567"):
    resp = client.get("/api/admin/orders/search", params={"q": q})
    assert resp.status_code == 200, resp.text
    return resp.json()["orders"]


# ---------------------------------------------------------------------------
# 1. 주문 차단 실행 — 활성 주문(접수 대기·준비 중·배달 출발) 자동 종료
# ---------------------------------------------------------------------------

def test_block_cancels_pending_order_and_removes_it_from_admin_board(client, tmp_store, stub_dk):
    sid = "blk-active-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)

    # 차단 전 — 전체·접수 대기 탭에 보인다
    before = client.get("/api/admin/orders").json()
    assert order_id in _board_ids(before, "pending")
    assert before["counts"]["pending"] == 1

    resp = _block(client, phone="+84 90 123 4567", order_id=order_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["created"] is True
    # 주문 차단 리스트에 정상 저장·표시
    assert any(b["phone_norm"] == "0901234567" for b in body["blocked_customers"])
    assert body["cancelled_orders"] == [
        {"order_id": order_id, "status": "cancelled", "cancel_reason": BLOCK_REASON}
    ]

    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "cancelled"
    assert stored["cancel_reason"] == BLOCK_REASON

    # 주문판 전체·접수 대기·준비 중·배달 출발·포장 완료 어디에도 없고 건수도 0
    after = client.get("/api/admin/orders").json()
    assert order_id not in [o["order_id"] for o in after["orders"]]
    assert after["counts"]["pending"] == 0
    assert after["counts"]["preparing"] == 0
    assert after["counts"]["delivering"] == 0
    assert after["counts"]["ready_for_pickup"] == 0
    # 주문 취소건 탭·건수에도 올리지 않는다
    assert after["counts"]["cancelled"] == 0
    assert order_id not in _board_ids(after, "cancelled")
    # 상태 필터로 직접 조회해도 차단으로 닫힌 주문은 없다
    for status in ("all", "pending", "preparing", "delivering", "ready_for_pickup", "cancelled"):
        filtered = client.get("/api/admin/orders", params={"status": status}).json()["orders"]
        assert all(o["order_id"] != order_id for o in filtered), status

    # 주문 내역 검색에는 남는다 (이름·전화번호)
    found = next(o for o in _search(client) if o["order_id"] == order_id)
    assert found["status"] == "cancelled"
    assert found["cancel_reason"] == BLOCK_REASON

    # 연결된 채팅 세션도 차단 상태 — 손님 /chat 차단 화면·메시지 403
    session = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert session["customer_blocked"] is True
    chat = client.post("/api/chat", json={"session_id": sid, "messages": [{"role": "user", "content": "있나요"}]})
    assert chat.status_code == 403
    assert chat.json()["code"] == "customer_blocked"


def test_block_cancels_delivering_order_even_though_normal_cancel_is_blocked(client, tmp_store, stub_dk):
    """배달 출발(delivering) 중인 주문도 주문 차단 시에는 자동으로 닫힌다."""
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"}).status_code == 200

    # 일반 취소 사유로는 delivering 주문을 취소할 수 없다 (기존 규칙 유지)
    normal = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled", "reason": "무응답"})
    assert normal.status_code == 409

    resp = _block(client, order_id=order_id)
    assert resp.status_code == 200, resp.text
    assert resp.json()["cancelled_orders"] == [
        {"order_id": order_id, "status": "cancelled", "cancel_reason": BLOCK_REASON}
    ]
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "cancelled" and stored["cancel_reason"] == BLOCK_REASON
    after = client.get("/api/admin/orders").json()
    assert order_id not in [o["order_id"] for o in after["orders"]]
    assert after["counts"]["delivering"] == 0
    assert after["counts"]["cancelled"] == 0


def test_block_cancels_pickup_order_in_preparing_and_ready_for_pickup(client, tmp_store, stub_dk):
    """포장·방문예약 주문도 준비 중·포장 완료 상태에서 차단하면 자동으로 닫힌다."""
    payload = {
        "customer_name": "홍길동", "phone": "090 123 4567", "address": "", "address_detail": "",
        "order_type": "pickup", "visit_time": "2026-12-29 15:44", "payment_method": "bank_transfer",
        "note": "", "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2}],
    }
    first = client.post("/api/orders", json=payload)
    assert first.status_code == 201, first.text
    oid1 = first.json()["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{oid1}/status", json={"status": "preparing"}).status_code == 200

    # 같은 전화번호의 두 번째 포장 주문은 준비 중 → 포장 완료
    second = client.post("/api/orders", json=payload)
    assert second.status_code == 201, second.text
    oid2 = second.json()["order_id"]
    assert client.post(f"/api/admin/orders/{oid2}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{oid2}/status", json={"status": "ready_for_pickup"}).status_code == 200

    resp = _block(client, order_id=oid1)
    assert resp.status_code == 200, resp.text
    closed_ids = {o["order_id"] for o in resp.json()["cancelled_orders"]}
    assert closed_ids == {oid1, oid2}
    for oid in (oid1, oid2):
        o = tmp_store.get_order(oid)
        assert o["status"] == "cancelled" and o["cancel_reason"] == BLOCK_REASON
    after = client.get("/api/admin/orders").json()
    assert oid1 not in [o["order_id"] for o in after["orders"]]
    assert oid2 not in [o["order_id"] for o in after["orders"]]
    assert after["counts"]["preparing"] == 0 and after["counts"]["ready_for_pickup"] == 0
    assert after["counts"]["cancelled"] == 0


def test_block_does_not_touch_other_customers_or_completed_orders(client, tmp_store, stub_dk):
    mine = _create(client, phone="090 123 4567")
    other = _create(client, phone="091 765 4321")
    _admin_login(client)
    # 내 완료 주문은 그대로 보관 (배달 종료건 탭 대상)
    mine2 = _create(client, phone="090 123 4567")
    for oid in (mine["order_id"], mine2["order_id"]):
        assert client.post(f"/api/admin/orders/{oid}/status", json={"status": "preparing"}).status_code == 200
    # 하나만 완료 처리
    done = mine["order_id"]
    assert client.post(f"/api/admin/orders/{done}/status", json={"status": "delivering"}).status_code == 200
    assert client.post(f"/api/admin/orders/{done}/status", json={"status": "completed"}).status_code == 200

    resp = _block(client, order_id=mine2["order_id"])
    assert resp.status_code == 200
    assert resp.json()["cancelled_orders"] == [
        {"order_id": mine2["order_id"], "status": "cancelled", "cancel_reason": BLOCK_REASON}
    ]
    # 완료 주문은 손대지 않는다
    assert tmp_store.get_order(done)["status"] == "completed"
    # 다른 손님의 활성 주문은 그대로
    assert tmp_store.get_order(other["order_id"])["status"] == "pending"
    after = client.get("/api/admin/orders").json()
    assert other["order_id"] in [o["order_id"] for o in after["orders"]]
    assert after["counts"]["pending"] == 1
    assert after["counts"]["cancelled"] == 0
    searched = {o["order_id"]: o for o in _search(client)}
    assert searched[done]["status"] == "completed"   # 완료 주문은 검색에 그대로 보관


# ---------------------------------------------------------------------------
# 2. 기존 데이터(예: WR-20261229-002) — 이미 차단된 손님의 활성 주문은 조회 시 자동 종료
# ---------------------------------------------------------------------------

def test_already_blocked_customer_active_order_is_closed_on_admin_orders_fetch(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    # 예전 방식(서버 자동 종료 없이 차단 목록에만 번호가 있는 상태)을 재현
    tmp_store.add_blocked_customer("홍길동", "090 123 4567", "개인사정으로 인한 주문취소", order_id)
    assert tmp_store.get_order(order_id)["status"] == "preparing"

    board = client.get("/api/admin/orders").json()
    assert all(o["order_id"] != order_id for o in board["orders"])
    assert board["counts"]["preparing"] == 0
    assert board["counts"]["cancelled"] == 0
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "cancelled"
    assert stored["cancel_reason"] == BLOCK_REASON
    # 주문 내역 검색·차단 리스트에서는 확인 가능
    found = next(o for o in _search(client) if o["order_id"] == order_id)
    assert found["status"] == "cancelled" and found["cancel_reason"] == BLOCK_REASON
    assert any(b["phone_norm"] == "0901234567" for b in client.get("/api/admin/blocked-customers").json()["blocked_customers"])


def test_unblock_does_not_revive_block_cancelled_order(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    resp = _block(client, order_id=order_id)
    assert resp.status_code == 200
    blocked_id = resp.json()["customer"]["id"]
    removed = client.delete(f"/api/admin/blocked-customers/{blocked_id}")
    assert removed.status_code == 200, removed.text
    assert tmp_store.get_order(order_id)["status"] == "cancelled"
    board = client.get("/api/admin/orders").json()
    assert all(o["order_id"] != order_id for o in board["orders"])
    assert board["counts"]["pending"] == 0 and board["counts"]["cancelled"] == 0
    # 같은 번호로 새 주문은 다시 가능
    again = client.post("/api/orders", json=order_payload())
    assert again.status_code == 201, again.text


# ---------------------------------------------------------------------------
# 3. /admin 화면 — 차단 성공 시 목록·건수를 즉시 갱신
# ---------------------------------------------------------------------------

def test_admin_html_block_submit_refreshes_board_when_active_orders_closed(client):
    html = client.get("/admin").text
    fn = html[
        html.index("async function submitBlockModal() {"):
        html.index("// ---- 🚫 주문 차단 리스트 모달 (조회 · 직접 추가 · 메모 수정 · 차단 해제) ----")
    ]
    assert "const cancelledOrders = Array.isArray(res.data.cancelled_orders) ? res.data.cancelled_orders : [];" in fn
    assert "const cancelledIds = new Set(cancelledOrders.map((o) => String((o && o.order_id) || o || \"\")));" in fn
    assert "state.orders = state.orders.filter((o) => !cancelledIds.has(String(o.order_id)));" in fn
    assert "if (cancelledCount) await loadOrders(false);" in fn
    assert "진행 중 주문 " in fn and "건을 닫았어요" in fn
    # 서버 계약 문자열
    assert "BLOCK_CANCEL_REASON = \"주문 차단\"" in open("orders.py", encoding="utf-8").read()
