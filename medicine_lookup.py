# -*- coding: utf-8 -*-
"""배달K 실시간 메뉴 기준 약 이름 조회 (Anthropic Claude API 미호출 · 크레딧 0).

손님용 `/chat` 에서 전역 AI 자동 답변 OFF(`ai_auto_reply_enabled=False`) 상태일 때,
손님이 "타이레놀"·"타이레놀 있나요?"·"졸피뎀 있어요?"·"없는신약정"처럼 **약 이름**을 물으면
배달K 공개 메뉴(실시간 · 짧은 TTL 캐시)를 기준으로

- 배달K 메뉴에 있는 약 → 해당 약이 실제로 들어 있는 배달K 카테고리 위치와 그 안의 약 이름 안내
    · 1개 카테고리에 1개 상품: "전체메뉴에 카테고리 {카테고리명} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    · 2개 이상 상품(또는 2개+ 카테고리):
      "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
      + "• {카테고리명}: 약1, 약2" 목록
      · 예) '타이레놀' → "• 진통해열/소염제: 타이레놀 500mg, 타이레놀 우먼스, 타이레놀 이알"
             "• 종합감기약/에키나포스(감기증상치료제): 타이레놀 콜드 에스정"
- 성분·계열 동의어(예: 이부펜·부르펜·부루펜·이부프로펜·ibuprofen) → "이부프로펜 계열" 약으로 묶어
  배달K 실시간 검색 결과 중 실제 그 성분인 상품만 카테고리별로 안내
    · "전체메뉴에 아래 카테고리 클릭하시면 이부프로펜 계열 약 및 가격 확인 가능합니다."
      + "• {카테고리명}: 약1, 약2" 목록
- 덱시부프로펜 계열 동의어(덱시부프로펜·덱시부프펜·덱시부펜·덱시펜·맥시부·dexibuprofen,
  '이지엔 프로'·'탁센덱시'·'맥시부키즈' 같은 단일 제품명 포함) → 성인/어린이로 나눠 안내
    · "전체메뉴에 아래 카테고리 클릭하시면 덱시부프로펜 계열 약 및 가격 확인 가능합니다."
      + "• 성인 (진통해열/소염제): 이지엔 6 프로, 탁센 덱시연질캡슐"
      + "• 어린이 (어린이 일반의약품/어린이 제품): 맥시부 키즈"
- 나프록센 계열 동의어(나프록센·탁센나프록센·naproxen) → 다른 성분 탁센(이부프로펜·덱시부프로펜)은 빼고 안내
    · "전체메뉴에 아래 카테고리 클릭하시면 나프록센 계열 약 및 가격 확인 가능합니다."
      + "• 성인 (진통해열/소염제): 탁센 나프록센"
- 알러지약 문의(알러지약·알레르기약·알러지·알레르기, 단일 제품명 시로제노·지르텍 포함) → 시로제노·지르텍을 카테고리별로 안내
    · "전체메뉴에 아래 카테고리 클릭하시면 알러지 약 및 가격 확인 가능합니다."
      + "• {카테고리명}: 시로제노, 지르텍 10mg, 한국 지르텍 정" 등
- 코감기 키워드 문의(콧물·콧물약·코막힘·코막힘약·재채기·재채기약·코감기·코감기약, 띄어쓰기 무시)
  → 설명글 전체 스캔(종합감기약·기침,가래 목 감기약 등)으로 넘기지 않고
    배달K '코감기약/알러지비염/알러지약/코세척제' 카테고리 1개만 안내
    · "전체메뉴에 카테고리 코감기약/알러지비염/알러지약/코세척제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    · '콧물이 계속 나고 머리가 아파요' 같은 문장형 증상 설명은 기존 직원 대기로 보낸다
- 위통·복통 키워드 문의(위통·복통·위경련·설사·위통약·복통약, '위통, 복통' 같은 짧은 조합, '위통증'·'위 통증'·'위장 통증' 포함)
  → 배달K '설사 지사제/위경련 및 복통약' 카테고리 1개만 안내
    · "전체메뉴에 카테고리 설사 지사제/위경련 및 복통약 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    · '위통이 너무 심해서 피가 나요' 같은 문장형 증상 설명은 기존 직원 대기로 보낸다
- 짧은 자연어 증상 문장('위가 아파요'·'명치쪽이 아파요'·'목이 칼칼해요'·'속이 쓰려요'·'소화가 안돼요'·
  '머리가 아파요'·'콧물이 나요'·'몸살' 등) → 증상별 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
    · '목이 아파요'는 '기침,가래 목 감기약', '위가/명치/배가 아파요'는 '설사 지사제/위경련 및 복통약',
      '머리가 아파요'·'열이 나요'는 '진통해열/소염제'
    · 입력 전체가 짧은 단일 증상 표현일 때만 매칭 — '위가 쪼이듯이 아픈가요?'·'콧물이 계속 나고 머리가 아파요'는 직원 대기
- 위염·속쓰림·소화불량 키워드 문의(위염·위염증상·위염약·역류성식도염·속쓰림·속쓰림약·소화불량·복부팽만·체함·체했을때·구역·구토, 짧은 조합 포함)
  → 배달K '제산제/역류성식도염/소화제' 카테고리 1개만 안내
    · "전체메뉴에 카테고리 제산제/역류성식도염/소화제 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
    · '위염이 있어서 약 먹는데 어떤 게 좋을까요?' 같은 문장형 복합 상담은 기존 직원 대기로 보낸다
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

import difflib
import logging
import re
import threading
import time
from typing import Any

import ai_chat

log = logging.getLogger("woori.medicine_lookup")

# 결과 안내 문구 (사용자 요청 문구 그대로)
MEDICINE_FOUND_SINGLE_TEMPLATE = "전체메뉴에 카테고리 {category} 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
MEDICINE_FOUND_MULTI_HEADER = "전체메뉴에 아래 카테고리 클릭하시면 해당 증상/약 및 가격 확인이 가능합니다."
MEDICINE_FOUND_FAMILY_HEADER = "전체메뉴에 아래 카테고리 클릭하시면 {family} 약 및 가격 확인 가능합니다."
MEDICINE_NOT_FOUND_MESSAGE = "해당 약은 저희 약국에 없습니다."
# 💊 독감약·코로나약(치료제·처방약) — 우리 약국 미보유·병원 처방 안내 (2026-12-29 연욱님 요청 문구)
#   "키트가 아니라 독감약 있냐고 물어보면 해당약은 저희약국에 없습니다 병원에서 처방 받으세요"
PRESCRIPTION_REQUIRED_MESSAGE = "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."
# 조제약·제조약 문의 — 배달K '증상별15세이상성인조제약' 카테고리 안내 (2026-12-23 사장님 요청 문구)
COMPOUNDED_GUIDE_TEMPLATE = "전체메뉴에 카테고리 {category}에서 보시고 해당 증상 조제약으로 주문하시면 됩니다."
COMPOUNDED_CATEGORY_FALLBACK = "증상별15세이상성인조제약"
COMPOUNDED_CHILD_CATEGORY_FALLBACK = "어린이조제약"
# 코감기(콧물·코막힘·재채기) 키워드 문의 — 배달K '코감기약/알러지비염/알러지약/코세척제' 카테고리 1개만 안내 (2026-12-23 사장님 요청)
NOSE_COLD_CATEGORY_FALLBACK = "코감기약/알러지비염/알러지약/코세척제"
# '~약'을 뗀 기본 키워드 — '콧물'·'콧물약'·'코막힘 약'·'재채기약'·'코감기' 모두 이 카테고리로
_NOSE_COLD_KEYWORD_BASES = ("콧물", "코막힘", "재채기", "코감기")

# 💊 위통·복통 키워드 문의 — 배달K '설사 지사제/위경련 및 복통약' 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
#   "위통,복통은 카테고리 설사지사제/위경련 및 복통약 추천해줘"
STOMACH_PAIN_CATEGORY_FALLBACK = "설사 지사제/위경련 및 복통약"
# '~약'을 뗀 기본 키워드 — '위통'·'위통약'·'복통'·'복통약'·'위경련'·'설사' 모두 이 카테고리로
_STOMACH_PAIN_KEYWORD_BASES = ("위통", "복통", "위경련", "설사")
# 띄어쓰기 무시한 표기 — '위통증'·'위 통증'·'위장 통증'도 위통·복통 카테고리로 (2026-12-23 연욱님 신고)
#   '위통증'이 위염 카테고리 설명글의 '위통' 조각에 역포함(chunk in term)으로 먼저 걸리던 오분류 수정
_STOMACH_PAIN_COMPACT_PHRASES = ("위통증", "위통증상", "위장통증", "위장통증상")

# 진통해열/소염제 — '머리가 아파요'·'열이 나요'·'생리통'·'치통' 같은 짧은 증상 문장 (2026-12-23 연욱님 요청)
PAIN_FEVER_CATEGORY_FALLBACK = "진통해열/소염제"

# 🔥 위염·속쓰림·소화불량 키워드 문의 — 배달K '제산제/역류성식도염/소화제' 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
#   "위염증상은 카테고리 제산제/역류성식도염/소화제 추천해줘"
STOMACH_INFLAMMATION_CATEGORY_FALLBACK = "제산제/역류성식도염/소화제"
# 끝의 '약'·'증상'을 떼고 본다 — '위염'·'위염증상'·'위염 증상'·'위염약'·'속쓰림약' 모두 이 카테고리로
_STOMACH_INFLAMMATION_KEYWORD_BASES = (
    "위염", "역류성식도염", "속쓰림", "소화불량", "복부팽만", "체함", "체했을때", "구역", "구토",
)

# 🤧 복합 감기 증상 → 카테고리 1개만 안내 (2026-12-23 연욱님 요청)
#   "콧물,기침,목아픔이면 전체메뉴에서 카테고리 종합감기약으로 추천해야지"
#   "기침,가래,목아픔이면 카테고리 목감기코너로 추천해주고"
#   - 서로 다른 2개 이상 증상 그룹(코+목/기침, 코+전신/발열, 목/기침+전신/발열) → 종합감기약
#   - 목·기침 그룹만 2개 이상(기침,가래,목아픔 등) → 기침,가래 목 감기약
#   - 코 그룹만(콧물, 코막힘, 재채기) → 기존 코감기 규칙 그대로
COMPREHENSIVE_COLD_CATEGORY_FALLBACK = "종합감기약/에키나포스(감기증상치료제)"
THROAT_COUGH_CATEGORY_FALLBACK = "기침,가래 목 감기약"
# 🤧 몸살·두통은 증상 카테고리 두 곳을 함께 안내한다 (2026-12-23 연욱님 요청)
#   "몸살, 두통 진통해열/소염제 카테고리도 같이 추천해줘야지"
#   몸살·몸살약·몸살이 나요·몸살, 두통·두통, 몸살 → 종합감기약 + 진통해열/소염제
#   두통·두통약 단독 → 진통해열/소염제 1개
_MOMSAL_HEADACHE_CORE_KEYWORDS = ("몸살", "두통")
COLD_SYMPTOM_GROUP_KEYWORDS = (
    ("nose", ("콧물", "코막힘", "재채기", "코감기")),
    ("throat", ("기침", "가래", "목아픔", "목아파", "목감기", "목통증", "목통", "인후통")),
    ("systemic", ("열", "발열", "몸살", "오한", "으슬", "두통", "근육통", "감기몸살")),
)
NOSE_SYMPTOM_KEYWORDS = COLD_SYMPTOM_GROUP_KEYWORDS[0][1]
# 카테고리명('기침,가래 목 감기약')에 글자 그대로는 없어 단독 입력이 카테고리명 매칭에 안 걸리는 목 증상 키워드
_THROAT_ONLY_KEYWORDS = ("목아픔", "목아파", "목통증", "목통", "인후통")

CODE_FOUND = "medicine_lookup_found"
CODE_NOT_FOUND = "medicine_lookup_not_found"
# 오타 유사 약명 제안 — '테라프루 있나요?' → "혹시 테라플루 말씀하시나요?"
CODE_DID_YOU_MEAN = "medicine_lookup_did_you_mean"
# 오타 제안 후속 응답 — '네' 확인 / '아니요' 거절 (server.py · /api/chat)
CODE_TYPO_CONFIRMED = "medicine_typo_confirmed"
CODE_TYPO_REJECTED = "medicine_typo_rejected"

# 한글 자모 분해(초성·중성·종성) — 오타 유사도 비교용 (예: 테라프루 ↔ 테라플루 ≈ 0.94)
_HANGUL_JAMO_BASE = 0xAC00
_HANGUL_JAMO_LAST = 0xD7A3
_HANGUL_CHOSEONG = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_HANGUL_JUNGSEONG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_HANGUL_JONGSEONG = (
    "", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ",
    "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ",
)
# 오타 유사도 임계값 — 2글자는 조금 더 엄격하게, 3글자 이상은 0.72 이상
SUGGESTION_MIN_LENGTH = 2
SUGGESTION_THRESHOLD_SHORT = 0.75   # 2글자
SUGGESTION_THRESHOLD_DEFAULT = 0.72  # 3글자 이상
SUGGESTION_MAX_CANDIDATES = 2
SUGGESTION_SCORE_GAP = 0.05          # 1순위와 차이가 이 이내인 후보만 함께 보여준다
# 질문 표현 없이 단어 하나만 보낸 대화 표현('좋아요'·'배고파요' 등)은 오타 약명 제안에서 뺀다.
_BARE_TYPO_SKIP_ENDINGS = ("요", "다", "까", "죠", "네")

# 접두(앞부분) 오타 비교 — 붙여 쓴 합성 상품명의 앞부분만 짧게 친 경우
#   ('헤머'↔'해머캔디', '타이레'↔'타이레놀', '케토'↔'케토톱')를 잡는다.
#   전체 이름끼리 자모 유사도만 보면 '헤머'(ㅎㅔㅁㅓ) vs '해머캔디'(ㅎㅐㅁㅓㅋㅐㄴㄷㅣ)가 0.4615 로
#   떨어져 임계값(0.75)에 못 미쳐, 있는 약을 '없습니다'로 오판하게 된다.
#   후보 이름의 앞 len(query) 글자만 떼어 비교하되 오탐을 막기 위해 전체 비교보다 엄격하다.
SUGGESTION_PREFIX_MIN_QUERY_LENGTH = 2
SUGGESTION_PREFIX_THRESHOLD_SHORT = 0.75    # 2글자 검색어
SUGGESTION_PREFIX_THRESHOLD_DEFAULT = 0.78  # 3글자 이상 검색어
# 2글자 접두 비교에서만 쓰는 첫 글자 초성 허용 범위 — 같은 초성 또는 된소리·거센소리 같은 계열
_SUGGESTION_CHOSEONG_FAMILIES = (
    "ㄱㄲㅋ", "ㄷㄸㅌ", "ㅂㅃㅍ", "ㅅㅆ", "ㅈㅉㅊ",
)
_SUGGESTION_CHOSEONG_FAMILY = {
    ch: group for group in _SUGGESTION_CHOSEONG_FAMILIES for ch in group
}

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

# 앞머리에 붙는 인사말·호출어 — '안녕하세요 타이레놀 있나요?'처럼 인사 뒤에 약 이름이 오면
# 인사말을 떼고 약 이름만으로 조회한다. (맨 앞에서만 반복 제거 · 문장 중간 단어는 건드리지 않는다)
# ※ 인사말은 '인사 뒤에 약 이름이 있는지'만 보는 용도이므로, 인사말만 남으면 토큰이 비어 None 이 된다.
_LEADING_GREETING_PREFIXES = (
    "안녕",          # 안녕 · 안녕하세요 · 안녕하세여 · 안녕하십니까
    "헬로",          # 헬로 · 헬로우
    "죄송",          # 죄송하지만 · 죄송합니다 · 죄송해요
    "실례",          # 실례지만 · 실례합니다 · 실례하겠습니다
    "혹시",          # 혹시 · 혹시나 · 혹시요
    "저기",          # 저기 · 저기요 · 저기여
    "사장님", "약사님", "선생님", "원장님",
    "문의",          # 문의드립니다 · 문의드려요 · 문의좀
    "여보세요",
    "반갑",          # 반갑습니다 · 반가워요
)
_LEADING_GREETING_WORDS = frozenset({
    "하이", "hi", "hello", "hey", "네", "네네", "넵", "예", "응",
})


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

# 접두 오타 비교를 하지 않는 일반 단어 — 증상·신체 부위·대상·목적어·대화어.
#   접두 비교는 '무릎'→'무릎보호대', '비만'→'비판텐', '어른'→'어린이용', '다이어트'→'다이어트약 …'
#   같은 오탐이 나기 쉬워, 약 이름이 아님이 분명한 단어는 접두 비교 자체를 하지 않는다.
#   (전체 이름 자모 유사도 비교는 기존 그대로 둔다)
_PREFIX_TYPO_GUARD_WORDS = frozenset(
    _SYMPTOM_WORDS + (
        # 신체 부위
        "머리", "얼굴", "눈", "코", "입", "귀", "목", "어깨", "가슴", "배", "복부", "허리", "등",
        "팔", "손", "손목", "팔꿈치", "무릎", "발", "발목", "종아리", "허벅지", "관절", "근육", "뼈",
        "피부", "치아", "잇몸", "혀", "턱", "엉덩이", "목구멍", "눈가",
        # 대상·연령
        "성인", "어른", "어린이", "어린이용", "아이", "소아", "유아", "신생아", "청소년", "학생",
        "남성", "여성", "남자", "여자", "임산부", "임신", "수유", "노인", "어르신", "성인남성", "성인여성",
        # 목적·증상 표현
        "탈모", "비만", "다이어트", "금연", "금연패치", "비염", "구역", "체함", "복부팽만", "숙취",
        # 인사·확인·대화어
        "네", "예", "아니요", "아니오", "맞아요", "좋아요", "감사", "감사합니다", "고마워요",
        "안녕", "안녕하세요", "여보세요", "잠시만", "그런데", "근데", "그래서", "하지만", "그리고",
        "그러나", "뭐", "무엇", "어떻게", "언제", "어디", "오늘", "내일", "지금",
    )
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

# 💊 독감약·코로나약(치료제·처방약) 문의 — 배달K 에 없고 병원 처방이 필요한 약 (2026-12-29 연욱님 요청).
#   띄어쓰기·기호 무시한 문장 안에서 아래 표현이 하나라도 들어 있으면 '병원 처방' 안내를 바로 돌려준다.
#   ⚠️ '독감'·'코로나' 단독(예: 독감키트·코로나 키트·코로나19)이나 일반 감기약(감기약·몸살약·종합감기약)은 대상이 아니다.
_PRESCRIPTION_ONLY_PHRASES = (
    # 독감(인플루엔자) 치료제·처방약
    "독감약", "독감치료제", "독감처방약", "독감처방제", "독감항바이러스제", "독감항바이러스약",
    "인플루엔자약", "인플루엔자치료제", "인플루엔자처방약", "인플루엔자항바이러스제", "인플루엔자항바이러스약",
    "타미플루", "오셀타미비르", "oseltamivir",
    # 코로나19 치료제·처방약
    "코로나약", "코로나치료제", "코로나처방약", "코로나처방제", "코로나항바이러스제", "코로나항바이러스약",
    "코로나19약", "코로나19치료제", "코로나19처방약", "코로나19항바이러스제", "코로나19항바이러스약",
    "코로나먹는약", "코로나경구약",
    "팍스로비드", "paxlovid", "라게브리오", "lagevrio", "몰누피라비르", "렘데시비르", "니르마트렐비르",
)
# '키트가 아니라 독감약'·'키트 말고 독감약'처럼 키트를 부정하며 처방약을 묻는 문맥만 키트 질문에서 살린다.
_KIT_NEGATION_PHRASES = (
    "키트가아니라", "키트가아니고", "키트가아닌", "키트가아님",
    "키트는아니라", "키트는아니고", "키트는아닌", "키트는아님",
    "키트아니라", "키트아니고", "키트아닌", "키트아님",
    "키트말고", "키트대신", "키트빼고", "키트제외",
)

# 💊 '독감조제약'·'코로나조제약'·'어린이 독감조제약'·'독감 먹는약'·'인플루엔자 조제약' 처럼
#    독감·코로나(인플루엔자) + 수식어(조제·처방·치료·먹는·복용·경구·항바이러스·성인·어린이·유아·아기·소아·키즈) + 약 종류
#    조합도 병원 처방 안내로 잡는다 (2026-12-29 연욱님 신고: '독감조제약 있나요?' → 일반 조제약 안내로 잘못 안내).
#    ⚠️ '감기조제약'·'코감기조제약'처럼 독감·코로나가 없는 조제약 문의는 대상이 아니다.
#    ⚠️ '키트'가 들어간 질문(독감키트·독감 검사키트)은 _is_prescription_only_inquiry에서 먼저 걸러낸다.
_PRESCRIPTION_ONLY_PATTERN = re.compile(
    r"(?:독감|인플루엔자|코로나19|코로나)"
    r"(?:(?:은|는|이|가|을|를|의|에|도|와|과|로|으로|용|대한|관련|같은|치료|처방|조제|먹는|복용|경구|항바이러스|"
    r"성인|어린이|소아|유아|아기|키즈|어른|청소년|초등학생|초등)*)"
    r"(?:조제약|처방약|처방제|치료제|항바이러스제|항바이러스약|먹는약|경구약|약)"
)

# ---------------------------------------------------------------------------
# 성분·계열 동의어 (예: 이부펜 · 부르펜 · 부루펜 · 이부프로펜 → 이부프로펜 계열)
# ---------------------------------------------------------------------------
# 손님이 성분을 줄임말·다른 표기로 물어도(예: '이부펜', '부르펜 있어요?') 같은 계열 약으로 묶어 안내한다.
# 상품 목록은 항상 **배달K 실시간 검색 결과**에서만 가져오고, 여기에는 어떤 배달K 상품이 그 성분인지
# 가려내는 기준만 둔다. (배달K 상품명·상품설명으로 확인한 것 + 식약처 허가 성분으로 확인한 상품)
# 순서 주의: 덱시부프로펜('덱시부프로펜' 안에 '부프로펜'이 들어 있음)·나프록센을 이부프로펜보다 먼저 검사한다.
_INGREDIENT_FAMILIES: tuple[dict, ...] = (
    {
        "key": "dexibuprofen",
        "name": "덱시부프로펜",
        "label": "덱시부프로펜 계열",
        # 손님이 쓰는 동의어 (정규화 후 부분 일치로 판별) — 띄어쓰기 무시, 오타 변형 포함.
        # '이지엔 프로'·'탁센덱시'·'맥시부키즈'처럼 단일 제품명을 직접 입력해도 이 계열로 안내한다.
        "aliases": (
            "덱시부프로펜", "덱시부프펜", "덱시부펜", "덱시펜", "dexibuprofen",
            "이지엔6프로", "이지엔프로", "탁센덱시", "맥시부펜", "맥시부",
        ),
        # 배달K 실시간 검색에 넣을 검색어 — 실제 배달K 에 등록된 덱시부프로펜 성분 상품이 걸리도록
        "search_queries": ("덱시부프로펜", "이지엔", "탁센", "맥시부"),
        # 상품명·상품설명에 이 단어가 있으면 해당 성분
        "ingredient_keywords": ("덱시부프로펜", "덱시부펜", "dexibuprofen"),
        # 다른 성분(혼동 주의) — 상품명·상품설명에 이 단어가 있으면 제외한다.
        "exclude_keywords": ("이부프로펜", "이부펜", "나프록센", "아스피린", "아세트아미노펜", "케토프로펜"),
        # 배달K 상품명·상품설명으로 확인된 덱시부프로펜 성분 상품 (2026-12-23 확인)
        "known_products": {
            "이지엔 6 프로": "덱시부프로펜 300mg",        # 배달K 상품설명: 덱시부프로펜 300mg / 성인 1회 1캡슐
            "탁센 덱시": "덱시부프로펜 300mg",            # 배달K 상품설명: 덱시부프로펜 300mg
            "맥시부 키즈": "덱시부프로펜",                # 어린이 덱시부프로펜 시럽 (어린이 일반의약품)
        },
        # 이름만 보면 헷갈리지만 다른 성분인 배달K 상품 — 절대 포함하지 않는다.
        "known_non_products": {
            "이지엔 6 애니": "이부프로펜 200mg",
            "이지엔 6 이브": "이부프로펜 200mg",
            "탁센레이디": "이부프로펜 200mg",
            "탁센 400": "이부프로펜",
            "탁센 이지": "이부프로펜",
            "탁센 나프록센": "나프록센",
        },
        # 상품 상세설명까지 확인해 볼 카테고리 — 엉뚱한 카테고리 상품의 상세 조회를 줄인다.
        "detail_category_keywords": ("진통", "소염", "해열", "어린이"),
        # '• 성인 (카테고리명): 약1, 약2' · '• 어린이 (카테고리명): 약' 형태로 대상별 표시
        "show_target": True,
    },
    {
        "key": "naproxen",
        "name": "나프록센",
        "label": "나프록센 계열",
        "aliases": ("나프록센", "탁센나프록센", "naproxen"),
        "search_queries": ("나프록센", "탁센"),
        "ingredient_keywords": ("나프록센", "naproxen"),
        # 다른 성분 — 탁센 400 이부프로펜·탁센레이디·탁센 덱시연질캡슐 등은 나프록센 계열이 아니다.
        "exclude_keywords": ("이부프로펜", "이부펜", "덱시부프로펜", "덱시부펜", "아스피린", "아세트아미노펜", "케토프로펜"),
        "known_products": {
            "탁센 나프록센": "나프록센",              # 배달K 상품설명: 나프록센으로서 1회 250~500mg
        },
        "known_non_products": {
            "탁센레이디": "이부프로펜 200mg",
            "탁센 400": "이부프로펜",
            "탁센 이지": "이부프로펜",
            "탁센 덱시": "덱시부프로펜 300mg",
            "이지엔 6 프로": "덱시부프로펜 300mg",
            "이지엔 6 애니": "이부프로펜 200mg",
            "이지엔 6 이브": "이부프로펜 200mg",
        },
        "detail_category_keywords": ("진통", "소염", "해열", "어린이"),
        "show_target": True,
    },
    {
        "key": "ibuprofen",
        "name": "이부프로펜",
        "label": "이부프로펜 계열",
        # 손님이 쓰는 동의어 (정규화 후 부분 일치로 판별)
        "aliases": ("이부프로펜", "이부펜", "부루펜", "부르펜", "ibuprofen"),
        # 배달K 실시간 검색에 넣을 검색어 — 실제 배달K 에 등록된 이부프로펜 성분 상품이 걸리도록
        "search_queries": ("이부프로펜", "이부", "부르펜", "누로펜", "탁센", "이지엔"),
        # 상품명·상품설명에 이 단어가 있으면 해당 성분
        "ingredient_keywords": ("이부프로펜", "이부펜", "ibuprofen"),
        # 다른 성분(혼동 주의) — 상품명·상품설명에 이 단어가 있으면 제외한다.
        #   덱시부프로펜/나프록센/아스피린/아세트아미노펜/케토프로펜은 이부프로펜이 아니다.
        "exclude_keywords": ("덱시부프로펜", "덱시부펜", "나프록센", "아스피린", "아세트아미노펜", "케토프로펜"),
        # 배달K 상품명·상품설명에는 성분 표기가 없지만 식약처 허가 성분이 이부프로펜으로 확인된 상품
        # (2026-12-23 확인)
        "known_products": {
            "이지엔 6 애니": "이부프로펜 200mg",          # 배달K 상품설명: 이부프로펜 200mg
            "이지엔 6 이브": "이부프로펜 200mg",          # 대웅제약·약학정보원: 이부프로펜 200mg + 파마브롬 25mg
            "탁센레이디연질캡슐": "이부프로펜 200mg",      # 식약처·약학정보원: 이부프로펜 200mg + 파마브롬 + 산화마그네슘
        },
        # 이름만 보면 헷갈리지만 다른 성분인 배달K 상품 — 절대 포함하지 않는다.
        "known_non_products": {
            "이지엔 6 프로": "덱시부프로펜 300mg",        # 배달K 상품설명
            "탁센 덱시": "덱시부프로펜 300mg",            # 배달K 상품설명: 덱시부프로펜 300mg
            "탁센 나프록센": "나프록센",                  # 배달K 상품설명: 나프록센
            "맥시부": "덱시부프로펜",
        },
        # 상품 상세설명까지 확인해 볼 카테고리 — 엉뚱한 카테고리 상품의 상세 조회를 줄인다.
        "detail_category_keywords": ("진통", "소염", "해열", "어린이", "감기"),
    },
    # 알러지약 문의 — 시로제노·지르텍(성인용 정·어린이 시럽)을 판매 노출 중인 카테고리별로 안내한다.
    # (증상 설명인 '두드러기가 나요'·'눈이 가려워요' 등은 기존처럼 직원 답변 대기로 보낸다)
    {
        "key": "allergy",
        "name": "알러지약",
        "label": "알러지",
        # 띄어쓰기 무시 · 단일 제품명 '시로제노'·'지르텍'도 이 안내로 처리
        "aliases": ("알러지약", "알레르기약", "알러지", "알레르기", "지르텍", "zyrtec", "시로제노"),
        "search_queries": ("시로제노", "지르텍", "알레르기", "알러지"),
        # 상품명·상품설명에 이 단어가 있으면 알러지약으로 안내 (조제약 L17 등은 해당 없음)
        "ingredient_keywords": ("지르텍", "시로제노", "zyrtec"),
        "exclude_keywords": (),
        "known_products": {
            "시로제노": "알러지약",
            "지르텍": "알러지약",
            "zyrtec": "알러지약",
        },
        "known_non_products": {
            "알러지약 1일": "조제약(L17)",
        },
        "detail_category_keywords": ("코감기", "알러지", "어린이", "피부"),
        # 배달K 등록명 → 손님 안내용 깔끔한 이름
        "display_names": {
            "시로제노": "시로제노",
            "한국 지르텍": "한국 지르텍 정",
            "지르텍 Zyrtec 10mg": "지르텍 10mg",
            "지르텍 Zyrtec 시럽": "지르텍 시럽",
        },
        # 카테고리 안에서 보여줄 상품 순서 (검색 결과 순서와 무관하게 항상 같게)
        "product_order": ("시로제노", "지르텍 10mg", "한국 지르텍 정", "지르텍 시럽"),
    },
)


def _compact(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _normalize_name(name: Any) -> str:
    """상품명·검색어 비교용 정규화 — 영문 소문자, 한글·숫자만 남긴다(띄어쓰기·기호 무시)."""
    return re.sub(r"[^0-9a-z가-힣]+", "", str(name or "").lower())


def _is_leading_greeting(token: str) -> bool:
    """맨 앞에 붙은 인사말·호출어 토큰인지 ('안녕하세요'·'사장님'·'혹시'·'hi' 등)."""
    if not token:
        return False
    return token in _LEADING_GREETING_WORDS or token.startswith(_LEADING_GREETING_PREFIXES)


def _clean_tokens(raw: str) -> tuple[list[str], bool]:
    """메시지에서 약 이름 토큰과 '상품 문의 표현이 있었는지'를 뽑는다."""
    spaced = re.sub(r"[^0-9a-z가-힣]+", " ", raw.lower())
    tokens: list[str] = []
    has_marker = False
    leading = True  # 맨 앞의 인사말·호출어는 반복해서 떼어 낸다 ('안녕하세요, 혹시 타이레놀 있나요?')
    for token in spaced.split():
        if token in _FILLER_WORDS:
            continue
        if leading and _is_leading_greeting(token):
            continue
        leading = False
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


# ---------------------------------------------------------------------------
# 표시용 상품명 정리
# ---------------------------------------------------------------------------

# 괄호 설명 — '(진통해열제)', '(생리전증후군완화 및 진통제)', '(유통기한 2027-06-18)' 등
_PARENTHETICAL_RE = re.compile(r"[\(（\[【{][^()（）\[\]【】{}]*[\)）\]】}]")
_PARENTHETICAL_CHARS = "(){}[]（）［］【】{}"

# 판매·재고 부가 안내 문구가 시작되는 곳 — 이 뒤는 표시용 이름에서 자른다.
# 예) '타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!'
_DISPLAY_NOTICE_RE = re.compile(r"박스\s*손상|유통\s*기한|구매\s*시\s*참고|구매시\s*참고|참고\s*해\s*주세요")

# 묶음·포장 수량 토큰 (예: '1박스', '10정', '한박스', '1통', '30캡슐', '10포', '1병', '6매입', '6개입')
# ※ 용량·함량('500mg', '650mg', '5ml')은 약을 구분하는 정보라 지우지 않는다.
_QUANTITY_TOKEN_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)?|"
    r"한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|반)\s*"
    r"(?:박스|통|병|포|정|캡슐|매입|개입|매|개|알|입|시트)"
    r"|(?:한|두|세|네|반)\s*(?:박스|통|병))$"
)
# 문자열 중간에 붙어 있는 수량 표기 (예: '5ML*10포', '16매입/1박스', '20ml*6')
_QUANTITY_INLINE_RE = re.compile(
    r"(?:[*×xX]\s*\d+(?:\.\d+)?\s*(?:박스|통|병|포|정|캡슐|매입|개입|매|개|알|입|시트))"
    r"|(?:\d+(?:\.\d+)?\s*(?:박스|통|병|포|정|캡슐|매입|개입|매|개|알|입|시트))"
)
# 이름 끝의 함량 표기 (예: '650mg') — 다른 구분 단어가 이미 있으면 떼어 낸다.
_TRAILING_DOSAGE_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:mg|밀리그램|mcg|㎍)$", re.IGNORECASE)


def _clean_display_name(name: Any, query_tokens: list[str] | None = None) -> str:
    """배달K 등록 상품명을 손님 안내용으로 깔끔하게 정리한다.

    - 괄호 설명·유통기한·'박스 손상있음 구매시 참고' 문구 제거
    - '1박스 10정'·'한박스'·'30캡슐' 같은 포장·수량 표기 제거
    - '타이레놀 우먼스 1박스 10정(생리전증후군완화 및 진통제)' → '타이레놀 우먼스'
    - '타이레놀 500mg(진통해열제)' → '타이레놀 500mg' (다른 구분 단어가 없으면 함량 유지)
    - '타이레놀 이알 650mg(진통해열제) 박스 손상있음 ...' → '타이레놀 이알'
      ('이알'이 이미 약을 구분하므로 끝의 '650mg'만 정리)
    """
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    if not s:
        return ""
    # 1) 괄호 설명 제거 (중첩 괄호도 반복 제거)
    for _ in range(5):
        cleaned = _PARENTHETICAL_RE.sub(" ", s)
        if cleaned == s:
            break
        s = cleaned
    # 2) 부가 안내 문구가 나오면 그 앞까지만 쓴다
    notice = _DISPLAY_NOTICE_RE.search(s)
    if notice:
        s = s[: notice.start()]
    # 3) 풀리지 않은 괄호 문자 제거
    s = "".join(" " if ch in _PARENTHETICAL_CHARS else ch for ch in s)
    # 4) 문자열에 붙은 수량 표기 제거
    s = _QUANTITY_INLINE_RE.sub(" ", s)
    # 5) 토큰 단위로 수량 토큰·기호만 남은 토큰 제거
    tokens: list[str] = []
    for raw_token in s.split():
        token = raw_token.strip("/*·,")
        if not token or not _normalize_name(token):
            continue
        if _QUANTITY_TOKEN_RE.match(token):
            continue
        tokens.append(token)
    # 6) 끝의 함량은 다른 구분 단어가 이미 있을 때만 뗀다 (예: '타이레놀 이알 650mg' → '타이레놀 이알')
    if query_tokens and len(tokens) >= 2 and _TRAILING_DOSAGE_RE.match(tokens[-1]):
        query_norms = sorted({_normalize_name(t) for t in query_tokens if _normalize_name(t)}, key=len, reverse=True)
        if any(_is_distinguishing_token(token, query_norms) for token in tokens[:-1]):
            tokens = tokens[:-1]
    return " ".join(tokens).strip("/*·, ")


def _is_distinguishing_token(token: str, query_norms: list[str]) -> bool:
    """검색어(약 이름)만으로 설명되지 않는, 약을 구분해 주는 단어인지."""
    remainder = _normalize_name(token)
    for query_norm in query_norms:
        if query_norm:
            remainder = remainder.replace(query_norm, "")
    return bool(remainder)


def _group_category_products(
    matched: list[dict],
    query_tokens: list[str] | None = None,
    display_names: dict | None = None,
    product_order: tuple | list | None = None,
) -> list[dict]:
    """일치 상품을 카테고리별로 묶는다. (상품 많은 카테고리 우선, 같으면 검색 결과 먼저 나온 순서)

    반환: [{"category": 카테고리명, "products": [표시용 약 이름, ...]}] — 같은 카테고리 안 중복 표기는 제거.
    display_names 가 있으면 상품명에 패턴이 들어간 상품은 그 이름으로 표시한다 (계열별 깔끔한 이름).
    product_order 로 카테고리 안 상품 순서를 고정한다.
    """
    groups: dict[str, dict] = {}
    first_seen: dict[str, int] = {}
    for index, item in enumerate(matched):
        category = str(item.get("category_name") or "").strip()
        if not category:
            continue
        if category not in groups:
            groups[category] = {"category": category, "products": [], "_seen": set()}
            first_seen[category] = index
        display = ""
        name_norm = _normalize_name(item.get("name"))
        for pattern, label in (display_names or {}).items():
            pattern_norm = _normalize_name(pattern)
            if pattern_norm and pattern_norm in name_norm:
                display = str(label)
                break
        if not display:
            display = _clean_display_name(item.get("name"), query_tokens) or str(item.get("name") or "").strip()
        key = _normalize_name(display)
        if display and key not in groups[category]["_seen"]:
            groups[category]["_seen"].add(key)
            groups[category]["products"].append(display)
    order_keys = [_normalize_name(label) for label in (product_order or ())]
    if order_keys:
        def _order_index(label: str) -> int:
            key = _normalize_name(label)
            for idx, order_key in enumerate(order_keys):
                if order_key and (order_key in key or key in order_key):
                    return idx
            return len(order_keys)
        for group in groups.values():
            group["products"].sort(key=_order_index)
    ordered = sorted(groups.values(), key=lambda g: (-len(g["products"]), first_seen[g["category"]]))
    return [{"category": g["category"], "products": g["products"]} for g in ordered]


def build_found_reply(category_products: list, header: str | None = None, *, always_header: bool = False) -> str:
    """배달K 카테고리 위치 + 카테고리별 약 이름 안내 문구.

    - 1개 카테고리에 상품이 1개면 기존처럼 간결한 한 줄 안내 (always_header=True 면 목록 형태 유지)
    - 그 밖에는 '• 카테고리: 약1, 약2' 형태로 카테고리별 약 이름을 함께 보여준다
    - 항목으로 카테고리 이름 문자열만 들어와도(기존 호출) 그대로 처리한다
    """
    groups: list[tuple[str, list[str]]] = []
    for entry in category_products:
        if isinstance(entry, str):
            category, products = entry.strip(), []
        elif isinstance(entry, dict):
            category = str(entry.get("category") or "").strip()
            products = [str(p).strip() for p in (entry.get("products") or []) if str(p).strip()]
        else:
            category = str(entry[0] or "").strip()
            products = [str(p).strip() for p in (entry[1] or []) if str(p).strip()]
        if category:
            groups.append((category, products))
    if not groups:
        return ""
    if not always_header and len(groups) == 1 and len(groups[0][1]) <= 1:
        return MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=groups[0][0])
    lines = [header or MEDICINE_FOUND_MULTI_HEADER]
    for category, products in groups:
        if products:
            lines.append(f"• {category}: {', '.join(products)}")
        else:
            lines.append(f"• {category}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 성분·계열 동의어 조회 (예: 이부펜 · 부르펜 · 이부프로펜 → 이부프로펜 계열)
# ---------------------------------------------------------------------------

def _detect_ingredient_family(text: Any) -> dict | None:
    """문장에 성분·계열 동의어(이부펜·부르펜·이부프로펜 등)가 들어 있으면 해당 계열을 돌려준다."""
    normalized = _normalize_name(text)
    if not normalized:
        return None
    for family in _INGREDIENT_FAMILIES:
        for alias in family["aliases"]:
            alias_norm = _normalize_name(alias)
            if alias_norm and alias_norm in normalized:
                return family
    return None


def _strip_family_target_words(text: Any) -> str:
    """'어린이 덱시부프로펜' → '덱시부프로펜' — 성인/어린이 대상 지정어를 빼고 본다."""
    return re.sub(r"(?:성인용?|어린이용?|소아용?|유아용?)", " ", str(text or ""))


def _strip_alias_words(text: str, family: dict) -> str:
    """계열을 가리키는 입력어(예: '알러지약'·'덱시부프로펜')를 뺀 나머지 문자열."""
    out = str(text or "")
    for alias in sorted(family["aliases"], key=len, reverse=True):
        chars = [re.escape(ch) for ch in alias if not ch.isspace()]
        if not chars:
            continue
        out = re.sub(r"\s*".join(chars), " ", out, flags=re.IGNORECASE)
    return out


def _detect_family_target(text: Any) -> str | None:
    """입력어에 성인/어린이 중 한쪽이 명시됐는지 — 'adult' / 'child' / None(둘 다)."""
    normalized = _normalize_name(text)
    if not normalized:
        return None
    wants_child = any(word in normalized for word in ("어린이", "소아", "유아", "키즈"))
    wants_adult = "성인" in normalized
    if wants_child and not wants_adult:
        return "child"
    if wants_adult and not wants_child:
        return "adult"
    return None


def _family_group_target(category: str, family: dict) -> str:
    """카테고리명으로 성인/어린이 구분 — '어린이'·'소아'·'유아'가 들어 있으면 어린이."""
    keywords = family.get("child_category_keywords") or ("어린이", "소아", "유아")
    return "child" if any(word in str(category or "") for word in keywords) else "adult"


def _parse_family_query(text: Any) -> dict | None:
    """성분·계열 동의어 질의인지 판별한다. 인사·증상·주문·의도 질문 등은 None."""
    raw = str(text or "").strip()
    if not raw:
        return None
    family = _detect_ingredient_family(raw)
    if family is None:
        return None
    # '어린이 덱시부프로펜'·'성인 나프록센'처럼 대상(성인/어린이)만 붙인 입력,
    # '알러지약 있어요?'처럼 증상 단어('알러지'·'알레르기')가 계열 별칭에 포함된 입력은 계열 안내로 처리한다.
    # 계열 별칭·대상 지정어를 뗀 나머지가 여전히 제외 대상(증상 설명·나이 확인 등)이면 기존 규칙으로 보낸다.
    if _is_excluded_message(raw):
        residual = _strip_family_target_words(_strip_alias_words(raw, family))
        if _compact(residual) and _is_excluded_message(residual):
            return None
    tokens, has_marker = _clean_tokens(raw)
    compact = "".join(tokens)
    if not compact:
        return None
    # 일반 문의·서비스 단어, 추천·비교 같은 의도 단어가 있으면 계열 안내 대상이 아니다.
    if any(word in compact for word in _NON_MEDICINE_WORDS):
        return None
    if any(word in compact for word in _INTENT_WORDS):
        return None
    return {
        "raw": raw,
        "family": family,
        "tokens": tokens,
        "compact": compact,
        "has_marker": bool(has_marker),
        "query": " ".join(tokens),
        "target": _detect_family_target(raw),
    }


def _product_description(item: dict, dk_client: Any) -> str:
    """상품 설명 — 검색 결과에 있으면 그대로, 없으면 배달K 상품 상세에서 가져온다."""
    description = item.get("description")
    if description:
        return str(description)
    getter = getattr(dk_client, "get_product_detail", None)
    if not callable(getter):
        return ""
    try:
        detail = getter(str(item.get("id") or ""))
    except Exception:  # noqa: BLE001 - 상세 조회 실패는 성분 확인 보류
        log.warning("상품 상세 조회 실패 — 설명 기반 성분 확인 생략: %s", item.get("id"))
        return ""
    if isinstance(detail, dict):
        return str(detail.get("description") or "")
    return ""


def _family_ingredient(item: dict, family: dict, dk_client: Any) -> str | None:
    """배달K 상품이 해당 성분 계열인지 판정한다. 아니면 None.

    1) 다른 성분으로 확인된 상품·키워드(덱시부프로펜·나프록센 등)는 제외
    2) 상품명에 성분 단어가 있으면 포함
    3) 식약처 허가 성분으로 확인해 둔 배달K 상품이면 포함
    4) 상품 상세설명에 성분 단어가 있으면 포함 (다른 성분 키워드가 있으면 제외)
    """
    name_norm = _normalize_name(item.get("name"))
    if not name_norm:
        return None
    for pattern in family["known_non_products"]:
        if _normalize_name(pattern) in name_norm:
            return None
    for keyword in family["exclude_keywords"]:
        if _normalize_name(keyword) in name_norm:
            return None
    for keyword in family["ingredient_keywords"]:
        if _normalize_name(keyword) in name_norm:
            return family["name"]
    for pattern, ingredient in family["known_products"].items():
        if _normalize_name(pattern) in name_norm:
            return ingredient
    category = str(item.get("category_name") or "")
    if category and not any(keyword in category for keyword in family["detail_category_keywords"]):
        return None
    description = _product_description(item, dk_client)
    if description:
        desc_norm = _normalize_name(description)
        for keyword in family["exclude_keywords"]:
            if _normalize_name(keyword) in desc_norm:
                return None
        for keyword in family["ingredient_keywords"]:
            if _normalize_name(keyword) in desc_norm:
                return family["name"]
    return None


def _search_family_items(dk_client: Any, family: dict, extra_queries: list[str] | None = None) -> list[dict]:
    """계열 상품 후보 — 손님 검색어와 계열 검색어들로 배달K 실시간 검색을 돌려 중복 없이 모은다."""
    queries: list[str] = []
    seen_queries: set[str] = set()
    for query in list(extra_queries or []) + list(family["search_queries"]):
        query = str(query or "").strip()
        key = _normalize_name(query)
        if not query or not key or key in seen_queries:
            continue
        seen_queries.add(key)
        queries.append(query)
    items: list[dict] = []
    seen_keys: set[str] = set()
    for query in queries:
        for item in _search_items(dk_client, query):
            key = str(item.get("id") or item.get("name") or "")
            if key in seen_keys:
                continue
            seen_keys.add(key)
            items.append(item)
    return items


def _build_target_family_reply(category_products: list[dict], family: dict) -> str:
    """'• 성인 (진통해열/소염제): 약1, 약2' · '• 어린이 (어린이 일반의약품/어린이 제품): 약' 형태로 안내."""
    lines = [MEDICINE_FOUND_FAMILY_HEADER.format(family=family["label"])]
    for group in category_products:
        label = "어린이" if _family_group_target(group["category"], family) == "child" else "성인"
        products = group.get("products") or []
        if products:
            lines.append(f"• {label} ({group['category']}): {', '.join(products)}")
        else:
            lines.append(f"• {label} ({group['category']})")
    return "\n".join(lines)


def _lookup_family(parsed: dict, dk_client: Any) -> dict | None:
    """성분·계열 동의어 조회 — 배달K 실시간 검색 결과 중 실제 그 성분인 상품만 카테고리별로 안내."""
    family = parsed["family"]
    matched: list[dict] = []
    for item in _search_family_items(dk_client, family, [parsed["query"]]):
        if str(item.get("status") or "") == "판매중지":
            continue  # 메뉴에 노출되지 않는 상품
        if _family_ingredient(item, family, dk_client):
            matched.append(item)
    category_products = _group_category_products(
        matched, parsed["tokens"], family.get("display_names"), family.get("product_order")
    )
    if category_products and family.get("show_target"):
        # '어린이 덱시부프로펜'·'성인 나프록센'처럼 대상이 명시되면 그 대상만 먼저 보여준다.
        target = parsed.get("target")
        if target:
            filtered = [
                group for group in category_products
                if _family_group_target(group["category"], family) == target
            ]
            if filtered:
                category_products = filtered
    if category_products:
        header = MEDICINE_FOUND_FAMILY_HEADER.format(family=family["label"])
        if family.get("show_target"):
            reply = _build_target_family_reply(category_products, family)
        else:
            reply = build_found_reply(category_products, header=header, always_header=True)
        return {
            "found": True,
            "code": CODE_FOUND,
            "reply": reply,
            "categories": [group["category"] for group in category_products],
            "category_products": category_products,
            "matched_products": [str(item.get("name") or "") for item in matched],
            "ingredient_family": family["label"],
            "query": parsed["query"],
        }
    if parsed["has_marker"]:
        return {
            "found": False,
            "code": CODE_NOT_FOUND,
            "reply": MEDICINE_NOT_FOUND_MESSAGE,
            "categories": [],
            "category_products": [],
            "matched_products": [],
            "ingredient_family": family["label"],
            "query": parsed["query"],
        }
    return None


def _find_compounded_category(dk_client: Any, *, child: bool = False) -> str:
    """배달K 실시간 카테고리 목록에서 조제약 카테고리의 실제 등록명을 찾는다."""
    getter = getattr(dk_client, "get_categories", None)
    if callable(getter):
        try:
            data = getter()
        except Exception:  # noqa: BLE001 - 카테고리 조회 실패는 기본 이름으로 안내
            log.warning("조제약 카테고리 조회 실패 — 기본 이름으로 안내")
            data = None
        categories = data.get("categories") if isinstance(data, dict) else None
        for category in categories or []:
            if not isinstance(category, dict) or category.get("is_hidden"):
                continue
            name = str(category.get("name") or "").strip()
            compact = _compact(name)
            if not compact:
                continue
            if child:
                if any(word in compact for word in ("어린이조제약", "소아조제약", "유아조제약")):
                    return name
            elif "성인조제약" in compact or "증상별15세이상성인조제약" in compact:
                return name
    return COMPOUNDED_CHILD_CATEGORY_FALLBACK if child else COMPOUNDED_CATEGORY_FALLBACK


def _parse_compounded_query(text: Any) -> dict | None:
    """'조제약'·'제조약' 문의인지 판별한다. (띄어쓰기 무시 · '제조약' 오타 포함)"""
    raw = str(text or "").strip()
    if not raw:
        return None
    compact = _compact(raw)
    if "조제약" not in compact and "제조약" not in compact:
        return None
    # '조제약 말고 알약'처럼 조제약을 부정하는 말은 조제약 문의가 아니다
    if ai_chat._has_negated_compounded(compact):
        return None
    # 배달비·직원 연결 등 서비스 문의는 기존 규칙으로 보낸다
    if ai_chat.is_delivery_fee_question(raw) or ai_chat.is_pharmacist_connect_request(raw):
        return None
    tokens, has_marker = _clean_tokens(raw)
    child = (
        _detect_family_target(raw) == "child"
        or ai_chat.mentions_child_keyword(raw)
        or ai_chat.has_child_age(raw)
    )
    return {
        "raw": raw,
        "tokens": tokens,
        "query": " ".join(tokens) or ("조제약" if "조제약" in compact else "제조약"),
        "has_marker": bool(has_marker),
        "child": bool(child),
    }


def _lookup_compounded(parsed: dict, dk_client: Any) -> dict:
    """조제약/제조약 문의 — 배달K 실시간 카테고리명으로 '전체메뉴 > 조제약' 위치를 안내한다."""
    category = _find_compounded_category(dk_client, child=parsed["child"])
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": COMPOUNDED_GUIDE_TEMPLATE.format(category=category),
        "categories": [category],
        "category_products": [{"category": category, "products": []}],
        "matched_products": [],
        "ingredient_family": "조제약",
        "query": parsed["query"],
    }


def _is_nose_cold_keyword_tokens(tokens: list[str]) -> bool:
    """'콧물'·'콧물약'·'코막힘 약'·'재채기'·'코감기약'·'콧물, 재채기'처럼 코감기 키워드만으로 된 입력인지."""
    cores: list[str] = []
    for token in tokens:
        tok = str(token or "").strip()
        if not tok or tok == "약":
            continue
        if tok.endswith("약") and len(tok) > 1:
            tok = tok[:-1]
        cores.append(tok)
    if not cores:
        return False
    return all(core in _NOSE_COLD_KEYWORD_BASES for core in cores)


def _parse_nose_cold_query(text: Any) -> dict | None:
    """'콧물'·'콧물약'·'코막힘 약'·'재채기'·'코감기약' 등 코감기 키워드 문의인지 판별한다.

    문장형 증상 설명('콧물이 계속 나고 머리가 아파요')·서비스 문의·아이 문의·의도 질문은
    _parse_category_terms 가 걸러 None → 기존 직원 대기 규칙으로 보낸다.
    """
    parsed = _parse_category_terms(text)
    if parsed is None:
        return None
    if not _is_nose_cold_keyword_tokens(parsed["tokens"]):
        return None
    return parsed


def _find_nose_cold_category(dk_client: Any) -> str:
    """배달K 실시간 카테고리 목록에서 코감기 카테고리의 실제 등록명을 찾는다."""
    names = [category["name"] for category in _visible_categories(dk_client)]
    for keyword in ("코감기", "코세척"):
        for name in names:
            if keyword in _compact(name):
                return name
    return NOSE_COLD_CATEGORY_FALLBACK


def _lookup_nose_cold(parsed: dict, dk_client: Any) -> dict:
    """코감기 키워드 문의 — 배달K '코감기약/알러지비염/알러지약/코세척제' 카테고리 1개만 한 줄로 안내한다."""
    category = _find_nose_cold_category(dk_client)
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=category),
        "categories": [category],
        "category_products": [{"category": category, "products": []}],
        "matched_products": [],
        "ingredient_family": "코감기",
        "query": parsed["query"],
        "match_source": "nose_cold_keyword",
    }


def _cold_symptom_group_of(token: str) -> str:
    """'콧물약'·'목아파' 같은 증상 키워드 토큰이 속한 증상 그룹(nose/throat/systemic), 아니면 ""."""
    core = str(token or "").strip()
    if not core or core == "약":
        return ""
    if core.endswith("약") and len(core) > 1:
        core = core[:-1]
    for group, keywords in COLD_SYMPTOM_GROUP_KEYWORDS:
        if core in keywords:
            return group
    return ""


def _parse_cold_symptom_combo(text: Any) -> dict | None:
    """'콧물, 기침, 목아픔'처럼 짧은 감기 증상 키워드 조합만으로 된 입력인지 판별한다.

    - 모든 토큰이 감기 증상 키워드(또는 '약')여야 한다. '콧물이 계속 나고 머리가 너무 아파서 병원 가야
      할까요?' 같은 서술형 상담 문장은 증상 외 토큰이 남아 탈락 → 기존 직원 대기로 간다.
    - 증상 그룹: 코(nose)·목/기침(throat)·전신/발열(systemic)
    - 반환: {"groups": [...], "keyword_count": N, "multi_group": bool, "throat_combo": bool}
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if ai_chat.is_pharmacist_connect_request(raw) or ai_chat.is_delivery_fee_question(raw):
        return None
    if ai_chat.is_compounded_request(raw) or ai_chat.is_hospital_recommendation_question(raw):
        return None
    if ai_chat.mentions_child_keyword(raw) or ai_chat.has_child_age(raw) or ai_chat.is_under3_child_inquiry(raw):
        return None
    compact_raw = _compact(raw)
    if any(word in compact_raw for word in _NON_MEDICINE_WORDS):
        return None
    if any(word in compact_raw for word in _INTENT_WORDS):
        return None
    tokens = _category_match_tokens(raw)
    if not tokens or len("".join(tokens)) > MAX_QUERY_LENGTH:
        return None
    groups: list[str] = []
    keywords: list[str] = []
    for tok in tokens:
        core = tok[:-1] if (tok.endswith("약") and len(tok) > 1) else tok
        if core == "약":
            continue
        group = _cold_symptom_group_of(tok)
        if not group:
            return None
        if group not in groups:
            groups.append(group)
        keywords.append(core)
    if not keywords:
        return None
    return {
        "raw": raw,
        "tokens": tokens,
        "query": " ".join(tokens),
        "groups": groups,
        "keywords": keywords,
        "keyword_count": len(keywords),
        "multi_group": len(groups) >= 2,
        "throat_combo": groups == ["throat"] and (
            len(keywords) >= 2 or any(k in _THROAT_ONLY_KEYWORDS for k in keywords)
        ),
    }


