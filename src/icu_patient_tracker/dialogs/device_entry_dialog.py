"""Single-form device placement entry (replaces a chain of one-question prompts)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)


@dataclass(frozen=True, slots=True)
class DeviceEntry:
    size: str
    side: str
    location: str
    placed_on: date


def parse_placed_date(text: str, today: date) -> date:
    """Accept MM-DD (current year), M/D, or blank for today."""
    value = text.strip()
    if not value:
        return today
    for candidate, pattern in (
        (f"{today.year}-{value}", "%Y-%m-%d"),
        (f"{today.year}/{value}", "%Y/%m/%d"),
    ):
        try:
            return datetime.strptime(candidate, pattern).date()
        except ValueError:
            continue
    raise ValueError("Enter the date as MM-DD.")


class DeviceEntryDialog(QDialog):
    """Ask only the questions a device type needs, on one form; Enter saves."""

    def __init__(
        self,
        label: str,
        *,
        ask_size: bool,
        ask_side: bool,
        ask_location: bool,
        location_hint: str = "",
        parent: QWidget | None = None,
        today: date | None = None,
    ) -> None:
        super().__init__(parent)
        self._today = today or date.today()
        self._ask_location = ask_location
        self.setWindowTitle(f"Add {label}")
        form = QFormLayout()
        self.size_input = QLineEdit()
        self.size_input.setAccessibleName("Device size")
        self.right = QRadioButton("&Right")
        self.left = QRadioButton("&Left")
        self.right.setChecked(True)
        sides = QButtonGroup(self)
        sides.addButton(self.right)
        sides.addButton(self.left)
        side_row = QHBoxLayout()
        side_row.addWidget(self.right)
        side_row.addWidget(self.left)
        side_row.addStretch(1)
        self.location_input = QLineEdit(location_hint)
        self.location_input.setAccessibleName("Device location")
        self.placed_input = QLineEdit(self._today.strftime("%m-%d"))
        self.placed_input.setAccessibleName("Date placed (MM-DD)")
        self.placed_input.setToolTip("MM-DD; leave blank for today")
        if ask_size:
            form.addRow("Size:", self.size_input)
        if ask_side:
            form.addRow("Side:", side_row)
        if ask_location:
            form.addRow("Location:", self.location_input)
        form.addRow("Placed (MM-DD):", self.placed_input)
        self.error = QLabel()
        self.error.setObjectName("deviceEntryError")
        self.error.hide()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        self._ask_side = ask_side
        self.entry: DeviceEntry | None = None
        first = (
            self.size_input if ask_size
            else self.right if ask_side
            else self.location_input if ask_location
            else self.placed_input
        )
        first.setFocus()

    def _submit(self) -> None:
        if self._ask_location and not self.location_input.text().strip():
            self._show_error("Enter a location.")
            return
        try:
            placed_on = parse_placed_date(self.placed_input.text(), self._today)
        except ValueError as error:
            self._show_error(str(error))
            return
        self.entry = DeviceEntry(
            size=self.size_input.text().strip(),
            side=("Right" if self.right.isChecked() else "Left") if self._ask_side else "",
            location=self.location_input.text().strip(),
            placed_on=placed_on,
        )
        self.accept()

    def _show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.show()
