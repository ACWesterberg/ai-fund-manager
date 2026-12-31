"""Slice 5 of the redesign: the Lab, its form, the running job, a run and its promotion."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fundmgr import paper
from fundmgr.engine import whatif
from fundmgr.state.store import Store
from fundmgr.web import auth, lab, today, today_actions, ui
from fundmgr.web import whatif as jobs
from tests.test_paper import FAKE_NATIVE

pytest_plugins = ["tests.test_paper", "tests.test_ui_today", "tests.test_whatif"]

NOW = datetime.now(timezone.utc)
LOGIN = ("fund", "test-only")
PRICED = next(t for t in FAKE_NATIVE if FAKE_NATIVE[t] and t.endswith(".ST"))
FORM = {"profile": "config_test.yaml", "amount": "250000", "runs": "2"}


@pytest.fixture(autouse=True)
def lab_home(fund: Store, profile: dict, monkeypatch: pytest.MonkeyPatch) -> Store:
    """A fund, one profile to generate from, a login, and no old runs."""
    monkeypatch.setenv("FUND_WEB_PASSWORD", "test-only")
    auth._failures.clear()
    return fund


def client() -> TestClient:
    app = FastAPI()
    app.include_router(ui.router)
    return TestClient(app, follow_redirects=False)


def page(url: str, status: int = 200) -> str:
    answer = client().get(url)
    assert answer.status_code == status, (url, answer.text[:300])
    return answer.text


def words(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def buy(ticker: str = PRICED, weight: float = 40, **over: Any) -> dict:
    return {"ticker": ticker, "name": f"{ticker} AB", "side": "buy", "approved": True, "target_weight_pct": weight,
            "sek_estimate": 40_000, "confidence": .7, "thesis": "It <b>grows</b>.", "region": "nordics",
            "style": "quality", **over}


def store_run(*actions: dict, made: datetime = NOW, code: str = "abc123", **over: Any) -> str:
    run_id = f"whatif-{made:%Y-%m-%d}-{code}"
    whatif.write_json(whatif.WHATIF_DIR / f"{run_id}.json", {
        "id": run_id, "created_at": made.strftime("%Y-%m-%d %H:%M UTC"), "elapsed_s": 300,
        "profile": {"config": "config_test.yaml", "name": "🧪 Test Fund", "capital_sek": 100_000,
                    "benchmark": "^OMXSPI"},
        "deployment": {"placed_sek": 100_000, "full_deploy": True},
        "model": {"provider": "openai", "model_id": "gpt-5.6-sol", "n_runs": 3},
        "invested_pct": 92, "market_summary": "Rates <i>fall</i>.", "actions": list(actions), **over})
    return run_id


def nordic_mix(achieved: float, status: str) -> dict:
    return {"targets": {"nordics": 50}, "tolerance_pct": 10, "rows": [
        {"code": "nordics", "label": "Nordics", "target_pct": 50, "achieved_pct": achieved,
         "floor_pct": 40, "ceiling_pct": 60, "status": status}]}


def slot(monkeypatch: pytest.MonkeyPatch, **over: Any) -> dict:
    job = {"id": "job1", "status": "running", "result": None, "error": None, "run_id": None,
           "params": jobs.GenerateRequest(profile="config_test.yaml", n_runs=3).model_dump(),
           "started": time.time() - 120, "finished": None, "stage": "model", "done": 1, "total": 3, **over}
    monkeypatch.setattr(jobs, "_job", job)
    return job


def wait_for(check: Any) -> None:
    for _ in range(200):
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("it never happened")


# ── The main page ─────────────────────────────────────────────────────────────

def test_an_empty_lab_says_what_will_fill_it() -> None:
    text = words(page("/ui/lab"))
    assert "No runs yet" in text and "New generation" in text and "none promoted" in text


def test_runs_are_listed_newest_first_with_what_became_of_them() -> None:
    store_run(buy(), made=NOW - timedelta(days=9), code="aaaaaa")
    store_run(made=NOW, code="bbbbbb")
    text = words(page("/ui/lab"))
    assert text.index("no buys") < text.index("not promoted")
    assert "Test Fund" in text and "100,000" in text


def test_all_runs_have_their_own_page() -> None:
    for i in range(7):
        store_run(buy(), code=f"00000{i}")
    assert page("/ui/lab").count("lab-row\"") == 5
    assert page("/ui/lab/runs").count("lab-row\"") == 7


def test_a_damaged_result_does_not_take_the_page_down() -> None:
    store_run(buy())
    (whatif.WHATIF_DIR / "whatif-2026-01-01-ffffff.json").write_text('{"id": "whatif-2026-01-01-ffffff"}')
    (whatif.WHATIF_DIR / "whatif-2026-01-02-ffffff.json").write_text("{")
    assert page("/ui/lab").count("lab-row\"") == 1
    page("/ui/lab/run/whatif-2026-01-01-ffffff", 404)


# ── The form ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("step,shows", [(1, "Which fund’s way"), (2, "Runs"), (3, "Regions"), (4, "How fast to buy")])
def test_each_step_shows_its_part_and_carries_the_rest(step: int, shows: str) -> None:
    html = page(f"/ui/lab/new?profile=config_test.yaml&amount=250000&region_nordics=30&step={step}")
    assert shows in html and f"Step {step} of 4" in html
    names = re.findall(r'name="(\w+)"', html)
    for name in ("profile", "amount", "region_nordics"):
        assert name in names, name


@pytest.mark.parametrize("step", ["9", "x", "", "²", "-1"])
def test_a_strange_step_is_the_first(step: str) -> None:
    assert "Step 1 of 4" in page(f"/ui/lab/new?step={step}")


def test_enter_goes_on_and_back_does_not_check() -> None:
    html = page("/ui/lab/new?step=2")
    assert html.index('value="3"') < html.index("formnovalidate")


@pytest.mark.parametrize("sent,step,says", [
    ({"amount": "lots"}, 1, "Write a whole amount in SEK"),
    ({"amount": "100,5"}, 1, "Write a whole amount in SEK"),
    ({"amount": "0"}, 1, "Write a whole amount in SEK"),
    ({"runs": "50"}, 2, "Choose 1 to 5 runs"),
    ({"model": "openai/made-up"}, 2, "not offered here"),
    ({"region_nordics": "many"}, 3, "A number from 0 to 100"),
    ({"region_nordics": "70", "region_north_america": "60"}, 3, "Adds up to 130 %"),
    ({"style_tolerance": "x"}, 3, "A number from 0 to 100"),
    ({"brief": "x" * 1001}, 3, "At most 1,000 characters"),
])
def test_a_mistake_opens_the_step_it_is_on(sent: dict, step: int, says: str) -> None:
    answer = client().post("/ui/lab/new", data=FORM | sent)
    assert answer.status_code == 400
    assert f"Step {step} of 4" in answer.text and says in answer.text
    assert jobs.last_job() is None


def test_the_last_step_says_what_it_will_ask_and_how_long_it_takes() -> None:
    store_run(buy())
    text = words(page("/ui/lab/new?profile=config_test.yaml&runs=3&step=4"))
    assert "3 times" in text and "usually 5 minutes" in text and "buys nothing" in text


def test_the_form_reaches_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict] = []
    monkeypatch.setattr(jobs, "generate_whatif", lambda **k: seen.append(k) or {"id": "x"})
    answer = client().post("/ui/lab/new", data=FORM | {
        "model": "openai/gpt-5.6-sol", "region_nordics": "30", "region_tolerance": "5", "style_quality": "0",
        "brief": " fewer banks ", "deploy": "staged", "refresh": "no", "macro": ["no", "yes"], "plan": ["no", "yes"]})
    assert answer.status_code == 303 and answer.headers["location"] == "/ui/lab/job"
    wait_for(lambda: seen)
    sent = {k: v for k, v in seen[0].items() if k != "progress"}
    assert sent == {
        "config_name": "config_test.yaml", "provider": "openai", "model_id": "gpt-5.6-sol", "n_runs": 2,
        "include_macro": True, "capital_sek": 250000.0, "deploy_full": False, "refresh_prices": False,
        "monitoring_plan": True, "region_targets": {"nordics": 30.0}, "region_tolerance_pct": 5.0,
        "style_targets": {"quality": 0.0}, "style_tolerance_pct": 10.0, "style_brief": "fewer banks"}


def test_a_second_generation_waits_for_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    slot(monkeypatch)
    answer = client().post("/ui/lab/new", data=FORM)
    assert answer.status_code == 409 and "Another generation is running" in answer.text


def test_another_fund_brings_its_own_model_and_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 1 carries the first fund's; they must not follow to the one picked there."""
    one, = whatif.list_profiles()
    other = one | {"config": "config_other.yaml", "default_provider": "anthropic", "default_model": "claude-opus-5-5",
                   "default_n_samples": 2}
    monkeypatch.setattr(whatif, "list_profiles", lambda: [one, other])
    first = page("/ui/lab/new")
    sent = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', first))
    assert sent["chosen_for"] == one["config"] and sent["runs"] == "3"
    picked = lab.read_form(sent | {"profile": "config_other.yaml"}, 2)
    assert picked and (picked.values["model"], picked.values["runs"]) == ("anthropic/claude-opus-5-5", "2")
    kept = lab.read_form(sent | {"profile": one["config"], "runs": "5"}, 2)
    assert kept and kept.values["runs"] == "5"


