"""My gyms during onboarding (PRD 0015 B27, F6, F18, ADR-0027, ADR-0028, #972): climbers-only,
skippable card right after the first venue sport's chats, sharing Settings' form validation and
save/remove helpers."""

from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse

from ai_trainer.domain.users import User
from ai_trainer.web.ai_onboarding.context import GYMS, OnboardingContext, path
from ai_trainer.web.chat.context import parse_id
from ai_trainer.web.venues import GymsSection, gyms_section, remove_gym, save_gym_form


class _OnboardingGymsRoutes:
    def __init__(self, ctx: OnboardingContext) -> None:
        self._ctx = ctx

    async def _render(
        self,
        request: Request,
        user: User,
        section: GymsSection,
        *,
        status_code: int = 200,
        section_only: bool = False,
    ) -> HTMLResponse:
        ctx = self._ctx
        context = {
            "gyms": section,
            "back_href": path(await ctx.beside(user, GYMS, -1)),
            "next_href": path(await ctx.beside(user, GYMS, 1)),
        }
        if section_only:
            return ctx.templates.TemplateResponse(
                request,
                "partials/onboarding/gyms_section.html",
                context,
                status_code=status_code,
            )
        return ctx.render(request, "gyms", context, status_code=status_code)

    async def show(self, request: Request) -> Response:
        ctx = self._ctx
        if (elsewhere := await ctx.misplaced(request, GYMS)) is not None:
            return elsewhere
        user: User = request.state.user
        return await self._render(request, user, gyms_section(await ctx.gyms.list(user.id)))

    async def add(self, request: Request) -> Response:
        return await self._save(request, None)

    async def edit(self, request: Request, gym_id: str) -> Response:
        return await self._save(request, parse_id(gym_id))

    async def remove(self, request: Request, gym_id: str) -> Response:
        ctx = self._ctx
        if (elsewhere := await ctx.misplaced(request, GYMS)) is not None:
            return elsewhere
        user: User = request.state.user
        section, status = await remove_gym(ctx.gyms, user.id, parse_id(gym_id))
        return await self._render(request, user, section, status_code=status, section_only=True)

    async def _save(self, request: Request, venue_id: UUID | None) -> Response:
        ctx = self._ctx
        if (elsewhere := await ctx.misplaced(request, GYMS)) is not None:
            return elsewhere
        user: User = request.state.user
        section, status = await save_gym_form(request, ctx.gyms, user.id, venue_id)
        return await self._render(request, user, section, status_code=status, section_only=True)


def build_gyms_router(ctx: OnboardingContext) -> APIRouter:
    router = APIRouter(prefix="/onboarding")
    routes = _OnboardingGymsRoutes(ctx)
    router.add_api_route("/gyms", routes.show, methods=["GET"], response_class=HTMLResponse)
    router.add_api_route("/gyms", routes.add, methods=["POST"], response_class=HTMLResponse)
    router.add_api_route(
        "/gyms/{gym_id}", routes.edit, methods=["POST"], response_class=HTMLResponse
    )
    router.add_api_route(
        "/gyms/{gym_id}", routes.remove, methods=["DELETE"], response_class=HTMLResponse
    )
    return router
