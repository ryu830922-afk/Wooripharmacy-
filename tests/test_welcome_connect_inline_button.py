# -*- coding: utf-8 -*-
"""🖤 첫 인사말 안 '약국직원연결 버튼' → 검고 진한 인라인 버튼.

연욱님 요청(2026-12-29): "빨간줄부분 약국직원연결 바로 연결될수있게 검게진하게 버튼으로 만들어줘"

- /chat addWelcome() 이 렌더하는 첫 인사말 본문에서 '약국직원\\s*연결\\s*버튼' 만 검고 진한 인라인 버튼
  (.welcome-connect-inline)으로 바뀐다. '약국직원연결을 통해…' 처럼 조사가 붙은 문장은 일반 텍스트로 유지.
- innerHTML 문자열 주입 없이 esc → formatReply 렌더 → 자리표시자 텍스트 노드를 document.createElement("button")
  + document.createTextNode 로 조립 (XSS 방지).
- 클릭 시 기존 [약국직원연결] 버튼과 똑같이 sendMessage("약국직원연결", { action: "connect_staff" }) — AI 호출 없음.
- 미러 모드(MIRROR_MODE || mirror.active) · 주문 차단(customerBlocked) · 전송 중(sending) 보호.
"""

from __future__ import annotations

import re

import pytest

import ai_settings

# ---------------------------------------------------------------------------
# web/chat.html applyWelcomeConnectMarker / buildWelcomeConnectText 의 파이썬 포트
# ---------------------------------------------------------------------------

WELCOME_CONNECT_BTN_MARKER = "\ue000WELCOME_CONNECT_BTN\ue001"
PRIMARY_RE = re.compile(r"약국직원\s*연결\s*버튼")
FALLBACK_RE = re.compile(r"약국직원\s*연결")
PARTICLE_AFTER_RE = re.compile(r"^[을이은는를과와로도만의에부까처보라나께며란]")


def apply_welcome_connect_marker(raw: str) -> str:
    source = "" if raw is None else str(raw)
    primary = PRIMARY_RE.search(source)
    if primary:
        return (
            source[: primary.start()]
            + WELCOME_CONNECT_BTN_MARKER
            + source[primary.end():]
        )
    target = None
    for m in FALLBACK_RE.finditer(source):
        after = source[m.end(): m.end() + 1]
        if after and PARTICLE_AFTER_RE.match(after):
            continue
        target = m
    if target is None:
        return source
    return source[: target.start()] + WELCOME_CONNECT_BTN_MARKER + source[target.end():]


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# 2026-12-29 연욱님 스크린샷 속 /admin 첫 인사말 본문
SAVED_WELCOME_GREETING = (
    "안녕하세요! 우리약국(호치민)은 한국인이 운영하고 있는 약국입니다 💊\n"
    "주문창은 AI답변이 포함되어 있어 답변이 원활하지 않을 수 있습니다\n"
    "약국직원연결을 통해 문의 및 주문 하실 수 있습니다\n"
    "✌️주문방법✌️\n"
    "• 전체메뉴보기에서 필요한 약 주문\n"
    "• 필요한 약이 없거나 문의사항이 있을 시 약국직원연결 버튼 누르면 직원이 연결됩니다\n"
    "💥배달 완료 후 약 주문 내역이 모두 삭제됩니다 기존약이랑 동일 약 조제 원할 시 약 봉투 꼭!! 사진 찍어 두세요💥"
)


# ---------------------------------------------------------------------------
# ① 변환 규칙 — '약국직원연결 버튼'만 버튼, '약국직원연결을 통해…'는 그대로
# ---------------------------------------------------------------------------

def test_saved_screenshot_greeting_converts_only_the_button_phrase():
    out = apply_welcome_connect_marker(SAVED_WELCOME_GREETING)
    # ① '약국직원연결 버튼' 이 있던 자리만 자리표시자로 바뀐다
    assert out.count(WELCOME_CONNECT_BTN_MARKER) == 1
    assert "약국직원연결 버튼" not in out
    assert "약국직원연결을 통해 문의 및 주문 하실 수 있습니다" in out
    assert out == SAVED_WELCOME_GREETING.replace("약국직원연결 버튼", WELCOME_CONNECT_BTN_MARKER)
    # 버튼 뒤 문장이 자연스럽게 이어진다
    assert WELCOME_CONNECT_BTN_MARKER + " 누르면 직원이 연결됩니다" in out


