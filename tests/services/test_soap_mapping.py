"""Golden and lossless tests for the canonical Slice 8 SOAP mapper."""

from dataclasses import replace
from datetime import date

import pytest

from icu_patient_tracker.services.soap_mapping import (
    INPUT_TOKEN,
    CanonicalSOAPMapper,
    LegacySOAPMapper,
    SOAPDiagnosticResult,
    SOAPRenderContext,
)


def context() -> SOAPRenderContext:
    return SOAPRenderContext(
        day_number=2,
        calendar_date=date(2026, 7, 22),
        code_status="CPR",
        clinical_trend="Watcher",
        one_liner="Post-operative monitoring",
        problems=("Anemia", "Hypotension"),
        physical_examination="HR 110 bpm\nMM pink",
        diagnostic_summary="CBC: mild anemia\nCulture: pending",
        treatment_changes="Reduce fluids",
        instrumentation=("- Urinary Catheter: indwelling",),
        device_output_labels=("UOP",),
        assessment="Perfusion improving",
        daytime_resident="Dr. Day",
        overnight_resident="Dr. Night",
        faculty="Dr. Faculty",
    )


def test_legacy_template_matches_reference_order_and_values() -> None:
    markdown = LegacySOAPMapper().render(context())

    assert (
        markdown
        == """# Day 2 ICU hospitalization #INPUT# 07/22/2026 - 9a 07/23/2026
**Code Status:** CPR
**Clinical Trend:** Watcher

---
**One Liner:** Post-operative monitoring

---
## **Problem list**
- Anemia
- Hypotension

---
## **Pertinent exam findings**
**AM:**
- HR 110 bpm
- MM pink

**PM:**
- #INPUT#

---
**Diagnostic Summary**
- CBC: mild anemia
- Culture: pending

**Treatment changes**
- Reduce fluids

**instrumentation:**
- Urinary Catheter: indwelling

**Ins/Out:**
- *IVF:* #INPUT#
- *Medications:* #INPUT#
- *Diet:* #INPUT#
- *UOP* - #INPUT#

---

## **Assessment**
**AM**
- Perfusion improving

**PM**
- #INPUT#

## **Recommendations**
*Diagnostics*
- #INPUT#

*Therapies*
- #INPUT#

---

*Daytime primary ICU resident:* Dr. Day
*Overnight ICU Resident:* Dr. Night
*Faculty:* Dr. Faculty"""
    )


def test_unfilled_template_does_not_map_placeholders_to_empty_clinical_values() -> None:
    empty_context = replace(
        context(),
        one_liner="",
        problems=(),
        physical_examination="",
        diagnostic_summary="",
        diagnostic_results=(),
        treatment_changes="",
        instrumentation=(),
        device_output_labels=(),
        assessment="",
        daytime_resident="",
        overnight_resident="",
        faculty="",
    )
    parsed = CanonicalSOAPMapper().parse(CanonicalSOAPMapper().render(empty_context))

    assert parsed.code_status == "CPR"
    assert parsed.clinical_trend == "Watcher"
    assert parsed.one_liner is None
    assert parsed.problems is None
    assert parsed.physical_examination is None
    assert parsed.diagnostic_summary is None
    assert parsed.treatment_changes is None
    assert parsed.assessment is None
    assert parsed.daytime_resident is None
    assert parsed.overnight_resident is None
    assert parsed.faculty is None


def test_hospitalized_day_heading_can_be_incremented_without_using_icu_day() -> None:
    mapper = CanonicalSOAPMapper()
    markdown = mapper.render(replace(context(), hospitalization_day=5))

    assert markdown.startswith("# Day 5 ICU Hospitalization (")
    assert mapper.hospitalization_day(markdown) == 5
    assert mapper.hospitalization_day(mapper.render(context())) == 2


def test_existing_patient_day_uses_9a_to_9a_interval() -> None:
    markdown = CanonicalSOAPMapper().render(replace(context(), interval_start_time="9a"))

    assert markdown.startswith("# Day 2 ICU Hospitalization (9a 07/22/2026 \u2013 9a 07/23/2026)")


def test_heading_matches_reported_day_two_example() -> None:
    markdown = CanonicalSOAPMapper().render(
        replace(context(), calendar_date=date(2026, 11, 8), interval_start_time="9a")
    )
    assert markdown.splitlines()[0] == (
        "# Day 2 ICU Hospitalization (9a 11/08/2026 \u2013 9a 11/09/2026)"
    )


