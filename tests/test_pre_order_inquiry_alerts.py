# -*- coding: utf-8 -*-
"""🔔 주문 전 문의 알림(소리·토스트·브라우저 알림·Web Push) + 종료된 주문 뒤 새 문의 노출 회귀 테스트.

- [주문 전 문의] 목록 JSON — last_user_message_id / last_message_id 로
  '손님 새 메시지' 와 '직원 답장' 을 구분한다(직원 답장은 last_user_message_id 가 그대로).
- 직원 대기 중(needs_staff=1) · 직원 직접 답변 모드(staff_takeover=True)에서도 손님 후속 메시지는
  사장님 Web Push 를 다시 보낸다(같은 tag inquiry:{sid} 교체 알림) · unread_by_staff +1.
- [약국직원연결] 버튼 중복 클릭은 기존처럼 푸시를 다시 보내지 않는다.
- 완료·취소된 예전 주문이 있는 세션에서 손님이 다시 문의하면 [주문 전 문의] 목록·배지에 보인다
  (진행 중 주문만 제외 — active_session_ids_with_orders · list_pre_order_sessions 모두).
- 완료·취소된 주문이 있어도 새로 연 문의를 사장님이 [닫기] 하면 손님 채팅이 실제로 잠긴다.
- 주문 접수로 자동 닫힘(reason='order')은 주문 채팅을 막지 않고, 주문 취소 후 새 세션 리셋 흐름도 유지한다.
- web/admin.html — loadPreOrderInquiries 의 소리·토스트·브라우저 알림(첫 로딩 제외) + 깜빡임 표시.
"""

from __future__ import annotations

import pytest

import orders as orders_mod
import server

VN_TZ = orders_mod.VN_TZ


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


def _pre_order(client):
    resp = client.get("/api/admin/chats", params={"pre_order_only": 1})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _ids(data):
    return [s["session_id"] for s in data["sessions"]]


def _item(data, sid):
    return [s for s in data["sessions"] if s["session_id"] == sid][0]


def _chat_post(client, text, sid):
    return client.post("/api/chat", json={"messages": [{"role": "user", "content": text}], "session_id": sid})


def _complete_order(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    ).status_code == 200
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"}).status_code == 200


def _cancel_order(client, order_id, reason="재고소진"):
    _admin_login(client)
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "cancelled", "reason": reason}
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
def captured_push(monkeypatch):
    calls = []

    def fake_push(title, body, *, url="/admin", tag=""):
        calls.append({"title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server, "_push_admin", fake_push)
    return calls


# ---------------------------------------------------------------------------
# 1. 목록 JSON — 새 손님 메시지 vs 직원 답장 구분 필드
# ---------------------------------------------------------------------------


def test_pre_order_list_exposes_last_user_message_id_and_staff_reply_does_not_advance_it(client, stub_dk):
    sid = "po-alert-fields-0001"
    first = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "타투받고 진물나는데 약 있나요?"})
    assert first.status_code == 200, first.text
    first_user_id = max(m["id"] for m in first.json()["messages"] if m["role"] == "user")

    _admin_login(client)
    before = _item(_pre_order(client), sid)
    assert before["last_user_message_id"] == first_user_id
    assert before["last_message_id"] >= first_user_id
    assert before["last_message_role"] == "assistant"   # staff-request 뒤 자동 안내 문구까지 저장된다
    assert before["last_user_message"] == "타투받고 진물나는데 약 있나요?"

    # 직원 답장(keep_needs_staff) — role='staff' 만 추가되고 last_user_message_id 는 그대로
    reply = client.post(
        f"/api/admin/chats/{sid}/reply",
        json={"text": "항생제 연고를 바르고 소독해 주세요.", "keep_needs_staff": True},
    )
    assert reply.status_code == 200, reply.text
    after_reply = _item(_pre_order(client), sid)
    assert after_reply["last_user_message_id"] == before["last_user_message_id"]
    assert after_reply["last_message_id"] > before["last_message_id"]
    assert after_reply["last_message_role"] == "staff"
    assert after_reply["needs_staff"] is True and after_reply["unread_count"] == 0

    # 손님 후속 메시지 — last_user_message_id 가 커지고 unread_count 가 다시 올라간다
    follow = _chat_post(client, "어떤 연고예요?", sid)
    assert follow.status_code == 200, follow.text
    assert follow.json()["code"] == "staff_takeover"
    after_user = _item(_pre_order(client), sid)
    assert after_user["last_user_message_id"] > after_reply["last_user_message_id"]
    assert after_user["last_message_role"] == "user"
    assert after_user["last_user_message"] == "어떤 연고예요?"
    assert after_user["unread_count"] == 1 and after_user["needs_staff"] is True


