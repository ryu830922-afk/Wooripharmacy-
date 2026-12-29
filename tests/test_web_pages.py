# -*- coding: utf-8 -*-
"""/chat · /admin HTML 페이지와 /api/status · /api/shop."""

from __future__ import annotations

import pytest

import ai_settings
import orders as orders_mod
import server
import shop_policy
from conftest import StubDeliveryK
from deliveryk import DeliveryKError


def test_chat_page_served_as_mobile_html(client):
    resp = client.get("/chat")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "charset=utf-8" in resp.headers["content-type"].lower()
    html = resp.text
    assert "우리약국" in html
    assert 'name="viewport"' in html
    assert "/api/chat" in html
    assert "/api/orders" in html
    assert "/api/shop" in html
    assert "담기" in html
    assert "계좌이체" in html
    # 하단 채팅 입력창 안내 문구는 한 줄로 짧게 — 새 문구만 남고 예전 긴 문구는 없음
    assert 'id="chatInput" rows="1" maxlength="2000" placeholder="필요한 약 및 증상 입력해주세요"' in html
    assert "약 이름이나 증상을 적어주세요 (한국어 · Tiếng Việt · English)" not in html
    assert ".composer textarea::placeholder { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }" in html
    assert "5초" in html or "5000" in html
    # 배달비·최소주문금액 정책 안내 (첫 인사·장바구니·주문서)
    assert "호치민 전역 배달 가능 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동" in html
    assert "배달 주소 입력 / 지도에서 배달료 확인" in html and "summary_message" in html and "show_delivery_fee_button" in html
    assert "100,000동 이상" in html
    assert "MIN_ORDER_VND = 100000" in html
    assert "최소 주문금액은 " in html and "이상이에요" in html
    # 사장님 첫 인사 공지(welcome_notice) → 첫 인사 말풍선 안 공지 박스
    assert "welcome_notice" in html
    assert "welcome-notice" in html
    assert "wn-head" in html and "wn-text" in html
    assert "white-space: pre-line" in html  # 여러 줄 공지 줄바꿈 표시
    # 결제수단 버튼(계좌이체/현금결제) + 계좌이체 안내(QR·계좌번호)
    assert 'data-payment="bank_transfer"' in html and 'data-payment="cash"' in html
    assert "계좌이체" in html and "현금결제" in html
    assert "/shinhan-qr.jpg" in html and 'src="/shinhan-qr.jpg"' in html
    assert "700-027-731495" in html and "Ryu yeon wook" in html
    assert "574401-01-310736" in html and "류연욱" in html
    assert "payInfoBank" in html and "payInfoCash" in html
    assert "복사" in html
    # 하단 빠른 질문 버튼 — 하드코딩 대신 /api/shop 의 quick_replies 로 동적 렌더링 (로드 실패 시 기본값)
    assert 'id="quickChips"' in html
    assert '<div id="quickChips" class="chips" aria-label="추천 질문"></div>' in html
    assert "quick_replies" in html
    assert "DEFAULT_QUICK_REPLIES" in html and "renderQuickReplies" in html
    # 기본 빠른 질문 버튼 2개 (chat.html 기본값 = ai_settings 기본값, 2026-12-23 사장님 요청으로 2개만)
    for label in ai_settings.DEFAULT_QUICK_REPLIES:
        assert label in html, label
    assert ai_settings.DEFAULT_QUICK_REPLIES == [
        "영업 및 배달시간",
        "배달받을 장소 배달료 확인",
    ]
    # 사장님 요청(2026-12-22 "빠른질문에 약추천 빼줘") — '약추천 (증상말씀해주세요)' 칩은 chat.html 기본값에서 제거
    assert "약추천 (증상말씀해주세요)" not in html
    assert 'const DEFAULT_QUICK_REPLIES = ["영업 및 배달시간", "배달받을 장소 배달료 확인"];' in html
    # 기본 버튼 목록(DEFAULT_QUICK_REPLIES)에서는 빠졌지만, 직접 입력 시 직원 연결 기능은 유지
    assert "배달가능지역" not in html
    assert "조제약 원해요" not in html
    assert "조제약 주문하고 싶어요" not in html
    # '배달받을 장소 배달료 확인' 빠른 질문 버튼 → AI 응답 없이 바로 주소·지도 입력 안내 말풍선 + 위치 입력 모달
    assert "배달 받으실 주소나 아파트 이름을 입력하시거나 지도에서 위치를 찍어 주세요!" in html
    assert "DELIVERY_FEE_ADDRESS_GUIDE" in html and "isDeliveryFeeCheckMessage" in html
    assert "openDeliveryFeeAddressPrompt" in html
    assert 'if (isDeliveryFeeCheckMessage(message)) { openDeliveryFeeAddressPrompt(message); return; }' in html
    assert "openPinMap();" in html
    # '배달받을 장소 배달료 확인' 버튼 문구가 '배달료확인' 포함 여부로 즉시 모달 분기에 걸린다
    assert 'compact.includes("배달료확인")' in html
    assert "const FREE_RADIUS_KM = 2.5;" in html
    # 지도 점선 원 반경 = FREE_RADIUS_KM * 1000 = 2500m (2.5km)
    assert "radius: FREE_RADIUS_KM * 1000" in html
    # '찾으시는 약이 없는 경우' · '약국 직원상담' 빠른 질문 버튼/입력 → AI 호출 없이 즉시 직원 연결 멘트 말풍선
    assert "PHARMACIST_CONNECT_MESSAGE = \"잠시만 기다려주세요. 직원분을 연결해 드리겠습니다.\"" in html
    assert "isPharmacistConnectMessage" in html and "openPharmacistConnectPrompt" in html
    assert 'if (isPharmacistConnectMessage(message)) { openPharmacistConnectPrompt(message); return; }' in html
    # AI 호출(fetch("/api/chat"))보다 먼저 즉시 응답 분기가 있어야 한다
    assert html.index("if (isPharmacistConnectMessage(message))") < html.index('fetch("/api/chat"')
    assert "찾으시는약이없는경우" in html  # 띄어쓰기 변형 대응
    assert "약국직원상담" in html and "직원상담" in html  # '약국 직원상담' 버튼/입력 → 직원 연결 요청
    # '약국 직원상담' 버튼을 누르면 /admin 손님 실시간 채팅에 needs_staff 로 뜨도록 notifyStaffRequest 호출
    assert "notifyStaffRequest(message);" in html
    # AI 답변 말풍선 아래 '증상이 심한 경우 (조제약 추천)' 버튼 — show_severe_symptom_button 이 true 일 때만 렌더링
    assert "show_severe_symptom_button" in html
    assert 'const SEVERE_SYMPTOM_BUTTON_LABEL = "💊 증상이 심한 경우 (조제약 추천)";' in html
    assert 'const SEVERE_SYMPTOM_BUTTON_MESSAGE = "증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.";' in html
    assert "severe-symptom-btn" in html and ".severe-symptom-btn" in html
    assert "function addMessage(role, text, products, notice, feeButton, severeButton, actionButtons)" in html
    assert 'if (role === "assistant" && severeButton)' in html
    assert "sendMessage(SEVERE_SYMPTOM_BUTTON_MESSAGE)" in html
    assert 'addMessage("assistant", reply, data.products || [], null, !!data.show_delivery_fee_button, !!data.show_severe_symptom_button, data.action_buttons || []);' in html


def test_chat_pin_confirm_shows_delivery_notice_only_over_2_5km(client):
    """/chat 지도 핀 확정: 2.5km 이내 무료지역은 채팅 안내 말풍선 없이 조용히 반영, 2.5km 초과일 때만 summary_message 전송."""
    html = client.get("/chat").text
    # 지도 핀 응답의 in_free_radius(2.5km 이내 기본 무료지역)를 pinState.quote 에 보관한다
    assert "in_free_radius: !!data.in_free_radius" in html
    start = html.index("function confirmPin()")
    end = html.index("\n  let addressTimer = null;", start)
    confirm = html[start:end]
    # 2.5km 이내(무료 반경) 여부 판정 — 서버 in_free_radius 우선, 없으면 FREE_RADIUS_KM(2.5) 로 판정
    assert (
        'const inFreeRadius = typeof q.in_free_radius === "boolean" ? q.in_free_radius '
        ': (q.distance_km != null && Number(q.distance_km) <= freeKm);' in confirm
    )
    # 2.5km 초과(!inFreeRadius)일 때만 채팅창에 배달료 안내 말풍선을 보낸다 — 금액만(거리·산정 사유 없음)
    assert "if (!inFreeRadius && q.summary_message) {" in confirm
    # 2026-12-29: 금액 뒤에 무료구역 안/밖 안내 한 줄을 붙인다(거리·산정 사유 아님)
    assert 'const confirmText = "🚚 " + formatCustomerDeliveryFeeText(q.delivery_fee_vnd) + (zoneNotice ? "\\n" + zoneNotice : "");' in confirm
    assert 'addMessage("assistant", confirmText);' in confirm
    assert 'history.push({ role: "assistant", content: confirmText });' in confirm
    assert confirm.count("addMessage(") == 1
    assert confirm.count("history.push(") == 1
    assert confirm.index("if (!inFreeRadius && q.summary_message) {") < confirm.index('addMessage("assistant", confirmText);')
    # 예전처럼 무조건 summary_message·reason 말풍선을 보내지 않는다
    assert "lines.push" not in confirm
    assert "도로거리 약" not in confirm
    # 2.5km 이내 무료지역 토스트에는 배달료 안내 문구를 붙이지 않는다
    assert (
        'toast(inFreeRadius ? "📍 배달 위치를 저장했어요" : "📍 배달 위치를 저장했어요 · " + formatCustomerDeliveryFeeText(q.delivery_fee_vnd));'
        in confirm
    )
    # 무료지역이어도 주소·장바구니 배달비(0동)·모달 닫기는 그대로 반영
    assert '$("fAddress").value = addr;' in confirm
    assert 'deliveryQuote = Object.assign({}, q, { estimated: true, mode: "pin", source: "coords", address: addr, in_free_radius: inFreeRadius });' in confirm
    assert "renderCart();" in confirm
    assert "closePinMap();" in confirm


