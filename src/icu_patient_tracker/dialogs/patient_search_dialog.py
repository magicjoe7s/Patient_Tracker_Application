"""Legacy-oriented live patient search window."""

from __future__ import annotations

from uuid import UUID

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.dialogs.patient_browser_dialog import PatientBrowserDialog
from icu_patient_tracker.dialogs.search_help import show_search_help
from icu_patient_tracker.domain.enums import AdmissionStatus
from icu_patient_tracker.services.search_query import SearchQueryError, parse_search_query
from icu_patient_tracker.services.search_service import SearchFilters, SearchResult
from icu_patient_tracker.ui.background_search import BackgroundSearch
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.models import ListRow, StableListModel


class PatientSearchDialog(QDialog):
    """Find existing patients and return inactive patients to the active census."""

    def __init__(
        self,
        controller: PresentationController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Tool)
        self._controller = controller
        self._browser: PatientBrowserDialog | None = None
        self._statuses: dict[UUID, AdmissionStatus] = {}
        self._patients: dict[UUID, SearchResult] = {}
        self.preview = QLabel("No matching patients")
        self._search_worker = BackgroundSearch(self)
        self._search_worker.ready.connect(self._show_patients)
        self._search_worker.failed.connect(
            lambda: self.preview.setText("Search failed. Try again.")
        )
        self.setWindowTitle("Patient Search")
        self.resize(580, 380)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search name, MRN, problems, or chart text")
        self.search.setAccessibleName("Patient search query")
        self.search_field = QComboBox()
        self.search_field.addItems(["Entire chart", "Problems"])
        self.search_field.setAccessibleName("Search within")
        self.search_field.setToolTip(
            "Search formal problem lists, daily and SOAP assessments, and Sandbox text "
            "across all hospital days, including resolved problems"
        )
        self.scope_toggle = QPushButton("Active patients")
        self.scope_toggle.setCheckable(True)
        self.scope_toggle.setChecked(False)
        self.scope_toggle.setAccessibleName("Search active or all patients")
        self.scope_toggle.setToolTip("Include Home, IMC, Death, and Archived patients")
        self.results = QListView()
        self.results.setAccessibleName("Patient search results")
        self.model = StableListModel()
        self.results.setModel(self.model)
        self.reactivate_button = QPushButton("Reactivate on Active Board")
        self.reactivate_button.setEnabled(False)
        self.reactivate_button.setToolTip("Return this patient to Active, preserving their chart")
        layout = QVBoxLayout(self)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.search_field)
        search_row.addWidget(self.scope_toggle)
        layout.addLayout(search_row)
        options = QHBoxLayout()
        self.synonyms_toggle = QCheckBox("Medical synonyms")
        self.synonyms_toggle.setChecked(True)
        options.addWidget(self.synonyms_toggle)
        help_button = QPushButton("Search help")
        help_button.setAutoDefault(False)
        help_button.clicked.connect(lambda: show_search_help(self))
        options.addWidget(help_button)
        layout.addLayout(options)
        self.browse_button = QPushButton("Browse All Patients…")
        self.browse_button.setAutoDefault(False)
        self.browse_button.clicked.connect(self._show_browser)
        layout.addWidget(self.browse_button)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.preview)
        layout.addWidget(self.reactivate_button)
        self.search.textChanged.connect(self.refresh)
        self.synonyms_toggle.toggled.connect(self.refresh)
        self.search_field.currentIndexChanged.connect(self._search_field_changed)
        self.scope_toggle.toggled.connect(self._scope_changed)
        self.results.clicked.connect(self._update_preview)
        self.results.doubleClicked.connect(self._activate)
        self.results.selectionModel().currentChanged.connect(
            lambda _current, _previous: self._update_preview()
        )
        self.reactivate_button.clicked.connect(self._reactivate)
        self.refresh()

    def _show_browser(self) -> None:
        if self._browser is None:
            self._browser = PatientBrowserDialog(self._controller, self)
            self._browser.accepted.connect(self.accept)
        self._browser.show_browser()

    def show_search(self) -> None:
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        self.search.selectAll()

    def refresh(self) -> None:
        query = self.search.text()
        try:
            parse_search_query(query)
        except SearchQueryError as error:
            self._search_worker.cancel()
            self.model.replace(())
            self.reactivate_button.setEnabled(False)
            self.preview.setText(str(error))
            return
        status = None if self.scope_toggle.isChecked() else AdmissionStatus.ADMITTED
        problems_only = self.search_field.currentIndex() == 1
        medical_synonyms = self.synonyms_toggle.isChecked()
        if query.strip():
            service = self._controller.services.search
            self._search_worker.request(
                lambda: service.search(
                    query, filters=SearchFilters(
                        status=status, problems_only=problems_only,
                        medical_synonyms=medical_synonyms,
                    )
                )
            )
            self.model.replace(())
            self.reactivate_button.setEnabled(False)
            self.preview.setText("Searching…")
            return
        self._search_worker.cancel()
        self._show_patients(self._controller.patients(status=status))

    def _search_field_changed(self, _index: int) -> None:
        self.search.setPlaceholderText(
            "Search problems, assessments, or Sandbox"
            if self.search_field.currentIndex() == 1
            else "Search name, MRN, problems, or chart text"
        )
        self.refresh()

    def _scope_changed(self, include_all: bool) -> None:
        self.scope_toggle.setText("All patients" if include_all else "Active patients")
        self.refresh()

    def _show_patients(self, patients: tuple[SearchResult, ...]) -> None:
        self._statuses = {patient.id: patient.status for patient in patients}
        self._patients = {patient.id: patient for patient in patients}
        selected = self.selected_id()
        self.model.replace(
            ListRow(
                patient.id,
                patient.name,
                f"{patient.status.value.title()} · MRN {patient.mrn or 'Not recorded'}",
            )
            for patient in patients
        )
        index = self.model.index_for(selected)
        if not index.isValid() and self.model.rowCount() > 0:
            index = self.model.index(0, 0)
        if index.isValid():
            self.results.setCurrentIndex(index)
        self._update_preview()

    def selected_id(self) -> UUID | None:
        value = self.model.identifier(self.results.currentIndex())
        return value if isinstance(value, UUID) else None

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            self._activate()
            return
        super().keyPressEvent(event)

    def _update_preview(self, index: QModelIndex | None = None) -> None:
        del index
        patient_id = self.selected_id()
        self.reactivate_button.setEnabled(
            patient_id is not None and self._statuses.get(patient_id)
            in {AdmissionStatus.DISCHARGED, AdmissionStatus.TRANSFERRED, AdmissionStatus.ARCHIVED}
        )
        row = self.results.currentIndex().row()
        count = self.model.rowCount()
        self.preview.setText(
            "No matching patients"
            if row < 0
            else f"Preview: {self.model.data(self.results.currentIndex())} ({row + 1}/{count})"
        )
        patient = self._patients.get(patient_id) if patient_id is not None else None
        self.preview.setToolTip(
            "\n".join(f"{e.description}\n{e.snippet}" for e in patient.match_evidence)
            if patient else ""
        )

    def _reactivate(self) -> None:
        patient_id = self.selected_id()
        if (
            patient_id is not None
            and self.reactivate_button.isEnabled()
            and self._controller.readmit_patient(patient_id) is not None
            and self._controller.select_patient(patient_id)
        ):
            self.accept()

    def _activate(self, index: QModelIndex | None = None) -> None:
        del index
        patient_id = self.selected_id()
        if patient_id is not None and self._controller.select_patient(patient_id):
            self.accept()
