from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

# A template's output: a Pydantic model, or `str` for a reply that streams as text (ADR-0008).
type TemplateOutput = BaseModel | str


@dataclass(frozen=True, slots=True)
class PromptTemplate[DepsT: BaseModel, OutputT: TemplateOutput]:
    """A registered prompt: a body file, its typed variables and its typed output (ADR-0008).
    A reply template declares `str` output, so its text can stream to the athlete."""

    id: str
    version: int
    locale: str
    deps_type: type[DepsT]
    # One type, or several the model picks between, each its own output tool (ticket #164).
    output_type: type[OutputT] | tuple[type[OutputT], ...]
    # The attribute on `Settings` holding this template's OpenRouter model id — a caller
    # resolves it with `getattr(settings, template.model_settings_key)` before building the
    # `Model` it passes to the agent's `run`/`run_sync` (ADR-0007).
    model_settings_key: str
    # The `Settings` field holding this template's OpenRouter provider preferences, resolved
    # like `model_settings_key`. `None`, or an unset field, leaves OpenRouter's own balancing.
    provider_settings_key: str | None = None
    # The `Settings` field holding this template's reasoning effort, resolved like
    # `model_settings_key`. `None`, or an unset field, leaves the model's default.
    reasoning_effort_settings_key: str | None = None
    # The `Settings` field holding this template's call timeout in seconds, resolved like
    # `model_settings_key`. `None`, or an unset field, falls back to `llm_call_timeout_seconds`.
    timeout_settings_key: str | None = None
    # Sampling temperature for a template whose output the app reads (the router pins 0, so a
    # message routes the same way twice). `None` leaves the model's default.
    temperature: float | None = None
    # How often a reply that fails the output schema is sent back to the model. `None` leaves
    # Pydantic AI's default of 1.
    output_retries: int | None = None
    # Whether the persona comes before the template. A template that never writes to the
    # athlete (the extraction templates) does without it (ADR-0026 step 6).
    persona: bool = True
    # The output a run with these deps may return, when it is narrower than `output_type`: an
    # extraction resumed with the athlete's answer can only draft (ticket #164). Evals run each
    # case with it, as the app does.
    # Typed on `BaseModel`, not `DepsT`, so a template stays covariant in its deps.
    output_for: Callable[[BaseModel], type[OutputT] | tuple[type[OutputT], ...]] | None = None
    # The output types a run with these deps checks in code, sending a failing reply back to the
    # model within `output_retries` in the same run (`ModelRetry`), worded by a text from
    # `TextRenderer.render_text` (#600). The app's caller and the eval task both run with it.
    output_check: (
        Callable[[BaseModel, TextRenderer], type[OutputT] | tuple[type[OutputT], ...]] | None
    ) = None
    # Whether a call with this template may send images beside its prompt. Only
    # `gym.machine_read` does (ADR-0037); the gateway refuses images to any other.
    takes_images: bool = False


class TextRenderer(Protocol):
    """Renders a text kept beside the templates (`PromptRegistry.render_text`)."""

    def render_text(
        self, text_id: str, version: int, deps: BaseModel, *, locale: str = "en"
    ) -> str:
        """The text `<text_id>/v<version>.<locale>.md`, rendered with `deps`."""
        ...


class UnknownPromptTemplateError(LookupError):
    """Raised by `PromptRegistry.get` for an id/version that was never registered."""

    def __init__(self, template_id: str, version: int) -> None:
        super().__init__(f"No prompt template registered for id={template_id!r}, version={version}")
        self.template_id = template_id
        self.version = version


class ImagesNotAllowedError(ValueError):
    """Raised by a gateway asked to send images with a template that does not declare them."""

    def __init__(self, template_id: str, version: int) -> None:
        super().__init__(f"Template {template_id!r} v{version} does not take images")
        self.template_id = template_id
        self.version = version


class PromptTemplateVariableError(ValueError):
    """Raised when a template body references a variable absent from its deps model."""

    def __init__(
        self, *, variable: str, deps_type: type[BaseModel], template_id: str, version: int
    ) -> None:
        super().__init__(
            f"Template {template_id!r} v{version} references {{{{{variable}}}}}, "
            f"which is not a field of {deps_type.__name__}"
        )
        self.variable = variable
        self.deps_type = deps_type
