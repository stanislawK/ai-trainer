"""The athlete's machines (B49, ADR-0037): one per athlete across gyms, written only when the
athlete confirms a draft, through the gym's `ActivityStore` (invariant 6)."""

from uuid import UUID


class UnknownMachineError(Exception):
    """A draft names a `machine_id` the athlete doesn't have: another athlete's, or one deleted
    since the draft was made (ticket #676). The confirm writes nothing."""

    def __init__(self, machine_id: UUID) -> None:
        super().__init__(f"no machine {machine_id} for this athlete")
        self.machine_id = machine_id


def suffixed(label: str, taken: set[str]) -> str:
    """The first of `label`, `label 2`, `label 3`, … whose lowercase isn't in `taken`, as the
    label key `(user_id, lower(label))` compares them (ADR-0037)."""
    candidate, n = label, 1
    while candidate.lower() in taken:
        n += 1
        candidate = f"{label} {n}"
    return candidate
