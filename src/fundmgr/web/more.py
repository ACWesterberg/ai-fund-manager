"""The pages under More: every trade, the universe, the prompt and the old books.

Read only, from what is stored. Nothing here fetches a price or asks a model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from markupsafe import Markup, escape

from fundmgr.web import today as t
from fundmgr.web import ui_charts

PAPER = "paper"
ALL = "all"
TRADES_STEP = 40
UNIVERSE_STEP = 50

# The four paused simulations and where their old pages are.
SIMS = (("config_global.yaml", "/sim", "GPT-5.6-sol Global Fund"),
        ("config_claude.yaml", "/sim-claude", "Claude Opus Global Fund"),
        ("config_buffett_gpt.yaml", "/sim-buffett", "GPT-5.6-sol Buffett Screen Fund"),
        ("config_buffett_claude.yaml", "/sim-buffett-claude", "Claude Opus Buffett Screen Fund"))


def day_and_year(day: date, today: date) -> str:
    return ui_charts.day_label(day) + ("" if day.year == today.year else f" {day.year}")


def count(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


# ── All trades ────────────────────────────────────────────────────────────────

@dataclass
class Trade:
    at: datetime
    book: str
    book_key: str
    paper: bool
    side: str
    ticker: str
    name: str
    shares: float
    price: float
    currency: str
    held: bool = False
    count: int = 1                   # above 1 for a paper book's day in one row

    @property
    def title(self) -> str:
        return f"{self.side.capitalize()} {self.name}" if self.count == 1 else self.book

    @property
    def sub(self) -> str:
        if self.count > 1:
            return f"paper · {self.count} fills"
        unit = "" if self.currency == "SEK" else f" {self.currency}"
        kind = "paper" if self.paper else "real"
        return f"{self.book} · {kind} · {t.number(self.shares)} @ {t.price_text(self.price)}{unit}"

    @property
    def amount(self) -> str:
        """Paper has no amount beside real ones, so the two are never read as one column."""
        if self.count > 1:
            return "–"
        unit = "" if self.currency == "SEK" else f" {self.currency}"
        return t.price_text(self.shares * self.price) + unit


def paper_books() -> list[tuple[dict, Any]]:
    from fundmgr import paper
    return [paper.open_portfolio(meta["slug"]) for meta in paper.list_portfolios(kind=PAPER)]


def _paper_names(store: Any) -> dict[str, str]:
    from fundmgr import accounts
    from fundmgr.engine import rules_book
    names = dict(accounts.names(store))
    try:
        names |= {p["ticker"]: p["name"] for p in rules_book._state(store).get("picks", []) if p.get("name")}
    except Exception:
        pass  # not the rules book, or a state nobody can read: the ticker will do
    return names


def _rows(store: Any) -> list[Any]:
    return store.get_transactions(limit=max(1, store.count_transactions()))


def trades(view: t.Today, which: str) -> list[Trade]:
    """Newest first. `which` is a book's key, 'paper', or 'all'."""
    out = []
    for book in view.books:
        if which in (ALL, book.key):
            out += [Trade(t.as_utc(x.timestamp), book.label, book.key, False, x.side, x.ticker,
                          book.name(x.ticker), x.shares, x.price_sek, x.currency or "SEK",
                          held=x.ticker in book.shares) for x in _rows(book.store)]
    if which in (ALL, PAPER):
        for meta, store in paper_books():
            names = _paper_names(store)
            rows = [Trade(t.as_utc(x.timestamp), meta["name"], meta["slug"], True, x.side, x.ticker,
                          t.nice_name(names.get(x.ticker) or x.ticker), x.shares, x.price_sek,
                          x.currency or "SEK") for x in _rows(store)]
            out += rows if which == PAPER else _by_day(rows)
    return sorted(out, key=lambda x: x.at, reverse=True)


def _by_day(rows: list[Trade]) -> list[Trade]:
    """One row for a paper book's day, so a rebalance does not bury the real trades."""
    days: dict[date, list[Trade]] = {}
    for row in rows:
        days.setdefault(row.at.astimezone(t.LOCAL).date(), []).append(row)
    out = []
    for same in days.values():
        first = max(same, key=lambda x: x.at)
        first.count = len(same)
        out.append(first)
    return out


def trade_count(view: t.Today) -> int:
    return sum(b.store.count_transactions() for b in view.books)


