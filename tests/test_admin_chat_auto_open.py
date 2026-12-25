# -*- coding: utf-8 -*-
"""🔔 사장님 주문판 — 새 손님 문의(needs_staff) 실시간 채팅 자동 오픈 · 대기 배지·배너 ·
한 손님 = 한 대화창(중복 카드 방지 · AI 자동 안내 세션 제외).

사용자 요청(2026-12-23):
- \"주문접수처럼 실시간 채팅창도 자동으로 띄워줘\"
- \"문의접수때마다 이렇게 채팅창 많이띄우지말고 한손님이 질문한거는 창 한개로 만들어줘\"
"""

from __future__ import annotations

import re

import pytest

import server


def login(client, password="woori7537"):
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    return client


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i + len(start))
    return html[i:j]


# ---------------------------------------------------------------------------
# /admin HTML — [💬 손님 실시간 채팅] 탭 완전 제거 · 주문 카드 종 알람 배지는 유지
# ---------------------------------------------------------------------------

def test_admin_chat_tab_removed_and_order_card_bell_alarm_kept(client):
    """2026-12-24 연욱님 결정 — /admin 화면에서 [💬 손님 실시간 채팅] 탭·패널·대기 배너를 완전히 없앤다.
    손님 문의 알림은 주문 카드 [👁 손님 화면 보기] 버튼의 🔔 종 알람 배지(chat_needs_staff·chat_unread_count)가 맡는다."""
    html = client.get("/admin").text

    # 상단 버튼 · 탭 · 패널 · 대기 배너 모두 제거
    for gone in (
        'id="chatsBtn"', 'id="chatsBtnBadge"', 'id="chatsTab"', 'id="chatsBadge"',
        'id="chatsView"', 'id="chatsUpdated"', 'id="pendingChatsBanner"', 'id="pendingChatsBannerText"',
        'id="chatAlertBanner"', 'id="chatAlertBannerSub"',
        'id="chatSessionList"', 'id="chatConvHead"', 'id="chatConvMessages"',
        'id="chatReplyForm"', 'id="chatReplyInput"', 'id="chatReplySend"',
        'id="chatTakeoverBtn"', 'id="chatCloseBtn"', 'id="chatShowAiBtn"', 'id="chatShowClosedBtn"',
    ):
        assert gone not in html, gone
    assert "손님 실시간 채팅" not in html
    assert "답변 대기 중인 손님 문의" not in html
    assert "chat-alert-banner" not in html and "pending-chats-banner" not in html

    # 채팅 패널 전용 JS · 3초 채팅 폴링 · 문의 알림음 제거 (서버 /api/admin/chats* API 는 유지)
    for gone_fn in (
        "function loadChats(", "function renderChatSessions(", "function renderChatDetail(",
        "function selectChat(", "function loadChatDetail(", "function sendChatReply(",
        "function closeSelectedChat(", "function toggleTakeover(", "function toggleClosedChatsView(",
        "function renderChatCounts(", "function renderPendingChatBanner(",
        "function chatTick(", "function playChatChime(", "function scheduleChatChime(",
        "function hideChatAlertBanner(", "function showChatAlertBanner(",
        "function visibleChatSessions(", "function isChatOpenFor(",
        "state.chatTimer", "chatTick()",
    ):
        assert gone_fn not in html, gone_fn
    # 2026-12-25 — [💬 주문 전 문의] 탭이 추가돼 주문 전 문의 전용 호출(목록·상세·읽음·답장)이 생겼고,
    # [💬 손님 실시간 채팅] 탭은 여전히 없다. 주문 카드 종 알람 해제용 read 호출도 그대로 남는다.
    chat_api_lines = [ln.strip() for ln in html.splitlines() if "/api/admin/chats" in ln]
    assert any(
        ln.startswith('fetch("/api/admin/chats/"') and ln.endswith('"/read", {')
        for ln in chat_api_lines
    )
    for ln in chat_api_lines:
        assert (
            ln.startswith('fetch("/api/admin/chats/"')
            or 'api("/api/admin/chats?pre_order_only=1' in ln
            or 'api("/api/admin/chats/"' in ln
        ), ln

    # /admin 은 주문판으로 바로 뜬다 — AI 답변 설정·배달 구역 화면 전환은 그대로
    assert 'setView("orders");' in html
    assert '$("ordersView").classList.toggle("hidden", state.view !== "orders");' in html
    assert '$("settingsView").classList.toggle("hidden", state.view !== "settings");' in html
    assert '$("zonesView").classList.toggle("hidden", state.view !== "zones");' in html
    assert 'id="settingsBtn"' in html and 'id="zonesBtn"' in html
    assert 'id="tabs"' in html and 'id="ordersGrid"' in html
    assert "전체<span id=\"allBadge\" class=\"tab-badge hidden\"></span>" in html

    # 🔔 주문 카드 [👁 손님 화면 보기] 종 알람 배지는 100% 그대로 — 직원 연결 요청·읽지 않은 손님 메시지
    card = html[html.index("function buildOrderCard(order)"):html.index("function buildOrderSteps(order)")]
    assert "const chatUnread = Number(order.chat_unread_count || 0);" in card
    assert "const chatNeedsStaff = !!order.chat_needs_staff;" in card
    assert "if (chatUnread > 0 || chatNeedsStaff) {" in card
    assert 'mirrorLink.classList.add("chat-alarm");' in card
    assert 'const bell = el("span", "mirror-bell", "🔔" + (chatUnread > 0 ? " " + chatUnread : ""));' in card
    assert "mirrorLink.appendChild(bell);" in card
    assert ".act.mirror-act.chat-alarm" in html and ".mirror-bell" in html
    assert "@keyframes mirror-bell-pulse" in html and "@keyframes mirror-bell-ring" in html
    assert ".act.mirror-act.chat-alarm, .mirror-bell { animation: none; }" in html