# ---------------------------------------------------------------------------
# 2. 직원 대기·직원 답변 중 손님 후속 메시지 → 사장님 푸시 다시 울림 + unread +1
# ---------------------------------------------------------------------------


def test_followup_message_after_staff_reply_in_pre_order_inquiry_pushes_admin_again(
    client, stub_dk, captured_push, ai_off_default
):
    sid = "po-alert-followup-0001"
    first = client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "타투 진물 문의"})
    assert first.status_code == 200
    pushes = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(pushes) == 1 and pushes[0]["tag"] == "inquiry:" + sid

    _admin_login(client)
    reply = client.post(
        f"/api/admin/chats/{sid}/reply", json={"text": "소독 잘 해주세요.", "keep_needs_staff": True}
    )
    assert reply.status_code == 200 and reply.json()["needs_staff"] is True
    assert len([c for c in captured_push if c["title"] == "💬 새 손님 문의"]) == 1  # 직원 답장은 푸시 없음

    # 손님 후속 메시지 — needs_staff=True 인 채로도 다시 푸시(같은 tag)
    follow = _chat_post(client, "어제부터 진물이 났어요", sid)
    assert follow.status_code == 200, follow.text
    assert follow.json()["code"] == "staff_takeover"
    pushes = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(pushes) == 2
    assert pushes[1]["body"] == "어제부터 진물이 났어요"
    assert pushes[1]["tag"] == "inquiry:" + sid
    assert pushes[1]["url"] == "/admin"

    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    assert session["staff_takeover"] is True
    assert session["unread_by_staff"] == 1


def test_followup_free_text_while_waiting_in_order_session_pushes_admin_again(
    client, tmp_store, stub_dk, captured_push, ai_off_default
):
    sid = "po-alert-followup-order-0001"
    _create(client, session_id=sid)
    first = _chat_post(client, "배달 언제 오나요?", sid)
    assert first.status_code == 200 and first.json()["needs_staff"] is True
    pushes = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(pushes) == 1

    # 손님 → 사장님 답장(staff_takeover) → 손님 후속 메시지 → 다시 푸시 + unread 1
    _admin_login(client)
    client.post(f"/api/admin/chats/{sid}/reply", json={"text": "곧 출발합니다."})
    second = _chat_post(client, "얼마나 걸려요?", sid)
    assert second.status_code == 200 and second.json()["code"] == "staff_takeover"
    pushes = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(pushes) == 2 and pushes[1]["body"] == "얼마나 걸려요?"
    session = server.chat_session_store.get_session(sid)
    assert session["unread_by_staff"] == 1 and session["needs_staff"] is True


def test_duplicate_connect_staff_click_while_already_waiting_does_not_repush(
    client, stub_dk, captured_push, ai_off_default
):
    sid = "po-alert-dup-connect-0001"
    first = _chat_post(client, "약국직원연결", sid)
    assert first.status_code == 200 and first.json()["code"] == "staff_connect_requested"
    # action 신호로 다시 클릭
    client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "약국직원연결"}], "session_id": sid, "action": "connect_staff"},
    )
    pushes = [c for c in captured_push if c["title"] == "💬 새 손님 문의"]
    assert len(pushes) == 1


# ---------------------------------------------------------------------------
# 3. 완료·취소된 예전 주문이 있는 세션 — 새 문의가 [주문 전 문의]에 보인다
# ---------------------------------------------------------------------------


