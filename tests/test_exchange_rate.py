# -*- coding: utf-8 -*-
"""/api/exchange-rate/vnd-krw — 네이버 환율 VND→KRW 원화 계산(50원 단위 반올림) · 캐시 · 실패 처리."""

from __future__ import annotations

import json

import pytest

import exchange_rate
import server


NAVER_LATEST_SAMPLE = {
    "currencyCode": "VND",
    "marketIndexCode": "FX_VNDKRW",
    "nationName": "베트남",
    "nationCode": "VNM",
    "currencyKoreanName": "동",
    "currencyEnglishName": None,
    "currencyBasis": "100",
    "providerKoreanName": "하나은행",
    "date": "2026-12-23",
    "round": "405",
    "saleBaseRate": "5.15",
    "changePrice": "0.01",
    "changeRate": "0.19",
    "cashBuyingValue": "5.75",
    "cashSellingValue": "4.55",
    "sendMoneyValue": "5.20",
    "receiveMoneyValue": "5.10",
    "announcedAt": "2026-12-23T17:17:34+09:00",
    "openingPrice": "5.12",
    "highPriceOfDay": "5.15",
    "lowPriceOfDay": "5.11",
    "marketIndexCodes": ["FX_VNDKRW", "FX_VNDKRW_SHB"],
    "changeValue": "0.01",
}

NAVER_FRONT_SAMPLE = {
    "isSuccess": True,
    "detailCode": "",
    "message": "",
    "result": [
        {
            "localTradedAt": "2026-12-23",
            "closePrice": "5.15",
            "fluctuations": "0.01",
            "fluctuationsRatio": "0.19",
            "cashBuyValue": "5.75",
            "cashSellValue": "4.55",
            "sendValue": "5.2",
            "receiveValue": "5.1",
        }
    ],
}

UNAVAILABLE_MESSAGE = "지금 네이버 환율을 불러오지 못했어요. 잠시 후 다시 눌러 주세요."


# ---------------------------------------------------------------------------
# 1. 50원 단위 반올림 (100원 단위, 50원 이상 올림)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        (4549, 4500),
        (4550, 4600),
        (4551, 4600),
        (4600, 4600),
        (0, 0),
        (4449.99, 4400),
        (4649.99, 4600),
        (4650, 4700),
    ],
)
def test_round_krw_100_boundaries(raw, expected):
    assert exchange_rate.round_krw_100(raw) == expected


@pytest.mark.parametrize(
    "vnd,expected",
    [
        (4549, 4500),
        (4550, 4600),
        (4551, 4600),
        (4600, 4600),
        (0, 0),
    ],
)
def test_convert_vnd_to_krw_boundaries(vnd, expected):
    # 100동 = 100원 → 1동 = 1원으로 두면 경계값을 그대로 확인할 수 있다.
    raw, rounded = exchange_rate.convert_vnd_to_krw(vnd, 100.0)
    assert raw == float(vnd)
    assert rounded == expected


def test_convert_vnd_to_krw_real_rate():
    raw, rounded = exchange_rate.convert_vnd_to_krw(100000, 5.15)
    assert raw == pytest.approx(5150.0)
    assert rounded == 5200  # 5,150원 → 50원 이상 올림 → 5,200원
    raw2, rounded2 = exchange_rate.convert_vnd_to_krw(200000, 5.15)
    assert raw2 == pytest.approx(10300.0)
    assert rounded2 == 10300


# ---------------------------------------------------------------------------
# 2. 네이버 응답 파싱 (실제 API 응답 형식)
# ---------------------------------------------------------------------------

def test_parse_naver_latest():
    out = exchange_rate.parse_naver_latest(NAVER_LATEST_SAMPLE)
    assert out["rate_100vnd_krw"] == pytest.approx(5.15)
    assert out["provider"] == "하나은행"
    assert out["date"] == "2026-12-23"
    assert out["announced_at"] == "2026-12-23T17:17:34+09:00"


def test_parse_naver_latest_uses_currency_basis():
    payload = dict(NAVER_LATEST_SAMPLE, currencyBasis="100", saleBaseRate="5.20")
    out = exchange_rate.parse_naver_latest(payload)
    assert out["rate_100vnd_krw"] == pytest.approx(5.20)


def test_parse_naver_latest_rejects_missing_rate():
    with pytest.raises(ValueError):
        exchange_rate.parse_naver_latest({"currencyBasis": "100"})
    with pytest.raises(ValueError):
        exchange_rate.parse_naver_latest("not-a-dict")


def test_parse_naver_front_api():
    out = exchange_rate.parse_naver_front_api(NAVER_FRONT_SAMPLE)
    assert out["rate_100vnd_krw"] == pytest.approx(5.15)
    assert out["date"] == "2026-12-23"
    with pytest.raises(ValueError):
        exchange_rate.parse_naver_front_api({"result": []})


