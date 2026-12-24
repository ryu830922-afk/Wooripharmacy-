# -*- coding: utf-8 -*-
"""🏥 빠른질문 '병원 안내' — 7군 병원 3곳 안내 사진을 AI 호출 없이 바로 띄운다.

연욱님 요청(2026-12-24):
"빠른질문 병원안내 넣어주고 7군 삼성하늘병원 문구 클릭시 사진 띄워주고,"
"이어서 7군 서울바른병원 문구클릭시 사진띄워줘"
"이어서 7군 참사랑병원 문구 클릭시 사진 띄워줘"

검증:
- 정적 라우트 /images/{filename} — samsung-sky-clinic.jpg · seoul-barun-clinic.jpg · cham-sarang-clinic.jpg 를
  200 OK · image/jpeg · web/images 파일과 바이트 동일하게 제공하고, 허용 목록 밖 파일명·경로 이동은 404.
- web/chat.html 하단 빠른질문 칩에 '병원 안내' 가 기존 2개 칩(영업 및 배달시간 · 배달받을 장소 배달료 확인)과
  함께 항상 표시된다(/api/shop 목록과 무관하게 renderQuickReplies 가 뒤에 붙인다).
- '병원 안내' 를 누르면 /api/chat 호출 없이 즉시 말풍선을 띄우고,
  7군 삼성하늘병원 · 7군 서울바른병원 · 7군 참사랑병원 버튼을 보여 준다.
- 병원 버튼을 누르면 #photoModal 이 해당 /images/...jpg 를 크게 연다(닫기 버튼·배경 탭·Esc 로 닫힘).
- 세션 복원(재접속) 때도 같은 말풍선 문구를 보고 병원 버튼이 다시 붙는다.
- 인라인 JS esprima 문법 검사 통과.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

HOSPITALS = [
    ("7군 삼성하늘병원", "samsung-sky-clinic.jpg", "/images/samsung-sky-clinic.jpg"),
    ("7군 서울바른병원", "seoul-barun-clinic.jpg", "/images/seoul-barun-clinic.jpg"),
    ("7군 참사랑병원", "cham-sarang-clinic.jpg", "/images/cham-sarang-clinic.jpg"),
]


def _chat_html(client) -> str:
    resp = client.get("/chat")
    assert resp.status_code == 200
    return resp.text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


# ---------------------------------------------------------------------------
# 1. 정적 이미지 라우트 — 200 OK · image/jpeg · 파일과 바이트 동일
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label,filename,route", HOSPITALS)
def test_hospital_flyer_route_serves_jpeg_bytes(client, label, filename, route):
    path = WEB / "images" / filename
    assert path.is_file(), f"web/images/{filename} 가 없다"
    raw = path.read_bytes()
    assert raw[:2] == b"\xff\xd8", f"{filename} 이 JPEG 가 아니다"
    assert len(raw) > 50_000

    resp = client.get(route)
    assert resp.status_code == 200
    assert resp.headers.get("content-type", "").split(";")[0].strip() == "image/jpeg"
    assert resp.content == raw
    assert "max-age=" in resp.headers.get("cache-control", "")


def test_hospital_image_route_rejects_unknown_and_traversal(client):
    for bad in ("unknown-clinic.jpg", "..%2Fserver.py", "shinhan-qr.jpg", "samsung-sky-clinic.png"):
        resp = client.get(f"/images/{bad}")
        assert resp.status_code == 404, bad
        if resp.headers.get("content-type", "").startswith("application/json"):
            assert resp.json().get("ok") is False


def test_server_allowlist_contains_all_three_flyers():
    src = (ROOT / "server.py").read_text(encoding="utf-8")
    start = src.index("HOSPITAL_GUIDE_IMAGES = (")
    block = src[start:src.index("\n)", start)]
    for _label, filename, _route in HOSPITALS:
        assert f'"{filename}"' in block
    assert '@mcp.custom_route("/images/{filename}", methods=["GET"])' in src


# ---------------------------------------------------------------------------
# 2. 빠른질문 칩 — 기존 2개 그대로 + '병원 안내' 항상 함께 표시
# ---------------------------------------------------------------------------

def test_quick_chips_keep_existing_two_and_always_add_hospital_guide(client):
    html = _chat_html(client)
    # 기존 기본 2개 버튼 문구·순서는 그대로 (기존 테스트·동작 보존)
    assert 'const DEFAULT_QUICK_REPLIES = ["영업 및 배달시간", "배달받을 장소 배달료 확인"];' in html
    assert 'const HOSPITAL_GUIDE_CHIP = "병원 안내";' in html

    render = _block(html, "function renderQuickReplies(list) {", "function shopHoursLabel(")
    # /api/shop 이 준 목록이 무엇이든(기본 2개·사장님 설정) '병원 안내' 를 빠뜨리지 않고 뒤에 붙인다
    assert "const finalList = items.length ? items.slice() : DEFAULT_QUICK_REPLIES.slice();" in render
    assert "if (!finalList.includes(HOSPITAL_GUIDE_CHIP)) finalList.push(HOSPITAL_GUIDE_CHIP);" in render
    assert render.index("finalList.push(HOSPITAL_GUIDE_CHIP)") < render.index("finalList.forEach")
    # 칩은 기존과 같은 .chip 버튼으로 렌더링되고, 누르면 quickReply 로 sendMessage 에 들어간다
    assert 'btn.className = "chip";' in render
    assert 'sendMessage(chip.textContent, { quickReply: true });' in html
    # 하단 빠른질문 영역은 그대로
    assert '<div id="quickChips" class="chips" aria-label="추천 질문"></div>' in html


def test_quick_chip_css_wraps_on_narrow_screens(client):
    html = _chat_html(client)
    chips_css = _block(html, ".chips {", ".chip {")
    assert "flex-wrap: wrap;" in chips_css
    assert "display: flex;" in chips_css


# ---------------------------------------------------------------------------
# 3. '병원 안내' — AI API 호출 없이 즉시 응답 + 병원 3곳 버튼
# ---------------------------------------------------------------------------

def test_hospital_guide_items_list_all_three_clinics(client):
    html = _chat_html(client)
    block = _block(html, "const HOSPITAL_GUIDE_ITEMS = [", "const MAX_QUICK_REPLIES = 8;")
    # 순서: 삼성하늘병원 → 서울바른병원 → 참사랑병원
    pos = [block.index(f'label: "{label}"') for label, _f, _r in HOSPITALS]
    assert pos == sorted(pos)
    for _label, _filename, route in HOSPITALS:
        assert f'image: "{route}"' in block
    # 병원별 한 줄 설명
    assert "푸미흥점 · 클릭하시면 진료시간·진료과목 안내 사진이 열려요!" in block
    for word in ("소아청소년과", "내과", "피부과", "이비인후과", "재활의학과", "화요일 휴진"):
        assert word in block


def test_hospital_guide_is_handled_without_calling_chat_api(client):
    html = _chat_html(client)
    # 메시지 판별 — '병원 안내' 띄어쓰기 무관
    fn = _block(html, "function isHospitalGuideMessage(text) {", "// 🏥 '병원 안내'를 누르면")
    assert '.replace(/\\s+/g, "")' in fn
    assert 'compact === "병원안내"' in fn

    # sendMessage 안에서 /api/chat fetch 보다 먼저 가로채 바로 안내를 띄운다
    send = _block(html, "async function sendMessage(text, options) {", 'fetch("/api/chat"')
    assert "if (!photo && isHospitalGuideMessage(message)) { openHospitalGuidePrompt(message); return; }" in send
    assert send.index("openHospitalGuidePrompt(message); return;") < send.index("sending = true;")

    # 즉시 안내 함수 — Claude API 호출(fetch) 없이 말풍선·세션 기록·스크롤만 한다
    prompt = _block(html, "function openHospitalGuidePrompt(message) {", "// '약국 직원상담' 버튼/입력")
    assert "fetch(" not in prompt
    assert 'addMessage("user", message);' in prompt
    assert 'addMessage("assistant", HOSPITAL_GUIDE_INTRO);' in prompt
    assert 'history.push({ role: "assistant", content: HOSPITAL_GUIDE_INTRO });' in prompt
    assert "recordLocalSessionMessages([" in prompt
    assert "scrollToBottom(true);" in prompt


def test_hospital_buttons_open_photo_modal_with_flyer(client):
    html = _chat_html(client)
    attacher = _block(html, "function attachHospitalGuideButtons(body) {", "  // ---- ")
    assert 'wrap.setAttribute("role", "group");' in attacher
    assert 'el("span", "hospital-guide-name", "🏥 " + h.label)' in attacher
    assert "openPhotoModal(h.image, h.alt);" in attacher

    # 말풍선을 그릴 때(복원·폴링 포함) 병원 안내 문구면 버튼을 다시 붙인다
    add = _block(html, "function addMessage(role, text, products, notice, feeButton, severeButton) {", "function buildProductCard(p) {")
    assert 'if (role === "assistant" && String(text || "").indexOf(HOSPITAL_GUIDE_INTRO) >= 0) {' in add
    assert "attachHospitalGuideButtons(body);" in add

    # 사진 모달 — 첨부 사진(data:)뿐 아니라 우리 사이트 안내 사진(/images/….jpg)도 연다
    modal_fn = _block(html, "function isAllowedPhotoModalUrl(url) {", "  // 사용자 말풍선 안에 첨부 사진 썸네일 표시")
    assert "/^data:image\\//i.test(url)" in modal_fn
    assert "$(\"photoModalImg\").src = url;" in modal_fn
    assert '$("photoModal").classList.remove("hidden");' in modal_fn
    assert "function closePhotoModal() {" in modal_fn
    assert '$("photoModal").classList.add("hidden");' in modal_fn

    # 모달 요소·닫기 버튼·배경 탭 닫기·Esc 닫기 그대로 존재
    assert '<div id="photoModal" class="photo-modal hidden"' in html
    assert '<img id="photoModalImg"' in html
    assert 'id="photoModalClose"' in html
    assert '$("photoModalClose").addEventListener("click", closePhotoModal);' in html
    assert '$("photoModal").addEventListener("click", (ev) => { if (ev.target === $("photoModal")) closePhotoModal(); });' in html
    assert "else if (!$(\"photoModal\").classList.contains(\"hidden\")) closePhotoModal();" in html
    # 확대·축소 제스처 허용
    assert "touch-action: pinch-zoom;" in html


def test_hospital_guide_button_style_exists(client):
    html = _chat_html(client)
    assert ".hospital-guide-list { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }" in html
    css = _block(html, ".hospital-guide-btn {", ".hospital-guide-btn:active")
    assert "width: 100%;" in css
    assert "text-align: left;" in css


# ---------------------------------------------------------------------------
# 4. 인라인 JS 문법 검사 (esprima)
# ---------------------------------------------------------------------------

def _inline_scripts(html: str) -> list[str]:
    return re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)


def test_chat_inline_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    html = _chat_html(client)
    scripts = _inline_scripts(html)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
