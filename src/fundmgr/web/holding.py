"""One holding: the position, its chart, what is owed on it, its plan and history.

Reads what is on disk. The fund's own levels are shown but not offered for editing:
they are set by the weekly run and its reviews, and a hand edit would be
overwritten by the next one without a word.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fundmgr import plan_source
from fundmgr.web import portfolio, today_sheet, ui_charts
from fundmgr.web import today as t

SINCE: dict[str, tuple[int | None, str]] = {
    "All": (None, "Since you bought"), "1M": (30, "1 month"),
    "3M": (91, "3 months"), "1Y": (365, "1 year")}
TIMELINE = 12


def find(view: t.Today, key: str, ticker: str) -> tuple[t.Book, str] | None:
    """The book and its ticker when the name is held there."""
    ticker = ticker.strip().upper()
    for book in view.books:
        if book.key == key and book.shares.get(ticker):
            return book, ticker
    return None


def levels(book: t.Book, ticker: str) -> list[tuple[str, str, float]]:
    """(field, name, price) for each line that can be drawn, in the quote's currency."""
    if book.key == t.FUND:
        own = t._fund_levels(book, ticker, book.store.get_effective_stops())
        found = [("target", "target", own.get("target")), ("stop", "stop", own.get("stop"))]
    else:
        fields = {"Target": "target", "Max drop": "drop", "Floor": "floor"}
        found = [(fields[name], name.lower(), value)
                 for name, value in today_sheet._plan_levels(book, ticker)]
    return [(f, name, float(value)) for f, name, value in found if value]


def reached(name: str, level: float, price: float | None) -> bool:
    return bool(price) and (price >= level if name == "target" else price <= level)


def bought_on(book: t.Book, ticker: str) -> date | None:
    """The first buy of the position held now: after the last time it was sold out."""
    mine = sorted((x for x in book.store.get_transactions(100_000) if x.ticker == ticker),
                  key=lambda x: x.timestamp)
    held, start = 0.0, None
    for txn in mine:
        if held <= 1e-6 and txn.side == "buy":
            start = txn.timestamp.date()
        held += txn.shares if txn.side == "buy" else -txn.shares
        if held <= 1e-6:
            held, start = 0.0, None
    return start


def chart(h: portfolio.Holding, since: str) -> dict | None:
    rows = [(r["date"][:10], float(r["close"])) for r in h.book.store.get_prices(h.ticker)
            if r.get("close")]
    if not rows:
        return None
    days = SINCE[since][0]
    start = (bought_on(h.book, h.ticker) if days is None
             else date.fromisoformat(rows[-1][0]) - timedelta(days=days))
    shown = [r for r in rows if start is None or r[0] >= start.isoformat()]
    if len(shown) < 2:             # bought today or yesterday: the days before give it context
        shown = rows[-22:]
    lines = levels(h.book, h.ticker)
    drawn = ui_charts.line_chart(
        shown, t.price_text, label=f"{h.name}, closing price in {h.currency}",
        value_label="Close", lines=[(name, value) for _f, name, value in lines])
    if drawn:
        for line in drawn["lines"]:
            if reached(line["name"], line["level"], h.price):
                line["label"] += " · reached"
    return drawn


def _at(value: str | None) -> str:
    moment = t.as_utc(value)
    if moment is None:
        return ""
    day = moment.astimezone(t.LOCAL).date()
    return "today" if day == datetime.now(t.LOCAL).date() else ui_charts.day_label(day)


def written_by(book: t.Book, ticker: str) -> dict:
    """{short, long}: who wrote the plan. Unknown is said, never guessed."""
    if book.key == t.FUND:
        return {"short": "set by the weekly run",
                "long": "Set by the weekly run and its reviews. It can’t be edited by hand"}
    parts = {f: v for f, v in plan_source.get(book.store, ticker).items()
             if plan_source.snapshot(book.store, ticker).get(f)}
    ai = [v["at"] for v in parts.values() if v["by"] == plan_source.AI]
    mine = [(f, v["at"]) for f, v in parts.items() if v["by"] == plan_source.YOU]
    names = ", ".join(plan_source.FIELDS[f] for f, _ in mine)
    if ai and mine:
        return {"short": "AI, edited by you",
                "long": f"Written by the AI {_at(max(ai))} · {names} edited by you "
                        f"{_at(max(at for _, at in mine))}"}
    if ai:
        return {"short": "written by the AI",
                "long": f"Written by the AI {_at(max(ai))} · not edited"}
    if mine:
        return {"short": "edited by you",
                "long": f"{names.capitalize()} written by you {_at(max(at for _, at in mine))}. "
                        "Who wrote the rest was not recorded"}
    return {"short": "writer not recorded",
            "long": "Written before the app kept track of who wrote what"}


def _distance(level: float, price: float | None) -> str:
    if not price:
        return ""
    away = 100 * (level / price - 1)
    return f"{'+' if away > 0 else '−'}{abs(away):.1f} %"


