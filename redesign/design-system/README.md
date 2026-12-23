# AI Fund Manager design system

Live version: https://claude.ai/artifact/BLwZsKiZ6JTBh33TUFYu9F (version 2.1, 21 December 2026). This file is the decided design as approved on that date; the live version can change after it.

Track: redesign of an existing product. All values below are designed and approved in phase 3, not observed from the old app. The old app's look (dark slate, Inter and Manrope, colour per book) is replaced.

AI Fund Manager is the interface of a private app in which an AI model manages a small real-money Nordic fund, beside the owner's own broker accounts, a rules-only baseline and a What-If Lab. A second, invited member can have a separate setup whose AI fund starts on paper. The app never places orders: it shows what real money is waiting on, why, and keeps the books after the owner acts in Montrose.

Version 2 (21 Dec 2026) replaces the aurora look of version 1. The structure comes from a modern broker app (a coloured band with the account switcher and two tiles, a sheet that rises over it, bordered cards, a floating nav, a ticket bar). The colours are "Ice and cobalt": a cool ice-blue band and one cobalt accent in light; navy-black and periwinkle in dark. Both themes are first-class.

## Principles

1. **Everything waiting on you is one tap away.** Today opens on two tiles: "Waiting on you" (orders and SEK at stake, oldest age) and "Not working" (failed syncs, skipped experiments). The list under them is oldest first.
2. **All clear must be earned.** "Nothing" and "Synced" show only when sync, prices and the last run are fresh, and they say when.
3. **Real, paper and experiment are always labelled**, in words and by shape: a filled tag for real, an outlined tag for paper, a dashed tag for experiments. Totals count real money only.
4. **The app never trades.** The ticket bar opens a pre-filled ticket in Montrose; the user confirms there and then taps "I placed it".
5. **Explain, never act.** Ask and the AI insight card explain; they never hold action buttons or change a plan.
6. **The AI writes the plans; the user can edit any of them by hand.** A plan edit by hand, the AI's mandate, promoting paper to real, and account or invite changes ask for the password. Bookkeeping never does, and gets Undo.

## Voice

- Instructions are imperative with exact numbers: "Sell 15 of 30", "Book the fill of 12", "Sell 20 of 60".
- Buttons in first person where they record what the user did: "I placed it", "Not doing it".
- Failures say what broke, then what to do: "Sync failed 06:00 · showing Sunday · book the Saab B fill".
- Say what you don't know: "Too early to call it skill", "2 of 8 periods · too little to judge".
- Sentence case everywhere, no exclamation marks, no celebration.
- Numbers: thousands with commas (373,744 SEK; 412.40), percentages with a space and an arrow for direction (↑ 1.1 %, ↓ 0.4 %). In a row of account chips the unit goes once above the row ("Change in 1 month, %") and the chips read "ISK ↑ 2.0". Never colour a gain or a loss.

## Colour

- **Band** (`band`) at the top of every main page; the **sheet** (`sheet`) rises over it with `radius-sheet` top corners. Cards sit on the sheet as `card` with a 1px `line` border.
- **Tiles** (`tile`) are the strongest thing on the band: near-black on ice in light, a lifted navy with a 1px white 10 % hairline in dark. They hold the two tiles on Today and the square icon buttons. Their small top line is `tile-label`.
- **One accent per screen:** `accent` fills the ticket bar (light: cobalt with white `on-accent`; dark: periwinkle with dark `on-accent`). Links use `link`. The focus ring is a 2px `accent` outline, offset 2px.
- **Small solid buttons** inside cards (Book, Ticket, Ask about it) use `control` / `on-control`, which invert between themes.
- `warn` / `warn-soft` mean failing or stale, nothing else. A failing account shows a warning box at the top of its card.
- **No red or green anywhere for money.** Direction is an arrow and a sign in `ink`.
- Monograms use `monogram-1` … `monogram-4` with white letters; pick by ticker and keep it stable. Never a company logo.

## Charts

