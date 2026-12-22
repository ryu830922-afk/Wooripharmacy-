# -*- coding: utf-8 -*-
"""/chat [📋 전체메뉴보기] — 배달K 카테고리 목록 · 카테고리별 약 목록 API 와 화면.

- GET /api/menu                : 배달K '전체' 화면과 같은 순서의 카테고리 목록(설명·상품 수·신규상품 배지)
- GET /api/menu?category_id=   : 그 카테고리 안의 약 목록(사진·이름·가격·판매 상태·옵션 유무)
- /chat HTML                   : 전체메뉴보기 버튼 · 메뉴 모달 · 카테고리/약 렌더링 · 바로 담기 연동
"""

from __future__ import annotations

import pytest

import server
from conftest import StubDeliveryK


# ---------------------------------------------------------------------------
# GET /api/menu — 카테고리 목록
# ---------------------------------------------------------------------------

def test_api_menu_categories_keep_deliveryk_order_description_and_counts(client, stub_dk):
    resp = client.get("/api/menu")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["shop_id"] == "7537"
    assert data["category_count"] == 4
    assert data["total_products"] == 8
    assert data["currency"] == "VND"

    cats = data["categories"]
    # 배달K API 가 준 순서 그대로 (이름 가나다순 정렬 아님)
    assert [c["id"] for c in cats] == ["1", "2", "52605", "52909"]
    assert [c["name"] for c in cats] == [
        "증상별15세이상성인조제약(전문의약품)",
        "진통해열/소염제",
        "어린이 일반의약품/어린이 제품",
        "어린이조제약(만3세이상~만15세미만)",
    ]
    assert [c["products_count"] for c in cats] == [1, 2, 3, 2]
    # 카테고리 설명(부제) 보존
    assert cats[0]["description"] == "조제 후 교환/취소/환불 불가 합니다, 증상별로 가격이 정해진 금액입니다"
    assert cats[3]["description"].startswith("만3세미만은 의사 진료 보세요")
    assert cats[1]["description"] == ""
    # 신규상품 배지 (new_products_count > 0)
    assert cats[1]["new_products_count"] == 1
    assert cats[1]["has_new"] is True
    assert cats[0]["has_new"] is False
    assert all(c["is_hidden"] is False and c["on_sale"] is True for c in cats)
    assert [c[0] for c in stub_dk.calls].count("get_categories") == 1


def test_api_menu_categories_excludes_hidden_categories(client, monkeypatch):
    stub = StubDeliveryK()

    original = stub.get_categories

    def with_hidden():
        data = original()
        data["categories"][1]["is_hidden"] = True
        data["categories"][1]["name"] = "숨긴 카테고리"
        return data

    monkeypatch.setattr(stub, "get_categories", with_hidden)
    monkeypatch.setattr(server, "client", stub)

    data = client.get("/api/menu").json()
    assert data["ok"] is True
    assert [c["id"] for c in data["categories"]] == ["1", "52605", "52909"]
    assert data["category_count"] == 3
    assert data["total_products"] == 6  # 1 + 3 + 2 (숨긴 카테고리 상품 수 제외)
    assert all("숨긴 카테고리" != c["name"] for c in data["categories"])


