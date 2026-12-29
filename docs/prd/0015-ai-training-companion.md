# PRD 0015 — AI training companion

| | |
|---|---|
| Product | ai-trainer |
| Version | 1.8 |
| Status | Superseded by [PRD 0017](0017-general-nutrition-scope.md) |
| Date | 2026-12-26 |
| Related | ADR-0001 … ADR-0040 ([index](../adr/README.md)); supersedes [PRD 0014](0014-ai-training-companion.md) v1.5. v1.8, owner-directed 2026-12-26 and edited in place: boards and wall angles (B55) and climbing drills (B56) on climbing logs, a gym's mapped grade shown as an equivalent beside the typed one (B28), one gym per session (B16, B29), and climbing's History delivered as M2h, with M2a and M2h running alongside M2r. Keeps v1.7, owner-directed 2026-12-25 and edited in place (#938): cycling answers from the athlete's own rides (B54), and History, statistics, the weekly report and cited answers for cycling delivered as M2r, after M2c and before M2a, M2b and the rest of M2. Keeps v1.6, owner-directed 2026-12-21: adds opt-in cycling platform integration with Auuki through Intervals.icu (ADR-0040) — per-user OAuth 2.0 connection (B51), on-demand import of completed rides into user-confirmed cycling drafts (B52), confirm-before-push structured cycling workouts to Intervals.icu for Auuki (B53), and a beginner-friendly guided setup card in Settings (F26), delivered as M2c (connection + ride import) and M4c (workout push). Keeps v1.5, owner-directed 2026-11-27 and 2026-11-29 in the [machine-photo plan](https://claude.ai/artifact/Mqumj2R37EoC4yRZKgoAFJ): while logging gym training the athlete can photograph a machine, which is read once and never kept (B47); the app names the machine and the exercise for the athlete to confirm (B48), remembers the athlete's machines across gyms (B49), and shows progress per exercise and machine (B50), with the camera button, machine chip, machine choice card and progress filter (F25), delivered as M2p after M2f. Keeps v1.4, which superseded [PRD 0012](0012-ai-training-companion.md) v1.3. v1.4, owner-directed 2026-11-23: gym covers more than lifting, for athletes with different goals: stretching, mobility, classes and indoor cardio machines (B41), distance with time and pace (B42), circuits with rounds (B43), machine settings (B44), a kind on each goal (B45), and gym answers that weigh goals and limits (B46), delivered as M2f after gym history; and a picture drawn on the card when an exercise has none, shown before review and flaggable (F24, #640). Keeps v1.3 (a non-commercial side project, G17; exercise media embedded from where it is published, F24, G16), which superseded [PRD 0011](0011-ai-training-companion.md) v1.2: gym before other sports, owner-directed 2026-11-01, with gym answers from the athlete's own history (B40). Keeps v1.1's gym exercises after the owner's first real gym session ([field transcript](../../evals/field/gym/2026-10-28-first-gym-session.md)): one canonical name per exercise, history first (B37), measures and bands never invented (B38, B39), exercise cards and media (F23, F24), a sport's own tables (G4), lean evals (G6), admin knowledge upload (B7). Keeps v1.0's install card (F22), v0.9's Europe first (G15) and v0.8's AI onboarding |

## Problem

Amateur athletes with full-time jobs have 3–8 hours a week to train. They can't afford wasted sessions, yet most plans assume a professional's time and recovery. Many of them train more than one sport and have no single view of cumulative fatigue: a hard board session followed by a heavy back day loads the same fingers and pulling muscles twice. They also won't fill in forms, so logging has to be as easy as sending a message. Existing apps are single-sport, form-heavy, or generic chatbots that know neither the athlete's history nor trustworthy training science.

## Goals

- Logging a session is as easy as typing one sentence, and as quick.
- Every athlete gets one cross-sport view of what they did and how loaded they are.
- Training questions get expert, cited answers.
- An athlete can ask how their training is going and get the answer from what they logged.
- Plans fit the time the athlete actually has, and adapt when life gets in the way.
- The tone is supportive and empathetic, never guilt-tripping.
- New sports can be added without reworking the product.
- Real athletes can use it on their phones, and the history they log is never lost.
- A grade means what the athlete's gym means by it.
- The app speaks the units and grades its European athletes use.
- An exercise keeps one name however the athlete words it, so progress on it can be compared week to week.

## Non-goals

- Polish or any language other than English in the interface and replies (v1). Polish text a source already has is stored so search finds it (G5).
- Strava, Garmin or other direct wearable sync. (Opt-in cycling sync via Intervals.icu for Auuki is in scope from v1.6: B51–B53, F26.)
- Native mobile app, and any location use in the background.
- Full support for imperial units and American grade scales (V, YDS) in v1. They are best effort (G15).
- Coach or team features.
- Nutrition.
- Payments.
- Medical advice or diagnosis.
- Login methods other than Google (POC).
- More than one hosted instance: no staging environment, high availability or multi-region setup. The POC runs as one production instance on the owner's domain (G12).

## Personas

- **Kasia — climber-first cross-trainer.** 34, software engineer. Climbs twice a week, goes to the gym once, commutes by bike. Goal: first 7a sport route by spring. Pain: can't tell whether the gym pull day is ruining the climbing.
- **Tomek — gran fondo cyclist.** 41, project manager with two kids. 6 hours a week, one fixed long ride on Sunday. Goal: finish a 200 km gran fondo in June. Pain: weekday sessions get cancelled and the plan falls apart.
- **Ola — gym-focused climber.** 28, nurse on shifts. Builds strength in the gym to support bouldering. Goal: a pull-up with +10 kg and a first 6C boulder. Pain: shifts change weekly, and generic plans assume fixed training days.

## Product shape and must-have UX

- A chat-first web app, server-rendered, designed mobile-first for a phone browser and installable to the home screen. The app shows the athlete how to install it, so nobody has to know where the browser hides that option.
- A calm, glassy look in the spirit of Apple's Liquid Glass. Dark theme by default, with an equal light theme; each browser remembers the athlete's choice.
- The app never looks frozen: every loading region shows a placeholder the size of what will appear, and while the AI works on a reply the chat shows that it is thinking and, when known, what it is doing.
- The athlete can start a fresh conversation at any time and come back to a recent one. A fresh conversation doesn't carry the earlier one's context. Conversations are kept for a limited time (B26), while the training data saved from them is kept for good.
- Logging happens by typing plain text. The app shows a structured draft of what it understood and saves only after the user confirms or edits it.
- The athlete doesn't need to know an exercise's proper name. The app recognises the exercises they did before without asking. A new one is settled together once, with a short beginner-friendly description and, when there is one, a picture or animation. After that it is never asked about again.
- Ambiguity is resolved by picking from a short list of concrete options, not by typing the answer again.
- The app guesses the sport instead of asking. The guess is visible and easy to change on the draft card, and a question comes only when the guess really can't be made.
- Every reply shows at a glance which sport it is about, through that sport's glyph.
- The app knows what day it is where the athlete is, so "yesterday" lands on the right date.
- One consistent, supportive tone in every reply. Missed sessions are met with understanding and an adjusted plan, never guilt.
- Answers built on the knowledge base show their sources; web results are labeled as web. Route and crag data from a public database shows that source and when it was fetched.
- A gym grade stays the gym's grade. Climbing gyms grade boulders on their own numbers (1–9, 1–10) or colours, never Fontainebleau, and grade routes in French or, in Poland, sometimes the Polish (Kurtyka) scale. The app never turns a gym's "6" into "6A".
- The phone's location is used only if the athlete says yes, only at the moment they send a log, and never saved. Saying no means the app doesn't even try.
- In the gym, the athlete can photograph a machine instead of knowing its name. The photo is read once and dropped, and the app remembers the machine, not the picture.
- Onboarding is a few short chats, not forms. Only the first sport is required. Everything after it is voluntary, the screens say so, and every step can be skipped. The athlete never waits between steps: the AI reads each answer while they move on, and only the closing summary may wait for it.
- Every AI-made change to the user's data (a logged session, a plan change, the profile read from onboarding) is a draft or proposal the user confirms.
- Visual design comes from Claude Design and maps onto daisyUI components.

## Primary user flows

1. **Sign in and onboarding** — Open the sign-in page → continue with Google → a new account is pending, showing only a status screen until an admin activates it → pick one sport → four short chats, each skippable: about you ("34, 168 cm, 60 kg, my left shoulder gets sore"), goals for that sport, current level and exercises, and how often and for how long to train → a climber can add the gyms they climb at and allow the location check (both optional) → "Add another sport?" offers the sports not picked yet; a second sport repeats the three sport chats but not "about you" → a summary of everything the AI read, each field editable, empty where nothing was said → confirm → land in the chat.
2. **Log a session** — Type "I climbed 3 6A and 2 6B boulders, felt strong" → the app infers the sport → a draft card shows sport, activities, grades and effort → confirm or edit → saved together with the original text. If something is ambiguous, the app offers a short list of options to pick from first.
3. **Ask a question** — "How often should I hangboard?" → an answer grounded in the knowledge base, citing its sources and taking the athlete's recent load into account. Web results, if used, are labeled.
4. **Plan** — Set a goal with a target date → a long-term plan in phases → this week's plan, fitted to the athlete's availability.
5. **Re-plan** — "I missed Tuesday" or "only 45 minutes today" → the app proposes an adjusted week → the user accepts or tweaks it.
6. **Weekly report** — A summary per sport and across sports: volume, load, highlights, goal progress and one suggestion.
7. **Log a named route** — "I sent Zygzag in Jerzmanice" → the app looks the route up in a public database, fills in the grade and the crag and shows where that came from → if the name is used at several crags, the athlete picks the right one → confirm.
8. **Plan a trip** — "I fly to Malaga, recommend me the top 10 routes between 7a and 7b+" → the app finds the crags within range and returns a ranked list: grade, ascents, onsight rate, recommendation and what climbers say about each route.

9. **Conversations** — Tap "New conversation" → an empty chat that knows nothing of the previous thread → later, open the conversation list → pick one from last week → it opens with its messages, and the next message continues it.
10. **Add my gym** — Settings → My gyms → "Murall" → bouldering and lead → boulders graded 1–9, routes in French → saved. Optionally, what each step roughly equals outdoors.
11. **Log at my gym** — At the gym, type "5 boulders all flash, and one 6 in the 3rd try" → the draft shows Murall with six boulders, one of them "6 (Murall)", not 6A → confirm. With the location check on, Murall is filled in from where the athlete is. With it off, from what they wrote or the gym they usually log at, and when that's unclear they pick the gym from a short list.
12. **Add to home screen** — After onboarding, on a phone, the chat shows a small card: "Add AI Trainer to your home screen" → on Android, tap Install → the phone's own install dialog → the app icon is on the home screen and the card is gone. On an iPhone, in Safari or Chrome, the card shows the two taps instead (Share → Add to Home Screen), pointing at that browser's Share button. Dismissed, the card stays away; Settings → Add to home screen offers the same later.

13. **Log a gym session** — Type "4 series two hantles 6kg each - rising straight arms on both sides" → the app has never seen this exercise from the athlete, so it offers the closest candidates it finds, up to four. Each has two lines on how it's done, and a picture when there is one, plus "Keep my name". When it finds none, the athlete just keeps their name → say they pick "Dumbbell lateral raise" → the draft shows Dumbbell lateral raise, 4 sets, two dumbbells of 6 kg each, reps empty because none were given → confirm. Next week "rising arms to sides 4x10 7kg" lands on Dumbbell lateral raise with no question, and history shows 6 kg → 7 kg.
14. **Log a band or a hold** — "Anti rotations 12 reps each side - red band" → the draft shows the exercise, 12 reps per side and the red band. The first time a second colour appears, the app asks once which of the two is harder. "Plank 45s" is logged as a 45-second hold, and history compares it with last week's 30 s.
15. **Ask about my gym training** — "How is my bench going?" → the reply gives the sets, loads and dates the athlete logged. With nothing logged for bench press, it says so and gives no numbers. "How often should I deload?" gets no invented advice: until the knowledge base can answer, it says it has no source for that yet.

A single message can mix flows, e.g. a log and a question (B14).

## Functional requirements

IDs are stable across revisions. Never reuse a retired ID.

### General (G)

- **G1** — Per-user data isolation: a user can only ever see and change their own data.
- **G2** — An empathetic, supportive persona, consistent across every reply.
- **G3** — No medical diagnosis. A mention of injury or pain is handled before anything else in the message: acknowledge it, avoid advice that could aggravate it, and recommend a qualified professional.
- **G4** — A new sport is added as a plugin with its own activity tables and their migration, and no change to core logic. Revised in v1.1, owner-directed 2026-10-29: typed tables per sport replace the shared JSON payload as the record, so progress is easy to query (ADR-0032).
- **G5** — English only in v1 (UI, input and replies). The design must not block adding Polish later. Polish text a source already provides (exercise names, aliases and instructions, knowledge documents) is stored so matching and search find it; the app doesn't go looking for Polish sources. Clarified in v1.1, owner-directed 2026-10-29.
- **G6** — Every AI capability has a small, cheap check on real chats that it does what was intended, which a change must pass. Quality then grows from athletes' feedback, not from large synthetic suites. Safety (G3) is always checked. Revised in v1.1, owner-directed 2026-10-30 (ADR-0034).
- **G7** — A user can delete their account and all their data.
- **G8** — Access is approval-gated: a new account is pending and cannot use the app until an admin activates it. An admin can disable an account again.
- **G9** — The app knows the athlete's local date and time. Relative expressions resolve against the athlete's timezone, never the server's.
- **G10** — Data fetched from a public source is shown with that source and the date it was fetched, and is never presented as the app's own knowledge.
- **G11** — Mobile-first and installable: every page works at a 390 px wide viewport without horizontal scrolling, with tap targets of at least 44 px, and the app can be added to a phone's home screen with its own icon. Dark theme is the default, a light theme is available, and the choice is remembered in the browser.
- **G12** — Hosted POC: one production instance serves the app over HTTPS on the owner's domain. Only the project owner can release a change to it.
- **G13** — Production data is durable: no deploy or migration loses or rewrites an athlete's saved data. The database is backed up daily, off the server, and a restore is tested.
- **G14** — Logging is quick: from sending a log to seeing its draft card takes at most 5 s at the median and 10 s at the 95th percentile, follow-up logs in the same conversation included. A log never fails because of a timeout while a model is still answering normally.
- **G15** — Europe first: v1 serves athletes in Europe. Metric units (kg, g, cm, m, km) and the European grade scales (French, Fontainebleau, UIAA, Polish/Kurtyka) are read, stored and shown reliably, and every AI capability's quality bar (G6) is measured on them. Imperial units (lb, stone, ft, in, mi) and American grade scales (V, YDS) are best effort: read where it costs little, but a gap or a miss in them never blocks a ticket, a prompt promotion or a release. A value the app cannot read is kept as typed, left empty or asked about (B3), never silently saved wrong. Units the app is unsure of default to metric.
- **G16** — Media rights: exercise media (F24) falls in one of two tiers, and anything else stays out until we hold permission.
  - *Licensed*: media we made ourselves, media under an open licence, or media we have the owner's permission for. The app may store and serve it, with its attribution.
  - *Unstated*: media its owner published freely on the web without stating a licence. The app only links to it or embeds it from where it is published, and never copies or re-hosts it. It is shown after admin approval, marked as in F24.
  - *Out*: media whose notice, licence file or site terms reserve its rights or forbid reuse; media behind a login, paywall, or a measure against embedding; media carrying a watermark or another owner's mark; and media that is likely a copy of someone else's work, such as a dataset whose maintainer does not know where its images came from.
  - A rights holder's request to remove media is honoured at once.
  - Added in v1.3, owner-directed 2026-11-07. It rests on G17, and G10 still applies to every source.
- **G17** — The app is non-commercial: it charges nothing and carries no advertising. Non-commercial licences for knowledge (ADR-0036) and the *unstated* media tier (G16) rest on this. If that ever changes, every *unstated* media link and every non-commercial source is hidden until its rights are settled. Added in v1.3, owner-directed 2026-11-03 and 2026-11-07.

### Backend (B)

- **B1** — Plain text becomes a structured session draft; one message may contain several activities and several sports.
- **B2** — The original text is always stored with the parsed record.
- **B3** — When input is ambiguous, the app asks a clarifying question instead of guessing.
- **B4** — Sessions can be created, read, updated and deleted.
- **B5** — Training-load metrics are computed across sports in a common vocabulary.
- **B6** — Reports: weekly, per sport, and goal progress.
- **B7** — Knowledge-base documents are uploaded by an admin in the app and ingested there; they are never stored in the code repository. Only well-sourced material is admitted: research, coaching books, and expert talks, podcasts and articles, each with an evidence tier, not popular but unvetted content. The exercise catalogue's texts, in English and Polish, are searchable knowledge too. Revised in v1.1, owner-directed 2026-10-29 (ADR-0033).
- **B8** — Answers grounded in the knowledge base cite their sources; web search results are labeled as such.
- **B9** — Goals with a target date, and a long-term plan in phases.
- **B10** — A weekly plan that fits the athlete's availability.
- **B11** — Re-planning after missed or changed sessions; previous plan versions are kept.
- **B12** — Cross-training conflict awareness: overlapping load on the same body systems (e.g. fingers, upper-body pulling) is flagged.
- **B13** — Chat history per user, organised into conversations (B24). The router and specialists see only the current conversation's recent turns.
- **B14** — A message containing several requests (e.g. a log and a question) gets each of them handled.
- **B15** — Relative dates and times ("yesterday", "Tuesday", "this morning") resolve to a concrete date in the athlete's timezone.
- **B16** — Session continuity: logs sent close together join one session; further apart, the app asks whether it was the same session. A session has one gym: a log from a different gym is its own session, and a log that names no gym and joins a session takes that session's gym (B29).
- **B17** — Ambiguity is resolved by picking from a short list of concrete options, single- or multi-select, without typing. Refines B3.
- **B18** — A named route in a message is looked up against a public source to fill in its grade and crag; a name used at several crags becomes a choice (B17).
- **B19** — Route, crag and place data is cached as shared reference data with its source and fetch date, and is never user-scoped.
- **B20** — Grades are stored as the original string, its scale, the canonical French equivalent and an ordinal; the display scale is a profile preference defaulting to French.
- **B21** — Given a place and a grade range, the app finds the crags within range and returns a ranked route list in one fixed shape: grade, ascent count, onsight rate, recommendation and a short summary of comments.
- **B22** — External lookups are budgeted and rate-limited per user; a failed, empty or low-confidence lookup asks the athlete instead of inventing data.
- **B23** — Sport inference: the sport of each logged activity is inferred from the message and its context: wording, units and grade scales ("6A", "km", "5×5 at 100 kg"), the athlete's own sports (an athlete with one sport needs no guess), the current conversation and the most recent sessions. A confident inference is not asked about; the draft card shows it and the athlete can change it (F2). Only when two or more of the athlete's sports stay plausible does the app ask, with a choice card offering just those sports (B17). Refines B3 for the sport.
- **B24** — Conversations: every chat message belongs to one conversation. The athlete can start a new one at any time. A new conversation starts with no history in the prompt, while the athlete's profile and saved sessions still inform it.
- **B25** — Conversation history: the athlete's conversations within the retention window are listed newest first, by last activity, each with a title and its last-activity time. Any of them can be opened and continued.
- **B26** — Conversation retention: a conversation and its messages are deleted `conversation_retention_days` (default 14) after its last message. From then on, it is no longer listed or reachable. Saved training sessions, including their original text (B2), are never affected.
- **B27** — Venues: an athlete keeps their own list of climbing gyms, each with a name, the disciplines it offers (bouldering, lead, top rope) and how it grades each: its own numbers on a range, its colours, or a standard scale (French, Polish/Kurtyka, UIAA, Font, or the best-effort V and YDS, G15). A session can name the venue it happened at. Venues are the athlete's own data (G1, G7).
- **B28** — Gym grades: a grade logged at a gym that uses its own numbers or colours is stored as that gym's grade and shown as typed with the gym's name. It is never converted to Font, French or V unless the athlete has said what that gym's grades equal. Then the equivalent is shown beside the typed grade, as the athlete entered it ("6 (Murall) ≈ 6B"), and follows any later change to it. A bare number with no known gym is stored as typed, with no scale. Refines B20.
- **B29** — Venue on the draft: the draft card shows the venue, inferred from the message, the session the log joins (B16), the athlete's only gym for that discipline when the log reads like a gym session, or the location check (B30). When several of the athlete's gyms stay plausible, a choice card offers them plus "Outdoors" and "Another gym" (B17). Otherwise it stays empty. The athlete can always change it.
- **B30** — Location check (opt-in): with the athlete's consent, a log sent while the session is happening now uses the phone's approximate position (about 100 m) to find the nearest climbing gym, and prefills the venue (B29). One gym nearby prefills it, several give a choice card, none adds nothing. With consent off, the app never reads the position.
- **B31** — The position is used for that one match and then dropped. It is never saved, logged, shown to an AI model or sent to another service.
- **B32** — Gym directory: a shared list of climbing gyms with their locations, imported in bulk from OpenStreetMap by an admin and shown with OpenStreetMap's attribution (G10). It holds no user data.
- **B33** — Athlete profile, the onboarding part: per athlete, age, height, weight and injuries or limits to plan around; per sport, goals with optional target dates (B9), current level, current exercises, sessions a week, session length and preferred days. Every field is optional. A sport's sessions, length and days are the availability that B10 plans within. The profile is the athlete's own data (G1, G7), and the features that need it read it (B9, B10, B24).
- **B34** — AI-read onboarding answers: each onboarding chat's prose is read into B33's fields by its own small AI step, in the background, while the athlete goes on to the next step. Metric answers are read reliably and imperial ones on a best-effort basis (G15); the profile is kept in metric. A detail the answer leaves unclear stays empty rather than guessed. A relative target date ("by June") resolves in the athlete's timezone (B15). A season ("before summer") is a date too, at the end of its first month in the northern hemisphere; a vague time ("soon", "one day") is none (#624).
- **B35** — Onboarding summary: after the last step the athlete sees every field read from their answers, grouped as about you and one group per sport, each editable, with skipped steps marked. Nothing from onboarding is saved to the profile until the athlete confirms the summary. If a background read is still running or failed, the summary waits for it or redoes it, and shows a loading state meanwhile.
- **B36** — Voluntary onboarding data: only the first sport is required. A skipped step saves nothing and never blocks the next one. The raw onboarding answers are deleted once the summary is confirmed; only the confirmed fields stay. (B2 keeps the original text of logged sessions, not of onboarding answers.) The timezone is taken from the browser and shown on the summary to correct, instead of being a step of its own.
- **B37** — Canonical gym exercise, history first. Each logged gym exercise is mapped to one exercise from a shared catalogue, or to the athlete's own custom exercise, and keeps the name as typed next to it.
  - The athlete's own history comes first: a name they logged before and already settled is reused without a question.
  - An exercise is identified together with the athlete only when it isn't in their history, or when history holds it only by the name typed. They pick from up to 4 candidates (F23) or keep their own name. This happens once; the mapping is remembered.
  - Candidates are best effort until the knowledge base lands (M3): a wording the app can't match costs one tap on "Keep my name", never a blocked log.
  - Settling an exercise that history held only by its typed name also links the earlier entries with that name.
- **B38** — Gym measures. A gym exercise records what the athlete gave, and only that:
  - sets, each with its own reps, so a pyramid works;
  - load in kg (G15);
  - the number of implements ("two dumbbells, 6 kg each");
  - per side ("12 each side");
  - time held ("plank 45 s");
  - distance;
  - distance with time ("5 km in 28 min", B42);
  - the resistance band used;
  - machine settings: incline, level and watts (B44);
  - RIR.

  A value the message doesn't give stays empty and is never estimated. Circuits keep their rounds (B43).
- **B39** — Resistance bands. The athlete's band colours are their own ordered scale, lightest to heaviest. A colour is stored as named. Its place in the order comes only from the athlete, asked once on a choice card when a new colour appears. It is never guessed from the colour, so progress from one band to a heavier one can be shown.
- **B40** — Gym answers from the athlete's own history. A question about the athlete's gym training ("how is my bench going?") is answered from their saved sessions: real sets, loads and dates, and only their own (G1). History counts every entry they logged for that exercise, whether under a catalogue name, a name they kept or the name as typed (B37). With no history on it, the app says so and gives no numbers. A general training question that needs a source gets no invented advice: until the knowledge base can answer it (B8), the app says it has no source yet. Safety goes first (G3). Owner-directed 2026-11-01.
- **B41** — Gym covers more than lifting. Stretching, mobility work, classes (yoga, spin, pilates and the like) and indoor cardio machines (treadmill, rower, cross-trainer, stair climber, ski erg, the gym's stationary bike) are gym. A class is one entry kept under the athlete's name for it and is never asked about on the exercise card; its length and effort are the session's duration and RPE. A ride on the athlete's own bike, outdoors, on a home trainer or on Zwift, stays cycling. Owner-directed 2026-11-23.
- **B42** — Distance with time. A cardio entry may hold both a distance and a time ("5 km in 28 min"). The app shows the pace, worked out from the two, and reads a faster pace as progress (B40). A pace is never estimated from only one of them.
- **B43** — Circuits keep their rounds. "3 rounds of 10 burpees, 15 squats and a 200 m row" is kept as three exercises in one circuit of 3 rounds, each round a set, so history can say how many rounds were done.
- **B44** — Machine settings. A set on a machine may record its incline (%), level and watts, only when the athlete gives them (B38).
- **B45** — Goal kind. Each goal from onboarding (B33) gets one kind out of six: strength, muscle, endurance, weight loss, mobility or general fitness. An AI step that only picks from the six proposes it; the athlete sees it on the summary (B35) and can change it, and nothing is saved before the confirm. A goal it can't place is left without a kind. Owner-directed 2026-11-23.
- **B46** — Gym answers weigh goals and limits. A gym answer (B40) reads the athlete's confirmed goal kinds and limits (B33) and frames the answer around them: pace and duration for an endurance goal, range of motion for a mobility goal. A goal never overrides a limit, and safety still goes first (G3). A weight-loss goal gets no nutrition advice (Non-goals).
- **B47** — Machine photos. While logging gym training, the athlete can send a photo of a machine, alone or with text such as "3x10 60". The photo is read once and never kept: not in the chat, the athlete's data, logs or anywhere else. Its location and other metadata are removed before anything reads it. A photo sent with no sets still makes a draft entry with the exercise and the machine; the next log in the same session (B16) fills in its sets. A photo during an open session adds an exercise to that session. A question with a photo ("how do I use this?") gets an answer, not a draft. Owner-directed 2026-11-27 and 2026-11-29.
- **B48** — The app names the machine and the exercise from the photo, never its settings or loads (B38). The athlete confirms both on the draft card, or picks on a choice card when the app is unsure. When the photo shows no brand or model, the app always asks which of the athlete's similar machines it is. A photo that shows no machine gets a choice card with "Type the exercise" and "Try another photo".
- **B49** — The athlete's machines are remembered: one per machine across gyms, not tied to a venue, each with a name the athlete can edit on the draft card. A later photo, or naming the machine in a typed log ("on the Technogym"), recognises it. An exercise the athlete nearly always does on one machine gets that machine prefilled, for the athlete to change. Deleting the account deletes the athlete's machines.
- **B50** — Progress is shown per exercise and machine, because 60 kg on one leg press is not 60 kg on another. Exercise progress defaults to one machine and can show all machines, one line each. The draft card shows the last time on that machine ("3 × 10 at 60 kg, 2026-11-20") and never fills in numbers (B38). A gym answer can say what the athlete did on a machine (B40).
- **B51** — Cycling platform connection: an athlete can connect and disconnect their Intervals.icu account via OAuth 2.0 (ADR-0040). The connection is strictly user-scoped (G1), tokens are stored encrypted at rest, and deleting the account deletes the connection (G7).
- **B52** — Import completed rides: an athlete can pull recent completed cycling activities from Intervals.icu on demand. Each new ride becomes a cycling draft (preserving duration, distance, average and weighted power, heart rate, and training load where present) for the athlete to confirm; already-imported rides are never duplicated.
- **B53** — Push planned cycling workouts: an athlete can push a confirmed structured cycling workout from their plan to Intervals.icu (so Auuki picks it up automatically) with idempotent updates; no workout is ever pushed before the athlete confirms it.
- **B54** — Cycling answers from the athlete's own rides. A question about the athlete's riding ("how far did I ride last week?") is answered from their saved rides: real dates, distances, moving times and climbing, and only their own (G1). Totals are worked out by the app, never by the AI model. With no saved rides for what was asked, the app says so and gives no numbers. When the rides don't hold a measure, such as power or heart rate, the app says it isn't recorded and never estimates it. When only some of the rides hold it, the answer says how many it covers. A general cycling question is answered with cited sources (B8); with no source found, the app says so and gives no invented advice. Safety goes first (G3). Owner-directed 2026-12-25.
- **B55** — Boards and wall angle: a climb can carry the training board it was on, as typed ("MoonBoard", "Kilter"), and the wall's angle in degrees. Both are kept only when the athlete states them. A bare number on a board gets no scale, since it isn't the gym's grade (B28). Owner-directed 2026-12-26.
- **B56** — Climbing drills: hangboard, campus board and interval work on the wall ("4×4s") are logged as climbing, on their own or with climbs, as structured sets: the drill, sets, reps, work and rest time, edge size and added load, each only when stated. These drills are climbing; pull-ups and weights stay gym (B23). Owner-directed 2026-12-26.

### Frontend (F)

- **F1** — Chat with streamed replies.
- **F2** — A draft-confirm card for logged sessions (confirm / edit / discard).
- **F3** — A history / calendar view of sessions.
- **F4** — A plan view per sport: this week and the long-term phases.
- **F5** — A report view.
- **F6** — Onboarding and profile: one sport first, then the onboarding chats (F20) and the summary (F21), the athlete's gyms (F18), the location check (F19), and account deletion (G7). The timezone comes from the browser and is corrected on the summary (B36). The display grade scale is a Settings preference (B20).
- **F20** — Onboarding chats: one card per step, styled as a smaller version of the chat, with the question, what the AI is looking for, a composer and a visible Skip. Sending an answer moves straight on to the next card. Back returns to an earlier step to change its answer. A progress indicator shows where the athlete is. The first card says that only the sport is required and the rest is optional.
- **F21** — Onboarding summary: while the answers are still being read, the summary is a glass sheet with an inner light and depth, in the style of the glass-ball loader. It then becomes an editable card with one section per group (B35), "Not mentioned" in empty fields, a "Skipped" mark on skipped sections, and one confirm button that lands in the chat. Each goal shows its kind (B45) as a pick the athlete can change; added in v1.4, owner-directed 2026-11-23.
- **F7** — Admin view: list users with their status and change a user's status (pending / active / disabled).
- **F8** — A signed-in user whose access is pending or disabled sees a neutral status screen and nothing else.
- **F9** — A choice card: 2–N concrete options, single- or multi-select, resolved by tapping, with a "let me type instead" escape.
- **F10** — A route card and a recommendation list, each showing the source and the fetch date.
- **F11** — A sign-in page with a "Continue with Google" button, and designed pages for not found (404), server error (500), signed out (401) and an expired form session (403). The unauthenticated page links to sign-in.
- **F12** — A statistics view per sport and across sports: charts and tables of volume, load and progress over a chosen date range.
- **F13** — Composer suggestions: while the athlete types, the chat offers matching suggestions to pick by tap or keyboard. What is suggested is decided per milestone; the pattern exists from the first chat release.
- **F14** — A thinking indicator: from sending a message until the reply starts streaming, the chat shows that the AI is working, naming the current step when the server reports one.
- **F15** — Sport glyph on replies: each assistant reply carries the glyph of the sport it is about, the same glyph that sport uses everywhere else (statistics, history, draft card). A reply about several sports or about none (a general question, a cross-sport report) shows the app mark.
- **F16** — A "New conversation" control in the chat, reachable in one tap on a phone.
- **F17** — A conversation list showing title and last activity, opened from the chat. It is a drawer on a phone and part of the sidebar on desktop. Picking a conversation opens it in the chat.
- **F18** — My gyms, in onboarding (climbers only, skippable) and in Settings: add, edit and remove a gym with its disciplines and grading. Grading is picked from a short list of types: numbers on a range, colours in order, or a standard scale. An optional mapping says what each step equals.
- **F19** — The location check, offered once in onboarding and switchable on and off in Settings at any time. Its explanation is short and jargon-free, along the lines of: *"Use your location to find your gym? When you log a session, we can check which climbing gym you're at and fill it in for you. Gyms grade differently, so this helps us read your grades right. We only check at the moment you send a log, never in the background, and we never save where you were. You can change this anytime in Settings."* Saying yes brings up the phone's own permission prompt. If the phone blocks location, Settings says so and explains how to allow it.
- **F22** — Add to home screen. Refines G11.
  - *The card:* on a phone browser that is not the installed app, the chat shows a small dismissible card offering to add the app to the home screen. Where the browser has its own install dialog (Chrome, Edge and Samsung Internet on Android), the card's Install button opens it. On iOS, where no browser has one, the card shows the steps instead, naming where that browser's Share button is: in Safari's toolbar, in Chrome's address bar. E.g. "Tap Share, then Add to Home Screen". It appears only after onboarding is confirmed: never on onboarding, sign-in, status or error pages, and never inside the installed app. Once dismissed or installed, it doesn't come back in that browser.
  - *Settings:* an "Add to home screen" entry is always there, so the athlete can install later. It offers the same Install button or steps as the card, says "Installed" when the app is opened from the home screen, and, where the browser can't install apps, says which browser can.
- **F23** — Exercise card. A choice card (F9) for an exercise the app couldn't settle on its own (B37). It offers up to 4 candidates, each with its name, two short beginner-friendly lines on how it's done, and its picture or animation when there is one, plus "Keep my name". On the draft card a settled exercise shows its canonical name with "you wrote: …" under it.
- **F24** — Exercise media. A picture, drawing or short animation shows how an exercise is done, on the exercise card (F23) and when viewing the exercise in history. It always shows its source. Licensed media shows its licence attribution. *Unstated* media is embedded from its source, links to it, and shows "rights not confirmed" in place of a licence (G16). Only media that an admin approved for that exercise is shown; with none, the card shows text only. Admins review suggested media for each exercise in the admin view, and can remove any media at once. One exception: when an exercise on the card has no picture, the app draws one once from the exercise's own catalogue text and keeps it for every athlete. It shows before an admin reviews it, labelled "AI generated" with its credit, and any athlete can flag it with "Looks wrong", which hides it for everyone at once. Admins review drawn pictures afterwards and can restore a flagged one. Revised in v1.3, owner-directed 2026-11-07: v1.2 admitted licensed media only. Revised in v1.4 (#640), owner-directed 2026-11-23: a picture drawn on the card.
- **F25** — Machine photos in the chat. A camera button in the composer, shown only to athletes with gym among their sports, opens the phone's camera. The sent photo shows in the chat as a "Photo of a machine" line, not as the picture. The draft card shows a machine chip with its editable name and "Last time on this machine". A machine choice card lists the athlete's likely machines by name and last use, plus "New machine". Exercise progress (F3, gym) gains a machine filter. While the photo is read, the thinking indicator shows (F14). Added in v1.5, owner-directed 2026-11-27.
- **F26** — Cycling integration in Settings. A beginner-friendly setup card, shown to athletes with cycling among their sports, with a one-click "Connect Intervals.icu" button, concise step-by-step instructions to link Auuki to Intervals.icu, connection status with a one-tap "Sync rides" button, and a "Disconnect" control. Added in v1.6, owner-directed 2026-12-21.

## Configuration and contracts

- All settings come from the environment / `.env` through pydantic-settings. `.env.example` is committed; `.env` never is. Indicative keys (the Settings class is the source of truth): OpenRouter API key; model ID per prompt template (router, extraction, specialists); embedding model and dimension; eval judge model; database URL; session secret; Google OAuth client ID and secret; the admin email list (`ADMIN_EMAILS`); the session merge window (`session_merge_window_min`); the conversation lifetime (`conversation_retention_days`); the public base URL of a hosted instance (`public_base_url`); the clarification option cap (`max_clarification_options`); the reference-data lifetime (`reference_data_ttl_days`); the per-user external lookup budget (`external_lookups_per_user_per_day`); the default search radius (`default_search_radius_km`); the gym match radius (`venue_match_radius_m`); how recent a session must be for the location check (`venue_location_window_min`).
- v1.1 adds: the exercise dataset's pinned commit; the exercise shortlist size (`exercise_shortlist_size`); the near-match threshold against the athlete's own names; object storage (an R2 endpoint, keys, and the `uploads` and `media` buckets); the knowledge upload limit (`knowledge_max_upload_mb`); and the embedding model and dimension, chosen by a spike (ADR-0031, ADR-0033).
- v1.4 adds: the daily spend cap on pictures drawn on the card (`image_generation_daily_cap_usd`) and the switch that turns that path off (`exercise_card_pictures_enabled`) (ADR-0031, #640).
- v1.5 adds: the machine photo's size cap (`machine_photo_max_bytes`) and daily limit per athlete (`machine_photo_daily_limit`, default 30), the machine match threshold, the share that makes a machine an exercise's usual one (`usual_machine_share`), and the model settings for reading a photo (ADR-0037).
- v1.6 adds: Intervals.icu OAuth credentials (`intervals_client_id`, `intervals_client_secret`), the per-user external token encryption key (`external_token_encryption_key`), and an optional webhook secret (`intervals_webhook_secret`) when webhooks land (ADR-0040).
- HTTP contract: an OpenAPI snapshot at `docs/api/openapi.json`, generated by a script and never hand-edited (created in M0).
- Prompt templates, eval datasets, smoke sets and field transcripts are versioned in the repository (ADR-0008, ADR-0009, ADR-0034).

## Acceptance criteria

- [ ] A new user signs in with Google, completes onboarding and lands in the chat.
- [ ] A new user who picks a sport and skips every other step reaches the summary, confirms it, and lands in the chat with only the sport saved.
- [ ] After sending an onboarding answer, the next step's card appears without waiting for the AI to read it.
- [ ] "I'm 31, 1,78 m, 73 kg, sore left shoulder" shows age 31, height 178 cm, weight 73 kg and the shoulder under injuries on the summary.
- [ ] "Send my first 7c outdoors by June", sent in October by an athlete in `Europe/Warsaw`, shows the goal with a target date in June of the next year.
- [ ] Correcting a field on the summary and confirming saves the corrected value; nothing from onboarding is saved before the confirm, and no raw answer remains after it.
- [ ] A second sport picked from "Add another sport?" gets its own summary section and no second "about you" step.
- [ ] If the app restarts while an answer is still being read, the summary still fills in that answer's fields.
- [ ] "I climbed 3 6A and 2 6B boulders" produces a climbing draft with 3 × 6A and 2 × 6B on the Fontainebleau scale; after confirmation it is saved with the original text.
- [ ] A message mixing climbing and cycling produces one draft per sport in a single reply.
- [ ] An ambiguous log triggers a clarifying question, not a guess.
- [ ] A message mentioning pain gets the safety response before any other part of the message is handled.
- [ ] A training question gets an answer with at least one knowledge-base citation; web results are labeled as web.
- [ ] "How is my bench going?" answers with the athlete's real sets, loads and dates.
- [ ] The same question with no bench press logged says so and gives no numbers.
- [ ] "How often should I deload?", with no source for it in the knowledge base, says it has no source yet and invents no advice.
- [ ] Answering a gym question never reads another athlete's sessions.
- [ ] Asked about an exercise they kept under their own name, the athlete gets the sets they logged under it, not "no history".
- [ ] History lists the athlete's gym sessions. Editing a saved set changes what history and the exercise's progress show, and deleting a session removes its exercises and sets.
- [ ] Setting a goal produces a long-term plan and a week plan within the stated availability.
- [ ] Reporting a missed session produces an adjusted week proposal, and the previous plan version is kept.
- [ ] The weekly report shows per-sport and cross-sport load and flags overlapping finger / pulling load when present.
- [ ] User A cannot read or change user B's data through any page, endpoint or tool.
- [ ] After a user deletes their account, none of their data remains.
- [ ] A brand-new Google sign-in creates a pending account that reaches no feature at all.
- [ ] After an admin activates that account, the user can use the app.
- [ ] Disabling an account ends its existing sessions immediately, not when they expire.
- [ ] A signed-in non-admin cannot open the admin view or change any user's status.
- [ ] Every AI capability has a smoke set of real-chat cases that runs in about a minute and passes. The safety set always runs with its judge (G6).
- [ ] Replaying the [first gym session](../../evals/field/gym/2026-10-28-first-gym-session.md) maps every exercise to a catalogue exercise or to one the athlete kept by name. Bench press stores 3 sets of 8 at 45 kg. The lateral raise stores 4 sets with reps empty and two dumbbells of 6 kg. The anti-rotation stores 12 reps per side with the red band.
- [ ] A week later, "rising arms to sides 4x10 7kg" maps to the same exercise as before with no question, and the exercise's history shows 6 kg then 7 kg.
- [ ] An exercise the athlete has never logged, with no confident catalogue match, produces the exercise card with up to 4 candidates and "Keep my name". Keeping their name saves a custom exercise that is never asked about again.
- [ ] "Plank 45s" stores a 45-second hold with no reps or load.
- [ ] A second band colour triggers one choice card asking which is harder. The order is stored, and no band is ranked without the athlete's answer.
- [ ] "45 min yoga class, felt easy" produces one gym entry "yoga class" with a session duration of 45 minutes and no exercise card. (B41)
- [ ] "20 min stretching" produces a gym draft, not a question about the sport. (B41)
- [ ] "Rode my bike on the home trainer for an hour" produces a cycling draft, not a gym one. (B41)
- [ ] "Rowed 2 km in 8:10" stores 2000 m and 490 s and shows the pace; two such logs, the later one faster, read as progress. (B42)
- [ ] "Ran 5 km on the treadmill" stores the distance and shows no pace. (B42)
- [ ] "3 rounds: 10 burpees, 15 squats" stores one circuit of 3 rounds with two exercises. (B43)
- [ ] "Treadmill 30 min at 8% incline" stores incline 8 on the set, with no level or watts. (B44)
- [ ] "I want to lose 5 kg by summer" shows the goal with the kind weight loss on the summary; changing it to general fitness and confirming saves that kind. (B45)
- [ ] A goal no kind fits shows on the summary with no kind, and nothing is saved before the confirm. (B45)
- [ ] "How should I train this week?" from an athlete with an endurance goal and a sore knee answers around the goal and the knee, safety first. (B46)
- [ ] A gym answer to an athlete with a weight-loss goal gives no nutrition advice. (B46)
- [ ] A gym athlete sends a photo of a leg press with "3x10 60"; the draft card shows the exercise, a machine chip and the sets, and confirming saves the entry with that machine. (B47, B48, F25)
- [ ] After a photo turn, no table, bucket, file, log line, trace, `llm_calls` row or later model call holds the photo or its metadata; the chat shows "Photo of a machine". (B47)
- [ ] A photo with no sets makes a draft entry with no sets; the next log in the same session, "3x10 60", fills that entry. (B47)
- [ ] A photo of something that is not a machine gets a choice card with "Type the exercise" and "Try another photo". (B48)
- [ ] A second photo of the same machine, or "leg press on the Technogym" typed, recognises the saved machine. (B49)
- [ ] An athlete with two leg presses who sends a photo showing no brand or model gets a choice card with both, by name and last use, plus "New machine". (B48)
- [ ] An athlete without gym among their sports sees no camera button. (F25)
- [ ] Exercise progress opened from a leg-press entry shows that machine's series; "All machines" shows one line per machine. (B50)
- [ ] The draft card shows "Last time on this machine" and never prefills the sets from it. (B50)
- [ ] The 31st photo in one local day is refused before any model call. (B47)
- [ ] Deleting the account deletes the athlete's machines. (B49)
- [ ] "How far did I ride last week?" answers with the total distance of the athlete's saved rides in that week. (B54)
- [ ] The same question with no saved rides in that week says so and gives no numbers. (B54)
- [ ] "What was my average power last week?", when the rides hold no power, says it isn't recorded and gives no estimate. (B54)
- [ ] Deleting the account deletes the athlete's exercise aliases, custom exercises, bands and gym entries.
- [ ] An admin uploads a PDF at `/admin/knowledge`; it becomes searchable, and the file is in object storage, not the repository. A non-admin can't open the page.
- [ ] A question in English finds a matching passage written in Polish in the catalogue's texts.
- [ ] "I did 3 6b+ yesterday", sent on 2026-09-16 by an athlete in `Europe/Warsaw`, saves three activities dated 2026-09-15.
- [ ] Three logs sent minutes apart become one session; the same three a day apart produce a choice card offering same session or separate sessions.
- [ ] "I sent Zygzag in Jerzmanice" produces a climbing draft naming the route, the crag and grade 7c, attributed to its source with a fetch date.
- [ ] A route name found at three crags produces a choice card with three distinguishable options, resolved without typing.
- [ ] "I fly to Malaga, recommend me the top 10 routes between 7a and 7b+" returns ten routes within the configured radius, each with grade, ascent count, onsight rate and a one-line summary of comments.
- [ ] A failed external lookup asks the athlete for the grade and never invents one.
- [ ] A grade typed as "VII+" (UIAA) or "VI.4" (Polish/Kurtyka) is stored with its original string and its French equivalent, and displays in the athlete's chosen scale.
- [ ] A first visit renders in the dark theme; after switching to light and reloading, the page renders light with no flash of the dark theme.
- [ ] Every page renders at 390 × 844 without horizontal scrolling, and the app can be added to a phone's home screen with its icon.
- [ ] In Chrome on Android, after confirming onboarding, the chat shows the install card. Its Install button opens Chrome's install dialog, and after installing, the card is gone.
- [ ] In Safari on iOS, the install card shows the steps with Share in the toolbar; in Chrome on iOS, with Share in the address bar. Neither shows an Install button.
- [ ] No onboarding, sign-in, status or error page shows the install card.
- [ ] A dismissed install card doesn't come back after a reload or a new sign-in in that browser, and Settings → Add to home screen still installs the app.
- [ ] Opened from the home screen, the app shows no install card, and Settings says it is installed.
- [ ] An unknown URL shows the designed not-found page with a way back to the chat.
- [ ] After sending a message, the thinking indicator is visible until the first streamed token arrives.
- [ ] "Did 4×4s on the board" produces a climbing draft without a question about the sport.
- [ ] "2 hours easy" from an athlete whose only sport is cycling produces a cycling draft.
- [ ] "Did intervals" from an athlete who does gym and cycling, with no recent context that settles it, produces a choice card offering exactly gym and cycling.
- [ ] A reply about a logged ride shows the cycling glyph; a reply to "How was my week?" across sports shows the app mark.
- [ ] After "New conversation", a follow-up that only makes sense with the earlier thread ("and 2 more of those") gets no context from it. The earlier conversation stays in the list.
- [ ] Opening a conversation from the list shows its messages, and a new message continues it and moves it to the top.
- [ ] A conversation whose last message is 15 days old is gone from the list and the database. A session saved from it is still there with its original text.
- [ ] The app is served over HTTPS on the owner's domain. A request straight to the server's IP address is refused.
- [ ] A release reaches production only after the project owner approves it. No one else can tag, approve or deploy one.
- [ ] Deploying a release that includes a migration keeps every existing athlete's sessions, goals and profile intact.
- [ ] Last night's backup restores into an empty database with the same row counts as production.
- [ ] An athlete adds "Murall" (bouldering 1–9, routes French). At Murall, "5 boulders all flash, and one 6 in the 3rd try" produces a draft at Murall with the 6 shown as "6 (Murall)", stored as a gym grade with no Font or French equivalent.
- [ ] The same message from an athlete with no gyms stores "6" as typed, with no scale and no conversion.
- [ ] After the athlete says Murall's 6 equals 6B, the same grade shows as "6 (Murall) ≈ 6B", on climbs already saved too, and grades at other gyms are unaffected. Changing it to 6C shows "≈ 6C" on the same climbs.
- [ ] Minutes after a session at Murall is saved, "and one 6" is offered as an addition to it, as "6 (Murall)", with no question about the gym.
- [ ] A log naming another gym the same day is its own session. Changing the gym on a draft that was offered as an addition makes it its own session too.
- [ ] At a gym whose routes are graded in UIAA, "VI+ on lead" is stored on the UIAA scale. With no gym, it is kept as typed.
- [ ] "VI.3 on lead" is stored on the Polish (Kurtyka) scale.
- [ ] "MoonBoard at 40°, 3 6B+" produces a climbing draft with three 6B+ boulders, the board "MoonBoard" and the angle 40°. The same log without an angle leaves it empty.
- [ ] "Hangboard 5 x 10 s on 20 mm" produces a climbing draft with one drill of 5 sets, 10 s of work and a 20 mm edge, and no rest time or load. "Pull-ups 3x8" stays a gym draft.
- [ ] A saved climbing session is listed in History with its gym, climbs, boards and drills, and can be edited and deleted there. Another athlete's session is not found.
- [ ] An athlete with two bouldering gyms who sends a gym-style log with location off gets a choice card with both gyms, "Outdoors" and "Another gym".
- [ ] With the location check on, a log sent near Murall prefills Murall; a log sent the next day about "yesterday" doesn't use the position.
- [ ] With the location check off, sending a log never triggers the phone's location prompt or reads the position.
- [ ] After a log with the location check on, no table, log line, trace, model prompt or outbound request contains the position.
- [ ] Turning the location check off in Settings takes one tap, and the next log reads no position.
- [ ] A gym from the directory shows OpenStreetMap's attribution.
- [ ] Deleting the account deletes the athlete's gyms.
- [ ] On the reference logging scenario (ADR-0025), with a five-log chain plus eight follow-ups in one conversation, log turns reach the draft card in at most 5 s at the median and 10 s at p95, and none times out.

## Success metrics

- Router intent accuracy, sport-inference accuracy and extraction field accuracy on the smoke sets, and on the full datasets when they run (ADR-0034).
- Share of logs that needed a sport question (lower is better, without lowering sport-inference accuracy).
- Share of logged sessions saved without edits on the draft card.
- Plan adherence: planned sessions completed per week.
- Weekly active loggers.
- Send-to-draft-card time for log turns, at p50 and p95 (G14).
- Share of gym climbing logs saved with a venue, and the share whose venue the athlete changed on the draft card (lower is better).
- Gym exercises: the share settled from history with no question (higher is better), the share needing the exercise card, and the share the athlete changed on the draft card (lower is better).
- Feedback signals per template: drafts edited, discarded or undone, and Jev picks overridden (ADR-0034).
- Machine photos: the share of photos whose machine and exercise were confirmed without a change on the draft card or a choice card (higher is better), and the photo turn's time to the draft card.
- Onboarding: the share of new athletes who confirm the summary, the share of steps skipped, and the share of AI-read summary fields the athlete corrected (lower is better).

## Out of scope / later

- Polish UI and replies. The seams exist: `User.locale`, a locale in prompt template file names, and a `language` field on knowledge-base chunks.
- More sports (running, swimming, …) through the plugin model.
- Wearable / Strava import.
- Other login methods, a staging environment, and high availability.
- Summarising long conversations, and LLM-written conversation titles.
- Searching conversations, or keeping one past the retention window.
- An internal human-review page for evals.
- A richer admin view: search, pagination, and a screen for the status-change history. M0 ships a minimal list with a status control.
- Offline use: a service worker, cached pages or queued messages. v1 is installable but needs a connection.
- Syncing the theme choice across devices.
- Exposing prompt templates as MCP prompts to external clients.
- External MCP clients of any kind, owner-directed 2026-11-01. Gym answers run inside the app (ADR-0010).
- Project tracking: matching a logged `attempt` on a named route to a later `redpoint`, and counting that as goal progress (B9).
- Route lookup for sports other than climbing (cycling segments). The `ExternalRouteSource` port (ADR-0016) is shaped so this is an adapter, not a redesign. Gym exercises come from an imported catalogue (B37), not a live lookup.
- Exercise catalogues for climbing and cycling. Their tables can reuse the gym catalogue's shape (ADR-0031).
- Moving climbing and cycling activities into their own tables (G4). Gym moves first; the others follow with their own tickets (ADR-0032).
- Bands ordered per gym, rather than per athlete.
- The rest of the athlete profile, after the POC: keeping what the app knows about the athlete up to date beyond onboarding, such as the climbing disciplines they practise (boulder, lead). Until then, extraction reads that kind of context from the athlete's recent sessions (#164, B23). Owner-directed 2026-10-21. The athlete's gyms (B27) and the onboarding part (B33) are its first pieces; v0.8 brings B33 into the POC, owner-directed 2026-10-24.
- A profile page in Settings to view and edit B33's fields after onboarding, after the POC (owner-directed 2026-10-24). Until then, the onboarding summary (B35) is where the athlete corrects them.
- Highlighting summary fields the AI was unsure about, and opening the first chat with a message about the athlete's goal.
- Shared gym grading: promoting a gym's grading to everyone once several athletes agree on it. v0.7 keeps grading per athlete (ADR-0027).
- Venues for gym training and for cycling. Machines are per athlete across gyms (B49), so they don't wait for this, owner-directed 2026-11-27.
- Machine settings beyond incline, level and watts (seat position, back pad), and renaming or merging machines in Settings. Until then a machine's name is edited on the draft card, owner-directed 2026-11-29.
- Keeping machine photos, for thumbnails or re-matching. A photo is read once and dropped (B47).
- Location for outdoor crags, and storing any position history.

## Delivery mapping

| Milestone | Scope | Requirements |
|---|---|---|
| M0 Foundations | Project skeleton, docker compose, CI, Google sign-in with approval gating, a minimal admin user list, LLM gateway, prompt registry, eval harness | G1, G6, G7, G8, F6 (sign-in), F7, F8 |
| M0 Design foundation | Liquid Glass theme, dark default with a remembered toggle, app shell, icons and manifest, sign-in and error pages, first end-to-end specs | G11, F11 |
| M1a Conversations | Conversations, a new-conversation control, the conversation list, continuing a conversation, retention | B13 (refined), B24–B26, F16, F17 |
| M1 Log it | Router + `log_session` path; session envelope, `SportRegistry` and the climbing, gym and cycling plugins together; sport inference; draft → confirm, and undo of a just-saved session; time awareness and session continuity; structured clarification and the choice card; composer suggestions, the thinking indicator and the sport glyph on replies; eval datasets for the router and all three extraction templates | B1–B3, B4 (create, and delete through undo), B13–B17, B23, F1, F2, F9, F13–F15, G2–G5, G9, G14, G15 |
| M1o Onboard me | The onboarding chats with background AI reading, "Add another sport?", the editable summary and its glass-sheet loading state, the onboarding part of the athlete profile; an eval dataset per onboarding AI step | B33–B36, F6 (onboarding), F20, F21, G15 |
| M1h Home screen | The install card in the chat and the Add to home screen entry in Settings | F22 |
| M1e Lean evals and MCP | Smoke sets from field transcripts, feedback events, the MCP research document and tool rule, and the in-process MCP server | G6 |
| M1g Gym exercises | Exercise catalogue import with Polish aliases, typed gym tables, gym measures and bands, history-first name resolution, the exercise card, exercise MCP tools | B37–B39, F23 |
| M1z Ship it | Production host behind the owner's Cloudflare domain, release pipeline only the owner can trigger, offsite backups, migration safety. The first production deploy waits for M1a, M1, M1o and M1g | G12, G13 |
| M2q Gym answers | The first specialist on the in-process MCP server, with its template and smoke set, answering gym questions from the athlete's history; the "not yet" text corrected | B40, G2, G3 |
| M3 Know it | The knowledge-base and hybrid-search research documents, the `/research-knowledge` skill, the embedding-model spike, the admin upload page, ingestion including the catalogue's texts, hybrid `search_knowledge`, cited Q&A on gym questions, a better exercise shortlist | B7, B8 (gym), B37 |
| M2m Show me | Media sources chosen under G16 (licensed, stored; or unstated, embedded), media storage, linking media to exercises with admin review and removal, media on the exercise card | F24, G16, G17 |
| M2g Gym history | History for gym sessions, built from the History mock: reading, editing and deleting them, and one exercise's progress over time; exercise media there when it exists | B4 (gym: read, update, delete), F3 (gym), F24 (in history) |
| M2f Fitness and mobility | Stretching, mobility, classes and cardio machines in the catalogue; distance with time and pace; machine settings; circuits with rounds; a kind on each onboarding goal; gym answers that weigh goals and limits | B41–B46 |
| M2p Machine photos | The photo spike, the camera button and photo turn, reading a machine once with the photo dropped, the athlete's machines and the machine on gym entries, machine-first exercise resolution, the machine chip and choice card, "last time on this machine", progress per machine, the machine in gym answers | B47–B50, F25 |
| M2c Cycling sync | Intervals.icu OAuth connection, beginner-friendly Auuki setup card in Settings, and on-demand ride import into user-confirmed cycling drafts (after basic cycling activity tables and #829) | B51, B52, F26 |
| M2r Rides | History for rides, with reading, editing and deleting them; statistics for cycling; the weekly cycling report; cycling answers from the athlete's rides, and cited answers to general cycling questions | B4 (cycling: read, update, delete), B6 (cycling), B8 (cycling), B54, F3 (cycling), F5 (cycling), F12 (cycling) |
| M2a My gyms | The athlete's gyms with their disciplines and grading, gym grades and the Polish (Kurtyka) scale on climbing drafts, the venue on the draft card and its choice card, My gyms in onboarding and Settings | B27–B29, F18 |
| M2h Climbs | History for climbing, with reading, editing and deleting saved sessions; boards and wall angles, and climbing drills, on climbing logs and in History | B4 (climbing: read, update, delete), B55, B56, F3 (climbing) |
| M2b Find my gym | The spike on OpenStreetMap coverage, the gym directory import, the location opt-in in onboarding and Settings, the location check on logs | B30–B32, F19 |
| M2 See it | Cited answers to climbing questions; climbing statistics and weekly report; cross-sport load and conflict awareness; statistics and reports across sports; gym statistics and weekly report (delivered 2026-12-18, #741–#746) | B5, B6 (gym, climbing, across sports), B8 (climbing), B12, F5 (gym, climbing, across sports), F12 (gym, climbing, across sports) |
| M4 Plan it | Goals, long-term and weekly plans, re-planning | B9–B11, F4 |
| M4c Cycling workout push | Confirm-before-push structured cycling workouts from the plan to Intervals.icu for Auuki | B53 |
| M5 Explore it | Grade conversion and route identity, the 8a.nu route lookup, crag geography, area recommendations | B18–B22, F10, G10 |

G15 binds every milestone from M1 on, owner-directed 2026-10-25. The imperial-unit and V/YDS support already built stays; it is not removed, only no longer a bar to pass. Polish/Kurtyka reaches climbing drafts in M2a, and so does UIAA at a gym that grades in it, owner-directed 2026-12-26. Reading UIAA without such a gym, and converting it, come with grade conversion in M5.

G7 is delivered in M0 and must stay complete in every later milestone: each new user-owned table joins the account deletion.

B4 is split across milestones, owner-directed 2026-10-12. M1 creates sessions and deletes a just-saved one from the chat (the Chat mock's "Undo"). Reading, editing and deleting a saved session come with the History view (F3), the first screen that lists them: M2g builds it for gym sessions, owner-directed 2026-11-02; M2r extends it to rides, owner-directed 2026-12-25, and M2h to climbing, owner-directed 2026-12-26.

Cycling's History (B4 and F3 for rides: reading, editing and deleting them), statistics, weekly report and answers (B54, and B8 for cycling) are M2r, before M2b and the rest of M2, owner-directed 2026-12-25; M2a and M2h run alongside it, owner-directed 2026-12-26. A confirmed ride can otherwise be seen only in the chat, which is purged after 14 days (ADR-0021). Rides show no grades, so none of this waits for M2a or M2b. Climbing's statistics, weekly report and answers stay in the rest of M2, and so does cross-sport load (B5, B12). Gym's statistics and weekly report are the part of M2 already delivered, ahead of this order.

M2a and M2h run alongside M2r, owner-directed 2026-12-26, chained only where their tickets touch the same files; M2b comes after both and before the rest of M2. This replaces "after M2r" (2026-12-25). M2h's History comes after M2a's gym grades, because it shows grades (owner-delegated 2026-10-22). Until M2h, a saved climb can be seen only in the chat, which is purged after 14 days (ADR-0021). M2a needs no grade conversion, so it doesn't wait for M5. B20's conversion skips gym grades (B28).

M1o comes after M1 and before M1z, owner-directed 2026-10-24: a working onboarding is a POC priority, so the first production deploy waits for it too. In onboarding, F18's gyms and F19's location check come after the climbing chats and before "Add another sport?"; until M2a and M2b they are absent.

M1h can land any time after M1o, owner-directed 2026-10-28: the card is hidden during onboarding, so it needs onboarding to exist first. It needs no service worker; offline use stays out of scope.

M1e and M1g come before M1z, approved in the gym-exercises plan on 2026-10-30. The gym is the first sport to get right. Moving gym activities into typed tables (G4) is cheapest before production holds athlete data. M1e comes first because M1g's prompt changes are checked by its smoke sets, and its exercise tools need the MCP server. M2m follows the media license spike and doesn't block a release; until then the exercise card shows text only. M3's admin upload and ingestion can start any time after M1z. Its research documents, the embedding spike and the `/research-knowledge` skill need no production and can land earlier, owner-directed 2026-10-31.

Gym comes first after M1z, owner-directed 2026-11-01: M2q and M3, then M2g, then M2f, then M2p, then M2c and M2r (owner-directed 2026-12-25), with M2a and M2h alongside M2r (owner-directed 2026-12-26), then M2b, then the rest of M2. Gym is the sport the owner logs, questions still end on a fixed "not yet", and naming a new exercise stays weak until M3's search. M2q needs no knowledge base, so it lands first and M3 adds citations to it. M2m is listed after M3 because it follows the media research and blocks nothing; M2g shows its media when it exists. M2f follows M2g, owner-directed 2026-11-23: the gym serves athletes with different goals, not only lifting, so gym is widened before other sports' work starts. M2p follows M2f, owner-directed 2026-11-27: it builds on M2f's machine settings and M2g's exercise progress, and needs no venue, so it doesn't wait for M2a. Its spike runs first, because its numbers can change the model choice.

Climbing questions keep the "not yet" reply until the rest of M2, owner-directed 2026-11-02, so B8 is complete only then. Cycling questions get answers in M2r, owner-directed 2026-12-25. How a question counts as gym, including one that names no sport, is settled at M2q's plan gate and recorded in this PRD or ADR-0008 there.

G13 binds from the first production deploy onward. From then on, every schema change preserves existing data (ADR-0024).
