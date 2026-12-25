# -*- coding: utf-8 -*-
"""/chat 재접속 시 상품 카드·담기 버튼 복원 + 편두통/담(어깨결림)/설사 단독 추천 규칙."""

from __future__ import annotations

import json
import sqlite3

import pytest

import ai_chat
import chat_sessions
import server
from test_chat_api import FakeResponse, TextBlock, ToolUseBlock, install_fake  # noqa: F401


def _sid(n: int) -> str:
    return f"restore-session-{n:04d}"


def _user_msg(text: str, session_id: str | None = None) -> dict:
    payload: dict = {"messages": [{"role": "user", "content": text}]}
    if session_id is not None:
        payload["session_id"] = session_id
    return payload


SAMPLE_CARD = {
    "id": "101",
    "name": "타이레놀 500mg",
    "price_vnd": 15000,
    "price_text": "15,000동",
    "image_url": "https://img.example.com/tylenol.jpg",
    "category_name": "진통해열/소염제",
    "description": "해열·진통제",
    "options_summary": "",
    "has_options": False,
    "status": "판매중",
    "sold_out": False,
    "paused": False,
    "available": True,
    "orderable_now": True,
}

OPTION_CARD = {
    "id": "201",
    "name": "감기 조제약 (성인)",
    "price_vnd": 90000,
    "price_text": "90,000동",
    "image_url": "",
    "category_name": "증상별 조제약",
    "description": "",
    "options_summary": "약물 알러지 유무 체크(택1): 약물 알러지 없음, 약물 알러지 있음",
    "has_options": True,
    "status": "판매중",
    "sold_out": False,
    "paused": False,
    "available": True,
    "orderable_now": True,
    "options": [
        {
            "id": "10", "name": "약물 알러지 유무 체크", "type": "택1", "type_code": "single",
            "options": [
                {"id": "101", "name": "약물 알러지 없음", "extra_vnd": 0},
                {"id": "102", "name": "약물 알러지 있음", "extra_vnd": 0},
            ],
        },
    ],
}


# ---------------------------------------------------------------------------
# 1) 상품 카드·버튼 메타데이터 저장·복원
# ---------------------------------------------------------------------------

def test_chat_session_store_saves_and_restores_assistant_products_and_flags(tmp_path):
    store = chat_sessions.ChatSessionStore(str(tmp_path / "sessions.db"))
    sid = _sid(1)

    user_msg = store.append_message(
        sid, "user", "타이레놀 있나요?",
        products=[SAMPLE_CARD], show_delivery_fee_button=True, show_severe_symptom_button=True,
    )
    assert user_msg["products"] == []
    assert user_msg["show_delivery_fee_button"] is False
    assert user_msg["show_severe_symptom_button"] is False

    ai_msg = store.append_message(
        sid, "assistant", "타이레놀 500mg과 감기 조제약 (성인)을 추천해요.",
        products=[SAMPLE_CARD, OPTION_CARD],
        show_delivery_fee_button=True,
        show_severe_symptom_button=True,
        show_child_info_button=True,
    )
    assert [p["id"] for p in ai_msg["products"]] == ["101", "201"]
    assert ai_msg["products"][1]["options"][0]["name"] == "약물 알러지 유무 체크"
    assert ai_msg["show_delivery_fee_button"] is True
    assert ai_msg["show_severe_symptom_button"] is True
    assert ai_msg["show_child_info_button"] is True

    saved = store.messages(sid)
    assert [m["role"] for m in saved] == ["user", "assistant"]
    restored = saved[1]
    assert [p["name"] for p in restored["products"]] == ["타이레놀 500mg", "감기 조제약 (성인)"]
    assert restored["products"][0]["available"] is True
    assert restored["products"][1]["has_options"] is True
    assert restored["show_delivery_fee_button"] is True
    assert restored["show_severe_symptom_button"] is True
    assert restored["show_child_info_button"] is True
    store.close()