def test_admin_existing_features_preserved(client):
    html = client.get("/admin").text
    # 5초 주문 폴링 그대로 (채팅 전용 3초 폴링은 제거)
    assert "state.timer = setInterval(() => loadOrders(false), 5000);" in html
    assert "setInterval(() => chatTick(), 3000)" not in html
    # 주문 상태 버튼 · AI 답변 설정 · 배달 구역 · 로그아웃 · 주문 카드 도착 확인 배지 그대로
    assert "async function updateStatus(order, newStatus, label, btn, etaMinutes)" in html
    assert "/api/admin/ai-settings" in html
    assert 'id="zonesBtn"' in html and "/api/admin/delivery-zones" in html
    assert 'id="logoutBtn"' in html and "/api/admin/logout" in html
    assert "function arrivalLocationBadgeInfo(src)" in html
    assert "function arrivalAckBadgeNode(arrival)" in html
    assert "function api(url, options)" in html and "function toast(message)" in html and "function el(tag, cls, text)" in html
    assert "function fmtVnd(n)" not in html and 'const fmtVnd = (n) =>' in html


# ---------------------------------------------------------------------------
# /api/admin/chats — 고유 display_label · 동일 session_id 1개 카드 · counts
# ---------------------------------------------------------------------------


def test_api_admin_chats_assigns_unique_display_labels_for_verify_sessions(client):
    login(client)
    store = server.chat_session_store
    verify_ids = ["verify_nc_aaa1", "verify_nc_aaa2", "verify_nc_aaa3"]
    for sid in verify_ids:
        store.append_message(sid, "user", "콧물", mark_needs_staff=False)
        store.append_message(sid, "assistant", "전체메뉴에 카테고리 코감기약/알러지비염/알러지약/코세척제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다.")
    real = "45479e2d-1111-2222-3333-444455556666"
    store.append_message(real, "user", "직원 연결해 주세요", mark_needs_staff=True)

    data = client.get("/api/admin/chats").json()
    assert data["ok"] is True
    sessions = data["sessions"]
    ids = [s["session_id"] for s in sessions]
    # 같은 session_id 는 항상 1개 카드
    assert len(ids) == len(set(ids)) == 4
    labels = [s["display_label"] for s in sessions]
    # 앞 8글자가 똑같아도(verify_n) 서로 겹치지 않는 고유 라벨
    assert len(labels) == len(set(labels))
    for s in sessions:
        assert s["display_label"].startswith("손님 ")
    by_id = {s["session_id"]: s for s in sessions}
    assert by_id["verify_nc_aaa1"]["display_label"] == "손님 veri…aaa1"
    assert by_id["verify_nc_aaa2"]["display_label"] == "손님 veri…aaa2"
    assert by_id["verify_nc_aaa3"]["display_label"] == "손님 veri…aaa3"
    assert by_id[real]["display_label"] == "손님 4547…6666"
    # needs_staff(직원 답변 대기)가 최상단
    assert sessions[0]["session_id"] == real and sessions[0]["needs_staff"] is True


