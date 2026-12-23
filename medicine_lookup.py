# -*- coding: utf-8 -*-
"""배달K 실시간 메뉴 기준 약 이름 조회 (Anthropic Claude API 미호출 · 크레딧 0).

손님용 `/chat` 에서 전역 AI 자동 답변 OFF(`ai_auto_reply_enabled=False`) 상태일 때,
손님이 "타이레놀"·"타이레놀 있나요?"·"졸피뎀 있어요?"·"없는신약정"처럼 **약 이름**을 물으면
배달K 공개 메뉴(실시간 · 짧은 TTL 캐시)를 기준으로

- 배달K 메뉴에 있는 약 → 해당 약이 실제로 들어 있는 배달K 카테고리 위치 안내
    · 1개:  "전체메뉴에 카테고리 {카테고리명} 클릭하시면 해당 약 및 가격 확인 가능합니다."
    · 2개+: "전체메뉴에 아래 카테고리 클릭하시면 해당 약 및 가격 확인 가능합니다." + "• {카테고리명}" 목록
- 배달K 메뉴에 없는 약 → "해당 약은 저희 약국에 없습니다."

처럼 바로 답한다. Claude API 는 전혀 호출하지 않는다.

반대로 아래 같은 일반 문의는 약 이름 조회 대상이 아니므로 `lookup_medicine_message` 가
None 을 돌려주고, `/api/chat` 의 기존 직원 답변 대기(`staff_reply_off`) 경로로 넘어간다.
- 인사·감사, 주문·결제·배달·계좌·취소·환불·주소·포장·주차 등 서비스 문의
- 증상 설명("머리가 아파요", "열이 나요" 등)
- 일반 명사("감기약", "두통약", "수면제", "영양제", "안약", "연고" 등)
- 사진 첨부(호출부에서 제외), 빠른질문(호출부에서 별도 처리), 직원 연결 요청
"""

from __future__ import annotations

import logging
import re
from typing import Any

import ai_chat

log = logging.getLogger("woori.medicine_lookup")

# 결과 안내 문구 (사용자 요청 문구 그대로)
MEDICINE_FOUND_SINGLE_TEMPLATE = "전체메뉴에 카테고리 {category} 클릭하시면 해당 약 및 가격 확인 가능합니다."
MEDICINE_FOUND_MULTI_HEADER = "전체메뉴에 아래 카테고리 클릭하시면 해당 약 및 가격 확인 가능합니다."
MEDICINE_NOT_FOUND_MESSAGE = "해당 약은 저희 약국에 없습니다."

CODE_FOUND = "medicine_lookup_found"
CODE_NOT_FOUND = "medicine_lookup_not_found"

# 배달K 상품 검색은 토큰 퍼지 매칭이라 관련 없는 상품도 섞여 온다.
# 넉넉히 받아서 상품명에 검색어가 실제로 들어간 것만 골라 쓴다. (최대 30, search_products 상한)
SEARCH_LIMIT = 30
MAX_QUERY_LENGTH = 30
MAX_QUERY_TOKENS = 5

# ---------------------------------------------------------------------------
# 질문 어미·요청 표현 정리
# ---------------------------------------------------------------------------

# 상품 문의(유무·재고·가격) 표현 — 검색어에서 떼어 내고 "상품 문의 표현이 있었다"로 기록한다.
_MARKER_TOKENS = (
    "구할수있나요", "구할수있어요", "구할수있을까요", "구할수있습니까", "구할수있나", "구할수있는지",
    "있을까요", "있습니까", "있나요", "있어요", "있는지", "있나", "있어", "있니", "있을까", "있음", "있어서",
    "파나요", "팔아요", "파세요", "파는지", "팝니까", "팔아",
    "판매하나요", "판매해요", "판매하나", "판매하는지", "판매중", "판매",
    "취급하나요", "취급해요", "취급하나", "취급하는지", "취급",
    "구비되어있나요", "구비하고있나요", "구비되어", "구비",
    "얼마인가요", "얼마예요", "얼마에요", "얼마죠", "얼마인지", "얼마",
    "가격알려주세요", "가격알려줘", "가격",
    "알려주세요", "알려줘", "알려주실수있나요", "알려",
    "찾아요", "찾고있어요", "찾고있음", "찾아",
    "보유", "재고", "유무", "여부",
)
_MARKER_TOKENS_SORTED = tuple(sorted(set(_MARKER_TOKENS), key=len, reverse=True))

