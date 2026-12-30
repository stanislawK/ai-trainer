"""Form field parsing for the draft edit form (`activities.0.sets.1.reps`, #158, #398)."""

from collections.abc import Iterable

from pydantic import JsonValue

# An edit form posts at most this many rows of one list, e.g. a climbing session's climbs. It is
# Starlette's limit on a form's fields: a longer form is a 400, so no row is dropped unseen (#978).
_MAX_FORM_ROWS = 1000
# An edit form posts at most this many sets of one exercise (a gym exercise's `MAX_SETS`).
_MAX_FORM_SETS = 100
_COPIED_FIELDS = frozenset({"sets", "reps", "load", "band", "excluded"})


def parse_copied_form(
    pairs: Iterable[tuple[str, object]],
) -> tuple[dict[str, str], frozenset[int]]:
    """Extract `copied.<i>.{sets,reps,load,band,excluded}` raw strings and excluded indices
    from a copied draft's confirm form (ticket #955)."""
    values: dict[str, str] = {}
    excluded: set[int] = set()
    for key, value in pairs:
        if not isinstance(value, str) or not key.startswith("copied."):
            continue
        parts = key.split(".")
        if len(parts) != 3 or parts[2] not in _COPIED_FIELDS:
            continue
        index = _row_index(parts[1], _MAX_FORM_ROWS)
        if index is None:
            continue
        values[key] = value
        if parts[2] == "excluded" and value == "1":
            excluded.add(index)
    return values, frozenset(excluded)


def form_changes(pairs: Iterable[tuple[str, str]]) -> dict[str, JsonValue]:
    """The edit form's fields as the plugin's edit reads them (ticket #158): `rpe` stays a
    field, and `activities.0.count` becomes the `count` of row 0 of `activities`. A row that
    has its own rows, `activities.0.sets.1.reps`, nests them the same way under that row's
    `sets` (ticket #398), in position order with any gap closed. A key that is none of these,
    or a row past the form's limit, is dropped."""
    changes: dict[str, JsonValue] = {}
    rows: dict[str, dict[int, dict[str, JsonValue]]] = {}
    sets: dict[tuple[str, int], dict[int, dict[str, JsonValue]]] = {}
    for key, value in pairs:
        parts = key.split(".")
        if len(parts) == 1:
            changes[key] = value
        elif len(parts) == 3 and _row_index(parts[1], _MAX_FORM_ROWS) is not None:
            rows.setdefault(parts[0], {}).setdefault(int(parts[1]), {})[parts[2]] = value
        elif len(parts) == 5 and _is_set_key(parts):
            row = sets.setdefault((parts[0], int(parts[1])), {})
            row.setdefault(int(parts[3]), {})[parts[4]] = value
    for (name, index), by_position in sets.items():
        rows.setdefault(name, {}).setdefault(index, {})["sets"] = [
            by_position[position] for position in sorted(by_position)
        ]
    for name, by_index in rows.items():
        changes[name] = [by_index.get(index, {}) for index in range(max(by_index) + 1)]
    return changes


def _row_index(text: str, limit: int) -> int | None:
    return int(text) if text.isdigit() and int(text) < limit else None


def _is_set_key(parts: list[str]) -> bool:
    """`activities.<row>.sets.<position>.<field>`, within the form's limits."""
    return (
        parts[2] == "sets"
        and _row_index(parts[1], _MAX_FORM_ROWS) is not None
        and _row_index(parts[3], _MAX_FORM_SETS) is not None
    )
