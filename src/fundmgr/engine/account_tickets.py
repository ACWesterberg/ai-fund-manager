"""
Order tickets for an account plan's trades — made after the open, not when the
plan is written.

The weekly plan used to create a Montrose ticket for every sized trim, add and
exit the moment it was written, on a Saturday morning: eight "confirm the
order" notifications from the broker for orders that could not be filled for
two days, sized on a view that a weekend of news could overturn. So a trade
whose market is shut when the plan is written now **waits**, and this module
handles it on the next trading day:

  1. once the name's own market has been open long enough for a quote to show
     today's trading (`due_after_min`), it looks at the name again —
       • the price against the plan's reference close: a move past the limit
         (`move_limit_pct`) holds the ticket back, either way; selling into a
         jump and adding into a slide are the same mistake;
       • headlines published since the plan: a small model is asked whether any
         of them is about this company and could change the plan's reasoning;
  2. a trade that passes gets its ticket, with a button on Telegram;
  3. a trade that does not is held back and says why — the investor can make
     the ticket anyway, or skip it.

A trade can be skipped at any point, from Telegram or the dashboard: no ticket
is made and it stops being offered. Skipping is about the ticket only — the
view stays on file as the account's latest decision.

A ticket is still never an order. This decides when the investor is handed a
filled-in order screen, not whether anything trades.

State lives on the trade itself (`paper_position_notes[ticker]["stance_trade"]`):
`id`, `status` (waiting / ticketed / held / dismissed), `planned_at`, `mic`,
`ref_price`, `check`. A sync that books a trade in the name drops it and the
next plan replaces it, as before.
"""
from __future__ import annotations

import json
import logging
import math
import os
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fundmgr import paper
from fundmgr.state.store import Store

logger = logging.getLogger(__name__)

NOTES_KEY = "paper_position_notes"

# Minutes of trading to let pass before looking. Yahoo's Nordic and European
# quotes run 15 minutes late, so a look five minutes after the open would still
# be reading the previous close; the US quotes are live.
SETTLE_MIN = 5
QUOTE_DELAY_MIN: dict[str, int] = {"XNYS": 0, "XNAS": 0}
DEFAULT_QUOTE_DELAY_MIN = 15
# No price this long into the session: stop waiting and say so.
GIVE_UP_MIN = 90
# A plan older than this is not acted on; the weekly plan replaces it.
MAX_AGE_DAYS = 6

# A move since the plan past this holds the ticket back. The floor suits a large
# company; a name that moves 5% on an ordinary day gets a limit from its own
# recent days, or every one of its tickets would be held back.
MOVE_FLOOR_PCT = 4.0
MOVE_TYPICAL_MULT = 2.5
MOVE_CAP_PCT = 12.0

NEWS_ITEMS = 12
HEADLINES_SHOWN = 3

_JUDGE_SYSTEM = """\
An investor's weekly plan suggested a trade in one stock. The plan was written \
while the market was shut. The market has now opened and you are asked one thing: \
has anything been published since the plan that should make the investor look \
again before placing this trade?

Answer HOLD_BACK when a headline is about this company itself and reports \
something that could change the plan's reasoning or explains a sharp move: \
results or guidance, a bid or merger, a large order or lost contract, a \
regulatory or trial outcome, a financing, a management change, a profit warning.

Answer PROCEED when the headlines are about competitors, the sector or the market \
as a whole, are routine (previews, lists, opinion pieces, price-target notes \
that repeat a known view), or only restate what the plan already says.

When you cannot tell whether a headline about this company matters, answer \
HOLD_BACK. Do not judge whether the trade is a good idea.

Reply with a JSON object only:
{"verdict": "PROCEED"|"HOLD_BACK", "reason": "<one sentence, naming the headline>"}\
"""


# ── Venues ────────────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _exchanges() -> dict[str, str]:
    from fundmgr.config import CONFIG_DIR, load_universe
    out: dict[str, str] = {}
    for name in ("universe_global.csv", "universe.csv"):
        try:
            out.update({t.yahoo_ticker.upper(): t.exchange for t in load_universe(CONFIG_DIR / name)})
        except Exception:
            continue
    return out