def test_chat_session_store_migrates_old_chat_messages_table_and_restores_products(tmp_path):
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE chat_sessions (
            session_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            needs_staff INTEGER NOT NULL DEFAULT 0, staff_takeover INTEGER NOT NULL DEFAULT 0,
            unread_by_staff INTEGER NOT NULL DEFAULT 0, last_message TEXT NOT NULL DEFAULT '',
            last_message_role TEXT NOT NULL DEFAULT '', last_message_at TEXT NOT NULL DEFAULT '',
            needs_staff_at TEXT NOT NULL DEFAULT '', staff_takeover_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,
            text TEXT NOT NULL, created_at TEXT NOT NULL,
            staff_takeover INTEGER NOT NULL DEFAULT 0, needs_staff INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    sid = _sid(2)
    conn.execute(
        "INSERT INTO chat_sessions (session_id, created_at, updated_at) VALUES (?, ?, ?)",
        (sid, "2026-12-21T10:00:00+07:00", "2026-12-21T10:00:00+07:00"),
    )
    conn.execute(
        "INSERT INTO chat_messages (session_id, role, text, created_at) VALUES (?, 'assistant', '예전 답변', ?)",
        (sid, "2026-12-21T10:00:00+07:00"),
    )
    conn.commit()
    conn.close()

    store = chat_sessions.ChatSessionStore(db)
    old = store.messages(sid)
    assert len(old) == 1
    assert old[0]["text"] == "예전 답변"
    assert old[0]["products"] == []
    assert old[0]["show_delivery_fee_button"] is False
    assert old[0]["show_severe_symptom_button"] is False
    assert old[0]["show_child_info_button"] is False

    # 마이그레이션 뒤에는 새 컬럼에 상품 카드·버튼 플래그를 저장할 수 있다
    saved = store.append_message(
        sid, "assistant", "새 답변", products=[SAMPLE_CARD], show_severe_symptom_button=True,
    )
    assert saved["products"] == [SAMPLE_CARD]
    assert saved["show_severe_symptom_button"] is True
    assert store.messages(sid)[-1]["products"][0]["id"] == "101"
    store.close()


def test_api_chat_saves_products_and_flags_and_poll_returns_them(client, install_fake, stub_dk):
    install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock("기침·목통증·콧물에는 타이레놀 500mg을 먼저 추천해요.")]),
    ])
    sid = _sid(11)
    data = client.post("/api/chat", json=_user_msg("기침, 목통증, 콧물", session_id=sid)).json()
    assert data["ok"] is True
    assert data["show_severe_symptom_button"] is True
    assert [c["id"] for c in data["products"]] == ["101"]

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assistant = [m for m in polled["messages"] if m["role"] == "assistant"][-1]
    assert assistant["id"] == data["assistant_message_id"]
    assert [p["id"] for p in assistant["products"]] == ["101"]
    assert assistant["products"][0]["name"] == "타이레놀 500mg"
    assert assistant["products"][0]["price_vnd"] == 15000
    assert assistant["products"][0]["available"] is True
    assert assistant["show_severe_symptom_button"] is True
    assert assistant["show_delivery_fee_button"] is False

    # 이후 폴링(after_id>0)으로 새 메시지를 받을 때도 같은 필드가 실려 온다
    after = client.get(
        f"/api/chat/session/{sid}/messages", params={"after_id": data["user_message_id"]}
    ).json()
    assert [p["id"] for p in after["messages"][0]["products"]] == ["101"]
    assert after["messages"][0]["show_severe_symptom_button"] is True