- One line per chart where possible, in `chart-1`, with an area fill of the same colour fading to nothing. Today's chart is the total real money; the account changes are chips above it, not lines.
- **Plan lines** on price charts are `chart-baseline` dashed (4 4) with their label at the left end ("target 410 · reached", "floor 330"); in the plan editor the line being moved is solid `accent` with a round handle, and the old value stays as a dotted line labelled "was 330".
- **Comparison charts** (Book, Evidence): the fund in `chart-1`, the rules-only baseline solid `chart-baseline`, OMXS30 dashed `chart-baseline`, each named at its right end ("Fund +6.1", "Rules +5.9", "OMXS30 +3.4").
- `chart-2` and `chart-3` only where series must be told apart by colour; the three are validated together in both themes.
- Gridlines `chart-grid`; axis labels `chart-label` in `ink-faint`. One y-axis, always.

## Type

- One family: **Plus Jakarta Sans** (Google Fonts, 400/500/600). Load `family=Plus+Jakarta+Sans:wght@400;500;600`.
- Figures and titles at 600: `title` 28px, `figure-xl` 30px, `figure` 24px, `bar` 17px, `heading` 16px. Text: `row-title` 14/600, `body` 14/400, `button` 14/600, `sub` 12/400, `chip` 12/600. `chart-label` 10px is for charts only.
- Tabular numbers everywhere (`font-variant-numeric: tabular-nums`). Nothing below 12px outside charts.

## Layout

- Phone first at 390px. Band buttons and sheet content inset `space-4`; titles on the band inset `space-5`.
- Radii: `radius-tag` tags and small buttons, `radius-control` buttons and fields and square icon buttons, `radius-card` cards and tiles, `radius-nav` the nav and the ticket bar, `radius-sheet` the sheet, `radius-pill` chips and the account switcher.
- Every control is at least `touch-target` 44px.
- Only the floating nav casts a shadow (`shadow-nav`).

## Navigation and page skeletons

- **Main pages** (Today, Portfolio, Evidence, Lab, More): band with a menu button, "All accounts ▾" and Ask; a `title` and a meta line; the sheet; the floating nav (dark bar of square buttons, the active one labelled in `tile-label`).
- **Level-2 pages** (holding, book, run, plan editor): band with back (or close), a centred title, Ask; no nav. A holding page ends with the ticket bar when an order is owed.
- **Bottom sheets** (item, password): `scrim` behind, `sheet` with a handle, 28px top corners.

## Screen patterns

- **Order card** (Today): the left part (monogram, "Invisio · sell 15 of 30", "AI fund · real · over its cap") opens the item sheet; the age sits beside a separate 44px `control` button that does what it says — Book books the fill (Toast with Undo), Ticket opens Montrose.
- **Ticket bar**: "Ticket in Montrose ›" with a dark chip naming the order and its age or SEK ("Owed · 1h / Sell 20 of 60"). Under or above it a soft "I placed it" and "Not doing it".
- **Who wrote it**: plans say "Plan · AI, edited by you"; the item sheet quotes the models in plain text.
- **Password sheet**: "Confirm it's you", what changes ("Mycronic · ISK · Floor 330 → 360"), a field with `line-strong` border, "Confirm and save" in `accent`, a quiet Cancel, and one line saying which changes ask.
- **Wanted against allowed** (Run): a bar per proposal, filled `control` for what the rules allowed, `hatch` for what they cut, a legend line above, status words Owed / Done / Cut and consensus dots.

## States

- Loading: skeleton cards in `soft` with the last known time ("Showing 08:58 while it loads").
- Empty: a dashed card saying what will fill it.
- Stale or failing: a `warn-soft` box with `warn` first words, inside the card it concerns; the tile "Not working" counts it. Any total that includes stale data carries a `warn` line under it naming the account and since when ("KF from Sunday · sync failed 06:00").
- All clear: tiles read "Nothing" and "Synced" with times; the sheet shows the two holdings closest to a plan line and the next run.

## Accessibility

