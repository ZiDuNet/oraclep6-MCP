from __future__ import annotations

import re
from pathlib import Path

from tests.conftest import login

SERVICE = Path(__file__).resolve().parents[1]
ROOT = SERVICE.parent
APP = SERVICE / "app"
HOME = APP / "static" / "home"
TEMPLATE = (APP / "templates" / "home.html").read_text(encoding="utf-8")

def test_home_is_prima_pilot_landing_with_real_entry_points():
    assert all(f'id="{name}"' in TEMPLATE for name in ("workflow", "demo", "tools", "skills"))
    assert '<b>84</b>' in TEMPLATE and '<b>33</b>' in TEMPLATE
    assert 'href="/skills"' in TEMPLATE
    assert 'href="/login?next=%2Faccount"' in TEMPLATE
    assert "/static/home/home.css?v={{ version }}" in TEMPLATE

def test_home_assets_exist_and_use_site_paths_only():
    assert (HOME / "home.css").is_file()
    assert (HOME / "home.js").is_file()
    assert (HOME / "data.js").is_file()
    for name in ("cover.jpg", "demo.mp4", "p6-wbs.jpg"):
        path = HOME / name
        assert path.is_file() and path.stat().st_size > 0
    refs = re.findall(r'(?:src|href|poster)="(/static/[^"?#]+)', TEMPLATE)
    assert refs
    for ref in refs:
        target = APP / ref.lstrip("/")
        assert target.is_file(), ref
    assert 'src="assets/' not in TEMPLATE and 'href="styles.css' not in TEMPLATE

def test_home_matches_promo_data_for_tools_and_cloud_skills():
    import json
    script = (HOME / "data.js").read_text(encoding="utf-8").strip()
    data = json.loads(script.removeprefix("window.PRIMAPILOT_DATA=").removesuffix(";"))
    assert len(data["tools"]) == 84
    assert len(data["skills"]) == 33
    assert len({t["slug"] for t in data["tools"]}) == 84
    assert len({s["slug"] for s in data["skills"]}) == 33
    seed = SERVICE / "seed_skills"
    expected = {"p6-" + p.stem for p in seed.glob("*.json") if p.name != "catalog.zh.json"}
    assert {s["slug"] for s in data["skills"]} == expected


def test_home_keeps_strict_csp_and_serves_media(client):
    response = client.get("/")
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "style-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "media-src 'self'" in csp
    assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    assert "style=" not in response.text
    video = client.get("/static/home/demo.mp4", headers={"Range": "bytes=0-1023"})
    assert video.status_code == 206
    assert video.headers["content-type"] == "video/mp4"


def test_home_remains_available_after_login(client):
    login(client)
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 200
    assert "个人中心" in response.text
    assert "管理后台" in response.text
