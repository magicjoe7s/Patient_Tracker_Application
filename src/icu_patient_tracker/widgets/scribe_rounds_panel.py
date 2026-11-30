"""Patient-level history of immutable scribe rounds Markdown."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.scribe_rounds import ScribeRoundsEntry, ScribeRoundsImport
from icu_patient_tracker.ui.controller import PresentationController


class ScribeRoundsPanel(QWidget):
    """Show normalized patient Markdown beside the exact immutable source paste."""

    import_requested = Signal()

    def __init__(self, controller: PresentationController) -> None:
        super().__init__()
        self._controller = controller
        self._rows: list[tuple[ScribeRoundsImport, ScribeRoundsEntry]] = []
        self.history = QComboBox()
        self.history.setAccessibleName("Imported scribe rounds history")
        self.import_button = QPushButton("Import Scribe Rounds…")
        top = QHBoxLayout()
        top.addWidget(QLabel("Saved import:"))
        top.addWidget(self.history, 1)
        top.addWidget(self.import_button)
        self.meta = QLabel("No scribe rounds saved for this patient")
        self.patient_markdown = QPlainTextEdit()
        self.patient_markdown.setReadOnly(True)
        self.patient_markdown.setAccessibleName("Saved patient rounds Markdown")
        self.original_source = QPlainTextEdit()
        self.original_source.setReadOnly(True)
        self.original_source.setAccessibleName("Original immutable scribe paste")
        views = QTabWidget()
        views.addTab(self.patient_markdown, "Patient Markdown")
        views.addTab(self.original_source, "Original Paste")
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.meta)
        layout.addWidget(views, 1)
        self.import_button.clicked.connect(self.import_requested)
        self.history.currentIndexChanged.connect(self._show_selected)

    def refresh(self) -> None:
        patient_id = self._controller.context.patient_id
        imports = self._controller.selected_scribe_rounds()
        self._rows = [
            (imported, entry)
            for imported in imports
            for entry in imported.entries
            if entry.matched_patient_id == patient_id
        ]
        self.history.blockSignals(True)
        self.history.clear()
        for imported, entry in self._rows:
            self.history.addItem(
                f"{imported.rounds_date:%b %d, %Y} · "
                f"{imported.shift_type.value.title()} · {entry.service.title()}"
            )
        self.history.blockSignals(False)
        self._show_selected(0 if self._rows else -1)

    def _show_selected(self, index: int) -> None:
        if index < 0 or index >= len(self._rows):
            self.meta.setText("No scribe rounds saved for this patient")
            self.patient_markdown.clear()
            self.original_source.clear()
            return
        imported, entry = self._rows[index]
        self.meta.setText(
            f"Imported {imported.imported_at.astimezone():%b %d, %Y %H:%M} · "
            f"{len(entry.task_ids)} linked To Do(s) · source preserved unchanged"
        )
        self.patient_markdown.setPlainText(entry.markdown_text)
        self.original_source.setPlainText(imported.source_text)
