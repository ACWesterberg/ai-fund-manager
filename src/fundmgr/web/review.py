"""Run a review: ask the model to go through an account, or where new money could go.

The job is the old account page's own (`web/paper.py`), one at a time for the whole app.
It knows when it started and whether it is done, and nothing about the steps between.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fundmgr.engine import sleeve_review
from fundmgr.vision.portfolio_photo import to_float
from fundmgr.web import paper as paper_web
from fundmgr.web import today as t

MAX_BRIEF = 1000
# (field, label, unit, smallest, largest)
LIMITS = (("max_position_pct", "Most in one stock", "%", 1, 100), ("min_cash_pct", "Keep cash at least", "%", 1, 100),
          ("max_turnover_pct", "Most to trade", "%", 1, 100), ("max_positions", "Most holdings", "", 1, 100))


@dataclass
class Setup:
    values: dict[str, str]
    usual: dict[str, str]            # the limits when a field is left empty
    default_model: str
    errors: dict[str, str] = field(default_factory=dict)
    problem: str = ""
    request: paper_web.ReviewRequest | None = None


def _shown(value: Any) -> str:
    return "" if value is None else f"{value:g}"


def setup(book: t.Book, form: dict[str, str] | None = None) -> Setup:
    stored = sleeve_review.review_defaults(book.store)
    try:
        cfg = sleeve_review.load_profile_config(stored["config"])
        usual = {k: _shown(getattr(cfg.risk, k)) for k, *_ in LIMITS}
        default_model = f"{cfg.llm.provider}/{cfg.llm.model_id}"
    except Exception:
        usual, default_model = {}, ""
    start = {"model": default_model, "runs": "1", "brief": stored["styles"].get("brief") or "", "ideas": "",
             **{k: _shown(stored["risk"].get(k)) for k, *_ in LIMITS}}
    out = Setup({**start, **{k: v.strip() for k, v in (form or {}).items() if k in start}}, usual, default_model)
    if form is not None:
        _check(out, stored)
    return out


def _check(s: Setup, stored: dict) -> None:
    models = {f"{m['provider']}/{m['model_id']}" for m in sleeve_review.MODEL_OPTIONS}
    model = s.values["model"]
    if model not in models | {"", s.default_model}:
        s.errors["model"] = "Choose one of the models."
    runs = s.values["runs"]
    if runs not in {str(n) for n in range(1, sleeve_review.MAX_RUNS + 1)}:
        s.errors["runs"] = f"Between 1 and {sleeve_review.MAX_RUNS}."
    risk = {}
    for name, label, _unit, low, high in LIMITS:
        text = s.values[name]
        if not text:
            continue
        value = to_float(text)
        if value is None or not low <= value <= high or name == "max_positions" and value != int(value):
            s.errors[name] = f"{label}: between {low} and {high}, or empty."
        else:
            risk[name] = value
    if len(s.values["brief"]) > MAX_BRIEF:
        s.errors["brief"] = f"At most {MAX_BRIEF} characters."
    ideas = None
    if s.values["ideas"]:
        ideas = to_float(s.values["ideas"])
        if ideas is None or not 0 < ideas <= 100_000_000:
            s.errors["ideas"] = "Write the amount in SEK, or leave it empty for a review."
    if s.errors:
        return
    provider, _, model_id = model.partition("/")
    chosen = model in models and model != s.default_model
    # Regions and styles are sent as they stand: the engine reads an empty mix as "remove it".
    s.request = paper_web.ReviewRequest(
        config=stored["config"], country=stored["country"], provider=provider if chosen else None,
        model_id=model_id if chosen else None, n_runs=int(runs), risk=risk,
        region_targets=stored["regions"].get("targets") or {},
        region_tolerance_pct=stored["regions"].get("tolerance_pct"),
        style_targets=stored["styles"].get("targets") or {},
        style_tolerance_pct=stored["styles"].get("tolerance_pct"), style_brief=s.values["brief"], ideas_sek=ideas)


@dataclass
class Job:
    id: str
    slug: str
    status: str                      # running | done | error
    started: datetime
    minutes: int
    ideas: float | None
    runs: int
    run_id: str
    error: str


def job(slug: str) -> Job | None:
    with paper_web._review_lock:
        j = dict(paper_web._review_job or {})
    if j.get("slug") != slug:
        return None
    started = datetime.fromtimestamp(j["started"], timezone.utc)
    return Job(j["id"], slug, j["status"], started, int((datetime.now(timezone.utc) - started).total_seconds() // 60),
               j["params"].get("ideas_sek"), j["params"].get("n_runs") or 1, (j.get("result") or {}).get("id") or "",
               str(j.get("error") or "")[:300])
