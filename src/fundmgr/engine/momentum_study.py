"""Which ranking picked the better names: the screener's, or 3/6/12-month momentum? Free.

The screener ranks on returns over 1, 5, 20 and 60 sessions, with the 20-day
return weighted most. The published evidence for momentum is on 3 to 12 months,
and returns over a month or less have tended to reverse. Before a weight
changes, this replays both rankings on the fund's own universe: at each month
end it ranks every name both ways from the prices known that day, takes the top
N of each, and measures what those names went on to do against the index.

Only the price part of the screener score can be replayed (momentum, trend,
RSI, distance from the 52-week high, relative volume). The fundamentals,
analyst and earnings-date terms read a cache that holds today's values only, so
they are left out of both rankings rather than leaked in from the future.

What the numbers cannot carry:
  • The universe is today's list. A name delisted since is missing from every
    row, which flatters all of them, the riskier ranking most.
  • A market-cap floor uses today's market cap, for the same reason.
  • Month-end dates a quarter apart share most of a 63-session window, so the
    dates are not independent at that horizon; the interval ignores it.
  • Returns are in each name's own currency against the fund's benchmark.
  • A close more than 5× or under a fifth of the one before is read as a break
    in the data, not a return: Yahoo leaves some reverse splits unadjusted
    (ATANA.ST, 0.002 to 30.00 overnight), and one of those in a list of ten
    made its average +2,494%. A name is not ranked with a break in the 12
    months behind it, nor scored over a window with one in it. The rare real
    move that large is lost with them.

Each date is one observation (the equal-weight mean of the group that day), so
`n` is the number of month ends, not the number of stock-days.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import date
from statistics import mean
from typing import Callable

import pandas as pd
from financedata import rsi_series

from fundmgr.data.prices import TickerFeatures
from fundmgr.data.screener import _score
from fundmgr.engine.report_events import _ensure_benchmark, _fetch_history, abnormal
from fundmgr.engine.volume_study import describe

MOMENTUM_WINDOWS = (63, 126, 252)   # 3, 6 and 12 months in sessions
HORIZONS = (20, 28, 63)             # a month, the fund's own horizon, a quarter
BOOK_SIZE = 10                      # the rules-only book holds ten names
MAX_GAP_DAYS = 7                    # a name not traded for a week is not rankable
BREAK_RATIO = 5.0                   # a one-day move past this, either way, is a data break
MIN_POOL = 3                        # dates with fewer than MIN_POOL × top names are skipped

GROUPS = ("all", "screener", "momentum", "momentum_book")
# (label, group, minus group): each date's difference, so a month that was bad
# for small names as a whole does not count against whichever list held more.
SPREADS = (
    ("screener − every name", "screener", "all"),
    ("momentum − every name", "momentum", "all"),
    ("momentum − screener", "momentum", "screener"),
)


def composite_momentum(closes: list[float], i: int) -> float | None:
    """Mean of the 3, 6 and 12 month returns (%) at index i; None without 12 months."""
    if i < MOMENTUM_WINDOWS[-1] or not closes[i]:
        return None
    parts = []
    for n in MOMENTUM_WINDOWS:
        base = closes[i - n]
        if not base:
            return None
        parts.append((closes[i] / base - 1) * 100)
    return mean(parts)


class _Name:
    """One name's history with the screener's price inputs worked out once."""

    def __init__(self, series: list[dict]):
        self.series = series
        self.dates = [r["date"] for r in series]
        self.closes = [r.get("close") for r in series]
        closes = pd.Series(self.closes, dtype="float64")
        highs = pd.Series([r.get("high") or r.get("close") for r in series], dtype="float64")
        volumes = pd.Series([r.get("volume") for r in series], dtype="float64")
        self._ma50 = closes.rolling(50).mean()
        self._ma200 = closes.rolling(200).mean()
        self._rsi = rsi_series(closes)
        self._high = highs.rolling(252).max()
        self._avg_vol = volumes.shift(1).rolling(20).mean()
        self._volumes = volumes
        self.breaks = [j for j in range(1, len(self.closes))
                       if self.closes[j] and self.closes[j - 1]
                       and not 1 / BREAK_RATIO <= self.closes[j] / self.closes[j - 1] <= BREAK_RATIO]

    def clean(self, start: int, end: int) -> bool:
        """No data break after `start` up to and including `end`."""
        return bisect_right(self.breaks, end) == bisect_right(self.breaks, start)

    def index_at(self, day: str) -> int | None:
        """The last close on or before `day`, if the name traded that week."""
        i = bisect_right(self.dates, day) - 1
        if i < 0 or not self.closes[i]:
            return None
        gap = (date.fromisoformat(day) - date.fromisoformat(self.dates[i])).days
        return i if gap <= MAX_GAP_DAYS else None

    def _ret(self, i: int, n: int) -> float | None:
        base = self.closes[i - n] if i >= n else None
        return (self.closes[i] / base - 1) * 100 if base else None

    def screener_score(self, i: int) -> float:
        """The screener's score from the price inputs alone, as of index i."""
        close = self.closes[i]

        def known(value) -> bool:
            return value is not None and not pd.isna(value)

        ma50, ma200, high = self._ma50.iloc[i], self._ma200.iloc[i], self._high.iloc[i]
        rsi, avg_vol, vol = self._rsi.iloc[i], self._avg_vol.iloc[i], self._volumes.iloc[i]
        feat = TickerFeatures(
            ticker="", name="", last_price=close, last_date=self.dates[i],
            data_age_trading_days=0,
            return_1d_pct=self._ret(i, 1), return_5d_pct=self._ret(i, 5),
            return_20d_pct=self._ret(i, 20), return_60d_pct=self._ret(i, 60),
            rsi_14=float(rsi) if i >= 14 and known(rsi) else None,
            above_ma50=bool(close > ma50) if known(ma50) else None,
            above_ma200=bool(close > ma200) if known(ma200) else None,
            rel_volume=float(vol / avg_vol) if known(vol) and known(avg_vol) and avg_vol > 0 else None,
        )
        if known(high) and high > 0:
            feat.pct_from_52w_high = (close / high - 1) * 100
        return _score(feat)


