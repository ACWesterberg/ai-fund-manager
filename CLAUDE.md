# AI Fund Manager — Claude Code Context

This file gives Claude Code enough context to resume work on this project in any session (CLI, web, or mobile).

---

## What this project is

**Primary purpose:** improve future investment decisions by learning from outcomes and constructing better decision prompts. Prioritize reliable evidence, faithful prompt evaluation, and measured improvement. The fund portfolios are the feedback and testing environment for that purpose. See `docs/LEARNING.md` for the current implementation sequence.

A **discretionary fund manager driven by an LLM**, running on a Raspberry Pi 5. One book holds **real money** (🇸🇪 Nordic, Montrose KF/ISK); the rest are simulations that run the identical pipeline so decision quality can be compared across models and mandates. Every week each fund is handed its mandate, its portfolio state, a screened slice of its universe and its own past lessons, and returns a structured `DecisionRun` of buy/sell/hold actions. Mechanical **guardrails** then approve, clip or reject each one — the model proposes, the guardrails dispose.

The fund does not place orders. For the real book you execute in Montrose and record fills; the sims auto-fill at live prices.

**Not to be confused with DeepSwing**, the sibling project on the same Pi: that one is a *swing trading* simulator (15-min-bar decisions, days-long holds, DSPy/MIPRO-compiled prompts). This one is a *portfolio allocator* (weekly decisions, 28-day evaluation horizon, whole-book reasoning). They share the `financedata` library and nothing else.

---

## The five funds

Each `config/config*.yaml` bundles a mandate + universe + risk limits + model, so a profile can never mix e.g. the Buffett mandate with the Nordic universe.

| Config | Fund | Universe (enabled) | `top_n` | Model | Money |
|---|---|---|---|---|---|
| `config.yaml` | 🇸🇪 Nordic — REAL money | `universe.csv` (1,605) | 75 | `gpt-5.6-sol` | **REAL** |
| `config_global.yaml` | 🌍 Global SIM — GPT-5.6-sol | `universe_global.csv` (17,117) | 120 | `gpt-5.6-sol` | sim |
| `config_claude.yaml` | 🤖 Global SIM — Claude | `universe_global.csv` (17,117) | 120 | `claude-opus-5-5` | sim |
| `config_buffett_gpt.yaml` | 🧱 Buffett Screen — GPT-5.6 | `universe_buffett.csv` (96) | 100 | `gpt-5.6-sol` | sim |
| `config_buffett_claude.yaml` | 🧱 Buffett Screen — Claude | `universe_buffett.csv` (96) | 100 | `claude-opus-5-5` | sim |

All five run `reasoning_effort: high`. The two Claude sims moved from `claude-opus-4-8` to `claude-opus-5-5` on 2026-11-10, together so the pairing holds; their outcomes before that date were decided by 4.8. Claude request parameters are derived from the model's family and version (`client.claude_capabilities`), not a prefix list: no sampling params from Claude 4 on, and an explicit effort (Opus 5.5 defaults to `medium`). Opus 5.5, Fable 5.2 and Sonnet 5.5 run with a server-side refusal fallback (`REFUSAL_FALLBACK`); a sample another model answered is named in the run log. The Nordic fund votes over `n_samples: 5` (since 2026-10-12: the week's one marginal buy split 2-of-3 differently across four sample sets of the same prompt); the paused sims keep 3.

**The four sims are paused (since 2026-10-09)** to save API cost while the real Nordic book is the focus: `paused: true` in each config. A paused fund keeps its holdings and is still valued daily (`check-stops` marks NAV at live prices instead of trading), but `run`, `optimize`, `check-news`, `review-stop`/`review-target`, `compare-guidance` and `consolidate-learnings` exit before doing anything — `--force` does not override it. The gate is per command, not in `call_llm`, because live sleeves and the What-If Lab borrow sim *profiles* and must keep working. Their past outcomes still feed the Nordic fund's pooled trainset. Delete the line to resume.

The two Global and two Buffett funds are deliberately **paired across providers on an identical universe and mandate**, so the only difference is the decision model. Keep `learning_model_id` pinned to the same id everywhere for the same reason: the comparison should be a difference in decision-making, not in how each fund is coached.

`FUND_CONFIG=config/config_x.yaml` selects the profile for any `fund` command; unset means `config.yaml`.

---

## Key design decisions (don't re-litigate these)

- **The model proposes, guardrails dispose.** `guardrails/rules.py` re-checks every action against the mandate mechanically: universe membership (for buys — a holding is always sellable, even once its row is disabled), stale-data block on buys, min trade size, max position weight (clipped, not rejected), sector concentration, max open positions, cash floor, and a turnover cap. Sells are checked before buys, each side highest confidence first, so a swap's buy sees the slot and cash its sell frees; the turnover cap drops whatever no longer fits in that order. Nothing reaches the book without passing. A rejected action is logged with its reason, so `guardrail_log` is the audit trail of what the model wanted versus what it got.
- **Consensus sampling, not one shot.** `n_samples` (5 on the real fund, 3 on the sims) runs the decision call in parallel and majority-votes each ticker. Unanimous and majority-only actions are labelled separately in the report and on Telegram. A ticker needs more than half of the runs *requested* to survive — not of the ones that came back — and a run where half or more of the samples failed raises (and says so on Telegram) instead of deciding on the survivors; a lone survivor of five used to pass through as the whole decision. Stop, target and report-check reviews use the same strict majority, and a split is HOLD (with no trim size), not whichever label arrived first.
- **Reasoning effort is `high` everywhere it decides.** Weekly runs are ~9 heavy calls a week in total — a rounding error — and a weekly real-money allocation across a whole portfolio with 3-way voting is exactly where deep reasoning earns its price. The small extraction jobs (release reading, kill-criterion judging, OCR fill parsing) sit on `gpt-4o-mini` with tight `max_tokens` and no reasoning at all. Don't collapse those two tiers into one.
- **`fund run` refuses to run into a shut market.** Cron fires on a fixed weekly schedule and knows nothing about holidays, while the only calendar check in the pipeline sits down in `auto_fill`, per ticker, *after* the model has been paid for — so on US Labor Day a US-dominant fund bought a full consensus run and then skipped every fill one at a time. Skipped fills are not queued for the next open either: they wait for the next *weekly* run. `_skip_on_market_holiday` resolves the universe's **dominant calendar** and returns before fetching anything, naming the next session on stdout and Telegram. `--force` overrides.
  - Dominant, not per-name: a run whose main market is shut is deciding on stale prices whatever the minority can still trade.
  - Dominant by **holiday schedule**, not by MIC. XNYS and XNAS share the US calendar, and counting them separately makes **London** the plurality of `universe_global.csv` (3,940 vs 3,782) — LSE trades on US holidays, so the naive version would have let exactly that run proceed into a closed market. Nothing else is grouped: the Nordic exchanges genuinely differ from each other on national holidays.
  - Fails open throughout — unreadable universe, unmapped exchange or calendar error all run as before. Blocking a run on a guess is worse than the spend it saves.