def venue(ticker: str) -> str | None:
    """The calendar this holding trades on, or None when it cannot be told."""
    from fundmgr.data.market_hours import calendar_for
    return calendar_for(ticker, _exchanges().get(ticker.upper(), ""))


def minutes_open(mic: str | None, now: datetime | None = None) -> float | None:
    from fundmgr.data import market_hours
    return market_hours.minutes_open(mic, now) if mic else None


def due_after_min(mic: str | None) -> int:
    return SETTLE_MIN + QUOTE_DELAY_MIN.get(mic or "", DEFAULT_QUOTE_DELAY_MIN)


def label(ticker: str, trade: dict) -> str:
    return f"{trade['side'].upper()} {trade['shares']:,} {ticker}"


# ── At plan time ──────────────────────────────────────────────────────────────

def queue(store: Store, trades: dict[str, dict], ref_prices: dict[str, float | None],
          now: datetime | None = None) -> None:
    """Give each sized trade its ticket now, or leave it waiting for the open.

    Only a market known to be shut makes a trade wait. One that is open gets
    its ticket at once (a plan asked for from the dashboard on a trading day),
    and so does one whose calendar is unknown: there would be no telling when
    to come back to it.
    """
    from fundmgr import accounts
    from fundmgr.engine import account_plan

    if not store.get_meta(accounts.MONTROSE_KEY):
        return
    now = now or datetime.now(timezone.utc)
    at_once: dict[str, dict] = {}
    for ticker, trade in trades.items():
        if not trade.get("shares"):
            continue
        trade["id"] = uuid.uuid4().hex[:8]
        trade["planned_at"] = now.isoformat(timespec="seconds")
        mic = venue(ticker)
        if mic and minutes_open(mic, now) == 0 and ref_prices.get(ticker):
            trade.update(status="waiting", mic=mic, ref_price=ref_prices[ticker])
        else:
            at_once[ticker] = trade
    account_plan._add_tickets(store, at_once)
    for trade in at_once.values():
        if trade.get("ticket_url"):
            trade["status"] = "ticketed"


# ── Reading and writing a trade ───────────────────────────────────────────────

def _notes(store: Store) -> dict:
    return json.loads(store.get_meta(NOTES_KEY) or "{}")


def _save(store: Store, ticker: str, trade_id: str, fields: dict,
          drop: tuple[str, ...] = ()) -> dict | None:
    """Write `fields` onto a trade, re-reading first: a check takes seconds and
    a sync or a new plan may have replaced the trade meanwhile. None if so."""
    notes = _notes(store)
    trade = (notes.get(ticker) or {}).get("stance_trade")
    if not trade or trade.get("id") != trade_id:
        return None
    trade.update(fields)
    for key in drop:
        trade.pop(key, None)
    store.set_meta(NOTES_KEY, json.dumps(notes))
    return trade


def find(trade_id: str) -> tuple[dict, Store, str, dict]:
    """(account meta, store, ticker, trade) for a trade id, across accounts."""
    from fundmgr import accounts
    for meta in accounts.list_accounts():
        _meta, store = paper.open_portfolio(meta["slug"])
        for ticker, note in _notes(store).items():
            trade = (note or {}).get("stance_trade") or {}
            if trade_id and trade.get("id") == trade_id:
                return meta, store, ticker, trade
    raise LookupError("That suggestion is no longer open — a newer plan or a trade in the "
                      "account has replaced it.")


def dismiss(trade_id: str) -> str:
    meta, store, ticker, trade = find(trade_id)
    had_ticket = bool(trade.get("ticket_url"))
    _save(store, ticker, trade_id, {"status": "dismissed"}, drop=("ticket_url", "ticket_problem"))
    text = f"Skipped: {label(ticker, trade)} ({meta['name']})."
    return text + (" Its ticket was already made; it stays unused in Montrose unless you "
                   "approve it there." if had_ticket else " No ticket will be made.")


def restore(trade_id: str) -> str:
    meta, store, ticker, trade = find(trade_id)
    if trade.get("status") != "dismissed":
        return f"{label(ticker, trade)} was not skipped."
    _save(store, ticker, trade_id, {"status": "waiting", "mic": trade.get("mic") or venue(ticker)},
          drop=("check", "headlines"))
    return (f"Restored: {label(ticker, trade)} ({meta['name']}). Its ticket is made after "
            "the next check.")


