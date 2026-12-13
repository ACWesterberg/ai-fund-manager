from datetime import datetime

import pytest

from fundmgr.state.models import Transaction
from fundmgr.state.store import NOT_RECORDED, Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def test_initialise(store):
    store.initialise(50_000)
    assert store.get_cash() == pytest.approx(50_000)


def test_initialise_twice_raises(store):
    store.initialise(50_000)
    with pytest.raises(RuntimeError):
        store.initialise(50_000)


def test_a_book_spent_to_zero_is_still_initialised(store):
    """`fund init` used to add the full capital again on top of the positions."""
    assert not store.is_initialised()
    store.initialise(10_000)
    store.apply_fill(Transaction(ticker="VOLV-B.ST", side="buy", shares=99,
                                 price_sek=100.0, fee_sek=100.0, source="fill"))
    assert store.get_cash() == 0
    assert store.is_initialised()
    with pytest.raises(RuntimeError):
        store.initialise(10_000)


def test_buy_updates_position_and_cash(store):
    store.initialise(50_000)
    txn = Transaction(
        ticker="VOLV-B.ST",
        side="buy",
        shares=10,
        price_sek=300.0,
        fee_sek=3.0,
        source="fill",
        timestamp=datetime.utcnow(),
    )
    store.apply_fill(txn)

    positions = store.get_positions()
    assert len(positions) == 1
    assert positions[0].ticker == "VOLV-B.ST"
    assert positions[0].shares == pytest.approx(10)
    assert positions[0].avg_cost_sek == pytest.approx(300.0)

    # Cash should be 50000 - (10 * 300) - 3 = 46997
    assert store.get_cash() == pytest.approx(46_997.0)


def test_a_sell_that_leaves_float_dust_closes_the_position(store):
    """The global sim kept 1e-13 of PLT.OL and check-stops sold it every 15 minutes."""
    store.initialise(50_000)
    for shares in (0.1, 0.2):
        store.apply_fill(Transaction(ticker="PLT.OL", side="buy", shares=shares,
                                     price_sek=100.0, fee_sek=1.0, source="fill"))
    store.apply_fill(Transaction(ticker="PLT.OL", side="sell", shares=0.3,
                                 price_sek=100.0, fee_sek=1.0, source="fill"))
    assert 0.1 + 0.2 - 0.3 > 0
    assert store.get_positions() == []


def test_sell_updates_position_and_cash(store):
    store.initialise(50_000)
    buy = Transaction(
        ticker="VOLV-B.ST", side="buy", shares=10,
        price_sek=300.0, fee_sek=3.0, source="fill", timestamp=datetime.utcnow()
    )
    store.apply_fill(buy)

    sell = Transaction(
        ticker="VOLV-B.ST", side="sell", shares=5,
        price_sek=320.0, fee_sek=1.60, source="fill", timestamp=datetime.utcnow()
    )
    store.apply_fill(sell)

    positions = store.get_positions()
    assert positions[0].shares == pytest.approx(5)

    # Cash after buy: 46997
    # Cash after sell: 46997 + (5 * 320) - 1.60 = 46997 + 1600 - 1.60 = 48595.40
    assert store.get_cash() == pytest.approx(48_595.40)


def test_avg_cost_weighted(store):
    store.initialise(50_000)
    buy1 = Transaction(
        ticker="SAND.ST", side="buy", shares=10,
        price_sek=200.0, fee_sek=2.0, source="fill", timestamp=datetime.utcnow()
    )
    buy2 = Transaction(
        ticker="SAND.ST", side="buy", shares=10,
        price_sek=220.0, fee_sek=2.2, source="fill", timestamp=datetime.utcnow()
    )
    store.apply_fill(buy1)
    store.apply_fill(buy2)

    positions = store.get_positions()
    assert positions[0].shares == pytest.approx(20)
    assert positions[0].avg_cost_sek == pytest.approx(210.0)  # (10*200 + 10*220) / 20


def test_total_fees(store):
    store.initialise(50_000)
    store.apply_fill(Transaction(
        ticker="VOLV-B.ST", side="buy", shares=10,
        price_sek=300.0, fee_sek=3.0, source="fill", timestamp=datetime.utcnow()
    ))
    store.apply_fill(Transaction(
        ticker="SAND.ST", side="buy", shares=5,
        price_sek=200.0, fee_sek=1.0, source="fill", timestamp=datetime.utcnow()
    ))
    assert store.total_fees_paid() == pytest.approx(4.0)


# ── Learnings retention ───────────────────────────────────────────────────────

