"""Slice 4 of the redesign: Evidence, its experiments, the baseline and the learnings."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fundmgr import paper
from fundmgr.engine import forward, rules_book
from fundmgr.engine.rules_book import Pick, Rule, Selection
from fundmgr.state.models import DecisionOutcome, Learning, NavPoint, RecommendationLog
from fundmgr.state.store import Store
from fundmgr.web import auth, evidence, today, ui, ui_charts
from tests.test_ui_today import client

pytest_plugins = ["tests.test_paper", "tests.test_ui_today"]

NOW = datetime.now(timezone.utc)
PAGES = ("/ui/evidence", "/ui/evidence/baseline", "/ui/evidence/learnings",
         "/ui/evidence/learnings?show=retired", "/ui/evidence/pair/no_lessons",
         "/ui/evidence/pair/rules_shortlist", "/ui/evidence/pair/guidance")


@pytest.fixture(autouse=True)
def _login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FUND_WEB_PASSWORD", "test-only")
    auth._failures.clear()
    evidence._audits.clear()


@pytest.fixture
def shadow(fund: Store, tmp_path: Path) -> Store:
    """The fund with both variants configured and made, and no guidance candidate."""
    fund.cfg.db_path = tmp_path / "fund.db"
    fund.cfg.benchmark = "^OMXSPI"
    fund.cfg.evaluation_horizon_days = 28
    fund.cfg.shadow = SimpleNamespace(variants=["no_lessons", "rules_shortlist"], candidate=None)
    fund.cfg.optimizer = SimpleNamespace(compiled_dir=tmp_path / "compiled")
    for name in fund.cfg.shadow.variants:
        path = forward.variant_path(fund.cfg, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    return fund


def page(url: str) -> str:
    answer = client().get(url, auth=("fund", "test-only"))
    assert answer.status_code == 200, url
    return answer.text


def ran(store: Store, run_id: str, when: datetime = NOW, *actions: dict) -> None:
    store.save_recommendation(RecommendationLog(run_id, when, "{}", "", "[]", json.dumps(list(actions))))


def report(monkeypatch: pytest.MonkeyPatch, *groups: tuple[str, str | None, list[Any]],
           mandate: dict[str, str] | None = None) -> None:
    """Archived pairs: (group, variant, one entry per period), a number for a scored
    period and a status word for any other. The first period is the oldest."""
    out: dict[str, list] = {"groups": [], "cases": []}
    first = NOW - timedelta(days=400)
    for at, (group, variant, periods) in enumerate(groups):
        scores = [p for p in periods if isinstance(p, (int, float))]
        out["groups"].append({
            "group": group, "selected_periods": len(periods),
            "matured_selected_periods": sum(p != "waiting" for p in periods),
            "scored_selected_periods": len(scores),
            "selected_registrations": [f"{group}-{n}" for n in range(len(periods))],
            "metrics": {"wins": sum(s > 0 for s in scores), "ties": sum(s == 0 for s in scores),
                        "mean_advantage_pp": sum(scores) / len(scores),
                        "median_advantage_pp": median(scores),
                        "worst_advantage_pp": min(scores)} if scores else None})
        for n, p in enumerate(periods):
            when = first + timedelta(days=100 * at + 7 * n)
            scored = isinstance(p, (int, float))
            out["cases"].append({
                "group": group, "identity": {"variant": variant,
                                             "mandate_hash": (mandate or {}).get(group, "m")},
                "status": "scored" if scored else p, "decision_time": when,
                "start": when.date().isoformat(), "end": (when + timedelta(days=28)).date().isoformat(),
                "run_id": f"{group}-run{n}", "registration_hash": f"{group}-{n}",
                **({"score": {"candidate_advantage_pp": p}} if scored else {})})
    monkeypatch.setattr(evidence, "load_evidence", lambda cfg: out)


def pair(store: Store, name: str = "no_lessons") -> evidence.Pair:
    return next(p for p in evidence.pairs(store.cfg, store) if p.name == name)


# ── Fresh and half-filled funds ───────────────────────────────────────────────

@pytest.mark.parametrize("url", PAGES)
def test_every_page_opens_on_a_fund_with_nothing_recorded(fund: Store, url: str) -> None:
    page(url)


@pytest.mark.parametrize("url", PAGES)
def test_the_pages_only_read(shadow: Store, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    import socket

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a page tried to reach the network")
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    ran(shadow, "r1")
    text = page(url)
    main = text[text.index("<main"):text.index("</main>")]
    assert "<form" not in main and "method=" not in main     # nothing to promote or switch on


def test_an_unknown_experiment_is_not_found(shadow: Store) -> None:
    assert client().get("/ui/evidence/pair/nope", auth=("fund", "test-only")).status_code == 404


def test_the_pages_need_the_login(fund: Store) -> None:
    app = FastAPI()
    app.middleware("http")(auth.protect_dashboard)
    app.include_router(ui.router)
    anonymous = TestClient(app, headers={"Authorization": "", "Accept": "text/html"}, follow_redirects=False)
    for url in PAGES:
        assert anonymous.get(url).status_code == 303, url


# ── The fund, its rules and the index ─────────────────────────────────────────

def _day(ago: int) -> str:
    return (date.today() - timedelta(days=ago)).isoformat()


@pytest.fixture
def compared(shadow: Store, tmp_path: Path) -> Any:
    """Builds a comparison from the values stored at given ages in days."""
    def build(fund: dict[int, float], rules: dict[int, float], index: dict[int, float] | None = None
              ) -> evidence.Comparison | None:
        with shadow._conn() as conn:
            conn.execute("DELETE FROM nav_history")
        for ago, value in fund.items():
            shadow.upsert_nav(NavPoint(_day(ago), value, 1.0, 0.0))
        book = Store(tmp_path / f"rules-{len(list(tmp_path.iterdir()))}.db")
        book.initialise(100_000)
        for ago, value in rules.items():
            book.upsert_nav(NavPoint(_day(ago), value, 1.0, 0.0))
        if index:
            shadow.save_benchmark([{"date": _day(a), "close": v} for a, v in index.items()])
        return evidence.comparison(today.build(), ({"capital_sek": 100_000}, book))
    return build


def test_all_three_start_at_zero_and_end_when_the_fund_was_last_valued(compared: Any) -> None:
    c = compared(fund={30: 90_000, 12: 100_000, 5: 103_000},
                 rules={10: 99_900, 5: 108_000, 0: 150_000},
                 index={11: 200.0, 10: 210.0, 5: 206.0, 0: 400.0})
    assert (c.start.isoformat(), c.end.isoformat(), c.days) == (_day(10), _day(5), 5)
    assert c.fund == pytest.approx(3.0)
    assert c.rules == pytest.approx(8.0)          # not the value of a day the fund has none for
    assert c.index == pytest.approx(3.0)          # from the close before the book opened
    assert c.index_name == "OMXSPI"
    assert c.chart["names"] == ["Fund", "Rules", "OMXSPI"]
    assert c.verdict == "Too early to say"
    assert c.line == "5 days in, the rules 5.0 points ahead · judged from 28 days"


def test_a_comparison_without_an_index_has_two_lines(compared: Any) -> None:
    c = compared(fund={12: 100_000, 5: 103_000}, rules={10: 100_000, 5: 101_000})
    assert c.index is None and c.chart["names"] == ["Fund", "Rules"]


def test_nothing_is_compared_before_the_fund_has_a_later_value(compared: Any) -> None:
    assert compared(fund={12: 100_000}, rules={10: 100_000, 5: 101_000}) is None
    assert compared(fund={12: 100_000, 5: 101_000}, rules={}) is None


@pytest.mark.parametrize("days, fund, rules, verdict", [
    (27, 9.0, 1.0, "Too early to say"),
    (28, 9.0, 1.0, "The AI fund ahead, so far"),
    (28, 1.0, 9.0, "The rules ahead, so far"),
    (28, 4.0, 4.9, "Level, so far"),
])
def test_a_direction_is_named_only_after_the_horizon(days: int, fund: float, rules: float,
                                                     verdict: str) -> None:
    c = evidence.Comparison(start=date(2026, 12, 1), end=date(2026, 12, 1) + timedelta(days=days),
                            runs=4, index_name="OMXSPI", fund=fund, rules=rules, index=None,
                            judged_from=28, chart=None)
    assert c.verdict == verdict
    assert ("judged from" in c.line) is (days < 28)


def test_figures_are_rounded_before_they_get_a_sign() -> None:
    assert evidence.pp(-0.04) == "0.0 pp"
    assert evidence.pp(0.55, unit=False) in ("+0.5", "+0.6")
    assert evidence.signed_pct(-2.5) == "−2.5 %"


# ── The baseline ──────────────────────────────────────────────────────────────

def test_the_baseline_page_shows_the_rule_and_what_it_holds(
        shadow: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    assert evidence.baseline_book() is None
    day = date.today()
    monkeypatch.setattr(paper, "_search_symbol", lambda name: None)
    rules_book.create(Selection(day=day.isoformat(), picks=[Pick("VOLV-B.ST", "Volvo <B>", 50.0, 5000.0, "6/9")]),
                      Rule(size=1, min_cap_msek=500.0), 100_000, "^OMXSPI")
    book = evidence.baseline_book()
    base = evidence.baseline(book, day)
    assert [r["ticker"] for r in base.rows] == ["VOLV-B.ST"]
    assert base.rows[0]["why"] == "up 50 % · F-score 6/9"
    assert "at least 500M SEK" in base.rule[1]
    text = page("/ui/evidence/baseline")
    assert "Volvo &lt;B&gt;" in text and "Volvo <B>" not in text


def test_the_next_rebalance_is_a_day_or_said_to_be_due(monkeypatch: pytest.MonkeyPatch) -> None:
    def due(value: str) -> str:
        monkeypatch.setattr(rules_book, "next_rebalance", lambda store: value)
        return evidence.next_rebalance(None, date(2026, 12, 31))
    assert due("2027-03-15") == "Mon 15 Mar 2027"
    assert due("2026-12-31") == due("now") == "due at the next check"


# ── The experiments ───────────────────────────────────────────────────────────

def test_a_pair_says_whether_it_is_off_not_made_or_not_run(shadow: Store) -> None:
    assert pair(shadow).status == "not run yet"
    forward.variant_path(shadow.cfg, "no_lessons").unlink()
    assert pair(shadow).status == "not created"
    assert "fund shadow-variant no_lessons" in pair(shadow).reason
    shadow.cfg.shadow.variants = []
    assert pair(shadow).status == "off"
    assert pair(shadow).row_line == "nothing recorded yet"


def test_the_latest_run_decides_the_status(shadow: Store) -> None:
    ran(shadow, "old", NOW - timedelta(days=7))
    forward.note_health(shadow, "old", "no_lessons", "recorded")
    assert pair(shadow).status == "ran"
    ran(shadow, "new")
    assert pair(shadow).status == "not recorded"          # no trace of it in the newest run
    forward.note_refusal(shadow, "new", "no_lessons",
                         ValueError("Prompt carried no lessons, so there is nothing to compare"))
    p = pair(shadow)
    assert (p.status, p.reason) == ("skipped", "no lessons were in force")
    assert [r.status for r in p.runs] == ["skipped", "ran"]
    assert "no lessons were in force" in page("/ui/evidence")


def test_a_case_that_broke_later_outranks_the_note_from_the_run(
        shadow: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    report(monkeypatch, ("g", "no_lessons", ["invalid_decision"]))
    ran(shadow, "g-run0")
    forward.note_health(shadow, "g-run0", "no_lessons", "recorded")
    p = pair(shadow)
    assert p.status == "failed" and "broke the fund’s limits" in p.reason


def test_few_periods_have_no_direction(shadow: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    report(monkeypatch, ("g", "no_lessons", [3.0] * 7 + ["waiting"]))
    p = pair(shadow)
    assert (p.scored, p.leaning) == (7, "")
    assert "too little to judge" in p.row_line and "too little to judge" in p.conclusion
    assert "next result after" in p.row_line
    assert "Leaning" not in page("/ui/evidence/pair/no_lessons")


@pytest.mark.parametrize("name, scores, leaning", [
    ("no_lessons", [2.0] * 6 + [-1.0] * 2, "no"),        # the copy without lessons won
    ("no_lessons", [-2.0] * 6 + [1.0] * 2, "yes"),
    ("rules_shortlist", [2.0] * 6 + [-1.0] * 2, "yes"),
    ("rules_shortlist", [-2.0] * 6 + [1.0] * 2, "no"),
    ("rules_shortlist", [9.0] + [-1.0] * 7, "mixed"),    # one lucky period is not a direction
    ("rules_shortlist", [0.0] * 8, "mixed"),
])
def test_the_leaning_answers_the_question_asked(shadow: Store, monkeypatch: pytest.MonkeyPatch,
                                                name: str, scores: list[float], leaning: str) -> None:
    report(monkeypatch, ("g", name, scores))
    p = pair(shadow, name)
    assert p.leaning == leaning
    assert p.conclusion.endswith("nothing is switched on from here.")
    page(f"/ui/evidence/pair/{name}")


def test_an_older_version_of_the_pair_is_kept_apart(shadow: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    report(monkeypatch, ("old", "no_lessons", [5.0, 5.0]), ("new", "no_lessons", ["waiting"]))
    p = pair(shadow)
    assert (p.recorded, p.scored, p.metrics) == (1, 0, None)
    assert len(p.older) == 1 and p.older[0].endswith("2 periods, copy +5.0 pp")


def test_a_period_that_ended_without_a_result_is_counted(shadow: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    report(monkeypatch, ("g", "no_lessons", [1.0, "missing_outcomes", "waiting"]))
    p = pair(shadow)
    assert (p.separate, p.scored, p.unscored) == (3, 1, 1)


def test_guidance_written_for_an_older_mandate_says_so(shadow: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    groups = (("g", None, [2.0]), ("n", "no_lessons", ["waiting"]))
    report(monkeypatch, *groups, mandate={"g": "before", "n": "after"})
    assert "mandate changed" in pair(shadow, "guidance").reason
    report(monkeypatch, *groups)
    assert "not switched on" in pair(shadow, "guidance").reason


def test_a_variant_the_page_has_no_words_for_is_still_listed(shadow: Store) -> None:
    shadow.cfg.shadow.variants = ["shorter_news"]
    p = pair(shadow, "shorter_news")
    assert (p.q.title, p.status) == ("Shorter news", "not created")
    assert "Shorter news" in page("/ui/evidence")
    page("/ui/evidence/pair/shorter_news")


def test_an_audit_is_kept_until_the_files_or_the_calendar_change(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fundmgr.engine import aggregate
    asked: list[Path] = []
    answer = {"status": "waiting", "end": "2999-01-01"}

    def audit(directory: Path) -> dict:
        asked.append(directory)
        return dict(answer)
    monkeypatch.setattr(aggregate, "audit_case", audit)
    file = tmp_path / "comparison.json"
    file.write_text("{}")
    evidence._audit(tmp_path)["status"] = "changed by the caller"
    assert evidence._audit(tmp_path)["status"] == "waiting" and len(asked) == 1
    os.utime(file, (1, 1))
    evidence._audit(tmp_path)
    assert len(asked) == 2
    evidence._audits.clear()
    answer["end"] = "2020-01-01"                          # over, so its result may be in
    evidence._audit(tmp_path)
    evidence._audit(tmp_path)
    assert len(asked) == 4


# ── What a run notes about its pairs ──────────────────────────────────────────

def test_a_refusal_is_a_skip_and_anything_else_a_failure(shadow: Store) -> None:
    reserved = ValueError("bad answer")
    reserved.pair_reserved = True  # type: ignore[attr-defined]
    for name, exc in (("a", ValueError("no")), ("b", reserved), ("c", RuntimeError("down"))):
        forward.note_refusal(shadow, "r", name, exc)
    assert [(n["pair"], n["status"], n["reason"]) for n in forward.read_health(shadow)] == [
        ("a", "skipped", "no"), ("b", "failed", "ValueError: bad answer"),
        ("c", "failed", "RuntimeError: down")]


def test_notes_replace_each_other_and_do_not_pile_up(shadow: Store) -> None:
    forward.note_health(shadow, "r", "a", "failed", "x")
    forward.note_health(shadow, "r", "a", "recorded")
    assert [n["status"] for n in forward.read_health(shadow)] == ["recorded"]
    for n in range(forward.HEALTH_KEPT + 5):
        forward.note_health(shadow, f"r{n}", "a", "recorded")
    kept = forward.read_health(shadow)
    assert len(kept) == forward.HEALTH_KEPT and kept[-1]["run_id"] == f"r{forward.HEALTH_KEPT + 4}"


def test_a_note_never_stops_the_run(shadow: Store) -> None:
    class Broken:
        def get_meta(self, key: str) -> str:
            return "[]"

        def set_meta(self, key: str, value: str) -> None:
            raise OSError("disk full")
    forward.note_health(Broken(), "r", "a", "recorded")
    for bad in ("not json", "{}", "[1]", '[{"pair": "a"}]'):
        shadow.set_meta(forward.HEALTH_KEY, bad)
        assert forward.read_health(shadow) == []


# ── Learnings ─────────────────────────────────────────────────────────────────

def _learn(store: Store, body: str, category: str = "qualitative") -> None:
    store.save_learning(Learning(category, body, ["r1", "r2"], NOW))


def test_retired_lessons_have_their_own_list_and_filter(shadow: Store) -> None:
    _learn(shadow, "Old <b>count</b>", "calibration")
    _learn(shadow, "Old words")
    shadow.deactivate_learnings()
    _learn(shadow, "In force")
    text = page("/ui/evidence/learnings")
    assert "In force" in text and "Old words" not in text
    text = page("/ui/evidence/learnings?show=retired")
    assert "Old &lt;b&gt;count" in text and "Old words" in text and "In force" not in text
    text = page("/ui/evidence/learnings?show=retired&category=calibration")
    assert "Old &lt;b&gt;count" in text and "Old words" not in text
    assert "Old words" in page("/ui/evidence/learnings?show=retired&category=nonsense")


def test_paid_and_right_are_counted_apart(shadow: Store) -> None:
    decisions = [("A", "buy", True, "held"), ("B", "hold", True, "broke"), ("C", "sell", False, None),
                 ("D", "sell", True, "held"), ("E", "buy", False, None), ("F", "buy", None, None)]
    ran(shadow, "r1", NOW, *({"ticker": k, "side": s, "thesis": "Because"} for k, s, _, _ in decisions))
    shadow.seed_outcomes_for_run("r1", json.dumps(
        [{"ticker": k, "side": s, "thesis": "Because"} for k, s, _, _ in decisions]))
    for ticker, side, beat, verdict in decisions:
        if beat is not None:
            shadow.update_outcome(DecisionOutcome("r1", ticker, side, outperformed=beat,  # type: ignore[arg-type]
                                                  evaluation_date=_day(0), horizon_days=28))
        if verdict:
            row = next(o for o in shadow.get_all_outcomes() if o.ticker == ticker)
            shadow.set_thesis_verdict(row.id, verdict, "seen")
    learned = evidence.learnings(shadow)
    assert (learned.scored, learned.pending, learned.weeks, learned.thesis_pct) == (5, 1, 1, 100)
    # A sale paid when the name then lagged; D was sold and went on to beat the index.
    assert {p["key"]: p["count"] for p in learned.paid} == {"held": 1, "broke": 1, "unknown": 1, "lost": 2}
    assert learned.paid_line.startswith("3 of 5 decisions paid.")


# ── Chart geometry ────────────────────────────────────────────────────────────

def test_labels_are_moved_apart_and_stay_inside() -> None:
    placed = ui_charts.spread([95.0, 94.0, 10.0], 11.0, 4.0, 96.0)
    assert placed[2] == 10.0 and placed[0] == 96.0 and placed[0] - placed[1] >= 11.0
    assert ui_charts.spread([20.0, 60.0], 11.0) == [20.0, 60.0]


def test_gridlines_read_as_percent() -> None:
    assert [ui_charts._tick(v) for v in (5.0, 0.0, -2.5, 1e-12)] == ["+5 %", "0 %", "−2.5 %", "0 %"]


def test_bars_hang_from_a_zero_line() -> None:
    chart = ui_charts.bar_chart([("1 Dec", 2.0), ("8 Dec", -1.0)], str, label="x", value_label="y")
    up, down = chart["bars"]
    assert up["top"] + up["height"] == pytest.approx(chart["zero"]) and down["top"] == chart["zero"]
    assert up["height"] == pytest.approx(2 * down["height"], abs=0.05)
    assert ui_charts.bar_chart([], str, label="x", value_label="y") is None
