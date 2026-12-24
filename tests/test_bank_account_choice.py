# -*- coding: utf-8 -*-
"""/chat 장바구니 입금 계좌 [선택] 필수화 + 주문 후 채팅창 계좌·QR·환율 안내.

연욱님 요청(2026-12-24):
- "복사 버튼 말고 선택 버튼 누를수있게해주고 선택시에만 주문접수 버튼 누를수있게해줘 만약 베트남계좌 선택하면
  주문접수후에 채팅창에 qR코드랑 계좌번호 복사할수있게 뜨게해주고 한국계좌선택하면 채팅창에 계좌번호 복사할수있게
  해주고, 네이버환율 적용해서 얼마 입금하시면됩니다 안내 문구해줘"
- "지금 QR뜨는거는 없애고 채팅창에 베트남계좌선택시 QR뜨게해줘"
- "선택안하고 주문버튼 누르면 계좌를 선택해주세요 하고 빨간글씨 나타나게해줘"

검증:
1. orders.py / server.py — bank_account_type("", "vn", "kr") 저장·반환, 잘못된 값 400.
2. 예전 DB 마이그레이션(ALTER TABLE)으로 bank_account_type 열 추가 + 기존 주문 "".
3. /chat 장바구니 — VietQR 이미지 없음, 베트남계좌/한국계좌 '선택' 버튼(복사 버튼 제거),
   주문 접수 버튼은 비활성화되지 않음(계속 누를 수 있음).
4. 선택 없이 주문 접수 → 빨간 "계좌를 선택해주세요." + 계좌 선택 상자 빨간 테두리 강조·스크롤,
   선택하면 즉시 오류·강조 해제.
5. 주문 후 채팅창 입금 안내 카드 — vn: VietQR(크게 보기) + 계좌번호 복사 / kr: VietQR 없이
   계좌번호·네이버 환율 "원 입금하시면 됩니다" + 복사·환율 다시 불러오기.
6. /admin 주문 카드 계좌 선택 라벨(계좌이체 · 베트남계좌(신한) / 계좌이체 · 한국계좌(국민)).
7. 인라인 JS esprima 문법 검사(web/chat.html, web/admin.html).
"""

from __future__ import annotations

import re
import sqlite3

import pytest

import orders as orders_mod


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "같은 약으로 부탁드려요",
        "items": [
            {"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 2},
            {"id": "201", "name": "감기 조제약 (성인)", "price_vnd": 90000, "qty": 1},
        ],
    }
    payload.update(overrides)
    return payload


def _chat_html(client):
    return client.get("/chat").text


def _admin_html(client):
    return client.get("/admin").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def _drawer_bank_block(html: str) -> str:
    return _block(html, '<div id="payInfoBank"', '<div id="payInfoCash"')


def _inline_scripts(html: str) -> list[str]:
    return [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)]


# ---------------------------------------------------------------------------
# 1. orders.py — 검증·정규화
# ---------------------------------------------------------------------------

def test_validate_order_payload_accepts_empty_vn_kr_bank_account_type():
    # 생략(구 API 호출·기존 테스트) → "" (하위 호환)
    omitted = orders_mod.validate_order_payload(order_payload())
    assert omitted["bank_account_type"] == ""
    assert omitted["bank_account_type_label"] == ""

    blank = orders_mod.validate_order_payload(order_payload(bank_account_type=""))
    assert blank["bank_account_type"] == ""

    vn = orders_mod.validate_order_payload(order_payload(bank_account_type="vn"))
    assert vn["bank_account_type"] == "vn"
    assert vn["bank_account_type_label"] == "베트남계좌(신한)"

    kr = orders_mod.validate_order_payload(order_payload(bank_account_type="kr"))
    assert kr["bank_account_type"] == "kr"
    assert kr["bank_account_type_label"] == "한국계좌(국민)"


@pytest.mark.parametrize("bad", ["us", "card", "shinhan", "국민", 123, ["vn"], True])
def test_validate_order_payload_rejects_invalid_bank_account_type(bad):
    with pytest.raises(orders_mod.OrderError) as exc:
        orders_mod.validate_order_payload(order_payload(bank_account_type=bad))
    assert exc.value.code == "invalid_bank_account_type"
    assert exc.value.status_code == 400


