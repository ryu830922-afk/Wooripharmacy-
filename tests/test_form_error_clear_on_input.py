# -*- coding: utf-8 -*-
"""/chat 주문서 빨간 오류 문구(#formError)가 입력칸을 채운 뒤에도 남는 버그 수정.

연욱님 신고(2026-12-24): "주문자이름 적혀있는데 주문자이름 입력해주세요 메세지 나와"
- 사진: 주문서에 주문자 이름 "권다솔"이 적혀 있는데도 [주문 접수하기] 위에
  빨간 "주문자 이름을 입력해 주세요."가 그대로 남아 있었다.

검증:
- 모든 검증 대상 입력칸(#fName·#fPhone·#fAddress·#fAddressDetail·#fRoomNumber·#fVisitDate·#fVisitTime)에
  input/change 리스너가 붙어, 그 칸에 해당하는 오류 문구만 즉시 지운다.
- 영업시간 외·일요일 정기휴무 안내(CLOSED_HOURS_ORDER_MESSAGE, "일요일"·"휴무" 포함)는
  이름칸 등에 입력해도 절대 지워지지 않는다.
- submitOrder 는 화면 값이 비어 있으면 FormData 값으로 한 번 더 읽는다(안드로이드 자동완성 대비).
- 주문서를 새로 열거나 resetToFreshSession 이 돌면 이전의 일반 오류 문구는 지워지고,
  영업시간 외 안내는 그대로 보인다.
- 인라인 JS esprima 문법 검사 통과.
"""

from __future__ import annotations

import re

import pytest


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def _rules(html: str) -> dict[str, list[str]]:
    """FORM_ERROR_CLEAR_RULES 배열에서 {필드 id: [키워드...]} 를 읽는다."""
    block = _block(html, "const FORM_ERROR_CLEAR_RULES = [", "];")
    rules: dict[str, list[str]] = {}
    for field_id, raw_keywords in re.findall(r'\{ id: "([^"]+)", keywords: \[([^\]]*)\] \}', block):
        rules[field_id] = re.findall(r'"([^"]+)"', raw_keywords)
    return rules


# ---------------------------------------------------------------------------
# 1. 필수 입력칸 → 오류 문구 즉시 지우기 규칙
# ---------------------------------------------------------------------------

def test_clear_rules_cover_every_validated_checkout_field(client):
    html = _chat_html(client)
    rules = _rules(html)
    assert set(rules) == {
        "fName", "fPhone", "fAddress", "fAddressDetail", "fRoomNumber", "fVisitDate", "fVisitTime"
    }
    assert "주문자 이름" in rules["fName"]
    assert "전화번호" in rules["fPhone"]
    assert "배달 주소" in rules["fAddress"]
    # ADDRESS_DETAIL_REQUIRED_MESSAGE = "건물명 또는 동/호수를 입력해 주세요."
    assert "건물명" in rules["fAddressDetail"] and "동/호수" in rules["fAddressDetail"]
    assert "방·호실" in rules["fRoomNumber"]
    for field_id in ("fVisitDate", "fVisitTime"):
        for kw in ("방문 날짜", "방문 시간", "일요일", "휴무"):
            assert kw in rules[field_id], (field_id, kw)
    # 실제 오류 메시지 문구와 규칙 키워드가 서로 맞는다
    assert 'const ADDRESS_DETAIL_REQUIRED_MESSAGE = "건물명 또는 동/호수를 입력해 주세요.";' in html
    assert 'showFormError("주문자 이름을 입력해 주세요.")' in html
    assert "방·호실을 꼭 입력해 주세요" in html
    assert "일요일은 정기휴무예요" in html
    assert "임시 휴무일" in html


def test_every_rule_attaches_input_and_change_listeners(client):
    html = _chat_html(client)
    setup = _block(
        html,
        "FORM_ERROR_CLEAR_RULES.forEach((rule) => {",
        '$("fPhone").addEventListener("input", updateKoreanPhoneNotice);',
    )
    assert "const node = $(rule.id);" in setup
    assert '["input", "change"].forEach((evt) => {' in setup
    assert "node.addEventListener(evt, () => clearFormErrorForField(rule.id));" in setup
    # #fName 을 포함한 모든 규칙이 같은 리스너 부착 루프를 탄다
    assert '"fName"' in _block(html, "const FORM_ERROR_CLEAR_RULES = [", "];")


def test_clear_form_error_for_field_only_clears_matching_filled_field(client):
    html = _chat_html(client)
    fn = _block(html, "function clearFormErrorForField(id) {", "FORM_ERROR_CLEAR_RULES.forEach((rule) => {")
    # 아직 비어 있으면 지우지 않는다 (값을 채운 경우에만 지운다)
    assert "if (!orderFieldValue(id)) return;" in fn
    # 오류 문구가 필드 키워드와 맞을 때만 지운다
    assert "if (msg.indexOf(keywords[i]) !== -1) { showFormError(\"\"); return; }" in fn
    # 닫힌 시간대·일요일 안내는 지우지 않는다
    assert "if (!msg || msg === CLOSED_HOURS_ORDER_MESSAGE) return;" in fn
    assert fn.index("CLOSED_HOURS_ORDER_MESSAGE") < fn.index("msg.indexOf(keywords[i])")


