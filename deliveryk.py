# -*- coding: utf-8 -*-
"""우리약국(호치민) 배달K 공개 스토어프론트 읽기 전용 클라이언트.

원칙
- 배달K 공개 API(`https://api.deliveryk.com/api`)에 **GET 요청만** 보낸다.
  로그인, 주문, 결제, 수정, 삭제 요청은 전혀 하지 않는다.
- 응답은 짧은 TTL(기본 45초) 인메모리 캐시에 보관해 DeliveryK 서버 부하를 줄이면서
  실시간에 가까운 매장 상태를 유지한다.

사용하는 공개 엔드포인트 (모두 로그인 없이 조회 가능)
- GET /shops/{shop_id}/simple                      매장 기본정보 + 실시간 영업상태(live_state)
- GET /shops/{shop_id}/base                        매장 공지(blackboard)·배달 유형
- GET /shops/{shop_id}/product-categories-products 카테고리 목록 + 상품 수
- GET /shops/{shop_id}/product-search-v2           상품 검색·카테고리별 목록·페이지네이션(search_text, category_id, page)
- GET /product-display-v2/{product_id}             상품 상세(설명·옵션·재고·사진)
"""

from __future__ import annotations

import html
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

log = logging.getLogger("woori.deliveryk")

DEFAULT_API_BASE = "https://api.deliveryk.com/api"
DEFAULT_SHOP_ID = "7537"
DEFAULT_CACHE_TTL = 45.0          # 초. 배달K 예의 + 실시간성 타협 (30~60초 권장)
PRODUCT_DETAIL_TTL = 120.0        # 상품 설명/옵션 상세 캐시 — 사장님이 증상 문구를 고치면 2분 안에 반영
DEFAULT_HTTP_TIMEOUT = 20.0
SNAPSHOT_WORKERS = 5              # 전체 메뉴 스캔 시 동시 요청 수 (예의상 5개로 제한)
DETAIL_WORKERS = 5
VN_TZ = timezone(timedelta(hours=7))
PAGE_SIZE_FALLBACK = 18           # product-search-v2 기본 페이지당 개수

PAYMENT_LABELS = {
    "meet-cash": "만나서 현금결제",
    "bank-transfer": "계좌이체",
    "cash": "현금결제",
    "card": "카드결제",
}


class DeliveryKError(RuntimeError):
    """배달K 조회 실패."""


# ---------------------------------------------------------------------------
# 작은 유틸
# ---------------------------------------------------------------------------

def now_iso() -> str:
    """호치민 시간(UTC+7) ISO 문자열."""
    return datetime.now(VN_TZ).isoformat(timespec="seconds")


def epoch_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, VN_TZ).isoformat(timespec="seconds")


def html_to_text(raw: str | None) -> str:
    """HTML 설명을 줄바꿈이 살아 있는 평문으로 바꾼다."""
    if not raw:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li|tr)\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _hhmm(static_datetime: str | None) -> str | None:
    """'2020-01-01 08:00:00' → '08:00'."""
    if not static_datetime:
        return None
    match = re.search(r"(\d{2}:\d{2})", str(static_datetime))
    return match.group(1) if match else str(static_datetime)


def _utc_to_vn_text(value: str | None) -> str | None:
    """'2026-12-19T15:11:03.000000Z' → '2026-12-19 22:11 (호치민)'."""
    if not value:
        return None
    try:
        cleaned = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


