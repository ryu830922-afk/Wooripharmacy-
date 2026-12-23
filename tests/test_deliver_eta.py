# -*- coding: utf-8 -*-
"""🛵 배달 출발 — 도착 예정 시간(분) 자동 측정(Google → OSRM) + 손님 채팅 자동 안내 + 사장님 전용 ETA 모달."""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import delivery_fee
import orders as orders_mod

VN_TZ = timezone(timedelta(hours=7))


def eta_with_minutes(minutes: int, hhmm: str) -> str:
    return (
        "🛵 배달이 출발했습니다!\n"
        f"도착 예정 시간: 약 {minutes}분 ({hhmm} 도착 예정)\n"
        "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다. 배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다."
    )


ETA_WITH_30 = eta_with_minutes(30, "22:04")
ETA_WITHOUT_TIME = (
    "🛵 배달이 출발했습니다!\n"
    "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다. 배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다."
)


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


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


class _FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _clear_google_keys(monkeypatch):
    for name in delivery_fee.GOOGLE_MAPS_API_KEY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------------------
# 1. GET /api/admin/orders/{id}/estimate-eta — 관리자 전용 · Google/OSRM · 안전 폴백
# ---------------------------------------------------------------------------

def test_estimate_eta_requires_admin_session_and_404_for_unknown(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]

    unauth = client.get(f"/api/admin/orders/{order_id}/estimate-eta")
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "unauthorized"

    _admin_login(client)
    missing = client.get("/api/admin/orders/WR-20000101-999/estimate-eta")
    assert missing.status_code == 404


def test_estimate_eta_uses_google_distance_matrix_when_key_set(client, tmp_store, stub_dk, monkeypatch):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-google-key")
    calls = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        calls.append(url)
        decoded = urllib.parse.unquote(url)
        assert "maps.googleapis.com/maps/api/distancematrix/json" in decoded
        assert "mode=driving" in decoded and "departure_time=now" in decoded
        assert "key=test-google-key" in decoded
        assert "origins=10.729335,106.707028" in decoded  # 출발지 = 약국 고정 좌표
        return _FakeResponse(
            {
                "status": "OK",
                "rows": [
                    {
                        "elements": [
                            {
                                "status": "OK",
                                "distance": {"value": 5200},
                                "duration": {"value": 1200},
                                "duration_in_traffic": {"value": 1800},
                            }
                        ]
                    }
                ],
            }
        )

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    resp = client.get(f"/api/admin/orders/{order_id}/estimate-eta")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["order_id"] == order_id
    assert data["eta_minutes"] == 30        # 1800초 → 약 30분
    assert data["distance_km"] == 5.2
    assert data["source"] == "google"
    assert len(calls) == 1                  # Google 성공 → OSRM 안 부름


