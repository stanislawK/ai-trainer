"""Climbing grades read by the session's gym, end to end on PostgreSQL and Jinja2
(ADR-0027, ADR-0014, PRD 0015 B28, #974)."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.orm import TrainingSessionOrm
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.application.drafts import edit_draft
from ai_trainer.application.ports.conversation import TemplateRef
from ai_trainer.application.reply.save import save
from ai_trainer.application.reply.shared import Answer, ReplyServices
from ai_trainer.application.reply.store_draft import store_draft
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    SAME_SESSION_ADD_COPY_KEY,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_PAYLOAD_VERSION,
    ClimbingActivity,
    ClimbingPayload,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft, StoredDraft
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    Venue,
    VenueDetails,
)
from ai_trainer.web.draft_gym import DraftGymView
from ai_trainer.web.drafts import draft_card
from ai_trainer.web.templating import build_templates
from tests.activity_support import STORES
from tests.chat_support import (
    FixedClock,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedSafetyScreen,
)

type Factory = Callable[[], AsyncSession]

_START = datetime(2026, 10, 2, 9, 0, tzinfo=UTC)
_MURALL_DETAILS = VenueDetails(
    name="Murall",
    disciplines=(Discipline.BOULDER, Discipline.LEAD),
    boulder_grading=NumbersGrading(min=1, max=9),
)
_COLOURS_DETAILS = VenueDetails(
    name="Makak",
    disciplines=(Discipline.BOULDER,),
    boulder_grading=ColoursGrading(colours=("blue", "red")),
)


class _GymClimber:
    def __init__(
        self,
        factory: Factory,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
    ) -> None:
        self.factory = factory
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.message_id = message_id
        self.clock = FixedClock()
        self.chat = SqlAlchemyChatRepository(factory)
        self.conversations = SqlAlchemyConversationRepository(
            factory, clock=self.clock, retention_days=14
        )
        self.clarifications = SqlAlchemyClarificationRepository(factory)
        self.sessions = SqlAlchemyTrainingSessionRepository(factory, stores=STORES)
        self.drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
        self.venues = SqlAlchemyVenueRepository(factory)
        self.gyms = MyGyms(self.venues, self.clock)
        self.sports = default_sport_registry()

    @classmethod
    async def create(cls, factory: Factory, sub: str) -> _GymClimber:
        user = await SqlAlchemyUsersRepository(factory).create(
            NewUser(
                sub=sub,
                email=f"{sub}@example.com",
                name=None,
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        conversation = await SqlAlchemyConversationRepository(
            factory, clock=FixedClock(), retention_days=14
        ).create(user.id, "Climbing", _START)
        message = await SqlAlchemyChatRepository(factory).add(
            user.id, conversation.id, ChatRole.USER, "one 6 boulder", _START
        )
        return cls(factory, user.id, conversation.id, message.id)

    async def add_gym(self, details: VenueDetails) -> Venue:
        return await self.venues.add(self.user_id, details, when=_START)

    async def draft(
        self,
        payload: ClimbingPayload,
        *,
        extends: UUID | None = None,
        athlete_venue_id: UUID | None = None,
        asks: Clarification | None = None,
        created_at: datetime = _START,
    ) -> StoredDraft:
        return await self.drafts.add(
            self.user_id,
            self.conversation_id,
            self.message_id,
            "climbing",
            SessionDraft(
                occurred_on=date(2026, 10, 2),
                date_source="assumed_today",
                timezone="Europe/Warsaw",
                payload=payload.model_dump(mode="json"),
            ),
            payload_version=CLIMBING_PAYLOAD_VERSION,
            created_at=created_at,
            extends_session_id=extends,
            athlete_venue_id=athlete_venue_id,
            asks=asks,
        )

    async def session_payload(self, session_id: UUID) -> ClimbingPayload:
        async with self.factory() as db:
            row = await db.execute(
                select(TrainingSessionOrm.payload).where(
                    TrainingSessionOrm.id == session_id,
                    TrainingSessionOrm.user_id == self.user_id,
                )
            )
            return ClimbingPayload.model_validate(row.scalar_one())


def _boulder_payload(grade: str, *, venue: Venue | None = None) -> ClimbingPayload:
    return ClimbingPayload(
        activities=[
            ClimbingActivity(
                kind="boulder", count=1, grade=normalize_grade(grade, "boulder", venue=venue)
            )
        ]
    )


def _mixed_payload() -> ClimbingPayload:
    return ClimbingPayload(
        activities=[
            ClimbingActivity(kind="boulder", count=1, grade=normalize_grade("6", "boulder")),
            ClimbingActivity(kind="boulder", count=1, grade=normalize_grade("6A", "boulder")),
        ]
    )


async def test_draft_and_logged_rows_show_grade_with_gym_name(
    db_session_factory: Factory,
) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-display")
    murall = await ada.add_gym(_MURALL_DETAILS)
    templates = build_templates()

    gym_draft = await ada.draft(_boulder_payload("6", venue=murall), athlete_venue_id=murall.id)
    font_draft = await ada.draft(_boulder_payload("6A", venue=murall), athlete_venue_id=murall.id)
    no_gym_draft = await ada.draft(_boulder_payload("6", venue=murall))

    gym_view = DraftGymView(gyms=(murall,), current=murall, outdoors=False)
    no_gym_view = DraftGymView(gyms=(murall,), current=None, outdoors=False)

    gym_card = draft_card(gym_draft, sports=ada.sports, today=date(2026, 10, 2), gym=gym_view)
    font_card = draft_card(font_draft, sports=ada.sports, today=date(2026, 10, 2), gym=gym_view)
    gone_card = draft_card(
        no_gym_draft, sports=ada.sports, today=date(2026, 10, 2), gym=no_gym_view
    )
    assert gym_card is not None
    assert font_card is not None
    assert gone_card is not None

    draft_html = templates.env.get_template("partials/chat/draft_climbing.html").render(
        card=gym_card, draft=gym_draft
    )
    logged_html = templates.env.get_template("partials/chat/logged_climbing.html").render(
        card=gym_card, draft=gym_draft
    )
    confirmed_html = templates.env.get_template("partials/chat/draft_confirmed.html").render(
        card=gym_card, draft=gym_draft
    )
    font_draft_html = templates.env.get_template("partials/chat/draft_climbing.html").render(
        card=font_card, draft=font_draft
    )
    font_logged_html = templates.env.get_template("partials/chat/logged_climbing.html").render(
        card=font_card, draft=font_draft
    )
    gone_draft_html = templates.env.get_template("partials/chat/draft_climbing.html").render(
        card=gone_card, draft=no_gym_draft
    )
    gone_logged_html = templates.env.get_template("partials/chat/logged_climbing.html").render(
        card=gone_card, draft=no_gym_draft
    )

    assert "6 (Murall)" in draft_html
    assert "6 (Murall)" in logged_html
    assert "Logged 1 \u00d7 6 (Murall) to " in confirmed_html
    assert "at Murall" not in confirmed_html
    assert "6A" in font_draft_html
    assert "(Murall)" not in font_draft_html
    assert "6A" in font_logged_html
    assert "(Murall)" not in font_logged_html
    assert "1 \u00d7 6</span>" in gone_draft_html
    assert "(Murall)" not in gone_draft_html
    assert gone_logged_html.strip() == "1 \u00d7 6"


async def test_reply_joining_murall_session_reads_bare_number_as_gym_grade(
    db_session_factory: Factory,
) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-reply-join")
    murall = await ada.add_gym(_MURALL_DETAILS)
    morning_draft = await ada.draft(
        _boulder_payload("6A", venue=murall), athlete_venue_id=murall.id
    )
    await ada.drafts.confirm(ada.user_id, morning_draft.id, confirmed_at=_START)

    follow_up = await ada.chat.add(
        ada.user_id,
        ada.conversation_id,
        ChatRole.USER,
        "and one 6",
        _START + timedelta(minutes=10),
    )
    services = ReplyServices(
        chat=ada.chat,
        conversations=ada.conversations,
        drafts=ada.drafts,
        clarifications=ada.clarifications,
        sessions=ada.sessions,
        sports=ada.sports,
        profile=InMemoryProfile(),
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        clock=ada.clock,
        history_turns=10,
        merge_window=timedelta(minutes=30),
        max_clarification_options=4,
        recent_sessions=5,
        gyms=ada.gyms,
    )
    answer = Answer(
        text="Added one 6 boulder.",
        template=TemplateRef(id="climbing.extract", version=1),
        sports=("climbing",),
        draft=(
            "climbing",
            SessionDraft(
                occurred_on=date(2026, 10, 2),
                date_source="assumed_today",
                timezone="Europe/Warsaw",
                payload=_boulder_payload("6").model_dump(mode="json"),
            ),
            CLIMBING_PAYLOAD_VERSION,
        ),
    )

    done = await save(ada.user_id, follow_up, [answer], services)

    assert len(done.drafts) == 1
    saved_draft = done.drafts[0]
    assert saved_draft.athlete_venue_id == murall.id
    grade = ClimbingPayload.model_validate(saved_draft.draft.payload).activities[0].grade
    assert grade is not None
    assert (grade.original, grade.scale, grade.french, grade.ordinal) == ("6", "gym", None, None)


async def test_settle_same_session_inherits_gym_and_rereads_grades(
    db_session_factory: Factory,
) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-settle-same")
    murall = await ada.add_gym(_MURALL_DETAILS)
    morning_draft = await ada.draft(
        _boulder_payload("6A", venue=murall), athlete_venue_id=murall.id
    )
    confirmed = await ada.drafts.confirm(ada.user_id, morning_draft.id, confirmed_at=_START)
    assert confirmed.session_id is not None

    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(ChoiceOption(id=str(confirmed.session_id), copy_key=SAME_SESSION_ADD_COPY_KEY),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    draft = await ada.draft(_boulder_payload("6"), asks=asks)
    [question] = await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)

    settled = await ada.drafts.settle_session(
        ada.user_id,
        draft.id,
        question.id,
        str(confirmed.session_id),
        extends_session_id=confirmed.session_id,
        answered_at=_START + timedelta(minutes=5),
    )

    assert settled.athlete_venue_id == murall.id
    grade = ClimbingPayload.model_validate(settled.draft.payload).activities[0].grade
    assert grade is not None
    assert (grade.original, grade.scale, grade.french, grade.ordinal) == ("6", "gym", None, None)


async def test_set_gym_rereads_draft_grades_and_outdoors_clears_gym_scale(
    db_session_factory: Factory,
) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-set-gym")
    murall = await ada.add_gym(_MURALL_DETAILS)
    makak = await ada.add_gym(_COLOURS_DETAILS)
    draft = await ada.draft(_mixed_payload())

    at_murall = await ada.drafts.set_gym(ada.user_id, draft.id, murall.id, outdoors=False)
    murall_grades = [
        a.grade for a in ClimbingPayload.model_validate(at_murall.draft.payload).activities
    ]
    assert murall_grades[0] is not None
    assert murall_grades[0].scale == "gym"
    assert murall_grades[0].french is None
    assert murall_grades[0].ordinal is None
    assert murall_grades[1] is not None
    assert murall_grades[1].scale == "font"
    assert at_murall.payload_version == CLIMBING_PAYLOAD_VERSION

    at_makak = await ada.drafts.set_gym(ada.user_id, draft.id, makak.id, outdoors=False)
    makak_grades = [
        a.grade for a in ClimbingPayload.model_validate(at_makak.draft.payload).activities
    ]
    assert makak_grades[0] is not None
    assert makak_grades[0].scale is None
    assert makak_grades[1] is not None
    assert makak_grades[1].scale == "font"

    await ada.drafts.set_gym(ada.user_id, draft.id, murall.id, outdoors=False)
    outdoors = await ada.drafts.set_gym(ada.user_id, draft.id, None, outdoors=True)
    outdoors_grades = [
        a.grade for a in ClimbingPayload.model_validate(outdoors.draft.payload).activities
    ]
    assert outdoors_grades[0] is not None
    assert outdoors_grades[0].scale is None
    assert outdoors_grades[1] is not None
    assert outdoors_grades[1].scale == "font"


async def test_confirm_after_gym_removed_saves_without_scale_while_saved_climbs_keep_theirs(
    db_session_factory: Factory,
) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-gym-removed")
    murall = await ada.add_gym(_MURALL_DETAILS)

    saved_draft = await ada.draft(_boulder_payload("6", venue=murall), athlete_venue_id=murall.id)
    saved_confirmed = await ada.drafts.confirm(ada.user_id, saved_draft.id, confirmed_at=_START)
    assert saved_confirmed.session_id is not None

    pending_draft = await ada.draft(_boulder_payload("6", venue=murall), athlete_venue_id=murall.id)

    await ada.venues.remove(ada.user_id, murall.id)

    confirmed = await ada.drafts.confirm(
        ada.user_id, pending_draft.id, confirmed_at=_START + timedelta(minutes=1)
    )
    assert confirmed.session_id is not None

    saved_grade = (await ada.session_payload(saved_confirmed.session_id)).activities[0].grade
    pending_grade = (await ada.session_payload(confirmed.session_id)).activities[0].grade
    assert saved_grade is not None
    assert saved_grade.scale == "gym"
    assert pending_grade is not None
    assert pending_grade.scale is None


async def test_edit_draft_rereads_grades_for_draft_gym(db_session_factory: Factory) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-edit-draft")
    murall = await ada.add_gym(_MURALL_DETAILS)
    draft = await ada.draft(_boulder_payload("6A"), athlete_venue_id=murall.id)

    edited = await edit_draft(
        ada.user_id,
        draft.id,
        {"activities": [{"count": "1", "grade": "6"}]},
        drafts=ada.drafts,
        sports=ada.sports,
        gyms=ada.gyms,
    )

    grade = ClimbingPayload.model_validate(edited.draft.payload).activities[0].grade
    assert grade is not None
    assert (grade.original, grade.scale, grade.french, grade.ordinal) == ("6", "gym", None, None)


async def test_store_draft_joining_murall_session_reads_bare_number_as_gym_grade(
    db_session_factory: Factory,
) -> None:
    ada = await _GymClimber.create(db_session_factory, "grade-store-draft-join")
    murall = await ada.add_gym(_MURALL_DETAILS)
    morning_draft = await ada.draft(
        _boulder_payload("6A", venue=murall), athlete_venue_id=murall.id
    )
    await ada.drafts.confirm(ada.user_id, morning_draft.id, confirmed_at=_START)

    follow_up = await ada.chat.add(
        ada.user_id,
        ada.conversation_id,
        ChatRole.USER,
        "and one 6",
        _START + timedelta(minutes=10),
    )
    services = ReplyServices(
        chat=ada.chat,
        conversations=ada.conversations,
        drafts=ada.drafts,
        clarifications=ada.clarifications,
        sessions=ada.sessions,
        sports=ada.sports,
        profile=InMemoryProfile(),
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        clock=ada.clock,
        history_turns=10,
        merge_window=timedelta(minutes=30),
        max_clarification_options=4,
        recent_sessions=5,
        gyms=ada.gyms,
    )
    draft = SessionDraft(
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=_boulder_payload("6").model_dump(mode="json"),
    )

    stored, _ = await store_draft(
        ada.user_id,
        follow_up,
        sport_id="climbing",
        draft=draft,
        payload_version=CLIMBING_PAYLOAD_VERSION,
        template=TemplateRef(id="climbing.extract", version=1),
        services=services,
    )

    assert stored.athlete_venue_id == murall.id
    grade = ClimbingPayload.model_validate(stored.draft.payload).activities[0].grade
    assert grade is not None
    assert (grade.original, grade.scale, grade.french, grade.ordinal) == ("6", "gym", None, None)


# AC 2 (#980)
async def test_settle_session_new_session_sets_venue_and_rereads_grade(
    db_session_factory: Factory,
) -> None:
    from ai_trainer.application.venue_settling import ClimbingVenueSettler

    ada = await _GymClimber.create(db_session_factory, "only-gym-settle-new")
    murall = await ada.add_gym(_MURALL_DETAILS)
    morning = await ada.draft(_boulder_payload("6A", venue=murall), athlete_venue_id=murall.id)
    confirmed = await ada.drafts.confirm(ada.user_id, morning.id, confirmed_at=_START)
    assert confirmed.session_id is not None

    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(
            ChoiceOption(id=str(confirmed.session_id), copy_key=SAME_SESSION_ADD_COPY_KEY),
            ChoiceOption(id="new", copy_key="same_session_new"),
        ),
        allow_free_text=False,
        pending=LOG_KIND,
    )
    draft = await ada.draft(_boulder_payload("6"), asks=asks)
    [question] = await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
    settler = ClimbingVenueSettler(ada.gyms)

    settled = await ada.drafts.settle_session(
        ada.user_id,
        draft.id,
        question.id,
        "new",
        extends_session_id=None,
        pick_only_gym=settler.pick_only_gym,
        answered_at=_START + timedelta(minutes=5),
    )

    assert settled.extends is None
    assert settled.athlete_venue_id == murall.id
    grade = ClimbingPayload.model_validate(settled.draft.payload).activities[0].grade
    assert grade is not None
    assert (grade.original, grade.scale, grade.french, grade.ordinal) == ("6", "gym", None, None)


# AC 5 (#980)
async def test_settle_session_ignores_other_users_venue(
    db_session_factory: Factory,
) -> None:
    from ai_trainer.application.venue_settling import ClimbingVenueSettler

    ada = await _GymClimber.create(db_session_factory, "only-gym-settle-ada")
    ben = await _GymClimber.create(db_session_factory, "only-gym-settle-ben")
    await ben.add_gym(_MURALL_DETAILS)
    morning = await ada.draft(_boulder_payload("6A"))
    confirmed = await ada.drafts.confirm(ada.user_id, morning.id, confirmed_at=_START)
    assert confirmed.session_id is not None

    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(ChoiceOption(id="new", copy_key="same_session_new"),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    draft = await ada.draft(_boulder_payload("6"), asks=asks)
    [question] = await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
    settler = ClimbingVenueSettler(ada.gyms)

    settled = await ada.drafts.settle_session(
        ada.user_id,
        draft.id,
        question.id,
        "new",
        extends_session_id=None,
        pick_only_gym=settler.pick_only_gym,
        answered_at=_START + timedelta(minutes=5),
    )

    assert settled.athlete_venue_id is None
    grade = ClimbingPayload.model_validate(settled.draft.payload).activities[0].grade
    assert grade is not None
    assert grade.scale is None


async def test_settle_session_ignores_venue_when_joining_or_already_set_or_missing(
    db_session_factory: Factory,
) -> None:
    from ai_trainer.application.venue_settling import ClimbingVenueSettler

    ada = await _GymClimber.create(db_session_factory, "only-gym-settle-edges")
    murall = await ada.add_gym(_MURALL_DETAILS)
    makak = await ada.add_gym(_COLOURS_DETAILS)
    morning = await ada.draft(_boulder_payload("6A"))
    confirmed = await ada.drafts.confirm(ada.user_id, morning.id, confirmed_at=_START)
    assert confirmed.session_id is not None
    settler = ClimbingVenueSettler(ada.gyms)

    # Joining a session with no gym ignores pick_only_gym.
    join_asks = Clarification(
        question="Same session?",
        options=(ChoiceOption(id=str(confirmed.session_id), copy_key=SAME_SESSION_ADD_COPY_KEY),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    join_draft = await ada.draft(_boulder_payload("6"), asks=join_asks)
    join_q = next(
        q
        for q in await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
        if q.draft_id == join_draft.id
    )
    joined = await ada.drafts.settle_session(
        ada.user_id,
        join_draft.id,
        join_q.id,
        str(confirmed.session_id),
        extends_session_id=confirmed.session_id,
        pick_only_gym=lambda _draft, _venues: murall,
        answered_at=_START + timedelta(minutes=5),
    )
    assert joined.extends is not None
    assert joined.athlete_venue_id is None

    # Draft already at Makak keeps Makak.
    new_asks = Clarification(
        question="Same session?",
        options=(ChoiceOption(id="new", copy_key="same_session_new"),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    at_makak = await ada.draft(_boulder_payload("6"), athlete_venue_id=makak.id, asks=new_asks)
    makak_q = next(
        q
        for q in await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
        if q.draft_id == at_makak.id
    )
    kept = await ada.drafts.settle_session(
        ada.user_id,
        at_makak.id,
        makak_q.id,
        "new",
        extends_session_id=None,
        pick_only_gym=lambda _draft, _venues: murall,
        answered_at=_START + timedelta(minutes=5),
    )
    assert kept.athlete_venue_id == makak.id

    # Two matching bouldering gyms: picker evaluated under lock returns None.
    two_gyms_draft = await ada.draft(_boulder_payload("6"), asks=new_asks)
    two_gyms_q = next(
        q
        for q in await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
        if q.draft_id == two_gyms_draft.id
    )
    settled_two = await ada.drafts.settle_session(
        ada.user_id,
        two_gyms_draft.id,
        two_gyms_q.id,
        "new",
        extends_session_id=None,
        pick_only_gym=settler.pick_only_gym,
        answered_at=_START + timedelta(minutes=5),
    )
    assert settled_two.athlete_venue_id is None

    # Locked draft edited to a Font grade: picker evaluated under lock returns None.
    font_draft = await ada.draft(_boulder_payload("6A"), asks=new_asks)
    font_q = next(
        q
        for q in await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
        if q.draft_id == font_draft.id
    )
    settled_font = await ada.drafts.settle_session(
        ada.user_id,
        font_draft.id,
        font_q.id,
        "new",
        extends_session_id=None,
        pick_only_gym=settler.pick_only_gym,
        answered_at=_START + timedelta(minutes=5),
    )
    assert settled_font.athlete_venue_id is None

    # Outdoors draft ignores pick_only_gym under lock.
    outdoors_draft = await ada.draft(_boulder_payload("6"), asks=new_asks)
    await ada.drafts.update(
        ada.user_id,
        outdoors_draft.id,
        outdoors_draft.draft.model_copy(update={"outdoors": True}),
        payload_version=outdoors_draft.payload_version,
    )
    outdoors_q = next(
        q
        for q in await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
        if q.draft_id == outdoors_draft.id
    )
    settled_outdoors = await ada.drafts.settle_session(
        ada.user_id,
        outdoors_draft.id,
        outdoors_q.id,
        "new",
        extends_session_id=None,
        pick_only_gym=lambda _draft, _venues: murall,
        answered_at=_START + timedelta(minutes=5),
    )
    assert settled_outdoors.athlete_venue_id is None
    assert settled_outdoors.draft.outdoors is True

    # Draft with pending new_gym_name keeps it and ignores pick_only_gym under lock.
    new_gym_draft = await ada.draft(_boulder_payload("6"), asks=new_asks)
    await ada.drafts.update(
        ada.user_id,
        new_gym_draft.id,
        new_gym_draft.draft.model_copy(update={"new_gym_name": "Bloc"}),
        payload_version=new_gym_draft.payload_version,
    )
    new_gym_q = next(
        q
        for q in await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
        if q.draft_id == new_gym_draft.id
    )
    settled_new_gym = await ada.drafts.settle_session(
        ada.user_id,
        new_gym_draft.id,
        new_gym_q.id,
        "new",
        extends_session_id=None,
        pick_only_gym=lambda _draft, _venues: murall,
        answered_at=_START + timedelta(minutes=5),
    )
    assert settled_new_gym.athlete_venue_id is None
    assert settled_new_gym.draft.new_gym_name == "Bloc"
