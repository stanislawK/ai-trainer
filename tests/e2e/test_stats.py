"""Gym statistics and weekly report journey (PRD 0014 B6, F5, F12, ticket #746): `/stats`
renders gym KPIs and Chart.js canvases for a seeded athlete, switching the date range updates the
URL and totals, the Report tab shows the weekly summary and active goals, and a new athlete
sees the empty states on both tabs without console or page errors.
"""

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e.conftest import BASE_URL

GOAL_TEXT = "Squat 120 kg"


def test_stats_renders_gym_kpis_and_charts_for_seeded_athlete(stats_seeded_page: Page) -> None:
    page = stats_seeded_page
    page.goto(f"{BASE_URL}/stats")

    expect(page.get_by_role("heading", level=1, name="Statistics")).to_be_visible()
    content = page.locator("#stats-content")
    expect(content).to_contain_text("Total volume")
    expect(content).to_contain_text("4 400 kg")
    expect(content).to_contain_text("8 sets · 80 reps")
    sessions_card = content.locator("div.mat-content", has=page.get_by_text("Sessions", exact=True))
    expect(sessions_card.locator("p.font-mono")).to_have_text("2")

    canvases = content.locator("canvas[data-chart]")
    expect(canvases).to_have_count(2)
    for canvas_id in ("#stats-volume-chart", "#stats-sessions-chart"):
        canvas = content.locator(canvas_id)
        expect(canvas).to_be_visible()
        payload = canvas.get_attribute("data-chart")
        assert payload is not None, f"{canvas_id} has no data-chart payload"
        spec = json.loads(payload)
        assert spec.get("labels"), f"{canvas_id} has empty labels"
        assert spec.get("values") or spec.get("datasets"), f"{canvas_id} has empty data"
        box = canvas.bounding_box()
        assert box is not None
        assert box["width"] > 0
        assert box["height"] > 0
        has_chart = canvas.evaluate("el => Boolean(window.Chart && window.Chart.getChart(el))")
        assert has_chart is True, f"{canvas_id} has no Chart.js instance"


def test_date_range_filter_and_weekly_report_tab(stats_seeded_page: Page) -> None:
    page = stats_seeded_page
    page.goto(f"{BASE_URL}/stats")

    content = page.locator("#stats-content")
    expect(content).to_contain_text("4 400 kg")

    page.get_by_role("navigation", name="Date range").get_by_role("link", name="7d").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?range=7d")
    expect(content).to_contain_text("2 400 kg")
    expect(content).to_contain_text("4 sets · 40 reps")
    sessions_card = content.locator("div.mat-content", has=page.get_by_text("Sessions", exact=True))
    expect(sessions_card.locator("p.font-mono")).to_have_text("1")

    page.get_by_role("tab", name="Report").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?tab=report")
    expect(page.get_by_role("heading", level=1, name="Weekly Report")).to_be_visible()
    expect(page.get_by_role("heading", level=2, name="Summary vs availability")).to_be_visible()
    expect(page.get_by_role("heading", level=2, name="Goal progress")).to_be_visible()
    expect(content).to_contain_text(GOAL_TEXT)


def test_new_athlete_sees_empty_state_without_errors(stats_empty_page: Page) -> None:
    page = stats_empty_page
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.on("pageerror", lambda err: page_errors.append(str(err)))

    page.goto(f"{BASE_URL}/stats")
    expect(page.get_by_role("heading", level=1, name="Statistics")).to_be_visible()
    expect(page.get_by_role("heading", level=2, name="No sessions in this range")).to_be_visible()
    expect(page.locator("canvas[data-chart]")).to_have_count(0)

    page.get_by_role("tab", name="Report").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?tab=report")
    expect(page.get_by_role("heading", level=1, name="Weekly Report")).to_be_visible()
    expect(page.locator("#stats-content")).to_contain_text("No sessions logged this week yet.")
    expect(page.get_by_role("heading", level=2, name="No active goals yet")).to_be_visible()

    assert console_errors == [], f"Unexpected console errors: {console_errors}"
    assert page_errors == [], f"Unexpected page errors: {page_errors}"