def month_ends(dates: list[str]) -> list[str]:
    """The last session of each month, leaving out the month still running."""
    return [a for a, b in zip(dates, dates[1:]) if a[:7] != b[:7]]


def cached_caps_msek(store, tickers: list) -> dict[str, float]:
    """Today's market cap in millions of SEK for every name the cache can size."""
    from fundmgr.data.fx import rate_to_sek

    rates: dict[str, float | None] = {}
    out: dict[str, float] = {}
    for t in tickers:
        data = store.get_fundamentals(t.yahoo_ticker) or {}
        cap, cur = data.get("market_cap"), (data.get("currency") or t.currency or "SEK").upper()
        if not cap:
            continue
        if cur not in rates:
            rates[cur] = rate_to_sek(cur, store)
        if rates[cur]:
            out[t.yahoo_ticker] = cap * rates[cur] / 1e6
    return out


def run_study(store, cfg, tickers: list, years: int = 5, top: int | None = None,
              min_cap_msek: float = 0.0, caps: dict[str, float] | None = None,
              fetch: bool = True, echo: Callable[[str], None] = print) -> dict:
    top = top or cfg.screener.top_n
    days = 365 * years + 30
    if fetch:
        echo(f"  Fetching {years}y of prices for {len(tickers)} names…")
        _fetch_history(store, tickers, days, echo)
    bench = _ensure_benchmark(store, cfg, days)

    dropped_for_size = 0
    if min_cap_msek > 0:
        caps = caps if caps is not None else cached_caps_msek(store, tickers)
        sized = [t for t in tickers if caps.get(t.yahoo_ticker, 0.0) >= min_cap_msek]
        dropped_for_size = len(tickers) - len(sized)
        unsized = sum(1 for t in tickers if t.yahoo_ticker not in caps)
        if unsized:
            echo(f"  {unsized} of the {dropped_for_size} names under the floor have no market cap "
                 "in the fundamentals cache; a weekly run fills it.")
        tickers = sized

    names = {}
    for t in tickers:
        series = store.get_prices(t.yahoo_ticker)
        if len(series) > MOMENTUM_WINDOWS[-1]:
            names[t.yahoo_ticker] = _Name(series)
    echo(f"  {len(names)}/{len(tickers)} names have more than 12 months of prices.")

    rows: dict[str, dict[int, list[float]]] = {g: {n: [] for n in HORIZONS} for g in GROUPS}
    spreads: dict[str, dict[int, list[float]]] = {
        label: {n: [] for n in HORIZONS} for label, _, _ in SPREADS}
    used_dates: list[str] = []
    pools: list[int] = []
    overlaps: list[float] = []

    for day in month_ends(bench.dates):
        ranked = []
        for ticker, name in names.items():
            i = name.index_at(day)
            momentum = composite_momentum(name.closes, i) if i is not None else None
            if momentum is None or not name.clean(i - MOMENTUM_WINDOWS[-1], i):
                continue
            ranked.append((ticker, i, name.screener_score(i), momentum))
        if len(ranked) < MIN_POOL * top:
            continue

        by_screener = sorted(ranked, key=lambda r: (-r[2], r[0]))[:top]
        by_momentum = sorted(ranked, key=lambda r: (-r[3], r[0]))
        picks = {"all": ranked, "screener": by_screener, "momentum": by_momentum[:top],
                 "momentum_book": by_momentum[:BOOK_SIZE]}

        day_means: dict[str, dict[int, float]] = {g: {} for g in GROUPS}
        for group, members in picks.items():
            for n in HORIZONS:
                values = []
                for ticker, i, _, _ in members:
                    series = names[ticker].series
                    scorable = i + n < len(series) and names[ticker].clean(i, i + n)
                    r = abnormal(series, bench, i, i + n) if scorable else None
                    if r:
                        values.append(r[1])
                # A horizon most of the group has not reached yet is not scored:
                # the few that have are the ones with the most recent bars.
                if len(values) >= max(1, len(members) // 2):
                    day_means[group][n] = mean(values)
        if not day_means["all"]:
            continue

        used_dates.append(day)
        pools.append(len(ranked))
        overlaps.append(len({r[0] for r in by_screener} & {r[0] for r in by_momentum[:top]}) / top)
        for group in GROUPS:
            for n, value in day_means[group].items():
                rows[group][n].append(value)
        for label, group, minus in SPREADS:
            for n in HORIZONS:
                if n in day_means[group] and n in day_means[minus]:
                    spreads[label][n].append(day_means[group][n] - day_means[minus][n])

    return {
        "years": years, "top": top, "min_cap_msek": min_cap_msek,
        "dropped_for_size": dropped_for_size, "n_tickers": len(tickers), "covered": len(names),
        "broken": sum(1 for name in names.values() if name.breaks),
        "dates": used_dates, "pool": mean(pools) if pools else 0.0,
        "overlap": mean(overlaps) if overlaps else 0.0,
        "rows": rows, "spreads": spreads,
    }


def format_study(result: dict) -> str:
    top = result["top"]
    labels = {
        "all": "every name",
        "screener": f"screener top {top}",
        "momentum": f"momentum top {top}",
    }
    if top != BOOK_SIZE:
        labels["momentum_book"] = f"momentum top {BOOK_SIZE}"
    width = max(len(v) for v in [*labels.values(), *(label for label, _, _ in SPREADS)])
    dates = result["dates"]
    lines = ["\n─── Screener ranking vs 3/6/12-month momentum — base rates ───"]
    if not dates:
        lines.append(
            f"  No month end had {MIN_POOL * top} rankable names with 12 months of prices behind "
            "them.\n  Fetch more history (--years) or lower --top.")
        return "\n".join(lines)
    floor = (f" Market cap floor {result['min_cap_msek']:,.0f}M SEK at today's values "
             f"dropped {result['dropped_for_size']} names."
             if result["min_cap_msek"] > 0 else "")
    lines += [
        f"  {len(dates)} month ends, {dates[0]} to {dates[-1]}; about {result['pool']:.0f} rankable "
        f"names on each.{floor}",
        f"  The two top-{top} lists shared {result['overlap'] * 100:.0f}% of their names on average.",
        f"  {result['broken']} names have a break in their prices (a one-day move past "
        f"{BREAK_RATIO:g}×); they sit out the months it touches.",
        "  Each row: the group's equal-weight abnormal return (names less the index), one",
        "  observation per month end.",
    ]
    for n in HORIZONS:
        lines.append(f"\n  +{n} trading days:")
        for group, label in labels.items():
            lines.append(_wide_row(label, describe(result["rows"][group][n]), width))
        lines.append("    differences, month by month:")
        for label, _, _ in SPREADS:
            lines.append(_wide_row(label, describe(result["spreads"][label][n]), width))
    lines.append(
        "\n  Read: the differences are the question. An interval clear of zero says one"
        "\n  list did better than the other; spanning zero, this history cannot tell."
        "\n  Judge a list against 'every name', not against zero: an equal-weight basket"
        "\n  of small names drifts from a cap-weighted index on its own. Only survivors"
        "\n  are in the universe, and the fundamentals part of the screener score is not"
        "\n  replayed."
    )
    return "\n".join(lines)


def _wide_row(label: str, s: dict, width: int) -> str:
    """`_fmt_row` with room for the longer labels here."""
    if not s.get("n"):
        return f"    {label:<{width}} n=0"
    lo, hi = s["ci"]
    return (f"    {label:<{width}} n={s['n']:<3} mean {s['mean']:+6.2f}%  median {s['median']:+6.2f}%  "
            f"up {s['pos_share'] * 100:3.0f}%  90% CI [{lo:+.2f}, {hi:+.2f}]")