@pytest.mark.parametrize("day, expected", [("#INPUT#", 2), ("5", 5)])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_repair_old_heading_preserves_manual_day_and_every_other_byte(
    day: str,
    expected: int,
    newline: str,
) -> None:
    body = newline + "**One Liner:**  Preserve  spacing" + newline + "Custom note #INPUT#"
    original = f"# Day {day} ICU hospitalization 2 9a 11/08/2026 - 9a 11/09/2026" + body
    repaired = CanonicalSOAPMapper.repair_heading(original)
    assert repaired == (
        f"# Day {expected} ICU hospitalization 9a 11/08/2026 - 9a 11/09/2026" + body
    )
    assert CanonicalSOAPMapper.repair_heading(repaired) == repaired
    assert CanonicalSOAPMapper.hospitalization_day(original) == expected


@pytest.mark.parametrize(
    "heading",
    [
        "# Day 2 ICU Hospitalization (9a 11/08/2026 \u2013 9a 11/09/2026)",
        "# Day #INPUT# ICU hospitalization - custom heading",
        "Custom note\n# Day #INPUT# ICU hospitalization 2 9a 11/08/2026 - 9a 11/09/2026",
    ],
)
def test_heading_repair_leaves_correct_or_custom_documents_unchanged(heading: str) -> None:
    assert CanonicalSOAPMapper.repair_heading(heading) == heading


def test_unconfigured_daytime_resident_is_not_attributed_to_another_user() -> None:
    markdown = CanonicalSOAPMapper().render(replace(context(), daytime_resident=""))

    assert "*Daytime Primary ICU Resident:* #INPUT#" in markdown


def test_diagnostic_results_render_on_one_line_and_free_summary_round_trips() -> None:
    mapper = CanonicalSOAPMapper()
    markdown = mapper.refresh(
        mapper.render(context()),
        replace(
            context(),
            diagnostic_summary="Additional context",
            diagnostic_results=(
                SOAPDiagnosticResult("CBC", "Mild anemia; platelets adequate", True),
                SOAPDiagnosticResult("Thoracic radiographs", "Improving infiltrates", False),
            ),
        ),
        ("diagnostics",),
    )

    assert "- CBC: Mild anemia; platelets adequate" in markdown
    assert "- [x] CBC" not in markdown
    assert "- [ ] Thoracic radiographs: Improving infiltrates" in markdown
    # Classifying ordinary bullets needs the selected day's task context; the
    # service removes known completed results before synchronizing the summary.
    assert mapper.parse(markdown).diagnostic_summary == (
        "CBC: Mild anemia; platelets adequate\nAdditional context"
    )


def test_parser_extracts_recognized_fields_without_consuming_unknown_text() -> None:
    mapper = CanonicalSOAPMapper()
    legacy = LegacySOAPMapper()
    markdown = mapper.refresh(
        legacy.render(context()),
        context(),
        (
            "one_liner",
            "problem_list",
            "physical_examination",
            "diagnostics",
            "treatment_changes",
            "instrumentation",
            "assessment",
            "staff",
        ),
    ).replace(
        "## **Recommendations**",
        "Custom unknown heading\nDo not alter this text\n\n## **Recommendations**",
    )

    parsed = mapper.parse(markdown)

    assert parsed.one_liner == "Post-operative monitoring"
    assert parsed.problems == ("Anemia", "Hypotension")
    assert parsed.physical_examination == "HR 110 bpm\nMM pink"
    assert parsed.diagnostic_summary == "CBC: mild anemia\nCulture: pending"
    assert parsed.treatment_changes == "Reduce fluids"
    assert parsed.assessment == "Perfusion improving"
    assert parsed.daytime_resident == "Dr. Day"
    assert parsed.overnight_resident == "Dr. Night"
    assert parsed.faculty == "Dr. Faculty"
    assert "Do not alter this text" in markdown


def test_targeted_refresh_preserves_every_unrelated_byte_around_diagnostic_summary() -> None:
    mapper = CanonicalSOAPMapper()
    legacy = LegacySOAPMapper()
    original = mapper.refresh(legacy.render(context()), context(), ("diagnostics",))
    original = original.replace(
        "## **Recommendations**",
        "UNRECOGNIZED CUSTOM TEXT\n\n## **Recommendations**",
    )
    changed_context = replace(
        context(),
        diagnostic_summary="CBC: stable\nChemistry: normal",
    )

    refreshed = mapper.refresh(original, changed_context, ("diagnostics",))

    before_suffix = original[original.index("**Treatment changes**") :]
    after_suffix = refreshed[refreshed.index("**Treatment changes**") :]
    assert before_suffix == after_suffix
    assert "UNRECOGNIZED CUSTOM TEXT" in refreshed
    assert "- CBC: stable" in refreshed
    assert "- Chemistry: normal" in refreshed


