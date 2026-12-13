"""Piotroski's F-score: nine yes/no tests of whether a company's finances improved.

The screener reads quality as levels at one moment (ROE above 20%, margin above
15%). The F-score asks a different question, mostly about direction between the
last two fiscal years: is it profitable, is the profit backed by cash, did
leverage fall, did it avoid issuing shares, did margins and asset use improve.
Piotroski (2000) used it to separate the cheap stocks that recover from the
ones that are cheap for a reason; 8–9 is strong, 0–2 weak.

Read from the annual statements yfinance already serves, with the two rules
`statements.py` works by: never guess a row label, never fabricate a ratio.
So a test whose rows are missing is **unknown**, not failed, and the result
says how many of the nine could be answered. A bank has no current ratio and
no gross margin; scoring it 0 on those would mark every bank down for being a
bank.

Choices the paper leaves open, or that the data forces:
  • Return on assets uses year-end assets for both years. The paper divides by
    assets at the start of the year, which needs a third balance sheet and
    loses the names Yahoo gives only two for.
  • Long-term debt must come from the same row in both years. Yahoo fills
    "Long Term Debt" for some years and the lease-inclusive row for others
    (ZAP.OL), and a ratio across the two is a change of definition.
  • No debt in either year passes the leverage test: it cannot fall from zero.
  • A share count up to 1% higher still passes "no new shares". Incentive
    programmes move it a little every year (ZAP.OL: +0.09% in 2025), and the
    test is about raising capital.

`as_of` makes it point-in-time: only a fiscal year that ended at least
`REPORT_LAG_DAYS` earlier is used, so a ranking replayed for July does not read
a year-end report as if it were out on 1 January.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from fundmgr.data.statements import _ROWS, _num, _ratio

REPORT_LAG_DAYS = 90
SHARE_TOLERANCE = 0.01
# A prior year must end about twelve months before the current one; a changed
# fiscal year end would otherwise compare twelve months with six or eighteen.
YEAR_GAP_DAYS = (330, 400)

TESTS: dict[str, str] = {
    "profit": "Net income positive",
    "cash_flow": "Operating cash flow positive",
    "roa_up": "Return on assets higher than the year before",
    "cash_over_profit": "Operating cash flow above net income",
    "less_debt": "Long-term debt lower relative to assets",
    "more_liquid": "Current ratio higher",
    "no_new_shares": "No new shares issued",
    "margin_up": "Gross margin higher",
    "turnover_up": "Revenue higher relative to assets",
}

_FSCORE_ROWS: dict[str, tuple[str, ...]] = {
    "current_assets": ("Current Assets",),
    "current_liabilities": ("Current Liabilities",),
    "long_term_debt": ("Long Term Debt And Capital Lease Obligation", "Long Term Debt"),
    "gross_profit": ("Gross Profit",),
    "shares": ("Ordinary Shares Number", "Share Issued"),
}


@dataclass(frozen=True)
class FScore:
    score: int                       # tests passed
    known: int                       # tests that could be answered, of nine
    tests: dict[str, bool | None]    # None = the statements do not say
    year_end: str
    prior_year_end: str

    @property
    def label(self) -> str:
        return f"{self.score}/{self.known}"

    @property
    def share(self) -> float | None:
        """Passed over answered, for comparing names with different coverage."""
        return self.score / self.known if self.known else None


def _labels(key: str) -> tuple[str, ...]:
    return _FSCORE_ROWS.get(key) or _ROWS.get(key, ())


def _pair(frame, key: str, now, before) -> tuple[float | None, float | None]:
    """A row's value in both years, from the first label that has both."""
    if frame is None or getattr(frame, "empty", True):
        return None, None
    for label in _labels(key):
        try:
            if label not in frame.index or now not in frame.columns or before not in frame.columns:
                continue
            a, b = _num(frame.loc[label, now]), _num(frame.loc[label, before])
        except Exception:
            continue
        if a is not None and b is not None:
            return a, b
    return None, None


