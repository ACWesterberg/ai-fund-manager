"""
Exchange trading-hours / holiday checks for paper fills.

Maps a universe `exchange` code to its exchange_calendars MIC calendar and
answers "is this exchange open right now?" — accounting for weekends, session
hours, and bank holidays. Used to avoid booking paper fills at stale prices
when the relevant market is closed.
"""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache

# Universe exchange code (config.csv `exchange` column) -> exchange_calendars MIC.
# Ambiguous venues map to their primary calendar (close enough for holidays).
_EXCHANGE_TO_CALENDAR: dict[str, str] = {
    # Nordic
    "OMXS": "XSTO", "OMXS-FN": "XSTO", "SPOTLIGHT": "XSTO", "NGM": "XSTO",
    "OMXC": "XCSE", "OMXC-FN": "XCSE",
    "OSLO": "XOSL",
    "OMXH": "XHEL",
    "OMXI": "XICE",
    # Spelled-out codes some universe rows carry. Unmapped, a name had no
    # calendar at all, which made the shadow comparison refuse the whole run.
    "STOCKHOLM": "XSTO", "HELSINKI": "XHEL", "COPENHAGEN": "XCSE",
    "WSE": "XWAR", "BME": "XMAD",
    # Global
    "NYSE": "XNYS", "NASDAQ": "XNAS", "OTC": "XNYS",
    "LSE": "XLON",
    "XETRA": "XETR",
    "EURONEXT": "XPAR",
    "SIX": "XSWX",
    "TSE": "XTKS",
    "TSX": "XTSE",
    "ASX": "XASX",
    "HKEX": "XHKG",
}


# Yahoo suffix -> calendar, for a holding that is in no universe file. A broker
# account can hold anything, and with no calendar a name cannot be told open
# from shut.
_SUFFIX_TO_CALENDAR: dict[str, str] = {
    "ST": "XSTO", "CO": "XCSE", "OL": "XOSL", "HE": "XHEL", "IC": "XICE",
    "DE": "XETR", "F": "XFRA", "PA": "XPAR", "AS": "XAMS", "BR": "XBRU",
    "MC": "XMAD", "MI": "XMIL", "LS": "XLIS", "VI": "XWBO", "IR": "XDUB",
    "L": "XLON", "SW": "XSWX", "TO": "XTSE", "AX": "XASX", "HK": "XHKG", "T": "XTKS",
}


# XNYS and XNAS keep the same holiday schedule (US federal calendar + the NYSE
# rules), so for "is this market trading today" they are one venue. Nothing
# else here is grouped: the Nordic exchanges genuinely differ from each other
# on national holidays, so folding them together would answer wrongly.
_CALENDAR_GROUP: dict[str, str] = {"XNAS": "XNYS"}

# How far ahead to look for the next session. A market closed for longer than
# this is not a holiday, and reporting "unknown" beats reporting a wrong date.
_NEXT_SESSION_HORIZON_DAYS = 14


@lru_cache(maxsize=64)
def _calendar(mic: str):
    import exchange_calendars as ec
    return ec.get_calendar(mic)


def is_exchange_open(exchange_code: str, when: datetime | None = None) -> bool | None:
    """Is `exchange_code` open at `when` (UTC now by default)?

    Returns True/False when determinable, or None when it can't be decided
    (unknown exchange code, library/calendar error) so callers can fail-open
    rather than wrongly blocking a fill.
    """
    mic = _EXCHANGE_TO_CALENDAR.get((exchange_code or "").upper())
    if not mic:
        return None
    try:
        import pandas as pd
        ts = pd.Timestamp(when or datetime.now(timezone.utc))
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        return bool(_calendar(mic).is_open_on_minute(ts))
    except Exception:
        return None


