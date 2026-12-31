from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fundmgr.state.models import DecisionOutcome, Learning, NavPoint, Position, RecommendationLog, Transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
    ticker      TEXT PRIMARY KEY,
    shares      REAL NOT NULL DEFAULT 0,
    avg_cost_sek REAL NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cash (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    balance_sek REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    side        TEXT NOT NULL,
    shares      REAL NOT NULL,
    price_sek   REAL NOT NULL,
    fee_sek     REAL NOT NULL,
    source      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recommendations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL UNIQUE,
    timestamp       TEXT NOT NULL,
    prompt_snapshot TEXT NOT NULL,
    llm_response    TEXT NOT NULL,
    guardrail_log   TEXT NOT NULL,
    actions_json    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nav_history (
    date                TEXT PRIMARY KEY,
    portfolio_nav_sek   REAL NOT NULL,
    benchmark_value     REAL NOT NULL,
    cash_sek            REAL NOT NULL
);

-- The report-reaction experiment: one row per report that moved a stock, with
-- the model's verdict on whether the move was justified and the abnormal
-- returns that followed. Research data, not book state — reset keeps it.
CREATE TABLE IF NOT EXISTS report_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker              TEXT NOT NULL,
    report_date         TEXT NOT NULL,
    event_date          TEXT NOT NULL,       -- close the reaction is measured to; entry point
    reaction_pct        REAL NOT NULL,
    abnormal_pct        REAL NOT NULL,       -- reaction minus the benchmark's
    volume_ratio        REAL,
    source              TEXT NOT NULL,       -- calendar | news
    eps_estimate        REAL,                -- consensus EPS, where Yahoo carries it
    eps_reported        REAL,
    eps_surprise_pct    REAL,
    verdict             TEXT,                -- overreaction | justified | unclear | NULL
    confidence          REAL,
    what_changed        TEXT,
    temporary_factors   TEXT,
    structural_factors  TEXT,
    expectations        TEXT,
    quotes_json         TEXT,
    n_sources           INTEGER,
    judge_model         TEXT,
    judged_at           TEXT,
    fwd_5               REAL,
    fwd_20              REAL,
    fwd_28              REAL,
    matured_at          TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (ticker, report_date)
);

-- Money in (+) and out (-) of the book that is not a trade. Returns are
-- measured with these taken out, so a deposit never reads as profit. A flow
-- belongs to the NAV point of its date: that point already includes it.
CREATE TABLE IF NOT EXISTS cash_flows (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    amount_sek  REAL NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

-- One row per held name's report (engine/earnings_watch.py): the heads-up the
-- evening before, then the thesis verdict read off the report's coverage.
-- Kept after the verdict so it can be scored against what the stock did next.
CREATE TABLE IF NOT EXISTS earnings_checks (
    ticker          TEXT NOT NULL,
    report_date     TEXT NOT NULL,
    found_by        TEXT NOT NULL,          -- calendar | headline
    heads_up_at     TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    verdict         TEXT,                   -- held | broken | unclear; NULL = not final
    confidence      REAL,
    detail          TEXT,                   -- JSON: what changed, impact, quotes, model
    price_at_check  REAL,
    checked_at      TEXT,
    PRIMARY KEY (ticker, report_date)
);

-- One row per Montrose transaction the owner has decided on (booked or
-- skipped), keyed by Montrose's own id: the same broker row can never be
-- offered or booked twice. A booked fill points at its ledger transaction, so
-- undoing that fill reopens the row.
CREATE TABLE IF NOT EXISTS broker_imports (
    broker_id      INTEGER PRIMARY KEY,
    category       TEXT NOT NULL,
    trade_date     TEXT NOT NULL,
    status         TEXT NOT NULL,          -- booked | skipped
    amount_sek     REAL,
    ledger_txn_id  INTEGER,
    detail         TEXT NOT NULL DEFAULT '',
    decided_at     TEXT NOT NULL
);

-- Tracks the outcome of each LLM action recommendation once enough time has passed.
-- Populated retrospectively (e.g. 4 weeks after the decision).
CREATE TABLE IF NOT EXISTS decision_outcomes (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              TEXT NOT NULL,
    ticker              TEXT NOT NULL,
    action              TEXT NOT NULL,       -- buy | sell | hold
    confidence          REAL,
    price_at_decision   REAL,
    price_at_evaluation REAL,
    benchmark_return_pct REAL,              -- benchmark return over same window
    position_return_pct REAL,               -- stock return over same window
    outperformed        INTEGER,            -- 1=yes, 0=no, NULL=not yet evaluated
    evaluation_date     TEXT,
    thesis              TEXT,               -- LLM's stated thesis at time of decision
    source              TEXT,               -- NULL/'run' | 'stop_review' | 'target_review' | 'report_review'
    decision_date       TEXT,               -- set for review rows; run rows read it off the recommendation
    -- Did the reasoning hold, independently of whether the price obliged?
    thesis_verdict      TEXT,               -- held | broke | unresolved | NULL=not checked
    thesis_evidence     TEXT,               -- what the verdict was read off
    -- Horizon this outcome was actually scored over. Per-fund and changeable,
    -- so a row measured at 28 days must not be silently compared with one
    -- measured at 90.
    horizon_days        INTEGER,
    UNIQUE(run_id, ticker)
);

-- Distilled lessons fed back into future prompts.
-- Can be rule-generated (calibration stats) or LLM-generated summaries.
CREATE TABLE IF NOT EXISTS learnings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    category    TEXT NOT NULL,   -- calibration | qualitative
    body        TEXT NOT NULL,   -- plain-text lesson (injected into future prompts)
    run_ids     TEXT,            -- JSON list of run_ids this learning derives from
    is_active   INTEGER NOT NULL DEFAULT 1,
    superseded_by INTEGER REFERENCES learnings(id)
);

-- Daily OHLCV cache so we don't re-fetch on every run.
CREATE TABLE IF NOT EXISTS price_cache (
    ticker      TEXT NOT NULL,
    date        TEXT NOT NULL,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL NOT NULL,
    volume      REAL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (ticker, date)
);

-- Benchmark (^OMXSPI) daily close cache.
CREATE TABLE IF NOT EXISTS benchmark_cache (
    date        TEXT PRIMARY KEY,
    close       REAL NOT NULL,
    fetched_at  TEXT NOT NULL
);

-- Weekly fundamentals cache (valuation, growth, quality from yfinance .info).
-- Refreshed at most once per ttl_days to keep runs fast.
CREATE TABLE IF NOT EXISTS fundamentals_cache (
    ticker      TEXT PRIMARY KEY,
    data_json   TEXT NOT NULL,
    fetched_at  TEXT NOT NULL
);

-- Per-position stop-loss and take-profit levels, persisted independently of run history.
-- Set when a buy is approved; cleared on full exit.
CREATE TABLE IF NOT EXISTS position_stops (
    ticker          TEXT PRIMARY KEY,
    stop_pct        REAL,
    take_profit_pct REAL,
    set_at          TEXT NOT NULL
);

-- Per-ticker news sentiment cache.
CREATE TABLE IF NOT EXISTS news_cache (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker          TEXT NOT NULL,
    headline        TEXT NOT NULL,
    summary         TEXT,
    source_url      TEXT,
    published_at    TEXT,
    sentiment_label TEXT,   -- positive | negative | neutral
    sentiment_score REAL,
    fetched_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_ticker ON news_cache (ticker, fetched_at);

-- Tracks news-triggered early runs to prevent duplicate alerts.
CREATE TABLE IF NOT EXISTS news_triggers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    triggered_at    TEXT NOT NULL,
    ticker          TEXT NOT NULL,
    headline        TEXT NOT NULL,
    sentiment_label TEXT NOT NULL,
    sentiment_score REAL NOT NULL,
    article_hash    TEXT NOT NULL UNIQUE  -- SHA1(ticker+headline) — deduplicates across polls
);
CREATE INDEX IF NOT EXISTS idx_triggers_ticker ON news_triggers (ticker, triggered_at);
CREATE TABLE IF NOT EXISTS daily_price_alerts (
    ticker      TEXT NOT NULL,
    alert_date  TEXT NOT NULL,
    PRIMARY KEY (ticker, alert_date)
);

-- One row per ticker per day per alert kind ('stop', 'target'). Separate from
-- daily_price_alerts because that table's primary key is (ticker, alert_date),
-- which cannot hold two kinds for the same ticker on the same day — a stop
-- alert would silently suppress that day's target alert, and vice versa.
CREATE TABLE IF NOT EXISTS position_alerts (
    ticker      TEXT NOT NULL,
    alert_date  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    PRIMARY KEY (ticker, alert_date, kind)
);

