"""Read-only scribe rounds parsing and canonical Markdown tests."""

from icu_patient_tracker.services.scribe_rounds_parser import parse_scribe_rounds

SAMPLE = """ROUNDS — AUG 27

UNASSIGNED

• Gidjet J — Watcher — 3 yo FS Doodle
  Status: Acute epistaxis
  Treatments & Meds: Tranexamic acid; Nasal icing
  Plan: CT rhinoscopy tomorrow; Monitor nasal hemorrhage
  Updates: Bleeding improved
• Benson Watson

INTERNAL MEDICINE

• Diamond G — Unstable
  Status: Tracheal collapse
  Plan: Attempt cautious oxygen wean
  Updates: Comfortable on oxygen
"""


def test_parser_preserves_source_and_creates_patient_markdown_and_plan_items() -> None:
    parsed = parse_scribe_rounds(SAMPLE)

    assert parsed.source_text == SAMPLE.strip()
    assert len(parsed.source_hash) == 64
    assert [item.patient_name for item in parsed.patients] == [
        "Gidjet J",
        "Benson Watson",
        "Diamond G",
    ]
    assert parsed.patients[0].plan == (
        "CT rhinoscopy tomorrow",
        "Monitor nasal hemorrhage",
    )
    assert "## Gidjet J" in parsed.patients[0].canonical_markdown
    assert "### Plan\n- CT rhinoscopy tomorrow" in parsed.patients[0].canonical_markdown
    assert parsed.patients[1].plan == ()
    assert parsed.patients[2].service == "INTERNAL MEDICINE"
