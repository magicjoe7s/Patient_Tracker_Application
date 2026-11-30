"""Recognize Sandbox checkboxes without interpreting notes or fenced code as tasks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from icu_patient_tracker.utils.task_input import TaskInput, parse_task_input

_CHECKBOX = re.compile(r"^\s*-\s*\[(?P<marker>[ xX])\]\s*(?P<body>.*?)\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


@dataclass(frozen=True, slots=True)
class SandboxCheckbox:
    line_number: int
    marker_position: int
    checked: bool
    task: TaskInput


def task_identity(title: str) -> str:
    return " ".join(title.casefold().split())


def sandbox_checkboxes(text: str) -> tuple[SandboxCheckbox, ...]:
    entries: list[SandboxCheckbox] = []
    fence_character = ""
    fence_length = 0
    for number, line in enumerate(text.splitlines(), start=1):
        fence = _FENCE.match(line)
        if fence is not None:
            marker = fence.group(1)
            if not fence_character:
                fence_character, fence_length = marker[0], len(marker)
            elif marker[0] == fence_character and len(marker) >= fence_length:
                fence_character = ""
            continue
        if fence_character:
            continue
        match = _CHECKBOX.match(line)
        if match is None or "#INPUT#" in match.group("body").upper():
            continue
        try:
            values = parse_task_input(match.group("body"), discard_invalid_reminder=True)
        except ValueError:
            continue
        entries.append(
            SandboxCheckbox(number, match.start("marker"), match.group("marker") != " ", values)
        )
    return tuple(entries)


def set_sandbox_checkbox(text: str, title: str, *, checked: bool) -> str:
    """Change only matching checkbox characters, preserving all other text and line endings."""
    lines = text.splitlines(keepends=True)
    for entry in sandbox_checkboxes(text):
        if task_identity(entry.task.title) != task_identity(title):
            continue
        index = entry.line_number - 1
        position = entry.marker_position
        lines[index] = (
            lines[index][:position] + ("x" if checked else " ") + lines[index][position + 1 :]
        )
    return "".join(lines)
