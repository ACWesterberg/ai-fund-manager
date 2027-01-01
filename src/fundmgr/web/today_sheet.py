"""The item sheet: why one thing on Today is there, and what can be done about it.

Built only for the item that is open. Like the page it reads what is on disk and
calls nothing; the buttons it offers are carried out in `web/today_actions.py`.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

from fundmgr.web import today as t
from fundmgr.web import ui_charts

PRICE_DAYS = 95

_CLOSED_WORDS = {"Done": "Already closed", "Booked": "Already in the ledger"}


def _action(action: str, label: str, variant: str = "soft", reason: bool = False) -> dict:
    """`reason` opens a line to say why, before the action is sent."""
    return {"action": action, "label": label, "variant": variant, "reason": reason}


def holding_url(book_key: str, ticker: str, tail: str = "") -> str:
    return f"/ui/holding/{quote(book_key, safe='')}/{quote(ticker, safe='')}{tail}"


def _price_chart(book: t.Book, ticker: str, name: str,
                 lines: list[tuple[str, float | None]]) -> dict | None:
    since = (date.fromisoformat(_last_price_day(book, ticker) or date.today().isoformat())
             - timedelta(days=PRICE_DAYS)).isoformat()
    rows = [(r["date"][:10], float(r["close"])) for r in book.store.get_prices(ticker, since)
            if r.get("close")]
    return ui_charts.line_chart(
        rows, t.price_text, label=f"{name}, closing price in {book.currency(ticker)}",
        value_label="Close", lines=[(n, v) for n, v in lines if v])


def _last_price_day(book: t.Book, ticker: str) -> str | None:
    rows = book.store.get_prices(ticker)
    return rows[-1]["date"][:10] if rows else None


def _price_line(book: t.Book, ticker: str) -> str | None:
    price, day = book.prices.get(ticker), _last_price_day(book, ticker)
    if not price or not day:
        return None
    when = ui_charts.day_label(date.fromisoformat(day))
    return f"Last close {t.price_text(price)} {book.currency(ticker)}, {when}"


def _why(book: t.Book, ticker: str, name: str, *, right: str, figure: str, line: str,
         lines: list[tuple[str, float | None]], notes: list[str | None] | None = None) -> dict:
    chart = _price_chart(book, ticker, name, lines)
    facts = [_price_line(book, ticker), *(notes or [])]
    if chart and chart["off_chart"]:
        facts.append("Too far away to draw: " + ", ".join(chart["off_chart"]))
    return {"right": right, "figure": figure, "line": line, "chart": chart,
            "notes": [f for f in facts if f]}


def _order_text(item: t.Item) -> str:
    """The order in words, to type in by hand when there is no ticket."""
    side, shares = item.data["side"], item.data.get("shares")
    if not shares:
        return f"{side.capitalize()} {item.name}. The review gave no size."
    about = f", about {item.sek:,.0f} SEK" if item.sek else ""
    return f"{side.capitalize()} {t.number(shares)} {item.name} ({item.ticker}){about}"


def _order_common(item: t.Item, view: t.Today, *, can_make: bool, can_check: bool) -> dict:
    """The part every owed order shares: placed or not, ticket or text, buttons."""
    if item.placed_at is not None:
        when = t.when_text(item.placed_at, view.now)
        rest = ("When the sync sees the fill this closes itself; until then it stays in Today."
                if can_check else "This account is not linked to Montrose, so it closes when you "
                                  "sync its holdings.")
        buttons = [_action("fill", "It filled, record it")] if can_check else []
        return {"sub": f"placed {when}, waiting for the fill",
                "waiting": {"title": "Waiting for the fill", "text": f"You placed it {when}. {rest}"},
                "buttons": buttons + [_action("unplaced", "I didn’t place it")]}
    url = t._safe_ticket(item.data.get("ticket_url"))
    out: dict[str, Any] = {"buttons": [_action("placed", "I placed it"),
                                       _action("decline", "Not doing it", reason=True)]}
    if url:
        side, shares = item.data["side"], item.data.get("shares")
        out["ticket"] = {
            "url": url, "small": f"≈ {item.sek:,.0f} SEK" if item.sek else f"Owed · {item.age}",
            "order": f"{side.capitalize()} {t.number(shares)}" if shares else side.capitalize()}
    else:
        problem = item.data.get("ticket_problem")
        out["order_text"] = _order_text(item)
        out["order_note"] = f"No ticket: {problem}" if problem else None
        if can_make and item.data.get("shares"):
            out["primary"] = _action("ticket", "Make the ticket in Montrose", "primary")
    return out


def _agreement(agreed: int, total: int, confidence: float | None) -> str:
    words = f"{agreed} of {total} runs agree"
    return words + (f" · confidence {confidence * 100:.0f} %" if confidence else "")


def _review_sheet(item: t.Item, view: t.Today) -> dict:
    book, r = item.book, item.data["review"]
    levels = t._fund_levels(book, item.ticker, book.store.get_effective_stops())
    weight, after = book.weight(item.ticker), item.data.get("after")
    line = f"{t._why_short(r['source']).capitalize()}."
    if after is not None:
        left = book.weight(item.ticker, after)
        line += " Nothing left after this." if after <= 0 else (
            f" {t.pct(left)} after this." if left is not None else "")
    votes, n = r.get("votes") or {}, r.get("n_samples") or 0
    agreed = votes.get(r["verdict"], 0)
    return {
        **_order_common(item, view, can_make=item.data["side"] == "sell", can_check=True),
        "why": _why(book, item.ticker, item.name, right="share of the fund",
                    figure=t.pct(weight) if weight is not None else "–", line=line,
                    lines=[("Stop", levels.get("stop")), ("Target", levels.get("target"))],
                    notes=[r.get("what_changed")]),
        "run": {"title": "The review", "when": t.when_text(t.as_utc(r["created_at"]), view.now),
                "agreed": agreed, "total": n,
                "line": _agreement(agreed, n, r.get("confidence")) if n else "",
                "quote": r.get("rationale") or ""},
    }


def _plan_sheet(item: t.Item, view: t.Today) -> dict:
    book, side = item.book, item.data["side"]
    levels = t._fund_levels(book, item.ticker, book.store.get_effective_stops())
    now, after = book.weight(item.ticker) or 0.0, book.weight(item.ticker, item.data["after"])
    out = {
        **_order_common(item, view, can_make=True, can_check=True),
        "why": _why(book, item.ticker, item.name, right="share of the fund", figure=t.pct(now),
                    line=f"The weekly run asked for this. {t.pct(after)} after it."
                    if after is not None else "The weekly run asked for this.",
                    lines=[("Stop", levels.get("stop")), ("Target", levels.get("target"))]),
    }
    log = book.store.get_last_recommendation()
    if log is None or log.run_id != item.data["run_id"]:
        return out
    actions = json.loads(log.actions_json or "[]")
    mine = next((a for a in actions if a["ticker"] == item.ticker), None)
    samples = (json.loads(log.sampling_log or "{}") or {}).get("samples") or []
    agreed = sum(any(a["ticker"] == item.ticker and a["side"] == side for a in s.get("actions") or [])
                 for s in samples)
    if mine:
        out["run"] = {
            "title": "The weekly run", "when": t.when_text(t.as_utc(log.timestamp), view.now),
            "agreed": agreed, "total": len(samples),
            "line": _agreement(agreed, len(samples), mine.get("confidence")) if samples else "",
            "quote": mine.get("thesis") or ""}
    return out


def _plan_words(note: dict, view: t.Today) -> dict | None:
    quote = note.get("stance_reason") or note.get("thesis")
    if not quote:
        return None
    when = t.as_utc(note.get("stance_at"))
    return {"title": "The plan’s words", "when": t.when_text(when, view.now) if when else "",
            "agreed": 0, "total": 0, "line": "One call, not a vote", "quote": quote}


def _plan_levels(book: t.Book, ticker: str) -> list[tuple[str, float | None]]:
    from fundmgr import watchplan
    row = next((r for r in watchplan.evaluate_kill_rules(book.store, cached_only=True)
                if r["ticker"] == ticker), None)
    if row is None:
        return []
    return [("Target", row["rules"].get("price_above")), ("Max drop", t._drop_level(row)),
            ("Floor", row["rules"].get("price_below"))]


def _account_sheet(item: t.Item, view: t.Today) -> dict:
    book, trade, linked = item.book, item.data["trade"], item.data["linked"]
    to, aim = trade.get("to_weight_pct"), trade.get("target_weight_pct")
    line = "Nothing left after this." if not to else f"{t.pct(to)} after this."
    if to and aim is not None and abs(aim - to) >= 0.1:
        line = f"{t.pct(to)} after this; the plan aims for {t.pct(aim)}."
    share = trade.get("from_weight_pct")
    if share is None:
        share = book.weight(item.ticker)
    out = {
        **_order_common(item, view, can_make=linked, can_check=linked),
        "why": _why(book, item.ticker, item.name, right=f"share of {book.label}",
                    figure=t.pct(share) if share is not None else "–", line=line,
                    lines=_plan_levels(book, item.ticker)),
        "run": _plan_words(item.data["note"], view),
    }
    if item.placed_at is None and trade.get("status") == "held":
        out["warn"] = {"first": "Ticket held back.", "rest": trade.get("check") or ""}
        out["headlines"] = [h if isinstance(h, str) else (h.get("title") or "")
                            for h in trade.get("headlines") or []]
        if out.get("primary"):
            out["primary"]["label"] = "Make the ticket anyway"
    elif item.placed_at is None and trade.get("status") == "waiting":
        out["order_note"] = ("Its ticket is made after the market opens, once the price and "
                             "the news have been checked.")
        if out.get("primary"):
            out["primary"].update(label="Make the ticket now", variant="quiet")
    return out


def _crossed(row: dict) -> str:
    """Which of the plan's lines the price is past, as the editor names them."""
    price, rules = row.get("price_native"), row["rules"]
    if price and rules.get("price_above") and price >= rules["price_above"]:
        return "target"
    return "drop" if row.get("drawdown_hit") else "floor"


