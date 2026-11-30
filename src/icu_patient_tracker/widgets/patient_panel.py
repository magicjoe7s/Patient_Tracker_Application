"""Patient census navigation and confirmation-driven lifecycle actions."""

from __future__ import annotations

import sys
from uuid import UUID

from PySide6.QtCore import QModelIndex, QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListView,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.dialogs.bulk_patient_dialog import BulkPatientDialog
from icu_patient_tracker.dialogs.new_patient_dialog import NewPatientDialog
from icu_patient_tracker.dialogs.patient_search_dialog import PatientSearchDialog
from icu_patient_tracker.domain.enums import Acuity, AdmissionStatus, CareMode
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem_review import pending_review_count
from icu_patient_tracker.services.patient_service import NewPatientEntry
from icu_patient_tracker.services.search_service import (
    SearchResult,
    SearchSort,
    SearchView,
    latest_arrival,
    latest_day_task_counts,
    latest_note_uploaded,
)
from icu_patient_tracker.ui.background_search import BackgroundSearch
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.models import ListRow, StableListModel
from icu_patient_tracker.ui.reentrancy import non_reentrant
from icu_patient_tracker.widgets.task_panel import TaskPanel

DISPOSITION_LABELS = {
    AdmissionStatus.ADMITTED: "Active",
    AdmissionStatus.DISCHARGED: "Home",
    AdmissionStatus.TRANSFERRED: "IMC",
    AdmissionStatus.ARCHIVED: "Archived",
    AdmissionStatus.DECEASED: "Death",
}

LAST_NEW_PATIENT_CARE_MODE = "last_new_patient_care_mode"
CENSUS_SORT_MODE = "census_sort_mode"

# Readable on both light and dark themes; shown as a swatch beside each census row.
ACUITY_COLORS = {
    Acuity.CRITICAL: "#d1242f",
    Acuity.UNSTABLE: "#e8590c",
    Acuity.WATCHER: "#d4a72c",
    Acuity.STABLE: "#2da44e",
    Acuity.UNKNOWN: "#8b949e",
}
# Replaces the acuity swatch once the latest note is in the EMR. Lighter than the
# selected-row blue so it stays visible on the current patient.
EMR_COPIED_COLOR = "#4aa8ff"

SEARCH_VIEW_LABELS = {
    SearchView.ALL_ACTIVE: "All Active",
    SearchView.NEEDS_ATTENTION: "Needs Attention",
    SearchView.NO_TODAY: "No Today",
    SearchView.PENDING_DIAGNOSTIC: "Pending DX",
    SearchView.OPEN_TODOS: "Open To-Dos",
    SearchView.CRITICAL_WATCHER: "Critical/Watcher",
}