def _find_cold_category(dk_client: Any, keywords: tuple[str, ...], fallback: str) -> str:
    """배달K 실시간 카테고리 목록에서 keywords 가 들어간 카테고리의 실제 등록명을 찾는다."""
    names = [category["name"] for category in _visible_categories(dk_client)]
    for keyword in keywords:
        for name in names:
            if keyword in _compact(name):
                return name
    return fallback


def _lookup_comprehensive_cold(parsed: dict, dk_client: Any) -> dict:
    """종합감기 카테고리 안내 — '몸살' 문의면 '진통해열/소염제' 카테고리도 함께 안내한다."""
    category = _find_cold_category(dk_client, ("종합감기",), COMPREHENSIVE_COLD_CATEGORY_FALLBACK)
    compact = str(parsed.get("compact") or "") or _compact(parsed.get("query") or parsed.get("raw") or "")
    categories = [category]
    if "몸살" in compact:
        pain_category = _find_cold_category(dk_client, ("진통해열", "소염제"), PAIN_FEVER_CATEGORY_FALLBACK)
        if pain_category and pain_category not in categories:
            categories.append(pain_category)
    reply = (
        build_found_reply(categories)
        if len(categories) > 1
        else MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=category)
    )
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": reply,
        "categories": categories,
        "category_products": [{"category": name, "products": []} for name in categories],
        "matched_products": [],
        "ingredient_family": "종합감기",
        "query": parsed["query"],
        "match_source": "comprehensive_cold_keyword",
    }


