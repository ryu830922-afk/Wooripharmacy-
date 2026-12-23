# -*- coding: utf-8 -*-
"""/chat 전체메뉴 — 상품명 아래에 배달K에 적힌 증상 문구를 '원문 그대로' 표시.

연욱님 정정(2026-12-23): "배달k에서 내가 증상수정 했으니깐 배달k에 있는 문구그대로 복사해달라고"
- 상품 이름 괄호·조제약 이름 앞부분·'... 효과' 문구 → 배달K에 적힌 원문 그대로 (요약·재작성 없음)
- 카테고리 설명(desc) → 원문 그대로 (교환·환불·보관 같은 안내문만 제외)
- 상품 상세 설명(description) → 요약·발췌 없이 원문 그대로 (앞뒤 공백·빈 줄만 정리)
- 포장·유통기한·수량/용량·나이·맛/향 같은 증상 무관 괄호 문구만 제외
- /api/menu?category_id= 상품 카드에 symptom_text(원문)·symptom_summary(호환)·symptom_source 추가
- web/chat.html: 상품명 바로 아래, 가격 위에 .mi-symptom (textContent = XSS 안전)
"""

from __future__ import annotations

import re

import pytest

import deliveryk
import medicine_lookup
import server
from conftest import StubDeliveryK


# ---------------------------------------------------------------------------
# 1) 상품 이름에 적힌 증상 문구 — 원문 그대로
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    # 기존 예시
    ("타이레놀 500mg(진통해열제)", "진통해열제"),
    ("콜대원코프키즈시럽(기침,가래) 딸기 향 5ml/포 x10ml", "기침,가래"),
    ("애크논크림(화농성여드름크림) (박스손상있음 구매시 참고해주세요!!!)", "화농성여드름크림"),
    ("유리아 크림 50g(주부습진, 각질에사용)", "주부습진, 각질에사용"),
    ("탁센레이디연질캡슐(생리전증후군완화 및 진통제) (유통기한 2027-06-18)", "생리전증후군완화 및 진통제"),
    ("게보린정(두통,생리통,치통효과)", "두통,생리통,치통효과"),  # 효과 떼지 않고 원문 그대로
    # 2026-12-23 연욱님이 배달K에서 직접 수정한 이름 그대로
    ("알마겔현탁액 1포(역류성식도염)", "역류성식도염"),
    ("반사신과립 (소화불량, 숙취, 속쓰림) 1포 4g", "소화불량, 숙취, 속쓰림"),
    ("닥터베아제  10정 (소화제)", "소화제"),
    ("카베진코와알파 위장약 300정(위염, 속쓰림증상)", "위염, 속쓰림증상"),
    # 괄호 밖 이름 옆에 붙은 증상 문구
    ("Efferalgan 80 (paracetamol 80mg)진통해열제 (유통기한 2027-04-23)", "진통해열제"),
    ("히루스카 키즈 Hiruscar Kids 10g 흉터치료제 (유통기한 2028-07-17)", "흉터치료제"),
    ("용패탕 1포 방광염약(요비신정이랑 같이 복용추천)", "방광염약"),
    ("요비신정 Yobisin 한박스 20정 방광염 및 비뇨기계질환약", "방광염 및 비뇨기계질환약"),
    ("Fucicort 15g (후시딘(항생제성분)+스테로이드성분 복합연고) 벌레물림 효과 (유통기한 2028-07-03)", "벌레물림 효과"),
    ("Captogastril stick 위산, 복통, 소화불량 효과 (1박스 20포 ) (유통기한 2028-01-31)", "위산, 복통, 소화불량 효과"),
    ("인후염 및 인후통 캔디 Pulmoll eucalyptus menthol (박스) (유통기한 2028-01-07)", "인후염 및 인후통"),
    # 조제약 이름 앞부분 (증상 + 복용 스케줄)
    ("중이염 1일 2회 아침/저녁 4일분(항생제 포함)(L2)", "중이염"),
    ("외이도염 하루 2회 5일분 (L3)", "외이도염"),
    ("잇몸질환약 하루 아침/저녁 2회 5일분(항생제포함) (L16)", "잇몸질환약"),
    ("위경련/복통/소화불량 1일 3회 2일 (L8)", "위경련/복통/소화불량"),
    ("아킬레스건염, 1일 3회 3일분(L5)", "아킬레스건염"),
])
def test_extract_name_symptom_text_copies_deliveryk_text_verbatim(name, expected):
    assert deliveryk.extract_name_symptom_text(name) == expected