- Text meets 4.5:1 on its grounds in both themes (contrast noted on each token); control borders, focus rings and chart lines meet 3:1.
- Money class never relies on colour: words and tag shapes. Direction never relies on colour: arrows and signs.

## Iconography

- Stroke icons drawn inline (24px grid, 1.5px stroke, round caps, `currentColor`), 16–18px. Used on buttons, tiles and the nav; rows use monograms.
- No logo: the product name is set in plain type.

## Components

Button, TicketBar, MoneyTag, ConsensusBeads, BandTiles, SheetHeader, OrderCard, FloatingNav, Tabs, Segmented, PriceChart, Bars, Toast, Sheet and Insight. Renamed on 21 Dec 2026 so names say what they are (Bead → MoneyTag, StatusCard → BandTiles, SummaryRow → SheetHeader, ItemRow → OrderCard, PillNav → FloatingNav, Thread → Bars); the old folders are under `archived/`. Previews are static HTML on these tokens; there is no component bundle yet.


## Colour tokens

Two themes, light first; the app follows the system setting. Values in hex.

| Token | Light | Dark | Role |
|---|---|---|---|
| `band` | #DDE6F2 | #121A2A | Top band behind the header: buttons, account switcher, title and the two tiles. Text on it: ink, ink-muted. |
| `sheet` | #FFFFFF | #0F1219 | The sheet that rises over the band (32px top radius), level-2 pages and bottom sheets. Text on it: ink, ink-muted, ink-faint, link. |
| `card` | #FBFDFD | #0F1219 | Cards and chips on the sheet, always with a 1px line border. Text on it: ink, ink-muted, link. |
| `line` | #E3E8EA | #232A38 | Card and chip borders, dividers. Decorative only; controls use line-strong. |
| `line-strong` | #7C8696 | #6B768A | Borders of inputs and other controls that need 3:1 (3.4:1 on field light, 3.8:1 dark). |
| `ink` | #111417 | #EEF2F3 | Primary text and figures on band, sheet, card and soft (14.7:1 light on band, 15.4:1 dark). |
| `ink-muted` | #4F5A6B | #A3AEB5 | Secondary text, meta lines, captions on band, sheet and card (5.5:1 light on band, 7.7:1 dark). |
| `ink-faint` | #6A757E | #9AA5AD | Chart axis labels and gridline numbers on sheet only (4.7:1 light, 7.5:1 dark). |
| `tile` | #15191C | #2A3349 | The two tiles on the band (Waiting on you, Not working), square icon buttons on the band, the selected position tile in light. In dark it carries a 1px white 10 % hairline so it stands off the band (fill 1.4:1 against band). Text on it: on-tile, on-tile-muted (5.6:1 dark), tile-label (7.1:1 dark). |
| `on-tile` | #FFFFFF | #EEF2F3 | Text and icons on tile. |
| `on-tile-muted` | #AEB7BD | #A3AEB5 | Sub-lines on tile (8.7:1 light, 5.6:1 dark). |
| `tile-label` | #A9C1FF | #A9C1FF | The small labelled icon line at the top of a tile, and the active nav item (9.9:1 on tile light, 7.1:1 dark). |
| `accent` | #2F5FE0 | #8FB0FF | The ticket bar (one per screen), the primary button in sheets, the focus ring, the active line in the plan editor. Never for gains. |
| `on-accent` | #FFFFFF | #0B1220 | Text on accent (5.5:1 light, 8.8:1 dark). |
| `link` | #2448B3 | #A9C1FF | Text links (All, All holdings, Ask the AI to revise) on sheet and card (7.9:1 light, 10.5:1 dark). |
| `soft` | #F1F4F5 | #1C2230 | Secondary buttons, the period select and other quiet controls on sheet. Text on it: ink. |
| `control` | #15191C | #EEF2F3 | Small solid buttons inside cards (Book, Ticket, Ask about it); inverts between themes. Text on it: on-control. |
| `on-control` | #FFFFFF | #0F1219 | Text on control. |
| `nav` | #15191C | #1C2230 | The floating nav bar. |
| `nav-button` | #2A2F33 | #262D3B | The square buttons in the floating nav. |
| `on-nav` | #C9D0D4 | #B5BFC5 | Icons on nav-button (8.7:1 light, 7.4:1 dark). |
| `nav-active` | #15191C | #0F1219 | The labelled active item in the nav; its text is tile-label. |
| `chip-dark` | #15191C | #0B0D0E | The chip inside the ticket bar (Sell 20 of 60). Text on it: white, its small line tile-label. |
| `insight` | #E6EDFC | #18223A | Icon square of the AI insight card. Icon in on-insight. |
| `on-insight` | #2448B3 | #A9C1FF | Icon on insight. |
| `field` | #F4F6F9 | #161B26 | Input fields (password, stepper value). Border line-strong. |
| `track` | #E9EDF3 | #1C2230 | Empty part of bars: allocation, progress, wanted-against-allowed. |
| `hatch` | #C7CFDB | #3A4356 | Hatched part of a bar: what a rule cut. Always with the legend "cut by a rule". |
| `warn` | #9A5B00 | #E9B25A | Failing or stale, nothing else: the first words of a warning line on warn-soft (4.9:1 light, 8.3:1 dark). |
| `warn-soft` | #FBF1E2 | #2A2114 | Warning box behind a failing account or sync. Text on it: ink, warn. |
| `scrim` | rgba(10,16,28,0.45) | rgba(0,0,0,0.55) | Behind a bottom sheet. |
| `monogram-1` | #5B6B8C | #5B6B8C | Monogram circle fill; white letters (5.4:1). Assign by ticker, keep it stable. |
| `monogram-2` | #7A5F8F | #7A5F8F | Monogram circle fill; white letters (5.4:1). |
| `monogram-3` | #577564 | #577564 | Monogram circle fill; white letters (5.1:1). |
| `monogram-4` | #7D6A52 | #7D6A52 | Monogram circle fill; white letters (5.2:1). |
| `chart-1` | #1F6FE0 | #338CED | The one line that matters in a chart: total real money, the holding price, the fund in a comparison. Area fill is the same colour fading to 0. |
| `chart-2` | #118F83 | #2BB3A7 | Second series only where two series must be told apart (validated pair with chart-1 in both themes). |
| `chart-3` | #B26B00 | #C98A2A | Third series, rare (validated with chart-1 and chart-2). |
| `chart-baseline` | #6A757E | #9AA5AD | Rules-only baseline line (solid) and plan lines (dashed 4 4) in charts; also the index, dashed. |
| `chart-grid` | #E8EDEF | #22292D | Gridlines. |

