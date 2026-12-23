# -*- coding: utf-8 -*-
"""약사 관리자(/admin) — 로그인·세션 쿠키·주문 목록·상태 변경."""

from __future__ import annotations

import time

import pytest

import admin_auth
import server


def order_payload(name="홍길동", phone="090 123 4567"):
    return {
        "customer_name": name,
        "phone": phone,
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "문 앞에 놔주세요",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
    }


def login(client, password="woori7537"):
    return client.post("/api/admin/login", json={"password": password})


@pytest.fixture()
def logged_in(client):
    resp = login(client)
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


def test_admin_api_requires_login(client, tmp_store):
    assert client.get("/api/admin/me").json() == {
        "ok": True,
        "authenticated": False,
        "default_password": None,
        "session_ttl_seconds": admin_auth.SESSION_TTL_SECONDS,
        "ai_configured": False,
    }
    assert client.get("/api/admin/orders").status_code == 401
    assert client.post("/api/admin/orders/WR-20261221-001/status", json={"status": "preparing"}).status_code == 401

    # 엉뚱한 쿠키도 거부
    client.cookies.set(admin_auth.COOKIE_NAME, "eyJ4IjoxfQ.bad")
    bad = client.get("/api/admin/orders")
    assert bad.status_code == 401
    assert bad.json()["code"] == "unauthorized"
    client.cookies.clear()


