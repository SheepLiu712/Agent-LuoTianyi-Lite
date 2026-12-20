"""界面小部件：消息气泡、可点击图片、归档路径选择与记忆列表。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

log = logging.getLogger(__name__)


def ui_time(view: dict[str, Any]) -> str:
    raw = str(view.get("local_time") or view.get("created_at") or "")
    if "T" in raw:
        raw = raw.split("T", 1)[1]
    return raw[:5]


class ClickableImage(QLabel):
    clicked = Signal(str)

    def __init__(self, path: str, pixmap: QPixmap, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.path = path
        self.setPixmap(pixmap)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击查看原图")
        self.setStyleSheet("border: 1px solid #e6d3dd; border-radius: 8px; padding: 2px; background: #ffffff;")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.path)
        super().mousePressEvent(event)


class ImagePreviewDialog(QDialog):
    def __init__(self, path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("查看原图")
        self.resize(900, 680)
        layout = QVBoxLayout(self)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = QPixmap(path)
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if pix.isNull():
            label.setText("无法显示这张图片")
        else:
            screen = self.screen()
            max_w = int(screen.availableGeometry().width() * 0.82) if screen else 1100
            max_h = int(screen.availableGeometry().height() * 0.78) if screen else 760
            if pix.width() > max_w or pix.height() > max_h:
                pix = pix.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            label.setPixmap(pix)
        scroll.setWidget(label)
        layout.addWidget(scroll, 1)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)


class AvatarBadge(QLabel):
    def __init__(self, text: str, *, background: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._text = text
        self._background = background
        self.setFixedSize(34, 34)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            f"background: {background}; color: #ffffff; border-radius: 17px; font-weight: 600; font-size: 13px;"
        )

    def set_image(self, path: str) -> None:
        pix = QPixmap(path) if path else QPixmap()
        if pix.isNull():
            self.setPixmap(QPixmap())
            self.setText(self._text)
            return
        pix = pix.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(pix)
        self.setStyleSheet(f"border-radius: 17px; background: {self._background};")
        self.setMask(pix.mask())


class MessageBubble(QWidget):
    image_clicked = Signal(str)
    voice_play = Signal(str, str)

    def __init__(self, view: dict[str, Any], *, user_avatar: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.message_id = str(view.get("id") or "")
        self.role = str(view.get("role") or "assistant")
        self._user_avatar = user_avatar
        self._outer = QHBoxLayout(self)
        self._outer.setContentsMargins(6, 4, 6, 4)
        self._outer.setSpacing(8)
        self._avatar = AvatarBadge("依" if self.role != "user" else "你", background="#f4a6c8" if self.role != "user" else "#8bbfe8")
        self._bubble = QFrame()
        self._bubble.setObjectName("bubble")
        self._bubble.setMaximumWidth(600)
        self._bubble.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self._body = QVBoxLayout(self._bubble)
        self._body.setContentsMargins(12, 8, 12, 8)
        self._body.setSpacing(4)
        self._header = QLabel()
        self._header.setStyleSheet("color: #a28395; font-size: 11px;")
        self._text = QLabel()
        self._text.setWordWrap(True)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._text.setStyleSheet("color: #413442; font-size: 14px;")
        self._image_holder = QHBoxLayout()
        self._badges = QLabel()
        self._badges.setWordWrap(True)
        self._badges.setStyleSheet("color: #b06586; font-size: 11px;")
        self._extra = QHBoxLayout()
        if self.role == "user":
            self._bubble.setStyleSheet(
                "#bubble { background: #eaf5ff; border: 1px solid #c4e0f7; border-radius: 12px; }"
            )
            self._outer.addStretch(1)
            self._outer.addWidget(self._bubble)
            self._outer.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignTop)
        else:
            self._bubble.setStyleSheet(
                "#bubble { background: #fff9fc; border: 1px solid #f1d2e1; border-radius: 12px; }"
            )
            self._outer.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignTop)
            self._outer.addWidget(self._bubble)
            self._outer.addStretch(1)
        self.update_view(view)

    def set_user_avatar(self, path: str) -> None:
        self._user_avatar = path
        if self.role == "user":
            self._avatar.set_image(path)

    def _clear(self) -> None:
        while self._body.count():
            item = self._body.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                MessageBubble._clear_layout(item.layout())

    def update_view(self, view: dict[str, Any]) -> None:
        self._clear()
        role = str(view.get("role") or self.role)
        name = "洛天依" if role != "user" else "你"
        header = f"{name} · {ui_time(view)}"
        if view.get("read_only"):
            header += " · 旧记录"
        header_label = QLabel(header)
        header_label.setStyleSheet("color: #a28395; font-size: 11px;")
        self._body.addWidget(header_label)
        kind = str(view.get("kind") or "text")
        content = str(view.get("content") or "")
        meta = view.get("meta") if isinstance(view.get("meta"), dict) else {}
        media = view.get("media") if isinstance(view.get("media"), dict) else None
        if kind == "image":
            self._add_media_image(media, content)
        elif kind == "voice" or (media and media.get("kind") == "audio" and kind != "sing"):
            self._add_voice(content, media)
        else:
            text_label = QLabel(content)
            text_label.setWordWrap(True)
            text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            text_label.setStyleSheet("color: #413442; font-size: 14px;")
            self._body.addWidget(text_label)
            if media and media.get("kind") == "image":
                self._add_media_image(media, "")
        badge_parts: list[str] = []
        if meta.get("no_reply"):
            badge_parts.append("本批没有可回复的内容（未生成回复）")
        if meta.get("unanswered"):
            badge_parts.append("未获答复（已中断）")
        if kind == "image":
            if meta.get("image_status") == "failed":
                badge_parts.append("图片未能识别" + (f"：{meta.get('image_error')}" if meta.get("image_error") else ""))
            elif meta.get("image_status") == "pending":
                badge_parts.append("图片识别中…")
        if view.get("read_only"):
            badge_parts.append("只读旧记录")
        if badge_parts:
            badges = QLabel(" · ".join(badge_parts))
            badges.setWordWrap(True)
            badges.setStyleSheet("color: #b06586; font-size: 11px;")
            self._body.addWidget(badges)

    def _add_media_image(self, media: dict[str, Any] | None, fallback_text: str) -> None:
        if not media or not media.get("available"):
            label = QLabel("[图片原件缺失，无法预览]")
            label.setStyleSheet("color: #9a8794; font-size: 13px;")
            self._body.addWidget(label)
            return
        path = str(media.get("path") or "")
        pix = QPixmap(path)
        if pix.isNull():
            label = QLabel("[图片]（当前无法预览）")
            label.setStyleSheet("color: #9a8794; font-size: 13px;")
            self._body.addWidget(label)
            return
        pix = pix.scaled(260, 200, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        img = ClickableImage(path, pix)
        img.clicked.connect(self.image_clicked.emit)
        row = QHBoxLayout()
        row.addWidget(img)
        row.addStretch(1)
        self._body.addLayout(row)

    def _add_voice(self, content: str, media: dict[str, Any] | None) -> None:
        label = QLabel(content or "[语音消息]")
        label.setWordWrap(True)
        label.setStyleSheet("color: #413442; font-size: 14px;")
        self._body.addWidget(label)
        if media and media.get("available") and media.get("path"):
            button = QPushButton("▶ 回放语音")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(28)
            button.clicked.connect(lambda _=False, p=str(media["path"]): self.voice_play.emit(p, str(media.get("id") or "")))
            row = QHBoxLayout()
            row.addWidget(button)
            row.addStretch(1)
            self._body.addLayout(row)
        else:
            missing = QLabel("语音原件缺失，无法回放")
            missing.setStyleSheet("color: #9a8794; font-size: 12px;")
            self._body.addWidget(missing)


class HistoryList(QScrollArea):
    load_older = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("historyScroll")
        self._container = QWidget()
        self._container.setObjectName("historyContainer")
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(10, 8, 10, 8)
        self._layout.setSpacing(4)
        self._older_btn = QPushButton("加载更早消息")
        self._older_btn.clicked.connect(self.load_older.emit)
        self._older_btn.setVisible(False)
        self._layout.addWidget(self._older_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        self._layout.addStretch(1)
        self.setWidget(self._container)
        self._widgets: dict[str, MessageBubble] = {}
        self._views: dict[str, dict[str, Any]] = {}
        self._user_avatar = ""
        self._stick_bottom = True

    def set_user_avatar(self, path: str) -> None:
        self._user_avatar = path
        for bubble in self._widgets.values():
            bubble.set_user_avatar(path)

    def _remove_bubble(self, bubble: MessageBubble) -> None:
        self._layout.removeWidget(bubble)
        bubble.setParent(None)
        bubble.deleteLater()

    def reset(self, views: list[dict[str, Any]], *, has_more: bool) -> None:
        for bubble in list(self._widgets.values()):
            self._remove_bubble(bubble)
        self._widgets.clear()
        self._views.clear()
        self._older_btn.setVisible(bool(has_more))
        for view in views:
            mid = str(view.get("id") or "")
            bubble = self._insert(view)
            if mid:
                self._widgets[mid] = bubble
                self._views[mid] = dict(view)
        self._scroll_to_bottom()

    def _insert(self, view: dict[str, Any]) -> MessageBubble:
        bubble = MessageBubble(view, user_avatar=self._user_avatar)
        bubble.image_clicked.connect(self._open_image)
        bubble.voice_play.connect(self.voice_requested)
        self._layout.insertWidget(self._layout.count() - 1, bubble)
        return bubble

    def upsert(self, view: dict[str, Any], *, scroll: bool = True) -> None:
        mid = str(view.get("id") or "")
        if not mid:
            return
        if mid in self._widgets:
            self._widgets[mid].update_view(view)
        else:
            self._widgets[mid] = self._insert(view)
        self._views[mid] = dict(view)
        if scroll:
            self._scroll_to_bottom()

    def view_of(self, message_id: Any) -> dict[str, Any] | None:
        return self._views.get(str(message_id or ""))

    def _open_image(self, path: str) -> None:
        ImagePreviewDialog(path, self.window()).exec()

    def voice_requested(self, path: str, media_id: str) -> None:
        handler = getattr(self.window(), "play_local_voice", None)
        if callable(handler):
            handler(path, media_id)

    def _scroll_to_bottom(self) -> None:
        bar = self.verticalScrollBar()
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))


class ArchiveChooseDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, *, allow_dir: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(620, 150)
        self.path = ""
        layout = QVBoxLayout(self)
        hint = QLabel("请选择归档文件" + ("（ZIP）或已解压的同结构目录" if allow_dir else "（ZIP）") + "：")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("归档路径…")
        row.addWidget(self.edit, 1)
        zip_btn = QPushButton("选择 ZIP…")
        zip_btn.clicked.connect(self._browse_zip)
        row.addWidget(zip_btn)
        if allow_dir:
            dir_btn = QPushButton("选择目录…")
            dir_btn.clicked.connect(self._browse_dir)
            row.addWidget(dir_btn)
        layout.addLayout(row)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton("确定")
        ok.setDefault(True)
        ok.clicked.connect(self._accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def _browse_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 ZIP 归档", "", "ZIP 归档 (*.zip);;所有文件 (*)")
        if path:
            self.edit.setText(path)

    def _browse_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择归档目录")
        if path:
            self.edit.setText(path)

    def _accept(self) -> None:
        value = self.edit.text().strip()
        if not value:
            QMessageBox.information(self, "提示", "请先选择归档路径。")
            return
        if not Path(value).exists():
            QMessageBox.warning(self, "路径不存在", "所选的归档文件或目录不存在。")
            return
        self.path = value
        self.accept()


class MemoryListDialog(QDialog):
    def __init__(self, parent: QWidget, *, call: Callable[..., None]) -> None:
        super().__init__(parent)
        self._call = call
        self.setWindowTitle("长期记忆列表")
        self.resize(760, 560)
        layout = QVBoxLayout(self)
        self.info = QLabel("正在读取…")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.list = QListWidget()
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.reload)
        delete = QPushButton("删除选中记忆")
        delete.clicked.connect(self._delete)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        row.addWidget(refresh)
        row.addWidget(delete)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)
        self._items: list[dict[str, Any]] = []
        self.reload()

    def reload(self) -> None:
        self._call("memory_list", (), {}, self._on_loaded)

    def _on_loaded(self, payload: dict[str, Any] | None) -> None:
        if not payload or not payload.get("ok"):
            self.info.setText("读取失败：" + str((payload or {}).get("error") or ""))
            return
        value = payload.get("value") or {}
        self._items = list(value.get("items") or [])
        self.list.clear()
        for item in self._items:
            kind = item.get("kind") or ""
            local = item.get("local_time") or ""
            text = str(item.get("content") or "")
            snippet = text if len(text) <= 70 else text[:70] + "…"
            entry = QListWidgetItem(f"[{kind}] {local}  {snippet}")
            entry.setData(Qt.ItemDataRole.UserRole, item.get("id"))
            entry.setToolTip(text[:500])
            self.list.addItem(entry)
        status = value.get("status") or {}
        self.info.setText(
            f"共 {len(self._items)} 条记忆正本；索引状态：{status.get('state', '')}。"
            "删除会同时清理正本和已建立的向量索引。"
        )

    def _delete(self) -> None:
        current = self.list.currentItem()
        if current is None:
            QMessageBox.information(self, "提示", "请先选中一条记忆。")
            return
        mid = current.data(Qt.ItemDataRole.UserRole)
        if not mid:
            return
        answer = QMessageBox.question(self, "删除记忆", "确定删除选中的记忆吗？该操作会从正本和索引中移除。")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._call("delete_memory", (mid,), {}, self._on_deleted)

    def _on_deleted(self, payload: dict[str, Any] | None) -> None:
        if payload and payload.get("ok"):
            self.reload()
        else:
            QMessageBox.warning(self, "删除失败", str((payload or {}).get("error") or ""))