def _lrn(store, category, body, created):
    from fundmgr.state.models import Learning
    store.save_learning(Learning(category=category, body=body,
                                 created_at=datetime.fromisoformat(created)))


def test_prune_learnings_by_category(store):
    _lrn(store, "qualitative", "Anecdote.", "2026-08-17T10:00:00")
    _lrn(store, "calibration", "Hit rate 40%.", "2026-08-17T09:00:00")

    assert len(store.find_active_learnings(category="qualitative")) == 1
    assert store.deactivate_learnings(category="qualitative") == 1

    remaining = store.get_active_learnings()
    assert [lrn.category for lrn in remaining] == ["calibration"]


def test_prune_learnings_before_date(store):
    _lrn(store, "qualitative", "Old.", "2026-08-10T10:00:00")
    _lrn(store, "qualitative", "New.", "2026-08-17T10:00:00")

    # A bare date compares as an ISO prefix: 08-17 itself is not "before 08-17".
    assert store.deactivate_learnings(before="2026-08-17") == 1
    assert [lrn.body for lrn in store.get_active_learnings()] == ["New."]


def test_prune_learnings_retires_rather_than_deletes(store):
    _lrn(store, "qualitative", "Anecdote.", "2026-08-17T10:00:00")
    store.deactivate_learnings()
    assert store.get_active_learnings() == []
    # Still on disk, just inactive — past runs stay reconstructible.
    with store._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learnings").fetchone()[0] == 1


def test_score_by_regime_separates_the_unguided_arm(store):
    import json as _json

    from fundmgr.state.models import RecommendationLog

    def _run(run_id, learnings_hash, score):
        snap = {"regime": {"learnings_hash": learnings_hash}} if learnings_hash is not False else {}
        store.save_recommendation(RecommendationLog(
            run_id=run_id, timestamp=datetime(2026, 6, 1),
            prompt_snapshot=_json.dumps(snap),
            llm_response="{}", guardrail_log="{}", actions_json="[]",
        ))
        with store._conn() as conn:
            conn.execute("UPDATE recommendations SET score = ? WHERE run_id = ?", (score, run_id))

    _run("r1", "abc123", 0.02)
    _run("r2", "abc123", 0.04)
    _run("r3", None, -0.01)      # ran with no lessons — the comparison arm
    _run("r4", False, 0.00)      # snapshot predates the key entirely

    buckets = {b["value"]: b for b in store.score_by_regime("learnings_hash")}
    assert buckets["abc123"]["runs"] == 2
    assert buckets["abc123"]["mean_score"] == pytest.approx(0.03)

    # The baseline arm is only the run that demonstrably carried nothing. A
    # snapshot written before the key existed carried whatever was live then —
    # folding it in here would average guided runs into the unguided arm and
    # label the result "unguided".
    assert buckets[None]["runs"] == 1
    assert buckets[None]["mean_score"] == pytest.approx(-0.01)
    assert buckets[NOT_RECORDED]["runs"] == 1
    assert buckets[NOT_RECORDED]["mean_score"] == pytest.approx(0.0)


def test_score_by_regime_ignores_unscored_runs(store):
    from fundmgr.state.models import RecommendationLog

    store.save_recommendation(RecommendationLog(
        run_id="unscored", timestamp=datetime(2026, 6, 1),
        prompt_snapshot="{}", llm_response="{}", guardrail_log="{}", actions_json="[]",
    ))
    assert store.score_by_regime("learnings_hash") == []


def test_find_similar_fills_matches_the_same_fill_within_a_week(store):
    from datetime import timedelta

    store.initialise(100_000)
    day = datetime(2026, 9, 21, 12)
    store.apply_fill(Transaction(ticker="AAPL", side="buy", shares=41, price_sek=2000.0,
                                 fee_sek=0.0, source="fill", timestamp=day))

    # typed in later with its real trade date a few days off — still the same fill
    assert len(store.find_similar_fills("AAPL", "buy", 41, 2000.0, day + timedelta(days=3))) == 1
    assert store.find_similar_fills("AAPL", "buy", 41, 2000.0, day + timedelta(days=8)) == []
    # anything that differs in substance is a different fill
    assert store.find_similar_fills("AAPL", "sell", 41, 2000.0, day) == []
    assert store.find_similar_fills("AAPL", "buy", 40, 2000.0, day) == []
    assert store.find_similar_fills("AAPL", "buy", 41, 2000.5, day) == []
    assert store.find_similar_fills("MSFT", "buy", 41, 2000.0, day) == []
    assert store.count_transactions() == 1
