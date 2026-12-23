# AI Fund Manager redesign — UX brief
_Phase 2 · UX discovery · 2026-12-13 · Inputs: [requirements.md](requirements.md), [product-context.md](product-context.md)_
_Status: **approved 2026-12-14**, including Ask AI, its two defaults (same provider with a daily cap; no web lookup), the additions ("ready" items, "waiting for the fill") and the four recommendations._

## Problem (from requirements)
The owner needs one place that never forgets what his real money is waiting on, and that shows honestly whether the AI fund is earning its keep. An alert sends him straight to Montrose, not into the app. So today the loop closes through Telegram buttons that can be swiped away, and the evidence of improvement exists only in command-line reports.

## Concepts considered

| | A · Inbox | B · Holdings | C · Journal |
|---|---|---|---|
| Idea | A to-do list that should be empty | The unit is the stock you hold, across all books | A timeline of everything that happened |
| Mental model | Clear the inbox; zero = all clear | My theses and their plans | A ship's log |
| Optimises for | Nothing missed; a 30-second glance | Plan editing; one place per holding | The learning loop; "why did this happen" |
| Sacrifices | Browsing; plans sit one level down | Book state; failures have no home | Current state; gets long |
| Daily glance | Best | Good | Fair |
| Nothing missed | Best | Good | Good |
| Plan editing on phone | Fair | Best | Weak |
| Judging improvement | Fair | Weak | Best |
| Must-have coverage | High | Medium | Medium |
| Build on Jinja | Simple | Medium | Medium |
| Day 1 vs day 100 | Holds up | Holds up | Gets long by day 100 |
| Differentiation from Montrose | Clear: Montrose has no "owed to my plan" list | Partial: Montrose also lists holdings | Clear |

**Chosen: a hybrid of A and B (owner agreed, 2026-12-13).**
- The Inbox (Today) is home.
- Holdings across all books are the main second place, with one page per holding that carries its plan and story.
- Evidence gets its own area.
- The Journal survives as the timeline inside each holding and each book.

**Why the others lost:**
- **C as the main model:** weak on current state and gets long.
- **A alone:** buries the plans, which are job 3.
- **B alone:** gives failures and book state no home, and failures must reach "needs me".

## Mental model
"The app tells me what I owe my plan today. When I've paid it, I look at what I own and why, and now and then I check whether the AI is earning its keep."

Three money classes are always visible:
- **Real:** the fund, the accounts, real sleeves
- **Paper:** paper sleeves, the sims, the rules-only baseline
- **Experiment:** shadow pairs

Totals count **real money only**.

## User journey map

| Stage | Goal | Actions | Thoughts and feelings | Pain today | Opportunity |
|---|---|---|---|---|---|
| 1. First week after the redesign | Find familiar things | Opens Today, explores tabs | "Where did Decisions go?" | Muscle memory for the sidebar | Old URLs redirect; Today items link to the familiar pages |
| 2. Daily glance (phone) | Know if anything needs me | Opens app → Today | "Am I clear? Can I trust that?" | Actions spread over three places; no proof of freshness | All clear shows the last sync, price and run times |
| 3. After an alert | Make the book match what I did | Sells via the Montrose ticket → later books the row | "Did it register?" | A swiped bot button loses the item | The row and the open order sit in Today until booked |
| 4. Weekly run (Sunday) | Place this week's orders | Reads the run → places orders → marks placed | "Why this, and what got cut?" | Wanted vs allowed isn't visible | A run page with wanted against allowed, consensus and confidence |
| 5. Keeping plans current | Thesis and kill still right | A report lands → opens holding → edits kill | "Is my exit still the right one?" | 1,470-line account page | One holding page; one focused editor per plan section |
| 6. "Is it working?" (monthly) | Judge the AI fairly | Evidence → fund vs baseline vs index → pairs | "Is this signal or noise?" | CLI only; baseline hidden | Evidence area with thin evidence flagged |
| 7. Exploring (occasional) | Try a new allocation | Lab → generate → compare → promote real or paper | "Is this real money now?" | Class of a sleeve unclear | Promote asks "real or paper" and labels it for good |
| 8. Day 100 | Same glance, more history | Today; timelines grow | "Still fast?" | Pages grow forever | Timelines paginate; archive keeps old books out of the way |

