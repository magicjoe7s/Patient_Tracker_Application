"""Selected-day ordered running-problem workflow."""

from __future__ import annotations

from uuid import UUID

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListView,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.dialogs.problem_editor_dialog import ProblemEditorDialog
from icu_patient_tracker.dialogs.problem_review_dialog import ProblemReviewDialog
from icu_patient_tracker.domain.enums import ClinicalPriority, ProblemStatus
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.domain.problem_review import pending_review_count, review_available
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.models import ListRow, StableListModel
from icu_patient_tracker.ui.reentrancy import non_reentrant
from icu_patient_tracker.utils.problem_list_text import normalized_problem_details
from icu_patient_tracker.widgets.patient_summary_panel import PatientSummaryPanel


class ProblemPanel(QWidget):
    """Render ordered daily occurrences and delegate forward lineage mutations."""

    review_status_changed = Signal(str, int)

    def __init__(self, controller: PresentationController, summary: PatientSummaryPanel) -> None:
        super().__init__()
        self._controller = controller
        self._summary = summary
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("problemListEditor")
        self.editor.setAccessibleName("Free-form problem list")
        self.editor.setPlaceholderText("• Problem title\n   • Supporting detail\n• Next problem")
        # Both views edit one document and use the summary's existing autosave/recovery path.
        self.editor.setDocument(summary.running_problems.document())
        summary.problem_editors.append(self.editor)
        self._problems: dict[UUID, Problem] = {}
        self.model = StableListModel()
        self.model.set_movable(True)
        self.list_view = QListView()
        self.list_view.setObjectName("problemList")
        self.list_view.setAccessibleName("Problems for selected hospital day")
        self.list_view.setModel(self.model)
        self.list_view.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list_view.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list_view.setDragDropOverwriteMode(False)
        self.add_button = QPushButton("Add (Alt+A)")
        self.resolve_button = QPushButton("Resolve")
        self.reopen_button = QPushButton("Reopen")
        self.remove_button = QPushButton("Remove")
        self.up_button = QPushButton("Up")
        self.down_button = QPushButton("Down")
        buttons = QGridLayout()
        for index, button in enumerate((
            self.add_button,
            self.resolve_button,
            self.reopen_button,
            self.remove_button,
            self.up_button,
            self.down_button,
        )):
            buttons.addWidget(button, index // 4, index % 4)
        self._review_day_id: UUID | None = None
        self.review_status = QLabel()
        self.review_status.setWordWrap(True)
        self.review_status.setAccessibleName("Daily problem relevance review status")
        self.review_button = QPushButton("Review problems")
        self.review_button.clicked.connect(self.open_review)
        self.review_dialog: ProblemReviewDialog | None = None
        review_header = QHBoxLayout()
        review_header.addWidget(self.review_status, 1)
        review_header.addWidget(self.review_button)
        layout = QVBoxLayout(self)
        layout.addLayout(review_header)
        instructions = QLabel("Edit freely below. Indent supporting details under each problem.")
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        layout.addWidget(self.editor, 3)
        selection_hint = QLabel("Select a problem to reorder, resolve, or remove:")
        selection_hint.setWordWrap(True)
        layout.addWidget(selection_hint)
        layout.addWidget(self.list_view, 1)
        layout.addLayout(buttons)
        self.add_button.clicked.connect(self.quick_add)
        self.resolve_button.clicked.connect(lambda: self._set_status(ProblemStatus.RESOLVED))
        self.reopen_button.clicked.connect(lambda: self._set_status(ProblemStatus.ACTIVE))
        self.remove_button.clicked.connect(self._confirm_remove)
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))
        self.list_view.doubleClicked.connect(self._prompt_edit)
        self.list_view.selectionModel().currentChanged.connect(
            lambda _current, _previous: self._update_action_state()
        )
        self.model.rowsMoved.connect(lambda *_args: self._persist_drag_order())

    def refresh(self) -> None:
        selected = self.selected_id()
        context = self._controller.context
        problems = (
            ()
            if context.patient_id is None or context.hospital_day_id is None
            else self._controller.problems()
        )
        self._problems = {problem.id: problem for problem in problems}
        self.model.replace(
            ListRow(
                problem.id,
                f"• {problem.title}",
                "\n".join(
                    f"   • {line}" for line in normalized_problem_details(problem.description)
                ),
            )
            for problem in problems
        )
        index = self.model.index_for(selected)
        if index.isValid():
            self.list_view.setCurrentIndex(index)
        self._update_action_state()
        self.refresh_review()

    def close_review(self) -> None:
        if self.review_dialog is not None:
            self.review_dialog.hide()
            self.review_dialog.deleteLater()
            self.review_dialog = None

    def open_review(self) -> None:
        if not self._controller.flush_pending():
            return
        self.refresh_review()
        if not self.review_button.isEnabled():
            return
        if self.review_dialog is None:
            self.review_dialog = ProblemReviewDialog(self._controller, self)
            self.review_dialog.changed.connect(self.refresh)
        self.review_dialog.refresh()
        self.review_dialog.open()
        self.review_dialog.raise_()
        self.review_dialog.activateWindow()

    def refresh_review(self) -> None:
        patient, day = self._controller.selected_patient(), self._controller.selected_day()
        day_id = day.id if day else None
        if day_id != self._review_day_id:
            self.close_review()
            self._review_day_id = day_id
        carried: tuple[Problem, ...] = ()
        count = 0
        if patient is not None and day is not None and review_available(patient, day):
            carried = tuple(p for p in day.problem_list.problems if p.source_problem_id is not None)
            count = pending_review_count(patient, day)
        text = (
            (f"Problems: {count} need review" if count else "All carried problems reviewed")
            if carried
            else ""
        )
        self.review_status.setText(text)
        self.review_button.setVisible(bool(carried))
        self.review_button.setEnabled(bool(carried))
        if not carried:
            self.close_review()
        self.review_status_changed.emit(text, count)
        if self.review_dialog is not None:
            self.review_dialog.refresh()

    def add_problem(
        self,
        title: str,
        *,
        description: str = "",
        priority: ClinicalPriority = ClinicalPriority.ROUTINE,
    ) -> bool:
        created = self._controller.add_problem(title, description=description, priority=priority)
        if created is None:
            return False
        self.refresh()
        self.list_view.setCurrentIndex(self.model.index_for(created.id))
        return True

    def prompt_add(self) -> None:
        """Open the shared problem editor for the selected patient and day."""
        self._prompt_add()

    def quick_add(self) -> None:
        """Start a new problem in the shared free-form draft without a modal dialog."""
        if self._controller.context.hospital_day_id is None:
            return
        self.editor.setFocus()
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText("\n• " if self.editor.toPlainText().strip() else "• ")
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()

    def selected_id(self) -> UUID | None:
        value = self.model.identifier(self.list_view.currentIndex())
        return value if isinstance(value, UUID) else None

    @non_reentrant
    def _prompt_add(self) -> None:
        if not self._controller.flush_pending():
            return
        dialog = ProblemEditorDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        if not values.title:
            self._controller.error_raised.emit("Invalid problem", "Problem title is required.")
            return
        created = self._controller.add_problem(
            values.title,
            description=values.description,
        )
        if created is not None:
            self.refresh()
            self.list_view.setCurrentIndex(self.model.index_for(created.id))

    @non_reentrant
    def _prompt_edit(self, index: QModelIndex | None = None) -> None:
        del index
        if not self._controller.flush_pending():
            return
        problem_id = self.selected_id()
        if problem_id is None:
            return
        dialog = ProblemEditorDialog(self, problem=self._problems[problem_id])
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        current = self._problems[problem_id]
        if values.title and self._controller.update_problem(
            problem_id,
            title=values.title,
            description=values.description,
            priority=current.priority,
            assessment=current.assessment,
            plan=current.plan,
            notes=current.notes,
        ):
            self.refresh()

    def _set_status(self, target: ProblemStatus) -> None:
        if not self._controller.flush_pending():
            return
        problem_id = self.selected_id()
        if problem_id is None:
            return
        if self._controller.set_problem_status(problem_id, target):
            self.refresh()

    def _toggle_status(self) -> None:
        """Retain the existing direct test seam."""
        problem_id = self.selected_id()
        if problem_id is None:
            return
        target = (
            ProblemStatus.ACTIVE
            if self._problems[problem_id].status is ProblemStatus.RESOLVED
            else ProblemStatus.RESOLVED
        )
        self._set_status(target)

    @non_reentrant
    def _confirm_remove(self) -> None:
        if not self._controller.flush_pending():
            return
        problem_id = self.selected_id()
        if problem_id is None:
            return
        answer = QMessageBox.question(
            self,
            "Remove problem forward",
            "Remove this problem from the selected day and all later carried occurrences? "
            "Earlier hospital days will remain unchanged.",
        )
        if answer is QMessageBox.StandardButton.Yes and self._controller.remove_problem(problem_id):
            self.refresh()

    def _remove(self) -> None:
        """Retain the existing direct test seam while using forward removal semantics."""
        problem_id = self.selected_id()
        if problem_id is not None and self._controller.remove_problem(problem_id):
            self.refresh()

    def _move(self, offset: int) -> None:
        problem_id = self.selected_id()
        if not self._controller.flush_pending():
            return
        ordered = [problem.id for problem in self._controller.problems()]
        if problem_id is None or problem_id not in ordered:
            return
        position = ordered.index(problem_id)
        target = position + offset
        if 0 <= target < len(ordered):
            ordered[position], ordered[target] = ordered[target], ordered[position]
            if self._controller.reorder_problems(ordered):
                self.refresh()
                self.list_view.setCurrentIndex(self.model.index_for(problem_id))
                self._summary.refresh_running_problems(force=True)

    def _persist_drag_order(self) -> None:
        """Persist the UUID order produced by a drag instead of relying on row text."""
        ordered = [value for value in self.model.identifiers() if isinstance(value, UUID)]
        if not self._controller.flush_pending():
            self.refresh()
            return
        current = {problem.id for problem in self._controller.problems()}
        if set(ordered) == current:
            if self._controller.reorder_problems(ordered):
                self.refresh()
                self._summary.refresh_running_problems(force=True)
        else:
            self.refresh()

    def _update_action_state(self) -> None:
        selected_id = self.selected_id()
        has_selection = selected_id is not None
        selected = self._problems.get(selected_id) if selected_id is not None else None
        self.resolve_button.setEnabled(
            selected is not None and selected.status is not ProblemStatus.RESOLVED
        )
        self.reopen_button.setEnabled(
            selected is not None and selected.status is ProblemStatus.RESOLVED
        )
        self.remove_button.setEnabled(has_selection)
        self.up_button.setEnabled(has_selection)
        self.down_button.setEnabled(has_selection)