def test_name_input_clears_name_error_but_not_other_field_errors(client):
    html = _chat_html(client)
    rules = _rules(html)
    # fName 규칙에는 "주문자 이름"만 있어 전화번호·주소·건물명 오류를 건드리지 않는다
    assert rules["fName"] == ["주문자 이름"]
    assert all("전화번호" not in kw for kw in rules["fName"])
    assert all("배달 주소" not in kw for kw in rules["fName"])
    # 실제 주문 검증 문구에도 키워드가 그대로 들어 있다
    assert '주문자 이름을 입력해 주세요.' in html
    assert '건물명 또는 동/호수를 입력해 주세요.' in html
    assert '배달 주소를 자세히 입력해 주세요.' in html


# ---------------------------------------------------------------------------
# 2. 영업시간 외 오류는 입력해도 지워지지 않는다
# ---------------------------------------------------------------------------

def test_closed_hours_message_contains_sunday_keywords_but_is_guarded(client):
    html = _chat_html(client)
    closed_line = next(line for line in html.splitlines() if "const CLOSED_HOURS_ORDER_MESSAGE =" in line)
    closed = closed_line.split('"', 1)[1].rsplit('"', 1)[0]
    # 이 문구에는 "일요일"·"휴무"가 들어 있어 규칙만 있으면 방문 날짜 입력 시 지워질 수 있다 → 명시적 가드 필수
    assert "일요일" in closed and "휴무" in closed

    clear_fn = _block(html, "function clearFormErrorForField(id) {", "FORM_ERROR_CLEAR_RULES.forEach((rule) => {")
    guard_at = clear_fn.index("if (!msg || msg === CLOSED_HOURS_ORDER_MESSAGE) return;")
    match_at = clear_fn.index("msg.indexOf(keywords[i])")
    assert guard_at < match_at

    stale_fn = _block(html, "function clearStaleFormError() {", "function clearFormErrorForField(id) {")
    assert "if (msg === CLOSED_HOURS_ORDER_MESSAGE) return;" in stale_fn
    assert 'showFormError("");' in stale_fn


def test_open_drawer_clears_stale_error_but_keeps_closed_hours_notice(client):
    html = _chat_html(client)
    drawer = _block(html, "function openDrawer() {", "function closeDrawer() {")
    # 열 때마다 영업시간 외에는 안내, 열려 있으면 이전의 일반 오류를 지운다
    assert 'showFormError(shopOpen === false ? CLOSED_HOURS_ORDER_MESSAGE : "");' in drawer
    assert "if (isClosedByDeliveryHours()) showFormError(CLOSED_HOURS_ORDER_MESSAGE);" in drawer
    assert drawer.index("showFormError(shopOpen === false") < drawer.index('if (isClosedByDeliveryHours()) showFormError')


def test_reset_to_fresh_session_clears_stale_form_error(client):
    html = _chat_html(client)
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "clearStaleFormError();" in reset
    assert "renderCart();" in reset
    # 진행 중 주문 초기화와 함께 이전 주문서 오류도 정리
    assert reset.index("renderCart();") < reset.index("clearStaleFormError();")


# ---------------------------------------------------------------------------
# 3. submitOrder — trim 안전 읽기 + FormData fallback
# ---------------------------------------------------------------------------

def test_order_field_value_trims_and_falls_back_to_formdata_when_dom_empty(client):
    html = _chat_html(client)
    fn = _block(html, "function orderFieldValue(id) {", "function clearStaleFormError() {")
    # 화면 값(.value)을 먼저 trim 해서 읽는다
    assert 'node && typeof node.value === "string" ? node.value.trim() : ""' in fn
    assert "if (direct) return direct;" in fn
    # 화면 값이 비어 있을 때만 FormData 로 한 번 더 확인한다
    assert "new FormData(form).get(node.name)" in fn
    assert "if (!form || !node || !node.name || typeof FormData === \"undefined\") return direct;" in fn
    assert fn.index("if (direct) return direct;") < fn.index("new FormData(form)")


def test_submit_order_reads_fields_via_safe_reader_and_keeps_validation(client):
    html = _chat_html(client)
    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    for field_id in ("fName", "fPhone", "fAddress", "fAddressDetail", "fVisitDate", "fVisitTime", "fRoomNumber"):
        assert f'orderFieldValue("{field_id}")' in submit
    # 예전처럼 .value 를 바로 읽지 않는다
    assert '$("fName").value.trim()' not in submit
    assert '$("fPhone").value.trim()' not in submit
    assert '$("fAddress").value.trim()' not in submit
    # 기존 검증 문구·흐름은 그대로다
    assert 'if (!name) { showFormError("주문자 이름을 입력해 주세요."); $("fName").focus(); return; }' in submit
    assert 'showFormError(ADDRESS_DETAIL_REQUIRED_MESSAGE);' in submit


# ---------------------------------------------------------------------------
# 4. 인라인 JS 문법 검사 (esprima)
# ---------------------------------------------------------------------------

def test_chat_inline_js_parses_with_esprima_form_error_clear(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
