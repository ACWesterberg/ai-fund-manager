"""The rules-only paper book: selection, trade arithmetic, and a book that never calls a model."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from fundmgr import paper
from fundmgr.config import UniverseTicker
from fundmgr.data.fscore import FScore
from fundmgr.engine import rules_book
from fundmgr.engine.rules_book import Pick, Rule, Selection
from fundmgr.state.store import Store

TODAY = datetime.now(timezone.utc).date()
DAYS = 300


def _ticker(symbol: str, name: str | None = None, isin: str = "") -> UniverseTicker:
    return UniverseTicker(name or symbol, symbol, isin, "SE", "OMXS", "Tech", True)


def _save(store, symbol: str, daily_gain: float, volume: float = 1_000_000.0) -> None:
    """300 daily closes ending today, compounding at `daily_gain`."""
    rows = []
    for i in range(DAYS):
        close = 100 * (1 + daily_gain) ** i
        rows.append({"date": (TODAY - timedelta(days=DAYS - 1 - i)).isoformat(), "open": close,
                     "high": close, "low": close, "close": close, "volume": volume})
    store.save_prices(symbol, rows)


def _f(score: int, known: int = 9) -> FScore:
    return FScore(score=score, known=known, tests={}, year_end="2025-12-31",
                  prior_year_end="2024-12-31")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "fund.db")
    s.initialise(1_000_000)
    return s


def _select(store, tickers, scores=None, caps=None, rule=Rule(size=2), **kwargs):
    scores = scores or {}
    caps = caps if caps is not None else {t.yahoo_ticker: 5000.0 for t in tickers}
    return rules_book.select(store, tickers, rule, caps,
                             score=lambda tk, day: scores.get(tk, _f(7)),
                             fx=lambda currency: 1.0, **kwargs)


# ── Selection ─────────────────────────────────────────────────────────────────

def test_the_strongest_momentum_names_are_picked_in_order(store):
    tickers = [_ticker("SLOW.ST"), _ticker("FAST.ST"), _ticker("MID.ST")]
    for t, gain in zip(tickers, (0.0005, 0.003, 0.001)):
        _save(store, t.yahoo_ticker, gain)
    selection = _select(store, tickers)
    assert [p.ticker for p in selection.picks] == ["FAST.ST", "MID.ST"]
    assert selection.rankable == 3
    assert "F-score 7/9" in selection.picks[0].reason


def test_size_turnover_and_fscore_each_keep_a_name_out(store):
    tickers = [_ticker(s) for s in ("SMALL.ST", "THIN.ST", "WEAK.ST", "BANK.ST", "NOSTMT.ST",
                                    "GOOD.ST", "ALSO.ST")]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0004,
              volume=10.0 if t.yahoo_ticker == "THIN.ST" else 1_000_000.0)
    caps = {t.yahoo_ticker: 5000.0 for t in tickers} | {"SMALL.ST": 800.0}
    scores = {"WEAK.ST": _f(4), "BANK.ST": _f(4, known=7), "NOSTMT.ST": None}
    selection = rules_book.select(
        store, tickers, Rule(size=2), caps, fx=lambda c: 1.0,
        score=lambda tk, day: scores[tk] if tk in scores else _f(6))
    # 4 of 7 answered tests is above five ninths, so the bank passes on its share.
    assert [p.ticker for p in selection.picks] == ["BANK.ST", "GOOD.ST"]
    assert selection.dropped == ["WEAK.ST: F-score 4/9", "NOSTMT.ST: no usable F-score"]


def test_a_name_without_statements_or_with_too_few_tests_is_passed_over(store):
    tickers = [_ticker(s) for s in ("NONE.ST", "FEW.ST", "OK.ST", "OK2.ST")]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0004)
    scores = {"NONE.ST": None, "FEW.ST": _f(5, known=5)}
    selection = rules_book.select(
        store, tickers, Rule(size=2), {t.yahoo_ticker: 5000.0 for t in tickers},
        fx=lambda c: 1.0, score=lambda tk, day: scores[tk] if tk in scores else _f(6))
    assert [p.ticker for p in selection.picks] == ["OK.ST", "OK2.ST"]
    assert selection.dropped == ["NONE.ST: no usable F-score", "FEW.ST: no usable F-score (5/5)"]


def test_a_second_listing_is_not_a_second_position(store):
    # NOKIA-SEK.ST has no ISIN in universe.csv; NOKIA.HE and NOKIA.ST share one.
    tickers = [_ticker("NOKIA.HE", "Nokia Oyj", "FI0009000681"), _ticker("NOKIA-SEK.ST", "Nokia"),
               _ticker("NOKIA.ST", "Nokia Oyj", "FI0009000681"), _ticker("OTHER.ST")]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0004)
    selection = _select(store, tickers)
    assert [p.ticker for p in selection.picks] == ["NOKIA.HE", "OTHER.ST"]
    assert len(selection.dropped) == 2


def test_a_name_with_no_market_cap_is_counted_not_guessed(store):
    tickers = [_ticker("A.ST"), _ticker("B.ST"), _ticker("C.ST")]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0004)
    selection = _select(store, tickers, caps={"B.ST": 5000.0, "C.ST": 5000.0})
    assert [p.ticker for p in selection.picks] == ["B.ST", "C.ST"]
    assert selection.unsized == 1


# ── Trade arithmetic ──────────────────────────────────────────────────────────

def test_leavers_are_sold_stayers_kept_and_cash_split_across_joiners():
    positions = {"STAY": 100.0, "GONE": 100.0}
    prices = {"STAY": 100.0, "GONE": 100.0, "NEW1": 50.0, "NEW2": 20.0}
    trades = rules_book.plan_trades(positions, prices, cash=0.0,
                                    picks=["STAY", "NEW1", "NEW2"], size=3)
    assert [(t["ticker"], t["side"]) for t in trades] == [
        ("GONE", "sell"), ("NEW1", "buy"), ("NEW2", "buy")]
    assert trades[0]["shares"] == 100.0
    spent = sum(t["shares"] * t["price_sek"] + rules_book._fees.calc(t["shares"] * t["price_sek"])
                for t in trades if t["side"] == "buy")
    proceeds = 100 * 100.0 - rules_book._fees.calc(100 * 100.0)
    assert spent <= proceeds and spent == pytest.approx(proceeds, abs=1.0)


def test_a_stayer_is_trimmed_only_past_one_and_a_half_times_its_share():
    prices = {"BIG": 100.0, "OK": 100.0, "NEW": 100.0}
    trades = rules_book.plan_trades({"BIG": 200.0, "OK": 140.0}, prices, cash=0.0,
                                    picks=["BIG", "OK", "NEW"], size=3)
    # NAV 34,000, equal share 11,333: BIG (20,000) is past 1.5×, OK (14,000) is not.
    assert [(t["ticker"], t["side"]) for t in trades] == [("BIG", "sell"), ("NEW", "buy")]
    assert trades[0]["shares"] == pytest.approx((20_000 - 34_000 / 3) / 100, abs=1e-3)


def test_an_unchanged_list_trades_nothing():
    assert rules_book.plan_trades({"A": 10.0, "B": 10.0}, {"A": 100.0, "B": 100.0}, 0.0,
                                  ["A", "B"], 2) == []


# ── The book on the paper engine ──────────────────────────────────────────────

PRICES = {"AAA.ST": 100.0, "BBB.ST": 50.0, "CCC.ST": 20.0, "DDD.ST": 10.0}
UNIVERSE = [_ticker(t) for t in PRICES]


@pytest.fixture
def market(tmp_path, monkeypatch):
    import fundmgr.data.benchmark as benchmark
    import fundmgr.data.fx as fx
    import fundmgr.data.market_hours as market_hours
    import fundmgr.data.quotes as quotes

    live = dict(PRICES)
    monkeypatch.setattr(paper, "PAPER_DIR", tmp_path / "paper")
    monkeypatch.setattr(quotes, "live_prices", lambda tickers: {t: live.get(t) for t in tickers})
    monkeypatch.setattr(fx, "rate_to_sek", lambda cur, store=None: 1.0)
    monkeypatch.setattr(paper, "_search_symbol", lambda name: None)
    monkeypatch.setattr(paper, "detect_currency", lambda ticker: "SEK")
    monkeypatch.setattr(market_hours, "is_exchange_open", lambda code, when=None: True)

    def bench(store, symbol="^OMXSPI", **kwargs):
        store.save_benchmark([{"date": TODAY.isoformat(), "close": 100.0}])
        return True

    def history(store, tickers, lookback_days=40):
        for t in tickers:
            if live.get(t):
                store.save_prices(t, [{"date": TODAY.isoformat(), "open": live[t], "high": live[t],
                                       "low": live[t], "close": live[t], "volume": 1000}])

    monkeypatch.setattr(benchmark, "fetch_and_cache_benchmark", bench)
    monkeypatch.setattr(paper, "_cache_price_history", history)
    return live


def _selection(*tickers: str) -> Selection:
    return Selection(day=TODAY.isoformat(),
                     picks=[Pick(t, t, 50.0, 5000.0, "6/9") for t in tickers])


def _open(rule=Rule(size=2)):
    rules_book.create(_selection("AAA.ST", "BBB.ST"), rule, 100_000, "^OMXSPI")
    return paper.open_portfolio(rules_book.slug())[1]


def test_the_book_opens_at_equal_weight_and_remembers_its_rule(market):
    book = _open(Rule(size=2, min_cap_msek=500.0))
    held = {p.ticker: p.shares * PRICES[p.ticker] for p in book.get_positions()}
    assert held == {"AAA.ST": pytest.approx(49_950, abs=60), "BBB.ST": pytest.approx(49_950, abs=60)}
    assert rules_book.book_rule(book) == Rule(size=2, min_cap_msek=500.0)
    assert rules_book.due(book) is False
    assert rules_book.due(book, TODAY + timedelta(days=rules_book.REBALANCE_DAYS)) is True
    assert paper.open_portfolio(rules_book.slug())[0]["kind"] == "paper"     # listed on /paper


def test_a_short_list_opens_nothing(market):
    with pytest.raises(ValueError, match="Only 1 of 2"):
        rules_book.create(_selection("AAA.ST"), Rule(size=2), 100_000, "^OMXSPI")
    assert not rules_book.exists()


def test_a_pick_with_no_price_does_not_leave_a_nine_name_book(market):
    market["BBB.ST"] = None
    with pytest.raises(ValueError, match="Not every pick could be priced"):
        rules_book.create(_selection("AAA.ST", "BBB.ST"), Rule(size=2), 100_000, "^OMXSPI")
    assert not rules_book.exists()


def test_a_rebalance_swaps_the_leaver_for_the_joiner(market):
    _open()
    log = rules_book.rebalance(_selection("AAA.ST", "CCC.ST"), UNIVERSE)
    book = paper.open_portfolio(rules_book.slug())[1]
    assert {p.ticker for p in book.get_positions()} == {"AAA.ST", "CCC.ST"}
    assert book.get_cash() == pytest.approx(0, abs=5)
    assert [line.split()[0] for line in log] == ["SELL", "BUY"]
    state = json.loads(book.get_meta("paper_rules"))
    assert [p["ticker"] for p in state["picks"]] == ["AAA.ST", "CCC.ST"]
    assert json.loads(book.get_meta("paper_target_weights")) == {"AAA.ST": 50.0, "CCC.ST": 50.0}


def test_a_dry_run_shows_the_trades_and_books_none(market):
    _open()
    log = rules_book.rebalance(_selection("AAA.ST", "CCC.ST"), UNIVERSE, dry_run=True)
    assert log[0].startswith("Dry run") and len(log) == 3
    book = paper.open_portfolio(rules_book.slug())[1]
    assert {p.ticker for p in book.get_positions()} == {"AAA.ST", "BBB.ST"}


def test_nothing_is_booked_into_a_shut_venue_or_without_a_price(market, monkeypatch):
    import fundmgr.data.market_hours as market_hours
    _open()
    monkeypatch.setattr(market_hours, "is_exchange_open", lambda code, when=None: False)
    assert "venue is shut" in rules_book.rebalance(_selection("AAA.ST", "CCC.ST"), UNIVERSE)[0]
    monkeypatch.setattr(market_hours, "is_exchange_open", lambda code, when=None: True)
    market["CCC.ST"] = None
    assert "no live SEK price for CCC.ST" in rules_book.rebalance(
        _selection("AAA.ST", "CCC.ST"), UNIVERSE)[0]
    book = paper.open_portfolio(rules_book.slug())[1]
    assert {p.ticker for p in book.get_positions()} == {"AAA.ST", "BBB.ST"}


def test_a_short_list_leaves_the_book_alone(market):
    _open()
    assert "left as it is" in rules_book.rebalance(_selection("AAA.ST"), UNIVERSE)[0]


def test_the_daily_tracker_marks_it_and_calls_no_model(market, monkeypatch):
    import fundmgr.engine.thesis_check as thesis_check
    _open()

    def boom(*a, **k):
        raise AssertionError("a rules-only book must not reach a model or a watch")

    monkeypatch.setattr(thesis_check, "verify_theses", boom)
    for watch in ("check_kill_criteria", "check_capex_kill", "check_earnings_calendar",
                  "check_weight_drift"):
        monkeypatch.setattr(paper, watch, boom)
    log = paper.track_portfolio(rules_book.slug())
    assert any(line.startswith("NAV ") for line in log)
    assert "Rules-only book" in log[-1]


# ── A throttled Yahoo must not choose the book ────────────────────────────────

def test_missing_statements_across_the_board_stop_the_selection(store):
    tickers = [_ticker(f"N{n}.ST") for n in range(12)]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0002)
    answered = {"N8.ST", "N9.ST"}                     # only the weakest two got through
    selection = rules_book.select(
        store, tickers, Rule(size=2), {t.yahoo_ticker: 5000.0 for t in tickers},
        fx=lambda c: 1.0, score=lambda tk, day: _f(7) if tk in answered else None)
    assert selection.picks == [] and selection.unscored == rules_book.MAX_UNSCORED + 1
    assert "throttling" in selection.problems()[0]


def test_a_few_names_without_statements_are_just_passed_over(store):
    tickers = [_ticker(f"N{n}.ST") for n in range(6)]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0002)
    selection = rules_book.select(
        store, tickers, Rule(size=2), {t.yahoo_ticker: 5000.0 for t in tickers},
        fx=lambda c: 1.0, score=lambda tk, day: None if tk in {"N0.ST", "N1.ST"} else _f(7))
    assert [p.ticker for p in selection.picks] == ["N2.ST", "N3.ST"]
    assert selection.problems() == []


def test_a_half_empty_market_cap_cache_stops_the_selection(store):
    tickers = [_ticker(f"N{n}.ST") for n in range(8)]
    for n, t in enumerate(tickers):
        _save(store, t.yahoo_ticker, 0.004 - n * 0.0002)
    selection = _select(store, tickers, caps={"N6.ST": 5000.0, "N7.ST": 5000.0})
    assert selection.unsized == 6 and "no market cap" in selection.problems()[0]


def test_an_untrustworthy_selection_books_nothing(market):
    bad = _selection("AAA.ST", "BBB.ST")
    bad.unscored = rules_book.MAX_UNSCORED + 1
    with pytest.raises(ValueError, match="Not opened"):
        rules_book.create(bad, Rule(size=2), 100_000, "^OMXSPI")
    assert not rules_book.exists()
    _open()
    bad = _selection("AAA.ST", "CCC.ST")
    bad.rankable, bad.unsized = 100, 60
    assert rules_book.rebalance(bad, UNIVERSE)[0].startswith("Not rebalanced")
    book = paper.open_portfolio(rules_book.slug())[1]
    assert {p.ticker for p in book.get_positions()} == {"AAA.ST", "BBB.ST"}
