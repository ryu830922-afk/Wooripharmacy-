# -*- coding: utf-8 -*-
"""📐 긴 상품명이 가격(120,000동)을 카드 밖으로 밀어내는 CSS 오버플로 수정 (WR-20261223-016).

연욱님 첨부 사진: 모바일 /chat 주문 진행 카드의
  `타이레놀 우먼스 1박스 10정(생리전증후군완화 및 진통제) × 1` 옆 `120,000` / `동`
에서 '동'이 카드 오른쪽 테두리 밖으로 밀려나며 줄바꿈됨.

원인:
- /chat `.tracker-summary .trow span:first-child { flex: 0 0 auto; }` — 상품명이 줄어들지 않아
  오른쪽 금액 span 이 설 자리를 잃고, `white-space: nowrap` 도 없어 '120,000' 과 '동' 이 쪼개져
  카드 밖으로 넘침.
- /admin `.items li` — `.nm` 에 flex: 1 1 auto / min-width: 0 이 없고 `.amt` 에 flex: 0 0 auto 가 없음.
- /admin 이전 주문내역 `.prev-item-name` · /chat 장바구니 `.cart-item .ci-name` 도 같은 위험.

수정:
- 부모 행: display:flex; align-items:flex-start; justify-content:space-between; gap:10px; min-width:0; max-width:100%
- 왼쪽 상품명: flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; word-break: break-word
- 오른쪽 금액: flex: 0 0 auto; white-space: nowrap; text-align: right  (120,000동 절대 안 쪼개짐)
- /chat #trSummary(.tracker-summary .trow) · 장바구니(.cart-item) · 합산 미리보기(.ap-row) ·
  옵션 요약(.opt-summary .row) · 장바구니 합계(.totals .row)
- /admin 주문 카드 내역(.items li/.nm/.amt) · 이전 주문내역(.prev-item-name/.prev-item-price)
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _style(html: str) -> str:
    blocks = re.findall(r"<style[^>]*>(.*?)</style>", html, re.S | re.I)
    assert blocks
    return "\n".join(blocks)


def _rule(style: str, selector: str) -> str:
    """CSS 에서 selector 정확히 일치하는 규칙의 선언부를 꺼낸다 (뒤에 자식 선택자가 붙은 규칙 제외)."""
    pattern = re.compile(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", re.M)
    m = pattern.search(style)
    assert m, f"CSS 규칙을 찾지 못했습니다: {selector}"
    return m.group(1)


def _decls(body: str) -> dict:
    out = {}
    for part in body.split(";"):
        if ":" not in part:
            continue
        key, val = part.split(":", 1)
        out[key.strip().lower()] = re.sub(r"\s+", " ", val.strip())
    return out


def _assert_price_row(style: str, parent_sel: str, left_sel: str, right_sel: str):
    parent = _decls(_rule(style, parent_sel))
    assert parent.get("display") == "flex", parent_sel
    assert parent.get("align-items") == "flex-start", parent_sel
    assert parent.get("justify-content") == "space-between", parent_sel
    assert parent.get("gap") == "10px", parent_sel
    assert parent.get("min-width") == "0", parent_sel
    assert parent.get("max-width") == "100%", parent_sel

    left = _decls(_rule(style, left_sel))
    assert left.get("flex") == "1 1 auto", left_sel
    assert left.get("min-width") == "0", left_sel
    assert left.get("overflow-wrap") == "anywhere", left_sel
    assert left.get("word-break") == "break-word", left_sel

    right = _decls(_rule(style, right_sel))
    assert right.get("flex") == "0 0 auto", right_sel
    assert right.get("white-space") == "nowrap", right_sel
    assert right.get("text-align") == "right", right_sel


# ---------------------------------------------------------------------------
# 1. /chat — 주문 진행 카드(#trSummary .tracker-summary) 상품명 + 금액 행
# ---------------------------------------------------------------------------

def test_chat_tracker_summary_item_row_is_overflow_safe(client):
    style = _style(client.get("/chat").text)
    _assert_price_row(
        style,
        ".tracker-summary .trow",
        ".tracker-summary .trow span:first-child",
        ".tracker-summary .trow span:last-child",
    )
    # 예전 버그의 원인 — 왼쪽 상품명에 flex: 0 0 auto 가 다시 들어오면 안 된다
    old_left = _decls(_rule(style, ".tracker-summary .trow span:first-child"))
    assert old_left.get("flex") != "0 0 auto"
    # 상품 묶음(.titem)도 카드 폭을 넘지 않는다
    titem = _decls(_rule(style, ".tracker-summary .titem"))
    assert titem.get("min-width") == "0"
    assert titem.get("max-width") == "100%"


def test_chat_tracker_summary_row_children_are_name_then_price(client):
    html = client.get("/chat").text
    # .trow 의 첫 span = 상품명(×수량), 마지막 span = 금액 — 위 CSS 선택자가 맞는 요소에 걸린다
    start = html.index('const box = el("div", "titem");')
    block = html[start:start + 700]
    assert 'const row = el("div", "trow");' in block
    assert 'row.appendChild(el("span", null, it.name + " ×" + it.qty));' in block
    assert 'row.appendChild(el("span", null, fmtVnd(it.line_total_vnd !== undefined ? it.line_total_vnd : unitPriceOf(it) * it.qty)));' in block
    assert 'box.appendChild(row);' in block


def test_chat_cart_item_rows_are_overflow_safe(client):
    style = _style(client.get("/chat").text)
    cart = _decls(_rule(style, ".cart-item"))
    assert cart.get("display") == "flex"
    assert cart.get("align-items") == "flex-start"
    assert cart.get("min-width") == "0"
    assert cart.get("max-width") == "100%"
    main = _decls(_rule(style, ".cart-item .ci-main"))
    assert main.get("flex") == "1 1 auto"
    assert main.get("min-width") == "0"
    name = _decls(_rule(style, ".cart-item .ci-name"))
    assert name.get("overflow-wrap") == "anywhere"
    assert name.get("word-break") == "break-word"
    price = _decls(_rule(style, ".cart-item .ci-price"))
    assert price.get("overflow-wrap") == "anywhere"
    side = _decls(_rule(style, ".cart-item .ci-side"))
    assert side.get("flex") == "0 0 auto"
    assert side.get("white-space") == "nowrap"


def test_chat_add_order_preview_and_totals_rows_are_overflow_safe(client):
    style = _style(client.get("/chat").text)
    _assert_price_row(
        style,
        ".add-order-preview .ap-row",
        ".add-order-preview .ap-row span:first-child",
        ".add-order-preview .ap-row b",
    )
    _assert_price_row(
        style,
        ".opt-summary .row",
        ".opt-summary .row > :first-child",
        ".opt-summary .row > :last-child",
    )
    totals = _decls(_rule(style, ".totals .row"))
    assert totals.get("display") == "flex"
    assert totals.get("min-width") == "0"
    assert totals.get("max-width") == "100%"
    assert totals.get("gap") == "10px"


# ---------------------------------------------------------------------------
# 2. /admin — 주문 카드 내역 행 + 이전 주문내역 행
# ---------------------------------------------------------------------------

def test_admin_order_card_item_rows_are_overflow_safe(client):
    style = _style(client.get("/admin").text)
    _assert_price_row(
        style,
        ".items li",
        ".items .nm",
        ".items .amt",
    )
    # 예전 규칙에는 flex / min-width 가 없었다
    nm = _decls(_rule(style, ".items .nm"))
    assert nm.get("flex") == "1 1 auto"
    assert nm.get("min-width") == "0"
    nm_style = _decls(_rule(style, ".items .nm"))
    assert nm_style.get("word-break") == "break-word"


def test_admin_order_card_renders_name_left_amt_right(client):
    html = client.get("/admin").text
    assert 'const items = el("ul", "items");' in html
    assert 'const left = el("span", "nm");' in html
    assert 'li.appendChild(el("span", "amt", fmtVnd(it.line_total_vnd !== undefined ? it.line_total_vnd : it.price_vnd * it.qty)));' in html


def test_admin_previous_order_item_rows_are_overflow_safe(client):
    style = _style(client.get("/admin").text)
    row = _decls(_rule(style, ".prev-item"))
    assert row.get("display") == "flex"
    assert row.get("align-items") == "flex-start"
    assert row.get("justify-content") == "space-between"
    assert row.get("min-width") == "0"
    assert row.get("max-width") == "100%"
    name = _decls(_rule(style, ".prev-item-name"))
    assert name.get("flex") == "1 1 auto"
    assert name.get("min-width") == "0"
    assert name.get("overflow-wrap") == "anywhere"
    assert name.get("word-break") == "break-word"
    price = _decls(_rule(style, ".prev-item-price"))
    assert price.get("flex") == "0 0 auto"
    assert price.get("white-space") == "nowrap"
    assert price.get("text-align") == "right"


# ---------------------------------------------------------------------------
# 3. CSS 중괄호 균형 + 인라인 JS 파싱 (esprima)
# ---------------------------------------------------------------------------

def test_style_blocks_have_balanced_braces(client):
    for path in ("/chat", "/admin"):
        html = client.get(path).text
        for block in re.findall(r"<style[^>]*>(.*?)</style>", html, re.S | re.I):
            assert block.count("{") == block.count("}"), path


@pytest.mark.parametrize("name", ["chat.html", "admin.html"])
def test_inline_js_parses_with_esprima_item_row_overflow(name):
    esprima = pytest.importorskip("esprima")
    html = (ROOT / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