def trade_days(rows: list[Trade], today: date) -> list[dict]:
    days: list[dict] = []
    for row in rows:
        day = row.at.astimezone(t.LOCAL).date()
        if not days or days[-1]["day"] != day:
            days.append({"day": day, "label": f"{day:%a} {day_and_year(day, today)}", "rows": []})
        days[-1]["rows"].append(row)
    return days


# ── The universe ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Name:
    ticker: str
    name: str
    sector: str                      # "" when the list does not say
    country: str

    @property
    def sub(self) -> str:
        return " · ".join(p for p in (self.sector, self.country, self.ticker) if p)


_names_cache: tuple[tuple[str, float], list[Name]] | None = None


def universe(path: Path | str) -> list[Name]:
    """The names switched on in the list, by name. Kept until the file changes."""
    global _names_cache
    from fundmgr.config import get_enabled_tickers
    from fundmgr.data.fundamentals import normalise_sector
    try:
        key = (str(path), Path(path).stat().st_mtime)
        if _names_cache is None or _names_cache[0] != key:
            _names_cache = (key, sorted(
                (Name(u.yahoo_ticker, t.nice_name(u.name or u.yahoo_ticker), normalise_sector(u.sector) or "",
                      u.country or "") for u in get_enabled_tickers(path)), key=lambda n: n.name.casefold()))
        return _names_cache[1]
    except Exception:
        return []


def search(names: list[Name], text: str, unclassified: bool) -> list[Name]:
    words = text.casefold().split()
    return [n for n in names if not (unclassified and n.sector)
            and all(w in f"{n.name} {n.ticker} {n.sector} {n.country}".casefold() for w in words)]


# ── The prompt ────────────────────────────────────────────────────────────────

def _inline(text: str) -> str:
    text = str(escape(text))
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![*\w])\*([^*\s][^*]*)\*(?![*\w])", r"<em>\1</em>", text)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", text)


_RULE = re.compile(r"-{3,}$")
_BULLET = re.compile(r"\s*[-*]\s+")
_NUMBER = re.compile(r"\s*\d+[.)]\s+")