def make(trade_id: str, notify: bool = True) -> str:
    """Make the ticket now, without the check — the investor asked for it."""
    from fundmgr.engine import account_plan

    meta, store, ticker, trade = find(trade_id)
    if trade.get("ticket_url") and trade.get("status") == "ticketed":
        return f"{label(ticker, trade)} already has its ticket."
    trade.pop("ticket_problem", None)
    one = {ticker: trade}
    account_plan._add_tickets(store, one)
    if not trade.get("ticket_url"):
        problem = trade.get("ticket_problem") or "Montrose made no ticket"
        _save(store, ticker, trade_id, {"ticket_problem": problem})
        raise RuntimeError(f"No ticket for {label(ticker, trade)}: {problem}")
    _save(store, ticker, trade_id, {"status": "ticketed", "ticket_url": trade["ticket_url"],
                                    "check": "made on request, without the check"},
          drop=("ticket_problem", "headlines"))
    if notify:
        from fundmgr.accounts import _esc
        from fundmgr.notify.send import send_telegram
        send_telegram(f"🎫 <b>{_esc(meta['name'])}</b> — {_esc(label(ticker, trade))}, made on "
                      "request.\nSet the limit and approve it in Montrose, or leave it — "
                      "nothing is placed until you do.",
                      buttons=[[(label(ticker, trade), trade["ticket_url"])]])
    return f"Ticket made: {label(ticker, trade)} ({meta['name']})."


# ── The check ─────────────────────────────────────────────────────────────────

def move_limit_pct(store: Store, ticker: str) -> float:
    """How far this name may have moved since the plan before its ticket is held."""
    closes = [r["close"] for r in store.get_prices(ticker) if r.get("close")][-21:]
    moves = [abs(b / a - 1) * 100 for a, b in zip(closes, closes[1:]) if a]
    if len(moves) < 5:
        return MOVE_FLOOR_PCT
    return min(max(MOVE_FLOOR_PCT, MOVE_TYPICAL_MULT * statistics.median(moves)), MOVE_CAP_PCT)


def _published(value) -> tuple[datetime | None, bool]:
    """(time published in UTC, whether the feed gave a time of day)."""
    text = str(value or "").strip()
    if not text:
        return None, False
    try:
        if text.isdigit():
            return datetime.fromtimestamp(int(text), timezone.utc), True
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None, False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc), len(text) > 10


def news_since(ticker: str, since: datetime) -> list[dict]:
    """Headlines the feed dates after `since`, newest first. An item with a day
    but no time counts only from the day after: the plan may have read it."""
    try:
        from fundmgr.evidence import news_items
        items = news_items(ticker, max_items=NEWS_ITEMS)
    except Exception:
        return []
    fresh = []
    for item in items:
        stamp, timed = _published(item.get("published"))
        if stamp is None:
            continue
        if (stamp > since) if timed else (stamp.date() > since.date()):
            fresh.append((stamp, item))
    fresh.sort(key=lambda row: row[0], reverse=True)
    return [{**item, "day": stamp.strftime("%Y-%m-%d")} for stamp, item in fresh]


def judge_news(ticker: str, trade: dict, note: dict, move_pct: float,
               headlines: list[dict]) -> dict | None:
    """{"proceed": bool, "reason": str}, or None when the call could not be made."""
    if not os.getenv("OPENAI_API_KEY"):
        return None
    lines = [f"# Stock: {ticker}",
             f"# Suggested trade: {trade['side']} {trade['shares']} shares",
             f"# The plan's reason: {note.get('stance_reason') or 'not recorded'}",
             f"# Why it is owned: {note.get('thesis') or 'not recorded'}",
             f"# Price since the plan: {move_pct:+.1f}%",
             "", "# Headlines published since the plan, newest first"]
    for h in headlines:
        lines.append(f"- {h['day']}: {h['headline']}"
                     + (f" ({h['publisher']})" if h.get("publisher") else ""))
        if h.get("summary"):
            lines.append(f"    {str(h['summary'])[:300]}")
    try:
        from openai import OpenAI
        client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        kwargs = {"model": os.getenv("FUND_KILL_MODEL", "gpt-4o-mini"),
                  "messages": [{"role": "system", "content": _JUDGE_SYSTEM},
                               {"role": "user", "content": "\n".join(lines)}],
                  "max_tokens": 200, "temperature": 0.0}
        try:
            resp = client.chat.completions.create(response_format={"type": "json_object"}, **kwargs)
        except Exception:
            resp = client.chat.completions.create(**kwargs)
        data = json.loads((resp.choices[0].message.content or "").strip())
        verdict = str(data.get("verdict") or "").strip().upper()
        if verdict not in ("PROCEED", "HOLD_BACK"):
            return None
        return {"proceed": verdict == "PROCEED", "reason": str(data.get("reason") or "").strip()[:300]}
    except Exception as exc:
        logger.warning("news check for %s failed: %s", ticker, exc)
        return None


