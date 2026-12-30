"""The Jev router fast path's thresholds (ADR-0020), kept apart from `settings.py` so it stays
within the module size rule (ADR-0003). Nothing here reads the environment."""

from pydantic import BaseModel, Field


class RouterFastSettings(BaseModel):
    """When `router_fast` routes a message itself, and which sports it leaves in play."""

    # `router_fast` (ADR-0020 use 1, ADR-0008 amendment): Jev routes a message itself only when
    # P(several requests) is at or below the first, and the picked intent's probability, and a
    # log's sport's, are at or above the others. A miss here costs only the LLM router's call,
    # a wrong pick a misrouted reply, so the margins sit on the wrong-route side. Calibrated on
    # `evals/datasets/router.yaml` at #122: the nearest declined intent 0.75 and every taken log's
    # sport 0.93 or more. P(several) was re-calibrated at #436 on v2's wording: one sport's
    # two-exercise logs score 0.24 or less, and pain with a log or a list across two sports 0.43
    # or more. Two follow-up logs (0.24-0.29) and two same-sport days (0.29) fall under it too,
    # routed right: same-sport intents share one extraction. v1 can't take this value: it scores
    # pain with a log 0.24. Recorded in the `router_fast` baseline; change them only through
    # `/tune-prompt router_fast`.
    router_fast_multi_request_threshold: float = Field(default=0.3, ge=0, le=1)
    router_fast_intent_threshold: float = Field(default=0.85, ge=0, le=1)
    router_fast_sport_threshold: float = Field(default=0.9, ge=0, le=1)
    # Plausible sports (B23, #123): an athlete's sport with P(sport) at or above this stays in
    # play, and the athlete is asked only when two or more do. Dropping a sport they might have
    # meant files a session under the wrong one; keeping an unlikely one only costs a question,
    # so it leans low. Calibrated on `evals/datasets/router.yaml` at #123: sports a message
    # clearly rules out scored 0.07 or less, and the lowest sport it leaves in play 0.16, so
    # 0.1 sits in that gap. Recorded in the `router_fast` baseline; change it only through
    # `/tune-prompt router_fast`.
    router_fast_plausible_sport_floor: float = Field(default=0.1, ge=0, le=1)
    # P(yes) at or above this on a sport's own question (`SportPlugin.sure_log_question`, e.g.
    # climbing's drills, B56) makes a sure log that sport's (#984). A miss costs only the sport
    # question, a wrong pick a session filed under the wrong sport. At #984 eight of nine drills
    # scored 0.91 or more, a Polish hangboard log 0.44, and the highest near miss 0.20; 0.8 leans
    # to asking. Change it only through `/tune-prompt router_fast`.
    router_fast_sport_question_threshold: float = Field(default=0.8, ge=0, le=1)
