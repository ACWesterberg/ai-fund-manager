"""The Evidence pages: is the AI fund better than its rules, and do its parts help?

Read only, from what is stored: valuations, the baseline's book, the archived shadow
pairs and the lessons. Nothing here fetches a price or asks a model, and nothing
switches a candidate on. The pages say how thin the evidence is before they say which
way it points: under `MIN_PERIODS` separate periods a pair has no conclusion.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fundmgr.web import today as t
from fundmgr.web import ui_charts

MIN_PERIODS = 8          # the aggregator's own floor for reading a direction at all
LEVEL_PP = 1.0           # closer than this, fund and rules are called level
RUNS_SHOWN = 8


# ── The AI fund, its rules and the index ──────────────────────────────────────

@dataclass
class Comparison:
    start: date
    end: date
    runs: int
    index_name: str
    fund: float
    rules: float
    index: float | None
    judged_from: int                 # days before a direction is named
    chart: dict | None

    @property
    def days(self) -> int:
        return (self.end - self.start).days

    @property
    def verdict(self) -> str:
        gap = self.fund - self.rules
        if self.days < self.judged_from:
            return "Too early to say"
        if abs(gap) < LEVEL_PP:
            return "Level, so far"
        return f"{'The AI fund' if gap > 0 else 'The rules'} ahead, so far"

    @property
    def line(self) -> str:
        gap = self.fund - self.rules
        who = "level" if round(abs(gap), 1) == 0 else \
            f"{'the AI fund' if gap > 0 else 'the rules'} {abs(gap):.1f} points ahead"
        early = f" · judged from {self.judged_from} days" if self.days < self.judged_from else ""
        return f"{_count(self.days, 'day')} in, {who}{early}"


def local_day(moment: datetime) -> date:
    return t.as_utc(moment).astimezone(t.LOCAL).date()


def today() -> date:
    return local_day(datetime.now(timezone.utc))


def signed_pct(value: float) -> str:
    """'+2.2 %'. Rounded first, so a hair under zero is not shown as −0.0."""
    return f"{pp(value, unit=False)} %"


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def _from_zero(values: list[tuple[str, float]], base: float, start: str, end: str
               ) -> list[tuple[str, float]]:
    """Percent since `base`, starting at zero on `start`."""
    return [(start, 0.0)] + [(d, 100 * (v / base - 1)) for d, v in values if start < d <= end]


def index_name(cfg: Any) -> str:
    return str(getattr(cfg, "benchmark", "") or "").lstrip("^") or "Index"


def rules_slug() -> str:
    from fundmgr.engine import rules_book
    return rules_book.slug()


def baseline_book() -> tuple[dict, Any] | None:
    from fundmgr import paper
    from fundmgr.engine import rules_book
    return paper.open_portfolio(rules_book.slug()) if rules_book.exists() else None


def comparison(view: t.Today, book: tuple[dict, Any] | None) -> Comparison | None:
    """All three from the baseline's first day, up to the last day the fund was valued.

    The fund stores a value only when it runs or trades, so a later day would set its
    old value against the others' new ones.
    """
    cfg, store = t.deps()
    fund = t.growth([b for b in view.books if b.key == t.FUND])
    if book is None or not fund:
        return None
    meta, rules_store = book
    navs = [(p.date[:10], p.portfolio_nav_sek) for p in rules_store.get_nav_history()]
    if not navs or not meta["capital_sek"]:
        return None
    start, end = navs[0][0], fund[-1][0]
    base = next((v for d, v in reversed(fund) if d <= start), None)
    if base is None or end <= start:
        return None
    lines = [ui_charts.Series("Fund", "main", _from_zero(fund, base, start, end)),
             ui_charts.Series("Rules", "solid", _from_zero(navs, meta["capital_sek"], start, end))]
    # The book opened in the morning, so the index starts from the close before.
    closes = [(r["date"][:10], float(r["close"])) for r in store.get_benchmark() if r["close"]]
    before = next((v for d, v in reversed(closes) if d < start), None)
    if before and closes[-1][0] > start:
        lines.append(ui_charts.Series(index_name(cfg), "dashed", _from_zero(closes, before, start, end)))
    ends = [s.points[-1][1] for s in lines]
    return Comparison(
        start=date.fromisoformat(start), end=date.fromisoformat(end),
        runs=sum(local_day(when).isoformat() >= start
                 for _run, when in store.list_runs()),
        index_name=index_name(cfg), fund=ends[0], rules=ends[1],
        index=ends[2] if len(ends) > 2 else None,
        judged_from=getattr(cfg, "evaluation_horizon_days", 28),
        chart=ui_charts.compare_chart(lines, signed_pct, label=(
            f"Growth since {ui_charts.day_label(date.fromisoformat(start))} in percent: "
            + ", ".join(s.name for s in lines))))


# ── The baseline's own page ───────────────────────────────────────────────────

@dataclass
class Baseline:
    change: float | None
    start: date | None
    valued: date | None
    rule: list[str]
    next_text: str
    rows: list[dict]
    cash: float


def next_rebalance(store: Any, today: date) -> str:
    from fundmgr.engine import rules_book
    due = rules_book.next_rebalance(store)
    if due == "now" or date.fromisoformat(due) <= today:
        return "due at the next check"
    day = date.fromisoformat(due)
    return f"{day:%a} {ui_charts.day_label(day)}" + (f" {day.year}" if day.year != today.year else "")


def baseline(book: tuple[dict, Any], today: date) -> Baseline:
    from fundmgr.engine import rules_book
    meta, store = book
    rule = rules_book.book_rule(store)
    picks = {p["ticker"]: p for p in rules_book._state(store).get("picks", [])}
    held = t._book("rules", "Rules", store, {k: p["name"] for k, p in picks.items()}, meta["currency_map"])
    rows = []
    for ticker in held.shares:
        pick = picks.get(ticker, {})
        rows.append({"ticker": ticker, "name": held.name(ticker), "weight": held.weight(ticker),
                     "why": f"up {pick['momentum_pct']:.0f} % · F-score {pick['fscore']}"
                     if pick.get("momentum_pct") is not None and pick.get("fscore") else ""})
    rows.sort(key=lambda r: -(r["weight"] or 0))
    return Baseline(
        change=100 * (held.nav / meta["capital_sek"] - 1) if held.nav and meta["capital_sek"] else None,
        start=date.fromisoformat(held.navs[0].date[:10]) if held.navs else None,
        valued=date.fromisoformat(held.navs[-1].date[:10]) if held.navs else None,
        rule=[f"Buys the {rule.size} companies whose price has risen most over 3, 6 and 12 months.",
              f"Each must be worth at least {rule.min_cap_msek:,.0f}M SEK and trade "
              f"{rule.min_turnover_msek:g}M SEK a day.",
              f"Each must pass {rule.min_fscore} of 9 checks of its accounts (the F-score), or that "
              "share of the ones that can be answered.",
              f"Equal shares of the money, looked at again every {rules_book.REBALANCE_DAYS} days.",
              "No AI takes part."],
        next_text=next_rebalance(store, today), rows=rows, cash=store.get_cash())


# ── The experiments ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Question:
    title: str
    ask: str
    copy_is: str                     # what the copy does differently
    above: str                       # what a figure above zero means
    ahead_is_yes: bool               # whether the copy winning answers `ask` with yes


QUESTIONS = {
    "no_lessons": Question(
        "Without lessons", "Do the lessons injected each week improve decisions?",
        "The copy runs without lessons.",
        "Above zero, the copy did better, so the lessons cost return.", False),
    "rules_shortlist": Question(
        "Formula’s shortlist", "Does the AI decide better from a formula’s shortlist than from the screener’s?",
        "The copy picks from the formula’s shortlist.",
        "Above zero, the copy did better, so the formula’s shortlist was the better one.", True),
    "guidance": Question(
        "New guidance", "Does an optimised guidance text beat the current prompt?",
        "The copy runs with the new guidance text.",
        "Above zero, the copy did better, so the new guidance was the better one.", True),
}

# The recorder's own refusals, said for the owner. Anything else is shown as it came.
_REASONS = (
    ("carried no lessons", "no lessons were in force"),
    ("no rules shortlist", "the formula had no shortlist ready"),
    ("the screener's own list", "the formula picked the same names as the screener"),
    ("does not match the frozen case",
     "the mandate or settings changed after the copy was made, so it has to be made again"),
    ("different incumbent", "the guidance changed after the copy was made, so it has to be made again"),
    ("requires a fresh case", "the run was too old to record, or older than the copy"),
    ("lacks frozen evaluation context", "the run did not save what a fair comparison needs"),
)
_CASE_PROBLEMS = {
    "recording_incomplete": "the comparison did not finish",
    "invalid_decision": "one side’s trades broke the fund’s limits",
    "missing_outcomes": "the period is over but its result has not been collected",
    "invalid": "the stored files do not add up",
}


def plain_reason(reason: str) -> str:
    for part, words in _REASONS:
        if part in reason:
            return words
    return reason if len(reason) <= 140 else reason[:139].rstrip() + "…"


@dataclass
class Run:
    """What became of the pair in one run."""
    when: datetime
    status: str                      # ran | skipped | failed | not created | not recorded
    reason: str = ""

    @property
    def day(self) -> date:
        return local_day(self.when)


@dataclass
class Pair:
    name: str
    q: Question
    status: str = "off"              # the latest run's, or off / not created / not run yet
    reason: str = ""
    recorded: int = 0                # runs with a registered pair in the current group
    separate: int = 0                # of those, not overlapping an earlier one
    scored: int = 0
    unscored: int = 0                # separate, over, and without a result
    metrics: dict | None = None
    periods: list[tuple[str, float]] = field(default_factory=list)
    first_end: date | None = None    # when the first open period closes
    older: list[str] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)

    @property
    def ahead(self) -> str:
        return f"{self.metrics['wins']} of {self.scored}" if self.metrics else ""

    @property
    def leaning(self) -> str:
        """'yes', 'no', 'mixed', or '' while there is too little to read a direction."""
        if self.scored < MIN_PERIODS or not self.metrics:
            return ""
        mean, median = self.metrics["mean_advantage_pp"], self.metrics["median_advantage_pp"]
        losses = self.scored - self.metrics["wins"] - self.metrics["ties"]
        if mean > 0 and median > 0 and self.metrics["wins"] > self.scored / 2:
            return "yes" if self.q.ahead_is_yes else "no"
        if mean < 0 and median < 0 and losses > self.scored / 2:
            return "no" if self.q.ahead_is_yes else "yes"
        return "mixed"

    @property
    def progress(self) -> str:
        if self.scored < MIN_PERIODS:
            return f"{self.scored} of {MIN_PERIODS} periods · too little to judge"
        return f"{self.scored} periods, {MIN_PERIODS} needed"

    @property
    def next_result(self) -> str:
        if not self.first_end:
            return ""
        return f"{'next' if self.scored else 'first'} result after {ui_charts.day_label(self.first_end)}"

    @property
    def row_line(self) -> str:
        """The one line under the title on the Evidence page."""
        if not self.recorded:
            return "nothing recorded yet"
        parts = [self.progress]
        if self.metrics:
            parts += [f"copy ahead {self.ahead}", pp(self.metrics["mean_advantage_pp"])]
        if self.leaning:
            parts.append(f"leaning {self.leaning}" if self.leaning != "mixed" else "mixed")
        elif self.next_result and self.status != "off":
            parts.append(self.next_result)
        return " · ".join(parts)

    @property
    def conclusion(self) -> str:
        if not self.scored:
            return "No period has a result yet."
        if self.scored < MIN_PERIODS:
            return (f"{_count(self.scored, 'period')} scored. That is too little to judge; "
                    f"{MIN_PERIODS} is the least that says anything.")
        said = {"yes": "Leaning yes: ", "no": "Leaning no: ", "mixed": "Mixed: "}[self.leaning]
        return (f"{said}the copy did better in {self.ahead} periods, "
                f"{pp(self.metrics['mean_advantage_pp'])} on average. Not a promotion: "
                "nothing is switched on from here.")


def pp(value: float, unit: bool = True) -> str:
    """'+0.5 pp'. Rounded first, so a hair under zero is not shown as −0.0."""
    shown = round(value, 1)
    sign = "+" if shown > 0 else "−" if shown < 0 else ""
    return f"{sign}{abs(shown):.1f}" + ("\u00a0pp" if unit else "")  # never split over two lines


_audits: dict[str, tuple[tuple, dict]] = {}


def _audit(directory: Path) -> dict:
    """`aggregate.audit_case`, which rebuilds a result from its archived prices, kept
    until the case's files change. Only a waiting case also changes by the calendar."""
    from fundmgr.engine.aggregate import audit_case
    stamp = tuple(sorted((str(p.relative_to(directory)), p.stat().st_mtime_ns, p.stat().st_size)
                         for p in directory.rglob("*") if p.is_file()))
    kept = _audits.get(str(directory))
    today = datetime.now(timezone.utc).date().isoformat()
    if not kept or kept[0] != stamp or kept[1]["status"] == "waiting" and kept[1]["end"] < today:
        kept = _audits[str(directory)] = (stamp, audit_case(directory))
    return copy.deepcopy(kept[1])


