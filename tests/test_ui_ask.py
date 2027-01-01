"""Slice 6 of the redesign: Ask, from a card to an answer that is kept."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from html import unescape
from typing import Any

import pytest

from fundmgr import accounts
from fundmgr.engine import client as llm
from fundmgr.state.models import Transaction
from fundmgr.state.store import Store
from fundmgr.web import ask, auth, today
from tests.test_ui_lab import buy, store_run
from tests.test_ui_more import client, page, words

pytest_plugins = ["tests.test_paper", "tests.test_ui_today", "tests.test_whatif"]

HOLDING = "holding:fund:IVSO.ST"


class Model:
    """Stands in for the model. Questions wait until `run`, as they do for a real one."""

    def __init__(self) -> None:
        self.waiting: list[tuple[int, int, int]] = []
        self.prompts: list[str] = []
        self.say: Any = ask.Answer(answer="It holds <b>30</b> shares.", based_on=["Position"], beyond_app=False)

    def call(self, system: str, prompt: str, cfg: Any, schema: type, **_kw: Any) -> tuple[Any, str]:
        assert schema is ask.Answer and cfg.llm.n_samples == 1
        self.prompts.append(prompt)
        if isinstance(self.say, Exception):
            raise self.say
        return self.say, ""

    def start(self, thread_id: int, message_id: int, attempt: int) -> None:
        if attempt:
            self.waiting.append((thread_id, message_id, attempt))

    def run(self) -> None:
        while self.waiting:
            ask._work(*self.waiting.pop(0))


@pytest.fixture(autouse=True)
def model(fund: Store, profile: dict, monkeypatch: pytest.MonkeyPatch) -> Model:
    """A whole config on the fund, since the model's settings are read from it."""
    from dataclasses import replace

    from fundmgr.config import load_config
    monkeypatch.setenv("FUND_WEB_PASSWORD", "test-only")
    auth._failures.clear()
    cfg = replace(load_config(), universe_path=fund.cfg.universe_path, montrose=fund.cfg.montrose)
    monkeypatch.setattr(today, "deps", lambda: (cfg, fund))
    fake = Model()
    monkeypatch.setattr(llm, "call_llm", fake.call)
    monkeypatch.setattr(ask, "_start", fake.start)
    return fake


def post(url: str = "/ui/ask", **form: str) -> Any:
    return client().post(url, data=form)


def asked(question: str = "What is the plan?", about: str = HOLDING, **form: str) -> str:
    answer = post(question=question, about=about, **form)
    assert answer.status_code == 303, answer.text[:400]
    return answer.headers["location"]


# ── What can be asked about ───────────────────────────────────────────────────

def test_every_subject_resolves_and_has_its_own_suggestions(fund: Store, review: str) -> None:
    slug, _log = accounts.create_account("Svenska", {"holdings": [
        {"ticker": "VOLV-B.ST", "name": "Volvo B", "shares": 10, "avg_cost_sek": 250}]})
    run = store_run(buy())
    keys = [f"page:{p}" for p in ("today", "portfolio", "evidence", "lab", "trades", "universe", "prompt")]
    keys += ["comparison", HOLDING, f"holding:{slug}:VOLV-B.ST", "book:fund", f"book:{slug}", "learnings", f"run:{run}",
             f"item:{review}"]
    for key in keys:
        ctx = ask.resolve(key)
        assert ctx is not None, key
        assert ctx.key == key and ctx.title and ctx.facts and len(ctx.suggestions) == 3, key
        assert page(ctx.href), key


@pytest.mark.parametrize("key", ["", "nope", "nope:1", "page:nope", "holding:fund:NOPE", "book:nope", "item:x",
                                 "pair:nope", "lesson:nope", "run:../../etc/passwd"])
def test_a_subject_that_is_not_there_is_none(key: str) -> None:
    assert ask.resolve(key) is None


def test_every_ask_link_on_the_pages_opens(review: str) -> None:
    run = store_run(buy())
    seen = set()
    for url in ("/ui/", f"/ui/?item={review}", "/ui/portfolio", "/ui/holdings", "/ui/holding/fund/IVSO.ST",
                "/ui/evidence", "/ui/evidence/learnings", "/ui/lab", f"/ui/lab/run/{run}", "/ui/more", "/ui/trades",
                "/ui/universe", "/ui/prompt", "/ui/settings"):
        found = {unescape(a) for a in re.findall(r'href="(/ui/ask[^"]*)"', page(url))}
        assert found, url
        seen |= found
    for link in seen:
        assert "no longer in the app" not in page(link), link


def test_a_subject_that_is_gone_can_still_be_asked_around() -> None:
    html = page("/ui/ask?about=holding:fund:NOPE")
    assert "no longer in the app" in html and 'name="about" value=""' in html


# ── A question and its answer ─────────────────────────────────────────────────

def test_a_question_waits_and_is_then_answered(model: Model) -> None:
    url = asked()
    waiting = page(url)
    assert f'data-ask-pending="{url}"' in waiting and "What is the plan?" in waiting
    model.run()
    done = page(url)
    assert "data-ask-pending" not in done and "It holds &lt;b&gt;30&lt;/b&gt; shares." in done
    assert "Based on: Position" in words(done)
    assert "[Position] 30 shares of Invisio" in model.prompts[0]
    assert model.prompts[0].endswith("Question: What is the plan?")