## Information architecture

### Navigation model
- **Global:** five destinations, the same on every screen.
  - **Phone:** a bottom bar.
  - **Desktop:** a slim left rail with labels.

  | Tab | Holds | Serves job |
  |---|---|---|
  | **Today** | The "needs me" list, the health line, all clear | 1 |
  | **Portfolio** | The real total, books, holdings across books | 2, 3 |
  | **Evidence** | Fund vs baseline vs index, experiments, learnings | 5 |
  | **Lab** | The What-If Lab | 6 |
  | **More** | Trades, universe, prompt, archive, add account, settings | 7 |

- **Ask AI is everywhere, but not a tab.**
  - Every card, row and section has a small, quiet **Ask** target, and on desktop any selected text shows an Ask chip.
  - Both open the Ask sheet (a bottom sheet on the phone, a side panel on desktop) without leaving the page.
  - Past questions live under More → Ask history, which also has "Ask anything" for questions not tied to a screen.
- **Contextual:** inside a book page, sections are in-page tabs (Overview · Decisions or Suggestions · Trades · Mandate or Thesis & kills). A holding page and a run page are reached from items, lists and timelines; they are not in the navigation.
- **Depth:** at most three levels: Tab → list → detail (e.g. Portfolio → Holding → Plan editor).
- **Money class** shows as a label on every book, sleeve and holding row, and in the page header of every book, sleeve or holding page. The real fund gets a label too, not just the simulations.
- **The Today tab carries a count** of open items. Failures count.

### Screen hierarchy
```
Today
 ├─ Item detail (sheet): owed order · kill/target · broker row · failure · report · review ready
 └─ Re-auth sheet (any state-changing action after idle)
Portfolio
 ├─ Book page (fund · account · sleeve; also archived books)
 │   ├─ Overview · Decisions/Suggestions · Trades · Mandate / Thesis & kills
 │   ├─ Run page (one weekly run, or one account review)
 │   ├─ Record a fill
 │   └─ Run a review (accounts and sleeves) → job progress → result
 └─ Holding page
     └─ Plan editor (thesis & kill · add criterion & add plan · levels & horizon)
Evidence
 ├─ Experiment pair page
 ├─ Rules-only baseline page
 └─ Learnings
Lab
 ├─ New generation → job progress
 └─ Lab run page → Promote (real or paper)
More
 ├─ All trades · Universe · Prompt & guidance
 ├─ Archive (sims, paper portfolios, old sleeves → book pages, labelled archived)
 ├─ Ask history → Ask thread · "Ask anything"
 ├─ Add account (Montrose · screenshot · JSON)
 └─ Settings (session, about)
Login
Ask sheet (over any screen, from any Ask target or selected text)
```

### Decisions on the brief's open questions (approved)
1. **Home:** one home across everything: Today. (Brief Q1)
2. **Navigation:** a bottom bar on the phone and a left rail on desktop, with the same five items. Book sections become in-page tabs. (Q2)
3. **Experiments:** a top-level Evidence area, with Learnings inside it. Both answer "is it working?". (Q3)
4. **Baseline:** on the fund's NAV chart as an optional second line, off by default. It's always on in Evidence. (Q4)
5. **Re-ask period:** 30 minutes without a state-changing action. (Requirements open question 5)

## User flows

### Job 1 · Resolve what needs me
**1a. Owed order** (from a weekly run, a stop or a target review)
1. Today → item "Trim IVSO: sell 15 of 30" with its source and age.
2. Tap → the item sheet: instruction, why, what changed, consensus and confidence, and the Montrose ticket.
3. **Open Montrose ticket** → the order is placed in Montrose.
4. Back in the app the item now reads "waiting for the fill".
5. The sync finds the fill → a broker row appears → **Book** (see 1b) → the order item closes itself.

