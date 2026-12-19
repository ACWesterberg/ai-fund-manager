"""
Telegram bot — notifications and fill entry for the AI Fund Manager.

Commands:
  /run           — trigger weekly decision run
  /run_full      — trigger run with news + FinBERT sentiment
  /fill TICKER SHARES PRICE FEE [buy|sell] [again]  — record a fill manually
  /status        — portfolio snapshot
  /report        — performance report
  /stops         — check stop-loss thresholds
  /universe      — list enabled tickers
  /reject_rates  — malformed-sample & guardrail drop rates (Refine gate)
  /review [TICKER] — stop-loss review (no ticker = scan all breaches)
  /reportcheck [TICKER] — read a holding's latest report against its thesis
  /target [TICKER] — take-profit review (no ticker = every position at target)
  /setcash AMOUNT — correct the cash balance (SEK)
  /deposit AMOUNT [note] — new money in (not profit); /withdraw for money out
  /proof [SLUG] TICKER yes|no — answer the post-earnings proof question
  /montrose_login — BankID login to Montrose MCP; paste back the callback URL
  /montrose_probe — read-only Montrose call; replies with field names only
  /montrose_reconcile — compare the Montrose account with the ledger (read-only)
  /montrose_import — rows Montrose has and the ledger doesn't, with Book/Skip buttons
  /montrose_tickets — pre-filled Montrose orders for the latest run's trades
  /montrose_ticket TICKER buy|sell SHARES — one pre-filled Montrose order
  /help          — show this message

Photo messages:
  Send a screenshot of a Montrose trade confirmation — the bot will use
  GPT vision to extract the fill details and ask for confirmation before
  recording it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from io import BytesIO
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# httpx logs every request URL at INFO, and Telegram's carry the bot token
# (POST https://api.telegram.org/bot<TOKEN>/getUpdates) — into the service log.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

try:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
    from telegram.ext import (
        Application,
        ApplicationHandlerStop,
        CallbackQueryHandler,
        CommandHandler,
        ContextTypes,
        MessageHandler,
        TypeHandler,
        filters,
    )
    _TELEGRAM_AVAILABLE = True
except ImportError:
    _TELEGRAM_AVAILABLE = False


ROOT     = Path(__file__).resolve().parents[3]
FUND_BIN = ROOT / ".venv" / "bin" / "fund"

# Pending vision-extracted fills awaiting user confirmation: chat_id -> data dict
# (the latest per chat; a fill still waiting for its ticker reply lives here).
_pending_fills: dict[int, dict] = {}

# Each confirmation message's own fill, keyed by the token in its buttons.
# One slot per chat let "✓ Record fill" under screenshot A book screenshot B,
# and A's Cancel discard B; the destination book was read at tap time too.
_fill_offers: dict[str, dict] = {}
MAX_FILL_OFFERS = 50

# Active paper/mirror book per chat: when set, /pfill and Montrose screenshots
# record into this paper slug instead of the main fund. Set via /ptarget.
_active_book: dict[int, str] = {}

# Lazy-loaded ISIN -> yahoo_ticker map
_isin_map: dict[str, str] | None = None


def allowed_chat_ids() -> set[int]:
    """Chats the bot obeys: TELEGRAM_CHAT_ID plus any in TELEGRAM_ALLOWED_CHAT_IDS.

    The bot used to answer anyone who found its username, and its commands
    move the real book's cash and fills. Unparseable entries are dropped, so a
    typo narrows access rather than widening it.
    """
    raw = [os.getenv("TELEGRAM_CHAT_ID", "")]
    raw += os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",")
    ids: set[int] = set()
    for item in raw:
        try:
            ids.add(int(item.strip()))
        except ValueError:
            continue
    return ids


def is_authorised(update: object, allowed: set[int]) -> bool:
    chat = getattr(update, "effective_chat", None)
    return chat is not None and chat.id in allowed


def _make_gate(allowed: set[int]):
    async def gate(update: object, context: "ContextTypes.DEFAULT_TYPE") -> None:
        if is_authorised(update, allowed):
            return
        chat = getattr(update, "effective_chat", None)
        log.warning("Ignored update from unauthorised chat %s", getattr(chat, "id", None))
        raise ApplicationHandlerStop
    return gate


def _get_isin_map() -> dict[str, str]:
    global _isin_map
    if _isin_map is None:
        from fundmgr.config import get_isin_map
        _isin_map = get_isin_map()
    return _isin_map


def _decision_name_map() -> dict[str, str]:
    """
    Return {company_name_lower: yahoo_ticker} for all tickers in the last
    recommendation's buy/sell actions. These are the most likely candidates
    when a user photographs a trade confirmation.
    """
    try:
        from fundmgr.config import load_config, load_universe
        from fundmgr.state.store import Store
        cfg = load_config()
        store = Store(cfg.db_path)
        last = store.get_last_recommendation()
        if not last:
            return {}
        actions = json.loads(last.actions_json)
        decision_tickers = {
            a["ticker"] for a in actions
            if a.get("side") in ("buy", "sell") and a.get("ticker")
        }
        # Build name → ticker map from universe for just those tickers
        universe = load_universe(cfg.universe_path)
        return {
            t.name.lower(): t.yahoo_ticker
            for t in universe
            if t.yahoo_ticker in decision_tickers
        }
    except Exception:
        return {}


def _name_to_ticker(company_name: str) -> tuple[str | None, str]:
    """
    Resolve company name to ticker. Returns (ticker, source) where source
    describes how the match was found.
    Try: last decision tickers → full universe fuzzy match.
    """
    name_q = company_name.lower().strip()

    # 1. Match against last decision (most reliable — small candidate set)
    decision_map = _decision_name_map()
    for name, ticker in decision_map.items():
        if name_q == name or name_q in name or name in name_q:
            return ticker, "matched from last decision"

    # 2. Full universe fuzzy fallback
    try:
        from fundmgr.config import load_config, load_universe
        universe = load_universe(load_config().universe_path)
        for t in universe:
            if t.name.lower() == name_q:
                return t.yahoo_ticker, "matched by name"
        for t in universe:
            t_name = t.name.lower()
            if name_q in t_name or t_name in name_q:
                return t.yahoo_ticker, "matched by name"
    except Exception:
        pass

    return None, ""


def _env_timeout(name: str, default: int) -> int:
    """Read a timeout override from the environment, falling back to `default`."""
    try:
        val = int(os.getenv(name, "") or default)
        return val if val > 0 else default
    except ValueError:
        return default


# The weekly pipeline fetches prices, fundamentals, macro and then runs the LLM
# consensus — on a Pi that is tens of minutes, not the few the old 300s default
# allowed. Cron gives `fund run` well over an hour, so the bot should too.
RUN_TIMEOUT      = _env_timeout("FUND_RUN_TIMEOUT", 2700)        # /run  — 45 min
RUN_FULL_TIMEOUT = _env_timeout("FUND_RUN_FULL_TIMEOUT", 5400)   # /run_full — 90 min
REVIEW_TIMEOUT   = _env_timeout("FUND_REVIEW_TIMEOUT", 900)      # /review scan — 15 min
# /prun runs the same pipeline as a weekly fund run — features, then an LLM
# consensus over the sleeve — so it needs the same order of time, not /review's.
PRUN_TIMEOUT     = _env_timeout("FUND_PRUN_TIMEOUT", 2700)       # /prun — 45 min


def _tail(text: str, lines: int = 12) -> str:
    """Last `lines` non-empty lines of `text` — the tail of a stalled run."""
    kept = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(kept[-lines:])


def _run_cli(*args: str, timeout: int = 300) -> str:
    """Run a fund CLI command and return its stdout as a string."""
    return _run_cli_ok(*args, timeout=timeout)[1]


def _run_cli_ok(*args: str, timeout: int = 300) -> tuple[bool, str]:
    """Like `_run_cli`, but also says whether the command succeeded — so a
    confirmation can't claim a fill was recorded when the CLI refused it."""
    cmd = [str(FUND_BIN), *args]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=ROOT)
        output = result.stdout.strip()
        if result.returncode != 0 and result.stderr:
            output += f"\n\nError: {result.stderr.strip()[:500]}"
        return result.returncode == 0, output or "(no output)"
    except subprocess.TimeoutExpired as e:
        # Surface where it stalled — TimeoutExpired carries whatever the command
        # printed before it was killed, which names the step that hung.
        partial = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        spent = f"{timeout // 60} min" if timeout >= 60 else f"{timeout}s"
        msg = f"⏱ Command timed out after {spent} and was killed."
        tail = _tail(partial)
        if tail:
            msg += f"\n\nLast output before the timeout:\n{tail}"
        msg += (
            "\n\nThe pipeline was cut off mid-flight, so no decision was saved. "
            "Raise the limit with FUND_RUN_TIMEOUT (seconds) in .env if the run "
            "legitimately needs longer."
        )
        return False, msg
    except Exception as e:
        return False, f"❌ Failed to run command: {e}"


