"""Selected-patient hospital-day workspace and clinical panels."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import Acuity, CareMode, SOAPDocumentType
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.services.instrumentation_service import device_line
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.input_navigation import InputNavigation
from icu_patient_tracker.ui.text_refresh import set_line_text_safely, set_plain_text_safely
from icu_patient_tracker.utils.hospital_day_input import parse_hospital_day_input
from icu_patient_tracker.widgets.instrumentation_panel import InstrumentationPanel
from icu_patient_tracker.widgets.patient_summary_panel import PatientSummaryPanel
from icu_patient_tracker.widgets.problem_panel import ProblemPanel
from icu_patient_tracker.widgets.sandbox_panel import SandboxPanel
from icu_patient_tracker.widgets.scribe_rounds_panel import ScribeRoundsPanel
from icu_patient_tracker.widgets.soap_panel import SOAPPanel
from icu_patient_tracker.widgets.sync_notice import SyncNoticeBar
from icu_patient_tracker.widgets.task_panel import TaskPanel


class DoubleClickPlainTextEdit(QPlainTextEdit):
    """Plain-text editor that exposes a compact-editor gesture."""

    double_clicked = Signal()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class DayWorkspace(QWidget):
    """Coordinate one selected day and refresh every dependent panel together."""

    def __init__(self, controller: PresentationController) -> None:
        super().__init__()
        self._controller = controller
        self.header = QLabel("Select a patient")
        self.header.setObjectName("patientHeader")
        self.save_indicator = QLabel("●")
        self.save_indicator.setObjectName("patientSaveIndicator")
        self.save_indicator.setFixedWidth(18)
        self.save_indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.emr_badge = QLabel("SELECT DAY")
        self.emr_badge.setAccessibleName("EMR upload status")
        self.emr_uploaded = QCheckBox("Uploaded to EMR")
        self.emr_uploaded.setAccessibleName("Selected day uploaded to EMR")
        self.day_combo = QComboBox()
        self.day_combo.setAccessibleName("Hospital day timeline")
        self.previous_button = QPushButton("<")
        self.previous_button.setAccessibleName("Previous day")
        self.next_button = QPushButton(">")
        self.next_button.setAccessibleName("Next day")
        self.new_day_button = QPushButton("New Day")
        self.new_day_button.setToolTip(
            "Create today's day after yesterday's (Ctrl+Shift+D). Shift+click to pick a date."
        )
        self.care_mode = QComboBox()
        self.care_mode.setAccessibleName("Patient care mode")
        self.care_mode.addItem("ICU", CareMode.ICU)
        self.care_mode.addItem("ER", CareMode.ER)
        self.care_mode.addItem("Hospitalist", CareMode.HOSPITALIST)
        timeline = QHBoxLayout()
        timeline.addWidget(QLabel("Day:"))
        timeline.addWidget(self.previous_button)
        timeline.addWidget(self.day_combo, 1)
        timeline.addWidget(self.next_button)
        timeline.addWidget(self.new_day_button)
        timeline.addWidget(QLabel("Mode:"))
        timeline.addWidget(self.care_mode)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("clinicalWorkspaceTabs")
        self.patient_summary = PatientSummaryPanel(controller)
        self.instrumentation = InstrumentationPanel(controller)
        self.devices_page = QGroupBox("Devices")
        devices_layout = QVBoxLayout(self.devices_page)
        devices_layout.setContentsMargins(4, 4, 4, 4)
        devices_layout.addWidget(self.instrumentation)
        self.charting = ClinicalDayPanel(controller, self.instrumentation)
        self.diagnostics_page = self.charting.diagnostics_group
        self.problems = ProblemPanel(controller, self.patient_summary)
        self.problems.review_status_changed.connect(self._review_status_changed)
        self.patient_summary.problem_review_button.clicked.connect(self.open_problem_review)
        self.tasks = TaskPanel(controller)
        self.soap = SOAPPanel(controller)
        self.er_apso = SOAPPanel(
            controller,
            document_type=SOAPDocumentType.ADMISSION,
            label="APSO",
            editor_key="er-apso",
        )
        self.er_progress = SOAPPanel(
            controller,
            document_type=SOAPDocumentType.PROGRESS,
            label="Daily Clinical Summary",
            editor_key="er-progress",
        )
        # Retain the import-history surface for rounds workflows, but do not
        # expose it as a per-patient workspace tab.
        self.scribe_rounds = ScribeRoundsPanel(controller)
        self.scribe_rounds.setParent(self)
        self.scribe_rounds.hide()
        self.sandbox = SandboxPanel(controller)
        self.tabs.addTab(self.charting, "[Chart]")
        self.tabs.addTab(self.soap, "[SOAP]")
        self.tabs.addTab(self.sandbox, "Sandbox")
        self.tabs.addTab(self.problems, "Problems")
        self.tabs.addTab(self.diagnostics_page, "Diagnostics")
        self.tabs.addTab(self.devices_page, "Devices")
        self.tabs.addTab(self.tasks, "Tasks")
        self._care_mode = CareMode.ICU
        # Numbered shortcuts are bound to a clinical role, not a tab position, so
        # Ctrl+N means the same surface for ICU, ER, and Hospitalist patients even
        # though each mode shows a different set of note tabs.
        self._tab_shortcuts: list[QShortcut] = []
        for slot in (*range(1, 8), 9):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{slot}"), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda slot=slot: self.select_slot(slot))
            self._tab_shortcuts.append(shortcut)
        self._update_tab_tooltips()
        for sequence, offset in (("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda offset=offset: self.move_tab(offset))
            self._tab_shortcuts.append(shortcut)
        self.charting.refresh_soap_requested.connect(self.soap.refresh_am_charting)
        self.charting.devices_requested.connect(
            lambda: self.tabs.setCurrentWidget(self.devices_page)
        )
        self.charting.diagnostics_requested.connect(
            lambda: self.tabs.setCurrentWidget(self.diagnostics_page)
        )
        summary_group = QGroupBox("Patient Summary")
        summary_group.setMaximumHeight(250)
        summary_layout = QVBoxLayout(summary_group)
        summary_layout.setContentsMargins(4, 4, 4, 4)
        header_row = QHBoxLayout()
        header_row.setSpacing(4)
        header_row.addWidget(self.save_indicator)
        header_row.addWidget(self.header, 1)
        summary_layout.addLayout(header_row)
        summary_layout.addWidget(self.patient_summary)
        day_group = QGroupBox("Day Workspace")
        day_layout = QVBoxLayout(day_group)
        day_layout.setContentsMargins(6, 6, 6, 6)
        day_layout.addLayout(timeline)
        emr_row = QHBoxLayout()
        emr_row.addWidget(QLabel("Acuity:"))
        emr_row.addWidget(self.charting.acuity)
        emr_row.addWidget(self.charting.acuity_badge)
        emr_row.addStretch(1)
        emr_row.addWidget(self.emr_badge)
        emr_row.addWidget(self.emr_uploaded)
        day_layout.addLayout(emr_row)
        day_layout.addWidget(self.tabs, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(summary_group)
        self.review_reminder = QWidget()
        reminder_layout = QHBoxLayout(self.review_reminder)
        self.review_reminder_text = QLabel()
        reminder_layout.addWidget(self.review_reminder_text, 1)
        self.review_reminder_open = QPushButton("Review problems")
        self.review_reminder_dismiss = QPushButton("Dismiss")
        reminder_layout.addWidget(self.review_reminder_open)
        reminder_layout.addWidget(self.review_reminder_dismiss)
        self.review_reminder_open.clicked.connect(self.open_problem_review)
        self.review_reminder_dismiss.clicked.connect(self.review_reminder.hide)
        self.review_reminder.hide()
        self._review_reminder_day_id: UUID | None = None
        controller.problem_review_checkpoint.connect(self._show_review_checkpoint)
        layout.addWidget(self.review_reminder)
        self.sync_notice = SyncNoticeBar(controller)
        layout.addWidget(self.sync_notice)
        layout.addWidget(day_group, 1)
        self.day_combo.currentIndexChanged.connect(self._select_day)
        self.previous_button.clicked.connect(lambda: self.move_day(-1))
        self.next_button.clicked.connect(lambda: self.move_day(1))
        self.new_day_button.clicked.connect(self.prompt_create_day)
        self.care_mode.currentIndexChanged.connect(self._change_care_mode)
        self.emr_uploaded.toggled.connect(self._set_emr_uploaded)
        self.tabs.currentChanged.connect(self._tab_changed)
        self._controller.context_changed.connect(self.refresh)
        self._controller.save_status_changed.connect(self._refresh_save_indicator)
        self.refresh()

    def open_problem_review(self) -> None:
        self.tabs.setCurrentWidget(self.problems)
        self.problems.open_review()

    def _show_review_checkpoint(self, day_id: UUID, count: int) -> None:
        if day_id != self._controller.context.hospital_day_id:
            return
        self._review_reminder_day_id = day_id
        self.review_reminder_text.setText(f"{count} carried problems still need review")
        self.review_reminder.show()

    def _review_status_changed(self, text: str, count: int) -> None:
        self.patient_summary.problem_review_status.setText(text)
        self.patient_summary.problem_review_button.setVisible(bool(text))
        index = self.tabs.indexOf(self.problems)
        self.tabs.setTabText(index, f"Problems ({count} need review)" if count else "Problems")
        if hasattr(self, "review_reminder"):
            if (
                self._review_reminder_day_id != self._controller.context.hospital_day_id
                or count == 0
            ):
                self.review_reminder.hide()
            elif not self.review_reminder.isHidden():
                self.review_reminder_text.setText(f"{count} carried problems still need review")

    def refresh(self) -> None:
        self.refresh_timeline()
        self._refresh_panels()

    def refresh_timeline(self) -> None:
        """Refresh patient/day navigation without touching in-progress editors."""
        patient = self._controller.selected_patient()
        selected_day = self._controller.context.hospital_day_id
        self.header.setText(
            "Select a patient"
            if patient is None
            else (
                f"{patient.name} · MRN {patient.mrn or 'Not recorded'} · "
                f"{patient.admission_status.value}"
            )
        )
        self._refresh_save_indicator(self._controller.context.save_status)
        days = patient.hospital_days if patient is not None else ()
        mode = patient.care_mode if patient is not None else CareMode.ICU
        self.care_mode.blockSignals(True)
        self.care_mode.setCurrentIndex(self.care_mode.findData(mode))
        self.care_mode.blockSignals(False)
        self.care_mode.setEnabled(patient is not None)
        self._apply_care_mode(mode)
        self.day_combo.blockSignals(True)
        self.day_combo.clear()
        selected_index = -1
        for position, day in enumerate(days):
            self.day_combo.addItem(format_day_timeline_entry(day), day.id)
            if day.id == selected_day:
                selected_index = position
        self.day_combo.setCurrentIndex(selected_index)
        self.day_combo.blockSignals(False)
        enabled = selected_index >= 0
        selected = next((day for day in days if day.id == selected_day), None)
        self.emr_uploaded.blockSignals(True)
        self.emr_uploaded.setChecked(selected.emr_uploaded if selected is not None else False)
        self.emr_uploaded.blockSignals(False)
        self.emr_uploaded.setVisible(mode is CareMode.ICU)
        self.emr_uploaded.setEnabled(selected is not None and mode is CareMode.ICU)
        if selected is None:
            self.emr_badge.setText("SELECT DAY")
        elif mode is CareMode.ICU:
            self.emr_badge.setText("SOAP IN EMR" if selected.emr_uploaded else "SOAP NOT IN EMR")
        else:
            er_uploaded = sum(
                1
                for kind in (
                    (SOAPDocumentType.ADMISSION,)
                    if mode is CareMode.ER else (SOAPDocumentType.PROGRESS,)
                )
                if any(
                    document.document_type is kind and document.emr_uploaded
                    for document in selected.soap_documents
                )
            )
            self.emr_badge.setText(f"{mode.value.upper()} DOCS {er_uploaded}/1 IN EMR")
        self.day_combo.setEnabled(bool(days))
        self.previous_button.setEnabled(enabled and len(days) > 1)
        self.next_button.setEnabled(enabled and len(days) > 1)
        self.new_day_button.setEnabled(patient is not None)

    def _refresh_save_indicator(self, status: str) -> None:
        """Show selected-patient persistence state next to the patient name."""
        if self._controller.context.patient_id is None:
            color = "#8b949e"
            description = "No patient selected"
        elif status == "Saved":
            color = "#2da44e"
            description = "Saved"
        elif status == "Save failed":
            color = "#cf222e"
            description = "Save failed — changes remain unsaved"
        elif status == "Saving":
            color = "#bf8700"
            description = "Saving"
        else:
            color = "#bf8700"
            description = status
        self.save_indicator.setStyleSheet(f"color: {color}; font-size: 16px;")
        self.save_indicator.setToolTip(description)
        self.save_indicator.setAccessibleName(f"Save status: {description}")

    def _set_emr_uploaded(self, uploaded: bool) -> None:
        if self._controller.set_emr_uploaded(uploaded) is None:
            self.refresh_timeline()

    def _change_care_mode(self) -> None:
        value = self.care_mode.currentData()
        mode = value if isinstance(value, CareMode) else CareMode(str(value))
        patient = self._controller.selected_patient()
        if patient is None or mode is patient.care_mode:
            return
        if self._controller.change_patient_care_mode(mode) is None:
            self.care_mode.blockSignals(True)
            self.care_mode.setCurrentIndex(self.care_mode.findData(patient.care_mode))
            self.care_mode.blockSignals(False)
            return
        self._apply_care_mode(mode)
        self.refresh()

    def _apply_care_mode(self, mode: CareMode) -> None:
        if mode is self._care_mode:
            return
        current_widget = self.tabs.currentWidget()
        current_index = self.tabs.currentIndex()
        self.tabs.blockSignals(True)
        for panel in (self.charting, self.soap, self.er_apso, self.er_progress):
            index = self.tabs.indexOf(panel)
            if index >= 0:
                self.tabs.removeTab(index)
        if mode is CareMode.ER:
            self.tabs.insertTab(0, self.er_apso, "[APSO]")
        elif mode is CareMode.HOSPITALIST:
            self.tabs.insertTab(0, self.charting, "[Chart]")
            self.tabs.insertTab(1, self.er_progress, "[Daily Clinical Summary]")
        else:
            self.tabs.insertTab(0, self.charting, "[Chart]")
            self.tabs.insertTab(1, self.soap, "[SOAP]")
        preserved_index = self.tabs.indexOf(current_widget)
        if preserved_index >= 0:
            current_index = preserved_index
        self.tabs.setCurrentIndex(max(0, min(current_index, self.tabs.count() - 1)))
        self.tabs.blockSignals(False)
        self._care_mode = mode
        self._update_tab_tooltips()
        self._tab_changed(self.tabs.currentIndex())

    def note_panel(self) -> QWidget:
        """Return the primary note editor for the current care mode."""
        if self._care_mode is CareMode.ER:
            return self.er_apso
        if self._care_mode is CareMode.HOSPITALIST:
            return self.er_progress
        return self.soap

    def widget_for_slot(self, slot: int) -> QWidget | None:
        """Map a stable Ctrl+number slot to this care mode's surface.

        1 Chart (ER has no chart, so it opens the APSO note), 2 Note, 3 Sandbox,
        4 Problems, 5 Diagnostics, 6 Devices, 7 Tasks, 9 last tab.
        """
        if slot == 9:
            return self.tabs.widget(self.tabs.count() - 1)
        if slot == 1:
            return self.er_apso if self._care_mode is CareMode.ER else self.charting
        slots: dict[int, QWidget] = {
            2: self.note_panel(),
            3: self.sandbox,
            4: self.problems,
            5: self.diagnostics_page,
            6: self.devices_page,
            7: self.tasks,
        }
        return slots.get(slot)

    def select_slot(self, slot: int) -> bool:
        widget = self.widget_for_slot(slot)
        if widget is None or self.tabs.indexOf(widget) < 0:
            return False
        self.tabs.setCurrentWidget(widget)
        return True

    def _update_tab_tooltips(self) -> None:
        keys: dict[int, list[str]] = {}
        for slot in range(1, 8):
            widget = self.widget_for_slot(slot)
            index = self.tabs.indexOf(widget) if widget is not None else -1
            if index >= 0:
                keys.setdefault(index, []).append(f"Ctrl+{slot}")
        for index in range(self.tabs.count()):
            shortcut = " / ".join(keys.get(index, ()))
            suffix = f" ({shortcut})" if shortcut else ""
            self.tabs.setTabToolTip(index, f"Switch to {self.tabs.tabText(index)}{suffix}")

    def _tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self.er_apso:
            self.er_apso.refresh()
        elif widget is self.er_progress:
            self.er_progress.refresh()

    def create_day(self, start_at: datetime, label: str | None = None) -> HospitalDay | None:
        day = self._controller.create_day(start_at, label)
        if day is not None:
            self.refresh()
        return day

    def _select_day(self, index: int) -> None:
        value = self.day_combo.itemData(index)
        if isinstance(value, UUID) and not self._controller.select_day(value):
            self.refresh_timeline()

    def move_day(self, offset: int) -> None:
        """Navigate by chronological timeline position while retaining stable identity."""
        count = self.day_combo.count()
        if count > 1:
            target = (self.day_combo.currentIndex() + offset) % count
            self.day_combo.setCurrentIndex(target)

    def numbered_tab_shortcuts(self) -> tuple[QKeySequence, ...]:
        """Expose the same numbered workspace bindings to the popup."""
        return tuple(
            shortcut.key() for shortcut in self._tab_shortcuts
            if shortcut.key().toString().removeprefix("Ctrl+").isdigit()
        )

    def move_tab(self, offset: int) -> None:
        """Cycle quickly through patient workspace tabs."""
        count = self.tabs.count()
        if count:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + offset) % count)

    def prompt_create_day(self, *, parent: QWidget | None = None) -> None:
        """Collect a date/label and delegate duplicate validation and carry-forward.

        The common morning case (latest day was yesterday) creates today's day at once
        with no prompt. Hold Shift to choose a different date or add a label.
        """
        patient = self._controller.selected_patient()
        latest_date = (
            patient.hospital_days[-1].calendar_date
            if patient is not None and patient.hospital_days
            else None
        )
        today = date.today()
        wants_prompt = bool(
            QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
        )
        if patient is not None and latest_date == today - timedelta(days=1) and not wants_prompt:
            local_zone = datetime.now().astimezone().tzinfo
            if self.create_day(datetime.combine(today, time(hour=8), tzinfo=local_zone)):
                self._controller.operation_status.emit(
                    f"Created today's hospital day for {patient.name} "
                    "(hold Shift for a different date)"
                )
            return
        default = ((latest_date + timedelta(days=1)) if latest_date else today).isoformat()
        value, accepted = QInputDialog.getText(
            parent if parent is not None else self,
            "Add Hospital Day",
            "Date (YYYY-MM-DD), optionally followed by | and a label:",
            text=default,
        )
        if not accepted:
            return
        try:
            parsed = parse_hospital_day_input(value)
        except ValueError:
            self._controller.error_raised.emit(
                "Invalid hospital-day date",
                "Enter the date as YYYY-MM-DD, optionally followed by | note.",
            )
            return
        local_zone = datetime.now().astimezone().tzinfo
        start_at = datetime.combine(parsed.calendar_date, time(hour=8), tzinfo=local_zone)
        self.create_day(start_at, parsed.label)

    def _refresh_panels(self) -> None:
        self.patient_summary.refresh()
        self._refresh_day_panels()

    def refresh_patient_views(self) -> None:
        """Refresh navigation and a clean patient-owned editor after an event."""
        self.refresh_timeline()
        if not self._controller.context.is_dirty:
            self.patient_summary.refresh()
            self.scribe_rounds.refresh()

    def refresh_day_views(self) -> None:
        """Refresh navigation and clean day-owned editors after an event."""
        self.refresh_timeline()
        if not self._controller.context.is_dirty:
            self._refresh_day_panels()

    def _refresh_day_panels(self) -> None:
        if self._care_mode is not CareMode.ER:
            self.charting.refresh()
        self.problems.refresh()
        self.tasks.refresh()
        self.instrumentation.refresh()
        if self._care_mode is CareMode.ICU:
            self.soap.refresh(force=True)
        else:
            self._tab_changed(self.tabs.currentIndex())
        self.scribe_rounds.refresh()
        self.sandbox.refresh(force=True)


def format_day_timeline_entry(day: HospitalDay, *, today: date | None = None) -> str:
    """Build the ICU ordinal, date, note, and Today timeline label."""
    parts = [f"ICU {day.day_number}", day.calendar_date.strftime("%b %d, '%y")]
    if day.label:
        parts.append(day.label)
    if day.calendar_date == (today or date.today()):
        parts.append("Today")
    if day.emr_uploaded:
        parts.append("EMR")
    return " | ".join(parts)


class ClinicalDayPanel(QWidget):
    """Edit canonical day-owned fields and queue one coordinated save."""

    refresh_soap_requested = Signal()
    diagnostics_popup_requested = Signal()
    diagnostics_requested = Signal()
    devices_requested = Signal()

    def __init__(
        self,
        controller: PresentationController,
        instrumentation: InstrumentationPanel,
    ) -> None:
        super().__init__()
        self._controller = controller
        self._loaded_generation = -1
        self._base_recovery_values: dict[str, str] = {}
        self.acuity = QComboBox()
        for value in Acuity:
            label = "#INPUT#" if value is Acuity.UNKNOWN else value.value.title()
            self.acuity.addItem(label, value)
        self.acuity_badge = QLabel("[#INPUT#]")
        self.acuity_badge.setObjectName("dayAcuityBadge")
        self.label = QLineEdit()
        self.diagnostics = DoubleClickPlainTextEdit()
        self.summary = self.diagnostics
        self._diagnostic_tasks: dict[UUID, Task] = {}
        self.diagnostic_task_list = QListWidget()
        self.diagnostic_task_list.setAccessibleName("Diagnostic tests")
        self.diagnostic_result_editor = self.diagnostics
        self.diagnostic_result_editor.setAccessibleName("Selected diagnostic result")
        self.diagnostic_result_editor.setPlaceholderText(
            "Select a diagnostic test, then enter or edit its result"
        )
        self.save_result_button = QPushButton("Save Result")
        self.diagnostic_result_status = QLabel("")
        self.treatment = QPlainTextEdit()
        self.examination = QPlainTextEdit()
        self.assessment = QPlainTextEdit()
        self.device_summary = DoubleClickPlainTextEdit()
        self.device_summary.setReadOnly(True)
        self.device_summary.setAccessibleName("Active device summary")
        self.device_summary.setPlaceholderText("No active devices")
        self.diagnostic_summary = QPlainTextEdit()
        self.diagnostic_summary.setDocument(self.diagnostics.document())
        self.diagnostic_summary.setAccessibleName("Diagnostic tests summary")
        self.diagnostic_summary.setPlaceholderText("No diagnostic tests")
        self.diagnostic_summary.setToolTip(
            "Edit here or in the Diagnostics tab; both share the same text"
        )
        self._input_navigation = InputNavigation(
            (
                self.treatment,
                self.examination,
                self.diagnostic_summary,
                self.assessment,
                self.diagnostics,
            )
        )
        self.examination.setAccessibleName("AM pertinent examination findings")
        self.diagnostics.setAccessibleName("AM diagnostic summary")
        self.treatment.setAccessibleName("AM treatment changes")
        self.assessment.setAccessibleName("AM assessment")
        self.instrumentation = instrumentation
        self.label.hide()
        self.save_button = QPushButton("Save Charting")
        self.save_button.hide()
        self.copy_button = QPushButton("Copy Chart")
        self.refresh_soap_button = QPushButton("Refresh SOAP")
        buttons = QHBoxLayout()
        buttons.addWidget(self.copy_button, 1)
        buttons.addWidget(self.refresh_soap_button, 1)
        editor_grid = QGridLayout()
        editor_grid.setColumnStretch(0, 1)
        editor_grid.setColumnStretch(1, 1)
        editor_grid.setRowStretch(0, 1)
        editor_grid.setRowStretch(1, 1)
        for row, column, title, editor in (
            (0, 0, "Treatment changes (AM)", self.treatment),
            (0, 1, "Pertinent exam findings (AM)", self.examination),
        ):
            group = QGroupBox(title)
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(4, 4, 4, 4)
            group_layout.addWidget(editor)
            editor_grid.addWidget(group, row, column)
        self.diagnostics_group = QGroupBox("Diagnostics")
        diagnostics_layout = QVBoxLayout(self.diagnostics_group)
        diagnostics_layout.setContentsMargins(4, 4, 4, 4)
        diagnostics_layout.addWidget(QLabel("Tests for the selected hospital day"))
        diagnostics_layout.addWidget(self.diagnostic_task_list, 1)
        diagnostics_layout.addWidget(QLabel("Selected result — editable"))
        diagnostics_layout.addWidget(self.diagnostic_result_editor, 1)
        result_buttons = QHBoxLayout()
        result_buttons.addWidget(self.diagnostic_result_status, 1)
        result_buttons.addWidget(self.save_result_button)
        diagnostics_layout.addLayout(result_buttons)
        self.diagnostic_task_list.hide()
        self.save_result_button.hide()
        self.diagnostic_result_status.hide()
        self.diagnostics.setPlaceholderText("One diagnostic per line: [ ] pending, or CBC: result")
        diagnostic_summary_group = QGroupBox("Diagnostic tests")
        diagnostic_summary_layout = QVBoxLayout(diagnostic_summary_group)
        diagnostic_summary_layout.setContentsMargins(4, 4, 4, 4)
        diagnostic_summary_layout.addWidget(self.diagnostic_summary)
        editor_grid.addWidget(diagnostic_summary_group, 1, 0)
        assessment_group = QGroupBox("Assessment (AM)")
        assessment_layout = QVBoxLayout(assessment_group)
        assessment_layout.setContentsMargins(4, 4, 4, 4)
        assessment_layout.addWidget(self.assessment)
        editor_grid.addWidget(assessment_group, 1, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(buttons)
        layout.addLayout(editor_grid, 1)
        self.save_button.clicked.connect(self.save)
        self.copy_button.clicked.connect(self._controller.copy_chart)
        self.refresh_soap_button.clicked.connect(self.save)
        self.device_summary.double_clicked.connect(self.devices_requested)
        self.diagnostic_task_list.currentItemChanged.connect(
            lambda _current, _previous: self._load_selected_diagnostic_result()
        )
        self.save_result_button.clicked.connect(self._save_selected_diagnostic_result)
        self.diagnostics.double_clicked.connect(self.diagnostics_popup_requested)
        self.acuity.currentIndexChanged.connect(self._mark_dirty)
        self.acuity.currentIndexChanged.connect(self._refresh_acuity_badge)
        self.label.textChanged.connect(self._mark_dirty)
        for editor in (self.summary, self.treatment, self.examination, self.assessment):
            editor.textChanged.connect(self._mark_dirty)

    def refresh(self) -> None:
        day = self._controller.selected_day()
        replace_focused = self._loaded_generation != self._controller.context.generation
        controls = (
            self.acuity,
            self.label,
            self.summary,
            self.treatment,
            self.examination,
            self.assessment,
        )
        for control in controls:
            control.blockSignals(True)
        if day is None:
            self.label.clear()
            for editor in (self.summary, self.treatment, self.examination, self.assessment):
                editor.clear()
        else:
            self.acuity.setCurrentIndex(self.acuity.findData(day.acuity))
            set_line_text_safely(self.label, day.label or "", force=replace_focused)
            patient_id = self._controller.context.patient_id
            day_id = self._controller.context.hospital_day_id
            diagnostic_text = (
                self._controller.diagnostic_text(patient_id, day_id)
                if patient_id is not None and day_id is not None
                else ""
            )
            if replace_focused or not self._controller.has_pending_editor("charting"):
                set_plain_text_safely(self.summary, diagnostic_text, force=replace_focused)
            set_plain_text_safely(self.treatment, day.treatment_changes, force=replace_focused)
            set_plain_text_safely(self.examination, day.physical_examination, force=replace_focused)
            set_plain_text_safely(self.assessment, day.assessment, force=replace_focused)
        self._refresh_acuity_badge()
        if day is None:
            set_plain_text_safely(self.diagnostic_summary, "", force=replace_focused)
        self.refresh_device_summary(force=replace_focused)
        for control in controls:
            control.blockSignals(False)
        self._loaded_generation = self._controller.context.generation
        self._base_recovery_values = self.recovery_values()
        self.acuity.setEnabled(day is not None)
        self.acuity_badge.setEnabled(day is not None)
        self.setEnabled(day is not None)

    def _refresh_acuity_badge(self) -> None:
        value = self.acuity.currentData()
        label = "#INPUT#" if value is None else str(value).split(".")[-1].upper()
        if isinstance(value, Acuity):
            label = "#INPUT#" if value is Acuity.UNKNOWN else value.value.upper()
        self.acuity_badge.setText(f"[{label}]")

    def refresh_device_summary(self, *, force: bool = False) -> None:
        devices = self._controller.devices() if self._controller.context.hospital_day_id else ()
        value = "\n".join(
            device_line(device) for device in devices if device.status.value == "active"
        )
        set_plain_text_safely(self.device_summary, value, force=force)

    def refresh_diagnostic_results(self, *, force: bool = False) -> None:
        """Refresh the canonical free-form projection without replacing a focused draft."""
        if not force and self._controller.has_pending_editor("charting"):
            return
        patient_id = self._controller.context.patient_id
        day_id = self._controller.context.hospital_day_id
        text = (
            self._controller.diagnostic_text(patient_id, day_id)
            if patient_id is not None and day_id is not None
            else ""
        )
        # Canonical task events are not clinician edits. Suppress the shared
        # document's textChanged signal so a refresh cannot stage stale checklist
        # text as a new charting draft and later undo a completion.
        self.diagnostics.blockSignals(True)
        try:
            changed = set_plain_text_safely(self.diagnostics, text, force=force)
        finally:
            self.diagnostics.blockSignals(False)
        if changed:
            self._base_recovery_values["clinical_summary"] = text
            self._base_recovery_values["diagnostics"] = text

    def _mirror_diagnostic_summary(self) -> None:
        set_plain_text_safely(self.diagnostic_summary, self.diagnostics.toPlainText(), force=True)

    def selected_diagnostic_task_id(self) -> UUID | None:
        item = self.diagnostic_task_list.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return value if isinstance(value, UUID) else None

    def _load_selected_diagnostic_result(self, *, force: bool = False) -> None:
        task_id = self.selected_diagnostic_task_id()
        task = self._diagnostic_tasks.get(task_id) if task_id is not None else None
        text = (
            task.diagnostic_result.result_text
            if task is not None and task.diagnostic_result is not None
            else ""
        )
        set_plain_text_safely(self.diagnostic_result_editor, text, force=force)
        enabled = task is not None
        self.diagnostic_result_editor.setEnabled(enabled)
        self.save_result_button.setEnabled(enabled)
        self.diagnostic_result_status.clear()

    def _save_selected_diagnostic_result(self) -> bool:
        return self.save()

    def save(self) -> bool:
        if self._loaded_generation != self._controller.context.generation:
            return False
        try:
            acuity = Acuity(str(self.acuity.currentData()))
        except ValueError:
            return False
        patient_id = self._controller.context.patient_id
        day_id = self._controller.context.hospital_day_id
        if patient_id is None or day_id is None:
            return False
        diagnostics_changed = (
            self._base_recovery_values.get("clinical_summary") != self.diagnostics.toPlainText()
        )
        if diagnostics_changed and not self._controller.replace_diagnostic_text(
            patient_id, day_id, self.diagnostics.toPlainText()
        ):
            return False
        saved = (
            self._controller.update_day(
                acuity=acuity,
                label=self.label.text().strip() or None,
                clinical_summary="",
                treatment_changes=self.treatment.toPlainText(),
                physical_examination=self.examination.toPlainText(),
                assessment=self.assessment.toPlainText(),
            )
            is not None
        )
        if saved and diagnostics_changed:
            self._controller.refresh_soap_diagnostics()
        if saved:
            self._base_recovery_values = self.recovery_values()
            self._controller.editor_saved("charting")
        return saved

    def _mark_dirty(self) -> None:
        base_values = dict(self._base_recovery_values)

        def save_draft(values: dict[str, str]) -> None:
            self._save_draft(values, base_values)

        self._controller.mark_editor_dirty(
            "charting",
            self._save_pending,
            base_values=self._base_recovery_values,
            draft_values=self.recovery_values,
            save_draft=save_draft,
        )

    def _save_draft(self, values: dict[str, str], base_values: dict[str, str]) -> None:
        patient_id = self._controller.context.patient_id
        day_id = self._controller.context.hospital_day_id
        if patient_id is None or day_id is None:
            raise RuntimeError("Charting context changed before save.")
        try:
            draft_acuity = Acuity(values["acuity"])
        except (KeyError, ValueError) as error:
            raise RuntimeError("Charting acuity is invalid.") from error
        current = self._controller.selected_day()
        if current is None:
            raise RuntimeError("Daily charting context changed before save.")
        diagnostics_changed = values.get("diagnostics") != base_values.get("diagnostics")
        diagnostic_text = values.get("diagnostics", "")
        if diagnostics_changed and not self._controller.replace_diagnostic_text(
            patient_id, day_id, diagnostic_text
        ):
            raise RuntimeError("Diagnostic text could not be saved.")

        def merged_text(key: str, current_value: str) -> str:
            return (
                values.get(key, current_value)
                if values.get(key) != base_values.get(key)
                else current_value
            )

        acuity = (
            draft_acuity if values.get("acuity") != base_values.get("acuity") else current.acuity
        )
        if (
            self._controller.update_day(
                acuity=acuity,
                label=merged_text("label", current.label or "").strip() or None,
                clinical_summary="",
                treatment_changes=merged_text("treatment_changes", current.treatment_changes),
                physical_examination=merged_text(
                    "physical_examination", current.physical_examination
                ),
                assessment=merged_text("assessment", current.assessment),
            )
            is None
        ):
            raise RuntimeError("Daily charting could not be saved.")
        if diagnostics_changed:
            self._controller.refresh_soap_diagnostics()

    def recovery_values(self) -> dict[str, str]:
        return {
            "acuity": str(self.acuity.currentData() or ""),
            "label": self.label.text(),
            "clinical_summary": self.summary.toPlainText(),
            "treatment_changes": self.treatment.toPlainText(),
            "physical_examination": self.examination.toPlainText(),
            "assessment": self.assessment.toPlainText(),
            "diagnostics": self.diagnostics.toPlainText(),
        }

    def apply_recovery(self, values: dict[str, str]) -> None:
        controls = (
            self.acuity,
            self.label,
            self.summary,
            self.treatment,
            self.examination,
            self.assessment,
        )
        for control in controls:
            control.blockSignals(True)
        self.acuity.setCurrentIndex(self.acuity.findData(Acuity(values["acuity"])))
        set_line_text_safely(self.label, values.get("label", self.label.text()), force=True)
        set_plain_text_safely(
            self.summary,
            values.get("clinical_summary", self.summary.toPlainText()),
            force=True,
        )
        set_plain_text_safely(
            self.treatment,
            values.get("treatment_changes", self.treatment.toPlainText()),
            force=True,
        )
        set_plain_text_safely(
            self.examination,
            values.get("physical_examination", self.examination.toPlainText()),
            force=True,
        )
        set_plain_text_safely(
            self.assessment,
            values.get("assessment", self.assessment.toPlainText()),
            force=True,
        )
        for control in controls:
            control.blockSignals(False)
        self._mark_dirty()

    def _save_pending(self) -> None:
        if not self.save():
            raise RuntimeError("Charting editor could not be saved.")