def test_estimate_eta_falls_back_to_osrm_duration_without_google_key(client, tmp_store, stub_dk, monkeypatch):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    _clear_google_keys(monkeypatch)
    calls = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        calls.append(url)
        assert "router.project-osrm.org/route/v1/driving" in url
        return _FakeResponse({"code": "Ok", "routes": [{"distance": 6000.0, "duration": 900.0}]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    resp = client.get(f"/api/admin/orders/{order_id}/estimate-eta")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data == {
        "ok": True,
        "order_id": order_id,
        "eta_minutes": 15,   # 900초 → 15분
        "distance_km": 6.0,
        "source": "osrm",
    }
    assert len(calls) == 1


def test_estimate_eta_google_failure_falls_back_to_osrm(client, tmp_store, stub_dk, monkeypatch):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "bad-key")
    calls = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        calls.append(url)
        if "maps.googleapis.com" in url:
            return _FakeResponse({"status": "REQUEST_DENIED", "error_message": "invalid key"})
        return _FakeResponse({"code": "Ok", "routes": [{"distance": 3000.0, "duration": 1800.0}]})

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    resp = client.get(f"/api/admin/orders/{order_id}/estimate-eta")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["eta_minutes"] == 30
    assert data["source"] == "osrm"
    assert any("maps.googleapis.com" in u for u in calls)
    assert any("router.project-osrm.org" in u for u in calls)


def test_estimate_eta_returns_null_when_route_apis_fail(client, tmp_store, stub_dk, monkeypatch):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    _clear_google_keys(monkeypatch)

    def failing_urlopen(request, timeout=None):
        raise OSError("offline")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", failing_urlopen)
    resp = client.get(f"/api/admin/orders/{order_id}/estimate-eta")
    assert resp.status_code == 200, resp.text   # 절대 500 아님
    data = resp.json()
    assert data["ok"] is True
    assert data["eta_minutes"] is None
    assert data["source"] == "none"


def test_estimate_eta_geocodes_address_when_order_has_no_coords(client, tmp_store, stub_dk, monkeypatch):
    payload = order_payload()
    payload.pop("delivery_lat", None)
    payload.pop("delivery_lng", None)
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    order_id = resp.json()["order_id"]
    _admin_login(client)
    _clear_google_keys(monkeypatch)
    geo_calls = []

    def fake_geocode(address, timeout=None):
        geo_calls.append(address)
        return {"lat": 10.7300, "lng": 106.7200, "display_name": "Happy Valley"}

    def fake_urlopen(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        decoded = urllib.parse.unquote(url)
        assert ";106.72,10.73" in decoded  # 지오코딩된 좌표로 경로 조회
        return _FakeResponse({"code": "Ok", "routes": [{"distance": 2500.0, "duration": 1500.0}]})

    monkeypatch.setattr(delivery_fee, "geocode_address", fake_geocode)
    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", fake_urlopen)
    data = client.get(f"/api/admin/orders/{order_id}/estimate-eta").json()
    assert data["ok"] is True
    assert data["eta_minutes"] == 25   # 1500초 → 25분
    assert data["source"] == "osrm"
    assert geo_calls and "Happy Valley" in geo_calls[0]


def test_estimate_eta_returns_null_when_geocode_fails(client, tmp_store, stub_dk, monkeypatch):
    payload = order_payload()
    payload.pop("delivery_lat", None)
    payload.pop("delivery_lng", None)
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    order_id = resp.json()["order_id"]
    _admin_login(client)
    _clear_google_keys(monkeypatch)
    monkeypatch.setattr(delivery_fee, "geocode_address", lambda address, timeout=None: None)

    def should_not_call(request, timeout=None):
        raise AssertionError("좌표가 없으면 경로 API 를 부르지 않는다")

    monkeypatch.setattr(delivery_fee.urllib.request, "urlopen", should_not_call)
    data = client.get(f"/api/admin/orders/{order_id}/estimate-eta").json()
    assert data["ok"] is True
    assert data["eta_minutes"] is None
    assert data["source"] == "none"


def test_eta_minutes_from_seconds_rounding_and_minimum():
    assert delivery_fee.eta_minutes_from_seconds(1800) == 30
    assert delivery_fee.eta_minutes_from_seconds(150) == 3      # 2.5분 → 반올림 3
    assert delivery_fee.eta_minutes_from_seconds(90) == 2
    assert delivery_fee.eta_minutes_from_seconds(20) == 1       # 최소 1분
    assert delivery_fee.eta_minutes_from_seconds(0) == 1
    assert delivery_fee.eta_minutes_from_seconds(-5) is None
    assert delivery_fee.eta_minutes_from_seconds("abc") is None
    assert delivery_fee.eta_minutes_from_seconds(None) is None
    assert delivery_fee.eta_minutes_from_seconds(True) is None
    # estimate_eta — 잘못된 좌표는 가짜 숫자 없이 None
    assert delivery_fee.estimate_eta("", "") == {"eta_minutes": None, "distance_km": None, "source": "none"}


# ---------------------------------------------------------------------------
# 2. 배달 출발(delivering) 전환 — eta_minutes 저장 + 손님 자동 안내 1회
# ---------------------------------------------------------------------------

def test_delivering_with_eta_stores_eta_and_sends_customer_notice_once(client, tmp_store, stub_dk):
    sid = "eta-delivering-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    token = created["order_token"]
    _admin_login(client)

    prep = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert prep.status_code == 200, prep.text

    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True
    assert body["delivering_notice_sent"] is True
    assert body["order"]["status"] == "delivering"
    assert body["order"]["eta_minutes"] == 30

    stored = tmp_store.get_order(order_id)
    assert stored["eta_minutes"] == 30
    assert stored["delivering_notice_sent"] is True
    # 🕒 출발 시각(departed_at)이 기록되고, 도착 예정 시각(HH:MM)이 출발 시각 + 30분으로 계산된다
    assert stored["departed_at"] != ""
    assert body["order"]["departed_at"] == stored["departed_at"]
    expected_hhmm = orders_mod.eta_arrival_hhmm(30, stored["departed_at"])
    assert re.fullmatch(r"\d{2}:\d{2}", expected_hhmm)
    assert body["order"]["eta_arrival_hhmm"] == expected_hhmm
    expected = eta_with_minutes(30, expected_hhmm)

    # 손님 주문 조회(_public_order)에도 eta_minutes·도착 예정 시각이 있고, 내부 발송 플래그는 빠진다
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "delivering"
    assert polled["eta_minutes"] == 30
    assert polled["eta_arrival_hhmm"] == expected_hhmm
    assert "delivering_notice_sent" not in polled
    assert "preparing_notice_sent" not in polled

    # 손님 채팅 세션 — 도착 예정 시간(분) + 계산된 도착 시각(HH:MM) 포함 정확한 문구 1회
    msgs = _session_messages(client, sid)
    delivering_notices = [m for m in msgs if m["text"] == expected]
    assert len(delivering_notices) == 1
    assert delivering_notices[0]["role"] == "assistant"
    assert f"도착 예정 시간: 약 30분 ({expected_hhmm} 도착 예정)" in delivering_notices[0]["text"]
    assert "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다." in delivering_notices[0]["text"]
    assert "배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다." in delivering_notices[0]["text"]
    assert msgs[-1]["text"] == expected

    # 같은 주문에 배달 출발을 다시 눌러도(이미 배달 출발) 중복 발송 없음 · 출발 시각 유지
    again = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 30})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["delivering_notice_sent"] is False
    assert len([m for m in _session_messages(client, sid) if m["text"] == expected]) == 1
    assert tmp_store.get_order(order_id)["eta_minutes"] == 30
    assert tmp_store.get_order(order_id)["departed_at"] == stored["departed_at"]


