# -*- coding: utf-8 -*-
"""🛵 배달기사 도착·위치 사진·완료 · 완료 감사 문구 · 주문 취소 사유 · 주문 차단 손님 · 증상 '~약' 키워드."""

from __future__ import annotations

import base64
import re
import sqlite3

import pytest

import medicine_lookup
import orders as orders_mod

TINY_PHOTO = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 120).decode("ascii")


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "문 앞에 놔주세요",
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


def _driver_token(tmp_store, order_id):
    return tmp_store.get_order(order_id)["driver_token"]


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


# ---------------------------------------------------------------------------
# 1. 🛵 배달기사 도착 — 도착 시각 기록 + 손님 채팅창 '배달기사가 도착했습니다.'
# ---------------------------------------------------------------------------

def test_driver_arrive_records_time_and_saves_customer_chat_notice(client, tmp_store, stub_dk):
    sid = "drv-arrive-session-0001"
    data = _create(client, session_id=sid)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    driver_token = _driver_token(tmp_store, order_id)

    # 토큰 검증 — 틀린 토큰/없는 주문
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": "nope"}).status_code == 403
    assert client.post("/api/driver/WR-20990101-001/arrive", json={"token": driver_token}).status_code == 404

    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": driver_token})
    assert arrived.status_code == 200, arrived.text
    body = arrived.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["driver_arrived_at"].endswith("+07:00")
    assert body["order"]["driver_arrived_at"] == body["driver_arrived_at"]
    assert "driver_token" not in body["order"]
    assert body["chat_notice_sent"] is True

    stored = tmp_store.get_order(order_id)
    assert stored["driver_arrived_at"] == body["driver_arrived_at"]
    assert any(h["label"] == orders_mod.DRIVER_ARRIVED_EVENT_LABEL for h in stored["history"])

    # 손님 5초 폴링 주문 응답에도 도착 시각이 보인다
    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert polled["driver_arrived_at"] == body["driver_arrived_at"]
    assert "driver_token" not in polled

    # 손님 채팅 세션에 '배달기사가 도착했습니다. (도착 HH:MM)' 가 assistant 메시지로 저장된다
    msgs = _session_messages(client, sid)
    notices = [m for m in msgs if orders_mod.is_driver_arrived_chat_message(m["text"])]
    assert len(notices) == 1 and notices[0]["role"] == "assistant"

    # 두 번 눌러도 중복 이력·중복 알림이 생기지 않는다
    again = client.post(f"/api/driver/{order_id}/arrive", json={"token": driver_token})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    assert len([m for m in _session_messages(client, sid) if orders_mod.is_driver_arrived_chat_message(m["text"])]) == 1
    assert len([h for h in tmp_store.get_order(order_id)["history"] if h["label"] == orders_mod.DRIVER_ARRIVED_EVENT_LABEL]) == 1


@pytest.mark.parametrize("final_status", ["completed", "cancelled"])
def test_driver_arrive_blocked_for_finished_orders(client, tmp_store, stub_dk, final_status):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)
    if final_status == "completed":
        assert client.post(f"/api/driver/{order_id}/complete", json={"token": driver_token}).status_code == 200
    else:
        _admin_login(client)
        assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": driver_token})
    assert resp.status_code == 409
    assert resp.json()["code"] == "invalid_status_transition"


# ---------------------------------------------------------------------------
# 2. 📷 도착 위치 사진 업로드 — 유효 이미지 저장·공개 조회 / 잘못된 파일 거부
# ---------------------------------------------------------------------------

