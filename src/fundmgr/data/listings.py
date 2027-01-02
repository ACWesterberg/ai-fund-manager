"""The weekly stock list: what is traded on the Nordic exchanges now, from Yahoo's screener.

`config/universe.csv` came from a broker snapshot of 2026-07-10 that nothing refreshed,
so a company listed after that day could never be bought: 30 were missing by January.
Once a week `fund refresh-universe` reads every Nordic listing from Yahoo and works out
three changes to that file: names to add, names that have stopped trading, and funds
that were never companies.

The changes live in `data/universe/changes.json`, not in the tracked CSV, which every
deploy writes again. `config.load_universe` lays them over the file as it is read. A
name is switched off, never removed, so a holding in it can still be priced and sold.

Yahoo's screener leaves real, trading companies out (Plejd, in January), so being absent
from it switches nothing off. Only a name with no price for `GONE_DAYS`, in the fund's
cache and when Yahoo is asked again, counts as gone. And a reading that has lost much of
what was there before changes nothing at all.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fundmgr.config import CONFIG_DIR, DATA_DIR, UniverseTicker

log = logging.getLogger(__name__)

# Yahoo region → (country, exchange label the calendars know, ticker suffix)
REGIONS = {"se": ("SE", "OMXS", ".ST"), "dk": ("DK", "OMXC", ".CO"),
           "fi": ("FI", "OMXH", ".HE"), "no": ("NO", "OSLO", ".OL")}
PAGE = 250
# The same floors the rules shortlist uses: below them a name is hard to trade in size.
MIN_CAP_MSEK = 500.0
MIN_TURNOVER_MSEK = 0.5
# A first month of trading is mostly the listing itself, and RSI and the 20-day return
# mean nothing before it has passed.
MIN_AGE_DAYS = 28
GONE_DAYS = 30
# A reading with less than this share of last time's names is a fault at Yahoo.
MIN_SHARE = 0.9
# Without a market value Yahoo gives no way to tell a company from a product. Traded for
# this much a day it is worth a human look (Kongsberg Maritime had none).
LOOK_TURNOVER_MSEK = 5.0

_TEMPORARY = re.compile(r"-(BTA|BTU|TR|TO\d*|UR|PREF|IL)\b", re.I)
_FUND = re.compile(r"\b(akk|kl n|indeks|index|obligationer|aktier|ucits|etf|etn|etp|etc|tracker)\b"
                   r"|^(formuepleje|wealth invest|sparinvest|ia invest|portfoliomanager|xact)\b"
                   r"|bankinvest|danske invest|nordea invest|investeringsforeningen|\bkl( \d+)?$", re.I)
_LEGAL = re.compile(r"\b(ab|asa|as|oyj|plc|ltd|limited|publ|ser|series|class|corp|corporation|inc|holding|group|[a-d])\b")


class Refused(Exception):
    """The reading cannot be trusted; nothing is changed."""


@dataclass
class Listing:
    symbol: str
    name: str
    region: str
    currency: str
    cap_msek: float | None
    turnover_msek: float | None
    first_day: date | None

    def row(self, since: str) -> dict[str, str]:
        country, exchange, _suffix = REGIONS[self.region]
        return {"name": self.name, "yahoo_ticker": self.symbol, "isin": "", "country": country,
                "exchange": exchange, "sector": "Unknown", "enabled": "true", "since": since}


@dataclass
class Result:
    added: list[Listing] = field(default_factory=list)
    gone: list[tuple[str, str, str]] = field(default_factory=list)      # ticker, name, last price day
    funds: list[tuple[str, str]] = field(default_factory=list)
    back: list[str] = field(default_factory=list)
    moved: list[tuple[str, str]] = field(default_factory=list)          # old ticker, new ticker
    waiting: list[tuple[str, str, str]] = field(default_factory=list)   # ticker, name, why
    read: int = 0
    total: int = 0                                                      # names that can be bought after it

    @property
    def changed(self) -> bool:
        return bool(self.added or self.gone or self.funds or self.back)


# ── The stored changes ────────────────────────────────────────────────────────

def folder() -> Path:
    return DATA_DIR / "universe"


def load_changes() -> dict:
    try:
        found = json.loads((folder() / "changes.json").read_text(encoding="utf-8"))
        if isinstance(found, dict) and all(isinstance(found.get(k), dict) for k in ("added", "off")):
            return found
        log.warning("data/universe/changes.json has an unknown shape; using the plain list")
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log.warning("data/universe/changes.json could not be read (%s); using the plain list", exc)
    return {"added": {}, "off": {}}


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)


def overlay(rows: list[UniverseTicker], path: Path) -> list[UniverseTicker]:
    """The list as read from `path` with this week's changes laid over it."""
    if path.parent != CONFIG_DIR or path.name not in ("universe.csv", "universe_global.csv"):
        return rows
    changes = load_changes()
    for row in rows:
        if row.yahoo_ticker in changes["off"]:
            row.enabled = False
    have = {r.yahoo_ticker for r in rows}
    for ticker, row in changes["added"].items():
        if ticker not in have:
            rows.append(UniverseTicker(name=row["name"], yahoo_ticker=ticker, isin=row.get("isin", ""),
                                       country=row["country"], exchange=row["exchange"],
                                       sector=row.get("sector", "Unknown"), enabled=ticker not in changes["off"]))
    return rows


