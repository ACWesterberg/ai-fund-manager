"""A shadow pair must survive a field being added to what its frozen case holds.

In November `TickerFeatures` gained three fields with defaults. The only two
pairs ever recorded (12 Oct) were then refused as "lineage disagree" every week
and never scored, because archived cases were compared as raw JSON.
"""
import json

import pytest

from fundmgr.engine import aggregate as ag, experiments as ex, forward as fw
from tests.test_forward import setup as forward_setup, record, mature, bundle

setup = forward_setup
ADDED_LATER = ("market_cap_currency", "market_cap_m", "stale_after_days")


def _as_recorded_before_the_fields_existed(case: dict) -> dict:
    """A case as an older version of the code wrote it: those keys absent."""
    old = json.loads(json.dumps(case))
    for feature in old["features"].values():
        for key in ADDED_LATER:
            feature.pop(key)
    return old


def _rehash(payload: dict, key: str) -> dict:
    payload = {k: v for k, v in payload.items() if k != key}
    return {**payload, key: ex.digest(payload)}


def _age_recording(directory):
    """Rewrite a fresh registration and comparison as the old code left them."""
    reg = json.loads((directory / "registration.json").read_text())
    pair = json.loads((directory / "comparison.json").read_text())
    reg["snapshot"]["evaluation_case"] = _as_recorded_before_the_fields_existed(
        reg["snapshot"]["evaluation_case"])
    reg = _rehash(reg, "registration_hash")
    pair["case"] = _as_recorded_before_the_fields_existed(pair["case"])
    pair["case_hash"] = ex.digest(pair["case"])
    pair["registration_hash"] = reg["registration_hash"]
    pair = _rehash(pair, "comparison_hash")
    (directory / "registration.json").write_text(json.dumps(reg))
    (directory / "comparison.json").write_text(json.dumps(pair))
    return reg, pair


def _fetch(symbol, *_a):
    return bundle()[symbol]


def test_a_pair_recorded_before_a_field_was_added_is_still_scored(setup):
    cfg = setup[0]
    directory, _, _ = record(setup)
    _, pair = _age_recording(directory)
    assert "stale_after_days" not in pair["case"]["features"]["A"]
    mature()
    [result] = fw.collect_forward(cfg, _fetch)
    assert result["status"] == "scored", result.get("error")
    report = ag.aggregate_evidence([fw.experiment_root(cfg)])
    assert report["counts"] == {"scored": 1}


def test_a_score_archived_before_a_field_was_added_still_audits(setup):
    cfg = setup[0]
    directory, _, _ = record(setup)
    mature()
    assert fw.collect_forward(cfg, _fetch)[0]["status"] == "scored"
    # Age everything the collection archived, hashes included, then the pair itself.
    valuation_path = next(directory.glob("collections/*/valuation_case.json"))
    outcomes_path = next(directory.glob("collections/*/outcomes.json"))
    valuation = json.loads(valuation_path.read_text())
    valuation["case"] = _as_recorded_before_the_fields_existed(valuation["case"])
    valuation["case_hash"] = ex.digest(valuation["case"])
    _, pair = _age_recording(directory)
    valuation["original_comparison_hash"] = pair["comparison_hash"]
    valuation["registration_hash"] = pair["registration_hash"]
    valuation = _rehash(valuation, "comparison_hash")
    valuation_path.write_text(json.dumps(valuation))
    outcomes = json.loads(outcomes_path.read_text())
    outcomes["case_hash"] = valuation["case_hash"]
    outcomes_path.write_text(json.dumps(outcomes))
    result = json.loads((directory / "result.json").read_text())
    result.update(case_hash=valuation["case_hash"], outcomes_hash=ex.digest(outcomes),
                  comparison_hash=valuation["comparison_hash"],
                  original_comparison_hash=pair["comparison_hash"],
                  registration_hash=pair["registration_hash"])
    (directory / "result.json").write_text(json.dumps(result))
    report = ag.aggregate_evidence([fw.experiment_root(cfg)])
    assert report["counts"] == {"scored": 1}, report["cases"][0].get("error")


@pytest.mark.parametrize("change", ["price", "ticker", "renamed_field"])
def test_a_case_that_really_differs_is_still_refused(setup, change):
    cfg = setup[0]
    directory, _, _ = record(setup)
    pair = json.loads((directory / "comparison.json").read_text())
    if change == "price":
        pair["case"]["features"]["A"]["last_price"] = 101
    elif change == "ticker":
        pair["case"]["features"]["C"] = dict(pair["case"]["features"]["B"], ticker="C")
    else:
        pair["case"]["features"]["A"]["price_now"] = pair["case"]["features"]["A"].pop("last_price")
    pair["case_hash"] = ex.digest(pair["case"])
    (directory / "comparison.json").write_text(json.dumps(_rehash(pair, "comparison_hash")))
    mature()
    [result] = fw.collect_forward(cfg, _fetch)
    assert result["status"] == "pending" and not (directory / "result.json").exists()
    if change == "price":
        assert "lineage disagree" in result["error"]


def test_a_case_hash_that_does_not_match_its_own_case_is_refused(setup):
    cfg = setup[0]
    directory, _, _ = record(setup)
    pair = json.loads((directory / "comparison.json").read_text())
    pair["case_hash"] = "0" * 64
    (directory / "comparison.json").write_text(json.dumps(_rehash(pair, "comparison_hash")))
    mature()
    assert "lineage disagree" in fw.collect_forward(cfg, _fetch)[0]["error"]
