# -*- coding: utf-8 -*-
"""🕗 우리약국 /chat 영업시간·영업 여부·배달 가능 시간 동적 자동 답변 (2027-01-02 연욱님 '이대로 적용').

승인된 4가지 경우 (베트남 시간 Asia/Ho_Chi_Minh · shop_holidays 임시 휴무일 반영):
1) open            — 월~토 08:00~21:40 (영업·배달 가능)
2) delivery_closed — 월~토 21:40~22:00 (매장 영업 중, 오늘 배달 주문만 마감)
3) closed          — 월~토 22:00~08:00 (영업시간 외)
4) holiday         — 일요일 정기휴무 또는 임시 휴무일(사유) + 다음 영업일 안내

검증:
- shop_policy.store_hours_auto_reply 4가지 문구·경계·임시 휴무일(연속 포함)·다음 영업일 계산
- ai_chat.is_store_hours_question 문장 변형(띄어쓰기·문장부호·높임말) 긍정/부정
- /api/chat 라우팅: AI 미호출 · 직원 연결(needs_staff) 없음 · 세션 저장 · AI 자동답변 ON/OFF 둘 다
- 기존 흐름 보존: 약·증상·배달비·직원 연결·주문/결제·인사·확인 메시지·사장님 직접 답변(staff_takeover)
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import ai_chat
import server
import shop_policy

VN_TZ = timezone(timedelta(hours=7))


def _vn(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=VN_TZ)


# 2027-01-04 월요일 / 2027-01-09 토요일 / 2027-01-03 일요일 (일요일 정기휴무 시작일)
MON = dict(year=2027, month=1, day=4)
SAT = dict(year=2027, month=1, day=9)
SUN = dict(year=2027, month=1, day=3)

OPEN_TEXT = (
    "네, 지금 영업 중입니다! 😊\n"
    "• 영업시간: 월~토 08:00~22:00\n"
    "• 배달 가능: 08:00~21:40 (예상 26~34분)\n"
    "• 일요일 정기휴무\n"
    "\n"
    "아래 [전체메뉴보기]에서 바로 주문하실 수 있어요."
)
DELIVERY_CLOSED_TEXT = (
    "매장은 22:00까지 열려 있지만, 오늘 배달 주문은 마감(21:40)되었습니다.\n"
    "방문 구매는 가능하며, 배달은 내일(일요일 제외) 08:00부터 다시 받습니다."
)
CLOSED_TEXT = (
    "지금은 영업시간이 아닙니다.\n"
    "• 영업시간: 월~토 08:00~22:00\n"
    "• 배달 가능: 08:00~21:40 · 일요일 정기휴무\n"
    "\n"
    "병원이나 응급상황이시면 아래 [병원 안내]·[응급상황] 버튼을 눌러 주세요."
)


# ---------------------------------------------------------------------------
# 가짜 Anthropic SDK — 호출되면 calls 에 기록 (영업시간 질문은 AI 호출 0회여야 한다)
# ---------------------------------------------------------------------------

class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeResponse:
    def __init__(self, content, stop_reason: str = "end_turn") -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.usage = SimpleNamespace(input_tokens=10, output_tokens=5)


class _FakeMessages:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.responses:
            raise AssertionError("영업시간 자동 답변 테스트인데 AI 가 호출되었습니다.")
        return self.responses.pop(0)


class _FakeAnthropic:
    def __init__(self, responses: list) -> None:
        self.messages = _FakeMessages(responses)


@pytest.fixture()
def install_fake(monkeypatch):
    def _install(responses: list) -> _FakeAnthropic:
        fake = _FakeAnthropic(responses)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
        monkeypatch.delenv("CLAUDE_MODEL", raising=False)
        monkeypatch.setattr(ai_chat.anthropic, "Anthropic", lambda **kwargs: fake)
        server.chat_service.reset_client()
        return fake

    return _install


def _user_msg(text: str, sid: str | None = None, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}]}
    if sid:
        payload["session_id"] = sid
    payload.update(extra)
    return payload


def _post(client, text: str, sid: str | None = None, **extra) -> dict:
    resp = client.post("/api/chat", json=_user_msg(text, sid, **extra))
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture()
def at(monkeypatch):
    """shop_policy.vn_now 를 원하는 베트남 시각으로 고정한다."""

    def _set(dt: datetime) -> datetime:
        monkeypatch.setattr(shop_policy, "vn_now", lambda: dt)
        return dt

    return _set


# ===========================================================================
# 1. shop_policy.store_hours_auto_reply — 4가지 경우와 경계
# ===========================================================================

def test_open_reply_exact_text_and_state():
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 12, 0))
    assert result["state"] == shop_policy.STORE_HOURS_STATE_OPEN == "open"
    assert result["reply"] == OPEN_TEXT
    assert result["reply"] == shop_policy.STORE_HOURS_REPLY_OPEN
    assert result["is_open"] is True and result["is_delivery_open"] is True
    assert result["is_weekly_holiday"] is False and result["is_custom_holiday"] is False


@pytest.mark.parametrize(
    "now",
    [
        _vn(2027, 1, 4, 8, 0, 0),       # 월 08:00 — 문 여는 시각
        _vn(2027, 1, 4, 8, 0, 1),
        _vn(2027, 1, 4, 12, 0, 0),
        _vn(2027, 1, 4, 21, 39, 59),    # 월 21:39:59 — 배달 주문 마지막 순간
        _vn(2027, 1, 9, 8, 0, 0),       # 토 08:00
        _vn(2027, 1, 9, 21, 39, 59),    # 토 21:39:59
    ],
)
def test_open_boundaries(now):
    result = shop_policy.store_hours_auto_reply(now)
    assert result["state"] == "open", now
    assert result["reply"] == OPEN_TEXT


def test_delivery_closed_exact_text_weekday():
    # 월요일 21:40:00 — 매장은 22:00까지, 배달은 마감. 내일(화)이 영업일이라 승인 문구 그대로
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 21, 40, 0))
    assert result["state"] == shop_policy.STORE_HOURS_STATE_DELIVERY_CLOSED == "delivery_closed"
    assert result["reply"] == DELIVERY_CLOSED_TEXT
    assert result["is_open"] is False and result["is_delivery_open"] is False
    assert result["next_open_date"] == "2027-01-05"


@pytest.mark.parametrize(
    "now",
    [
        _vn(2027, 1, 4, 21, 40, 0),     # 21:40:00 경계 — 배달 마감 시작
        _vn(2027, 1, 4, 21, 40, 1),
        _vn(2027, 1, 4, 21, 59, 59),    # 22:00 직전까지
        _vn(2027, 1, 8, 21, 40, 0),     # 금요일 21:40 → 내일(토) 영업일
    ],
)
def test_delivery_closed_boundaries(now):
    result = shop_policy.store_hours_auto_reply(now)
    assert result["state"] == "delivery_closed", now
    assert result["reply"] == DELIVERY_CLOSED_TEXT


def test_delivery_closed_saturday_says_monday_not_tomorrow():
    # 토요일 21:45 → 내일은 일요일 정기휴무라 '내일(일요일 제외)' 대신 실제 다음 영업일 월요일을 알려준다
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 9, 21, 45))
    assert result["state"] == "delivery_closed"
    assert result["reply"].endswith("방문 구매는 가능하며, 배달은 월요일 08:00부터 다시 받습니다.")
    assert "내일(일요일 제외)" not in result["reply"]
    assert result["next_open_date"] == "2027-01-11"


def test_delivery_closed_skips_temporary_holiday_tomorrow():
    # 월 21:45 + 화요일 임시 휴무 → 배달은 수요일 08:00부터
    result = shop_policy.store_hours_auto_reply(
        _vn(2027, 1, 4, 21, 45), {"2027-01-05": "약사 교육"}
    )
    assert result["state"] == "delivery_closed"
    assert result["reply"].endswith("배달은 수요일 08:00부터 다시 받습니다.")
    assert result["next_open_date"] == "2027-01-06"


def test_delivery_closed_long_holiday_uses_date_label():
    # 화~월(6일) 연속 임시 휴무 → 다음 영업일이 7일 뒤라 날짜로 표기
    holidays = {f"2027-01-{d:02d}": "설 연휴" for d in range(5, 11)}
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 21, 45), holidays)
    assert result["state"] == "delivery_closed"
    assert "배달은 1월 11일(월요일) 08:00부터 다시 받습니다." in result["reply"]


def test_closed_reply_exact_text():
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 22, 0, 0))
    assert result["state"] == shop_policy.STORE_HOURS_STATE_CLOSED == "closed"
    assert result["reply"] == CLOSED_TEXT
    assert result["reply"] == shop_policy.STORE_HOURS_REPLY_CLOSED
    assert result["is_open"] is False and result["is_delivery_open"] is False


@pytest.mark.parametrize(
    "now",
    [
        _vn(2027, 1, 4, 22, 0, 0),      # 22:00:00 경계 — 영업 종료
        _vn(2027, 1, 4, 22, 0, 1),
        _vn(2027, 1, 4, 23, 59, 59),
        _vn(2027, 1, 4, 0, 0, 0),       # 자정
        _vn(2027, 1, 4, 7, 59, 59),     # 08:00 직전까지
        _vn(2027, 1, 9, 7, 30, 0),      # 토요일 이른 아침
        _vn(2027, 1, 9, 22, 30, 0),     # 토요일 밤
    ],
)
def test_closed_boundaries(now):
    result = shop_policy.store_hours_auto_reply(now)
    assert result["state"] == "closed", now
    assert result["reply"] == CLOSED_TEXT


def test_sunday_weekly_holiday_reply_and_next_monday():
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 3, 12, 0))
    assert result["state"] == shop_policy.STORE_HOURS_STATE_HOLIDAY == "holiday"
    assert result["is_weekly_holiday"] is True and result["is_custom_holiday"] is False
    assert result["reply"] == (
        "오늘은 휴무일(일요일 정기휴무)입니다.\n"
        "다음 영업일(월요일 08:00)에 다시 문 엽니다!"
    )


def test_sunday_is_holiday_even_during_daytime_hours():
    # 일요일 10:00(영업시간 안)에도 휴무일 안내
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 3, 10, 0))
    assert result["state"] == "holiday"
    assert "일요일 정기휴무" in result["reply"]


def test_temporary_holiday_with_reason_shows_reason():
    result = shop_policy.store_hours_auto_reply(
        _vn(2027, 1, 4, 12, 0), [{"date": "2027-01-04", "reason": "약사 교육"}]
    )
    assert result["state"] == "holiday"
    assert result["is_custom_holiday"] is True and result["holiday_reason"] == "약사 교육"
    assert result["reply"] == (
        "오늘은 휴무일(약사 교육)입니다.\n"
        "다음 영업일(화요일 08:00)에 다시 문 엽니다!"
    )


def test_temporary_holiday_empty_reason_uses_임시_휴무():
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 12, 0), {"2027-01-04": ""})
    assert result["state"] == "holiday"
    assert result["reply"] == (
        "오늘은 휴무일(임시 휴무)입니다.\n"
        "다음 영업일(화요일 08:00)에 다시 문 엽니다!"
    )


def test_temporary_holiday_evening_still_holiday_not_delivery_closed():
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 21, 45), {"2027-01-04": "내부 행사"})
    assert result["state"] == "holiday"
    assert "오늘은 휴무일(내부 행사)입니다." in result["reply"]


def test_temporary_holiday_on_sunday_overrides_weekly_label():
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 3, 12, 0), {"2027-01-03": "설비 점검"})
    assert result["state"] == "holiday"
    assert result["reply"].startswith("오늘은 휴무일(설비 점검)입니다.")


def test_consecutive_holidays_are_skipped_for_next_open_day():
    # 일요일 정기휴무 + 월요일 임시 휴무 → 다음 영업일은 화요일
    result = shop_policy.store_hours_auto_reply(
        _vn(2027, 1, 3, 12, 0), {"2027-01-04": "대체 휴무"}
    )
    assert result["state"] == "holiday"
    assert result["reply"] == (
        "오늘은 휴무일(일요일 정기휴무)입니다.\n"
        "다음 영업일(화요일 08:00)에 다시 문 엽니다!"
    )
    assert result["next_open_date"] == "2027-01-05"


def test_consecutive_weekday_holidays_skip_to_next_non_holiday():
    # 월~수 연속 임시 휴무 → 목요일
    holidays = {"2027-01-04": "임시 휴무", "2027-01-05": "임시 휴무", "2027-01-06": "임시 휴무"}
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 9, 0), holidays)
    assert result["reply"].endswith("다음 영업일(목요일 08:00)에 다시 문 엽니다!")
    assert result["next_open_date"] == "2027-01-07"


def test_next_open_day_label_uses_date_when_a_week_or_more_away():
    # 월요일(오늘)부터 다음 화요일까지 연속 임시 휴무(일요일 포함) → 8일 뒤 화요일은 날짜로 표기
    holidays = {f"2027-01-{d:02d}": "임시 휴무" for d in range(4, 12)}
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 4, 9, 0), holidays)
    assert result["state"] == "holiday"
    assert result["reply"].endswith("다음 영업일(1월 12일(화요일) 08:00)에 다시 문 엽니다!")
    assert result["next_open_date"] == "2027-01-12"


def test_holiday_reply_skips_following_sunday():
    # 토요일 임시 휴무 → 다음 날 일요일(정기휴무)도 건너뛰고 월요일
    result = shop_policy.store_hours_auto_reply(_vn(2027, 1, 9, 12, 0), {"2027-01-09": "재고 정리"})
    assert result["state"] == "holiday"
    assert result["reply"] == (
        "오늘은 휴무일(재고 정리)입니다.\n"
        "다음 영업일(월요일 08:00)에 다시 문 엽니다!"
    )


def test_store_hours_auto_reply_timezone_conversion_and_naive_datetime():
    # UTC 01:00 = 호치민 월요일 08:00 → 영업·배달 가능
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 1, 0, tzinfo=timezone.utc))["state"] == "open"
    # UTC 14:40 = 호치민 월요일 21:40 → 배달만 마감
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 14, 40, tzinfo=timezone.utc))["state"] == "delivery_closed"
    # UTC 15:00 = 호치민 월요일 22:00 → 영업시간 외
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 15, 0, tzinfo=timezone.utc))["state"] == "closed"
    # 타임존 없는 시각은 호치민 시간으로 간주
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 7, 59))["state"] == "closed"
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 8, 0))["state"] == "open"
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 21, 40))["state"] == "delivery_closed"
    assert shop_policy.store_hours_auto_reply(datetime(2027, 1, 4, 22, 0))["state"] == "closed"


def test_store_hours_auto_reply_default_uses_vn_now_and_registered_holidays(monkeypatch, at):
    at(_vn(2027, 1, 4, 12, 0))
    assert shop_policy.store_hours_auto_reply()["state"] == "open"
    # provider 에 등록된 오늘 임시 휴무일이 있으면 holiday
    monkeypatch.setattr(
        shop_policy, "_holidays_provider", lambda: [{"date": "2027-01-04", "reason": "임시 점검"}]
    )
    result = shop_policy.store_hours_auto_reply()
    assert result["state"] == "holiday"
    assert "오늘은 휴무일(임시 점검)입니다." in result["reply"]
    # 내일 모레 연속 휴무일도 다음 영업일 계산에 반영
    monkeypatch.setattr(
        shop_policy,
        "_holidays_provider",
        lambda: [{"date": "2027-01-04", "reason": "임시 점검"}, {"date": "2027-01-05", "reason": "임시 점검"}],
    )
    assert shop_policy.store_hours_auto_reply()["reply"].endswith("다음 영업일(수요일 08:00)에 다시 문 엽니다!")


def test_next_business_day_helper_from_saturday_and_sunday():
    assert shop_policy.next_business_day(_vn(2027, 1, 9, 22, 0)).isoformat() == "2027-01-11"  # 토 → 월
    assert shop_policy.next_business_day(_vn(2027, 1, 3, 12, 0)).isoformat() == "2027-01-04"  # 일 → 월
    assert shop_policy.next_business_day(_vn(2027, 1, 8, 12, 0)).isoformat() == "2027-01-09"  # 금 → 토


# ===========================================================================
# 2. ai_chat.is_store_hours_question — 긍정/부정 문장 판별
# ===========================================================================

SHOULD_MATCH = [
    "영업하나요",
    "영업 하나요",
    "영업하나여",
    "영업해요?",
    "영업함?",
    "영업중인가요",
    "영업 중",
    "영업중이에요",
    "지금 영업해요?",
    "오늘 영업해요",
    "문 열었나요",
    "문열었나요",
    "열었나요",
    "문 여나요",
    "오픈했나요",
    "오늘 하나요",
    "오늘 여나요",
    "몇 시까지 하나요",
    "몇시까지 해요",
    "몇 시에 열어요",
    "몇 시에 닫아요",
    "몇 시에 오픈해요?",
    "몇시부터 해요",
    "언제까지 해요?",
    "언제 열어요?",
    "언제 문 닫아요?",
    "영업시간",
    "영업시간 알려줘",
    "영업시간이 언제예요?",
    "영업 및 배달시간",
    "영업시간 언제까지예요?",
    "배달시간",
    "배달시간 알려주세요",
    "지금 배달 되나요",
    "배달 돼요?",
    "배달 가능해요?",
    "배달 몇 시까지",
    "배달 언제부터 해요?",
    "오늘 배달 돼요?",
    "배달 마감했나요?",
    "오늘 휴무인가요",
    "휴무인가요",
    "오늘 휴일인가요?",
    "닫았나요",
    "쉬나요",
    "쉬어요?",
    "일요일에 하나요?",
    "일요일 영업하나요?",
    "일요일에도 영업하나요",
    "토요일 몇시까지 해요?",
    "주말에 하나요?",
    "내일 영업해요?",
    "공휴일 영업하나요?",
    "약사님 영업하나요?",
    "사장님 몇 시까지 하나요?",
    "안녕하세요 영업시간 언제예요?",
    "혹시 지금 문 열었어요?",
    "지금 여나요?",
    "영업 안 하시나요?",
    "영업 안 해요?",
    "오늘 안 하나요?",
    "오늘 약국 여나요?",
    "지금 약국 여나요?",
    "약국 오늘 열어요?",
    "마감 시간 언제예요?",
    "마감 몇 시예요?",
    "아직 영업 중인가요?",
    "영업 끝나는 시간",
    "문 여는 시간",
    "닫는 시간",
    "Open now?",
    "Are you open?",
    "What time do you close?",
]

SHOULD_NOT_MATCH = [
    # 약·증상
    "타이레놀 있나요",
    "두통약 배달 되나요",
    "두통약 몇 시까지 먹나요",
    "영업시간에 먹는 약인가요?",
    "영업시간 안에 올게요 제가 뭘 먹어야 하나요",
    # 배달비·배달료
    "배달비 얼마예요",
    "배달료 얼마인가요?",
    "배달료 확인",
    "배달받을 장소 배달료 확인",
    "배송비 얼마예요?",
    # 직원 연결
    "직원 연결",
    "직원상담",
    "약국직원연결",
    # 주문·결제·주소·예약·포장
    "주문할게요",
    "주문 취소해주세요",
    "결제했어요",
    "입금했어요",
    "배달 주소 바꿀게요",
    "주문번호 알려줘",
    "주문 접수해 주세요",
    "오늘 주문할게요",
    "지금 주문 되나요?",
    "예약할게요",
    "포장 주문할게요",
    "포장 되나요",
    # 배달 도착 시각·기타
    "배달 언제 와요?",
    "배달 몇 시에 와요?",
    "몇 시에 도착해요?",
    "배달 얼마나 걸려요?",
    "카드 되나요?",
    "주차 되나요",
    "약국 어디예요?",
    "배달 주소 어디예요",
    "영업시간에 오면 주차 되나요?",
    # 인사·확인·감사
    "안녕하세요",
    "네",
    "감사합니다",
    "알겠습니다",
    "",
    "   ",
]


@pytest.mark.parametrize("text", SHOULD_MATCH)
def test_is_store_hours_question_matches_natural_questions(text):
    assert ai_chat.is_store_hours_question(text) is True, text


@pytest.mark.parametrize("text", SHOULD_NOT_MATCH)
def test_is_store_hours_question_does_not_swallow_other_queries(text):
    assert ai_chat.is_store_hours_question(text) is False, text


def test_store_hours_question_too_long_is_not_swallowed():
    long_text = "영업하나요 " * 10
    assert ai_chat.is_store_hours_question(long_text) is False


# ===========================================================================
# 3. /api/chat 라우팅 — 동적 자동 답변 (AI 자동답변 OFF 기본값 · ON 둘 다)
# ===========================================================================

def test_chat_off_open_hours_question_returns_dynamic_reply_without_staff(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 2))  # 월요일 10:02 — 영업·배달 가능
    fake = install_fake([])     # 호출되면 AssertionError
    sid = "store-hours-open-0001"
    data = _post(client, "영업하나요", sid)

    assert data["ok"] is True
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "open"
    assert data["reply"] == OPEN_TEXT
    assert data["quick_reply"] is False
    assert data["needs_staff"] is False
    assert data["skip_ai_reply"] is False
    assert data["ai_auto_reply_enabled"] is False
    assert data["show_delivery_fee_button"] is False
    # AI · 배달K 어느 쪽도 호출되지 않는다
    assert fake.messages.calls == []
    assert stub_dk.calls == []

    # 세션: 직원 대기(needs_staff)·미읽음 없음 — /admin 종 알람·푸시 없음
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is False
    assert session["unread_by_staff"] == 0
    assert session["staff_takeover"] is False
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "영업하나요"), ("assistant", OPEN_TEXT)]
    assert msgs[0]["needs_staff"] is False


def test_chat_store_hours_does_not_notify_admin(client, ai_off_default, install_fake, stub_dk, at, monkeypatch):
    at(_vn(2027, 1, 4, 10, 2))
    install_fake([])
    notified: list = []
    monkeypatch.setattr(server, "_notify_admin_new_inquiry", lambda *a, **k: notified.append((a, k)))
    data = _post(client, "문 열었나요", "store-hours-no-push-0001")
    assert data["code"] == "store_hours"
    assert notified == []


def test_chat_off_different_phrasings_use_dynamic_reply(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 6, 15, 0))  # 수요일 15:00
    fake = install_fake([])
    for idx, text in enumerate(["문 열었나요", "몇 시까지 하나요", "지금 배달 되나요", "영업시간 알려줘", "오늘 휴무인가요"]):
        sid = f"store-hours-variant-{idx:04d}"
        data = _post(client, text, sid)
        assert data["code"] == "store_hours", text
        assert data["reply"] == OPEN_TEXT, text
        assert data["needs_staff"] is False, text
    assert fake.messages.calls == []


def test_chat_off_delivery_closed_2145(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 21, 45))  # 월요일 21:45 — 매장 영업 중, 배달 마감
    install_fake([])
    sid = "store-hours-dclose-0001"
    data = _post(client, "몇 시까지 하나요", sid)
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "delivery_closed"
    assert data["reply"] == DELIVERY_CLOSED_TEXT
    assert data["needs_staff"] is False
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_chat_off_closed_hours_2300(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 23, 0))
    install_fake([])
    sid = "store-hours-closed-0001"
    data = _post(client, "영업하나요", sid)
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "closed"
    assert data["reply"] == CLOSED_TEXT
    assert data["needs_staff"] is False
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_chat_off_sunday_returns_holiday_reply(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 3, 10, 0))  # 일요일 정기휴무
    install_fake([])
    sid = "store-hours-sunday-0001"
    data = _post(client, "영업하나요", sid)
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "holiday"
    assert data["reply"] == (
        "오늘은 휴무일(일요일 정기휴무)입니다.\n"
        "다음 영업일(월요일 08:00)에 다시 문 엽니다!"
    )
    assert data["needs_staff"] is False
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_chat_off_temporary_holiday_from_shop_holidays_db(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 5, 11, 0))  # 화요일 11:00
    server.order_store.add_shop_holiday("2027-01-05", "약사 교육")
    install_fake([])
    sid = "store-hours-holiday-0001"
    data = _post(client, "오늘 하나요", sid)
    assert data["code"] == "store_hours"
    assert data["store_hours_state"] == "holiday"
    assert data["reply"] == (
        "오늘은 휴무일(약사 교육)입니다.\n"
        "다음 영업일(수요일 08:00)에 다시 문 엽니다!"
    )
    assert data["needs_staff"] is False
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_chat_without_session_returns_dynamic_reply(client, ai_off_default, install_fake, at):
    at(_vn(2027, 1, 4, 10, 0))
    fake = install_fake([])
    data = client.post("/api/chat", json=_user_msg("영업하나요")).json()
    assert data["ok"] is True
    assert data["code"] == "store_hours"
    assert data["reply"] == OPEN_TEXT
    assert data["session_id"] is None
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


def test_chat_ai_auto_reply_on_still_uses_dynamic_reply_without_ai_call(client, install_fake, stub_dk, at):
    # conftest 기본값은 AI 자동 답변 ON — 그래도 영업시간 질문은 AI 대신 동적 자동 답변
    at(_vn(2027, 1, 4, 10, 0))
    fake = install_fake([_FakeResponse([_TextBlock("AI 가 답하면 안 됩니다.")])])
    sid = "store-hours-ai-on-0001"
    data = _post(client, "영업하나요", sid)
    assert data["code"] == "store_hours"
    assert data["reply"] == OPEN_TEXT
    assert data["ai_auto_reply_enabled"] is True
    assert data["needs_staff"] is False
    assert fake.messages.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is False


def test_chat_quick_reply_business_hours_chip_uses_dynamic_reply(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    fake = install_fake([])
    sid = "store-hours-chip-0001"
    data = _post(client, "영업 및 배달시간", sid, source="quick_reply")
    assert data["code"] == "store_hours"
    assert data["quick_reply"] is True
    assert data["reply"] == OPEN_TEXT
    assert data["needs_staff"] is False
    assert fake.messages.calls == []


# ===========================================================================
# 4. 기존 흐름 보존 — 다른 문의는 절대 가로채지 않는다
# ===========================================================================

def test_negative_medicine_question_still_goes_to_staff_in_off_mode(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    fake = install_fake([])
    sid = "store-hours-neg-med-0001"
    data = _post(client, "두통약 배달 되나요", sid)
    assert data["code"] != "store_hours"
    assert data["needs_staff"] is True
    assert data["reply"] != OPEN_TEXT
    assert fake.messages.calls == []
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


def test_negative_delivery_fee_question_keeps_handoff_in_off_mode(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    fake = install_fake([])
    sid = "store-hours-neg-fee-0001"
    data = _post(client, "배달비 얼마예요", sid)
    assert data["code"] == "staff_reply_off"
    assert data["reply"] == ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE
    assert data["needs_staff"] is True
    assert fake.messages.calls == []


def test_negative_staff_connect_button_still_connects_staff(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    install_fake([])
    sid = "store-hours-neg-connect-0001"
    data = _post(client, "약국직원연결", sid, action="connect_staff")
    assert data["code"] == "staff_connect_requested"
    assert data["needs_staff"] is True
    assert data["reply"] == ai_chat.STAFF_CONNECT_REQUESTED_MESSAGE
    assert server.chat_session_store.get_session(sid)["needs_staff"] is True


def test_negative_ack_and_greeting_keep_existing_handling(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    install_fake([])
    ack = _post(client, "네", "store-hours-neg-ack-0001")
    assert ack["code"] == "ack_only"
    assert ack["reply"] == ""
    greeting = _post(client, "안녕하세요", "store-hours-neg-greet-0001")
    assert greeting["code"] == "greeting"


def test_negative_order_message_in_off_mode_still_staff_handoff(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    install_fake([])
    sid = "store-hours-neg-order-0001"
    data = _post(client, "주문할게요", sid)
    assert data["code"] == "staff_reply_off"
    assert data["needs_staff"] is True
    assert data["reply"] == ai_chat.STAFF_HANDOFF_GENERAL_MESSAGE


def test_negative_delivery_fee_chip_still_shows_fee_button(client, ai_off_default, install_fake, stub_dk, at):
    at(_vn(2027, 1, 4, 10, 0))
    fake = install_fake([
        _FakeResponse([_TextBlock("배달 주소를 입력하시거나 지도에서 배달료 확인을 눌러 주세요.")]),
    ])
    sid = "store-hours-neg-feechip-0001"
    data = _post(client, "배달받을 장소 배달료 확인", sid, source="quick_reply")
    assert data["code"] == "ok"
    assert data["show_delivery_fee_button"] is True
    assert len(fake.messages.calls) == 1


def test_staff_takeover_owner_chat_wins_over_dynamic_reply(client, ai_off_default, install_fake, stub_dk, at):
    # 사장님이 직접 답변 중(AI 일시정지)인 세션에서는 영업시간 질문도 자동 답변하지 않고 사장님에게 전달
    at(_vn(2027, 1, 4, 10, 0))
    install_fake([])
    sid = "store-hours-takeover-0001"
    server.chat_session_store.ensure_session(sid)
    server.chat_session_store.set_staff_takeover(sid, True)
    data = _post(client, "영업하나요", sid)
    assert data["code"] == "staff_takeover"
    assert data["skip_ai_reply"] is True
    assert data["reply"] == ""
    assert data["needs_staff"] is True
    assert data["staff_takeover"] is True
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "영업하나요")]


def test_already_waiting_session_does_not_raise_new_staff_state_differently(client, ai_off_default, install_fake, stub_dk, at):
    # 이미 직원 답변 대기 중이던 세션: 영업시간 답변은 그대로 가되 기존 needs_staff 상태는 건드리지 않는다
    at(_vn(2027, 1, 4, 10, 0))
    install_fake([])
    sid = "store-hours-already-waiting-0001"
    first = _post(client, "배달비 얼마예요", sid)
    assert first["needs_staff"] is True
    second = _post(client, "영업하나요", sid)
    assert second["code"] == "store_hours"
    assert second["reply"] == OPEN_TEXT
    assert second["needs_staff"] is True  # 이미 대기 중이던 상태 유지
    session = server.chat_session_store.get_session(sid)
    assert session["needs_staff"] is True
    # 새 영업시간 답변 메시지는 직원 대기 표시(needs_staff)가 붙지 않는다
    msgs = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()["messages"]
    assert [(m["role"], m["text"]) for m in msgs][-2:] == [("user", "영업하나요"), ("assistant", OPEN_TEXT)]
    assert msgs[-2]["needs_staff"] is False


def test_store_hours_reply_uses_existing_shop_policy_constants():
    # 문구 상수는 shop_policy 의 기존 영업시간 상수를 그대로 쓴다 (중복 하드코딩 방지)
    assert shop_policy.BUSINESS_HOURS_LABEL in shop_policy.STORE_HOURS_REPLY_OPEN
    assert shop_policy.DELIVERY_HOURS_LABEL in shop_policy.STORE_HOURS_REPLY_OPEN
    assert shop_policy.WEEKLY_HOLIDAY_LABEL in shop_policy.STORE_HOURS_REPLY_OPEN
    assert shop_policy.WEEKLY_HOLIDAY_LABEL in shop_policy.STORE_HOURS_REPLY_CLOSED
