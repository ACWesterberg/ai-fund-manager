"""check-stops on a weekday its market is shut.

The command skipped weekends only. On a weekday holiday (Stockholm is closed on
24, 25 and 31 December) it read the previous session's close as today's price,
and a close past a stop or target started a review; a target review can also
rewrite the stored target. A stale price is now shown and triggers nothing,
judged per holding so an open market is still checked.
"""
from __future__ import annotations

import sys
import types
from datetime import datetime, timezone

import pandas as pd
import pytest
from click.testing import CliRunner

import fundmgr.cli as commands
from fundmgr.config import AppConfig
from fundmgr.data.market_hours import stale_quote_reason
from fundmgr.state.models import Transaction
from fundmgr.state.store import Store

STOCKHOLM, NEW_YORK = "Europe/Stockholm", "America/New_York"


def _bars(tz: str, rows: list[tuple[str, float]]) -> pd.DataFrame:
    index = pd.DatetimeIndex([pd.Timestamp(day, tz=tz) for day, _ in rows])
    return pd.DataFrame({"Close": [close for _, close in rows]}, index=index)


@pytest.fixture
def fund(tmp_path, monkeypatch):
    """A real-money style fund (no auto-fill) holding VOLV-B.ST and AAPL at 300,
    each with a 10% stop and a 20% target. Returns the knobs a test turns."""
    cfg = AppConfig()
    cfg.db_path = tmp_path / "fund.db"
    store = Store(cfg.db_path)
    store.initialise(100_000)
    for ticker in ("VOLV-B.ST", "AAPL"):
        store.apply_fill(Transaction(ticker=ticker, side="buy", shares=10, price_sek=300.0,
                                     fee_sek=1.0, source="fill"))
        store.set_position_stop(ticker, stop_pct=10.0, take_profit_pct=20.0)
    monkeypatch.setattr(commands, "_get_store", lambda cfg_=None: (cfg, store))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    state = {"bars": {}, "stop_reviews": [], "target_reviews": []}
    fake_yf = types.ModuleType("yfinance")
    fake_yf.Ticker = lambda t: types.SimpleNamespace(history=lambda period="2d": state["bars"].get(t))
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr("fundmgr.engine.stop_review.review_position",
                        lambda ticker, *a, **k: state["stop_reviews"].append(ticker))
    monkeypatch.setattr("fundmgr.engine.target_review.review_position",
                        lambda ticker, *a, **k: state["target_reviews"].append(ticker))

    def run(when: datetime) -> str:
        monkeypatch.setattr(commands, "_clock", lambda: when)
        result = CliRunner().invoke(commands.cli, ["check-stops"])
        assert result.exit_code == 0, result.output
        return result.output
    state["run"] = run
    return state


def test_christmas_eve_shows_the_last_close_and_reviews_nothing(fund):
    # 23 December closed 17% under cost, past the 10% stop. Christmas Eve, 10:30 in Stockholm.
    fund["bars"]["VOLV-B.ST"] = _bars(STOCKHOLM, [("2026-12-22", 290.0), ("2026-12-23", 250.0)])
    out = fund["run"](datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc))
    assert fund["stop_reviews"] == [] and fund["target_reviews"] == []
    line = next(ln for ln in out.splitlines() if "VOLV-B.ST" in ln)
    assert "250.00" in line and "last close" in line and "XSTO is closed" in line
    assert "STOP HIT" not in out


def test_a_stale_close_past_the_target_does_not_start_a_target_review(fund):
    fund["bars"]["VOLV-B.ST"] = _bars(STOCKHOLM, [("2026-12-22", 350.0), ("2026-12-23", 380.0)])
    out = fund["run"](datetime(2026, 12, 31, 9, 30, tzinfo=timezone.utc))      # New Year's Eve
    assert fund["target_reviews"] == [] and "TARGET HIT" not in out


def test_a_fresh_price_in_an_open_session_still_starts_the_review(fund):
    fund["bars"]["VOLV-B.ST"] = _bars(STOCKHOLM, [("2026-12-21", 290.0), ("2026-12-22", 250.0)])
    out = fund["run"](datetime(2026, 12, 22, 9, 30, tzinfo=timezone.utc))      # Tuesday, 10:30
    assert fund["stop_reviews"] == ["VOLV-B.ST"] and "STOP HIT" in out


def test_an_open_market_with_no_trade_yet_today_waits_for_one(fund):
    # 09:05 in Stockholm: the market is open but the feed still ends at yesterday's close.
    fund["bars"]["VOLV-B.ST"] = _bars(STOCKHOLM, [("2026-12-18", 290.0), ("2026-12-21", 250.0)])
    out = fund["run"](datetime(2026, 12, 22, 8, 5, tzinfo=timezone.utc))
    assert fund["stop_reviews"] == [] and "no trade yet today" in out


def test_each_holding_is_judged_on_its_own_market(fund):
    # Epiphany, 6 January 2027: Stockholm is shut, New York trades. 16:00 in Stockholm.
    fund["bars"]["VOLV-B.ST"] = _bars(STOCKHOLM, [("2027-01-04", 290.0), ("2027-01-05", 250.0)])
    fund["bars"]["AAPL"] = _bars(NEW_YORK, [("2027-01-05", 290.0), ("2027-01-06", 250.0)])
    out = fund["run"](datetime(2027, 1, 6, 15, 0, tzinfo=timezone.utc))
    assert fund["stop_reviews"] == ["AAPL"]
    assert "last close" in next(ln for ln in out.splitlines() if "VOLV-B.ST" in ln)


def test_stale_quote_reason_fails_open_on_what_it_cannot_read():
    at = datetime(2026, 12, 22, 9, 30, tzinfo=timezone.utc)
    today = pd.Timestamp("2026-12-22", tz=STOCKHOLM)
    assert stale_quote_reason("VOLV-B.ST", "OMXS", today, at) is None
    assert stale_quote_reason("X.ZZ", "", today, at) is None                    # unknown market, today's bar
    assert "last close 2026-12-21" in stale_quote_reason(
        "X.ZZ", "", pd.Timestamp("2026-12-21", tz=STOCKHOLM), at)               # judged on the date alone
    assert stale_quote_reason("VOLV-B.ST", "OMXS", "not a date", at) is None
    # After the close on the same day the market is shut: nothing can be placed until it reopens.
    assert stale_quote_reason("VOLV-B.ST", "OMXS", today,
                              datetime(2026, 12, 22, 17, 0, tzinfo=timezone.utc)) == "XSTO is closed"