@pytest.mark.parametrize("eta_value", [None, ""])
def test_delivering_without_eta_sends_notice_without_eta_line(client, tmp_store, stub_dk, eta_value):
    sid = f"eta-delivering-noeta-{str(eta_value) or 'none'}"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    payload = {"status": "delivering"}
    if eta_value is not None:
        payload["eta_minutes"] = eta_value
    r = client.post(f"/api/admin/orders/{order_id}/status", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True
    assert body["delivering_notice_sent"] is True
    assert body["order"]["eta_minutes"] is None

    msgs = _session_messages(client, sid)
    assert [m["text"] for m in msgs if m["text"] == ETA_WITHOUT_TIME] == [ETA_WITHOUT_TIME]
    assert all("도착 예정 시간: 약" not in m["text"] for m in msgs)
    assert msgs[-1]["text"] == ETA_WITHOUT_TIME


def test_delivering_without_session_changes_status_without_notice(client, tmp_store, stub_dk):
    created = _create(client)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 20})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True
    assert r.json()["delivering_notice_sent"] is False
    assert r.json()["order"]["eta_minutes"] == 20
    assert tmp_store.get_order(order_id)["delivering_notice_sent"] is False


@pytest.mark.parametrize("bad_eta", [0, -5, 601, "abc", 2.5, True])
def test_delivering_rejects_invalid_eta_minutes(client, tmp_store, stub_dk, bad_eta):
    sid = "eta-delivering-bad-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200

    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": bad_eta})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "invalid_eta_minutes"
    assert tmp_store.get_order(order_id)["status"] == "preparing"
    assert tmp_store.get_order(order_id)["eta_minutes"] is None
    assert all("배달이 출발했습니다" not in m["text"] for m in _session_messages(client, sid))


