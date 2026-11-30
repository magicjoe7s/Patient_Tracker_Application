"""Identity-based line matching used by two-way SOAP sync."""

from icu_patient_tracker.utils.identity_matching import match_lines, similarity


def titles(values: list[str | None]) -> list[str | None]:
    return values


def test_inserted_line_does_not_shift_existing_records() -> None:
    records = ["AKI", "Aspiration pneumonia", "Hypoglycemia"]
    lines = ["Seizures", "AKI", "Aspiration pneumonia", "Hypoglycemia"]
    assert match_lines(lines, records, str) == [
        None,
        "AKI",
        "Aspiration pneumonia",
        "Hypoglycemia",
    ]


def test_reordered_lines_keep_their_records() -> None:
    records = ["AKI", "Sepsis", "Anemia"]
    assert match_lines(["Anemia", "AKI", "Sepsis"], records, str) == ["Anemia", "AKI", "Sepsis"]


def test_edited_title_is_a_rename_not_a_new_record() -> None:
    records = ["AKI", "Aspiration pneumonia"]
    lines = ["AKI - improving", "Aspiration pneumonia"]
    assert match_lines(lines, records, str) == ["AKI", "Aspiration pneumonia"]


def test_single_unmatched_pair_is_treated_as_rename() -> None:
    records = ["AKI", "Hypoglycemia"]
    lines = ["AKI", "Low glucose"]
    assert match_lines(lines, records, str) == ["AKI", "Hypoglycemia"]


def test_unrelated_new_line_with_removed_line_does_not_steal_identity_when_ambiguous() -> None:
    records = ["AKI", "Hypoglycemia", "Anemia"]
    lines = ["AKI", "Seizures", "Pneumothorax"]
    # Two unmatched lines and two unmatched records with no similarity: nothing is
    # renamed, so the old problems are removed and new ones created.
    assert match_lines(lines, records, str) == ["AKI", None, None]


def test_case_and_spacing_changes_still_match() -> None:
    assert match_lines(["aki  "], ["AKI"], str) == ["AKI"]


def test_similarity_prefix_rule_requires_word_boundary() -> None:
    assert similarity("AKI", "AKI on CKD") == 0.9
    assert similarity("AKI", "AKIN") < 0.9


def test_three_way_merge_keeps_chart_edits_and_pairs_reformatted_lines() -> None:
    from icu_patient_tracker.services.soap_sync import merge_list_section

    base = ["Arterial line: left dorsal pedal", "U-cath"]
    chart = ["Arterial line: left dorsal pedal | placed 11-14", "U-cath", "NG tube"]
    note = ["Arterial line: left dorsal pedal", "U-cath", "Chest tube: right"]
    merged, kept, removed = merge_list_section(note, base, chart, lambda value: value)
    # The reformatted arterial line is the same device, not an addition.
    assert merged == ("Arterial line: left dorsal pedal", "U-cath", "Chest tube: right", "NG tube")
    assert kept == ("NG tube",)
    assert removed == ()


def test_three_way_merge_without_base_uses_the_note() -> None:
    from icu_patient_tracker.services.soap_sync import merge_list_section

    assert merge_list_section(["A"], None, ["B"], lambda value: value) == (("A",), (), ())
