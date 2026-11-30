"""Typos can be in the query or the chart without broadening short terms or IDs."""

import pytest

from icu_patient_tracker.utils.fuzzy_search import text_match_rank


@pytest.mark.parametrize(("text", "query", "expected"), [
    ("Pancreatitis", "pancreat", 0),
    ("Pancreatitis", "pancreatits", 1),
    ("Pancreatits", "pancreatitis", 1),
    ("Pancreatitis", "pancreaittis", 1),
    ("Pneumonia", "pnuemonia", 1),
    ("Canine with pancreatits", "canine pancreatitis", 1),
    ("Canine with pancreatitis", "canine pancreat", 0),
    ("Canine with pancreatitis", "feline pancreatitis", None),
    ("MRN 123456", "123465", None),
    ("AKI", "AKJ", None),
    ("Routine visit", "pancreatitis", None),
])
def test_typo_matching_limits(text, query, expected):
    assert text_match_rank([text], query) == expected
