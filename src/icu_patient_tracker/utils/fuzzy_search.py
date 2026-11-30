"""Conservative token matching for misspellings in queries or stored text."""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)


def text_match_rank(values: Iterable[str], query: str) -> int | None:
    """Return 0 for literal matches, 1 for typo matches, and None for no match.

    All query words must match. Numeric identifiers and words of three or fewer
    letters require literal matches; longer words allow limited edit distance.
    """
    text = "\n".join(values).casefold()
    query = query.casefold().strip()
    if not query or query in text:
        return 0
    terms = _WORDS.findall(query)
    if not terms:
        return None
    words: set[str] | None = None
    approximate = False
    for term in terms:
        if term in text:
            continue
        if len(term) < 4 or not term.isalpha():
            return None
        if words is None:
            words = set(_WORDS.findall(text))
        limit = 1 if len(term) < 8 else 2
        if not any(
            word.isalpha() and abs(len(word) - len(term)) <= limit
            and _within_edits(term, word, limit)
            for word in words
        ):
            return None
        approximate = True
    return int(approximate)


@lru_cache(maxsize=32768)
def _within_edits(left: str, right: str, limit: int) -> bool:
    """Bounded edit distance including adjacent transposed letters."""
    if left == right:
        return True
    previous = list(range(len(right) + 1))
    before_previous = previous
    for i, letter in enumerate(left, 1):
        current = [i] + [limit + 1] * len(right)
        for j in range(max(1, i - limit), min(len(right), i + limit) + 1):
            current[j] = min(
                current[j - 1] + 1, previous[j] + 1,
                previous[j - 1] + (letter != right[j - 1]),
            )
            if i > 1 and j > 1 and letter == right[j - 2] and left[i - 2] == right[j - 1]:
                current[j] = min(current[j], before_previous[j - 2] + 1)
        if min(current) > limit:
            return False
        before_previous, previous = previous, current
    return previous[-1] <= limit
