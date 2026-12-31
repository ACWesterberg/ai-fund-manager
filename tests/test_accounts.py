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


# ── One Montrose instrument, one ticker ───────────────────────────────────────

@pytest.fixture
def alphabet(fake_montrose, mock_market, monkeypatch):
    """39 Class A shares, with Yahoo quoting both share classes."""
    from tests.test_paper import FAKE_NATIVE
    monkeypatch.setitem(FAKE_NATIVE, "GOOGL", 290.0)
    monkeypatch.setitem(FAKE_NATIVE, "GOOGN", 43.0)
    monkeypatch.setattr(accounts, "_known_symbols",
                        lambda store: {"GOOGL": "USD", "AAPL": "USD", "VOLV-B.ST": "SEK"})
    account = fake_montrose["holdings"]["A1"]
    account["positions"] = [
        _position(1278, "GOOGL", "Alphabet Inc- Class A", "USD", 39, 113_100, 0)]
    account["currencyPositions"] = [{"currencyCode": "SEK", "balance": 90_000}]
    return account


def _buy_pref_shares(account):
    account["positions"].append(
        _position(8948, "GOOGN", "Alphabet Pref B", "USD", 200, 86_000, 0))
    account["currencyPositions"] = [{"currencyCode": "SEK", "balance": 4_000}]


def test_a_new_share_class_is_its_own_holding(paper_dir, alphabet, sent, no_plans):
    slug, _ = accounts.create_from_montrose("Svenska aktier")
    _buy_pref_shares(alphabet)
    accounts.sync_all()
    _meta, store = paper.open_portfolio(slug)
    pos = {p.ticker: (p.shares, p.avg_cost_sek) for p in store.get_positions()}
    assert pos == {"GOOGL": (39, 2900), "GOOGN": (200, 430)}
    assert store.get_cash() == pytest.approx(4_000)
    assert store.get_cash_flows() == []         # the cash paid for it, nothing was put in
    assert accounts.sync_all() == ["Svenska aktier: no change"]


def test_an_account_opened_with_both_classes_keeps_them_apart(paper_dir, alphabet):
    _buy_pref_shares(alphabet)
    slug, _ = accounts.create_from_montrose("Svenska aktier")
    _meta, store = paper.open_portfolio(slug)
    assert {p.ticker: p.shares for p in store.get_positions()} == {"GOOGL": 39, "GOOGN": 200}


@pytest.mark.parametrize("quote", [None, 290.0])    # not quoted; quoted nowhere near the price
def test_an_unconfirmed_instrument_is_named_not_guessed(paper_dir, alphabet, sent, no_plans,
                                                        monkeypatch, quote):
    from tests.test_paper import FAKE_NATIVE
    monkeypatch.setitem(FAKE_NATIVE, "GOOGN", quote)
    slug, _ = accounts.create_from_montrose("Svenska aktier")
    _buy_pref_shares(alphabet)
    accounts.sync_all()
    _meta, store = paper.open_portfolio(slug)
    assert {p.ticker: p.shares for p in store.get_positions()} == {"GOOGL": 39}
    assert "Alphabet Pref B (GOOGN)" in sent[0] and "fund montrose-map 8948" in sent[0]


def test_two_instruments_on_one_ticker_are_not_merged(paper_dir, alphabet, sent, no_plans):
    from fundmgr.broker import reconcile
    slug, _ = accounts.create_from_montrose("Svenska aktier")
    _buy_pref_shares(alphabet)
    alphabet["positions"].reverse()
    reconcile.pin_instrument(8948, "GOOGL")
    accounts.sync_all()
    _meta, store = paper.open_portfolio(slug)
    assert {p.ticker: p.shares for p in store.get_positions()} == {"GOOGL": 39}
    assert "different instrument" in sent[0]