_DUP_HINT = "\n\nAlready recorded? Nothing was added. If it really is a second fill, repeat the command with 'again' at the end."


def _fill_args(args: list[str]) -> tuple[list[str], list[str]]:
    """Split /fill-style args into (TICKER SHARES PRICE FEE [side]) and CLI flags.

    A trailing 'again' records a fill the CLI would otherwise refuse as a
    duplicate of one already recorded."""
    again = any(a.lower() == "again" for a in args[4:])
    rest = [a for a in args[4:] if a.lower() != "again"]
    side = rest[0] if rest else "buy"
    return [*args[:4]], ["--side", side] + (["--allow-duplicate"] if again else [])


# Background CLI runs, kept referenced so the event loop can't garbage-collect
# a task mid-run (asyncio only holds a weak reference to scheduled tasks).
_bg_tasks: set = set()


async def _run_cli_bg(
    update: "Update",
    context: "ContextTypes.DEFAULT_TYPE",
    *args: str,
    timeout: int,
    done_msg: str | None = None,
) -> None:
    """
    Run a long CLI command off the event loop and report back when it finishes.

    `subprocess.run` blocks the whole bot for the duration, so anything that can
    take minutes goes through here — the bot keeps answering /status, alerts and
    other commands while the pipeline works.

    On success the command's own output is posted, unless `done_msg` is given —
    use that for commands like `fund run` that send their own notification.
    """
    import asyncio
    import time

    chat_id = update.effective_chat.id
    bot = context.bot

    async def _run_and_notify() -> None:
        started = time.monotonic()
        loop = asyncio.get_running_loop()
        try:
            output = await loop.run_in_executor(None, lambda: _run_cli(*args, timeout=timeout))
        except Exception as e:  # executor died — still tell the user
            await bot.send_message(chat_id=chat_id, text=f"❌ Run failed to start: {e}")
            return
        mins = (time.monotonic() - started) / 60
        if "Error" in output or "Traceback" in output or "timed out" in output:
            body = f"⚠️ Run finished with errors after {mins:.0f} min:\n\n{output}"
        elif done_msg:
            body = f"{done_msg} ({mins:.0f} min)"
        else:
            body = output
        for chunk in _chunk(body):
            await bot.send_message(chat_id=chat_id, text=chunk)

    task = asyncio.ensure_future(_run_and_notify())
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


def _chunk(text: str, max_len: int = 4000) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks = []
    while text:
        chunks.append(text[:max_len])
        text = text[max_len:]
    return chunks


async def _send(update: "Update", text: str) -> None:
    for chunk in _chunk(text):
        await update.message.reply_text(chunk, parse_mode=None)


# ── Command handlers ──────────────────────────────────────────────────────────