def test_default_welcome_greeting_leaves_plain_text_when_no_button_phrase():
    # 기본 인사말(운영 기본값)에는 '약국직원연결 버튼' 패턴이 없고 '약국직원 상담'만 있다 → 변환 없음
    greeting = ai_settings.DEFAULT_WELCOME_GREETING
    assert apply_welcome_connect_marker(greeting) == greeting
    assert WELCOME_CONNECT_BTN_MARKER not in apply_welcome_connect_marker(greeting)


def test_phrase_spanning_line_break_or_spaces_is_converted():
    for phrase in ["약국직원\n연결 버튼", "약국직원 연결  버튼", "약국직원연결\n버튼"]:
        raw = f"문의사항이 있을 시 {phrase} 누르면 직원이 연결됩니다"
        out = apply_welcome_connect_marker(raw)
        assert out == f"문의사항이 있을 시 {WELCOME_CONNECT_BTN_MARKER} 누르면 직원이 연결됩니다"


def test_fallback_uses_last_eligible_phrase_and_ignores_josa_sentence():
    # '버튼' 패턴이 없는 수정 문구 — 첫 '약국직원연결을'(조사 '을') 은 건드리지 않고 마지막 1개만 버튼
    raw = (
        "약국직원연결을 통해 문의 하실 수 있습니다\n"
        "빠른 상담은 아래 약국직원 연결 누르면 바로 연결됩니다"
    )
    out = apply_welcome_connect_marker(raw)
    assert out.count(WELCOME_CONNECT_BTN_MARKER) == 1
    assert "약국직원연결을 통해" in out
    assert out == (
        "약국직원연결을 통해 문의 하실 수 있습니다\n"
        "빠른 상담은 아래 " + WELCOME_CONNECT_BTN_MARKER + " 누르면 바로 연결됩니다"
    )


def test_fallback_skips_when_every_match_is_followed_by_particle():
    raw = "약국직원연결을 통해 문의 및 주문 하실 수 있습니다"
    assert apply_welcome_connect_marker(raw) == raw


def test_fallback_single_occurrence_without_button_word_is_converted():
    raw = "문의사항이 있으시면 약국직원연결 누르면 직원이 연결됩니다"
    out = apply_welcome_connect_marker(raw)
    assert out == "문의사항이 있으시면 " + WELCOME_CONNECT_BTN_MARKER + " 누르면 직원이 연결됩니다"


def test_primary_phrase_wins_over_fallback_phrase():
    raw = "약국직원연결을 통해 문의\n• 필요 시 약국직원연결 버튼 누르면 연결"
    out = apply_welcome_connect_marker(raw)
    assert out.count(WELCOME_CONNECT_BTN_MARKER) == 1
    assert "약국직원연결을 통해 문의" in out
    assert out.endswith("• 필요 시 " + WELCOME_CONNECT_BTN_MARKER + " 누르면 연결")


# ---------------------------------------------------------------------------
# ② XSS — 마커 치환은 HTML 을 만들지 않고, 렌더는 esc() 로 이스케이프한 뒤 DOM 으로 버튼 조립
# ---------------------------------------------------------------------------

