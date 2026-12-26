from ai_trainer.adapters.orm import Base

EXPECTED_TABLES = {
    "users",
    "sessions",
    "user_status_changes",
    "user_sports",
    "weekly_availability",
    "goals",
    "athlete_profiles",
    "sport_profiles",
    "onboarding_answers",
    "llm_calls",
    "feedback_events",
    "conversations",
    "chat_messages",
    "training_sessions",
    "training_session_sources",
    "session_drafts",
    "clarifications",
    "exercises",
    "exercise_texts",
    "exercise_simple_texts",
    "exercise_aliases",
    "media_assets",
    "exercise_media",
    "gym_exercise_entries",
    "gym_sets",
    "athlete_bands",
    "athlete_machines",
    "athlete_venues",
    "cycling_rides",
    "knowledge_sources",
    "admin_tokens",
    "admin_api_reads",
    "external_connections",
    "knowledge_chunks",
    "routing_decision_accounts",
    "routing_decisions",
}


def test_metadata_holds_every_table() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
