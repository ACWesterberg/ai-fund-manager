"""The free study that replays the screener's ranking against 3/6/12-month momentum."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from fundmgr.config import AppConfig, UniverseTicker
from fundmgr.engine import momentum_study
from fundmgr.engine.report_events import _Bench
from fundmgr.state.store import Store

START = date(2025, 1, 1)
DAYS = 460
# Climbers gain on nine days in ten: enough of a trend for RSI to sit above 75,
# with the down days RSI needs to exist at all.
CLIMB = [100.0]
for _day in range(1, DAYS):
    CLIMB.append(CLIMB[-1] * (0.995 if _day % 10 == 0 else 1.003))


def _series(closes: list[float]) -> list[dict]:
    return [{"date": (START + timedelta(days=i)).isoformat(), "open": c, "high": c, "low": c,
             "close": c, "volume": 1000.0} for i, c in enumerate(closes)]


def _ticker(symbol: str) -> UniverseTicker:
    return UniverseTicker(symbol, symbol, "", "SE", "OMXS", "Tech", True)


@pytest.fixture
def market(tmp_path, monkeypatch):
    """Three steady climbers among nine flat names, against a flat index.

    The climbers lead on 12-month momentum; the screener marks them down as
    overbought (RSI above 75), so the two top-3 lists share nobody.
    """
    store = Store(tmp_path / "f.db")
    tickers = []
    for n in range(3):
        tickers.append(_ticker(f"UP{n}.ST"))
        store.save_prices(f"UP{n}.ST", _series(CLIMB))
    for n in range(9):
        tickers.append(_ticker(f"FLAT{n}.ST"))
        store.save_prices(f"FLAT{n}.ST", _series([100.0] * DAYS))
    bench = _Bench([{"date": (START + timedelta(days=i)).isoformat(), "close": 1000.0}
                    for i in range(DAYS)])
    monkeypatch.setattr(momentum_study, "_ensure_benchmark", lambda *a, **k: bench)
    return store, tickers


def _run(market, **kwargs):
    store, tickers = market
    return momentum_study.run_study(store, AppConfig(), tickers, top=3, fetch=False,
                                    echo=lambda m: None, **kwargs)


def test_momentum_is_the_mean_of_three_six_and_twelve_months():
    closes = [100.0] * 253
    closes[252], closes[252 - 63], closes[252 - 126], closes[0] = 120.0, 100.0, 80.0, 60.0
    assert momentum_study.composite_momentum(closes, 252) == pytest.approx((20 + 50 + 100) / 3)
    assert momentum_study.composite_momentum(closes, 251) is None      # under 12 months


def test_month_ends_leave_out_the_month_still_running():
    dates = ["2026-01-29", "2026-01-30", "2026-02-02", "2026-02-27", "2026-03-02", "2026-03-03"]
    assert momentum_study.month_ends(dates) == ["2026-01-30", "2026-02-27"]


def test_each_month_end_scores_both_lists_against_the_index(market):
    result = _run(market)
    assert result["dates"] and result["dates"][0] >= "2025-09-30"      # 252 sessions in
    assert result["overlap"] == 0.0
    scored = [(date.fromisoformat(d) - START).days for d in result["dates"]]
    gains = [(CLIMB[i + 20] / CLIMB[i] - 1) * 100 for i in scored if i + 20 < DAYS]
    assert result["rows"]["momentum"][20] == pytest.approx(gains, abs=1e-3)
    assert result["rows"]["screener"][20] == pytest.approx([0.0] * len(gains))
    assert result["spreads"]["momentum − screener"][20] == pytest.approx(gains, abs=1e-3)
    assert result["spreads"]["screener − every name"][20] == pytest.approx(
        [-g * 3 / 12 for g in gains], abs=1e-3)
    # The last month ends have no quarter ahead of them yet.
    assert 0 < len(result["rows"]["momentum"][63]) < len(result["rows"]["momentum"][20])
    text = momentum_study.format_study(result)
    assert "momentum − screener" in text and "screener top 3" in text


def test_a_ranking_reads_nothing_after_its_date(market):
    store, _ = market
    series = store.get_prices("UP0.ST")
    i = 300
    crashed = series[:i + 1] + [{**r, "close": 1.0, "high": 1.0} for r in series[i + 1:]]
    whole, cut = momentum_study._Name(crashed), momentum_study._Name(series[:i + 1])
    assert whole.screener_score(i) == cut.screener_score(i)
    assert (momentum_study.composite_momentum(whole.closes, i)
            == momentum_study.composite_momentum(cut.closes, i))


def test_a_name_that_stopped_trading_is_not_ranked(market):
    store, _ = market
    name = momentum_study._Name(store.get_prices("UP0.ST")[:300])
    last = START + timedelta(days=299)
    assert name.index_at((last + timedelta(days=7)).isoformat()) == 299
    assert name.index_at((last + timedelta(days=8)).isoformat()) is None


def test_the_size_floor_uses_the_caps_it_is_given(market):
    _, tickers = market
    caps = {t.yahoo_ticker: 5000.0 for t in tickers if t.yahoo_ticker != "UP0.ST"}
    result = _run(market, min_cap_msek=2000.0, caps=caps)
    assert result["dropped_for_size"] == 1 and result["covered"] == 11
    assert "dropped 1 names" in momentum_study.format_study(result)


def test_too_few_names_says_so_instead_of_reporting_nothing(market):
    store, tickers = market
    result = momentum_study.run_study(store, AppConfig(), tickers[:4], top=3, fetch=False,
                                      echo=lambda m: None)
    assert result["dates"] == []
    assert "No month end had 9 rankable names" in momentum_study.format_study(result)


def test_an_unadjusted_split_is_a_break_not_a_return(market):
    store, tickers = market
    closes = [0.002] * 300 + [30.0] * (DAYS - 300)                     # ATANA.ST, Nov 2026
    store.save_prices("SPLIT.ST", _series(closes))
    name = momentum_study._Name(store.get_prices("SPLIT.ST"))
    assert name.breaks == [300]
    assert name.clean(299, 300) is False and name.clean(300, 400) is True
    result = _run((store, [*tickers, _ticker("SPLIT.ST")]))
    assert result["broken"] == 1
    # Never in the momentum list on its 15,000× "gain", nor in anyone's forward return.
    assert max(result["rows"]["momentum"][20]) < 10
    assert max(result["rows"]["all"][20]) < 10
