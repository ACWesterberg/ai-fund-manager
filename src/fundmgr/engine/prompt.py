from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fundmgr import regions, styles
from fundmgr.config import AppConfig
from fundmgr.data.benchmark import get_benchmark_return_pct
from fundmgr.data.prices import TickerFeatures
from fundmgr.state.models import Learning, PortfolioSnapshot
from fundmgr.state.store import Store


def _load_mandate(path: Path) -> str:
    return path.read_text().strip()


def _portfolio_block(
    snap: PortfolioSnapshot,
    benchmark_return: float | None,
    stop_levels: dict[str, dict] | None = None,
    features: dict[str, TickerFeatures] | None = None,
    in_sek: bool = False,
) -> str:
    lines = ["## Current Portfolio State"]
    lines.append(f"NAV: {snap.nav_sek:,.0f} SEK  |  Cash: {snap.cash_sek:,.0f} SEK ({snap.cash_pct:.1f}%)")

    bench_str = f"{benchmark_return:+.1f}%" if benchmark_return is not None else "n/a"
    lines.append(f"Benchmark return since inception: {bench_str}")
    lines.append("")

    if snap.positions:
        levels = stop_levels or {}
        feats = features or {}
        # The real book values holdings in SEK while the candidate list quotes
        # each listing in its own currency. Unlabelled, BAVA.CO read "now
        # 369.34" here and "252.40 [DKK]" there, and the model reported a
        # price discrepancy (2 Nov). Say which is which, and give the native
        # price beside a foreign holding's SEK one.
        foreign = in_sek and any((feats.get(p.ticker) and feats[p.ticker].currency != "SEK")
                                 for p in snap.positions)
        lines.append("Open positions (avg cost and price in SEK; a foreign listing's own "
                     "price in brackets — the same as its candidate-list price):"
                     if foreign else
                     "Open positions (avg cost and price in SEK):" if in_sek else "Open positions:")
        for p in sorted(snap.positions, key=lambda x: x.market_value_sek, reverse=True):
            w = snap.weight_pct(p.ticker)
            pnl = p.unrealised_pnl_pct
            row = (
                f"  {p.ticker:<16} {p.shares:>8.0f} shares  "
                f"avg {p.avg_cost_sek:>8.2f}  "
                f"now {p.current_price_sek:>8.2f}  "
                f"({pnl:+.1f}%)  weight {w:.1f}%"
            )
            # The standing levels, and whether price has already run through
            # them. Without this the model cannot tell that a winner it wants
            # to hold is sitting above a target that will keep alerting.
            lvl = levels.get(p.ticker) or {}
            stop_pct, tp_pct = lvl.get("stop_pct"), lvl.get("take_profit_pct")
            parts = []
            if stop_pct:
                parts.append(f"stop -{stop_pct:.0f}%")
            if tp_pct:
                flag = "  ← PAST TARGET" if pnl >= tp_pct else ""
                parts.append(f"target +{tp_pct:.0f}%{flag}")
            if parts:
                row += "  [" + ", ".join(parts) + "]"
            feat = feats.get(p.ticker)
            if foreign and feat and feat.currency != "SEK" and feat.last_price:
                row += f"  ({feat.currency} {feat.last_price:.2f})"
            lines.append(row)
    else:
        lines.append("No open positions — fully in cash.")

    return "\n".join(lines)


def _sector_weights_block(
    snap: PortfolioSnapshot,
    features: dict[str, TickerFeatures],
    max_sector_pct: float,
) -> str:
    """Compute current sector weights from held positions and feature sector tags."""
    if not snap.positions:
        return ""
    nav = snap.nav_sek
    if nav <= 0:
        return ""

    sector_values: dict[str, float] = {}
    unclassified = 0.0
    for p in snap.positions:
        feat = features.get(p.ticker)
        if feat and feat.sector:
            sector_values[feat.sector] = sector_values.get(feat.sector, 0.0) + p.market_value_sek
        else:
            unclassified += p.market_value_sek

    if not sector_values and not unclassified:
        return ""

    lines = [f"  Current sector exposure (cap {max_sector_pct:.0f}%):"]
    for sector, val in sorted(sector_values.items(), key=lambda x: x[1], reverse=True):
        pct = val / nav * 100
        headroom = max_sector_pct - pct
        flag = " ⚠ near cap" if headroom < 5 else ""
        lines.append(f"    {sector:<30} {pct:>5.1f}%  (headroom {headroom:.1f}%){flag}")
    if unclassified:
        lines.append(f"    {'(no sector on file)':<30} {unclassified / nav * 100:>5.1f}%  "
                     "— not a sector; not counted against the cap")
    return "\n".join(lines)


