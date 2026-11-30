"""Parse read-only Markdown copied from the rounds scribe."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

_FIELD = re.compile(r"^\s{2,}(Status|Treatments & Meds|Plan|Updates):\s*(.*)$")
_SERVICE = re.compile(r"^[A-Z][A-Z ]+$")


@dataclass(frozen=True, slots=True)
class ScribePatientBlock:
    """One patient section parsed without changing the pasted source."""

    source_order: int
    service: str
    patient_name: str
    header_details: tuple[str, ...]
    status: str
    treatments: str
    plan: tuple[str, ...]
    updates: str
    raw_text: str

    @property
    def canonical_markdown(self) -> str:
        lines = [f"## {self.patient_name}", "", f"**Service:** {self.service.title()}"]
        if self.header_details:
            lines.append(f"**Scribe header:** {' · '.join(self.header_details)}")
        sections: tuple[tuple[str, str | tuple[str, ...]], ...] = (
            ("Status", self.status),
            ("Treatments & Meds", self.treatments),
            ("Plan", self.plan),
            ("Updates", self.updates),
        )
        for heading, value in sections:
            if not value:
                continue
            lines.extend(("", f"### {heading}"))
            if isinstance(value, tuple):
                lines.extend(f"- {item}" for item in value)
            else:
                lines.append(value)
        return "\n".join(lines).strip()


@dataclass(frozen=True, slots=True)
class ScribeRoundsDocument:
    """Immutable parse result retaining the exact source text and fingerprint."""

    title: str
    source_text: str
    source_hash: str
    patients: tuple[ScribePatientBlock, ...]


def normalize_patient_name(value: str) -> str:
    """Normalize punctuation and spacing only for conservative exact matching."""
    return " ".join(re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE).casefold().split())


def parse_scribe_rounds(value: str) -> ScribeRoundsDocument:
    """Parse the copied document while preserving every original byte as text."""
    source = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not source:
        raise ValueError("Paste the scribe rounds before analyzing them.")
    lines = source.splitlines()
    title = lines[0].strip().lstrip("# ") or "Scribe rounds"
    service = "UNASSIGNED"
    blocks: list[ScribePatientBlock] = []
    index = 1
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped and _SERVICE.fullmatch(stripped):
            service = stripped
            index += 1
            continue
        if not stripped.startswith("• "):
            index += 1
            continue
        start = index
        header = stripped[2:].strip()
        index += 1
        field_values: dict[str, str] = {}
        active_field: str | None = None
        while index < len(lines):
            candidate = lines[index]
            candidate_stripped = candidate.strip()
            if candidate_stripped.startswith("• ") or (
                candidate_stripped and _SERVICE.fullmatch(candidate_stripped)
            ):
                break
            match = _FIELD.match(candidate)
            if match:
                active_field = match.group(1)
                field_values[active_field] = match.group(2).strip()
            elif active_field is not None and candidate_stripped:
                field_values[active_field] = (
                    f"{field_values[active_field]} {candidate_stripped}"
                ).strip()
            index += 1
        parts = tuple(part.strip() for part in header.split(" — "))
        name = parts[0] if parts else header
        plan = tuple(
            item.strip() for item in field_values.get("Plan", "").split(";") if item.strip()
        )
        blocks.append(
            ScribePatientBlock(
                source_order=len(blocks),
                service=service,
                patient_name=name,
                header_details=parts[1:],
                status=field_values.get("Status", ""),
                treatments=field_values.get("Treatments & Meds", ""),
                plan=plan,
                updates=field_values.get("Updates", ""),
                raw_text="\n".join(lines[start:index]).strip(),
            )
        )
    if not blocks:
        raise ValueError("No patient bullet sections were found in the pasted rounds.")
    return ScribeRoundsDocument(
        title=title,
        source_text=source,
        source_hash=hashlib.sha256(source.encode("utf-8")).hexdigest(),
        patients=tuple(blocks),
    )