def test_stats_switches_between_gym_and_cycling_and_switches_metric_chart(
    stats_cycling_page: Page,
) -> None:
    """AC 5 (#943): Switching Gym -> Cycling keeps the range, changing range keeps Cycling,
    hero + Chart.js canvas render, and metric chips switch charts and empty-metric states."""
    page = stats_cycling_page
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.on("pageerror", lambda err: page_errors.append(str(err)))

    page.goto(f"{BASE_URL}/stats")
    content = page.locator("#stats-content")
    expect(content).to_contain_text("4 400 kg")

    # Switch to Cycling -> keeps default 30d range and shows cycling hero + Chart.js canvas
    page.get_by_role("group", name="Sport").get_by_role("link", name="Cycling").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?sport=cycling&range=30d")
    expect(content).to_contain_text("267.3 km")
    expect(content).to_contain_text("5 rides")
    expect(content).to_contain_text("178 W")
    expect(content).to_contain_text("139 bpm")
    expect(content).to_contain_text("84.5")

    canvas = content.locator("#stats-cycling-chart")
    expect(canvas).to_be_visible()
    has_chart = canvas.evaluate("el => Boolean(window.Chart && window.Chart.getChart(el))")
    assert has_chart is True

    # Switch metric chip to Power -> chart title updates and stays live
    metric_group = content.get_by_role("group", name="Chart metric")
    metric_group.get_by_role("button", name="Power").click()
    expect(content.locator("[data-mc-title]")).to_have_text("Avg power (W)")
    expect(canvas).to_be_visible()
    assert canvas.evaluate("el => Boolean(window.Chart && window.Chart.getChart(el))") is True

    # Change range to 7d -> keeps sport=cycling; the imported power ride is 8 days ago so Power
    # is now unlogged and shows the dashed empty-metric placeholder
    page.get_by_role("navigation", name="Date range").get_by_role("link", name="7d").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?sport=cycling&range=7d")
    expect(content).to_contain_text("119 km")
    expect(content).to_contain_text("2 rides")
    expect(content).to_contain_text("Not logged")

    content.get_by_role("group", name="Chart metric").get_by_role("button", name="Power").click()
    empty_chart = content.locator("[data-mc-empty]")
    expect(empty_chart).to_be_visible()
    expect(empty_chart).to_contain_text("no ride in this range includes power")

    # Switch back to Gym -> preserves range=7d
    page.get_by_role("group", name="Sport").get_by_role("link", name="Gym").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?range=7d")
    expect(content).to_contain_text("2 400 kg")

    assert console_errors == [], f"Unexpected console errors: {console_errors}"
    assert page_errors == [], f"Unexpected page errors: {page_errors}"


def test_cycling_weekly_report_keeps_sport_across_weeks(stats_cycling_page: Page) -> None:
    """AC 1 and 5 (#945): the Report tab opens on the chosen sport, stepping weeks keeps it and
    switching sport keeps the week. Asserts on last week, which holds seeded rides whatever
    weekday the test runs on."""
    page = stats_cycling_page
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.on("pageerror", lambda err: page_errors.append(str(err)))

    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{BASE_URL}/stats?sport=cycling")
    page.get_by_role("tab", name="Report").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?tab=report&sport=cycling")
    expect(page.get_by_role("heading", level=1, name="Weekly Report")).to_be_visible()
    expect(page.get_by_role("heading", level=2, name="Cycling goals")).to_be_visible()

    page.get_by_role("link", name="Previous week").click()
    cycling_week = re.compile(r"/stats\?tab=report&sport=cycling&week=(\d{4}-\d{2}-\d{2})$")
    expect(page).to_have_url(cycling_week)
    content = page.locator("#stats-content")
    for heading in ("Rides vs schedule", "Change from last week", "Longest ride", "Cycling goals"):
        expect(content.get_by_role("heading", level=2, name=heading)).to_be_visible()
    expect(content).to_contain_text("/ 3 planned")
    expect(content).to_contain_text("Ride 150 km in one day")
    expect(content).not_to_contain_text(GOAL_TEXT)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    shown = cycling_week.search(page.url)
    assert shown is not None
    page.get_by_role("group", name="Sport").get_by_role("link", name="Gym").click()
    expect(page).to_have_url(f"{BASE_URL}/stats?tab=report&week={shown[1]}")
    expect(content).to_contain_text(GOAL_TEXT)

    assert console_errors == [], f"Unexpected console errors: {console_errors}"
    assert page_errors == [], f"Unexpected page errors: {page_errors}"
