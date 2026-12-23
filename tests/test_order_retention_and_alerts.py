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
    # 🔔 도착 알림은 사장님 주문판에서 보낸다 — 손님 화면에는 예전 '도착 알림 받기' 버튼 대신
    #    인라인 카드의 [🔔 소리·알림 켜기] 버튼(오디오 해제 + 배너 알림 권한 요청)을 둔다
    assert "🔔 도착 알림 받기" not in html and "trNotifyBtn" not in html
    assert "✅ 도착 알림 켜짐" not in html
    assert "Notification.requestPermission" in html and "requestNotificationPermissionIfSupported" in html
    assert 'id="soundAlertBtn"' in html and "🔔 소리·알림 켜기" in html
    # 손님 제스처로 Web Audio(AudioContext)를 조용히 깨워 두고, 사장님 도착 알림 신호에 차임 + 진동 + 카드 안내
    assert "unlockAudioOnGesture" in html and '"pointerdown"' in html and '"touchstart"' in html
    assert "function playPingChime()" in html and "function fireManualArrivalPing(" in html
    assert "manual_arrival_ping_at" in html and "manual_arrival_ping_count" in html
    assert "🔔 약국에서 도착 알림을 보냈어요" in html
    assert 'id="trManualPing"' in html and "📦 주문 진행 상태" in html
    assert "new Notification" in html and "showNotification" in html
    assert "playChime" in html and "navigator.vibrate([200, 100, 200])" in html
    assert "배달기사가 도착했습니다!" in html and "✅ 배달 완료" in html
    # 🚨 기사 도착 후 5분 미응답 경고 + 확인했어요
    assert "arrival_unanswered_5m" in html
    assert "🚨 기사님 도착 후 5분이 지났어요! 바로 확인해 주세요." in html
    assert "ack-arrival" in html and "확인했어요" in html and "✅ 도착 확인 완료" in html
    assert ".tr-arrival.urgent" in html and "#fef2f2" in html and "#dc2626" in html
    # 📋 상단 헤더 '내 주문' 버튼은 제거됨 — 헤더에 버튼·문구가 남지 않는다 (모바일 영업 상태 문구 공간 확보)
    header = html[html.index('<header class="topbar">'):html.index("</header>", html.index('<header class="topbar">'))]
    assert 'id="myOrderBtn"' not in html and "myorder-btn" not in html
    assert 'id="myOrderBtn"' not in header and "📋 내 주문" not in header
    assert 'id="cartBtn"' in header and "장바구니" in header
    # 🔗 '주문 링크 복사' 버튼·안내 문구는 제거됨 · 전화번호로 내 주문 찾기(모달·API)와 주문 링크 진입·복구는 그대로 유지
    assert "/api/orders/lookup" in html and 'id="lookupModal"' in html
    assert "🔗 주문 링크 복사" not in html and "trCopyLinkBtn" not in html and "trCopyHint" not in html
    assert "복사한 링크를 다른 브라우저" not in html and "handleCopyOrderLink" not in html
    assert "location.origin + \"/chat?order=\"" not in html
    assert "/chat?order=" in html and "history.replaceState" in html
    assert "readOrderFromUrl" in html and "startTracker(orderFromUrl.order_id, orderFromUrl.token, null)" in html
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


# ---------------------------------------------------------------------------
# 5. 🔔 사장님 도착 알림(ping-arrival) — 손님 /chat 카드에서 소리·진동으로 울림
# ---------------------------------------------------------------------------

