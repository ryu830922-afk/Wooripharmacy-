# -*- coding: utf-8 -*-
"""/admin 주문 카드 — 손님 /chat 인라인 카드와 동일한 5단계 진행 타임라인 + 🔒 사장님 전용 4버튼 상태 바.

- 5단계 타임라인: 접수 대기 → 준비 중 → 배달 출발 → 배달 도착 → 배달 완료 (각 단계 시각 표시)
- 4개 상태 버튼: 준비 중 · 배달 출발(deliverEtaModal) · 배달 도착(mark-arrived) · 배달 완료
- /chat 🔒 사장님 전용 4버튼과 완전히 동일한 활성/비활성·현재 단계 강조 규칙
- 기존 /admin 전용 기능(기사 오토바이 번호 클릭·기사 위치링크·그랩 추적 링크·도착 알림·손님 채팅·
  직원 공유(Zalo)·주문 취소·주문 차단·금액 수정·이전 주문내역)은 그대로 유지
"""

from __future__ import annotations


def _admin_html(client):
    return client.get("/admin").text


def test_admin_html_has_five_step_timeline_with_times(client):
    html = _admin_html(client)
    assert 'const STEP_FLOW = ["pending", "preparing", "delivering", "arrived", "completed"];' in html
    assert 'const PICKUP_STEP_FLOW = ["pending", "preparing", "ready_for_pickup", "completed"];' in html
    assert 'arrived: "배달 도착"' in html
    assert "function buildOrderSteps(order)" in html
    # 카드(buildOrderCard)에 타임라인이 붙는다
    assert "card.appendChild(buildOrderSteps(order));" in html
    steps = html[html.index("function buildOrderSteps(order)"):html.index("function buildAdminStatusBar(order)")]
    # 5단계: 현재 단계까지 done·current 강조, 지난 단계는 ✓
    assert 'const step = el("div", "step" + (idx <= currentIndex ? " done" : "") + (idx === currentIndex ? " current" : ""));' in steps
    assert 'step.appendChild(el("div", "sdot", idx <= currentIndex ? "✓" : ""));' in steps
    assert "txt.appendChild(el(\"div\", \"slabel\", orderStatusLabel(order, code)));" in steps
    # 각 단계 시각 표시 — 단계 시각은 'MM-DD HH:MM' 으로 줄여 5단계가 모바일에서도 한 줄에 들어가게
    assert 'const rawTime = code === "arrived" ? arrivedRaw : times[code];' in steps
    assert 'if (rawTime) txt.appendChild(el("div", "stime", shortTime(rawTime)));' in steps
    # 🛵 배달 도착 시각 — driver_arrived_at 우선, 없으면 history 의 '배달기사 도착' 이벤트 시각
    assert 'const arrivedRaw = String((order && order.driver_arrived_at) || "").trim() || arrivedEventAt;' in steps
    assert 'if (!arrivedEventAt && String(h.label || "").indexOf("배달기사 도착") >= 0) arrivedEventAt = h.at;' in steps
    # 🛵 배달 출발 상태에서 도착 기록이 있으면 '배달 도착' 단계를 현재 단계로 강조
    assert 'let currentIndex = stepFlow.indexOf(status);' in steps
    assert 'if (!isPickup && status === "delivering" && arrivedRaw) currentIndex = stepFlow.indexOf("arrived");' in steps
    # 취소된 주문은 /chat 과 같이 취소 단계 하나만 (사유·시각 포함)
    assert 'const step = el("div", "step cancelled");' in steps
    assert 'txt.appendChild(el("div", "slabel", "취소" + (cancelReason ? " · " + cancelReason : "")));' in steps
    # 타임라인 CSS (가로 5단계 · 점·선·현재 단계 강조 + 좁은 화면 반응형)
    assert ".order-steps { display: flex; flex-direction: row; justify-content: space-between;" in html
    assert ".order-steps .step.done .sdot { background: var(--teal); border-color: var(--teal); }" in html
    assert ".order-steps .step.current .sdot { box-shadow: 0 0 0 4px rgba(15,118,110,.18); }" in html
    assert ".order-steps .step .stime { font-size: 10px; line-height: 1.2; color: var(--muted); white-space: nowrap;" in html
    assert "@media (max-width: 430px) {" in html
    assert ".order-steps .step .slabel { font-size: 10px; letter-spacing: -.3px; }" in html
    assert ".order-steps .step .stime { font-size: 9px; letter-spacing: -.3px; }" in html


