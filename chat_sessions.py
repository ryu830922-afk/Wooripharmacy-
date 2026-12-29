# -*- coding: utf-8 -*-
"""우리약국(호치민) 손님 채팅 세션 · 메시지 저장소 — SQLite.

`/chat` 손님마다 브라우저가 만든 `session_id` 로 대화를 저장하고,
`/admin` 의 [💬 손님 실시간 채팅] 탭과 AI 일시정지(직원 직접 답변) 모드를 지원한다.

- `chat_sessions`  : 세션 1개 = 손님 1명 (needs_staff · staff_takeover · unread_by_staff · 마지막 메시지)
- `chat_messages`  : 메시지 1개 = (session_id, role, text, created_at, staff_takeover, needs_staff,
    products_json, show_delivery_fee_button, show_severe_symptom_button, show_child_info_button,
    action_buttons_json)
    role: "user"(손님) / "assistant"(AI) / "staff"(약국 직원)
    products_json: assistant 답변 아래 붙던 상품 카드([담기]/[담기 · 옵션 선택]) 목록 JSON — /chat 재접속 시 카드 복원용
    action_buttons_json: assistant 말풍선 아래 인라인 버튼([약국직원연결] 등) 목록 JSON — /chat 재접속·폴링 복원용
- DB 경로: ORDERS_DB_PATH 환경변수, 기본값은 이 파일과 같은 폴더의 orders.db (주문과 같은 파일)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from orders import VN_TZ, now_vn

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
ROLES = ("user", "assistant", "staff")
MAX_USER_MESSAGE_LEN = 2000
MAX_ASSISTANT_MESSAGE_LEN = 20000
MAX_STAFF_MESSAGE_LEN = 2000
MAX_PREVIEW_LEN = 160
# /chat 재접속 시 복원할 상품 카드 최대 개수 (한 메시지에 저장하는 상품 카드 수)
MAX_STORED_PRODUCT_CARDS = 50
# 말풍선 아래 인라인 버튼([약국직원연결] 등) 저장 상한
MAX_STORED_ACTION_BUTTONS = 4
MAX_ACTION_BUTTON_LABEL_LEN = 40
# 모바일 더블탭 등으로 같은 메시지가 짧은 간격에 두 번 저장되는 것을 막는 중복 가드 창(초)
DEDUP_WINDOW_SECONDS = 3.0
# ⏱️ 미주문 채팅 자동 종료 — 마지막 대화(손님 메시지·직원 답장) 후 이 시간(분) 동안
# 주문도 추가 답변도 없으면 문의를 자동으로 종료한다.
AUTO_CLOSE_IDLE_MINUTES = 30
# 종료된 것으로 보는 주문 상태 — 이 상태가 아닌 주문이 세션에 연결되어 있으면 자동 종료하지 않는다.
ORDER_FINAL_STATUSES = ("completed", "cancelled")
# 👋 손님 [나가기] 버튼 · 30분 무응답 자동 종료 때 남기는 안내
LEAVE_MESSAGE = "주문 종료되었습니다. 이용해 주셔서 감사합니다! 필요하실 때 영업시간 내 언제든 문의해 주세요."


class ChatSessionError(ValueError):
    """채팅 세션 입력/조회 오류."""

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


def normalize_session_id(value: Any) -> str:
    """브라우저가 만든 session_id 를 검증한다. 비어 있으면 빈 문자열(세션 저장 안 함)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ChatSessionError("session_id 형식이 올바르지 않습니다.", code="invalid_session_id")
    text = value.strip()
    if not text:
        return ""
    if not SESSION_ID_RE.fullmatch(text):
        raise ChatSessionError(
            "session_id 형식이 올바르지 않습니다. (영문·숫자·-·_ 8~64자)",
            code="invalid_session_id",
        )
    return text


