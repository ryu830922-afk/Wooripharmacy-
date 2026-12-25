# -*- coding: utf-8 -*-
"""🔔 도착 후 5분 무응답 알림 소리 누락(레이스) 근본 수정 + 5분/7분 3초 긴급 알람.

연욱님 확인: "도착후 5분 알림만 소리안나" (Android Chrome · WR-20261223-015 테스트 중)
- 다른 소리(배달 도착 · 🔔 소리·알림 켜기 · WAV 자체)는 정상, 유독 5분 무응답 알림(notice5)만 조용히 넘어감.

원인 (web/chat.html):
1. checkOrderAlertTransitions() — tracker.lastArrivalNotice5m == null 인 첫 관측(새로고침·탭 복귀·재연결 직후)에서
   notice5 === true 가 오면 소리·팝업을 아예 건너뜀.
2. handlePolledMessage() — 서버 5분 안내 채팅("🔔 배달기사 도착 후 5분이 지났습니다. …")이 주문 폴링보다 먼저 들어오면
   isArrivalNoticeMessage 에 걸리지 않아 일반 '띵'만 나거나 sending 에 씹혀 playArrivalAlert·5m 팝업이 실행되지 않음.

수정:
- isArrival5mNoticeMessage(msg) + handlePolledMessage() 에서 즉시 fireArrivalAutoAlert(orderId, "5m") + 강제 스크롤 + 띵 중복 금지.
- checkOrderAlertTransitions() null 경로에서도 확인(ack) 전·진행 중(delivering)·notifiedKeys 미기록·
  신선도(arrivalStageIsFreshSinceWatch: 도착 후 5분 경과 시점 ≥ 추적 시작 - 120초) 이면 5m/7m/10m 를 울린다.
- 5분/7분 무응답은 0.68초 단발 playArrivalAlert() 대신 playUrgent3sAlarm() — 웹오디오 4회(0·0.75·1.5·2.25초)
  + 인라인 ARRIVAL_WAV_DATA_URI <audio> 반복 + 3초 진동. ✅ 확인했습니다(팝업·카드·말풍선·채팅 응답) 또는 팝업 닫기 시
  stopUrgentAlarm() 으로 즉시 중지.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import orders as orders_mod

ROOT = Path(__file__).resolve().parent.parent
MSG_5M = "🔔 배달기사 도착 후 5분이 지났습니다. 10분 이상 지연 시 배달주문 취소됩니다."
MSG_5M_KEY = "도착 후 5분이 지났습니다"
VN_TZ = orders_mod.VN_TZ


def _chat_html(client):
    return client.get("/chat").text


def _js(html: str) -> str:
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    return "\n".join(scripts)


def _block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]


def _fn(src: str, name: str, next_marker: str) -> str:
    """이름으로 함수 본문 블록 추출 — src 는 JS 전체(또는 chat.html 전체)."""
    start = "function " + name + "("
    i = src.index(start)
    j = src.index(next_marker, i)
    return src[i:j]


# ---------------------------------------------------------------------------
# 1. 5분 무응답 안내 메시지 감지 helper
# ---------------------------------------------------------------------------

def test_is_arrival_5m_notice_message_helper_detects_server_5m_text(client):
    html = _chat_html(client)
    helper = _block(html, "function isArrival5mNoticeMessage(msg) {", "// ---- 손님 세션 ID · 3초 폴링")
    assert 'msg.role === "assistant"' in helper
    assert f'indexOf("{MSG_5M_KEY}") >= 0' in helper
    # 서버가 실제로 저장하는 5분 안내 문구가 이 부분문자열을 포함해야 감지가 맞물린다
    assert MSG_5M_KEY in orders_mod.ARRIVAL_5M_CHAT_MESSAGE
    assert MSG_5M_KEY in MSG_5M
    # 기존 도착 메시지 감지 helper 와 별개
    assert "function isArrivalNoticeMessage(msg)" in html


def test_handle_polled_message_fires_5m_alert_and_force_scrolls(client):
    html = _chat_html(client)
    fn = _block(html, "function handlePolledMessage(msg) {", "async function pollSessionMessages()")
    assert "const isArrival5mNotice = isArrival5mNoticeMessage(msg);" in fn
    assert "const isArrival7mNotice = isArrival7mNoticeMessage(msg);" in fn
    # 5분·7분·10분 안내도 전송 중(sending)이어도 절대 건너뛰지 않는다
    assert 'if (msg.role === "assistant" && (!sending || isArrivalNotice || isArrival5mNotice || isArrival7mNotice || isArrival10mNotice)) {' in fn
    # 그린 직후 맨 아래로 강제 스크롤 + 3초 긴급 알람/5분 팝업 실행
    assert "if (isArrival5mNotice) {" in fn
    inside = fn[fn.index("if (isArrival5mNotice) {"):fn.index("} else if (!isArrivalNotice) {")]
    assert "scrollToBottom(true);" in inside
    assert "fireArrival5mAlertFromChatMessage();" in inside
    # 7분 안내도 같은 방식으로 즉시 알람·팝업 (일반 '띵' 배제)
    assert "} else if (isArrival7mNotice) {" in inside
    assert "fireArrival7mAlertFromChatMessage();" in inside
    # 5분·7분 안내는 일반 '띵'을 중복으로 울리지 않는다 (else if 로 배제)
    assert "else if (!isArrivalNotice)" in fn
    assert fn.index("fireArrival5mAlertFromChatMessage();") < fn.index("} else if (!isArrivalNotice) {")
    assert fn.index("fireArrival7mAlertFromChatMessage();") < fn.index("} else if (!isArrivalNotice) {")


def test_fire_arrival_5m_alert_from_chat_message_guards_and_calls_auto_alert_5m(client):
    html = _chat_html(client)
    fn = _block(
        html, "function fireArrival5mAlertFromChatMessage() {", "// 👋 기사 도착 후 손님이 채팅 메시지를 보내면"
    )
    assert "if (mirror.active) return;" in fn
    assert "customer_arrival_ack_at" in fn
    assert 'status === "completed" || status === "cancelled"' in fn
    assert 'fireArrivalAutoAlert(orderId, "5m");' in fn
    # 주문 폴링에서 오는 5분 알림과 같은 키(orderId:arrival-auto:5m)로 중복 방지 — fireArrivalAutoAlert 내부에서 걸러진다
    auto = _block(html, "function fireArrivalAutoAlert(orderId, stage) {", "function renderManualPingNotice(count, pingAt) {")
    assert 'const key = orderId + ":arrival-auto:" + stage;' in auto
    assert "if (tracker.notifiedKeys.has(key)) return;" in auto
    assert "tracker.notifiedKeys.add(key);" in auto


# ---------------------------------------------------------------------------
# 2. checkOrderAlertTransitions — lastArrivalNotice5m == null 경로에서도 신선한 알림은 스킵하지 않는다
# ---------------------------------------------------------------------------

def test_null_baseline_branch_fires_fresh_unacked_5m_7m_10m_alerts(client):
    html = _chat_html(client)
    check = _block(
        html,
        "function checkOrderAlertTransitions(order, isFirstSnapshot) {",
        "// 🔔 '이 화면에서 주문 추적을 시작한 뒤'에 들어온 도착 알림인지",
    )
    null_branch = _block(check, "if (tracker.lastArrivalNotice5m == null) {", "} else {")
    # 첫 관측이라도 ack 전·진행 중이면 5분 알림을 건너뛰지 않는다
    assert "if (!arrivalAcked && activeDelivery && notice5 && !tracker.notifiedKeys.has(orderId + \":arrival-auto:5m\")" in null_branch
    assert 'arrivalStageIsFreshSinceWatch(order, "5m", snapshot)' in null_branch
    assert 'fireArrivalAutoAlert(orderId, "5m");' in null_branch
    # 7분·10분도 같은 방어 로직
    assert "if (!arrivalAcked && activeDelivery && ping7 && !tracker.notifiedKeys.has(orderId + \":arrival-auto:7m\")" in null_branch
    assert 'arrivalStageIsFreshSinceWatch(order, "7m", snapshot)' in null_branch
    assert 'fireArrivalAutoAlert(orderId, "7m");' in null_branch
    assert "if (!arrivalAcked && (activeDelivery || orderStatus === \"cancelled\") && notice10 && !tracker.notifiedKeys.has(orderId + \":arrival-auto:10m\")" in null_branch
    assert 'arrivalStageIsFreshSinceWatch(order, "10m", snapshot)' in null_branch
    assert 'fireArrivalAutoAlert(orderId, "10m");' in null_branch
    # 기준값 저장은 그대로 유지
    assert "tracker.lastArrivalNotice5m = notice5;" in null_branch
    assert "tracker.lastArrivalPing7m = ping7;" in null_branch
    assert "tracker.lastArrivalNotice10m = notice10;" in null_branch
    # 기존 전환 감지(else) 경로도 그대로 유지 + ack 전용 가드
    else_branch = check[check.index("} else {"):check.index("// 👋 손님이 이미 확인(채팅 응답 포함)한 주문이면")]
    assert "if (!arrivalAcked && notice5 && !tracker.lastArrivalNotice5m) {" in else_branch
    assert 'fireArrivalAutoAlert(orderId, "5m");' in else_branch
    assert 'fireArrivalAutoAlert(orderId, "7m");' in else_branch
    assert 'fireArrivalAutoAlert(orderId, "10m");' in else_branch
    # 이미 확인한 주문이면 울리던 긴급 알람을 멈춘다
    assert "if (arrivalAcked) stopUrgentAlarm();" in check


def test_arrival_stage_is_fresh_since_watch_logic(client):
    html = _chat_html(client)
    fn = _block(html, "function arrivalStageIsFreshSinceWatch(order, stage, isFirstSnapshot) {", "// 🔔 5분 무응답 안내가 채팅 폴링")
    # 첫 관측이 아니면 방금 전환된 알림 — 항상 신선
    assert "if (!isFirstSnapshot) return true;" in fn
    # 단계별 경과 초 300(5분)·420(7분)·600(10분)
    assert 'stage === "10m" ? 600 : (stage === "7m" ? 420 : 300)' in fn
    # 도착 시각 + 경과 초 ≥ 추적 시작 - 120초
    assert "arrivedMs + stageSeconds * 1000" in fn
    assert ">= (startedMs - 120000)" in fn
    assert "tracker.watchStartedServerMs" in fn
    assert "order.driver_arrived_at" in fn


# ---------------------------------------------------------------------------
# 3. 5분·7분 3초 긴급 알람 (playUrgent3sAlarm / stopUrgentAlarm)
# ---------------------------------------------------------------------------

def test_fire_arrival_auto_alert_uses_3s_urgent_alarm_for_5m_and_7m(client):
    html = _chat_html(client)
    auto = _block(html, "function fireArrivalAutoAlert(orderId, stage) {", "function renderManualPingNotice(count, pingAt) {")
    assert "playUrgent3sAlarm();" in auto
    assert "playArrivalAlert();" not in auto   # 단발 0.68초음 대신 3초 반복 알람
    assert 'showStatusPopup({ kind: stage });' in auto
    # 10분은 기존처럼 띵 + 팝업(자동 취소 안내)
    ten = auto[auto.index('if (stage === "10m") {'):auto.index("playUrgent3sAlarm();")]
    assert "notifyUnanswered10m(orderId);" in ten
    assert "return;" in ten


def test_play_urgent_3s_alarm_repeats_web_audio_wav_and_vibration_for_3_seconds(client):
    html = _chat_html(client)
    fn = _block(html, "function playUrgent3sAlarm() {", "// 🔔 손님 화면 '띵' 알림")
    assert "if (mirror.active) return;" in fn
    assert "stopUrgentAlarm();" in fn   # 겹쳐 울리지 않게 먼저 정리
    assert "urgentAlarm.active = true;" in fn
    # 3초 진동 패턴
    assert "navigator.vibrate([350, 150, 350, 150, 350, 150, 350, 150, 350])" in fn
    # 웹오디오 4회 + 인라인 WAV 백업 반복
    assert "playPingChime();" in fn
    assert 'playWavFallback("arrival");' in fn
    ticks = _block(html, "const URGENT_ALARM_TICKS_MS = [", ";\n")
    assert "0, 750, 1500, 2250" in ticks
    assert "URGENT_ALARM_TICKS_MS.forEach" in fn
    assert "setTimeout(fire, delay)" in fn
    # 마지막 틱 뒤 ~0.7초 더 울리고 스스로 정리 (총 약 3초)
    assert "if (idx === URGENT_ALARM_TICKS_MS.length - 1) {" in fn
    assert "stopUrgentAlarm(); }, 700);" in fn
    # WAV 길이(0.6~0.8초)와 틱 간격(0.75초)이 맞아 3초 내내 끊김 없이 반복된다
    assert "function stopUrgentAlarm() {" in html


def test_stop_urgent_alarm_clears_timers_vibration_and_wav(client):
    html = _chat_html(client)
    fn = _block(html, "function stopUrgentAlarm() {", "function playUrgent3sAlarm() {")
    assert "urgentAlarm.active = false;" in fn
    assert "clearTimeout(id)" in fn
    assert "urgentAlarm.timers = [];" in fn
    assert "navigator.vibrate(0)" in fn
    assert 'getWavEl("arrival")' in fn
    assert "el.pause();" in fn
    assert "el.currentTime = 0;" in fn


def test_ack_and_popup_close_stop_the_urgent_alarm(client):
    html = _chat_html(client)
    # 팝업 닫기(닫기 버튼·Esc·바깥) → closeStatusPopup
    close = _block(html, "function closeStatusPopup() {", "// 팝업 공통 버튼")
    assert "stopUrgentAlarm();" in close
    # ✅ 확인했습니다 (팝업) → confirmArrivalAckFromPopup 즉시 중지
    popup_ack = _block(html, "async function confirmArrivalAckFromPopup() {", "// 🔔 '소리·알림 켜기' 버튼")
    assert "stopUrgentAlarm();" in popup_ack
    assert popup_ack.index("stopUrgentAlarm();") < popup_ack.index('"/ack-arrival"')
    # 👋 확인했습니다 (말풍선)
    bubble_ack = _block(html, "async function ackDriverArrivalFromBubble(btn) {", "// 👋 기사 도착 확인 ('확인했어요')")
    assert "stopUrgentAlarm();" in bubble_ack
    # 👋 확인했어요 (카드)
    card_ack = _block(html, "async function ackDriverArrival() {", "// 📋 내 주문 — 진행 중 주문이 있으면")
    assert "stopUrgentAlarm();" in card_ack
    # 💬 채팅으로 응답(서버가 도착 확인으로 기록)
    sync = _block(html, "function syncArrivalAckAfterCustomerMessage() {", "// 👋 말풍선 속 '확인했습니다' 버튼")
    assert "stopUrgentAlarm();" in sync
    # 주문 종료·중지·초기화 때도 정리
    finished = _block(html, "function handleTrackerFinished(order) {", "let trackerCheckedAt = \"\";")
    assert "stopUrgentAlarm();" in finished
    stop = _block(html, "function stopTracker(clearSaved) {", "function hideTrackerForAddMedicine()")
    assert "stopUrgentAlarm();" in stop
    assert '$("statusPopupClose").addEventListener("click", closeStatusPopup);' in html
    assert '$("statusPopupAck").addEventListener("click", confirmStatusPopup);' in html


# ---------------------------------------------------------------------------
# 4. 서버 쪽 — 5분 경과 시 채팅 메시지가 실제로 그 문구로 저장되고 주문 플래그가 켜진다
# ---------------------------------------------------------------------------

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


def _to_delivering(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    resp = client.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10})
    assert resp.status_code == 200, resp.text


def _backdate_driver_arrived(store, order_id, seconds_ago):
    old = (datetime.now(VN_TZ) - timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
    conn = sqlite3.connect(store.db_path, timeout=10)
    try:
        conn.execute("UPDATE orders SET driver_arrived_at = ? WHERE order_id = ?", (old, order_id))
        conn.commit()
    finally:
        conn.close()


def test_5m_escalation_message_matches_chat_detector_and_poll_flag(client, tmp_store, stub_dk):
    """서버 5분 단계 — 채팅 폴링으로 '도착 후 5분이 지났습니다' 말풍선이 먼저 와도,
    주문 폴링으로 notice5=true 가 먼저 와도 클라이언트의 두 경로가 모두 3초 알람을 울릴 수 있어야 한다."""
    sid = "arr-5m-race-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    assert client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken}).status_code == 200
    _backdate_driver_arrived(tmp_store, order_id, 301)

    # 채팅 세션 3초 폴링이 먼저 도착하는 경우 — 이 응답에 5분 안내가 포함된다
    resp = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    texts = [m["text"] for m in resp.json()["messages"] if m.get("role") == "assistant"]
    assert texts.count(MSG_5M) == 1
    assert MSG_5M_KEY in MSG_5M

    # 주문 5초 폴링 응답에서도 notice5=true · 수동 핑 카운트 증가(5분 단계)가 보인다
    poll = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert poll.status_code == 200, poll.text
    order = poll.json()["order"]
    assert order["arrival_notice_5m_sent"] is True
    assert order["arrival_ping_7m_sent"] is False
    assert order["arrival_unanswered_5m"] is True
    assert order["manual_arrival_ping_count"] == 1
    assert order["customer_arrival_ack_at"] == ""
    assert order["driver_arrived_at"]


# ---------------------------------------------------------------------------
# 5. 인라인 JS 파싱 (esprima)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima_arrival_5m_sound_race(name):
    esprima = pytest.importorskip("esprima")
    html = (ROOT / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)


def test_sw_js_parses_with_esprima_arrival_5m_sound_race():
    esprima = pytest.importorskip("esprima")
    src = (ROOT / "web" / "sw.js").read_text(encoding="utf-8")
    esprima.parseScript(src)
