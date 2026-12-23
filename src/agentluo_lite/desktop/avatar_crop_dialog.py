"""可取消的方形头像裁剪对话框：EXIF 自动转置、拖动与缩放、实时预览。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from agentluo_lite.application.profile.avatar_crop import MAX_AVATAR_BYTES

MAX_AVATAR_PIXELS = 40_000_000


class AvatarImageError(ValueError):
    """头像源图片在打开裁剪前被安全拒绝。"""


def load_avatar_image(path: str) -> QImage:
    """在打开裁剪界面前做有界校验与 EXIF 自动转置解码。"""
    source = Path(str(path or ""))
    try:
        if not source.is_file():
            raise AvatarImageError("头像图片不存在")
        size = source.stat().st_size
    except OSError as exc:
        raise AvatarImageError("头像图片无法读取") from exc
    if size <= 0:
        raise AvatarImageError("头像图片为空")
    if size > MAX_AVATAR_BYTES:
        raise AvatarImageError("图片文件过大（超过 30MB），请选择较小的图片")
    reader = QImageReader(str(source))
    reader.setAutoTransform(True)
    if not reader.canRead():
        raise AvatarImageError("无法识别的图片文件（支持 PNG/JPG/WEBP/BMP/GIF）")
    header = reader.size()
    if not header.isValid() or header.width() <= 0 or header.height() <= 0:
        raise AvatarImageError("无法识别的图片尺寸")
    if header.width() * header.height() > MAX_AVATAR_PIXELS:
        raise AvatarImageError("图片尺寸过大，无法安全裁剪")
    image = reader.read()
    if image.isNull():
        detail = reader.errorString()
        raise AvatarImageError("无法读取图片" + (f"：{detail}" if detail else "，文件可能已损坏"))
    if image.width() <= 0 or image.height() <= 0:
        raise AvatarImageError("图片尺寸无效")
    if image.width() * image.height() > MAX_AVATAR_PIXELS:
        raise AvatarImageError("图片尺寸过大，无法安全裁剪")
    return image


class AvatarCropCanvas(QWidget):
    """显示 EXIF 转置后的源图；固定方形取景框，拖动图片或滚轮/滑块缩放。"""

    changed = Signal()
    MIN_ZOOM = 1.0
    MAX_ZOOM = 8.0
    FRAME_MARGIN = 16

    def __init__(self, image: QImage, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if image.isNull():
            raise AvatarImageError("图片无法读取")
        self._image = image
        self.setFixedSize(340, 340)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._frame = QRectF()
        self._zoom = 1.0
        self._scale = 1.0
        self._offset_x = 0.0
        self._offset_y = 0.0
        self._drag_origin: QPointF | None = None
        self._drag_start_offset = (0.0, 0.0)
        self._update_frame()
        self.reset_view()

    @property
    def image(self) -> QImage:
        return self._image

    def release_image(self) -> None:
        self._image = QImage()
        self._drag_origin = None
        self.update()

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def frame_rect(self) -> QRectF:
        return QRectF(self._frame)

    def _update_frame(self) -> None:
        side = float(max(32, min(self.width(), self.height()) - 2 * self.FRAME_MARGIN))
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        self._frame = QRectF(cx - side / 2.0, cy - side / 2.0, side, side)

    def _cover_scale(self) -> float:
        return max(self._frame.width() / self._image.width(), self._frame.height() / self._image.height())

    def _clamp_offset(self) -> None:
        scaled_w = self._image.width() * self._scale
        scaled_h = self._image.height() * self._scale
        min_x = self._frame.right() - scaled_w
        max_x = self._frame.left()
        min_y = self._frame.bottom() - scaled_h
        max_y = self._frame.top()
        self._offset_x = min(max(self._offset_x, min_x), max_x)
        self._offset_y = min(max(self._offset_y, min_y), max_y)

    def reset_view(self) -> None:
        self._zoom = self.MIN_ZOOM
        self._scale = self._cover_scale()
        self._offset_x = self._frame.center().x() - self._image.width() * self._scale / 2.0
        self._offset_y = self._frame.center().y() - self._image.height() * self._scale / 2.0
        self._clamp_offset()
        self.update()

    def set_zoom(self, zoom: float, *, emit: bool = True) -> None:
        target = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(zoom)))
        new_scale = self._cover_scale() * target
        center = self._frame.center()
        src_cx = (center.x() - self._offset_x) / self._scale
        src_cy = (center.y() - self._offset_y) / self._scale
        self._zoom = target
        self._scale = new_scale
        self._offset_x = center.x() - src_cx * new_scale
        self._offset_y = center.y() - src_cy * new_scale
        self._clamp_offset()
        self.update()
        if emit:
            self.changed.emit()

    def zoom_by(self, factor: float) -> None:
        self.set_zoom(self._zoom * float(factor))

    def pan_by(self, dx: float, dy: float) -> None:
        self._offset_x += float(dx)
        self._offset_y += float(dy)
        self._clamp_offset()
        self.update()
        self.changed.emit()

    def crop_spec(self) -> dict[str, int]:
        """当前取景框在 EXIF 转置后源图像素坐标中的方形裁剪（严格整数）。"""
        if self._scale <= 0:
            return {"x": 0, "y": 0, "size": 1}
        frame = self._frame
        width = int(self._image.width())
        height = int(self._image.height())
        max_size = max(1, min(width, height))
        size = int(round(frame.width() / self._scale))
        size = max(1, min(size, max_size))
        x = int(round((frame.left() - self._offset_x) / self._scale))
        y = int(round((frame.top() - self._offset_y) / self._scale))
        x = max(0, min(x, max(0, width - size)))
        y = max(0, min(y, max(0, height - size)))
        return {"x": x, "y": y, "size": size}

    def cropped_image(self) -> QImage:
        spec = self.crop_spec()
        rect = QRect(spec["x"], spec["y"], spec["size"], spec["size"])
        return self._image.copy(rect)

    # ------------------------------------------------------------------ 交互
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position()
            self._drag_start_offset = (self._offset_x, self._offset_y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_origin is not None:
            delta = event.position() - self._drag_origin
            self._offset_x = self._drag_start_offset[0] + delta.x()
            self._offset_y = self._drag_start_offset[1] + delta.y()
            self._clamp_offset()
            self.update()
            self.changed.emit()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_origin is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta:
            self.zoom_by(1.1 ** (delta / 120.0))
            event.accept()
            return
        super().wheelEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillRect(self.rect(), QColor("#1F3340"))
        target = QRectF(
            self._offset_x,
            self._offset_y,
            self._image.width() * self._scale,
            self._image.height() * self._scale,
        )
        painter.drawImage(target, self._image)
        shade = QPainterPath()
        shade.setFillRule(Qt.FillRule.OddEvenFill)
        shade.addRect(QRectF(self.rect()))
        shade.addRect(self._frame)
        painter.fillPath(shade, QColor(22, 13, 20, 150))
        pen = QPen(QColor("#66CCFF"))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self._frame.adjusted(1, 1, -1, -1))
        grid_pen = QPen(QColor(255, 255, 255, 70))
        grid_pen.setWidth(1)
        painter.setPen(grid_pen)
        for step in (1, 2):
            x = self._frame.left() + self._frame.width() * step / 3.0
            y = self._frame.top() + self._frame.height() * step / 3.0
            painter.drawLine(QPointF(x, self._frame.top()), QPointF(x, self._frame.bottom()))
            painter.drawLine(QPointF(self._frame.left(), y), QPointF(self._frame.right(), y))
        painter.end()


class AvatarCropDialog(QDialog):
    def __init__(self, image: QImage, source_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if image.isNull():
            raise AvatarImageError("图片无法读取")
        self.image = image
        self.source_path = str(source_path)
        self.crop: dict[str, int] | None = None
        self.setWindowTitle("裁剪头像")
        self.resize(640, 500)
        root = QVBoxLayout(self)
        hint = QLabel("拖动图片调整位置；滚轮或滑块缩放。只有方框内的方形区域会保存为头像，取消不会修改现有头像。")
        hint.setWordWrap(True)
        hint.setObjectName("hintLabel")
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(16)
        self.canvas = AvatarCropCanvas(image, self)
        body.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignTop)
        side = QVBoxLayout()
        preview_title = QLabel("方形预览")
        preview_title.setStyleSheet("font-weight: 600; color: #1F3340;")
        side.addWidget(preview_title)
        self.preview_label = QLabel("")
        self.preview_label.setFixedSize(112, 112)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setStyleSheet(
            "border: 1px solid #DBE7F0; border-radius: 16px; background: #F2F8FC; color: #526470;"
        )
        side.addWidget(self.preview_label)
        side.addSpacing(8)
        zoom_title = QLabel("缩放")
        zoom_title.setStyleSheet("font-weight: 600; color: #1F3340;")
        side.addWidget(zoom_title)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(100, 800)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(140)
        side.addWidget(self.zoom_slider)
        self.zoom_value = QLabel("100%")
        self.zoom_value.setObjectName("hintLabel")
        side.addWidget(self.zoom_value)
        self.reset_btn = QPushButton("重置")
        self.reset_btn.clicked.connect(self._reset_view)
        side.addWidget(self.reset_btn)
        side.addStretch(1)
        body.addLayout(side, 1)
        root.addLayout(body, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        self.confirm_btn = QPushButton("确认并保存头像")
        self.confirm_btn.setDefault(True)
        self.confirm_btn.clicked.connect(self._confirm)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.confirm_btn)
        root.addLayout(buttons)

        self.canvas.changed.connect(self._on_canvas_changed)
        self.zoom_slider.valueChanged.connect(self._on_slider_changed)
        self._sync_zoom_label()
        self._update_preview()

    def crop_spec(self) -> dict[str, int]:
        return self.canvas.crop_spec()

    def release_image(self) -> None:
        """释放裁剪期间的源图与预览引用。"""
        self.canvas.release_image()
        self.image = QImage()
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.clear()

    def _sync_zoom_label(self) -> None:
        self.zoom_value.setText(f"{int(round(self.canvas.zoom * 100))}%")

    def _on_canvas_changed(self) -> None:
        self._sync_zoom_label()
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(int(round(self.canvas.zoom * 100)))
        self.zoom_slider.blockSignals(False)
        self._update_preview()

    def _on_slider_changed(self, value: int) -> None:
        target = value / 100.0
        if abs(target - self.canvas.zoom) > 1e-6:
            self.canvas.set_zoom(target)
        self._sync_zoom_label()

    def _reset_view(self) -> None:
        self.canvas.reset_view()
        self.canvas.changed.emit()

    def _update_preview(self) -> None:
        spec = self.canvas.crop_spec()
        rect = QRect(spec["x"], spec["y"], spec["size"], spec["size"])
        cropped = self.image.copy(rect)
        if cropped.isNull():
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("无法预览")
            return
        pix = QPixmap.fromImage(cropped).scaled(
            104, 104, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self.preview_label.setPixmap(pix)
        self.preview_label.setText("")

    def _confirm(self) -> None:
        spec = self.crop_spec()
        width = self.image.width()
        height = self.image.height()
        if (
            spec["size"] <= 0
            or spec["x"] < 0
            or spec["y"] < 0
            or spec["x"] + spec["size"] > width
            or spec["y"] + spec["size"] > height
        ):
            self.preview_label.setText("裁剪范围无效")
            return
        self.crop = spec
        self.accept()
