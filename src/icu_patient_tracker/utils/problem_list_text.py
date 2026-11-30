"""Parse and render the compact bulleted running-problem editor."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProblemListEntry:
    """One problem title and its freeform supporting-detail lines."""

    title: str
    description: str = ""


_NUMBERED = re.compile(r"^\s*\d+[.)]\s+(.+?)\s*$")
_TOP_LEVEL_BULLET = re.compile(r"^[-*•]\s+(.+?)\s*$")
_NESTED_BULLET = re.compile(r"^\s+[-*•]\s+(.+?)\s*$")
_INDENTED_TEXT = re.compile(r"^\s+(.+?)\s*$")
_DETAIL_MARKER = re.compile(r"^(?:[-*+•]|\d+[.)])\s+(.+?)\s*$")


def normalize_problem_detail(line: str) -> str:
    """Remove one pasted list marker and normalize only its surrounding whitespace."""
    value = line.strip()
    marker = _DETAIL_MARKER.match(value)
    return (marker.group(1) if marker is not None else value).strip()


def normalized_problem_details(description: str) -> tuple[str, ...]:
    """Return non-empty supporting lines without embedded list formatting."""
    return tuple(
        detail
        for line in description.splitlines()
        if (detail := normalize_problem_detail(line))
    )


def render_problem_list(entries: tuple[ProblemListEntry, ...]) -> str:
    """Render top-level bullets with indented supporting details."""
    lines: list[str] = []
    for entry in entries:
        lines.append(f"• {entry.title.strip()}")
        lines.extend(f"   • {detail}" for detail in normalized_problem_details(entry.description))
    return "\n".join(lines)


def parse_problem_list(text: str) -> tuple[ProblemListEntry, ...]:
    """Parse bulleted text while retaining compatibility with numbered drafts."""
    entries: list[ProblemListEntry] = []
    details: list[str] = []

    def finish() -> None:
        nonlocal details
        if entries and details:
            current = entries[-1]
            entries[-1] = ProblemListEntry(current.title, "\n".join(details))
        details = []

    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.strip() in {"•", "-", "*"}:
            continue
        numbered = _NUMBERED.match(raw_line)
        legacy = _TOP_LEVEL_BULLET.match(raw_line)
        nested = _NESTED_BULLET.match(raw_line)
        indented = _INDENTED_TEXT.match(raw_line)
        if numbered or legacy:
            finish()
            title = (numbered or legacy).group(1).strip()  # type: ignore[union-attr]
            if title:
                entries.append(ProblemListEntry(title))
        elif nested and entries:
            details.append(normalize_problem_detail(nested.group(1)))
        elif indented and entries:
            details.append(normalize_problem_detail(indented.group(1)))
        else:
            finish()
            entries.append(ProblemListEntry(raw_line.strip()))
    finish()
    return tuple(entry for entry in entries if entry.title)