def test_admin_html_has_admin_status_bar_with_four_buttons_like_chat(client):
    html = _admin_html(client)
    assert "function buildAdminStatusBar(order)" in html
    assert "card.appendChild(buildAdminStatusBar(order));" in html
    bar = html[html.index("function buildAdminStatusBar(order)"):html.index("async function markOrderArrived(order, btn)")]
    assert '"🔒 사장님 전용"' in bar
    assert 'el("div", "tr-admin-row")' in bar
    # 4개 상태 버튼 — 라벨·동작 순서 그대로
    for action, label in [
        ("preparing", "준비 중"),
        ("delivering", "배달 출발"),
        ("mark-arrived", "배달 도착"),
        ("completed", "배달 완료"),
    ]:
        assert f'"{action}"' in bar and f'"{label}"' in bar
    # /chat 🔒 사장님 전용 4버튼과 완전히 동일한 활성/비활성·현재 단계 강조 규칙
    assert 'addBtn("preparing", "준비 중", status === "pending", status === "preparing" ? "current" : "");' in bar
    assert 'addBtn("delivering", "배달 출발", status === "preparing" && !isPickup, status === "delivering" ? "current" : "");' in bar
    assert 'addBtn("mark-arrived", "배달 도착", status === "delivering" && !isPickup && !arrived, arrived && !isPickup && status !== "cancelled" ? "arrived" : "");' in bar
    assert 'addBtn("completed", "배달 완료", status === "delivering" || status === "ready_for_pickup", status === "completed" ? "current" : "");' in bar
    # 상태 클래스 current / arrived + 안내 문구 (파란 도착 표시 · 🛵 배달 도착 기록됨)
    assert 'if (stateName === "current") btn.classList.add("current");' in bar
    assert 'if (stateName === "arrived") btn.classList.add("arrived");' in bar
    assert 'if (status === "completed" || status === "cancelled") hintText = "완료·취소된 주문은 상태를 바꿀 수 없어요.";' in bar
    assert 'else if (arrived) hintText = "🛵 배달 도착 기록됨 · " + arrivalLocationBadgeInfo(order).text;' in bar
    assert ".tr-admin-btn.current { border-color: #0f766e; background: var(--teal-soft); color: var(--teal-dark); }" in html
    assert ".tr-admin-btn.arrived { border-color: #2563eb; background: #eff6ff; color: #1e40af; }" in html
    # 버튼 동작 — 준비 중·배달 완료는 /status, 배달 출발은 ETA·오토바이 번호 모달, 배달 도착은 mark-arrived
    assert 'if (action === "preparing") updateStatus(order, "preparing", ADMIN_STATUS_LABELS.preparing, btn);' in bar
    assert 'else if (action === "ready_for_pickup") updateStatus(order, "ready_for_pickup", ADMIN_PICKUP_STATUS_LABELS.ready_for_pickup, btn);' in bar
    assert 'else if (action === "delivering") openDeliverEtaModal(order);' in bar
    assert 'else if (action === "completed") updateStatus(order, "completed", isPickup ? ADMIN_PICKUP_STATUS_LABELS.completed : ADMIN_STATUS_LABELS.completed, btn);' in bar
    assert 'else if (action === "mark-arrived") markOrderArrived(order, btn);' in bar
    assert 'const ADMIN_STATUS_LABELS = { preparing: "준비 중", delivering: "배달 출발", completed: "배달 완료", "mark-arrived": "배달 도착" };' in html
    assert 'const ADMIN_PICKUP_STATUS_LABELS = { preparing: "준비 중", ready_for_pickup: "포장 완료", completed: "수령 완료" };' in html


def test_admin_pickup_owner_box_has_only_three_pickup_status_buttons(client):
    """/admin 🛍️ 포장·방문예약 카드 — 🔒 사장님 전용 박스에 [준비 중]·[포장 완료]·[수령 완료] 3버튼만."""
    html = _admin_html(client)
    bar = html[html.index("function buildAdminStatusBar(order)"):html.index("async function markOrderArrived(order, btn)")]
    pickup_branch = bar[bar.index("if (isPickup) {"):bar.index("// /chat 🔒 사장님 전용 4버튼과 완전히 동일한")]
    assert 'addBtn("preparing", "준비 중", status === "pending", status === "preparing" ? "current" : "");' in pickup_branch
    assert 'addBtn("ready_for_pickup", "포장 완료", status === "preparing", status === "ready_for_pickup" ? "current" : "");' in pickup_branch
    assert 'addBtn("completed", "수령 완료", status === "ready_for_pickup", status === "completed" ? "current" : "");' in pickup_branch
    # 포장·방문예약 박스에는 배달 버튼이 없고, 예전 안내 문구도 지웠다
    assert '"배달 출발"' not in pickup_branch
    assert '"배달 도착"' not in pickup_branch
    assert '"배달 완료"' not in pickup_branch
    assert "포장 완료는 아래" not in html
    # 박스는 isPickup 분기에서 row 를 붙이고 바로 반환한다 (배달 4버튼 경로와 분리)
    assert "box.appendChild(row);" in pickup_branch
    assert "return box;" in pickup_branch
    # 완료·취소 안내 문구는 포장·방문예약에서도 그대로
    assert 'box.appendChild(el("div", "tr-admin-hint", "완료·취소된 주문은 상태를 바꿀 수 없어요."));' in pickup_branch