def _line_sheet(item: t.Item, view: t.Today) -> dict:
    book, row, rules = item.book, item.data["row"], item.data["row"]["rules"]
    is_target = item.group == "target"
    if is_target:
        figure, right = t.price_text(row["price_native"]), f"last close, {row['currency']}"
        line = f"The plan’s target is {t.price_text(rules['price_above'])}."
    elif row.get("drawdown_pct") is not None:
        figure = t.pct(row["drawdown_pct"]).replace("-", "−")
        right = {"review": "since the plan was written", "cost": "against what you paid"}.get(
            row.get("drawdown_basis") or "", "from its reference price")
        line = (f"The plan allows a drop of {t.pct(abs(rules['max_drawdown_pct']), 0)}."
                if row["drawdown_hit"] else "A line in the plan was crossed.")
    else:
        figure, right, line = "–", "", "A line in the plan was crossed."
    weight = book.weight(item.ticker)
    reasons = [] if is_target or row["drawdown_hit"] and len(row["reasons"]) == 1 else row["reasons"]
    return {
        "why": _why(book, item.ticker, item.name, right=right, figure=figure, line=line,
                    lines=_plan_levels(book, item.ticker),
                    notes=[f"{t.pct(weight)} of {book.label}" if weight is not None else None,
                           *reasons]),
        "run": _plan_words(item.data["note"], view),
        # Holding on past a line means moving the line, so this opens it for editing;
        # the item goes by itself once the line no longer is crossed.
        "buttons": [{"label": "Still holds", "variant": "soft",
                     "href": holding_url(book.key, item.ticker, f"/plan?level={_crossed(row)}")},
                    _action("decline", "Set aside", reason=True)],
        "link": {"label": "Open the holding", "href": holding_url(book.key, item.ticker)},
    }


