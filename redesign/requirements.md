# AI Fund Manager redesign — Requirements
_Track: redesign of an existing product · Inputs: [idea-brief.md](idea-brief.md), [product-context.md](product-context.md) · 2026-12-13 · second user added 2026-12-14 · AI-written plans and manual imports 2026-12-17_

## Summary
AI Fund Manager is the owner's private web app for an AI-managed real-money Nordic fund, mirrors of his Montrose broker accounts, and a What-If Lab. The redesign turns it from a desktop sidebar of separate books into one phone-complete app with two aims. First, it never forgets what real money is waiting on. Second, it shows honestly whether the AI fund is getting better, measured against the rules-only baseline, the index and the shadow experiments. The whole app is in scope in one version, built in the existing server-rendered stack. _Since 2026-12-14:_ the owner can invite family members, who each get their own private setup and a short onboarding.

## Problem framing
### Problem statement
The owner needs one place that never forgets what his real money is waiting on, and that shows honestly whether the AI fund is earning its keep. An alert sends him straight to Montrose, not into the app. So today the loop closes through Telegram buttons that can be swiped away, and the evidence of improvement exists only in command-line reports.

### Primary user snapshot
- **Who:** a private investor and engineer. He runs a real-money AI fund (about 50k SEK) and medium-sized Montrose accounts, with the fund plus 3–4 accounts and 25–60 holdings in total.
- **Context:** a daily glance on the phone, a weekly run, and occasional deeper checks. He reaches the app over a public URL with a password.
- **Jobs:** act on owed trades, keep his theses current, and judge the AI against a fair yardstick.
- **Worries:** a missed exit or kill; a stale book; mixing up real and paper money; reading too much into thin evidence.

### Key scenarios
1. **Breakfast glance.** He opens the app on his phone. It answers "does anything need me?": either all clear, or a short list. Done in about 30 seconds.
2. **Stop alert.** Telegram says to trim a holding. He taps the Montrose ticket and sells. The Montrose sync offers the fill, and he books it, which closes the action. If he swiped the bot button away, the app still lists the pending row and the open action.
3. **Something broke.** The overnight Montrose sync failed, prices are stale, or a shadow pair didn't run. It appears in "needs me" with the reason, so "all clear" is never wrong.
4. **Weekly run.** On his phone, he reads each decision as what the model wanted against what the guardrails allowed, with consensus and confidence. Then he places the orders.
5. **"Is it working?"** He compares the fund with the rules-only book and the index, then checks the experiments. Pairs with too few periods are flagged as thin.
6. **A family member tries it** _(added 2026-12-14)_. The owner sends an invite link. The family member registers, adds his holdings (from Montrose, a file, a screenshot or by hand), the AI writes a plan for each holding, and from then on he uses Today like the owner does, seeing only his own money.

### How might we
- make "all clear" something he can trust at a glance?
- close the loop from a Montrose order to the book without relying on his memory?
- make real, paper and experiment impossible to confuse?
- show thin evidence honestly, without it reading as a verdict?
- fit every job, plan editing and What-If included, on a phone without losing depth on desktop?
- get a new person from invite to a useful Today without a manual?

## Problem
All four problems in the brief were confirmed as real. If they conflict, they rank as follows:
1. **Missed or late actions** (wins every conflict). Owed trims and exits, kill triggers and pending broker rows are spread across Telegram buttons, the fund home and per-account pages.
2. **Phone friction.** The account page is about 1,470 lines of template with inline forms. On a phone the sidebar sits behind a hamburger menu, and tables just drop columns.
3. **Can't see improvement.** Shadow experiments are CLI-only, and the rules-only baseline is hidden among archived paper books.
4. **Clutter.** The navigation grew by accretion. Sub-page names repeat for every book, colour means both "which book" and "gain or loss", and there's no total across books.

**Insight from the interview:** a Telegram alert sends the owner straight to the Montrose ticket, not into the app. The app is reached by habit (a daily glance), not by deep link. Its job is therefore to be the complete, trustworthy list and record, not the first place he acts.

**Why now:** real money is live, the broker sync is in place (Montrose phase 2), and the experiments are producing results nobody sees.

## Goals and success metrics
- **Nothing missed** (primary): every action is resolved, booked or dismissed within a day of appearing. Measured by the age of open items in "needs me". A target of zero items older than 24 h is **assumed**.
- **Phone is enough:** every job in the core-jobs list can be completed on a phone. Measured by walking each job on a phone during phase 4.
- **"All clear" is trustworthy:** it is never shown while a sync, price feed or run has failed.
- **A new member gets going alone** _(assumed)_: from invite to holdings added and plans written without the owner's help.
- No business model; personal tool.

