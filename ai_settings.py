# -*- coding: utf-8 -*-
"""우리약국(호치민) AI 답변 설정 저장소 — SQLite(주문과 같은 DB 파일의 settings 테이블).

- 주문 저장소(orders.py)와 같은 SQLite 파일을 쓴다. (ORDERS_DB_PATH, 기본값은 이 파일과 같은 폴더의 orders.db)
- 항목:
    custom_instructions : 사장님이 자유롭게 적는 AI 답변 추가 지침/규칙 (기본 "")
    welcome_greeting    : /chat 첫 인사 말풍선의 맨 위 본문 (약국 공지 위쪽, 여러 줄 가능, 최대 1,000자).
                          DB에 저장된 적이 없거나 빈 값이면 DEFAULT_WELCOME_GREETING(기존 첫 인사말)을 쓰고,
                          최소주문·영업시간·배달 예상 시간 줄과 노란 공지 박스(welcome_notice)는 그 뒤에 그대로 붙는다.
    welcome_notice      : /chat 첫 인사 말풍선에 표시할 추가 공지 (여러 줄 가능, 최대 1,000자).
                          DB에 저장된 적이 없으면 DEFAULT_WELCOME_NOTICE(사장님이 주신 첫 인사 공지)를 쓰고,
                          사장님이 /admin [비우기]로 빈 값을 저장한 경우에만 빈 값으로 표시된다.
    quick_replies       : /chat 하단 빠른 질문 버튼 문구 목록 (문자열 리스트, 최대 8개·항목당 40자).
                          DB에는 JSON 문자열로 저장하고, 읽을 때는 리스트로 돌려준다.
                          저장된 적이 없거나 빈 값이면 DEFAULT_QUICK_REPLIES(기본 버튼)를 쓴다.
    ai_auto_reply_enabled : 전역 AI 자동 답변 스위치 (기본 False = OFF).
                          OFF  → 빠른질문(quick reply)만 규칙·AI 자동 답변, 자유 질문·사진은 AI를 부르지 않고
                                 직원 답변 대기(needs_staff)로 넘긴다.
                          ON   → 자유 질문까지 모두 기존 AI 자동 답변.
                          DB에 저장된 적이 없으면 False(OFF)로 동작한다.
    updated_at          : 마지막 저장 시각 (호치민 시간 ISO, 한 번도 저장하지 않았으면 "")
- 저장하면 다음 /api/chat 호출부터 곧바로 반영된다. (서버 재시작·재배포 불필요)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from orders import now_vn

MAX_CUSTOM_INSTRUCTIONS = 2000
MAX_WELCOME_NOTICE = 1000
MAX_WELCOME_GREETING = 1000
MAX_QUICK_REPLIES = 8
MAX_QUICK_REPLY_LEN = 40

# 전역 AI 자동 답변 기본값 — OFF(빠른질문만 자동·AI 답변 / 자유 질문은 직원 직접 답변)
DEFAULT_AI_AUTO_REPLY_ENABLED = False

# settings 테이블에 저장하는 ai_auto_reply_enabled 문자열 값
_TRUE_FLAGS = ("1", "true", "on", "yes", "y")
_FALSE_FLAGS = ("0", "false", "off", "no", "n", "")

# /chat 하단 빠른 질문 버튼 기본값 (2개: '영업 및 배달시간'·'배달받을 장소 배달료 확인')
# 사장님 요청(2026-12-23 "빠른질문에 영업 및 배달시간, 배달받을 장소 배달료확인 이거두개만 넣어줘")으로 2개만 남긴다.
# 제거된 '조제약 원해요'·'약국 직원상담'·'약추천 (증상말씀해주세요)' 문구의 AI 답변 규칙·직원 연결 감지는 직접 입력/설정 시 그대로 동작한다.
DEFAULT_QUICK_REPLIES: list[str] = [
    "영업 및 배달시간",
    "배달받을 장소 배달료 확인",
]

# 사장님이 /admin 에서 수정하기 전까지 쓰는 첫 인사말 본문 기본값 — 기존 /chat addWelcome() 인사말 그대로
DEFAULT_WELCOME_GREETING = (
    "안녕하세요! 우리약국(호치민)은 한국인이 운영하고 있는 약국입니다 💊\n\n"
    "✌️주문방법✌️\n"
    "- 전체메뉴에서 필요한 약 주문\n"
    "- 약국 직원 상담 통해 주문 (상담요청이 많을 시 답변이 다소 늦어질수 있는점 참고 부탁드립니다)\n"
    "💥배달 완료 후 약 주문내역이 모두 삭제됩니다💥"
)

# 사장님이 주신 첫 인사 공지 기본값 (원문 그대로, 줄바꿈 유지)
DEFAULT_WELCOME_NOTICE = (
    "안녕하세요? 한국인이 운영하는 우리약국입니다\n"
    "1. 결제시 가능하면 이체로 부탁드립니다. 현금결제시 배달시간이 지연 될 수 있습니다 (이체시 입금 확인후 배달 진행합니다)\n"
    "- (베트남계좌)SHINHAN BANK 700-027-731495 Ryu yeon wook\n"
    "- (한국계좌) 국민은행 574401-01-310736 류연욱입니다 (네이버환율로 입금부탁드립니다)\n"
    "2. 배송중에 개인적인 사정으로 주문취소 시 더이상 우리약국에서 주문이 불가합니다"
)

# update() 에 넘기는 항목 중 '값을 바꿀지'를 구분하는 표시
_UNSET = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


class AISettingsError(ValueError):
    """AI 답변 설정 입력 오류."""

    def __init__(self, message: str, code: str = "invalid", status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


def _default_db_path() -> str:
    env = (os.getenv("ORDERS_DB_PATH") or "").strip()
    if env:
        return env
    return str(Path(__file__).resolve().parent / "orders.db")


def _clean_text(value: Any, *, field: str, max_len: int, multiline: bool) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AISettingsError(f"{field} 형식이 올바르지 않습니다.")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if multiline:
        text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    else:
        text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        raise AISettingsError(
            f"{field}은(는) {max_len:,}자까지 입력할 수 있습니다. (현재 {len(text):,}자)",
            code="too_long",
        )
    return text


def _clean_welcome_notice(value: Any) -> str:
    """첫 인사 공지 정리 — 줄바꿈은 그대로 두고, 한 줄 안의 연속 공백(스페이스·탭)만 하나로 정리한다."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AISettingsError("첫 인사 공지 형식이 올바르지 않습니다.")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")).strip()
    if len(text) > MAX_WELCOME_NOTICE:
        raise AISettingsError(
            f"첫 인사 공지는 {MAX_WELCOME_NOTICE:,}자까지 입력할 수 있습니다. (현재 {len(text):,}자)",
            code="too_long",
        )
    return text