def test_pickup_order_cannot_go_delivering(client, tmp_store, stub_dk):
    sid = "eta-pickup-0001"
    payload = order_payload(
        order_type="pickup", address="", address_detail="", visit_time="2026-12-22 16:00",
        handoff_type="", room_number="", session_id=sid,
    )
    payload.pop("delivery_lat", None)
    payload.pop("delivery_lng", None)
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 201, resp.text
    order_id = resp.json()["order_id"]
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 30})
    assert r.status_code == 409
    assert r.json()["code"] == "invalid_transition"
    assert all("배달이 출발했습니다" not in m["text"] for m in _session_messages(client, sid))


def test_delivering_chat_notice_text_helper():
    departed = "2026-12-23T21:34:00+07:00"
    assert orders_mod.delivering_chat_notice(30, None, departed) == ETA_WITH_30
    assert orders_mod.delivering_chat_notice("30", None, departed) == ETA_WITH_30
    assert orders_mod.delivering_chat_notice(30, departed_at=departed) == ETA_WITH_30
    assert orders_mod.delivering_chat_notice(None) == ETA_WITHOUT_TIME
    assert orders_mod.delivering_chat_notice("") == ETA_WITHOUT_TIME
    assert orders_mod.delivering_chat_notice("bad") == ETA_WITHOUT_TIME


# ---------------------------------------------------------------------------
# 3. 사장님 전용 ETA 확인 모달 — /admin · /chat
# ---------------------------------------------------------------------------

def test_admin_html_has_deliver_eta_modal(client):
    html = client.get("/admin").text
    assert 'id="deliverEtaModal"' in html
    assert 'id="deliverEtaInput"' in html
    assert "도착 예정 시간(분)" in html
    assert "배달 출발 + 안내 발송" in html
    assert 'id="deliverEtaClose"' in html and 'id="deliverEtaCancel"' in html
    # 배달 출발 버튼 클릭 → 상태를 바로 바꾸지 않고 모달을 먼저 연다
    assert 'btn.addEventListener("click", () => openDeliverEtaModal(order));' in html
    assert "/estimate-eta" in html
    assert "자동 측정 중..." in html
    assert "function openDeliverEtaModal(order)" in html
    assert "function closeDeliverEtaModal()" in html
    assert "function confirmDeliverEtaModal()" in html
    # 확인 시 eta_minutes 를 함께 보낸다
    assert "if (newStatus === \"delivering\" && Number.isInteger(etaMinutes) && etaMinutes > 0) body.eta_minutes = etaMinutes;" in html
    assert "updateStatus(etaState.order, \"delivering\", \"배달 출발\", null, eta > 0 ? eta : null)" in html
    # 취소·✕·ESC·바깥 클릭으로 닫힘 (상태 변경 없음)
    assert '$("deliverEtaClose").addEventListener("click", closeDeliverEtaModal);' in html
    assert '$("deliverEtaCancel").addEventListener("click", closeDeliverEtaModal);' in html
    assert '$("deliverEtaModal").addEventListener("click", (ev) => { if (ev.target === $("deliverEtaModal")) closeDeliverEtaModal(); });' in html
    assert 'if (!$("deliverEtaModal").classList.contains("hidden")) closeDeliverEtaModal();' in html


