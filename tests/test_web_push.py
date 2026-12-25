# -*- coding: utf-8 -*-
"""📲 잠금화면 Web Push (VAPID) — 새 주문 · 새 손님 문의 · 10분 무응답 자동 취소 알림.

- VAPID 키 없으면 안전한 no-op (configured=False, 서버 오류 없음)
- 관리자 API(/api/admin/push/*)는 모두 관리자 인증 필수 (무인증 401)
- 구독 저장·조회·삭제 · 404/410 만료 구독 자동 삭제
- 새 주문 / 새 손님 문의(needs_staff 전환) / 10분 무응답 자동 취소 트리거가 send_admin_push 를 부른다
- sw.js push·notificationclick 리스너 · /admin [📲 잠금화면 푸시 켜기] 버튼
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

import pytest

import orders as orders_mod
import server
import web_push

VN_TZ = orders_mod.VN_TZ
END_POINT_A = "https://fcm.googleapis.com/fcm/send/abc123"
END_POINT_B = "https://updates.push.services.mozilla.com/wpush/v2/def456"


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


def _sub(endpoint=END_POINT_A, p256dh="BOr1k-p256dh-key", auth="auth-secret"):
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


def _enable_keys(monkeypatch):
    """VAPID 키 + pywebpush 가 준비된 상태로 만든다 (실제 푸시는 fake send_push 로 대체)."""
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BTestPublicKey")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "TestPrivateKey")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:admin@wooripharmacy.local")


class _FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class _FakePush:
    """pywebpush.webpush 대역 — 호출 기록 + 엔드포인트별 성공/만료 상태."""

    def __init__(self, statuses=None):
        self.calls = []
        self.statuses = statuses or {}

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        endpoint = kwargs["subscription_info"]["endpoint"]
        status = self.statuses.get(endpoint, 201)
        if status >= 400:
            raise web_push.WebPushException("push failed", response=_FakeResponse(status))
        return None


# ---------------------------------------------------------------------------
# 1. Web Push 모듈 — 키 없이 안전한 no-op · 구독 저장/조회/삭제 · 410 자동 삭제
# ---------------------------------------------------------------------------

def test_web_push_is_not_configured_without_keys(monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    assert web_push.is_configured() is False
    assert web_push.vapid_public_key() == ""
    assert web_push.vapid_subject() == "mailto:admin@wooripharmacy.local"


def test_send_admin_push_is_safe_noop_when_not_configured(tmp_store, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    tmp_store.save_push_subscription(END_POINT_A, "p256dh", "auth")
    summary = web_push.send_admin_push(tmp_store, "제목", "본문", background=False)
    assert summary["sent"] == 0 and summary["failed"] == 0 and summary["removed"] == 0


def test_send_admin_push_sends_to_every_subscription(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    assert web_push.is_configured() is True
    tmp_store.save_push_subscription(END_POINT_A, "p256dh-a", "auth-a", "UA-1")
    tmp_store.save_push_subscription(END_POINT_B, "p256dh-b", "auth-b", "UA-2")

    summary = web_push.send_admin_push(
        tmp_store, "🆕 새 주문 접수", "WR-1 · 홍길동 · 30,000동", "/admin", "order:WR-1", background=False
    )
    assert summary["sent"] == 2 and summary["failed"] == 0 and summary["removed"] == 0
    assert len(fake.calls) == 2
    call = fake.calls[0]
    assert call["vapid_private_key"] == "TestPrivateKey"
    assert call["vapid_claims"] == {"sub": "mailto:admin@wooripharmacy.local"}
    payload = web_push.build_payload("🆕 새 주문 접수", "WR-1 · 홍길동 · 30,000동", "/admin", "order:WR-1")
    import json

    decoded = json.loads(payload)
    assert decoded["title"] == "🆕 새 주문 접수"
    assert decoded["body"] == "WR-1 · 홍길동 · 30,000동"
    assert decoded["url"] == "/admin" and decoded["tag"] == "order:WR-1"
    assert call["data"] == payload


def test_send_admin_push_removes_expired_404_410_subscriptions(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush(statuses={END_POINT_A: 410, END_POINT_B: 201})
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_push_subscription(END_POINT_A, "p256dh-a", "auth-a")
    tmp_store.save_push_subscription(END_POINT_B, "p256dh-b", "auth-b")

    summary = web_push.send_admin_push(tmp_store, "제목", "본문", background=False)
    assert summary["sent"] == 1 and summary["failed"] == 1 and summary["removed"] == 1
    remaining = [s["endpoint"] for s in tmp_store.list_push_subscriptions()]
    assert remaining == [END_POINT_B]


def test_send_admin_push_keeps_subscription_on_non_expired_error(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush(statuses={END_POINT_A: 500})
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_push_subscription(END_POINT_A, "p256dh-a", "auth-a")
    summary = web_push.send_admin_push(tmp_store, "제목", "본문", background=False)
    assert summary["failed"] == 1 and summary["removed"] == 0
    assert [s["endpoint"] for s in tmp_store.list_push_subscriptions()] == [END_POINT_A]


def test_send_admin_push_404_also_removes_subscription(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush(statuses={END_POINT_A: 404})
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_push_subscription(END_POINT_A, "p256dh-a", "auth-a")
    summary = web_push.send_admin_push(tmp_store, "제목", "본문", background=False)
    assert summary["removed"] == 1
    assert tmp_store.list_push_subscriptions() == []


# ---------------------------------------------------------------------------
# 2. OrderStore — 구독 저장·조회·삭제 + 예전 DB 자동 마이그레이션
# ---------------------------------------------------------------------------

def test_push_subscription_store_save_list_delete(tmp_store):
    saved = tmp_store.save_push_subscription(END_POINT_A, " p256dh ", " auth ", " UA ")
    assert saved["endpoint"] == END_POINT_A and saved["p256dh"] == "p256dh" and saved["auth"] == "auth"
    assert saved["user_agent"] == "UA" and saved["created_at"]
    assert len(tmp_store.list_push_subscriptions()) == 1
    # 같은 endpoint 를 다시 저장하면 새 행이 아니라 키를 갱신한다
    again = tmp_store.save_push_subscription(END_POINT_A, "p256dh2", "auth2", "UA2")
    assert again["p256dh"] == "p256dh2"
    assert len(tmp_store.list_push_subscriptions()) == 1
    # 삭제
    assert tmp_store.delete_push_subscription(END_POINT_A) is True
    assert tmp_store.delete_push_subscription(END_POINT_A) is False
    assert tmp_store.list_push_subscriptions() == []


def test_push_subscription_validation(tmp_store):
    with pytest.raises(orders_mod.OrderError) as bad_endpoint:
        tmp_store.save_push_subscription("not-a-url", "p256dh", "auth")
    assert bad_endpoint.value.code == "invalid_subscription"
    with pytest.raises(orders_mod.OrderError) as bad_keys:
        tmp_store.save_push_subscription(END_POINT_A, "", "auth")
    assert bad_keys.value.code == "invalid_subscription"


def test_push_table_auto_migrates_existing_db(tmp_path):
    db_path = tmp_path / "old_orders.db"
    store = orders_mod.OrderStore(str(db_path))
    store.save_push_subscription(END_POINT_A, "p", "a")
    store.close()
    # 예전 DB 처럼 admin_push_subscriptions 표를 지운 뒤 다시 열어도 자동으로 만들어져야 한다
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE admin_push_subscriptions")
    conn.commit()
    conn.close()
    reopened = orders_mod.OrderStore(str(db_path))
    assert reopened.list_push_subscriptions() == []
    reopened.save_push_subscription(END_POINT_B, "p", "a")
    assert [s["endpoint"] for s in reopened.list_push_subscriptions()] == [END_POINT_B]
    reopened.close()


# ---------------------------------------------------------------------------
# 3. 관리자 API — 무인증 401 · 상태 · 구독/해지 · 테스트 발송
# ---------------------------------------------------------------------------

def test_push_endpoints_require_admin_auth(client, tmp_store):
    for method, path in [
        ("GET", "/api/admin/push/status"),
        ("POST", "/api/admin/push/subscribe"),
        ("POST", "/api/admin/push/unsubscribe"),
        ("POST", "/api/admin/push/test"),
    ]:
        resp = client.request(method, path, json={} if method == "POST" else None)
        assert resp.status_code == 401, (method, path, resp.text)
        assert resp.json()["code"] == "unauthorized"


def test_push_status_when_not_configured(client, tmp_store, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    _admin_login(client)
    resp = client.get("/api/admin/push/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["configured"] is False
    assert body["public_key"] == ""
    assert body["subscription_count"] == 0


def test_push_status_reports_configured_key_and_count(client, tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    monkeypatch.setattr(web_push, "webpush", _FakePush())
    _admin_login(client)
    sub = client.post("/api/admin/push/subscribe", json=_sub(END_POINT_A))
    assert sub.status_code == 200, sub.text
    body = sub.json()
    assert body["ok"] is True and body["subscription_count"] == 1
    assert body["subscription"]["endpoint"] == END_POINT_A

    status = client.get("/api/admin/push/status").json()
    assert status["configured"] is True
    assert status["public_key"] == "BTestPublicKey"
    assert status["subscription_count"] == 1


def test_push_subscribe_validation_and_unsubscribe(client, tmp_store):
    _admin_login(client)
    bad = client.post("/api/admin/push/subscribe", json={"endpoint": "ftp://bad", "keys": {"p256dh": "p", "auth": "a"}})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_subscription"
    missing = client.post("/api/admin/push/subscribe", json={"endpoint": END_POINT_A})
    assert missing.status_code == 400
    bad_json = client.post("/api/admin/push/subscribe", content=b"not json", headers={"Content-Type": "application/json"})
    assert bad_json.status_code == 400

    # {subscription: {...}} 로 감싸 보내도 저장된다 (브라우저 sub.toJSON() 그대로)
    wrapped = client.post("/api/admin/push/subscribe", json={"subscription": _sub(END_POINT_B)})
    assert wrapped.status_code == 200 and wrapped.json()["subscription_count"] == 1

    removed = client.post("/api/admin/push/unsubscribe", json={"endpoint": END_POINT_B})
    assert removed.status_code == 200
    assert removed.json()["removed"] is True and removed.json()["subscription_count"] == 0
    missing_endpoint = client.post("/api/admin/push/unsubscribe", json={})
    assert missing_endpoint.status_code == 400


def test_push_test_endpoint(client, tmp_store, monkeypatch):
    _admin_login(client)
    # VAPID 키 없음 → 400 push_not_configured
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    not_configured = client.post("/api/admin/push/test", json={})
    assert not_configured.status_code == 400
    assert not_configured.json()["code"] == "push_not_configured"

    # 키는 있지만 구독이 없음 → 400 no_subscriptions
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    no_subs = client.post("/api/admin/push/test", json={})
    assert no_subs.status_code == 400
    assert no_subs.json()["code"] == "no_subscriptions"

    # 구독 저장 후 테스트 푸시 1회 발송
    client.post("/api/admin/push/subscribe", json=_sub(END_POINT_A))
    ok = client.post("/api/admin/push/test", json={})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["ok"] is True and body["sent"] == 1 and body["failed"] == 0
    assert len(fake.calls) == 1
    assert "테스트" in fake.calls[0]["data"]


# ---------------------------------------------------------------------------
# 4. 발송 트리거 — 새 주문 · 새 손님 문의 · 10분 무응답 자동 취소
# ---------------------------------------------------------------------------

@pytest.fixture
def captured_push(monkeypatch):
    calls = []

    def fake_push(title, body, *, url="/admin", tag=""):
        calls.append({"title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_admin", fake_push)
    return calls


def test_new_order_triggers_admin_push(client, tmp_store, stub_dk, captured_push):
    created = _create(client, customer_name="홍길동")
    assert len(captured_push) == 1
    call = captured_push[0]
    assert call["title"] == "🆕 새 배달 주문"
    assert call["body"].startswith(created["order_id"] + " · 홍길동 · ")
    assert call["body"].endswith("동")
    assert "방문 " not in call["body"]
    assert call["url"] == "/admin"
    assert call["tag"] == "order:" + created["order_id"]


def test_new_pickup_order_triggers_admin_push_with_pickup_title_and_visit_time(client, tmp_store, stub_dk, captured_push):
    """🛍️ 포장·방문예약(pickup) 주문도 새 주문 푸시가 가고, 제목·본문이 포장·방문예약으로 구분된다."""
    created = _create(
        client,
        customer_name="김하노이",
        order_type="pickup",
        visit_time="2026-12-24 18:30",
        address="",
        address_detail="",
        delivery_lat=None,
        delivery_lng=None,
    )
    assert created["order"]["order_type"] == "pickup"
    assert created["order"]["visit_time"] == "2026-12-24 18:30"
    assert created["order"]["status"] == "pending"
    pushes = [c for c in captured_push if c["tag"] == "order:" + created["order_id"]]
    assert len(pushes) == 1
    call = pushes[0]
    assert call["title"] == "🛍️ 새 포장·방문예약 주문"
    assert call["body"] == f"{created['order_id']} · 김하노이 · 105,000동 · 방문 2026-12-24 18:30"
    assert call["url"] == "/admin"


def test_notify_admin_new_order_pickup_without_visit_time_omits_visit_suffix(captured_push):
    server._notify_admin_new_order(
        {"order_id": "WR-20261224-777", "customer_name": "이푸미흥", "total_vnd": 50000,
         "order_type": "pickup", "visit_time": ""}
    )
    assert captured_push[-1]["title"] == "🛍️ 새 포장·방문예약 주문"
    assert captured_push[-1]["body"] == "WR-20261224-777 · 이푸미흥 · 50,000동"


def test_notify_admin_new_order_logs_no_subscriptions_warning(caplog):
    """구독이 없으면 발송이 조용히 묵살되지 않고 경고 로그에 남는다 (VAPID 키 없음도 마찬가지)."""
    import logging

    with caplog.at_level(logging.INFO, logger="woori"):
        server._notify_admin_new_order(
            {"order_id": "WR-20261224-888", "customer_name": "박푸미흥", "total_vnd": 120000,
             "order_type": "pickup", "visit_time": "2026-12-24 19:00"}
        )
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "새 포장·방문예약 주문" in text
    assert ("not_configured" in text) or ("no_subscriptions" in text)


def test_new_staff_inquiry_triggers_admin_push_once_per_transition(client, tmp_store, stub_dk, captured_push):
    sid = "push-inquiry-0001"
    first = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "약국 직원상담"})
    assert first.status_code == 200
    inquiries = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(inquiries) == 1
    assert inquiries[0]["body"] == "약국 직원상담"
    assert inquiries[0]["tag"] == "inquiry:" + sid

    # 이미 직원 답변 대기 중이면 다시 푸시하지 않는다
    client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "또 문의"})
    assert len([c for c in captured_push if c["title"] == "💬 새 손님 문의"]) == 1


def test_new_staff_inquiry_push_preview_max_60_chars(client, tmp_store, stub_dk, captured_push):
    sid = "push-inquiry-0002"
    long_text = "가" * 100
    client.post(f"/api/chat/session/{sid}/staff-request", json={"text": long_text})
    inquiries = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(inquiries) == 1
    assert len(inquiries[0]["body"]) == 60


def test_free_text_staff_flow_triggers_admin_push(client, tmp_store, stub_dk, captured_push, ai_off_default):
    """AI 자동 답변 OFF — 자유 질문이 직원 답변 대기로 올라가면 푸시, 대기 중 후속 메시지도 다시 푸시."""
    sid = "push-inquiry-0003"
    resp = client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "주차 되나요?"}], "session_id": sid},
    )
    assert resp.status_code == 200, resp.text
    inquiries = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(inquiries) == 1
    assert inquiries[0]["body"] == "주차 되나요?"

    # 이미 대기 중인 세션의 추가 손님 메시지도 사장님 기기로 다시 푸시한다 (같은 tag 로 교체 알림)
    client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "계좌이체 되나요?"}], "session_id": sid},
    )
    inquiries = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(inquiries) == 2
    assert inquiries[1]["body"] == "계좌이체 되나요?"
    assert inquiries[1]["tag"] == "inquiry:" + sid


def test_arrival_auto_cancel_triggers_admin_push(client, tmp_store, stub_dk, captured_push):
    sid = "push-autocancel-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    ).status_code == 200
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    # 기사 도착을 10분 넘게 백데이트한 뒤 손님 폴링 → 자동 취소 + 사장님 푸시
    old = (datetime.now(VN_TZ) - timedelta(seconds=601)).isoformat(timespec="seconds")
    conn = sqlite3.connect(tmp_store.db_path, timeout=10)
    conn.execute("UPDATE orders SET driver_arrived_at = ? WHERE order_id = ?", (old, order_id))
    conn.commit()
    conn.close()
    captured_push.clear()
    polled = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert polled.status_code == 200
    assert polled.json()["order"]["status"] == "cancelled"
    pushes = [c for c in captured_push if c["title"] == "🚨 10분 무응답 자동 취소"]
    assert len(pushes) == 1
    assert pushes[0]["body"] == f"{order_id} 주문이 무응답으로 취소됐어요."
    assert pushes[0]["tag"] == "auto-cancel:" + order_id


def test_new_order_push_is_noop_without_vapid_keys(client, tmp_store, stub_dk, monkeypatch):
    """VAPID 키가 없으면 새 주문·문의가 와도 조용히 no-op (오류 없음)."""
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    tmp_store.save_push_subscription(END_POINT_A, "p", "a")
    created = _create(client)
    assert created["order_id"]
    resp = client.post("/api/chat/session/noop-inquiry-0001/staff-request", json={"text": "문의"})
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 5. sw.js · /admin 마커 + esprima 파싱
# ---------------------------------------------------------------------------

def test_sw_js_has_push_and_notificationclick_listeners(client):
    sw = client.get("/sw.js").text
    assert 'addEventListener("push"' in sw
    assert 'addEventListener("notificationclick"' in sw
    assert "event.data.json()" in sw
    assert "showNotification(title, options)" in sw
    assert "requireInteraction: true" in sw
    assert "renotify: true" in sw
    assert "vibrate: [200, 100, 200]" in sw
    assert "data: { url: url }" in sw
    assert "client.focus()" in sw and "self.clients.openWindow(url)" in sw
    assert 'data.url || "/admin"' in sw


def test_admin_html_has_lock_screen_push_button_and_subscribe_flow(client):
    html = client.get("/admin").text
    assert 'id="pushBtn"' in html
    assert "📲 잠금화면 푸시 켜기" in html
    assert "📲 잠금화면 푸시 켜짐" in html
    assert "function toggleAdminPush()" in html
    assert "function enableAdminPush()" in html
    assert "function disableAdminPush()" in html
    assert "function loadPushStatus()" in html
    assert "loadPushStatus();" in html
    # 권한 요청 → sw.js 등록 → pushManager.subscribe → /api/admin/push/subscribe 저장
    enable = html[html.index("async function enableAdminPush()"):html.index("async function disableAdminPush()")]
    assert "Notification.requestPermission()" in enable
    assert "getAdminPushRegistration()" in enable
    assert "reg.pushManager.subscribe({" in enable
    assert "userVisibleOnly: true" in enable
    assert "applicationServerKey: urlBase64ToUint8Array(pushState.publicKey)" in enable
    assert 'api("/api/admin/push/subscribe"' in enable
    assert "잠금화면 푸시를 켰어요" in enable
    # 상태 조회 API
    assert 'api("/api/admin/push/status")' in html
    assert 'api("/api/admin/push/unsubscribe"' in html
    assert '$("pushBtn").addEventListener("click", toggleAdminPush);' in html


@pytest.mark.parametrize("path", ["/chat", "/admin", "/driver/WR-20261223-001"])
def test_inline_js_parses_with_esprima_web_push(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


def test_sw_js_parses_with_esprima_web_push(client):
    esprima = pytest.importorskip("esprima")
    esprima.parseScript(client.get("/sw.js").text)


# ---------------------------------------------------------------------------
# 6. /admin 새 주문 브라우저 Notification — freshPending 에서도 호출 · 포장·방문예약 구분
# ---------------------------------------------------------------------------

def test_admin_html_calls_browser_notification_for_fresh_pending_orders(client):
    html = client.get("/admin").text
    load = html[html.index("async function loadOrders(manual)"):html.index("function isActiveScheduledOrder(o)")]
    # freshPending 블록에서 알림음·토스트와 함께 브라우저 Notification 도 호출한다
    assert "playChime();" in load
    assert "notifyNewPendingOrders(freshPending);" in load
    assert load.index("notifyNewPendingOrders(freshPending);") > load.index("if (freshPending.length) {")
    # 🛍️ 포장·방문예약 구분 문구·방문 시간·고유 태그
    notify = html[html.index("function newOrderNotifyGroup(list)"):html.index("function playArrivalUnansweredAlert(")]
    assert '"🛍️ 새 포장·방문예약 주문"' in notify
    assert '"🆕 새 배달 주문"' in notify
    assert "방문 " in notify and "formatVisitTime(o.visit_time)" in notify
    assert '"new-order:" + list.map((o) => o.order_id).join(",")' in notify
    assert "showAdminBrowserNotification(info.title, info.body, info.tag);" in notify
    # 배달·포장 주문을 각각 나눠 알림
    assert 'const pickups = freshPending.filter((o) => o.order_type === "pickup");' in notify
    assert 'const deliveries = freshPending.filter((o) => o.order_type !== "pickup");' in notify
    # 토스트도 포장·방문예약 주문을 구분해서 보여 준다
    assert '"🛍️ 새 포장·방문예약 주문 " + freshPending.length + "건: " + freshIds' in load
    # 도착 후 5분 미응답 알림은 그대로 유지
    assert 'showAdminBrowserNotification("🚨 기사 도착 후 5분 미응답"' in html


def test_admin_fresh_pending_notification_helpers_are_global_in_script(client):
    html = client.get("/admin").text
    assert "function newOrderNotifyGroup(list) {" in html
    assert "function notifyNewPendingOrders(freshPending) {" in html
    assert "showAdminBrowserNotification(title, body, tag)" in html

