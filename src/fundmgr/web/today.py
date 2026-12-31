"""What Today shows: everything waiting on the owner, what is not working, and
real money in total.

A read model. Opening the page never calls Montrose, a model or a price feed:
every number comes from the databases and the snapshot the scheduled jobs left
behind, and a source that cannot be read becomes a "not working" item instead of
an error page. `web/today_actions.py` holds what the buttons do.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fundmgr import plan_source
from fundmgr.state.models import NavPoint
from fundmgr.web import ui_charts

LOCAL = ZoneInfo("Europe/Stockholm")
STATE_PREFIX = "ui_today:"
TICKET_PREFIX = "ui_ticket:"
TICKET_URL = "https://app.montrose.io/trade?"
FUND = "fund"
EARLIER_DAYS = 7
REPORT_DAYS_AHEAD = 7
STATE_KEEP_DAYS = 60
PLAN_MAX_AGE_DAYS = 7

PERIODS: dict[str, tuple[int | None, str]] = {
    "1M": (30, "1 month"), "3M": (91, "3 months"), "1Y": (365, "1 year"), "All": (None, "all time"),
}

# Most urgent first; the heading each group carries on the page.
GROUPS: dict[str, str] = {
    "failure": "Not working · can’t be dismissed",
    "owed": "Owed",
    "kill": "Past a kill line",
    "target": "Target reached",
    "broker": "To check in the ledger",
    "ready": "Ready",
    "coming": "Coming",
}

# When each scheduled job last ought to have run (deploy/cron.example, local time).
_GRACE = timedelta(minutes=60)
_SLACK = timedelta(minutes=35)


def _every_half_hour(first: int, last: int) -> list[time]:
    return [time(h, m) for h in range(first, last + 1) for m in (0, 30)]


ACCOUNT_SYNC_SLOTS = _every_half_hour(9, 22)
FUND_IMPORT_SLOTS = _every_half_hour(9, 21)
FUND_CLOSE_SLOTS = [time(17, 45)]
ACCOUNT_VALUED_SLOTS = [time(22, 15)]
WEEKLY_RUN = time(9, 30)


# ── Books ─────────────────────────────────────────────────────────────────────

@dataclass
class Book:
    """One real-money book: the fund or a mirrored broker account."""
    key: str
    label: str
    store: Any
    navs: list[NavPoint]
    flows: list[dict]
    shares: dict[str, float]
    avg_cost: dict[str, float]
    names: dict[str, str]
    currencies: dict[str, str]
    slug: str | None = None
    prices: dict[str, float] = field(default_factory=dict)
    prices_sek: dict[str, float] = field(default_factory=dict)

    @property
    def nav(self) -> float | None:
        return self.navs[-1].portfolio_nav_sek if self.navs else None

    def name(self, ticker: str) -> str:
        return nice_name(self.names.get(ticker) or ticker)

    def currency(self, ticker: str) -> str:
        from fundmgr import paper
        return self.currencies.get(ticker) or paper.detect_currency(ticker)

    def weight(self, ticker: str, shares: float | None = None) -> float | None:
        price, nav = self.prices_sek.get(ticker), self.nav
        held = self.shares.get(ticker, 0.0) if shares is None else shares
        return 100 * held * price / nav if price and nav else None


@dataclass
class Item:
    id: str
    group: str
    title: str
    sub: str
    book: Book | None = None
    ticker: str = ""
    name: str = ""
    since: datetime | None = None
    age: str = ""
    action: str = "Open"          # the card button's word
    action_kind: str = "open"     # open | link | post
    action_value: str = ""        # the link, or the action posted
    action_label: str = ""
    sek: float | None = None
    is_order: bool = False
    placed_at: datetime | None = None
    source: str = ""              # review | plan | account | line | broker | horizon | plans | report | lab
    data: dict = field(default_factory=dict)

    @property
    def waiting(self) -> bool:
        """Asks something of the owner now; an order already placed does not."""
        return self.group not in ("failure", "coming") and self.placed_at is None


@dataclass
class Closed:
    id: str
    title: str
    sub: str
    at: datetime
    ticker: str = ""
    name: str = ""
    can_undo: bool = False


@dataclass
class Today:
    now: datetime
    account: str
    period: str
    books: list[Book]
    chosen: list[Book]
    every: list[Item]             # before the account filter
    items: list[Item]
    earlier: list[Closed]
    nearest: list[dict]
    last_sync: datetime | None
    next_run: datetime | None

    def find(self, item_id: str) -> Item | None:
        return next((i for i in self.every if i.id == item_id), None)

    @property
    def failures(self) -> list[Item]:
        return [i for i in self.items if i.group == "failure"]

    @property
    def waiting(self) -> list[Item]:
        return [i for i in self.items if i.waiting]

    @property
    def placed(self) -> list[Item]:
        return [i for i in self.items if i.placed_at is not None]

    @property
    def nav_count(self) -> int:
        """Everything open, whichever account the page is filtered to."""
        return sum(i.waiting or i.group == "failure" for i in self.every)


# ── Words ─────────────────────────────────────────────────────────────────────

_LEGAL_FORM = re.compile(r"[\s,]+(AB \(publ\)|\(publ\)|AB|ASA|A/S|Inc\.?|Corp\.?|Corporation|Ltd\.?|plc)$",
                         re.I)


_SHARE_CLASS = re.compile(r"\s*-\s*Class ([A-C])$", re.I)


def nice_name(name: str) -> str:
    """Broker spellings read as names: 'SYSTEMAIR' → 'Systemair', 'NVIDIA CORP' →
    'Nvidia'. Four letters or fewer stay as they are, since those are usually initials."""
    name = _SHARE_CLASS.sub("", name)
    cleaned = _LEGAL_FORM.sub("", name.strip()) or name.strip()
    if cleaned.isupper() and len(cleaned) > 4 and "." not in cleaned:
        cleaned = " ".join(w if len(w) <= 3 else w.capitalize() for w in cleaned.split())
    return cleaned


def as_utc(value: str | datetime | None) -> datetime | None:
    """Stored timestamps are UTC, with or without saying so."""
    if not value:
        return None
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def age_text(since: datetime | None, now: datetime) -> str:
    if since is None:
        return ""
    minutes = max(0, int((now - since).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // (24 * 60)}d"


def when_text(moment: datetime | None, now: datetime) -> str:
    """'09:14' today, 'Tue 22 Dec 22:30' otherwise."""
    if moment is None:
        return "never"
    local, today = moment.astimezone(LOCAL), now.astimezone(LOCAL).date()
    if local.date() == today:
        return f"{local:%H:%M}"
    return f"{local:%a} {local.day} {local:%b} {local:%H:%M}"


def day_text(day: date, today: date) -> str:
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return f"{day:%A}" if 0 < (day - today).days < 7 else ui_charts.day_label(day)


def number(value: float) -> str:
    """12 → '12'; 12.5 → '12.5'. Share counts are nearly always whole."""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}".rstrip("0")


def pct(value: float, decimals: int = 1) -> str:
    return f"{value:,.{decimals}f} %"


def price_text(value: float) -> str:
    return f"{value:,.2f}"


def order_words(side: str, shares: float | None, held: float | None) -> str:
    """'sell 15 of 30', 'sell all 30', 'buy 4'."""
    if not shares:
        return side
    if side == "sell" and held and shares >= held:
        return f"sell all {number(shares)}"
    if side == "sell" and held:
        return f"sell {number(shares)} of {number(held)}"
    return f"{side} {number(shares)}"


# ── State the page keeps for itself ───────────────────────────────────────────

def load_states(store: Any) -> dict[str, dict]:
    states = {}
    for key, raw in store.list_meta(STATE_PREFIX).items():
        try:
            states[key] = json.loads(raw)
        except ValueError:
            continue
    return states


def save_state(store: Any, item_id: str, state: dict, now: datetime) -> None:
    """Write one item's state, and drop those nobody can come back to."""
    cutoff = now - timedelta(days=STATE_KEEP_DAYS)
    for key, old in load_states(store).items():
        at = as_utc(old.get("at"))
        if at and at < cutoff:
            store.delete_meta(STATE_PREFIX + key)
    store.set_meta(STATE_PREFIX + item_id, json.dumps(
        {**state, "at": now.astimezone(timezone.utc).isoformat(timespec="seconds")},
        ensure_ascii=False))