def test_cash_order_does_not_store_bank_account_type():
    cash = orders_mod.validate_order_payload(order_payload(payment_method="cash", bank_account_type="vn"))
    assert cash["payment_method"] == "cash"
    assert cash["bank_account_type"] == ""
    assert cash["bank_account_type_label"] == ""


# ---------------------------------------------------------------------------
# 2. server.py — 저장·응답 (생성 / 조회 / 관리자 목록)
# ---------------------------------------------------------------------------

def test_api_order_stores_and_returns_bank_account_type(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=order_payload(bank_account_type="vn"))
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["order"]["bank_account_type"] == "vn"
    assert data["order"]["bank_account_type_label"] == "베트남계좌(신한)"

    poll = client.get(f"/api/orders/{data['order_id']}", params={"token": data["order_token"]})
    assert poll.status_code == 200
    assert poll.json()["order"]["bank_account_type"] == "vn"

    # 한국계좌(kr) 주문도 저장·조회
    kr_resp = client.post("/api/orders", json=order_payload(bank_account_type="kr"))
    assert kr_resp.status_code == 201, kr_resp.text
    kr_id = kr_resp.json()["order_id"]
    kr_poll = client.get(f"/api/orders/{kr_id}", params={"token": kr_resp.json()["order_token"]})
    assert kr_poll.json()["order"]["bank_account_type"] == "kr"

    # /api/admin/orders 응답에도 bank_account_type 포함
    assert client.post("/api/admin/login", json={"password": "woori7537"}).status_code == 200
    admin = client.get("/api/admin/orders")
    assert admin.status_code == 200
    by_id = {o["order_id"]: o for o in admin.json()["orders"]}
    assert by_id[data["order_id"]]["bank_account_type"] == "vn"
    assert by_id[kr_id]["bank_account_type"] == "kr"


def test_api_order_without_bank_account_type_still_succeeds(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=order_payload())
    assert resp.status_code == 201, resp.text
    assert resp.json()["order"]["bank_account_type"] == ""


def test_api_order_rejects_invalid_bank_account_type(client, tmp_store, stub_dk):
    resp = client.post("/api/orders", json=order_payload(bank_account_type="us"))
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["code"] == "invalid_bank_account_type"
    assert tmp_store.list_orders() == []


# ---------------------------------------------------------------------------
# 3. SQLite 마이그레이션 — 예전 DB 에 bank_account_type 열 추가
# ---------------------------------------------------------------------------

