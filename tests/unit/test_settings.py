import traceback
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from ai_trainer.domain.llm_calls import ProviderPreferences
from ai_trainer.settings import Settings
from ai_trainer.settings_values import (
    DEFAULT_EXERCISE_SIMPLE_HOWTO_MAX_CHARS,
    DEFAULT_SIMPLE_HOWTO_PROVIDER,
)

ENV_EXAMPLE = Path(__file__).parents[2] / ".env.example"
DATABASE_URL = "postgresql+psycopg://ai_trainer:secret@localhost:5432/ai_trainer"
OPENROUTER_API_KEY = "sk-or-v1-test"
EVAL_JUDGE_MODEL = "test/judge-model"


def test_missing_required_key_raises_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("database_url",)]
    assert "database_url" in str(excinfo.value)


def test_missing_openrouter_api_key_raises_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("openrouter_api_key",)]
    assert "openrouter_api_key" in str(excinfo.value)


GOOGLE_SIGN_IN_KEYS = [
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "SESSION_SECRET_KEY",
    "CSRF_SECRET_KEY",
]


def _set_required_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)


@pytest.mark.parametrize("key", GOOGLE_SIGN_IN_KEYS)
@pytest.mark.parametrize("value", ["", "   "])
def test_blank_google_sign_in_key_raises_naming_it(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(key, value)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [(key.lower(),)]
    assert f"{key} must not be blank" in str(excinfo.value)


@pytest.mark.parametrize("key", GOOGLE_SIGN_IN_KEYS)
def test_missing_google_sign_in_key_raises_naming_it(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv(key)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [(key.lower(),)]


def test_reads_values_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)

    settings = Settings(_env_file=None)

    assert str(settings.database_url) == DATABASE_URL
    assert settings.openrouter_api_key.get_secret_value() == OPENROUTER_API_KEY
    assert settings.eval_judge_model == EVAL_JUDGE_MODEL
    assert settings.llm_call_timeout_seconds == 30.0
    assert settings.auth_requests_per_minute == 10
    assert settings.session_requests_per_minute == 120
    assert settings.llm_calls_per_user_per_hour == 300
    assert settings.llm_calls_in_flight_per_user == 8
    assert settings.session_cookie_secure is True
    assert settings.session_ttl_days == 14
    assert settings.admin_emails == []


def test_admin_emails_parses_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("ADMIN_EMAILS", "a@example.com, b@example.com")

    settings = Settings(_env_file=None)

    assert settings.admin_emails == ["a@example.com", "b@example.com"]


FIELD_USER = "0b5e1c1e-8f1c-4f0e-9d59-3f5f0a7b8c9d"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, []), ("", []), (f" {FIELD_USER} ,", [UUID(FIELD_USER)])],
    ids=["unset", "blank", "one"],
)
def test_field_export_user_ids_parses_a_comma_separated_list(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: list[UUID]
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("FIELD_EXPORT_USER_IDS", raising=False)
    if value is not None:
        monkeypatch.setenv("FIELD_EXPORT_USER_IDS", value)

    assert Settings(_env_file=None).field_export_user_ids == expected


def test_an_invalid_field_export_user_id_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("FIELD_EXPORT_USER_IDS", f"{FIELD_USER},ada@example.com")

    with pytest.raises(ValidationError, match="field_export_user_ids"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, []), ("", []), (f" {FIELD_USER} ,", [UUID(FIELD_USER)])],
    ids=["unset", "blank", "one"],
)
def test_routing_decision_user_ids_parses_a_comma_separated_list(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: list[UUID]
) -> None:
    """Its own setting (ADR-0039): the chat export's list does not turn it on."""
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("FIELD_EXPORT_USER_IDS", FIELD_USER)
    monkeypatch.delenv("ROUTING_DECISION_USER_IDS", raising=False)
    if value is not None:
        monkeypatch.setenv("ROUTING_DECISION_USER_IDS", value)

    assert Settings(_env_file=None).routing_decision_user_ids == expected


OBJECT_STORAGE_KEYS = {
    "OBJECT_STORAGE_ENDPOINT": "https://account.r2.cloudflarestorage.com",
    "OBJECT_STORAGE_ACCESS_KEY_ID": "access-key-id-value",
    "OBJECT_STORAGE_SECRET_ACCESS_KEY": "secret-access-key-value",
    "OBJECT_STORAGE_UPLOADS_BUCKET": "ai-trainer-uploads",
}


