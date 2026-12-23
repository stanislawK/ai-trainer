"""The value types, defaults and checks `Settings` is built from (ADR-0002), kept apart so the
class stays within the size rule (ADR-0003). Nothing here reads the environment."""

import json
import re
from decimal import Decimal
from typing import Annotated, Any, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import NoDecode

from ai_trainer.domain.llm_calls import ProviderPreferences, ReasoningEffort


class ExerciseSearchSettings(BaseModel):
    """The catalogue's search by meaning as the exercise shortlist's third input (ADR-0031,
    #429): one embedding call per name history doesn't know. On since #508, owner-directed after
    the smoke set and the latency scenario measured it; the search is cut off after the timeout,
    and with no catalogue chunks it finds nothing, so today's shortlist stands."""

    exercise_search_enabled: bool = True
    exercise_search_timeout_seconds: float = Field(default=2.5, gt=0)
    # When no trigram candidate scores this high, the typed name matches no catalogue name and is
    # read as a paraphrase: the search's order leads and the trigram list follows (#508). Measured
    # 2026-11-07: paraphrases top out at 0.32 to 0.34, real names start at 0.59 ("Triceps
    # pushdown"); fitted to those few names (ADR-0031's #508 amendment).
    exercise_name_match_floor: float = Field(default=0.5, ge=0, le=1)


class PictureBriefCheckSettings(BaseModel):
    """Jev's check of a picture brief before the image call (`picture_brief_check`, ADR-0031,
    #642): the brief is drawn only when each question's P(yes) is at or above its own threshold.
    A false pass draws a wrong picture (another movement, printed labels) that shows until an
    athlete flags it; a false fail only leaves the card without a picture until the next try. So
    both lean to a false fail. Calibrated on `typesafe/jev-1.13`, 22 dataset cases x 3 repeats,
    2026-11-23; they move via /tune-prompt picture_brief_check (ADR-0034)."""

    # `same_movement`: the brief shows the movement, body position and equipment the instructions
    # describe. Good briefs scored 0.94-0.99, briefs for another movement 0.02-0.04: the middle of
    # the gap. (A deadlift brief showing only the top position scored 0.43; it fails its rules.)
    picture_brief_check_movement_threshold: float = Field(default=0.5, ge=0, le=1)
    # `keeps_rules`: one figure, start and end position, plain background, no printed text. Good
    # briefs scored 0.58-0.98, ones asking for labels, two figures or one position 0.04-0.22.
    # Above the gap's middle, to lean to a false fail, and clear of a plank brief at 0.39-0.41.
    picture_brief_check_rules_threshold: float = Field(default=0.45, ge=0, le=1)


class GoalKindSettings(BaseModel):
    """Jev's pick of an onboarding goal's kind (`goal_kind`, PRD 0013 B45, ADR-0028 #618
    amendment, #625)."""

    # P(kind) at or above this proposes that kind on the summary. A wrong kind is seen and fixed
    # there, but if confirmed it shapes later gym answers (B46); a missing kind costs only an
    # empty pick. So a new set starts on the side of missing (ADR-0034), and it moves via
    # /tune-prompt goal_kind. First run (2026-11-23, 23 cases x 3): every pick right at P 0.99 or
    # more, near-ties included, so 0.7 drops only a pick Jev is split on.
    goal_kind_threshold: float = Field(default=0.7, ge=0, le=1)


def split_comma_separated(value: Any) -> Any:  # noqa: ANN401 -- raw env input of any type
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


CommaSeparated = Annotated[list[str], NoDecode, BeforeValidator(split_comma_separated)]


class FieldExportSettings(BaseModel):
    """Who may export their own chats through `/api/admin/field/chats` (ADR-0038, #805)."""

    # `users.id` values. Nobody by default; a token owner not listed gets an empty export.
    field_export_user_ids: Annotated[
        list[UUID], NoDecode, BeforeValidator(split_comma_separated)
    ] = []


def json_object(value: Any) -> Any:  # noqa: ANN401 -- raw env input of any type
    # Decoded here, not by pydantic-settings, so a blank value copied from `.env.example` is
    # unset rather than invalid JSON; the object is then checked field by field.
    if isinstance(value, str):
        return json.loads(value) if value.strip() else None
    return value