@pytest.mark.parametrize("name, expected", [
    # 포장·유통기한·수량·나이·맛/향·성분(라틴어) 괄호는 증상이 아니다
    ("개비스콘 Gaviscon 1포 10ml (유통기한 2027-09-13)", ""),
    ("타이레놀 이알 650mg(진통해열제) 박스 손상있음 구매시 참고해주세요!", "진통해열제"),  # 괄호는 원문, 뒤 박스손상은 제외
    ("테라플루 데이타임 6개입 (박스손상 있음 구매시 참고해주세요!!)", ""),
    ("콜대원키즈노즈시럽 (딸기향 5ml/포 x 10)", ""),
    ("모가프텐 한박스 12정 ( 레몬맛)", ""),
    ("오트리빈 Otrivin 0.05 % (xylometazoline) (유통기한 2028-03-31)", ""),
    ("지르텍 Zyrtec 10mg (세티리진 10mg) 1박스 10정 (유통기한 2030-01-08)", ""),
    ("스멕타(지사제) Smecta Go 1포 (만 15세이상 복용가능) (유통기한 2029-02-16)", "지사제"),
    ("클라리틴 10mg(10정/1박스)", ""),
    ("Vitatree Kids Immunity Support 60정 ( 4살부터) (유통기한 2027-07-31)", ""),
    ("바이바이 피버 어린이용(만 2세 이상) 16매입/1박스", ""),
    ("슈퍼 쿨 10세 이상 및 성인용 (6매입/1박스)", ""),
    ("박스손상있음 구매시 참고해주세요", ""),
])
def test_extract_name_symptom_text_skips_noise_parentheses(name, expected):
    assert deliveryk.extract_name_symptom_text(name) == expected


def test_extract_name_symptom_text_keeps_multiple_symptom_parentheses_verbatim():
    name = "아무약 (진통해열제) (기침,가래) 1박스"
    assert deliveryk.extract_name_symptom_text(name) == "진통해열제 / 기침,가래"
    # 성분·포함 같은 짧은 구성 안내는 진짜 증상 문구가 있으면 같이 표시하지 않는다
    assert deliveryk.extract_name_symptom_text("아무약 (진통해열제) (항생제 포함) 1박스") == "진통해열제"


# ---------------------------------------------------------------------------
# 2) 카테고리 설명(desc) — 원문 그대로, 안내문만 제외
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("desc", [
    "열, 두통, 몸살, 기침, 가래, 콧물, 코막힘, 재채기 종합적인 증상일때",
    "기침, 가래, 인후통, 목 불편함 증상",
    "콧물, 코막힘, 재채기, 알러지 증상",
    "속쓰림, 소화불량, 복부팽만,구토,구역, 위염 증상",
    "설사, 위경련, 복통 증상",
    "치질, 변비 증상",
    "잇몸염증, 잇몸출혈, 혓바늘, 구내염증상",
    "근육통 증상",
    "인공눈물, 다래끼, 눈 충혈, 피로, 건조 증상",
])
def test_category_symptom_text_returns_deliveryk_description_verbatim(desc):
    assert deliveryk.category_symptom_text(desc) == desc


@pytest.mark.parametrize("desc", [
    "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다",
    "만3세미만은 의사 진료 보세요/항생제는 가루약은 조제 불가,알약(30kg이상)만 가능합니다",
    "냉장보관 필수!문의상담가능/예약주문시 선불필수! 환불 및 취소 불가 신중하게 주문해주세요",
    "상비약 추천",
    "",
    "   ",
])
def test_category_symptom_text_skips_notice_descriptions(desc):
    assert deliveryk.category_symptom_text(desc) == ""


# ---------------------------------------------------------------------------
# 3) 상품 상세 설명 — 요약·발췌 없이 원문 그대로 (앞뒤 공백·빈 줄만 정리)
# ---------------------------------------------------------------------------