# ── Reading Yahoo ─────────────────────────────────────────────────────────────

def read_yahoo(pause: float = 0.5) -> list[dict]:
    """Every listing in the four regions, as Yahoo's screener gives them."""
    import yfinance as yf
    from yfinance import EquityQuery
    out: list[dict] = []
    for region in REGIONS:
        offset = 0
        while True:
            page = yf.screen(EquityQuery("eq", ["region", region]), offset=offset, size=PAGE,
                             sortField="intradaymarketcap", sortAsc=False)
            quotes = page.get("quotes") or []
            out += [{**q, "region_code": region} for q in quotes]
            offset += len(quotes)
            if not quotes or offset >= int(page.get("total") or 0):
                break
            time.sleep(pause)
        if offset < int(page.get("total") or 0) or not offset:
            raise Refused(f"Yahoo's list for {region.upper()} stopped at {offset} of {page.get('total') or 'none'}")
    return out


def to_listings(quotes: Iterable[dict], rate: Callable[[str], float | None]) -> dict[str, Listing]:
    out: dict[str, Listing] = {}
    for q in quotes:
        symbol, region = str(q.get("symbol") or "").upper(), q.get("region_code")
        if region not in REGIONS or not symbol.endswith(REGIONS[region][2]) or q.get("quoteType") != "EQUITY":
            continue
        currency = q.get("currency") or ""
        fx = rate(currency) if currency else None
        cap, volume, price = q.get("marketCap"), q.get("averageDailyVolume3Month"), q.get("regularMarketPrice")
        first = q.get("firstTradeDateMilliseconds")
        out[symbol] = Listing(
            symbol, str(q.get("longName") or q.get("shortName") or symbol).strip(), region, currency,
            cap * fx / 1e6 if cap and fx else None, volume * price * fx / 1e6 if volume and price and fx else None,
            datetime.fromtimestamp(first / 1000, timezone.utc).date() if first else None)
    return out


def plain_name(name: str) -> str:
    """'SVEAFASTIGHETER AB (publ)' and 'Sveafastigheter' are one company."""
    return re.sub(r"[^a-z0-9]", "", _LEGAL.sub("", re.sub(r"[^\w\s]", " ", name.lower().replace("a/s", ""))))


# ── Montrose ──────────────────────────────────────────────────────────────────

def montrose_check(listings: list[Listing]) -> dict[str, str]:
    """{ticker: why not} for names Montrose does not trade. Every name when it cannot say."""
    if not listings:
        return {}
    from fundmgr.broker import montrose
    from fundmgr.broker import reconcile as rec
    out: dict[str, str] = {}
    try:
        with montrose.Session() as session:
            for item in listings:
                stem = item.symbol.rsplit(".", 1)[0]
                # "SVEAF B" finds nothing where Montrose calls it SVEAF, and Ilkka is ILK2S there.
                words = item.name.split()
                for query in dict.fromkeys((stem.replace("-", " "), stem.split("-")[0], *words[:1])):
                    rows = rec._unwrap(session.call_tool("search_instruments", {"query": query})) or []
                    if any(_same_listing(stem, item.name, r) for r in rows):
                        break
                else:
                    out[item.symbol] = "not found at Montrose"
    except Exception as exc:
        log.warning("Montrose could not be asked: %s", exc)
        return {item.symbol: "Montrose could not be asked" for item in listings}
    return out


