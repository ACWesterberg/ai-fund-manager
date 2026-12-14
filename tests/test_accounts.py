"""Broker accounts: snapshot parsing, syncing trades into the mirror, monitoring
plans, the target-reached alert and the /accounts web section."""
import json

import pytest

from fundmgr import accounts, addsignal, paper, watchplan
from fundmgr.engine import account_plan

# The paper-book fixtures (isolated PAPER_DIR, mocked prices/FX/history) are
# shared with test_paper.py rather than copied, so the two stay in step.
pytest_plugins = ["tests.test_paper"]


@pytest.fixture
def sent(monkeypatch):
    out: list[str] = []
    import fundmgr.notify.send as send_mod
    monkeypatch.setattr(send_mod, "send_telegram", lambda text, **kw: out.append(text) or True)
    return out


@pytest.fixture
def no_plans(monkeypatch):
    """Record which names a sync asked plans for, without an LLM."""
    calls: list[list[str]] = []

    def fake(slug, tickers=None, **kw):
        calls.append(list(tickers or []))
        return [{"ticker": t, "stance": "hold", "stance_reason": "fine",
                 "kill_criterion": "margin below 5%", "target_price": 600.0,
                 "currency": "USD", "max_drawdown_pct": 25, "horizon_months": 12,
                 "written": ["kill_criterion"]} for t in tickers or []]
    monkeypatch.setattr(account_plan, "write_plans", fake)
    return calls


SNAPSHOT = {
    "cash_sek": 1000,
    "holdings": [
        {"name": "Volvo B", "isin": "SE0000115446", "yahoo_ticker": "VOLV-B.ST",
         "shares": 10, "avg_cost_sek": 250},
        {"name": "Apple", "yahoo_ticker": "AAPL", "shares": 5, "cost_value_sek": 9000},
    ],
}


def _account(sent=None):
    slug, _log = accounts.create_account("Svenska aktier", json.dumps(SNAPSHOT))
    return slug


# ── Parsing ───────────────────────────────────────────────────────────────────

def test_parse_snapshot_accepts_broker_column_names():
    parsed = accounts.parse_snapshot({
        "likvida_medel": "1 250,50",
        "innehav": [{"kortnamn": "VOLV B", "isin": "se0000115446", "antal": "12",
                     "inköpsvärde": "3 000", "marknadsvärde": "3 600"}],
    })
    assert parsed["cash_sek"] == pytest.approx(1250.5)
    row = parsed["holdings"][0]
    assert row["raw_ticker"] == "VOLV B" and row["ticker"] is None
    assert row["isin"] == "SE0000115446"
    assert row["avg_cost_sek"] == pytest.approx(250)
    assert row["price_sek"] == pytest.approx(300)


def test_parse_snapshot_keeps_photo_importer_rows_resolved():
    parsed = accounts.parse_snapshot([{"ticker": "KOG.OL", "raw_ticker": "KOG",
                                       "name": "Kongsberg", "shares": 3, "avg_cost_sek": 400}])
    assert parsed["holdings"][0]["ticker"] == "KOG.OL"
    assert parsed["holdings"][0]["raw_ticker"] == "KOG"


def test_parse_snapshot_rejects_garbage():
    with pytest.raises(ValueError):
        accounts.parse_snapshot("not a snapshot")
    with pytest.raises(ValueError):
        accounts.parse_snapshot({"nothing": []})


# ── Creating ──────────────────────────────────────────────────────────────────

def test_create_account_seeds_at_broker_cost(paper_dir, mock_market):
    slug = _account()
    meta, store = paper.open_portfolio(slug)
    assert meta["kind"] == "account"
    pos = {p.ticker: p for p in store.get_positions()}
    assert pos["VOLV-B.ST"].shares == 10 and pos["VOLV-B.ST"].avg_cost_sek == 250
    assert pos["AAPL"].avg_cost_sek == pytest.approx(1800)
    assert store.get_cash() == pytest.approx(1000)
    assert meta["capital_sek"] == pytest.approx(12500)
    assert accounts.names(store)["VOLV-B.ST"] == "Volvo B"
    assert [m["slug"] for m in accounts.list_accounts()] == [slug]
    assert paper.list_portfolios(kind="live") == []


# ── Syncing ───────────────────────────────────────────────────────────────────

