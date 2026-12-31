# ADR 0027 — Venues, gym grading and device location

| | |
|---|---|
| Status | Accepted |
| Date | 2026-10-22 |
| Related | PRD-0006 (B20, B23, B27–B32, F6, F18, F19, G10), ADR-0004, ADR-0006, ADR-0014, ADR-0015, ADR-0016, ADR-0017, ADR-0018, ADR-0020, ADR-0022, ADR-0024 |

## Context

Most climbing logs come from gyms, and a gym grade means nothing without the gym. The project owner's experience of Polish gyms (owner-provided, 2026-10-22):

- **Bouldering:** every gym uses its own grades, either numbers on a closed range (1–9, 1–10) or colours. None of them uses Fontainebleau.
- **Lead and top rope:** French, and in Poland sometimes the Polish (Kurtyka, or "Krakowska") scale. thecrag gives VI.2 = 6c and VI.3 = 7a ([thecrag, Poland](https://www.thecrag.com/en/climbing/poland)).

So a bare "6" on a boulder is gym 6 at one particular gym. It is not 6A. Turning it into 6A would be wrong in a way the athlete notices. Today a bare number gets no scale and stays unconverted (`domain/sports/climbing/normalize.py`), but nothing records which gym it came from, and B20 assumes every grade has a French equivalent.

The owner also wants the app to fill in the gym from the phone's location. That is opt-in, and the position is never stored. PRD-0006 splits the work in two: venues and gym grading first (M2a), then location (M2b).

## Decision

**Venues belong to the athlete.**
- A new user-owned table, `athlete_venues`: `id`, `user_id` (FK `users` CASCADE, joins account deletion, G7), `name`, `disciplines` (a subset of `boulder`, `lead`, `top_rope`), `boulder_grading` and `route_grading` (each a nullable `VenueGrading`, below; null until the athlete says how the gym grades, amended 2026-12-26), `directory_venue_id` (nullable FK to `venues`, M2b), `created_at`, `updated_at`. `UNIQUE (id, user_id)` and `UNIQUE (user_id, lower(name))`.
- `training_sessions` and the `session_drafts` draft gain a nullable `athlete_venue_id`, keyed with `user_id` as ADR-0022's 2026-10-13 amendment requires, `ON DELETE SET NULL (athlete_venue_id)`. The venue is part of the session envelope rather than the climbing payload, because a gym sport venue would reuse it. Adding it is an expand-only migration (ADR-0024).
- Venues are added and edited in onboarding's climbing step and in Settings → My gyms. A draft card can also create one: "new gym: Murall".

**Gym grading is its own scale, and code never converts it.**
- `VenueGrading` is one of:
  - `numbers` on a range `{min, max}`;
  - `colours`: an ordered list of colour names;
  - a standard scale: `french`, `font`, `kurtyka` or `uiaa`, or the best-effort `v` or `yds` (PRD 0008 G15).
- The climbing payload's `GradeScale` gains `gym`, `kurtyka` and `uiaa` (amended 2026-12-26). A gym grade is stored as `{original: "6", scale: "gym"}`, and the session's venue says whose gym. Adding these values bumps `CLIMBING_PAYLOAD_VERSION` (ADR-0022 invariant 4).
- A `gym` grade has an equivalent only from a mapping the athlete has entered for that venue (each gym step → a French or Font grade). The mapping is stored in the venue's `VenueGrading`, as an optional `{original, scale}` on each step. The equivalent is worked out when the grade is shown ("6 (Murall) ≈ 6B") and never written to the climb: a `gym` grade's `french` and `ordinal` stay null, mapped or not, in M5 too (amended 2026-12-26). ADR-0016's conversion module skips `gym` grades. Where a page shows grades in the athlete's display scale, it shows a gym grade as typed, with the gym's name.
- In the extraction context, the athlete's venues reach `climbing.extract` as name, disciplines and grading. The template keeps every grade exactly as typed, which it already does. Scale detection in code reads the venue: a bare number or a colour at a numbers or colours venue is `gym`. A letter grade keeps the scale it is written in. A bare number with no venue, or at a venue with no grading, keeps `scale: null`. `uiaa` is set only at a venue graded in UIAA; without one, a UIAA grade stays as typed until M5 (amended 2026-12-26).

**The draft's venue is a closed-set pick.**
- The draft's venue comes from the first of these that applies:
  - a venue named in the message;
  - the venue of the session the log joins (ADR-0014, amended 2026-12-26);
  - the athlete's only venue that offers the climb's discipline, when the log reads indoor (a gym number or colour);
  - the device position (M2b).
- When several venues stay plausible, the athlete gets a choice card (ADR-0015): their venues, plus "Outdoors" and "Another gym". Otherwise the field stays empty.
- Picking among the athlete's venues may go to Jev (ADR-0020) where evals show it helps. The deterministic fallback is the rule above. Venue names enter the decision state, and user identity never does.

**M2b: a shared gym directory, imported in bulk.**
- A new shared reference table, `venues`, laid out like ADR-0016's tables and not user-scoped: name, city, country, latitude, longitude, `climbing:boulder` and `climbing:sport` flags, `osm_type`, `osm_id`, `source = "openstreetmap"`, `source_url`, `fetched_at`.
- A `VenueDirectorySource` port, plus an admin CLI, `uv run ai-trainer import-venues --country PL`, which pulls every climbing gym in a country through Overpass in one query and upserts the rows.
  - OSM tags climbing gyms as `sport=climbing` on `leisure=sports_centre`, `leisure=sports_hall` or `leisure=pitch`, with `indoor=yes` where mappers set it ([OSM wiki: Climbing](https://wiki.openstreetmap.org/wiki/Climbing)). The spike fixes the exact filter.
  - The import sends no user data at all, so ADR-0016 invariant 2 holds as written.
- Venues from the directory are shown with "© OpenStreetMap contributors" and a link to the ODbL ([OSM copyright](https://www.openstreetmap.org/copyright)), as G10 requires.

**M2b: device location is opt-in, used once and dropped.**
- `users.location_consent_at` (timestamptz NULL, an expand-only migration). Null means off. Onboarding and Settings set it when the athlete opts in and clear it when they opt out. Opting out is one tap, the same as opting in ([GDPR Art. 7(3)](https://gdpr-info.eu/art-7-gdpr/)), and the timestamp lets us demonstrate the consent (Art. 7(1)).
- When it is null, the page holds no geolocation code path that can run. The composer never calls `navigator.geolocation`, so the app doesn't even guess.
- When it is set, the composer calls `getCurrentPosition` once the athlete focuses it, so reading the position doesn't add to send time (G14):
  - It uses a short timeout and a few minutes' `maximumAge`.
  - It rounds latitude and longitude to 3 decimals (about 100 m) in the browser.
  - It sends them with the message as POST form fields, only when they're ready by send time. A missing position never blocks or delays a send.
- The browser's permission is separate from ours: it needs HTTPS and its own prompt ([MDN: Geolocation API](https://developer.mozilla.org/en-US/docs/Web/API/Geolocation_API)). The opt-in tap in onboarding and Settings triggers that prompt straight away. If the Permissions API reports `denied`, Settings says so and explains how to allow it.
- On the server, the position is a `GeoPoint` value object, alive only for the request. It is matched against `venues` within `venue_match_radius_m` (default 300) in Postgres. The table has a few hundred rows, so no PostGIS is needed. It is used only when the drafted session is happening now: today in the athlete's timezone (ADR-0014), and no relative-past date such as "yesterday", within `venue_location_window_min` (default 180).
  - One match: the draft is prefilled with the athlete's venue linked to that directory venue, or with "new gym: <name>".
  - Several matches: a choice card.
  - No match: nothing.

### Invariants

1. Code never converts a gym grade on its own. A `gym`-scale grade has an equivalent only from the athlete's own mapping for that venue, worked out on read and never stored on the climb (amended 2026-12-26), and a bare number is never read as Font, French or V.
2. A device position is never stored, logged or sent anywhere. It never appears in a table, a chat message, a draft, an `llm_calls` row, a trace, `LLM_DEBUG_LOG`, an application log, a prompt or decision state, or a request to any external service. It arrives only in a POST body, never in a URL. A test asserts this.
3. No geolocation call runs unless `users.location_consent_at` is set. Turning location off takes effect on the next page render.
4. Position prefills a draft field and nothing more. The athlete confirms or changes the venue on the draft card, as for every AI-made change.
5. `athlete_venues` is user-scoped (ADR-0004 invariant 1). `venues` holds only public directory data and is never written from an athlete's input.
6. The gym directory is reached only through `VenueDirectorySource`, by the admin import, never per request.

## Alternatives considered

- **A shared venue table that athletes edit.** One athlete's mistake would change everyone's grades, and it would need moderation. A per-athlete table can be promoted to shared later, once several athletes agree on the same grading.
- **Querying OSM or a places API with each log's position.** That would send a user's position out of the app, against ADR-0016 invariant 2. A bulk import needs no user data. Google Places also limits how long results may be cached, which conflicts with ADR-0016's cache-first rule.
- **Converting gym grades with a generic table ("gym 6 ≈ 6B").** Every gym grades differently. That is the owner's experience above, and the reason for invariant 1.
- **Storing a coarse position on the session for later stats.** Nothing in the PRD needs it, and not storing it keeps the consent story simple.

## Consequences

- M2b spike completed 2026-12-30 (#1024, [osm-polish-climbing-gyms.md](../research/osm-polish-climbing-gyms.md); OSM base `2026-12-30T15:14:15Z`):
  - **Coverage:** A token-safe Overpass filter — `nwr["leisure"~"^(sports_centre|sports_hall)$"]["sport"~"(^|;)\\s*(climbing|bouldering)\\s*(;|$)"]["indoor"!="no"]["name"](area.pl); out center tags;` — returns **116** named venues in Poland and matches **30 / 34 (88.2%)** active benchmark gyms across 14 cities (vs 27/34 for exact `sport=climbing`). Dropping `leisure=pitch` removes 10 unnamed rows with zero loss of named gyms; token matching catches multi-sport gyms (`AVATAR`, `Cube Baldy & kawa`, `Skarpa Bytom`) while excluding 147 `sport=climbing_adventure` high-ropes parks. Four misses: `BLOKatowice` (`way/202031458`, missing `leisure=*`), `Blok Haus` (Poznań, absent), `Fabryka Wspinania` (Łódź, host `way/446178342` is `sport=multi`), and `Kotłownia` (Lublin, absent). Expect duplicate nodes (e.g. `Triblok` in Gdynia has `node/14350036998` and `node/8202303813`).
  - **Eiger (Wrocław, ul. Fabryczna 10):** Verified present at `node/1365362489` ([osm.org/node/1365362489](https://www.openstreetmap.org/node/1365362489), `51.1104422, 16.9922444`) with `leisure=sports_centre`, `sport=climbing`, `addr:*`, `opening_hours`, `contact:phone`, and `contact:website`, but missing `indoor` and `climbing:*`.
  - **Missing tags:** Do **not** require `indoor=yes` (absent on **107 / 116**, 92.2%, including Eiger); `["indoor"!="no"]` excludes explicit outdoor walls (0/116 V6 rows carry `indoor=no`). Store `climbing:boulder` (present on 10/116), `climbing:sport` (7/116), and `addr:city` (73/116) as nullable.
  - **Source policy & fallback:** For a non-commercial (PRD 0015 G17), monthly admin-run import (~1 query/country, polite `User-Agent`, retry on 429/504), the public Overpass API (`overpass-api.de`) is acceptable. Geofabrik `poland-latest.osm.pbf` (~1.99 GiB, updated daily) stays the documented fallback behind `VenueDirectorySource` if Overpass reliability degrades or G17 stops holding.
  - **Attribution:** Store `source="openstreetmap"`, `osm_type`, `osm_id`, `source_url`, and `fetched_at` (UTC), and **display** `© OpenStreetMap contributors` linking to `https://www.openstreetmap.org/copyright` together with the `fetched_at` date (G10, B32, ADR-0016 invariant 1). `docs/design/mocks/venue-confirmation.html` needs the fetch date added when M2b implements the UI.
- ⚠ The Kurtyka → French table needs a source the owner trusts before `grades.py` uses it. thecrag's table is the starting point.
- On acceptance, ADR-0006 and ADR-0016 note that `gym` and `kurtyka` exist and that conversion skips `gym`, and ADR-0022's Consequences note `athlete_venue_id`.
- Design: Claude Design mocks for Settings → My gyms, the onboarding climbing step (gyms and the location opt-in) and the venue chip on the draft card come before the UI tickets (`/implement-design`, ADR-0019).
- Evals: the `climbing.extract` dataset gains gym cases. "1 6 boulder in 3rd try" at a numbers gym must stay `6`/`gym`, and the same text with no venue must stay `6`/null.
- `CLAUDE.md` gains the stack line and the location non-negotiable. `.claude/rules/python.md` and `.claude/rules/llm.md` carry invariants 1 and 2.
- Owner-directed 2026-12-26, with PRD 0015 v1.8, before M2a's first ticket (nothing is built yet):
  - **Grading may be empty,** so a gym can be added by name alone from the draft card. Its bare numbers get no scale until the athlete says how it grades.
  - **`uiaa`** joins `GradeScale` for gyms graded in UIAA. Reading UIAA without a gym, and converting it, stay in M5.
  - **The mapping lives in the venue's grading JSON,** so adding it later needs no migration. Its equivalent is derived on read, so changing or clearing a mapping leaves no stale value on a saved climb. This replaces "gets `french` and `ordinal`" in the Decision and in invariant 1.
  - **One venue per session.** Which logs join a session at a gym is ADR-0014's (its 2026-12-26 amendment). Deleting a gym keeps its sessions; their grades then show as typed, with no gym name and no equivalent.
- Owner-directed 2026-12-26 (#967): Settings shows My gyms to an onboarded athlete who has climbing among their sports, or who already has a gym saved.
- Owner-approved 2026-12-27 (#970): "Outdoors" picked on a draft card is kept as `outdoors` in the draft's JSON (`SessionDraft`), so the card can tell it from no gym set. The saved session stores only a NULL `athlete_venue_id`, as it does with no gym set.
- Owner-approved 2026-12-29 (#975): a pending new gym name typed on a draft card waits as `new_gym_name` in `session_drafts.draft` JSONB (`SessionDraft`) until confirm creates or reuses the `athlete_venues` row (with empty grading) in the same transaction and clears `new_gym_name`. Matching an existing gym (case-insensitive) reuses it immediately; picking a saved gym or `outdoors` clears `new_gym_name`. No migration is needed.
- Owner-approved 2026-12-30 (#982): a climb on a training board (PRD 0015 B55) is never read against the gym's grading, so its bare number keeps `scale: null` even at a numbers gym, and it neither fills the gym nor asks for it. A grade with a scale of its own keeps it.
- Owner-approved 2026-12-31 (#1028): the gym an arrival names (#1026) is looked up among the athlete's own gyms, then in `venues`, before it is proposed. Code does it, with no model, position or request.
  - **How names compare.** As whole words, never by likeness, ignoring case, diacritics, punctuation and one article before the name. The first of these with a hit decides:
    1. A saved gym of that name.
    2. Saved gyms whose name holds every typed word that is no part of a city in the directory; at least one word must be left. When a city is typed, a gym is excluded if its own name holds only another city, or the directory lists its name only in others.
    3. Directory gyms of that name, with or without their city.
    4. Directory gyms whose name and city hold every typed word, at least one of them in the name. A row with no city matches on its name.
  - **Duplicates.** Rows of one name and city are one gym.
  - **What is proposed.** One hit is proposed under its own name, several are choices, and with none the typed name stays. A confirm saves the directory's name ("Eiger"), not the typed one ("eiger Wroclaw"), with no grading.
  - **"Outdoors" is not a choice** when an arrival fits several gyms, because its message already says "gym". The draft card's question keeps it. The #1021 mock shows it, so the web ticket drops it there.
  - **`athlete_venues.directory_venue_id` is not added here,** as this needs no migration. The answered question keeps the directory row's ID, source and fetch date.
  - **Settled while building, proposed for the owner's review with the PR:** a saved gym that differs from the typed name only by letter case is shown as typed, as at #1026, and the confirm uses the saved gym unchanged. A directory name over 80 characters, the limit of `athlete_venues.name`, is skipped. After a confirm, any later log in that chat that names the gym as the arrival typed it is at the confirmed gym, so "eiger Wroclaw" never makes a second one. This doesn't hold when the athlete edited the name before confirming: the typed name then says nothing about the gym they confirmed.
