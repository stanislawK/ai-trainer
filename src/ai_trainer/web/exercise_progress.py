"""`GET /history/{session_id}/exercises/{index}` (PRD 0011 M2g, B37, B40, ticket #517): one
exercise's progress over time, opened from an exercise row of a saved session. `index` is the
entry's 0-based place in that session. A session that isn't the athlete's, an index past its
entries and an exercise they can't see are all a 404 (ADR-0021). `?machine=` is a machine ID,
`all` or `none` (ADR-0037, #682); one not on the athlete's entries of the exercise is a 404."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from ai_trainer.application.exercise_progress import ExerciseProgress, ProgressView
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import NOT_FOUND, parse_id

_UNITS = {
    ExerciseMeasure.LOAD_REPS: "kg",
    ExerciseMeasure.REPS: "reps",
    ExerciseMeasure.TIME: "s",
    ExerciseMeasure.DISTANCE: "m",
    # Speed, so faster plots higher; the table keeps the pace (#626).
    ExerciseMeasure.DISTANCE_TIME: "km/h",
    ExerciseMeasure.BAND_REPS: "",
}


def _chart(view: ProgressView) -> dict[str, object]:
    """What `static/js/charts.js` reads from the canvas: a label and a value per day, oldest
    first, `null` for a band with no place, and for a band chart its order for the axis."""
    pattern = "%-d %b %Y" if view.spans_years else "%-d %b"
    chart: dict[str, object] = {"unit": _UNITS[view.measure], "order": list(view.order)}
    if not view.series:
        chart["labels"] = [point.day.strftime(pattern) for point in view.points]
        chart["values"] = [point.value for point in view.points]
        return chart
    # "All machines": the days of every line, oldest first, a `null` where a line has none.
    days = sorted({point.day for line in view.series for point in line.points})
    chart["labels"] = [day.strftime(pattern) for day in days]
    chart["datasets"] = [
        {
            "label": line.label,
            "values": [next((p.value for p in line.points if p.day == day), None) for day in days],
        }
        for line in view.series
    ]
    return chart


def build_exercise_progress_router(
    templates: Jinja2Templates, *, progress: ExerciseProgress
) -> APIRouter:
    router = APIRouter()

    @router.get("/history/{session_id}/exercises/{index}", response_class=HTMLResponse)
    async def exercise_progress(
        request: Request, session_id: str, index: int, machine: str | None = None
    ) -> HTMLResponse:
        user: User = request.state.user
        view = await progress.view(
            user.id, user.timezone, parse_id(session_id), index, machine=machine
        )
        if view is None:
            raise HTTPException(status_code=NOT_FOUND)
        return templates.TemplateResponse(
            request,
            "pages/history/progress.html",
            {"view": view, "chart": _chart(view), "index": index},
        )

    return router
