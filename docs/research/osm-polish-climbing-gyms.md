# Research — Polish climbing gym coverage in OpenStreetMap

| | |
|---|---|
| Ticket | #1024 |
| Read on | 2026-12-30 |
| Feeds | ADR-0027; M2b `import-venues` and `VenueDirectorySource` |

## Questions

1. What share of a named benchmark of active Polish climbing gyms does OpenStreetMap cover, and what are the misses and false positives under different Overpass QL filters?
2. Is **Eiger** in Wrocław (ul. Fabryczna 10) present in OpenStreetMap with usable tags, ID, and URL — and if any tags are missing, what is the gap?
3. What exact, reproducible tag filter should `import-venues --country PL` use, and how should missing `indoor=yes` tags, missing `climbing:*` tags, missing `addr:city`, and duplicate OSM nodes be handled?
4. Is the public Overpass API instance (`overpass-api.de`) acceptable under its usage policy and feasibility limits, or should M2b prefer the Geofabrik `poland-latest.osm.pbf` extract fallback?
5. What attribution and provenance fields are required to comply with ODbL and PRD 0015 G10 / B32?

## Findings

All Overpass API queries were executed read-only against `https://overpass-api.de/api/interpreter` on **2026-12-30T15:15:57Z** (OSM base timestamp **`2026-12-30T15:14:15Z`**). No user data was sent. Raw JSON responses stayed in scratch storage outside the repository.

### 1. Coverage against a named Polish climbing gym list, queries, and filter variants

#### Queries executed

**Broad `sport=climbing` query (baseline, returns gyms + outdoor crags/cliffs/routes):**

```overpassql
[out:json][timeout:90];
area["ISO3166-1"="PL"]["admin_level"="2"]->.pl;
nwr["sport"="climbing"](area.pl);
out center tags;
```

Result: **4,425 elements** (`node`: 865, `way`: 3,490, `relation`: 70). The vast majority are natural rock features (`natural=bare_rock`: 1,779; `natural=cliff`: 1,616; `leisure=climbing`: 1,565; `climbing=route_bottom`: 659). Only **9** elements in the entire country have `indoor=yes` (1 has `indoor=no`; 4,415 omit `indoor`).

**Supplementary query for semicolon-delimited / alternate `sport` tags (excludes exact `sport=climbing`):**

```overpassql
[out:json][timeout:60];
area["ISO3166-1"="PL"]["admin_level"="2"]->.pl;
(
  nwr["sport"="bouldering"](area.pl);
  nwr["climbing:boulder"="yes"]["sport"!="climbing"](area.pl);
  nwr["climbing:sport"="yes"]["sport"!="climbing"](area.pl);
  nwr["climbing:toprope"="yes"]["sport"!="climbing"](area.pl);
  nwr["sport"~"climbing",i]["sport"!="climbing"](area.pl);
  nwr["sport"~"bouldering",i]["sport"!="bouldering"]["sport"!~"climbing",i](area.pl);
);
out center tags;
```

Result: **223 elements**, dominated by `sport=climbing_adventure` (147, high ropes courses / trampoline parks) and `<none>` (30). A follow-up check `nwr["sport"~"bouldering",i]["sport"!="bouldering"]["sport"!~"climbing",i](area.pl);` returned **0** elements on `2026-12-30`. However, the supplementary query uncovered **24** semicolon-delimited `climbing` entries on `sports_centre` / `sports_hall` / `pitch`, including major real climbing gyms missed by exact `sport=climbing`: **AVATAR Centrala Ruchu** (`sport=climbing;gymnastics`), **Cube Baldy & kawa** (`sport=climbing;bouldering`), **Skarpa Bytom** (`sport=climbing;fitness`), **K2 arena** (`sport=climbing; fitness; gym`), and a second **Triblok** node (`sport=bouldering;climbing`).

#### Filter variant comparison