### Allowed contrast pairs (WCAG 2)

Text pairs need 4.5:1; borders, focus rings, icons and chart lines need 3:1. These pairs are measured and allowed; do not put text on any other pair without checking.

| Pair | Light | Dark | Use |
|---|---|---|---|
| `ink` on `band` | 14.7:1 | 15.4:1 | text |
| `ink` on `sheet` | 18.5:1 | 16.6:1 | text |
| `ink` on `card` | 18.1:1 | 16.6:1 | text |
| `ink-muted` on `band` | 5.5:1 | 7.7:1 | text |
| `ink-muted` on `sheet` | 7.0:1 | 8.3:1 | text |
| `ink-muted` on `card` | 6.8:1 | 8.3:1 | text |
| `ink-faint` on `sheet` | 4.7:1 | 7.5:1 | text |
| `link` on `sheet` | 7.9:1 | 10.5:1 | text |
| `link` on `card` | 7.8:1 | 10.5:1 | text |
| `on-tile` on `tile` | 17.7:1 | 11.2:1 | text |
| `on-tile-muted` on `tile` | 8.7:1 | 5.6:1 | text |
| `tile-label` on `tile` | 9.9:1 | 7.0:1 | text |
| `on-accent` on `accent` | 5.5:1 | 8.8:1 | text |
| `on-control` on `control` | 17.7:1 | 16.6:1 | text |
| `on-nav` on `nav-button` | 8.7:1 | 7.4:1 | text |
| `tile-label` on `nav-active` | 9.9:1 | 10.5:1 | text |
| `ink` on `soft` | 16.7:1 | 14.1:1 | text |
| `on-insight` on `insight` | 6.7:1 | 8.8:1 | text |
| `warn` on `warn-soft` | 4.9:1 | 8.3:1 | text |
| `ink` on `warn-soft` | 16.5:1 | 14.0:1 | text |
| `warn` on `sheet` | 5.4:1 | 9.8:1 | text |
| `line-strong` on `field` | 3.4:1 | 3.8:1 | border / focus ring (3:1) |
| `line-strong` on `sheet` | 3.7:1 | 4.1:1 | border / focus ring (3:1) |
| `accent` on `sheet` | 5.5:1 | 8.8:1 | border / focus ring (3:1) |

