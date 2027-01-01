"""Record a fill by hand: bookkeeping for a trade the sync has not seen.

No password, but an Undo. What looks like a mistake (the same fill twice, a name the
book has never met) is asked about once and not refused.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from fundmgr.vision.portfolio_photo import to_float
from fundmgr.web import portfolio
from fundmgr.web import today as t

UNDO = "fill-"


@dataclass
class Draft:
    ticker: str = ""
    side: str = "buy"
    shares: str = ""
    price: str = ""
    fee: str = ""
    day: str = ""
    errors: dict[str, str] = field(default_factory=dict)
    confirm: str = ""                # what the owner is asked to look at again
    problem: str = ""

    @property
    def total(self) -> float | None:
        shares, price = to_float(self.shares), to_float(self.price)
        if not shares or not price:
            return None
        fee = to_float(self.fee) or 0
        return shares * price + (fee if self.side == "buy" else -fee)


def read(form: dict[str, str], today: date) -> Draft:
    draft = Draft(**{k: form.get(k, "").strip() for k in ("ticker", "side", "shares", "price", "fee", "day")})
    draft.ticker = draft.ticker.upper()
    if not draft.ticker or " " in draft.ticker:
        draft.errors["ticker"] = "Write the ticker as Yahoo does, for example VOLV-B.ST."
    if draft.side not in ("buy", "sell"):
        draft.side = "buy"
        draft.errors["side"] = "Choose buy or sell."
    for name, word in (("shares", "the number of shares"), ("price", "the price of one share")):
        value = to_float(getattr(draft, name))
        if value is None or not math.isfinite(value) or value <= 0:
            draft.errors[name] = f"Write {word} as a number above 0."
    fee = to_float(draft.fee) if draft.fee else 0.0
    if fee is None or not math.isfinite(fee) or fee < 0:
        draft.errors["fee"] = "Write the fee as a number, or leave it empty for none."
    try:
        day = date.fromisoformat(draft.day)
    except ValueError:
        draft.errors["day"] = "Choose the day it was filled."
    else:
        if day > today:
            draft.errors["day"] = "That day has not been yet."
    return draft


def _doubt(book: t.Book, draft: Draft, ticker: str, when: datetime, seen: list[Any]) -> str:
    from fundmgr import paper
    twice = paper.duplicate_fill_note(seen, override="save it again below")
    if twice:
        return twice
    if draft.side == "buy" and ticker not in book.shares and ticker not in book.names:
        return f"{ticker} is not in this account or in the list of stocks. Check the spelling before you save."
    return ""


def save(book: t.Book, draft: Draft, sure: bool) -> tuple[str, str] | None:
    """Book it. (what to say, the undo's id), or None with the reason on the draft."""
    from fundmgr import paper
    from fundmgr.state.models import Transaction
    ticker = draft.ticker if book.key == t.FUND or draft.ticker in book.shares \
        else paper.snap_ticker_to_plan(book.store, draft.ticker)[0]
    now = datetime.now(timezone.utc)
    day = date.fromisoformat(draft.day)
    when = now if day == now.astimezone(t.LOCAL).date() \
        else datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
    shares, price, fee = to_float(draft.shares), to_float(draft.price), to_float(draft.fee) or 0.0
    # The fund's own commands store times without a zone, and the two must sort together.
    stamp = when.replace(tzinfo=None) if book.key == t.FUND else when
    if not sure:
        draft.confirm = _doubt(book, draft, ticker, when,
                               book.store.find_similar_fills(ticker, draft.side, shares, price, stamp))
        if draft.confirm:
            return None
    try:
        book.store.apply_fill(Transaction(ticker=ticker, side=draft.side, shares=shares, price_sek=price, fee_sek=fee,
                                          source="fill", timestamp=stamp,
                                          currency="SEK" if book.key == t.FUND else book.currency(ticker)))
    except ValueError as exc:
        draft.problem = {
            "Cannot sell more shares than the portfolio holds":
                f"{book.label} holds {t.number(book.shares.get(ticker, 0))} of {ticker}, fewer than that.",
            "Insufficient cash for this fill including fees":
                f"{book.label} has too little cash for it. Record the deposit first, or wait for the sync.",
        }.get(str(exc), str(exc))
        return None
    booked = _newest(book.store)
    said = f"{'Bought' if draft.side == 'buy' else 'Sold'} {t.number(shares)} {book.name(ticker)} in {book.label}"
    _after(book, day)
    if book.key != t.FUND and draft.side == "buy" and not portfolio.plan_source.has_plan(book.store, ticker):
        from fundmgr.web import paper as paper_web
        if paper_web._start_plan_job(book.slug, tickers=[ticker]):
            said += " · its plan is being written"
    return said, f"{UNDO}{book.key}:{booked.id}"


def _newest(store: Any) -> Any | None:
    """The one written last. `undo_last_fill` goes by that, and the list goes by trade day."""
    return max(store.get_transactions(limit=max(1, store.count_transactions())), key=lambda x: x.id, default=None)


def _after(book: t.Book, day: date) -> None:
    """Value the book again. The fill is stored already, so a failure here stays quiet."""
    from fundmgr import cli, paper
    try:
        if book.key == t.FUND:
            cli._mark_after_ledger_change(t.deps()[0], book.store, day.isoformat())
        else:
            paper.mark_nav(book.store, paper.cached_prices_sek(book.store, book.currencies))
    except Exception:
        pass


def undo(view: t.Today, token: str) -> str:
    key, _, number = token.removeprefix(UNDO).rpartition(":")
    book = next((b for b in view.books if b.key == key), None)
    latest = _newest(book.store) if book else None
    if latest is None or str(latest.id) != number:
        return "Something was booked after it, so I can’t undo this one here."
    book.store.undo_last_fill()
    _after(book, t.as_utc(latest.timestamp).astimezone(t.LOCAL).date())
    return f"{book.name(latest.ticker)}: the fill was taken out again"