def test_migration_adds_bank_account_type_column_to_existing_db(tmp_path):
    db_path = str(tmp_path / "old_orders.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE orders (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL,
            subtotal_vnd INTEGER NOT NULL,
            delivery_fee_vnd INTEGER NOT NULL DEFAULT 0,
            total_vnd INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO orders (order_id, token, customer_name, phone, address, payment_method, note,
                            items_json, subtotal_vnd, total_vnd, status, created_at, updated_at)
        VALUES ('WR-20261220-001', 'tok', '기존손님', '0901234567', '푸미흥 주소', 'bank_transfer', '',
                '[]', 150000, 150000, 'pending', '2026-12-20T10:00:00+07:00', '2026-12-20T10:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()

    store = orders_mod.OrderStore(db_path)
    try:
        columns = {row["name"] for row in store._db().execute("PRAGMA table_info(orders)").fetchall()}
        assert "bank_account_type" in columns

        old = store.get_order("WR-20261220-001")
        assert old is not None
        assert old["bank_account_type"] == ""
        assert old["bank_account_type_label"] == ""

        validated = orders_mod.validate_order_payload(order_payload(bank_account_type="kr"))
        created, _ = store.create_order(validated, 0)
        assert created["bank_account_type"] == "kr"
        assert created["bank_account_type_label"] == "한국계좌(국민)"
        assert store.get_order(created["order_id"])["bank_account_type"] == "kr"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. /chat 장바구니 — 계좌 '선택' 버튼 · VietQR 제거 · 복사 버튼 제거
# ---------------------------------------------------------------------------

def test_drawer_has_select_buttons_for_vn_and_kr_and_no_copy_buttons(client):
    html = _chat_html(client)
    bank = _drawer_bank_block(html)
    # 두 계좌 카드 + 선택 버튼 (베트남계좌 vn / 한국계좌 kr)
    assert 'id="bankAccountChoices"' in bank
    assert bank.count('class="account-select-btn"') == 2
    assert 'data-account-type="vn"' in bank and 'data-account-type="kr"' in bank
    assert ">선택</button>" in bank
    assert bank.count(">선택</button>") == 2
    # 예전 복사 버튼은 장바구니에서 빠졌다 — 계좌번호는 선택 버튼 옆에 그대로 보인다
    assert "data-copy=" not in bank
    assert ">복사</button>" not in bank
    assert "700-027-731495" in bank and "Ryu yeon wook" in bank
    assert "574401-01-310736" in bank and "류연욱" in bank
    assert 'id="fBankAccountType"' in bank and 'name="bank_account_type"' in bank
    # 한국계좌 입금(원화 계산) 미리보기는 유지
    assert 'id="krwCalcBtn"' in bank and 'id="krwCalcBox"' in bank


def test_drawer_does_not_display_vietqr_image(client):
    html = _chat_html(client)
    bank = _drawer_bank_block(html)
    # 장바구니(계좌이체 안내) 안에는 VietQR 이미지가 없다
    assert "shinhan-qr" not in bank
    assert "<img" not in bank
    assert 'class="pay-qr"' not in bank
    # VietQR 이미지 파일 자체와 서빙은 그대로 유지된다 (주문 후 채팅창 안내 카드에서 사용)
    assert "/shinhan-qr.jpg" in html
    assert client.get("/shinhan-qr.jpg").status_code == 200


# ---------------------------------------------------------------------------
# 5. 선택 없이 주문 접수 → 빨간 "계좌를 선택해주세요." + 즉시 해제
# ---------------------------------------------------------------------------

def test_submit_button_is_not_disabled_for_missing_bank_account(client):
    html = _chat_html(client)
    assert 'const BANK_ACCOUNT_ERROR_MESSAGE = "계좌를 선택해주세요.";' in html
    # 계좌 미선택은 [주문 접수하기]를 disabled 로 막지 않는다 — 누르면 빨간 오류를 띄운다
    guard = _block(html, "function showBankAccountRequiredError() {", "function setBankAccountType(value) {")
    assert "disabled" not in guard
    assert "$(\"orderSubmit\").disabled = false;" in _block(html, "function renderCart() {", "function openDrawer() {")


def test_submit_order_blocks_without_bank_account_and_shows_red_message(client):
    html = _chat_html(client)
    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    assert 'const bankAccountType = payment === "bank_transfer" ? currentBankAccountType() : "";' in submit
    assert (
        'if (payment === "bank_transfer" && !bankAccountType) {\n'
        "      showBankAccountRequiredError();\n"
        "      return;\n"
        "    }" in submit
    )
    # 검증문이 이름·전화번호 입력 검증보다 먼저 — 계좌 미선택이면 바로 빨간 안내
    assert submit.index("showBankAccountRequiredError();") < submit.index('if (!name) { showFormError("주문자 이름을 입력해 주세요.");')
    # 주문 본문에 선택한 계좌를 함께 보낸다
    assert 'if (payment === "bank_transfer" && bankAccountType) payload.bank_account_type = bankAccountType;' in submit


def test_bank_account_error_is_red_outlined_scrolled_and_cleared_on_select(client):
    html = _chat_html(client)
    show = _block(html, "function showBankAccountRequiredError() {", "function setBankAccountType(value) {")
    assert "showFormError(BANK_ACCOUNT_ERROR_MESSAGE);" in show
    assert 'box.classList.add("needs-choice");' in show
    assert "box.scrollIntoView({ behavior: \"smooth\", block: \"center\" })" in show
    # CSS — 계좌 선택 상자 빨간 테두리 강조 (오류 문구는 기존 빨간 #formError)
    assert ".form-error { color: var(--red);" in html
    assert ".pay-info .account-choice-list.needs-choice { outline: 2.5px solid var(--red); outline-offset: 2px; }" in html
    assert ".pay-info .account-choice-list.needs-choice .account-choice { border-color: #fca5a5; }" in html

    setter = _block(html, "function setBankAccountType(value) {", "function resetBankAccountChoice() {")
    assert 'if (box) box.classList.remove("needs-choice");' in setter
    assert "if (selected) clearBankAccountError();" in setter
    assert 'btn.textContent = on ? "✓ 선택됨" : "선택";' in setter
    assert 'row.classList.toggle("active", row.getAttribute("data-account-type") === selected);' in setter
    assert 'btn.setAttribute("aria-pressed", on ? "true" : "false");' in setter

    clear = _block(html, "function clearBankAccountError() {", "function showBankAccountRequiredError() {")
    assert 'if (node && String(node.textContent || "").trim() === BANK_ACCOUNT_ERROR_MESSAGE) showFormError("");' in clear

    # 선택 버튼 클릭 → 즉시 setBankAccountType 으로 오류·강조 해제
    click = _block(html, 'document.querySelectorAll(".account-select-btn").forEach((btn) => {', "// 계좌번호 복사 버튼")
    assert 'setBankAccountType(btn.getAttribute("data-account-type") || "");' in click


def test_selecting_kr_opens_krw_preview_and_cash_or_reset_clears_choice(client):
    html = _chat_html(client)
    setter = _block(html, "function setBankAccountType(value) {", "function resetBankAccountChoice() {")
    # 한국계좌를 선택해도 원화 금액 상자는 저절로 펼쳐지지 않는다 — [🇰🇷 원화 금액 확인] 버튼을 눌러야 열린다.
    assert "toggleKrwCalc()" not in setter
    assert 'if (selected !== BANK_ACCOUNT_KR && krwCalc.active) {' in setter
    assert "hideKrwCalc();" in setter
    # 현금결제로 바꾸거나 장바구니를 비우거나 새 세션으로 초기화하면 선택을 비운다
    pay = _block(html, "function setPaymentMethod(value) {", "document.querySelectorAll(\".copy-btn\")")
    assert "if (isCash) resetBankAccountChoice();" in pay
    cart_empty = _block(html, "if (!cart.length) {", "$(\"orderSubmit\").disabled = false;")
    assert "resetBankAccountChoice();" in cart_empty
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "removeTransferGuideCard();" in reset


# ---------------------------------------------------------------------------
# 6. 주문 후 채팅창 입금 안내 카드 — vn: VietQR / kr: 네이버 환율
# ---------------------------------------------------------------------------

def test_post_order_vn_transfer_card_has_vietqr_and_copy_button(client):
    html = _chat_html(client)
    vn = _block(html, "function buildVietnamTransferCard(order) {", "// 🇰🇷 한국계좌(국민)")
    # 🏦 이모지는 카드 머리의 아이콘(tg-icon) 하나뿐 — 제목에는 넣지 않는다(🏦🏦 중복 방지)
    assert '"베트남계좌 (신한은행) 입금 안내"' in vn
    assert "🏦" not in vn   # 제목에 🏦 를 또 넣지 않는다(아이콘은 tg-icon 하나뿐)
    base = _block(html, "function buildTransferCardBase(title, order, type) {", "function appendTransferAccountRow(card, label, value) {")
    assert 'head.appendChild(el("span", "tg-icon", "🏦"));' in base
    assert "🏦🏦" not in html
    assert 'src="/shinhan-qr.jpg"' in vn   # VietQR 은 장바구니가 아니라 주문 후 채팅창 카드에서만 보인다
    assert "openPhotoModal(VIETQR_IMAGE_PATH, VIETQR_IMAGE_ALT)" in vn   # 누르면 크게 보기
    assert '"SHINHAN BANK " + VN_BANK_ACCOUNT_NUMBER' in vn
    assert "VN_BANK_ACCOUNT_HOLDER" in vn and 'const VN_BANK_ACCOUNT_HOLDER = "Ryu yeon wook";' in html
    assert '"총 " + fmtVnd(order.total_vnd) + " 입금하시면 됩니다."' in vn
    assert '"📋 계좌번호 복사"' in vn
    assert 'const VN_BANK_ACCOUNT_NUMBER = "700-027-731495";' in html
    assert 'const BANK_ACCOUNT_COPY_TOAST = "계좌번호가 복사되었어요!";' in html


def test_post_order_kr_transfer_card_uses_naver_rate_without_vietqr(client):
    html = _chat_html(client)
    kr = _block(html, "function buildKoreaTransferCard(order) {", "function renderKoreaTransferRateLoading() {")
    # 🏦 이모지는 카드 머리의 아이콘 하나뿐 — 제목에 🏦 를 또 넣지 않는다(🏦🏦 중복 방지)
    assert '"한국계좌 (국민은행) 입금 안내"' in kr
    assert "🏦" not in kr
    assert "shinhan-qr" not in kr and "VIETQR" not in kr and "<img" not in kr
    assert '"국민은행 " + KRW_ACCOUNT_NUMBER' in kr
    assert '"류연욱"' in kr
    assert '"📋 계좌 복사"' in kr and '"📋 금액 복사"' in kr

    result = _block(html, "function renderKoreaTransferRateResult(order, data) {", "function renderKoreaTransferRateError(order) {")
    assert '"입금 금액: " + rounded.toLocaleString("ko-KR") + "원"' in result
    assert '"원 (50원 단위 반올림)"' in result
    assert '" · 네이버 환율 100동 = "' in result
    assert "copyBtn.disabled = false;" in result

    error = _block(html, "function renderKoreaTransferRateError(order) {", "function loadKoreaTransferRate(order, seq) {")
    assert '"네이버 환율을 확인해 총 " + fmtVnd(vnd) + " 상당 원화로 입금해 주세요."' in error
    assert '"🔄 환율 다시 불러오기"' in error
    assert "copyBtn.disabled = true;" in error

    load = _block(html, "function loadKoreaTransferRate(order, seq) {", "// 🏦 주문 진행 카드·폴링·복원 때마다 호출")
    assert 'fetch(KRW_CALC_RATE_PATH + "?vnd=" + encodeURIComponent(String(totalVnd)), fetchOptions)' in load
    assert "setTimeout(() => controller.abort(), KRW_CALC_TIMEOUT_MS)" in load
    assert 'if (seq !== transferGuide.fxSeq) return;' in load


def test_transfer_card_is_single_and_keyed_by_order_id_and_account_type(client):
    html = _chat_html(client)
    key_fn = _block(html, "function transferGuideKey(order) {", "function removeTransferGuideCard() {")
    assert 'if (String(order.payment_method || "") !== "bank_transfer") return "";' in key_fn
    assert "if (type !== BANK_ACCOUNT_VN && type !== BANK_ACCOUNT_KR) return \"\";" in key_fn
    assert 'if (status === "completed" || status === "cancelled") return "";' in key_fn
    assert 'return String(order.order_id || "") + "|" + type + "|" + String(Number(order.total_vnd || 0));' in key_fn

    sync = _block(html, "function syncTransferGuideCard(order) {", "// ---- ⏱️ 주문 후 3초 주문 취소 유예")
    assert 'if (transferGuide.key === key && $("transferGuideCard")) return;' in sync
    assert "mountTransferGuideCard(card);" in sync
    assert "if (type === BANK_ACCOUNT_KR) loadKoreaTransferRate(order, transferGuide.fxSeq);" in sync
    assert "scrollToTransferGuideCard(true);" in sync

    mount = _block(html, "function mountTransferGuideCard(card) {", "function scrollToTransferGuideCard(smooth) {")
    # 2026-12-24 — 입금 안내 카드는 '주문접수 안내' 말풍선 바로 아래(insertBefore(anchor.nextSibling))에 고정한다.
    #   진행 상태 카드는 안내 말풍선 바로 위, 입금 안내 밑으로 이후 채팅(준비중·배달 출발·손님 메시지)이 쌓인다.
    assert "placeTransferGuideCard(card);" in mount
    anchor = _block(html, "function transferGuideAnchor() {", "function placeTransferGuideCard(card) {")
    assert "const notice = findLastOrderNoticeRow();" in anchor
    assert 'const trackerCard = $("tracker");' in anchor
    place = _block(html, "function placeTransferGuideCard(card) {", "function mountTransferGuideCard(card) {")
    assert "list.insertBefore(card, anchor.nextSibling);" in place
    assert "list.appendChild(card);" in place

    # 주문 접수 직후 startTracker(order) → renderTracker → syncTransferGuideCard 로 즉시 붙고,
    # 완료/취소/404/새 세션 정리에서 카드를 정리한다
    submit = _block(html, "async function submitOrder() {", "// ➕ 약 추가 모드 접수")
    assert "startTracker(data.order_id, data.order_token, data.order);" in submit
    render = _block(html, "function renderTracker() {", "const times = {};")
    assert "syncTransferGuideCard(order);" in render
    stop = _block(html, "function stopTracker(clearSaved) {", "// '약 추가' — 인라인 진행 상태 카드는")
    assert "removeTransferGuideCard();" in stop
    not_found = _block(html, "function handleOrderNotFound(orderId) {", "async function pollOrder() {")
    assert "removeTransferGuideCard();" in not_found


# ---------------------------------------------------------------------------
# 6-b. 장바구니 원화 금액 확인 단순화 · 복사 버튼은 채팅창 카드에만
# ---------------------------------------------------------------------------

def test_cart_krw_box_starts_collapsed_and_toggles_with_krw_check_button(client):
    html = _chat_html(client)
    bank = _drawer_bank_block(html)
    # 버튼 문구는 "🇰🇷 원화 금액 확인", 상자는 처음에 접혀 있다(hidden, aria-expanded=false)
    assert '>🇰🇷 원화 금액 확인</button>' in bank
    assert "한국계좌 입금 (원화 계산)" not in bank
    assert 'id="krwCalcBtn" class="krw-calc-btn" aria-expanded="false" aria-controls="krwCalcBox"' in bank
    assert 'id="krwCalcBox" class="krw-calc-box hidden"' in bank

    toggle = _block(html, "function toggleKrwCalc() {", "const krwCalcBtnEl = $")
    assert 'if (krwCalc.active) { hideKrwCalc(); return; }' in toggle
    assert "refreshKrwCalc();" in toggle
    assert 'if (krwCalcBtnEl) krwCalcBtnEl.addEventListener("click", toggleKrwCalc);' in html


def test_cart_krw_panel_has_amount_only_and_no_copy_buttons(client):
    html = _chat_html(client)
    bank = _drawer_bank_block(html)
    # 장바구니 안에는 계좌 복사·금액 복사 버튼이 없다
    assert "계좌 복사" not in bank
    assert "금액 복사" not in bank
    assert "krw-copy-btn" not in bank
    # 장바구니 입금 안내 문구는 아래 한 줄만 남는다 (박스 안 중복 문구 제거)
    assert bank.count("입금 후 캡처본을 채팅으로 보내 주세요") == 1

    result = _block(html, "function renderKrwCalcResult(data) {", "function refreshKrwCalc() {")
    assert '"입금 금액: " + rounded.toLocaleString("ko-KR") + "원"' in result
    assert '"총 " + vnd.toLocaleString("ko-KR") + "동 · 네이버 환율 100동 = " + rate100.toFixed(2) + "원 (50원 단위 반올림)"' in result
    assert "stale" in result and "feeIsKnown" in result
    # 박스 안에 계좌번호·복사 버튼·캡쳐본 문구를 다시 넣지 않는다
    assert "KRW_ACCOUNT_NUMBER" not in result
    assert "krw-account" not in result
    assert "krw-actions" not in result
    assert "계좌 복사" not in result and "금액 복사" not in result
    assert "입금 후 캡쳐본을 채팅으로 보내 주세요" not in result
    assert "krw-foot" not in result


def test_chat_kr_payment_card_keeps_both_copy_buttons_on_render_and_restore(client):
    html = _chat_html(client)
    kr = _block(html, "function buildKoreaTransferCard(order) {", "function renderKoreaTransferRateLoading() {")
    # 계좌 복사(계좌번호 KRW_ACCOUNT_NUMBER) · 금액 복사(원화 숫자) 둘 다 카드 안에 있다
    assert 'makeTransferCopyButton("📋 계좌 복사", KRW_ACCOUNT_NUMBER)' in kr
    assert 'el("button", "tg-copy-btn", "📋 금액 복사")' in kr
    assert 'copyAndToast(amount, "입금 금액이 복사되었어요! · " + Number(amount).toLocaleString("ko-KR") + "원"' in kr
    assert 'card.appendChild(el("div", "tg-foot", "입금 후 캡쳐본을 채팅으로 보내 주세요"));' in kr
    # 환율 로딩 전에는 금액 복사 비활성화, 로딩 성공 시 활성화 — 복원(새 카드 생성) 뒤에도 같은 흐름으로 되살아난다
    assert "copyAmount.disabled = true;" in kr
    result = _block(html, "function renderKoreaTransferRateResult(order, data) {", "function renderKoreaTransferRateError(order) {")
    assert 'const copyBtn = $("transferCopyAmountBtn");' in result
    assert "if (copyBtn) copyBtn.disabled = false;" in result
    error = _block(html, "function renderKoreaTransferRateError(order) {", "function loadKoreaTransferRate(order, seq) {")
    assert "if (copyBtn) copyBtn.disabled = true;" in error
    # 같은 주문·계좌·금액이면 폴링 때 카드를 다시 그리지 않아 버튼·상태가 유지된다
    sync = _block(html, "function syncTransferGuideCard(order) {", "// ---- ⏱️ 주문 후 3초 주문 취소 유예")
    assert 'if (transferGuide.key === key && $("transferGuideCard")) return;' in sync
    assert "if (type === BANK_ACCOUNT_KR) loadKoreaTransferRate(order, transferGuide.fxSeq);" in sync
    # 세션 초기화·복원 시 카드가 새로 만들어져도 두 복사 버튼이 들어간 buildKoreaTransferCard 를 다시 쓴다
    reset = _block(html, "function resetToFreshSession(opts) {", "// 이 브라우저에 진행 중 주문 추적 정보")
    assert "removeTransferGuideCard();" in reset


# ---------------------------------------------------------------------------
# 7. /admin 주문 카드 계좌 선택 라벨
# ---------------------------------------------------------------------------

def test_admin_card_shows_bank_account_choice_label(client):
    html = _admin_html(client)
    fn = _block(html, "function bankAccountChoiceLabel(order) {", "// 서버가 memo 맨 앞에 넣은 [수령: ...]")
    assert 'if (!order || order.payment_method !== "bank_transfer") return "";' in fn
    assert 'if (type === "vn") return "계좌이체 · 베트남계좌(신한)";' in fn
    assert 'if (type === "kr") return "계좌이체 · 한국계좌(국민)";' in fn
    card = _block(html, "function buildOrderCard(order", "const noteBody = stripHandoffNotePrefix(order.note);")
    assert 'addKv("결제", document.createTextNode(bankAccountChoiceLabel(order) || order.payment_label || order.payment_method || "-"));' in card
    # 공유 텍스트에도 같은 라벨
    assert 'lines.push("💳 결제수단: " + (bankAccountChoiceLabel(order) || order.payment_label || order.payment_method || "-"));' in html


# ---------------------------------------------------------------------------
# 8. 인라인 JS esprima 문법 검사
# ---------------------------------------------------------------------------

def test_inline_js_parses_with_esprima_chat_and_admin(client):
    esprima = pytest.importorskip("esprima")
    for path in ("/chat", "/admin"):
        html = client.get(path).text
        scripts = _inline_scripts(html)
        assert scripts, path
        for src in scripts:
            if src.strip():
                esprima.parseScript(src)
