# -*- coding: utf-8 -*-
"""우리약국(호치민) AI 답변 설정 저장소 — SQLite(주문과 같은 DB 파일의 settings 테이블).

- 주문 저장소(orders.py)와 같은 SQLite 파일을 쓴다. (ORDERS_DB_PATH, 기본값은 이 파일과 같은 폴더의 orders.db)
- 항목:
    custom_instructions : 사장님이 자유롭게 적는 AI 답변 추가 지침/규칙 (기본 "")
    welcome_notice      : /chat 첫 인사 말풍선에 표시할 추가 공지 한 줄 (기본 "")
    updated_at          : 마지막 저장 시각 (호치민 시간 ISO, 한 번도 저장하지 않았으면 "")
- 저장하면 다음 /api/chat 호출부터 곧바로 반영된다. (서버 재시작·재배포 불필요)
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from orders import now_vn

MAX_CUSTOM_INSTRUCTIONS = 2000
MAX_WELCOME_NOTICE = 300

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

    def _read(self, conn: sqlite3.Connection) -> dict[str, str]:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data = {str(row["key"]): str(row["value"] or "") for row in rows}
        return {
            "custom_instructions": data.get("custom_instructions", ""),
            "welcome_notice": data.get("welcome_notice", ""),
            "updated_at": data.get("updated_at", ""),
        }

    def get(self) -> dict[str, str]:
        """현재 저장된 설정(dict)을 돌려준다."""
        with self._lock:
            return self._read(self._db())

    # -- 저장 ---------------------------------------------------------------

    def update(self, payload: Any) -> dict[str, str]:
        """관리자 요청 본문(dict)을 검증해 저장하고, 저장 후 설정을 돌려준다.

        - custom_instructions / welcome_notice 중 넘어온 항목만 바꾼다(부분 수정 가능).
        - 두 항목이 모두 없으면 AISettingsError(empty_update).
        """
        if not isinstance(payload, dict):
            raise AISettingsError("설정 형식이 올바르지 않습니다.")
        if "custom_instructions" not in payload and "welcome_notice" not in payload:
            raise AISettingsError(
                "저장할 설정 항목이 없습니다. (custom_instructions / welcome_notice)",
                code="empty_update",
            )

        custom = _UNSET
        notice = _UNSET
        if "custom_instructions" in payload:
            custom = _clean_text(
                payload.get("custom_instructions"),
                field="사장님 추가 안내 지침",
                max_len=MAX_CUSTOM_INSTRUCTIONS,
                multiline=True,
            )
        if "welcome_notice" in payload:
            notice = _clean_text(
                payload.get("welcome_notice"),
                field="첫 인사 공지",
                max_len=MAX_WELCOME_NOTICE,
                multiline=False,
            )

        updates: dict[str, str] = {}
        if custom is not _UNSET:
            updates["custom_instructions"] = str(custom)
        if notice is not _UNSET:
            updates["welcome_notice"] = str(notice)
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
