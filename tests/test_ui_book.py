"""A book's page, its runs, recording a fill, reviews, and the pages not connected yet."""
# ruff: noqa: F811
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from fundmgr import paper
from fundmgr.engine import sleeve_review
from fundmgr.state.models import NavPoint, RecommendationLog, Transaction
from fundmgr.state.store import Store
from fundmgr.web import book as book_view
from fundmgr.web import paper as paper_web
from fundmgr.web import review
from tests.test_ui_more import LOGIN, VOLV, account, client, home, page, planned, words  # noqa: F401

pytest_plugins = ["tests.test_paper", "tests.test_ui_today"]
DAY = date.today().isoformat()


def action(ticker: str, side: str, sek: float, confidence: float = 0.7, **more: object) -> dict:
    return {"ticker": ticker, "side": side, "target_weight_pct": 5.0, "sek_estimate": sek, "confidence": confidence,
            "thesis": f"Why {ticker} <b>now</b>", **more}


def save_run(store: Store, run_id: str, at: datetime, wanted: list[dict], cut: dict[str, str] | None = None,
             asked: int = 5, answered: int = 5) -> None:
    cut = cut or {}
    store.save_recommendation(RecommendationLog(
        run_id=run_id, timestamp=at, prompt_snapshot="{}",
        llm_response=json.dumps({"market_summary": "Calm <i>markets</i>", "notes": "Thin data", "actions": wanted}),
        guardrail_log=json.dumps([{"ticker": a["ticker"], "side": a["side"],
                                   "status": "REJECTED" if a["ticker"] in cut else "APPROVED",
                                   "reason": cut.get(a["ticker"], "ok")} for a in wanted]),
        actions_json=json.dumps([a for a in wanted if a["ticker"] not in cut]),
        sampling_log=json.dumps({"requested": asked, "succeeded": answered, "errors": [],
                                 "samples": [{"actions": wanted}] * 3 + [{"actions": []}] * 2})))


