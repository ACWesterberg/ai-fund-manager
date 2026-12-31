"""Portfolio and the holdings list: what is owned, book by book.

Built on Today's read model, so both pages count the same money and agree on what
needs doing. Like Today it reads what is on disk: no broker, price feed or model.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any

from fundmgr import plan_source
from fundmgr.web import today as t
from fundmgr.web import ui_charts

TOP = 3                      # holdings shown on a book's card
UNCLASSIFIED = "Not classified"
PRICES_DUE = time(22, 30)    # the evening job has stored the day's closes by then

_sector_cache: tuple[tuple, dict[str, str]] | None = None


def _universe_sectors(path: Path | str) -> dict[str, str]:
    global _sector_cache
    from fundmgr.config import load_universe
    from fundmgr.data.fundamentals import normalise_sector
    try:
        key = (str(path), Path(path).stat().st_mtime)
        if _sector_cache is None or _sector_cache[0] != key:
            found = {row.yahoo_ticker: normalise_sector(getattr(row, "sector", None))
                     for row in load_universe(path)}
            _sector_cache = (key, {k: v for k, v in found.items() if v})
        return _sector_cache[1]
    except Exception:
        return {}


def sector_of(ticker: str, stores: list[Any]) -> str | None:
    """The universe's sector, else one from fundamentals already on disk."""
    from fundmgr.data.fundamentals import normalise_sector
    cfg, _store = t.deps()
    known = _universe_sectors(cfg.universe_path).get(ticker)
    if known:
        return known
    for store in stores:
        sector = normalise_sector((store.get_fundamentals(ticker) or {}).get("sector"))
        if sector:
            return sector
    return None


@dataclass
class Holding:
    book: t.Book
    ticker: str
    name: str
    shares: float
    value: float | None            # SEK
    weight: float | None
    gain_pct: float | None         # against the average cost, in SEK
    price: float | None            # in the quote's own currency
    currency: str
    price_day: date | None
    stale: bool                    # a newer close should be on disk by now
    day_change: float | None
    sector: str | None
    has_plan: bool
    items: list[t.Item] = field(default_factory=list)

    @property
    def needs_action(self) -> bool:
        return any(i.waiting for i in self.items)

    @property
    def price_from(self) -> str:
        return (f"price from {self.price_day:%a} {ui_charts.day_label(self.price_day)}"
                if self.price_day else "no price yet")

    def flags(self, shared_day: date | None = None, sector: bool = False) -> list[str]:
        """What the row has to say about itself. `shared_day` is a date the page
        already gives for all its prices, so only a row that differs repeats it."""
        out = [i.title.removeprefix(f"{self.name} · ") for i in self.items if i.waiting][:1]
        if not self.has_plan:
            out.append("no plan")
        if self.stale and (self.price_day is None or self.price_day != shared_day):
            out.append(self.price_from)
        if self.price and self.value is None:
            out.append(f"no recent {self.currency} rate")
        if sector and not self.sector:
            out.append("not classified")
        return out


def _expected_price_day(ticker: str, view: t.Today) -> date | None:
    """The latest day whose close ought to be stored, by the ticker's own calendar."""
    from fundmgr.data import market_hours
    mic = market_hours.calendar_for(ticker)

    def trades(day: date) -> bool:
        if not mic:
            return True
        noon = t.datetime.combine(day, time(12), t.LOCAL)
        return market_hours.is_trading_day(mic, noon) is not False

    slot = t.last_slot(view.now, [PRICES_DUE], trades)
    return slot.astimezone(t.LOCAL).date() if slot else None


def holding(view: t.Today, book: t.Book, ticker: str) -> Holding:
    shares, sek = book.shares.get(ticker, 0.0), book.prices_sek.get(ticker)
    cost = book.avg_cost.get(ticker)
    since = (view.now.date() - timedelta(days=30)).isoformat()
    closes = [r for r in book.store.get_prices(ticker, since) if r.get("close")]
    closes = closes or [r for r in book.store.get_prices(ticker) if r.get("close")][-2:]
    day = date.fromisoformat(closes[-1]["date"][:10]) if closes else None
    expected = _expected_price_day(ticker, view)
    is_fund = book.key == t.FUND
    levels = book.store.get_effective_stops().get(ticker) if is_fund else None
    return Holding(
        book=book, ticker=ticker, name=book.name(ticker), shares=shares,
        value=shares * sek if sek else None, weight=book.weight(ticker),
        gain_pct=100 * (sek / cost - 1) if sek and cost else None,
        price=book.prices.get(ticker), currency=book.currency(ticker), price_day=day,
        stale=bool(day is None or (expected and day < expected)),
        day_change=(100 * (closes[-1]["close"] / closes[-2]["close"] - 1)
                    if len(closes) > 1 else None),
        sector=sector_of(ticker, [book.store, *(b.store for b in view.books if b is not book)]),
        has_plan=bool(levels) if is_fund else plan_source.has_plan(book.store, ticker),
        items=[i for i in view.items
               if i.book is not None and i.book.key == book.key and i.ticker == ticker])