async def cmd_run(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text(
        "⏳ Running weekly decision pipeline (skipping news)…\n"
        "Prices, fundamentals, macro then the LLM consensus — usually 5-15 min "
        "on the Pi. I'll message you when it's done; the bot stays usable "
        "meanwhile."
    )
    # fund run sends its own formatted Telegram notification on success, so the
    # completion note here just closes the loop.
    await _run_cli_bg(
        update, context, "run", "--skip-news",
        timeout=RUN_TIMEOUT,
        done_msg="✅ Done — decision summary sent above.",
    )


async def cmd_run_full(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text(
        "⏳ Running full pipeline with news + FinBERT…\n"
        "This takes 10-20 min on Pi — I'll message you when it's done."
    )
    await _run_cli_bg(
        update, context, "run",
        timeout=RUN_FULL_TIMEOUT,
        done_msg="✅ Full run complete — decision summary sent above.",
    )


async def cmd_fill(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """
    Usage: /fill TICKER SHARES PRICE FEE [buy|sell]
    Example: /fill VOLV-B.ST 12 291.50 2.91
             /fill SAND.ST 8 217.80 1.74 sell
    """
    args = context.args or []
    if len(args) < 4:
        await update.message.reply_text(
            "Usage: /fill TICKER SHARES PRICE FEE [buy|sell]\n"
            "Example: /fill VOLV-B.ST 12 291.50 2.91\n"
            "         /fill SAND.ST 8 217.80 1.74 sell\n\n"
            "Or just send a screenshot of your Montrose confirmation."
        )
        return
    pos, flags = _fill_args(args)
    ok, output = _run_cli_ok("fill", *pos, *flags, timeout=30)
    if not ok and "duplicate" in output:
        output += _DUP_HINT
    await _send(update, output)


async def cmd_status(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    output = _run_cli("status", timeout=30)
    await _send(update, output)


async def cmd_report(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    output = _run_cli("report", timeout=30)
    await _send(update, output)


async def cmd_stops(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    output = _run_cli("check-stops", timeout=60)
    await _send(update, output)


async def cmd_universe(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    output = _run_cli("universe", timeout=15)
    await _send(update, output)


async def cmd_reject_rates(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    output = _run_cli("reject-rates", timeout=30)
    await _send(update, output)


async def cmd_setcash(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """Usage: /setcash AMOUNT — correct the cash balance (SEK)."""
    args = context.args or []
    if not args:
        await update.message.reply_text("Usage: /setcash AMOUNT\nExample: /setcash 10382")
        return
    output = _run_cli("set-cash", args[0], timeout=30)
    await _send(update, output)


async def _cash_flow(update: "Update", context: "ContextTypes.DEFAULT_TYPE", verb: str) -> None:
    """/deposit or /withdraw AMOUNT [note…] — money in or out, not profit or loss."""
    args = context.args or []
    try:
        amount = float(args[0].replace(",", "").replace(" ", "")) if args else 0.0
    except ValueError:
        amount = 0.0
    if amount <= 0:
        await update.message.reply_text(
            f"Usage: /{verb} AMOUNT [note]\nExample: /{verb} 50000 monthly top-up")
        return
    note = " ".join(args[1:])
    output = _run_cli(verb, f"{amount:.2f}", *(["--note", note] if note else []), timeout=30)
    await _send(update, output)


async def cmd_deposit(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/deposit AMOUNT [note] — new money into the account; not counted as profit."""
    await _cash_flow(update, context, "deposit")


async def cmd_withdraw(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/withdraw AMOUNT [note] — money taken out; not counted as a loss."""
    await _cash_flow(update, context, "withdraw")


# ── Paper / mirror portfolio commands ─────────────────────────────────────────

def _all_books() -> dict[str, str]:
    """{slug: name} for every paper/live book, or {} if unavailable."""
    try:
        from fundmgr import paper
        return {m["slug"]: m["name"] for m in paper.list_portfolios()}
    except Exception:
        return {}


def _book_name(slug: str) -> str | None:
    """Display name for a book slug, or None if it can't be resolved."""
    try:
        from fundmgr import paper
        meta, _ = paper.open_portfolio(slug)
        return meta["name"]
    except Exception:
        return None


def _active_book_line(chat_id: int) -> str:
    slug = _active_book.get(chat_id)
    if not slug:
        return "⚠ No active book — fills go to the main fund. /ptarget <slug> to aim at a sleeve."
    return f"📋 Active book: {_book_name(slug) or slug} ({slug})"


def _book_listing() -> str:
    """Slug — name for every paper/live book, for the 'which book?' replies."""
    return "\n".join(f"  {s} — {n}" for s, n in _all_books().items()) or "  (none yet — /plist)"


async def cmd_ptarget(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/ptarget [SLUG] — route /pfill + Montrose screenshots into a paper book.

    No argument shows the current target; 'off' clears it (fills go back to the
    main fund)."""
    args = context.args or []
    chat_id = update.effective_chat.id
    books = _all_books()

    if not args:
        cur = _active_book.get(chat_id)
        if cur:
            await update.message.reply_text(
                f"📋 Active book: {books.get(cur, _book_name(cur) or cur)} ({cur})\n"
                f"/pfill and screenshots record here. /ptarget off to switch back.")
        else:
            await update.message.reply_text(
                "No active book set. Aim at a sleeve with /ptarget <slug>:\n" + _book_listing())
        return

    slug = args[0].strip().lower()
    if slug in ("off", "none", "clear", "main"):
        _active_book.pop(chat_id, None)
        await update.message.reply_text("✅ Cleared — fills now record to the main fund.")
        return
    if books and slug not in books:
        await update.message.reply_text(
            f"No book '{slug}'. Available:\n{_book_listing()}")
        return
    _active_book[chat_id] = slug
    name = books.get(slug) or _book_name(slug) or slug
    await update.message.reply_text(
        f"✅ Active book: <b>{name}</b> (<code>{slug}</code>)\n"
        f"/pfill and Montrose screenshots now record here.\n"
        f"/ptarget off to switch back to the main fund.",
        parse_mode="HTML",
    )


async def cmd_prun(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/prun [SLUG] — re-decide a live sleeve against what it holds now.

    The sleeve equivalent of /run: hold, trim, exit, add to a name, or bring in
    something new, funded from within the book. Nothing is executed — record the
    fills you actually make with /pfill.
    """
    args = context.args or []
    slug = args[0] if args else _active_book.get(update.effective_chat.id)
    if not slug:
        await update.message.reply_text(
            "No active book — /prun <slug>, or set one with /ptarget <slug> "
            f"first.\n{_book_listing()}")
        return

    name = _book_name(slug) or slug
    await update.message.reply_text(
        f"⏳ Reviewing <b>{name}</b> against its current positions…\n"
        "Prices, then the LLM — usually 5-15 min on the Pi. I'll message you "
        "when it's done; the bot stays usable meanwhile.",
        parse_mode="HTML",
    )
    await _run_cli_bg(
        update, context, "paper-review", slug,
        timeout=PRUN_TIMEOUT,
        done_msg=f"✅ Review complete — see it on /live/{slug}.",
    )


async def cmd_pfill(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/pfill TICKER SHARES PRICE FEE [buy|sell] — fill into the active paper book."""
    chat_id = update.effective_chat.id
    slug = _active_book.get(chat_id)
    if not slug:
        await update.message.reply_text(
            "No active paper book — set one with /ptarget <slug> first (/plist to see them)."
        )
        return
    name = _book_name(slug) or slug
    args = context.args or []
    if len(args) < 4:
        await update.message.reply_text(
            "Usage: /pfill TICKER SHARES PRICE FEE [buy|sell]\n"
            "Example: /pfill VRT 20 610.00 39.00\n\n"
            f"(records into <b>{name}</b> — or send a Montrose screenshot)",
            parse_mode="HTML",
        )
        return
    pos, flags = _fill_args(args)
    ok, output = _run_cli_ok("paper-fill", slug, *pos, *flags, timeout=30)
    if not ok and "duplicate" in output:
        output += _DUP_HINT
    # Lead with the book so a stale /ptarget can't slip a fill into the wrong sleeve.
    await _send(update, f"📋 {name} ({slug})\n{output}")


async def cmd_pretag(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/pretag OLD [NEW] — fix a mis-tagged holding in the active book.

    Renames a position to its correct Yahoo symbol without touching cash. NEW
    defaults to the plan's matching symbol (e.g. /pretag ENR → ENR.DE)."""
    chat_id = update.effective_chat.id
    slug = _active_book.get(chat_id)
    if not slug:
        await update.message.reply_text(
            "No active book — /ptarget <slug> first, then /pretag OLD [NEW].")
        return
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "Usage: /pretag OLD [NEW]\nExample: /pretag ENR   (→ ENR.DE)")
        return
    cli_args = ["paper-retag", slug, args[0]] + ([args[1]] if len(args) > 1 else [])
    output = _run_cli(*cli_args, timeout=30)
    await _send(update, f"📋 {_book_name(slug) or slug}\n{output}")


async def cmd_psetcost(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/psetcost TICKER AVGCOST — correct a holding's SEK cost basis.

    Use the broker's Inköpsvärde ÷ shares so dashboard P&L matches Montrose.
    Cash adjusts by the difference; NAV stays consistent."""
    chat_id = update.effective_chat.id
    slug = _active_book.get(chat_id)
    if not slug:
        await update.message.reply_text(
            "No active book — /ptarget <slug> first, then /psetcost TICKER AVGCOST.")
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: /psetcost TICKER AVGCOST\nExample: /psetcost GOOGL 3429\n"
            "(AVGCOST = broker Inköpsvärde ÷ shares, SEK per share)")
        return
    output = _run_cli("paper-setcost", slug, args[0], args[1], timeout=30)
    await _send(update, f"📋 {_book_name(slug) or slug}\n{output}")


async def cmd_proof(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/proof [SLUG] TICKER yes|no — answer the post-earnings proof question.

    The post-earnings alert asks whether the print confirmed the thesis; this
    is how it gets answered, in the same place the question arrived. The slug
    is optional when a book is already active, but the alert quotes it in full
    so the reply works from a cold chat.
    """
    args = [a.strip() for a in (context.args or []) if a.strip()]
    verdict = args[-1].lower() if args else ""
    if verdict not in ("yes", "y", "no", "n") or len(args) < 2:
        await update.message.reply_text(
            "Usage: /proof [SLUG] TICKER yes|no\n"
            "Example: /proof kf-chokepoint-satellite SYSR.ST yes\n"
            "'yes' records the fundamental proof as met at this report; "
            "'no' withdraws it.")
        return

    if len(args) >= 3:
        slug, ticker = args[0].lower(), args[1].upper()
    else:
        slug = _active_book.get(update.effective_chat.id)
        ticker = args[0].upper()
        if not slug:
            await update.message.reply_text(
                "No active book — either /ptarget <slug> first, or give it "
                "explicitly: /proof <slug> TICKER yes|no")
            return

    flag = "--confirm-proof" if verdict in ("yes", "y") else "--drop-proof"
    output = _run_cli("paper-add-plan", slug, ticker, flag, timeout=45)
    await _send(update, f"📋 {_book_name(slug) or slug}\n{output}")


async def cmd_pstatus(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/pstatus — snapshot of the active paper book."""
    chat_id = update.effective_chat.id
    slug = _active_book.get(chat_id)
    if not slug:
        await update.message.reply_text(
            "No active paper book — set one with /ptarget <slug> first (/plist to see them)."
        )
        return
    output = _run_cli("paper-status", slug, timeout=30)
    await _send(update, output)


async def cmd_plist(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/plist — list the paper/mirror portfolios and their NAV."""
    output = _run_cli("paper-list", timeout=30)
    await _send(update, output)


async def cmd_review(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/review [TICKER] — advisory stop-loss review.

    With a ticker: review that position. With no ticker: scan all holdings and
    review every position currently below its stop-loss.
    """
    args = context.args or []
    if args:
        await update.message.reply_text(f"⏳ Reviewing {args[0].upper()} (consensus)… ~1 min")
        output = _run_cli("review-stop", args[0], "--no-notify", timeout=180)
        await _send(update, output)
        return

    # A full scan reviews every breached position — too long to block the loop.
    await update.message.reply_text(
        "⏳ Scanning holdings for stop-loss breaches and reviewing… may take a "
        "few min. I'll post the result here when it's done."
    )
    await _run_cli_bg(update, context, "review-stop", "--no-notify", timeout=REVIEW_TIMEOUT)


async def cmd_reportcheck(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/reportcheck [TICKER] — read a holding's quarterly report against its thesis.

    With a ticker: re-read that holding's latest report. With no ticker: every
    holding with a new report not yet checked (what the daily job does).
    """
    args = context.args or []
    if args:
        await update.message.reply_text(f"⏳ Reading {args[0].upper()}'s latest report (consensus)… ~1–2 min")
        output = _run_cli("report-check", args[0], "--no-notify", timeout=300)
        await _send(update, output)
        return
    await update.message.reply_text(
        "⏳ Checking holdings for new reports… I'll post the result here when it's done."
    )
    await _run_cli_bg(update, context, "report-check", "--no-notify", timeout=REVIEW_TIMEOUT)


async def cmd_target(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/target [TICKER] — take-profit review; no ticker = every position at target.

    Returns SELL / TRIM / RAISE / HOLD, and writes back a raised target so the
    alert re-arms at the new level instead of repeating the old one.
    """
    args = context.args or []
    if args:
        await update.message.reply_text(f"⏳ Take-profit review for {args[0].upper()} (consensus)… ~1 min")
        output = _run_cli("review-target", args[0], "--no-notify", timeout=180)
        await _send(update, output)
        return

    await update.message.reply_text(
        "⏳ Reviewing every position at its take-profit target… may take a few "
        "min. I'll post the result here when it's done."
    )
    await _run_cli_bg(update, context, "review-target", "--no-notify", timeout=REVIEW_TIMEOUT)


async def cmd_decisions(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/decisions [all | done TICKER | dismiss TICKER] — verdicts still owed an order.

    A stop or target review's alert scrolls away; the instruction in it does not
    stop being owed. This reads the same list back on demand, and ticks one off —
    the alert's ACTION NEEDED banner repeats until it is.
    """
    args = context.args or []
    verb = args[0].lower() if args else ""
    if verb in ("done", "dismiss"):
        if len(args) < 2:
            await update.message.reply_text(f"Usage: /decisions {verb} TICKER")
            return
        extra = [f"--{verb}", args[1]]
    else:
        extra = ["--all"] if verb in ("all", "--all") else []
    output = _run_cli("decisions", *extra, timeout=30)
    await _send(update, output)


async def cmd_montrose_login(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    import asyncio

    from fundmgr.broker import montrose
    try:
        url = await asyncio.to_thread(montrose.start_login)
    except Exception as e:
        await update.message.reply_text(f"❌ Could not start the Montrose login: {e}")
        return
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Log in with BankID", url=url)]])
    await update.message.reply_text(
        "🔐 Montrose login\n\n"
        "1. Tap the button and log in with BankID on this phone.\n"
        "2. You'll land on a page that won't load (localhost:8765/callback). "
        "That's expected.\n"
        "3. Copy that page's full address and paste it here within 10 minutes.",
        reply_markup=keyboard,
    )


async def montrose_callback_handler(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    import asyncio

    from fundmgr.broker import montrose
    try:
        status = await asyncio.to_thread(montrose.complete_login, update.message.text or "")
        reply = (
            "✅ Logged in to Montrose.\n"
            f"Access token valid until: {status.get('access_expires_at') or 'not stated'}\n"
            f"Refresh token: {'yes' if status.get('refresh_token') else 'NO'}"
            + (f" (until {status['refresh_expires_at']})" if status.get("refresh_expires_at") else "")
            + "\n\nNext: /montrose_reconcile"
        )
    except Exception as e:
        reply = f"❌ Montrose login failed: {e}"
    # The code is single-use and already spent, but keep it out of chat history anyway.
    try:
        await update.message.delete()
    except Exception:
        pass
    await update.effective_chat.send_message(reply)


async def cmd_montrose_probe(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text("⏳ Reading Montrose (read-only tools)…")
    await _run_cli_bg(update, context, "montrose-probe", timeout=300)


async def cmd_montrose_reconcile(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text("⏳ Comparing Montrose with the ledger (read-only)…")
    await _run_cli_bg(update, context, "montrose-reconcile", timeout=300)


async def cmd_montrose_import(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text("⏳ Looking for Montrose rows the ledger doesn't have…")
    await _run_cli_bg(update, context, "montrose-import", "--notify", timeout=300)


async def montrose_import_callback(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """Book / Skip on a Montrose row. The CLI re-reads Montrose and re-runs the
    reconcile before writing, so a stale or repeated tap can't double a fill."""
    import asyncio

    query = update.callback_query
    await query.answer()
    m = re.fullmatch(r"mi:(book|skip):(\d+)", query.data or "")
    if not m:
        return
    action, broker_id = m.groups()
    await query.edit_message_reply_markup(reply_markup=None)
    ok, output = await asyncio.to_thread(_run_cli_ok, "montrose-import", f"--{action}", broker_id,
                                         timeout=120)
    original = query.message.text if query.message else ""
    result = output if ok else f"❌ Nothing written.\n{output}\n\n/montrose_import shows it again."
    await query.edit_message_text(f"{original}\n\n{result}"[:4000])


async def account_ticket_callback(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """Skip a suggested account trade, or make a held-back ticket anyway. Only
    the tapped row leaves the keyboard: one message carries a button per trade."""
    import asyncio

    query = update.callback_query
    await query.answer()
    m = re.fullmatch(r"at:(skip|make):([0-9a-f]{8})", query.data or "")
    if not m:
        return
    action, trade_id = m.groups()
    ok, output = await asyncio.to_thread(_run_cli_ok, "account-tickets", f"--{action}", trade_id,
                                         timeout=120)
    markup = query.message.reply_markup if query.message else None
    if ok and markup:
        rows = [row for row in markup.inline_keyboard
                if not any((b.callback_data or "").endswith(f":{trade_id}") for b in row)]
        await query.edit_message_reply_markup(
            reply_markup=InlineKeyboardMarkup(rows) if rows else None)
    if query.message:
        await query.message.reply_text(output if ok else f"❌ {output}"[:4000])


async def cmd_montrose_tickets(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text("⏳ Making Montrose tickets for the latest run…")
    await _run_cli_bg(update, context, "montrose-tickets", "--notify", timeout=300,
                      done_msg="🎫 Done — tickets are in the message above.")


async def cmd_montrose_ticket(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """/montrose_ticket TICKER buy|sell SHARES — one pre-filled order in Montrose."""
    args = context.args or []
    if (len(args) != 3 or args[1].lower() not in ("buy", "sell")
            or not re.fullmatch(r"[1-9][0-9]{0,6}", args[2])
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,15}", args[0])):
        await update.message.reply_text("Usage: /montrose_ticket TICKER buy|sell SHARES\n"
                                        "e.g. /montrose_ticket KCC.OL sell 36")
        return
    await update.message.reply_text("⏳ Making the Montrose ticket…")
    await _run_cli_bg(update, context, "montrose-ticket", args[0].upper(), args[1].lower(), args[2],
                      "--notify", timeout=120, done_msg="🎫 Done — the ticket is in the message above.")


async def cmd_help(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    await update.message.reply_text(
        "🤖 AI Fund Manager Bot\n\n"
        "/run — weekly decision run (fast, no news)\n"
        "/run_full — full run with FinBERT sentiment\n"
        "/fill TICKER SHARES PRICE FEE [side] [again] — record a fill\n"
        "         e.g. /fill VOLV-B.ST 12 291.50 2.91\n"
        "/status — current portfolio snapshot\n"
        "/report — performance vs OMXSPI\n"
        "/stops — check stop-loss alerts\n"
        "/universe — list all enabled tickers\n"
        "/reject_rates — malformed-sample & guardrail drop rates (Refine gate)\n"
        "/review [TICKER] — stop-loss review; no ticker = scan all breaches\n"
        "/reportcheck [TICKER] — read a holding's latest report against its thesis\n"
        "/target [TICKER] — take-profit review (SELL/TRIM/RAISE/HOLD)\n"
        "/decisions [all] — review verdicts still waiting on an order from you\n"
        "/decisions done TICKER — you placed it (dismiss TICKER: not acting on it)\n"
        "/deposit AMOUNT [note] — new money into the account (not profit)\n"
        "/withdraw AMOUNT [note] — money taken out (not a loss)\n"
        "/setcash AMOUNT — correct the cash balance (SEK); not for top-ups\n"
        "\n— Mirror portfolios (e.g. the KF Chokepoint sleeve) —\n"
        "/plist — list paper/mirror portfolios\n"
        "/ptarget SLUG — route fills + screenshots into that book (off to stop)\n"
        "/prun [SLUG] — re-decide a sleeve against what it holds now\n"
        "/pfill TICKER SHARES PRICE FEE [side] [again] — fill into the active book\n"
        "/pretag OLD [NEW] — fix a mis-tagged holding (e.g. ENR → ENR.DE)\n"
        "/psetcost TICKER AVGCOST — set SEK cost basis to match the broker\n"
        "/pstatus — snapshot of the active book\n"
        "/proof [SLUG] TICKER yes|no — answer the post-earnings proof question\n"
        "\n— Montrose connection —\n"
        "/montrose_login — log in with BankID, then paste the address you land on\n"
        "/montrose_probe — read holdings + transactions once; shows field names only\n"
        "/montrose_reconcile — Montrose vs ledger: shares, cash, trades (writes nothing)\n"
        "/montrose_import — Montrose rows the ledger lacks, each with Book / Skip\n"
        "/montrose_tickets — order tickets for the latest run (you approve in the app)\n"
        "/montrose_ticket TICKER buy|sell SHARES — one order ticket\n"
        "/help — this message\n\n"
        "📸 Send a screenshot of a Montrose confirmation to auto-record a fill\n"
        "   (into the active mirror book if one is set with /ptarget)."
    )


# ── Screenshot fill extraction ────────────────────────────────────────────────

_OCR_SYSTEM_PROMPT = """\
You are extracting trade fill details from OCR text of a Swedish broker order \
confirmation (Avanza-style). The account is in SEK (ISK), so all monetary TOTALS \
are SEK even when the stock trades in a foreign currency (e.g. DKK). OCR may have \
minor artifacts.

CRITICAL — currency rules:
- "Kurs" / "Avslutskurs" is the execution price in the STOCK'S NATIVE currency
  (e.g. DKK). DO NOT use it as the SEK amount.
- "Köpesumma" (buy) — or "Försäljningssumma" / "Likvid" (sell) — is the SEK value
  of the shares, EXCLUDING fees. This is the cost/proceeds basis.
- Fees are in SEK and there may be SEVERAL: sum ALL of "Prel. courtage" /
  "Courtage" and "Prel. växlingsavgift" / "Växlingsavgift" (FX fee).

Return ONLY a valid JSON object — no other text, no markdown fences:
{
  "isin": "12-char ISIN (e.g. DK0062498333) — most reliable identifier, or null",
  "company_name": "company name as shown",
  "side": "buy" or "sell",
  "shares": integer number of shares (Antal),
  "amount_sek": SEK value of the shares excl. fees (Köpesumma / sale proceeds),
  "fee_sek": TOTAL fees in SEK = courtage + växlingsavgift (sum every fee line),
  "native_price": execution price per share in native currency (Avslutskurs), or null,
  "native_currency": "DKK" / "SEK" / "EUR" / etc. for the Kurs, or null,
  "trade_date": "YYYY-MM-DD from Senaste avslut / Affärsdatum, or null",
  "confidence": float 0.0-1.0
}
Set any field to null if it cannot be reliably determined.\
"""


async def _extract_fill_from_ocr(ocr_text: str, model: str, api_key: str) -> str:
    """Call cheap text LLM to extract fill details from OCR text. Returns raw response string."""
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=api_key)
    resp = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": _OCR_SYSTEM_PROMPT},
            {"role": "user",   "content": f"OCR text from broker screenshot:\n\n{ocr_text}"},
        ],
        max_tokens=300,
    )
    return resp.choices[0].message.content or ""


def _parse_fill_json(raw: str) -> dict | None:
    """Extract and parse the JSON object from an LLM response string."""
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group())
    except json.JSONDecodeError:
        return None


def _ocr_image(buf: BytesIO) -> str:
    """Run pytesseract OCR on image bytes. Returns extracted text."""
    from PIL import Image, ImageEnhance
    import pytesseract

    img = Image.open(buf).convert("RGB")
    # Upscale small screenshots for better OCR accuracy
    if img.width < 1000:
        scale = 1000 / img.width
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    # Grayscale + contrast boost helps on dark broker UIs
    img = ImageEnhance.Contrast(img.convert("L")).enhance(2.0)
    return pytesseract.image_to_string(img, lang="swe+eng")


async def photo_handler(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """Handle photo messages — OCR locally, then extract fill details via cheap text LLM."""
    await update.message.reply_text("🔍 Reading screenshot…")

    # Download highest-resolution photo Telegram provides
    photo = update.message.photo[-1]
    tg_file = await context.bot.get_file(photo.file_id)
    buf = BytesIO()
    await tg_file.download_to_memory(buf)

    # Step 1: local OCR (free, no API)
    try:
        ocr_text = _ocr_image(buf)
    except ImportError:
        await update.message.reply_text(
            "❌ pytesseract / Pillow not installed.\n"
            "On the Pi run:\n"
            "  sudo apt install tesseract-ocr tesseract-ocr-swe\n"
            "  uv pip install pytesseract Pillow"
        )
        return
    except Exception as e:
        await update.message.reply_text(f"❌ OCR failed: {e}\nUse /fill manually.")
        return

    if not ocr_text.strip():
        await update.message.reply_text(
            "❌ OCR produced no text — screenshot may be too small or low contrast.\n"
            "Use /fill TICKER SHARES PRICE FEE manually."
        )
        return

    # Step 2: cheap text LLM for structured extraction
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        await update.message.reply_text("❌ OPENAI_API_KEY not set.")
        return

    model = os.getenv("FUND_OCR_MODEL", "gpt-4o-mini")
    try:
        raw = await _extract_fill_from_ocr(ocr_text, model, api_key)
    except Exception as e:
        await update.message.reply_text(f"❌ LLM extraction error: {e}\nUse /fill manually.")
        return
    data = _parse_fill_json(raw)
    if not data:
        await update.message.reply_text(
            "❌ Could not parse fill details from screenshot.\n"
            "Use /fill TICKER SHARES PRICE FEE manually."
        )
        return

    # Derive the SEK per-share price from the SEK amount (Köpesumma): the broker
    # settles in SEK, so cost basis is amount_sek / shares — NOT the native Kurs.
    try:
        sh = float(data.get("shares") or 0)
        amt = data.get("amount_sek")
        if amt is not None and sh > 0:
            data["price_sek"] = round(float(amt) / sh, 4)
    except (TypeError, ValueError):
        pass
    data.setdefault("price_sek", None)

    # ISIN → name fallback → Yahoo ticker lookup
    isin = (data.get("isin") or "").strip().upper()
    company_name = (data.get("company_name") or "").strip()
    ticker = None
    isin_status = ""

    if isin:
        isin_map = _get_isin_map()
        ticker = isin_map.get(isin)
        if ticker:
            isin_status = "✅ matched by ISIN"
        else:
            # Fallback: decision-aware name match
            ticker, match_source = _name_to_ticker(company_name)
            if ticker:
                isin_status = f"✅ {match_source}"
            else:
                isin_status = "⚠️ not found in universe"

    confidence = float(data.get("confidence") or 0.0)
    conf_bar   = "🟢" if confidence >= 0.85 else "🟡" if confidence >= 0.60 else "🔴"

    trade_date = (data.get("trade_date") or "").strip() or None

    lines = ["🧾 <b>Extracted from screenshot</b>\n"]
    lines.append(f"Company: {company_name or '?'}")
    if isin:
        lines.append(f"ISIN: <code>{isin}</code>  {isin_status}")
    lines.append(f"Ticker: <b>{ticker or '?'}</b>")
    lines.append(f"Side: <b>{(data.get('side') or '?').upper()}</b>")
    lines.append(f"Shares: <b>{data.get('shares') or '?'}</b>")
    price_line = f"Price: <b>{data.get('price_sek') or '?'} SEK/sh</b>"
    nc = (data.get("native_currency") or "").upper()
    if nc and nc != "SEK" and data.get("native_price"):
        price_line += f"  (Kurs {data.get('native_price')} {nc})"
    lines.append(price_line)
    if data.get("amount_sek"):
        lines.append(f"Amount: <b>{data.get('amount_sek')} SEK</b>")
    lines.append(f"Fee: <b>{data.get('fee_sek') or '?'} SEK</b>  (courtage + FX)")
    if trade_date:
        lines.append(f"Date: <b>{trade_date}</b>")
    lines.append(f"\n{conf_bar} Confidence: {confidence:.0%}")

    chat_id = update.effective_chat.id

    if not ticker:
        # Store pending fill without ticker — ask user to reply with it
        _pending_fills[chat_id] = {
            "ticker":     None,
            "side":       data.get("side", "buy"),
            "shares":     data.get("shares"),
            "price":      data.get("price_sek"),
            "fee":        data.get("fee_sek", 0),
            "trade_date": trade_date,
        }
        lines.append("\n📝 Reply with the ticker (e.g. <code>SEYE.ST</code>) to confirm.")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    # Store pending fill and show confirm / cancel buttons
    _pending_fills[chat_id] = {
        "ticker":     ticker,
        "side":       data.get("side", "buy"),
        "shares":     data.get("shares"),
        "price":      data.get("price_sek"),
        "fee":        data.get("fee_sek", 0),
        "trade_date": trade_date,
    }

    _book = _active_book.get(chat_id)
    lines.append(f"\n📋 Records into: <b>{_book_name(_book) or _book if _book else 'main fund'}</b>")

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=_offer_fill(chat_id, _pending_fills[chat_id]),
    )


def _offer_fill(chat_id: int, data: dict) -> "InlineKeyboardMarkup":
    """Confirm/Cancel buttons bound to this fill and the book named in its message."""
    import secrets

    token = secrets.token_hex(6)
    while len(_fill_offers) >= MAX_FILL_OFFERS:
        _fill_offers.pop(next(iter(_fill_offers)))
    _fill_offers[token] = {"chat_id": chat_id, "data": dict(data),
                           "book": _active_book.get(chat_id)}
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✓ Record fill", callback_data=f"fill_confirm:{token}"),
        InlineKeyboardButton("✗ Cancel",      callback_data=f"fill_cancel:{token}"),
    ]])


async def fill_callback(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """Handle confirm / cancel button presses from the photo fill flow."""
    query = update.callback_query
    await query.answer()
    chat_id = update.effective_chat.id

    action, _, token = (query.data or "").partition(":")
    offer = _fill_offers.pop(token, None) if token else None
    if offer is None or offer["chat_id"] != chat_id:
        await query.edit_message_text("This confirmation has expired — send the screenshot again.")
        return
    if _pending_fills.get(chat_id) == offer["data"]:
        _pending_fills.pop(chat_id, None)

    if action == "fill_cancel":
        await query.edit_message_text("Cancelled. Use /fill manually if needed.")
        return

    data = offer["data"]

    ticker     = data.get("ticker", "")
    side       = data.get("side", "buy")
    shares     = data.get("shares")
    price      = data.get("price")
    fee        = data.get("fee", 0)
    trade_date = data.get("trade_date")

    if not all([ticker, shares, price]):
        await query.edit_message_text(
            "❌ Missing required fields.\n"
            "Use /fill TICKER SHARES PRICE FEE manually."
        )
        return

    slug = offer["book"]
    if slug:
        cli_args = ["paper-fill", slug, ticker, str(shares), str(price), str(fee), "--side", side]
    else:
        cli_args = ["fill", ticker, str(shares), str(price), str(fee), "--side", side]
    if trade_date:
        cli_args += ["--date", trade_date]
    ok, output = _run_cli_ok(*cli_args, timeout=30)
    dest = f" → {_book_name(slug) or slug}" if slug else " → main fund"
    if ok:
        await query.edit_message_text(f"✅ Fill recorded{dest}!\n\n{output}")
    else:
        hint = ""
        if "duplicate" in output:
            cmd = "/pfill" if slug else "/fill"
            hint = (f"\n\nIf it really is a second fill: {cmd} {ticker} {shares} "
                    f"{price} {fee} {side} again")
        await query.edit_message_text(f"❌ Fill NOT recorded{dest}.\n\n{output}{hint}")


async def text_handler(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
    """Catch a plain ticker reply when a pending fill is waiting for one."""
    chat_id = update.effective_chat.id
    pending = _pending_fills.get(chat_id)
    if not pending or pending.get("ticker"):
        return  # not waiting for a ticker — ignore

    text = (update.message.text or "").strip().upper()
    # Basic ticker sanity check: letters, digits, dots, dashes
    if not re.match(r'^[A-Z0-9][A-Z0-9\-\.]{1,15}$', text):
        await update.message.reply_text("That doesn't look like a ticker. Try again (e.g. <code>SEYE.ST</code>).", parse_mode="HTML")
        return

    pending["ticker"] = text
    _pending_fills[chat_id] = pending

    data = pending
    lines = ["🧾 <b>Confirm fill</b>\n"]
    lines.append(f"Ticker: <b>{text}</b>")
    lines.append(f"Side: <b>{data['side'].upper()}</b>")
    lines.append(f"Shares: <b>{data['shares']}</b>")
    lines.append(f"Price: <b>{data['price']} SEK</b>")
    lines.append(f"Fee: <b>{data['fee']} SEK</b>")
    if data.get("trade_date"):
        lines.append(f"Date: <b>{data['trade_date']}</b>")
    _book = _active_book.get(chat_id)
    lines.append(f"\n📋 Records into: <b>{_book_name(_book) or _book if _book else 'main fund'}</b>")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML",
                                    reply_markup=_offer_fill(chat_id, pending))


# ── Entry point ───────────────────────────────────────────────────────────────

def _formatted_command(commands: dict):
    """Run a command that arrived as formatted text rather than as a command.

    A command pasted from a message that showed it as `code` keeps its
    formatting, and Telegram then sends it without the bot_command marker — so
    no CommandHandler matched and /montrose_ticket fell through to the plain
    text handler and did nothing at all. Same command, same arguments; the
    chat gate in group -1 has already run.
    """
    async def handler(update: "Update", context: "ContextTypes.DEFAULT_TYPE") -> None:
        parts = (update.message.text or "").split()
        name = parts[0].lstrip("/").split("@", 1)[0].lower()
        fn = commands.get(name)
        if fn is None:
            await update.message.reply_text(f"Unknown command /{name} — /help lists them.")
            return
        context.args = parts[1:]
        await fn(update, context)
    return handler


def main() -> None:
    if not _TELEGRAM_AVAILABLE:
        log.error("python-telegram-bot not installed. Run: uv pip install python-telegram-bot")
        sys.exit(1)

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        log.error("TELEGRAM_BOT_TOKEN not set in .env")
        sys.exit(1)

    allowed = allowed_chat_ids()
    if not allowed:
        log.error("TELEGRAM_CHAT_ID not set in .env — refusing to start an unrestricted bot")
        sys.exit(1)

    log.info("Starting AI Fund Manager bot…")

    app = Application.builder().token(token).build()

    # Group -1 runs before every handler below; raising ApplicationHandlerStop
    # there drops the update, so no command, photo or button escapes the check.
    app.add_handler(TypeHandler(Update, _make_gate(allowed)), group=-1)

    commands = {
        "run": cmd_run,
        "run_full": cmd_run_full,
        "fill": cmd_fill,
        "status": cmd_status,
        "report": cmd_report,
        "stops": cmd_stops,
        "universe": cmd_universe,
        "reject_rates": cmd_reject_rates,
        "review": cmd_review,
        "reportcheck": cmd_reportcheck,
        "target": cmd_target,
        "decisions": cmd_decisions,
        "setcash": cmd_setcash,
        "deposit": cmd_deposit,
        "withdraw": cmd_withdraw,
        "plist": cmd_plist,
        "ptarget": cmd_ptarget,
        "prun": cmd_prun,
        "pfill": cmd_pfill,
        "pretag": cmd_pretag,
        "psetcost": cmd_psetcost,
        "pstatus": cmd_pstatus,
        "proof": cmd_proof,
        "montrose_login": cmd_montrose_login,
        "montrose_probe": cmd_montrose_probe,
        "montrose_reconcile": cmd_montrose_reconcile,
        "montrose_import": cmd_montrose_import,
        "montrose_tickets": cmd_montrose_tickets,
        "montrose_ticket": cmd_montrose_ticket,
        "help": cmd_help,
        "start": cmd_help,
    }
    for name, fn in commands.items():
        app.add_handler(CommandHandler(name, fn))

    # Screenshot fill extraction
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_handler(CallbackQueryHandler(fill_callback, pattern="^fill_"))
    app.add_handler(CallbackQueryHandler(montrose_import_callback, pattern=r"^mi:(book|skip):\d+$"))
    app.add_handler(CallbackQueryHandler(account_ticket_callback,
                                         pattern=r"^at:(skip|make):[0-9a-f]{8}$"))
    # Before text_handler: within a group only the first matching handler runs.
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.Regex(r"(localhost|127\.0\.0\.1):8765/callback"),
        montrose_callback_handler,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.Regex(r"^\s*/[A-Za-z_]+"),
        _formatted_command(commands),
    ))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    log.info("Bot polling… (Ctrl+C to stop)")
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
