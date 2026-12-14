"""The rules_shortlist shadow arm: the same run, shown a formula's candidates instead."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from fundmgr import cli as commands
from fundmgr.config import AppConfig, ShadowConfig, UniverseTicker
from fundmgr.data.fscore import FScore
from fundmgr.data.prices import TickerFeatures
from fundmgr.engine import experiments as ex, forward as fw, prompt as pr, shortlist
from fundmgr.engine.client import LLMError
from fundmgr.engine.prompt import build_prompt, snapshot_to_dict
from fundmgr.engine.schema import Action, DecisionRun
from fundmgr.state.models import PortfolioSnapshot
from fundmgr.state.store import Store

TODAY = datetime.now(timezone.utc).date()


def _row(symbol: str, name: str | None = None, exchange: str = "OMXS") -> UniverseTicker:
    return UniverseTicker(name or symbol, symbol, "", "SE", exchange, "Tech", True)


def _feat(symbol: str, cap: float | None = 5000.0, age: int = 0) -> TickerFeatures:
    return TickerFeatures(symbol, symbol, 100.0, TODAY.isoformat(), age, market_cap_msek=cap,
                          sector="Tech")


def _save(store, symbol: str, daily_gain: float, volume: float = 1_000_000.0, days: int = 300):
    rows = []
    for i in range(days):
        close = 100 * (1 + daily_gain) ** i
        rows.append({"date": (TODAY - timedelta(days=days - 1 - i)).isoformat(), "open": close,
                     "high": close, "low": close, "close": close, "volume": volume})
    store.save_prices(symbol, rows)


def _f(score: int, known: int = 9) -> FScore:
    return FScore(score=score, known=known, tests={}, year_end="2025-12-31",
                  prior_year_end="2024-12-31")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "fund.db")
    s.initialise(100_000)
    return s


# ── Building the list ─────────────────────────────────────────────────────────

def test_candidates_are_the_momentum_leaders_and_the_held_name_keeps_its_place(store):
    universe = [_row(s) for s in ("HELD.ST", "FAST.ST", "MID.ST", "SLOW.ST")]
    for row, gain in zip(universe, (-0.001, 0.003, 0.002, 0.001)):
        _save(store, row.yahoo_ticker, gain)
    features = {r.yahoo_ticker: _feat(r.yahoo_ticker) for r in universe}
    result = shortlist.build(features, store, universe, {"HELD.ST"}, top_n=3, fx=lambda c: 1.0)
    assert result.always == ["HELD.ST"] and result.ranked == ["FAST.ST", "MID.ST"]
    assert result.tickers == ["HELD.ST", "FAST.ST", "MID.ST"]         # three in all, not 3 + held
    assert result.momentum["FAST.ST"] > result.momentum["MID.ST"] > 0 > result.momentum["HELD.ST"]


def test_names_the_rule_or_the_frozen_case_cannot_use_are_left_out(store):
    universe = [_row("SMALL.ST"), _row("NOCAP.ST"), _row("STALE.ST"), _row("THIN.ST"),
                _row("YOUNG.ST"), _row("SPLIT.ST"), _row("ODD.ST", exchange="NOWHERE"),
                _row("NOKIA.HE", "Nokia Oyj"), _row("NOKIA-SEK.ST", "Nokia"), _row("GOOD.ST")]
    for n, row in enumerate(universe):
        _save(store, row.yahoo_ticker, 0.004 - n * 0.0002,
              volume=10.0 if row.yahoo_ticker == "THIN.ST" else 1_000_000.0,
              days=120 if row.yahoo_ticker == "YOUNG.ST" else 300)
    split = store.get_prices("SPLIT.ST")
    store.save_prices("SPLIT.ST", [{**r, "close": r["close"] * 100} for r in split[-20:]])
    features = {r.yahoo_ticker: _feat(r.yahoo_ticker) for r in universe}
    features["SMALL.ST"].market_cap_msek = 300.0
    features["NOCAP.ST"].market_cap_msek = None
    features["STALE.ST"].data_age_trading_days = 9
    result = shortlist.build(features, store, universe, set(), top_n=10, fx=lambda c: 1.0)
    # One Nokia listing, and nothing small, unsized, stale, thin, young, broken or unplaceable.
    assert result.ranked == ["NOKIA.HE", "GOOD.ST"]


def test_a_candidate_without_an_fx_rate_is_not_ranked(store):
    universe = [_row("A.ST"), _row("B.ST")]
    for row in universe:
        _save(store, row.yahoo_ticker, 0.002)
    features = {r.yahoo_ticker: _feat(r.yahoo_ticker) for r in universe}
    features["A.ST"].currency = "EUR"
    result = shortlist.build(features, store, universe, set(), 10,
                             fx=lambda c: None if c == "EUR" else 1.0)
    assert result.ranked == ["B.ST"]


# ── F-scores: cached for a month, and never waited on ─────────────────────────

def test_scores_are_fetched_once_and_then_read_from_the_cache(store):
    asked = []

    def score(ticker):
        asked.append(ticker)
        return _f(6) if ticker == "A.ST" else None

    first = shortlist.Shortlist(always=[], ranked=["A.ST", "B.ST"])
    assert shortlist.attach_fscores(first, store, score=score) == 1
    assert first.fscores == {"A.ST": "6/9"}
    second = shortlist.Shortlist(always=[], ranked=["A.ST", "B.ST"])
    assert shortlist.attach_fscores(second, store, score=score) == 0
    assert second.fscores == {"A.ST": "6/9"}
    assert asked == ["A.ST", "B.ST", "B.ST"]            # the miss is asked again, the hit is not
    assert "F-score 6/9" in second.annotations()["A.ST"]
    assert "F-score n/a" in second.annotations()["B.ST"]


def test_a_stale_cache_entry_is_fetched_again(store):
    old = (datetime.now(timezone.utc) - timedelta(days=shortlist.FSCORE_TTL_DAYS + 1)).isoformat()
    store.set_meta(shortlist.FSCORE_CACHE_KEY, json.dumps({"A.ST": {"label": "2/9", "at": old}}))
    result = shortlist.Shortlist(always=[], ranked=["A.ST"])
    assert shortlist.attach_fscores(result, store, score=lambda t: _f(7)) == 1
    assert result.fscores == {"A.ST": "7/9"}


def test_a_throttled_yahoo_is_not_asked_seventy_five_times(store):
    asked = []
    result = shortlist.Shortlist(always=[], ranked=[f"N{n}.ST" for n in range(30)])
    shortlist.attach_fscores(result, store, score=lambda t: asked.append(t))
    assert len(asked) == shortlist.MAX_MISSES_IN_A_ROW and result.fscores == {}


def test_the_fetch_stops_at_its_time_budget(store, monkeypatch):
    clock = iter(range(0, 10_000, 50))
    monkeypatch.setattr(shortlist.time, "monotonic", lambda: next(clock))
    asked = []
    result = shortlist.Shortlist(always=[], ranked=[f"N{n}.ST" for n in range(30)])
    shortlist.attach_fscores(result, store, score=lambda t: asked.append(t) or _f(5),
                             budget_seconds=120)
    assert len(asked) == 2                              # asked at 50s and 100s, over budget at 150s


def test_a_score_that_raises_is_a_miss_not_a_crash(store):
    def score(ticker):
        raise RuntimeError("yahoo")

    result = shortlist.Shortlist(always=[], ranked=["A.ST"])
    assert shortlist.attach_fscores(result, store, score=score) == 0


# ── The block the shadow arm is shown ─────────────────────────────────────────

def test_the_alternative_block_is_in_rank_order_with_each_names_figures():
    features = {t: _feat(t) for t in ("HELD.ST", "AAA.ST", "ZZZ.ST")}
    chosen = shortlist.Shortlist(always=["HELD.ST"], ranked=["ZZZ.ST", "AAA.ST"],
                                 momentum={"ZZZ.ST": 131.4, "AAA.ST": 62.0},
                                 fscores={"ZZZ.ST": "6/9"})
    block = pr.alternative_universe_block(AppConfig(), features, {"HELD.ST"}, chosen.ranked,
                                          chosen.selection_note(), chosen.annotations())
    assert block.index("HELD.ST") < block.index("ZZZ.ST") < block.index("AAA.ST")
    assert "top 2 by the mean of their 3, 6 and 12 month returns" in block
    assert "Momentum 3/6/12m +131% · F-score 6/9" in block
    assert "Momentum 3/6/12m +62% · F-score n/a" in block
    assert "signal score" not in block


def test_the_weekly_prompt_is_unchanged_by_the_new_arguments():
    features = {t: _feat(t) for t in ("HELD.ST", "AAA.ST")}
    assert pr._features_block(features, {"HELD.ST"}) == pr._features_block(
        features, {"HELD.ST"}, order=None, selection_note="", annotations=None)
    assert "top 1 candidates by signal score" in pr._features_block(features, {"HELD.ST"})


# ── The shadow pair ───────────────────────────────────────────────────────────

class Clock(datetime):
    current = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.current if tz else cls.current.replace(tzinfo=None)

    @classmethod
    def utcnow(cls):
        return cls.current.replace(tzinfo=None)


def _case_features(*tickers: str) -> dict[str, TickerFeatures]:
    return {t: TickerFeatures(t, t, 100, "2026-01-02", 0, sector="Technology") for t in tickers}


def _snapshot(cfg, store, with_alternative: bool = True, same: bool = False) -> dict:
    snap = PortfolioSnapshot([], 100000, timestamp=Clock.current)
    shown = _case_features("A", "B")
    system, user, fields = build_prompt(cfg, snap, shown, store, "weekly-1")
    alt = _case_features("B", "C")
    block = fields["universe"] if same else pr.alternative_universe_block(
        cfg, alt, set(), ["C", "B"], "top 2 by momentum", {"C": "Momentum 3/6/12m +90% · F-score 7/9"})
    from dataclasses import asdict
    snapshot = json.loads(snapshot_to_dict(
        snap, system, user, fields, cfg, features=shown,
        alternatives={shortlist.VARIANT: {"universe": block, "tickers": ["C", "B"],
                                          "features": {"C": asdict(alt["C"])}}}
        if with_alternative else None))
    return ex.variant_snapshot(snapshot, shortlist.VARIANT)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    for module in (fw, ex, pr):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(fw, "_session", lambda mic, day: day.weekday() < 5)
    cfg = AppConfig(db_path=tmp_path / "test.db", mandate_path=tmp_path / "mandate.md")
    cfg.mandate_path.write_text("Allocate sensibly")
    cfg.optimizer.compiled_dir = tmp_path / "compiled"
    cfg.llm.n_samples = 1
    cfg.evaluation_horizon_days = 2
    store = Store(cfg.db_path)
    Clock.current = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    variant, _ = fw.create_variant(cfg, shortlist.VARIANT)
    Clock.current = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
    cfg.shadow = ShadowConfig(None, "SEK", "XSTO", variants=[shortlist.VARIANT])
    tickers = [SimpleNamespace(yahoo_ticker=t, exchange="OMXS") for t in "ABC"]
    calls = []

    def model(system, user, cfg_):
        calls.append(user)
        run = DecisionRun(run_id="test", market_summary="Test", cash_target_pct=90,
            actions=[Action(ticker="C", side="buy", target_weight_pct=10,
                            sek_estimate=10000, confidence=.9, thesis="Test")])
        return run, run.model_dump_json(), {}, {"requested": 1, "succeeded": 1, "failed": 0}
    monkeypatch.setattr(ex, "call_llm_consensus", model)
    return cfg, store, variant, tickers, calls


def _production():
    run = DecisionRun(run_id="weekly-1", market_summary="Traded", cash_target_pct=90,
        actions=[Action(ticker="A", side="buy", target_weight_pct=10, sek_estimate=10000,
                        confidence=.9, thesis="Traded")])
    return {"decision": run, "response": run.model_dump_json(), "votes": {},
            "sampling": {"requested": 1, "succeeded": 1, "failed": 0}}


def test_the_shadow_arm_sees_the_other_list_and_nothing_else_changes(pair):
    cfg, store, variant, _, _ = pair
    snapshot = _snapshot(cfg, store)
    case = ex.load_case(snapshot)
    system, user = ex.candidate_prompt(case, snapshot, json.loads(variant.read_text()))
    assert system == case.system
    shown, other = snapshot["fields"]["universe"], snapshot["alternatives"][shortlist.VARIANT]["universe"]
    assert shown in case.user and other not in case.user
    assert other in user and shown not in user
    assert user.replace(other, shown) == case.user       # the universe block is the only difference


def test_the_pair_scores_a_buy_only_the_shadow_arm_was_shown(pair):
    cfg, store, variant, tickers, calls = pair
    directory = fw.record_forward(cfg, _snapshot(cfg, store), "weekly-1", tickers,
                                  candidate_path=str(variant), incumbent=_production())
    result = json.loads((directory / "comparison.json").read_text())
    arms = result["arms"]
    assert arms["incumbent"]["status"] == arms["candidate"]["status"] == "ready"
    assert arms["incumbent"]["source"] == "production_run" and len(calls) == 1
    assert [a["ticker"] for a in arms["candidate"]["approved"]] == ["C"]
    assert [a["ticker"] for a in arms["incumbent"]["approved"]] == ["A"]
    assert "Momentum 3/6/12m +90% · F-score 7/9" in calls[0]
    assert set(result["case"]["features"]) == {"A", "B", "C"}


def test_only_the_shortlist_pair_is_priced_on_the_wider_case(pair):
    cfg, store, _, _, _ = pair
    widened = _snapshot(cfg, store)
    base = json.loads(json.dumps(widened))
    base["evaluation_case"]["features"].pop("C")
    assert set(ex.variant_snapshot(base, shortlist.VARIANT)["evaluation_case"]["features"]) == {"A", "B", "C"}
    assert ex.variant_snapshot(base, "no_lessons") is base           # other pairs: the run's own case
    assert set(base["evaluation_case"]["features"]) == {"A", "B"}     # and the original is not edited


def test_a_run_that_recorded_no_shortlist_pays_for_nothing(pair):
    cfg, store, variant, tickers, calls = pair
    with pytest.raises(ValueError, match="no rules shortlist"):
        fw.record_forward(cfg, _snapshot(cfg, store, with_alternative=False), "weekly-1", tickers,
                          candidate_path=str(variant), incumbent=_production())
    assert not calls and not fw.experiment_root(cfg).exists()


def test_two_identical_lists_are_not_paid_for_twice(pair):
    cfg, store, variant, tickers, calls = pair
    with pytest.raises(ValueError, match="arms would match"):
        fw.record_forward(cfg, _snapshot(cfg, store, same=True), "weekly-1", tickers,
                          candidate_path=str(variant), incumbent=_production())
    assert not calls


# ── Inside the weekly run ─────────────────────────────────────────────────────

HEADER = "name,yahoo_ticker,isin,country,exchange,sector,enabled\n"
NAMES = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")


@pytest.fixture
def weekly(tmp_path, monkeypatch):
    path = tmp_path / "universe.csv"
    path.write_text(HEADER + "".join(f"{n},{n}.ST,,SE,OMXS,Tech,true\n" for n in NAMES))
    cfg = AppConfig(name="Test Nordic", fx_to_sek=True, db_path=tmp_path / "fund.db",
                    universe_path=path, mandate_path=tmp_path / "mandate.md")
    cfg.mandate_path.write_text("Allocate sensibly")
    cfg.screener.top_n = 3
    cfg.shadow = ShadowConfig(None, "SEK", "XSTO", variants=[shortlist.VARIANT])
    store = Store(cfg.db_path)
    store.initialise(100000)
    for n, name in enumerate(NAMES):
        _save(store, f"{name}.ST", 0.0005 * (n + 1))        # FFF has the strongest momentum
    seen: dict = {"snapshot": None}

    def features(tickers, *_a):
        return {t.yahoo_ticker: _feat(t.yahoo_ticker) for t in tickers}

    def model(system, user, cfg_):
        raise LLMError("stopped by the test")

    real_snapshot = commands.snapshot_to_dict

    monkeypatch.setattr(commands, "_get_store", lambda cfg_=None: (cfg, store))
    monkeypatch.setattr(commands, "fetch_and_cache_prices",
                        lambda tickers, *_a: {t.yahoo_ticker: True for t in tickers})
    monkeypatch.setattr(commands, "fetch_and_cache_benchmark", lambda *_a, **_k: True)
    monkeypatch.setattr(commands, "build_all_features", features)
    monkeypatch.setattr(commands, "apply_to_features", lambda *_a: None)
    monkeypatch.setattr(commands, "attach_sentiment_to_features", lambda *_a, **_k: None)
    monkeypatch.setattr(commands, "call_llm_consensus", model)
    monkeypatch.setattr("fundmgr.notify.send.send_telegram", lambda text, **_k: True)
    monkeypatch.setattr("fundmgr.data.fx.rate_to_sek", lambda cur, store=None: 1.0)
    monkeypatch.setattr(shortlist.fscore, "fetch", lambda ticker, as_of=None: _f(6))
    monkeypatch.setattr(shortlist, "attach_fscores",
                        lambda chosen, store_, **_k: chosen.fscores.update(
                            {t: "6/9" for t in chosen.tickers}) or len(chosen.tickers))

    def go():
        return CliRunner().invoke(commands.cli, ["run", "--force", "--skip-news",
                                                 "--skip-macro", "--skip-fundamentals"])
    return cfg, store, go, monkeypatch


def test_the_run_builds_and_records_the_shortlist_before_the_model_is_called(weekly):
    cfg, store, go, _ = weekly
    out = go().output
    assert "Rules shortlist (shadow arm): 3 names" in out
    assert "Rules shortlist recorded: 3 with an F-score (3 fetched this run)" in out
    assert "stopped by the test" in out                  # ...and the run went on to the model


def test_a_fund_without_the_variant_builds_nothing(weekly):
    cfg, store, go, monkeypatch = weekly
    cfg.shadow.variants = []
    monkeypatch.setattr(shortlist, "build", lambda *a, **k: pytest.fail("not configured"))
    assert "Rules shortlist" not in go().output


def test_a_broken_shortlist_never_stops_the_run(weekly):
    cfg, store, go, monkeypatch = weekly

    def broken(*a, **k):
        raise RuntimeError("shortlist exploded")

    monkeypatch.setattr(shortlist, "build", broken)
    out = go().output
    assert "Rules shortlist unavailable: shortlist exploded" in out
    assert "stopped by the test" in out


def test_a_saved_run_freezes_the_shortlist_and_every_name_either_arm_saw(weekly):
    cfg, store, go, monkeypatch = weekly

    def model(system, user, cfg_):
        run = DecisionRun(run_id="x", market_summary="Hold", cash_target_pct=100, actions=[])
        return run, run.model_dump_json(), {}, {"requested": cfg_.llm.n_samples,
                                                "succeeded": cfg_.llm.n_samples, "failed": 0}

    monkeypatch.setattr(commands, "call_llm_consensus", model)
    (cfg.db_path.parent / "reports").mkdir()
    result = go()
    assert "Shadow variant rules_shortlist not created yet" in result.output
    snapshot = json.loads(store.get_last_recommendation().prompt_snapshot)
    recorded = snapshot["alternatives"][shortlist.VARIANT]
    assert recorded["tickers"] == ["FFF.ST", "EEE.ST", "DDD.ST"]
    assert "Momentum 3/6/12m" in recorded["universe"] and "F-score 6/9" in recorded["universe"]
    assert recorded["universe"] not in snapshot["user_message"]          # the real prompt never saw it
    shown = set(snapshot["evaluation_case"]["features"])
    assert len(shown) == 3                                               # the screener's own three
    widened = ex.variant_snapshot(snapshot, shortlist.VARIANT)
    assert set(recorded["tickers"]) <= set(widened["evaluation_case"]["features"])
    assert set(widened["evaluation_case"]["features"]) == shown | set(recorded["tickers"])
    ex.load_case(snapshot)                                               # both are valid frozen cases
    ex.load_case(widened)


# ── Warming the F-score cache outside the run ─────────────────────────────────

def test_warming_covers_twice_the_list_from_a_days_old_cache(store, monkeypatch):
    universe = [_row(f"N{n:02d}.ST") for n in range(12)]
    for n, row in enumerate(universe):
        _save(store, row.yahoo_ticker, 0.004 - n * 0.0002)
    store.upsert_position("N11.ST", 10, 100.0)
    cfg = AppConfig(db_path=store.db_path)
    cfg.screener.top_n = 3
    cfg.shadow = ShadowConfig(None, "SEK", "XSTO", variants=[shortlist.VARIANT])

    def features(tickers, store_, cfg_, fetched):
        # Prices last refreshed on Monday: every name is "stale" by the weekend.
        return {t.yahoo_ticker: _feat(t.yahoo_ticker, age=9) for t in tickers}

    monkeypatch.setattr("fundmgr.data.prices.build_all_features", features)
    monkeypatch.setattr("fundmgr.data.fundamentals.apply_to_features", lambda *a, **k: None)
    monkeypatch.setattr("fundmgr.data.fx.rate_to_sek", lambda cur, store=None: 1.0)
    asked = []
    wanted, have, fetched = shortlist.warm(cfg, store, universe,
                                           score=lambda t: asked.append(t) or _f(6))
    assert (wanted, have, fetched) == (6, 6, 6)                 # 2 × top_n, the held name among them
    assert asked[0] == "N11.ST" and asked[1:] == [f"N{n:02d}.ST" for n in range(5)]
    again = shortlist.warm(cfg, store, universe, score=lambda t: pytest.fail("cached"))
    assert again == (6, 6, 0)


def test_the_warm_command_skips_a_fund_without_the_variant(tmp_path, monkeypatch):
    cfg = AppConfig(db_path=tmp_path / "fund.db")
    monkeypatch.setattr(commands, "_get_store", lambda cfg_=None: (cfg, Store(cfg.db_path)))
    monkeypatch.setattr(shortlist, "warm", lambda *a, **k: pytest.fail("not configured"))
    out = CliRunner().invoke(commands.cli, ["shortlist-warm"]).output
    assert "nothing to warm" in out