def _broker_sheet(item: t.Item, view: t.Today) -> dict:
    p = item.data["proposal"]
    facts = [("Amount", f"{p.amount_sek:+,.2f} SEK"), ("Traded", p.trade_date)]
    if p.kind == "fill":
        facts = [("Order", f"{p.side} {t.number(p.shares or 0)}"),
                 ("Price", f"{p.price_sek:,.2f} SEK" if p.price_sek else "–"),
                 ("Fee", f"{p.fee_sek:,.2f} SEK" + (" (estimated)" if p.fee_estimated else "")),
                 *facts]
    out: dict[str, Any] = {"facts": facts, "buttons": [_action("skip", "Skip it")]}
    if p.bookable:
        out["primary"] = _action("book", "Book it", "primary")
        out["text"] = "I read Montrose again before booking, so nothing is booked twice."
    else:
        out["warn"] = {"first": "I can’t book this one.",
                       "rest": p.problem or f"{p.category} is booked by hand."}
    return out


def _failure_sheet(item: t.Item, view: t.Today) -> dict:
    link = {"link": {"label": "What happens now", "href": "/ui/run/missing"}} if item.id == "fail-run" else {}
    return {**link, "text": "This can’t be dismissed. It goes away by itself on the first run that works.",
            "facts": [("Last good Montrose read", t.when_text(view.last_sync, view.now))]
            if view.last_sync else []}


