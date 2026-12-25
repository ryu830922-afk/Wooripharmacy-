# -*- coding: utf-8 -*-
"""📲 잠금화면 Web Push (VAPID) — 사장님 기기에 새 주문·새 손님 문의·자동 취소 알림,
손님 기기에 주문 진행(준비·배달 출발·도착·5분·7분 경과·자동 취소·완료) 알림.

환경변수:
    VAPID_PUBLIC_KEY   — 브라우저 pushManager.subscribe(applicationServerKey) 에 쓰는 공개키 (Base64 URL)
    VAPID_PRIVATE_KEY  — 서버 서명용 비밀키 (PEM 파일 경로 또는 Base64 URL 문자열)
    VAPID_SUBJECT      — 연락처 (기본 mailto:admin@wooripharmacy.local)

- VAPID 키가 없거나 pywebpush 가 설치돼 있지 않으면 configured=False 로 조용히 no-op —
  서버 기동·주문 접수·채팅은 아무 영향 없이 그대로 동작한다.
- 만료된 구독(HTTP 404 / 410)은 발송 실패 시 저장소에서 자동 삭제한다.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

log = logging.getLogger("woori.web_push")

try:  # pragma: no cover - 운영(Render) 환경에서 requirements.txt 로 설치된다
    from pywebpush import WebPushException, webpush
except Exception:  # noqa: BLE001 - 미설치 환경(로컬·테스트)에서도 서버가 그대로 동작하도록
    webpush = None  # type: ignore[assignment]

    class WebPushException(Exception):  # type: ignore[no-redef]
        """pywebpush 미설치 환경용 대체 예외 — response.status_code 를 들고 다닌다."""

        def __init__(self, message: str = "", response: Any = None) -> None:
            super().__init__(message)
            self.response = response


DEFAULT_VAPID_SUBJECT = "mailto:admin@wooripharmacy.local"
EXPIRED_STATUS_CODES = (404, 410)
# 📲 안드로이드 FCM 즉시 전달 — Urgency: high(잠금화면·Doze 에서도 바로 깨워 알림) + TTL 1시간(오프라인 때도 보관)
PUSH_TTL_SECONDS = 3600
PUSH_URGENCY = "high"


def _env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def vapid_public_key() -> str:
    """브라우저에 내려 주는 VAPID 공개키 (Base64 URL)."""
    return _env("VAPID_PUBLIC_KEY")


def vapid_private_key() -> str:
    """서버 서명용 VAPID 비밀키."""
    return _env("VAPID_PRIVATE_KEY")


def vapid_subject() -> str:
    """VAPID 연락처 (기본 mailto:admin@wooripharmacy.local)."""
    return _env("VAPID_SUBJECT", DEFAULT_VAPID_SUBJECT) or DEFAULT_VAPID_SUBJECT


def is_configured() -> bool:
    """pywebpush 라이브러리와 VAPID 공개·비밀키가 모두 준비됐을 때만 True."""
    return bool(webpush is not None and vapid_public_key() and vapid_private_key())


def build_payload(title: str, body: str, url: str = "/admin", tag: str = "") -> str:
    """서비스 워커(sw.js)의 push 이벤트가 JSON.parse 하는 알림 본문."""
    return json.dumps(
        {
            "title": str(title or "우리약국"),
            "body": str(body or ""),
            "url": str(url or "/admin"),
            "tag": str(tag or ""),
        },
        ensure_ascii=False,
    )


def _response_status_code(exc: Exception) -> int:
    """WebPushException.response 에서 HTTP 상태 코드를 꺼낸다 (없으면 0)."""
    resp = getattr(exc, "response", None)
    try:
        return int(getattr(resp, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def subscription_info(subscription: dict) -> dict:
    """저장된 구독 행(endpoint·p256dh·auth)을 pywebpush 가 받는 형식으로 바꾼다."""
    return {
        "endpoint": str(subscription.get("endpoint") or ""),
        "keys": {
            "p256dh": str(subscription.get("p256dh") or ""),
            "auth": str(subscription.get("auth") or ""),
        },
    }


def send_to_subscription(subscription: dict, payload: str, *, timeout: int = 10) -> tuple[bool, bool, int]:
    """구독 1건에 푸시 발송 → (ok, expired, status_code).

    expired=True 면 만료된 구독(404/410)이라 저장소에서 지워야 한다.
    """
    if not is_configured():
        return False, False, 0
    try:
        webpush(  # type: ignore[misc]
            subscription_info=subscription_info(subscription),
            data=payload,
            vapid_private_key=vapid_private_key(),
            vapid_claims={"sub": vapid_subject()},
            ttl=PUSH_TTL_SECONDS,
            headers={"Urgency": PUSH_URGENCY},
            timeout=timeout,
        )
        return True, False, 0
    except WebPushException as exc:
        status = _response_status_code(exc)
        return False, status in EXPIRED_STATUS_CODES, status
    except Exception as exc:  # noqa: BLE001 - 푸시 실패가 주문·채팅 흐름을 막지 않는다
        log.warning("web push 발송 실패(무시): %s", exc)
        return False, False, 0


def send_admin_push(
    store: Any,
    title: str,
    body: str,
    url: str = "/admin",
    tag: str = "",
    *,
    background: bool = True,
    timeout: int = 10,
) -> dict[str, int]:
    """모든 사장님 구독(admin_push_subscriptions)에 푸시를 보낸다.

    - 기본(background=True): 백그라운드 스레드로 발송 — 요청 응답을 늦추지 않는다.
    - 만료(404/410) 구독은 store.delete_push_subscription(endpoint) 로 자동 삭제한다.
    - VAPID 키가 없으면 조용히 no-op — {"sent": 0, "failed": 0, "removed": 0}.
    """
    summary = {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}
    if not is_configured():
        log.warning("사장님 Web Push 생략(not_configured: VAPID 키 또는 pywebpush 없음) — %s | %s", title, body[:80])
        return summary
    try:
        subscriptions = store.list_push_subscriptions()
    except Exception as exc:  # noqa: BLE001 - 구독 조회 실패로 서버 흐름을 막지 않는다
        log.warning("web push 구독 목록 조회 실패(무시): %s", exc)
        return summary
    summary["subscriptions"] = len(subscriptions)
    if not subscriptions:
        log.warning("사장님 Web Push 생략(no_subscriptions: 등록된 사장님 기기 없음) — %s | %s", title, body[:80])
        return summary
    payload = build_payload(title, body, url, tag)

    def _run() -> None:
        for sub in subscriptions:
            ok, expired, status = send_to_subscription(sub, payload, timeout=timeout)
            if ok:
                summary["sent"] += 1
                continue
            summary["failed"] += 1
            if expired:
                endpoint = str(sub.get("endpoint") or "")
                try:
                    store.delete_push_subscription(endpoint)
                    summary["removed"] += 1
                    log.info("만료된 푸시 구독을 삭제했어요(%s): %s", status, endpoint[:80])
                except Exception as exc:  # noqa: BLE001
                    log.warning("만료된 푸시 구독 삭제 실패(무시): %s", exc)
        # 발송 결과 요약 — Render 로그에서 sent/failed/removed/subscriptions 를 바로 확인할 수 있게 남긴다
        log.info(
            "사장님 Web Push 결과: sent=%d failed=%d removed=%d subscriptions=%d — %s | %s",
            summary["sent"], summary["failed"], summary["removed"], summary["subscriptions"], title, body[:80],
        )
        if summary["failed"]:
            log.warning(
                "사장님 Web Push 실패 있음: sent=%d failed=%d removed=%d subscriptions=%d — %s",
                summary["sent"], summary["failed"], summary["removed"], summary["subscriptions"], title,
            )

    if background:
        try:
            threading.Thread(target=_run, name="woori-web-push", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            log.warning("web push 백그라운드 발송을 시작하지 못했습니다(무시): %s", exc)
        return summary
    _run()
    return summary


def send_order_push(
    store: Any,
    order_id: str,
    title: str,
    body: str,
    url: str = "/chat",
    tag: str = "",
    *,
    background: bool = True,
    timeout: int = 10,
) -> dict[str, int]:
    """📲 한 주문의 손님 구독(order_push_subscriptions)에 진행 푸시를 보낸다.

    - 기본(background=True): 백그라운드 스레드로 발송 — 요청 응답을 늦추지 않는다.
    - 만료(404/410) 구독은 store.delete_order_push_subscription(endpoint) 로 자동 삭제한다.
    - VAPID 키가 없으면 조용히 no-op — {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}.
    """
    summary = {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}
    if not is_configured():
        return summary
    clean_order_id = str(order_id or "").strip()
    if not clean_order_id:
        return summary
    try:
        subscriptions = store.list_order_push_subscriptions(clean_order_id)
    except Exception as exc:  # noqa: BLE001 - 구독 조회 실패로 주문 흐름을 막지 않는다
        log.warning("손님 web push 구독 목록 조회 실패(무시): %s", exc)
        return summary
    summary["subscriptions"] = len(subscriptions)
    if not subscriptions:
        return summary
    payload = build_payload(title, body, url, tag)

    def _run() -> None:
        for sub in subscriptions:
            ok, expired, status = send_to_subscription(sub, payload, timeout=timeout)
            if ok:
                summary["sent"] += 1
                continue
            summary["failed"] += 1
            if expired:
                endpoint = str(sub.get("endpoint") or "")
                try:
                    store.delete_order_push_subscription(endpoint)
                    summary["removed"] += 1
                    log.info("만료된 손님 푸시 구독을 삭제했어요(%s): %s", status, endpoint[:80])
                except Exception as exc:  # noqa: BLE001
                    log.warning("만료된 손님 푸시 구독 삭제 실패(무시): %s", exc)

    if background:
        try:
            threading.Thread(target=_run, name="woori-order-web-push", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            log.warning("손님 web push 백그라운드 발송을 시작하지 못했습니다(무시): %s", exc)
        return summary
    _run()
    return summary
