# AI Fund Manager redesign — Design brief
_Handoff for phase 3 (UI) · 2026-12-14 · Self-contained. Detail lives in ux-brief.md, requirements.md and product-context.md._

## The product
AI Fund Manager is a private, single-user web app. In it an AI model manages a small real-money Nordic fund (about 50,000 SEK), with weekly buy, sell and hold decisions checked by mechanical guardrails. The app also mirrors the owner's own Montrose broker accounts, with a plan per holding, and includes a What-If Lab that generates portfolios. **The app never places orders.** The owner executes in Montrose, and the app syncs the fills and keeps the book. Telegram is the alert channel.

The redesign makes the whole app phone-complete. It has to never forget what real money is waiting on, and show honestly whether the AI fund is improving.

**Problem statement:** The owner needs one place that never forgets what his real money is waiting on, and that shows honestly whether the AI fund is earning its keep. An alert sends him straight to Montrose, not into the app. So today the loop closes through Telegram buttons that can be swiped away, and the evidence of improvement exists only in command-line reports.

## Primary user and context
- **One user:** the owner, a private investor and engineer.
- **Size:** the fund plus 3–4 accounts, 25–60 holdings in total.
- **Phone, daily:** a glance at "does anything need me?", often outdoors. Also used after selling via a Montrose ticket, and for the weekly run.
- **Desktop:** the same jobs with more on screen, used for analysis.
- **Access:** a public URL with a password. A login lasts weeks; state-changing actions re-ask for the password after 30 minutes idle.

## Concept and mental model
**A hybrid of Inbox and Holdings.** "The app tells me what I owe my plan today. When I've paid it, I look at what I own and why, and now and then I check whether the AI is earning its keep. Anything I don't understand, I can ask about where it stands."

**Three money classes, always visible:**
- **Real:** the fund, the accounts, real sleeves
- **Paper:** paper sleeves, the paused sims, the rules-only baseline
- **Experiment:** shadow pairs

**Totals count real money only.**

## Core jobs and condensed flows (ranked)
1. **Resolve what needs me.** Today → item → item sheet → one or two taps:
   - **Owed order:** *Open Montrose ticket* · *I placed this order*, which sets it to "waiting for the fill" until the fill is booked · *Not doing it*
   - **Broker row:** *Book* (this closes the matching orders) · *Skip*
   - **Kill or target hit:** act as for an order, or *Still holds*, which opens the plan editor
   - **Failures** (sync, stale prices, run or pair failed or skipped, missing plans, unclassified names): cannot be dismissed, and clear themselves when fixed
   - **Upcoming reports:** *Seen*
   - **"Lab run ready" / "Review ready"**

   **"All clear"** only appears with nothing failing, and shows the last sync, price and run times. An item closed elsewhere shows "Already closed in Telegram at 09:14".
2. **See each book's state.** Portfolio → the real total and today's move → books strip → book page: NAV against benchmark (1M / 3M / All), KPIs, positions with weight and P&L, cash. Foreign holdings show the local price beside SEK.
3. **Keep holding plans current.** Portfolio → holdings (filters: needs action · missing plan · book · class) → holding page. *Edit* opens one plan section per screen: thesis & kill · add criterion & add plan · target, floor, horizon. Then save.
4. **Read a weekly run.** Today item or the fund's Decisions tab → run page. Each action shows what the model wanted against what the guardrails allowed (approved, shrunk or rejected, with the rule), consensus (5/5 unanimous, 3/5 majority), confidence, stop and thesis.
5. **Judge whether the fund improves.** Evidence shows:
   - one chart of the fund, the rules-only baseline and the index, with the baseline's holdings and next rebalance date
   - experiment pairs: the question in plain words, which direction counts as good, status, periods scored out of matured with a thin flag under 8, mean, median and worst advantage in pp, wins against losses
   - the latest week's health
   - learnings

   Labelled **"Descriptive evidence only"**, with no promote button.