def load_evidence(cfg: Any) -> dict:
    """The aggregator's report; empty when no pair was ever recorded."""
    from fundmgr.engine.aggregate import aggregate_evidence
    from fundmgr.engine.forward import experiment_root
    try:
        root = experiment_root(cfg)
    except AttributeError:
        return {"groups": [], "cases": []}
    if not root.is_dir():
        return {"groups": [], "cases": []}
    return aggregate_evidence([root], min_periods=MIN_PERIODS, audit=_audit)


def pairs(cfg: Any, store: Any) -> list[Pair]:
    """Every known experiment, configured or not, then any variant this page has no words for."""
    from fundmgr.engine import experiments
    from fundmgr.engine.forward import read_health
    report, notes, runs = load_evidence(cfg), read_health(store), store.list_runs(200)
    shadow = getattr(cfg, "shadow", None)
    variants = list(getattr(shadow, "variants", []) or [])
    questions = dict(QUESTIONS)
    for name in variants:
        questions.setdefault(name, Question(
            name.replace("_", " ").capitalize(), experiments.VARIANTS.get(name, name),
            "The copy differs from the live prompt in this one way.",
            "Above zero, the copy did better.", True))
    on = set(variants) | ({"guidance"} if getattr(shadow, "candidate", None) else set())
    return [_pair(cfg, name, q, name in on, report, [n for n in notes if n["pair"] == name], runs)
            for name, q in questions.items()]


