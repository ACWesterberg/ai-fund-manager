"""A book's own page, and the runs behind its decisions.

A book is the AI fund, a mirrored broker account, or an old one from the archive (a
paper book, a sleeve, a paused simulation). A run is one stored decision: the fund's
weekly run, the weekly plan for an account, or a review the owner asked for. Everything
here is read from what the run stored; nothing is asked of a model or a broker.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

from fundmgr.web import evidence, more, portfolio, ui_charts
from fundmgr.web import today as t

PREFIX = "/ui/book"
TABS = (("", "Holdings"), ("runs", "Runs"), ("trades", "Trades"), ("ideas", "Ideas"))
RUNS_SHOWN = 20
FILL_DAYS = 14                       # a fill later than this answers something else
SIM = "sim-"


def url(key: str, tail: str = "") -> str:
    return f"{PREFIX}/{quote(key, safe='')}{tail}"


def run_url(key: str, run_id: str) -> str:
    return url(key, f"/run/{quote(run_id, safe='')}")


def sim_key(filename: str) -> str:
    """config_buffett_gpt.yaml → sim-buffett-gpt"""
    return SIM + filename.removeprefix("config_").removesuffix(".yaml").replace("_", "-")


@dataclass
class Page:
    book: t.Book
    kind: str                        # fund | account | paper | live | simulation
    real: bool
    archived: str = ""               # the word beside an old book: archived or paused
    old_href: str = ""               # its page in the old interface
    capital: float | None = None
    benchmark: str = ""

    @property
    def whose(self) -> str:
        return {"fund": "run by the AI", "account": "your trades", "live": "your trades, planned by the AI",
                "simulation": "a simulation run by the AI"}.get(self.kind, "a paper book")


def find(view: t.Today, key: str) -> Page | None:
    from fundmgr import paper
    from fundmgr.reporting.dashboard import benchmark_label
    book = next((b for b in view.books if b.key == key), None)
    if book is not None:
        if key == t.FUND:
            return Page(book, "fund", True, benchmark=evidence.index_name(t.deps()[0]))
        meta, _store = paper.open_portfolio(book.slug)
        return Page(book, "account", True, capital=meta["capital_sek"], benchmark=benchmark_label(meta["benchmark"]))
    if key.startswith(SIM):
        return _simulation(key)
    for kind in ("paper", "live"):
        if any(m["slug"] == key for m in paper.list_portfolios(kind=kind)):
            meta, store = paper.open_portfolio(key)
            old = t._book(key, meta["name"], store, more._paper_names(store), meta["currency_map"], slug=key)
            return Page(old, kind, kind == "live", "archived", f"/{kind}/{key}", meta["capital_sek"],
                        benchmark_label(meta["benchmark"]))
    return None


def _simulation(key: str) -> Page | None:
    from fundmgr.config import CONFIG_DIR, load_config
    from fundmgr.state.store import Store
    found = next((s for s in more.SIMS if sim_key(s[0]) == key), None)
    if found is None:
        return None
    filename, href, name = found
    cfg = load_config(CONFIG_DIR / filename)
    if not cfg.db_path.exists():  # opening a Store would create it
        return None
    old = t._book(key, name, Store(cfg.db_path), t._universe_names(cfg.universe_path), {})
    return Page(old, "simulation", False, "paused" if cfg.paused else "archived", href, cfg.capital_sek,
                evidence.index_name(cfg))


# ── How it has done ───────────────────────────────────────────────────────────

@dataclass
class Record:
    change: float | None = None      # growth since the first value, money moved taken out
    start: date | None = None
    end: date | None = None
    worst: float | None = None
    chart: dict | None = None
    line: str = ""


def _index(book: t.Book, days: list[str]) -> list[tuple[str, float]]:
    """The index stored beside each value, as growth of 1.0. A 0 means it was not known."""
    known = {p.date[:10]: p.benchmark_value for p in book.navs if p.benchmark_value}
    points = [(d, known[d]) for d in days if d in known]
    return [(d, v / points[0][1]) for d, v in points] if points else []


def _pct(value: float) -> str:
    return "0 %" if abs(value) < 0.05 else f"{'+' if value > 0 else '−'}{abs(value):.1f} %"


def record(page: Page, period: str) -> Record:
    series = t.growth([page.book])
    if not series:
        return Record()
    peak, worst = series[0][1], 0.0
    for _day, value in series:
        peak = max(peak, value)
        worst = min(worst, 100 * (value / peak - 1)) if peak else worst
    out = Record(change=100 * (series[-1][1] / series[0][1] - 1), worst=worst,
                 start=date.fromisoformat(series[0][0]), end=date.fromisoformat(series[-1][0]))
    shown = t.over_period(series, period)
    over = "since the start" if period == "All" else f"over {t.PERIODS[period][1]}"
    lines = [ui_charts.Series("Book" if page.kind != "fund" else "Fund", "main", shown)]
    index = t.over_period(_index(page.book, [d for d, _ in shown]), "All")
    # An index that starts later than the book would be drawn from a zero of its own.
    if len(index) > 1 and index[0][0] == shown[0][0]:
        lines.append(ui_charts.Series(page.benchmark, "dashed", index))
        gap = shown[-1][1] - index[-1][1]
        side = "level with" if abs(gap) < 0.05 else f"{abs(gap):.1f} points {'ahead of' if gap > 0 else 'behind'}"
        out.line = f"{side[:1].upper()}{side[1:]} {page.benchmark} {over}. One book is not proof of skill"
    out.chart = ui_charts.compare_chart(lines, _pct, label=(
        f"{page.book.label} {over} in percent: " + ", ".join(s.name for s in lines)))
    return out


# ── Runs ──────────────────────────────────────────────────────────────────────

@dataclass
class Row:
    ticker: str
    name: str
    side: str
    wanted: float | None             # SEK
    allowed: float | None
    shares: float | None
    target: float | None             # % of the book after it
    confidence: float | None
    agreed: int | None
    state: str                       # Owed | Done | Cut | No fill yet | Not filled | Idea
    line: str
    thesis: str
    kill: str = ""
    href: str = ""
    wanted_width: int = 0            # percent of the largest trade in the run
    allowed_width: int = 0

    @property
    def title(self) -> str:
        if self.side == "hold":
            return self.name
        verb = "Trim" if self.side == "sell" and self.target else self.side.capitalize()
        return f"{verb} {self.name}"

    @property
    def words(self) -> str:
        if self.wanted is None:
            return f"{t.number(self.shares)} shares" if self.shares else "no size was given"
        if self.wanted == self.allowed:
            return f"{self.wanted:,.0f} SEK"
        allowed = f"allowed {self.allowed:,.0f} SEK" if self.allowed else "allowed 0"
        return f"wanted {self.wanted:,.0f} SEK · {allowed}"


@dataclass
class Run:
    id: str
    at: datetime
    kind: str
    asked: int = 1
    answered: int = 1
    errors: list[str] = field(default_factory=list)
    trades: list[Row] = field(default_factory=list)
    kept: list[Row] = field(default_factory=list)
    summary: str = ""
    notes: str = ""
    older: str = ""
    newer: str = ""

    @property
    def cut(self) -> int:
        return sum(r.state == "Cut" for r in self.trades)

    @property
    def by_rules(self) -> bool:
        """The fund's own runs give orders; a plan or a review for an account suggests."""
        return self.kind in ("Weekly run", "Extra run")

    @property
    def headline(self) -> str:
        orders = len(self.trades) - self.cut
        if not self.trades:
            return "Nothing to trade"
        noun = "order" if self.by_rules else "suggestion"
        first = f"{orders or 'No'} {noun}{'' if orders == 1 else 's'}"
        return first + (f", {self.cut} cut" if self.cut else "")