6. **What-If Lab.** New generation (in steps on the phone) → job progress (it keeps running if you leave; "ready" appears in Today) → run page with the result against the target mix → *Promote*, where choosing **real or paper** is required.
7. **Reference.** More → all trades, universe, prompt & guidance, archive (old books open as book pages, labelled "Archived").
8. **Understand and learn (Ask AI).** Tap the quiet *Ask* target on any card, row or section (or select text on desktop) → the Ask sheet:
   - a context chip: what's attached, its book and class, its values now
   - three suggested questions
   - a plain-text answer with a "Based on" line, then follow-ups
   - saved to Ask history with a snapshot of the values

   **It explains and never acts:** no action buttons, never buy or sell advice. Asking never triggers the re-ask.

## Navigation
- **Global:** five destinations, a **bottom bar on the phone** and a **slim labelled left rail on desktop**:
  1. **Today** (with an open-item count; failures count)
  2. **Portfolio**
  3. **Evidence**
  4. **Lab**
  5. **More**
- **Contextual:** book sections are tabs on the page (Overview · Decisions/Suggestions · Trades · Mandate/Thesis & kills). Holding, run, pair and Lab run pages are reached from items and lists.
- **Depth:** at most three levels.
- **Over everything:** the Ask sheet (a bottom sheet on the phone, a side panel on desktop), the item sheet and the re-ask sheet.

## Screen inventory, in journey order
| # | Screen | Primary action | Content priority | Type |
|---|---|---|---|---|
| 1 | **Today** | Open top item | Health line → items by urgency (failures · owed orders · kill/target · broker rows · ready · reports) → Earlier | **Key · hero** |
| 2 | **Item sheet** | Ticket / Book / Update plan | Instruction with numbers → book and class → why and what changed → consensus and confidence → age | **Key** |
| 3 | Re-ask sheet | Confirm | The action being confirmed → password | Supporting |
| 4 | **Portfolio** | Open a holding | Real total → books strip → holdings (needs action first) | **Key** |
| 5 | **Holding page** | Edit plan | Header (SEK and local price, class, book) → open items → plan → positions per book → timeline | **Key** |
| 6 | **Plan editor** | Save | One section's fields, current values | **Key** |
| 7 | **Book page** | Fund: latest run · Account: run a review | Class and name → NAV vs benchmark (+ optional baseline line on the fund) → KPIs → positions → tabs | **Key** |
| 8 | **Run page** | Open first order | Summary → wanted against allowed per action → consensus and confidence → theses | **Key** |
| 9 | Record a fill | Save | Ticker, side, shares, price, fee, date | Supporting |
| 10 | Run a review | Start | Model, runs, limits, mix, brief, "ideas only" amount | Supporting |
| 11 | Job progress | Leave (it continues) | What, since when, step | Supporting |
| 12 | **Evidence** | Open a pair | "Descriptive only" → fund vs baseline vs index → pairs → week health → learnings | **Key** |
| 13 | Pair page | — | Question → direction → stats → by period → health | Supporting |
| 14 | Baseline page | — | Rule in words → holdings → next rebalance → performance | Supporting |
| 15 | Learnings | — | Health → held vs paid → lessons in force | Supporting |
| 16 | **Lab** | New generation | Running job → past runs (promoted, real or paper) | **Key** |
| 17 | **New generation** | Generate | Profile, amount → model, runs → mixes with tolerances → deployment | **Key** |
| 18 | **Lab run page** | Promote | Result against target mix → holdings → rationale | **Key** |
| 19 | **Promote sheet** | Promote | Real or paper (required) → name | **Key** |
| 20 | More | — | Trades · Universe · Prompt · Archive · Ask history · Add account · Settings | Supporting |
| 21–25 | All trades · Universe · Prompt & guidance · Archive · Add account | — / Add | See ux-brief.md | Supporting |
| 26 | Login | Log in | Password | Supporting |
| 27 | **Ask sheet** | Send | Context chip → suggestions → thread → "Based on" → input | **Key** |
| 28 | Ask history | Open thread | Threads: question, context, date; Ask anything | Supporting |
| 29 | Ask thread | Follow-up | Snapshot (values then) → thread → link to now | Supporting |

**Required states, everywhere:**
- empty (says what will fill it)
- loading
- stale price ("price from Fri 17:30")
- error with the reason
- paper, experiment and archived labels

## Hero screen to design first
**Today with its item sheet, plus the Ask target and Ask sheet.** It carries the job that wins every conflict and is opened daily. It sets the language for money classes, urgency, freshness and failure, and for how "all clear" is earned. Design two states: **all clear**, and a **busy morning** with one of each item type.