def _pair(cfg: Any, name: str, q: Question, on: bool, report: dict, notes: list[dict],
          runs: list[tuple[str, datetime]]) -> Pair:
    pair = Pair(name=name, q=q)
    variant = None if name == "guidance" else name
    cases = [c for c in report["cases"] if c.get("group") and c["identity"]["variant"] == variant
             and c["status"] != "duplicate"]
    by_group: dict[str, list[dict]] = {}
    for case in sorted(cases, key=lambda c: c["decision_time"]):
        by_group.setdefault(case["group"], []).append(case)
    order = sorted(by_group, key=lambda g: by_group[g][-1]["decision_time"], reverse=True)
    groups = {g["group"]: g for g in report["groups"]}
    if order:
        group = groups[order[0]]
        pair.recorded, pair.separate = len(by_group[order[0]]), group["selected_periods"]
        pair.scored, pair.metrics = group["scored_selected_periods"], group["metrics"]
        pair.unscored = group["matured_selected_periods"] - pair.scored
        chosen = [c for c in by_group[order[0]] if c["registration_hash"] in group["selected_registrations"]]
        pair.periods = [(ui_charts.day_label(date.fromisoformat(c["start"])),
                         c["score"]["candidate_advantage_pp"]) for c in chosen if c["status"] == "scored"]
        waiting = [date.fromisoformat(c["end"]) for c in chosen if c["status"] == "waiting"]
        pair.first_end = min(waiting, default=None)
    pair.older = [_older(by_group[g], groups[g]) for g in order[1:]]
    pair.runs = _runs(name, cases, notes, runs, on)
    known = [c for c in report["cases"] if c.get("group")]
    newest = max(known, key=lambda c: c["decision_time"], default=None)
    last = max(cases, key=lambda c: c["decision_time"], default=None)
    _set_status(cfg, pair, on, runs, outdated=bool(
        name == "guidance" and last
        and last["identity"].get("mandate_hash") != newest["identity"].get("mandate_hash")))
    return pair