def test_description_symptom_text_keeps_full_raw_description():
    raw = "\n  해열, 진통, 소염 효과 \n 나이, 몸무게 따라 복용법 확인후 복용하세요 \n\n"
    assert deliveryk.description_symptom_text(raw) == (
        "해열, 진통, 소염 효과\n나이, 몸무게 따라 복용법 확인후 복용하세요"
    )


def test_description_symptom_text_does_not_summarize_or_drop_lines():
    raw = "땀띠, 가려움과 피부 붉어짐을 완화하고,\n벌레 물림으로 인한 붓기와 가려움을 진정시키며,\n하루 1~2회 사용 가능"
    assert deliveryk.description_symptom_text(raw) == raw


# ---------------------------------------------------------------------------
# 4) 우선순위: 이름 문구 → 카테고리 설명 → 상품 상세 설명
# ---------------------------------------------------------------------------

def test_resolve_symptom_text_priority_and_source():
    name = "카베진코와알파 위장약 300정(위염, 속쓰림증상)"
    cat = "속쓰림, 소화불량, 복부팽만,구토,구역, 위염 증상"
    detail = "상세 설명 원문"

    text, source = deliveryk.resolve_symptom_text(name, cat, detail)
    assert (text, source) == ("위염, 속쓰림증상", "name")

    text, source = deliveryk.resolve_symptom_text("개비스콘 Gaviscon 1포 10ml (유통기한 2027-09-13)", cat, detail)
    assert (text, source) == (cat, "category")

    # 카테고리 설명이 안내문이면 상세 설명 원문으로 내려간다
    notice = "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다"
    text, source = deliveryk.resolve_symptom_text("어떤약 (유통기한 2027-01-01)", notice, detail)
    assert (text, source) == (detail, "description")

    # 아무 데도 증상 문구가 없으면 빈 문자열
    text, source = deliveryk.resolve_symptom_text("어떤약 10정", notice, "")
    assert (text, source) == ("", "")


# ---------------------------------------------------------------------------
# 5) API — /api/menu?category_id= 상품 카드에 symptom_text 원문 그대로
# ---------------------------------------------------------------------------

class _FakeMenuClient:
    """api_menu 카테고리 조회용 최소 가짜 클라이언트."""

    shop_id = "7537"

    def __init__(self, category: dict, items: list[dict], descriptions: dict[str, str] | None = None):
        self._category = category
        self._items = items
        self._descriptions = descriptions or {}

    def get_category_items(self, category_id):
        return {
            "shop_id": self.shop_id,
            "category": self._category,
            "total_in_category": len(self._items),
            "returned": len(self._items),
            "items": self._items,
            "fetched_at": "2026-12-23T13:00:00+07:00",
            "from_cache": False,
        }

    def peek_cached_menu_description(self, product_id):
        return self._descriptions.get(str(product_id), "")


def _menu_item(pid: str, name: str) -> dict:
    return {
        "id": pid,
        "name": name,
        "price_vnd": 10000,
        "price_text": "10,000동",
        "status": "판매중",
        "orderable_now": True,
        "stock": 5,
        "stock_tracked": True,
        "category_id": "52589",
        "category_name": "역류성식도염/소화제/ 위장장애약",
        "tags": "",
    }


