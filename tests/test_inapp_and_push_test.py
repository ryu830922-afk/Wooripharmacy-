# -*- coding: utf-8 -*-
"""📱 인앱 브라우저 안내 배너 · 🍎 아이폰 '홈 화면에 추가' 가이드 · 🔔 손님 알림 소리 테스트.

1) web/chat.html — detectInAppBrowser()
   - User-Agent 기준 NAVER · KAKAOTALK · Zalo · FBAN/FBAV · Instagram · Line/ 등 인앱 브라우저 감지
   - 일반 Chrome / Safari / Samsung Browser / 홈 화면 앱(standalone)은 감지하지 않는다
   - 인앱 브라우저이고 MIRROR_MODE 가 아니며 sessionStorage 닫기 플래그가 없을 때만
     헤더 바로 아래(banner)에 iOS 는 Safari · Android 는 Chrome 안내 + [링크 복사] + [닫기]
2) web/chat.html — isIosNonStandalone()
   - 아이폰(iPhone/iPad/iPod·iPadOS 터치 맥)이고 standalone 이 아닌 일반 Safari 탭에서만
     주문 직후 팝업(#orderPushPromptModal)과 알림 안내 영역(#orderPushIosHint)에 '홈 화면에 추가' 가이드
   - 인앱 브라우저 · 홈 화면 앱 · 미러 모드에서는 숨김
3) server.py — POST /api/orders/{order_id}/push/test
   - push/subscribe 와 같은 주문·order_token 검증 (없거나 틀리면 404, 잘못된 JSON 이면 400)
   - 이 주문에 등록된 손님 Web Push 구독으로 테스트 알림 1건 발송
     title='🔔 우리약국 알림 테스트' body='이 알림이 소리와 함께 보이면 준비 완료입니다!' tag='woori-test-{id}' url='/chat'
   - 응답 {ok: true, sent, failed, subscriptions, ...}
4) web/chat.html — 🔔 알림 소리 테스트 버튼 (팝업 + 인라인 카드, MIRROR_MODE 숨김)
   - 권한·구독 없으면 enableOrderPush 흐름 → POST /push/test → sent>0 안내 → 0건/실패면 로컬 알림 폴백
   - 3초 쿨다운으로 연속 중복 탭 방지
"""

from __future__ import annotations

import json
import re

import pytest

import web_push

END_POINT_A = "https://fcm.googleapis.com/fcm/send/inapp-test-A"
END_POINT_B = "https://updates.push.services.mozilla.com/wpush/v2/inapp-test-B"


def _chat_html(client):
    return client.get("/chat").text


