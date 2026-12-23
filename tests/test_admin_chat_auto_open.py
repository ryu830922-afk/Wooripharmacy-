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
# /admin HTML — 새 문의 자동 오픈 · 알림음 · 상단 배너 · 전체 탭 대기 배너
# ---------------------------------------------------------------------------


def test_admin_has_new_inquiry_auto_open_banner_and_sound(client):
    html = client.get("/admin").text

    # 🔔 상단 알림 배너 (클릭하면 해당 대화방 바로 열기)
    assert 'id="chatAlertBanner"' in html
    assert 'class="chat-alert-banner hidden"' in html
    assert "💬 새 손님 문의가 접수되었습니다!" in html
    assert 'id="chatAlertBannerSub"' in html
    assert 'id="chatAlertBanner" class="chat-alert-banner hidden"' in html

    # 💬 전체 주문 탭 위쪽 얇은 안내 배너 — 0건이면 숨김
    assert 'id="pendingChatsBanner"' in html
    assert 'id="pendingChatsBannerText"' in html
    assert "💬 답변 대기 중인 손님 문의 0건 — 눌러서 바로 보기" in html
    assert html.index('id="pendingChatsBanner"') < html.index('class="stats"')
    pending_fn = _block(html, "function renderPendingChatBanner() {", "function renderChatCounts() {")
    assert 'const waiting = Number((state.chatCounts || {}).needs_staff || 0);' in pending_fn
    assert 'text.textContent = "💬 답변 대기 중인 손님 문의 " + waiting + "건 — 눌러서 바로 보기";' in pending_fn
    assert 'banner.classList.toggle("hidden", waiting <= 0);' in pending_fn
    # 대기 배너 클릭 → 채팅 탭 + 첫 대기 문의 열기
    pending_click = _block(html, 'const pendingChatsBannerEl = $("pendingChatsBanner");', 'const chatShowAiBtnEl')
    assert 'pendingChatsBannerEl.addEventListener("click"' in pending_click
    assert 'setView("chats");' in pending_click
    assert "if (pending) await selectChat(pending.session_id);" in pending_click
    assert "s.needs_staff && !s.closed" in pending_click

    # 알림음 — 기존 [🔊 알림음 켜짐] 상태를 존중하는 새 문의 전용 짧은 알림음
    assert "function scheduleChatChime(ctx)" in html and "function playChatChime()" in html
    chat_chime = _block(html, "function playChatChime() {", "function updateSoundButton() {")
    assert "if (!state.soundOn) return;" in chat_chime
    assert "scheduleChatChime(ctx);" in chat_chime
    assert "💬 새 손님 문의! 소리를 들으려면 화면을 한 번 눌러 주세요." in chat_chime
    # 주문 알림음(playChime)과 구분되는 함수 — 주문은 그대로 playChime
    assert "function playChime()" in html
    # 알림음 토글·테스트 버튼 유지
    assert 'id="soundBtn"' in html and 'id="testSoundBtn"' in html

    # 🔔 새 문의 자동 오픈 로직 — 알림음 → 상단 배너 → 채팅 탭 자동 열기 + 새 문의 선택
    load_chats = _block(html, "async function loadChats(manual) {", "async function selectChat(sessionId) {")
    assert "if (freshStaff.length) {" in load_chats
    fresh = load_chats[load_chats.index("if (freshStaff.length) {"):]
    assert "playChatChime();" in fresh
    assert "showChatAlertBanner(newest, freshStaff.length);" in fresh
    assert "await autoOpenNewStaffChat(newest.session_id);" in fresh
    assert fresh.index("playChatChime();") < fresh.index("showChatAlertBanner(newest, freshStaff.length);")
    assert fresh.index("showChatAlertBanner(newest, freshStaff.length);") < fresh.index("await autoOpenNewStaffChat(newest.session_id);")

    auto_open = _block(html, "async function autoOpenNewStaffChat(newestSessionId) {", "function renderPendingChatBanner() {")
    assert 'if (state.view !== "chats") setView("chats");' in auto_open
    assert "if (!busyWithOther) await selectChat(newestSessionId);" in auto_open

    # 상단 배너 클릭 → 해당 대화방 바로 열기
    alert_click = _block(html, 'const chatAlertBannerEl = $("chatAlertBanner");', 'const pendingChatsBannerEl')
    assert 'chatAlertBannerEl.addEventListener("click"' in alert_click
    assert "const sid = state.chatAlertSessionId;" in alert_click
    assert "hideChatAlertBanner();" in alert_click
    assert "if (sid) openChatTarget(sid);" in alert_click
    target = _block(html, "async function openChatTarget(sessionId) {", "async function autoOpenNewStaffChat")
    assert 'if (state.view !== "chats") setView("chats");' in target
    assert "await selectChat(sessionId);" in target

    # 알림 배너 자동 숨김(15초) — 중복 팝업 방지
    assert "const CHAT_ALERT_BANNER_MS = 15000;" in html
    assert "state.chatAlertTimer = setTimeout(() => hideChatAlertBanner(), CHAT_ALERT_BANNER_MS);" in html


