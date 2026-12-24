# -*- coding: utf-8 -*-
"""/chat 추가 요청 메모(#fNote) placeholder — 수령 방법(직접 받을게요 ↔ 맡겨주세요)에 따라 동적으로 바뀐다.

연욱님 요청(2026-12-24): "추가요청메모칸에 직접받을게요 누를때는 잔돈 필요해요 / 도착시 연락주세요
이렇게 기재예시로 넣어주고, 맡겨주세요 누를때는 경비실에 맡겨주세요/ 택배 보관함에 부탁드립니다
이렇게 예시 나오게 해줘"

검증:
- 기본 HTML placeholder = 직접 받을게요 예시.
- NOTE_PLACEHOLDERS 상수에 두 예시 문구가 정확히 들어 있다(포장·방문예약용 예시도 유지).
- setHandoffType(selected) → updateNotePlaceholder(selected) 로 즉시 placeholder 를 바꾼다.
- 수령 방식을 포장·방문예약에서 배달로 되돌릴 때(setOrderType)도 placeholder 를 갱신한다.
- placeholder 만 바꾸고 입력 중인 메모 값(#fNote.value)은 절대 건드리지 않는다.
- 인라인 JS esprima 문법 검사 통과.
"""

from __future__ import annotations

import re

import pytest

DIRECT_PLACEHOLDER = "예: 잔돈 필요해요 / 도착시 연락주세요"
LEAVE_PLACEHOLDER = "예: 경비실에 맡겨주세요 / 택배 보관함에 부탁드립니다"
PICKUP_PLACEHOLDER = "예: 같은 약으로 부탁드려요 / 조제약 옵션(성인, 알러지 없음) 기재"


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def test_default_html_placeholder_is_direct_handoff_example(client):
    html = _chat_html(client)
    assert f'<textarea id="fNote" name="note" maxlength="500" placeholder="{DIRECT_PLACEHOLDER}"></textarea>' in html
    # 예전 공통 예시는 기본값에서 빠졌다
    assert f'id="fNote" name="note" maxlength="500" placeholder="{PICKUP_PLACEHOLDER}"' not in html


def test_note_placeholder_constants_have_exact_direct_and_leave_messages(client):
    html = _chat_html(client)
    block = _block(html, "const NOTE_PLACEHOLDERS = {", "};")
    assert f'direct: "{DIRECT_PLACEHOLDER}",' in block
    assert f'leave_at_door: "{LEAVE_PLACEHOLDER}",' in block
    assert f'pickup: "{PICKUP_PLACEHOLDER}"' in block


def test_set_handoff_type_updates_placeholder_dynamically(client):
    html = _chat_html(client)
    fn = _block(html, "function setHandoffType(value) {", "// ---- 결제수단 버튼")
    # selected(direct/leave_at_door)에 따라 placeholder 를 바꾼다
    assert "updateNotePlaceholder(selected);" in fn
    assert fn.index('$("fHandoffType").value = selected;') < fn.index("updateNotePlaceholder(selected);")

    helper = _block(html, "function updateNotePlaceholder(handoff) {", "function setHandoffType(value) {")
    assert 'const noteInput = $("fNote");' in helper
    assert 'const key = isPickupOrder() ? "pickup" : (handoff === "leave_at_door" ? "leave_at_door" : "direct");' in helper
    assert "noteInput.placeholder = NOTE_PLACEHOLDERS[key];" in helper
    # placeholder 힌트만 바꾼다 — 메모 입력값은 건드리지 않는다
    assert ".value" not in helper


def test_switching_order_type_back_to_delivery_refreshes_placeholder(client):
    html = _chat_html(client)
    fn = _block(html, "function setOrderType(value) {", '["fVisitDate", "fVisitTime"].forEach((id) => {')
    assert "updateNotePlaceholder(currentHandoffType());" in fn
    # 포장·방문예약으로 바꾸면 pickup 예시, 배달로 되돌리면 setHandoffType 이 직접/맡겨주세요 예시로 다시 맞춘다
    assert "if (selected === \"pickup\") {" in fn
    assert "setHandoffType(currentHandoffType());" in fn
    assert fn.index('$("fOrderType").value = selected;') < fn.index("updateNotePlaceholder(currentHandoffType());")
    # pay 버튼(현금 결제 시 맡겨주세요 → 직접 받을게요로 되돌림)도 setHandoffType 을 거친다
    pay = _block(html, "function setPaymentMethod(value) {", 'document.querySelectorAll(".copy-btn")')
    assert "setHandoffType(currentHandoffType());" in pay


def test_chat_inline_js_parses_with_esprima_note_placeholder(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
