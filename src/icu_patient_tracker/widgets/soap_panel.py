"""Lossless canonical SOAP Markdown editor."""

from __future__ import annotations

from uuid import UUID

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from icu_patient_tracker.domain.enums import SOAPDocumentType
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.services.soap_mapping import CanonicalSOAPMapper
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.text_refresh import set_plain_text_safely


class SOAPMarkdownEdit(QPlainTextEdit):
    """Traverse literal input tokens with Tab while retaining ordinary text editing."""

    placeholder_requested = Signal(bool)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            backwards = event.key() == Qt.Key.Key_Backtab or bool(
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            )
            self.placeholder_requested.emit(backwards)
            event.accept()
            return
        super().keyPressEvent(event)


class TemplateChoiceDialog(QDialog):
    """Show every template choice and accept its matching numeric keypad key."""

    def __init__(self, choices: tuple[str, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose value")
        self.setModal(True)
        self.selected_choice: str | None = None
        self._choices = choices
        layout = QVBoxLayout(self)
        instruction = QLabel(
            "Press the option number on the numeric keypad, or click an option."
        )
        instruction.setWordWrap(True)
        layout.addWidget(instruction)
        self.option_buttons: list[QPushButton] = []
        for index, choice in enumerate(choices, start=1):
            shortcut = str(index) if index <= 9 else "0" if index == 10 else ""
            label = f"{shortcut}. {choice}" if shortcut else f"{index}. {choice}"
            button = QPushButton(label)
            button.setAccessibleName(f"Option {index}: {choice}")
            button.clicked.connect(
                lambda _checked=False, choice=choice: self._select(choice)
            )
            layout.addWidget(button)
            self.option_buttons.append(button)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.setMinimumWidth(420)

    def _select(self, choice: str) -> None:
        self.selected_choice = choice
        self.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key_indexes = {
            Qt.Key.Key_1.value: 0,
            Qt.Key.Key_2.value: 1,
            Qt.Key.Key_3.value: 2,
            Qt.Key.Key_4.value: 3,
            Qt.Key.Key_5.value: 4,
            Qt.Key.Key_6.value: 5,
            Qt.Key.Key_7.value: 6,
            Qt.Key.Key_8.value: 7,
            Qt.Key.Key_9.value: 8,
            Qt.Key.Key_0.value: 9,
        }
        index = key_indexes.get(event.key())
        if index is not None and index < len(self._choices):
            self._select(self._choices[index])
            event.accept()
            return
        super().keyPressEvent(event)


def choose_template_option(
    choices: tuple[str, ...], parent: QWidget | None = None
) -> str | None:
    dialog = TemplateChoiceDialog(choices, parent)
    return (
        dialog.selected_choice
        if dialog.exec() == QDialog.DialogCode.Accepted
        else None
    )


def move_template_placeholder(
    editor: QPlainTextEdit, backwards: bool, parent: QWidget | None = None
) -> bool:
    """Resolve prefix/choices metadata, or select a plain input token."""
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
    token_end = position + len("#INPUT#")
    if token_end < len(text) and text[token_end] == "[":
        choice_end = text.find("]", token_end + 1)
        if choice_end >= 0:
            segments = text[token_end + 1 : choice_end].split("/")
            prefix = segments[0].strip()
            choices = tuple(
                item.strip() for item in segments[1:]
                if item.strip()
            )
            if choices:
                value = choose_template_option(choices, parent)
                if value is None:
                    return False
                value = f"{prefix} {value}" if prefix else value
                cursor.setPosition(position)
                cursor.setPosition(choice_end + 1, QTextCursor.MoveMode.KeepAnchor)
                cursor.insertText(value)
                nested_position = value.find("#INPUT#")
                if nested_position >= 0:
                    cursor.setPosition(position + nested_position)
                editor.setTextCursor(cursor)
                editor.setFocus()
                return True
    cursor.setPosition(position)
    cursor.setPosition(token_end, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    editor.setFocus()
    return True


class SOAPPanel(QWidget):
    """Edit one complete Markdown document; mapping remains in the service layer."""

    popup_requested = Signal(str)

    def __init__(
        self,
        controller: PresentationController,
        *,
        document_type: SOAPDocumentType = SOAPDocumentType.DAILY,
        label: str = "SOAP",
        editor_key: str = "soap",
    ) -> None:
        super().__init__()
        self._controller = controller
        self.document_type = document_type
        self.label = label
        self.editor_key = editor_key
        self._document_id: UUID | None = None
        self._loaded_generation = -1
        self._base_recovery_values: dict[str, str] = {}
        self.status_label = QLabel(f"No {label} document")
        self.markdown = SOAPMarkdownEdit()
        self.markdown.setAccessibleName(f"{label} Markdown")
        self.markdown.setTabChangesFocus(False)
        self.save_button = QPushButton("Save SOAP")
        self.save_button.hide()
        self.copy_button = QPushButton(f"Copy {label}")
        self.emr_uploaded = QCheckBox("Uploaded to EMR")
        self.popup_button = QPushButton("Pop out")
        buttons = QHBoxLayout()
        buttons.addWidget(self.copy_button)
        buttons.addWidget(self.popup_button)
        buttons.addWidget(self.emr_uploaded)
        layout = QVBoxLayout(self)
        layout.addWidget(self.status_label)
        layout.addWidget(self.markdown)
        layout.addLayout(buttons)
        self.save_button.clicked.connect(self.save)
        self.copy_button.clicked.connect(self.copy_to_clipboard)
        self.popup_button.clicked.connect(
            lambda: self.popup_requested.emit(self.document_type.value)
        )
        self.emr_uploaded.toggled.connect(self._set_emr_uploaded)
        self.markdown.textChanged.connect(self._mark_dirty)
        self.markdown.placeholder_requested.connect(self._move_placeholder)

    def refresh(self, *, force: bool = False) -> None:
        generation = self._controller.context.generation
        # Autosave and cross-panel synchronization may request a refresh while the
        # clinician is paused mid-sentence. Never reload the focused document for the
        # same patient/day; a genuine context change has a new generation.
        if self.markdown.hasFocus() and generation == self._loaded_generation:
            return
        if (
            not force
            and self._controller.context.is_dirty
            and generation == self._loaded_generation
        ):
            return
        day = self._controller.selected_day()
        documents = (
            tuple(
                item
                for item in day.soap_documents
                if item.document_type is self.document_type
            )
            if day is not None
            else ()
        )
        document = documents[-1] if documents else None
        if day is not None and document is None:
            document = self._controller.save_soap(
                None, markdown_text="", document_type=self.document_type
            )
        if document is not None and (
            not document.markdown_text
            or (
                document.document_type is SOAPDocumentType.DAILY
                and CanonicalSOAPMapper.repair_heading(document.markdown_text)
                != document.markdown_text
            )
        ):
            document = self._controller.ensure_soap_markdown(document.id)
        self._load(document, generation, force=force or generation != self._loaded_generation)

    def save(self) -> bool:
        if self._loaded_generation != self._controller.context.generation:
            return False
        cursor = self.markdown.textCursor()
        anchor = cursor.anchor()
        position = cursor.position()
        vertical = self.markdown.verticalScrollBar().value()
        horizontal = self.markdown.horizontalScrollBar().value()
        focused = self.markdown.hasFocus()
        document = self._controller.save_soap(
            self._document_id,
            markdown_text=self.markdown.toPlainText(),
            document_type=self.document_type,
        )
        if document is None:
            self.status_label.setText("Save failed")
            return False
        self._document_id = document.id
        self._set_text(document.markdown_text)
        restored = self.markdown.textCursor()
        limit = len(self.markdown.toPlainText())
        restored.setPosition(min(anchor, limit))
        restored.setPosition(min(position, limit), QTextCursor.MoveMode.KeepAnchor)
        self.markdown.setTextCursor(restored)
        self.markdown.verticalScrollBar().setValue(vertical)
        self.markdown.horizontalScrollBar().setValue(horizontal)
        if focused:
            self.markdown.setFocus()
        self._base_recovery_values = self.recovery_values()
        self._controller.editor_saved(self.editor_key)
        self.status_label.setText("Saved and synchronized")
        return True

    def refresh_mapped(self, sections: tuple[str, ...]) -> None:
        if self._document_id is None and not self.save():
            return
        if self._document_id is not None:
            document = self._controller.refresh_soap(self._document_id, sections=sections)
            if document is not None:
                self._load(document, self._controller.context.generation)

    def refresh_am_charting(self) -> None:
        """Refresh only AM-owned Charting regions, preserving PM and recommendations."""
        self.refresh_mapped(
            (
                "physical_examination",
                "diagnostics",
                "treatment_changes",
                "instrumentation",
                "assessment",
            )
        )

    def synchronize(self) -> None:
        """Compatibility command: saving Markdown performs conservative reverse mapping."""
        self.save()

    def copy_to_clipboard(self) -> bool:
        """Flush the canonical document, copy it, and honor the minimize preference."""
        copied = self._controller.copy_soap(self._document_id, label=self.label)
        if copied and self._controller.minimize_after_copy():
            self.window().showMinimized()
        return copied

    def focus_next_placeholder(self) -> bool:
        """Select the next literal #INPUT# token, wrapping without changing text."""
        return self._move_placeholder(False)

    def focus_previous_placeholder(self) -> bool:
        """Select the previous literal token, wrapping without changing text."""
        return self._move_placeholder(True)

    def _move_placeholder(self, backwards: bool) -> bool:
        return move_template_placeholder(self.markdown, backwards, self)

    def _load(self, document: SOAPDocument | None, generation: int, *, force: bool = False) -> None:
        self._document_id = document.id if document is not None else None
        self._set_text(document.markdown_text if document is not None else "", force=force)
        self._loaded_generation = generation
        self._base_recovery_values = self.recovery_values()
        self.status_label.setText("Loaded" if document else f"New {self.label} document")
        self.emr_uploaded.blockSignals(True)
        self.emr_uploaded.setChecked(document.emr_uploaded if document is not None else False)
        self.emr_uploaded.blockSignals(False)
        self.emr_uploaded.setEnabled(document is not None)

    def _set_text(self, value: str, *, force: bool = False) -> None:
        self.markdown.blockSignals(True)
        set_plain_text_safely(self.markdown, value, force=force)
        self.markdown.blockSignals(False)

    def _mark_dirty(self) -> None:
        self.status_label.setText("Unsaved")
        document_id = self._document_id

        def save_draft(values: dict[str, str]) -> None:
            self._save_draft(document_id, values)

        self._controller.mark_editor_dirty(
            self.editor_key,
            self._save_pending,
            base_values=self._base_recovery_values,
            draft_values=self.recovery_values,
            save_draft=save_draft,
        )

    def _save_draft(
        self, document_id: UUID | None, values: dict[str, str]
    ) -> None:
        if self._controller.save_soap(
            document_id,
            markdown_text=values.get("markdown_text", ""),
            document_type=self.document_type,
        ) is None:
            raise RuntimeError("SOAP editor could not be saved.")

    def recovery_values(self) -> dict[str, str]:
        return {"markdown_text": self.markdown.toPlainText()}

    def apply_recovery(self, values: dict[str, str]) -> None:
        self._set_text(values.get("markdown_text", self.markdown.toPlainText()), force=True)
        self._mark_dirty()

    def _save_pending(self) -> None:
        if not self.save():
            raise RuntimeError("SOAP editor could not be saved.")

    def _set_emr_uploaded(self, uploaded: bool) -> None:
        if self._document_id is None:
            self.emr_uploaded.blockSignals(True)
            self.emr_uploaded.setChecked(False)
            self.emr_uploaded.blockSignals(False)
            return
        if self._controller.set_document_emr_uploaded(self._document_id, uploaded) is None:
            self.emr_uploaded.blockSignals(True)
            self.emr_uploaded.setChecked(not uploaded)
            self.emr_uploaded.blockSignals(False)