def test_driver_photo_upload_saves_and_is_visible_to_customer_and_admin(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    driver_token = _driver_token(tmp_store, order_id)

    uploaded = client.post(
        f"/api/driver/{order_id}/photo",
        json={"token": driver_token, "photo_data_url": TINY_PHOTO},
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["ok"] is True
    assert body["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert body["driver_arrival_photo_at"].endswith("+07:00")
    assert body["order"]["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert "driver_token" not in body["order"]

    # 손님 폴링 응답에 도착 위치 사진이 포함된다
    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert polled["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert polled["driver_arrival_photo_at"] == body["driver_arrival_photo_at"]
    assert "driver_token" not in polled

    # 사장님 주문 카드에도 도착 위치 사진이 포함된다
    _admin_login(client)
    card = next(o for o in client.get("/api/admin/orders").json()["orders"] if o["order_id"] == order_id)
    assert card["driver_arrival_photo_data_url"] == TINY_PHOTO

    stored = tmp_store.get_order(order_id)
    assert stored["driver_arrival_photo_data_url"] == TINY_PHOTO
    assert any(h["label"] == orders_mod.DRIVER_ARRIVED_PHOTO_EVENT_LABEL for h in stored["history"])


@pytest.mark.parametrize(
    "photo",
    [
        "",
        None,
        "not-a-data-url",
        "data:text/plain;base64," + base64.b64encode(b"hello").decode("ascii"),
        "data:image/jpeg;base64,@@@not-base64@@@",
        "data:image/jpeg;base64," + base64.b64encode(b"x" * (orders_mod.MAX_PHOTO_BYTES + 10)).decode("ascii"),
    ],
)
def test_driver_photo_rejects_invalid_files(client, tmp_store, stub_dk, photo):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)
    payload = {"token": driver_token}
    if photo is not None:
        payload["photo_data_url"] = photo
    resp = client.post(f"/api/driver/{order_id}/photo", json=payload)
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_photo"
    assert tmp_store.get_order(order_id)["driver_arrival_photo_data_url"] == ""


def test_driver_photo_requires_token_and_open_order(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)
    assert client.post(f"/api/driver/{order_id}/photo", json={"token": "bad", "photo_data_url": TINY_PHOTO}).status_code == 403
    assert client.post(
        "/api/driver/WR-20990101-001/photo", json={"token": driver_token, "photo_data_url": TINY_PHOTO}
    ).status_code == 404
    bad_json = client.post(
        f"/api/driver/{order_id}/photo", content=b"nope", headers={"Content-Type": "application/json"}
    )
    assert bad_json.status_code == 400 and bad_json.json()["code"] == "bad_json"

    _admin_login(client)
    client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"})
    closed = client.post(f"/api/driver/{order_id}/photo", json={"token": driver_token, "photo_data_url": TINY_PHOTO})
    assert closed.status_code == 409


# ---------------------------------------------------------------------------
# 3. ✅ 배달 완료 — completed 전환 + 손님 채팅창 감사 문구 1회 저장 (중복 방지)
# ---------------------------------------------------------------------------

def test_driver_complete_sets_completed_and_sends_thanks_once(client, tmp_store, stub_dk, monkeypatch):
    # 📦 [배달 종료건] 탭은 베트남 ‘오늘’ 완료된 주문만 보여 준다 — 테스트의 고정 시각(2026-12-21 12:00 월)과 완료 시각을 맞춘다.
    monkeypatch.setattr(orders_mod, "now_vn", lambda now=None: "2026-12-21T12:00:00+07:00")
    sid = "drv-complete-session-0001"
    data = _create(client, session_id=sid)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    driver_token = _driver_token(tmp_store, order_id)

    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"}).status_code == 200

    done = client.post(f"/api/driver/{order_id}/complete", json={"token": driver_token})
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["status"] == "completed" and body["status_label"] == "배달 완료"
    assert body["thanks_notice_sent"] is True
    assert body["order"]["status"] == "completed"

    # 손님 주문 폴링 → completed
    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert polled["status"] == "completed" and polled["status_label"] == "배달 완료"
    assert "thanks_notice_sent" not in polled

    # 손님 채팅 세션에 감사 문구가 딱 1개 저장된다
    msgs = _session_messages(client, sid)
    thanks = [m for m in msgs if m["text"] == "우리약국을 이용해주셔서 감사합니다"]
    assert len(thanks) == 1 and thanks[0]["role"] == "assistant"

    # 다시 완료 버튼 → changed False, 감사 문구 중복 저장 없음
    again = client.post(f"/api/driver/{order_id}/complete", json={"token": driver_token})
    assert again.status_code == 200
    assert again.json()["changed"] is False and again.json()["thanks_notice_sent"] is False
    assert len([m for m in _session_messages(client, sid) if m["text"] == "우리약국을 이용해주셔서 감사합니다"]) == 1

    # 사장님 주문 목록에서 completed 로 넘어가고 전체 탭 필터 대상이 된다
    listed = client.get("/api/admin/orders").json()
    card = next(o for o in listed["orders"] if o["order_id"] == order_id)
    assert card["status"] == "completed"
    assert listed["counts"]["completed"] >= 1


def test_driver_complete_rejected_for_cancelled_and_bad_token(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)
    assert client.post(f"/api/driver/{order_id}/complete", json={"token": "bad"}).status_code == 403
    assert client.post("/api/driver/WR-20990101-001/complete", json={"token": driver_token}).status_code == 404

    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    resp = client.post(f"/api/driver/{order_id}/complete", json={"token": driver_token})
    assert resp.status_code == 409
    assert resp.json()["code"] == "invalid_status_transition"


def test_admin_complete_sends_thanks_once_and_driver_complete_does_not_duplicate(client, tmp_store, stub_dk):
    sid = "admin-complete-session-0001"
    data = _create(client, session_id=sid)
    order_id = data["order_id"]
    driver_token = _driver_token(tmp_store, order_id)

    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"}).status_code == 200
    completed = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert completed.status_code == 200
    assert completed.json()["order"]["status"] == "completed"
    assert completed.json()["thanks_notice_sent"] is True

    msgs = _session_messages(client, sid)
    assert len([m for m in msgs if m["text"] == "우리약국을 이용해주셔서 감사합니다"]) == 1

    # 기사 완료 버튼을 다시 눌러도 감사 문구가 또 생기지 않는다
    again = client.post(f"/api/driver/{order_id}/complete", json={"token": driver_token})
    assert again.status_code == 200 and again.json()["changed"] is False
    assert len([m for m in _session_messages(client, sid) if m["text"] == "우리약국을 이용해주셔서 감사합니다"]) == 1

    # 강사님이 같은 completed 로 또 바꿔도 중복 없음
    again_admin = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert again_admin.status_code == 200 and again_admin.json()["changed"] is False
    assert len([m for m in _session_messages(client, sid) if m["text"] == "우리약국을 이용해주셔서 감사합니다"]) == 1


# ---------------------------------------------------------------------------
# 4. 🚫 주문 취소 사유 (무응답 / 재고소진)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("reason", ["무응답", "재고소진"])
def test_admin_cancel_with_reason_is_stored_in_order_and_events(client, tmp_store, stub_dk, reason):
    data = _create(client)
    order_id = data["order_id"]
    customer_token = data["order_token"]
    _admin_login(client)

    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled", "reason": reason})
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["status"] == "cancelled"
    assert order["cancel_reason"] == reason
    assert order["history"][-1]["status"] == "cancelled"
    assert order["history"][-1]["note"] == reason
    assert reason in order["history"][-1]["label"]

    stored = tmp_store.get_order(order_id)
    assert stored["cancel_reason"] == reason
    assert stored["history"][-1]["note"] == reason

    # 손님 폴링에도 취소 사유가 전달된다
    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert polled["status"] == "cancelled"
    assert polled["cancel_reason"] == reason


def test_admin_cancel_reason_validation_and_optional(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    _admin_login(client)

    bad = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled", "reason": "그냥"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_cancel_reason"
    # 잘못된 사유로는 취소되지 않는다
    assert tmp_store.get_order(order_id)["status"] == "pending"

    # 사유 없이 취소(기존 호환) → 200, cancel_reason 빈 문자열
    ok = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"})
    assert ok.status_code == 200
    assert ok.json()["order"]["cancel_reason"] == ""
    assert ok.json()["order"]["history"][-1]["label"] == "취소"


def test_admin_cancel_reason_also_accepts_note_key(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    _admin_login(client)
    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "취소", "note": "재고소진"})
    assert resp.status_code == 200
    assert resp.json()["order"]["cancel_reason"] == "재고소진"


# ---------------------------------------------------------------------------
# 5. 🚫 주문 차단 손님 — 이름·전화번호·차단 이유만 별도 보관 · 재주문 403 · 해제
# ---------------------------------------------------------------------------

def test_blocked_customer_flow(client, tmp_store, stub_dk):
    first = _create(client)
    order_id = first["order_id"]
    first_token = first["order_token"]

    # 로그인 없이는 차단 리스트 API 사용 불가
    assert client.get("/api/admin/blocked-customers").status_code == 401
    assert client.post("/api/admin/blocked-customers", json={"name": "홍길동", "phone": "090 123 4567"}).status_code == 401
    _admin_login(client)

    # 차단 추가 — +84 변형으로 넣어도 같은 비교 키로 저장된다
    added = client.post(
        "/api/admin/blocked-customers",
        json={"name": "홍길동", "phone": "+84 90 123 4567", "reason": "무응답 잦음", "order_id": order_id},
    )
    assert added.status_code == 200, added.text
    body = added.json()
    assert body["ok"] is True and body["created"] is True
    item = body["customer"]
    assert set(item.keys()) == {"id", "customer_name", "phone_raw", "phone_norm", "reason", "blocked_at", "order_id"}
    assert item["customer_name"] == "홍길동"
    assert item["phone_norm"] == "0901234567"
    assert item["reason"] == "무응답 잦음"
    assert item["blocked_at"].endswith("+07:00")
    assert "address" not in str(item).lower()
    blocked_id = item["id"]

    listed = client.get("/api/admin/blocked-customers").json()
    assert listed["count"] == 1 and len(listed["blocked_customers"]) == 1
    # 저장된 항목은 이름·전화번호·이유만 (주소 등 다른 개인정보 없음)
    assert "푸미흥" not in str(listed)

    # 🚫 차단 시 진행 중이던 주문(pending)은 서버가 자동으로 닫는다 (사유 '주문 차단')
    assert body["cancelled_orders"] == [{"order_id": order_id, "status": "cancelled", "cancel_reason": "주문 차단"}]
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "cancelled"
    assert stored["cancel_reason"] == "주문 차단"
    # 사장님 주문판(전체·접수 대기·준비 중·배달 출발·포장 완료·주문 취소건)에서는 사라지고 건수도 줄어든다
    board = client.get("/api/admin/orders").json()
    assert all(o["order_id"] != order_id for o in board["orders"])
    assert board["counts"]["pending"] == 0
    assert board["counts"]["cancelled"] == 0
    # 주문 내역 검색에는 남아 있어 나중에 확인할 수 있다
    searched = client.get("/api/admin/orders/search", params={"q": "090 123 4567"}).json()["orders"]
    found = next(o for o in searched if o["order_id"] == order_id)
    assert found["status"] == "cancelled" and found["cancel_reason"] == "주문 차단"

    # 같은 번호(하이픈·+84 변형 포함) 재주문 → 403 customer_blocked
    for phone in ("090 123 4567", "090-123-4567", "+84 90 123 4567", "+84901234567"):
        blocked = client.post("/api/orders", json=order_payload(phone=phone))
        assert blocked.status_code == 403, (phone, blocked.text)
        assert blocked.json()["code"] == "customer_blocked"
        assert blocked.json()["error"] == "주문이 제한된 연락처입니다. 약국에 직접 문의해 주세요."

    # 다른 번호는 정상 주문 가능
    other = client.post("/api/orders", json=order_payload(phone="091 765 4321"))
    assert other.status_code == 201

    # 차단된 손님의 기존 주문에는 약 추가도 막힌다
    add_items = client.post(
        f"/api/orders/{order_id}/add-items",
        json={"token": first_token, "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 1}]},
    )
    assert add_items.status_code == 403
    assert add_items.json()["code"] == "customer_blocked"

    # 같은 번호를 다시 추가하면 중복 없이 이유 메모만 갱신된다
    again = client.post(
        "/api/admin/blocked-customers",
        json={"name": "홍길동", "phone": "090 123 4567", "reason": "반복 취소"},
    )
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["customer"]["id"] == blocked_id
    assert again.json()["customer"]["reason"] == "반복 취소"
    assert client.get("/api/admin/blocked-customers").json()["count"] == 1

    # 메모 수정 (PATCH)
    patched = client.patch(f"/api/admin/blocked-customers/{blocked_id}", json={"reason": "욕설·항의"})
    assert patched.status_code == 200
    assert patched.json()["customer"]["reason"] == "욕설·항의"
    assert client.get("/api/admin/blocked-customers").json()["blocked_customers"][0]["reason"] == "욕설·항의"
    # 메모 비우기 허용
    cleared = client.patch(f"/api/admin/blocked-customers/{blocked_id}", json={"reason": ""})
    assert cleared.status_code == 200 and cleared.json()["customer"]["reason"] == ""

    # 차단 해제 → 다시 주문 가능 · 과거 차단으로 닫힌 주문은 부활하지 않는다(주문판에 다시 나오지 않음)
    removed = client.delete(f"/api/admin/blocked-customers/{blocked_id}")
    assert removed.status_code == 200 and removed.json()["removed"] is True
    assert client.get("/api/admin/blocked-customers").json()["count"] == 0
    assert tmp_store.get_order(order_id)["status"] == "cancelled"
    board_after = client.get("/api/admin/orders").json()
    assert all(o["order_id"] != order_id for o in board_after["orders"])
    searched_after = client.get("/api/admin/orders/search", params={"q": "090 123 4567"}).json()["orders"]
    found_after = next(o for o in searched_after if o["order_id"] == order_id)
    assert found_after["customer_blocked"] is False
    ok = client.post("/api/orders", json=order_payload(phone="090 123 4567"))
    assert ok.status_code == 201


def test_blocked_customer_validation_and_errors(client, tmp_store, stub_dk):
    _admin_login(client)
    assert client.post("/api/admin/blocked-customers", json={"name": "", "phone": "090 123 4567"}).json()["code"] == "invalid_name"
    assert client.post("/api/admin/blocked-customers", json={"name": "홍길동", "phone": "12"}).json()["code"] == "invalid_phone"
    assert client.post("/api/admin/blocked-customers", json={"name": "홍길동", "phone": 12345}).json()["code"] == "invalid_phone"
    assert client.post("/api/admin/blocked-customers", json={"name": "홍길동", "phone": "090 123 4567", "reason": 123}).json()["code"] == "invalid_reason"
    assert client.post(
        "/api/admin/blocked-customers",
        content=b"nope",
        headers={"Content-Type": "application/json"},
    ).status_code == 400

    assert client.patch("/api/admin/blocked-customers/999", json={"reason": "x"}).status_code == 404
    assert client.delete("/api/admin/blocked-customers/999").status_code == 404
    assert client.delete("/api/admin/blocked-customers/abc").status_code == 400
    assert client.patch("/api/admin/blocked-customers/1", json={"reason": "x" * 400}).json()["code"] == "invalid_reason"


def test_blocked_customers_table_migrates_reason_column(tmp_path):
    """예전 blocked_customers 표(reason 열 없음)에 reason 열을 안전하게 더한다."""
    db_path = str(tmp_path / "old_blocked.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE blocked_customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT NOT NULL DEFAULT '',
            phone_raw TEXT NOT NULL DEFAULT '',
            phone_norm TEXT NOT NULL UNIQUE,
            blocked_at TEXT NOT NULL
        );
        INSERT INTO blocked_customers (customer_name, phone_raw, phone_norm, blocked_at)
        VALUES ('기존차단', '090 000 0000', '0900000000', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db_path)
    try:
        items = store.list_blocked_customers()
        assert len(items) == 1
        assert items[0]["customer_name"] == "기존차단"
        assert items[0]["reason"] == ""
        updated = store.update_blocked_customer_reason(items[0]["id"], "메모")
        assert updated["reason"] == "메모"
        assert store.is_customer_blocked("+84 90 000 0000") is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. 화면(HTML) — 기사 페이지·손님 채팅·사장님 주문판 UI + 인라인 JS esprima
# ---------------------------------------------------------------------------

def _inline_scripts(html: str) -> list[str]:
    return [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]


def test_driver_page_has_arrive_photo_complete_buttons_in_korean_and_vietnamese(client):
    html = client.get("/driver/WR-20261223-001", params={"token": "abc"}).text
    assert "🛵 배달기사 도착했습니다" in html and "Đã đến nơi" in html
    assert "📷 위치 사진 찍기" in html and "Chụp ảnh giao hàng" in html
    assert "✅ 배달 완료" in html and "Đã giao hàng" in html
    assert 'accept="image/*"' in html and 'capture="environment"' in html
    assert '"/api/driver/" + encodeURIComponent(ORDER_ID) + "/" + path' in html
    assert 'postDriverAction("arrive"' in html and 'postDriverAction("photo"' in html and 'postDriverAction("complete"' in html
    assert "compressImageFile" in html and "canvas.toDataURL" in html
    assert "driver_arrived_at" in html and "driver_arrival_photo_data_url" in html
    # 완료·취소된 주문은 버튼 비활성
    assert "completeBtn.disabled = busy.complete || final;" in html
    # 📷 위치 사진을 먼저 찍어야 도착 버튼이 열린다 (사진 없으면 disabled)
    assert "arriveBtn.disabled = busy.arrive || final || !hasPhoto;" in html


def test_chat_page_has_arrival_photo_thankyou_and_cancel_reason(client):
    html = client.get("/chat").text
    assert 'id="trDriverArrival"' in html and 'id="trDriverArrivalPhoto"' in html
    assert "function updateTrackerArrival(order)" in html
    assert "🛵 배달기사가 도착했습니다." in html
    assert "order.driver_arrived_at" in html and "order.driver_arrival_photo_data_url" in html
    assert 'id="trThankYou"' in html and "우리약국을 이용해주셔서 감사합니다" in html
    assert 'thankBox.classList.toggle("hidden", status !== "completed")' in html
    assert "order.cancel_reason" in html
    assert '(사유: ' in html
    assert "주문이 취소되었습니다." in html
    # 감사 문구는 서버가 채팅 세션에 저장 → 3초 세션 폴링으로 assistant 말풍선 표시
    assert "function pollSessionMessages()" in html and "function handlePolledMessage(msg)" in html


def test_admin_page_has_cancel_reason_modal_and_block_ui(client):
    html = client.get("/admin").text
    assert 'id="cancelModal"' in html and 'id="cancelReasonNoResponse"' in html and 'id="cancelReasonOutOfStock"' in html
    assert "무응답" in html and "재고소진" in html
    assert "openCancelModal" in html and "submitCancelReason" in html
    assert '{ status: "cancelled", label: "주문 취소", cls: "danger" }' in html
    assert "cancel_reason" in html and "취소 사유: " in html
    assert 'id="blockedBtn"' in html and "🚫 주문 차단 리스트" in html
    assert 'id="blockedModal"' in html and 'id="blockModal"' in html
    assert 'id="blockReasonInput"' in html and 'id="blockAddReason"' in html
    assert "차단 이유 메모" in html and "메모 수정" in html
    assert "/api/admin/blocked-customers" in html
    assert "차단됨" in html and "customer_blocked" in html
    assert "cancel-reason-badge" in html
    # 기사 도착 위치 사진이 사장님 주문 카드에 표시된다
    assert "order.driver_arrival_photo_data_url" in html and "배달기사 도착 위치 사진" in html
    # 직원 공유(Zalo) 문구에 배달기사 전용 링크가 반드시 포함된다
    share_start = html.index("function buildOrderShareText(order)")
    share_end = html.index("async function copyTextToClipboard", share_start)
    share = html[share_start:share_end]
    assert 'lines.push("🛵 배달기사 전용 링크: " + location.origin + order.driver_share_path);' in share


@pytest.mark.parametrize("path", ["/admin", "/chat", "/driver/WR-20261223-001"])
def test_inline_js_parses_without_syntax_errors_all_pages(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = _inline_scripts(html)
    assert scripts, path
    for src in scripts:
        if not src.strip():
            continue
        esprima.parseScript(src)


# ---------------------------------------------------------------------------
# 7. 💊 증상 키워드에 '약'이 붙은 형태 — 생리통약·두통약·치통약·몸살약 등 즉시 단일 카테고리
# ---------------------------------------------------------------------------

_LIVE_CATEGORIES = [
    ("52616", "증상별15세이상성인조제약(전문의약품)"),
    ("92026", "감기/장염약 combo(일반의약품)"),
    ("75742", "진통해열/소염제"),
    ("75746", "종합감기약/에키나포스(감기증상치료제)"),
    ("75755", "기침,가래 목 감기약"),
    ("52593", "코감기약/알러지비염/알러지약/코세척제"),
    ("52589", "제산제/역류성식도염/소화제"),
    ("75769", "설사 지사제/위경련 및 복통약"),
    ("52609", "치질약/변비약"),
    ("52599", "근육이완제/파스류"),
]
_LIVE_DESCRIPTIONS = {
    "제산제/역류성식도염/소화제": "속쓰림, 소화불량, 복부팽만,구토,구역 증상",
    "설사 지사제/위경련 및 복통약": "설사, 위경련, 복통 증상",
    "기침,가래 목 감기약": "기침, 가래, 인후통, 목 불편함 증상",
    "코감기약/알러지비염/알러지약/코세척제": "콧물, 코막힘, 재채기, 알러지 증상",
    "종합감기약/에키나포스(감기증상치료제)": "열, 두통, 몸살, 기침, 가래, 콧물, 코막힘, 재채기 종합적인 증상일때",
    "치질약/변비약": "치질, 변비 증상",
    "근육이완제/파스류": "근육통 증상",
}


class _SymptomCategoryDeliveryK:
    shop_id = "7537"
    cache_ttl = 45.0

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.categories = [
            {"id": cid, "name": name, "is_hidden": False, "description": _LIVE_DESCRIPTIONS.get(name, "")}
            for cid, name in _LIVE_CATEGORIES
        ]

    def get_categories(self):
        self.calls.append(("get_categories",))
        return {"shop_id": self.shop_id, "categories": [dict(c) for c in self.categories]}

    def search_products(self, query, limit=10, *, with_description=True):
        self.calls.append(("search_products", query))
        return {"items": []}

    def get_all_products(self):
        return {"products": []}, 0.0, False


@pytest.mark.parametrize(
    "text, expected_category",
    [
        ("생리통", "진통해열/소염제"),
        ("생리통약", "진통해열/소염제"),
        ("생리통이 심해요", "진통해열/소염제"),
        ("두통약", "진통해열/소염제"),
        ("치통약", "진통해열/소염제"),
        ("관절통약", "진통해열/소염제"),
        ("진통제", "진통해열/소염제"),
        ("해열제", "진통해열/소염제"),
        ("소염제", "진통해열/소염제"),
        ("위염약", "제산제/역류성식도염/소화제"),
        ("위통약", "설사 지사제/위경련 및 복통약"),
        ("복통약", "설사 지사제/위경련 및 복통약"),
        ("설사약", "설사 지사제/위경련 및 복통약"),
        ("변비약", "치질약/변비약"),
        ("치질약", "치질약/변비약"),
        ("인후통약", "기침,가래 목 감기약"),
        ("목통약", "기침,가래 목 감기약"),
        ("근육통약", "근육이완제/파스류"),
        ("역류성식도염약", "제산제/역류성식도염/소화제"),
        ("속쓰림약", "제산제/역류성식도염/소화제"),
        ("소화불량약", "제산제/역류성식도염/소화제"),
    ],
)
def test_symptom_keyword_with_약_matches_single_category(text, expected_category):
    dk = _SymptomCategoryDeliveryK()
    medicine_lookup.reset_menu_index()
    result = medicine_lookup.lookup_medicine_message(text, dk)
    assert result is not None and result["found"] is True, text
    assert result["code"] == "medicine_lookup_found"
    assert result["categories"] == [expected_category], text
    assert result["reply"] == (
        f"전체메뉴에 카테고리 {expected_category} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    )
