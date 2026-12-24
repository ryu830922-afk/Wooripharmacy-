# -*- coding: utf-8 -*-
"""📝 배달 요청 메모 한국어 → 베트남어(기사 공유 화면용).

연욱님 요청(2026-12-24):
"문앞/맡기기 아니고 손님이 추가요청메모에 리셉션이나 경비실 이렇게 적어두면 문앞/맡기기 대신
 요청사항 메모 표시하고 요청사항 메모 없으면 맡겨주세요로 표시해줘 베트남 배달기사가 볼거니깐
 베트남어로 표시해줘"

- 기사 공유 화면(/driver/{order_id})은 베트남 배달기사가 본다 — 고객이 추가 요청 메모에 적은
  내용을 베트남어로 보여준다.
- 자주 쓰는 배달 메모(경비실 · 리셉션/프런트/로비 · 택배 보관함 · 문 앞 · 우편함 · 현관 ·
  도착 시 연락/전화 · 벨/초인종 · 잔돈 · 문 열어주세요 등)는 비용·지연 없는 결정론적 문구
  규칙으로 자연스러운 베트남어 문장을 만든다.
- 이미 베트남어/영어(한글 없음)면 그대로 돌려준다.
- 규칙으로 다 옮기지 못한 한글이 남을 때만 ANTHROPIC_API_KEY 가 있으면(선택) Claude 로 짧게
  번역해 메모리 캐시한다(타임아웃 1.2초 · 실패도 캐시해 폴링 때 반복 호출하지 않음).
  키가 없거나 실패하면 규칙 번역 결과를 그대로 돌려주고, 화면은 원문 한글을 작게 함께 보여준다.
"""

from __future__ import annotations

import os
import re
import threading
from functools import lru_cache
from typing import Any

# orders.HANDOFF_NOTE_PREFIX 와 같은 값 — orders 가 주문 메모 맨 앞에 붙이는 '[수령: ...]' 한 줄.
HANDOFF_NOTE_PREFIX = "[수령:"
MAX_NOTE_TRANSLATE_CHARS = 300

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f]")
_CLAUSE_SPLIT_RE = re.compile(r"\s*/\s*|\n+|,\s+|;\s*|(?<=[.!?~])\s+")
_TRAILING_PUNCT = ".~!?… \t"


def has_hangul(text: Any) -> bool:
    """한글(완성형·자모)이 하나라도 있으면 True."""
    return bool(_HANGUL_RE.search(str(text or "")))


def customer_request_note(note: Any) -> str:
    """주문 note 에서 서버가 맨 앞에 붙인 '[수령: ...]' 줄을 떼고 고객이 쓴 추가 요청 메모만 돌려준다.

    admin.html 의 stripHandoffNotePrefix 와 같은 규칙. 여러 줄이면 맨 앞 '[수령:' 줄(들)만 뗀다.
    """
    text = str(note or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    while text.startswith(HANDOFF_NOTE_PREFIX):
        nl = text.find("\n")
        text = "" if nl == -1 else text[nl + 1 :].strip()
    return text


# ---------------------------------------------------------------------------
# 결정론적 배달 메모 번역 규칙 (한국어 → 베트남어)
# ---------------------------------------------------------------------------

# (정규식, 베트남어 명사구, 앞에 붙는 조사) — 목록 순서가 겹칠 때 우선순위.
_LOCATION_SPECS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"현관\s*앞|현관앞|trước\s+cửa\s+chính", re.I), "trước cửa chính", ""),
    (
        re.compile(r"택배\s*보관함|무인\s*택배\s*함|택배\s*보관소|택배\s*함|보관함|tủ\s+giao\s+hàng", re.I),
        "tủ giao hàng",
        "tại ",
    ),
    (re.compile(r"우편함|hộp\s+thư", re.I), "hộp thư", "vào "),
    (
        re.compile(r"(?:방\s*)?문\s*앞|방문\s*앞|방문앞|방\s*앞|방앞|집\s*앞|집앞|문앞|trước\s+cửa", re.I),
        "trước cửa",
        "",
    ),
    (re.compile(r"경비실|가드실|세큐리티|phòng\s+bảo\s+vệ", re.I), "phòng bảo vệ", "tại "),
    (
        re.compile(
            r"리셉션(?:\s*데스크)?|프런트(?:\s*데스크)?|프론트(?:\s*데스크)?|로비|데스크|lễ\s+tân|quầy\s+lễ\s+tân",
            re.I,
        ),
        "lễ tân",
        "tại ",
    ),
    (re.compile(r"관리실|관리\s*사무실", re.I), "phòng quản lý", "tại "),
    (re.compile(r"카운터|quầy", re.I), "quầy", "tại "),
]

