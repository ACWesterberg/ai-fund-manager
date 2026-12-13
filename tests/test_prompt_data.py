"""
What the 2 Nov run's model flagged as bad data, fixed at the source.

Its notes: dividend yields "mis-scaled" (KCC 618%), BAVA.CO at two prices
(369.34 vs DKK 252.40), volume ratios of 0.0-0.2x, and an "Unknown" sector
near its cap. Each was real.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fundmgr.config import UniverseTicker
from fundmgr.data import prices
from fundmgr.data.fundamentals import apply_to_features, normalise_sector
from fundmgr.data.prices import TickerFeatures
from fundmgr.engine import prompt
from fundmgr.state.models import PortfolioSnapshot, Position
from fundmgr.state.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    s.initialise(1000)
    return s


def _feat(ticker, price=100.0, ccy="SEK", sector=None):
    return TickerFeatures(ticker=ticker, name=ticker, last_price=price, last_date="2026-11-02",
                          data_age_trading_days=0, currency=ccy, sector=sector)


# ── Dividend yield ───────────────────────────────────────────────────────────

def test_yahoo_dividend_yield_is_already_a_percentage(store):
    # INWI.ST on 2 Nov: dividendYield 2.88 with trailingAnnualDividendYield 0.0288.
    store.save_fundamentals("INWI.ST", {"dividend_yield": 2.88, "profit_margin": 0.05})
    feats = {"INWI.ST": _feat("INWI.ST")}
    apply_to_features(feats, store)
    assert feats["INWI.ST"].dividend_yield_pct == 2.88
    assert feats["INWI.ST"].profit_margin_pct == 5.0      # true fractions still scale


def test_criteria_read_the_yield_as_a_percentage():
    from fundmgr import evidence
    assert evidence.FUND_FIELD_META["dividend_yield"]["is_fraction"] is False


# ── Sectors ──────────────────────────────────────────────────────────────────

def test_unknown_is_not_a_sector_and_yahoo_names_join_the_universes():
    assert normalise_sector("Unknown") is None and normalise_sector("") is None
    assert normalise_sector("Healthcare") == "Health Care"
    assert normalise_sector("Financial Services") == "Financials"
    assert normalise_sector("Industrials") == "Industrials"


def test_a_missing_sector_is_filled_from_yahoo_but_a_listed_one_is_kept(store):
    store.save_fundamentals("NOBA.ST", {"sector": "Financial Services"})
    store.save_fundamentals("KCC.OL", {"sector": "Energy"})
    feats = {"NOBA.ST": _feat("NOBA.ST"), "KCC.OL": _feat("KCC.OL", sector="Industrials")}
    apply_to_features(feats, store)
    assert feats["NOBA.ST"].sector == "Financials"
    assert feats["KCC.OL"].sector == "Industrials"


def test_unclassified_holdings_are_reported_but_not_capped():
    snap = PortfolioSnapshot(positions=[Position("A.ST", 10, 100, 100), Position("B.ST", 10, 100, 100)],
                             cash_sek=0.0)
    text = prompt._sector_weights_block(snap, {"A.ST": _feat("A.ST", sector="Industrials"),
                                               "B.ST": _feat("B.ST")}, 35.0)
    assert "Unknown" not in text
    assert "Industrials" in text and "not counted against the cap" in text


# ── Portfolio prices: SEK, with the listing's own beside a foreign one ───────

def test_foreign_holdings_show_both_sek_and_native_prices():
    snap = PortfolioSnapshot(positions=[Position("BAVA.CO", 9, 332.97, 369.34),
                                        Position("NOBA.ST", 129, 89.10, 91.20)], cash_sek=0.0)
    feats = {"BAVA.CO": _feat("BAVA.CO", 252.40, "DKK"), "NOBA.ST": _feat("NOBA.ST", 91.20)}
    text = prompt._portfolio_block(snap, None, features=feats, in_sek=True)
    assert "in SEK" in text
    bava = next(ln for ln in text.splitlines() if "BAVA.CO" in ln)
    assert "369.34" in bava and "(DKK 252.40)" in bava
    noba = next(ln for ln in text.splitlines() if "NOBA.ST" in ln)
    assert "(SEK" not in noba


def test_a_native_currency_book_is_not_labelled_sek():
    snap = PortfolioSnapshot(positions=[Position("AAPL", 1, 150, 160)], cash_sek=0.0)
    text = prompt._portfolio_block(snap, None, features={"AAPL": _feat("AAPL", 160, "USD")})
    assert "Open positions:" in text and "SEK)" not in text.split("Open positions")[1]


# ── Volume: the last complete session, not the first half hour ───────────────

def _series(store, today_volume):
    today = datetime.now(timezone.utc).date()
    rows = []
    for i in range(30, 0, -1):
        d = today - timedelta(days=i)
        rows.append({"date": d.isoformat(), "open": 10, "high": 10, "low": 10, "close": 10,
                     "volume": 1_000})
    rows[-1]["volume"] = 3_000        # yesterday: a heavy session
    rows.append({"date": today.isoformat(), "open": 10, "high": 10, "low": 10, "close": 10,
                 "volume": today_volume})
    store.save_prices("X.ST", rows)
    return (today - timedelta(days=40)).isoformat()


def _ticker():
    return UniverseTicker(name="X", yahoo_ticker="X.ST", isin="", country="SE", exchange="OMXS",
                          sector="Unknown", enabled=True)


def test_volume_ignores_todays_bar_while_the_venue_trades(store, monkeypatch):
    since = _series(store, today_volume=50)
    monkeypatch.setattr(prices, "_venue_open", lambda exchange: True)
    f = prices.compute_features(_ticker(), store, since)
    assert f.rel_volume == pytest.approx(3.0)
    assert f.sector is None


def test_volume_uses_todays_bar_once_the_session_is_over(store, monkeypatch):
    since = _series(store, today_volume=2_000)
    monkeypatch.setattr(prices, "_venue_open", lambda exchange: False)
    f = prices.compute_features(_ticker(), store, since)
    assert f.rel_volume == pytest.approx(2_000 / ((19 * 1_000 + 3_000) / 20), rel=1e-2)


# ── The price window: long enough for the 200-day average ────────────────────

def _weekday_series(store, calendar_days, monkeypatch):
    """One close per weekday over the window, as the cache holds for a listed name."""
    monkeypatch.setattr(prices, "_venue_open", lambda exchange: False)
    today = datetime.now(timezone.utc).date()
    rows = []
    for i in range(calendar_days + 200, -1, -1):      # the store keeps older rows too
        d = today - timedelta(days=i)
        if d.weekday() < 5:
            rows.append({"date": d.isoformat(), "open": 10, "high": 10, "low": 10,
                         "close": 10 + (calendar_days + 200 - i) * 0.01, "volume": 1_000})
    store.save_prices("X.ST", rows)
    return (today - timedelta(days=calendar_days + 10)).isoformat()


def test_the_default_window_gives_the_200_day_average_its_closes(store, monkeypatch):
    from fundmgr.config import DataConfig
    since = _weekday_series(store, DataConfig().lookback_days, monkeypatch)
    assert prices.compute_features(_ticker(), store, since).above_ma200 is True


def test_the_old_252_day_window_never_reached_200_sessions(store, monkeypatch):
    since = _weekday_series(store, 252, monkeypatch)
    assert prices.compute_features(_ticker(), store, since).above_ma200 is None


def test_every_shipped_config_asks_for_enough_history():
    from pathlib import Path
    import yaml
    configs = sorted((Path(__file__).parent.parent / "config").glob("config*.yaml"))
    assert configs
    for path in configs:
        days = yaml.safe_load(path.read_text())["data"]["lookback_days"]
        assert days >= prices.MIN_LOOKBACK_DAYS, f"{path.name}: {days} calendar days"


# ── An unadjusted reverse split is a break in the data, not a return ─────────

def _split_series(store, monkeypatch, sessions_after: int):
    """ATANA.ST, Nov 2026: 0.002 for a year, then 30.00 with no adjustment."""
    monkeypatch.setattr(prices, "_venue_open", lambda exchange: False)
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=i) for i in range(400, -1, -1) if
            (today - timedelta(days=i)).weekday() < 5]
    rows = [{"date": d.isoformat(), "open": 0.002, "high": 0.002, "low": 0.002, "close": 0.002,
             "volume": 250_000_000} for d in days[:-sessions_after]]
    rows += [{"date": d.isoformat(), "open": 30.0, "high": 30.0, "low": 30.0,
              "close": 30.0 + n * 0.1, "volume": 10_000}
             for n, d in enumerate(days[-sessions_after:])]
    store.save_prices("X.ST", rows)
    return (today - timedelta(days=410)).isoformat()


def test_a_split_jump_is_not_a_twenty_day_return(store, monkeypatch):
    from fundmgr.data import screener
    since = _split_series(store, monkeypatch, sessions_after=10)
    f = prices.compute_features(_ticker(), store, since)
    assert f.last_price == pytest.approx(30.9)
    assert f.return_5d_pct == pytest.approx((30.9 / 30.4 - 1) * 100, abs=0.01)
    assert f.return_20d_pct is None and f.return_60d_pct is None
    assert f.above_ma50 is None and f.above_ma200 is None
    assert f.rel_volume is None                 # the share count changed with the price
    assert screener._score(f) < 5               # it scored 450,000 and ranked first


def test_history_fills_back_in_after_the_break(store, monkeypatch):
    since = _split_series(store, monkeypatch, sessions_after=70)
    f = prices.compute_features(_ticker(), store, since)
    assert f.return_20d_pct is not None and f.return_60d_pct is not None
    assert f.above_ma50 is True and f.above_ma200 is None


def test_an_ordinary_series_is_left_whole():
    rows = [{"close": c} for c in (10.0, 12.0, 40.0, 9.0, 10.0)]     # 4.4× down: big, not a break
    assert prices.after_last_break(rows) == rows
    assert prices.after_last_break(rows + [{"close": 60.0}]) == [{"close": 60.0}]
