"""`GET /history`, `GET`/`DELETE /history/{session_id}` and `GET`/`POST /history/{session_id}/edit`
(PRD 0015 F3, B4, tickets #515, #516, #518, #932, #933, #977 and #978): the athlete's saved gym
sessions, rides and climbing sessions, newest first, one of them open beside the list, and its edit
form in the same sheet or panel. A ride or climbing session that no longer reads has no edit form
(404). Saving answers with the session view; a rejected value is a 422 with the form as typed and
that field marked, a session changed meanwhile a 409 with the form as typed, and neither saves
anything. Deleting, confirmed in the session's dialog, answers with the list. Progress is #517
(`web/exercise_progress.py`). An unknown id, or another athlete's, is a 404 (ADR-0021); a delete of
one answers with the list and a notice that the session was already deleted, since another tab's
delete looks the same."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from ai_trainer.application.session_history import (
    GymSessionDelete,
    SessionEdit,
    SessionHistory,
)
from ai_trainer.domain.history import (
    ListedSession,
    SessionChangedError,
    SessionEditError,
    SessionNotEditableError,
)
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import SessionNotFoundError
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import CONFLICT, NOT_FOUND, UNPROCESSABLE, is_htmx, parse_id
from ai_trainer.web.drafts import form_changes


def _opened(sessions: Sequence[ListedSession], wanted: UUID) -> ListedSession:
    opened = next((session for session in sessions if session.id == wanted), None)
    if opened is None:
        raise HTTPException(status_code=NOT_FOUND)
    return opened


def _editable(sessions: Sequence[ListedSession], wanted: UUID) -> ListedSession:
    """The session to edit; one that can't be is a 404."""
    opened = _opened(sessions, wanted)
    if not opened.editable:
        raise HTTPException(status_code=NOT_FOUND)
    return opened


def _keeps_form(opened: ListedSession, refusal: Exception) -> bool:
    """Whether a refused edit answers with the form as typed, not the session view: the session
    changed meanwhile and can still be edited (#978). A gym session refused for its rows still
    offers its edit, and those rows may not render at all, so it stays a bare 409 (#516)."""
    if opened.editable and isinstance(refusal, SessionNotEditableError):
        raise HTTPException(status_code=CONFLICT)
    return opened.editable


def _template(request: Request) -> str:
    return "partials/history/index.html" if is_htmx(request) else "pages/history/index.html"


def _status(errors: frozenset[str], *, conflict: bool, gone: bool) -> int:
    """A rejected edit is a 422, a refused one a 409 (#978), and a delete of a session no longer
    there a 404 (#518)."""
    if errors:
        return UNPROCESSABLE
    if conflict:
        return CONFLICT
    return NOT_FOUND if gone else 200


async def _posted(request: Request) -> dict[str, str]:
    """The edit form as typed. A form without its `version` never gets the current one back, or
    its next Save would overwrite a change the athlete hasn't seen (#978)."""
    form = await request.form()
    typed = {key: value for key, value in form.multi_items() if isinstance(value, str)}
    return {"version": "", **typed}


async def _deleted(deleting: GymSessionDelete, user_id: UUID, session_id: UUID) -> bool:
    """Whether this request deleted the session: `False` when it was no longer there."""
    try:
        await deleting.delete(user_id, session_id)
    except SessionNotFoundError:
        return False
    return True


def build_history_router(
    templates: Jinja2Templates,
    *,
    sports: SportRegistry,
    history: SessionHistory,
    editing: SessionEdit,
    deleting: GymSessionDelete,
) -> APIRouter:
    router = APIRouter()
    sport_icons = {sport.id: sport.icon for sport in sports.all()}

    def render(
        request: Request,
        sessions: Sequence[ListedSession],
        opened: ListedSession | None,
        *,
        edit: bool = False,
        values: Mapping[str, str] | None = None,
        errors: frozenset[str] = frozenset(),
        conflict: bool = False,
        gone: bool = False,
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            _template(request),
            {
                "sessions": sessions,
                "sport_icons": sport_icons,
                "open": opened,
                "editing": edit,
                "values": values or {},
                "errors": errors,
                "conflict": conflict,
                "gone": gone,
            },
            status_code=_status(errors, conflict=conflict, gone=gone),
        )

    @router.get("/history", response_class=HTMLResponse)
    async def history_index(request: Request) -> HTMLResponse:
        user: User = request.state.user
        return render(request, await history.list(user.id, user.timezone), None)

    @router.get("/history/{session_id}", response_class=HTMLResponse)
    async def history_session(request: Request, session_id: str) -> HTMLResponse:
        user: User = request.state.user
        sessions = await history.list(user.id, user.timezone)
        return render(request, sessions, _opened(sessions, parse_id(session_id)))

    @router.delete("/history/{session_id}", response_class=HTMLResponse)
    async def history_delete(request: Request, session_id: str) -> HTMLResponse:
        """The delete dialog's Delete session (B4, a hard delete, ADR-0022): answers with the
        list and no session open, pushing `/history`. A session already deleted, in another tab
        say, or another athlete's, is a 404 whose body is the list with a notice, so htmx 4
        swaps it in place of an error page, and nothing is deleted."""
        user: User = request.state.user
        gone = not await _deleted(deleting, user.id, parse_id(session_id))
        response = render(request, await history.list(user.id, user.timezone), None, gone=gone)
        response.headers["HX-Push-Url"] = "/history"
        return response

    @router.get("/history/{session_id}/edit", response_class=HTMLResponse)
    async def history_edit(request: Request, session_id: str) -> HTMLResponse:
        """The session's Edit: its exercises and sets, its rides, or its climbs, as a form
        in the same sheet or panel."""
        user: User = request.state.user
        sessions = await history.list(user.id, user.timezone)
        return render(request, sessions, _editable(sessions, parse_id(session_id)), edit=True)

    @router.post("/history/{session_id}/edit", response_class=HTMLResponse)
    async def history_save(request: Request, session_id: str) -> HTMLResponse:
        """The edit form's Save (B4): replaces the session's sets, rides or climbs and answers
        with its view, pushing its URL. The form's hidden `version` is the session's `updated_at`
        as rendered. A session that changed since (or a form without its `version`) is a 409 with
        the form as typed, and one whose rows no longer read a 409 with its view; nothing is
        written."""
        user: User = request.state.user
        wanted = parse_id(session_id)
        values = await _posted(request)
        fields = {key: value for key, value in values.items() if key != "version"}
        try:
            await editing.save(
                user.id, wanted, form_changes(fields.items()), version=values["version"]
            )
        except SessionNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        except (SessionNotEditableError, SessionChangedError) as refusal:
            sessions = await history.list(user.id, user.timezone)
            opened = _opened(sessions, wanted)
            edit = _keeps_form(opened, refusal)
            response = render(request, sessions, opened, edit=edit, values=values, conflict=True)
            # The session view has left the edit form's URL; the form as typed is still on it.
            response.headers.update({} if edit else {"HX-Push-Url": f"/history/{wanted}"})
            return response
        except SessionEditError as error:
            sessions = await history.list(user.id, user.timezone)
            return render(
                request,
                sessions,
                _opened(sessions, wanted),
                edit=True,
                values=values,
                errors=error.fields,
            )
        sessions = await history.list(user.id, user.timezone)
        response = render(request, sessions, _opened(sessions, wanted))
        response.headers["HX-Push-Url"] = f"/history/{wanted}"
        return response

    return router
