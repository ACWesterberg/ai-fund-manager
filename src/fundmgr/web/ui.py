"""The redesigned interface (design system v2.1), served under /ui beside the old pages.

Slice 1 of the redesign: tokens, type, the band-and-sheet skeleton, navigation and
the components as template macros. The five main pages are placeholders that say
what will fill them; `/ui/kit` shows every component on the real tokens. Nothing
here reads or writes fund data yet. See `redesign/` for the design it is built from.
"""
from __future__ import annotations

import hashlib
import zlib
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader

WEB_DIR = Path(__file__).parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"
PREFIX = "/ui"

# (key, label, path below the prefix, icon). The order is the nav's order.
NAV: tuple[tuple[str, str, str, str], ...] = (
    ("today", "Today", "/", "inbox"),
    ("portfolio", "Portfolio", "/portfolio", "pie"),
    ("evidence", "Evidence", "/evidence", "trend"),
    ("lab", "Lab", "/lab", "flask"),
    ("more", "More", "/more", "dots"),
)

# What each main page will hold, said on its placeholder until its slice is built.
PLACEHOLDERS: dict[str, dict[str, str]] = {
    "today": {
        "what": "Orders and fills waiting on you, oldest first, and anything not working.",
        "old_path": "/accounts", "old_label": "Accounts",
    },
    "portfolio": {
        "what": "Real money across your accounts: holdings, accounts and activity.",
        "old_path": "/accounts", "old_label": "Accounts",
    },
    "evidence": {
        "what": "How the fund compares with the rules-only baseline and the index.",
        "old_path": "/learnings", "old_label": "Learnings",
    },
    "lab": {
        "what": "What-If runs and the experiments running beside the fund.",
        "old_path": "/whatif", "old_label": "What-If Lab",
    },
    "more": {
        "what": "Trades, universe, prompt, archive and account settings.",
        "old_path": "/", "old_label": "the current dashboard",
    },
}


def fmt_money(value: float | int | None, decimals: int = 0) -> str:
    """373744 → '373,744'; 412.4 with decimals=2 → '412.40'. The unit is set beside it."""
    if value is None:
        return "–"
    return f"{value:,.{decimals}f}"


def fmt_change(value: float | int | None, unit: bool = True, decimals: int = 1) -> str:
    """Direction as an arrow, never a colour: 1.1 → '↑ 1.1 %', -0.4 → '↓ 0.4 %'.
    With unit=False the percent sign is left to a heading above the row ('↑ 2.0')."""
    if value is None:
        return "–"
    shown = f"{abs(value):,.{decimals}f}"
    if float(shown.replace(",", "")) == 0:
        arrow = "→"
    else:
        arrow = "↑" if value > 0 else "↓"
    return f"{arrow} {shown}" + (" %" if unit else "")


def monogram(ticker: str, name: str | None = None) -> dict[str, str]:
    """Two letters and one of the four monogram fills, stable for a ticker across
    processes (so not Python's salted hash)."""
    source = "".join(ch for ch in (name or ticker) if ch.isalnum())
    letters = (source[:2] or "?").upper()
    index = zlib.crc32(ticker.upper().encode()) % 4 + 1
    return {"letters": letters, "tone": f"m{index}"}


def _asset_version() -> str:
    digest = hashlib.sha256()
    for path in sorted((STATIC_DIR / "ui").glob("*.*")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


_ASSET_VERSION = _asset_version()


def asset(path: str) -> str:
    """URL of a file under static/, with a version so a deploy is not served stale."""
    return f"/static/{path}?v={_ASSET_VERSION}"


env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
env.filters["money"] = fmt_money
env.filters["change"] = fmt_change
env.globals.update(asset=asset, monogram=monogram, ui_prefix=PREFIX, ui_nav=NAV)


def render(template: str, **context: object) -> HTMLResponse:
    return HTMLResponse(env.get_template(template).render(**context))


router = APIRouter(prefix=PREFIX)


@router.get("/kit", response_class=HTMLResponse)
def kit() -> HTMLResponse:
    return render("ui/kit.html", active="more", title="Components")


@router.get("/kit/level-2", response_class=HTMLResponse)
def kit_level_two() -> HTMLResponse:
    return render("ui/kit_level2.html", title="Mycronic", back=f"{PREFIX}/kit")


@router.get("/", response_class=HTMLResponse)
def today() -> HTMLResponse:
    return _placeholder("today")


@router.get("/{page}", response_class=HTMLResponse)
def main_page(page: str) -> HTMLResponse:
    if page == "today" or page not in PLACEHOLDERS:
        raise HTTPException(status_code=404)
    return _placeholder(page)


def _placeholder(key: str) -> HTMLResponse:
    label = next(label for nav_key, label, _path, _icon in NAV if nav_key == key)
    return render("ui/placeholder.html", active=key, title=label, page=PLACEHOLDERS[key])
