# -*- coding: utf-8 -*-
"""네이버 환율(VND → KRW, 하나은행 고시 매매기준율) 실시간 조회 · 캐시 · 원화 환산.

우리약국 `/chat` 장바구니의 **한국계좌 입금(원화 계산)** 버튼이 쓴다.

- 네이버 증권 시장지표 '베트남 VND(FX_VNDKRW)' 페이지가 실제로 호출하는 공개 JSON API:
    https://stock.naver.com/api/stockSecurity/exchange-rates/v2/market-index/FX_VNDKRW/latest
  → `saleBaseRate`(매매기준율), `currencyBasis`("100" = 100동 기준), `providerKoreanName`("하나은행"),
    `announcedAt`(고시 시각) 등을 돌려준다. (2026-12-23 확인: 100동 = 5.15원)
- 위 호출이 실패하면 모바일 증권 API(일별 시세 목록의 오늘 `closePrice`)를 한 번 더 시도한다.
- 성공 결과는 메모리 캐시(10분) + SQLite(주문 DB와 같은 파일의 `exchange_rate_cache` 테이블)에 저장한다.
  → Render 재배포/재시작 뒤에도 마지막 성공 환율이 남아 있어 첫 클릭부터 바로 응답한다.
- stale-while-revalidate:
  · 캐시가 10분 안이면 네트워크 없이 즉시 반환 (`cached: true, stale: false`)
  · 캐시가 10분을 넘겼으면 마지막 성공 환율을 **즉시** 돌려주고, 백그라운드 데몬 스레드 1개로
    네이버에서 새 환율을 다시 받아 캐시·DB를 갱신한다. 갱신이 실패하면 다음 요청부터 `stale: true`로
    돌려주며, 30초 뒤부터 다시 백그라운드 갱신을 재시도한다.
  · 캐시가 아예 없으면(최초 기동)에만 동기 조회한다(전체 예산 4초). 실패하면 가짜 고정 환율을
    지어내지 않고 ExchangeRateError(503)로 실패를 알린다.
- `warm_cache_async()`: 서버 시작 시 캐시가 없거나 만료됐을 때 백그라운드에서 미리 데운다(비블로킹).
- 원화 금액은 100원 단위로 반올림한다(50원 이상 올림): 4,549 → 4,500 / 4,550 → 4,600.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

log = logging.getLogger("woori.exchange")

NAVER_LATEST_URL = (
    "https://stock.naver.com/api/stockSecurity/exchange-rates/v2/market-index/FX_VNDKRW/latest"
)
NAVER_FRONT_API_URL = (
    "https://m.stock.naver.com/front-api/marketIndex/prices"
    "?category=exchange&reutersCode=FX_VNDKRW"
)
NAVER_REFERER = "https://stock.naver.com/marketindex/exchange/FX_VNDKRW/price"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
CACHE_TTL_SECONDS = 600.0  # 10분
HTTP_TIMEOUT = 4.0         # 최초 동기 조회 전체 예산(초) — 클라이언트 7초 타임아웃 안에서 끝난다
REFRESH_RETRY_SECONDS = 30.0  # 백그라운드 갱신 실패 후 재시도 간격
ROUNDING_UNIT_KRW = 100
SOFTWARE_PROVIDER = "하나은행"
UNAVAILABLE_MESSAGE = "지금 네이버 환율을 불러오지 못했어요. 잠시 후 다시 눌러 주세요."

DB_CACHE_KEY = "naver_vnd_krw"

VN_TZ = timezone(timedelta(hours=7))

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}
_REFRESHING = False
_REFRESH_THREAD: threading.Thread | None = None


class ExchangeRateError(Exception):
    """네이버 환율을 불러오지 못했고, 쓸 수 있는 마지막 캐시도 없을 때."""


def _default_db_path() -> str:
    """주문 저장소(orders.py)와 같은 SQLite 파일을 쓴다 (ORDERS_DB_PATH, 기본값: 앱 폴더 orders.db)."""
    env = (os.getenv("ORDERS_DB_PATH") or "").strip()
    if env:
        return env
    return str(Path(__file__).resolve().parent / "orders.db")


def _open_db() -> sqlite3.Connection:
    return sqlite3.connect(_default_db_path(), check_same_thread=False, timeout=10)


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS exchange_rate_cache (
            cache_key TEXT PRIMARY KEY,
            rate_100vnd_krw REAL NOT NULL,
            fetched_at TEXT,
            announced_at TEXT,
            date TEXT,
            provider TEXT,
            fetched_ts REAL,
            updated_at TEXT
        )
        """
    )