- **Alt: not doing it.** Tap "Not doing it" → optional one-line reason → closed. It shows under Earlier.
- **Alt: placed by hand.** "I placed this order" marks it placed. It stays as "waiting for the fill" until the fill is booked, so an unfilled limit order isn't forgotten.
- **Failure: ticket link fails.** Show the instruction text and amount to copy, and say the link failed.
- **Failure: stale item.** It was already closed in Telegram or another tab → the sheet says "Already closed in Telegram at 09:14" and gives no buttons.
- **Failure: idle session.** The re-auth sheet appears, then the action completes.

**1b. Broker row to book**
1. Today → "Montrose: SELL IVSO 15 @ 41.20, 30 Nov".
2. Tap → the sheet shows the matching open order(s) it will close.
3. **Book** → done; the sheet reports "booked, closed: trim review".

- **Alt:** **Skip** → never offered again.
- **Failure: already booked by hand** → "Already in the ledger, nothing booked twice". The item closes.
- **Failure: the row vanished at Montrose** (cancelled) → "No longer at Montrose" and the item closes.

**1c. Kill criterion triggered or target reached**
1. Today → "Kill triggered: NIBE, the order book fell two quarters". Tap → sheet with the criterion, the evidence and the verdict.
2. The verdict is an exit or a trim → same as 1a.
3. **Alt:** "Still holds" → opens the plan editor for that holding to update the kill criterion. The item closes once it's saved.

**1d. Failure** (sync failed, prices stale, run failed or skipped, pair failed or skipped, unclassified name, missing plan)
1. Today → failure item with what, since when, and why.
2. Tap → detail and what fixes it (e.g. "Montrose login expired: renew via /login in Telegram").
3. It **cannot be dismissed**. It clears itself when the condition clears. Missing plans are grouped into one item ("4 holdings have no kill criterion") that opens a filtered holdings list.

**1e. All clear.** No items → "All clear" with the health line: Montrose synced 07:02 · prices 15:20 · last run Sun 06:10. If any of these is failing, it's an item, so "All clear" never appears.

**1f. Upcoming report.** It appears 7 days ahead and links to the holding. "Seen" collapses it until the report date.

### Job 2 · See each book's state
1. Portfolio → real total (fund + accounts + real sleeves) and today's move.
2. Books strip: each book's value, return against its benchmark and cash, with its class label.
3. Holdings list below (job 3).
4. Tap a book → Overview: NAV against benchmark (1M / 3M / All), KPIs, positions with weight and P&L, cash. Foreign holdings show the local price beside SEK.

- **Alt:** a paper sleeve appears in the strip with its label and is **not** counted in the real total.
- **Failure:** stale prices → values marked "price from Fri 17:30" where they appear, and an item in Today.

### Job 3 · Keep holding plans current
1. Portfolio → Holdings (filter: needs action · missing plan · book · class) → tap a holding.
2. Holding page: price, position per book, the plan (thesis, kill, add criterion, target, horizon, floor, add plan), open items, timeline.
3. **Edit** on one plan section → a focused editor (one section per screen on the phone) → Save → re-auth if idle → back with "Saved".

- **Alt: same stock in two books.** The holding page lists both positions, each with its own plan, and the switch is visible at the top.
- **Failure: validation** (e.g. floor above target) → the error shows inline and the input is kept.
- **Failure: save fails** → the input is kept and it says so.

### Job 4 · Read a weekly run
1. Today → "Weekly run: 2 buys, 1 sell to place" → tap → **Run page**.
2. Market summary → each action: what the model wanted, against what the guardrails allowed (approved, shrunk or rejected, with the rule), consensus (unanimous 5/5, or majority 3/5), confidence, stop, thesis.
3. Each allowed order is also its own item in Today (1a).

- **Alt:** from the fund's Decisions tab → any past run.
- **Failure: run failed or skipped** → a Today item and a run page that says why.

