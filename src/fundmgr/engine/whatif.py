"""
What-if portfolio generation — "what would a fresh portfolio look like today?"

Runs a fund profile's full decision pipeline against a synthetic all-cash
portfolio so the model builds a portfolio from scratch under the same mandate,
universe, risk limits and learnings as the real weekly run. Each profile is one
of the existing config/*.yaml files, so the mandate and universe always travel
together (the Buffett screen brings its curated universe, the Nordic fund its
own, etc.).

Market data comes from the profile's own price/fundamentals/sentiment caches —
the same data the fund's last weekly run saw — so no bulk refetch is needed and
a what-if run costs only the LLM calls. The model can be sampled N times with
majority-vote consensus (call_llm_consensus), letting the model effectively
argue with itself before settling on a portfolio.

Results are written as JSON under data/whatif/ and NEVER into any fund
database: no recommendation rows, no outcome seeds, no NAV points, so the
learning/calibration loop never sees hypothetical trades.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from fundmgr import regions, styles
from fundmgr.config import CONFIG_DIR, DATA_DIR, AppConfig, get_enabled_tickers, load_config
from fundmgr.data.benchmark import fetch_and_cache_benchmark
from fundmgr.data.fundamentals import fetch_and_cache_fundamentals
from fundmgr.data.fundamentals import apply_to_features
from fundmgr.data.news import attach_sentiment_to_features
from fundmgr.data.prices import build_all_features, fetch_and_cache_prices
from fundmgr.data.screener import screen
from fundmgr.data.universe_selection import tickers_for_feature_build
from fundmgr.engine.client import call_llm_consensus
from fundmgr.engine.prompt import build_prompt
from fundmgr.guardrails.rules import apply_guardrails
from fundmgr.state.models import PortfolioSnapshot
from fundmgr.state.store import Store

logger = logging.getLogger(__name__)

WHATIF_DIR = DATA_DIR / "whatif"

# Models offered in the dashboard dropdown. First element of each tuple is the
# provider expected by engine.client; the label is what the UI shows.
MODEL_OPTIONS: list[dict] = [
    {"provider": "openai",    "model_id": "gpt-5.6-sol",     "label": "GPT-5.6-sol"},
    {"provider": "openai",    "model_id": "gpt-5.5",         "label": "GPT-5.5"},
    {"provider": "anthropic", "model_id": "claude-opus-5-5",  "label": "Claude Opus 5.5"},
    {"provider": "anthropic", "model_id": "claude-fable-5-2", "label": "Claude Fable 5.2"},
    {"provider": "anthropic", "model_id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5"},
]

# What a generation goes through, in order, with the words a page shows for each.
# "refresh" and "macro" are skipped when the run was asked to do without them.
STAGES: dict[str, str] = {
    "screen": "Screen the universe",
    "refresh": "Refresh prices and news",
    "macro": "Read the macro picture",
    "model": "Ask the model",
    "rules": "Apply the rules",
}

MAX_RUNS = 5  # cap on consensus samples per what-if generation

# Deployment directive appended to the user message when the full-deploy toggle
# is on. The rendered risk-limits block already carries the lifted caps; this
# states the intent in words so the model doesn't hedge into cash anyway.
# run_id is generated as whatif-<date>-<hex>; anchor a matching pattern so a
# value arriving from a URL can never escape WHATIF_DIR.
_RUN_ID_RE = re.compile(r"^whatif-\d{4}-\d{2}-\d{2}-[0-9a-f]{6}$")

_FULL_DEPLOY_DIRECTIVE = (
    "\n\n## Deployment Instruction\n"
    "Deploy the ENTIRE amount in this single run. Hold no cash back: the cash "
    "target is 0% and there is no staged-entry turnover cap. Size positions so "
    "the approved buys account for essentially all of NAV. Do not phase in over "
    "future runs — this is a one-shot allocation of the full amount."
)


# Opt-in, because a what-if is usually a sketch: asking for the plan costs
# output tokens and only earns its keep if the result might become a real
# sleeve. Wording mirrors the sleeve review's block — that is the prompt these
# fields were designed against, and the two should not drift apart.
_MONITORING_PLAN_DIRECTIVE = (
    "\n\n## Monitoring Plan\n"
    "Every name you open must arrive with its monitoring plan: kill_criterion, "
    "add_criterion, target_price, max_weight_pct and tranche_pct, plus "
    "next_earnings where you know it. These are not paperwork — if this book is "
    "ever run for real, the daily watches and the add gates read them, and a "
    "position without them is one nothing can watch and nothing can later "
    "justify adding to. Write both criteria so they could be checked against a "
    "report or a headline rather than re-argued: name the metric and the level. "
    "Set target_price in the stock's own trading currency, at the level your "
    "thesis actually implies, since the expected return it gives is what any "
    "later add is measured against."
)

# A free-text instruction for one run, for the tilt no bucket captures
# ("lean towards founder-led businesses", "nothing that IPO'd in the last year").
# Bounded so a pasted essay cannot crowd out the universe it is meant to steer.
MAX_STYLE_BRIEF = 1000

_STYLE_BRIEF_HEADER = (
    "\n\n## Additional Brief\n"
    "The operator added this instruction for this run. It shapes what you pick "
    "*within* the mandate and the limits above — it does not relax either, and "
    "the guardrails are unchanged by it. Where it conflicts with the mandate, "
    "the mandate wins and you say so in your notes.\n\n"
)

# Carried from each action into the stored result when the plan was requested.
_PLAN_FIELDS = (
    "kill_criterion", "add_criterion", "target_price",
    "max_weight_pct", "tranche_pct", "next_earnings",
)


def list_profiles() -> list[dict]:
    """Fund profiles = the config/*.yaml files. Each bundles mandate + universe
    + risk limits, so selecting a profile can never mix e.g. the Buffett mandate
    with the Nordic universe."""
    profiles = []
    for path in sorted(CONFIG_DIR.glob("config*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text()) or {}
        except Exception:
            continue
        llm = raw.get("llm", {})
        risk = raw.get("risk", {})
        min_trade = float(risk.get("min_trade_sek", 2500))
        max_pos_pct = float(risk.get("max_position_pct", 18))
        profiles.append({
            "config": path.name,
            "name": raw.get("name") or path.stem.replace("config_", "").replace("config", "main"),
            "mandate": Path(raw.get("mandate_path", "config/mandate.md")).name,
            "universe": Path(raw.get("universe_path", "config/universe.csv")).name,
            "benchmark": raw.get("benchmark", ""),
            "capital_sek": raw.get("capital_sek", 0),
            "default_provider": llm.get("provider", "openai"),
            "default_model": llm.get("model_id", ""),
            "default_n_samples": llm.get("n_samples", 1),
            # Smallest amount that still supports a max-weight position clearing
            # the min trade size — the form warns below this.
            "min_amount_sek": round(min_trade / (max_pos_pct / 100)) if max_pos_pct > 0 else round(min_trade),
            "staged_turnover_pct": float(risk.get("cold_start_turnover_pct", 50)),
        })
    return profiles


def load_profile_config(config_name: str) -> AppConfig:
    """Resolve a profile config by bare filename only — no path components —
    so the web layer can pass user input through safely."""
    if Path(config_name).name != config_name or not config_name.endswith(".yaml"):
        raise ValueError(f"Invalid profile config name: {config_name!r}")
    path = CONFIG_DIR / config_name
    if not path.exists():
        raise ValueError(f"Unknown profile config: {config_name!r}")
    return load_config(path)


def _build_features_from_cache(cfg: AppConfig, store: Store) -> tuple[dict, int]:
    """Compute TickerFeatures for every universe ticker that has cached price
    history in this profile's store. Returns (features, universe_size)."""
    tickers = get_enabled_tickers(cfg.universe_path)
    feature_tickers = tickers_for_feature_build(tickers, [], store)
    fetch_result = {t.yahoo_ticker: True for t in feature_tickers}
    features = build_all_features(feature_tickers, store, cfg, fetch_result)
    apply_to_features(features, store)
    since_news = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    attach_sentiment_to_features(features, store, since_date=since_news)
    return features, len(tickers)


def refresh_candidates(
    cfg: AppConfig, store: Store, candidates: dict
) -> tuple[dict, dict]:
    """Refetch prices, fundamentals and news for the screened candidates only.

    A what-if is triggered on demand and read from the profile's caches, which
    the fund last filled on its weekly run — up to six days stale, and on the
    global profiles far worse, since 17k tickers rotate through a 2.5k weekly
    price budget over eight weeks. A portfolio built for "today" on prices from
    a fortnight ago is not the thing the user asked for.

    Refreshing the whole universe is not the answer either: on the global
    profiles that is 17k fetches for one what-if. The screened candidates are
    the only tickers the model is ever shown, so those are the ones refreshed —
    around a hundred, seconds rather than hours.

    The honest limit: candidates are *selected* on cached data, so a name that
    would have screened in on fresh prices can still be missed. What the model
    sees is current; what it was offered was chosen a few days ago.

    Returns (features, report).
    """
    tickers = _universe_subset(cfg, set(candidates))
    symbols = [t.yahoo_ticker for t in tickers]
    report: dict = {"tickers": len(symbols)}
    if not tickers:
        return candidates, report

    fetch_result = fetch_and_cache_prices(tickers, store, cfg.data.lookback_days, force_refresh=True)
    report["prices_ok"] = sum(1 for v in fetch_result.values() if v)

    try:
        stale = store.get_stale_fundamentals_tickers(symbols, ttl_days=7)
        report["fundamentals_refreshed"] = (
            fetch_and_cache_fundamentals(symbols, store, ttl_days=7, max_workers=12) if stale else 0
        )
    except Exception as exc:
        logger.warning("What-if: fundamentals refresh failed: %s", exc)
        report["fundamentals_refreshed"] = 0

    try:
        report["benchmark_ok"] = bool(
            fetch_and_cache_benchmark(store, cfg.benchmark, cfg.data.lookback_days, True)
        )
    except Exception as exc:
        logger.warning("What-if: benchmark refresh failed: %s", exc)
        report["benchmark_ok"] = False

    # Rebuild features over the refreshed rows.
    features = build_all_features(tickers, store, cfg, fetch_result)
    apply_to_features(features, store)
    since_news = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    attach_sentiment_to_features(features, store, since_date=since_news)
    return features, report


def _universe_subset(cfg: AppConfig, symbols: set[str]) -> list:
    return [t for t in get_enabled_tickers(cfg.universe_path) if t.yahoo_ticker in symbols]


def _freshness(features: dict) -> dict:
    ages = sorted(f.data_age_trading_days for f in features.values())
    if not ages:
        return {"median_age_days": None, "max_age_days": None, "stale_count": 0}
    return {
        "median_age_days": ages[len(ages) // 2],
        "max_age_days": ages[-1],
        "stale_count": sum(1 for f in features.values() if f.is_stale),
    }


def deployment_floors(cfg: AppConfig) -> tuple[float, float]:
    """(hard_floor, comfortable_floor) in SEK for the amount being placed.

    Below the hard floor no trade can clear risk.min_trade_sek at all. Below the
    comfortable floor a position sized at the max single-name weight still comes
    out under the min trade size, so the book degenerates to a couple of names.
    """
    hard = cfg.risk.min_trade_sek
    comfortable = (
        cfg.risk.min_trade_sek / (cfg.risk.max_position_pct / 100)
        if cfg.risk.max_position_pct > 0 else hard
    )
    return hard, comfortable


def generate_whatif(
    config_name: str,
    provider: str | None = None,
    model_id: str | None = None,
    n_runs: int = 1,
    include_macro: bool = True,
    capital_sek: float | None = None,
    deploy_full: bool = False,
    refresh_prices: bool = True,
    monitoring_plan: bool = False,
    region_targets: dict[str, float] | None = None,
    region_tolerance_pct: float | None = None,
    style_targets: dict[str, float] | None = None,
    style_tolerance_pct: float | None = None,
    style_brief: str = "",
    progress: Callable[[str, int, int], None] | None = None,
) -> dict:
    """
    Generate a hypothetical from-scratch portfolio for one fund profile.

    provider/model_id override the profile's configured LLM (both or neither);
    n_runs sets consensus sampling (1 = single shot).

    capital_sek overrides how much is being placed (defaults to the profile's
    own capital). deploy_full puts the whole amount to work in this one run —
    it lifts the staged-entry turnover cap to 100% and drops the cash floor to
    zero, so the result is a fully-invested book rather than a first tranche.

    refresh_prices refetches prices, fundamentals and news for the screened
    candidates before the model sees them, so an on-demand what-if is built on
    today's market rather than the profile's last weekly run. Turn it off for a
    fast, cache-only run.

    monitoring_plan asks each opened name for its kill criterion, add criterion,
    target price and sizing plan — the fields a live sleeve is watched by. Off
    by default: it costs output tokens and only pays off for a run you might
    promote. promote_to_sleeve() works either way but says so when they're
    missing.

    region_targets holds the book to a geographic mix ({region code: % of NAV},
    see fundmgr.regions) — the screener reserves candidate slots per region, the
    prompt states the brief, and the guardrails reject a buy past a region's
    ceiling. Only the ceiling is enforced; a region the run leaves short is
    reported in the result rather than filled, since nothing can force a buy.

    style_targets does the same over risk/quality character (fundmgr.styles), so
    a run can be asked for "40% Buffett-style compounders and 20% higher-risk
    names" within one mandate. It selects inside the profile's own universe: a
    Global run asking for quality gets the best-scoring quality names in the
    global universe, never names imported from the Buffett screen. A style is a
    reading of fundamentals rather than a fact, so names without them are
    `unclassified` — counted against no target and blocked by none, which the
    result and the prompt both say out loud.

    style_brief is free text appended to the prompt for the tilt no bucket
    captures. It steers selection within the mandate; it relaxes nothing.

    progress(stage, done, total) is called as each of STAGES begins, and during
    "model" as each run comes back. Raising from it abandons the generation, and
    nothing is stored: that is how one is stopped. Model calls already sent are
    waited for and thrown away, since they cannot be called back.

    Blocking — call from a background thread in the web layer.
    """
    started = time.time()
    tell = progress or (lambda stage, done, total: None)
    n_runs = max(1, min(MAX_RUNS, int(n_runs)))

    cfg = load_profile_config(config_name)
    profile_name = cfg.display_name
    profile_capital = cfg.capital_sek

    # Model override + sample count. copy so the module-level config cache in
    # load_config callers is never mutated.
    cfg = copy.copy(cfg)
    cfg.llm = copy.copy(cfg.llm)
    if provider and model_id:
        cfg.llm.provider = provider
        cfg.llm.model_id = model_id
    cfg.llm.n_samples = n_runs

    # Amount to place
    if capital_sek is not None:
        capital_sek = float(capital_sek)
        if capital_sek <= 0:
            raise ValueError("Amount to place must be greater than 0.")
        cfg.capital_sek = capital_sek

    # Resolved before the screen, not after: the quotas below decide which names
    # the model is ever offered, and a mix applied only at guardrail time would
    # reject its way to an empty run instead of building the book asked for.
    targets = regions.clean_targets(region_targets)
    tolerance = regions.clean_tolerance(region_tolerance_pct, cfg.risk.region_tolerance_pct)
    quotas = regions.candidate_quotas(targets, cfg.screener.top_n)
    excluded_regions = regions.excluded(targets)

    style_mix = styles.clean_targets(style_targets)
    style_tolerance = styles.clean_tolerance(style_tolerance_pct, cfg.risk.style_tolerance_pct)
    style_slots = styles.candidate_quotas(style_mix, cfg.screener.top_n)
    excluded_styles = styles.excluded(style_mix)
    style_brief = (style_brief or "").strip()[:MAX_STYLE_BRIEF]

    hard_floor, comfortable_floor = deployment_floors(cfg)
    if cfg.capital_sek < hard_floor:
        raise ValueError(
            f"{cfg.capital_sek:,.0f} SEK is below this profile's minimum trade size "
            f"({hard_floor:,.0f} SEK) — no trade could clear it. Place at least "
            f"{comfortable_floor:,.0f} SEK for a workable book."
        )
    undersized = cfg.capital_sek < comfortable_floor

    tell("screen", 0, 0)
    store = Store(cfg.db_path)

    features, universe_size = _build_features_from_cache(cfg, store)
    if not features:
        raise RuntimeError(
            f"No cached price data for profile {config_name!r} — "
            "run that fund at least once (fund run) so its caches are warm."
        )

    pinned = set(cfg.screener.pinned_tickers)
    screened_features, _ = screen(
        features, set(), top_n=cfg.screener.top_n, pinned_tickers=pinned,
        region_quotas=quotas, excluded_regions=excluded_regions,
        style_quotas=style_slots, excluded_styles=excluded_styles,
    )

    refresh_report: dict = {"refreshed": False}
    if refresh_prices:
        tell("refresh", 0, 0)
        fresh, refresh_report = refresh_candidates(cfg, store, screened_features)
        refresh_report["refreshed"] = True
        if fresh:
            # Re-screen on the refreshed numbers so ordering and any staleness
            # gate reflect today, not the fund's last weekly run.
            screened_features, _ = screen(
                fresh, set(), top_n=cfg.screener.top_n, pinned_tickers=pinned,
                region_quotas=quotas, excluded_regions=excluded_regions,
                style_quotas=style_slots, excluded_styles=excluded_styles,
            )

    macro_block = ""
    if include_macro:
        tell("macro", 0, 0)
        try:
            from fundmgr.data.macro_context import (
                build_macro_block, fetch_macro_headlines, fetch_macro_indicators,
            )
            indicators = fetch_macro_indicators()
            headlines = fetch_macro_headlines(cfg.data.macro_feeds) if cfg.data.macro_feeds else []
            macro_block = build_macro_block(indicators, headlines)
        except Exception:
            macro_block = ""  # macro is context, not a hard dependency

    # Synthetic clean-slate book: the full amount in cash, zero positions.
    snap = PortfolioSnapshot(positions=[], cash_sek=cfg.capital_sek)

    effective_cfg = copy.copy(cfg)
    effective_cfg.risk = copy.copy(cfg.risk)
    effective_cfg.risk.region_targets = targets
    effective_cfg.risk.region_tolerance_pct = tolerance
    effective_cfg.risk.style_targets = style_mix
    effective_cfg.risk.style_tolerance_pct = style_tolerance
    if deploy_full:
        # Put everything to work now: no staged-entry cap, no cash held back.
        # max_cash_pct goes to 0 too, otherwise the guardrail would happily
        # approve a cash target up to the mandate's ceiling.
        effective_cfg.risk.max_turnover_pct = 100.0
        effective_cfg.risk.min_cash_pct = 0.0
        effective_cfg.risk.max_cash_pct = 0.0
    elif snap.cash_pct >= cfg.risk.cold_start_cash_threshold:
        # Staged: same cold-start turnover lift the real run would get, so this
        # reads as a realistic first tranche rather than the whole portfolio.
        effective_cfg.risk.max_turnover_pct = cfg.risk.cold_start_turnover_pct

    run_id = f"whatif-{datetime.utcnow().strftime('%Y-%m-%d')}-{uuid.uuid4().hex[:6]}"
    system_msg, user_msg, _fields = build_prompt(
        effective_cfg, snap, screened_features, store, run_id, macro_block=macro_block
    )
    if deploy_full:
        user_msg += _FULL_DEPLOY_DIRECTIVE
    if monitoring_plan:
        user_msg += _MONITORING_PLAN_DIRECTIVE
    if style_brief:
        user_msg += _STYLE_BRIEF_HEADER + style_brief

    tell("model", 0, n_runs)
    watched = {"on_sample": lambda done, total: tell("model", done, total)} if progress else {}
    decision, _raw, vote_counts, sampling = call_llm_consensus(
        system_msg, user_msg, effective_cfg, **watched)
    tell("rules", 0, 0)

    universe_tickers = {t.yahoo_ticker for t in get_enabled_tickers(cfg.universe_path)}
    guardrails = apply_guardrails(decision, snap, features, universe_tickers, effective_cfg)

    approved = {(a.ticker, a.side) for a in guardrails.approved_actions}
    name_by_ticker = {f.ticker: f.name for f in features.values()}
    region_by_ticker = regions.regions_of(features)
    style_by_ticker = styles.styles_of(features)

    actions = []
    for v in guardrails.verdicts:
        a = v.action
        feat = features.get(a.ticker)
        actions.append({
            "ticker": a.ticker,
            "name": name_by_ticker.get(a.ticker, a.ticker),
            "side": a.side,
            "target_weight_pct": a.target_weight_pct,
            "sek_estimate": round(a.sek_estimate),
            "confidence": a.confidence,
            "thesis": a.thesis,
            "stop_loss_pct": a.stop_loss_pct,
            "take_profit_pct": a.take_profit_pct,
            "votes": vote_counts.get(a.ticker) if vote_counts else None,
            "status": v.status,
            "reason": v.rejection_reason or v.clip_note or "",
            "last_price": feat.last_price if feat else None,
            "region": region_by_ticker.get(a.ticker),
            "style": style_by_ticker.get(a.ticker),
            "approved": (a.ticker, a.side) in approved,
            # Only when asked for: the model can populate these off the schema
            # descriptions alone, but an unrequested value is a guess rather
            # than an answer, and promote must not treat it as a plan.
            **({f: getattr(a, f, None) for f in _PLAN_FIELDS} if monitoring_plan else {}),
        })
    # Turnover-cap drops happen after per-action verdicts — reflect them
    for row in actions:
        if row["status"] == "APPROVED" and not row["approved"]:
            row["status"] = "DROPPED"
            row["reason"] = "Dropped by turnover cap (lower confidence than kept trades)"

    buys = [r for r in actions if r["side"] == "buy" and r["approved"]]
    invested_pct = round(sum(r["target_weight_pct"] for r in buys), 1)

    # What the mix actually came out as. Reported whether or not one was asked
    # for: a run with no target still has a geography, and seeing it is how you
    # decide whether to set one next time.
    achieved = regions.projected_exposure(
        snap, guardrails.approved_actions, region_by_ticker
    )
    region_rows = regions.mix_rows(
        targets, tolerance, achieved,
        regions.candidate_counts(regions.regions_of(screened_features)),
    )
    style_rows = styles.mix_rows(
        style_mix, style_tolerance,
        styles.projected_exposure(snap, guardrails.approved_actions, style_by_ticker),
        styles.candidate_counts(styles.styles_of(screened_features)),
    )

    result = {
        "id": run_id,
        "created_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "elapsed_s": None,  # filled below
        "profile": {
            "config": config_name,
            "name": profile_name,
            "mandate": cfg.mandate_path.name,
            "universe": cfg.universe_path.name,
            "benchmark": cfg.benchmark,
            "capital_sek": cfg.capital_sek,
        },
        "deployment": {
            "placed_sek": cfg.capital_sek,
            "profile_capital_sek": profile_capital,
            "amount_overridden": capital_sek is not None and capital_sek != profile_capital,
            "full_deploy": deploy_full,
            "turnover_cap_pct": effective_cfg.risk.max_turnover_pct,
            "min_cash_pct": effective_cfg.risk.min_cash_pct,
            "undersized": undersized,
            "comfortable_floor_sek": round(comfortable_floor),
        },
        "model": {
            "provider": cfg.llm.provider,
            "model_id": cfg.llm.model_id,
            "n_runs": n_runs,
            "reasoning_effort": cfg.llm.reasoning_effort,
        },
        "sampling": sampling,
        "consensus": vote_counts is not None,
        "monitoring_plan": monitoring_plan,
        "regions": {
            "targets": targets,
            "tolerance_pct": tolerance,
            "rows": region_rows,
            # Named, not merely visible in the table: a mix that came back short
            # is the run's main caveat, and a promoted sleeve inherits it.
            "shortfalls": regions.shortfalls(region_rows),
            "quotas": quotas,
            "excluded": sorted(excluded_regions),
        },
        "styles": {
            "targets": style_mix,
            "tolerance_pct": style_tolerance,
            "rows": style_rows,
            "shortfalls": styles.shortfalls(style_rows),
            "quotas": style_slots,
            "excluded": sorted(excluded_styles),
            # Named on the result, not just in the prompt: a style cap measures
            # only what it could classify, so a reader comparing the mix to the
            # book needs to know how much of the list had no verdict at all.
            "unclassified_candidates": styles.candidate_counts(
                styles.styles_of(screened_features)).get(styles.UNCLASSIFIED, 0),
            "brief": style_brief,
        },
        "market_summary": decision.market_summary,
        "notes": decision.notes,
        "cash_target_pct": guardrails.cash_target_pct,
        "invested_pct": invested_pct,
        "buy_count": len(buys),
        "actions": sorted(actions, key=lambda r: (not r["approved"], -r["target_weight_pct"])),
        "data": {
            "universe_size": universe_size,
            "features_from_cache": len(features),
            "candidates_to_llm": len(screened_features),
            "macro_included": bool(macro_block),
            # What was refetched for this run, so a portfolio built on stale
            # caches is never mistaken for one built on today's market.
            "refresh": refresh_report,
            **_freshness(screened_features),
        },
    }
    result["elapsed_s"] = round(time.time() - started, 1)

    tell("rules", 1, 1)  # the last chance to stop before it is stored
    write_json(WHATIF_DIR / f"{run_id}.json", result)
    return result


def load_result(run_id: str) -> dict:
    """One stored what-if by id. Raises FileNotFoundError if it has aged out."""
    # Guard the path: run_id reaches this from a URL and would otherwise be able
    # to name any json on disk.
    if not _RUN_ID_RE.match(run_id):
        raise FileNotFoundError(f"Unknown what-if run: {run_id!r}")
    path = WHATIF_DIR / f"{run_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"Unknown what-if run: {run_id!r}")
    return json.loads(path.read_text())


def promote_to_sleeve(
    run_id: str,
    name: str | None = None,
    capital_sek: float | None = None,
    execute: bool = False,
    kind: str = "live",
) -> dict:
    """Turn a stored what-if into a sleeve watched by `fund paper-track`.

    Only approved buys carry over — a rejected or turnover-dropped action is
    not part of the book the run actually proposed.

    execute=False (the default) imports the plan only, matching `fund
    paper-import`: positions appear as fills are recorded. True opens
    everything now at live prices.

    kind="paper" makes a simulated book instead of a live sleeve. It has no fills
    to wait for, so it is always opened now, whatever execute says.
    """
    from fundmgr import paper

    if kind not in ("live", "paper"):
        raise ValueError(f"A sleeve is live or paper, not {kind!r}.")
    execute = execute or kind == "paper"

    result = load_result(run_id)
    buys = [a for a in result.get("actions") or []
            if a.get("side") == "buy" and a.get("approved")]
    if not buys:
        raise ValueError("This what-if approved no buys — there is no book to promote.")

    # Built here rather than through paper.parse_structured_portfolio: that
    # function exists to translate *broker* tickers, and these are already
    # canonical Yahoo symbols read from the profile's universe.csv. Sending
    # them through the broker map would let an entry like ASML be silently
    # rewritten to a different listing than the one that was screened.
    holdings, position_meta = [], {}
    for a in buys:
        ticker = a["ticker"]
        holdings.append({
            "ticker": ticker,
            "name": a.get("name") or ticker,
            "weight_pct": a.get("target_weight_pct"),
            "thesis": a.get("thesis") or "",
            "kill_criterion": a.get("kill_criterion") or "",
            "cluster": "",
            "confidence": a.get("confidence"),
        })
        position_meta[ticker] = {
            "watch": a.get("add_criterion") or "",
            "thesis": a.get("thesis") or "",
            "bear_case": "",
            "next_earnings": a.get("next_earnings") or "",
        }

    unwatched = [h["ticker"] for h in holdings if not h["kill_criterion"]]
    profile = result.get("profile") or {}
    # Results from before 2026-08-03 have no deployment block: they placed the profile's own.
    placed = (result.get("deployment") or {}).get("placed_sek") or profile.get("capital_sek")
    capital = float(capital_sek if capital_sek is not None else placed)
    label = name or f"{profile.get('name') or 'What-if'} — {result['id']}"

    slug, log = paper.create_portfolio(
        name=label,
        capital_sek=capital,
        holdings_text=json.dumps(result, indent=2, ensure_ascii=False),
        model_label=(result.get("model") or {}).get("model_id", ""),
        benchmark=profile.get("benchmark") or paper.DEFAULT_BENCHMARK,
        holdings_override=holdings,
        position_meta=position_meta,
        kind=kind,
        execute_buys=execute,
    )

    # Both mixes travel with the book. A sleeve promoted from a 30%-Nordics,
    # 40%-quality run whose next review defaults back to "anywhere, anything"
    # would quietly undo the thing the run was generated for. Fails open: the
    # sleeve exists by the time this runs, so losing it over a remembered
    # preference would be the worse outcome — the response says what was
    # actually carried.
    region_meta = result.get("regions") or {}
    style_meta = result.get("styles") or {}
    carried: dict[str, float] = {}
    carried_styles: dict[str, float] = {}
    try:
        from fundmgr.engine import sleeve_review  # imports whatif — keep it local
        carried = regions.clean_targets(region_meta.get("targets"))
        carried_styles = styles.clean_targets(style_meta.get("targets"))
        brief = (style_meta.get("brief") or "").strip()[:MAX_STYLE_BRIEF]
        if carried or carried_styles or brief:
            _meta, store = paper.open_portfolio(slug)
            if carried:
                store.set_meta(sleeve_review.META_REGIONS, json.dumps({
                    "targets": carried,
                    "tolerance_pct": regions.clean_tolerance(
                        region_meta.get("tolerance_pct")),
                }))
            if carried_styles or brief:
                store.set_meta(sleeve_review.META_STYLES, json.dumps({
                    "targets": carried_styles,
                    "tolerance_pct": styles.clean_tolerance(
                        style_meta.get("tolerance_pct")),
                    "brief": brief,
                }))
    except Exception as exc:
        logger.warning("What-if: could not carry the allocation mix to %s: %s", slug, exc)
        carried, carried_styles = {}, {}

    return {
        "slug": slug,
        "name": label,
        "kind": kind,
        "log": log,
        "positions": len(holdings),
        "capital_sek": capital,
        "executed": execute,
        # Reported, not blocked: the monitoring plan is opt-in, so promoting
        # without one is a choice. But paper-track reads kill criteria, so a
        # sleeve missing them is one the daily watch cannot act on.
        "unwatched_tickers": unwatched,
        "region_targets": carried,
        "style_targets": carried_styles,
    }


def write_json(path: Path, value: dict) -> None:
    """Written beside and moved into place, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    beside = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}")
    beside.write_text(json.dumps(value, indent=2))
    beside.replace(path)


def list_results(limit: int = 20) -> list[dict]:
    """Past what-if results, newest first."""
    if not WHATIF_DIR.exists():
        return []
    paths = sorted(WHATIF_DIR.glob("whatif-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    results = []
    for p in paths[:limit]:
        try:
            results.append(json.loads(p.read_text()))
        except Exception:
            continue
    return results
