"""Keyboard-friendly list for admitting several patients together."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import CareMode, CodeStatus
from icu_patient_tracker.services.patient_service import NewPatientEntry
from icu_patient_tracker.ui.save_shortcut import bind_standard_save


class BulkPatientDialog(QDialog):
    """Keep the list available for correction whenever a save fails."""

    def __init__(
        self,
        save: Callable[[tuple[NewPatientEntry, ...]], bool],
        *,
        initial_care_mode: CareMode = CareMode.ICU,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Bulk Add Patients")
        # The tracker is hidden while this is open; keep the list above the
        # source page so clicking that page to read it does not bury the list.
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self._save = save
        self._initial_care_mode = initial_care_mode
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ("Patient name", "ID number (MRN)", "Species", "Code status", "ICU / ER / Inpatient")
        )
        self.table.setAccessibleName("Patients to add")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.add_row_button = QPushButton("Add Row")
        self.remove_row_button = QPushButton("Remove Selected Rows")
        self.add_row_button.clicked.connect(self.add_row)
        self.remove_row_button.clicked.connect(self.remove_rows)
        controls = QHBoxLayout()
        controls.addWidget(self.add_row_button)
        controls.addWidget(self.remove_row_button)
        controls.addStretch()
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setAccessibleName("Bulk add validation")
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("Add Patients")
        bind_standard_save(self.buttons)
        self.buttons.accepted.connect(self.save_patients)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "Enter one patient per row; Tab moves between fields. Blank rows are ignored.\n"
            "Name is required. ID may be left blank. Existing IDs must use Readmit Patient.\n"
            "Inpatient uses the Hospitalist workflow. Code status starts as Unknown."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addWidget(self.table, 1)
        layout.addLayout(controls)
        layout.addWidget(self.error)
        layout.addWidget(self.buttons)
        for _ in range(5):
            self.add_row()
        self.table.cellWidget(0, 0).setFocus()
        self.resize(940, 440)

    def add_row(self) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        name = QLineEdit()
        name.setPlaceholderText("Patient name")
        mrn = QLineEdit()
        mrn.setPlaceholderText("6-digit ID (optional)")
        mrn.setMaxLength(6)
        mrn.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,6}"), mrn))
        species = QComboBox()
        species.addItems(("Canine", "Feline"))
        code_status = QComboBox()
        for label, status in (
            ("Unknown", CodeStatus.UNKNOWN),
            ("CPR", CodeStatus.FULL_CODE),
            ("DNR", CodeStatus.DO_NOT_RESUSCITATE),
            ("DVM discretion", CodeStatus.DVM_DISCRETION),
            ("DNR with assist", CodeStatus.DNR_ASSIST),
            ("Limited", CodeStatus.LIMITED),
        ):
            code_status.addItem(label, status)
        mode = QComboBox()
        for label, care_mode in (
            ("ICU", CareMode.ICU),
            ("ER", CareMode.ER),
            ("Inpatient", CareMode.HOSPITALIST),
        ):
            mode.addItem(label, care_mode)
        mode.setCurrentIndex(mode.findData(self._initial_care_mode))
        for column, widget in enumerate((name, mrn, species, code_status, mode)):
            header = self.table.horizontalHeaderItem(column)
            assert header is not None
            widget.setAccessibleName(f"Row {row + 1} {header.text()}")
            self.table.setCellWidget(row, column, widget)

    def remove_rows(self) -> None:
        rows = {index.row() for index in self.table.selectionModel().selectedRows()}
        if not rows and self.table.currentRow() >= 0:
            rows.add(self.table.currentRow())
        for row in sorted(rows, reverse=True):
            self.table.removeRow(row)
        if not self.table.rowCount():
            self.add_row()

    def values(self) -> tuple[NewPatientEntry, ...]:
        entries = []
        seen: set[str] = set()
        for row in range(self.table.rowCount()):
            name = self.table.cellWidget(row, 0)
            mrn = self.table.cellWidget(row, 1)
            species = self.table.cellWidget(row, 2)
            code = self.table.cellWidget(row, 3)
            mode = self.table.cellWidget(row, 4)
            assert isinstance(name, QLineEdit) and isinstance(mrn, QLineEdit)
            assert isinstance(species, QComboBox) and isinstance(code, QComboBox)
            assert isinstance(mode, QComboBox)
            if (
                not name.text().strip()
                and not mrn.text().strip()
                and species.currentIndex() == 0
                and code.currentIndex() == 0
                and mode.currentData() == self._initial_care_mode
            ):
                continue
            if not name.text().strip():
                name.setFocus()
                raise ValueError(f"Row {row + 1}: enter a patient name or remove the row.")
            recorded_id = mrn.text().strip()
            if recorded_id and (len(recorded_id) != 6 or not recorded_id.isdecimal()):
                mrn.setFocus()
                raise ValueError(f"Row {row + 1}: ID must contain 6 digits or be blank.")
            if recorded_id and recorded_id in seen:
                mrn.setFocus()
                raise ValueError(f"Row {row + 1}: ID {recorded_id} is repeated in this list.")
            if recorded_id:
                seen.add(recorded_id)
            entries.append(
                NewPatientEntry(
                    name.text().strip(),
                    recorded_id or None,
                    species.currentText(),
                    CodeStatus(code.currentData()),
                    CareMode(mode.currentData()),
                )
            )
        if not entries:
            raise ValueError("Enter at least one patient.")
        return tuple(entries)

    def save_patients(self) -> None:
        try:
            entries = self.values()
        except ValueError as error:
            self.error.setText(str(error))
            return
        self.error.clear()
        if self._save(entries):
            self.accept()
        else:
            self.error.setText("No patients were added. Review the reported error and try again.")
