"""Shared-context clinical notes, Problems, and Sandbox popup for EMR work."""

from __future__ import annotations

from uuid import UUID

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QMouseEvent, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizeGrip,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import CareMode, SOAPDocumentType
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.text_refresh import set_plain_text_safely
from icu_patient_tracker.widgets.patient_summary_panel import PatientSummaryPanel
from icu_patient_tracker.widgets.problem_panel import ProblemPanel
from icu_patient_tracker.widgets.sandbox_panel import SandboxMarkdownEdit
from icu_patient_tracker.widgets.soap_panel import (
    SOAPMarkdownEdit,
    move_template_placeholder,
)
from icu_patient_tracker.widgets.sync_notice import SyncNoticeBar


class PatientPopup(QDialog):
    """Edit canonical selected-day text while the main workspace is hidden."""

    returned_to_main = Signal()
    save_requested = Signal()
    new_patient_requested = Signal()
    find_patient_requested = Signal()

    NORMAL_SIZE = (420, 480)
    COMPACT_SIZE = (240, 48)

    def __init__(
        self,
        controller: PresentationController,
        parent: QWidget | None = None,
        *,
        summary: PatientSummaryPanel,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self._controller = controller
        self._document_id: UUID | None = None
        self._loaded_generation = -1
        self._base_soap_values: dict[str, str] = {}
        self._base_sandbox_values: dict[str, str] = {}
        self._mode = "soap"
        self._document_type = SOAPDocumentType.DAILY
        self._compact = False
        self._drag_offset: QPoint | None = None
        self._drag_origin: QPoint | None = None
        self._drag_started = False
        self._carets: dict[tuple[UUID, UUID, str], tuple[int, int]] = {}
        self._loaded_caret_key: tuple[UUID, UUID, str] | None = None
        self.setObjectName("patientPopup")
        self.setWindowTitle("Patient Popup")
        self.resize(*self.NORMAL_SIZE)
        self._expanded_size = self.size()

        self.main_button = QPushButton("Main")
        self.tabs = QTabBar()
        self.tabs.setAccessibleName("Popup editor tabs")
        self.tabs.setExpanding(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.compact_button = QPushButton("Min")
        self.compact_button.setToolTip("Collapse to floating box (Alt+M)")
        self.previous_button = QPushButton("<")
        self.previous_button.setAccessibleName("Previous patient")
        self.next_button = QPushButton(">")
        self.next_button.setAccessibleName("Next patient")
        self.copy_button = QPushButton("Copy to EMR")
        self.copy_button.setAccessibleName("Copy note to EMR")
        self._pinned = True
        controls = QHBoxLayout()
        for widget in (
            self.main_button,
            self.previous_button,
            self.next_button,
            self.copy_button,
        ):
            controls.addWidget(widget)

        self.patient_label = QLabel("No patient selected")
        self.patient_label.setObjectName("popupPatientHeader")
        self.patient_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.patient_label.setMinimumWidth(0)
        self.patient_label.setCursor(Qt.CursorShape.SizeAllCursor)
        self.patient_label.setToolTip("Drag here to move the popup")
        title_row = QHBoxLayout()
        title_row.addWidget(self.patient_label, 1)
        title_row.addWidget(self.compact_button)
        self.size_grip = QSizeGrip(self)
        self.size_grip.setToolTip("Drag to resize")
        self.day_label = QLabel("Select a hospital day")
        self.day_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Reads as text on the day line so it needs no row of its own, and never takes
        # focus, so the caret stays in the note after copying.
        self.mrn_button = QPushButton("No MRN")
        self.mrn_button.setObjectName("popupMrnButton")
        self.mrn_button.setAutoDefault(False)
        self.mrn_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mrn_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mrn_button.setStyleSheet(
            "QPushButton { min-height: 0; padding: 0 4px; border: none;"
            " background: transparent; }"
            "QPushButton:hover:enabled { text-decoration: underline; }"
        )
        self._mrn_feedback = QTimer(self)
        self._mrn_feedback.setSingleShot(True)
        self._mrn_feedback.setInterval(1500)
        self._mrn_feedback.timeout.connect(self.refresh_identity)
        self._mrn_feedback_patient: UUID | None = None
        self.status_label = QLabel("No editor loaded")
        self.status_label.setAccessibleName("Patient popup save status")

        self.soap_editor = SOAPMarkdownEdit()
        self.soap_editor.setAccessibleName("Popup SOAP Markdown")
        self.soap_editor.setTabChangesFocus(False)
        self.sandbox_editor = SandboxMarkdownEdit()
        self.sandbox_editor.setAccessibleName("Popup Sandbox Markdown")
        self.sandbox_editor.setTabChangesFocus(False)
        self.editors = QStackedWidget()
        self.editors.addWidget(self.soap_editor)
        self.editors.addWidget(self.sandbox_editor)
        self.problems = ProblemPanel(controller, summary)
        self.editors.addWidget(self.problems)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(3)
        layout.addLayout(title_row)
        layout.addLayout(controls)
        layout.addWidget(self.tabs)
        day_row = QHBoxLayout()
        day_row.setSpacing(0)
        day_row.addStretch(1)
        day_row.addWidget(self.day_label)
        day_row.addWidget(self.mrn_button)
        day_row.addStretch(1)
        layout.addLayout(day_row)
        layout.addWidget(self.editors, 1)
        self.sync_notice = SyncNoticeBar(controller)
        layout.addWidget(self.sync_notice)
        footer = QHBoxLayout()
        footer.addWidget(self.status_label, 1)
        footer.addWidget(self.size_grip)
        layout.addLayout(footer)

        self.main_button.clicked.connect(self.return_to_main)
        self.compact_button.clicked.connect(self.toggle_compact)
        self.previous_button.clicked.connect(lambda: self.select_relative_patient(-1))
        self.next_button.clicked.connect(lambda: self.select_relative_patient(1))
        self.copy_button.clicked.connect(self.copy_to_emr)
        self.mrn_button.clicked.connect(self.copy_mrn)
        self.soap_editor.textChanged.connect(lambda: self._mark_dirty("soap"))
        self.sandbox_editor.textChanged.connect(lambda: self._mark_dirty("sandbox"))
        self.soap_editor.placeholder_requested.connect(self._move_soap_placeholder)
        self._controller.context_changed.connect(lambda _context: self.refresh(force=True))
        self._controller.save_status_changed.connect(self.status_label.setText)

        QShortcut(QKeySequence("Escape"), self, self.return_to_main)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, lambda: self.set_mode("sandbox"))
        QShortcut(QKeySequence("Ctrl+Shift+O"), self, lambda: self.set_mode("soap"))
        QShortcut(QKeySequence("Alt+M"), self, self.toggle_compact)
        for sequence, offset in (("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1)):
            QShortcut(QKeySequence(sequence), self, lambda offset=offset: self.move_tab(offset))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._pinned)
        self._update_mode_controls()
        for drag_surface in (
            self.main_button,
            self.compact_button,
            self.patient_label,
            self.day_label,
            self.status_label,
        ):
            drag_surface.installEventFilter(self)

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_compact(self) -> bool:
        return self._compact

    def show_for(self, mode: str = "soap") -> None:
        """Load the shared context and activate the requested editor."""
        self.set_mode(mode, restore_caret=False)
        self.refresh(force=True)
        self._restore_caret()
        self.activate_editor()

    def activate_editor(self) -> None:
        """Restore the popup without reloading or discarding the active draft."""
        self.set_compact(False)
        self.showNormal()
        self._ensure_on_screen()
        self.raise_()
        self.activateWindow()
        self._current_editor().setFocus()

    def _ensure_on_screen(self) -> None:
        """Recover an overflowing popup at the left edge of its current screen."""
        screen = QApplication.screenAt(self.frameGeometry().topLeft()) or self.screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        if available.contains(self.frameGeometry()):
            return
        self.resize(
            min(self.width(), available.width()),
            min(self.height(), available.height()),
        )
        y = max(available.top(), min(self.y(), available.bottom() - self.height() + 1))
        self.move(available.left(), y)

    def refresh(self, *, force: bool = False) -> None:
        """Reload canonical values unless this popup owns unsaved text."""
        generation = self._controller.context.generation
        if (
            not force
            and self._controller.context.is_dirty
            and generation == self._loaded_generation
        ):
            return
        patient = self._controller.selected_patient()
        day = self._controller.selected_day()
        normalized = self._normalized_mode(self._mode)
        self._mode = normalized
        caret_key = self._caret_key()
        restore_caret = caret_key != self._loaded_caret_key
        self._document_type = {
            "admission": SOAPDocumentType.ADMISSION,
            "progress": SOAPDocumentType.PROGRESS,
        }.get(normalized, SOAPDocumentType.DAILY)
        self.editors.setCurrentWidget(
            self.problems if normalized == "problems" else self._current_editor()
        )
        self._update_mode_controls()
        self.problems.refresh()
        documents = (
            tuple(
                item
                for item in day.soap_documents
                if item.document_type is self._document_type
            )
            if day is not None
            else ()
        )
        document = documents[-1] if documents else None
        if day is not None and document is None and self._mode not in {"sandbox", "problems"}:
            document = self._controller.save_soap(
                None, markdown_text="", document_type=self._document_type
            )
        if document is not None and not document.markdown_text:
            document = self._controller.ensure_soap_markdown(document.id)
        replace_focused = force or generation != self._loaded_generation
        self._load_soap(document, force=replace_focused)
        self._set_text(
            self.sandbox_editor,
            day.sandbox_text if day is not None else "",
            force=replace_focused,
        )
        self._base_sandbox_values = {"markdown_text": self.sandbox_editor.toPlainText()}
        self._loaded_generation = generation
        self.refresh_identity()
        self.day_label.setText(
            "Select a hospital day"
            if day is None or patient is None
            else (
                f"{patient.care_mode.value.upper()} {day.day_number} · "
                f"{day.calendar_date.isoformat()}"
            )
        )
        enabled = patient is not None and day is not None
        self.editors.setEnabled(enabled)
        self.copy_button.setEnabled(enabled)
        active_count = len(self._controller.patients())
        self.previous_button.setEnabled(active_count > 0)
        self.next_button.setEnabled(active_count > 0)
        self.status_label.setText("Loaded" if enabled else "No editor loaded")
        # Saves and background projections refresh this same view after a pause.
        # Its live cursor owns the position; the saved caret is only for navigation.
        self._loaded_caret_key = caret_key
        if restore_caret:
            self._restore_caret()

    def set_mode(self, mode: str, *, restore_caret: bool = True) -> None:
        normalized = self._normalized_mode(mode)
        changed = normalized != self._mode
        if changed:
            self._save_caret()
            if not self._controller.flush_pending():
                self.status_label.setText("Save failed; tab remains open")
                self._update_mode_controls()
                return
            self._mode = normalized
        self._document_type = {
            "admission": SOAPDocumentType.ADMISSION,
            "progress": SOAPDocumentType.PROGRESS,
        }.get(normalized, SOAPDocumentType.DAILY)
        self.editors.setCurrentWidget(
            self.problems if normalized == "problems" else self._current_editor()
        )
        self._update_mode_controls()
        if changed:
            self.refresh(force=True)
        if restore_caret and not self._compact:
            self._restore_caret()

    def _normalized_mode(self, mode: str) -> str:
        if mode in {"sandbox", "problems"}:
            return mode
        patient = self._controller.selected_patient()
        if patient is not None and patient.care_mode is CareMode.ER:
            return "admission"
        if patient is not None and patient.care_mode is CareMode.HOSPITALIST:
            return "progress"
        return "soap"

    def _tab_changed(self, index: int) -> None:
        if index >= 0:
            self.set_mode(self.tabs.tabData(index))

    def move_tab(self, offset: int) -> None:
        self.tabs.setCurrentIndex((self.tabs.currentIndex() + offset) % self.tabs.count())

    def toggle_compact(self) -> None:
        self.set_compact(not self._compact)

    def set_compact(self, compact: bool) -> None:
        if compact == self._compact:
            return
        self._save_caret()
        if compact:
            self._expanded_size = self.size()
        self._compact = compact
        for widget in (
            self.main_button,
            self.tabs,
            self.size_grip,
            self.previous_button,
            self.next_button,
            self.copy_button,
            self.mrn_button,
            self.day_label,
            self.editors,
            self.status_label,
        ):
            widget.setVisible(not compact)
        self.compact_button.setText("Full" if compact else "Min")
        self.refresh_identity()
        if compact:
            self.setFixedSize(*self.COMPACT_SIZE)
        else:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16_777_215, 16_777_215)
            self.resize(self._expanded_size)
        if not compact:
            self._ensure_on_screen()
            self._restore_caret()

    def select_relative_patient(self, offset: int) -> bool:
        """Wrap through the admitted census after safely saving the outgoing context."""
        patients = self._controller.patients()
        if not patients:
            return False
        self._save_caret()
        current_id = self._controller.context.patient_id
        current = next(
            (index for index, patient in enumerate(patients) if patient.id == current_id),
            None,
        )
        destination = 0 if current is None else (current + offset) % len(patients)
        return self._controller.select_patient(patients[destination].id)

    def refresh_identity(self) -> None:
        """Show the selected patient's name and MRN, or a brief copy confirmation."""
        patient = self._controller.selected_patient()
        mrn = patient.mrn if patient is not None else None
        self.patient_label.setText(patient.name if patient is not None else "No patient selected")
        self.mrn_button.setText(
            f"· MRN {mrn} ⧉" if mrn else "· No MRN" if patient is not None else ""
        )
        self.mrn_button.setToolTip("Copy MRN (Ctrl+Alt+M)" if mrn else "No MRN recorded")
        self.mrn_button.setAccessibleName(f"Copy MRN {mrn}" if mrn else "No MRN recorded")
        self.mrn_button.setEnabled(bool(mrn))
        if (
            patient is not None
            and patient.id == self._mrn_feedback_patient
            and self._mrn_feedback.isActive()
        ):
            # The collapsed popup shows only the name, so confirm there instead.
            target = self.patient_label if self._compact else self.mrn_button
            target.setText("MRN copied ✓" if self._compact else "· MRN copied ✓")

    def copy_mrn(self) -> bool:
        """Copy only the MRN and stay open, so the note can be copied next."""
        patient = self._controller.selected_patient()
        if patient is None or not patient.mrn:
            self.status_label.setText("No MRN recorded")
            return False
        if not self._controller.copy_mrn():
            self.status_label.setText("MRN was not copied")
            return False
        self._mrn_feedback_patient = patient.id
        self._mrn_feedback.start()
        self.refresh_identity()
        return True

    def copy_to_emr(self) -> bool:
        """Copy the patient's note from any tab and mark it uploaded, as in Main."""
        if not self._controller.flush_pending():
            self.status_label.setText("Save failed; note was not copied")
            return False
        document_type, label = self._note_target()
        day = self._controller.selected_day()
        document = next(
            (
                item
                for item in reversed(day.soap_documents if day is not None else ())
                if item.document_type is document_type
            ),
            None,
        )
        if document is None and document_type is not SOAPDocumentType.DAILY:
            # Without an id the clipboard service falls back to the daily SOAP.
            self.status_label.setText(f"No {label} to copy")
            return False
        self._save_caret()
        copied = self._controller.copy_soap(
            document.id if document is not None else None, label=label
        )
        if not copied:
            self.status_label.setText("Copy failed")
            return False
        self.status_label.setText(f"{label} copied and marked uploaded")
        if self._controller.minimize_after_copy():
            self.set_compact(True)
        return True

    def _note_target(self) -> tuple[SOAPDocumentType, str]:
        patient = self._controller.selected_patient()
        if patient is not None and patient.care_mode is CareMode.ER:
            return SOAPDocumentType.ADMISSION, "APSO"
        if patient is not None and patient.care_mode is CareMode.HOSPITALIST:
            return SOAPDocumentType.PROGRESS, "Daily Clinical Summary"
        return SOAPDocumentType.DAILY, "SOAP"

    def return_to_main(self) -> bool:
        """Commit popup edits before restoring the main workspace."""
        self._save_caret()
        if not self._controller.flush_pending():
            self.status_label.setText("Save failed; popup remains open")
            return False
        self.hide()
        self.returned_to_main.emit()
        return True

    def closeEvent(self, event: QCloseEvent) -> None:
        self._save_caret()
        if not self._controller.flush_pending():
            self.status_label.setText("Save failed; popup remains open")
            event.ignore()
            return
        event.accept()
        self.returned_to_main.emit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched
            in {
                self.main_button,
                self.compact_button,
                self.patient_label,
                self.day_label,
                self.status_label,
            }
            and isinstance(event, QMouseEvent)
            and self._handle_drag_event(
                event,
                preserve_click=watched in {self.main_button, self.compact_button},
            )
        ):
            return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._handle_drag_event(event):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._handle_drag_event(event):
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._handle_drag_event(event):
            super().mouseReleaseEvent(event)

    def _handle_drag_event(self, event: QMouseEvent, *, preserve_click: bool = False) -> bool:
        if event.button() is Qt.MouseButton.LeftButton:
            if event.type() is QEvent.Type.MouseButtonPress:
                self._drag_origin = event.globalPosition().toPoint()
                self._drag_offset = self._drag_origin - self.frameGeometry().topLeft()
                self._drag_started = False
                return not preserve_click
            if event.type() is QEvent.Type.MouseButtonRelease:
                dragged = self._drag_started
                self._drag_offset = None
                self._drag_origin = None
                self._drag_started = False
                return dragged or not preserve_click
        if (
            event.type() is QEvent.Type.MouseMove
            and self._drag_offset is not None
            and self._drag_origin is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            distance = (event.globalPosition().toPoint() - self._drag_origin).manhattanLength()
            if not self._drag_started and distance < QApplication.startDragDistance():
                return False
            self._drag_started = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            return True
        return False

    def _mark_dirty(self, mode: str) -> None:
        if self._loaded_generation != self._controller.context.generation:
            return
        self.status_label.setText("Unsaved")
        saver = self._save_soap if mode == "soap" else self._save_sandbox
        base_values = self._base_soap_values if mode == "soap" else self._base_sandbox_values
        editor = self.soap_editor if mode == "soap" else self.sandbox_editor

        def draft_values() -> dict[str, str]:
            return {"markdown_text": editor.toPlainText()}

        if mode == "soap":
            document_id = self._document_id

            def save_draft(values: dict[str, str]) -> None:
                self._save_soap_draft(document_id, values)

        else:
            save_draft = self._save_sandbox_draft
        self._controller.mark_editor_dirty(
            {"admission": "er-apso", "progress": "er-progress"}.get(self._mode, self._mode),
            saver,
            base_values=base_values,
            draft_values=draft_values,
            save_draft=save_draft,
        )

    def _save_soap_draft(
        self, document_id: UUID | None, values: dict[str, str]
    ) -> None:
        if self._controller.save_soap(
            document_id,
            markdown_text=values.get("markdown_text", ""),
            document_type=self._document_type,
        ) is None:
            raise RuntimeError("Popup SOAP could not be saved.")

    def _save_sandbox_draft(self, values: dict[str, str]) -> None:
        if self._controller.save_sandbox(values.get("markdown_text", "")) is None:
            raise RuntimeError("Popup Sandbox could not be saved.")

    def _save_soap(self) -> None:
        if self._loaded_generation != self._controller.context.generation:
            raise RuntimeError("Popup SOAP context changed before save.")
        document = self._controller.save_soap(
            self._document_id,
            markdown_text=self.soap_editor.toPlainText(),
            document_type=self._document_type,
        )
        if document is None:
            raise RuntimeError("Popup SOAP could not be saved.")
        self._document_id = document.id
        self.status_label.setText("Saved")

    def _save_sandbox(self) -> None:
        if self._loaded_generation != self._controller.context.generation:
            raise RuntimeError("Popup Sandbox context changed before save.")
        if self._controller.save_sandbox(self.sandbox_editor.toPlainText()) is None:
            raise RuntimeError("Popup Sandbox could not be saved.")
        self.status_label.setText("Saved")

    def _load_soap(self, document: SOAPDocument | None, *, force: bool = False) -> None:
        self._document_id = document.id if document is not None else None
        self._set_text(
            self.soap_editor,
            document.markdown_text if document is not None else "",
            force=force,
        )
        self._base_soap_values = {"markdown_text": self.soap_editor.toPlainText()}

    @staticmethod
    def _set_text(editor: QPlainTextEdit, value: str, *, force: bool = False) -> None:
        editor.blockSignals(True)
        set_plain_text_safely(editor, value, force=force)
        editor.blockSignals(False)

    def _caret_key(self) -> tuple[UUID, UUID, str] | None:
        patient_id = self._controller.context.patient_id
        day_id = self._controller.context.hospital_day_id
        return None if patient_id is None or day_id is None else (patient_id, day_id, self._mode)

    def _save_caret(self) -> None:
        key = self._caret_key()
        if key is None:
            return
        cursor = self._current_editor().textCursor()
        self._carets[key] = (cursor.anchor(), cursor.position())

    def _restore_caret(self) -> None:
        if self._compact:
            return
        editor = self._current_editor()
        text_length = editor.document().characterCount() - 1
        default = (text_length, text_length) if self._mode == "sandbox" else (0, 0)
        key = self._caret_key()
        start, end = default if key is None else self._carets.get(key, default)
        start = min(max(start, 0), text_length)
        end = min(max(end, 0), text_length)
        cursor = editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.setFocus()

    def _current_editor(self) -> QPlainTextEdit:
        if self._mode == "problems":
            return self.problems.editor
        return self.sandbox_editor if self._mode == "sandbox" else self.soap_editor

    def _move_soap_placeholder(self, backwards: bool) -> None:
        move_template_placeholder(self.soap_editor, backwards, self)

    @staticmethod
    def _move_placeholder(editor: QPlainTextEdit, backwards: bool) -> bool:
        cursor = editor.textCursor()
        text = editor.toPlainText()
        if backwards:
            position = text.rfind("#INPUT#", 0, cursor.selectionStart())
            if position < 0:
                position = text.rfind("#INPUT#")
        else:
            position = text.find("#INPUT#", cursor.selectionEnd())
            if position < 0:
                position = text.find("#INPUT#")
        if position < 0:
            return False
        cursor.setPosition(position)
        cursor.setPosition(position + len("#INPUT#"), QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        return True

    def _update_mode_controls(self) -> None:
        patient = self._controller.selected_patient()
        if patient is not None and patient.care_mode is CareMode.ER:
            modes = [("APSO", "admission")]
        elif patient is not None and patient.care_mode is CareMode.HOSPITALIST:
            modes = [("Daily Clinical Summary", "progress")]
        else:
            modes = [("SOAP", "soap")]
        modes += [("Problems", "problems"), ("Sandbox", "sandbox")]
        self.copy_button.setToolTip(
            f"Copy the {self._note_target()[1]} and mark it uploaded to the EMR"
        )
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        for label, mode in modes:
            index = self.tabs.addTab(label)
            self.tabs.setTabData(index, mode)
            self.tabs.setTabToolTip(index, "Switch editor (Ctrl+Tab / Ctrl+Shift+Tab)")
            if mode == self._mode:
                self.tabs.setCurrentIndex(index)
        self.tabs.blockSignals(False)

    @property
    def is_pinned(self) -> bool:
        return self._pinned

    def set_pinned(self, pinned: bool) -> None:
        """Keep the popup above other windows (Ctrl+Alt+P); it starts pinned."""
        self._pinned = pinned
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, pinned)
        if was_visible:
            self.show()
