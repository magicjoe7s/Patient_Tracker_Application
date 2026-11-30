"""Small explicit veterinary search dictionary; expansions never alter saved charts.

References and deliberate exclusions are documented in docs/MasterSearch.md.
"""

from __future__ import annotations

import re
from functools import lru_cache

MEDICAL_SYNONYMS = (
    ("AKI", "acute kidney injury"),
    ("CKD", "chronic kidney disease"),
    ("CHF", "congestive heart failure"),
    ("DKA", "diabetic ketoacidosis"),
    ("GDV", "gastric dilatation volvulus", "gastric dilation volvulus",
     "gastric dilation and volvulus"),
    ("IMHA", "immune mediated hemolytic anemia", "immune mediated haemolytic anaemia"),
    ("UTI", "urinary tract infection"),
)


def normalize_term(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


@lru_cache(maxsize=2048)
def synonym_variants(text: str) -> tuple[str, ...]:
    normalized = normalize_term(text)
    for group in MEDICAL_SYNONYMS:
        if normalized in {normalize_term(alias) for alias in group}:
            return tuple(alias for alias in group if normalize_term(alias) != normalized)
    return ()


def is_medical_abbreviation(text: str) -> bool:
    return text.casefold() in {group[0].casefold() for group in MEDICAL_SYNONYMS}
