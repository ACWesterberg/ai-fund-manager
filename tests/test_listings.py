"""The weekly stock list: what is added, switched off, and left alone."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from click.testing import CliRunner

from fundmgr import cli
from fundmgr import config as config_module
from fundmgr.broker import montrose
from fundmgr.config import UniverseTicker, load_universe
from fundmgr.data import listings
from fundmgr.state.store import Store

TODAY = date(2027, 1, 3)
RECENT, LONG_AGO = "2026-12-30", "2026-07-10"


def row(ticker: str, name: str = "", enabled: bool = True) -> UniverseTicker:
    return UniverseTicker(name=name or f"{ticker.split('.')[0]} AB", yahoo_ticker=ticker, isin="", country="SE",
                          exchange="OMXS", sector="Unknown", enabled=enabled)


def quote(symbol: str, name: str = "", cap: float | None = 2e9, volume: float = 100_000, price: float = 50,
          age: int = 200, region: str = "se", currency: str = "SEK", kind: str = "EQUITY") -> dict:
    first = datetime(TODAY.year, TODAY.month, TODAY.day, tzinfo=timezone.utc) - timedelta(days=age)
    return {"symbol": symbol, "longName": name or f"{symbol.split('.')[0]} AB", "marketCap": cap, "currency": currency,
            "averageDailyVolume3Month": volume, "regularMarketPrice": price, "region_code": region, "quoteType": kind,
            "firstTradeDateMilliseconds": first.timestamp() * 1000}


BASE = [row(f"N{i}.ST") for i in range(20)]


def run(quotes: list[dict], base: list[UniverseTicker] | None = None, prices: dict[str, str] | None = None,
        changes: dict | None = None, refused: dict[str, str] | None = None) -> tuple[listings.Result, dict]:
    base = BASE if base is None else base
    found = listings.to_listings([quote(r.yahoo_ticker) for r in base] + quotes, lambda _c: 1.0)
    return listings.compare(base, found, changes or {"added": {}, "off": {}}, TODAY,
                            lambda names: {k: (prices or {}).get(k, RECENT) for k in names}, lambda _new: refused or {})


def test_a_new_company_is_added_and_small_ones_are_not() -> None:
    result, changes = run([quote("NEW.ST", "New AB (publ)"), quote("TINY.ST", cap=1e8), quote("THIN.ST", volume=10),
                           quote("WARRANT.ST", kind="ETF"), quote("NEW-BTA.ST"), quote("ELSE.DE")])
    assert [x.symbol for x in result.added] == ["NEW.ST"] and not result.waiting
    assert changes["added"]["NEW.ST"] | {"since": ""} == {
        "name": "New AB (publ)", "yahoo_ticker": "NEW.ST", "isin": "", "country": "SE", "exchange": "OMXS",
        "sector": "Unknown", "enabled": "true", "since": ""}
    assert result.total == 21


def test_floors_are_in_kronor() -> None:
    found = listings.to_listings([quote("EUR.HE", cap=60e6, currency="EUR", region="fi")], lambda c: {"EUR": 11.0}[c])
    assert found["EUR.HE"].cap_msek == pytest.approx(660)


def test_what_waits_says_why() -> None:
    result, changes = run([quote("FRESH.ST", age=10), quote("NOTHERE.ST"), quote("ODD.ST", cap=None, volume=1_000_000),
                           quote("FUND.ST", "XACT Nordic", cap=None, volume=1_000_000)],
                          refused={"NOTHERE.ST": "not found at Montrose"})
    assert {t: why for t, _n, why in result.waiting} == {
        "FRESH.ST": "listed less than four weeks ago", "NOTHERE.ST": "not found at Montrose",
        "ODD.ST": "Yahoo gives no market value, so it may not be a company"}
    assert not result.added and not changes["added"]


def test_a_name_missing_from_yahoo_but_trading_stays() -> None:
    result, changes = run([], base=[*BASE, row("PLEJD.ST")])
    found = listings.to_listings([quote(r.yahoo_ticker) for r in BASE], lambda _c: 1.0)
    result, changes = listings.compare([*BASE, row("PLEJD.ST")], found, {"added": {}, "off": {}}, TODAY,
                                       lambda names: {k: RECENT for k in names}, lambda _n: {})
    assert not result.changed and not changes["off"]


def test_a_name_without_prices_is_switched_off_and_can_come_back() -> None:
    result, changes = run([], prices={"N3.ST": LONG_AGO, "N4.ST": ""})
    assert [(t, day) for t, _n, day in result.gone] == [("N3.ST", LONG_AGO), ("N4.ST", "never")]
    assert result.total == 18
    again, kept = run([], prices={"N3.ST": LONG_AGO, "N4.ST": ""}, changes=changes)
    assert not again.changed and kept["off"] == changes["off"]
    back, after = run([], prices={"N4.ST": ""}, changes=changes)
    assert back.back == ["N3.ST"] and set(after["off"]) == {"N4.ST"}


def test_funds_are_switched_off_only_without_a_market_value() -> None:
    base = [*BASE, row("FPI.CO", "Formuepleje Global akk"), row("HASKO.ST", "Hasko Index AB")]
    found = listings.to_listings([quote(r.yahoo_ticker) for r in [*BASE, base[-1]]], lambda _c: 1.0)
    result, changes = listings.compare(base, found, {"added": {}, "off": {}}, TODAY,
                                       lambda names: {k: RECENT for k in names}, lambda _n: {})
    assert result.funds == [("FPI.CO", "Formuepleje Global akk")] and changes["off"]["FPI.CO"]["why"] == "fund"


def test_a_changed_ticker_is_followed_below_the_floors(tmp_path) -> None:
    result, changes = run([quote("CDLR.ST", "Cadeler plc", cap=1e8, age=40)], base=[*BASE, row("CADLR.ST", "Cadeler A/S")],
                          prices={"CADLR.ST": "2026-11-05"})
    assert result.moved == [("CADLR.ST", "CDLR.ST")] and "CDLR.ST" in changes["added"]
    store = Store(tmp_path / "x.db")
    store.save_prices("CADLR.ST", [{"date": d, "open": 1, "high": 1, "low": 1, "close": c, "volume": 1}
                                   for d, c in (("2026-11-01", 50.0), ("2026-12-30", 51.0))])
    found = listings.to_listings([quote("CDLR.ST", age=40), quote("CDLR.OL", age=40, region="no")], lambda _c: 1.0)
    listings.carry_history(store, [("CADLR.ST", "CDLR.ST"), ("CADLR.ST", "CDLR.OL")], found)
    assert [r["close"] for r in store.get_prices("CDLR.ST")] == [50.0] and not store.get_prices("CDLR.OL")


def test_a_reading_that_looks_wrong_changes_nothing() -> None:
    with pytest.raises(listings.Refused, match="far fewer"):
        run([], changes={"added": {}, "off": {}, "read": 100})
    with pytest.raises(listings.Refused, match="not believable"):
        run([], prices={r.yahoo_ticker: "" for r in BASE[:6]})


# ── Laid over the file ────────────────────────────────────────────────────────

@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(listings, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(listings, "DATA_DIR", tmp_path / "data")
    text = "name,yahoo_ticker,isin,country,exchange,sector,enabled\nA,A.ST,,SE,OMXS,Unknown,true\nB,B.ST,,SE,OMXS,Unknown,true\n"
    for name in ("universe.csv", "universe_global.csv", "universe_buffett.csv"):
        (tmp_path / name).write_text(text)
    (tmp_path / "data" / "universe").mkdir(parents=True)
    return tmp_path


def names(path) -> dict[str, bool]:
    return {t.yahoo_ticker: t.enabled for t in load_universe(path)}


def test_the_changes_apply_to_the_broad_lists_only(folder) -> None:
    found = listings.to_listings([quote("NEW.ST")], lambda _c: 1.0)["NEW.ST"]
    listings._save(listings.folder() / "changes.json", json.dumps(
        {"added": {"NEW.ST": found.row("2027-01-03")}, "off": {"B.ST": {"why": "gone"}}}).encode())
    wanted = {"A.ST": True, "B.ST": False, "NEW.ST": True}
    assert names(folder / "universe.csv") == names(folder / "universe_global.csv") == wanted
    assert names(folder / "universe_buffett.csv") == {"A.ST": True, "B.ST": True}


@pytest.mark.parametrize("text", ["{", "[]", '{"added": []}', ""])
def test_a_damaged_file_leaves_the_plain_list(folder, text: str) -> None:
    (listings.folder() / "changes.json").write_text(text)
    assert names(folder / "universe.csv") == {"A.ST": True, "B.ST": True}


def test_refresh_saves_and_a_dry_run_does_not(folder, monkeypatch) -> None:
    store = Store(folder / "x.db")
    store.save_prices("A.ST", [{"date": RECENT, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}])
    store.save_prices("B.ST", [{"date": RECENT, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}])
    monkeypatch.setattr(listings, "_ask_again", lambda names: {k: RECENT for k in names})
    monkeypatch.setattr(listings, "montrose_check", lambda _new: {})
    quotes = [quote("A.ST"), quote("B.ST"), quote("NEW.ST")]
    assert listings.refresh(store, dry_run=True, quotes=quotes, today=TODAY).added and not listings.load_changes()["added"]
    listings.refresh(store, quotes=quotes, today=TODAY)
    assert names(folder / "universe.csv")["NEW.ST"] and (listings.folder() / "lists" / "2027-01-03.json.gz").exists()
    assert "No changes this week" in listings.summary(listings.refresh(store, quotes=quotes, today=TODAY))


# ── Montrose, and the command ─────────────────────────────────────────────────

def test_montrose_has_to_know_the_same_company(monkeypatch) -> None:
    rows = {"IG": [{"ticker": "IG", "name": "IG Group Holdings"}], "SKFVER B": [{"ticker": "SKFVER B", "name": "SKF Vertevo B"}],
            "SVEAF": [{"ticker": "SVEAF", "name": "Sveafastigheter"}], "Ilkka": [{"ticker": "ILK2S", "name": "Ilkka"}]}

    class Fake:
        def __enter__(self): return self
        def __exit__(self, *_a): return None
        def call_tool(self, _name, args): return {"structuredContent": {"result": rows.get(args["query"], [])}}

    monkeypatch.setattr(montrose, "Session", Fake)
    monkeypatch.setattr("fundmgr.broker.reconcile._unwrap", lambda r: r["structuredContent"]["result"])
    found = listings.to_listings([quote("IG.CO", "InstallatørGruppen A/S", region="dk"), quote("PJ.ST"),
                                  quote("SKFVER-B.ST", "SKF Vertevo AB"), quote("SVEAF-B.ST", "Sveafastigheter AB (publ)"),
                                  quote("ILKKA.HE", "Ilkka Oyj", region="fi")], lambda _c: 1.0)
    assert set(listings.montrose_check(list(found.values()))) == {"IG.CO", "PJ.ST"}


def test_every_name_waits_when_montrose_does_not_answer(monkeypatch) -> None:
    def broken():
        raise montrose.LoginRequired("login")
    monkeypatch.setattr(montrose, "Session", broken)
    found = listings.to_listings([quote("NEW.ST")], lambda _c: 1.0)
    assert listings.montrose_check(list(found.values())) == {"NEW.ST": "Montrose could not be asked"}


def test_a_failure_is_said_and_exits_with_an_error(monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(cli, "_get_store", lambda: (None, None))
    monkeypatch.setattr("fundmgr.notify.send.send_telegram", lambda text, **_k: sent.append(text))

    def broken(*_a, **_k):
        raise listings.Refused("Yahoo listed <3> names")
    monkeypatch.setattr(listings, "refresh", broken)
    answer = CliRunner().invoke(cli.cli, ["refresh-universe", "--notify"])
    assert answer.exit_code == 1 and "the old one stays" in sent[0] and "&lt;3&gt;" in sent[0]
