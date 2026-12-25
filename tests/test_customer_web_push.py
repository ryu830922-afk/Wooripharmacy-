# -*- coding: utf-8 -*-
"""📲 손님 주문 진행 잠금화면 Web Push (VAPID) — 주문 완료 직후 '🔔 도착·진행 알림 받기'.

- GET /api/push/config 는 VAPID 공개키만 내려 준다 (비밀키 절대 미노출)
- POST /api/orders/{order_id}/push/subscribe 는 order_token 검증 필수 (없거나 틀리면 404)
- order_push_subscriptions 표 저장·조회·삭제 · 404/410 만료 구독 자동 삭제
- 준비중 · 배달 출발 · 기사 도착(mark-arrived/driver arrive/ping-arrival) · 5분·7분 경과 · 10분 무응답 자동 취소 · 배달 완료
  전환마다 send_order_push 가 불린다
- web/chat.html: 버튼·iOS 안내·subscribe 플로우 마커
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

import pytest

import orders as orders_mod
import server
import web_push

VN_TZ = orders_mod.VN_TZ
END_POINT_A = "https://fcm.googleapis.com/fcm/send/custA123"
END_POINT_B = "https://updates.push.services.mozilla.com/wpush/v2/custB456"
END_POINT_C = "https://fcm.googleapis.com/fcm/send/custC789"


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


def _to_delivering(client, order_id, **extra):
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    body = {"status": "delivering", "eta_minutes": 10}
    body.update(extra)
    assert client.post(f"/api/admin/orders/{order_id}/status", json=body).status_code == 200


# ---------------------------------------------------------------------------
# 1. 공개 설정 API — 공개키만, 비밀키 절대 미노출
# ---------------------------------------------------------------------------

def test_push_config_returns_public_key_only(client, monkeypatch):
    _enable_keys(monkeypatch)
    monkeypatch.setattr(web_push, "webpush", _FakePush())
    resp = client.get("/api/push/config")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["configured"] is True
    assert body["public_key"] == "BTestPublicKey"
    assert set(body.keys()) == {"ok", "configured", "public_key", "server_time"}
    # 🔒 비밀키는 응답 어디에도 나오면 안 된다
    assert "TestPrivateKey" not in resp.text
    assert "VAPID_PRIVATE_KEY" not in resp.text


def test_push_config_not_configured_without_keys(client, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    resp = client.get("/api/push/config")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["configured"] is False and body["public_key"] == ""


def test_push_config_not_configured_when_only_public_key_present(client, monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BTestPublicKey")
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    monkeypatch.setattr(web_push, "webpush", _FakePush())
    body = client.get("/api/push/config").json()
    assert body["configured"] is False and body["public_key"] == ""


# ---------------------------------------------------------------------------
# 2. 손님 구독 API — order_token 검증 필수 · 저장·조회
# ---------------------------------------------------------------------------

def test_order_push_subscribe_requires_order_token(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    url = f"/api/orders/{order_id}/push/subscribe"

    # 토큰 없음 → 404
    no_token = client.post(url, json=_sub())
    assert no_token.status_code == 404, no_token.text
    assert no_token.json()["code"] == "not_found"
    # 틀린 토큰 → 404
    wrong = client.post(url, json={**_sub(), "token": "wrong-token"})
    assert wrong.status_code == 404
    # 없는 주문 → 404
    missing = client.post("/api/orders/WR-NOPE/push/subscribe", json={**_sub(), "token": token})
    assert missing.status_code == 404
    assert tmp_store.list_order_push_subscriptions(order_id) == []


def test_order_push_subscribe_saves_subscription_for_order(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    resp = client.post(
        f"/api/orders/{order_id}/push/subscribe",
        json={**_sub(), "token": token},
        headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["order_id"] == order_id
    assert body["subscription_count"] == 1
    saved = body["subscription"]
    assert saved["endpoint"] == END_POINT_A
    assert saved["order_id"] == order_id
    assert saved["p256dh"] == "BOr1k-p256dh-key" and saved["auth"] == "auth-secret"
    assert "Android 14" in saved["user_agent"]

    listed = tmp_store.list_order_push_subscriptions(order_id)
    assert [s["endpoint"] for s in listed] == [END_POINT_A]
    # 다른 주문에는 섞이지 않는다
    other = _create(client)
    assert tmp_store.list_order_push_subscriptions(other["order_id"]) == []


def test_order_push_subscribe_accepts_wrapped_subscription_and_query_token(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    resp = client.post(
        f"/api/orders/{order_id}/push/subscribe",
        params={"token": token},
        json={"subscription": _sub(END_POINT_B)},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["subscription"]["endpoint"] == END_POINT_B


def test_order_push_subscribe_validates_payload(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    url = f"/api/orders/{order_id}/push/subscribe"
    bad_endpoint = client.post(url, json={"token": token, "endpoint": "ftp://bad", "keys": {"p256dh": "p", "auth": "a"}})
    assert bad_endpoint.status_code == 400 and bad_endpoint.json()["code"] == "invalid_subscription"
    missing_keys = client.post(url, json={"token": token, "endpoint": END_POINT_A})
    assert missing_keys.status_code == 400 and missing_keys.json()["code"] == "invalid_subscription"
    bad_json = client.post(url, content=b"not json", headers={"Content-Type": "application/json"})
    assert bad_json.status_code == 400


def test_resubscribing_same_endpoint_moves_it_to_new_order(client, tmp_store, stub_dk):
    first = _create(client)
    second = _create(client)
    for created in (first, second):
        resp = client.post(
            f"/api/orders/{created['order_id']}/push/subscribe",
            json={**_sub(END_POINT_A), "token": created["order_token"]},
        )
        assert resp.status_code == 200
    assert tmp_store.list_order_push_subscriptions(first["order_id"]) == []
    assert [s["endpoint"] for s in tmp_store.list_order_push_subscriptions(second["order_id"])] == [END_POINT_A]
    assert len(tmp_store.list_push_subscriptions()) == 0   # 사장님 구독과 섞이지 않는다


# ---------------------------------------------------------------------------
# 3. OrderStore — 손님 구독 저장·조회·삭제 · 검증 · 예전 DB 자동 마이그레이션
# ---------------------------------------------------------------------------

def test_order_push_subscription_store_save_list_delete(tmp_store):
    saved = tmp_store.save_order_push_subscription("WR-1", END_POINT_A, " p256dh ", " auth ", " UA ")
    assert saved["order_id"] == "WR-1" and saved["endpoint"] == END_POINT_A
    assert saved["p256dh"] == "p256dh" and saved["auth"] == "auth" and saved["user_agent"] == "UA"
    assert saved["created_at"]
    tmp_store.save_order_push_subscription("WR-1", END_POINT_B, "p2", "a2")
    tmp_store.save_order_push_subscription("WR-2", END_POINT_C, "p3", "a3")
    assert {s["endpoint"] for s in tmp_store.list_order_push_subscriptions("WR-1")} == {END_POINT_A, END_POINT_B}
    assert [s["endpoint"] for s in tmp_store.list_order_push_subscriptions("WR-2")] == [END_POINT_C]

    # 같은 endpoint 다시 저장 → 새 행이 아니라 주문·키를 갱신
    again = tmp_store.save_order_push_subscription("WR-2", END_POINT_A, "p-new", "a-new", "UA2")
    assert again["order_id"] == "WR-2" and again["p256dh"] == "p-new"
    assert tmp_store.list_order_push_subscriptions("WR-1") == [s for s in tmp_store.list_order_push_subscriptions("WR-1") if s["endpoint"] == END_POINT_B]
    assert len(tmp_store.list_order_push_subscriptions("WR-2")) == 2

    assert tmp_store.delete_order_push_subscription(END_POINT_A) is True
    assert tmp_store.delete_order_push_subscription(END_POINT_A) is False
    assert [s["endpoint"] for s in tmp_store.list_order_push_subscriptions("WR-2")] == [END_POINT_C]


def test_order_push_subscription_validation(tmp_store):
    with pytest.raises(orders_mod.OrderError) as no_order:
        tmp_store.save_order_push_subscription("", END_POINT_A, "p", "a")
    assert no_order.value.code == "invalid_subscription"
    with pytest.raises(orders_mod.OrderError) as bad_endpoint:
        tmp_store.save_order_push_subscription("WR-1", "not-a-url", "p", "a")
    assert bad_endpoint.value.code == "invalid_subscription"
    with pytest.raises(orders_mod.OrderError) as bad_keys:
        tmp_store.save_order_push_subscription("WR-1", END_POINT_A, "", "a")
    assert bad_keys.value.code == "invalid_subscription"
    assert tmp_store.list_order_push_subscriptions("") == []


def test_order_push_table_auto_migrates_existing_db(tmp_path):
    db_path = tmp_path / "old_orders.db"
    store = orders_mod.OrderStore(str(db_path))
    store.save_order_push_subscription("WR-1", END_POINT_A, "p", "a")
    store.close()
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE order_push_subscriptions")
    conn.commit()
    conn.close()
    reopened = orders_mod.OrderStore(str(db_path))
    assert reopened.list_order_push_subscriptions("WR-1") == []
    reopened.save_order_push_subscription("WR-1", END_POINT_B, "p", "a")
    assert [s["endpoint"] for s in reopened.list_order_push_subscriptions("WR-1")] == [END_POINT_B]
    reopened.close()


# ---------------------------------------------------------------------------
# 4. send_order_push — 한 주문의 손님 구독에만 발송 · 404/410 만료 자동 삭제
# ---------------------------------------------------------------------------

def test_send_order_push_is_safe_noop_when_not_configured(tmp_store, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    tmp_store.save_order_push_subscription("WR-1", END_POINT_A, "p", "a")
    summary = web_push.send_order_push(tmp_store, "WR-1", "제목", "본문", background=False)
    assert summary["sent"] == 0 and summary["failed"] == 0 and summary["removed"] == 0


def test_send_order_push_sends_only_to_that_orders_subscriptions(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_order_push_subscription("WR-1", END_POINT_A, "p256dh-a", "auth-a")
    tmp_store.save_order_push_subscription("WR-2", END_POINT_B, "p256dh-b", "auth-b")

    summary = web_push.send_order_push(
        tmp_store,
        "WR-1",
        "📦 준비중입니다",
        "WR-1 약을 준비하고 있어요.",
        url="/chat",
        tag="order:WR-1:preparing",
        background=False,
    )
    assert summary["sent"] == 1 and summary["failed"] == 0 and summary["removed"] == 0
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["subscription_info"]["endpoint"] == END_POINT_A
    assert call["vapid_private_key"] == "TestPrivateKey"
    assert call["vapid_claims"] == {"sub": "mailto:admin@wooripharmacy.local"}
    decoded = json.loads(call["data"])
    assert decoded == {
        "title": "📦 준비중입니다",
        "body": "WR-1 약을 준비하고 있어요.",
        "url": "/chat",
        "tag": "order:WR-1:preparing",
    }


def test_send_order_push_removes_expired_410_and_404_subscriptions(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush(statuses={END_POINT_A: 410, END_POINT_C: 404, END_POINT_B: 201})
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_order_push_subscription("WR-1", END_POINT_A, "p-a", "a-a")
    tmp_store.save_order_push_subscription("WR-1", END_POINT_C, "p-c", "a-c")
    tmp_store.save_order_push_subscription("WR-1", END_POINT_B, "p-b", "a-b")

    summary = web_push.send_order_push(tmp_store, "WR-1", "제목", "본문", background=False)
    assert summary["sent"] == 1 and summary["failed"] == 2 and summary["removed"] == 2
    assert [s["endpoint"] for s in tmp_store.list_order_push_subscriptions("WR-1")] == [END_POINT_B]


def test_send_order_push_keeps_subscription_on_non_expired_error(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush(statuses={END_POINT_A: 500})
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_order_push_subscription("WR-1", END_POINT_A, "p-a", "a-a")
    summary = web_push.send_order_push(tmp_store, "WR-1", "제목", "본문", background=False)
    assert summary["failed"] == 1 and summary["removed"] == 0
    assert [s["endpoint"] for s in tmp_store.list_order_push_subscriptions("WR-1")] == [END_POINT_A]


# ---------------------------------------------------------------------------
# 5. 상태 전환별 send_order_push 호출
# ---------------------------------------------------------------------------

@pytest.fixture
def captured_order_push(monkeypatch):
    calls = []

    def fake_push(order_id, title, body, *, url="/chat", tag=""):
        calls.append({"order_id": order_id, "title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_order", fake_push)
    return calls


def test_preparing_and_delivering_transitions_trigger_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    prep = [c for c in captured_order_push if c["title"] == "📦 준비중입니다"]
    assert len(prep) == 1
    assert prep[0]["order_id"] == order_id
    assert prep[0]["body"] == f"{order_id} 약을 준비하고 있어요."
    assert prep[0]["url"] == "/chat"

    assert client.post(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "delivering", "eta_minutes": 10, "driver_plate": "65HA-06273"},
    ).status_code == 200
    deliv = [c for c in captured_order_push if c["title"] == "🛵 배달이 출발했습니다!"]
    assert len(deliv) == 1
    assert deliv[0]["order_id"] == order_id
    assert deliv[0]["body"].startswith(order_id)
    assert "65HA-06273" in deliv[0]["body"]
    assert "도착예정 약 10분" in deliv[0]["body"]

    # 같은 상태로 다시 바꾸면 changed=False — 중복 푸시 없음
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 409
    assert len([c for c in captured_order_push if c["title"] == "🛵 배달이 출발했습니다!"]) == 1


def test_delivering_push_body_without_plate_or_eta(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"}).status_code == 200
    deliv = [c for c in captured_order_push if c["title"] == "🛵 배달이 출발했습니다!"]
    assert len(deliv) == 1
    assert deliv[0]["body"].startswith(order_id)
    assert "기사번호" in deliv[0]["body"] and "도착예정" in deliv[0]["body"]


def test_mark_arrived_triggers_order_push_once(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)
    captured_order_push.clear()

    first = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert first.status_code == 200 and first.json()["changed"] is True
    arrived = [c for c in captured_order_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert len(arrived) == 1
    assert arrived[0]["body"] == f"{order_id} 확인 후 받아 주세요."
    assert arrived[0]["url"] == "/chat"

    again = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert again.status_code == 200 and again.json()["changed"] is False
    assert len([c for c in captured_order_push if c["title"] == "🛵 배달기사가 도착했습니다!"]) == 1


def test_driver_arrive_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    captured_order_push.clear()
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200 and resp.json()["changed"] is True
    arrived = [c for c in captured_order_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert len(arrived) == 1
    assert arrived[0]["body"] == f"{order_id} 확인 후 받아 주세요."

    # 두 번째 arrive 는 changed=False — 중복 푸시 없음
    client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert len([c for c in captured_order_push if c["title"] == "🛵 배달기사가 도착했습니다!"]) == 1


def test_ping_arrival_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)
    captured_order_push.clear()
    resp = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={})
    assert resp.status_code == 200 and resp.json()["changed"] is True
    arrived = [c for c in captured_order_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
    assert len(arrived) == 1
    assert arrived[0]["body"] == f"{order_id} 확인 후 받아 주세요."


def test_completed_via_admin_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)
    captured_order_push.clear()
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"}).status_code == 200
    done = [c for c in captured_order_push if c["title"] == "🎉 배달이 완료되었습니다!"]
    assert len(done) == 1
    assert done[0]["body"] == "우리약국을 이용해주셔서 감사합니다."
    assert done[0]["order_id"] == order_id

    # 이미 완료된 주문을 다시 완료로 바꾸면 changed=False — 중복 없음
    client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert len([c for c in captured_order_push if c["title"] == "🎉 배달이 완료되었습니다!"]) == 1


def test_completed_via_driver_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id = created["order_id"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    captured_order_push.clear()
    resp = client.post(f"/api/driver/{order_id}/complete", json={"token": dtoken})
    assert resp.status_code == 200 and resp.json()["changed"] is True
    done = [c for c in captured_order_push if c["title"] == "🎉 배달이 완료되었습니다!"]
    assert len(done) == 1
    assert done[0]["body"] == "우리약국을 이용해주셔서 감사합니다."

    # 이미 완료 → changed=False, 중복 푸시 없음
    client.post(f"/api/driver/{order_id}/complete", json={"token": dtoken})
    assert len([c for c in captured_order_push if c["title"] == "🎉 배달이 완료되었습니다!"]) == 1


def _backdate_arrival(tmp_store, order_id, seconds):
    old = (datetime.now(VN_TZ) - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    conn = sqlite3.connect(tmp_store.db_path, timeout=10)
    conn.execute("UPDATE orders SET driver_arrived_at = ? WHERE order_id = ?", (old, order_id))
    conn.commit()
    conn.close()


def test_5m_unanswered_triggers_order_push_once(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    _backdate_arrival(tmp_store, order_id, 301)
    captured_order_push.clear()

    polled = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert polled.status_code == 200
    five = [c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 5분 경과"]
    assert len(five) == 1
    assert five[0]["body"] == "10분 이상 지연 시 배달주문 취소됩니다."

    # 다시 폴링해도 같은 5분 단계는 중복 발송되지 않는다
    client.get(f"/api/orders/{order_id}", params={"token": token})
    assert len([c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 5분 경과"]) == 1


def test_7m_unanswered_sends_chat_message_and_order_push_once(client, tmp_store, stub_dk, captured_order_push):
    sid = "push-7m-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    _backdate_arrival(tmp_store, order_id, 301)
    captured_order_push.clear()
    assert client.get(f"/api/orders/{order_id}", params={"token": token}).status_code == 200
    assert len([c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 5분 경과"]) == 1

    # 도착 후 7분(420초) 경과 — 손님 채팅 세션에 7분 안내 1회 + '🔔 배달기사 도착 후 7분 경과' 푸시 1회
    _backdate_arrival(tmp_store, order_id, 421)
    captured_order_push.clear()
    polled = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert polled.status_code == 200
    order = polled.json()["order"]
    assert order["arrival_ping_7m_sent"] is True
    assert order["manual_arrival_ping_count"] == 2

    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    texts = [m["text"] for m in msgs if m.get("role") == "assistant"]
    assert texts.count(orders_mod.ARRIVAL_7M_CHAT_MESSAGE) == 1
    assert texts.count(orders_mod.ARRIVAL_5M_CHAT_MESSAGE) == 1

    seven = [c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 7분 경과"]
    assert len(seven) == 1
    assert seven[0]["body"] == "10분째 무응답 시 배달주문이 취소됩니다."
    assert seven[0]["url"] == "/chat"
    assert seven[0]["order_id"] == order_id
    assert seven[0]["tag"] == f"order:{order_id}:7m"
    assert seven[0]["tag"].endswith(":7m")

    # 다시 폴링해도 같은 7분 단계는 채팅·푸시 모두 중복 발송되지 않는다
    client.get(f"/api/orders/{order_id}", params={"token": token})
    client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert len([c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 7분 경과"]) == 1
    msgs2 = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [m["text"] for m in msgs2 if m.get("role") == "assistant"].count(orders_mod.ARRIVAL_7M_CHAT_MESSAGE) == 1


def test_7m_jump_from_zero_sends_5m_and_7m_pushes_each_once(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    _backdate_arrival(tmp_store, order_id, 421)
    captured_order_push.clear()

    polled = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert polled.status_code == 200
    assert polled.json()["order"]["manual_arrival_ping_count"] == 2
    five = [c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 5분 경과"]
    seven = [c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 7분 경과"]
    assert len(five) == 1 and len(seven) == 1
    assert five[0]["tag"].endswith(":5m") and seven[0]["tag"].endswith(":7m")

    client.get(f"/api/orders/{order_id}", params={"token": token})
    assert len([c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 7분 경과"]) == 1
    assert len([c for c in captured_order_push if c["title"] == "🔔 배달기사 도착 후 5분 경과"]) == 1


def test_10m_auto_cancel_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    _backdate_arrival(tmp_store, order_id, 601)
    captured_order_push.clear()

    polled = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert polled.status_code == 200
    assert polled.json()["order"]["status"] == "cancelled"
    ten = [c for c in captured_order_push if c["title"] == "🚨 10분째 무응답 자동 취소"]
    assert len(ten) == 1
    assert ten[0]["body"] == "재주문 시 배달료 추가 청구됩니다."
    assert ten[0]["order_id"] == order_id


def test_end_to_end_subscribed_customer_receives_preparing_push(client, tmp_store, stub_dk, monkeypatch):
    """구독 저장 API → 실제 send_order_push 경로(백그라운드는 동기로 대체)로 상태 전환 푸시가 나간다."""
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    real_send = web_push.send_order_push

    def sync_send(store, order_id, title, body, url="/chat", tag="", **kwargs):
        kwargs["background"] = False
        return real_send(store, order_id, title, body, url, tag, **kwargs)

    monkeypatch.setattr(server.web_push, "send_order_push", sync_send)

    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    assert client.post(
        f"/api/orders/{order_id}/push/subscribe",
        json={**_sub(END_POINT_A), "token": token},
    ).status_code == 200
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert len(fake.calls) == 1
    payload = json.loads(fake.calls[0]["data"])
    assert payload["title"] == "📦 준비중입니다"
    assert payload["body"] == f"{order_id} 약을 준비하고 있어요."
    assert payload["url"] == "/chat"
    assert fake.calls[0]["subscription_info"]["endpoint"] == END_POINT_A


def test_order_push_is_noop_without_vapid_keys(client, tmp_store, stub_dk, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    assert client.post(
        f"/api/orders/{order_id}/push/subscribe",
        json={**_sub(END_POINT_A), "token": token},
    ).status_code == 200
    _admin_login(client)
    # VAPID 키가 없어도 상태 전환·주문 흐름은 오류 없이 그대로 동작한다
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200


# ---------------------------------------------------------------------------
# 6. web/chat.html — 버튼 · iOS 안내 · subscribe 플로우 마커
# ---------------------------------------------------------------------------

def test_chat_html_has_order_push_button_ios_hint_and_subscribe_flow(client):
    html = client.get("/chat").text
    assert 'id="orderPushBtn"' in html
    assert "🔔 도착·진행 알림 받기" in html
    assert "✅ 잠금화면 알림 켜짐" in html
    assert 'id="orderPushIosHint"' in html
    assert "📱 아이폰은 공유 → 홈 화면에 추가하시면 잠금화면 알림을 받으실 수 있어요." in html
    # 미러 모드 제외 · 완료/취소 제외
    assert "body.mirror-mode #orderPushBtn" in html
    assert 'status !== "completed" && status !== "cancelled"' in html
    assert "isIOSDevice() && !isStandaloneMode()" in html
    assert 'function isStandaloneMode()' in html
    assert '$("orderPushBtn").addEventListener("click", handleOrderPushClick);' in html

    # 클릭 플로우: ① 권한 ② sw.js 등록 ③ 공개키 받아 pushManager.subscribe ④ 주문 토큰과 함께 저장
    start = html.index("async function handleOrderPushClick()")
    end = html.index("function isIOSDevice()")
    flow = html[start:end]
    assert "requestNotificationPermissionIfSupported()" in flow
    assert "getOrderPushRegistration()" in flow
    reg_start = html.index("async function getOrderPushRegistration()")
    reg_end = html.index("async function handleOrderPushClick()")
    reg_flow = html[reg_start:reg_end]
    assert 'navigator.serviceWorker.register("/sw.js"' in reg_flow
    assert 'fetch("/api/push/config"' in flow
    assert "reg.pushManager.subscribe({" in flow
    assert "userVisibleOnly: true" in flow
    assert "applicationServerKey: urlBase64ToUint8Array(cfg.public_key)" in flow
    assert '"/push/subscribe"' in flow
    assert "body.token = token" in flow
    assert "orderPushEnabledFor(tracker.orderId)" in html


def test_chat_html_inline_js_parses_with_esprima_customer_push(client):
    esprima = pytest.importorskip("esprima")
    import re

    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


# ---------------------------------------------------------------------------
# 7. 🔔 소리 알림 · 안드로이드 FCM 즉시 전달(Urgency: high · ttl) · 포장완료 · 직원답변 훅
# ---------------------------------------------------------------------------

def test_sw_js_sets_silent_false_and_unique_tag_fallback(client):
    sw = client.get("/sw.js").text
    msg = sw[sw.index('addEventListener("message"'):sw.index('addEventListener("push"')]
    push = sw[sw.index('addEventListener("push"'):sw.index('addEventListener("notificationclick"')]
    # 두 경로 모두 소리 알림 명시(silent: false) + renotify/vibrate 유지
    assert "silent: false" in msg
    assert "silent: false" in push
    assert "silent: true" not in sw
    assert "renotify: true" in msg and "renotify: true" in push
    assert "requireInteraction: true" in push
    assert "vibrate: [200, 100, 200]" in msg and "vibrate: [200, 100, 200]" in push
    # 빈 tag("")를 그대로 넘기지 않는다 — 비면 고유 태그로 대체
    assert 'tag: data.tag || ""' not in sw
    assert "function fallbackPushTag()" in sw
    assert "data.tag || fallbackPushTag()" in msg and "data.tag || fallbackPushTag()" in push


def test_send_order_push_passes_high_urgency_and_ttl(tmp_store, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    tmp_store.save_order_push_subscription("WR-1", END_POINT_A, "p", "a")
    summary = web_push.send_order_push(tmp_store, "WR-1", "제목", "본문", background=False)
    assert summary["sent"] == 1
    call = fake.calls[0]
    assert call["headers"] == {"Urgency": "high"}
    assert call["ttl"] == 3600


def test_ready_for_pickup_transition_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    created = _create(
        client,
        order_type="pickup",
        address="",
        address_detail="",
        visit_time="2026-12-22 15:30",
    )
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    captured_order_push.clear()

    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert resp.status_code == 200, resp.text
    ready = [c for c in captured_order_push if c["title"] == "📦 포장이 완료되었습니다!"]
    assert len(ready) == 1
    assert ready[0]["order_id"] == order_id
    assert ready[0]["body"] == f"{order_id} 우리약국(호치민)에서 픽업해 주세요."
    assert ready[0]["url"] == "/chat"
    assert ready[0]["tag"] == f"order:{order_id}:ready_for_pickup"

    # 같은 상태로 다시 바꾸면 changed=False — 중복 푸시 없음
    again = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "ready_for_pickup"})
    assert again.status_code == 200 and again.json()["changed"] is False
    assert len([c for c in captured_order_push if c["title"] == "📦 포장이 완료되었습니다!"]) == 1


def test_staff_reply_on_active_order_triggers_order_push(client, tmp_store, stub_dk, captured_order_push):
    sid = "push-reply-session-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    captured_order_push.clear()

    long_text = "내일 아침 9시에 약이 준비됩니다. " * 8
    reply = client.post(f"/api/admin/chats/{sid}/reply", json={"text": long_text})
    assert reply.status_code == 200, reply.text
    replies = [c for c in captured_order_push if c["tag"] == f"order-reply-{order_id}"]
    assert len(replies) == 1
    assert replies[0]["order_id"] == order_id
    assert replies[0]["title"] == "💬 약국 직원의 답변이 도착했습니다."
    assert replies[0]["url"] == "/chat"
    assert 0 < len(replies[0]["body"]) <= 80
    assert replies[0]["body"].startswith("내일 아침 9시에")

    # 완료된 주문의 세션에는 직원 답장 푸시를 보내지 않는다 (진행 중 주문만)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    captured_order_push.clear()
    assert client.post(f"/api/admin/chats/{sid}/reply", json={"text": "감사합니다."}).status_code == 200
    assert [c for c in captured_order_push if c["tag"].startswith("order-reply-")] == []


def test_staff_reply_without_order_does_not_push(client, tmp_store, stub_dk, captured_order_push):
    client.post("/api/chat/session/push-reply-no-order-0001/staff-request", json={"text": "문의"})
    _admin_login(client)
    captured_order_push.clear()
    assert client.post("/api/admin/chats/push-reply-no-order-0001/reply", json={"text": "안녕하세요"}).status_code == 200
    assert [c for c in captured_order_push if c["tag"].startswith("order-reply-")] == []
