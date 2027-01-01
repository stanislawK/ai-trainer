"""A ride's words and its numbers must agree (#1080), however a right time is worded: a false alarm
refuses a good plan."""

import pytest

from ai_trainer.domain.plan_intervals import states_interval
from ai_trainer.domain.plan_workouts import StepInterval


def _ride(repeats: int, work: int, recovery: int = 0) -> StepInterval:
    return StepInterval(
        repeats=repeats, work_seconds=work, effort="hard", recovery_seconds=recovery
    )


@pytest.mark.parametrize(
    ("amount", "rest", "interval"),
    [
        ("20 minutes", "", _ride(1, 1200)),
        ("One 20-minute ride", "No rest", _ride(1, 1200)),
        ("25-30 minutes", "", _ride(1, 1620)),
        ("25 to 30 min", "", _ride(1, 1800)),
        ("Between 25 and 30 minutes", "", _ride(1, 1500)),
        ("1 hour to 1 hour 15 minutes", "", _ride(1, 4200)),
        ("1 hour 30 minutes", "", _ride(1, 5400)),
        ("1 hour and 30 minutes", "", _ride(1, 5400)),
        ("90 minutes", "", _ride(1, 5400)),
        ("1.5 hours", "", _ride(1, 5400)),
        ("1,5 h", "", _ride(1, 5400)),
        ("1h30", "", _ride(1, 5400)),
        ("1h 30m", "", _ride(1, 5400)),
        ("1 hour, 30 minutes", "", _ride(1, 5400)),
        ("1h 30min", "", _ride(1, 5400)),
        ("1:30 h", "", _ride(1, 5400)),
        ("1½ hours", "", _ride(1, 5400)),
        ("An hour and a half, about 30 km", "", _ride(1, 5400)),
        ("Half an hour at 2 out of 10", "", _ride(1, 1800)),
        ("20 minutes, 2 times a week", "", _ride(1, 1200)),
        ("30 minutes with 3 times 1 minute a bit faster", "", _ride(1, 1800)),
        ("5 x 90 seconds", "1 minute 30 seconds", _ride(5, 90, 90)),
        ("5 times 1 minute 30 seconds", "90 s easy", _ride(5, 90, 90)),
        ("5 times 1 minute and 30 seconds", "ninety seconds", _ride(5, 90, 90)),
        ("5 x 1:30 min", "1.5 min", _ride(5, 90, 90)),
        ("5 times one and a half minutes", "1:30", _ride(5, 90, 90)),
        ("5x2min", "30 seconds to 1 minute", _ride(5, 120, 45)),
        ("5 \u00d7 2 min", "half a minute", _ride(5, 120, 30)),
        ("Five rounds of 2 minutes", "a minute of easy riding", _ride(5, 120, 60)),
        ("Eleven times 1 minute", "eighteen seconds", _ride(11, 60, 18)),
        ("Twice 10 minutes", "twenty-five to thirty seconds", _ride(2, 600, 25)),
        ("4-5 times 2 minutes", "1\u20132 minutes", _ride(4, 120, 60)),
        ("2 minutes hard, 1 minute easy, 6 times", "As above", _ride(6, 120, 60)),
        ("4 x (2 minutes hard + 2 minutes easy)", "", _ride(4, 120, 120)),
        ("Repeat 4 times: 1 minute easy, 3 minutes hard", "", _ride(4, 180, 60)),
        ("20 minutes in total: 5 times 3 minutes", "1 minute", _ride(5, 180, 60)),
        ("10 times 30 seconds", "No rest", _ride(10, 30)),
        ("2 minutes hard, then 1 minute easy, 6 times", "", _ride(6, 120, 60)),
        ("10 easy minutes", "", _ride(1, 600)),
        ("10 more minutes", "", _ride(1, 600)),
        ("4 times 2 hard minutes", "1 very easy minute", _ride(4, 120, 60)),
        ("Seventy minutes", "", _ride(1, 4200)),
        ("Eighty-five minutes", "", _ride(1, 5100)),
        ("A quarter of an hour", "", _ride(1, 900)),
        ("Three quarters of an hour", "", _ride(1, 2700)),
        ("4 times 1 minute hard, and then ride easy for 2 minutes", "", _ride(4, 60, 120)),
        ("2 minutes hard and 1 minute easy, 6 times", "", _ride(6, 120, 60)),
        ("20 minutes: 5 minutes easy, then 15 minutes steady", "", _ride(1, 1200)),
        ("Sit tall and ride for 20 minutes", "", _ride(1, 1200)),
        # Repeats with no recovery are one continuous ride.
        ("5 minutes of easy spinning", "No rest needed; just keep pedalling.", _ride(2, 150)),
    ],
)
def test_ordinary_wordings_of_the_right_ride_pass(
    amount: str, rest: str, interval: StepInterval
) -> None:
    assert states_interval(interval, amount, rest)


@pytest.mark.parametrize(
    ("amount", "rest", "interval"),
    [
        # What the model wrote beside `intervals` in the first smoke runs.
        ("8", "", _ride(1, 480)),
        ("20 minutes", "", _ride(1, 1500)),
        ("20 seconds", "", _ride(1, 1200)),
        ("25-30 minutes", "", _ride(1, 2100)),
        ("20 km", "", _ride(1, 1200)),
        ("1 minute 30 seconds", "", _ride(1, 60)),
        ("3 times 5 minutes", "", _ride(1, 300)),
        ("2 minutes", "1 minute", _ride(4, 120, 60)),
        ("3 times 4 minutes", "1 minute", _ride(4, 240, 60)),
        ("4 times 2 minutes", "2 minutes", _ride(4, 120, 60)),
        ("4 times 2 minutes", "", _ride(4, 120, 120)),
        ("4 times 2 minutes", "1 minute", _ride(4, 120)),
        ("4 times 3 minutes hard, 1 minute easy", "", _ride(4, 60, 180)),
        ("20 minutes", "", _ride(1, 1200, 300)),
        ("6 minutes", "", _ride(2, 150)),
        ("3 times 5 minutes", "", _ride(2, 150)),
        # A second part of the ride that the numbers leave out.
        ("4 times 30 seconds, then 20 minutes easy", "2 minutes", _ride(4, 30, 120)),
        ("4 times 2 minutes, then 5 minutes easy", "1 minute", _ride(4, 120, 60)),
        ("4 times 30 seconds and 20 minutes easy", "2 minutes", _ride(4, 30, 120)),
        ("4 times 5 minutes, then ride easy for 10 minutes", "1 minute", _ride(4, 300, 60)),
        ("20 minutes and 10 minutes", "", _ride(1, 1200)),
        ("20 minutes, then 20 minutes", "", _ride(1, 1200)),
    ],
)
def test_words_that_give_another_ride_do_not(
    amount: str, rest: str, interval: StepInterval
) -> None:
    assert not states_interval(interval, amount, rest)
