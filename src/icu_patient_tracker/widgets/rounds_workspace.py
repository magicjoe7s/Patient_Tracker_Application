"""Guided census overview and compact patient review workflow."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import (
    ProblemStatus,
    RoundPromotionType,
    RoundShiftType,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.services.rounds_service import RoundsRow
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.models import ListRow, StableListModel

CHECKS = {
    "one_liner": "One-liner",
    "problems": "Problems / plan",
    "tasks": "Tasks / rechecks",
    "diagnostics": "Diagnostics",
    "devices": "Devices",
}


class RoundsWorkspace(QWidget):
    """One active shift, persisted as patient-owned rounds records."""

    exit_requested = Signal()
    open_chart_requested = Signal(str)
    import_scribe_requested = Signal()

    def __init__(self, controller: PresentationController) -> None:
        super().__init__()
        self._controller = controller
        self.shift_id: UUID | None = None
        self.shift_type = RoundShiftType.DAY
        self._patient_id: UUID | None = None
        self._review_id: UUID | None = None
        self._all_rows: tuple[RoundsRow, ...] = ()
        self._reordering = False

        self.title = QLabel("Rounds")
        self.title.setObjectName("roundsTitle")
        self.progress = QLabel("No active shift")
        self.filter = QComboBox()
        self.filter.addItems(
            (
                "All patients",
                "Not reviewed",
                "Reviewed",
                "Watching",
                "Recheck due",
                "Needs hospital day",
                "Left census",
                "Urgent work first",
                "Acuity",
                "Next check",
            )
        )
        self.refresh_button = QPushButton("Refresh roster")
        self.import_scribe_button = QPushButton("Import Scribe Rounds…")
        self.end_button = QPushButton("End Shift")
        top = QHBoxLayout()
        top.addWidget(self.title)
        top.addWidget(self.progress, 1)
        top.addWidget(self.filter)
        top.addWidget(self.refresh_button)
        top.addWidget(self.import_scribe_button)
        top.addWidget(self.end_button)

        self.model = StableListModel()
        self.model.set_movable(True)
        self.census = QListView()
        self.census.setModel(self.model)
        self.census.setDragDropMode(QListView.DragDropMode.InternalMove)
        self.census.setAccessibleName("Rounds census")

        self.patient_header = QLabel("Select a patient")
        self.patient_summary = QLabel()
        self.patient_summary.setWordWrap(True)
        self.open_chart = QPushButton("Open Full Chart")
        self.bind_day = QPushButton("Bind Latest Open Day")
        header = QHBoxLayout()
        header.addWidget(self.patient_header, 1)
        header.addWidget(self.bind_day)
        header.addWidget(self.open_chart)

        checklist_group = QGroupBox("Review checklist")
        checklist_layout = QGridLayout(checklist_group)
        self.checks: dict[str, QCheckBox] = {}
        for row, (key, label) in enumerate(CHECKS.items()):
            check = QCheckBox(label)
            edit = QPushButton("Open")
            edit.clicked.connect(lambda _checked=False, key=key: self._open_section(key))
            checklist_layout.addWidget(check, row, 0)
            checklist_layout.addWidget(edit, row, 1)
            self.checks[key] = check

        self.note_entry = QLineEdit()
        self.note_entry.setPlaceholderText(
            "Timestamped event or scratch note — press Enter to save"
        )
        self.note_entry.setAccessibleName("Rounds quick note")
        self.notes = QListWidget()
        self.notes.setAccessibleName("Saved rounds notes")
        note_buttons = QHBoxLayout()
        self.soap_button = QPushButton("Include in SOAP")
        self.task_button = QPushButton("Make Task")
        self.diagnostic_button = QPushButton("Make Diagnostic")
        self.result_button = QPushButton("Use as Result")
        self.problem_button = QPushButton("Add to Problem")
        self.dismiss_button = QPushButton("Dismiss")
        for button in (
            self.soap_button,
            self.task_button,
            self.diagnostic_button,
            self.result_button,
            self.problem_button,
            self.dismiss_button,
        ):
            note_buttons.addWidget(button)

        self.review_update = QLineEdit()
        self.review_update.setPlaceholderText("Optional concise update for Overnight Course")
        self.recheck = QComboBox()
        for label, value in (
            ("No further check", None),
            ("30 minutes", 30),
            ("60 minutes", 60),
            ("120 minutes", 120),
            ("Custom minutes…", "custom"),
            ("At clock time…", "clock"),
        ):
            self.recheck.addItem(label, value)
        self.mark_button = QPushButton("Mark Reviewed & Next")
        review_row = QHBoxLayout()
        review_row.addWidget(QLabel("Next check:"))
        review_row.addWidget(self.recheck)
        review_row.addWidget(self.mark_button)

        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        detail_layout.addLayout(header)
        detail_layout.addWidget(self.patient_summary)
        detail_layout.addWidget(checklist_group)
        detail_layout.addWidget(QLabel("Timestamped notes"))
        detail_layout.addWidget(self.note_entry)
        detail_layout.addWidget(self.notes, 1)
        detail_layout.addLayout(note_buttons)
        detail_layout.addWidget(self.review_update)
        detail_layout.addLayout(review_row)

        splitter = QSplitter()
        splitter.addWidget(self.census)
        splitter.addWidget(detail)
        splitter.setSizes([320, 800])
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(splitter, 1)

        self.filter.currentTextChanged.connect(lambda _text: self._apply_filter())
        self.refresh_button.clicked.connect(self.refresh)
        self.import_scribe_button.clicked.connect(self.import_scribe_requested)
        self.census.clicked.connect(self._select)
        self.model.rowsMoved.connect(lambda *_args: self._save_order())
        self.note_entry.returnPressed.connect(self._add_note)
        self.notes.itemDoubleClicked.connect(lambda _item: self._edit_note())
        self.soap_button.clicked.connect(lambda: self._promote(RoundPromotionType.SOAP))
        self.task_button.clicked.connect(lambda: self._promote(RoundPromotionType.TASK))
        self.diagnostic_button.clicked.connect(lambda: self._promote(RoundPromotionType.DIAGNOSTIC))
        self.result_button.clicked.connect(self._promote_result)
        self.problem_button.clicked.connect(self._promote_problem)
        self.dismiss_button.clicked.connect(self._dismiss_note)
        self.mark_button.clicked.connect(self.mark_reviewed)
        self.open_chart.clicked.connect(lambda: self._open_section("one_liner"))
        self.bind_day.clicked.connect(self._bind_latest_day)
        self.end_button.clicked.connect(self._end_shift)
        shortcut = QShortcut(QKeySequence("Alt+Return"), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self.mark_reviewed)
        self._mark_shortcut = shortcut
        exit_shortcut = QShortcut(QKeySequence("Escape"), self)
        exit_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        exit_shortcut.activated.connect(self._exit_safely)
        self._exit_shortcut = exit_shortcut

    def begin(self, shift_id: UUID, shift_type: RoundShiftType) -> None:
        self.shift_id = shift_id
        self.shift_type = shift_type
        self.recheck.setCurrentIndex(2 if shift_type is RoundShiftType.OVERNIGHT else 0)
        self.refresh()

    def refresh(self) -> None:
        if self.shift_id is None:
            return
        selected = self._patient_id
        self._all_rows = self._controller.rounds_rows(self.shift_id)
        self.title.setText(f"{self.shift_type.value.title()} Rounds")
        counts: dict[str, int] = {}
        for row in self._all_rows:
            counts[row.state] = counts.get(row.state, 0) + 1
        reviewed = sum(counts.get(state, 0) for state in ("Reviewed", "Watching", "Recheck due"))
        self.progress.setText(
            f"{reviewed}/{len(self._all_rows)} reviewed · "
            f"Not reviewed {counts.get('Not reviewed', 0)} · "
            f"Watching {counts.get('Watching', 0)} · "
            f"Due {counts.get('Recheck due', 0)} · "
            f"Needs day {counts.get('Needs hospital day', 0)} · "
            f"Left {counts.get('Left census', 0)}"
        )
        self._apply_filter()
        if selected is not None:
            index = self.model.index_for(selected)
            if index.isValid():
                self.census.setCurrentIndex(index)
                self._select(index)
                return
        if self.model.rowCount():
            index = self.model.index(0, 0)
            self.census.setCurrentIndex(index)
            self._select(index)

    def _apply_filter(self) -> None:
        selected_filter = self.filter.currentText()
        if selected_filter in {
            "Not reviewed",
            "Reviewed",
            "Watching",
            "Recheck due",
            "Needs hospital day",
            "Left census",
        }:
            visible = tuple(row for row in self._all_rows if row.state == selected_filter)
        else:
            visible = self._all_rows
        if selected_filter == "Urgent work first":
            visible = tuple(sorted(visible, key=lambda row: (not row.urgent_open, row.position)))
        elif selected_filter == "Acuity":
            rank = {"critical": 0, "unstable": 1, "watcher": 2, "stable": 3, "unknown": 4}
            visible = tuple(sorted(visible, key=lambda row: (rank[row.acuity], row.position)))
        elif selected_filter == "Next check":
            visible = tuple(
                sorted(
                    visible,
                    key=lambda row: (
                        row.next_check_at is None,
                        row.next_check_at.timestamp()
                        if row.next_check_at is not None
                        else float("inf"),
                    ),
                )
            )
        self._reordering = True
        self.model.replace(
            ListRow(
                row.patient_id,
                f"{row.patient_name} — {row.state}",
                (
                    f"Next {row.next_check_at.astimezone():%H:%M}"
                    if row.next_check_at is not None
                    else ""
                ),
            )
            for row in visible
        )
        self._reordering = False

    def _select(self, index: QModelIndex) -> None:
        patient_id = self.model.identifier(index)
        row = next((item for item in self._all_rows if item.patient_id == patient_id), None)
        if row is None:
            return
        self._patient_id, self._review_id = row.patient_id, row.review_id
        loaded = self._controller.rounds_review(row.patient_id, row.review_id)
        if loaded is None:
            return
        patient, review = loaded
        day = next(
            (item for item in patient.hospital_days if item.id == review.hospital_day_id), None
        )
        self.patient_header.setText(f"{patient.name} · {row.state} · {patient.code_status.value}")
        if day is None:
            self.patient_summary.setText("No open hospital day. Open the full chart to create one.")
        else:
            problems = [
                item.title
                for item in day.problem_list.problems
                if item.status is not ProblemStatus.RESOLVED
            ]
            important_tasks = [
                item.title
                + (
                    f" [{item.priority.value}]"
                    if item.priority.value in {"urgent", "critical"}
                    else ""
                )
                + (f" due {item.due_at.astimezone():%m/%d %H:%M}" if item.due_at else "")
                for item in day.tasks
                if item.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
                and (
                    item.due_at is not None
                    or item.priority.value in {"urgent", "critical"}
                    or (item.source or "").startswith("rounds:")
                )
            ]
            diagnostics = [
                item.title
                for item in day.tasks
                if item.category is TaskCategory.DIAGNOSTIC
                and item.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
            ]
            results = [
                f"{item.title}: {item.diagnostic_result.result_text}"
                for item in day.tasks
                if item.diagnostic_result is not None
            ]
            devices = [
                f"{item.device_type.value}: {item.anatomical_location}"
                for item in day.instrumentation.active_devices
            ]
            self.patient_summary.setText(
                f"One-liner: {patient.one_line_summary or '#INPUT#'}\n"
                f"Problems: {', '.join(problems) or 'None recorded'}\n"
                f"Due / critical work: {', '.join(important_tasks) or 'None'}\n"
                f"Pending diagnostics: {', '.join(diagnostics) or 'None'}\n"
                f"Available results: {'; '.join(results) or 'None'}\n"
                f"Devices: {', '.join(devices) or 'None'}"
            )
        for check in self.checks.values():
            check.setChecked(False)
        self.notes.clear()
        for note in review.notes:
            if note.status.value == "dismissed":
                continue
            destinations = ", ".join(item.destination.value for item in note.promotions)
            item = QListWidgetItem(
                f"{note.occurred_at.astimezone():%H:%M} — {note.text}"
                + (f"  [{destinations}]" if destinations else "")
            )
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            self.notes.addItem(item)

    def _add_note(self) -> None:
        text = self.note_entry.text().strip()
        if (
            text
            and self._patient_id
            and self._review_id
            and self._controller.add_round_note(self._patient_id, self._review_id, text)
        ):
            self.note_entry.clear()
            self.refresh()

    def _selected_note_id(self) -> UUID | None:
        item = self.notes.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item else None
        return value if isinstance(value, UUID) else None

    def _edit_note(self) -> None:
        note_id = self._selected_note_id()
        if note_id is None or self._patient_id is None or self._review_id is None:
            return
        loaded = self._controller.rounds_review(self._patient_id, self._review_id)
        if loaded is None:
            return
        note = next(
            (item for item in loaded[1].notes if item.id == note_id),
            None,
        )
        if note is None:
            return
        text, accepted = QInputDialog.getMultiLineText(self, "Edit rounds note", "Note:", note.text)
        if accepted and self._controller.edit_round_note(
            self._patient_id, self._review_id, note_id, text
        ):
            self.refresh()

    def _promote(self, destination: RoundPromotionType, target_id: UUID | None = None) -> None:
        note_id = self._selected_note_id()
        if note_id and self._patient_id and self._review_id:
            self._controller.promote_round_note(
                self._patient_id, self._review_id, note_id, destination, target_id
            )
            self.refresh()

    def _promote_problem(self) -> None:
        loaded = self._current_loaded()
        if loaded is None:
            return
        _patient, day = loaded
        problems = [
            item for item in day.problem_list.problems if item.status is not ProblemStatus.RESOLVED
        ]
        labels = [item.title for item in problems]
        if not labels:
            QMessageBox.information(
                self,
                "No active problems",
                "There is no active problem to update.",
            )
            return
        label, accepted = QInputDialog.getItem(
            self, "Add to problem", "Problem:", labels, editable=False
        )
        if accepted and label:
            self._promote(RoundPromotionType.PROBLEM_DETAIL, problems[labels.index(label)].id)

    def _promote_result(self) -> None:
        loaded = self._current_loaded()
        if loaded is None:
            return
        _patient, day = loaded
        tasks = [
            item
            for item in day.tasks
            if item.category is TaskCategory.DIAGNOSTIC
            and item.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
        ]
        labels = [item.title for item in tasks]
        if not labels:
            QMessageBox.information(
                self,
                "No pending diagnostics",
                "There is no pending diagnostic to receive a result.",
            )
            return
        label, accepted = QInputDialog.getItem(
            self, "Record diagnostic result", "Diagnostic:", labels, editable=False
        )
        if accepted and label:
            self._promote(RoundPromotionType.DIAGNOSTIC_RESULT, tasks[labels.index(label)].id)

    def _dismiss_note(self) -> None:
        note_id = self._selected_note_id()
        if note_id and self._patient_id and self._review_id:
            self._controller.dismiss_round_note(self._patient_id, self._review_id, note_id)
            self.refresh()

    def _current_loaded(self) -> tuple[Patient, HospitalDay] | None:
        if not self._patient_id or not self._review_id:
            return None
        loaded = self._controller.rounds_review(self._patient_id, self._review_id)
        if loaded is None:
            return None
        patient, review = loaded
        day = next(
            (item for item in patient.hospital_days if item.id == review.hospital_day_id), None
        )
        return None if day is None else (patient, day)

    def mark_reviewed(self) -> None:
        if not self._patient_id or not self._review_id:
            return
        loaded = self._controller.rounds_review(self._patient_id, self._review_id)
        if loaded is None:
            return
        warnings = list(self._controller.services.rounds.warnings(*loaded))
        unchecked = [label for key, label in CHECKS.items() if not self.checks[key].isChecked()]
        if unchecked:
            warnings.append("Not confirmed: " + ", ".join(unchecked))
        acknowledged = False
        if warnings:
            answer = QMessageBox.warning(
                self,
                "Complete review with warnings?",
                "\n".join(f"• {item}" for item in warnings),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer is not QMessageBox.StandardButton.Yes:
                return
            acknowledged = True
        next_check = self._next_check_at()
        if next_check is False:
            return
        completed = self._controller.mark_rounds_reviewed(
            self._patient_id,
            self._review_id,
            tuple(key for key, check in self.checks.items() if check.isChecked()),
            review_update=self.review_update.text(),
            warnings_acknowledged=acknowledged,
            next_check_at=next_check,
        )
        if completed is not None:
            self.review_update.clear()
            self.refresh()
            self._move_patient(1)

    def _next_check_at(self) -> datetime | None | Literal[False]:
        """Return the next check time, None for no check, or False when cancelled."""
        value = self.recheck.currentData()
        if value is None or self.shift_type is RoundShiftType.DAY:
            return None
        now = datetime.now().astimezone()
        if isinstance(value, int):
            return now + timedelta(minutes=value)
        if value == "custom":
            minutes, accepted = QInputDialog.getInt(self, "Next check", "Minutes:", 60, 1, 720)
            return now + timedelta(minutes=minutes) if accepted else False
        raw, accepted = QInputDialog.getText(self, "Next check", "Clock time (HH:MM):")
        if not accepted:
            return False
        try:
            hour, minute = (int(part) for part in raw.split(":", 1))
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            return target + timedelta(days=1) if target <= now else target
        except ValueError:
            QMessageBox.warning(self, "Invalid time", "Enter a 24-hour time such as 02:30.")
            return False

    def _move_patient(self, offset: int) -> None:
        count = self.model.rowCount()
        if count:
            current = self.census.currentIndex().row()
            index = self.model.index((current + offset) % count, 0)
            self.census.setCurrentIndex(index)
            self._select(index)

    def _save_order(self) -> None:
        if not self._reordering and self.shift_id is not None and self.filter.currentIndex() == 0:
            self._controller.reorder_rounds(
                self.shift_id,
                tuple(value for value in self.model.identifiers() if isinstance(value, UUID)),
            )

    def _bind_latest_day(self) -> None:
        if self._patient_id is None or self._review_id is None:
            return
        loaded = self._controller.rounds_review(self._patient_id, self._review_id)
        if loaded is None:
            return
        open_days = [item for item in loaded[0].hospital_days if item.end_at is None]
        if not open_days:
            QMessageBox.information(
                self, "No open hospital day", "Open the full chart and create a hospital day first."
            )
            return
        day = max(open_days, key=lambda item: item.start_at)
        if self._controller.rebind_rounds_day(self._patient_id, self._review_id, day.id):
            self.refresh()

    def _open_section(self, key: str) -> None:
        destinations = {
            "one_liner": "charting",
            "problems": "problems",
            "tasks": "tasks",
            "diagnostics": "diagnostics",
            "devices": "devices",
        }
        if self._patient_id is not None and self._controller.select_patient(self._patient_id):
            if key == "problems":
                loaded = self._current_loaded()
                if loaded is None or not self._controller.select_day(loaded[1].id):
                    return
            self.open_chart_requested.emit(destinations[key])

    def _end_shift(self) -> None:
        if self.shift_id is None:
            return
        warnings = self._controller.services.rounds.completion_warnings(self.shift_id)
        publication_message = (
            "Approved overnight content will be added to SOAP."
            if self.shift_type is RoundShiftType.OVERNIGHT
            else "The day-rounds review history will be retained."
        )
        answer = QMessageBox.warning(
            self,
            "End rounds shift?",
            ("\n".join(f"• {item}" for item in warnings) or "All patients reviewed.")
            + f"\n\n{publication_message}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer is QMessageBox.StandardButton.Yes and self._controller.end_rounds(self.shift_id):
            self.exit_requested.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._exit_safely()
            event.accept()
            return
        super().keyPressEvent(event)

    def _exit_safely(self) -> None:
        if self.note_entry.text().strip():
            self._add_note()
            if self.note_entry.text().strip():
                return
        self.exit_requested.emit()