# ---------------------------------------------------------------------------
# 3. /api/exchange-rate/vnd-krw 엔드포인트
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_naver(monkeypatch):
    """네이버 네트워크 호출을 가짜로 바꾼다 (기본 환율 100동 = 5.15원)."""
    state = {"calls": [], "rate": "5.15", "fail": False}

    def _fake_fetch(url, timeout=exchange_rate.HTTP_TIMEOUT):
        state["calls"].append(url)
        if state["fail"]:
            raise OSError("offline test: naver blocked")
        if "exchange-rates/v2/market-index/FX_VNDKRW/latest" in url:
            payload = dict(NAVER_LATEST_SAMPLE, saleBaseRate=state["rate"])
            return json.dumps(payload, ensure_ascii=False)
        if "front-api/marketIndex/prices" in url:
            payload = {
                "isSuccess": True,
                "result": [{"localTradedAt": "2026-12-23", "closePrice": state["rate"]}],
            }
            return json.dumps(payload, ensure_ascii=False)
        raise AssertionError("unexpected url: " + url)

    monkeypatch.setattr(exchange_rate, "_fetch_text", _fake_fetch)
    return state


def test_api_exchange_rate_returns_rounded_krw(client, fake_naver):
    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["source"] == "naver"
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)
    assert data["rate_per_vnd"] == pytest.approx(0.0515)
    assert data["cached"] is False
    assert data["stale"] is False
    assert data["vnd"] == 100000
    assert data["raw_krw"] == pytest.approx(5150.0)
    assert data["rounded_krw"] == 5200
    assert data["fetched_at"]
    assert len(fake_naver["calls"]) == 1


@pytest.mark.parametrize(
    "vnd,expected",
    [(4549, 4500), (4550, 4600), (4551, 4600), (4600, 4600), (0, 0)],
)
def test_api_exchange_rate_boundaries(client, fake_naver, vnd, expected):
    fake_naver["rate"] = "100"  # 100동 = 100원 (1동 = 1원) → 경계값 그대로
    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": vnd})
    assert resp.status_code == 200
    data = resp.json()
    assert data["raw_krw"] == pytest.approx(float(vnd))
    assert data["rounded_krw"] == expected


def test_api_exchange_rate_without_vnd_returns_rate_only(client, fake_naver):
    resp = client.get("/api/exchange-rate/vnd-krw")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)
    assert data["vnd"] is None
    assert data["raw_krw"] is None
    assert data["rounded_krw"] is None


@pytest.mark.parametrize("value", ["abc", "-1", "12.5"])
def test_api_exchange_rate_rejects_invalid_vnd(client, fake_naver, value):
    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": value})
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "bad_vnd"


def test_exchange_rate_uses_cache_for_10_minutes(client, fake_naver, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: now[0])
    first = client.get("/api/exchange-rate/vnd-krw").json()
    assert first["cached"] is False
    assert first["stale"] is False

    now[0] += 300  # 5분 뒤 — 아직 캐시 유효
    second = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000}).json()
    assert second["cached"] is True
    assert second["stale"] is False
    assert second["rate_100vnd_krw"] == pytest.approx(5.15)
    assert second["rounded_krw"] == 5200
    assert len(fake_naver["calls"]) == 1  # 네트워크 호출은 한 번만


def test_exchange_rate_after_ttl_returns_cached_immediately_and_refreshes_in_background(client, fake_naver, monkeypatch):
    """stale-while-revalidate: TTL 만료 후에는 마지막 환율을 즉시 돌려주고 백그라운드에서 갱신한다."""
    now = [1000.0]
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: now[0])
    first = client.get("/api/exchange-rate/vnd-krw").json()
    assert first["cached"] is False
    assert first["rate_100vnd_krw"] == pytest.approx(5.15)

    fake_naver["rate"] = "5.20"
    now[0] += exchange_rate.CACHE_TTL_SECONDS + 1
    # 만료 직후 첫 요청 — 네트워크 결과(5.20)를 기다리지 않고 마지막 캐시(5.15)를 바로 돌려준다.
    second = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000}).json()
    assert second["cached"] is True
    assert second["stale"] is False
    assert second["rate_100vnd_krw"] == pytest.approx(5.15)
    assert second["rounded_krw"] == 5200

    assert exchange_rate.wait_for_background_refresh(2.0) is True
    assert len(fake_naver["calls"]) == 2  # 백그라운드 갱신은 최신 API 한 번만 부른다 (front-api 폴백 없음)

    # 백그라운드 갱신이 끝난 뒤에는 새 환율(5.20)이 캐시에서 바로 나온다.
    third = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000}).json()
    assert third["cached"] is True
    assert third["stale"] is False
    assert third["rate_100vnd_krw"] == pytest.approx(5.20)
    assert third["raw_krw"] == pytest.approx(5200.0)
    assert third["rounded_krw"] == 5200
    assert len(fake_naver["calls"]) == 2