def _lookup_throat_cough(parsed: dict, dk_client: Any) -> dict:
    """목·기침 증상 조합 — '기침,가래 목 감기약' 카테고리 1개만 안내."""
    category = _find_cold_category(dk_client, ("기침,가래", "목감기"), THROAT_COUGH_CATEGORY_FALLBACK)
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=category),
        "categories": [category],
        "category_products": [{"category": category, "products": []}],
        "matched_products": [],
        "ingredient_family": "목감기",
        "query": parsed["query"],
        "match_source": "throat_cough_keyword",
    }


def _digestive_keyword_cores(tokens: list[str]) -> list[str]:
    """'위통약'·'위염증상'·'속쓰림 약'·'위염 증상'에서 끝의 '약'·'증상'을 떼고 증상 키워드만 남긴다."""
    cores: list[str] = []
    for token in tokens:
        tok = str(token or "").strip()
        if not tok or tok == "약":
            continue
        stripped = True
        while stripped and len(tok) > 2:
            stripped = False
            for suffix in ("증상", "약"):
                if tok.endswith(suffix) and len(tok) - len(suffix) >= 2:
                    tok = tok[: -len(suffix)]
                    stripped = True
                    break
        if tok == "증상":
            continue
        cores.append(tok)
    return cores


def _is_stomach_pain_keyword_tokens(tokens: list[str]) -> bool:
    """'위통'·'복통'·'위통약'·'복통약'·'위경련'·'설사'·'위통, 복통'처럼 위통·복통 키워드만으로 된 입력인지."""
    cores = _digestive_keyword_cores(tokens)
    return bool(cores) and all(core in _STOMACH_PAIN_KEYWORD_BASES for core in cores)