def test_admin_new_inquiry_dedupe_baseline_and_first_load(client):
    html = client.get("/admin").text

    # 중복 알림 방지 키 = 세션 ID + 마지막 메시지 시각
    key_fn = _block(html, "function chatAlertKey(s) {", "function chatDisplayLabel(s) {")
    assert 'return String((s && s.session_id) || "") + "|" + String((s && s.last_message_at) || "");' in key_fn
    assert "seenChatAlertKeys: new Set()" in html

    load_chats = _block(html, "async function loadChats(manual) {", "async function selectChat(sessionId) {")
    # 첫 로드 기준선(baseline): 이미 쌓여 있던 대기 문의로는 창·소리가 튀어나오지 않는다
    assert "const firstLoad = state.chatFirstLoad;" in load_chats
    assert "if (!firstLoad && !viewing) {" in load_chats
    assert "if (s.needs_staff && !s.closed && !state.seenChatAlertKeys.has(key)) {" in load_chats
    assert "freshStaff.push({ session: s, key: key });" in load_chats
    # 처리한 키(첫 로드 포함)는 기록 → 다음 폴링에서 같은 문의로 다시 열리거나 소리가 반복되지 않는다
    assert "state.seenChatAlertKeys.add(key);" in load_chats
    assert load_chats.index("if (s.needs_staff && !s.closed && !state.seenChatAlertKeys.has(key)) {") < load_chats.index("state.seenChatAlertKeys.add(key);")
    assert "state.chatFirstLoad = false;" in load_chats
    # AI 자동 안내 세션(needs_staff=False)은 알림·자동 오픈 대상에서 제외
    assert "if (s.needs_staff && !s.closed && !state.seenChatAlertKeys.has(key))" in load_chats
    assert "else if (s.staff_takeover && unread > prevUnread)" in load_chats
    # 이미 그 대화를 보고 있을 때는 새 창/소리 반복 없이 메시지만 갱신
    assert 'return state.view === "chats" && !!sessionId && state.selectedChatId === sessionId;' in html
    # 로그아웃·재로그인 시 기준선·배너 초기화 (초기 state 는 seenChatAlertKeys: new Set(),)
    assert html.count("state.seenChatAlertKeys = new Set();") >= 2  # showLogin + showBoard
    assert "seenChatAlertKeys: new Set()," in html
    assert html.count("hideChatAlertBanner();") >= 3


def test_admin_badge_counts_only_needs_staff_and_ai_sessions_hidden_by_default(client):
    html = client.get("/admin").text

    # 🔴 배지 숫자 = needs_staff(직원 답변 대기) 만. AI 자동 안내(unread_by_staff)·attention 은 세지 않는다
    counts = _block(html, "function renderChatCounts() {", "function renderChatSessions() {")
    assert "const waiting = Number(c.needs_staff || 0);" in counts
    assert "node.textContent = waiting ? String(waiting) : \"\";" in counts
    assert "node.classList.toggle(\"hidden\", !waiting);" in counts
    assert "c.attention" not in counts
    assert "c.unread" not in counts
    assert "renderPendingChatBanner();" in counts

    # 🧹 한 손님(session_id)당 카드 1개 · needs_staff/staff_takeover 만 기본 목록, AI 응대만 한 세션은 토글로
    visible = _block(html, "function visibleChatSessions() {", "function hideChatAlertBanner() {")
    assert "const seen = new Set();" in visible
    assert "if (!sid || seen.has(sid)) return false;" in visible
    assert "seen.add(sid);" in visible
    assert "if (s.needs_staff || s.staff_takeover) return true;" in visible
    assert "return !!state.showAiChats;" in visible
    assert "showAiChats: false," in html
    assert 'id="chatShowAiBtn"' in html
    assert "AI 응대중인 손님 보기" in html and "AI 응대중인 손님 숨기기" in html
    sessions_fn = _block(html, "function renderChatSessions() {", "async function loadChats(manual) {")
    assert "const sessions = visibleChatSessions();" in sessions_fn
    assert 'top.appendChild(el("b", "cs-id", chatDisplayLabel(s)));' in sessions_fn

    # 카드 제목 — 서버 display_label 우선(verify_nc_* 처럼 앞 8글자가 같아도 구분)
    label_fn = _block(html, "function chatDisplayLabel(s) {", "function isChatOpenFor(sessionId) {")
    assert "if (s && s.display_label) return String(s.display_label);" in label_fn
    assert 'sid.length <= 8 ? "손님 " + sid : "손님 " + sid.slice(0, 4) + "…" + sid.slice(-4);' in label_fn


def test_admin_existing_features_preserved(client):
    html = client.get("/admin").text
    # 5초 주문 폴링 · 3초 채팅 폴링 그대로
    assert "state.timer = setInterval(() => loadOrders(false), 5000);" in html
    assert "state.chatTimer = setInterval(() => chatTick(), 3000);" in html
    assert "async function chatTick() {" in html
    # 주문 상태 버튼 · AI 답변 설정 · 배달 구역 · 로그아웃 · 직원 답변/종료 그대로
    assert "async function updateStatus(order, newStatus, label, btn, etaMinutes)" in html
    assert "/api/admin/ai-settings" in html
    assert 'id="zonesBtn"' in html and "/api/admin/delivery-zones" in html
    assert 'id="logoutBtn"' in html and "/api/admin/logout" in html
    assert "async function sendChatReply()" in html and "async function closeSelectedChat()" in html
    assert '"/api/admin/chats/" + encodeURIComponent(id) + "/reply"' in html
    assert "renderChatSessions();" in html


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
