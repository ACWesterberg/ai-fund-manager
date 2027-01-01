"""Add account: a broker account becomes a book, from Montrose, a screenshot or a file.

A screenshot or file is only read here; what was read comes back as rows the owner
checks, and nothing is stored until they send those rows. Montrose is asked only when
the owner presses for its list. The booking itself is `accounts.create_account`.
"""
from __future__ import annotations

import csv
import io
import time
from dataclasses import dataclass, field

from fundmgr.vision.portfolio_photo import to_float

SOURCES = (("montrose", "Montrose", "Read from your login. Kept in step every 30 minutes."),
           ("photo", "A screenshot", "Of any broker. You check what was read."),
           ("file", "A file", "CSV or JSON export."),
           ("hand", "By hand", "One line for each holding."))
HAND_ROWS = 5
BENCHMARKS = (("", "Picked from the holdings"), ("^OMX", "OMXS30 (Swedish shares)"),
              ("URTH", "MSCI World (the rest)"))
MAX_ROWS = 200
MAX_NAME = 60
MAX_FILE_BYTES = 2 * 1024 * 1024
FIELDS = ("name", "ticker", "shares", "cost", "isin")


@dataclass
class Row:
    name: str = ""
    ticker: str = ""
    shares: str = ""
    cost: str = ""                   # average cost of one share, in SEK
    isin: str = ""
    keep: bool = True
    note: str = ""
    error: str = ""


@dataclass
class Draft:
    source: str = ""
    name: str = ""
    benchmark: str = ""
    rows: list[Row] = field(default_factory=list)
    cash: str = ""
    warnings: list[str] = field(default_factory=list)
    account: str = ""                # the Montrose account chosen
    listed: list[dict] | None = None
    errors: dict[str, str] = field(default_factory=dict)
    problem: str = ""
    problem_title: str = ""

    @property
    def ready(self) -> bool:
        """Whether there is something to add, so the page can ask for the name."""
        return bool(self.rows) or bool(self.listed)

    def fail(self, title: str, text: str) -> Draft:
        self.problem_title, self.problem = title, text
        return self


# ── Files ─────────────────────────────────────────────────────────────────────

# Column headings, with everything but letters and digits taken out.
_COLUMNS = {
    "yahoo_ticker": ("yahooticker", "yahoo"),
    "ticker": ("ticker", "symbol", "kortnamn", "shortname"),
    "name": ("name", "namn", "instrument", "värdepapper", "security", "benämning", "company", "bolag"),
    "isin": ("isin", "isinkod", "isincode"),
    "shares": ("shares", "quantity", "qty", "antal", "volume", "volym", "units", "antalaktier"),
    "avg_cost_sek": ("avgcostsek", "gavsek", "averagepricesek", "averagecostsek", "avgpricesek"),
    "avg_cost": ("gav", "avgcost", "averagecost", "averageprice", "avgprice", "inköpskurs", "snittkurs"),
    "cost_value_sek": ("costvaluesek", "inköpsvärdesek", "inkopsvarde", "inköpsvärde", "anskaffningsvärde",
                       "anskaffningsvärdesek", "acquisitionvaluesek", "purchasevaluesek"),
    "currency": ("currency", "valuta"),
}


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _key(heading: str) -> str:
    return "".join(ch for ch in heading.casefold() if ch.isalnum())


