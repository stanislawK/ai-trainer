"""The reply part that stands in for a draft whose extraction failed (ticket #161)."""

import logging
from collections.abc import Callable

from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.sports.base import SportPlugin
from ai_trainer.domain.sports.registry import SportRegistry, UnknownSportError
from ai_trainer.domain.training import DRAFT_FAILED_TEMPLATE_ID

logger = logging.getLogger(__name__)


def build_failed_draft_sport(
    sports: SportRegistry,
) -> Callable[[ChatMessage], SportPlugin | None]:
    """The sport of a reply part saved in place of a draft whose extraction failed, which the
    chat shows as a row with Retry (ticket #161); `None` for any other part, or one whose sport
    the registry no longer knows."""

    def failed_draft_sport(message: ChatMessage) -> SportPlugin | None:
        if message.template_id != DRAFT_FAILED_TEMPLATE_ID or len(message.sports) != 1:
            return None
        try:
            return sports.get(message.sports[0])
        except UnknownSportError:
            logger.warning("failed draft %s has an unknown sport %r", message.id, message.sports[0])
            return None

    return failed_draft_sport
