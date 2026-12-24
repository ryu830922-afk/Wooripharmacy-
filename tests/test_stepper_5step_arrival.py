# -*- coding: utf-8 -*-
"""📍 주문 진행 상태 바 5단계 — '배달 출발' 다음에 '배달 도착' 추가 (/admin · /chat).

연욱님 요청(2026-12-24): "배달출발 다음에 배달도착 넣어줘"

- 배달 주문 5단계: 접수 대기 → 준비 중 → 배달 출발 → 배달 도착 → 배달 완료
- 포장·방문예약(pickup) 주문은 기존 4단계(pending → preparing → ready_for_pickup → completed) 그대로
- 상태 강조:
  · delivering + driver_arrived_at 없음 → 1~3단계 done/current(배달 출발), 배달 도착·배달 완료 pending
  · delivering + driver_arrived_at 있음 → 1~3단계 done, 4단계(배달 도착) done+current, 5단계 pending
  · completed → 5단계 모두 done (오래된 주문에 driver_arrived_at 이 없어도 표시 오류 없이 동작)
- 상단 상태 탭/카운트(배달 출발 탭이 delivering 주문을 계속 담당)는 그대로 유지
- 모바일(360~412px)에서 5개 라벨·시각이 카드 밖으로 넘치지 않도록 라벨 nowrap·축소 폰트 + 시각 MM-DD HH:MM
"""

from __future__ import annotations

import re

import pytest

DELIVERY_FLOW_5 = '["pending", "preparing", "delivering", "arrived", "completed"]'
PICKUP_FLOW_4 = '["pending", "preparing", "ready_for_pickup", "completed"]'


def _html(client, path):
    return client.get(path).text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def _admin_steps(client):
    html = _html(client, "/admin")
    return html, _block(html, "function buildOrderSteps(order) {", "function buildAdminStatusBar(order) {")


def _chat_steps(client):
    html = _html(client, "/chat")
    return html, _block(html, "function renderTracker() {", "function updateOrderStatusBar(order) {")


# ---------------------------------------------------------------------------
# 1. 5단계 배열 · 라벨 — /admin · /chat 모두
# ---------------------------------------------------------------------------

def test_admin_and_chat_define_same_five_step_delivery_flow(client):
    admin, _ = _admin_steps(client)
    chat, _ = _chat_steps(client)
    for html in (admin, chat):
        assert f"const STEP_FLOW = {DELIVERY_FLOW_5};" in html
        # 배달 도착 라벨
        assert 'arrived: "배달 도착"' in html
        # 순서: 배달 출발 바로 다음이 배달 도착
        flow = ["pending", "preparing", "delivering", "arrived", "completed"]
        assert flow.index("arrived") == flow.index("delivering") + 1
        assert flow.index("completed") == flow.index("arrived") + 1


def test_stepper_labels_come_from_status_labels_with_arrived(client):
    admin, _ = _admin_steps(client)
    chat, _ = _chat_steps(client)
    # /admin: orderStatusLabel(order, code) → STATUS_LABELS[code]
    assert "function orderStatusLabel(order, code) {" in admin
    assert "return STATUS_LABELS[code] || code;" in admin
    # /chat: orderStatusLabel(code, order) → STATUS_LABELS[status]
    assert "function orderStatusLabel(status, order) {" in chat
    assert "return STATUS_LABELS[status] || status;" in chat
    # 각 단계 라벨은 slabel 로 그린다
    assert 'txt.appendChild(el("div", "slabel", orderStatusLabel(order, code)));' in admin
    assert 'txt.appendChild(el("div", "slabel", orderStatusLabel(code, order)));' in chat


# ---------------------------------------------------------------------------
# 2. 상태 강조 — driver_arrived_at 없음 / 있음 / completed
# ---------------------------------------------------------------------------

def test_delivering_without_arrival_keeps_delivering_as_current_step(client):
    admin, a_steps = _admin_steps(client)
    chat, c_steps = _chat_steps(client)
    for steps in (a_steps, c_steps):
        # 기본 현재 위치 = status 의 인덱스 (delivering → 2) → 1~3단계 done, 4·5단계 pending
        assert "let currentIndex = stepFlow.indexOf(status);" in steps
        # 도착 기록이 있을 때만 currentIndex 를 arrived 로 옮긴다
        assert 'if (!isPickup && status === "delivering" && arrivedRaw) currentIndex = stepFlow.indexOf("arrived");' in steps
        # done/current 강조 규칙
        assert 'const step = el("div", "step" + (idx <= currentIndex ? " done" : "") + (idx === currentIndex ? " current" : ""));' in steps
        assert 'step.appendChild(el("div", "sdot", idx <= currentIndex ? "✓" : ""));' in steps


def test_delivering_with_driver_arrived_at_marks_arrived_done_and_current(client):
    admin, a_steps = _admin_steps(client)
    chat, c_steps = _chat_steps(client)
    for steps, html in ((a_steps, admin), (c_steps, chat)):
        # 도착 시각 = driver_arrived_at 우선
        assert "driver_arrived_at" in steps
        assert "|| arrivedEventAt;" in steps
        # 도착 단계 시각은 arrivedRaw 를 쓴다
        assert 'const rawTime = code === "arrived" ? arrivedRaw : times[code];' in steps
        assert 'if (rawTime) txt.appendChild(el("div", "stime",' in steps
        # arrived 이벤트(기사 도착)는 history 의 label 로도 찾는다 (status 는 delivering 그대로)
        assert 'indexOf("배달기사 도착") >= 0' in steps
        assert "arrivedEventAt = h.at;" in steps
        # 상태 진행 막대 CSS — done 이면 초록 점·연결선, current 면 테두리 강조
        assert ".step.done .sdot" in html
        assert ".step.current .sdot" in html


