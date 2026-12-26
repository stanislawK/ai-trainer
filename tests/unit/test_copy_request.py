"""Unit tests for pure past-session copy request parsing (ticket #954)."""

from datetime import date

import pytest

from ai_trainer.domain.copy_request import CopySessionRequest, parse_copy_session_request

_TODAY = date(2026, 12, 26)
_YESTERDAY = date(2026, 12, 25)
_NOV_6 = date(2026, 11, 6)


def test_parse_copy_session_request_for_yesterday_like_on_6_11() -> None:
    """AC1: verbatim turn 1 from 2026-12-26-upper-body.md resolves source_date and target_date."""
    result = parse_copy_session_request(
        "For yesterday I would like to log the same session like on 6.11",
        today=_TODAY,
    )

    assert result == CopySessionRequest(
        source_date=_NOV_6,
        target_date=_YESTERDAY,
        date_source="relative",
        filter_hint=None,
    )


def test_parse_correction_followup_extracts_source_target_and_filter() -> None:
    """AC2: verbatim turn 2 with typo (`excercises`) and open clarification resolves source_date,
    inherits target_date from prior user turn, and extracts `filter_hint`."""
    result = parse_copy_session_request(
        "Not those - upper body excercises from 6th of November!",
        today=_TODAY,
        has_open_clarification=True,
        history_user_messages=("For yesterday I would like to log the same session like on 6.11",),
    )

    assert result == CopySessionRequest(
        source_date=_NOV_6,
        target_date=_YESTERDAY,
        date_source="relative",
        filter_hint="upper body",
    )


@pytest.mark.parametrize(
    ("message", "has_open", "history", "expected"),
    [
        pytest.param(
            "copy my gym session from 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="en-copy-default-today",
        ),
        pytest.param(
            "repeat the same workout as on 6 November",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="en-repeat-natural-date",
        ),
        pytest.param(
            "for 2026-12-20 copy session from 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=date(2026, 12, 20),
                date_source="stated",
                filter_hint=None,
            ),
            id="en-stated-target-date",
        ),
        pytest.param(
            "for today log the same session from 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="relative",
                filter_hint=None,
            ),
            id="en-relative-today-target",
        ),
        pytest.param(
            "log the same session as yesterday",
            False,
            (),
            CopySessionRequest(
                source_date=_YESTERDAY,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="en-source-is-yesterday",
        ),
        pytest.param(
            "Na wczoraj zaloguj taki sam trening jak 6 listopada",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_YESTERDAY,
                date_source="relative",
                filter_hint=None,
            ),
            id="pl-for-yesterday-same-workout",
        ),
        pytest.param(
            "Skopiuj sesję z 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="pl-copy-default-today",
        ),
        pytest.param(
            "Nie te - góra z 6 listopada!",
            True,
            ("Na wczoraj zaloguj taki sam trening jak 6.11",),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_YESTERDAY,
                date_source="relative",
                filter_hint="góra",
            ),
            id="pl-open-clarification-correction",
        ),
        pytest.param(
            "No, upper body from 6 November",
            True,
            ("copy session from 5.11",),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint="upper body",
            ),
            id="open-clarification-no-target-in-history-defaults-today",
        ),
        pytest.param(
            "For yesterday copy session 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_YESTERDAY,
                date_source="relative",
                filter_hint=None,
            ),
            id="bare-source-date-skips-overlapping-target-span",
        ),
        pytest.param(
            "For 31.02 copy session from 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="invalid-target-date-falls-back-to-assumed-today",
        ),
    ],
)
def test_parse_copy_session_request_en_and_pl_variants(
    message: str,
    has_open: bool,
    history: tuple[str, ...],
    expected: CopySessionRequest,
) -> None:
    assert (
        parse_copy_session_request(
            message,
            today=_TODAY,
            has_open_clarification=has_open,
            history_user_messages=history,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("message", "has_open"),
    [
        pytest.param(
            "Ok, for yesterday log in: bench press 50kg 4 sets 6 resps, "
            "pullup[s 4 sets 8 reps, facepull 12kg 3 sets 12 reps",
            False,
            id="explicit-exercises-turn-3",
        ),
        pytest.param(
            "Ok, for yesterday log in: bench press 50kg 4 sets 6 resps",
            True,
            id="explicit-exercises-even-with-open-clarification",
        ),
        pytest.param("Squats 5x5 100kg like on 6.11", False, id="explicit-sets-x-reps-and-load"),
        pytest.param("Bench press 4 series 10 reps from 6.11", True, id="explicit-series-and-reps"),
        pytest.param("plan my next month", False, id="unrelated-plan-request"),
        pytest.param("How was my session on 6.11?", False, id="report-question-without-copy-cue"),
        pytest.param("Log the same session please", False, id="copy-cue-without-date"),
        pytest.param("Not those!", True, id="correction-without-date"),
        pytest.param("", False, id="empty-message"),
    ],
)
def test_parse_copy_session_request_rejects_non_copy_and_explicit_exercise_messages(
    message: str, has_open: bool
) -> None:
    assert (
        parse_copy_session_request(
            message,
            today=_TODAY,
            has_open_clarification=has_open,
        )
        is None
    )