def _older(cases: list[dict], group: dict) -> str:
    days = [local_day(c["decision_time"]) for c in (cases[0], cases[-1])]
    span = " to ".join(dict.fromkeys(ui_charts.day_label(d) for d in days))
    if not group["metrics"]:
        return f"{span}: {_count(len(cases), 'run')} recorded, no result"
    return (f"{span}: {_count(group['scored_selected_periods'], 'period')}, "
            f"copy {pp(group['metrics']['mean_advantage_pp'])}")


def _runs(name: str, cases: list[dict], notes: list[dict], runs: list[tuple[str, datetime]],
          on: bool) -> list[Run]:
    """The pair in each of the fund's runs, newest first, back to its first trace."""
    by_case = {c["run_id"]: c for c in cases}
    by_note = {n["run_id"]: n for n in notes}
    traced = [i for i, (run_id, _when) in enumerate(runs) if run_id in by_case or run_id in by_note]
    out = []
    for run_id, when in runs[:max(traced, default=-1) + 1]:
        case, note = by_case.get(run_id), by_note.get(run_id)
        run = Run(when=t.as_utc(when), status="ran")
        if case and case["status"] in _CASE_PROBLEMS:
            # The case is the later word: a pair recorded in the run can still fail.
            run.status = "failed" if case["status"] != "missing_outcomes" else "ran"
            run.reason = _CASE_PROBLEMS[case["status"]]
        elif not case and note:
            run.status = {"recorded": "ran", "not_created": "not created"}.get(note["status"], note["status"])
            run.reason = plain_reason(note.get("reason", ""))
        elif not case:
            if not on:
                continue
            run.status, run.reason = "not recorded", "the reason was only in that run’s log"
        out.append(run)
    return out[:RUNS_SHOWN]


