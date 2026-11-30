"""`POST /c/{conversation_id}/photos`: a machine photo (ADR-0037 *Photo route*, #678).

The guards run before the body is read: another user's or an unknown conversation is a 404, an
athlete without gym a 403, and a day with no photo left a 429. The body is then read in memory
under `machine_photo_max_bytes` (413 over it, 422 for any other form) and re-encoded (415 for
what isn't a JPEG, PNG or WebP, 413 for too many pixels). A client that leaves mid-body gets a
400 nobody reads, and nothing is logged. Until the photo becomes a chat turn
(#686) the route answers 204 and keeps nothing. CSRF and the active-user gate are the
middleware's, as on every chat route.
"""

from fastapi import APIRouter, HTTPException, Request, Response

from ai_trainer.application.chat import ConversationNotFoundError
from ai_trainer.domain.machine_photos import (
    DailyPhotoLimitError,
    NotAGymAthleteError,
    PhotoTooLargeError,
    UnsupportedPhotoError,
)
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import NOT_FOUND, ChatContext, parse_id
from ai_trainer.web.chat.photo_upload import (
    MalformedPhotoUploadError,
    PhotoUploadAbortedError,
    PhotoUploadTooLargeError,
    read_photo_upload,
)

NO_CONTENT = 204
# Looked up by `isinstance`, in this order, so a subclass gets its parent's status.
_REFUSALS: dict[type[Exception], int] = {
    ConversationNotFoundError: NOT_FOUND,
    NotAGymAthleteError: 403,
    DailyPhotoLimitError: 429,
    PhotoUploadTooLargeError: 413,
    PhotoTooLargeError: 413,
    UnsupportedPhotoError: 415,
    MalformedPhotoUploadError: 422,
    PhotoUploadAbortedError: 400,
}
_REFUSED = tuple(_REFUSALS)


def _status(refused: Exception) -> int:
    return next(code for kind, code in _REFUSALS.items() if isinstance(refused, kind))


class _PhotoRoutes:
    def __init__(self, ctx: ChatContext) -> None:
        self._ctx = ctx

    async def upload(self, request: Request, conversation_id: str) -> Response:
        photos = self._ctx.machine_photos
        if photos is None:
            raise HTTPException(status_code=NOT_FOUND)
        user: User = request.state.user
        conversation = parse_id(conversation_id)
        try:
            await photos.check(user.id, user.timezone, conversation)
            upload = await read_photo_upload(request, max_photo_bytes=photos.max_bytes)
            # Dropped here until #686 saves the turn and streams the reading.
            await photos.accept(user.id, user.timezone, photo=upload.photo, text=upload.message)
        except _REFUSED as refused:
            return Response(status_code=_status(refused))
        return Response(status_code=NO_CONTENT)


def build_photos_router(ctx: ChatContext) -> APIRouter:
    router = APIRouter()
    routes = _PhotoRoutes(ctx)
    router.post(
        "/c/{conversation_id}/photos",
        status_code=NO_CONTENT,
        response_class=Response,
        responses={
            400: {"description": "The client disconnected before the body ended"},
            403: {"description": "Gym is not among the athlete's sports"},
            404: {"description": "Not the athlete's conversation"},
            413: {"description": "Over machine_photo_max_bytes, or too many pixels"},
            415: {"description": "Not a JPEG, PNG or WebP"},
            422: {
                "description": "Not one photo part and at most one message field, or a message "
                "over MAX_MESSAGE_LENGTH characters"
            },
            429: {"description": "machine_photo_daily_limit used for the local day"},
        },
    )(routes.upload)
    return router