def test_completed_marks_all_five_steps_done_and_missing_arrival_time_is_safe(client):
    admin, a_steps = _admin_steps(client)
    chat, c_steps = _chat_steps(client)
    for steps in (a_steps, c_steps):
        # completed → currentIndex = 4 → idx <= 4 모두 done
        assert "stepFlow.forEach((code, idx) => {" in steps
        # driver_arrived_at 이 없는 오래된 완료 주문: arrivedRaw = "" → 시각 줄을 아예 그리지 않는다 (빈/오류 텍스트 없음)
        assert 'if (rawTime) txt.appendChild(el("div", "stime",' in steps
        assert "arrivedRaw." not in steps
        # 시각 문자열을 그대로 찍지 않고 공통 포맷터로 안전 변환 (빈 값도 빈 문자열)
        assert ("shortTime(rawTime)" in steps) or ("orderStepTimeText(rawTime)" in steps)


# ---------------------------------------------------------------------------
# 3. 포장·방문예약(pickup) 4단계 스텝은 그대로
# ---------------------------------------------------------------------------

def test_pickup_stepper_remains_four_steps_untouched(client):
    admin, a_steps = _admin_steps(client)
    chat, c_steps = _chat_steps(client)
    for html, steps in ((admin, a_steps), (chat, c_steps)):
        assert f"const PICKUP_STEP_FLOW = {PICKUP_FLOW_4};" in html
        assert "const stepFlow = isPickup ? PICKUP_STEP_FLOW : STEP_FLOW;" in steps
        assert "ready_for_pickup" in html
    # pickup 에서는 arrived 로 currentIndex 를 옮기지 않는다 (!isPickup 가드)
    assert 'if (!isPickup && status === "delivering" && arrivedRaw)' in a_steps
    assert 'if (!isPickup && status === "delivering" && arrivedRaw)' in c_steps
    # pickup 완료 라벨은 수령 완료 유지
    assert 'if (code === "completed" && order && order.order_type === "pickup") return "수령 완료";' in admin
    assert 'if (status === "completed" && order && order.order_type === "pickup") return PICKUP_COMPLETED_LABEL;' in chat


# ---------------------------------------------------------------------------
# 4. 상단 상태 탭·카운트 유지 (배달 출발 탭이 도착 후 완료 전 주문도 담당)
# ---------------------------------------------------------------------------

def test_admin_tabs_and_counts_still_group_arrived_under_delivering(client):
    html = _html(client, "/admin")
    # 상태(status)는 delivering 그대로 — arrived 는 별도 status 가 아니라 타임라인 단계다
    assert 'const ACTIVE_ORDER_STATUSES = ["pending", "preparing", "delivering", "ready_for_pickup"];' in html
    assert 'data-filter="delivering"' in html
    assert 'data-filter="arrived"' not in html
    assert 'id="cnt-delivering"' in html and 'id="cnt-arrived"' not in html
    # 상단 상태 pill 라벨도 delivering 은 '배달 출발' 유지
    assert 'pending: "접수 대기", preparing: "준비 중", delivering: "배달 출발", arrived: "배달 도착",' in html
    # 탭 카운트 계산 키(6개 상태)는 그대로
    assert "const c = { pending: 0, preparing: 0, delivering: 0, ready_for_pickup: 0, completed: 0, cancelled: 0 };" in html


# ---------------------------------------------------------------------------
# 5. 모바일 반응형 — 360~412px 에서 5단계 라벨·시각이 넘치지 않게
# ---------------------------------------------------------------------------

def test_mobile_css_compacts_five_steps_without_overflow(client):
    admin, _ = _admin_steps(client)
    chat, _ = _chat_steps(client)
    # 시각은 MM-DD HH:MM (10~11자) 로 줄여 표시 — 4단계 때의 YYYY-MM-DD HH:MM(16자)은 5단계에서 넘친다
    assert 'const shortTime = (iso) => String(iso || "").replace("T", " ").slice(5, 16);' in admin
    chat_helper = _block(chat, "function orderStepTimeText(raw) {", "const PICKUP_COMPLETED_LABEL")
    assert '.replace("T", " ").slice(5, 16)' in chat_helper
    # 라벨·시각 한 줄 고정 + 축소 폰트 + 좁은 화면 미디어쿼리
    for html, prefix in ((admin, ".order-steps .step"), (chat, ".inline-tracker-card .step")):
        assert f"{prefix} .slabel {{" in html
        assert f"{prefix} .stime {{" in html
        assert "white-space: nowrap;" in html
        assert "@media (max-width: 430px) {" in html
        assert "font-size: 9px; letter-spacing: -.3px;" in html
        assert "font-size: 10px; letter-spacing: -.3px;" in html
        assert "gap: 2px;" in html
    # 각 단계는 flex:1 균등 분배 + min-width:0 이라 5단계가 카드 폭을 넘지 않는다
    assert ".order-steps .step { flex: 1 1 0; min-width: 0;" in admin
    assert ".inline-tracker-card .step {" in chat and "flex: 1 1 0; min-width: 0;" in chat


# ---------------------------------------------------------------------------
# 6. 인라인 JS 문법 검사 (esprima)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["admin.html", "chat.html", "driver.html"])
def test_inline_js_parses_with_esprima_stepper(name):
    esprima = pytest.importorskip("esprima")
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", name)
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
