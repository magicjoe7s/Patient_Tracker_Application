"""Bulleted running-problem text parsing and rendering tests."""

from icu_patient_tracker.utils.problem_list_text import (
    ProblemListEntry,
    parse_problem_list,
    render_problem_list,
)


def test_bulleted_problem_list_round_trips_nested_supporting_details() -> None:
    entries = (
        ProblemListEntry("Acute kidney injury", "Creatinine 3.2\nUrine output improving"),
        ProblemListEntry("Hypotension", "Improved after fluid bolus"),
    )

    rendered = render_problem_list(entries)

    assert rendered == (
        "• Acute kidney injury\n"
        "   • Creatinine 3.2\n"
        "   • Urine output improving\n"
        "• Hypotension\n"
        "   • Improved after fluid bolus"
    )
    assert parse_problem_list(rendered) == entries


def test_legacy_unnumbered_problem_lines_remain_compatible() -> None:
    assert parse_problem_list("- Anemia\nNew respiratory concern") == (
        ProblemListEntry("Anemia"),
        ProblemListEntry("New respiratory concern"),
    )


def test_legacy_numbered_problem_lines_remain_compatible() -> None:
    assert parse_problem_list("1. Anemia\n   - PCV 22%\n2. Hypotension") == (
        ProblemListEntry("Anemia", "PCV 22%"),
        ProblemListEntry("Hypotension"),
    )


def test_indented_plain_text_is_supporting_information() -> None:
    assert parse_problem_list("• Anemia\n   PCV 22%\n• Hypotension") == (
        ProblemListEntry("Anemia", "PCV 22%"),
        ProblemListEntry("Hypotension"),
    )


def test_supporting_details_normalize_pasted_markers_and_spacing() -> None:
    entries = (
        ProblemListEntry(
            "Anemia",
            "  •   PCV 22%\n -    Regenerative\n   Supporting text  ",
        ),
    )

    rendered = render_problem_list(entries)

    assert rendered == (
        "• Anemia\n"
        "   • PCV 22%\n"
        "   • Regenerative\n"
        "   • Supporting text"
    )
    assert parse_problem_list(rendered) == (
        ProblemListEntry("Anemia", "PCV 22%\nRegenerative\nSupporting text"),
    )
