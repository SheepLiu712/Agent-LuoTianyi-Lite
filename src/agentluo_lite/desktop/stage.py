from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QLabel,
    QWidget,
)

from agentluo_lite.desktop.live2d import Live2DWidget


class StageWidget(QWidget):
    touched = Signal(str)

    def __init__(self, resources: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.live = Live2DWidget(resources, self)
        self.live.touched.connect(self.touched.emit)
        self.frames = [QPixmap(str(resources / "gui" / f"thinking_bubble{i}.png")) for i in range(1, 4)]
        self.frame = 0
        self.thinking = QLabel(self)
        self.thinking.hide()
        self.animation = QTimer(self, interval=500)
        self.animation.timeout.connect(self._next_frame)
        self.lyric = QLabel(self)
        self.lyric.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lyric.setWordWrap(True)
        self.lyric.setStyleSheet("background: rgba(31,51,64,175); color: white; border-radius: 12px; font-size: 16px;")
        self.lyric.hide()
        for label in (self.thinking, self.lyric):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.live.setGeometry(self.rect())
        self.lyric.setGeometry(18, self.height() - 82, self.width() - 36, 52)
        self._draw_frame()

    def _draw_frame(self) -> None:
        pix = self.frames[self.frame].scaledToWidth(max(1, self.width() // 4), Qt.TransformationMode.SmoothTransformation)
        self.thinking.setPixmap(pix)
        self.thinking.adjustSize()
        self.thinking.move(int((self.width() - pix.width()) * 0.94), int(self.height() * 0.15))

    def _next_frame(self) -> None:
        self.frame = (self.frame + 1) % len(self.frames)
        self._draw_frame()

    def set_thinking(self, visible: bool) -> None:
        self.thinking.setVisible(visible)
        if visible:
            self.animation.start()
        else:
            self.animation.stop()

    def show_lyric(self, text: str | None) -> None:
        if text is None:
            self.lyric.hide()
            return
        self.lyric.setText("♪ " + text)
        self.lyric.show()
        self.lyric.raise_()