def _set_status(cfg: Any, pair: Pair, on: bool, runs: list[tuple[str, datetime]],
                outdated: bool) -> None:
    from fundmgr.engine.forward import variant_path
    if not on:
        pair.status = "off"
        pair.reason = ("The mandate changed after this guidance was written, so it no longer fits. "
                       "It stays off until there is new guidance for the current mandate." if outdated else
                       "It is not switched on in the fund’s settings, so runs do not record it.")
        return
    if pair.name != "guidance" and not variant_path(cfg, pair.name).exists():
        pair.status = "not created"
        pair.reason = f"The copy has to be made once, with fund shadow-variant {pair.name}."
        return
    latest = pair.runs[0] if pair.runs else None
    if latest is None or not runs or latest.when != t.as_utc(runs[0][1]):
        pair.status = "not run yet"
        pair.reason = "It starts with the fund’s next run."
        return
    pair.status, pair.reason = latest.status, latest.reason


def pair_chart(pair: Pair) -> dict | None:
    """Bars from two periods on; one period is a sentence."""
    if len(pair.periods) < 2:
        return None
    return ui_charts.bar_chart(
        pair.periods, lambda v: pp(v, unit=False), value_label="Copy against the live run, points",
        label=f"{pair.q.title}: how far the copy was ahead in each period, in percentage points")


# ── Learnings ─────────────────────────────────────────────────────────────────

CATEGORIES = {"calibration": ("Calibration", "counted by the app"),
              "qualitative": ("From outcomes", "written by the AI")}


@dataclass
class Learnings:
    scored: int
    pending: int
    weeks: int
    thesis_pct: int
    paid: list[dict]                 # the segments of "Held or merely paid"
    paid_line: str
    lessons: list[dict]
    retired: list[dict]
    in_prompt: int

    def categories(self, rows: list[dict]) -> list[tuple[str, str]]:
        found = {row["category"]: row["label"] for row in rows}
        return [("", "All kinds"), *sorted(found.items())]


def _lesson(lesson: Any, in_prompt: bool = False) -> dict:
    label, by = CATEGORIES.get(lesson.category, (lesson.category.replace("_", " ").capitalize(), ""))
    return {"body": lesson.body, "category": lesson.category, "label": label, "by": by,
            "since": local_day(lesson.created_at),
            "runs": len(lesson.run_ids), "in_prompt": in_prompt}


def _paid(outcome: Any) -> bool:
    """The decision paid: what was bought or kept beat the index, what was sold did not."""
    return outcome.outperformed != (outcome.action == "sell")


def learnings(store: Any) -> Learnings:
    from fundmgr.engine.prompt import select_prompt_learnings
    outcomes = store.get_all_outcomes()
    scored = [o for o in outcomes if o.outperformed is not None]
    weeks = {date.fromisoformat(o.decision_date[:10]).isocalendar()[:2] for o in scored if o.decision_date}
    paid = [o for o in scored if _paid(o)]
    held = sum(o.thesis_verdict == "held" for o in paid)
    broke = sum(o.thesis_verdict == "broke" for o in paid)
    parts = [("held", "Paid, and the thesis held", held),
             ("broke", "Paid, though the thesis did not hold", broke),
             ("unknown", "Paid, thesis not settled", len(paid) - held - broke),
             ("lost", "Did not pay", len(scored) - len(paid))]
    unsettled = len(paid) - held - broke
    line = ""
    if paid:
        line = f"{len(paid)} of {len(scored)} decisions paid. "
        line += (f"For {unsettled} of those nobody can say yet whether the reason was right."
                 if unsettled > len(paid) / 2 else
                 f"In {held} of those the stated reason was also right.")
    active = store.get_active_learnings()
    chosen = {id(lesson) for lesson in select_prompt_learnings(active)}
    return Learnings(
        scored=len(scored), pending=len(outcomes) - len(scored), weeks=len(weeks),
        thesis_pct=round(100 * sum(bool((o.thesis or "").strip()) for o in scored) / len(scored)) if scored else 0,
        paid=[{"key": key, "label": label, "count": n} for key, label, n in parts if n],
        paid_line=line, lessons=[_lesson(lesson, id(lesson) in chosen) for lesson in active],
        retired=[_lesson(lesson) for lesson in store.get_retired_learnings()], in_prompt=len(chosen))