def _save_cache_row(data: dict[str, Any]) -> None:
    """마지막 성공 환율을 SQLite에 저장한다. 저장 실패는 경고만 남기고 무시한다."""
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_db()
        _ensure_table(conn)
        conn.execute(
            """
            INSERT INTO exchange_rate_cache
                (cache_key, rate_100vnd_krw, fetched_at, announced_at, date, provider, fetched_ts, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                rate_100vnd_krw = excluded.rate_100vnd_krw,
                fetched_at = excluded.fetched_at,
                announced_at = excluded.announced_at,
                date = excluded.date,
                provider = excluded.provider,
                fetched_ts = excluded.fetched_ts,
                updated_at = excluded.updated_at
            """,
            (
                DB_CACHE_KEY,
                float(data.get("rate_100vnd_krw") or 0.0),
                str(data.get("fetched_at") or ""),
                str(data.get("announced_at") or ""),
                str(data.get("date") or ""),
                str(data.get("provider") or SOFTWARE_PROVIDER),
                float(data.get("_fetched_ts") or _now_ts()),
                _now_iso(),
            ),
        )
        conn.commit()
    except sqlite3.Error as exc:
        log.warning("환율 캐시 SQLite 저장 실패(무시): %s", exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _load_cache_row() -> dict[str, Any] | None:
    """SQLite에 저장된 마지막 성공 환율을 읽는다. 없거나 손상됐으면 None."""
    conn: sqlite3.Connection | None = None
    row = None
    try:
        conn = _open_db()
        _ensure_table(conn)
        row = conn.execute(
            "SELECT rate_100vnd_krw, fetched_at, announced_at, date, provider, fetched_ts "
            "FROM exchange_rate_cache WHERE cache_key = ?",
            (DB_CACHE_KEY,),
        ).fetchone()
    except sqlite3.Error as exc:
        log.warning("환율 캐시 SQLite 조회 실패(무시): %s", exc)
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    if not row:
        return None
    try:
        rate = float(row[0])
        fetched_ts = float(row[5] or 0.0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(rate) or rate <= 0:
        return None
    return {
        "rate_100vnd_krw": rate,
        "basis": 100,
        "fetched_at": str(row[1] or ""),
        "announced_at": str(row[2] or ""),
        "date": str(row[3] or ""),
        "provider": str(row[4] or SOFTWARE_PROVIDER),
        "_fetched_ts": fetched_ts,
    }


def _delete_cache_row() -> None:
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_db()
        _ensure_table(conn)
        conn.execute("DELETE FROM exchange_rate_cache WHERE cache_key = ?", (DB_CACHE_KEY,))
        conn.commit()
    except sqlite3.Error as exc:
        log.warning("환율 캐시 SQLite 삭제 실패(무시): %s", exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def reset_cache(*, clear_db: bool = False) -> None:
    """메모리 캐시를 비운다 (테스트·점검용).

    clear_db=True 이면 SQLite에 저장된 마지막 환율 행도 지운다 — 테스트 간 오염 방지용.
    clear_db=False 이면 메모리만 비우고, 다음 조회 때 SQLite에서 그대로 다시 읽어 온다.
    """
    if clear_db:
        wait_for_background_refresh(2.0)
    with _LOCK:
        _CACHE.clear()
    if clear_db:
        _delete_cache_row()


def _now_ts() -> float:
    return time.time()


def _now_iso() -> str:
    return datetime.now(VN_TZ).isoformat(timespec="seconds")


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite():
        return None
    return dec


def parse_vnd_amount(value: Any) -> int | None:
    """쿼리 파라미터 `vnd` 를 0 이상의 정수(동)로 해석한다. 비어 있으면 None, 잘못된 값이면 ValueError."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("_", "")
    if text == "":
        return None
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("vnd") from exc
    if not dec.is_finite() or dec < 0 or dec != dec.to_integral_value():
        raise ValueError("vnd")
    return int(dec)


def round_krw_100(raw_krw: Any) -> int:
    """원화 금액을 100원 단위로 반올림한다 (50원 이상이면 올림 — 예: 4,549→4,500 / 4,550→4,600)."""
    value = raw_krw if isinstance(raw_krw, Decimal) else Decimal(str(raw_krw))
    rounded = (value + Decimal("50")) // Decimal("100") * Decimal("100")
    return int(rounded)


def convert_vnd_to_krw(vnd: int, rate_100vnd_krw: float) -> tuple[float, int]:
    """VND 금액 → (정확한 원화 raw_krw, 100원 단위 반올림 rounded_krw)."""
    vnd_dec = Decimal(str(vnd))
    rate_dec = Decimal(str(rate_100vnd_krw))
    raw = vnd_dec * rate_dec / Decimal("100")
    return float(raw), round_krw_100(raw)


def parse_naver_latest(payload: Any) -> dict[str, Any]:
    """네이버 증권 최신 환율 API 응답(JSON dict)을 해석한다.

    기대 형식 예:
        {"currencyCode": "VND", "marketIndexCode": "FX_VNDKRW", "currencyBasis": "100",
         "providerKoreanName": "하나은행", "date": "2026-12-23", "round": "405",
         "saleBaseRate": "5.15", "announcedAt": "2026-12-23T17:17:34+09:00", ...}
    """
    if not isinstance(payload, dict):
        raise ValueError("invalid Naver payload")
    if "saleBaseRate" not in payload and isinstance(payload.get("result"), dict):
        payload = payload["result"]
    rate = _to_decimal(payload.get("saleBaseRate"))
    basis = _to_decimal(payload.get("currencyBasis") if payload.get("currencyBasis") is not None else "100")
    if rate is None or basis is None or rate <= 0 or basis <= 0:
        raise ValueError("saleBaseRate/currencyBasis missing")
    rate_100 = rate * Decimal("100") / basis
    return {
        "rate_100vnd_krw": float(rate_100),
        "provider": str(payload.get("providerKoreanName") or SOFTWARE_PROVIDER),
        "date": str(payload.get("date") or ""),
        "announced_at": str(payload.get("announcedAt") or ""),
        "basis": 100,
    }


def parse_naver_front_api(payload: Any) -> dict[str, Any]:
    """네이버 모바일 증권 일별 시세 API 응답을 해석한다 (폴백).

    기대 형식 예: {"isSuccess": true, "result": [{"localTradedAt": "2026-12-23", "closePrice": "5.15", ...}]}
    """
    rows = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty Naver front-api result")
    first = rows[0] if isinstance(rows[0], dict) else {}
    rate = _to_decimal(first.get("closePrice"))
    if rate is None or rate <= 0:
        raise ValueError("closePrice missing")
    return {
        "rate_100vnd_krw": float(rate),
        "provider": SOFTWARE_PROVIDER,
        "date": str(first.get("localTradedAt") or ""),
        "announced_at": "",
        "basis": 100,
    }


def _fetch_text(url: str, timeout: float = HTTP_TIMEOUT) -> str:
    """네이버 공개 JSON 엔드포인트에서 응답 본문을 읽는다 (테스트에서는 이 함수를 바꿔 끼운다)."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
            "Referer": NAVER_REFERER,
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 고정 https 주소
        raw = response.read()
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)


def _fetch_rate(total_budget: float = HTTP_TIMEOUT) -> dict[str, Any]:
    """네이버에서 VND→KRW 환율을 가져온다. 최신 API → 모바일 일별 API 순서로 시도.

    두 시도 전체의 시간 예산(total_budget)을 지켜 최초 동기 조회가 오래 걸리지 않게 한다.
    """
    errors: list[str] = []
    deadline = time.monotonic() + max(0.5, float(total_budget))
    for name, url, parser in (
        ("latest", NAVER_LATEST_URL, parse_naver_latest),
        ("front-api", NAVER_FRONT_API_URL, parse_naver_front_api),
    ):
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            errors.append(f"{name}: skipped (timeout budget)")
            continue
        try:
            text = _fetch_text(url, timeout=remaining)
            parsed = parser(json.loads(text))
            parsed["fetched_at"] = _now_iso()
            return parsed
        except Exception as exc:  # noqa: BLE001 - 다음 폴백/실패 처리를 위해
            errors.append(f"{name}: {exc}")
    raise ExchangeRateError("; ".join(errors))


def _public(data: dict[str, Any], *, cached_flag: bool, stale: bool) -> dict[str, Any]:
    rate_100 = float(data["rate_100vnd_krw"])
    return {
        "source": "naver",
        "rate_100vnd_krw": rate_100,
        "rate_per_vnd": rate_100 / 100.0,
        "fetched_at": str(data.get("fetched_at") or ""),
        "announced_at": str(data.get("announced_at") or ""),
        "date": str(data.get("date") or ""),
        "provider": str(data.get("provider") or SOFTWARE_PROVIDER),
        "cached": cached_flag,
        "stale": stale,
    }


def _ensure_loaded_locked() -> None:
    """메모리 캐시가 비어 있으면 SQLite에 저장된 마지막 성공 환율을 불러온다. (_LOCK 보유 중 호출)"""
    if _CACHE.get("data"):
        return
    row = _load_cache_row()
    if row:
        _CACHE["data"] = row
        _CACHE["refresh_failed"] = False
        _CACHE["last_attempt_ts"] = 0.0


def _fetch_and_store() -> dict[str, Any]:
    """네이버에서 새 환율을 받아 DB → 메모리 순으로 저장하고 돌려준다 (실패 시 예외)."""
    fresh = _fetch_rate()
    fresh["_fetched_ts"] = _now_ts()
    _save_cache_row(fresh)
    with _LOCK:
        _CACHE["data"] = fresh
        _CACHE["refresh_failed"] = False
        _CACHE["last_attempt_ts"] = fresh["_fetched_ts"]
    return fresh


def _refresh_worker() -> None:
    """백그라운드 환율 갱신 스레드 본체 — 실패해도 예외를 밖으로 던지지 않는다."""
    global _REFRESHING
    try:
        _fetch_and_store()
    except Exception as exc:  # noqa: BLE001 - ExchangeRateError/네트워크/파싱 모두 포함
        with _LOCK:
            if _CACHE.get("data"):
                _CACHE["refresh_failed"] = True
            _CACHE["last_attempt_ts"] = _now_ts()
        log.warning("Naver exchange rate background refresh failed: %s", exc)
    finally:
        with _LOCK:
            _REFRESHING = False


def _start_refresh_thread_if_idle() -> bool:
    """백그라운드 갱신 스레드가 없을 때만 데몬 스레드 1개를 시작한다."""
    global _REFRESHING, _REFRESH_THREAD
    with _LOCK:
        if _REFRESHING:
            return False
        _REFRESHING = True
        thread = threading.Thread(target=_refresh_worker, name="woori-exchange-refresh", daemon=True)
        _REFRESH_THREAD = thread
    thread.start()
    return True


def wait_for_background_refresh(timeout: float = 2.0) -> bool:
    """진행 중인 백그라운드 환율 갱신 스레드가 끝날 때까지 기다린다 (테스트·점검용)."""
    with _LOCK:
        thread = _REFRESH_THREAD
    if thread is not None and thread.is_alive():
        thread.join(timeout)
    return not (thread is not None and thread.is_alive())


def warm_cache_async() -> bool:
    """서버 시작 직후 환율 캐시를 백그라운드에서 미리 데운다 (비블로킹 · 실패해도 서버 시작에 영향 없음).

    - 메모리/SQLite 캐시가 10분 안이면 아무것도 하지 않고 True.
    - 없거나 만료됐으면 데몬 스레드로 네이버 조회를 시작하고 True.
    """
    try:
        with _LOCK:
            _ensure_loaded_locked()
            cached = _CACHE.get("data")
            now = _now_ts()
            if cached and (now - float(cached.get("_fetched_ts", 0.0))) < CACHE_TTL_SECONDS:
                return True
        return _start_refresh_thread_if_idle()
    except Exception as exc:  # noqa: BLE001 - 워밍 실패가 서버 시작을 막지 않는다
        log.warning("Exchange rate cache warm-up failed (ignored): %s", exc)
        return False


def get_rate(force_refresh: bool = False) -> dict[str, Any]:
    """네이버 VND→KRW 환율을 돌려준다 (10분 캐시 · stale-while-revalidate).

    - 캐시가 살아 있으면 네트워크를 부르지 않고 `cached: true, stale: false`로 돌려준다.
    - 캐시가 만료됐으면 마지막 성공 환율을 **즉시**(`cached: true`) 돌려주고, 백그라운드 스레드 1개로
      새 환율을 받아 갱신한다 (그 갱신이 실패한 뒤부터 `stale: true`).
    - 캐시가 아예 없거나 force_refresh=True 이면 동기 조회한다.
      · 조회 실패 + 캐시 있음 → 마지막 성공 캐시를 `cached: true, stale: true`로 돌려준다.
      · 조회 실패 + 캐시 없음 → ExchangeRateError(가짜 환율 없음).
    """
    with _LOCK:
        _ensure_loaded_locked()
        cached = _CACHE.get("data")
        now = _now_ts()
        if cached and not force_refresh:
            age = now - float(cached.get("_fetched_ts", 0.0))
            if age < CACHE_TTL_SECONDS:
                return _public(cached, cached_flag=True, stale=False)
            # stale-while-revalidate: 만료된 캐시라도 마지막 성공 환율을 바로 돌려준다.
            failed = bool(_CACHE.get("refresh_failed"))
            last_attempt = float(_CACHE.get("last_attempt_ts") or 0.0)
            stale_response = _public(cached, cached_flag=True, stale=failed)
            should_refresh = (not failed) or ((now - last_attempt) >= REFRESH_RETRY_SECONDS)
        else:
            stale_response = None
            should_refresh = False

    if stale_response is not None:
        if should_refresh:
            _start_refresh_thread_if_idle()
        return stale_response

    try:
        fresh = _fetch_and_store()
    except Exception as exc:  # noqa: BLE001 - ExchangeRateError/네트워크/파싱 모두 포함
        with _LOCK:
            cached = _CACHE.get("data")
            if cached:
                _CACHE["refresh_failed"] = True
                _CACHE["last_attempt_ts"] = _now_ts()
                log.warning("Naver exchange rate fetch failed — using stale cache: %s", exc)
                return _public(cached, cached_flag=True, stale=True)
        log.warning("Naver exchange rate unavailable and no cache: %s", exc)
        raise ExchangeRateError(UNAVAILABLE_MESSAGE) from exc
    return _public(fresh, cached_flag=False, stale=False)
