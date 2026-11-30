"""Actionable non-modal hourly reminder digest."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from icu_patient_tracker.domain.enums import TaskCategory
from icu_patient_tracker.domain.general_task import is_general
from icu_patient_tracker.services.reminder_service import DigestEntry, HourlyDigest


class ReminderDigestDialog(QDialog):
    """Display and complete current clinical work from the hourly popup."""

    snoozed = Signal()
    task_completed = Signal(object, object)

    def __init__(self, digest: HourlyDigest, parent: object = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(
            "Housekeeping reminder" if digest.is_housekeeping else "Hourly clinical digest"
        )
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(540, 480)
        self._entries = self._unique_entries(digest)
        self._completed: set[tuple[object, object]] = set()
        self.summary = QLabel(
            f"Open housekeeping tasks: {len(self._entries)}"
            if digest.is_housekeeping
            else f"Open To Do / POCUS: {digest.open_todo_count}    "
            f"Open diagnostics: {digest.open_diagnostic_count}"
        )
        self.progress = QLabel()
        self.grouping = QComboBox()
        self.grouping.setAccessibleName("Group reminder tasks by")
        self.grouping.addItem("Patient", "patient")
        self.grouping.addItem("Task type", "task_type")
        grouping_row = QHBoxLayout()
        grouping_row.addWidget(QLabel("Group by:"))
        grouping_row.addWidget(self.grouping)
        grouping_row.addStretch(1)
        self.content = QTreeWidget()
        self.content.setObjectName("hourlyDigestContent")
        self.content.setHeaderHidden(True)
        self.content.setRootIsDecorated(True)
        self.content.setAlternatingRowColors(True)
        self.content.itemChanged.connect(self._item_changed)
        self.grouping.currentIndexChanged.connect(self._populate)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.snooze_button = buttons.addButton(
            "Snooze 5 minutes", QDialogButtonBox.ButtonRole.ActionRole
        )
        buttons.rejected.connect(self.close)
        self.snooze_button.clicked.connect(self._snooze)
        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addLayout(grouping_row)
        layout.addWidget(self.progress)
        layout.addWidget(self.content)
        layout.addWidget(buttons)
        self._populate()
        self._empty_close_timer = QTimer(self)
        self._empty_close_timer.setSingleShot(True)
        self._empty_close_timer.setInterval(3000)
        self._empty_close_timer.timeout.connect(self.close)
        if not digest.has_content and not self._entries:
            self.summary.setText(
                "No housekeeping tasks pending. Closing in 3 seconds."
                if digest.is_housekeeping
                else "No tasks or diagnostics pending. Closing in 3 seconds."
            )
            self.grouping.setEnabled(False)
            self.snooze_button.setEnabled(False)
            self._empty_close_timer.start()

    def _snooze(self) -> None:
        self.snoozed.emit()
        self.close()

    @staticmethod
    def _unique_entries(digest: HourlyDigest) -> tuple[DigestEntry, ...]:
        entries: dict[tuple[object, object], DigestEntry] = {}
        sections = (digest.housekeeping,) if digest.is_housekeeping else (
            digest.due,
            digest.urgent,
            digest.open_todos,
            digest.pending_diagnostics,
            digest.follow_up,
            digest.housekeeping,
        )
        for section in sections:
            for entry in section:
                entries.setdefault((entry.patient_id, entry.task_id), entry)
        return tuple(
            sorted(
                entries.values(),
                key=lambda entry: (
                    entry.patient_name.casefold(),
                    entry.day_number,
                    entry.category.value,
                    entry.title.casefold(),
                ),
            )
        )

    def _populate(self, _index: int = -1) -> None:
        self.content.blockSignals(True)
        self.content.clear()
        mode = self.grouping.currentData()
        groups: dict[object, list[DigestEntry]] = {}
        for entry in self._entries:
            key: object = entry.patient_id if mode == "patient" else entry.category
            groups.setdefault(key, []).append(entry)
        ordered_groups = sorted(
            groups.values(),
            key=lambda entries: (
                entries[0].patient_name.casefold()
                if mode == "patient"
                else self._category_label(entries[0].category).casefold()
            ),
        )
        for entries in ordered_groups:
            first = entries[0]
            heading = (
                first.patient_name if mode == "patient" else self._category_label(first.category)
            )
            group = QTreeWidgetItem([heading])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled)
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            self.content.addTopLevelItem(group)
            for entry in entries:
                identity = (entry.patient_id, entry.task_id)
                task = QTreeWidgetItem([self._entry_text(entry, mode=str(mode))])
                task.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                task.setData(0, Qt.ItemDataRole.UserRole, identity)
                task.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if identity in self._completed
                    else Qt.CheckState.Unchecked,
                )
                if identity in self._completed:
                    task.setFlags(task.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                group.addChild(task)
            group.setExpanded(True)
        if not self._entries:
            empty = QTreeWidgetItem(["No tasks."])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.content.addTopLevelItem(empty)
        self.content.blockSignals(False)
        self._update_progress()

    def _item_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        identity = item.data(0, Qt.ItemDataRole.UserRole)
        if item.checkState(0) is not Qt.CheckState.Checked or not isinstance(identity, tuple):
            return
        if identity in self._completed:
            return
        patient_id, task_id = identity
        self._completed.add(identity)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
        self._update_progress()
        self.task_completed.emit(patient_id, task_id)

    def _update_progress(self) -> None:
        completed = len(self._completed)
        remaining = max(0, len(self._entries) - completed)
        self.progress.setText(f"{remaining} remaining    {completed} completed")

    @staticmethod
    def _category_label(category: TaskCategory) -> str:
        return {
            TaskCategory.CLINICAL: "To Do",
            TaskCategory.POCUS: "POCUS",
            TaskCategory.DIAGNOSTIC: "Diagnostics",
            TaskCategory.ADMINISTRATIVE: "Administrative",
            TaskCategory.HOUSEKEEPING: "Housekeeping",
        }[category]

    @classmethod
    def _entry_text(cls, entry: DigestEntry, *, mode: str) -> str:
        if is_general(entry.patient_id):
            return entry.title
        if mode == "patient":
            return f"Day {entry.day_number} · {cls._category_label(entry.category)} · {entry.title}"
        return f"{entry.patient_name} · Day {entry.day_number} · {entry.title}"
