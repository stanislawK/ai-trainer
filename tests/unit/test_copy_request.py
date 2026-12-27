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
        history_user_turns=(
            ("For yesterday I would like to log the same session like on 6.11", _TODAY),
        ),
    )

    assert result == CopySessionRequest(
        source_date=_NOV_6,
        target_date=_YESTERDAY,
        date_source="relative",
        filter_hint="upper body",
    )


def test_parse_correction_followup_uses_inherited_target_across_midnight() -> None:
    """Open copy_session card's persisted target_date wins over re-parsing 'for yesterday' after
    midnight (ADR-0014)."""
    after_midnight = date(2026, 12, 27)
    result = parse_copy_session_request(
        "Not those - upper body excercises from 6th of November!",
        today=after_midnight,
        has_open_clarification=True,
        inherited_target=(_YESTERDAY, "relative"),
        history_user_turns=(
            ("For yesterday I would like to log the same session like on 6.11", _TODAY),
        ),
    )

    assert result == CopySessionRequest(
        source_date=_NOV_6,
        target_date=_YESTERDAY,
        date_source="relative",
        filter_hint="upper body",
    )


def test_standalone_copy_request_does_not_inherit_unrelated_history_target_date() -> None:
    """Without an open clarification, a standalone copy request defaults to today rather than
    inheriting 'for yesterday' from an earlier unrelated turn."""
    result = parse_copy_session_request(
        "Copy my gym session from 6.11",
        today=_TODAY,
        has_open_clarification=False,
        history_user_turns=(("For yesterday log bench press 50kg 4x6", _TODAY),),
    )

    assert result == CopySessionRequest(
        source_date=_NOV_6,
        target_date=_TODAY,
        date_source="assumed_today",
        filter_hint=None,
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
            (("Na wczoraj zaloguj taki sam trening jak 6.11", _TODAY),),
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
            (("copy session from 5.11", _TODAY),),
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
            "copy my gym session from 5.11",
            False,
            (),
            CopySessionRequest(
                source_date=date(2026, 11, 5),
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="european-day-5-dot-date-not-blocked-as-yds",
        ),
        pytest.param(
            "copy my gym session from 5.11.2026",
            False,
            (),
            CopySessionRequest(
                source_date=date(2026, 11, 5),
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="european-day-5-full-dmy-not-blocked-as-yds",
        ),
        pytest.param(
            "Powtórz trening z 6.11 w sobotę",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint="sobotę",
            ),
            id="polish-preposition-w-after-date-not-blocked-as-watts",
        ),
        pytest.param(
            "Zaloguj te same ćwiczenia z 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_TODAY,
                date_source="assumed_today",
                filter_hint=None,
            ),
            id="polish-plural-te-same-cue",
        ),
        pytest.param(
            "For yesterday I'd like to log the same session like on 6.11",
            False,
            (),
            CopySessionRequest(
                source_date=_NOV_6,
                target_date=_YESTERDAY,
                date_source="relative",
                filter_hint=None,
            ),
            id="contraction-does-not-leak-single-letter-filter-hint",
        ),
    ],
)
def test_parse_copy_session_request_en_and_pl_variants(
    message: str,
    has_open: bool,
    history: tuple[tuple[str, date], ...],
    expected: CopySessionRequest,
) -> None:
    assert (
        parse_copy_session_request(
            message,
            today=_TODAY,
            has_open_clarification=has_open,
            history_user_turns=history,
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
        pytest.param("For 31.02 copy session from 6.11", False, id="invalid-target-date-rejected"),
        pytest.param("Jak poszedł mój trening wczoraj?", False, id="pl-jak-question-not-copy"),
        pytest.param("I have the same knee pain since 6.11", False, id="same-pain-not-copy"),
        pytest.param("I rode 40 km yesterday, same route", False, id="cycling-distance-not-copy"),
        pytest.param("Yesterday I rode 40 km", True, id="open-card-cycling-log-not-copy"),
        pytest.param("Bench press yesterday", True, id="open-card-bare-date-log-not-copy"),
        pytest.param("Sent 6A boulders yesterday", True, id="open-card-climbing-grade-not-copy"),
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