def check(store: Store, ticker: str, trade: dict, note: dict) -> dict:
    """Look at one waiting trade. `ok` True makes its ticket, False holds it
    back, None means there is no price to judge by yet."""
    from fundmgr.data.quotes import live_price

    ref = trade.get("ref_price")
    try:
        price = live_price(ticker)
    except Exception:
        price = None
    if not price or not ref:
        return {"ok": None, "text": "no price for it yet today"}
    move = (price / ref - 1) * 100
    limit = move_limit_pct(store, ticker)
    where = f"{price:,.2f}, {move:+.1f}% since the plan"
    planned = datetime.fromisoformat(trade["planned_at"])
    headlines = news_since(ticker, planned)
    shown = [f"{h['day']}: {h['headline']}" for h in headlines[:HEADLINES_SHOWN]]
    if abs(move) >= limit:
        return {"ok": False, "headlines": shown,
                "text": f"{'up' if move > 0 else 'down'} {abs(move):.1f}% since the plan "
                        f"(now {price:,.2f}); a move past {limit:.0f}% is held back"}
    if not headlines:
        return {"ok": True, "text": f"{where} · no news since"}
    n = f"{len(headlines)} new headline{'s' if len(headlines) != 1 else ''}"
    verdict = judge_news(ticker, trade, note, move, headlines)
    if verdict is None:
        return {"ok": False, "headlines": shown,
                "text": f"{n} since the plan and the news check could not run ({where})"}
    if not verdict["proceed"]:
        return {"ok": False, "headlines": shown,
                "text": f"{verdict['reason'] or n + ' since the plan'} ({where})"}
    return {"ok": True, "text": f"{where} · {n}, none that changes the plan"}


# ── After the open ────────────────────────────────────────────────────────────

def _waiting(store: Store, now: datetime) -> tuple[list[tuple[str, dict, dict, float | None]], bool]:
    """Waiting trades whose market has been open long enough, and whether any
    trade was retired for age."""
    due, changed = [], False
    for ticker, note in _notes(store).items():
        trade = (note or {}).get("stance_trade") or {}
        if trade.get("status") != "waiting" or not trade.get("id"):
            continue
        planned = datetime.fromisoformat(trade["planned_at"])
        if now - planned > timedelta(days=MAX_AGE_DAYS):
            _save(store, ticker, trade["id"], {
                "status": "held", "check": "the plan is too old to act on — write a new one"})
            changed = True
            continue
        mic = trade.get("mic") or venue(ticker)
        mins = minutes_open(mic, now)
        # An unreadable calendar runs as open: this job only fires in trading hours.
        if mins is not None and mins < due_after_min(mic):
            continue
        due.append((ticker, trade, note, mins))
    return due, changed