def _region_targets_block(
    cfg: AppConfig,
    snap: PortfolioSnapshot,
    features: dict[str, TickerFeatures],
) -> str:
    """The geographic mix this run is being built to, or "" when none is set.

    Rendered with the risk limits rather than as a section of its own, because
    half of it *is* a risk limit — the ceiling is enforced by the same pass that
    enforces the sector cap — and because the other half only makes sense read
    against it.
    """
    if not cfg.risk.region_targets:
        return ""
    region_by_ticker = regions.regions_of(features)
    return regions.prompt_block(
        cfg.risk.region_targets,
        cfg.risk.region_tolerance_pct,
        regions.exposure(snap, region_by_ticker),
        regions.candidate_counts(region_by_ticker),
    )


def _style_targets_block(
    cfg: AppConfig,
    snap: PortfolioSnapshot,
    features: dict[str, TickerFeatures],
    closing: bool = True,
) -> str:
    """The risk/quality mix this run is being built to, or "" when none is set."""
    if not cfg.risk.style_targets:
        return ""
    style_by_ticker = styles.styles_of(features)
    return styles.prompt_block(
        cfg.risk.style_targets,
        cfg.risk.style_tolerance_pct,
        styles.exposure(snap, style_by_ticker),
        styles.candidate_counts(style_by_ticker),
        closing=closing,
    )


def _risk_limits_block(
    cfg: AppConfig,
    snap: PortfolioSnapshot,
    features: dict[str, TickerFeatures],
) -> str:
    sector_block = _sector_weights_block(snap, features, cfg.risk.max_sector_pct)
    region_block = _region_targets_block(cfg, snap, features)
    # Both dials close with the same which-bound-binds paragraph; the second one
    # rendered drops it rather than repeating the rule back to back.
    style_block = _style_targets_block(cfg, snap, features, closing=not region_block)
    lines = [
        "## Risk Limits (hard constraints)",
        f"  Max single-name weight: {cfg.risk.max_position_pct}%",
        f"  Max sector weight: {cfg.risk.max_sector_pct}% of NAV per GICS sector",
        f"  Max open positions: {cfg.risk.max_positions}",
        f"  Cash range: {cfg.risk.min_cash_pct}% – {cfg.risk.max_cash_pct}%",
        f"  Min trade size: {cfg.risk.min_trade_sek:,.0f} SEK",
        f"  Max turnover this run: {cfg.risk.max_turnover_pct}% of NAV "
        f"(≈{snap.nav_sek * cfg.risk.max_turnover_pct / 100:,.0f} SEK)",
        f"  Fee: {cfg.fees.rate*100:.2f}% per trade "
        f"(min {cfg.fees.min_sek:.0f} SEK, max {cfg.fees.max_sek:.0f} SEK)",
        "  FX cost: non-SEK stocks incur a 0.10% currency conversion spread on top of brokerage.",
        "  Prefer SEK-denominated stocks when conviction is equal. Only buy foreign stocks for clear alpha.",
    ]
    if sector_block:
        lines.append(sector_block)
    if region_block:
        lines.append(region_block)
    if style_block:
        lines.append(style_block)
    lines.append("Guardrails enforce these mechanically — size your recommendations within them.")
    return "\n".join(lines)


PROMPT_LEARNING_LIMIT = 8  # lessons injected per run — keeps the prompt tight


def select_prompt_learnings(
    learnings: list[Learning], limit: int = PROMPT_LEARNING_LIMIT
) -> list[Learning]:
    """The lessons that actually reach the model, in the order they are shown.

    Ranked by strength of evidence rather than recency. Calibration lessons
    lead: they are computed from hit rates over many decisions, so a batch of
    single-trade anecdotes must not be able to displace them — which is exactly
    what a plain `created_at DESC` cut did, since `generate_learnings` runs
    before `generate_qualitative_learnings` and so always stamps the older
    timestamp of the pair. Within a tier, a lesson backed by more runs outranks
    one backed by fewer, and recency only breaks the remaining ties.

    The web view renders the same selection, so the page and the prompt can
    never disagree about which lessons are live.
    """
    def rank(lrn: Learning) -> tuple:
        return (
            0 if lrn.category == "calibration" else 1,
            -len(lrn.run_ids),
            -lrn.created_at.timestamp(),
        )

    return sorted(learnings, key=rank)[:limit]