def read_csv(text: str) -> list[dict]:
    """The rows of a broker's export, under the names `accounts.parse_snapshot` knows."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("The file is empty.")
    separator = max(";\t,", key=lines[0].count)
    table = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=separator))
    headings = [_key(h) for h in table[0]]
    found = {}
    for wanted, names in _COLUMNS.items():
        at = next((headings.index(n) for n in names if n in headings), None)
        if at is not None:
            found[wanted] = at
    if "shares" not in found or not {"ticker", "yahoo_ticker", "name", "isin"} & set(found):
        raise ValueError("The first line has to name the columns, with at least a name or ticker "
                         "and a number of shares.")
    rows = []
    for cells in table[1:]:
        row = {k: cells[at].strip() for k, at in found.items() if at < len(cells)}
        native = row.pop("avg_cost", "")
        # A cost without a currency in its heading is in the share's own.
        if native and not row.get("avg_cost_sek") and row.get("currency", "SEK").upper() in ("", "SEK"):
            row["avg_cost_sek"] = native
        rows.append(row)
    return rows


def read_file(name: str, raw: bytes) -> dict:
    """A snapshot from a file, as `accounts.parse_snapshot` returns it."""
    from fundmgr import accounts
    if raw[:4] == b"PK\x03\x04" or raw[:4] == b"\xd0\xcf\x11\xe0":
        raise ValueError("That is an Excel file. Save it as CSV and choose that instead.")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("The file is larger than 2 MB, which is more than a list of holdings.")
    text = _decode(raw)
    is_json = name.lower().endswith(".json") or text.lstrip()[:1] in ("{", "[")
    parsed = accounts.parse_snapshot(text if is_json else read_csv(text))
    if not parsed["holdings"]:
        raise ValueError("No holdings were found in the file.")
    return parsed


# ── What was read, as rows to check ───────────────────────────────────────────

def _shown(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.4f}".rstrip("0").rstrip(".")


def review(draft: Draft, parsed: dict, warnings: list[str] = ()) -> Draft:
    """Fill the draft's rows from a snapshot whose tickers have been looked up."""
    for h in parsed["holdings"][:MAX_ROWS]:
        if not h.get("shares"):
            continue
        cost = h.get("avg_cost_sek")
        missing = [w for w, v in (("ticker", h.get("ticker")), ("average cost in SEK", cost)) if not v]
        draft.rows.append(Row(
            name=h.get("name") or h.get("raw_ticker") or "", ticker=h.get("ticker") or "",
            shares=_shown(h["shares"]), cost=_shown(cost), isin=h.get("isin") or "",
            note=f"No {' and no '.join(missing)} found. Fill in, or leave it out." if missing else ""))
    draft.cash = _shown(parsed.get("cash_sek"))
    draft.name = draft.name or (parsed.get("account_name") or "")[:MAX_NAME]
    draft.warnings = [str(w) for w in warnings]
    if len(parsed["holdings"]) > MAX_ROWS:
        draft.warnings.append(f"Only the first {MAX_ROWS} rows are shown.")
    return draft


def by_hand(draft: Draft) -> Draft:
    """Empty rows to fill in. One left empty is left out without a word."""
    draft.rows = [Row() for _ in range(HAND_ROWS)]
    return draft


def from_file(draft: Draft, name: str, raw: bytes) -> Draft:
    from fundmgr import accounts
    try:
        parsed = read_file(name, raw)
        parsed["holdings"] = accounts.resolve_snapshot(None, parsed["holdings"])
    except ValueError as exc:
        return draft.fail("The file could not be read.", str(exc))
    return review(draft, parsed)


def from_photos(draft: Draft, images: list[bytes]) -> Draft:
    from fundmgr.vision import portfolio_photo
    try:
        read = portfolio_photo.extract_holdings(images)
    except portfolio_photo.PhotoExtractionError as exc:
        text = "The app has no OpenAI key, which it needs to read images." \
            if "OPENAI_API_KEY" in str(exc) else str(exc)
        return draft.fail("The screenshot could not be read.", text)
    return review(draft, read, read.get("warnings") or [])


# Kept a few minutes, so a missing name does not ask Montrose for the list again.
_LIST_SECONDS = 600
_listed: tuple[float, list[dict]] | None = None


def montrose_list(draft: Draft, fresh: bool = False) -> Draft:
    """The accounts behind the Montrose login. Asks Montrose, so only on a press."""
    global _listed
    from fundmgr import accounts
    from fundmgr.broker import montrose
    if not fresh and _listed and time.monotonic() - _listed[0] < _LIST_SECONDS:
        draft.listed = _listed[1]
        return draft
    try:
        rows = accounts.montrose_accounts()
    except montrose.LoginRequired:
        return draft.fail("Montrose needs a new login.",
                          "Send /montrose_login to the bot on Telegram, sign in with BankID, then list them again.")
    except Exception as exc:
        return draft.fail("Montrose did not answer.", str(exc)[:200] or "Try again in a moment.")
    _listed = (time.monotonic(), rows)
    draft.listed = rows
    if not rows:
        draft.fail("No accounts were found.", "Montrose answered, but listed nothing behind this login.")
    return draft