def test_chat_korean_phone_shows_chat_delivery_notice(client):
    """/chat 주문서: 한국 번호 입력 시 채팅창 도착 안내 문구를 전화번호 아래·주문 완료 말풍선·주문 진행 상태에 표시."""
    html = client.get("/chat").text
    # 전화번호 칸 아래 상시 안내 + 한국 번호 감지 시 강조 박스
    phone_input = html.index('id="fPhone"')
    notice_box = html.index('id="koreanPhoneNotice"')
    hint = html.index("베트남 번호 권장 (한국 번호 010/+82 입력 시 채팅창 도착 안내)")
    assert phone_input < notice_box < hint
    assert 'id="koreanPhoneNotice" class="korean-phone-notice hidden"' in html
    assert ".korean-phone-notice" in html and "#fff7e6" in html and "#f59e0b" in html
    # 한국 번호 감지 헬퍼
    assert "function isKoreanPhoneNumber(phone)" in html
    helper_start = html.index("function isKoreanPhoneNumber(phone)")
    helper_end = html.index("// 주문서 전화번호 아래 한국 번호 강조 박스", helper_start)
    helper = html[helper_start:helper_end]
    assert "const compact = String(phone || \"\").replace(/[\\s\\-().]/g, \"\");" in helper
    assert 'const digits = String(phone || "").replace(/\\D/g, "");' in helper
    assert "return /^(\\+82|0082)/.test(compact)" in helper
    assert "|| /^(8210|010|011|016|017|018|019)/.test(digits);" in helper
    # 안내 문구 원문
    assert (
        'const KOREAN_PHONE_NOTICE_TEXT = "📢 한국 번호는 배달기사가 전화 연락이 어려워 채팅창으로 도착 안내를 드립니다. '
        '도착 후 10분 이상 지연 시 주문이 취소될 수 있으며, 재주문 시 배달료가 추가되오니 알림 소리를 설정해 주세요.";'
    ) in html
    # 입력할 때마다 강조 박스 표시/숨김
    assert 'function updateKoreanPhoneNotice()' in html
    assert 'const isKorean = isKoreanPhoneNumber($("fPhone").value);' in html
    assert 'box.textContent = isKorean ? KOREAN_PHONE_NOTICE_TEXT : "";' in html
    assert 'box.classList.toggle("hidden", !isKorean);' in html
    assert '$("fPhone").addEventListener("input", updateKoreanPhoneNotice);' in html
    # 주문 접수 시 한국 번호면 주문 완료 말풍선에도 안내 문구 표시
    submit_start = html.index("async function submitOrder()")
    submit_end = html.index("// ---- order tracker ----", submit_start)
    submit = html[submit_start:submit_end]
    assert "const koreanPhone = isKoreanPhoneNumber(phone);" in submit
    assert 'addMessage("assistant", KOREAN_PHONE_NOTICE_TEXT);' in submit
    assert 'toast("주문이 접수되었어요 · " + data.order_id);' in submit
    assert submit.index('addMessage("assistant", KOREAN_PHONE_NOTICE_TEXT);') < submit.index("startTracker(data.order_id")
    # 하단 주문 진행 상태(tracker)에도 한국 번호면 안내 문구 표시
    assert 'id="trKoreanPhoneNotice" class="korean-phone-notice hidden"' in html
    assert 'id="trKoreanPhoneNotice"' in html
    render_start = html.index("function renderTracker()")
    render_end = html.index("function restoreTracker()", render_start)
    render = html[render_start:render_end]
    assert 'const koreanNotice = $("trKoreanPhoneNotice");' in render
    assert "const koreanPhone = isKoreanPhoneNumber(order.phone);" in render
    assert 'koreanNotice.textContent = koreanPhone ? KOREAN_PHONE_NOTICE_TEXT : "";' in render
    assert 'koreanNotice.classList.toggle("hidden", !koreanPhone);' in render


def test_admin_page_served_as_html(client):
    resp = client.get("/admin")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    html = resp.text
    assert "우리약국(호치민) 주문판" in html
    assert "/api/admin/login" in html
    assert "/api/admin/orders" in html
    assert "알림음 테스트" in html
    assert "AudioContext" in html
    assert "noindex" in html
    # ⚙️ AI 답변 설정 섹션 (지침·첫 인사 공지 입력 + 저장·비우기 + API)
    assert "AI 답변 설정" in html
    assert "/api/admin/ai-settings" in html
    assert "customInstructions" in html and "custom_instructions" in html
    assert "welcomeNotice" in html and "welcome_notice" in html
    assert '<textarea id="welcomeNotice"' in html and 'maxlength="1000"' in html
    assert "사장님 추가 안내 지침" in html
    assert "첫 인사 공지" in html
    assert "비우기" in html
    assert "오늘 오후 2~4시 임시 휴무입니다" in html  # placeholder 예시
    # 빠른 질문 버튼 편집 (한 줄에 하나씩, 최대 8개)
    assert "빠른 질문 버튼 (한 줄에 하나씩, 최대 8개)" in html
    assert '<textarea id="quickReplies"' in html
    assert "quick_replies" in html
    assert "기본 버튼으로 돌아가요" in html
    assert "빠른 질문 버튼은 기본값으로 되돌렸어요" in html
    # 기본값 안내(placeholder)에 기본 버튼 2개가 모두 보인다 ('조제약 원해요'·'약국 직원상담'·'약추천'·'찾으시는 약이 없는 경우' 줄은 빠짐)
    for label in ai_settings.DEFAULT_QUICK_REPLIES:
        assert label in html, label
    assert "영업 및 배달시간&#10;배달받을 장소 배달료 확인" in html
    assert "조제약 원해요" not in html
    assert "약국 직원상담" not in html
    assert "찾으시는 약이 없는 경우" not in html
    assert "약추천 (증상말씀해주세요)" not in html
    # 주문 카드 주소 클릭 → 구글지도 검색 · 약국 출발 거리·경로 버튼
    assert "https://www.google.com/maps/search/?api=1&query=" in html
    assert "https://www.google.com/maps/dir/?api=1&origin=" in html
    assert "noopener noreferrer" in html
    assert "약국에서 거리·경로" in html
    assert "SHOP_MAP_ORIGIN" in html
    # 주문에 배달 좌표가 있으면 주소 문자열이 아니라 좌표로 구글지도를 연다 (실제 동 위치)
    assert "hasDeliveryCoords" in html
    assert 'order.delivery_lat + "," + order.delivery_lng' in html
    assert "encodeURIComponent(mapQuery)" in html
    assert 'query=" + encodeURIComponent(address)' not in html
    assert 'destination=" + encodeURIComponent(address)' not in html


def test_api_status_without_api_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    data = client.get("/api/status").json()
    assert data["ok"] is True
    assert data["ai_configured"] is False
    assert data["chat_model"] == "claude-sonnet-5-5"
    assert data["chat_endpoint"] == "/chat"
    assert data["admin_endpoint"] == "/admin"
    assert data["shop_id"] == "7537"