def dominant_calendar(universe_path) -> str | None:
    """The trading calendar most of a universe's enabled names sit on.

    Answers "whose holidays decide whether a run for this profile can execute
    at all". Counting raw MICs answers that wrongly for the global universe:
    LSE has more names than either US venue alone, but fewer than the two
    together — and LSE trades on US holidays. Hence the grouping.

    None when the universe can't be read or maps to no known calendar, so
    callers fail open rather than blocking a run on a guess.
    """
    from collections import Counter

    try:
        from fundmgr.config import get_enabled_tickers
        tickers = get_enabled_tickers(universe_path)
    except Exception:
        return None

    counts: Counter = Counter()
    for t in tickers:
        mic = _EXCHANGE_TO_CALENDAR.get((t.exchange or "").upper())
        if mic:
            counts[_CALENDAR_GROUP.get(mic, mic)] += 1
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def is_trading_day(mic: str, when: datetime | None = None) -> bool | None:
    """Does `mic` hold a session on `when`'s date? None when undeterminable.

    Session-level, not minute-level: a run fires at a fixed cron time and its
    fills follow minutes later, so the question is whether the market trades
    today at all — not whether it happens to be open at that instant.
    """
    try:
        import pandas as pd
        ts = pd.Timestamp(when or datetime.now(timezone.utc))
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        return bool(_calendar(mic).is_session(ts.normalize()))
    except Exception:
        return None


def next_session(mic: str, after: datetime | None = None):
    """First session strictly after `after`'s date, or None if undeterminable."""
    try:
        import pandas as pd
        ts = pd.Timestamp(after or datetime.now(timezone.utc))
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        start = ts.normalize() + pd.Timedelta(days=1)
        end = start + pd.Timedelta(days=_NEXT_SESSION_HORIZON_DAYS)
        sessions = _calendar(mic).sessions_in_range(start, end)
        return sessions[0].date() if len(sessions) else None
    except Exception:
        return None


def calendar_for(ticker: str, exchange: str = "") -> str | None:
    """The calendar a Yahoo symbol trades on: its universe exchange when one is
    given, else its suffix. A bare symbol is a US listing. None when unknown."""
    mic = _EXCHANGE_TO_CALENDAR.get((exchange or "").upper())
    if mic:
        return mic
    symbol = (ticker or "").strip().upper()
    if not symbol:
        return None
    if "." not in symbol:
        return "XNYS"
    return _SUFFIX_TO_CALENDAR.get(symbol.rsplit(".", 1)[1])


def minutes_open(mic: str, when: datetime | None = None) -> float | None:
    """Minutes since `mic`'s current session opened; 0.0 while it is shut.

    None when it cannot be decided, so a caller can choose how to fail.
    """
    try:
        import pandas as pd
        ts = pd.Timestamp(when or datetime.now(timezone.utc))
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        cal = _calendar(mic)
        if not cal.is_open_on_minute(ts):
            return 0.0
        opened = cal.session_open(cal.minute_to_session(ts))
        return max((ts - opened).total_seconds() / 60, 0.0)
    except Exception:
        return None


def stale_quote_reason(ticker: str, exchange: str, bar_time, when: datetime | None = None) -> str | None:
    """Why a holding's last price bar is not a price to act on now, or None when it is.

    A stop check on a weekday holiday reads the previous session's close and,
    seeing it past a level, treats it as a breach found today: Stockholm is
    shut on 24, 25 and 31 December and the check runs every weekday. A price
    is live only when its own market is open now and the bar is from today.
    Judged per holding, so a US name is still checked on a Swedish holiday.

    An unknown market is judged on the bar's date alone; anything that cannot
    be read returns None, so the check behaves as it did before.
    """
    try:
        import pandas as pd
        now = pd.Timestamp(when or datetime.now(timezone.utc))
        if now.tzinfo is None:
            now = now.tz_localize("UTC")
        mic = calendar_for(ticker, exchange)
        if mic:
            try:
                is_open = bool(_calendar(mic).is_open_on_minute(now))
            except Exception:
                is_open = True
            if not is_open:
                return f"{mic} is closed"
        bar = pd.Timestamp(bar_time)
        today = now.tz_convert(bar.tzinfo).date() if bar.tzinfo is not None else now.date()
        if bar.date() != today:
            return f"no trade yet today, last close {bar.date().isoformat()}"
        return None
    except Exception:
        return None
