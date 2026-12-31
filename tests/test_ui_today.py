"""Slice 2 of the redesign: Today, the item sheet, and what their buttons do."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fundmgr import accounts, cli, paper
from fundmgr.broker import montrose, tickets
from fundmgr.broker.importer import Proposal
from fundmgr.engine import account_tickets
from fundmgr.state.models import NavPoint, Transaction
from fundmgr.state.store import Store
from fundmgr.web import today, today_actions, today_sheet, ui

pytest_plugins = ["tests.test_paper"]

NOW = datetime.now(timezone.utc)
TODAY = NOW.astimezone(today.LOCAL).date()
TICKET = "https://app.montrose.io/trade?x=1"


def prices(store: Store, ticker: str, *closes: float) -> None:
    last = date.today()
    store.save_prices(ticker, [
        {"date": (last - timedelta(days=len(closes) - 1 - n)).isoformat(), "open": c, "high": c,
         "low": c, "close": c, "volume": 1000} for n, c in enumerate(closes)])


@pytest.fixture
def fund(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paper_dir: Path, mock_market: None) -> Store:
    """A fund holding 30 IVSO, with nothing linked to Montrose yet."""
    universe = tmp_path / "universe.csv"
    universe.write_text("name,yahoo_ticker,isin,country,exchange,sector,enabled\n"
                        "INVISIO AB,IVSO.ST,SE0001200015,SE,XSTO,Industrials,true\n")
    cfg = SimpleNamespace(
        universe_path=universe, paused=False,
        montrose=SimpleNamespace(account_name="", import_from=None, lookback_days=60))
    store = Store(tmp_path / "fund.db")
    store.initialise(100_000)
    store.apply_fill(Transaction("IVSO.ST", "buy", 30, 200.0, 0.0, "fill",
                                 datetime.utcnow() - timedelta(days=30)))
    prices(store, "IVSO.ST", 200.0, 210.0, 190.0)
    monkeypatch.setattr(today, "deps", lambda: (cfg, store))
    monkeypatch.setattr(montrose, "DATA_DIR", tmp_path)
    store.cfg = cfg
    return store


@pytest.fixture
def review(fund: Store) -> str:
    return "rev-" + fund.record_review(
        "IVSO.ST", "stop_review", "trim", confidence=0.7, trim_pct=50, votes={"trim": 4, "hold": 1},
        n_samples=5, rationale="Margins <b>fell</b> twice.", what_changed="Order intake")


@pytest.fixture
def account(fund: Store) -> tuple[str, Store]:
    slug, _log = accounts.create_account("Svenska aktier", json.dumps({
        "cash_sek": 1000, "holdings": [{"name": "Volvo B", "yahoo_ticker": "VOLV-B.ST",
                                        "shares": 10, "avg_cost_sek": 250}]}))
    return slug, paper.open_portfolio(slug)[1]


def suggest(store: Store, **trade: Any) -> str:
    """The plan says trim, with a sized trade; returns its item id."""
    notes = json.loads(store.get_meta(account_tickets.NOTES_KEY) or "{}")
    notes["VOLV-B.ST"] = {
        **notes.get("VOLV-B.ST", {}), "stance": "trim", "stance_reason": "Too large a share.",
        "stance_at": NOW.isoformat(),
        "stance_trade": {"id": "ab12cd34", "side": "sell", "shares": 4, "sek": 1200.0,
                         "status": "ticketed", "ticket_url": TICKET, "from_weight_pct": 70.0,
                         "to_weight_pct": 42.0, "planned_at": NOW.isoformat(), **trade}}
    store.set_meta(account_tickets.NOTES_KEY, json.dumps(notes))
    return "acct-ab12cd34"


def broker_fill(**over: Any) -> Proposal:
    return Proposal(**{"broker_id": 77, "kind": "fill", "category": "SELL",
                       "trade_date": (date.today() - timedelta(days=1)).isoformat(),
                       "amount_sek": 2835.0, "ticker": "IVSO.ST", "side": "sell", "shares": 15,
                       "price_sek": 190.0, "fee_sek": 15.0, **over})


@pytest.fixture
def montrose_says(fund: Store, monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[bool]]:
    """Make the broker report answer with these rows; returns whether each read was offline."""
    def install(*rows: Proposal, error: Exception | None = None) -> list[bool]:
        reads: list[bool] = []

        def report(cfg: Any, store: Store, since: date, offline: bool = False, notify: bool = False):
            reads.append(offline)
            if error and not offline:
                raise error
            decided = store.get_broker_imports()
            return None, [p for p in rows if p.broker_id not in decided]
        fund.cfg.montrose.account_name = "Simulering"
        monkeypatch.setattr(today, "_snapshot", lambda: {"fetched_at": NOW.isoformat()})
        monkeypatch.setattr(cli, "_montrose_report", report)
        return reads
    return install


def do(item_id: str, action: str, reason: str = "") -> today_actions.Result:
    return today_actions.act(item_id, action, reason)


def client() -> TestClient:
    app = FastAPI()
    app.include_router(ui.router)
    return TestClient(app, follow_redirects=False)


# ── The read model ────────────────────────────────────────────────────────────

def test_a_fresh_install_has_nothing_waiting_and_nothing_broken(fund: Store) -> None:
    view = today.build()
    assert view.items == [] and view.nav_count == 0
    left, right = today.tiles(view)
    assert left["value"] == "Nothing" and right["value"] == "Nothing failing"
    assert today.money(view) is None


def test_a_review_becomes_a_sized_order(fund: Store, review: str) -> None:
    item = today.build().find(review)
    assert item.title == "Invisio · sell 15 of 30"
    assert item.group == "owed" and item.waiting and item.sek == pytest.approx(15 * 190)
    sheet = today_sheet.sheet_for(today.build(), review)
    assert "warn" not in sheet
    assert sheet["run"]["line"] == "4 of 5 runs agree · confidence 70 %"
    assert sheet["primary"]["action"] == "ticket" and "Sell 15" in sheet["order_text"]


def test_the_account_filter_keeps_the_nav_count(fund: Store, review: str,
                                                account: tuple[str, Store]) -> None:
    slug, store = account
    owed = suggest(store)
    everything, one = today.build(), today.build(account=slug)
    assert {review, owed} <= {i.id for i in everything.items}
    assert review not in {i.id for i in one.items} and one.find(review)
    assert one.nav_count == everything.nav_count
    assert today.build(account="nope").account == ""


def test_an_account_whose_book_is_unreadable_is_a_failure_not_an_error_page(
        fund: Store, account: tuple[str, Store]) -> None:
    (paper.PAPER_DIR / "svenska-aktier.db").write_bytes(b"not a database" * 100)
    view = today.build()
    assert [i.title for i in view.failures] == ["I can’t read svenska-aktier"]
    assert client().get("/ui/").status_code == 200


def test_a_failed_sync_is_shown_until_it_works(fund: Store, account: tuple[str, Store]) -> None:
    slug, store = account
    accounts._note_sync_error(slug, "Montrose login needed", login=True)
    assert "Montrose needs a new login" in [i.title for i in today.build().failures]
    store.delete_meta(accounts.SYNC_ERROR_KEY)
    assert "Montrose needs a new login" not in [i.title for i in today.build().failures]


def test_a_plan_line_that_is_crossed_waits_and_can_be_set_aside(
        fund: Store, account: tuple[str, Store]) -> None:
    from fundmgr import watchplan
    _slug, store = account
    prices(store, "VOLV-B.ST", 280.0, 310.0)
    store.set_meta(watchplan.KILL_RULES_KEY, json.dumps({"VOLV-B.ST": {"price_above": 300.0}}))
    item = next(i for i in today.build().items if i.source == "line")
    assert item.group == "target" and item.title.endswith("target reached")
    assert do(item.id, "decline").undo
    assert today.build().find(item.id) is None
    do(item.id, "undo")
    assert today.build().find(item.id)


def test_last_slot_skips_the_weekend_and_closed_days() -> None:
    monday = datetime(2026, 12, 28, 9, 0, tzinfo=today.LOCAL)
    slot = today.last_slot(monday, today.FUND_CLOSE_SLOTS)
    assert slot.date() == date(2026, 12, 25)
    open_days = today.last_slot(monday, today.FUND_CLOSE_SLOTS, lambda d: d.day not in (24, 25))
    assert open_days.date() == date(2026, 12, 23)


def test_a_fund_value_from_its_last_run_is_dated_but_not_a_failure() -> None:
    now = datetime(2026, 12, 31, 9, 59, tzinfo=today.LOCAL)
    fund = _book(today.FUND, [("2026-12-28", 100.0)], [])
    account = _book("utlandska", [("2026-12-28", 100.0)], [])
    assert today._valuation_failures([fund], now) == []
    assert today.fund_valued([fund, account], now) == f"{fund.label} valued Mon 28 Dec"
    late = today._valuation_failures([fund, account], now)
    assert [f.data["books"] for f in late] == [["utlandska"]]  # valued every night
    same_day = datetime(2026, 12, 28, 21, 0, tzinfo=today.LOCAL)
    assert today.fund_valued([fund], same_day) == ""


def _book(key: str, navs: list[tuple[str, float]], flows: list[dict]) -> today.Book:
    return today.Book(key=key, label=key, store=None, flows=flows, shares={}, avg_cost={}, names={},
                      currencies={}, navs=[NavPoint(date=d, portfolio_nav_sek=v, benchmark_value=None,
                                                    cash_sek=0.0) for d, v in navs])


def test_money_moved_in_is_not_a_gain() -> None:
    a = _book("a", [("2026-12-01", 100.0), ("2026-12-02", 210.0)],
              [{"date": "2026-12-02", "amount_sek": 100.0}])
    late = _book("b", [("2026-12-02", 500.0), ("2026-12-03", 500.0)], [])
    assert today.growth([a])[-1][1] == pytest.approx(1.10)
    assert today.growth([a, late])[-1][1] == pytest.approx(1.10)


# ── Placed and declined ───────────────────────────────────────────────────────

def test_placed_leaves_the_waiting_list_and_comes_back(fund: Store, review: str) -> None:
    assert do(review, "placed").undo
    view = today.build()
    assert view.find(review).placed_at and view.waiting == [] and view.nav_count == 0
    assert "waiting for the fill" in today_sheet.sheet_for(view, review)["sub"]
    do(review, "unplaced")
    assert today.build().find(review).waiting


def test_declining_a_placed_order_and_undoing_it_restores_the_placed_state(
        fund: Store, review: str) -> None:
    do(review, "placed")
    placed_at = today.build().find(review).placed_at
    result = do(review, "decline", "  waiting for \n the report ")
    assert result.undo and fund.get_open_reviews() == []
    closed = next(c for c in today.build().earlier if c.id == review)
    assert closed.sub == "Not doing it: waiting for the report" and closed.can_undo
    do(review, "undo")
    assert today.build().find(review).placed_at == placed_at
    assert len(fund.get_open_reviews()) == 1


def test_declining_an_account_trade_and_undoing_it_keeps_its_ticket(
        fund: Store, account: tuple[str, Store]) -> None:
    _slug, store = account
    item_id = suggest(store)
    before = json.loads(store.get_meta(account_tickets.NOTES_KEY))
    do(item_id, "decline")
    assert today.build().find(item_id) is None
    do(item_id, "undo")
    assert json.loads(store.get_meta(account_tickets.NOTES_KEY)) == before
    assert today.build().find(item_id).action_value == TICKET


def test_undo_is_refused_when_a_newer_plan_replaced_the_trade(
        fund: Store, account: tuple[str, Store]) -> None:
    _slug, store = account
    item_id = suggest(store)
    do(item_id, "decline")
    suggest(store, id="ffffffff")
    assert "newer plan" in do(item_id, "undo").text
    assert today.build().find("acct-ffffffff")


def test_an_item_that_is_gone_changes_nothing(fund: Store, review: str) -> None:
    fund.resolve_review(review.removeprefix("rev-"), "done")
    assert do(review, "placed").text == today_actions.GONE
    assert fund.list_meta(today.STATE_PREFIX) == {}
    assert today_sheet.sheet_for(today.build(), "rev-nope")["title"] == "No longer waiting"


def test_a_failure_cannot_be_declined(fund: Store, account: tuple[str, Store]) -> None:
    accounts._note_sync_error(account[0], "boom")
    failure = today.build().failures[0]
    assert do(failure.id, "decline").text == today_actions.GONE
    assert today.build().find(failure.id)


# ── The ledger ────────────────────────────────────────────────────────────────

def test_book_reads_montrose_again_and_can_be_undone(fund: Store, review: str, montrose_says) -> None:
    reads = montrose_says(broker_fill())
    cash = fund.get_cash()
    result = do("broker-77", "book")
    assert result.text == "Invisio fill booked · 15 shares"
    assert False in reads
    assert fund.get_positions()[0].shares == 15 and fund.get_cash() == pytest.approx(cash + 2835)
    assert fund.get_open_reviews() == []

    assert result.undo and "booking undone" in do("broker-77", "undo").text
    assert fund.get_positions()[0].shares == 30 and fund.get_cash() == pytest.approx(cash)
    assert len(fund.get_open_reviews()) == 1
    assert today.build().find("broker-77")


def test_a_booking_is_not_undone_after_another_fill(fund: Store, montrose_says) -> None:
    montrose_says(broker_fill())
    do("broker-77", "book")
    fund.apply_fill(Transaction("IVSO.ST", "buy", 1, 190.0, 0.0, "fill"))
    assert "booked after it" in do("broker-77", "undo").text
    assert fund.get_positions()[0].shares == 16
    assert not next(c for c in today.build().earlier if c.id == "broker-77").can_undo


def test_a_booked_row_is_never_booked_twice(fund: Store, montrose_says) -> None:
    montrose_says(broker_fill())
    do("broker-77", "book")
    assert do("broker-77", "book").text == today_actions.GONE
    assert fund.get_positions()[0].shares == 15


def test_skip_and_undo(fund: Store, montrose_says) -> None:
    montrose_says(broker_fill())
    assert do("broker-77", "skip").undo
    assert today.build().find("broker-77") is None
    do("broker-77", "undo")
    assert today.build().find("broker-77") and fund.get_broker_imports() == {}


def test_a_row_that_cannot_be_booked_says_so(fund: Store, montrose_says) -> None:
    montrose_says(broker_fill(problem="Clashes with a fill booked by hand"))
    assert today.build().find("broker-77").group == "broker"
    sheet = today_sheet.sheet_for(today.build(), "broker-77")
    assert "primary" not in sheet and "Clashes" in sheet["warn"]["rest"]
    assert "Clashes" in do("broker-77", "book").text
    assert fund.get_positions()[0].shares == 30


def test_it_filled_books_the_matching_fill_or_says_there_is_none(
        fund: Store, review: str, montrose_says) -> None:
    montrose_says(broker_fill(side="buy"))
    assert do(review, "fill").text == "Montrose shows no fill yet. Nothing was booked."
    montrose_says(broker_fill())
    result = do(review, "fill")
    assert result.undo and fund.get_positions()[0].shares == 15
    assert today.build().find(review) is None


def test_a_lost_login_is_said_and_nothing_is_booked(fund: Store, review: str, montrose_says) -> None:
    error = click.ClickException("No token")
    error.__cause__ = montrose.LoginRequired("No token")
    montrose_says(broker_fill(), error=error)
    assert do("broker-77", "book").text == today_actions.LOGIN
    montrose_says(broker_fill(), error=click.ClickException("Montrose answered 500"))
    assert do(review, "fill").text == "Montrose answered 500"
    assert fund.get_positions()[0].shares == 30


# ── Tickets ───────────────────────────────────────────────────────────────────

def test_only_a_montrose_link_becomes_a_ticket_button(fund: Store, account: tuple[str, Store]) -> None:
    _slug, store = account
    for url in ("https://evil.example/trade?", "javascript:alert(1)",
                "https://app.montrose.io.evil.example/trade?"):
        item_id = suggest(store, ticket_url=url)
        assert today.build().find(item_id).action == "Open"
        assert url not in client().get(f"/ui/?item={item_id}").text


def test_a_weekly_run_order_gets_its_ticket_on_request(
        fund: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    tickets.save_plan({"run_id": "r1", "created_at": NOW.isoformat(), "lines": [
        {"ticker": "IVSO.ST", "side": "sell", "shares": 5, "currency": "SEK"}]})
    item_id = "plan-r1-IVSO.ST-sell"
    monkeypatch.setattr(cli, "_montrose_account", lambda cfg: None)
    monkeypatch.setattr(cli, "_ticket_symbols", lambda cfg, store: {})

    def refuse(account: Any, lines: list, symbols: dict) -> None:
        lines[0].problem = "two listings"
    monkeypatch.setattr(tickets, "create_tickets", refuse)
    assert "two listings" in do(item_id, "ticket").text

    def make(account: Any, lines: list, symbols: dict) -> None:
        lines[0].url = TICKET
    monkeypatch.setattr(tickets, "create_tickets", make)
    do(item_id, "ticket")
    assert today.build().find(item_id).action_value == TICKET
    do(item_id, "decline")
    assert today.build().find(item_id) is None
    do(item_id, "undo")
    assert today.build().find(item_id)


def test_a_held_ticket_shows_the_reason_and_the_news(fund: Store, account: tuple[str, Store]) -> None:
    item_id = suggest(account[1], status="held", ticket_url=None, check="Moved 6 % since the plan",
                      headlines=["Volvo <i>warns</i>"])
    html = client().get(f"/ui/?item={item_id}").text
    assert "Moved 6 % since the plan" in html and "Volvo &lt;i&gt;warns&lt;/i&gt;" in html
    assert "Make the ticket anyway" in html


# ── The pages ─────────────────────────────────────────────────────────────────

def test_the_page_shows_model_text_as_text(fund: Store, review: str) -> None:
    html = client().get(f"/ui/?item={review}").text
    assert "Margins &lt;b&gt;fell&lt;/b&gt; twice." in html and "<b>fell" not in html
    assert "Written by the model" in html
    ids = re.findall(r'\sid="([^"]+)"', html)
    assert len(ids) == len(set(ids))


def test_an_action_redirects_and_its_sentence_shows_once(fund: Store, review: str) -> None:
    c = client()
    response = c.post(f"/ui/items/{review}/placed", data={"period": "3M", "account": "fund"})
    assert response.status_code == 303
    url = response.headers["location"]
    assert url.startswith("/ui/?") and "period=3M" in url and "account=fund" in url
    first = c.get(url).text
    assert "data-served-toast" in first and f"/ui/items/{review}/undo" in first
    assert "data-served-toast" not in c.get(url).text


def test_an_unknown_action_is_not_found(fund: Store, review: str) -> None:
    assert client().post(f"/ui/items/{review}/buy-everything").status_code == 404


def test_earlier_lists_what_was_closed_with_undo(fund: Store, review: str) -> None:
    c = client()
    c.post(f"/ui/items/{review}/decline", data={"reason": "<script>"})
    html = c.get("/ui/earlier").text
    assert "Not doing it: &lt;script&gt;" in html and f"/ui/items/{review}/undo" in html
    response = c.post(f"/ui/items/{review}/undo", data={"back": "earlier"})
    assert response.headers["location"].startswith("/ui/earlier?done=")


def test_opening_the_page_never_leaves_the_machine(
        fund: Store, review: str, account: tuple[str, Store], monkeypatch: pytest.MonkeyPatch) -> None:
    import fundmgr.data.fx as fx
    import fundmgr.data.quotes as quotes

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the page fetched something")
    monkeypatch.setattr(quotes, "live_prices", refuse)
    monkeypatch.setattr(fx, "rate_to_sek", refuse)
    monkeypatch.setattr(montrose.httpx.HTTPTransport, "handle_request", refuse)
    item_id = suggest(account[1])
    for opened in (review, item_id):
        assert b"I can\xe2\x80\x99t" not in ui.today(item=opened).body