# 질문은 아니지만 붙여 쓰는 요청·구어 표현 (질문 표시로는 치지 않는다)
_SOFT_SUFFIXES = (
    "주세요", "주실수있나요", "주시겠어요", "원해요", "원해", "부탁드려요", "부탁해요", "부탁해", "줘",
    "해요", "해줘", "하나요", "한가요", "인데요", "이에요", "예요", "이요", "입니다", "인가요",
    "은요", "는요", "일까요", "일까",
)
_SOFT_SUFFIXES_SORTED = tuple(sorted(set(_SOFT_SUFFIXES), key=len, reverse=True))

# 검색어 앞뒤에 붙는 군더더기 (토큰 단위로만 제거한다 — 제품명 가운데 글자는 건드리지 않는다)
_FILLER_WORDS = (
    "혹시", "혹시나", "저기", "저기요", "여기", "여기요", "거기", "거기요",
    "근데", "그런데", "그거", "이거", "저거", "그", "이", "저",
    "우리", "저희", "약국", "약국에", "약국은", "약국에서", "지금", "빨리",
    "좀", "하나", "한개", "한박스", "제가", "나", "문의", "질문",
    "대해", "대해서", "관해서", "관해", "있는데", "있는데요", "이거요", "그거요", "저거요",
    # 동사·구어 토막 (예: '타이레놀 구할 수 있나요' → '타이레놀')
    "구할", "구해", "구입", "구입할", "사려", "사고", "살", "수", "파실", "파는", "있는", "있을",
    "취급하는", "판매하는", "구비된", "구비되어", "찾는", "가져", "갖고",
)

# 토큰 끝에 붙은 조사 (2글자 이상 남을 때만 제거 — '타이레놀이' → '타이레놀')
_TRAILING_PARTICLES = ("은", "는", "이", "가", "을", "를", "도", "의")

# 제형 접미사 — "없는신약정"처럼 질문 어미 없이 제형으로 끝나는 약 이름 판별 + 접미사 떼고 재검색용
_DOSAGE_FORM_SUFFIXES = (
    "플라스타", "점안액", "스프레이", "트로키", "드로키", "캡슐", "시럽", "연고", "크림",
    "안약", "필름", "과립", "패치", "겔", "액", "산", "환", "정", "포",
)
_DOSAGE_FORM_SUFFIXES_SORTED = tuple(sorted(set(_DOSAGE_FORM_SUFFIXES), key=len, reverse=True))

# 약 이름 조회로 보지 않는 단어들 — 일반 문의·증상·서비스·비약품 단어가 들어 있으면 직원 대기로 넘긴다.
_NON_MEDICINE_WORDS = (
    # 인사·감사
    "안녕", "하이", "헬로", "감사", "고맙", "고마워", "수고", "반가", "잘가", "바이",
    # 주문·결제·배달·계좌·취소·환불·주소
    "입금", "계좌", "도착", "배달", "배송", "주문", "취소", "환불", "교환", "주소", "변경", "바꿀", "바꿔",
    "영수증", "결제", "카드", "현금", "할인", "포장", "봉투", "쇼핑백", "주차", "최소주문", "배달비", "배달료",
    # 사람·서비스·매장
    "직원", "약사", "상담", "예약", "오토바이", "기사", "위치", "지도", "전화", "번호", "연락",
    "시간", "휴무", "영업", "문의", "질문", "답변", "응답", "사진", "가능", "되나요", "돼요", "되요", "될까",
    "조제", "병원", "진료", "처방", "클리닉",
    # 기타 구어
    "실례", "여보세요", "잠시만", "잠깐", "언제", "어떻게", "얼마나", "오늘", "내일", "오후", "오전",
)

