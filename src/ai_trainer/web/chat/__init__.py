"""Wires the chat, the main screen, from its feature sub-routers (ticket #330): the page and its
composer (`thread`), the streamed reply (`reply`), the session draft cards (`drafts`), the
choice cards (`clarifications`), the exercise card's drawn picture (`card_pictures`, #644) and
the machine photo (`photos`, #678).
`user_id` comes only from the authenticated session (ADR-0005), and an ID from the URL or the
form is always looked up with it: another user's conversation, message, draft or question is a
404."""

from fastapi import APIRouter
from starlette.templating import Jinja2Templates

from ai_trainer.application.exercise_card_media import ExerciseCardMedia
from ai_trainer.application.exercise_card_picture import CardPictures
from ai_trainer.application.exercise_card_picture_flag import CardPictureFlag
from ai_trainer.application.exercise_simple_howto import CardHowtos
from ai_trainer.application.machine_photos import MachinePhotos
from ai_trainer.application.plan_creation import PlanCreation
from ai_trainer.application.ports.chat import ChatRepositoryPort
from ai_trainer.application.ports.machines import MachineContextPort, MachineRepositoryPort
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.application.reply import ReplyServices
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.web.chat.card_pictures import build_card_pictures_router
from ai_trainer.web.chat.clarifications import build_clarifications_router
from ai_trainer.web.chat.context import ChatContext
from ai_trainer.web.chat.drafts import build_drafts_router
from ai_trainer.web.chat.photos import build_photos_router
from ai_trainer.web.chat.plan_starter import build_plan_starter_router
from ai_trainer.web.chat.reply import build_reply_router
from ai_trainer.web.chat.thread import build_thread_router
from ai_trainer.web.failed_drafts import build_failed_draft_sport
from ai_trainer.web.glyphs import build_reply_glyph


def build_chat_router(
    templates: Jinja2Templates,
    *,
    chat: ChatRepositoryPort,
    replies: ReplyServices,
    sports: SportRegistry,
    retention_days: int,
    card_media: ExerciseCardMedia | None = None,
    card_howtos: CardHowtos | None = None,
    card_pictures: CardPictures | None = None,
    card_picture_flag: CardPictureFlag | None = None,
    machine_photos: MachinePhotos | None = None,
    machines: MachineRepositoryPort | None = None,
    machine_context: MachineContextPort | None = None,
    gyms: MyGyms | None = None,
    plans: PlansRepositoryPort | None = None,
    plan_creation: PlanCreation | None = None,
) -> APIRouter:
    templates.env.globals["reply_glyph"] = build_reply_glyph(sports)
    templates.env.globals["failed_draft_sport"] = build_failed_draft_sport(sports)
    ctx = ChatContext(
        templates=templates,
        chat=chat,
        replies=replies,
        sports=sports,
        retention_days=retention_days,
        card_media=card_media,
        card_howtos=card_howtos,
        card_pictures=card_pictures,
        card_picture_flag=card_picture_flag,
        machine_photos=machine_photos,
        machines=machines,
        machine_context=machine_context,
        gyms=gyms,
        plans=plans,
        plan_creation=plan_creation,
    )
    router = APIRouter()
    # In this order, so the routes and the OpenAPI document stay as they were.
    router.include_router(build_thread_router(ctx))
    router.include_router(build_reply_router(ctx))
    router.include_router(build_drafts_router(ctx))
    router.include_router(build_clarifications_router(ctx))
    router.include_router(build_card_pictures_router(ctx))
    router.include_router(build_photos_router(ctx))
    router.include_router(build_plan_starter_router(ctx))
    return router