def plan(h: portfolio.Holding, said: set[str] | None = None) -> dict:
    """The plan as rows and texts. `said` is what the open item already quotes: the
    same paragraph twice on one page reads as two opinions."""
    book, ticker = h.book, h.ticker
    names = {"target": "Target", "stop": "Stop", "floor": "Floor", "drop": "Max drop"}
    rows = [{"name": names[f], "value": f"{t.price_text(level)}",
             "note": "reached" if reached(name, level, h.price) else _distance(level, h.price)}
            for f, name, level in levels(book, ticker)]
    texts: list[dict[str, Any]] = []
    advice = None
    if book.key == t.FUND:
        for action, found in book.store.get_position_theses(ticker).items():
            texts.append({"title": "Why it was bought" if action == "buy" else "Why it is still held",
                          "text": found["thesis"], "by": f"Written by the model {_at(found['date'])}"})
    else:
        parts = plan_source.snapshot(book.store, ticker)
        source = plan_source.get(book.store, ticker)
        if parts["drop"]:
            for row in rows:
                if row["name"] == "Max drop":
                    row["name"] = f"Max drop {parts['drop']:g} %"
            if not any(r["name"].startswith("Max drop") for r in rows):
                rows.append({"name": "Max drop", "value": f"{parts['drop']:g} %", "note": ""})
        if parts["horizon"]:
            day = date.fromisoformat(parts["horizon"][:10])
            rows.append({"name": "Look again", "value": f"{ui_charts.day_label(day)} {day.year}", "note": ""})
        if parts["max_weight"]:
            rows.append({"name": "Never above", "value": f"{parts['max_weight']:g} %",
                         "note": f"now {t.pct(h.weight)}" if h.weight is not None else ""})
        if parts["tranche"]:
            rows.append({"name": "Added in steps of", "value": f"{parts['tranche']:g} %", "note": ""})
        for part, title in (("thesis", "Why you own it"), ("kill", "Sell if"), ("add", "Buy more if")):
            if parts[part]:
                who = source.get(part)
                by = ("" if not who else
                      f"{'Written by the AI' if who['by'] == plan_source.AI else 'Written by you'} "
                      f"{_at(who['at'])}")
                texts.append({"title": title, "text": parts[part], "by": by})
        note = t._notes(book).get(ticker) or {}
        if note.get("stance") and note.get("stance_reason") not in (said or set()):
            advice = {"title": f"The AI’s view · {note['stance']}",
                      "text": note.get("stance_reason") or "",
                      "by": f"Written {_at(note.get('stance_at'))}. One call, not a vote"}
    return {"rows": rows, "texts": texts, "advice": advice, **written_by(book, ticker)}


def timeline(h: portfolio.Holding) -> list[dict]:
    events: list[tuple[str, str, str]] = []
    for txn in h.book.store.get_transactions(100_000):
        if txn.ticker == h.ticker:
            word = "Bought" if txn.side == "buy" else "Sold"
            events.append((txn.timestamp.isoformat(), f"{word} {t.number(txn.shares)}",
                           f"at {t.price_text(txn.price_sek)} SEK"))  # settled in SEK, whatever it is quoted in
    if h.book.key == t.FUND:
        for row in h.book.store.get_decisions_for_ticker(h.ticker, 40):
            events.append((str(row["timestamp"]), f"Decision: {row['action']}",
                           "by a run" if row["source"] != "review" else "by a review"))
    else:
        for part, entry in plan_source.get(h.book.store, h.ticker).items():
            who = "the AI" if entry["by"] == plan_source.AI else "you"
            events.append((entry["at"], f"{plan_source.FIELDS[part].capitalize()} "
                           f"{'changed' if entry.get('was') else 'written'}", f"by {who}"))
    events.sort(key=lambda e: e[0], reverse=True)
    grouped: list[dict] = []
    for at, title, sub in events:
        day = _at(at)
        last = grouped[-1] if grouped else None
        # One save touches several parts of a plan: a line each would bury the trades.
        if last and last["day"] == day and last["sub"] == sub and sub.startswith("by ") \
                and not title.startswith("Decision"):
            last["title"] += f", {title[0].lower()}{title[1:]}"
        # The same answer run after run is one line with the day it began.
        elif last and title.startswith("Decision") and (last["title"], last["by"]) == (title, sub):
            last["times"] += 1
            last["sub"] = f"{last['times']} times since {day}, {sub}"
        else:
            grouped.append({"day": day, "title": title, "sub": sub, "by": sub, "times": 1})
    return grouped[:TIMELINE]


def open_items(view: t.Today, h: portfolio.Holding) -> list[dict]:
    """What Today has on this name, with the same buttons. Only the first keeps its
    ticket bar: one per screen, and the rest are a tap away in Today."""
    out = []
    for item in sorted(h.items, key=lambda i: not i.waiting):
        sheet = today_sheet.sheet_for(view, item.id)
        if sheet:
            why = sheet.get("why") or {}
            out.append({"item": item, "sheet": sheet, "line": why.get("line") or sheet.get("text") or ""})
    return out


def elsewhere(view: t.Today, book: t.Book, ticker: str) -> list[t.Book]:
    """Every book that holds the name, this one included; empty when only this one does."""
    held = [b for b in view.books if b.shares.get(ticker)]
    return held if len(held) > 1 else []


def plan_running(book: t.Book) -> bool:
    from fundmgr.web import paper as paper_web
    with paper_web._plan_lock:
        return book.slug in paper_web._plan_jobs

