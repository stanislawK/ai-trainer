from typing import Protocol

from ai_trainer.application.ports.llm_gateway import ImageInput


class PhotoReencoderPort(Protocol):
    """Checks a machine photo and re-encodes it in memory, metadata dropped (ADR-0037 invariant
    2): the server never trusts the browser's own strip. Raises `UnsupportedPhotoError` for bytes
    that are not a JPEG, PNG or WebP, and `PhotoTooLargeError` for too many pixels. Nothing it is
    given or returns is written anywhere. The decode runs off the event loop."""

    async def reencode(self, data: bytes) -> ImageInput: ...