def _clean_welcome_greeting(value: Any) -> str:
    """첫 인사말 본문 정리 — welcome_notice 와 같은 방식(줄바꿈 유지, 줄 안 연속 공백만 정리, 최대 1,000자)."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AISettingsError("첫 인사말 본문 형식이 올바르지 않습니다.")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")).strip()
    if len(text) > MAX_WELCOME_GREETING:
        raise AISettingsError(
            f"첫 인사말 본문은 {MAX_WELCOME_GREETING:,}자까지 입력할 수 있습니다. (현재 {len(text):,}자)",
            code="too_long",
        )
    return text


def _clean_quick_replies(value: Any) -> list[str]:
    """빠른 질문 버튼 목록 정리 — 문자열 리스트 또는 줄바꿈 구분 텍스트를 받는다.

    - 빈 줄·빈 항목은 버리고, 한 항목 안의 연속 공백은 하나로 정리한다.
    - 같은 문구가 두 번 있으면 한 번만 남긴다.
    - 비어 있으면 기본값(DEFAULT_QUICK_REPLIES)으로 복원한다.
    - 최대 MAX_QUICK_REPLIES(8)개, 항목당 MAX_QUICK_REPLY_LEN(40)자.
    """
    if value is None:
        value = ""
    if isinstance(value, str):
        raw_items: list[Any] = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    elif isinstance(value, list):
        raw_items = value
    else:
        raise AISettingsError("빠른 질문 버튼 형식이 올바르지 않습니다.")
    items: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, str):
            raise AISettingsError("빠른 질문 버튼 형식이 올바르지 않습니다.")
        text = re.sub(r"\s+", " ", raw).strip()
        if not text:
            continue
        if len(text) > MAX_QUICK_REPLY_LEN:
            raise AISettingsError(
                f"빠른 질문 버튼은 항목당 {MAX_QUICK_REPLY_LEN}자까지 입력할 수 있습니다. (현재 {len(text)}자)",
                code="too_long",
            )
        if text in seen:
            continue
        seen.add(text)
        items.append(text)
    if len(items) > MAX_QUICK_REPLIES:
        raise AISettingsError(
            f"빠른 질문 버튼은 최대 {MAX_QUICK_REPLIES}개까지 입력할 수 있습니다. (현재 {len(items)}개)",
            code="too_many",
        )
    return items or list(DEFAULT_QUICK_REPLIES)


def _parse_flag(raw: Any, *, default: bool = DEFAULT_AI_AUTO_REPLY_ENABLED) -> bool:
    """settings 테이블에 저장된 불리언 문자열을 읽는다. 키가 없거나 잘못된 값이면 default(기본 OFF)."""
    if raw is None:
        return bool(default)
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in _TRUE_FLAGS:
        return True
    if text in _FALSE_FLAGS:
        return False
    return bool(default)


def _clean_flag(value: Any) -> bool:
    """관리자 요청의 ai_auto_reply_enabled 값을 검증해 bool 로 바꾼다."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_FLAGS:
            return True
        if text in _FALSE_FLAGS:
            return False
    raise AISettingsError("AI 자동 답변 설정은 true/false 값이어야 합니다.")


