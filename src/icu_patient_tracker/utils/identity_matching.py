"""Match edited free-text lines back to the records they came from.

Two-way SOAP sync turns lines of text back into problems and devices. Matching purely
by position meant that inserting a line above existing ones shifted every record down
by one, attaching each problem's plan, assessment, and notes to the wrong title. This
module matches by identity instead:

1. exact text (then case/space-insensitive) matches claim their record first;
2. remaining lines claim the most similar remaining record (a rename or an edited
   title), best pairs first, above a similarity threshold;
3. if exactly one line and one record are still unclaimed, that is treated as a rename;
4. anything still unclaimed is a new line (create) or a removed record (delete).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from difflib import SequenceMatcher

RENAME_THRESHOLD = 0.6


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split())


def similarity(left: str, right: str) -> float:
    """Return 0..1 likeness; an extended or shortened title counts as similar."""
    a, b = _normalize(left), _normalize(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    shorter, longer = sorted((a, b), key=len)
    if longer.startswith(shorter) and (
        len(longer) == len(shorter) or not longer[len(shorter)].isalnum()
    ):
        return 0.9
    return SequenceMatcher(None, a, b).ratio()


def match_lines[T](
    lines: Sequence[str],
    records: Sequence[T],
    text_of: Callable[[T], str],
    *,
    threshold: float = RENAME_THRESHOLD,
) -> list[T | None]:
    """Assign each line at most one record; ``None`` means the line is new."""
    assignment: list[T | None] = [None] * len(lines)
    free = list(records)

    for exact in (
        lambda line, record: text_of(record) == line,
        lambda line, record: _normalize(text_of(record)) == _normalize(line),
    ):
        for index, line in enumerate(lines):
            if assignment[index] is not None:
                continue
            match = next((record for record in free if exact(line, record)), None)
            if match is not None:
                assignment[index] = match
                free.remove(match)

    pairs = sorted(
        (
            (similarity(line, text_of(record)), index, position)
            for index, line in enumerate(lines)
            if assignment[index] is None
            for position, record in enumerate(free)
        ),
        key=lambda item: (-item[0], item[1], item[2]),
    )
    claimed: set[int] = set()
    for score, index, position in pairs:
        if score < threshold:
            break
        if assignment[index] is None and position not in claimed:
            assignment[index] = free[position]
            claimed.add(position)
    free = [record for position, record in enumerate(free) if position not in claimed]

    unmatched = [index for index, value in enumerate(assignment) if value is None]
    if len(unmatched) == 1 and len(free) == 1:
        assignment[unmatched[0]] = free[0]
    return assignment