def clear_state(store: Any, item_id: str) -> None:
    store.delete_meta(STATE_PREFIX + item_id)


# ── Loading the books ─────────────────────────────────────────────────────────

_cfg: Any = None
_store: Any = None
_names_cache: tuple[tuple[str, float], dict[str, str]] | None = None


def deps() -> tuple[Any, Any]:
    """The fund's config and store, opened on first use (tests replace this)."""
    global _cfg, _store
    if _cfg is None:
        from fundmgr.config import load_config
        from fundmgr.state.store import Store
        _cfg = load_config()
        _store = Store(_cfg.db_path)
    return _cfg, _store


def _universe_names(path: Path | str) -> dict[str, str]:
    global _names_cache
    from fundmgr.config import load_universe
    try:
        key = (str(path), Path(path).stat().st_mtime)
        if _names_cache is None or _names_cache[0] != key:
            _names_cache = (key, {t.yahoo_ticker: t.name for t in load_universe(path) if t.name})
        return _names_cache[1]
    except Exception:
        return {}


def _book(key: str, label: str, store: Any, names: dict[str, str], currencies: dict[str, str],
          slug: str | None = None) -> Book:
    from fundmgr import paper
    positions = store.get_positions()
    book = Book(key=key, label=label, store=store, slug=slug, names=names, currencies=currencies,
                navs=store.get_nav_history(), flows=store.get_cash_flows(),
                shares={p.ticker: p.shares for p in positions},
                avg_cost={p.ticker: p.avg_cost_sek for p in positions})
    recent = (date.today() - timedelta(days=30)).isoformat()
    for ticker in book.shares:
        rows = store.get_prices(ticker, recent) or store.get_prices(ticker)
        if rows and rows[-1].get("close"):
            book.prices[ticker] = float(rows[-1]["close"])
    book.prices_sek = paper.sek_prices_for(
        store, list(book.shares), {t: book.currency(t) for t in book.shares}, book.prices,
        cached_only=True)
    return book


def load_books(cfg: Any, store: Any, problems: list[Item]) -> list[Book]:
    from fundmgr import accounts, paper
    books = [_book(FUND, "AI fund", store, _universe_names(cfg.universe_path), {})]
    # Read file by file: `accounts.list_accounts` leaves out a book it cannot open,
    # which here would be a smaller total and no word about why.
    for db in sorted(paper.PAPER_DIR.glob("*.db")):
        meta = {"slug": db.stem, "name": db.stem}
        try:
            meta, account = paper.open_portfolio(db.stem)
            if meta.get("kind") != accounts.KIND:
                continue
            currencies = json.loads(account.get_meta("paper_currency_map") or "{}")
            books.append(_book(meta["slug"], meta["name"], account, accounts.names(account),
                               currencies, slug=meta["slug"]))
        except Exception as exc:
            problems.append(_unreadable(meta["slug"], meta["name"], exc))
    return books


# ── Not working ───────────────────────────────────────────────────────────────

def _failure(key: str, title: str, sub: str, **data: Any) -> Item:
    return Item(id=f"fail-{key}", group="failure", title=title,
                sub=f"{sub} · clears itself when fixed", source="failure", data=data)


def _unreadable(key: str, label: str, exc: Exception) -> Item:
    return _failure(f"read-{key}", f"I can’t read {label}",
                    str(exc)[:120] or type(exc).__name__)