def test_api_menu_category_returns_verbatim_symptom_text_from_name_category_and_description(client, monkeypatch):
    category = {
        "id": "52589",
        "name": "역류성식도염/소화제/ 위장장애약",
        "grid_name": "",
        "description": "속쓰림, 소화불량, 복부팽만,구토,구역, 위염 증상",
        "products_count": 4,
    }
    items = [
        _menu_item("2289067", "알마겔현탁액 1포(역류성식도염)"),                       # 이름 문구
        _menu_item("2151702", "카베진코와알파 위장약 300정(위염, 속쓰림증상)"),           # 이름 문구
        _menu_item("999001", "개비스콘 Gaviscon 1포 10ml (유통기한 2027-09-13)"),       # 카테고리 설명 원문
    ]
    fake = _FakeMenuClient(category, items)
    monkeypatch.setattr(server, "client", fake)

    resp = client.get("/api/menu?category_id=52589")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True

    by_id = {item["id"]: item for item in data["items"]}
    # ① 이름에 적힌 문구 그대로
    assert by_id["2289067"]["symptom_text"] == "역류성식도염"
    assert by_id["2289067"]["symptom_source"] == "name"
    assert by_id["2151702"]["symptom_text"] == "위염, 속쓰림증상"
    # ② 카테고리 설명 원문 그대로 (요약·수정 없음, 쉼표 간격도 그대로)
    assert by_id["999001"]["symptom_text"] == "속쓰림, 소화불량, 복부팽만,구토,구역, 위염 증상"
    assert by_id["999001"]["symptom_source"] == "category"
    # 호환 필드 symptom_summary 동일값
    assert by_id["2289067"]["symptom_summary"] == "역류성식도염"
    # 기존 필드 전부 보존
    assert by_id["2289067"]["name"] == "알마겔현탁액 1포(역류성식도염)"
    assert by_id["2289067"]["price_vnd"] == 10000
    assert by_id["2289067"]["available"] is True
    assert by_id["2289067"]["tags"] == ""
    # 카테고리 응답에도 증상 원문 필드
    assert data["category"]["symptom_text"] == "속쓰림, 소화불량, 복부팽만,구토,구역, 위염 증상"
    assert data["category"]["description"] == "속쓰림, 소화불량, 복부팽만,구토,구역, 위염 증상"

    # ③ 카테고리 설명이 안내문이면 캐시된 상세 설명 원문 그대로 (줄바꿈 유지)
    category["description"] = "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다"
    fake._items = [_menu_item("999002", "상세설명만 있는 약 10정")]
    fake._descriptions = {"999002": "속쓰림 위산과다 효과\n1일 3회 복용하세요"}
    data2 = client.get("/api/menu?category_id=52589").json()
    item2 = data2["items"][0]
    assert item2["symptom_text"] == "속쓰림 위산과다 효과\n1일 3회 복용하세요"
    assert item2["symptom_source"] == "description"
    assert data2["category"]["symptom_text"] == ""


def test_api_menu_category_notice_description_is_not_shown_as_symptom(client, monkeypatch):
    category = {
        "id": "1",
        "name": "증상별15세이상성인조제약(전문의약품)",
        "grid_name": "",
        "description": "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다",
        "products_count": 1,
    }
    items = [_menu_item("201", "어떤약 10정")]
    monkeypatch.setattr(server, "client", _FakeMenuClient(category, items))

    data = client.get("/api/menu?category_id=1").json()
    item = data["items"][0]
    assert item["symptom_text"] == ""
    assert item["symptom_summary"] == ""
    assert item["symptom_source"] == ""
    assert data["category"]["symptom_text"] == ""
    # 기존 description 은 그대로 보존
    assert data["category"]["description"].startswith("조제 후 교환/취소/환불 불가")


def test_api_menu_category_with_stub_client_keeps_existing_fields_and_adds_verbatim_symptom(client, stub_dk):
    data = client.get("/api/menu?category_id=2").json()
    assert data["ok"] is True
    by_id = {item["id"]: item for item in data["items"]}
    # 이름에 괄호 증상이 있는 상품 → 원문 그대로
    assert by_id["602"]["symptom_text"] == "진통해열제"
    assert by_id["602"]["symptom_source"] == "name"
    assert by_id["603"]["symptom_text"] == "진통해열소염제"
    assert by_id["607"]["symptom_text"] == "두통,생리통,치통효과"
    assert by_id["2147941"]["symptom_text"] == "소염제"
    # 이름에도 카테고리에도 캐시에도 증상이 없는 상품 → 빈 문자열
    assert by_id["101"]["symptom_text"] == ""
    # 기존 카드 필드 보존
    assert by_id["101"]["name"] == "타이레놀 500mg"
    assert by_id["101"]["available"] is True
    assert by_id["101"]["has_options"] is False


# ---------------------------------------------------------------------------
# 6) 캐시 갱신 — 상세 설명 캐시(2분)·설명 인덱스(5분) + 원문 보관 + 비차단 peek
# ---------------------------------------------------------------------------