def test_xss_payload_in_greeting_stays_plain_text_and_is_escaped(client):
    html = client.get("/chat").text
    # formatReply 는 esc(line) 로 먼저 이스케이프하고, 그 결과(이미 이스케이프된 문자열)로 말풍선을 그린다
    fmt = _block(html, "function formatReply(text, opts) {", "  // 👋 채팅 목록을 스무스 스크롤 없이")
    assert "const escaped = esc(line)" in fmt
    assert "bubble.innerHTML = formatReply(text, { lookupEmphasis: role === \"assistant\" });" in html

    # 새 버튼 조립 함수들에는 innerHTML 대입이 없다 (document.createElement + createTextNode + replaceChild 만 사용)
    helpers = _block(html, "  // 👋 첫 인사말 본문의 '약국직원연결 버튼' 문구 → 검고 진한 인라인 버튼 자리표시자로 바꾼다.", "  function buildProductCard(p) {")
    assert ".innerHTML" not in helpers
    assert "document.createElement(\"button\")" in helpers
    assert "document.createTextNode" in helpers
    assert "document.createDocumentFragment()" in helpers
    assert "target.parentNode.replaceChild(frag, target);" in helpers

    # 마커 치환은 순수 문자열 슬라이스 — HTML 태그를 끼워 넣지 않는다 (페이로드가 있어도 그대로 텍스트로 남아 esc() 된다)
    raw = "안녕하세요 <img src=x onerror=alert(1)> 약국직원연결 버튼 누르면 연결"
    out = apply_welcome_connect_marker(raw)
    assert "<img src=x onerror=alert(1)>" in out
    assert out == "안녕하세요 <img src=x onerror=alert(1)> " + WELCOME_CONNECT_BTN_MARKER + " 누르면 연결"


# ---------------------------------------------------------------------------
# ③ 스타일 · DOM/동작 연결 — /chat 소스 검증
# ---------------------------------------------------------------------------

def test_chat_html_has_dark_inline_button_styles(client):
    html = client.get("/chat").text
    css = _block(html, "  .welcome-connect-inline {", "  /* 🏥 빠른질문 '병원 안내'")
    assert "display: inline-flex;" in css
    assert "align-items: center;" in css
    assert "vertical-align: middle;" in css
    assert "background: #111827;" in css
    assert "color: #fff;" in css
    assert "font-weight: 800;" in css
    assert "border-radius: 999px;" in css
    assert "white-space: nowrap;" in css
    assert "line-height: 1.3;" in css
    assert "cursor: pointer;" in css
    assert "padding: 2px 10px 3px;" in css
    assert ".welcome-connect-inline:active {" in css
    assert ".welcome-connect-inline:disabled {" in css
    assert ".welcome-connect-inline.is-clicked {" in css


def test_chat_html_welcome_renders_inline_button_via_dom(client):
    html = client.get("/chat").text

    # 상수 · 변환 규칙
    assert 'const WELCOME_CONNECT_BTN_MARKER = "\\uE000WELCOME_CONNECT_BTN\\uE001";' in html
    assert "const WELCOME_CONNECT_PRIMARY_RE = /약국직원\\s*연결\\s*버튼/;" in html
    assert "const WELCOME_CONNECT_FALLBACK_RE = /약국직원\\s*연결/g;" in html
    assert "function applyWelcomeConnectMarker(raw) {" in html

    # addWelcome — 문구를 마커로 바꿔 addMessage 로 렌더한 뒤 그 말풍선에만 인라인 버튼을 붙인다
    welcome = _block(html, "function addWelcome() {", "// ---- events ----")
    assert "text = applyWelcomeConnectMarker(text);" in welcome
    assert 'const row = addMessage("assistant", text, null, welcomeNotice);' in welcome
    assert "attachWelcomeInlineConnectButton(row);" in welcome
    assert welcome.index("if (welcomeGreeting) text = welcomeGreeting;") < welcome.index("text = applyWelcomeConnectMarker(text);")
    assert welcome.index("text = applyWelcomeConnectMarker(text);") < welcome.index('const row = addMessage("assistant", text, null, welcomeNotice);')
    assert welcome.index('const row = addMessage("assistant", text, null, welcomeNotice);') < welcome.index("attachWelcomeInlineConnectButton(row);")

    # 버튼 조립 — 검고 진한 클래스 · data-action-id · 라벨 '약국직원연결'
    build = _block(html, "function buildWelcomeConnectButton() {", "  // 첫 인사말 인라인 검은 버튼 클릭")
    assert 'btn.className = "welcome-connect-inline";' in build
    assert 'btn.setAttribute("data-action-id", ACTION_BUTTON_CONNECT_STAFF_ACTION);' in build
    assert 'btn.appendChild(document.createTextNode(ACTION_BUTTON_CONNECT_STAFF_TEXT));' in build
    assert 'btn.setAttribute("aria-label", "약국직원 연결하기");' in build

    # attach — 말풍선 안 자리표시자 텍스트 노드를 찾아 버튼으로 치환 (공지 박스·기존 버튼·링크 제외)
    attach = _block(html, "function attachWelcomeInlineConnectButton(row) {", "  function buildProductCard(p) {")
    assert "document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT, null);" in attach
    assert 'parent.closest("button, a, .welcome-notice")' in attach
    assert "const btn = buildWelcomeConnectButton();" in attach
    assert "frag.appendChild(btn);" in attach
    assert "if (before) frag.appendChild(document.createTextNode(before));" in attach
    assert "if (after) frag.appendChild(document.createTextNode(after));" in attach