def _parse_quick_replies(raw: str | None) -> list[str]:
    """settings 테이블에 JSON 으로 저장된 빠른 질문 목록을 읽는다. 없거나 비었으면 기본값."""
    if not raw:
        return list(DEFAULT_QUICK_REPLIES)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return list(DEFAULT_QUICK_REPLIES)
    if not isinstance(parsed, list):
        return list(DEFAULT_QUICK_REPLIES)
    items: list[str] = []
    for value in parsed:
        if not isinstance(value, str):
            continue
        text = re.sub(r"\s+", " ", value).strip()[:MAX_QUICK_REPLY_LEN]
        if text:
            items.append(text)
        if len(items) >= MAX_QUICK_REPLIES:
            break
    return items or list(DEFAULT_QUICK_REPLIES)


class AISettingsStore:
    """settings 테이블(key/value)에 AI 답변 설정을 저장한다."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = str(db_path or _default_db_path())
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # -- 연결 ---------------------------------------------------------------

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10)
            conn.row_factory = sqlite3.Row
            try:
                if self.db_path != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            conn.executescript(_SCHEMA)
            conn.commit()
            self._conn = conn
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    def reset(self) -> None:
        """저장된 설정을 모두 지운다(테스트용)."""
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("DELETE FROM settings")

    # -- 읽기 ---------------------------------------------------------------

    def _read(self, conn: sqlite3.Connection) -> dict[str, Any]:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data = {str(row["key"]): str(row["value"] or "") for row in rows}
        # welcome_notice: DB에 저장된 적이 없으면(키 없음) 기본 공지를 쓰고,
        # /admin [비우기]로 빈 문자열이 저장된 경우(키 있음)에는 빈 값을 그대로 돌려준다.
        if "welcome_notice" in data:
            welcome_notice = data["welcome_notice"]
        else:
            welcome_notice = DEFAULT_WELCOME_NOTICE
        # welcome_greeting: 저장된 적이 없거나 빈 값이면 기본 인사말 본문으로 되돌린다.
        welcome_greeting = data.get("welcome_greeting", "") or DEFAULT_WELCOME_GREETING
        return {
            "custom_instructions": data.get("custom_instructions", ""),
            "welcome_greeting": welcome_greeting,
            "welcome_notice": welcome_notice,
            "quick_replies": _parse_quick_replies(data.get("quick_replies")),
            # 키가 없는 기존 DB 도 기본값 False(OFF — 빠른질문만 AI 답변)로 안전하게 동작한다.
            "ai_auto_reply_enabled": _parse_flag(data.get("ai_auto_reply_enabled")),
            "updated_at": data.get("updated_at", ""),
        }

    def get(self) -> dict[str, Any]:
        """현재 저장된 설정(dict)을 돌려준다. (quick_replies 는 문자열 리스트)"""
        with self._lock:
            return self._read(self._db())

    # -- 저장 ---------------------------------------------------------------

    def update(self, payload: Any) -> dict[str, Any]:
        """관리자 요청 본문(dict)을 검증해 저장하고, 저장 후 설정을 돌려준다.

        - custom_instructions / welcome_greeting / welcome_notice / quick_replies / ai_auto_reply_enabled 중
          넘어온 항목만 바꾼다(부분 수정 가능).
        - 아무 항목도 없으면 AISettingsError(empty_update).
        """
        if not isinstance(payload, dict):
            raise AISettingsError("설정 형식이 올바르지 않습니다.")
        if not any(
            key in payload
            for key in ("custom_instructions", "welcome_greeting", "welcome_notice", "quick_replies", "ai_auto_reply_enabled")
        ):
            raise AISettingsError(
                "저장할 설정 항목이 없습니다. (custom_instructions / welcome_greeting / welcome_notice / quick_replies / ai_auto_reply_enabled)",
                code="empty_update",
            )

        custom = _UNSET
        greeting = _UNSET
        notice = _UNSET
        quick = _UNSET
        auto_reply = _UNSET
        if "custom_instructions" in payload:
            custom = _clean_text(
                payload.get("custom_instructions"),
                field="사장님 추가 안내 지침",
                max_len=MAX_CUSTOM_INSTRUCTIONS,
                multiline=True,
            )
        if "welcome_notice" in payload:
            notice = _clean_welcome_notice(payload.get("welcome_notice"))
        if "welcome_greeting" in payload:
            greeting = _clean_welcome_greeting(payload.get("welcome_greeting"))
        if "quick_replies" in payload:
            quick = _clean_quick_replies(payload.get("quick_replies"))
        if "ai_auto_reply_enabled" in payload:
            auto_reply = _clean_flag(payload.get("ai_auto_reply_enabled"))

        updates: dict[str, str] = {}
        if custom is not _UNSET:
            updates["custom_instructions"] = str(custom)
        if greeting is not _UNSET:
            updates["welcome_greeting"] = str(greeting)
        if notice is not _UNSET:
            updates["welcome_notice"] = str(notice)
        if quick is not _UNSET:
            updates["quick_replies"] = json.dumps(quick, ensure_ascii=False)
        if auto_reply is not _UNSET:
            updates["ai_auto_reply_enabled"] = "1" if auto_reply else "0"
        updates["updated_at"] = now_vn()

        with self._lock:
            conn = self._db()
            with conn:
                for key, value in updates.items():
                    conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, value),
                    )
            return self._read(conn)
