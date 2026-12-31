"""Seed rows for the upgrade-with-data test (ADR-0024, ticket #218).

At least one row in every user-owned table, for two users. A new user-owned table gets its rows
here in the same change that adds it, or the test's coverage check fails. `seed()` inserts only
the columns a table has at that moment, so the same rows fit `main`'s head and the branch head;
a column added later is simply left to its default on the older schema.

Values are fixed, so a failure names the same row every run. Every column holds a different
value for each user (a nullable one is NULL for one of them), timestamps carry seconds and
microseconds, and text and JSON aren't in a normal form, so a backfill or normalization run
without a `WHERE` changes at least one row (`test_every_seeded_column_differs_between_users`).
"""

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

Row = Mapping[str, object]

USER_A = UUID("00000000-0000-4000-8000-0000000000a1")
USER_B = UUID("00000000-0000-4000-8000-0000000000b1")
USERS = (USER_A, USER_B)


class SeedError(Exception):
    """A seed row does not fit the schema it is inserted into."""


def _id(user: UUID, table: int) -> UUID:
    """A fixed id per user and table, e.g. `…00a1-0000000000000007` for user A's table 7."""
    return UUID(f"{str(user)[:-12]}{str(user)[-2:]}{table:010d}")


def _at(n: int, hour: int) -> datetime:
    return datetime(2026, 10, n, hour, 10 + n, 20 + n, 123456 * n, tzinfo=UTC)


