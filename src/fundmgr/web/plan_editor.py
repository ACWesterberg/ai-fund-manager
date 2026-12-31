"""Editing a holding's plan by hand: reading the form, checking it, saving it.

Accounts only. The fund's levels are set by its runs and reviews, which would
overwrite a hand edit without a word.

Each field travels with the text it was filled with (`was_<field>`). What the owner
touched is then a comparison and not a guess, a value they left alone is never
rounded by a trip through the form, and a plan rewritten meanwhile (the weekly plan,
a second tab) is noticed instead of silently put back.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from fundmgr import plan_source
from fundmgr.web import holding as holding_view
from fundmgr.web import portfolio, today_sheet, ui_charts
from fundmgr.web import today as t

PARTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "levels": ("Levels", ("target", "floor", "drop", "horizon")),
    "reasons": ("Reasons", ("thesis", "kill")),
    "adding": ("Adding", ("add", "max_weight", "tranche", "gate")),
}
PRICES = ("target", "floor")
PERCENTS = ("drop", "max_weight", "tranche")
TEXTS = ("thesis", "kill", "add")
TEXT_MAX = 2000
CHART_DAYS = 185

LABELS = {"target": "Target", "floor": "Floor", "drop": "Max drop", "horizon": "Look again",
          "thesis": "Why you own it", "kill": "Sell if", "add": "Buy more if",
          "max_weight": "Never above", "tranche": "Added in steps of", "gate": "How sure you are"}
GATES = {"A": "A · a core holding", "A/B": "A/B · in between", "B": "B · less certain, asks for a bigger drop"}


class SaveFailed(Exception):
    """Nothing, or not everything, was stored."""


def parse_number(text: str) -> float | None:
    """'1 234,50', '1,234.50' and '1234.5' are the same number. None when empty.

    '1,234' could be a thousand or one and a bit, and the two are a factor of a
    thousand apart on a sell line, so it is asked about rather than read either way."""
    cleaned = re.sub(r"[\s  ]", "", text)
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(",", "")
    elif re.fullmatch(r"\d+,\d{3}", cleaned):
        whole, rest = cleaned.split(",")
        raise ValueError(f"Write {whole}{rest} or {whole}.{rest}")
    else:
        cleaned = cleaned.replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", cleaned):
        raise ValueError("Write a number, like 330 or 330.50")
    return float(cleaned)


def _plain(value: Any, name: str) -> str:
    """A stored value as the text a field starts with. No thousands separators."""
    if value is None:
        return ""
    if name in PRICES:
        return f"{value:.2f}" if value >= 1 else f"{value:.6f}".rstrip("0")
    if name in PERCENTS:
        return f"{value:g}"
    return _tidy(str(value))


def _tidy(text: str) -> str:
    """Browsers send line breaks as CRLF whatever the page held."""
    return text.replace("\r\n", "\n").strip()


def current_texts(h: portfolio.Holding) -> dict[str, str]:
    return {f: _plain(v, f) for f, v in plan_source.snapshot(h.book.store, h.ticker).items()}


@dataclass
class Edit:
    part: str
    values: dict[str, str]                                # what each field shows
    was: dict[str, str]                                   # the stored plan, as text
    changes: dict[str, Any] = field(default_factory=dict)  # field → parsed value, None clears
    errors: dict[str, str] = field(default_factory=dict)
    conflict: list[str] = field(default_factory=list)
    problem: str = ""

    @property
    def summary(self) -> list[str]:
        """'Floor 330.00 → 360.00', 'Thesis rewritten'."""
        out = []
        for name in self.changes:
            label, was, now = plan_source.FIELDS[name].capitalize(), self.was[name], self.values[name]
            if name in TEXTS:
                out.append(f"{label} {'removed' if not now else 'rewritten' if was else 'written'}")
            else:
                unit = " %" if name in PERCENTS else ""
                out.append(f"{label} {was + unit if was else 'none'} → {now + unit if now else 'none'}")
        return out


def drop_base(h: portfolio.Holding) -> float | None:
    """The price the max drop is counted from. A new line counts from today's price."""
    drop = plan_source.snapshot(h.book.store, h.ticker)["drop"]
    level = dict(today_sheet._plan_levels(h.book, h.ticker)).get("Max drop")
    return level / (1 - drop / 100) if level and drop and drop < 100 else h.price


