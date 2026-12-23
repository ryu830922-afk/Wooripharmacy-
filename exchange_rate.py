# -*- coding: utf-8 -*-
"""네이버 환율(VND → KRW, 하나은행 고시 매매기준율) 실시간 조회 · 캐시 · 원화 환산.

우리약국 `/chat` 장바구니의 **한국계좌 입금(원화 계산)** 버튼이 쓴다.

- 네이버 증권 시장지표 '베트남 VND(FX_VNDKRW)' 페이지가 실제로 호출하는 공개 JSON API:
    https://stock.naver.com/api/stockSecurity/exchange-rates/v2/market-index/FX_VNDKRW/latest
  → `saleBaseRate`(매매기준율), `currencyBasis`("100" = 100동 기준), `providerKoreanName`("하나은행"),
    `announcedAt`(고시 시각) 등을 돌려준다. (2026-12-23 확인: 100동 = 5.15원)
- 위 호출이 실패하면 모바일 증권 API(일별 시세 목록의 오늘 `closePrice`)를 한 번 더 시도한다.
- 성공 결과는 10분간 캐시한다. 조회가 실패해도 마지막 성공 캐시가 있으면 `stale: true`로 돌려주고,
  캐시조차 없으면 가짜 고정 환율을 지어내지 않고 ExchangeRateError(503)로 실패를 알린다.
- 원화 금액은 100원 단위로 반올림한다(50원 이상 올림): 4,549 → 4,500 / 4,550 → 4,600.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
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
HTTP_TIMEOUT = 5.0
ROUNDING_UNIT_KRW = 100
SOFTWARE_PROVIDER = "하나은행"
UNAVAILABLE_MESSAGE = "지금 네이버 환율을 불러오지 못했어요. 잠시 후 다시 눌러 주세요."

VN_TZ = timezone(timedelta(hours=7))

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}


class ExchangeRateError(Exception):
    """네이버 환율을 불러오지 못했고, 쓸 수 있는 마지막 캐시도 없을 때."""


def reset_cache() -> None:
    """캐시 비우기 (테스트·점검용)."""
    with _LOCK:
        _CACHE.clear()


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


def _fetch_rate() -> dict[str, Any]:
    """네이버에서 VND→KRW 환율을 가져온다. 최신 API → 모바일 일별 API 순서로 시도."""
    errors: list[str] = []
    for name, url, parser in (
        ("latest", NAVER_LATEST_URL, parse_naver_latest),
        ("front-api", NAVER_FRONT_API_URL, parse_naver_front_api),
    ):
        try:
            text = _fetch_text(url)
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


def get_rate(force_refresh: bool = False) -> dict[str, Any]:
    """네이버 VND→KRW 환율을 돌려준다 (10분 캐시).

    - 캐시가 살아 있으면 네트워크를 부르지 않고 `cached: true, stale: false`로 돌려준다.
    - 조회 실패 + 캐시 있음 → 마지막 성공 캐시를 `cached: true, stale: true`로 돌려준다.
    - 조회 실패 + 캐시 없음 → ExchangeRateError(가짜 환율 없음).
    """
    with _LOCK:
        cached = _CACHE.get("data")
        now = _now_ts()
        if cached and not force_refresh and (now - float(cached.get("_fetched_ts", 0.0))) < CACHE_TTL_SECONDS:
            return _public(cached, cached_flag=True, stale=False)
        try:
            fresh = _fetch_rate()
        except Exception as exc:  # noqa: BLE001 - ExchangeRateError/네트워크/파싱 모두 포함
            if cached:
                log.warning("Naver exchange rate fetch failed — using stale cache: %s", exc)
                return _public(cached, cached_flag=True, stale=True)
            log.warning("Naver exchange rate unavailable and no cache: %s", exc)
            raise ExchangeRateError(UNAVAILABLE_MESSAGE) from exc
        fresh["_fetched_ts"] = _now_ts()
        _CACHE["data"] = fresh
        return _public(fresh, cached_flag=False, stale=False)
