# AI Fund Manager — Product context
_Sources: code on the `deploy` branch, commit `87e05f1` (templates in `src/fundmgr/web/templates/`, `docs/ROADMAP.md`) · idea-brief.md · 2026-12-13_

_Track: **redesign**. Unlike the feature track, nothing below is fixed. It records the current app as the starting point; navigation, layout and look are open for phases 2–3. Each entry is marked **observed** (with its source) or **assumed**._

## The product in one paragraph
A single-user, server-rendered web app where the owner reads and acts on an AI-managed real-money Nordic fund (about 50,000 SEK), mirrors of their own Montrose broker accounts, and a What-If Lab that generates portfolios. The app never places orders: it tells the owner what to do and keeps the book after they confirm. Telegram is the alert channel; the web app is where the owner reads, checks and edits. **Observed** (`base.html`, `index.html`, idea-brief).

## Users and roles
- One user: the owner. Single-password login, no roles. **Observed** (brief); login template not reviewed.
- Two modes: arriving on the phone from a Telegram alert, and weekly review on desktop. **Assumed** (from the brief; no usage data).

## Platform and breakpoints
- Responsive web; Tailwind breakpoints `sm`/`md`/`lg`. **Observed** (`base.html`).
- Below `md` the sidebar is hidden behind a hamburger with a backdrop; above `md` it is fixed at 224 px (`w-56`). **Observed** (`base.html`).
- Content max width 1400 px. Tables drop columns on small screens (Shares and Avg cost hidden below `sm`, Current below `md`). **Observed** (`index.html`).
- No PWA, bottom nav or phone-specific layout. **Observed** (`base.html`).

## Navigation model
- **Global:** a left sidebar in labelled groups. **Observed** (`base.html`):
  - **Nordic · Real money:** Portfolio (home `/`), Decisions, Trades, Universe, Learnings, Prompt
  - **Accounts:** All accounts, then one link per account; the account you're on expands to Suggestions, Trades, Thesis & kills
  - **Research:** What-If Lab
  - **Simulation / Live / Paper:** only shown when asked for or when you're already on one. Four sims × 5 sub-pages, Live Sleeves, Paper Portfolios, each expanding when active
- **Contextual:** sub-pages expand inline under the active book. There are no in-page tabs except chart period and viz toggles. **Observed**.
- **Depth:** two levels (area → book → sub-page). The same five sub-page names (Portfolio, Decisions, Trades, Learnings, Prompt) repeat for each book. **Observed**.
- Top bar: hamburger on mobile, plus a breadcrumb/page title. No global search, no account switcher, no total across books. **Observed** (`base.html`).
- The rules-only baseline lives at `/paper/rules-baseline`, off the sidebar. **Observed** (brief; route not opened).

## Screens relevant to the redesign
| Screen | Purpose | Primary action | Notes |
|---|---|---|---|
| Portfolio (`/`, `index.html`, 411 lines) | Fund home | Resolve a "Decision to action" | Order: action list → 6 KPI tiles → NAV vs benchmark → composition (treemap/bubbles) → positions table → last decision. Action and reference content mixed. **Observed** |
| Decisions (`history.html`) | Run history | Read | Actions with size, confidence, stop. **Observed** |
| Trades (`transactions.html`) | Fill ledger | Read | **Observed** (file name only) |
| Universe (`universe.html`) | Buyable stocks | Read | **Observed** (file name only) |
| Learnings (`learnings.html`) | Learning health and lessons by category | Read | **Observed** |
| Prompt (`prompt.html`) | Mandate, kill criteria, optimised guidance | Read | **Observed** |
| All accounts (`accounts.html`) | Value, P/L, holdings per account | Add an account (Montrose, screenshot or JSON) | **Observed** |
| Account / sleeve (`sleeve.html`, 988 lines, plus the 483-line `_sleeve_review.html`) | One broker account | Act on "Needs attention"; edit plans; record a fill; run a review | Inline per-holding forms for the watch plan (kill, add, max drop, horizon, floor, target, note) and the add plan (book, max weight, tranche, target, anchor). Very long on a phone. **Observed** |
| What-If Lab (`whatif.html`, 802 lines) | Generate a portfolio | Generate, then promote to a sleeve | Profile, model, runs, amount, regional and style mix with ± tolerances, deployment. Past runs below. **Observed** |
| Experiments | Shadow-pair results | — | **Does not exist**; CLI only (`fund evaluate-guidance`, `cli.py:4524`). **Observed** |