def read(h: portfolio.Holding, part: str, form: dict[str, str] | None = None) -> Edit:
    """The editor's state: the stored plan, with what was typed laid over it."""
    was = current_texts(h)
    edit = Edit(part=part, values=dict(was), was=was)
    if form is None:
        return edit
    for name in PARTS[part][1]:
        given = _tidy(form.get(f"was_{name}", was[name]))
        typed = _tidy(form.get(name, given))
        if typed == given or typed == was[name]:
            continue
        edit.values[name] = typed
        if given != was[name]:
            edit.conflict.append(name)
        try:
            edit.changes[name] = _parse(name, typed)
        except ValueError as exc:
            edit.errors[name] = str(exc)
    _check(h, edit)
    return edit


def _parse(name: str, typed: str) -> Any:
    if name in PRICES or name in PERCENTS:
        value = parse_number(typed)
        if value is None:
            return None
        if value <= 0:
            raise ValueError("Write a number above 0, or leave it empty")
        if name in PERCENTS and value > 100 or name == "drop" and value >= 100:
            raise ValueError("Write a percentage below 100")
        return value
    if name == "horizon":
        if not typed:
            return None
        try:
            day = date.fromisoformat(typed)
        except ValueError:
            raise ValueError("Write the date as 2027-06-30") from None
        today = date.today()
        if day <= today:
            raise ValueError("Pick a day after today")
        if day > today + timedelta(days=3653):
            raise ValueError("Pick a day within ten years")
        return day.isoformat()
    if name == "gate":
        if typed not in GATES:
            raise ValueError("Pick one of the three")
        return typed
    if len(typed) > TEXT_MAX:
        raise ValueError(f"Keep it under {TEXT_MAX:,} characters. This is {len(typed):,}")
    return typed or None


def _check(h: portfolio.Holding, edit: Edit) -> None:
    """Rules between fields. Only what was changed is held to them: a line the price
    passed last week is not this edit's mistake."""
    stored = plan_source.snapshot(h.book.store, h.ticker)

    def value(name: str) -> Any:
        return edit.changes[name] if name in edit.changes else stored[name]

    def fail(name: str, message: str) -> None:
        if name in edit.changes:
            edit.errors.setdefault(name, message)

    target, floor, price = value("target"), value("floor"), h.price
    if target and floor and floor >= target:
        fail("floor" if "floor" in edit.changes else "target", "The floor has to be below the target")
    if price:
        now = f"{t.price_text(price)} {h.currency}"
        if floor and floor >= price:
            fail("floor", f"Already passed: it closed at {now}. Set it below that")
        if target and target <= price:
            fail("target", f"Already reached: it closed at {now}. Set it above that")
        base = drop_base(h)
        if edit.changes.get("drop") and base and base * (1 - edit.changes["drop"] / 100) >= price:
            fail("drop", f"Already passed: it closed at {now}. Allow a bigger drop")
    weight, tranche = value("max_weight"), value("tranche")
    if weight and tranche and tranche > weight:
        fail("tranche" if "tranche" in edit.changes else "max_weight",
             "One step can’t be larger than the most you would own")


def _analyse(store: Any, ticker: str, text: str | None, kind: str) -> None:
    """How the nightly check will read a criterion. The old reading goes first: if the
    model can't be reached, none is better than one of a text that is gone."""
    from fundmgr import watchplan
    keep = watchplan.save_add_analysis if kind == "add" else watchplan.save_analysis
    keep(store, ticker, None)
    if text:
        try:
            keep(store, ticker, watchplan.analyse_criterion(text, kind=kind, store=store))
        except Exception:
            pass