def test_chat_html_has_admin_only_deliver_eta_modal(client):
    html = client.get("/chat").text
    assert 'id="deliverEtaModal"' in html
    assert 'id="deliverEtaInput"' in html
    assert "도착 예정 시간(분)" in html
    assert "배달 출발 + 안내 발송" in html
    assert "/estimate-eta" in html
    assert "자동 측정 중..." in html
    run = html[html.index("async function runAdminStateAction("):html.index("function restoreTracker()")]
    # 사장님 전용 + 배달 출발 버튼은 모달을 먼저 연다
    assert 'if (!adminSession.isAdmin || !tracker.orderId || adminSession.busy) return false;' in run
    assert 'if (action === "delivering" && !skipDeliverEtaModal) {' in run
    assert "openDeliverEtaModal(orderId);" in run
    assert "Object.assign({ status: action }, extraBody || {})" in run
    assert 'openDeliverEtaModal(orderId);' in run
    assert "function openDeliverEtaModal(orderId)" in html
    assert "if (!adminSession.isAdmin || !orderId) return;" in html
    assert "function closeDeliverEtaModal()" in html
    assert "function confirmDeliverEtaModal()" in html
    assert 'runAdminStateAction("delivering", null, eta > 0 ? { eta_minutes: eta } : null, true)' in html
    assert '$("deliverEtaClose").addEventListener("click", closeDeliverEtaModal);' in html
    assert '$("deliverEtaCancel").addEventListener("click", closeDeliverEtaModal);' in html
    assert '$("deliverEtaModal").addEventListener("click", (ev) => { if (ev.target === $("deliverEtaModal")) closeDeliverEtaModal(); });' in html
    assert 'if (!$("deliverEtaModal").classList.contains("hidden")) closeDeliverEtaModal();' in html


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


# ---------------------------------------------------------------------------
# 4. 🕒 도착 예정 시각(HH:MM) 자동 계산 — 출발 시각 + eta_minutes (Asia/Ho_Chi_Minh)
# ---------------------------------------------------------------------------

def test_eta_arrival_hhmm_normal_case():
    assert orders_mod.eta_arrival_hhmm(30, "2026-12-23T21:34:00+07:00") == "22:04"
    assert orders_mod.eta_arrival_hhmm("30", "2026-12-23T09:05:00+07:00") == "09:35"
    # 초가 붙어 있어도 HH:MM 으로 자른다
    assert orders_mod.eta_arrival_hhmm(1, "2026-12-23T23:58:59+07:00") == "23:59"


def test_eta_arrival_hhmm_rolls_over_midnight():
    assert orders_mod.eta_arrival_hhmm(30, "2026-12-23T23:50:00+07:00") == "00:20"
    assert orders_mod.eta_arrival_hhmm(90, "2026-12-23T23:59:00+07:00") == "01:29"
    assert orders_mod.eta_arrival_hhmm(600, "2026-12-23T22:00:00+07:00") == "08:00"
    assert orders_mod.eta_arrival_hhmm(1, "2026-12-23T23:59:59+07:00") == "00:00"


def test_eta_arrival_hhmm_converts_other_timezones_to_vietnam_time():
    # UTC 15:34 = 호치민 22:34 (UTC+7) → +30분 = 23:04
    assert orders_mod.eta_arrival_hhmm(30, "2026-12-23T15:34:00+00:00") == "23:04"
    # Z 표기·한국 시간(UTC+9)도 호치민 시간으로 바꿔 계산한다
    assert orders_mod.eta_arrival_hhmm(30, "2026-12-23T15:34:00Z") == "23:04"
    assert orders_mod.eta_arrival_hhmm(30, "2026-12-24T00:34:00+09:00") == "23:04"
    # 자정을 넘겨 다음날로
    assert orders_mod.eta_arrival_hhmm(30, "2026-12-23T16:50:00+00:00") == "00:20"