def learnings_fingerprint(learnings_block: str) -> str | None:
    """Short hash of the lessons block as injected, or None when none were.

    Recorded in each run's snapshot regime, mirroring `guidance_fingerprint`, so
    scored runs can be sliced by which lessons the model was actually carrying.
    Learnings go into every prompt, so without this there is no way to tell
    whether the channel helps, hurts, or does nothing — and a pipeline that
    feeds its own output back into its next decision is exactly the one you
    want a measurement on.

    Hashes the rendered block rather than the row ids: it is what the model saw,
    so an edited body or a changed cut both register as a new regime.
    """
    block = (learnings_block or "").strip()
    if not block:
        return None
    import hashlib
    return hashlib.sha256(block.encode()).hexdigest()[:12]


_LESSON_LINE_PREFIX = "  ["


def _learnings_block(learnings: list[Learning]) -> str:
    selected = select_prompt_learnings(learnings)
    if not selected:
        return ""
    lines = ["## Past Performance Reflections", "These are lessons distilled from your prior decisions. Factor them in."]
    for lrn in selected:
        lines.append(f"{_LESSON_LINE_PREFIX}{lrn.category.upper()}] {lrn.body}")
    return "\n".join(lines)


def learnings_count(learnings_block: str) -> int:
    """How many lessons a rendered block carries, counted the way it was written."""
    return sum(
        1 for line in (learnings_block or "").split("\n")
        if line.startswith(_LESSON_LINE_PREFIX)
    )



def _signal_score(f: TickerFeatures) -> float:
    """
    Simple composite signal to surface the most actionable candidates.
    Higher = more worth the LLM's attention.
    """
    score = 0.0
    # Momentum
    r20 = f.return_20d_pct or 0.0
    r5  = f.return_5d_pct  or 0.0
    score += min(r20 / 5, 4.0)   # capped contribution from 20d return
    score += min(r5  / 2, 2.0)   # recent momentum bonus
    # Sentiment signal
    if f.sentiment_label == "positive":
        score += 3.0
    elif f.sentiment_label == "negative":
        score += 1.5  # still worth seeing — potential sell or avoid signal
    # RSI extremes (oversold = potential entry, overbought = potential exit)
    if f.rsi_14 is not None:
        if f.rsi_14 < 35:
            score += 2.5   # oversold — contrarian opportunity
        elif f.rsi_14 > 70:
            score += 1.0   # extended — watch for trim / avoid entry
    # Trend alignment
    if f.above_ma50 and f.above_ma200:
        score += 1.0
    # Penalise earnings imminent (binary event risk)
    if f.days_to_earnings is not None:
        if 0 <= f.days_to_earnings <= 2:
            score -= 4.0
        elif 0 <= f.days_to_earnings <= 5:
            score -= 1.5
    # Volume confirmation
    if f.rel_volume is not None and f.rel_volume > 2.5:
        score += 1.5
    # Penalise stale data
    if f.is_stale:
        score -= 3.0
    return score