Monogram fills (`monogram-1` to `monogram-4`) carry white letters at 5.1:1 or more. Card borders (`line`) are decorative and never the only thing marking a control.

## Type scale

Family: "Plus Jakarta Sans", Inter, system-ui, sans-serif (Google Fonts, weights 400, 500, 600). Tabular numbers everywhere.

| Style | Size | Line height | Weight | Sample | Use |
|---|---|---|---|---|---|
| `title` | 28px | 34px | 600 | Today | Page title on the band. |
| `figure-xl` | 30px | 36px | 600 | 373,744 SEK | The big figure at the top of Portfolio, Book. |
| `figure` | 24px | 30px | 600 | 412.40 | Sheet header figure, holding price. |
| `bar` | 17px | 22px | 600 | Ticket in Montrose | The ticket bar label. |
| `heading` | 16px | 22px | 600 | Waiting on you | Section headings on the sheet. |
| `row-title` | 14px | 20px | 600 | Invisio · sell 15 of 30 | Card and row titles. |
| `body` | 14px | 20px | 400 | Level with the rules-only baseline, ahead of OMXS30 by 2.7 | Sentences. |
| `button` | 14px | 20px | 600 | I placed it | Buttons. |
| `sub` | 12px | 16px | 400 | AI fund · real · over the 12 % cap | Meta lines under titles; never below 12px. |
| `chip` | 12px | 16px | 600 | ISK ↑ 2.0 % | Chips and tags. |
| `chart-label` | 10px | 12px | 400 | +4 % | Chart axis and line labels only. |

## Spacing

| Token | Value | Use |
|---|---|---|
| `space-1` | 4px | Inside chips and tags. |
| `space-2` | 8px | Between buttons, between chips, card to card. |
| `space-3` | 12px | Card padding (12–14), gap monogram to text. |
| `space-4` | 16px | Screen inset of the sheet content and the band buttons. |
| `space-5` | 20px | Text gutter of titles on the band; top padding of the sheet. |
| `space-6` | 24px | Ticket bar distance from the bottom. |

## Radii

| Token | Value | Use |
|---|---|---|
| `radius-tag` | 10px | Tags (real, paper, experiment), small buttons in cards. |
| `radius-control` | 14px | Square icon buttons, buttons, fields, nav buttons. |
| `radius-card` | 18px | Cards, tiles, position tiles. |
| `radius-nav` | 20px | The floating nav and the ticket bar. |
| `radius-sheet` | 32px | Top corners of the sheet; bottom sheets use 28px. |
| `radius-pill` | 999px | Chips and the account switcher. |

## Sizes

| Token | Value | Use |
|---|---|---|
| `touch-target` | 44px | Minimum hit area for every control. |
| `monogram` | 40px | Monogram on cards; 44px on a page header, 32px inside account cards. |
| `nav-height` | 56px | Floating nav; buttons 44px. |
| `bar-height` | 64px | The ticket bar. |

## Elevation

