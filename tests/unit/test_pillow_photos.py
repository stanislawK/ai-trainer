"""The server's re-encode of a machine photo (ADR-0037 *Photo route*, #678): the format is read
from the bytes, the pixel count is checked before any decoding, a decompression bomb warning is
an error, and what comes out is an upright JPEG of at most 1024 px with no metadata."""

import struct
import threading
import warnings
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageFile

from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.domain.machine_photos import PhotoTooLargeError, UnsupportedPhotoError

PHOTOS = Path(__file__).resolve().parents[1] / "fixtures" / "photos"


def _fixture(name: str) -> bytes:
    return (PHOTOS / name).read_bytes()


async def test_gps_jpeg_comes_out_upright_without_exif() -> None:
    source = _fixture("gps_rotated.jpg")
    with Image.open(BytesIO(source)) as original:
        assert original.size == (400, 200)
        assert original.getexif()[0x0112] == 6
        assert original.getexif().get_ifd(0x8825)
        assert "icc_profile" in original.info

    image = await PillowPhotoReencoder().reencode(source)

    assert image.media_type == "image/jpeg"
    with Image.open(BytesIO(image.data)) as out:
        assert out.format == "JPEG"
        # Orientation 6 turns the 400 x 200 picture to stand 200 x 400.
        assert out.size == (200, 400)
        assert not out.getexif()
        assert "exif" not in out.info
        assert "icc_profile" not in out.info
        # The left band was blue: once upright it is on top.
        top = out.convert("RGB").getpixel((100, 20))
        assert isinstance(top, tuple)
        assert top[2] > 150
        assert top[0] < 100


async def test_a_large_photo_is_shrunk_to_1024_on_its_longest_side() -> None:
    image = await PillowPhotoReencoder().reencode(_fixture("big_1_6mb.jpg"))

    with Image.open(BytesIO(image.data)) as out:
        assert max(out.size) == 1024


@pytest.mark.parametrize("name", ["photo.png", "photo.webp"])
async def test_png_and_webp_come_out_as_jpeg(name: str) -> None:
    image = await PillowPhotoReencoder().reencode(_fixture(name))

    assert image.media_type == "image/jpeg"
    with Image.open(BytesIO(image.data)) as out:
        assert out.format == "JPEG"
        assert out.size == (640, 480)


def _transparent_png(mode: str) -> bytes:
    """A 20 x 10 PNG whose every pixel is black and fully transparent."""
    source = BytesIO()
    if mode == "P":
        image = Image.new("P", (20, 10), 0)
        image.putpalette([0, 0, 0] * 256)
        image.save(source, "PNG", transparency=0)
    else:
        Image.new(mode, (20, 10), (0,) * len(mode)).save(source, "PNG")
    return source.getvalue()


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
async def test_a_transparent_png_comes_out_on_white(mode: str) -> None:
    image = await PillowPhotoReencoder().reencode(_transparent_png(mode))

    with Image.open(BytesIO(image.data)) as out:
        assert out.mode == "RGB"
        # The hidden black pixels stay hidden: the transparent area is white.
        pixel = out.getpixel((10, 5))
        assert isinstance(pixel, tuple)
        assert min(pixel) > 240


async def test_the_decode_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[threading.Thread] = []
    original_load = ImageFile.ImageFile.load

    def spy(self: ImageFile.ImageFile) -> object:
        threads.append(threading.current_thread())
        return original_load(self)

    monkeypatch.setattr(ImageFile.ImageFile, "load", spy)
    filters = list(warnings.filters)

    await PillowPhotoReencoder().reencode(_fixture("photo.png"))

    assert threads
    assert threading.main_thread() not in threads
    # The bomb filter is scoped to the header read on the loop and leaves nothing behind.
    assert warnings.filters == filters


@pytest.mark.parametrize(
    "failure",
    [EOFError, struct.error, ZeroDivisionError, MemoryError, RuntimeError],
    ids=["eof", "struct", "zero-division", "memory", "runtime"],
)
async def test_any_decode_failure_is_unsupported(
    monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    def broken(self: ImageFile.ImageFile) -> object:
        raise failure

    monkeypatch.setattr(ImageFile.ImageFile, "load", broken)

    with pytest.raises(UnsupportedPhotoError):
        await PillowPhotoReencoder().reencode(_fixture("photo.png"))


async def test_a_bomb_found_while_decoding_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    def bomb(self: ImageFile.ImageFile) -> object:
        raise Image.DecompressionBombError

    monkeypatch.setattr(ImageFile.ImageFile, "load", bomb)

    with pytest.raises(PhotoTooLargeError):
        await PillowPhotoReencoder().reencode(_fixture("photo.png"))


@pytest.mark.parametrize(
    "failure", [EOFError, struct.error, MemoryError], ids=["eof", "struct", "memory"]
)
async def test_any_header_failure_is_unsupported(
    monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    def broken(*_: object, **__: object) -> Image.Image:
        raise failure

    monkeypatch.setattr(Image, "open", broken)

    with pytest.raises(UnsupportedPhotoError):
        await PillowPhotoReencoder().reencode(_fixture("photo.png"))


@pytest.mark.parametrize("name", ["heic_header.heic", "not_an_image.txt"])
async def test_heic_and_text_are_unsupported(name: str) -> None:
    with pytest.raises(UnsupportedPhotoError):
        await PillowPhotoReencoder().reencode(_fixture(name))


async def test_a_gif_is_unsupported_whatever_it_claims() -> None:
    source = BytesIO()
    Image.new("RGB", (8, 8)).save(source, "GIF")

    with pytest.raises(UnsupportedPhotoError):
        await PillowPhotoReencoder().reencode(source.getvalue())


async def test_a_truncated_jpeg_is_unsupported() -> None:
    source = _fixture("big_1_6mb.jpg")

    with pytest.raises(UnsupportedPhotoError):
        await PillowPhotoReencoder().reencode(source[: len(source) // 2])


async def test_pixel_count_checked_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[object] = []
    original_load = ImageFile.ImageFile.load

    def spy(self: ImageFile.ImageFile) -> object:
        loads.append(self)
        return original_load(self)

    monkeypatch.setattr(ImageFile.ImageFile, "load", spy)

    with pytest.raises(PhotoTooLargeError):
        await PillowPhotoReencoder().reencode(_fixture("too_many_pixels.png"))

    assert loads == []


async def test_a_pixel_bomb_is_refused() -> None:
    with pytest.raises(PhotoTooLargeError):
        await PillowPhotoReencoder().reencode(_fixture("pixel_bomb.png"))


async def test_decompression_bomb_warning_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # 640 x 480 is over this limit but under twice it, so Pillow only warns: the route refuses.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 200_000)

    with pytest.raises(PhotoTooLargeError):
        await PillowPhotoReencoder().reencode(_fixture("photo.png"))
