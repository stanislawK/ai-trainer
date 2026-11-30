"""Re-encodes a machine photo with Pillow, in memory (ADR-0037 *Photo route*, #678).

The format is sniffed from the bytes, never taken from the client's Content-Type. The header is
read on the event loop, where it is cheap: the pixel count is checked before anything is decoded,
and a `DecompressionBombWarning` is an error, as Pillow's security handbook advises. The filter
stays on the loop because `warnings.catch_warnings` changes process-wide state on this build
(`sys.flags.context_aware_warnings` is off), which a worker thread must not touch. The decode and
the encode, the slow part, run in a worker thread so the one uvicorn process keeps serving.

What comes out is the first frame, turned upright from its EXIF orientation, laid on white where
it is transparent, shrunk to 1024 px on its longest side and written as a JPEG with no EXIF, ICC
profile or other metadata. Any other failure to read the bytes is an unsupported photo. Nothing
is written to disk or logged.
"""

import asyncio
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
_WHITE = (255, 255, 255, 255)
_BOMB = (Image.DecompressionBombError, Image.DecompressionBombWarning)


class PillowPhotoReencoder:
    """Implements `PhotoReencoderPort`."""

    async def reencode(self, data: bytes) -> ImageInput:
        image = _open(data)
        try:
            return await asyncio.to_thread(_encode_or_refuse, image)
        finally:
            image.close()


def _open(data: bytes) -> Image.Image:
    """The image with only its header read, on the loop under the bomb filter."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            image = Image.open(BytesIO(data), formats=_FORMATS)
        except _BOMB:
            raise PhotoTooLargeError from None
        except Exception:
            # `UnidentifiedImageError`, or a broken header raising anything at all.
            raise UnsupportedPhotoError from None
    if image.width * image.height > MAX_PHOTO_PIXELS:
        image.close()
        raise PhotoTooLargeError
    return image


def _encode_or_refuse(image: Image.Image) -> ImageInput:
    try:
        return _encode(image)
    except _BOMB:
        raise PhotoTooLargeError from None
    except Exception:
        # A truncated or corrupt file can raise almost anything while it decodes.
        raise UnsupportedPhotoError from None


def _encode(image: Image.Image) -> ImageInput:
    # A JPEG can decode straight at a smaller scale; other formats ignore this.
    image.draft("RGB", (MAX_SIDE, MAX_SIDE))
    image.load()
    upright = _on_white(ImageOps.exif_transpose(image))
    upright.thumbnail((MAX_SIDE, MAX_SIDE))
    out = BytesIO()
    # Only what is passed here is written: no `exif`, no `icc_profile`, no other metadata.
    upright.save(out, "JPEG", quality=_QUALITY)
    return ImageInput(data=out.getvalue(), media_type="image/jpeg")


def _on_white(image: Image.Image) -> Image.Image:
    """RGB, with any transparent pixels laid on white rather than showing what they hide."""
    if not image.has_transparency_data:
        return image.convert("RGB")
    rgba = image.convert("RGBA")
    return Image.alpha_composite(Image.new("RGBA", rgba.size, _WHITE), rgba).convert("RGB")
