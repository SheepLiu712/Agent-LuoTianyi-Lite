from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from agentluo_lite.desktop.styles import (
    INPUT_STYLE,
    PRIMARY_BUTTON_STYLE,
)


class ChatInput(QPlainTextEdit):
    submitted = Signal()
    typing = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText("说点什么吧…（Enter 发送，Shift+Enter 换行）")
        self.setFixedHeight(120)
        self.setStyleSheet(INPUT_STYLE)
        self.textChanged.connect(self.typing.emit)
        self.send = QPushButton("发送", self)
        self.send.setFixedSize(80, 30)
        self.send.setStyleSheet(PRIMARY_BUTTON_STYLE + "QPushButton { padding: 0; }")
        self.send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send.clicked.connect(self.submitted)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.send.move(self.width() - 90, self.height() - 40)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)
