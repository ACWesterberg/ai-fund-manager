"""A rules-only paper book: the yardstick the model's judgement is measured against.

The funds compare models with each other and with an index, but nothing shows
what a plain formula would have done with the same universe. This book follows
one, mechanically, with no model call anywhere:

  1. every name in the universe with twelve months of clean prices,
  2. above a market-cap floor and a minimum daily turnover,
  3. ranked by the mean of its 3, 6 and 12 month returns,
  4. walking down that ranking, keep a name only if Piotroski's F-score passes,
  5. hold the first `size` at equal weight, and do it again a quarter later.

It is a paper book on the paper engine, so it gets a ledger, a daily NAV
against the benchmark and a page on the dashboard for free. The rule is written
into the book when it is created and read back at every rebalance: a yardstick
whose settings drift with each run measures nothing.

A rebalance sells what left the list, trims a holding only when it has grown
past `TRIM_AT` times its equal share (the paper engine's own drift line), and
splits the cash across the new names. Names that stay are otherwise left alone:
re-cutting ten positions to exactly 10% every quarter is turnover the formula
does not ask for.

Fails closed, like everything that books a trade: no live price, no FX rate or
a venue that is shut means nothing is booked that day, and the next weekday run
tries again.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Callable

from fundmgr import paper
from fundmgr.config import FeeConfig, UniverseTicker
from fundmgr.data import fscore
from fundmgr.engine.momentum_study import MOMENTUM_WINDOWS, _Name, composite_momentum
from fundmgr.state.models import RecommendationLog, Transaction

BOOK_NAME = "Rules baseline"
REBALANCE_DAYS = 91
TRIM_AT = 1.5                 # the paper engine's drift line: 1.5× target weight
TURNOVER_WINDOW = 60          # sessions behind the median daily turnover
MAX_SCORED = 60               # F-scores fetched per selection before giving up
# Yahoo throttles without saying so: statements come back empty and `.info`
# without a market cap, which reads exactly like a company that has neither.
# On 13 Dec every one of 39 candidates came back with no statements minutes
# after the same names had scored, and half the universe had no market cap.
# Taken at face value that skips the strongest names and books whatever got
# through. In the five-month replay no candidate lacked statements, so more
# than a few missing is a failed fetch, not a finding.
MAX_UNSCORED = 3
MAX_UNSIZED_SHARE = 0.25
HISTORY_DAYS = 420            # calendar days of prices a ranking needs
_fees = FeeConfig()

_COMPANY_NOISE = {"ab", "oyj", "asa", "as", "a", "s", "publ", "ser", "b", "pref", "group",
                  "holding", "corp", "plc", "abp", "sdb", "sek"}


@dataclass(frozen=True)
class Rule:
    size: int = 10
    min_cap_msek: float = 2000.0
    min_turnover_msek: float = 0.5
    min_fscore: int = 5           # of nine; a name with unknown tests is judged on its share
    min_fscore_known: int = 6     # fewer answerable tests than this is no score at all

    def describe(self) -> str:
        return (f"top {self.size} by 3/6/12-month momentum, market cap ≥ "
                f"{self.min_cap_msek:,.0f}M SEK, turnover ≥ {self.min_turnover_msek:g}M SEK/day, "
                f"F-score ≥ {self.min_fscore} of 9, equal weight, every {REBALANCE_DAYS} days")


@dataclass
class Pick:
    ticker: str
    name: str
    momentum_pct: float
    cap_msek: float
    fscore: str

    @property
    def reason(self) -> str:
        return (f"3/6/12-month momentum {self.momentum_pct:+.0f}%, F-score {self.fscore}, "
                f"market cap {self.cap_msek:,.0f}M SEK")


@dataclass
class Selection:
    day: str
    picks: list[Pick] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)     # "TICKER: why", in ranking order
    rankable: int = 0
    unsized: int = 0
    unscored: int = 0

    def problems(self) -> list[str]:
        """Why this selection cannot be trusted enough to book; empty when it can."""
        out = []
        if self.rankable and self.unsized > MAX_UNSIZED_SHARE * self.rankable:
            out.append(f"{self.unsized} of {self.rankable} rankable names have no market cap in "
                       "the fundamentals cache. A weekly run fills it; until then the size "
                       "floor would be choosing among the names Yahoo happened to answer for.")
        if self.unscored > MAX_UNSCORED:
            out.append(f"Yahoo returned no statements for {self.unscored} of the first names "
                       "checked, which is what throttling looks like. The F-score filter "
                       "would be dropping names for a failed fetch.")
        return out


def company_key(ticker: UniverseTicker) -> str:
    """One key per company, so a second listing is not a second position.

    ISIN when the universe has it; a third of the rows do not (NOKIA-SEK.ST,
    SOSI.ST), and those fall back to the name without its corporate words.
    """
    words = [w for w in re.sub(r"[^a-z0-9 ]", " ", ticker.name.lower()).split()
             if w not in _COMPANY_NOISE]
    return " ".join(words[:2]) or ticker.yahoo_ticker


def select(store, tickers: list[UniverseTicker], rule: Rule, caps: dict[str, float],
           day: str | None = None,
           score: Callable[[str, str], fscore.FScore | None] = fscore.fetch,
           fx: Callable[[str], float | None] | None = None) -> Selection:
    """Apply the rule as of `day` (today by default) to the prices in `store`."""
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if fx is None:
        from fundmgr.data.fx import rate_to_sek
        rates: dict[str, float | None] = {}

        def fx(currency: str) -> float | None:
            if currency not in rates:
                rates[currency] = rate_to_sek(currency, store)
            return rates[currency]

    out = Selection(day=day)
    ranked = []
    for t in tickers:
        series = store.get_prices(t.yahoo_ticker)
        if len(series) <= MOMENTUM_WINDOWS[-1]:
            continue
        name = _Name(series)
        i = name.index_at(day)
        if i is None or not name.clean(i - MOMENTUM_WINDOWS[-1], i):
            continue
        momentum = composite_momentum(name.closes, i)
        if momentum is None:
            continue
        out.rankable += 1
        cap = caps.get(t.yahoo_ticker)
        if cap is None:
            out.unsized += 1
            continue
        if cap < rule.min_cap_msek:
            continue
        rate = fx(t.currency)
        window = series[max(0, i - TURNOVER_WINDOW):i + 1]
        turnover = median((r.get("close") or 0) * (r.get("volume") or 0) for r in window)
        if not rate or turnover * rate / 1e6 < rule.min_turnover_msek:
            continue
        ranked.append((momentum, t, cap))
    ranked.sort(key=lambda r: (-r[0], r[1].yahoo_ticker))

    held: set[str] = set()
    for momentum, t, cap in ranked[:MAX_SCORED]:
        if len(out.picks) == rule.size or out.unscored > MAX_UNSCORED:
            break
        keys = {company_key(t)} | ({t.isin} if t.isin else set())
        if keys & held:
            out.dropped.append(f"{t.yahoo_ticker}: second listing of a company already picked")
            continue
        result = score(t.yahoo_ticker, day)
        if result is None:
            out.unscored += 1
        if result is None or result.known < rule.min_fscore_known:
            out.dropped.append(f"{t.yahoo_ticker}: no usable F-score"
                               f"{f' ({result.label})' if result else ''}")
            continue
        if result.share < rule.min_fscore / 9 - 1e-9:
            out.dropped.append(f"{t.yahoo_ticker}: F-score {result.label}")
            continue
        held |= keys
        out.picks.append(Pick(t.yahoo_ticker, t.name, round(momentum, 1), round(cap), result.label))
    return out


# ── The book ──────────────────────────────────────────────────────────────────

def slug() -> str:
    return paper.slugify(BOOK_NAME)


def exists() -> bool:
    return (paper.PAPER_DIR / f"{slug()}.db").exists()


def _state(store) -> dict:
    return json.loads(store.get_meta("paper_rules") or "{}")


def book_rule(store) -> Rule:
    """The rule this book was created with."""
    return Rule(**_state(store)["rule"])


def due(store, today: date | None = None) -> bool:
    last = _state(store).get("last_rebalance")
    today = today or datetime.now(timezone.utc).date()
    return not last or (today - date.fromisoformat(last)).days >= REBALANCE_DAYS


def next_rebalance(store) -> str:
    last = _state(store).get("last_rebalance")
    return (date.fromisoformat(last) + timedelta(days=REBALANCE_DAYS)).isoformat() if last else "now"


def closed_venues(tickers: list[str], universe: list[UniverseTicker]) -> list[str]:
    """Names whose exchange is known to be shut right now. Unknown runs as open."""
    from fundmgr.data.market_hours import is_exchange_open
    exchange = {t.yahoo_ticker: t.exchange for t in universe}
    return [t for t in tickers if is_exchange_open(exchange.get(t, "")) is False]


def _record(store, selection: Selection, rule: Rule, today: str) -> None:
    store.set_meta("paper_rules", json.dumps({
        "rule": asdict(rule),
        "last_rebalance": today,
        "picks": [asdict(p) for p in selection.picks],
        "dropped": selection.dropped,
    }))


def create(selection: Selection, rule: Rule, capital_sek: float, benchmark: str) -> list[str]:
    """Open the book: every pick bought at live prices, equal weight."""
    if selection.problems():
        raise ValueError("Not opened: " + " ".join(selection.problems()))
    if len(selection.picks) < rule.size:
        raise ValueError(f"Only {len(selection.picks)} of {rule.size} names passed the rule; "
                         "not opening a short book.")
    weight = round(100 / rule.size, 4)
    book_slug, log = paper.create_portfolio(
        BOOK_NAME, capital_sek, "",
        base_prompt=f"No model. Rule: {rule.describe()}.",
        model_label="rules: momentum + F-score",
        benchmark=benchmark,
        holdings_override=[{"ticker": p.ticker, "name": p.name, "weight_pct": weight,
                            "thesis": p.reason} for p in selection.picks],
    )
    _, store = paper.open_portfolio(book_slug)
    if len(store.get_positions()) < rule.size:
        # A book opened one name short is not the rule. Take it back down so
        # the next run opens it whole.
        paper.delete_portfolio(book_slug)
        raise ValueError("Not every pick could be priced; the book was not opened.\n"
                         + "\n".join(line for line in log if line.startswith("⚠")))
    _record(store, selection, rule, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    return log


def plan_trades(positions: dict[str, float], prices_sek: dict[str, float], cash: float,
                picks: list[str], size: int) -> list[dict]:
    """Sells, then trims, then buys, as {ticker, side, shares, price_sek, why}.

    Pure arithmetic on a priced book, so the same plan is shown by --dry-run
    and booked by the real run.
    """
    trades: list[dict] = []
    nav = cash + sum(shares * prices_sek[t] for t, shares in positions.items())
    target = nav / size
    for t, shares in positions.items():
        price = prices_sek[t]
        if t not in picks:
            trades.append({"ticker": t, "side": "sell", "shares": shares, "price_sek": price,
                           "why": "left the list"})
            cash += shares * price - _fees.calc(shares * price)
        elif shares * price > TRIM_AT * target:
            cut = round((shares * price - target) / price, 4)
            trades.append({"ticker": t, "side": "sell", "shares": cut, "price_sek": price,
                           "why": f"grown past {TRIM_AT:g}× its equal share"})
            cash += cut * price - _fees.calc(cut * price)
    joiners = [t for t in picks if t not in positions]
    for n, t in enumerate(joiners):
        gross = min(target, cash / (len(joiners) - n))
        fee = _fees.calc(gross)
        # Rounded down: a last buy rounded up by a ten-thousandth of a share
        # asks the ledger for more cash than there is, and it refuses the fill.
        shares = math.floor((gross - fee) / prices_sek[t] * 1e4) / 1e4
        if shares <= 0:
            continue
        trades.append({"ticker": t, "side": "buy", "shares": shares, "price_sek": prices_sek[t],
                       "why": "joined the list"})
        cash -= shares * prices_sek[t] + fee
    return trades


def rebalance(selection: Selection, universe: list[UniverseTicker],
              dry_run: bool = False) -> list[str]:
    """Move the book to the new selection at live prices. Returns what it did."""
    from fundmgr.data.quotes import live_prices

    meta, store = paper.open_portfolio(slug())
    rule = book_rule(store)
    if selection.problems():
        return ["Not rebalanced: " + " ".join(selection.problems())]
    if len(selection.picks) < rule.size:
        return [f"Only {len(selection.picks)} of {rule.size} names passed the rule; "
                "the book is left as it is."]
    positions = {p.ticker: p.shares for p in store.get_positions()}
    picks = [p.ticker for p in selection.picks]
    involved = sorted(set(positions) | set(picks))

    shut = closed_venues(involved, universe)
    if shut and not dry_run:
        return [f"Not rebalanced: the venue is shut for {', '.join(shut)}. Trying again next run."]
    currency = {**meta["currency_map"], **{t: paper.detect_currency(t) for t in picks}}
    native = {t: p for t, p in live_prices(involved).items() if p}
    prices = paper.sek_prices_for(store, involved, currency, native)
    unpriced = [t for t in involved if not prices.get(t)]
    if unpriced:
        return [f"Not rebalanced: no live SEK price for {', '.join(unpriced)}."]

    trades = plan_trades(positions, prices, store.get_cash(), picks, rule.size)
    log = [f"{t['side'].upper():<4} {t['shares']:g} × {t['ticker']} @ {t['price_sek']:,.2f} SEK "
           f"({t['why']})" for t in trades] or ["No trades: the list is unchanged."]
    if dry_run:
        return ["Dry run, nothing booked:"] + log

    now = datetime.now(timezone.utc)
    for t in trades:
        gross = t["shares"] * t["price_sek"]
        store.apply_fill(Transaction(
            ticker=t["ticker"], side=t["side"], shares=t["shares"],
            price_sek=round(t["price_sek"], 4), fee_sek=round(_fees.calc(gross), 2),
            source="paper", currency=currency.get(t["ticker"], "SEK"), timestamp=now,
        ))
    reasons = {p.ticker: p.reason for p in selection.picks}
    weight = round(100 / rule.size, 4)
    actions = [{"ticker": t["ticker"], "side": t["side"],
                "target_weight_pct": weight if t["ticker"] in picks else 0.0,
                "confidence": None, "thesis": reasons.get(t["ticker"], t["why"]),
                "kill_criterion": "", "cluster": "",
                "sek_estimate": round(t["shares"] * t["price_sek"]), "stop_loss_pct": None}
               for t in trades]
    run_id = f"rules-{now.strftime('%Y%m%d%H%M%S')}"
    store.save_recommendation(RecommendationLog(
        run_id=run_id, timestamp=now,
        prompt_snapshot=json.dumps({"rule": asdict(rule), "ranked_on": selection.day,
                                    "prices": {t: {"last_price": native[t]} for t in involved}}),
        llm_response=json.dumps({
            "market_summary": f"Quarterly rebalance by rule: {rule.describe()}.",
            "notes": "\n".join(selection.dropped[:20])}),
        guardrail_log="{}", actions_json=json.dumps(actions),
    ))
    store.seed_outcomes_for_run(
        run_id, json.dumps([a for a in actions if a["side"] == "buy"]), prices=native)
    store.set_meta("paper_currency_map", json.dumps(currency))
    store.set_meta("paper_target_weights", json.dumps({t: weight for t in picks}))
    _record(store, selection, rule, now.strftime("%Y-%m-%d"))
    paper._cache_price_history(store, picks)
    paper.mark_nav(store, prices)
    return log