def _features_block(
    features: dict[str, TickerFeatures],
    current_tickers: set[str],
    show_region: bool = False,
    show_style: bool = False,
    order: list[str] | None = None,
    selection_note: str = "",
    annotations: dict[str, str] | None = None,
) -> str:
    """The candidate blocks. The last three arguments are for a shadow arm that
    shows a differently chosen list (`engine/shortlist.py`); left at their
    defaults this renders exactly what the weekly run has always sent."""
    held = {t: f for t, f in features.items() if t in current_tickers}
    rest = {t: f for t, f in features.items() if t not in current_tickers}

    # The upstream screener owns selection, including pinned/region/style slots.
    # Rendering must not silently apply a second, incompatible selection.
    if order is None:
        top_candidates = sorted(rest.values(), key=lambda f: (-_signal_score(f), f.ticker))
    else:
        top_candidates = [rest[t] for t in order if t in rest]
        top_candidates += [f for t, f in sorted(rest.items()) if t not in set(order)]

    total_universe = len(features)
    shown = len(held) + len(top_candidates)

    lines = ["## Universe — Ticker Feature Blocks"]
    if selection_note:
        lines.append(f"(Showing {shown} tickers: all {len(held)} held ★ + the {selection_note}.)\n")
    else:
        lines.append(
            f"(Showing {shown} of {total_universe} tickers: all {len(held)} held ★ "
            f"+ top {len(top_candidates)} candidates by signal score. "
            f"Remaining {total_universe - shown} had no notable signal this run.)\n"
        )
    annotations = annotations or {}

    def block(prefix: str, f: TickerFeatures) -> None:
        lines.append(prefix + f.to_prompt_block(show_region=show_region, show_style=show_style))
        if f.ticker in annotations:
            lines.append(f"  {annotations[f.ticker]}")
        lines.append("")

    for f in held.values():
        block("★ ", f)

    for f in top_candidates:
        block("  ", f)

    return "\n".join(lines)


def alternative_universe_block(cfg: AppConfig, features: dict[str, TickerFeatures],
                               current_tickers: set[str], order: list[str],
                               selection_note: str, annotations: dict[str, str]) -> str:
    """The universe section a shadow arm is shown in place of the screener's."""
    return _features_block(
        features, current_tickers,
        show_region=bool(cfg.risk.region_targets), show_style=bool(cfg.risk.style_targets),
        order=order, selection_note=selection_note, annotations=annotations)


def assemble_system_prompt(mandate: str, guidance: str = "") -> str:
    """Shared assembly for live decisions and frozen prompt comparisons."""
    section = (
        "\n\n---\n## Decision Guidance (optimized from your realized outcomes)\n" + guidance
        if guidance else ""
    )
    return (
        mandate + section + "\n\n---\n"
        "Return ONLY a valid JSON object matching the DecisionRun schema. "
        "No markdown, no explanation outside the JSON."
    )


def build_prompt(
    cfg: AppConfig,
    snap: PortfolioSnapshot,
    features: dict[str, TickerFeatures],
    store: Store,
    run_id: str,
    macro_block: str = "",
    extra_context: str = "",
    task_override: str = "",
    heading: str = "Weekly Decision Run",
) -> tuple[str, str, dict[str, str]]:
    """
    Returns (system_message, user_message, fields).

    The system message is the mandate; the user message is the full context.
    `fields` is the same context broken out into the shared, retrieval-ready
    keys {mandate, macro, portfolio_state, risk_limits, universe, learnings}
    so the training corpus is KNN/optimizer-ready at write time rather than
    reconstructed from the flattened string later.

    Note: `risk_limits` is the block *as rendered* — it embeds live sector
    exposure derived from current positions, not just static config caps.

    `extra_context`, `task_override` and `heading` let a caller with a narrower
    brief than the weekly run (a live-sleeve review, say) inject its own context
    block, replace the closing task instruction and retitle the run. Their
    defaults reproduce the weekly run exactly, so it and the What-If Lab render
    as before. When `extra_context` is given it is also carried in `fields`
    under "extra_context", alongside the six optimizer input fields rather than
    in place of any of them.
    """
    mandate = _load_mandate(cfg.mandate_path)

    # Optimized decision guidance (from `fund optimize`, once compiled)
    from fundmgr.engine.optimizer import load_guidance
    guidance = load_guidance(cfg)
    system = assemble_system_prompt(mandate, guidance)

    # Benchmark return since first NAV entry
    nav_history = store.get_nav_history()
    bench_return = None
    if nav_history:
        first_date = nav_history[0].date
        bench_return = get_benchmark_return_pct(store, since_date=first_date)

    current_tickers = {p.ticker for p in snap.positions}
    learnings = store.get_active_learnings()

    # Discrete blocks — captured once, used both for the flat prompt and the
    # fielded snapshot so the two can never drift.
    portfolio_state = _portfolio_block(snap, bench_return, store.get_effective_stops(),
                                       features=features, in_sek=cfg.fx_to_sek)
    risk_limits     = _risk_limits_block(cfg, snap, features)
    learnings_block = _learnings_block(learnings)
    # Bucket tags cost tokens on every candidate, so each is only rendered when
    # that mix is actually being managed — otherwise the weekly run's prompt is
    # unchanged, and so is the regime its outcomes are scored under.
    universe        = _features_block(
        features, current_tickers,
        show_region=bool(cfg.risk.region_targets),
        show_style=bool(cfg.risk.style_targets),
    )

    fields = {
        "mandate":         mandate,
        "guidance":        guidance,
        "macro":           macro_block,
        "portfolio_state": portfolio_state,
        "risk_limits":     risk_limits,
        "universe":        universe,
        "learnings":       learnings_block,
    }
    if extra_context:
        fields["extra_context"] = extra_context

    sections = [
        f"# {heading}\nRun ID: {run_id}\nDate: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}\n",
    ]

    if macro_block:
        sections.append(macro_block)
        sections.append("")

    sections += [
        portfolio_state,
        "",
        risk_limits,
        "",
    ]

    if learnings_block:
        sections.append(learnings_block)
        sections.append("")

    # Before the universe, not after it: a caller's own context is about the
    # book being decided on, and belongs with the portfolio state rather than
    # trailing a candidate dump that can run to dozens of feature blocks.
    if extra_context:
        sections.append(extra_context)
        sections.append("")

    sections.append(universe)

    sections.append(
        task_override or (
            f"## Your Task\n"
            f"Review the above and return a DecisionRun JSON with your buy/sell/hold decisions. "
            f"When you hold a position marked PAST TARGET, set take_profit_pct to the new level "
            f"that reflects your current view — holding a winner without re-targeting leaves the "
            f"old target standing, which keeps signalling a trim you did not recommend. "
            f"Trim or sell instead if the target was right and the upside is spent. "
            f"Run ID must be: {run_id}"
        )
    )

    user = "\n".join(sections)
    return system, user, fields