def save(h: portfolio.Holding, edit: Edit) -> None:
    """Store the changed fields only, through the same writers every other route uses."""
    from fundmgr import addsignal, watchplan
    store, ticker, new = h.book.store, h.ticker, edit.changes
    before = plan_source.snapshot(store, ticker)

    def raw(name: str) -> Any:  # None leaves a part alone, "" clears it
        return None if name not in new else ("" if new[name] is None else new[name])

    try:
        if {"kill", "drop", "floor", "target", "horizon"} & new.keys():
            watchplan.set_position_plan(
                store, ticker, kill_criterion=raw("kill"), max_drawdown_pct=raw("drop"),
                price_below=raw("floor"), price_above=raw("target"), review_date=raw("horizon"),
                currency=h.book.currencies.get(ticker))
        # The target lives twice, as the take-profit line and in the add plan.
        if {"target", "gate", "max_weight", "tranche"} & new.keys():
            addsignal.set_plan(store, ticker, book=raw("gate"), max_weight_pct=raw("max_weight"),
                               tranche_pct=raw("tranche"), target_price=raw("target"))
        if "thesis" in new:
            notes = json.loads(store.get_meta("paper_position_notes") or "{}")
            note = dict(notes.get(ticker) or {})
            note["thesis"] = new["thesis"] or ""
            notes[ticker] = note
            store.set_meta("paper_position_notes", json.dumps(notes))
        if "add" in new:
            watchplan.set_add_text(store, ticker, new["add"] or "")
    except Exception as exc:
        raise SaveFailed(str(exc)) from exc
    finally:
        plan_source.stamp(store, ticker, plan_source.YOU, before)
    if "kill" in new:
        _analyse(store, ticker, new["kill"], "kill")
    if "add" in new:
        _analyse(store, ticker, new["add"], "add")


def _number(text: str) -> float | None:
    try:
        return parse_number(text)
    except ValueError:
        return None


def level_cards(h: portfolio.Holding, edit: Edit) -> list[dict]:
    """The three lines, each with what it was, who set it and what it does."""
    source, base = plan_source.get(h.book.store, h.ticker), drop_base(h)
    does = {"target": "the plan says take profit when it closes above",
            "floor": "the plan says sell when it closes below",
            "drop": "the plan says sell when it has fallen this far"}
    out = []
    for name in ("target", "floor", "drop"):
        value, who = _number(edit.values[name]), source.get(name)
        level = value
        if name == "drop":
            level = base * (1 - value / 100) if base and value and value < 100 else None
        was = f"was {edit.was[name]}{' %' if name == 'drop' else ''}" if edit.was[name] else "not set yet"
        if who and edit.was[name]:
            was += (f" · by {'the AI' if who['by'] == plan_source.AI else 'you'}, "
                    f"{holding_view._at(who['at'])}")
        out.append({
            "name": name, "label": LABELS[name], "was": was, "does": does[name], "level": level,
            "unit": "%" if name == "drop" else h.currency,
            "step": 1 if name == "drop" else ui_charts.nice_step(h.price or value or 100, 100),
            "away": holding_view._distance(level, h.price) if level else ""})
    return out


def active_level(edit: Edit, wanted: str) -> str:
    """The line in hand: the one with a problem, else changed, else asked for, else set."""
    lines = ("floor", "drop", "target")
    asked = [wanted] if wanted in lines else []
    for names in (edit.errors, edit.changes, asked, [n for n in lines if edit.was[n]]):
        for name in names:
            if name in lines:
                return name
    return "floor"


def chart(h: portfolio.Holding, cards: list[dict]) -> dict | None:
    rows = [(r["date"][:10], float(r["close"])) for r in h.book.store.get_prices(h.ticker)
            if r.get("close")]
    if not rows:
        return None
    since = (date.fromisoformat(rows[-1][0]) - timedelta(days=CHART_DAYS)).isoformat()
    return ui_charts.line_chart(
        [r for r in rows if r[0] >= since], t.price_text,
        label=f"{h.name}, closing price in {h.currency}", value_label="Close",
        lines=[(c["name"], c["level"]) for c in cards if c["level"]], keep_lines=True, pad=0.2)
