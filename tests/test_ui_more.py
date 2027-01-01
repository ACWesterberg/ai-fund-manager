"""Slice 6 of the redesign: More and its pages, adding an account, and one account at a time."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fundmgr import accounts, paper
from fundmgr.broker import montrose
from fundmgr.config import load_config
from fundmgr.state.models import NavPoint, Transaction
from fundmgr.state.store import Store
from fundmgr.vision import portfolio_photo
from fundmgr.web import add_account, auth, more, ui
from fundmgr.web import paper as paper_web

pytest_plugins = ["tests.test_paper", "tests.test_ui_today"]

LOGIN = ("fund", "test-only")
VOLV = "VOLV-B.ST"
CSV = "Namn;Kortnamn;Yahoo ticker;Antal;GAV;Valuta\nVolvo B;VOLV B;VOLV-B.ST;10;250,50;SEK\nApple;AAPL;AAPL;3;200;USD\n"
MANDATE = """# Nordic mandate

## What to buy

- Profitable companies with **rising** orders
- Never `<script>alert(1)</script>`

| Limit | Value |
|---|---|
| Cash | 5 |

## Sell when

1. The thesis is broken
2. A better use of the money exists
"""


@pytest.fixture(autouse=True)
def home(fund: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The fund from Today's tests, with the parts of a config these pages read."""
    monkeypatch.setenv("FUND_WEB_PASSWORD", "test-only")
    auth._failures.clear()
    (tmp_path / "mandate.md").write_text(MANDATE, encoding="utf-8")
    fund.cfg.mandate_path = tmp_path / "mandate.md"
    fund.cfg.screener = SimpleNamespace(top_n=75)
    fund.cfg.llm = load_config().llm
    monkeypatch.setattr("fundmgr.engine.optimizer.guidance_versions",
                        lambda _cfg: {"current": None, "history": [], "candidates": []})
    monkeypatch.setattr(more, "SIMS", ())
    return fund.cfg