def _is_stomach_inflammation_keyword_tokens(tokens: list[str]) -> bool:
    """'위염'·'위염증상'·'속쓰림'·'소화불량'·'복부팽만'처럼 위염·소화기 키워드만으로 된 입력인지."""
    cores = _digestive_keyword_cores(tokens)
    return bool(cores) and all(core in _STOMACH_INFLAMMATION_KEYWORD_BASES for core in cores)


def _parse_stomach_pain_query(text: Any) -> dict | None:
    """'위통'·'복통'·'위통약'·'복통약'·'위통증'·'위 통증' 등 위통·복통 키워드 문의인지 판별한다.

    문장형 증상 설명('위통이 너무 심해서 피가 나요'·'복통이 며칠째 계속돼요')·서비스 문의·아이 문의·
    의도 질문은 _parse_category_terms 가 걸러 None → 기존 직원 대기 규칙으로 보낸다.
    """
    parsed = _parse_category_terms(text)
    if parsed is None:
        return None
    # '위통증'·'위 통증'·'위장 통증'은 토큰이 '위'+'통증' 등으로 쪼개져도 띄어쓰기 무시 표기로 먼저 잡는다
    # (위염 카테고리 설명글의 '위통' 조각에 category_description 으로 새는 것을 막는다)
    if parsed["compact"] in _STOMACH_PAIN_COMPACT_PHRASES:
        return parsed
    if not _is_stomach_pain_keyword_tokens(parsed["tokens"]):
        return None
    return parsed


def _parse_stomach_inflammation_query(text: Any) -> dict | None:
    """'위염'·'위염증상'·'속쓰림'·'소화불량' 등 위염·소화기 키워드 문의인지 판별한다.

    문장형 복합 상담('위염이 있어서 약 먹는데 어떤 게 좋을까요?')은 _parse_category_terms 가 걸러
    None → 기존 직원 대기 규칙으로 보낸다.
    """
    parsed = _parse_category_terms(text)
    if parsed is None:
        return None
    if not _is_stomach_inflammation_keyword_tokens(parsed["tokens"]):
        return None
    return parsed


def _lookup_stomach_pain(parsed: dict, dk_client: Any) -> dict:
    """위통·복통 키워드 문의 — 배달K '설사 지사제/위경련 및 복통약' 카테고리 1개만 한 줄로 안내한다."""
    category = _find_cold_category(
        dk_client, ("설사지사제", "위경련", "복통"), STOMACH_PAIN_CATEGORY_FALLBACK
    )
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=category),
        "categories": [category],
        "category_products": [{"category": category, "products": []}],
        "matched_products": [],
        "ingredient_family": "위통·복통",
        "query": parsed["query"],
        "match_source": "stomach_pain_keyword",
    }


def _lookup_stomach_inflammation(parsed: dict, dk_client: Any) -> dict:
    """위염·속쓰림·소화불량 키워드 문의 — 배달K '제산제/역류성식도염/소화제' 카테고리 1개만 한 줄로 안내한다."""
    category = _find_cold_category(
        dk_client, ("제산제", "역류성식도염", "소화제"), STOMACH_INFLAMMATION_CATEGORY_FALLBACK
    )
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=category),
        "categories": [category],
        "category_products": [{"category": category, "products": []}],
        "matched_products": [],
        "ingredient_family": "위염·소화기",
        "query": parsed["query"],
        "match_source": "stomach_inflammation_keyword",
    }


# ---------------------------------------------------------------------------
# ⑯ 짧은 자연어 증상 문장 — '위가 아파요'·'명치쪽이 아파요'·'목이 칼칼해요' (2026-12-23 연욱님 요청)
#   - 입력 전체가 '증상 하나'인 짧은 문장(존댓말·물음표만 붙음)일 때만 매칭한다 — 앵커드 fullmatch.
#   - '위통이 너무 심해서 피가 나요'·'위가 쪼이듯이 아픈가요?'·'콧물이 계속 나고 머리가 아파요' 같은
#     서술형·복합 상담 문장은 매칭하지 않고 기존 직원 대기로 보낸다.
#   - 순서: 목·기침(throat) → 코(nose) → 위통·복통(stomach_pain) → 위염·소화(stomach_inflammation)
#           → 종합감기(comprehensive_cold) → 진통해열(pain_fever)  ('목이 아파요'가 진통해열로 새지 않게)
# ---------------------------------------------------------------------------

def _symptom_sentence_patterns(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern) for pattern in patterns)