def test_a_retired_model_still_has_a_name() -> None:
    assert lab.model_name("claude-opus-4-8") == "Claude Opus 4.8"
    assert lab.model_name("some-local-model") == "some-local-model"


def test_an_amount_typed_right_is_kept_when_something_else_is_wrong() -> None:
    setup = lab.read_form(FORM | {"region_nordics": "x"}, 4)
    assert setup and setup.request is None and setup.amount == 250_000


# ── The job ───────────────────────────────────────────────────────────────────

def test_a_running_job_shows_its_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    slot(monkeypatch)
    text = words(page("/ui/lab/job"))
    assert "Running, step 4 of 5" in text and "3 times · 1 back" in text and "usually a few minutes" in text
    assert "step 4 of 5 · 2 min" in words(page("/ui/lab"))


def test_a_finished_job_leads_to_its_run(monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = store_run(buy())
    slot(monkeypatch, status="done", run_id=run_id)
    assert client().get("/ui/lab/job").headers["location"] == f"/ui/lab/run/{run_id}"


def test_with_no_job_there_is_nothing_to_follow() -> None:
    assert client().get("/ui/lab/job").headers["location"] == "/ui/lab"


def test_a_failed_job_says_why_and_offers_the_same_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    slot(monkeypatch, status="error", error="No key for <openai>")
    html = page("/ui/lab/job")
    assert "No key for &lt;openai&gt;" in html
    again = re.search(r'href="([^"]*/lab/new\?[^"]*)"', html)
    assert again
    sent = parse_qs(urlsplit(again.group(1).replace("&amp;", "&")).query)
    assert sent["profile"] == ["config_test.yaml"] and sent["runs"] == ["3"] and sent["step"] == ["4"]
    assert "Test Fund 100k failed" in words(page("/ui/lab"))


def test_stopping_abandons_the_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    go, ended = threading.Event(), threading.Event()

    def generate(progress: Any, **_: Any) -> dict:
        try:
            progress("screen", 0, 0)
            go.wait(5)
            progress("model", 0, 3)
            raise AssertionError("it went on after it was stopped")
        finally:
            ended.set()
    monkeypatch.setattr(jobs, "generate_whatif", generate)
    client().post("/ui/lab/new", data=FORM)
    job = jobs.last_job()
    assert job
    answer = client().post("/ui/lab/job", data={"job_id": job["id"]})
    assert "Stopped. Nothing was stored." in page(answer.headers["location"])
    go.set()
    assert ended.wait(5)
    wait_for(lambda: jobs.last_job()["status"] == "stopped")
    assert client().get("/ui/lab/job").headers["location"] == "/ui/lab"


def test_stopping_too_late_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    slot(monkeypatch, status="done", run_id="x")
    answer = client().post("/ui/lab/job", data={"job_id": "job1"})
    assert "already done" in page(answer.headers["location"])


def test_a_restart_leaves_a_job_that_was_cut_short(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs._keep(slot(monkeypatch))
    monkeypatch.setattr(jobs, "_job", None)
    assert jobs.CUT_SHORT in page("/ui/lab/job")


# ── One run ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("achieved,status,headline", [
    (53, "on_target", "Inside the target mix"), (20, "short", "Outside the target mix")])