def test_sync_books_each_kind_of_trade(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    _meta, store = paper.open_portfolio(slug)
    watchplan.set_position_plan(store, "AAPL", kill_criterion="services growth below 5%",
                                max_drawdown_pct=25)

    result = accounts.sync_account(slug, {
        "cash_sek": 500,
        "holdings": [
            # Same ISIN, no ticker: lands on the listing it was booked under.
            {"name": "Volvo B", "isin": "SE0000115446", "shares": 15, "avg_cost_sek": 260},
            {"name": "Microsoft", "yahoo_ticker": "MSFT", "shares": 2, "avg_cost_sek": 4800},
        ],
    })
    kinds = {c["ticker"]: c for c in result["changes"]}
    assert kinds["AAPL"]["kind"] == "closed"
    assert kinds["AAPL"]["price_sek"] == pytest.approx(2000)       # live 200 USD × 10
    assert kinds["VOLV-B.ST"]["kind"] == "added"
    assert kinds["VOLV-B.ST"]["price_sek"] == pytest.approx(280)   # from the change in cost
    assert kinds["MSFT"]["kind"] == "opened"

    meta, store = paper.open_portfolio(slug)
    pos = {p.ticker: p for p in store.get_positions()}
    assert set(pos) == {"VOLV-B.ST", "MSFT"}
    assert pos["VOLV-B.ST"].shares == 15
    assert pos["VOLV-B.ST"].avg_cost_sek == pytest.approx(260)
    # 1000 + 10000 sale − 1400 − 9600 = 0; the broker says 500 → a deposit.
    assert store.get_cash() == pytest.approx(500)
    assert meta["capital_sek"] == pytest.approx(12500)          # starting capital stays put
    assert [f["amount_sek"] for f in store.get_cash_flows()] == [pytest.approx(500)]
    assert result["cash"]["unexplained_sek"] == pytest.approx(500)

    # The closed name stops being watched; the opened one was planned.
    assert "AAPL" not in watchplan.get_kill_rules(store)
    assert "AAPL" not in watchplan.get_kill_text(store)
    assert no_plans == [["MSFT"]]
    targets = json.loads(store.get_meta("paper_target_weights"))
    assert "AAPL" not in targets and targets["MSFT"] > 0

    assert len(sent) == 1
    assert "Opened" in sent[0] and "MSFT" in sent[0] and "Closed" in sent[0]
    assert "+11.1% on cost" in sent[0]
    assert "deposit" in sent[0]


def test_sync_with_no_changes_is_quiet(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    result = accounts.sync_account(slug, SNAPSHOT)
    assert result["changes"] == []
    assert sent == [] and no_plans == []


def test_sync_dry_run_writes_nothing(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    result = accounts.sync_account(slug, {"holdings": [SNAPSHOT["holdings"][0]]},
                                   dry_run=True)
    assert [c["kind"] for c in result["changes"]] == ["closed"]
    _meta, store = paper.open_portfolio(slug)
    assert {p.ticker for p in store.get_positions()} == {"VOLV-B.ST", "AAPL"}
    assert sent == []


def test_sync_infers_a_deposit_for_an_unfunded_buy(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    holdings = SNAPSHOT["holdings"] + [
        {"name": "Microsoft", "yahoo_ticker": "MSFT", "shares": 3, "avg_cost_sek": 5000}]
    accounts.sync_account(slug, {"holdings": holdings})       # no cash figure given
    meta, store = paper.open_portfolio(slug)
    assert {p.ticker for p in store.get_positions()} == {"VOLV-B.ST", "AAPL", "MSFT"}
    assert store.get_cash() >= 0
    # The 15 000 SEK purchase was paid with money the mirror hadn't seen: a deposit, not return.
    assert meta["capital_sek"] == pytest.approx(12500)
    assert sum(f["amount_sek"] for f in store.get_cash_flows()) == pytest.approx(14000, abs=1)


def test_an_unfunded_buy_at_a_rounding_price_still_books(paper_dir, mock_market, sent, no_plans):
    """1,000 shares at an implied 300.12346: the deposit must cover the booked price."""
    slug = _account()
    holdings = SNAPSHOT["holdings"] + [                       # no live price: broker cost
        {"name": "Newco", "yahoo_ticker": "NEWCO.ST", "shares": 1000,
         "avg_cost_sek": 300.12346}]
    accounts.sync_account(slug, {"holdings": holdings})
    _meta, store = paper.open_portfolio(slug)
    assert {p.ticker: p.shares for p in store.get_positions()}.get("NEWCO.ST") == 1000
    assert store.get_cash() >= 0


def test_an_empty_read_does_not_close_the_whole_book(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    with pytest.raises(ValueError, match="no holdings"):
        accounts.sync_account(slug, {"cash_sek": 1000, "holdings": []})
    _meta, store = paper.open_portfolio(slug)
    assert {p.ticker for p in store.get_positions()} == {"VOLV-B.ST", "AAPL"}
    accounts.sync_account(slug, {"cash_sek": 1000, "holdings": []}, allow_empty=True)
    _meta, store = paper.open_portfolio(slug)
    assert store.get_positions() == []


def test_sync_refuses_a_non_account_book(paper_dir, mock_market):
    slug, _ = paper.create_portfolio("Sim", 10_000, "AAPL 100%")
    with pytest.raises(ValueError):
        accounts.sync_account(slug, SNAPSHOT)


def test_sync_reports_unresolvable_rows(paper_dir, mock_market, sent, no_plans, monkeypatch):
    import fundmgr.vision.portfolio_photo as photo
    monkeypatch.setattr(photo, "_resolve_tickers", lambda rows: rows)
    slug = _account()
    result = accounts.sync_account(slug, {"holdings": SNAPSHOT["holdings"] + [
        {"name": "Mystery AB", "shares": 4, "avg_cost_sek": 10}]})
    assert result["changes"] == []
    assert any("Mystery AB" in w for w in result["warnings"])
    assert len(sent) == 1       # a warning alone is still worth telling you


# ── Plans ─────────────────────────────────────────────────────────────────────

def _fake_llm(monkeypatch, plans):
    from fundmgr.config import AppConfig
    import fundmgr.engine.client as client

    def fake_call(system, user, cfg, schema=None, **kw):
        assert "AAPL" in user and "Apple" in user
        return schema(summary="Two names, concentrated in tech.", plans=plans), "{}"
    monkeypatch.setattr(client, "call_llm", fake_call)
    monkeypatch.setattr(account_plan, "_plan_config", lambda: AppConfig())
    monkeypatch.setattr(account_plan, "_news_block", lambda t: [])
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def _plan(ticker, **kw):
    base = dict(ticker=ticker, stance="hold", stance_reason="Thesis intact.",
                thesis="Ecosystem lock-in.", kill_criterion="Services growth below 5%",
                add_criterion="Services growth above 10%", target_price=250.0,
                max_drawdown_pct=25, horizon_months=12)
    base.update(kw)
    return account_plan.PositionPlan(**base)


def test_plan_context_carries_todays_date_and_dated_news(paper_dir, mock_market, monkeypatch):
    """The SLS failure: the trial had read out, and the plan still waited for it."""
    import fundmgr.evidence as evidence
    slug = _account()
    monkeypatch.setattr(evidence, "news_items", lambda t, max_items=8: [
        {"headline": "Old item", "publisher": "", "published": "2026-11-01T08:00:00Z",
         "summary": ""},
        {"headline": "Stock in focus", "publisher": "Wire",
         "published": "2026-11-18T00:18:33Z",
         "summary": "Phase 3 trial met the primary overall survival endpoint."},
    ] if t == "AAPL" else [])
    meta, store = paper.open_portfolio(slug)
    ctx = account_plan.build_context(meta, store, ["AAPL", "VOLV-B.ST"])
    assert ctx.startswith("Today's date: 20")
    new, old = ctx.index("2026-11-18: Stock in focus (Wire)"), ctx.index("2026-11-01: Old item")
    assert new < old
    assert "met the primary overall survival endpoint" in ctx
    assert "none found" in ctx.split("### VOLV-B.ST")[1]
    assert "already happened" in account_plan._SYSTEM


def test_write_plans_installs_and_records(paper_dir, mock_market, sent, monkeypatch):
    slug = _account()
    _fake_llm(monkeypatch, [_plan("AAPL", stance="trim", suggested_weight_pct=40,
                                  stance_reason="Over a third of the account."),
                            _plan("VOLV-B.ST", target_price=340.0)])
    out = account_plan.write_plans(slug)
    assert {p["ticker"] for p in out} == {"AAPL", "VOLV-B.ST"}

    _meta, store = paper.open_portfolio(slug)
    assert watchplan.get_kill_text(store)["AAPL"] == "Services growth below 5%"
    rule = watchplan.get_kill_rules(store)["AAPL"]
    assert rule["price_above"] == 250.0 and rule["max_drawdown_pct"] == 25
    assert rule["anchor_price_sek"]                     # measured from today, not cost
    assert addsignal.get_plan(store, "AAPL")["target_price"] == 250.0
    assert watchplan.get_horizons(store)["AAPL"]["review_date"]
    notes = json.loads(store.get_meta("paper_position_notes"))
    assert notes["AAPL"]["stance"] == "trim"

    rec = store.get_last_recommendation()
    assert rec.run_id.startswith(f"plan-{slug}-")
    actions = {a["ticker"]: a for a in json.loads(rec.actions_json)}
    assert actions["AAPL"]["side"] == "sell" and actions["AAPL"]["target_weight_pct"] == 40
    assert actions["VOLV-B.ST"]["side"] == "hold"

    assert len(sent) == 1 and "Worth acting on" in sent[0]
    # The trim leads the message, ahead of the hold.
    assert sent[0].index("AAPL") < sent[0].index("VOLV-B.ST")


def test_write_plans_keeps_hand_edits_unless_overwrite(paper_dir, mock_market, sent, monkeypatch):
    slug = _account()
    _meta, store = paper.open_portfolio(slug)
    watchplan.set_position_plan(store, "AAPL", kill_criterion="my own line", price_above=300)

    _fake_llm(monkeypatch, [_plan("AAPL")])
    out = account_plan.write_plans(slug, ["AAPL"])
    assert "kill_criterion" not in out[0]["written"]
    assert watchplan.get_kill_text(store)["AAPL"] == "my own line"
    assert watchplan.get_kill_rules(store)["AAPL"]["price_above"] == 300

    account_plan.write_plans(slug, ["AAPL"], overwrite=True)
    assert watchplan.get_kill_text(store)["AAPL"] == "Services growth below 5%"
    assert watchplan.get_kill_rules(store)["AAPL"]["price_above"] == 250.0


def test_write_plans_ignores_tickers_not_held(paper_dir, mock_market, sent, monkeypatch):
    slug = _account()
    _fake_llm(monkeypatch, [_plan("AAPL"), _plan("TSLA")])
    out = account_plan.write_plans(slug, ["AAPL"])
    assert [p["ticker"] for p in out] == ["AAPL"]


# ── Target reached is a take-profit, not a max-drop ───────────────────────────

def test_target_hit_gets_its_own_headline(paper_dir, mock_market, sent):
    slug = _account()
    _meta, store = paper.open_portfolio(slug)
    watchplan.set_position_plan(store, "VOLV-B.ST", price_above=290, currency="SEK")
    log = watchplan.check_kill_rules(slug, store=store)     # last close 300 ≥ 290
    assert any("target reached" in line for line in log)
    assert "target price reached, consider taking profit" in sent[0]
    assert "max drop" not in sent[0]


# ── Web ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(paper_dir, mock_market, monkeypatch):
    from fastapi.testclient import TestClient

    import fundmgr.web.paper as web_paper
    from fundmgr.web.app import app
    started: list = []
    monkeypatch.setattr(web_paper, "_start_plan_job",
                        lambda slug, tickers=None, overwrite=False: started.append(slug) or True)
    monkeypatch.delenv("FUND_WEB_SHOW_ARCHIVED", raising=False)
    c = TestClient(app)
    c.started = started
    return c


def test_accounts_home_and_sidebar(client):
    r = client.get("/accounts/")
    assert r.status_code == 200
    assert "Add from Montrose" in r.text and "Or add from a screenshot" in r.text
    assert 'href="/whatif"' in r.text
    # The comparison sims, paper and live sections are off the sidebar…
    assert 'href="/sim-claude"' not in r.text
    assert 'href="/paper"' not in r.text and 'href="/live"' not in r.text


def test_archived_sections_return_on_request(client, monkeypatch):
    monkeypatch.setenv("FUND_WEB_SHOW_ARCHIVED", "1")
    r = client.get("/accounts/")
    assert 'href="/sim-claude"' in r.text and 'href="/live"' in r.text


def test_live_pages_still_served_and_show_their_nav(client):
    r = client.get("/live/")
    assert r.status_code == 200
    assert 'href="/live"' in r.text


def test_create_account_from_the_web(client):
    r = client.post("/accounts/create-from-snapshot", data={
        "name": "Utländska aktier", "snapshot_text": json.dumps(SNAPSHOT),
        "benchmark": "URTH"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/accounts/utlandska-aktier")
    assert client.started == ["utlandska-aktier"]

    page = client.get("/accounts/utlandska-aktier")
    assert page.status_code == 200
    assert "Sync after you trade" in page.text
    assert "Broker account · real money" in page.text
    assert "Live sleeve · real money" not in page.text
    # Listed in the sidebar on every page, with its own sub-pages when open.
    assert 'href="/accounts/utlandska-aktier/transactions"' in page.text
    assert "Utländska aktier" in client.get("/accounts/").text


def test_create_account_shows_errors(client):
    r = client.post("/accounts/create-from-snapshot", data={
        "name": "Broken", "snapshot_text": "{}"})
    assert r.status_code == 200 and "holdings list" in r.text


def test_sync_endpoint_takes_json_and_forms(client, sent, no_plans):
    client.post("/accounts/create-from-snapshot", data={
        "name": "Svenska aktier", "snapshot_text": json.dumps(SNAPSHOT)})

    preview = client.post("/accounts/svenska-aktier/sync?dry_run=1",
                          json={"holdings": SNAPSHOT["holdings"][:1]})
    assert preview.status_code == 200
    assert [c["kind"] for c in preview.json()["changes"]] == ["closed"]

    r = client.post("/accounts/svenska-aktier/sync",
                    data={"snapshot_text": json.dumps({"holdings": SNAPSHOT["holdings"][:1]})},
                    follow_redirects=False)
    assert r.status_code == 303 and "closed+AAPL" in r.headers["location"]
    _meta, store = paper.open_portfolio("svenska-aktier")
    assert {p.ticker for p in store.get_positions()} == {"VOLV-B.ST"}

    assert client.post("/accounts/nope/sync", json={"holdings": []}).status_code == 404
    assert client.post("/accounts/svenska-aktier/sync", json={"x": 1}).status_code == 400


def test_recording_a_buy_of_a_new_name_starts_its_plan(client):
    client.post("/accounts/create-from-snapshot", data={
        "name": "Svenska aktier", "snapshot_text": json.dumps(SNAPSHOT)})
    client.started.clear()
    client.post("/accounts/svenska-aktier/fill", data={
        "ticker": "MSFT", "shares": "1", "price_sek": "500", "side": "buy"})
    assert client.started == ["svenska-aktier"]


def test_plans_button_starts_a_job(client):
    client.post("/accounts/create-from-snapshot", data={
        "name": "Svenska aktier", "snapshot_text": json.dumps(SNAPSHOT)})
    client.started.clear()
    r = client.post("/accounts/svenska-aktier/plans", data={}, follow_redirects=False)
    assert r.status_code == 303 and client.started == ["svenska-aktier"]


# ── Montrose ──────────────────────────────────────────────────────────────────

def _position(obid, ticker, name, ccy, qty, value, pnl):
    return {"orderbookId": obid, "ticker": ticker, "instrumentName": name,
            "instrumentCurrency": ccy, "quantity": qty,
            "marketValue": {"accountCurrency": value},
            "unrealizedResult": {"accountCurrency": pnl}}


@pytest.fixture
def fake_montrose(monkeypatch, tmp_path):
    """A Montrose with two accounts, shaped like the real get_* replies."""
    import fundmgr.broker.montrose as m
    monkeypatch.setattr(m, "DATA_DIR", tmp_path)
    state = {
        "accounts": [
            {"accountId": "A1", "accountName": "Svenska aktier", "accountType": "ISK"},
            {"accountId": "A2", "accountName": "Simulering", "accountType": "KF"},
        ],
        "holdings": {
            "A1": {"accountId": "A1", "currency": "SEK",
                   "summary": {"totalValue": 14000},
                   "currencyPositions": [{"currencyCode": "SEK", "balance": 1000},
                                         {"currencyCode": "USD", "balance": 10}],
                   "positions": [
                       _position(11, "VOLV B", "Volvo B", "SEK", 10, 3000, 500),
                       _position(12, "AAPL", "Apple Inc", "USD", 5, 10000, 1000),
                   ]},
            "A2": {"accountId": "A2", "currency": "SEK", "summary": {"totalValue": 50000},
                   "positions": []},
        },
    }

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def call_tool(self, name, arguments=None):
            if name == "get_user_accounts":
                return {"result": state["accounts"]}
            if name == "get_holdings":
                return [state["holdings"][arguments["accountId"]]]
            raise AssertionError(name)

    monkeypatch.setattr(m, "Session", Session)
    return state


def test_montrose_snapshot_resolves_and_costs(paper_dir, mock_market, fake_montrose):
    snap = accounts.montrose_snapshot("svenska aktier")
    rows = {r["orderbook_id"]: r for r in snap["holdings"]}
    assert rows[11]["ticker"] == "VOLV-B.ST"          # "VOLV B" in SEK → the Stockholm B share
    assert rows[12]["ticker"] == "AAPL"
    assert rows[11]["avg_cost_sek"] == pytest.approx(250)   # (3000 − 500) / 10
    assert snap["cash_sek"] == pytest.approx(1100)          # 1000 SEK + 10 USD × 10
    assert accounts.default_benchmark(snap) == "URTH"       # most of the value is USD


def test_create_and_sync_from_montrose(paper_dir, mock_market, fake_montrose, sent, no_plans):
    slug, _log = accounts.create_from_montrose("Svenska aktier")
    _meta, store = paper.open_portfolio(slug)
    assert store.get_meta(accounts.MONTROSE_KEY) == "Svenska aktier"
    assert {p.ticker: p.shares for p in store.get_positions()} == {"VOLV-B.ST": 10, "AAPL": 5}

    # You sell Apple and buy more Volvo in Montrose; the next sync reads it alone.
    fake_montrose["holdings"]["A1"]["positions"] = [
        _position(11, "VOLV B", "Volvo B", "SEK", 15, 4500, 600)]
    fake_montrose["holdings"]["A1"]["currencyPositions"] = [
        {"currencyCode": "SEK", "balance": 9000}]
    log = accounts.sync_all()
    assert log == ["Svenska aktier: 2 change(s)"]
    pos = {p.ticker: p for p in store.get_positions()}
    assert set(pos) == {"VOLV-B.ST"} and pos["VOLV-B.ST"].shares == 15
    assert store.get_cash() == pytest.approx(9000)
    assert len(sent) == 1 and "Closed" in sent[0] and "AAPL" in sent[0]

    # Nothing changed: the half-hourly cron stays quiet.
    assert accounts.sync_all() == ["Svenska aktier: no change"]
    assert len(sent) == 1


def test_unresolvable_holding_warns_once(paper_dir, mock_market, fake_montrose, sent,
                                         no_plans, monkeypatch):
    import fundmgr.vision.portfolio_photo as photo
    monkeypatch.setattr(photo, "_resolve_tickers", lambda rows: rows)
    slug, _ = accounts.create_from_montrose("Svenska aktier")
    fake_montrose["holdings"]["A1"]["positions"].append(
        _position(99, "ZZZ", "Obscure Holding AB", "SEK", 3, 300, 0))
    accounts.sync_all()
    accounts.sync_all()
    assert len(sent) == 1 and "Obscure Holding AB" in sent[0]


def test_montrose_accounts_marks_fund_and_mirrors(paper_dir, mock_market, fake_montrose):
    accounts.create_from_montrose("Svenska aktier")
    rows = {r["name"]: r for r in accounts.montrose_accounts()}
    assert rows["Svenska aktier"]["linked_slug"] == "svenska-aktier"
    assert rows["Svenska aktier"]["positions"] == 2
    assert rows["Simulering"]["is_fund"] is True


def test_login_lapse_is_said_once_a_day(paper_dir, mock_market, fake_montrose, sent, monkeypatch):
    import fundmgr.broker.montrose as m
    accounts.create_from_montrose("Svenska aktier")

    class Lapsed:
        def __enter__(self):
            raise m.LoginRequired("token expired")

        def __exit__(self, *exc):
            return None
    monkeypatch.setattr(m, "Session", Lapsed)
    assert accounts.sync_all() == ["⚠ Svenska aktier: Montrose login needed"]
    accounts.sync_all()
    assert len(sent) == 1 and "/montrose_login" in sent[0]


def test_web_montrose_list_and_add(client, fake_montrose):
    r = client.get("/accounts/montrose/accounts").json()
    assert r["ok"] and {a["name"] for a in r["accounts"]} == {"Svenska aktier", "Simulering"}
    r = client.post("/accounts/create-from-montrose",
                    data={"montrose_account": "Svenska aktier"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/accounts/svenska-aktier")
    page = client.get("/accounts/svenska-aktier").text
    assert "Sync from Montrose now" in page
    r = client.post("/accounts/svenska-aktier/sync-montrose", follow_redirects=False)
    assert r.status_code == 303 and "In+step+with+Montrose" in r.headers["location"]


def test_buying_an_idea_installs_its_plan_at_sync(paper_dir, mock_market, sent, no_plans):
    from fundmgr.engine import sleeve_review
    slug = _account()
    _meta, store = paper.open_portfolio(slug)
    from datetime import datetime
    store.set_meta(sleeve_review.IDEAS_KEY, json.dumps({"MSFT": {
        "at": datetime.utcnow().strftime("%Y-%m-%d"), "thesis": "cloud margins",
        "plan": {"kill_criterion": "Azure growth below 15%", "target_price": 600.0}}}))
    accounts.sync_account(slug, {"holdings": SNAPSHOT["holdings"] + [
        {"name": "Microsoft", "yahoo_ticker": "MSFT", "shares": 1, "avg_cost_sek": 5000}]})
    assert watchplan.get_kill_text(store)["MSFT"] == "Azure growth below 15%"
    assert addsignal.get_plan(store, "MSFT")["target_price"] == 600.0
    assert sleeve_review.ideas_for(store) == {}
    assert "from your ideas" in sent[0]


def test_account_page_offers_ideas(client):
    client.post("/accounts/create-from-snapshot", data={
        "name": "Svenska aktier", "snapshot_text": json.dumps(SNAPSHOT)})
    page = client.get("/accounts/svenska-aktier").text
    assert "Suggest new stocks" in page and 'id="rv-ideas"' in page
    assert 'id="rv-ideas"' not in client.get("/live/").text


def test_a_split_rescales_the_holding_instead_of_booking_a_trade(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    holdings = [dict(SNAPSHOT["holdings"][0], shares=20, avg_cost_sek=125),   # 2:1 Volvo
                SNAPSHOT["holdings"][1]]
    result = accounts.sync_account(slug, {"cash_sek": 1000, "holdings": holdings})
    assert result["changes"] == []
    assert [sp["ticker"] for sp in result["splits"]] == ["VOLV-B.ST"]
    _meta, store = paper.open_portfolio(slug)
    volvo = {p.ticker: p for p in store.get_positions()}["VOLV-B.ST"]
    assert (volvo.shares, volvo.avg_cost_sek) == (20, pytest.approx(125))
    assert store.get_cash_flows() == []
    assert store.get_cash() == pytest.approx(1000)


def test_a_credit_account_syncs_instead_of_jamming(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    holdings = SNAPSHOT["holdings"] + [
        {"name": "Microsoft", "yahoo_ticker": "MSFT", "shares": 3, "avg_cost_sek": 5000}]
    result = accounts.sync_account(slug, {"cash_sek": -2000, "holdings": holdings})
    assert any("credit" in w for w in result["warnings"])
    _meta, store = paper.open_portfolio(slug)
    assert "MSFT" in {p.ticker for p in store.get_positions()}
    assert store.get_cash() == pytest.approx(0, abs=0.02)


def test_account_view_rides_on_each_holding_not_a_second_list(client):
    """The redesigned page lists each holding once; the app's view is a chip on it."""
    client.post("/accounts/create-from-snapshot", data={
        "name": "Utländska aktier", "snapshot_text": json.dumps(SNAPSHOT),
        "benchmark": "URTH"}, follow_redirects=False)
    _meta, store = paper.open_portfolio("utlandska-aktier")
    store.set_meta("paper_position_notes", json.dumps({
        "AAPL": {"stance": "trim", "stance_reason": "Over target after the run-up",
                 "stance_at": "2026-11-10"},
    }))

    page = client.get("/accounts/utlandska-aktier").text
    assert "view: trim" in page
    assert "Over target after the run-up" in page
    assert "<th>Holding</th><th>View</th>" not in page
    assert page.count('id="h-AAPL"') == 1


# ── A view comes with a size ──────────────────────────────────────────────────

def test_size_stance_turns_a_weight_into_whole_shares():
    size = account_plan.size_stance
    assert size("hold", None, shares=10, price_sek=100, nav=10_000) is None

    trim = size("trim", 5, shares=10, price_sek=100, nav=10_000)        # 10% → 5%
    assert (trim["side"], trim["shares"], trim["sek"]) == ("sell", 5, 500)
    assert trim["from_weight_pct"] == 10 and trim["to_weight_pct"] == 5

    add = size("add", 12.5, shares=10, price_sek=100, nav=10_000)       # 2.5 shares → 2
    assert (add["side"], add["shares"], add["to_weight_pct"]) == ("buy", 2, 12)

    # An exit sells what is held whatever weight came with it.
    assert size("exit", 3, shares=10.5, price_sek=100, nav=10_000)["shares"] == 10

    # A view the numbers cannot back is reported, never rounded into a guess.
    assert "weight" in size("trim", None, shares=10, price_sek=100, nav=10_000)["problem"]
    assert "not below" in size("trim", 15, shares=10, price_sek=100, nav=10_000)["problem"]
    assert "not above" in size("add", 8, shares=10, price_sek=100, nav=10_000)["problem"]
    assert "one share" in size("add", 10.5, shares=10, price_sek=100, nav=10_000)["problem"]
    assert "price" in size("trim", 5, shares=10, price_sek=None, nav=10_000)["problem"]


def test_a_trim_is_sized_recorded_and_shown(paper_dir, mock_market, sent, monkeypatch):
    slug = _account()
    _meta, store = paper.open_portfolio(slug)
    _fake_llm(monkeypatch, [_plan("AAPL", stance="trim", suggested_weight_pct=40),
                            _plan("VOLV-B.ST", stance="add")])           # an add with no weight
    out = {p["ticker"]: p for p in account_plan.write_plans(slug)}

    trade = out["AAPL"]["trade"]
    assert trade["side"] == "sell" and trade["shares"] >= 1
    assert trade["to_weight_pct"] < trade["from_weight_pct"]
    assert trade["to_weight_pct"] >= 40                  # whole shares never overshoot
    assert "shares" not in out["VOLV-B.ST"]["trade"]

    notes = json.loads(store.get_meta("paper_position_notes"))
    assert notes["AAPL"]["stance_trade"]["shares"] == trade["shares"]
    actions = {a["ticker"]: a for a in json.loads(store.get_last_recommendation().actions_json)}
    assert actions["AAPL"]["shares"] == trade["shares"] and actions["AAPL"]["sek_estimate"] > 0

    assert f"Sell {trade['shares']:,} share" in sent[0]
    assert "No size suggested" in sent[0]                # the add says why it has none

    # A later hold drops the size with the view it came from.
    _fake_llm(monkeypatch, [_plan("AAPL"), _plan("VOLV-B.ST")])
    account_plan.write_plans(slug)
    notes = json.loads(store.get_meta("paper_position_notes"))
    assert "stance_trade" not in notes["AAPL"] and "stance_trade" not in notes["VOLV-B.ST"]


def test_an_unpriced_holding_blocks_every_size(paper_dir, mock_market, sent, monkeypatch):
    slug = _account()
    _fake_llm(monkeypatch, [_plan("AAPL", stance="trim", suggested_weight_pct=40),
                            _plan("VOLV-B.ST")])
    real = paper.sek_prices_for
    monkeypatch.setattr(paper, "sek_prices_for", lambda store, tickers, cmap, native: {
        t: v for t, v in real(store, tickers, cmap, native).items() if t != "VOLV-B.ST"})
    out = {p["ticker"]: p for p in account_plan.write_plans(slug)}
    assert "VOLV-B.ST" in out["AAPL"]["trade"]["problem"]
    assert "shares" not in out["AAPL"]["trade"]


def test_adds_beyond_the_cash_are_said():
    trades = {"A": {"side": "buy", "shares": 3, "sek": 5000},
              "B": {"side": "sell", "shares": 1, "sek": 1000}}
    assert account_plan.funding_note(trades, 6000) == ""
    assert "still leaves it short" in account_plan.funding_note(trades, 1000)
    assert "which covers it" in account_plan.funding_note(trades, 4500)
    del trades["B"]
    assert "deposit" in account_plan.funding_note(trades, 1000)


def test_tickets_use_the_orderbook_the_account_holds(paper_dir, mock_market, fake_montrose,
                                                     monkeypatch):
    import fundmgr.broker.montrose as m
    import fundmgr.notify.send as send_mod
    calls: list[tuple] = []
    monkeypatch.setattr(send_mod, "send_telegram",
                        lambda text, **kw: calls.append((text, kw)) or True)
    real_plans = account_plan.write_plans
    monkeypatch.setattr(account_plan, "write_plans", lambda *a, **k: [])
    slug, _log = accounts.create_from_montrose("Svenska aktier")
    monkeypatch.setattr(account_plan, "write_plans", real_plans)

    made: list[tuple] = []
    base = m.Session

    class Session(base):
        def create_trade_ticket(self, side, orderbook_id, quantity, account_id):
            made.append((side, orderbook_id, quantity, account_id))
            return f"https://app.montrose.io/trade?ticketId=t{len(made)}"
    monkeypatch.setattr(m, "Session", Session)

    _fake_llm(monkeypatch, [_plan("AAPL", stance="exit"),
                            _plan("VOLV-B.ST", stance="add", suggested_weight_pct=30)])
    out = {p["ticker"]: p for p in account_plan.write_plans(slug)}

    # Sells first, each on the orderbook the holding was read from, in this account.
    assert made[0] == ("Sell", 12, 5, "A1")
    assert made[1][:2] == ("Buy", 11) and made[1][3] == "A1"
    assert out["AAPL"]["trade"]["ticket_url"].endswith("t1")
    text, kw = calls[-1]
    assert [row[0][0] for row in kw["buttons"]] == [
        "SELL 5 AAPL", f"BUY {made[1][2]} VOLV-B.ST"]
    assert "nothing is placed until you do" in text

    # Once the sale is in the account, the size and its ticket are gone.
    fake_montrose["holdings"]["A1"]["positions"] = [
        p for p in fake_montrose["holdings"]["A1"]["positions"] if p["orderbookId"] != 12]
    monkeypatch.setattr(account_plan, "write_plans", lambda *a, **k: [])
    accounts.sync_account(slug, notify=False)
    _meta, store = paper.open_portfolio(slug)
    notes = json.loads(store.get_meta("paper_position_notes"))
    assert "stance_trade" not in notes.get("AAPL", {})
    assert notes["VOLV-B.ST"]["stance_trade"]["ticket_url"]


def test_a_failed_ticket_keeps_the_size(paper_dir, mock_market, fake_montrose, sent, monkeypatch):
    real_plans = account_plan.write_plans
    monkeypatch.setattr(account_plan, "write_plans", lambda *a, **k: [])
    slug, _log = accounts.create_from_montrose("Svenska aktier")
    monkeypatch.setattr(account_plan, "write_plans", real_plans)
    _fake_llm(monkeypatch, [_plan("AAPL", stance="exit"), _plan("VOLV-B.ST")])
    out = {p["ticker"]: p for p in account_plan.write_plans(slug)}   # the fake has no ticket tool
    assert out["AAPL"]["trade"]["shares"] == 5
    assert "ticket_url" not in out["AAPL"]["trade"]
    assert "No Montrose ticket" in sent[-1]


def test_the_size_shows_on_the_holding(client):
    client.post("/accounts/create-from-snapshot", data={
        "name": "Utländska aktier", "snapshot_text": json.dumps(SNAPSHOT),
        "benchmark": "URTH"}, follow_redirects=False)
    _meta, store = paper.open_portfolio("utlandska-aktier")
    store.set_meta("paper_position_notes", json.dumps({
        "AAPL": {"stance": "trim", "stance_reason": "Too large", "stance_at": "2026-12-03",
                 "stance_trade": {"side": "sell", "shares": 2, "sek": 4000.0,
                                  "from_weight_pct": 71.4, "to_weight_pct": 42.9,
                                  "ticket_url": "https://app.montrose.io/trade?ticketId=x"}},
    }))
    page = client.get("/accounts/utlandska-aktier").text
    assert "view: trim 2" in page
    assert "Sell 2 shares ≈ 4,000 SEK → 42.9% of the account (now 71.4%)" in page
    assert 'href="https://app.montrose.io/trade?ticketId=x"' in page