# ── The form that adds it ─────────────────────────────────────────────────────

def read_form(form: dict[str, str]) -> Draft:
    """What was sent, with what is wrong named beside its field."""
    draft = Draft(source=form.get("source", ""), name=" ".join(form.get("name", "").split()),
                  benchmark=form.get("benchmark", ""), cash=form.get("cash", "").strip(),
                  account=form.get("montrose_account", ""))
    if draft.benchmark not in dict(BENCHMARKS):
        draft.benchmark = ""
    if draft.source == "montrose":
        if not draft.account:
            draft.errors["account"] = "Choose an account."
    else:
        if not draft.name:
            draft.errors["name"] = "Give the account a name."
        _read_rows(draft, form)
    if len(draft.name) > MAX_NAME:
        draft.errors["name"] = f"At most {MAX_NAME} characters."
    return draft


def _read_rows(draft: Draft, form: dict[str, str]) -> None:
    for i in range(MAX_ROWS):
        if f"r{i}_shares" not in form:
            break
        row = Row(**{k: form.get(f"r{i}_{k}", "").strip() for k in FIELDS}, keep=f"r{i}_keep" in form)
        row.ticker = row.ticker.upper()
        draft.rows.append(row)
        if draft.source == "hand":
            row.keep = any((row.name, row.ticker, row.shares, row.cost))
        if not row.keep:
            continue
        wrong = [word for word, ok in (
            ("ticker", bool(row.ticker) and " " not in row.ticker),
            ("shares", (to_float(row.shares) or 0) > 0),
            ("average cost", (to_float(row.cost) or 0) > 0)) if not ok]
        if wrong:
            row.error = f"Check the {' and the '.join(wrong)}, or leave the row out."
    kept = [r for r in draft.rows if r.keep]
    if not kept:
        draft.errors["rows"] = "Fill in at least one holding." if draft.source == "hand" \
            else "Keep at least one holding."
    elif any(r.error for r in kept):
        draft.errors["rows"] = "Some rows need a look."
    else:
        seen: set[str] = set()
        for row in kept:
            if row.ticker in seen:
                row.error = f"{row.ticker} is on two rows. Add them together, or leave one out."
                draft.errors["rows"] = "Some rows need a look."
            seen.add(row.ticker)
    if draft.cash and to_float(draft.cash) is None:
        draft.errors["cash"] = "Write the cash as a number, or leave it empty."


def pick_benchmark(rows: list[Row]) -> str:
    """The same choice as for a Montrose account: OMXS30 when at least half is Swedish."""
    from fundmgr import paper
    value = {id(r): (to_float(r.shares) or 0) * (to_float(r.cost) or 0) for r in rows}
    swedish = sum(value[id(r)] for r in rows if r.ticker.endswith(".ST"))
    return "^OMX" if swedish >= sum(value.values()) / 2 else paper.DEFAULT_BENCHMARK


def create(draft: Draft) -> tuple[str, str, list[str]]:
    """Book it. Returns (slug, name, what was left out). ValueError says what is wrong."""
    from fundmgr import accounts, paper
    if draft.source == "montrose":
        slug, log = accounts.create_from_montrose(draft.account, name=draft.name or None,
                                                  benchmark=draft.benchmark or None)
    else:
        kept = [r for r in draft.rows if r.keep]
        snapshot = {"cash_sek": to_float(draft.cash), "holdings": [
            {"raw_ticker": "", "ticker": r.ticker, "name": r.name, "isin": r.isin,
             "shares": to_float(r.shares), "avg_cost_sek": to_float(r.cost)} for r in kept]}
        slug, log = accounts.create_account(
            draft.name, snapshot, benchmark=draft.benchmark or pick_benchmark(kept),
            source={"photo": "screenshot", "hand": "by hand"}.get(draft.source, "file"))
    meta, _store = paper.open_portfolio(slug)
    return slug, meta["name"], [line.removeprefix("⚠").strip() for line in log if line.startswith("⚠")]