### Job 5 · Judge whether the fund improves
1. Evidence → one chart: the fund, the rules-only baseline and the index since the baseline began. Below it, the baseline's holdings and next rebalance date.
2. Experiments: one row per pair showing:
   - the question in plain words
   - which direction counts as good
   - status
   - periods scored out of matured, with a "thin (under 8)" flag
   - mean, median and worst advantage in percentage points
   - wins against losses
3. Latest week health: each pair ran, was skipped or failed, with the reason.
4. Tap a pair → pair page with the full stats and history by period.
5. Learnings: outcomes scored, thesis held or merely paid, lessons in force.

- The label "Descriptive evidence only — no promotion" is shown on the area, and there is no promote button.
- **Empty:** a pair that is switched off or not yet created shows that, and why.

### Job 6 · What-If Lab
1. Lab → **New generation**: profile, model, runs, amount, regional mix, risk and quality mix, deployment. On the phone this is grouped into steps.
2. **Generate** → job progress (several minutes). You can leave the page, and when it finishes it appears in Today as "Lab run ready".
3. Lab run page → result against the target mix.
4. **Promote** → choose **real or paper** (required) → name → a new sleeve with its label.

- **Failure: generation failed** → the reason is shown and the configuration is kept so it can run again.

### Job 7 · Reference
- More → All trades (filter by book), Universe, Prompt & guidance, Archive.
- Archived books open as normal book pages with an "Archived" label.

### Job 8 · Understand and learn (Ask AI)
1. On any screen, tap the Ask target on a section (e.g. the `no_lessons` pair row), or select text on desktop.
2. The Ask sheet opens with a **context chip** showing what's attached, its book and class, and its values now (e.g. "Pair `no_lessons` · experiment · mean +0.42 pp · 5 of 7 periods").
3. Three suggested questions fit that kind of context, e.g. "What does a positive advantage mean here?" or "Is 5 periods enough to say anything?". He can also type his own.
4. The answer streams in plain text. It ends with a **"Based on"** line naming the data it used (e.g. "pair stats as of 14 Dec; brief's definition of advantage") and says where it went beyond that.
5. Follow-up questions continue the same thread. Close → back exactly where he was.
6. The thread is saved to Ask history with its context snapshot and a link back to the screen or holding.

- **Alt: why a decision was made.** Asking from a run action attaches the run: wanted vs allowed, the guardrail, consensus, and the lessons in force that week.
- **Alt: a general question.** More → Ask history → "Ask anything", with no context chip.
- **Alt: revisit.** Ask history → a thread → shows the values *as they were then*, beside a link to the screen now.
- **Failure: model down or slow.** It says so; the question is kept with a Retry. The rest of the app is unaffected.
- **Failure: daily cap reached.** It says so and when it resets; the question is kept.
- **Guard:** an answer never contains buttons that act, and never tells him to buy or sell. If he asks "should I sell?", it explains what the plan and kill criterion say, and leaves the decision to him.
- **Guard:** asking isn't a change, so it never triggers the password re-ask.

## Screen inventory (journey order)

Key = a core job happens or a big decision is made.