| Variant | Filter logic (within `ISO3166-1=PL`, `admin_level=2`) | Total | Named | `indoor=yes` | `climbing:boulder` present | `climbing:sport` present | Benchmark hits (of 34) |
|---|---|---:|---:|---:|---:|---:|---:|
| V1 | `sport=climbing` (no `leisure` filter) | 4,425 | 3,825 | 9 | 92 | 1,254 | 31/34 (91.2%) |
| V2 | `sport=climbing` ∧ `leisure ∈ {sports_centre, sports_hall, pitch}` | 169 | 94 | 9 | 13 | 7 | 27/34 (79.4%) |
| V3 | V2 ∧ `indoor=yes` | 9 | 8 | 9 | 3 | 2 | 5/34 (14.7%) |
| V4 | token `climbing` in `sport` ∧ `leisure ∈ {sports_centre, sports_hall, pitch}` | 193 | 116 | 10 | 14 | 8 | 30/34 (88.2%) |
| V5 | token `climbing` or `bouldering` in `sport` ∧ `leisure ∈ {sports_centre, sports_hall, pitch}` | 193 | 116 | 10 | 14 | 8 | 30/34 (88.2%) |
| V6 | token `climbing` or `bouldering` in `sport` ∧ `leisure ∈ {sports_centre, sports_hall}` ∧ `name` present | 116 | 116 | 9 | 10 | 7 | **30/34 (88.2%)** |

Key observations:
- Requiring `indoor=yes` (V3) **drops 94.7%** of V2 candidates (160 of 169 omit `indoor`) and 92.2% of V6 named gyms (107 of 116 omit `indoor`).
- `sport=bouldering` alone matches **0** `sports_centre`/`sports_hall`/`pitch` elements in Poland (V4 and V5 both return 193).
- `leisure=pitch` contributes **10** elements in V5, and **all 10 are unnamed**. Dropping `pitch` keeps 100% of named gyms (116/116).
- `leisure=sports_hall` adds **4** named multi-sport municipal halls in V6 (none matched V2).
- **77** elements in V5 have no `name` tag (`sports_centre`: 66, `pitch`: 10, `sports_hall`: 1).
- In V6 (`n=116`), only **73 (62.9%)** carry `addr:city`, only **10 (8.6%)** carry `climbing:boulder`, and only **7 (6.0%)** carry `climbing:sport`.
- Multi-sport token matching avoids `sport=climbing_adventure` (147 high-ropes/trampoline venues). It still includes a few multi-sport municipal halls (e.g. `OSiR Ochota`, `Hala Sportowo - Widowiskowa` in Mielec, `Hala Lodowa` in Zakopane) that list `climbing` among other sports; these legitimately contain climbing walls.

#### Named benchmark (34 active Polish climbing gyms across 14 cities)

*Excluded from denominator:* Katowice **Transformator** (reported closed/historical; excluded pending no active venue — see Open questions).

