"""Reads a machine photo's multipart body in memory (ADR-0037 invariant 1, #678).

Starlette's `request.form()` spools a file part over 1 MB to a temporary file on disk, so this
route never calls it. The body is streamed with a running cap and parsed by python-multipart's
callback parser into memory: exactly one `photo` part and at most one `message` field of at most
`MAX_MESSAGE_LENGTH` characters, the chat's own limit. A client that goes away mid-body ends the
request quietly. Nothing here logs or keeps the bytes.
"""

from dataclasses import dataclass, field

from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import ClientDisconnect, Request

from ai_trainer.application.chat import MAX_MESSAGE_LENGTH

PHOTO_FIELD = "photo"
MESSAGE_FIELD = "message"
# What the multipart framing and the text field may add around the photo.
FORM_OVERHEAD_BYTES = 64 * 1024
# UTF-8 spends at most 4 bytes on a character, so a longer message part is refused as it arrives;
# the exact limit is counted in characters once it decodes.
_MAX_MESSAGE_BYTES = 4 * MAX_MESSAGE_LENGTH


class PhotoUploadTooLargeError(Exception):
    """The body, or its photo part, is over the cap: a 413."""


class MalformedPhotoUploadError(Exception):
    """Not the form the page sends, or a message over `MAX_MESSAGE_LENGTH`: a 422."""


class PhotoUploadAbortedError(Exception):
    """The client disconnected before the body ended: nobody reads the answer, a 400."""


@dataclass(frozen=True, slots=True)
class PhotoUpload:
    photo: bytes = field(repr=False)
    message: str | None


class _Form:
    """Collects the parts as the parser reports them, refusing anything but the two fields."""

    def __init__(self, max_photo_bytes: int) -> None:
        self._max_photo_bytes = max_photo_bytes
        self._parts: dict[str, bytearray] = {}
        # The parser reports a part's headers before its data, and `on_headers_finished` either
        # sets this to the part's own buffer or refuses the part.
        self._current = bytearray()
        self._current_name = ""
        self._header_field = bytearray()
        self._header_value = bytearray()
        self._disposition: bytes | None = None
        self.ended = False

    def on_part_begin(self) -> None:
        self._disposition = None

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_field += data[start:end]

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def on_header_end(self) -> None:
        if bytes(self._header_field).lower() == b"content-disposition":
            self._disposition = bytes(self._header_value)
        self._header_field.clear()
        self._header_value.clear()

    def on_headers_finished(self) -> None:
        _, options = parse_options_header(self._disposition)
        name = options.get(b"name", b"").decode("latin-1")
        if name not in (PHOTO_FIELD, MESSAGE_FIELD) or name in self._parts:
            raise MalformedPhotoUploadError
        self._current_name = name
        self._current = self._parts[name] = bytearray()

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self._current += data[start:end]
        if self._current_name == PHOTO_FIELD and len(self._current) > self._max_photo_bytes:
            raise PhotoUploadTooLargeError
        if self._current_name == MESSAGE_FIELD and len(self._current) > _MAX_MESSAGE_BYTES:
            raise MalformedPhotoUploadError

    def on_end(self) -> None:
        self.ended = True

    def upload(self) -> PhotoUpload:
        photo = self._parts.get(PHOTO_FIELD)
        if not self.ended or photo is None:
            raise MalformedPhotoUploadError
        message = self._parts.get(MESSAGE_FIELD)
        try:
            text = None if message is None else message.decode("utf-8")
        except UnicodeDecodeError:
            raise MalformedPhotoUploadError from None
        if text is not None and len(text) > MAX_MESSAGE_LENGTH:
            raise MalformedPhotoUploadError
        return PhotoUpload(photo=bytes(photo), message=text)


def _declared_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    return int(raw) if raw is not None and raw.isdigit() else None


async def read_photo_upload(request: Request, *, max_photo_bytes: int) -> PhotoUpload:
    """The photo and its text, or `PhotoUploadTooLargeError` as soon as the body passes
    `max_photo_bytes` plus the form's allowance (a declared length over it is refused before
    reading), `MalformedPhotoUploadError`, or `PhotoUploadAbortedError` when the client leaves."""
    content_type, options = parse_options_header(request.headers.get("content-type"))
    boundary = options.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary:
        raise MalformedPhotoUploadError
    max_body = max_photo_bytes + FORM_OVERHEAD_BYTES
    declared = _declared_length(request)
    if declared is not None and declared > max_body:
        raise PhotoUploadTooLargeError
    form = _Form(max_photo_bytes)
    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": form.on_part_begin,
            "on_header_field": form.on_header_field,
            "on_header_value": form.on_header_value,
            "on_header_end": form.on_header_end,
            "on_headers_finished": form.on_headers_finished,
            "on_part_data": form.on_part_data,
            "on_end": form.on_end,
        },
    )
    try:
        await _feed(request, parser, max_body=max_body)
    except ClientDisconnect:
        raise PhotoUploadAbortedError from None
    return form.upload()


async def _feed(request: Request, parser: MultipartParser, *, max_body: int) -> None:
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > max_body:
            raise PhotoUploadTooLargeError
        try:
            parser.write(chunk)
        except MultipartParseError:
            raise MalformedPhotoUploadError from None