def test_the_headline_answers_whether_the_mix_was_met(achieved: float, status: str, headline: str) -> None:
    text = words(page(f"/ui/lab/run/{store_run(buy(), regions=nordic_mix(achieved, status))}"))
    assert headline in text and "target 50 ± 10" in text


def test_the_models_words_are_text_and_never_markup() -> None:
    html = page(f"/ui/lab/run/{store_run(buy(), notes='<script>x</script>')}")
    assert "Rates &lt;i&gt;fall&lt;/i&gt;." in html and "It &lt;b&gt;grows&lt;/b&gt;." in html
    assert "<script>x" not in html and "The models’ words" in html


def test_a_run_with_no_buys_cannot_be_promoted() -> None:
    run_id = store_run(buy(approved=False, reason="Below the smallest trade"))
    html = page(f"/ui/lab/run/{run_id}?promote=1")
    assert "Nothing to buy" in html and "Below the smallest trade" in html
    assert "Promote" not in html


def test_an_old_run_without_the_newer_fields_opens() -> None:
    run_id = store_run(buy(region=None, style=None))
    path = whatif.WHATIF_DIR / f"{run_id}.json"
    raw = json.loads(path.read_text())
    for key in ("deployment", "invested_pct", "elapsed_s", "market_summary"):
        del raw[key]
    path.write_text(json.dumps(raw))
    assert "100,000 SEK" in page(f"/ui/lab/run/{run_id}")


