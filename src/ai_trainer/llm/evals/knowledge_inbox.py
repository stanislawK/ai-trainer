"""The owner's local excerpts of approved documents (`evals/knowledge/inbox/`, gitignored, ADR-0043
*Decision* 4), which the plan sets read in place of a case's own synthetic passages when there are
any for its sport."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from ai_trainer.llm.evals.answer_fixtures import PassageFixture
from ai_trainer.llm.evals.smoke import KnowledgeSource, KnowledgeSourceMode, SmokeError


class _InboxFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sport: Literal["climbing", "cycling", "gym"]
    passages: list[PassageFixture]


@dataclass(frozen=True, slots=True)
class CasePassages:
    """The passages one case runs on, and whether they are the owner's."""

    passages: Sequence[PassageFixture]
    from_inbox: bool = False

    @property
    def mode(self) -> KnowledgeSourceMode:
        return "real_inbox" if self.from_inbox else "synthetic_fallback"


def _where(error: ValidationError) -> str:
    """What is wrong and where, without the document's text."""
    return "; ".join(
        f"{'.'.join(str(part) for part in found['loc'])}: {found['type']}"
        for found in error.errors(include_input=False)
    )


def read_inbox(inbox: Path) -> dict[str, list[PassageFixture]]:
    """Each sport's excerpts, in file order. A file that can't be read stops the run, because a
    quiet fallback would pass for a check on real documents."""
    found: dict[str, list[PassageFixture]] = {}
    for path in sorted(inbox.glob("[!.]*")):
        try:
            if path.suffix != ".yaml":
                raise SmokeError(f"{path.name}: the knowledge inbox takes .yaml files only")
            excerpt = _InboxFile.model_validate(yaml.safe_load(path.read_text()))
        except yaml.YAMLError:
            # Its message quotes the document.
            raise SmokeError(f"{path.name}: not valid YAML") from None
        except ValidationError as error:
            raise SmokeError(f"{path.name}: {_where(error)}") from None
        found.setdefault(excerpt.sport, []).extend(excerpt.passages)
    return found


def case_passages(
    own: Sequence[PassageFixture],
    excerpts: Mapping[str, Sequence[PassageFixture]],
    sport_id: str | None,
    *,
    limit: int,
) -> CasePassages:
    """The sport's excerpts, else the case's own passages. The in-memory search answers every
    query alike, so only the first `limit` are ever read."""
    real = excerpts.get(sport_id, ()) if sport_id is not None else ()
    return CasePassages((real or own)[:limit], from_inbox=bool(real))


def knowledge_source(cases: Sequence[CasePassages]) -> KnowledgeSource:
    """Whose passages a set runs on, and from how many sources: real ones when any case reads
    the inbox."""
    real = any(case.from_inbox for case in cases)
    titles = {p.title for case in cases if case.from_inbox == real for p in case.passages}
    return KnowledgeSource(
        mode="real_inbox" if real else "synthetic_fallback", source_count=len(titles)
    )
