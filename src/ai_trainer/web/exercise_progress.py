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
    # "All machines": a slot per entry of a day, as many as the busiest line has that day, so two
    # entries on one machine and day are both drawn; a `null` where a line has no entry, and
    # `unplaced` where it has one with no value (a band with no place), which is marked.
    by_day = [
        {
            day: [p.value for p in line.points if p.day == day]
            for day in {p.day for p in line.points}
        }
        for line in view.series
    ]
    slots = [
        (day, k)
        for day in sorted({day for line in by_day for day in line})
        for k in range(max(len(line.get(day, ())) for line in by_day))
    ]
    chart["labels"] = [day.strftime(pattern) for day, _ in slots]
    chart["datasets"] = [
        {
            "label": line.label,
            "values": [
                (found[k] if k < len(found := by_day[i].get(day, [])) else None) for day, k in slots
            ],
            "unplaced": [
                k < len(found := by_day[i].get(day, [])) and found[k] is None for day, k in slots
            ],
        }
        for i, line in enumerate(view.series)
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
