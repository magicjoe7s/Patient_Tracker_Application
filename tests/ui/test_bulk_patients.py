"""Exercise bulk list editing, validation, and the real admission boundary."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit

from icu_patient_tracker.dialogs.bulk_patient_dialog import BulkPatientDialog
from icu_patient_tracker.domain.enums import CareMode, CodeStatus
from tests.ui.test_panels import make_selected_runtime


def test_bulk_list_validates_and_keeps_failed_draft():
    application = QApplication.instance() or QApplication([])
    saved = []
    dialog = BulkPatientDialog(lambda rows: saved.append(rows) or False)
    dialog.show()
    application.processEvents()
    dialog.save_patients()
    assert "at least one" in dialog.error.text()
    name = dialog.table.cellWidget(0, 0)
    mrn = dialog.table.cellWidget(0, 1)
    assert isinstance(name, QLineEdit) and isinstance(mrn, QLineEdit)
    name.setText("Bella")
    name.setFocus()
    QTest.keyClick(name, Qt.Key.Key_Tab)
    assert mrn.hasFocus()
    mrn.setText("123")
    dialog.save_patients()
    assert "6 digits" in dialog.error.text()
    assert not saved
    mrn.setText("000123")
    dialog.save_patients()
    assert len(saved) == 1 and len(saved[0]) == 1
    assert saved[0][0].mrn == "000123"
    assert saved[0][0].code_status is CodeStatus.UNKNOWN
    assert dialog.isVisible() and name.text() == "Bella"
    dialog.table.cellWidget(1, 0).setText("Other")
    dialog.table.cellWidget(1, 1).setText("000123")
    dialog.save_patients()
    assert "repeated" in dialog.error.text() and len(saved) == 1
    dialog.table.selectRow(1)
    dialog.remove_rows()
    assert len(dialog.values()) == 1
    dialog.add_row()
    assert dialog.table.rowCount() == 5
    dialog.reject()


def test_bulk_list_saves_to_census_with_selected_fields(tmp_path: Path):
    runtime = make_selected_runtime(tmp_path)
    try:
        panel = runtime.window.patient_panel
        dialog = BulkPatientDialog(panel.create_patients)
        for row, (name, mrn, mode) in enumerate(
            (
                ("Overnight ICU", "000101", CareMode.ICU),
                ("Overnight ER", "000102", CareMode.ER),
                ("Overnight inpatient", "000103", CareMode.HOSPITALIST),
            )
        ):
            dialog.table.cellWidget(row, 0).setText(name)
            dialog.table.cellWidget(row, 1).setText(mrn)
            code = dialog.table.cellWidget(row, 3)
            care = dialog.table.cellWidget(row, 4)
            assert isinstance(code, QComboBox) and isinstance(care, QComboBox)
            code.setCurrentIndex(code.findData(CodeStatus.DO_NOT_RESUSCITATE))
            care.setCurrentIndex(care.findData(mode))
        dialog.save_patients()
        assert dialog.result() == QDialog.DialogCode.Accepted
        patients = runtime.controller.services.patients.list()
        assert len(patients) == 4
        assert [p.care_mode for p in patients[1:]] == [
            CareMode.ICU,
            CareMode.ER,
            CareMode.HOSPITALIST,
        ]
        assert all(p.code_status is CodeStatus.DO_NOT_RESUSCITATE for p in patients[1:])
        assert runtime.controller.context.patient_id == patients[1].id
        assert panel.model.rowCount() == 4
        assert "bulk_add_patients" in runtime.window._actions
    finally:
        runtime.shutdown()


def test_bulk_add_hides_tracker_while_typing_and_restores_it(tmp_path: Path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.show()
        QApplication.processEvents()
        seen = []

        def fake_exec(dialog):
            seen.append((window.isVisible(), dialog.parentWidget(), dialog.windowFlags()))
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(BulkPatientDialog, "exec", fake_exec)
        window.patient_panel.prompt_bulk_create()
        assert len(seen) == 1
        visible_while_open, parent, flags = seen[0]
        assert not visible_while_open
        assert parent is None
        assert flags & Qt.WindowType.WindowStaysOnTopHint
        assert window.isVisible()
    finally:
        runtime.shutdown()
