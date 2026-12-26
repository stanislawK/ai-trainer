# ADR 0034 — Lean evaluation

| | |
|---|---|
| Status | Accepted |
| Date | 2026-10-30 |
| Related | PRD-0010 (G3, G6, G15), ADR-0008, ADR-0009 (supersedes invariants 1–2 and the per-change baseline gate), ADR-0013, ADR-0018, ADR-0020 (supersedes invariant 6's calibrated-before-active rule), ADR-0026 |

## Context

ADR-0009 gates every prompt, model, router or threshold change on a full eval run:
- cases written first;
- datasets of 20–45 mostly synthetic cases;
- repeats, an LLM judge, and a committed baseline with no regression.

ADR-0020 adds a calibrated baseline before any Jev set goes live.

The owner's verdict on 2026-10-30: this is too slow and too costly for how much is left to build, and the synthetic cases can be far from real use. The first real gym session failed in ways no dataset case covered: a band colour, "each side", an invented "4 × 10".

We still need to check that a change does what was intended. But the check should be fast and cheap, start from real chats, and grow from athletes' feedback instead of from guessed edge cases.

## Decision

**Smoke sets are the gate.**
- **What one is:** each template and each decision set has `evals/smoke/<id>.yaml`, about 5–10 cases.
- **Where cases come from:**
  - mostly cut from [field transcripts](../../evals/field/README.md), each case's `metadata.field` naming its transcript;
  - synthetic cases only for a reported bug or a safety rule;
  - until a template has a transcript behind it, about 5 cases taken from its existing dataset, replaced as real chats arrive (owner-directed 2026-10-31, to spend as little as possible on them).
- **Grading:** in code only, with the existing evaluators: schema validity, the fields that matter, and no value the message didn't give.
- **Runs:** one per case, with no repeats and no judge. `uv run ai-trainer-evals smoke <id>` runs one set, and `smoke --all` runs every set.
- **Passing:** every case passes, or is listed under `known_gaps` with a ticket number.

**What a change needs.** A change to a template, a model ID, provider routing, the router or a threshold:
1. adds or updates its smoke cases in the same change;
2. passes its smoke set;
3. shows the run's output at the ticket's review gate.

There is no eval-first ordering, no separate comparison gate and no baseline promote per change.

**Full runs.** The existing datasets, with repeats, `LLMJudge` and baselines, stay as the full suite. They run only when the owner asks, for example before a release. A model swap compares the models on the smoke sets, one run per case. `--promote` still writes a baseline, as a reference rather than a gate.

**Safety stays strict.** The `wellbeing_or_injury` and safety-screen cases (G3) are a smoke set that always runs with its judge and must pass. This is the one place a judge is mandatory per change.

**Jev thresholds.**
- **New sets:** a new decision set starts at a conservative threshold, so it abstains more and asks on a card more often.
- **Its smoke set:** at least 5 labelled cases.
- **Tuning:** thresholds move later from feedback (below), recorded in `Settings` with the evidence in the PR. Calibration on a large dataset is no longer needed before a set goes live.

**Feedback events.** `feedback_events` is a user-owned table (`user_id` CASCADE) holding one content-free row per signal:
- **Columns:** `kind`, `template_id`, `template_version`, `draft_id` (an opaque link, #806), `fields` (`text[]`), `created_at`.
- **Kinds:** `draft_edited`, `draft_discarded`, `session_undone`, `choice_answered`, `decision_overridden`, `howto_flagged` (ADR-0031, #593), `picture_flagged` (ADR-0031 *Picture on the card*, #644). `decision_overridden` means the athlete picked something other than Jev's choice. `picture_flagged` carries no template and no fields.
- **No text:** no message text and no values.

**Review loop.** A monthly owner review reads the counts per template and field (`uv run ai-trainer feedback-report`), picks the patterns, and turns the matching chats into field transcripts and smoke cases. These come from the owner's or consenting accounts, anonymised (ADR-0009 invariant 5).

### Invariants

1. A template, model, routing, router or threshold change passes its smoke set, and the safety set when it touches routing or replies, in the same change.
2. Smoke cases are graded in code, run once, and need no judge, except the safety set and a set whose template rewrites safety-relevant text for athletes (`exercise.simple_howto`, ADR-0031), which always runs with its judge (amended 2026-11-22).
3. pytest never calls a real model, and evals never run in the default CI (ADR-0009 invariant 4 stands).
4. The judge, when used, is explicit, goes through OpenRouter and differs from the model under test (ADR-0009 invariant 3 stands).
5. No real user data enters a transcript or a case without consent and anonymisation (ADR-0009 invariant 5 stands). `feedback_events` holds no message text or values.

## Alternatives considered

- **Keep ADR-0009 and just trim the datasets.** A promote per change and a judge per run would still cost the most time.
- **No evals until there are users.** Then nothing would show that a prompt still does what was intended, and the invented-reps class of bug would ship silently.

## Consequences

- `/tune-prompt` becomes the smoke loop: cases, change, run, show. The full-run steps move to a "Full run" section. `/add-decision` drops calibration before activation. `.claude/rules/llm.md` and `CLAUDE.md` follow.
- ADR-0026 still picks models on measured latency, cost and evals. A model swap is compared on the smoke sets, once per case, and is no trigger for a full run.
- The CLI gains `smoke` and `feedback-report`. The existing `run` and `--promote` stay as they are.
- Owner-directed 2026-10-31, at #394, how `feedback_events` rows are written:
  - `draft_edited.fields` holds the names of the fields the edit changed (`reps`, `rpe`), found by comparing the draft before and after, never from typed text. A payload field is named by its key, one list level deep, so a gym row's `reps` is `reps`. An edit that changes nothing writes no row.
  - `draft_discarded` and `session_undone` write one row on the transition only, so a repeated request writes none. Their `template_id` and `template_version` are the draft's own ([ADR-0022](0022-training-session-schema.md)), NULL for a draft made before drafts kept them.
  - `choice_answered.fields` is the question's purpose (`sport`, `reading`, `same_session`), never the option picked. Its template is the extraction the answer produced, or the draft's own for a same-session answer.
  - Field names are schema field names. A sport's payload must not use athlete-typed text as a key, or `fields` would carry it.
  - Recording is best effort: a failed write is logged by its error type and never fails the athlete's action.
  - `feedback-report` reads every user's rows without who made them. The `kind` check admits `decision_overridden` now so adding it later is no contract step; nothing writes it until the Jev pick.
- G6 in PRD 0010 is reworded to match. The "eval dataset and committed baseline per capability" acceptance criterion becomes a smoke set per capability.
- ADR-0009 invariants 1–2 and ADR-0020 invariant 6 are marked Superseded-in-part once this ADR is Accepted.
- Owner-directed amendment, 2026-11-02, at [#421](https://github.com/stanislawK/ai-trainer/issues/421)'s plan gate: a new specialist's smoke sets may also use questions worded by the Approved PRD's acceptance criteria and flows, until field chats replace them. Such a case names its source in `metadata.prd`. History fixtures and real questions still come from `evals/field/` first. The first use is `gym.answer`, `question_sport` and two `router` cases. A one-intent router case may list `metadata.acceptable_kinds` for kinds the app treats alike, as `ask_training_question` and `request_report` are for a gym question (ADR-0008).
- Owner-directed amendment, 2026-11-23, at [#622](https://github.com/stanislawK/ai-trainer/issues/622): the #421 rule also covers new scope in an existing template's smoke set. Scope a PRD adds before any field chat covers it may carry cases worded from that requirement's acceptance criteria, each naming the requirement in `metadata.prd`. Those cases stand apart from the rule that field cases are the majority, which still holds between field cases and reported-bug cases. Field chats replace them as they arrive. The first use is `gym.extract` v6's five B41 cases (stretching, a stretch each side, a class, a treadmill, no effort word).
- Owner-approved amendment, 2026-11-22, at [#589](https://github.com/stanislawK/ai-trainer/issues/589)'s plan gate: invariant 2 also admits a judge on `exercise.simple_howto`, whose template rewrites catalogue instructions for beginners, so whether every safety and form cue survives and nothing was added is judged, as ADR-0031 asks. `smoke.py` holds the judged sets as a closed list (`JUDGED_SMOKE_IDS`), and each of them must hold its judge. Length and new digits stay graded in code. It changes no other Decision or Invariant.
- Owner-directed amendment, 2026-11-06, at [#428](https://github.com/stanislawK/ai-trainer/issues/428)'s plan gate: an answer case may carry knowledge-base passages for `search_knowledge` to return. Until a field chat cites the knowledge base, those passages may be written for the case. Such a case says so with `metadata.knowledge_source: synthetic`, and its question still names its source in `metadata.prd`. The first field chat that cites a source replaces them. Such a case grades the source titles the reply showed with `expect.cites`, read as the app reads them. The first use is `gym.answer` v2. To stay at 10 cases there, three overlapping #421 cases were folded into the others.
- Amended by [ADR-0037](0037-machine-photos-and-athlete-machines.md), accepted 2026-11-30 from the owner-reviewed machine-photo plan (PRD 0014 B47–B50): a smoke set for `gym.machine_read` holds only the owner's own machine photos, with no people in frame, re-encoded through the route's Pillow step, under `evals/smoke/`; never in `evals/field/`. A content-free feedback event records when the athlete changes the machine on the draft card or picks another on the card, to tune the match threshold and `machine_pick`.
- Owner-directed amendment, 2026-12-08, at [#680](https://github.com/stanislawK/ai-trainer/issues/680)'s plan gate: until owner-captured gym photos arrive, `evals/smoke/gym.machine_read/` may hold owner-confirmed openly licensed Wikimedia Commons machine photos (re-encoded through `PillowPhotoReencoder`, no EXIF/ICC metadata, no people in frame) as interim stand-ins, replaced once owner photos are supplied.
- Amended, 2026-12-22 ([ADR-0038](0038-agent-production-read-access.md), `Accepted`): invariant 5 also requires that any chat export returns only the token owner's own chats within the ADR-0021 retention window, and any later store of chat text falls under ADR-0038's owner-only allow-list and ADR-0021's retention and purge controls (on-read `conversation_retention_days` filter, daily `ai-trainer purge-conversations` hard delete, and `ON DELETE CASCADE` on account deletion).
- Owner-approved amendment, 2026-12-24, at [#806](https://github.com/stanislawK/ai-trainer/issues/806)'s plan gate: `feedback_events` gains nullable `draft_id`, set on `draft_edited`, `draft_discarded` and `session_undone`. It is keyed `(draft_id, user_id)` to `session_drafts` with `ON DELETE SET NULL (draft_id)`, so an event names only its own user's draft. It is an opaque ID, so invariant 5 holds: a row still has no text and no value. When the purge deletes the draft (ADR-0021), the event stays for the monthly report, with no link. A sport change clears the link too: an earlier edit corrected the proposal it replaces. Existing rows keep NULL.
- Owner-approved amendment, 2026-12-26, at [#986](https://github.com/stanislawK/ai-trainer/issues/986)'s plan gate: eval spend is limited and recorded. `run` and `smoke` require `--max-usd`, start no new model call once the provider-reported cost reaches it or after the first 402, and work on at most 4 cases at once, so calls in flight can pass the limit. Every model they call, the judge and Jev included, is counted, and the report records calls and cost per model; a call with no reported cost is unpriced, never $0. A stopped run writes no baseline. `smoke` now writes a gitignored report, `evals/reports/smoke/<id>.json`, which also holds the last recorded cost shown before a run. This changes `run`, which the Consequences above say stays as it is; `--promote` is otherwise unchanged. It changes no other Decision or Invariant.
- Owner-directed amendment, 2026-12-26, at [#987](https://github.com/stanislawK/ai-trainer/issues/987): a model swap compares smoke sets, one run per case, and full datasets run only when the owner asks. This replaces the first version's full run before every model swap (*Full runs* and *Consequences* above). `gym.extract` now has 8 real cases of 9, and `router` 3 of 10. Synthetic cases a smoke set no longer needs move to the full dataset, so what only they cover (for `gym.extract`: circuits, machine settings, stretches and machine names) is checked only by a full run.
