"""Compact independent editor for creating one patient."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRegularExpression, Qt, QTimer
from PySide6.QtGui import QRegularExpressionValidator, QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
)

from icu_patient_tracker.domain.enums import CareMode
from icu_patient_tracker.ui.save_shortcut import bind_standard_save


@dataclass(frozen=True, slots=True)
class NewPatientValues:
    name: str
    mrn: str | None
    species: str
    care_mode: CareMode


class NewPatientDialog(QDialog):
    """Collect patient identity while leaving the EMR visible behind it."""

    def __init__(self, *, initial_care_mode: CareMode = CareMode.ICU) -> None:
        super().__init__(None)
        self.setWindowTitle("New Patient")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.name = QLineEdit()
        self.name.setPlaceholderText("Patient name")
        self.mrn = QLineEdit()
        self.mrn.setPlaceholderText("6-digit patient ID (MRN)")
        self.mrn.setToolTip("If this ID is already recorded, Save opens the existing patient chart")
        self.mrn.setMaxLength(6)
        self.mrn.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,6}")))
        self.species = QComboBox()
        self.species.addItems(("Canine", "Feline"))
        self.care_mode = QComboBox()
        self.care_mode.addItem("ICU", CareMode.ICU)
        self.care_mode.addItem("ER", CareMode.ER)
        self.care_mode.addItem("Hospitalist", CareMode.HOSPITALIST)
        initial_mode_index = self.care_mode.findData(initial_care_mode)
        if initial_mode_index >= 0:
            self.care_mode.setCurrentIndex(initial_mode_index)
        form = QFormLayout()
        form.addRow("Patient name", self.name)
        form.addRow("Patient ID (MRN)", self.mrn)
        form.addRow("Species", self.species)
        form.addRow("Mode", self.care_mode)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        bind_standard_save(buttons)
        buttons.accepted.connect(self._accept_valid)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.resize(360, self.sizeHint().height())

    def showEvent(self, event: QShowEvent) -> None:
        """Start every new-patient workflow ready for immediate name entry."""
        super().showEvent(event)
        QTimer.singleShot(0, self.activate_for_input)
        # Windows can finish deactivating the tracker after the dialog is shown.
        # Reassert activation once that minimize/hide transition has drained.
        QTimer.singleShot(100, self.activate_for_input)

    def activate_for_input(self) -> None:
        """Make the dialog—not merely its editor—the active typing target."""
        if not self.isVisible():
            return
        self.raise_()
        self.activateWindow()
        window = self.windowHandle()
        if window is not None:
            window.requestActivate()
        self.name.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.name.selectAll()

    def values(self) -> NewPatientValues:
        return NewPatientValues(
            self.name.text().strip(),
            self.mrn.text().strip() or None,
            self.species.currentText(),
            CareMode(str(self.care_mode.currentData())),
        )

    def _accept_valid(self) -> None:
        if self.name.text().strip():
            self.accept()
        else:
            self.name.setFocus()