def holdings(view: t.Today, books: list[t.Book] | None = None) -> list[Holding]:
    """Every holding, the ones that need something first, then the largest."""
    found = [holding(view, b, ticker) for b in (view.chosen if books is None else books)
             for ticker, shares in b.shares.items() if shares]
    return sorted(found, key=lambda h: (not h.needs_action, -(h.value or 0), h.name))


def old_prices(rows: list[Holding]) -> date | None:
    """The day all these prices stopped at, when they are late together. The page says
    it once; a row then only speaks up when it is older still."""
    if not rows or not all(h.stale for h in rows):
        return None
    return max((h.price_day for h in rows if h.price_day), default=None)


@dataclass
class BookCard:
    book: t.Book
    value: float | None
    share: float | None            # of the real-money total
    line: str
    cash: float
    problems: list[t.Item]
    holdings: list[Holding]
    more: int


def _book_line(book: t.Book, rows: list[Holding], view: t.Today) -> str:
    whose = "run by the AI" if book.key == t.FUND else "your trades"
    waiting = [i for i in view.waiting if i.book is not None and i.book.key == book.key]
    if not waiting:
        return f"{whose} · {len(rows)} holding{'' if len(rows) == 1 else 's'}"
    rest = f" and {len(waiting) - 1} more" if len(waiting) > 1 else ""
    return f"{whose} · {waiting[0].title}{rest}"


def _cash(book: t.Book) -> float:
    try:
        return float(book.store.get_cash() or 0)
    except Exception:
        return 0.0


def _touched(view: t.Today, failure: t.Item) -> set[str]:
    return {b.key for b in view.chosen} & set(failure.data.get("books") or [])


def shared_problems(view: t.Today) -> list[t.Item]:
    """Failures that hit several of the accounts shown: said once, above the cards."""
    return [f for f in view.failures if len(_touched(view, f)) > 1]


def cards(view: t.Today) -> list[BookCard]:
    out = []
    total = sum(b.nav or 0 for b in view.chosen)
    alone = len(view.chosen) == 1
    for book in view.chosen:
        rows = holdings(view, [book])
        shown = rows if alone else rows[:TOP]
        out.append(BookCard(
            book=book, value=book.nav, share=100 * book.nav / total if book.nav and total else None,
            line=_book_line(book, rows, view), cash=_cash(book),
            problems=[f for f in view.failures if _touched(view, f) == {book.key}],
            holdings=shown, more=len(rows) - len(shown)))
    return sorted(out, key=lambda c: -(c.value or 0))


def mix(book_cards: list[BookCard]) -> list[dict]:
    """The bar's segments, largest first. The shade follows the size order, and the
    legend beside it carries the names and numbers."""
    valued = [c for c in book_cards if c.share]
    return [{"label": c.book.label, "share": c.share, "tone": min(i, 4)}
            for i, c in enumerate(valued, start=1)]


def total(view: t.Today) -> dict:
    valued = [b for b in view.chosen if b.navs]
    warn = next((f.data["warn"] for f in view.failures
                 if f.data.get("warn") and _touched(view, f)), None)
    left_out = [b.label for b in view.chosen if not b.navs and b.shares]
    if left_out and not warn:
        warn = f"{', '.join(left_out)} has no value yet and is not in the total"
    if len(view.chosen) == 1:
        heading = f"{view.chosen[0].label} · real money"
    else:
        heading = f"Real money in {len(valued)} account{'' if len(valued) == 1 else 's'}" if valued else "Real money"
    return {"heading": heading, "sum": sum(b.nav or 0 for b in valued), "warn": warn,
            "note": t.fund_valued(valued, view.now)}


def paper_books() -> int:
    """How many simulated books exist. Named so nobody looks for them in the total."""
    from fundmgr import paper
    return len(paper.list_portfolios("paper"))


FILTERS = (("", "All"), ("action", "Needs action"), ("noplan", "No plan"))


def filtered(rows: list[Holding], show: str, sector: str) -> list[Holding]:
    if show == "action":
        rows = [h for h in rows if h.needs_action]
    elif show == "noplan":
        rows = [h for h in rows if not h.has_plan]
    if sector:
        rows = [h for h in rows if (h.sector or UNCLASSIFIED) == sector]
    return rows


def sectors(rows: list[Holding]) -> list[str]:
    found = {h.sector or UNCLASSIFIED for h in rows}
    return sorted(found - {UNCLASSIFIED}) + ([UNCLASSIFIED] if UNCLASSIFIED in found else [])
