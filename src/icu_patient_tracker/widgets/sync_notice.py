"""Non-blocking notice that a note save collided with other chart edits, with Undo."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from icu_patient_tracker.services.soap_sync import SOAPSyncReceipt
from icu_patient_tracker.ui.controller import PresentationController


class SyncNoticeBar(QWidget):
    """Show a note sync that collided with chart edits; Undo reverts only that.

    Routine note-to-chart updates stay silent. They can still be reverted with the
    "Undo Last Note Change" command.
    """

    def __init__(self, controller: PresentationController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._receipt: SOAPSyncReceipt | None = None
        self.setObjectName("soapSyncNotice")
        self.setAccessibleName("Note sync changes")
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.undo_button = QPushButton("Undo")
        self.undo_button.setToolTip(
            "Put the chart back the way it was before this note change. Typed text is kept."
        )
        self.dismiss_button = QPushButton("Dismiss")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.addWidget(self.message, 1)
        layout.addWidget(self.undo_button)
        layout.addWidget(self.dismiss_button)
        self.undo_button.clicked.connect(self._undo)
        self.dismiss_button.clicked.connect(self._dismiss)
        controller.soap_sync_applied.connect(self.show_receipt)
        controller.soap_sync_cleared.connect(self._clear)
        controller.context_changed.connect(lambda _context: self._hide_if_other_context())
        self.hide()

    @property
    def receipt(self) -> SOAPSyncReceipt | None:
        return self._receipt

    def show_receipt(self, receipt: object) -> None:
        if not isinstance(receipt, SOAPSyncReceipt):
            return
        if not receipt.conflicts:
            # The previous receipt is superseded and can no longer be undone.
            self._clear()
            return
        self._receipt = receipt
        self.message.setText(f"Note updated the chart: {receipt.summary}")
        self.undo_button.setEnabled(True)
        self._hide_if_other_context()
        if self._receipt is not None:
            self.show()

    def _hide_if_other_context(self) -> None:
        receipt = self._receipt
        context = self._controller.context
        if receipt is None:
            self.hide()
            return
        if (receipt.patient_id, receipt.day_id) != (context.patient_id, context.hospital_day_id):
            self.hide()
        elif not self.isVisible():
            self.show()

    def _undo(self) -> None:
        receipt = self._receipt
        if receipt is None:
            return
        self.undo_button.setEnabled(False)
        if not self._controller.undo_soap_sync(receipt):
            self.undo_button.setEnabled(True)

    def _dismiss(self) -> None:
        if self._receipt is not None:
            self._controller.dismiss_soap_sync(self._receipt)
        self._clear()

    def _clear(self) -> None:
        self._receipt = None
        self.hide()