def test_rerun_fills_in_how_it_was_made() -> None:
    run = lab.find_run(store_run(buy(), regions=nordic_mix(50, "on_target"), monitoring_plan=True))
    assert run
    setup = lab.read_form({k: v[0] for k, v in parse_qs(urlsplit(lab.again_url(run)).query).items()}, 4)
    assert setup and setup.step == 4 and setup.request
    assert setup.request.region_targets == {"nordics": 50} and setup.request.monitoring_plan
    assert setup.request.n_runs == 3 and setup.request.deploy_full


@pytest.mark.parametrize("bad", ["nope", "whatif-2026-01-01-abcdef", "..%2f..%2fsecrets"])
def test_an_unknown_run_is_404(bad: str) -> None:
    page(f"/ui/lab/run/{bad}", 404)


# ── Promotion ─────────────────────────────────────────────────────────────────

def promote(run_id: str, **sent: str) -> Any:
    return client().post(f"/ui/lab/run/{run_id}/promote",
                         data={"kind": "paper", "name": "Defensive", "password": "test-only"} | sent)


def test_the_sheet_has_no_default_and_names_what_is_unwatched() -> None:
    html = page(f"/ui/lab/run/{store_run(buy())}?promote=1")
    sheet = html[html.index("<dialog"):]
    assert "checked" not in sheet and "There is no default" in sheet
    assert "1 of 1 names has no kill criterion" in sheet and PRICED in sheet


@pytest.mark.parametrize("sent,says", [
    ({"kind": ""}, "Choose real or paper."), ({"kind": "both"}, "Choose real or paper."),
    ({"name": "  "}, "Give it a name."), ({"name": "x" * 81}, "At most 80 characters."),
    ({"password": "wrong"}, "data-promote")])
def test_nothing_is_made_until_everything_is_right(sent: dict, says: str, paper_dir: Path) -> None:
    answer = promote(store_run(buy()), **sent)
    assert answer.status_code == 200 and says in answer.text and 'aria-invalid="true"' in answer.text or "kind" in sent
    assert says in answer.text and not list(paper_dir.glob("*.db"))


def test_a_wrong_choice_does_not_use_up_a_password_attempt() -> None:
    promote(store_run(buy()), kind="", password="wrong")
    assert not any(auth._failures.values())