def test_login_default_password_sets_httponly_cookie(client, tmp_store, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    wrong = login(client, "nope")
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "invalid_password"

    resp = login(client)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["default_password"] is True
    set_cookie = resp.headers.get("set-cookie", "")
    assert admin_auth.COOKIE_NAME + "=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.replace("Lax", "lax")
    assert "Secure" not in set_cookie  # 로컬 http 에서는 Secure 를 붙이지 않는다

    me = client.get("/api/admin/me").json()
    assert me["authenticated"] is True
    assert me["default_password"] is True
    assert client.get("/api/admin/orders").status_code == 200


def test_login_custom_admin_password(client, tmp_store, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "  super-secret-7537  ")
    assert login(client, "woori7537").status_code == 401  # 기본 비밀번호는 더 이상 통하지 않는다
    resp = login(client, "super-secret-7537")
    assert resp.status_code == 200
    assert resp.json()["default_password"] is False
    me = client.get("/api/admin/me").json()
    assert me["authenticated"] is True
    assert me["default_password"] is False
    assert client.get("/health").json()["admin_password"] == "custom"


def test_secure_cookie_behind_https_proxy(client, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    resp = client.post("/api/admin/login", json={"password": "woori7537"}, headers={"X-Forwarded-Proto": "https"})
    assert resp.status_code == 200
    assert "Secure" in resp.headers.get("set-cookie", "")


def test_login_lockout_after_repeated_failures(client, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    for _ in range(admin_auth.MAX_FAILED_ATTEMPTS):
        assert login(client, "wrong").status_code == 401
    locked = login(client, "wrong")
    assert locked.status_code == 429
    assert locked.json()["code"] == "locked_out"
    assert "Retry-After" in locked.headers
    # 잠긴 동안에는 맞는 비밀번호도 거절
    assert login(client, "woori7537").status_code == 429

    admin_auth.reset_rate_limits()
    assert login(client, "woori7537").status_code == 200


def test_successful_login_clears_failure_counter(client, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    for _ in range(admin_auth.MAX_FAILED_ATTEMPTS - 1):
        assert login(client, "wrong").status_code == 401
    assert login(client, "woori7537").status_code == 200
    # 카운터가 지워졌으므로 다시 실패해도 바로 잠기지 않는다
    assert login(client, "wrong").status_code == 401


def test_logout_clears_session(client, logged_in, tmp_store):
    assert client.get("/api/admin/me").json()["authenticated"] is True
    out = client.post("/api/admin/logout", json={})
    assert out.status_code == 200
    assert client.get("/api/admin/me").json()["authenticated"] is False
    assert client.get("/api/admin/orders").status_code == 401


def test_tampered_cookie_is_rejected(client, logged_in):
    good = client.cookies.get(admin_auth.COOKIE_NAME)
    body, sig = good.split(".", 1)
    replacement = ("A" if sig[0] != "A" else "B") + sig[1:]
    client.cookies.clear()
    client.cookies.set(admin_auth.COOKIE_NAME, body + "." + replacement)
    assert client.get("/api/admin/me").json()["authenticated"] is False
    assert client.get("/api/admin/orders").status_code == 401

    client.cookies.clear()
    client.cookies.set(admin_auth.COOKIE_NAME, "garbage")
    assert client.get("/api/admin/orders").status_code == 401


def test_session_token_expiry_and_password_change(monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    old_token = admin_auth.create_session(now=time.time() - admin_auth.SESSION_TTL_SECONDS - 5)
    assert admin_auth.verify_session(old_token) is None
    fresh = admin_auth.create_session()
    assert admin_auth.verify_session(fresh) is not None
    assert admin_auth.verify_session(None) is None
    assert admin_auth.verify_session("") is None

    # 비밀번호를 바꾸면 이전 세션은 무효
    monkeypatch.setenv("ADMIN_PASSWORD", "new-password")
    assert admin_auth.verify_session(fresh) is None


def test_admin_order_list_counts_and_filter(client, tmp_store, stub_dk, logged_in):
    o1 = client.post("/api/orders", json=order_payload()).json()["order_id"]
    o2 = client.post("/api/orders", json=order_payload(name="김하늘", phone="+84 366 551 106")).json()["order_id"]
    o3 = client.post("/api/orders", json=order_payload(name="Nguyen Van A")).json()["order_id"]

    data = client.get("/api/admin/orders").json()
    assert data["ok"] is True
    assert [o["order_id"] for o in data["orders"]] == [o3, o2, o1]  # 최신순
    assert data["counts"] == {"pending": 3, "preparing": 0, "delivering": 0, "ready_for_pickup": 0, "completed": 0, "cancelled": 0}
    first = data["orders"][-1]
    for field in ("customer_name", "phone", "address", "items", "total_vnd", "note", "payment_label", "created_at", "history"):
        assert field in first
    assert first["items"][0]["line_total_vnd"] == 105000
    assert first["created_at"].endswith("+07:00")

    # 상태 변경 후 필터
    client.post(f"/api/admin/orders/{o1}/status", json={"status": "preparing"})
    preparing = client.get("/api/admin/orders", params={"status": "preparing"}).json()
    assert [o["order_id"] for o in preparing["orders"]] == [o1]
    assert preparing["counts"]["preparing"] == 1 and preparing["counts"]["pending"] == 2
    assert client.get("/api/admin/orders", params={"status": "completed"}).json()["orders"] == []

    limited = client.get("/api/admin/orders", params={"limit": 2}).json()
    assert [o["order_id"] for o in limited["orders"]] == [o3, o2]

    assert client.get("/api/admin/orders", params={"status": "nonsense"}).status_code == 400


def test_admin_status_update_flows_to_customer_polling(client, tmp_store, stub_dk, logged_in):
    created = client.post("/api/orders", json=order_payload()).json()
    order_id, token = created["order_id"], created["order_token"]
    assert created["order"]["status"] == "pending"

    # 접수 확인 → 준비 중
    r1 = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["ok"] is True and d1["changed"] is True
    assert d1["order"]["status"] == "preparing"
    assert d1["order"]["status_label"] == "준비 중"
    assert [h["status"] for h in d1["order"]["history"]] == ["pending", "preparing"]

    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "preparing"
    assert polled["status_label"] == "준비 중"

    # 같은 상태를 다시 눌러도 성공(changed=False)
    again = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).json()
    assert again["ok"] is True and again["changed"] is False
    assert len(again["order"]["history"]) == 2

    # 배달 출발 → 완료 (한국어 별칭도 허용)
    r2 = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "배달 출발"})
    assert r2.json()["order"]["status"] == "delivering"
    r3 = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "완료"})
    assert r3.json()["order"]["status"] == "completed"

    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "completed"
    assert polled["status_label"] == "배달 완료"
    assert [h["status"] for h in polled["history"]] == ["pending", "preparing", "delivering", "completed"]
    # 진행 시각은 호치민 시간 ISO
    assert all(h["at"].endswith("+07:00") for h in polled["history"])

    # 완료된 주문은 더 이상 바꿀 수 없다
    blocked = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "invalid_transition"
    assert "완료" in blocked.json()["error"]


def test_admin_cancel_order_and_customer_sees_cancelled(client, tmp_store, stub_dk, logged_in):
    created = client.post("/api/orders", json=order_payload()).json()
    order_id, token = created["order_id"], created["order_token"]

    cancelled = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "취소"})
    assert cancelled.status_code == 200
    assert cancelled.json()["order"]["status"] == "cancelled"
    assert cancelled.json()["order"]["status_label"] == "취소"

    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "cancelled"
    assert polled["history"][-1]["label"] == "취소"

    blocked = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert blocked.status_code == 409