def _horizon_sheet(item: t.Item, view: t.Today) -> dict:
    book, row = item.book, item.data["row"]
    weight = book.weight(item.ticker)
    return {
        "why": _why(book, item.ticker, item.name, right=f"share of {book.label}",
                    figure=t.pct(weight) if weight is not None else "–",
                    line=row.get("note") or "The plan asked to look at this one again now.",
                    lines=_plan_levels(book, item.ticker)),
        "run": _plan_words(item.data["note"], view),
        "buttons": [_action("seen", "Looked at it")],
        "link": {"label": "Open the holding", "href": holding_url(book.key, item.ticker)},
    }


def _plans_sheet(item: t.Item, view: t.Today) -> dict:
    return {"text": "No target, no max drop and no kill criteria: " + ", ".join(item.data["names"]),
            "link": {"label": "Write their plans", "href": f"/ui/holdings?book={quote(item.book.key)}&show=noplan"}}


def _report_sheet(item: t.Item, view: t.Today) -> dict:
    book, weight = item.book, item.book.weight(item.ticker)
    out = {"why": _why(book, item.ticker, item.name, right=f"share of {book.label}",
                       figure=t.pct(weight) if weight is not None else "–",
                       line=f"Reports {t.day_text(item.data['day'], view.now.astimezone(t.LOCAL).date())}"
                            f" ({ui_charts.day_label(item.data['day'])}).",
                       lines=[] if book.key == t.FUND else _plan_levels(book, item.ticker))}
    if item.action == "Seen":
        out["buttons"] = [_action("seen", "Seen")]
    return out


def _lab_sheet(item: t.Item, view: t.Today) -> dict:
    return {"text": item.data["line"], "icon": "flask", "buttons": [_action("seen", "Seen")],
            "link": {"label": item.data["label"], "href": item.data["url"]}}


_BUILDERS = {"review": _review_sheet, "plan": _plan_sheet, "account": _account_sheet,
             "line": _line_sheet, "broker": _broker_sheet, "failure": _failure_sheet,
             "horizon": _horizon_sheet, "plans": _plans_sheet, "report": _report_sheet, "lab": _lab_sheet}


def sheet_for(view: t.Today, item_id: str) -> dict:
    """What the sheet for `item_id` says. Always something, whatever happened to it."""
    item = view.find(item_id)
    if item is None:
        closed = next((c for c in view.earlier if c.id == item_id), None)
        if closed is None:
            return {"id": item_id, "title": "No longer waiting", "sub": "", "ticker": "", "name": "",
                    "text": "It was closed, or a newer plan or a trade replaced it."}
        first = _CLOSED_WORDS.get(closed.sub.split(",")[0], "Already closed")
        return {"id": item_id, "title": closed.title, "sub": closed.sub, "ticker": closed.ticker,
                "name": closed.name, "text": f"{first} {t.when_text(closed.at, view.now)}.",
                "buttons": [_action("undo", "Undo")] if closed.can_undo else []}
    out = {"id": item.id, "title": item.title, "ticker": item.ticker, "name": item.name,
           "sub": f"{item.sub}{' · owed ' + item.age if item.is_order and item.age else ''}",
           "failure": item.group == "failure"}
    try:
        out.update(_BUILDERS[item.source](item, view))
    except Exception as exc:
        # The order still has to be readable when a chart or a rate behind it is not.
        out["warn"] = {"first": "I can’t show the background.", "rest": str(exc)[:200]}
    return out