def last_slot(now: datetime, times: Iterable[time], trades: Callable[[date], bool] | None = None,
              grace: timedelta = _GRACE) -> datetime | None:
    """The latest weekday slot that should be finished by now."""
    local = now.astimezone(LOCAL) - grace
    ordered = sorted(times, reverse=True)
    for back in range(15):
        day = local.date() - timedelta(days=back)
        if day.weekday() >= 5 or (trades and not trades(day)):
            continue
        for slot in ordered:
            moment = datetime.combine(day, slot, LOCAL)
            if moment <= local:
                return moment
    return None


def _trades_on(*mics: str) -> Callable[[date], bool]:
    """Whether any of the markets has a session that day; an unknown calendar counts as one."""
    from fundmgr.data.market_hours import is_trading_day

    def check(day: date) -> bool:
        noon = datetime.combine(day, time(12), timezone.utc)
        return any(is_trading_day(mic, noon) is not False for mic in mics)
    return check


def _and(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"


def _snapshot() -> dict | None:
    from fundmgr.broker import montrose
    from fundmgr.broker import reconcile as rec
    try:
        return rec.load_snapshot()
    except montrose.MontroseError:
        return None


def health(cfg: Any, books: list[Book], now: datetime) -> tuple[list[Item], datetime | None]:
    """What the scheduled jobs should have done and did not, and the last good sync.

    A source that was never set up is not a failure: a fresh install has no
    snapshot, no linked account and no run, and nothing about it is broken.
    """
    from fundmgr import accounts
    failures: list[Item] = []
    synced: list[datetime] = []
    stale: list[tuple[str, datetime]] = []
    login: list[str] = []

    for book in books:
        if book.key == FUND:
            snap = _snapshot() if cfg.montrose.account_name else None
            last, slots = as_utc((snap or {}).get("fetched_at")), FUND_IMPORT_SLOTS
        else:
            last, slots = as_utc(book.store.get_meta(accounts.LAST_SYNC_KEY)), ACCOUNT_SYNC_SLOTS
            error = json.loads(book.store.get_meta(accounts.SYNC_ERROR_KEY) or "null")
            if error and error.get("login"):
                login.append(book.label)
                continue
            if error:
                failures.append(_failure(
                    f"sync-{book.key}", f"{book.label} sync failed "
                    f"{when_text(as_utc(error.get('at')), now)}",
                    error.get("reason") or "No reason was given", books=[book.key],
                    warn=f"{book.label} from {when_text(last, now)} · sync failed"))
                continue
        if last is None:
            continue
        synced.append(last)
        slot = last_slot(now, slots)
        if slot and last < slot - _SLACK:
            stale.append((book.label, last))

    if login:
        failures.insert(0, _failure(
            "login", "Montrose needs a new login",
            f"{_and(login)} can’t be read. Send /montrose_login in Telegram",
            books=[b.key for b in books if b.label in login],
            warn=f"{_and(login)} not synced · Montrose login needed"))
    if stale:
        oldest = min(last for _label, last in stale)
        failures.append(_failure(
            "sync", f"Montrose not read since {when_text(oldest, now)}",
            f"{_and([label for label, _ in stale])}: the scheduled sync has not run",
            books=[b.key for b in books if b.label in {label for label, _ in stale}],
            warn=f"Holdings from {when_text(oldest, now)} · sync has not run"))

    failures += _valuation_failures(books, now)
    failures += _run_failure(cfg, books, now)
    return failures, min(synced) if synced else None


def _valued_before(book: Book, now: datetime) -> date | None:
    """The day a book was last valued, when a market close has passed since."""
    if not book.navs:
        return None
    slots, trades = ((FUND_CLOSE_SLOTS, _trades_on("XSTO")) if book.key == FUND
                     else (ACCOUNT_VALUED_SLOTS, _trades_on("XSTO", "XNYS")))
    slot = last_slot(now, slots, trades)
    valued = date.fromisoformat(book.navs[-1].date[:10])
    return valued if slot and valued < slot.date() else None


def fund_valued(books: list[Book], now: datetime) -> str:
    """'AI fund valued Mon 28 Dec'. Only its runs and fills store a value, so an older
    one is normal: said, but not a failure. A run that is missing is `_run_failure`."""
    for book in books:
        if book.key == FUND and (day := _valued_before(book, now)):
            return f"{book.label} valued {day:%a} {ui_charts.day_label(day)}"
    return ""


def _valuation_failures(books: list[Book], now: datetime) -> list[Item]:
    late = [(b, day) for b in books if b.key != FUND and (day := _valued_before(b, now))]
    if not late:
        return []
    oldest = min(valued for _book_, valued in late)
    return [_failure("nav", f"Values are from {oldest:%a} {ui_charts.day_label(oldest)}",
                     f"{_and([b.label for b, _ in late])} not valued since",
                     books=[b.key for b, _ in late],
                     warn=f"Values from {oldest:%a} {ui_charts.day_label(oldest)}")]


def _run_calendar(cfg: Any) -> str | None:
    from fundmgr.data.market_hours import dominant_calendar
    return dominant_calendar(cfg.universe_path)


def _run_failure(cfg: Any, books: list[Book], now: datetime) -> list[Item]:
    fund = next(b for b in books if b.key == FUND)
    last = as_utc(fund.store.last_run_at())
    if last is None or getattr(cfg, "paused", False):
        return []
    mic = _run_calendar(cfg)
    trades = _trades_on(mic) if mic else None

    def monday(day: date) -> bool:
        return day.weekday() == 0 and (trades is None or trades(day))

    slot = last_slot(now, [WEEKLY_RUN], monday, grace=timedelta(hours=2))
    if slot is None or last >= slot - timedelta(hours=24):
        return []
    return [_failure("run", f"The weekly run of {slot:%a} {ui_charts.day_label(slot.date())} is missing",
                     f"Last run {when_text(last, now)}", books=[], warn="")]


def next_weekly_run(cfg: Any, now: datetime) -> datetime | None:
    """The next Monday the fund's main market trades; the run skips a holiday."""
    local = now.astimezone(LOCAL)
    mic = _run_calendar(cfg)
    trades = _trades_on(mic) if mic else None
    for ahead in range(29):
        moment = datetime.combine(local.date() + timedelta(days=ahead), WEEKLY_RUN, LOCAL)
        if moment > local and moment.weekday() == 0 and (trades is None or trades(moment.date())):
            return moment
    return None


# ── Owed by the fund ──────────────────────────────────────────────────────────

def _safe_ticket(url: str | None) -> str | None:
    return url if url and url.startswith(TICKET_URL) else None


def _order_action(item: Item) -> None:
    """The card's button: the ticket when there is one, else the item itself."""
    url = _safe_ticket(item.data.get("ticket_url"))
    if item.placed_at is None and url:
        item.action, item.action_kind, item.action_value = "Ticket", "link", url
        item.action_label = f"Open the ticket in Montrose: {item.title}"
    else:
        item.action_label = f"Open {item.title}"


def _why_short(source: str) -> str:
    return {"target_review": "reached its target", "stop_review": "fell past its stop",
            "report_review": "after its report"}.get(source, "review")


def _fund_reviews(book: Book, states: dict[str, dict], now: datetime) -> list[Item]:
    from fundmgr.engine.review_common import needs_trade
    from fundmgr.web.views import _shares_to_trade

    by_ticker: dict[str, list[dict]] = {}
    for r in book.store.get_open_reviews(tickers=list(book.shares)):
        if needs_trade(r["verdict"]):
            by_ticker.setdefault(r["ticker"], []).append(r)
    items = []
    for ticker, reviews in by_ticker.items():
        reviews.sort(key=lambda r: r["created_at"], reverse=True)
        r = reviews[0]
        held = book.shares[ticker]
        side = "buy" if r["verdict"] == "add" else "sell"
        size = _shares_to_trade(r["verdict"], held, r.get("trim_pct"))
        shares = min(int(round(size or 0)), int(held)) or None
        price = book.prices_sek.get(ticker)
        state = states.get(f"rev-{r['review_id']}") or {}
        words = order_words(side, shares, held) if side == "sell" else "add more"
        item = Item(
            id=f"rev-{r['review_id']}", group="owed", source="review", book=book, ticker=ticker,
            name=book.name(ticker), title=f"{book.name(ticker)} · {words}",
            sub=f"{book.label} · real · {_why_short(r['source'])}",
            since=as_utc(r["created_at"]), is_order=True,
            sek=shares * price if shares and price else None,
            placed_at=as_utc(state.get("at")) if state.get("state") == "placed" else None,
            data={"review": r, "review_ids": [x["review_id"] for x in reviews], "side": side,
                  "shares": shares, "after": held - shares if shares else None,
                  "ticket_url": (book.store.get_meta(f"review_ticket:{r['review_id']}:{shares}")
                                 if shares else None)})
        _order_action(item)
        items.append(item)
    return items


def _fund_plan(book: Book, states: dict[str, dict], now: datetime,
               reviewed: set[tuple[str, str]]) -> list[Item]:
    """Trades the last weekly run asked for that no booked fill answers yet."""
    from fundmgr.broker import montrose, tickets
    from fundmgr.broker import reconcile as rec
    try:
        plan = tickets.load_plan()
    except montrose.MontroseError:
        return []
    created = as_utc(plan.get("created_at"))
    if created is None or now - created > timedelta(days=PLAN_MAX_AGE_DAYS):
        return []
    lines = [ln for ln in tickets.plan_lines(plan) if ln.shares]
    if lines:
        trades = rec.ledger_inputs(book.store, created.date())["ledger_trades"]
        tickets.mark_done(lines, trades, plan["created_at"])
    items = []
    for ln in lines:
        item_id = f"plan-{plan['run_id']}-{ln.ticker}-{ln.side}"
        state = states.get(item_id) or {}
        if state.get("state") == "declined" or (ln.ticker, ln.side) in reviewed:
            continue
        held = book.shares.get(ln.ticker)
        price = book.prices_sek.get(ln.ticker) or _native_to_sek(book, ln.ticker, ln.ref_price,
                                                                 ln.currency)
        item = Item(
            id=item_id, group="owed", source="plan", book=book, ticker=ln.ticker,
            name=book.name(ln.ticker),
            title=f"{book.name(ln.ticker)} · {order_words(ln.side, ln.shares, held)}",
            sub=f"{book.label} · real · from the weekly run", since=created, is_order=True,
            sek=ln.shares * price if price else None,
            placed_at=as_utc(state.get("at")) if state.get("state") == "placed" else None,
            data={"side": ln.side, "shares": ln.shares, "run_id": plan["run_id"], "line": ln,
                  "after": (held or 0) + (ln.shares if ln.side == "buy" else -ln.shares),
                  "ticket_url": ln.url or book.store.get_meta(TICKET_PREFIX + item_id),
                  "ticket_problem": ln.problem})
        _order_action(item)
        items.append(item)
    return items


def _native_to_sek(book: Book, ticker: str, price: float | None, currency: str) -> float | None:
    from fundmgr import paper
    if not price:
        return None
    return paper.to_sek_price(price, currency or book.currency(ticker), book.store, cached_only=True)


# ── Owed by an account ────────────────────────────────────────────────────────

def _notes(book: Book) -> dict[str, dict]:
    from fundmgr.engine.account_tickets import NOTES_KEY
    return json.loads(book.store.get_meta(NOTES_KEY) or "{}")


def _account_trades(book: Book, states: dict[str, dict], now: datetime) -> list[Item]:
    items = []
    for ticker, note in _notes(book).items():
        trade = (note or {}).get("stance_trade") or {}
        if not trade.get("shares") or trade.get("status") == "dismissed":
            continue
        linked = bool(trade.get("id"))
        item_id = (f"acct-{trade['id']}" if linked
                   else f"acct-{book.key}-{ticker}-{trade['side']}-{trade['shares']}")
        state = states.get(item_id) or {}
        if state.get("state") == "declined":
            continue
        held = book.shares.get(ticker)
        about = {"held": "ticket held back", "waiting": "ticket after the open"}.get(
            trade.get("status") or "", f"{note.get('stance') or 'plan'}, from the plan")
        item = Item(
            id=item_id, group="owed", source="account", book=book, ticker=ticker,
            name=book.name(ticker),
            title=f"{book.name(ticker)} · {order_words(trade['side'], trade['shares'], held)}",
            sub=f"{book.label} · real · {about}", is_order=True, sek=trade.get("sek"),
            since=as_utc(trade.get("planned_at") or note.get("stance_at")),
            placed_at=as_utc(state.get("at")) if state.get("state") == "placed" else None,
            data={"side": trade["side"], "shares": trade["shares"], "trade": trade, "note": note,
                  "linked": linked, "ticket_url": trade.get("ticket_url"),
                  "after": (held or 0) + (trade["shares"] if trade["side"] == "buy"
                                          else -trade["shares"])})
        _order_action(item)
        items.append(item)
    return items


# ── Plan lines ────────────────────────────────────────────────────────────────

def _drop_level(rule_row: dict) -> float | None:
    """The max-drop line as a price in the quote's own currency, at today's rate."""
    max_dd, now_pct = rule_row["rules"].get("max_drawdown_pct"), rule_row.get("drawdown_pct")
    price = rule_row.get("price_native")
    if not max_dd or now_pct is None or not price or now_pct <= -100:
        return None
    return price * (1 - abs(max_dd) / 100) / (1 + now_pct / 100)


def _crossed_at(book: Book, ticker: str, level: float, above: bool) -> datetime | None:
    """The close at which the price first got to where it still is."""
    crossed = None
    for row in reversed(book.store.get_prices(ticker)):
        close = row.get("close")
        if close is None or (close < level if above else close > level):
            break
        crossed = row["date"]
    if crossed is None:
        return None
    day = date.fromisoformat(crossed[:10])
    return datetime.combine(day, time(17, 30), LOCAL).astimezone(timezone.utc)


def _line_id(book: Book, ticker: str, kind: str, rules: dict) -> str:
    anchors = [ticker, kind] + [str(rules.get(k)) for k in (
        "max_drawdown_pct", "price_above", "price_below", "anchor_date", "anchor_price_sek")]
    anchors.append(json.dumps(rules.get("fundamentals") or [], sort_keys=True))
    return f"kill-{book.key}-{hashlib.sha256('|'.join(anchors).encode()).hexdigest()[:10]}"


def _account_lines(book: Book, states: dict[str, dict], now: datetime,
                   selling: set[str]) -> tuple[list[Item], list[dict]]:
    """Names past a line of their plan, and how far the others are from theirs."""
    from fundmgr import watchplan
    items, near = [], []
    for row in watchplan.evaluate_kill_rules(book.store, cached_only=True):
        if not row["held"]:
            continue
        ticker, rules, price = row["ticker"], row["rules"], row["price_native"]
        target, drop = rules.get("price_above"), _drop_level(row)
        if not row["hit"]:
            if price and target and target > price:
                near.append(_near(book, ticker, price, 100 * (target / price - 1),
                                  f"under its target {price_text(target)}"))
            floors = [f for f in (rules.get("price_below"), drop) if f and f < price] if price else []
            if floors:
                near.append(_near(book, ticker, price, 100 * (1 - max(floors) / price),
                                  f"over its floor {price_text(max(floors))}"))
            continue
        # A sale already owed on the name is the answer to the line, not a second question.
        if ticker in selling:
            continue
        is_target = (row["target_hit"] and not row["drawdown_hit"] and not row["fundamentals_hit"]
                     and len(row["price_reasons"]) == 1)
        kind = "target" if is_target else "kill"
        item_id = _line_id(book, ticker, kind, rules)
        if (states.get(item_id) or {}).get("state") == "declined":
            continue
        level = target if is_target else (drop if row["drawdown_hit"] else rules.get("price_below"))
        if is_target:
            title, about = f"{book.name(ticker)} · target reached", f"reached {price_text(target)}"
        elif row["drawdown_hit"]:
            title, about = (f"{book.name(ticker)} · past its max drop",
                            f"down {pct(abs(row['drawdown_pct']))}")
        else:
            title, about = f"{book.name(ticker)} · past a kill line", "read the plan"
        items.append(Item(
            id=item_id, group=kind, source="line", book=book, ticker=ticker, name=book.name(ticker),
            title=title, sub=f"{book.label} · real · {about}", action_label=f"Open {title}",
            since=_crossed_at(book, ticker, level, is_target) if level else None,
            data={"row": row, "note": _notes(book).get(ticker) or {}, "drop": drop}))
    return items, near


def _near(book: Book, ticker: str, price: float, distance: float, words: str) -> dict:
    return {"ticker": ticker, "name": book.name(ticker), "distance": distance,
            "sub": f"{book.label} · {pct(distance)} {words}", "price": price_text(price)}


def _fund_levels(book: Book, ticker: str, stops: dict[str, dict]) -> dict[str, float]:
    """Stop and target as prices in the quote's own currency."""
    levels = stops.get(ticker) or {}
    cost, native, sek = (book.avg_cost.get(ticker), book.prices.get(ticker),
                         book.prices_sek.get(ticker))
    if not (cost and native and sek):
        return {}
    own = cost * native / sek
    out = {}
    if levels.get("stop_pct"):
        out["stop"] = own * (1 - abs(levels["stop_pct"]) / 100)
    if levels.get("take_profit_pct"):
        out["target"] = own * (1 + levels["take_profit_pct"] / 100)
    return out


def _fund_near(book: Book) -> list[dict]:
    stops = book.store.get_effective_stops()
    out = []
    for ticker in book.shares:
        price, levels = book.prices.get(ticker), _fund_levels(book, ticker, stops)
        if not price:
            continue
        if levels.get("target", 0) > price:
            out.append(_near(book, ticker, price, 100 * (levels["target"] / price - 1),
                             f"under its target {price_text(levels['target'])}"))
        if 0 < levels.get("stop", 0) < price:
            out.append(_near(book, ticker, price, 100 * (1 - levels["stop"] / price),
                             f"over its stop {price_text(levels['stop'])}"))
    return out


# ── Broker rows, ready, coming ────────────────────────────────────────────────

def import_since(cfg: Any) -> date:
    """How far back a Montrose read goes: the import start, but not past the lookback."""
    from fundmgr.broker import reconcile as rec
    start = rec.default_since(cfg.montrose.lookback_days)
    if not cfg.montrose.import_from:
        return start
    return max(date.fromisoformat(cfg.montrose.import_from) - timedelta(days=rec.DATE_SLACK_DAYS),
               start)


def _broker_rows(cfg: Any, book: Book) -> list[Item]:
    """Rows the last Montrose read has and the ledger lacks. Read from disk; the
    Book button reads Montrose again before it writes anything."""
    if not cfg.montrose.account_name or _snapshot() is None:
        return []
    from fundmgr import cli
    _report, proposals = cli._montrose_report(cfg, book.store, import_since(cfg), offline=True)
    items = []
    for p in proposals:
        ticker = p.ticker or p.montrose or ""
        name = book.name(ticker) if ticker else p.category
        day = date.fromisoformat(p.trade_date)
        is_fill = p.kind == "fill"
        title = f"{name} · book the fill" if is_fill else f"{p.category} · {p.amount_sek:+,.0f} SEK"
        about = (f"{number(p.shares or 0)} filled {day:%a}" if is_fill
                 else f"{day:%a} {ui_charts.day_label(day)}")
        item = Item(id=f"broker-{p.broker_id}", group="owed" if is_fill and p.bookable else "broker",
                    source="broker", book=book, ticker=ticker, name=name, title=title,
                    sub=f"{book.label} · real · {about}", sek=abs(p.amount_sek),
                    since=datetime.combine(day, time(12), LOCAL).astimezone(timezone.utc),
                    is_order=is_fill, data={"proposal": p}, action_label=f"Open {title}")
        if p.bookable:
            item.action, item.action_kind, item.action_value = "Book", "post", "book"
            item.action_label = f"Book {title}"
        items.append(item)
    return items


def _ready(book: Book, states: dict[str, dict], today: date) -> list[Item]:
    from fundmgr import watchplan
    items = []
    for row in watchplan.horizon_rows(book.store, today):
        item_id = f"horizon-{book.key}-{row['ticker']}-{row['review_date']}"
        if not (row["due"] and row["held"]) or (states.get(item_id) or {}).get("state"):
            continue
        name = book.name(row["ticker"])
        due = date.fromisoformat(row["review_date"][:10])
        items.append(Item(
            id=item_id, group="ready", source="horizon", book=book, ticker=row["ticker"], name=name,
            title=f"{name} · time to look again",
            sub=f"{book.label} · real · {row['label'] or 'its horizon'} is up",
            since=datetime.combine(due, time(9), LOCAL).astimezone(timezone.utc),
            action_label=f"Open {name}", data={"row": row, "note": _notes(book).get(row["ticker"]) or {}}))
    missing = [t for t in book.shares if not plan_source.has_plan(book.store, t)]
    if missing:
        n = len(missing)
        title = f"{n} holding{'s' if n != 1 else ''} without a plan"
        items.append(Item(id=f"plans-{book.key}", group="ready", source="plans", book=book,
                          ticker=missing[0], name=book.name(missing[0]), title=title,
                          sub=f"{book.label} · real · nothing watches them",
                          action_label=f"Open {title}",
                          data={"names": [book.name(t) for t in missing]}))
    return items


def _coming(book: Book, states: dict[str, dict], today: date) -> list[Item]:
    """Holdings that report within a week."""
    dates: dict[str, date] = {}
    if book.key == FUND:
        for check in book.store.get_earnings_checks(open_only=True):
            _note_report(dates, check["ticker"], check.get("report_date"))
    for ticker, note in _notes(book).items():
        _note_report(dates, ticker, (note or {}).get("next_earnings"))
    items = []
    for ticker, day in sorted(dates.items(), key=lambda kv: kv[1]):
        ahead = (day - today).days
        item_id = f"report-{book.key}-{ticker}-{day}"
        if ticker not in book.shares or not 0 <= ahead <= REPORT_DAYS_AHEAD:
            continue
        # Seen hides the notice until the day itself, when it matters again.
        if (states.get(item_id) or {}).get("state") == "seen" and ahead > 0:
            continue
        name = book.name(ticker)
        title = f"{name} reports {day_text(day, today)}"
        item = Item(id=item_id, group="coming", source="report", book=book, ticker=ticker, name=name,
                    title=title, sub=f"{book.label} · real · {number(book.shares[ticker])} shares",
                    age="today" if ahead == 0 else f"{day:%a}", data={"day": day},
                    action_label=f"Open {title}")
        if ahead > 0:
            item.action, item.action_kind, item.action_value = "Seen", "post", "seen"
            item.action_label = f"Mark as seen: {title}"
        items.append(item)
    return items


def _note_report(dates: dict[str, date], ticker: str, value: Any) -> None:
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        return
    dates[ticker] = min(day, dates.get(ticker, day))


# ── Earlier ───────────────────────────────────────────────────────────────────

_STATE_WORDS = {"declined": "Not doing it", "seen": "Seen", "booked": "Booked", "skipped": "Skipped"}


def _earlier(books: list[Book], states: dict[str, dict], now: datetime) -> list[Closed]:
    from fundmgr.engine.review_common import needs_trade
    cutoff = now - timedelta(days=EARLIER_DAYS)
    today = now.astimezone(LOCAL).date()
    fund = next(b for b in books if b.key == FUND)
    closed: dict[str, Closed] = {}
    txns = {t.id: t for t in fund.store.get_transactions(limit=200)}
    last_txn = max(txns, default=None)
    covered: set[str] = set()

    for item_id, state in states.items():
        at = as_utc(state.get("at"))
        if state.get("state") not in _STATE_WORDS or at is None or at < cutoff:
            continue
        covered.update(f"rev-{r}" for r in state.get("review_ids") or [])
        if state["state"] == "seen" and item_id.startswith("report-") and item_id[-10:] <= str(today):
            continue
        undo = state["state"] != "booked" or (state.get("txn_id") is not None
                                              and state["txn_id"] == last_txn)
        words = _STATE_WORDS[state["state"]]
        if state.get("reason"):
            words += f": {state['reason']}"
        closed[item_id] = Closed(id=item_id, title=state.get("title") or item_id, sub=words, at=at,
                                 ticker=state.get("ticker") or "", name=state.get("name") or "",
                                 can_undo=undo)
    for r in fund.store.get_recent_reviews(100):
        at = as_utc(r.get("resolved_at"))
        item_id = f"rev-{r['review_id']}"
        if at is None or at < cutoff or not needs_trade(r["verdict"]) \
                or item_id in closed or item_id in covered:
            continue
        closed[item_id] = Closed(
            id=item_id, title=f"{fund.name(r['ticker'])} · {r['verdict']}",
            sub="Done" if r["status"] == "done" else "Not doing it", at=at, ticker=r["ticker"],
            name=fund.name(r["ticker"]),
            can_undo=r["status"] == "dismissed" and r["ticker"] in fund.shares)
    for broker_id, row in fund.store.get_broker_imports().items():
        at = as_utc(row.get("decided_at"))
        item_id = f"broker-{broker_id}"
        if at is None or at < cutoff or item_id in closed:
            continue
        day = date.fromisoformat(row["trade_date"][:10])
        txn = txns.get(row.get("ledger_txn_id"))
        amount = f"{row['amount_sek']:+,.0f} SEK".replace("-", "−")
        closed[item_id] = Closed(
            id=item_id, ticker=txn.ticker if txn else "", name=fund.name(txn.ticker) if txn else "",
            title=f"{fund.name(txn.ticker)} · {'bought' if txn.side == 'buy' else 'sold'} "
                  f"{number(txn.shares)} · {amount}" if txn else f"{row['category']} · {amount}",
            sub=f"{'Booked' if row['status'] == 'booked' else 'Skipped'}, "
                f"traded {ui_charts.day_label(day)}",
            at=at, can_undo=row["status"] == "skipped")
    for book in books:
        if book.key == FUND:
            continue
        for ticker, note in _notes(book).items():
            trade = (note or {}).get("stance_trade") or {}
            at = as_utc(trade.get("planned_at"))
            item_id = f"acct-{trade.get('id')}"
            if trade.get("status") != "dismissed" or at is None or at < cutoff or item_id in closed:
                continue
            closed[item_id] = Closed(
                id=item_id, title=f"{book.name(ticker)} · "
                f"{order_words(trade['side'], trade.get('shares'), book.shares.get(ticker))}",
                sub=f"{book.label} · skipped in Telegram", at=at, ticker=ticker,
                name=book.name(ticker), can_undo=True)
    return sorted(closed.values(), key=lambda c: c.at, reverse=True)


# ── Money over time ───────────────────────────────────────────────────────────

def growth(books: list[Book]) -> list[tuple[str, float]]:
    """The books together as growth of 1.0, with money moved in or out taken out.

    Books are valued on different days, so each one's last value is carried
    forward, and a book that starts later joins as money arriving. A flow counts
    on the day its own book is next valued: netting it out earlier would show a
    loss on one day and a gain on the next.
    """
    from fundmgr.reporting.dashboard import return_index
    valued = [b for b in books if b.navs]
    days = sorted({p.date[:10] for b in valued for p in b.navs})
    by_day = {b.key: {p.date[:10]: p.portfolio_nav_sek for p in b.navs} for b in valued}
    flows: list[dict] = []
    for b in valued:
        own = sorted(by_day[b.key])
        if own[0] > days[0]:
            flows.append({"date": own[0], "amount_sek": by_day[b.key][own[0]]})
        for f in b.flows:
            day = next((d for d in own if d >= f["date"][:10]), None)
            if day and day > own[0]:
                flows.append({"date": day, "amount_sek": f["amount_sek"]})
    latest: dict[str, float] = {}
    points = []
    for day in days:
        latest.update({k: navs[day] for k, navs in by_day.items() if day in navs})
        points.append(NavPoint(date=day, portfolio_nav_sek=sum(latest.values()),
                               benchmark_value=None, cash_sek=0.0))
    return list(zip(days, return_index(points, flows))) if points else []


def over_period(series: list[tuple[str, float]], period: str, end: str | None = None
                ) -> list[tuple[str, float]]:
    """The series as percent change since the period began."""
    if not series:
        return []
    days = PERIODS[period][0]
    if days is None:
        cut = series
    else:
        start = (date.fromisoformat(end or series[-1][0]) - timedelta(days=days)).isoformat()
        before = [i for i, (d, _) in enumerate(series) if d <= start]
        cut = series[before[-1] if before else 0:]
    base = cut[0][1]
    return [(d, 100 * (v / base - 1)) for d, v in cut] if base else []


def signed_pct(value: float) -> str:
    if abs(value) < 1e-9:
        return "0 %"
    return f"{'+' if value > 0 else '−'}{abs(value):.4g} %"


def money(view: Today) -> dict | None:
    """The real-money block: total, change per book, one chart. None without a value."""
    valued = [b for b in view.chosen if b.navs]
    if not valued:
        return None
    series = growth(valued)
    end = series[-1][0]
    changes = over_period(series, view.period, end)
    asked = PERIODS[view.period][0]
    chips = []
    for b in valued:
        own = over_period(growth([b]), view.period, end)
        chips.append({"label": b.label, "change": own[-1][1] if len(own) > 1 else None})
    caption = f"Change in {PERIODS[view.period][1]}, %"
    if asked is None or any(
            b.navs[0].date[:10] > (date.fromisoformat(end) - timedelta(days=asked)).isoformat()
            for b in valued):
        caption = "Change since they started, %" if len(valued) > 1 else "Change since it started, %"
        if asked is not None:
            caption = (f"Change in {PERIODS[view.period][1]}, %, "
                       "or since the account started where that is later")
    keys = {b.key for b in valued}
    warn = next((f.data["warn"] for f in view.failures
                 if f.data.get("warn") and keys & set(f.data.get("books") or [])), None)
    n = len(valued)
    return {
        "heading": f"Real money · {n} accounts" if n > 1 else f"{valued[0].label} · real money",
        "total": sum(b.nav or 0 for b in valued), "warn": warn, "note": fund_valued(valued, view.now), "caption": caption,
        "chips": chips, "period_words": PERIODS[view.period][1],
        "chart": ui_charts.line_chart(
            [(d, round(v, 2)) for d, v in changes], signed_pct, percent_grid=True,
            label=f"Real money, change in percent over {PERIODS[view.period][1]}",
            value_label="Change"),
    }


# ── The page ──────────────────────────────────────────────────────────────────

_ORDER = list(GROUPS)


def _sorted(items: list[Item]) -> list[Item]:
    """By urgency, then oldest first; an order already placed goes last in its group."""
    far = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(items, key=lambda i: (_ORDER.index(i.group), i.placed_at is not None,
                                        i.since or far, i.title))


def build(now: datetime | None = None, account: str = "", period: str = "1M") -> Today:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(LOCAL).date()
    cfg, store = deps()
    items: list[Item] = []
    books = load_books(cfg, store, items)
    fund = books[0]
    states = load_states(store)
    near: list[dict] = []

    def attempt(key: str, label: str, source: Callable[[], Any], default: Any) -> Any:
        try:
            return source()
        except Exception as exc:
            items.append(_unreadable(key, label, exc))
            return default

    failures, last_sync = attempt("health", "the job times", lambda: health(cfg, books, now), ([], None))
    items += failures
    reviews = attempt("reviews", "the fund’s reviews", lambda: _fund_reviews(fund, states, now), [])
    items += reviews
    asked = {(i.ticker, i.data["side"]) for i in reviews}
    items += attempt("plan", "the weekly run’s orders",
                     lambda: _fund_plan(fund, states, now, asked), [])
    items += attempt("broker", "the Montrose snapshot", lambda: _broker_rows(cfg, fund), [])
    items += attempt("reports", "the report calendar", lambda: _coming(fund, states, today), [])
    from fundmgr.web import lab  # reads this module, so not at the top
    items += attempt("lab", "the Lab", lambda: lab.today_items(states, now), [])
    near += attempt("stops", "the fund’s stops", lambda: _fund_near(fund), [])
    for book in books[1:]:
        trades = attempt(f"trades-{book.key}", f"{book.label}’s suggested trades",
                         lambda b=book: _account_trades(b, states, now), [])
        items += trades
        selling = {i.ticker for i in trades if i.data["side"] == "sell"}
        lines, distances = attempt(f"lines-{book.key}", f"{book.label}’s plan lines",
                                   lambda b=book, s=selling: _account_lines(b, states, now, s),
                                   ([], []))
        items += lines
        near += distances
        items += attempt(f"ready-{book.key}", f"{book.label}’s plans",
                         lambda b=book: _ready(b, states, today), [])
        items += attempt(f"coming-{book.key}", f"{book.label}’s report dates",
                         lambda b=book: _coming(b, states, today), [])
    earlier = attempt("earlier", "what was closed", lambda: _earlier(books, states, now), [])

    for item in items:
        item.age = item.age or age_text(item.since, now)
    account = account if account in {b.key for b in books} else ""
    next_run = attempt("calendar", "the market calendar", lambda: next_weekly_run(cfg, now), None)
    every = _sorted(items)
    items = [i for i in every
             if not account or i.group == "failure" or (i.book and i.book.key == account)]
    return Today(now=now, account=account, period=period if period in PERIODS else "1M",
                 books=books, chosen=[b for b in books if account in ("", b.key)],
                 every=every, items=items, earlier=earlier, last_sync=last_sync,
                 nearest=sorted(near, key=lambda n: n["distance"])[:3], next_run=next_run)


def tiles(view: Today) -> list[dict]:
    """The two dark tiles: what waits on the owner, and whether the machinery works."""
    waiting, placed, failures = view.waiting, view.placed, view.failures
    placed_words = f"{len(placed)} placed, waiting for the fill" if placed else ""
    if waiting:
        n, orders = len(waiting), all(i.is_order for i in waiting)
        noun = ("order" if orders else "thing") + ("s" if n != 1 else "")
        sek = sum(i.sek or 0 for i in waiting if i.is_order)
        oldest = min((i.since for i in waiting if i.since), default=None)
        facts = ([f"{sek:,.0f} SEK"] if sek else []) + (
            [f"oldest {age_text(oldest, view.now)}"] if oldest else [])
        left = {"label": "Waiting on you", "icon": "clock", "value": f"{n} {noun}",
                "sub": ", ".join(facts) or placed_words, "href": "#waiting"}
    else:
        left = {"label": "Waiting on you", "icon": "check", "value": "Nothing",
                "sub": placed_words or "All orders booked", "href": "#waiting"}
    if failures:
        n = len(failures)
        right = {"label": "Not working", "icon": "warn", "value": f"{n} thing{'s' if n != 1 else ''}",
                 "sub": failures[0].title if n == 1 else f"{failures[0].title} +{n - 1}",
                 "href": "#not-working"}
    elif view.last_sync:
        right = {"label": "Everything works", "icon": "sync", "value": "Synced",
                 "sub": f"Montrose {when_text(view.last_sync, view.now)}", "href": "#waiting"}
    else:
        right = {"label": "Everything works", "icon": "check", "value": "Nothing failing",
                 "sub": "Montrose is not linked", "href": "#waiting"}
    return [left, right]


def groups(view: Today) -> list[dict]:
    out = []
    for key, heading in GROUPS.items():
        rows = [i for i in view.items if i.group == key]
        if rows:
            out.append({"key": key, "heading": heading, "items": rows})
    return out
