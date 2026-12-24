# -*- coding: utf-8 -*-
"""🗺️ 실시간 기사 지도(Leaflet)가 상태 팝업(#statusPopupModal)을 덮는 버그 수정 (WR-20261224-013).

연욱님 첨부 사진: `WR-20261224-013 · 배달 출발` 상태 팝업(주황 테두리)이 열린 화면에서
`#trTracking` 안의 Leaflet 기사 지도(#trDriverMap)가 팝업 한가운데를 그대로 덮어
제목·설명·[확인] 버튼이 가려지고 테두리와 `닫기`만 남았다.

원인:
- Leaflet 은 내부 pane 에 높은 z-index 를 쓴다 — `.leaflet-pane { z-index: 400 }`,
  `.leaflet-top/.leaflet-bottom { z-index: 1000 }`.
- `#trDriverMap` 은 Leaflet 이 position: relative 만 넣고 z-index 는 auto 라 쌓임 맥락을 만들지 않는다.
  그래서 pane 들이 조상 쌓임 맥락(루트)까지 새어 나와, `#statusPopupModal`(z-index 90) 등
  팝업보다 위에 그려졌다.

수정:
- `.tr-tracking` · `.tr-tracking.tr-tracking-float` · `.tr-driver-map` 에
  `position: relative; z-index: 1; isolation: isolate;` — Leaflet pane 을 z-index 1 안에 가둔다.
- 주소 핀 지도 `.pin-map`, /admin 배달 구역 지도 `.zone-map` 에도 `isolation: isolate` 를 넣어
  다른 지도에서도 같은 누출이 생기지 않게 한다.
- 팝업 상대 순서는 그대로: .modal 60 < statusPopupModal 90 < orderPushPromptModal 95
  < completedThanksModal 100 < photo-modal 110.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _style(html: str) -> str:
    blocks = re.findall(r"<style[^>]*>(.*?)</style>", html, re.S | re.I)
    assert blocks
    return "\n".join(blocks)


def _rule(style: str, selector: str) -> str:
    """CSS 에서 selector 정확히 일치하는 규칙의 선언부를 꺼낸다 (뒤에 자식 선택자가 붙은 규칙 제외)."""
    pattern = re.compile(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", re.M)
    m = pattern.search(style)
    assert m, f"CSS 규칙을 찾지 못했습니다: {selector}"
    return m.group(1)


def _decls(body: str) -> dict:
    out = {}
    for part in body.split(";"):
        if ":" not in part:
            continue
        key, val = part.split(":", 1)
        out[key.strip().lower()] = re.sub(r"\s+", " ", val.strip())
    return out


def _assert_leaflet_trapped(style: str, selector: str, max_z: int = 10):
    d = _decls(_rule(style, selector))
    assert d.get("position") == "relative", (selector, d)
    assert d.get("isolation") == "isolate", (selector, d)
    assert "z-index" in d, (selector, d)
    z = int(d["z-index"])
    assert 0 <= z <= max_z, (selector, z)
    return z


# ---------------------------------------------------------------------------
# 1. /chat — 실시간 기사 지도 카드와 지도 컨테이너
# ---------------------------------------------------------------------------

def test_chat_driver_tracking_card_and_map_trap_leaflet_panes(client):
    style = _style(client.get("/chat").text)
    z_card = _assert_leaflet_trapped(style, ".tr-tracking")
    z_float = _assert_leaflet_trapped(style, ".tr-tracking.tr-tracking-float")
    z_map = _assert_leaflet_trapped(style, ".tr-driver-map")
    # 팝업(.modal 60)보다 반드시 낮다
    assert z_card < 60 and z_float < 60 and z_map < 60


def test_chat_tracking_card_still_shows_map_inside_tracking_box(client):
    html = client.get("/chat").text
    # 격리 대상 요소가 실제 지도/카드 요소에 걸린다
    assert '<div id="trTracking" class="tr-tracking hidden"' in html
    assert '<div id="trDriverMap" class="tr-driver-map hidden"' in html
    assert 'trackerMap.map = L.map(mapBox,' in html
    # 카드가 채팅 목록 맨 아래로 옮겨질 때도 같은 요소(tr-tracking-float)라 규칙이 유지된다
    assert 'box.classList.add("tr-tracking-float");' in html


def test_chat_pin_map_traps_leaflet_panes(client):
    style = _style(client.get("/chat").text)
    z = _assert_leaflet_trapped(style, ".pin-map")
    # 주소 자동완성 드롭다운(2000)은 지도 위에 떠야 한다 — 지도에 isolation 을 넣어도 별개 요소라 유지된다
    sugg = _decls(_rule(style, ".addr-suggestions"))
    assert int(sugg["z-index"]) > z
    assert 'id="pinMap" class="pin-map"' in client.get("/chat").text


# ---------------------------------------------------------------------------
# 2. 팝업 상대 z-index 순서는 그대로
# ---------------------------------------------------------------------------

def test_chat_modal_z_index_order_unchanged(client):
    style = _style(client.get("/chat").text)
    base = _decls(_rule(style, ".modal"))
    status = _decls(_rule(style, "#statusPopupModal"))
    push = _decls(_rule(style, "#orderPushPromptModal"))
    thanks = _decls(_rule(style, "#completedThanksModal"))
    photo = _decls(_rule(style, ".photo-modal"))
    assert base["z-index"] == "60"
    assert status["z-index"] == "90"
    assert push["z-index"] == "95"
    assert thanks["z-index"] == "100"
    assert photo["z-index"] == "110"
    assert 60 < 90 < 95 < 100 < 110


# ---------------------------------------------------------------------------
# 3. /admin — 배달 구역 지도도 Leaflet pane 을 가둔다
# ---------------------------------------------------------------------------

def test_admin_zone_map_traps_leaflet_panes(client):
    style = _style(client.get("/admin").text)
    z = _assert_leaflet_trapped(style, ".zone-map")
    # 지도 위 안내 배지(z-index 500)는 지도보다 위에 그대로 뜬다
    hint = _decls(_rule(style, ".zone-map-hint"))
    assert int(hint["z-index"]) > z
    assert 'id="zoneMap" class="zone-map"' in client.get("/admin").text


# ---------------------------------------------------------------------------
# 4. CSS 중괄호 균형 + 인라인 JS 파싱 (esprima)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/chat", "/admin"])
def test_style_blocks_have_balanced_braces_leaflet_modal(client, path):
    html = client.get(path).text
    for block in re.findall(r"<style[^>]*>(.*?)</style>", html, re.S | re.I):
        assert block.count("{") == block.count("}"), path


@pytest.mark.parametrize("name", ["chat.html", "admin.html"])
def test_inline_js_parses_with_esprima_leaflet_modal(name):
    esprima = pytest.importorskip("esprima")
    html = (ROOT / "web" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    assert scripts
    for src in scripts:
        esprima.parseScript(src)