def _set_object_storage(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    _set_required_keys(monkeypatch)
    for key, value in (OBJECT_STORAGE_KEYS | overrides).items():
        monkeypatch.setenv(key, value)


def test_object_storage_is_unset_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    for key in OBJECT_STORAGE_KEYS:
        monkeypatch.delenv(key, raising=False)

    settings = Settings(_env_file=None)

    assert settings.object_storage_endpoint is None
    assert settings.object_storage_uploads_bucket is None
    assert settings.object_storage_region == "auto"


def test_blank_object_storage_keys_are_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_object_storage(monkeypatch, **dict.fromkeys(OBJECT_STORAGE_KEYS, " "))

    settings = Settings(_env_file=None)

    assert settings.object_storage_endpoint is None
    assert settings.object_storage_access_key_id is None
    assert settings.object_storage_secret_access_key is None
    assert settings.object_storage_uploads_bucket is None


def test_blank_object_storage_region_and_timeout_are_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_object_storage(monkeypatch, OBJECT_STORAGE_REGION=" ", OBJECT_STORAGE_TIMEOUT_SECONDS="")

    settings = Settings(_env_file=None)

    assert settings.object_storage_region == "auto"
    assert settings.object_storage_timeout_seconds == 60.0


def test_object_storage_keys_stay_out_of_settings_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_object_storage(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.object_storage_endpoint == OBJECT_STORAGE_KEYS["OBJECT_STORAGE_ENDPOINT"]
    assert settings.object_storage_uploads_bucket == "ai-trainer-uploads"
    assert "access-key-id-value" not in repr(settings)
    assert "secret-access-key-value" not in repr(settings)


def test_the_knowledge_upload_limit_defaults_to_50_mb(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("KNOWLEDGE_MAX_UPLOAD_MB", raising=False)

    assert Settings(_env_file=None).knowledge_max_upload_mb == 50


def test_ingest_lease_defaults_to_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    """A restarted `ingest` container takes a killed worker's source over within about a minute
    (#462), and gives up on a file after two takeovers."""
    _set_required_keys(monkeypatch)
    for key in ("KNOWLEDGE_INGEST_LEASE_SECONDS", "KNOWLEDGE_INGEST_MAX_TAKEOVERS"):
        monkeypatch.delenv(key, raising=False)

    settings = Settings(_env_file=None)

    assert settings.knowledge_ingest_lease_seconds == 60.0
    assert settings.knowledge_ingest_max_takeovers == 2


@pytest.mark.parametrize("value", ["63", "257"])
def test_an_index_build_memory_outside_the_db_shm_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """A parallel HNSW build allocates `maintenance_work_mem` from the db's 256 MiB shm (#462)."""
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("KNOWLEDGE_INDEX_BUILD_MEMORY_MB", value)

    with pytest.raises(ValidationError, match="knowledge_index_build_memory_mb"):
        Settings(_env_file=None)


@pytest.mark.parametrize("value", ["0", "-1", "91"])
def test_a_knowledge_upload_limit_outside_1_to_90_mb_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("KNOWLEDGE_MAX_UPLOAD_MB", value)

    with pytest.raises(ValidationError, match="knowledge_max_upload_mb"):
        Settings(_env_file=None)


@pytest.mark.parametrize("missing", sorted(OBJECT_STORAGE_KEYS))
def test_partial_object_storage_settings_refuse_to_start_naming_the_key(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _set_object_storage(monkeypatch, **{missing: ""})

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert missing in str(excinfo.value)
    assert "secret-access-key-value" not in str(excinfo.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "account.r2.cloudflarestorage.com",
        "ftp://account.r2.cloudflarestorage.com",
        "https://account.r2.cloudflarestorage.com/ai-trainer-uploads",
        "https://key:secret-in-url@account.r2.cloudflarestorage.com",
    ],
    ids=["no-scheme", "wrong-scheme", "bucket-in-path", "credentials-in-url"],
)
def test_object_storage_endpoint_must_be_an_origin_and_is_never_echoed(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    _set_object_storage(monkeypatch, OBJECT_STORAGE_ENDPOINT=endpoint)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert "OBJECT_STORAGE_ENDPOINT must be an http(s) origin" in str(excinfo.value)
    assert "secret-in-url" not in str(excinfo.value)


def test_the_pmc_bucket_defaults_to_pmcs_cloud_service(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("PMC_BUCKET_URL", "HTTPS://Bucket.Example/")

    settings = Settings(_env_file=None)

    assert settings.pmc_bucket_url == "https://bucket.example"
    assert Settings.model_fields["pmc_bucket_url"].default == (
        "https://pmc-oa-opendata.s3.amazonaws.com"
    )
    assert settings.pmc_timeout_seconds == 8.0
    assert settings.pmc_jats_timeout_seconds == 30.0


def test_wger_defaults_to_wger_de(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("WGER_BASE_URL", "HTTPS://Wger.Example/")

    settings = Settings(_env_file=None)

    assert settings.wger_base_url == "https://wger.example"
    assert Settings.model_fields["wger_base_url"].default == "https://wger.de"
    assert settings.wger_timeout_seconds == 20.0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("WGER_BASE_URL", "https://wger.de/api/v2"),
        ("WGER_BASE_URL", "wger.de"),
        ("WGER_TIMEOUT_SECONDS", "0"),
        ("WGER_TIMEOUT_SECONDS", "121"),
    ],
    ids=["path", "no-scheme", "zero-timeout", "long-timeout"],
)
def test_the_wger_settings_are_checked(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(key, value)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [(key.lower(),)]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PMC_BUCKET_URL", "https://pmc-oa-opendata.s3.amazonaws.com/metadata"),
        ("PMC_BUCKET_URL", "pmc-oa-opendata.s3.amazonaws.com"),
        ("PMC_TIMEOUT_SECONDS", "0"),
        ("PMC_TIMEOUT_SECONDS", "11"),
        ("PMC_JATS_TIMEOUT_SECONDS", "0"),
        ("PMC_JATS_TIMEOUT_SECONDS", "121"),
    ],
    ids=["path", "no-scheme", "zero-timeout", "long-timeout", "zero-jats", "long-jats"],
)
def test_the_pmc_settings_are_checked(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(key, value)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [(key.lower(),)]


def test_object_storage_timeout_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("OBJECT_STORAGE_TIMEOUT_SECONDS", "0")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [
        ("object_storage_timeout_seconds",)
    ]


def test_env_example_lists_every_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    keys = {
        line.split("=", 1)[0].strip()
        for line in ENV_EXAMPLE.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert keys == {name.upper() for name in Settings.model_fields}
    # The example leaves the four Google sign-in keys blank for the operator to fill in, which
    # `Settings` rejects on purpose; the environment (set in tests/conftest.py) outranks the file.
    Settings(_env_file=ENV_EXAMPLE)


def test_env_example_gives_the_router_time_above_its_measured_maximum() -> None:
    """#436 measured 7.5 s: a timeout under it fails a log while the model is still answering
    normally (G14). The example's threshold matches the code's default, its own value at #436."""
    lines = dict(
        line.split("=", 1)
        for line in ENV_EXAMPLE.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )

    assert float(lines["ROUTER_CALL_TIMEOUT_SECONDS"]) > 7.5
    assert (
        float(lines["ROUTER_FAST_MULTI_REQUEST_THRESHOLD"])
        == Settings.model_fields["router_fast_multi_request_threshold"].default
    )


def test_unknown_key_in_env_file_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"DATABASE_URL={DATABASE_URL}\nOPENROUTER_API_KEY={OPENROUTER_API_KEY}\n"
        f"EVAL_JUDGE_MODEL={EVAL_JUDGE_MODEL}\n"
        "DATABSE_POOL_SIZE=5\n"
    )

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=env_file)

    assert [error["loc"] for error in excinfo.value.errors()] == [("databse_pool_size",)]


def test_router_settings_default_to_ten_turns_and_a_named_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)

    monkeypatch.setenv("ROUTER_MODEL", "test/router-model")

    settings = Settings(_env_file=None)

    assert settings.chat_history_turns == 10
    assert settings.router_model == "test/router-model"


def test_missing_router_model_raises_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.delenv("ROUTER_MODEL", raising=False)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("router_model",)]


def test_chat_history_turns_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("CHAT_HISTORY_TURNS", "0")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("chat_history_turns",)]