# '맡겨주세요 · 부탁드립니다 · 놔주세요 · 두고 가세요 · 넣어주세요' 같은 두고 가라는 동작.
_LEAVE_ACTION_RE = re.compile(
    r"맡겨|맡기|맡아|부탁|두고\s*가|두고가|놔\s*주|놔주|놓아\s*주|놓아주|놓고\s*가|놓고가|"
    r"넣어|놓아|갖다\s*놓|가져다\s*놓|놔\s*두|놓고\s*가"
)
# 위치 표현 뒤에 붙는 조사만 있어도 두고 가라는 뜻으로 본다 (예: '경비실에', '문 앞에').
_AT_LOCATION_HINT_RE = re.compile(r"(?:에|로|쪽에|앞에|위에)\s*(?:맡|두|놔|놓|넣|부탁)")
_NEG_LEAVE_RE = re.compile(
    r"맡기지\s*마|맡기지\s*말|두지\s*마|두지\s*말|놓지\s*마|놓지\s*말|놔\s*두지\s*마|"
    r"부탁하지\s*마|부탁하지\s*말|넣지\s*마|넣지\s*말|하지\s*마|하지\s*말"
)

_BELL_RE = re.compile(r"벨|초인종|인터폰|호출벨|doorbell|chuông", re.I)
_KNOCK_RE = re.compile(r"노크|문\s*두드|두드리|gõ\s*cửa", re.I)
_NEG_WORD_RE = re.compile(
    r"(?:누르지|누르지|울리지|두드리지|치지|하지)\s*마|"
    r"금지|말아|하지\s*말|누르면\s*안|"
    r"(?:^|[^A-Za-z])[xX](?:[^A-Za-z]|$)|"
    r"không|đừng|đứng",
    re.I,
)
_RING_ACTION_RE = re.compile(r"눌러|누르|울려|울리|노크|두드리|bấm|gõ", re.I)

_ARRIVAL_RE = re.compile(r"도착|khi\s+đến|đến\s+nơi", re.I)
_PHONE_RE = re.compile(r"전화|콜|gọi\s*điện|điện\s*thoại", re.I)
_CONTACT_RE = re.compile(r"연락|문자|카톡|zalo|메시지|liên\s*hệ|nhắn\s*tin|sms", re.I)
_MSG_RE = re.compile(r"문자|카톡|zalo|메시지|sms|nhắn\s*tin", re.I)
_NEG_CONTACT_RE = re.compile(
    r"(?:전화|연락|문자|콜)\s*(?:하지\s*마|하지\s*말|말아|금지|안\s*주|안\s*받|필요\s*없|필요없)|"
    r"(?:전화|연락)\s*no|đừng\s*(?:gọi|liên\s*hệ)",
    re.I,
)

_CHANGE_RE = re.compile(r"잔돈|tiền\s+lẻ|tiền\s+thừa", re.I)
_CHANGE_NEED_RE = re.compile(r"필요|있어|주세요|부탁|챙겨|준비|드려|cần|cho", re.I)

