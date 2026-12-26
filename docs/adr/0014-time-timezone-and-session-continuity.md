# ADR 0014 — Time, timezone and session continuity

| | |
|---|---|
| Status | Accepted |
| Date | 2026-09-16 |
| Related | PRD-0001 (G9, B15, B16), ADR-0003, ADR-0004, ADR-0008, ADR-0015 |

## Context

Logging is conversational, so most dates arrive relative: "yesterday", "Tuesday", "this morning" (B15). A session also arrives in pieces — "I sent 6b", then "6b+", then "6c" — and whether that is one session or three depends on how far apart the messages were (B16). ADR-0003 lists a `clock` adapter and nothing specifies it; ADR-0004 fixes storage at UTC but says nothing about the athlete's local day (G9). Without this, M1 ships a logger that cannot date what it logs.

## Decision

- **A `Clock` port** in `src/ai_trainer/application/`, with one adapter in `src/ai_trainer/adapters/`. Nothing else reads the wall clock.
- **`User.timezone`** — an IANA name (`Europe/Warsaw`), captured from the browser at onboarding, editable in the profile (F6), falling back to UTC when the browser offers nothing.
- **The current date is injected, not fetched.** Every user-facing template's deps model carries `today`, `now_local` and `timezone` (ADR-0008). A date tool does not appear in the app's own pipeline: injection is deterministic, costs no extra call and is testable with a frozen clock. `current_datetime` is exposed as an MCP resource for external clients only (ADR-0010).
- **Extraction output is always absolute.** Alongside `occurred_on`, the extraction templates return `date_source`: `stated`, `relative` or `assumed_today`.
- **Session continuity** — a new log is compared with the athlete's most recent session in the same sport:

| Gap since the last activity | Behaviour |
|---|---|
| within `session_merge_window_min` (settings) | offered as an addition to that session on its draft card |
| same local day, beyond the window | a choice card asks: the same session, or a new one (ADR-0015) |
| a different local day | a new session, no question |

- **Tests** freeze the clock through a fake `Clock`. Midnight boundaries, DST transitions and a message sent at 01:00 about "yesterday evening" are unit tests and eval cases.

### Invariants

1. No wall-clock read outside the `Clock` adapter — no `datetime.now()`, `date.today()` or `utcnow()` anywhere else.
2. Stored timestamps stay timezone-aware UTC (ADR-0004, invariant 5). The local day is derived from `User.timezone` at the edge and never stored as a naive date.
3. A prompt never receives an unresolved relative expression, and extraction output never contains one.
4. A date that was assumed rather than stated is shown on the draft card and can be changed before saving.
5. Merging two logs into one session, or splitting one, happens only after the athlete confirms.

## Consequences

- `.claude/rules/llm.md` carries the deps rule; `.claude/rules/python.md` carries invariant 1.
- `/add-sport` (step 3) gains a relative-date case in every extraction eval dataset.
- M1. The continuity question needs ADR-0015's choice card, so the two ship together.
- Owner-directed 2026-09-30, ticket #76: onboarding asks for goals before the timezone, so no local day is known yet. At that point a goal's target date counts as in the past only when it is before today in UTC−12, the last place to reach each date. That date comes from `Clock.now()` (`earliest_today` in `application/onboarding.py`). No athlete is told their own today is in the past, and at most one day of "yesterday" gets through for some zones. Steps that come after the timezone is known use `User.timezone`.
- Owner-directed 2026-10-13, at #165's plan gate. Inside the merge window, a log that names another day (`date_source` `stated` or `relative`, with an `occurred_on` other than the session's) never joins: "yesterday I did X", sent minutes after today's log, is its own session. A log assumed to be today does join, so a session that runs past midnight stays one (`joins_day` in `domain/training.py`). The offer is decided when the draft is stored, against the latest *saved* same-sport session, and the confirm checks it again: the session still exists, is in the draft's sport, and the draft still fits its day. Otherwise the confirm saves a session of its own. A log sent before the previous one is confirmed therefore has nothing to join yet; merging it at confirm, without the card having offered it, would break invariant 5. Undo is per log: it removes that log's source row and the activities it brought, and the session goes with its last log. Envelope fields an added log filled where the session had none (duration, RPE, feeling, notes, start time) stay after its undo, since nothing records which log filled them.
- Owner-directed 2026-10-21, at #166's plan gate. Beyond the merge window, "same local day" means the draft's resolved `occurred_on` equals the session's, with no allowance for an assumed date (`continuity` in `domain/training.py`). A log sent at 00:10 that names the evening before ("last night", `relative`) is asked about that evening's session; an unstated log at 00:10 is dated the new day and starts a session of its own with no question. A log that names the day of the latest session, even days later, is asked about too. The question writes nothing (invariant 5): the draft is stored `pending` with `extends_session_id` NULL, and a confirm is refused until the athlete picks. The pick sets or clears `extends_session_id` in the same transaction that answers the question, and the confirm still re-checks the session as above. Changing the draft's sport (#163) drops the open question and runs the check again for the new sport.
- Owner-directed 2026-12-26, with PRD 0015 v1.8: a session has one gym ([ADR-0027](0027-venues-gym-grading-and-device-location.md)), so the gym takes part in continuity, on top of the time and day rules above:

  | Case | Behaviour |
  |---|---|
  | The log names a different gym than the session's | a new session, with no offer and no question |
  | The log names no gym and joins a session that has one | it takes that session's gym, and no gym question is asked; this holds for an offered join and for "the same session" picked on the card |
  | The log has a gym and the session has none | they can join, and the session takes the gym on confirm |
  | The athlete changes the gym on the card after a join was offered or picked | a different gym, or "Outdoors", clears `extends_session_id` in the same transaction as the edit |

  The confirm checks the gym again with the session, sport and day, and otherwise saves a session of its own. When both questions are open, the same-session one comes first, because its answer can settle the gym. Grade scales are read once the gym is known, so "and one 6" sent after a Murall session is a Murall 6. A gym the session took from an added log stays after that log's undo, as the other envelope fields do. Climbs already saved keep the scale they were saved with.