def test_exchange_rate_returns_stale_cache_when_naver_fails(client, fake_naver, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: now[0])
    first = client.get("/api/exchange-rate/vnd-krw").json()
    assert first["ok"] is True

    fake_naver["fail"] = True
    now[0] += exchange_rate.CACHE_TTL_SECONDS + 1
    # 만료된 캐시는 즉시 반환 + 백그라운드 갱신 시도(실패).
    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["source"] == "naver"
    assert data["cached"] is True
    assert data["stale"] is False
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)
    assert data["rounded_krw"] == 5200
    assert exchange_rate.wait_for_background_refresh(2.0) is True
    # latest 실패 → front-api 재시도까지 실패 (첫 성공 1번 + 실패 시도 2번)
    assert len(fake_naver["calls"]) == 3

    # 갱신이 실패한 뒤부터는 stale: true 로 표시하고, 재시도 간격(30초) 안에는 다시 부르지 않는다.
    again = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000})
    assert again.status_code == 200
    stale = again.json()
    assert stale["ok"] is True
    assert stale["cached"] is True
    assert stale["stale"] is True
    assert stale["rate_100vnd_krw"] == pytest.approx(5.15)
    assert len(fake_naver["calls"]) == 3


def test_exchange_rate_returns_503_without_cache_and_no_fake_rate(client, fake_naver):
    fake_naver["fail"] = True
    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000})
    assert resp.status_code == 503
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "exchange_rate_unavailable"
    assert data["error"] == UNAVAILABLE_MESSAGE
    # 가짜 고정 환율을 지어내지 않는다
    for key in ("rate_100vnd_krw", "rate_per_vnd", "raw_krw", "rounded_krw"):
        assert key not in data


def test_exchange_rate_falls_back_to_mobile_api(client, monkeypatch):
    calls = []

    def _fake_fetch(url, timeout=exchange_rate.HTTP_TIMEOUT):
        calls.append(url)
        if "exchange-rates/v2/market-index/FX_VNDKRW/latest" in url:
            raise OSError("latest down")
        return json.dumps(NAVER_FRONT_SAMPLE, ensure_ascii=False)

    monkeypatch.setattr(exchange_rate, "_fetch_text", _fake_fetch)
    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 200000})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["source"] == "naver"
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)
    assert data["raw_krw"] == pytest.approx(10300.0)
    assert data["rounded_krw"] == 10300
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# 4. SQLite 저장(재시작 후에도 유지) + 백그라운드 프리워밍
# ---------------------------------------------------------------------------

def test_exchange_rate_persists_to_sqlite_across_reset_cache(client, fake_naver, monkeypatch):
    """메모리 캐시(reset_cache)만 비워도 SQLite에서 마지막 성공 환율을 다시 읽어 온다."""
    now = [1000.0]
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: now[0])
    first = client.get("/api/exchange-rate/vnd-krw").json()
    assert first["cached"] is False
    assert len(fake_naver["calls"]) == 1

    # 메모리만 비운다 (DB 행은 유지) — 서버 재시작과 같은 상황
    exchange_rate.reset_cache()
    assert exchange_rate._CACHE == {}

    second = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000})
    assert second.status_code == 200
    data = second.json()
    assert data["ok"] is True
    assert data["cached"] is True
    assert data["stale"] is False
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)
    assert data["rounded_krw"] == 5200
    assert data["fetched_at"] == first["fetched_at"]
    assert data["announced_at"] == first["announced_at"]
    assert data["date"] == first["date"]
    assert data["provider"] == "하나은행"
    assert len(fake_naver["calls"]) == 1  # 네트워크 호출 없이 SQLite 캐시로 응답


def test_exchange_rate_expired_sqlite_cache_returns_immediately_and_refreshes(client, fake_naver, monkeypatch):
    """재시작 후 SQLite 캐시가 10분을 넘겼어도 즉시 돌려주고 백그라운드 갱신한다."""
    now = [1000.0]
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: now[0])
    client.get("/api/exchange-rate/vnd-krw")
    assert len(fake_naver["calls"]) == 1

    exchange_rate.reset_cache()  # 메모리만 비움 → SQLite에서 로드
    fake_naver["rate"] = "5.30"
    now[0] += exchange_rate.CACHE_TTL_SECONDS + 60

    resp = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000})
    assert resp.status_code == 200
    data = resp.json()
    assert data["cached"] is True
    assert data["stale"] is False
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)  # 마지막 성공 환율을 즉시
    assert exchange_rate.wait_for_background_refresh(2.0) is True
    assert len(fake_naver["calls"]) == 2

    after = client.get("/api/exchange-rate/vnd-krw").json()
    assert after["rate_100vnd_krw"] == pytest.approx(5.30)


