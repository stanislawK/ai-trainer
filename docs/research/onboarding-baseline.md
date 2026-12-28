# Research — First useful actions after onboarding

| | |
|---|---|
| Ticket | #1011 |
| Read on | 2026-12-28 |
| Feeds | PRD 0015 F1, F2, F6, F20, F21 and ADR-0028 |

## Questions

1. Does a detailed introduction change the next Gym question or fill later fields?
2. Which first tasks reach a visible result after confirmation?
3. How much input does each path take?

## Findings

### 1. What changes after a detailed introduction?

Same introduction in two fresh Gym accounts, once per variant. Both sent this text on About you. The [fixture reader](../../tests/onboarding_support.py#L150) returned age 31, height 178 cm and weight 73 kg for this input. The [sport fixtures](../../tests/unit/test_ai_onboarding_sport_routes.py#L35) supplied separate results for level and schedule.

> I am 31, 178 cm, 73 kg. I want a 150 kg deadlift. I deadlift 125 kg on push pull legs, four days a week for 120 minutes.

**Next prompt.** Before any later choice, 2/2 showed “What are you training for in the gym?” on `/onboarding/gym/goals`. The [Gym question](../../src/ai_trainer/web/templates/components/sport_copy.html#L10) appears even when the introduction contains a goal.

**Summary omissions.** Both summaries retained the three personal measurements. These are the visible form values before confirmation, with one run per row. The [summary tests](../../tests/unit/test_ai_onboarding_sport_routes.py#L218) cover the corresponding fields.

| Variant | Goal | Level | Exercises | Sessions per week | Minutes | Gym marked skipped |
|---|---|---|---|---|---|---|
| Later skips | Empty | Empty | Empty | Empty | Empty | Yes, 1/1 |
| Repeated | Deadlift 150 kg | Deadlift 125 kg | Push pull legs | 4 | 120 | No, 0/1 |

The skipped variant made one read. The repeated variant made four. The [skip rule](../adr/0028-athlete-profile-and-ai-onboarding.md#L30) starts no read. This comparison measures the effect of answering separate cards with a fixed reader. The reader was given only personal fields for the introduction, so the result cannot establish what a live model would extract.

### 2. What could the athlete do in chat?

Each of six accounts tried all three tasks in order. The first started in the chat reached from confirmation. For each subsequent task the browser opened a fresh conversation at `/c/new` to isolate the scripted replies. The [chat fixture](../../tests/chat_support.py#L795) supplied the intents and outputs below. Each task had six attempts, one per path.

| Task and message | Observable endpoint | Result |
|---|---|---|
| Usable session — “Open a gym session I can do today.” | Open a workout with exercises and doses ready to follow | Unsupported, 6/6. The [request_plan route](../../src/ai_trainer/application/reply/shared.py#L254) returned “I can't do that one yet.” No session opened. |
| Example — “Show me an example squat set.” | See a concrete example in the reply | Visible, 6/6. The scripted training answer displayed “Example: squat 3 sets of 5 reps.” This checks [answer delivery](../../tests/unit/test_chat_reply_route.py#L164). |
| Verified log — “5x5 squat at 100kg, then 3 sets of pull-ups” | Confirm the draft and recover its contents after a reload | Verified in the fixture, 6/6. The [Gym extraction](../../tests/unit/test_chat_gym_draft.py#L39) produced a card. After Confirm and reload, chat showed two exercises on Fri 2 Oct, squat 5 × 5 at 100 kg and pull-ups 3 sets. |

**Failed attempts.** In the six isolated runs, 0/12 supported attempts failed to reach their endpoint. In an earlier single-thread trial, the example and log each returned the earlier unsupported reply (1/1 each). The example never appeared and there was no Confirm button. Those two failures are separate from the isolated counts. The [reply replay path](../../src/ai_trainer/application/reply/turn.py#L74) can reuse saved replies. The trial did not establish the cause.

For each confirmed log, a separate user-scoped [draft read](../../tests/chat_support.py#L454) returned confirmed status, a session ID and the expected payload. The [in-memory confirm](../../tests/chat_support.py#L592) assigns that ID itself. A separate [PostgreSQL check](../../tests/integration/test_session_draft_repository.py#L373) passed 1/1 for a synthetic climbing log, reading the session and source rows. The [Gym reload test](../../tests/unit/test_chat_gym_draft.py#L300) passed 1/1. Neither check establishes that these six browser logs appeared in History.

### 3. What did each path cost in input?

On 2026-12-28, six independent synthetic accounts each reached chat once, 6/6. The [mobile fixture](../../tests/e2e/conftest.py#L37) sets 390 × 844. The [browser sequence](../../tests/e2e/test_onboarding_to_chat.py#L23) supplies the navigation. The replay used Chromium, Europe/Warsaw, an intercepted local test origin, the [active user and frozen clock](../../tests/unit/test_ai_onboarding_route.py#L98), and local static assets. Only the test origin was served. No paid calls or athlete data transfers.

Count one action per click, text fill, deliberate navigation or reload. Start on the sport card and stop at chat. A fill counts once, with every character including spaces counted separately. Corrections count changes to earlier answers. Waits count automated summary or reply streams, one per request. Reads count background reader calls separately. Page loads and selector checks are excluded. These counts describe the scripted actions, with no elapsed times inferred from them. The [summary stream](../../src/ai_trainer/web/templates/partials/onboarding/summary.html#L27) and [reader calls](../../tests/onboarding_support.py#L157) identify the two kinds of work.

| Path, one run each | Actions | Characters | Corrections | Waits | Reads | Chat reached |
|---|---:|---:|---:|---:|---:|---|
| Beginner | 9 | 35 | 0 | 1 | 2 | 1/1 |
| Two sports | 11 | 0 | 0 | 1 | 0 | 1/1 |
| All skipped | 7 | 0 | 0 | 1 | 0 | 1/1 |
| Experienced lifter | 11 | 198 | 0 | 1 | 4 | 1/1 |
| Later skips | 8 | 120 | 0 | 1 | 1 | 1/1 |
| Reload | 9 | 15 | 0 | 1 | 1 | 1/1 |

On each path the task attempts added 2 actions, 34 characters and one wait for the session request, 3 actions, 29 characters and one wait for the example, and 5 actions, 43 characters and one wait for the log. All had zero corrections. The log count includes confirmation and verification by reload. The example and log each include navigation to a new conversation. These are increments to the table above, using the [chat composer](../../src/ai_trainer/web/templates/partials/chat/composer.html) and [confirmation row](../../src/ai_trainer/web/templates/partials/chat/draft_confirmed.html).

**Silent human timings** — zero participants, no durations. **Interviews** — zero participants, no feedback. The [browser script](../../tests/e2e/test_onboarding_to_chat.py#L23) measures navigation without a human observer.

#### Replay

For the fresh demo, run `make seed s="fresh" open=1` on a running checkout and start at `http://localhost:8000/onboarding/sport`. The [fresh scenario](../../scripts/seed/scenarios/accounts.py#L39) starts with an active account before onboarding. Compare the all-skipped Gym sequence below for a demo without reader calls. Use the local fixtures for answered cards and chat tasks.

For the synthetic runs, use a fresh [test athlete](../../tests/unit/test_ai_onboarding_route.py#L98) and browser context per row. Mount the static directory and intercept browser requests into the same signed-in test client. Use [FakeReader](../../tests/onboarding_support.py#L150) with the mappings below. Replace the [default chat registration](../../tests/unit/test_ai_onboarding_route.py#L113) before creating the client. A second registration leaves the default routes first. Use [include_chat](../../tests/chat_support.py#L1079) with an in-memory draft store, the selected sports in the profile, Gym as the question sport and scripted intents `request_plan`, `ask_training_question`, `log_session` for Gym. Supply the example answer above and [SQUAT_AND_PULL_UPS](../../tests/unit/test_chat_gym_draft.py#L39). The browser receives completed stream bodies from the local client.

In pytest, save the original function once before the case loop. For each row, create fresh services as described above, then install the wrapper before iterating the athlete fixture. Pytest restores the binding at teardown.

```python
from tests.unit import test_ai_onboarding_route as onboarding

mount = onboarding.include_chat  # Save once, outside the loop.


# Inside each case, after creating conversation, drafts and profile
def include(app, templates):
    return mount(
        app,
        templates,
        conversation=conversation,
        drafts=drafts,
        profile=profile,
        question_sport=ScriptedQuestionSport(sport="gym"),
    )


monkeypatch.setattr(onboarding, "include_chat", include)
athletes = onboarding._athlete(reader=FakeReader(REPLIES.get))
```

1. Choose Gym. In order, answer About you, Goals, Level and exercises, and Schedule. Each answer uses a fill and Send. Use Skip for each empty step. Follow the [sport card order](../../tests/unit/test_ai_onboarding_sport_routes.py#L141).
2. **All skipped** uses four Skips. **Two sports** starts with Climbing, skips all four, chooses Gym on Add another sport? and skips all three Gym cards. The [two-sport spec](../../tests/e2e/test_onboarding_to_chat.py#L23) checks this order.
3. **Beginner** skips the first two, sends “I am new” for level and “Twice a week for 30 minutes” for schedule. Return Beginner, 2 sessions and 30 minutes from the [reader](../../tests/onboarding_support.py#L157).
4. **Experienced lifter** sends the introduction above, then “Deadlift 150 kg”, “Deadlift 125 kg, push pull legs” and “Four days a week for 120 minutes”. Return the goal text, then [LEVEL_READ and SCHEDULE_READ](../../tests/unit/test_ai_onboarding_sport_routes.py#L35). **Later skips** sends the same introduction and skips all three Gym steps.
5. **Reload** skips About you, sends “Deadlift 150 kg” with the same goal result, then reloads on `/onboarding/gym/level` before skipping level and schedule. Check the [resumed step](../../tests/unit/test_ai_onboarding_sport_routes.py#L196) and goal on the summary.
6. Select No, show my summary. Wait for the editable form, record the values and press Looks right, build my plan. Check chat at `/` and the confirmed account. Run the three messages in section 2, using the [chat routes](../../src/ai_trainer/web/chat/thread.py#L144). Confirm the log, reload, and compare the displayed row and stored payload.

## Recommendations for this project

- Keep the next question and summary fields as separate observations when comparing F20 and F21. Section 1 shows why the prompt alone cannot measure retained facts. [PRD 0015](../prd/0015-ai-training-companion.md#L203)
- For F1 and F2, record the first visible result and the independent save check separately. Section 2 distinguishes a scripted answer, a confirmed draft and a database row. [PRD 0015](../prd/0015-ai-training-companion.md#L197)

## Open questions

- How long does each path take without coaching? Time silent attempts first, then collect interview feedback separately.
- Which details would a live reader retain from the introduction? Compare step outputs with independently scored examples before drawing conclusions about extraction.
- Why did the earlier thread repeat the unsupported reply? Reproduce with separate message IDs and inspect the saved replies for each turn.
- Does the same log appear in History after a new sign-in? Repeat with an isolated database and compare the History entry with the confirmed draft.
- Can a beginner use the example or the logged workout independently? Observe a separate usability trial.

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| [PRD 0015](../prd/0015-ai-training-companion.md#L197) and [ADR-0028](../adr/0028-athlete-profile-and-ai-onboarding.md#L28) | Project requirements and design | 2026-12-28 |
| [Browser fixtures](../../tests/e2e/conftest.py#L37) and [onboarding sequence](../../tests/e2e/test_onboarding_to_chat.py#L23) | First-party test code and six local browser observations | 2026-12-28, checkout d56c864f |
| [Onboarding route](../../tests/unit/test_ai_onboarding_route.py#L98) and [reader](../../tests/onboarding_support.py#L150) | First-party synthetic account and fixed replies | 2026-12-28, checkout d56c864f |
| [Chat fixtures](../../tests/chat_support.py#L795) and [Gym log](../../tests/unit/test_chat_gym_draft.py#L39) | First-party scripted responses and reload check | 2026-12-28, checkout d56c864f |
| [Session repository test](../../tests/integration/test_session_draft_repository.py#L373) | First-party PostgreSQL verification | 2026-12-28, checkout d56c864f |