def test_guest_local_messages_endpoint_saves_products_and_fee_button(client, stub_dk):
    sid = _sid(12)
    resp = client.post(
        f"/api/chat/session/{sid}/messages",
        json={
            "messages": [
                {"role": "user", "text": "배달받을 장소 배달료 확인"},
                {
                    "role": "assistant",
                    "text": "배달 받으실 주소나 아파트 이름을 입력하시거나 지도에서 위치를 찍어 주세요!",
                    "products": [SAMPLE_CARD],
                    "show_delivery_fee_button": True,
                },
            ]
        },
    )
    assert resp.status_code == 200 and resp.json()["ok"] is True

    polled = client.get(f"/api/chat/session/{sid}/messages", params={"after_id": 0}).json()
    assistant = [m for m in polled["messages"] if m["role"] == "assistant"][-1]
    assert [p["id"] for p in assistant["products"]] == ["101"]
    assert assistant["show_delivery_fee_button"] is True

    bad = client.post(
        f"/api/chat/session/{sid}/messages",
        json={"messages": [{"role": "assistant", "text": "x", "products": "not-a-list"}]},
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_products"


def test_chat_html_restores_products_and_button_flags(client):
    html = client.get("/chat").text
    # 재접속 복원(restoreChatSession) — 저장된 products·버튼 플래그·인라인 버튼(action_buttons)으로 말풍선을 다시 그린다
    assert (
        'addMessage("assistant", m.text, m.products || [], null, !!m.show_delivery_fee_button, !!m.show_severe_symptom_button, m.action_buttons || []);'
        in html
    )
    assert "if (m.show_child_info_button) attachChildInfoButton();" in html
    # 폴링으로 도착한 AI 답변도 같은 방식으로 상품 카드·버튼을 그린다
    assert (
        'addMessage("assistant", msg.text, msg.products || [], null, !!msg.show_delivery_fee_button, !!msg.show_severe_symptom_button, msg.action_buttons || []);'
        in html
    )
    assert "if (msg.show_child_info_button) attachChildInfoButton();" in html
    assert "function attachChildInfoButton()" in html
    assert "attachChildInfoButton();\n    openChildInfoModal();" in html
    # 로컬에서 먼저 띄운 배달료 안내도 버튼 플래그를 세션에 함께 기록한다
    assert '{ role: "assistant", text: DELIVERY_FEE_ADDRESS_GUIDE, show_delivery_fee_button: true }' in html
    # 복원된 말풍선 아래 product 카드([담기] / [담기 · 옵션 선택]) 빌더는 기존 그대로다
    assert 'btn.textContent = "담기 · 옵션 선택";' in html
    assert 'btn.textContent = "담기";' in html


# ---------------------------------------------------------------------------
# 2) 편두통 → 탁센 나프록센 함께 우선 추천
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["편두통", "편두통약", "편두통약 추천해줘", "편두통 때문에 머리가 아파요", "migraine", "đau nửa đầu"])
def test_is_migraine_symptom_variants(text):
    assert ai_chat.is_migraine_symptom(text) is True
    assert ai_chat.is_pain_fever_symptom(text) is True


@pytest.mark.parametrize("text", ["두통이 있어요", "타이레놀 있나요?", "설사만 있어요", ""])
def test_is_migraine_symptom_false_for_other_texts(text):
    assert ai_chat.is_migraine_symptom(text) is False


def test_build_system_prompt_migraine_hint_includes_naproxen():
    prompt = ai_chat.build_system_prompt(user_message="편두통약 추천해줘")
    assert "## 이번 손님 메시지 — 편두통 감지 (탁센 나프록센 · 진통소염제 코너 우선)" in prompt
    assert "탁센 나프록센" in prompt
    assert "L21" in prompt
    assert "타이레놀 500mg" in prompt
    # 정적 규칙에도 편두통 항목이 있다
    static = ai_chat.build_system_prompt()
    assert "- 편두통: 손님이 \"편두통\", \"편두통약\"을 물으면" in static
    assert "탁센 나프록센" in static
    # 편두통 조제약 턴(조제약 원해요)에서는 일반약 안내 대신 조제약 안내로 이어진다
    assert ai_chat.build_system_prompt(user_message="편두통 조제약 원해요").count("이번 손님 메시지 — 편두통 감지") == 0


def test_search_menu_expands_migraine_to_pain_category_with_naproxen_first(stub_dk):
    for query in ("편두통", "편두통약"):
        result = json.loads(server.search_menu(query))
        assert result["matched_category"]["name"] == "진통해열/소염제"
        assert result.get("migraine") is True
        assert result["priority_keywords"][0] == "탁센 나프록센"
        names = [it["name"] for it in result["items"]]
        assert names[0].startswith("탁센 나프록센")
        assert any("타이레놀 500mg" in n for n in names[1:3])
        assert result["items"][0]["in_stock"] is True
        assert "탁센 나프록센" in result["note"]