def test_only_facts_that_were_given_are_named_as_the_source(model: Model) -> None:
    model.say = ask.Answer(answer="Probably.", based_on=["Invented", "[Position]"], beyond_app=True)
    url = asked()
    model.run()
    said = words(page(url))
    assert "Based on: Position ; and general knowledge, which may be old" in said.replace("Position;", "Position ;")
    assert "Invented" not in said


def test_a_follow_up_carries_the_conversation(model: Model) -> None:
    url = asked()
    model.run()
    assert post(url, question="And then?").headers["location"] == url
    model.run()
    assert "Earlier in this conversation:\nQuestion: What is the plan?" in model.prompts[1]
    assert page(url).count('class="ask-question"') == 2


def test_marked_text_goes_along_and_is_shown(model: Model) -> None:
    url = asked(selected="a <i>kill</i>\n criterion")
    model.run()
    assert "<<<a <i>kill</i> criterion>>>" in model.prompts[0]
    assert "a &lt;i&gt;kill&lt;/i&gt; criterion</blockquote>" in page(url)


def test_a_failure_keeps_the_question_and_can_be_retried(model: Model) -> None:
    model.say = llm.LLMError("no key")
    url = asked()
    model.run()
    failed = page(url)
    assert "The model isn’t answering." in failed and "no key" not in failed
    model.say = ask.Answer(answer="Now it works.", based_on=[], beyond_app=False)
    assert post(f"{url}/retry").headers["location"] == url
    model.run()
    assert "Now it works." in page(url) and ask.used_today() == 2


def test_a_slow_first_try_cannot_overwrite_the_retry(model: Model, monkeypatch: pytest.MonkeyPatch) -> None:
    url = asked()
    late = model.waiting.pop()
    later = ask._now() + ask.GIVE_UP + timedelta(seconds=1)
    monkeypatch.setattr(ask, "_now", lambda: later)
    assert "The model isn’t answering." in page(url)
    post(f"{url}/retry")
    ask._work(*late)
    assert "data-ask-pending" in page(url)
    model.run()
    assert "data-ask-pending" not in page(url)


# ── What is refused ───────────────────────────────────────────────────────────

def test_questions_that_cannot_be_asked_are_not_stored(model: Model) -> None:
    assert "Write a question first." in post(question="  ", about=HOLDING).text
    long = "x" * (ask.MAX_QUESTION + 1)
    refused = post(question=long, about=HOLDING).text
    assert "under 500 characters" in refused and long in refused  # what was typed is still there
    assert ask.question_count() == 0 and not model.waiting


def test_one_question_at_a_time(model: Model) -> None:
    asked()
    assert "still being answered" in post(question="Another?").text
    model.run()
    asked("Another?")


def test_the_daily_cap_keeps_the_question(model: Model, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FUND_ASK_DAILY_CAP", "1")
    asked()
    model.run()
    url = asked("One more?")
    assert not model.waiting and "Today’s 1 questions are used." in page(url)
    monkeypatch.setenv("FUND_ASK_DAILY_CAP", "2")
    post(f"{url}/retry")
    model.run()
    assert "It holds" in page(url)


def test_a_conversation_that_never_was_is_a_404() -> None:
    page("/ui/ask/99", status=404)
    assert post("/ui/ask/99", question="Hello?").status_code == 404


# ── Read again later ──────────────────────────────────────────────────────────

def test_an_old_answer_says_what_has_changed_since(fund: Store, model: Model) -> None:
    url = asked()
    model.run()
    assert "Changed since" not in page(url)
    fund.record_review("IVSO.ST", "stop_review", "trim", confidence=0.7, trim_pct=50, votes={"trim": 5}, n_samples=5,
                       rationale="Margins fell.", what_changed="Order intake")
    assert "Changed since: now" in page(url)
    fund.apply_fill(Transaction("IVSO.ST", "sell", 30, 200.0, 0.0, "fill", datetime.utcnow()))
    assert "This is no longer in the app." in page(url)


def test_the_history_is_searched(model: Model) -> None:
    assert "No questions yet" in page("/ui/ask/history")
    for question, about in (("What is the plan?", HOLDING), ("Is the AI <b>good</b>?", "")):
        asked(question, about)
        model.run()
    every = page("/ui/ask/history")
    assert every.index("Is the AI &lt;b&gt;good") < every.index("What is the plan?")
    found = page("/ui/ask/history?q=invisio+plan")
    assert "What is the plan?" in found and "Is the AI" not in found
    assert "No question matches" in page("/ui/ask/history?q=zzz")


# ── The sheet on another page ─────────────────────────────────────────────────

def test_the_sheet_gets_only_its_own_part(model: Model) -> None:
    part = page(f"/ui/ask?part=1&about={HOLDING}")
    assert part.count("data-ask-part") == 1 and "<html" not in part and 'id="ask-title"' in part
    answer = client().post("/ui/ask?part=1", data={"question": "Why?", "about": HOLDING})
    assert answer.headers["location"].endswith("?part=1")
    model.run()
    assert "<html" not in page(answer.headers["location"])
