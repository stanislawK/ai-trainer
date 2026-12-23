from datetime import UTC, date, datetime

import jinja2
import pytest

from ai_trainer.web.templating import build_templates


def test_undefined_variable_raises_instead_of_rendering_empty() -> None:
    templates = build_templates()

    template = templates.env.from_string("{{ does_not_exist }}")

    with pytest.raises(jinja2.exceptions.UndefinedError):
        template.render()


def test_missing_template_name_raises_instead_of_a_silent_404() -> None:
    templates = build_templates()

    with pytest.raises(jinja2.exceptions.TemplateNotFound):
        templates.get_template("pages/does-not-exist/nope.html")


def test_defined_variable_still_renders() -> None:
    templates = build_templates()

    template = templates.env.from_string("{{ greeting }}")

    assert template.render(greeting="hi") == "hi"


def test_dateformat_filter_renders_day_month_year() -> None:
    templates = build_templates()
    template = templates.env.from_string("{{ value | dateformat }}")

    rendered = template.render(value=datetime(2025, 9, 2, tzinfo=UTC))

    assert rendered == "2 Sep 2025"


def test_shortdate_filter_renders_day_and_month() -> None:
    # The tokens list's dates (the Admin Staging mock, #455).
    templates = build_templates()
    template = templates.env.from_string("{{ value | shortdate }}")

    rendered = template.render(value=datetime(2026, 11, 9, 10, 0, tzinfo=UTC))

    assert rendered == "9 Nov"


def test_shortdatetime_filter_renders_day_month_and_utc_time() -> None:
    # The tokens list's recent read timestamps (#802, #799 mock).
    templates = build_templates()
    template = templates.env.from_string("{{ value | shortdatetime }}")

    assert template.render(value=datetime(2026, 12, 22, 14, 22, tzinfo=UTC)) == "22 Dec, 14:22"
    assert template.render(value=datetime(2026, 12, 4, 9, 5, tzinfo=UTC)) == "4 Dec, 09:05"


def test_dayformat_filter_and_set_pace_global() -> None:
    templates = build_templates()

    assert (
        templates.env.from_string("{{ value | dayformat }}").render(value=date(2025, 9, 23))
        == "Tue 23 Sep"
    )

    class _Set:
        distance_m = 500.0
        duration_s = 120

    assert (
        templates.env.from_string("{{ set_pace(gym_set, '500m') }}").render(gym_set=_Set())
        == "2:00"
    )