# 증상·질환 단어 (ai_chat.is_symptom_or_condition_query 와 별도로 한 번 더 막는다)
_SYMPTOM_WORDS = (
    "두통", "머리아", "머리가아", "아파요", "아파서", "아프", "아픈", "통증",
    "열이나", "열나", "고열", "발열", "오한", "몸살",
    "기침", "콧물", "코막", "가래", "재채기", "목아", "목이아", "인후", "편도",
    "설사", "변비", "복통", "배아", "배가아", "속쓰", "소화", "구토", "메스꺼", "체했", "더부룩",
    "어지러", "현기증", "불면", "수면장애", "피곤", "피로", "멀미", "숙취",
    "두드러기", "알레르기", "알러지", "가려", "가렵", "발진", "여드름", "습진", "무좀", "상처", "화상",
    "건조", "충혈", "다래끼", "결막염", "눈병", "눈이불편", "눈안이",
    "잇몸", "구내염", "혓바늘", "입병", "종양", "염증", "붓기", "부었",
    "근육통", "관절", "생리통", "치통", "요도", "방광", "질염", "증상",
)

# 질문 의도 단어 — 추천·설명·비교를 묻는 질문은 약 이름 조회 대상이 아니다.
_INTENT_WORDS = (
    "뭐", "무엇", "어떤", "무슨", "추천", "어때", "좋은", "뭐가", "뭔가", "어느", "제일", "가장",
    "비슷", "대신", "효과", "부작용", "복용", "먹는", "바르는", "뿌리는", "차이", "비교",
)

# 배달K 에 없으면 "없습니다"로 단정해도 되는, 알려진 미보유 약 이름(예시 목록).
# ⚠️ 이 목록은 '발견'을 덮지 않는다 — 배달K 에 실제로 있으면 항상 카테고리 안내가 우선한다.
# (예: 아스피린·비아그라·시알리스는 현재 배달K 에 등록돼 있다)
_KNOWN_UNAVAILABLE_NAMES = (
    "졸피뎀", "스틸녹스", "임노반", "아타라스", "멜라토닌",
    "아스피린", "로아큐탄", "프로페시아", "비아그라", "시알리스",
)