def test_promoting_as_paper_opens_the_book_at_market_prices() -> None:
    run_id = store_run(buy())
    answer = promote(run_id)
    assert answer.status_code == 303, words(answer.text)[-600:]
    text = words(page(answer.headers["location"]))
    assert "Defensive is now a paper sleeve." in text and "Open the sleeve" in text
    meta, store = paper.open_portfolio("defensive")
    assert meta["kind"] == "paper" and store.get_positions()
    assert "1 promoted" in words(page("/ui/lab"))


def test_promoting_as_real_buys_nothing() -> None:
    run_id = store_run(buy())
    answer = promote(run_id, kind="live")
    assert "is now a real sleeve" in page(answer.headers["location"])
    meta, store = paper.open_portfolio("defensive")
    assert meta["kind"] == "live" and not store.get_positions()


def test_a_run_is_promoted_once_until_its_sleeve_is_gone(paper_dir: Path) -> None:
    run_id = store_run(buy())
    promote(run_id)
    assert "already a sleeve" in page(promote(run_id, name="Another").headers["location"])
    with pytest.raises(ValueError, match="already the sleeve Defensive"):
        lab.promote(run_id, lab.Promotion("paper", "Another"))
    (paper_dir / "defensive.db").unlink()
    run = lab.find_run(run_id)
    assert run and run.sleeve is None


def test_a_name_in_use_is_refused_before_anything_is_made() -> None:
    promote(store_run(buy(), code="aaaaaa"))
    assert "already a book with that name" in promote(store_run(buy(), code="bbbbbb")).text


def test_a_price_feed_that_fails_is_shown_in_the_sheet(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(**_: Any) -> None:
        raise RuntimeError("no prices today")
    monkeypatch.setattr(paper, "create_portfolio", fail)
    answer = promote(store_run(buy()))
    assert "no prices today" in answer.text and 'value="Defensive"' in answer.text


def test_a_recent_password_is_not_asked_again() -> None:
    one = client()
    run_id = store_run(buy(), code="aaaaaa")
    one.post(f"/ui/lab/run/{run_id}/promote", data={"kind": "paper", "name": "One", "password": "test-only"})
    other = store_run(buy(), code="bbbbbb")
    html = one.get(f"/ui/lab/run/{other}?promote=1").text
    assert 'type="password"' not in html
    assert one.post(f"/ui/lab/run/{other}/promote", data={"kind": "paper", "name": "Two"}).status_code == 303


# ── Today ─────────────────────────────────────────────────────────────────────

def test_a_ready_run_is_on_today_until_seen() -> None:
    run_id = store_run(buy())
    item = f"lab-{run_id}"
    assert [i.id for i in today.build().items] == [item]
    html = page(f"/ui/?item={item}")
    assert "Test Fund 100k ready" in html and f"/ui/lab/run/{run_id}" in html
    view = today.build()
    today_actions.seen(view, view.items[0], "")
    assert today.build().items == []


def test_an_old_or_promoted_run_is_not_news() -> None:
    store_run(buy(), made=NOW - timedelta(days=8), code="aaaaaa")
    promote(store_run(buy(), code="bbbbbb"))
    assert today.build().items == []


def test_a_failed_generation_is_on_today(monkeypatch: pytest.MonkeyPatch) -> None:
    slot(monkeypatch, status="error", error="No key")
    assert [i.title for i in today.build().items] == ["Test Fund 100k failed"]
    assert "No key" in page("/ui/?item=lab-job1")


# ── The engine's own reports ──────────────────────────────────────────────────

def test_the_engine_reports_the_steps_it_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    from fundmgr.engine.schema import Action
    from tests.test_whatif import _stub_consensus

    seen: list[str] = []
    monkeypatch.setattr(whatif, "call_llm_consensus", lambda system, user, cfg, on_sample=None: _stub_consensus(
        [Action(ticker="ALFA.ST", name="Alfa AB", side="buy", target_weight_pct=15, sek_estimate=15000,
                confidence=.8, thesis="good")])(system, user, cfg))
    whatif.generate_whatif("config_test.yaml", include_macro=False, refresh_prices=False,
                           progress=lambda stage, done, total: seen.append(stage))
    assert list(dict.fromkeys(seen)) == ["screen", "model", "rules"]
