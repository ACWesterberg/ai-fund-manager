"""Who last wrote each part of a holding's plan, the AI or you, and when.

A plan is spread over several stores (kill text, kill rules, horizon, add plan,
notes) and written from as many places. Rather than have each writer say what it
touched, a writer takes a `snapshot` first and calls `stamp` after: whatever is
different now was changed by it. A part written before this existed has no entry,
and is said to be of unknown origin rather than guessed.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

KEY = "paper_plan_source"
AI, YOU = "ai", "you"

# field → what it is called in a sentence
FIELDS: dict[str, str] = {
    "thesis": "thesis", "kill": "kill criterion", "add": "add criterion",
    "target": "target", "floor": "floor", "drop": "max drop", "horizon": "horizon",
    "gate": "add book", "max_weight": "max weight", "tranche": "tranche",
}


def snapshot(store: Any, ticker: str) -> dict[str, Any]:
    """Every part of the plan as it stands; None where there is nothing."""
    from fundmgr import addsignal, watchplan
    t = ticker.strip().upper()
    plan, add = watchplan.plan_for(store, t), addsignal.get_plan(store, t) or {}
    rules = plan["kill_rules"]
    note = json.loads(store.get_meta("paper_position_notes") or "{}").get(t) or {}
    parts = {
        "thesis": note.get("thesis"), "kill": plan["kill_criterion"],
        "add": watchplan.get_add_text(store).get(t),
        "target": rules.get("price_above") or add.get("target_price"),
        "floor": rules.get("price_below"), "drop": rules.get("max_drawdown_pct"),
        "horizon": (plan["horizon"] or {}).get("review_date"),
        "gate": add.get("book"), "max_weight": add.get("max_weight_pct"),
        "tranche": add.get("tranche_pct"),
    }
    return {field: parts[field] or None for field in FIELDS}


def has_plan(store: Any, ticker: str) -> bool:
    """Whether the plan says anything. An entry can exist and be empty: opening an
    account writes one for every holding."""
    return any(snapshot(store, ticker).values())


def _load(store: Any) -> dict[str, dict]:
    try:
        data = json.loads(store.get_meta(KEY) or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def get(store: Any, ticker: str) -> dict[str, dict]:
    """field → {by, at, was} for the parts whose writer is on record."""
    entry = _load(store).get(ticker.strip().upper())
    return entry if isinstance(entry, dict) else {}


def stamp(store: Any, ticker: str, by: str, before: dict[str, Any],
          now: datetime | None = None) -> list[str]:
    """Record `by` against every part that differs from `before`. Returns those parts."""
    t = ticker.strip().upper()
    after = snapshot(store, t)
    changed = [f for f in FIELDS if after[f] != before.get(f)]
    if changed:
        data = _load(store)
        entry = dict(data.get(t) or {})
        at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        for field in changed:
            entry[field] = {"by": by, "at": at, "was": before.get(field)}
        data[t] = entry
        store.set_meta(KEY, json.dumps(data))
    return changed


def clear(store: Any, ticker: str) -> None:
    data = _load(store)
    if data.pop(ticker.strip().upper(), None) is not None:
        store.set_meta(KEY, json.dumps(data))