def test_description_index_stores_raw_description_and_cached_map():
    class _IndexDK:
        shop_id = "7537"

        def get_categories(self):
            return {"categories": [{"id": "2", "name": "진통해열/소염제", "description": "", "grid_name": "", "is_hidden": False}]}

        def get_all_products(self):
            return {"products": [
                {"id": "101", "name": "타이레놀 500mg(진통해열제)", "category_id": "2", "is_display": True},
            ]}

        def get_menu_description(self, pid):
            return "해열·진통제 원문\n1일 3회 복용"

    old_auto = medicine_lookup.MENU_INDEX_AUTO_WARM
    medicine_lookup.MENU_INDEX_AUTO_WARM = False
    try:
        assert medicine_lookup.warm_menu_description_index(_IndexDK(), background=False) is True
        assert medicine_lookup.cached_menu_descriptions() == {"101": "해열·진통제 원문\n1일 3회 복용"}
        # TTL(5분) 지나면 빈 매핑 → 호출부는 네트워크를 기다리지 않고 이름/카테고리 원문으로 표시
        with medicine_lookup._MENU_INDEX_LOCK:
            medicine_lookup._MENU_INDEX["built_at"] -= (medicine_lookup.MENU_INDEX_TTL + 1)
        assert medicine_lookup.cached_menu_descriptions() == {}
    finally:
        medicine_lookup.MENU_INDEX_AUTO_WARM = old_auto
        medicine_lookup.reset_menu_index()


def test_cache_ttls_are_short_for_fresh_deliveryk_text():
    assert deliveryk.PRODUCT_DETAIL_TTL == 120.0
    assert medicine_lookup.MENU_INDEX_TTL == 300.0


def test_peek_cached_menu_description_reads_ttl_cache_without_network():
    dk = deliveryk.DeliveryKClient(shop_id="7537")
    dk._cache.get_or_set(
        "product:7537:101",
        deliveryk.PRODUCT_DETAIL_TTL,
        lambda: {"id": "101", "description": "<p>해열·진통제</p><br>복용법"},
    )
    assert dk.peek_cached_menu_description("101") == "해열·진통제\n복용법"
    assert dk.peek_cached_menu_description("102") == ""
    # 만료된 항목은 빈 문자열 (네트워크 요청 없음)
    dk._cache.get_or_set("product:7537:103", -1, lambda: {"id": "103", "description": "만료"})
    assert dk.peek_cached_menu_description("103") == ""


# ---------------------------------------------------------------------------
# 7) /chat 화면 — 상품명 바로 아래·가격 위 .mi-symptom, textContent(XSS 안전)
# ---------------------------------------------------------------------------

def test_chat_page_has_menu_item_symptom_css(client):
    html = client.get("/chat").text
    assert (
        ".mi-symptom { font-size: 11.5px; color: #0f766e; line-height: 1.4; white-space: pre-line;"
        " word-break: break-word; overflow-wrap: anywhere; }"
    ) in html


def test_chat_full_menu_item_renders_symptom_below_name_above_price(client):
    html = client.get("/chat").text
    item_fn = html[html.index("function buildMenuItem(p)"):html.index("// ---- chat send ----")]
    assert 'const symptomText = String(p.symptom_text || p.symptom_summary || "").trim();' in item_fn
    assert 'if (symptomText) main.appendChild(el("div", "mi-symptom", symptomText));' in item_fn
    # 상품명 → 증상 → 가격 순서
    name_idx = item_fn.index("main.appendChild(nameEl);")
    symptom_idx = item_fn.index('main.appendChild(el("div", "mi-symptom", symptomText))')
    price_idx = item_fn.index('main.appendChild(el("div", "mi-price", fmtVnd(p.price_vnd)))')
    assert name_idx < symptom_idx < price_idx
    # 빈 값이면 줄을 차지하지 않는다 (if 문으로만 추가)
    assert 'if (symptomText) main.appendChild(el("div", "mi-symptom", symptomText));' in item_fn
    # textContent 로 넣는 el() 사용 — innerHTML 로 증상 문구를 넣지 않는다
    assert 'innerHTML = symptomText' not in item_fn
    assert 'el("div", "mi-symptom", symptomText)' in item_fn


def test_chat_inline_js_parses_with_esprima_after_symptom_change(client):
    esprima = pytest.importorskip("esprima")
    html = client.get("/chat").text
    scripts = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)]
    assert scripts
    for src in scripts:
        if src.strip():
            esprima.parseScript(src)