| # | City | Gym | OSM element | `sport` | `leisure` | `indoor` | `addr:city` | V2 | V6 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Warszawa | Murall Annopol | `node/4216846912` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 2 | Warszawa | Murall Krakowska | `node/9718263054` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 3 | Warszawa | Murall Górczewska | `node/13923403985` | `climbing` | `sports_centre` | *missing* | *missing* | HIT | HIT |
| 4 | Warszawa | Arena Wspinaczkowa Makak | `node/4217664392` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 5 | Warszawa | Crux Boulder | `node/4222629925` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 6 | Warszawa | Obiekto | `node/8561076861` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 7 | Warszawa | Camp4 | `node/11967497549` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 8 | Warszawa | Arena wGórę | `node/1973003979` | `climbing` | `sports_centre` | *missing* | Warszawa | HIT | HIT |
| 9 | Kraków | AVATAR Centrala Ruchu | `node/3992530690` | `climbing;gymnastics` | `sports_centre` | `yes` | Kraków | **MISS** | **HIT** |
| 10 | Kraków | MOOD Boulder | `node/10649750005` | `climbing` | `sports_centre` | *missing* | *missing* | HIT | HIT |
| 11 | Kraków | Cube Baldy & kawa | `node/7272873439` | `climbing;bouldering` | `sports_centre` | *missing* | *missing* | **MISS** | **HIT** |
| 12 | Kraków | Bronx Bouldering | `node/7272859518` | `climbing` | `sports_centre` | `yes` | Kraków | HIT | HIT |
| 13 | Kraków | Forteca | `node/7272867973` *(also `way/233355346`, `node/6394936944`)* | `climbing` | `sports_centre` | *missing* (`yes` on `6394936944`) | Kraków | HIT | HIT |
| 14 | Wrocław | **Eiger** | `node/1365362489` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 15 | Wrocław | Fabryczna Boulder | `node/5109841236` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 16 | Wrocław | Zerwa | `node/9585636940` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 17 | Wrocław | Flow Climbing Space | `way/101562823` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 18 | Wrocław | Groto | `node/6829877232` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 19 | Wrocław | Lokal 32 | `node/7856464616` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 20 | Wrocław | Fpinka | `node/3470043791` | `climbing` | `sports_centre` | *missing* | Wrocław | HIT | HIT |
| 21 | Wrocław | CW Tarnogaj | `node/2445206004` | `climbing` | `sports_centre` | *missing* | *missing* | HIT | HIT |
| 22 | Gdańsk | Elewator | `node/4335081311` | `climbing` | `sports_centre` | *missing* | Gdańsk | HIT | HIT |
| 23 | Gdynia | Triblok | `node/14350036998` *(dup `node/8202303813`)* | `climbing` *(dup `bouldering;climbing`)* | `sports_centre` | *missing* | Gdynia | HIT | HIT |
| 24 | Poznań | Climbing Spot | `node/1084218707` *(+ Widłakowa `node/2529794065`)* | `climbing` | `sports_centre` | `yes` | Poznań | HIT | HIT |
| 25 | Poznań | Blok Line | `node/1685832944` | `climbing` | `sports_centre` | `yes` | Poznań | HIT | HIT |
| 26 | Poznań | Blok Haus | *not found* | — | — | — | — | **MISS** | **MISS** |
| 27 | Łódź | Fabryka Wspinania (Zatoka Sportu) | *not mapped separately* (`way/446178342` is `sport=multi`) | — | — | — | — | **MISS** | **MISS** |
| 28 | Gliwice | Chwyciarnia | `node/11711709418` | `climbing` | `sports_centre` | `yes` | Gliwice | HIT | HIT |
| 29 | Sosnowiec | Sport Poziom 450 | `way/189308365` | `climbing` | `sports_centre` | *missing* | Sosnowiec | HIT | HIT |
| 30 | Bytom | Skarpa Bytom | `way/807954724` | `climbing;fitness` | `sports_centre` | *missing* | *missing* | **MISS** | **HIT** |
| 31 | Katowice | BLOKatowice | `way/202031458` | `climbing` | *missing* | *missing* | Katowice | **MISS** | **MISS** |
| 32 | Szczecin | Big Wall | `way/707603532` | `climbing` | `sports_centre` | *missing* | *missing* | HIT | HIT |
| 33 | Lublin | Kotłownia (ul. Cisowa 11) | *not found* | — | — | — | — | **MISS** | **MISS** |
| 34 | Białystok | CW FLASH | `node/11469089870` | `climbing` | `sports_centre` | *missing* | Białystok | HIT | HIT |

**Misses and edge cases:**
- **4 misses in V6 (30/34 = 88.2%):**
  1. **BLOKatowice** (Katowice, Karoliny 18) — **exists in OSM** as `way/202031458` with `sport=climbing`, but **lacks `leisure=*`**.
  2. **Blok Haus** (Poznań, ul. Św. Michała) — absent from OSM (neither `sport=climbing` nor name match inside Poznań).
  3. **Fabryka Wspinania** (Łódź, Aleje Politechniki 10) — not mapped separately; only the host complex `way/446178342` (`B28 Zatoka Sportu`, `leisure=sports_centre`, `sport=multi`) exists.
  4. **Kotłownia** (Lublin, ul. Cisowa 11) — absent from OSM; `Cisowa 11` maps only the industrial building (`way/220489809`) and unrelated tenants (`Strefa Wysokich Lotów`, `Inter Cars`, `Wikana`).
