"""Re-encodes a machine photo with Pillow, in memory (ADR-0037 *Photo route*, #678).

The format is sniffed from the bytes, never taken from the client's Content-Type. The pixel count
is checked before anything is decoded, and a `DecompressionBombWarning` is an error, as Pillow's
security handbook advises. What comes out is the first frame, turned upright from its EXIF
orientation, shrunk to 1024 px on its longest side and written as a JPEG with no EXIF, ICC
profile or other metadata. Nothing is written to disk or logged.
"""

import warnings
from io import BytesIO

from PIL import Image, ImageOps

from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.domain.machine_photos import PhotoTooLargeError, UnsupportedPhotoError

_FORMATS = ("JPEG", "PNG", "WEBP")
# A 24-megapixel phone camera is the largest photo worth decoding; the browser already shrinks
# to 1024 px (ADR-0037), so anything above this is not a photo the page sent.
MAX_PHOTO_PIXELS = 24_000_000
MAX_SIDE = 1024
_QUALITY = 85


class PillowPhotoReencoder:
    """Implements `PhotoReencoderPort`."""

    def reencode(self, data: bytes) -> ImageInput:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            try:
                return _reencode(data)
            except Image.DecompressionBombError, Image.DecompressionBombWarning:
                raise PhotoTooLargeError from None
            except OSError, SyntaxError, ValueError:
                # `UnidentifiedImageError` is an `OSError`; a truncated or corrupt file raises
                # one of these three while it decodes.
                raise UnsupportedPhotoError from None


def _reencode(data: bytes) -> ImageInput:
    with Image.open(BytesIO(data), formats=_FORMATS) as image:
        if image.width * image.height > MAX_PHOTO_PIXELS:
            raise PhotoTooLargeError
        # A JPEG can decode straight at a smaller scale; other formats ignore this.
        image.draft("RGB", (MAX_SIDE, MAX_SIDE))
        image.load()
        upright = ImageOps.exif_transpose(image).convert("RGB")
    upright.thumbnail((MAX_SIDE, MAX_SIDE))
    out = BytesIO()
    # Only what is passed here is written: no `exif`, no `icc_profile`, no other metadata.
    upright.save(out, "JPEG", quality=_QUALITY)
    return ImageInput(data=out.getvalue(), media_type="image/jpeg")
