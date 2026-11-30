"""Derived four-pane cross-patient task board."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from uuid import UUID

from PySide6.QtCore import QByteArray, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QKeyEvent, QMoveEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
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

from icu_patient_tracker.domain.enums import TaskCategory, TaskStatus
from icu_patient_tracker.domain.general_task import GENERAL_LABEL, is_general
from icu_patient_tracker.services.exceptions import ApplicationServiceError
from icu_patient_tracker.services.task_service import TaskBoardRow
from icu_patient_tracker.ui.background_task_board import BackgroundTaskBoard
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.models import ListRow, StableListModel
from icu_patient_tracker.ui.reentrancy import non_reentrant

CHECKBOX_HIDE_DELAY_MS = 350
CHECKBOX_COMMIT_DELAY_MS = 25
BOARD_LAYOUT_PREFERENCE = "task_board_layout"


class TaskBoardPane(QGroupBox):
    """Render one category from immutable board projections."""

    navigated = Signal()
    diagnostic_result_requested = Signal(object)

    def __init__(
        self,
        title: str,
        category: TaskCategory,
        controller: PresentationController,
        parent: QWidget | None = None,
        *,
        snapshot: Callable[[], tuple[TaskBoardRow, ...]] | None = None,
    ) -> None:
        super().__init__(title, parent)
        self._category = category
        self._controller = controller
        self._snapshot = snapshot
        self._rows: dict[UUID, TaskBoardRow] = {}
        self._pending_checks: dict[UUID, bool] = {}
        self._pending_commits: dict[UUID, bool] = {}
        self._flushing_checks = False
        self._check_timers: dict[UUID, QTimer] = {}
        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(CHECKBOX_COMMIT_DELAY_MS)
        self._commit_timer.timeout.connect(self._flush_checkbox_changes)
        self._quick_patient_id = controller.context.patient_id
        self._quick_drafts: dict[UUID, str] = {}
        self.quick_entry = QLineEdit()
        self.quick_entry.setAccessibleName(f"Quick add {title}")
        self.quick_entry.setPlaceholderText(
            "Quick housekeeping note — Enter to add"
            if category is TaskCategory.HOUSEKEEPING
            else "Quick note — Enter to add"
        )
        self.quick_entry.setToolTip(
            "Add to the General pile (not tied to any patient)"
            if category is TaskCategory.HOUSEKEEPING
            else "Add a note to the selected patient's latest hospital day"
        )
        self.quick_entry.returnPressed.connect(self._add)
        controller.context_changed.connect(lambda _context: self._quick_patient_changed())
        self.model = StableListModel()
        self.list_view = QListView()
        self.list_view.setObjectName("taskBoardList")
        self.list_view.setAccessibleName(f"{title} task board")
        self.list_view.setModel(self.model)
        self.hide_completed = QCheckBox("Hide completed")
        config = self._controller.settings()
        stored = config.user_preferences.get("task_hide_completed", {}) if config else {}
        self.hide_completed.setChecked(
            stored.get(category.value, True) if isinstance(stored, dict) else True
        )
        self.add_button = QPushButton("Add")
        self.add_button.setAutoDefault(False)
        self.edit_button = QPushButton("Edit")
        self.toggle_button = QPushButton("Complete / Reopen")
        self.result_button = QPushButton("Enter Result")
        self.result_button.setVisible(category is TaskCategory.DIAGNOSTIC)
        self.delete_button = QPushButton("Delete")
        self._buttons_layout = QGridLayout()
        self._buttons = (
            self.edit_button,
            self.toggle_button,
            self.result_button,
            self.delete_button,
        )
        for index, button in enumerate(self._buttons):
            button.setAutoDefault(False)
            self._buttons_layout.addWidget(button, 0, index)
        quick_row = QHBoxLayout()
        quick_row.addWidget(self.quick_entry, 1)
        quick_row.addWidget(self.add_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.hide_completed)
        layout.addLayout(quick_row)
        layout.addWidget(self.list_view)
        layout.addLayout(self._buttons_layout)
        self.hide_completed.toggled.connect(self._hide_completed_changed)
        self.model.check_state_changed.connect(self._queue_checkbox_change)
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.toggle_button.clicked.connect(self._toggle)
        self.result_button.clicked.connect(self._request_result)
        self.delete_button.clicked.connect(self._delete)
        self.list_view.doubleClicked.connect(self._navigate)
        self.list_view.selectionModel().currentChanged.connect(
            lambda _current, _previous: self._update_actions()
        )
        self._update_actions()
        self._quick_patient_changed()

    def set_narrow_layout(self, narrow: bool) -> None:
        """Wrap actions so side-by-side lists fit on a normal monitor."""
        for button in self._buttons:
            self._buttons_layout.removeWidget(button)
        for index, button in enumerate(self._buttons):
            self._buttons_layout.addWidget(
                button, index // 2 if narrow else 0, index % 2 if narrow else index
            )

    def refresh(self) -> None:
        if self._flushing_checks:
            return
        selected = self.selected_row()
        snapshot = (
            self._snapshot()
            if self._snapshot is not None
            else self._controller.task_board(self._category, include_completed=True)
        )
        rows = tuple(
            row
            for row in snapshot
            if row.task.category is self._category
            and (
                not self.hide_completed.isChecked()
                or (
                    row.task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
                    and self._pending_commits.get(row.task.id) is not True
                )
            )
        )
        self._rows = {row.task.id: row for row in rows}
        self.model.replace(self._list_row(row) for row in rows)
        if selected is not None:
            index = self.model.index_for(selected.task.id)
            if index.isValid():
                self.list_view.setCurrentIndex(index)
        self._update_actions()

    def _list_row(self, row: TaskBoardRow) -> ListRow:
        return ListRow(
            row.task.id,
            (
                self._controller.diagnostic_result_line(row.task, include_checkbox=False)
                if self._category is TaskCategory.DIAGNOSTIC
                else ("✓ " if row.task.status is TaskStatus.COMPLETED else "") + row.task.title
            ),
            (
                " · ".join(filter(None, (GENERAL_LABEL, row.task.description)))
                if is_general(row.patient_id)
                else f"{row.patient_name} · ICU {row.day_number} · {row.day_label} · "
                f"{row.patient_status.value}"
            ),
            self._pending_checks.get(
                row.task.id,
                self._pending_commits.get(row.task.id, row.task.status is TaskStatus.COMPLETED),
            ),
        )

    def selected_row(self) -> TaskBoardRow | None:
        identifier = self.model.identifier(self.list_view.currentIndex())
        return self._rows.get(identifier) if isinstance(identifier, UUID) else None

    @non_reentrant
    def _add(self) -> None:
        self.quick_entry.setFocus()
        title = self.quick_entry.text().strip()
        general = self._category is TaskCategory.HOUSEKEEPING
        if not title or (self._quick_patient_id is None and not general):
            return
        created = self._controller.add_board_task(
            title,
            category=self._category,
        )
        if created is not None:
            self.quick_entry.clear()
            if not general and self._quick_patient_id is not None:
                self._quick_drafts.pop(self._quick_patient_id, None)
            self.refresh()
            index = self.model.index_for(created.id)
            if index.isValid():
                self.list_view.setCurrentIndex(index)
                self.list_view.scrollTo(index)
        self.quick_entry.setFocus()

    def _quick_patient_changed(self) -> None:
        if self._category is TaskCategory.HOUSEKEEPING:
            # The General pile has one draft and never depends on the selection.
            self.quick_entry.setEnabled(True)
            self.add_button.setEnabled(True)
            return
        patient_id = self._controller.context.patient_id
        if patient_id != self._quick_patient_id:
            if self._quick_patient_id is not None:
                self._quick_drafts[self._quick_patient_id] = self.quick_entry.text()
            self._quick_patient_id = patient_id
            self.quick_entry.setText(self._quick_drafts.get(patient_id, "") if patient_id else "")
        self.quick_entry.setEnabled(patient_id is not None)
        self.add_button.setEnabled(patient_id is not None)

    @non_reentrant
    def _edit(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        title, accepted = QInputDialog.getText(
            self, "Edit note", f"{row.patient_name} — note:", text=row.task.title
        )
        if not accepted:
            return
        title = title.strip()
        if not title:
            self._delete()
            return
        if self._controller.update_board_task(
            row,
            title=title,
            category=row.task.category,
            priority=row.task.priority,
            bucket=row.task.bucket,
            carry_forward=row.task.carry_forward,
        ):
            self.refresh()

    def _toggle(self) -> None:
        row = self.selected_row()
        if row is not None and self._controller.toggle_board_task(row):
            self.refresh()

    def _queue_checkbox_change(self, identifier: object, checked: bool) -> None:
        """Briefly show the checkmark, then hide completed rows before persistence."""
        if isinstance(identifier, UUID):
            self._pending_checks[identifier] = checked
            timer = self._check_timers.get(identifier)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setTimerType(Qt.TimerType.PreciseTimer)
                timer.setInterval(CHECKBOX_HIDE_DELAY_MS)
                timer.timeout.connect(lambda task_id=identifier: self._hide_checked_row(task_id))
                self._check_timers[identifier] = timer
            timer.start()

    def _hide_checked_row(self, task_id: UUID) -> None:
        """Give visible feedback on schedule even when persistence is momentarily slow."""
        timer = self._check_timers.pop(task_id, None)
        if timer is not None:
            timer.deleteLater()
        checked = self._pending_checks.pop(task_id, None)
        if checked is None:
            return
        self._pending_commits[task_id] = checked
        if checked and self.hide_completed.isChecked():
            self.model.replace(
                self._list_row(self._rows[identifier])
                for identifier in self.model.identifiers()
                if isinstance(identifier, UUID)
                and identifier != task_id
                and identifier in self._rows
            )
            self._update_actions()
        if not self._commit_timer.isActive():
            self._commit_timer.start()

    def _flush_checkbox_changes(self) -> None:
        changes = self._pending_commits
        self._pending_commits = {}
        self._flushing_checks = True
        try:
            for task_id, checked in changes.items():
                row = self._rows.get(task_id)
                if row is None:
                    continue
                completed = row.task.status is TaskStatus.COMPLETED
                if checked != completed:
                    self._controller.toggle_board_task(row)
        finally:
            self._flushing_checks = False
        self.refresh()

    def _hide_completed_changed(self, hidden: bool) -> None:
        config = self._controller.settings()
        if config is not None:
            preferences = dict(config.user_preferences)
            stored = preferences.get("task_hide_completed", {})
            by_category = dict(stored) if isinstance(stored, dict) else {}
            by_category[self._category.value] = hidden
            preferences["task_hide_completed"] = by_category
            self._controller.update_settings(user_preferences=preferences)
        self.refresh()

    def reload_hide_preference(self) -> None:
        config = self._controller.settings()
        stored = config.user_preferences.get("task_hide_completed", {}) if config else {}
        hidden = stored.get(self._category.value, True) if isinstance(stored, dict) else True
        self.hide_completed.blockSignals(True)
        self.hide_completed.setChecked(hidden)
        self.hide_completed.blockSignals(False)
        self.refresh()

    @non_reentrant
    def _delete(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        answer = QMessageBox.question(
            self,
            "Delete task lineage",
            "Delete this task and every carried occurrence in its lineage?",
        )
        if answer is QMessageBox.StandardButton.Yes and self._controller.delete_board_task_lineage(
            row
        ):
            self.refresh()

    def _request_result(self) -> None:
        row = self.selected_row()
        if row is not None:
            self.diagnostic_result_requested.emit(row)

    def _navigate(self, index: QModelIndex | None = None) -> None:
        del index
        row = self.selected_row()
        if row is None:
            return
        if self._category is TaskCategory.DIAGNOSTIC:
            self.diagnostic_result_requested.emit(row)
        elif self._category is TaskCategory.HOUSEKEEPING:
            self._edit()
        elif self._controller.select_task_board_row(row):
            self.navigated.emit()

    def _update_actions(self) -> None:
        enabled = self.selected_row() is not None
        self.edit_button.setEnabled(enabled)
        self.toggle_button.setEnabled(enabled)
        self.result_button.setEnabled(enabled)
        self.delete_button.setEnabled(enabled)


class TaskBoardDialog(QDialog):
    """Present four synchronized views without storing any board-owned task state."""

    navigated = Signal()
    diagnostic_result_requested = Signal(object)

    _PANES = (
        ("Pending Diagnostics + Follow-up", TaskCategory.DIAGNOSTIC),
        ("All Patients To Do", TaskCategory.CLINICAL),
        ("POCUS", TaskCategory.POCUS),
        ("General Housekeeping", TaskCategory.HOUSEKEEPING),
    )

    def __init__(self, controller: PresentationController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._rows: tuple[TaskBoardRow, ...] = ()
        self._restoring_layout = True
        self._layout_save_timer = QTimer(self)
        self._layout_save_timer.setSingleShot(True)
        self._layout_save_timer.setInterval(350)
        self._layout_save_timer.timeout.connect(self._save_layout)
        config = controller.settings()
        raw_layout = config.user_preferences.get(BOARD_LAYOUT_PREFERENCE, {}) if config else {}
        self._stored_layout = raw_layout if isinstance(raw_layout, dict) else {}
        default_order = [category for _, category in self._PANES]
        stored_order = self._stored_layout.get("order")
        self._pane_order = (
            [TaskCategory(value) for value in stored_order]
            if isinstance(stored_order, list)
            and len(stored_order) == len(default_order)
            and set(str(value) for value in stored_order) == {c.value for c in default_order}
            else default_order
        )
        stored_mode = self._stored_layout.get("layout")
        self._layout_mode = stored_mode if stored_mode in ("grid", "columns", "stacked") else "grid"
        self._row_splitters: list[QSplitter] = []
        self._restore_sizes_on_show = True
        self._focus_quick_entry_on_show = True
        self._loaded = False
        self._reader = BackgroundTaskBoard(
            lambda: controller.task_board(include_completed=True), self
        )
        self._reader.ready.connect(self._apply_rows)
        self._reader.failed.connect(self._load_failed)
        self.load_status = QLabel("Loading tasks…")
        self.load_status.setAccessibleName("Task Board loading status")
        self.setWindowTitle("ICU Tracker Task Board")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setMinimumSize(900, 600)
        self.resize(1100, 680)
        self.panes: dict[TaskCategory, TaskBoardPane] = {}
        self.category_toggles: dict[TaskCategory, QCheckBox] = {}
        category_row = QHBoxLayout()
        stored_visible = self._stored_layout.get("visible_categories")
        visible_categories = (
            {str(value) for value in stored_visible}
            if isinstance(stored_visible, list)
            else {c.value for c in default_order}
        )
        for title, category in self._PANES:
            label = {
                TaskCategory.CLINICAL: "To Do",
                TaskCategory.POCUS: "POCUS",
                TaskCategory.DIAGNOSTIC: "Diagnostics",
                TaskCategory.HOUSEKEEPING: "Housekeeping",
            }[category]
            toggle = QCheckBox(label)
            toggle.setChecked(category.value in visible_categories)
            toggle.toggled.connect(
                lambda visible, category=category: self._set_category_visible(category, visible)
            )
            self.category_toggles[category] = toggle
            category_row.addWidget(toggle)
            pane = TaskBoardPane(title, category, controller, self, snapshot=lambda: self._rows)
            pane.navigated.connect(self.navigated)
            pane.diagnostic_result_requested.connect(self.diagnostic_result_requested)
            self.panes[category] = pane
            pane.setVisible(toggle.isChecked())
        self.splitter = QSplitter(self)
        self.splitter.setAccessibleName("Task Board list arrangement")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.splitterMoved.connect(self._queue_layout_save)
        self._arrange_panes()
        self.arrange_button = QPushButton("Arrange Lists…")
        self.arrange_button.setAutoDefault(False)
        self.arrange_button.clicked.connect(self._prompt_arrange)
        category_row.addWidget(self.arrange_button)
        refresh_button = QPushButton("Refresh")
        close_button = QPushButton("Close")
        refresh_button.setAutoDefault(False)
        close_button.setAutoDefault(False)
        refresh_button.clicked.connect(self.request_refresh)
        close_button.clicked.connect(self.hide)
        guidance = QLabel(
            "Check or update a row; double-click to jump to its patient and hospital day."
        )
        guidance.setObjectName("taskBoardGuidance")
        self.quick_patient_label = QLabel()
        self.quick_patient_label.setTextFormat(Qt.TextFormat.PlainText)
        self.quick_patient_label.setAccessibleName("Quick entry patient")
        self.quick_patient_label.setWordWrap(True)
        controller.context_changed.connect(lambda _context: self._update_quick_patient_label())
        self._update_quick_patient_label()
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(refresh_button)
        buttons.addWidget(close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(guidance)
        layout.addWidget(self.quick_patient_label)
        layout.addWidget(self.load_status)
        layout.addLayout(category_row)
        layout.addWidget(self.splitter, 1)
        layout.addLayout(buttons)
        geometry = self._stored_layout.get("geometry")
        if isinstance(geometry, str) and len(geometry) <= 8192:
            with suppress(ValueError, UnicodeEncodeError):
                self.restoreGeometry(QByteArray.fromHex(geometry.encode("ascii")))
        self._restoring_layout = False

    def _arrange_panes(self) -> None:
        """Reuse the task panes while changing only their visual containers."""
        for pane in self.panes.values():
            pane.setParent(self)
        while self.splitter.count():
            child = self.splitter.widget(0)
            assert child is not None
            child.setParent(None)
            child.deleteLater()
        self._row_splitters = []
        self.splitter.setOrientation(
            Qt.Orientation.Horizontal if self._layout_mode == "columns" else Qt.Orientation.Vertical
        )
        if self._layout_mode == "grid":
            for offset in range(0, len(self._pane_order), 2):
                row = QSplitter(Qt.Orientation.Horizontal, self.splitter)
                row.setChildrenCollapsible(False)
                row.splitterMoved.connect(self._queue_layout_save)
                self._row_splitters.append(row)
                for category in self._pane_order[offset : offset + 2]:
                    row.addWidget(self.panes[category])
        else:
            for category in self._pane_order:
                self.splitter.addWidget(self.panes[category])
        for category, pane in self.panes.items():
            pane.set_narrow_layout(self._layout_mode == "columns")
            pane.setVisible(self.category_toggles[category].isChecked())
        self._update_row_visibility()
        for splitter in [self.splitter, *self._row_splitters]:
            splitter.setSizes([1000] * splitter.count())

    def _update_quick_patient_label(self) -> None:
        patient = self._controller.selected_patient()
        self.quick_patient_label.setText(
            f"Quick add to: {patient.name}"
            + (f" · ID {patient.mrn}" if patient.mrn else "")
            + " · latest hospital day"
            if patient is not None
            else "Select a patient in the tracker to add a note."
        )

    def _focus_quick_entry(self) -> None:
        if not self.isVisible():
            return
        for category in (TaskCategory.HOUSEKEEPING, *self._pane_order):
            pane = self.panes[category]
            if pane.isVisible() and pane.quick_entry.isEnabled():
                pane.quick_entry.setFocus()
                return

    def _update_row_visibility(self) -> None:
        for index, row in enumerate(self._row_splitters):
            row.setVisible(
                any(
                    self.category_toggles[category].isChecked()
                    for category in self._pane_order[index * 2 : index * 2 + 2]
                )
            )

    @non_reentrant
    def _prompt_arrange(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Arrange Task Board Lists")
        mode = QComboBox()
        for label, value in (
            ("2 x 2 grid", "grid"),
            ("Side by side", "columns"),
            ("Stacked vertically", "stacked"),
        ):
            mode.addItem(label, value)
        mode.setCurrentIndex(mode.findData(self._layout_mode))
        order = QListWidget()
        order.setAccessibleName("Task Board list order")
        for category in self._pane_order:
            item = QListWidgetItem(self.panes[category].title())
            item.setData(Qt.ItemDataRole.UserRole, category.value)
            order.addItem(item)
        order.setCurrentRow(0)

        def move(offset: int) -> None:
            position = order.currentRow()
            target = position + offset
            if 0 <= position < order.count() and 0 <= target < order.count():
                item = order.takeItem(position)
                order.insertItem(target, item)
                order.setCurrentRow(target)

        controls = QHBoxLayout()
        for label, offset in (("Move Up", -1), ("Move Down", 1)):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, offset=offset: move(offset))
            controls.addWidget(button)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Layout"))
        layout.addWidget(mode)
        layout.addWidget(QLabel("List order (left to right, then top to bottom)"))
        layout.addWidget(order)
        layout.addLayout(controls)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_arrangement(
                str(mode.currentData()),
                tuple(
                    TaskCategory(order.item(i).data(Qt.ItemDataRole.UserRole))
                    for i in range(order.count())
                ),
            )

    def set_arrangement(self, mode: str, order: tuple[TaskCategory, ...]) -> None:
        if mode not in ("grid", "columns", "stacked"):
            raise ValueError("Unknown Task Board layout.")
        if len(order) != len(self.panes) or set(order) != set(self.panes):
            raise ValueError("The arrangement must contain each task list once.")
        self._restoring_layout = True
        self._layout_mode = mode
        self._pane_order = list(order)
        self._arrange_panes()
        self._restoring_layout = False
        self._save_layout()

    def _queue_layout_save(self, *_args: object) -> None:
        if not self._restoring_layout and self.isVisible():
            self._layout_save_timer.start()

    def _save_layout(self) -> None:
        if self._restoring_layout:
            return
        self._layout_save_timer.stop()
        config = self._controller.settings()
        if config is None:
            return
        state: dict[str, object] = {
            "layout": self._layout_mode,
            "order": [category.value for category in self._pane_order],
            "visible_categories": [
                c.value for c, t in self.category_toggles.items() if t.isChecked()
            ],
            "splitters": [self.splitter.sizes(), *(row.sizes() for row in self._row_splitters)],
            "geometry": bytes(self.saveGeometry().toHex().data()).decode("ascii"),
        }
        preferences = dict(config.user_preferences)
        if preferences.get(BOARD_LAYOUT_PREFERENCE) != state:
            preferences[BOARD_LAYOUT_PREFERENCE] = state
            try:
                self._controller.services.settings.update(user_preferences=preferences)
            except ApplicationServiceError as error:
                # Remembering window layout must never reopen an error window
                # while the user is dismissing the board or exiting the app.
                logging.getLogger(__name__).warning("Task Board layout was not saved: %s", error)

    def _restore_splitter_sizes(self) -> None:
        self._restoring_layout = True
        sizes = self._stored_layout.get("splitters")
        if isinstance(sizes, list):
            for splitter, values in zip([self.splitter, *self._row_splitters], sizes, strict=False):
                if (
                    isinstance(values, list)
                    and len(values) == splitter.count()
                    and all(type(value) is int and 0 <= value <= 1_000_000 for value in values)
                    and any(values)
                ):
                    splitter.setSizes(values)
        self._restoring_layout = False

    def refresh(self) -> None:
        """Apply one authoritative read after a mutation, invalidating any older background read."""
        self._reader.cancel()
        try:
            rows = self._controller.task_board(include_completed=True)
        except Exception as error:
            self._load_failed(str(error))
            return
        self._apply_rows(rows)

    def request_refresh(self) -> None:
        self.load_status.setText("Refreshing tasks…" if self._loaded else "Loading tasks…")
        self.load_status.show()
        self._reader.request()

    def _apply_rows(self, rows: tuple[TaskBoardRow, ...]) -> None:
        self._rows = rows
        self._loaded = True
        self._update_quick_patient_label()
        for pane in self.panes.values():
            pane.refresh()
        self.load_status.hide()

    def _load_failed(self, message: str) -> None:
        logging.getLogger(__name__).warning("Task Board refresh failed: %s", message)
        self.load_status.setText(
            "Could not refresh tasks; showing the last loaded list. Click Refresh to retry."
            if self._loaded
            else "Could not load tasks. Click Refresh to retry."
        )
        self.load_status.show()

    def _set_category_visible(self, category: TaskCategory, visible: bool) -> None:
        self.panes[category].setVisible(visible)
        self._update_row_visibility()
        self._save_layout()

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        if hasattr(self, "_layout_save_timer"):
            self._queue_layout_save()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_layout_save_timer"):
            self._queue_layout_save()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._restore_sizes_on_show:
            self._restore_sizes_on_show = False
            self._restoring_layout = True
            QTimer.singleShot(0, self._restore_splitter_sizes)
        if self._focus_quick_entry_on_show:
            self._focus_quick_entry_on_show = False
            QTimer.singleShot(0, self._focus_quick_entry)
        self.request_refresh()

    def hideEvent(self, event: QHideEvent) -> None:
        self._save_layout()
        self._reader.cancel()
        super().hideEvent(event)