def _same_listing(stem: str, name: str, row: dict) -> bool:
    """The same company, by name; or a like name under the same ticker. The ticker alone is
    not enough, since short ones are used by several companies."""
    ours, theirs = plain_name(name), plain_name(str(row.get("name") or ""))
    if not ours or not theirs:
        return False
    if ours == theirs:
        return True
    ticker = re.sub(r"[\s.]+", "-", str(row.get("ticker") or "").strip().upper())
    alike = ours[:5] == theirs[:5] or ours in theirs or theirs in ours
    return bool(ticker) and alike and (ticker == stem or stem.startswith(ticker + "-"))


# ── Working out the changes ───────────────────────────────────────────────────

def compare(base: list[UniverseTicker], found: dict[str, Listing], changes: dict, today: date,
            last_price: Callable[[list[str]], dict[str, str]],
            tradable: Callable[[list[Listing]], dict[str, str]]) -> tuple[Result, dict]:
    """What to change. `base` is the plain list, before any overlay."""
    before = int(changes.get("read") or 0) or sum(1 for _ in base)
    known = [r.yahoo_ticker for r in base if r.enabled]
    if len(found) < MIN_SHARE * before:
        raise Refused(f"Yahoo listed {len(found)} names, far fewer than the {before} expected")
    result, stamp = Result(read=len(found)), today.isoformat()
    added, off = dict(changes["added"]), dict(changes["off"])
    rows = {r.yahoo_ticker: r.name for r in base} | {k: v["name"] for k, v in added.items()}
    active = [k for k in dict.fromkeys([*known, *added])]

    cutoff = (today - timedelta(days=GONE_DAYS)).isoformat()
    prices = last_price(active)
    # An empty answer for most of the list is a broken feed, not a closed exchange.
    silent = [k for k in active if (prices.get(k) or "") < cutoff]
    if len(silent) > 0.2 * max(1, len(active)):
        raise Refused(f"{len(silent)} of {len(active)} names have no recent price, which is not believable")
    for ticker in active:
        was_off = ticker in off
        if ticker in silent:
            if not was_off:
                off[ticker] = {"why": "gone", "since": stamp, "last_price": prices.get(ticker) or ""}
                result.gone.append((ticker, rows[ticker], prices.get(ticker) or "never"))
        elif was_off and off[ticker]["why"] == "gone":
            del off[ticker]
            result.back.append(ticker)
        listing = found.get(ticker)
        if ticker not in off and not (listing and listing.cap_msek) and _FUND.search(rows[ticker]):
            off[ticker] = {"why": "fund", "since": stamp}
            result.funds.append((ticker, rows[ticker]))

    old_names = {plain_name(name): ticker for ticker, _n, _d in result.gone for name in (rows[ticker],)}
    fresh: list[Listing] = []
    for symbol, item in sorted(found.items()):
        if symbol in rows or _TEMPORARY.search(symbol):
            continue
        busy = item.turnover_msek or 0
        if item.cap_msek is None:
            if busy >= LOOK_TURNOVER_MSEK and not _FUND.search(item.name) and item.currency != "EUR":
                result.waiting.append((symbol, item.name, "Yahoo gives no market value, so it may not be a company"))
            continue
        moved = old_names.get(plain_name(item.name))
        if moved:
            result.moved.append((moved, symbol))
        elif item.cap_msek < MIN_CAP_MSEK or busy < MIN_TURNOVER_MSEK:
            continue
        elif item.first_day is None or (today - item.first_day).days < MIN_AGE_DAYS:
            result.waiting.append((symbol, item.name, "listed less than four weeks ago"))
            continue
        fresh.append(item)
    refused = tradable(fresh)
    for item in fresh:
        if item.symbol in refused:
            result.waiting.append((item.symbol, item.name, refused[item.symbol]))
        else:
            added[item.symbol] = item.row(stamp)
            result.added.append(item)
    result.moved = [m for m in result.moved if m[1] in added]
    result.total = len({*known, *added} - set(off))
    return result, {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "read": len(found),
                    "added": added, "off": off}