class PatientPanel(QWidget):
    """Render the census and delegate patient intent to the controller."""

    new_day_requested = Signal()
    task_board_requested = Signal()
    menu_requested = Signal()
    collapse_requested = Signal()
    rounds_requested = Signal()
    add_problem_requested = Signal()
    add_task_requested = Signal()
    add_diagnostic_requested = Signal()
    open_section_requested = Signal(str)

    def __init__(self, controller: PresentationController) -> None:
        super().__init__()
        self.setMinimumWidth(220)
        self._controller = controller
        self._search_worker = BackgroundSearch(self)
        self._search_worker.ready.connect(self._show_patients)
        self._search_worker.failed.connect(self._search_failed)
        self.model = StableListModel()

        self.status_filter = QComboBox()
        self.status_filter.setAccessibleName("Census disposition bin")
        self.status_filter.addItem("Active", AdmissionStatus.ADMITTED)
        self.status_filter.addItem("All bins", None)
        for status in AdmissionStatus:
            if status is not AdmissionStatus.ADMITTED:
                self.status_filter.addItem(DISPOSITION_LABELS[status], status)
        self.view_filter = QComboBox()
        self.view_filter.setAccessibleName("Census clinical filter")
        for view, label in SEARCH_VIEW_LABELS.items():
            self.view_filter.addItem(label, view)
        self.sort_mode = QComboBox()
        for sort in SearchSort:
            self.sort_mode.addItem(sort.value.title(), sort)
        self.sort_mode.setItemData(
            self.sort_mode.findData(SearchSort.TRIAGE),
            "Sickest first, then longest since arrival",
            Qt.ItemDataRole.ToolTipRole,
        )
        self.sort_mode.setCurrentIndex(
            max(0, self.sort_mode.findData(self._preferred_sort_mode()))
        )

        self.show_bins = QCheckBox("Show bins")

        self.list_view = QListView()
        self.list_view.setObjectName("patientList")
        self.list_view.setAccessibleName("Patient census")
        self.list_view.setModel(self.model)
        self.list_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.empty_label = QLabel("No patients in this census view")

        self.new_button = QPushButton("New Patient")
        self.bulk_add_button = QPushButton("Bulk Add Patients…")
        self.return_patient_button = QPushButton("Readmit Patient…")
        self.return_patient_button.setToolTip("Find a Home, IMC, or archived patient to reactivate")
        self.new_day_button = QPushButton("New Day")
        self.care_mode_button = QPushButton("Mode")
        self.care_mode_button.setAccessibleName("Change selected patient care mode")
        self.care_mode_button.setToolTip(
            "Switch the selected patient between ICU, ER, and Hospitalist"
        )
        self.rename_button = QPushButton("Rename")
        self.details_button = QPushButton("Edit Details")
        self.status_button = QPushButton("Disposition")
        self.readmit_button = QPushButton("Readmit")
        self.archive_button = QPushButton("Archive")
        self.purge_button = QPushButton("Delete Permanently")
        self.move_up_button = QPushButton("Move Up")
        self.move_down_button = QPushButton("Move Down")

        # The label describes the destination, not the currently visible page.
        self.mode_toggle_button = QPushButton("Tasks")
        self.mode_toggle_button.setCheckable(True)
        self.mode_toggle_button.setAccessibleName("Show patients or tasks")
        self.mode_toggle_button.setToolTip("Toggle between the patient list and tasks")
        self.collapse_button = QPushButton("<")
        mode_row = QHBoxLayout()
        mode_row.addWidget(self.mode_toggle_button, 1)
        self.rounds_button = QPushButton("Rounds")
        self.rounds_button.setAccessibleName("Start or resume rounds")
        mode_row.addWidget(self.rounds_button)
        mode_row.addWidget(self.collapse_button)

        actions_group = QGroupBox("Actions")
        actions = QGridLayout(actions_group)
        actions.addWidget(self.new_button, 0, 0)
        actions.addWidget(self.new_day_button, 0, 1)
        actions.addWidget(self.care_mode_button, 1, 0, 1, 2)
        actions.addWidget(self.return_patient_button, 2, 0, 1, 2)
        actions.addWidget(self.bulk_add_button, 3, 0, 1, 2)

        self.filters_group = QGroupBox("Filters")
        self.filters_group.setCheckable(True)
        self.filters_group.setChecked(False)
        self.filters_group.setToolTip("Expand or collapse census filters")
        filters_layout = QVBoxLayout(self.filters_group)
        filters_layout.setContentsMargins(6, 2, 6, 4)
        self.filters_content = QWidget()
        filters_content_layout = QVBoxLayout(self.filters_content)
        filters_content_layout.setContentsMargins(0, 0, 0, 0)
        filters_content_layout.addWidget(self.show_bins)
        for label, control in (
            ("Status:", self.status_filter),
            ("View:", self.view_filter),
            ("Sort:", self.sort_mode),
        ):
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            row.addWidget(control, 1)
            filters_content_layout.addLayout(row)
        filters_layout.addWidget(self.filters_content)
        self.filters_content.hide()

        self.census_status = QLabel()
        self.census_status.setObjectName("censusStatus")
        self.selected_status = QLabel("Selected: none")
        self.selected_status.setWordWrap(True)
        status_group = QGroupBox("Status")
        status_layout = QVBoxLayout(status_group)
        status_layout.addWidget(self.census_status)
        status_layout.addWidget(self.selected_status)

        self.home_button = QPushButton("Home")
        self.imc_button = QPushButton("IMC")
        self.active_button = QPushButton("Active")
        self.death_button = QPushButton("ECU")
        self.menu_button = QPushButton("Menu")
        disposition_grid = QGridLayout()
        for index, button in enumerate(
            (
                self.home_button,
                self.imc_button,
                self.active_button,
                self.death_button,
                self.menu_button,
            )
        ):
            disposition_grid.addWidget(button, index // 3, index % 3)

        self.patient_menu = self._create_patient_menu()

        # Mac windows are often narrow: let each sidebar page scroll vertically instead of
        # forcing the splitter wider.
        compact = sys.platform == "darwin"
        self.patient_page, patient_layout = self._sidebar_page(scrolling=compact)
        patient_layout.addWidget(actions_group)
        patient_layout.addWidget(self.filters_group)
        patient_layout.addWidget(status_group)
        patient_layout.addWidget(self.list_view, 1)
        patient_layout.addWidget(self.empty_label)
        patient_layout.addLayout(disposition_grid)

        self.sidebar_tasks = TaskPanel(controller)
        self.open_task_board_button = QPushButton("Open Task Board")
        self.task_page, task_layout = self._sidebar_page(scrolling=compact)
        task_layout.addWidget(self.sidebar_tasks, 1)
        task_layout.addWidget(self.open_task_board_button)
        self.sidebar_stack = QStackedWidget()
        self.sidebar_stack.addWidget(self.patient_page)
        self.sidebar_stack.addWidget(self.task_page)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(mode_row)
        layout.addWidget(self.sidebar_stack, 1)

        self.status_filter.currentIndexChanged.connect(self._status_filter_changed)
        self.view_filter.currentIndexChanged.connect(self.refresh)
        self.sort_mode.currentIndexChanged.connect(self._sort_mode_changed)
        self.show_bins.toggled.connect(self._toggle_bins)
        self.filters_group.toggled.connect(self.filters_content.setVisible)
        self.new_day_button.clicked.connect(self.new_day_requested)
        self.care_mode_button.clicked.connect(self._toggle_care_mode)
        self.mode_toggle_button.toggled.connect(self._toggle_mode)
        self.rounds_button.clicked.connect(self.rounds_requested)
        self.open_task_board_button.clicked.connect(self.task_board_requested)
        self.collapse_button.clicked.connect(self.collapse_requested)
        self.menu_button.clicked.connect(self.menu_requested)
        self.home_button.clicked.connect(lambda: self._set_disposition(AdmissionStatus.DISCHARGED))
        self.imc_button.clicked.connect(lambda: self._set_disposition(AdmissionStatus.TRANSFERRED))
        self.active_button.clicked.connect(lambda: self._set_disposition(AdmissionStatus.ADMITTED))
        self.death_button.clicked.connect(lambda: self._set_disposition(AdmissionStatus.DECEASED))
        self.list_view.clicked.connect(self._select)
        self.list_view.customContextMenuRequested.connect(self._show_patient_context_menu)
        self.list_view.selectionModel().currentChanged.connect(
            lambda _current, _previous: self._update_action_state()
        )
        self.new_button.clicked.connect(self.prompt_create)
        self.bulk_add_button.clicked.connect(self.prompt_bulk_create)
        self.return_patient_button.clicked.connect(self.prompt_readmit)
        self.rename_button.clicked.connect(self._prompt_rename)
        self.details_button.clicked.connect(self._prompt_details)
        self.status_button.clicked.connect(self._prompt_status)
        self.readmit_button.clicked.connect(self._readmit)
        self.archive_button.clicked.connect(self._confirm_archive)
        self.purge_button.clicked.connect(self._confirm_purge)
        self.move_up_button.clicked.connect(lambda: self._move(-1))
        self.move_down_button.clicked.connect(lambda: self._move(1))
        if compact:
            self._apply_compact_layout(actions, mode_row, disposition_grid)
        self._toggle_bins(False)
        self.refresh()

    @staticmethod
    def _sidebar_page(*, scrolling: bool) -> tuple[QWidget, QVBoxLayout]:
        """Return a sidebar page and the layout its contents go into."""
        page = QWidget()
        if not scrolling:
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            return page, layout
        contents = QWidget()
        layout = QVBoxLayout(contents)
        layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(contents)
        wrapper = QVBoxLayout(page)
        wrapper.setContentsMargins(0, 0, 0, 0)
        wrapper.addWidget(scroll)
        return page, layout

    def _apply_compact_layout(
        self, actions: QGridLayout, mode_row: QHBoxLayout, disposition_grid: QGridLayout
    ) -> None:
        """Let the Mac sidebar shrink to about 150 px without clipping its controls."""
        self.setMinimumWidth(150)
        actions.setContentsMargins(4, 4, 4, 4)
        actions.setSpacing(2)
        for button, text in (
            (self.new_button, "New"),
            (self.new_day_button, "Day"),
            (self.return_patient_button, "Readmit…"),
            (self.bulk_add_button, "Bulk add…"),
        ):
            # Keep the full wording for hover and VoiceOver.
            button.setToolTip(button.toolTip() or button.text())
            button.setAccessibleName(button.accessibleName() or button.text())
            button.setText(text)
        # The four disposition buttons move into one menu that already offers them.
        for button in (self.home_button, self.imc_button, self.active_button, self.death_button):
            disposition_grid.removeWidget(button)
            button.hide()
        disposition_grid.removeWidget(self.menu_button)
        self.patient_actions_button = QPushButton("Actions")
        self.patient_actions_button.setAccessibleName("Selected patient actions and disposition")
        self.patient_actions_button.setToolTip("Disposition, care mode, copy, and edit actions")
        # Open the menu on click rather than attaching it, so no arrow clips the label.
        self.patient_actions_button.clicked.connect(
            lambda: self.patient_menu.popup(
                self.patient_actions_button.mapToGlobal(
                    self.patient_actions_button.rect().bottomLeft()
                )
            )
        )
        disposition_grid.addWidget(self.patient_actions_button, 0, 0)
        disposition_grid.addWidget(self.menu_button, 0, 1)
        mode_row.setSpacing(2)
        self.collapse_button.setFixedWidth(24)
        self.rounds_button.setMinimumWidth(56)
        for label in (self.census_status, self.selected_status, self.empty_label):
            label.setWordWrap(True)
        self.list_view.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for child in self.findChildren(QWidget):
            if child in (self.collapse_button, self.rounds_button) or isinstance(
                child, QScrollBar
            ):
                continue
            child.setMinimumWidth(0)
            child.setSizePolicy(QSizePolicy.Policy.Ignored, child.sizePolicy().verticalPolicy())
        task_controls = self.sidebar_tasks.layout()
        if task_controls is not None:
            for index in range(task_controls.count()):
                item = task_controls.itemAt(index)
                child_layout = item.layout() if item is not None else None
                if isinstance(child_layout, QHBoxLayout):
                    child_layout.setDirection(QBoxLayout.Direction.TopToBottom)

    def show_patients_mode(self) -> None:
        self.sidebar_stack.setCurrentWidget(self.patient_page)
        self.mode_toggle_button.setChecked(False)
        self.mode_toggle_button.setText("Tasks")
        self.mode_toggle_button.setAccessibleName("Show tasks")
        self.mode_toggle_button.setToolTip("Switch to tasks")

    def show_tasks_mode(self) -> None:
        self.sidebar_tasks.refresh()
        self.sidebar_stack.setCurrentWidget(self.task_page)
        self.mode_toggle_button.setChecked(True)
        self.mode_toggle_button.setText("Patients")
        self.mode_toggle_button.setAccessibleName("Show patients")
        self.mode_toggle_button.setToolTip("Switch to patients")

    def _toggle_mode(self, show_tasks: bool) -> None:
        if show_tasks:
            self.show_tasks_mode()
        else:
            self.show_patients_mode()

    def current_sort(self) -> SearchSort:
        raw_sort = self.sort_mode.currentData()
        return SearchSort(str(raw_sort)) if raw_sort is not None else SearchSort.MANUAL

    def refresh(self) -> None:
        raw_status = self.status_filter.currentData()
        raw_sort = self.sort_mode.currentData()
        raw_view = self.view_filter.currentData()
        status = AdmissionStatus(str(raw_status)) if raw_status is not None else None
        sort = SearchSort(str(raw_sort)) if raw_sort is not None else SearchSort.MANUAL
        view = SearchView(str(raw_view)) if raw_view is not None else SearchView.ALL_ACTIVE
        if view is not SearchView.ALL_ACTIVE:
            service = self._controller.services.search
            from icu_patient_tracker.services.search_service import SearchFilters

            self._search_worker.request(
                lambda: service.search(
                    "", filters=SearchFilters(status=status, view=view), sort=sort
                )
            )
            self.model.replace(())
            self.empty_label.setText("Searching…")
            self.empty_label.show()
            return
        self._search_worker.cancel()
        self._show_patients(self._controller.patients(status=status, sort=sort, view=view))

    def _search_failed(self) -> None:
        self.empty_label.setText("Search failed. Try again.")
        self.empty_label.show()

    def _show_patients(self, patients: tuple[SearchResult, ...]) -> None:
        selected = self._controller.context.patient_id
        self.empty_label.setText("No matching patients")
        self.model.replace(self._row(patient) for patient in patients)
        self.empty_label.setVisible(not patients)
        index = self.model.index_for(selected)
        if index.isValid():
            self.list_view.setCurrentIndex(index)
        self._update_action_state()

    def _toggle_bins(self, visible: bool) -> None:
        self.status_filter.setVisible(visible)
        if not visible and self.status_filter.currentIndex() > 1:
            self.status_filter.setCurrentIndex(0)

    def _status_filter_changed(self) -> None:
        self.refresh()

    def _set_disposition(self, status: AdmissionStatus) -> None:
        patient = self._selected_patient()
        if patient is None or status not in patient.allowed_admission_statuses:
            return
        if status is AdmissionStatus.DECEASED:
            answer = QMessageBox.question(
                self,
                "Confirm death status",
                "Mark the selected patient as deceased? This clinical status requires "
                "explicit confirmation.",
            )
            if answer is not QMessageBox.StandardButton.Yes:
                return
        if self._controller.change_patient_status(patient.id, status):
            self.refresh()

    def create_patient(
        self,
        *,
        mrn: str | None,
        name: str,
        species: str,
        care_mode: CareMode = CareMode.ICU,
    ) -> bool:
        patient = self._controller.create_patient(
            mrn=mrn, name=name, species=species, care_mode=care_mode
        )
        if patient is None:
            return False
        self.status_filter.setCurrentIndex(
            0 if patient.admission_status is AdmissionStatus.ADMITTED else 1
        )
        self.view_filter.setCurrentIndex(0)
        self.refresh()
        self._controller.select_patient(patient.id)
        self.list_view.setCurrentIndex(self.model.index_for(patient.id))
        self._update_action_state()
        return True

    @non_reentrant
    def prompt_create(self) -> None:
        """Collect identity in an independent, foreground typing window."""
        main_window = self.window()
        # Hiding avoids the asynchronous Windows minimize animation stealing focus
        # back from the dialog immediately after it appears.
        main_window.hide()
        dialog = NewPatientDialog(initial_care_mode=self._preferred_new_patient_care_mode())
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                values = dialog.values()
                if self.create_patient(
                    mrn=values.mrn,
                    name=values.name,
                    species=values.species,
                    care_mode=values.care_mode,
                ):
                    self._remember_new_patient_care_mode(values.care_mode)
        finally:
            main_window.showNormal()
            main_window.raise_()
            main_window.activateWindow()

    @non_reentrant
    def prompt_bulk_create(self, *, parent: QWidget | None = None) -> None:
        """Hide the tracker so the source page underneath stays readable while typing."""
        if not self._controller.flush_pending():
            return
        # The launching window is the main tracker or the patient popup; hide
        # whichever is on screen and bring it back when the list closes.
        hidden = [
            window
            for window in dict.fromkeys((self.window(), parent or self.window()))
            if window.isVisible()
        ]
        for window in hidden:
            window.hide()
        # No parent: a dialog owned by a hidden window would be hidden with it.
        dialog = BulkPatientDialog(
            self.create_patients, initial_care_mode=self._preferred_new_patient_care_mode(),
        )
        try:
            dialog.exec()
        finally:
            for window in hidden:
                window.showNormal()
                window.raise_()
                window.activateWindow()

    def create_patients(self, entries: tuple[NewPatientEntry, ...]) -> bool:
        patients = self._controller.create_patients(entries)
        if not patients:
            return False
        self.status_filter.setCurrentIndex(0)
        self.view_filter.setCurrentIndex(0)
        self.refresh()
        self._controller.select_patient(patients[0].id)
        self.list_view.setCurrentIndex(self.model.index_for(patients[0].id))
        self._update_action_state()
        return True

    def _preferred_new_patient_care_mode(self) -> CareMode:
        config = self._controller.settings()
        if config is None:
            return CareMode.ICU
        stored = config.user_preferences.get(LAST_NEW_PATIENT_CARE_MODE)
        try:
            return CareMode(str(stored))
        except ValueError:
            return CareMode.ICU

    def _remember_new_patient_care_mode(self, care_mode: CareMode) -> None:
        config = self._controller.settings()
        if config is None:
            return
        preferences = dict(config.user_preferences)
        preferences[LAST_NEW_PATIENT_CARE_MODE] = care_mode.value
        self._controller.update_settings(user_preferences=preferences)

    def _preferred_sort_mode(self) -> SearchSort:
        config = self._controller.settings()
        if config is None:
            return SearchSort.MANUAL
        try:
            return SearchSort(str(config.user_preferences.get(CENSUS_SORT_MODE)))
        except ValueError:
            return SearchSort.MANUAL

    def _sort_mode_changed(self, _index: int) -> None:
        config = self._controller.settings()
        if config is not None:
            sort = self.current_sort()
            if config.user_preferences.get(CENSUS_SORT_MODE) != sort.value:
                preferences = dict(config.user_preferences)
                preferences[CENSUS_SORT_MODE] = sort.value
                self._controller.update_settings(user_preferences=preferences)
        self.refresh()

    def prompt_rename(self, *, parent: QWidget | None = None) -> None:
        """Expose rename intent to registered keyboard and command surfaces."""
        self._prompt_rename(parent=parent)

    def _create_patient_menu(self) -> QMenu:
        menu = QMenu("Selected Patient", self)
        self.add_problem_action = menu.addAction("Add Problem…")
        self.add_task_action = menu.addAction("Add Task…")
        self.add_diagnostic_action = menu.addAction("Add Diagnostic…")
        self.add_problem_action.triggered.connect(self.add_problem_requested)
        self.add_task_action.triggered.connect(self.add_task_requested)
        self.add_diagnostic_action.triggered.connect(self.add_diagnostic_requested)

        open_menu = menu.addMenu("Open")
        for label, section in (
            ("Charting", "charting"),
            ("SOAP", "soap"),
            ("Problems", "problems"),
            ("Tasks", "tasks"),
            ("Devices", "devices"),
        ):
            action = open_menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, section=section: self.open_section_requested.emit(section)
            )
        self.open_menu = open_menu
        self.new_day_action = menu.addAction("New Hospital Day…")
        self.new_day_action.triggered.connect(self.new_day_requested)

        status_menu = menu.addMenu("Change Ward / Status")
        self.status_actions = {}
        for status in (
            AdmissionStatus.ADMITTED,
            AdmissionStatus.TRANSFERRED,
            AdmissionStatus.DISCHARGED,
            AdmissionStatus.DECEASED,
        ):
            action = status_menu.addAction(DISPOSITION_LABELS[status])
            action.triggered.connect(
                lambda _checked=False, status=status: self._change_status_from_menu(status)
            )
            self.status_actions[status] = action

        care_mode_menu = menu.addMenu("Care Mode")
        self.care_mode_actions = {}
        for mode in CareMode:
            action = care_mode_menu.addAction(mode.value.upper())
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, mode=mode: self._set_care_mode(mode))
            self.care_mode_actions[mode] = action

        menu.addSeparator()
        copy_menu = menu.addMenu("Copy")
        self.copy_name_action = copy_menu.addAction("Patient Name")
        self.copy_mrn_action = copy_menu.addAction("MRN")
        self.copy_name_action.triggered.connect(self._controller.copy_patient_name)
        self.copy_mrn_action.triggered.connect(self._controller.copy_mrn)

        self.change_name_action = menu.addAction("Change Name…")
        self.change_mrn_action = menu.addAction("Change MRN…")
        self.edit_details_action = menu.addAction("Edit Patient Details…")
        self.change_name_action.triggered.connect(self._prompt_rename)
        self.change_mrn_action.triggered.connect(self._prompt_mrn)
        self.edit_details_action.triggered.connect(self._prompt_details)

        menu.addSeparator()
        self.archive_action = menu.addAction("Archive")
        self.delete_action = menu.addAction("Delete Permanently…")
        self.archive_action.triggered.connect(self._confirm_archive)
        self.delete_action.triggered.connect(self._confirm_purge)
        return menu

    def _show_patient_context_menu(self, position: QPoint) -> None:
        index = self.list_view.indexAt(position)
        if not index.isValid():
            return
        self.list_view.setCurrentIndex(index)
        self._select(index)
        self._update_context_menu_state()
        self.patient_menu.popup(self.list_view.viewport().mapToGlobal(position))

    def _update_context_menu_state(self) -> None:
        patient = self._selected_patient()
        if patient is None:
            self.patient_menu.setEnabled(False)
            return
        self.patient_menu.setEnabled(True)
        editable = patient.admission_status is AdmissionStatus.ADMITTED
        for action in (
            self.add_problem_action,
            self.add_task_action,
            self.add_diagnostic_action,
            self.new_day_action,
        ):
            action.setEnabled(editable)
        self.open_menu.setEnabled(self._controller.context.hospital_day_id is not None)
        self.copy_name_action.setEnabled(True)
        self.copy_mrn_action.setEnabled(bool(patient.mrn))
        self.change_name_action.setEnabled(True)
        self.change_mrn_action.setEnabled(True)
        self.edit_details_action.setEnabled(True)
        for mode, action in self.care_mode_actions.items():
            action.setChecked(mode is patient.care_mode)
        self.archive_action.setEnabled(
            patient.admission_status
            in {
                AdmissionStatus.ADMITTED,
                AdmissionStatus.DISCHARGED,
                AdmissionStatus.TRANSFERRED,
            }
        )
        self.delete_action.setEnabled(patient.admission_status is AdmissionStatus.ARCHIVED)
        for status, action in self.status_actions.items():
            action.setEnabled(
                status is not patient.admission_status
                and (
                    status in patient.allowed_admission_statuses
                    or (
                        status is AdmissionStatus.ADMITTED
                        and patient.admission_status is AdmissionStatus.ARCHIVED
                    )
                )
            )

    def _change_status_from_menu(self, status: AdmissionStatus) -> None:
        patient = self._selected_patient()
        if patient is None:
            return
        if status is AdmissionStatus.ADMITTED and patient.admission_status is not status:
            self._readmit()
            return
        self._set_disposition(status)

    def _toggle_care_mode(self) -> None:
        patient = self._selected_patient()
        if patient is not None:
            modes = list(CareMode)
            self._set_care_mode(modes[(modes.index(patient.care_mode) + 1) % len(modes)])

    def _set_care_mode(self, mode: CareMode) -> None:
        patient = self._selected_patient()
        if patient is None or patient.care_mode is mode:
            return
        if self._controller.change_patient_care_mode(mode) is not None:
            self.refresh()

    def _select(self, index: QModelIndex) -> None:
        identifier = self.model.identifier(index)
        if isinstance(identifier, UUID):
            self._controller.select_patient(identifier)
            self._update_action_state()

    @non_reentrant
    def _prompt_rename(self, *, parent: QWidget | None = None) -> None:
        patient = self._selected_patient()
        if patient is None:
            return
        name, accepted = QInputDialog.getText(
            parent if parent is not None else self,
            "Rename Patient", "Patient name:", text=patient.name
        )
        if accepted and name.strip() and self._controller.rename_patient(patient.id, name):
            self.refresh()

    def _prompt_mrn(self) -> None:
        patient = self._selected_patient()
        if patient is None:
            return
        mrn, accepted = QInputDialog.getText(
            self,
            "Change Patient MRN",
            "Patient MRN (leave blank if unknown):",
            text=patient.mrn or "",
        )
        if accepted and self._controller.update_patient_mrn(patient.id, mrn.strip() or None):
            self.refresh()

    def _prompt_details(self) -> None:
        patient = self._selected_patient()
        if patient is None:
            return
        choices = ["Canine", "Feline"]
        if patient.species not in choices:
            choices.append(patient.species)
        species, accepted = QInputDialog.getItem(
            self,
            "Edit Patient Details",
            "Species:",
            choices,
            choices.index(patient.species),
            editable=False,
        )
        if not accepted:
            return
        if self._controller.update_patient_identity_details(
            patient.id, mrn=patient.mrn, species=species
        ):
            self.refresh()

    def _prompt_status(self) -> None:
        patient = self._selected_patient()
        if patient is None:
            return
        statuses = list(patient.allowed_admission_statuses)
        if not statuses:
            return
        labels = [DISPOSITION_LABELS[status] for status in statuses]
        value, accepted = QInputDialog.getItem(
            self, "Change Patient Disposition", "New disposition:", labels, editable=False
        )
        if not accepted:
            return
        target = statuses[labels.index(value)]
        if target is AdmissionStatus.DECEASED:
            answer = QMessageBox.question(
                self,
                "Confirm death status",
                "Mark the selected patient as deceased? This clinical status requires "
                "explicit confirmation.",
            )
            if answer is not QMessageBox.StandardButton.Yes:
                return
        if target is AdmissionStatus.ARCHIVED and not self._confirm_archive_change():
            return
        if self._controller.change_patient_status(patient.id, target):
            self.refresh()

    @non_reentrant
    def prompt_readmit(self) -> None:
        dialog = PatientSearchDialog(self._controller, self)
        dialog.setWindowTitle("Readmit Patient — Find Existing Chart")
        dialog.scope_toggle.setChecked(True)
        dialog.search.setPlaceholderText("Search by patient name or MRN")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            patient = self._controller.selected_patient()
            if patient is not None and patient.admission_status is AdmissionStatus.ADMITTED:
                self.status_filter.setCurrentIndex(0)
                self.view_filter.setCurrentIndex(0)
                self.refresh()
                self.list_view.setCurrentIndex(self.model.index_for(patient.id))

    @non_reentrant
    def _readmit(self) -> None:
        patient = self._selected_patient()
        if patient is not None and self._controller.readmit_patient(patient.id):
            self.status_filter.setCurrentIndex(0)
            self.refresh()
            self.list_view.setCurrentIndex(self.model.index_for(patient.id))

    def _confirm_archive(self) -> None:
        patient = self._selected_patient()
        if patient is None or not self._confirm_archive_change():
            return
        if self._controller.archive_patient(patient.id):
            self.refresh()

    def _confirm_archive_change(self) -> bool:
        answer = QMessageBox.question(
            self,
            "Confirm archive",
            "Archive the selected patient? The record will leave the active census but remain "
            "available for readmission.",
        )
        return answer is QMessageBox.StandardButton.Yes

    @non_reentrant
    def _confirm_purge(self) -> None:
        patient = self._selected_patient()
        if patient is None:
            return
        answer = QMessageBox.warning(
            self,
            "Confirm permanent deletion",
            "Permanently delete this archived patient and all owned records? "
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer is QMessageBox.StandardButton.Yes and self._controller.purge_patient(patient.id):
            self.refresh()

    def _move(self, offset: int) -> None:
        patient = self._selected_patient()
        if (
            patient is not None
            and self._controller.move_active_patient(patient.id, offset) is not None
        ):
            self.refresh()

    def _selected_patient(self) -> Patient | None:
        identifier = self.model.identifier(self.list_view.currentIndex())
        if not isinstance(identifier, UUID):
            return None
        patient = self._controller.selected_patient()
        if patient is not None and patient.id == identifier:
            return patient
        return None

    def _update_action_state(self) -> None:
        patient = self._selected_patient()
        # One census read instead of one query per disposition bin.
        counts = dict.fromkeys(AdmissionStatus, 0)
        for row in self._controller.patients(status=None):
            counts[row.admission_status] += 1
        self.census_status.setText(
            f"Active {counts[AdmissionStatus.ADMITTED]} | "
            f"Home {counts[AdmissionStatus.DISCHARGED]} | "
            f"IMC {counts[AdmissionStatus.TRANSFERRED]} | "
            f"Shown {self.model.rowCount()}"
        )
        self.selected_status.setText(
            "Selected: none"
            if patient is None
            else (
                f"Selected: {patient.name}"
                if patient.admission_status is AdmissionStatus.ADMITTED
                else f"Selected: {patient.name} | {DISPOSITION_LABELS[patient.admission_status]}"
            )
        )
        if patient is None:
            self.care_mode_button.setText("Mode")
            for button in (
                self.care_mode_button,
                self.rename_button,
                self.details_button,
                self.status_button,
                self.readmit_button,
                self.archive_button,
                self.purge_button,
                self.move_up_button,
                self.move_down_button,
            ):
                button.setEnabled(False)
            for button in (
                self.home_button,
                self.imc_button,
                self.active_button,
                self.death_button,
            ):
                button.setEnabled(False)
            return
        self.care_mode_button.setText(f"Mode: {patient.care_mode.value.upper()}")
        self.care_mode_button.setEnabled(True)
        self.rename_button.setEnabled(True)
        self.details_button.setEnabled(True)
        self.status_button.setEnabled(bool(patient.allowed_admission_statuses))
        self.readmit_button.setEnabled(
            patient.admission_status
            in {
                AdmissionStatus.DISCHARGED,
                AdmissionStatus.TRANSFERRED,
                AdmissionStatus.ARCHIVED,
            }
        )
        self.archive_button.setEnabled(
            patient.admission_status
            in {
                AdmissionStatus.ADMITTED,
                AdmissionStatus.DISCHARGED,
                AdmissionStatus.TRANSFERRED,
            }
        )
        self.purge_button.setEnabled(patient.admission_status is AdmissionStatus.ARCHIVED)
        manual_active = (
            patient.admission_status is AdmissionStatus.ADMITTED
            and self.sort_mode.currentData() == SearchSort.MANUAL
        )
        self.move_up_button.setEnabled(manual_active)
        self.move_down_button.setEnabled(manual_active)
        self.home_button.setEnabled(
            AdmissionStatus.DISCHARGED in patient.allowed_admission_statuses
        )
        self.imc_button.setEnabled(
            AdmissionStatus.TRANSFERRED in patient.allowed_admission_statuses
        )
        self.active_button.setEnabled(
            AdmissionStatus.ADMITTED in patient.allowed_admission_statuses
        )
        self.death_button.setEnabled(AdmissionStatus.DECEASED in patient.allowed_admission_statuses)
        self._update_context_menu_state()

    @staticmethod
    def _row(patient: SearchResult | Patient) -> ListRow:
        if isinstance(patient, SearchResult):
            soap_uploaded = patient.soap_uploaded
            pending = patient.pending_problem_reviews
            acuity = patient.acuity
            open_todos = patient.open_todos
            pending_diagnostics = patient.pending_diagnostics
            overdue = patient.overdue_tasks
            arrived_at = patient.arrived_at
        else:
            soap_uploaded = latest_note_uploaded(patient)
            pending = pending_review_count(patient)
            latest = patient.hospital_days[-1] if patient.hospital_days else None
            acuity = latest.acuity if latest is not None else patient.acuity
            counts = latest_day_task_counts(patient)
            open_todos = counts.open_todos
            pending_diagnostics = counts.pending_diagnostics
            overdue = counts.overdue_tasks
            arrived_at = latest_arrival(patient)
        # Most urgent work first so it is readable at a glance down the census.
        work: list[str] = []
        if overdue:
            work.append(f"⚠ {overdue} overdue")
        if open_todos:
            work.append(f"{open_todos} to-do")
        if pending_diagnostics:
            work.append(f"{pending_diagnostics} Dx pending")
        if pending:
            work.append(f"Problems: {pending} need review")
        parts = [*work, patient.species]
        if patient.admission_status is not AdmissionStatus.ADMITTED:
            parts.append(DISPOSITION_LABELS[patient.admission_status])
        parts.append(f"MRN {patient.mrn or 'Not recorded'}")
        parts.append("SOAP copied ✓" if soap_uploaded else "SOAP not copied")
        metadata = " · ".join(parts)
        primary = (
            patient.name
            if patient.care_mode is CareMode.ICU
            else f"{patient.name}  [{patient.care_mode.value.upper()}]"
        )
        tooltip = f"Acuity: {acuity.value.title()}"
        if soap_uploaded:
            tooltip += " · Copied to EMR"
        if arrived_at is not None:
            tooltip += f" · Current visit/day started {arrived_at.astimezone():%m/%d %H:%M}"
        return ListRow(
            patient.id,
            primary,
            metadata,
            decoration=EMR_COPIED_COLOR if soap_uploaded else ACUITY_COLORS[acuity],
            tooltip=tooltip,
        )