_SYMPTOM_SENTENCE_GROUPS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    (
        "throat_cough",
        _symptom_sentence_patterns(
            r"목(?:이|가)?칼칼(?:해요|해|하다|하고|하네요)?",
            r"목(?:이|가)?따가(?:워요|워|움|와요|워서)?",
            r"목(?:이|가)?아파(?:요)?",
            r"목(?:이|가)?아프(?:다|네요|네)?",
            r"목(?:이|가)?부었(?:어요|어|네요|네|음)?",
            r"목부음",
            r"목(?:이)?붓(?:다|어|어요)?",
            r"목(?:이)?쉬었(?:어요|어|음|네요)?",
            r"목쉼",
            r"기침(?:이|을)?(?:나요|나|나와요|나와|남|난다)",
            r"가래가(?:나와요|나와|나요|나|껴요|껴|있어요|있어|많아요|많아)?",
            r"인후통(?:이|을|증상|증상이)?",
            r"목감기(?:증상|증상이|걸린것같아요|인것같아요)?",
        ),
    ),
    (
        "nose_cold",
        _symptom_sentence_patterns(
            r"콧물이(?:나요|나|나와요|나와|흐르|흘러요|흘러)",
            r"코(?:가|이)?막혀(?:요|서)?",
            r"코(?:가|이)?막힘(?:이)?",
            r"코(?:가|이)?막혔(?:어요|어)?",
            r"재채기(?:가|를)?(?:나요|나|나와요|나와|해요|해)",
            r"코(?:가|이)?간질(?:간질|거려요|거려|거림|대요|대)?",
            r"비염(?:증상|증상이|이)?",
            r"알러지비염",
            r"코감기(?:약)?",
        ),
    ),
    (
        "stomach_pain",
        _symptom_sentence_patterns(
            r"위통(?:증|증상)?",
            r"위장통증(?:증상)?",
            r"위(?:가|이)?아파(?:요)?",
            r"위(?:가|이)?아프(?:다|네요|네)?",
            r"명치(?:쪽)?(?:이|가)?(?:아파(?:요)?|아프(?:다|네요|네)?|통증(?:이)?)",
            r"배(?:가|이)?(?:아파(?:요)?|아프(?:다|네요|네)?)",
            r"배탈(?:이나요|이나|이났어요|이났어|이에요|났어요|났어|이)?",
            r"배(?:가|이)?살살(?:아파요|아파|아프다|아프|거려요|거려)?",
            r"윗배(?:가|이)?(?:아파(?:요)?|아프(?:다|네요|네)?|통증(?:이)?)?",
            r"아랫배(?:가|이)?(?:아파(?:요)?|아프(?:다|네요|네)?|통증(?:이)?)?",
            r"설사",
            r"묽은변(?:을|이)?",
            r"복통(?:이|을)?",
            r"위경련(?:이|을)?",
        ),
    ),
    (
        "stomach_inflammation",
        _symptom_sentence_patterns(
            r"위염(?:증상|증상이|이)?",
            r"역류성식도염(?:증상|증상이|이)?",
            r"역류(?:성식도염)?",
            r"신물(?:이|이올라와요|이올라와|이올라옴|이올라오)?",
            r"속(?:이|가)?쓰려(?:요|서)?",
            r"속(?:이|가)?쓰림",
            r"속(?:이|가)?쓰려워(?:요)?",
            r"속(?:이|가)?더부룩(?:해요|해|하다|하고|하네요)?",
            r"더부룩(?:해요|해|하다|하네요)?",
            r"소화(?:가|이)?안돼(?:요|는|는데)?",
            r"소화(?:가|이)?안되(?:요|는|는데)?",
            r"소화불량(?:증상|증상이|이)?",
            r"체했(?:어요|어|다|네요|네)",
            r"체한(?:것같아요|것같아|것같음)?",
            r"체함",
            r"체했을때",
            r"울렁(?:거려요|거려|거림|대요|대|해요|해)?",
            r"메스꺼(?:워요|워|움|워서|워하다)?",
            r"구역(?:질)?(?:이|나요|나|해요|해)?",
            r"구토(?:가나요|가나|가)?",
            r"토할것같(?:아요|아|네요|네|음)?",
        ),
    ),
    (
        "comprehensive_cold",
        _symptom_sentence_patterns(
            r"감기기운(?:이있어요|이있어|이있는것같아요|이있는것같아|있는것같아요|이|을)?",
            r"몸살(?:이나요|이나|나요|났어요|났어|이|을)?(?:약)?",
            r"(?:몸이)?으슬으슬(?:해요|해|하다|하고|하네요)?",
            r"오한(?:이나요|이나|나요|이들어요|들어요|이)?",
        ),
    ),
    (
        "pain_fever",
        _symptom_sentence_patterns(
            r"머리(?:가|를)?(?:아파(?:요)?|아프(?:다|네요|네)?)",
            r"열(?:이|을)?나(?:요|네요|네)?",
            r"미열(?:이나요|이나|이)?",
            r"고열(?:이나요|이나|이에요|이)?",
            # '생리통'·'두통'·'치통'·'관절통' + '약'이 붙은 형태까지 같은 진통해열/소염제로 안내 (2026-12-23)
            r"생리통(?:이심해요|심해요|이있어요|있어요|이)?(?:약)?",
            r"두통(?:이심해요|심해요|이있어요|있어요|이)?(?:약)?",
            r"치통(?:이심해요|심해요|이있어요|있어요|이)?(?:약)?",
            r"관절통(?:이심해요|심해요|이있어요|있어요|이)?(?:약)?",
            r"이(?:가|를)?(?:아파(?:요)?|아프(?:다|네요|네)?)",
            r"관절(?:이|을)?(?:아파(?:요)?|아프(?:다|네요|네)?|시려요|시려|시큼해요)?",
        ),
    ),
)

# 증상 문장 매칭 앞에서 거르는 서비스·잡담 단어 ('소화가 안돼요'의 '돼요' 등 증상 표현에 붙는 말은 넣지 않는다)
_SYMPTOM_SENTENCE_BLOCK_WORDS = (
    "입금", "계좌", "도착", "배달", "배송", "주문", "취소", "환불", "교환", "주소", "영수증",
    "결제", "카드", "현금", "할인", "포장", "주차", "직원", "약사", "상담", "예약", "기사",
    "위치", "지도", "전화", "번호", "영업", "휴무", "문의", "질문", "답변", "사진", "조제",
    "병원", "진료", "처방", "클리닉", "안녕", "감사",
)