@pytest.fixture
def no_plans(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    monkeypatch.setattr(paper_web, "_start_plan_job", lambda slug, *a, **k: not asked.append(slug))
    return asked


# ── The book ──────────────────────────────────────────────────────────────────

def test_every_tab_of_every_book_opens(account: str) -> None:
    for key in ("fund", account):
        for tab in ("", "runs", "trades", "ideas", "nope"):
            for since in ("1M", "All", "nope"):
                assert "Against the index" in page(f"/ui/book/{key}?tab={tab}&since={since}")
    assert page("/ui/book/nobody", 404)


def test_growth_leaves_deposits_out_and_is_set_against_the_index(account: str) -> None:
    store = paper.open_portfolio(account)[1]
    for back, nav, index in ((20, 1000, 100), (10, 1100, 105), (0, 990, 110)):
        store.upsert_nav(NavPoint((date.today() - timedelta(days=back)).isoformat(), nav, index, 0))
    html = words(page(f"/ui/book/{account}"))
    assert "↓ 1.0 % since the start" in html and "−10.0 %" in html
    assert "11.0 points behind" in html and "not proof of skill" in html


def test_an_old_paper_book_is_read_only() -> None:
    slug = paper.create_portfolio("Paper picks", 10_000, "VOLV-B.ST 50%")
    slug = slug[0] if isinstance(slug, tuple) else slug
    html = page(f"/ui/book/{slug}")
    assert "archived" in html and f'href="/paper/{slug}"' in html and 'class="tag paper' in html
    assert "Record a fill" not in html and "Run a review" not in html
    page(f"/ui/book/{slug}/fill", 404)
    page(f"/ui/book/{slug}/review", 404)


# ── Runs ──────────────────────────────────────────────────────────────────────

def test_a_run_shows_what_was_wanted_allowed_and_done(fund: Store) -> None:
    at = datetime.utcnow() - timedelta(days=3)
    save_run(fund, "r-old", at, [action("SAND.ST", "buy", 4000), action("RAIL.ST", "buy", 8000),
                                 action("IVSO.ST", "hold", 0)], cut={"RAIL.ST": "Max positions (12) already reached"})
    save_run(fund, "r-new", at + timedelta(days=2), [action("SAND.ST", "buy", 3000)], answered=4)
    fund.set_cash(50_000)
    fund.apply_fill(Transaction(ticker="SAND.ST", side="buy", shares=10, price_sek=200, fee_sek=1, source="fill",
                                timestamp=at + timedelta(days=1)))
    html = page("/ui/book/fund/run/r-old")
    text = words(html)
    assert "1 order, 1 cut" in text and "wanted 8,000 SEK · allowed 0" in text
    assert "Max positions (12) already reached" in text and "3 of 5 agreed" in text
    assert "Filled 10 at 200" in text and "Kept as they are" in text
    assert "<b>now</b>" not in html and "<i>markets</i>" not in html
    assert "/run/r-new" in html
    newest = words(page("/ui/book/fund/run/r-new"))
    assert "4 of 5 answers came back." in newest and "No fill yet" in newest
    listed = words(page("/ui/book/fund?tab=runs"))
    assert "1 cut" in listed
    page("/ui/book/fund/run/unknown", 404)


def test_a_damaged_log_is_still_a_page(fund: Store) -> None:
    fund.save_recommendation(RecommendationLog("bad", datetime.utcnow(), "{}", "not json", "[1", "{}", ""))
    assert "Nothing to trade" in page("/ui/book/fund/run/bad")
    page("/ui/book/fund?tab=runs")


def test_a_missing_run_says_what_happens_now(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = client().get("/ui/run/missing", auth=LOGIN, follow_redirects=False)
    assert answer.status_code == 303
    from fundmgr.web import today
    gone = today._failure("run", "The weekly run of Mon 28 Dec is missing", "Last run Mon 21 Dec")
    monkeypatch.setattr(book_view, "missing_run", lambda _view: gone)
    html = page("/ui/run/missing")
    assert "is missing" in html and re.search(r"<button[^>]*disabled>Run again now", html)


# ── Recording a fill ──────────────────────────────────────────────────────────

def fill(key: str, **over: str):
    form = {"ticker": VOLV, "side": "buy", "shares": "2", "price": "100,50", "fee": "1", "day": DAY, **over}
    return client().post(f"/ui/book/{key}/fill", auth=LOGIN, data=form, follow_redirects=False)


def held(slug: str) -> dict[str, float]:
    return {p.ticker: p.shares for p in paper.open_portfolio(slug)[1].get_positions() if p.shares}


def test_a_fill_is_saved_and_can_be_undone(account: str, no_plans: list[str]) -> None:
    web = client()
    answer = web.post(f"/ui/book/{account}/fill", auth=LOGIN, follow_redirects=False,
                      data={"ticker": VOLV.lower(), "side": "buy", "shares": "2", "price": "100,50", "fee": "", "day": DAY})
    assert answer.status_code == 303 and held(account)[VOLV] == 12
    assert paper.open_portfolio(account)[1].get_cash() == pytest.approx(1000 - 201)
    shown = web.get(answer.headers["location"], auth=LOGIN).text
    assert "Bought 2 Volvo B" in words(shown)
    undo = re.search(r'action="(/ui/items/fill-[^"]+/undo)"', shown)[1]
    web.post(undo, auth=LOGIN)
    assert held(account)[VOLV] == 10 and paper.open_portfolio(account)[1].get_cash() == pytest.approx(1000)
    web.post(undo, auth=LOGIN)  # pressed twice: the fill under it stays
    assert held(account)[VOLV] == 10


def test_the_funds_fill_lands_in_the_fund(fund: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    from fundmgr import cli
    marked: list[str] = []
    monkeypatch.setattr(cli, "_mark_after_ledger_change", lambda _cfg, _store, day: marked.append(day))
    fund.set_cash(10_000)
    before = {p.ticker: p.shares for p in fund.get_positions()}
    assert fill("fund", ticker="IVSO.ST").status_code == 303
    assert {p.ticker: p.shares for p in fund.get_positions()}["IVSO.ST"] == before.get("IVSO.ST", 0) + 2
    assert marked == [DAY]


@pytest.mark.parametrize(("over", "said"), [
    ({"shares": "0"}, "number of shares"), ({"price": "x"}, "price of one share"), ({"fee": "-1"}, "fee as a number"),
    ({"ticker": ""}, "as Yahoo does"), ({"day": "soon"}, "day it was filled"),
    ({"day": (date.today() + timedelta(days=2)).isoformat()}, "has not been yet"),
    ({"side": "sell", "shares": "99"}, "holds 10 of VOLV-B.ST"), ({"shares": "500"}, "too little cash"),
])
def test_a_wrong_fill_is_refused_and_kept_on_the_form(account: str, over: dict, said: str) -> None:
    answer = fill(account, **over)
    assert answer.status_code == 200 and said in words(answer.text)
    assert held(account) == {VOLV: 10} and 'name="price"' in answer.text


def test_the_same_fill_twice_and_an_unknown_name_are_asked_about(account: str, no_plans: list[str]) -> None:
    fill(account)
    again = fill(account)
    assert "duplicate" in again.text and held(account)[VOLV] == 12
    assert fill(account, sure="yes").status_code == 303 and held(account)[VOLV] == 14
    typo = fill(account, ticker="VOVL.ST", shares="1")
    assert "Check the spelling" in typo.text and "VOVL.ST" not in held(account)


# ── Reviews and ideas ─────────────────────────────────────────────────────────

@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, paper_web.ReviewRequest]]:
    calls: list = []
    monkeypatch.setattr(paper_web, "_review_job", None)
    monkeypatch.setattr(paper_web, "_run_review", lambda _id, slug, req: calls.append((slug, req)))
    return calls


def start(slug: str, **over: str):
    form = {"model": "", "runs": "2", "brief": "fewer banks", "ideas": "", **over}
    return client().post(f"/ui/book/{slug}/review", auth=LOGIN, data=form, follow_redirects=False)


def test_a_review_keeps_the_accounts_own_mix(account: str, started: list) -> None:
    store = paper.open_portfolio(account)[1]
    store.set_meta(sleeve_review.META_REGIONS, json.dumps({"targets": {"nordics": 60}, "tolerance_pct": 5}))
    kept = sleeve_review.stored_regions(store)
    assert start(account, max_position_pct="15").headers["location"] == f"/ui/book/{account}/review/job"
    while not started:
        pass
    slug, req = started[0]
    assert (slug, req.n_runs, req.style_brief, req.ideas_sek) == (account, 2, "fewer banks", None)
    assert req.risk == {"max_position_pct": 15} and req.region_targets == (kept.get("targets") or {})
    assert "You can leave this page" in page(f"/ui/book/{account}/review/job")
    assert "Another review is running" in start(account).text


@pytest.mark.parametrize(("over", "said"), [
    ({"runs": "99"}, "Between 1 and"), ({"model": "x/y"}, "one of the models"), ({"ideas": "much"}, "amount in SEK"),
    ({"max_position_pct": "300"}, "between 1 and 100"), ({"max_positions": "2.5"}, "between 1 and 100"),
])
def test_a_wrong_review_starts_nothing(account: str, started: list, over: dict, said: str) -> None:
    assert said in start(account, **over).text and not started
    assert review.job(account) is None


def test_how_a_review_ends(account: str, started: list) -> None:
    job = {"id": "j", "slug": account, "status": "error", "params": {"n_runs": 1}, "result": None,
           "error": "No key <x>", "started": 0.0}
    paper_web._review_job = job
    html = page(f"/ui/book/{account}/review/job")
    assert "It failed" in html and "No key &lt;x&gt;" in html
    where = lambda: client().get(f"/ui/book/{account}/review/job", auth=LOGIN, follow_redirects=False).headers["location"]  # noqa: E731
    job.update(status="done", result={"id": "review-1"})
    assert where().endswith("/run/review-1")
    job["params"]["ideas_sek"] = 5000
    assert "tab=ideas" in where()


def test_the_fund_is_never_reviewed_from_here(started: list) -> None:
    page("/ui/book/fund/review", 404)
    assert start("fund").status_code == 404 and not started


def test_ideas_are_listed_until_they_expire(account: str) -> None:
    store = paper.open_portfolio(account)[1]
    store.set_meta(sleeve_review.IDEAS_KEY, json.dumps({
        "SAND.ST": {"run_id": "r", "at": DAY, "name": "Sandvik AB", "thesis": "Strong <b>orders</b>", "confidence": 0.7,
                    "plan": {"kill_criterion": "Orders fall"}},
        "OLD.ST": {"run_id": "r", "at": "2020-01-01", "name": "Old", "thesis": "x"}}))
    html = page(f"/ui/book/{account}?tab=ideas")
    assert "Sandvik" in html and "Orders fall" in html and "<b>orders</b>" not in html and "OLD.ST" not in html


# ── Drawn, not connected ──────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/ui/people", "/ui/prompt/edit"])
def test_what_is_not_connected_says_so_and_cannot_be_sent(path: str) -> None:
    html = page(path)
    assert "Not connected yet." in html and re.search(r"<button[^>]*disabled", html)
    assert 'method="post"' not in html


def test_the_first_day_is_marked_as_a_preview() -> None:
    assert "A preview." in page("/ui/people/first-day")


def test_an_account_can_be_typed_in(no_plans: list[str]) -> None:
    html = page("/ui/accounts/add?source=hand")
    assert html.count('name="r') >= 4 * 5
    form = {"source": "hand", "name": "Typed", "cash": "100", "password": "test-only"}
    for i in range(5):
        form |= {f"r{i}_{f}": "" for f in ("name", "ticker", "shares", "cost", "isin")}
    web: TestClient = client()
    assert "Fill in at least one holding." in web.post("/ui/accounts/add/create", auth=LOGIN, data=form).text
    form |= {"r1_name": "Volvo B", "r1_ticker": VOLV, "r1_shares": "3", "r1_cost": "250"}
    assert web.post("/ui/accounts/add/create", auth=LOGIN, data=form, follow_redirects=False).status_code == 303
    assert held("typed") == {VOLV: 3}
