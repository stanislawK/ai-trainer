from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.templating import Jinja2Templates

from ai_trainer.application.account import delete_account
from ai_trainer.application.machine_photos import AthleteSportsPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.application.ports.users import UsersRepositoryPort
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.climbing.payload import CLIMBING_SPORT_ID
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.users import User
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.cycling_card import CyclingCard, connected_athlete_id
from ai_trainer.web.settings_plan_views import build_settings_plans_view
from ai_trainer.web.venues import gyms_section


def build_settings_router(
    templates: Jinja2Templates,
    *,
    users: UsersRepositoryPort,
    profile: AthleteSportsPort,
    connections: ExternalConnectionsPort,
    sync_window_days: int,
    gyms: MyGyms,
    plans: PlansRepositoryPort,
    sports: SportRegistry,
    clock: ClockPort,
) -> APIRouter:
    """Wires `GET /settings` (ticket #41, the cycling card #856, My gyms #967, Training plans
    #1085) and `POST /settings/delete-account` (ticket #17, G7). The theme choice itself lives
    only in the browser (`static/js/theme.js`, ADR-0019); `GET /settings` carries no theme state.
    """
    router = APIRouter()

    @router.get("/settings", response_class=HTMLResponse)
    async def settings_index(request: Request) -> HTMLResponse:
        is_htmx = request.headers.get("HX-Request") == "true"
        template_name = "partials/settings/index.html" if is_htmx else "pages/settings/index.html"
        user: User = request.state.user
        cycling = my_gyms = training_plans = None
        # Before onboarding ends the gate would send any section's requests to `/onboarding`.
        user_sports = await profile.list_sports(user.id) if user.onboarded_at else ()
        if CYCLING_SPORT_ID in user_sports:
            cycling = CyclingCard(
                athlete_id=await connected_athlete_id(user.id, connections=connections),
                sync_window_days=sync_window_days,
                outcome=request.query_params.get("intervals"),
            )
        if user.onboarded_at:
            venues = await gyms.list(user.id)
            # A gym saved earlier stays theirs to edit after climbing leaves their sports.
            if venues or CLIMBING_SPORT_ID in user_sports:
                my_gyms = gyms_section(venues)
            current_plans = await plans.current_plans(user.id)
            if user_sports or current_plans:
                training_plans = build_settings_plans_view(
                    user=user,
                    user_sports=user_sports,
                    current_plans=current_plans,
                    sports=sports,
                    clock=clock,
                )
        return templates.TemplateResponse(
            request,
            template_name,
            {"cycling": cycling, "gyms": my_gyms, "training_plans": training_plans},
        )

    @router.post("/settings/delete-account")
    async def settings_delete_account(request: Request) -> Response:
        user: User = request.state.user
        await delete_account(user.id, users=users)

        # Same shape as `/auth/logout` (`web/auth.py`): htmx never processes redirect headers
        # on a 3xx, so an htmx-issued request needs `HX-Redirect` on a 2xx instead. Either way
        # the next request lands on "/" with no session cookie, and `ActiveUserGateMiddleware`
        # renders the unauthenticated page in its place.
        response: Response
        if request.headers.get("HX-Request") == "true":
            response = Response(status_code=200, headers={"HX-Redirect": "/"})
        else:
            response = RedirectResponse(url="/", status_code=303)
        response.delete_cookie(SESSION_COOKIE_NAME)
        return response

    return router
