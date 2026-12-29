# -*- coding: utf-8 -*-
"""🗑 오도착('주문 장소가 아니에요') 시 도착 사진 자동 삭제 + 🔁 재도착 회차 왕복.

연욱님 요청(2026-12-29):
- "첫번째도착장소가 손님이 아니라고하면 자동사진삭제해줘"
- "다시 사진찍으면 주문장소가 맞습니다/ 주문 장소가 아니에요 다시 손님한테 보내줘"

동작:
1. 손님이 '주문 장소가 아니에요'(wrong)를 누르면
   - 틀린 위치의 도착 사진을 DB 에서 즉시 자동 삭제 (driver_arrival_photos_json='[]' · 호환 단일 열·촬영시각 비움)
   - 안내 문구('잠시만요 기사한테 확인해보겠습니다…')·wrong 응답 기록·기사 배너·사장님 배지·이력은 유지
   - 손님 /chat · 기사 /api/driver · 사장님 /api/admin 응답 어디에도 이전 사진이 남지 않는다
2. 기사가 새 위치에서 사진 2장을 다시 찍고 '배달기사 도착했습니다'를 다시 보내면
   - 새 도착 시각 + 도착 회차(arrival_round)+1, 이전 wrong 응답을 pending 으로 초기화
   - 손님 채팅에 새 '배달기사가 도착했습니다' 말풍선 + 새 사진 + 2버튼 + 새 도착 팝업
3. 2회차에서 '주문장소가 맞습니다' → 정상 확인 / 다시 '주문 장소가 아니에요' → 2회차 사진도 자동 삭제 → 3회차 반복
"""

from __future__ import annotations

import base64
import os
import re
import sqlite3
import time

import pytest

import orders as orders_mod

WRONG_MSG = orders_mod.ARRIVAL_LOCATION_WRONG_CHAT_MESSAGE
CONFIRMED_MSG = orders_mod.ARRIVAL_LOCATION_CONFIRMED_CHAT_MESSAGE


def _photo(tag: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + tag + b"0" * 120).decode("ascii")


PHOTO_1 = _photo(b"ROUND1-A")
PHOTO_2 = _photo(b"ROUND1-B")
PHOTO_3 = _photo(b"ROUND2-A")
PHOTO_4 = _photo(b"ROUND2-B")
PHOTO_5 = _photo(b"ROUND3-A")
PHOTO_6 = _photo(b"ROUND3-B")


