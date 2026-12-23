# -*- coding: utf-8 -*-
"""💊 우리약국 앱 아이콘 — 기존 녹색 '약' 아이콘 → 실제 WOORI PHARMACY 우리약국 캡슐 로고로 교체.

- 연욱님이 보내 주신 로고 사진(검은 위/아래 여백)에서 캡슐 + 'WOORI PHARMACY 우리약국' 로고 영역만 크롭해
  흰색/아이보리(#FAFBF6) 정사각형 캔버스 중앙에 좌우 약 9% 여백으로 배치한 PNG 생성.
- web/icon-192.png · icon-512.png · icon-maskable-512.png · apple-touch-icon.png(180) · icon.svg 갱신.
- manifest.json · chat.html · admin.html · sw.js 가 새 아이콘을 ?v=2 쿼리로 바라본다(캐시 무효화).
- 서버 라우트 /icon-192.png · /icon-512.png · /icon-maskable-512.png · /apple-touch-icon.png · /icon.svg.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

ICON_FILES = [
    ("icon-192.png", 192),
    ("icon-512.png", 512),
    ("icon-maskable-512.png", 512),
    ("apple-touch-icon.png", 180),
]


def _pil():
    Image = pytest.importorskip("PIL.Image")
    return Image


def _content_bbox(img, bg_threshold=225):
    """밝은 배경(아이보리)을 뺀 로고(캡슐·글자) 내용의 경계 상자."""
    Image = _pil()
    rgb = img.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    min_x, min_y, max_x, max_y = w, h, -1, -1
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if (r + g + b) / 3 < bg_threshold:
                min_x = min(min_x, x); max_x = max(max_x, x)
                min_y = min(min_y, y); max_y = max(max_y, y)
    return min_x, min_y, max_x, max_y


def test_logo_icon_pngs_have_expected_sizes_and_centered_logo_on_light_canvas():
    Image = _pil()
    for name, size in ICON_FILES:
        path = WEB / name
        assert path.is_file(), name
        with Image.open(path) as im:
            assert im.format == "PNG"
            assert im.size == (size, size), f"{name}: {im.size}"
            rgb = im.convert("RGB")
            # 이전 녹색(#0f766e) 아이콘이 아니라 아이보리 배경 — 평균 밝기가 밝다
            hist = rgb.convert("L").histogram()
            mean_lum = sum(i * c for i, c in enumerate(hist)) / sum(hist)
            assert mean_lum > 200, f"{name}: mean luminance {mean_lum:.1f}"
            # 모서리는 로고 배경색(아이보리 · #FAFBF6) 이다
            for corner in ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)):
                r, g, b = rgb.getpixel(corner)
                assert r > 235 and g > 235 and b > 225, f"{name}: corner {corner} = {(r, g, b)}"

        # 로고(캡슐 + WOORI PHARMACY 우리약국)가 가운데에 있고 좌우 여백은 약 8~13%
        min_x, min_y, max_x, max_y = _content_bbox(rgb)
        assert max_x > min_x and max_y > min_y, f"{name}: empty logo"
        content_w = max_x - min_x + 1
        content_h = max_y - min_y + 1
        left_margin = min_x / size
        right_margin = (size - 1 - max_x) / size
        assert 0.07 <= left_margin <= 0.15, f"{name}: left margin {left_margin:.3f}"
        assert 0.07 <= right_margin <= 0.15, f"{name}: right margin {right_margin:.3f}"
        # 정사각형 캔버스 가운데 — 위아래 여백은 거의 같다
        top_margin = min_y / size
        bottom_margin = (size - 1 - max_y) / size
        assert abs(top_margin - bottom_margin) <= 0.02, f"{name}: top {top_margin:.3f} vs bottom {bottom_margin:.3f}"
        # 가로가 세로보다 넓은 가로형 로고(캡슐 + 두 줄 글자) 비율 — 로고가 찌그러지지 않았다
        ratio = content_w / content_h
        assert 3.0 <= ratio <= 3.7, f"{name}: logo aspect ratio {ratio:.2f}"


def test_manifest_icons_point_to_new_logo_with_cache_bust(client):
    resp = client.get("/manifest.json")
    assert resp.status_code == 200
    data = json.loads(resp.text)
    icons = data["icons"]
    srcs = [icon["src"] for icon in icons]
    assert all("?v=2" in src for src in srcs), srcs
    for expected in ("/icon-192.png?v=2", "/icon-512.png?v=2", "/icon-maskable-512.png?v=2",
                     "/apple-touch-icon.png?v=2", "/icon.svg?v=2"):
        assert expected in srcs, expected
    sizes = {icon.get("sizes") for icon in icons}
    assert "192x192" in sizes and "512x512" in sizes and "180x180" in sizes
    assert any(icon.get("purpose") == "maskable" for icon in icons)
    assert not any(src.endswith("icon-192.png") for src in srcs)  # 버전 없는 옛 경로 금지


def test_chat_admin_sw_reference_new_logo_with_cache_bust(client):
    chat = client.get("/chat").text
    head = chat[chat.index("<head>"):chat.index("</head>")]
    assert '<link rel="icon" href="/icon.svg?v=2" type="image/svg+xml">' in head
    assert '<link rel="icon" href="/icon-192.png?v=2" type="image/png">' in head
    assert '<link rel="icon" href="/icon-512.png?v=2" type="image/png" sizes="512x512">' in head
    assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png?v=2">' in head
    assert 'icon: "/icon-192.png?v=2"' in chat and 'badge: "/icon-192.png?v=2"' in chat
    assert 'icon: "/icon-192.png"' not in chat and 'badge: "/icon-192.png"' not in chat

    admin = client.get("/admin").text
    assert 'href="/apple-touch-icon.png?v=2"' in admin
    assert 'icon: "/icon-192.png?v=2"' in admin
    assert 'icon: "/icon-192.png"' not in admin

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.text.count('"/icon-192.png?v=2"') == 4
    assert '"/icon-192.png"' not in sw.text


def test_icon_routes_serve_new_logo_pngs_and_svg(client):
    for name, _size in ICON_FILES:
        path = f"/{name}"
        for url in (path, path + "?v=2"):
            resp = client.get(url)
            assert resp.status_code == 200, url
            assert "image/png" in resp.headers["content-type"], url
            assert resp.content == (WEB / name).read_bytes(), url
            assert resp.content[:8] == b"\x89PNG\r\n\x1a\n", name

    svg = client.get("/icon.svg?v=2")
    assert svg.status_code == 200
    assert "image/svg+xml" in svg.headers["content-type"]
    assert "data:image/png;base64," in svg.text
    assert "우리약국" in svg.text
    # 인라인 base64 PNG 가 유효한 PNG 시작 바이트로 시작한다
    m = re.search(r"data:image/png;base64,([A-Za-z0-9+/=]+)", svg.text)
    assert m
    import base64
    assert base64.b64decode(m.group(1))[:8] == b"\x89PNG\r\n\x1a\n"
