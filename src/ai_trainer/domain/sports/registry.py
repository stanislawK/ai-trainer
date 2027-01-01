"""`SportRegistry` is the only list of sports (ADR-0006 invariant 5)."""

from collections.abc import Iterable, Mapping, Sequence

from ai_trainer.domain.sports.base import (
    AnswerSpec,
    ArrivalSpec,
    ExtractionSpec,
    QuestionSpec,
    SportPlugin,
)
from ai_trainer.domain.sports.climbing.arrival import (
    corrects_to_climbing,
    inherits_discipline,
    inherits_gym,
    read_arrival,
)
from ai_trainer.domain.sports.climbing.edit import apply_climbing_edit
from ai_trainer.domain.sports.climbing.extraction import (
    ClimbingExtraction,
    ClimbingQuestion,
    recent_kinds,
)
from ai_trainer.domain.sports.climbing.normalize import reread_climbing_grades
from ai_trainer.domain.sports.climbing.payload import CLIMBING_PAYLOAD_VERSION, ClimbingPayload
from ai_trainer.domain.sports.climbing.plan import CLIMBING_PLAN
from ai_trainer.domain.sports.cycling.edit import apply_cycling_edit
from ai_trainer.domain.sports.cycling.extraction import (
    CyclingExtraction,
    CyclingQuestion,
    recent_units,
)
from ai_trainer.domain.sports.cycling.payload import CYCLING_PAYLOAD_VERSION, CyclingPayload
from ai_trainer.domain.sports.cycling.plan import CYCLING_PLAN
from ai_trainer.domain.sports.gym.copied_edit import apply_copied_gym_edit, gym_activity_names
from ai_trainer.domain.sports.gym.edit import apply_gym_edit
from ai_trainer.domain.sports.gym.extraction import GymExtraction, GymQuestion
from ai_trainer.domain.sports.gym.payload import GYM_PAYLOAD_VERSION, GymPayload
from ai_trainer.domain.sports.gym.plan import GYM_PLAN
from ai_trainer.domain.sports.gym.rows import recent_exercises

# Stands in for the glyph when a reply is about no sport or several (PRD-0003 F15). It is not
# a Lucide icon; templates render it as the app mark.
APP_MARK = "app-mark"


class UnknownSportError(Exception):
    def __init__(self, sport_id: str) -> None:
        super().__init__(f"unknown sport {sport_id!r}")
        self.sport_id = sport_id


class SportRegistry:
    def __init__(self, plugins: Iterable[SportPlugin]) -> None:
        self._plugins: dict[str, SportPlugin] = {}
        for plugin in plugins:
            if plugin.id in self._plugins:
                raise ValueError(f"duplicate sport id {plugin.id!r}")
            self._plugins[plugin.id] = plugin

    def all(self) -> Sequence[SportPlugin]:
        """Every sport, in registration order."""
        return tuple(self._plugins.values())

    def get(self, sport_id: str) -> SportPlugin:
        try:
            return self._plugins[sport_id]
        except KeyError:
            raise UnknownSportError(sport_id) from None

    def sure_log_questions(self) -> Mapping[str, str]:
        """Each `router_fast` question a sport declares, to the sport a sure answer names."""
        return {
            plugin.sure_log_question: plugin.id
            for plugin in self._plugins.values()
            if plugin.sure_log_question is not None
        }

    def glyph_for(self, sport_ids: Iterable[str]) -> str:
        """The sport's icon when exactly one distinct sport is involved, else the app mark."""
        plugins = {self.get(sport_id) for sport_id in sport_ids}
        if len(plugins) == 1:
            return plugins.pop().icon
        return APP_MARK


def default_sport_registry() -> SportRegistry:
    return SportRegistry(
        [
            SportPlugin(
                id="climbing",
                label_key="sport.climbing.label",
                icon="mountain",
                extraction=ExtractionSpec(
                    template_id="climbing.extract",
                    version=7,
                    output_type=ClimbingExtraction,
                    payload_type=ClimbingPayload,
                    payload_version=CLIMBING_PAYLOAD_VERSION,
                    apply_edit=apply_climbing_edit,
                    reread_for_venue=reread_climbing_grades,
                    question=QuestionSpec(type=ClimbingQuestion, since_version=3),
                    recent=recent_kinds,
                ),
                has_venue=True,
                arrival=ArrivalSpec(
                    read=read_arrival,
                    inherits_gym=inherits_gym,
                    inherits_discipline=inherits_discipline,
                    claims_correction=corrects_to_climbing,
                ),
                sure_log_question="drill",
                plan=CLIMBING_PLAN,
            ),
            SportPlugin(
                id="gym",
                label_key="sport.gym.label",
                icon="dumbbell",
                extraction=ExtractionSpec(
                    template_id="gym.extract",
                    version=10,
                    output_type=GymExtraction,
                    payload_type=GymPayload,
                    payload_version=GYM_PAYLOAD_VERSION,
                    apply_edit=apply_gym_edit,
                    apply_copied_edit=apply_copied_gym_edit,
                    activity_names=gym_activity_names,
                    question=QuestionSpec(type=GymQuestion, since_version=3),
                    recent=recent_exercises,
                ),
                answers=AnswerSpec(template_id="gym.answer", version=6),
                plan=GYM_PLAN,
            ),
            SportPlugin(
                id="cycling",
                label_key="sport.cycling.label",
                icon="bike",
                extraction=ExtractionSpec(
                    template_id="cycling.extract",
                    version=4,
                    output_type=CyclingExtraction,
                    payload_type=CyclingPayload,
                    payload_version=CYCLING_PAYLOAD_VERSION,
                    apply_edit=apply_cycling_edit,
                    question=QuestionSpec(type=CyclingQuestion, since_version=3),
                    recent=recent_units,
                ),
                answers=AnswerSpec(template_id="cycling.answer", version=2),
                plan=CYCLING_PLAN,
            ),
        ]
    )
