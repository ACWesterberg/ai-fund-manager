# AI Fund Manager redesign — package readme
_Date: 2026-12-21 · Track: redesign of an existing product (the feature track's audit applies: see product-context.md) · Workflow: idea-to-prototype, phases 0–3. Phase 4 (prototype) was not run, by the owner's choice._

## Live versions
- **Design canvas:** https://claude.ai/artifact/MrJanmRb9hF6RDvuWt5H4h — every round, including the rejected ones, the C2 set (rows G, H, J, K, D)
- **Design system:** https://claude.ai/artifact/BLwZsKiZ6JTBh33TUFYu9F — v2.1, version `1797855853-7004`
- **Prototype:** none

The live versions can change after this date. The files in this package show what was approved on 2026-12-21.

## Contents
| File or folder | What it is | Phase | Approved |
|---|---|---|---|
| `idea-brief.md` | Problem, user, bet and riskiest assumptions for the redesign | 0 · Idea | 2026-12-13 |
| `product-context.md` | Audit of the current app (deploy branch, commit `87e05f1`): navigation, screens, visual language, constraints | Audit (redesign track) | 2026-12-13 |
| `requirements.md` | Jobs, requirements and scope, with the second user (2026-12-14) and AI-written plans and manual imports (2026-12-17) | 1 · Requirements | 2026-12-13, updated 2026-12-17 |
| `ux-brief.md` | Concept (Inbox + Holdings hybrid), flows, Ask AI, screen map | 2 · UX discovery | 2026-12-14 |
| `design-brief.md` | Self-contained handoff for the UI phase: jobs, navigation, screen inventory, principles | 2 · UX discovery | 2026-12-14 |
| `ui-progress.md` | Every UI round, pick, critique and fix, with the illustrative values used on the screens | 3 · UI | Complete 2026-12-21 |
| `design-system/README.md` | Design system guide v2.1: colour tokens with roles and measured contrast pairs, type, spacing, radii, elevation, breakpoints, components and states, usage rules | 3 · UI | 2026-12-21 |
| `design-system/tokens.json` | The same values as tokens, grouped color, font, space, radius, shadow, breakpoint, size | 3 · UI | 2026-12-21 |
| `design-system/tokens.css` | The tokens as CSS custom properties, light and dark | 3 · UI | 2026-12-21 |
| `design-system/components/` | One folder per component: `preview.html` (the live preview from the design system artifact) and `guidelines.md` | 3 · UI | 2026-12-21 |
| `screens/` | 86 PNGs at 2x: 43 screens and states, each in light and dark, in journey order | 3 · UI | 2026-12-21 |

**How the screens were made:** captured as PNG from the approved canvas boards (C2 · Ice and cobalt set), rendered with Plus Jakarta Sans embedded so the type matches the design system. Odd numbers are light, even numbers dark. Phone screens are 390 px wide; the two desktop screens are 1440 px boards showing the 1280 px layout. Numbers on the screens are illustrative, not real (see ui-progress.md, "Illustrative values").

### Screens
| Files | Screen | Canvas board |
|---|---|---|
| `01-login-light.png`, `02-login-dark.png` | login | `J09-Login` |
| `03-login-wrong-password-light.png`, `04-login-wrong-password-dark.png` | login wrong password | `J09-Login` |
| `05-member-first-today-light.png`, `06-member-first-today-dark.png` | member first today | `H5-Evidence-Onboarding` |
| `07-today-busy-light.png`, `08-today-busy-dark.png` | today busy | `K02-Fixes` |
| `09-today-after-book-with-undo-light.png`, `10-today-after-book-with-undo-dark.png` | today after book with undo | `H1-Today` |
| `11-today-all-clear-light.png`, `12-today-all-clear-dark.png` | today all clear | `H6-Holding-Clear` |
| `13-today-every-item-type-light.png`, `14-today-every-item-type-dark.png` | today every item type | `K01-Today-Types-Loading` |
| `15-today-loading-light.png`, `16-today-loading-dark.png` | today loading | `K01-Today-Types-Loading` |
| `17-item-sheet-owed-order-light.png`, `18-item-sheet-owed-order-dark.png` | item sheet owed order | `H2-Item-Portfolio` |
| `19-item-sheet-waiting-for-fill-light.png`, `20-item-sheet-waiting-for-fill-dark.png` | item sheet waiting for fill | `K02-Fixes` |
| `21-reauth-password-sheet-light.png`, `22-reauth-password-sheet-dark.png` | reauth password sheet | `H3-Editor-Reauth` |
| `23-portfolio-light.png`, `24-portfolio-dark.png` | portfolio | `H2-Item-Portfolio` |
| `25-portfolio-empty-light.png`, `26-portfolio-empty-dark.png` | portfolio empty | `K04-Empty-Failed` |
| `27-holding-light.png`, `28-holding-dark.png` | holding | `H6-Holding-Clear` |
| `29-holding-stale-price-light.png`, `30-holding-stale-price-dark.png` | holding stale price | `K03-Holding-States` |
| `31-holding-no-plan-light.png`, `32-holding-no-plan-dark.png` | holding no plan | `K03-Holding-States` |
| `33-plan-editor-light.png`, `34-plan-editor-dark.png` | plan editor | `H3-Editor-Reauth` |
| `35-book-ai-fund-light.png`, `36-book-ai-fund-dark.png` | book ai fund | `H4-Book-Run` |
| `37-run-light.png`, `38-run-dark.png` | run | `H4-Book-Run` |
| `39-run-failed-light.png`, `40-run-failed-dark.png` | run failed | `K04-Empty-Failed` |
| `41-record-a-fill-light.png`, `42-record-a-fill-dark.png` | record a fill | `J01-Fill-Review` |
| `43-run-a-review-light.png`, `44-run-a-review-dark.png` | run a review | `J01-Fill-Review` |
| `45-job-progress-light.png`, `46-job-progress-dark.png` | job progress | `J02-Job-Lab` |
| `47-evidence-light.png`, `48-evidence-dark.png` | evidence | `K05-Evidence` |
| `49-pair-page-light.png`, `50-pair-page-dark.png` | pair page | `J04-Promote-Pair` |
| `51-baseline-light.png`, `52-baseline-dark.png` | baseline | `J05-Baseline-Learnings` |
| `53-learnings-light.png`, `54-learnings-dark.png` | learnings | `J05-Baseline-Learnings` |
| `55-lab-light.png`, `56-lab-dark.png` | lab | `J02-Job-Lab` |
| `57-new-generation-light.png`, `58-new-generation-dark.png` | new generation | `J03-NewGen-LabRun` |
| `59-lab-run-light.png`, `60-lab-run-dark.png` | lab run | `J03-NewGen-LabRun` |
| `61-promote-sheet-light.png`, `62-promote-sheet-dark.png` | promote sheet | `J04-Promote-Pair` |
| `63-more-light.png`, `64-more-dark.png` | more | `J06-More-Trades` |
| `65-all-trades-light.png`, `66-all-trades-dark.png` | all trades | `J06-More-Trades` |
| `67-universe-light.png`, `68-universe-dark.png` | universe | `J07-Universe-Prompt` |
| `69-prompt-and-guidance-light.png`, `70-prompt-and-guidance-dark.png` | prompt and guidance | `J07-Universe-Prompt` |
| `71-archive-light.png`, `72-archive-dark.png` | archive | `J08-Archive-AddAccount` |
| `73-add-account-light.png`, `74-add-account-dark.png` | add account | `J08-Archive-AddAccount` |
| `75-ask-sheet-light.png`, `76-ask-sheet-dark.png` | ask sheet | `J10-Ask-History` |
| `77-ask-history-light.png`, `78-ask-history-dark.png` | ask history | `J10-Ask-History` |
| `79-ask-thread-light.png`, `80-ask-thread-dark.png` | ask thread | `J11-Thread-Unavailable` |
| `81-ask-unavailable-light.png`, `82-ask-unavailable-dark.png` | ask unavailable | `J11-Thread-Unavailable` |
| `83-desktop-today-light.png`, `84-desktop-today-dark.png` | desktop today | `D01-Desktop-Today` |
| `85-desktop-holding-light.png`, `86-desktop-holding-dark.png` | desktop holding | `D02-Desktop-Holding` |

## Missing, and why
- **Prototype, test plan, prototype progress:** phase 4 was not run; the owner chose to finish at phase 3.
- **Tablet layouts:** not drawn; tablet follows desktop, as the design brief says.
- **One open nit:** the hatch-contrast fix from the critique was not drawn (noted in ui-progress.md).
- **Earlier rounds** (themes T1–T5, antialgorithm rounds A–F, N1–N3, colour options C1–C3, the W2 identity) and `unslop-pass.md` stay on the canvas and in the Project; they are history, not the approved design, so they are left out here.
- **Hover states, tooltips and motion:** cannot be shown in static PNGs.