Only the floating nav casts a shadow: `shadow-nav` = light `0 8px 24px rgba(10,16,28,0.18)`, dark `0 8px 24px rgba(0,0,0,0.45)`. Everything else is flat: depth comes from the band, the sheet and 1px borders. In dark, tiles add a 1px white 10 % inset hairline.

## Breakpoints

- Phone: designed at 390 px wide; everything works here.
- Desktop: designed at 1280 px and wider. The floating nav becomes a 220 px labelled left rail in `nav`; Today and holding pages show the item, or the owed order and plan, in a 400 px right panel; the band and sheet keep their roles.
- Tablet follows desktop.

## Components and their states

### BandTiles

Two tiles on the band answer "does anything need me?" before anything else (was StatusCard).

- Left: **Waiting on you** — count of owed orders, SEK at stake, oldest age. All clear: "Nothing · All orders booked".
- Right: **Not working** — count of failures and what they are. All clear: "Synced · Montrose 06:00".
- `tile` / `on-tile`, the top line in `tile-label` with a 16px icon, `radius-card`. Each tile is a link to its list.
- In dark the tile gets a 1px white 10 % inset hairline so it does not sink into the band.

Preview: `components/BandTiles/preview.html`.

### Bars

Version 1's plan thread is retired; its two jobs that remain are bars (was Thread).

- **Wanted against allowed** (Run): the whole bar is what the models wanted, the solid part (`control`) what the rules allowed, the hatched part (`hatch`) what a rule cut. Always with the legend line and the numbers in words ("wanted 40 · allowed 25").
- **Progress** (Evidence, onboarding): an 8px `track` with a `control` fill and the count in words ("2 of 8 periods · too little to judge").

Preview: `components/Bars/preview.html`.

### Button

Buttons for the few things the app does itself. It never places orders; the ticket bar (TicketBar) opens Montrose.

#### Variants
- **Primary**: `accent` fill, `on-accent` text, 44–52px, `radius-control`. Only in sheets and forms ("Confirm and save", "Save · floor 330 → 360"). One per screen, and never on a screen that has a ticket bar.
- **Soft**: `soft` fill, `ink` text. "I placed it", "Not doing it", secondary choices.
- **Quiet**: transparent with a 1px `line-strong` border.
- **Small control**: 32px tall inside a card row (the row is the 44px target), `control` / `on-control`, `radius-tag`. "Ticket", "Book", "Ask about it".
- **Link**: `link` text at 600 with a chevron, 44px tall.

#### Voice
First person for what the user did ("I placed it"); imperative with numbers for what to do ("Save · floor 330 → 360").

Preview: `components/Button/preview.html`.

### ConsensusBeads

Five 8px dots, filled `ink` for each model that agreed, hollow (`ink-muted` ring) for the rest. Always with text nearby ("5 of 5 models agree · confidence 78 %") and an aria-label.

Preview: `components/ConsensusBeads/preview.html`.

### FloatingNav

The floating nav (was PillNav). Five destinations — Today, Portfolio, Evidence, Lab, More — in a dark floating bar 20px above the bottom edge (`nav`, `radius-nav`, `shadow-nav`).

- Each is a 44px square button (`nav-button`, `on-nav`) with an aria-label; the active one is labelled ("Today") in `tile-label` on `nav-active`.
- Not shown on level-2 pages, sheets and forms.

Preview: `components/FloatingNav/preview.html`.

### Insight

A short explanation in the model's or app's words with one "Ask about it" control. It explains; it never carries an order button or changes anything.

Preview: `components/Insight/preview.html`.

### MoneyTag

Every account, book and experiment says its money class in a word, and the tag's shape repeats it (was Bead).

| Class | Shape | Used for |
|---|---|---|
| real | filled `soft` tag, `ink` text | the AI fund, broker accounts |
| paper | outlined tag (1.5px `ink-muted`) | the rules-only baseline, paper funds, a new member's AI fund |
| experiment | dashed tag | Lab experiments (shadow pairs) |

A paper or experiment card also gets a dashed border and a transparent fill. Totals count real money only.