_OPEN_DOOR_RE = re.compile(r"(?:문\s*)?열어\s*주|열어주|문\s*열어|mở\s*cửa", re.I)
_CLOSE_DOOR_RE = re.compile(r"(?:문\s*)?닫아\s*주|닫아주|문\s*닫아|đóng\s*cửa", re.I)
_WAIT_RE = re.compile(r"기다려|기다리|잠시만|chờ", re.I)
_FLOOR_RE = re.compile(r"(지하\s*)?(\d+)\s*층|tầng\s*(?:hầm\s*)?(\d+)", re.I)
_STANDALONE_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"현관|cửa\s+chính", re.I), "Cửa chính"),
    (re.compile(r"우편함", re.I), "Hộp thư"),
    (re.compile(r"경비실", re.I), "Phòng bảo vệ"),
    (re.compile(r"리셉션|프런트|프론트|로비", re.I), "Lễ tân"),
    (re.compile(r"택배\s*보관함|보관함", re.I), "Tủ giao hàng"),
    (re.compile(r"문\s*앞|문앞|집\s*앞|집앞", re.I), "Trước cửa"),
]


def _cap(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    return text[0].upper() + text[1:]


def _floor_vi(clause: str) -> str:
    """'1층' → 'tầng 1', '지하 2층' → 'tầng hầm 2'."""
    m = _FLOOR_RE.search(clause)
    if not m:
        return ""
    if m.group(1):
        return f"tầng hầm {m.group(2)}"
    if m.group(2):
        return f"tầng {m.group(2)}"
    return f"tầng hầm {m.group(3)}" if "hầm" in m.group(0) else f"tầng {m.group(3)}"


def _find_locations(clause: str) -> list[tuple[int, int, str, str]]:
    """겹치지 않게 등장 순서대로 위치 표현을 찾는다 — (start, end, vi, prep)."""
    hits: list[tuple[int, int, str, str]] = []
    pos = 0
    while pos < len(clause):
        best: tuple[re.Match[str], str, str] | None = None
        for pat, vi, prep in _LOCATION_SPECS:
            m = pat.search(clause, pos)
            if m and (best is None or m.start() < best[0].start()):
                best = (m, vi, prep)
        if best is None:
            break
        m, vi, prep = best
        hits.append((m.start(), m.end(), vi, prep))
        pos = m.end() if m.end() > pos else pos + 1
    return hits


def _translate_clause_vi(clause: str) -> str | None:
    """한국어 한 조각을 베트남어로 바꾼다. 규칙에 없으면 None(원문 유지)."""
    c = clause.strip().strip(_TRAILING_PUNCT).strip()
    if not c:
        return ""
    if not has_hangul(c):
        return c

    # 1) 벨/초인종/노크
    if _BELL_RE.search(c) or _KNOCK_RE.search(c):
        target = "cửa" if _KNOCK_RE.search(c) and not _BELL_RE.search(c) else "chuông"
        if _NEG_WORD_RE.search(c):
            return f"Không bấm chuông" if target == "chuông" else "Không gõ cửa"
        if _RING_ACTION_RE.search(c):
            return "Vui lòng bấm chuông" if target == "chuông" else "Vui lòng gõ cửa"
        return "Không bấm chuông" if _NEG_WORD_RE.search(c) else None

    # 2) 도착 + 연락/전화
    if _ARRIVAL_RE.search(c) and (_PHONE_RE.search(c) or _CONTACT_RE.search(c)):
        if _NEG_CONTACT_RE.search(c):
            return "Không gọi điện khi đến nơi" if _PHONE_RE.search(c) else "Không cần liên hệ khi đến nơi"
        if _MSG_RE.search(c) and not _PHONE_RE.search(c):
            return "Vui lòng nhắn tin khi đến nơi"
        if _PHONE_RE.search(c):
            return "Vui lòng gọi điện khi đến nơi"
        return "Vui lòng liên hệ khi đến nơi"
    if _ARRIVAL_RE.search(c) and len(re.sub(r"[\s도착시하면후전때할에은는요!~.]", "", c)) == 0:
        return "Khi đến nơi"

    # 3) 전화/연락/문자만
    if _PHONE_RE.search(c) or _CONTACT_RE.search(c):
        if _NEG_CONTACT_RE.search(c):
            return "Không gọi điện" if _PHONE_RE.search(c) else "Không cần liên hệ"
        if _MSG_RE.search(c) and not _PHONE_RE.search(c):
            return "Vui lòng nhắn tin"
        if _PHONE_RE.search(c):
            return "Vui lòng gọi điện"
        return "Vui lòng liên hệ"

    # 4) 잔돈
    if _CHANGE_RE.search(c):
        return "Cần tiền lẻ" if _CHANGE_NEED_RE.search(c) else "Tiền lẻ"

    # 5) 문 열기/닫기 · 기다리기
    if _OPEN_DOOR_RE.search(c):
        return "Vui lòng mở cửa"
    if _CLOSE_DOOR_RE.search(c):
        return "Vui lòng đóng cửa"
    if _WAIT_RE.search(c):
        return "Vui lòng chờ"

    # 6) 위치 (+ 동작)
    hits = _find_locations(c)
    floor = _floor_vi(c)
    if len(hits) >= 2:
        uniq: list[tuple[str, str]] = []
        for _, _, vi, prep in hits:
            if (vi, prep) not in uniq:
                uniq.append((vi, prep))
        if len(uniq) >= 2:
            action = bool(_LEAVE_ACTION_RE.search(c) or _AT_LOCATION_HINT_RE.search(c) or _NEG_LEAVE_RE.search(c))
            if action:
                preps = {prep for _, prep in uniq}
                if len(preps) == 1:
                    body = next(iter(preps)) + " hoặc ".join(vi for vi, _ in uniq)
                else:
                    body = " hoặc ".join((prep + vi).strip() for vi, prep in uniq)
            else:
                body = " hoặc ".join(vi for vi, _ in uniq)
            if _NEG_LEAVE_RE.search(c):
                out = "Đừng để hàng " + body
            elif action:
                out = "Vui lòng để hàng " + body
            else:
                out = _cap(body)
            if floor:
                out += " " + floor
            return out
    if hits:
        _, _, vi, prep = hits[0]
        action = bool(_LEAVE_ACTION_RE.search(c) or _AT_LOCATION_HINT_RE.search(c))
        if action:
            out = ("Đừng để hàng " if _NEG_LEAVE_RE.search(c) else "Vui lòng để hàng ") + prep + vi
            if floor:
                out += " " + floor
            return out
        if _NEG_LEAVE_RE.search(c):
            return "Đừng để hàng " + prep + vi + ((" " + floor) if floor else "")
        # 위치만 적힌 짧은 메모 (예: '경비실', '1층 우편함') — 위치·층·조사 말고 다른 한글이 있으면 원문 유지.
        rest = c
        for s, e, _, _ in sorted(hits, key=lambda h: h[0], reverse=True):
            rest = rest[:s] + " " + rest[e:]
        rest = _FLOOR_RE.sub(" ", rest)
        rest = re.sub(r"[에은는이가도만의로써\s요!~.?!]", "", rest)
        if not has_hangul(rest):
            return _cap(vi) + ((" " + floor) if floor else "")

    # 7) 두고 가라는 동작만 (예: '맡겨주세요', '부탁드립니다')
    if _LEAVE_ACTION_RE.search(c) or _AT_LOCATION_HINT_RE.search(c):
        if _NEG_LEAVE_RE.search(c):
            return "Đừng để hàng lại"
        return "Vui lòng để hàng lại"

    # 8) 층만 · 현관만
    if floor:
        rest = _FLOOR_RE.sub(" ", c)
        rest = re.sub(r"[에은는이가도만의로써\s요!~.?!]", "", rest)
        if not has_hangul(rest):
            return _cap(floor)
    for pat, vi in _STANDALONE_HINTS:
        if pat.search(c):
            rest = pat.sub(" ", c)
            rest = re.sub(r"[에은는이가도만의로써\s요!~.?!]", "", rest)
            if not has_hangul(rest):
                return vi
    return None


@lru_cache(maxsize=512)
def _deterministic_translate(raw: str) -> str:
    """한국어 메모 전체를 규칙으로 번역 — 조각을 ' · ' 로 이어 붙인다."""
    pieces: list[str] = []
    for part in _CLAUSE_SPLIT_RE.split(raw):
        part = part.strip()
        if not part:
            continue
        vi = _translate_clause_vi(part)
        pieces.append(vi if vi else part.strip(_TRAILING_PUNCT).strip())
    return " · ".join(p for p in pieces if p)


# ---------------------------------------------------------------------------
# 선택: 규칙으로 못 옮긴 한글이 남을 때만 Claude 로 짧게 번역 (캐시 · 타임아웃)
# ---------------------------------------------------------------------------

_AI_TIMEOUT_SECONDS = 1.2
_AI_MODEL_DEFAULT = "claude-sonnet-5-5"  # ai_chat.DEFAULT_MODEL 과 같은 현행 alias
_AI_CACHE_MAX = 256
_AI_CACHE: dict[str, str] = {}
_AI_CACHE_LOCK = threading.Lock()

_AI_SYSTEM_PROMPT = (
    "You translate Korean delivery notes written by pharmacy customers into natural, concise "
    "Vietnamese for a Vietnamese delivery driver. Keep building names, room numbers and numbers "
    "unchanged. Reply with ONLY the Vietnamese translation — no quotes, no explanation. "
    "If the text is already Vietnamese or English, return it unchanged."
)


def _ai_translate_enabled() -> bool:
    flag = (os.getenv("DELIVERY_NOTE_AI_TRANSLATE") or "").strip().lower()
    if flag in ("0", "off", "false", "no"):
        return False
    return bool((os.getenv("ANTHROPIC_API_KEY") or "").strip())


def _call_anthropic_vi(text: str) -> str:
    """Anthropic SDK 호출 — 실패해도 예외를 밖으로 내보내지 않는다(테스트에서 이 함수를 바꿔 끼운다)."""
    key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not key:
        return ""
    model = (os.getenv("DELIVERY_NOTE_TRANSLATE_MODEL") or os.getenv("CLAUDE_MODEL") or "").strip()
    model = model or _AI_MODEL_DEFAULT
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=key, timeout=_AI_TIMEOUT_SECONDS, max_retries=0)
        response = client.messages.create(
            model=model,
            max_tokens=200,
            system=_AI_SYSTEM_PROMPT,
            # ai_chat 과 같은 모델 설정 — thinking 을 between_tools 로 끈다.
            thinking={"type": "between_tools"},
            messages=[{"role": "user", "content": text[:MAX_NOTE_TRANSLATE_CHARS]}],
        )
        blocks = getattr(response, "content", None) or []
        chunks = [str(getattr(b, "text", "") or "") for b in blocks]
        return " ".join(c for c in chunks if c).strip()
    except Exception:  # noqa: BLE001 - 번역 실패는 조용히 무시하고 규칙 번역으로 폴백
        return ""


