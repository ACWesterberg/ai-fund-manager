"""Piotroski's F-score from annual statement frames."""
from __future__ import annotations

import pandas as pd
import pytest
from click.testing import CliRunner

from fundmgr.data import fscore

Y25, Y24, Y23 = pd.Timestamp("2025-12-31"), pd.Timestamp("2024-12-31"), pd.Timestamp("2023-12-31")


def _frame(rows: dict[str, list[float]], columns=(Y25, Y24)) -> pd.DataFrame:
    return pd.DataFrame(rows, index=list(columns)).T


def _frames(balance=None, income=None, cashflow=None, columns=(Y25, Y24)) -> dict:
    """A company that improved on every count; override rows to break one."""
    b = {"Total Assets": [1000.0, 1000.0], "Current Assets": [500.0, 400.0],
         "Current Liabilities": [200.0, 200.0], "Long Term Debt": [100.0, 200.0],
         "Ordinary Shares Number": [100.0, 100.0]}
    i = {"Net Income": [100.0, 50.0], "Total Revenue": [1000.0, 900.0],
         "Gross Profit": [500.0, 400.0]}
    c = {"Operating Cash Flow": [150.0, 60.0]}
    return {"balance": _frame({**b, **(balance or {})}, columns),
            "income": _frame({**i, **(income or {})}, columns),
            "cashflow": _frame({**c, **(cashflow or {})}, columns)}


def test_a_company_that_improved_everywhere_scores_nine():
    result = fscore.compute(_frames())
    assert (result.score, result.known, result.label) == (9, 9, "9/9")
    assert (result.year_end, result.prior_year_end) == ("2025-12-31", "2024-12-31")


@pytest.mark.parametrize("override, failed", [
    ({"income": {"Net Income": [-10.0, 50.0]}}, {"profit", "roa_up"}),
    ({"cashflow": {"Operating Cash Flow": [-5.0, 60.0]}}, {"cash_flow", "cash_over_profit"}),
    ({"cashflow": {"Operating Cash Flow": [90.0, 60.0]}}, {"cash_over_profit"}),
    ({"balance": {"Long Term Debt": [300.0, 200.0]}}, {"less_debt"}),
    ({"balance": {"Current Assets": [300.0, 400.0]}}, {"more_liquid"}),
    ({"balance": {"Ordinary Shares Number": [120.0, 100.0]}}, {"no_new_shares"}),
    ({"income": {"Gross Profit": [400.0, 400.0]}}, {"margin_up"}),
    ({"income": {"Total Revenue": [900.0, 900.0], "Gross Profit": [460.0, 400.0]}}, {"turnover_up"}),
])
def test_each_test_fails_on_its_own_figures(override, failed):
    result = fscore.compute(_frames(**override))
    assert {k for k, v in result.tests.items() if v is False} == failed
    assert result.known == 9


def test_a_bank_is_scored_on_the_tests_it_can_answer():
    frames = _frames()
    frames["balance"] = frames["balance"].drop(["Current Assets", "Current Liabilities"])
    frames["income"] = frames["income"].drop(["Gross Profit"])
    result = fscore.compute(frames)
    assert result.tests["more_liquid"] is None and result.tests["margin_up"] is None
    assert (result.score, result.known) == (7, 7)
    assert result.share == 1.0


def test_incentive_shares_are_not_an_issue_but_a_rights_issue_is():
    # ZAP.OL, 2025: 87,442,014 to 87,520,790 shares, +0.09%.
    small = fscore.compute(_frames(balance={"Ordinary Shares Number": [87_520_790.0, 87_442_014.0]}))
    assert small.tests["no_new_shares"] is True
    assert fscore.compute(_frames(balance={"Ordinary Shares Number": [102.0, 100.0]})
                          ).tests["no_new_shares"] is False


def test_debt_is_compared_on_one_definition_or_not_at_all():
    nan = float("nan")
    # The plain row has only one year; the lease-inclusive row has both: use that.
    both = fscore.compute(_frames(balance={
        "Long Term Debt": [nan, 200.0],
        "Long Term Debt And Capital Lease Obligation": [250.0, 220.0]}))
    assert both.tests["less_debt"] is False
    # Each row has one year only: a ratio across them would be a change of definition.
    split = fscore.compute(_frames(balance={
        "Long Term Debt": [nan, 200.0],
        "Long Term Debt And Capital Lease Obligation": [50.0, nan]}))
    assert split.tests["less_debt"] is None and split.known == 8


def test_no_debt_in_either_year_passes():
    assert fscore.compute(_frames(balance={"Long Term Debt": [0.0, 0.0]})).tests["less_debt"] is True


def test_as_of_only_reads_years_reported_by_then():
    columns = (Y25, Y24, Y23)
    frames = _frames(
        balance={"Total Assets": [1000.0] * 3, "Current Assets": [500.0, 400.0, 450.0],
                 "Current Liabilities": [200.0] * 3, "Long Term Debt": [100.0, 200.0, 150.0],
                 "Ordinary Shares Number": [100.0] * 3},
        income={"Net Income": [100.0, 50.0, 80.0], "Total Revenue": [1000.0, 900.0, 950.0],
                "Gross Profit": [500.0, 400.0, 450.0]},
        cashflow={"Operating Cash Flow": [150.0, 60.0, 100.0]}, columns=columns)
    assert fscore.compute(frames, as_of="2026-07-07").year_end == "2025-12-31"
    early = fscore.compute(frames, as_of="2026-02-01")          # 2025's report is not out yet
    assert (early.year_end, early.prior_year_end) == ("2024-12-31", "2023-12-31")
    assert early.tests["roa_up"] is False
    assert fscore.compute(frames, as_of="2024-06-01") is None     # nothing to compare 2023 with


def test_a_changed_fiscal_year_is_not_compared():
    frames = _frames(columns=(pd.Timestamp("2025-12-31"), pd.Timestamp("2024-06-30")))
    assert fscore.compute(frames) is None


def test_missing_statements_give_no_score():
    assert fscore.compute({}) is None
    assert fscore.compute({"balance": pd.DataFrame()}) is None


def test_the_command_shows_each_test_and_marks_unknowns(monkeypatch):
    from fundmgr import cli
    frames = _frames()
    frames["income"] = frames["income"].drop(["Gross Profit"])
    monkeypatch.setattr(fscore, "fetch_frames", lambda ticker: frames if ticker == "GOOD.ST" else {})
    out = CliRunner().invoke(cli.cli, ["fscore", "good.st", "none.st"]).output
    assert "GOOD.ST: F-score 8/8" in out
    assert "? Gross margin higher" in out and "✓ No new shares issued" in out
    assert "NONE.ST: no two comparable fiscal years" in out