Preview: `components/MoneyTag/preview.html`.

### OrderCard

A card per thing waiting on you, oldest first (was ItemRow).

- The left part (monogram, instruction, sub-line "account · class · reason") is a link that opens the item sheet.
- The button beside it is a real, separate 44px button (`control` / `on-control`, 12px radius) that does what it says: **Book** books the fill and shows a Toast with Undo; **Ticket** opens the Montrose ticket. Its aria-label names the order.
- The age ("12h") sits between them in `ink-muted`. Never nest the button inside the link.

Preview: `components/OrderCard/preview.html`.

### PriceChart

The holding chart: price since the first buy in `chart-1` with a fading area, plan lines dashed in `chart-baseline` and labelled at the left end in `ink-faint`, a dot at now. In the plan editor (E3) the line being moved is solid `accent` with a round handle, the other lines have small handles, and the old value stays dotted as "was 330".

Preview: `components/PriceChart/preview.html`.

### Segmented

A period select (1D · 1W · 1M · 3M · All, opens a menu) as a small `soft` button with a chevron; a two- or three-way segmented control with the selected part in `tile` / `on-tile`. The row is the 44px target.

Preview: `components/Segmented/preview.html`.

### Sheet

Bottom sheets carry the item (an owed order) and the password check.

- `scrim` behind, `sheet` with a handle, 28px top corners, 16px inset.
- The password sheet says what changes, has one field (`field`, `line-strong` border) and one `accent` button. It is asked only for plan edits by hand, the AI's mandate, promoting paper to real, and account or invite changes — never for bookkeeping or for Ask.

Preview: `components/Sheet/preview.html`.

### SheetHeader

The top of the sheet (was SummaryRow): a heading, the real-money figure in `figure`, a `warn` line when any account in the total is stale, a period select (Segmented), the unit once ("Change in 1 month, %") and one chip per account with an arrow and a number. The chips replace per-account chart lines; the chart under them has one line.

Preview: `components/SheetHeader/preview.html`.

### Tabs

Underline tabs for long pages (Portfolio, a book). 44px tall, `ink-muted` text, the selected one `ink` with a 2px `accent` underline, `role="tab"`.

Preview: `components/Tabs/preview.html`.

### TicketBar

The ticket bar opens a pre-filled ticket in Montrose for an owed order. The order is confirmed in Montrose, never here.

- Full width, `bar-height` 64px, `radius-nav`, `accent` with `on-accent`, label in the `bar` style.
- The dark chip (`chip-dark`) names the order ("Sell 20 of 60") with one small line above it in `tile-label`: its age ("Owed · 1h") or SEK ("≈ 4,446 SEK").
- One per screen, on the holding page and the item sheet. Pair it with soft "I placed it" and "Not doing it" buttons.
- Never shown for paper or experiments.

Preview: `components/TicketBar/preview.html`.

### Toast

After bookkeeping (I placed it, Book, Not doing it): a dark toast above the nav with what happened and Undo for 8 seconds; the item stays in Activity with Undo after that. No password for bookkeeping.

Preview: `components/Toast/preview.html`.

## Usage rules

Do:
- Put one `accent` action on a screen: the ticket bar where an order is owed, otherwise one primary button.
- Label every account, book and experiment as real, paper or experiment, in words and with the matching tag shape.
- Put a `warn` line under any total that includes stale data, naming the account and since when.
- Keep "Not working" for real failures only; expected skips belong in Evidence.
- Give every sheet a visible close button, and every control a 44 px target.
- Use one chart line where possible, in `chart-1`, with direct labels and one y-axis.

Never:
- Place orders, or make a button look like an order confirmation. The app only opens tickets in Montrose.
- Colour a gain or a loss; use arrows and signs.
- Use company logos; use monograms.
- Ask for the password for bookkeeping (it gets Undo instead), or for Ask.
- Put action buttons in an Ask answer or an insight card.
- Use text below 12 px outside charts, exclamation marks, or celebration.