- **A style mix is the same dial over a judgement, and says so.** `styles.py` buckets each candidate into Buffett-style quality / growth / higher-risk-speculative / unclassified from the fundamentals `screener.py` already scores and the criteria `mandate_buffett.md` states in prose, so a run can be asked for "40% compounders and 20% higher-risk" inside one mandate. It shares `allocation.py` with the regional dial, and differs in exactly one way that governs everything else: **a region is a fact on the universe row, a style is a reading of a 7-day-TTL cache**. So a name is bucketed only on a *positive finding* — missing figures mean `unclassified`, which is reported, counted against no target and blocked by none, because rejecting a buy on a cache miss is failing closed on a gap. The honest cost is that a style ceiling under-counts, and the prompt, the result and the UI all say so rather than implying it is airtight. Selection is always *within* the profile's own universe: a Global run asking for quality gets the best quality names in the global universe, never names imported from the Buffett screen — mandate and universe travel together. A free-text **brief** covers the tilt no bucket captures; it steers selection inside the mandate and relaxes nothing.
- **A regional mix is reserved in the screen, capped in the guardrails, and reported at the end.** `regions.py` groups the universe's `country` column into Nordics / North America / UK & Ireland / Europe ex-Nordics / Asia-Pacific / Other, and the What-If Lab and sleeve reviews take a per-region % of NAV. Three layers have to agree on it: the **screener** reserves candidate slots in proportion to each target — without that the mix is unbuildable rather than merely hard, since the score is blind to geography and a week where momentum sits in US large caps hands the model four Nordic names; the **prompt** states the brief and tags each candidate with its region; the **guardrails** reject a buy past target + tolerance. Only the ceiling binds. A guardrail can refuse a trade but cannot invent one, so "at least 30% Nordics" is a brief and a number reported back, while "at most 40%" is mechanical — anything claiming to enforce a floor is claiming a guardrail can create a buy. A region nobody named is unconstrained; an explicit **0%** is an exclusion, so it caps at zero rather than at the tolerance band and drops that region's names from the candidate list (held and pinned excepted — you must be able to sell what you own).
- **The stock list is refreshed weekly, as changes laid over the file** (`data/listings.py`, since January 2027). `config/universe.csv` is a broker snapshot from 2026-07-10; `fund refresh-universe` reads all Nordic listings from Yahoo's screener and writes what differs to `data/universe/changes.json`, which `load_universe` applies. The CSV itself stays as it is, because every deploy rewrites it. Added: a company with a market value of 500M SEK, 0.5M SEK traded a day, four weeks on the exchange, and found at Montrose (when Montrose cannot be asked, it waits). Switched off: a name with no price for 30 days in the cache and at Yahoo, and funds. Being absent from Yahoo's screener switches nothing off: Plejd was absent while trading. A reading with under 90% of last time's names, or one that would silence a fifth of the list, changes nothing. Nobody is removed, so holdings can still be priced and sold. New names get no ranking rule of their own: the screener gives nothing for returns it cannot measure. Each reading is kept in `data/universe/lists/`.
- **The universe is screened before the model sees it.** `screener.py` scores every ticker on momentum (1/5/20/60-day, weighted), trend alignment (above MA50/MA200), and RSI (penalising overbought, rewarding room to run), then passes the top `screener.top_n`. A name's usable history starts at its last **data break** (`prices.after_last_break`: a close more than 5× or under a fifth of the one before). Yahoo leaves some reverse splits unadjusted, and ATANA.ST's 0.002 → 30.00 on 2026-11-16 scored as a +1,500,000% 20-day return; returns, averages and volume that would span a break now come back empty until the history has grown again. `data.lookback_days` is **calendar** days and must stay ≥ `prices.MIN_LOOKBACK_DAYS` (300): at the old 252 the window held about 180 sessions, so MA200 was empty on every name until 2026-12-13. **Held and pinned tickers are always included** regardless of score — the model must be able to sell what it owns — and they count toward `top_n`, so the slice holds `top_n` names in all, not `top_n` candidates plus the holdings. At `top_n: 100` against a 96-name universe the Buffett funds see everything; the Global funds see 120 of 17k, and the Nordic fund 75 of 1,605.
- **A holding's report is read on the day, against its thesis.** `fund report-check` (Nordic, weekdays 08:45 and 18:30; `/reportcheck` on Telegram) finds held names that just reported (Yahoo calendar, report headlines as fallback), reads the coverage via `release.find_coverage` and asks for an N-sample consensus at the fund's own model — it can move real money, so it sits on the deciding tier, not the extraction one. Before it, a report reached the book only through headline sentiment, a broken stop or next Monday's run. Quotes are checked against the coverage and a sample with none surviving counts as unclear/HOLD, so an invented sentence cannot vote for an exit. Filed as a `report_review` like stop and target reviews; each report is read once (`app_meta`), late coverage is retried for `COVERAGE_GRACE_DAYS` then reported as "read it yourself", and a failed call is retried rather than lost. Advisory only.
- **Fills never book at a stale price.** `auto_fill` checks each ticker's exchange calendar and skips the fill when that venue is closed, with a Telegram reminder. `check-stops` is the same idea on a faster clock: pure price arithmetic, **no LLM calls**, every 15 min during trading hours — separate from the weekly decision entirely. (DeepSwing copied this split.) A level is only ever tested against a **live** price (`market_hours.stale_quote_reason`, since 2026-12-19): the holding's own market must be open now and the last bar must be from today. The command skipped weekends only, so on a weekday holiday (Stockholm is shut on 24, 25 and 31 December) it would read the previous close as today's price, and a close past a level would start a stop or target review; a target review can rewrite the stored target. A stale price is printed as `⏸ last close` and triggers nothing, the level stays breached, and the first fresh price of the next session finds it. Judged per holding, so a US name is still checked on a Swedish holiday; an unknown market is judged on the bar's date alone.
- **Outcomes are scored at a horizon the mandate chooses.** `evaluation_horizon_days` (28; 90 on the two Buffett funds) is a property of the mandate, not a system constant — a momentum book and a quality-compounder screen are not the same question asked at 28 days. The learning loop reads the horizon back and will tell a fund to stop taking positions it cannot score inside it, so shortening it quietly rewrites the strategy. The real book (`fx_to_sek`) scores a foreign name's return in SEK, from cached `XXXSEK=X` closes at both ends, because its benchmark is a SEK index; a name missing either rate stays pending. Calibration bands are the schema's own: 0.75+ high, 0.55–0.74 medium, below that starter.
- **A thesis is judged before a lesson is drawn from it.** `verify_theses` asks whether a position that beat did so *because* the thesis held or *in spite of* it, and the verdict (held / broke) is what the qualitative learning is distilled from. Without that, the lesson learner rewards being right by accident.
- **Learnings are injected, not just logged.** `build_prompt` folds surviving lessons and — once `fund optimize` has compiled one — the optimized **Decision Guidance** artifact into every subsequent run's prompt.
- **Cold start lifts the turnover cap.** A book sitting at ≥ `cold_start_cash_threshold` cash gets `cold_start_turnover_pct` instead of the weekly cap, so deploying from near-100% cash isn't spread over months by a rule meant to damp churn.
- **Deposits are not profit.** `fund deposit` / `fund withdraw` (Telegram `/deposit`, `/withdraw`) move cash *and* write a `cash_flows` row; `set-cash` is for corrections only. Two numbers come out of it, deliberately: the **return index** (`reporting/dashboard.return_index`, chain-linked with flows netted out) drives TWR, alpha, drawdown, volatility, the NAV chart, the weekly Telegram line and `score_runs` — it measures the management and is what gets compared with the benchmark; **gain on money put in** (`gain()`, NAV − starting capital − net flows) is diluted by a top-up, as the owner expects (+5k on 50k is +10%; after another 50k, +5%). A flow belongs to the NAV point of its date — `record_cash_flow` adds it to today's point if one exists — and `--record-only --date` backfills a top-up that was already booked with `set-cash`.
- **The broker is read, and booked from only on a tap (Montrose phases 1–3).** `broker/montrose.py` is a hand-rolled MCP + OAuth client; `call_tool` refuses anything outside `READ_TOOLS`, and the one write — a trade *ticket* — has its own method taking only orderbookId, whole shares and accountId, returning the URL only if it is `https://app.montrose.io/trade`. `broker/reconcile.py` reads the account named in `montrose.account_name` (the real book is **"Simulering"**, not "FundManager ISK") and compares shares, cash, trades and deposits with the ledger. Montrose names instruments by its own ticker and orderbookId (no ISIN; transactions carry only the id), so ids are resolved by ticker + quote currency against the ledger and universe, cached in `data/montrose/instruments.json`, and anything ambiguous is reported for `fund montrose-map` rather than guessed. Access tokens live 15 min and refresh without BankID; the refresh token's lifetime is not stated, so the daily reconcile is also the keep-alive.
  - **Phase 2 (`broker/importer.py`)**: rows Montrose has and the ledger lacks, dated on/after `montrose.import_from` (2026-10-28), are **booked automatically** (`montrose.auto_book`, on since 2026-11-02: `fund montrose-import --auto --notify` every 30 min in trading hours, and the 21:45 reconcile) and reported on Telegram; only a row that can't be booked safely — unmatched instrument, clash with a hand-booked fill, a write the ledger refuses — is offered with Book/Skip (`/montrose_import` re-sends them). Auto-booking came after a 30 Oct sale sat behind a Book button for days while the stop check kept asking for the same shares. Fills book through the same `apply_fill` checks with the broker's exact SEK cash effect (SEK trades split the real fee; foreign ones estimate it and the per-share price absorbs FX); deposits/withdrawals are cash flows dated the booking day; dividends/tax/interest are return (cash only). Splits, transfers and FX exchanges are named, never booked. **Every tap re-reads Montrose and re-runs the reconcile before writing**, so a fill hand-booked in the meantime can't be doubled, and `broker_imports` (keyed by Montrose's id, written in the same transaction) means a row is booked at most once; `/undo` of a booked fill reopens it. A booked fill also closes every open same-side review on the name (a sell closes trim/exit reviews, a buy an add): each was written against a ledger missing this fill — the one that asked for the order, and any the stop check wrote on the stale holding in the meantime (2 Nov: a fresh 'trim 15' on a sale already made). The next check re-reviews the position as it stands. A proposal that clashes with a differing hand-booked fill is shown without buttons. History before `import_from` is never offered — the September KCC dividend was folded into cash with /setcash and would count twice.
  - **Phase 3 (`broker/tickets.py`)**: a ticket is a pre-filled order screen in the Montrose app, **not an order** — the owner sets the limit and approves it there, so "the fund does not place orders" still holds. Each saved weekly run of the real fund saves a ticket plan (whole shares from `shares_for_action`; an EXIT sells everything held; sells first); with `montrose.tickets: true` (on since 2026-10-29) it sends one URL button per trade after the run (failures are advisory and never break the run). `/montrose_tickets` re-issues the plan, skipping trades already in the ledger; `/montrose_ticket TICKER buy|sell SHARES` makes one. A stop or target review that owes a trim or exit gets a ticket for exactly its size (`_owed_ticket_buttons`): on the `check-stops` alert as a button, after `/review`/`/target` as its own message (the bot relays their text, which can't carry a button); one ticket per review, reused when later alerts repeat the order; an add has no size and gets none. Instruments resolve only on certainty — a `montrose-map` pin, an orderbook already seen in the account with matching ticker + currency, or exactly one `search_instruments` hit with the right ticker (search has no currency, so ASML's two listings get no ticket and are named instead).