def test_chat_html_welcome_connect_button_click_and_guards(client):
    html = client.get("/chat").text

    # 클릭 — 기존 [약국직원연결] 버튼과 완전히 같은 요청 (AI 호출 없음 · connect_staff)
    click_fn = _block(
        html,
        "function handleWelcomeInlineConnectClick(btn) {",
        "  // 첫 인사말 말풍선에서 자리표시자 텍스트 노드",
    )
    assert "if (MIRROR_MODE || mirror.active) return;" in click_fn
    assert "if (customerBlocked) return;" in click_fn
    assert 'if (sending) return;' in click_fn
    assert 'btn.getAttribute("data-clicked") === "1"' in click_fn
    assert 'sendMessage(ACTION_BUTTON_CONNECT_STAFF_TEXT, { action: ACTION_BUTTON_CONNECT_STAFF_ACTION });' in click_fn
    assert click_fn.index("if (sending) return;") < click_fn.index("sendMessage(ACTION_BUTTON_CONNECT_STAFF_TEXT")
    assert "btn.classList.add(\"is-clicked\");" in click_fn
    assert 'btn.setAttribute("data-clicked", "1");' in click_fn

    # 미러 모드 · 주문 차단 — 렌더 시점에 disabled + aria-disabled="true"
    build = _block(html, "function buildWelcomeConnectButton() {", "  // 첫 인사말 인라인 검은 버튼 클릭")
    assert "if (MIRROR_MODE || mirror.active) {" in build
    assert "} else if (customerBlocked) {" in build
    assert build.count("btn.disabled = true;") >= 2
    assert build.count('btn.setAttribute("aria-disabled", "true");') >= 2
    assert 'btn.title = "손님 화면 보기에서는 누를 수 없어요";' in build
    assert "btn.title = CUSTOMER_BLOCKED_NOTICE_TEXT;" in build

    # 미러 모드에서는 클릭 리스너 자체를 붙이지 않는다
    assert "btn.addEventListener(\"click\", () => handleWelcomeInlineConnectClick(btn));" in build


def test_chat_html_existing_action_button_and_quick_chips_preserved(client):
    html = client.get("/chat").text
    # 기존 인라인 [약국직원연결] 버튼·하단 빠른 질문 칩·주문 버튼은 그대로
    assert "function attachActionButtons(body, buttons) {" in html
    assert "function handleActionButtonClick(btn, wrap, actionId) {" in html
    assert ".action-btn.is-clicked { background: var(--teal-soft); border-color: #99d5cc; opacity: .75; }" in html
    assert 'const ACTION_BUTTON_CONNECT_STAFF_TEXT = "약국직원연결";' in html
    assert 'const ACTION_BUTTON_CONNECT_STAFF_ACTION = "connect_staff";' in html
    assert 'const DEFAULT_QUICK_REPLIES = ["영업 및 배달시간", "배달받을 장소 배달료 확인"];' in html
    assert "function renderQuickReplies(" in html
    assert 'id="quickChips"' in html
    assert 'id="openMenuBtn"' in html and "전체메뉴보기" in html
    assert 'id="scheduleOrderBtn"' in html and "예약주문" in html
    assert 'id="leaveChatBtn"' in html and "다음에 주문할게요" in html
    # /admin 첫 인사말(welcome_greeting) 편집 칸도 그대로
    assert 'id="welcomeGreeting"' in client.get("/admin").text


@pytest.mark.parametrize("path", ["/chat"])
def test_welcome_connect_inline_js_parses_with_esprima(client, path):
    esprima = pytest.importorskip("esprima")
    html = client.get(path).text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
