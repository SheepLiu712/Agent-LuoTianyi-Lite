from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QScrollArea,
    QWidget,
)


def scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(widget)
    widget.setAutoFillBackground(False)
    area.setFrameShape(QFrame.Shape.NoFrame)
    return area