## Users
### Primary user
The owner (see snapshot).

### Secondary users
_Added 2026-12-14._ **Invited members** — family members the owner invites to try the app. Each has his own separate setup: his own accounts, holdings, plans, Ask history and (later) AI fund. Members and the owner never see each other's money or plans.

### Roles and permissions
- **Owner:** everything below, plus inviting and revoking members (More → People). Inviting asks for his password.
- **Member:** the same app on his own data. No access to the owner's data or to People.
- **Login:** email and password, one account per person. Registration only through an owner's invite link; a link works once and expires after 7 days _(assumed)_. No open registration.
- **Session rule:** a login lasts weeks on the phone. The app never places orders; orders are always confirmed in Montrose (or the member's own broker).
  - **Asks for the password again** (at most every 30 minutes): changes to what the model is allowed to do or that are hard to undo — editing a holding plan by hand, the fund mandate or prompt and guidance, promoting a Lab run, adding an account, inviting a member.
  - **No password, with Undo instead:** everyday bookkeeping — booking or skipping a broker row, recording a fill, "I placed this order", "Not doing it", resolving items, starting a review. Reading and asking never ask either. Plans the AI writes need no password.

_Re-ask narrowed in phase 3 (2026-12-14): the first version asked for the password on every state change, which made bookkeeping look like order confirmation._

### Context of use
- **Phone:** a daily glance, at least once a day, alerts or not. Also used after acting in Montrose, and for the weekly run. Often outdoors or on the move.
- **Desktop:** deeper analysis (experiments, What-If, decision history). It gets more on screen at once, not different abilities.
- **Telegram:** stays the owner's alert channel and keeps its own buttons. Alerts open Montrose tickets, not app pages. Members have no Telegram alerts in this version.

## Core jobs (ranked)
1. **Resolve what needs me:** owed trims and exits, triggered kills, reached targets, upcoming reports, pending Montrose rows to book or skip, and failures (sync, stale prices, failed or skipped runs and pairs).
2. **See each book's state:** NAV, return against benchmark, cash, and positions with weight and P&L. Includes a total across the fund and all accounts.
3. **Keep holding plans current:** for each holding, the thesis, kill criterion, add criterion, target, horizon, floor and add plan. **The AI writes the plan by default** for every holding that has none _(confirmed by the owner 2026-12-17)_; the user can edit it or write his own by hand, which then takes over. Every plan shows who wrote it (the AI, with its time, or the user) and the model's text is labelled as the model's. All of this works on the phone.
4. **Read decisions:** what the model wanted against what the guardrails allowed, with consensus strength (unanimous or majority), confidence and stop.
5. **Judge whether the fund improves:** experiments per pair, the fund against the rules-only baseline and the index, and the learning loop (outcomes scored, thesis held or merely paid, lessons in force).
6. **What-If Lab:** configure, generate (a long-running job), compare with the target mix, and promote as a real or paper sleeve.
7. **Reference:** trades, universe, prompt (mandate, kill criteria, guidance), and archived books.
8. **Understand and learn (Ask AI):** point at any section or select text and ask what it means or why it is so. Covers four things:
   - terms and numbers on screen
   - why a decision was made (from the run's data)
   - a holding or company
   - general investing questions

   _Added 2026-12-14. It ranks last so it never competes with job 1 for attention, but it is a must-have._

## Scope
### Must have
- One "needs me" list across the fund and all accounts. It covers all the item types in job 1 and resolves in one or two taps: placed, not doing it, open the Montrose ticket, book or skip a broker row.
- Every page of the app redesigned: the fund, accounts and sleeves, the What-If Lab, learnings, decisions, trades, universe, prompt and archived books.
- Phone-complete: every core job works on a phone, including editing plans and the What-If Lab.
- **Holdings from any source** _(2026-12-17)_: an account can come from a Montrose sync (read-only, updates every morning) or be **manual**: imported from a file (CSV or JSON from any broker or bank), read from a screenshot (the AI reads it; the user checks every line before saving), or added by hand. Manual accounts don't sync: prices still update daily, and trades are recorded by hand or by importing again. An import shows a check step with unmatched lines flagged before anything is saved.
- **AI-written plans** _(2026-12-17)_: when holdings arrive without a plan, the AI writes one per holding as a background job; Today shows the progress and each new plan, quietly, without blocking. If it can't write one, that holding shows as a failing item with the reason.
- An Experiments view meeting requirement 10 of the brief:
  - each pair's question in plain words, and which direction counts as good
  - status, and matured non-overlapping periods scored out of matured (8 is the minimum)
  - mean, median and worst advantage in percentage points, plus wins against losses
  - health of the latest week: whether each pair ran, was skipped or failed, and why
  - a "descriptive evidence only" label, thin evidence flagged, and no promote button
  - the fund against the rules-only baseline and the index on one chart, with the baseline's holdings and next rebalance date
- Three money classes, labelled everywhere they appear:
  - **Real:** the fund, the accounts (synced or manual), real sleeves
  - **Paper:** paper sleeves, the sims, the rules-only baseline
  - **Experiment:** shadow pairs
- **Ask AI, on every screen.** Each card, row and section can be tapped to ask about it, and any text can be selected on desktop. Answers use the app's own data for that context. Follow-up questions are allowed. Every question and answer is kept and can be browsed later.
- **Invited members** _(added 2026-12-14)_:
  - invite-only registration (owner creates, copies and revokes links in More → People), login with email and password, an expired or used invite explained
  - each member's data fully separate from the owner's and other members'
  - **onboarding** for a new member: add holdings (any source above), then the AI writes his plans, with "write my own" always available; both steps stay in Today until done
  - a member's AI fund starts on **paper**; he can move it to real money later (that switch asks for his password)
- Theme follows the system (dark and light).
- WCAG AA contrast; body text at least 14 px on the phone.

### Should have
- A total value across the fund and all accounts.
- Upcoming reports for held names shown ahead of time.
- Room in the structure for a comparison across funds and models (not designed now).

### Won't have (this version)
- Placing orders from the app.
- Changes to the decision pipeline, guardrails, experiments or Telegram bot. The app may call existing functions such as the importer's book and skip decisions.
- A promotion gate or button for experiment results.
- A comparison view across funds and models while the sims are paused.
- Open registration, shared views between users, or the owner seeing a member's data.
- Telegram alerts for members.
- Automatic sync with brokers other than Montrose.
- Login hardening beyond the re-ask rule (see Open questions).

## Content and data
- **Sources:**
  - the fund's ledger and runs (SQLite)
  - Montrose holdings and transactions, synced read-only: each new row becomes a book-or-skip proposal, and booking it closes the matching open reviews (`broker/importer.py`)
  - manual accounts: CSV/JSON files, screenshots read by the model, and holdings typed by hand
  - Yahoo prices
  - shadow-pair results (`fund evaluate-guidance`)
  - the What-If runs
- **Created and edited by each user:** holding plans (by hand, over the AI's), fills, review resolutions, account setup, imports, What-If configurations. Every record belongs to one user.
- **Written by the model:** holding plans by default, theses, rationales, market summaries, lessons. Always rendered as plain text, never as HTML, and labelled as the model's.
- **Sensitive:** real positions, account values and broker activity, now for more than one person. The data stays on the Pi, but the app is reachable over a public URL. Imported files and screenshots are sensitive too.
- **A sleeve can be real or paper.** The app must say which on every sleeve, and its owner sets it when promoting.
- **Ask AI context:** what was tapped or selected, the screen it was on, its values at that moment, and the related records (the run, the holding's plan, the pair's stats). Questions and answers are stored on the Pi with that context snapshot, per user. The answer is model-written text, so it is plain text.
- **Amounts** are in SEK, with a foreign holding's own-currency price beside it.

## Platform and integrations
- Responsive web app, phone-first for acting and monitoring, desktop for depth. Every job is available on both.
- Reached over a public URL with email and password.
- **Integrations:**
  - Montrose (read-only sync per user, and trade-ticket links that open in the Montrose app)
  - file import (CSV, JSON) and screenshot reading for any other broker
  - Telegram (unchanged, owner only)
  - Yahoo prices
- No offline mode. On slow connections, core actions work as plain forms and charts load afterwards.

## Constraints
- **Stack:** FastAPI + Jinja server-rendered templates, Tailwind, Plotly, light JavaScript. No rewrite to a single-page app.
- **Hosting:** runs on a Raspberry Pi 5, so pages must stay light. Each member adds sync, price and model work (plan writing included) on the same Pi.
- **No existing design system.** The current look (dark slate, Inter and Manrope, Material Symbols) is a starting point, not a constraint.
- **Legal:** the owner's own data, and now a family member's; nothing is shared between them.

## Brand and tone
- **Personality:** calm, sober, honest, precise, quiet until it matters.
- **Must never feel:** like a trading game. No flashing red and green, no celebration, and nothing hidden to look tidy.
- **References (liked / disliked):** not given; DeepSwing's tabbed comparison is a known internal reference (ROADMAP).
- **Competitors:** none; a personal tool. Montrose is the neighbouring app.

## Lifecycle
- **Owner:** no onboarding. Adding an account (Montrose sync, file, screenshot or by hand) stays.
- **Members** _(added 2026-12-14)_: invite → register → first Today with two set-up items (add holdings; plans, written by the AI) → normal Today. Unfinished setup stays in Today until done.
- **Notifications:** Telegram only, for the owner. The app is the record that outlives a swiped notification.
- **Removing:** removing an account or sleeve archives it; actual deletion stays on the command line. Revoking an invite stops the link; removing a member's account stays on the command line _(assumed)_.
- **Archived books** stay reachable without cluttering the navigation.
- **Forgotten password:** no email reset in this version; the owner sends a new invite _(assumed)_.
- **Session:** see Roles and permissions.

## Edge cases and states
- **Failures are action items:** a failed or skipped Montrose sync, stale prices, a failed or skipped weekly run, a failed or skipped shadow pair, or a plan the AI couldn't write each appear in "needs me" with the reason. "All clear" requires none of them.
- **Honest gaps:**
  - unclassified names, missing plans and thin evidence are shown, never hidden
  - a pair with fewer than 8 matured periods is flagged
  - the guidance pair is shown as switched off, and `rules_shortlist` as not yet created, each with the reason
  - manual accounts say "manual · no sync" wherever their totals appear
- **Imports:** unmatched or ambiguous lines are flagged in the check step; nothing is saved until the user saves; importing again into the same account shows what changed.
- **Double booking:** a fill booked by hand while the same broker row is pending must not count twice. The importer already prevents this; the UI must show the outcome clearly.
- **Stale buttons:** if an item was already resolved elsewhere (in Telegram or another tab), resolving it again explains that rather than failing silently.
- **Undo:** bookkeeping actions without a password can be undone from a short confirmation and from the item in Earlier.
- **Invites:** an expired, used or revoked link says so and what to do; nothing is created from it.
- **Long-running jobs** (What-If generation, account review, writing plans) show progress and survive leaving the page.
- **Empty states:** no positions, no history, no experiments yet, no accounts yet (a new member). Each one says what will fill it.
- **Slow connections:** forms work without JavaScript; charts load last.
- **Ask AI:**
  - **It explains and never acts.** An answer has no buttons that trade, resolve or edit, and it never tells him to buy or sell. (Writing plans is a separate job of the model, not Ask.)
  - **It is honest about its sources.** It says which data it used, and when it's going beyond the app's data or its own knowledge may be dated.
  - **Failures are handled.** If the model is unavailable or slow, it says so and keeps the question to retry.
  - **The money class carries through.** Asking about a paper or experiment item keeps that label in the answer's context.
- **Format:** English UI; numbers as today (1,234.5 SEK; signed percentages).

## Assumptions (signed off)
| # | Assumption | Status |
|---|---|---|
| 1 | Core jobs ranked as above | Accepted |
| 2 | Three money classes (real, paper, experiment) labelled everywhere | Accepted |
| 3 | Must never feel like a trading game | Accepted |
| 4 | Removing an account or sleeve archives it; deletion stays on the command line | Accepted |
| 5 | Core actions work as plain forms; charts load after | Accepted |
| 6 | English UI, today's number format | Accepted |
| 7 | Comparison across funds and models: room left in the structure, not designed | Accepted |
| 9 | Ask AI ranks as job 8 (last) | Assumed |
| 8 | "Nothing missed" target: zero open items older than 24 h | Assumed, from "within a day" |
| 10 | Invite links work once and expire after 7 days; forgotten password = new invite; member removal on the command line | Assumed (2026-12-14) |
| 11 | AI-written plans are active at once, labelled as the AI's, with no review step required | Assumed from "we use the AI to write the plan unless we do it manually" (2026-12-17) |

## Riskiest assumptions (from the idea brief)
- **"Phone, usually arriving from a Telegram alert."** _Corrected in the interview_: alerts send the owner to Montrose, not to the app. Phone visits are daily glances.
- **The app should make the experiments visible.** The value of the Experiments view depends on enough matured periods existing to be worth reading. Check this against a real `fund evaluate-guidance` report before phase 3.
- **The home page mixes "what needs me today" with reference material.** Confirmed as part of the clutter problem.
- **The account page is too long for a phone.** Confirmed (phone friction).
- **A family member can set up alone** _(added 2026-12-14)_: adding holdings without help. Test in phase 4.
- **Screenshots and files import cleanly** _(added 2026-12-17)_: test with real exports from other brokers in phase 4.

## Open questions
_Added 2026-12-14 with Ask AI:_
- A. Which model answers Ask AI, and is there a daily cost cap? **Decided 2026-12-14:** the same provider the fund uses, with a modest daily cap shown in Settings.
- B. May Ask AI look things up on the web for company questions, or only use the app's data and the model's own knowledge? **Decided 2026-12-14:** no web lookup in this version, and answers say how old the model's knowledge is.

_Added 2026-12-14 with members:_
- C. Model cost for members: does each member get his own Ask AI cap, and who pays for his runs and plan writing?
- D. Montrose for members: how does each member's read-only sync connect, and can the Pi carry several syncs and runs?
- E. The paper → real switch for a member's AI fund: where it lives and what it checks first.

_Added 2026-12-17:_
- F. Which CSV/JSON layouts to support first (which brokers' exports), and how re-imports into a manual account are matched.

These are carried to phase 2 unless marked otherwise.
1. ~~Home~~ → decided in phase 2: one home, Today.
2. ~~Navigation~~ → decided in phase 2: a bottom bar on the phone and a left rail on desktop, five items.
3. ~~Experiments~~ → decided in phase 2: a top-level Evidence area, with Learnings inside.
4. ~~Baseline~~ → decided in phase 2: an optional line on the fund chart, always shown in Evidence.
5. ~~Re-ask period~~ → decided in phase 2: 30 minutes. Scope narrowed in phase 3 (see Roles and permissions).
6. **Security (outside this redesign):** the app is on a public URL behind passwords, and will be able to book broker rows. With a second person's real data this matters more. Consider a VPN, passkeys or a second factor. To be decided by the owner separately.
7. Real `fund evaluate-guidance` output and screenshots with real data, needed before phase 3.

## Decision log
| Decision | Options considered | Chosen | Why |
|---|---|---|---|
| Track | Redesign / feature / new product | Redesign | Navigation and look are open, but the current app is the starting point |
| Top pain when trade-offs arise | Missed actions / phone / improvement / clutter | Missed actions | Real money; matches the success signal |
| Success signals | Nothing missed, quick weekly review, fund vs baseline, phone is enough | Nothing missed + phone is enough | Owner's choice |
| Scope | Shell + key screens / whole app / phone only | Whole app | Owner's choice |
| Phone role | Phone complete / act + monitor / act + edit | Phone complete | "Phone is enough" without making desktop worse |
| Broker rows in app | In app / Telegram only / show without button | In app, bookable | A swiped Telegram button must not lose an item |
| Failures | In "needs me" / banner / on numbers | In "needs me" | "All clear" can never be wrong |
| Sims comparison view | Later / never / now | Leave room, don't design | No data while the sims are paused |
| Tone | Calm / terminal / consumer / today's | Calm and sober | Real money, honest about uncertainty |
| Theme | Follow system / dark only / toggle | Follow system | Phone use in daylight |
| Session | Weeks + re-ask / weeks / each visit | Weeks + re-ask for edits | Daily glance without a login screen; protect writes |
| Re-ask scope (2026-12-14, phase 3) | Every state change / plan, mandate, promote and account changes only / none | Plan, mandate/prompt, promote and account changes only; bookkeeping gets Undo | Orders are confirmed in Montrose; a password on booking looked like an order confirmation and slowed the most frequent action |
| Readability | AA + 14 px / dense / AA only | AA + 14 px on phone | Reading numbers outdoors |
| Ask AI (2026-12-14) | Must / should / later | Must-have, all four scopes | Owner wants to learn from the app |
| Ask AI pointing | Tap a section or select text / select only / page button | Tap a section or select text | Reliable on a phone; select text on desktop |
| Ask AI history | Keep / visit only / keep + notes | Keep, browsable | Learning needs coming back |
| Sleeve money class | Real / paper / either | Either, labelled | Owner's answer |
| Second user (2026-12-14, phase 3) | Own separate setup / demo with sample data / read-only view of the owner's | Own separate setup | A family member wants to try it on his own money |
| Sign-up (2026-12-14) | Invite link / open registration | Invite link from the owner | Public URL; keep strangers out |
| Member onboarding (2026-12-14) | Connect Montrose / start a paper fund / plans / Telegram | Add holdings + plans | Owner's choice (holdings widened to any source on 2026-12-17) |
| Member AI fund money (2026-12-14) | Paper first, real later / real from the start / paper only | Paper first, real later | Owner's choice |
| Who writes plans (2026-12-17) | The user / the AI by default, user can override | The AI by default; manual overrides | Owner: "we use the AI to write the plan for us unless we do it manually" |
| Holding sources (2026-12-17) | Montrose only / Montrose + manual imports | Montrose sync + manual (file, screenshot, by hand) | Owner: "we should be able to do manual imports and not just Montrose" |
