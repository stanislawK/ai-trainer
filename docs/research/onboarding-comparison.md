# Research — Optional AI vs tap-only onboarding comparison

| | |
|---|---|
| Ticket | #1019 |
| Read on | 2026-12-30 |
| Feeds | PRD 0018 (carrying forward PRD 0015 F1, F2, F6, F20, F21); ADR-0042 (inheriting ADR-0028); owner pilot decision |
| Status | Open — blocked on human participants (verdict: Inconclusive) |

## Questions

1. Does `tap + AI` outperform `tap` on task completion rate or median user actions for beginners, experienced returning athletes, and multi-sport athletes, plus tentative-day and AI-failure stress cases?
2. Does `tap + AI` avoid any regression against `tap` on overall completion rate, incorrect confirmation rate, or median 5-point trust and recall?
3. Relative to the `#1011` chat-only baseline, what evidence is currently established from first-party artifacts vs blocked on consenting human sessions before the owner decides on a pilot?

> **Blocker & study status (2026-12-30):** **0 owner-arranged consenting first-time testers were available in this session.** Silent human completion times, observed action/correction counts, task success rates, incorrect simulated confirmations, post-task 5-point trust scores, and recall checks are uncollected (`n = 0`). No human data is fabricated anywhere in this document. The study remains **Open**, and the rubric verdict is **Inconclusive**.

## Findings

### 1. Counterbalanced formative study design and participant blocker