| # | Screen | Purpose · job | Primary action | Secondary | Content, in priority order | States | Must be obvious at a glance | Type |
|---|---|---|---|---|---|---|---|---|
| 1 | **Today** | Does anything need me? · 1 | Open the top item | Earlier (closed items) | Health line → items by urgency: failures that block trust · owed orders · kill/target · broker rows · review/lab ready · upcoming reports → Earlier | All clear (with health line) · items · loading · offline | All clear or not, and whether that can be trusted; how many items; real vs paper on each | **Key · hero** |
| 2 | Item sheet | Act on one item · 1 | Depends on the item: Open Montrose ticket / Book / Update plan | Not doing it · I placed it · Skip · Seen | Instruction with numbers → book and class → why and what changed → consensus and confidence → age | Open · waiting for the fill · closed elsewhere · error | What to do, exactly how much, in which book | **Key** |
| 3 | Re-auth sheet | Protect changes · constraint | Confirm with password | Cancel | The action being confirmed, then the password field | Wrong password · locked | Which action you're confirming | Supporting |
| 4 | **Portfolio** | State of everything · 2, 3 | Open a holding | Open a book; filters | Real total and today's move → books strip → holdings list (needs action first) | Loading · stale prices · no holdings | Total of **real** money only; which books are paper | **Key** |
| 5 | **Holding page** | Why held and what ends it · 3 | Edit plan | Open ticket for an open item; record a fill | Header (price in SEK and local, class, book) → open items → plan → positions per book → timeline | Missing plan · several books · stale price | Thesis and kill in plain words; whether anything is owed | **Key** |
| 6 | Plan editor | Change one plan section · 3 | Save | Cancel | One section's fields with current values | Validation error · saved · save failed | What changes, against what was there | **Key** |
| 7 | **Book page** | One book in depth · 2, 4 | Depends on the book: fund → open latest run; account → run a review | Record a fill; period tabs; baseline line (fund) | Class and name → NAV against benchmark → KPIs → positions → tabs (Decisions/Suggestions · Trades · Mandate/Thesis & kills) | No history · archived · paper | Real or paper or archived; return against benchmark | **Key** |
| 8 | **Run page** | One weekly run or review · 4 | Open the first order to place | Previous/next run | Summary → actions as "wanted against allowed" → consensus and confidence → theses → notes | Failed · skipped · nothing to do | What got cut by the guardrails and why | **Key** |
| 9 | Record a fill | Book a fill by hand · 2 | Save fill | Cancel | Ticker, side, shares, price, fee, date | Duplicate warning · error | Which book it lands in | Supporting |
| 10 | Run a review | Ask for a review of an account · 2 | Start review | Limits, mix, brief | Model, consensus runs, limits, mix, brief, "ideas only" amount | Running (→ job progress) · failed | That it suggests and never trades | Supporting |
| 11 | Job progress | Long-running job · 6, 2 | Leave (it continues) | Cancel | What's running, started when, the step | Running · done (→ result) · failed | It keeps going if you leave | Supporting |
| 12 | **Evidence** | Is the fund improving? · 5 | Open a pair | Period tabs; learnings | "Descriptive only" label → fund vs baseline vs index → pairs list → latest week health → learnings summary | Thin evidence · pair off or not created · no data | Which way is good for each pair; thin vs enough | **Key** |
| 13 | Pair page | One experiment in depth · 5 | — (read only) | Back | Question → direction → stats → by period → health history | Thin · off · failed | Whether there's enough data to say anything | Supporting |
| 14 | Baseline page | The yardstick book · 5 | — (read only) | Open a holding | Rule in plain words → holdings → next rebalance → performance | Before first rebalance | It's a formula, paper money | Supporting |
| 15 | Learnings | The learning loop · 5 | — (read only) | Filter by category | Health (matured outcomes, independent weeks, thesis coverage) → held vs paid → lessons in force | Too early | Lessons in force vs retired | Supporting |
| 16 | **Lab** | Explore allocations · 6 | New generation | Open a past run | Running job if any → past runs | Empty · running | Which runs were promoted, real or paper | **Key** |
| 17 | New generation | Configure a run · 6 | Generate | Reset | Profile, amount → model and runs → mixes with tolerances → deployment | Validation · started | Amount and profile | **Key** |
| 18 | Lab run page | Judge and promote a result · 6 | Promote | Re-run with the same settings | Result against the target mix → holdings → rationale | Failed · already promoted | Fit against the target mix | **Key** |
| 19 | Promote sheet | Make it a sleeve · 6 | Promote | Cancel | **Real or paper** (required) → name | Error | That real means real money | **Key** |
| 20 | More | Reference and admin · 7 | — | All links | Trades · Universe · Prompt · Archive · Ask history · Add account · Settings | — | — | Supporting |
| 21 | All trades | Ledger · 7 | — | Filter by book or class | Fills by date | Empty | Book and class per fill | Supporting |
| 22 | Universe | Buyable list · 7 | — | Search | Tickers with classification | Unclassified flagged | Unclassified names | Supporting |
| 23 | Prompt & guidance | Mandate, kill criteria, guidance · 7 | — | — | Mandate → kill criteria → optimised guidance (with status) | Guidance off | Which guidance is live | Supporting |
| 24 | Archive | Old books · 7 | Open a book | — | Sims, paper portfolios, old sleeves, each labelled | Empty | Archived and not real | Supporting |
| 25 | Add account | New Montrose mirror · 2 | Add | Screenshot · JSON | Source choice → name → benchmark | Error | Real money | Supporting |
| 27 | **Ask sheet** | Understand what I'm looking at · 8 | Ask (send) | Suggested questions; follow-up; open in history | Context chip (what, book, class, values) → suggested questions → thread → "Based on" line → input | Empty (suggestions only) · streaming · answered · model unavailable · cap reached | What's attached as context; that it explains, not advises | **Key** |
| 28 | Ask history | Come back and learn · 8 | Open a thread | Ask anything; search | Threads, newest first: question, context, date | Empty ("Tap Ask on any section…") | What each question was about | Supporting |
| 29 | Ask thread | Reread a past answer · 8 | Ask a follow-up | Open the screen it was about | Context snapshot (values then) → thread → link to now | Context changed since · item no longer exists | Values shown are from then, not now | Supporting |
| 26 | Login | Access · constraint | Log in | — | Password | Wrong password | — | Supporting |