def test_legacy_diagnostic_checklist_is_not_reverse_mapped_as_summary() -> None:
    mapper = CanonicalSOAPMapper()
    legacy = LegacySOAPMapper()
    empty_diagnostics = replace(context(), diagnostic_summary="", diagnostic_results=())
    markdown = legacy.render(empty_diagnostics).replace(
        "**Diagnostic Summary**\n- #INPUT#",
        "**Diagnostic Summary**\n- [x] CBC: mild anemia",
    )

    assert mapper.parse(markdown).diagnostic_summary is None


def test_device_refresh_retains_recorded_output_after_device_removal() -> None:
    mapper = CanonicalSOAPMapper()
    legacy = LegacySOAPMapper()
    original = mapper.refresh(legacy.render(context()), context(), ("instrumentation",)).replace(
        "- *UOP* - #INPUT#", "- *UOP* - 2 mL/kg/hr"
    )
    without_device = replace(
        context(),
        instrumentation=(),
        device_output_labels=(),
    )

    refreshed = mapper.refresh(original, without_device, ("instrumentation",))

    assert "- *UOP* - 2 mL/kg/hr" in refreshed
    assert "**instrumentation:**\n\n**Ins/Out:**" in refreshed


def test_device_refresh_preserves_location_aware_output_values() -> None:
    mapper = CanonicalSOAPMapper()
    with_devices = replace(
        context(),
        device_output_labels=("Left chest tube output", "Right abdominal drain output"),
    )
    original = mapper.refresh(mapper.render(with_devices), with_devices, ("instrumentation",))
    original = original.replace(
        "- *Left chest tube output* - #INPUT#", "- *Left chest tube output* - 40 mL"
    )

    refreshed = mapper.refresh(original, with_devices, ("instrumentation",))

    assert "- *Left chest tube output* - 40 mL" in refreshed
    assert "- *Right abdominal drain output* - #INPUT#" in refreshed


def test_new_template_round_trips_all_shared_fields() -> None:
    mapper = CanonicalSOAPMapper()
    markdown = mapper.render(context())
    parsed = mapper.parse(markdown)
    assert markdown.splitlines()[0] == (
        "# Day 2 ICU Hospitalization (#INPUT# 07/22/2026 \u2013 9a 07/23/2026)"
    )
    assert parsed.code_status == "CPR"
    assert parsed.clinical_trend == "Watcher"
    assert parsed.one_liner == context().one_liner
    assert parsed.problems == context().problems
    assert parsed.instrumentation == ("Urinary Catheter: indwelling",)
    assert parsed.physical_examination == context().physical_examination
    assert parsed.diagnostic_summary == context().diagnostic_summary
    assert parsed.treatment_changes == context().treatment_changes
    assert parsed.assessment == context().assessment
    assert parsed.daytime_resident == context().daytime_resident
    assert parsed.overnight_resident == context().overnight_resident
    assert parsed.faculty == context().faculty