def _rows() -> dict[str, tuple[Row, ...]]:
    rows: dict[str, list[Row]] = {}
    for n, user in enumerate(USERS, start=1):
        a = n == 1  # user A's value first, user B's second in every `x if a else y`
        conversation, message, training, draft = (_id(user, i) for i in (2, 3, 4, 5))
        rows.setdefault("users", []).append(
            {
                "id": user,
                "created_at": _at(n, 6),
                "sub": f"seed-sub-{n}",
                "email": "seed-1@example.com" if a else "Seed-2@Example.COM",
                "name": "Seed Athlete 1" if a else "  Seed Athlete 2 ",
                "locale": "pl" if a else "de",
                "status": "active" if a else "pending",
                "onboarded_at": _at(n, 7) if a else None,
                "timezone": "Europe/Warsaw" if a else "Europe/Berlin",
            }
        )
        rows.setdefault("sessions", []).append(
            {"id": _id(user, 1), "user_id": user, "expires_at": _at(n, 23), "created_at": _at(n, 7)}
        )
        rows.setdefault("conversations", []).append(
            {
                "id": conversation,
                "user_id": user,
                "title": "Bouldering at Murall" if a else None,
                "created_at": _at(n, 8),
                "last_message_at": _at(n, 9),
            }
        )
        rows.setdefault("chat_messages", []).append(
            {
                "id": message,
                "user_id": user,
                "conversation_id": conversation,
                "role": "user" if a else "assistant",
                "text": "Climbed 6b+ and a 7a flash" if a else "  Logged: 40 km, 1:30 h ",
                "sports": ["climbing"] if a else ["gym", "cycling"],
                "template_id": None if a else "chitchat",
                "template_version": None if a else 2,
                "created_at": _at(n, 9),
            }
        )
        rows.setdefault("routing_decision_accounts", []).append({"user_id": user})
        rows.setdefault("routing_decisions", []).append(
            {
                "message_id": message,
                "sequence": n,
                "user_id": user,
                "conversation_id": conversation,
                "stage": "router" if a else "tool",
                "stage_outcome": "completed" if a else "failed",
                "intent_kind": "log_session" if a else None,
                "sport": "climbing" if a else None,
                "tool_name": None if a else "query_sessions",
            }
        )
        # The athlete's climbing gyms (ADR-0027, #967); B's grading isn't set. Before the
        # sessions and drafts that name them (#970).
        rows.setdefault("athlete_venues", []).append(
            {
                "id": _id(user, 27),
                "user_id": user,
                "name": "Murall" if a else "  Skarpa  Wola ",
                "disciplines": ["boulder", "lead"] if a else ["top_rope"],
                "boulder_grading": (
                    Jsonb(
                        {
                            "type": "numbers",
                            "min": 1,
                            "max": 9,
                            "equivalents": {"6": {"original": "6B", "scale": "font"}},
                        }
                    )
                    if a
                    else None
                ),
                "route_grading": Jsonb({"type": "standard", "scale": "french"}) if a else None,
                "created_at": _at(n, 21),
                "updated_at": _at(n, 22),
            }
        )
        # The athlete's plan and a draft of one (ADR-0043, #1077), before the sessions and drafts
        # that link to a planned session. B's plan names itself as the version before it: one row
        # per user is all the check compares.
        plan, phase, planned = (_id(user, i) for i in (28, 29, 30))
        rows.setdefault("training_plans", []).append(
            {
                "id": plan,
                "user_id": user,
                "sport_id": "gym" if a else "climbing",
                "status": "active" if a else "archived",
                "version": n,
                "parent_plan_id": None if a else plan,
                "title": "First 8 weeks" if a else "  Baza  Letnia ",
                "goal_text": "Get stronger" if a else "  6b by summer ",
                "goal_target_date": date(2027, 3, 1) if a else None,
                "weeks_count": 8 if a else 12,
                "start_date": date(2026, 10, 4 + n),
                "assumptions_json": Jsonb(["Two days a week"] if a else []),
                "why_summary": "Two full-body days." if a else "  Base first ",
                "evidence_notes": "" if a else " Thin evidence ",
                "created_at": _at(n, 13),
                "updated_at": _at(n, 14),
            }
        )
        rows.setdefault("plan_phases", []).append(
            {
                "id": phase,
                "user_id": user,
                "plan_id": plan,
                "position": n,
                "name": "Learn the lifts" if a else "  Baza ",
                "start_week": n,
                "end_week": 3 + n,
                "focus_summary": "Technique" if a else " Easy volume ",
            }
        )
        rows.setdefault("plan_sessions", []).append(
            {
                "id": planned,
                "user_id": user,
                "plan_id": plan,
                "phase_id": phase,
                "week_number": n,
                "scheduled_date": date(2026, 10, 7 + n),
                "sport_id": "gym" if a else "climbing",
                "title": "Full body A" if a else "  Easy  routes ",
                "duration_min": 45 * n,
                "effort_label": "Easy" if a else " Moderate ",
                "why_line": "Practise the lifts." if a else "  Mileage ",
                "workout_json": Jsonb({"steps": [{"name": "Squat"}], "x": None} if a else {}),
                "citations_json": Jsonb([{"source": "s1"}] if a else []),
                "status": "completed" if a else "planned",
                "difficulty_feedback": "just_right" if a else None,
            }
        )
        rows.setdefault("plan_drafts", []).append(
            {
                "id": _id(user, 31),
                "user_id": user,
                "sport_id": "gym" if a else "climbing",
                "kind": "create" if a else "adjust",
                "base_plan_id": None if a else plan,
                "base_plan_version": None if a else n,
                "payload_json": Jsonb({"title": "First 8 weeks", "x": None} if a else {}),
                "diff_summary_json": Jsonb([] if a else ["Shorter Thursdays"]),
                "status": "confirmed" if a else "pending",
                "created_at": _at(n, 12),
            }
        )
        rows.setdefault("training_sessions", []).append(
            {
                "id": training,
                "user_id": user,
                "sport_id": "climbing" if a else "cycling",
                "occurred_on": date(2026, 10, n),
                "timezone": "Europe/Warsaw" if a else "Europe/Berlin",
                "started_at": _at(n, 10) if a else None,
                "duration_min": 91 if a else None,
                "rpe": 7 if a else None,
                "feeling": "strong" if a else None,
                "notes": "seed notes" if a else "  Seed Notes, 2 ",
                "payload": Jsonb(
                    {"routes": [{"grade": "6b+", "scale": "french"}], "legacy": None}
                    if a
                    else {"distance_km": 40.5, "elevation_m": None}
                ),
                "payload_version": 1 if a else 2,
                "athlete_venue_id": _id(user, 27) if a else None,
                "plan_session_id": planned if a else None,
                "created_at": _at(n, 11),
                "updated_at": _at(n, 12),
            }
        )
        rows.setdefault("training_session_sources", []).append(
            {
                "id": _id(user, 6),
                "user_id": user,
                "session_id": training,
                "raw_text": "Climbed 6b+ and a 7a flash" if a else "40 km ride",
                "source": "chat" if a else "manual",
                "logged_at": _at(n, 11),
            }
        )
        rows.setdefault("session_drafts", []).append(
            {
                "id": draft,
                "user_id": user,
                "conversation_id": conversation,
                "message_id": message,
                "sport_id": "climbing" if a else "cycling",
                "draft": Jsonb({"duration_min": 91, "rpe": None} if a else {"distance_km": 40.5}),
                "proposed_draft": Jsonb({"duration_min": 90, "rpe": None}) if a else None,
                "payload_version": 1 if a else 2,
                "template_id": "climbing.extract" if a else None,
                "template_version": 2 if a else None,
                "extends_session_id": None if a else training,
                "status": "confirmed" if a else "pending",
                "session_id": training if a else None,
                "athlete_venue_id": _id(user, 27) if a else None,
                "plan_session_id": planned if a else None,
                "created_at": _at(n, 10),
                "resolved_at": _at(n, 11) if a else None,
            }
        )
        rows.setdefault("clarifications", []).append(
            {
                "id": _id(user, 7),
                "user_id": user,
                "conversation_id": conversation,
                "message_id": message,
                "draft_id": draft if a else None,
                "purpose": "sport" if a else "same_session",
                "clarification": Jsonb(
                    {"options": [{"id": "climbing"}, {"id": "gym"}], "hint": None}
                    if a
                    else {"options": [{"id": "same"}, {"id": "new"}]}
                ),
                "status": "answered" if a else "open",
                "answer_option_ids": ["climbing"] if a else None,
                "created_at": _at(n, 10),
                "answered_at": _at(n, 11) if a else None,
            }
        )
        rows.setdefault("llm_calls", []).append(
            {
                "id": _id(user, 8),
                "user_id": user,
                "template_id": "router" if a else "chitchat",
                "template_version": n,
                "model": "seed/model-a" if a else "seed/model-b",
                "input_tokens": 100 * n,
                "output_tokens": 10 * n,
                "cost": Decimal("0.000123") if a else None,
                "latency_ms": 400 + n,
                "outcome": "ok" if a else "error",
                "created_at": _at(n, 9),
            }
        )
        rows.setdefault("feedback_events", []).append(
            {
                "id": _id(user, 17),
                "user_id": user,
                "kind": "draft_edited" if a else "draft_discarded",
                "template_id": "gym.extract" if a else None,
                "template_version": 3 if a else None,
                "draft_id": draft if a else None,
                "fields": ["reps", "sets"] if a else [],
                "created_at": _at(n, 14),
            }
        )
        rows.setdefault("goals", []).append(
            {
                "id": _id(user, 9),
                "user_id": user,
                "position": n,
                "text": "Send 7a by spring" if a else "  Ride 100 km ",
                "target_date": date(2027, 4, 1) if a else None,
                "created_at": _at(n, 7),
                "sport_id": "climbing" if a else None,
            }
        )
        rows.setdefault("user_sports", []).append(
            {"user_id": user, "sport_id": "climbing" if a else "gym", "created_at": _at(n, 7)}
        )
        rows.setdefault("weekly_availability", []).append(
            {"user_id": user, "weekday": n, "minutes": 60 * n, "created_at": _at(n, 7)}
        )
        rows.setdefault("athlete_profiles", []).append(
            {
                "user_id": user,
                "birth_year": 1991 if a else None,
                "height_cm": 171 if a else None,
                "weight_kg": Decimal("61.5") if a else None,
                "limits": "left shoulder" if a else None,
            }
        )
        rows.setdefault("sport_profiles", []).append(
            {
                "user_id": user,
                "sport_id": "climbing" if a else "gym",
                "level": "Projecting 7b" if a else None,
                "exercises": " Board, hangboard " if a else None,
                "sessions_per_week": 4 if a else None,
                "session_minutes": 120 if a else None,
                "preferred_days": [5, 0, 2] if a else None,
            }
        )
        rows.setdefault("onboarding_answers", []).append(
            {
                "id": _id(user, 10),
                "user_id": user,
                "step": "about_you" if a else "goals",
                "sport_id": None if a else "climbing",
                "text": "I'm 35, 171 cm, 61,5 kg" if a else None,
                "revision": n,
                "status": "parsed" if a else "pending",
                "parsed": Jsonb({"height_cm": 171, "limits": None}) if a else None,
                "updated_at": _at(n, 8),
            }
        )
        # Each user once on either side of a status change.
        rows.setdefault("user_status_changes", []).append(
            {
                "id": _id(user, 11),
                "actor_user_id": user,
                "target_user_id": USER_B if a else USER_A,
                "old_status": "pending" if a else "active",
                "new_status": "active" if a else "disabled",
                "created_at": _at(n, 13),
            }
        )
        exercise = _id(user, 12)
        rows.setdefault("exercises", []).append(
            {
                "id": exercise,
                "sport_id": "gym" if a else "seed-sport",
                "owner_user_id": user,
                "source": "custom" if a else "seed-source",
                "source_ref": None if a else "seed-ref",
                "name": "Seed Row" if a else "  Seed Press ",
                "equipment": None if a else "barbell",
                "body_part": None if a else "chest",
                "target": None if a else "pectorals",
                "secondary_muscles": None if a else ["triceps"],
                "default_measure": "reps" if a else "load_reps",
                "category": "cardio" if a else "stretching",
                "attribution": None if a else "Seed attribution",
            }
        )
        rows.setdefault("exercise_texts", []).append(
            {
                "exercise_id": exercise,
                "lang": "en" if a else "pl",
                "instructions": "Row it." if a else "  Wypchnij. ",
                "steps": ["Row it."] if a else ["Wypchnij.", "Opuść."],
            }
        )
        # A shared beginner how-to holds no user data; seeded on the exercise above (#589). A's
        # failed its Jev check once and then passed (#591); a text-less row can't be seeded at a
        # head where `text` is NOT NULL.
        rows.setdefault("exercise_simple_texts", []).append(
            {
                "exercise_id": exercise,
                "lang": "en" if a else "pl",
                "text": "Row it, back flat." if a else "  Press it slowly. ",
                "template_id": "exercise.simple_howto" if a else "seed.template",
                "template_version": 1 if a else 2,
                "model": "z-ai/glm-5.3-flash" if a else "seed/model",
                "source_sha256": ("a" if a else "b") * 64,
                "status": "shown" if a else "flagged",
                "check_version": None if a else 1,
                "check_failures": 1 if a else 2,
                "created_at": _at(n, 14),
                "flagged_at": None if a else _at(n, 15),
                "edited_at": None if a else _at(n, 16),
            }
        )
        rows.setdefault("exercise_aliases", []).append(
            {
                "id": _id(user, 13),
                "exercise_id": exercise,
                "user_id": user,
                "alias": "My Row" if a else "  Ławka  Płaska ",
                "lang": None if a else "pl",
            }
        )
        # Catalogue media holds no user data; it is seeded so `exercise_media` has its parent.
        asset = _id(user, 21)
        rows.setdefault("media_assets", []).append(
            {
                "id": asset,
                "kind": "image" if a else "video",
                "rights": "licensed" if a else "unstated",
                "delivery": "stored" if a else "embedded",
                "storage_key": "wger/seed-1.png" if a else None,
                "embed_url": None if a else "https://www.youtube.com/embed/seed-2",
                "source": "wger" if a else "  YouTube ",
                "source_ref": "https://wger.de/api/v2/exerciseimage/1/" if a else "seed-2",
                "license": "CC BY-SA 4.0" if a else None,
                "attribution": "Seed Author · CC BY-SA 4.0 — via wger.de" if a else None,
                "sha256": "0123456789abcdef" * 4 if a else None,
                "width": 800 if a else None,
                "height": 600 if a else None,
            }
        )
        rows.setdefault("exercise_media", []).append(
            {
                "id": _id(user, 22),
                "exercise_id": exercise,
                "asset_id": asset,
                "position": n,
                "status": "approved" if a else "removed",
            }
        )
        band, entry = _id(user, 14), _id(user, 15)
        rows.setdefault("athlete_bands", []).append(
            {
                "id": band,
                "user_id": user,
                "label": "red" if a else "  Czerwona Gruba ",
                "rank": 2 if a else None,
                "nominal_kg": Decimal("11.5") if a else None,
            }
        )
        # The athlete's machines (ADR-0037, #676); `match_text` is generated.
        machine = _id(user, 23)
        rows.setdefault("athlete_machines", []).append(
            {
                "id": machine,
                "user_id": user,
                "label": "Leg press" if a else "  Suwnica  Skośna ",
                "kind": "leg press" if a else "hack squat",
                "brand": "Technogym" if a else None,
                "model": "Selection 900" if a else None,
                "description": "A seated leg press with a weight stack." if a else None,
                "created_at": _at(n, 13),
                "updated_at": _at(n, 14),
                "last_used_at": _at(n, 14) if a else None,
            }
        )
        rows.setdefault("gym_exercise_entries", []).append(
            {
                "id": entry,
                "athlete_machine_id": machine if a else None,
                "user_id": user,
                "session_id": training,
                "source_id": _id(user, 6) if a else None,
                "position": n,
                "exercise_id": exercise if a else None,
                "name_as_typed": "Seed Row" if a else "  Wyciskanie  Leżąc ",
                "measure": "band_reps" if a else "time",
                "per_side": a,
                "implements": 2 if a else None,
                "rir": 1 if a else None,
                "note": "slow negatives" if a else None,
            }
        )
        rows.setdefault("gym_sets", []).append(
            {
                "id": _id(user, 16),
                "user_id": user,
                "entry_id": entry,
                "set_no": n,
                "reps": 12 if a else None,
                "load_kg": Decimal("102.06") if a else None,
                "load_original": "225 lb" if a else None,
                "duration_s": None if a else 45,
                "distance_m": None if a else Decimal("400.5"),
                "band_id": band if a else None,
                "band_label": "red" if a else None,
            }
        )
        rows.setdefault("cycling_rides", []).append(
            {
                "id": _id(user, 24),
                "user_id": user,
                "training_session_id": training,
                "source_id": _id(user, 6) if a else None,
                "position": n,
                "distance_km": Decimal("62.50") if a else None,
                "distance_original": "62.5 km" if a else None,
                "moving_time_min": 135 if a else None,
                "elevation_m": 800 if a else None,
                "elevation_original": "800 m" if a else None,
                "avg_watts": 215 if a else None,
                "weighted_watts": 230 if a else None,
                "avg_hr": 152 if a else None,
                "training_load": Decimal("118.5") if a else None,
                "intensity": Decimal("0.845") if a else None,
                "zones": Jsonb([{"zone": 2, "minutes": 90}]) if a else Jsonb([]),
                "external_provider": "intervals_icu" if a else None,
                "external_activity_id": "i-seed-1" if a else None,
            }
        )
        # Shared reference data, but its uploader column reaches `users` (#422).
        rows.setdefault("knowledge_sources", []).append(
            {
                "id": _id(user, 18),
                "title": "Deload timing" if a else "  Periodyzacja  Treningu ",
                "author": "M. Kowalska" if a else None,
                "source_type": "research_paper" if a else "book",
                "evidence_tier": "peer_reviewed" if a else "coaching_book",
                "language": "en" if a else "pl",
                "sports": ["gym"] if a else ["climbing", "gym"],
                "topics": ["deload"] if a else [],
                "license_note": "CC BY 4.0" if a else "  Owner's copy ",
                "source_url": "https://example.org/deload" if a else None,
                "content_hash": ("a" if a else "b") * 64,
                "file_type": "pdf" if a else "epub",
                "file_name": "deload.pdf" if a else "  Periodyzacja.EPUB ",
                "size_bytes": 2048 if a else None,
                "storage_key": f"sources/{_id(user, 18)}" if a else None,
                "status": "ingested" if a else "failed",
                "error": None if a else "no_text",
                "uploaded_by_user_id": user,
                "uploaded_at": _at(n, 15),
                "ingested_at": _at(n, 16) if a else None,
                # ADR-0036's licence and identifiers (#453); on an older schema these are left
                # to the revision's defaults, which `BACKFILLED` checks.
                "license_id": "cc-by" if a else "other",
                "license_source": "pmc" if a else "admin",
                "license_url": "https://creativecommons.org/licenses/by/4.0/" if a else None,
                "copyright_statement": "© 2025 The Authors" if a else None,
                "attribution": "M. Kowalska, Deload timing. Source: NLM PMC" if a else None,
                "pmcid": "PMC13692514" if a else None,
                "doi": "10.1000/deload.2025" if a else None,
                "pmid": "41234567" if a else None,
                "isbn": None if a else "9788312345678",
                # What licence detection found (#456).
                "license_matched_line": "Licensed under CC BY 4.0." if a else None,
                "license_locator": "page 1" if a else None,
                "license_detection_reason": None if a else "  No licence in the front matter ",
            }
        )
        rows.setdefault("admin_tokens", []).append(
            {
                "id": _id(user, 19),
                "user_id": user,
                "token_hash": ("c" if a else "d") * 64,
                "display_prefix": "akt_3f9c" if a else "akt_  b71E",
                "scopes": ["knowledge"] if a else ["ops:read"],
                "created_at": _at(n, 17),
                "expires_at": _at(n, 17) + timedelta(days=20 + n),
                "revoked_at": None if a else _at(n, 18),
                "last_used_at": _at(n, 18) if a else None,
            }
        )
        rows.setdefault("admin_api_reads", []).append(
            {
                "id": _id(user, 25),
                "token_id": _id(user, 19),
                "user_id": user,
                "route": "/api/admin/knowledge/sources" if a else "/api/admin/ops/health",
                "parameters": Jsonb(
                    {"limit": "20", "after": "cursor-1"} if a else {"window": ["24h", "7d"]}
                ),
                "row_count": 5 if a else None,
                "outcome": "ok" if a else "refused",
                "created_at": _at(n, 19),
            }
        )
        rows.setdefault("external_connections", []).append(
            {
                "id": _id(user, 26),
                "user_id": user,
                "provider": "intervals_icu" if a else "  Seed  Provider ",
                "external_athlete_id": "i2049151" if a else "  I77 ",
                "access_token": "gAAAAA-seed-a" if a else "gAAAAA-seed-b",
                "refresh_token": "gAAAAA-seed-refresh" if a else None,
                "scopes": ["ACTIVITY:READ"] if a else ["CALENDAR:WRITE", "ACTIVITY:READ"],
                "expires_at": _at(n, 21) if a else None,
                "created_at": _at(n, 20),
                "updated_at": _at(n, 21),
            }
        )
        # Shared reference data reaching `users` through its source (#423).
        rows.setdefault("knowledge_chunks", []).append(
            {
                "id": _id(user, 20),
                "source_id": _id(user, 18),
                "ordinal": n,
                "text": "Deload every fourth week." if a else "  Okres  roztrenowania ",
                "embedding": "[" + ",".join([("0.25" if a else "-0.5")] * 1024) + "]",
                "embedding_model": "qwen/qwen3-embedding-8b" if a else "  baai/bge-m3 ",
                "sports": ["gym"] if a else ["climbing", "gym"],
                "topics": ["deload"] if a else [],
                "language": "en" if a else "pl",
                "heading_path": ["Methods", "Deload"] if a else [],
                "section_kind": "abstract" if a else "table",
                "locator": (
                    '{"kind": "page", "page": 3, "page_label": "iii"}'
                    if a
                    else '{"kind": "section", "section": null}'
                ),
                "search_vector": "'deload':1A 'week':4" if a else "'okres':1",
                "created_at": _at(n, 16),
            }
        )
    return {table: tuple(table_rows) for table, table_rows in rows.items()}


# Insertion order is foreign-key order: a row's parents come first.
SEED: Mapping[str, tuple[Row, ...]] = _rows()


def columns(conn: psycopg.Connection[Any], table: str) -> set[str]:
    cursor = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    )
    return {row[0] for row in cursor}


def seed(conn: psycopg.Connection[Any], tables: Iterable[str]) -> None:
    """Insert the seed rows of `tables` that exist, in `SEED` order, with the columns they have."""
    wanted = set(tables)
    for table, table_rows in SEED.items():
        if table not in wanted:
            continue
        present = columns(conn, table)
        for number, row in enumerate(table_rows):
            fitting = [column for column in row if column in present]
            try:
                with conn.transaction():
                    conn.execute(
                        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                            sql.Identifier(table),
                            sql.SQL(", ").join(map(sql.Identifier, fitting)),
                            sql.SQL(", ").join(sql.Placeholder() * len(fitting)),
                        ),
                        [row[column] for column in fitting],
                    )
            except psycopg.Error as exc:
                raise SeedError(f"{table}: seed row {number} does not insert ({exc})") from exc