def test_admin_ping_arrival_requires_auth_and_updates_order(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]
    token = created["order_token"]

    # 인증 없으면 401
    unauth = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "unauthorized"

    # 초기값
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["manual_arrival_ping_at"] == ""
    assert polled["manual_arrival_ping_count"] == 0

    _admin_login(client)
    first = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["ok"] is True
    assert body["manual_arrival_ping_count"] == 1
    assert body["manual_arrival_ping_at"].endswith("+07:00")
    assert body["order"]["manual_arrival_ping_count"] == 1

    # 공개 주문 조회 응답에도 반영 — 손님 /chat 폴링이 이 값으로 알림을 울린다
    polled_resp = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert "driver_token" not in polled_resp.text
    polled = polled_resp.json()["order"]
    assert polled["manual_arrival_ping_count"] == 1
    assert polled["manual_arrival_ping_at"] == body["manual_arrival_ping_at"]

    # 여러 번 다시 울릴 수 있다 — 누를 때마다 count 증가 + 이력 1건씩
    second = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert second.status_code == 200, second.text
    assert second.json()["manual_arrival_ping_count"] == 2

    stored = tmp_store.get_order(order_id)
    pings = [
        h for h in stored["history"]
        if str(h.get("label", "")).startswith(orders_mod.MANUAL_ARRIVAL_PING_EVENT_LABEL)
    ]
    assert len(pings) == 2
    assert "(1회)" in pings[0]["label"] and "(2회)" in pings[1]["label"]

    # 사장님 주문판 목록에도 반영
    card = [o for o in client.get("/api/admin/orders").json()["orders"] if o["order_id"] == order_id][0]
    assert card["manual_arrival_ping_count"] == 2

    # 없는 주문 → 404
    missing = client.post("/api/admin/orders/WR-00000000-999/ping-arrival", json={})
    assert missing.status_code == 404

    # 완료·취소된 주문은 409
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    done = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert done.status_code == 409
    assert done.json()["code"] == "invalid_status_transition"


def test_ping_arrival_columns_migrate_existing_db(tmp_path):
    """예전 orders.db (manual_arrival_ping_* 열이 없는 DB) 에도 자동 마이그레이션으로 열이 더해진다."""
    import sqlite3

    import server as server_mod

    db_path = tmp_path / "old_orders.db"
    # 현재 스키마로 주문 1건을 만든 뒤 새 열만 빼서 '예전 DB' 상태를 만든다
    store = orders_mod.OrderStore(str(db_path))
    created, _order = store.create_order(
        {
            "customer_name": "홍길동",
            "phone": "090 123 4567",
            "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
            "payment_method": "bank_transfer",
            "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
            "subtotal_vnd": 105000,
        }
    )
    order_id = created["order_id"]
    conn = sqlite3.connect(db_path)
    conn.execute("ALTER TABLE orders DROP COLUMN manual_arrival_ping_at")
    conn.execute("ALTER TABLE orders DROP COLUMN manual_arrival_ping_count")
    conn.commit()
    conn.close()

    migrated = orders_mod.OrderStore(str(db_path))
    order, changed = migrated.ping_arrival(order_id)
    assert changed is True
    assert order["manual_arrival_ping_count"] == 1
    assert order["manual_arrival_ping_at"].endswith("+07:00")
    public = server_mod._public_order(order)
    assert public["manual_arrival_ping_count"] == 1
    assert public["manual_arrival_ping_at"] == order["manual_arrival_ping_at"]


# ---------------------------------------------------------------------------
# 6. /chat · /admin HTML — 채팅창 인라인 주문 진행 상태 카드 (팝업 모달 제거) · 404 정리 · 채팅 가능
# ---------------------------------------------------------------------------

