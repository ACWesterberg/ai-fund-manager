"""Slice 3 of the redesign: Portfolio, a holding's page, and editing its plan by hand."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient

from fundmgr import plan_source, watchplan
from fundmgr.state.models import NavPoint
from fundmgr.state.store import Store
from fundmgr.web import auth, holding, plan_editor, portfolio, today
from fundmgr.web import paper as paper_web
from tests.test_ui_today import client, prices, suggest

pytest_plugins = ["tests.test_paper", "tests.test_ui_today"]

VOLV = "VOLV-B.ST"
PASSWORD = "correct horse"


@pytest.fixture(autouse=True)
def password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FUND_WEB_PASSWORD", PASSWORD)
    auth._failures.clear()


@pytest.fixture
def planned(account: tuple[str, Store]) -> tuple[str, Store]:
    """Volvo at 280 with a plan the AI wrote: target 350, floor 230."""
    _slug, store = account
    prices(store, VOLV, *[250.0 + n for n in range(31)])
    before = plan_source.snapshot(store, VOLV)
    watchplan.set_position_plan(store, VOLV, kill_criterion="Order intake falls two quarters running",
                                price_below=230.0, price_above=350.0, currency="SEK")
    plan_source.stamp(store, VOLV, plan_source.AI, before)
    return account


def url(slug: str, tail: str = "") -> str:
    return f"/ui/holding/{slug}/{VOLV}{tail}"


def form_of(page: str) -> dict[str, str]:
    """What a browser would send back from the plan form, untouched."""
    form = re.search(r"<form[^>]*data-plan-form>(.*?)</form>", page, re.S).group(1)
    out = {}
    for tag in re.findall(r"<input[^>]*>", form):
        name = re.search(r'name="([^"]*)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name:
            out[name[1]] = unescape(value[1]) if value else ""
    for name, text in re.findall(r'<textarea[^>]*name="([^"]*)"[^>]*>\n?(.*?)</textarea>', form, re.S):
        out[name] = unescape(text)
    for name, body in re.findall(r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>', form, re.S):
        chosen = re.search(r'value="([^"]*)" selected', body) or re.search(r'value="([^"]*)"', body)
        out[name] = chosen[1]
    return out


def edit(web: TestClient, slug: str, part: str = "levels", **typed: str):
    page = web.get(url(slug, f"/plan?part={part}"))
    assert page.status_code == 200
    return web.post(url(slug, "/plan"), data={**form_of(page.text), **typed})


# ── Portfolio ─────────────────────────────────────────────────────────────────

def test_portfolio_totals_real_money_and_links_each_holding(planned: tuple[str, Store]) -> None:
    today.deps()[1].upsert_nav(NavPoint(date=date.today().isoformat(), portfolio_nav_sek=99_700,
                                        benchmark_value=100.0, cash_sek=94_000))
    page = client().get("/ui/portfolio").text
    assert "Real money in 2 accounts" in page
    assert f'href="{url(planned[0])}"' in page and 'href="/ui/holding/fund/IVSO.ST"' in page
    view = today.build()
    assert portfolio.total(view)["sum"] == pytest.approx(sum(b.nav for b in view.books))
    shares = [s["share"] for s in portfolio.mix(portfolio.cards(view))]
    assert sum(shares) == pytest.approx(100) and shares == sorted(shares, reverse=True)


def test_portfolio_shows_one_account_when_asked(planned: tuple[str, Store]) -> None:
    page = client().get("/ui/portfolio?account=fund").text
    assert "/ui/holding/fund/IVSO.ST" in page and url(planned[0]) not in page


def test_holdings_can_be_narrowed_to_those_without_a_plan(account: tuple[str, Store]) -> None:
    prices(account[1], VOLV, 250.0, 280.0)
    web = client()
    assert url(account[0]) in web.get("/ui/holdings?show=noplan").text
    watchplan.set_position_plan(account[1], VOLV, price_below=200.0, currency="SEK")
    assert url(account[0]) not in web.get("/ui/holdings?show=noplan").text
    assert url(account[0]) in web.get(f"/ui/holdings?book={account[0]}").text
    assert web.get("/ui/holdings?book=nope&show=nope&sector=nope").status_code == 200


def test_a_holding_that_needs_action_comes_first(planned: tuple[str, Store]) -> None:
    suggest(planned[1])
    rows = portfolio.holdings(today.build())
    assert rows[0].ticker == VOLV and rows[0].needs_action
    page = client().get("/ui/holdings?show=action").text
    assert url(planned[0]) in page and "IVSO.ST" not in page


def test_a_failure_every_account_shares_is_said_once(
        planned: tuple[str, Store], monkeypatch: pytest.MonkeyPatch) -> None:
    keys = [b.key for b in today.build().books]
    assert len(keys) == 2

    def broken(books: list[str]) -> str:
        found = [today._failure("sync", "Montrose not read", "The sync has not run",
                                books=books, warn="Holdings are old")]
        monkeypatch.setattr(today, "health", lambda *a, **k: (found, None))
        return client().get("/ui/portfolio").text

    page = broken(keys)
    assert page.count("Montrose not read") == 1
    assert page.index("Montrose not read") < page.index('class="book-cards"')
    page = broken(keys[1:])
    assert page.count("Montrose not read") == 1
    assert page.index("Montrose not read") > page.index('class="book-cards"')


def test_a_row_only_dates_its_price_when_it_differs_from_the_rest(planned: tuple[str, Store]) -> None:
    rows = portfolio.holdings(today.build())
    old, older = date.today() - timedelta(days=9), date.today() - timedelta(days=12)
    for h in rows:
        h.stale, h.price_day = True, old
    rows[0].price_day = older
    shared = portfolio.old_prices(rows)
    assert shared == old
    assert any("price from" in f for f in rows[0].flags(shared))
    assert not any("price from" in f for f in rows[1].flags(shared))
    rows[1].stale = False
    assert portfolio.old_prices(rows) is None
    assert any("price from" in f for f in rows[0].flags(None))


def test_a_row_says_what_is_owed_without_its_own_name_and_why_a_value_is_missing(
        planned: tuple[str, Store]) -> None:
    suggest(planned[1])
    row = portfolio.holdings(today.build())[0]
    assert row.flags()[0] == "sell 4 of 10"
    row.value, row.currency = None, "NOK"
    assert "no recent NOK rate" in row.flags()


# ── A holding ─────────────────────────────────────────────────────────────────

def test_a_holding_shows_position_plan_and_who_wrote_it(planned: tuple[str, Store]) -> None:
    page = client().get(url(planned[0])).text
    assert "10 shares" in page and "bought 250.00" in page and "280.00" in page
    assert "350.00" in page and "230.00" in page and "Order intake falls" in page
    assert "Written by the AI" in page
    assert f'href="{url(planned[0], "/plan")}"' in page


@pytest.mark.parametrize("since", ["All", "1M", "3M", "1Y", "nonsense"])
def test_every_period_renders(planned: tuple[str, Store], since: str) -> None:
    assert client().get(url(planned[0], f"?since={since}")).status_code == 200


def test_a_holding_without_a_plan_or_a_price_still_opens(account: tuple[str, Store]) -> None:
    page = client().get(url(account[0])).text
    assert "No plan yet" in page and "Let the AI write it" in page and "Write my own" in page


def test_an_old_price_is_dated_instead_of_called_today(account: tuple[str, Store]) -> None:
    with account[1]._conn() as conn:
        conn.execute("DELETE FROM price_cache WHERE ticker = ?", (VOLV,))
    old = (date.today() - timedelta(days=12)).isoformat()
    account[1].save_prices(VOLV, [{"date": old, "open": 260, "high": 260, "low": 260,
                                   "close": 260.0, "volume": 1}])
    page = client().get(url(account[0])).text
    assert "price from" in page and "warn-text" in page and "% today" not in page


def test_what_is_owed_can_be_answered_on_the_holding(planned: tuple[str, Store]) -> None:
    item = suggest(planned[1])
    web = client()
    page = web.get(url(planned[0])).text
    assert "Owed" in page and f"/ui/items/{item}/" in page
    assert f'name="back" value="holding:{planned[0]}:{VOLV}"' in page
    said = web.post(f"/ui/items/{item}/placed", data={"back": f"holding:{planned[0]}:{VOLV}"})
    assert said.headers["location"].startswith(url(planned[0], "?done="))
    after = web.get(said.headers["location"]).text
    assert "data-served-toast" in after


def test_a_foreign_fill_is_labelled_in_the_currency_it_was_settled_in(
        planned: tuple[str, Store]) -> None:
    with planned[1]._conn() as conn:
        conn.execute("UPDATE transactions SET currency = 'USD' WHERE ticker = ?", (VOLV,))
    page = client().get(url(planned[0])).text
    assert "at 250.00 SEK" in page and "at 250.00 USD" not in page


def test_the_same_decision_run_after_run_is_one_line(
        fund: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"timestamp": f"2026-12-{day}T09:30:00", "action": action, "source": "weekly"}
            for day, action in ((22, "hold"), (21, "hold"), (18, "hold"), (14, "buy"))]
    monkeypatch.setattr(Store, "get_decisions_for_ticker", lambda *_a, **_k: rows)
    view = today.build()
    book = next(b for b in view.books if b.key == today.FUND)
    lines = [e for e in holding.timeline(portfolio.holding(view, book, "IVSO.ST"))
             if e["title"].startswith("Decision")]
    assert [e["title"] for e in lines] == ["Decision: hold", "Decision: buy"]
    assert lines[0]["sub"] == "3 times since 18 Dec, by a run"


def test_the_ai_view_is_not_repeated_under_an_item_that_quotes_it(planned: tuple[str, Store]) -> None:
    item = suggest(planned[1])
    web = client()
    assert web.get(url(planned[0])).text.count("Too large a share.") == 1
    web.post(f"/ui/items/{item}/placed", data={})
    assert "Too large a share." in web.get(url(planned[0])).text


def test_model_text_is_never_markup(fund: Store, review: str) -> None:
    page = client().get("/ui/holding/fund/IVSO.ST").text
    assert "<b>fell</b>" not in page and "&lt;b&gt;fell" in page


def test_the_fund_has_levels_but_no_editor(fund: Store) -> None:
    web = client()
    assert "Edit plan" not in web.get("/ui/holding/fund/IVSO.ST").text
    assert web.get("/ui/holding/fund/IVSO.ST/plan").status_code == 404
    assert web.post("/ui/holding/fund/IVSO.ST/write-plan").status_code == 404


def test_a_name_no_longer_held_leads_to_the_portfolio(planned: tuple[str, Store]) -> None:
    web = client()
    for path in (f"/ui/holding/{planned[0]}/GONE.ST", f"/ui/holding/{planned[0]}/GONE.ST/plan",
                 f"/ui/holding/nope/{VOLV}"):
        answer = web.get(path)
        assert answer.status_code == 303
        assert "no longer in the portfolio" in web.get(answer.headers["location"]).text


def test_opening_pages_never_starts_a_model_or_a_price_fetch(
        planned: tuple[str, Store], monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("a page fetched something")
    monkeypatch.setattr("yfinance.download", refuse)
    monkeypatch.setattr("yfinance.Ticker", refuse)
    monkeypatch.setattr(watchplan, "analyse_criterion", refuse)
    web = client()
    for path in ("/ui/portfolio", "/ui/holdings", url(planned[0]), url(planned[0], "/plan")):
        assert web.get(path).status_code == 200


# ── The plan editor ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, number", [
    ("330", 330), ("330,50", 330.5), ("1 234,50", 1234.5), ("1,234.50", 1234.5),
    ("1 234", 1234), (".5", 0.5), ("", None), ("  ", None)])
def test_numbers_are_read_the_way_they_are_written_here(text: str, number: float | None) -> None:
    assert plan_editor.parse_number(text) == number


@pytest.mark.parametrize("text", ["1,234", "abc", "-5", "1.2.3", "1e5", "330 kr", "inf", "nan"])
def test_an_unclear_number_is_asked_about(text: str) -> None:
    with pytest.raises(ValueError):
        plan_editor.parse_number(text)


def test_a_hand_edit_asks_for_the_password_then_saves(planned: tuple[str, Store]) -> None:
    slug, store = planned
    web = client()
    asked = edit(web, slug, floor="240")
    assert asked.status_code == 200 and "Confirm it’s you" in asked.text
    assert "Floor 230.00 → 240" in asked.text
    assert plan_source.snapshot(store, VOLV)["floor"] == 230.0

    wrong = edit(web, slug, floor="240", password="guess")
    assert "not the password" in wrong.text and "guess" not in wrong.text
    assert plan_source.snapshot(store, VOLV)["floor"] == 230.0

    saved = edit(web, slug, floor="240", password=PASSWORD)
    assert saved.status_code == 303
    now = plan_source.snapshot(store, VOLV)
    assert now["floor"] == 240.0 and now["target"] == 350.0
    who = plan_source.get(store, VOLV)
    assert who["floor"]["by"] == plan_source.YOU and who["target"]["by"] == plan_source.AI
    page = web.get(saved.headers["location"]).text
    assert "Saved" in page and "edited by you" in page


def test_the_confirm_sheet_sends_back_everything_that_was_typed(planned: tuple[str, Store]) -> None:
    """The sheet is a form of its own, so the plan has to travel in it."""
    asked = edit(client(), planned[0], floor="240", target="400")
    sheet = asked.text[asked.text.index('id="confirm-sheet"'):]
    sent = dict(re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)"', sheet))
    assert sent["floor"] == "240" and sent["was_floor"] == "230.00"
    assert sent["target"] == "400" and sent["part"] == "levels"


def test_the_password_is_not_asked_again_for_a_while(planned: tuple[str, Store]) -> None:
    web = TestClient(client().app, follow_redirects=False, base_url="http://127.0.0.1")
    assert edit(web, planned[0], floor="240", password=PASSWORD).status_code == 303
    assert edit(web, planned[0], floor="245").status_code == 303
    web.cookies.clear()
    assert "Confirm it’s you" in edit(web, planned[0], floor="250").text


def test_guessing_here_counts_toward_the_login_lockout(planned: tuple[str, Store]) -> None:
    web = client()
    for _ in range(auth.MAX_FAILURES):
        edit(web, planned[0], floor="240", password="guess")
    assert "Too many attempts" in edit(web, planned[0], floor="240", password=PASSWORD).text


def test_cancel_keeps_what_was_typed(planned: tuple[str, Store]) -> None:
    page = edit(client(), planned[0], floor="240", cancel="1").text
    assert "Confirm it’s you" not in page and form_of(page)["floor"] == "240"
    assert plan_source.snapshot(planned[1], VOLV)["floor"] == 230.0


@pytest.mark.parametrize("typed, message", [
    ({"floor": "290"}, "Already passed"), ({"target": "270"}, "Already reached"),
    ({"floor": "400", "target": "390"}, "below the target"), ({"floor": "abc"}, "Write a number"),
    ({"drop": "100"}, "below 100"), ({"horizon": "2020-01-01"}, "after today")])
def test_a_mistake_is_said_beside_the_field_and_nothing_is_saved(
        planned: tuple[str, Store], typed: dict[str, str], message: str) -> None:
    before = plan_source.snapshot(planned[1], VOLV)
    page = edit(client(), planned[0], password=PASSWORD, **typed)
    assert page.status_code == 200 and message in page.text and 'aria-invalid="true"' in page.text
    assert all(form_of(page.text)[k] == v for k, v in typed.items())
    assert plan_source.snapshot(planned[1], VOLV) == before


def test_nothing_changed_saves_nothing_and_asks_nothing(planned: tuple[str, Store]) -> None:
    before = plan_source.get(planned[1], VOLV)
    assert edit(client(), planned[0]).status_code == 303
    assert plan_source.get(planned[1], VOLV) == before


def test_a_plan_rewritten_meanwhile_is_not_overwritten_unseen(planned: tuple[str, Store]) -> None:
    slug, store = planned
    web = client()
    form = form_of(web.get(url(slug, "/plan")).text)
    watchplan.set_position_plan(store, VOLV, price_below=235.0, currency="SEK")
    page = web.post(url(slug, "/plan"), data={**form, "floor": "240", "password": PASSWORD})
    assert page.status_code == 200 and "changed while you were editing" in page.text
    assert plan_source.snapshot(store, VOLV)["floor"] == 235.0
    again = web.post(url(slug, "/plan"), data={**form_of(page.text), "password": PASSWORD})
    assert again.status_code == 303 and plan_source.snapshot(store, VOLV)["floor"] == 240.0


def test_a_change_elsewhere_in_the_plan_does_not_block_or_undo(planned: tuple[str, Store]) -> None:
    slug, store = planned
    web = client()
    form = form_of(web.get(url(slug, "/plan")).text)
    watchplan.set_position_plan(store, VOLV, price_above=360.0, currency="SEK")
    done = web.post(url(slug, "/plan"), data={**form, "floor": "240", "password": PASSWORD})
    assert done.status_code == 303
    now = plan_source.snapshot(store, VOLV)
    assert now["floor"] == 240.0 and now["target"] == 360.0


def test_a_failed_save_says_so_and_keeps_the_text(
        planned: tuple[str, Store], monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_a: object, **_k: object) -> None:
        raise OSError("disk is full")
    monkeypatch.setattr(watchplan, "set_position_plan", full)
    page = edit(client(), planned[0], floor="240", password=PASSWORD)
    assert "Not saved." in page.text and "disk is full" in page.text
    assert form_of(page.text)["floor"] == "240"


def test_the_editor_opens_on_a_line_that_is_set(account: tuple[str, Store]) -> None:
    def level(query: str = "") -> str:
        return form_of(client().get(url(account[0], f"/plan{query}")).text)["level"]

    prices(account[1], VOLV, 250.0, 280.0)
    assert level() == "floor"
    watchplan.set_position_plan(account[1], VOLV, price_above=350.0, currency="SEK")
    assert level() == "target"
    assert level("?level=drop") == "drop"


def test_a_line_can_be_removed(planned: tuple[str, Store]) -> None:
    assert edit(client(), planned[0], floor="", password=PASSWORD).status_code == 303
    now = plan_source.snapshot(planned[1], VOLV)
    assert now["floor"] is None and now["target"] == 350.0


def test_reasons_and_adding_are_saved_and_read_for_the_nightly_check(
        planned: tuple[str, Store], monkeypatch: pytest.MonkeyPatch) -> None:
    slug, store = planned
    read: list[tuple[str, str]] = []

    def analyse(text: str, model: object = None, *, kind: str, store: Store) -> dict:
        read.append((kind, text))
        return {"kind": kind}
    monkeypatch.setattr(watchplan, "analyse_criterion", analyse)
    web = client()
    assert edit(web, slug, "reasons", thesis="Trucks\r\nare <b>needed</b>", kill="Margin below 8 %",
                password=PASSWORD).status_code == 303
    assert edit(web, slug, "adding", add="Two strong reports", max_weight="12", tranche="3",
                gate="A", password=PASSWORD).status_code == 303
    now = plan_source.snapshot(store, VOLV)
    assert now["thesis"] == "Trucks\nare <b>needed</b>" and now["kill"] == "Margin below 8 %"
    assert (now["add"], now["max_weight"], now["tranche"], now["gate"]) == (
        "Two strong reports", 12, 3, "A")
    assert read == [("kill", "Margin below 8 %"), ("add", "Two strong reports")]
    assert "<b>needed</b>" not in web.get(url(slug)).text


def test_still_holds_opens_the_line_and_saving_closes_the_item(planned: tuple[str, Store]) -> None:
    slug, store = planned
    prices(store, VOLV, 250.0, 240.0, 225.0)
    crossed = [i for i in today.build().items if i.ticker == VOLV and i.group != "owed"]
    assert crossed, "a close below the floor is an open item"
    web = client()
    sheet = web.get(f"/ui/?item={crossed[0].id}").text
    assert "Still holds" in sheet and url(slug, "/plan?level=floor") in sheet
    assert edit(web, slug, floor="200", password=PASSWORD).status_code == 303
    assert not [i for i in today.build().items if i.id == crossed[0].id]


def test_the_ai_writes_missing_plans_and_rewrites_only_when_told(
        planned: tuple[str, Store], monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple] = []
    monkeypatch.setattr(paper_web, "_start_plan_job",
                        lambda slug, tickers, overwrite=False: started.append((slug, tickers, overwrite)) or True)
    web = client()
    assert web.post(url(planned[0], "/write-plan")).status_code == 303
    web.post(url(planned[0], "/write-plan"), data={"overwrite": "yes"})
    assert started == [(planned[0], [VOLV], False), (planned[0], [VOLV], True)]


def test_level_pages_have_the_rail_and_one_close_or_back(planned: tuple[str, Store]) -> None:
    web = client()
    for path, label in ((url(planned[0]), "Back"), (url(planned[0], "/plan"), "Close")):
        page = web.get(path).text
        assert page.count(f'aria-label="{label}"') == 1 and 'class="rail"' in page
        assert "floating-nav" not in page and page.count('aria-current="page"') == 1
        assert not re.search(r'(?:src|href)="https?://(?!app\.montrose\.io)', page)


def test_notes_json_survives_a_thesis_edit(planned: tuple[str, Store]) -> None:
    slug, store = planned
    suggest(store)
    assert edit(client(), slug, "reasons", thesis="New words", password=PASSWORD).status_code == 303
    note = json.loads(store.get_meta("paper_position_notes"))[VOLV]
    assert note["thesis"] == "New words" and note["stance"] == "trim"