def vnd(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def price_text(value: Any) -> str:
    return f"{vnd(value):,}동"


def _normalize_name(text: str | None) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


# ---------------------------------------------------------------------------
# TTL 캐시 (스레드 안전 + 같은 키 중복 조회 방지)
# ---------------------------------------------------------------------------

class TTLCache:
    """아주 단순한 인메모리 TTL 캐시. 값과 조회 시각을 함께 보관한다."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _key_lock(self, key: str) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    def get_or_set(self, key: str, ttl: float, loader: Callable[[], Any]) -> tuple[Any, float, bool]:
        """캐시에 있으면 (값, 조회시각, True), 없으면 loader 실행 후 (값, 조회시각, False)."""
        now = time.time()
        with self._guard:
            entry = self._entries.get(key)
            if entry is not None and entry["expires"] > now:
                return entry["value"], entry["fetched_at"], True
        with self._key_lock(key):
            now = time.time()
            with self._guard:
                entry = self._entries.get(key)
                if entry is not None and entry["expires"] > now:
                    return entry["value"], entry["fetched_at"], True
            value = loader()
            fetched_at = time.time()
            with self._guard:
                self._entries[key] = {
                    "value": value,
                    "fetched_at": fetched_at,
                    "expires": fetched_at + ttl,
                }
            return value, fetched_at, False

    def peek(self, key: str) -> Any | None:
        """캐시에 있으면 값을, 없거나 만료됐으면 None — 네트워크 요청 없이 들여다만 본다."""
        now = time.time()
        with self._guard:
            entry = self._entries.get(key)
            if entry is not None and entry["expires"] > now:
                return entry["value"]
        return None

    def clear(self) -> None:
        with self._guard:
            self._entries.clear()


# ---------------------------------------------------------------------------
# 상태 판정 / 상품 요약
# ---------------------------------------------------------------------------

def derive_status(product: dict) -> str:
    """공개 API 필드로 상품 판매 상태를 판정한다.

    - 판매중지: is_display == False  (매장이 메뉴 주문 스위치를 끔)
    - 품절    : 노출 중이고 재고관리(is_stock)가 켜져 있는데 재고가 0 이하
    - 판매중  : 그 외 (메뉴에 노출되어 구매 가능)
    """
    if not product.get("is_display", True):
        return "판매중지"
    if product.get("is_stock"):
        stock = product.get("stock")
        if stock is not None and vnd(stock) <= 0:
            return "품절"
    return "판매중"


def option_groups(product: dict, max_options_per_group: int = 40) -> list[dict]:
    """option_sets 를 Claude·주문 화면이 함께 읽기 쉬운 구조로 바꾼다.

    배달K `option_sets` 구조
    - type: "single"(택1, 라디오) / "multi"(복수 선택, 체크박스)
    - options[].price: 옵션 추가 금액(동). 0 이면 추가금 없음
    - options[].disabled: true 이면 선택 불가
    """
    groups: list[dict] = []
    for group in product.get("option_sets") or []:
        type_code = "single" if group.get("type") == "single" else "multi"
        options = []
        for opt in (group.get("options") or [])[:max_options_per_group]:
            item = {
                "id": str(opt.get("id") or ""),
                "name": opt.get("name") or "",
                "extra_vnd": vnd(opt.get("price")),
            }
            if opt.get("disabled"):
                item["disabled"] = True
            options.append(item)
        # 단일 선택(택1) 그룹과 이름에 '증상'이 들어간 복수 선택 그룹(예: 증상 및 약 추가)은 필수 선택.
        # '필요 시 체크'·'추가 선택'·'함께 구매' 등 증상이 아닌 복수 선택 그룹은 선택형.
        group_name = str(group.get("name") or "")
        is_symptom_multi = type_code == "multi" and "증상" in group_name.replace(" ", "")
        groups.append({
            "id": str(group.get("id") or ""),
            "name": group.get("name") or "옵션",
            "type": "택1" if type_code == "single" else "복수선택",
            "type_code": type_code,
            "required": type_code == "single" or is_symptom_multi,
            "option_count": len(group.get("options") or []),
            "options": options,
        })
    return groups


def options_summary(product: dict, max_options_per_group: int = 20) -> str:
    """옵션 그룹을 한 줄 요약으로 만든다. 예: '약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음 / ...'."""
    parts: list[str] = []
    for group in product.get("option_sets") or []:
        options = group.get("options") or []
        names: list[str] = []
        for opt in options[:max_options_per_group]:
            label = opt.get("name") or ""
            extra = vnd(opt.get("price"))
            if extra:
                label += f" (+{extra:,}동)"
            if opt.get("disabled"):
                label += " [선택불가]"
            names.append(label)
        more = f" 외 {len(options) - max_options_per_group}개" if len(options) > max_options_per_group else ""
        kind = "택1" if group.get("type") == "single" else "복수선택"
        parts.append(f"{group.get('name') or '옵션'}({kind}): " + ", ".join(names) + more)
    return " / ".join(parts)


def product_item(
    product: dict,
    category_name: str = "",
    *,
    include_options: bool = False,
    description: str | None = None,
) -> dict:
    """상품 1개를 응답용 dict로 정리한다."""
    stock_tracked = bool(product.get("is_stock"))
    stock = vnd(product.get("stock")) if stock_tracked else None
    status = derive_status(product)
    item: dict[str, Any] = {
        "id": str(product.get("id") or ""),
        "name": product.get("name") or "",
        "price_vnd": vnd(product.get("price")),
        "price_text": price_text(product.get("price")),
        "status": status,
        # 재고 있고 지금 판매 중인 상품인지(in_stock) / 품절인지(is_sold_out)
        # → AI 추천·상품 카드는 in_stock 인 상품만 노출한다.
        "in_stock": status == "판매중",
        "is_sold_out": status == "품절",
        "orderable_now": bool(product.get("is_order")),
        "stock": stock,
        "stock_tracked": stock_tracked,
        "category_id": str(product.get("category_id") or ""),
        "category_name": category_name,
        "tags": product.get("tags") or "",
    }
    option_sets = product.get("option_sets") or []
    if option_sets:
        item["has_options"] = True
        item["options_summary"] = options_summary(product)
        if include_options:
            item["options"] = option_groups(product)
    if description is not None:
        text = (description or "").strip()
        if len(text) > 500:
            text = text[:500].rstrip() + "…"
        if text:
            item["description"] = text
    image = product.get("thumb_url") or ""
    if image:
        item["image_url"] = image
    return item


# ---------------------------------------------------------------------------
# 전체메뉴 상품명 아래 증상 문구 — 배달K에 적힌 문구를 원문 그대로 복사한다
# ---------------------------------------------------------------------------

SYMPTOM_TEXT_SOURCE_NAME = "name"
SYMPTOM_TEXT_SOURCE_CATEGORY = "category"
SYMPTOM_TEXT_SOURCE_DESCRIPTION = "description"

# 증상·효능 낱말 (괄호 문구가 '증상 문구'인지 판단할 때만 쓴다 — 표시 문구는 원문 그대로)
_SYMPTOM_KEYWORDS = (
    # 통증·염증
    "통증", "두통", "생리통", "치통", "근육통", "관절통", "신경통", "복통", "위통", "위경련", "경련",
    "염좌", "결림", "디스크", "통풍", "아킬레스", "건염", "염증", "붓기", "부기", "부종", "타박",
    "진통", "해열", "소염", "진경", "근육이완", "근이완", "관절", "두드러기",
    # 감기·호흡기
    "감기", "몸살", "발열", "오한", "기침", "가래", "인후", "목감기", "목 불편", "불편", "칼칼",
    "콧물", "코막힘", "재채기", "비염", "부비동", "축농증", "코감기", "기관지", "천식", "호흡", "거담",
    # 소화기
    "속쓰림", "소화", "위산", "위염", "구토", "구역", "메스꺼", "복부", "팽만", "설사", "변비", "장염",
    "지사", "정장", "제산", "신트림", "과식", "체함",
    # 치질·구강
    "치질", "치핵", "치열", "잇몸", "구내염", "혓바늘", "구강", "구취", "치주", "인두",
    # 피부·눈
    "여드름", "흉터", "화상", "상처", "외상", "무좀", "습진", "각질", "가려움", "가려운", "벌레",
    "땀띠", "피부염", "피부", "건선", "사마귀", "티눈", "굳은살", "포진", "헤르페스", "종기",
    "화이트헤드", "블랙헤드", "블렉헤드", "좁쌀", "피부궤양", "재생",
    "알러지", "알레르기", "결막염", "안구", "다래끼", "충혈", "눈의", "피로", "건조", "시야", "침침",
    "보습", "인공눈물", "질염", "요도", "방광", "전립선", "비뇨", "다한증",
    # 효능 분류
    "항생", "항진균", "항균", "소독", "구충", "멀미", "숙취", "수면", "불면",
    "진정", "비타민", "철분", "엽산", "칼슘", "마그네슘", "아연", "오메가", "유산균", "루테인",
    "밀크씨슬", "밀크시슬", "비오틴", "코엔자임", "징코", "면역", "혈행", "정맥", "간기능", "간질환", "간 건강",
    "다이어트", "체중", "비만", "탈모", "모발", "금연", "피임", "생리", "월경", "생리전",
    "피로회복", "체력", "영양", "수액", "갈증", "회복", "모기", "개미", "성장", "현기증", "어지럼",
    "중이염", "외이도염", "식도염", "역류", "편두통", "성병", "타투", "효과", "효능", "해소", "완화", "치료", "증상",
)
_SYMPTOM_KEYWORDS_COMPACT = tuple(
    sorted({re.sub(r"\s+", "", kw) for kw in _SYMPTOM_KEYWORDS}, key=len, reverse=True)
)

# 이름 괄호 안 문구 중 증상이 아닌 것 — 유통기한·박스손상·수량/용량·나이·맛/향·색·포장·원산지 안내
_SYMPTOM_PAREN_NOISE_RE = re.compile(
    r"유통\s*기한|유통기한|\d{4}\s*[-./]\s*\d{1,2}"
    r"|박스\s*손상|박스손상|구매\s*시\s*참고|구매시\s*참고|참고\s*해\s*주세요|참고해\s*주세요|수매시"
    r"|스포이드|알코올솜|증상\s*체크\s*필수|복용\s*추천|같이\s*복용|등\s*사용"
    r"|복용\s*가능|복용가능|사용\s*가능|사용가능|섭취\s*가능|만\s*\d+\s*세|\d+\s*(?:살|세)\b"
    r"|딸기|레몬|멘톨|시원한|오렌지|블루베리|페퍼민트|꽃향|허니|라벤더|체리|민트|복숭아|포도|사과|향\s*$|맛\s*$"
    r"|검은색|파란색|횐색|빨간색|하얀색|색상|동전모양|돌출형|찜질팩|찜질주머니|튜브|^팩$|^병$|^박스$"
    r"|성인용|한국약|신풍|일본제품|포르투갈|전용|^\s*$",
    re.IGNORECASE,
)
_SYMPTOM_PAREN_QUANTITY_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:정|캡슐|포|개입|매입|매|개|알|입|병|통|박스|시트|봉지|봉|방울|ml|mL|ML|L|g|mg|MG|mcg|㎍|IU|%|cm|CM|mm|겹|장|판|일분|개월분|주분|회분)"
    r"|\d+\s*[/xX×*~-]\s*\d+"
    r"|\bL\s*\d+\b"
)
_SYMPTOM_PAREN_COMPOSITION_RE = re.compile(r"성분|함유|복합연고|포함")
_SYMPTOM_COMPOUND_SCHEDULE_RE = re.compile(
    r"(?:\d+\s*일\s*\d+\s*회|\d+\s*일\s*\d+\s*번"
    r"|하루(?:\s*(?:아침|점심|저녁))?(?:\s*/\s*(?:아침|점심|저녁))*\s*\d*\s*회"
    r"|1\s*일\s*\d|아침\s*/\s*저녁|매일)"
)
_CATEGORY_NOTICE_RE = re.compile(
    r"교환|취소|환불|불가|조제|냉장|보관|예약|선불|문의|상담|가격|금액|만\s*\d+\s*세|미만|이상|kg"
    r"|상비약|의사|진료|필수|주문해\s*주세요|추천\s*$"
)


def _has_korean(text: str) -> bool:
    return bool(re.search(r"[가-힣]", text or ""))


def _has_symptom_signal(text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or ""))
    return any(kw in compact for kw in _SYMPTOM_KEYWORDS_COMPACT)


def _paren_group_spans(text: str) -> list[tuple[int, int, str]]:
    """이름에서 가장 바깥 괄호 묶음만 (시작, 끝, 안쪽 문구) 로 돌려준다."""
    pairs = {"(": ")", "（": "）", "[": "]", "【": "】"}
    stack: list[tuple[int, str]] = []
    spans: list[tuple[int, int, str]] = []
    for i, ch in enumerate(text):
        if ch in pairs:
            stack.append((i, ch))
        elif stack and ch == pairs[stack[-1][1]]:
            start, opening = stack.pop()
            if not stack:
                spans.append((start, i, text[start + 1 : i]))
    return spans


def _strip_paren_groups(text: str) -> str:
    spans = _paren_group_spans(text)
    if not spans:
        return text
    out: list[str] = []
    cursor = 0
    for start, end, _inner in spans:
        out.append(text[cursor:start])
        out.append(" ")
        cursor = end + 1
    out.append(text[cursor:])
    return "".join(out)


def _is_noise_paren_text(text: str) -> bool:
    if not text or len(text) < 2:
        return True
    if not _has_korean(text):
        return True  # 라틴어 성분명·규격·코드
    if _SYMPTOM_PAREN_NOISE_RE.search(text):
        return True
    if _SYMPTOM_PAREN_QUANTITY_RE.search(text):
        return True
    return False


def _compound_name_symptom_prefix(name: str) -> str:
    """'중이염 1일 2회 아침/저녁 4일분 (L2)' 처럼 조제약 이름 앞쪽에 적힌 증상 문구를 그대로 떼어 온다."""
    match = _SYMPTOM_COMPOUND_SCHEDULE_RE.search(name)
    if not match:
        return ""
    prefix = name[: match.start()].strip().strip(",/-·")
    prefix = re.sub(r"\s+", " ", prefix).strip()
    if len(prefix) < 2 or _SYMPTOM_PAREN_NOISE_RE.search(prefix):
        return ""
    return prefix


_OUTSIDE_RUN_TRAIL_WORDS = frozenset({
    "및", "또는", "그리고", "효과", "효능", "해소", "완화", "치료", "치료제", "증상", "용", "약", "연고", "크림", "겔",
})


def _outside_name_symptom_span(name: str) -> str:
    """괄호 밖 이름에서 증상 문구를 찾아 배달K 원문 그대로 돌려준다.

    예) 'Efferalgan 80 (paracetamol 80mg)진통해열제' → '진통해열제'
        'Fucicort 15g (...) 벌레물림 효과' → '벌레물림 효과'
        'Captogastril stick 위산, 복통, 소화불량 효과' → '위산, 복통, 소화불량 효과'
        '인후염 및 인후통 캔디 Pulmoll ...' → '인후염 및 인후통'
    """
    working = _strip_paren_groups(name)
    cut = _SYMPTOM_PAREN_NOISE_RE.search(working)
    if cut and cut.start() > 0:
        working = working[: cut.start()]
    working = re.sub(r"\s+", " ", working).strip()
    tokens = working.split()
    if not tokens:
        return ""
    hits: list[bool] = []
    for token in tokens:
        bare = token.strip(".,;:!()[]{}")
        hit = (
            bool(bare)
            and _has_korean(bare)
            and not _SYMPTOM_PAREN_NOISE_RE.search(bare)
            and not _SYMPTOM_PAREN_QUANTITY_RE.search(bare)
            and _has_symptom_signal(bare)
        )
        hits.append(hit)
    if not any(hits):
        return ""
    runs: list[tuple[int, int, int, int]] = []
    i = 0
    while i < len(tokens):
        if not hits[i]:
            i += 1
            continue
        start = end = i
        hit_count = 1
        while end + 1 < len(tokens):
            nxt = end + 1
            bare = tokens[nxt].strip(".,;:!()[]{}")
            if hits[nxt]:
                end = nxt
                hit_count += 1
                continue
            if bare in ("및", "또는", "그리고"):
                if nxt + 1 < len(tokens) and hits[nxt + 1]:
                    end = nxt
                    continue
                break
            if bare in _OUTSIDE_RUN_TRAIL_WORDS:
                end = nxt
                continue
            break
        runs.append((hit_count, -(end - start), start, end))
        i = end + 1
    _hits, _neg_len, start, end = max(runs, key=lambda r: (r[0], r[1], -r[2]))
    phrase = re.sub(r"\s+", " ", " ".join(tokens[start : end + 1])).strip()
    phrase = phrase.strip(" .,;:!·")
    if len(phrase) < 2 or not _has_korean(phrase):
        return ""
    if _SYMPTOM_PAREN_NOISE_RE.search(phrase) or _SYMPTOM_PAREN_QUANTITY_RE.search(phrase):
        return ""
    # 상품 이름 전체가 그대로 이 문구뿐이면(예: '후시딘항생제') 이름을 그대로 반복하지 않는다 → 상세 설명으로 넘김
    if re.sub(r"\s+", "", phrase) == re.sub(r"\s+", "", working):
        return ""
    return phrase


def extract_name_symptom_text(name: str) -> str:
    """상품 이름에 적힌 증상 문구를 배달K 원문 그대로 돌려준다 (없으면 빈 문자열)."""
    raw = str(name or "")
    if not raw.strip():
        return ""
    prefix = _compound_name_symptom_prefix(raw)
    if prefix:
        return prefix
    strong: list[str] = []
    weak: list[str] = []
    for _start, _end, inner in _paren_group_spans(raw):
        text = re.sub(r"\s+", " ", inner).strip()
        if _is_noise_paren_text(text):
            continue
        if _SYMPTOM_PAREN_COMPOSITION_RE.search(text):
            weak.append(text)
        elif _has_symptom_signal(text):
            strong.append(text)
    if strong:
        return " / ".join(dict.fromkeys(strong))
    span = _outside_name_symptom_span(raw)
    if span:
        return span
    if weak:
        return " / ".join(dict.fromkeys(weak))
    return ""


def category_symptom_text(description: str) -> str:
    """배달K 카테고리 설명(desc) 중 증상 안내문이면 원문 그대로, 교환·환불·보관 같은 안내문이면 빈 문자열."""
    text = str(description or "").strip()
    if len(text) < 2 or not _has_korean(text):
        return ""
    if _CATEGORY_NOTICE_RE.search(text):
        return ""
    return text


def description_symptom_text(description: str) -> str:
    """배달K 상품 상세 설명(description)을 요약·발췌 없이 원문 그대로 정리한다 (앞뒤 공백·빈 줄만 정리)."""
    text = str(description or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    # 앞뒤 빈 줄 제거, 연속 빈 줄은 한 줄로
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    cleaned: list[str] = []
    for line in lines:
        if not line.strip():
            if cleaned and cleaned[-1] != "":
                cleaned.append("")
            continue
        cleaned.append(line.strip())
    if cleaned and cleaned[-1] == "":
        cleaned.pop()
    return "\n".join(cleaned).strip()


def resolve_symptom_text(
    name: str,
    category_description: str = "",
    detail_description: str = "",
) -> tuple[str, str]:
    """전체메뉴 상품명 아래에 보여줄 증상 문구를 배달K 원문 그대로 고른다.

    우선순위: ① 상품 이름에 적힌 증상 문구(괄호·조제약 이름 앞부분·'... 효과')
              ② 카테고리 설명(desc) 원문 (증상 안내문일 때만)
              ③ 상품 상세 설명(description) 원문 (캐시된 것만)
    반환: (문구, 출처) — 출처는 "name" | "category" | "description" | ""
    """
    name_text = extract_name_symptom_text(name)
    if name_text:
        return name_text, SYMPTOM_TEXT_SOURCE_NAME
    cat_text = category_symptom_text(category_description)
    if cat_text:
        return cat_text, SYMPTOM_TEXT_SOURCE_CATEGORY
    detail_text = description_symptom_text(detail_description)
    if detail_text:
        return detail_text, SYMPTOM_TEXT_SOURCE_DESCRIPTION
    return "", ""


# ---------------------------------------------------------------------------
# 배달K 클라이언트
# ---------------------------------------------------------------------------

class DeliveryKClient:
    """배달K 공개 스토어프론트 읽기 전용 클라이언트."""

    def __init__(
        self,
        shop_id: str | None = None,
        api_base: str | None = None,
        cache_ttl: float | None = None,
        http_timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.shop_id = str(shop_id or os.getenv("DELIVERYK_SHOP_ID") or DEFAULT_SHOP_ID).strip()
        self.api_base = str(api_base or os.getenv("DELIVERYK_API_BASE") or DEFAULT_API_BASE).rstrip("/")
        ttl_env = os.getenv("CACHE_TTL_SECONDS")
        if cache_ttl is None:
            try:
                cache_ttl = float(ttl_env) if ttl_env else DEFAULT_CACHE_TTL
            except ValueError:
                cache_ttl = DEFAULT_CACHE_TTL
        self.cache_ttl = max(1.0, float(cache_ttl))
        timeout_env = os.getenv("HTTP_TIMEOUT_SECONDS")
        if http_timeout is None:
            try:
                http_timeout = float(timeout_env) if timeout_env else DEFAULT_HTTP_TIMEOUT
            except ValueError:
                http_timeout = DEFAULT_HTTP_TIMEOUT
        self.http_timeout = float(http_timeout)
        self._cache = TTLCache()
        self._http = httpx.Client(
            timeout=self.http_timeout,
            transport=transport,
            follow_redirects=True,
            headers={
                "Accept": "application/json",
                "locale": "ko",
                "User-Agent": "woori-pharmacy-claude-mcp/1.0 (DeliveryK shop read-only)",
            },
        )

    # -- 저수준 요청 (GET 전용) ---------------------------------------------

    def _request_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """DeliveryK 공개 API에 GET 요청 1회(+일시 오류 재시도 1회)."""
        url = f"{self.api_base}{path}"
        last_error: Exception | None = None
        for attempt in (1, 2):
            try:
                # 읽기 전용: GET만 사용합니다.
                response = self._http.get(url, params=params)
                if response.status_code == 429 or response.status_code >= 500:
                    last_error = DeliveryKError(f"DeliveryK HTTP {response.status_code} ({path})")
                    if attempt == 1:
                        time.sleep(0.6)
                        continue
                    raise last_error
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                raise DeliveryKError(
                    f"DeliveryK HTTP {exc.response.status_code} ({path})"
                ) from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = DeliveryKError(f"DeliveryK 연결 실패 ({path}): {exc}")
                if attempt == 1:
                    time.sleep(0.4)
                    continue
        raise last_error or DeliveryKError(f"DeliveryK 요청 실패 ({path})")

    def _cached(self, key: str, ttl: float, loader: Callable[[], Any]) -> tuple[Any, float, bool]:
        return self._cache.get_or_set(key, ttl, loader)

    # -- 매장 정보 -----------------------------------------------------------

    def get_shop_info(self) -> dict:
        """실시간 매장 상태·영업시간·공지·배달 정보."""
        simple, simple_ts, simple_cached = self._cached(
            f"shop_simple:{self.shop_id}",
            self.cache_ttl,
            lambda: self._request_json(f"/shops/{self.shop_id}/simple"),
        )
        base, base_ts, base_cached = self._cached(
            f"shop_base:{self.shop_id}",
            self.cache_ttl,
            lambda: self._request_json(f"/shops/{self.shop_id}/base"),
        )
        live = simple.get("live_state") or {}
        is_open_now = bool(live.get("is_open_now"))
        is_delivery_now = bool(live.get("is_delivery_now"))
        is_break_now = bool(live.get("is_break_now"))
        is_holiday_now = bool(live.get("is_holiday_now"))
        is_weekly_holiday_now = bool(live.get("is_weekly_holiday_now"))

        open_time = _hhmm(simple.get("sales_time_start_static"))
        close_time = _hhmm(simple.get("sales_time_end_static"))
        delivery_start = _hhmm(simple.get("delivery_time_start_static"))
        delivery_end = _hhmm(simple.get("delivery_time_end_static"))
        break_start = _hhmm(simple.get("break_time_start_static"))
        break_end = _hhmm(simple.get("break_time_end_static"))
        break_text = None
        if break_start and break_end and break_start != break_end:
            break_text = f"{break_start}~{break_end}"

        if is_holiday_now:
            summary = "오늘은 휴무일입니다"
        elif is_weekly_holiday_now:
            summary = "오늘은 정기휴무일입니다"
        elif is_break_now:
            summary = "지금은 브레이크타임입니다"
        elif is_open_now and is_delivery_now:
            summary = "지금 영업 중이고 배달 주문을 받고 있습니다"
        elif is_open_now:
            summary = "지금 영업 중이지만 배달 가능 시간은 아닙니다"
        elif open_time and close_time:
            summary = f"지금은 영업시간이 아닙니다 ({open_time}~{close_time} 영업)"
        else:
            summary = "지금은 영업시간이 아닙니다"

        calling_code = str(simple.get("calling_code") or "").strip()
        telephone = str(simple.get("telephone") or "").strip()
        phone = f"+{calling_code} {telephone}".strip() if (calling_code or telephone) else ""

        payments = []
        for code in str(simple.get("payment_methods") or "").split(","):
            code = code.strip()
            if code:
                payments.append(PAYMENT_LABELS.get(code, code))

        delivery_minutes = None
        try:
            seconds = float(simple.get("delivery_time") or 0)
            if seconds > 0:
                delivery_minutes = round(seconds / 60)
        except (TypeError, ValueError):
            delivery_minutes = None

        limit_price = vnd(simple.get("limit_price"))
        ship_price = vnd(simple.get("ship_price"))
        blackboard = (base.get("blackboard") or "").strip()

        try:
            rating = float(simple.get("rate")) if simple.get("rate") is not None else None
        except (TypeError, ValueError):
            rating = None

        return {
            "shop": {
                "id": str(simple.get("id") or self.shop_id),
                "name": simple.get("name") or "",
                "deliveryk_url": f"https://www.deliveryk.com/shops/{self.shop_id}",
                "address": simple.get("address") or "",
                "phone": phone,
                "kakaotalk_id": simple.get("kakaotalk_id") or "",
                "rating": rating,
                "likes_count": simple.get("likes_count"),
                "lat": simple.get("lat"),
                "lng": simple.get("lng"),
            },
            "status": {
                "is_open_now": is_open_now,
                "is_delivery_now": is_delivery_now,
                "is_break_now": is_break_now,
                "is_holiday_now": is_holiday_now,
                "is_weekly_holiday_now": is_weekly_holiday_now,
                "is_accepting_orders": bool(simple.get("is_order")),
                "summary": summary,
                "order_button_label": simple.get("is_order_label") or "",
                "delivery_button_label": simple.get("delivery_btn_label") or "",
                "notice": blackboard,
                "live_updated_at": _utc_to_vn_text(live.get("last_status_updated_at")),
            },
            "hours": {
                "timezone": simple.get("timezone") or "Asia/Ho_Chi_Minh",
                "open": open_time,
                "close": close_time,
                "break_time": break_text,
                "delivery_start": delivery_start,
                "delivery_end": delivery_end,
                "weekly_holiday": simple.get("weekly_holiday"),
                "is_holiday_today": bool(simple.get("is_holiday")),
                "note": "DeliveryK 매장 설정에 등록된 운영 시간 (매일 같은 시간)",
            },
            "delivery": {
                "is_delivery": bool(simple.get("is_delivery")),
                "delivery_type": base.get("delivery_type_label") or "",
                "delivery_fee_vnd": ship_price,
                "delivery_fee_text": "무료" if ship_price == 0 else price_text(ship_price),
                "min_order_vnd": limit_price,
                "min_order_text": "최소주문금액 없음" if limit_price == 0 else price_text(limit_price),
                "estimated_time_text": simple.get("delivery_time_text") or "",
                "estimated_time_minutes": delivery_minutes,
                "packing_available": bool(simple.get("can_packing")),
                "pickup_available": bool(simple.get("can_pickup")),
                "payment_methods": payments,
            },
            "notices": {
                "status_notice": blackboard,
                "order_notice": html_to_text(simple.get("menu_description")),
                "shop_description": html_to_text(simple.get("description")),
            },
            "fetched_at": epoch_to_iso(simple_ts),
            "cache_ttl_seconds": int(self.cache_ttl),
            "from_cache": bool(simple_cached and base_cached),
        }

    def _shop_status_safe(self) -> dict:
        """매장 상태만 조용히 가져온다. 실패해도 다른 도구 결과는 그대로 돌려준다."""
        try:
            return self.get_shop_info()["status"]
        except DeliveryKError as exc:
            log.warning("매장 상태 조회 실패: %s", exc)
            return {"is_open_now": None, "summary": "매장 상태를 불러오지 못했습니다"}

    # -- 카테고리 ------------------------------------------------------------

    def get_categories(self) -> dict:
        """카테고리 목록과 상품 수 (원본 API 순서 유지)."""
        categories, ts, cached = self._cached(
            f"categories:{self.shop_id}",
            self.cache_ttl,
            lambda: self._request_json(f"/shops/{self.shop_id}/product-categories-products"),
        )
        items = []
        total_products = 0
        for cat in categories or []:
            count = vnd(cat.get("products_count"))
            new_count = vnd(cat.get("new_products_count"))
            total_products += count
            items.append({
                "id": str(cat.get("id") or ""),
                "name": cat.get("name") or "",
                "grid_name": cat.get("grid_name") or "",
                "description": html_to_text(cat.get("desc")),
                "products_count": count,
                # 배달K 카테고리 화면의 [신규상품] 배지 (new_products_count > 0)
                "new_products_count": new_count,
                "has_new": new_count > 0,
                "on_sale": bool(cat.get("on_sale")),
                "is_hidden": bool(cat.get("is_hidden")),
            })
        return {
            "shop_id": self.shop_id,
            "category_count": len(items),
            "total_products": total_products,
            "note": "상품 수는 배달K 공개 메뉴 기준(숨김 상품 제외)이며, 판매중지·품절 상품도 포함된 숫자입니다.",
            "categories": items,
            "fetched_at": epoch_to_iso(ts),
            "from_cache": cached,
        }

    def _category_map(self) -> dict[str, dict]:
        data = self.get_categories()
        return {c["id"]: c for c in data["categories"]}

    def resolve_category(self, name: str) -> tuple[dict | None, list[dict]]:
        """카테고리 이름/표시명/ID 로 카테고리 1개를 찾는다. (찾은 것, 후보 목록)"""
        data = self.get_categories()
        categories = data["categories"]
        query = str(name or "").strip()
        if not query:
            return None, []
        # 1) ID 정확 일치
        for cat in categories:
            if cat["id"] == query:
                return cat, [cat]
        wanted = _normalize_name(query)
        # 2) 정확 일치 (전체 이름 또는 그리드 표시명)
        exact = [
            cat for cat in categories
            if _normalize_name(cat["name"]) == wanted or _normalize_name(cat.get("grid_name")) == wanted
        ]
        if len(exact) == 1:
            return exact[0], exact
        # 3) 부분 일치 (이름·표시명)
        partial = [
            cat for cat in categories
            if wanted in _normalize_name(cat["name"]) or wanted in _normalize_name(cat.get("grid_name"))
        ]
        if len(partial) == 1:
            return partial[0], partial
        if len(partial) > 1 and len(exact) == 0:
            # 더 잘 맞는 것: 이름이 검색어로 시작하는 항목 우선
            starts = [c for c in partial if _normalize_name(c["name"]).startswith(wanted) or _normalize_name(c.get("grid_name")).startswith(wanted)]
            if len(starts) == 1:
                return starts[0], starts
            return None, partial
        # 4) 검색어가 카테고리 이름을 포함하는 경우(예: "진통해열 소염제")
        if len(exact) > 1:
            return None, exact
        contains = [
            cat for cat in categories
            if wanted and (
                (_normalize_name(cat["name"]) and _normalize_name(cat["name"]) in wanted)
                or (_normalize_name(cat.get("grid_name")) and _normalize_name(cat.get("grid_name")) in wanted)
            )
        ]
        if len(contains) == 1:
            return contains[0], contains
        return None, (contains or [])

    # -- 상품 검색 / 목록 -----------------------------------------------------

    def _search_page(self, search_text: str | None, category_id: str | None, page: int) -> tuple[dict, float, bool]:
        params: dict[str, Any] = {"page": int(page)}
        if search_text:
            params["search_text"] = search_text
        if category_id:
            params["category_id"] = str(category_id)
        key = f"search:{self.shop_id}:{search_text or ''}:{category_id or ''}:{int(page)}"
        return self._cached(
            key,
            self.cache_ttl,
            lambda: self._request_json(f"/shops/{self.shop_id}/product-search-v2", params),
        )

    def get_product_detail(self, product_id: str) -> dict | None:
        """상품 상세(product-display-v2)에서 옵션 그룹·옵션명·추가 금액까지 파싱해 돌려준다.

        `/chat` 상품 카드의 [담기] → 옵션 선택 모달이 쓰는 데이터입니다.
        상세 API 는 PRODUCT_DETAIL_TTL(2분) 동안 캐시되어 자주 호출해도 부담이 없습니다.
        없는 상품이면 None.
        """
        pid = str(product_id or "").strip()
        if not pid:
            raise ValueError("상품 ID가 비어 있습니다.")
        try:
            detail, ts, cached = self._cached(
                f"product:{self.shop_id}:{pid}",
                PRODUCT_DETAIL_TTL,
                lambda: self._request_json(f"/product-display-v2/{pid}"),
            )
        except DeliveryKError as exc:
            # 배달K 상세 API는 없는 상품에 422(상품이 없습니다) 또는 404를 돌려준다.
            if "HTTP 404" in str(exc) or "HTTP 422" in str(exc):
                return None
            raise
        if not isinstance(detail, dict) or not detail.get("id"):
            return None
        category_name = ""
        try:
            category = self._category_map().get(str(detail.get("category_id") or ""))
            if category:
                category_name = category["name"]
        except DeliveryKError as exc:
            log.warning("상품 상세의 카테고리 이름 조회 실패 %s: %s", pid, exc)
        item = product_item(
            detail,
            category_name,
            include_options=True,
            description=html_to_text(detail.get("description")),
        )
        item["from_cache"] = bool(cached)
        item["fetched_at"] = epoch_to_iso(ts)
        return item

    def get_menu_description(self, product_id: str) -> str:
        """상품의 메뉴 설명글 전체 길이 — 전체메뉴 설명 인덱스 스캔용.

        get_product_detail 과 같은 캐시 키(`product:{shop_id}:{id}`)를 써서 이미 받아둔 상세를 재사용한다.
        설명이 없거나 상품이 없으면 빈 문자열.
        """
        pid = str(product_id or "").strip()
        if not pid:
            return ""
        try:
            detail, _ts, _cached = self._cached(
                f"product:{self.shop_id}:{pid}",
                PRODUCT_DETAIL_TTL,
                lambda: self._request_json(f"/product-display-v2/{pid}"),
            )
        except DeliveryKError as exc:
            if "HTTP 404" in str(exc) or "HTTP 422" in str(exc):
                return ""
            raise
        if not isinstance(detail, dict):
            return ""
        return html_to_text(detail.get("description"))

    def peek_cached_menu_description(self, product_id: str) -> str:
        """이미 받아 캐시에 들어 있는 상품 상세의 메뉴 설명 원문 — 네트워크 요청 없음."""
        pid = str(product_id or "").strip()
        if not pid:
            return ""
        detail = self._cache.peek(f"product:{self.shop_id}:{pid}")
        if isinstance(detail, dict):
            return html_to_text(detail.get("description"))
        return ""

    def _fetch_details(self, ids: list[str]) -> dict[str, dict | None]:
        """상품 상세(product-display-v2)를 동시에 조회해 캐시한다. 실패한 상품은 None."""
        if not ids:
            return {}

        def one(pid: str) -> tuple[str, dict | None]:
            try:
                detail, _ts, _cached = self._cached(
                    f"product:{self.shop_id}:{pid}",
                    PRODUCT_DETAIL_TTL,
                    lambda: self._request_json(f"/product-display-v2/{pid}"),
                )
                return pid, detail
            except DeliveryKError as exc:
                log.warning("상품 상세 조회 실패 %s: %s", pid, exc)
                return pid, None

        results: dict[str, dict | None] = {}
        workers = min(DETAIL_WORKERS, max(1, len(ids)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for pid, detail in pool.map(one, ids):
                results[pid] = detail
        return results

    def search_products(
        self,
        query: str,
        limit: int = 10,
        *,
        with_description: bool = True,
    ) -> dict:
        """메뉴를 키워드로 검색한다 (DeliveryK search_text)."""
        query = str(query or "").strip()
        if not query:
            raise ValueError("검색어가 비어 있습니다.")
        limit = max(1, min(int(limit or 10), 30))

        first, ts, cached = self._search_page(query, None, 1)
        total = vnd(first.get("total"))
        data = list(first.get("data") or [])
        page_size = len(data) or PAGE_SIZE_FALLBACK
        if len(data) < min(total, limit):
            pages_needed = math.ceil(min(total, limit) / page_size)
            if pages_needed > 1:
                with ThreadPoolExecutor(max_workers=min(4, pages_needed - 1)) as pool:
                    chunks = list(pool.map(lambda p: self._search_page(query, None, p)[0], range(2, pages_needed + 1)))
                for chunk in chunks:
                    data.extend(chunk.get("data") or [])

        selected = data[: min(limit, len(data))]
        cat_map = self._category_map()
        details = self._fetch_details([str(p.get("id")) for p in selected]) if with_description else {}

        items = []
        for product in selected:
            pid = str(product.get("id") or "")
            category = cat_map.get(str(product.get("category_id") or ""))
            detail = details.get(pid) if with_description else None
            description = html_to_text((detail or {}).get("description")) if detail else None
            items.append(product_item(
                product,
                category["name"] if category else "",
                include_options=True,
                description=description,
            ))

        shop_status = self._shop_status_safe()
        return {
            "shop_id": self.shop_id,
            "query": query,
            "total_matches": total,
            "returned": len(items),
            "currency": "VND",
            "shop_open_now": shop_status["is_open_now"],
            "shop_status_summary": shop_status["summary"],
            "note": (
                "status: 판매중=메뉴 노출·구매가능, 품절=재고 0, 판매중지=매장이 주문 스위치를 끔. "
                "orderable_now=true 는 지금(영업 중·주문 가능 시간) 바로 주문할 수 있다는 뜻입니다."
            ),
            "items": items,
            "fetched_at": epoch_to_iso(ts),
            "from_cache": cached,
        }

    def get_category_items(self, category_name: str, *, on_sale_only: bool = False) -> dict:
        """카테고리 이름으로 해당 카테고리의 상품 전체(가격·재고 상태 포함)를 가져온다."""
        category, candidates = self.resolve_category(category_name)
        if category is None:
            if candidates:
                return {
                    "error": f"'{category_name}' 과(와) 일치하는 카테고리가 여러 개입니다. 더 정확한 이름을 입력해 주세요.",
                    "candidates": [
                        {"id": c["id"], "name": c["name"], "grid_name": c["grid_name"], "products_count": c["products_count"]}
                        for c in candidates[:20]
                    ],
                }
            all_names = [c["name"] for c in self.get_categories()["categories"]]
            return {
                "error": f"'{category_name}' 카테고리를 찾지 못했습니다. list_categories 도구로 정확한 이름을 확인해 주세요.",
                "available_categories": all_names,
            }

        category_id = category["id"]
        first, ts, cached = self._search_page(None, category_id, 1)
        total = vnd(first.get("total"))
        data = list(first.get("data") or [])
        page_size = len(data) or PAGE_SIZE_FALLBACK
        pages = math.ceil(total / page_size) if total else 0
        if pages > 1:
            with ThreadPoolExecutor(max_workers=min(4, pages - 1)) as pool:
                chunks = list(pool.map(lambda p: self._search_page(None, category_id, p)[0], range(2, pages + 1)))
            for chunk in chunks:
                data.extend(chunk.get("data") or [])

        seen: set[str] = set()
        unique: list[dict] = []
        for product in data:
            pid = str(product.get("id") or "")
            if pid in seen:
                continue
            seen.add(pid)
            unique.append(product)
        if total:
            unique = unique[:total]

        items = [
            product_item(product, category["name"], include_options=False, description=None)
            for product in unique
        ]
        if on_sale_only:
            items = [item for item in items if item["status"] == "판매중"]

        status_counts: dict[str, int] = {"판매중": 0, "품절": 0, "판매중지": 0}
        for item in items:
            status_counts[item["status"]] = status_counts.get(item["status"], 0) + 1

        shop_status = self._shop_status_safe()
        return {
            "shop_id": self.shop_id,
            "category": {
                "id": category["id"],
                "name": category["name"],
                "grid_name": category["grid_name"],
                "description": category["description"],
                "products_count": category["products_count"],
            },
            "total_in_category": total,
            "returned": len(items),
            "status_counts": status_counts,
            "currency": "VND",
            "shop_open_now": shop_status["is_open_now"],
            "shop_status_summary": shop_status["summary"],
            "items": items,
            "fetched_at": epoch_to_iso(ts),
            "from_cache": cached,
        }

    # -- 품절 / 판매중지 ------------------------------------------------------

    def get_all_products(self) -> tuple[dict, float, bool]:
        """공개 메뉴 전체(숨김 제외)를 페이지네이션으로 모아 스냅샷을 만든다 (45초 캐시)."""
        def load() -> dict:
            first = self._request_json(f"/shops/{self.shop_id}/product-search-v2", {"page": 1})
            total = vnd(first.get("total"))
            data = list(first.get("data") or [])
            page_size = len(data) or PAGE_SIZE_FALLBACK
            pages = math.ceil(total / page_size) if total else 0
            if pages > 1:
                def fetch(page: int) -> list[dict]:
                    payload = self._request_json(
                        f"/shops/{self.shop_id}/product-search-v2", {"page": page}
                    )
                    return list(payload.get("data") or [])

                with ThreadPoolExecutor(max_workers=SNAPSHOT_WORKERS) as pool:
                    for chunk in pool.map(fetch, range(2, pages + 1)):
                        data.extend(chunk)
            seen: set[str] = set()
            unique: list[dict] = []
            for product in data:
                pid = str(product.get("id") or "")
                if pid in seen:
                    continue
                seen.add(pid)
                unique.append(product)
            return {"products": unique, "total": total}

        return self._cached(f"snapshot:{self.shop_id}", self.cache_ttl, load)

    def get_sold_out_items(self) -> dict:
        """지금 품절(재고 0)이거나 판매중지된 상품 목록."""
        snapshot, ts, cached = self.get_all_products()
        products = snapshot.get("products") or []
        cat_map = self._category_map()
        shop_status = self._shop_status_safe()

        sold_out: list[dict] = []
        paused: list[dict] = []
        for product in products:
            status = derive_status(product)
            category = cat_map.get(str(product.get("category_id") or ""))
            category_name = category["name"] if category else ""
            if status == "품절":
                item = product_item(product, category_name, include_options=False, description=None)
                sold_out.append(item)
            elif status == "판매중지":
                paused.append(product_item(product, category_name, include_options=False, description=None))

        sold_out.sort(key=lambda x: (x["category_name"], x["name"]))
        paused.sort(key=lambda x: (x["category_name"], x["name"]))

        return {
            "shop_id": self.shop_id,
            "shop_open_now": shop_status["is_open_now"],
            "shop_status_summary": shop_status["summary"],
            "scanned_products": len(products),
            "sold_out_count": len(sold_out),
            "sold_out": sold_out,
            "paused_count": len(paused),
            "paused": paused,
            "summary": f"품절(재고 0) {len(sold_out)}개, 판매중지 {len(paused)}개 (공개 메뉴 {len(products)}개 중)",
            "note": (
                "품절 = 메뉴에는 보이지만 재고가 0이라 주문할 수 없는 상품. "
                "판매중지 = 매장이 메뉴 주문 스위치를 꺼 둔 상품. "
                "숨김 상품은 배달K 공개 API에 나오지 않아 집계에서 빠집니다."
            ),
            "fetched_at": epoch_to_iso(ts),
            "from_cache": cached,
        }