def test_new_unfilled_template_keeps_requested_choices_and_section_order() -> None:
    mapper = CanonicalSOAPMapper()
    empty = replace(
        context(),
        code_status="Unknown",
        clinical_trend=INPUT_TOKEN,
        diagnostic_summary="",
        diagnostic_results=(),
        instrumentation=(),
        device_output_labels=(),
    )
    markdown = mapper.render(empty)
    assert "**Code Status:** #INPUT#[ /CPR /DNR /DVM Discretion /DNR with assist]" in markdown
    assert "**Patient Status:** #INPUT#[ /Stable /Watcher /Critical]" in markdown
    assert mapper.parse(markdown).code_status is None
    assert mapper.parse(markdown).clinical_trend is None
    assert markdown.count("#INPUT#[**POCUS:** /#INPUT# /NE]") == 2
    assert markdown.count("#INPUT#[**Ins & Outs:** /NE /#INPUT#]") == 2
    labels = [
        "**One-Liner:**",
        "## Active Problem List",
        "### Instrumentation",
        "#INPUT#[### ICU Diagnostics:/NE /#INPUT#]",
        "## AM",
        "## PM",
        "*Daytime Primary ICU Resident:*",
        "*Overnight Primary ICU Resident:*",
        "*Faculty:*",
    ]
    positions = [markdown.index(label) for label in labels]
    assert positions == sorted(positions)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_new_refresh_preserves_pm_pocus_outputs_and_custom_text(newline: str) -> None:
    mapper = CanonicalSOAPMapper()
    original = (
        mapper.render(context())
        .replace(
            "#INPUT#[**POCUS:** /#INPUT# /NE]",
            "**POCUS:**\n- No effusion",
            1,
        )
        .replace("- *UOP* - #INPUT#", "- *UOP* - 2 mL/kg/hr")
    )
    original += "\n\n## Custom note\nPreserve  all spacing."
    original = original.replace("\n", newline)
    changed = replace(
        context(),
        physical_examination="New exam",
        treatment_changes="New therapy",
        assessment="New assessment",
        device_output_labels=(),
        instrumentation=(),
    )
    refreshed = mapper.refresh(
        original,
        changed,
        (
            "meta",
            "one_liner",
            "problem_list",
            "physical_examination",
            "diagnostics",
            "treatment_changes",
            "assessment",
            "instrumentation",
            "staff",
        ),
    )
    assert refreshed[refreshed.index("## PM") :] == original[original.index("## PM") :]
    assert "**POCUS:**" + newline + "- No effusion" in refreshed
    assert "- *UOP* - 2 mL/kg/hr" in refreshed
    parsed = mapper.parse(refreshed)
    assert parsed.physical_examination == "New exam"
    assert parsed.treatment_changes == "New therapy"
    assert parsed.assessment == "New assessment"


def test_pm_fields_never_backfill_missing_am_fields() -> None:
    mapper = CanonicalSOAPMapper()
    original = mapper.render(context())
    pm = original[original.index("## PM") :].replace("- #INPUT#", "- PM entry")
    markdown = original[: original.index("## AM")] + pm
    parsed = mapper.parse(markdown)
    assert parsed.physical_examination is None
    assert parsed.treatment_changes is None
    assert parsed.assessment is None
    refreshed = mapper.refresh(markdown, context(), ("physical_examination", "treatment_changes"))
    assert refreshed == markdown


def test_resolved_optional_ne_choices_do_not_become_devices_or_exam() -> None:
    mapper = CanonicalSOAPMapper()
    markdown = mapper.render(replace(context(), diagnostic_summary=""))
    markdown = markdown.replace("#INPUT#[### ICU Diagnostics:/NE /#INPUT#]", "NE")
    markdown = markdown.replace("#INPUT#[**POCUS:** /#INPUT# /NE]", "NE")
    assert mapper.parse(markdown).instrumentation == ("Urinary Catheter: indwelling",)
    assert mapper.parse(markdown).physical_examination == context().physical_examination
    refreshed = mapper.refresh(
        markdown,
        replace(context(), physical_examination="Updated"),
        ("physical_examination", "instrumentation"),
    )
    assert refreshed.count("\nNE\n") == markdown.count("\nNE\n")


def test_diagnostics_refresh_populates_optional_section_once() -> None:
    mapper = CanonicalSOAPMapper()
    markdown = mapper.render(replace(context(), diagnostic_summary=""))
    updated = replace(
        context(),
        diagnostic_summary="",
        diagnostic_results=(SOAPDiagnosticResult("CBC", "Stable", True),),
    )
    refreshed = mapper.refresh(markdown, updated, ("diagnostics",))
    assert refreshed.count("### ICU Diagnostics:") == 1
    assert "- CBC: Stable" in refreshed
    assert mapper.refresh(refreshed, updated, ("diagnostics",)) == refreshed


def test_daytime_template_has_plan_and_rdvm_sections_and_reads_old_exam_heading() -> None:
    mapper = CanonicalSOAPMapper()
    markdown = mapper.render(context())

    assert "## AM\n\n**Pertinent Exam Findings / POCUS**" in markdown
    assert "### Plan\n- #INPUT#\n\n### Primary vet communication\n- #INPUT#" in markdown
    assert markdown.index("### Plan") < markdown.index("*Daytime Primary ICU Resident:*")

    # Notes saved under the earlier AM heading keep parsing and refreshing in place.
    old = markdown.replace(
        "## AM\n\n**Pertinent Exam Findings / POCUS**",
        "## AM\n\n**Pertinent Findings / POCUS**",
    )
    assert mapper.parse(old).physical_examination == mapper.parse(markdown).physical_examination
    refreshed = mapper.refresh(old, context(), ("physical_examination",))
    assert "## AM\n\n**Pertinent Findings / POCUS**" in refreshed