## Visual language
All **observed** in `base.html` (Tailwind CDN + a small custom CSS block) and `index.html`:
- **Colours and roles:**
  - Background slate-950; cards `#0f172a` with 6% white border; sidebar slate-900
  - Text: slate-100 primary, slate-400/500 secondary, `#475569` labels
  - Primary accent blue (`#3b82f6`, `#60a5fa`) for the active nav item, tabs and weight bars
  - Semantic: green `#34d399` positive/buy, red `#f87171` negative/sell, slate `#64748b` hold/neutral, amber `#fbbf24` waiting/attention
  - **Book identity by colour:** real fund blue (default), accounts teal `#14b8a6`/`#2dd4bf`, What-If violet `#a78bfa`, GPT sims stone `#78716c`, Claude sims violet `#7c3aed`, live sky `#0ea5e9`, paper emerald `#059669`. Violet is used twice (What-If and the Claude sims) and emerald clashes with "positive" green
  - Simulation banners: tinted strips (amber, violet, emerald or sky) above the content reading "SIMULATION — … · Not real money". The real fund has no banner; real money is marked only by the sidebar group label
- **Type:** Inter (body, 400–600), Manrope (display, KPI values 22 px/800, card titles 13 px/700). Body text in tables 13 px; labels 11 px uppercase with letter-spacing; many 10–12 px meta lines. Small sizes are common.
- **Spacing, radii, elevation:** cards 14 px radius, padding 18–20 px; inner items 12 px radius (`rounded-xl`); badges 5 px; buttons 8 px (`rounded-lg`). Flat, no shadows; depth from borders and subtle gradients.
- **Icons and imagery:** Material Symbols Outlined, 15–18 px, one per card title and nav item. Charts in Plotly (NAV line, treemap) plus a custom canvas bubble chart. No imagery.
- **Density:** dense, data-table-heavy desktop layout; cards stacked with 20 px gaps; KPI grid 2 → 3 → 6 columns.

## Components in use
**Observed** (`base.html`, `index.html`, `sleeve.html`):
- Sidebar `nav-link` (default, hover, active), group labels, dividers
- `kpi-card` (label, value, sub), `card` with `card-header` and `card-title` plus icon
- `data-table` (uppercase head, right-aligned numbers, hover row, tfoot for cash), weight bar
- `badge` (buy, sell, hold, plus tone variants), period tabs `ptab`
- Action card: tinted border by tone, verdict badge, ticker and name, source badge, instruction line, Changed/Why lines, buttons *I placed this order* (green solid) and *Not doing it* (outline)
- Flash banner (ok/error), simulation banner, `<details>` for earlier items, empty state (small, centred, faint)
- Forms: plain labelled inputs in grids; post-and-redirect, no inline validation seen. **Assumed** for the last part

## Conventions
- **Naming:** "Decisions to action", "Needs attention", "Thesis & kills", "Ideas only", "Not doing it". Plain, first-person buttons. **Observed**.
- **Confirming actions:** POST form, then redirect with a flash message. No confirm dialogs seen. **Observed** (`index.html`); assumed for the rest.
- **Empty states** name the command that fixes them ("run `fund run`", "send `/run` in Telegram"). **Observed**.
- **Voice:** direct and honest about limits ("you place the orders, the fund never trades for you"). **Observed**.
- Amounts in SEK with thousands separators; percentages signed (`+1.23%`). **Observed**.
- Model-written text (thesis, rationale, market summary) is rendered with Jinja autoescape, so as plain text. **Observed**; autoescape config assumed on.

## Constraints
- **Stack:** FastAPI + Jinja server templates, Tailwind via CDN, Plotly, light vanilla JS. Must stay buildable here; no SPA rewrite. **Observed** plus brief.
- **Runtime:** runs on a Raspberry Pi 5 at home. **Observed** (owner's setup), so keep pages light.
- Data model as visible: books (fund, accounts, sleeves, paper, sims), positions, runs/decisions with actions, reviews (verdict, instruction, status), watch and add plans per holding, fills, learnings, shadow-pair results. **Observed** in templates; schema not read.
- **Must not change:** the decision pipeline, guardrails, experiments, Telegram bot. No order placement and no promote button. **Brief**.
- **Accessibility:** no stated target. Small faint text (`#334155` on `#020617` in empty states) is well under WCAG AA. **Observed**; target level **assumed** to be AA.

## Not seen / assumed
- How the pages look rendered with real data. I worked from templates, not screenshots, so real lengths, number widths and crowding are unknown.
- Real `fund evaluate-guidance` output, so the Experiments content will be modelled on the fields in the brief.
- Login page, Telegram message formats and deep links (which URL an alert opens).
- `transactions.html`, `universe.html`, `book_history.html`, `live.html`, `paper.html` were not read in detail.
- Usage: how often each page is opened, and on which device.