def _compact(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _normalize_name(name: Any) -> str:
    """상품명·검색어 비교용 정규화 — 영문 소문자, 한글·숫자만 남긴다(띄어쓰기·기호 무시)."""
    return re.sub(r"[^0-9a-z가-힣]+", "", str(name or "").lower())


def _clean_tokens(raw: str) -> tuple[list[str], bool]:
    """메시지에서 약 이름 토큰과 '상품 문의 표현이 있었는지'를 뽑는다."""
    spaced = re.sub(r"[^0-9a-z가-힣]+", " ", raw.lower())
    tokens: list[str] = []
    has_marker = False
    for token in spaced.split():
        if token in _FILLER_WORDS:
            continue
        tok = token
        changed = True
        while tok and changed:
            changed = False
            for marker in _MARKER_TOKENS_SORTED:
                if tok == marker:
                    tok = ""
                    has_marker = True
                    changed = True
                    break
                if tok.endswith(marker):
                    tok = tok[: -len(marker)]
                    has_marker = True
                    changed = True
                    break
            if changed:
                continue
            for suffix in _SOFT_SUFFIXES_SORTED:
                if tok == suffix:
                    tok = ""
                    changed = True
                    break
                if tok.endswith(suffix):
                    tok = tok[: -len(suffix)]
                    changed = True
                    break
        if not tok or tok in _FILLER_WORDS:
            continue
        for particle in _TRAILING_PARTICLES:
            if len(tok) >= 3 and tok.endswith(particle) and len(tok) - len(particle) >= 2:
                tok = tok[: -len(particle)]
                break
        if not tok or tok in _FILLER_WORDS:
            continue
        tokens.append(tok)
    return tokens, has_marker


def _is_excluded_message(raw: str) -> bool:
    """약 이름 조회로 처리하면 안 되는 메시지(인사·주문·배달·증상·직원 연결 등)."""
    compact_raw = _compact(raw)
    if not compact_raw:
        return True
    # 직원 연결·배달비·조제약·병원 추천·만 3세 미만 안내는 기존 규칙이 우선
    if ai_chat.is_pharmacist_connect_request(raw):
        return True
    if ai_chat.is_delivery_fee_question(raw):
        return True
    if ai_chat.is_compounded_request(raw):
        return True
    if ai_chat.is_hospital_recommendation_question(raw):
        return True
    # 아이 관련 문의는 기존 나이 확인·어린이 규칙으로 보낸다
    if ai_chat.mentions_child_keyword(raw) or ai_chat.has_child_age(raw):
        return True
    if ai_chat.is_under3_child_inquiry(raw):
        return True
    # 증상·질환 설명
    if ai_chat.is_symptom_or_condition_query(raw):
        return True
    if any(word in compact_raw for word in _SYMPTOM_WORDS):
        return True
    return False


def parse_medicine_query(text: Any) -> dict | None:
    """메시지가 '약 이름 조회'인지 판별해 검색 정보를 돌려준다. 대상이 아니면 None.

    반환: {
        "raw": 원문, "tokens": 정리된 검색 토큰, "query": " ".join(tokens),
        "compact": 띄어쓰기 없는 검색어, "has_marker": 상품 문의 표현 여부,
        "base_tokens": 제형 접미사를 뗀 토큰, "base_query": ..., "base_compact": ...,
        "dosage_suffix": 뗀 제형 접미사 (없으면 ""),
    }
    """
    raw = str(text or "").strip()
    if not raw or _is_excluded_message(raw):
        return None
    tokens, has_marker = _clean_tokens(raw)
    if not tokens:
        return None
    query = " ".join(tokens)
    compact = "".join(tokens)
    if len(compact) < 2 or len(compact) > MAX_QUERY_LENGTH or len(tokens) > MAX_QUERY_TOKENS:
        return None
    if not re.search(r"[a-z가-힣]", compact):  # 숫자만으로 된 질의는 제외
        return None
    if any(word in compact for word in _NON_MEDICINE_WORDS):
        return None
    if any(word in compact for word in _INTENT_WORDS):
        return None
    # '감기약'·'수면제'·'영양제'·'안약'·'연고'·'인공눈물' 같은 일반 명사는 특정 약 이름이 아니다
    if ai_chat.is_generic_medicine_noun(compact):
        return None

    base_tokens, suffix = _split_dosage_suffix(tokens)
    return {
        "raw": raw,
        "tokens": tokens,
        "query": query,
        "compact": compact,
        "has_marker": bool(has_marker),
        "base_tokens": base_tokens,
        "base_query": " ".join(base_tokens),
        "base_compact": "".join(base_tokens),
        "dosage_suffix": suffix,
    }


def _split_dosage_suffix(tokens: list[str]) -> tuple[list[str], str]:
    """'타이레놀정' → (['타이레놀'], '정'), '타이레놀 시럽' → (['타이레놀'], '시럽')."""
    if not tokens:
        return list(tokens), ""
    compact = "".join(tokens)
    for suffix in _DOSAGE_FORM_SUFFIXES_SORTED:
        if not compact.endswith(suffix):
            continue
        if len(compact) - len(suffix) < 2:
            continue  # '부산'·'계산'처럼 접미사 앞이 한 글자면 약 이름이 아니다
        base_tokens = list(tokens)
        remain = len(suffix)
        while remain > 0 and base_tokens:
            last = base_tokens[-1]
            if len(last) <= remain:
                remain -= len(last)
                base_tokens.pop()
            else:
                base_tokens[-1] = last[: len(last) - remain]
                remain = 0
        if "".join(base_tokens):
            return base_tokens, suffix
    return list(tokens), ""


def _search_items(dk_client: Any, query: str) -> list[dict]:
    """배달K 공개 메뉴 검색(짧은 TTL 캐시) — 상품 설명 상세 호출은 생략한다."""
    result = dk_client.search_products(query, limit=SEARCH_LIMIT, with_description=False)
    items = result.get("items") if isinstance(result, dict) else None
    return [item for item in (items or []) if isinstance(item, dict) and item.get("name")]


def _match_products(items: list[dict], tokens: list[str]) -> list[dict]:
    """배달K 검색 결과 중 상품명에 검색어가 실제로 들어간 상품만 고른다.

    - 띄어쓰기·기호를 무시하고 검색어 전체가 상품명에 들어 있거나(예: '타이레놀' ↔ '타이레놀 500mg'),
    - 토큰이 여러 개면 모든 토큰이 상품명에 들어 있으면(순서 무관) 일치로 본다.
    """
    compact = _normalize_name("".join(tokens))
    norm_tokens = [_normalize_name(t) for t in tokens]
    norm_tokens = [t for t in norm_tokens if t]
    if not compact:
        return []
    matched: list[dict] = []
    for item in items:
        name_norm = _normalize_name(item.get("name"))
        if not name_norm:
            continue
        if compact in name_norm:
            matched.append(item)
        elif len(norm_tokens) > 1 and all(t in name_norm for t in norm_tokens):
            matched.append(item)
    return matched


def _ordered_categories(matched: list[dict]) -> list[str]:
    """일치 상품이 많은 카테고리 우선, 같으면 검색 결과에 먼저 나온 순서(중복 제거)."""
    counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    for index, item in enumerate(matched):
        category = str(item.get("category_name") or "").strip()
        if not category:
            continue
        counts[category] = counts.get(category, 0) + 1
        first_seen.setdefault(category, index)
    return sorted(counts, key=lambda name: (-counts[name], first_seen[name]))


def build_found_reply(categories: list[str]) -> str:
    """배달K 카테고리 위치 안내 문구."""
    if len(categories) == 1:
        return MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=categories[0])
    return "\n".join([MEDICINE_FOUND_MULTI_HEADER] + [f"• {name}" for name in categories])