def _json(text: str | None, empty: Any) -> Any:
    try:
        found = json.loads(text or "")
    except (ValueError, TypeError):
        return empty
    return found if isinstance(found, type(empty)) else empty


def _day(at: datetime) -> date:
    return t.as_utc(at).astimezone(t.LOCAL).date()


def kind_of(run_id: str, at: datetime) -> str:
    if run_id.startswith("plan-"):
        return "Weekly plan" if _day(at).weekday() == 6 else "Plan"
    if run_id.startswith("review-"):
        return "Review"
    return "Weekly run" if _day(at).weekday() == 0 else "Extra run"


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _fill(book: t.Book, ticker: str, side: str, day: date, until: date | None, rows: list[Any]) -> Any | None:
    """The fill that answers a run: same name and side, before the next run had its say."""
    last = day + timedelta(days=FILL_DAYS)
    return next((x for x in rows if x.ticker == ticker and x.side == side
                 and day <= _day(x.timestamp) <= last and (until is None or _day(x.timestamp) < until)), None)


def read_run(view: t.Today, page: Page, run_id: str) -> Run | None:
    store, book = page.book.store, page.book
    log = store.get_recommendation_by_run_id(run_id)
    if log is None:
        return None
    runs = store.list_runs()
    ids = [r for r, _when in runs]
    at = ids.index(run_id) if run_id in ids else 0
    kind = kind_of(run_id, log.timestamp)
    sampling = _json(log.sampling_log, {})
    samples = [s for s in sampling.get("samples") or [] if isinstance(s, dict)]
    reply = _json(log.llm_response, {})
    asked = {a.get("ticker"): a for a in reply.get("actions") or [] if isinstance(a, dict)}
    final = {a["ticker"]: a for a in _json(log.actions_json, []) if isinstance(a, dict) and a.get("ticker")}
    verdicts = [v for v in _json(log.guardrail_log, []) if isinstance(v, dict) and v.get("ticker")] \
        or [{"ticker": k, "side": a.get("side"), "status": "APPROVED", "reason": "ok"} for k, a in final.items()]
    out = Run(run_id, t.as_utc(log.timestamp), kind, asked=int(sampling.get("requested") or 1),
              answered=int(sampling.get("succeeded") or sampling.get("requested") or 1),
              errors=[str(e)[:200] for e in sampling.get("errors") or []],
              summary=str(reply.get("market_summary") or ""), notes=str(reply.get("notes") or ""),
              older=ids[at + 1] if at + 1 < len(ids) else "", newer=ids[at - 1] if at > 0 else "")
    day, fills = _day(log.timestamp), store.get_transactions(limit=max(1, store.count_transactions()))
    until = _day(runs[at - 1][1]) if at > 0 else None
    until = None if until == day else until
    waiting = {(i.ticker, i.data.get("side")): i for i in view.items
               if i.book is not None and i.book.key == book.key and i.is_order}
    from fundmgr.engine import sleeve_review
    ideas = {k for k, v in sleeve_review.ideas_for(store).items() if v.get("run_id") == run_id}
    for v in verdicts:
        ticker, side = v["ticker"], v.get("side") or "hold"
        want, got = asked.get(ticker) or final.get(ticker) or {}, final.get(ticker)
        cut = v.get("status") == "REJECTED" or got is None and side != "hold"
        plain = v.get("status") == "APPROVED"
        allowed = 0.0 if cut else _float((got or {}).get("sek_estimate"))
        # An untouched trade was sized by the rules, not by the model's own rough estimate.
        wanted = allowed if plain and not cut else _float(want.get("sek_estimate"))
        row = Row(ticker, book.name(ticker), side, wanted or None, allowed, _float((got or {}).get("shares")),
                  _float((got or want).get("target_weight_pct")), _float((got or want).get("confidence")),
                  sum(any(a.get("ticker") == ticker and a.get("side") == side for a in s.get("actions") or [])
                      for s in samples) if samples else None, "", "", str((got or want).get("thesis") or ""),
                  str((got or want).get("kill_criterion") or ""))
        if ticker in book.shares and page.real and not page.archived:
            row.href = f"/ui/holding/{quote(book.key, safe='')}/{quote(ticker, safe='')}"
        if side == "hold":
            out.kept.append(row)
            continue
        reason = "" if v.get("reason") in (None, "", "ok") else str(v["reason"])
        fill = None if cut else _fill(book, ticker, side, day, until, fills)
        item = waiting.get((ticker, side)) if at == 0 else None
        if cut:
            row.state, row.line = "Cut", reason or "Refused by the rules"
        elif fill is not None:
            row.state = "Done"
            row.line = f"Filled {t.number(fill.shares)} at {t.price_text(fill.price_sek)} on {_day(fill.timestamp):%a} " \
                       f"{ui_charts.day_label(_day(fill.timestamp))}"
        elif ticker in ideas:
            row.state, row.line = "Idea", "Not bought"
        elif item is not None:
            row.state, row.line = "Placed" if item.placed_at else "Owed", item.title.removeprefix(f"{item.name} · ")
            row.href = f"/ui/?item={quote(item.id, safe='')}"
        else:
            row.state = "Not filled" if at > 0 else "No fill yet"
            row.line = "A later run replaced it" if at > 0 else "Not waiting in Today either"
        if reason and not cut:
            row.line += f" · {reason}"
        out.trades.append(row)
    top = max((x for r in out.trades for x in (r.wanted, r.allowed) if x), default=0)
    for row in out.trades:
        if top and row.wanted:
            row.wanted_width = max(2, round(100 * row.wanted / top))
            row.allowed_width = round(100 * min(row.allowed or 0, row.wanted) / top)
    out.trades.sort(key=lambda r: (r.state == "Cut", r.side != "sell", -(r.confidence or 0)))
    out.kept.sort(key=lambda r: -(r.target or 0))
    return out