def test_chat_page_inline_order_tracker_without_modal_and_404_cleanup(client):
    html = client.get("/chat").text

    # ① 차단형 팝업 모달(#trackerModal) 제거 → 채팅창(#chatList) 안 인라인 카드
    assert "trackerModal" not in html
    assert 'id="trackerModal"' not in html
    start = html.index('<section id="tracker"')
    end = html.index("<!-- 📋 내 주문 찾기", start)
    card = html[start:end]
    assert card.startswith('<section id="tracker" class="inline-tracker-card hidden"')
    assert 'aria-modal="true"' not in card
    assert 'class="modal"' not in card and 'class="modal ' not in card and 'class="modal-card' not in card
    for marker in [
        'id="trOrderId"', 'id="trStatus"', 'id="trSteps"', 'id="trSummary"', 'id="trMeta"',
        'id="trAddBtn"', 'id="trAddNotice"', 'id="wakeLockBadge"', 'id="wakeLockToggle"',
        'id="trDriverArrival"', 'id="trArrivalAckBtn"', 'id="trArrivalUrgent"', 'id="trThankYou"',
        'id="trManualPing"', "우리약국을 이용해주셔서 감사합니다",
    ]:
        assert marker in card, marker
    # '주문 링크 복사' 버튼은 인라인 카드에서 제거됨
    assert 'id="trCopyLinkBtn"' not in card and "🔗 주문 링크 복사" not in card
    # 도착 알림 받기 버튼은 손님 화면에 없다 — 사장님 주문판에서 보낸다
    assert "도착 알림 받기" not in html and "trNotifyBtn" not in html

    # ② 채팅창 위 얇은 고정 상태 바 — WR-... · 상태 · [진행 상태 보기]
    assert 'id="orderStatusBar"' in html and 'id="osbOrderId"' in html and 'id="osbStatus"' in html
    assert 'id="osbViewBtn"' in html and "진행 상태 보기" in html
    assert "function updateOrderStatusBar(order)" in html
    assert "scrollToTrackerCard(true)" in html

    # ③ 404(사라진 주문) → 폴링 중단 · localStorage 정리 · 닫기 경고/화면 꺼짐 방지 해제 · 안내 말풍선 1줄
    fn = html[html.index("function handleOrderNotFound(orderId)"):html.index("async function pollOrder()")]
    assert "clearInterval(tracker.timer)" in fn
    assert "localStorage.removeItem(ORDER_KEY)" in fn
    assert "updateWakeLock()" in fn
    assert 'addMessage("assistant", ORDER_NOT_FOUND_NOTICE_TEXT)' in fn
    assert "이전 주문 정보를 찾을 수 없어요. 새로 주문하시거나 아래 채팅으로 문의해 주세요." in html
    poll = html[html.index("async function pollOrder()"):html.index("// ---- 🛵 배달 기사 실시간 위치", html.index("async function pollOrder()"))]
    assert "resp.status === 404" in poll
    assert 'data.code === "not_found"' in poll and 'data.code === "order_not_found"' in poll
    assert "handleOrderNotFound(polledId)" in poll
    # 복원 시 '불러오는 중…' 카드를 먼저 띄우지 않는다 (첫 폴링 성공 후에만 카드 표시)
    restore = html[html.index("function restoreTracker()"):html.index("// ---- welcome ----")]
    assert 'document.body.style.overflow' not in restore
    assert 'classList.remove("hidden")' not in restore

    # ④ 주문 진행 중에도 채팅 가능 — 트래커가 body 스크롤을 잠그지 않고, 채팅 입력창은 그대로
    start_fn = html[html.index("function startTracker(orderId, token, order)"):html.index("function stopTracker(clearSaved)")]
    assert "document.body.style.overflow" not in start_fn
    assert "mountTrackerCard();" in start_fn
    assert 'id="chatInput"' in html and 'id="sendBtn"' in html
    assert 'id="chatPhotoBtn"' in html and 'id="quickChips"' in html
    assert 'id="chatForm"' in html
    # 카드 중복 생성 방지 · 제자리 업데이트 (이미 보이면 다시 붙이지 않고 스크롤도 안 한다)
    mount = html[html.index("function mountTrackerCard(opts)"):html.index("function scrollToTrackerCard(smooth)")]
    assert "if (!wasShown) list.appendChild(card);" in mount
    assert "if (!wasShown && !options.silentScroll) scrollToTrackerCard(false);" in mount
    assert "list.appendChild(card)" in mount and mount.count("appendChild") == 1
    # 📋 내 주문 → 인라인 카드로 부드럽게 스크롤, 없으면 전화번호로 내 주문 찾기 모달
    my = html[html.index("function openMyOrder()"):html.index("function openLookupModal()")]
    assert "mountTrackerCard({ silentScroll: true });" in my
    assert "scrollToTrackerCard(true);" in my
    assert "openLookupModal();" in my

    # ⑤ 화면 꺼짐 방지 — 진행 중 주문이 있으면 페이지가 열려 있는 동안 유지
    assert "return hasActiveTrackedOrder() && !wakeLock.userDisabled;" in html


def test_admin_page_has_ping_arrival_button(client):
    html = client.get("/admin").text
    assert "/ping-arrival" in html
    assert "🔔 도착 알림" in html
    assert "sendArrivalPing" in html
    assert "✅ 도착 알림을 보냈어요" in html
    assert "manual_arrival_ping_count" in html and "manual_arrival_ping_at" in html
    assert "ping-act" in html
    # 진행 중 주문(preparing / ready_for_pickup / delivering 등)에만 표시 — 완료·취소 제외
    assert 'if (status !== "completed" && status !== "cancelled") {' in html