SNAPSHOT_VERSION = 2  # v1 = flat system/user only; v2 = + fields + regime


def snapshot_to_dict(
    snap: PortfolioSnapshot,
    system: str,
    user: str,
    fields: dict[str, str] | None = None,
    cfg: "AppConfig | None" = None,
    *,
    features: dict[str, TickerFeatures] | None = None,
    universe_tickers: set[str] | None = None,
    fx_rates: dict[str, float] | None = None,
    alternatives: dict[str, dict] | None = None,
) -> str:
    """Serialise full prompt context for the recommendation log.

    v2 augments the flat system/user strings (kept for exact replay/audit) with
    the fielded context and the run regime. The regime carries a nullable
    `session` key so a single loader can serve both this repo and swing-trader.
    """
    out: dict = {
        "snapshot_version": SNAPSHOT_VERSION,
        "nav_sek": snap.nav_sek,
        "cash_sek": snap.cash_sek,
        "positions": [
            {
                "ticker": p.ticker,
                "shares": p.shares,
                "avg_cost_sek": p.avg_cost_sek,
                "current_price_sek": p.current_price_sek,
            }
            for p in snap.positions
        ],
        # Flat — exact replay / audit
        "system_message": system,
        "user_message": user,
        # Fielded — retrieval / optimizer ready
        "fields": fields,
    }
    if cfg is not None:
        from fundmgr.engine.optimizer import guidance_fingerprint
        learnings_block = (fields or {}).get("learnings", "")
        out["regime"] = {
            "capital_sek":  cfg.capital_sek,
            "provider":     cfg.llm.provider,
            "model_id":     cfg.llm.model_id,
            "n_samples":    cfg.llm.n_samples,
            "session":      None,  # nullable shared key (swing-trader sets us/european)
            "config_hash":  cfg.config_hash(),
            "guidance_hash": guidance_fingerprint(cfg),  # None when no MIPRO guidance active
            # None when the run carried no lessons — the unguided arm of the A/B
            "learnings_hash": learnings_fingerprint(learnings_block),
            "learnings_n":    learnings_count(learnings_block),
        }
    if cfg is not None and features is not None and fields is not None:
        from fundmgr.engine.experiments import capture_case
        out["evaluation_case"] = capture_case(
            cfg, snap, features, universe_tickers or set(features), fields,
            system, user, fx_rates or {},
        )
    # What a shadow arm is shown in place of part of this prompt, keyed by
    # variant. Recorded with the run because it cannot be rebuilt afterwards.
    if alternatives:
        out["alternatives"] = alternatives
    return json.dumps(out)