def test_chat_migraine_recommends_naproxen_card_and_keeps_severe_button(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "진통해열/소염제"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "편두통에는 타이레놀 500mg과 탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!를 추천해요. "
            "증상이 심한 경우 조제약으로 편두통약을 안내받을 수 있어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("편두통약 추천해줘")).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "101" in ids and "605" in ids
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 편두통 감지 (탁센 나프록센 · 진통소염제 코너 우선)" in system
    assert "L21" in system


# ---------------------------------------------------------------------------
# 3) 어깨결림·담 → 리렉스담정(진통+근육이완제) 우선 추천
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "어깨결림", "어깨 결림", "어깨가 결려요", "어깨 뭉침", "어깨가 뭉쳤어요", "담", "담 걸렸어요",
        "담이 와서요", "목 담", "허리담", "근육통", "근육통이 있어요", "결림", "다리가 결려요", "근육 뭉침",
    ],
)
def test_is_dam_shoulder_symptom_true(text):
    assert ai_chat.is_dam_shoulder_symptom(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "담배 피우고 싶어요", "부담스러워요", "약국 직원상담", "상담할게요", "담요 하나 주세요", "두통이 있어요",
        "타이레놀 있나요?", "",
        # 감기 증상(열·목통증·기침·콧물·감기·몸살)을 동반한 몸살·근육통은 기존 감기·몸살 규칙을 따른다
        "감기 기운이 있고 근육통이 있어요", "열이 나고 근육통이 있어요", "목통증에 근육통이 있어요",
        "기침이 나고 근육통이 있어요", "콧물과 함께 어깨결림", "몸살 기운에 근육통이 있어요", "감기 몸살이에요",
    ],
)
def test_is_dam_shoulder_symptom_false_for_other_texts(text):
    assert ai_chat.is_dam_shoulder_symptom(text) is False


def test_build_system_prompt_dam_hint_includes_리렉스담정():
    prompt = ai_chat.build_system_prompt(user_message="어깨결림")
    assert "## 이번 손님 메시지 — 근육통·담·결림 단독 증상 감지 (근육이완제/파스류 · 리렉스담정·탁센 나프록센·파스류 우선)" in prompt
    assert "리렉스담정(진통+근육이완제)" in prompt
    assert "탁센 나프록센" in prompt
    assert "파스류 종류" in prompt
    assert 'get_category_items(category_name="근육이완제/파스류")' in prompt
    assert "L4" in prompt
    static = ai_chat.build_system_prompt()
    assert "## 어깨결림 · 담 · 근육통 추천 규칙 (근육이완제/파스류 · 리렉스담정 · 탁센 나프록센 · 파스류 우선)" in static
    assert "리렉스담정(진통+근육이완제)" in static
    assert "탁센 나프록센" in static
    # '담 걸렸어요'. '근육통', '결림'에도 같은 동적 안내가 붙는다
    for msg in ("담 걸렸어요", "근육통", "결림"):
        assert "이번 손님 메시지 — 근육통·담·결림 단독 증상 감지" in ai_chat.build_system_prompt(user_message=msg)
    # 감기 증상을 동반한 근육통은 담·근육통 전용 안내 대신 기존 증상 규칙으로 간다
    with_cold = ai_chat.build_system_prompt(user_message="열이 나고 근육통이 있어요")
    assert "이번 손님 메시지 — 근육통·담·결림 단독 증상 감지" not in with_cold
    assert "이번 손님 메시지 — 두통·몸살·열 증상 감지" in with_cold
    # 어린이 문의에는 성인용 동적 안내를 붙이지 않는다
    assert "이번 손님 메시지 — 근육통·담·결림 단독 증상 감지" not in ai_chat.build_system_prompt(user_message="아이 어깨결림")


