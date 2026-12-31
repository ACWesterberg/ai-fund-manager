"""What the buttons on Today do. Bookkeeping only: nothing here places an order.

Every action answers with one sentence for the toast and can be undone, which is
why none of them asks for the password again. A row from the broker is booked
only after a fresh read of Montrose, through the same checks as Telegram's Book.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fundmgr.web import today as t

GONE = "Already closed. Nothing was changed."
LOGIN = "Montrose needs a new login. Send /montrose_login in Telegram. Nothing was changed."


@dataclass
class Result:
    text: str
    undo: bool = False


class Refused(Exception):
    """The action could not be done; the text says why and that nothing changed."""


def _snapshot(item: t.Item) -> dict:
    """Enough to show the item under Earlier once its source is gone."""
    return {"title": item.title, "sub": item.sub, "ticker": item.ticker, "name": item.name}


def _placed_before(item: t.Item) -> str | None:
    return item.placed_at.isoformat(timespec="seconds") if item.placed_at else None


def _set_placed(store: Any, item_id: str, state: dict, at: str) -> None:
    kept = {k: state[k] for k in ("title", "sub", "ticker", "name") if k in state}
    t.save_state(store, item_id, {**kept, "state": "placed"}, datetime.fromisoformat(at))


# ── Orders ────────────────────────────────────────────────────────────────────

def placed(view: t.Today, item: t.Item, reason: str) -> Result:
    if not item.is_order or item.source == "broker":
        raise Refused(GONE)
    t.save_state(view.books[0].store, item.id, {"state": "placed", **_snapshot(item)}, view.now)
    return Result(f"{item.title}: waiting for the fill", undo=True)


def unplaced(view: t.Today, item: t.Item, reason: str) -> Result:
    t.clear_state(view.books[0].store, item.id)
    return Result(f"{item.title}: back in Waiting on you")


def decline(view: t.Today, item: t.Item, reason: str) -> Result:
    """Not doing it. A failure or a coming report cannot be declined."""
    if item.source not in ("review", "plan", "account", "line"):
        raise Refused(GONE)
    store = view.books[0].store
    state = {"state": "declined", "reason": reason, "was_placed": _placed_before(item),
             **_snapshot(item)}
    if item.source == "review":
        # Every open order review on the name, or the next older one would step forward.
        state["review_ids"] = [r for r in item.data["review_ids"]
                               if store.resolve_review(r, "dismissed")]
        if not state["review_ids"]:
            raise Refused(GONE)
    elif item.source == "account" and item.data["linked"]:
        from fundmgr.engine import account_tickets
        trade = item.data["trade"]
        state["account"], state["trade"] = item.book.slug, dict(trade)
        account_tickets.dismiss(trade["id"])
    t.save_state(store, item.id, state, view.now)
    verb = "set aside" if item.source == "line" else "not doing it"
    return Result(f"{item.title}: {verb}", undo=True)


def seen(view: t.Today, item: t.Item, reason: str) -> Result:
    if item.source not in ("report", "horizon", "lab"):
        raise Refused(GONE)
    t.save_state(view.books[0].store, item.id, {"state": "seen", **_snapshot(item)}, view.now)
    return Result(f"{item.title}: seen", undo=True)


def ticket(view: t.Today, item: t.Item, reason: str) -> Result:
    """Make the pre-filled order screen in Montrose. Not an order: it is approved there."""
    from fundmgr import cli
    cfg, store = t.deps()
    if item.source == "account" and item.data["linked"]:
        from fundmgr.engine import account_tickets
        account_tickets.make(item.data["trade"]["id"], notify=False)
    elif item.source == "review":
        if not cli._owed_ticket_buttons(cfg, store, [item.ticker]):
            raise Refused("Montrose made no ticket. Type the order in by hand.")
    elif item.source == "plan":
        from fundmgr.broker import tickets
        line = item.data["line"]
        tickets.create_tickets(cli._montrose_account(cfg), [line], cli._ticket_symbols(cfg, store))
        if not t._safe_ticket(line.url):
            raise Refused(f"Montrose made no ticket: {line.problem or 'no reason given'}")
        store.set_meta(t.TICKET_PREFIX + item.id, line.url)
    else:
        raise Refused(GONE)
    return Result(f"{item.title}: the ticket is ready")


# ── The ledger ────────────────────────────────────────────────────────────────

def _fresh_proposals(cfg: Any, store: Any) -> list:
    from fundmgr import cli
    return cli._montrose_report(cfg, store, t.import_since(cfg))[1]


def _open_order_reviews(store: Any, ticker: str | None) -> set[str]:
    return {r["review_id"] for r in store.get_open_reviews(tickers=[ticker])} if ticker else set()


def _book(view: t.Today, item_id: str, proposal: Any, snapshot: dict) -> Result:
    from fundmgr import cli
    from fundmgr.broker import importer
    cfg, store = t.deps()
    before = _open_order_reviews(store, proposal.ticker)
    importer.book(store, proposal)
    is_fill = proposal.kind == "fill"
    state = {"state": "booked", **snapshot}
    if is_fill:
        latest = store.get_transactions(limit=1)
        state["txn_id"] = latest[0].id if latest else None
        state["review_ids"] = sorted(before - _open_order_reviews(store, proposal.ticker))
    t.save_state(store, item_id, state, view.now)
    cli._mark_after_ledger_change(
        cfg, store, proposal.trade_date if is_fill
        else datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    if is_fill:
        name = snapshot["name"] or proposal.ticker
        return Result(f"{name} fill booked · {t.number(proposal.shares)} shares", undo=True)
    return Result(f"{proposal.category} booked · {proposal.amount_sek:+,.0f} SEK")


def book(view: t.Today, item: t.Item, reason: str) -> Result:
    from fundmgr.broker import importer
    if item.source != "broker":
        raise Refused(GONE)
    proposals = _fresh_proposals(*t.deps())
    return _book(view, item.id, importer.find(proposals, item.data["proposal"].broker_id),
                 _snapshot(item))


def skip(view: t.Today, item: t.Item, reason: str) -> Result:
    from fundmgr.broker import importer
    if item.source != "broker":
        raise Refused(GONE)
    store = view.books[0].store
    importer.skip(store, item.data["proposal"])
    t.save_state(store, item.id, {"state": "skipped", "reason": reason, **_snapshot(item)}, view.now)
    return Result(f"{item.title}: skipped", undo=True)


def fill(view: t.Today, item: t.Item, reason: str) -> Result:
    """'It filled, record it': look at Montrose now instead of at the next sync."""
    if item.source == "account" and item.data["linked"]:
        from fundmgr import accounts
        accounts.sync_account(item.book.slug, notify=False)
        if t.build(view.now).find(item.id) is None:
            return Result(f"{item.title}: the fill is in the account")
        return Result("Montrose shows no fill yet. It stays in Today.")
    if item.source not in ("review", "plan"):
        raise Refused(GONE)
    match = next((p for p in _fresh_proposals(*t.deps())
                  if p.kind == "fill" and p.bookable and p.ticker == item.ticker
                  and p.side == item.data["side"]), None)
    if match is None:
        return Result("Montrose shows no fill yet. Nothing was booked.")
    return _book(view, f"broker-{match.broker_id}", match, _snapshot(item))


# ── Undo ──────────────────────────────────────────────────────────────────────

def undo(view: t.Today, item_id: str) -> Result:
    store = view.books[0].store
    state = t.load_states(store).get(item_id)
    title = (state or {}).get("title") or next(
        (c.title for c in view.earlier if c.id == item_id), "It")
    kind = (state or {}).get("state")
    if kind == "booked":
        _undo_booking(store, item_id, state)
        return Result(f"{title}: booking undone. The next sync books it again unless you skip it.")
    if kind == "skipped" or kind is None and item_id.startswith("broker-"):
        if not store.unskip_broker_row(int(item_id.removeprefix("broker-"))):
            raise Refused(GONE)
    elif kind == "declined" and state.get("review_ids"):
        if not any([store.reopen_review(r) for r in state["review_ids"]]):
            raise Refused(GONE)
    elif kind == "declined" and state.get("trade"):
        _undo_trade(state)
    elif kind is None and item_id.startswith("rev-"):
        if not store.reopen_review(item_id.removeprefix("rev-")):
            raise Refused(GONE)
    elif kind is None and item_id.startswith("acct-"):
        from fundmgr.engine import account_tickets
        account_tickets.restore(item_id.removeprefix("acct-"))
    elif kind is None:
        raise Refused(GONE)
    t.clear_state(store, item_id)
    if kind == "declined" and state.get("was_placed"):
        _set_placed(store, item_id, state, state["was_placed"])
    return Result(f"{title}: back in Today")


def _undo_trade(state: dict) -> None:
    """Put the suggestion back as it was, ticket included; `restore` alone would
    send it to wait for a second ticket on the same order."""
    from fundmgr import paper
    from fundmgr.engine import account_tickets
    _meta, account = paper.open_portfolio(state["account"])
    if not account_tickets._save(account, state["ticker"], state["trade"]["id"], state["trade"]):
        raise Refused("A newer plan or a trade has replaced it. Nothing was changed.")


def _undo_booking(store: Any, item_id: str, state: dict) -> None:
    from fundmgr import cli
    latest = store.get_transactions(limit=1)
    if not latest or state.get("txn_id") is None or latest[0].id != state["txn_id"]:
        raise Refused("Something was booked after it, so I can’t undo this one here.")
    store.undo_last_fill()
    for review_id in state.get("review_ids") or []:
        store.reopen_review(review_id)
    t.clear_state(store, item_id)
    cfg, _store = t.deps()
    cli._mark_after_ledger_change(cfg, store, latest[0].timestamp.strftime("%Y-%m-%d"))


# ── Entry ─────────────────────────────────────────────────────────────────────

ACTIONS: dict[str, Callable[[t.Today, t.Item, str], Result]] = {
    "placed": placed, "unplaced": unplaced, "decline": decline, "seen": seen, "ticket": ticket,
    "book": book, "skip": skip, "fill": fill,
}


def act(item_id: str, action: str, reason: str = "", now: datetime | None = None) -> Result:
    """Run one action and say what happened. A refusal is an answer, not an error page."""
    import click

    from fundmgr.broker import montrose
    view = t.build(now)
    try:
        if action == "undo":
            return undo(view, item_id)
        item = view.find(item_id)
        if item is None:
            return Result(GONE)
        return ACTIONS[action](view, item, " ".join(reason.split())[:200])
    except Refused as exc:
        return Result(str(exc))
    except montrose.LoginRequired:
        return Result(LOGIN)
    except click.ClickException as exc:
        return Result(LOGIN if isinstance(exc.__cause__, montrose.LoginRequired) else exc.message)
    except (ValueError, LookupError, RuntimeError, montrose.httpx.HTTPError) as exc:
        return Result(f"{exc}" or "It did not work. Nothing was changed.")
