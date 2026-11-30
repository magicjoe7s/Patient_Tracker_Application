"""Tab through literal input markers, including across a group of chart editors."""

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QTextDocument
from PySide6.QtWidgets import QPlainTextEdit


class InputNavigation(QObject):
    def __init__(self, editors: tuple[QPlainTextEdit, ...]) -> None:
        super().__init__(editors[0])
        self.editors = editors
        for editor in editors:
            editor.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(event, QKeyEvent) or event.type() != QEvent.Type.KeyPress:
            return False
        if watched not in self.editors:
            return False
        if event.key() not in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            return False
        if event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        ):
            return False
        backwards = event.key() == Qt.Key.Key_Backtab or bool(
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        )
        editors = [item for item in self.editors if item.isVisible() and not item.isReadOnly()]
        if watched not in editors:
            return False
        index = editors.index(watched)
        direction = -1 if backwards else 1
        for offset in range(len(editors) + 1):
            editor = editors[(index + direction * offset) % len(editors)]
            cursor = editor.textCursor()
            position = (
                (cursor.selectionStart() if backwards else cursor.selectionEnd())
                if offset == 0
                else (editor.document().characterCount() - 1 if backwards else 0)
            )
            flags = QTextDocument.FindFlag.FindCaseSensitively
            if backwards:
                flags |= QTextDocument.FindFlag.FindBackward
            found = editor.document().find("#INPUT#", position, flags)
            if not found.isNull():
                editor.setFocus()
                editor.setTextCursor(found)
                editor.ensureCursorVisible()
                event.accept()
                return True
        return False