-- Single-position review verdicts (stop breach / take-profit hit), kept in full.
-- decision_outcomes records these too, but only as an action + thesis string for
-- scoring: it cannot say how much to sell, where the target moved to, or whether
-- the human has acted yet. Without that the dashboard had no way to show a
-- verdict at all, and a TRIM that reached Telegram and nowhere else was invisible
-- the moment the notification was swiped away.
CREATE TABLE IF NOT EXISTS position_reviews (
    review_id       TEXT PRIMARY KEY,   -- {date}-{source}-{TICKER}: one per name per day
    ticker          TEXT NOT NULL,
    source          TEXT NOT NULL,      -- stop_review | target_review | report_review
    verdict         TEXT NOT NULL,      -- exit | sell | trim | raise | hold | add
    confidence      REAL,
    trim_pct        REAL,               -- % of the position the verdict says to sell
    votes_json      TEXT,               -- {"trim": 3} — the consensus behind it
    n_samples       INTEGER,
    old_target_pct  REAL,               -- take-profit level in force when it fired
    new_target_pct  REAL,               -- level the review proposed
    applied_target_pct REAL,            -- level actually written back (NULL = none was)
    price_at_review REAL,               -- native currency, as decision_outcomes stores it
    what_changed    TEXT,
    rationale       TEXT,
    created_at      TEXT NOT NULL,
    -- open      = needs a trade from the human, still outstanding
    -- done      = the human said they acted on it
    -- dismissed = the human said they will not
    -- noted     = nothing to execute (RAISE/HOLD); kept for the record only
    -- superseded= a later review of the same name replaced it
    status          TEXT NOT NULL DEFAULT 'open',
    resolved_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_position_reviews_open
    ON position_reviews (status, created_at);

-- Small key-value store for fund-level flags (e.g. one-shot reminders).
CREATE TABLE IF NOT EXISTS app_meta (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);
"""


# Regime bucket for runs whose snapshot predates the key being asked about —
# distinct from None, which means the run carried none of whatever it is.
NOT_RECORDED = "(not recorded)"


# Verdicts that only a human can carry out — the review engine never trades.
# RAISE and HOLD change the plan without asking anything of anyone.
ACTIONABLE_VERDICTS = frozenset({"exit", "sell", "trim", "add"})


def review_run_id(ticker: str, source: str, date: str) -> str:
    """The id a review is filed under — the same key in decision_outcomes and
    position_reviews, so the record and the score refer to one another.

    The day is the unit: re-reviewing a name on the same day overwrites, rather
    than stacking a second verdict on top of the first.
    """
    return f"{date}-{source}-{ticker.upper()}"


HIGH_CONVICTION = 0.75
MEDIUM_CONVICTION = 0.55


class Store:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._init_db()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA)
        # Migrations: add columns to existing tables that predate schema changes
        for stmt in [
            "ALTER TABLE position_stops ADD COLUMN take_profit_pct REAL",
            "ALTER TABLE recommendations ADD COLUMN score REAL",
            "ALTER TABLE recommendations ADD COLUMN sampling_log TEXT",
            "ALTER TABLE transactions ADD COLUMN currency TEXT",
            "ALTER TABLE news_cache ADD COLUMN summary TEXT",
            # Review-sourced decisions (stop / take-profit) live in
            # decision_outcomes alongside run decisions, but carry their own date
            # instead of borrowing a recommendations row — writing to that table
            # would put a single-ticker review into the dashboard's "Last
            # Decision", the run counter, and the optimizer's training set.
            "ALTER TABLE decision_outcomes ADD COLUMN source TEXT",
            "ALTER TABLE decision_outcomes ADD COLUMN decision_date TEXT",
            # Thesis verification: whether the claim made at entry came true, which
            # is checkable in weeks and far denser than a 28-day price move.
            "ALTER TABLE decision_outcomes ADD COLUMN thesis_verdict TEXT",
            "ALTER TABLE decision_outcomes ADD COLUMN thesis_evidence TEXT",
            "ALTER TABLE decision_outcomes ADD COLUMN horizon_days INTEGER",
            # A decision the operator looked at and chose not to act on. Kept
            # rather than deleted: it is still a call the model made, it is still
            # scored 28 days later, and that scoring is the only way to find out
            # whether declining it was right.
            "ALTER TABLE recommendations ADD COLUMN dismissed_at TEXT",
            "ALTER TABLE recommendations ADD COLUMN dismissed_reason TEXT",
        ]:
            with self._conn() as conn:
                try:
                    conn.execute(stmt)
                except Exception:
                    pass  # column already exists

    # ── Cash ──────────────────────────────────────────────────────────────────

    def get_cash(self) -> float:
        with self._conn() as conn:
            row = conn.execute("SELECT balance_sek FROM cash WHERE id = 1").fetchone()
            return float(row["balance_sek"]) if row else 0.0

    def set_cash(self, balance_sek: float) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO cash (id, balance_sek) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET balance_sek = excluded.balance_sek",
                (balance_sek,),
            )

    def adjust_cash(self, delta_sek: float) -> float:
        # One locked read-modify-write: read and write on two connections let a
        # fill committed in between (the 30-minute import) be overwritten.
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT balance_sek FROM cash WHERE id = 1").fetchone()
            new_balance = (float(row["balance_sek"]) if row else 0.0) + delta_sek
            conn.execute(
                "INSERT INTO cash (id, balance_sek) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET balance_sek = excluded.balance_sek",
                (new_balance,),
            )
        return new_balance

    # ── Report-reaction experiment ────────────────────────────────────────────

    # Two logged reactions of one ticker this close are one report seen from
    # overlapping two-session windows, not two reports.
    REPORT_EVENT_GAP_DAYS = 4

    def add_report_event(self, event: dict) -> int | None:
        """Log a report reaction once. Returns its id, or None if already logged."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM report_events WHERE ticker = ? "
                "AND ABS(julianday(event_date) - julianday(?)) <= ?",
                (event["ticker"], event["event_date"], self.REPORT_EVENT_GAP_DAYS),
            ).fetchone():
                return None
            cur = conn.execute(
                "INSERT OR IGNORE INTO report_events (ticker, report_date, event_date, "
                "reaction_pct, abnormal_pct, volume_ratio, source, eps_estimate, "
                "eps_reported, eps_surprise_pct, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event["ticker"], event["report_date"], event["event_date"],
                 event["reaction_pct"], event["abnormal_pct"], event.get("volume_ratio"),
                 event["source"], event.get("eps_estimate"), event.get("eps_reported"),
                 event.get("eps_surprise_pct"), datetime.utcnow().isoformat()),
            )
            return cur.lastrowid if cur.rowcount else None

    def get_report_events(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM report_events ORDER BY event_date, ticker"
            ).fetchall()
        return [dict(r) for r in rows]

    def set_report_verdict(self, event_id: int, verdict: dict) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE report_events SET verdict = ?, confidence = ?, what_changed = ?, "
                "temporary_factors = ?, structural_factors = ?, expectations = ?, "
                "quotes_json = ?, n_sources = ?, judge_model = ?, judged_at = ? WHERE id = ?",
                (verdict["verdict"], verdict.get("confidence"), verdict.get("what_changed", ""),
                 verdict.get("temporary_factors", ""), verdict.get("structural_factors", ""),
                 verdict.get("expectations", ""), json.dumps(verdict.get("quotes", [])),
                 verdict.get("n_sources", 0), verdict.get("judge_model", ""),
                 datetime.utcnow().isoformat(), event_id),
            )

    def set_report_forward(self, event_id: int, fwd: dict[int, float | None]) -> None:
        matured = datetime.utcnow().isoformat() if fwd.get(28) is not None else None
        with self._conn() as conn:
            conn.execute(
                "UPDATE report_events SET fwd_5 = COALESCE(?, fwd_5), "
                "fwd_20 = COALESCE(?, fwd_20), fwd_28 = COALESCE(?, fwd_28), "
                "matured_at = COALESCE(?, matured_at) WHERE id = ?",
                (fwd.get(5), fwd.get(20), fwd.get(28), matured, event_id),
            )

    def count_report_verdicts_on(self, day: str) -> int:
        """Verdicts actually paid for on `day` (UTC) — what the daily cap counts."""
        with self._conn() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM report_events WHERE judge_model != '' "
                "AND substr(judged_at, 1, 10) = ?",
                (day,),
            ).fetchone()[0]

    # ── Deposits and withdrawals ──────────────────────────────────────────────

    def record_cash_flow(
        self,
        amount_sek: float,
        flow_date: str | None = None,
        note: str = "",
        adjust_cash: bool = True,
    ) -> float:
        """Record money moving in (+) or out (-) of the book. Returns the cash balance.

        With `adjust_cash` (the normal case) the cash balance moves with it and
        today's NAV point, if one is already written, gains the same amount — so
        the point on the flow's date includes the flow, which is the convention
        returns are computed against, whichever job writes the next point.

        `adjust_cash=False` is for recording a top-up after the fact, when cash
        was already corrected with set-cash: only the ledger row is written, and
        `flow_date` must name the first NAV date that already shows the money.
        """
        with self._conn() as conn:
            # Locked before the balance is read: the read used to run outside
            # the implicit transaction, so a fill booked in between was lost
            # when the deposit wrote back its stale balance plus the amount.
            conn.execute("BEGIN IMMEDIATE")
            return self._record_cash_flow(conn, amount_sek, flow_date, note, adjust_cash)

    @staticmethod
    def _record_cash_flow(conn: sqlite3.Connection, amount_sek: float, flow_date: str | None,
                          note: str, adjust_cash: bool) -> float:
        if not math.isfinite(amount_sek) or amount_sek == 0:
            raise ValueError(f"cash flow must be a non-zero amount, got {amount_sek!r}")
        today = datetime.utcnow().strftime("%Y-%m-%d")
        date = flow_date or today
        datetime.strptime(date, "%Y-%m-%d")
        if adjust_cash and date != today:
            raise ValueError("a flow that moves cash is dated today; use adjust_cash=False to backfill")
        row = conn.execute("SELECT balance_sek FROM cash WHERE id = 1").fetchone()
        cash = float(row["balance_sek"]) if row else 0.0
        if adjust_cash:
            if cash + amount_sek < 0:
                raise ValueError(
                    f"withdrawal of {-amount_sek:,.2f} exceeds cash of {cash:,.2f}"
                )
            cash += amount_sek
            conn.execute(
                "INSERT INTO cash (id, balance_sek) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET balance_sek = excluded.balance_sek",
                (cash,),
            )
            conn.execute(
                "UPDATE nav_history SET portfolio_nav_sek = portfolio_nav_sek + ?, "
                "cash_sek = cash_sek + ? WHERE date = ?",
                (amount_sek, amount_sek, date),
            )
        conn.execute(
            "INSERT INTO cash_flows (date, amount_sek, note, created_at) VALUES (?, ?, ?, ?)",
            (date, amount_sek, note, datetime.utcnow().isoformat()),
        )
        return cash

    # ── Broker imports (Montrose phase 2) ─────────────────────────────────────

    def get_broker_imports(self) -> dict[int, dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM broker_imports").fetchall()
        return {int(r["broker_id"]): dict(r) for r in rows}

    @staticmethod
    def _claim_broker_row(conn: sqlite3.Connection, broker_id: int, category: str,
                          trade_date: str, status: str, amount_sek: float | None,
                          detail: str, ledger_txn_id: int | None = None) -> None:
        if conn.execute("SELECT 1 FROM broker_imports WHERE broker_id = ?", (broker_id,)).fetchone():
            raise ValueError(f"Montrose transaction {broker_id} was already decided")
        conn.execute(
            "INSERT INTO broker_imports (broker_id, category, trade_date, status, amount_sek, "
            "ledger_txn_id, detail, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (broker_id, category, trade_date, status, amount_sek, ledger_txn_id, detail,
             datetime.utcnow().isoformat()),
        )

    def book_broker_fill(self, broker_id: int, txn: Transaction, category: str,
                         trade_date: str, amount_sek: float, detail: str = "") -> int:
        """Book a broker trade as a ledger fill, once. Same checks as apply_fill."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._claim_broker_row(conn, broker_id, category, trade_date, "booked",
                                   amount_sek, detail)
            txn_id = self._apply_fill(conn, txn)
            conn.execute("UPDATE broker_imports SET ledger_txn_id = ? WHERE broker_id = ?",
                         (txn_id, broker_id))
        return txn_id

    def book_broker_cash(self, broker_id: int, category: str, trade_date: str,
                         amount_sek: float, detail: str = "", flow: bool = False) -> float:
        """Book a broker cash row once. A deposit/withdrawal (`flow`) is a cash
        flow dated today — the day the ledger's cash moves; anything else
        (dividend, tax, interest) is return and only moves cash."""
        if not math.isfinite(amount_sek) or amount_sek == 0:
            raise ValueError(f"broker cash row must be a non-zero amount, got {amount_sek!r}")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._claim_broker_row(conn, broker_id, category, trade_date, "booked",
                                   amount_sek, detail)
            if flow:
                cash = self._record_cash_flow(conn, amount_sek, None, detail, True)
            else:
                row = conn.execute("SELECT balance_sek FROM cash WHERE id = 1").fetchone()
                if row is None:
                    raise ValueError("Portfolio must be initialised before booking cash")
                cash = float(row["balance_sek"]) + amount_sek
                if cash < 0:
                    raise ValueError(f"{category} of {amount_sek:,.2f} would take cash below zero")
                conn.execute("UPDATE cash SET balance_sek = ? WHERE id = 1", (cash,))
        return cash

    def skip_broker_row(self, broker_id: int, category: str, trade_date: str,
                        amount_sek: float | None, detail: str = "") -> None:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._claim_broker_row(conn, broker_id, category, trade_date, "skipped",
                                   amount_sek, detail)

    def unskip_broker_row(self, broker_id: int) -> bool:
        """Take back a skip, so the row is offered again. A booked row stays."""
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM broker_imports WHERE broker_id = ? "
                               "AND status = 'skipped'", (broker_id,))
            return cur.rowcount > 0

    def get_cash_flows(self) -> list[dict]:
        """Every deposit (+) and withdrawal (-), oldest first."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT date, amount_sek, note, created_at FROM cash_flows ORDER BY date, id"
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Earnings checks (engine/earnings_watch.py) ────────────────────────────

    def get_earnings_check(self, ticker: str, report_date: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM earnings_checks WHERE ticker = ? AND report_date = ?",
                               (ticker, report_date)).fetchone()
        return dict(row) if row else None

    def get_earnings_checks(self, open_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM earnings_checks"
        if open_only:
            sql += " WHERE verdict IS NULL"
        with self._conn() as conn:
            rows = conn.execute(sql + " ORDER BY report_date, ticker").fetchall()
        return [dict(r) for r in rows]

    def upsert_earnings_check(self, ticker: str, report_date: str, **fields) -> None:
        """Create the row if new (found_by required then), then set `fields`."""
        allowed = {"found_by", "heads_up_at", "attempts", "verdict", "confidence", "detail",
                   "price_at_check", "checked_at"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown earnings_checks fields: {sorted(bad)}")
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO earnings_checks (ticker, report_date, found_by) VALUES (?, ?, ?)",
                (ticker, report_date, fields.get("found_by", "calendar")))
            if fields:
                cols = ", ".join(f"{k} = ?" for k in fields)
                conn.execute(f"UPDATE earnings_checks SET {cols} WHERE ticker = ? AND report_date = ?",
                             (*fields.values(), ticker, report_date))

    def get_position_theses(self, ticker: str) -> dict:
        """The reason a held name is held: its latest buy thesis and, if newer,
        its latest hold rationale — each with the date it was written."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT o.action, o.thesis, COALESCE(o.decision_date, substr(r.timestamp, 1, 10)) AS d "
                "FROM decision_outcomes o LEFT JOIN recommendations r ON r.run_id = o.run_id "
                "WHERE o.ticker = ? AND o.action IN ('buy', 'hold') "
                "AND o.thesis IS NOT NULL AND trim(o.thesis) != '' "
                "ORDER BY d DESC, o.id DESC", (ticker,)).fetchall()
        out: dict = {}
        for r in rows:
            out.setdefault(r["action"], {"date": r["d"], "thesis": r["thesis"]})
        if "hold" in out and "buy" in out and (out["hold"]["date"] or "") <= (out["buy"]["date"] or ""):
            out.pop("hold")
        return out

    # ── Meta flags ────────────────────────────────────────────────────────────

    def get_meta(self, key: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO app_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delete_meta(self, key: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM app_meta WHERE key = ?", (key,))

    def list_meta(self, prefix: str) -> dict[str, str]:
        """Every flag whose key starts with `prefix`, keyed by the rest of it."""
        with self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM app_meta WHERE substr(key, 1, ?) = ?",
                                (len(prefix), prefix)).fetchall()
        return {r["key"][len(prefix):]: r["value"] for r in rows}

    def count_recommendations(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) AS n FROM recommendations").fetchone()["n"]

    # ── Positions ─────────────────────────────────────────────────────────────

    def get_positions(self) -> list[Position]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT ticker, shares, avg_cost_sek, updated_at FROM positions WHERE shares > 0"
            ).fetchall()
        return [
            Position(
                ticker=r["ticker"],
                shares=r["shares"],
                avg_cost_sek=r["avg_cost_sek"],
                updated_at=datetime.fromisoformat(r["updated_at"]),
            )
            for r in rows
        ]

    def upsert_position(self, ticker: str, shares: float, avg_cost_sek: float) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO positions (ticker, shares, avg_cost_sek, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(ticker) DO UPDATE SET "
                "shares = excluded.shares, avg_cost_sek = excluded.avg_cost_sek, updated_at = excluded.updated_at",
                (ticker, shares, avg_cost_sek, datetime.utcnow().isoformat()),
            )

    def apply_fill(self, txn: Transaction) -> None:
        """Apply a fill to positions and cash atomically.

        Prices/fees are recorded in SEK — the broker (ISK) settles in SEK and
        fills are entered in SEK (OCR reads Köpesumma/Totalt belopp). The
        currency tag is metadata only; no conversion happens here.
        """
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._apply_fill(conn, txn)

    @staticmethod
    def _apply_fill(conn: sqlite3.Connection, txn: Transaction) -> int:
        """apply_fill inside a caller's transaction. Returns the transaction id."""
        if txn.side not in ("buy", "sell") or not txn.ticker.strip():
            raise ValueError("Fill requires a ticker and a buy/sell side")
        if (not all(math.isfinite(v) for v in (txn.shares, txn.price_sek, txn.fee_sek))
                or txn.shares <= 0 or txn.price_sek <= 0 or txn.fee_sek < 0
                or not math.isfinite(txn.gross_sek + txn.fee_sek)):
            raise ValueError("Fill requires finite positive shares and price, and a nonnegative fee")
        cash = conn.execute("SELECT balance_sek FROM cash WHERE id = 1").fetchone()
        if cash is None:
            raise ValueError("Portfolio must be initialised before recording fills")
        held = conn.execute("SELECT shares FROM positions WHERE ticker = ?", (txn.ticker,)).fetchone()
        if txn.side == "sell" and (held is None or txn.shares > held["shares"]):
            raise ValueError("Cannot sell more shares than the portfolio holds")
        if txn.side == "buy" and txn.gross_sek + txn.fee_sek > cash["balance_sek"]:
            raise ValueError("Insufficient cash for this fill including fees")
        # Record the transaction (price/fee native, plus its currency)
        cur = conn.execute(
            "INSERT INTO transactions (timestamp, ticker, side, shares, price_sek, fee_sek, source, currency) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                txn.timestamp.isoformat(),
                txn.ticker,
                txn.side,
                txn.shares,
                txn.price_sek,
                txn.fee_sek,
                txn.source,
                txn.currency,
            ),
        )

        # Update position
        row = conn.execute(
            "SELECT shares, avg_cost_sek FROM positions WHERE ticker = ?", (txn.ticker,)
        ).fetchone()

        if txn.side == "buy":
            cur_shares = float(row["shares"]) if row else 0.0
            cur_cost = float(row["avg_cost_sek"]) if row else 0.0
            new_shares = cur_shares + txn.shares
            # Weighted average cost basis
            new_avg = (cur_shares * cur_cost + txn.shares * txn.price_sek) / new_shares
            conn.execute(
                "INSERT INTO positions (ticker, shares, avg_cost_sek, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(ticker) DO UPDATE SET "
                "shares = excluded.shares, avg_cost_sek = excluded.avg_cost_sek, updated_at = excluded.updated_at",
                (txn.ticker, new_shares, new_avg, txn.timestamp.isoformat()),
            )
            # Deduct from cash
            conn.execute(
                "UPDATE cash SET balance_sek = balance_sek - ? WHERE id = 1",
                (txn.gross_sek + txn.fee_sek,),
            )
        else:  # sell
            cur_shares = float(row["shares"]) if row else 0.0
            new_shares = max(0.0, cur_shares - txn.shares)
            # Fractional fills left 1e-13 of PLT.OL behind, and check-stops
            # then sold that dust every 15 minutes at the 1 SEK minimum fee.
            if new_shares < 1e-9:
                new_shares = 0.0
            conn.execute(
                "UPDATE positions SET shares = ?, updated_at = ? WHERE ticker = ?",
                (new_shares, txn.timestamp.isoformat(), txn.ticker),
            )
            # Add proceeds to cash (minus fee)
            conn.execute(
                "UPDATE cash SET balance_sek = balance_sek + ? WHERE id = 1",
                (txn.gross_sek - txn.fee_sek,),
            )
        return int(cur.lastrowid)

    # ── Transactions ──────────────────────────────────────────────────────────

    @staticmethod
    def _txn_from_row(r: sqlite3.Row) -> Transaction:
        return Transaction(
            id=r["id"],
            timestamp=datetime.fromisoformat(r["timestamp"]),
            ticker=r["ticker"],
            side=r["side"],
            shares=r["shares"],
            price_sek=r["price_sek"],
            fee_sek=r["fee_sek"],
            source=r["source"],
            currency=(r["currency"] if "currency" in r.keys() and r["currency"] else "SEK"),
        )

    def get_transactions(self, limit: int = 100) -> list[Transaction]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM transactions ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._txn_from_row(r) for r in rows]

    def count_transactions(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]

    def find_similar_fills(self, ticker: str, side: str, shares: float, price_sek: float,
                           around: datetime, window_days: int = 7) -> list[Transaction]:
        """Recorded transactions that look like the same broker fill entered twice.

        Same ticker, side, share count and price (to the öre) within
        `window_days` of `around`. The window matters: a fill first recorded
        without a date is stamped with the day it was typed in, so re-entering
        it later with its real trade date would never match on the exact day.
        Fee is ignored — OCR and hand entry disagree on it more than on price."""
        lo = (around - timedelta(days=window_days)).strftime("%Y-%m-%d")
        hi = (around + timedelta(days=window_days)).strftime("%Y-%m-%d")
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE ticker = ? AND side = ? "
                "AND ABS(shares - ?) < 1e-6 AND ABS(price_sek - ?) < 0.005 "
                "AND substr(timestamp, 1, 10) BETWEEN ? AND ? ORDER BY timestamp DESC",
                (ticker, side, shares, price_sek, lo, hi),
            ).fetchall()
        return [self._txn_from_row(r) for r in rows]

    def undo_last_fill(self) -> Transaction | None:
        """
        Atomically reverse the most recent transaction and return it, or None if none exists.
        Restores position shares/avg_cost and cash to their pre-fill state.
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM transactions ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None

            txn = Transaction(
                id=row["id"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
                ticker=row["ticker"],
                side=row["side"],
                shares=float(row["shares"]),
                price_sek=float(row["price_sek"]),
                fee_sek=float(row["fee_sek"]),
                source=row["source"],
            )

            pos = conn.execute(
                "SELECT shares, avg_cost_sek FROM positions WHERE ticker = ?", (txn.ticker,)
            ).fetchone()
            cur_shares = float(pos["shares"]) if pos else 0.0
            cur_avg    = float(pos["avg_cost_sek"]) if pos else 0.0

            if txn.side == "buy":
                # Reverse weighted average: recover old_shares and old_cost
                old_shares = cur_shares - txn.shares
                if old_shares <= 0:
                    # Position didn't exist before this fill — remove it entirely
                    conn.execute("DELETE FROM positions WHERE ticker = ?", (txn.ticker,))
                else:
                    old_avg = (cur_avg * cur_shares - txn.shares * txn.price_sek) / old_shares
                    conn.execute(
                        "UPDATE positions SET shares = ?, avg_cost_sek = ? WHERE ticker = ?",
                        (old_shares, old_avg, txn.ticker),
                    )
                # Return cash that was spent
                conn.execute(
                    "UPDATE cash SET balance_sek = balance_sek + ? WHERE id = 1",
                    (txn.gross_sek + txn.fee_sek,),
                )
            else:  # sell
                # Restore shares; avg_cost unchanged on sells
                old_shares = cur_shares + txn.shares
                conn.execute(
                    "UPDATE positions SET shares = ? WHERE ticker = ?",
                    (old_shares, txn.ticker),
                )
                # Deduct proceeds that were credited
                conn.execute(
                    "UPDATE cash SET balance_sek = balance_sek - ? WHERE id = 1",
                    (txn.gross_sek - txn.fee_sek,),
                )

            conn.execute("DELETE FROM transactions WHERE id = ?", (txn.id,))
            conn.execute("DELETE FROM broker_imports WHERE ledger_txn_id = ?", (txn.id,))

        return txn

    def has_sent_daily_drop_alert(self, ticker: str, date: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM daily_price_alerts WHERE ticker = ? AND alert_date = ?",
                (ticker, date),
            ).fetchone()
            return row is not None

    def record_daily_drop_alert(self, ticker: str, date: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO daily_price_alerts (ticker, alert_date) VALUES (?, ?)",
                (ticker, date),
            )

    def has_sent_position_alert(self, ticker: str, date: str, kind: str) -> bool:
        """True if a `kind` alert ('stop' / 'target') already went out today."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM position_alerts WHERE ticker = ? AND alert_date = ? AND kind = ?",
                (ticker, date, kind),
            ).fetchone()
            return row is not None

    def record_position_alert(self, ticker: str, date: str, kind: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO position_alerts (ticker, alert_date, kind) VALUES (?, ?, ?)",
                (ticker, date, kind),
            )

    def total_fees_paid(self) -> float:
        with self._conn() as conn:
            row = conn.execute("SELECT COALESCE(SUM(fee_sek), 0) as total FROM transactions").fetchone()
            return float(row["total"])

    # ── Recommendations ───────────────────────────────────────────────────────

    def save_recommendation(self, rec: RecommendationLog) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO recommendations (run_id, timestamp, prompt_snapshot, llm_response, guardrail_log, actions_json, sampling_log) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    rec.run_id,
                    rec.timestamp.isoformat(),
                    rec.prompt_snapshot,
                    rec.llm_response,
                    rec.guardrail_log,
                    rec.actions_json,
                    rec.sampling_log,
                ),
            )

    def dismiss_recommendation(self, run_id: str, reason: str = "") -> bool:
        """Mark a decision as one you did not act on. Returns False if unknown.

        Deliberately not a delete. The outcome rows stay, so the call is still
        graded on its own merits in four weeks — which is the whole point of
        recording a decision you disagreed with, and the only way to compare two
        models' calls after the fact. It stops being the book's current decision
        and is labelled in the history; nothing else changes.
        """
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE recommendations SET dismissed_at = ?, dismissed_reason = ? "
                "WHERE run_id = ? AND dismissed_at IS NULL",
                (datetime.utcnow().isoformat(), reason.strip(), run_id),
            )
            return cur.rowcount > 0

    def restore_recommendation(self, run_id: str) -> bool:
        """Undo a dismissal. Returns False if it wasn't dismissed."""
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE recommendations SET dismissed_at = NULL, dismissed_reason = NULL "
                "WHERE run_id = ? AND dismissed_at IS NOT NULL",
                (run_id,),
            )
            return cur.rowcount > 0

    def purge_recommendation(self, run_id: str) -> bool:
        """Erase a decision and the outcome rows seeded from it.

        For a run that should never have been recorded — one that saved garbage,
        or a duplicate — not for one you merely disagree with. Dismissing keeps
        the evidence; this destroys it, including any thesis verdict already
        reached against it.
        """
        with self._conn() as conn:
            conn.execute("DELETE FROM decision_outcomes WHERE run_id = ?", (run_id,))
            cur = conn.execute("DELETE FROM recommendations WHERE run_id = ?", (run_id,))
            return cur.rowcount > 0

    def list_runs(self, limit: int = 1000) -> list[tuple[str, datetime]]:
        """(run id, when) of the saved runs, newest first, without their large snapshots."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT run_id, timestamp FROM recommendations ORDER BY timestamp DESC, id DESC LIMIT ?",
                (limit,)).fetchall()
        return [(r["run_id"], datetime.fromisoformat(r["timestamp"])) for r in rows]

    def last_run_at(self) -> datetime | None:
        """When the newest recommendation was saved (UTC), dismissed or not."""
        with self._conn() as conn:
            row = conn.execute("SELECT MAX(timestamp) AS ts FROM recommendations").fetchone()
        return datetime.fromisoformat(row["ts"]) if row and row["ts"] else None

    def get_last_recommendation(self) -> RecommendationLog | None:
        """The book's current decision — the newest one not dismissed."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM recommendations WHERE dismissed_at IS NULL "
                "ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return RecommendationLog(
            id=row["id"],
            run_id=row["run_id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            prompt_snapshot=row["prompt_snapshot"],
            llm_response=row["llm_response"],
            guardrail_log=row["guardrail_log"],
            actions_json=row["actions_json"],
            sampling_log=row["sampling_log"] or "",
        )

    def get_recommendation_by_run_id(self, run_id: str) -> RecommendationLog | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM recommendations WHERE run_id = ?", (run_id,)
            ).fetchone()
        if not row:
            return None
        return RecommendationLog(
            id=row["id"],
            run_id=row["run_id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            prompt_snapshot=row["prompt_snapshot"],
            llm_response=row["llm_response"],
            guardrail_log=row["guardrail_log"],
            actions_json=row["actions_json"],
            sampling_log=row["sampling_log"] or "",
        )

    # ── NAV history ───────────────────────────────────────────────────────────

    def upsert_nav(self, nav: NavPoint) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO nav_history (date, portfolio_nav_sek, benchmark_value, cash_sek) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(date) DO UPDATE SET "
                "portfolio_nav_sek = excluded.portfolio_nav_sek, "
                "benchmark_value = excluded.benchmark_value, "
                "cash_sek = excluded.cash_sek",
                (nav.date, nav.portfolio_nav_sek, nav.benchmark_value, nav.cash_sek),
            )

    def get_nav_history(self) -> list[NavPoint]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM nav_history ORDER BY date ASC"
            ).fetchall()
        return [
            NavPoint(
                date=r["date"],
                portfolio_nav_sek=r["portfolio_nav_sek"],
                benchmark_value=r["benchmark_value"],
                cash_sek=r["cash_sek"],
            )
            for r in rows
        ]

    # ── DSPy / MIPRO scoring and export ───────────────────────────────────────

    def score_runs(self, min_days: int = 7) -> list[dict]:
        """
        Score completed weekly runs by excess return vs benchmark over the
        following week.  Only scores runs that are at least min_days old and
        have no score yet.

        Returns a list of dicts: {run_id, timestamp, score, nav_start, nav_end}.
        """
        from datetime import datetime, timedelta

        cutoff = (datetime.utcnow() - timedelta(days=min_days)).strftime("%Y-%m-%d")

        with self._conn() as conn:
            runs = conn.execute(
                "SELECT run_id, timestamp FROM recommendations "
                "WHERE score IS NULL AND substr(timestamp, 1, 10) <= ? "
                "ORDER BY timestamp ASC",
                (cutoff,),
            ).fetchall()
            nav_rows = conn.execute(
                "SELECT date, portfolio_nav_sek, benchmark_value FROM nav_history ORDER BY date ASC"
            ).fetchall()

        if not nav_rows:
            return []

        flows = self.get_cash_flows()
        nav_by_date = {r["date"]: r for r in nav_rows}
        nav_dates = sorted(nav_by_date.keys())

        def nearest_nav(target_date: str) -> dict | None:
            """Return the NAV row closest to target_date (within ±3 days)."""
            best, best_delta = None, 999
            for d in nav_dates:
                delta = abs((datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(target_date, "%Y-%m-%d")).days)
                if delta < best_delta:
                    best, best_delta = nav_by_date[d], delta
            return best if best_delta <= 3 else None

        scored = []
        for run in runs:
            run_date = run["timestamp"][:10]
            run_dt = datetime.strptime(run_date, "%Y-%m-%d")
            end_date = (run_dt + timedelta(days=7)).strftime("%Y-%m-%d")

            nav_start = nearest_nav(run_date)
            nav_end   = nearest_nav(end_date)
            if nav_start is None or nav_end is None:
                continue
            if not nav_start["benchmark_value"] or not nav_end["benchmark_value"] \
                    or not nav_start["portfolio_nav_sek"]:
                continue  # a point written without a benchmark (0.0) can't be scored

            # Net out deposits in the window, or a top-up week would score as
            # the best decision the fund ever made.
            flow = sum(f["amount_sek"] for f in flows
                       if nav_start["date"] < f["date"] <= nav_end["date"])
            nav_ret   = (nav_end["portfolio_nav_sek"] - flow) / nav_start["portfolio_nav_sek"] - 1
            bench_ret = nav_end["benchmark_value"]   / nav_start["benchmark_value"]   - 1
            score     = round(nav_ret - bench_ret, 6)

            with self._conn() as conn:
                conn.execute(
                    "UPDATE recommendations SET score = ? WHERE run_id = ?",
                    (score, run["run_id"]),
                )
            scored.append({
                "run_id":    run["run_id"],
                "timestamp": run["timestamp"],
                "nav_start": nav_start["portfolio_nav_sek"],
                "nav_end":   nav_end["portfolio_nav_sek"],
                "score":     score,
            })
        return scored

    def export_dspy(self, output_path: str) -> int:
        """
        Export all scored recommendations to a JSONL file for DSPy/MIPRO.

        Each line: {run_id, timestamp, score, system_message, user_message, llm_response}

        Returns the number of examples written.
        """
        import json as _json

        with self._conn() as conn:
            rows = conn.execute(
                "SELECT run_id, timestamp, prompt_snapshot, llm_response, score "
                "FROM recommendations WHERE score IS NOT NULL ORDER BY timestamp ASC"
            ).fetchall()

        count = 0
        with open(output_path, "w") as f:
            for r in rows:
                try:
                    snap = _json.loads(r["prompt_snapshot"])
                except Exception:
                    continue
                example = {
                    "run_id":           r["run_id"],
                    "timestamp":        r["timestamp"],
                    "score":            r["score"],
                    "snapshot_version": snap.get("snapshot_version", 1),
                    # Flat — exact replay / audit (always present)
                    "system_message":   snap.get("system_message", ""),
                    "user_message":     snap.get("user_message", ""),
                    # Fielded + regime — present for v2+, null for legacy v1 rows
                    "fields":           snap.get("fields"),
                    "regime":           snap.get("regime"),
                    "llm_response":     r["llm_response"],
                }
                f.write(_json.dumps(example) + "\n")
                count += 1
        return count

    def score_by_regime(self, key: str) -> list[dict]:
        """Mean score of scored runs, grouped by one regime key from the snapshot.

        The A/B readout for the two channels that silently shape every prompt:
        `guidance_hash` (MIPRO's compiled instructions) and `learnings_hash`
        (the lessons block). Runs that carried none of it group under None —
        that is the unguided arm, and it is the comparison that matters. Runs
        whose snapshot predates the key group under NOT_RECORDED instead, kept
        apart because they carried whatever was live at the time.

        Descriptive only: weekly runs are few and self-selected in time, so
        treat a difference here as a prompt to look, not as an effect.
        """
        import json as _json

        with self._conn() as conn:
            rows = conn.execute(
                "SELECT prompt_snapshot, score FROM recommendations WHERE score IS NOT NULL"
            ).fetchall()

        buckets: dict[object, list[float]] = {}
        for r in rows:
            try:
                regime = _json.loads(r["prompt_snapshot"]).get("regime") or {}
            except Exception:
                regime = {}
            # Absent key and explicit null mean opposite things: a snapshot
            # written before this key existed carried whatever was live at the
            # time, while a null means the run demonstrably carried none. Folding
            # them together would average the unguided baseline with runs that
            # were fully guided, and label the result "unguided".
            value = regime[key] if key in regime else NOT_RECORDED
            buckets.setdefault(value, []).append(float(r["score"]))

        return sorted(
            (
                {
                    "value": value,
                    "runs": len(scores),
                    "mean_score": sum(scores) / len(scores),
                }
                for value, scores in buckets.items()
            ),
            key=lambda b: b["mean_score"],
            reverse=True,
        )

    def get_rejection_stats(self) -> dict:
        """Aggregate the two rates the Refine gate depends on, across all runs:

          - malformed-sample rate (from sampling_log): how often individual
            consensus samples fail to parse — the case Refine would retry.
          - guardrail drop/clip rate (from guardrail_log): how often the model
            proposes actions that violate hard limits — the case Refine could
            pre-empt before guardrails clip/reject them.

        High either rate ⇒ Refine may pay for its call-volume cost; low ⇒ not
        worth it. Pure measurement, no decision baked in.
        """
        import json as _json

        with self._conn() as conn:
            rows = conn.execute(
                "SELECT sampling_log, guardrail_log FROM recommendations"
            ).fetchall()

        runs = runs_with_failure = 0
        samples_requested = samples_failed = 0
        verdicts_total = verdicts_rejected = verdicts_clipped = 0

        for r in rows:
            runs += 1
            if r["sampling_log"]:
                try:
                    s = _json.loads(r["sampling_log"])
                    samples_requested += s.get("requested", 0)
                    samples_failed += s.get("failed", 0)
                    if s.get("failed", 0):
                        runs_with_failure += 1
                except Exception:
                    pass
            if r["guardrail_log"]:
                try:
                    for v in _json.loads(r["guardrail_log"]):
                        verdicts_total += 1
                        if v.get("status") == "REJECTED":
                            verdicts_rejected += 1
                        elif v.get("status") == "CLIPPED":
                            verdicts_clipped += 1
                except Exception:
                    pass

        def pct(num: int, den: int) -> float:
            return round(100 * num / den, 2) if den else 0.0

        return {
            "runs": runs,
            "samples_requested": samples_requested,
            "samples_failed": samples_failed,
            "sample_failure_pct": pct(samples_failed, samples_requested),
            "runs_with_any_failure": runs_with_failure,
            "guardrail_verdicts": verdicts_total,
            "guardrail_rejected": verdicts_rejected,
            "guardrail_clipped": verdicts_clipped,
            "guardrail_reject_pct": pct(verdicts_rejected, verdicts_total),
            "guardrail_clip_pct": pct(verdicts_clipped, verdicts_total),
        }

    def get_decisions_for_ticker(self, ticker: str, limit: int = 3) -> list[dict]:
        """Most recent decisions on a ticker (newest first), for stop-loss review.

        Returns dicts: {timestamp, action, confidence, thesis, price_at_decision,
        source, thesis_verdict, thesis_evidence}.

        The verdict travels with the thesis it judged: a caller showing what was
        claimed about a name should be able to show whether the claim survived,
        and joining that back on afterwards is how the two drift apart.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT COALESCE(do.decision_date, r.timestamp) AS timestamp, "
                "do.action AS action, do.confidence AS confidence, "
                "do.thesis AS thesis, do.price_at_decision AS price_at_decision, "
                "do.source AS source, "
                "do.thesis_verdict AS thesis_verdict, "
                "do.thesis_evidence AS thesis_evidence "
                "FROM decision_outcomes do "
                "LEFT JOIN recommendations r ON do.run_id = r.run_id "
                "WHERE do.ticker = ? ORDER BY timestamp DESC LIMIT ?",
                (ticker.upper(), limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Decision outcomes ─────────────────────────────────────────────────────

    def seed_outcomes_for_run(
        self,
        run_id: str,
        actions_json: str,
        prices: dict[str, float] | None = None,
    ) -> None:
        """Seed unevaluated outcome rows when a run is saved, for later evaluation.

        `prices` maps ticker -> share price (native currency) at decision time.
        Tickers without a known price get NULL — the evaluator skips them —
        rather than a wrong value like the trade's SEK estimate.
        """
        import json as _json
        actions = _json.loads(actions_json)
        prices = prices or {}
        with self._conn() as conn:
            for a in actions:
                conn.execute(
                    "INSERT OR IGNORE INTO decision_outcomes "
                    "(run_id, ticker, action, confidence, price_at_decision, thesis) VALUES (?, ?, ?, ?, ?, ?)",
                    (run_id, a["ticker"], a["side"], a.get("confidence"), prices.get(a["ticker"]), a.get("thesis")),
                )

    def update_outcome(self, outcome: "DecisionOutcome") -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE decision_outcomes SET "
                "price_at_evaluation = ?, benchmark_return_pct = ?, position_return_pct = ?, "
                "outperformed = ?, evaluation_date = ?, horizon_days = ? "
                "WHERE run_id = ? AND ticker = ?",
                (
                    outcome.price_at_evaluation,
                    outcome.benchmark_return_pct,
                    outcome.position_return_pct,
                    1 if outcome.outperformed else 0 if outcome.outperformed is not None else None,
                    outcome.evaluation_date,
                    outcome.horizon_days,
                    outcome.run_id,
                    outcome.ticker,
                ),
            )

    def get_pending_outcomes(self, older_than_days: int = 28) -> list["DecisionOutcome"]:
        """Return outcomes not yet evaluated that are old enough to assess."""
        from fundmgr.state.models import DecisionOutcome as DO
        cutoff = datetime.utcnow().isoformat()[:10]
        with self._conn() as conn:
            # LEFT JOIN + COALESCE: review decisions carry their own date and have
            # no recommendations row, so an inner join would silently drop them
            # and they would never be evaluated.
            rows = conn.execute(
                "SELECT do.*, COALESCE(do.decision_date, r.timestamp) as run_ts "
                "FROM decision_outcomes do "
                "LEFT JOIN recommendations r ON do.run_id = r.run_id "
                "WHERE do.outperformed IS NULL "
                "AND COALESCE(do.decision_date, r.timestamp) IS NOT NULL "
                "AND DATE(COALESCE(do.decision_date, r.timestamp)) <= DATE(?, ?)",
                (cutoff, f"-{older_than_days} days"),
            ).fetchall()
        return [
            DO(
                id=r["id"], run_id=r["run_id"], ticker=r["ticker"],
                action=r["action"], confidence=r["confidence"],
                price_at_decision=r["price_at_decision"], thesis=r["thesis"],
                decision_date=r["run_ts"][:10],
            )
            for r in rows
        ]

    def log_review_decision(
        self,
        ticker: str,
        action: str,
        confidence: float,
        thesis: str,
        price_at_decision: float | None,
        source: str,
        decision_date: str | None = None,
    ) -> str:
        """
        Record a review verdict as a decision, to be evaluated like any other.

        `price_at_decision` must be the NATIVE-currency price: outcomes are
        scored against the cached closes, which are native, so a SEK-converted
        price would manufacture a fake return on every foreign holding.

        Returns the synthetic run_id. Re-reviewing the same name on the same day
        overwrites that day's row rather than accumulating duplicates — the
        UNIQUE(run_id, ticker) constraint makes the day the unit of record.
        """
        date = decision_date or datetime.utcnow().strftime("%Y-%m-%d")
        run_id = review_run_id(ticker, source, date)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO decision_outcomes "
                "(run_id, ticker, action, confidence, price_at_decision, thesis, source, decision_date) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, ticker) DO UPDATE SET "
                "action = excluded.action, confidence = excluded.confidence, "
                "price_at_decision = excluded.price_at_decision, thesis = excluded.thesis",
                (run_id, ticker.upper(), action, confidence, price_at_decision,
                 thesis, source, date),
            )
        return run_id

    # ── Position reviews (what a stop / target verdict actually asks of you) ──

    def record_review(
        self,
        ticker: str,
        source: str,
        verdict: str,
        confidence: float | None = None,
        trim_pct: float | None = None,
        votes: dict[str, int] | None = None,
        n_samples: int | None = None,
        old_target_pct: float | None = None,
        new_target_pct: float | None = None,
        price_at_review: float | None = None,
        what_changed: str = "",
        rationale: str = "",
        review_date: str | None = None,
    ) -> str:
        """Store a review verdict in full and return its review_id.

        A verdict that asks the human for a trade lands as 'open' and stays on
        the dashboard until they say what they did with it; RAISE and HOLD land
        as 'noted', because there is nothing to act on. Any earlier open review
        of the same name is superseded — the newest read of a position is the
        one to act on, and two contradictory instructions is worse than none.
        """
        date = review_date or datetime.utcnow().strftime("%Y-%m-%d")
        ticker = ticker.upper()
        review_id = review_run_id(ticker, source, date)
        status = "open" if verdict in ACTIONABLE_VERDICTS else "noted"
        now = datetime.utcnow().isoformat()
        with self._conn() as conn:
            conn.execute(
                "UPDATE position_reviews SET status = 'superseded', resolved_at = ? "
                "WHERE ticker = ? AND status = 'open' AND review_id != ?",
                (now, ticker, review_id),
            )
            conn.execute(
                "INSERT INTO position_reviews "
                "(review_id, ticker, source, verdict, confidence, trim_pct, votes_json, "
                " n_samples, old_target_pct, new_target_pct, price_at_review, what_changed, "
                " rationale, created_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(review_id) DO UPDATE SET "
                "verdict = excluded.verdict, confidence = excluded.confidence, "
                "trim_pct = excluded.trim_pct, votes_json = excluded.votes_json, "
                "n_samples = excluded.n_samples, old_target_pct = excluded.old_target_pct, "
                "new_target_pct = excluded.new_target_pct, "
                "price_at_review = excluded.price_at_review, "
                "what_changed = excluded.what_changed, rationale = excluded.rationale, "
                "created_at = excluded.created_at, status = excluded.status, "
                "resolved_at = NULL",
                (review_id, ticker, source, verdict, confidence, trim_pct,
                 json.dumps(votes) if votes else None, n_samples, old_target_pct,
                 new_target_pct, price_at_review, what_changed, rationale, now, status),
            )
        return review_id

    def set_review_applied_target(
        self, review_id: str, old_pct: float | None, new_pct: float
    ) -> None:
        """Record the take-profit level a review actually wrote back.

        Separate from new_target_pct, which is only what the review proposed: a
        proposal below the standing level is refused, and the dashboard has to be
        able to tell "target moved" from "target argued for and declined".
        """
        with self._conn() as conn:
            conn.execute(
                "UPDATE position_reviews SET applied_target_pct = ?, old_target_pct = "
                "COALESCE(?, old_target_pct) WHERE review_id = ?",
                (new_pct, old_pct, review_id),
            )

    def latest_review_id(self, ticker: str, source: str) -> str | None:
        """The most recent review of this name from this source, if there is one."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT review_id FROM position_reviews WHERE ticker = ? AND source = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (ticker.upper(), source),
            ).fetchone()
        return row["review_id"] if row else None

    def get_open_reviews(self, tickers: list[str] | None = None) -> list[dict]:
        """Review verdicts still waiting on a trade from the human, newest first.

        `tickers` restricts to names still held — an EXIT that was carried out
        leaves no position behind, so the instruction should stop being shown
        whether or not anyone remembered to tick it off.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM position_reviews WHERE status = 'open' "
                "ORDER BY created_at DESC"
            ).fetchall()
        held = {t.upper() for t in tickers} if tickers is not None else None
        return [
            self._review_row(r) for r in rows
            if held is None or r["ticker"] in held
        ]

    def get_recent_reviews(self, limit: int = 20) -> list[dict]:
        """Every review verdict, newest first — the log behind the open ones."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM position_reviews ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._review_row(r) for r in rows]

    def resolve_review(self, review_id: str, status: str = "done") -> bool:
        """Close an open review. Returns False if there was nothing open to close."""
        if status not in ("done", "dismissed"):
            raise ValueError(f"unknown review status: {status}")
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE position_reviews SET status = ?, resolved_at = ? "
                "WHERE review_id = ? AND status = 'open'",
                (status, datetime.utcnow().isoformat(), review_id),
            )
            return cur.rowcount > 0

    def get_review(self, review_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM position_reviews WHERE review_id = ?",
                               (review_id,)).fetchone()
        return self._review_row(row) if row else None

    def reopen_review(self, review_id: str) -> bool:
        """Take back a close. Only a review that was open once can return to it:
        a 'noted' verdict never asked for a trade."""
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE position_reviews SET status = 'open', resolved_at = NULL "
                "WHERE review_id = ? AND status IN ('done', 'dismissed')", (review_id,))
            return cur.rowcount > 0

    @staticmethod
    def _review_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        try:
            d["votes"] = json.loads(d.pop("votes_json") or "{}")
        except (TypeError, ValueError):
            d["votes"] = {}
        return d

    def get_evaluated_outcomes(self) -> list["DecisionOutcome"]:
        """Return all retrospectively evaluated outcomes with their run dates (optimizer training data).

        Run decisions only. The optimizer compiles the weekly whole-portfolio
        prompt, and a single-name review answering a different question under a
        different prompt is not training data for it.
        """
        from fundmgr.state.models import DecisionOutcome as DO
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT do.*, r.timestamp as run_ts FROM decision_outcomes do "
                "JOIN recommendations r ON do.run_id = r.run_id "
                "WHERE do.outperformed IS NOT NULL "
                "AND (do.source IS NULL OR do.source = 'run')"
            ).fetchall()
        return [
            DO(
                id=r["id"], run_id=r["run_id"], ticker=r["ticker"],
                action=r["action"], confidence=r["confidence"],
                price_at_decision=r["price_at_decision"],
                price_at_evaluation=r["price_at_evaluation"],
                benchmark_return_pct=r["benchmark_return_pct"],
                position_return_pct=r["position_return_pct"],
                outperformed=bool(r["outperformed"]),
                evaluation_date=r["evaluation_date"],
                thesis=r["thesis"],
                thesis_verdict=r["thesis_verdict"],
                thesis_evidence=r["thesis_evidence"],
                horizon_days=r["horizon_days"],
                decision_date=r["run_ts"][:10],
            )
            for r in rows
        ]

    def get_outcomes_by_ids(self, ids: list[int]) -> list["DecisionOutcome"]:
        """These outcome rows, review decisions included (they have no run row)."""
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT do.*, COALESCE(do.decision_date, r.timestamp) as run_ts "
                "FROM decision_outcomes do LEFT JOIN recommendations r ON do.run_id = r.run_id "
                f"WHERE do.id IN ({marks})", tuple(ids)
            ).fetchall()
        return self._outcomes_from_rows(rows)

    def get_all_outcomes(self) -> list["DecisionOutcome"]:
        """Every outcome row (evaluated or pending) with its run date — used by repair-outcomes."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT do.*, r.timestamp as run_ts FROM decision_outcomes do "
                "JOIN recommendations r ON do.run_id = r.run_id"
            ).fetchall()
        return self._outcomes_from_rows(rows)

    @staticmethod
    def _outcomes_from_rows(rows) -> list["DecisionOutcome"]:
        from fundmgr.state.models import DecisionOutcome as DO
        return [
            DO(
                id=r["id"], run_id=r["run_id"], ticker=r["ticker"],
                action=r["action"], confidence=r["confidence"],
                price_at_decision=r["price_at_decision"],
                price_at_evaluation=r["price_at_evaluation"],
                benchmark_return_pct=r["benchmark_return_pct"],
                position_return_pct=r["position_return_pct"],
                outperformed=bool(r["outperformed"]) if r["outperformed"] is not None else None,
                evaluation_date=r["evaluation_date"],
                thesis=r["thesis"],
                thesis_verdict=r["thesis_verdict"],
                thesis_evidence=r["thesis_evidence"],
                horizon_days=r["horizon_days"],
                decision_date=(r["run_ts"] or "")[:10] or None,
            )
            for r in rows
        ]

    def set_outcome_price_at_decision(self, outcome_id: int, price: float | None) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE decision_outcomes SET price_at_decision = ? WHERE id = ?",
                (price, outcome_id),
            )

    def clear_outcome_evaluation(self, outcome_id: int) -> None:
        """Reset an evaluated outcome back to pending so it can be re-evaluated."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE decision_outcomes SET price_at_evaluation = NULL, "
                "benchmark_return_pct = NULL, position_return_pct = NULL, "
                "outperformed = NULL, evaluation_date = NULL WHERE id = ?",
                (outcome_id,),
            )

    def deactivate_all_learnings(self) -> int:
        """Deactivate every active learning (used after repairing corrupted outcome data)."""
        return self.deactivate_learnings()

    @staticmethod
    def _learning_filter(category: str | None, before: str | None) -> tuple[str, list]:
        clauses, params = ["is_active = 1"], []
        if category:
            clauses.append("category = ?")
            params.append(category)
        if before:
            # created_at is stored as an ISO timestamp, so a bare date compares
            # correctly as a prefix: everything on `before` itself sorts after it.
            clauses.append("created_at < ?")
            params.append(before)
        return " AND ".join(clauses), params

    def find_active_learnings(
        self, category: str | None = None, before: str | None = None
    ) -> list["Learning"]:
        """Active learnings matching the filter — the preview for a prune."""
        import json as _json
        from fundmgr.state.models import Learning as L
        where, params = self._learning_filter(category, before)
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM learnings WHERE {where} ORDER BY created_at DESC", params
            ).fetchall()
        return [
            L(
                id=r["id"],
                category=r["category"],
                body=r["body"],
                run_ids=_json.loads(r["run_ids"] or "[]"),
                created_at=datetime.fromisoformat(r["created_at"]),
            )
            for r in rows
        ]

    def deactivate_learnings(
        self, category: str | None = None, before: str | None = None
    ) -> int:
        """Deactivate active learnings matching the filter. Returns rows affected.

        Retires rather than deletes: a lesson that shaped past decisions stays
        in the table so the run it influenced can still be reconstructed.
        """
        where, params = self._learning_filter(category, before)
        with self._conn() as conn:
            cur = conn.execute(f"UPDATE learnings SET is_active = 0 WHERE {where}", params)
            return cur.rowcount

    def set_thesis_verdict(self, outcome_id: int, verdict: str, evidence: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE decision_outcomes SET thesis_verdict = ?, thesis_evidence = ? WHERE id = ?",
                (verdict, evidence, outcome_id),
            )

    def get_thesis_coverage(self) -> dict:
        """Where evaluated outcomes are lost on the way to a thesis verdict.

        Two filters stand in the way — a recorded thesis, and news in the
        holding window to judge it against — and a verdict-only readout cannot
        tell "never audited" from "audited and inconclusive". They need
        different fixes: the first is about what the decision recorded, the
        second about what the news cache covers.

        Derived from the table rather than stored per run, so it reads back over
        all history including outcomes evaluated before this existed.
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS evaluated, "
                "SUM(CASE WHEN TRIM(COALESCE(thesis, '')) <> '' THEN 1 ELSE 0 END) AS with_thesis, "
                "SUM(CASE WHEN thesis_verdict IS NOT NULL THEN 1 ELSE 0 END) AS audited "
                "FROM decision_outcomes WHERE outperformed IS NOT NULL "
                "AND (source IS NULL OR source = 'run')"
            ).fetchone()

        evaluated = row["evaluated"] or 0
        with_thesis = row["with_thesis"] or 0
        audited = row["audited"] or 0
        return {
            "evaluated": evaluated,
            "with_thesis": with_thesis,
            "audited": audited,
            # A thesis that was never audited had no news in its window — that
            # is the only other filter, so the subtraction is exact.
            "no_evidence": with_thesis - audited,
            "no_thesis": evaluated - with_thesis,
        }

    def get_thesis_stats(self) -> dict:
        """Cross-tab of whether the reasoning held against whether the price obliged.

        The four cells are the point of the whole exercise. A thesis that held
        while the position lagged is a timing or sizing problem; a thesis that
        broke while the position won is luck, and is the cell that quietly
        teaches the wrong lesson if you only ever look at returns. "unresolved"
        is kept separate rather than folded into either — it means the evidence
        did not settle the question, which is not the same as being wrong.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT thesis_verdict, outperformed, action FROM decision_outcomes "
                "WHERE thesis_verdict IS NOT NULL AND outperformed IS NOT NULL "
                "AND (source IS NULL OR source = 'run')"
            ).fetchall()

        cells: dict[str, dict[str, int]] = {}
        for r in rows:
            verdict = r["thesis_verdict"]
            # "beat" is the decision coming out ahead: a sell wins when the stock lags.
            won = bool(r["outperformed"]) != (r["action"] == "sell")
            side = "beat" if won else "lagged"
            cells.setdefault(verdict, {"beat": 0, "lagged": 0})[side] += 1

        resolved = sum(
            sum(c.values()) for v, c in cells.items() if v in ("held", "broke")
        )
        held = sum(cells.get("held", {}).values())
        return {
            "cells": cells,
            "n": sum(sum(c.values()) for c in cells.values()),
            "resolved": resolved,
            "hold_rate": held / resolved if resolved else None,
        }

    @staticmethod
    def _calibration_bucket(confidence: float) -> str:
        # The bands the decision schema gives the model (engine/schema.py: 0.75+
        # high, 0.55-0.74 medium, 0.40-0.54 starter). At 0.7/0.4 the "low" band
        # held almost nothing, because the model is told not to buy below 0.40,
        # so the high-vs-low comparison could almost never be made.
        return ("high" if confidence >= HIGH_CONVICTION
                else "medium" if confidence >= MEDIUM_CONVICTION else "low")

    def _calibration_rows(self, horizon_days: int | None) -> list:
        # Run decisions only: "your high-confidence buy calls" must keep
        # meaning the weekly whole-portfolio calls. A stop review's ADD is a
        # buy too, but made under a different prompt about one name, and
        # folding it in here would quietly redefine the hit rate. A buy with
        # no recorded confidence was bucketed as "low"; it belongs to no band.
        # Outcomes scored at another horizon answer a different question.
        sql = ("SELECT run_id, confidence, outperformed, decision_date FROM decision_outcomes "
               "WHERE outperformed IS NOT NULL AND action = 'buy' AND confidence IS NOT NULL "
               "AND (source IS NULL OR source = 'run')")
        args: tuple = ()
        if horizon_days is not None:
            sql += " AND (horizon_days IS NULL OR horizon_days = ?)"
            args = (horizon_days,)
        with self._conn() as conn:
            return conn.execute(sql + " ORDER BY run_id", args).fetchall()

    def get_calibration_stats(self, horizon_days: int | None = None) -> dict:
        """Accuracy by confidence bucket, with the number of decision weeks behind it.

        `weeks` is the count of distinct ISO weeks the bucket's buys were decided
        in. Buys from one run share a market week and a benchmark window, and a
        name bought in consecutive weeks has largely overlapping 28-day windows,
        so they are not independent observations: twenty buys from four weeks
        are closer to four data points than to twenty.
        """
        rows = self._calibration_rows(horizon_days)
        if not rows:
            return {}

        buckets: dict[str, list[int]] = {"high": [], "medium": [], "low": []}
        weeks: dict[str, set] = {"high": set(), "medium": set(), "low": set()}
        for r in rows:
            bucket = self._calibration_bucket(r["confidence"])
            buckets[bucket].append(r["outperformed"])
            try:
                week = datetime.strptime(r["decision_date"][:10], "%Y-%m-%d").isocalendar()[:2]
            except (TypeError, ValueError):
                week = r["run_id"]
            weeks[bucket].add(week)

        # `hits` rides along so callers can put an interval on the rate: a hit
        # rate without its sample size reads as a fact at n=5.
        return {
            k: {"n": len(v), "hits": sum(v), "hit_rate": sum(v) / len(v) if v else None,
                "weeks": len(weeks[k])}
            for k, v in buckets.items()
        }

    def get_calibration_run_ids(self, qualifying_buckets: set[str],
                                horizon_days: int | None = None) -> list[str]:
        """Run provenance behind the calibration bands that cleared the sample bar."""
        if not qualifying_buckets:
            return []
        return sorted({r["run_id"] for r in self._calibration_rows(horizon_days)
                       if self._calibration_bucket(r["confidence"]) in qualifying_buckets})

    # ── Learnings ─────────────────────────────────────────────────────────────

    def save_learning(self, learning: "Learning") -> int:
        import json as _json
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO learnings (created_at, category, body, run_ids, is_active) VALUES (?, ?, ?, ?, 1)",
                (
                    learning.created_at.isoformat(),
                    learning.category,
                    learning.body,
                    _json.dumps(learning.run_ids),
                ),
            )
            return cur.lastrowid

    def replace_learnings(self, learning: "Learning", old_ids: list[int]) -> int:
        """Save one replacement and atomically link every active predecessor to it."""
        import json as _json
        ids = list(dict.fromkeys(old_ids))
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO learnings (created_at, category, body, run_ids, is_active) "
                "VALUES (?, ?, ?, ?, 1)",
                (
                    learning.created_at.isoformat(),
                    learning.category,
                    learning.body,
                    _json.dumps(learning.run_ids),
                ),
            )
            new_id = cur.lastrowid
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"UPDATE learnings SET is_active = 0, superseded_by = ? "
                    f"WHERE is_active = 1 AND id IN ({placeholders})",
                    [new_id, *ids],
                )
            return new_id

    def get_active_learnings(self) -> list["Learning"]:
        return self._learnings(active=True)

    def get_retired_learnings(self) -> list["Learning"]:
        """Lessons no longer in force, newest first. When each was retired is not stored."""
        return self._learnings(active=False)

    def _learnings(self, active: bool) -> list["Learning"]:
        import json as _json
        from fundmgr.state.models import Learning as L
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM learnings WHERE is_active = ? ORDER BY created_at DESC", (int(active),)
            ).fetchall()
        return [
            L(
                id=r["id"],
                category=r["category"],
                body=r["body"],
                run_ids=_json.loads(r["run_ids"] or "[]"),
                created_at=datetime.fromisoformat(r["created_at"]),
            )
            for r in rows
        ]

    def supersede_learning(self, old_id: int, new_id: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE learnings SET is_active = 0, superseded_by = ? WHERE id = ?",
                (new_id, old_id),
            )

    # ── Price cache ───────────────────────────────────────────────────────────

    def save_prices(self, ticker: str, rows: list[dict]) -> None:
        """rows: list of {date, open, high, low, close, volume}."""
        now = datetime.utcnow().isoformat()
        with self._conn() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO price_cache (ticker, date, open, high, low, close, volume, fetched_at) "
                "VALUES (:ticker, :date, :open, :high, :low, :close, :volume, :fetched_at)",
                [{**r, "ticker": ticker, "fetched_at": now} for r in rows],
            )

    def get_prices(self, ticker: str, since_date: str | None = None) -> list[dict]:
        with self._conn() as conn:
            if since_date:
                rows = conn.execute(
                    "SELECT date, open, high, low, close, volume FROM price_cache "
                    "WHERE ticker = ? AND date >= ? ORDER BY date ASC",
                    (ticker, since_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT date, open, high, low, close, volume FROM price_cache "
                    "WHERE ticker = ? ORDER BY date ASC",
                    (ticker,),
                ).fetchall()
        return [dict(r) for r in rows]

    def latest_price_date(self, ticker: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(date) as d FROM price_cache WHERE ticker = ?", (ticker,)
            ).fetchone()
        return row["d"] if row and row["d"] else None

    def tickers_with_price_cache(self, symbols: list[str]) -> set[str]:
        """Return subset of symbols that have at least one cached price bar."""
        if not symbols:
            return set()
        found: set[str] = set()
        chunk_size = 500
        with self._conn() as conn:
            for i in range(0, len(symbols), chunk_size):
                chunk = symbols[i : i + chunk_size]
                placeholders = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT DISTINCT ticker FROM price_cache WHERE ticker IN ({placeholders})",
                    chunk,
                ).fetchall()
                found.update(r["ticker"] for r in rows)
        return found

    def close_near(
        self, ticker: str, target_date: str, max_delta_days: int = 7
    ) -> tuple[str, float] | None:
        """Cached (date, close) whose date is closest to target_date, within a tolerance.

        Used to evaluate a decision over a fixed horizon (decision_date + N days)
        rather than at whatever moment the run happens, so outcomes are
        comparable. Returns None if the cache has nothing near the target.
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT date, close, ABS(JULIANDAY(date) - JULIANDAY(?)) AS delta "
                "FROM price_cache WHERE ticker = ? AND close IS NOT NULL "
                "ORDER BY delta ASC LIMIT 1",
                (target_date, ticker),
            ).fetchone()
        if not row or row["delta"] is None or row["delta"] > max_delta_days:
            return None
        return row["date"], float(row["close"])

    def close_on_or_after(
        self, ticker: str, target_date: str, max_delta_days: int = 7
    ) -> tuple[str, float] | None:
        """First finite positive close on or after a date, within a week of it."""
        import math

        with self._conn() as conn:
            rows = conn.execute(
                "SELECT date, close FROM price_cache WHERE ticker = ? "
                "AND date >= ? AND date <= DATE(?, ?) AND close > 0 "
                "ORDER BY date ASC",
                (ticker, target_date, target_date, f"+{max_delta_days} days"),
            ).fetchall()
        for row in rows:
            if math.isfinite(row["close"]):
                return row["date"], float(row["close"])
        return None

    def close_on_or_before(
        self, ticker: str, target_date: str, max_delta_days: int = 7
    ) -> tuple[str, float] | None:
        """Finite positive historical close without looking beyond the horizon."""
        import math

        with self._conn() as conn:
            rows = conn.execute(
                "SELECT date, close FROM price_cache WHERE ticker = ? "
                "AND date <= ? AND date >= DATE(?, ?) AND close > 0 "
                "ORDER BY date DESC",
                (ticker, target_date, target_date, f"-{max_delta_days} days"),
            ).fetchall()
        for row in rows:
            if math.isfinite(row["close"]):
                return row["date"], float(row["close"])
        return None

    def save_benchmark(self, rows: list[dict]) -> None:
        """rows: list of {date, close}."""
        now = datetime.utcnow().isoformat()
        with self._conn() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO benchmark_cache (date, close, fetched_at) VALUES (:date, :close, :fetched_at)",
                [{**r, "fetched_at": now} for r in rows],
            )

    def get_benchmark(self, since_date: str | None = None) -> list[dict]:
        with self._conn() as conn:
            if since_date:
                rows = conn.execute(
                    "SELECT date, close FROM benchmark_cache WHERE date >= ? ORDER BY date ASC",
                    (since_date,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT date, close FROM benchmark_cache ORDER BY date ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def save_news_sentiment(self, ticker: str, items: list[dict]) -> None:
        """items: news dicts. Tolerant of source shape — financedata rows use
        different/absent keys (e.g. no source_url), so normalise with defaults."""
        now = datetime.utcnow().isoformat()
        rows = [
            {
                "ticker": ticker,
                "headline": item.get("headline") or item.get("title") or "",
                "summary": item.get("summary") or item.get("description"),
                "source_url": item.get("source_url") or item.get("url") or item.get("link"),
                "published_at": item.get("published_at") or item.get("published"),
                "sentiment_label": item.get("sentiment_label") or item.get("label"),
                "sentiment_score": item.get("sentiment_score") if item.get("sentiment_score") is not None else item.get("score"),
                "fetched_at": now,
            }
            for item in items
        ]
        with self._conn() as conn:
            conn.executemany(
                "INSERT INTO news_cache (ticker, headline, summary, source_url, published_at, sentiment_label, sentiment_score, fetched_at) "
                "VALUES (:ticker, :headline, :summary, :source_url, :published_at, :sentiment_label, :sentiment_score, :fetched_at)",
                rows,
            )

    def get_recent_news(self, ticker: str, since_date: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT headline, summary, published_at, sentiment_label, sentiment_score FROM news_cache "
                "WHERE ticker = ? AND fetched_at >= ? ORDER BY fetched_at DESC",
                (ticker, since_date),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_news_in_window(self, ticker: str, since_date: str, until_date: str) -> list[dict]:
        """News published and available inside an inclusive UTC date window.

        Unknown publication dates are not historical evidence. Both ISO dates
        and RFC 2822 feed dates are accepted. This intentionally differs from
        the live sentiment feed, which selects by cache freshness alone.
        """
        from datetime import date, timezone
        from email.utils import parsedate_to_datetime

        start, end = date.fromisoformat(since_date), date.fromisoformat(until_date)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT headline, summary, source_url, published_at, fetched_at "
                "FROM news_cache WHERE ticker = ? "
                "AND DATE(fetched_at) >= ? AND DATE(fetched_at) <= ?",
                (ticker, since_date, until_date),
            ).fetchall()
        items = []
        for row in rows:
            published = row["published_at"]
            if not published:
                continue
            try:
                try:
                    timestamp = datetime.fromisoformat(published.replace("Z", "+00:00"))
                except ValueError:
                    timestamp = parsedate_to_datetime(published)
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                published_day = timestamp.astimezone(timezone.utc).date()
                fetched_day = datetime.fromisoformat(row["fetched_at"]).date()
            except (TypeError, ValueError, OverflowError):
                continue
            if start <= published_day <= end and published_day <= fetched_day:
                items.append((timestamp, dict(row)))
        items.sort(key=lambda item: item[0], reverse=True)
        # Repeated feed fetches must not crowd distinct evidence out of the cap.
        seen = set()
        result = []
        for _, item in items:
            key = (item["headline"], item["published_at"], item["source_url"])
            if key not in seen:
                result.append(item)
                seen.add(key)
        return result

    # ── News triggers ─────────────────────────────────────────────────────────

    def has_triggered(self, article_hash: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM news_triggers WHERE article_hash = ?", (article_hash,)
            ).fetchone()
        return row is not None

    def last_trigger_at(self, ticker: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(triggered_at) as ts FROM news_triggers WHERE ticker = ?", (ticker,)
            ).fetchone()
        return row["ts"] if row and row["ts"] else None

    def record_trigger(
        self,
        ticker: str,
        headline: str,
        sentiment_label: str,
        sentiment_score: float,
        article_hash: str,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO news_triggers "
                "(triggered_at, ticker, headline, sentiment_label, sentiment_score, article_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (datetime.utcnow().isoformat(), ticker, headline, sentiment_label, sentiment_score, article_hash),
            )

    # ── Fundamentals cache ────────────────────────────────────────────────────

    def save_fundamentals(self, ticker: str, data: dict) -> None:
        now = datetime.utcnow().isoformat()
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO fundamentals_cache (ticker, data_json, fetched_at) "
                "VALUES (?, ?, ?)",
                (ticker, json.dumps(data), now),
            )

    def get_fundamentals(self, ticker: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT data_json FROM fundamentals_cache WHERE ticker = ?", (ticker,)
            ).fetchone()
        return json.loads(row["data_json"]) if row else None

    def get_stale_fundamentals_tickers(self, tickers: list[str], ttl_days: int = 7) -> list[str]:
        """Return tickers whose fundamentals cache entry is missing or older than ttl_days."""
        from datetime import timedelta
        cutoff = (datetime.utcnow() - timedelta(days=ttl_days)).isoformat()
        with self._conn() as conn:
            fresh = {
                row["ticker"]
                for row in conn.execute(
                    "SELECT ticker FROM fundamentals_cache WHERE fetched_at > ?", (cutoff,)
                ).fetchall()
            }
        return [t for t in tickers if t not in fresh]

    def get_all_fundamentals(self, tickers: list[str]) -> dict[str, dict]:
        """Return cached fundamentals for all requested tickers as {ticker: data_dict}."""
        if not tickers:
            return {}
        placeholders = ",".join("?" * len(tickers))
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT ticker, data_json FROM fundamentals_cache WHERE ticker IN ({placeholders})",
                tickers,
            ).fetchall()
        return {r["ticker"]: json.loads(r["data_json"]) for r in rows}

    # ── Position stops ────────────────────────────────────────────────────────

    def set_position_stop(
        self,
        ticker: str,
        stop_pct: float | None = None,
        take_profit_pct: float | None = None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO position_stops (ticker, stop_pct, take_profit_pct, set_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(ticker) DO UPDATE SET "
                "stop_pct = excluded.stop_pct, take_profit_pct = excluded.take_profit_pct, set_at = excluded.set_at",
                (ticker, stop_pct, take_profit_pct, datetime.utcnow().isoformat()),
            )

    def clear_position_stop(self, ticker: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM position_stops WHERE ticker = ?", (ticker,))

    def get_position_stops(self) -> dict[str, dict]:
        """Return {ticker: {stop_pct, take_profit_pct}} for all stored positions."""
        with self._conn() as conn:
            rows = conn.execute("SELECT ticker, stop_pct, take_profit_pct FROM position_stops").fetchall()
        return {
            r["ticker"]: {
                "stop_pct": float(r["stop_pct"]) if r["stop_pct"] is not None else None,
                "take_profit_pct": float(r["take_profit_pct"]) if r["take_profit_pct"] is not None else None,
            }
            for r in rows
        }

    def get_effective_stops(self) -> dict[str, dict]:
        """Stops for held positions, falling back to the level the fund decided
        at buy time when none was explicitly persisted.

        Positions bought under older code never had their stop_loss_pct written
        to position_stops. This recovers them from the most recent recommendation
        action carrying a stop/take-profit, so stop checks aren't silently blind
        to those holdings. Explicit position_stops always take precedence.
        """
        import json as _json

        stops = self.get_position_stops()
        held = {p.ticker for p in self.get_positions()}
        missing = held - {t for t, lv in stops.items() if lv.get("stop_pct") is not None}
        if not missing:
            return stops

        with self._conn() as conn:
            rows = conn.execute(
                "SELECT actions_json FROM recommendations ORDER BY timestamp DESC"
            ).fetchall()
        for r in rows:
            if not missing:
                break
            try:
                actions = _json.loads(r["actions_json"])
            except Exception:
                continue
            for a in actions:
                tk = (a.get("ticker") or "").upper()
                if tk in missing and (a.get("stop_loss_pct") or a.get("take_profit_pct")):
                    stops[tk] = {
                        "stop_pct": a.get("stop_loss_pct"),
                        "take_profit_pct": a.get("take_profit_pct"),
                        "from_recommendation": True,
                    }
                    missing.discard(tk)
        return stops

    # ── Helpers ───────────────────────────────────────────────────────────────

    def is_initialised(self) -> bool:
        # The cash row, not its sign: a book that spent to exactly 0.00 read as
        # uninitialised, refused `fund fill` for the sell that would refund it,
        # and let `fund init` add the full capital on top of its positions.
        with self._conn() as conn:
            return conn.execute("SELECT 1 FROM cash WHERE id = 1").fetchone() is not None

    def initialise(self, capital_sek: float) -> None:
        if self.is_initialised():
            raise RuntimeError("Portfolio already initialised — use 'fund status' to inspect.")
        self.set_cash(capital_sek)

    # Fund state + history — wiped on reset. Market-data caches are NOT in this
    # list (they're regime-neutral and expensive to refetch).
    _STATE_TABLES = (
        "positions",
        "transactions",
        "recommendations",
        "nav_history",
        "cash_flows",
        "decision_outcomes",
        "learnings",
        "position_stops",
        "news_triggers",
        "daily_price_alerts",
        "position_alerts",
        "app_meta",
        # Left behind, every Montrose row booked before stayed "decided" against
        # the emptied ledger and was never offered again; the old book's open
        # reviews and earnings heads-ups outlived it too. report_events is a
        # universe-wide experiment, not this book's state, and is kept.
        "broker_imports",
        "position_reviews",
        "earnings_checks",
    )
    _CACHE_TABLES = (
        "price_cache",
        "benchmark_cache",
        "fundamentals_cache",
        "news_cache",
    )

    def reset(self, capital_sek: float, purge_cache: bool = False) -> dict[str, int]:
        """Wipe all portfolio state + decision history and re-initialise to a
        fresh `capital_sek` balance, as if the fund just started.

        Market-data caches (prices, benchmark, fundamentals, news) are preserved
        by default since they're regime-neutral and costly to refetch; pass
        purge_cache=True to clear those too.

        Returns {table: rows_deleted} for reporting.
        """
        tables = list(self._STATE_TABLES)
        if purge_cache:
            tables += list(self._CACHE_TABLES)

        deleted: dict[str, int] = {}
        with self._conn() as conn:
            for t in tables:
                cur = conn.execute(f"DELETE FROM {t}")
                deleted[t] = cur.rowcount
            # Reset cash to the fresh baseline (single-row table).
            conn.execute("DELETE FROM cash")
            conn.execute("INSERT INTO cash (id, balance_sek) VALUES (1, ?)", (capital_sek,))
        return deleted
