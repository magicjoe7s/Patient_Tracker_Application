"""Lossless canonical SOAP Markdown rendering and conservative parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta

from icu_patient_tracker.utils.diagnostic_text import DiagnosticTextEntry, parse_diagnostic_text
from icu_patient_tracker.utils.problem_list_text import normalize_problem_detail

INPUT_TOKEN = "#INPUT#"
# Leading bullet markers typed by the user (e.g. "- ", "* ", "• ", or stacked "• - ").
_USER_BULLET_PREFIX = re.compile(r"^\s*(?:[-*+•◦▪‣]\s+)+")


@dataclass(frozen=True, slots=True)
class SOAPDiagnosticResult:
    """One display-only diagnostic checklist row."""

    title: str
    result_text: str = ""
    completed: bool = False


@dataclass(frozen=True, slots=True)
class SOAPRenderContext:
    """Canonical structured values used by the pure Markdown renderer."""

    day_number: int
    calendar_date: date
    code_status: str
    clinical_trend: str
    interval_start_time: str = INPUT_TOKEN
    hospitalization_day: int | None = None
    one_liner: str = ""
    problems: tuple[str, ...] = ()
    physical_examination: str = ""
    diagnostic_summary: str = ""
    diagnostic_results: tuple[SOAPDiagnosticResult, ...] = ()
    treatment_changes: str = ""
    instrumentation: tuple[str, ...] = ()
    device_output_labels: tuple[str, ...] = ()
    assessment: str = ""
    daytime_resident: str = ""
    overnight_resident: str = ""
    faculty: str = ""


@dataclass(frozen=True, slots=True)
class ParsedSOAP:
    """Recognized SOAP values; missing headings remain distinguishable from empty sections."""

    code_status: str | None = None
    clinical_trend: str | None = None
    one_liner: str | None = None
    problems: tuple[str, ...] | None = None
    physical_examination: str | None = None
    diagnostic_summary: str | None = None
    diagnostic_entries: tuple[DiagnosticTextEntry, ...] | None = None
    diagnostic_plain_entries: tuple[DiagnosticTextEntry, ...] = ()
    treatment_changes: str | None = None
    instrumentation: tuple[str, ...] | None = None
    assessment: str | None = None
    daytime_resident: str | None = None
    overnight_resident: str | None = None
    faculty: str | None = None


class LegacySOAPMapper:
    """Render and parse the tracker reference template without destructive rewrites."""

    _PROBLEM_HEADER = re.compile(r"^##\s*\*\*Problem list\*\*\s*$", re.IGNORECASE)
    _EXAM_HEADER = re.compile(
        r"^##\s*\*\*(?:Pertinent Exam Findings|Vitals/PE)\*\*\s*$", re.IGNORECASE
    )
    _DIAGNOSTIC_HEADER = re.compile(r"^\*\*Diagnostic Summary\*\*\s*$", re.IGNORECASE)
    _TREATMENT_HEADER = re.compile(r"^\*\*Treatment changes\*\*\s*$", re.IGNORECASE)
    _INSTRUMENTATION_HEADER = re.compile(r"^\*\*(?:Instrumentation|Lines):\*\*\s*$", re.IGNORECASE)
    _INS_OUT_HEADER = re.compile(r"^\*\*Ins/Out:\*\*\s*$", re.IGNORECASE)
    _ASSESSMENT_HEADER = re.compile(r"^##\s*\*\*Assessment\*\*\s*$", re.IGNORECASE)
    _AM_COLON = re.compile(r"^\*\*AM:\*\*\s*$", re.IGNORECASE)
    _PM_COLON = re.compile(r"^\*\*PM:\*\*\s*$", re.IGNORECASE)
    _AM = re.compile(r"^\*\*AM\*\*\s*$", re.IGNORECASE)
    _PM = re.compile(r"^\*\*PM\*\*\s*$", re.IGNORECASE)
    _AM_ITALIC = re.compile(r"^\*AM\*\s*$", re.IGNORECASE)
    _PM_ITALIC = re.compile(r"^\*PM\*\s*$", re.IGNORECASE)

    def render(self, context: SOAPRenderContext) -> str:
        """Create a complete canonical document following the reference section order."""
        next_date = context.calendar_date + timedelta(days=1)
        diagnostic_lines = self._diagnostic_result_lines(context.diagnostic_results)
        diagnostic_summary = (
            self._text_bullets(context.diagnostic_summary)
            if context.diagnostic_summary.strip() or not diagnostic_lines
            else []
        )
        hospitalization_day = (
            str(context.hospitalization_day)
            if context.hospitalization_day is not None
            else str(context.day_number)
        )
        lines = [
            f"# Day {hospitalization_day} ICU hospitalization "
            f"{context.interval_start_time.strip() or INPUT_TOKEN} "
            f"{context.calendar_date:%m/%d/%Y} - 9a {next_date:%m/%d/%Y}",
            f"**Code Status:** {context.code_status.strip() or INPUT_TOKEN}",
            f"**Clinical Trend:** {context.clinical_trend.strip() or INPUT_TOKEN}",
            "",
            "---",
            f"**One Liner:** {context.one_liner.strip() or INPUT_TOKEN}",
            "",
            "---",
            "## **Problem list**",
            *self._problem_lines(context.problems),
            "",
            "---",
            "## **Pertinent exam findings**",
            "**AM:**",
            *self._text_bullets(context.physical_examination),
            "",
            "**PM:**",
            f"- {INPUT_TOKEN}",
            "",
            "---",
            "**Diagnostic Summary**",
            *diagnostic_lines,
            *diagnostic_summary,
            "",
            "**Treatment changes**",
            *self._text_bullets(context.treatment_changes),
            "",
            "**instrumentation:**",
            *context.instrumentation,
            "",
            "**Ins/Out:**",
            "- *IVF:* #INPUT#",
            "- *Medications:* #INPUT#",
            "- *Diet:* #INPUT#",
            *(f"- *{label}* - {INPUT_TOKEN}" for label in context.device_output_labels),
            "",
            "---",
            "",
            "## **Assessment**",
            "**AM**",
            *self._text_bullets(context.assessment),
            "",
            "**PM**",
            f"- {INPUT_TOKEN}",
            "",
            "## **Recommendations**",
            "*Diagnostics*",
            f"- {INPUT_TOKEN}",
            "",
            "*Therapies*",
            f"- {INPUT_TOKEN}",
            "",
            "---",
            "",
            f"*Daytime primary ICU resident:* {context.daytime_resident.strip() or INPUT_TOKEN}",
            f"*Overnight ICU Resident:* {context.overnight_resident.strip() or INPUT_TOKEN}",
            f"*Faculty:* {context.faculty.strip() or INPUT_TOKEN}",
        ]
        return "\n".join(lines)

    @staticmethod
    def repair_heading(markdown: str) -> str:
        """Repair only the former generated duplicate-day heading, preserving the note."""
        return re.sub(
            r"\A# Day (?P<day>#INPUT#|[1-9]\d*) ICU hospitalization (?P<icu>[1-9]\d*) "
            r"(?=(?:#INPUT#|\S+) \d{2}/\d{2}/\d{4} - 9a \d{2}/\d{2}/\d{4}(?:\r?\n|\Z))",
            lambda match: (
                f"# Day {match['icu'] if match['day'] == INPUT_TOKEN else match['day']} "
                "ICU hospitalization "
            ),
            markdown,
            count=1,
        )

    @staticmethod
    def hospitalization_day(markdown: str) -> int | None:
        """Read the explicit hospitalized-day ordinal from a canonical SOAP heading."""
        match = re.search(
            r"^#\s+Day\s+(\d+)\s+ICU hospitalization\b",
            LegacySOAPMapper.repair_heading(markdown),
            flags=re.IGNORECASE | re.MULTILINE,
        )
        if match is None:
            return None
        value = int(match.group(1))
        return value if value > 0 else None

    def refresh(self, markdown: str, context: SOAPRenderContext, sections: tuple[str, ...]) -> str:
        """Replace only explicitly selected mapped regions and preserve all other bytes."""
        allowed = {
            "meta",
            "one_liner",
            "problem_list",
            "physical_examination",
            "diagnostics",
            "treatment_changes",
            "instrumentation",
            "assessment",
            "staff",
        }
        if not sections or set(sections) - allowed:
            raise ValueError("SOAP refresh sections must be recognized and non-empty.")
        if not markdown.strip():
            return self.render(context)

        result = markdown
        newline = "\r\n" if "\r\n" in markdown else "\n"
        if "meta" in sections:
            result = self._replace_single(
                result,
                r"^.*\*\*Code Status:\*\*.*$",
                f"**Code Status:** {context.code_status}",
            )
            result = self._replace_single(
                result,
                r"^.*\*\*Clinical Trend:\*\*.*$",
                f"**Clinical Trend:** {context.clinical_trend}",
            )
        if "one_liner" in sections:
            result = self._replace_single(
                result,
                r"^\*\*One Liner:\*\*.*$",
                f"**One Liner:** {context.one_liner.strip() or INPUT_TOKEN}",
            )
        if "problem_list" in sections:
            result = self._replace_block(
                result,
                self._PROBLEM_HEADER,
                (re.compile(r"^---$"), re.compile(r"^##\s")),
                ["## **Problem list**", *self._problem_lines(context.problems), ""],
                newline,
            )
        if "physical_examination" in sections:
            result = self._replace_nested_block(
                result,
                self._EXAM_HEADER,
                self._AM_COLON,
                self._PM_COLON,
                ["**AM:**", *self._text_bullets(context.physical_examination), ""],
                newline,
            )
        if "diagnostics" in sections:
            result_lines = self._diagnostic_result_lines(context.diagnostic_results)
            summary_lines = (
                self._text_bullets(context.diagnostic_summary)
                if context.diagnostic_summary.strip() or not result_lines
                else []
            )
            result = self._replace_block(
                result,
                self._DIAGNOSTIC_HEADER,
                (self._TREATMENT_HEADER, re.compile(r"^---$"), re.compile(r"^##\s")),
                [
                    "**Diagnostic Summary**",
                    *result_lines,
                    *summary_lines,
                    "",
                ],
                newline,
            )
        if "treatment_changes" in sections:
            if self._has_nested_block(
                result, self._TREATMENT_HEADER, self._AM_ITALIC, self._PM_ITALIC
            ):
                result = self._replace_nested_block(
                    result,
                    self._TREATMENT_HEADER,
                    self._AM_ITALIC,
                    self._PM_ITALIC,
                    ["*AM*", *self._text_bullets(context.treatment_changes), ""],
                    newline,
                )
            else:
                result = self._replace_block(
                    result,
                    self._TREATMENT_HEADER,
                    (
                        self._INSTRUMENTATION_HEADER,
                        re.compile(r"^---$"),
                        re.compile(r"^##\s"),
                    ),
                    ["**Treatment changes**", *self._text_bullets(context.treatment_changes), ""],
                    newline,
                )
        if "instrumentation" in sections:
            values = list(context.instrumentation)
            result = self._replace_block(
                result,
                self._INSTRUMENTATION_HEADER,
                (self._INS_OUT_HEADER, re.compile(r"^---$"), re.compile(r"^##\s")),
                ["**instrumentation:**", *values, ""],
                newline,
            )
            result = self._sync_device_outputs(result, context.device_output_labels, newline)
        if "assessment" in sections:
            result = self._replace_nested_block(
                result,
                self._ASSESSMENT_HEADER,
                self._AM,
                self._PM,
                ["**AM**", *self._text_bullets(context.assessment), ""],
                newline,
            )
        if "staff" in sections:
            result = self._replace_single(
                result,
                r"^\*Daytime primary ICU resident:\*.*$",
                f"*Daytime primary ICU resident:* "
                f"{context.daytime_resident.strip() or INPUT_TOKEN}",
            )
            result = self._replace_single(
                result,
                r"^\*(?:Overnight primary ICU resident|Overnight ICU Resident):\*.*$",
                f"*Overnight ICU Resident:* {context.overnight_resident.strip() or INPUT_TOKEN}",
            )
            result = self._replace_single(
                result,
                r"^\*Faculty:\*.*$",
                f"*Faculty:* {context.faculty.strip() or INPUT_TOKEN}",
            )
        return result

    def parse(self, markdown: str) -> ParsedSOAP:
        """Extract only confidently recognized fields; unknown text is ignored, never discarded."""
        code_status = self._single_value(markdown, r"^\*\*Code Status:\*\*\s*(.*)$")
        clinical_trend = self._single_value(markdown, r"^\*\*Clinical Trend:\*\*\s*(.*)$")
        one_liner = self._single_value(markdown, r"^\*\*One Liner:\*\*\s*(.*)$")
        daytime = self._single_value(
            markdown,
            r"^\*Daytime primary ICU resident:\*\s*(.*)$",
        )
        overnight = self._single_value(
            markdown,
            r"^\*(?:Overnight primary ICU resident|Overnight ICU Resident):\*\s*(.*)$",
        )
        faculty = self._single_value(markdown, r"^\*Faculty:\*\s*(.*)$")
        problems = self._parse_problem_titles(markdown)
        diagnostic_summary = self._parse_diagnostic_summary(
            markdown,
            self._DIAGNOSTIC_HEADER,
            (self._TREATMENT_HEADER,),
        )
        diagnostic_entries = self._parse_diagnostic_entries(markdown)
        diagnostic_plain_entries = self._parse_diagnostic_plain_entries(markdown)
        treatment = (
            self._parse_nested_text(
                markdown,
                self._TREATMENT_HEADER,
                self._AM_ITALIC,
                self._PM_ITALIC,
            )
            if self._has_nested_block(
                markdown,
                self._TREATMENT_HEADER,
                self._AM_ITALIC,
                self._PM_ITALIC,
            )
            else self._parse_text_block(
                markdown, self._TREATMENT_HEADER, (self._INSTRUMENTATION_HEADER,)
            )
        )
        instrumentation = self._parse_simple_block(
            markdown, self._INSTRUMENTATION_HEADER, stop_patterns=(self._INS_OUT_HEADER,)
        )
        physical = self._parse_nested_text(
            markdown, self._EXAM_HEADER, self._AM_COLON, self._PM_COLON
        )
        assessment = self._parse_nested_text(markdown, self._ASSESSMENT_HEADER, self._AM, self._PM)
        return ParsedSOAP(
            code_status=code_status,
            clinical_trend=clinical_trend,
            one_liner=one_liner,
            problems=problems,
            physical_examination=physical,
            diagnostic_summary=diagnostic_summary,
            diagnostic_entries=diagnostic_entries,
            diagnostic_plain_entries=diagnostic_plain_entries,
            treatment_changes=treatment,
            instrumentation=instrumentation,
            assessment=assessment,
            daytime_resident=daytime,
            overnight_resident=overnight,
            faculty=faculty,
        )

    @staticmethod
    def _bullets(values: tuple[str, ...], prefix: str = "- ") -> list[str]:
        return [f"{prefix}{value}" for value in values] if values else [f"{prefix}{INPUT_TOKEN}"]

    @staticmethod
    def _problem_lines(values: tuple[str, ...]) -> list[str]:
        if not values:
            return [f"- {INPUT_TOKEN}"]
        lines: list[str] = []
        for value in values:
            raw_parts = tuple(line.strip() for line in value.splitlines() if line.strip())
            parts = raw_parts[:1] + tuple(normalize_problem_detail(line) for line in raw_parts[1:])
            if not parts:
                continue
            lines.append(f"- {parts[0]}")
            lines.extend(f"   - {detail}" for detail in parts[1:])
        return lines or [f"- {INPUT_TOKEN}"]

    @classmethod
    def _text_bullets(cls, value: str) -> list[str]:
        # Drop bullet markers the user typed so the output has a single bullet per line.
        values = tuple(
            stripped
            for line in value.splitlines()
            if (stripped := _USER_BULLET_PREFIX.sub("", line).strip())
        )
        return cls._bullets(values)

    @staticmethod
    def _diagnostic_result_lines(values: tuple[SOAPDiagnosticResult, ...]) -> list[str]:
        lines: list[str] = []
        for value in values:
            title = value.title.strip().rstrip(":")
            result = " ".join(value.result_text.split())
            suffix = f": {result}" if result else ""
            prefix = "- " if value.completed else "- [ ] "
            lines.append(f"{prefix}{title}{suffix}")
        return lines

    @staticmethod
    def _replace_single(markdown: str, pattern: str, replacement: str) -> str:
        return re.sub(
            pattern,
            lambda match: replacement + ("\r" if match.group(0).endswith("\r") else ""),
            markdown,
            count=1,
            flags=re.IGNORECASE | re.MULTILINE,
        )

    @classmethod
    def _replace_block(
        cls,
        markdown: str,
        start: re.Pattern[str],
        stops: tuple[re.Pattern[str], ...],
        replacement: list[str],
        newline: str,
    ) -> str:
        lines = markdown.splitlines(keepends=True)
        start_index = cls._find_line(lines, start)
        if start_index is None:
            return markdown
        end_index = len(lines)
        for index in range(start_index + 1, len(lines)):
            stripped = lines[index].strip()
            if any(stop.match(stripped) for stop in stops):
                end_index = index
                break
        rendered = newline.join(replacement)
        if end_index < len(lines) or lines[start_index].endswith(("\n", "\r")):
            rendered += newline
        return "".join(lines[:start_index]) + rendered + "".join(lines[end_index:])

    @classmethod
    def _replace_nested_block(
        cls,
        markdown: str,
        outer: re.Pattern[str],
        start: re.Pattern[str],
        stop: re.Pattern[str],
        replacement: list[str],
        newline: str,
    ) -> str:
        lines = markdown.splitlines(keepends=True)
        outer_index = cls._find_line(lines, outer)
        if outer_index is None:
            return markdown
        start_index = cls._find_line(lines, start, outer_index + 1)
        stop_index = cls._find_line(lines, stop, (start_index or outer_index) + 1)
        if start_index is None or stop_index is None:
            return markdown
        rendered = newline.join(replacement) + newline
        return "".join(lines[:start_index]) + rendered + "".join(lines[stop_index:])

    @staticmethod
    def _find_line(lines: list[str], pattern: re.Pattern[str], start: int = 0) -> int | None:
        for index in range(start, len(lines)):
            if pattern.match(lines[index].strip()):
                return index
        return None

    @classmethod
    def _has_nested_block(
        cls,
        markdown: str,
        outer: re.Pattern[str],
        start: re.Pattern[str],
        stop: re.Pattern[str],
    ) -> bool:
        lines = markdown.splitlines()
        outer_index = cls._find_line(lines, outer)
        if outer_index is None:
            return False
        start_index = cls._find_line(lines, start, outer_index + 1)
        return start_index is not None and cls._find_line(lines, stop, start_index + 1) is not None

    @classmethod
    def _block_lines(
        cls,
        markdown: str,
        start: re.Pattern[str],
        stops: tuple[re.Pattern[str], ...] = (),
    ) -> list[str] | None:
        lines = markdown.splitlines()
        start_index = cls._find_line(lines, start)
        if start_index is None:
            return None
        result: list[str] = []
        for line in lines[start_index + 1 :]:
            stripped = line.strip()
            if (
                any(stop.match(stripped) for stop in stops)
                or stripped == "---"
                or stripped.startswith("## ")
                or stripped.startswith("### ")
                or stripped.startswith("#INPUT#[### ")
            ):
                break
            result.append(line)
        return result

    @classmethod
    def _parse_simple_block(
        cls,
        markdown: str,
        start: re.Pattern[str],
        *,
        stop_at_heading: bool = False,
        stop_patterns: tuple[re.Pattern[str], ...] = (),
    ) -> tuple[str, ...] | None:
        del stop_at_heading
        lines = cls._block_lines(markdown, start, stop_patterns)
        if lines is None:
            return None
        if any(INPUT_TOKEN in line for line in lines):
            return None
        values = tuple(cls._strip_bullet(line) for line in lines if cls._is_content(line))
        return values

    @classmethod
    def _parse_problem_titles(cls, markdown: str) -> tuple[str, ...] | None:
        """Read bulleted problems and indented details, including legacy numbering."""
        lines = cls._block_lines(markdown, cls._PROBLEM_HEADER, ())
        if lines is None:
            return None
        values: list[str] = []
        current: list[str] = []

        def finish() -> None:
            if current:
                values.append("\n".join(current))
                current.clear()

        for line in lines:
            numbered = re.match(r"^\s*\d+[.)]\s+(.+?)\s*$", line)
            legacy = re.match(r"^[-*+]\s+(.+?)\s*$", line)
            match = numbered or legacy
            if match and match.group(1) != INPUT_TOKEN:
                finish()
                current.append(match.group(1).strip())
                continue
            detail = re.match(r"^\s+[-*+•]\s+(.+?)\s*$", line)
            if detail and current and detail.group(1) != INPUT_TOKEN:
                current.append(detail.group(1).strip())
                continue
            indented = re.match(r"^\s+(.+?)\s*$", line)
            if indented and current and indented.group(1) != INPUT_TOKEN:
                current.append(indented.group(1).strip())
        finish()
        if values:
            return tuple(values)
        return None if any(INPUT_TOKEN in line for line in lines) else ()

    @classmethod
    def _parse_text_block(
        cls, markdown: str, start: re.Pattern[str], stops: tuple[re.Pattern[str], ...]
    ) -> str | None:
        lines = cls._block_lines(markdown, start, stops)
        if lines is None:
            return None
        values = tuple(cls._strip_bullet(line) for line in lines if cls._is_content(line))
        return "\n".join(values) if values else None

    @classmethod
    def _parse_nested_text(
        cls,
        markdown: str,
        outer: re.Pattern[str],
        start: re.Pattern[str],
        stop: re.Pattern[str],
    ) -> str | None:
        lines = markdown.splitlines()
        outer_index = cls._find_line(lines, outer)
        if outer_index is None:
            return None
        start_index = cls._find_line(lines, start, outer_index + 1)
        if start_index is None:
            return None
        stop_index = cls._find_line(lines, stop, start_index + 1)
        if stop_index is None:
            return None
        values = tuple(
            cls._strip_bullet(line)
            for line in lines[start_index + 1 : stop_index]
            if cls._is_content(line)
        )
        return "\n".join(values) if values else None

    @staticmethod
    def _strip_bullet(line: str) -> str:
        return re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", line).strip()

    @staticmethod
    def _is_content(line: str) -> bool:
        stripped = line.strip()
        return bool(stripped and INPUT_TOKEN not in stripped)

    @classmethod
    def _parse_diagnostic_summary(
        cls,
        markdown: str,
        start: re.Pattern[str],
        stops: tuple[re.Pattern[str], ...],
    ) -> str | None:
        """Parse free text while leaving structured checklist rows untouched."""
        lines = cls._block_lines(markdown, start, stops)
        if lines is None:
            return None
        content = tuple(
            line
            for line in lines
            if cls._is_content(line) and not re.match(r"^\s*[-*+]?\s*\[[ x]\]", line, re.I)
        )
        values = tuple(cls._strip_bullet(line) for line in content)
        if values:
            return "\n".join(values)
        if any(re.match(r"^\s*[-*+]?\s*\[[ xX]\]", line) for line in lines):
            return None
        return None if any(INPUT_TOKEN in line for line in lines) else ""

    @classmethod
    def _parse_diagnostic_entries(cls, markdown: str) -> tuple[DiagnosticTextEntry, ...] | None:
        lines = cls._block_lines(markdown, cls._DIAGNOSTIC_HEADER, (cls._TREATMENT_HEADER,))
        if lines is None:
            return None
        checklist = tuple(line for line in lines if re.match(r"^\s*[-*+]?\s*\[[ xX]\]", line))
        if checklist:
            return parse_diagnostic_text("\n".join(checklist))
        if any(INPUT_TOKEN in line for line in lines) or any(
            cls._is_content(line) for line in lines
        ):
            return None
        return ()

    @classmethod
    def _parse_diagnostic_plain_entries(cls, markdown: str) -> tuple[DiagnosticTextEntry, ...]:
        """Expose ordinary diagnostic bullets so the service can match known completed tasks.

        Ordinary bullets can also be free-form diagnostic summary text, so the pure mapper
        deliberately does not classify them without the selected day's task context.
        """
        lines = cls._block_lines(markdown, cls._DIAGNOSTIC_HEADER, (cls._TREATMENT_HEADER,))
        if lines is None:
            return ()
        plain = tuple(
            line
            for line in lines
            if cls._is_content(line) and not re.match(r"^\s*[-*+]?\s*\[[ xX]\]", line)
        )
        return parse_diagnostic_text("\n".join(plain))

    @staticmethod
    def _single_value(markdown: str, pattern: str) -> str | None:
        match = re.search(pattern, markdown, re.IGNORECASE | re.MULTILINE)
        if match is None:
            return None
        value = " ".join(match.group(1).split())
        return None if INPUT_TOKEN in value else value

    @classmethod
    def _sync_device_outputs(
        cls, markdown: str, active_labels: tuple[str, ...], newline: str
    ) -> str:
        lines = markdown.splitlines(keepends=True)
        header = cls._find_line(lines, cls._INS_OUT_HEADER)
        if header is None:
            return markdown
        end = len(lines)
        for index in range(header + 1, len(lines)):
            if lines[index].strip() in {"---"} or lines[index].strip().startswith("## "):
                end = index
                break
        output_pattern = re.compile(
            r"^[-*+]\s+\*((?:UOP|Urinary catheter|Fecal foley|Drain|Chest tube|"
            r"Drain production|Chest tube production|[^*]+\soutput)):?\*\s*[-:]\s*(.*)$",
            re.I,
        )
        saved: dict[str, str] = {}
        kept: list[str] = []
        insert_at = 0
        for line in lines[header + 1 : end]:
            match = output_pattern.match(line.strip())
            if match:
                if match.group(2).strip() != INPUT_TOKEN:
                    saved[match.group(1).casefold()] = match.group(2).strip()
                continue
            kept.append(line.rstrip("\r\n"))
            if re.match(r"^[-*+]\s+\*Diet:\*", line.strip(), re.I):
                insert_at = len(kept)
        rows = [
            f"- *{label}* - {saved.get(label.casefold(), INPUT_TOKEN)}" for label in active_labels
        ]
        for label, value in saved.items():
            canonical = next((item for item in active_labels if item.casefold() == label), None)
            if canonical is None:
                display = {"uop": "UOP"}.get(label, label.title())
                rows.append(f"- *{display}* - {value}")
        rebuilt = kept[:insert_at] + rows + kept[insert_at:]
        rendered = newline.join(rebuilt)
        if end < len(lines):
            rendered += newline
        return "".join(lines[: header + 1]) + rendered + "".join(lines[end:])


class CanonicalSOAPMapper(LegacySOAPMapper):
    """AM/PM template with shared AM fields and lossless legacy-note support."""

    _PROBLEM_HEADER = re.compile(
        r"^(?:##\s*\*\*Problem list\*\*|##\s+Active Problem List)\s*$", re.I
    )
    _DIAGNOSTIC_HEADER = re.compile(
        r"^(?:\*\*Diagnostic Summary\*\*|###\s+ICU Diagnostics:)\s*$", re.I
    )
    _INSTRUMENTATION_HEADER = re.compile(
        r"^(?:\*\*(?:Instrumentation|Lines):\*\*|###\s+Instrumentation)\s*$", re.I
    )
    _NEW_AM = re.compile(r"^##\s+AM\s*$", re.I)
    _NEW_PM = re.compile(r"^##\s+PM\s*$", re.I)
    _SECTION_END = re.compile(r"^(?:#{1,6}\s|---\s*$|\*\*|#INPUT#\[)")
    _DIAGNOSTIC_CHOICE = "#INPUT#[### ICU Diagnostics:/NE /#INPUT#]"
    _IO_CHOICE = "#INPUT#[**Ins & Outs:** /NE /#INPUT#]"
    _EXAM_HEADING = "**Pertinent Exam Findings / POCUS**"
    # Earlier notes used "Pertinent Findings / POCUS" in the AM block; keep reading them.
    _AM_EXAM_HEADER = re.compile(r"^\*\*Pertinent (?:Exam )?Findings / POCUS\*\*\s*$", re.I)

    @classmethod
    def _exam_heading_in(cls, text: str) -> str:
        """Return the exam heading as written in ``text`` so refresh never renames it."""
        match = re.search(cls._AM_EXAM_HEADER.pattern, text, re.M | re.I)
        return match.group(0).rstrip() if match else cls._EXAM_HEADING

    @staticmethod
    def _is_new_template(markdown: str) -> bool:
        return bool(
            re.search(
                r"^(?:##\s+(?:AM|PM|Active Problem List)\s*$|\*\*Patient Status:\*\*)",
                markdown,
                re.M | re.I,
            )
        )

    @staticmethod
    def _status_line(heading: str, value: str) -> str:
        if value.strip().casefold() in ("", "unknown", INPUT_TOKEN.casefold()):
            choices = (
                "[ /CPR /DNR /DVM Discretion /DNR with assist]"
                if heading == "Code Status"
                else "[ /Stable /Watcher /Critical]"
            )
            return f"**{heading}:** {INPUT_TOKEN}{choices}"
        return f"**{heading}:** {value.strip()}"

    def render(self, context: SOAPRenderContext) -> str:
        next_date = context.calendar_date + timedelta(days=1)
        day = context.hospitalization_day or context.day_number
        diagnostics = self._diagnostic_result_lines(context.diagnostic_results)
        if context.diagnostic_summary.strip() or not diagnostics:
            diagnostics.extend(self._text_bullets(context.diagnostic_summary))
        diagnostic_block = (
            ["### ICU Diagnostics:", *diagnostics]
            if context.diagnostic_results or context.diagnostic_summary.strip()
            else [self._DIAGNOSTIC_CHOICE]
        )
        io_block = (
            [
                "**Ins & Outs:**",
                *(f"- *{label}* - {INPUT_TOKEN}" for label in context.device_output_labels),
            ]
            if context.device_output_labels
            else [self._IO_CHOICE]
        )
        return "\n".join(
            [
                f"# Day {day} ICU Hospitalization ("
                f"{context.interval_start_time.strip() or INPUT_TOKEN} "
                f"{context.calendar_date:%m/%d/%Y} \u2013 9a {next_date:%m/%d/%Y})",
                self._status_line("Code Status", context.code_status),
                self._status_line("Patient Status", context.clinical_trend),
                "",
                "",
                f"**One-Liner:** {context.one_liner.strip() or INPUT_TOKEN}",
                "",
                "---",
                "## Active Problem List",
                *self._problem_lines(context.problems),
                "",
                "### Instrumentation",
                *(context.instrumentation or (f"- {INPUT_TOKEN}",)),
                "",
                *diagnostic_block,
                "",
                "---",
                "## AM",
                "",
                self._EXAM_HEADING,
                *self._text_bullets(context.physical_examination),
                "",
                "#INPUT#[**POCUS:** /#INPUT# /NE]",
                "",
                *io_block,
                "",
                "**Treatment Changes**",
                *self._text_bullets(context.treatment_changes),
                "",
                "**Clinical Assessment**",
                *self._text_bullets(context.assessment),
                "",
                "---",
                "## PM",
                "",
                "**Pertinent Exam Findings / POCUS**",
                f"- {INPUT_TOKEN}",
                "",
                "#INPUT#[**POCUS:** /#INPUT# /NE]",
                "",
                self._IO_CHOICE,
                "",
                "**Treatment Changes**",
                f"- {INPUT_TOKEN}",
                "",
                "**Clinical Assessment**",
                "- #INPUT#[ /#INPUT# /No significant changes; AM assessment and "
                "recommendations remain applicable]",
                "",
                "---",
                "### Plan",
                f"- {INPUT_TOKEN}",
                "",
                "### Primary vet communication",
                f"- {INPUT_TOKEN}",
                "",
                "",
                "---",
                "*Daytime Primary ICU Resident:* "
                f"{context.daytime_resident.strip() or INPUT_TOKEN}",
                "*Overnight Primary ICU Resident:* "
                f"{context.overnight_resident.strip() or INPUT_TOKEN}",
                f"*Faculty:* {context.faculty.strip() or INPUT_TOKEN}",
            ]
        )

    @classmethod
    def _am_text(cls, markdown: str) -> str:
        """Bound shared fields to AM even when PM repeats the same headings."""
        return "\n".join(cls._block_lines(markdown, cls._NEW_AM, (cls._NEW_PM,)) or ())

    def parse(self, markdown: str) -> ParsedSOAP:
        # Project renamed labels for the legacy parser; never rewrite the saved note.
        projected = re.sub(r"\*\*Patient Status:\*\*", "**Clinical Trend:**", markdown, flags=re.I)
        projected = re.sub(r"\*\*One-Liner:\*\*", "**One Liner:**", projected, flags=re.I)
        projected = re.sub(
            r"\*Overnight Primary ICU Resident:\*",
            "*Overnight ICU Resident:*",
            projected,
            flags=re.I,
        )
        parsed = super().parse(projected)
        if not self._is_new_template(markdown):
            return parsed
        am = self._am_text(markdown)

        def text(heading: str | re.Pattern[str]) -> str | None:
            pattern = (
                heading
                if isinstance(heading, re.Pattern)
                else re.compile(re.escape(heading) + r"\s*$", re.I)
            )
            return self._parse_text_block(am, pattern, (self._SECTION_END, re.compile(r"^\s*$")))

        return replace(
            parsed,
            physical_examination=text(self._AM_EXAM_HEADER),
            treatment_changes=text("**Treatment Changes**"),
            assessment=text("**Clinical Assessment**"),
            instrumentation=self._parse_simple_block(
                markdown,
                self._INSTRUMENTATION_HEADER,
                stop_patterns=(self._SECTION_END, re.compile(r"^\s*$")),
            ),
        )

    def refresh(self, markdown: str, context: SOAPRenderContext, sections: tuple[str, ...]) -> str:
        if not markdown.strip():
            return super().refresh(markdown, context, sections)
        if not self._is_new_template(markdown):
            return super().refresh(markdown, context, sections)
        allowed = {
            "meta",
            "one_liner",
            "problem_list",
            "physical_examination",
            "diagnostics",
            "treatment_changes",
            "instrumentation",
            "assessment",
            "staff",
        }
        if not sections or set(sections) - allowed:
            raise ValueError("SOAP refresh sections must be recognized and non-empty.")
        newline = "\r\n" if "\r\n" in markdown else "\n"
        result = markdown
        if "meta" in sections:
            for heading, value in (
                ("Code Status", context.code_status),
                ("Patient Status", context.clinical_trend),
            ):
                result = self._replace_single(
                    result, rf"^\*\*{heading}:\*\*.*$", self._status_line(heading, value)
                )
        if "one_liner" in sections:
            result = self._replace_single(
                result,
                r"^\*\*One-Liner:\*\*.*$",
                f"**One-Liner:** {context.one_liner.strip() or INPUT_TOKEN}",
            )
        if "problem_list" in sections:
            result = self._replace_block(
                result,
                self._PROBLEM_HEADER,
                (self._SECTION_END,),
                ["## Active Problem List", *self._problem_lines(context.problems), ""],
                newline,
            )
        if "instrumentation" in sections:
            result = self._replace_block(
                result,
                self._INSTRUMENTATION_HEADER,
                (self._SECTION_END, re.compile(r"^\s*$")),
                ["### Instrumentation", *(context.instrumentation or (f"- {INPUT_TOKEN}",))],
                newline,
            )
        if "diagnostics" in sections:
            rows = self._diagnostic_result_lines(context.diagnostic_results)
            if context.diagnostic_summary.strip() or not rows:
                rows.extend(self._text_bullets(context.diagnostic_summary))
            block = ["### ICU Diagnostics:", *rows, ""]
            if self._DIAGNOSTIC_HEADER.search(result) or re.search(
                r"^### ICU Diagnostics:\s*$", result, re.M | re.I
            ):
                result = self._replace_block(
                    result, self._DIAGNOSTIC_HEADER, (self._SECTION_END,), block, newline
                )
            elif context.diagnostic_results or context.diagnostic_summary.strip():
                if self._DIAGNOSTIC_CHOICE in result:
                    result = result.replace(
                        self._DIAGNOSTIC_CHOICE, newline.join(block).rstrip(), 1
                    )
                else:
                    # An optional diagnostics heading may have been dismissed as NE.
                    result = re.sub(
                        r"(?=^##\s+AM\s*$)",
                        lambda _: newline.join(block) + newline,
                        result,
                        count=1,
                        flags=re.M | re.I,
                    )
        # Edit a bounded AM slice so no repeated PM headings can be consumed.
        am_match = re.search(r"^##\s+AM[^\S\r\n]*\r?\n", result, re.M | re.I)
        pm_match = re.search(r"^##\s+PM[^\S\r\n]*\r?\n", result, re.M | re.I)
        if am_match is not None:
            end = pm_match.start() if pm_match is not None else len(result)
            am = result[am_match.end() : end]
            for section, heading, value in (
                (
                    "physical_examination",
                    self._exam_heading_in(am),
                    context.physical_examination,
                ),
                ("treatment_changes", "**Treatment Changes**", context.treatment_changes),
                ("assessment", "**Clinical Assessment**", context.assessment),
            ):
                if section in sections:
                    am = self._replace_block(
                        am,
                        re.compile(re.escape(heading) + r"\s*$", re.I),
                        (self._SECTION_END, re.compile(r"^\s*$")),
                        [heading, *self._text_bullets(value)],
                        newline,
                    )
            if "instrumentation" in sections:
                if context.device_output_labels and self._IO_CHOICE in am:
                    am = am.replace(self._IO_CHOICE, "**Ins & Outs:**" + newline, 1)
                # Reuse output reconciliation inside only the AM Ins & Outs block.
                io = re.compile(r"^\*\*Ins & Outs:\*\*\s*$", re.I)
                lines = self._block_lines(am, io, (self._SECTION_END,))
                if lines is not None:
                    body = "**Ins/Out:**" + newline + newline.join(lines)
                    body = self._sync_device_outputs(body, context.device_output_labels, newline)
                    body = body.replace("**Ins/Out:**", "**Ins & Outs:**", 1)
                    am = self._replace_block(
                        am, io, (self._SECTION_END,), [*body.splitlines(), ""], newline
                    )
            result = result[: am_match.end()] + am + result[end:]
        if "staff" in sections:
            for label, value in (
                ("Daytime Primary ICU Resident", context.daytime_resident),
                ("Overnight Primary ICU Resident", context.overnight_resident),
                ("Faculty", context.faculty),
            ):
                result = self._replace_single(
                    result, rf"^\*{label}:\*.*$", f"*{label}:* {value.strip() or INPUT_TOKEN}"
                )
        return result
