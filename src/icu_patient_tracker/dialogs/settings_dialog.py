"""Device-local settings dialog."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.save_shortcut import bind_standard_save
from icu_patient_tracker.ui.workflow_preferences import (
    AUTO_POPUP_WHEN_SMALL,
    MINIMIZE_FOR_CAPTURE,
    SHOW_SHORTCUT_HINTS,
    workflow_preference,
)


class SettingsDialog(QDialog):
    """Edit only settings already validated by SettingsService."""

    applied = Signal()

    def __init__(self, controller: PresentationController, parent: object = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self._controller = controller
        self.setWindowTitle("Settings")
        self.theme = QComboBox()
        self.theme.addItems(["dark", "light", "windows95"])
        self.theme.setItemText(2, "Windows 95")
        self.theme.setItemData(0, "dark")
        self.theme.setItemData(1, "light")
        self.theme.setItemData(2, "windows95")
        self.log_level = QComboBox()
        self.log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        self.autosave_delay = QDoubleSpinBox()
        self.autosave_delay.setRange(0, 30)
        self.autosave_delay.setSuffix(" seconds")
        self.retention = QSpinBox()
        self.retention.setRange(1, 100)
        self.storage = QLabel()
        self.storage.setWordWrap(True)
        self.soap_daytime_resident = QLineEdit()
        self.soap_daytime_resident.setPlaceholderText("Daytime primary ICU resident")
        self.er_signature = QLineEdit()
        self.er_signature.setPlaceholderText("e.g. Jane Smith, D.V.M.")
        self.er_signature.setToolTip("Signs new ER admission and progress notes")
        self.minimize_after_copy = QCheckBox("Minimize after a successful SOAP copy")
        self.auto_popup_when_small = QCheckBox(
            "Switch to the patient popup when the window is made small"
        )
        self.minimize_for_capture = QCheckBox(
            "Minimize the tracker while capturing diagnostic results"
        )
        self.show_shortcut_hints = QCheckBox("Show keyboard shortcut hints in the status bar")
        form = QFormLayout()
        form.addRow("Theme", self.theme)
        form.addRow("Log level", self.log_level)
        form.addRow("Save after typing pauses", self.autosave_delay)
        form.addRow("Backup retention", self.retention)
        form.addRow("SOAP daytime resident", self.soap_daytime_resident)
        form.addRow("ER note signature", self.er_signature)
        form.addRow("EMR handoff", self.minimize_after_copy)
        form.addRow("Small window", self.auto_popup_when_small)
        form.addRow("Result capture", self.minimize_for_capture)
        form.addRow("Shortcut hints", self.show_shortcut_hints)
        form.addRow("Device-local storage", self.storage)
        self.reset_button = QPushButton("Reset defaults")
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        bind_standard_save(buttons)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(QLabel("These preferences are device-local, not clinical records."))
        layout.addWidget(self.reset_button)
        layout.addWidget(buttons)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        self.reset_button.clicked.connect(self._reset)
        self._load()

    def _load(self) -> None:
        config = self._controller.settings()
        if config is None:
            return
        self.theme.setCurrentIndex(self.theme.findData(config.theme))
        self.log_level.setCurrentText(config.log_level)
        self.autosave_delay.setValue(config.autosave_debounce_seconds)
        self.retention.setValue(config.backup_retention_count)
        self.soap_daytime_resident.setText(config.soap_daytime_resident)
        self.er_signature.setText(config.er_signature)
        self.minimize_after_copy.setChecked(config.minimize_after_copy)
        preferences = config.user_preferences
        self.auto_popup_when_small.setChecked(
            workflow_preference(preferences, AUTO_POPUP_WHEN_SMALL)
        )
        self.minimize_for_capture.setChecked(
            workflow_preference(preferences, MINIMIZE_FOR_CAPTURE)
        )
        self.show_shortcut_hints.setChecked(
            workflow_preference(preferences, SHOW_SHORTCUT_HINTS)
        )
        self.storage.setText(str(config.database_path))

    def _save(self) -> None:
        current = self._controller.settings()
        preferences = dict(current.user_preferences) if current is not None else {}
        preferences.update(
            {
                AUTO_POPUP_WHEN_SMALL: self.auto_popup_when_small.isChecked(),
                MINIMIZE_FOR_CAPTURE: self.minimize_for_capture.isChecked(),
                SHOW_SHORTCUT_HINTS: self.show_shortcut_hints.isChecked(),
            }
        )
        updated = self._controller.update_settings(
            user_preferences=preferences,
            theme=self.theme.currentData(),
            log_level=self.log_level.currentText(),
            autosave_debounce_seconds=self.autosave_delay.value(),
            backup_retention_count=self.retention.value(),
            soap_daytime_resident=self.soap_daytime_resident.text(),
            er_signature=self.er_signature.text(),
            minimize_after_copy=self.minimize_after_copy.isChecked(),
        )
        if updated is not None:
            self.applied.emit()
            self.accept()
        else:
            self._load()

    def _reset(self) -> None:
        if self._controller.reset_settings() is not None:
            self._load()
            self.applied.emit()