def _block(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _sub(endpoint=END_POINT_A, p256dh="BOr1k-p256dh-key", auth="auth-secret"):
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


def _enable_keys(monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BTestPublicKey")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "TestPrivateKey")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:admin@wooripharmacy.local")


class _FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class _FakePush:
    """pywebpush.webpush 대역 — 호출 기록 + 엔드포인트별 성공/만료 상태."""

    def __init__(self, statuses=None):
        self.calls = []
        self.statuses = statuses or {}

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        endpoint = kwargs["subscription_info"]["endpoint"]
        status = self.statuses.get(endpoint, 201)
        if status >= 400:
            raise web_push.WebPushException("push failed", response=_FakeResponse(status))
        return None


# ---------------------------------------------------------------------------
# 1. 📱 인앱 브라우저 감지 — detectInAppBrowser()
# ---------------------------------------------------------------------------

INAPP_SAMPLE_UAS = {
    "naver_ios": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 NAVER(inapp; search; 1160; 3.0.0)",
    "kakaotalk_android": "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/131.0.0.0 Mobile Safari/537.36 KAKAOTALK 10.5.0",
    "zalo_android": "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36 Zalo android 9.2.0",
    "facebook_ios": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 [FBAN/FBIOS;FBAV/450.0.0.40.110;FBBV/123456]",
    "instagram_android": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/128.0.0.0 Mobile Safari/537.36 Instagram 335.0.0.0 Android",
    "line_ios": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Safari/604.1 Line/14.10.0",
}

NORMAL_BROWSER_UAS = {
    "chrome_android": "Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
    "safari_ios": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1",
    "samsung_internet": "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36",
    "desktop_chrome": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
}


def _detect_patterns(html: str):
    """detectInAppBrowser() 안의 `/패턴/i.test(ua)` 들을 그대로 꺼내 (패턴, 이름) 목록으로 돌려준다."""
    fn = _block(html, "function detectInAppBrowser(uaOverride) {", "function isIosNonStandalone() {")
    pairs = re.findall(r'if \(/(.+?)/i\.test\(ua\)\) return "([a-z]+)";', fn)
    assert pairs, "detectInAppBrowser 안에서 UA 패턴을 찾지 못했습니다"
    return fn, pairs


def test_detect_in_app_browser_patterns_cover_major_in_app_browsers(client):
    html = _chat_html(client)
    fn, pairs = _detect_patterns(html)
    names = {name for _, name in pairs}
    for expected in ("naver", "kakaotalk", "zalo", "facebook", "instagram", "line"):
        assert expected in names, expected

    # 홈 화면 앱(standalone)은 인앱 브라우저로 취급하지 않는다
    assert 'if (isStandaloneMode()) return "";' in fn
    assert 'if (!ua) return "";' in fn
    assert 'return "";' in fn

    # 실제 UA 샘플에 패턴을 그대로 적용해 검증 — 인앱 UA 는 전부 감지, 일반 브라우저 UA 는 전부 미감지
    for label, ua in INAPP_SAMPLE_UAS.items():
        matched = [name for pattern, name in pairs if re.search(pattern, ua, re.I)]
        assert matched, f"인앱 UA 를 감지하지 못했습니다: {label}"
    for label, ua in NORMAL_BROWSER_UAS.items():
        matched = [name for pattern, name in pairs if re.search(pattern, ua, re.I)]
        assert not matched, f"일반 브라우저 UA 가 인앱으로 오감지됐습니다: {label} -> {matched}"


def test_inapp_banner_html_text_buttons_and_session_close(client):
    html = _chat_html(client)
    # 헤더 바로 아래(mirrorBar 다음)에 배치 — 일반 모드에서 mirrorBar 는 hidden 이라 헤더 바로 밑에 붙는다
    header_end = html.index("</header>")
    banner_pos = html.index('<div id="inappBrowserBanner" class="inapp-banner hidden" role="note">')
    assert header_end < banner_pos
    banner = _block(html, '<div id="inappBrowserBanner" class="inapp-banner hidden" role="note">', "<!-- API" if "<!-- API" in html else '<div id="apiBanner"')
    assert 'id="inappBrowserText"' in banner
    assert "📱 주문 유지·도착 알림을 위해 Safari로 열어 주세요." in html
    assert "📱 주문 유지·도착 알림을 위해 Chrome으로 열어 주세요." in html
    assert 'id="inappBrowserCopy"' in banner and "링크 복사" in banner
    assert 'id="inappBrowserClose"' in banner and "닫기" in banner
    # 미러 모드에서는 배너를 숨긴다
    assert "body.mirror-mode #inappBrowserBanner { display: none !important; }" in html
    # 닫기 플래그는 세션 동안만 유지(sessionStorage)
    fn = _block(html, "function setupInAppBrowserBanner() {", "const ARRIVAL_5M_TOAST")
    assert "if (MIRROR_MODE || mirror.active) return;" in fn
    assert "const inApp = detectInAppBrowser();" in fn
    assert 'sessionStorage.getItem(INAPP_BANNER_CLOSED_KEY) === "1"' in fn
    assert 'sessionStorage.setItem(INAPP_BANNER_CLOSED_KEY, "1")' in fn
    assert "isIOSDevice() ? INAPP_BANNER_IOS_TEXT : INAPP_BANNER_ANDROID_TEXT" in fn
    assert 'banner.classList.remove("hidden")' in fn

    copy_fn = _block(html, "async function copyChatLinkToClipboard() {", "function setupInAppBrowserBanner() {")
    assert 'window.location.origin + "/chat"' in copy_fn
    assert "navigator.clipboard.writeText(url)" in copy_fn
    assert "document.execCommand(\"copy\")" in copy_fn          # 클립보드 API 실패 시 textarea 폴백
    assert "복사됐어요! Safari/Chrome에 붙여넣어 주세요" in html
    assert "const INAPP_BANNER_CLOSED_KEY = \"woori_inapp_banner_closed_v1\";" in html


# ---------------------------------------------------------------------------
# 2. 🍎 아이폰 일반 Safari 탭 — '홈 화면에 추가' 가이드
# ---------------------------------------------------------------------------

IOS_GUIDE_TEXT = "아이폰은 하단 ⬆ 공유 → '홈 화면에 추가' 후 열어야 잠금화면 알림이 와요."


def test_ios_non_standalone_helper_and_guide_visibility(client):
    html = _chat_html(client)
    ios_fn = _block(html, "function isIosNonStandalone() {", "function shouldShowIosHomeScreenGuide() {")
    assert "return isIOSDevice() && !isStandaloneMode();" in ios_fn
    # 아이폰(iPhone/iPad/iPod) + iPadOS 터치 맥 포함
    is_ios = _block(html, "function isIOSDevice() {", "function notificationPermission() {")
    assert "/iPad|iPhone|iPod/.test(ua)" in is_ios
    assert 'navigator.platform === "MacIntel" && Number(navigator.maxTouchPoints || 0) > 1' in is_ios

    guide_fn = _block(html, "function shouldShowIosHomeScreenGuide() {", "function orderPushEnabledFor(orderId) {")
    assert "if (mirror.active) return false;" in guide_fn
    assert "if (!isIosNonStandalone()) return false;" in guide_fn
    assert "if (detectInAppBrowser()) return false;" in guide_fn   # 인앱 브라우저에서는 숨김
    assert "return true;" in guide_fn

    # 팝업(#orderPushPromptModal)과 인라인 알림 안내 영역(#orderPushIosHint)에 같은 가이드 문구
    assert 'id="orderPushPromptIosGuide"' in html
    assert IOS_GUIDE_TEXT in html
    assert html.count(IOS_GUIDE_TEXT) >= 2
    assert "order-push-ios-guide-inline" in html

    show = _block(html, "function showOrderPushPrompt(orderId) {", "function closeOrderPushPrompt() {")
    assert 'const iosGuide = $("orderPushPromptIosGuide");' in show
    assert 'iosGuide.classList.toggle("hidden", !(mode === "ios" && shouldShowIosHomeScreenGuide()));' in show

    ui = _block(html, "function updateOrderPushUi(order) {", "async function getOrderPushRegistration() {")
    assert "if (isIosNonStandalone()) {" in ui
    assert 'hint.classList.toggle("hidden", !shouldShowIosHomeScreenGuide());' in ui

    # 기존 문구·기존 iOS 팝업 모드 분기는 그대로 유지
    assert "📱 아이폰은 공유 → 홈 화면에 추가하시면 잠금화면 알림을 받으실 수 있어요." in html
    assert 'if (isIOSDevice() && !isStandaloneMode()) return "ios";' in html
    # 미러 모드에서는 팝업·힌트 숨김
    assert "body.mirror-mode #orderPushIosHint" in html


# ---------------------------------------------------------------------------
# 3. 🔔 POST /api/orders/{order_id}/push/test — 토큰 검증 · 테스트 알림 발송
# ---------------------------------------------------------------------------

def test_order_push_test_requires_order_token(client, tmp_store, stub_dk, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    url = f"/api/orders/{order_id}/push/test"

    # 토큰 없음 → 404
    no_token = client.post(url, json={})
    assert no_token.status_code == 404, no_token.text
    assert no_token.json()["code"] == "not_found"
    # 틀린 토큰 → 404
    wrong = client.post(url, json={"token": "wrong-token"})
    assert wrong.status_code == 404
    assert wrong.json()["code"] == "not_found"
    # 없는 주문 → 404
    missing = client.post("/api/orders/WR-NOPE/push/test", json={"token": token})
    assert missing.status_code == 404
    # JSON 객체가 아닌 본문 → 400
    bad_json = client.post(url, content=b"not json", headers={"Content-Type": "application/json"})
    assert bad_json.status_code == 400
    assert bad_json.json()["code"] == "bad_json"
    # 검증 실패 시 발송은 한 번도 일어나지 않는다
    assert fake.calls == []


def test_order_push_test_sends_one_test_notification_to_order_subscriptions(client, tmp_store, stub_dk, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    assert client.post(
        f"/api/orders/{order_id}/push/subscribe",
        json={**_sub(END_POINT_A), "token": token},
    ).status_code == 200

    resp = client.post(f"/api/orders/{order_id}/push/test", json={"token": token})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["sent"] == 1
    assert body["failed"] == 0
    assert body["subscriptions"] == 1
    assert body["order_id"] == order_id
    assert "server_time" in body

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["subscription_info"]["endpoint"] == END_POINT_A
    payload = json.loads(call["data"])
    assert payload["title"] == "🔔 우리약국 알림 테스트"
    assert payload["body"] == "이 알림이 소리와 함께 보이면 준비 완료입니다!"
    assert payload["tag"] == "woori-test-" + order_id
    assert payload["url"] == "/chat"
    # 🔔 기존 푸시 설정 유지 — 소리 알림(sw.js) + Urgency high + ttl 3600
    assert call["headers"] == {"Urgency": "high"}
    assert call["ttl"] == 3600


def test_order_push_test_accepts_query_token_and_sends_to_all_order_devices(client, tmp_store, stub_dk, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush()
    monkeypatch.setattr(web_push, "webpush", fake)
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    for endpoint in (END_POINT_A, END_POINT_B):
        assert client.post(
            f"/api/orders/{order_id}/push/subscribe",
            json={**_sub(endpoint), "token": token},
        ).status_code == 200
    resp = client.post(f"/api/orders/{order_id}/push/test", params={"token": token}, json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["sent"] == 2 and body["subscriptions"] == 2
    assert {c["subscription_info"]["endpoint"] for c in fake.calls} == {END_POINT_A, END_POINT_B}


def test_order_push_test_with_zero_subscriptions_or_no_vapid_returns_zero_counts(client, tmp_store, stub_dk, monkeypatch):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    url = f"/api/orders/{order_id}/push/test"

    # VAPID 키 설정 + 구독 0건 → ok true, sent 0, subscriptions 0 (프론트는 로컬 알림 폴백)
    _enable_keys(monkeypatch)
    monkeypatch.setattr(web_push, "webpush", _FakePush())
    empty = client.post(url, json={"token": token})
    assert empty.status_code == 200
    body = empty.json()
    assert body["ok"] is True and body["sent"] == 0 and body["failed"] == 0 and body["subscriptions"] == 0

    # VAPID 키 없음 → 오류 없이 sent 0 으로 조용히 반환
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    assert client.post(
        f"/api/orders/{order_id}/push/subscribe",
        json={**_sub(END_POINT_A), "token": token},
    ).status_code == 200
    no_keys = client.post(url, json={"token": token})
    assert no_keys.status_code == 200
    body2 = no_keys.json()
    assert body2["ok"] is True and body2["sent"] == 0 and body2["subscriptions"] == 0


def test_order_push_test_removes_expired_subscription(client, tmp_store, stub_dk, monkeypatch):
    _enable_keys(monkeypatch)
    fake = _FakePush(statuses={END_POINT_A: 410})
    monkeypatch.setattr(web_push, "webpush", fake)
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    assert client.post(
        f"/api/orders/{order_id}/push/subscribe",
        json={**_sub(END_POINT_A), "token": token},
    ).status_code == 200

    resp = client.post(f"/api/orders/{order_id}/push/test", json={"token": token})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["sent"] == 0 and body["failed"] == 1 and body["removed"] == 1
    assert tmp_store.list_order_push_subscriptions(order_id) == []


# ---------------------------------------------------------------------------
# 4. 🔔 알림 소리 테스트 버튼 — UI · 클릭 흐름 · 로컬 폴백 · 쿨다운
# ---------------------------------------------------------------------------

def test_order_push_test_buttons_exist_and_hidden_in_mirror_mode(client):
    html = _chat_html(client)
    assert 'id="orderPushTestBtn"' in html
    assert 'id="orderPushPromptTest"' in html
    assert "🔔 알림 소리 테스트" in html
    assert html.count("🔔 알림 소리 테스트") >= 2

    # 인라인 카드(#tracker) 안쪽에 버튼
    tracker = _block(html, '<section id="tracker"', "<!-- 📋 내 주문 찾기")
    assert 'id="orderPushTestBtn"' in tracker
    # 주문 직후 알림 팝업 안쪽에 버튼
    modal = _block(html, '<div id="orderPushPromptModal"', "<!-- 🔔 iOS 사파리 오디오 백업용 인라인 WAV")
    assert 'id="orderPushPromptTest"' in modal

    # 미러 모드에서는 두 버튼 모두 숨김
    assert "body.mirror-mode #orderPushTestBtn" in html
    assert "body.mirror-mode #orderPushPromptTest" in html

    # 이벤트 바인딩
    assert '$("orderPushTestBtn").addEventListener("click", handleOrderPushTestClick);' in html
    assert '$("orderPushPromptTest").addEventListener("click", handleOrderPushTestClick);' in html


def test_order_push_test_click_flow_permission_server_test_and_local_fallback(client):
    html = _chat_html(client)
    fn = _block(html, "async function handleOrderPushTestClick() {", "// 🔔 인라인 WAV data URI")
    # 미러 모드·쿨다운 가드
    assert "if (mirror.active) return;" in fn
    assert "if (orderPushTest.busy || now - orderPushTest.lastAt < orderPushTest.cooldownMs) return;" in fn
    assert "setOrderPushTestBusy(true);" in fn
    # ① 알림 권한 없으면 권한 요청 + enableOrderPush(handleOrderPushClick) 흐름
    assert 'if (notificationPermission() === "default") {' in fn
    assert "await requestNotificationPermissionIfSupported();" in fn
    assert "await handleOrderPushClick({ silent: true });" in fn
    assert "!orderPushEnabledFor(orderId) && orderPushSupported() && !isIosNonStandalone()" in fn
    # ② POST /api/orders/{order_id}/push/test + token
    assert '"/api/orders/" + encodeURIComponent(orderId) + "/push/test"' in fn
    assert "body: JSON.stringify({ token: token })" in fn
    # ③ sent > 0 안내
    assert "const sent = Number((data && data.sent) || 0);" in fn
    assert "테스트 알림을 보냈어요! 잠금화면·소리를 확인해 주세요. (안 울리면 무음·방해 금지 해제)" in fn
    # ④ 0건/실패면 로컬 알림 폴백 + 결과 안내
    assert "const localShown = await showLocalOrderPushTest(orderId);" in fn
    assert 'if (perm === "denied")' in fn
    assert "알림 권한을 허용한 뒤 다시 눌러 주세요." in fn
    # ⑤ 쿨다운 뒤 버튼 재활성화
    assert "}, orderPushTest.cooldownMs);" in fn
    assert "let orderPushTest = { busy: false, lastAt: 0, cooldownMs: 3000 };" in html

    local_fn = _block(html, "async function showLocalOrderPushTest(orderId) {", "// 🔔 [🔔 알림 소리 테스트]")
    assert 'if (reg && typeof reg.showNotification === "function") {' in local_fn
    assert "await reg.showNotification(title, options);" in local_fn
    assert "🔔 우리약국 알림 테스트" in local_fn
    assert "이 알림이 소리와 함께 보이면 준비 완료입니다!" in local_fn


def test_inline_js_parses_with_esprima_inapp_and_push_test(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
