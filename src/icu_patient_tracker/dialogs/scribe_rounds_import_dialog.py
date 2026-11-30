"""Review-first UI for immutable pasted scribe rounds."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from icu_patient_tracker.domain.enums import RoundShiftType
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.services.scribe_rounds_parser import (
    ScribeRoundsDocument,
    normalize_patient_name,
    parse_scribe_rounds,
)
from icu_patient_tracker.ui.controller import PresentationController


class ScribeRoundsImportDialog(QDialog):
    """Accept an exact paste, then expose mappings without editing the source."""

    def __init__(self, controller: PresentationController, parent: object = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self._controller = controller
        self._document: ScribeRoundsDocument | None = None
        self._selected_plans: dict[int, set[str]] = {}
        self._patients = controller.scribe_rounds_patients()
        self.setWindowTitle("Import Scribe Rounds")
        self.resize(1050, 760)

        guidance = QLabel(
            "Paste the complete scribe output unchanged. Analyze it, review patient matches, "
            "then import selected rows. The original paste is stored unchanged."
        )
        guidance.setWordWrap(True)
        self.source = QPlainTextEdit()
        self.source.setAccessibleName("Pasted scribe rounds")
        self.source.setPlaceholderText("Paste the complete rounds output here…")
        self.date = QDateEdit(QDate.currentDate())
        self.date.setCalendarPopup(True)
        self.shift = QComboBox()
        self.shift.addItem("Day", RoundShiftType.DAY)
        self.shift.addItem("Overnight", RoundShiftType.OVERNIGHT)
        active = controller.active_rounds()
        if active is not None:
            self.shift.setCurrentText(active[1].value.title())
        settings = QHBoxLayout()
        settings.addWidget(QLabel("Rounds date:"))
        settings.addWidget(self.date)
        settings.addWidget(QLabel("Shift:"))
        settings.addWidget(self.shift)
        settings.addStretch(1)

        self.analyze_button = QPushButton("Analyze Paste")
        self.reset_button = QPushButton("Paste Different Rounds")
        self.reset_button.setEnabled(False)
        analysis_row = QHBoxLayout()
        analysis_row.addWidget(self.analyze_button)
        analysis_row.addWidget(self.reset_button)
        analysis_row.addStretch(1)
        self.status = QLabel("Not analyzed")
        analysis_row.addWidget(self.status)

        self.matches = QTableWidget(0, 5)
        self.matches.setHorizontalHeaderLabels(
            ("Apply", "Scribe patient", "Service", "Census match", "Plan To Dos")
        )
        self.matches.horizontalHeader().setStretchLastSection(True)
        self.matches.setAlternatingRowColors(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.import_button = buttons.addButton(
            "Import Reviewed Rounds", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.import_button.setEnabled(False)
        buttons.rejected.connect(self.reject)
        self.import_button.clicked.connect(self._import)
        self.analyze_button.clicked.connect(self._analyze)
        self.reset_button.clicked.connect(self._reset)

        layout = QVBoxLayout(self)
        layout.addWidget(guidance)
        layout.addLayout(settings)
        layout.addWidget(self.source, 2)
        layout.addLayout(analysis_row)
        layout.addWidget(self.matches, 3)
        layout.addWidget(buttons)

    def _analyze(self) -> None:
        try:
            document = parse_scribe_rounds(self.source.toPlainText())
        except ValueError as error:
            QMessageBox.warning(self, "Unable to read rounds", str(error))
            return
        self._document = document
        self._selected_plans = {block.source_order: set(block.plan) for block in document.patients}
        self.source.setReadOnly(True)
        self.analyze_button.setEnabled(False)
        self.reset_button.setEnabled(True)
        self.import_button.setEnabled(True)
        self._populate_matches(document)
        full = sum(
            bool(item.status or item.treatments or item.plan or item.updates)
            for item in document.patients
        )
        self.status.setText(f"{len(document.patients)} patients found · {full} with details")

    def _populate_matches(self, document: ScribeRoundsDocument) -> None:
        normalized: dict[str, list[Patient]] = {}
        for patient in self._patients:
            normalized.setdefault(normalize_patient_name(patient.name), []).append(patient)
        self.matches.setRowCount(len(document.patients))
        for row, block in enumerate(document.patients):
            has_details = bool(block.status or block.treatments or block.plan or block.updates)
            apply_item = QTableWidgetItem()
            apply_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            apply_item.setCheckState(
                Qt.CheckState.Checked if has_details else Qt.CheckState.Unchecked
            )
            self.matches.setItem(row, 0, apply_item)
            self.matches.setItem(row, 1, QTableWidgetItem(block.patient_name))
            self.matches.setItem(row, 2, QTableWidgetItem(block.service.title()))
            selector = QComboBox()
            selector.addItem("Unmatched — preserve only", None)
            for patient in self._patients:
                label = f"{patient.name} · MRN {patient.mrn or 'not recorded'}"
                selector.addItem(label, patient.id)
            exact = normalized.get(normalize_patient_name(block.patient_name), [])
            if len(exact) == 1:
                selector.setCurrentIndex(selector.findData(exact[0].id))
            self.matches.setCellWidget(row, 3, selector)
            review_plans = QPushButton(self._plan_button_text(block.source_order, len(block.plan)))
            review_plans.setEnabled(bool(block.plan))
            review_plans.clicked.connect(
                lambda _checked=False, row=row: self._review_plan_items(row)
            )
            self.matches.setCellWidget(row, 4, review_plans)
        self.matches.resizeColumnsToContents()

    def _reset(self) -> None:
        self._document = None
        self._selected_plans.clear()
        self.source.setReadOnly(False)
        self.source.clear()
        self.source.setFocus()
        self.matches.setRowCount(0)
        self.analyze_button.setEnabled(True)
        self.reset_button.setEnabled(False)
        self.import_button.setEnabled(False)
        self.status.setText("Not analyzed")

    def _import(self) -> None:
        if self._document is None:
            return
        matches: dict[int, UUID | None] = {}
        for row, block in enumerate(self._document.patients):
            apply_item = self.matches.item(row, 0)
            selector = self.matches.cellWidget(row, 3)
            selected = selector.currentData() if isinstance(selector, QComboBox) else None
            matches[block.source_order] = (
                selected
                if apply_item is not None
                and apply_item.checkState() is Qt.CheckState.Checked
                and isinstance(selected, UUID)
                else None
            )
        imported = self._controller.import_scribe_rounds(
            self._document,
            matches,
            selected_plans={
                block.source_order: tuple(
                    item for item in block.plan if item in self._selected_plans[block.source_order]
                )
                for block in self._document.patients
            },
            rounds_date=date(
                self.date.date().year(), self.date.date().month(), self.date.date().day()
            ),
            shift_type=RoundShiftType(str(self.shift.currentData())),
        )
        if imported is not None:
            self.accept()

    def _review_plan_items(self, row: int) -> None:
        if self._document is None or row >= len(self._document.patients):
            return
        block = self._document.patients[row]
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Plan To Dos — {block.patient_name}")
        choices = QListWidget()
        for plan_item in block.plan:
            item = QListWidgetItem(plan_item)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if plan_item in self._selected_plans[block.source_order]
                else Qt.CheckState.Unchecked
            )
            choices.addItem(item)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Checked Plan items will be created as individual To Dos."))
        layout.addWidget(choices)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = {
            choices.item(index).text()
            for index in range(choices.count())
            if choices.item(index).checkState() is Qt.CheckState.Checked
        }
        self._selected_plans[block.source_order] = selected
        button = self.matches.cellWidget(row, 4)
        if isinstance(button, QPushButton):
            button.setText(self._plan_button_text(block.source_order, len(block.plan)))

    def _plan_button_text(self, source_order: int, total: int) -> str:
        selected = len(self._selected_plans.get(source_order, ()))
        return f"Review {selected}/{total} To Dos…"