def _iso(column) -> str:
    return column.date().isoformat() if hasattr(column, "date") else str(column)[:10]


def fiscal_years(frames: dict, as_of: str | None = None):
    """(latest usable year-end column, the one a year before it), or None."""
    balance = frames.get("balance")
    if balance is None or getattr(balance, "empty", True):
        return None
    cutoff = None
    if as_of:
        cutoff = (date.fromisoformat(as_of) - timedelta(days=REPORT_LAG_DAYS)).isoformat()
    try:
        columns = sorted(balance.columns, reverse=True)
    except Exception:
        return None
    for now in columns:
        if cutoff and _iso(now) > cutoff:
            continue
        for before in columns:
            gap = (date.fromisoformat(_iso(now)) - date.fromisoformat(_iso(before))).days
            if YEAR_GAP_DAYS[0] <= gap <= YEAR_GAP_DAYS[1]:
                assets_now, assets_before = _pair(balance, "total_assets", now, before)
                if assets_now and assets_before:
                    return now, before
    return None


def _higher(now: float | None, before: float | None) -> bool | None:
    return None if now is None or before is None else now > before


def compute(frames: dict, as_of: str | None = None) -> FScore | None:
    """The F-score from annual statement frames; None without two comparable years."""
    years = fiscal_years(frames, as_of)
    if years is None:
        return None
    now, before = years
    balance, income, cashflow = frames.get("balance"), frames.get("income"), frames.get("cashflow")

    assets, assets_0 = _pair(balance, "total_assets", now, before)
    net, net_0 = _pair(income, "net_income", now, before)
    revenue, revenue_0 = _pair(income, "revenue", now, before)
    gross, gross_0 = _pair(income, "gross_profit", now, before)
    cfo, _ = _pair(cashflow, "operating_cash_flow", now, before)
    debt, debt_0 = _pair(balance, "long_term_debt", now, before)
    cur_assets, cur_assets_0 = _pair(balance, "current_assets", now, before)
    cur_liab, cur_liab_0 = _pair(balance, "current_liabilities", now, before)
    shares, shares_0 = _pair(balance, "shares", now, before)

    if debt is None:
        less_debt = None
    elif debt == 0 and debt_0 == 0:
        less_debt = True
    else:
        # Lower is better here, so the comparison runs the other way round.
        less_debt = _higher(_ratio(debt_0, assets_0), _ratio(debt, assets))

    tests: dict[str, bool | None] = {
        "profit": None if net is None else net > 0,
        "cash_flow": None if cfo is None else cfo > 0,
        "roa_up": _higher(_ratio(net, assets), _ratio(net_0, assets_0)),
        "cash_over_profit": None if cfo is None or net is None else cfo > net,
        "less_debt": less_debt,
        "more_liquid": _higher(_ratio(cur_assets, cur_liab), _ratio(cur_assets_0, cur_liab_0)),
        "no_new_shares": (None if not shares or not shares_0
                          else shares <= shares_0 * (1 + SHARE_TOLERANCE)),
        "margin_up": _higher(_ratio(gross, revenue), _ratio(gross_0, revenue_0)),
        "turnover_up": _higher(_ratio(revenue, assets), _ratio(revenue_0, assets_0)),
    }
    answered = [v for v in tests.values() if v is not None]
    return FScore(score=sum(answered), known=len(answered), tests=tests,
                  year_end=_iso(now), prior_year_end=_iso(before))


def fetch_frames(ticker: str) -> dict:
    """The three annual statements. `statements.fetch_frames` also pulls the
    three quarterly ones, which nothing here reads: half the requests, and
    Yahoo throttles by the request."""
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
    except Exception:
        return {}

    def _get(name):
        try:
            return getattr(t, name)
        except Exception:
            return None

    return {"balance": _get("balance_sheet"), "income": _get("income_stmt"),
            "cashflow": _get("cashflow")}


def fetch(ticker: str, as_of: str | None = None) -> FScore | None:
    """Fetch the statements and score them. None when Yahoo has no two years."""
    return compute(fetch_frames(ticker), as_of)