def _is_category_question(categories: list[str], compact_query: str) -> bool:
    """'진통해열/소염제 있어요?'처럼 카테고리 이름 자체를 물은 것은 약 이름 조회가 아니다."""
    if not compact_query:
        return False
    for category in categories:
        normalized = _normalize_name(category)
        if normalized and (compact_query in normalized or normalized in compact_query):
            return True
    return False


def lookup_medicine_message(text: Any, dk_client: Any) -> dict | None:
    """약 이름 조회 — 배달K 실시간 메뉴 기준 카테고리 안내 또는 미보유 안내.

    약 이름 조회 대상이 아니면 None (호출부가 기존 직원 답변 대기로 넘긴다).
    배달K 조회 오류(DeliveryKError 등)는 호출부에서 잡아 직원 답변 대기로 처리한다.
    """
    parsed = parse_medicine_query(text)
    if parsed is None:
        return None
    compact = parsed["compact"]
    tokens = parsed["tokens"]

    matched = _match_products(_search_items(dk_client, parsed["query"]), tokens)

    # '타이레놀정'·'타이레놀 시럽'처럼 제형 접미사가 붙어 검색이 안 되면 접미사를 떼고 한 번 더 찾는다.
    if not matched and parsed["dosage_suffix"] and parsed["base_query"]:
        matched = _match_products(_search_items(dk_client, parsed["base_query"]), parsed["base_tokens"])

    categories = _ordered_categories(matched)
    if categories and _is_category_question(categories, compact):
        return None  # 카테고리 자체를 물은 질문은 직원 답변 대기로
    if categories:
        return {
            "found": True,
            "code": CODE_FOUND,
            "reply": build_found_reply(categories),
            "categories": categories,
            "matched_products": [str(item.get("name") or "") for item in matched],
            "query": parsed["query"],
        }

    # 배달K 에서 찾지 못했다 — 미보유로 단정해도 되는 경우에만 '없습니다'로 답한다.
    #  1) 상품 문의 표현(있나요/있어요/파나요/취급/재고/가격/얼마 등)이 있는 경우
    #  2) 제형 접미사로 끝나는 약 이름(예: '없는신약정')
    #  3) 알려진 미보유 약 이름(졸피뎀 등)
    # 그 밖의 짧은 단어는 직원 답변 대기로 넘긴다 (오탐 방지).
    known_unavailable = any(name in compact for name in _KNOWN_UNAVAILABLE_NAMES)
    if parsed["has_marker"] or parsed["dosage_suffix"] or known_unavailable:
        return {
            "found": False,
            "code": CODE_NOT_FOUND,
            "reply": MEDICINE_NOT_FOUND_MESSAGE,
            "categories": [],
            "matched_products": [],
            "query": parsed["query"],
        }
    return None