**Not designed (room left):** a comparison across funds and models. Evidence and the Archive are where it would live.

**Traceability check:**
- Every must-have is served: needs me (1, 2), book state and total (4, 7), plans (5, 6), wanted vs allowed (8), learning loop (15), the Lab (16–19), reference (20–24), archive (24), Experiments requirement 10 (12–14), money classes (all), re-ask (3), failures (1).
- **Ask AI** (added by the owner on 2026-12-14) is served by screens 27–29 and the Ask targets on every screen.
- **Two additions** of mine, approved 2026-12-14:
  - **"Lab run ready" and "Review ready" items in Today.** They serve "nothing missed" for long-running jobs.
  - **The "waiting for the fill" state** on an order you marked placed. It serves "nothing missed" for unfilled limit orders.

## Hero screen
**Today (1) together with its item sheet (2).** It carries job 1, which wins every conflict, and it's the screen opened most (daily). It also sets the design language the rest inherits: how money classes look, how urgency is ranked, how freshness and failure are shown, and how "all clear" is earned.

The Ask target and the Ask sheet (27) are designed together with the hero, since they appear on every screen.

## UX principles
_Six principles: Ask AI added a fifth on 2026-12-14._
1. **All clear must be earned.** It only appears with fresh sync, prices and run, and it shows their times. A failure is an item, never just a footnote.
2. **Real money is loud, paper is quiet, experiments are labelled.** The class is shown wherever a number could be mistaken, and totals count real money only.
3. **One screen to understand, one tap to close.** Every item carries its instruction with numbers, the reason, and the buttons to finish it.
4. **Show the gaps.** Stale prices, missing plans, unclassified names and thin evidence are shown where they occur, with why.
5. **Explain, never act.** Ask AI makes any number or decision understandable where it stands, with what it was based on, and never moves money or edits a plan.
6. **Phone-complete; desktop is wider, not different.** Same five destinations, same actions; desktop shows more at once.

**Voice and tone:**
- Plain and first-person on buttons ("I placed this order", "Not doing it").
- Imperative with exact numbers in instructions ("Sell 15 of 30 IVSO").
- Say what the app doesn't know ("price from Fri 17:30"). No hype, no celebration, no exclamation marks.
- Model-written text is quoted as the model's ("The model wrote: …"), in plain text.