def order_payload(**overrides):
    payload = {
        "customer_name": "홍길동",
        "phone": "090 123 4567",
        "address": "푸미흥 Happy Valley Block I, B-12-05, Quận 7",
        "address_detail": "B-12-05",
        "payment_method": "bank_transfer",
        "note": "",
        "items": [{"id": "101", "name": "타이레놀 500mg", "price_vnd": 15000, "qty": 7}],
        "delivery_lat": 10.7295,
        "delivery_lng": 106.7194,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    resp = client.post("/api/orders", json=order_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _admin_login(client):
    resp = client.post("/api/admin/login", json={"password": "woori7537"})
    assert resp.status_code == 200, resp.text
    return client


def _to_delivering(client, order_id):
    _admin_login(client)
    assert client.post(f"/api/admin/orders/{order_id}/status", json={"status": "preparing"}).status_code == 200
    resp = client.post(
        f"/api/admin/orders/{order_id}/status", json={"status": "delivering", "eta_minutes": 10}
    )
    assert resp.status_code == 200, resp.text


def _upload(client, order_id, dtoken, photo):
    resp = client.post(f"/api/driver/{order_id}/photo", json={"token": dtoken, "photo_data_url": photo})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _arrive(client, order_id, dtoken):
    resp = client.post(f"/api/driver/{order_id}/arrive", json={"token": dtoken})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _ack(client, order_id, token, choice):
    return client.post(f"/api/orders/{order_id}/ack-arrival", json={"token": token, "choice": choice})


def _session_messages(client, session_id):
    resp = client.get(f"/api/chat/session/{session_id}/messages", params={"after_id": 0})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _assistant_texts(messages):
    return [m["text"] for m in messages if m.get("role") == "assistant"]


def _db_row(tmp_store, order_id):
    conn = sqlite3.connect(tmp_store.db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone())
    finally:
        conn.close()


def _admin_card(client, order_id):
    orders_list = client.get("/api/admin/orders").json()["orders"]
    return [o for o in orders_list if o["order_id"] == order_id][0]


def _driver_order(client, order_id, dtoken):
    resp = client.get(f"/api/driver/{order_id}", params={"token": dtoken})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


def _customer_order(client, order_id, token):
    resp = client.get(f"/api/orders/{order_id}", params={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


# ---------------------------------------------------------------------------
# 1. 1회차 도착 → '주문 장소가 아니에요' → 사진 자동 삭제 (모든 API·DB)
# ---------------------------------------------------------------------------

def test_wrong_location_auto_deletes_arrival_photos_everywhere(client, tmp_store, stub_dk):
    sid = "wrong-del-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    _upload(client, order_id, dtoken, PHOTO_1)
    _upload(client, order_id, dtoken, PHOTO_2)
    arrived = _arrive(client, order_id, dtoken)
    assert arrived["changed"] is True and arrived["chat_notice_sent"] is True
    assert arrived["arrival_round"] == 1
    first_arrived_at = arrived["driver_arrived_at"]
    assert first_arrived_at != ""

    # 손님 폴링 — 아직 사진 2장 + 확인 대기
    before = _customer_order(client, order_id, token)
    assert before["driver_arrival_photos"] == [PHOTO_1, PHOTO_2]
    assert before["driver_arrival_photo_data_url"] == PHOTO_1
    assert before["arrival_location_status"] == ""
    assert before["arrival_round"] == 1

    # 손님: '주문 장소가 아니에요'
    resp = _ack(client, order_id, token, "wrong")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["choice"] == "wrong"
    assert body["arrival_location_status"] == "wrong"
    assert body["arrival_photos_deleted"] is True
    assert body["arrival_round"] == 1
    assert body["order"]["driver_arrival_photos"] == []
    assert body["order"]["driver_arrival_photo_data_url"] == ""
    assert body["arrival_location_responded_at"].endswith("+07:00")

    # ① DB — 정규 목록·호환 단일 열·촬영 시각 모두 비었다 (도착 사진은 data URL 로만 저장 — 디스크 파일 없음)
    row = _db_row(tmp_store, order_id)
    assert row["driver_arrival_photos_json"] == "[]"
    assert row["driver_arrival_photo_data_url"] == ""
    assert row["driver_arrival_photo_at"] == ""
    assert row["arrival_location_status"] == "wrong"
    assert row["arrival_location_responded_at"] != ""
    assert row["customer_arrival_ack_at"] != ""
    assert row["driver_arrived_at"] == first_arrived_at   # 오도착 기록(도착 시각)은 유지
    assert PHOTO_1 not in "".join(str(v) for v in row.values())
    assert PHOTO_2 not in "".join(str(v) for v in row.values())

    # ② 손님 조회 응답 — 사진 없음 + wrong 상태 유지
    polled = _customer_order(client, order_id, token)
    assert polled["driver_arrival_photos"] == []
    assert polled["driver_arrival_photo_data_url"] == ""
    assert polled["driver_arrival_photo_at"] == ""
    assert polled["arrival_location_status"] == "wrong"
    assert polled["arrival_location_responded_at"] == body["arrival_location_responded_at"]
    assert polled["arrival_round"] == 1

    # ③ 기사 조회 응답 — 사진 사라짐 + '주소를 다시 확인해 주세요' 배너용 wrong 상태는 유지
    driver_view = _driver_order(client, order_id, dtoken)
    assert driver_view["driver_arrival_photos"] == []
    assert driver_view["driver_arrival_photo_data_url"] == ""
    assert driver_view["arrival_location_status"] == "wrong"
    assert driver_view["arrival_location_responded_at"] == body["arrival_location_responded_at"]
    assert driver_view["arrival_round"] == 1

    # ④ 사장님 주문판 응답 — 사진 사라짐 + wrong 배지 유지
    admin_card = _admin_card(client, order_id)
    assert admin_card["driver_arrival_photos"] == []
    assert admin_card["driver_arrival_photo_data_url"] == ""
    assert admin_card["arrival_location_status"] == "wrong"

    # ⑤ 안내 문구·이력 유지
    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(WRONG_MSG) == 1
    assert sum(1 for t in texts if "배달기사가 도착했습니다. (도착 " in t) == 1
    history = tmp_store.get_order(order_id)["history"]
    labels = [h.get("label") for h in history]
    assert orders_mod.ARRIVAL_LOCATION_WRONG_EVENT_LABEL in labels
    assert orders_mod.ARRIVAL_LOCATION_WRONG_PHOTO_DELETED_EVENT_LABEL in labels
    deleted_event = [h for h in history if h.get("label") == orders_mod.ARRIVAL_LOCATION_WRONG_PHOTO_DELETED_EVENT_LABEL][0]
    assert deleted_event.get("note") == "2장"

    # ⑥ 같은 wrong 을 다시 보내도 중복 문구·이력 없음
    again = _ack(client, order_id, token, "wrong")
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["chat_notice_sent"] is False
    texts2 = _assistant_texts(_session_messages(client, sid))
    assert texts2.count(WRONG_MSG) == 1
    labels2 = [h.get("label") for h in tmp_store.get_order(order_id)["history"]]
    assert labels2.count(orders_mod.ARRIVAL_LOCATION_WRONG_PHOTO_DELETED_EVENT_LABEL) == 1


# ---------------------------------------------------------------------------
# 2. 재도착 왕복 — 1회차 사진 → wrong(자동 삭제) → 2회차 새 사진 + 재도착 → 2버튼 재노출 → 확인
# ---------------------------------------------------------------------------

def test_full_roundtrip_wrong_then_rearrival_shows_new_photos_and_buttons_then_confirm(
    client, tmp_store, stub_dk, captured_push
):
    sid = "wrong-del-roundtrip-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    # 1회차: 사진 2장 → 도착
    _upload(client, order_id, dtoken, PHOTO_1)
    _upload(client, order_id, dtoken, PHOTO_2)
    first = _arrive(client, order_id, dtoken)
    first_at = first["driver_arrived_at"]
    assert first["arrival_round"] == 1
    assert len(_arrive_pushes(captured_push)) == 1

    # 1회차: 손님 '주문 장소가 아니에요' → 자동 삭제
    wrong = _ack(client, order_id, token, "wrong")
    assert wrong.status_code == 200, wrong.text
    assert wrong.json()["arrival_photos_deleted"] is True
    assert _customer_order(client, order_id, token)["driver_arrival_photos"] == []

    # 2회차: 기사가 새 위치에서 새 사진 2장을 다시 찍는다 (도착을 누르기 전)
    up3 = _upload(client, order_id, dtoken, PHOTO_3)
    up4 = _upload(client, order_id, dtoken, PHOTO_4)
    assert up3["order"]["driver_arrival_photos"] == [PHOTO_3]
    assert up4["order"]["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]
    assert up4["order"]["arrival_location_status"] == "wrong"   # 아직 재도착 전 — 기사 배너 유지
    # 재도착 전에는 손님 화면에 새 사진을 아직 보여 주지 않는다 (wrong 상태)
    pending_customer = _customer_order(client, order_id, token)
    assert pending_customer["driver_arrival_photos"] == []
    assert pending_customer["arrival_location_status"] == "wrong"

    # 2회차: 기사 '배달기사 도착했습니다' 다시 보내기
    second = _arrive(client, order_id, dtoken)
    assert second["changed"] is True
    assert second["chat_notice_sent"] is True
    assert second["arrival_round"] == 2
    # 같은 초에 재도착해도 회차(arrival_round)가 새 도착 회차를 보장한다
    assert second["arrival_round"] != first["arrival_round"]
    second_at = second["driver_arrived_at"]
    order_after = second["order"]
    assert order_after["arrival_location_status"] == ""            # pending 확인 대기로 초기화
    assert order_after["arrival_location_responded_at"] == ""
    assert order_after["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]
    assert order_after["driver_arrival_photo_data_url"] == PHOTO_3
    assert order_after["arrival_round"] == 2
    assert order_after["driver_arrived_at"] == second["driver_arrived_at"]

    # 손님 채팅 세션 — 새 도착 말풍선(2회차, '재도착' 표시)까지 2개
    texts = _assistant_texts(_session_messages(client, sid))
    arrival_texts = [t for t in texts if "배달기사가 도착했습니다. (도착 " in t]
    assert len(arrival_texts) == 2
    assert arrival_texts[1].startswith("배달기사가 도착했습니다. (도착 ")
    assert arrival_texts[1].endswith(orders_mod.DRIVER_ARRIVED_CHAT_MESSAGE_REDO_SUFFIX)
    assert texts.count(WRONG_MSG) == 1

    # 손님 폴링 — 새 사진 2장 + pending 상태 + 2회차 (2버튼 다시 노출 조건: 사진 있음 + pending + arrived)
    polled = _customer_order(client, order_id, token)
    assert polled["driver_arrived_at"] == second_at
    assert polled["arrival_round"] == 2
    assert polled["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]
    assert polled["driver_arrival_photo_data_url"] == PHOTO_3
    assert polled["arrival_location_status"] == ""
    assert polled["arrival_location_responded_at"] == ""
    assert polled["customer_arrival_ack_at"] == ""
    assert polled["arrival_unanswered_5m"] is False

    # 기사 화면 — 재도착 후 '도착 완료' + 새 사진 + pending
    driver_view = _driver_order(client, order_id, dtoken)
    assert driver_view["driver_arrived_at"] == second_at
    assert driver_view["arrival_round"] == 2
    assert driver_view["arrival_location_status"] == ""
    assert driver_view["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]

    # 사장님 주문판 — 새 사진만 + 확인 전 배지
    admin_card = _admin_card(client, order_id)
    assert admin_card["arrival_round"] == 2
    assert admin_card["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]
    assert admin_card["arrival_location_status"] == ""

    # 2회차 도착 푸시가 한 번 더 나갔다
    assert len(_arrive_pushes(captured_push)) == 2

    # 2회차: 손님 '주문장소가 맞습니다' → 정상 확인 완료 (사진 유지)
    confirmed = _ack(client, order_id, token, "confirmed")
    assert confirmed.status_code == 200, confirmed.text
    cb = confirmed.json()
    assert cb["changed"] is True
    assert cb["arrival_location_status"] == "confirmed"
    assert cb["order"]["arrival_round"] == 2
    assert cb["order"]["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]
    final_texts = _assistant_texts(_session_messages(client, sid))
    assert final_texts.count(CONFIRMED_MSG) == 1
    assert final_texts.count(WRONG_MSG) == 1

    admin_final = _admin_card(client, order_id)
    assert admin_final["arrival_location_status"] == "confirmed"
    assert admin_final["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]


# ---------------------------------------------------------------------------
# 3. 2회차에서도 '주문 장소가 아니에요' → 2회차 사진도 자동 삭제 → 3회차 반복 가능
# ---------------------------------------------------------------------------

def test_second_wrong_also_deletes_round2_photos_and_round3_can_repeat(client, tmp_store, stub_dk):
    sid = "wrong-del-round3-0001"
    created = _create(client, session_id=sid)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]

    # 1회차
    _upload(client, order_id, dtoken, PHOTO_1)
    _upload(client, order_id, dtoken, PHOTO_2)
    _arrive(client, order_id, dtoken)
    assert _ack(client, order_id, token, "wrong").json()["arrival_photos_deleted"] is True

    # 2회차
    _upload(client, order_id, dtoken, PHOTO_3)
    _upload(client, order_id, dtoken, PHOTO_4)
    second = _arrive(client, order_id, dtoken)
    assert second["arrival_round"] == 2
    assert second["order"]["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]

    # 2회차 손님: 또 '주문 장소가 아니에요' → 2회차 사진 자동 삭제
    # (같은 안내 문구는 3초 내 중복 저장을 막는 채팅 중복 방지가 있어, 실제 간격처럼 3초를 둔다)
    time.sleep(4.2)
    wrong2 = _ack(client, order_id, token, "wrong")
    assert wrong2.status_code == 200, wrong2.text
    w2 = wrong2.json()
    assert w2["changed"] is True
    assert w2["arrival_location_status"] == "wrong"
    assert w2["arrival_photos_deleted"] is True
    assert w2["order"]["driver_arrival_photos"] == []
    assert w2["arrival_round"] == 2

    row = _db_row(tmp_store, order_id)
    assert row["driver_arrival_photos_json"] == "[]"
    assert row["driver_arrival_photo_data_url"] == ""
    assert PHOTO_3 not in "".join(str(v) for v in row.values())
    assert PHOTO_4 not in "".join(str(v) for v in row.values())

    texts = _assistant_texts(_session_messages(client, sid))
    assert texts.count(WRONG_MSG) == 2
    arrival_texts = [t for t in texts if "배달기사가 도착했습니다. (도착 " in t]
    assert len(arrival_texts) == 2
    history = tmp_store.get_order(order_id)["history"]
    labels = [h.get("label") for h in history]
    assert labels.count(orders_mod.ARRIVAL_LOCATION_WRONG_EVENT_LABEL) == 2
    assert labels.count(orders_mod.ARRIVAL_LOCATION_WRONG_PHOTO_DELETED_EVENT_LABEL) == 2

    # 3회차: 새 사진 2장 → 재도착 → pending → confirmed
    _upload(client, order_id, dtoken, PHOTO_5)
    _upload(client, order_id, dtoken, PHOTO_6)
    third = _arrive(client, order_id, dtoken)
    assert third["changed"] is True
    assert third["arrival_round"] == 3
    assert third["chat_notice_sent"] is True
    o3 = third["order"]
    assert o3["arrival_location_status"] == ""
    assert o3["driver_arrival_photos"] == [PHOTO_5, PHOTO_6]

    polled = _customer_order(client, order_id, token)
    assert polled["arrival_round"] == 3
    assert polled["driver_arrival_photos"] == [PHOTO_5, PHOTO_6]
    assert polled["arrival_location_status"] == ""
    assert polled["customer_arrival_ack_at"] == ""

    ok = _ack(client, order_id, token, "confirmed")
    assert ok.status_code == 200, ok.text
    assert ok.json()["arrival_location_status"] == "confirmed"
    assert ok.json()["arrival_round"] == 3
    assert ok.json()["order"]["driver_arrival_photos"] == [PHOTO_5, PHOTO_6]

    final_texts = _assistant_texts(_session_messages(client, sid))
    assert final_texts.count(CONFIRMED_MSG) == 1
    assert sum(1 for t in final_texts if "배달기사가 도착했습니다. (도착 " in t) == 3


# ---------------------------------------------------------------------------
# 4. 1회차 confirmed 뒤 wrong 으로 바꾸면 그때도 사진 자동 삭제
# ---------------------------------------------------------------------------

def test_switch_from_confirmed_to_wrong_also_auto_deletes_photos(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _upload(client, order_id, dtoken, PHOTO_1)
    _upload(client, order_id, dtoken, PHOTO_2)
    _arrive(client, order_id, dtoken)

    assert _ack(client, order_id, token, "confirmed").status_code == 200
    assert _customer_order(client, order_id, token)["driver_arrival_photos"] == [PHOTO_1, PHOTO_2]

    switched = _ack(client, order_id, token, "wrong")
    assert switched.status_code == 200, switched.text
    assert switched.json()["changed"] is True
    assert switched.json()["arrival_location_status"] == "wrong"
    assert switched.json()["order"]["driver_arrival_photos"] == []
    assert _db_row(tmp_store, order_id)["driver_arrival_photos_json"] == "[]"


# ---------------------------------------------------------------------------
# 5. 오도착 상태에서 새 사진을 올린 뒤 잘못 다시 누르면 그 사진도 삭제된다
# ---------------------------------------------------------------------------

def test_new_photos_uploaded_during_wrong_state_are_deleted_on_repeated_wrong(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _upload(client, order_id, dtoken, PHOTO_1)
    _arrive(client, order_id, dtoken)

    assert _ack(client, order_id, token, "wrong").status_code == 200
    _upload(client, order_id, dtoken, PHOTO_3)
    _upload(client, order_id, dtoken, PHOTO_4)
    # 재도착 전 — wrong 상태 유지 + 사진은 DB에만 있고 손님 화면엔 안 보인다
    assert _customer_order(client, order_id, token)["driver_arrival_photos"] == []
    assert _driver_order(client, order_id, dtoken)["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]

    again = _ack(client, order_id, token, "wrong")
    assert again.status_code == 200, again.text
    assert again.json()["changed"] is False
    assert _db_row(tmp_store, order_id)["driver_arrival_photos_json"] == "[]"
    assert _driver_order(client, order_id, dtoken)["driver_arrival_photos"] == []


# ---------------------------------------------------------------------------
# 6. 오도착 후 기사 화면에서 새 사진 삭제(재촬영) 허용 · 재도착 후에는 다시 잠김
# ---------------------------------------------------------------------------

def test_driver_can_delete_retake_photos_only_during_wrong_redo(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _upload(client, order_id, dtoken, PHOTO_1)
    _arrive(client, order_id, dtoken)

    # 도착 후(오도착 전)에는 사진 삭제 불가 — 기존 규칙 유지
    locked = client.post(f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 0})
    assert locked.status_code == 409
    assert locked.json()["code"] == "photo_locked"

    assert _ack(client, order_id, token, "wrong").status_code == 200
    _upload(client, order_id, dtoken, PHOTO_3)
    _upload(client, order_id, dtoken, PHOTO_4)
    deleted = client.post(f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 1})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["order"]["driver_arrival_photos"] == [PHOTO_3]

    # 다시 채워 재도착 → 이번엔 손님 확인 대기 상태라 삭제 잠김
    _upload(client, order_id, dtoken, PHOTO_4)
    assert _arrive(client, order_id, dtoken)["arrival_round"] == 2
    locked2 = client.post(f"/api/driver/{order_id}/photo/delete", json={"token": dtoken, "index": 0})
    assert locked2.status_code == 409
    assert locked2.json()["code"] == "photo_locked"


# ---------------------------------------------------------------------------
# 7. 오도착 뒤 재도착 전까지는 5/7/10분 무응답 에스컬레이션·자동취소가 돌지 않는다
# ---------------------------------------------------------------------------

def test_escalation_stays_off_after_wrong_and_resumes_for_new_round(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _upload(client, order_id, dtoken, PHOTO_1)
    _arrive(client, order_id, dtoken)
    assert _ack(client, order_id, token, "wrong").status_code == 200

    # 오도착 상태에서는 무응답 자동취소 대상이 아니다 (손님 응답 기록 유지)
    conn = sqlite3.connect(tmp_store.db_path, timeout=10)
    try:
        conn.execute(
            "UPDATE orders SET driver_arrived_at = ? WHERE order_id = ?",
            ("2026-12-29T00:00:00+07:00", order_id),
        )
        conn.commit()
    finally:
        conn.close()
    polled = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert polled["status"] == "delivering"
    assert polled["arrival_auto_cancelled"] is False

    # 재도착하면 새 회차의 무응답 타이머가 처음부터 다시 돈다
    _upload(client, order_id, dtoken, PHOTO_3)
    _upload(client, order_id, dtoken, PHOTO_4)
    second = _arrive(client, order_id, dtoken)
    assert second["arrival_round"] == 2
    fresh = client.get(f"/api/orders/{order_id}", params={"token": token}).json()["order"]
    assert fresh["arrival_unanswered_5m"] is False
    assert fresh["customer_arrival_ack_at"] == ""


# ---------------------------------------------------------------------------
# 8. 사장님 [배달 도착] 버튼으로도 재도착 회차가 초기화된다
# ---------------------------------------------------------------------------

def test_admin_mark_arrived_after_wrong_also_starts_new_round(client, tmp_store, stub_dk):
    created = _create(client)
    order_id, token = created["order_id"], created["order_token"]
    _to_delivering(client, order_id)
    dtoken = tmp_store.get_order(order_id)["driver_token"]
    _upload(client, order_id, dtoken, PHOTO_1)
    _arrive(client, order_id, dtoken)
    assert _ack(client, order_id, token, "wrong").status_code == 200

    _upload(client, order_id, dtoken, PHOTO_3)
    _upload(client, order_id, dtoken, PHOTO_4)
    resp = client.post(f"/api/admin/orders/{order_id}/mark-arrived", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["changed"] is True
    assert body["order"]["arrival_round"] == 2
    assert body["order"]["arrival_location_status"] == ""
    assert body["order"]["customer_arrival_ack_at"] == ""
    assert body["order"]["driver_arrival_photos"] == [PHOTO_3, PHOTO_4]


# ---------------------------------------------------------------------------
# 9. 프론트엔드 마커 — /chat · /driver · /admin
# ---------------------------------------------------------------------------

def _block(html, start, end):
    i = html.index(start)
    j = html.index(end, i)
    return html[i:j]


def test_chat_html_hides_wrong_photos_and_reopens_buttons_for_new_round(client):
    html = client.get("/chat").text

    # 사진 헬퍼 — wrong 상태에서는 도착 사진을 그리지 않는다 (깨진 이미지·이전 사진 잔존 방지)
    photo_fn = _block(html, "function arrivalPhotoUrlsOf(order) {", "function arrivalPhotoUrlOf(order) {")
    assert 'String((order && order.arrival_location_status) || "").trim() === "wrong"' in photo_fn
    assert "return out;" in photo_fn

    # 회차 키 — driver_arrived_at + arrival_round 로 팝업·알림을 2회차에도 새로 띄운다
    assert "function arrivalVersionOf(order) {" in html
    ver_fn = _block(html, "function arrivalVersionOf(order) {", "function statusPopupNotificationTag(kind, order) {")
    assert 'o.driver_arrived_at || ""' in ver_fn
    assert 'o.arrival_round || 0' in ver_fn
    tag_fn = _block(html, "function statusPopupNotificationTag(kind, order) {", "function showStatusPopup(opts) {")
    assert 'if (kind === "arrived") return orderId + ":popup:arrived:" + arrivalVersionOf(o);' in tag_fn
    assert 'if (kind === "5m" || kind === "7m") return orderId + ":popup:" + kind + ":" + arrivalVersionOf(o);' in tag_fn

    # 도착 전환 감지도 회차 키 사용 (재도착 시 새 도착 팝업·알림)
    check = _block(html, "function checkOrderAlertTransitions(order, isFirstSnapshot) {", "// 🔔 기사 도착 후 무응답 자동 에스컬레이션")
    assert "const arrivedAt = arrivalVersionOf(order);" in check
    assert "if (arrivedAt && arrivedAt !== tracker.lastArrivedAt) {" in check
    assert 'showStatusPopup({ kind: "arrived" });' in check

    # 새 도착 말풍선이 들어오면 그 말풍선에 새 사진·2버튼을 바로 붙인다
    assert "if (isArrivalNotice && tracker.order) { syncArrivalChatPhoto(tracker.order); syncArrivalAckButtons(); }" in html

    # 도착 사진은 최신 도착 말풍선에만 — 이전 회차 말풍선의 사진은 정리
    sync = _block(html, "function syncArrivalChatPhoto(order) {", "// 🔔 #statusPopupModal 이 열려 있을 때")
    assert "node.parentElement !== target" in sync
    assert "node.remove();" in sync

    # 사진이 비면 말풍선·카드·팝업 모두 즉시 정리(빈 src·숨김) — 기존 코드 경로 확인
    assert 'wrap.remove();' in sync
    assert 'img.removeAttribute("src");' in html


def test_driver_html_allows_rephoto_and_rearrive_after_wrong(client):
    html = client.get("/driver/WR-20261229-001", params={"token": "abc"}).text
    assert "function isWrongLocationRedo(orderData) {" in html
    redo_fn = _block(html, "function isWrongLocationRedo(orderData) {", "function actionHintHtml(handoff) {")
    assert 'arrival_location_status' in redo_fn
    assert '=== "wrong"' in redo_fn

    ui = _block(html, "function updateActionUI() {", "function stopSharing() {")
    assert "var wrongRedo = isWrongLocationRedo(order);" in ui
    assert "var arrived = !!arrivedAt && !wrongRedo;" in ui
    # 오도착 뒤에는 사진이 없으니 '위치 사진 찍기 (1/2)' 버튼이 다시 활성으로 보인다
    assert '"📷 위치 사진 찍기 (1/2)<span>Chụp ảnh giao hàng</span>"' in ui
    assert "photoBtn.disabled = busy.photo || final || photoCount >= MAX_ARRIVAL_PHOTOS;" in ui
    assert "arriveBtn.disabled = busy.arrive || final || !hasPhoto;" in ui

    arrive_fn = _block(html, "async function handleArrive() {", "function compressImageFile(file) {")
    assert "if (order.driver_arrived_at && !isWrongLocationRedo(order)) return;" in arrive_fn

    thumbs = _block(html, "function renderPhotoThumbs(photos) {", "// 📷 사진(최대 2장)")
    assert "!isWrongLocationRedo(order)" in thumbs

    delete_fn = _block(html, "async function handleDeletePhoto(idx) {", "function toastHint(text) {")
    assert "if (!isWrongLocationRedo(order)) {" in delete_fn
    assert 'if (String(order.driver_arrived_at || "").trim()) return;' in delete_fn


def test_admin_html_renders_photos_from_live_order_data(client):
    html = client.get("/admin").text
    card = _block(html, "function buildOrderCard(order) {", "function buildOrderSteps(order) {")
    # 카드가 /api/admin/orders 응답의 driver_arrival_photos 로 그려지므로
    # 서버에서 사진이 비면 사진 박스가 사라지고 새 사진이 오면 새 사진만 그려진다
    assert "order.driver_arrival_photos" in card
    assert "if (arrivalPhotoList.length) {" in card
    assert "arrivalLocationBadgeInfo(order)" in card
    render = _block(html, "function renderOrders() {", "function buildOrderCard(order) {")
    # 5초 폴링에서 데이터가 그대로면 카드를 다시 만들지 않고(사진·지도 깜빡임 없음), 바뀐 주문만 다시 그린다
    assert "orderCardRenderKey(order)" in render
    assert "card.dataset.renderKey = key;" in render
    assert "card.dataset.renderKey === key" in render


@pytest.mark.parametrize("name", ["chat.html", "admin.html", "driver.html"])
def test_inline_js_parses_with_esprima_wrong_photo_autodelete(name):
    esprima = pytest.importorskip("esprima")
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", name)
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)


@pytest.fixture
def captured_push(monkeypatch):
    import server as server_mod

    calls = []

    def fake_push(order_id, title, body, *, url="/chat", tag=""):
        calls.append({"order_id": order_id, "title": title, "body": body, "url": url, "tag": tag})
        return {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}

    monkeypatch.setattr(server_mod, "_push_order", fake_push)
    return calls


def _arrive_pushes(captured_push):
    return [c for c in captured_push if c["title"] == "🛵 배달기사가 도착했습니다!"]