def test_a_holding_two_instruments_claim_is_not_sold(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    result = accounts.sync_account(slug, {"holdings": SNAPSHOT["holdings"][:1] + [
        {"name": n, "yahoo_ticker": "AAPL", "orderbook_id": ob, "shares": 5, "avg_cost_sek": 1800}
        for n, ob in (("One", 1), ("Two", 2))]})
    assert result["changes"] == []
    assert any("no sale booked" in w for w in result["warnings"])


def test_an_unplaced_row_holds_back_the_sale_it_may_explain(paper_dir, mock_market, sent, no_plans):
    slug = _account()       # Apple was booked without an ISIN or an orderbookId
    unknown = {"name": "Apple Inc", "orderbook_id": 12, "shares": 5, "avg_cost_sek": 1800}
    result = accounts.sync_account(slug, {"holdings": SNAPSHOT["holdings"][:1] + [unknown]})
    assert result["changes"] == []
    result = accounts.sync_account(slug, {"holdings": SNAPSHOT["holdings"][:1]})
    assert [(c["ticker"], c["kind"]) for c in result["changes"]] == [("AAPL", "closed")]


def test_a_foreign_listing_is_found_by_its_own_ticker(paper_dir, mock_market, monkeypatch):
    from tests.test_paper import FAKE_FX, FAKE_NATIVE
    monkeypatch.setitem(FAKE_NATIVE, "ABI.BR", 70.0)
    monkeypatch.setitem(FAKE_FX, "EUR", 11.0)
    monkeypatch.setattr(paper, "detect_currency", lambda t: "EUR")
    row = {"name": "AB Inbev", "montrose_ticker": "ABI", "orderbook_id": 3216,
           "currency": "EUR", "shares": 1, "price_sek": 780.0}
    assert accounts.resolve_snapshot(None, [row])[0]["ticker"] == "ABI.BR"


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
    monkeypatch.setattr(paper, "sek_prices_for", lambda store, tickers, cmap, native, cached_only=False: {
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

    _market(monkeypatch, 60)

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
    _market(monkeypatch, 60)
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


# ── Tickets that wait for the open (engine/account_tickets.py) ────────────────

def _market(monkeypatch, minutes):
    """Every market has been open this many minutes; 0 means shut."""
    from fundmgr.engine import account_tickets
    monkeypatch.setattr(account_tickets, "minutes_open", lambda mic, now=None: float(minutes))


@pytest.fixture
def waiting(paper_dir, mock_market, fake_montrose, monkeypatch):
    """A linked account whose plan was written with the market shut: an exit of
    AAPL and an add of VOLV-B.ST, both waiting. Returns what the tests poke at."""
    import fundmgr.broker.montrose as m
    import fundmgr.data.quotes as quotes
    import fundmgr.evidence as evidence
    import fundmgr.notify.send as send_mod
    from fundmgr.engine import account_tickets

    calls: list[tuple] = []
    monkeypatch.setattr(send_mod, "send_telegram",
                        lambda text, **kw: calls.append((text, kw)) or True)
    real_plans = account_plan.write_plans
    monkeypatch.setattr(account_plan, "write_plans", lambda *a, **k: [])
    slug, _log = accounts.create_from_montrose("Svenska aktier")
    monkeypatch.setattr(account_plan, "write_plans", real_plans)

    made: list[tuple] = []

    class Session(m.Session):
        def create_trade_ticket(self, side, orderbook_id, quantity, account_id):
            made.append((side, orderbook_id, quantity))
            return f"https://app.montrose.io/trade?ticketId=t{len(made)}"
    monkeypatch.setattr(m, "Session", Session)

    _market(monkeypatch, 0)
    _fake_llm(monkeypatch, [_plan("AAPL", stance="exit"),
                            _plan("VOLV-B.ST", stance="add", suggested_weight_pct=30)])
    out = {p["ticker"]: p for p in account_plan.write_plans(slug)}
    _meta, store = paper.open_portfolio(slug)
    ref = {t: out[t]["trade"]["ref_price"] for t in out}
    state = {"prices": dict(ref), "news": {}}
    monkeypatch.setattr(quotes, "live_price", lambda t: state["prices"].get(t))
    monkeypatch.setattr(evidence, "news_items",
                        lambda t, max_items=8: state["news"].get(t, []))

    def trade(ticker):
        return json.loads(store.get_meta("paper_position_notes"))[ticker]["stance_trade"]

    return {"slug": slug, "store": store, "out": out, "made": made, "calls": calls,
            "ref": ref, "state": state, "trade": trade, "tickets": account_tickets}


def test_a_plan_written_with_the_market_shut_makes_no_ticket(waiting):
    assert waiting["made"] == []
    for ticker in ("AAPL", "VOLV-B.ST"):
        trade = waiting["trade"](ticker)
        assert trade["status"] == "waiting" and "ticket_url" not in trade
        assert trade["ref_price"] and trade["mic"]
    text, kw = waiting["calls"][-1]
    assert "No order tickets yet" in text and "nothing is placed" not in text
    labels = [row[0] for row in kw["buttons"]]
    assert [lab for lab, _ in labels] == ["✗ Skip SELL 5 AAPL",
                                          f"✗ Skip BUY {waiting['trade']('VOLV-B.ST')['shares']} VOLV-B.ST"]
    assert all(data.startswith("at:skip:") for _, data in labels)


def test_tickets_follow_once_the_market_has_been_open_long_enough(waiting, monkeypatch):
    tickets = waiting["tickets"]
    _market(monkeypatch, 3)                       # open, but the quote is still Friday's
    assert tickets.run_due() == [] and waiting["made"] == []

    _market(monkeypatch, 25)
    log = tickets.run_due()
    assert log == ["Svenska aktier: 2 ticket(s) made, 0 held back"]
    assert [m[:2] for m in waiting["made"]] == [("Sell", 12), ("Buy", 11)]
    assert waiting["trade"]("AAPL")["status"] == "ticketed"
    assert "no news since" in waiting["trade"]("AAPL")["check"]
    text, kw = waiting["calls"][-1]
    assert "after the open" in text and "✅" in text and "nothing is placed until you do" in text
    assert all(row[0][1].startswith("https://app.montrose.io/trade") for row in kw["buttons"])

    assert tickets.run_due() == []                # nothing is offered twice
    assert len(waiting["made"]) == 2


def test_a_us_quote_is_live_and_a_nordic_one_is_late(waiting):
    tickets = waiting["tickets"]
    assert tickets.due_after_min("XNYS") == 5
    assert tickets.due_after_min("XSTO") == 20


def test_a_jump_since_the_plan_holds_the_ticket_back(waiting, monkeypatch):
    tickets = waiting["tickets"]
    waiting["state"]["prices"]["AAPL"] = waiting["ref"]["AAPL"] * 1.09
    _market(monkeypatch, 25)
    assert tickets.run_due() == ["Svenska aktier: 1 ticket(s) made, 1 held back"]
    assert [m[0] for m in waiting["made"]] == ["Buy"]          # the exit got no ticket
    held = waiting["trade"]("AAPL")
    assert held["status"] == "held" and "up 9.0% since the plan" in held["check"]
    text, kw = waiting["calls"][-1]
    assert "held back" in text
    row = next(r for r in kw["buttons"] if r[0][1].startswith("at:make:"))
    assert row[0] == ("🎫 SELL 5 AAPL anyway", f"at:make:{held['id']}")
    assert row[1] == ("✗ Skip", f"at:skip:{held['id']}")

    # The investor can still ask for it.
    assert "Ticket made" in tickets.make(held["id"])
    assert waiting["made"][-1][:2] == ("Sell", 12)
    assert waiting["trade"]("AAPL")["status"] == "ticketed"
    assert waiting["calls"][-1][1]["buttons"][0][0][0] == "SELL 5 AAPL"


def test_a_slide_holds_an_add_back_too(waiting, monkeypatch):
    waiting["state"]["prices"]["VOLV-B.ST"] = waiting["ref"]["VOLV-B.ST"] * 0.93
    _market(monkeypatch, 25)
    waiting["tickets"].run_due()
    assert "down 7.0% since the plan" in waiting["trade"]("VOLV-B.ST")["check"]


def test_the_move_limit_follows_the_names_own_days(waiting):
    tickets, store = waiting["tickets"], waiting["store"]
    assert tickets.move_limit_pct(store, "AAPL") == tickets.MOVE_FLOOR_PCT   # one close on file

    def series(ticker, step):
        price, rows = 100.0, []
        for day in range(1, 15):
            price *= 1 + (step if day % 2 else -step)
            rows.append({"date": f"2026-11-{day:02d}", "open": price, "high": price,
                         "low": price, "close": price, "volume": 1})
        store.save_prices(ticker, rows)
    series("CALM", 0.005)
    series("WILD", 0.04)
    series("MAD", 0.20)
    assert tickets.move_limit_pct(store, "CALM") == tickets.MOVE_FLOOR_PCT
    assert 9 < tickets.move_limit_pct(store, "WILD") < 11
    assert tickets.move_limit_pct(store, "MAD") == tickets.MOVE_CAP_PCT


def _headline(when, title="Apple raises guidance"):
    return {"headline": title, "publisher": "Wire", "published": when, "summary": "", "url": ""}


def test_news_since_the_plan_is_judged(waiting, monkeypatch):
    tickets = waiting["tickets"]
    waiting["state"]["news"]["AAPL"] = [
        _headline("2020-01-01T10:00:00Z", "Old story"),              # before the plan
        _headline("2099-01-01T10:00:00Z")]
    seen = {}

    def judge(ticker, trade, note, move, headlines):
        seen["headlines"] = [h["headline"] for h in headlines]
        return {"proceed": False, "reason": "Apple raised its guidance this morning"}
    monkeypatch.setattr(tickets, "judge_news", judge)
    _market(monkeypatch, 25)
    tickets.run_due()
    assert seen["headlines"] == ["Apple raises guidance"]
    held = waiting["trade"]("AAPL")
    assert held["status"] == "held" and "raised its guidance" in held["check"]
    assert "• 2099-01-01: Apple raises guidance" in waiting["calls"][-1][0]
    assert waiting["trade"]("VOLV-B.ST")["status"] == "ticketed"


def test_news_that_changes_nothing_lets_the_ticket_through(waiting, monkeypatch):
    tickets = waiting["tickets"]
    waiting["state"]["news"]["AAPL"] = [_headline("2099-01-01T10:00:00Z", "Tech stocks mixed")]
    monkeypatch.setattr(tickets, "judge_news", lambda *a: {"proceed": True, "reason": ""})
    _market(monkeypatch, 25)
    tickets.run_due()
    done = waiting["trade"]("AAPL")
    assert done["status"] == "ticketed" and "1 new headline, none that changes" in done["check"]


def test_news_that_cannot_be_judged_holds_the_ticket_back(waiting, monkeypatch):
    tickets = waiting["tickets"]
    waiting["state"]["news"]["AAPL"] = [_headline("2099-01-01T10:00:00Z")]
    _market(monkeypatch, 25)                      # no OPENAI_API_KEY: the judge cannot run
    tickets.run_due()
    assert "news check could not run" in waiting["trade"]("AAPL")["check"]


def test_a_headline_with_a_day_but_no_time_counts_from_the_next_day(waiting, monkeypatch):
    from datetime import datetime, timezone
    import fundmgr.evidence as evidence
    tickets = waiting["tickets"]
    monkeypatch.setattr(evidence, "news_items", lambda t, max_items=8: [
        _headline("2026-12-20", "Same day"), _headline("2026-12-21", "Next day"),
        _headline("", "Undated"), _headline(str(int(datetime(2026, 12, 20, 19, tzinfo=timezone.utc)
                                                    .timestamp())), "Epoch, later that evening")])
    plan_time = datetime(2026, 12, 20, 17, 11, tzinfo=timezone.utc)
    assert [h["headline"] for h in tickets.news_since("AAPL", plan_time)] == [
        "Next day", "Epoch, later that evening"]


def test_a_skipped_trade_gets_no_ticket_and_can_come_back(waiting, monkeypatch):
    tickets = waiting["tickets"]
    trade_id = waiting["trade"]("AAPL")["id"]
    assert "No ticket will be made" in tickets.dismiss(trade_id)
    _market(monkeypatch, 25)
    assert tickets.run_due() == ["Svenska aktier: 1 ticket(s) made, 0 held back"]
    assert [m[0] for m in waiting["made"]] == ["Buy"]
    assert waiting["trade"]("AAPL")["status"] == "dismissed"

    assert "Restored" in tickets.restore(trade_id)
    tickets.run_due()
    assert waiting["made"][-1][:2] == ("Sell", 12)

    with pytest.raises(LookupError):
        tickets.dismiss("deadbeef")


def test_no_price_waits_then_says_so(waiting, monkeypatch):
    tickets = waiting["tickets"]
    waiting["state"]["prices"]["AAPL"] = None
    _market(monkeypatch, 25)
    tickets.run_due()
    assert waiting["trade"]("AAPL")["status"] == "waiting"       # tried again on the next pass
    _market(monkeypatch, tickets.GIVE_UP_MIN + 5)
    tickets.run_due()
    held = waiting["trade"]("AAPL")
    assert held["status"] == "held" and "no price" in held["check"]


def test_a_sale_made_by_hand_meanwhile_leaves_nothing_to_ticket(waiting, monkeypatch):
    waiting["store"].upsert_position("AAPL", 0, 0)
    _market(monkeypatch, 25)
    waiting["tickets"].run_due()
    assert [m[0] for m in waiting["made"]] == ["Buy"]
    assert waiting["trade"]("AAPL")["status"] == "dismissed"


def test_an_old_plan_is_not_acted_on(waiting, monkeypatch):
    from datetime import datetime, timedelta, timezone
    _market(monkeypatch, 25)
    later = datetime.now(timezone.utc) + timedelta(days=8)
    assert waiting["tickets"].run_due(now=later) == []
    assert waiting["made"] == [] and "too old" in waiting["trade"]("AAPL")["check"]


def test_the_dashboard_can_skip_and_bring_back(client, fake_montrose, monkeypatch):
    real_plans = account_plan.write_plans
    monkeypatch.setattr(account_plan, "write_plans", lambda *a, **k: [])
    slug, _log = accounts.create_from_montrose("Svenska aktier")
    monkeypatch.setattr(account_plan, "write_plans", real_plans)
    _market(monkeypatch, 0)
    _fake_llm(monkeypatch, [_plan("AAPL", stance="exit"), _plan("VOLV-B.ST")])
    account_plan.write_plans(slug, notify=False)
    _meta, store = paper.open_portfolio(slug)
    trade_id = json.loads(store.get_meta("paper_position_notes"))["AAPL"]["stance_trade"]["id"]

    page = client.get(f"/accounts/{slug}").text
    assert "No order ticket yet" in page and f"/trade/{trade_id}/skip" in page

    r = client.post(f"/accounts/{slug}/trade/{trade_id}/skip", follow_redirects=False)
    assert r.status_code == 303 and "Skipped" in r.headers["location"].replace("+", " ")
    page = client.get(f"/accounts/{slug}").text
    assert f"/trade/{trade_id}/undo" in page and f"/trade/{trade_id}/skip" not in page

    client.post(f"/accounts/{slug}/trade/{trade_id}/undo", follow_redirects=False)
    assert f"/trade/{trade_id}/skip" in client.get(f"/accounts/{slug}").text
    assert client.post(f"/accounts/{slug}/trade/{trade_id}/sell", follow_redirects=False).status_code == 404


def test_calendars_for_holdings_outside_the_universe():
    from datetime import datetime, timezone
    from fundmgr.data.market_hours import calendar_for, minutes_open
    assert calendar_for("XVIVO.ST") == "XSTO" and calendar_for("META") == "XNYS"
    assert calendar_for("AAPL", "NASDAQ") == "XNAS" and calendar_for("X.ZZ") is None
    assert minutes_open("XSTO", datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)) == 0      # Sunday
    assert minutes_open("XSTO", datetime(2026, 12, 21, 8, 25, tzinfo=timezone.utc)) == 25     # 09:25 CET
    assert minutes_open("XNYS", datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc)) == 10
    assert minutes_open("XSTO", datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)) == 0       # Christmas Eve