## UX principles
1. **All clear must be earned.** Fresh sync, prices and run, with their times. A failure is an item, never a footnote.
2. **Real money is loud, paper is quiet, experiments are labelled.** Totals are real money only.
3. **One screen to understand, one tap to close.** Each item carries the instruction with numbers, the reason, and its buttons.
4. **Show the gaps.** Stale prices, missing plans, unclassified names and thin evidence are shown where they occur, with why.
5. **Explain, never act.** Ask AI makes anything understandable where it stands, and never moves money or edits a plan.
6. **Phone-complete; desktop is wider, not different.**

## Brand and tone
- **Personality:** calm, sober, honest, precise, quiet until it matters.
- **Must never feel like a trading game:** no flashing red and green, no celebration, no exclamation marks, nothing hidden to look tidy.
- **Voice:**
  - Buttons are first person ("I placed this order", "Not doing it").
  - Instructions are imperative with exact numbers ("Sell 15 of 30 IVSO").
  - It says what it doesn't know.
  - Model-written text is labelled as the model's, in plain text.
- **References:** DeepSwing's tabbed comparison (the owner's own app). No outside references were given.
- **Competitors:** none; a personal tool. Montrose is the neighbouring app, and this one must never look like it places orders.
- **Existing assets** (a starting point, not a constraint): a dark slate theme, Inter for body text, Manrope for display, Material Symbols icons, Plotly charts. The current colour-per-book scheme reuses violet and clashes emerald with "gain" green; it should not be carried over as is.

## Platform, breakpoints, accessibility
- A responsive web app, server-rendered (FastAPI + Jinja), Tailwind, Plotly, light JavaScript. No single-page app. It runs on a Raspberry Pi 5, so pages stay light.
- **Breakpoints:** design the phone at 390 px first, then desktop at 1280 px or wider. Tablet follows desktop.
- **Theme:** follows the system, with **dark and light both designed**.
- **WCAG AA contrast; body text 14 px or larger on the phone**, with no faint 10 px meta text. Touch targets 44 px or larger.
- Core actions work as plain forms; charts load after.
- **Format:** English UI; numbers like 1,234.5 SEK; signed percentages; SEK with the local price beside it.

## Must-haves vs won't-haves
**Must:**
- the cross-book "needs me" list with the item types above
- all pages redesigned
- phone-complete
- the Evidence and Experiments view
- labels for the three money classes
- dark and light themes
- AA contrast
- Ask AI with history

**Should:**
- the real total across books
- upcoming reports ahead of time
- room for a comparison across funds and models

**Won't (do not invent these):**
- placing orders
- a promote button for experiments
- changes to the decision pipeline, guardrails, experiments or Telegram bot
- a comparison view across funds and models
- multi-user features and onboarding
- login hardening
- web lookup in Ask AI

## Key scenarios
1. **Breakfast glance:** all clear with times, or a short list, in about 30 seconds.
2. **Stop alert:** he sells via the Montrose ticket, the sync offers the fill, *Book* closes the order. If the Telegram button was swiped away, Today still has it.
3. **Something broke:** a sync or pair failure sits in Today with the reason, so "all clear" never lies.
4. **Weekly run on the phone:** wanted against allowed, consensus, confidence, then he places the orders.
5. **"Is it working?":** fund against baseline against index, and the pairs, with thin evidence flagged.
6. **Learning:** he taps a pair row and asks "is 5 periods enough to say anything?", gets an answer grounded in that pair's stats, and finds it again later in Ask history.

## Riskiest assumptions (for phase 4)
- Alerts send the owner to Montrose, so the app is reached by a daily habit, not by deep links. The design depends on Today being opened unprompted.
- "Nothing missed" target: zero open items older than 24 h.
- The Experiments view is worth reading only if enough matured periods exist. Check it against a real `fund evaluate-guidance` report.
- Ask AI answers stay grounded and never read as advice, using only the app's data and the model's knowledge, with no web lookup.
- The phone can hold every job, including the What-If configuration and plan editing.

## Inputs still wanted before or in phase 3
- One real `fund evaluate-guidance` report.
- Screenshots of the current home, an account page and the Lab with real data, for real lengths and number widths.