def _ai_translate_vi(text: str) -> str:
    key = text.strip()
    if not key or not _ai_translate_enabled():
        return ""
    with _AI_CACHE_LOCK:
        cached = _AI_CACHE.get(key)
    if cached is not None:
        return cached
    candidate = ""
    raw = _call_anthropic_vi(key)
    candidate = raw.strip().strip('"').strip("'").strip()
    if not candidate or has_hangul(candidate) or len(candidate) > 400:
        candidate = ""
    with _AI_CACHE_LOCK:
        if len(_AI_CACHE) >= _AI_CACHE_MAX:
            _AI_CACHE.clear()
        _AI_CACHE[key] = candidate
    return candidate


def clear_translation_cache() -> None:
    """테스트용 — 결정론적·AI 번역 캐시를 모두 비운다."""
    _deterministic_translate.cache_clear()
    with _AI_CACHE_LOCK:
        _AI_CACHE.clear()


def translate_delivery_note_vi(note: Any) -> str:
    """고객 추가 요청 메모(한국어) → 베트남어(기사 공유 화면 배지용).

    - 빈 메모면 "".
    - 한글이 없으면(이미 베트남어/영어) 그대로 돌려준다.
    - 결정론적 문구 규칙으로 번역하고, 다 못 옮긴 한글이 남을 때만(키가 있으면) Claude 로 보완한다.
    """
    raw = customer_request_note(note)
    if not raw:
        return ""
    if not has_hangul(raw):
        return raw
    deterministic = _deterministic_translate(raw)
    if not has_hangul(deterministic):
        return deterministic
    ai = _ai_translate_vi(raw)
    if ai:
        return ai
    return deterministic