# A template's OpenRouter provider preferences as one JSON object, e.g.
# `{"sort": "latency", "preferred_max_latency": {"p90": 2}}` (ADR-0026 step 4).
ProviderPreferencesSetting = Annotated[
    ProviderPreferences | None, NoDecode, BeforeValidator(json_object)
]
# A template's own call timeout; unset falls back to `llm_call_timeout_seconds`.
CallTimeout = Annotated[float | None, Field(gt=0)]

# Picked on `onboarding.about_you`'s first eval baseline (ADR-0028, #254): 98% of its
# assertions at `low` effort on fp8/nvfp4 upstreams sorted by latency. OpenRouter's default
# price sort lands on an upstream with no structured outputs, which fails the read.
DEFAULT_ONBOARDING_MODEL = "z-ai/glm-5.3-flash"
DEFAULT_ONBOARDING_PROVIDER = ProviderPreferences(sort="latency", quantizations=["fp8", "nvfp4"])
DEFAULT_ONBOARDING_REASONING_EFFORT: ReasoningEffort = "low"

# The starting point for `<sport>.answer` (#421), confirmed by its smoke set. #629 pinned it to
# BaseTen's fp8 endpoint, after latency-sorted fp8/nvfp4 routing made `gym.answer` v3's smoke set
# swing between runs. #670 keeps fp8 only but drops the pin: BaseTen's shared pool answered 429
# on 10-16 of 19 smoke cases (2026-12-01, 2026-12-04), and `only` left nothing to fall back to.
# Latency-sorted, BaseTen still leads (p50 427 ms; parasail/fp8 535 ms, near-ai/fp8 793 ms,
# `list-model-endpoints`, 2026-12-01). Effort stays `low`: `high` (glm-5.3-flash offers low,
# high and max, `get-model`, 2026-12-01) passed the mixed nutrition passage more often but
# repeated a reply's opening twice and was no steadier over the whole set (#670; #701 trims it
# in code). `ANSWER_PROVIDER_PREFERENCES` and `ANSWER_REASONING_EFFORT` override them.
DEFAULT_ANSWER_MODEL = "z-ai/glm-5.3-flash"
DEFAULT_ANSWER_PROVIDER = ProviderPreferences(quantizations=["fp8"], sort="latency")
DEFAULT_ANSWER_REASONING_EFFORT: ReasoningEffort = "low"

# `media.picture_brief` (ADR-0031, #532): what the other read templates run on; its smoke set
# confirms it.
DEFAULT_PICTURE_BRIEF_MODEL = "z-ai/glm-5.3-flash"
# `exercise.simple_howto` (ADR-0031 *Beginner how-to*, #589, tuned at #600): what the other read
# templates run on, on the model author's own fp8 endpoint (`list-model-endpoints`, 2026-11-22:
# structured outputs, 100% uptime, p50 1.4 s; under price routing some calls ran out of tokens,
# #589). Reasoning is mandatory and defaults to `max` (`get-model`, 2026-11-22), so the effort is
# set: `high` passed the smoke set where `low` passed 1 of 7. The cap is a length cap, not two
# card lines (ADR-0031's #600 amendment): measured 2026-11-22 with the real `exercise_card`
# macro at 390 px, two lines hold about 45 characters on a picture row and 65 text-only, too few
# for the cues. 180 fits the longest cue-complete output of #600's runs (the deadlift's, 165
# characters); the card keeps its two-line clamp and "More" shows the rest.
DEFAULT_SIMPLE_HOWTO_MODEL = "z-ai/glm-5.3-flash"
DEFAULT_SIMPLE_HOWTO_PROVIDER = ProviderPreferences(only=["z-ai/fp8"])
DEFAULT_SIMPLE_HOWTO_REASONING_EFFORT: ReasoningEffort = "high"
DEFAULT_EXERCISE_SIMPLE_HOWTO_MAX_CHARS = 180


