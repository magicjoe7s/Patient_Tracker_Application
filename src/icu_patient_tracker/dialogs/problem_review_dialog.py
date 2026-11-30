"""Focused, resumable queue of pending daily problem reviews."""

from __future__ import annotations

from copy import deepcopy
from uuid import UUID

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import ProblemStatus
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.ui.controller import PresentationController


class ProblemReviewDialog(QDialog):
    """Show only pending problems, saving each decision before advancing."""

    changed = Signal()

    def __init__(self, controller: PresentationController, parent: QWidget) -> None:
        super().__init__(parent)
        self._controller = controller
        self._context = (controller.context.patient_id, controller.context.hospital_day_id)
        self._pending: dict[UUID, Problem] = {}
        self._selected_id: UUID | None = None
        self._editing = False
        self._undo: tuple[tuple[Problem, ...], tuple[Problem, ...]] | None = None
        self.setWindowTitle("Review problems")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(800, 500)
        self.context_label = QLabel()
        self.context_label.setTextFormat(Qt.TextFormat.PlainText)
        self.progress = QLabel()
        self.pending_list = QListWidget()
        self.pending_list.setAccessibleName("Problems still needing review")
        self.pending_list.setMinimumWidth(180)
        self.pending_list.setMaximumWidth(300)
        self.pending_list.currentItemChanged.connect(self._selection_changed)
        self.title_label = QLabel()
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setWordWrap(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Problem supporting details")
        self.accept_button = QPushButton("Accept / Still relevant")
        self.resolve_button = QPushButton("Resolve")
        self.edit_button = QPushButton("Edit")
        actions = QHBoxLayout()
        for button in (self.accept_button, self.resolve_button, self.edit_button):
            actions.addWidget(button)
            button.setAutoDefault(False)
        view = QWidget()
        view_layout = QVBoxLayout(view)
        view_layout.addWidget(self.title_label)
        view_layout.addWidget(self.details, 1)
        view_layout.addLayout(actions)
        self.title = QLineEdit()
        self.title.setAccessibleName("Problem title")
        self.description = QPlainTextEdit()
        self.description.setAccessibleName("Edit supporting details")
        self.save_button = QPushButton("Save & accept")
        self.cancel_button = QPushButton("Cancel edit")
        edit_actions = QHBoxLayout()
        edit_actions.addWidget(self.save_button)
        edit_actions.addWidget(self.cancel_button)
        edit = QWidget()
        edit_layout = QVBoxLayout(edit)
        edit_layout.addWidget(QLabel("Problem"))
        edit_layout.addWidget(self.title)
        edit_layout.addWidget(QLabel("Supporting details"))
        edit_layout.addWidget(self.description, 1)
        edit_layout.addLayout(edit_actions)
        self.pages = QStackedWidget()
        self.pages.addWidget(view)
        self.pages.addWidget(edit)
        self.complete = QLabel("All problems reviewed.")
        self.complete.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pages.addWidget(self.complete)
        body = QHBoxLayout()
        body.addWidget(self.pending_list, 1)
        body.addWidget(self.pages, 2)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.undo_button = QPushButton("Undo last action")
        self.close_button = QPushButton("Close")
        self.close_button.setAutoDefault(False)
        footer = QHBoxLayout()
        footer.addWidget(self.undo_button)
        footer.addStretch()
        footer.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.context_label)
        layout.addWidget(self.progress)
        layout.addLayout(body, 1)
        layout.addWidget(self.message)
        layout.addLayout(footer)
        self.accept_button.clicked.connect(lambda: self._apply("accept"))
        self.resolve_button.clicked.connect(lambda: self._apply("resolve"))
        self.edit_button.clicked.connect(self._begin_edit)
        self.save_button.clicked.connect(lambda: self._apply("edit"))
        self.cancel_button.clicked.connect(self._cancel_edit)
        self.undo_button.clicked.connect(self._undo_action)
        self.close_button.clicked.connect(self.reject)
        self.refresh()

    def _same_context(self) -> bool:
        return self._context == (
            self._controller.context.patient_id, self._controller.context.hospital_day_id
        )

    def refresh(self) -> None:
        if not self._same_context():
            self.hide()
            return
        patient, day = self._controller.selected_patient(), self._controller.selected_day()
        if patient is None or day is None:
            return
        self.context_label.setText(
            f"{patient.name} · Hospital day {day.day_number} · {day.calendar_date:%b %d, %Y}"
        )
        previous_row = max(0, self.pending_list.currentRow())
        self._pending = {p.id: p for p in day.problem_list.problems if p.needs_relevance_review}
        self.progress.setText(f"{len(self._pending)} remaining")
        self.pending_list.blockSignals(True)
        self.pending_list.clear()
        selected_row = None
        for row, problem in enumerate(self._pending.values()):
            item = QListWidgetItem(problem.title)
            item.setData(Qt.ItemDataRole.UserRole, problem.id)
            self.pending_list.addItem(item)
            if problem.id == self._selected_id:
                selected_row = row
        self.pending_list.setCurrentRow(
            selected_row if selected_row is not None else min(previous_row, len(self._pending) - 1)
        )
        self.pending_list.blockSignals(False)
        self._selection_changed()
        self.undo_button.setEnabled(self._undo is not None and not self._editing)

    def _selection_changed(self, *_args: object) -> None:
        item = self.pending_list.currentItem()
        selected = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if selected != self._selected_id:
            self._editing = False
        self._selected_id = selected
        self.pending_list.setEnabled(not self._editing)
        if selected is None:
            self.pages.setCurrentIndex(2)
            return
        problem = self._pending[selected]
        self.title_label.setText(problem.title)
        self.details.setPlainText(problem.description or "No supporting details.")
        self.pages.setCurrentIndex(1 if self._editing else 0)

    def _begin_edit(self) -> None:
        problem = self._pending.get(self._selected_id) if self._selected_id is not None else None
        if problem is None:
            return
        self._editing = True
        self.title.setText(problem.title)
        self.description.setPlainText(problem.description)
        self.pages.setCurrentIndex(1)
        self.pending_list.setEnabled(False)
        self.undo_button.setEnabled(False)
        self.message.clear()
        self.title.setFocus()

    def _cancel_edit(self) -> None:
        self._editing = False
        self.message.clear()
        self.refresh()

    def reject(self) -> None:
        if self._editing:
            self._cancel_edit()
        else:
            super().reject()

    def _snapshot(self, problem: Problem) -> tuple[Problem, ...]:
        patient, day = self._controller.selected_patient(), self._controller.selected_day()
        if patient is None or day is None:
            return ()
        return tuple(
            deepcopy(p)
            for d in patient.hospital_days if d.day_number >= day.day_number
            for p in d.problem_list.problems if p.lineage_id == problem.lineage_id
        )

    def _apply(self, action: str) -> None:
        if not self._same_context() or not self._controller.flush_pending():
            return
        problem = self._pending.get(self._selected_id) if self._selected_id is not None else None
        if problem is None:
            return
        if action == "edit" and not self.title.text().strip():
            self.message.setText("Problem title is required.")
            self.title.setFocus()
            return
        before = self._snapshot(problem)
        result: Problem | tuple[Problem, ...] | None
        if action == "accept":
            result = self._controller.set_problem_reviewed(problem.id, True)
        elif action == "resolve":
            result = self._controller.set_problem_status(problem.id, ProblemStatus.RESOLVED)
        else:
            result = self._controller.update_problem(
                problem.id, confirm_review=True, title=self.title.text().strip(),
                description=self.description.toPlainText(), priority=problem.priority,
            )
        if result is None:
            self.message.setText("The change could not be saved. This problem still needs review.")
            return
        after = self._snapshot(problem)
        self._undo = (before, after)
        self._editing = False
        self.message.clear()
        self.refresh()
        self.changed.emit()

    def _undo_action(self) -> None:
        if not self._same_context() or self._undo is None:
            return
        before, after = self._undo
        if self._controller.undo_problem_review(before, after) is None:
            self.message.setText("Could not undo. The problem may have changed since this review.")
            return
        self._selected_id = before[0].id
        self._undo = None
        self.message.clear()
        self.refresh()
        self.changed.emit()
