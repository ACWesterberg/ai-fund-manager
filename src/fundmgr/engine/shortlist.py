"""The rules shortlist: the candidate list a formula would hand the model.

The screener decides which 75 of 1,605 names the model ever sees, and the
60-month study (`fund momentum-study`) found its price ranking picked names
that went on to trail the average one. This builds the alternative list for the
`rules_shortlist` shadow arm: the same run, the same model, the same book, but
the candidates are the top names by 3/6/12-month momentum above a size floor,
each shown with its momentum and Piotroski F-score. The real decision never
sees it; the shadow comparison scores the two decisions against each other.

Held and pinned names are always in the list and count toward its size, the
screener's own rule, because the model must be able to sell what it owns.

The F-score is shown, not filtered on. Filtering needs statements for every
name walked past, inside the real-money run, and Yahoo throttles without
saying so (see `rules_book`); a score that could not be read is simply absent
from that name's line. Scores are cached for a month: annual reports do not
change week to week.

Everything here is advisory. A name that could not be priced, sized or placed
on an exchange calendar is left out rather than risk the frozen case that the
other shadow pairs share.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Callable

from fundmgr.config import UniverseTicker
from fundmgr.data import fscore
from fundmgr.data.market_hours import _EXCHANGE_TO_CALENDAR
from fundmgr.data.prices import TickerFeatures, after_last_break
from fundmgr.engine.momentum_study import MOMENTUM_WINDOWS, composite_momentum
from fundmgr.engine.rules_book import company_key

VARIANT = "rules_shortlist"
MIN_CAP_MSEK = 500.0
MIN_TURNOVER_MSEK = 0.5
TURNOVER_WINDOW = 60
FSCORE_TTL_DAYS = 30
FSCORE_CACHE_KEY = "fscore_cache"
# Stop asking Yahoo after this many names in a row come back with nothing:
# that is throttling, and the run has a decision to make.
MAX_MISSES_IN_A_ROW = 5


@dataclass
class Shortlist:
    always: list[str]                              # held and pinned, shown whatever their rank
    ranked: list[str]                              # candidates, strongest momentum first
    momentum: dict[str, float] = field(default_factory=dict)
    fscores: dict[str, str] = field(default_factory=dict)

    @property
    def tickers(self) -> list[str]:
        return self.always + self.ranked

    def drop(self, tickers: set[str]) -> None:
        """Remove candidates (never a held name) that cannot go in the frozen case."""
        self.ranked = [t for t in self.ranked if t not in tickers]

    def annotations(self) -> dict[str, str]:
        out = {}
        for t in self.tickers:
            parts = []
            if t in self.momentum:
                parts.append(f"Momentum 3/6/12m {self.momentum[t]:+.0f}%")
            parts.append(f"F-score {self.fscores[t]}" if t in self.fscores else "F-score n/a")
            out[t] = " · ".join(parts)
        return out

    def selection_note(self) -> str:
        return (f"top {len(self.ranked)} by the mean of their 3, 6 and 12 month returns among "
                f"names above {MIN_CAP_MSEK:,.0f}M SEK market cap. Each block's last line gives "
                "that momentum and the Piotroski F-score: how many of nine tests of improving "
                "finances the last annual report passed, over how many could be answered")


def _momentum(store, ticker: str, rate: float | None = None,
              liquid_only: bool = True) -> float | None:
    """Composite momentum from a name's own clean history, or None if it has no read."""
    rows = after_last_break(store.get_prices(ticker))
    if len(rows) <= MOMENTUM_WINDOWS[-1]:
        return None
    if liquid_only:
        window = rows[-TURNOVER_WINDOW - 1:]
        turnover = median((r.get("close") or 0) * (r.get("volume") or 0) for r in window)
        if not rate or turnover * rate / 1e6 < MIN_TURNOVER_MSEK:
            return None
    closes = [r.get("close") for r in rows]
    return composite_momentum(closes, len(closes) - 1)


def build(features: dict[str, TickerFeatures], store, universe: list[UniverseTicker],
          always: set[str], top_n: int, fx: Callable[[str], float | None]) -> Shortlist:
    """Rank `features` by the rule and keep `top_n` names in all."""
    rows = {t.yahoo_ticker: t for t in universe}
    kept_always = sorted(t for t in always if t in features)
    taken = {company_key(rows[t]) for t in kept_always if t in rows}
    scored = []
    for ticker, feat in features.items():
        row = rows.get(ticker)
        if (ticker in always or row is None or feat.is_stale
                or (feat.market_cap_msek or 0) < MIN_CAP_MSEK
                or not _EXCHANGE_TO_CALENDAR.get((row.exchange or "").upper())):
            continue
        momentum = _momentum(store, ticker, fx(feat.currency))
        if momentum is not None:
            scored.append((momentum, ticker))
    scored.sort(key=lambda s: (-s[0], s[1]))

    out = Shortlist(always=kept_always, ranked=[])
    room = max(0, top_n - len(kept_always))
    for momentum, ticker in scored:
        if len(out.ranked) == room:
            break
        key = company_key(rows[ticker])
        if key in taken:
            continue
        taken.add(key)
        out.ranked.append(ticker)
        out.momentum[ticker] = momentum
    for ticker in kept_always:
        momentum = _momentum(store, ticker, liquid_only=False)   # shown whatever its turnover
        if momentum is not None:
            out.momentum[ticker] = momentum
    return out


def attach_fscores(shortlist: Shortlist, store,
                   score: Callable[[str], fscore.FScore | None] = fscore.fetch,
                   budget_seconds: float = 120.0) -> int:
    """Fill in each name's F-score from the month-long cache, fetching what is missing.

    Returns how many were fetched. A name Yahoo has nothing for is not cached,
    so it is asked again next week rather than marked scoreless for a month.
    Fetching stops at `budget_seconds`: this runs inside the weekly run, ahead
    of a decision that should not wait on a shadow arm's annotations.
    """
    now = datetime.now(timezone.utc)
    started = time.monotonic()
    try:
        cache = json.loads(store.get_meta(FSCORE_CACHE_KEY) or "{}")
    except ValueError:
        cache = {}
    fresh_after = (now - timedelta(days=FSCORE_TTL_DAYS)).isoformat()
    fetched = misses = 0
    for ticker in shortlist.tickers:
        entry = cache.get(ticker)
        if entry and entry.get("at", "") >= fresh_after:
            shortlist.fscores[ticker] = entry["label"]
            continue
        if misses >= MAX_MISSES_IN_A_ROW or time.monotonic() - started > budget_seconds:
            continue
        try:
            result = score(ticker)
        except Exception:
            result = None
        if result is None or not result.known:
            misses += 1
            continue
        misses = 0
        fetched += 1
        cache[ticker] = {"label": result.label, "year_end": result.year_end, "at": now.isoformat()}
        shortlist.fscores[ticker] = result.label
    if fetched:
        store.set_meta(FSCORE_CACHE_KEY, json.dumps(cache))
    return fetched
