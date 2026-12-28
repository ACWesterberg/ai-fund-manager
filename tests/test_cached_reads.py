"""Reads a page may do: what is on disk, never a fetch. And taking a decision back."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from fundmgr import paper
from fundmgr.data import fx
from fundmgr.state.store import Store


class FakeCache:
    def __init__(self, rates: dict[str, float]) -> None:
        self.rates = rates

    def get_fx_rate(self, pair: str, day: str, spot: bool = False) -> float | None:
        return self.rates.get(day)


def _day(back: int) -> str:
    return (datetime.utcnow().date() - timedelta(days=back)).isoformat()


def test_cached_rate_takes_the_newest_and_not_an_old_one(monkeypatch: pytest.MonkeyPatch) -> None:
    import financedata.cache as cache
    monkeypatch.setattr(cache, "get_cache", lambda: FakeCache({_day(2): 9.5, _day(3): 9.9}))
    assert fx.cached_rate_to_sek("USD") == 9.5 and fx.cached_rate_to_sek("sek") == 1.0
    monkeypatch.setattr(cache, "get_cache", lambda: FakeCache({_day(8): 9.5}))
    assert fx.cached_rate_to_sek("USD") is None


def test_cached_only_prices_handle_pence_and_never_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object) -> None:
        raise AssertionError("fetched")
    monkeypatch.setattr(fx, "rate_to_sek", refuse)
    monkeypatch.setattr(fx, "cached_rate_to_sek", lambda cur: {"GBP": 13.0}.get(cur))
    assert paper.to_sek_price(200.0, "GBp", cached_only=True) == pytest.approx(26.0)
    assert paper.to_sek_price(200.0, "USD", cached_only=True) is None


def test_meta_prefix_and_delete(tmp_path: Path) -> None:
    store = Store(tmp_path / "f.db")
    store.set_meta("ui_today:a", "1")
    store.set_meta("uixtoday:b", "2")  # an underscore is not a wildcard here
    assert store.list_meta("ui_today:") == {"a": "1"}
    store.delete_meta("ui_today:a")
    assert store.get_meta("ui_today:a") is None


def test_only_a_closed_order_review_can_be_reopened(tmp_path: Path) -> None:
    store = Store(tmp_path / "f.db")
    hold = store.record_review("A.ST", "stop_review", "hold")
    trim = store.record_review("B.ST", "stop_review", "trim", trim_pct=50)
    assert not store.reopen_review(hold) and not store.reopen_review(trim)
    store.resolve_review(trim, "dismissed")
    assert store.reopen_review(trim)
    assert store.get_review(trim)["status"] == "open" and store.get_review("nope") is None


def test_unskip_leaves_a_booked_row_alone(tmp_path: Path) -> None:
    store = Store(tmp_path / "f.db")
    store.initialise(1000)
    store.skip_broker_row(1, "DEPOSIT", "2026-12-01", 100.0, "")
    store.book_broker_cash(2, "DEPOSIT", "2026-12-01", 100.0, "", flow=True)
    assert store.unskip_broker_row(1) and not store.unskip_broker_row(2)
    assert set(store.get_broker_imports()) == {2}