@pytest.mark.parametrize("query", ["어깨결림", "어깨 뭉침", "담", "담 걸렸어요", "목 담", "근육통", "결림", "근육 뭉침"])
def test_search_menu_expands_dam_to_muscle_category_with_reliexdam_first(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "근육이완제/파스류"
    assert result["priority_keywords"][0] == "리렉스담정"
    assert "탁센 나프록센" in result["priority_keywords"]
    names = [it["name"] for it in result["items"]]
    assert names[0] == "리렉스담정(진통+근육이완제)"
    assert any("탁센 나프록센" in n for n in names)
    assert any("케토톱" in n for n in names)
    # 품절 상품은 재고 있는 약 뒤로 밀린다
    assert result["items"][0]["in_stock"] is True
    sold_index = next(i for i, n in enumerate(names) if n.startswith("타이거 밤 파스"))
    assert all(it["in_stock"] for it in result["items"][:sold_index])
    assert result["items"][sold_index]["in_stock"] is False
    assert {c[0] for c in stub_dk.calls} >= {"get_category_items"}
    assert ("get_category_items", ("근육이완제/파스류",)) in [(c[0], c[1]) for c in stub_dk.calls]
    assert "리렉스담정" in result["note"]


def test_search_menu_muscle_only_includes_momsal_combo_only_for_momsal_like_query(stub_dk):
    # '근육통만 있어요' → 리렉스담정·탁센 나프록센·파스류 + 몸살감기약 combo(기존 유지)
    muscle = json.loads(server.search_menu("근육통만 있어요"))
    assert muscle["matched_category"]["name"] == "근육이완제/파스류"
    assert [c["name"] for c in muscle["matched_categories"]] == [
        "근육이완제/파스류", "진통해열/소염제", "감기/장염약 combo(일반의약품)",
    ]
    names = [it["name"] for it in muscle["items"]]
    assert names[0] == "리렉스담정(진통+근육이완제)"
    assert "몸살감기약 combo" in names
    # '몸살만 있어요' → 기존 몸살 규칙(탁센 나프록센·몸살감기약 combo) 유지
    momsal = json.loads(server.search_menu("몸살만 있어요"))
    assert [c["name"] for c in momsal["matched_categories"]] == [
        "진통해열/소염제", "감기/장염약 combo(일반의약품)",
    ]
    assert momsal["items"][0]["name"].startswith("탁센 나프록센")
    # 감기 증상을 동반한 문의는 담·근육통 카테고리로 확장하지 않는다
    stub_dk.calls.clear()
    server.search_menu("열이 나고 근육통이 있어요")
    assert ("get_category_items", ("근육이완제/파스류",)) not in [(c[0], c[1]) for c in stub_dk.calls]


def test_get_category_items_muscle_category_ranks_reliexdam_first(stub_dk):
    data = json.loads(server.get_category_items("근육이완제/파스류"))
    assert data["priority_keywords"][0] == "리렉스담정"
    assert "리렉스담정" in data["priority_note"]
    assert "탁센 나프록센" in data["priority_note"]
    names = [it["name"] for it in data["items"]]
    assert names[0] == "리렉스담정(진통+근육이완제)"
    assert [it["in_stock"] for it in data["items"]] == [True, True, True, False]


@pytest.mark.parametrize("message", ["담 걸렸어요", "어깨결림", "어깨 뭉침", "근육통", "결림"])
def test_chat_dam_turn_recommends_reliexdam_card_and_severe_button(client, install_fake, stub_dk, message):
    fake = install_fake([
        FakeResponse([
            ToolUseBlock("tu_1", "get_category_items", {"category_name": "근육이완제/파스류"}),
            ToolUseBlock("tu_2", "get_category_items", {"category_name": "진통해열/소염제"}),
        ], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "어깨결림·담·근육통에는 리렉스담정(진통+근육이완제), 탁센 나프록센 1박스 10캡슐(진통소염제) 박스손상 있음 구매시 참고해주세요!, "
            "케토톱 (케토프로펜 30mg) 7매를 함께 추천해요. 증상이 심한 경우 조제약으로 담·근육통약을 안내받을 수 있어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg(message)).json()
    assert data["ok"] is True
    ids = [c["id"] for c in data["products"]]
    assert "2224028" in ids and "605" in ids and "4294251" in ids
    assert data["products"][0]["name"] == "리렉스담정(진통+근육이완제)"
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 근육통·담·결림 단독 증상 감지" in system


def test_severe_button_followup_for_dam_prefers_l4_compounded():
    prompt = ai_chat.build_system_prompt(
        user_message="증상이 심한 경우예요. 말씀드린 증상에 맞는 조제약으로 추천해 주세요.",
        symptom_context="담 걸렸어요",
    )
    assert "## 이번 손님 메시지 — 담·근육통 조제약 추천 (L4 관절 염좌 및 근육통/담 걸렸을때 우선)" in prompt
    assert "관절 염좌 및 근육통/담 걸렸을때" in prompt
    # 어깨결림도 L4 조제약 버튼 화이트리스트에 포함된다
    assert ai_chat.has_adult_compounded_indication("어깨결림") is True


# ---------------------------------------------------------------------------
# 4) 설사 단독 증상 → 지사제 종류 우선 추천
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    ["설사해요", "설사 증상만 있어요", "설사약 추천해줘", "지사제 종류 추천해줘", "배탈이에요", "물변이에요", "설사만 있어요"],
)
def test_is_diarrhea_only_symptom_accepts_diarrhea_only_queries(text):
    assert ai_chat.is_diarrhea_symptom(text) is True
    assert ai_chat.is_diarrhea_only_symptom(text) is True
    assert ai_chat.is_compounded_request(text) is False


@pytest.mark.parametrize("text", ["설사하고 열도 나요", "설사랑 복통이 있어요", "설사 없고 속쓰림만 있어요", "두통이 있어요"])
def test_is_diarrhea_only_symptom_still_false_for_composite(text):
    assert ai_chat.is_diarrhea_only_symptom(text) is False


def test_build_system_prompt_diarrhea_only_lists_antidiarrheal_types():
    only = ai_chat.build_system_prompt(user_message="설사 증상만 있어요")
    assert "## 이번 손님 메시지 — 설사 단독 증상 감지 (지사제 일반의약품 우선)" in only
    assert "재고 있는 지사제 종류를 2~3가지 골라" in only
    assert "스멕타, 로페스탑, 듀오레플러스, 스타빅, 정로환 F애프정" in only
    assert "지사제 일반의약품" in only
    assert "이번 턴에서는 조제약을 조회하거나 추천하지 마세요" in only
    static = ai_chat.build_system_prompt()
    assert "\"설사해요\", \"설사 증상만 있어요\", \"설사약 추천해줘\", \"지사제 종류 추천해줘\"" in static


@pytest.mark.parametrize("query", ["설사해요", "설사 증상만 있어요", "설사약 추천해줘", "지사제 종류 추천해줘"])
def test_search_menu_expands_diarrhea_only_queries_to_antidiarrheal_types(stub_dk, query):
    result = json.loads(server.search_menu(query))
    assert result["matched_category"]["name"] == "설사 지사제/위경련 및 복통약"
    names = [it["name"] for it in result["items"]]
    assert all("지사제" in n for n in names[:4])
    assert names[-1] == "부스코판플러스 1박스 10정"
    assert result["items"][0]["in_stock"] is True
    assert "지사제" in result["note"]


def test_chat_diarrhea_only_recommends_multiple_antidiarrheal_cards(client, install_fake, stub_dk):
    fake = install_fake([
        FakeResponse([ToolUseBlock("tu_1", "get_category_items", {"category_name": "설사 지사제/위경련 및 복통약"})], stop_reason="tool_use"),
        FakeResponse([TextBlock(
            "설사 증상만 있으실 때는 재고 있는 지사제 중 스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16), "
            "로페스탑(지사제) 10캡슐 ( 9살부터 복용 가능), 듀오레플러스(지사제) 1박스 10정을 추천해요. "
            "증상이 심한 경우 조제약으로 장염약을 안내받을 수 있어요."
        )]),
    ])
    data = client.post("/api/chat", json=_user_msg("설사 증상만 있어요")).json()
    assert data["ok"] is True
    assert data["tools_used"] == ["get_category_items"]
    assert stub_dk.calls[0][1] == ("설사 지사제/위경련 및 복통약",)
    assert [c["id"] for c in data["products"]] == ["813", "812", "811"] or set(c["id"] for c in data["products"]) == {"811", "812", "813"}
    assert set(c["id"] for c in data["products"]) == {"811", "812", "813"}
    assert all("지사제" in c["name"] for c in data["products"])
    assert data["show_severe_symptom_button"] is True
    system = fake.messages.calls[0]["system"]
    assert "## 이번 손님 메시지 — 설사 단독 증상 감지 (지사제 일반의약품 우선)" in system
