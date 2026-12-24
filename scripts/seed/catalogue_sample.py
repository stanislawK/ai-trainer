"""Offline gym catalogue sample for local development (ADR-0013, ADR-0031, #886).

Metadata fields match the pinned `exercises.json` commit in `Settings`. Instructions and steps
are concise hand-written EN/PL summaries so seeding needs no network download.
"""

from datetime import date

from ai_trainer.domain.exercises import ImportedCatalogue
from ai_trainer.domain.sports.gym.catalogue import (
    DATASET_SOURCE,
    CatalogueOverrides,
    DatasetPin,
    DatasetRow,
    build_catalogue,
)

_PIN = DatasetPin(
    commit="7455efae41b330c265e7cd4b78dfa848e7ce5ebd",
    fetched_on=date(2026, 10, 31),
)

SAMPLE_ROWS: tuple[DatasetRow, ...] = (
    DatasetRow(
        id="0025",
        name="barbell bench press",
        equipment="barbell",
        body_part="chest",
        target="pectorals",
        secondary_muscles=("triceps", "shoulders"),
        instructions={
            "en": "Lie flat on a bench, lower the barbell to mid-chest, and press back up.",
            "pl": "Połóż się na ławce, opuść sztangę na środek klatki i wyciśnij w górę.",
        },
        instruction_steps={
            "en": (
                "Plant your feet and grip the bar slightly wider than shoulder width.",
                "Lower the bar under control to your lower chest.",
                "Press the bar up until your arms are extended without locking hard.",
            ),
            "pl": (
                "Postaw stopy stabilnie i chwyć sztangę nieco szerzej niż barki.",
                "Kontrolowanie opuść sztangę do dolnej części klatki piersiowej.",
                "Wyciśnij sztangę w górę do wyprostu ramion.",
            ),
        },
    ),
    DatasetRow(
        id="0027",
        name="barbell bent over row",
        equipment="barbell",
        body_part="back",
        target="upper back",
        secondary_muscles=("biceps", "forearms"),
        instructions={
            "en": "Hinge at the hips with a flat back and pull the barbell to your lower ribs.",
            "pl": "Pochyl tułów z prostymi plecami i przyciągnij sztangę do dolnych żeber.",
        },
        instruction_steps={
            "en": (
                "Hold the barbell with an overhand grip and hinge forward about 45 degrees.",
                "Pull your elbows back to bring the bar toward your torso.",
                "Lower the bar slowly while keeping your back flat.",
            ),
            "pl": (
                "Chwyć sztangę nachwytem i pochyl tułów pod kątem około 45 stopni.",
                "Cofnij łokcie, przyciągając sztangę do tułowia.",
                "Powoli opuść sztangę, utrzymując proste plecy.",
            ),
        },
    ),
    DatasetRow(
        id="0032",
        name="barbell deadlift",
        equipment="barbell",
        body_part="upper legs",
        target="glutes",
        secondary_muscles=("hamstrings", "lower back"),
        instructions={
            "en": "Stand with mid-foot under the bar, brace, and lift by driving hips forward.",
            "pl": "Stań ze stopami pod sztangą, napnij brzuch i podnieś ją, prostując biodra.",
        },
        instruction_steps={
            "en": (
                "Grip the bar just outside your shins and pull slack out with a neutral spine.",
                "Drive through the floor while keeping the bar close to your legs.",
                "Stand tall at the top, then hinge hips back to lower the bar.",
            ),
            "pl": (
                "Chwyć sztangę tuż przy goleniach i ustaw neutralny kręgosłup.",
                "Odepchnij się od podłogi, prowadząc sztangę blisko nóg.",
                "Wyprostuj się na górze, a potem opuść sztangę, cofając biodra.",
            ),
        },
    ),
    DatasetRow(
        id="0043",
        name="barbell full squat",
        equipment="barbell",
        body_part="upper legs",
        target="glutes",
        secondary_muscles=("quadriceps", "hamstrings", "calves", "core"),
        instructions={
            "en": "Rest the barbell across your upper back, squat down deeply, and stand up.",
            "pl": "Ułóż sztangę na górnej części pleców, wykonaj głęboki przysiad i wstań.",
        },
        instruction_steps={
            "en": (
                "Set your feet shoulder width apart and brace your core before descending.",
                "Sit down between your hips until thighs pass parallel.",
                "Drive upward through the mid-foot to return to standing.",
            ),
            "pl": (
                "Ustaw stopy na szerokość barków i napnij korpus przed zejściem.",
                "Opuść biodra nisko, aż uda znajdą się poniżej poziomu.",
                "Wstań dynamicznie, naciskając całą stopą na podłoże.",
            ),
        },
    ),
    DatasetRow(
        id="0652",
        name="pull-up",
        equipment="body weight",
        body_part="back",
        target="lats",
        secondary_muscles=("biceps", "forearms"),
        instructions={
            "en": "Hang from a bar with an overhand grip and pull your chin above the bar.",
            "pl": "Zawiśnij na drążku nachwytem i podciągnij się, unosząc brodę nad drążek.",
        },
        instruction_steps={
            "en": (
                "Start from a controlled hang with shoulders engaged.",
                "Pull your chest toward the bar by driving elbows down.",
                "Lower smoothly back to full arm extension.",
            ),
            "pl": (
                "Rozpocznij ze stabilnego zwisu z aktywnymi łopatkami.",
                "Przyciągnij klatkę do drążka, prowadząc łokcie w dół.",
                "Płynnie opuść ciało do pełnego wyprostu ramion.",
            ),
        },
    ),
    DatasetRow(
        id="0662",
        name="push-up",
        equipment="body weight",
        body_part="chest",
        target="pectorals",
        secondary_muscles=("triceps", "deltoids", "core"),
        instructions={
            "en": "Hold a straight-body plank, lower your chest near the floor, and push back up.",
            "pl": "Utrzymuj proste ciało w podporze, opuść klatkę blisko podłogi i odepchnij się.",
        },
        instruction_steps={
            "en": (
                "Place hands under your shoulders and squeeze glutes and core.",
                "Bend your elbows to lower your torso in one straight line.",
                "Press the floor away until arms are extended.",
            ),
            "pl": (
                "Ustaw dłonie pod barkami i napnij pośladki oraz brzuch.",
                "Ugnij łokcie, opuszczając tułów w jednej linii.",
                "Odepchnij się od podłogi do pełnego wyprostu ramion.",
            ),
        },
    ),
)

SAMPLE_KEYS: frozenset[tuple[str, str]] = frozenset((DATASET_SOURCE, row.id) for row in SAMPLE_ROWS)


class OfflineCatalogueSampleSource:
    """Implements `ExerciseCatalogueSourcePort` from the built-in offline sample rows."""

    async def load(self) -> ImportedCatalogue:
        return build_catalogue(
            SAMPLE_ROWS,
            overrides=CatalogueOverrides(),
            extras=(),
            pin=_PIN,
        )