- **Additional untagged real-gym edge cases observed in Poland (outside the 34-gym list):** `node/1253893539` (`Centrum Wspinaczkowe "Totem"`, `sport=climbing`, missing `leisure`), `node/1749732976` (`Trango Towers`, `sport=climbing`, `leisure=yes`).
- **Duplicate OSM entries:** **Triblok** (Gdynia, Partyzantów 34) has two separate nodes ~15 m apart (`node/14350036998` with `sport=climbing` and `node/8202303813` with `sport=bouldering;climbing`).
- **False-positive avoidance:** `way/133475399` (`Park linowy`), `node/5352341966` (`GoJump`), and 145 other high-ropes/adventure parks use `sport=climbing_adventure`, so using a token-delimited regex rather than substring matching excludes them cleanly.
- What this benchmark does not settle: it measures 34 well-known commercial gyms in 14 cities; coverage of smaller regional or university walls is likely lower.

### 2. Verification of Eiger (Wrocław, ul. Fabryczna 10)

Queried inside Wrocław (`area["name"="Wrocław"]["admin_level"="6"]`) by name (`Eiger`), address (`Fabryczna 10`), and `sport~"climbing|bouldering"` on `2026-12-30T15:15:57Z`. Official venue website: [eiger.pl](https://eiger.pl).

- **Status:** **PRESENT** in OpenStreetMap and matched by both V2 and V6.
- **OSM type & ID:** `node/1365362489`
- **Source URL:** https://www.openstreetmap.org/node/1365362489
- **Coordinates:** `51.1104422, 16.9922444`
- **Exact tags observed:**
  ```json
  {
    "addr:city": "Wrocław",
    "addr:housenumber": "10",
    "addr:postcode": "53-609",
    "addr:street": "Fabryczna",
    "contact:phone": "+48 71 35 650 35",
    "contact:website": "http://www.eiger.pl/",
    "leisure": "sports_centre",
    "name": "Eiger",
    "opening_hours": "Mo-Fr 08:00-22:00; Sa,Su 10:00-22:00",
    "sport": "climbing"
  }
  ```
- **Tagging gaps on Eiger:**
  - `indoor` is **missing** (so V3 `indoor=yes` drops Eiger!).
  - `climbing:boulder`, `climbing:sport`, `climbing:toprope`, and `climbing:speed` are **all missing**.
  - Website is stored under `contact:website` (`http://`), not `website`.
  - Note: nearby `way/1309358991` / `way/1309358992` (`Eigerek`, `leisure=climbing` / no `leisure`) is an unrelated outdoor rock/boulder name match and is cleanly excluded by V6.

### 3. Reproducible filter, missing `indoor` tags, and normalization rules

Recommended Overpass QL filter (V6):

```overpassql
[out:json][timeout:90];
area["ISO3166-1"="PL"]["admin_level"="2"]->.pl;
(
  nwr["leisure"~"^(sports_centre|sports_hall)$"]["sport"~"(^|;)\\s*(climbing|bouldering)\\s*(;|$)"]["indoor"!="no"]["name"](area.pl);
);
out center tags;
```

Handling of missing or noisy tags:
- **Missing `indoor` tag:** **Do not require `indoor=yes`.** It is absent on **107 of 116** (92.2%) named Polish climbing gyms in V6, including Eiger. The sole `indoor=no` element in Poland (`way/1460780134`, `Ninja Park`, `leisure=playground`) is already excluded by `leisure`, and `["indoor"!="no"]` enforces exclusion of explicit outdoor walls directly in the query (so **0 of 116** V6 rows carry `indoor=no`).
- **Missing `climbing:boulder` / `climbing:sport`:** Present on only **10/116** and **7/116** gyms respectively. Store them as nullable/optional booleans (`None` when absent), never defaulting missing tags to `false`.
- **Missing `addr:city`:** Absent on **43/116** (37.1%) named gyms (including Murall Górczewska, Mood, Cube Baldy & kawa, Tarnogaj, Big Wall, Skarpa Bytom). Allow `city` to be `NULL` in `venues` (or derive from reverse-geocoding offline later, never per request).
- **Duplicate nodes (e.g. Triblok):** Upsert keyed on `(osm_type, osm_id)` as required by ADR-0027, and handle multiple nearby matches at query time via ADR-0027's existing choice card (within `venue_match_radius_m`).
- **Missing `leisure` tag (e.g. BLOKatowice, Totem):** Accepting elements without `leisure` would drag in natural rocks/routes unless tightly filtered with `natural` absent, `climbing` absent, and `playground` absent — a noisier heuristic. Keep the clean V6 filter for M2b v1; document the 4 misses (and let athletes add any missing gym directly via ADR-0027's `athlete_venues` / "new gym").
- **Website fallback:** Read `website` first, falling back to `contact:website` (Eiger uses `contact:website`).

Per the [OSM Wiki: Climbing](https://wiki.openstreetmap.org/wiki/Climbing), climbing gyms are mapped with `sport=climbing` on `leisure=sports_centre` or `leisure=sports_hall` (with `climbing:boulder`, `climbing:sport`, `climbing:toprope`, `climbing:speed` optional).

### 4. Public Overpass API vs Geofabrik extract fallback

| Criterion | Public Overpass API (`overpass-api.de`) | Geofabrik `poland-latest.osm.pbf` |
|---|---|---|
| Usage policy | Intended for the OSM community, one-off manual queries, and QA scripts; bulk/commercial apps are asked to self-host or pay ([Overpass API wiki](https://wiki.openstreetmap.org/wiki/Overpass_API)). Our app is non-commercial (PRD 0015 G17), and an admin-run import runs once a month (~1–2 requests/month). | Static HTTP download with no query rate limit on the server once downloaded ([Geofabrik Poland](https://download.geofabrik.de/europe/poland.html)). |
| Size / bandwidth | Single Poland query returned **4,425** elements in **< 10 s** (V6 returns only **116** elements, tens of KB). | **2,135,934,965 bytes (~1.99 GiB)** (`HTTP HEAD` on `2026-12-30`, `Last-Modified: Wed, 30 Dec 2026 01:17:34 GMT`), updated daily. |
| Compute / dependencies | Pure HTTP POST (`httpx`), zero extra system dependencies. | Requires local PBF parsing (e.g. `osmium-tool` / `pyosmium`) and ~2+ GB disk/RAM during import. |
| Reliability | Subject to IP-based automated quotas / load-shedding (`rate_limited` / HTTP 429 or 504) during peak load ([Overpass API status](https://overpass-api.de/api/status)). | Predictable CDN/mirror download; deterministic offline filtering. |
| Freshness | Live (base timestamp lag ~2 minutes during this spike). | Daily snapshot (~14 hours lag during this spike). |

**Verdict:** For a **non-commercial** (G17), **admin-run, monthly bulk import** sending ~1 small query per country (`V6` returns 116 elements in Poland), **the public Overpass API is acceptable and far lighter than downloading a 2.0 GiB PBF file**. Keep Geofabrik `poland-latest.osm.pbf` + `osmium` documented as the offline fallback behind `VenueDirectorySource` if Overpass availability degrades or if the project ever becomes commercial (G17).

### 5. Attribution and provenance (ODbL, PRD 0015 G10 & B32)

Per [OpenStreetMap Copyright and License](https://www.openstreetmap.org/copyright) (ODbL), PRD 0015 G10, and ADR-0016 invariant 1:
- Every displayed directory venue (and any UI listing/confirmation badge backed by `venues`) must show **`© OpenStreetMap contributors`** linking to `https://www.openstreetmap.org/copyright` **together with the `fetched_at` date** (G10: "shown with that source and the date it was fetched"; ADR-0016 invariant 1). The existing design mock `docs/design/mocks/venue-confirmation.html` includes the ODbL link and needs the fetch date added when M2b implements the UI.
- Each stored row in `venues` carries:
  - `source = "openstreetmap"`
  - `osm_type` (`node` | `way` | `relation`), `osm_id` (bigint)
  - `source_url = "https://www.openstreetmap.org/<osm_type>/<osm_id>"`
  - `fetched_at` (UTC timestamp of the import, stored and formatted as the displayed fetch date in the UI).
- The `venues` table holds only public directory data (zero user data, ADR-0016 invariant 2).

## Recommendations for this project

1. **Use the token-safe V6 Overpass QL filter** (`leisure~"^(sports_centre|sports_hall)$"` + `sport~"(^|;)\\s*(climbing|bouldering)\\s*(;|$)"` + `indoor!="no"` + `name` present, `out center tags`) in `import-venues --country PL` instead of exact `sport=climbing` or `indoor=yes`. It raises active benchmark coverage from **27/34 (79.4%)** to **30/34 (88.2%)**, avoids the **147** `climbing_adventure` false positives, and drops the **10** unnamed `leisure=pitch` rows. (Points to Findings 1 & 3; updates ADR-0027 *Consequences*.)
2. **Never require `indoor=yes`, `addr:city`, or `climbing:*` flags** during import; keep `["indoor"!="no"]` in the query to exclude explicit outdoor walls. Store `climbing:boulder` and `climbing:sport` as nullable booleans and fall back from `website` to `contact:website`. (Points to Findings 1, 2 & 3; Eiger itself lacks `indoor` and `climbing:*`.)
3. **Keep public Overpass API as the initial `VenueDirectorySource` adapter** (non-commercial G17, monthly admin CLI, polite `User-Agent`, retry/backoff on 429/504), with Geofabrik `poland-latest.osm.pbf` (~2.0 GiB, updated daily) as the documented fallback if Overpass policies or reliability change or if G17 no longer holds. (Points to Finding 4.)
4. **Display `© OpenStreetMap contributors` + ODbL link + `fetched_at` date** (and store `source_url`) wherever directory venues are stored or shown, matching G10, B32, ADR-0016 invariant 1, and ADR-0027. Note that `docs/design/mocks/venue-confirmation.html` needs the fetch date added for M2b. (Points to Finding 5.)
5. **Deduplication / missing gyms:** Expect duplicate OSM nodes (like Triblok) and occasional missing gyms (like Blok Haus, Fabryka Wspinania, Kotłownia, and untagged BLOKatowice). Athletes can always create missing gyms directly in `athlete_venues` (ADR-0027). No change to ADR-0027 *Decision* or *Invariants* is needed.

## Open questions

- Katowice **Transformator** was excluded from the active benchmark denominator because it is reported as a former/closed facility; no primary closure notice URL was verified during this spike.
- Should a future enhancement consider an explicit allowlist or manual OSM contribution to add `leisure=sports_centre` on `BLOKatowice` (`way/202031458`) and map `Blok Haus`, `Fabryka Wspinania`, and `Kotłownia` upstream in OpenStreetMap? (Upstream OSM edits would immediately benefit V6 without complicating the filter.)
- When `addr:city` is missing (43 of 116 Polish gyms in V6), is `city = NULL` acceptable for M2b v1, or should an admin import run a one-time offline boundary lookup against Poland's `admin_level=6/8` polygons?

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| [OpenStreetMap Overpass API (`overpass-api.de/api/interpreter`)](https://overpass-api.de/api/interpreter) | Live public API (OSM base `2026-12-30T15:14:15Z`) | 2026-12-30 |
| [OSM Wiki: Climbing](https://wiki.openstreetmap.org/wiki/Climbing) | Official docs | 2026-12-30 |
| [OSM Wiki: Overpass API](https://wiki.openstreetmap.org/wiki/Overpass_API) | Official docs (usage policy & rate limits) | 2026-12-30 |
| [OpenStreetMap Copyright and License (ODbL)](https://www.openstreetmap.org/copyright) | Official docs / license | 2026-12-30 |
| [Geofabrik Poland extract (`poland-latest.osm.pbf`)](https://download.geofabrik.de/europe/poland.html) | Official extract provider (`HEAD`: 2,135,934,965 bytes, `Last-Modified: Wed, 30 Dec 2026 01:17:34 GMT`) | 2026-12-30 |
| [Eiger Wrocław official site](https://eiger.pl) | Official venue site | 2026-12-30 |
| [OSM node/1365362489 — Eiger](https://www.openstreetmap.org/node/1365362489) | Primary OSM element | 2026-12-30 |
