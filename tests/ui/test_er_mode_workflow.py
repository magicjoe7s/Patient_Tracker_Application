"""Headless patient-level ER mode and template input workflows."""

from datetime import timedelta
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.domain.enums import CareMode, SOAPDocumentType
from icu_patient_tracker.widgets.soap_panel import (
    TemplateChoiceDialog,
    move_template_placeholder,
)


def _runtime(tmp_path: Path):
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    return create_runtime(["icu-patient-tracker"], config_path)


def test_er_tabs_create_documents_lazily_and_switching_preserves_icu(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="Bella", species="Canine", care_mode=CareMode.ER
        )
        workspace = runtime.window.workspace
        day = runtime.controller.selected_day()
        assert day is not None
        assert workspace.tabs.tabText(0) == "[APSO]"
        assert workspace.tabs.indexOf(workspace.er_progress) == -1
        assert [item.document_type for item in day.soap_documents] == [
            SOAPDocumentType.ADMISSION
        ]

        runtime.controller.change_patient_care_mode(CareMode.HOSPITALIST)
        workspace.refresh()
        assert workspace.tabs.tabText(1) == "[Daily Clinical Summary]"
        workspace.tabs.setCurrentIndex(1)
        runtime.application.processEvents()
        document_types = {
            item.document_type for item in runtime.controller.selected_day().soap_documents
        }
        assert document_types == {
            SOAPDocumentType.ADMISSION,
            SOAPDocumentType.PROGRESS,
        }

        runtime.controller.change_patient_care_mode(CareMode.ICU)
        workspace.refresh()
        assert workspace.tabs.tabText(0) == "[Chart]"
        assert workspace.tabs.tabText(1) == "[SOAP]"
        assert any(
            item.document_type is SOAPDocumentType.DAILY
            for item in runtime.controller.selected_day().soap_documents
        )

        runtime.controller.change_patient_care_mode(CareMode.ER)
        workspace.refresh()
        assert workspace.tabs.tabText(0) == "[APSO]"
        assert len(runtime.controller.selected_day().soap_documents) == 3
    finally:
        runtime.shutdown()


def test_er_mode_new_day_does_not_carry_problems_or_create_documents(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="Bella", species="Canine", care_mode=CareMode.ER
        )
        first = runtime.controller.selected_day()
        assert first is not None
        runtime.controller.add_problem("Shock")

        second = runtime.controller.create_day(first.start_at + timedelta(days=1))

        assert second is not None
        assert second.problem_list.active_problems == ()
        assert second.soap_documents == ()
    finally:
        runtime.shutdown()


def test_choice_placeholder_replaces_metadata_and_preserves_nested_input(
    monkeypatch,
) -> None:
    from icu_patient_tracker.widgets.soap_panel import SOAPMarkdownEdit

    application = QApplication.instance() or QApplication([])
    editor = SOAPMarkdownEdit()
    editor.setPlainText(
        "#INPUT#[Location /right forelimb /left forelimb] then "
        "#INPUT#[- /Hospitalization with transfer to #INPUT# /Euthanasia]"
    )
    choices_seen: list[tuple[str, ...]] = []

    def choose_location(choices, _parent=None):
        choices_seen.append(choices)
        return "left forelimb"

    monkeypatch.setattr(
        "icu_patient_tracker.widgets.soap_panel.choose_template_option", choose_location
    )
    assert move_template_placeholder(editor, False)
    assert editor.toPlainText().startswith("Location left forelimb then #INPUT#")
    assert choices_seen == [("right forelimb", "left forelimb")]

    monkeypatch.setattr(
        "icu_patient_tracker.widgets.soap_panel.choose_template_option",
        lambda _choices, _parent=None: "Hospitalization with transfer to #INPUT#",
    )
    assert move_template_placeholder(editor, False)
    assert editor.toPlainText().endswith("- Hospitalization with transfer to #INPUT#")
    assert move_template_placeholder(editor, False)
    assert editor.textCursor().selectedText() == "#INPUT#"
    editor.deleteLater()
    application.processEvents()


def test_numbered_choice_popup_accepts_numeric_keypad_selection() -> None:
    application = QApplication.instance() or QApplication([])
    dialog = TemplateChoiceDialog(("First", "Second", "Third"))
    assert [button.text() for button in dialog.option_buttons] == [
        "1. First",
        "2. Second",
        "3. Third",
    ]
    QTimer.singleShot(
        0,
        lambda: QTest.keyClick(
            dialog,
            Qt.Key.Key_2,
            Qt.KeyboardModifier.KeypadModifier,
        ),
    )

    assert dialog.exec() == QDialog.DialogCode.Accepted
    assert dialog.selected_choice == "Second"
    dialog.deleteLater()
    application.processEvents()


def test_cancelled_choice_leaves_placeholder_unchanged(monkeypatch) -> None:
    from icu_patient_tracker.widgets.soap_panel import SOAPMarkdownEdit

    application = QApplication.instance() or QApplication([])
    editor = SOAPMarkdownEdit()
    original = "#INPUT#[None /Euthanasia]"
    editor.setPlainText(original)
    monkeypatch.setattr(
        "icu_patient_tracker.widgets.soap_panel.choose_template_option",
        lambda _choices, _parent=None: None,
    )

    assert not move_template_placeholder(editor, False)
    assert editor.toPlainText() == original
    editor.deleteLater()
    application.processEvents()


def test_er_notes_are_signed_with_the_settings_signature(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.controller.update_settings(er_signature="Dr. Example, D.V.M.") is not None
        patient = runtime.controller.services.patients.create(
            name="Bella", species="Canine", care_mode=CareMode.ER
        )
        day = patient.hospital_days[0]
        note = runtime.controller.services.soap.create(
            patient.id, day.id, author="Dr. Example", document_type=SOAPDocumentType.ADMISSION
        )
        assert note.markdown_text.endswith("Dr. Example, D.V.M.")
        assert "Joseph Evans" not in note.markdown_text
    finally:
        runtime.shutdown()