def test_admin_status_update_errors(client, logged_in):
    missing = client.post("/api/admin/orders/WR-20990101-001/status", json={"status": "preparing"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"

    bad = client.post("/api/admin/orders/WR-20990101-001/status", json={"status": "flying"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_status"

    no_body = client.post("/api/admin/orders/WR-20990101-001/status", content=b"not json", headers={"Content-Type": "application/json"})
    assert no_body.status_code == 400


def test_admin_amount_update_flows_to_customer_polling(client, tmp_store, stub_dk, logged_in):
    created = client.post("/api/orders", json=order_payload()).json()
    order_id, token = created["order_id"], created["order_token"]
    assert created["order"]["total_vnd"] == 105000
    assert created["order"]["original_total_vnd"] is None
    assert created["order"]["amount_adjustment_reason"] == ""

    polled0 = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled0["original_total_vnd"] is None and polled0["amount_adjustment_reason"] == ""

    # 약 추가 등으로 총금액 수정
    resp = client.post(
        f"/api/admin/orders/{order_id}/amount",
        json={"total_vnd": 155000, "reason": "약 추가 +50,000동"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    order = data["order"]
    assert order["total_vnd"] == 155000
    assert order["original_total_vnd"] == 105000
    assert order["amount_adjustment_reason"] == "약 추가 +50,000동"
    assert order["history"][-1]["status"] == "pending"
    assert order["history"][-1]["label"] == "금액 수정 (155,000동)"
    assert order["history"][-1]["note"] == "약 추가 +50,000동"

    # 고객 화면 폴링에도 수정된 총액과 조정 사유가 바로 반영된다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["total_vnd"] == 155000
    assert polled["original_total_vnd"] == 105000
    assert polled["amount_adjustment_reason"] == "약 추가 +50,000동"

    # /admin 주문 목록에도 반영된다
    listed = {o["order_id"]: o for o in client.get("/api/admin/orders").json()["orders"]}
    assert listed[order_id]["total_vnd"] == 155000
    assert listed[order_id]["original_total_vnd"] == 105000
    assert listed[order_id]["amount_adjustment_reason"] == "약 추가 +50,000동"

    # 준비 중·배달 출발 상태에서도 수정할 수 있고, 원래 금액은 첫 수정 전 금액 그대로
    client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"})
    again = client.post(
        f"/api/admin/orders/{order_id}/amount",
        json={"total_vnd": 165000, "reason": "약 추가 +10,000동"},
    )
    assert again.status_code == 200, again.text
    assert again.json()["order"]["total_vnd"] == 165000
    assert again.json()["order"]["original_total_vnd"] == 105000
    assert [h["label"] for h in again.json()["order"]["history"]] == [
        "접수 대기", "금액 수정 (155,000동)", "준비 중", "배달 출발", "금액 수정 (165,000동)"
    ]


def test_admin_amount_update_errors(client, tmp_store, stub_dk):
    # 로그인 없이 수정 → 401
    unauth = client.post("/api/admin/orders/WR-20990101-001/amount", json={"total_vnd": 100000})
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "unauthorized"

    assert login(client).status_code == 200
    created = client.post("/api/orders", json=order_payload()).json()
    order_id = created["order_id"]

    # 잘못된 금액 → 400 invalid_amount
    for bad in (-1, 100_000_001, "abc", 1.5, True, None):
        r = client.post(f"/api/admin/orders/{order_id}/amount", json={"total_vnd": bad})
        assert r.status_code == 400, (bad, r.text)
        assert r.json()["code"] == "invalid_amount"
    # 본문이 JSON 이 아니어도 400
    no_body = client.post(
        f"/api/admin/orders/{order_id}/amount",
        content=b"not json",
        headers={"Content-Type": "application/json"},
    )
    assert no_body.status_code == 400 and no_body.json()["code"] == "invalid_amount"
    # 사유가 200자를 넘으면 400
    long_reason = client.post(
        f"/api/admin/orders/{order_id}/amount", json={"total_vnd": 110000, "reason": "가" * 201}
    )
    assert long_reason.status_code == 400
    # 실패한 요청 뒤에도 원래 금액 그대로
    assert tmp_store.get_order(order_id)["total_vnd"] == 105000

    # 없는 주문 → 404
    missing = client.post("/api/admin/orders/WR-20990101-001/amount", json={"total_vnd": 110000})
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"

    # 완료된 주문 → 409 invalid_status_transition
    for status in ("preparing", "delivering", "completed"):
        client.post(f"/api/admin/orders/{order_id}/status", json={"status": status})
    done = client.post(f"/api/admin/orders/{order_id}/amount", json={"total_vnd": 110000, "reason": "약 추가"})
    assert done.status_code == 409
    assert done.json()["code"] == "invalid_status_transition"
    assert "배달 완료" in done.json()["error"]
    assert tmp_store.get_order(order_id)["total_vnd"] == 105000

    # 취소된 주문 → 409 invalid_status_transition
    second = client.post("/api/orders", json=order_payload()).json()
    client.post(f"/api/admin/orders/{second['order_id']}/status", json={"status": "cancelled"})
    cancelled = client.post(f"/api/admin/orders/{second['order_id']}/amount", json={"total_vnd": 110000})
    assert cancelled.status_code == 409
    assert cancelled.json()["code"] == "invalid_status_transition"
