"""A spacious, searchable browser for the complete patient history."""

from __future__ import annotations

import logging
from contextlib import suppress
from uuid import UUID

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer
from PySide6.QtGui import (
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMoveEvent,
    QResizeEvent,
    QShortcut,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableView,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.dialogs.search_help import evidence_html, show_search_help
from icu_patient_tracker.domain.enums import AdmissionStatus, CareMode
from icu_patient_tracker.services.exceptions import ApplicationServiceError
from icu_patient_tracker.services.search_query import SearchQueryError, parse_search_query
from icu_patient_tracker.services.search_service import SearchFilters, SearchResult
from icu_patient_tracker.ui.background_search import BackgroundSearch
from icu_patient_tracker.ui.controller import PresentationController

BROWSER_LAYOUT_PREFERENCE = "patient_browser_layout"


class PatientBrowserDialog(QDialog):
    """Browse records without changing the selected chart until explicitly opened."""

    def __init__(
        self, controller: PresentationController, parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self._layout_ready = False
        self._controller = controller
        self._patients: dict[UUID, SearchResult] = {}
        self._selection: UUID | None = None
        self._last_query = ""
        self.setWindowTitle("Browse All Patients")
        self.resize(1200, 780)
        self.setMinimumSize(720, 480)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search name, MRN, problems, or chart text across all days")
        self.search.setAccessibleName("Patient browser search query")
        self.search.setToolTip(
            "Finds partial text and small spelling errors across the chart. "
            "All search words must match. Short words and numeric IDs use literal matching."
        )
        self.search.installEventFilter(self)
        self.search_field = QComboBox()
        self.search_field.addItems(["Entire chart", "Problems"])
        self.search_field.setAccessibleName("Search within")
        self.status_filter = QComboBox()
        self.status_filter.addItem("All patients", None)
        for status in AdmissionStatus:
            self.status_filter.addItem(status.value.title(), status)
        self.status_filter.setAccessibleName("Patient status filter")
        self.care_mode_filter = QComboBox()
        self.care_mode_filter.addItem("All care modes", None)
        for mode in CareMode:
            self.care_mode_filter.addItem(self._care_mode_label(mode), mode)
        self.care_mode_filter.setAccessibleName("Patient care mode filter")
        self.clear_button = QPushButton("Clear search")
        self.clear_button.setAutoDefault(False)
        self.clear_button.clicked.connect(self.search.clear)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.clear_button)
        search_row.addWidget(self.search_field)
        search_row.addWidget(self.status_filter)
        search_row.addWidget(self.care_mode_filter)
        self.synonyms_toggle = QCheckBox("Medical synonyms")
        self.synonyms_toggle.setChecked(True)
        self.synonyms_toggle.setToolTip("Include listed abbreviations and full medical terms")
        self.help_button = QPushButton("Search help")
        self.help_button.setAutoDefault(False)
        self.help_button.clicked.connect(lambda: show_search_help(self))
        options_row = QHBoxLayout()
        options_row.addWidget(self.synonyms_toggle)
        options_row.addStretch(1)
        options_row.addWidget(self.help_button)
        self.model_sort_role = Qt.ItemDataRole.UserRole + 1

        self.results = QTableView()
        self.results.setAccessibleName("All patient records")
        self.model = QStandardItemModel(0, 8, self)
        self.model.setSortRole(self.model_sort_role)
        self.model.setHorizontalHeaderLabels(
            ["Patient", "MRN", "Species", "Status", "Care mode", "Acuity", "Match", "Summary"]
        )
        self.results.setModel(self.model)
        self.results.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.results.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.results.setAlternatingRowColors(True)
        self.results.setWordWrap(False)
        self.results.verticalHeader().hide()
        self.results.horizontalHeader().setStretchLastSection(True)
        self.results.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((180, 85, 85, 100, 90, 85, 105)):
            self.results.setColumnWidth(column, width)
        self.results.setSortingEnabled(True)
        self.results.sortByColumn(0, Qt.SortOrder.AscendingOrder)

        preview_panel = QWidget()
        panels = QHBoxLayout(preview_panel)
        panels.setContentsMargins(0, 0, 0, 0)
        info_panel = QWidget()
        preview_layout = QVBoxLayout(info_panel)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(QLabel("Patient preview"))
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("Patient preview")
        preview_layout.addWidget(self.preview)
        reasons_panel = QWidget()
        reasons_layout = QVBoxLayout(reasons_panel)
        reasons_layout.setContentsMargins(0, 0, 0, 0)
        reasons_layout.addWidget(QLabel("Why this patient matched"))
        self.match_details = QTextBrowser()
        self.match_details.setAccessibleName("Why this patient matched")
        reasons_layout.addWidget(self.match_details)
        panels.addWidget(info_panel, 1)
        panels.addWidget(reasons_panel, 1)
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(self.results)
        self.splitter.addWidget(preview_panel)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizes([460, 210])

        self.count_label = QLabel("Loading patients…")
        self.count_label.setWordWrap(True)
        self.open_button = QPushButton("Open patient chart")
        self.open_button.setAutoDefault(False)
        self.open_button.setEnabled(False)
        close_button = QPushButton("Close")
        close_button.setAutoDefault(False)
        close_button.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addWidget(self.count_label, 1)
        footer.addWidget(self.open_button)
        footer.addWidget(close_button)
        layout = QVBoxLayout(self)
        layout.addLayout(search_row)
        layout.addLayout(options_row)
        layout.addWidget(self.splitter, 1)
        layout.addLayout(footer)

        self._worker = BackgroundSearch(self)
        self._worker.ready.connect(self._show_patients)
        self._worker.failed.connect(self._failed)
        self._preview_worker = BackgroundSearch(self)
        self._preview_worker.ready.connect(self._show_preview)
        self._preview_worker.failed.connect(self._preview_failed)
        self.search.textChanged.connect(self.refresh)
        self.search_field.currentIndexChanged.connect(self.refresh)
        self.status_filter.currentIndexChanged.connect(self.refresh)
        self.care_mode_filter.currentIndexChanged.connect(self.refresh)
        self.synonyms_toggle.toggled.connect(self.refresh)
        self.results.selectionModel().currentChanged.connect(self._update_preview)
        self.results.activated.connect(self._open)
        self.search.returnPressed.connect(self._open)
        self.open_button.clicked.connect(self._open)
        self._find_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self._find_shortcut.activated.connect(self._focus_search)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(350)
        self._layout_timer.timeout.connect(self._save_layout)
        header = self.results.horizontalHeader()
        header.setSectionsMovable(True)
        header.sectionResized.connect(self._queue_layout_save)
        header.sectionMoved.connect(self._queue_layout_save)
        header.sortIndicatorChanged.connect(self._queue_layout_save)
        self.splitter.splitterMoved.connect(self._queue_layout_save)
        self._restore_layout()
        self._layout_ready = True

    def show_browser(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self._focus_search()
        self.refresh()

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    @staticmethod
    def _care_mode_label(mode: CareMode) -> str:
        return "Inpatient" if mode is CareMode.HOSPITALIST else mode.value.upper()

    def refresh(self) -> None:
        self._selection = self.selected_id() or self._selection
        query = self.search.text()
        if query.strip() and not self._last_query.strip():
            self.results.sortByColumn(6, Qt.SortOrder.AscendingOrder)
        self._last_query = query
        self._preview_worker.cancel()
        try:
            parse_search_query(query)
        except SearchQueryError as error:
            self._worker.cancel()
            self.model.removeRows(0, self.model.rowCount())
            self.open_button.setEnabled(False)
            self.preview.setPlainText("Check the search shortcuts.")
            self.match_details.clear()
            self.count_label.setText(str(error))
            return
        status = self.status_filter.currentData()
        care_mode = self.care_mode_filter.currentData()
        filters = SearchFilters(
            status=AdmissionStatus(status) if status is not None else None,
            problems_only=self.search_field.currentIndex() == 1,
            care_mode=CareMode(care_mode) if care_mode is not None else None,
            medical_synonyms=self.synonyms_toggle.isChecked(),
        )
        service = self._controller.services.search
        self._worker.request(lambda: service.search(query, filters=filters))
        self.model.removeRows(0, self.model.rowCount())
        self.count_label.setText("Searching…" if query.strip() else "Loading patients…")
        self.preview.clear()
        self.match_details.setPlainText("Searching…")
        self.open_button.setEnabled(False)

    def _show_patients(self, patients: tuple[SearchResult, ...]) -> None:
        self._patients = {patient.id: patient for patient in patients}
        self.results.setSortingEnabled(False)
        self.model.removeRows(0, self.model.rowCount())
        for patient in patients:
            values = (
                patient.name, patient.mrn or "", patient.species,
                patient.status.value.title(), self._care_mode_label(patient.care_mode),
                patient.acuity.value.title(),
                ("Exact match", "Similar match", "Synonym match", "Synonym + spelling")[
                    patient.match_rank
                ]
                if self.search.text().strip() else "",
                patient.summary,
            )
            items = [QStandardItem(value) for value in values]
            for column, item in enumerate(items):
                item.setData(patient.id, Qt.ItemDataRole.UserRole)
                item.setData(
                    patient.match_rank if column == 6 else item.text().casefold(),
                    self.model_sort_role,
                )
                item.setToolTip(item.text())
            items[6].setToolTip("\n".join(e.description for e in patient.match_evidence))
            self.model.appendRow(items)
        self.results.setSortingEnabled(True)
        selected_row = 0
        for row in range(self.model.rowCount()):
            if self.model.item(row, 0).data(Qt.ItemDataRole.UserRole) == self._selection:
                selected_row = row
                break
        if patients:
            self.results.setCurrentIndex(self.model.index(selected_row, 0))
        self.count_label.setText(f"{len(patients):,} patients · Enter or double-click to open")
        self._update_preview()

    def selected_id(self) -> UUID | None:
        index = self.results.currentIndex()
        value = index.data(Qt.ItemDataRole.UserRole) if index.isValid() else None
        return value if isinstance(value, UUID) else None

    def _update_preview(self, *_args: object) -> None:
        patient_id = self.selected_id()
        patient = self._patients.get(patient_id) if patient_id is not None else None
        self.open_button.setEnabled(patient is not None)
        if patient is None:
            self._preview_worker.cancel()
            self.preview.setPlainText("No matching patients")
            self.match_details.setPlainText("No matching patients")
            return
        self._selection = patient.id
        self.match_details.setHtml(evidence_html(patient.match_evidence))
        self._render_preview(patient, "Loading problem list…")
        service = self._controller.services.search
        self._preview_worker.request(lambda: service.preview(patient.id))

    def _show_preview(self, patients: tuple[SearchResult, ...]) -> None:
        if not patients or patients[0].id != self.selected_id():
            return
        patient = patients[0]
        heading = (
            f"Problem list · {patient.problem_day} (latest hospital day)"
            if patient.problem_day else "Problem list"
        )
        self._render_preview(
            patient, f"{heading}\n{patient.problem_preview or 'No problems recorded.'}",
        )

    def _preview_failed(self) -> None:
        patient_id = self.selected_id()
        patient = self._patients.get(patient_id) if patient_id is not None else None
        if patient is not None:
            self._render_preview(
                patient, "Problem list could not be loaded. Select again to retry.",
            )

    def _render_preview(self, patient: SearchResult, problems: str) -> None:
        self.preview.setPlainText(
            f"{patient.name}\n"
            f"MRN: {patient.mrn or 'Not recorded'}    Species: {patient.species}\n"
            f"Status: {patient.status.value.title()}    "
            f"Care mode: {self._care_mode_label(patient.care_mode)}    "
            f"Acuity: {patient.acuity.value.title()}\n\n"
            f"One-liner\n{patient.summary or 'No one-liner recorded.'}\n\n{problems}"
        )

    def _failed(self) -> None:
        self.count_label.setText("Search failed. Change the search or reopen to try again.")
        self.preview.setPlainText("Unable to load patients.")
        self.match_details.clear()

    def _open(self, *_args: object) -> None:
        patient_id = self.selected_id()
        if patient_id is not None and self._controller.select_patient(patient_id):
            self.accept()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.search and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Down and self.model.rowCount()
        ):
            self.results.setFocus()
            if not self.results.currentIndex().isValid():
                self.results.setCurrentIndex(self.model.index(0, 0))
            return True
        return super().eventFilter(watched, event)

    def done(self, result: int) -> None:
        self._worker.cancel()
        self._preview_worker.cancel()
        self._save_layout()
        super().done(result)

    def _restore_layout(self) -> None:
        config = self._controller.settings()
        state = config.user_preferences.get(BROWSER_LAYOUT_PREFERENCE, {}) if config else {}
        if not isinstance(state, dict):
            return
        for key, restore in (
            ("geometry", self.restoreGeometry),
            ("header", self.results.horizontalHeader().restoreState),
            ("splitter", self.splitter.restoreState),
        ):
            value = state.get(key)
            if isinstance(value, str) and len(value) <= 16384:
                with suppress(ValueError, UnicodeError):
                    restore(QByteArray.fromHex(value.encode("ascii")))

    def _queue_layout_save(self, *_args: object) -> None:
        if self._layout_ready and self.isVisible():
            self._layout_timer.start()

    def _save_layout(self) -> None:
        if not self._layout_ready:
            return
        self._layout_timer.stop()
        config = self._controller.settings()
        if config is None:
            return
        state = {
            "geometry": bytes(self.saveGeometry().toHex().data()).decode("ascii"),
            "header": bytes(
                self.results.horizontalHeader().saveState().toHex().data()
            ).decode("ascii"),
            "splitter": bytes(self.splitter.saveState().toHex().data()).decode("ascii"),
        }
        preferences = dict(config.user_preferences)
        if preferences.get(BROWSER_LAYOUT_PREFERENCE) != state:
            preferences[BROWSER_LAYOUT_PREFERENCE] = state
            try:
                self._controller.services.settings.update(user_preferences=preferences)
            except ApplicationServiceError as error:
                logging.getLogger(__name__).warning(
                    "Patient browser layout was not saved: %s", error,
                )

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        self._queue_layout_save()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._queue_layout_save()

    def hideEvent(self, event: QHideEvent) -> None:
        self._save_layout()
        self._preview_worker.cancel()
        super().hideEvent(event)
