"""The `get_active_plan` tool (PRD 0019 B58, ADR-0010, ticket #1087) and its failure hints."""

from datetime import date

from fastmcp import FastMCP
from fastmcp.server.context import Context

from ai_trainer.application.active_plan import ActivePlanFailed, ActivePlanPage, ActivePlanReader
from ai_trainer.mcp.identity import current_user_id
from ai_trainer.mcp.results import ToolResult

GET_ACTIVE_PLAN_TOOL = "get_active_plan"


def add_active_plan(server: FastMCP, plans: ActivePlanReader) -> None:
    @server.tool(name=GET_ACTIVE_PLAN_TOOL)
    async def get_active_plan(
        ctx: Context, day: date, sport: str | None = None
    ) -> ToolResult[ActivePlanPage]:
        """Read the athlete's own active training plan: its goal, phases, reasons and the seven
        days of the plan's week that holds `day`, each with its weekday, its date and either its
        planned sessions or `rest` true. Use it before answering anything about their plan, such
        as why a day is a rest day, what a session holds or why it was chosen; don't use it for
        training they already did, for a paused or older plan, or to change a plan, since it only
        reads. `day` is an ISO day (YYYY-MM-DD): pass today for this week, and call again with
        another day for another week. `sport` is a sport ID such as `climbing` or `gym`; leave it
        out to get every active plan, at most one per sport. `rest` is about that plan only.
        `day_is` says when `day` falls before the plan starts or after it ends, and the week is
        then the plan's first or last. A session's `why` and `personal_tailoring` are choices made
        for this athlete; its `claims` are what the named `source` supports, and `evidence` and
        `uncertainty_or_conflict` say where the sources are thin or disagree. No active plan comes
        back with `success` false and a `recovery_hint`."""
        outcome = await plans.read(current_user_id(ctx), sport, day)
        if isinstance(outcome, ActivePlanFailed):
            return _failed(outcome)
        return ToolResult.ok(outcome)


def _failed(failure: ActivePlanFailed) -> ToolResult[ActivePlanPage]:
    match failure.reason:
        case "unknown_sport":
            return ToolResult[ActivePlanPage].failed(
                "Unknown sport.",
                f"Call again with one of: {', '.join(failure.known_sports)}, or no sport.",
            )
        case "no_active_plan":
            return ToolResult[ActivePlanPage].failed("No active plan.", _no_plan_hint(failure))


def _no_plan_hint(failure: ActivePlanFailed) -> str:
    if failure.offer:
        plans = " or ".join(f"a {sport} plan" for sport in failure.offer)
        offer = f"Offer to make one: they can ask you for {plans} when they're ready."
    else:
        offer = "A plan can't be made in this sport yet: say that, and don't offer one."
    hint = f"Say plainly that they have no active plan for this. {offer}"
    if failure.sports_with_plan:
        others = ", ".join(failure.sports_with_plan)
        hint += f" They do have an active plan in: {others}. Don't describe it as the answer."
    return hint