# ── Why the last sync failed ──────────────────────────────────────────────────

def test_a_sync_failure_is_noted_and_cleared_by_a_good_sync(paper_dir, mock_market, sent, no_plans):
    slug = _account()
    accounts._note_sync_error(slug, "x" * 500)
    _meta, store = paper.open_portfolio(slug)
    noted = json.loads(store.get_meta(accounts.SYNC_ERROR_KEY))
    assert len(noted["reason"]) == 200 and noted["login"] is False and noted["at"]
    accounts.sync_account(slug, json.dumps(SNAPSHOT), notify=False)
    assert store.get_meta(accounts.SYNC_ERROR_KEY) is None


def test_a_lost_login_is_noted_on_every_linked_account(paper_dir, mock_market, sent, monkeypatch):
    from fundmgr.broker import montrose
    slug = _account()
    other, _log = accounts.create_account("Utländska aktier", json.dumps(SNAPSHOT))
    linked = [{"slug": s, "name": s} for s in (slug, other)]
    monkeypatch.setattr(accounts, "linked_accounts", lambda: linked)

    def refuse(*a, **kw):
        raise montrose.LoginRequired("no token")
    monkeypatch.setattr(accounts, "sync_account", refuse)
    accounts.sync_all(notify=False)
    for s in (slug, other):
        assert json.loads(paper.open_portfolio(s)[1].get_meta(accounts.SYNC_ERROR_KEY))["login"]
