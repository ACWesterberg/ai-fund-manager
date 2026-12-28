"""The redesigned interface (design system v2.1), served under /ui beside the old pages.

Built in slices. Today is real: what waits on the owner, read in `web/today.py`,
opened in `web/today_sheet.py` and acted on in `web/today_actions.py`. The other
main pages are placeholders that say what will fill them; `/ui/kit` shows every
component on the real tokens. See `redesign/` for the design it is built from.
"""
from __future__ import annotations

import hashlib
import secrets
import zlib
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader

from fundmgr.web import today as today_view
from fundmgr.web import today_actions, today_sheet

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


def today_url(view: today_view.Today, item: str = "", done: str = "") -> str:
    """Today with the same account and period, and an item open when one is named."""
    query = {"account": view.account, "period": view.period if view.period != "1M" else "",
             "item": item, "done": done}
    shown = urlencode({k: v for k, v in query.items() if v})
    return f"{PREFIX}/" + (f"?{shown}" if shown else "")


def action_url(item_id: str, action: str) -> str:
    return f"{PREFIX}/items/{quote(item_id, safe='')}/{action}"


env.globals.update(asset=asset, monogram=monogram, ui_prefix=PREFIX, ui_nav=NAV,
                   today_url=today_url, action_url=action_url)


def render(template: str, **context: object) -> HTMLResponse:
    return HTMLResponse(env.get_template(template).render(**context))


# What the last action said, kept until the page after it has shown it once. In
# memory because it is one process and a lost sentence costs nothing.
_DONE: OrderedDict[str, dict] = OrderedDict()
_DONE_MAX = 50


def _remember(result: today_actions.Result, item_id: str) -> str:
    token = secrets.token_urlsafe(8)
    _DONE[token] = {"text": result.text, "undo": item_id if result.undo else ""}
    while len(_DONE) > _DONE_MAX:
        _DONE.popitem(last=False)
    return token


router = APIRouter(prefix=PREFIX)


@router.get("/kit", response_class=HTMLResponse)
def kit() -> HTMLResponse:
    return render("ui/kit.html", active="more", title="Components")


@router.get("/kit/level-2", response_class=HTMLResponse)
def kit_level_two() -> HTMLResponse:
    return render("ui/kit_level2.html", title="Mycronic", back=f"{PREFIX}/kit")


@router.get("/", response_class=HTMLResponse)
def today(period: str = "1M", account: str = "", item: str = "", done: str = "") -> HTMLResponse:
    view = today_view.build(account=account, period=period)
    opened = today_sheet.sheet_for(view, item) if item else None
    first = next((i.id for i in view.waiting + view.items), "")
    now = view.now.astimezone(today_view.LOCAL)
    return render(
        "ui/today.html", active="today", title="Today", view=view, nav_count=view.nav_count,
        clock=f"{now:%a} {now.day} {now:%b} · {now:%H:%M}", periods=list(today_view.PERIODS),
        tiles=today_view.tiles(view), groups=today_view.groups(view), money=today_view.money(view),
        opened=opened, panel=opened or (today_sheet.sheet_for(view, first) if first else None),
        all_clear=not (view.waiting or view.failures),
        next_run=today_view.when_text(view.next_run, view.now) if view.next_run else "",
        done=_DONE.pop(done, None))


@router.get("/earlier", response_class=HTMLResponse)
def earlier(done: str = "") -> HTMLResponse:
    view = today_view.build()
    return render("ui/earlier.html", title="Earlier", back=f"{PREFIX}/", view=view,
                  when=lambda at: today_view.when_text(at, view.now), done=_DONE.pop(done, None))


@router.post("/items/{item_id}/{action}")
def item_action(item_id: str, action: str, reason: str = Form(""), period: str = Form("1M"),
                account: str = Form(""), back: str = Form("")) -> RedirectResponse:
    if action != "undo" and action not in today_actions.ACTIONS:
        raise HTTPException(status_code=404)
    result = today_actions.act(item_id, action, reason)
    done = _remember(result, item_id)
    if back == "earlier":
        return RedirectResponse(f"{PREFIX}/earlier?done={done}", status_code=303)
    query = {"account": account, "period": period, "done": done}
    if action == "ticket":
        query["item"] = item_id  # the ticket, or why there is none, is in the sheet
    return RedirectResponse(f"{PREFIX}/?{urlencode(query)}", status_code=303)


@router.get("/{page}", response_class=HTMLResponse)
def main_page(page: str) -> HTMLResponse:
    if page not in PLACEHOLDERS:
        raise HTTPException(status_code=404)
    return _placeholder(page)


def _placeholder(key: str) -> HTMLResponse:
    label = next(label for nav_key, label, _path, _icon in NAV if nav_key == key)
    return render("ui/placeholder.html", active=key, title=label, page=PLACEHOLDERS[key])
