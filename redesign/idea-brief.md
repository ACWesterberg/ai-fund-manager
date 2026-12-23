# AI Fund Manager: idea brief for a UI redesign
_Track: redesign of an existing product · Product: AI Fund Manager · see product-context.md_

Written 2026-12-13 from the repo's live `deploy` branch (commit `87e05f1`).
The product description and current UI come from the code. The sections
"Problems to solve" and "Open questions" are assumptions to confirm.

## The idea in one paragraph

AI Fund Manager is a personal, single-user system in which an AI model acts as a discretionary fund manager. Once a week each fund is given its mandate, its current portfolio, a screened shortlist of stocks and its own past lessons, and it returns buy, sell and hold actions. Mechanical risk rules then approve, shrink or reject each action. The system never places orders: the owner executes in their broker (Montrose) and the app keeps the book. Its deeper purpose is learning: every decision is scored against the outcome after a set horizon, the lessons feed later decisions, and side experiments test whether each part of the process actually helps.

## User and context

- **One user:** the owner, a private investor running a small real-money Nordic book (about 50,000 SEK start) alongside their own broker accounts.
- **Two contexts of use:**
  - **Phone:** usually arriving from a Telegram alert that asks for an action or a look.
  - **Desktop:** for weekly review and deeper reading.
- **Telegram is the alert channel.** It carries run summaries, stop alerts, kill-criterion triggers and trade-ticket buttons. The web app is where the owner reads, checks and edits.

## What the product contains

| Area | What it is | Status |
|---|---|---|
| Nordic real-money fund | The weekly AI-managed book: 5-sample consensus vote, guardrails, stops, report checks | Active, the main focus |
| Broker accounts | Mirrors of the owner's own Montrose accounts. The owner decides every trade; the app writes a monitoring plan per holding and alerts | Active |
| What-If Lab | Generates a from-scratch portfolio for any fund profile and amount, with optional regional and style mix, and can promote it to a monitored sleeve | Active |
| Shadow experiments | Each weekly run of the real fund is also asked alternative versions of the same question on the same frozen inputs. No trades are made; each pair is scored later at a common close | Active, no UI |
| Rules-only baseline book | A paper book that follows a formula with no model in it (top 10 by 3/6/12-month momentum passing an F-score filter, equal weight, redrawn quarterly), as a yardstick for the fund | Active, hidden under archived paper portfolios |
| Four simulated funds | Global and Buffett-screen books, paired GPT vs Claude on the same mandate | Paused, off the sidebar |
| Paper portfolios and live sleeves | Older simulation and mirror books on the same engine | Archived, off the sidebar |

### The shadow experiments in more detail

Three pairs are defined for the Nordic fund. In each, the "incumbent" is the decision actually traded and the "candidate" is the alternative.

| Pair | Question it asks | A positive advantage means |
|---|---|---|
| `no_lessons` | Do the lessons injected each week improve decisions? | The lessons cost return |
| `rules_shortlist` | Does the model decide better from a formula's shortlist than from the screener's list? | The formula's shortlist was better |
| Guidance candidate | Does an optimised guidance text beat the current prompt? | The candidate guidance was better |

- The guidance candidate pair is switched off until a candidate searched under the current mandate exists.
- The `rules_shortlist` pair is skipped until it has been created once on the host (`fund shadow-variant rules_shortlist`).
- Results exist today only as a command-line report (`fund evaluate-guidance`): status per pair, matured non-overlapping periods scored, and mean, median and worst advantage with wins and losses.
- It is descriptive evidence only. There is no promotion gate yet; promotion is a manual decision.
- A failed or skipped pair never stops the real run, so it is easy to miss.

## Current UI

A server-rendered, dark-themed, multi-page app with a left sidebar (FastAPI + Jinja templates, Tailwind, Plotly charts) behind a single-password login.

**Fund pages**
- **Portfolio (home):**
  - "Decisions to action" list with *I placed this order* and *Not doing it* buttons.
  - Six KPI tiles: NAV, total P&L, TWR, alpha, max drawdown, cash.
  - NAV vs benchmark chart (1M / 3M / All).
  - Portfolio composition, open positions table and last decision.
- **Decisions:** history of every run with its actions, size, confidence and stop.
- **Trades:** the ledger of fills.
- **Universe:** the list of stocks the fund may buy.
- **Learnings:** learning health (matured outcomes, independent weeks, thesis coverage) and lessons.
- **Prompt:** the mandate, kill criteria and optimised guidance.