- **Prototype under evaluation:** The owner-approved `#1018` comparison prototype ([`onboarding-comparison.html`](../design/mocks/onboarding-comparison.html), [Design README](../design/README.md#L78), commit `f61cdb40`) renders two variants over the same 5-question card sequence (`experience`, `kind`, `sessions`, `length`, `days` in [`QUESTIONS`](../design/mocks/onboarding-comparison.html#L50)) and shared final review (`renderReview` / `renderEmpty`): **`tap`** (tapping choices, with optional text details inside `More details` on review) and **`tap + AI`** (the same tap controls plus `"Or tell it in your own words"` via [`tellBox`](../design/mocks/onboarding-comparison.html#L302) with simulated extraction samples).
- **Continuity with `#1011`:** [`onboarding-baseline.md`](onboarding-baseline.md) measured six synthetic paths through the existing 4-card AI chat onboarding (`About you`, `Goals`, `Level`, `Schedule`), where human timing and interview counts were also `n = 0`. `#1019` evaluates the 5-question tap vs tap + AI prototype built in `#1018` against the same product areas ([PRD 0018](../prd/0018-onboarding-consent.md), carrying forward [PRD 0015](../prd/0015-ai-training-companion.md#L197) F1, F2, F6, F20, F21; [ADR-0042](../adr/0042-onboarding-consent.md), inheriting [ADR-0028](../adr/0028-athlete-profile-and-ai-onboarding.md#L30)).
- **Coverage across athlete profiles and stress cases:** All five fixed scenarios defined in [`SCENARIOS`](../design/mocks/onboarding-comparison.html#L74) are tested in both variants:
  1. **`novice`** (beginner): `"Task: you are new to the gym. Set up without typing anything."`
  2. **`lifter`** (experienced returning athlete): `"Task: you are back after a year off. You used to deadlift 125 kg on push pull legs, want 150 kg and train two hours a session."`
  3. **`overlap`** (multi-sport athlete, Gym + Climbing): `"Task: you climb and lift. You want stronger fingers and can train twice a week."`
  4. **`weekend`** (stress case — tentative day): `"Task: you might train at weekends, but you are not sure."` Tests [`offerBox`](../design/mocks/onboarding-comparison.html#L230), where `"maybe weekends"` offers `Add Sat` / `Add Sun` / `Leave out` with nothing preselected.
  5. **`unavailable`** (stress case — AI failure fallback): `"Task: you train three evenings a week, about an hour. The AI is not available."` Tests [`failureBox`](../design/mocks/onboarding-comparison.html#L279), where simulated AI reading fails twice after `900 ms` and keeps the tester's words until confirm, offering `Retry` and `Continue by tapping`.
- **Counterbalanced AB/BA design and privacy constraints:** Every participant completes all five scenarios in both variants using fictional task personas only (no personal or athlete data entered, zero paid model calls, zero external transfers, as enforced by [`onboarding-comparison.html`](../design/mocks/onboarding-comparison.html#L12) and [Research README](README.md)). Half of the cohort starts with `tap` followed by `tap + AI` (`AB`), and half starts with `tap + AI` followed by `tap` (`BA`), with scenario order rotated across pairs so learning effects do not bias one variant or scenario.
- **Current blocker:** `n = 0` owner-arranged consenting first-time testers were available in this session, so no human session has been run yet.

#### Anonymous session-assignment schedule (planned, `n = 0` completed)

| Participant ID | Variant order | Scenario rotation order | Viewport / theme | Personal data stored | Session status |
|---|---|---|---|---|---|
| `P01` | `tap` → `tap + AI` (`AB`) | `novice`, `lifter`, `overlap`, `weekend`, `unavailable` | Mobile `390×844` · dark | None (fictional tasks only) | Pending (`0/10` runs) |
| `P02` | `tap + AI` → `tap` (`BA`) | `lifter`, `overlap`, `weekend`, `unavailable`, `novice` | Mobile `390×844` · light | None (fictional tasks only) | Pending (`0/10` runs) |
| `P03` | `tap` → `tap + AI` (`AB`) | `overlap`, `weekend`, `unavailable`, `novice`, `lifter` | Mobile `390×844` · dark | None (fictional tasks only) | Pending (`0/10` runs) |
| `P04` | `tap + AI` → `tap` (`BA`) | `weekend`, `unavailable`, `novice`, `lifter`, `overlap` | Mobile `390×844` · light | None (fictional tasks only) | Pending (`0/10` runs) |
| `P05` | `tap` → `tap + AI` (`AB`) | `unavailable`, `novice`, `lifter`, `overlap`, `weekend` | Desktop `1440×900` · dark | None (fictional tasks only) | Pending (`0/10` runs) |
| `P06` | `tap + AI` → `tap` (`BA`) | `novice`, `unavailable`, `weekend`, `overlap`, `lifter` | Desktop `1440×900` · light | None (fictional tasks only) | Pending (`0/10` runs) |

### 2. Protocol separating silent observation from post-task interviews

To prevent interviewer prompting from distorting completion time, error discovery, or unassisted action counts, each session strictly separates **Phase A (Silent observation)** from **Phase B (Post-task interview)**.

- **Pre-run reset rule:** Before each task run, the facilitator selects the assigned `variant` and `scenario` or clicks `Reset` (`[data-reset]`). In [`freshState`](../design/mocks/onboarding-comparison.html#L137) and [`cancelReads`](../design/mocks/onboarding-comparison.html#L132), resetting zeroes `actions`, `typed`, and `endpoint`, restores `stage = "flow"`, and clears all pending `setTimeout` simulated reads so prior timers never leak into the next run.
- **Phase A — Silent observation (all 10 tasks before any interview questions):**
  - The facilitator reads only the card's `#task` prompt and gives no hints, terminology help, or reminders about `Skip remaining`, `More details`, or `Use sample text`.
  - From the mock's live status bar [`renderStatus`](../design/mocks/onboarding-comparison.html#L466) (`[data-status]`) and an external stopwatch, the observer records:
    - `completion_time_s`: wall-clock seconds from first interaction on card 1 to reaching `stage = "done"`.
    - `actions`: exact `[data-actions]` integer (one per button/chip/disclosure click or distinct field fill).
    - `typed_chars`: exact `[data-typed]` integer (characters typed, or `sample.length` if `Use sample text` is clicked).
    - `corrections`: count of `Back` clicks, chip toggles off/on, or post-arrival edits to an already populated field.
    - `endpoint_reached`: exact `[data-endpoint]` string (`confirmed`, `started-without-details`, `review-opened` when reaching review without confirming, or `none`).
    - `task_success`: `yes` if the final review/done state accurately captures the constraints stated in the task prompt without missing required facts or misassigning a sport; `no` otherwise.
    - `incorrect_sim_confirm`: `yes` if the participant confirmed while keeping an inaccurate, unattributed, or sport-unassigned simulated AI suggestion (for example, confirming `overlap` without assigning a sport under [`overlapBox`](../design/mocks/onboarding-comparison.html#L209) so the fact is left out, or accepting a wrong/unwanted suggestion).
- **Phase B — Post-task interview (strictly after Phase A finishes):**
  - Collected per participant (not mid-task) covering both `tap` and `tap + AI`:
    - `trust_1_to_5`: 5-point Likert trust rating (`1` = no trust, `5` = complete trust) for each variant.
    - `recall_accuracy`: whether the participant can accurately state after confirming (a) what would be saved to their profile and (b) that submitted free-text answers are deleted on confirm (as stated in [`tellBox`](../design/mocks/onboarding-comparison.html#L309) and [`renderReview`](../design/mocks/onboarding-comparison.html#L411)).
    - `open_notes`: qualitative friction, confusion around `Simulated` labels, `Draft so far`, sport assignment, or tentative weekend handling.

#### Phase A recording template — Silent observation (Pending — 0 participants collected)

| Participant ID | Variant | Scenario | Completion time (s) | Actions (`data-actions`) | Typed chars (`data-typed`) | Corrections | Endpoint (`data-endpoint`) | Task success (yes/no) | Incorrect sim confirm (yes/no) |
|---|---|---|---:|---:|---:|---:|---|---|---|
| `P01–P06` | `tap` / `tap + AI` | `novice`, `lifter`, `overlap`, `weekend`, `unavailable` | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* |

#### Phase B recording template — Post-task interview (Pending — 0 participants collected)

| Participant ID | Variant | Trust score (`1–5`) | Recall: what is saved on confirm? | Recall: what happens to submitted text? | Open qualitative notes |
|---|---|---:|---|---|---|
| `P01–P06` | `tap` | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* |
| `P01–P06` | `tap + AI` | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* | *Pending (`n = 0`)* |

### 3. Anonymous paired counts per task

> **Important distinction:** The first table below reports **scripted prototype walkthrough counts (`n = 0` human participants)** derived deterministically from the click/input event handlers in [`docs/design/mocks/onboarding-comparison.html`](../design/mocks/onboarding-comparison.html#L689). They verify mechanical path length and typing volume in the mock and **must not** be treated as human completion rates, timings, or error rates.

- **Exact counting rules in `#1018`:** Every enabled button or `<summary>` click inside `#app` (except `Reset`) increments `state.actions` by `1` ([click handler](../design/mocks/onboarding-comparison.html#L689)). Typing into any distinct text field increments `state.actions` by `1` per fill focus plus `1` per character in `state.typed` ([input handler](../design/mocks/onboarding-comparison.html#L714)). Clicking `Use sample text` (`[data-sample]`) increments `state.actions` by `1` and `state.typed` by `sample.length` ([`onClick`](../design/mocks/onboarding-comparison.html#L649)). Note that `tap` in `#1018` includes `Skip remaining` (1 click from any card to review) and `More details (optional)` on the review card for free-text goal/level/exercises.

#### Scripted prototype walkthrough counts (`n = 0` human participants)

| Scenario | `tap` actions | `tap` typed | `tap` endpoint | `tap + AI` actions | `tap + AI` typed | `tap + AI` endpoint | Reproducible scripted path (`onboarding-comparison.html`) |
|---|---:|---:|---|---:|---:|---|---|
| **`novice`** | **4** *(7 via card-by-card `Skip`)* | **0** | `confirmed` | **4** *(0 typed if tapped; **4 / 51** via `sample`)* | **0** *(or **51** via `sample`)* | `confirmed` | **Tap:** `New to the gym` (1) → `Next` (2) → `Skip remaining` (3) → `Confirm and open chat` (4). **Tap + AI (sample):** `Use sample text` (1, +51 chars) → `Send` (2) → `Skip remaining` (3, wait `700 ms`) → `Confirm and open chat` (4). |
| **`lifter`** | **13** | **52** | `confirmed` | **4** *(7 via card-by-card `Skip`)* | **107** | `confirmed` | **Tap:** `Back after a break` + `Next` (2) → `Strength` + `Next` (4) → `Skip` sessions (5) → `120 min` + `Next` (7) → `Skip` days (8) → `More details` (9) → fill `Goal` `"Deadlift 150 kg"` (10, +15) → fill `Level` `"Used to deadlift 125 kg"` (11, +23) → fill `Exercises` `"Push pull legs"` (12, +14) → `Confirm and open chat` (13). **Tap + AI:** `Use sample text` (1, +107 chars) → `Send` (2) → `Skip remaining` (3, wait `700 ms` for all 6 extracted fields) → `Confirm and open chat` (4). |
| **`weekend`** | **7** *(8 if picking `Sat`+`Sun`; 2 via `Skip remaining`)* | **0** | `started-without-details` *(or `confirmed`)* | **5** *(4 if offer left unclicked)* | **14** | `confirmed` | **Tap:** `Skip` × 4 steps to `days` (4) → `Not sure` (5) → `Review` (6, opens `empty` card because `hasValue("days")` is false for `"unsure"`) → `Start without details` (7). **Tap + AI:** `Use sample text` (1, +14 chars) → `Send` (2) → `Skip remaining` (3, wait `700 ms` for weekend offer) → `Leave out` (4) → `Confirm and open chat` (5). |
| **`overlap`** | **10** *(11 via card-by-card `Skip`)* | **16** | `confirmed` | **6** *(9 via card-by-card `Skip`)* | **30** | `confirmed` | **Tap:** `Skip` × 2 (2) → `2` sessions (3) → pick `Climbing` in `overlapBox` (4) → `Next` (5) → `Skip remaining` (6) → `More details` (7) → fill `Goal` `"Stronger fingers"` (8, +16 chars) → pick `Climbing` in inline `overlapBox` (9) → `Confirm and open chat` (10). **Tap + AI:** `Use sample text` (1, +30 chars) → `Send` (2) → `Skip remaining` (3, wait `700 ms`) → pick sport for `Goal` (4) → pick sport for `Sessions` (5) → `Confirm and open chat` (6). |
| **`unavailable`** | **8** | **0** | `confirmed` | **11** *(`Continue by tapping`)* or **5** *(`Retry` succeeds)* | **37** | `confirmed` | **Tap:** `Skip` × 2 (2) → `3` + `Next` (4) → `60 min` + `Next` (6) → `Skip` days (7) → `Confirm and open chat` (8). **Tap + AI (`Continue by tapping`):** `Use sample text` (1, +37 chars) → `Send` (2, wait `900 ms` failure) → `Continue by tapping` (3, returns to step 0) → `Skip` × 2 (5) → `3` + `Next` (7) → `60 min` + `Next` (9) → `Skip` (10) → `Confirm` (11). **Tap + AI (`Retry`):** `Use sample text` (1, +37) → `Send` (2, wait `900 ms`) → `Retry` (3, wait `700 ms`) → `Skip remaining` (4) → `Confirm` (5). |

- **Cross-reference to `#1011` synthetic baseline ([`onboarding-baseline.md`](onboarding-baseline.md#L48)):** `#1011` measured 6 Playwright runs through the live 4-card AI chat onboarding (`About you`, `Goals`, `Level`, `Schedule` + `Add another sport?` + `Summary` + confirm): **Beginner** (`9 actions, 35 chars, 1 wait, 2 reads`), **Two sports** (`11 actions, 0 chars, 1 wait, 0 reads`), **All skipped** (`7 actions, 0 chars, 1 wait, 0 reads`), **Experienced lifter** (`11 actions, 198 chars, 1 wait, 4 reads`), **Later skips** (`8 actions, 120 chars, 1 wait, 1 read`), and **Reload** (`9 actions, 15 chars, 1 wait, 1 read`). Those `#1011` runs are compared side-by-side rather than merged with `#1018` because `#1011` starts from the sport-selection screen over 4 free-text cards with fixed pytest readers (`FakeReader`), whereas `#1018` starts inside the Gym (or Gym + Climbing) 5-question flow with chip taps, `Skip remaining`, and simulated samples.

#### Paired human participant summary per task (Current evidence: `n = 0`)

| Task / Scenario | `n` paired | `tap` completion rate | `tap + AI` completion rate | `tap` median actions | `tap + AI` median actions | `tap` median time (s) | `tap + AI` median time (s) | Incorrect sim confirm rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `novice` | 0 | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| `lifter` | 0 | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| `weekend` | 0 | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| `overlap` | 0 | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| `unavailable` | 0 | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| **Overall (both routes)** | **0** | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |

### 4. Decision rubric and reproducible verdict

Per `#1019` AC 4, the decision rule is fixed before human data arrives:

- **Per-task criterion:** Require a **higher completion rate OR fewer median actions** for `tap + AI` vs `tap`.
- **Overall cross-route criterion:** Across both routes, require **no regression** in completion rate, incorrect confirmation rate, or median 5-point trust score for `tap + AI` vs `tap`.
- **Incomplete-evidence rule:** Incomplete evidence is **Inconclusive**.
- **Decision authority:** **The owner decides on a pilot.** This research document decides nothing and changes no PRD or ADR.

| Rubric check | Required threshold (`tap + AI` vs `tap`) | Observed human evidence (`n = 0`) | Check outcome |
|---|---|---|---|
| Per-task `novice` | Higher completion rate **or** fewer median actions | `n = 0` (`Pending` human completion & actions) | **Incomplete → Inconclusive** |
| Per-task `lifter` | Higher completion rate **or** fewer median actions | `n = 0` (`Pending` human completion & actions) | **Incomplete → Inconclusive** |
| Per-task `weekend` | Higher completion rate **or** fewer median actions | `n = 0` (`Pending` human completion & actions) | **Incomplete → Inconclusive** |
| Per-task `overlap` | Higher completion rate **or** fewer median actions | `n = 0` (`Pending` human completion & actions) | **Incomplete → Inconclusive** |
| Per-task `unavailable` | Higher completion rate **or** fewer median actions | `n = 0` (`Pending` human completion & actions) | **Incomplete → Inconclusive** |
| Overall completion rate | No regression (`tap + AI` ≥ `tap`) | `n = 0` (`Pending`) | **Incomplete → Inconclusive** |
| Overall incorrect confirmation rate | No regression (no false/unassigned confirmations) | `n = 0` (`Pending`) | **Incomplete → Inconclusive** |
| Overall median 5-point trust score | No regression (`tap + AI` ≥ `tap`) | `n = 0` (`Pending`) | **Incomplete → Inconclusive** |
| **Overall Verdict** | All checks populated & evaluated | **`n = 0` human participants** | **Inconclusive (Owner decides on pilot)** |

## Recommendations for this project

- **Keep the study open and make no product or requirement change yet:** With `n = 0` consenting human testers and an **Inconclusive** verdict, do not revise [PRD 0018](../prd/0018-onboarding-consent.md) (carrying forward [PRD 0015](../prd/0015-ai-training-companion.md#L202) F6, F20, F21) or [ADR-0042](../adr/0042-onboarding-consent.md) (inheriting [ADR-0028](../adr/0028-athlete-profile-and-ai-onboarding.md#L30)), and do not ship tap-only or a new pilot without an explicit owner decision.
- **Unblock Phase A and Phase B with 6+ consenting first-time testers:** Start local Design Studio (`make design-studio port=8021`) and open `http://127.0.0.1:8021/mocks/onboarding-comparison.html?chrome=0` (or with scenario/variant query params) on mobile (`390×844`) and desktop (`1440×900`) across both themes, following the AB/BA counterbalanced schedule in §1 and the silent-before-interview protocol in §2.
- **Record `tap` vs `tap + AI` failure recovery and sport disambiguation carefully:** Scripted counts show that `tap + AI` saves actions on multi-fact input (`lifter`: 4 vs 13; `overlap`: 6 vs 10) when simulated extraction works, but costs more actions (`11` vs `8`) if AI fails and the user falls back to `Continue by tapping`. Human sessions must verify whether first-time testers notice [`overlapBox`](../design/mocks/onboarding-comparison.html#L209), [`offerBox`](../design/mocks/onboarding-comparison.html#L230), and `More details` without prompting.

## Open questions

- **Human completion time and action counts:** How fast do unassisted first-time testers complete `novice`, `lifter`, `overlap`, `weekend`, and `unavailable` in `tap` vs `tap + AI`, and do their real action counts match the scripted walkthroughs in §3? (To be settled by running the §1–§2 study with `n ≥ 6` testers.)
- **Trust, recall, and incorrect confirmations:** Do testers understand what is saved vs deleted on confirm, do they trust simulated suggestions equally across both variants on the 5-point scale, and do any testers confirm unassigned `overlap` facts or unwanted suggestions? (To be settled by Phase A + Phase B human sessions.)
- **Live-model extraction quality vs `#1018` simulated samples:** `#1018` displays fixed simulated samples without reading typed text ([`onboarding-comparison.html`](../design/mocks/onboarding-comparison.html#L12)). How accurately do live onboarding prompts extract multi-fact introductions (`lifter`), tentative days (`weekend`), and multi-sport splits (`overlap`) compared with `#1018`'s samples? (To be settled separately against independently scored eval examples before any production pilot.)
- **Carry-over questions from `#1011`:** Why did the single-thread trial in [`onboarding-baseline.md`](onboarding-baseline.md#L44) repeat an unsupported reply, does a confirmed log appear identically in History after re-login, and can a beginner act on the resulting plan/example independently?

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| [`docs/design/mocks/onboarding-comparison.html`](../design/mocks/onboarding-comparison.html) | First-party comparison prototype (`#1018`, `Tap` vs `Tap + AI`, 5 scenarios, state machine) | 2026-12-30, commit `f61cdb40` |
| [`docs/design/README.md`](../design/README.md#L78) | Design map entry for `#1018` (owner-approved 2026-12-30, option A) | 2026-12-30, commit `f61cdb40` |
| [`docs/research/onboarding-baseline.md`](onboarding-baseline.md) | First-party synthetic baseline research (`#1011`) | 2026-12-28 (read 2026-12-30) |
| [`docs/prd/0018-onboarding-consent.md`](../prd/0018-onboarding-consent.md) | Current Approved PRD (carrying forward [PRD 0015](../prd/0015-ai-training-companion.md#L197) `F1`, `F2`, `F6`, `F20`, `F21`) | 2026-12-30 |
| [`docs/adr/0042-onboarding-consent.md`](../adr/0042-onboarding-consent.md) | Current Accepted ADR (inheriting [ADR-0028](../adr/0028-athlete-profile-and-ai-onboarding.md#L30) `skip` rule, confirm & prose deletion) | 2026-12-30 |
