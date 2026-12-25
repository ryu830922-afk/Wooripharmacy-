# -*- coding: utf-8 -*-
"""실제 배달K 데이터로 자체 주문 웹(/chat · /admin · /api/*)을 끝까지 검증하는 스크립트.

- 로컬 uvicorn 을 임시 SQLite 경로로 띄워 실제 배달K 데이터(매장 7537)로 주문을 만든다.
- ANTHROPIC_API_KEY 없이 실행하므로 /api/chat 은 친절한 'missing_api_key' 응답을 확인한다.
- 서버를 껐다 켜도 주문이 남는지(SQLite 영속성)까지 확인한다.

실행:
    python3 verify_web_live.py [--port 8767]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from deliveryk import DeliveryKClient  # noqa: E402
import ai_chat  # noqa: E402
import ai_settings  # noqa: E402
import shop_policy  # noqa: E402

RESULTS = {"pass": 0, "fail": 0, "failures": []}


def expected_delivery_fee(distance_km_value):
    """정책 공식: 2.5km 이내 0동, 그 외 기본 30,000동 + 추가 2km당 10,000동."""
    if distance_km_value is None:
        return None
    if distance_km_value <= 2.5 + 1e-9:
        return 0
    steps = max(1, math.ceil((distance_km_value - 2.5) / 2.0 - 1e-9))
    return 30000 + (steps - 1) * 10000


def check(condition: bool, label: str) -> None:
    if condition:
        RESULTS["pass"] += 1
        print(f"  ✓ {label}")
    else:
        RESULTS["fail"] += 1
        RESULTS["failures"].append(label)
        print(f"  ✗ {label}")


def section(title: str) -> None:
    print(f"\n== {title}")


def mcp_call(client, name: str, arguments: dict, req_id: int = 1) -> dict:
    """MCP /mcp tools/call 응답의 JSON 텍스트를 dict 로 돌려준다."""
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
    resp.raise_for_status()
    text = resp.json()["result"]["content"][0]["text"]
    return json.loads(text)


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def start_server(
    port: int,
    extra_env: dict,
    fixed_vn_time: tuple[int, int, int, int, int, int] | None = (2026, 12, 21, 12, 0, 0),
) -> subprocess.Popen:
    """로컬 서버 기동.

    기본값은 호치민 시간 12:00(영업 중)으로 고정해, 실제 시각과 무관하게 주문 E2E 가 돌게 한다.
    fixed_vn_time=None 이면 shop_policy 시간 모킹 없이 실제 호치민 시각을 그대로 쓴다.
    """
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "ADMIN_PASSWORD", "MCP_AUTH_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "CLAUDE_MODEL", "GOONG_API_KEY"):
        env.pop(key, None)
    env.update({"PYTHONUNBUFFERED": "1", "LOG_LEVEL": "WARNING", "MCP_LOG_LEVEL": "WARNING"})
    env.update(extra_env)
    if fixed_vn_time is None:
        cmd = [
            sys.executable, "-m", "uvicorn", "server:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ]
    else:
        year, month, day, hour, minute, second = fixed_vn_time
        script = (
            "import sys; "
            f"sys.path.insert(0, {json.dumps(str(ROOT))}); "
            "from datetime import datetime, timedelta, timezone; "
            "import shop_policy; "
            "shop_policy.vn_now = lambda: datetime("
            f"{year}, {month}, {day}, {hour}, {minute}, {second}, tzinfo=timezone(timedelta(hours=7))); "
            "import uvicorn, server; "
            f"uvicorn.run(server.app, host='127.0.0.1', port={port}, log_level='warning')"
        )
        cmd = [sys.executable, "-c", script]
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 40
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read().decode("utf-8", "ignore") if proc.stdout else ""
            raise RuntimeError(f"서버가 일찍 종료됨 (code {proc.returncode}):\n{out[-2000:]}")
        try:
            resp = httpx.get(f"http://127.0.0.1:{port}/health", timeout=3)
            if resp.status_code == 200:
                return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    stop_server(proc)
    raise RuntimeError("서버가 제때 뜨지 않음")


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    port = args.port
    base = f"http://127.0.0.1:{port}"

    tmp_dir = tempfile.mkdtemp(prefix="woori-web-verify-")
    db_path = str(Path(tmp_dir) / "orders.db")
    env = {"ORDERS_DB_PATH": db_path}
    proc = None
    client = httpx.Client(base_url=base, timeout=60, follow_redirects=False)
    admin = httpx.Client(base_url=base, timeout=60, follow_redirects=False)

    try:
        section("1. 서버 기동 + /health · 루트")
        proc = start_server(port, env)
        health = client.get("/health").json()
        print("  /health →", health)
        check(health.get("status") == "ok" and health.get("shop_id") == "7537", "/health 정상")
        check(health.get("chat_endpoint") == "/chat" and health.get("admin_endpoint") == "/admin", "새 엔드포인트 안내")
        check(health.get("ai_chat") == "missing_api_key", "API 키 없으면 ai_chat=missing_api_key")
        check(health.get("goong_geocoding") == "not_configured", "/health goong_geocoding=not_configured (GOONG_API_KEY 미설정)")
        check(health.get("admin_password") == "default", "기본 관리자 비밀번호 사용 표시")

        root_json = client.get("/", headers={"Accept": "*/*"}).json()
        check(root_json.get("mcp_endpoint") == "/mcp", "루트 JSON 에 기존 /mcp 유지")
        root_browser = client.get("/", headers={"Accept": "text/html"})
        check(root_browser.status_code == 307 and root_browser.headers.get("location") == "/chat", "브라우저 루트 → /chat 리다이렉트")

        section("2. /chat · /admin HTML · /api/status")
        chat_html = client.get("/chat")
        check(chat_html.status_code == 200 and "우리약국" in chat_html.text and "/api/chat" in chat_html.text, "/chat HTML 200")
        check("welcome_notice" in chat_html.text and "welcome-notice" in chat_html.text, "/chat HTML 에 첫 인사 공지 박스 코드")
        check(
            'placeholder="필요한 약 및 증상 입력해주세요"' in chat_html.text
            and "약 이름이나 증상을 적어주세요" not in chat_html.text
            and ".composer textarea::placeholder { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }" in chat_html.text,
            "/chat 입력창 안내 문구 한 줄 '필요한 약 및 증상 입력해주세요'",
        )
        check("white-space: pre-line" in chat_html.text and "/shinhan-qr.jpg" in chat_html.text, "/chat HTML 에 줄바꿈 공지·VietQR 코드")
        check('data-payment="bank_transfer"' in chat_html.text and 'data-payment="cash"' in chat_html.text, "/chat HTML 에 결제수단 버튼(계좌이체/현금결제)")
        check("700-027-731495" in chat_html.text and "574401-01-310736" in chat_html.text, "/chat HTML 에 입금 계좌 안내")
        check("optionModal" in chat_html.text and "openOptionPicker" in chat_html.text and "/api/product/" in chat_html.text and "selected_options" in chat_html.text and "unit_price_vnd" in chat_html.text, "/chat HTML 에 조제약 옵션 선택 시트(증상·추가 약·추가 금액)")
        check(
            'id="productGuideModal"' in chat_html.text and 'id="pgGuide"' in chat_html.text and 'id="pgAdd"' in chat_html.text
            and "openProductGuide" in chat_html.text and 'encodeURIComponent(p.id) + "/guide"' in chat_html.text
            and "복용법 및 약 설명" in chat_html.text and "로딩 중..." in chat_html.text
            and "ℹ️ 복용법 보기" in chat_html.text and "🛒 장바구니 담기" in chat_html.text
            and ".pcard .thumb, .pcard .pname { cursor: pointer; }" in chat_html.text
            and 'el("div", "name pname"' in chat_html.text
            and 'if (ev.target === $("productGuideModal")) closeProductGuide();' in chat_html.text
            and "else if (productGuide) closeProductGuide();" in chat_html.text,
            "/chat HTML 에 상품 카드 클릭 → 복용법·약 설명 모달(#productGuideModal · /guide · Esc/배경 닫기)",
        )
        check("만나서 현금결제" in chat_html.text and "배달 시 결제" not in chat_html.text, "/chat HTML 결제수단은 계좌이체·만나서 현금결제 2종만 안내")
        check(
            'id="handoffField"' in chat_html.text and 'id="fHandoffType" name="handoff_type" type="hidden" value="direct"' in chat_html.text
            and 'data-handoff="direct"' in chat_html.text and "직접 받을게요" in chat_html.text
            and 'data-handoff="leave_at_door"' in chat_html.text and "맡겨주세요" in chat_html.text
            and 'id="roomNumberWrap"' in chat_html.text and 'id="fRoomNumber" name="room_number"' in chat_html.text
            and "예: 101동 1204호 / I동 502호" in chat_html.text and "추가 요청 메모 (선택)" in chat_html.text
            and "function setHandoffType(value)" in chat_html.text and "if (leaveBtn) leaveBtn.disabled = !canLeave;" in chat_html.text
            and 'const selected = (value === "leave_at_door" && canLeave) ? "leave_at_door" : "direct";' in chat_html.text
            and "맡겨주세요는 계좌이체 주문에서만 선택할 수 있습니다." in chat_html.text
            and "방·호실을 꼭 입력해 주세요." in chat_html.text and '$("fRoomNumber").focus();' in chat_html.text
            and 'payload.handoff_type = handoffType;' in chat_html.text
            and '$("handoffField").classList.toggle("hidden", selected === "pickup");' in chat_html.text,
            "/chat HTML 장바구니 수령 방법(직접 받을게요/맡겨주세요) · 계좌이체 전용 · 맡겨주세요 방·호실 필수",
        )
        qr_resp = client.get("/shinhan-qr.jpg")
        check(qr_resp.status_code == 200 and qr_resp.headers.get("content-type", "").startswith("image/jpeg") and len(qr_resp.content) > 1000, "GET /shinhan-qr.jpg 200 JPEG 이미지")
        admin_html = client.get("/admin")
        check(admin_html.status_code == 200 and "주문판" in admin_html.text and "/api/admin/login" in admin_html.text, "/admin HTML 200")
        check("AI 답변 설정" in admin_html.text and "/api/admin/ai-settings" in admin_html.text and "비우기" in admin_html.text, "/admin HTML 에 ⚙️ AI 답변 설정 폼")
        check(
            'id="aiAutoReplyEnabled"' in admin_html.text and 'id="aiAutoReplyState"' in admin_html.text
            and "OFF — 빠른질문만 자동·AI 답변 (자유 질문은 직원 직접 답변)" in admin_html.text
            and "ON — 전체 AI 자동 답변 (자유 질문도 AI가 답변)" in admin_html.text
            and "ai_auto_reply_enabled" in admin_html.text,
            "/admin HTML 에 AI 자동 답변 전역 스위치(OFF 빠른질문만 / ON 전체 AI)",
        )
        check('<textarea id="welcomeNotice"' in admin_html.text and 'maxlength="1000"' in admin_html.text, "/admin 첫 인사 공지 여러 줄 입력칸(최대 1,000자)")
        check("google.com/maps/search/?api=1&query=" in admin_html.text and "google.com/maps/dir/?api=1&origin=" in admin_html.text and "약국에서 거리·경로" in admin_html.text, "/admin 주문 주소 → 구글지도 링크·경로 버튼")
        check(
            "hasDeliveryCoords" in admin_html.text and 'order.delivery_lat + "," + order.delivery_lng' in admin_html.text
            and "encodeURIComponent(mapQuery)" in admin_html.text
            and 'query=" + encodeURIComponent(address)' not in admin_html.text
            and 'destination=" + encodeURIComponent(address)' not in admin_html.text,
            "/admin 구글지도 링크·경로 버튼은 배달 좌표(delivery_lat·delivery_lng)로 연다 (좌표 없을 때만 주소 텍스트)",
        )
        check("selected_options" in admin_html.text and "opt-line" in admin_html.text and "options_text" in admin_html.text, "/admin HTML 에 조제약 옵션 표시 코드")
        check("배달 구역 설정" in admin_html.text and "/api/admin/delivery-zones" in admin_html.text and "unpkg.com/leaflet@1.9.4" in admin_html.text and "zoneMap" in admin_html.text and "구역 완료·저장" in admin_html.text, "/admin HTML 에 🗺️ 배달 구역 설정(Leaflet 지도·그리기·저장)")
        check("996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000" in admin_html.text and "10.729335" in admin_html.text, "/admin 약국 출발지 주소·좌표")
        check(
            "📤 직원 공유(Zalo)" in admin_html.text and "share-act" in admin_html.text
            and "buildOrderShareText" in admin_html.text and "[우리약국 주문] " in admin_html.text
            and "navigator.share" in admin_html.text and "navigator.clipboard.writeText" in admin_html.text
            and "주문 내용이 복사되었습니다. Zalo에 붙여넣기 하세요!" in admin_html.text,
            "/admin HTML 에 📤 직원 공유(Zalo) 버튼·공유 텍스트·클립보드 복사 코드",
        )
        check(
            "function handoffLabel(order)" in admin_html.text and "handoff-box" in admin_html.text
            and 'return "맡겨주세요 (방·호실: " + (order.room_number || "-") + ")";' in admin_html.text
            and 'if (order.handoff_type === "direct") return "직접 받을게요";' in admin_html.text
            and "function stripHandoffNotePrefix(note)" in admin_html.text
            and '? "📦 수령 방법: " : "🏠 수령 방법: "' in admin_html.text,
            "/admin HTML 주문 카드·Zalo 공유에 수령 방법(직접 받을게요 / 맡겨주세요 + 방·호실) 표시",
        )
        check(
            "✏️ 금액 수정" in admin_html.text and "amount-form" in admin_html.text
            and "amount_adjustment_reason" in admin_html.text and "original_total_vnd" in admin_html.text
            and "openAmountEdit" in admin_html.text and "saveAmountEdit" in admin_html.text
            and '"/api/admin/orders/" + encodeURIComponent(orderId) + "/amount"' in admin_html.text,
            "/admin HTML 에 ✏️ 금액 수정 인라인 폼·API 호출",
        )
        check(
            "amount_adjustment_reason" in chat_html.text and "original_total_vnd" in chat_html.text
            and 'el("div", "t-opt", "금액 조정: " + order.amount_adjustment_reason)' in chat_html.text,
            "/chat HTML 주문 진행 상태에 금액 조정 사유·원래 금액 표시",
        )
        check("openPinMap" in chat_html.text and "pinModal" in chat_html.text and "/api/delivery-fee" in chat_html.text and "delivery_lat" in chat_html.text and "unpkg.com/leaflet@1.9.4" in chat_html.text, "/chat HTML 에 지도 핀 배달비 자동 계산(Leaflet 모달·/api/delivery-fee)")
        check("배달 주소 입력 / 지도에서 배달료 확인" in chat_html.text and "show_delivery_fee_button" in chat_html.text and "summary_message" in chat_html.text and "pin-summary" in chat_html.text, "/chat HTML 에 배달료 확인 버튼·50만동 기준 배달료 안내(summary_message) 표시")
        check("배달 받으실 주소나 아파트 이름을 입력하시거나 지도에서 위치를 찍어 주세요!" in chat_html.text and "isDeliveryFeeCheckMessage" in chat_html.text and "openDeliveryFeeAddressPrompt" in chat_html.text, "/chat HTML '배달료 확인' 버튼 → 즉시 주소 안내 말풍선 + 위치 입력 모달")
        check("quick_replies" in chat_html.text and "renderQuickReplies" in chat_html.text and "영업 및 배달시간" in chat_html.text and "조제약 원해요" not in chat_html.text and "조제약 주문하고 싶어요" not in chat_html.text, "/chat HTML 빠른 질문 버튼 동적 렌더링(기본값 영업 및 배달시간·배달받을 장소 배달료 확인 2개)")
        check(
            "sendMessage(chip.textContent, { quickReply: true })" in chat_html.text
            and 'body.source = "quick_reply"' in chat_html.text
            and "ai_auto_reply_enabled" in chat_html.text,
            "/chat HTML 빠른질문 클릭 시 source=quick_reply 전송 · ai_auto_reply_enabled 반영",
        )
        check(
            "지금 영업 중 · 배달 " in chat_html.text and "영업 종료 · " in chat_html.text
            and "지금은 영업·배달 가능 시간이 아닙니다. (영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무)" in chat_html.text
            and "CLOSED_HOURS_ORDER_MESSAGE" in chat_html.text and 'data.code === "closed_hours"' in chat_html.text
            and "resolveShopOpen" in chat_html.text and "info.is_open" in chat_html.text and "is_delivery_open" in chat_html.text,
            "/chat HTML 영업·배달 가능 시간 상태 배지·영업시간 외 주문 접수 차단 안내",
        )
        check("약추천 (증상말씀해주세요)" not in chat_html.text and "약추천 (증상말씀해주세요)" not in ai_settings.DEFAULT_QUICK_REPLIES and "감기약 추천해줘" not in chat_html.text, "/chat HTML 기본 빠른 질문에서 '약추천 (증상말씀해주세요)' 칩 제거")
        check('"약추천 (증상말씀해주세요)", "약 추천 (증상 말씀해주세요)"' in ai_chat.build_system_prompt() and ai_chat.is_delivery_fee_question("배달료 확인") is True and ai_chat.is_delivery_fee_question("배달받을 장소 배달료 확인") is True, "/api/chat 시스템 프롬프트 1단계 '약추천 (증상말씀해주세요)' + '배달받을 장소 배달료 확인' 버튼 트리거")
        check(
            all(label in chat_html.text for label in ("영업 및 배달시간", "배달받을 장소 배달료 확인"))
            and 'const DEFAULT_QUICK_REPLIES = ["영업 및 배달시간", "배달받을 장소 배달료 확인"];' in chat_html.text
            and "조제약 원해요" not in chat_html.text
            and "약국 직원상담\"];" not in chat_html.text
            and "약추천 (증상말씀해주세요)" not in chat_html.text
            and "배달가능지역" not in chat_html.text
            and ai_settings.DEFAULT_QUICK_REPLIES == [
                "영업 및 배달시간", "배달받을 장소 배달료 확인",
            ]
            and "조제약 원해요" not in ai_settings.DEFAULT_QUICK_REPLIES
            and "약국 직원상담" not in ai_settings.DEFAULT_QUICK_REPLIES
            and "약추천 (증상말씀해주세요)" not in ai_settings.DEFAULT_QUICK_REPLIES
            and "찾으시는 약이 없는 경우" not in ai_settings.DEFAULT_QUICK_REPLIES,
            "/chat HTML 기본 빠른 질문 2개 버튼 = '영업 및 배달시간'·'배달받을 장소 배달료 확인'만 유지, '조제약 원해요'·'약국 직원상담'·'약추천'·'찾으시는 약이 없는 경우'·'배달가능지역' 제외",
        )
        check(
            'compact.includes("배달료확인")' in chat_html.text and "const FREE_RADIUS_KM = 2.5;" in chat_html.text
            and "배달받을 장소 배달료 확인" in admin_html.text and "&#10;배달료 확인\"></textarea>" not in admin_html.text,
            "/chat·/admin HTML 빠른 질문 '배달받을 장소 배달료 확인' · 무료 반경 2.5km",
        )
        check(
            "PHARMACIST_CONNECT_MESSAGE = \"잠시만 기다려주세요. 직원분을 연결해 드리겠습니다.\"" in chat_html.text
            and "isPharmacistConnectMessage" in chat_html.text and "openPharmacistConnectPrompt" in chat_html.text
            and 'if (isPharmacistConnectMessage(message)) { openPharmacistConnectPrompt(message); return; }' in chat_html.text
            and chat_html.text.index("if (isPharmacistConnectMessage(message))") < chat_html.text.index('fetch("/api/chat"')
            and "약국직원상담" in chat_html.text and "직원상담" in chat_html.text and "notifyStaffRequest(message);" in chat_html.text,
            "/chat HTML '약국 직원상담' → AI 호출 없이 즉시 직원 연결 멘트 말풍선 · needs_staff 요청 (예전 문구 직접 입력 감지도 유지)",
        )
        check(
            "찾으시는 약이 없는 경우" not in ai_chat.build_system_prompt()
            and "[찾으시는 약이 없는 경우]" not in ai_chat.build_system_prompt()
            and '"약국 직원상담"' in ai_chat.build_system_prompt()
            and ai_chat.PHARMACIST_CONNECT_MESSAGE in ai_chat.build_system_prompt()
            and ai_chat.is_pharmacist_connect_request("찾으시는 약이 없는 경우") is True
            and ai_chat.is_pharmacist_connect_request("찾으시는약이 없는경우") is True
            and ai_chat.is_pharmacist_connect_request("약국 직원상담") is True
            and ai_chat.is_pharmacist_connect_request("직원상담") is True
            and ai_chat.is_pharmacist_connect_request("타이레놀 재고가 없나요?") is False,
            "/api/chat 시스템 프롬프트 '약국 직원상담' 직원 연결 규칙(삭제된 '찾으시는 약이 없는 경우' 버튼 언급 없음 · 직접 입력 감지는 유지)",
        )
        check(
            ai_chat.NOT_AVAILABLE_MESSAGE == "저희 약국에는 해당 약이 없습니다."
            and '오직 정확히 "저희 약국에는 해당 약이 없습니다." 이 한 문장만 답하세요' in ai_chat.build_system_prompt()
            and '검색 결과에 이름만 비슷하게 걸린 다른 제품' in ai_chat.build_system_prompt()
            and ai_chat.normalize_chat_reply(
                "매장 메뉴에 있는지 먼저 확인해 볼게요. 저희 약국에는 해당 약이 없습니다. "
                "아래 [찾으시는 약이 없는 경우] 버튼으로 직원 상담을 요청하세요."
            ) == ai_chat.NOT_AVAILABLE_MESSAGE
            and "찾으시는 약이 없는 경우" not in ai_chat.normalize_chat_reply(
                "아래 [찾으시는 약이 없는 경우] 버튼으로 직원 상담을 요청하세요."
            ),
            "/api/chat 미보유 약품은 '저희 약국에는 해당 약이 없습니다.' 한 문장만 안내 · 삭제된 버튼 언급 제거",
        )
        check(
            ai_chat._requested_product_term("목앤스프레이 있나요?") == "목앤스프레이"
            and ai_chat.is_unavailable_specific_product_request(
                "목앤스프레이 있나요?",
                [
                    {"name": "베타딘 목 스프레이", "category_name": "기침,가래 목 감기약"},
                    {"name": "유지카 목 스프레이", "category_name": "기침,가래 목 감기약"},
                ],
                ["search_menu"],
            ) is True
            and ai_chat.is_unavailable_specific_product_request(
                "목앤스프레이 있나요?",
                [{"name": "목앤스프레이", "category_name": "기침,가래 목 감기약"}],
                ["search_menu"],
            ) is False
            and '손님이 "목앤스프레이 있나요?"처럼 특정 브랜드·제품명을 콕 집어 물으면 그 제품명을 그대로 search_menu(query="목앤스프레이")로 검색하세요' in ai_chat.build_system_prompt()
            and '"목 스프레이"처럼 띄어 쓰거나 일반 명사로 바꿔 검색하지 마세요' in ai_chat.build_system_prompt()
            and "베타딘 목 스프레이·유지카 목 스프레이·프로폴리스 스프레이 등" in ai_chat.build_system_prompt(),
            "특정 브랜드(목앤스프레이) 유무 문의 — 다른 브랜드 제품만 검색되면 '저희 약국에는 해당 약이 없습니다.' 한 문장 · 다른 브랜드 대체 나열 금지",
        )
        check(
            ai_chat.ingredient_base_query("철분제") == "철분"
            and ai_chat.ingredient_base_query("칼슘제") == "칼슘"
            and ai_chat.ingredient_base_query("마그네슘제") == "마그네슘"
            and ai_chat.ingredient_base_query("비타민제") == "비타민"
            and ai_chat.ingredient_base_query("유산균제") == "유산균"
            and ai_chat.ingredient_base_query("목앤스프레이") == ""
            and all(
                ai_chat.is_unavailable_specific_product_request(
                    msg, [{"name": "바코민 헤비트 (엽산, 철분, 멀티비타민 60정)", "category_name": "건강기능식품/마시는수액"}], ["search_menu"]
                ) is False
                for msg in (
                    "철분제 있나요?", "칼슘제 있나요?", "영양제 있나요?", "유산균 있나요?", "소화제 있나요?",
                    "지사제 있나요?", "해열제 있나요?", "진통제 있나요?", "간영양제 있나요?", "숙취해소제 있나요?",
                )
            )
            and ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", [], ["search_menu"]) is True
            and ai_chat.is_unavailable_specific_product_request("졸피뎀 있나요?", [], ["search_menu"]) is True,
            "~제·~약 성분·효능 명사(철분제·칼슘제·영양제·유산균·소화제·지사제·해열제·진통제·간영양제·숙취해소제)는 미보유 가드 제외 · 목앤스프레이·졸피뎀은 유지",
        )
        check(
            all(
                ai_chat.is_symptom_or_condition_query(msg) is True
                and ai_chat.is_unavailable_specific_product_request(msg, [], ["search_menu"]) is False
                and ai_chat.is_unavailable_specific_product_request(
                    msg,
                    [{"name": "베타딘 목 스프레이", "category_name": "기침,가래 목 감기약"}],
                    ["get_category_items", "search_menu", "get_shop_info"],
                ) is False
                for msg in (
                    "어깨결림 있어요", "근육통 있어요", "편두통 있어요", "설사 있어요",
                    "어지럼증 있어요", "두통 있어요", "복통 있어요", "목통증 있어요",
                )
            )
            and ai_chat.is_unavailable_specific_product_request("목앤스프레이 있나요?", [], ["search_menu"]) is True
            and ai_chat.is_unavailable_specific_product_request("졸피뎀 있나요?", [], ["search_menu"]) is True,
            "증상·질환 문의('어깨결림 있어요'·'근육통 있어요'·'편두통 있어요'·'설사 있어요'·'어지럼증 있어요' 등)는 미보유 특정 제품 가드 제외 · 목앤스프레이·졸피뎀은 유지",
        )
        check(
            "## 빈혈 · 간영양제 · 숙취해소제 추천 규칙" in ai_chat.build_system_prompt()
            and "바코민 헤비트 (엽산, 철분, 멀티비타민 60정)를 최우선으로 추천" in ai_chat.build_system_prompt()
            and "밀크씨슬, 우루사, 아티소를 함께 우선 추천" in ai_chat.build_system_prompt()
            and "숙취해소제(숙취해소제 combo 1·2, 컨디션 등)와 아티소(아티소 DHG·아티소 BMT PREMIUM)를 함께 우선 추천" in ai_chat.build_system_prompt()
            and "## 이번 손님 메시지 — 빈혈 증상 감지" in ai_chat.build_system_prompt(user_message="빈혈 증상")
            and "## 이번 손님 메시지 — 간영양제 문의 (밀크씨슬 · 우루사 · 아티소 우선)" in ai_chat.build_system_prompt(user_message="간영양제 추천해줘")
            and "## 이번 손님 메시지 — 숙취해소제 문의 (숙취해소제 · 아티소 함께)" in ai_chat.build_system_prompt(user_message="숙취해소제 추천해줘")
            and ai_chat.should_show_severe_symptom_button(
                "아티소 있나요?", [{"id": "1", "name": "아티소 DHG 한 박스 (10개입) / actiso", "category_name": "숙취해소제/아티소"}], "아티소 DHG 한 박스를 추천해요."
            ) is False
            and ai_chat.should_show_severe_symptom_button(
                "철분제 있나요?", [{"id": "2", "name": "바코민 헤비트 (엽산, 철분, 멀티비타민 60정)", "category_name": "건강기능식품/마시는수액"}], "바코민 헤비트를 추천해요."
            ) is False
            and ai_chat.should_show_severe_symptom_button(
                "간영양제 추천해줘", [{"id": "3", "name": "밀크씨슬 SHINCARE LIVER  한박스 90정", "category_name": "건강기능식품/마시는수액"}], "밀크씨슬, 우루사, 아티소를 추천해요."
            ) is False
            and ai_chat.should_show_severe_symptom_button(
                "숙취해소제 있나요?", [{"id": "4", "name": "숙취해소제 combo 1", "category_name": "숙취해소제/아티소"}], "숙취해소제 combo 1을 추천해요."
            ) is False,
            "빈혈·간영양제·숙취해소제 추천 규칙 · 영양제/건강기능식품/음료 문의에는 조제약 추천 버튼 미표시",
        )
        check(
            ai_chat.is_multivitamin_request("종합영양제 추천해줘")
            and ai_chat.is_multivitamin_request("멀티 비타민")
            and ai_chat.MULTIVITAMIN_QUESTION_TEXT
            == "복용하실 분의 나이와 성별을 알려주시면(예: 30대 여성, 50대 남성) 딱 맞는 멀티비타민을 추천해 드릴게요!"
            and "## 이번 손님 메시지 — 종합영양제/멀티비타민 (1단계: 나이·성별 먼저 확인)"
            in ai_chat.build_system_prompt(user_message="종합영양제 추천해줘")
            and ai_chat.extract_age_sex_profile("50대 남성")["is_senior"]
            and ai_chat.extract_age_sex_profile("50대 남성")["gender"] == "male"
            and ai_chat.extract_age_sex_profile("30대 여자")["gender"] == "female"
            and ai_chat.extract_age_sex_profile("7살 여아")["is_child"]
            and ai_chat.select_product_cards(
                [{"id": "1", "name": "Centrum Silver 50+   센트륨 50세이상 섭취  1박스 30정", "category_name": "건강기능식품/마시는수액", "status": "판매중", "in_stock": True}],
                ai_chat.MULTIVITAMIN_QUESTION_TEXT,
            ) == []
            and "## 이번 손님 메시지 — 종합영양제/멀티비타민 맞춤 추천 (2단계: 나이·성별 확인됨)"
            in ai_chat.build_system_prompt(user_message="50대 남성", symptom_context="종합영양제 추천해줘")
            and "## 종합영양제 · 멀티비타민 나이·성별 맞춤 추천 · 어린이 영양제 규칙" in ai_chat.build_system_prompt()
            and ai_chat.is_unavailable_specific_product_request("종합비타민 있나요?", [], ["search_menu"]) is False
            and ai_chat.is_child_supplement_request("어린이 영양제 추천해줘")
            and "## 이번 손님 메시지 — 어린이 영양제 (텐텐츄정 · 챔큐 비타시럽 우선)"
            in ai_chat.build_system_prompt(user_message="어린이 영양제 추천해줘")
            and "챔프비타" in ai_chat.build_system_prompt()
            and ai_chat.should_show_severe_symptom_button(
                "어린이 영양제 추천해줘",
                [{"id": "1", "name": "챔큐 비타시럽 어린이 종합영양 1박스 10포", "category_name": "어린이영양제"}],
                "챔큐 비타시럽 어린이 종합영양 1박스 10포를 추천해요.",
            ) is False,
            "종합영양제·멀티비타민 2단계(1단계 나이·성별 질문 카드 0개 → 2단계 나이·성별 맞춤) · 어린이 영양제(텐텐츄정·챔큐 비타시럽) 규칙",
        )
        check(
            ai_chat.is_mosquito_query("모기 기피제 추천해줘")
            and ai_chat.is_mosquito_query("벌레 물렸을 때")
            and ai_chat.is_mosquito_query("모기 물렸을 때")
            and not ai_chat.is_mosquito_query("두통이 있어요")
            and "## 모기 기피제 · 벌레 물림 규칙 (일반제품만 · 조제약 절대 금지)" in ai_chat.build_system_prompt()
            and "## 이번 손님 메시지 — 모기 기피제·벌레 물림 문의 (일반제품만 · 조제약 절대 금지)"
            in ai_chat.build_system_prompt(user_message="모기 기피제 추천해줘")
            and ai_chat.recovery_categories_for_turn("모기 물렸어요") == [ai_chat.MOSQUITO_CATEGORY_NAME]
            and ai_chat.recovery_categories_for_turn(
                ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE, symptom_context="모기 물렸어요", is_compounded=True
            ) == [ai_chat.MOSQUITO_CATEGORY_NAME]
            and ai_chat.should_show_severe_symptom_button(
                "모기 물렸을 때",
                [{"id": "1", "name": "버물리키드 25g", "category_name": "벌레물렸을때바르는약/모기기피제/개미약"}],
                "버물리키드를 추천해요.",
            ) is False
            and ai_chat.should_show_severe_symptom_button(
                "모기 기피제 추천해줘",
                [{"id": "2", "name": "레모스 라벤더 모기 기피제 스프레이 150ml/병", "category_name": "벌레물렸을때바르는약/모기기피제/개미약"}],
                "레모스 모기 기피제를 추천해요.",
            ) is False,
            "모기 기피제·벌레 물림 문의 — 일반제품만 · 조제약 금지 · 조제약 버튼 미표시",
        )
        check(
            len(ai_chat.ADULT_COMPOUNDED_INDICATIONS) == 24
            and [code for code, _n, _k in ai_chat.ADULT_COMPOUNDED_INDICATIONS] == [f"L{i}" for i in range(1, 25)]
            and all(
                ai_chat.has_adult_compounded_indication(msg)
                for msg in (
                    "감기", "몸살이 나요", "기침", "가래", "콧물", "목통증", "인후통", "열이 나요", "두통이 있어요",
                    "편두통", "장염", "설사만 있어요", "복통", "위경련", "소화불량", "속쓰림", "구내염", "눈다래끼",
                    "결막염", "방광염", "질염", "피부염", "두드러기", "대상포진", "여드름", "치질", "관절염좌",
                    "근육통", "담 걸렸어요", "허리디스크", "통풍",
                )
            )
            and all(
                not ai_chat.has_adult_compounded_indication(msg)
                for msg in (
                    "모기 기피제 추천해줘", "벌레 물렸어요", "모기 물렸을 때", "아티소 있나요?", "비타민D 있어요?",
                    "종합영양제 추천해줘", "어린이 영양제 추천해줘", "상처연고 추천해줘", "타이레놀 있어요?",
                )
            )
            and ai_chat.should_show_severe_symptom_button(
                "두통이 있어요", [{"id": "1", "name": "타이레놀 500mg", "category_name": "진통해열/소염제"}], "타이레놀 500mg을 추천해요."
            ) is True
            and ai_chat.should_show_severe_symptom_button(
                "관절염좌로 아파요", [{"id": "1", "name": "타이레놀 500mg", "category_name": "진통해열/소염제"}], "타이레놀 500mg을 추천해요."
            ) is True
            and ai_chat.should_show_severe_symptom_button(
                "타이레놀 있어요?", [{"id": "1", "name": "타이레놀 500mg", "category_name": "진통해열/소염제"}], "타이레놀 500mg을 추천해요."
            ) is False
            and ai_chat.should_show_severe_symptom_button(
                "상처연고 추천해줘", [{"id": "1", "name": "마데카솔연고", "category_name": "약성분연고 및 크림/무좀약/비판텐제품"}], "마데카솔연고를 추천해요."
            ) is False,
            "'증상이 심한 경우' 버튼 — 배달K 성인 조제약 24종(L1~L24) 증상 화이트리스트 · 모기·영양제·상처연고·단순 구매 제외",
        )
        check(
            "show_severe_symptom_button" in chat_html.text and ".severe-symptom-btn" in chat_html.text
            and 'const SEVERE_SYMPTOM_BUTTON_LABEL = "💊 증상이 심한 경우 (조제약 추천)";' in chat_html.text
            and 'const SEVERE_SYMPTOM_BUTTON_MESSAGE = "증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.";' in chat_html.text
            and "sendMessage(SEVERE_SYMPTOM_BUTTON_MESSAGE)" in chat_html.text
            and 'addMessage("assistant", reply, data.products || [], null, !!data.show_delivery_fee_button, !!data.show_severe_symptom_button, data.action_buttons || []);' in chat_html.text,
            "/chat HTML AI 답변 아래 '💊 증상이 심한 경우 (조제약 추천)' 버튼(클릭 시 조제약 추천 메시지 전송)",
        )
        check(
            ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE in ai_chat.build_system_prompt()
            and ai_chat.is_compounded_request(ai_chat.SEVERE_SYMPTOM_BUTTON_MESSAGE) is True
            and ai_chat.is_compounded_request("조제약 원해요") is True
            and ai_chat.is_compounded_request("두통이 있어요") is False
            and ai_chat.should_show_severe_symptom_button("두통이 있어요", [{"id": "1", "name": "타이레놀", "category_name": "진통해열/소염제"}], "타이레놀을 추천해요.") is True,
            "/api/chat 일반의약품 추천 카드 → '증상이 심한 경우' 버튼 플래그 판정",
        )
        check('id="quickReplies"' in admin_html.text and "빠른 질문 버튼 (한 줄에 하나씩, 최대 8개)" in admin_html.text and "quick_replies" in admin_html.text and "영업 및 배달시간&#10;배달받을 장소 배달료 확인" in admin_html.text and "조제약 원해요" not in admin_html.text and "약국 직원상담" not in admin_html.text and "찾으시는 약이 없는 경우" not in admin_html.text and "약추천 (증상말씀해주세요)" not in admin_html.text, "/admin HTML 빠른 질문 버튼 입력칸(기본 2개 버튼 안내 — '조제약 원해요'·'약국 직원상담'·'약추천'·'찾으시는 약이 없는 경우' 제외)")
        check(
            ai_chat.is_throat_pain_symptom("목통증") is True
            and ai_chat.is_throat_pain_symptom("목이 아파요") is True
            and ai_chat.is_throat_pain_symptom("목 따가워요") is True
            and ai_chat.is_throat_pain_symptom("인후통") is True
            and ai_chat.is_throat_pain_symptom("침 삼킬 때 아파요") is True
            and ai_chat.is_throat_pain_symptom("두통이 있어요") is False
            and 'get_category_items(category_name="기침,가래 목 감기약")' in ai_chat.build_system_prompt()
            and "화이투벤 코프연질캡슐" in ai_chat.build_system_prompt()
            and "## 이번 손님 메시지 — 목 통증·목감기 증상 감지" in ai_chat.build_system_prompt(user_message="목통증"),
            "목 통증·목감기 증상 → '기침,가래 목 감기약'(목감기 코너) 코프류 우선 시스템 프롬프트·동적 안내",
        )
        check(
            ai_chat.is_pain_fever_symptom("두통이 있어요") is True
            and ai_chat.is_pain_fever_symptom("열이 나요") is True
            and ai_chat.is_pain_fever_symptom("몸살에 열도 나요") is True
            and ai_chat.is_momsal_only_symptom("몸살만 있어요") is True
            and ai_chat.is_momsal_only_symptom("근육통만 있어요") is True
            and ai_chat.is_momsal_only_symptom("몸살에 열도 나요") is False
            and ai_chat.symptom_turn_hint("아이 열이 나요") == ""
            and 'get_category_items(category_name="진통해열/소염제")' in ai_chat.build_system_prompt()
            and "몸살감기약 combo" in ai_chat.build_system_prompt()
            and "## 이번 손님 메시지 — 두통·몸살·열 증상 감지" in ai_chat.build_system_prompt(user_message="두통이 있어요")
            and "## 이번 손님 메시지 — 단독 몸살·몸살기운 감지" in ai_chat.build_system_prompt(user_message="몸살만 있어요"),
            "두통·몸살·열 → 진통소염제 코너 / 단독 몸살 → 탁센 나프록센·몸살감기약 combo 규칙",
        )
        check(
            ai_chat.is_diarrhea_only_symptom("설사만 있어요") is True
            and ai_chat.is_diarrhea_only_symptom("설사") is True
            and ai_chat.is_diarrhea_only_symptom("속쓰림, 설사, 열") is False
            and 'get_category_items(category_name="설사 지사제/위경련 및 복통약")' in ai_chat.build_system_prompt()
            and "장염약 1일 3회/2일분 (증상체크필수)(L9)" in ai_chat.build_system_prompt()
            and "## 이번 손님 메시지 — 설사 단독 증상 감지 (지사제 일반의약품 우선)" in ai_chat.build_system_prompt(user_message="설사만 있어요")
            and "## 이번 손님 메시지 — 설사가 있는 조제약 추천 (장염약 우선)" in ai_chat.build_system_prompt(
                user_message="조제약 추천이 없는데", symptom_context="속쓰림, 설사, 열 조제약 추천이 없는데"
            ),
            "설사 단독 → 지사제 우선 / 설사 조제약 → 장염약 우선 규칙",
        )
        check(
            ai_chat.is_under3_child_inquiry("24개월 아이 조제약 가능해요?") is True
            and ai_chat.is_under3_child_inquiry("만 2세 조제약") is True
            and ai_chat.is_under3_child_inquiry("만 3세 미만") is True
            and ai_chat.is_under3_child_inquiry("36개월 미만") is True
            and ai_chat.is_under3_child_inquiry("돌 아기 감기") is True
            and ai_chat.is_under3_child_inquiry("만 3세 이상") is False
            and ai_chat.is_under3_child_inquiry("12세 아이 열") is False
            and ai_chat.UNDER3_COMPOUNDED_MESSAGE == "저희 약국은 만 3세 이상부터 조제약이 가능하여, 만 3세 미만 아이는 약국에서 조제약이 불가능합니다. 병원에서 의사 진료를 받아보시길 바랍니다."
            and ai_chat.UNDER3_COMPOUNDED_MESSAGE in ai_chat.build_system_prompt()
            and ai_chat.should_show_severe_symptom_button("24개월 아이 조제약", [], "증상이 심한 경우 버튼") is False,
            "만 3세 미만 영유아 문의 → 조제약 불가 안내 문구·버튼 없음",
        )
        check(
            ai_chat.INSOMNIA_HOSPITAL_MESSAGE == "심한 불면증은 신경과나 정신과 진료 보시고 약 처방 받으세요"
            and ai_chat.INSOMNIA_HOSPITAL_MESSAGE in ai_chat.build_system_prompt()
            and "내과·일반·소아·피부과 병원을 권하지 말고" in ai_chat.build_system_prompt()
            and ai_chat.is_insomnia_related("불면증") is True
            and ai_chat.is_insomnia_related("졸피뎀 있나요?") is True
            and ai_chat.is_insomnia_related("두통이 있어요") is False
            and ai_chat.hospital_turn_hint("불면증 병원 추천해줘") == ai_chat.INSOMNIA_HOSPITAL_TURN_HINT
            and ai_chat.hospital_turn_hint("병원 추천해줘", "졸피뎀 있나요? 병원 추천해줘") == ai_chat.INSOMNIA_HOSPITAL_TURN_HINT
            and "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" in ai_chat.build_system_prompt(
                user_message="병원 추천해줘", symptom_context="졸피뎀 있나요? 병원 추천해줘"
            )
            and ai_chat.hospital_turn_hint("피부과 병원 추천해줘") == ai_chat.HOSPITAL_RECOMMEND_TURN_HINT,
            "심한 불면증·수면제(졸피뎀) 처방 관련 병원 안내 → 내과·일반·피부과 대신 '심한 불면증은 신경과나 정신과 진료 보시고 약 처방 받으세요'",
        )
        check(
            ai_chat.hospital_turn_hint("졸피뎀 있나요?") == ""
            and ai_chat.hospital_turn_hint("스틸녹스 있어요?") == ""
            and ai_chat.hospital_turn_hint("수면제 있나요?") == ""
            and "## 이번 손님 문의 — 심한 불면증·수면제 처방 관련 병원 안내" not in ai_chat.build_system_prompt(user_message="졸피뎀 있나요?")
            and "## 미보유 약품 (매장에 없는 약 — 최우선 규칙)" in ai_chat.build_system_prompt(user_message="졸피뎀 있나요?")
            and "\"졸피뎀 있나요?\"·\"스틸녹스 있어요?\"·\"수면제 있나요?\"처럼 약의 유무·재고만 묻는 질문에서는 병원 추천·불면증 진료 안내를 하지 마세요" in ai_chat.build_system_prompt(user_message="졸피뎀 있나요?")
            and ai_chat.hospital_turn_hint("졸피뎀 처방 받을 수 있나요?") == ai_chat.INSOMNIA_HOSPITAL_TURN_HINT
            and ai_chat.hospital_turn_hint("수면제는 어느 과에서 처방받나요?") == ai_chat.INSOMNIA_HOSPITAL_TURN_HINT,
            "졸피뎀 재고 문의 vs 불면증 병원·진료 안내 구분 — 단순 유무 질문에는 병원 안내 없이 '저희 약국에는 해당 약이 없습니다.' 한 문장",
        )
        check(
            shop_policy.ORDER_HOURS_GUIDE_TEXT == "배달 가능 시간(월~토 08:00~21:40)에만 주문이 가능하며, 영업시간 외 및 일요일 정기휴무에는 주문이 어렵습니다."
            and shop_policy.ORDER_HOURS_GUIDE_TEXT in shop_policy.BUSINESS_HOURS_POLICY_TEXT
            and shop_policy.ORDER_HOURS_GUIDE_TEXT in ai_chat.build_system_prompt()
            and "AI 약 상담·증상 질문·장바구니 담기는 가능합니다" not in ai_chat.build_system_prompt()
            and "장바구니 담기는 계속 가능" not in ai_chat.build_system_prompt()
            and "약 상담과 장바구니 담기는 언제든" not in ai_chat.build_system_prompt()
            and "언제든 가능" not in ai_chat.build_system_prompt()
            and "AI 약 상담·증상 질문·장바구니 담기는 그대로 가능" not in chat_html.text
            and "상담·증상" not in shop_policy.BUSINESS_HOURS_POLICY_TEXT,
            "영업·배달시간 안내 — 영업시간 외·일요일 '약 상담·장바구니 언제든 가능' 표현 제거 · '배달 가능 시간(월~토 08:00~21:40)에만 주문이 가능하며, 영업시간 외 및 일요일 정기휴무에는 주문이 어렵습니다.'로 통일",
        )
        check(
            set(ai_chat.recovery_categories_for_turn("속쓰림, 설사, 열"))
            == {"진통해열/소염제", "설사 지사제/위경련 및 복통약", "제산제/역류성식도염/소화제"}
            and ai_chat.recovery_categories_for_turn("조제약 추천이 없는데", "속쓰림, 설사, 열") == ["증상별 조제약"]
            and {c["id"] for c in ai_chat.select_product_cards(
                [
                    {"id": "801", "name": "개비스콘 듀얼 액션 Gaviscon 1포 10ml (유통기한 2028-02-19)", "price_vnd": 10000, "status": "판매중", "in_stock": True, "stock": 364},
                    {"id": "802", "name": "알마겔현탁액 1포(제산제)", "price_vnd": 5000, "status": "판매중", "in_stock": True, "stock": 73},
                    {"id": "811", "name": "스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16)", "price_vnd": 12000, "status": "판매중", "in_stock": True, "stock": 160},
                    {"id": "101", "name": "타이레놀 500mg(진통해열제)", "price_vnd": 90000, "status": "판매중", "in_stock": True, "stock": 20},
                ],
                "**속쓰림**에는 **개비스콘 듀얼 액션 Gaviscon 1포 10ml**와 **알마겔현탁액 1포(제산제)**, "
                "**설사**에는 **스멕타(지사제) Smecta Go 1포**, **열**에는 **타이레놀 500mg**을 추천해요. "
                "아래 '증상이 심한 경우' 버튼을 눌러 주세요.",
            )} == {"801", "802", "811", "101"}
            and ai_chat.should_show_severe_symptom_button(
                "속쓰림, 설사, 열", [], "아래 '증상이 심한 경우' 버튼을 눌러 주세요."
            ) is True,
            "복합 증상 상품 카드 매칭·보강 조회 카테고리·조제약 버튼 누락 방지",
        )
        status = client.get("/api/status").json()
        check(status.get("ai_configured") is False and status.get("chat_model") == "claude-sonnet-5-5", "/api/status: AI 미설정·기본 모델")

        section("3. /api/shop 실제 배달K 데이터")
        shop_resp = client.get("/api/shop")
        shop = shop_resp.json()
        print("  /api/shop →", {k: shop.get(k) for k in ("ok", "status")})
        check(shop_resp.status_code == 200 and shop.get("ok") is True, "/api/shop 200")
        check(shop.get("shop", {}).get("name") == "우리약국(호치민)", "상호 우리약국(호치민)")
        check(shop.get("hours", {}).get("open") == "08:00" and shop.get("hours", {}).get("close") == "22:00", "영업시간 08:00~22:00")
        check(shop.get("is_open") is True and shop.get("is_delivery_open") is True, "/api/shop is_open·is_delivery_open=True (월요일 12:00 고정)")
        check(
            shop.get("business_hours_label") == "08:00~22:00" and shop.get("delivery_hours_label") == "08:00~21:40"
            and shop.get("business_hours_full_label") == "영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무",
            "/api/shop business_hours_label 08:00~22:00 · delivery_hours_label 08:00~21:40 · full_label",
        )
        check(
            shop.get("business_hours", {}).get("is_open") is True
            and shop.get("business_hours", {}).get("is_delivery_open") is True
            and shop.get("business_hours", {}).get("timezone") == "Asia/Ho_Chi_Minh"
            and shop.get("business_hours", {}).get("start") == "08:00"
            and shop.get("business_hours", {}).get("end") == "22:00"
            and shop.get("business_hours", {}).get("delivery_start") == "08:00"
            and shop.get("business_hours", {}).get("delivery_end") == "21:40"
            and shop.get("business_hours", {}).get("weekly_holiday_text") == "일요일 정기휴무"
            and shop.get("business_hours", {}).get("weekly_holiday_start_date") == "2027-01-03"
            and shop.get("order_policy", {}).get("business_hours_label") == "08:00~22:00"
            and shop.get("order_policy", {}).get("delivery_hours_label") == "08:00~21:40",
            "/api/shop business_hours 상태(영업 08:00~22:00 · 배달 08:00~21:40 · 일요일 정기휴무)",
        )
        check("delivery_fee_vnd" in shop.get("delivery", {}), "배달비 필드 있음")
        check(
            shop.get("delivery", {}).get("delivery_fee_text")
            == "호치민 전역 배달 가능 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · 빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동",
            "배달비 정책: 호치민 전역 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · 빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동",
        )
        check(
            shop.get("delivery", {}).get("delivery_max_fee_vnd") == 100000
            and shop.get("delivery", {}).get("delivery_vinhomes_grand_park_fee_vnd") == 80000
            and shop.get("order_policy", {}).get("delivery_max_fee_vnd") == 100000
            and shop.get("order_policy", {}).get("delivery_vinhomes_grand_park_fee_vnd") == 80000,
            "최대 100,000동 상한 · 빈홈 그랜드파크 80,000동 정책",
        )
        check(shop.get("delivery", {}).get("min_order_vnd") == 100000, "최소주문금액 100,000동")
        check(
            shop.get("order_policy", {}).get("pickup_min_order_vnd") == 0
            and shop.get("order_policy", {}).get("pickup_min_order_text") == "제한 없음"
            and "포장·방문예약" in shop.get("order_policy", {}).get("pickup_min_order_policy", ""),
            "order_policy: 포장·방문예약 최소주문금액 제한 없음 (0동)",
        )
        check(shop.get("order_policy", {}).get("delivery_free_radius_km") == 2.5, "order_policy 2.5km")
        check(shop.get("delivery", {}).get("delivery_zone_free_min_vnd") == 500000 and shop.get("delivery", {}).get("delivery_over_step_vnd") == 10000, "지정 구역 500,000동·2km당 10,000동 정책")
        check(shop.get("delivery", {}).get("delivery_base_fee_vnd") == 30000 and shop.get("order_policy", {}).get("delivery_base_fee_vnd") == 30000, "배달비 기본 30,000동 정책")
        check(shop.get("delivery", {}).get("shop_address") == "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000", "약국 출발지 주소")
        check(shop.get("order_policy", {}).get("payment_accounts", {}).get("vietnam", {}).get("account_number") == "700-027-731495", "order_policy 베트남 계좌")
        check(shop.get("order_policy", {}).get("payment_accounts", {}).get("korea", {}).get("account_number") == "574401-01-310736", "order_policy 한국 계좌")
        check("주문을 취소" in shop.get("order_policy", {}).get("cancellation_policy", ""), "order_policy 배송중 취소 재주문 불가")
        pay_policy = shop.get("order_policy", {}).get("payment_policy", "")
        check("만나서 현금결제" in pay_policy and "배달 시 결제" not in pay_policy, "order_policy 결제수단 계좌이체·만나서 현금결제 2종")
        check(shop.get("welcome_notice") == ai_settings.DEFAULT_WELCOME_NOTICE, "/api/shop 기본 첫 인사 공지 = 기본 공지")
        check(shop.get("quick_replies") == ai_settings.DEFAULT_QUICK_REPLIES, "/api/shop 기본 빠른 질문 버튼 = 기본값")
        check(shop.get("ai_auto_reply_enabled") is False, "/api/shop 기본 ai_auto_reply_enabled = False (빠른질문만 AI 답변)")

        section("3-1. 영업시간 외 주문 차단 (호치민 23:00 고정 서버)")
        night_port = port + 1 if not port_open(port + 1) else port + 2
        night_proc = None
        night_client = httpx.Client(base_url=f"http://127.0.0.1:{night_port}", timeout=30, follow_redirects=False)
        try:
            night_proc = start_server(
                night_port,
                {**env, "ORDERS_DB_PATH": str(Path(tmp_dir) / "orders-night.db")},
                fixed_vn_time=(2026, 12, 21, 23, 0, 0),
            )
            night_shop = night_client.get("/api/shop").json()
            check(
                night_shop.get("ok") is True and night_shop.get("is_open") is False
                and night_shop.get("is_delivery_open") is False
                and night_shop.get("business_hours", {}).get("is_open") is False
                and night_shop.get("business_hours", {}).get("is_delivery_open") is False
                and night_shop.get("business_hours_label") == "08:00~22:00"
                and night_shop.get("delivery_hours_label") == "08:00~21:40",
                "/api/shop 영업·배달 가능 시간 외: is_open·is_delivery_open=False · 영업 08:00~22:00 · 배달 08:00~21:40",
            )
            night_payload = {
                "customer_name": "영업시간 외 검증",
                "phone": "+84 366 551 106",
                "address": "푸미흥 Happy Valley Block I, 검증 테스트 주소",
                "payment_method": "bank_transfer",
                "note": "영업시간 외 차단 검증",
                "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 8}],
            }
            closed_resp = night_client.post("/api/orders", json=night_payload)
            closed_data = closed_resp.json()
            check(
                closed_resp.status_code == 400 and closed_data.get("ok") is False
                and closed_data.get("code") == "closed_hours"
                and closed_data.get("message") == "지금은 영업·배달 가능 시간이 아닙니다. (영업시간: 월~토 08:00~22:00 · 배달 가능 시간: 08:00~21:40 · 일요일 정기휴무)"
                and str(closed_data.get("message", "")).startswith("지금은 영업·배달 가능 시간이 아닙니다.")
                and closed_data.get("is_open") is False and closed_data.get("is_delivery_open") is False,
                f"영업시간 외 POST /api/orders → 400 closed_hours: {closed_data.get('message')}",
            )
            check(
                not (Path(tmp_dir) / "orders-night.db").exists()
                or night_client.get("/api/orders/WR-20261221-001", params={"token": "x"}).status_code == 404,
                "영업시간 외 주문은 생성되지 않음",
            )
        finally:
            stop_server(night_proc)
            night_client.close()

        section("4. /api/chat (키 없음 → 친절 안내)")
        chat_resp = client.post("/api/chat", json={"messages": [{"role": "user", "content": "지금 영업해요?"}]})
        chat_data = chat_resp.json()
        check(chat_resp.status_code == 200 and chat_data.get("ok") is True, "/api/chat 자유 질문(기본 OFF) 200 ok=true")
        check(chat_data.get("code") == "staff_reply_off", "전역 AI 자동 답변 기본 OFF → 자유 질문은 code=staff_reply_off")
        check(
            "문의가 접수되었습니다" in chat_data.get("reply", "") and chat_data.get("ai_auto_reply_enabled") is False
            and chat_data.get("quick_reply") is False,
            "기본 OFF 자유 질문 → 고정 직원 안내 문구·AI 자동 답변 OFF 표시",
        )
        check(chat_data.get("show_delivery_fee_button") is False, "일반 질문 → 배달료 확인 버튼 플래그 false")
        check(chat_data.get("show_severe_symptom_button") is False, "일반 질문(카드 없음) → '증상이 심한 경우' 버튼 플래그 false")
        q_chat = client.post(
            "/api/chat",
            json={"messages": [{"role": "user", "content": "지금 영업해요?"}], "source": "quick_reply"},
        ).json()
        check(q_chat.get("ok") is False and q_chat.get("code") == "missing_api_key", "빠른질문(source=quick_reply) → 기존 AI 경로(키 없으면 missing_api_key)")
        check(
            "ANTHROPIC_API_KEY" in q_chat.get("reply", "") and "Render" in q_chat.get("reply", ""),
            "빠른질문 AI 경로 안내 문구에 ANTHROPIC_API_KEY·Render 포함",
        )
        fee_chat = client.post(
            "/api/chat",
            json={"messages": [{"role": "user", "content": "배달비 얼마예요?"}], "source": "quick_reply"},
        ).json()
        check(fee_chat.get("show_delivery_fee_button") is True, "빠른질문 배달비 질문 → 배달료 확인 버튼 플래그 true")

        section("5. 실제 배달K 상품으로 주문 생성")
        dk = DeliveryKClient(cache_ttl=45)
        # 목감기 코너·진통소염제 코너·몸살감기약 combo 실제 재고 확인 + MCP search_menu 증상 검색 확장 확인
        throat_cat = dk.get_category_items("기침,가래 목 감기약")
        throat_items = throat_cat.get("items") or []
        hit_to_cough = next((it for it in throat_items if "화이투벤" in it.get("name", "") and "코프" in it.get("name", "")), None)
        check(
            hit_to_cough is not None and hit_to_cough.get("in_stock") is True,
            f"목감기 코너 '기침,가래 목 감기약' 재고 화이투벤 코프 확인: {hit_to_cough.get('name') if hit_to_cough else None}",
        )
        pain_cat = dk.get_category_items("진통해열/소염제")
        pain_items = pain_cat.get("items") or []
        for label, predicate in (
            ("타이레놀 500mg", lambda n: "타이레놀" in n and "500mg" in n),
            ("타이레놀 이알", lambda n: "타이레놀이알" in n.replace(" ", "")),
            ("탁센 이부프로펜", lambda n: "탁센" in n and "이부프로펜" in n),
            ("탁센 덱시", lambda n: "탁센" in n and "덱시" in n),
            ("탁센 나프록센", lambda n: "탁센" in n and "나프록센" in n),
        ):
            hit = next((it for it in pain_items if predicate(it.get("name", ""))), None)
            check(hit is not None and hit.get("in_stock") is True, f"진통소염제 코너 재고 상품 확인 · {label}: {hit.get('name') if hit else None}")
        combo_cat = dk.get_category_items("감기/장염약 combo(일반의약품)")
        combo_hit = next((it for it in (combo_cat.get("items") or []) if it.get("name") == "몸살감기약 combo"), None)
        check(combo_hit is not None and combo_hit.get("in_stock") is True, f"몸살감기약 combo 재고 확인: {combo_hit.get('name') if combo_hit else None}")

        mcp_throat = mcp_call(client, "search_menu", {"query": "목통증", "limit": 10})
        throat_names = [it.get("name") for it in mcp_throat.get("items", [])]
        check(
            mcp_throat.get("matched_category", {}).get("name") == "기침,가래 목 감기약"
            and throat_names and "화이투벤" in throat_names[0] and "코프" in throat_names[0],
            f"MCP search_menu('목통증') → 목감기 코너 확장·화이투벤 코프 우선: {throat_names[0] if throat_names else None}",
        )
        mcp_pain = mcp_call(client, "search_menu", {"query": "두통", "limit": 10})
        pain_names = [it.get("name") for it in mcp_pain.get("items", [])]
        check(
            mcp_pain.get("matched_category", {}).get("name") == "진통해열/소염제"
            and pain_names and "타이레놀 500mg" in pain_names[0],
            f"MCP search_menu('두통') → 진통소염제 코너 확장·타이레놀 500mg 우선: {pain_names[0] if pain_names else None}",
        )
        mcp_momsal = mcp_call(client, "search_menu", {"query": "몸살만 있어요", "limit": 10})
        momsal_names = [it.get("name") for it in mcp_momsal.get("items", [])]
        check(
            momsal_names and "탁센 나프록센" in momsal_names[0] and "몸살감기약 combo" in momsal_names[:3],
            f"MCP search_menu('몸살만 있어요') → 탁센 나프록센·몸살감기약 combo 우선: {momsal_names[:3]}",
        )
        mcp_diarrhea = mcp_call(client, "search_menu", {"query": "설사", "limit": 10})
        diarrhea_items = mcp_diarrhea.get("items") or []
        diarrhea_names = [it.get("name") for it in diarrhea_items]
        check(
            mcp_diarrhea.get("matched_category", {}).get("name") == "설사 지사제/위경련 및 복통약"
            and bool(diarrhea_items) and "지사제" in diarrhea_items[0].get("name", "")
            and all(it.get("in_stock") is True for it in diarrhea_items[:4]),
            f"MCP search_menu('설사') → 설사 지사제 카테고리 확장·지사제 우선: {diarrhea_names[0] if diarrhea_names else None}",
        )
        mcp_stomach = mcp_call(client, "search_menu", {"query": "속쓰림", "limit": 10})
        stomach_items = mcp_stomach.get("items") or []
        stomach_names = [it.get("name") for it in stomach_items]
        check(
            mcp_stomach.get("matched_category", {}).get("name") == "제산제/역류성식도염/소화제"
            and bool(stomach_items) and stomach_items[0].get("in_stock") is True,
            f"MCP search_menu('속쓰림') → 제산제/소화제 카테고리 확장: {stomach_names[0] if stomach_names else None}",
        )
        mcp_iron = mcp_call(client, "search_menu", {"query": "철분제", "limit": 10})
        iron_names = [it.get("name") for it in mcp_iron.get("items", [])]
        check(
            mcp_iron.get("ingredient_query") == "철분"
            and bool(iron_names) and "바코민 헤비트" in iron_names[0] and "철분" in iron_names[0],
            f"MCP search_menu('철분제') → '철분' 확장 검색 · 바코민 헤비트: {iron_names[0] if iron_names else None}",
        )
        mcp_anemia = mcp_call(client, "search_menu", {"query": "빈혈", "limit": 10})
        anemia_items = mcp_anemia.get("items") or []
        anemia_names = [it.get("name") for it in anemia_items]
        check(
            bool(anemia_items) and "바코민 헤비트" in anemia_names[0] and anemia_items[0].get("in_stock") is True,
            f"MCP search_menu('빈혈') → 철분제 바코민 헤비트 우선: {anemia_names[0] if anemia_names else None}",
        )
        mcp_liver = mcp_call(client, "search_menu", {"query": "간영양제", "limit": 10})
        liver_items = mcp_liver.get("items") or []
        liver_names = [it.get("name") for it in liver_items]
        check(
            mcp_liver.get("matched_category", {}).get("name") == "건강기능식품/마시는수액"
            and any("밀크씨슬" in n or "밀크시슬" in n for n in liver_names)
            and any("우루사" in n for n in liver_names)
            and any("아티소" in n for n in liver_names)
            and all(it.get("in_stock") is True for it in liver_items[:5]),
            f"MCP search_menu('간영양제') → 밀크씨슬·우루사·아티소 우선: {liver_names[:5]}",
        )
        mcp_hangover = mcp_call(client, "search_menu", {"query": "숙취해소제", "limit": 10})
        hangover_items = mcp_hangover.get("items") or []
        hangover_names = [it.get("name") for it in hangover_items]
        check(
            mcp_hangover.get("matched_category", {}).get("name") == "숙취해소제/아티소"
            and any("숙취해소제" in n for n in hangover_names)
            and any("아티소" in n for n in hangover_names)
            and bool(hangover_items) and hangover_items[0].get("in_stock") is True,
            f"MCP search_menu('숙취해소제') → 숙취해소제+아티소 카테고리 확장: {hangover_names[:4]}",
        )
        mcp_multi = mcp_call(client, "search_menu", {"query": "멀티비타민", "limit": 10})
        multi_items = mcp_multi.get("items") or []
        multi_names = [it.get("name") for it in multi_items]
        check(
            mcp_multi.get("matched_category", {}).get("name") == "건강기능식품/마시는수액"
            and any(
                k in n for n in multi_names
                for k in ("멀티비타민", "멀티팩", "센트륨", "Centrum", "종합비타민")
            )
            and bool(multi_items) and multi_items[0].get("in_stock") is True,
            f"MCP search_menu('멀티비타민') → 건강기능식품 멀티비타민 우선: {multi_names[:3]}",
        )
        mcp_multi_m = mcp_call(client, "search_menu", {"query": "50대 남성 멀티비타민", "limit": 10})
        multi_m_items = mcp_multi_m.get("items") or []
        multi_m_names = [it.get("name") for it in multi_m_items]
        check(
            mcp_multi_m.get("profile") == "50대 남성"
            and bool(multi_m_names) and ("50+" in multi_m_names[0] or "Silver" in multi_m_names[0])
            and all("여성 멀티비타민" not in n and "우먼" not in n for n in multi_m_names[:3])
            and all(it.get("in_stock") is True for it in multi_m_items[:3]),
            f"MCP search_menu('50대 남성 멀티비타민') → 50대 이상 우선·여성용 제외: {multi_m_names[:3]}",
        )
        mcp_child = mcp_call(client, "search_menu", {"query": "어린이 영양제", "limit": 10})
        child_items = mcp_child.get("items") or []
        child_names = [it.get("name") for it in child_items]
        check(
            mcp_child.get("matched_category", {}).get("name") == "어린이영양제"
            and mcp_child.get("priority_keywords") == ["텐텐츄정", "챔큐 비타시럽"]
            and any("챔큐 비타시럽" in n for n in child_names)
            and any("텐텐츄정" in n for n in child_names)
            and bool(child_items) and child_items[0].get("in_stock") is True,
            f"MCP search_menu('어린이 영양제') → 어린이영양제(텐텐츄정·챔큐 비타시럽): {child_names[:3]}",
        )
        mcp_champ = mcp_call(client, "search_menu", {"query": "챔프비타", "limit": 10})
        champ_names = [it.get("name") for it in (mcp_champ.get("items") or [])]
        check(
            bool(champ_names) and any("챔큐 비타시럽" in n for n in champ_names),
            f"MCP search_menu('챔프비타') → 배달K 등록명 '챔큐 비타시럽' 확인: {champ_names[:2]}",
        )
        mcp_mosq = mcp_call(client, "search_menu", {"query": "모기 기피제", "limit": 10})
        mosq_items = mcp_mosq.get("items") or []
        mosq_names = [it.get("name") for it in mosq_items]
        check(
            mcp_mosq.get("matched_category", {}).get("name") == "벌레물렸을때바르는약/모기기피제/개미약"
            and any("모기" in n for n in mosq_names)
            and bool(mosq_items) and mosq_items[0].get("in_stock") is True,
            f"MCP search_menu('모기 기피제') → 모기기피제 카테고리 확장: {mosq_names[:3]}",
        )
        mcp_comp = mcp_call(client, "get_category_items", {"category_name": "증상별 조제약"})
        comp_items = mcp_comp.get("items") or []
        check(
            len(comp_items) == 24 and len(ai_chat.ADULT_COMPOUNDED_INDICATIONS) == 24,
            f"MCP get_category_items('증상별 조제약') → 성인 조제약 24종 (화이트리스트 기준)",
        )
        found = dk.search_products("타이레놀", limit=5)
        sale = next((it for it in found.get("items", []) if it.get("status") == "판매중"), None) or (found.get("items") or [None])[0]
        check(sale is not None and sale.get("status") == "판매중", f"실제 판매중 상품 조회: {sale.get('name') if sale else None} ({sale.get('price_text') if sale else ''}, orderable_now={sale.get('orderable_now') if sale else None})")
        items = [{"id": sale["id"], "name": sale["name"], "price_vnd": sale["price_vnd"], "qty": 1}]
        # 자체 주문 정책: 최소 주문금액 100,000동 이상을 넘도록 수량을 맞춘다.
        while sale["price_vnd"] * items[0]["qty"] < 100000:
            items[0]["qty"] += 1
        if sale.get("has_options"):
            items[0]["option_note"] = "검증 테스트"
        payload = {
            "customer_name": "E2E 검증",
            "phone": "+84 366 551 106",
            "address": "푸미흥 Happy Valley Block I, 검증 테스트 주소",
            "payment_method": "bank_transfer",
            "note": "자동 검증 주문입니다",
            "items": items,
        }
        created_resp = client.post("/api/orders", json=payload)
        created = created_resp.json()
        print("  주문 생성 →", {k: created.get(k) for k in ("ok", "order_id")})
        check(created_resp.status_code == 201 and created.get("ok") is True, "주문 생성 201")
        order_id = created.get("order_id") or ""
        token = created.get("order_token") or ""
        order = created.get("order") or {}
        check(bool(re.fullmatch(r"WR-\d{8}-\d{3}", order_id)), f"주문번호 형식 {order_id}")
        check(bool(token) and len(token) >= 20, "order_token 발급")
        expected_fee = int(shop.get("delivery", {}).get("delivery_fee_vnd") or 0)
        expected_subtotal = sale["price_vnd"] * items[0]["qty"]
        check(order.get("subtotal_vnd") == expected_subtotal, "상품 합계 = 실제 판매가 × 수량")
        check(order.get("total_vnd") == expected_subtotal + expected_fee, "합계 = 상품가 + 배달비")
        check(order.get("status") == "pending" and order.get("status_label") == "접수 대기", "초기 상태 접수 대기")
        check(order.get("payment_method") == "bank_transfer" and order.get("payment_label") == "계좌이체", "주문 결제수단 계좌이체")

        poll = client.get(f"/api/orders/{order_id}", params={"token": token})
        check(poll.status_code == 200 and poll.json()["order"]["status"] == "pending", "고객 폴링 200 · 접수 대기")
        check(client.get(f"/api/orders/{order_id}").status_code == 404, "토큰 없이 조회 → 404")
        check(client.get(f"/api/orders/{order_id}", params={"token": "wrong"}).status_code == 404, "틀린 토큰 → 404")

        section("6. 약사 주문판 로그인 · 주문 목록")
        bad_login = admin.post("/api/admin/login", json={"password": "wrong"})
        check(bad_login.status_code == 401, "틀린 비밀번호 → 401")
        login = admin.post("/api/admin/login", json={"password": "woori7537"})
        print("  관리자 로그인 →", login.status_code, login.json())
        check(login.status_code == 200 and login.json().get("default_password") is True, "기본 비밀번호 로그인 + 경고 플래그")
        me = admin.get("/api/admin/me").json()
        check(me.get("authenticated") is True, "세션 쿠키 인증")
        check(client.get("/api/admin/orders").status_code == 401, "로그인 없이 주문 목록 → 401")
        orders_data = admin.get("/api/admin/orders").json()
        check(orders_data.get("ok") is True and any(o["order_id"] == order_id for o in orders_data.get("orders", [])), "주문 목록에 새 주문 포함")
        check(orders_data.get("counts", {}).get("pending", 0) >= 1, "접수 대기 카운트 ≥ 1")

        section("6-1. ⚙️ AI 답변 설정 (/api/admin/ai-settings · /api/shop 공지)")
        check(client.get("/api/admin/ai-settings").status_code == 401, "로그인 없이 AI 설정 조회 → 401")
        check(client.put("/api/admin/ai-settings", json={"custom_instructions": "x"}).status_code == 401, "로그인 없이 AI 설정 저장 → 401")
        settings0 = admin.get("/api/admin/ai-settings").json()
        check(
            settings0.get("ok") is True
            and settings0["settings"] == {
                "custom_instructions": "",
                "welcome_notice": ai_settings.DEFAULT_WELCOME_NOTICE,
                "quick_replies": ai_settings.DEFAULT_QUICK_REPLIES,
                "ai_auto_reply_enabled": False,
                "updated_at": "",
            },
            "기본 AI 설정: 지침은 빈 값, 첫 인사 공지는 기본 공지, 빠른 질문은 기본 버튼, AI 자동 답변은 OFF",
        )
        check(client.get("/api/shop").json().get("ai_auto_reply_enabled") is False, "/api/shop 기본 ai_auto_reply_enabled = False")
        toggle_on = admin.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": True})
        check(
            toggle_on.status_code == 200 and toggle_on.json()["settings"]["ai_auto_reply_enabled"] is True,
            "AI 자동 답변 스위치 ON 저장",
        )
        check(client.get("/api/shop").json().get("ai_auto_reply_enabled") is True, "/api/shop 에 ai_auto_reply_enabled=True 반영")
        toggle_off = admin.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": False})
        check(
            toggle_off.status_code == 200 and toggle_off.json()["settings"]["ai_auto_reply_enabled"] is False,
            "AI 자동 답변 스위치 OFF 저장",
        )
        check(admin.put("/api/admin/ai-settings", json={"ai_auto_reply_enabled": "maybe"}).status_code == 400, "AI 자동 답변 잘못된 값 → 400")
        check(client.get("/api/shop").json().get("welcome_notice") == ai_settings.DEFAULT_WELCOME_NOTICE, "/api/shop 기본 welcome_notice = 기본 공지")
        notice_text = "오늘은 저녁 8시에 조기 마감합니다\n- (베트남계좌) SHINHAN BANK 700-027-731495 Ryu yeon wook"
        instruction_text = "오늘 오후 2~4시 임시 휴무입니다\n계좌이체 시 5% 할인"
        quick_text = "오늘 뭐가 인기예요?\n조제약 원해요"
        put = admin.put("/api/admin/ai-settings", json={"custom_instructions": instruction_text, "welcome_notice": notice_text, "quick_replies": quick_text})
        put_data = put.json()
        check(put.status_code == 200 and put_data.get("ok") is True, "AI 설정 저장 200")
        check(put_data.get("settings", {}).get("custom_instructions") == instruction_text, "custom_instructions 저장")
        check(put_data.get("settings", {}).get("welcome_notice") == notice_text, "welcome_notice 저장")
        check(put_data.get("settings", {}).get("quick_replies") == ["오늘 뭐가 인기예요?", "조제약 원해요"], "quick_replies 줄바꿈 텍스트 저장")
        check(str(put_data.get("settings", {}).get("updated_at", "")).endswith("+07:00"), "updated_at 기록(+07:00)")
        check(admin.get("/api/admin/ai-settings").json().get("settings") == put_data.get("settings"), "저장된 AI 설정 다시 조회")
        check(client.get("/api/shop").json().get("welcome_notice") == notice_text, "/api/shop 에 welcome_notice 반영")
        check(client.get("/api/shop").json().get("quick_replies") == ["오늘 뭐가 인기예요?", "조제약 원해요"], "/api/shop 에 quick_replies 반영")
        check(admin.put("/api/admin/ai-settings", json={"custom_instructions": "가" * 2001}).status_code == 400, "너무 긴 지침 → 400")
        check(admin.put("/api/admin/ai-settings", json={"quick_replies": [f"질문 {i}" for i in range(9)]}).status_code == 400, "빠른 질문 9개 → 400")
        check(admin.put("/api/admin/ai-settings", json={}).status_code == 400, "빈 요청 → 400")
        check(admin.get("/api/admin/ai-settings").json()["settings"]["welcome_notice"] == notice_text, "실패한 저장은 기존 값을 유지")
        check(admin.get("/api/admin/ai-settings").json()["settings"]["quick_replies"] == ["오늘 뭐가 인기예요?", "조제약 원해요"], "실패한 저장은 quick_replies 도 유지")

        section("7. 상태 변경 → 고객 폴링 반영")
        r = admin.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
        check(r.status_code == 200 and r.json()["order"]["status"] == "preparing", "접수 확인 → 준비 중")
        polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
        check(polled["status"] == "preparing" and polled["status_label"] == "준비 중", "고객 폴링에 준비 중 표시")
        r = admin.post(f"/api/admin/orders/{order_id}/status", json={"status": "delivering"})
        check(r.json()["order"]["status"] == "delivering", "배달 출발")
        r = admin.post(f"/api/admin/orders/{order_id}/status", json={"status": "completed"})
        check(r.json()["order"]["status"] == "completed", "배달 완료")
        polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
        check(polled["status"] == "completed" and len(polled["history"]) == 4, "고객 폴링: 배달 완료 + 이력 4개")
        blocked = admin.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"})
        check(blocked.status_code == 409, "완료된 주문 되돌리기 → 409")
        check(admin.get("/api/admin/orders", params={"status": "completed"}).json()["counts"]["completed"] >= 1, "상태 필터/카운트 반영")

        second = client.post("/api/orders", json=payload).json()
        check(second["order_id"].endswith("-002"), f"두 번째 주문번호 {second['order_id']}")
        cancel = admin.post(f"/api/admin/orders/{second['order_id']}/status", json={"status": "cancelled"})
        check(cancel.status_code == 200 and cancel.json()["order"]["status"] == "cancelled", "취소 처리")
        check(client.get(f"/api/orders/{second['order_id']}", params={"token": second["order_token"]}).json()["order"]["status"] == "cancelled", "고객 폴링에 취소 표시")

        # 현금결제 선택 → 만나서 현금결제로 저장·/admin 표시
        cash_resp = client.post("/api/orders", json={**payload, "payment_method": "cash"})
        cash_data = cash_resp.json()
        check(cash_resp.status_code == 201 and cash_data.get("order", {}).get("payment_method") == "cash" and cash_data.get("order", {}).get("payment_label") == "만나서 현금결제", "현금결제 주문(만나서 현금결제) 생성")
        cash_id = cash_data.get("order_id")
        admin_orders2 = admin.get("/api/admin/orders").json().get("orders", [])
        check(any(o.get("order_id") == cash_id and o.get("payment_label") == "만나서 현금결제" for o in admin_orders2), "/admin 주문 목록에 만나서 현금결제 표시")

        section("6-2. 총금액 수정 (/api/admin/orders/{id}/amount) · 고객 폴링 반영")
        amt_created = client.post("/api/orders", json=payload).json()
        amt_id, amt_token = amt_created.get("order_id"), amt_created.get("order_token")
        amt_before = (amt_created.get("order") or {}).get("total_vnd")
        check(amt_before is not None and (amt_created.get("order") or {}).get("original_total_vnd") is None and (amt_created.get("order") or {}).get("amount_adjustment_reason") == "", "새 주문의 금액 수정 필드 기본값(original_total_vnd=null, 사유='')")
        check(client.post(f"/api/admin/orders/{amt_id}/amount", json={"total_vnd": amt_before + 50000}).status_code == 401, "로그인 없이 금액 수정 → 401")
        check(admin.post(f"/api/admin/orders/{amt_id}/amount", json={"total_vnd": -1}).status_code == 400, "음수 금액 → 400")
        check(admin.post(f"/api/admin/orders/{amt_id}/amount", json={"total_vnd": 100000001}).status_code == 400, "금액 상한 초과 → 400")
        check(admin.post(f"/api/admin/orders/{amt_id}/amount", json={"total_vnd": "abc"}).status_code == 400, "숫자가 아닌 금액 → 400")
        new_total = int(amt_before) + 50000
        amt_resp = admin.post(f"/api/admin/orders/{amt_id}/amount", json={"total_vnd": new_total, "reason": "약 추가 +50,000동"})
        amt_data = amt_resp.json()
        amt_order = amt_data.get("order") or {}
        check(
            amt_resp.status_code == 200 and amt_data.get("ok") is True and amt_order.get("total_vnd") == new_total
            and amt_order.get("original_total_vnd") == amt_before and amt_order.get("amount_adjustment_reason") == "약 추가 +50,000동",
            f"총금액 수정 200: {amt_before:,}동 → {new_total:,}동 (원래 금액·사유 보존)",
        )
        amt_hist = amt_order.get("history") or []
        check(
            len(amt_hist) == 2 and amt_hist[-1].get("label") == f"금액 수정 ({new_total:,}동)" and amt_hist[-1].get("note") == "약 추가 +50,000동",
            "금액 수정 이력 기록(금액 수정 (…동) + 사유)",
        )
        amt_polled = client.get(f"/api/orders/{amt_id}", params={"token": amt_token}).json().get("order") or {}
        check(
            amt_polled.get("total_vnd") == new_total and amt_polled.get("amount_adjustment_reason") == "약 추가 +50,000동" and amt_polled.get("original_total_vnd") == amt_before,
            "고객 폴링에 수정된 총액·원래 금액·조정 사유 반영",
        )
        admin.post(f"/api/admin/orders/{amt_id}/status", json={"status": "cancelled"})
        check(admin.post(f"/api/admin/orders/{amt_id}/amount", json={"total_vnd": new_total + 1000}).status_code == 409, "취소된 주문 금액 수정 → 409")

        section("7-1. 조제약 옵션 (/api/product/{id}) · 옵션 선택 주문")
        cat = dk.get_category_items("증상별 조제약", on_sale_only=True)
        opt_item = next((it for it in cat.get("items", []) if it.get("has_options") and it.get("status") == "판매중"), None)
        check(opt_item is not None, f"옵션 있는 조제약 상품 조회: {opt_item.get('name') if opt_item else None}")
        pid = str(opt_item["id"]) if opt_item else ""
        prod_resp = client.get(f"/api/product/{pid}")
        prod_data = prod_resp.json()
        product = prod_data.get("product") or {}
        check(prod_resp.status_code == 200 and prod_data.get("ok") is True, f"GET /api/product/{pid} 200")
        groups = product.get("options") or []
        types = [g.get("type_code") for g in groups]
        check(len(groups) >= 1 and all(t in ("single", "multi") for t in types), f"옵션 그룹 {len(groups)}개 (type_code: {types})")
        check("single" in types and "multi" in types, "조제약에 택1(single)·복수선택(multi) 옵션 그룹 모두 있음")
        all_opts = [o for g in groups for o in (g.get("options") or [])]
        extra_opt = next((o for o in all_opts if int(o.get("extra_vnd") or 0) > 0), None)
        check(extra_opt is not None, f"추가 금액 옵션 파싱: {extra_opt.get('name')} (+{int(extra_opt.get('extra_vnd') or 0):,}동)" if extra_opt else "추가 금액 옵션이 있음")
        print("  옵션 그룹:", [(g.get("name"), g.get("type"), len(g.get("options") or [])) for g in groups])
        check(client.get("/api/product/abc").status_code == 400, "잘못된 상품 ID → 400")
        check(client.get("/api/product/999999999").status_code == 404, "없는 상품 ID → 404")
        # 상품 카드 클릭 모달 — 복용법·약 설명 (API 키 없음 → 배달K 설명·카테고리 기반 기본 안내 폴백)
        guide_resp = client.get(f"/api/product/{pid}/guide")
        guide_data = guide_resp.json()
        guide_text = str(guide_data.get("guide") or "")
        check(
            guide_resp.status_code == 200 and guide_data.get("ok") is True
            and str((guide_data.get("product") or {}).get("id")) == pid
            and "description" in guide_data and bool(guide_text)
            and "• 복용법" in guide_text and "• 주의사항" in guide_text and "약사" in guide_text,
            f"GET /api/product/{pid}/guide 200 · 복용법·약 설명 기본 안내(폴백) {len(guide_text)}자",
        )
        guide_again = client.get(f"/api/product/{pid}/guide").json()
        check(guide_again.get("ok") is True and guide_again.get("cached") is True and guide_again.get("guide") == guide_text, "두 번째 /guide 요청은 서버 메모리 캐시에서 즉시 반환")
        check(client.get("/api/product/abc/guide").status_code == 400, "잘못된 상품 ID /guide → 400")
        check(client.get("/api/product/999999999/guide").status_code == 404, "없는 상품 ID /guide → 404")

        # 각 그룹에서 옵션 선택 (추가 금액 옵션이 있으면 하나 포함)
        selected_groups = []
        used_extra = False
        for g in groups:
            enabled = [o for o in (g.get("options") or []) if not o.get("disabled")]
            if not enabled:
                continue
            extra = next((o for o in enabled if int(o.get("extra_vnd") or 0) > 0), None)
            if g.get("type_code") == "single":
                picks = [extra] if (extra is not None and not used_extra) else [enabled[0]]
                if picks and picks[0] is extra:
                    used_extra = True
            else:
                free = [o for o in enabled if int(o.get("extra_vnd") or 0) == 0]
                picks = free[:1]
                if extra is not None and not used_extra:
                    picks.append(extra)
                    used_extra = True
                if not picks:
                    picks = [enabled[0]]
            selected_groups.append({
                "group": g.get("name") or "옵션",
                "type": g.get("type_code") or "multi",
                "options": [{"id": o.get("id") or "", "name": o.get("name") or "", "extra_vnd": int(o.get("extra_vnd") or 0)} for o in picks],
            })
        extra_total = sum(o["extra_vnd"] for g in selected_groups for o in g["options"])
        unit_price = int(product.get("price_vnd") or 0) + extra_total
        opt_text = " / ".join(
            f"{g['group']}: " + ", ".join(o["name"] + (f" (+{o['extra_vnd']:,}동)" if o["extra_vnd"] else "") for o in g["options"])
            for g in selected_groups
        )
        opt_items = [{
            "id": product.get("id"), "name": product.get("name"), "price_vnd": int(product.get("price_vnd") or 0), "qty": 1,
            "selected_options": selected_groups, "options_text": opt_text,
            "options_extra_vnd": extra_total, "unit_price_vnd": unit_price,
        }]
        while unit_price * opt_items[0]["qty"] < 100000:
            opt_items[0]["qty"] += 1
        opt_payload = {
            "customer_name": "옵션 E2E 검증",
            "phone": "+84 366 551 106",
            "address": "푸미흥 Happy Valley Block I, 옵션 검증 주소",
            "payment_method": "bank_transfer",
            "note": "조제약 옵션 검증 주문입니다",
            "items": opt_items,
        }
        opt_resp = client.post("/api/orders", json=opt_payload)
        opt_data = opt_resp.json()
        opt_order = opt_data.get("order") or {}
        check(opt_resp.status_code == 201 and opt_data.get("ok") is True, f"옵션 주문 생성 201 ({product.get('name')})")
        check(opt_order.get("subtotal_vnd") == unit_price * opt_items[0]["qty"], f"옵션 추가금 합산 소계: {unit_price:,}동 × {opt_items[0]['qty']} = {unit_price * opt_items[0]['qty']:,}동 (기본 {product.get('price_vnd'):,}동 + 옵션 {extra_total:,}동)")
        check(opt_order.get("total_vnd") == opt_order.get("subtotal_vnd"), "합계 = 옵션 포함 소계")
        opt_saved = (opt_order.get("items") or [{}])[0]
        check(opt_saved.get("options_extra_vnd") == extra_total and opt_saved.get("unit_price_vnd") == unit_price and opt_saved.get("line_total_vnd") == unit_price * opt_items[0]["qty"], "옵션 추가금·단가·라인 합계 저장")
        check(len(opt_saved.get("selected_options") or []) == len(selected_groups) and bool(opt_saved.get("options_text")), "selected_options · options_text 저장")
        print("  옵션 주문:", opt_data.get("order_id"), "|", opt_saved.get("options_text", "")[:160])
        admin_opt = next((o for o in admin.get("/api/admin/orders").json().get("orders", []) if o["order_id"] == opt_data.get("order_id")), None)
        check(admin_opt is not None and bool((admin_opt["items"][0]).get("selected_options")), "/admin 주문 목록에 선택 옵션(selected_options) 포함")
        # 옵션 금액이 단가와 맞지 않으면 거절
        bad_unit = {**opt_payload, "items": [{**opt_items[0], "unit_price_vnd": int(product.get("price_vnd") or 0)}]}
        bad_resp = client.post("/api/orders", json=bad_unit)
        check(bad_resp.status_code == 400 and bad_resp.json().get("code") == "invalid_unit_price", "옵션 합계와 단가가 맞지 않으면 400 (invalid_unit_price)")

        section("7-2. 배달비 자동 계산 · 지정 구역 (/api/delivery-fee · /api/admin/delivery-zones)")
        check(client.get("/api/admin/delivery-zones").status_code == 401, "로그인 없이 배달 구역 조회 → 401")
        check(client.put("/api/admin/delivery-zones", json={"zones": []}).status_code == 401, "로그인 없이 배달 구역 저장 → 401")
        zones0 = admin.get("/api/admin/delivery-zones").json()
        zs0 = zones0.get("zones") or []
        check(
            zones0.get("ok") is True and zones0.get("is_default") is True and len(zs0) == 1
            and zs0[0].get("id") == "default-hcmc-500k"
            and zs0[0].get("name") == "기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"
            and len(zs0[0].get("points") or []) == 17 and zs0[0].get("min_order_vnd") == 500000,
            "저장 전 내장 기본 무료구역(타오디엔·안푸 에스테라 하이츠·도심·7군·나베, 꼭짓점 17개, 500,000동) 자동 적용",
        )
        nhabe_south = client.post("/api/delivery-fee", json={"lat": 10.6800, "lng": 106.7200, "subtotal_vnd": 500000}).json()
        check(
            nhabe_south.get("in_zone") is False and nhabe_south.get("zone_free_applied") is False and nhabe_south.get("delivery_fee_vnd", 0) > 0,
            f"냐베 남쪽(Phạm Hữu Lầu 이남 10.6800, 106.7200)은 50만동 무료구역 제외 → 배달료 {nhabe_south.get('delivery_fee_vnd')}동",
        )
        check(zones0.get("shop", {}).get("address") == "996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000" and abs(zones0.get("shop", {}).get("lat", 0) - 10.729335) < 1e-6, "지도 기준점 = 우리약국 정확한 주소·좌표")
        # 기본 구역: 벤탄시장·타오디엔은 500,000동 이상 무료, 미만이면 도로거리 공식대로 (기본 30,000동 + 추가 2km당 10,000동)
        bt_big = client.post("/api/delivery-fee", json={"lat": 10.7725, "lng": 106.6980, "subtotal_vnd": 500000}).json()
        check(bt_big.get("delivery_fee_vnd") == 0 and bt_big.get("in_zone") is True and bt_big.get("zone_free_applied") is True and bt_big.get("zone_id") == "default-hcmc-500k", f"기본 구역(벤탄시장) + 500,000동 이상 → 무료 ({bt_big.get('reason')})")
        check(bt_big.get("fee_over_500k_vnd") == 0 and bt_big.get("fee_under_500k_vnd", 0) > 0 and bt_big.get("summary_message", "").startswith("현재 주소는 주문금액 500,000동 이상 시 배달료 무료 지역이며,"), f"벤탄시장 50만동 기준 안내: {bt_big.get('summary_message')}")
        check(bt_big.get("distance_source") in ("osrm", "estimated_road") and bt_big.get("straight_distance_km") is not None and bt_big.get("distance_km") is not None, f"도로거리 응답 필드 (source={bt_big.get('distance_source')}, 도로 {bt_big.get('distance_km')}km / 직선 {bt_big.get('straight_distance_km')}km)")
        bt_small = client.post("/api/delivery-fee", json={"lat": 10.7725, "lng": 106.6980, "subtotal_vnd": 499999}).json()
        bt_expected = expected_delivery_fee(bt_small.get("distance_km"))
        check(bt_small.get("delivery_fee_vnd") == bt_expected == bt_small.get("fee_under_500k_vnd") > 0, f"기본 구역(벤탄시장) + 500,000동 미만 → 도로거리 {bt_small.get('distance_km')}km 공식대로 {bt_expected:,}동")
        check(bt_small.get("summary_message") == bt_big.get("summary_message") or f"배달료 {bt_expected:,}동이 청구됩니다." in bt_small.get("summary_message", ""), f"벤탄시장 50만동 미만 요금 안내: {bt_small.get('summary_message')}")
        td_small = client.post("/api/delivery-fee", json={"lat": 10.8030, "lng": 106.7350, "subtotal_vnd": 200000}).json()
        td_expected = expected_delivery_fee(td_small.get("distance_km"))
        check(td_small.get("in_zone") is True and td_small.get("delivery_fee_vnd") == td_expected > 0, f"기본 구역(타오디엔) + 500,000동 미만 → 도로거리 {td_small.get('distance_km')}km 공식대로 {td_expected:,}동")
        pmh = client.post("/api/delivery-fee", json={"lat": 10.7298, "lng": 106.7075, "subtotal_vnd": 120000}).json()
        check(pmh.get("delivery_fee_vnd") == 0 and pmh.get("in_free_radius") is True, "푸미흥(2.5km 이내) → 무료")
        # 약국에서 2.5km 이내(푸미흥) → 무료
        near = client.post("/api/delivery-fee", json={"lat": 10.7298, "lng": 106.7075, "subtotal_vnd": 120000}).json()
        check(near.get("ok") is True and near.get("estimated") is True and near.get("delivery_fee_vnd") == 0 and near.get("in_free_radius") is True, f"2.5km 이내 → 무료 ({near.get('reason')})")
        check(near.get("summary_message", "").startswith("현재 주소는 도로거리 약 ") and near.get("summary_message", "").endswith("(2.5km 이내)로 주문금액과 무관하게 배달비 무료입니다."), f"2.5km 이내 안내 문구: {near.get('summary_message')}")
        # 예전 특수 요금 구역(중간·선라이즈)은 단일 공식 — 단, Sunrise City · Sunrise Cityview 는 같은 단지 통일 요금
        # (500,000동 미만 30,000동 / 500,000동 이상 무료, rule="sunrise_complex_zone")
        sunrise_text = "Sunrise City · Sunrise Cityview 동일 요금: 50만동 미만 30,000동 / 50만동 이상 무료"
        sv_small = client.post("/api/delivery-fee", json={"lat": 10.7457, "lng": 106.7014, "subtotal_vnd": 300000}).json()
        check(sv_small.get("delivery_fee_vnd") == 30000 and sv_small.get("rule") == "sunrise_complex_zone" and sv_small.get("in_free_radius") is False and sv_small.get("sunrise_complex_fee_applied") is True, f"Sunrise Cityview 300,000동 → 단지 통일 30,000동 ({sv_small.get('reason')})")
        check(sunrise_text in sv_small.get("reason", "") and sunrise_text in sv_small.get("summary_message", ""), f"Sunrise Cityview 안내 문구에 동일 요금 문구 포함: {sv_small.get('summary_message')}")
        sv_big = client.post("/api/delivery-fee", json={"lat": 10.7457, "lng": 106.7014, "subtotal_vnd": 500000}).json()
        check(sv_big.get("delivery_fee_vnd") == 0 and sv_big.get("rule") == "sunrise_complex_zone" and sv_big.get("sunrise_complex_free_applied") is True, f"Sunrise Cityview 500,000동 → 단지 통일 50만동 이상 무료 ({sv_big.get('reason')})")
        sc_small = client.post("/api/delivery-fee", json={"lat": 10.7393, "lng": 106.7001, "subtotal_vnd": 300000}).json()
        check(sc_small.get("delivery_fee_vnd") == 30000 and sc_small.get("rule") == "sunrise_complex_zone" and sc_small.get("in_free_radius") is False and sc_small.get("sunrise_complex_fee_applied") is True, f"Sunrise City 300,000동 → 단지 통일 30,000동 (2.5km 이내여도 예외) ({sc_small.get('reason')})")
        sc_big = client.post("/api/delivery-fee", json={"lat": 10.7393, "lng": 106.7001, "subtotal_vnd": 500000}).json()
        check(sc_big.get("delivery_fee_vnd") == 0 and sc_big.get("rule") == "sunrise_complex_zone" and sc_big.get("sunrise_complex_free_applied") is True, f"Sunrise City 500,000동 → 단지 통일 50만동 이상 무료 ({sc_big.get('reason')})")
        sc_addr = client.post("/api/delivery-fee", json={"address": "선라이즈 시티 Block W1 1205", "subtotal_vnd": 300000}).json()
        check(sc_addr.get("delivery_fee_vnd") == 30000 and sc_addr.get("rule") == "sunrise_complex_zone", f"한글 별칭+동호수 주소 → 같은 단지 통일 30,000동 ({sc_addr.get('reason')})")
        mt_small = client.post("/api/delivery-fee", json={"lat": 10.7248, "lng": 106.7285, "subtotal_vnd": 300000}).json()
        mt_expected = expected_delivery_fee(mt_small.get("distance_km"))
        check(mt_small.get("delivery_fee_vnd") == mt_expected and mt_small.get("rule") not in ("sunrise_city_zone", "midtown_zone", "sunrise_riverside_zone"), f"Midtown 300,000동 → 통일 공식 {mt_expected:,}동 ({mt_small.get('reason')})")
        mt_big = client.post("/api/delivery-fee", json={"lat": 10.7248, "lng": 106.7285, "subtotal_vnd": 500000}).json()
        check(mt_big.get("delivery_fee_vnd") == 0 and mt_big.get("rule") == "free_zone" and mt_big.get("zone_free_applied") is True, f"Midtown 500,000동 → 지정 구역 50만동 이상 무료 ({mt_big.get('reason')})")
        sr_small = client.post("/api/delivery-fee", json={"lat": 10.6975, "lng": 106.7060, "subtotal_vnd": 300000}).json()
        sr_expected = expected_delivery_fee(sr_small.get("distance_km"))
        check(sr_small.get("delivery_fee_vnd") == sr_expected and sr_small.get("rule") not in ("sunrise_city_zone", "midtown_zone", "sunrise_riverside_zone"), f"Sunrise Riverside 300,000동 → 통일 공식 {sr_expected:,}동 ({sr_small.get('reason')})")
        sr_big = client.post("/api/delivery-fee", json={"lat": 10.6975, "lng": 106.7060, "subtotal_vnd": 500000}).json()
        check(sr_big.get("delivery_fee_vnd") == 0 and sr_big.get("rule") == "free_zone" and sr_big.get("zone_free_applied") is True, f"Sunrise Riverside 500,000동 → 지정 구역 50만동 이상 무료 ({sr_big.get('reason')})")
        # 약국에서 도로거리 2.5km 초과(7군 남쪽) → 기본 30,000동 + 추가 2km당 10,000동
        far = client.post("/api/delivery-fee", json={"lat": 10.6950, "lng": 106.7200, "subtotal_vnd": 120000}).json()
        far_expected = expected_delivery_fee(far.get("distance_km"))
        check(far.get("ok") is True and far.get("estimated") is True and far.get("delivery_fee_vnd") == far_expected > 0, f"도로거리 {far.get('distance_km')}km → 새 공식대로 {far_expected:,}동 ({far.get('reason')})")
        # 무료구역 밖(외곽) → 50만동 이상/미만 모두 거리 기준 요금 안내
        outer = client.post("/api/delivery-fee", json={"lat": 10.9000, "lng": 106.8000, "subtotal_vnd": 900000}).json()
        outer_expected = expected_delivery_fee(outer.get("distance_km"))
        check(outer.get("in_zone") is False and outer.get("fee_under_500k_vnd") == outer.get("fee_over_500k_vnd") == outer.get("delivery_fee_vnd") == outer_expected, f"무료구역 밖 → 50만동 이상이어도 {outer_expected:,}동 ({outer.get('reason')})")
        check(outer.get("summary_message", "").startswith("현재 주소는 50만동 무료구역 밖(도로거리 약 ") and outer.get("summary_message", "").endswith(f"으로, 배달료 {outer_expected:,}동이 청구됩니다."), f"무료구역 밖 안내 문구: {outer.get('summary_message')}")
        check(outer.get("max_fee_applied") is False and outer_expected > 100000, f"무료구역 밖은 상한 없이 공식 그대로 {outer_expected:,}동")
        # 빈홈 그랜드파크(Vinhomes Grand Park) — 구역 밖, 주문금액과 관계없이 정액 80,000동
        vgp_small = client.post("/api/delivery-fee", json={"lat": 10.8430, "lng": 106.8407, "subtotal_vnd": 300000}).json()
        vgp_big = client.post("/api/delivery-fee", json={"lat": 10.8430, "lng": 106.8407, "subtotal_vnd": 600000}).json()
        check(vgp_small.get("rule") == "vinhomes_grand_park_zone" and vgp_small.get("delivery_fee_vnd") == 80000 and vgp_small.get("in_zone") is False, f"빈홈 그랜드파크 300,000동 → 80,000동 정액 ({vgp_small.get('reason')})")
        check(vgp_big.get("delivery_fee_vnd") == 80000 and vgp_big.get("fee_under_500k_vnd") == 80000 and vgp_big.get("fee_over_500k_vnd") == 80000, f"빈홈 그랜드파크 600,000동 → 80,000동 정액 ({vgp_big.get('summary_message')})")
        vgp_addr = client.post("/api/delivery-fee", json={"address": "빈홈그랜드파크 101동", "subtotal_vnd": 300000}).json()
        check(vgp_addr.get("rule") == "vinhomes_grand_park_zone" and vgp_addr.get("delivery_fee_vnd") == 80000, f"빈홈그랜드파크 주소 → 80,000동 ({vgp_addr.get('reason')})")
        # 빨간 지정 무료구역 안 최대 100,000동 상한 확인용 — 기본 구역(벤탄시장) 안에서 도로거리 25km 로 강제
        # (실제 OSRM 거리는 약 6.9km 라 상한까지 못 미치므로, 구역 안 500,000동 미만은 공식대로 계산되는지만 확인한다)
        # 주소 지오코딩 (Nominatim, 외부) — 실패해도 주문을 막지 않는 응답이어야 한다
        geo = client.post("/api/delivery-fee", json={"address": "996 Nguyễn Văn Linh, Tân Hưng, Hồ Chí Minh", "subtotal_vnd": 120000}).json()
        check(geo.get("ok") is True and ("estimated" in geo) and (geo.get("estimated") is False or geo.get("delivery_fee_vnd") == 0), f"주소 지오코딩 응답 (estimated={geo.get('estimated')}, {geo.get('distance_km')}km)")
        # 지정 구역 저장 → 구역 안 + 500,000동 이상 무료, 미만이면 도로거리 초과 요금
        zone = {"name": "검증 구역(7군 남쪽)", "type": "polygon", "points": [[10.68, 106.70], [10.68, 106.74], [10.71, 106.74], [10.71, 106.70]]}
        putz = admin.put("/api/admin/delivery-zones", json={"zones": [zone]})
        zdata = putz.json()
        check(putz.status_code == 200 and zdata.get("ok") is True and len(zdata.get("zones", [])) == 1 and zdata["zones"][0].get("id"), "지정 구역 저장 200")
        check(admin.put("/api/admin/delivery-zones", json={"zones": [{"name": "x", "type": "polygon", "points": [[10.7, 106.7]]}]}).status_code == 400, "꼭짓점 3개 미만 → 400")
        check(admin.put("/api/admin/delivery-zones", json={}).status_code == 400, "빈 요청 → 400")
        in_zone_big = client.post("/api/delivery-fee", json={"lat": 10.6950, "lng": 106.7200, "subtotal_vnd": 500000}).json()
        check(in_zone_big.get("delivery_fee_vnd") == 0 and in_zone_big.get("in_zone") is True and in_zone_big.get("zone_free_applied") is True, f"지정 구역 + 500,000동 이상 → 무료 ({in_zone_big.get('reason')})")
        in_zone_small = client.post("/api/delivery-fee", json={"lat": 10.6950, "lng": 106.7200, "subtotal_vnd": 499999}).json()
        in_zone_expected = expected_delivery_fee(in_zone_small.get("distance_km"))
        check(in_zone_small.get("delivery_fee_vnd") == in_zone_expected > 0 and in_zone_small.get("in_zone") is True, f"지정 구역이라도 500,000동 미만 → 도로거리 {in_zone_small.get('distance_km')}km 공식대로 {in_zone_expected:,}동 ({in_zone_small.get('reason')})")
        # 좌표를 함께 보낸 주문: 서버가 배달비를 다시 계산해 합계에 반영
        geo_items = [{"id": sale["id"], "name": sale["name"], "price_vnd": sale["price_vnd"], "qty": items[0]["qty"]}]
        if sale.get("has_options"):
            geo_items[0]["option_note"] = "검증 테스트"
        geo_payload = {**payload, "customer_name": "배달비 E2E 검증", "items": geo_items, "delivery_lat": 10.6950, "delivery_lng": 106.7200, "delivery_fee_vnd": 0}
        geo_resp = client.post("/api/orders", json=geo_payload)
        geo_order = geo_resp.json().get("order") or {}
        geo_expected_subtotal = sale["price_vnd"] * items[0]["qty"]
        geo_order_fee = expected_delivery_fee(geo_order.get("delivery_distance_km"))
        check(geo_resp.status_code == 201 and geo_order.get("delivery_fee_vnd") == geo_order_fee > 0, f"좌표 포함 주문 → 서버 재계산 배달비 {geo_order_fee:,}동 (클라이언트 0동 무시, 도로 {geo_order.get('delivery_distance_km')}km)")
        check(geo_order.get("total_vnd") == geo_order.get("subtotal_vnd") + geo_order_fee == geo_expected_subtotal + geo_order_fee, "합계 = 상품 합계 + 재계산 배달비")
        check(geo_order.get("delivery_distance_km") is not None and geo_order.get("delivery_fee_reason") and geo_order.get("delivery_lat") == 10.695, "주문에 배달 거리·사유·좌표 저장")
        big_payload = {**geo_payload, "customer_name": "배달비 무료구역 검증", "items": [{**geo_items[0], "qty": max(1, -(-500000 // max(1, sale["price_vnd"])))}]}
        big_resp = client.post("/api/orders", json=big_payload)
        big_order = big_resp.json().get("order") or {}
        check(big_resp.status_code == 201 and big_order.get("subtotal_vnd", 0) >= 500000 and big_order.get("delivery_fee_vnd") == 0, f"지정 구역 + 500,000동 이상 주문 → 배달비 0동 (소계 {big_order.get('subtotal_vnd')})")
        # 구역 삭제(초기화) → 기본 구역도 사라지므로 벤탄시장도 2.5km 초과 요금
        cleared = admin.put("/api/admin/delivery-zones", json={"zones": []}).json()
        check(cleared.get("ok") is True and cleared.get("zones") == [] and cleared.get("is_default") is False, "지정 구역 비우기(빈 목록 저장)")
        bt_after = client.post("/api/delivery-fee", json={"lat": 10.7725, "lng": 106.6980, "subtotal_vnd": 500000}).json()
        bt_after_expected = expected_delivery_fee(bt_after.get("distance_km"))
        check(bt_after.get("in_zone") is False and bt_after.get("delivery_fee_vnd") == bt_after_expected > 0, f"기본 구역 삭제 후엔 벤탄시장도 2.5km 초과 요금 {bt_after_expected:,}동")
        restored = admin.put("/api/admin/delivery-zones", json={"zones": zones0.get("default_zones") or []}).json()
        check(restored.get("ok") is True and len(restored.get("zones") or []) == 1 and restored["zones"][0].get("id") == "default-hcmc-500k", "기본 구역 복원 저장")
        bt_back = client.post("/api/delivery-fee", json={"lat": 10.7725, "lng": 106.6980, "subtotal_vnd": 500000}).json()
        check(bt_back.get("delivery_fee_vnd") == 0 and bt_back.get("in_zone") is True, "복원 후 다시 벤탄시장 500,000동 이상 무료")

        section("7-3. /chat 전체메뉴보기 (/api/menu) 실제 배달K 데이터")
        live_cats = [c for c in dk.get_categories()["categories"] if not c.get("is_hidden")]
        menu_resp = client.get("/api/menu")
        menu = menu_resp.json()
        check(menu_resp.status_code == 200 and menu.get("ok") is True, "/api/menu 200")
        check(
            [c["id"] for c in menu.get("categories") or []] == [c["id"] for c in live_cats]
            and [c["name"] for c in menu.get("categories") or []] == [c["name"] for c in live_cats],
            "/api/menu 카테고리 순서·이름 = 배달K '전체' 화면 순서 그대로",
        )
        check(
            all(
                api_cat.get("description") == live_cat.get("description")
                and api_cat.get("products_count") == live_cat.get("products_count")
                and api_cat.get("has_new") is bool(live_cat.get("has_new"))
                for api_cat, live_cat in zip(menu.get("categories") or [], live_cats)
            ),
            "/api/menu 카테고리 설명·상품 수·신규상품 배지 = 배달K 값과 일치",
        )
        check(
            any(c.get("description") for c in menu.get("categories") or [])
            and menu.get("category_count") == len(live_cats)
            and menu.get("total_products") == sum(c.get("products_count") or 0 for c in live_cats),
            f"/api/menu 카테고리 {menu.get('category_count')}개 · 상품 {menu.get('total_products')}개 · 설명 포함",
        )
        first_cat = next((c for c in menu.get("categories") or [] if c.get("id") == "52616"), (menu.get("categories") or [{}])[0])
        cat_resp = client.get("/api/menu", params={"category_id": first_cat.get("id")})
        cat_data = cat_resp.json()
        cat_items = cat_data.get("items") or []
        check(
            cat_resp.status_code == 200 and cat_data.get("ok") is True
            and cat_data.get("category", {}).get("name") == first_cat.get("name")
            and cat_data.get("returned") == len(cat_items) == cat_data.get("total_in_category") and cat_items,
            f"/api/menu?category_id={first_cat.get('id')} → '{first_cat.get('name')}' 약 {len(cat_items)}개",
        )
        check(
            all(
                it.get("name") and isinstance(it.get("price_vnd"), int) and "available" in it and "image_url" in it
                and "status" in it and "has_options" in it
                for it in cat_items
            ),
            "카테고리 약 카드: 이름·가격·사진·판매상태(available)·옵션 유무(has_options) 포함",
        )
        check(
            any(it.get("has_options") for it in cat_items) and cat_data.get("orderable_count") == sum(1 for it in cat_items if it.get("available")),
            "조제약 옵션 상품 has_options=True · 주문 가능(orderable_count) 집계",
        )
        check(client.get("/api/menu", params={"category_id": "abc"}).status_code == 400, "/api/menu 잘못된 category_id → 400")
        check(client.get("/api/menu", params={"category_id": "999999999"}).status_code == 404, "/api/menu 없는 category_id → 404")
        check(
            'id="openMenuBtn"' in chat_html.text and "📋 전체메뉴보기" in chat_html.text and 'id="menuModal"' in chat_html.text
            and 'fetch("/api/menu")' in chat_html.text and 'fetch("/api/menu?category_id=" + encodeURIComponent(cat.id))' in chat_html.text
            and "function buildMenuItem(p)" in chat_html.text and "addProductDirect(p);" in chat_html.text
            and 'openOptionPicker(p, btn);' in chat_html.text and 'thumb.addEventListener("click", () => openProductGuide(p));' in chat_html.text
            and 'nameEl.addEventListener("click", () => openProductGuide(p));' in chat_html.text,
            "/chat HTML 📋 전체메뉴보기 버튼·카테고리/약 렌더링·바로 담기·복용법 모달 연동",
        )
        # 상품 카드 매칭: 조제약이 공유하는 복용 토막(1일·2회·3일분)만으로 다른 질환 조제약이 붙지 않는다
        compounded_cards = ai_chat.select_product_cards(
            [
                {"id": "1001", "name": "감기약 1일 2회 아침/저녁 3일분 (L1)", "price_vnd": 350000, "status": "판매중", "in_stock": True, "category_name": "증상별15세이상성인조제약(전문의약품)"},
                {"id": "1017", "name": "눈다래끼약 1일 2회 3일분 (L17)", "price_vnd": 300000, "status": "판매중", "in_stock": True, "category_name": "증상별15세이상성인조제약(전문의약품)"},
            ],
            "목이 칼칼하고 아파요. 감기약 1일 2회 아침/저녁 3일분 (L1) 조제약을 추천드려요.",
            user_message="증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.",
        )
        check([c["id"] for c in compounded_cards] == ["1001"], f"상품 카드 매칭: 복용 토막만 겹치는 눈다래끼약 카드 제외 {[c['id'] for c in compounded_cards]}")

        section("7-4. 🛍️ 포장·방문예약 주문 · 📦 포장 완료 버튼 · 방문 날짜·시간")
        chat_html_now = client.get("/chat").text
        admin_html_now = admin.get("/admin").text
        check(
            'data-order-type="pickup"' in chat_html_now and 'id="fVisitDate"' in chat_html_now
            and 'id="fVisitTime"' in chat_html_now and 'type="date"' in chat_html_now,
            "/chat HTML: [🛍️ 포장 · 방문예약] 버튼 + 방문 날짜·시간 입력칸",
        )
        check(
            "방문 포장 · 최소주문금액 제한 없음" in chat_html_now
            and "const shortfall = pickup ? 0 : Math.max(0, minOrder - subtotal);" in chat_html_now
            and "if (!pickup && subtotal < minOrder) {" in chat_html_now,
            "/chat HTML: 포장·방문예약은 최소주문금액 제한 없음 · 배달 주문만 100,000동 미만 차단",
        )
        check(
            'status: "ready_for_pickup", label: "📦 포장 완료"' in admin_html_now
            and "pickup-visit-box" in admin_html_now and 'id="cnt-ready_for_pickup"' in admin_html_now,
            "/admin HTML: 🛍️ 포장·방문예약 배지·방문 예정 시간 + [📦 포장 완료] 버튼",
        )
        pickup_payload = {**payload, "order_type": "pickup", "address": "", "visit_date": "2026-12-22", "visit_time": "15:30"}
        pickup_resp = client.post("/api/orders", json=pickup_payload)
        pickup_created = pickup_resp.json()
        p_order = pickup_created.get("order") or {}
        p_id, p_token = pickup_created.get("order_id") or "", pickup_created.get("order_token") or ""
        check(
            pickup_resp.status_code == 201 and p_order.get("order_type") == "pickup"
            and p_order.get("visit_time") == "2026-12-22 15:30",
            f"포장·방문예약 주문 생성 201 ({p_id}, 방문 {p_order.get('visit_time')})",
        )
        check(p_order.get("delivery_fee_vnd") == 0 and p_order.get("total_vnd") == p_order.get("subtotal_vnd"), "포장 주문 배달비 0동 · 합계 = 상품 합계")
        check(p_order.get("address") == "약국 방문 포장", "주소 없이 '약국 방문 포장'으로 저장")
        bad_pickup = client.post("/api/orders", json={**pickup_payload, "visit_time": ""})
        check(bad_pickup.status_code == 400 and bad_pickup.json().get("code") == "invalid_visit_time", "방문 날짜·시간 없으면 400 (invalid_visit_time)")
        bad_sunday = client.post("/api/orders", json={**pickup_payload, "visit_time": "2026-12-27 15:30"})
        check(bad_sunday.status_code == 400, "일요일 방문예약 → 400 (일요일 정기휴무)")
        r = admin.post(f"/api/admin/orders/{p_id}/status", json={"status": "preparing"})
        check(r.status_code == 200 and r.json()["order"]["status"] == "preparing", "포장 주문 접수 확인 → 준비 중")
        blocked = admin.post(f"/api/admin/orders/{p_id}/status", json={"status": "delivering"})
        check(blocked.status_code == 409, "포장 주문은 배달 출발로 바꿀 수 없음 → 409")
        r = admin.post(f"/api/admin/orders/{p_id}/status", json={"status": "포장 완료"})
        r_order = r.json().get("order") or {}
        check(
            r.status_code == 200 and r_order.get("status") == "ready_for_pickup" and "픽업 대기" in str(r_order.get("status_label")),
            f"📦 포장 완료 → ready_for_pickup ({r_order.get('status_label')})",
        )
        p_polled = client.get(f"/api/orders/{p_id}", params={"token": p_token}).json().get("order") or {}
        check(p_polled.get("status") == "ready_for_pickup" and "포장 완료" in str(p_polled.get("status_label")), "고객 폴링에 📦 포장 완료(픽업 대기) 표시")
        p_list = admin.get("/api/admin/orders", params={"status": "ready_for_pickup"}).json()
        check(
            p_list.get("counts", {}).get("ready_for_pickup", 0) >= 1
            and any(o.get("order_id") == p_id and o.get("visit_time") == "2026-12-22 15:30" for o in p_list.get("orders", [])),
            "관리자 목록·카운트에 ready_for_pickup · 방문 예정 시간 포함",
        )
        r = admin.post(f"/api/admin/orders/{p_id}/status", json={"status": "수령 완료"})
        r_order = r.json().get("order") or {}
        check(
            r.status_code == 200 and r_order.get("status") == "completed" and r_order.get("status_label") == "수령 완료",
            "✅ 수령 완료 → completed (수령 완료)",
        )
        check(
            [h.get("status") for h in (r_order.get("history") or [])] == ["pending", "preparing", "ready_for_pickup", "completed"],
            "포장 주문 상태 이력 4단계 (접수 대기 → 준비 중 → 📦 포장 완료 → 수령 완료)",
        )
        # 100,000동 미만 주문 — 🛍️ 포장·방문예약은 정상 접수(201), 🚚 배달 주문은 차단(400 min_order)
        under_src = sale if 0 < int(sale.get("price_vnd") or 0) < 100000 else next(
            (it for it in pain_items if it.get("status") == "판매중" and 0 < int(it.get("price_vnd") or 0) < 100000),
            None,
        )
        under_items = [{"id": under_src["id"], "name": under_src["name"], "price_vnd": under_src["price_vnd"], "qty": 1}] if under_src else []
        under_pickup_resp = client.post("/api/orders", json={**pickup_payload, "items": under_items}) if under_items else None
        under_pickup_data = under_pickup_resp.json() if under_pickup_resp is not None else {}
        under_pickup_order = under_pickup_data.get("order") or {}
        check(
            under_src is not None and under_pickup_resp.status_code == 201
            and under_pickup_order.get("order_type") == "pickup"
            and under_pickup_order.get("subtotal_vnd") == under_src["price_vnd"] < 100000
            and under_pickup_order.get("delivery_fee_vnd") == 0
            and under_pickup_order.get("total_vnd") == under_src["price_vnd"],
            f"🛍️ 포장·방문예약 100,000동 미만 주문 정상 접수 201 ({under_src['price_vnd'] if under_src else 0:,}동)",
        )
        under_delivery_resp = client.post("/api/orders", json={**payload, "order_type": "delivery", "items": under_items}) if under_items else None
        under_delivery_data = under_delivery_resp.json() if under_delivery_resp is not None else {}
        check(
            under_src is not None and under_delivery_resp.status_code == 400
            and under_delivery_data.get("code") == "min_order"
            and "100,000동" in str(under_delivery_data.get("error", "")),
            f"🚚 배달 주문 100,000동 미만 차단 400 min_order ({under_delivery_data.get('error')})",
        )

        section("8. 서버 재시작 후 SQLite 영속성")
        stop_server(proc)
        proc = None
        time.sleep(0.5)
        check(not port_open(port), f"포트 {port} 닫힘 확인")
        proc = start_server(port, env)
        again = client.get(f"/api/orders/{order_id}", params={"token": token})
        check(again.status_code == 200 and again.json()["order"]["status"] == "completed", "재시작 후에도 주문·상태 유지")
        relogin = admin.post("/api/admin/login", json={"password": "woori7537"})
        check(relogin.status_code == 200, "재시작 후 관리자 로그인")
        check(any(o["order_id"] == order_id for o in admin.get("/api/admin/orders").json()["orders"]), "재시작 후 주문 목록 유지")
        persisted_amt = next((o for o in admin.get("/api/admin/orders").json()["orders"] if o["order_id"] == amt_id), None)
        check(
            persisted_amt is not None and persisted_amt.get("total_vnd") == new_total
            and persisted_amt.get("original_total_vnd") == amt_before and persisted_amt.get("amount_adjustment_reason") == "약 추가 +50,000동",
            "재시작 후에도 수정된 총금액·원래 금액·사유 유지",
        )
        persisted_pickup = next((o for o in admin.get("/api/admin/orders").json()["orders"] if o["order_id"] == p_id), None)
        check(
            persisted_pickup is not None and persisted_pickup.get("order_type") == "pickup"
            and persisted_pickup.get("visit_time") == "2026-12-22 15:30" and persisted_pickup.get("status") == "completed",
            "재시작 후에도 포장·방문예약 주문의 수령 방식·방문시간·상태 유지",
        )
        persisted = admin.get("/api/admin/ai-settings").json().get("settings", {})
        check(persisted.get("custom_instructions") == instruction_text and persisted.get("welcome_notice") == notice_text, "재시작 후에도 AI 답변 설정 유지 (같은 SQLite)")
        check(persisted.get("quick_replies") == ["오늘 뭐가 인기예요?", "조제약 원해요"], "재시작 후에도 빠른 질문 버튼 유지")
        check(client.get("/api/shop").json().get("welcome_notice") == notice_text, "재시작 후에도 /api/shop 공지 유지")
        check(client.get("/api/shop").json().get("quick_replies") == ["오늘 뭐가 인기예요?", "조제약 원해요"], "재시작 후에도 /api/shop 빠른 질문 유지")

        check(not (ROOT / "orders.db").exists(), "저장소 폴더에 orders.db 가 생기지 않음 (ORDERS_DB_PATH 사용)")
    except Exception as exc:  # noqa: BLE001
        RESULTS["fail"] += 1
        RESULTS["failures"].append(f"예외: {exc}")
        print(f"\n예외 발생: {exc!r}")
    finally:
        stop_server(proc)
        client.close()
        admin.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)

    total = RESULTS["pass"] + RESULTS["fail"]
    print("\n" + "=" * 54)
    print(f"자체 주문 웹 실데이터 검증: {RESULTS['pass']}/{total} 통과")
    if RESULTS["fail"]:
        print("실패 항목:")
        for label in RESULTS["failures"]:
            print("  -", label)
        return 1
    print("실제 배달K 데이터로 자체 주문 웹 E2E 검증 통과 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