**Account pages**
- **All accounts:** value, P/L, holdings and last trade per account; add an account from Montrose, a screenshot or JSON.
- **Account or sleeve page:**
  - "Needs attention" and a holdings list.
  - Per-holding editors for the watch plan (kill criterion, add criterion, max drop, horizon, price floor and target) and the add plan.
  - Record a fill.
  - Run a review, with model, limits, mix and brief.
  - "Ideas only" suggestions for new money.
- **Suggestions** and **Thesis & kills** per account.

**What-If Lab**
- Generation form: profile, model, runs, amount, regional mix, risk and quality mix, deployment.
- List of past runs.
- Promote a run to a sleeve.

**Not in the UI at all**
- Shadow experiments and their results.
- The rules-only baseline as a comparison (its book page exists at `/paper/rules-baseline`, off the sidebar).
- F-score and the momentum, volume and insider studies (command line only).

## Problems to solve (assumptions, please confirm)

- The navigation grew by accretion: three active areas plus three archived ones, each with its own sub-pages and colour.
- The home page mixes "what needs me today" with reference material.
- The account page is very long and form-heavy (about 1,000 lines of template), which is hard to use on a phone.
- There is no view across everything: total value over fund and accounts, or all open actions in one place.
- The experiments that decide whether the fund is improving are invisible in the app.
- The baseline the fund should be measured against sits in an archived section.
- The roadmap has an open question about a head-to-head comparison view across funds and models, and whether to move from a sidebar to tabs.

## Requirements

### Functional

1. Show at a glance what needs the owner's action now, across the fund and all accounts: owed trims and exits, triggered kill criteria, reached targets, upcoming reports.
2. Let the owner resolve an action in one or two taps: placed, not doing it, or open the Montrose ticket.
3. Show each book's state: NAV, return against benchmark, cash, positions with weight and P&L.
4. For every holding, show why it is held and what would end it: thesis, kill criterion, add criterion, target, horizon. Each must be editable.
5. Show each decision as "what the model wanted" against "what the guardrails allowed", with consensus strength (unanimous or majority) and confidence.
6. Keep the learning loop readable: outcomes scored, whether a thesis held or merely paid, lessons in force.
7. Keep the What-If Lab flow: configure, generate (a long-running job), compare result with target mix, promote.
8. Keep trades, universe and prompt as reference pages, with less prominence.
9. Keep archived books reachable without cluttering the navigation.
10. Add an Experiments view to keep an eye on the shadow runs:
    - Each pair with the question it asks in plain words.
    - Per pair: status, matured non-overlapping periods scored out of matured (the evaluation's default minimum is eight), mean, median and worst advantage in percentage points, wins against losses.
    - Which way is good, in words per pair, because a positive advantage means opposite things for different pairs.
    - Health of the latest week: whether each pair ran, was skipped or failed, and why.
    - An honest label: descriptive evidence only, too few periods flagged as such, and no "promote" button.
    - Fund against the rules-only baseline and the index on one chart, with the baseline's current holdings and next rebalance date.

### Non-functional

- Phone-first for the action and monitoring views; desktop for analysis.
- Real money must be unmistakable from simulation and from experiments everywhere.
- Honest about uncertainty: stale prices, unclassified names, missing plans, failed runs and thin evidence are shown, never hidden.
- All amounts in SEK, with a foreign holding's own-currency price beside it.
- Model-written text is always rendered as plain text, never as HTML.
- Must be buildable in the existing stack (server-rendered templates, light JavaScript); no rewrite to a single-page app is assumed.
- Single user, password login, no roles or onboarding.

### Out of scope

- Placing orders from the app.
- Changes to the decision pipeline, guardrails, experiments or Telegram bot.
- A promotion gate or button for experiment results.
- Multi-user features.

## Open questions for the design phases

1. Should there be one home across the fund and all accounts, or should the fund stay the home page?
2. Sidebar, tabs or bottom navigation on the phone?
3. Should Experiments be its own top-level area, or part of Learnings?
4. Should the rules-only baseline appear on the fund's main NAV chart as a second comparison line, or only in Experiments?
5. Is a comparison view across funds and models wanted while the sims are paused?
6. How much of the plan editing belongs on the phone, against read-only there and edit on desktop?
7. Stay dark-only, or add a light theme?

## Useful inputs to attach

Screenshots of the home page, an account page and the What-If Lab, plus the output of one `fund evaluate-guidance` report, so the design works from real content.
