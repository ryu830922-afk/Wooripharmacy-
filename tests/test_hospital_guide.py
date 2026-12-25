# -*- coding: utf-8 -*-
"""🏥 빠른질문 '병원 안내' — 7군·2군 병원 9곳 안내 사진을 AI 호출 없이 바로 띄운다.

연욱님 요청(2026-12-24):
"빠른질문 병원안내 넣어주고 7군 삼성하늘병원 문구 클릭시 사진 띄워주고,"
"이어서 7군 서울바른병원 문구클릭시 사진띄워줘"
"이어서 7군 참사랑병원 문구 클릭시 사진 띄워줘"
"이어서 7군 이안한방병원 문구 클릭시 사진 나오게해줘 삼성하늘병원, 서울바른병원,이안한방병원 병원이름은
 글자크기 한단계 키워주고 진하게 검은색으로 해줘"
"7군 삼성하늘병원은 두군데야 처음보낸 삼성하늘병원 푸미흥점이라고 적어주고 바로 밑에 7군 삼성하늘병원
 미드타운점 추가해주고 문구 클릭시 사진 띄워줘"
"이어서 7군 온유클리닉 문구 클릭시 사진 띄워줘"
"이어서 7군 에이스피부과 문구 클릭시 사진 띄워줘"
"이어서 7군 삼성하늘병원 미드타운 밑에 2군 삼성하늘병원 타오디엔점 문구 넣어주고 클릭시 사진띄워줘"
"이어서 2군 김안과다솜병원 문구 클릭시 사진 띄워줘 그리고 문구 클릭하면 병원에 전화해서 영업확인 및 문의 해주시길 바랍니다 이거 안내해줘"

연욱님 요청(2026-12-24, 이어서 · /chat 병원 안내 말풍선 사진 전송):
"2,7군 한인병원 안내입니다 아래 병원 이름 클릭시 진료시간, 진료과목 안내 사진이 확인하실수 있습니다
 병원별로 일부 변경된 정보가 있을수 있으니 병원에 관한 궁금한 사항은 병원에 직접 문의해주시길 바랍니다
 이렇게 적어주고, 사진 클릭시 병원에 문의해주시길 바랍니다 문구뜨게하는거는 빼줘"

검증:
- 정적 라우트 /images/{filename} — samsung-sky-clinic.jpg · samsung-sky-midtown-clinic.jpg ·
  seoul-barun-clinic.jpg · cham-sarang-clinic.jpg · lian-oriental-clinic.jpg · on-you-clinic.jpg · ace-dermatology-clinic.jpg · samsung-sky-thaodien-clinic.jpg · kim-eye-dasom-clinic.jpg 를
  200 OK · image/jpeg · web/images 파일과 바이트 동일하게 제공하고, 허용 목록 밖 파일명·경로 이동은 404.
- web/chat.html 하단 빠른질문 칩에 '병원 안내' 가 기존 2개 칩(영업 및 배달시간 · 배달받을 장소 배달료 확인)과
  함께 항상 표시된다(/api/shop 목록과 무관하게 renderQuickReplies 가 뒤에 붙인다).
- '병원 안내' 를 누르면 /api/chat 호출 없이 즉시 말풍선을 띄우고, 9개 병원 버튼을 정확한 순서로 보여 준다:
  7군 삼성하늘병원 푸미흥점 · 7군 삼성하늘병원 미드타운점 · 2군 삼성하늘병원 타오디엔점 · 7군 서울바른병원 · 7군 참사랑병원 ·
  7군 이안한방병원 · 7군 온유클리닉 · 7군 에이스피부과 · 2군 김안과다솜병원.
- 말풍선 안내 문구(HOSPITAL_GUIDE_INTRO)는 두 줄짜리 새 문구로 바뀐다 —
  "🏥 2,7군 한인병원 안내입니다 아래 병원 이름 클릭시 진료시간, 진료과목 안내 사진이 확인하실수 있습니다\n병원별로 일부 변경된 정보가 있을수 있으니 병원에 관한 궁금한 사항은 병원에 직접 문의해주시길 바랍니다"
  (예전 문구 "🏥 7군 병원 안내예요..." · 사진 아래 '병원에 전화해서 영업확인 및 문의' 안내 상자 HOSPITAL_CALL_NOTICE 는 완전히 제거).
- 병원 버튼을 누르면 #photoModal 이 해당 /images/...jpg 를 안내 상자 없이 크게 연다
  (max-height 86dvh · touch-action: pinch-zoom 유지 · 닫기 버튼·배경 탭·Esc 로 닫힘).
- 병원 이름(.hospital-guide-name)은 9개 버튼 공통으로 한 단계 큰 글씨(17px) · 굵게(font-weight 800) ·
  진한 검은색(#111111)으로 표시된다.
- 세션 복원(재접속) 때도 새 문구('병원 안내입니다') 또는 예전 문구('병원 안내예요')를 보고 병원 버튼이 다시 붙는다.
- 인라인 JS esprima 문법 검사 통과.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

HOSPITALS = [
    ("7군 삼성하늘병원 푸미흥점", "samsung-sky-clinic.jpg", "/images/samsung-sky-clinic.jpg"),
    ("7군 삼성하늘병원 미드타운점", "samsung-sky-midtown-clinic.jpg", "/images/samsung-sky-midtown-clinic.jpg"),
    ("2군 삼성하늘병원 타오디엔점", "samsung-sky-thaodien-clinic.jpg", "/images/samsung-sky-thaodien-clinic.jpg"),
    ("7군 서울바른병원", "seoul-barun-clinic.jpg", "/images/seoul-barun-clinic.jpg"),
    ("7군 참사랑병원", "cham-sarang-clinic.jpg", "/images/cham-sarang-clinic.jpg"),
    ("7군 이안한방병원", "lian-oriental-clinic.jpg", "/images/lian-oriental-clinic.jpg"),
    ("7군 온유클리닉", "on-you-clinic.jpg", "/images/on-you-clinic.jpg"),
    ("7군 에이스피부과", "ace-dermatology-clinic.jpg", "/images/ace-dermatology-clinic.jpg"),
    ("2군 김안과다솜병원", "kim-eye-dasom-clinic.jpg", "/images/kim-eye-dasom-clinic.jpg"),
]


def _chat_html(client) -> str:
    resp = client.get("/chat")
    assert resp.status_code == 200
    return resp.text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def block_items(html: str) -> str:
    return _block(html, "const HOSPITAL_GUIDE_ITEMS = [", "const MAX_QUICK_REPLIES = 8;")


# ---------------------------------------------------------------------------
# 1. 정적 이미지 라우트 — 200 OK · image/jpeg · 파일과 바이트 동일
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label,filename,route", HOSPITALS)
def test_hospital_flyer_route_serves_jpeg_bytes(client, label, filename, route):
    path = WEB / "images" / filename
    assert path.is_file(), f"web/images/{filename} 가 없다"
    raw = path.read_bytes()
    assert raw[:2] == b"\xff\xd8", f"{filename} 이 JPEG 가 아니다"
    # 실제 안내 사진 크기 (온유클리닉 안내 사진은 46KB — 나머지는 70~265KB)
    assert len(raw) > 20_000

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


def test_server_allowlist_contains_all_nine_flyers():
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
# 3. '병원 안내' — AI API 호출 없이 즉시 응답 + 병원 9곳 버튼
# ---------------------------------------------------------------------------

def test_hospital_guide_items_list_all_nine_clinics(client):
    html = _chat_html(client)
    block = _block(html, "const HOSPITAL_GUIDE_ITEMS = [", "const MAX_QUICK_REPLIES = 8;")
    # 순서: 삼성하늘 푸미흥점 → 삼성하늘 미드타운점 → 삼성하늘 타오디엔점 → 서울바른병원 → 참사랑병원 → 이안한방병원 → 온유클리닉 → 에이스피부과 → 김안과다솜병원
    pos = [block.index(f'label: "{label}"') for label, _f, _r in HOSPITALS]
    assert pos == sorted(pos)
    labels = re.findall(r'label: "([^"]+)"', block)
    assert labels == [
        "7군 삼성하늘병원 푸미흥점",
        "7군 삼성하늘병원 미드타운점",
        "2군 삼성하늘병원 타오디엔점",
        "7군 서울바른병원",
        "7군 참사랑병원",
        "7군 이안한방병원",
        "7군 온유클리닉",
        "7군 에이스피부과",
        "2군 김안과다솜병원",
    ]
    assert labels == [label for label, _f, _r in HOSPITALS]
    assert len(labels) == 9
    # label 과 image 가 한 묶음씩 정확히 대응한다 (항목별 순서 고정)
    pairs = re.findall(r'label: "([^"]+)",\s*subtitle: "[^"]*",\s*image: "([^"]+)"', block)
    assert pairs == [(label, route) for label, _f, route in HOSPITALS]
    for _label, _filename, route in HOSPITALS:
        assert f'image: "{route}"' in block
    # 병원별 아랫줄 설명
    assert 'subtitle: "클릭하시면 진료시간·진료과목 안내 사진이 열려요!"' in block
    assert 'subtitle: "가정의학과·소아청소년과 · 과별 진료시간 안내 사진이 열려요!"' in block
    assert 'subtitle: "미드타운 M5 · 월~토 09:00~19:00 · 매주 수요일 휴진"' in block
    for word in ("소아청소년과", "내과", "피부과", "이비인후과", "재활의학과", "화요일 휴진"):
        assert word in block
    # 미드타운점·이안한방병원 — 아랫줄 설명·사진·대체 텍스트
    assert 'alt: "삼성하늘병원 미드타운점 과별 진료시간 안내"' in block
    assert 'alt: "7군 이안한방병원 진료 안내"' in block
    # 온유클리닉 — 아랫줄 설명·사진·대체 텍스트 (flyer: 월·화·목·금 09:30~17:00, 수·토·일 휴진)
    assert 'subtitle: "월·화·목·금 09:30~17:00 · 수·토·일 휴진"' in block
    assert 'image: "/images/on-you-clinic.jpg"' in block
    assert 'alt: "7군 온유클리닉 진료 안내"' in block
    # 에이스피부과 — 아랫줄 설명·사진·대체 텍스트 (flyer: 최창민 원장, 186 Ha Huy Tap, district 7)
    assert 'subtitle: "최창민 원장 · 한국피부과 전문의 · 리버파크 우리은행 대각선"' in block
    assert 'image: "/images/ace-dermatology-clinic.jpg"' in block
    assert 'alt: "7군 에이스피부과 진료 안내"' in block
    # 삼성하늘병원 타오디엔점 — 미드타운점 바로 밑(3번째), 아랫줄 설명·사진·대체 텍스트
    assert 'subtitle: "가정의학과·정신건강의학과 · 일요일 휴진"' in block
    assert 'image: "/images/samsung-sky-thaodien-clinic.jpg"' in block
    assert 'alt: "삼성하늘병원 타오디엔점 과별 진료시간 안내"' in block
    # 김안과다솜병원 (2군) — 아랫줄 설명·사진·대체 텍스트 (flyer: T. 028.5412.0560 · M. 076.695.3937)
    assert 'subtitle: "안과·일반과 등 다과 진료 · 028.5412.0560"' in block
    assert 'image: "/images/kim-eye-dasom-clinic.jpg"' in block
    assert 'alt: "2군 김안과다솜병원 진료 안내"' in block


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
    assert "HOSPITAL_CALL_NOTICE" not in attacher

    # 말풍선을 그릴 때(복원·폴링 포함) 병원 안내 문구면 버튼을 다시 붙인다
    add = _block(html, "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {", "function buildProductCard(p) {")
    assert 'if (role === "assistant" && isHospitalGuideIntroText(text)) {' in add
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


def test_hospital_guide_name_css_larger_bold_dark_black(client):
    """병원 이름(9개 버튼 공통 .hospital-guide-name) — 한 단계 큰 글씨(17px) · 굵게(800) · 진한 검은색(#111111)."""
    html = _chat_html(client)
    name_css = _block(html, ".hospital-guide-name {", "}")
    assert "display: block;" in name_css

    size = re.search(r"font-size:\s*([0-9.]+)px", name_css)
    assert size, name_css
    assert float(size.group(1)) >= 16, f"병원 이름 글씨가 충분히 크지 않다: {name_css}"
    assert float(size.group(1)) > 14, "기존 14px 보다 한 단계 커야 한다"

    weight = re.search(r"font-weight:\s*([0-9]+)", name_css)
    assert weight and int(weight.group(1)) >= 800, name_css
    assert "font-weight: 800;" in name_css

    color = re.search(r"color:\s*(#[0-9a-fA-F]{3,6})", name_css)
    assert color, name_css
    assert color.group(1).lower() in ("#111", "#111111", "#000", "#000000"), name_css

    # 이름 span 은 이 클래스를 쓰고, 9개 버튼 모두 같은 .hospital-guide-btn/.hospital-guide-name 을 쓴다
    # (개별 버튼에 다른 인라인 style 로 글자색·크기를 덮어쓰지 않는다 → 아홉 버튼 모두 동일 스타일)
    assert 'el("span", "hospital-guide-name", "🏥 " + h.label)' in html
    attacher = _block(html, "function attachHospitalGuideButtons(body) {", "  // ---- ")
    assert "style." not in attacher and "setAttribute(\"style\"" not in attacher
    assert len(re.findall(r'label: "(?:7군|2군) ', block_items(html))) == 9


# ---------------------------------------------------------------------------
# 4. 새 안내 문구(두 줄) · 사진 모달 안내 상자 제거 · 세션 복원 버튼 매칭
# ---------------------------------------------------------------------------

HOSPITAL_GUIDE_INTRO_JS = (
    'const HOSPITAL_GUIDE_INTRO = "🏥 2,7군 한인병원 안내입니다 아래 병원 이름 클릭시 진료시간, 진료과목 안내 사진이 확인하실수 있습니다'
    '\\n병원별로 일부 변경된 정보가 있을수 있으니 병원에 관한 궁금한 사항은 병원에 직접 문의해주시길 바랍니다";'
)


def test_hospital_guide_intro_uses_new_two_line_wording(client):
    html = _chat_html(client)
    # 요청받은 새 두 줄 문구 그대로 — 줄바꿈은 JS 문자열 안의 \n 이스케이프
    assert HOSPITAL_GUIDE_INTRO_JS in html
    line = [l for l in html.splitlines() if "const HOSPITAL_GUIDE_INTRO" in l][0]
    assert "\\n" in line
    # 두 문장 모두 말풍선에 남는다 (사진과 다른 정보가 있을 수 있으니 병원에 직접 문의)
    assert "2,7군 한인병원 안내입니다" in line
    assert "아래 병원 이름 클릭시 진료시간, 진료과목 안내 사진이 확인하실수 있습니다" in line
    assert "병원별로 일부 변경된 정보가 있을수 있으니 병원에 관한 궁금한 사항은 병원에 직접 문의해주시길 바랍니다" in line
    # 예전 문구·전화 확인 안내 상자 문구는 완전히 사라진다
    assert "7군 병원 안내예요" not in html
    assert "병원에 전화해서 영업확인" not in html
    assert "HOSPITAL_CALL_NOTICE" not in html
    # 새 문구로도 /api/chat 호출 없이 즉시 말풍선을 띄운다
    prompt = _block(html, "function openHospitalGuidePrompt(message) {", "// '약국 직원상담' 버튼/입력")
    assert 'addMessage("assistant", HOSPITAL_GUIDE_INTRO);' in prompt
    assert 'history.push({ role: "assistant", content: HOSPITAL_GUIDE_INTRO });' in prompt


def test_photo_modal_has_no_hospital_call_notice_box(client):
    html = _chat_html(client)
    # 안내 상자 요소·래퍼·CSS·상수 완전 제거
    assert "photoModalNotice" not in html
    assert "photoModalBody" not in html
    assert "photo-notice" not in html
    assert "HOSPITAL_CALL_NOTICE" not in html
    # #photoModal 안에는 사진과 닫기 버튼만 있다 (사진만 깔끔하게 크게)
    modal = _block(html, '<div id="photoModal"', '<!-- 📍 지도에서 배달 위치 찍기')
    assert '<div id="photoModal" class="photo-modal hidden"' in modal
    assert modal.index('id="photoModalImg"') < modal.index('id="photoModalClose"')
    assert modal.count("<img") == 1
    assert modal.count("<div") == 1
    assert 'role="note"' not in modal
    # 사진 최대 높이 86dvh 복원 · 확대·축소 제스처 유지
    img_css = _block(html, ".photo-modal img {", "}")
    assert "max-height: 86dvh;" in img_css
    assert "touch-action: pinch-zoom;" in img_css


def test_open_photo_modal_takes_only_url_and_alt_no_notice_argument(client):
    html = _chat_html(client)
    fn = _block(html, "function openPhotoModal(dataUrl, altText) {", "function closePhotoModal() {")
    assert "notice" not in fn.lower()
    assert 'const url = String(dataUrl || "");' in fn
    assert '$("photoModalImg").src = url;' in fn
    assert '$("photoModal").classList.remove("hidden");' in fn
    close = _block(html, "function closePhotoModal() {", "function isHospitalGuideIntroText(text) {")
    assert "notice" not in close.lower()
    assert '$("photoModal").classList.add("hidden");' in close
    # 병원 버튼(9곳 모두 같은 핸들러)은 사진 주소·대체 텍스트만 넘긴다
    attacher = _block(html, "function attachHospitalGuideButtons(body) {", "  // 사용자 말풍선 안에 첨부 사진 썸네일 표시")
    assert "openPhotoModal(h.image, h.alt);" in attacher
    assert attacher.count("openPhotoModal(") == 1


def test_hospital_guide_intro_match_also_restores_older_session_bubbles(client):
    html = _chat_html(client)
    fn = _block(html, "function isHospitalGuideIntroText(text) {", "// 🏥 병원 안내 말풍선 아래에")
    # 새 문구(HOSPITAL_GUIDE_INTRO)와 '병원 안내입니다' · 예전 문구('병원 안내예요') 모두 병원 버튼을 다시 붙인다
    assert "t.indexOf(HOSPITAL_GUIDE_INTRO) >= 0" in fn
    assert 't.indexOf("병원 안내입니다") >= 0' in fn
    assert 't.indexOf("병원 안내예요") >= 0' in fn
    add = _block(html, "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {", "function buildProductCard(p) {")
    assert 'if (role === "assistant" && isHospitalGuideIntroText(text)) {' in add
    assert "attachHospitalGuideButtons(body);" in add


# ---------------------------------------------------------------------------
# 5. 인라인 JS 문법 검사 (esprima)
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


# ---------------------------------------------------------------------------
# 6. 🌙 영업시간 외·일요일·임시 휴무일 — 빠른질문은 '병원 안내'만 24시간 활성
#    (나머지 빠른질문 칩·주문 버튼 4개는 그대로 비활성화)
# ---------------------------------------------------------------------------

def test_hospital_guide_chip_css_stays_bright_when_closed(client):
    html = _chat_html(client)
    # 영업시간 외 비활성 칩(회색) 스타일 — '병원 안내' 외 빠른질문 칩에 적용된다
    disabled_css = _block(html, ".chip:disabled, .chip.chip-closed-disabled {", "}")
    assert "opacity: .6;" in disabled_css
    assert "cursor: not-allowed;" in disabled_css
    # '병원 안내' 칩은 :disabled 상태 스타일까지 포함해 밝은 색·불투명·포인터로 덮어쓴다 (회색에 덮이지 않음)
    hospital_css = _block(html, ".chip.hospital-guide-chip, .chip.hospital-guide-chip:disabled {", "}")
    assert "opacity: 1;" in hospital_css
    assert "cursor: pointer;" in hospital_css
    assert "color: #ffffff;" in hospital_css
    assert "background: #0f766e;" in hospital_css
    # :disabled 스타일보다 뒤에 선언돼 있어야 한다 (같은 우선순위라도 뒤 규칙이 이기도록)
    assert html.index(".chip:disabled, .chip.chip-closed-disabled {") < html.index(".chip.hospital-guide-chip, .chip.hospital-guide-chip:disabled {")


def test_sync_quick_reply_chips_only_hospital_enabled_when_closed(client):
    html = _chat_html(client)
    # '병원 안내' 칩 판별 — 띄어쓰기 무관하게 HOSPITAL_GUIDE_CHIP 과 비교
    fn = _block(html, "function isHospitalGuideChip(text) {", "function syncQuickReplyChips() {")
    assert 'HOSPITAL_GUIDE_CHIP.replace(/\\s+/g, "")' in fn

    sync = _block(html, "function syncQuickReplyChips() {", "// 📅 예약주문 · 👋 다음에 주문할게요 — 진행 중이거나")
    assert "const closed = isClosedByDeliveryHours();" in sync
    assert 'box.querySelectorAll(".chip").forEach((chip) => {' in sync
    # '병원 안내' 칩 — 영업시간 외·일요일·임시 휴무일에도 무조건 활성 + 밝은 클래스 유지
    hosp = sync[sync.index("if (isHospitalGuideChip(chip.textContent)) {"):sync.index("chip.disabled = closed;")]
    assert "chip.disabled = false;" in hosp
    assert 'chip.classList.remove("chip-closed-disabled");' in hosp
    assert 'chip.classList.add("hospital-guide-chip");' in hosp
    assert 'chip.setAttribute("aria-disabled", "false");' in hosp
    # 나머지 빠른질문 칩 — closed 일 때만 비활성화 + 회색 + aria-disabled=true + 영업종료 안내 title
    rest = sync[sync.index("chip.disabled = closed;"):]
    assert "chip.disabled = closed;" in rest
    assert 'chip.classList.toggle("chip-closed-disabled", closed);' in rest
    assert 'chip.setAttribute("aria-disabled", closed ? "true" : "false");' in rest
    assert 'chip.title = closed ? closedTip : "";' in rest
    # closedTip 은 휴무 사유까지 포함하는 안내 문구
    assert "const closedTip = closedDeliveryHoursToast();" in sync


def test_render_quick_replies_marks_hospital_chip_and_syncs_closed_state(client):
    html = _chat_html(client)
    render = _block(html, "function renderQuickReplies(list) {", "function shopHoursLabel(")
    # 기존 .chip 버튼 생성은 그대로, '병원 안내' 칩에만 hospital-guide-chip 클래스를 붙인다
    assert 'btn.className = "chip";' in render
    assert "if (isHospitalGuideChip(text)) btn.classList.add(\"hospital-guide-chip\");" in render
    # 렌더 직후(초기 로드 · /api/shop 로드 · 재렌더) 영업시간 외 비활성 상태를 바로 반영
    assert "syncQuickReplyChips();" in render
    assert render.index("box.appendChild(btn);") < render.index("syncQuickReplyChips();")
    # 빠른질문 칩 목록은 기본 2개 + 항상 '병원 안내' (그대로 유지)
    assert 'const DEFAULT_QUICK_REPLIES = ["영업 및 배달시간", "배달받을 장소 배달료 확인"];' in html
    assert "if (!finalList.includes(HOSPITAL_GUIDE_CHIP)) finalList.push(HOSPITAL_GUIDE_CHIP);" in render


def test_sync_quick_order_buttons_also_syncs_chips_and_keeps_four_buttons_disabled(client):
    html = _chat_html(client)
    quick = _block(html, "function syncQuickOrderButtons() {", "// 🚚 주문 진행 중 — 전체메뉴보기 버튼을 회색으로")
    # 주문 버튼은 예약주문·다음에 주문할게요 2개 + 전체메뉴보기 1개 모두 그대로 닫힘 시 disabled (지금 주문할게요 버튼은 2026-12-24 제거)
    assert '["scheduleOrderBtn", "leaveChatBtn"].forEach' in quick
    assert "if (closed) {" in quick and "btn.disabled = true;" in quick
    assert "syncMenuOrderButton();" in quick
    # 빠른질문 칩 동기화도 같은 시점에 함께 실행된다 (/api/shop 로드·visibilitychange·주문 상태 변경)
    assert "syncQuickReplyChips();" in quick
    assert quick.index("syncMenuOrderButton();") < quick.index("syncQuickReplyChips();")


def test_quick_chips_click_handler_blocks_closed_non_hospital_and_allows_hospital(client):
    html = _chat_html(client)
    handler = _block(html, '$("quickChips").addEventListener("click", (ev) => {', '$("cartBtn").addEventListener("click"')
    assert "if (!chip || chip.disabled) return;" in handler
    assert 'if (!isHospitalGuideChip(chip.textContent) && !isEmergencyGuideChip(chip.textContent) && isClosedByDeliveryHours()) { toast(closedDeliveryHoursToast()); return; }' in handler
    # '병원 안내'는 그대로 quickReply 로 sendMessage 에 들어간다 (기존 계약 문구 유지)
    assert "    if (chip) sendMessage(chip.textContent, { quickReply: true });" in handler
    assert handler.index("isEmergencyGuideChip(chip.textContent)") < handler.index("sendMessage(chip.textContent")


def test_send_message_allows_hospital_guide_before_closed_hours_guard(client):
    html = _chat_html(client)
    send = _block(html, "async function sendMessage(text, options) {", 'fetch("/api/chat"')
    hosp_line = "if (!photo && isHospitalGuideMessage(message)) { openHospitalGuidePrompt(message); return; }"
    closed_line = "if (isQuickReply && isClosedByDeliveryHours()) { toast(closedDeliveryHoursToast()); return; }"
    assert hosp_line in send
    assert closed_line in send
    # '병원 안내' 가로채기가 영업시간 외 빠른질문 가드보다 먼저 — 영업시간 외에도 병원 목록이 열린다
    assert send.index(hosp_line) < send.index(closed_line)
    assert send.index(closed_line) < send.index("sending = true;")
    # 영업시간 외 빠른질문 가드는 /api/chat 호출(fetch) 전에 반환한다
    send_start = html.index("async function sendMessage(text, options) {")
    assert send_start + send.index(closed_line) < html.index('fetch("/api/chat"', send_start)
    # 빠른질문 가드는 quickReply 요청에만 적용 (자유 질문·사진은 기존 그대로)
    assert "const isQuickReply = !!(options && options.quickReply) && !photo;" in send
    # 기존 즉시 분기(배달료 확인·직원상담)와 hospital guide 말풍선 즉시 열기(무 API 호출)는 그대로
    assert 'if (isDeliveryFeeCheckMessage(message)) { openDeliveryFeeAddressPrompt(message); return; }' in send
    assert 'if (isPharmacistConnectMessage(message)) { openPharmacistConnectPrompt(message); return; }' in send
    prompt = _block(html, "function openHospitalGuidePrompt(message) {", "// '약국 직원상담' 버튼/입력")
    assert "fetch(" not in prompt


# ---------------------------------------------------------------------------
# 7. 🚑 빠른질문 '응급상황' — 24시간 활성 · tel: 원터치 전화 카드 (AI 호출 없음)
# ---------------------------------------------------------------------------

EMERGENCY_TEL_LINKS = [
    "tel:02835113500", "tel:02835113333", "tel:02838731000", "tel:02835113450",
    "tel:02822015015", "tel:1900561539", "tel:0903052432",
    "tel:*1155", "tel:02839311311", "tel:02839109999",
    "tel:*9999", "tel:02836224988", "tel:02837442000", "tel:02838227848",
    "tel:115", "tel:+82232100404",
]


def test_emergency_guide_chip_added_next_to_hospital_guide_and_always_enabled(client):
    html = _chat_html(client)
    assert 'const EMERGENCY_GUIDE_CHIP = "응급상황";' in html
    render = _block(html, "function renderQuickReplies(list) {", "function shopHoursLabel(")
    # /api/shop 목록과 상관없이 '병원 안내' 바로 뒤에 '응급상황'을 항상 붙인다
    assert "if (!finalList.includes(EMERGENCY_GUIDE_CHIP)) finalList.push(EMERGENCY_GUIDE_CHIP);" in render
    assert render.index("finalList.push(HOSPITAL_GUIDE_CHIP)") < render.index("finalList.push(EMERGENCY_GUIDE_CHIP)")
    assert render.index("finalList.push(EMERGENCY_GUIDE_CHIP)") < render.index("finalList.forEach")
    assert "if (isEmergencyGuideChip(text)) btn.classList.add(\"emergency-guide-chip\");" in render

    # 영업시간 외에도 두 칩 모두 disabled=false 로 살아 있고, 나머지 칩만 closed 로 비활성화
    sync = _block(html, "function syncQuickReplyChips() {", "// 📅 예약주문 · 👋 다음에 주문할게요 — 진행 중이거나")
    em = sync[sync.index("if (isEmergencyGuideChip(chip.textContent)) {"):sync.index("chip.disabled = closed;")]
    assert "chip.disabled = false;" in em
    assert 'chip.classList.remove("chip-closed-disabled");' in em
    assert 'chip.classList.add("emergency-guide-chip");' in em
    assert 'chip.setAttribute("aria-disabled", "false");' in em
    assert "chip.disabled = closed;" in sync[sync.index("chip.disabled = closed;"):]

    # 빨간 24시간 활성 CSS (:disabled 상태까지 밝게 덮어씀)
    css = _block(html, ".chip.emergency-guide-chip, .chip.emergency-guide-chip:disabled {", "}")
    assert "opacity: 1;" in css and "cursor: pointer;" in css
    assert "color: #ffffff;" in css and "background: #dc2626;" in css
    assert html.index(".chip:disabled, .chip.chip-closed-disabled {") < html.index(".chip.emergency-guide-chip, .chip.emergency-guide-chip:disabled {")


def test_emergency_guide_intro_and_tel_links_exact(client):
    html = _chat_html(client)
    assert 'const EMERGENCY_GUIDE_INTRO = "🚑 호치민 2·7군 24시간 응급실 · 앰뷸런스 안내\\n(각 번호를 누르면 바로 전화로 연결됩니다.)";' in html
    assert 'const EMERGENCY_GUIDE_NOTE = "※ 각 병원 모두 한국어 통역사 개인 직통번호는 공개돼 있지 않아 대표번호로 요청하시면 연결됩니다.";' in html
    block = _block(html, "const EMERGENCY_GUIDE_ITEMS = [", "// 🏥 병원 안내 목록")
    for link in EMERGENCY_TEL_LINKS:
        assert f'href: "{link}"' in block, link
    # 병원명·주소·버튼 문구 원문 그대로
    for text in (
        "7군 · FV Hospital (푸미흥)", "6 Nguyễn Lương Bằng, 구 7군",
        "🚑 응급실·앰뷸런스 028-3511-3500", "🇰🇷 대표·한국어 통역 028-3511-3333", "24시간 무료 요청",
        "심장·뇌졸중 028-3873-1000", "산부인과 응급 028-3511-3450",
        "7군 · Bệnh viện Tim Tâm Đức (심장전문병원)",
        "04 Nguyễn Lương Bằng, P. Tân Mỹ (FV병원 바로 옆)",
        "외래 월~금 07:00~16:00 · 토 07:00~11:30 (응급·입원 24시간)",
        "❤️ 심장 응급실 (24시간) 028-22-015-015",
        "대표·예약 1900-561-539", "예약 휴대전화 0903-052-432",
        "2군 · AIH (American International Hospital)", "199 Nguyễn Hoàng, 구 2군",
        "🚑 응급실·앰뷸런스 *1155", "응급 직통 028-3931-1311",
        "🇰🇷 대표·한국어 통역 028-3910-9999", "외국인센터 내선 8121 · Zalo 0907-533-680",
        "2·7군 · Family Medical Practice (FMP)", "푸미흥 41 Đặng Đức Thuật / 타오디엔",
        "🚑 24시간 앰뷸런스 *9999", "또는 028-3744-9000",
        "7군 028-3622-4988", "2군 028-3744-2000", "1군(24시간) 028-3822-7848",
        "공통 긴급 백업", "🇻🇳 공공 구급차 115", "베트남어 위주",
        "🇰🇷 영사안전콜센터 +82-2-3210-0404", "24시간 7개국어 통역",
    ):
        assert text in block, text


def test_emergency_guide_tam_duc_heart_hospital_added_after_fv_before_aih(client):
    html = _chat_html(client)
    block = _block(html, "const EMERGENCY_GUIDE_ITEMS = [", "// 🏥 병원 안내 목록")
    fv = block.index('title: "7군 · FV Hospital (푸미흥)"')
    tam = block.index('title: "7군 · Bệnh viện Tim Tâm Đức (심장전문병원)"')
    aih = block.index('title: "2군 · AIH (American International Hospital)"')
    assert fv < tam < aih
    # 땀득 심장병원 항목은 FV·AIH·FMP·공통 긴급 백업까지 총 5개 카드
    assert block.count("title: \"") == 5

    # 땀득 항목 안의 tel: 링크 3개가 그 항목에만 있다
    entry = block[tam:aih]
    for link in ("tel:02822015015", "tel:1900561539", "tel:0903052432"):
        assert f'href: "{link}"' in entry, link
    # 심장 응급실 버튼은 primary(빨강) 강조
    assert 'href: "tel:02822015015", label: "❤️ 심장 응급실 (24시간) 028-22-015-015", primary: true' in entry

    # 진료시간 줄은 DOM createElement(el) 로만 그린다
    fn = _block(html, "function attachEmergencyGuideCard(body) {", "// 🏥 병원 안내 말풍선 아래에 병원별 버튼을 붙인다")
    assert 'if (item.hours) card.appendChild(el("div", "emergency-guide-hours", item.hours));' in fn
    assert ".emergency-guide-hours {" in html
    # 인라인 JS 는 esprima 로 문법 검사
    esprima = pytest.importorskip("esprima")
    for src in _inline_scripts(html):
        esprima.parseScript(src)


def test_emergency_guide_renders_tel_anchors_safely_without_html_injection(client):
    html = _chat_html(client)
    fn = _block(html, "function attachEmergencyGuideCard(body) {", "// 🏥 병원 안내 말풍선 아래에 병원별 버튼을 붙인다")
    # tel: 로 시작하는 링크만 document.createElement("a") 로 만들고 setAttribute("href", ...) · textContent 사용
    assert 'const a = document.createElement("a");' in fn
    assert 'if (href.indexOf("tel:") !== 0) return;' in fn
    assert 'a.setAttribute("href", href);' in fn
    assert "a.textContent = p.label;" in fn
    assert "innerHTML" not in fn
    assert "onclick" not in fn.lower()
    # 안내 문구 카드 마지막에 하단 안내(note)를 붙인다
    assert 'wrap.appendChild(el("div", "emergency-guide-note", EMERGENCY_GUIDE_NOTE));' in fn
    # 말풍선을 그릴 때(복원·폴링 포함) 응급 안내 문구면 전화 카드를 다시 붙인다
    add = _block(html, "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons) {", "function buildProductCard(p) {")
    assert 'if (role === "assistant" && isEmergencyGuideIntroText(text)) {' in add
    assert "attachEmergencyGuideCard(body);" in add
    intro = _block(html, "function isEmergencyGuideIntroText(text) {", "// 🚑 '응급상황' 말풍선 아래에")
    assert "t.indexOf(EMERGENCY_GUIDE_INTRO) >= 0" in intro
    assert 't.indexOf("24시간 응급실 · 앰뷸런스 안내") >= 0' in intro


def test_emergency_guide_handled_without_calling_chat_api_and_before_closed_guard(client):
    html = _chat_html(client)
    fn = _block(html, "function isEmergencyGuideMessage(text) {", "// 🚑 '응급상황'을 누르면")
    assert '.replace(/\\s+/g, "")' in fn
    assert 'compact === "응급상황"' in fn

    # 즉시 안내 함수 — fetch(API 호출) 없이 말풍선·세션 기록·스크롤만 한다
    prompt = _block(html, "function openEmergencyGuidePrompt(message) {", "// '약국 직원상담' 버튼/입력")
    assert "fetch(" not in prompt
    assert 'addMessage("assistant", EMERGENCY_GUIDE_INTRO);' in prompt
    assert 'history.push({ role: "assistant", content: EMERGENCY_GUIDE_INTRO });' in prompt
    assert "recordLocalSessionMessages([" in prompt
    assert "scrollToBottom(true);" in prompt

    send = _block(html, "async function sendMessage(text, options) {", 'fetch("/api/chat"')
    em_line = "if (!photo && isEmergencyGuideMessage(message)) { openEmergencyGuidePrompt(message); return; }"
    closed_line = "if (isQuickReply && isClosedByDeliveryHours()) { toast(closedDeliveryHoursToast()); return; }"
    hosp_line = "if (!photo && isHospitalGuideMessage(message)) { openHospitalGuidePrompt(message); return; }"
    assert em_line in send and hosp_line in send
    # 응급상황 가로채기는 영업시간 외 빠른질문 가드보다 앞 — 영업시간 외에도 응급 카드가 열린다
    assert send.index(em_line) < send.index(closed_line)
    assert send.index(hosp_line) < send.index(closed_line)
    assert send.index(closed_line) < send.index("sending = true;")
    send_start = html.index("async function sendMessage(text, options) {")
    assert send_start + send.index(em_line) < html.index('fetch("/api/chat"', send_start)


def test_emergency_and_hospital_chips_only_ones_enabled_when_closed(client):
    html = _chat_html(client)
    sync = _block(html, "function syncQuickReplyChips() {", "// 📅 예약주문 · 👋 다음에 주문할게요 — 진행 중이거나")
    # 병원 안내·응급상황 두 칩만 예외, 나머지 칩은 closed 로 disabled
    assert sync.count("chip.disabled = false;") == 2
    assert "chip.disabled = closed;" in sync
    handler = _block(html, '$("quickChips").addEventListener("click", (ev) => {', '$("cartBtn").addEventListener("click"')
    assert "if (!isHospitalGuideChip(chip.textContent) && !isEmergencyGuideChip(chip.textContent) && isClosedByDeliveryHours())" in handler
    # 4개 주문 버튼 비활성화 로직은 그대로
    quick = _block(html, "function syncQuickOrderButtons() {", "// 🚚 주문 진행 중 — 전체메뉴보기 버튼을 회색으로")
    assert '["scheduleOrderBtn", "leaveChatBtn"].forEach' in quick
    assert "const closed = isClosedByDeliveryHours();" in quick
    assert "syncMenuOrderButton();" in quick and "syncQuickReplyChips();" in quick
