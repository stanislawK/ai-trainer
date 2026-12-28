"""Jinja2 environment wiring (ADR-0012). Undefined variables fail loudly, never render empty."""

from datetime import date, datetime
from pathlib import Path
from typing import Any

import jinja2
from starlette.requests import Request
from starlette.templating import Jinja2Templates

from ai_trainer.application.chat import photo_message_parts
from ai_trainer.domain.sports.gym.pace import (
    Split,
    TimedDistance,
    clock_text,
    pace_per_split,
    split_of,
)
from ai_trainer.web.gym_blocks import circuit_blocks
from ai_trainer.web.icons import render_icon
from ai_trainer.web.markdown import render_markdown
from ai_trainer.web.nav import visible_sections

WEB_DIR = Path(__file__).parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


def _csrf_context_processor(request: Request) -> dict[str, Any]:
    """Injects `csrf_token` into every `TemplateResponse` (ADR-0005 invariant 3, ticket #15),
    so no route has to remember to thread it through by hand. `CsrfMiddleware` sets
    `request.state.csrf_token`; a request that reaches a template without it (a test app that
    doesn't wire that middleware) gets `None`, same as no session."""
    return {"csrf_token": getattr(request.state, "csrf_token", None)}


def _nav_context_processor(request: Request) -> dict[str, Any]:
    """Injects the signed-in shell's nav state into every `TemplateResponse` (ADR-0019,
    ticket #40), the same way `_csrf_context_processor` injects `csrf_token`. A request whose
    gate middleware never ran (a test app that wires only its own router) still renders, with
    no sections beyond the always-visible ones and no user."""
    is_admin = bool(getattr(request.state, "is_admin", False))
    return {
        "nav_sections": visible_sections(is_admin=is_admin),
        "is_admin": is_admin,
        "current_user": getattr(request.state, "user", None),
        "current_path": request.url.path,
    }


def _format_date(value: datetime) -> str:
    """Renders `2 Sep 2025`-style dates (the Admin users mock, ticket #16); admin timestamps
    aren't athlete-facing, so unlike ADR-0014 they need no timezone conversion."""
    return f"{value.day} {value.strftime('%b %Y')}"


def _format_short_date(value: datetime) -> str:
    """Renders `9 Nov`-style dates (the Admin Staging mock's tokens list, ticket #455); an admin
    timestamp, so like `_format_date` it is not converted."""
    return f"{value.day} {value.strftime('%b')}"


def _format_short_datetime(value: datetime) -> str:
    """Renders `22 Dec, 14:22`-style UTC timestamps (the Admin tokens mock's recent reads,
    ticket #802); an admin timestamp, so like `_format_date` it is not converted."""
    return f"{value.day} {value.strftime('%b, %H:%M')}"


def _format_day(value: date) -> str:
    """Renders `Tue 23 Sep`-style days, the draft card's date chip (the Chat mock, ticket #154).
    A calendar day in the athlete's own timezone already, so nothing is converted."""
    return f"{value.strftime('%a')} {value.day} {value.strftime('%b')}"


def _set_pace(gym_set: TimedDistance, split: Split) -> str:
    """A set's pace as a clock reading, "1:57.5"; empty without both a distance and a time
    (PRD 0013 B42, #626). The unit, "/500 m" or "/km", is the template's."""
    seconds = pace_per_split(gym_set, split)
    return "" if seconds is None else clock_text(seconds)


def build_templates() -> Jinja2Templates:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES_DIR),
        autoescape=jinja2.select_autoescape(["html"]),
        undefined=jinja2.StrictUndefined,
    )
    env.globals["render_icon"] = render_icon
    env.globals["pace_split"] = split_of
    env.globals["set_pace"] = _set_pace
    env.globals["clock_text"] = clock_text
    env.globals["circuit_blocks"] = circuit_blocks
    env.globals["photo_message_parts"] = photo_message_parts
    env.filters["dateformat"] = _format_date
    env.filters["shortdate"] = _format_short_date
    env.filters["shortdatetime"] = _format_short_datetime
    env.filters["dayformat"] = _format_day
    env.filters["markdown"] = render_markdown
    return Jinja2Templates(
        env=env, context_processors=[_csrf_context_processor, _nav_context_processor]
    )
