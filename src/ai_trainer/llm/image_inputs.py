"""Image inputs of a gateway call: which templates take them, and how they are sent (ADR-0037)."""

from collections.abc import Sequence

from pydantic_ai.messages import BinaryContent, UserContent

from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import ImagesNotAllowedError, UnknownPromptTemplateError


def check_images(
    registry: PromptRegistry | None,
    template_id: str,
    template_version: int,
    images: Sequence[ImageInput],
) -> None:
    """Refuses images to a template that does not declare them, before any request or row."""
    if not images:
        return
    try:
        declared = registry is not None and registry.get(template_id, template_version).takes_images
    except UnknownPromptTemplateError:
        declared = False
    if not declared:
        raise ImagesNotAllowedError(template_id, template_version)


def user_prompt(prompt: str, images: Sequence[ImageInput]) -> str | Sequence[UserContent]:
    """The prompt alone, or each image as `BinaryContent` with any non-empty prompt before it."""
    if not images:
        return prompt
    binary: list[UserContent] = [
        BinaryContent(data=i.data, media_type=i.media_type) for i in images
    ]
    return [prompt, *binary] if prompt else binary
