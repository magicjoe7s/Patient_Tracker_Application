"""Lossless ER APSO and inpatient-progress Markdown templates."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from icu_patient_tracker.domain.enums import SOAPDocumentType
from icu_patient_tracker.utils.diagnostic_text import DiagnosticTextEntry

INPUT_TOKEN = "#INPUT#"


@dataclass(frozen=True, slots=True)
class ERProblemEntry:
    title: str
    differential: str = ""
    assessment: str = ""


@dataclass(frozen=True, slots=True)
class ERRenderContext:
    patient_name: str
    calendar_date: date
    day_number: int
    problems: tuple[ERProblemEntry, ...] = ()
    diagnostics: tuple[DiagnosticTextEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class ParsedERDocument:
    problems: tuple[ERProblemEntry, ...] | None = None
    diagnostics: tuple[DiagnosticTextEntry, ...] | None = None


class ERDocumentMapper:
    """Render and conservatively parse the two ER document types."""

    def __init__(self, signature: Callable[[], str] | None = None) -> None:
        # Read at render time so a Settings change applies to the next new note.
        self._signature = signature or (lambda: "")

    def _signed_by(self) -> str:
        return " ".join(self._signature().split()) or INPUT_TOKEN

    def render(self, document_type: SOAPDocumentType, context: ERRenderContext) -> str:
        if document_type is SOAPDocumentType.ADMISSION:
            return self._render_apso(context)
        if document_type is SOAPDocumentType.PROGRESS:
            return self._render_progress(context)
        raise ValueError("ER templates support admission and progress documents only.")

    def parse(self, document_type: SOAPDocumentType, markdown: str) -> ParsedERDocument:
        if document_type is SOAPDocumentType.ADMISSION:
            return ParsedERDocument(
                problems=self._parse_problems(markdown, include_assessment=False),
                diagnostics=self._parse_apso_diagnostics(markdown),
            )
        if document_type is SOAPDocumentType.PROGRESS:
            return ParsedERDocument(
                problems=self._parse_problems(markdown, include_assessment=True),
                diagnostics=self._parse_progress_diagnostics(markdown),
            )
        raise ValueError("ER templates support admission and progress documents only.")

    def refresh(
        self,
        document_type: SOAPDocumentType,
        markdown: str,
        context: ERRenderContext,
        sections: tuple[str, ...],
    ) -> str:
        """Refresh recognized ER blocks while preserving all other clinician text."""
        if not markdown.strip():
            return self.render(document_type, context)
        allowed = {"problems", "diagnostics"}
        if not sections or set(sections) - allowed:
            raise ValueError("ER refresh sections must be problems and/or diagnostics.")
        newline = "\r\n" if "\r\n" in markdown else "\n"
        fresh = self.render(document_type, context)
        result = markdown
        if document_type is SOAPDocumentType.ADMISSION:
            if "problems" in sections:
                result = self._replace_between(
                    result,
                    r"^\*\*Problem list/differential diagnoses\*\*$",
                    r"^\*\*Clinical Assessment\*\*$",
                    self._between(
                        fresh,
                        "**Problem list/differential diagnoses**",
                        "**Clinical Assessment**",
                    ),
                    newline,
                )
            if "diagnostics" in sections:
                result = self._replace_between(
                    result,
                    r"^\*\*Diagnostics\*\*$",
                    r"^\*\*Therapies/Procedures\*\*$",
                    self._between(fresh, "**Diagnostics**", "**Therapies/Procedures**"),
                    newline,
                )
        else:
            if "problems" in sections:
                result = self._replace_between(
                    result,
                    r"^### Major Problems and working diagnoses\s*$",
                    r"^### Plan:\s*$",
                    self._between(
                        fresh,
                        "### Major Problems and working diagnoses",
                        "### Plan:",
                    ),
                    newline,
                )
            if "diagnostics" in sections:
                result = self._replace_plan_diagnostics(result, fresh, newline)
        return result

    def _render_apso(self, context: ERRenderContext) -> str:
        rendered_date = context.calendar_date.strftime("%m/%d/%Y")
        problems = self._apso_problem_lines(context.problems)
        diagnostics = self._apso_diagnostic_lines(context.diagnostics)
        return "\n".join(
            (
                f"## Assessment and Plan {rendered_date}",
                "**Problem list/differential diagnoses**",
                "---",
                *problems,
                "",
                "**Clinical Assessment**",
                "---",
                f"{context.patient_name} presented to NCSU SAER on {rendered_date} for #INPUT#.",
                "",
                "---",
                "",
                "",
                "**Diagnostics**",
                "---",
                *diagnostics,
                "",
                "**Pending diagnostics**",
                " - #INPUT#",
                "---",
                "",
                "**Therapies/Procedures**",
                "---",
                "",
                "- #INPUT#",
                "",
                "*Plan:* ",
                "#INPUT#[- /Discharge for monitoring at home /Hospitalization with "
                "transfer to #INPUT# /Euthanasia]",
                "",
                "**Next Steps to consider**",
                "- #INPUT# ",
                "",
                "**See Com Logs for Full Client Discussion**",
                "",
                "---",
                "",
                self._signed_by(),
            )
        )

    def _render_progress(self, context: ERRenderContext) -> str:
        rendered_date = context.calendar_date.strftime("%m/%d/%Y")
        problems = self._progress_problem_lines(context.problems)
        completed = self._diagnostic_bullets(context.diagnostics, completed=True)
        pending = self._diagnostic_bullets(context.diagnostics, completed=False)
        return "\n".join(
            (
                f"## ECC Inpatient Progress Note Day {context.day_number} "
                f"Hospitalization - {rendered_date}",
                "---",
                "",
                "### Major Problems and working diagnoses ",
                "",
                "Each Day, create an updated problem list. Do not copy forward from "
                "previous days. Only include active problems. Prioritize most "
                "life-threatening first. Limit to 3–5 major problems, then list "  # noqa: RUF001
                "additional active problems without assessments if needed. Assessment "
                "should be 1-3 sentences explaining your thoughts on the problem",
                "",
                *problems,
                "",
                "**Resolved Problems**",
                "",
                "---",
                "",
                "### Plan:",
                "*Therapeutic changes*",
                "- #INPUT# ",
                "*Diagnostic tests*",
                *completed,
                "*Pending diagnostics*",
                *pending,
                "*Benchmarks for discharge*",
                "- #INPUT# ",
                "",
                "---",
                "",
                "### Subjective ",
                "#INPUT# ",
                "",
                "---",
                "",
                "### Objective ",
                "- Temp: #INPUT# F, HR: #INPUT# bpm, RR: #INPUT# brpm, MM: Pink "
                "and Moist, CRT: <2 s ",
                "- Blood Pressure #INPUT#/#INPUT# (#INPUT#), Cuff size #INPUT#, "
                "#INPUT#[Location /right forelimb /left forelimb /right hindlimb "
                "/left hindlimb /tail] ",
                "- Weight change (%) over 24 hours: #INPUT# ",
                "- POCUS: #INPUT# ",
                "- [ ] Finances ",
                "",
                " ---",
                f"{self._signed_by()} {rendered_date}",
            )
        )

    @staticmethod
    def _apso_problem_lines(problems: tuple[ERProblemEntry, ...]) -> tuple[str, ...]:
        if not problems:
            return (
                "- **#INPUT#**",
                " - *DDx* - #INPUT#",
                "",
                "#INPUT#[**Additional active problems** /None /#INPUT#]",
            )
        first, *additional = problems
        lines = [f"- **{first.title}**", f" - *DDx* - {first.differential or INPUT_TOKEN}"]
        if additional:
            lines.extend(("", "**Additional active problems**"))
            lines.extend(f"- {item.title}" for item in additional)
        else:
            lines.extend(("", "#INPUT#[**Additional active problems** /None /#INPUT#]"))
        return tuple(lines)

    @staticmethod
    def _progress_problem_lines(problems: tuple[ERProblemEntry, ...]) -> tuple[str, ...]:
        if not problems:
            blocks: list[str] = []
            for _ in range(3):
                blocks.extend(
                    (
                        "- **#INPUT#**",
                        " - *DDx* - #INPUT#",
                        " - *Assessment* - #INPUT# ",
                        "",
                    )
                )
            return tuple(blocks[:-1])
        lines: list[str] = []
        for item in problems[:5]:
            lines.extend(
                (
                    f"- **{item.title}**",
                    f" - *DDx* - {item.differential or INPUT_TOKEN}",
                    f" - *Assessment* - {item.assessment or INPUT_TOKEN}",
                    "",
                )
            )
        if len(problems) > 5:
            lines.append("**Additional active problems**")
            lines.extend(f"- {item.title}" for item in problems[5:])
        return tuple(lines[:-1] if lines and not lines[-1] else lines)

    @staticmethod
    def _apso_diagnostic_lines(entries: tuple[DiagnosticTextEntry, ...]) -> tuple[str, ...]:
        extras = [
            f"- {item.title}" + (f" - {item.result}" if item.result else "")
            for item in entries
            if item.completed
        ]
        return (
            "- Big 4 BG #INPUT# PCV #INPUT# TS #INPUT# Lactate #INPUT#",
            "- Blood Pressure #INPUT#/#INPUT# (#INPUT#), Cuff size #INPUT#, "
            "#INPUT#[Location /right forelimb /left forelimb /right hindlimb "
            "/left hindlimb /tail] ",
            "- POCUS",
            " - (T): #INPUT#",
            " - (A): #INPUT#",
            "- Serum chemistry",
            " - #INPUT#",
            "- Complete blood count",
            " - #INPUT#",
            "- Radiographs - #INPUT# ",
            " - #INPUT#",
            *extras,
        )

    @staticmethod
    def _diagnostic_bullets(
        entries: tuple[DiagnosticTextEntry, ...], *, completed: bool
    ) -> tuple[str, ...]:
        values = tuple(item for item in entries if item.completed is completed)
        if not values:
            return ("- #INPUT# ",)
        return tuple(
            f"- {item.title}" + (f": {item.result}" if item.result else "") for item in values
        )

    @classmethod
    def _parse_problems(
        cls, markdown: str, *, include_assessment: bool
    ) -> tuple[ERProblemEntry, ...] | None:
        matches = list(
            re.finditer(r"^\s*-\s+\*\*(?!Additional active problems)(.+?)\*\*\s*$", markdown, re.M)
        )
        entries: list[ERProblemEntry] = []
        for index, match in enumerate(matches):
            title = match.group(1).strip()
            if INPUT_TOKEN in title or title in {"Diagnostics", "Pending diagnostics"}:
                continue
            end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
            block = markdown[match.end() : end]
            differential = cls._field(block, "DDx")
            assessment = cls._field(block, "Assessment") if include_assessment else ""
            entries.append(ERProblemEntry(title, differential, assessment))
        additional = cls._section_lines(
            markdown, "**Additional active problems**", ("**Resolved Problems**", "---")
        )
        for title in additional or ():
            if title and all(item.title.casefold() != title.casefold() for item in entries):
                entries.append(ERProblemEntry(title))
        if entries:
            return tuple(entries)
        return None if INPUT_TOKEN in markdown else ()

    @staticmethod
    def _field(block: str, label: str) -> str:
        match = re.search(rf"^\s*-\s+\*{re.escape(label)}\*\s*-\s*(.*?)\s*$", block, re.M | re.I)
        if match is None or INPUT_TOKEN in match.group(1):
            return ""
        return match.group(1).strip()

    @classmethod
    def _parse_apso_diagnostics(cls, markdown: str) -> tuple[DiagnosticTextEntry, ...] | None:
        completed = cls._section_lines(
            markdown, "**Diagnostics**", ("**Pending diagnostics**",)
        )
        pending = cls._section_lines(
            markdown, "**Pending diagnostics**", ("---", "**Therapies/Procedures**")
        )
        return cls._diagnostic_entries(completed, pending)

    @classmethod
    def _parse_progress_diagnostics(
        cls, markdown: str
    ) -> tuple[DiagnosticTextEntry, ...] | None:
        completed = cls._section_lines(
            markdown, "*Diagnostic tests*", ("*Pending diagnostics*",)
        )
        pending = cls._section_lines(
            markdown, "*Pending diagnostics*", ("*Benchmarks for discharge*",)
        )
        return cls._diagnostic_entries(completed, pending)

    @staticmethod
    def _diagnostic_entries(
        completed: tuple[str, ...] | None, pending: tuple[str, ...] | None
    ) -> tuple[DiagnosticTextEntry, ...] | None:
        if completed is None and pending is None:
            return None
        entries: list[DiagnosticTextEntry] = []
        for is_completed, values in ((True, completed or ()), (False, pending or ())):
            for value in values:
                if INPUT_TOKEN in value or value in {
                    "POCUS",
                    "Serum chemistry",
                    "Complete blood count",
                }:
                    continue
                title, separator, result = value.partition(":")
                entries.append(
                    DiagnosticTextEntry(
                        title.strip(),
                        is_completed,
                        result.strip() if separator else "",
                    )
                )
        return tuple(entries)

    @staticmethod
    def _section_lines(
        markdown: str, header: str, stops: tuple[str, ...]
    ) -> tuple[str, ...] | None:
        lines = markdown.splitlines()
        try:
            start = next(i for i, line in enumerate(lines) if line.strip() == header)
        except StopIteration:
            return None
        values: list[str] = []
        for line in lines[start + 1 :]:
            stripped = line.strip()
            if stripped in stops:
                break
            match = re.match(r"^-\s+(?!\*)(.+?)\s*$", stripped)
            if match and INPUT_TOKEN not in match.group(1) and not match.group(1).startswith("["):
                values.append(match.group(1).strip())
        return tuple(values)

    @staticmethod
    def _between(markdown: str, start: str, stop: str) -> str:
        before, marker, tail = markdown.partition(start)
        del before
        if not marker:
            return ""
        body, _, _ = tail.partition(stop)
        return start + body

    @staticmethod
    def _replace_between(
        markdown: str, start_pattern: str, stop_pattern: str, replacement: str, newline: str
    ) -> str:
        pattern = re.compile(
            rf"{start_pattern}.*?(?={stop_pattern})", re.M | re.S | re.I
        )
        return pattern.sub(replacement.rstrip("\r\n") + newline + newline, markdown, count=1)

    @staticmethod
    def _replace_plan_diagnostics(markdown: str, fresh: str, newline: str) -> str:
        pattern = re.compile(
            r"^\*Diagnostic tests\*.*?(?=^\*Benchmarks for discharge\*)",
            re.M | re.S | re.I,
        )
        fresh_match = pattern.search(fresh)
        if fresh_match is None:
            return markdown
        return pattern.sub(fresh_match.group(0).rstrip("\r\n") + newline, markdown, count=1)