def test_api_menu_deliveryk_failure_returns_502(client, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = client.get("/api/menu")
    assert resp.status_code == 502
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "deliveryk_error"


# ---------------------------------------------------------------------------
# GET /api/menu?category_id= — 카테고리 안 약 목록
# ---------------------------------------------------------------------------

def test_api_menu_category_returns_product_cards_with_status_and_price(client, stub_dk):
    resp = client.get("/api/menu?category_id=2")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["category"]["name"] == "진통해열/소염제"
    assert data["total_in_category"] == len(data["items"])
    assert data["returned"] == len(data["items"])
    assert data["status_counts"] == {"판매중": 9, "품절": 1, "판매중지": 1}
    assert data["orderable_count"] == 9
    assert data["currency"] == "VND"
    # 카테고리 ID 로 조회 (이름 아님)
    assert ("get_category_items", ("2",), {}) in stub_dk.calls

    by_id = {str(item["id"]): item for item in data["items"]}
    # 순서 보존: 진통해열/소염제 카테고리의 첫 상품은 타이레놀 500mg
    assert data["items"][0]["id"] == "101"

    # 판매중 상품 → available True, [담기] 가능 · 사진·이름·가격 포함
    tylenol = by_id["101"]
    assert tylenol["name"] == "타이레놀 500mg"
    assert tylenol["price_vnd"] == 15000
    assert tylenol["price_text"] == "15,000동"
    assert tylenol["image_url"] == "https://img.example.com/tylenol.jpg"
    assert tylenol["category_name"] == "진통해열/소염제"
    assert tylenol["available"] is True
    assert tylenol["sold_out"] is False and tylenol["paused"] is False
    assert tylenol["has_options"] is False
    assert "tags" in tylenol

    # 품절 상품 → sold_out True, available False (기존 상품 카드와 같은 규칙)
    sold_out = by_id["102"]
    assert sold_out["available"] is False
    assert sold_out["sold_out"] is True
    assert sold_out["paused"] is False

    # 판매중지 상품 → paused True, available False
    paused = by_id["608"]
    assert paused["available"] is False
    assert paused["paused"] is True
    assert paused["sold_out"] is False


def test_api_menu_category_marks_option_products_for_option_picker(client, stub_dk):
    data = client.get("/api/menu?category_id=1").json()
    assert data["ok"] is True
    by_id = {str(item["id"]): item for item in data["items"]}
    # 조제약(증상 체크·추가 약 옵션) → has_options True + 요약 → /chat [담기 · 옵션] 이 옵션 선택 모달을 연다
    compounded = by_id["201"]
    assert compounded["available"] is True
    assert compounded["has_options"] is True
    assert "약물 알러지 유무 체크" in compounded["options_summary"]
    assert compounded["category_name"]
    assert by_id["203"]["has_options"] is True


@pytest.mark.parametrize("category_id", ["abc", "12x3", "1" * 21, "-1"])
def test_api_menu_rejects_bad_category_id(client, stub_dk, category_id):
    resp = client.get(f"/api/menu?category_id={category_id}")
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "bad_category_id"


def test_api_menu_unknown_category_returns_404(client, stub_dk):
    resp = client.get("/api/menu?category_id=999999")
    assert resp.status_code == 404
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "not_found"


def test_api_menu_category_deliveryk_failure_returns_502(client, monkeypatch):
    monkeypatch.setattr(server, "client", StubDeliveryK(fail=True))
    resp = client.get("/api/menu?category_id=2")
    assert resp.status_code == 502
    data = resp.json()
    assert data["ok"] is False
    assert data["code"] == "deliveryk_error"


# ---------------------------------------------------------------------------
# /chat HTML — 전체메뉴보기 버튼 · 메뉴 모달 · 카테고리/약 렌더링 · 바로 담기
# ---------------------------------------------------------------------------

def test_chat_page_has_full_menu_button_above_quick_replies(client):
    html = client.get("/chat").text
    # 고정 UI 버튼 — 빠른 질문(.chips) 레이아웃은 그대로 두고 그 위에 따로 둔다
    assert 'id="openMenuBtn"' in html
    assert "📋 전체메뉴보기" in html
    assert '<div class="menu-bar">' in html
    assert html.index('id="openMenuBtn"') < html.index('id="quickChips"')
    assert "renderQuickReplies(DEFAULT_QUICK_REPLIES)" in html
    # 버튼 클릭 → 메뉴 모달
    assert '$("openMenuBtn").addEventListener("click", openMenu);' in html


def test_chat_page_has_full_menu_modal_and_layering(client):
    html = client.get("/chat").text
    assert 'id="menuModal"' in html
    assert 'class="menu-modal hidden"' in html
    assert 'role="dialog"' in html and 'aria-modal="true"' in html and 'aria-labelledby="menuTitle"' in html
    for node_id in ("menuTitle", "menuSub", "menuClose", "menuBody", "menuCartBtn"):
        assert f'id="{node_id}"' in html, node_id
    # z-index: 옵션 선택 모달(70)·복용법 모달(72) 위로 열리지 않고 아래에 깔려야 위에 뜬다
    assert ".menu-modal { position: fixed; inset: 0; z-index: 68;" in html
    guide_z = int(html.split(".guide-modal { position: fixed; inset: 0; z-index: ")[1].split(";")[0])
    opt_z = int(html.split(".opt-modal { position: fixed; inset: 0; z-index: ")[1].split(";")[0])
    assert 68 < opt_z and 68 < guide_z
    # 닫기: X · 배경 클릭 · Esc
    assert '$("menuClose").addEventListener("click", closeMenu);' in html
    assert '$("menuModal").addEventListener("click", (ev) => { if (ev.target === $("menuModal")) closeMenu(); });' in html
    assert 'else if (!$("menuModal").classList.contains("hidden")) closeMenu();' in html
    assert "overflow-y: auto" in html and "max-height: 92dvh" in html
    assert "env(safe-area-inset-bottom" in html


def test_chat_full_menu_renders_categories_and_products_from_api(client):
    html = client.get("/chat").text
    # API 호출
    assert 'fetch("/api/menu")' in html
    assert 'fetch("/api/menu?category_id=" + encodeURIComponent(cat.id))' in html
    for fn in (
        "function openMenu()",
        "function closeMenu()",
        "function loadMenuCategories()",
        "function renderMenuCategories(list, loadingText)",
        "function openMenuCategory(cat)",
        "function renderMenuCategoryView()",
        "function renderMenuProductList()",
        "function buildMenuItem(p)",
    ):
        assert fn in html, fn

    cats_fn = html[html.index("function renderMenuCategories(list, loadingText)"):html.index("async function openMenuCategory(cat)")]
    # 카테고리명 · 설명/부제 · 상품 수 · 신규상품 배지
    assert 'el("div", "menu-cat-name", cat.name || "카테고리")' in cats_fn
    assert 'el("span", "menu-new-badge", "신규상품")' in cats_fn
    assert "cat.description" in cats_fn and 'el("div", "menu-cat-desc", cat.description)' in cats_fn
    assert 'el("span", "menu-cat-count", String(Number(cat.products_count || 0)))' in cats_fn
    assert 'row.addEventListener("click", () => openMenuCategory(cat));' in cats_fn

    view_fn = html[html.index("function renderMenuCategoryView()"):html.index("function renderMenuProductList()")]
    # 뒤로 가기(전체 카테고리) + 카테고리 검색 필터
    assert "← 전체 카테고리" in view_fn
    assert "renderMenuCategories(menuCategories)" in view_fn
    assert 'input.id = "menuSearchInput"' in view_fn
    assert 'input.placeholder = "이 카테고리에서 약 이름 검색"' in view_fn
    assert "renderMenuProductList();" in view_fn

    list_fn = html[html.index("function renderMenuProductList()"):html.index("function buildMenuItem(p)")]
    # 검색 필터: 상품명·태그로 거르기
    assert "norm(p.name).includes(q) || norm(p.tags).includes(q)" in list_fn
    assert 'q ? "‘" + menuView.search.trim() + "’ 검색 결과가 없어요."' in list_fn
    assert "items.forEach((p) => box.appendChild(buildMenuItem(p)));" in list_fn


def test_chat_full_menu_item_opens_guide_and_adds_to_cart(client):
    html = client.get("/chat").text
    item_fn = html[html.index("function buildMenuItem(p)"):html.index("// ---- chat send ----")]
    # 사진(.mi-thumb) · 이름(.mi-name) 누르면 기존 복용법·약 설명 모달
    assert 'thumb.addEventListener("click", () => openProductGuide(p));' in item_fn
    assert 'nameEl.addEventListener("click", () => openProductGuide(p));' in item_fn
    # [담기] → 옵션 없는 약은 바로 담기, 옵션 있는 약은 옵션 선택 모달
    assert 'addProductDirect(p);' in item_fn
    assert 'openOptionPicker(p, btn);' in item_fn
    assert 'btn.textContent = "담기 · 옵션";' in item_fn
    assert 'btn.textContent = "담았어요 ✓";' in item_fn
    # 품절·판매중지 상품은 기존 상품 카드와 같은 규칙(비활성 + 배지)
    assert 'btn.disabled = true;' in item_fn
    assert 'p.sold_out ? "품절" : (p.paused ? "판매중지" : "주문 불가")' in item_fn
    assert 'el("span", "badge-sold", "품절")' in item_fn
    assert 'el("span", "badge-sold badge-paused", "판매중지")' in item_fn
    # 담기 버튼 영역에는 복용법 모달 클릭이 붙지 않는다
    add_js = item_fn[item_fn.index('const btn = el("button", "mi-add")'):]
    assert "openProductGuide" not in add_js
    # 메뉴 하단 [🛒 장바구니 보기] → 메뉴를 닫고 장바구니/주문서 열기 · 담은 개수 표시
    assert '$("menuCartBtn").addEventListener("click", () => { closeMenu(); openDrawer(); });' in html
    assert 'menuCartBtn.textContent = cart.length ? "🛒 장바구니 보기 (" + cartCount() + "개)" : "🛒 장바구니 보기"' in html
