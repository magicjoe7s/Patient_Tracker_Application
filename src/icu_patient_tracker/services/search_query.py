"""Parse patient search shortcuts without interpreting input as executable code."""

from __future__ import annotations

import re
from dataclasses import dataclass

from icu_patient_tracker.domain.enums import AdmissionStatus, CareMode

FIELDS = {
    "name": "name", "mrn": "mrn", "id": "mrn", "species": "species",
    "problem": "problem", "problems": "problem", "summary": "summary",
    "oneliner": "summary", "text": "text", "chart": "text",
    "assessment": "assessment", "soap": "soap", "sandbox": "sandbox",
    "mode": "mode", "status": "status",
}
MODES = {"icu": CareMode.ICU, "er": CareMode.ER, "inpatient": CareMode.HOSPITALIST,
         "hospitalist": CareMode.HOSPITALIST}
STATUSES = {status.value: status for status in AdmissionStatus} | {
    "active": AdmissionStatus.ADMITTED, "home": AdmissionStatus.DISCHARGED,
    "imc": AdmissionStatus.TRANSFERRED, "death": AdmissionStatus.DECEASED,
}
_TOKEN = re.compile(r'(?:(?P<field>[a-zA-Z][\w-]*):)?(?:"(?P<phrase>[^"]*)"|(?P<word>[^\s"]+))')


class SearchQueryError(ValueError):
    """A shortcut cannot yet be evaluated (including an unfinished quote)."""


@dataclass(frozen=True, slots=True)
class SearchTerm:
    field: str
    value: str
    literal: bool = False


def parse_search_query(query: str) -> tuple[SearchTerm, ...]:
    terms = []
    position = 0
    while position < len(query):
        if query[position].isspace():
            position += 1
            continue
        match = _TOKEN.match(query, position)
        if match is None:
            raise SearchQueryError('Finish the quoted phrase with a closing ".')
        field = (match.group("field") or "text").casefold()
        value = match.group("phrase") if match.group("phrase") is not None else match.group("word")
        if field not in FIELDS:
            raise SearchQueryError(f"Unknown shortcut '{field}:'. Choose Search help for examples.")
        if not value or (":" in value and match.group("phrase") is None):
            raise SearchQueryError(f"Enter a value after {field}: (quote phrases with spaces).")
        if match.end() < len(query) and not query[match.end()].isspace():
            raise SearchQueryError("Separate search terms with spaces.")
        field = FIELDS[field]
        if field == "mode" and value.casefold() not in MODES:
            raise SearchQueryError("Use mode:ER, mode:ICU, or mode:Inpatient.")
        if field == "status" and value.casefold() not in STATUSES:
            raise SearchQueryError(
                "Use status:admitted, transferred, discharged, deceased, or archived."
            )
        terms.append(SearchTerm(field, value, match.group("phrase") is not None))
        position = match.end()
    return tuple(terms)
