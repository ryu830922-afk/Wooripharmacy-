# -*- coding: utf-8 -*-
"""약사 관리자(/admin) 비밀번호·세션 쿠키·로그인 실패 제한.

- ADMIN_PASSWORD 환경변수가 있으면 그 값을, 없으면 기본값 woori7537 을 쓴다.
  (기본값 사용 중이면 화면에 경고 배너를 띄운다.)
- 세션 쿠키: HMAC-SHA256 서명 + 만료 시각(24시간). 서명 키는 ADMIN_PASSWORD 에서 파생된다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

DEFAULT_ADMIN_PASSWORD = "woori7537"
COOKIE_NAME = "woori_admin"
SESSION_TTL_SECONDS = 24 * 3600
MAX_FAILED_ATTEMPTS = 8
LOCKOUT_SECONDS = 300


def admin_password() -> str:
    value = (os.getenv("ADMIN_PASSWORD") or "").strip()
    return value or DEFAULT_ADMIN_PASSWORD


def using_default_password() -> bool:
    return not (os.getenv("ADMIN_PASSWORD") or "").strip()


def check_password(candidate: object) -> bool:
    if not isinstance(candidate, str):
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), admin_password().encode("utf-8"))


# ---------------------------------------------------------------------------
# 서명 세션 토큰
# ---------------------------------------------------------------------------

def _sign(payload: bytes) -> bytes:
    key = hashlib.sha256(("woori-admin-session:" + admin_password()).encode("utf-8")).digest()
    return hmac.new(key, payload, hashlib.sha256).digest()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def create_session(now: float | None = None, ttl: int = SESSION_TTL_SECONDS) -> str:
    issued = time.time() if now is None else now
    payload = json.dumps(
        {"iat": int(issued), "exp": int(issued + ttl), "n": secrets.token_hex(8)},
        separators=(",", ":"),
    ).encode("utf-8")
    return f"{_b64e(payload)}.{_b64e(_sign(payload))}"


def verify_session(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    try:
        payload = _b64d(body)
        provided = _b64d(sig)
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(provided, _sign(payload)):
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        exp = int(data.get("exp", 0))
    except (TypeError, ValueError):
        return None
    if exp < int(time.time()):
        return None
    return data


# ---------------------------------------------------------------------------
# 로그인 실패 제한 (인메모리)
# ---------------------------------------------------------------------------

_fail_lock = threading.Lock()
_failures: dict[str, list[float]] = {}


def _prune(client_key: str, now: float) -> list[float]:
    items = [t for t in _failures.get(client_key, []) if now - t < LOCKOUT_SECONDS]
    _failures[client_key] = items
    return items


def is_locked_out(client_key: str) -> tuple[bool, int]:
    """(잠겼는지, 남은 초)"""
    now = time.time()
    with _fail_lock:
        items = _prune(client_key, now)
        if len(items) >= MAX_FAILED_ATTEMPTS:
            return True, max(1, int(LOCKOUT_SECONDS - (now - items[0])))
    return False, 0


def record_failure(client_key: str) -> None:
    now = time.time()
    with _fail_lock:
        items = _prune(client_key, now)
        items.append(now)
        _failures[client_key] = items


def clear_failures(client_key: str) -> None:
    with _fail_lock:
        _failures.pop(client_key, None)


def reset_rate_limits() -> None:
    with _fail_lock:
        _failures.clear()
