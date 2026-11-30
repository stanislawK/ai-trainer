"""Writes the machine-photo fixtures (#678) next to this file, all drawn by Pillow, so no real
photo is ever committed. Run it again only to change a fixture:

    uv run python tests/fixtures/photos/make_fixtures.py
"""

import random
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageCms

HERE = Path(__file__).resolve().parent

_ORIENTATION = 0x0112
_GPS_IFD = 0x8825
# GPS tags: latitude ref, latitude, longitude ref, longitude.
_GPS = {1: "N", 2: (52.0, 13.0, 37.0), 3: "E", 4: (21.0, 0.0, 42.0)}


def _gps_rotated() -> bytes:
    """A 400 x 200 picture saved sideways: EXIF Orientation 6 says turn it 90 degrees to stand
    upright, and it carries a GPS position and an ICC profile, all of which must go."""
    image = Image.new("RGB", (400, 200), (200, 30, 30))
    image.paste((30, 30, 200), (0, 0, 100, 200))
    exif = Image.Exif()
    exif[_ORIENTATION] = 6
    exif.get_ifd(_GPS_IFD).update(_GPS)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    out = BytesIO()
    image.save(out, "JPEG", exif=exif, icc_profile=icc, quality=90)
    return out.getvalue()


def _plain(fmt: str) -> bytes:
    image = Image.new("RGB", (640, 480), (40, 160, 90))
    out = BytesIO()
    image.save(out, fmt)
    return out.getvalue()


def _big_noise() -> bytes:
    """Noise compresses badly, so a JPEG of it is large for its size: over 1.6 MB."""
    rng = random.Random(678)
    side = 1190
    image = Image.frombytes("RGB", (side, side), rng.randbytes(side * side * 3))
    out = BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


def _many_pixels(side_x: int, side_y: int) -> bytes:
    """A small file that declares many pixels: one-bit black compresses to almost nothing."""
    out = BytesIO()
    Image.new("1", (side_x, side_y), 0).save(out, "PNG", optimize=True)
    return out.getvalue()


# An ISO base media file's first box, as an iPhone HEIC starts; Pillow has no HEIC opener.
_HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + bytes(64)


def main() -> None:
    files = {
        "gps_rotated.jpg": _gps_rotated(),
        "photo.png": _plain("PNG"),
        "photo.webp": _plain("WEBP"),
        "not_an_image.txt": b"This is a text file, not a photo.\n",
        "heic_header.heic": _HEIC,
        "big_1_6mb.jpg": _big_noise(),
        # 32 million pixels: under Pillow's own warning, over the route's 24 million.
        "too_many_pixels.png": _many_pixels(8000, 4000),
        # 225 million pixels: over twice Pillow's MAX_IMAGE_PIXELS, so opening it is an error.
        "pixel_bomb.png": _many_pixels(15000, 15000),
    }
    for name, data in files.items():
        (HERE / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")


if __name__ == "__main__":
    main()