def test_api_status_with_api_key_and_custom_model(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CLAUDE_MODEL", "claude-haiku-5-5")
    data = client.get("/api/status").json()
    assert data["ai_configured"] is True
    assert data["chat_model"] == "claude-haiku-5-5"


def test_api_shop_returns_live_fields_from_deliveryk_client(client, stub_dk):
    resp = client.get("/api/shop")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["shop"]["name"] == "우리약국(호치민)"
    assert data["status"]["is_open_now"] is True
    assert data["hours"]["open"] == "08:00"
    assert data["delivery"]["delivery_fee_vnd"] == 0
    assert data["delivery"]["delivery_fee_text"] == (
        "호치민 전역 배달 가능 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · 빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동"
    )
    assert data["delivery"]["delivery_max_fee_vnd"] == 100000
    assert data["delivery"]["delivery_vinhomes_grand_park_fee_vnd"] == 80000
    assert data["order_policy"]["delivery_max_fee_vnd"] == 100000
    assert data["order_policy"]["delivery_vinhomes_grand_park_fee_vnd"] == 80000
    assert data["delivery"]["delivery_free_radius_km"] == 2.5
    assert data["delivery"]["delivery_zone_free_min_vnd"] == 500000
    assert data["delivery"]["delivery_base_fee_vnd"] == 30000
    assert data["delivery"]["delivery_over_step_km"] == 2 and data["delivery"]["delivery_over_step_vnd"] == 10000
    assert data["delivery"]["min_order_vnd"] == 100000
    assert data["delivery"]["min_order_text"] == "100,000동 이상"
    assert data["order_policy"]["min_order_vnd"] == 100000
    assert data["order_policy"]["pickup_min_order_vnd"] == 0
    assert data["order_policy"]["pickup_min_order_text"] == "제한 없음"
    assert "포장·방문예약" in data["order_policy"]["pickup_min_order_policy"]
    assert "2.5km" in data["order_policy"]["delivery_fee_policy"]
    assert "700-027-731495" in data["order_policy"]["payment_policy"]
    assert data["order_policy"]["payment_accounts"]["vietnam"]["account_number"] == "700-027-731495"
    assert data["order_policy"]["payment_accounts"]["korea"]["account_number"] == "574401-01-310736"
    assert "주문을 취소" in data["order_policy"]["cancellation_policy"]
    assert "phone" in data["shop"]
    assert data["welcome_notice"] == ai_settings.DEFAULT_WELCOME_NOTICE  # 첫 인사 공지 기본값


def test_api_shop_reports_delivery_error_friendly(client, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = client.get("/api/shop")
    assert resp.status_code == 502
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "deliveryk_error"
    assert "불러오지 못했습니다" in data["error"]


def test_api_shop_unexpected_exception_is_handled(client, monkeypatch):
    class Boom:
        shop_id = "7537"
        def get_shop_info(self):
            raise RuntimeError("kaboom")
    monkeypatch.setattr(server, "client", Boom())
    resp = client.get("/api/shop")
    assert resp.status_code == 502
    assert resp.json()["ok"] is False


def test_shinhan_qr_image_served(client):
    resp = client.get("/shinhan-qr.jpg")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/jpeg")
    assert resp.content[:3] == b"\xff\xd8\xff"  # JPEG 매직 바이트
    assert len(resp.content) > 1000
    assert "max-age" in resp.headers.get("cache-control", "")


def test_chat_page_has_photo_and_camera_attachment(client):
    html = client.get("/chat").text
    # 입력창 왼쪽 📷 버튼 + 이미지 파일 선택(모바일 카메라·사진첩 / PC 파일 선택)
    assert 'id="chatPhotoInput"' in html and 'type="file"' in html and 'accept="image/*"' in html
    assert 'id="chatPhotoBtn"' in html and "📷" in html
    assert 'id="chatPhotoPreview"' in html and "photo-preview" in html
    assert "photo-remove" in html and "첨부 사진 취소" in html
    # canvas 리사이즈·압축 (긴 변 1200px, JPEG 0.82, ~400KB)
    assert "const MAX_PHOTO_SIDE = 1200;" in html
    assert "const PHOTO_JPEG_QUALITY = 0.82;" in html
    assert 'canvas.toDataURL("image/jpeg", q)' in html
    assert "function compressImageFile(file, options)" in html
    # 입력창 붙여넣기(paste) 이미지 지원
    assert '$("chatInput").addEventListener("paste"' in html
    assert "clipboardData.items" in html and 'startsWith("image/")' in html
    # 전송 시 사용자 말풍선 안에 썸네일 + /api/chat 에 image_base64·image_media_type
    assert "function attachUserPhoto(dataUrl)" in html and "user-photo" in html
    assert "body.image_base64 = String(photo.dataUrl).split(\",\")[1] || \"\";" in html
    assert 'body.image_media_type = photo.mediaType || "image/jpeg";' in html
    # 후속 history 에는 base64 대신 '[사진 첨부]' 표식만 남긴다
    assert 'const PHOTO_ATTACH_MARKER = "[사진 첨부]";' in html
    assert "message + \" \" + PHOTO_ATTACH_MARKER" in html
    # 주문서(#orderForm) 안의 사진 / 이체확인증 / 처방전 첨부 버튼 + photo_data_url
    assert 'id="fPhotoInput"' in html and 'accept="image/*"' in html
    assert 'id="orderPhotoBtn"' in html and "📷 사진 / 이체확인증 / 처방전 첨부" in html
    assert 'id="orderPhotoPreview"' in html
    assert "if (orderPhoto) payload.photo_data_url = orderPhoto.dataUrl;" in html
    # 첨부 사진 크게 보기 모달
    assert 'id="photoModal"' in html and 'id="photoModalImg"' in html


def test_admin_page_shows_order_photo_thumbnail_and_modal(client):
    html = client.get("/admin").text
    assert "safePhotoUrl" in html
    assert '/^data:image\\/(jpeg|png|webp|gif);base64,/i.test(url)' in html
    assert "order.photo_data_url" in html
    assert "order-photo-thumb" in html and "order-photo" in html
    assert "📷 첨부 사진 (클릭해서 크게 보기)" in html
    assert "openPhotoModal" in html and 'id="photoModal"' in html and 'id="photoModalImg"' in html
    assert "function closePhotoModal()" in html


def test_admin_page_has_zalo_share_and_amount_edit_ui(client):
    html = client.get("/admin").text
    # 📤 직원 공유(Zalo) 버튼 + 공유 텍스트 조합·공유/클립보드 복사 코드
    assert "📤 직원 공유(Zalo)" in html
    assert "share-act" in html and "shareOrderToZalo" in html
    assert "buildOrderShareText" in html
    assert "[우리약국 주문] " in html
    assert "📍 지도: https://www.google.com/maps/search/?api=1&query=" in html
    assert "📦 주문 품목" in html and "📝 요청사항: " in html
    assert "💳 결제수단: " in html and "총 결제 금액: " in html
    assert "※ 금액 수정됨 (원래 " in html and "amount_adjustment_reason" in html
    assert "navigator.share" in html
    assert "navigator.clipboard.writeText" in html
    assert 'execCommand("copy")' in html
    assert "주문 내용이 복사되었습니다. Zalo에 붙여넣기 하세요!" in html
    # ✏️ 금액 수정 버튼 + 카드 안 인라인 폼 + POST /api/admin/orders/{id}/amount
    assert "✏️ 금액 수정" in html
    assert "amount-edit-btn" in html and "openAmountEdit" in html and "closeAmountEdit" in html
    assert "amount-form" in html and "amount-input" in html and "amount-reason" in html
    assert "새 총 결제 금액 (동)" in html and "수정 사유 (선택)" in html
    assert "예: 약 추가 +50,000동" in html
    assert "saveAmountEdit" in html
    assert '"/api/admin/orders/" + encodeURIComponent(orderId) + "/amount"' in html
    # 수정된 카드 표시: 원래 금액 취소선(orig-total) + 수정됨 뱃지
    assert "orig-total" in html and "금액 수정됨" in html
    # 5초 자동 새로고침 중에도 입력 중인 금액 수정 폼을 지우지 않는다
    assert "if (!state.amountEdit.orderId || manual) renderOrders();" in html


def test_chat_page_shows_amount_adjustment_in_tracker(client):
    html = client.get("/chat").text
    assert "amount_adjustment_reason" in html
    assert 'el("div", "t-opt", "금액 조정: " + order.amount_adjustment_reason)' in html
    assert 'el("div", "t-opt", "원래 금액: " + fmtVnd(order.original_total_vnd))' in html
    assert "order.total_vnd" in html


def test_chat_tracker_has_no_manual_refresh_button(client):
    """주문 진행 상태는 팝업 모달이 아니라 채팅창 안 인라인 카드 — 수동 새로고침 없이 자동 갱신·약 추가 버튼만 유지."""
    html = client.get("/chat").text
    start = html.index('<section id="tracker"')
    end = html.index("<!-- 📋 내 주문 찾기", start)
    tracker_html = html[start:end]
    # 차단형 팝업 모달(#trackerModal)이 아니다 — 인라인 카드
    assert tracker_html.startswith('<section id="tracker" class="inline-tracker-card hidden"')
    assert "data-modal=\"trackerModal\"" not in html
    assert 'aria-modal="true"' not in tracker_html
    assert 'class="modal"' not in tracker_html and 'class="modal ' not in tracker_html
    assert 'class="modal-card' not in tracker_html
    assert "trRefresh" not in tracker_html
    assert "지금 확인" not in tracker_html
    assert "새 주문하기" not in tracker_html
    # 추가 약 구매 버튼: modal-actions 안의 primary-btn 하나가 하단 가로 폭을 채우고, 문구는 '추가 약 구매시 눌러주세요 (10분 이내 추가 가능)'
    assert '<button id="trAddBtn" class="primary-btn slim tr-add-btn" type="button" disabled>추가 약 구매시 눌러주세요 (10분 이내 추가 가능)</button>' in tracker_html
    assert 'id="trAddNotice"' in tracker_html
    # 도착 알림 받기 버튼은 손님 화면에서 제거 (사장님 주문판에서 보낸다)
    assert "🔔 도착 알림 받기" not in html and "trNotifyBtn" not in html
    # 버튼 전용 이벤트 리스너도 제거됨
    assert "trRefresh" not in html and "trClose" not in html
    # 5초 자동 새로고침과 마지막 확인 문구는 유지
    assert "setInterval(pollOrder, 5000)" in html
    assert "5초마다 자동으로 새로고침돼요" in html
    assert "마지막 확인 " in html


def test_chat_tracker_add_medicine_only_within_10_minutes(client):
    """주문 진행 상태 '약 추가' — 주문 시각(created_at) 기준 10분 이내만 활성, 지나면 마감, 클릭 시 전체메뉴 열기."""
    html = client.get("/chat").text
    assert "const ADD_MEDICINE_WINDOW_MS = 10 * 60 * 1000;" in html
    # 남은 시간은 서버가 준 주문 시각(created_at) 기준으로 계산 (새로고침해도 초기화되지 않음)
    fn = html[html.index("function orderAddRemainingMs(order)"):html.index("function trackerAddRemainingMs()")]
    assert "order.created_at" in fn
    assert "Date.parse(" in fn
    assert "createdMs + ADD_MEDICINE_WINDOW_MS" in fn
    assert "trackerServerOffsetMs" in fn
    assert "trackerServerOffsetMs = serverMs - Date.now();" in html
    # 1초 타이머로 남은 시간 실시간 갱신
    assert "tracker.addTimer = setInterval(updateTrackerAddWindow, 1000);" in html
    # 활성: 버튼 안에 '추가 약 구매시 눌러주세요 (10분 이내 추가 가능 · M:SS)' 카운트다운 + 버튼 활성 / 마감: 버튼 비활성 + 안내 문구
    upd = html[html.index("function updateTrackerAddWindow()"):html.index("// '추가 약 구매' 클릭")]
    assert '"추가 약 구매시 눌러주세요 (10분 이내 추가 가능 · " + formatTrackerRemaining(remaining) + ")"' in upd
    assert '"추가 약 구매시 눌러주세요 (10분 이내 추가 가능 · 확인 중…)"' in upd
    assert "btn.disabled = false;" in upd
    assert "btn.disabled = true;" in upd
    assert 'btn.textContent = "추가 약 구매";' in upd
    assert 'notice.textContent = "추가 약 구매 가능 시간(10분)이 지났어요";' in upd
    assert 'notice.classList.add("closed")' in upd
    # 버튼 위 중복 카운트다운 안내 박스는 비워 둔다 (표시 중에는 :empty 로 숨김)
    assert 'notice.textContent = "";' in upd
    # 클릭: 남은 시간을 한 번 더 확인 → 10분 이내면 약 추가 모드로 전체메뉴 열기
    click = html[html.index("function handleTrackerAddMedicine()"):html.index("// ---- ➕ 약 추가 모드")]
    assert "if (remaining == null || remaining <= 0)" in click
    assert "enterAddToOrder();" in click
    assert "stopTracker(true)" not in click
    enter = html[html.index("function enterAddToOrder()"):html.index("function clearAddToOrderMode(msg)")]
    assert "hideTrackerForAddMedicine();" in enter
    assert "openMenu();" in enter
    assert '$("orderForm").classList.add("hidden");' in enter
    assert 'addToOrder = {' in enter
    # 인라인 카드는 그대로 두고 주문 저장 정보·5초 폴링은 유지 (새 주문하기처럼 지우지 않음)
    hide = html[html.index("function hideTrackerForAddMedicine()"):html.index("// 🗑️ 사라진 주문", html.index("function hideTrackerForAddMedicine()"))]
    assert "saveTracker()" not in hide and "clearInterval(tracker.timer)" not in hide
    assert "stopTracker" not in hide
    # 버튼 리스너 교체
    assert '$("trAddBtn").addEventListener("click", handleTrackerAddMedicine);' in html


def test_chat_add_medicine_blocked_once_delivering_or_packed(client):
    """🚚 배달 출발·포장 완료 등 상태가 되면 10분이 남아 있어도 프론트에서 추가 약 구매를 막는다."""
    html = client.get("/chat").text
    assert 'const ADD_MEDICINE_ALLOWED_STATUSES = ["pending", "preparing"];' in html
    assert "배달이 출발해 추가 약 구매가 마감되었어요." in html
    assert "포장이 완료되어 추가 약 구매가 마감되었어요." in html
    assert "function addMedicineAllowedForStatus(status)" in html
    assert "function addMedicineBlockedMessage(order)" in html
    upd = html[html.index("function updateTrackerAddWindow()"):html.index("// '추가 약 구매' 클릭")]
    assert "if (!addMedicineAllowedForStatus(order.status)) {" in upd
    assert "notice.textContent = addMedicineBlockedMessage(order);" in upd
    assert "stopTrackerAddTimer();" in upd
    click = html[html.index("function handleTrackerAddMedicine()"):html.index("// ---- ➕ 약 추가 모드")]
    assert "if (!tracker.order || !addMedicineAllowedForStatus(tracker.order.status)) {" in click
    timer = html[html.index("function startAddModeTimer()"):html.index("function renderAddModeBanner")]
    assert "expireAddToOrder(addMedicineBlockedMessage(addToOrder.order));" in timer
    sub = html[html.index("async function submitAddItems()"):html.index("// ---- 🛡️ 화면 꺼짐 방지")]
    assert 'if (code === "invalid_status_transition") { expireAddToOrder(msg); return; }' in sub
    assert "function expireAddToOrder(msg)" in html


def test_chat_add_to_order_mode_banner_preview_and_api(client):
    """약 추가 모드 — 전체메뉴·장바구니 배너, 합산 자동 계산 미리보기(배달비 무료 적용), add-items API 호출."""
    html = client.get("/chat").text
    # 배너·미리보기 요소
    assert 'id="menuAddBanner"' in html and 'id="drawerAddBanner"' in html
    assert 'id="addOrderPreview"' in html and 'id="addOrderError"' in html
    assert 'class="add-order-preview hidden"' in html
    # 배너 문구 — 🕒 카운트다운은 숨기고 '추가 약 구매 진행 중 (고르는 동안 주문 가능)' 만 표시
    banner = html[html.index("function renderAddModeBanner(box, remaining)"):html.index("function updateAddModeBanners(remainingOverride)")]
    assert '"➕ 주문번호 " + addToOrder.orderNo + "에 추가 약 구매 진행 중 (고르는 동안 주문 가능)"' in banner
    assert "남은 시간" not in banner
    # 모드 해제·만료
    clear = html[html.index("function clearAddToOrderMode(msg)"):html.index("function cancelAddToOrder()")]
    assert "addToOrder = null;" in clear
    assert "stopAddModeTimer();" in clear
    assert "resetAddOrderUI();" in clear
    assert 'clearAddToOrderMode(msg || "주문 후 10분이 지나 추가 약 구매가 마감되었습니다.")' in html
    # 미리보기: 기존 약값 / 추가 약값 / 합산 약값 / 배달비 0동(무료 적용!) / 최종 총 금액
    preview = html[html.index("function renderAddOrderPreview()"):html.index("function renderTracker()")]
    assert '"기존 약값"' in preview
    assert '"추가 약값"' in preview
    assert '"합산 약값"' in preview
    assert '"배달비"' in preview or '? "배달비 (포장·방문예약)" : "배달비"' in preview
    assert '"0동 (무료 적용!)"' in preview
    assert '"최종 총 금액"' in preview
    assert "🎉 배달비 무료 적용 — 약값만 결제하세요!" in preview
    assert '"/api/delivery-fee"' in html
    # 합산 금액 = 기존 주문 subtotal + 추가 cartSubtotal
    combined = html[html.index("function addOrderCombinedSubtotal()"):html.index("function addPreviewKey()")]
    assert "addToOrder.order.subtotal_vnd" in combined and "cartSubtotal()" in combined
    # 접수: add-items API에 token·items 전송, 합산 결과 말풍선 + 진행 상태 모달 다시 열기
    sub = html[html.index("function submitAddItems()"):html.index("// ---- order tracker ----")]
    assert '"/api/orders/" + encodeURIComponent(mode.orderNo) + "/add-items"' in sub
    assert "token: mode.token" in sub
    assert "breakdown" in sub
    assert "기존 약값 " in sub and "추가 약값 " in sub and "합산 약값 " in sub
    # 💳 계좌이체 주문이면 베트남·한국 계좌, 💵 현금결제면 배달기사 안내 — 서버가 내려준 payment_notice 를 완료 말풍선에 붙인다
    assert "data.payment_notice" in sub and "lines.push(paymentNotice)" in sub
    assert "data.chat_notice" in sub and "rememberServerMessage(notice)" in sub
    assert "startTracker(mode.orderNo, mode.token, updatedOrder);" in sub
    assert "if (addToOrder) { await submitAddItems(); return; }" in html
    # 주문서 폼은 약 추가 모드에서 숨긴다 (기존 신규 주문 흐름 유지)
    render_cart = html[html.index("function renderCart()"):html.index("function openDrawer()")]
    assert "if (addToOrder) {" in render_cart
    assert "renderAddOrderPreview();" in render_cart


def test_admin_completed_tab_is_delivery_closed_and_excluded_from_all(client):
    """/admin 주문판 — '배달 완료' 필터를 '배달 종료건'으로 바꾸고 전체 탭에서는 완료 주문을 뺀다."""
    html = client.get("/admin").text
    assert '<div class="lab">배달 종료건</div>' in html
    assert '<button class="tab" data-filter="completed" type="button">배달 종료건</button>' in html
    assert (
        'data-filter="all" type="button">전체'
        '<span id="allBadge" class="tab-badge hidden"></span></button>'
    ) in html
    render = html[html.index("function renderOrders()"):html.index("function buildOrderCard(order)")]
    assert 'state.filter === "all"' in render
    assert 'state.orders.filter((o) => isActiveOrder(o))' in render
    assert '.filter((o) => o.status === state.filter)' in render
    assert "배달 완료된 주문은 [배달 종료건] 탭에서 볼 수 있어요." in render
    # /admin 카드: 약 추가된 주문 표시(added_note) + 추가 품목 배지
    assert "order.added_note" in html and "➕ 약 추가됨" in html
    assert 'el("span", "added-item-badge", "추가")' in html


def test_chat_welcome_message_has_no_delivery_fee_line(client):
    """첫 인사 말풍선(addWelcome)에서 배달비 항목을 뺐다 — 최소주문·영업시간 등 나머지 항목은 유지."""
    html = client.get("/chat").text
    start = html.index("function addWelcome()")
    end = html.index("// ---- events ----", start)
    welcome = html[start:end]
    assert "addMessage(\"assistant\", text, null, welcomeNotice)" in welcome
    # 배달비 안내 줄·문구·delivery_fee_text 사용이 첫 인사에서 빠졌다
    assert "- 배달비" not in welcome
    assert "배달비:" not in welcome
    assert "delivery_fee_text" not in welcome
    assert "배달비가 자동으로 계산돼요" not in welcome
    assert "지도에서 위치를 찍으면" not in welcome
    # 유지되는 항목
    assert "- 최소주문 " in welcome and " 이상" in welcome
    assert "- 영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무" in welcome
    assert "배달 예상 " in welcome
    # 앞 문단(언어 안내)과 목록 사이 빈 줄 유지
    assert 'text += "\\n\\n- 최소주문 "' in welcome
    # 장바구니 합계의 배달비 힌트·DELIVERY_FEE_TEXT 상수는 다른 곳에서 계속 사용한다
    assert "DELIVERY_FEE_TEXT = \"호치민 전역 배달 가능" in html
    assert "hintParts.push(delivery.delivery_fee_text || DELIVERY_FEE_TEXT);" in html


def test_chat_welcome_message_shows_order_method_guide(client):
    """첫 인사 말풍선(addWelcome): 중간 안내 문구를 빼고 '✌️주문방법✌️' 안내로 교체."""
    html = client.get("/chat").text
    start = html.index("function addWelcome()")
    end = html.index("// ---- events ----", start)
    welcome = html[start:end]
    # 맨 위 인사 — 2026-12-23 연욱님 요청으로 첫 줄 변경 (한국인이 운영하는 약국 안내)
    assert 'let text = "안녕하세요! 우리약국(호치민)은 한국인이 운영하고 있는 약국입니다 💊\\n\\n" +' in welcome
    assert "주문 도우미입니다" not in welcome
    # 빨간 동그라미에 있던 이전 중간 안내 문구는 빠졌다
    assert "약 이름이나 증상을 말해 주시면" not in welcome
    assert "실시간 가격·재고를 확인해 드려요" not in welcome
    assert "상품 카드의 [담기]를 누르면 장바구니에" not in welcome
    assert "증상별 조제약은 상품 카드의 [담기]를 누르면" not in welcome
    assert "Tiếng Việt" not in welcome
    assert "모두 괜찮아요" not in welcome
    # 사용자 원문 그대로 주문방법 안내가 들어간다
    assert '"✌️주문방법✌️\\n" +' in welcome
    assert '"- 전체메뉴에서 필요한 약 주문\\n" +' in welcome
    # 가운데 줄(채팅 Ai주문 도우미 안내)은 사장님 요청(2026-12-22 "빨간줄 지워줘")으로 첫 인사에서 삭제
    assert "채팅 Ai주문 도우미에게 증상 얘기하고 약 추천받기" not in welcome
    assert "증상 얘기하고 약 추천받기" not in welcome
    assert '"- 약국 직원 상담 통해 주문 (상담요청이 많을 시 답변이 다소 늦어질수 있는점 참고 부탁드립니다)\\n" +' in welcome
    assert '"💥배달 완료 후 약 주문내역이 모두 삭제됩니다💥";' in welcome
    # 아래 항목(최소주문·영업시간)과 노란 공지 박스는 그대로
    assert 'text += "\\n\\n- 최소주문 "' in welcome
    assert "- 영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무" in welcome
    assert "addMessage(\"assistant\", text, null, welcomeNotice)" in welcome


def test_chat_page_has_delivery_pickup_toggle_and_visit_datetime_inputs(client):
    """/chat 주문서: [🚚 배달 주문] / [🛍️ 포장 · 방문예약] 선택 버튼 + 방문 날짜·시간 입력."""
    html = client.get("/chat").text
    assert 'id="fOrderType" name="order_type" type="hidden" value="delivery"' in html
    assert 'data-order-type="delivery"' in html and "🚚 배달 주문" in html
    assert 'data-order-type="pickup"' in html and "🛍️ 포장 · 방문예약" in html
    assert 'id="typeDelivery"' in html and 'id="typePickup"' in html
    # 배달 주소·배달비 영역과 방문 날짜·시간 영역을 따로 감싼다
    assert 'id="deliveryAddressField"' in html
    assert 'id="pickupInfoField"' in html and "hidden" in html
    assert 'id="fVisitDate" name="visit_date" type="date"' in html
    assert 'id="fVisitTime" name="visit_time" type="time" min="08:00" max="22:00"' in html
    assert "영업시간 월~토 08:00~22:00" in html and "일요일 정기휴무" in html
    assert "수령 장소: 우리약국(호치민)" in html
    # 버튼 동작 — 포장·방문예약 선택 시 주소 영역 숨기고 방문 입력 보여주며, 합계 배달비 0동
    assert "function setOrderType(value)" in html
    assert '$("deliveryAddressField").classList.toggle("hidden", selected === "pickup");' in html
    assert '$("pickupInfoField").classList.toggle("hidden", selected !== "pickup");' in html
    assert 'document.querySelectorAll(".type-btn").forEach((btn) => {' in html
    assert 'if (selected === "pickup") ensureDefaultVisitDate();' in html
    assert "function isPickupOrder()" in html
    assert 'pickup ? "0동 (포장·방문예약)" :' in html
    assert "약국에서 직접 수령하며 배달비가 0동이에요." in html
    # 제출 payload — order_type·visit_date·visit_time(날짜+시간)을 보내고 포장 주문은 주소·좌표를 보내지 않는다
    submit_start = html.index("async function submitOrder()")
    submit_end = html.index("// ---- order tracker ----", submit_start)
    submit = html[submit_start:submit_end]
    assert "order_type: orderType," in submit
    assert 'address: pickup ? "" : address,' in submit
    assert "payload.visit_date = visitDate;" in submit
    assert 'payload.visit_time = visitDate + " " + visitTime;' in submit
    assert "if (!pickup) {" in submit
    assert "방문 날짜와 시간을 입력해 주세요." in submit
    assert "일요일은 정기휴무예요. 다른 날짜를 선택해 주세요." in submit
    assert "방문 시간은 영업시간(월~토 08:00~22:00) 안에서 선택해 주세요." in submit
    # 주문 완료 말풍선 — 포장·방문예약 안내
    assert "🛍️ 포장·방문예약 주문이 접수되었어요 · " in submit
    assert r'"\n방문 예정: " + formatVisitTime(savedVisit)' in submit
    assert "📦 포장 완료(픽업 대기)로 알려드려요." in submit
    # 주문 진행 상태 카드 — 📦 포장 완료(픽업 대기) 단계·방문시간 표시, completed 시 기존처럼 자동 닫힘
    assert 'ready_for_pickup: "📦 포장 완료 (픽업 대기)"' in html
    assert 'const PICKUP_STEP_FLOW = ["pending", "preparing", "ready_for_pickup", "completed"];' in html
    assert 'const stepFlow = isPickup ? PICKUP_STEP_FLOW : STEP_FLOW;' in html
    assert '"🛍️ 포장·방문예약 (방문시간: " + formatVisitTime(order.visit_time) + ")"' in html
    assert "tfee.appendChild(el(\"span\", null, isPickup ? \"배달비 (포장·방문예약)\" : \"배달비\"));" in html
    render_start = html.index("function renderTracker()")
    render_end = html.index("function restoreTracker()", render_start)
    render = html[render_start:render_end]
    assert "const isPickup = order.order_type === \"pickup\";" in render
    assert 'orderStatusLabel(code, order)' in render
    assert 'const text = status === "completed" ? "🎉 배달이 완료되었습니다!" : "주문이 취소되었습니다.";' in html
    # 포장·방문예약 주문은 기사 위치 공유 영역을 숨긴다
    track_start = html.index("function updateTrackerTracking(order)")
    track = html[track_start:html.index("function handleTrackerFinished(order)", track_start)]
    assert 'if (order.order_type === "pickup") {' in track


def test_admin_page_has_pickup_badge_visit_time_and_ready_for_pickup_button(client):
    """/admin 주문판: 🛍️ 포장·방문예약 배지·방문 예정 시간 강조, [📦 포장 완료] 버튼 → [✅ 수령 완료], 공유 문구."""
    html = client.get("/admin").text
    assert 'ready_for_pickup: "📦 포장 완료 (픽업 대기)"' in html
    assert "const PICKUP_ACTIONS = {" in html
    assert 'addBtn("ready_for_pickup", "포장 완료", status === "preparing", status === "ready_for_pickup" ? "current" : "");' in html
    assert 'addBtn("completed", "수령 완료", status === "ready_for_pickup", status === "completed" ? "current" : "");' in html
    assert "function actionsFor(order)" in html
    assert "function orderStatusLabel(order, code)" in html
    assert "function formatVisitTime(value)" in html
    # 카드 배지 · 방문 예정 시간 강조 박스
    assert "otype-badge pickup" in html and "🛍️ 포장·방문예약" in html
    assert "pickup-visit-box" in html and '"방문 예정: " + formatVisitTime(order.visit_time)' in html
    assert "🏪 약국 방문 포장 수령 · 배달 없음 (배달비 0동)" in html
    # 포장 주문 카드에서는 기사 위치 공유·지도 링크를 붙이지 않는다
    assert 'if (!isPickup && (status === "preparing" || status === "delivering")) {' in html
    # 상태 탭/통계에 📦 포장 완료 추가
    assert 'id="cnt-ready_for_pickup"' in html and 'data-filter="ready_for_pickup"' in html
    assert '["pending", "preparing", "delivering", "ready_for_pickup", "completed", "cancelled"]' in html
    assert "const c = { pending: 0, preparing: 0, delivering: 0, ready_for_pickup: 0, completed: 0, cancelled: 0 };" in html
    # 📤 직원 공유(Zalo) 문구 — 포장·방문예약 여부와 방문 예정 시간 포함
    share_start = html.index("function buildOrderShareText(order)")
    share = html[share_start:html.index("async function copyTextToClipboard(text)", share_start)]
    assert 'const isPickup = order.order_type === "pickup";' in share
    assert 'lines.push("🛍️ 포장·방문예약 (약국 방문 포장 · 배달 없음)");' in share
    assert 'lines.push("🕒 방문 예정 시간: " + formatVisitTime(order.visit_time));' in share
    assert '"배달비: " + (isPickup ? "0동 (포장·방문예약)" :' in share


def test_pickup_order_chat_and_admin_pages_share_visit_time_label(client):
    chat = client.get("/chat").text
    admin = client.get("/admin").text
    assert "수령 완료" in chat and "수령 완료" in admin
    assert orders_mod.ORDER_TYPE_ALIASES["pickup"] == "pickup"
    assert orders_mod.ORDER_TYPE_ALIASES["포장·방문예약"] == "pickup"
    assert orders_mod.PICKUP_STATUS_FLOW["preparing"]["next"] == ["ready_for_pickup", "cancelled"]
    assert orders_mod.PICKUP_STATUS_FLOW["ready_for_pickup"]["next"] == ["completed", "cancelled"]


def test_chat_page_pickup_has_no_min_order_limit_but_delivery_keeps_100000(client):
    """/chat 장바구니·주문서: 🛍️ 포장·방문예약은 최소주문금액 제한 없음, 🚚 배달 주문은 100,000동 미만 경고·차단 유지."""
    html = client.get("/chat").text
    assert shop_policy.min_order_vnd("delivery") == 100000
    assert shop_policy.min_order_vnd("pickup") == 0
    assert shop_policy.min_order_vnd() == 100000
    # 장바구니 합계 — 포장·방문예약이면 부족 계산(shortfall)을 0으로 두고 '방문 포장 · 최소주문금액 제한 없음'으로 안내한다.
    assert "방문 포장 · 최소주문금액 제한 없음" in html
    assert "const shortfall = pickup ? 0 : Math.max(0, minOrder - subtotal);" in html
    assert 'pickup ? "방문 포장 · 최소주문금액 제한 없음" : (fmtVnd(minOrder) + (shortfall > 0 ? " (" + fmtVnd(shortfall) + " 부족)" : " 충족"))' in html
    assert 'if (!pickup && shortfall > 0) minVal.style.color = "var(--red)";' in html
    # 주문서 제출 — 배달 주문일 때만 100,000동 미만을 차단한다.
    submit_start = html.index("async function submitOrder()")
    submit = html[submit_start:html.index("// ---- order tracker ----", submit_start)]
    assert 'const orderType = currentOrderType();' in submit
    assert 'const pickup = orderType === "pickup";' in submit
    assert "if (!pickup && subtotal < minOrder) {" in submit
    assert 'showFormError("최소 주문금액은 " + fmtVnd(minOrder) + " 이상이에요.' in submit
    # 포장·방문예약 안내 문구·첫 인사에도 제한 없음이 안내된다.
    assert "방문 포장 · 최소주문금액 제한 없음 · 약국에서 포장이 끝나면" in html
    assert "🚚 배달 주문 기준 · 🛍️ 포장·방문예약은 제한 없음" in html
    assert "배달 주문 100,000동 이상입니다(포장·방문예약은 제한 없음)" in html
    # 포장 선택 시 남아 있던 최소주문금액 부족 안내는 지운다.
    assert 'if (selected === "pickup" && errNode && errNode.textContent.indexOf("최소 주문금액") !== -1) showFormError("");' in html


def test_chat_menu_button_emphasis_label_shadow_and_active_effect(client):
    """/chat 하단 [전체메뉴보기] 버튼 — 문구·입체 그림자·눌리는 효과·은은한 반짝임(모션 최소화 존중)."""
    html = client.get("/chat").text
    # 버튼 문구 — 2026-12-24 연욱님 요청: '전체 메뉴보기 (지금 눌러서 주문하기)'
    assert "📋 전체메뉴보기 (지금 눌러서 주문하기) ›" in html
    assert 'aria-label="전체메뉴보기 — 지금 눌러서 주문하기, 배달K 카테고리별 약 바로 담기"' in html
    assert "눌러서 주문하기) ›" in html and "(지금 눌러서 주문하기)" in html
    # 기존 버튼 연결·기존 문구 접두사 유지
    assert 'id="openMenuBtn"' in html
    assert '$("openMenuBtn").addEventListener("click", openMenu);' in html
    # 모바일 320~360px 한 줄 — clamp 폰트·nowrap·여백
    assert "font-size: clamp(12.5px, 3.8vw, 15px);" in html
    assert "white-space: nowrap;" in html
    # 입체 그림자 + 클릭 시 살짝 눌리는 tactile 효과
    assert "box-shadow: 0 3px 10px rgba(15,118,110,.28), inset 0 1px 0 rgba(255,255,255,.28);" in html
    assert ".menu-open-btn:active {" in html
    assert "transform: translateY(2px) scale(.99);" in html
    # 은은한 펄스·반짝임과 prefers-reduced-motion 존중
    assert "@keyframes menu-open-pulse {" in html
    assert "@keyframes menu-open-shine {" in html
    assert ".menu-open-btn::after {" in html
    assert "@media (prefers-reduced-motion: reduce) {" in html
    assert ".menu-open-btn, .menu-open-btn::after, .menu-hint-badge { animation: none !important; }" in html
    # 2026-12-24 연욱님 요청 — '🛒 지금 주문할게요' 버튼은 지우고 예약주문·다음에 주문할게요 2버튼만 남긴다
    assert "🛒 지금 주문할게요" not in html
    assert 'id="orderNowBtn"' not in html
    assert "handleOrderNow" not in html
    assert "🛒" not in html.split('class="menu-quick-row"')[1].split("</div>")[0]
    row = html[html.index('class="menu-quick-row"'):html.index("</div>", html.index('class="menu-quick-row"'))]
    assert 'id="scheduleOrderBtn"' in row and 'id="leaveChatBtn"' in row
    assert row.count("<button") == 2
    assert "👋 다음에 주문할게요" in html
    assert '$("scheduleOrderBtn").addEventListener("click", openScheduleModal);' in html
    assert '$("leaveChatBtn").addEventListener("click", leaveChat);' in html


def test_chat_menu_hint_badge_above_button_and_hides_after_open(client):
    """/chat [전체메뉴보기] 버튼 바로 위 '여기를 눌러 주문하세요 ↓' 배지 — 한 번 열면 세션 동안 숨김."""
    html = client.get("/chat").text
    # 배지 문구·위치 (버튼 바로 위, 버튼보다 먼저)
    assert 'id="menuHintBadge"' in html
    assert "여기를 눌러 주문하세요 ↓" in html
    assert html.index('id="menuHintBadge"') < html.index('id="openMenuBtn"')
    # 작고 선명한 배지 + 아래를 가리키는 꼬리 + 은은한 상하 바운스
    assert ".menu-hint-badge {" in html
    assert "animation: menu-hint-bounce 1.4s ease-in-out infinite;" in html
    assert "@keyframes menu-hint-bounce {" in html
    assert ".menu-hint-badge::after {" in html
    # 숨김 로직 — 메뉴를 열면(버튼·말풍선 빨간 [전체메뉴] 어느쪽이든 openMenu) 숨기고 sessionStorage 에 기억
    assert 'const MENU_HINT_KEY = "woori_menu_hint_hidden";' in html
    assert "function hideMenuHint()" in html
    assert "function applyMenuHintState()" in html
    assert "sessionStorage.setItem(MENU_HINT_KEY, \"1\")" in html
    assert "sessionStorage.getItem(MENU_HINT_KEY) === \"1\"" in html
    assert "badge.classList.add(\"hidden\")" in html
    open_menu = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert open_menu.index("hideMenuHint();") < open_menu.index('$("menuModal").classList.remove("hidden");')
    # 페이지 초기화 시 저장된 숨김 상태 반영 (새 탭에서는 다시 보임)
    assert "renderQuickReplies(DEFAULT_QUICK_REPLIES);\n  applyMenuHintState();" in html


def test_chat_assistant_bubble_menu_button_text_is_clickable(client):
    """/chat 어시스턴트 말풍선 안 [📋 전체메뉴보기] → 누르면 바로 전체메뉴 모달이 열리는 버튼(칩)으로 렌더."""
    import ai_chat

    html = client.get("/chat").text
    # 직원 접수 안내 문구(ai_chat)에 [📋 전체메뉴보기] 가 들어 있다
    assert "문의가 접수되었습니다. 약국 직원이 확인 후 곧 답변드리겠습니다.\n" in ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    assert "바로 주문하시려면 [📋 전체메뉴보기] 눌러 이용해 주세요." in ai_chat.STAFF_REPLY_OFF_GUIDE_MESSAGE
    # esc() 이스케이프 뒤에만 안전한 패턴([📋 전체메뉴보기] · [전체메뉴보기])을 버튼으로 치환
    assert (
        'const MENU_INLINE_BTN_HTML = \'<button type="button" class="menu-inline-btn" '
        'aria-label="전체메뉴보기 — 눌러서 주문하기">📋 전체메뉴보기</button>\';'
    ) in html
    assert "function linkifyMenuButtonText(escapedLine)" in html
    assert "return escapedLine.replace(" in html
    assert r"(?:📋\s*)?전체메뉴보기\s*\]/g, MENU_INLINE_BTN_HTML);" in html
    # 어시스턴트 말풍선에서만 적용 (esc → 강조 → 버튼 치환)
    assert "const emphasized = emphasizeLookupReply(escaped, !!isBullet, isLookupReply);" in html
    assert "return allowLookupEmphasis ? linkifyMenuButtonText(emphasized) : emphasized;" in html
    # 인라인 버튼 칩 스타일 (누를 수 있는 버튼임이 보이도록 테두리·그림자·:active)
    assert ".bubble .menu-inline-btn {" in html
    assert "cursor: pointer; text-decoration: none; vertical-align: baseline;" in html
    assert ".bubble .menu-inline-btn:active {" in html
    # 클릭(및 button 이라 키보드 Enter/Space) → 전체메뉴보기 버튼과 같은 openMenu() → 툴팀 배지 숨김
    assert 'ev.target.closest(".lookup-menu-emph, .menu-inline-btn")' in html
    assert "if (menuLink) openMenu();" in html
    open_menu = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert "hideMenuHint();" in open_menu


def test_chat_bubble_category_name_click_opens_menu_category(client):
    """/chat 말풍선 속 검은 볼드 카테고리명 → 누르면 전체메뉴 모달에서 그 카테고리 상품 목록으로 바로 진입."""
    html = client.get("/chat").text
    # 카테고리명은 누를 수 있는 버튼(role=button · tabindex=0) + data-cat 속성
    assert "function lookupCatButtonHtml(escapedCat)" in html
    assert "role=\"button\" tabindex=\"0\" data-cat=\"" in html
    # 클릭 위임 — 말풍선 빨간 [전체메뉴] 와 같이 chatList 클릭 핸들러에서 처리
    assert '$("chatList").addEventListener("click", (ev) => {' in html
    assert 'ev.target.closest(".lookup-cat-emph[data-cat]")' in html
    assert 'openMenuCategoryByName(catLink.getAttribute("data-cat") || "");' in html
    # 키보드 접근 — Enter/Space
    keydown = html[html.index('$("chatList").addEventListener("keydown"'):]
    assert 'if (ev.key !== "Enter" && ev.key !== " ") return;' in keydown
    assert 'ev.target.closest(".lookup-cat-emph[data-cat]")' in keydown
    assert "ev.preventDefault();" in keydown
    assert 'openMenuCategoryByName(catLink.getAttribute("data-cat") || "");' in keydown
    # 스타일 — 기존 검은 볼드 유지 + 클릭 가능 표시
    assert (
        ".bubble .lookup-cat-emph { color: #111827; font-weight: 700; cursor: pointer; "
        "text-decoration: underline; text-underline-offset: 2px;"
    ) in html
    # 전체메뉴 모달 열기 + 배지 숨김(openMenu) → 목록 로딩 대기 → 카테고리 찾기 → 바로 카테고리 상품 목록
    jump = html[html.index("async function openMenuCategoryByName(rawName)"):html.index('$("chatList").addEventListener("click"')]
    assert "openMenu();" in jump
    assert "await loadMenuCategories();" in jump
    assert "findMenuCategoryByName(name)" in jump
    assert "if (!cat) return;" in jump          # 이름이 달라 못 찾아도 전체메뉴 모달 맨 위로 안전하게 열려 있음
    assert "await openMenuCategory(cat);" in jump
    assert "body.scrollTop = 0;" in jump
    assert 'head.scrollIntoView({ block: "start" })' in jump
    # 카테고리 목록이 아직 없으면 로딩 완료까지 기다린다 — 중복 요청 방지 프로미스
    assert "let menuCategoriesPromise = null;" in html
    load_fn = html[html.index("function loadMenuCategories()"):html.index("function renderMenuCategories(list, loadingText)")]
    assert "if (menuCategoriesPromise) return menuCategoriesPromise;" in load_fn
    assert "menuCategoriesPromise = null;" in load_fn
    assert "return menuCategoriesPromise;" in load_fn
    # openMenu 는 로딩 프로미스를 돌려주고, closeMenu 는 대기 중인 이동 요청을 취소한다
    open_menu = html[html.index("function openMenu() {"):html.index("function closeMenu() {")]
    assert "return loadMenuCategories();" in open_menu
    close_menu = html[html.index("function closeMenu() {"):html.index("function setMenuSub(text)")]
    assert "menuJumpSeq++;" in close_menu


def _find_menu_category_js_port(raw_name: str, categories: list) -> dict | None:
    """web/chat.html findMenuCategoryByName 를 파이썬으로 옮긴 테스트용 매칭기 (같은 정규화 규칙)."""
    import re as _re

    name = (raw_name or "").strip()
    if not name or not categories:
        return None
    for cat in categories:
        if str(cat.get("name") or "").strip() == name:
            return cat

    def norm(value):
        return _re.sub(r"[\s/·,()\[\]{}<>._-]+", "", str(value or "").lower())

    target = norm(name)
    if not target:
        return None
    for cat in categories:
        if norm(cat.get("name")) == target:
            return cat
    partial = [
        cat for cat in categories
        if norm(cat.get("name")) and (target in norm(cat.get("name")) or norm(cat.get("name")) in target)
    ]
    if not partial:
        return None
    partial.sort(key=lambda c: abs(len(norm(c.get("name"))) - len(target)))
    return partial[0]


def test_chat_category_name_matching_normalizes_and_falls_back(client):
    """말풍선 카테고리명 ↔ 배달K 실시간 카테고리명 매칭 — 정확 일치·공백/구두점 무시·포함 관계·못 찾으면 None."""
    cats = [
        {"id": "75746", "name": "종합감기약/에키나포스(감기증상치료제)"},
        {"id": "75755", "name": "기침,가래 목 감기약"},
        {"id": "52909", "name": "어린이조제약(만3세이상~만15세미만)"},
        {"id": "52616", "name": "증상별15세이상성인조제약(전문의약품)"},
    ]
    assert _find_menu_category_js_port("종합감기약/에키나포스(감기증상치료제)", cats)["id"] == "75746"
    assert _find_menu_category_js_port("기침,가래 목 감기약", cats)["id"] == "75755"
    # 공백·구두점만 다른 이름
    assert _find_menu_category_js_port("기침 가래 목 감기약", cats)["id"] == "75755"
    assert _find_menu_category_js_port("종합감기약 에키나포스 감기증상치료제", cats)["id"] == "75746"
    # 한쪽이 다른 쪽을 품는 이름 (폴백 카테고리명 ↔ 실제 등록명)
    assert _find_menu_category_js_port("어린이조제약", cats)["id"] == "52909"
    assert _find_menu_category_js_port("증상별15세이상성인조제약", cats)["id"] == "52616"
    # 못 찾으면 None — 전체메뉴 모달은 맨 위 카테고리 목록으로 안전하게 열린다
    assert _find_menu_category_js_port("없는카테고리", cats) is None
    assert _find_menu_category_js_port("", cats) is None


def test_chat_order_countdown_ui_and_3s_timer(client):
    """/chat 주문서 — [주문 접수하기] 후 3초 주문 취소 유예 카운트다운 UI + 3000ms 타이머."""
    html = client.get("/chat").text
    # 카운트다운 UI 요소 — 원래 [주문 접수하기] 버튼보다 먼저 놓인 숨김 패널
    assert 'id="orderCountdown"' in html
    assert 'id="orderCountdownText"' in html
    assert 'id="orderCountdownBar"' in html
    assert 'id="orderCancelBtn"' in html
    assert html.index('id="orderCountdown"') < html.index('id="orderSubmit"')
    assert "잠시 후 주문이 접수됩니다 (3초)" in html
    assert ">주문 취소 (3)</button>" in html
    # 빨간색 취소 버튼 + 3초 동안 부드럽게 줄어드는 진행 바
    countdown_css = html[html.index("/* ⏱️ 주문 후 3초 주문 취소 유예"):html.index("/* ---- inline order tracker card")]
    assert ".order-countdown {" in countdown_css
    assert ".order-countdown-bar { height: 100%; width: 100%; border-radius: 999px; background: var(--red); transition: width 3000ms linear; }" in countdown_css
    assert ".order-countdown-bar.shrink { width: 0%; }" in countdown_css
    assert ".order-cancel-btn {" in countdown_css
    assert "background: var(--red);" in countdown_css
    assert ".order-cancel-btn:disabled { background: #94a3b8; box-shadow: none; cursor: default; }" in countdown_css
    assert ".order-countdown.sending .order-countdown-text { color: var(--teal-dark); }" in countdown_css

    # 타이머 상수·상태
    assert "const ORDER_CANCEL_WINDOW_MS = 3000;" in html
    assert 'const ORDER_COUNTDOWN_TEXT = "잠시 후 주문이 접수됩니다";' in html
    assert 'const ORDER_CANCELLED_TOAST = "주문이 취소되었습니다. 장바구니는 그대로 유지돼요.";' in html
    assert "let orderCountdown = null;" in html

    # 카운트다운 도우미 함수 — submitOrder 앞에 정의, 이 안에서는 API 호출하지 않는다
    block_start = html.index("// ---- ⏱️ 주문 후 3초 주문 취소 유예 ----")
    block_end = html.index("async function submitOrder()", block_start)
    block = html[block_start:block_end]
    assert "function stopOrderCountdownTimers(state)" in block
    assert "function resetOrderCountdownUI()" in block
    assert "function cancelOrderCountdown(notify)" in block
    assert "function startOrderCountdown()" in block
    assert "function finishOrderCountdownUI()" in block
    assert "fetch(" not in block          # 카운트다운·취소 도우미는 API 를 호출하지 않는다
    assert "cart = []" not in block        # 취소해도 장바구니를 비우지 않는다
    assert "fName" not in block and "fPhone" not in block and "fAddress" not in block
    # 3000ms 타이머 · 100ms 마다 남은 초 갱신(3 → 2 → 1) · 진행 바 transition
    assert "const totalMs = ORDER_CANCEL_WINDOW_MS;" in block
    assert "state.doneTimer = setTimeout(() => {" in block
    assert "}, totalMs);" in block
    assert "state.tickTimer = setInterval(() => {" in block
    assert "}, 100);" in block
    assert 'const secs = Math.max(1, Math.ceil((state.deadline - Date.now()) / 1000));' in block
    assert 'if (cancelBtn) cancelBtn.textContent = "주문 취소 (" + secs + ")";' in block
    assert 'if (cancelBtn) { cancelBtn.disabled = false; cancelBtn.textContent = "주문 취소 (" + totalSec + ")"; }' in block
    assert 'bar.classList.add("shrink");' in block
    assert 'void bar.offsetWidth;' in block
    # 카운트다운 동안 원래 제출 버튼 비활성화(중복 제출 방지)
    assert 'if (submitBtn) { submitBtn.disabled = true; submitBtn.classList.add("hidden"); }' in block
    # 3초 경과 → '주문 접수 중…' 상태로 바꾸고 취소 버튼 비활성화 후 resolve(true)
    assert 'if (text) text.textContent = "주문 접수 중…";' in block
    assert 'if (cancelBtn) cancelBtn.disabled = true;' in block
    assert block.index('if (cancelBtn) cancelBtn.disabled = true;') < block.index("resolve(true);")
    # 취소 → 타이머 정리 · UI 복원 · resolve(false) · 안내 토스트
    assert "if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = null; }" in block
    assert "if (state.doneTimer) { clearTimeout(state.doneTimer); state.doneTimer = null; }" in block
    cancel_fn = block[block.index("function cancelOrderCountdown(notify) {"):block.index("// 3초가 지나면 true")]
    assert 'if (!state || state.phase !== "counting") return false;' in cancel_fn
    assert "stopOrderCountdownTimers(state);" in cancel_fn
    assert "resetOrderCountdownUI();" in cancel_fn
    assert "if (state.resolve) state.resolve(false);" in cancel_fn
    assert "if (notify) toast(ORDER_CANCELLED_TOAST);" in cancel_fn
    # resetOrderCountdownUI — 패널 숨김 · 원래 [주문 접수하기] 버튼 복원(장바구니 개수에 따라 활성)
    reset_fn = block[block.index("function resetOrderCountdownUI() {"):block.index("// 카운트다운 중이면")]
    assert 'box.classList.add("hidden");' in reset_fn
    assert 'btn.textContent = "주문 접수하기";' in reset_fn
    assert "btn.disabled = cart.length === 0;" in reset_fn

    # [주문 취소] 버튼 클릭 → cancelOrderCountdown(true) · 페이지 이탈/닫기 시 타이머 정리
    assert '$("orderCancelBtn").addEventListener("click", () => { cancelOrderCountdown(true); });' in html
    assert 'window.addEventListener("beforeunload", () => { cancelOrderCountdown(false); });' in html
    assert 'window.addEventListener("pagehide", () => { cancelOrderCountdown(false); });' in html
    close_fn = html[html.index("function closeDrawer() {"):html.index("// ---- 배달비 자동 계산", html.index("function closeDrawer() {"))]
    assert "cancelOrderCountdown(false);" in close_fn
    assert '$("cartDrawer").classList.add("hidden");' in close_fn


def test_chat_order_countdown_after_validation_and_before_fetch(client):
    """/chat submitOrder — 검증 통과 후 3초 카운트다운 → 취소 시 POST 안 함·장바구니 유지, 경과 시에만 POST + '주문접수되었습니다.' 안내."""
    html = client.get("/chat").text
    submit_start = html.index("async function submitOrder()")
    submit_end = html.index("// ---- order tracker ----", submit_start)
    submit = html[submit_start:submit_end]

    # 중복 제출 방지 — 카운트다운·접수 진행 중이면 바로 무시
    assert submit.index("if (orderCountdown) return;") < submit.index("showFormError(\"\");")
    # 기존 필수 입력 검증이 카운트다운보다 먼저 실행된다
    countdown_at = submit.index("const proceed = await startOrderCountdown();")
    for check in [
        "if (shopOpen === false) { showFormError(CLOSED_HOURS_ORDER_MESSAGE); return; }",
        'if (!cart.length) { showFormError("장바구니가 비어 있어요. 상품을 먼저 담아주세요."); return; }',
        "if (!pickup && subtotal < minOrder) {",
        'if (!name) { showFormError("주문자 이름을 입력해 주세요."); $("fName").focus(); return; }',
        'if (!phone || phone.replace(/\\D/g, "").length < 8) {',
        '맡겨주세요를 선택하셨어요. 방·호실을 꼭 입력해 주세요.',
        'if (!visitDate || !visitTime) {',
        '} else if (address.length < 5) { showFormError("배달 주소를 자세히 입력해 주세요. (동·호수까지)"); $("fAddress").focus(); return; }',
        "await requestFeeByAddress(address, { silent: true });",
    ]:
        assert check in submit, check
        assert submit.index(check) < countdown_at, check

    # 카운트다운은 한 번만, 취소하면 POST 전에 끝난다(장바구니·입력값 유지)
    assert submit.count("await startOrderCountdown()") == 1
    assert "const proceed = await startOrderCountdown();\n    if (!proceed) return;" in submit
    fetch_at = submit.index('fetch("/api/orders"')
    assert submit.count('fetch("/api/orders"') == 1
    assert countdown_at < submit.index("if (!proceed) return;") < fetch_at
    # 취소 경로(if (!proceed) return;)에는 장바구니·주문서 입력값을 비우는 코드가 없다
    cancel_path = submit[submit.index("if (!proceed) return;") + len("if (!proceed) return;"):fetch_at]
    assert "cart = []" not in cancel_path
    assert 'clearOrderPhoto' not in cancel_path
    assert '"fNote").value = ""' not in cancel_path
    assert 'closeDrawer();' not in cancel_path
    # 장바구니 비우기·입력 초기화는 성공 응답 뒤에만
    assert fetch_at < submit.index("cart = [];")
    assert '"✅ 주문접수되었습니다. · 주문번호 " + data.order_id' in submit
    assert submit.index('"✅ 주문접수되었습니다.') > fetch_at
    assert submit.index('"✅ 주문접수되었습니다.') < submit.index("startTracker(data.order_id")
    # 실패 시에도 장바구니 유지 · finally 에서 카운트다운 UI 정리
    assert 'showFormError(msg);\n        return;' in submit
    assert "finishOrderCountdownUI();" in submit
    assert submit.index("finishOrderCountdownUI();") > submit.index("finally {")
    # 기존 기능 유지 — 주문 접수 안내(chat_notice 1개만)·한국번호 안내·포장 안내·주문번호 토스트
    assert 'toast("주문이 접수되었어요 · " + data.order_id);' in submit
    assert "data.chat_notice && data.chat_notice.text" in submit
    assert "rememberServerMessage(data.chat_notice);" in submit
    assert 'addMessage("assistant", KOREAN_PHONE_NOTICE_TEXT);' in submit
    assert "🛍️ 포장·방문예약 주문이 접수되었어요 · " in submit