def run_rows(page: Page, limit: int = RUNS_SHOWN) -> list[dict]:
    """The list on the Runs tab, from the rules' own log and nothing heavier."""
    out = []
    store = page.book.store
    for run_id, when in store.list_runs(limit):
        log = store.get_recommendation_by_run_id(run_id)
        actions = {a.get("ticker"): a for a in _json(log.actions_json, []) if isinstance(a, dict)}
        verdicts = [v for v in _json(log.guardrail_log, []) if isinstance(v, dict)] or list(actions.values())
        trades = [v for v in verdicts if v.get("side") in ("buy", "sell")]
        cut = sum(v.get("status") == "REJECTED" or v.get("ticker") not in actions for v in trades)
        words = ", ".join(f"{v['side']} {page.book.name(v['ticker'])}" for v in trades[:3]
                          if v.get("ticker") in actions)
        out.append({"id": run_id, "at": t.as_utc(when), "kind": kind_of(run_id, when),
                    "line": "nothing to trade" if not trades else
                    (words or "no orders") + (f" and {len(trades) - 3} more" if len(trades) > 3 else "")
                    + (f" · {cut} cut" if cut else "")})
    return out


def trades(page: Page) -> list[more.Trade]:
    book = page.book
    return sorted((more.Trade(t.as_utc(x.timestamp), book.label, book.key, not page.real, x.side, x.ticker,
                              book.name(x.ticker), x.shares, x.price_sek, x.currency or "SEK")
                   for x in more._rows(book.store)), key=lambda x: x.at, reverse=True)


def missing_run(view: t.Today) -> t.Item | None:
    return next((f for f in view.failures if f.id == "fail-run"), None)


# ── Ideas for new money ───────────────────────────────────────────────────────

def ideas(page: Page) -> list[dict]:
    from fundmgr.engine import sleeve_review
    rows = []
    for ticker, idea in sleeve_review.ideas_for(page.book.store).items():
        day = date.fromisoformat(idea["at"][:10])
        plan = idea.get("plan") or {}
        rows.append({"ticker": ticker, "name": t.nice_name(idea.get("name") or ticker), "day": day,
                     "run_id": idea.get("run_id") or "", "thesis": idea.get("thesis") or "",
                     "shares": _float(idea.get("shares")), "weight": _float(idea.get("target_weight_pct")),
                     "confidence": _float(idea.get("confidence")), "kill": plan.get("kill_criterion") or "",
                     "target": _float(plan.get("target_price")), "until": day + timedelta(days=sleeve_review.IDEAS_TTL_DAYS)})
    return sorted(rows, key=lambda r: (r["day"], r["confidence"] or 0), reverse=True)


def holdings(view: t.Today, page: Page) -> list[portfolio.Holding]:
    return portfolio.holdings(view, [page.book])
