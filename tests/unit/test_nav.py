"""The signed-in shell's section list (ADR-0019, tickets #40 and #41): one list in code,
filtered by admin rights derived per request (ADR-0005)."""

from ai_trainer.web.nav import NAV_SECTIONS, visible_sections


def test_nav_sections_holds_chat_plans_history_stats_settings_and_admin_only() -> None:
    assert {section.id for section in NAV_SECTIONS} == {
        "chat",
        "plans",
        "history",
        "stats",
        "settings",
        "admin",
    }


def test_chat_section_is_not_admin_only() -> None:
    chat = next(section for section in NAV_SECTIONS if section.id == "chat")

    assert chat.admin_only is False
    assert chat.href == "/"


def test_settings_section_is_not_admin_only() -> None:
    settings = next(section for section in NAV_SECTIONS if section.id == "settings")

    assert settings.admin_only is False
    assert settings.href == "/settings"
    assert settings.icon == "settings"


def test_admin_section_is_admin_only() -> None:
    admin = next(section for section in NAV_SECTIONS if section.id == "admin")

    assert admin.admin_only is True
    assert admin.href == "/admin"


def test_non_admin_never_sees_the_admin_section() -> None:
    sections = visible_sections(is_admin=False)

    assert {section.id for section in sections} == {
        "chat",
        "plans",
        "history",
        "stats",
        "settings",
    }


def test_admin_sees_every_section() -> None:
    sections = visible_sections(is_admin=True)

    assert {section.id for section in sections} == {
        "chat",
        "plans",
        "history",
        "stats",
        "settings",
        "admin",
    }


def test_nav_sections_includes_plans_between_chat_and_history() -> None:
    ids = [section.id for section in NAV_SECTIONS]

    assert ids.index("chat") < ids.index("plans") < ids.index("history")
    plans = next(section for section in NAV_SECTIONS if section.id == "plans")
    assert plans.label == "Plans"
    assert plans.href == "/plans"
    assert plans.icon == "calendar-check"
    assert plans.admin_only is False
    assert plans.is_current("/plans")
    assert plans.is_current("/plans/week/2")


def test_history_sits_between_chat_and_settings() -> None:
    ids = [section.id for section in NAV_SECTIONS]

    assert ids.index("chat") < ids.index("history") < ids.index("settings")
    history = next(section for section in NAV_SECTIONS if section.id == "history")
    assert history.icon == "history"
    assert history.is_current("/history/abc")


def test_stats_sits_between_history_and_settings() -> None:
    ids = [section.id for section in NAV_SECTIONS]

    assert ids.index("history") < ids.index("stats") < ids.index("settings")
    stats = next(section for section in NAV_SECTIONS if section.id == "stats")
    assert stats.label == "Stats"
    assert stats.href == "/stats"
    assert stats.icon == "chart-no-axes-column"
    assert stats.admin_only is False
    assert stats.is_current("/stats")
    assert stats.is_current("/stats/custom")