def test_delivered_order_session_reappears_in_pre_order_list_when_customer_inquires_again(
    client, stub_dk, captured_push, ai_off_default
):
    sid = "po-alert-delivered-0001"
    created = _create(client, session_id=sid)
    # 주문 전에 세션이 생겼으니 주문 접수로 자동 닫힘(reason='order') 상태
    assert server.chat_session_store.get_session(sid)["pre_order_closed"] is True
    assert server.chat_session_store.get_session(sid)["pre_order_closed_reason"] == "order"
    _complete_order(client, created["order_id"])
    _admin_login(client)
    assert sid not in _ids(_pre_order(client))

    # 손님이 [약국직원연결] 없이 자유 질문만 보내도 직원 대기(needs_staff)로 올라온다
    resp = _chat_post(client, "두통약 추천해 주세요", sid)
    assert resp.status_code == 200, resp.text
    assert resp.json()["needs_staff"] is True
    assert resp.json()["code"] != "pre_order_closed"

    data = _pre_order(client)
    assert sid in _ids(data)
    item = _item(data, sid)
    assert item["needs_staff"] is True and item["unread_count"] >= 1
    assert data["pre_order_counts"]["attention"] == 1
    assert data["pre_order_counts"]["total"] == 1
    assert any(c["title"] == "💬 새 손님 문의" and c["tag"] == "inquiry:" + sid for c in captured_push)


def test_cancelled_order_session_reappears_in_pre_order_list_on_connect_staff(
    client, stub_dk, captured_push
):
    sid = "po-alert-cancelled-0001"
    created = _create(client, session_id=sid)
    _cancel_order(client, created["order_id"])
    _admin_login(client)
    assert sid not in _ids(_pre_order(client))

    clicked = client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "약국직원연결"}], "session_id": sid, "action": "connect_staff"},
    )
    assert clicked.status_code == 200, clicked.text
    assert clicked.json()["needs_staff"] is True

    data = _pre_order(client)
    assert sid in _ids(data)
    assert data["pre_order_counts"]["attention"] == 1
    assert any(c["title"] == "💬 새 손님 문의" and c["tag"] == "inquiry:" + sid for c in captured_push)


def test_orders_active_session_ids_excludes_completed_and_cancelled(tmp_path):
    store = orders_mod.OrderStore(str(tmp_path / "o.db"))

    def _validated(session_id):
        return {
            "customer_name": "홍길동",
            "phone": "0901234567",
            "order_type": "delivery",
            "address": "푸미흥",
            "address_detail": "",
            "payment_method": "bank_transfer",
            "items": [{"id": "101", "name": "타이레놀", "price_vnd": 15000, "qty": 1}],
            "subtotal_vnd": 15000,
            "session_id": session_id,
        }

    try:
        # 두 주문 모두 session_id 연결 · 완료/취소로 종료
        o1, _t1 = store.create_order(_validated("order-sess-done-0001"), 0, {})
        o2, _t2 = store.create_order(_validated("order-sess-cancel-0001"), 0, {})
        o3, _t3 = store.create_order(_validated("order-sess-active-0001"), 0, {})
        store.update_status(o1["order_id"], "preparing")
        store.update_status(o1["order_id"], "delivering", eta_minutes=10)
        store.update_status(o1["order_id"], "completed")
        store.update_status(o2["order_id"], "cancelled", reason="재고소진")
        # 모든 주문 세션은 session_ids_with_orders 에는 그대로 들어 있다
        all_sids = store.session_ids_with_orders()
        assert {"order-sess-done-0001", "order-sess-cancel-0001", "order-sess-active-0001"} <= all_sids
        active = store.active_session_ids_with_orders()
        assert "order-sess-active-0001" in active
        assert "order-sess-done-0001" not in active
        assert "order-sess-cancel-0001" not in active
        assert o3["order_id"]
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. 완료된 주문이 있어도 새 문의 [닫기]가 실제로 손님 채팅을 잠근다 · 주문 자동 닫힘은 유지
# ---------------------------------------------------------------------------


