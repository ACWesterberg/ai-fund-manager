"""A SEK-booked fund scores foreign outcomes in SEK, and calibration uses the
bands the decision schema gives the model."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from fundmgr.engine.evaluator import evaluate_pending_outcomes
from fundmgr.state.models import RecommendationLog
from fundmgr.state.store import Store


def _iso(days_ago: int) -> str:
    return (datetime.utcnow() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


@pytest.fixture
def eur_outcome(tmp_path):
    """A EUR stock up 10% in EUR while the euro fell 9% against the krona."""
    store = Store(tmp_path / "f.db")
    decided = _iso(40)
    target = (datetime.strptime(decided, "%Y-%m-%d") + timedelta(days=28)).strftime("%Y-%m-%d")
    store.save_recommendation(RecommendationLog(
        run_id="r1", timestamp=datetime.utcnow() - timedelta(days=40),
        prompt_snapshot=json.dumps({"user_message": ""}), llm_response="{}",
        guardrail_log="{}", actions_json="[]"))
    store.seed_outcomes_for_run("r1", json.dumps([{
        "ticker": "NOKIA.HE", "side": "buy", "confidence": .7, "sek_estimate": 9000.0,
        "thesis": "t"}]), prices={"NOKIA.HE": 10.0})

    def rows(*points):
        return [{"date": d, "open": 0, "high": 0, "low": 0, "close": c, "volume": 0}
                for d, c in points]

    store.save_prices("NOKIA.HE", rows((decided, 10.0), (target, 11.0)))
    store.save_benchmark([{"date": decided, "close": 1000.0}, {"date": target, "close": 1030.0}])
    return store, rows, decided, target


def test_a_foreign_outcome_is_scored_in_krona(eur_outcome):
    store, rows, decided, target = eur_outcome
    store.save_prices("EURSEK=X", rows((decided, 11.0), (target, 10.0)))
    [o] = evaluate_pending_outcomes(store, currency_of={"NOKIA.HE": "EUR"})
    assert o.position_return_pct == pytest.approx(0.0)     # 1.10 × 10/11 − 1
    assert o.outperformed is False                         # the index rose 3%


def test_a_foreign_outcome_without_its_rate_stays_pending(eur_outcome):
    store, *_ = eur_outcome
    assert evaluate_pending_outcomes(store, currency_of={"NOKIA.HE": "EUR"}) == []
    [o] = evaluate_pending_outcomes(store)                  # a native-currency sim scores it
    assert o.position_return_pct == pytest.approx(10.0)


def test_a_krona_name_needs_no_rate(eur_outcome):
    store, *_ = eur_outcome
    [o] = evaluate_pending_outcomes(store, currency_of={"NOKIA.HE": "SEK"})
    assert o.position_return_pct == pytest.approx(10.0)


@pytest.mark.parametrize("confidence, band", [
    (0.80, "high"), (0.75, "high"), (0.74, "medium"), (0.55, "medium"),
    (0.54, "low"), (0.40, "low"),
])
def test_calibration_bands_match_the_schema(confidence, band):
    assert Store._calibration_bucket(confidence) == band