def _clean_text(value: Any, *, field: str, max_len: int, required: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ChatSessionError(f"{field} 형식이 올바르지 않습니다.")
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if required and not text:
        raise ChatSessionError(f"{field}을(를) 입력해 주세요.")
    if len(text) > max_len:
        raise ChatSessionError(f"{field}은(는) {max_len:,}자까지 입력할 수 있습니다.", code="too_long")
    return text


_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    needs_staff INTEGER NOT NULL DEFAULT 0,
    staff_takeover INTEGER NOT NULL DEFAULT 0,
    unread_by_staff INTEGER NOT NULL DEFAULT 0,
    last_message TEXT NOT NULL DEFAULT '',
    last_message_role TEXT NOT NULL DEFAULT '',
    last_message_at TEXT NOT NULL DEFAULT '',
    needs_staff_at TEXT NOT NULL DEFAULT '',
    staff_takeover_at TEXT NOT NULL DEFAULT '',
    closed INTEGER NOT NULL DEFAULT 0,
    closed_at TEXT NOT NULL DEFAULT '',
    pre_order_closed INTEGER NOT NULL DEFAULT 0,
    pre_order_closed_at TEXT NOT NULL DEFAULT '',
    pre_order_closed_reason TEXT NOT NULL DEFAULT '',
    customer_blocked INTEGER NOT NULL DEFAULT 0,
    customer_blocked_at TEXT NOT NULL DEFAULT '',
    customer_blocked_reason TEXT NOT NULL DEFAULT '',
    reorder_from_order_id TEXT NOT NULL DEFAULT '',
    reorder_base_fee_vnd INTEGER NOT NULL DEFAULT 0,
    reorder_fee_multiplier INTEGER NOT NULL DEFAULT 0,
    reorder_accepted_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    staff_takeover INTEGER NOT NULL DEFAULT 0,
    needs_staff INTEGER NOT NULL DEFAULT 0,
    products_json TEXT NOT NULL DEFAULT '',
    show_delivery_fee_button INTEGER NOT NULL DEFAULT 0,
    show_severe_symptom_button INTEGER NOT NULL DEFAULT 0,
    show_child_info_button INTEGER NOT NULL DEFAULT 0,
    action_buttons_json TEXT NOT NULL DEFAULT '',
    suggestion_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated ON chat_sessions(updated_at);
"""


class ChatSessionStore:
    """chat_sessions + chat_messages 테이블 저장소."""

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
            self._migrate(conn)
            conn.commit()
            self._conn = conn
        return self._conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """기존 DB 에 빠진 컬럼이 있으면 추가한다.

        - chat_sessions: closed · closed_at
        - chat_messages: products_json · show_delivery_fee_button · show_severe_symptom_button · show_child_info_button
          · action_buttons_json
          (assistant 메시지의 상품 카드·버튼 메타데이터 — /chat 재접속 시 상품 카드·담기 버튼 복원용)
        """
        existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(chat_sessions)").fetchall()}
        if "closed" not in existing:
            conn.execute("ALTER TABLE chat_sessions ADD COLUMN closed INTEGER NOT NULL DEFAULT 0")
        if "closed_at" not in existing:
            conn.execute("ALTER TABLE chat_sessions ADD COLUMN closed_at TEXT NOT NULL DEFAULT ''")
        # ✅ 주문 전 문의 종료 플래그 — 사장님 [닫기](수동) 또는 주문 접수(자동)로 닫힘.
        #    needs_staff 를 다시 올리면(손님 [약국직원연결] 재요청) 자동으로 0 으로 풀린다.
        if "pre_order_closed" not in existing:
            conn.execute("ALTER TABLE chat_sessions ADD COLUMN pre_order_closed INTEGER NOT NULL DEFAULT 0")
        if "pre_order_closed_at" not in existing:
            conn.execute("ALTER TABLE chat_sessions ADD COLUMN pre_order_closed_at TEXT NOT NULL DEFAULT ''")
        # 🔒 주문 전 문의 닫힘 사유 — 'order'(주문 접수로 자동 닫힘: 주문 채팅·종료 후 새 세션) / 'admin'(사장님 [닫기])
        if "pre_order_closed_reason" not in existing:
            conn.execute("ALTER TABLE chat_sessions ADD COLUMN pre_order_closed_reason TEXT NOT NULL DEFAULT ''")
        # 🚫 '개인사정으로 인한 주문취소' 자동 주문 차단 (세션 단위) — 다시 열어도 모든 버튼 비활성화
        # 🔄 10분 무응답 자동 취소 후 [재주문] — 이전 배달료의 2배 배율을 새 주문 접수 때까지 세션에 보관
        for column, ddl in (
            ("customer_blocked", "INTEGER NOT NULL DEFAULT 0"),
            ("customer_blocked_at", "TEXT NOT NULL DEFAULT ''"),
            ("customer_blocked_reason", "TEXT NOT NULL DEFAULT ''"),
            ("reorder_from_order_id", "TEXT NOT NULL DEFAULT ''"),
            ("reorder_base_fee_vnd", "INTEGER NOT NULL DEFAULT 0"),
            ("reorder_fee_multiplier", "INTEGER NOT NULL DEFAULT 0"),
            ("reorder_accepted_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in existing:
                conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {column} {ddl}")
        message_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
        if "products_json" not in message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN products_json TEXT NOT NULL DEFAULT ''")
        if "show_delivery_fee_button" not in message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN show_delivery_fee_button INTEGER NOT NULL DEFAULT 0")
        if "show_severe_symptom_button" not in message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN show_severe_symptom_button INTEGER NOT NULL DEFAULT 0")
        if "show_child_info_button" not in message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN show_child_info_button INTEGER NOT NULL DEFAULT 0")
        if "action_buttons_json" not in message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN action_buttons_json TEXT NOT NULL DEFAULT ''")
        if "suggestion_json" not in message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN suggestion_json TEXT NOT NULL DEFAULT ''")

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    def reset(self) -> None:
        """저장된 세션·메시지를 모두 지운다(테스트용)."""
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute("DELETE FROM chat_messages")
                conn.execute("DELETE FROM chat_sessions")

    # -- 변환 ---------------------------------------------------------------

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": str(row["session_id"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "needs_staff": bool(row["needs_staff"]),
            "staff_takeover": bool(row["staff_takeover"]),
            "unread_by_staff": int(row["unread_by_staff"] or 0),
            "last_message": row["last_message"] or "",
            "last_message_role": row["last_message_role"] or "",
            "last_message_at": row["last_message_at"] or "",
            "needs_staff_at": row["needs_staff_at"] or "",
            "staff_takeover_at": row["staff_takeover_at"] or "",
            "closed": bool(row["closed"]) if "closed" in row.keys() else False,
            "closed_at": (row["closed_at"] or "") if "closed_at" in row.keys() else "",
            "pre_order_closed": bool(row["pre_order_closed"]) if "pre_order_closed" in row.keys() else False,
            "pre_order_closed_at": (row["pre_order_closed_at"] or "") if "pre_order_closed_at" in row.keys() else "",
            "pre_order_closed_reason": (
                (row["pre_order_closed_reason"] or "") if "pre_order_closed_reason" in row.keys() else ""
            ),
            "customer_blocked": bool(row["customer_blocked"]) if "customer_blocked" in row.keys() else False,
            "customer_blocked_at": (row["customer_blocked_at"] or "") if "customer_blocked_at" in row.keys() else "",
            "customer_blocked_reason": (
                (row["customer_blocked_reason"] or "") if "customer_blocked_reason" in row.keys() else ""
            ),
            "reorder_from_order_id": (
                (row["reorder_from_order_id"] or "") if "reorder_from_order_id" in row.keys() else ""
            ),
            "reorder_base_fee_vnd": (
                int(row["reorder_base_fee_vnd"] or 0) if "reorder_base_fee_vnd" in row.keys() else 0
            ),
            "reorder_fee_multiplier": (
                int(row["reorder_fee_multiplier"] or 0) if "reorder_fee_multiplier" in row.keys() else 0
            ),
            "reorder_accepted_at": (
                (row["reorder_accepted_at"] or "") if "reorder_accepted_at" in row.keys() else ""
            ),
        }

    @staticmethod
    def _parse_products(raw: Any) -> list[dict[str, Any]]:
        """저장된 products_json 문자열을 상품 카드 목록으로 되돌린다. 비었거나 잘못된 값이면 빈 목록."""
        if not raw:
            return []
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [p for p in data if isinstance(p, dict)]

    @staticmethod
    def _serialize_products(products: Any) -> str:
        """assistant 메시지의 상품 카드 목록을 JSON 문자열로 바꾼다. 비었거나 잘못된 값이면 빈 문자열."""
        if not isinstance(products, list):
            return ""
        cards = [p for p in products if isinstance(p, dict)][:MAX_STORED_PRODUCT_CARDS]
        if not cards:
            return ""
        try:
            return json.dumps(cards, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""

    @staticmethod
    def _parse_action_buttons(raw: Any) -> list[dict[str, str]]:
        """저장된 action_buttons_json 을 말풍선 아래 인라인 버튼 목록으로 되돌린다. 비었거나 잘못된 값이면 빈 목록."""
        if not raw:
            return []
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        buttons: list[dict[str, str]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            btn_id = str(item.get("id") or "").strip()
            label = str(item.get("label") or "").strip()
            if not btn_id or not label:
                continue
            buttons.append({"id": btn_id[:40], "label": label[:MAX_ACTION_BUTTON_LABEL_LEN]})
            if len(buttons) >= MAX_STORED_ACTION_BUTTONS:
                break
        return buttons

    @staticmethod
    def _serialize_action_buttons(buttons: Any) -> str:
        """assistant 메시지의 인라인 버튼 목록을 JSON 문자열로 바꾼다. 비었거나 잘못된 값이면 빈 문자열."""
        if not isinstance(buttons, (list, tuple)):
            return ""
        cleaned: list[dict[str, str]] = []
        for item in buttons:
            if not isinstance(item, dict):
                continue
            btn_id = str(item.get("id") or "").strip()
            label = str(item.get("label") or "").strip()
            if not btn_id or not label:
                continue
            cleaned.append({"id": btn_id[:40], "label": label[:MAX_ACTION_BUTTON_LABEL_LEN]})
            if len(cleaned) >= MAX_STORED_ACTION_BUTTONS:
                break
        if not cleaned:
            return ""
        try:
            return json.dumps(cleaned, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""

    @staticmethod
    def _parse_suggestion(raw: Any) -> dict[str, Any]:
        """저장된 suggestion_json(오타 유사 약명 제안 메타)을 dict 로 되돌린다. 없거나 잘못된 값이면 빈 dict."""
        if not raw:
            return {}
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        product_name = str(data.get("product_name") or "").strip()
        category_name = str(data.get("category_name") or "").strip()
        if not product_name:
            return {}
        parsed = {"product_name": product_name[:200], "category_name": category_name[:200]}
        availability = str(data.get("availability") or "").strip()
        if availability:
            parsed["availability"] = availability[:40]
        return parsed

    @staticmethod
    def _serialize_suggestion(suggestion: Any) -> str:
        """assistant 메시지의 오타 유사 약명 제안 메타({product_name, category_name})를 JSON 으로 저장한다."""
        if not isinstance(suggestion, dict):
            return ""
        product_name = str(suggestion.get("product_name") or "").strip()
        category_name = str(suggestion.get("category_name") or "").strip()
        if not product_name:
            return ""
        payload = {"product_name": product_name[:200], "category_name": category_name[:200]}
        availability = str(suggestion.get("availability") or "").strip()
        if availability:
            payload["availability"] = availability[:40]
        try:
            return json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        return {
            "id": int(row["id"]),
            "session_id": str(row["session_id"]),
            "role": str(row["role"]),
            "text": row["text"] or "",
            "created_at": row["created_at"],
            "staff_takeover": bool(row["staff_takeover"]),
            "needs_staff": bool(row["needs_staff"]),
            "products": ChatSessionStore._parse_products(row["products_json"]) if "products_json" in keys else [],
            "show_delivery_fee_button": bool(row["show_delivery_fee_button"]) if "show_delivery_fee_button" in keys else False,
            "show_severe_symptom_button": bool(row["show_severe_symptom_button"]) if "show_severe_symptom_button" in keys else False,
            "show_child_info_button": bool(row["show_child_info_button"]) if "show_child_info_button" in keys else False,
            "action_buttons": ChatSessionStore._parse_action_buttons(row["action_buttons_json"]) if "action_buttons_json" in keys else [],
            "suggestion": ChatSessionStore._parse_suggestion(row["suggestion_json"]) if "suggestion_json" in keys else {},
        }

    @staticmethod
    def _preview(text: str) -> str:
        one_line = re.sub(r"\s+", " ", text).strip()
        if len(one_line) > MAX_PREVIEW_LEN:
            return one_line[: MAX_PREVIEW_LEN - 1].rstrip() + "…"
        return one_line

    @staticmethod
    def _parse_at(value: Any) -> datetime | None:
        """ISO 시각 문자열을 호치민 시간대(UTC+7) datetime 으로 바꾼다. 빈 값·형식 오류면 None."""
        text = str(value or "").strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=VN_TZ)
        return dt.astimezone(VN_TZ)

    # -- 세션 ---------------------------------------------------------------

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        session_id = normalize_session_id(session_id)
        if not session_id:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
            return self._row_to_session(row) if row is not None else None

    def ensure_session(self, session_id: str, *, now: Any = None) -> dict[str, Any]:
        """세션이 없으면 만들고, 항상 최신 세션 dict를 돌려준다."""
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO chat_sessions (session_id, created_at, updated_at) VALUES (?, ?, ?)",
                    (session_id, at, at),
                )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        assert row is not None
        return self._row_to_session(row)

    def list_sessions(
        self, limit: int = 100, include_closed: bool = False, *, now: Any = None
    ) -> list[dict[str, Any]]:
        """직원 연결 요청(needs_staff) 세션을 최상단에, 그다음 최근 활동 순으로 돌려준다.

        기본은 활성 문의(closed = 0)만 돌려주고, include_closed=True 면 종료된 문의도 함께 보여준다.
        조회 전에 30분 무응답 미주문 문의를 자동 종료한다.
        """
        try:
            limit = max(1, min(int(limit or 100), 500))
        except (TypeError, ValueError):
            limit = 100
        with self._lock:
            self.auto_close_idle_sessions(now=now)
            conn = self._db()
            where = "" if include_closed else "WHERE closed = 0"
            rows = conn.execute(
                f"""
                SELECT * FROM chat_sessions
                {where}
                ORDER BY needs_staff DESC, updated_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [self._row_to_session(row) for row in rows]

    def list_pre_order_sessions(
        self,
        limit: int = 100,
        exclude_session_ids: Any = None,
        *,
        now: Any = None,
    ) -> list[dict[str, Any]]:
        """💬 주문 전 문의 — 아직 주문이 없고 **지금 직원 연결을 요청 중(needs_staff=1)** 인 손님 세션만 최신순으로 돌려준다.

        - `needs_staff = 1` 인 세션만 — 손님이 [약국직원연결]을 누르거나, 오타 제안에 '아니요'를 답하거나,
          자유 문의로 직원 답변 대기 상태가 된 세션. 인사만 했거나 약 이름 조회·자동 안내만 받은 세션은 제외.
        - 사장님이 확인 완료(ack → needs_staff=0)한 세션은 목록에서 사라지고,
          손님이 다시 직원 연결을 요청하면 needs_staff=1 이 되어 같은 세션이 대화 기록 그대로 다시 나타난다.
        - 실제 손님 메시지(role='user')가 1건 이상 있는 세션만 (빈 세션 제외)
        - 종료(closed=1) 세션 제외 (조회 전 30분 무응답 미주문 문의 자동 종료)
        - 주문이 연결된 세션 제외 — 같은 DB 의 orders 테이블에서 session_id 로 연결된 주문이
          1건이라도 있으면 제외하고, 별도 order_store 의 주문 세션 목록(exclude_session_ids)도 제외한다
          → 주문 카드에 속한 세션은 주문 전 문의 목록에 섞이지 않는다(주문 카드와 완전히 분리)
        반환 항목: 세션 기본 필드 + order_id("") · message_count · user_message_count ·
                   unread_count · ai_paused · last_user_message · last_user_message_at ·
                   last_message_id · last_user_message_id
        """
        try:
            limit = max(1, min(int(limit or 100), 500))
        except (TypeError, ValueError):
            limit = 100
        exclude: set[str] = set()
        for raw in exclude_session_ids or []:
            sid = str(raw or "").strip()
            if sid:
                exclude.add(sid)
        with self._lock:
            self.auto_close_idle_sessions(now=now)
            conn = self._db()
            order_columns = {str(r["name"]) for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
            # 🚚 진행 중(완료·취소 아님) 주문이 연결된 세션만 제외한다 — 이전에 배달 완료·취소된 주문이 있는
            #    손님이 다시 주문 전 문의를 해도 [주문 전 문의] 목록에 보이도록(has_active_order_for_session 과 같은 기준).
            final_placeholders = ",".join("?" for _ in ORDER_FINAL_STATUSES)
            order_filter = (
                f"AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.session_id = s.session_id "
                f"AND o.status NOT IN ({final_placeholders}))"
                if "session_id" in order_columns
                else ""
            )
            rows = conn.execute(
                f"""
                SELECT s.*,
                    (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.session_id) AS message_count,
                    (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.session_id AND m.role = 'user') AS user_message_count,
                    (SELECT m.text FROM chat_messages m WHERE m.session_id = s.session_id AND m.role = 'user' ORDER BY m.id DESC LIMIT 1) AS last_user_message,
                    (SELECT m.created_at FROM chat_messages m WHERE m.session_id = s.session_id AND m.role = 'user' ORDER BY m.id DESC LIMIT 1) AS last_user_message_at,
                    (SELECT MAX(m.id) FROM chat_messages m WHERE m.session_id = s.session_id) AS last_message_id,
                    (SELECT MAX(m.id) FROM chat_messages m WHERE m.session_id = s.session_id AND m.role = 'user') AS last_user_message_id
                FROM chat_sessions s
                WHERE s.closed = 0
                  AND s.needs_staff = 1
                  AND s.pre_order_closed = 0
                  {order_filter}
                  AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id = s.session_id AND m.role = 'user')
                ORDER BY s.last_message_at DESC, s.rowid DESC
                """,
                tuple(ORDER_FINAL_STATUSES) if order_filter else (),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                session = self._row_to_session(row)
                if session["session_id"] in exclude:
                    continue
                session["order_id"] = ""
                session["message_count"] = int(row["message_count"] or 0)
                session["user_message_count"] = int(row["user_message_count"] or 0)
                session["unread_count"] = int(session.get("unread_by_staff") or 0)
                session["ai_paused"] = bool(session.get("staff_takeover"))
                session["last_user_message"] = self._preview(str(row["last_user_message"] or ""))
                session["last_user_message_at"] = str(row["last_user_message_at"] or "")
                # 🔔 /admin 주문 전 문의 알림 판단용 — 손님 메시지 id 가 커졌는지로 새 손님 메시지를 구분한다
                #    (직원 답장에는 role='staff' 메시지만 추가되고 last_user_message_id 는 그대로라 오탐 없음)
                session["last_message_id"] = int(row["last_message_id"] or 0)
                session["last_user_message_id"] = int(row["last_user_message_id"] or 0)
                out.append(session)
                if len(out) >= limit:
                    break
            return out

    def auto_close_idle_sessions(
        self, idle_minutes: float = AUTO_CLOSE_IDLE_MINUTES, *, now: Any = None
    ) -> list[str]:
        """⏱️ 미주문 문의 자동 종료 — 마지막 대화 후 idle_minutes(기본 30분) 동안
        손님 메시지·직원 답장도 없고 진행 중인 주문도 없는 세션을 closed=1 로 바꾼다.

        - 마지막 대화 시각: last_message_at (없으면 updated_at · created_at)
        - 같은 SQLite DB 의 orders 테이블에 해당 session_id 로 연결된
          진행 중 주문(status NOT IN ('completed', 'cancelled')) 이 있으면 건드리지 않는다.
        - 자동 종료된 세션에 손님이 다시 메시지를 보내면 append_message(role='user') 가 closed=0 으로 다시 연다.
        반환: 이번 호출로 자동 종료된 session_id 목록.
        """
        try:
            minutes = float(idle_minutes)
        except (TypeError, ValueError):
            minutes = float(AUTO_CLOSE_IDLE_MINUTES)
        if minutes <= 0:
            return []
        now_dt = self._parse_at(now_vn(now))
        assert now_dt is not None
        now_text = now_vn(now_dt)
        cutoff_seconds = minutes * 60.0
        final_placeholders = ",".join("?" for _ in ORDER_FINAL_STATUSES)
        closed_ids: list[str] = []
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT * FROM chat_sessions WHERE closed = 0 ORDER BY updated_at ASC, rowid ASC"
            ).fetchall()
            if not rows:
                return []
            order_columns = {str(r["name"]) for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
            can_check_orders = "session_id" in order_columns and "status" in order_columns
            with conn:
                for row in rows:
                    session_id = str(row["session_id"])
                    last_dt = self._parse_at(row["last_message_at"] or row["updated_at"] or row["created_at"])
                    if last_dt is None:
                        continue
                    if (now_dt - last_dt).total_seconds() < cutoff_seconds:
                        continue
                    if can_check_orders:
                        active = conn.execute(
                            f"SELECT 1 FROM orders WHERE session_id = ? AND status NOT IN ({final_placeholders}) LIMIT 1",
                            (session_id, *ORDER_FINAL_STATUSES),
                        ).fetchone()
                        if active is not None:
                            continue
                    conn.execute(
                        "UPDATE chat_sessions SET closed = 1, closed_at = ?, needs_staff = 0, "
                        "unread_by_staff = 0, staff_takeover = 0 WHERE session_id = ?",
                        (now_text, session_id),
                    )
                    closed_ids.append(session_id)
        return closed_ids

    def session_summaries(self, session_ids: Any) -> dict[str, dict[str, Any]]:
        """주문 카드용 요약 — session_id 목록에 대해 세션이 있는 것만 상태 값을 돌려준다.

        반환: {session_id: {"unread_by_staff": int, "needs_staff": bool, "staff_takeover": bool}}
        """
        ids: list[str] = []
        for raw in session_ids or []:
            try:
                sid = normalize_session_id(raw)
            except ChatSessionError:
                continue
            if sid and sid not in ids:
                ids.append(sid)
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                f"SELECT session_id, unread_by_staff, needs_staff, staff_takeover "
                f"FROM chat_sessions WHERE session_id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
        return {
            str(row["session_id"]): {
                "unread_by_staff": int(row["unread_by_staff"] or 0),
                "needs_staff": bool(row["needs_staff"]),
                "staff_takeover": bool(row["staff_takeover"]),
            }
            for row in rows
        }

    def counts(self, *, now: Any = None) -> dict[str, int]:
        """관리자 배지용 카운트 — 전체 세션·직원 연결 요청·안 읽은 메시지·직접 상담 중.

        조회 전에 30분 무응답 미주문 문의를 자동 종료해 배지에서 빠지게 한다.
        """
        with self._lock:
            self.auto_close_idle_sessions(now=now)
            conn = self._db()
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN needs_staff = 1 THEN 1 ELSE 0 END), 0) AS needs_staff,
                    COALESCE(SUM(CASE WHEN staff_takeover = 1 THEN 1 ELSE 0 END), 0) AS staff_takeover,
                    COALESCE(SUM(unread_by_staff), 0) AS unread,
                    COALESCE(SUM(CASE WHEN (needs_staff = 1 OR unread_by_staff > 0) THEN 1 ELSE 0 END), 0) AS attention,
                    COALESCE(SUM(CASE WHEN closed = 1 THEN 1 ELSE 0 END), 0) AS closed
                FROM chat_sessions
                """
            ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "needs_staff": int(row["needs_staff"] or 0),
            "staff_takeover": int(row["staff_takeover"] or 0),
            "unread": int(row["unread"] or 0),
            "attention": int(row["attention"] or 0),
            "closed": int(row["closed"] or 0),
        }

    # -- 메시지 -------------------------------------------------------------

    def _insert_message(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        role: str,
        text: str,
        at: str,
        *,
        staff_takeover: int,
        needs_staff: int,
        products_json: str = "",
        show_delivery_fee_button: int = 0,
        show_severe_symptom_button: int = 0,
        show_child_info_button: int = 0,
        action_buttons_json: str = "",
        suggestion_json: str = "",
    ) -> dict[str, Any]:
        cur = conn.execute(
            """
            INSERT INTO chat_messages (
                session_id, role, text, created_at, staff_takeover, needs_staff,
                products_json, show_delivery_fee_button, show_severe_symptom_button, show_child_info_button,
                action_buttons_json, suggestion_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id, role, text, at, staff_takeover, needs_staff,
                products_json, show_delivery_fee_button, show_severe_symptom_button, show_child_info_button,
                action_buttons_json, suggestion_json,
            ),
        )
        row = conn.execute("SELECT * FROM chat_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._row_to_message(row)

    def append_message(
        self,
        session_id: str,
        role: str,
        text: Any,
        *,
        mark_needs_staff: bool = False,
        increment_unread: bool | None = None,
        now: Any = None,
        products: Any = None,
        show_delivery_fee_button: bool = False,
        show_severe_symptom_button: bool = False,
        show_child_info_button: bool = False,
        action_buttons: Any = None,
        suggestion: Any = None,
    ) -> dict[str, Any]:
        """메시지 1개를 저장하고 세션의 마지막 메시지·읽지 않은 수·needs_staff 를 갱신한다.

        - role: "user" / "assistant" / "staff"
        - mark_needs_staff=True 면 이 메시지와 세션에 needs_staff 를 표시한다.
        - increment_unread: 기본값은 role == "user" 일 때만 True.
        - products / show_*_button / action_buttons: assistant 메시지에만 저장한다. /chat 을 나갔다가 다시 들어왔을 때
          말풍선 아래 상품 카드([담기]·[담기 · 옵션 선택])와 버튼([약국직원연결] 등)을 그대로 복원하기 위한 값이다.
        """
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        if role not in ROLES:
            raise ChatSessionError("메시지 role이 올바르지 않습니다.", code="invalid_role")
        field = {"user": "메시지", "assistant": "AI 답변", "staff": "답장"}[role]
        max_len = {
            "user": MAX_USER_MESSAGE_LEN,
            "assistant": MAX_ASSISTANT_MESSAGE_LEN,
            "staff": MAX_STAFF_MESSAGE_LEN,
        }[role]
        clean = _clean_text(text, field=field, max_len=max_len)
        at = now_vn(now)
        if increment_unread is None:
            increment_unread = role == "user"
        is_assistant = role == "assistant"
        products_json = self._serialize_products(products) if is_assistant else ""
        fee_flag = 1 if (is_assistant and show_delivery_fee_button) else 0
        severe_flag = 1 if (is_assistant and show_severe_symptom_button) else 0
        child_flag = 1 if (is_assistant and show_child_info_button) else 0
        action_buttons_json = self._serialize_action_buttons(action_buttons) if is_assistant else ""
        suggestion_json = self._serialize_suggestion(suggestion) if is_assistant else ""
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO chat_sessions (session_id, created_at, updated_at) VALUES (?, ?, ?)",
                    (session_id, at, at),
                )
                srow = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
                assert srow is not None
                # 모바일 더블탭 중복 저장 방지 — 3초 이내 같은 (session_id, role, text) 이면
                # 새로 저장하지 않고 기존 메시지를 그대로 돌려준다(세션 카운터도 건드리지 않는다).
                # 단, 직원 연결 요청(mark_needs_staff=True)이 닫힘·대기 아님 상태(needs_staff=0)에서 새로 오면
                # 같은 문구의 이전 클릭(3초 내)이라도 재연결 요청이므로 중복으로 버리지 않는다.
                dup = self._find_recent_duplicate(conn, session_id, role, clean, at)
                if dup is not None and not (mark_needs_staff and not bool(srow["needs_staff"])):
                    return dup
                takeover_flag = 1 if srow["staff_takeover"] else 0
                needs_staff_flag = 1 if mark_needs_staff else 0
                message = self._insert_message(
                    conn, session_id, role, clean, at,
                    staff_takeover=takeover_flag,
                    needs_staff=needs_staff_flag,
                    products_json=products_json,
                    show_delivery_fee_button=fee_flag,
                    show_severe_symptom_button=severe_flag,
                    show_child_info_button=child_flag,
                    action_buttons_json=action_buttons_json,
                    suggestion_json=suggestion_json,
                )
                unread = int(srow["unread_by_staff"] or 0) + (1 if increment_unread else 0)
                sql = (
                    "UPDATE chat_sessions SET updated_at = ?, last_message = ?, last_message_role = ?, "
                    "last_message_at = ?, unread_by_staff = ?"
                )
                params: list[Any] = [at, self._preview(clean), role, at, unread]
                if role == "user":
                    # 손님의 새 메시지가 오면 종료된 문의도 다시 활성으로 되살린다.
                    sql += ", closed = 0, closed_at = ''"
                if mark_needs_staff:
                    # ✅ 직원 연결을 다시 요청하면(약국직원연결 · 오타 '아니요' · 자유 문의) 닫혔던 주문 전 문의를 다시 연다
                    sql += (
                        ", needs_staff = 1, needs_staff_at = ?, pre_order_closed = 0, pre_order_closed_at = '', "
                        "pre_order_closed_reason = ''"
                    )
                    params.append(at)
                sql += " WHERE session_id = ?"
                params.append(session_id)
                conn.execute(sql, tuple(params))
        return message

    @staticmethod
    def _find_recent_duplicate(
        conn: sqlite3.Connection,
        session_id: str,
        role: str,
        text: str,
        at: str,
    ) -> dict[str, Any] | None:
        """같은 세션·역할·내용의 마지막 메시지가 DEDUP_WINDOW_SECONDS 이내면 그 메시지를 돌려준다."""
        row = conn.execute(
            "SELECT * FROM chat_messages WHERE session_id = ? AND role = ? AND text = ? "
            "ORDER BY id DESC LIMIT 1",
            (session_id, role, text),
        ).fetchone()
        if row is None:
            return None
        try:
            at_dt = datetime.fromisoformat(at)
            prev_dt = datetime.fromisoformat(str(row["created_at"]))
            if at_dt.tzinfo is not None and prev_dt.tzinfo is None:
                prev_dt = prev_dt.replace(tzinfo=at_dt.tzinfo)
            elif at_dt.tzinfo is None and prev_dt.tzinfo is not None:
                at_dt = at_dt.replace(tzinfo=prev_dt.tzinfo)
            delta = (at_dt - prev_dt).total_seconds()
        except (TypeError, ValueError):
            return None
        if -DEDUP_WINDOW_SECONDS <= delta <= DEDUP_WINDOW_SECONDS:
            return ChatSessionStore._row_to_message(row)
        return None

    def record_messages(
        self,
        session_id: str,
        entries: list[dict[str, Any]],
        *,
        now: Any = None,
    ) -> dict[str, Any]:
        """여러 메시지를 한 번에 저장한다. (손님이 로컬에서 표시한 안내 · 직원 연결 요청 등)

        entries: [{"role": "user"|"assistant"|"staff", "text": "...", "needs_staff": bool(선택),
                   "products": list(선택, assistant), "show_delivery_fee_button": bool(선택, assistant), ...}]
        """
        if not isinstance(entries, list) or not entries:
            raise ChatSessionError("저장할 메시지가 없습니다.", code="empty_messages")
        if len(entries) > 10:
            raise ChatSessionError("한 번에 최대 10개 메시지까지 저장할 수 있습니다.", code="too_many_messages")
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        saved: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ChatSessionError("메시지 형식이 올바르지 않습니다.")
            role = entry.get("role")
            saved.append(
                self.append_message(
                    session_id,
                    str(role or ""),
                    entry.get("text"),
                    mark_needs_staff=bool(entry.get("needs_staff")),
                    now=now,
                    products=entry.get("products"),
                    show_delivery_fee_button=bool(entry.get("show_delivery_fee_button")),
                    show_severe_symptom_button=bool(entry.get("show_severe_symptom_button")),
                    show_child_info_button=bool(entry.get("show_child_info_button")),
                    action_buttons=entry.get("action_buttons"),
                    suggestion=entry.get("suggestion"),
                )
            )
        return {"messages": saved, "session": self.get_session(session_id)}

    def messages(self, session_id: str, after_id: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        session_id = normalize_session_id(session_id)
        if not session_id:
            return []
        try:
            after_id = max(0, int(after_id or 0))
        except (TypeError, ValueError):
            after_id = 0
        try:
            limit = max(1, min(int(limit or 500), 1000))
        except (TypeError, ValueError):
            limit = 500
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT * FROM chat_messages WHERE session_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
                (session_id, after_id, limit),
            ).fetchall()
            return [self._row_to_message(row) for row in rows]

    def last_message(self, session_id: str) -> dict[str, Any] | None:
        """세션의 가장 최근 메시지 1개를 돌려준다 (없으면 None).

        오타 유사 약명 제안('혹시 ... 말씀하시나요?') 직후의 '네'·'아니요' 후속 응답을
        판단할 때 쓴다 — 직전 assistant 메시지의 suggestion 메타를 확인한다.
        """
        session_id = normalize_session_id(session_id)
        if not session_id:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            return self._row_to_message(row) if row is not None else None

    # -- 상태 변경 ----------------------------------------------------------

    def _require_session(self, conn: sqlite3.Connection, session_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        if row is None:
            raise ChatSessionError("손님 채팅 세션을 찾을 수 없습니다.", code="not_found", status_code=404)
        return row

    def set_needs_staff(self, session_id: str, flag: bool = True, *, now: Any = None) -> dict[str, Any]:
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                self._require_session(conn, session_id)
                if flag:
                    conn.execute(
                        "UPDATE chat_sessions SET needs_staff = 1, needs_staff_at = ?, "
                        "pre_order_closed = 0, pre_order_closed_at = '', pre_order_closed_reason = '', "
                        "updated_at = ? WHERE session_id = ?",
                        (at, at, session_id),
                    )
                else:
                    conn.execute(
                        "UPDATE chat_sessions SET needs_staff = 0, updated_at = ? WHERE session_id = ?",
                        (at, session_id),
                    )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(row)

    def mark_read(self, session_id: str, *, clear_needs_staff: bool = False, now: Any = None) -> dict[str, Any]:
        """관리자가 세션을 확인함 — unread_by_staff 를 0으로. clear_needs_staff=True 면 needs_staff 도 해제."""
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        with self._lock:
            conn = self._db()
            with conn:
                self._require_session(conn, session_id)
                # 읽음 처리는 활동(updated_at)을 바꾸지 않는다 — 목록 순서가 튀지 않게.
                if clear_needs_staff:
                    conn.execute(
                        "UPDATE chat_sessions SET unread_by_staff = 0, needs_staff = 0 WHERE session_id = ?",
                        (session_id,),
                    )
                else:
                    conn.execute(
                        "UPDATE chat_sessions SET unread_by_staff = 0 WHERE session_id = ?",
                        (session_id,),
                    )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(row)

    def close_pre_order_inquiry(self, session_id: str, *, now: Any = None) -> dict[str, Any]:
        """🔒 주문 전 문의 닫기(사장님 [닫기] 버튼) — needs_staff=0 · unread_by_staff=0 · pre_order_closed=1.

        - 세션을 삭제하거나 closed=1 로 닫지 않는다 → 대화 기록·직원 답변 모드(staff_takeover) 그대로 보존.
        - updated_at 도 바꾸지 않는다(목록 순서가 튀지 않게).
        - 손님이 이 세션에서 새 메시지를 보내는 것은 서버가 막고, [약국직원연결]로 다시 요청하면
          append_message(mark_needs_staff=True) 가 pre_order_closed=0 으로 다시 연다.
        - 주문이 접수돼 자동으로 닫을 때도 같은 함수(auto_close_pre_order_inquiry)를 쓴다.
        """
        return self._mark_pre_order_closed(session_id, now=now, require_exists=True, reason="admin")

    def auto_close_pre_order_inquiry(self, session_id: str, *, now: Any = None) -> dict[str, Any] | None:
        """🛒 주문 접수로 주문 전 문의 자동 닫기 — 세션이 있으면 needs_staff=0 · unread=0 · pre_order_closed=1.

        세션이 아직 없으면(채팅 없이 바로 주문) None. 기록이 있는 세션은 지우지 않고 플래그만 세운다.
        닫힘 사유(pre_order_closed_reason)는 'order' — 주문 채팅·주문 종료 후 새 세션 흐름을 방해하지 않는다.
        """
        return self._mark_pre_order_closed(session_id, now=now, require_exists=False, reason="order")

    def _mark_pre_order_closed(
        self, session_id: str, *, now: Any = None, require_exists: bool = True, reason: str = "admin"
    ) -> dict[str, Any] | None:
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                if require_exists:
                    raise ChatSessionError(
                        "손님 채팅 세션을 찾을 수 없습니다.", code="not_found", status_code=404
                    )
                return None
            with conn:
                conn.execute(
                    "UPDATE chat_sessions SET needs_staff = 0, unread_by_staff = 0, "
                    "pre_order_closed = 1, pre_order_closed_at = ?, pre_order_closed_reason = ? WHERE session_id = ?",
                    (at, str(reason or "admin"), session_id),
                )
            updated = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(updated)

    def close_session(self, session_id: str, *, now: Any = None) -> dict[str, Any]:
        """문의 종료 — closed=1, needs_staff=0, unread_by_staff=0, staff_takeover=0 으로 정리한다.

        손님(/chat)이 새 메시지를 보내면 append_message 가 closed=0 으로 자동 재오픈한다.
        """
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                self._require_session(conn, session_id)
                conn.execute(
                    "UPDATE chat_sessions SET closed = 1, closed_at = ?, needs_staff = 0, unread_by_staff = 0, "
                    "staff_takeover = 0 WHERE session_id = ?",
                    (at, session_id),
                )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(row)

    def leave_session(self, session_id: str, *, now: Any = None) -> dict[str, Any]:
        """👋 손님 [나가기] — 세션을 종료(closed=1)하고 '주문 종료' 안내 메시지를 세션에 남긴다.

        - /admin 활성 목록에서는 즉시 빠지고 [종료된 문의 보기]에서 확인된다.
        - 세션이 아직 없으면(메시지 없이 나가기만 한 경우) 새로 만들지 않고 안내만 돌려준다.
        - 나중에 손님이 다시 메시지를 보내면 append_message(role='user') 가 closed=0 으로 다시 연다.
        """
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                return {"session": None, "messages": [], "message": LEAVE_MESSAGE}
            with conn:
                message = self._insert_message(
                    conn, session_id, "assistant", LEAVE_MESSAGE, at, staff_takeover=0, needs_staff=0,
                )
                conn.execute(
                    "UPDATE chat_sessions SET closed = 1, closed_at = ?, needs_staff = 0, unread_by_staff = 0, "
                    "staff_takeover = 0, updated_at = ?, last_message = ?, last_message_role = 'assistant', "
                    "last_message_at = ? WHERE session_id = ?",
                    (at, at, self._preview(LEAVE_MESSAGE), at, session_id),
                )
            updated = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return {"session": self._row_to_session(updated), "messages": [message], "message": LEAVE_MESSAGE}

    def set_customer_blocked(
        self, session_id: str, flag: bool = True, *, reason: str = "", now: Any = None
    ) -> dict[str, Any]:
        """🚫 손님 주문 차단(세션 단위) 켜기/끄기 — [다음에 주문할게요](개인사정으로 인한 주문취소) · 관리자 차단 해제 시."""
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                self._require_session(conn, session_id)
                if flag:
                    conn.execute(
                        "UPDATE chat_sessions SET customer_blocked = 1, customer_blocked_at = ?, "
                        "customer_blocked_reason = ? WHERE session_id = ?",
                        (at, str(reason or "")[:300], session_id),
                    )
                else:
                    conn.execute(
                        "UPDATE chat_sessions SET customer_blocked = 0, customer_blocked_at = '', "
                        "customer_blocked_reason = '' WHERE session_id = ?",
                        (session_id,),
                    )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(row)

    def clear_customer_blocked_for_sessions(self, session_ids: Any) -> int:
        """관리자 차단 해제 — 해당 전화번호로 연결된 세션들의 customer_blocked 플래그를 모두 푼다."""
        ids: list[str] = []
        for raw in session_ids or []:
            try:
                sid = normalize_session_id(raw)
            except ChatSessionError:
                continue
            if sid and sid not in ids:
                ids.append(sid)
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            conn = self._db()
            with conn:
                cur = conn.execute(
                    "UPDATE chat_sessions SET customer_blocked = 0, customer_blocked_at = '', "
                    f"customer_blocked_reason = '' WHERE session_id IN ({placeholders}) AND customer_blocked = 1",
                    tuple(ids),
                )
                return int(cur.rowcount or 0)

    def accept_auto_cancel_reorder(
        self,
        session_id: str,
        order_id: str,
        base_fee_vnd: int,
        multiplier: int = 2,
        *,
        now: Any = None,
    ) -> tuple[dict[str, Any], bool]:
        """🔄 10분 무응답 자동 취소 후 [재주문] 수락 — 세션에 재주문 배달료 배율을 저장한다.

        반환: (세션, 새로 수락했는지). 같은 주문으로 이미 수락한 상태면 changed=False (중복 안내 없음).
        """
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        clean_order_id = str(order_id or "").strip()[:40]
        try:
            base = max(0, int(base_fee_vnd or 0))
        except (TypeError, ValueError):
            base = 0
        try:
            mult = max(1, int(multiplier or 2))
        except (TypeError, ValueError):
            mult = 2
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO chat_sessions (session_id, created_at, updated_at) VALUES (?, ?, ?)",
                        (session_id, at, at),
                    )
                    row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
                already = (
                    str(row["reorder_from_order_id"] or "") == clean_order_id
                    and int(row["reorder_fee_multiplier"] or 0) == mult
                    and int(row["reorder_base_fee_vnd"] or 0) == base
                )
                if not already:
                    conn.execute(
                        "UPDATE chat_sessions SET reorder_from_order_id = ?, reorder_base_fee_vnd = ?, "
                        "reorder_fee_multiplier = ?, reorder_accepted_at = ? WHERE session_id = ?",
                        (clean_order_id, base, mult, at, session_id),
                    )
            updated = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(updated), (not already)

    def clear_auto_cancel_reorder(self, session_id: str) -> dict[str, Any] | None:
        """새 주문이 접수되면 세션의 재주문 배달료 배율을 소비(초기화)한다."""
        try:
            session_id = normalize_session_id(session_id)
        except ChatSessionError:
            return None
        if not session_id:
            return None
        with self._lock:
            conn = self._db()
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                return None
            with conn:
                conn.execute(
                    "UPDATE chat_sessions SET reorder_from_order_id = '', reorder_base_fee_vnd = 0, "
                    "reorder_fee_multiplier = 0, reorder_accepted_at = '' WHERE session_id = ?",
                    (session_id,),
                )
            updated = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(updated)

    def set_staff_takeover(self, session_id: str, flag: bool, *, now: Any = None) -> dict[str, Any]:
        """직원 직접 답변 모드(AI 일시정지) 켜기/끄기. 켜면 직원 연결 요청도 읽음 처리한다."""
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                self._require_session(conn, session_id)
                if flag:
                    conn.execute(
                        "UPDATE chat_sessions SET staff_takeover = 1, staff_takeover_at = ?, needs_staff = 0, updated_at = ? "
                        "WHERE session_id = ?",
                        (at, at, session_id),
                    )
                else:
                    conn.execute(
                        "UPDATE chat_sessions SET staff_takeover = 0, updated_at = ? WHERE session_id = ?",
                        (at, session_id),
                    )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._row_to_session(row)

    def staff_reply(
        self, session_id: str, text: Any, *, now: Any = None, keep_needs_staff: bool = False
    ) -> dict[str, Any]:
        """사장님이 /admin 에서 답장을 보낸다 — staff 메시지 저장 + staff_takeover=True + needs_staff·unread 해제.

        keep_needs_staff=True(💬 주문 전 문의 미러 답장)면 needs_staff=1 을 그대로 둔다 —
        답장해도 [주문 전 문의] 목록에서 사라지지 않고, 사장님이 [닫기]를 눌러야만 닫힌다.
        """
        session_id = normalize_session_id(session_id)
        if not session_id:
            raise ChatSessionError("session_id가 필요합니다.", code="invalid_session_id")
        clean = _clean_text(text, field="답장", max_len=MAX_STAFF_MESSAGE_LEN)
        at = now_vn(now)
        with self._lock:
            conn = self._db()
            with conn:
                self._require_session(conn, session_id)
                if keep_needs_staff:
                    conn.execute(
                        "UPDATE chat_sessions SET staff_takeover = 1, staff_takeover_at = ?, "
                        "unread_by_staff = 0, updated_at = ? WHERE session_id = ?",
                        (at, at, session_id),
                    )
                else:
                    conn.execute(
                        "UPDATE chat_sessions SET staff_takeover = 1, staff_takeover_at = ?, needs_staff = 0, "
                        "unread_by_staff = 0, updated_at = ? WHERE session_id = ?",
                        (at, at, session_id),
                    )
                message = self._insert_message(
                    conn, session_id, "staff", clean, at, staff_takeover=1, needs_staff=0,
                )
                conn.execute(
                    "UPDATE chat_sessions SET last_message = ?, last_message_role = 'staff', last_message_at = ? "
                    "WHERE session_id = ?",
                    (self._preview(clean), at, session_id),
                )
            row = conn.execute("SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return {"message": message, "session": self._row_to_session(row)}