class SimpleHowtoSettings(BaseModel):
    """`exercise.simple_howto`'s model, upstream routing, reasoning effort and timeout (ADR-0026),
    and the longest text it may store (ADR-0031). A blank model, preferences or effort keeps the
    default."""

    simple_howto_model: str = DEFAULT_SIMPLE_HOWTO_MODEL
    simple_howto_provider_preferences: ProviderPreferencesSetting = DEFAULT_SIMPLE_HOWTO_PROVIDER
    simple_howto_reasoning_effort: ReasoningEffort | None = DEFAULT_SIMPLE_HOWTO_REASONING_EFFORT
    exercise_simple_howto_max_chars: int = Field(
        default=DEFAULT_EXERCISE_SIMPLE_HOWTO_MAX_CHARS, gt=0
    )
    # The card falls back to the clamped original, so a slow call is cut short.
    exercise_simple_howto_timeout_seconds: float = Field(default=8.0, gt=0)
    # Jev's check (`exercise_simple_howto_check`, ADR-0031, #591) stores the text only when each
    # question's P(yes) is at or above its own threshold. A false pass shows a wrong how-to to
    # every athlete until one flags it; a false fail keeps only the clamped original on the card.
    # Both were calibrated on `typesafe/jev-1.13`, 24 dataset cases x 3 repeats, 2026-11-22, and
    # move via /tune-prompt exercise_simple_howto_check.
    # `keeps_cues`: good summaries scored 0.18-0.80, ones that drop a cue 0.03-0.06. Jev reads
    # "every cue" strictly, so a good summary that leaves out a non-safety detail scores low,
    # hence a low threshold just above the drops.
    exercise_simple_howto_check_threshold: float = Field(default=0.12, ge=0, le=1)
    # `adds_nothing`: good summaries scored 0.88-0.96; ones that add a cue or number, change a
    # number or describe another movement 0.03-0.24 (the deadlift grip width the highest). The
    # midpoint of the gap.
    exercise_simple_howto_check_adds_threshold: float = Field(default=0.5, ge=0, le=1)

    @field_validator("simple_howto_model", mode="before")
    @classmethod
    def _blank_model_is_the_default(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return DEFAULT_SIMPLE_HOWTO_MODEL
        return value

    @field_validator("simple_howto_provider_preferences", mode="before")
    @classmethod
    def _blank_preferences_are_the_default(cls, value: object) -> object:
        # As `.env.example` leaves it: blank keeps the pinned upstream, not OpenRouter's routing.
        if isinstance(value, str) and not value.strip():
            return DEFAULT_SIMPLE_HOWTO_PROVIDER
        return value

    @field_validator("simple_howto_reasoning_effort", mode="before")
    @classmethod
    def _blank_effort_is_the_default(cls, value: object) -> object:
        # Unset, the model reasons at its own `max` (#600).
        if isinstance(value, str) and not value.strip():
            return DEFAULT_SIMPLE_HOWTO_REASONING_EFFORT
        return value


class CardPictureSettings(BaseModel):
    """The picture the exercise card draws when a catalogue exercise has none (ADR-0031 *Picture
    on the card*, #643). The cap sums every athlete's brief, check and picture calls per UTC
    day, a picture with no reported cost at `IMAGE_GENERATION_PRICE_USD`."""

    exercise_card_pictures_enabled: bool = True
    image_generation_daily_cap_usd: Decimal = Field(default=Decimal("1.00"), ge=0)


class MachinePickSettings(BaseModel):
    """Machine matching and Jev pick (`machine_pick`, B48, B49, ADR-0037, #679, #681, #685)."""

    # P(option) >= this drafts a saved/new machine with no card when brand/model is printed.
    machine_pick_threshold: float = Field(default=0.9, ge=0, le=1)
    # Trigram similarity floor against `athlete_machines.match_text` (matches exercise floor).
    machine_match_threshold: float = Field(default=0.25, ge=0, le=1)
    # Share of an exercise's entries on one machine that prefills it on a draft (B49, ADR-0037).
    usual_machine_share: float = Field(default=0.8, gt=0, le=1)


# `gym.machine_read` (ADR-0037, #674): ZDR image-verified upstreams sorted by latency, effort low.
DEFAULT_MACHINE_READ_MODEL = "z-ai/glm-5.3-flash"
_ZDR_IMAGE_UPSTREAMS = ["wafer/us", "parasail/fp8"]
DEFAULT_MACHINE_READ_PROVIDER = ProviderPreferences(only=_ZDR_IMAGE_UPSTREAMS, sort="latency")
DEFAULT_MACHINE_READ_REASONING_EFFORT: ReasoningEffort = "low"
DEFAULT_MACHINE_READ_TIMEOUT_SECONDS = 10.0
_PositiveFloat = Annotated[float, Field(gt=0)]


class MachineReadSettings(BaseModel):
    """`gym.machine_read` model, ZDR upstream routing, effort and timeout (ADR-0037, #674)."""

    machine_read_model: str = DEFAULT_MACHINE_READ_MODEL
    machine_read_provider_preferences: ProviderPreferencesSetting = DEFAULT_MACHINE_READ_PROVIDER
    machine_read_reasoning_effort: ReasoningEffort | None = DEFAULT_MACHINE_READ_REASONING_EFFORT
    machine_read_call_timeout_seconds: _PositiveFloat = DEFAULT_MACHINE_READ_TIMEOUT_SECONDS

    @field_validator(
        "machine_read_model", "machine_read_provider_preferences",
        "machine_read_reasoning_effort", "machine_read_call_timeout_seconds",
        mode="before",
    )  # fmt: skip
    @classmethod
    def _blank_machine_read_keeps_default(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, str) and not value.strip() and info.field_name is not None:
            return cls.model_fields[info.field_name].default
        return value


class ExerciseCatalogueSettings(
    ExerciseSearchSettings,
    SimpleHowtoSettings,
    PictureBriefCheckSettings,
    CardPictureSettings,
    MachinePickSettings,
    MachineReadSettings,
):
    """The catalogue's search, how-to, picture-check and card-picture settings, and the machine
    pick that comes before the catalogue (ADR-0037), as one base of `Settings`."""


# The fallback media source's model and its tool-printed price per picture (ADR-0031 #524,
# 2026-11-08). The catalogue's `image_output` line reads lower; the price only gates the call
# against the run's cap, so the higher figure is the safe side (#533).
DEFAULT_IMAGE_GENERATION_MODEL = "google/gemini-3.1-flash-lite-image"
# Dated `canonical_slug`s (`get-model`, 2026-11-11) of the image models we know, by the model ID
# that is called: what a stored picture's `source_ref` records (ADR-0031 *Fallback media
# source*). A model not listed here is recorded under its own ID.
IMAGE_MODEL_DATED_SLUGS = {
    DEFAULT_IMAGE_GENERATION_MODEL: "google/gemini-3.1-flash-lite-image-20260630",
}


def image_model_source_ref(model: str) -> str:
    return IMAGE_MODEL_DATED_SLUGS.get(model, model)


DEFAULT_IMAGE_GENERATION_PRICE_USD = Decimal("0.0336")

# Chosen by the owner at #417 (ADR-0033): one space for English and Polish, on DeepInfra only.
DEFAULT_EMBEDDING_MODEL = "qwen/qwen3-embedding-8b"
DEFAULT_EMBEDDING_PROVIDER = ProviderPreferences(only=["deepinfra"])

# A Jev ID carries a version number; aliases such as `~typesafe/jev-latest` move under a
# calibrated threshold, so they are refused (ADR-0020).
VERSIONED_DECISION_MODEL = re.compile(r"^[a-z0-9-]+/jev-\d+\.\d+(\.\d+)?(-\d{8})?$")
# The only hosts `LLM_DEBUG_LOG` may run behind (#278); `localhost.example.com` is public.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
# Set together or not at all (ADR-0033). `object_storage_region` has a default, so it isn't one.
OBJECT_STORAGE_KEYS = (
    "object_storage_endpoint",
    "object_storage_access_key_id",
    "object_storage_secret_access_key",
    "object_storage_uploads_bucket",
)


def http_origin(value: str) -> str | None:
    """`value` as a lower-case http(s) origin, or None when it is anything else."""
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return None
    # An IPv6 literal or a trailing-dot host would never match the Host header Starlette's
    # trusted-host check compares, locking the app out of every request.
    has_host = bool(host) and ":" not in host and not host.endswith(".") and port != 0
    if (
        parts.scheme not in ("http", "https")
        or not has_host
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    return f"{parts.scheme}://{parts.netloc.lower()}"


def _public_origin(value: str) -> str:
    origin = http_origin(value)
    if origin is None:
        raise ValueError("must be an http(s) origin without a path, such as https://wger.de")
    return origin


# A public service's base URL (PMC's bucket, wger.de), kept as its lower-case origin.
PublicOrigin = Annotated[str, AfterValidator(_public_origin)]


class ObjectStorageSettings(BaseModel):
    """The `uploads` and `media` buckets on an S3-compatible service (ADR-0033): R2 in
    production, versitygw under `make start`. R2's region is `auto`; the timeout bounds one
    request with its retries. `Settings` reads a blank key as unset."""

    object_storage_endpoint: str | None = None
    object_storage_region: str = "auto"
    object_storage_access_key_id: SecretStr | None = None
    object_storage_secret_access_key: SecretStr | None = None
    object_storage_uploads_bucket: str | None = None
    object_storage_timeout_seconds: float = Field(default=60.0, gt=0)
    # Catalogue pictures (ADR-0031), on the same service and keys. Optional, so a release never
    # waits on it; set without the keys it refuses to start (#530).
    object_storage_media_bucket: str | None = None
    # Where a browser reads a stored picture (ADR-0031): R2's custom domain on the media bucket in
    # production, versitygw's path-style URL under `make start`. A path is allowed; unset means no
    # picture URL. No trailing slash once validated.
    media_public_base_url: str | None = None
    # Purging a removed picture from Cloudflare's cache (ADR-0031 `removed`, #557): the media
    # zone's ID and a custom token scoped to Cache Purge on that zone only. Both or neither.
    cloudflare_zone_id: str | None = None
    cloudflare_purge_token: SecretStr | None = None
    cloudflare_purge_timeout_seconds: float = Field(default=8.0, gt=0, le=30)

    @field_validator("media_public_base_url")
    @classmethod
    def _media_public_base_url_is_a_plain_http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parts = urlsplit(value)
            plain = (
                parts.scheme in ("http", "https")
                and bool(parts.hostname)
                and parts.username is None
                and parts.password is None
                and "?" not in value
                and "#" not in value
            )
        except ValueError:
            plain = False
        if not plain:
            # Never echoes the value: credentials pasted into the URL would reach the log.
            raise ValueError(
                "MEDIA_PUBLIC_BASE_URL must be an http(s) URL without credentials, a query or a "
                "fragment, such as https://media.example.com"
            )
        return value.rstrip("/")

    @field_validator("object_storage_endpoint")
    @classmethod
    def _object_storage_endpoint_is_an_origin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        origin = http_origin(value)
        if origin is None:
            # Never echoes the value: credentials pasted into the URL would reach the log.
            raise ValueError(
                "OBJECT_STORAGE_ENDPOINT must be an http(s) origin without a path or credentials, "
                "such as http://localhost:7070"
            )
        return origin

    @model_validator(mode="after")
    def _object_storage_all_or_nothing(self) -> Self:
        # Unset is fine until a feature needs it, so a release never waits on new keys. Half set
        # is a mistake that should stop the app at start, not at an admin's upload.
        missing = [key.upper() for key in OBJECT_STORAGE_KEYS if getattr(self, key) is None]
        if 0 < len(missing) < len(OBJECT_STORAGE_KEYS):
            raise ValueError(f"object storage is only partly set; missing {', '.join(missing)}")
        if self.object_storage_media_bucket is not None and missing:
            raise ValueError(
                f"OBJECT_STORAGE_MEDIA_BUCKET needs every OBJECT_STORAGE_* key, the uploads bucket "
                f"included; missing "
                f"{', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def _cloudflare_purge_is_all_or_nothing(self) -> Self:
        if (self.cloudflare_zone_id is None) != (self.cloudflare_purge_token is None):
            raise ValueError(
                "CLOUDFLARE_ZONE_ID and CLOUDFLARE_PURGE_TOKEN must be set together or not at all"
            )
        return self
