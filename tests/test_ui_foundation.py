"""Slice 1 of the redesign: tokens, skeleton, navigation and components under /ui."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from fundmgr import paper
from fundmgr.broker import montrose
from fundmgr.state.store import Store
from fundmgr.web import today, ui
from fundmgr.web.auth import protect_dashboard

ROOT = Path(__file__).resolve().parent.parent
MAIN_PATHS = ["/ui/", "/ui/portfolio", "/ui/evidence", "/ui/lab", "/ui/more"]


@pytest.fixture(autouse=True)
def empty_books(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Today reads real stores; here it gets a fresh install."""
    cfg = SimpleNamespace(universe_path=tmp_path / "universe.csv", paused=False,
                          montrose=SimpleNamespace(account_name="", import_from=None, lookback_days=60))
    store = Store(tmp_path / "fund.db")
    monkeypatch.setattr(today, "deps", lambda: (cfg, store))
    monkeypatch.setattr(paper, "PAPER_DIR", tmp_path / "paper")
    monkeypatch.setattr(montrose, "DATA_DIR", tmp_path)


def client(headers: dict[str, str] | None = None) -> TestClient:
    app = FastAPI()
    app.middleware("http")(protect_dashboard)
    app.include_router(ui.router)
    app.mount("/static", StaticFiles(directory=str(ui.STATIC_DIR)), name="static")
    return TestClient(app, headers=headers, follow_redirects=False)


@pytest.mark.parametrize("path", MAIN_PATHS + ["/ui/kit", "/ui/kit/level-2"])
def test_pages_render(path: str) -> None:
    response = client().get(path)
    assert response.status_code == 200
    assert "AI Fund Manager" in response.text


def test_unknown_page_is_not_found() -> None:
    assert client().get("/ui/nope").status_code == 404
    assert client().get("/ui/today").status_code == 404


def test_pages_and_assets_need_the_login() -> None:
    anonymous = client({"Authorization": "", "Accept": "text/html"})
    assert anonymous.get("/ui/").status_code == 303
    assert anonymous.get("/static/ui/ui.css").status_code in (303, 401)


@pytest.mark.parametrize("path", MAIN_PATHS)
def test_main_pages_mark_one_nav_item_current_in_each_nav(path: str) -> None:
    html = client().get(path).text
    # Once in the floating nav (phone) and once in the left rail (desktop).
    assert html.count('aria-current="page"') == 2
    for _key, label, _path, _icon in ui.NAV:
        assert label in html


def test_level_two_page_has_back_and_no_nav() -> None:
    html = client().get("/ui/kit/level-2").text
    assert 'aria-label="Back"' in html
    assert "floating-nav" not in html and 'class="rail"' not in html


def test_no_page_asks_another_site_for_anything() -> None:
    """The old base template loads Tailwind, fonts and Plotly from CDNs."""
    for path in MAIN_PATHS + ["/ui/kit", "/ui/kit/level-2"]:
        html = client().get(path).text
        assert not re.findall(r'(?:src|href)="(?:https?:)?//', html), path
    css = (ui.STATIC_DIR / "ui" / "ui.css").read_text()
    assert "http" not in css


def test_every_linked_asset_is_served() -> None:
    c = client()
    html = c.get("/ui/kit").text
    urls = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', html))
    assert len(urls) >= 5
    for url in urls:
        assert c.get(url).status_code == 200, url
    for font in re.findall(r'url\("(fonts/[^"]+)"\)', (ui.STATIC_DIR / "ui" / "ui.css").read_text()):
        assert c.get(f"/static/ui/{font}").status_code == 200, font


def test_token_stylesheet_is_built_from_the_design_system() -> None:
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_ui_tokens.py"), "--check"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout
    built = (ui.STATIC_DIR / "ui" / "tokens.css").read_text()
    assert (ROOT / "redesign" / "design-system" / "tokens.css").read_text().strip() in built
    # The app follows the system setting; data-theme still wins where it is set.
    assert '@media (prefers-color-scheme: dark)' in built
    assert ':root:not([data-theme="light"])' in built


def test_stylesheet_uses_only_tokens_that_exist() -> None:
    tokens = set(re.findall(r"(--[a-z0-9-]+):", (ui.STATIC_DIR / "ui" / "tokens.css").read_text()))
    css = (ui.STATIC_DIR / "ui" / "ui.css").read_text()
    local = set(re.findall(r"(--[a-z0-9-]+):", css))
    assert local == {"--tile-hairline"}  # the one value the design gives in prose, not as a token
    used = set(re.findall(r"var\((--[a-z0-9-]+)", css))
    assert used - tokens - local == set()


def test_stylesheet_has_no_gain_or_loss_colours_and_no_small_text() -> None:
    css = (ui.STATIC_DIR / "ui" / "ui.css").read_text()
    # Colours come from tokens; the only literals are white on fixed dark fills.
    literals = set(re.findall(r"#[0-9a-fA-F]{3,8}\b", css))
    assert literals <= {"#fff"}
    sizes = [int(n) for n in re.findall(r"font-size:\s*(\d+)px", css)]
    assert min(sizes) >= 10 and [s for s in sizes if s < 12] == [10]  # 10px: monogram sm letters


def test_money_and_change_formatting() -> None:
    assert ui.fmt_money(373744) == "373,744"
    assert ui.fmt_money(412.4, 2) == "412.40"
    assert ui.fmt_money(None) == "–"
    assert ui.fmt_change(1.1) == "↑ 1.1 %"
    assert ui.fmt_change(-0.4) == "↓ 0.4 %"
    assert ui.fmt_change(2.0, unit=False) == "↑ 2.0"
    assert ui.fmt_change(-0.04) == "→ 0.0 %"
    assert ui.fmt_change(None) == "–"


def test_monogram_is_stable_and_never_a_logo() -> None:
    first = ui.monogram("SAAB-B.ST", "Saab B")
    assert first == ui.monogram("saab-b.st", "Saab B")
    assert first["letters"] == "SA" and first["tone"] in {"m1", "m2", "m3", "m4"}
    assert ui.monogram("KF")["letters"] == "KF"
    assert {ui.monogram(t)["tone"] for t in ("A", "B", "C", "D", "E", "F", "G", "H")} > {"m1"}


def test_order_card_button_is_not_nested_in_its_link() -> None:
    html = client().get("/ui/kit").text
    for card in re.findall(r'<div class="card order-card.*?</div>', html, re.S):
        link = re.search(r"<a class=\"order-link\".*?</a>", card, re.S)
        assert link and "<button" not in link.group(0)
        assert re.search(r'<button class="order-button"[^>]*aria-label="[^"]+"', card)


def test_user_text_is_escaped_in_components() -> None:
    template = ui.env.from_string(
        '{% import "ui/_macros.html" as ui %}{{ ui.order_card(t, n, title, "s", "1h", "Book", "Book it") }}')
    html = template.render(t="X", n="<b>x</b>", title="<script>alert(1)</script>")
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_the_real_app_serves_the_new_interface() -> None:
    from fundmgr.web.app import app

    paths = {getattr(route, "path", "") for route in app.routes}
    assert {"/ui/", "/ui/kit", "/static"} <= paths
