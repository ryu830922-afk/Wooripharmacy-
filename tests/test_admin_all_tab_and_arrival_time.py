# -*- coding: utf-8 -*-
"""🗂️ /admin [전체] 탭 = 진행 중 주문만 · 취소건은 [주문 취소건] 탭 / 🛵 '배달기사가 도착했습니다. (도착 HH:MM)'.

연욱님 요청(2026-12-23):
- "전체에 취소된거 있으니깐 보기 불편해 주문취소건으로 보관되고 전체는 현재 진행중인 주문만 나오게해줘"
- "배달기사 도착했습니다 옆에 도착시간 표시해줘"

- [전체] 탭: pending · preparing · delivering · ready_for_pickup 만 표시 (completed · cancelled 제외)
  · 전체 탭 건수 배지(allBadge)도 진행 중 주문 건수만 센다
  · 완료 주문은 [배달 종료건], 취소 주문(10분 무응답 자동 취소 포함)은 [주문 취소건] 탭에 보관
- 기사 도착 채팅 알림: mark-arrived · driver arrive · ping-arrival 모두
  '배달기사가 도착했습니다. (도착 HH:MM)' — driver_arrived_at 기준(호치민 시간), 없으면 현재 시각
- /chat 의 [확인했습니다] 버튼 조건은 부분 문자열(indexOf) 비교라 새 형식에도 그대로 붙는다
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import orders as orders_mod

VN_TZ = timezone(timedelta(hours=7))


def _vn(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, 0, tzinfo=VN_TZ)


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


def _to_delivering(client, order_id):
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    assert client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    ).status_code == 200


# ---------------------------------------------------------------------------
# 1. /admin [전체] 탭 = 진행 중 주문만 · [주문 취소건] 탭 분리
# ---------------------------------------------------------------------------

def test_admin_all_tab_filter_is_active_orders_only(client):
    html = client.get("/admin").text
    # 진행 중 상태 목록 — 접수 대기·준비 중·배달 출발·포장 완료
    assert 'const ACTIVE_ORDER_STATUSES = ["pending", "preparing", "delivering", "ready_for_pickup"];' in html
    assert "function isActiveOrder(o) {" in html
    assert 'return !!(o && ACTIVE_ORDER_STATUSES.indexOf(o.status || "pending") >= 0);' in html
    # [전체] 탭 필터는 isActiveOrder 만 사용한다 — completed · cancelled 는 제외
    render = html[html.index("function renderOrders()"):html.index("function buildOrderCard(order)")]
    assert 'list = state.orders.filter((o) => isActiveOrder(o));' in render
    assert 'o.status !== "completed"' not in render
    assert 'o.status !== "cancelled"' not in render


def test_admin_all_tab_empty_guide_points_to_completed_and_cancelled_tabs(client):
    html = client.get("/admin").text
    render = html[html.index("function renderOrders()"):html.index("function buildOrderCard(order)")]
    assert "진행 중인 주문이 없어요. 배달 완료된 주문은 [배달 종료건] 탭, 취소된 주문은 [주문 취소건] 탭에서 볼 수 있어요." in render
    assert "진행 중인 주문이 없어요. 배달 완료된 주문은 [배달 종료건] 탭에서 볼 수 있어요." in render
    assert "진행 중인 주문이 없어요. 취소된 주문은 [주문 취소건] 탭에서 볼 수 있어요." in render


def test_admin_cancelled_tab_and_stat_card_are_labeled_order_cancelled(client):
    html = client.get("/admin").text
    assert '<button class="tab" data-filter="cancelled" type="button">주문 취소건</button>' in html
    assert '<div class="num" id="cnt-cancelled">0</div><div class="lab">주문 취소건</div>' in html
    assert 'data-filter="cancelled" type="button">취소</button>' not in html
    # 탭 순서 그대로 — 전체 → 접수 대기 → 준비 중 → 배달 출발 → 배달 종료건 → 주문 취소건 → 손님 실시간 채팅 → 예약주문건 → 포장 완료
    tabs_start = html.index('<div class="tabs" id="tabs"')
    tabs_html = html[tabs_start:html.index("</div>", tabs_start)]
    order = [
        'data-filter="all"',
        'data-filter="pending"',
        'data-filter="preparing"',
        'data-filter="delivering"',
        'data-filter="completed"',
        'data-filter="cancelled"',
        'id="chatsTab"',
        'data-filter="scheduled"',
        'data-filter="ready_for_pickup"',
    ]
    positions = [tabs_html.index(marker) for marker in order]
    assert positions == sorted(positions)


def test_admin_all_tab_count_badge_counts_only_active_orders(client):
    html = client.get("/admin").text
    assert '<span id="allBadge" class="tab-badge hidden"></span>' in html
    stats = html[html.index("function renderStats()"):html.index("function recomputeCounts()")]
    assert "const activeCount = activeOrderCount(c);" in stats
    assert "const allBadge = $(\"allBadge\");" in stats
    assert "allBadge.textContent = String(activeCount);" in stats
    assert "allBadge.classList.toggle(\"hidden\", activeCount <= 0);" in stats
    # 진행 중 4개 상태(pending·preparing·delivering·ready_for_pickup)만 합산 — completed · cancelled 제외
    helper = html[html.index("function activeOrderCount(counts)"):html.index("function actionsFor(order)")]
    assert "return ACTIVE_ORDER_STATUSES.reduce((sum, code) => sum + Number(c[code] || 0), 0);" in helper
    assert "completed" not in helper and "cancelled" not in helper


def test_admin_orders_api_keeps_cancelled_for_cancelled_tab_while_active_counts_exclude_them(
    client, tmp_store, stub_dk, monkeypatch
):
    import shop_policy

    _admin_login(client)
    monkeypatch.setattr(shop_policy, "vn_now", lambda: _vn(2026, 12, 21, 12, 0))
    active = _create(client, phone="090 111 2222")
    cancelled = _create(client, phone="090 333 4444")
    completed = _create(client, phone="090 555 6666")
    updated, _ = tmp_store.update_status(cancelled["order_id"], "cancelled", reason="무응답", now=_vn(2026, 12, 21, 11, 0))
    assert updated["status"] == "cancelled"
    for st in ("preparing", "delivering", "completed"):
        tmp_store.update_status(completed["order_id"], st, now=_vn(2026, 12, 21, 11, 30))

    data = client.get("/api/admin/orders").json()
    ids = [o["order_id"] for o in data["orders"]]
    by_id = {o["order_id"]: o for o in data["orders"]}
    # 취소건은 [주문 취소건] 탭에서 열람할 수 있게 목록에 남아 있고 사유도 함께 온다
    assert cancelled["order_id"] in ids
    assert by_id[cancelled["order_id"]]["status"] == "cancelled"
    assert by_id[cancelled["order_id"]]["cancel_reason"] == "무응답"
    # counts — 진행 중 합계(전체 탭 배지)는 취소·완료를 세지 않는다
    counts = data["counts"]
    assert counts["pending"] == 1 and counts["cancelled"] == 1
    active_total = sum(int(counts.get(code) or 0) for code in ("pending", "preparing", "delivering", "ready_for_pickup"))
    assert active_total == 1
    # 전체 탭 필터(isActiveOrder)대로 거르면 진행 중 주문만 남는다
    active_statuses = ("pending", "preparing", "delivering", "ready_for_pickup")
    all_tab_ids = [
        o["order_id"] for o in data["orders"]
        if (o.get("status") or "pending") in active_statuses
    ]
    assert all_tab_ids == [active["order_id"]]


# ---------------------------------------------------------------------------
# 2. 🛵 '배달기사가 도착했습니다. (도착 HH:MM)' — 채팅 알림 문구
# ---------------------------------------------------------------------------

def test_driver_arrived_chat_message_formats_vietnam_time():
    assert (
        orders_mod.driver_arrived_chat_message("2026-12-23T20:30:00+07:00")
        == "배달기사가 도착했습니다. (도착 20:30)"
    )
    # UTC 등 다른 시간대 표기도 호치민 시간(UTC+7)으로 바꾸어 붙인다
    assert (
        orders_mod.driver_arrived_chat_message("2026-12-23T13:30:00+00:00")
        == "배달기사가 도착했습니다. (도착 20:30)"
    )
    # 타임존 없는 값은 호치민 시간으로 해석
    assert (
        orders_mod.driver_arrived_chat_message("2026-12-23T09:05:00")
        == "배달기사가 도착했습니다. (도착 09:05)"
    )


def test_driver_arrived_chat_message_falls_back_to_now_when_arrived_at_missing():
    assert (
        orders_mod.driver_arrived_chat_message("", now=_vn(2026, 12, 23, 8, 7))
        == "배달기사가 도착했습니다. (도착 08:07)"
    )
    assert (
        orders_mod.driver_arrived_chat_message(None, now=datetime(2026, 12, 23, 1, 7, tzinfo=timezone.utc))
        == "배달기사가 도착했습니다. (도착 08:07)"
    )
    assert (
        orders_mod.driver_arrived_chat_message("not-a-date", now=_vn(2026, 12, 23, 21, 45))
        == "배달기사가 도착했습니다. (도착 21:45)"
    )
    text = orders_mod.driver_arrived_chat_message("")
    assert re.fullmatch(r"배달기사가 도착했습니다\. \(도착 \d{2}:\d{2}\)", text)


def test_is_driver_arrived_chat_message_accepts_old_and_new_format():
    assert orders_mod.is_driver_arrived_chat_message("배달기사가 도착했습니다.") is True
    assert orders_mod.is_driver_arrived_chat_message("배달기사가 도착했습니다. (도착 20:30)") is True
    assert orders_mod.is_driver_arrived_chat_message("배달기사가 도착했습니다!") is False
    assert orders_mod.is_driver_arrived_chat_message("배달기사 도착 후 5분이 지났습니다.") is False
    assert orders_mod.is_driver_arrived_chat_message("") is False


def test_mark_arrived_chat_message_has_arrival_time_from_driver_arrived_at(client, tmp_store, stub_dk):
    sid = "arr-time-mark-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)

    body = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={}).json()
    assert body["chat_notice_sent"] is True
    arrived_hhmm = body["driver_arrived_at"][11:16]
    texts = [m["text"] for m in _session_messages(client, sid)]
    assert f"배달기사가 도착했습니다. (도착 {arrived_hhmm})" in texts
    # 다시 눌러도 1회만
    client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    notices = [
        m["text"] for m in _session_messages(client, sid)
        if orders_mod.is_driver_arrived_chat_message(m["text"])
    ]
    assert notices == [f"배달기사가 도착했습니다. (도착 {arrived_hhmm})"]


def test_driver_arrive_chat_message_has_arrival_time_from_driver_arrived_at(client, tmp_store, stub_dk):
    sid = "arr-time-driver-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    body = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).json()
    assert body["chat_notice_sent"] is True
    arrived_hhmm = body["driver_arrived_at"][11:16]
    texts = [m["text"] for m in _session_messages(client, sid)]
    assert f"배달기사가 도착했습니다. (도착 {arrived_hhmm})" in texts


def test_ping_arrival_chat_message_uses_current_time_when_no_driver_arrived_at(client, tmp_store, stub_dk):
    sid = "arr-time-ping-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    _admin_login(client)
    _to_delivering(client, order_id)

    before_hhmm = orders_mod.now_vn()[11:16]
    body = client.post(f"/api/admin/orders/{order_id}/ping-arrival", json={}).json()
    after_hhmm = orders_mod.now_vn()[11:16]
    assert body["chat_notice_sent"] is True
    assert body["order"].get("driver_arrived_at", "") == ""
    notices = [
        m["text"] for m in _session_messages(client, sid)
        if orders_mod.is_driver_arrived_chat_message(m["text"])
    ]
    assert len(notices) == 1
    assert notices[0] in (
        f"배달기사가 도착했습니다. (도착 {before_hhmm})",
        f"배달기사가 도착했습니다. (도착 {after_hhmm})",
    )


# ---------------------------------------------------------------------------
# 3. /chat 프론트 — [확인했습니다] 버튼·도착 안내 감지가 새 문구에서도 동작
# ---------------------------------------------------------------------------

def test_chat_frontend_ack_button_condition_matches_message_with_arrival_time(client):
    html = client.get("/chat").text
    # 말풍선 [확인했습니다] 버튼 조건 · 폴링 도착 안내 감지 모두 부분 문자열(indexOf) 비교
    assert 'String(text || "").indexOf("배달기사가 도착했습니다") >= 0' in html
    assert 'String(msg.text || "").indexOf("배달기사가 도착했습니다") >= 0' in html
    # 실제 새 문구가 그 조건에 걸린다
    new_msg = orders_mod.driver_arrived_chat_message("2026-12-23T20:30:00+07:00")
    assert new_msg == "배달기사가 도착했습니다. (도착 20:30)"
    assert new_msg.find("배달기사가 도착했습니다") >= 0
    assert new_msg.startswith(orders_mod.DRIVER_ARRIVED_CHAT_MESSAGE)
    # 새 문구는 5분 무응답 안내와 섞이지 않는다 ('도착 후 5분이 지났습니다' 는 별도 문구)
    assert "도착 후 5분이 지났습니다" not in new_msg


# ---------------------------------------------------------------------------
# 4. 👋 확인 전 / 확인 완료 — /chat 팝업·인라인 카드 · /admin 주문 카드·채팅 모달
# ---------------------------------------------------------------------------

def test_chat_popup_and_inline_card_show_ack_pending_and_done_states(client):
    html = client.get("/chat").text
    # #statusPopupModal 상태 배지 — 확인 전(주황) / 확인 완료(초록)
    assert 'id="statusPopupState"' in html
    assert 'class="arrival-popup-state hidden"' in html
    assert ".arrival-popup-state.acked" in html
    # 인라인 도착 카드 — 확인 전 배지 + 확인 완료 배지
    assert '<div id="trArrivalPendingBadge" class="tr-ack-badge pending hidden">⏳ 확인 전</div>' in html
    assert '<div id="trArrivalAckBadge" class="tr-ack-badge hidden">✅ 도착 확인 완료</div>' in html
    assert ".tr-ack-badge.pending" in html
    # 상태 문구 helper
    assert "function arrivalAckStateText(order) {" in html
    assert 'pending: "⏳ 확인 전"' in html
    assert 'done: "✅ 확인 완료" + (ackHhmm ? " (" + ackHhmm + ")" : "")' in html
    # 팝업 동기화 함수 — 상태 배지가 선택(confirmed / wrong)에 따라 바뀐다
    assert "function syncStatusPopupAckState() {" in html
    assert "stateBox.textContent = info.statusText;" in html
    assert 'stateBox.classList.toggle("wrong", info.choice === "wrong");' in html
    assert '"주문장소가 맞습니다"' in html and '"주문 장소가 아니에요"' in html
    # 📍 도착 위치 확인 2버튼 상태 문구
    assert "function arrivalLocationStateText(order) {" in html
    assert '"✅ 주문장소가 맞습니다"' in html
    assert '"⚠️ 주문 장소가 아니에요"' in html
    # showStatusPopup · renderTracker 에서 즉시 동기화
    show = html[html.index("function showStatusPopup(opts) {"):html.index("function closeStatusPopup() {")]
    assert "syncStatusPopupAckState();" in show
    render = html[html.index("function renderTracker() {"):html.index("function updateOrderStatusBar(order) {")]
    assert "syncStatusPopupAckState();" in render
    # 팝업 [주문장소가 맞습니다] → 성공하면 팝업 자동 닫기 · [주문 장소가 아니에요] → '잠시만요 기사한테 확인해보겠습니다' 안내
    ack = html[html.index("async function confirmArrivalAckFromPopup() {"):html.index("// 🔔 '소리·알림 켜기' 버튼")]
    assert "if (sentAck || alreadySame) {" in ack
    assert "syncStatusPopupAckState();" in ack
    assert 'if (pick === "wrong") {' in ack
    assert "showArrivalWrongNoticeInPopup();" in ack
    assert "closeStatusPopup();" in ack
    # 📍 '주문 장소가 아니에요' — 팝업 본문을 정확한 문구로 바꾸고 [확인] 버튼만 남긴다
    assert 'const ARRIVAL_WRONG_NOTICE_TEXT = "잠시만요 기사한테 확인해보겠습니다";' in html
    assert "function showArrivalWrongNoticeInPopup() {" in html
    notice_start = html.index("function showArrivalWrongNoticeInPopup() {")
    notice = html[notice_start:html.index("// 🎉 배달 완료", notice_start)]
    assert 'desc.textContent = ARRIVAL_WRONG_NOTICE_TEXT;' in notice
    assert 'desc.classList.add("wrong-notice");' in notice
    assert 'ackRow.classList.add("hidden");' in notice
    assert 'closeBtn.textContent = "확인";' in notice
    assert 'closeBtn.classList.add("confirm");' in notice
    # 인라인 카드 — 확인 전/완료 토글
    arrival_fn = html[html.index("function updateTrackerArrival(order) {"):html.index("// ---- 🔒 사장님 전용 상태 버튼")]
    assert 'if (pendingBadge) pendingBadge.classList.toggle("hidden", ackInfo.acked);' in arrival_fn
    assert 'ackBadge.classList.toggle("hidden", !ackInfo.acked);' in arrival_fn


def test_admin_order_card_and_chat_modal_show_ack_pending_and_done_badge(client):
    html = client.get("/admin").text
    # 주문 카드 도착 안내 줄 — ⏳ 손님 확인 전 / ✅ 주문장소가 맞습니다 / ⚠️ 주문 장소가 아니에요
    assert "function arrivalAckBadgeNode(arrival) {" in html
    assert "function arrivalLocationBadgeInfo(src) {" in html
    assert 'text: "✅ 주문장소가 맞습니다"' in html
    assert 'text: "⚠️ 주문 장소가 아니에요"' in html
    assert 'return { cls: "pending", text: "⏳ 손님 확인 전" };' in html
    assert ".arrival-ack-badge.pending" in html and ".arrival-ack-badge.acked" in html and ".arrival-ack-badge.wrong" in html
    card = html[html.index("function buildOrderCard(order)"):html.index("function buildOrderSteps(order)")]
    assert "const locInfo = arrivalLocationBadgeInfo(order);" in card
    assert 'el("span", "arrival-ack-badge " + locInfo.cls, locInfo.text)' in card
    assert 'card.appendChild(ackBox);' in card
    # 사장님 전용 상태 바 안내도 도착 위치 확인 상태 반영
    assert 'else if (arrived) hintText = "🛵 배달 도착 기록됨 · " + arrivalLocationBadgeInfo(order).text;' in html
    # 주문 카드 손님 채팅 모달 — '배달기사가 도착했습니다' 말풍선 옆 배지
    node = html[html.index("function chatMessageNode(m, arrival) {"):html.index("function arrivalAckBadgeNode(arrival) {")]
    assert 'if (role === "assistant" && String(m.text || "").indexOf("배달기사가 도착했습니다") >= 0) {' in node
    assert "meta.appendChild(arrivalAckBadgeNode(arrival));" in node
    assert "msgs.forEach((m) => box.appendChild(chatMessageNode(m, state.orderChat.arrival || findOrderById(state.orderChat.orderId))));" in html
    assert "state.orderChat.arrival = res.data.arrival || null;" in html
    # 채팅 탭(손님 실시간 채팅) 대화 내역에도 같은 배지
    assert "meta.appendChild(arrivalAckBadgeNode(state.chatArrival));" in html
    assert "state.chatArrival = res.data.arrival || null;" in html


def test_admin_chat_detail_arrival_ack_state_pending_then_done_via_ack_and_chat(client, tmp_store, stub_dk):
    import server as server_mod

    sid = "ack-badge-chat-0001"
    created = _create(client, session_id=sid)
    order_id = created["order_id"]
    token = created["order_token"]
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _admin_login(client)
    _to_delivering(client, order_id)
    # 직원 직접 답변 모드 — AI 호출 없이 손님 메시지만 저장
    server_mod.chat_session_store.set_staff_takeover(sid, True)

    # 도착 전 — 확인 상태 비어 있음
    detail = client.get(f"/api/admin/chats/{sid}").json()
    assert detail["arrival"]["order_id"] == order_id
    assert detail["arrival"]["driver_arrived_at"] == ""
    assert detail["arrival"]["customer_arrival_ack_at"] == ""

    # 기사 도착 → 확인 전
    arrived = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).json()
    detail = client.get(f"/api/admin/chats/{sid}").json()
    assert detail["arrival"]["driver_arrived_at"] == arrived["driver_arrived_at"]
    assert detail["arrival"]["customer_arrival_ack_at"] == ""
    # 도착 안내 말풍선(도착 시각 포함)도 함께 내려온다
    assert any(orders_mod.is_driver_arrived_chat_message(m["text"]) for m in detail["messages"])

    # 손님이 채팅으로 '내려갈게요' → customer_arrival_ack_at 즉시 기록 → 확인 완료
    chat = client.post("/api/chat", json={
        "session_id": sid,
        "messages": [{"role": "user", "content": "내려갈게요"}],
    })
    assert chat.status_code == 200, chat.text
    detail = client.get(f"/api/admin/chats/{sid}").json()
    ack_at = detail["arrival"]["customer_arrival_ack_at"]
    assert ack_at != "" and ack_at.endswith("+07:00")

    # /admin 주문 카드 데이터에도 같은 확인 완료 시각이 내려온다
    orders = client.get("/api/admin/orders").json()["orders"]
    card = [o for o in orders if o["order_id"] == order_id][0]
    assert card["customer_arrival_ack_at"] == ack_at
    assert card["arrival_unanswered_5m"] is False

    # 확인했습니다 버튼(ack-arrival) 경로도 같은 필드를 채운다
    sid2 = "ack-badge-chat-0002"
    created2 = _create(client, session_id=sid2)
    order2 = created2["order_id"]
    dtoken2 = tmp_store.get_order(order2)["driver_token"]
    server_mod.chat_session_store.set_staff_takeover(sid2, True)
    client.post(f"/api/driver/{order2}/arrive", json={"token": dtoken2})
    assert client.get(f"/api/admin/chats/{sid2}").json()["arrival"]["customer_arrival_ack_at"] == ""
    ack = client.post(f"/api/orders/{order2}/ack-arrival", json={"token": created2["order_token"]})
    assert ack.status_code == 200, ack.text
    detail2 = client.get(f"/api/admin/chats/{sid2}").json()
    assert detail2["arrival"]["customer_arrival_ack_at"] == ack.json()["customer_arrival_ack_at"]