def test_admin_pickup_actions_have_no_duplicate_status_buttons(client):
    """/admin 🛍️ 포장·방문예약 액션 줄 — 상태 버튼 없이 주문 취소만 남기고, 액션 줄에 중복 [포장 완료]·[수령 완료] 없음."""
    html = _admin_html(client)
    pickup_actions = html[html.index("const PICKUP_ACTIONS = {"):html.index("// 🚫 주문 취소 사유")]
    assert '{ status: "ready_for_pickup", label: "📦 포장 완료", cls: "blue" }' not in pickup_actions
    assert '{ status: "completed", label: "✅ 수령 완료", cls: "green" }' not in pickup_actions
    assert pickup_actions.count('status: "cancelled"') == 3
    # 액션 줄 필터 — completed·ready_for_pickup 상태 버튼은 액션 줄로 올라오지 않는다
    filter_src = html[html.index("const actionList = actionsFor(order).filter"):html.index("card.appendChild(actions);")]
    assert 'if (act.status === "cancelled") return true;' in filter_src
    assert 'if (act.status === "preparing" || act.status === "delivering" || act.status === "completed") return false;' in filter_src


def test_admin_mark_arrived_button_calls_mark_arrived_api(client):
    html = _admin_html(client)
    fn = html[html.index("async function markOrderArrived(order, btn)"):html.index("async function updateStatus(order, newStatus, label, btn, etaMinutes)")]
    assert 'api("/api/admin/orders/" + encodeURIComponent(order.order_id) + "/mark-arrived", {' in fn
    assert 'method: "POST"' in fn
    assert 'body: JSON.stringify({})' in fn
    assert 'toast(res.data.changed ? "🛵 배달 도착으로 기록했어요" : "이미 배달 도착으로 기록되어 있어요");' in fn
    assert "state.orders[idx] = updated;" in fn
    assert "renderOrders();" in fn
    assert "res.status === 401" in fn


def test_admin_old_status_buttons_removed_from_actions_but_pickup_and_cancel_kept(client):
    html = _admin_html(client)
    assert 'if (act.status === "preparing" || act.status === "delivering" || act.status === "completed") return false;' in html
    assert "if (act.status === \"cancelled\") return true;" in html
    assert 'return true; // 그 외 전용 버튼' in html
    # 4단계 바가 없는 '완료' 상태에서만 done-label 표시 (진행 중 주문에 완료 문구가 뜨지 않는다)
    assert 'if (status === "completed" || status === "cancelled") {' in html


def test_admin_html_keeps_all_admin_only_features(client):
    html = _admin_html(client)
    # 기존 /admin 전용 기능들은 그대로 유지된다
    assert "function buildDeliveringDriverPlateBox(order)" in html  # 기사 오토바이 번호 클릭
    assert "🛵 기사 위치링크 복사" in html                         # 기사 위치링크 복사
    assert "🔗 그랩 추적 링크" in html                              # 그랩 추적 링크
    assert "🔔 도착 알림" in html                                  # 도착 알림
    # 💬 손님 채팅 버튼은 제거 → 손님 화면 보기(미러)에서 바로 채팅 + 🔔 대기 문의 종 알람
    assert "💬 손님 채팅" not in html
    assert "👁 손님 화면 보기" in html and "/chat?admin_order=" in html
    assert "order.chat_unread_count" in html and "order.chat_needs_staff" in html
    assert "📤 직원 공유(Zalo)" in html                            # 직원 공유(Zalo)
    assert "function openCancelModal(order, presetReason)" in html  # 주문 취소
    assert "function openBlockModal(order)" in html                # 주문 차단
    assert "function openAmountEdit(order)" in html                # 금액 수정
    assert "function openPreviousOrders(order)" in html            # 이전 주문내역
    # 주문 취소 버튼은 4버튼 바와 별개로 계속 액션 줄에 남는다
    hits = html[html.index("const actionList = actionsFor(order).filter"):html.index("card.appendChild(actions);")]
    assert 'openCancelModal(order)' in hits