def run_due(now: datetime | None = None, notify: bool = True) -> list[str]:
    """Check every waiting trade whose market has opened; make or hold its ticket."""
    from fundmgr import accounts
    from fundmgr.engine import account_plan

    now = now or datetime.now(timezone.utc)
    log: list[str] = []
    for meta in accounts.list_accounts():
        try:
            _meta, store = paper.open_portfolio(meta["slug"])
            due, _ = _waiting(store, now)
            if not due:
                continue
            held = {p.ticker: p.shares for p in store.get_positions()}
            rows: list[dict] = []
            passed: dict[str, dict] = {}
            for ticker, trade, note, mins in due:
                if trade["side"] == "sell":
                    left = math.floor(held.get(ticker, 0) + 1e-9)
                    if left <= 0:
                        _save(store, ticker, trade["id"], {
                            "status": "dismissed", "check": "no longer held"})
                        continue
                    trade["shares"] = min(trade["shares"], left)
                result = check(store, ticker, trade, note)
                if result["ok"] is None:
                    if mins is not None and mins < GIVE_UP_MIN:
                        continue                      # try again on the next pass
                    result = {"ok": False, "text": "no price for it today, so it was not checked"}
                row = {"ticker": ticker, "trade": trade, **result}
                rows.append(row)
                if result["ok"]:
                    passed[ticker] = trade
            account_plan._add_tickets(store, passed)
            for row in rows:
                trade, ticker = row["trade"], row["ticker"]
                fields = {"check": row["text"], "shares": trade["shares"]}
                if row["ok"] and trade.get("ticket_url"):
                    fields.update(status="ticketed", ticket_url=trade["ticket_url"])
                else:
                    if row["ok"]:
                        problem = trade.get("ticket_problem") or "Montrose made no ticket"
                        row["ok"], row["text"] = False, f"passed the check, but {problem}"
                        fields["check"] = row["text"]
                    fields.update(status="held", headlines=row.get("headlines") or [])
                if _save(store, ticker, trade["id"], fields, drop=("ticket_problem",)) is None:
                    row["gone"] = True
            rows = [r for r in rows if not r.get("gone")]
            if not rows:
                continue
            made = sum(1 for r in rows if r["ok"])
            log.append(f"{meta['name']}: {made} ticket(s) made, {len(rows) - made} held back")
            if notify:
                from fundmgr.notify.send import send_telegram
                text, buttons = format_open_message(meta["name"], rows)
                send_telegram(text, **({"buttons": buttons} if buttons else {}))
        except Exception as exc:
            logger.exception("account tickets for %s failed", meta.get("slug"))
            log.append(f"{meta.get('name', '?')}: failed — {exc}")
    return log


def format_open_message(name: str, rows: list[dict]) -> tuple[str, list]:
    """(HTML text, button rows) for the trades handled after an open, sells first."""
    from fundmgr.accounts import _esc

    rows = sorted(rows, key=lambda r: (not r["ok"], r["trade"]["side"] != "sell"))
    lines = [f"<b>🎫 {_esc(name)} — after the open</b>"]
    buttons: list[list[tuple[str, str]]] = []
    for r in rows:
        what = label(r["ticker"], r["trade"])
        if r["ok"]:
            lines.append(f"✅ <b>{_esc(what)}</b> — {_esc(r['text'])}")
            buttons.append([(what, r["trade"]["ticket_url"])])
        else:
            lines.append(f"⏸ <b>{_esc(what)}</b> held back — {_esc(r['text'])}")
            lines += [f"    • {_esc(h)}" for h in r.get("headlines") or []]
            buttons.append([(f"🎫 {what} anyway", f"at:make:{r['trade']['id']}"),
                            ("✗ Skip", f"at:skip:{r['trade']['id']}")])
    if any(r["ok"] for r in rows):
        lines.append("\nEach ticket button opens a filled-in order in Montrose. Set the limit "
                     "and approve it there, or leave it — nothing is placed until you do.")
    if any(not r["ok"] for r in rows):
        lines.append("\nA held-back trade has no ticket. Make it anyway or skip it; left "
                     "alone, next week's plan replaces it.")
    return "\n".join(lines), buttons


def status_text(trade: dict | None) -> str:
    """Where a suggested trade's ticket stands, in words, for the dashboard."""
    if not trade or not trade.get("shares"):
        return ""
    status = trade.get("status")
    if status == "waiting":
        wait = due_after_min(trade.get("mic"))
        return (f"No order ticket yet: it is made about {wait} minutes after this market next "
                "opens, once the price and the news since the plan have been checked.")
    if status == "dismissed":
        return "Skipped" + (f" — {trade['check']}." if trade.get("check") else " — no ticket.")
    if status == "held":
        return f"Ticket held back: {trade.get('check') or 'the check did not pass'}."
    if status == "ticketed" and trade.get("check"):
        return f"Checked after the open: {trade['check']}."
    return ""