def last_prices(store: Any) -> Callable[[list[str]], dict[str, str]]:
    """The latest day with a price: the fund's cache, and Yahoo again where that is old."""
    def read(tickers: list[str]) -> dict[str, str]:
        recent = (date.today() - timedelta(days=GONE_DAYS)).isoformat()
        out = {k: (rows[-1]["date"][:10] if (rows := store.get_prices(k)) else "") for k in tickers}
        old = [k for k, day in out.items() if day < recent]
        for ticker, day in _ask_again(old).items():
            out[ticker] = max(out[ticker], day)
        return out
    return read


def _ask_again(tickers: list[str]) -> dict[str, str]:
    if not tickers:
        return {}
    import yfinance as yf
    noisy = logging.getLogger("yfinance")
    level = noisy.level
    noisy.setLevel(logging.CRITICAL)  # it reports every name without prices, which is the answer here
    try:
        frame = yf.download(tickers, period="1mo", progress=False, group_by="ticker", threads=False, auto_adjust=False)
    finally:
        noisy.setLevel(level)
    out = {}
    for ticker in tickers:
        if ticker in frame.columns.get_level_values(0):
            closes = frame[ticker]["Close"].dropna()
            if len(closes):
                out[ticker] = closes.index[-1].date().isoformat()
    return out


def carry_history(store: Any, moved: list[tuple[str, str]], found: dict[str, Listing]) -> None:
    """Give a name that only changed ticker the prices from before the change. Without
    them Cadeler had 37 days of history and no 60-day return. Within one exchange only:
    a move to another changes the currency too."""
    for old, new in moved:
        first = found[new].first_day
        if old.rsplit(".", 1)[-1] == new.rsplit(".", 1)[-1] and first:
            rows = [r for r in store.get_prices(old) if r["date"][:10] < first.isoformat()]
            if rows:
                store.save_prices(new, rows)


# ── The weekly job ────────────────────────────────────────────────────────────

def refresh(store: Any, *, dry_run: bool = False, quotes: list[dict] | None = None,
            today: date | None = None) -> Result:
    from fundmgr.config import read_universe
    from fundmgr.data.fx import rate_to_sek
    today, rates = today or date.today(), {"SEK": 1.0}

    def rate(currency: str) -> float | None:
        if currency not in rates:
            rates[currency] = rate_to_sek(currency, store)
        return rates[currency]

    quotes = read_yahoo() if quotes is None else quotes
    found = to_listings(quotes, rate)
    if None in rates.values():
        raise Refused("no SEK rate for " + ", ".join(k for k, v in rates.items() if v is None))
    result, changes = compare(read_universe(CONFIG_DIR / "universe.csv"), found, load_changes(), today,
                              last_prices(store), montrose_check)
    if not dry_run:
        # What Yahoo said that week cannot be fetched again later.
        keep = [{k: q.get(k) for k in ("symbol", "longName", "currency", "marketCap", "averageDailyVolume3Month",
                                       "regularMarketPrice", "firstTradeDateMilliseconds")} for q in quotes]
        _save(folder() / "lists" / f"{today.isoformat()}.json.gz", gzip.compress(json.dumps(keep).encode()))
        _save(folder() / "changes.json", json.dumps(changes, indent=1, ensure_ascii=False, sort_keys=True).encode())
        carry_history(store, result.moved, found)
    return result


def summary(result: Result, limit: int = 12) -> str:
    """A few lines for the log and Telegram."""
    def names(rows: list[str]) -> str:
        return ", ".join(rows[:limit]) + (f" and {len(rows) - limit} more" if len(rows) > limit else "")
    lines = [f"Stock list: {result.total:,} names can be bought"]
    if result.added:
        lines.append(f"New ({len(result.added)}): " + names([f"{x.name} ({x.symbol})" for x in result.added]))
    if result.moved:
        lines.append("New ticker: " + names([f"{old} is now {new}" for old, new in result.moved]))
    if result.gone:
        lines.append(f"No longer traded ({len(result.gone)}): " + names([t for t, _n, _d in result.gone]))
    if result.funds:
        lines.append(f"Funds, not companies ({len(result.funds)}): " + names([t for t, _n in result.funds]))
    if result.back:
        lines.append("Trading again: " + names(result.back))
    if result.waiting:
        lines.append(f"Not added yet ({len(result.waiting)}): " + names([f"{t}, {why}" for t, _n, why in result.waiting]))
    return "\n".join(lines if result.changed or result.waiting else [*lines, "No changes this week"])
