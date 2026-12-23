# -*- coding: utf-8 -*-
"""/chat 인라인 주문 카드 — 🔒 사장님 전용 상태 버튼 4개(준비 중·배달 출발·배달 도착·배달 완료)와 관리자용 배달 도착 API."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import admin_auth
import orders as orders_mod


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


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


# ---------------------------------------------------------------------------
# 1. /chat HTML — 인라인 카드 안 사장님 전용 버튼 4개, 기본 hidden
# ---------------------------------------------------------------------------

def test_chat_inline_card_has_hidden_admin_controls_with_four_buttons(client):
    html = client.get("/chat").text
    start = html.index('<section id="tracker"')
    end = html.index("<!-- 📋 내 주문 찾기", start)
    card = html[start:end]

    # ① 기본은 hidden — 일반 손님에게는 아예 보이지 않는다 (단순 disabled 가 아니라 숨김)
    m = re.search(r'<div id="trAdminControls"[^>]*>', card)
    assert m, "#trAdminControls"
    tag = m.group(0)
    assert 'class="tr-admin-controls hidden"' in tag
    assert re.search(r'\bhidden(\s|>|=)', tag.replace('class="tr-admin-controls hidden"', ""))
    assert "tr-admin-label" in card and "🔒 사장님 전용" in card
    # 전용 CSS — .hidden 은 display:none !important 로 숨는다
    assert ".tr-admin-controls {" in html
    assert ".hidden { display: none !important; }" in html

    # ② 버튼 4개 — 요청 문구 그대로 · data-admin-action · 기본 disabled
    for btn_id, label, action in [
        ("trAdminPreparing", "준비 중", "preparing"),
        ("trAdminDelivering", "배달 출발", "delivering"),
        ("trAdminArrived", "배달 도착", "mark-arrived"),
        ("trAdminCompleted", "배달 완료", "completed"),
    ]:
        bm = re.search(r'<button id="%s"[^>]*>([^<]*)</button>' % btn_id, card)
        assert bm, btn_id
        assert bm.group(1).strip() == label
        assert f'data-admin-action="{action}"' in bm.group(0)
        assert " disabled" in bm.group(0)

    # ③ 타임라인(#trSteps) 바로 아래에 붙는다
    assert card.index('id="trSteps"') < card.index('id="trAdminControls"')
    assert card.index('id="trAdminControls"') < card.index('id="trDriverArrival"')

    # ④ 버튼 4개 + 라벨은 전부 #trAdminControls 안에 있다
    box = card[card.index('id="trAdminControls"'):card.index('id="trDriverArrival"')]
    for label in ["준비 중", "배달 출발", "배달 도착", "배달 완료"]:
        assert label in box, label


def test_chat_admin_controls_only_shown_for_authenticated_admin_session(client):
    html = client.get("/chat").text

    # 기존 관리자 세션 확인(/api/admin/me) → authenticated 일 때만 노출. 실패는 조용히 손님 모드
    assert 'fetch("/api/admin/me"' in html
    assert 'credentials: "same-origin"' in html
    assert "adminSession.isAdmin = !!(data && data.ok && data.authenticated);" in html
    check = html[html.index("async function checkAdminSession()"):html.index("function updateAdminControls(order)")]
    assert "catch (e) {" in check and "adminSession.isAdmin = false;" in check
    assert "throw" not in check and "console.error" not in check

    upd = html[html.index("function updateAdminControls(order)"):html.index("async function runAdminStateAction(action, btn, extraBody, skipDeliverEtaModal)")]
    assert "const show = !!(adminSession.isAdmin && order);" in upd
    assert 'box.classList.toggle("hidden", !show);' in upd
    assert "box.hidden = !show;" in upd
    # 이미 해당 단계거나 완료·취소된 주문은 적절히 활성/비활성
    assert 'setBtn("trAdminPreparing", status === "pending"' in upd
    assert 'setBtn("trAdminDelivering", status === "preparing" && !isPickup' in upd
    assert 'setBtn("trAdminArrived", status === "delivering" && !isPickup && !arrived' in upd
    assert 'setBtn("trAdminCompleted", status === "delivering" || status === "ready_for_pickup"' in upd
    assert "btn.disabled = !enabled || adminSession.busy;" in upd

    # 동작 — 기존 관리자 상태 API + 새 mark-arrived API, 401 이면 버튼 즉시 숨김
    run = html[html.index("async function runAdminStateAction(action, btn, extraBody, skipDeliverEtaModal)"):html.index("// ---- 🛵 배달 출발 · 도착 예정 시간(분) 확인 모달")]
    assert '(isArrived ? "/mark-arrived" : "/status")' in run
    assert "Object.assign({ status: action }, extraBody || {})" in run
    assert "resp.status === 401" in run
    assert "adminSession.isAdmin = false;" in run
    assert "tracker.order = data.order;" in run
    assert "renderTracker();" in run
    assert "toast(" in run

    # 페이지 로드·탭 복귀 시 세션 확인 / 버튼 클릭 위임 리스너 / 카드 렌더마다 반영
    assert "checkAdminSession();" in html
    assert "updateAdminControls(order);" in html
    assert 'button[data-admin-action]' in html
    assert 'runAdminStateAction(btn.getAttribute("data-admin-action") || "", btn);' in html


# ---------------------------------------------------------------------------
# 2. 백엔드 — 관리자 세션 인증 필수 (무인증 401)
# ---------------------------------------------------------------------------

def test_admin_status_and_mark_arrived_require_admin_session(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]

    for path, body in [
        (f"/api/admin/orders/{order_id}/status", {"status": "preparing"}),
        (f"/api/admin/orders/{order_id}/mark-arrived", {}),
    ]:
        resp = client.post(path, json=body)
        assert resp.status_code == 401, path
        assert resp.json()["code"] == "unauthorized"

    # 위조·엉뚱한 쿠키도 거부
    client.cookies.set(admin_auth.COOKIE_NAME, "eyJ4IjoxfQ.bad")
    assert client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={}).status_code == 401
    client.cookies.clear()
    client.cookies.set(admin_auth.COOKIE_NAME, "garbage")
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 401
    client.cookies.clear()

    # 아무것도 바뀌지 않았다
    stored = tmp_store.get_order(order_id)
    assert stored["status"] == "pending"
    assert not stored["driver_arrived_at"]

    # 손님 세션 확인 응답은 401 스팸이 아니라 200 + authenticated:false — /chat 은 조용히 손님 모드
    me = client.get("/api/admin/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is False


# ---------------------------------------------------------------------------
# 3. 관리자 인증 후 준비 중 → 배달 출발 → 배달 도착 → 배달 완료 순서 전환
# ---------------------------------------------------------------------------

def test_admin_controls_sequence_preparing_delivering_arrived_completed(client, tmp_store, stub_dk):
    sid = "admin-ctrl-session-0001"
    data = _create(client, session_id=sid)
    order_id = data["order_id"]
    customer_token = data["order_token"]

    assert client.get("/api/admin/me").json()["authenticated"] is False
    _admin_login(client)
    assert client.get("/api/admin/me").json()["authenticated"] is True

    # 1) 준비 중
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
    assert r.status_code == 200, r.text
    assert r.json()["order"]["status"] == "preparing"
    assert r.json()["order"]["status_label"] == "준비 중"

    # 준비 중에서 배달 도착은 아직 이르지만 API 는 완료·취소만 막는다 — 화면에서는 버튼 비활성
    # 2) 배달 출발
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"})
    assert r.status_code == 200, r.text
    assert r.json()["order"]["status"] == "delivering"
    assert r.json()["order"]["status_label"] == "배달 출발"

    # 3) 배달 도착 — 관리자용 mark-arrived: driver_arrived_at + order_events + 손님 채팅 도착 알림
    r = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["chat_notice_sent"] is True
    assert body["driver_arrived_at"].endswith("+07:00")
    assert body["order"]["driver_arrived_at"] == body["driver_arrived_at"]
    assert body["order"]["status"] == "delivering"   # 주문 상태는 그대로, 도착 시각만 기록

    stored = tmp_store.get_order(order_id)
    assert stored["driver_arrived_at"] == body["driver_arrived_at"]
    assert any(h["label"] == orders_mod.DRIVER_ARRIVED_EVENT_LABEL for h in stored["history"])

    # 손님 5초 폴링 응답에도 도착 시각이 보인다
    polled = client.get(f"/api/orders/{order_id}", params={"token": customer_token}).json()["order"]
    assert polled["driver_arrived_at"] == body["driver_arrived_at"]
    assert "driver_token" not in polled

    # 손님 채팅 세션에 기존 기사 도착 알림과 같은 문구가 1회 저장된다
    msgs = _session_messages(client, sid)
    notices = [m for m in msgs if orders_mod.is_driver_arrived_chat_message(m["text"])]
    assert len(notices) == 1 and notices[0]["role"] == "assistant"

    # 두 번 눌러도(이미 도착 기록) changed=False — 중복 이력·중복 알림 없음
    again = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    assert len([m for m in _session_messages(client, sid) if orders_mod.is_driver_arrived_chat_message(m["text"])]) == 1
    assert len([
        h for h in tmp_store.get_order(order_id)["history"]
        if h["label"] == orders_mod.DRIVER_ARRIVED_EVENT_LABEL
    ]) == 1

    # 4) 배달 완료 — 완료 감사 문구도 기존과 같이 1회
    r = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["order"]["status"] == "completed"
    assert body["order"]["status_label"] == "배달 완료"
    assert body["thanks_notice_sent"] is True
    msgs = _session_messages(client, sid)
    assert len([m for m in msgs if m["text"] == orders_mod.COMPLETION_THANKS_CHAT_MESSAGE]) == 1

    # 완료된 주문에 배달 도착 → 409
    blocked = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "invalid_status_transition"


def test_admin_mark_arrived_not_found_and_cancelled(client, tmp_store, stub_dk):
    _admin_login(client)
    assert client.post("/api/admin/orders/WR-20990101-001/mark-arrived", json={}).status_code == 404

    data = _create(client)
    order_id = data["order_id"]
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "cancelled"}).status_code == 200
    resp = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert resp.status_code == 409
    assert resp.json()["code"] == "invalid_status_transition"
    assert not tmp_store.get_order(order_id)["driver_arrived_at"]


def test_admin_status_invalid_transition_is_409(client, tmp_store, stub_dk):
    data = _create(client)
    order_id = data["order_id"]
    _admin_login(client)
    # 접수 대기 → 배달 완료 건너뛰기 금지 (기존 관리자 상태 API 규칙 유지)
    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
    assert resp.status_code == 409
    assert resp.json()["code"] == "invalid_transition"


# ---------------------------------------------------------------------------
# 4. /chat 전체 인라인 기능 유지 회귀 — 기존 손님 화면 요소
# ---------------------------------------------------------------------------

def test_chat_guest_inline_features_preserved(client):
    html = client.get("/chat").text
    for marker in [
        'id="trSteps"', 'id="trSummary"', 'id="trMeta"', 'id="trArrivalAckBtn"',
        'id="trAddBtn"', 'id="wakeLockToggle"',
        "checkOrderAlertTransitions", "arrival_unanswered_5m", "manual_arrival_ping_count",
    ]:
        assert marker in html, marker


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima(name):
    esprima = pytest.importorskip("esprima")
    html = (Path(__file__).resolve().parent.parent / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


def test_sw_js_parses_with_esprima():
    esprima = pytest.importorskip("esprima")
    src = (Path(__file__).resolve().parent.parent / "web" / "sw.js").read_text(encoding="utf-8")
    esprima.parseScript(src)