def markdown(text: str) -> Markup:
    """The Markdown the mandate uses: headings, lists, tables, bold. Everything is
    escaped before it is marked up, so a file can never bring its own HTML."""
    out: list[str] = []
    lines, i = text.splitlines(), 0

    def block(start: re.Pattern[str]) -> list[str]:
        nonlocal i
        items: list[str] = []
        while i < len(lines) and lines[i].strip():
            if start.match(lines[i]):
                items.append(start.sub("", lines[i], count=1).strip())
            elif lines[i][:1].isspace() and items:
                items[-1] += " " + lines[i].strip()
            else:
                break
            i += 1
        return items

    while i < len(lines):
        line = lines[i].strip()
        if not line or _RULE.match(line):
            i += 1
        elif line.startswith("#"):
            level = min(4, len(line) - len(line.lstrip("#")) + 1)
            out.append(f"<h{level}>{_inline(line.lstrip('#').strip())}</h{level}>")
            i += 1
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            head, *body = rows or [[]]
            out.append('<div class="table-scroll"><table><thead><tr>'
                       + "".join(f"<th>{_inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in body)
                       + "</tbody></table></div>")
        elif _BULLET.match(lines[i]):
            out.append("<ul>" + "".join(f"<li>{_inline(x)}</li>" for x in block(_BULLET)) + "</ul>")
        elif _NUMBER.match(lines[i]):
            out.append("<ol>" + "".join(f"<li>{_inline(x)}</li>" for x in block(_NUMBER)) + "</ol>")
        else:
            said = []
            while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith(("#", "|")) \
                    and not _BULLET.match(lines[i]) and not _NUMBER.match(lines[i]):
                said.append(_inline(lines[i].strip()))
                i += 1
            out.append(f"<p>{' '.join(said)}</p>")
    return Markup("\n".join(out))


@dataclass
class Mandate:
    title: str
    intro: Markup
    sections: list[tuple[str, Markup]]
    kill_title: str = ""
    kill: list[Markup] = field(default_factory=list)
    filename: str = ""


def mandate(cfg: Any) -> Mandate | None:
    """The mandate in its own sections, with the sell criteria lifted out."""
    try:
        text = Path(cfg.mandate_path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    head, *parts = re.split(r"(?m)^## +", text)
    found = re.search(r"(?m)^# +(.+)$", head)
    said = Mandate(title=found.group(1).strip() if found else "Mandate",
                   intro=markdown(re.sub(r"(?m)^# +.+$", "", head)), sections=[],
                   filename=Path(cfg.mandate_path).name)
    for part in parts:
        title, _, body = part.partition("\n")
        title = title.strip().rstrip(":")
        if title.lower().startswith("sell") and not said.kill:
            rows = [_NUMBER.sub("", x, count=1).strip() for x in body.splitlines() if _NUMBER.match(x)]
            if rows:
                said.kill_title = title
                said.kill = [Markup(_inline(x)) for x in rows]
                continue
        said.sections.append((title, markdown(body)))
    return said


def guidance(cfg: Any, today: date) -> dict:
    """What `fund optimize` has written for this fund, and which of it is in the prompt."""
    from fundmgr.engine.optimizer import guidance_versions
    try:
        found = guidance_versions(cfg)
    except Exception:
        found = {"current": None, "history": [], "candidates": []}

    def row(entry: dict, state: str) -> dict:
        when = t.as_utc(entry.get("created_at")) if isinstance(entry.get("created_at"), str) else None
        learned = entry.get("n_outcomes")
        parts = [f"written {day_and_year(when.astimezone(t.LOCAL).date(), today)}" if when else "",
                 f"from {count(learned, 'outcome')}" if isinstance(learned, int) else ""]
        return {"state": state, "text": str(entry["instructions"]).strip(),
                "sub": " · ".join(p for p in parts if p), "since": when}

    current = row(found["current"], "on") if found["current"] else None
    return {"current": current, "candidates": [row(c, "off") for c in found["candidates"]],
            "history": [row(h, "replaced") for h in found["history"]]}


def guidance_line(cfg: Any, today: date) -> str:
    current = guidance(cfg, today)["current"]
    if not current:
        return "guidance off"
    since = current["since"]
    return "guidance on" + (f" since {day_and_year(since.astimezone(t.LOCAL).date(), today)}" if since else "")


# ── The old books ─────────────────────────────────────────────────────────────

@dataclass
class Old:
    name: str
    kind: str                        # paper | live | simulation
    pill: str                        # archived | paused
    href: str
    start: date | None
    end: date | None
    change: float | None

    @property
    def period(self) -> str:
        """'Jan–Jun 2025', 'Oct 2026', 'Nov 2025–Oct 2026'."""
        if not self.start or not self.end:
            return "never valued"
        if (self.start.year, self.start.month) == (self.end.year, self.end.month):
            return f"{self.end:%b %Y}"
        first = f"{self.start:%b}" if self.start.year == self.end.year else f"{self.start:%b %Y}"
        return f"{first}–{self.end:%b %Y}"


def _old(name: str, kind: str, pill: str, href: str, store: Any, capital: float) -> Old:
    from fundmgr.reporting.dashboard import gain
    navs = store.get_nav_history()
    return Old(name, kind, pill, href,
               date.fromisoformat(navs[0].date[:10]) if navs else None,
               date.fromisoformat(navs[-1].date[:10]) if navs else None,
               gain(navs[-1].portfolio_nav_sek, capital, store.get_cash_flows())[1]
               if navs and capital else None)


def montrose_name(book: t.Book) -> str:
    """The Montrose account this book is kept in step with, or ""."""
    from fundmgr import accounts
    return book.store.get_meta(accounts.MONTROSE_KEY) or ""


def archive() -> list[Old]:
    """Paper books, old sleeves and the paused simulations.

    The rules-only baseline is left out: it is running, and has its page on Evidence.
    """
    from fundmgr import paper
    from fundmgr.config import CONFIG_DIR, load_config
    from fundmgr.engine import rules_book
    from fundmgr.state.store import Store
    out = []
    from fundmgr.web import book
    for kind in (PAPER, "live"):
        for meta in paper.list_portfolios(kind=kind):
            if meta["slug"] != rules_book.slug():
                _meta, store = paper.open_portfolio(meta["slug"])
                out.append(_old(meta["name"], kind, "archived", book.url(meta["slug"]), store,
                                meta["capital_sek"]))
    for filename, _old_page, name in SIMS:
        try:
            cfg = load_config(CONFIG_DIR / filename)
            if cfg.db_path.exists():  # opening a Store would create it
                out.append(_old(name, "simulation", "paused" if cfg.paused else "archived", book.url(book.sim_key(filename)),
                                Store(cfg.db_path), cfg.capital_sek))
        except Exception:
            continue  # a profile that no longer loads has no page to open either
    return sorted(out, key=lambda o: (o.end or date.min, o.name), reverse=True)