def _parse_symptom_sentence(text: Any) -> dict | None:
    """'위가 아파요'·'명치쪽이 아파요'·'목이 칼칼해요'처럼 짧은 단일 증상 문장인지 판별한다.

    입력 전체(띄어쓰기·문장부호 무시)가 증상 표현 하나와 정확히 맞을 때만 반환하고,
    '위통이 너무 심해서 피가 나요'·'위가 쪼이듯이 아픈가요?' 같은 서술형·복합 상담 문장은 None.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if ai_chat.is_pharmacist_connect_request(raw) or ai_chat.is_delivery_fee_question(raw):
        return None
    if ai_chat.is_compounded_request(raw) or ai_chat.is_hospital_recommendation_question(raw):
        return None
    if ai_chat.mentions_child_keyword(raw) or ai_chat.has_child_age(raw) or ai_chat.is_under3_child_inquiry(raw):
        return None
    compact = _normalize_name(raw)
    if not compact or len(compact) > MAX_QUERY_LENGTH:
        return None
    if any(word in compact for word in _SYMPTOM_SENTENCE_BLOCK_WORDS):
        return None
    if any(word in compact for word in _INTENT_WORDS):
        return None
    for group, patterns in _SYMPTOM_SENTENCE_GROUPS:
        for pattern in patterns:
            if pattern.fullmatch(compact):
                return {"group": group, "raw": raw, "query": raw, "compact": compact}
    return None


def _momsal_headache_cores(tokens: list[str]) -> list[str]:
    """'몸살약'·'두통약'·'몸살'·'두통'에서 끝의 '약'·'제'·'증상'을 떼고 기본 키워드만 남긴다."""
    cores: list[str] = []
    for token in tokens or []:
        tok = str(token or "").strip()
        if not tok:
            continue
        stripped = True
        while stripped and len(tok) > 2:
            stripped = False
            for suffix in ("증상", "약", "제"):
                if tok.endswith(suffix) and len(tok) - len(suffix) >= 2:
                    tok = tok[: -len(suffix)]
                    stripped = True
                    break
        if tok:
            cores.append(tok)
    return cores


def _parse_momsal_headache_query(text: Any) -> dict | None:
    """'몸살, 두통'·'두통, 몸살'·'몸살약 두통약'처럼 몸살(+두통) 키워드 조합인지 판별한다."""
    parsed = _parse_category_terms(text)
    if parsed is None:
        return None
    cores = _momsal_headache_cores(parsed["tokens"])
    if not cores or "몸살" not in cores:
        return None
    if not all(core in _MOMSAL_HEADACHE_CORE_KEYWORDS for core in cores):
        return None
    return parsed


def _lookup_momsal_headache(parsed: dict, dk_client: Any) -> dict:
    """몸살(+두통) 키워드 — 종합감기약과 진통해열/소염제 카테고리를 함께 안내한다 (2026-12-23 연욱님 요청)."""
    categories: list[str] = []
    for keyword_tuple, fallback in (
        (("종합감기",), COMPREHENSIVE_COLD_CATEGORY_FALLBACK),
        (("진통해열", "소염제"), PAIN_FEVER_CATEGORY_FALLBACK),
    ):
        category = _find_cold_category(dk_client, keyword_tuple, fallback)
        if category and category not in categories:
            categories.append(category)
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": build_found_reply(categories),
        "categories": categories,
        "category_products": [{"category": name, "products": []} for name in categories],
        "matched_products": [],
        "ingredient_family": "몸살·두통",
        "query": parsed["query"],
        "match_source": "momsal_headache_keyword",
    }


def _lookup_pain_fever(parsed: dict, dk_client: Any) -> dict:
    """진통해열 증상 문장 — 배달K '진통해열/소염제' 카테고리 1개만 한 줄로 안내한다."""
    category = _find_cold_category(dk_client, ("진통해열", "소염제"), PAIN_FEVER_CATEGORY_FALLBACK)
    return {
        "found": True,
        "code": CODE_FOUND,
        "reply": MEDICINE_FOUND_SINGLE_TEMPLATE.format(category=category),
        "categories": [category],
        "category_products": [{"category": category, "products": []}],
        "matched_products": [],
        "ingredient_family": "진통해열·소염",
        "query": parsed["query"],
        "match_source": "pain_fever_sentence",
    }


def _lookup_symptom_sentence(parsed: dict, dk_client: Any) -> dict:
    """짧은 자연어 증상 문장 → 해당 증상 카테고리 1개만 한 줄로 안내한다 (Claude 0회)."""
    group = parsed["group"]
    if group == "throat_cough":
        result = _lookup_throat_cough(parsed, dk_client)
    elif group == "nose_cold":
        result = _lookup_nose_cold(parsed, dk_client)
    elif group == "stomach_pain":
        result = _lookup_stomach_pain(parsed, dk_client)
    elif group == "stomach_inflammation":
        result = _lookup_stomach_inflammation(parsed, dk_client)
    elif group == "comprehensive_cold":
        result = _lookup_comprehensive_cold(parsed, dk_client)
    else:
        return _lookup_pain_fever(parsed, dk_client)
    result["match_source"] = f"{group}_sentence"
    return result


# ---------------------------------------------------------------------------
# ⑪ 배달K 실시간 카테고리명·설명글 · 메뉴 설명 매칭 (2026-12-23 연욱님 요청)
#   "카테고리에 있는 문구 손님이 치면 바로 안내" · "전체메뉴 상품, 메뉴설명글씨 다 스캔해놔"
#   "카테고리 밑에 증상이 적혀있고 약 메뉴설명에도 증상있는데 속쓰림 질문했는데 카테고리 추천 왜 안해줘?"
#   - 카테고리명: get_categories() 실시간 목록에서 자동 매칭(수동 등록 없음) — 이름 우선
#   - 카테고리 설명글: 이름에 없으면 카테고리 아래 증상 설명글(desc → description)로 즉시 매칭(API 1회 · 0.1초 이내)
#   - 메뉴 설명: 전체 상품 설명글을 15분 TTL 인메모리 인덱스로 스캔(저부하 · 백그라운드 워밍)
# ---------------------------------------------------------------------------

# 문장형 증상 설명으로 보이는 표현 — 카테고리명/설명 매칭으로 보내지 않고 직원 대기로 넘긴다.
#   예: "머리가 아파요", "설사가 멈추지 않아요", "배가 너무 아프고 설사해요", "설사해요"
_CATEGORY_SENTENCE_HINTS = (
    "아파", "아프", "아픈", "나요", "해요", "해여", "멈추", "계속", "심해", "불편", "때문",
    "같아", "같은", "싶어", "싶은", "했어", "했는데", "냈어", "났어", "먹었", "먹고", "발라",
    "바르", "붙이", "붙여", "뿌리", "뿌려", "생겼", "있는데", "없는데", "는데", "네요", "더라",
    "던데", "잖아", "하면", "하니까", "해서", "인데", "요즘", "어제",
    "어요", "아요", "워요", "고요", "나고", "러워", "가려", "두드러", "간지러", "아니라",
)

# 카테고리 설명글(증상 안내)에만 나오는 일반 안내어 — 이 말만으로는 카테고리를 안내하지 않는다 (설명 매칭 오탐 방지)
#   예: 조제약 설명 "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다"
_GENERIC_CATEGORY_TOKENS = (
    "증상별", "증상", "가격", "정해진", "금액", "추천", "상비약", "미만", "이상", "의사", "진료",
    "항생제", "가루약", "알약", "가능", "불가", "조제", "교환", "취소", "환불", "불편함", "불편",
    "종합적인", "종합", "적인", "일때", "때", "등", "세", "필수", "냉장보관", "선불", "예약", "주문",
    "문의", "상담", "신중하게", "주세요", "해주세요", "입니다", "합니다", "보세요", "및", "후", "만",
    "로", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "시",
)
_GENERIC_CATEGORY_TOKENS_SORTED = tuple(sorted(set(_GENERIC_CATEGORY_TOKENS), key=len, reverse=True))
# 검색어가 일반 안내어뿐인지 판단할 때는 2글자 이상 토큰만 뗀다 — '가래'·'피로' 같은 2글자 증상 단어를 망가뜨리지 않도록
_GENERIC_CATEGORY_WORDS_SORTED = tuple(t for t in _GENERIC_CATEGORY_TOKENS_SORTED if len(t) >= 2)
_SINGLE_CHAR_GENERIC_TOKENS = frozenset(t for t in _GENERIC_CATEGORY_TOKENS if len(t) == 1)

# 카테고리명·설명 매칭 후보가 되면 안 되는 너무 포괄적인 조각 단어 (1개만 있는 입력은 오탐 위험)
_CATEGORY_STOPWORDS = (
    "영업", "배달", "시간", "카드", "주차", "직원", "약사", "상담", "제품", "성인", "어린이",
    "일반", "약", "기타", "증상", "추천", "이상", "이하", "포함", "전용", "세", "약국",
    "주문", "결제", "현금", "배송", "도착", "취소", "환불", "포장", "할인", "영수증", "계좌",
    "입금", "주소", "위치", "지도", "전화", "번호", "예약", "사진", "문의", "질문", "답변",
    "안녕", "감사", "네", "예", "아니요", "오늘", "내일", "지금", "어디", "언제", "얼마",
    "어떻게", "뭐", "무엇", "가능", "되나요", "돼요", "진료", "병원", "처방",
) + _GENERIC_CATEGORY_TOKENS

# 카테고리명·설명 매칭에서 검색어 정리 시 떼어 내는 요청·구어 표현 (길이 긴 것부터)
_CATEGORY_IGNORABLE_TOKENS = tuple(sorted({
    "주세요", "주실수있나요", "주시겠어요", "원해요", "원해", "부탁드려요", "부탁해요", "부탁",
    "줘", "해줘", "해주세요", "하나요", "한가요", "인가요", "일까요", "일까", "입니다", "이요",
    "은요", "는요", "인데요", "이에요", "예요", "사고싶어요", "사고싶어", "필요해요", "필요한데", "필요",
    "알려주세요", "알려줘", "알려주실수있나요", "알려", "어떤게", "뭐가",
}, key=len, reverse=True))


def _category_match_tokens(raw: str) -> list[str]:
    """카테고리명·메뉴 설명 매칭용 검색 토큰 — 질문 어미·요청 표현만 떼고 서술형 어미('해요')는 남긴다."""
    spaced = re.sub(r"[^0-9a-z가-힣]+", " ", str(raw or "").lower())
    tokens: list[str] = []
    for token in spaced.split():
        if token in _FILLER_WORDS or token in _CATEGORY_IGNORABLE_TOKENS:
            continue
        tok = token
        changed = True
        while tok and changed:
            changed = False
            for marker in _MARKER_TOKENS_SORTED:
                if tok == marker:
                    tok = ""
                    changed = True
                    break
                if tok.endswith(marker):
                    tok = tok[: -len(marker)]
                    changed = True
                    break
            if changed:
                continue
            for ignorable in _CATEGORY_IGNORABLE_TOKENS:
                if tok == ignorable:
                    tok = ""
                    changed = True
                    break
                if tok.endswith(ignorable) and len(tok) - len(ignorable) >= 2:
                    tok = tok[: -len(ignorable)]
                    changed = True
                    break
        if not tok or tok in _FILLER_WORDS or tok in _CATEGORY_IGNORABLE_TOKENS:
            continue
        for particle in _TRAILING_PARTICLES:
            if len(tok) >= 3 and tok.endswith(particle) and len(tok) - len(particle) >= 2:
                tok = tok[: -len(particle)]
                break
        if not tok or tok in _FILLER_WORDS or tok in _CATEGORY_IGNORABLE_TOKENS:
            continue
        tokens.append(tok)
    return tokens


def _parse_category_terms(text: Any) -> dict | None:
    """카테고리명·메뉴 설명 매칭에 쓸 검색어를 뽑는다. 대상이 아니면 None (직원 대기·기존 규칙으로)."""
    raw = str(text or "").strip()
    if not raw:
        return None
    # 직원 연결·배달비·조제약·병원 추천·어린이 문의는 기존 규칙이 우선
    if ai_chat.is_pharmacist_connect_request(raw) or ai_chat.is_delivery_fee_question(raw):
        return None
    if ai_chat.is_compounded_request(raw) or ai_chat.is_hospital_recommendation_question(raw):
        return None
    if ai_chat.mentions_child_keyword(raw) or ai_chat.has_child_age(raw) or ai_chat.is_under3_child_inquiry(raw):
        return None
    compact_raw = _compact(raw)
    if any(word in compact_raw for word in _NON_MEDICINE_WORDS):
        return None
    tokens = _category_match_tokens(raw)
    if not tokens:
        return None
    query = " ".join(tokens)
    compact = "".join(tokens)
    if len(compact) < 2 or len(compact) > MAX_QUERY_LENGTH or len(tokens) > MAX_QUERY_TOKENS:
        return None
    if not re.search(r"[a-z가-힣]", compact):
        return None
    if any(word in compact for word in _INTENT_WORDS):
        return None
    if compact in _CATEGORY_STOPWORDS or _is_generic_category_term(compact):
        return None
    if any(hint in compact for hint in _CATEGORY_SENTENCE_HINTS):
        return None
    if all(tok in _CATEGORY_STOPWORDS or _is_generic_category_term(tok) for tok in tokens):
        return None
    return {"raw": raw, "tokens": tokens, "query": query, "compact": compact}


def _match_terms(compact: str) -> list[str]:
    """검색어 후보: 전체 → '~약/~제'를 뗀 어간 (예: 콧물약→콧물, 진통제→진통, 설사약→설사, 수면제→수면)."""
    terms = [compact]
    for suffix in ("약", "제"):
        if compact.endswith(suffix) and len(compact) - len(suffix) >= 2:
            stem = compact[: -len(suffix)]
            if stem not in _CATEGORY_STOPWORDS and stem not in terms:
                terms.append(stem)
    return terms


def _visible_categories(dk_client: Any) -> list[dict]:
    """배달K 실시간 카테고리 목록(숨김 제외) — 이름과 카테고리 아래 증상 설명글(description) 포함."""
    getter = getattr(dk_client, "get_categories", None)
    if not callable(getter):
        return []
    try:
        data = getter()
    except Exception:  # noqa: BLE001 - 카테고리 조회 실패는 기존 이름/상품 조회로 폴백
        log.warning("배달K 카테고리 목록 조회 실패 — 카테고리명 안내 생략")
        return []
    categories = data.get("categories") if isinstance(data, dict) else None
    result: list[dict] = []
    for category in categories or []:
        if not isinstance(category, dict) or category.get("is_hidden"):
            continue
        name = str(category.get("name") or "").strip()
        if name:
            result.append({
                "id": str(category.get("id") or ""),
                "name": name,
                "description": str(category.get("description") or "").strip(),
                "grid_name": str(category.get("grid_name") or "").strip(),
            })
    return result


def _is_generic_category_term(term: str) -> bool:
    """일반 안내어(증상·가격·조제·교환 등)만으로 된 검색어인지 — 설명글 매칭 오탐 방지."""
    residual = str(term or "")
    for token in _GENERIC_CATEGORY_WORDS_SORTED:
        residual = residual.replace(token, "")
    return len(residual) < 2 or all(ch in _SINGLE_CHAR_GENERIC_TOKENS for ch in residual)


def _category_description_symptom_chunks(description: str) -> list[str]:
    """카테고리 설명글에서 증상 키워드만 남긴다 — 조제·교환·가격 같은 일반 안내어는 빼고 본다.

    예: '속쓰림, 소화불량, 복부팽만,구토,구역 증상' → ['속쓰림', '소화불량', '복부팽만', '구토', '구역']
    """
    text = str(description or "")
    if not text.strip():
        return []
    chunks: list[str] = []
    for raw_chunk in re.split(r"[,\n/·!()\[\]]+", text):
        norm = _normalize_name(raw_chunk)
        if not norm:
            continue
        residual = norm
        for token in _GENERIC_CATEGORY_WORDS_SORTED:
            residual = residual.replace(token, "")
        if re.search(r"\d", residual):
            continue  # '30kg이상' 같은 용량·나이 조건은 증상 키워드가 아니다
        stripped_digits = re.sub(r"\d+", "", residual)
        if len(residual) < 2 or not stripped_digits or all(ch in _SINGLE_CHAR_GENERIC_TOKENS for ch in stripped_digits):
            continue
        if residual in _CATEGORY_STOPWORDS or residual in _GENERIC_CATEGORY_TOKENS:
            continue
        if residual not in chunks:
            chunks.append(residual)
    return chunks


def _match_categories_by_description(terms: list[str], categories: list[dict]) -> list[str]:
    """카테고리 아래 증상 설명글(description)에 검색어가 있는 카테고리를 배달K 순서대로 돌려준다."""
    for term in terms:
        if not term or len(term) < 2 or _is_generic_category_term(term):
            continue
        if term in _CATEGORY_STOPWORDS or term in _GENERIC_CATEGORY_TOKENS:
            continue
        matched: list[str] = []
        for category in categories:
            chunks = _category_description_symptom_chunks(category.get("description") or "")
            if not chunks:
                continue
            if any(term in chunk or chunk in term for chunk in chunks):
                name = category["name"]
                if name not in matched:
                    matched.append(name)
        if matched:
            return matched
    return []


def _match_categories_by_terms(terms: list[str], category_names: list[str]) -> list[str]:
    """정규화한 카테고리명에 검색어가 포함되는 카테고리를 배달K 순서대로 돌려준다."""
    for term in terms:
        if not term:
            continue
        matched = [name for name in category_names if term in _normalize_name(name)]
        if matched:
            return matched
    return []


def _category_name_result(matched: list[str], query: str, *, source: str = "") -> dict:
    """카테고리명만 안내하는 응답 (단일: 한 줄 / 복수: '• 카테고리명' 목록)."""
    category_products = [{"category": name, "products": []} for name in matched]
    result = {
        "found": True,
        "code": CODE_FOUND,
        "reply": build_found_reply(matched),
        "categories": list(matched),
        "category_products": category_products,
        "matched_products": [],
        "ingredient_family": "카테고리",
        "query": query,
    }
    if source:
        result["match_source"] = source
    return result


def _lookup_category_name(parsed: dict, dk_client: Any) -> dict | None:
    """배달K 실시간 카테고리명·설명글 매칭 — '지사제'·'감기약'·'소화제'·'변비약'·'파스' 등.

    1) 카테고리 이름(name) 일치 우선
    2) 이름에 없으면 카테고리 아래 증상 설명글(description) 일치 — API 1회로 즉시 동작
       예: '속쓰림'·'소화불량'·'복부팽만' → 제산제/역류성식도염/소화제
    """
    categories = _visible_categories(dk_client)
    if not categories:
        return None
    names = [category["name"] for category in categories]
    terms = _match_terms(parsed["compact"])
    matched = _match_categories_by_terms(terms, names)
    if matched:
        return _category_name_result(matched, parsed["query"], source="category_name")
    matched_by_description = _match_categories_by_description(terms, categories)
    if matched_by_description:
        return _category_name_result(matched_by_description, parsed["query"], source="category_description")
    return None


# ---- 전체메뉴 설명 인덱스 (5분 TTL · 백그라운드 데몬 스레드 워밍) -----------------------------

MENU_INDEX_TTL = 300.0            # 5분 — 사장님이 배달K 설명을 고치면 빠르게 반영
MENU_INDEX_SCAN_DELAY = 0.02      # 상품 상세 요청 사이 간격(초) — 배달K 부하 최소화
MENU_INDEX_MAX_PRODUCTS = 1500
MENU_INDEX_TOP_CATEGORIES = 3
MENU_INDEX_TOP_PRODUCTS = 4
MENU_INDEX_AUTO_WARM = True       # 요청 시 인덱스가 없으면 백그라운드 데몬 스레드로 워밍(테스트에서는 끈다)

_MENU_INDEX_LOCK = threading.Lock()
_MENU_INDEX: dict[str, Any] = {
    "shop_id": "",
    "built_at": 0.0,
    "entries": [],
    "loading": False,
}


def reset_menu_index() -> None:
    """메뉴 설명 인덱스를 비운다 (테스트·매장 변경 시)."""
    with _MENU_INDEX_LOCK:
        _MENU_INDEX.update(shop_id="", built_at=0.0, entries=[], loading=False)


def cached_menu_descriptions() -> dict[str, str]:
    """전체메뉴 설명 인덱스에 캐시된 상품 id → 배달K 설명 원문 (네트워크 요청 없음).

    인덱스가 없거나 TTL(5분)이 지났으면 빈 dict — 호출부는 배달K를 기다리지 않고 다른 원문
    (상품명 괄호·카테고리 설명)으로 그대로 표시한다.
    """
    with _MENU_INDEX_LOCK:
        entries = list(_MENU_INDEX["entries"])
        built_at = float(_MENU_INDEX["built_at"])
    if not entries or (time.monotonic() - built_at) >= MENU_INDEX_TTL:
        return {}
    return {
        str(entry.get("id") or ""): str(entry.get("description") or "")
        for entry in entries
        if isinstance(entry, dict) and entry.get("id")
    }


def _menu_index_is_ready(dk_client: Any) -> bool:
    shop_id = str(getattr(dk_client, "shop_id", "") or "")
    with _MENU_INDEX_LOCK:
        entries = _MENU_INDEX["entries"]
        if not entries or _MENU_INDEX["shop_id"] != shop_id:
            return False
        return (time.monotonic() - float(_MENU_INDEX["built_at"])) < MENU_INDEX_TTL


def _collect_menu_products(dk_client: Any, category_names: list[str]) -> list[dict]:
    """배달K 메뉴 노출 상품 목록(상품 상세 없이 id·이름·카테고리만)."""
    getter = getattr(dk_client, "get_all_products", None)
    if callable(getter):
        try:
            snapshot = getter()
            if isinstance(snapshot, tuple):
                snapshot = snapshot[0]
            products = list((snapshot or {}).get("products") or [])
            if products:
                return products
        except Exception:  # noqa: BLE001
            log.warning("전체 상품 스냅샷 조회 실패 — 카테고리별 상품 목록으로 대체")
    products: list[dict] = []
    items_getter = getattr(dk_client, "get_category_items", None)
    if callable(items_getter):
        for name in category_names:
            try:
                data = items_getter(name)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(data, dict):
                continue
            for item in data.get("items") or []:
                if isinstance(item, dict):
                    entry = dict(item)
                    entry.setdefault("category_name", name)
                    products.append(entry)
    return products


def _build_menu_index(dk_client: Any) -> list[dict]:
    """전체메뉴 상품 이름·카테고리·메뉴 설명글을 순차 스캔해 인덱스 항목을 만든다."""
    categories = _visible_categories(dk_client)
    category_names = [category["name"] for category in categories]
    name_by_id = {category["id"]: category["name"] for category in categories if category["id"]}
    products = _collect_menu_products(dk_client, category_names)
    desc_getter = getattr(dk_client, "get_menu_description", None)
    detail_getter = getattr(dk_client, "get_product_detail", None)
    entries: list[dict] = []
    seen: set[str] = set()
    for product in products[:MENU_INDEX_MAX_PRODUCTS]:
        if not isinstance(product, dict):
            continue
        if product.get("is_display") is False:
            continue  # 판매중지 상품은 메뉴에 노출되지 않는다
        pid = str(product.get("id") or "").strip()
        name = str(product.get("name") or "").strip()
        if not pid or not name or pid in seen:
            continue
        seen.add(pid)
        category_id = str(product.get("category_id") or "").strip()
        category_name = str(product.get("category_name") or name_by_id.get(category_id) or "").strip()
        description = str(product.get("description") or "")
        if not description:
            try:
                if callable(desc_getter):
                    description = str(desc_getter(pid) or "")
                elif callable(detail_getter):
                    detail = detail_getter(pid)
                    if isinstance(detail, dict):
                        description = str(detail.get("description") or "")
            except Exception:  # noqa: BLE001 - 상세 1개 실패는 건너뛰고 계속
                description = ""
            if MENU_INDEX_SCAN_DELAY and (callable(desc_getter) or callable(detail_getter)):
                time.sleep(MENU_INDEX_SCAN_DELAY)
        tags = str(product.get("tags") or "")
        name_norm = _normalize_name(name)
        desc_norm = _normalize_name(" ".join([tags, description]))
        entries.append({
            "id": pid,
            "name": name,
            "category_id": category_id,
            "category_name": category_name,
            "name_norm": name_norm,
            "desc_norm": desc_norm,
            "text_norm": name_norm + desc_norm,
            "description": description,
        })
    return entries


def _menu_index_warm_worker(dk_client: Any) -> None:
    try:
        entries = _build_menu_index(dk_client)
        if entries:
            with _MENU_INDEX_LOCK:
                _MENU_INDEX.update(
                    shop_id=str(getattr(dk_client, "shop_id", "") or ""),
                    built_at=time.monotonic(),
                    entries=entries,
                )
    except Exception:  # noqa: BLE001 - 스캔 실패 시 기존 이름/카테고리 검색으로 폴백
        log.warning("전체메뉴 설명 인덱스 스캔 실패 — 기존 이름/카테고리 검색으로 폴백")
    finally:
        with _MENU_INDEX_LOCK:
            _MENU_INDEX["loading"] = False


def warm_menu_description_index(dk_client: Any, *, background: bool = True) -> bool:
    """전체메뉴 설명 인덱스를 준비한다(이미 최신이면 재사용).

    background=True → 데몬 스레드로 스캔하고 바로 반환(서버·요청 지연 없음).
    background=False → 동기 스캔(테스트·수동 검증).
    """
    if _menu_index_is_ready(dk_client):
        return True
    with _MENU_INDEX_LOCK:
        if _MENU_INDEX["loading"]:
            return False
        _MENU_INDEX["loading"] = True
    if background:
        threading.Thread(
            target=_menu_index_warm_worker,
            args=(dk_client,),
            name="woori-menu-desc-index",
            daemon=True,
        ).start()
        return False
    _menu_index_warm_worker(dk_client)
    return _menu_index_is_ready(dk_client)


def _rank_description_matches(entries: list[dict], term: str, query_tokens: list[str]) -> list[dict]:
    """메뉴 설명에 검색어가 있는 상품이 많이 모인 카테고리 상위 1~3개 (일반약 카테고리 우선)."""
    counts: dict[str, int] = {}
    products: dict[str, list[str]] = {}
    order: dict[str, int] = {}
    for entry in entries:
        if not term or term not in entry["text_norm"]:
            continue
        category = entry["category_name"]
        if not category:
            continue
        if category not in order:
            order[category] = len(order)
        counts[category] = counts.get(category, 0) + 1
        bucket = products.setdefault(category, [])
        if len(bucket) < MENU_INDEX_TOP_PRODUCTS:
            display = _clean_display_name(entry["name"], query_tokens) or entry["name"]
            if display and display not in bucket:
                bucket.append(display)
    if not counts:
        return []
    top_count = max(counts.values())
    # 설명에 우연히 한 번 스친 카테고리(예: 부작용 설명)는 빼고, 상위 빈도에 준하는 카테고리만
    min_count = min(top_count, max(2, top_count // 4))
    ranked: list[tuple[float, int, int, str]] = []
    for category, count in counts.items():
        if count < min_count:
            continue
        score = count * (0.5 if "조제약" in category else 1.0)
        ranked.append((score, count, order[category], category))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [
        {"category": category, "products": products.get(category, [])}
        for _score, _count, _order, category in ranked[:MENU_INDEX_TOP_CATEGORIES]
    ]


def _lookup_menu_description(parsed: dict, dk_client: Any) -> dict | None:
    """메뉴 설명글 인덱스 매칭 — '위산'·'숙취'·'근육통'·'가래약' 등.

    ('콧물'·'코막힘'·'재채기'·'코감기' / '위통'·'복통'·'설사' / '위염'·'속쓰림'·'소화불량'
     키워드는 앞의 맞춤 규칙이 먼저 처리한다)
    """
    if not _menu_index_is_ready(dk_client):
        # 인덱스가 없으면 백그라운드에서 스캔만 시작하고 이번 요청은 기존 검색 결과로 답한다.
        if MENU_INDEX_AUTO_WARM:
            warm_menu_description_index(dk_client, background=True)
        return None
    with _MENU_INDEX_LOCK:
        entries = list(_MENU_INDEX["entries"])
    for term in _match_terms(parsed["compact"]):
        category_products = _rank_description_matches(entries, term, parsed["tokens"])
        if category_products:
            result = {
                "found": True,
                "code": CODE_FOUND,
                "reply": build_found_reply(category_products),
                "categories": [group["category"] for group in category_products],
                "category_products": category_products,
                "matched_products": [
                    product for group in category_products for product in group["products"]
                ],
                "ingredient_family": term,
                "query": parsed["query"],
                "match_source": "menu_description",
            }
            return result
    return None


# ---------------------------------------------------------------------------
# 🔎 오타 유사 약명 제안 ('테라프루 있나요?' → "혹시 테라플루 말씀하시나요?")
#   정확한 검색·카테고리 매칭으로 못 찾아 '해당 약은 저희 약국에 없습니다.'로 가기 전에
#   판매 중인 배달K 메뉴 상품명(과 브랜드 토큰)을 한글 자모 분해 후 difflib.SequenceMatcher
#   비율로 비교해 아주 비슷한 약 이름이 있으면 그 이름을 제안한다.
#   · 전체 이름 유사도 — 글자 수가 같은 오타 ('테라프루' ↔ '테라플루')
#   · 접두(앞부분) 유사도 — 붙여 쓴 합성 상품명의 앞부분만 짧게 친 오타 ('헤머' ↔ '해머캔디')
# ---------------------------------------------------------------------------

def _decompose_hangul_jamo(text: Any) -> str:
    """한글을 초성·중성·종성 자모로 분해한 문자열 — 영문·숫자는 소문자 그대로 남긴다."""
    out: list[str] = []
    for ch in str(text or "").lower():
        code = ord(ch)
        if _HANGUL_JAMO_BASE <= code <= _HANGUL_JAMO_LAST:
            index = code - _HANGUL_JAMO_BASE
            cho = index // 588
            jung = (index % 588) // 28
            jong = index % 28
            out.append(_HANGUL_CHOSEONG[cho])
            out.append(_HANGUL_JUNGSEONG[jung])
            if jong:
                out.append(_HANGUL_JONGSEONG[jong])
        elif ch.isalnum():
            out.append(ch)
    return "".join(out)


def _jamo_similarity(query: str, candidate: str) -> float:
    """두 문자열을 한글 자모로 분해해 비교한 유사도(0.0~1.0)."""
    q = _decompose_hangul_jamo(query)
    c = _decompose_hangul_jamo(candidate)
    if not q or not c:
        return 0.0
    return difflib.SequenceMatcher(None, q, c).ratio()


def _same_choseong_family(first: str, second: str) -> bool:
    """두 초성 자모가 같거나 된소리·거센소리 같은 계열인지 (ㄱ/ㄲ/ㅋ, ㄷ/ㄸ/ㅌ, ㅂ/ㅃ/ㅍ, ㅅ/ㅆ, ㅈ/ㅉ/ㅊ)."""
    if not first or not second:
        return False
    if first == second:
        return True
    group = _SUGGESTION_CHOSEONG_FAMILY.get(first)
    return bool(group) and group == _SUGGESTION_CHOSEONG_FAMILY.get(second)


def _is_prefix_typo_guarded(query_norm: str) -> bool:
    """접두 오타 비교를 하면 안 되는 검색어인지 — 증상·신체 부위·대상·일반 명사·알려진 미보유 약·처방약."""
    if not query_norm:
        return True
    if _is_excluded_message(query_norm):
        return True
    if query_norm in _PREFIX_TYPO_GUARD_WORDS:
        return True
    if query_norm in _CATEGORY_STOPWORDS or _is_generic_category_term(query_norm):
        return True
    if any(word in query_norm for word in _NON_MEDICINE_WORDS):
        return True
    if any(word in query_norm for word in _SYMPTOM_WORDS):
        return True
    if any(name in query_norm for name in _KNOWN_UNAVAILABLE_NAMES):
        return True
    if ai_chat.is_generic_medicine_noun(query_norm):
        return True
    if _is_prescription_only_inquiry(query_norm):
        return True
    return False


def _prefix_typo_similarity(
    query_norm: str, query_jamo: str, candidate: dict, *, guarded: bool | None = None
) -> float:
    """후보 이름의 앞 len(query_norm) 글자와 검색어의 자모 유사도 — 접두(앞부분) 오타용.

    붙여 쓴 합성 상품명의 앞부분만 짧게 친 경우(예: '헤머'↔'해머캔디', '타이래'↔'타이레놀', '케토'↔'케토톱')를
    잡는다. 전체 이름끼리 비교하면 '헤머'(ㅎㅔㅁㅓ) vs '해머캔디'(ㅎㅐㅁㅓㅋㅐㄴㄷㅣ)가 0.4615 로 떨어져
    임계값(0.75)에 못 미치기 때문이다.

    오탐을 막기 위해 전체 이름 비교보다 엄격한 기준을 쓴다.
    - 후보 이름이 검색어보다 길 때만 (앞부분을 떼어 낼 수 있을 때)
    - 2글자 검색어: 첫 글자 초성이 같거나 같은 소리 계열(ㄱ/ㄲ/ㅋ 등)일 때만, 접두 자모 유사도 >= 0.75
    - 3글자 이상: 접두 자모 유사도 >= 0.78
    - 증상·신체 부위·대상어·일반 명사·알려진 미보유 약·처방약 문의는 접두 비교를 하지 않는다.
      (guarded 로 미리 계산한 결과를 넘길 수 있다 — 후보마다 다시 검사하지 않도록)
    기준에 못 미치면 0.0을 돌려준다.
    """
    if len(query_norm) < SUGGESTION_PREFIX_MIN_QUERY_LENGTH:
        return 0.0
    candidate_norm = str(candidate.get("norm") or "")
    if len(candidate_norm) <= len(query_norm):
        return 0.0
    if guarded is None:
        guarded = _is_prefix_typo_guarded(query_norm)
    if guarded:
        return 0.0
    prefix_jamo = _decompose_hangul_jamo(candidate_norm[: len(query_norm)])
    if len(prefix_jamo) < 2 or len(query_jamo) < 2:
        return 0.0
    if len(query_norm) == 2 and not _same_choseong_family(query_jamo[0], prefix_jamo[0]):
        return 0.0
    if len(query_norm) == 2:
        threshold = SUGGESTION_PREFIX_THRESHOLD_SHORT
    else:
        threshold = SUGGESTION_PREFIX_THRESHOLD_DEFAULT
    score = difflib.SequenceMatcher(None, query_jamo, prefix_jamo).ratio()
    return score if score >= threshold else 0.0


def _is_same_suggestion_name(candidate: dict, chosen: dict) -> bool:
    """이미 고른 제안과 같은 약의 다른 표기인지 — 이름이 같거나 한쪽이 다른 쪽의 앞부분

    (예: '까마그라' ↔ '까마그라 100mg', '해머캔디' ↔ '해머캔디 오리지널')이면 두 번째 후보로 또 보여주지 않는다.
    """
    left = str(candidate.get("norm") or "")
    right = str(chosen.get("norm") or "")
    if not left or not right:
        return False
    return left == right or left.startswith(right) or right.startswith(left)


def _is_suggestion_on_sale(product: dict) -> bool:
    """오타 제안 후보가 지금 판매 중(주문 가능) 상품인지."""
    return not _suggestion_availability(product)


def _suggestion_availability(product: dict) -> str:
    """오타 제안 후보 상품의 주문 가능 상태 — 판매 중이면 "", 아니면 '준비중'/'품절'/'판매중지'.

    오타 제안 자체는 배달K에 등록된 전체 상품(숨김·판매 꺼짐·준비중·품절 포함)을 대상으로 하되
    (2026-12-29 연욱님 요청 — '이소티넌 있나요?' → '혹시 이소티논 말씀하시나요?'),
    제안을 '네'로 확인했을 때 주문할 수 없는 상품이면 그 상태를 함께 안내한다.
    """
    label = str(product.get("is_order_label") or "").strip()
    if product.get("is_display") is False or product.get("is_order") is False:
        if label and label != "지금배달가능":
            return label
        return "판매중지"
    status = str(product.get("status") or "").strip()
    if status and status != "판매중":
        return status
    if product.get("in_stock") is False or product.get("is_sold_out") is True:
        return "품절"
    if product.get("is_stock") and product.get("stock") is not None:
        try:
            if int(product.get("stock") or 0) <= 0:
                return "품절"
        except (TypeError, ValueError):
            pass
    return ""


def _suggestion_variants(display: str) -> list[tuple[str, bool]]:
    """상품 표시명에서 비교할 이름 후보(전체 표시명 · 첫 브랜드 토큰 · 제형 접미사 뗀 토큰)를 만든다."""
    variants: list[tuple[str, bool]] = [(display, False)]
    tokens = [str(t) for t in str(display or "").split() if str(t).strip()]
    if not tokens:
        return variants
    first = tokens[0]
    first_norm = _normalize_name(first)
    if len(first_norm) >= SUGGESTION_MIN_LENGTH:
        variants.append((first, True))
    base_tokens, suffix = _split_dosage_suffix([first])
    if suffix and base_tokens:
        base = "".join(base_tokens)
        if len(_normalize_name(base)) >= SUGGESTION_MIN_LENGTH and _normalize_name(base) != first_norm:
            variants.append((base, True))
    return variants


def _menu_suggestion_candidates(dk_client: Any) -> list[dict]:
    """오타 제안 후보 — 배달K에 등록된 전체 상품(숨김·준비중·품절 포함)의 상품명과 브랜드 토큰.

    같은 이름·카테고리에 판매 중 상품과 준비중/품절 상품이 함께 있으면 판매 중 상품을 쓴다.
    """
    categories = _visible_categories(dk_client)
    category_names = [category["name"] for category in categories]
    name_by_id = {category["id"]: category["name"] for category in categories if category.get("id")}
    products = _collect_menu_products(dk_client, category_names)
    candidates: list[dict] = []
    index_by_key: dict[tuple[str, str], int] = {}
    for index, product in enumerate(products):
        if not isinstance(product, dict):
            continue
        raw_name = str(product.get("name") or "").strip()
        if not raw_name:
            continue
        display = _clean_display_name(raw_name) or raw_name
        if len(_normalize_name(display)) < SUGGESTION_MIN_LENGTH:
            continue
        category = str(product.get("category_name") or "").strip()
        if not category:
            category = name_by_id.get(str(product.get("category_id") or ""), "")
        availability = _suggestion_availability(product)
        for variant, is_brand in _suggestion_variants(display):
            variant_norm = _normalize_name(variant)
            if len(variant_norm) < SUGGESTION_MIN_LENGTH:
                continue
            if ai_chat.is_generic_medicine_noun(variant_norm):
                continue  # '감기'·'약' 같은 일반 명사는 약 이름 제안에서 뺀다
            key = (variant_norm, _normalize_name(category))
            candidate = {
                "label": variant,
                "norm": variant_norm,
                "jamo": _decompose_hangul_jamo(variant_norm),
                "category": category,
                "is_brand": is_brand,
                "order": index,
                "product_id": str(product.get("id") or ""),
                "availability": availability,
            }
            existing = index_by_key.get(key)
            if existing is not None:
                previous = candidates[existing]
                if previous["availability"] and not availability:
                    candidate["order"] = previous["order"]
                    candidates[existing] = candidate  # 판매 중 상품 후보 우선
                continue
            index_by_key[key] = len(candidates)
            candidates.append(candidate)
    return candidates


def _find_typo_suggestions(parsed: dict, dk_client: Any) -> list[dict]:
    """손님 검색어와 자모 유사도가 높은 판매 중 메뉴 이름 1~2개를 돌려준다. 없으면 빈 목록.

    점수 = max(전체 이름 자모 유사도, 접두(앞부분) 자모 유사도).
    - 전체 이름 비교: '테라프루'↔'테라플루'처럼 글자 수가 같은 오타
    - 접두 비교: '헤머'↔'해머캔디', '타이레'↔'타이레놀'처럼 붙여 쓴 합성 상품명의 앞부분만 짧게 친 오타
      (전체 비교보다 엄격한 기준 — _prefix_typo_similarity 참고)
    알려진 미보유 약(졸피뎀 등)과 처방약 문의(독감약·코로나약 등)는 오타 제안을 하지 않는다.
    """
    query_norm = _normalize_name(parsed.get("compact") or parsed.get("query") or "")
    if len(query_norm) < SUGGESTION_MIN_LENGTH:
        return []
    # 알려진 미보유 약·처방약 문의는 오타 제안을 건너뛰고 기존 '없습니다/병원 처방' 안내로 넘긴다
    if any(name in query_norm for name in _KNOWN_UNAVAILABLE_NAMES):
        return []
    if _is_prescription_only_inquiry(query_norm):
        return []
    query_jamo = _decompose_hangul_jamo(query_norm)
    if not query_jamo:
        return []
    threshold = SUGGESTION_THRESHOLD_SHORT if len(query_norm) <= 2 else SUGGESTION_THRESHOLD_DEFAULT
    prefix_guarded = _is_prefix_typo_guarded(query_norm)
    scored: list[dict] = []
    for candidate in _menu_suggestion_candidates(dk_client):
        if candidate["norm"] == query_norm:
            continue  # 정확히 같은 이름은 검색에서 이미 찾았어야 한다
        full_score = difflib.SequenceMatcher(None, query_jamo, candidate["jamo"]).ratio()
        prefix_score = _prefix_typo_similarity(query_norm, query_jamo, candidate, guarded=prefix_guarded)
        score = max(full_score, prefix_score)
        if score >= threshold:
            scored.append({**candidate, "score": round(score, 4)})
    if not scored:
        return []
    scored.sort(key=lambda c: (-c["score"], 0 if not c["availability"] else 1, len(c["norm"]), c["order"]))
    best = scored[0]
    selected = [best]
    for candidate in scored[1:]:
        if len(selected) >= SUGGESTION_MAX_CANDIDATES:
            break
        if best["score"] - candidate["score"] > SUGGESTION_SCORE_GAP:
            break
        if any(_is_same_suggestion_name(candidate, chosen) for chosen in selected):
            continue
        selected.append(candidate)
    suggestions: list[dict] = []
    for chosen in selected:
        item = {
            "product_name": chosen["label"],
            "category_name": chosen["category"],
            "score": chosen["score"],
        }
        if chosen.get("availability"):
            # 주문할 수 없는 상품(준비중·품절·판매중지)이면 확인('네') 응답에서 그 상태를 안내한다
            item["availability"] = chosen["availability"]
        suggestions.append(item)
    return suggestions


def build_did_you_mean_reply(suggestions: list[dict]) -> str:
    """'혹시 {약명} 말씀하시나요?' — 후보가 2개면 이름을 함께 보여준다."""
    names = [str(item.get("product_name") or "").strip() for item in suggestions]
    names = [name for name in names if name]
    if not names:
        return ""
    return f"혹시 {', '.join(names)} 말씀하시나요?"


# 오타 제안 후속 응답 문구 — '네' 확인 / '아니요' 거절
TYPO_CONFIRMED_CATEGORY_TEMPLATE = "네! {product}은(는) 전체메뉴보기 → {category} 카테고리에서 확인하실 수 있어요."
TYPO_CONFIRMED_NO_CATEGORY_TEMPLATE = "네! 전체메뉴보기에서 {product}을(를) 확인하실 수 있어요."
TYPO_REJECTED_MESSAGE = "잠시만 기다려주세요. 직원을 연결하겠습니다."


def _korean_particle(word: str, *, with_final: str, without_final: str) -> str:
    """약 이름 끝 글자의 받침 유무에 따라 은/는 · 을/를 조사를 고른다."""
    for ch in reversed(str(word or "").strip()):
        code = ord(ch)
        if _HANGUL_JAMO_BASE <= code <= _HANGUL_JAMO_LAST:
            return with_final if (code - _HANGUL_JAMO_BASE) % 28 else without_final
        if ch.isalnum():
            return without_final
    return without_final


def build_typo_confirmed_reply(suggestion: dict) -> str:
    """오타 제안을 '네'로 확인했을 때의 안내 문구.

    - 판매 중 상품: 카테고리 안내
    - 준비중·품절·판매중지 상품: 지금 주문할 수 없다는 안내와 직원 문의 안내
    """
    product = str((suggestion or {}).get("product_name") or "").strip()
    category = str((suggestion or {}).get("category_name") or "").strip()
    availability = str((suggestion or {}).get("availability") or "").strip()
    if not product:
        return ""
    if availability:
        subject = _korean_particle(product, with_final="은", without_final="는")
        state = _korean_particle(availability, with_final="이라", without_final="라")
        return f"네! {product}{subject} 현재 {availability}{state} 지금 주문하실 수 없어요. 필요하시면 직원에게 문의해 주세요."
    if category:
        particle = _korean_particle(product, with_final="은", without_final="는")
        return f"네! {product}{particle} 전체메뉴보기 → {category} 카테고리에서 확인하실 수 있어요."
    particle = _korean_particle(product, with_final="을", without_final="를")
    return f"네! 전체메뉴보기에서 {product}{particle} 확인하실 수 있어요."


def _should_try_bare_typo_suggestion(parsed: dict) -> bool:
    """질문 표현('있나요?' 등) 없이 약 이름만 보낸 입력도 오타 약명 제안을 시도할지 판단한다.

    '라마실'·'카마그라'·'해모캔디'·'테라프루'처럼 약 이름만 던진 오타는 제안하되,
    '성인'·'증상' 같은 일반 안내어와 '좋아요'·'배고파요' 같은 대화 표현은 오탐 방지를 위해 뺀다.
    """
    compact = str(parsed.get("compact") or "")
    if not compact:
        return False
    if compact in _CATEGORY_STOPWORDS or _is_generic_category_term(compact):
        return False
    if compact.endswith(_BARE_TYPO_SKIP_ENDINGS):
        return False
    return True


def _lookup_did_you_mean(parsed: dict, dk_client: Any) -> dict | None:
    """정확히 못 찾은 약 이름이 오타였을 수 있으면 유사 약명 제안 결과를 돌려준다."""
    suggestions = _find_typo_suggestions(parsed, dk_client)
    if not suggestions:
        return None
    return {
        "found": False,
        "code": CODE_DID_YOU_MEAN,
        "reply": build_did_you_mean_reply(suggestions),
        "categories": [],
        "category_products": [],
        "matched_products": [],
        "query": parsed["query"],
        "suggestions": suggestions,
        "suggestion": suggestions[0],
    }


def _is_prescription_excluded_message(text: Any) -> bool:
    """처방 안내(병원에서 처방 받으세요)보다 먼저 처리해야 하는 서비스 문의인지.

    직원 연결·배달비·병원 추천 문의는 처방 안내로 가로채지 않는다.
    '독감조제약'·'어린이 독감조제약'처럼 조제약·아이 규칙에 걸리는 문구도 처방 안내가 먼저다(2026-12-29 연욱님 신고).
    """
    if ai_chat.is_pharmacist_connect_request(text):
        return True
    if ai_chat.is_delivery_fee_question(text):
        return True
    if ai_chat.is_hospital_recommendation_question(text):
        return True
    return False


def _is_prescription_only_inquiry(text: Any) -> bool:
    """'독감약·코로나약·독감조제약·코로나조제약·인플루엔자조제약·타미플루·팍스로비드' 같은 병원 처방약 문의인지 판별한다.

    - 띄어쓰기·기호를 무시하고 _PRESCRIPTION_ONLY_PHRASES 가 들어 있거나,
      독감·인플루엔자·코로나 + (조제/처방/치료/먹는/복용/경구/항바이러스/성인/어린이/유아/아기/소아/키즈 등 수식) + 약 종류
      패턴에 맞으면 True
    - '키트'가 들어간 질문(독감키트·코로나 키트·독감/코로나 키트·검사키트·자가키트 등)은 False
      (단, '키트가 아니라 독감약'처럼 키트를 부정하며 약을 묻는 문맥은 True)
    - '감기약'·'몸살약'·'종합감기약'·'감기조제약'·'코감기조제약'·'코로나19' 단독은 해당 없음
    """
    compact = _normalize_name(text)
    if not compact:
        return False
    if "키트" in compact and not any(neg in compact for neg in _KIT_NEGATION_PHRASES):
        return False
    if any(phrase in compact for phrase in _PRESCRIPTION_ONLY_PHRASES):
        return True
    return bool(_PRESCRIPTION_ONLY_PATTERN.search(compact))


def lookup_medicine_message(text: Any, dk_client: Any) -> dict | None:
    """약 이름 조회 — 배달K 실시간 메뉴 기준 카테고리 안내 또는 미보유 안내.

    우선순위
      0) 독감약·코로나약(치료제·처방약) — 키트·카테고리 설명글·오타 제안보다 먼저 '병원 처방' 안내
      1) 맞춤 규칙 (조제약·제조약 / 감기·코감기 / 위통·복통 / 위염·속쓰림·소화불량 / 덱시부프로펜·나프록센·이부프로펜·알러지약)
      2) 배달K 실시간 상품명 검색
      3) 배달K 실시간 카테고리명 매칭 (지사제·감기약·소화제·변비약·파스 등 — 카테고리 이름 일치 우선)
      4) 오타 유사 약명 제안 (질문 표현 유무와 무관하게 설명글 매칭보다 먼저 — '카마그라'→'까마그라')
      5) 배달K 카테고리 설명글(다래끼·인공눈물 등)·전체메뉴 설명글 인덱스 매칭(숙취·근육통·위산 등 — 1)의 맞춤 규칙 키워드는 1)에서 먼저 처리)
      6) 미보유 약 이름 안내 / 그 밖의 문의는 None(호출부가 직원 답변 대기로 넘긴다)
    배달K 조회 오류(DeliveryKError 등)는 호출부에서 잡아 직원 답변 대기로 처리한다.
    """
    # ⓪ 독감약·코로나약(치료제·처방약) 문의는 키트/카테고리 설명글·오타 제안보다 먼저
    #    "해당 약은 저희 약국에 없습니다. 병원에서 처방 받으세요."로 안내한다 (2026-12-29 연욱님 요청).
    #    '독감키트'·'코로나 키트'·'독감/코로나 키트'는 _is_prescription_only_inquiry 가 False 라 기존 키트 안내 유지.
    if _is_prescription_only_inquiry(text) and not _is_prescription_excluded_message(text):
        return {
            "found": False,
            "code": CODE_NOT_FOUND,
            "reply": PRESCRIPTION_REQUIRED_MESSAGE,
            "categories": [],
            "category_products": [],
            "matched_products": [],
            "query": str(text or "").strip(),
        }

    # ① 조제약·제조약 문의는 '전체메뉴 > 조제약 카테고리' 위치 안내로 처리한다 (Claude 0회 · 직원 대기 아님).
    compounded_parsed = _parse_compounded_query(text)
    if compounded_parsed is not None:
        return _lookup_compounded(compounded_parsed, dk_client)

    # ① 복합 감기 증상 키워드 조합(코+목/기침, 코+전신, 목/기침+전신 → 종합감기약 /
    #    목·기침만 2개 이상 → 기침,가래 목 감기약)은 코감기·단일 카테고리 규칙보다 먼저 검사한다.
    cold_combo = _parse_cold_symptom_combo(text)
    if cold_combo is not None:
        if cold_combo["multi_group"]:
            return _lookup_comprehensive_cold(cold_combo, dk_client)
        if cold_combo["throat_combo"]:
            return _lookup_throat_cough(cold_combo, dk_client)

    # ① 코감기 키워드(콧물·콧물약·코막힘·코막힘약·재채기·재채기약·코감기·코감기약) 문의는
    #    설명글 전체 스캔(종합감기약·기침,가래 목 감기약 등)까지 넘기지 않고
    #    배달K '코감기약/알러지비염/알러지약/코세척제' 카테고리 1개만 안내한다(2026-12-23 연욱님 요청).
    nose_cold_parsed = _parse_nose_cold_query(text)
    if nose_cold_parsed is not None:
        return _lookup_nose_cold(nose_cold_parsed, dk_client)

    # ① 위통·복통 키워드(위통·복통·위경련·설사·위통약·복통약·'위통, 복통' 등) 문의는
    #    배달K '설사 지사제/위경련 및 복통약' 카테고리 1개만 안내한다(2026-12-23 연욱님 요청).
    stomach_pain_parsed = _parse_stomach_pain_query(text)
    if stomach_pain_parsed is not None:
        return _lookup_stomach_pain(stomach_pain_parsed, dk_client)

    # ① 위염·속쓰림·소화불량 키워드(위염·위염증상·위염약·역류성식도염·속쓰림·소화불량·복부팽만·체함·구역·구토 등)
    #    문의는 배달K '제산제/역류성식도염/소화제' 카테고리 1개만 안내한다(2026-12-23 연욱님 요청).
    stomach_inflammation_parsed = _parse_stomach_inflammation_query(text)
    if stomach_inflammation_parsed is not None:
        return _lookup_stomach_inflammation(stomach_inflammation_parsed, dk_client)

    # ① 짧은 자연어 증상 문장('위가 아파요'·'명치쪽이 아파요'·'목이 칼칼해요'·'속이 쓰려요'·'머리가 아파요' 등)은
    #    해당 증상 카테고리 1개만 안내한다(2026-12-23 연욱님 요청).
    #    서술형·복합 상담('위통이 너무 심해서 피가 나요'·'위가 쪼이듯이 아픈가요?')은 걸러 기존 직원 대기로 보낸다.
    symptom_sentence = _parse_symptom_sentence(text)
    if symptom_sentence is not None:
        return _lookup_symptom_sentence(symptom_sentence, dk_client)

    # ① 몸살 + 두통 키워드 조합('몸살, 두통'·'두통, 몸살' 등) → 종합감기약 + 진통해열/소염제 함께 안내
    #    (몸살 단독은 위 symptom_sentence 의 comprehensive_cold 규칙이 두 카테고리를 함께 안내한다)
    momsal_headache = _parse_momsal_headache_query(text)
    if momsal_headache is not None:
        return _lookup_momsal_headache(momsal_headache, dk_client)

    # ① 성분·계열 동의어(이부펜·부르펜·이부프로펜 등)는 일반 약 이름 검색보다 먼저 계열 안내로 처리한다.
    # (배달K 검색에서 '이부펜'은 엉뚱한 상품이 걸리므로 계열 검색어로 다시 모아 성분을 확인한다)
    if _detect_ingredient_family(text) is not None:
        family_parsed = _parse_family_query(text)
        if family_parsed is None:
            return None
        return _lookup_family(family_parsed, dk_client)

    # ② 배달K 실시간 상품명 검색
    parsed = parse_medicine_query(text)
    if parsed is not None:
        tokens = parsed["tokens"]
        matched = _match_products(_search_items(dk_client, parsed["query"]), tokens)

        # '타이레놀정'·'타이레놀 시럽'처럼 제형 접미사가 붙어 검색이 안 되면 접미사를 떼고 한 번 더 찾는다.
        if not matched and parsed["dosage_suffix"] and parsed["base_query"]:
            matched = _match_products(_search_items(dk_client, parsed["base_query"]), parsed["base_tokens"])

        if matched:
            # 제형 접미사('정'·'시럽')를 뗀 검색어로 찾았으면 이름 정리 기준도 그 기본 이름으로 맞춘다.
            display_tokens = parsed["base_tokens"] if parsed["dosage_suffix"] else tokens
            category_products = _group_category_products(matched, display_tokens)
            return {
                "found": True,
                "code": CODE_FOUND,
                "reply": build_found_reply(category_products),
                "categories": [group["category"] for group in category_products],
                "category_products": category_products,
                "matched_products": [str(item.get("name") or "") for item in matched],
                "query": parsed["query"],
            }

    # ③ 배달K 실시간 카테고리명 매칭 — 카테고리 '이름'이 맞으면 바로 안내한다.
    #    설명글만 맞은 결과(category_description)는 ④ 오타 제안보다 뒤로 미룬다.
    category_terms = _parse_category_terms(text)
    category_description_result = None
    if category_terms is not None:
        category_result = _lookup_category_name(category_terms, dk_client)
        if category_result is not None:
            if category_result.get("match_source") != "category_description":
                return category_result
            category_description_result = category_result

    # ④ 오타 유사 약명 제안 — 전체메뉴 설명글 매칭(⑤)보다 먼저 실행한다.
    #    '카마그라'처럼 배달K 상품 태그·설명글에만 들어 있는 단어가 설명글 매칭으로 먼저 잡혀
    #    '혹시 까마그라 말씀하시나요?' 제안이 안 나오던 문제 수정 (2026-12-29 연욱님 신고).
    #    질문 표현('있나요?' 등) 없이 약 이름만 보낸 짧은 오타('라마실'·'해모캔디')도 여기서 제안한다.
    if parsed is not None and (
        parsed["has_marker"]
        or parsed["dosage_suffix"]
        or _should_try_bare_typo_suggestion(parsed)
    ):
        did_you_mean = _lookup_did_you_mean(parsed, dk_client)
        if did_you_mean is not None:
            return did_you_mean

    if category_description_result is not None:
        return category_description_result

    # ⑤ 배달K 전체메뉴 설명글 인덱스 매칭
    if category_terms is not None:
        description_result = _lookup_menu_description(category_terms, dk_client)
        if description_result is not None:
            return description_result

    if parsed is None:
        return None

    # ⑥ 배달K 에서 찾지 못했다 — 미보유로 단정해도 되는 경우에만 '없습니다'로 답한다.
    #  1) 상품 문의 표현(있나요/있어요/파나요/취급/재고/가격/얼마 등)이 있는 경우
    #  2) 제형 접미사로 끝나는 약 이름(예: '없는신약정')
    #  3) 알려진 미보유 약 이름(졸피뎀 등)
    # 그 밖의 짧은 단어는 직원 답변 대기로 넘긴다 (오탐 방지).
    compact = parsed["compact"]
    known_unavailable = any(name in compact for name in _KNOWN_UNAVAILABLE_NAMES)
    if parsed["has_marker"] or parsed["dosage_suffix"] or known_unavailable:
        return {
            "found": False,
            "code": CODE_NOT_FOUND,
            "reply": MEDICINE_NOT_FOUND_MESSAGE,
            "categories": [],
            "category_products": [],
            "matched_products": [],
            "query": parsed["query"],
        }
    return None