- **Unknown is not a sector, and the prompt says which currency a price is in** (2 Nov, from the run's own notes on bad data). Two thirds of `universe.csv` carry sector `Unknown`; `normalise_sector` makes that None and fills the gap from Yahoo's sector (mapped to the universe's GICS names), and anything still unclassified is reported but counted against no sector cap — the same rule as an unclassified style. Before, NOBA/WSG/NANEXA/DYVOX pooled into a 34% "Unknown" bucket under the 35% cap. Yahoo's `dividendYield` is already a percentage (2.88 = 2.88%), not a 0–1 fraction (KCC showed 618%). The real book's portfolio block is labelled SEK and gives a foreign holding's own-currency price beside it (BAVA.CO read 369.34 there and 252.40 DKK in the candidate list). Volume ratios use the last complete session while the venue trades (the 09:30 run compared 30 minutes with whole days).
- **Prices are native; the real fund converts to SEK.** `fx_to_sek` is True only for the real Nordic book (the broker settles SEK). Sims run native-consistent — turning it on for them would mix a currency bet into the model comparison.

---

## The weekly run (`fund run`)

```
holiday gate ──▶ prices ──▶ fundamentals (7d TTL) ──▶ benchmark ──▶ macro
     │                                                                │
     └── skips before spending anything if the dominant market is shut │
                                                                       ▼
features + screen (top_n, held/pinned forced in) ──▶ news + FinBERT (candidates only)
                                                                       │
                          evaluate matured outcomes ──▶ verify theses ──▶ learnings
                                                                       │
   portfolio snapshot ──▶ build_prompt (mandate + macro + state + limits + universe
                          + learnings + optimized guidance)
                                                                       │
                          call_llm_consensus (n_samples, majority vote)
                                                                       ▼
                          apply_guardrails ──▶ approved / clipped / rejected
                                                                       ▼
      save recommendation + seed outcomes + persist stops + NAV point + Telegram
                                                                       ▼
                          auto_fill (sims) — skips any venue that is closed
```

News and FinBERT run on **screener candidates only**, never the full universe — that is the step that would otherwise dominate the run.

Each saved run also writes `data/archive/<fund>/<run_id>.json.gz` (`state/archive.py`): every screened name's score, rank and features plus the raw fundamentals cache, and `sampling_log` keeps each consensus sample. These are the inputs that cannot be re-downloaded later — the screener baseline, the unbought candidates and the minority proposals. Advisory: a failed write never stops a run.

---

## The What-If Lab (`/whatif`)

Generates a hypothetical from-scratch portfolio for any fund profile against a **synthetic clean-slate snapshot** (full amount in cash, zero positions), so it answers "what would this mandate buy today with this money" rather than "what should it do next". Model, sample count, amount, macro and price-refresh are all per-run overrides. Results are written to disk and listed newest-first; generation runs in a daemon thread with a single job slot.

Three things it does that the weekly run doesn't:

- **Monitoring plan (opt-in toggle).** `DecisionRun` has carried `kill_criterion`, `add_criterion`, `target_price`, `max_weight_pct` and `tranche_pct` since the sleeve review learned to specify monitoring, but only `sleeve_review` asks for them. The Lab asks too when the toggle is on. It is **off by default** because it costs output tokens and only earns them on a run that might become real. The directive deliberately mirrors `sleeve_review`'s wording — that is the prompt these fields were designed against, and the two should not drift apart. Plan values are stored **only when requested**: OpenAI structured outputs put the field descriptions in front of the model whether or not you ask, so an unrequested value is a guess rather than an answer, and promotion must not read it as a plan.
- **Regional and style mixes (optional), plus a free-text brief.** Per-bucket % of NAV, blank = unconstrained, 0 = excluded. The result reports target vs achieved per bucket and names any bucket the run left short — the floor is not enforceable, so the shortfall is the run's own caveat rather than something the pipeline quietly papers over. Both mixes and the brief travel on promotion, so a sleeve promoted from a 30%-Nordics, 40%-quality run is reviewed against that mix instead of drifting back to whatever the ranking favours.
- **Promote to a live sleeve.** `promote_to_sleeve` turns a stored result into a real monitored sleeve via `paper.create_portfolio(kind="live")`. Only **approved buys** carry over — a rejected or turnover-dropped action was never part of the book the run proposed. It defaults to **plan-only** (like `fund paper-import`), so promoting never spends money by surprise. Promoting without a monitoring plan is **reported, not blocked** — the toggle exists so the choice is the user's — but the response and the UI name the positions `paper-track` will have nothing to watch.
  - It builds the holdings **directly**, not through `paper.parse_structured_portfolio`. That function exists to translate *broker* tickers; these are canonical Yahoo symbols read from the profile's `universe.csv`, and routing them through the broker map would let an entry like `ASML` be silently rewritten to a different listing than the one screened.
  - `run_id` reaches `load_result` from a URL path segment, so it is matched against the generated id format rather than joined onto a directory.

---

## Sleeves: paper vs live

`create_portfolio(kind=...)` makes two different things from the same machinery:

- **`paper`** — a simulation book. `execute_buys=True`: every position opens now at live prices.
- **`live`** — a mirror of a real broker account. `execute_buys=False`: the *plan* is imported and positions appear as you record fills (`fund paper-fill`, or a Telegram screenshot through OCR). Watched daily by `fund paper-track` against its kill criteria, capex trigger, earnings dates and drift.

`sleeve_review` re-decides a live sleeve against its current book. It borrows a source profile for universe, mandate and risk limits, and carries four remembered settings of its own: the country scope, per-sleeve risk caps, the regional mix, and the style mix with its free-text brief. All four are stored on the sleeve, so a book keeps being reviewed the way it was set up rather than needing them retyped each run.

See **[docs/MONITORING.md](docs/MONITORING.md)** for the full monitoring model — kill and add criteria, how criterion text is read, staleness, add signals, and the evidence sources behind each.

---

## Broker accounts (`/accounts`)

Your own Montrose accounts (e.g. *Svenska aktier*, *Utländska aktier*): **you** decide every trade; the app mirrors the account, notices what changed, writes the monitoring plan the trade arrived without, and alerts on Telegram. It never places an order; the most it sends the broker is a ticket (a pre-filled order screen) for a size it suggested. The Nordic real-money fund (the *Simulering* account) is listed first and links to `/`.

- **A book of kind `account`** on the paper engine (`accounts.py`), so every daily watch `fund paper-track` runs on live sleeves — kill text, numeric kill lines, horizons, add signals, earnings, drift — covers it unchanged.
- **Synced from a holdings snapshot**, whatever produced it: a screenshot through the photo reader, pasted JSON, `fund account-sync`, or a JSON `POST /accounts/<slug>/sync` (Basic auth like every route). `sync_account` diffs it against the book: new name → buy at the broker's cost basis; more shares → buy priced from the change in total cost (believed only within 0.5–2× of market); fewer/gone → sell at the snapshot price, else live. Sells book before buys. The snapshot is the truth, cash included: anything the fills don't explain is recorded in the `cash_flows` ledger as a **deposit/withdrawal**, never P&L. A closed name's plan is retired so it stops alerting. ISINs map back to the listing first booked, so a re-listed ISIN can't read as close + open.
- **One Montrose instrument is one ticker, and a name never decides which** (since 2026-12-29). A row with an orderbookId resolves by what the book remembers for that id, else by Montrose's own ticker, accepted only when exactly one Yahoo symbol quotes in the row's currency within 0.5–2× of Montrose's price (`_symbol_for_instrument`). Name matching is for screenshots and pasted lists, which carry no id. Before this, "Alphabet Pref B" (GOOGN, about 43 USD) was shortened to Alphabet, booked as 200 more GOOGL at about 290 USD, and the gap was written off as a deposit. A row that can't be placed, or whose ticker another instrument already holds, is left out and named with its `fund montrose-map` command; while one is missing, a held name without a remembered id is not sold.
- **Plans** (`engine/account_plan.py`): one call per account on the default config's model, all names together. Each holding gets kill and add criteria, a target price (installed as both the take-profit line and the add-plan target), a max drop anchored to today, a horizon, and a hold/add/trim/exit **stance** recorded as the account's latest decision. Only empty fields are filled unless `--overwrite` — hand edits survive regeneration. Written for names a sync opens, for a buy recorded by hand, on the dashboard button, and weekly (`fund account-plan`, Sunday 18:11; Saturday morning until 2026-12-19, which left two days of news between the plan and the first chance to act on it).
- **A view comes with a size, and on a linked account a ticket** (since 2026-12-03; before it, "trim" arrived with no amount). The plan call must give trim/add a `suggested_weight_pct`; `size_stance` turns it into whole shares and SEK at marked prices (an exit sells everything held), shown on Telegram, the holding and the decision table. No size is invented: a missing or wrong-way weight, a change under one share, or any holding without a marked price (the account's value is then partly cost) is reported as the reason instead. Adds are not capped at cash; a shortfall is said. An account linked to Montrose gets one ticket per sized trade (`_add_tickets`, sells first) on the orderbook its holdings were read from, as Telegram buttons and a link on the holding; advisory, so a failure costs the button only. A sync that books a trade in a name drops its size and ticket, which described the holding before that fill.
- **A ticket waits for the open, and for a second look** (`engine/account_tickets.py`, since 2026-12-19). The Saturday plan made every ticket at once: eight "confirm the order" notifications from Montrose for orders that could not fill for two days. A trade whose market is shut when the plan is written is now stored as `waiting` (state on the trade itself, `stance_trade`: `id`, `status`, `planned_at`, `mic`, `ref_price`, `check`), and `fund account-tickets` (every 10 min, 09–17 weekdays; free and quiet with nothing waiting) handles it once that name's own market has been open long enough for a quote to show today's trading: 5 minutes for US names, 20 for the rest, because Yahoo's European quotes run 15 minutes late. Two checks, in order. **Price**: a move since the plan's reference close past the limit holds the ticket back, either way; the limit is 4%, or 2.5× the name's own median daily move where that is larger, capped at 12% (a flat 4% would hold back every biotech ticket). **News**: headlines the feed dates after the plan go to the small model (`FUND_KILL_MODEL`) with one question, whether any is about this company and could change the plan's reasoning; if that call cannot be made the ticket is held, since unread news is the case the check exists for. A pass makes the ticket; anything else is `held` with the reason and up to three headlines, and buttons to make it anyway or skip it. No price 90 minutes into the session is said rather than waited on; a plan over six days old is not acted on. A market that is open when the plan is written (the dashboard button on a trading day) still gets its ticket at once, as does a name with no known calendar. Any suggested trade can be **skipped** from Telegram (`at:skip:<id>`) or the holding on the dashboard, and brought back there; skipping concerns the ticket only, the view stays on file as the latest decision. Shares are not re-sized at the open: a move big enough to matter is held back anyway.
- **Ideas for new money** (`review_sleeve(ideas_sek=…)`, the *Suggest new stocks* box on an account, `fund paper-review SLUG --ideas 20000`): the amount is added as cash for that run only, the cash floor goes to 0 and the position cap stretches to fit, and only buys of names **not already held** survive (≤ 5, by confidence) — nothing held is sold, trimmed or added to. Nothing is installed in the watches and no outcome is seeded: each idea's plan waits under `account_ideas` (60-day TTL) and `take_idea` installs it when a sync sees the name bought, so a passed-on suggestion never alerts as "plan only". Results go to the page and Telegram.
- **Target reached is a take-profit, not a max drop.** A kill-rule row whose only reason is `price_above` alerts under 🎯 *target price reached, consider taking profit*; it used to share the 🟡 max-drop headline, which says the opposite.

The sidebar shows Nordic real money → Accounts → What-If Lab. The model-comparison sims, paper portfolios and live sleeves are still served but off the sidebar; `FUND_WEB_SHOW_ARCHIVED=1` lists them again.

---

## Risk limits (`RiskConfig`, enforced in `guardrails/rules.py`)

| Limit | Default | Notes |
|---|---|---|
| `max_position_pct` | 18 | Clipped, not rejected — the trade shrinks to fit |
| `max_positions` | 10 | the real book runs **12** (since 2026-10-19); its mandate refers to the Risk Limits block rather than repeating the number, so a change here no longer edits the mandate (which shadow candidates pin) |
| `max_sector_pct` | 35 | NAV weight in any one GICS sector |
| `min_cash_pct` / `max_cash_pct` | 12 / 25 | per-fund — all five configs currently run **5 / 10** (the real book because ISK is taxed on total balance) |
| `min_trade_sek` | 2,500 | below this, fees eat the edge; a full exit is exempt, or a sliver could never be sold |
| `max_turnover_pct` | 25 | per run; sells take turnover before buys, each side by confidence |
| `stale_after_days` | 5 | stale data blocks **buys** only |
| `cold_start_*` | 80 / 50 | lift the turnover cap when deploying from cash |
| `region_targets` | `{}` | % of NAV per region; only the ceiling (target + tolerance) is enforced |
| `region_tolerance_pct` | 10 | band around each regional target |
| `style_targets` | `{}` | % of NAV per style bucket; ceiling only, and it under-counts what it could not classify |
| `style_tolerance_pct` | 10 | band around each style target |

Fees: `rate` 0.10% with a 1–99 SEK floor/ceiling (`FeeConfig.calc`).

---

## Scheduling (crontab — see `deploy/cron.example`)

Everything is cron on the Pi; there is no in-process scheduler.

| Job | When | LLM? |
|---|---|---|
| `fund run` × 5 funds | Mon, staggered 09:30–17:30 CET | yes — the main spend |
| `fund check-news` | weekdays ×3–4 | no (local FinBERT); `--auto-run` can trigger a run, never within 24 h of a saved one, and not from the Monday 09:00 check (it would pre-empt the 09:30 run) |
| `fund check-stops` | every 15 min, trading hours | no |
| `fund paper-watch` | weekdays 15:30–21:30, hourly | no — numeric kill lines and horizons at live quotes; `paper-track` also runs both nightly |
| `fund earnings-watch` | weekdays 18:30 | no — heads-up the evening before a holding reports |
| `fund montrose-import --auto --notify` | every 30 min, 09–21 weekdays | no — books the account's Montrose transactions into the ledger |
| `fund montrose-reconcile --notify` | weekdays 21:45 | no — broker check; books anything left, reports drift |
| `fund paper-track` | weekdays 22:15 | yes, gated |
| `fund account-sync --all` | every 30 min, 09–22 weekdays | no — Montrose read; LLM only for a newly bought name |
| `fund account-plan` | Sun 18:11 | yes — one call per account |
| `fund account-tickets` | every 10 min, 09–17 weekdays | only for a waiting trade with news since its plan (small model) |
| `fund report-check` | weekdays 08:45 + 18:30 | yes — only when a holding has a new report (N-sample consensus) |
| `fund rules-book --if-due --notify` | weekdays 10:15 | no — opens the rules-only book, then rebalances it each quarter |
| `fund mark --if-trading-day` | weekdays 17:55 | no — stores the real fund's value after the close, so its chart has a point every trading day |
| `fund refresh-universe --notify` | Sun 17:11 | no — brings the Nordic stock list up to date from Yahoo's screener |
| `fund shortlist-warm` | Sun + Wed 18:40 | no — F-scores for the shadow shortlist, outside the run |
| `fund optimize` × 5 | Sun 02:00–04:00 | yes — **gated, see below** |
| `deploy/backup.sh` | daily 03:00 + post-run | no |

The account jobs, montrose-import --auto, earnings-watch, report-check, rules-book, mark, paper-watch, refresh-universe and shortlist-warm are installed by `deploy/managed_cron.sh` on every deploy, as a marked block in the crontab; everything else is pasted by hand from `deploy/cron.example`.

Run times are staggered so the funds don't collide, and each is placed 30 min after its market's open. `fund run` gates itself on holidays; the others don't need to. Each fund's `run` also holds an exclusive lock (`<db>.run.lock`), so a second one started while it is still going exits without doing anything.

---

## Learning loop (how the fund improves)

- **`fund optimize`** creates a *Decision Guidance* artifact with a bounded native instruction-only search (default seven calls, 2,048 output tokens/call, low reasoning; durable reservations/checkpoints and no SDK retries) from `(decision → mandate-horizon outcome)` pairs, as an **inactive candidate** under `compiled/candidates/<fund>/`. Compilation no longer replaces active guidance; `build_prompt` only reads the existing active guidance artifact. `fund compare-guidance` reuses frozen prompts, consensus and guardrails, then checks cumulative allocation feasibility; `fund score-guidance` measures buy-and-hold portfolio returns after fees from supplied daily valuations. Opt-in `shadow` config records fresh weekly comparisons before outcomes; `fund collect-guidance` (also called after saved weekly runs) collects adjusted histories/FX and scores allocations at a future common close. Artifacts are immutable under the database parent’s `shadow/<fund>/`; invalid/incomplete cases never auto-retry model calls or promote. `fund evaluate-guidance` reconstructs archived scores and reports coverage and descriptive performance across non-overlapping periods, stratified by exact candidate/incumbent/configuration. Statistical promotion thresholds and a promotion gate remain to be implemented (see `docs/LEARNING.md`). It is **hard-gated**: `min_outcomes` (30) evaluated outcomes *and* `min_examples` (25) usable run-level examples. Below either, it logs and skips at zero cost — the search holds out 20% and evaluates up to three runs from that slice, so at 8 examples it was selecting on 2 runs against ~2pp of weekly excess-return noise, and the artifact would have looked like an improvement while being none. The Nordic fund has met these gates using pooled history; that qualifies it for search, not promotion. Failed MIPRO runs are not resumable; new bounded searches support explicit checkpoint resume.
- **Shadow comparison is on for the Nordic fund (since 2026-10-12)**: `shadow.candidate` pointed at the 2026-09-23 bounded-search candidate until the 2026-10-19 mandate edit (max positions) invalidated it; it is commented out until a candidate searched under the current mandate exists. The `no_lessons` variant continues (recreate it with `--replace` after any mandate change). The fund has no active guidance, so the incumbent arm is mandate + lessons. The **incumbent arm is the decision actually traded** (the run's own consensus, guardrails recomputed for both arms; `registration.incumbent_source = production_run`), so each pair pays only for its candidate arm: ≈15 heavy calls a week in all (5 production + 5 per pair). Re-asked-incumbent records stay a separate evidence group. Failures are reported and never block the run. `fund evaluate-guidance` reads the results; promotion is still a manual decision until the gate in `docs/LEARNING.md` exists. A second pair per run, `shadow.variants: [no_lessons]`, asks the same frozen prompt with its lessons block removed (`experiments.candidate_prompt` strips exactly `fields["learnings"]`, giving the prompt `build_prompt` makes with no lessons), so it measures whether the lessons help; created once with `fund shadow-variant no_lessons`, refused before any call on a run without lessons, keyed apart from the primary pair, and labelled in `evaluate-guidance` (a positive advantage there means the lessons cost return).
- **The rules-shortlist shadow pair** (`engine/shortlist.py`, variant `rules_shortlist`, Nordic fund). Asks whether the model decides better when a formula picks its candidates. The weekly run builds a second candidate list while its data is live: held and pinned names, then the top names by the mean of their 3/6/12-month returns above 500M SEK market cap and 0.5M SEK daily turnover, `top_n` in all, one listing per company. Each block ends with a line giving that momentum and the F-score (shown, not filtered on; cached a month in `app_meta`, fetching stops after five misses in a row or 120 seconds; `fund shortlist-warm` fills the cache on Sunday and Wednesday evenings for twice the list's size, because on the first live run Yahoo, having just served 1,605 price histories, refused every statement and all 75 names read "n/a"). News is fetched for those names too. The rendered block and the features of names only that arm saw are saved under the snapshot's `alternatives`; the real prompt and the run's own frozen case are untouched. `experiments.candidate_prompt` swaps the universe block for the candidate arm, and `variant_snapshot` gives that one pair a copy of the case widened by its extra names, so a name with no price history later can leave this pair unscored without touching `no_lessons`. Not built when a region or style mix is managed. Everything in it fails open: a problem costs the shadow pair and is printed, never the run. One more pair a week, so ≈5 more heavy calls.
- **Archived shadow cases are compared as cases, never as raw JSON** (`experiments.same_case`, since 2026-12-14). Adding a field with a default to anything a frozen case holds (`TickerFeatures`, `Position`, `RiskConfig`, `LLMConfig`, `FeeConfig`) changes a fresh dump of every archived case and every hash made from one. In November three such fields were added, and the only two pairs ever recorded (12 Oct) were refused as "lineage disagree" every week after and never scored. The collector and `evaluate-guidance` now read both sides through the model, and check the archive's own hashes against each other. A field that is removed, renamed or changed still fails, as it should.
- **Two kinds of learning.** `generate_learnings` produces *calibration* lessons statistically (Wilson intervals over hit rates by confidence band); `generate_qualitative_learnings` distils *what happened and why* from a batch review of matured outcomes. `surviving_lessons` checks new lessons for minimum supporting tickers; it does not yet test their forward predictive value.
- **Report-reaction experiment** (`engine/report_events.py`, Nordic only, since 2026-10-11). Tests whether the model can tell a report-day drop the report doesn't justify from one it does. Research says reactions usually *continue* (post-earnings drift), so buying every drop is not the hypothesis; the filter is. It can't be backtested honestly (the model may know how past reports went), so: `fund report-study` measures base rates from price history for free; `fund report-watch` (weekdays 18:15) logs each report moving a stock ±5% vs the index, judges up to `max_judged_per_day` of the biggest drops at medium reasoning (quotes checked against the coverage; no surviving quote → `unclear`; no coverage → no call), scores every event at +5/+20/+28 trading days, and sends a Telegram digest of overreaction calls; `fund report-results` compares verdicts. It never trades or touches the weekly prompt. Pinning flagged names into the run is a later, deliberate switch once verdicts mature.
- **Held positions' reports: report-check + earnings watch** (real fund). `fund report-check` (`engine/report_check.py`, built 21 Oct, merged 30 Oct) finds a holding that just reported (Yahoo calendar, else report headlines), reads the coverage against the logged theses with an N-sample consensus at the fund's own model → thesis intact/strengthened/weakened/broken and EXIT/TRIM/HOLD/ADD, quotes checked (a sample with none surviving counts as unclear/hold), filed as a `report_review` — on the dashboard, scored like stop/target reviews, and a trim/exit gets a Montrose ticket. **Only coverage dated on/after the report day is read** (`dated_since`): on the report morning `find_coverage`'s ±10-day window is mostly the week's previews. It runs 08:45 (before the open) and 18:30. `fund earnings-watch` (`engine/earnings_watch.py`) is the evening-before heads-up with the thesis, from Yahoo's calendar (5 of 11 holdings at launch); it had its own one-call verdict for a day (29–30 Oct) until the duplicate was found and the verdict handed to report-check. Yahoo's news feed had **nothing** on Invisio's 30 Oct report, while MFN (`mfn.se/a/<company>.rss`) carried the full release tagged `sub:report:interim` — the obvious next coverage source for 7 of 11 holdings.
- **Flow studies (free, no model calls).** Three base-rate studies decide whether a signal earns a place before anything reaches the screener or the prompt. `fund volume-study` reads the price cache and splits heavy-volume days (≥ 2.5× the 20-day average) into up and down days against every day, with abnormal returns at +5/+20/+28 trading days — the screener rewards heavy volume either way today. `fund insider-study` reads FI's insider register (`data/insiders.py`, its CSV export, matched by **ISIN**; Swedish issuers only) and scores any buy, cluster buy (2+ managers in 30 days) and any sell from the first close *after publication*. Programme grants, revised/cancelled filings and non-share instruments are dropped, and a manager's fills on one day must total ≥ 100k SEK. Being mechanical, it can be backtested honestly. financedata's own insider reader is dead (404, and it matched ticker text inside issuer names). `fund momentum-study` replays the screener's price score (1/5/20/60-day returns, trend, RSI, 52-week high, volume) against the mean of the 3, 6 and 12 month returns: at every month end it takes the top `top_n` of each from that day's prices and scores both lists against the index at +20/+28/+63 trading days, one observation per month end. The fundamentals terms are not replayed (the cache has no history), the universe is today's survivors, and a one-day move past 5× is treated as a data break (Yahoo leaves some reverse splits unadjusted).
- **F-score (free, not yet in any prompt or screen).** `fund fscore TICKER… [--as-of DATE]` (`data/fscore.py`) scores Piotroski's nine tests on the last two annual reports from Yahoo's statements. A test whose rows are missing is unknown and left out of the total (a bank has no current ratio or gross margin), so the result reads `6/7`, not `6/9`. `--as-of` reads only fiscal years that ended 90 days or more before the date. It measures direction between two years; the screener's quality terms measure levels.
- **Rules-only baseline book** (`engine/rules_book.py`, `fund rules-book`). A paper book that follows a formula with no model anywhere, so there is something to measure the model's judgement against: every name with twelve clean months of prices, above a market-cap floor (2,000M SEK) and 0.5M SEK median daily turnover, ranked by the mean of its 3/6/12-month returns; walking down the ranking a name is kept only if its F-score passes (5 of 9, judged on the share of answerable tests, at least 6 answerable); the first 10 are held at equal weight and the list is redrawn every 91 days. A rebalance sells leavers, trims a stayer only past 1.5× its equal share, and splits the cash across joiners. The rule is stored in the book at creation (`paper_rules` meta) and read back at every rebalance, so the yardstick cannot drift. It books nothing into a shut venue or without a live SEK price, and never opens or rebalances with fewer names than the rule asks for. It also refuses a selection built on a throttled Yahoo, which answers with empty statements and no market cap exactly as a company with neither would: more than 3 candidates without statements, or more than a quarter of rankable names without a market cap, books nothing (13 Dec: 39 of 39 candidates came back empty minutes after the same names had scored). `paper-track` marks its NAV and scores its outcomes but runs no watches and draws no lessons from it. It is a `paper`-kind book, so it is at `/paper/rules-baseline`. The five-month replay that prompted it (8 Jul to 11 Dec 2026: fund +13.9% time-weighted, this rule +25.8%, OMXSPI +6.0%) is one sample decided by a few names, not evidence.
- **Pooling.** `optimizer.pool_configs` lets a fund train on other funds' examples, sharing the trainset while each still compiles and applies its own guidance.

---

## File map (key files)

```
config/config*.yaml           One per fund: mandate + universe + risk + model + cadence
config/mandate*.md            The system prompt — investment policy in prose
config/universe*.csv          name,yahoo_ticker,isin,country,exchange,sector,enabled
src/fundmgr/config.py         AppConfig + all sub-configs; get_enabled_tickers, load_universe
src/fundmgr/cli.py            Every `fund` command; the weekly run pipeline lives here
src/fundmgr/engine/client.py  call_llm / call_llm_consensus — OpenAI structured outputs, Anthropic JSON
src/fundmgr/engine/schema.py  Action + DecisionRun — the contract the model answers in
src/fundmgr/engine/prompt.py  build_prompt: mandate + macro + state + limits + universe + learnings
src/fundmgr/engine/evaluator.py   Score matured outcomes; calibration + qualitative learnings
src/fundmgr/engine/thesis_check.py  Did it work *because* of the thesis, or in spite of it
src/fundmgr/engine/optimizer.py    Bounded instruction search → inactive guidance (gated)
src/fundmgr/engine/whatif.py       What-If Lab: generate, load_result, promote_to_sleeve
src/fundmgr/engine/earnings_watch.py  Held names' reports read against their thesis (heads-up + verdict)
src/fundmgr/engine/sleeve_review.py  Review a live sleeve; the monitoring-plan prompt lives here
src/fundmgr/engine/report_check.py   A held name's new report vs its thesis → EXIT/TRIM/HOLD/ADD
src/fundmgr/engine/auto_fill.py    Paper fills; skips closed venues
src/fundmgr/guardrails/rules.py    Every mechanical risk check; the audit log
src/fundmgr/allocation.py     The mix arithmetic both dials share: bands, quotas, exposure, reporting
src/fundmgr/regions.py        Geographic buckets (a fact on the universe row)
src/fundmgr/styles.py         Risk/quality buckets (a reading of fundamentals — see its docstring)
src/fundmgr/data/screener.py       Momentum + trend + RSI score → top_n candidates
src/fundmgr/data/market_hours.py   Exchange calendars: is_exchange_open, dominant_calendar,
                                   is_trading_day, next_session, calendar_for, minutes_open
src/fundmgr/data/prices.py         TickerFeatures + feature build
src/fundmgr/data/release.py        Statement/report reading (gpt-4o-mini)
src/fundmgr/data/fscore.py         Piotroski F-score from the annual statements; unknown tests are not failures
src/fundmgr/data/insiders.py       FI insider register (PDMR) export reader, matched by ISIN
src/fundmgr/engine/volume_study.py / insider_study.py  Free base-rate studies for flow signals
src/fundmgr/engine/momentum_study.py  Free study: the screener's ranking vs 3/6/12-month momentum
src/fundmgr/engine/rules_book.py   Rules-only paper book: momentum + size floor + F-score, quarterly
src/fundmgr/engine/shortlist.py    The rules_shortlist shadow arm's candidate list (momentum + size floor, F-score shown)
src/fundmgr/paper.py               Sleeves: create_portfolio, parse_structured_portfolio, kill judging
src/fundmgr/accounts.py            Broker accounts: snapshot parse, sync_account (diff → fills), Telegram summary
src/fundmgr/engine/account_plan.py Plans + stances for account holdings; weekly refresh_all
src/fundmgr/engine/account_tickets.py  A plan's tickets after the open: price and news check, hold back, skip
src/fundmgr/watchplan.py           Kill/add criteria plumbing
src/fundmgr/state/archive.py       Per-run point-in-time archive: every screened name + raw fundamentals
src/fundmgr/state/store.py         SQLite — positions, cash, transactions, recommendations,
                                   decision_outcomes, learnings, caches, stops, alerts, reviews
src/fundmgr/web/app.py             FastAPI; mounts /sim* per fund, /paper, /live, /whatif
src/fundmgr/notify/                Telegram send + bot (OCR fill import)
tools/discover_tickers.py          Validates a ticker list against yfinance → universe.csv rows
```

`financedata` is a **shared local library** installed from `../FinanceData` (not on PyPI). It provides prices, fundamentals, FX, news and macro. It is not installable in a sandbox, so the full test suite only runs where it is present.

---

## Running locally

```bash
uv sync                                   # or: pip install -e .
cp .env.example .env                      # API keys + Telegram
fund init                                 # initialise a portfolio
fund run --dry-run                        # full pipeline, nothing saved
FUND_CONFIG=config/config_global.yaml fund run
uvicorn fundmgr.web.app:app --reload      # dashboard
```

Useful flags: `--force` (ignore the holiday gate), `--force-refresh` (re-fetch prices), `--skip-news` / `--skip-macro` / `--skip-fundamentals` (faster iteration).

---

## Deployment

**Moving to the Mac Studio:** [deploy/MIGRATE-TO-MAC.md](deploy/MIGRATE-TO-MAC.md). `deploy/migrate.py` exports every file git does not track (all SQLite DBs including `data/paper/`, `config/compiled/`, shadow, What-If, `.env`, `~/.financedata`) with a hash and row-count manifest, and `restore` verifies it. `deploy/backup.sh` takes the same export nightly. On macOS, `deploy/macos/launchd.py` generates launchd jobs from `cron.example` and agents from the systemd units, each job under ai-studio's `studio power run`. The Pi then runs only `deploy/watchdog.sh` (`cron.pi-watchdog`). The five funds move together, because pooling reads every fund's DB.

`deploy/deploy.sh` runs **on the Pi**, pulls the `deploy` branch, checks the `FinanceData` checkout is on the right branch, waits for any in-flight `fund run` to finish, then restarts `fundmgr-bot`, `fundmgr-web` and `fundmgr-global-web` and verifies each came back. Triggered by GitHub Actions over SSH after the tests pass; `deploy/poll-deploy.sh` (5-min cron) and the webhook only deploy or retry the revision Actions recorded as tested (`data/tested-revision`), so a red commit on `deploy` never goes live. Full provisioning: **[deploy/SETUP.md](deploy/SETUP.md)**; backups: **[deploy/BACKUP.md](deploy/BACKUP.md)**.

---

## Style conventions

- No comments unless the WHY is non-obvious — but *do* record the failure that motivated a rule
- Type hints on all function signatures
- `from __future__ import annotations` at the top of every file
- Fail open on anything advisory (calendars, aliases, notifications); fail closed on anything that moves money
- Model output is never `innerHTML` — build DOM nodes and set `textContent`


## Portfolio safety contract

Guardrails derive each trade's `sek_estimate` from target weight minus the current
position value; model estimates are advisory input only. Accepted trades reserve
cash (including fees), turnover, position slots and bucket exposure against a
projected book, sells before buys and each side in confidence order. Duplicate
tickers are rejected. Turnover rejections appear in the verdict log. No later pruning removes a funding sell.
Simulated fills never exceed an approved budget and recheck cash at execution;
a full exit (target weight 0) sells every share held whatever its budget, so a
price move since the run cannot leave a sliver behind. NAV and
sizing use marked prices; incomplete valuations block sizing and never overwrite
NAV with cost basis. The ledger rejects invalid numeric inputs, oversells and
unfunded buys atomically; reconcile missing holdings/cash before recording a fill.
Consensus and clipping preserve the highest-confidence action's monitoring plan.

The dashboard requires `FUND_WEB_PASSWORD`; no configured password means 503.
Browsers log in once at `/login` (the code only) and get a signed, HttpOnly,
SameSite=Lax session cookie for 90 days, signed with a random host key
(`data/web/session.key`, mixed with the password so a new password signs everyone out); it covers both web ports because cookies
are scoped by host. Basic credentials are still accepted for scripts, but no
response sends `WWW-Authenticate` (that challenge was the recurring browser
popup). Failed logins are throttled per client. Only the GitHub deployment
webhook bypasses authentication, retaining its own signature validation.
Browsers cannot submit authenticated cross-origin writes.
