"""Structured selected-day devices with a lossless SOAP-compatible text projection."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime, time
from uuid import UUID

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.dialogs.device_entry_dialog import DeviceEntry, DeviceEntryDialog
from icu_patient_tracker.domain.device import Device
from icu_patient_tracker.domain.enums import DeviceStatus, DeviceType
from icu_patient_tracker.services.instrumentation_service import device_line
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.reentrancy import non_reentrant
from icu_patient_tracker.ui.text_refresh import set_plain_text_safely


@dataclass(frozen=True, slots=True)
class DeviceChoice:
    """Describe the questions needed to place one common device."""

    label: str
    device_type: DeviceType
    location_hint: str = ""
    ask_for_size: bool = True
    ask_for_location: bool = True
    fixed_location: str = ""
    side_location_suffix: str = ""


_DEVICE_CHOICES: tuple[DeviceChoice, ...] = (
    DeviceChoice("Peripheral IVC", DeviceType.PERIPHERAL_IV_CATHETER),
    DeviceChoice(
        "Jugular line",
        DeviceType.CENTRAL_VENOUS_CATHETER,
        "jugular",
        ask_for_location=False,
        side_location_suffix="jugular",
    ),
    DeviceChoice(
        "Long line",
        DeviceType.LONG_LINE,
        ask_for_location=False,
        side_location_suffix="",
    ),
    DeviceChoice("Chest tube", DeviceType.CHEST_TUBE),
    DeviceChoice(
        "U-cath",
        DeviceType.URINARY_CATHETER,
        ask_for_location=False,
        fixed_location="U-cath",
    ),
    DeviceChoice(
        "Fecal foley",
        DeviceType.FECAL_FOLEY,
        ask_for_location=False,
        fixed_location="Fecal foley",
    ),
    DeviceChoice("Drain", DeviceType.ABDOMINAL_DRAIN, ask_for_size=False),
    DeviceChoice("NG tube", DeviceType.NASOGASTRIC_TUBE),
    DeviceChoice("Esophagostomy tube", DeviceType.ESOPHAGOSTOMY_TUBE),
)


class InstrumentationPanel(QWidget):
    """Manage durable devices by checkbox and preserve free-text interoperability."""

    def __init__(self, controller: PresentationController) -> None:
        super().__init__()
        self._controller = controller
        self._loaded_generation = -1
        self._base_values: dict[str, str] = {}
        self._devices: dict[UUID, Device] = {}
        self._rebuilding = False
        self.checkboxes: dict[str, QCheckBox] = {}

        guidance = QLabel(
            "Check a device to record its applicable details and placement date. "
            "Active devices and additional free-text lines carry to the next hospital day."
        )
        guidance.setWordWrap(True)
        choices = QGridLayout()
        for index, choice in enumerate(_DEVICE_CHOICES):
            checkbox = QCheckBox(choice.label)
            checkbox.setObjectName(
                "device_" + choice.label.casefold().replace(" ", "_")
            )
            checkbox.toggled.connect(
                lambda checked, label=choice.label: self._device_toggled(label, checked)
            )
            self.checkboxes[choice.label] = checkbox
            choices.addWidget(checkbox, index // 2, index % 2)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("instrumentationText")
        self.editor.setAccessibleName("Devices for selected hospital day")
        self.editor.setPlaceholderText(
            "Structured devices appear here. Additional instrumentation may be entered "
            "one item per line."
        )
        layout = QVBoxLayout(self)
        layout.addWidget(guidance)
        layout.addLayout(choices)
        layout.addWidget(QLabel("Instrumentation details (SOAP-synchronized)"))
        layout.addWidget(self.editor, 1)
        self.editor.textChanged.connect(self._mark_dirty)

    def refresh(self, *, force: bool = False) -> None:
        generation = self._controller.context.generation
        replace_focused = force or generation != self._loaded_generation
        devices = self._controller.devices() if self._controller.context.hospital_day_id else ()
        active = tuple(device for device in devices if device.status is DeviceStatus.ACTIVE)
        self._devices = {device.id: device for device in active}
        value = "\n".join(device_line(device) for device in active)
        self.editor.blockSignals(True)
        set_plain_text_safely(self.editor, value, force=replace_focused)
        self.editor.blockSignals(False)
        self._rebuilding = True
        try:
            for choice in _DEVICE_CHOICES:
                self.checkboxes[choice.label].setChecked(
                    any(self._matches(device, choice) for device in active)
                )
        finally:
            self._rebuilding = False
        self._loaded_generation = generation
        self._base_values = self.recovery_values()
        self.setEnabled(self._controller.context.hospital_day_id is not None)

    def save(self) -> bool:
        if self._loaded_generation != self._controller.context.generation:
            return False
        lines = tuple(self.editor.toPlainText().splitlines())
        saved = self._controller.replace_device_lines(lines)
        if saved is None:
            return False
        self._base_values = self.recovery_values()
        self._controller.editor_saved("instrumentation")
        return True

    def recovery_values(self) -> dict[str, str]:
        return {"lines": self.editor.toPlainText()}

    def apply_recovery(self, values: dict[str, str]) -> None:
        set_plain_text_safely(self.editor, values.get("lines", ""), force=True)
        self._mark_dirty()

    @non_reentrant
    def _device_toggled(self, label: str, checked: bool) -> None:
        if self._rebuilding:
            return
        choice = next(item for item in _DEVICE_CHOICES if item.label == label)
        matching = next(
            (
                device
                for device in self._devices.values()
                if self._matches(device, choice)
            ),
            None,
        )
        if not checked:
            if matching is not None:
                self._controller.discontinue_device(matching.id)
            return
        if matching is not None:
            return

        entry = self._ask_device_entry(label, choice)
        if entry is None:
            self._restore_checkbox(label)
            return
        location = choice.fixed_location
        if choice.side_location_suffix or choice.device_type is DeviceType.LONG_LINE:
            location = " ".join(
                part for part in (entry.side, choice.side_location_suffix) if part
            )
        elif choice.ask_for_location:
            location = entry.location
        local_zone = datetime.now().astimezone().tzinfo
        placed_at = (
            datetime.combine(entry.placed_on, time(hour=8), tzinfo=local_zone)
            if entry.placed_on is not None
            else None
        )
        if self._controller.add_device(
            choice.device_type, location.strip(), placed_at, size=entry.size or None
        ) is None:
            self._restore_checkbox(label)

    def _ask_device_entry(self, label: str, choice: DeviceChoice) -> DeviceEntry | None:
        """Collect every needed detail on one form instead of a chain of prompts."""
        ask_side = bool(
            choice.side_location_suffix or choice.device_type is DeviceType.LONG_LINE
        )
        dialog = DeviceEntryDialog(
            label,
            ask_size=choice.ask_for_size,
            ask_side=ask_side,
            ask_location=choice.ask_for_location and not ask_side,
            location_hint=choice.location_hint,
            details_optional=sys.platform == "darwin",
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.entry

    def _restore_checkbox(self, label: str) -> None:
        self._rebuilding = True
        self.checkboxes[label].setChecked(False)
        self._rebuilding = False

    @staticmethod
    def _matches(device: Device, choice: DeviceChoice) -> bool:
        if device.device_type is not choice.device_type:
            return False
        if not choice.location_hint:
            return True
        return choice.location_hint in device.anatomical_location.casefold()

    def _mark_dirty(self) -> None:
        self._controller.mark_editor_dirty(
            "instrumentation",
            self._save_pending,
            base_values=self._base_values,
            draft_values=self.recovery_values,
            save_draft=self._save_draft,
        )

    def _save_draft(self, values: dict[str, str]) -> None:
        if self._controller.replace_device_lines(
            tuple(values.get("lines", "").splitlines())
        ) is None:
            raise RuntimeError("Instrumentation text could not be saved.")

    def _save_pending(self) -> None:
        if not self.save():
            raise RuntimeError("Instrumentation text could not be saved.")