def test_chitchat_model_is_read_from_its_own_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("CHITCHAT_MODEL", "test/chitchat-model")

    assert Settings(_env_file=None).chitchat_model == "test/chitchat-model"


def test_missing_chitchat_model_raises_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.delenv("CHITCHAT_MODEL", raising=False)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("chitchat_model",)]


def test_extract_model_is_read_from_its_own_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("EXTRACT_MODEL", "test/extract-model")

    assert Settings(_env_file=None).extract_model == "test/extract-model"


def test_missing_extract_model_raises_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.delenv("EXTRACT_MODEL", raising=False)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("extract_model",)]


def test_the_onboarding_group_defaults_to_the_settings_its_baseline_was_picked_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    for name in (
        "ONBOARDING_MODEL",
        "ONBOARDING_PROVIDER_PREFERENCES",
        "ONBOARDING_CALL_TIMEOUT_SECONDS",
        "ONBOARDING_REASONING_EFFORT",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.onboarding_model == "z-ai/glm-5.3-flash"
    assert settings.onboarding_provider_preferences == ProviderPreferences(
        sort="latency", quantizations=["fp8", "nvfp4"]
    )
    assert settings.onboarding_call_timeout_seconds is None
    assert settings.onboarding_reasoning_effort == "low"


def test_the_onboarding_group_reads_its_own_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("ONBOARDING_MODEL", "test/onboarding-model")
    monkeypatch.setenv("ONBOARDING_PROVIDER_PREFERENCES", '{"sort": "price"}')
    monkeypatch.setenv("ONBOARDING_CALL_TIMEOUT_SECONDS", "20")
    monkeypatch.setenv("ONBOARDING_REASONING_EFFORT", "low")

    settings = Settings(_env_file=None)

    assert settings.onboarding_model == "test/onboarding-model"
    assert settings.onboarding_provider_preferences is not None
    assert settings.onboarding_provider_preferences.sort == "price"
    assert settings.onboarding_call_timeout_seconds == 20
    assert settings.onboarding_reasoning_effort == "low"


def test_a_blank_onboarding_setting_keeps_its_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("ONBOARDING_MODEL", " ")
    monkeypatch.setenv("ONBOARDING_PROVIDER_PREFERENCES", "")
    monkeypatch.setenv("ONBOARDING_CALL_TIMEOUT_SECONDS", " ")
    monkeypatch.setenv("ONBOARDING_REASONING_EFFORT", "")

    settings = Settings(_env_file=None)

    assert settings.onboarding_model == "z-ai/glm-5.3-flash"
    assert settings.onboarding_provider_preferences is not None
    assert settings.onboarding_provider_preferences.sort == "latency"
    assert settings.onboarding_reasoning_effort == "low"
    assert settings.onboarding_call_timeout_seconds is None


def test_answer_settings_default_and_blank_to_their_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("ANSWER_MODEL", " ")
    monkeypatch.setenv("ANSWER_PROVIDER_PREFERENCES", "")
    monkeypatch.setenv("ANSWER_CALL_TIMEOUT_SECONDS", " ")
    monkeypatch.setenv("ANSWER_REASONING_EFFORT", "")

    settings = Settings(_env_file=None)

    assert settings.answer_model == "z-ai/glm-5.3-flash"
    # fp8 only, as #629 found mixed quantizations swing the smoke set, but no single-upstream pin:
    # BaseTen's 429s had nothing to fall back to (#670).
    assert settings.answer_provider_preferences == ProviderPreferences(
        quantizations=["fp8"], sort="latency"
    )
    assert settings.answer_reasoning_effort == "low"
    assert settings.answer_call_timeout_seconds is None
    assert settings.answer_max_requests == 8
    assert settings.question_sport_threshold == 0.7


def test_decision_settings_default_to_a_pinned_jev_on_openrouter_and_a_short_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.delenv("DECISION_MODEL", raising=False)
    monkeypatch.delenv("DECISION_CALL_TIMEOUT_SECONDS", raising=False)

    settings = Settings(_env_file=None)

    assert settings.decision_model == "typesafe/jev-1.13"
    assert settings.decision_call_timeout_seconds == 2.0


@pytest.mark.parametrize("model_id", ["typesafe/jev-1.13", "typesafe/jev-1.13-20260917"])
def test_decision_model_accepts_a_versioned_id(
    monkeypatch: pytest.MonkeyPatch, model_id: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("DECISION_MODEL", model_id)

    assert Settings(_env_file=None).decision_model == model_id


@pytest.mark.parametrize(
    "model_id",
    ["jev-latest", "~typesafe/jev-latest", "typesafe/jev-preview", "typesafe/jev", ""],
)
def test_decision_model_rejects_an_alias_or_unversioned_id(
    monkeypatch: pytest.MonkeyPatch, model_id: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("DECISION_MODEL", model_id)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("decision_model",)]


def test_decision_call_timeout_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("DECISION_CALL_TIMEOUT_SECONDS", "0")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [
        ("decision_call_timeout_seconds",)
    ]


def test_the_plausible_sport_floor_defaults_and_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.delenv("ROUTER_FAST_PLAUSIBLE_SPORT_FLOOR", raising=False)

    assert Settings(_env_file=None).router_fast_plausible_sport_floor == 0.1

    monkeypatch.setenv("ROUTER_FAST_PLAUSIBLE_SPORT_FLOOR", "0.4")

    assert Settings(_env_file=None).router_fast_plausible_sport_floor == 0.4


@pytest.mark.parametrize("floor", ["-0.1", "1.1"])
def test_the_plausible_sport_floor_is_a_probability(
    monkeypatch: pytest.MonkeyPatch, floor: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv("ROUTER_FAST_PLAUSIBLE_SPORT_FLOOR", floor)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [
        ("router_fast_plausible_sport_floor",)
    ]


def test_the_sport_question_threshold_defaults_is_read_and_matches_the_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("ROUTER_FAST_SPORT_QUESTION_THRESHOLD", raising=False)

    default = Settings(_env_file=None).router_fast_sport_question_threshold
    assert default == 0.8
    assert f"ROUTER_FAST_SPORT_QUESTION_THRESHOLD={default}\n" in ENV_EXAMPLE.read_text()

    monkeypatch.setenv("ROUTER_FAST_SPORT_QUESTION_THRESHOLD", "0.6")
    assert Settings(_env_file=None).router_fast_sport_question_threshold == 0.6


@pytest.mark.parametrize("threshold", ["-0.1", "1.1"])
def test_the_sport_question_threshold_is_a_probability(
    monkeypatch: pytest.MonkeyPatch, threshold: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("ROUTER_FAST_SPORT_QUESTION_THRESHOLD", threshold)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [
        ("router_fast_sport_question_threshold",)
    ]


def test_conversation_retention_defaults_to_fourteen_days(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("CONVERSATION_RETENTION_DAYS", raising=False)

    assert Settings(_env_file=None).conversation_retention_days == 14


def test_conversation_retention_can_be_set_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("CONVERSATION_RETENTION_DAYS", "30")

    assert Settings(_env_file=None).conversation_retention_days == 30


def test_conversation_retention_of_zero_days_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("CONVERSATION_RETENTION_DAYS", "0")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("conversation_retention_days",)]


def test_session_merge_window_defaults_to_thirty_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("SESSION_MERGE_WINDOW_MIN", raising=False)

    assert Settings(_env_file=None).session_merge_window_min == 30


def test_session_merge_window_can_be_set_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("SESSION_MERGE_WINDOW_MIN", "45")

    assert Settings(_env_file=None).session_merge_window_min == 45


def test_a_session_merge_window_of_zero_minutes_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("SESSION_MERGE_WINDOW_MIN", "0")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("session_merge_window_min",)]


# `SIMPLE_HOWTO_REASONING_EFFORT` defaults to its tuned effort instead (#600).
@pytest.mark.parametrize("variable", ["ROUTER_REASONING_EFFORT", "EXTRACT_REASONING_EFFORT"])
def test_a_reasoning_effort_is_unset_unless_given(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    field = variable.lower()
    monkeypatch.delenv(variable, raising=False)

    assert getattr(Settings(_env_file=None), field) is None

    monkeypatch.setenv(variable, "  ")  # as copied from .env.example

    assert getattr(Settings(_env_file=None), field) is None

    for effort in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
        monkeypatch.setenv(variable, effort)

        assert getattr(Settings(_env_file=None), field) == effort


@pytest.mark.parametrize("variable", ["ROUTER_REASONING_EFFORT", "EXTRACT_REASONING_EFFORT"])
def test_an_unknown_reasoning_effort_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)
    monkeypatch.setenv(variable, "extreme")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [(variable.lower(),)]


def test_a_non_string_reasoning_effort_fails_validation() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None, router_reasoning_effort=1)  # type: ignore[arg-type]

    assert ("router_reasoning_effort",) in [error["loc"] for error in excinfo.value.errors()]


def _llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", EVAL_JUDGE_MODEL)


@pytest.mark.parametrize("prefix", ["ROUTER", "EXTRACT"])
def test_provider_preferences_are_unset_unless_given(
    monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    _llm_env(monkeypatch)
    key = f"{prefix}_PROVIDER_PREFERENCES"
    field = key.lower()
    monkeypatch.delenv(key, raising=False)

    assert getattr(Settings(_env_file=None), field) is None

    monkeypatch.setenv(
        key,
        '{"sort": "latency", "preferred_max_latency": {"p90": 2}, '
        '"quantizations": ["fp8", "nvfp4"], "only": ["modal", "wafer"]}',
    )

    assert getattr(Settings(_env_file=None), field) == ProviderPreferences(
        sort="latency",
        preferred_max_latency={"p90": 2},
        quantizations=["fp8", "nvfp4"],
        only=["modal", "wafer"],
    )

    monkeypatch.setenv(key, "  ")  # as copied from .env.example

    assert getattr(Settings(_env_file=None), field) is None


def test_provider_preferences_refuse_an_order_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit `order` turns off OpenRouter's latency-aware load balancing (ADR-0026)."""
    _llm_env(monkeypatch)
    monkeypatch.setenv("ROUTER_PROVIDER_PREFERENCES", '{"order": ["z-ai"]}')

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert excinfo.value.errors()[0]["loc"][:2] == ("router_provider_preferences", "order")


def test_provider_preferences_refuse_an_unknown_sort(monkeypatch: pytest.MonkeyPatch) -> None:
    _llm_env(monkeypatch)
    monkeypatch.setenv("EXTRACT_PROVIDER_PREFERENCES", '{"sort": "fastest"}')

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_a_leftover_single_slug_pin_in_the_env_file_fails_at_startup(tmp_path: Path) -> None:
    """`ROUTER_PROVIDER` and `EXTRACT_PROVIDER` are gone (#187): a `.env` still setting one
    fails loudly rather than quietly losing the pin it meant."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"DATABASE_URL={DATABASE_URL}\nOPENROUTER_API_KEY={OPENROUTER_API_KEY}\n"
        f"EVAL_JUDGE_MODEL={EVAL_JUDGE_MODEL}\nROUTER_PROVIDER=z-ai\n"
    )

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=env_file)

    assert ("router_provider",) in [error["loc"] for error in excinfo.value.errors()]


@pytest.mark.parametrize("prefix", ["ROUTER", "EXTRACT"])
def test_a_template_call_timeout_is_unset_unless_given(
    monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    _llm_env(monkeypatch)
    key = f"{prefix}_CALL_TIMEOUT_SECONDS"
    monkeypatch.delenv(key, raising=False)

    assert getattr(Settings(_env_file=None), key.lower()) is None

    monkeypatch.setenv(key, "12.5")

    assert getattr(Settings(_env_file=None), key.lower()) == 12.5

    monkeypatch.setenv(key, "")  # as copied from .env.example

    assert getattr(Settings(_env_file=None), key.lower()) is None


def test_a_template_call_timeout_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    _llm_env(monkeypatch)
    monkeypatch.setenv("ROUTER_CALL_TIMEOUT_SECONDS", "0")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_public_base_url_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://trainer.example")

    assert Settings(_env_file=None).public_base_url == "https://trainer.example"


def test_public_base_url_drops_a_trailing_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000/")

    assert Settings(_env_file=None).public_base_url == "http://localhost:8000"


def test_public_base_url_is_lowercased(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "HTTPS://Trainer.Example")

    assert Settings(_env_file=None).public_base_url == "https://trainer.example"


def test_missing_public_base_url_raises_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("PUBLIC_BASE_URL")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("public_base_url",)]


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "https://trainer.example/app",
        "ftp://trainer.example",
        "trainer.example",
        "https://",
        "http://localhost:abc",
        "http://[::1]:8000",
        "http://[::1",
        "https://trainer.example.",
        "http://localhost:0",
        "https://trainer.example?x=1",
        "https://trainer.example#top",
        "https://user:secret@trainer.example",
    ],
)
def test_an_invalid_public_base_url_fails_at_startup_naming_the_key(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", value)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [("public_base_url",)]
    assert "PUBLIC_BASE_URL" in str(excinfo.value)


@pytest.mark.parametrize("origin", ["http://localhost:8000", "http://127.0.0.1:8000"])
def test_llm_debug_log_is_allowed_on_localhost(
    monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("LLM_DEBUG_LOG", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", origin)

    assert Settings(_env_file=None).llm_debug_log is True


@pytest.mark.parametrize(
    "origin", ["https://trainer.example", "https://localhost.example.com", "http://testserver"]
)
def test_llm_debug_log_on_a_public_host_fails_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    # The debug log holds athletes' words, so it never runs where logs leave the host (#278).
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("LLM_DEBUG_LOG", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", origin)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    message = str(excinfo.value)
    assert "LLM_DEBUG_LOG" in message
    assert "PUBLIC_BASE_URL" in message
    for other_value in (OPENROUTER_API_KEY, DATABASE_URL, "secret", "test-client-secret"):
        assert other_value not in message


def test_llm_debug_log_off_is_allowed_on_a_public_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("LLM_DEBUG_LOG", "false")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://trainer.example")

    assert Settings(_env_file=None).llm_debug_log is False


def test_logs_default_to_text_at_info(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    settings = Settings(_env_file=None)

    assert (settings.log_format, settings.log_level) == ("text", "INFO")


@pytest.mark.parametrize(("key", "value"), [("LOG_FORMAT", "xml"), ("LOG_LEVEL", "LOUD")])
def test_an_unknown_log_format_or_level_fails_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(key, value)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert [error["loc"] for error in excinfo.value.errors()] == [(key.lower(),)]


def test_media_bucket_is_unset_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_object_storage(monkeypatch)
    monkeypatch.delenv("OBJECT_STORAGE_MEDIA_BUCKET", raising=False)

    assert Settings(_env_file=None).object_storage_media_bucket is None


def test_media_bucket_blank_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_object_storage(monkeypatch, OBJECT_STORAGE_MEDIA_BUCKET="  ")

    assert Settings(_env_file=None).object_storage_media_bucket is None


def test_media_bucket_is_read_with_the_storage_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_object_storage(monkeypatch, OBJECT_STORAGE_MEDIA_BUCKET="ai-trainer-media")

    assert Settings(_env_file=None).object_storage_media_bucket == "ai-trainer-media"


def test_media_bucket_needs_the_storage_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    for key in OBJECT_STORAGE_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OBJECT_STORAGE_MEDIA_BUCKET", "ai-trainer-media")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert "OBJECT_STORAGE_MEDIA_BUCKET" in str(excinfo.value)
    assert "OBJECT_STORAGE_ENDPOINT" in str(excinfo.value)


def test_media_public_base_url_is_unset_by_default_and_blank_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("MEDIA_PUBLIC_BASE_URL", raising=False)
    assert Settings(_env_file=None).media_public_base_url is None

    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", "  ")
    assert Settings(_env_file=None).media_public_base_url is None


def test_media_public_base_url_keeps_its_path_and_drops_a_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", "http://localhost:7070/ai-trainer-media/")

    assert (
        Settings(_env_file=None).media_public_base_url == "http://localhost:7070/ai-trainer-media"
    )


@pytest.mark.parametrize(
    "value",
    [
        "ftp://media.example.com",
        "media.example.com",
        "https://user:secret@media.example.com",
        "https://media.example.com/?token=secret",
        "https://media.example.com/#secret",
        "https://[secret.example.com/",
    ],
)
def test_media_public_base_url_rejects_the_wrong_shape_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", value)

    with pytest.raises(ValueError, match="MEDIA_PUBLIC_BASE_URL") as raised:
        Settings(_env_file=None)

    assert "secret" not in str(raised.value)


CLOUDFLARE_KEYS = {
    "CLOUDFLARE_ZONE_ID": "zone-id-value-0123",
    "CLOUDFLARE_PURGE_TOKEN": "purge-token-value-secret",
}


def test_settings_cloudflare_is_unset_when_absent_or_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    for key in CLOUDFLARE_KEYS:
        monkeypatch.setenv(key, " ")

    settings = Settings(_env_file=None)

    assert settings.cloudflare_zone_id is None
    assert settings.cloudflare_purge_token is None


def test_settings_cloudflare_token_stays_out_of_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    for key, value in CLOUDFLARE_KEYS.items():
        monkeypatch.setenv(key, value)

    settings = Settings(_env_file=None)

    assert settings.cloudflare_zone_id == "zone-id-value-0123"
    assert "purge-token-value-secret" not in repr(settings)


@pytest.mark.parametrize("only", list(CLOUDFLARE_KEYS))
def test_settings_cloudflare_partial_set_is_refused_without_echoing_values(
    monkeypatch: pytest.MonkeyPatch, only: str
) -> None:
    _set_required_keys(monkeypatch)
    for key in CLOUDFLARE_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(only, CLOUDFLARE_KEYS[only])

    with pytest.raises(ValueError, match="CLOUDFLARE_ZONE_ID and CLOUDFLARE_PURGE_TOKEN") as raised:
        Settings(_env_file=None)

    assert CLOUDFLARE_KEYS[only] not in str(raised.value)


def test_build_cdn_cache_is_none_unset_and_built_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_trainer.main import build_cdn_cache

    _set_required_keys(monkeypatch)
    for key in CLOUDFLARE_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert build_cdn_cache(Settings(_env_file=None)) is None

    for key, value in CLOUDFLARE_KEYS.items():
        monkeypatch.setenv(key, value)
    assert build_cdn_cache(Settings(_env_file=None)) is not None


def test_simple_howto_settings_default_and_blank_keeps_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `exercise.simple_howto` (ADR-0031, #589): blank keys as copied from `.env.example`.
    _set_required_keys(monkeypatch)
    for variable in (
        "SIMPLE_HOWTO_MODEL",
        "SIMPLE_HOWTO_PROVIDER_PREFERENCES",
        "SIMPLE_HOWTO_REASONING_EFFORT",
    ):
        monkeypatch.setenv(variable, "  ")

    settings = Settings(_env_file=None)

    assert settings.simple_howto_model == "z-ai/glm-5.3-flash"
    assert settings.simple_howto_provider_preferences == ProviderPreferences(only=["z-ai/fp8"])
    # Blank keeps the tuned effort: unset, the model would reason at its own `max` (#600).
    assert settings.simple_howto_reasoning_effort == "high"
    assert settings.exercise_simple_howto_max_chars == 180
    assert settings.exercise_simple_howto_timeout_seconds == 8.0

    monkeypatch.setenv("SIMPLE_HOWTO_MODEL", "other/model")
    monkeypatch.setenv("SIMPLE_HOWTO_PROVIDER_PREFERENCES", '{"sort": "latency"}')
    monkeypatch.setenv("SIMPLE_HOWTO_REASONING_EFFORT", "low")

    settings = Settings(_env_file=None)

    assert settings.simple_howto_model == "other/model"
    assert settings.simple_howto_provider_preferences == ProviderPreferences(sort="latency")
    assert settings.simple_howto_reasoning_effort == "low"


def test_simple_howto_defaults_match_the_measured_cap_and_pinned_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #600: the cap is a length cap from the longest cue-complete output in the smoke runs
    # (ADR-0031's #600 amendment), the upstream stays the model author's own fp8 endpoint, and
    # the effort is the one the smoke set passed at.
    _set_required_keys(monkeypatch)
    for variable in (
        "SIMPLE_HOWTO_PROVIDER_PREFERENCES",
        "SIMPLE_HOWTO_REASONING_EFFORT",
        "EXERCISE_SIMPLE_HOWTO_MAX_CHARS",
    ):
        monkeypatch.delenv(variable, raising=False)

    settings = Settings(_env_file=None)

    assert settings.simple_howto_reasoning_effort == "high"
    assert DEFAULT_EXERCISE_SIMPLE_HOWTO_MAX_CHARS == 180
    assert settings.exercise_simple_howto_max_chars == DEFAULT_EXERCISE_SIMPLE_HOWTO_MAX_CHARS
    assert settings.simple_howto_provider_preferences == ProviderPreferences(only=["z-ai/fp8"])
    assert settings.simple_howto_provider_preferences == DEFAULT_SIMPLE_HOWTO_PROVIDER


@pytest.mark.parametrize(
    ("variable", "field", "default"),
    [
        ("EXERCISE_SIMPLE_HOWTO_CHECK_THRESHOLD", "exercise_simple_howto_check_threshold", 0.12),
        (
            "EXERCISE_SIMPLE_HOWTO_CHECK_ADDS_THRESHOLD",
            "exercise_simple_howto_check_adds_threshold",
            0.5,
        ),
    ],
    ids=["keeps_cues", "adds_nothing"],
)
def test_simple_howto_check_thresholds_default_to_the_calibration(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str, default: float
) -> None:
    # The Jev check on a beginner how-to, one threshold per question (ADR-0031, #591), set at
    # calibration on 2026-11-22.
    _set_required_keys(monkeypatch)

    assert getattr(Settings(_env_file=None), field) == default

    monkeypatch.setenv(variable, "0.65")

    assert getattr(Settings(_env_file=None), field) == 0.65


@pytest.mark.parametrize(
    ("variable", "field"),
    [
        ("EXERCISE_SIMPLE_HOWTO_CHECK_THRESHOLD", "exercise_simple_howto_check_threshold"),
        (
            "EXERCISE_SIMPLE_HOWTO_CHECK_ADDS_THRESHOLD",
            "exercise_simple_howto_check_adds_threshold",
        ),
    ],
    ids=["keeps_cues", "adds_nothing"],
)
@pytest.mark.parametrize("value", ["-0.1", "1.1"])
def test_simple_howto_check_thresholds_are_probabilities(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError, match=field):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "variable", ["EXERCISE_SIMPLE_HOWTO_MAX_CHARS", "EXERCISE_SIMPLE_HOWTO_TIMEOUT_SECONDS"]
)
def test_simple_howto_limits_must_be_positive(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(variable, "0")

    with pytest.raises(ValidationError, match=variable.lower()):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    ("variable", "field", "calibrated"),
    [
        ("PICTURE_BRIEF_CHECK_MOVEMENT_THRESHOLD", "picture_brief_check_movement_threshold", 0.5),
        ("PICTURE_BRIEF_CHECK_RULES_THRESHOLD", "picture_brief_check_rules_threshold", 0.45),
    ],
    ids=["same_movement", "keeps_rules"],
)
def test_picture_brief_check_thresholds_default_to_the_calibration(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str, calibrated: float
) -> None:
    # Jev's check of a picture brief, one threshold per question (ADR-0031, #642), at the values
    # its calibration run set (jev-1.13, 22 cases x 3, 2026-11-23).
    _set_required_keys(monkeypatch)

    assert getattr(Settings(_env_file=None), field) == calibrated

    monkeypatch.setenv(variable, "0.65")

    assert getattr(Settings(_env_file=None), field) == 0.65


def test_card_picture_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # The exercise card draws a missing picture by default, under 1 USD a day (ADR-0031, #643).
    _set_required_keys(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.exercise_card_pictures_enabled is True
    assert settings.image_generation_daily_cap_usd == Decimal("1.00")

    monkeypatch.setenv("EXERCISE_CARD_PICTURES_ENABLED", "false")
    monkeypatch.setenv("IMAGE_GENERATION_DAILY_CAP_USD", "0")

    settings = Settings(_env_file=None)

    assert settings.exercise_card_pictures_enabled is False
    assert settings.image_generation_daily_cap_usd == 0


def test_card_picture_daily_cap_is_never_negative(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("IMAGE_GENERATION_DAILY_CAP_USD", "-0.01")

    with pytest.raises(ValidationError, match="image_generation_daily_cap_usd"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    ("variable", "field"),
    [
        ("PICTURE_BRIEF_CHECK_MOVEMENT_THRESHOLD", "picture_brief_check_movement_threshold"),
        ("PICTURE_BRIEF_CHECK_RULES_THRESHOLD", "picture_brief_check_rules_threshold"),
    ],
    ids=["same_movement", "keeps_rules"],
)
@pytest.mark.parametrize("value", ["-0.1", "1.1"])
def test_picture_brief_check_thresholds_are_probabilities(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError, match=field):
        Settings(_env_file=None)


def test_machine_read_settings_defaults_blank_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    for variable in (
        "MACHINE_READ_MODEL",
        "MACHINE_READ_PROVIDER_PREFERENCES",
        "MACHINE_READ_REASONING_EFFORT",
        "MACHINE_READ_CALL_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(variable, raising=False)

    settings = Settings(_env_file=None)

    assert settings.machine_read_model == "z-ai/glm-5.3-flash"
    assert settings.machine_read_provider_preferences == ProviderPreferences(
        only=["wafer/us", "parasail/fp8"], sort="latency"
    )
    assert settings.machine_read_reasoning_effort == "low"
    assert settings.machine_read_call_timeout_seconds == 10.0

    monkeypatch.setenv("MACHINE_READ_MODEL", "  ")
    monkeypatch.setenv("MACHINE_READ_PROVIDER_PREFERENCES", "")
    monkeypatch.setenv("MACHINE_READ_REASONING_EFFORT", " ")
    monkeypatch.setenv("MACHINE_READ_CALL_TIMEOUT_SECONDS", " ")

    blank = Settings(_env_file=None)
    assert blank.machine_read_model == "z-ai/glm-5.3-flash"
    assert blank.machine_read_provider_preferences == ProviderPreferences(
        only=["wafer/us", "parasail/fp8"], sort="latency"
    )
    assert blank.machine_read_reasoning_effort == "low"
    assert blank.machine_read_call_timeout_seconds == 10.0

    monkeypatch.setenv("MACHINE_READ_MODEL", "other/vision-model")
    monkeypatch.setenv("MACHINE_READ_PROVIDER_PREFERENCES", '{"sort": "price"}')
    monkeypatch.setenv("MACHINE_READ_REASONING_EFFORT", "medium")
    monkeypatch.setenv("MACHINE_READ_CALL_TIMEOUT_SECONDS", "15")

    custom = Settings(_env_file=None)
    assert custom.machine_read_model == "other/vision-model"
    assert custom.machine_read_provider_preferences == ProviderPreferences(sort="price")
    assert custom.machine_read_reasoning_effort == "medium"
    assert custom.machine_read_call_timeout_seconds == 15.0

    for bad_timeout in ("0", "-1"):
        monkeypatch.setenv("MACHINE_READ_CALL_TIMEOUT_SECONDS", bad_timeout)
        with pytest.raises(ValidationError, match="machine_read_call_timeout_seconds"):
            Settings(_env_file=None)


def test_passage_relevance_threshold_defaults_and_validates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.delenv("PASSAGE_RELEVANCE_THRESHOLD", raising=False)

    assert Settings(_env_file=None).passage_relevance_threshold == 0.6

    monkeypatch.setenv("PASSAGE_RELEVANCE_THRESHOLD", "0.75")
    assert Settings(_env_file=None).passage_relevance_threshold == 0.75

    for invalid in ("-0.1", "1.1"):
        monkeypatch.setenv("PASSAGE_RELEVANCE_THRESHOLD", invalid)
        with pytest.raises(ValidationError, match="passage_relevance_threshold"):
            Settings(_env_file=None)


INTERVALS_KEYS = {
    "INTERVALS_CLIENT_ID": "42",
    "INTERVALS_CLIENT_SECRET": "intervals-secret-value",
    # 32 zero bytes: the shape of a Fernet key, and no secret.
    "EXTERNAL_TOKEN_ENCRYPTION_KEY": "A" * 43 + "=",
}


@pytest.mark.parametrize("value", [None, "", "  "], ids=["absent", "empty", "spaces"])
def test_the_intervals_settings_are_unset_when_absent_or_blank(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    _set_required_keys(monkeypatch)
    for key in INTERVALS_KEYS:
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    settings = Settings(_env_file=None)

    assert settings.intervals_client_id is None
    assert settings.intervals_client_secret is None
    assert settings.external_token_encryption_key is None


def test_the_intervals_secrets_are_read_and_stay_out_of_repr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    for key, value in INTERVALS_KEYS.items():
        monkeypatch.setenv(key, value)

    settings = Settings(_env_file=None)

    assert settings.intervals_client_id == "42"
    for key in ("INTERVALS_CLIENT_SECRET", "EXTERNAL_TOKEN_ENCRYPTION_KEY"):
        secret = getattr(settings, key.lower())
        assert secret.get_secret_value() == INTERVALS_KEYS[key]
        assert INTERVALS_KEYS[key] not in repr(settings)


@pytest.mark.parametrize(
    "value", ["bm90LTMyLWJ5dGVz", "not base64 at all!", "żółć"], ids=["short", "text", "non-ascii"]
)
def test_a_malformed_token_encryption_key_refuses_to_start_without_printing_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv("EXTERNAL_TOKEN_ENCRYPTION_KEY", value)

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    printed = "".join(traceback.format_exception(excinfo.value))
    assert "EXTERNAL_TOKEN_ENCRYPTION_KEY must be" in printed
    assert value not in printed


def test_plan_generation_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    # 0.50 USD a UTC day for every athlete, and 10 requests per athlete a day (ADR-0043, #1077).
    _set_required_keys(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.plan_generation_daily_cap_usd == Decimal("0.50")
    assert settings.plan_generation_daily_user_limit == 10

    monkeypatch.setenv("PLAN_GENERATION_DAILY_CAP_USD", "0")
    monkeypatch.setenv("PLAN_GENERATION_DAILY_USER_LIMIT", "3")

    settings = Settings(_env_file=None)

    assert settings.plan_generation_daily_cap_usd == 0
    assert settings.plan_generation_daily_user_limit == 3


@pytest.mark.parametrize(
    ("variable", "value"),
    [("PLAN_GENERATION_DAILY_CAP_USD", "-0.01"), ("PLAN_GENERATION_DAILY_USER_LIMIT", "0")],
    ids=["negative-cap", "no-requests"],
)
def test_plan_generation_limits_are_never_below_their_floor(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    _set_required_keys(monkeypatch)
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError, match=variable.lower()):
        Settings(_env_file=None)


def test_plan_generate_call_settings_and_blanks_keep_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_keys(monkeypatch)
    for name in ("MODEL", "PROVIDER_PREFERENCES", "REASONING_EFFORT", "TIMEOUT_SECONDS"):
        monkeypatch.setenv(f"PLAN_GENERATE_{name}", " ")

    settings = Settings(_env_file=None)

    assert settings.plan_generate_model == "z-ai/glm-5.3-flash"
    assert settings.plan_generate_provider_preferences == ProviderPreferences(
        quantizations=["fp8"], sort="throughput"
    )
    assert settings.plan_generate_reasoning_effort == "low"
    assert settings.plan_generate_timeout_seconds == 120.0

    monkeypatch.setenv("PLAN_GENERATE_MODEL", "test/model")
    monkeypatch.setenv("PLAN_GENERATE_TIMEOUT_SECONDS", "30")

    settings = Settings(_env_file=None)

    assert settings.plan_generate_model == "test/model"
    assert settings.plan_generate_timeout_seconds == 30.0
