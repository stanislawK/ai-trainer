"""A small gym plan for the plan tests (ADR-0043, #1077)."""

from datetime import date, timedelta

from ai_trainer.domain.plans import PlanPhase, PlanProposal, ProposedSession

START = date(2027, 1, 4)


def proposal(title: str = "First 4 weeks") -> PlanProposal:
    return PlanProposal(
        title=title,
        goal_text="Get stronger",
        weeks_count=4,
        start_date=START,
        assumptions=("One day a week",),
        why_summary="One full-body day.",
        phases=(
            PlanPhase(name="Learn", start_week=1, end_week=2, focus_summary="Technique"),
            PlanPhase(name="Build", start_week=3, end_week=4, focus_summary="More weight"),
        ),
        sessions=tuple(
            ProposedSession(
                week_number=week,
                scheduled_date=START + timedelta(weeks=week - 1),
                title=f"Full body {week}",
                duration_min=45,
                effort_label="Easy",
                why_line="Practise the lifts.",
                workout={"steps": [{"name": "Squat", "sets": 3}]},
                citations=({"source": "s1"},),
            )
            for week in range(1, 5)
        ),
    )