def test_api_admin_chats_auto_guide_sessions_do_not_count_as_needs_staff(client, ai_off_default, stub_dk):
    """/chat 자동 안내(약 조회)만 나간 세션은 needs_staff=False — 배지·자동 오픈 대상이 아니다."""
    login(client)
    auto = _post_chat(client, "콧물, 기침, 목아픔", "verify_nc_auto1")
    assert auto["code"] == "medicine_lookup_found" and auto["needs_staff"] is False

    data = client.get("/api/admin/chats").json()
    sessions = data["sessions"]
    only = [s for s in sessions if s["session_id"] == "verify_nc_auto1"]
    assert len(only) == 1
    assert only[0]["needs_staff"] is False and only[0]["staff_takeover"] is False
    # 기존 counts 의미(attention/unread)는 그대로 두되 — 관리자 배지는 needs_staff 를 쓴다
    assert data["counts"]["needs_staff"] == 0
    assert data["counts"]["unread"] >= 1 and data["counts"]["attention"] >= 1

    # 실제 직원 답변 대기 문의(needs_staff=True)가 들어오면 그 1건만 needs_staff 로 센다
    waiting = _post_chat(client, "안녕하세요, 직접 여쭤볼게요", "verify_nc_wait1")
    assert waiting["needs_staff"] is True
    data2 = client.get("/api/admin/chats").json()
    assert data2["counts"]["needs_staff"] == 1
    waiting_ids = [s["session_id"] for s in data2["sessions"] if s["needs_staff"]]
    assert waiting_ids == ["verify_nc_wait1"]
    assert data2["sessions"][0]["session_id"] == "verify_nc_wait1"


def _post_chat(client, text: str, sid: str) -> dict:
    resp = client.post("/api/chat", json={"session_id": sid, "messages": [{"role": "user", "content": text}]})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 한 손님 = 한 대화창 — /chat 같은 브라우저·기기면 같은 session_id 유지
# ---------------------------------------------------------------------------


def test_chat_session_id_persists_per_device_with_cookie_fallback(client):
    html = client.get("/chat").text
    # 기존 localStorage 유지 + 쿠키에도 같은 id 를 저장(인앱 브라우저·localStorage 삭제 대비)
    assert 'const SESSION_COOKIE = "woori_chat_sid";' in html
    assert "function readSessionCookie()" in html and "function writeSessionCookie(value)" in html
    assert 'document.cookie = SESSION_COOKIE + "=" + encodeURIComponent(value) + "; max-age=31536000; path=/; SameSite=Lax";' in html
    fn = _block(html, "function getOrCreateSessionId() {", "function updateStaffTakeover(flag) {")
    # localStorage → 쿠키 → 새 UUID 순서. 기존 id 가 있으면 그대로 재사용하고 쿠키에도 반영
    assert "if (isSessionIdFormat(saved)) { writeSessionCookie(saved); return saved; }" in fn
    assert "const fromCookie = readSessionCookie();" in fn
    assert "try { localStorage.setItem(SESSION_KEY, fromCookie); } catch (e) { /* ignore */ }" in fn
    assert "writeSessionCookie(fresh);" in fn
    # [다음에 주문할게요]/문의 종료 후에도 session_id 를 지우거나 새로 만들지 않는다
    assert "localStorage.removeItem(SESSION_KEY)" not in html
    assert "sessionStorage.removeItem(SESSION_KEY)" not in html
    leave = _block(html, "async function leaveChat() {", "function handlePolledMessage(msg) {")
    assert "getOrCreateSessionId" not in leave
    assert "localStorage" not in leave


def test_same_session_reopens_after_leave_and_stays_one_card(client, ai_off_default, stub_dk):
    """같은 손님이 [다음에 주문할게요]/종료 후 다시 질문해도 같은 대화방(session_id)으로 이어진다."""
    login(client)
    sid = "same-customer-0001"
    first = _post_chat(client, "콧물", sid)
    assert first["code"] == "medicine_lookup_found"
    # 손님이 나가기 → 문의 종료
    left = client.post(f"/api/chat/session/{sid}/leave", json={})
    assert left.status_code == 200 and left.json()["ok"] is True
    assert server.chat_session_store.get_session(sid)["closed"] is True

    # 같은 기기에서 다시 질문 → 새 세션이 아니라 같은 session_id 가 다시 열린다
    second = _post_chat(client, "기침, 가래, 목아픔", sid)
    assert second["code"] == "medicine_lookup_found"
    session = server.chat_session_store.get_session(sid)
    assert session["closed"] is False

    data = client.get("/api/admin/chats").json()
    matched = [s for s in data["sessions"] if s["session_id"] == sid]
    assert len(matched) == 1
    assert data["counts"]["total"] == 1


# ---------------------------------------------------------------------------
# JS 문법 검사 (esprima 있으면) — /admin · /chat 인라인 스크립트
# ---------------------------------------------------------------------------


def _inline_scripts(html: str) -> list[str]:
    return [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]


@pytest.mark.parametrize("path", ["/admin", "/chat"])
def test_inline_js_parses_without_syntax_errors(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = _inline_scripts(html)
    assert scripts, path
    for src in scripts:
        if not src.strip():
            continue
        esprima.parseScript(src)