@pytest.fixture
def planned(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The books a plan was asked for, instead of asking the model."""
    asked: list[str] = []
    monkeypatch.setattr(paper_web, "_start_plan_job", lambda slug, *a, **k: not asked.append(slug))
    return asked


@pytest.fixture
def account() -> str:
    slug, _log = accounts.create_account("Svenska aktier", {"cash_sek": 1000, "holdings": [
        {"ticker": VOLV, "name": "Volvo B", "shares": 10, "avg_cost_sek": 250}]})
    return slug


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


def list_of(home: SimpleNamespace, *rows: str) -> None:
    home.universe_path.write_text("name,yahoo_ticker,isin,country,exchange,sector,enabled\n"
                                  + "".join(f"{r}\n" for r in rows), encoding="utf-8")
    more._names_cache = None


# ── More ──────────────────────────────────────────────────────────────────────

def test_more_lists_every_page_and_each_one_opens(home: SimpleNamespace) -> None:
    html = page("/ui/more")
    links = re.findall(r'class="more-row" href="([^"]+)"', html)
    assert links == ["/ui/trades", "/ui/universe", "/ui/prompt", "/ui/archive", "/ui/ask/history",
                     "/ui/accounts/add", "/ui/people", "/ui/settings"]
    for url in links:
        page(url)
    assert "1 fill" in words(html) and "1 name" in words(html) and "guidance off" in words(html)
    assert '<form class="more-out" method="post" action="/logout">' in html


def test_settings_say_what_is_in_force(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FUND_ASK_DAILY_CAP", "7")
    said = words(page("/ui/settings"))
    assert "0 of 7" in said and f"{auth.SESSION_DAYS} days" in said and "follows the system" in said


# ── All trades ────────────────────────────────────────────────────────────────

def test_paper_trades_are_labelled_and_have_no_amount_beside_real_ones(fund: Store) -> None:
    slug, _log = paper.create_portfolio("Paper picks", 100_000, f"AAPL 40%\n{VOLV} 40%")
    every = words(page("/ui/trades"))
    assert "Buy Invisio" in every and "real · 30 @ 200" in every and "6,000" in every.replace(" ", ",")
    assert "Paper picks paper · 2 fills –" in every
    only = words(page("/ui/trades?book=paper"))
    assert "Invisio" not in only and only.count("· paper ·") == 2
    assert slug not in page("/ui/trades?book=fund")


def test_trades_come_in_pages(fund: Store) -> None:
    for n in range(more.TRADES_STEP + 4):
        fund.apply_fill(Transaction("IVSO.ST", "buy", 1, 200.0, 0.0, "fill", datetime.utcnow() - timedelta(hours=n)))
    html = page("/ui/trades")
    assert html.count("Buy Invisio") == more.TRADES_STEP and "Show more · 5 left" in html
    assert page(f"/ui/trades?n={more.TRADES_STEP * 2}").count("Buy Invisio") == more.TRADES_STEP + 5


def test_trades_without_any_say_so(account: str) -> None:
    assert "No trades here" in page("/ui/trades?book=paper")


# ── The universe ──────────────────────────────────────────────────────────────

def test_the_universe_is_searched_by_every_word(home: SimpleNamespace) -> None:
    list_of(home, "INVISIO AB,IVSO.ST,,SE,XSTO,Industrials,true", "Volvo B,VOLV-B.ST,,SE,XSTO,Industrials,true",
            "Nokia,NOKIA.HE,,FI,XHEL,Unknown,true", "Switched Off,OFF.ST,,SE,XSTO,Energy,false")
    html = page("/ui/universe")
    said = words(html)
    assert "3 names the AI fund may buy" in said and "The 75 that score highest" in said
    assert "Switched Off" not in said and "1 name is not classified" in said
    assert '<a class="more-row" href="/ui/holding/fund/IVSO.ST">' in html  # held, so it opens its page
    found = words(page("/ui/universe?q=industrials+volvo"))
    assert "1 of 3 names" in found and "Nokia" not in found
    assert "No name matches" in page("/ui/universe?q=zzz")


def test_unclassified_names_can_be_shown_alone(home: SimpleNamespace) -> None:
    list_of(home, "Volvo B,VOLV-B.ST,,SE,XSTO,Industrials,true", "Nokia,NOKIA.HE,,FI,XHEL,Unknown,true")
    said = words(page("/ui/universe?show=unclassified"))
    assert "1 of 2 names" in said and "Nokia" in said and "Volvo" not in said and "can still be bought" in said


def test_a_search_is_written_back_escaped() -> None:
    html = page("/ui/universe?q=%22%3E%3Cscript%3Ealert(1)%3C/script%3E")
    assert "<script>alert(1)" not in html


def test_a_list_that_cannot_be_read_is_not_an_error(home: SimpleNamespace) -> None:
    home.universe_path.unlink()
    more._names_cache = None
    page("/ui/universe")
    page("/ui/more")


# ── The prompt ────────────────────────────────────────────────────────────────

def test_the_mandate_is_shown_with_its_sell_criteria_lifted_out() -> None:
    html = page("/ui/prompt")
    assert "<li>Profitable companies with <strong>rising</strong> orders</li>" in html
    assert "<th>Limit</th>" in html and "<td>5</td>" in html
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    criteria = re.search(r'kill-rows">(.*?)</ul>', html, re.S)[1]
    assert words(criteria) == "The thesis is broken A better use of the money exists"
    assert "No guidance in the prompt" in html


def test_guidance_in_force_is_told_from_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    def entry(text: str) -> dict:
        return {"instructions": text, "created_at": "2026-12-05T02:00:00+00:00", "n_outcomes": 41}
    monkeypatch.setattr("fundmgr.engine.optimizer.guidance_versions", lambda _cfg: {
        "current": entry("Prefer <b>cash</b>."), "candidates": [entry("Try this.")], "history": [entry("Old one.")]})
    html = page("/ui/prompt")
    assert "Prefer &lt;b&gt;cash" in html and "from 41 outcomes" in html
    assert re.findall(r'<span class="tag (?:real|outline)">(\w+)</span></summary>', html) == ["on", "off", "replaced"]
    assert "guidance on since 5 Dec" in page("/ui/more")


def test_a_missing_mandate_is_said(home: SimpleNamespace) -> None:
    home.mandate_path = home.mandate_path.with_name("gone.md")
    assert "The mandate could not be read" in page("/ui/prompt")


# ── The archive ───────────────────────────────────────────────────────────────

def test_the_archive_opens_old_books_on_their_own_page() -> None:
    assert "Nothing archived" in page("/ui/archive")
    slug, _log = paper.create_portfolio("Paper picks", 100_000, "AAPL 50%")
    _meta, store = paper.open_portfolio(slug)
    store.upsert_nav(NavPoint(date="2026-10-02", portfolio_nav_sek=104_000, benchmark_value=100.0, cash_sek=50_000))
    html = page("/ui/archive")
    assert f'href="/ui/book/{slug}"' in html and "Paper picks" in html and "never count in totals" in html


# ── One account at a time ─────────────────────────────────────────────────────

def test_the_chosen_account_follows_through_the_app(account: str) -> None:
    for path in ("/ui/", "/ui/portfolio", "/ui/evidence", "/ui/more"):
        html = page(f"{path}?account={account}")
        for tab in ("/ui/portfolio", "/ui/evidence", "/ui/lab", "/ui/more"):
            assert f'href="{tab}?account={account}"' in html, (path, tab)
    plain = page("/ui/more")
    assert "account=" not in plain


def test_all_trades_start_on_the_chosen_account(account: str) -> None:
    html = page(f"/ui/trades?account={account}")
    assert "Volvo" in html and "Invisio" not in html
    assert "Invisio" in page(f"/ui/trades?account={account}&book=all")


def test_an_account_nobody_has_shows_them_all(account: str) -> None:
    said = words(page("/ui/trades?account=nope"))
    assert "Invisio" in said and "Volvo" in said
    page("/ui/portfolio?account=nope")


# ── Add account: reading ──────────────────────────────────────────────────────

def read(name: str, raw: bytes, source: str = "file") -> str:
    answer = client().post("/ui/accounts/add/read", data={"source": source}, files={"files": (name, raw)})
    assert answer.status_code == 200
    return answer.text


def field(html: str, name: str) -> str:
    return re.search(rf'name="{name}" value="([^"]*)"', html)[1]


def test_a_brokers_csv_becomes_rows_to_check() -> None:
    html = read("innehav.csv", CSV.encode("cp1252"))
    assert (field(html, "r0_ticker"), field(html, "r0_shares"), field(html, "r0_cost")) == (VOLV, "10", "250.5")
    # A cost in dollars is not a cost in kronor, so it is left for the owner.
    assert (field(html, "r1_ticker"), field(html, "r1_cost")) == ("AAPL", "")
    assert "No average cost in SEK found" in html
    assert accounts.list_accounts() == []


def test_a_json_snapshot_keeps_its_cash_and_name() -> None:
    html = read("book.json", json.dumps({"account_name": "ISK", "cash_sek": 1234.5, "holdings": [
        {"ticker": VOLV, "name": "Volvo B", "shares": 4, "avg_cost_sek": 250}]}).encode())
    assert field(html, "r0_shares") == "4" and field(html, "cash") == "1234.5" and field(html, "name") == "ISK"


@pytest.mark.parametrize(("name", "raw", "said"), [
    ("book.xlsx", b"PK\x03\x04rest", "That is an Excel file"),
    ("book.csv", b"a;b\n1;2\n", "has to name the columns"),
    ("book.csv", b"Namn;Antal\n", "No holdings were found"),
    ("book.json", b"{not json", "could not be read"),
    ("book.csv", b"", "Nothing was chosen"),
    ("book.csv", b"x" * (add_account.MAX_FILE_BYTES + 1), "That file is too large"),
])
def test_a_file_that_cannot_be_used_says_why(name: str, raw: bytes, said: str) -> None:
    html = read(name, raw)
    assert said in html and 'type="file"' in html  # and another can be chosen


def test_a_screenshot_is_read_into_the_same_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portfolio_photo, "extract_holdings", lambda images: {
        "account_name": None, "cash_sek": 50.0, "warnings": ["Row 2 was <i>cut off</i>"], "holdings": [
            {"ticker": VOLV, "name": "Volvo B", "shares": len(images), "avg_cost_sek": 250.0}]})
    html = read("shot.png", b"image", source="photo")
    assert field(html, "r0_shares") == "1" and "Row 2 was &lt;i&gt;cut off" in html


def test_a_screenshot_without_a_key_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_images: list[bytes]) -> dict:
        raise portfolio_photo.PhotoExtractionError("OPENAI_API_KEY is not set")
    monkeypatch.setattr(portfolio_photo, "extract_holdings", refuse)
    assert "The app has no OpenAI key" in read("shot.png", b"image", source="photo")


# ── Add account: adding ───────────────────────────────────────────────────────

ROWS = {"source": "file", "name": "My ISK", "cash": "1 000", "benchmark": "", "password": "test-only",
        "r0_name": "Volvo B", "r0_ticker": "volv-b.st", "r0_shares": "10", "r0_cost": "250,5", "r0_isin": "",
        "r0_keep": "on",
        "r1_name": "Apple", "r1_ticker": "AAPL", "r1_shares": "3", "r1_cost": "", "r1_isin": ""}


def add(**over: str) -> object:
    return client().post("/ui/accounts/add/create", data={**ROWS, **over})


def test_an_account_is_added_from_the_kept_rows(planned: list[str]) -> None:
    answer = add()
    assert answer.status_code == 303, answer.text[:500]
    [meta] = accounts.list_accounts()
    to = urlsplit(answer.headers["location"])
    assert to.path == "/ui/portfolio" and parse_qs(to.query)["account"] == [meta["slug"]]
    _meta, store = paper.open_portfolio(meta["slug"])
    assert [(p.ticker, p.shares) for p in store.get_positions()] == [(VOLV, 10)]
    assert store.get_cash() == pytest.approx(1000)
    assert meta["name"] == "My ISK" and meta["benchmark"] == "^OMX"
    assert planned == [meta["slug"]]


@pytest.mark.parametrize(("over", "said"), [
    ({"name": " "}, "Give the account a name."),
    ({"cash": "lots"}, "Write the cash as a number"),
    ({"r0_shares": "0"}, "Check the shares"),
    ({"r0_ticker": ""}, "Check the ticker"),
    ({"r1_keep": "on"}, "Check the average cost"),
    ({"r1_keep": "on", "r1_ticker": VOLV, "r1_cost": "9"}, f"{VOLV} is on two rows"),
    ({"password": "wrong"}, "password"),
])
def test_nothing_is_added_while_something_is_wrong(planned: list[str], over: dict, said: str) -> None:
    answer = add(**over)
    assert answer.status_code == 200 and said.lower() in answer.text.lower()
    assert field(answer.text, "r0_name") == "Volvo B"  # what was typed is still there
    assert accounts.list_accounts() == [] and planned == []


def test_leaving_every_row_out_is_refused(planned: list[str]) -> None:
    form = {k: v for k, v in ROWS.items() if k != "r0_keep"}
    answer = client().post("/ui/accounts/add/create", data=form)
    assert "Keep at least one holding." in answer.text and accounts.list_accounts() == []


def test_a_failure_while_adding_keeps_the_rows(planned: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a: object, **_k: object) -> None:
        raise RuntimeError("disk is <full>")
    monkeypatch.setattr(accounts, "create_account", fail)
    html = add().text
    assert "The account was not added." in html and "disk is &lt;full&gt;" in html
    assert field(html, "r0_ticker") == VOLV and planned == []


# ── Add account: Montrose ─────────────────────────────────────────────────────

LISTED = [{"name": "Simulering", "type": "ISK", "positions": 8, "value_sek": 90_000, "linked_slug": None, "is_fund": True},
          {"name": "Utland", "type": "ISK", "positions": 2, "value_sek": 50_000, "linked_slug": None, "is_fund": False},
          {"name": "Gamla", "type": "KF", "positions": 1, "value_sek": None, "linked_slug": "gamla", "is_fund": False}]


def test_montrose_is_asked_only_on_a_press(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    monkeypatch.setattr(accounts, "montrose_accounts", lambda: asked.append(1) or LISTED)
    assert "List my accounts" in page("/ui/accounts/add") and not asked
    html = client().post("/ui/accounts/add/montrose").text
    assert asked == [1]
    off = {name: " disabled" in rest for name, rest in re.findall(r'name="montrose_account" value="(\w+)"([^>]*)>', html)}
    assert off == {"Simulering": True, "Utland": False, "Gamla": True}


def test_a_montrose_account_is_added_under_its_own_name(planned: list[str], account: str,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(accounts, "montrose_accounts", lambda: LISTED)
    called: list[tuple] = []
    def create(listed: str, **kw: object) -> tuple[str, list[str]]:
        called.append((listed, kw))
        return account, ["Bought", "⚠ GOOGN: map it by hand"]
    monkeypatch.setattr(accounts, "create_from_montrose", create)
    form = {"source": "montrose", "name": "", "benchmark": "", "password": "test-only"}
    assert "Choose an account." in client().post("/ui/accounts/add/create", data=form).text and not called
    answer = client().post("/ui/accounts/add/create", data={**form, "montrose_account": "Utland"})
    assert answer.status_code == 303 and called == [("Utland", {"name": None, "benchmark": None})]
    assert "left out: GOOGN: map it by hand" in page(answer.headers["location"])
    assert planned == [account]


@pytest.mark.parametrize(("error", "said"), [
    (montrose.LoginRequired("no token"), "Montrose needs a new login."),
    (RuntimeError("timeout"), "Montrose did not answer."),
])
def test_montrose_out_of_reach_says_what_to_do(monkeypatch: pytest.MonkeyPatch, error: Exception, said: str) -> None:
    def fail() -> list[dict]:
        raise error
    monkeypatch.setattr(accounts, "montrose_accounts", fail)
    assert said in client().post("/ui/accounts/add/montrose").text
