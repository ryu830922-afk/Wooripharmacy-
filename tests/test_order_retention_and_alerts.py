# -*- coding: utf-8 -*-
"""🛡️ 화면 꺼짐 방지 · 닫기 경고 · 도착 알림 · 내 주문 찾기 + 🚨 기사 도착 후 5분 미응답 경고."""

from __future__ import annotations

import re
import sqlite3

import pytest

import orders as orders_mod

VN_TZ = orders_mod.VN_TZ


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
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


def _driver_token(store, order_id):
    return store.get_order(order_id)["driver_token"]


def _set_order_fields(store, order_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields.keys())
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute(
            f"UPDATE orders SET {sets} WHERE order_id = ?",
            list(fields.values()) + [order_id],
        )
        conn.commit()
    finally:
        conn.close()


def _backdate_driver_arrived(store, order_id, seconds_ago):
    from datetime import datetime as _dt, timedelta

    old = (_dt.now(VN_TZ) - timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
    _set_order_fields(store, order_id, driver_arrived_at=old)


# ---------------------------------------------------------------------------
# 1. 전화번호 정규화 (베트남 +84 · 한국 +82 변형 포함)
# ---------------------------------------------------------------------------

def test_normalize_phone_key_variants():
    assert orders_mod.normalize_phone_key("+84 90 123 4567") == "0901234567"
    assert orders_mod.normalize_phone_key("090-123-4567") == "0901234567"
    assert orders_mod.normalize_phone_key("0084 90 123 4567") == "0901234567"
    assert orders_mod.normalize_phone_key("+82 10-5154-2208") == "01051542208"
    assert orders_mod.normalize_phone_key("010-5154-2208") == "01051542208"
    assert orders_mod.normalize_phone_key("0082 10 5154 2208") == "01051542208"
    assert orders_mod.normalize_phone_key("") == ""
    assert orders_mod.normalize_phone_key("abc") == ""


# ---------------------------------------------------------------------------
# 2. 📋 내 주문 찾기 API — POST/GET · 정규화 일치 · 최소 노출 · tracking_token
# ---------------------------------------------------------------------------

def test_order_lookup_by_phone_returns_order_id_and_tracking_token(client, tmp_store, stub_dk):
    created = _create(client, phone="090 123 4567")
    order_id = created["order_id"]
    order_token = created["order_token"]

    # +84 변형으로 조회해도 같은 주문을 찾는다
    resp = client.post("/api/orders/lookup", json={"phone": "+84 90 123 4567"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["order_id"] == order_id
    assert data["tracking_token"] == order_token
    assert data["track_path"] == f"/chat?order={order_id}&token={order_token}"
    summary = data["summary"]
    assert summary["order_id"] == order_id
    assert summary["status"] == "pending" and summary["status_label"]
    assert summary["total_vnd"] == created["order"]["total_vnd"]
    assert summary["item_count"] == 1 and "타이레놀 500mg" in summary["items_summary"]
    # 개인정보 최소 노출 — 주소·전화번호·기사 토큰은 응답에 없다
    assert "address" not in summary and "phone" not in summary
    assert "driver_token" not in resp.text

    # tracking_token 으로 주문 진행 상태 조회 가능
    polled = client.get(f"/api/orders/{order_id}", params={"token": data["tracking_token"]})
    assert polled.status_code == 200 and polled.json()["order"]["order_id"] == order_id

    # GET ?phone= 변형도 동작한다
    got = client.get("/api/orders/lookup", params={"phone": "090-123-4567"})
    assert got.status_code == 200 and got.json()["order_id"] == order_id

    # 다른 번호 · 형식 오류
    assert client.post("/api/orders/lookup", json={"phone": "090 999 9999"}).status_code == 404
    assert client.post("/api/orders/lookup", json={"phone": "1234"}).status_code == 400
    assert client.post("/api/orders/lookup", json={"phone": "1234"}).json()["code"] == "invalid_phone"


def test_order_lookup_korean_phone_variants(client, tmp_store, stub_dk):
    created = _create(client, phone="+82 10-5154-2208")
    resp = client.post("/api/orders/lookup", json={"phone": "01051542208"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["order_id"] == created["order_id"]


def test_order_lookup_prefers_active_and_excludes_cancelled(client, tmp_store, stub_dk):
    # A: 완료된 주문
    a = _create(client, phone="090 123 4567")
    a_id = a["order_id"]
    done = client.post(f"/api/driver/{a_id}/complete", json={"token": _driver_token(tmp_store, a_id)})
    assert done.status_code == 200 and done.json()["order"]["status"] == "completed"

    # B: 진행 중 주문 → 진행 중인 주문 우선
    b = _create(client, phone="090 123 4567")
    b_id = b["order_id"]
    found = client.post("/api/orders/lookup", json={"phone": "090 123 4567"}).json()
    assert found["order_id"] == b_id and found["summary"]["status"] == "pending"

    # B 취소 → 취소된 주문은 제외하고 최근 24시간 내 완료 A 를 돌려준다
    _admin_login(client)
    cancelled = client.post(f"/api/admin/orders/{b_id}/status", json={"status": "cancelled"})
    assert cancelled.status_code == 200
    found2 = client.post("/api/orders/lookup", json={"phone": "090 123 4567"}).json()
    assert found2["order_id"] == a_id and found2["summary"]["status"] == "completed"


def test_order_lookup_ignores_completed_older_than_24h(client, tmp_store, stub_dk):
    created = _create(client, phone="090 123 4567")
    order_id = created["order_id"]
    assert client.post(
        f"/api/driver/{order_id}/complete", json={"token": _driver_token(tmp_store, order_id)}
    ).status_code == 200
    old = (orders_mod.datetime.now(VN_TZ) - orders_mod.timedelta(hours=25)).isoformat(timespec="seconds")
    _set_order_fields(tmp_store, order_id, updated_at=old)
    assert client.post("/api/orders/lookup", json={"phone": "090 123 4567"}).status_code == 404


# ---------------------------------------------------------------------------
# 3. 👋 도착 확인(ack-arrival) + 🚨 기사 도착 후 5분 미응답 규칙
# ---------------------------------------------------------------------------

def test_ack_arrival_api_and_5min_unanswered_rule(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]
    token = created["order_token"]
    dtoken = _driver_token(tmp_store, order_id)

    # 기사 도착 전에는 도착 확인 불가
    early = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert early.status_code == 409
    assert early.json()["code"] == "arrival_not_recorded"

    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert arrived.status_code == 200

    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["customer_arrival_ack_at"] == ""
    assert polled["arrival_unanswered_5m"] is False
    assert isinstance(polled["arrival_elapsed_seconds"], int) and polled["arrival_elapsed_seconds"] >= 0

    # 4분 전 도착 → 아직 5분 미응답 아님
    _backdate_driver_arrived(tmp_store, order_id, 240)
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["arrival_elapsed_seconds"] >= 235
    assert polled["arrival_elapsed_seconds"] < 300
    assert polled["arrival_unanswered_5m"] is False

    # 5분 1초 전 도착 + 미응답 → 빨간 경고 대상
    _backdate_driver_arrived(tmp_store, order_id, 301)
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["arrival_elapsed_seconds"] >= 301
    assert polled["arrival_unanswered_5m"] is True

    # 사장님 주문판 응답에도 같은 필드가 내려온다
    _admin_login(client)
    admin_orders = client.get("/api/admin/orders").json()["orders"]
    card = [o for o in admin_orders if o["order_id"] == order_id][0]
    assert card["arrival_unanswered_5m"] is True
    assert card["customer_arrival_ack_at"] == ""
    assert card["arrival_elapsed_seconds"] >= 301

    # 잘못된 토큰은 404
    bad = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": "nope"})
    assert bad.status_code == 404

    # 손님 '확인했어요' → ack 기록 + 5분 미응답 해제 + 이력 1건
    ack = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert ack.status_code == 200, ack.text
    body = ack.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["customer_arrival_ack_at"].endswith("+07:00")
    assert body["arrival_unanswered_5m"] is False
    assert body["order"]["customer_arrival_ack_at"] == body["customer_arrival_ack_at"]
    assert "driver_token" not in body["order"]
    stored = tmp_store.get_order(order_id)
    acks = [h for h in stored["history"] if h.get("label") == orders_mod.CUSTOMER_ARRIVAL_ACK_EVENT_LABEL]
    assert len(acks) == 1

    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["customer_arrival_ack_at"] == body["customer_arrival_ack_at"]
    assert polled["arrival_unanswered_5m"] is False

    # 두 번 눌러도 중복 이력이 생기지 않는다
    again = client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert len([
        h for h in tmp_store.get_order(order_id)["history"]
        if h.get("label") == orders_mod.CUSTOMER_ARRIVAL_ACK_EVENT_LABEL
    ]) == 1

    # 관리자 주문판에서도 해제 확인
    card = [o for o in client.get("/api/admin/orders").json()["orders"] if o["order_id"] == order_id][0]
    assert card["arrival_unanswered_5m"] is False


def test_arrival_unanswered_is_false_when_completed_or_cancelled(client, tmp_store, stub_dk):
    # 완료된 주문 → 5분 지났어도 미응답 아님
    a = _create(client)
    a_id = a["order_id"]
    dtoken = _driver_token(tmp_store, a_id)
    assert client.post(f"/api/driver/{a_id}/arrive", json={"token": dtoken}).status_code == 200
    _backdate_driver_arrived(tmp_store, a_id, 301)
    assert client.get(f"/api/orders/{a_id}", params={"token": a["order_token"]}).json()["order"]["arrival_unanswered_5m"] is True
    assert client.post(f"/api/driver/{a_id}/complete", json={"token": dtoken}).status_code == 200
    done = client.get(f"/api/orders/{a_id}", params={"token": a["order_token"]}).json()["order"]
    assert done["status"] == "completed"
    assert done["arrival_unanswered_5m"] is False
    assert done["arrival_elapsed_seconds"] >= 301

    # 취소된 주문 → 미응답 아님
    b = _create(client)
    b_id = b["order_id"]
    assert client.post(f"/api/driver/{b_id}/arrive", json={"token": _driver_token(tmp_store, b_id)}).status_code == 200
    _backdate_driver_arrived(tmp_store, b_id, 301)
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{b_id}/status", json={"status": "cancelled"}).status_code == 200
    cancelled = client.get(f"/api/orders/{b_id}", params={"token": b["order_token"]}).json()["order"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["arrival_unanswered_5m"] is False


def test_ack_arrival_auto_recorded_when_customer_chats_after_arrival(client, tmp_store, stub_dk):
    sid = "ack-chat-session-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    server_session = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert server_session.status_code == 200
    # 직원 직접 답변 모드로 두어 AI 호출 없이 손님 메시지만 저장하게 한다
    import server as server_mod

    server_mod.chat_session_store.set_staff_takeover(sid, True)
    assert client.post(
        f"/api/driver/{order_id}/arrive", json={"token": _driver_token(tmp_store, order_id)}
    ).status_code == 200
    _backdate_driver_arrived(tmp_store, order_id, 301)
    assert client.get(
        f"/api/orders/{order_id}", params={"token": created["order_token"]}
    ).json()["order"]["arrival_unanswered_5m"] is True

    chat = client.post("/api/chat", json={
        "session_id": sid,
        "messages": [{"role": "user", "content": "네 확인했어요"}],
    })
    assert chat.status_code == 200, chat.text
    polled = client.get(f"/api/orders/{order_id}", params={"token": created["order_token"]}).json()["order"]
    assert polled["customer_arrival_ack_at"] != ""
    assert polled["arrival_unanswered_5m"] is False


# ---------------------------------------------------------------------------
# 4. /chat · /admin HTML — 화면 꺼짐 방지·닫기 경고·알림·내 주문 찾기 UI
# ---------------------------------------------------------------------------

def test_chat_page_has_wakelock_unload_guard_notifications_and_lookup(client):
    html = client.get("/chat").text
    # 🛡️ Screen Wake Lock
    assert 'navigator.wakeLock.request("screen")' in html
    assert "visibilitychange" in html
    assert "wakeLockBadge" in html and "화면 꺼짐 방지 켜짐" in html and "wakeLockToggle" in html
    # 🚪 실수로 창 닫기/새로고침 방지
    assert "beforeunload" in html
    assert 'ev.returnValue = "";' in html
    assert "hasActiveTrackedOrder()" in html
    # 🔔 도착 알림 (Notification + 차임 + 진동)
    assert "Notification.requestPermission" in html
    assert "🔔 도착 알림 받기" in html and "✅ 도착 알림 켜짐" in html
    assert "trNotifyBtn" in html
    assert "new Notification" in html and "showNotification" in html
    assert "playChime" in html and "navigator.vibrate([200, 100, 200])" in html
    assert "배달기사가 도착했습니다!" in html and "✅ 배달 완료" in html
    # 🚨 기사 도착 후 5분 미응답 경고 + 확인했어요
    assert "arrival_unanswered_5m" in html
    assert "🚨 기사님 도착 후 5분이 지났어요! 바로 확인해 주세요." in html
    assert "ack-arrival" in html and "확인했어요" in html and "✅ 도착 확인 완료" in html
    assert ".tr-arrival.urgent" in html and "#fef2f2" in html and "#dc2626" in html
    # 📋 내 주문 · 🔗 주문 링크 복사 · 전화번호로 내 주문 찾기
    assert 'id="myOrderBtn"' in html and "📋 내 주문" in html
    assert "/api/orders/lookup" in html and 'id="lookupModal"' in html
    assert "🔗 주문 링크 복사" in html and "trCopyLinkBtn" in html
    assert "/chat?order=" in html and "history.replaceState" in html
    assert "readOrderFromUrl" in html
    # 표준 manifest + 경량 Service Worker
    assert 'rel="manifest" href="/manifest.json"' in html
    assert 'navigator.serviceWorker.register("/sw.js", { scope: "/" })' in html
    # 진행 중 상태 목록
    assert 'const ACTIVE_ORDER_STATUSES = ["pending", "preparing", "delivering", "ready_for_pickup"];' in html


def test_admin_page_has_arrival_unanswered_red_badge_and_alert(client):
    html = client.get("/admin").text
    assert "arrival_unanswered_5m" in html
    assert "🚨 도착 후 5분 미응답" in html
    assert "🚨 기사 도착 후 5분 미응답" in html
    assert "arrival-unanswered" in html
    assert "arrival-unanswered-badge" in html and "arrival-unanswered-box" in html
    assert "playArrivalUnansweredAlert" in html
    assert "scheduleUrgentChime" in html
    assert "showAdminBrowserNotification" in html
    assert "Notification.requestPermission" in html
    assert 'id="notifyBtn"' in html
    assert "seenArrivalUnanswered" in html
    assert "customer_arrival_ack_at" in html
    assert 'navigator.serviceWorker.register("/sw.js", { scope: "/" })' in html


def test_manifest_sw_and_icon_routes(client):
    manifest = client.get("/manifest.json")
    assert manifest.status_code == 200
    assert "manifest+json" in manifest.headers["content-type"] or "json" in manifest.headers["content-type"]
    data = manifest.json()
    assert data["start_url"] == "/chat"
    assert data["display"] == "standalone"
    assert data["name"].startswith("우리약국")
    assert any(icon["src"] for icon in data["icons"])
    assert any(icon.get("sizes") == "192x192" for icon in data["icons"])

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "javascript" in sw.headers["content-type"]
    assert sw.headers.get("service-worker-allowed") == "/"
    assert "showNotification" in sw.text and "notificationclick" in sw.text
    assert "show-notification" in sw.text

    icon = client.get("/icon.svg")
    assert icon.status_code == 200 and "image/svg+xml" in icon.headers["content-type"]
    png = client.get("/icon-192.png")
    assert png.status_code == 200 and "image/png" in png.headers["content-type"]


@pytest.mark.parametrize("path", ["/chat", "/admin", "/driver/WR-20261223-001"])
def test_inline_js_parses_all_pages(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]
    assert scripts, path
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)


def test_sw_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    esprima.parseScript(resp.text)