def test_eta_arrival_hhmm_falls_back_to_now_when_departed_at_missing():
    fixed_now = datetime(2026, 12, 23, 21, 34, 0, tzinfo=VN_TZ)
    assert orders_mod.eta_arrival_hhmm(30, "", fixed_now) == "22:04"
    assert orders_mod.eta_arrival_hhmm(30, None, fixed_now) == "22:04"
    assert orders_mod.eta_arrival_hhmm(30, "not-a-date", fixed_now) == "22:04"
    # 시간대 없는 naive 시각은 호치민(UTC+7)으로 본다
    assert orders_mod.eta_arrival_hhmm(30, "", datetime(2026, 12, 23, 23, 50)) == "00:20"
    # now 가 다른 시간대여도 호치민 시간으로 바꿔 계산
    utc_now = datetime(2026, 12, 23, 15, 34, 0, tzinfo=timezone.utc)
    assert orders_mod.eta_arrival_hhmm(30, "", utc_now) == "23:04"


def test_eta_arrival_hhmm_empty_for_invalid_or_missing_eta():
    departed = "2026-12-23T21:34:00+07:00"
    assert orders_mod.eta_arrival_hhmm(None, departed) == ""
    assert orders_mod.eta_arrival_hhmm("", departed) == ""
    assert orders_mod.eta_arrival_hhmm(0, departed) == ""
    assert orders_mod.eta_arrival_hhmm(-5, departed) == ""
    assert orders_mod.eta_arrival_hhmm(601, departed) == ""
    assert orders_mod.eta_arrival_hhmm("bad", departed) == ""
    assert orders_mod.eta_arrival_hhmm(True, departed) == ""


def test_order_eta_arrival_hhmm_requires_departed_at():
    assert orders_mod.order_eta_arrival_hhmm(
        {"eta_minutes": 30, "departed_at": "2026-12-23T21:34:00+07:00"}
    ) == "22:04"
    assert orders_mod.order_eta_arrival_hhmm({"eta_minutes": 30, "departed_at": ""}) == ""
    assert orders_mod.order_eta_arrival_hhmm(
        {"eta_minutes": None, "departed_at": "2026-12-23T21:34:00+07:00"}
    ) == ""
    assert orders_mod.order_eta_arrival_hhmm({}) == ""
    assert orders_mod.order_eta_arrival_hhmm(None) == ""


def test_delivering_chat_notice_midnight_with_plate_line_preserved():
    text = orders_mod.delivering_chat_notice(30, "65HA-06273", "2026-12-23T23:50:00+07:00")
    assert text == (
        "🛵 배달이 출발했습니다!\n"
        "도착 예정 시간: 약 30분 (00:20 도착 예정)\n"
        "기사오토바이 번호 65HA-06273입니다.\n"
        "교통 및 날씨 상황에 따라 도착예정 시간보다 늦게 도착 할 수 있습니다. 배달기사가 도착 후 도착메세지 보내드리면 확인 후 내려오시기 바랍니다."
    )
    # 도착 예정 시간이 없으면 예전처럼 도착 예정 시간 줄 없이 오토바이 번호 줄만 남는다
    text_no_eta = orders_mod.delivering_chat_notice(None, "65HA-06273", "2026-12-23T23:50:00+07:00")
    assert "도착 예정 시간" not in text_no_eta
    assert "기사오토바이 번호 65HA-06273입니다.\n" in text_no_eta


def test_admin_and_chat_deliver_eta_modal_preview_shows_hhmm(client):
    for path in ("/admin", "/chat"):
        html = client.get(path).text
        assert "function etaArrivalHhmmText(minutes)" in html
        assert "function deliverEtaPreviewText(minutes)" in html
        assert '" (수정할 수 있어요)"' in html
        assert '"도착 예정: " + deliverEtaPreviewText(n)' in html
        assert 'timeZone: "Asia/Ho_Chi_Minh"' in html
    chat = client.get("/chat").text
    desc = chat[chat.index("function statusPopupDescFor(kind, order) {"):chat.index("function showStatusPopup(opts) {")]
    assert 'o.eta_arrival_hhmm' in desc
    assert '"도착 예정: 약 " + eta + "분" + (o.eta_arrival_hhmm ? " (" + o.eta_arrival_hhmm + " 도착 예정)" : "")' in desc
