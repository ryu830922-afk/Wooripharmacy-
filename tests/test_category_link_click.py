# -*- coding: utf-8 -*-
"""🔗 채팅 말풍선 속 배달K 카테고리명 — 진한 검은색 굵은 클릭 링크(.cat-inline-link) · 바로 열기.

- 패턴 A (오타 확인 응답):
    "네! 까마그라는 전체메뉴보기 → 남성전용/ 탈모약/금연패치 카테고리에서 확인하실 수 있어요."
    → '남성전용/ 탈모약/금연패치' 가 클릭 가능한 진한 검은 굵은 글씨(.cat-inline-link)
- 패턴 B (약 조회 응답):
    "전체메뉴에 아래 카테고리 클릭하시면 ...\n• 진통해열/소염제: 타이레놀 500mg, ..."
    → '• ' 뒤 ':' 앞 카테고리 이름도 같은 .cat-inline-link 버튼으로 렌더
- 스타일: color #0f172a · font-weight 800 · underline(rgba(15,23,42,0.38)) · text-underline-offset 2px · cursor pointer
- 클릭: openMenuCategory(categoryName) → 주문 진행 중(isMenuBlockedByOrder)·미러 모드 가드 → 전체메뉴 모달에서
  정규화 비교로 카테고리 자동 선택 후 해당 카테고리 상품 목록으로 즉시 이동
- 안전성: innerHTML 문자열 주입 없이 DOM API(document.createElement("button") + document.createTextNode)로만 조립
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client):
    return client.get("/chat").text


# ---------------------------------------------------------------------------
# ① 패턴 A · 패턴 B 카테고리명 추출 (web/chat.html attachCategoryLinks 와 같은 정규식 포트)
# ---------------------------------------------------------------------------

CATEGORY_ARROW_RE = re.compile(
    r"전체메뉴보기\s*(?:→|->|➡|›|>)\s*([^\n]{1,80}?)\s*카테고리에서"
)
CATEGORY_ARROW_AFTER_BTN_RE = re.compile(
    r"^\s*(?:→|->|➡|›|>)\s*([^\n]{1,80}?)\s*카테고리에서"
)
CATEGORY_BULLET_RE = re.compile(r"^([^\n:]{2,60}?)\s*:\s")
CATEGORY_TARGET_BULLET_RE = re.compile(r"^(?:성인|어린이)\s*\(([^\n()]{2,60})\)\s*:")


def _norm_category_name(value: str) -> str:
    return re.sub(r"[\s/·,()[\]{}<>._-]+", "", str(value or "").lower())


def _find_category_by_name(raw_name: str, categories: list[dict]) -> dict | None:
    name = (raw_name or "").strip()
    if not name or not categories:
        return None
    for cat in categories:
        if str(cat.get("name") or "").strip() == name:
            return cat
    target = _norm_category_name(name)
    if not target:
        return None
    for cat in categories:
        if _norm_category_name(cat.get("name")) == target:
            return cat
    partial = [
        cat for cat in categories
        if _norm_category_name(cat.get("name"))
        and (
            target in _norm_category_name(cat.get("name"))
            or _norm_category_name(cat.get("name")) in target
        )
    ]
    if not partial:
        return None
    partial.sort(key=lambda c: abs(len(_norm_category_name(c.get("name"))) - len(target)))
    return partial[0]


def _extract_category_names_from_text(text: str, *, is_li: bool = False, categories=None) -> list[str]:
    """attachCategoryLinks 의 텍스트 노드 매칭 규칙을 파이썬으로 옮긴 것."""
    names: list[str] = []
    for m in CATEGORY_ARROW_RE.finditer(text):
        names.append(m.group(1).strip())
    if is_li:
        target = CATEGORY_TARGET_BULLET_RE.match(text)
        if target:
            names.append(target.group(1).strip())
        else:
            plain = CATEGORY_BULLET_RE.match(text)
            if plain:
                plain_name = plain.group(1).strip()
                if plain_name and (
                    "/" in plain_name or _find_category_by_name(plain_name, categories or [])
                ):
                    names.append(plain_name)
    return names


def test_pattern_a_typo_confirmed_message_extracts_category_name():
    msg = "네! 까마그라는 전체메뉴보기 → 남성전용/ 탈모약/금연패치 카테고리에서 확인하실 수 있어요."
    assert _extract_category_names_from_text(msg) == ["남성전용/ 탈모약/금연패치"]
    # 화살표 표기 변형(->) 도 같은 카테고리명으로 추출
    assert _extract_category_names_from_text(
        "네! 타이레놀은 전체메뉴보기 -> 진통해열/소염제 카테고리에서 확인하실 수 있어요."
    ) == ["진통해열/소염제"]
    # [📋 전체메뉴보기] 버튼 뒤에 붙는 화살표 문장도 추출 (버튼 다음 텍스트 노드)
    after = CATEGORY_ARROW_AFTER_BTN_RE.match(" → 남성전용/ 탈모약/금연패치 카테고리에서 확인하실 수 있어요.")
    assert after and after.group(1).strip() == "남성전용/ 탈모약/금연패치"


def test_pattern_b_lookup_reply_bullets_extract_category_names():
    header = "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    assert _extract_category_names_from_text(header) == []
    line1 = "진통해열/소염제: 타이레놀 500mg, 이지엔 6 프로"
    line2 = "종합감기약/에키나포스(감기증상치료제): 판콜 에이, 타이레놀 콜드"
    assert _extract_category_names_from_text(line1, is_li=True) == ["진통해열/소염제"]
    assert _extract_category_names_from_text(line2, is_li=True) == ["종합감기약/에키나포스(감기증상치료제)"]
    # '성인 (카테고리): 약' · '어린이 (카테고리): 약' 대상별 표시 줄
    assert _extract_category_names_from_text(
        "성인 (진통해열/소염제): 이지엔 6 프로, 탁센 덱시연질캡슐", is_li=True
    ) == ["진통해열/소염제"]
    assert _extract_category_names_from_text(
        "어린이 (어린이 일반의약품/어린이 제품): 맥시부 키즈", is_li=True
    ) == ["어린이 일반의약품/어린이 제품"]
    # 일반 목록 줄(카테고리 아님)은 링크로 만들지 않는다
    assert _extract_category_names_from_text("배달비: 15,000đ (푸미흥)", is_li=True) == []
    assert _extract_category_names_from_text("복용법: 식후 30분", is_li=True) == []


def test_category_name_match_ignores_spaces_around_slash():
    categories = [
        {"id": "1", "name": "남성전용/탈모약/금연패치"},
        {"id": "2", "name": "진통해열/소염제"},
        {"id": "3", "name": "종합감기약/에키나포스(감기증상치료제)"},
    ]
    # 말풍선에는 '남성전용/ 탈모약/금연패치' 처럼 슬래시 뒤 공백이 있어도 같은 카테고리로 매칭
    assert _find_category_by_name("남성전용/ 탈모약/금연패치", categories)["id"] == "1"
    assert _find_category_by_name("진통해열/ 소염제", categories)["id"] == "2"
    assert _find_category_by_name("종합감기약/에키나포스(감기증상치료제)", categories)["id"] == "3"
    # 없는 이름이면 None → 전체메뉴 모달만 안전하게 열림
    assert _find_category_by_name("존재하지않는카테고리", categories) is None


# ---------------------------------------------------------------------------
# ② 스타일 — 진한 검은색 굵은 글씨 · 클릭 가능 표시
# ---------------------------------------------------------------------------

def test_cat_inline_link_css_is_dark_bold_and_clickable(client):
    html = _chat_html(client)
    css_start = html.index(".bubble .cat-inline-link {")
    css = html[css_start:html.index(".bubble .cat-inline-link:focus-visible", css_start)]

    assert "display: inline;" in css
    assert "background: transparent;" in css
    assert "border: none;" in css
    assert "color: #0f172a;" in css                      # 진한 검정
    assert "font-weight: 800;" in css                    # 굵은 글씨
    assert "cursor: pointer;" in css                     # 클릭 가능 표시
    assert "text-decoration: underline;" in css
    assert "text-decoration-color: rgba(15, 23, 42, 0.38);" in css
    assert "text-underline-offset: 2px;" in css
    # 눌림 피드백 · 키보드 포커스 표시
    assert ".bubble .cat-inline-link:active {" in html
    assert ".bubble .cat-inline-link:focus-visible { outline: 2px solid #0f172a; outline-offset: 2px; }" in html


# ---------------------------------------------------------------------------
# ③ DOM API 안전 조립 · addMessage 적용
# ---------------------------------------------------------------------------

def test_cat_inline_link_built_with_dom_api_not_innerhtml(client):
    html = _chat_html(client)
    builder = html[html.index("function buildCategoryInlineLink(rawName) {"):html.index("function attachCategoryLinks(bubble) {")]
    assert 'const btn = document.createElement("button");' in builder
    assert 'btn.type = "button";' in builder
    assert 'btn.className = "cat-inline-link";' in builder
    assert 'btn.setAttribute("data-cat", name);' in builder
    assert "btn.appendChild(document.createTextNode(name));" in builder
    assert "innerHTML" not in builder

    attach = html[html.index("function attachCategoryLinks(bubble) {"):html.index("function formatReply(text, opts) {")]
    assert "innerHTML" not in attach
    assert "document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT, null)" in attach
    assert 'bubble.querySelectorAll(".lookup-cat-emph[data-cat]")' in attach
    assert "node.parentNode.replaceChild(btn, node);" in attach
    assert "document.createDocumentFragment()" in attach
    assert "document.createTextNode(text.slice(" in attach
    assert "node.parentNode.replaceChild(frag, node);" in attach
    # 패턴 A · 패턴 B 정규식 — attachCategoryLinks 바로 위에 선언
    assert "cat-inline-link[data-cat]" in html
    assert "const CATEGORY_ARROW_RE = /전체메뉴보기\\s*(?:→|->|➡|›|>)\\s*([^\\n]{1,80}?)\\s*카테고리에서/g;" in html
    assert "const CATEGORY_ARROW_AFTER_BTN_RE = /^\\s*(?:→|->|➡|›|>)\\s*([^\\n]{1,80}?)\\s*카테고리에서/;" in html
    assert "const CATEGORY_BULLET_RE = /^([^\\n:]{2,60}?)\\s*:\\s/;" in html
    assert "const CATEGORY_TARGET_BULLET_RE = /^(?:성인|어린이)\\s*\\(([^\\n()]{2,60})\\)\\s*:/;" in html
    assert "findMenuCategoryByName(plainName)" in attach


def test_addmessage_applies_category_links_only_to_assistant_bubbles(client):
    html = _chat_html(client)
    add = html[html.index("function addMessage(role, text, products"):html.index("function buildProductCard(p)")]
    assert 'if (role === "assistant") attachCategoryLinks(bubble);' in add
    # URL 링크 처리 바로 뒤에 적용되어야 한다 (링크 버튼·공지 박스 안은 건드리지 않음)
    assert add.index("linkifyBubbleUrls(bubble);") < add.index('if (role === "assistant") attachCategoryLinks(bubble);')
    # 공지 박스(welcome-notice) 안 텍스트는 건드리지 않는다
    attach = html[html.index("function attachCategoryLinks(bubble) {"):html.index("function formatReply(text, opts) {")]
    assert '.welcome-notice' in attach
    assert 'parent.closest("button, a, strong, code, .welcome-notice")' in attach


# ---------------------------------------------------------------------------
# ④ 클릭 동작 — openMenuCategory(categoryName) · 주문 진행 중 가드 · 바로 열기
# ---------------------------------------------------------------------------

def test_open_menu_category_string_name_has_order_in_progress_guard(client):
    html = _chat_html(client)
    assert "async function openMenuCategory(cat) {" in html
    fn = html[html.index("async function openMenuCategory(cat) {"):html.index("// 카테고리명 정규화")]
    assert 'if (typeof cat === "string") {' in fn
    assert "if (mirror.active) return;" in fn
    assert "if (!addToOrder && isMenuBlockedByOrder()) {" in fn
    assert "toast(MENU_BLOCKED_MESSAGE);" in fn
    assert "if (!addToOrder && isClosedByDeliveryHours()) {" in fn
    assert "return openMenuCategoryByName(cat);" in fn
    # 가드는 카테고리 이동보다 먼저
    assert fn.index("if (!addToOrder && isMenuBlockedByOrder()) {") < fn.index("return openMenuCategoryByName(cat);")
    # 이름 → 카테고리 찾기 + 모달 열기 + 로딩 대기 + 상품 목록 렌더 + scrollIntoView
    jump = html[html.index("async function openMenuCategoryByName(rawName)"):html.index("function renderMenuCategoryView()")]
    assert "openMenu();" in jump
    assert "await loadMenuCategories();" in jump
    assert "findMenuCategoryByName(name)" in jump
    assert "await openMenuCategory(cat);" in jump
    assert 'head.scrollIntoView({ block: "start" })' in jump


def test_chat_list_click_delegation_opens_category_link(client):
    html = _chat_html(client)
    click_start = html.index('$("chatList").addEventListener("click", (ev) => {')
    handler = html[click_start:html.index('$("chatList").addEventListener("keydown"', click_start)]
    assert "if (mirror.active) return;" in handler
    assert 'ev.target.closest(".cat-inline-link[data-cat]")' in handler
    assert 'openMenuCategory(catBtn.getAttribute("data-cat") || "");' in handler
    # 기존 .lookup-cat-emph 경로도 그대로 유지
    assert 'ev.target.closest(".lookup-cat-emph[data-cat]")' in handler
    assert 'openMenuCategoryByName(catLink.getAttribute("data-cat") || "");' in handler


# ---------------------------------------------------------------------------
# ⑤ 인라인 JS 문법 (esprima)
# ---------------------------------------------------------------------------

def test_chat_html_inline_js_parses_with_esprima_category_link(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