def test_exchange_rate_reset_cache_clear_db_removes_persisted_row(client, fake_naver, monkeypatch):
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: 1000.0)
    client.get("/api/exchange-rate/vnd-krw")
    assert len(fake_naver["calls"]) == 1

    exchange_rate.reset_cache(clear_db=True)
    fake_naver["calls"].clear()
    again = client.get("/api/exchange-rate/vnd-krw").json()
    assert again["cached"] is False
    assert len(fake_naver["calls"]) == 1  # DB 행이 지워졌으니 새로 조회한다


def test_warm_cache_async_prefetches_when_empty(client, fake_naver, monkeypatch):
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: 1000.0)
    assert exchange_rate.warm_cache_async() is True
    assert exchange_rate.wait_for_background_refresh(2.0) is True
    assert len(fake_naver["calls"]) == 1

    # 프리워밍이 채운 캐시로 첫 요청이 네트워크 없이 즉시 응답한다.
    data = client.get("/api/exchange-rate/vnd-krw", params={"vnd": 100000}).json()
    assert data["cached"] is True
    assert data["stale"] is False
    assert data["rate_100vnd_krw"] == pytest.approx(5.15)
    assert len(fake_naver["calls"]) == 1


def test_warm_cache_async_swallows_network_errors(client, fake_naver, monkeypatch):
    """네이버가 죽어 있어도 warm_cache_async 는 예외 없이 끝난다."""
    fake_naver["fail"] = True
    assert exchange_rate.warm_cache_async() is True
    assert exchange_rate.wait_for_background_refresh(2.0) is True
    assert exchange_rate._CACHE.get("data") is None
    # 캐시가 없고 네이버도 실패하면 기존 계약대로 503 (가짜 환율 없음)
    resp = client.get("/api/exchange-rate/vnd-krw")
    assert resp.status_code == 503
    assert resp.json()["code"] == "exchange_rate_unavailable"


def test_warm_cache_async_is_noop_when_cache_is_fresh(client, fake_naver, monkeypatch):
    monkeypatch.setattr(exchange_rate, "_now_ts", lambda: 1000.0)
    client.get("/api/exchange-rate/vnd-krw")
    assert len(fake_naver["calls"]) == 1
    assert exchange_rate.warm_cache_async() is True
    exchange_rate.wait_for_background_refresh(2.0)
    assert len(fake_naver["calls"]) == 1


# ---------------------------------------------------------------------------
# 5. /chat 화면 — 한국계좌 입금(원화 계산) 버튼 + 네이버 환율 API 호출
# ---------------------------------------------------------------------------

def test_chat_html_has_korean_account_krw_button_and_api_call(client):
    html = client.get("/chat").text
    assert "한국계좌 입금 (원화 계산)" in html
    assert 'id="krwCalcBtn"' in html and 'id="krwCalcBox"' in html
    assert "/api/exchange-rate/vnd-krw" in html
    assert "KRW_CALC_RATE_PATH" in html
    assert "입금 금액: " in html
    assert "50원 단위 반올림" in html
    assert "금액 복사" in html and "계좌 복사" in html
    assert "574401-01-310736" in html and "류연욱" in html
    assert "입금 후 캡쳐본을 채팅으로 보내 주세요" in html
    # 장바구니 품목·수량·배달비가 바뀌면 자동 재계산
    assert "scheduleKrwCalcRefresh" in html
    assert "cartPayableTotal" in html
    # 기존 베트남 계좌(VietQR·복사 버튼)와 주문 접수 버튼은 그대로 유지
    assert "/shinhan-qr.jpg" in html
    assert "700-027-731495" in html and "Ryu yeon wook" in html
    assert 'id="orderSubmit"' in html and "주문 접수하기" in html
    # 클라이언트 타임아웃 — 환율 조회가 오래 걸려도 무한 로딩에 머물지 않는다 (AbortController 7초)
    assert "AbortController" in html
    assert "const KRW_CALC_TIMEOUT_MS = 7000;" in html
    assert "controller.abort()" in html
    assert "{ signal: controller.signal }" in html
    assert "환율 조회가 지연되고 있어요. 잠시 후 다시 시도해 주세요." in html
    assert 'err.name === "AbortError"' in html
    assert "🔄 다시 시도" in html


def _inline_scripts(html: str) -> list[str]:
    import re

    return [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]


def test_chat_inline_js_parses_with_esprima(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = _inline_scripts(html)
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