def test_admin_close_after_finished_order_effectively_locks_new_inquiry(client, stub_dk, ai_off_default):
    sid = "po-alert-close-after-done-0001"
    created = _create(client, session_id=sid)
    _complete_order(client, created["order_id"])
    assert _chat_post(client, "약국직원연결", sid).status_code == 200
    _admin_login(client)
    assert sid in _ids(_pre_order(client))

    closed = client.post(f"/api/admin/chats/{sid}/close-inquiry", json={})
    assert closed.status_code == 200, closed.text
    session = server.chat_session_store.get_session(sid)
    assert session["pre_order_closed"] is True
    assert session["pre_order_closed_reason"] == "admin"

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["pre_order_closed"] is True

    blocked = _chat_post(client, "하나만 더 여쭤볼게요", sid)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "pre_order_closed"

    # [약국직원연결]로 다시 요청하면 같은 세션 그대로 다시 열린다
    reopen = client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "약국직원연결"}], "session_id": sid, "action": "connect_staff"},
    )
    assert reopen.status_code == 200, reopen.text
    assert reopen.json()["needs_staff"] is True
    assert sid in _ids(_pre_order(client))
    assert client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["pre_order_closed"] is False


def test_order_auto_close_keeps_order_chat_open_and_cancelled_order_is_not_locked(
    client, stub_dk, ai_off_default
):
    sid = "po-alert-order-autoclose-0001"
    client.post(f"/api/chat/session/{sid}/staff-request", json={"text": "타이레놀 있나요?"})
    created = _create(client, session_id=sid)
    session = server.chat_session_store.get_session(sid)
    assert session["pre_order_closed"] is True and session["pre_order_closed_reason"] == "order"

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert polled["pre_order_closed"] is False   # 진행 중 주문 채팅은 열려 있다
    sent = _chat_post(client, "사진에 있는 약으로 주세요", sid)
    assert sent.status_code == 200, sent.text

    # 주문 취소 후에도 'order' 자동 닫힘은 pre_order_closed 를 켜지 않는다 → /chat 이 cancelled 세션을 새 세션으로 리셋
    _cancel_order(client, created["order_id"])
    cancelled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assert cancelled["latest_order_status"] == "cancelled"
    assert cancelled["pre_order_closed"] is False


# ---------------------------------------------------------------------------
# 5. /admin HTML — 주문 전 문의 알림(소리·토스트·브라우저 알림) · 깜빡임 표시 마커
# ---------------------------------------------------------------------------


def test_admin_html_pre_order_inquiries_alert_markers(client):
    html = client.get("/admin").text
    load_fn = html[html.index("async function loadPreOrderInquiries(manual)"):html.index("function renderPreOrderInquiryList()")]
    # 첫 로딩은 알림 없이 '이미 본 것'으로 초기화 · 이후 새 문의/새 손님 메시지만 알림
    assert "preOrderInquirySeen: {}, preOrderInquiryAlertsReady: false" in html
    assert "if (!state.preOrderInquiryAlertsReady) {" in load_fn
    assert "preOrderInquiryLastUserId(s) > Number(prev.lastUserMessageId || 0)" in load_fn
    assert "alertNewPreOrderInquiries(newInquiries, newMessages);" in load_fn

    alert_fn = html[html.index("function alertNewPreOrderInquiries(newInquiries, newMessages)"):html.index("async function loadPreOrderInquiries(manual)")]
    assert "playChime();" in alert_fn
    assert "toast(lines[0]" in alert_fn
    assert 'showAdminBrowserNotification("💬 새 주문 전 문의"' in alert_fn
    assert 'showAdminBrowserNotification("💬 문의 새 메시지"' in alert_fn
    assert '"pre-order:" + sid' in alert_fn
    assert '"💬 새 주문 전 문의: "' in alert_fn and '"💬 문의 새 메시지: "' in alert_fn
    # 같은 알림 도우미(renotify: true)를 재사용한다
    notif_fn = html[html.index("function showAdminBrowserNotification(title, body, tag)"):html.index("function newOrderNotifyGroup(list)")]
    assert "renotify: true" in notif_fn

    # 미읽음 항목 깜빡임 표시
    assert "@keyframes poiPulse" in html
    assert ".poi-item.unread" in html
    assert "animation: poiPulse" in html
    assert '(unreadNow ? " unread" : "")' in html
    assert "const unreadNow = Number(s.unread_count || 0) > 0;" in html
