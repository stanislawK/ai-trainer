"""Creating a plan from as little as the athlete has to say (ADR-0043, PRD 0019 B11, B57, B60,
#1081), on real PostgreSQL with the model ports faked."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import JsonValue, ValidationError

from ai_trainer.application.plan_creation import PlanStep
from ai_trainer.application.plan_generation import PlansNotSupportedError
from ai_trainer.domain.clarification import PlanPurpose, UnknownOptionError
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.plan_inputs import PlanAssumptionKey, PlanInputs
from ai_trainer.domain.plan_scheduler import ScheduleDateError
from ai_trainer.domain.plans import (
    PlanAssumptionsNotConfirmedError,
    PlanBase,
    PlanDraftNotFoundError,
    PlanDraftOutdatedError,
    PlanDraftResolvedError,
)
from ai_trainer.domain.sport_profile import SportProfile
from tests.plan_creation_support import (
    COMPLETE,
    MONDAY,
    TODAY,
    Factory,
    World,
    failure,
    preview,
    question,
    refusal,
)
from tests.plan_support import proposal, sports_without_cycling_plans

_GOAL = Goal(text="Squat my bodyweight", sport_id="gym")
_ASSUMED: tuple[PlanAssumptionKey, ...] = ("equipment", "weeks", "start_date")


@pytest.fixture
async def ada(db_session_factory: Factory) -> World:
    return await World.create(db_session_factory)


def _assumed(step: PlanStep) -> dict[str, str | None]:
    return {assumption.key: assumption.value for assumption in preview(step).assumptions}


# AC 1: a complete profile goes straight to a preview, with nothing asked again.
async def test_complete_profile_goes_straight_to_a_preview_without_questions(ada: World) -> None:
    await ada.has(COMPLETE, _GOAL, limits="sore left knee")

    shown = preview(await ada.flow.start(ada.user, "gym"))

    [brief] = ada.writer.briefs
    assert (brief.goal_text, brief.level, brief.limits) == (
        "Squat my bodyweight",
        "beginner",
        "sore left knee",
    )
    assert (brief.sessions_per_week, brief.session_minutes, brief.weeks_count) == (2, 60, 8)
    assert (shown.draft.kind, shown.draft.status, shown.replaces) == ("create", "pending", None)
    assert shown.draft.proposal.start_date == MONDAY
    assert _assumed(shown) == {"equipment": None, "weeks": "8", "start_date": "2027-01-04"}
    assert await ada.plans.get_draft(ada.user.id, shown.draft.id) == shown.draft
    assert await ada.plans.active_plan(ada.user.id, "gym") is None
    assert ada.reader.reads == []


# AC 2: one card at a time, for what is missing only, each with a default.
async def test_empty_and_partial_profiles_ask_only_missing_inputs_one_card_at_a_time_with_defaults(
    ada: World,
) -> None:
    before = await ada.plan_rows()
    step = await ada.flow.start(ada.user, "gym")
    asked: list[tuple[str, str]] = []
    while len(asked) < 4:
        card = question(step)
        offered = [option.id for option in card.clarification.options]
        assert card.default_option_id in offered
        assert 2 <= len(offered) <= 5
        assert card.clarification.question
        assert card.clarification.context == card.inputs.model_dump(mode="json")
        assert await ada.plan_rows() == before
        asked.append((card.purpose, card.default_option_id))
        step = await ada.flow.answer(ada.user, card.inputs, card.purpose, card.default_option_id)

    assert asked == [
        ("plan_goal", "get_stronger"),
        ("plan_level", "new"),
        ("plan_sessions", "2"),
        ("plan_minutes", "45"),
    ]
    assert preview(step).draft.proposal.goal_text == "Get stronger"
    [brief] = ada.writer.briefs
    assert (brief.level, brief.sessions_per_week, brief.session_minutes) == ("New to this", 2, 45)

    await ada.has(SportProfile(level="beginner", sessions_per_week=3), _GOAL, limits="none")
    partial = question(await ada.flow.start(ada.user, "gym"))
    assert partial.purpose == "plan_minutes"
    done = await ada.flow.answer(ada.user, partial.inputs, "plan_minutes", "90")
    assert preview(done).draft.proposal.sessions[0].duration_min == 90


# AC 3: unknown limits are told to the generator, flagged, and stop a confirm until dealt with.
async def test_missing_limits_reach_the_generator_as_unknown_and_block_confirm_until_acknowledged_or_edited(  # noqa: E501 -- the name is the acceptance criterion
    ada: World,
) -> None:
    await ada.has(COMPLETE, _GOAL)
    shown = preview(await ada.flow.start(ada.user, "gym"))
    assert ada.writer.briefs[0].limits == "unknown"
    assert _assumed(shown) == {
        "limits": None,
        "equipment": None,
        "weeks": "8",
        "start_date": "2027-01-04",
    }

    for accepted in ((), _ASSUMED):
        with pytest.raises(PlanAssumptionsNotConfirmedError):
            await ada.flow.confirm(ada.user, shown.draft.id, accepted)
    assert await ada.plans.active_plan(ada.user.id, "gym") is None

    # Edited: a new draft, made with the limit, which has nothing unknown to accept.
    edited = preview(await ada.flow.revise(ada.user, shown.draft.id, {"limits": "bad back"}))
    assert ada.writer.briefs[1].limits == "bad back"
    assert "limits" not in _assumed(edited)
    assert (await ada.plans.get_draft(ada.user.id, shown.draft.id)).status == "discarded"

    # Acknowledged: the draft with unknown limits is confirmed once they are named.
    unknown = preview(await ada.flow.revise(ada.user, edited.draft.id, {"limits": None}))
    plan = await ada.flow.confirm(ada.user, unknown.draft.id, ("limits", *_ASSUMED))
    assert await ada.plans.active_plan(ada.user.id, "gym") == plan


# AC 4: a failure gives every input back, and the retry asks the generator for the same plan.
@pytest.mark.parametrize("code", ["daily_cap_reached", "provider_credit_exhausted"])
async def test_cap_and_402_return_every_input_and_a_retry_makes_the_same_request(
    ada: World, code: str
) -> None:
    ada.reader.found = {
        OnboardingStep.ABOUT_YOU: {"limits": "left knee hurts"},
        OnboardingStep.GOALS: {"goals": [{"text": "Run upstairs", "target_date": "2027-03-01"}]},
        OnboardingStep.SCHEDULE: {"sessions_per_week": 3, "session_minutes": 30},
    }
    if code == "daily_cap_reached":
        ada.spend.spent = Decimal("0.50")
    else:
        ada.writer.failures = [refusal(credit_exhausted=True)]
    before = await ada.plan_rows()
    card = question(await ada.flow.start(ada.user, "gym", text="A 6-week plan, my knee hurts"))

    failed = failure(await ada.flow.answer(ada.user, card.inputs, card.purpose, "sometimes"))

    assert failed.code == code
    assert failed.scope == ("app" if code == "daily_cap_reached" else None)
    assert failed.inputs.model_dump(exclude_defaults=True) == {
        "sport_id": "gym",
        "goal_text": "Run upstairs",
        "goal_target_date": date(2027, 3, 1),
        "level": "Training now and then",
        "limits": "left knee hurts",
        "sessions_per_week": 3,
        "session_minutes": 30,
        "weeks_count": 6,
    }
    assert await ada.plan_rows() == before

    ada.spend.spent = Decimal(0)
    reads = len(ada.reader.reads)
    shown = preview(await ada.flow.start(ada.user, "gym", inputs=failed.inputs))

    assert shown.draft.proposal.inputs == failed.inputs
    assert len(ada.reader.reads) == reads
    sent = ada.writer.briefs[-1]
    assert (sent.goal_text, sent.level, sent.limits) == (
        "Run upstairs",
        "Training now and then",
        "left knee hurts",
    )
    assert (sent.weeks_count, sent.sessions_per_week, sent.session_minutes) == (6, 3, 30)
    if code == "provider_credit_exhausted":
        assert ada.writer.briefs[0] == sent


async def test_a_replacement_names_the_active_plan_and_keeps_past_logs(ada: World) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    await ada.trained(1, 3)
    first = preview(await ada.flow.start(ada.user, "gym"))
    old = await ada.flow.confirm(ada.user, first.draft.id, _ASSUMED)
    logs = await ada.log_rows()

    shown = preview(await ada.flow.start(ada.user, "gym"))

    assert shown.replaces is not None
    assert (shown.replaces.id, shown.replaces.title) == (old.id, old.title)
    assert shown.draft.kind == "replace"
    assert shown.draft.base == PlanBase(plan_id=old.id, version=1)
    assert await ada.plans.active_plan(ada.user.id, "gym") == old

    new = await ada.flow.confirm(ada.user, shown.draft.id, _ASSUMED)
    assert await ada.plans.active_plan(ada.user.id, "gym") == new
    assert [plan.status for plan in await ada.plans.history(ada.user.id, old.id)] == ["archived"]
    assert await ada.log_rows() == logs


async def test_a_failed_revise_keeps_the_old_draft_and_the_edit(ada: World) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    shown = preview(await ada.flow.start(ada.user, "gym"))
    ada.writer.failures = [refusal(credit_exhausted=False)]

    failed = failure(await ada.flow.revise(ada.user, shown.draft.id, {"equipment": "dumbbells"}))

    assert (failed.code, failed.scope) == ("temporary_error", None)
    assert failed.inputs.equipment == "dumbbells"
    assert await ada.plans.get_draft(ada.user.id, shown.draft.id) == shown.draft


async def test_an_edit_the_plan_cannot_take_changes_nothing(ada: World) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    shown = preview(await ada.flow.start(ada.user, "gym"))
    before = await ada.plan_rows()

    with pytest.raises(ValidationError):
        await ada.flow.revise(ada.user, shown.draft.id, {"weeks_count": 13})
    with pytest.raises(ScheduleDateError):
        await ada.flow.revise(ada.user, shown.draft.id, {"start_date": TODAY - timedelta(days=1)})

    assert await ada.plan_rows() == before


async def test_another_athletes_draft_is_not_found(ada: World, db_session_factory: Factory) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    shown = preview(await ada.flow.start(ada.user, "gym"))
    bob = await World.create(db_session_factory)

    with pytest.raises(PlanDraftNotFoundError):
        await bob.flow.revise(bob.user, shown.draft.id, {"limits": "none"})
    with pytest.raises(PlanDraftNotFoundError):
        await bob.flow.confirm(bob.user, shown.draft.id, _ASSUMED)

    assert bob.writer.briefs == []
    assert await ada.plans.get_draft(ada.user.id, shown.draft.id) == shown.draft


async def test_a_resolved_outdated_or_foreign_kind_of_draft_is_refused(ada: World) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    shown = preview(await ada.flow.start(ada.user, "gym"))
    await ada.plans.discard_draft(ada.user.id, shown.draft.id)
    with pytest.raises(PlanDraftResolvedError):
        await ada.flow.revise(ada.user, shown.draft.id, {"limits": "none"})
    with pytest.raises(PlanDraftResolvedError):
        await ada.flow.confirm(ada.user, shown.draft.id, _ASSUMED)
    assert len(ada.writer.briefs) == 1

    # A draft this flow didn't make has no inputs to edit or assumptions to confirm.
    other = shown.draft.model_copy(update={"proposal": proposal()})
    made = await ada.plans.save_draft(ada.user.id, other, when=ada.clock.now())
    with pytest.raises(PlanDraftNotFoundError):
        await ada.flow.confirm(ada.user, made.id, ())

    late = preview(await ada.flow.start(ada.user, "gym"))
    ada.clock.time += timedelta(days=4)
    with pytest.raises(PlanDraftOutdatedError):
        await ada.flow.confirm(ada.user, late.draft.id, _ASSUMED)
    again = preview(await ada.flow.revise(ada.user, late.draft.id, {}))
    assert again.draft.proposal.start_date == MONDAY + timedelta(weeks=1)


async def test_text_wins_over_the_profile_which_stays_as_it_was(ada: World) -> None:
    await ada.has(
        SportProfile(
            level="beginner", sessions_per_week=4, session_minutes=60, preferred_days=(0, 2)
        ),
        _GOAL,
        limits="asthma",
    )
    ada.reader.found = {
        OnboardingStep.ABOUT_YOU: {"limits": "left knee hurts"},
        OnboardingStep.GOALS: {"goals": [{"text": "Build muscle"}]},
        OnboardingStep.LEVEL: {"level": "two years in"},
        OnboardingStep.SCHEDULE: {"preferred_days": [1, 3, 5]},
    }
    before = await ada.profile_rows()

    shown = preview(await ada.flow.start(ada.user, "gym", text="Tue, Thu and Sat, for muscle"))

    [brief] = ada.writer.briefs
    assert (brief.goal_text, brief.level, brief.limits) == (
        "Build muscle",
        "two years in",
        "asthma, left knee hurts",
    )
    # Three days named: three sessions, not the profile's four.
    assert (brief.sessions_per_week, brief.session_minutes) == (3, 60)
    assert {s.scheduled_date.weekday() for s in shown.draft.proposal.sessions} == {1, 3, 5}
    assert await ada.profile_rows() == before


async def test_a_text_that_was_not_read_is_kept_flagged_and_read_again_on_a_retry(
    ada: World,
) -> None:
    await ada.has(COMPLETE, _GOAL, limits="asthma")
    ada.reader.found = {OnboardingStep.ABOUT_YOU: None}
    ada.writer.failures = [refusal(credit_exhausted=False)]
    failed = failure(await ada.flow.start(ada.user, "gym", text="My knee hurts"))
    assert failed.inputs.unread == {OnboardingStep.ABOUT_YOU: "My knee hurts"}

    # Still not read: the profile's limits may not be all of them, so they are flagged.
    flagged = preview(await ada.flow.start(ada.user, "gym", inputs=failed.inputs))
    assert _assumed(flagged)["limits"] == "asthma"

    ada.reader.found = {OnboardingStep.ABOUT_YOU: {"limits": "knee hurts"}}
    ada.reader.reads.clear()
    shown = preview(await ada.flow.start(ada.user, "gym", inputs=failed.inputs))
    assert ada.reader.reads == [(OnboardingStep.ABOUT_YOU, "My knee hurts")]
    assert ada.writer.briefs[-1].limits == "asthma, knee hurts"
    assert "limits" not in _assumed(shown)


async def test_an_unread_text_never_lets_the_generator_hear_that_there_are_no_limits(
    ada: World,
) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    ada.reader.found = {OnboardingStep.ABOUT_YOU: None}

    shown = preview(await ada.flow.start(ada.user, "gym", text="Gym plan, my knee hurts"))

    assert ada.writer.briefs[-1].limits == "unknown"
    assert _assumed(shown)["limits"] is None

    await ada.has(COMPLETE, _GOAL, limits="asthma")
    shown = preview(await ada.flow.start(ada.user, "gym", text="Gym plan, my knee hurts"))

    assert ada.writer.briefs[-1].limits == "asthma, unknown"
    assert _assumed(shown)["limits"] == "asthma"


async def test_a_tap_or_an_edit_reads_an_unread_text_again_and_the_athlete_wins(
    ada: World,
) -> None:
    await ada.has(SportProfile(level="beginner"), _GOAL, limits="none")
    said = "3x a week for 90 min on Tue and Thu, my knee hurts"
    ada.reader.found = {OnboardingStep.SCHEDULE: None, OnboardingStep.ABOUT_YOU: None}
    card = question(await ada.flow.start(ada.user, "gym", text=said))
    assert card.purpose == "plan_sessions"

    ada.reader.found[OnboardingStep.SCHEDULE] = {
        "sessions_per_week": 3,
        "session_minutes": 90,
        "preferred_days": [1, 3],
    }
    shown = preview(await ada.flow.answer(ada.user, card.inputs, card.purpose, "2"))

    sent = ada.writer.briefs[-1]
    assert (sent.sessions_per_week, sent.session_minutes) == (2, 90)
    assert _assumed(shown)["limits"] is None

    ada.reader.found[OnboardingStep.ABOUT_YOU] = {"limits": "knee hurts"}
    edited = preview(await ada.flow.revise(ada.user, shown.draft.id, {"equipment": "dumbbells"}))

    assert ada.writer.briefs[-1].limits == "knee hurts"
    assert "limits" not in _assumed(edited)


async def test_an_edit_that_failed_still_replaces_the_old_draft_on_its_retry(ada: World) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    old = preview(await ada.flow.start(ada.user, "gym")).draft
    ada.writer.failures = [refusal(credit_exhausted=True)]
    failed = failure(await ada.flow.revise(ada.user, old.id, {"limits": "bad shoulder"}))
    assert (await ada.plans.get_draft(ada.user.id, old.id)).status == "pending"

    shown = preview(await ada.flow.start(ada.user, "gym", inputs=failed.inputs))

    assert (await ada.plans.get_draft(ada.user.id, old.id)).status == "discarded"
    assert shown.draft.proposal.inputs is not None
    assert shown.draft.proposal.inputs.replaces_draft_id is None


async def test_an_edit_that_needs_an_answer_replaces_the_old_draft_once_answered(
    ada: World,
) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    old = preview(await ada.flow.start(ada.user, "gym")).draft
    card = question(await ada.flow.revise(ada.user, old.id, {"session_minutes": None}))
    assert (await ada.plans.get_draft(ada.user.id, old.id)).status == "pending"

    preview(await ada.flow.answer(ada.user, card.inputs, card.purpose, "30"))

    assert (await ada.plans.get_draft(ada.user.id, old.id)).status == "discarded"


async def test_inputs_cannot_discard_another_athletes_draft(
    ada: World, db_session_factory: Factory
) -> None:
    await ada.has(COMPLETE, _GOAL, limits="none")
    hers = preview(await ada.flow.start(ada.user, "gym")).draft
    bob = await World.create(db_session_factory)
    await bob.has(COMPLETE, _GOAL, limits="none")
    inputs = hers.proposal.inputs
    assert inputs is not None

    forged = inputs.model_copy(update={"replaces_draft_id": hers.id})
    preview(await bob.flow.start(bob.user, "gym", inputs=forged))

    assert await ada.plans.get_draft(ada.user.id, hers.id) == hers


@pytest.mark.parametrize(
    ("profile", "purpose", "typed", "field", "value"),
    [
        (SportProfile(level="beginner", session_minutes=60), "plan_sessions", "3", "sessions", 3),
        (SportProfile(level="beginner", sessions_per_week=2), "plan_minutes", " 45 ", "min", 45),
        (SportProfile(sessions_per_week=2, session_minutes=60), "plan_level", "novice", "level", 0),
    ],
)
async def test_a_bare_typed_answer_to_a_card_is_taken_when_no_read_places_it(
    ada: World, profile: SportProfile, purpose: PlanPurpose, typed: str, field: str, value: int
) -> None:
    await ada.has(profile, _GOAL, limits="none")
    card = question(await ada.flow.start(ada.user, "gym"))
    assert card.purpose == purpose

    preview(
        await ada.flow.start(
            ada.user, "gym", text=typed, inputs=card.inputs, answering=card.purpose
        )
    )

    sent = ada.writer.briefs[-1]
    got = {"sessions": sent.sessions_per_week, "min": sent.session_minutes, "level": sent.level}
    assert got[field] == (value or typed)


@pytest.mark.parametrize("typed", ["0", "99", "not sure"])
async def test_a_typed_answer_that_is_no_number_in_range_asks_again(ada: World, typed: str) -> None:
    await ada.has(SportProfile(level="beginner", session_minutes=60), _GOAL, limits="none")
    card = question(await ada.flow.start(ada.user, "gym"))
    again = question(
        await ada.flow.start(
            ada.user, "gym", text=typed, inputs=card.inputs, answering=card.purpose
        )
    )
    assert again == card


async def test_a_text_about_something_else_is_not_taken_as_the_level(ada: World) -> None:
    await ada.has(SportProfile(sessions_per_week=2, session_minutes=60), _GOAL)
    card = question(await ada.flow.start(ada.user, "gym"))
    reads: list[dict[str, JsonValue] | None] = [{"limits": "knee hurts"}, None]
    for found in reads:
        ada.reader.found = {OnboardingStep.ABOUT_YOU: found}
        again = question(
            await ada.flow.start(
                ada.user, "gym", text="My knee hurts", inputs=card.inputs, answering="plan_level"
            )
        )
        assert (again.purpose, again.inputs.level) == ("plan_level", None)


async def test_typed_text_answers_a_card_and_keeps_what_was_known(ada: World) -> None:
    await ada.has(SportProfile(level="beginner", session_minutes=60), _GOAL, limits="none")
    card = question(await ada.flow.start(ada.user, "gym"))
    assert card.purpose == "plan_sessions"
    ada.reader.found = {OnboardingStep.SCHEDULE: {"sessions_per_week": 3}}

    shown = preview(await ada.flow.start(ada.user, "gym", text="three times", inputs=card.inputs))

    assert shown.draft.proposal.inputs == card.inputs.changed({"sessions_per_week": 3})


async def test_an_option_the_card_never_offered_is_refused(ada: World) -> None:
    card = question(await ada.flow.start(ada.user, "gym"))
    with pytest.raises(UnknownOptionError):
        await ada.flow.answer(ada.user, card.inputs, card.purpose, "Get stronger")


async def test_a_cycling_plan_starts_with_its_goal(ada: World) -> None:
    asked = question(await ada.flow.start(ada.user, "cycling"))

    assert (asked.purpose, asked.inputs.sport_id) == ("plan_goal", "cycling")


async def test_a_sport_without_plans_is_refused_before_anything_is_read(ada: World) -> None:
    ada = World(ada.factory, ada.user, sports_without_cycling_plans())
    with pytest.raises(PlansNotSupportedError):
        await ada.flow.start(ada.user, "cycling", text="A cycling plan")
    assert ada.reader.reads == []
    with pytest.raises(PlansNotSupportedError):
        await ada.flow.answer(ada.user, PlanInputs(sport_id="cycling"), "plan_goal", "get_fitter")


async def test_a_goal_date_that_passed_is_dropped_and_unread_texts_are_kept_together(
    ada: World,
) -> None:
    ada.reader.found = {
        OnboardingStep.GOALS: {"goals": [{"text": "Race", "target_date": "2026-12-31"}]},
        OnboardingStep.LEVEL: None,
    }
    first = question(await ada.flow.start(ada.user, "gym", text="For the race"))
    assert (first.purpose, first.inputs.goal_target_date) == ("plan_level", None)

    second = question(
        await ada.flow.start(ada.user, "gym", text="Two years in", inputs=first.inputs)
    )
    assert second.inputs.unread == {OnboardingStep.LEVEL: "For the race\nTwo years in"}


@pytest.mark.parametrize(
    ("days_ago", "level", "sessions"),
    [
        ((), "new", "2"),
        ((28,), "new", "2"),
        ((27,), "regular", "1"),
        (tuple(range(10)), "regular", "3"),
        (tuple(range(28)), "regular", "5"),
    ],
)
async def test_card_defaults_follow_the_last_28_days_in_the_sport(
    ada: World, days_ago: tuple[int, ...], level: str, sessions: str
) -> None:
    await ada.trained(*days_ago)
    await ada.trained(0, 1, 2, sport_id="climbing")
    step = await ada.flow.start(ada.user, "gym")
    defaults = {}
    for _ in range(3):
        card = question(step)
        defaults[card.purpose] = card.default_option_id
        step = await ada.flow.answer(ada.user, card.inputs, card.purpose, card.default_option_id)

    assert (defaults["plan_level"], defaults["plan_sessions"]) == (level, sessions)


async def test_climbing_offers_its_own_goals(ada: World) -> None:
    card = question(await ada.flow.start(ada.user, "climbing"))
    assert next(option.params["value"] for option in card.clarification.options) == (
        "Climb harder grades"
    )
