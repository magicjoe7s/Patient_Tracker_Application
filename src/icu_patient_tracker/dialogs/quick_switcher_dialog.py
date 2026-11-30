"""Keyboard-first jump-to-patient dialog (type a few letters, press Enter)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from uuid import UUID

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import CareMode
from icu_patient_tracker.services.search_service import SearchResult
from icu_patient_tracker.utils.fuzzy_search import text_match_rank

PatientLoader = Callable[[bool], Sequence[SearchResult]]

ACUITY_SWATCH = {
    "critical": "#d1242f",
    "unstable": "#e8590c",
    "watcher": "#d4a72c",
    "stable": "#2da44e",
    "unknown": "#8b949e",
}


def rank_patient(result: SearchResult, query: str) -> int | None:
    """Lower is better: prefix 0, MRN 1, substring 2, typo-tolerant 3; None hides."""
    needle = query.strip().casefold()
    if not needle:
        return 0
    name = result.name.casefold()
    mrn = (result.mrn or "").casefold()
    if name.startswith(needle) or any(word.startswith(needle) for word in name.split()):
        return 0
    if mrn and mrn.startswith(needle):
        return 1
    if needle in name or (mrn and needle in mrn):
        return 2
    fuzzy = text_match_rank((result.name, result.mrn or ""), needle)
    return None if fuzzy is None else 3 + fuzzy


def describe(result: SearchResult) -> str:
    parts = [result.name]
    if result.care_mode is not CareMode.ICU:
        parts[0] += f"  [{result.care_mode.value.upper()}]"
    details = [f"MRN {result.mrn}" if result.mrn else "No MRN", result.species]
    if result.overdue_tasks:
        details.insert(0, f"⚠ {result.overdue_tasks} overdue")
    if result.open_todos:
        details.append(f"{result.open_todos} to-do")
    if result.pending_diagnostics:
        details.append(f"{result.pending_diagnostics} Dx pending")
    return f"{parts[0]}\n{' · '.join(details)}"


class QuickSwitcherDialog(QDialog):
    """Filter the census as you type; Enter jumps to the highlighted patient."""

    def __init__(
        self,
        load_patients: PatientLoader,
        parent: QWidget | None = None,
        *,
        current_patient_id: UUID | None = None,
    ) -> None:
        super().__init__(parent)
        self._load_patients = load_patients
        self._current_patient_id = current_patient_id
        self._patients: tuple[SearchResult, ...] = ()
        self.selected_patient_id: UUID | None = None
        self.setWindowTitle("Go to Patient")
        self.resize(520, 440)
        self.search = QLineEdit()
        self.search.setAccessibleName("Patient name or MRN")
        self.search.setPlaceholderText("Type a name or MRN, then Enter")
        self.search.setClearButtonEnabled(True)
        self.include_inactive = QCheckBox("Include Home / IMC / Archived")
        self.results = QListWidget()
        self.results.setAccessibleName("Matching patients")
        self.results.setAlternatingRowColors(True)
        self.hint = QLabel("↑/↓ choose · Enter open · Esc cancel · Ctrl+F for full chart search")
        self.hint.setObjectName("quickSwitcherHint")
        options = QHBoxLayout()
        options.addWidget(self.include_inactive)
        options.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addLayout(options)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.hint)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        self.include_inactive.toggled.connect(self._reload)
        self.results.itemActivated.connect(lambda _item: self._accept_current())
        self._reload()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Let arrow keys in the search box move the result highlight."""
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            key_event = event if isinstance(event, QKeyEvent) else None
            if key_event is not None:
                key = key_event.key()
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                    step = {
                        Qt.Key.Key_Down: 1,
                        Qt.Key.Key_Up: -1,
                        Qt.Key.Key_PageDown: 5,
                        Qt.Key.Key_PageUp: -5,
                    }[Qt.Key(key)]
                    self._move(step)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._accept_current()
                    return True
        return super().eventFilter(watched, event)

    def _reload(self) -> None:
        self._patients = tuple(self._load_patients(self.include_inactive.isChecked()))
        self._filter(self.search.text())

    def _filter(self, query: str) -> None:
        ranked = [
            (rank, position, result)
            for position, result in enumerate(self._patients)
            if (rank := rank_patient(result, query)) is not None
        ]
        ranked.sort(key=lambda item: (item[0], item[1]))
        self.results.clear()
        current_row = 0
        for row, (_rank, _position, result) in enumerate(ranked):
            item = QListWidgetItem(describe(result))
            item.setData(Qt.ItemDataRole.UserRole, result.patient_id)
            item.setData(
                Qt.ItemDataRole.DecorationRole,
                QColor(ACUITY_SWATCH.get(result.acuity.value, "#8b949e")),
            )
            item.setToolTip(f"Acuity: {result.acuity.value.title()}")
            self.results.addItem(item)
            if not query.strip() and result.patient_id == self._current_patient_id:
                # With an empty query, start one below the current patient so a bare
                # Enter moves forward through the census.
                current_row = min(row + 1, len(ranked) - 1)
        if self.results.count():
            self.results.setCurrentRow(current_row)

    def _move(self, step: int) -> None:
        count = self.results.count()
        if count:
            row = max(0, min(count - 1, self.results.currentRow() + step))
            self.results.setCurrentRow(row)

    def _accept_current(self) -> None:
        item = self.results.currentItem()
        if item is None:
            return
        value = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(value, UUID):
            self.selected_patient_id = value
            self.accept()
