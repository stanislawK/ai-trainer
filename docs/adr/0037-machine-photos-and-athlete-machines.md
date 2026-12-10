# ADR 0037 — Machine photos and athlete machines

| | |
|---|---|
| Status | Accepted |
| Date | 2026-11-29 |
| Related | PRD-0014 (B47–B50, F25, B16, B38, B44, G14, M2p), ADR-0007, ADR-0008, ADR-0010, ADR-0014, ADR-0015, ADR-0018, ADR-0020, ADR-0021, ADR-0024, ADR-0026, ADR-0027, ADR-0029, ADR-0031, ADR-0032, ADR-0034, ADR-0035; [plan](https://claude.ai/artifact/Mqumj2R37EoC4yRZKgoAFJ) reviewed by the owner 2026-11-27 and 2026-11-29 |

## Context

PRD 0014 lets a gym athlete photograph a machine while logging (B47). The app names the machine and the exercise (B48), remembers the athlete's machines (B49), and shows progress per exercise and machine (B50). No doc covered image input. Two constraints shape the design. Jev reads no images (ADR-0020), so a text model must read the photo before Jev picks. `LlmGatewayPort.run` and `.stream` take only `prompt: str` ([llm_gateway.py](../../src/ai_trainer/application/ports/llm_gateway.py)).

The owner settled these decisions:

- 2026-11-27: the photo is discarded once read; one machine per athlete across gyms, with no venue; reuse a model the app already pays for.
- 2026-11-29: prefer a zero-data-retention upstream but don't require one; a photo with no sets makes a draft entry with no sets; keep a daily photo limit.

## Decision

**Photo route.** `POST /c/{conversation_id}/photos` takes multipart, and only athletes with gym among their sports can use it.

- The browser shrinks the photo to 1024 px and re-encodes it through a canvas, which drops EXIF.
- The server accepts JPEG, PNG or WebP, up to `machine_photo_max_bytes` (default 1.5 MB). Pillow 13 decodes no HEIC without the `pillow-heif` dependency, and an iPhone camera capture already hands the page a JPEG.
- The server re-encodes it again with Pillow, in memory. [`Image.open` raises `DecompressionBombError`](https://github.com/python-pillow/pillow/blob/main/docs/reference/Image.rst) above `2 × MAX_IMAGE_PIXELS`. The route treats `DecompressionBombWarning` as an error and checks the pixel count before decoding, as Pillow's [security handbook](https://github.com/python-pillow/pillow/blob/main/docs/handbook/security.rst) advises. It applies `ImageOps.exif_transpose`, then writes a 1024 px JPEG with no metadata.
- Caddy gets a 2 MB `request_body` exception for `POST /c/*/photos`, set like the knowledge upload's. The 256 KiB matcher must also exclude that path, or the smaller cap wins.

**A photo is a chat turn.** The route saves the user message with its text plus "Photo of a machine", never the bytes. It streams the reply on the same SSE path as a typed turn. A photo routes to gym without asking (ADR-0008). Text sent with the photo still goes through gym extraction. A question with a photo goes to `gym.answer` with the reading. A photo during an open session adds an exercise to that session's draft (B16). A photo with no sets makes a draft entry with the exercise, the machine and no sets. The next text log in the same session fills that entry through session continuity (ADR-0014).

**Reading.** A new template, `gym.machine_read` v1, runs on `z-ai/glm-5.3-flash`, the app's text model.

- Per [`get-model`](https://openrouter.ai/z-ai/glm-5.3-flash) (OpenRouter MCP, 2026-11-29), it takes text, image and video input and costs $0.15 / $0.50 per M tokens. Reasoning is mandatory, default `max`, and supports `max`, `high` and `low`.
- `Settings` sets `low` effort, a pinned upstream that accepts images, and a timeout (ADR-0026). The T2 spike picks the upstream.
- **ZDR is preferred, not required.** If T2 finds a zero-data-retention upstream that reads images within G14 and reads machines accurately, that upstream is pinned. The request never sets OpenRouter's [`provider.zdr`](https://openrouter.ai/docs/guides/features/zdr) flag, so the feature never fails for lack of one.
- The output is `MachineReading`: `is_machine`, `kind`, `brand` and `model` (only if printed), a `description` of at most about 300 characters about the machine only, and up to three likely exercise names. It has no field for people or for settings and loads (ADR-0032).
- The bytes are dropped once the call returns, and only the reading travels on, as text. `google/gemini-3.1-flash-lite-image`, already in use, is the fallback if glm reads the owner's machines badly.

**Gateway.** `LlmGatewayPort.run` and `.stream` take an optional `images: Sequence[ImageInput]` (bytes and media type). `OpenRouterGateway` sends each image as Pydantic AI [`BinaryContent(data=…, media_type=…)`](https://github.com/pydantic/pydantic-ai/blob/main/docs/input.md) beside the prompt text. A template declares in its front matter that it takes images; a call that passes images to a template that doesn't declare them is refused. The test fake records the media type and size, never the bytes. `LLM_DEBUG_LOG` writes only the media type and byte count for an image part.

**Resolution, machine first.**

0. Code compares the reading's kind, brand and model with the athlete's `athlete_machines.match_text` by trigram, above `machine_match_threshold`.
   - With candidates, Jev's new `machine_pick` set chooses one or "new machine" (ADR-0020). A pick is confident only above its threshold and only when the reading has a printed brand or model.
   - Otherwise a choice card lists the candidates by label and last use, plus "New machine" (ADR-0015).
   - A reading with `is_machine` false, or with no likely exercise, gets a choice card with "Type the exercise" and "Try another photo".
1. The exercise comes from the exercises this athlete logged on that machine, then ADR-0031's steps. The catalogue shortlist is narrowed by the machine's equipment.

A typed log that names a machine ("on the Technogym") is matched against `match_text` the same way, so no photo is needed after the first one (B49). When one machine holds at least `usual_machine_share` (default 0.8) of an exercise's entries, the draft prefills it as a chip the athlete can change.

**Data.** All migrations expand only (ADR-0024).

- `athlete_machines` is user-scoped like `athlete_venues`, with these columns:
  - `id`, with `UNIQUE (id, user_id)`;
  - `user_id`, a foreign key to `users` with `ON DELETE CASCADE`, indexed;
  - `label`, NOT NULL, with `UNIQUE (user_id, lower(label))`. Code suffixes a clashing prefilled label ("… 2") before the card shows it.
  - `kind`, NOT NULL;
  - `brand`, `model` and `description`, NULL;
  - `match_text`, NOT NULL, normalised like `alias_norm`, with a GIN trigram index;
  - `created_at`, `updated_at` and `last_used_at`, in UTC.
- It has no photo column and no venue column.
- `gym_exercise_entries.athlete_machine_id` is uuid, NULL. The foreign key `(athlete_machine_id, user_id)` references `athlete_machines (id, user_id)` `ON DELETE SET NULL (athlete_machine_id)` (ADR-0027's pattern). It is added `NOT VALID` and validated in a second revision, with the index built `CONCURRENTLY`.
- Gym payload v9: a draft exercise carries `machine_id` or `machine_new` (label, kind, brand, model, description), never both. v8 reads unchanged.
- The machine row and the link are written only on confirm, through the gym `ActivityStore` (ADR-0032).

**Progress.** Exercise progress (#517) filters by machine and defaults to the machine of the entry it was opened from. "All machines" shows one series per machine, plus one for entries with no machine. Nothing is converted between machines. The draft card shows "Last time on this machine: …" as a reference line and never fills in sets (B38). `exercise_history` returns each entry's machine label (ADR-0010, after #664).

**Limits.** The vision call and each Jev pick count as calls in the per-user budget (ADR-0029). `machine_photo_daily_limit` (default 30 per athlete per local day) refuses the photo route before any model call. The count lives in the process, like ADR-0029's windows: one counter per athlete per local day in the athlete's timezone, read from the `Clock`, and cleared by a restart. Only a photo that passes the size, type and pixel checks and is re-encoded counts; a 413, 415 or 422 does not. The limit is checked before the body is read, and taken after the re-encode. Nothing is written to the database for it.

### Invariants

1. A photo's bytes are never written to the database, the object bucket, disk, a log, a trace, `llm_calls`, `LLM_DEBUG_LOG` or `evals/field/`. Only `evals/smoke/` holds photos: the owner's own, re-encoded, with no people in frame. Traces keep `include_content=False`, and a test asserts it.
2. Metadata is stripped twice before any model sees the photo: by the browser's canvas and by the server's Pillow re-encode. The server never trusts the client's step.
3. The chat message and the prompt history (ADR-0021) hold text only. No later call resends an image.
4. `gym.machine_read` asks about the machine only. `MachineReading` has no field for people, faces, settings or loads, and it never guesses a brand or model that isn't printed.
5. Jev never sees an image, only text candidates. A machine pick without a printed brand or model is never confident.
6. A machine row and an entry's machine link are written only when the athlete confirms the draft.
7. Loads and settings are never compared or converted across machines.

## Alternatives considered

- Keep the photo in a private bucket for thumbnails and re-matching: rejected by the owner (2026-11-27). It would also add retention and consent work.
- A presigned PUT to R2: it stores the photo, against invariant 1.
- Image embeddings in pgvector: they need a stored photo or vector and a new embedding model. An athlete has a handful of machines, so text matching plus a closed Jev pick is enough. Revisit only if the smoke set shows misses.
- A larger vision model (Gemini, GPT): it costs more and adds a provider.
- Machines per gym: rejected by the owner (2026-11-27). It would also make the feature wait for M2a.
- Require a ZDR upstream: rejected by the owner (2026-11-29). It would narrow the upstream choice and could block the feature if no image-capable ZDR upstream meets G14.

## Consequences

- The plan's estimate is about $0.001 a photo. It assumes about 1,500 image tokens, low effort and about 1,000 output tokens; the T2 spike measures the real figure. **Flagged:** OpenRouter's endpoint list doesn't show which upstreams accept images, and the image token count is unverified. T2 records both and checks G14 for photo turns. The owner accepted this ADR on 2026-11-30, before T2. If T2's numbers move the model, the upstream or the effort, that goes through `/tune-prompt`. If they break G14 or the design, this ADR is amended through `/update-docs`.
- **Amended ADRs.** Each carries a pointer to this one, accepted 2026-11-30:
  - 0007: image parts on the gateway.
  - 0008: the new template, and a photo routes to gym.
  - 0010: the machine label in `exercise_history`.
  - 0020: the `machine_pick` set.
  - 0026: settings for `gym.machine_read`.
  - 0029: the 2 MB route cap, and the vision call in the budget.
  - 0031: step 0, and narrowing by equipment.
  - 0032: `athlete_machines`, `athlete_machine_id`, payload v9.
  - 0034: the photo smoke set, and a feedback event when the athlete changes the machine.
- New `Settings` keys:
  - `machine_photo_max_bytes`, default 1.5 MB;
  - `machine_photo_daily_limit`, default 30;
  - `machine_match_threshold`;
  - `usual_machine_share`, default 0.8;
  - `gym.machine_read`'s model, upstream, effort and timeout.
- `CLAUDE.md` gains a stack line and the non-negotiable "A machine photo is read once and never stored, logged or traced, and its metadata is stripped first." `.claude/rules/llm.md` and `.claude/rules/web.md` gain the image rules.
- Claude Design mocks come before any UI ticket (ADR-0019): the camera button, the photo line, the machine chip, the machine choice card and the progress filter.
- Sixteen tickets (T1–T16), through `/create-tickets` after this ADR and PRD 0014 were accepted and approved on 2026-11-30.
  - The spike T2 runs first after the docs.
  - The migration ticket T4 is the only one in flight (ADR-0035).
  - Tickets touching a migration, a prompt, a model setting, the decision gateway, the router or the Caddyfile are `risk:high`.
- Amended 2026-11-30, as the owner directed at #678's plan gate: *Limits* now records how `machine_photo_daily_limit` counts (in the process). The alternative was counting `gym.machine_read` rows in `llm_calls`: it survives a restart, but it counts calls rather than photos and ties the route to that template.
- Owner-directed amendment, 2026-12-08, at [#680](https://github.com/stanislawK/ai-trainer/issues/680)'s plan gate: (a) owner-confirmed openly licensed Wikimedia Commons photos (re-encoded, no EXIF/ICC, no people in frame) may stand in under `evals/smoke/gym.machine_read/` until owner-captured gym photos replace them (narrowing invariant 1 for `evals/smoke/` only); and (b) per [#674](../research/machine-photos.md), `MACHINE_READ_PROVIDER_PREFERENCES` pins the two ZDR image-verified upstreams `["wafer/us", "parasail/fp8"]` sorted by latency (`z-ai/glm-5.3-flash`, `low` effort, `10.0` s timeout).
- Owner-approved amendment, 2026-12-09, at [#684](https://github.com/stanislawK/ai-trainer/issues/684)'s plan gate: a typed machine phrase in a gym log (`machine_phrase` on `ExtractedExercise` / payload v10, cleared before draft storage) resolves in code only against `athlete_machines.match_text` via `MachineRepositoryPort.shortlist` (`machine_match_threshold`, `exercise_shortlist_size`), with no model or Jev call and no choice card: 0 candidates leaves `machine_id = None` and asks nothing; 1 candidate links `machine_id`; >1 candidates links only if narrowing by normalized `candidate.kind` against `exercise.name_as_typed` leaves **exactly 1** candidate, otherwise leaves `machine_id = None` and asks nothing.
- Owner-directed amendment, 2026-12-10, at [#686](https://github.com/stanislawK/ai-trainer/issues/686)'s plan gate:
  - **In-memory POST → SSE handoff (`PendingPhotoStore`):** Because `POST /c/{conversation_id}/photos` saves the user message and returns `partials/chat/sent.html` (which immediately opens `GET /messages/{message_id}/reply` on the same SSE path), the re-encoded `ImageInput` is held in memory only, keyed by `(user_id, message_id)`, with a 60-second `ClockPort` TTL sweep, and popped once when the SSE handler reads it. It is never written to the database, disk, R2, logs, traces, or `llm_calls`.
  - **Retry & missing-photo semantics:** Image bytes are dropped immediately when `MachineReaderPort.read` returns (even on failure). If `MachineReaderPort.read` succeeds and a downstream call (`router`, `gym.extract`, `gym.answer`, or `chitchat`) fails, the text-only `MachineReading` and `user_text` (zero image bytes) are retained in memory under `(user_id, message_id)` for the 60-second TTL so Retry re-runs from the reading without re-reading or keeping the photo. Whenever an unanswered photo message (`is_photo_message(message.text)`) has no in-memory photo and no cached reading (after a failed read, TTL expiry, page reload, or process restart), the reply turn never falls through to the normal text router — it immediately yields `ReplyFailed` (`ERROR`) so a photo message never misroutes to a sport question or chitchat.
  - **Reading in chat history as text (ADR-0008):** Every saved assistant reply to a photo turn (draft, choice card, `gym.answer`, `chitchat`/`wellbeing`, or failed draft line) records the concise plain-text `MachineReading` summary (`format_machine_reading(reading)`, never image bytes) in `chat_messages` so subsequent turns' prompt history know what machine was photographed.
  - **Empty-sets photo draft fill rule (B47 / B16):** When a gym text log arrives in the same conversation within `merge_window` (same local day, matching ADR-0014 B16) while the conversation's latest pending gym draft has an empty-sets photo entry (`first_given(ex.sets) is None` with `machine_id` or `machine_new`, and no open clarification on that draft), and the follow-up log has 1 exercise with given sets whose name is either omitted or matches the photo entry (not a different named exercise such as `"3x10 60 bench"` after a leg-press photo): the pending photo draft's entry is updated in place (`drafts.update`) with the new sets, measure, RIR, implements, and per-side flag while keeping its `exercise_id`, `name_as_typed`, and `machine_id` / `machine_new`. A follow-up naming a different exercise, or arriving past `merge_window`, creates its own draft via standard ADR-0014 continuity.
- Later, not decided here: machine settings beyond incline, level and watts (seat position, back pad), and renaming or merging machines in Settings.
