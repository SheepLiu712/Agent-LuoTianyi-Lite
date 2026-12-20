"""主窗口：Live2D 舞台、历史消息、输入、系统托盘，以及设置/动态/归档流程。"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from .audio import AudioController
from .engine import EngineThread
from .live2d import Live2DWidget
from .settings_dialog import SettingsDialog
from .widgets import ArchiveChooseDialog, HistoryList, ImagePreviewDialog

log = logging.getLogger(__name__)

REPLY_STATUS = {
    "pending": "等待天依回应",
    "replied": "天依已回复",
    "ignored": "天依选择不回应",
    "failed": "回应处理失败",
    "not_applicable": "无需回应",
}
MOMENT_STATUS = {
    "pending": "等待写入记忆",
    "written": "已写入记忆",
    "failed": "记忆写入失败",
    "not_applicable": "不写入记忆",
}
COUNT_LABELS = {
    "conversations": "旧消息", "media": "媒体记录", "dynamic_posts": "旧动态", "dynamic_comments": "旧评论",
    "memories": "记忆内容", "memory_objects": "记忆对象", "call_sessions": "通话记录", "chat_rounds": "旧轮次",
    "contexts": "上下文摘要", "files": "备份文件",
}


class StageWidget(QWidget):
    touched = Signal(str)

    def __init__(self, resources: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.live = Live2DWidget(resources, self)
        self.live.touched.connect(self.touched.emit)
        self.title = QLabel("洛天依 · 星海轻歌", self)
        self.title.setStyleSheet(
            "background: rgba(255,255,255,190); color: #8b4f72; padding: 5px 12px; border-radius: 12px; font-weight: 600;"
        )
        self.thinking = QLabel("♪ 天依正在思考…", self)
        self.thinking.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thinking.setStyleSheet(
            "background: rgba(255,255,255,225); color: #9a5c7f; border: 1px solid #f0c9dc; border-radius: 16px; padding: 8px 16px; font-size: 13px;"
        )
        self.thinking.hide()
        self.speech = QLabel("", self)
        self.speech.setWordWrap(True)
        self.speech.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.speech.setStyleSheet(
            "background: rgba(255,255,255,225); color: #463745; border: 1px solid #f2d0e0; border-radius: 14px; padding: 10px 14px; font-size: 14px;"
        )
        self.speech.hide()
        self.lyric = QLabel("", self)
        self.lyric.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lyric.setWordWrap(True)
        self.lyric.setStyleSheet(
            "background: rgba(74,48,72,175); color: #ffffff; border-radius: 14px; padding: 8px 14px; font-size: 16px; font-weight: 600;"
        )
        self.lyric.hide()
        for label in (self.title, self.thinking, self.speech, self.lyric):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w, h = self.width(), self.height()
        self.live.setGeometry(0, 0, w, h)
        self.title.adjustSize()
        self.title.move(16, 14)
        self.thinking.setFixedWidth(min(260, max(180, w - 160)))
        self.thinking.adjustSize()
        self.thinking.move(max(10, (w - self.thinking.width()) // 2), 58)
        self.speech.setGeometry(18, max(150, h - 150), max(120, w - 36), 92)
        self.lyric.setGeometry(18, max(120, h - 208), max(120, w - 36), 50)
        for label in (self.title, self.thinking, self.speech, self.lyric):
            label.raise_()

    def set_thinking(self, visible: bool) -> None:
        self.thinking.setVisible(visible)
        if visible:
            self.thinking.raise_()

    def show_speech(self, text: str) -> None:
        clean = " ".join(str(text or "").split())
        if not clean:
            self.speech.hide()
            return
        if len(clean) > 110:
            clean = clean[:110] + "…"
        self.speech.setText("「" + clean + "」")
        self.speech.show()
        self.speech.raise_()

    def show_lyric(self, text: str | None) -> None:
        if text is None:
            self.lyric.hide()
            return
        self.lyric.setText("♪ " + text)
        self.lyric.show()
        self.lyric.raise_()


class ChatInput(QPlainTextEdit):
    submitted = Signal()
    typing = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText("说点什么吧…（Enter 发送，Shift+Enter 换行）")
        self.setMinimumHeight(46)
        self.setMaximumHeight(110)
        self.textChanged.connect(self.typing.emit)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class MomentsDialog(QDialog):
    def __init__(self, host: "MainWindow") -> None:
        super().__init__(host)
        self.host = host
        self.setWindowTitle("动态与私密日记")
        self.resize(900, 620)
        self._posts: list[dict[str, Any]] = []
        self._current_post_id: str | None = None
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.new_post = QLineEdit()
        self.new_post.setPlaceholderText("发一条新动态…（天依可能会在之后回应或选择不回应）")
        self.new_post.returnPressed.connect(self._publish_post)
        post_btn = QPushButton("发布动态")
        post_btn.clicked.connect(self._publish_post)
        top.addWidget(self.new_post, 1)
        top.addWidget(post_btn)
        root.addLayout(top)
        self.unread_label = QLabel("")
        self.unread_label.setObjectName("hintLabel")
        root.addWidget(self.unread_label)
        body = QHBoxLayout()
        self.post_list = QListWidget()
        self.post_list.setFixedWidth(250)
        self.post_list.currentRowChanged.connect(self._on_select)
        body.addWidget(self.post_list)
        right = QVBoxLayout()
        self.detail_title = QLabel("选择一条动态查看详情")
        self.detail_title.setStyleSheet("font-weight: 600; color: #7a4d68;")
        self.detail_title.setWordWrap(True)
        right.addWidget(self.detail_title)
        self.detail_meta = QLabel("")
        self.detail_meta.setObjectName("hintLabel")
        self.detail_meta.setWordWrap(True)
        right.addWidget(self.detail_meta)
        self.detail_content = QLabel("")
        self.detail_content.setWordWrap(True)
        self.detail_content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_content.setStyleSheet("background: #fff9fc; border: 1px solid #f1d2e1; border-radius: 10px; padding: 12px; color: #413442;")
        self.detail_content.setMinimumHeight(90)
        right.addWidget(self.detail_content)
        self.detail_images = QHBoxLayout()
        right.addLayout(self.detail_images)
        comments_label = QLabel("评论")
        comments_label.setStyleSheet("font-weight: 600; color: #7a4d68;")
        right.addWidget(comments_label)
        self.comment_list = QListWidget()
        right.addWidget(self.comment_list, 1)
        self.comment_input = QLineEdit()
        self.comment_input.setPlaceholderText("写下你的评论…")
        self.comment_input.returnPressed.connect(self._publish_comment)
        self.comment_btn = QPushButton("发表评论")
        self.comment_btn.clicked.connect(self._publish_comment)
        crow = QHBoxLayout()
        crow.addWidget(self.comment_input, 1)
        crow.addWidget(self.comment_btn)
        right.addLayout(crow)
        body.addLayout(right, 1)
        root.addLayout(body, 1)
        close = QPushButton("关闭")
        close.clicked.connect(self.hide)
        root.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self.host._ready:
            return
        # 列表实际可见后更新已读位置
        self.host.call("mark_read", (), {}, lambda payload: self.host.refresh_moments_badge(payload))
        self.reload()

    def reload(self) -> None:
        def got(payload):
            if not payload or not payload.get("ok"):
                self.host.set_status("读取动态失败：" + str((payload or {}).get("error") or ""))
                return
            value = payload.get("value") or {}
            self._posts = list(value.get("posts") or [])
            self.unread_label.setText(
                f"未读提示：{value.get('unread', 0)} 条天依的新回应" if value.get("unread") else "没有未读提示。旧动态为只读，不会被重新回复。"
            )
            kept = self._current_post_id
            self.post_list.blockSignals(True)
            self.post_list.clear()
            selected = 0
            for index, post in enumerate(self._posts):
                label = "[私密日记] " if post.get("source_type") == "diary" else ""
                snippet = " ".join(str(post.get("content") or "").split())
                if len(snippet) > 28:
                    snippet = snippet[:28] + "…"
                item = QListWidgetItem(f"{label}{snippet}\n评论 {post.get('comment_count', 0)} · {self._short_time(post.get('created_at'))}")
                item.setData(Qt.ItemDataRole.UserRole, post.get("id"))
                self.post_list.addItem(item)
                if post.get("id") == kept:
                    selected = index
            self.post_list.blockSignals(False)
            if self._posts:
                self.post_list.setCurrentRow(min(selected, len(self._posts) - 1))
                self._load_detail(self._posts[min(selected, len(self._posts) - 1)].get("id"))
            else:
                self._current_post_id = None
                self.detail_title.setText("还没有动态")
                self.detail_meta.setText("发一条新动态试试；也可在设置中导入旧动态（旧动态只读且已读）。")
                self.detail_content.setText("")
                while self.detail_images.count():
                    item = self.detail_images.takeAt(0)
                    if item.widget() is not None:
                        item.widget().deleteLater()
                self.comment_list.clear()
                self.comment_input.setEnabled(False)
                self.comment_btn.setEnabled(False)

        self.host.call("moments_list", (50,), {}, got)

    @staticmethod
    def _short_time(value: Any) -> str:
        raw = str(value or "")
        try:
            from datetime import datetime, timedelta, timezone

            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return raw[:16]

    def _on_select(self, row: int) -> None:
        if 0 <= row < len(self._posts):
            self._load_detail(self._posts[row].get("id"))

    def _load_detail(self, post_id: Any) -> None:
        if not post_id:
            return
        self._current_post_id = str(post_id)

        def got(payload):
            if not payload or not payload.get("ok"):
                self.host.set_status("读取动态详情失败：" + str((payload or {}).get("error") or ""))
                return
            post = payload.get("value") or {}
            author = "洛天依" if post.get("author_type") == "agent" else "你"
            if post.get("source_type") == "diary":
                title = "私密日记 · 仅自己可读 · 不可评论"
            else:
                title = f"{author} 的动态" + (" · 旧记录（只读）" if post.get("read_only") else "")
            self.detail_title.setText(title)
            meta_parts = [f"发布：{post.get('created_at', '')}"]
            if post.get("read_only"):
                meta_parts.append("旧动态：已读、不会重新触发回复或记忆写入")
            elif post.get("author_type") == "user":
                meta_parts.append("回应状态：" + REPLY_STATUS.get(str(post.get("reply_status")), str(post.get("reply_status"))))
                meta_parts.append("记忆状态：" + MOMENT_STATUS.get(str(post.get("memory_status")), str(post.get("memory_status"))))
                if post.get("reply_error"):
                    meta_parts.append("失败原因：" + str(post.get("reply_error"))[:120])
            self.detail_meta.setText(" · ".join(meta_parts))
            self.detail_content.setText(str(post.get("content") or ""))
            while self.detail_images.count():
                item = self.detail_images.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            for index, media_id in enumerate(post.get("image_refs") or [], start=1):
                btn = QPushButton(f"查看动态图片 {index}")
                btn.clicked.connect(lambda _=False, mid=str(media_id): self._open_moment_image(mid))
                self.detail_images.addWidget(btn)
            if post.get("image_refs"):
                self.detail_images.addStretch(1)
            self.comment_list.clear()
            for comment in post.get("comments") or []:
                c_author = "洛天依" if comment.get("author_type") == "agent" else "你"
                extra = ""
                if comment.get("read_only"):
                    extra = "（旧评论·只读）"
                elif comment.get("author_type") == "user" and not post.get("read_only"):
                    extra = f"（回应：{REPLY_STATUS.get(str(comment.get('reply_status')), comment.get('reply_status'))}）"
                ind = "    ↳ " if comment.get("parent_comment_id") else ""
                text = f"{ind}{c_author}{extra}：{comment.get('content', '')}"
                item = QListWidgetItem(text)
                item.setToolTip(str(comment.get("content") or ""))
                self.comment_list.addItem(item)
            can_comment = bool(post.get("allow_comment")) and str(post.get("source_type")) != "diary" and post.get("status") == "published"
            self.comment_input.setEnabled(can_comment)
            self.comment_btn.setEnabled(can_comment)
            self.comment_input.setPlaceholderText("写下你的评论…" if can_comment else "这条动态不可评论")
            self.host.call("moment_detail", (self._current_post_id,), {}, lambda _p: None)

        self.host.call("moment_detail", (self._current_post_id,), {}, got)

    def _open_moment_image(self, media_id: str) -> None:
        def got(payload: dict[str, Any]) -> None:
            if payload and payload.get("ok"):
                record = payload.get("value") or {}
                if record.get("available") and record.get("path"):
                    ImagePreviewDialog(str(record["path"]), self).exec()
                else:
                    QMessageBox.information(self, "图片不可用", "这张动态图片的原件缺失，无法预览。")
            else:
                QMessageBox.warning(self, "读取图片失败", str((payload or {}).get("error") or ""))

        self.host.call("media_view", (media_id,), {}, got)

    def _publish_post(self) -> None:
        text = self.new_post.text().strip()
        if not text:
            return

        def done(payload):
            if payload and payload.get("ok"):
                self.new_post.clear()
                self.reload()
            else:
                QMessageBox.warning(self, "发布失败", str((payload or {}).get("error") or ""))

        self.host.call("publish_post", (text,), {}, done)

    def _publish_comment(self) -> None:
        if not self._current_post_id:
            return
        text = self.comment_input.text().strip()
        if not text:
            return
        post_id = self._current_post_id

        def done(payload):
            if payload and payload.get("ok"):
                self.comment_input.clear()
                self.reload()
            else:
                QMessageBox.warning(self, "评论失败", str((payload or {}).get("error") or ""))

        self.host.call("comment", (post_id, text), {}, done)


class FirstRunDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.choice = "blank"
        self.setWindowTitle("欢迎使用 AgentluoChat Lite")
        self.resize(560, 330)
        layout = QVBoxLayout(self)
        title = QLabel("欢迎回来～")
        title.setStyleSheet("font-size: 22px; font-weight: 600; color: #8b4f72;")
        layout.addWidget(title)
        info = QLabel(
            "这是一份独立、单人的本地桌面程序。你可以先直接空白起步（之后在设置里填模型密钥），"
            "也可以导入原项目的 v2 完整归档，或恢复之前创建的 Lite 整档备份。\n\n"
            "你的聊天、图片、记忆和设置都只保存在本安装目录的 data 文件夹中；程序不会开启本地端口，也不含录音或登录功能。"
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        buttons = QVBoxLayout()
        for text, choice in (
            ("空白起步（直接进入）", "blank"),
            ("导入原项目完整包（v2 / all）", "import"),
            ("恢复 Lite 整档备份", "restore"),
        ):
            btn = QPushButton(text)
            btn.clicked.connect(lambda _=False, c=choice: self._choose(c))
            buttons.addWidget(btn)
        layout.addLayout(buttons)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()


class MainWindow(QMainWindow):
    def __init__(
        self,
        engine: EngineThread,
        root: Path,
        resources: Path,
        *,
        ui_state_path: Path | None = None,
        smoke_mode: bool = False,
    ) -> None:
        super().__init__()
        self.engine = engine
        self.root = Path(root)
        self.resources = Path(resources)
        self.smoke_mode = smoke_mode
        self.ui_state = QSettings(str(ui_state_path or (self.root / "data" / "ui_state.ini")), QSettings.Format.IniFormat)
        self.boot: dict[str, Any] = {}
        self.models: dict[str, Any] = {}
        self.avatar: dict[str, Any] = {}
        self.memory_state: dict[str, Any] = {}
        self.settings_dialog: SettingsDialog | None = None
        self.moments_dialog: MomentsDialog | None = None
        self._callbacks: dict[str, Callable[[dict[str, Any]], None]] = {}
        self._op_seq = 0
        self._quitting = False
        self._force_quit = False
        self._first_run_shown = False
        self._ready = False
        self._pending_after_ready: list[Callable[[], None]] = []
        self._history_limit = 60
        self.current_play_event: dict[str, Any] | None = None
        self._lyric_text = ""
        self._tray_hint_shown = bool(self.ui_state.value("tray_hint_shown", False, type=bool))
        self.audio = AudioController(self)
        self.audio.finished.connect(self._on_audio_finished)
        self.audio.progress.connect(self._on_audio_progress)
        self.events_count = 0
        self._build_ui()
        self._build_tray()
        self._connect_engine()
        self._mouth_timer = QTimer(self)
        self._mouth_timer.setInterval(80)
        self._mouth_timer.timeout.connect(self._tick_playback)
        self._mouth_timer.start()
        self._speech_timer = QTimer(self)
        self._speech_timer.setSingleShot(True)
        self._speech_timer.timeout.connect(self.stage.speech.hide)

    # ================================================================== 界面
    def _icon(self, name: str) -> QIcon:
        for candidate in (self.resources / "gui" / name, self.resources / "gui" / "icon.ico"):
            if candidate.is_file():
                icon = QIcon(str(candidate))
                if not icon.isNull():
                    return icon
        pix = QPixmap(64, 64)
        pix.fill(QColor("#f4a6c8"))
        painter = QPainter(pix)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "依")
        painter.end()
        return QIcon(pix)

    def _build_ui(self) -> None:
        self.setWindowTitle("洛天依 · AgentluoChat Lite")
        self.resize(1180, 760)
        self.setMinimumSize(960, 640)
        self.setWindowIcon(self._icon("icon.ico"))
        self.setStyleSheet(
            """
            QMainWindow, QDialog { background: #fbf4f7; }
            QWidget { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif; color: #4a3b48; }
            QPushButton { background: #fff8fc; border: 1px solid #ecc4d8; border-radius: 9px; padding: 6px 12px; color: #7a4562; }
            QPushButton:hover { background: #ffeef6; border-color: #e6a9c6; }
            QPushButton:pressed { background: #f7d9e8; }
            QPushButton:disabled { color: #bba8b4; background: #f6eef2; border-color: #eadbe2; }
            QLineEdit, QPlainTextEdit, QComboBox, QSpinBox { background: #ffffff; border: 1px solid #e6cddb; border-radius: 8px; padding: 6px; selection-background-color: #f4b6d3; }
            QPlainTextEdit:focus, QLineEdit:focus { border: 1px solid #e59ac0; }
            QGroupBox { font-weight: 600; color: #824f6e; border: 1px solid #efd2e1; border-radius: 10px; margin-top: 12px; padding-top: 10px; background: #fffafd; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
            QTabWidget::pane { border: 1px solid #efd2e1; border-radius: 8px; background: #fffafd; }
            QTabBar::tab { background: #f8e8f0; color: #7a4d68; padding: 8px 14px; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 3px; }
            QTabBar::tab:selected { background: #ffffff; color: #9a4a76; font-weight: 600; }
            QScrollArea { background: transparent; }
            #historyContainer { background: #fdf7fa; }
            #historyScroll { border: 1px solid #f0d9e5; border-radius: 12px; background: #fdf7fa; }
            #hintLabel { color: #9b7f90; font-size: 12px; }
            #helpLabel { color: #5d4a58; font-size: 13px; line-height: 150%; }
            #statusLabel { color: #8f6f82; padding: 4px 10px; font-size: 12px; }
            """
        )
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QHBoxLayout()
        body.setContentsMargins(10, 10, 10, 6)
        body.setSpacing(10)
        self.stage = StageWidget(self.resources)
        self.stage.touched.connect(self._on_touch)
        body.addWidget(self.stage, 5)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        header = QHBoxLayout()
        title = QLabel("历史消息")
        title.setStyleSheet("font-size: 16px; font-weight: 600; color: #8b4f72;")
        header.addWidget(title)
        header.addStretch(1)
        self.moments_btn = QPushButton("动态")
        self.moments_btn.setToolTip("动态与私密日记（未读时有提示）")
        self.moments_btn.clicked.connect(self.open_moments)
        self.settings_btn = QPushButton("设置")
        self.settings_btn.clicked.connect(self.open_settings)
        header.addWidget(self.moments_btn)
        header.addWidget(self.settings_btn)
        right_layout.addLayout(header)

        self.history = HistoryList()
        self.history.load_older.connect(self.load_older)
        right_layout.addWidget(self.history, 1)

        input_frame = QFrame()
        input_frame.setStyleSheet("QFrame { background: #fff9fc; border: 1px solid #f0d5e3; border-radius: 14px; }")
        input_row = QHBoxLayout(input_frame)
        input_row.setContentsMargins(8, 8, 8, 8)
        input_row.setSpacing(6)
        self.image_btn = QPushButton("图片")
        self.image_btn.setToolTip("选择图片并立即发送；识图使用压缩副本，原图保留在本地")
        self.image_btn.clicked.connect(self.choose_image)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setToolTip("停止本轮声音；余下文字继续显示，不补播")
        self.stop_btn.clicked.connect(self.stop_playback)
        self.input = ChatInput()
        self.input.submitted.connect(self.send_text)
        self.input.typing.connect(self._on_typing)
        self.send_btn = QPushButton("发送")
        self.send_btn.setStyleSheet("QPushButton { background: #f4a6c8; color: white; border: none; font-weight: 600; padding: 8px 16px; } QPushButton:hover { background: #ef94bc; }")
        self.send_btn.clicked.connect(self.send_text)
        input_row.addWidget(self.image_btn)
        input_row.addWidget(self.stop_btn)
        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.send_btn)
        right_layout.addWidget(input_frame)
        body.addWidget(right, 6)
        outer.addLayout(body, 1)

        self.status_label = QLabel("正在启动本地服务…")
        self.status_label.setObjectName("statusLabel")
        outer.addWidget(self.status_label)
        self.first_run_hint = QLabel("")
        self.first_run_hint.hide()

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self._icon("icon.ico"), self)
        tray.setToolTip("洛天依 · AgentluoChat Lite")
        menu = QMenu(self)
        show_action = QAction("返回主窗口", self)
        show_action.triggered.connect(self.show_main)
        quit_action = QAction("退出程序", self)
        quit_action.triggered.connect(self.request_quit)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_main()

    # ================================================================== 引擎通信
    def _connect_engine(self) -> None:
        self.engine.ready.connect(self._on_ready)
        self.engine.failed.connect(self._on_failed)
        self.engine.event_received.connect(self._on_event)
        self.engine.result.connect(self._on_result)
        self.engine.finished.connect(self._on_engine_finished)

    def call(self, method: str, args: tuple[Any, ...] = (), kwargs: dict[str, Any] | None = None, callback: Callable[[dict[str, Any]], None] | None = None) -> str:
        self._op_seq += 1
        op_id = f"ui-{self._op_seq}"
        if callback is not None:
            self._callbacks[op_id] = callback
        self.engine.invoke(op_id, method, args, kwargs or {})
        return op_id

    def _on_result(self, payload: dict[str, Any]) -> None:
        op_id = str(payload.get("id") or "")
        callback = self._callbacks.pop(op_id, None)
        if callback is not None:
            try:
                callback(payload)
            except Exception:  # noqa: BLE001
                log.exception("界面命令回调异常：%s", op_id)
            return
        if not payload.get("ok"):
            self.set_status("操作失败：" + str(payload.get("error") or ""))

    def set_status(self, text: str) -> None:
        clean = " ".join(str(text or "").split())
        if len(clean) > 220:
            clean = clean[:220] + "…"
        self.status_label.setText(clean)

    def _on_ready(self, boot: dict[str, Any]) -> None:
        self._ready = True
        self._apply_boot(boot)
        for action in self._pending_after_ready:
            try:
                action()
            except Exception:  # noqa: BLE001
                log.exception("ready 后动作失败")
        self._pending_after_ready.clear()
        if not self.smoke_mode:
            QTimer.singleShot(300, self._maybe_first_run)

    def _on_failed(self, message: str) -> None:
        self.set_status("启动失败：" + message)
        QMessageBox.critical(self, "启动失败", f"本地服务启动失败，请检查安装目录是否完整或不可写。\n\n{message}")

    def _on_engine_finished(self) -> None:
        if self._quitting:
            QApplication.instance().quit()

    # ================================================================== 启动数据应用
    def _apply_boot(self, boot: dict[str, Any]) -> None:
        self.boot = boot
        self.models = boot.get("models") or {}
        self.avatar = boot.get("avatar") or {}
        self.memory_state = {}
        avatar_path = str(self.avatar.get("path") or "") if self.avatar.get("configured") else ""
        history = boot.get("history") or {}
        views = list(history.get("messages") or [])
        self._history_limit = max(60, len(views))
        self.history.set_user_avatar(avatar_path)
        self.history.reset(views, has_more=bool(history.get("has_more")))
        self.current_play_event = None
        self.stage.show_lyric(None)
        self.stage.speech.hide()
        self.stage.set_thinking(False)
        self.audio.stop()
        self.audio.set_volume(float((boot.get("settings") or {}).get("volume", 0.8)))
        self.refresh_moments_badge({"value": {"unread": boot.get("moments_unread", 0)}})
        profile = boot.get("profile") or {}
        self.setWindowTitle(f"洛天依 · AgentluoChat Lite — 档案 {profile.get('version', '')}")
        self.set_status("就绪。档案与聊天记录均保存在本机；按 Enter 发送消息。")
        self.refresh_memory()
        if self.settings_dialog is not None:
            self.settings_dialog.refresh_from_host()
        if self.moments_dialog is not None and self.moments_dialog.isVisible():
            self.moments_dialog.reload()
        self._update_input_availability()

    def _reload_all(self) -> None:
        self.set_status("正在切换档案并重新载入…")
        self.call("bootstrap", (), {}, self._on_reloaded)

    def _on_reloaded(self, payload: dict[str, Any]) -> None:
        if not payload or not payload.get("ok"):
            self.set_status("重新载入档案失败：" + str((payload or {}).get("error") or ""))
            return
        self._apply_boot(payload.get("value") or {})

    def _update_input_availability(self) -> None:
        chat_ready = bool(((self.models.get("purposes") or {}).get("chat") or {}).get("ready"))
        self.send_btn.setEnabled(chat_ready)
        self.input.setEnabled(chat_ready)
        if not chat_ready:
            self.input.setPlaceholderText("聊天模型尚未就绪，请先在设置中配置并验证（可查阅历史）")
        else:
            self.input.setPlaceholderText("说点什么吧…（Enter 发送，Shift+Enter 换行）")

    def _maybe_first_run(self) -> None:
        if self._first_run_shown or not self.boot:
            return
        if bool(self.ui_state.value("first_run_done", False, type=bool)):
            return
        self._first_run_shown = True
        self.ui_state.setValue("first_run_done", True)
        self.ui_state.sync()
        profile = self.boot.get("profile") or {}
        history = (self.boot.get("history") or {}).get("messages") or []
        prefs = self.boot.get("preferences") or {}
        if not profile.get("import_available") or history or any(str(v or "").strip() for v in prefs.values()):
            return
        dialog = FirstRunDialog(self)
        dialog.exec()
        if dialog.choice == "import":
            QTimer.singleShot(50, self.import_upstream_flow)
        elif dialog.choice == "restore":
            QTimer.singleShot(50, self.restore_lite_flow)

    # ================================================================== 事件处理
    def _on_event(self, event: dict[str, Any]) -> None:
        self.events_count += 1
        etype = str(event.get("type") or "")
        try:
            handler = getattr(self, f"_ev_{etype.replace('.', '_')}", None)
            if callable(handler):
                handler(event)
            else:
                self._ev_default(event)
        except Exception:  # noqa: BLE001
            log.exception("处理事件失败：%s", etype)

    def _ev_default(self, event: dict[str, Any]) -> None:
        return None

    def _ev_message_accepted(self, event: dict[str, Any]) -> None:
        message = event.get("message")
        if isinstance(message, dict):
            self.history.upsert(message, scroll=True)

    def _ev_message_updated(self, event: dict[str, Any]) -> None:
        message = event.get("message")
        if isinstance(message, dict):
            self.history.upsert(message, scroll=False)

    def _ev_present_segment(self, event: dict[str, Any]) -> None:
        message = event.get("message")
        if isinstance(message, dict):
            self.history.upsert(message, scroll=True)
            self.stage.show_speech(str(message.get("content") or ""))
            self._speech_timer.start(12000)
        self.stage.set_thinking(False)
        expression_id = str(event.get("expression_id") or "normal")
        self.stage.live.set_expression(expression_id)

    def _ev_chat_state(self, event: dict[str, Any]) -> None:
        state = str(event.get("state") or "")
        if state == "thinking":
            self.stage.set_thinking(True)
        elif state == "idle":
            self.stage.set_thinking(False)

    def _ev_avatar_expression(self, event: dict[str, Any]) -> None:
        self.stage.live.set_expression(str(event.get("expression_id") or event.get("expression") or "微笑脸"))

    def _ev_play(self, event: dict[str, Any]) -> None:
        self.current_play_event = dict(event)
        kind = str(event.get("kind") or "say")
        expression = str(event.get("expression") or "")
        if expression:
            self.stage.live.set_expression(expression)
        if kind == "sing":
            self._lyric_text = ""
            self.stage.show_lyric("♪ 前奏…")
            view = self.history.view_of(event.get("message_id"))
            sing_meta = ((view or {}).get("meta") or {}).get("sing") or {}
            self.stage.show_speech("♪ 为你唱一小段《" + str(sing_meta.get("title") or "歌曲") + "》")
        self.audio.play_event(event)

    def _ev_play_stop(self, event: dict[str, Any]) -> None:
        self.audio.stop(str(event.get("play_id") or ""))
        self.stage.show_lyric(None)
        self.stage.live.set_mouth(0.0)

    def _ev_tts_error(self, event: dict[str, Any]) -> None:
        self.set_status("语音合成失败，文字已保留：" + str(event.get("error") or "未知原因"))

    def _ev_playback_error(self, event: dict[str, Any]) -> None:
        self.set_status("语音播放失败，已继续后续文字：" + str(event.get("error") or "未知原因"))
        self.stage.live.set_mouth(0.0)

    def _ev_chat_error(self, event: dict[str, Any]) -> None:
        error = str(event.get("error") or "生成失败")
        prefix = "回复中断" if event.get("partial") else "回复生成失败"
        self.set_status(f"{prefix}：{error}")

    def _ev_tray_notify(self, event: dict[str, Any]) -> None:
        title = str(event.get("title") or "洛天依")
        body = str(event.get("body") or "")
        if self.tray is not None and not self.isVisible():
            self.tray.showMessage(title, body, QSystemTrayIcon.MessageIcon.Information, 4000)
        self.set_status(f"{title}：{body}")

    def _ev_settings_updated(self, event: dict[str, Any]) -> None:
        if self.boot:
            self.boot.setdefault("settings", {}).update(event.get("settings") or {})

    def _ev_models_updated(self, event: dict[str, Any]) -> None:
        self.models = event.get("models") or {}
        self._update_input_availability()
        if self.settings_dialog is not None:
            self.settings_dialog._refresh_models()

    def _ev_model_verification(self, event: dict[str, Any]) -> None:
        mark = "通过" if event.get("ok") else "未通过"
        self.set_status(f"模型验证{mark}：{event.get('message') or ''}")

    def _ev_avatar_updated(self, event: dict[str, Any]) -> None:
        self.avatar = event.get("avatar") or {}
        path = str(self.avatar.get("path") or "") if self.avatar.get("configured") else ""
        self.history.set_user_avatar(path)
        if self.settings_dialog is not None:
            self.settings_dialog._refresh_avatar()

    def _ev_moments_updated(self, event: dict[str, Any]) -> None:
        self.refresh_moments_badge()
        if self.moments_dialog is not None and self.moments_dialog.isVisible():
            self.moments_dialog.reload()

    def _ev_diary_published(self, event: dict[str, Any]) -> None:
        self.set_status("天依写下了一篇私密日记（可在动态中查看，不可评论）。")

    def _ev_diary_failed(self, event: dict[str, Any]) -> None:
        self.set_status("私密日记生成失败：" + str(event.get("error") or "未知原因"))

    def _ev_profile_changed(self, event: dict[str, Any]) -> None:
        self.set_status("档案已切换。")
        if self.moments_dialog is not None:
            self.moments_dialog.hide()
        self._reload_all()

    def _ev_maintenance_updated(self, event: dict[str, Any]) -> None:
        self.set_status("近期上下文摘要或用户画像已更新。")

    def _ev_cache_cleared(self, event: dict[str, Any]) -> None:
        self.set_status("朗读缓存已清理。")
        if self.settings_dialog is not None:
            self.settings_dialog._refresh_cache()

    def _ev_memory_unavailable(self, event: dict[str, Any]) -> None:
        self.set_status("长期回忆本轮不可用：" + str(event.get("reason") or ""))

    def _ev_memory_index_progress(self, event: dict[str, Any]) -> None:
        if not self.memory_state:
            self.memory_state = {"state": "building"}
        self.memory_state["progress"] = {
            "status": event.get("status", "building"), "processed": event.get("processed", 0),
            "total": event.get("total", 0), "phase": event.get("phase", ""), "error": event.get("error", ""),
        }
        if self.settings_dialog is not None:
            self.settings_dialog.update_memory_ui()

    def _ev_memory_index_updated(self, event: dict[str, Any]) -> None:
        state = {k: v for k, v in event.items() if k not in {"type", "at"}}
        self.memory_state = state
        if self.settings_dialog is not None:
            self.settings_dialog.refresh_memory_status()
        self.refresh_memory(quiet=True)

    def _ev_memory_index_error(self, event: dict[str, Any]) -> None:
        self.set_status("建立索引失败：" + str(event.get("error") or ""))
        self.refresh_memory()

    def _ev_dynamics_checked(self, event: dict[str, Any]) -> None:
        if event.get("replied") or event.get("failed"):
            self.set_status(f"动态检查完成：回复 {event.get('replied', 0)}，不回应 {event.get('ignored', 0)}，失败 {event.get('failed', 0)}。")

    # ================================================================== 音频/口型/歌词
    def _on_audio_finished(self, play_id: str, status: str) -> None:
        current = self.current_play_event
        if current is not None and current.get("play_id") == play_id:
            if str(current.get("kind")) == "sing":
                self.stage.show_lyric(None)
            self.stage.live.set_mouth(0.0)
        if play_id and not play_id.startswith("local-"):
            self.call("playback_ended", (play_id, status), {}, lambda payload: None)

    def _on_audio_progress(self, play_id: str, position_ms: int, duration_ms: int) -> None:
        current = self.current_play_event
        if current is None or current.get("play_id") != play_id or str(current.get("kind")) != "sing":
            return
        lines = current.get("lines") or []
        found = ""
        for line in lines:
            try:
                if int(line.get("start_ms", 0)) <= position_ms < int(line.get("end_ms", 0)):
                    found = str(line.get("text") or "")
                    break
            except (TypeError, ValueError):
                continue
        if not found and lines and position_ms >= 0:
            try:
                if position_ms >= int(lines[-1].get("end_ms", 0)):
                    found = str(lines[-1].get("text") or "")
            except (TypeError, ValueError):
                pass
        if found and found != self._lyric_text:
            self._lyric_text = found
            self.stage.show_lyric(found)

    def _tick_playback(self) -> None:
        if self.audio.is_playing:
            phase = time.monotonic()
            kind = str((self.current_play_event or {}).get("kind") or "")
            base = 0.18 if kind == "sing" else 0.1
            amp = 0.62 if kind == "sing" else 0.72
            self.stage.live.set_mouth(base + amp * abs(__import__("math").sin(phase * 12.0)))
        else:
            self.stage.live.set_mouth(0.0)

    def play_local_voice(self, path: str, media_id: str = "") -> None:
        if self.audio.is_playing and str((self.current_play_event or {}).get("kind") or "") in {"say", "sing"}:
            self.set_status("正在播放天依的回复，请稍后再回放历史语音。")
            return
        self.current_play_event = None
        self.audio.play_local(path, title=media_id)
        self.set_status("正在回放历史语音…")

    def _on_touch(self, area: str) -> None:
        def done(payload: dict[str, Any]) -> None:
            if payload and payload.get("ok"):
                value = payload.get("value") or {}
                if value.get("expression"):
                    self.stage.live.set_expression(str(value.get("expression")))
                if not value.get("sound"):
                    self.set_status("天依听到了你的触摸（当前不出声）。")

        self.call("touch", (area,), {}, done)

    # ================================================================== 聊天输入
    def _on_typing(self) -> None:
        if self._ready and not self._quitting:
            self.call("input_state", ("typing",), {}, lambda _p: None)

    def send_text(self) -> None:
        if self._quitting:
            return
        text = self.input.toPlainText().strip()
        if not text:
            return
        if not bool(((self.models.get("purposes") or {}).get("chat") or {}).get("ready")):
            QMessageBox.information(self, "聊天模型未就绪", "请先在“设置 → 模型与朗读”中配置聊天模型；也可以先查看历史记录。")
            return
        self.input.blockSignals(True)
        self.input.clear()
        self.input.blockSignals(False)

        def done(payload: dict[str, Any]) -> None:
            if not payload or not payload.get("ok"):
                QMessageBox.warning(self, "发送失败", str((payload or {}).get("error") or "未知错误"))

        self.call("send_text", (text,), {}, done)

    def choose_image(self) -> None:
        if self._quitting:
            return
        if not bool(((self.models.get("purposes") or {}).get("image") or {}).get("ready")):
            QMessageBox.information(self, "图片理解未就绪", "请先在设置中配置图片理解模型。未配置时可以继续查看旧图，但不能发送新图片。")
            return
        self.call("input_state", ("picker_open",), {}, lambda _p: None)
        path, _ = QFileDialog.getOpenFileName(self, "选择要发送的图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not path:
            self.call("input_state", ("picker_cancel",), {}, lambda _p: None)
            return

        def done(payload: dict[str, Any]) -> None:
            if not payload or not payload.get("ok"):
                QMessageBox.warning(self, "发送图片失败", str((payload or {}).get("error") or "未知错误"))

        self.call("send_image", (path,), {}, done)

    def stop_playback(self) -> None:
        self.call("stop_playback", (), {}, lambda payload: None)
        self.audio.stop()
        self.stage.show_lyric(None)

    def load_older(self) -> None:
        self._history_limit = min(1000, self._history_limit + 100)

        def done(payload: dict[str, Any]) -> None:
            if not payload or not payload.get("ok"):
                self.set_status("加载历史失败：" + str((payload or {}).get("error") or ""))
                return
            value = payload.get("value") or {}
            views = list(value.get("messages") or [])
            self.history.reset(views, has_more=bool(value.get("has_more")))

        self.call("history_page", (None, self._history_limit), {}, done)

    # ================================================================== 动态 / 设置
    def refresh_moments_badge(self, payload: dict[str, Any] | None = None) -> None:
        if payload and payload.get("ok"):
            unread = int(((payload.get("value") or {}).get("unread") or 0))
            self._set_unread(unread)
            return

        def got(result: dict[str, Any]) -> None:
            if result and result.get("ok"):
                self._set_unread(int(((result.get("value") or {}).get("unread") or 0)))

        self.call("moments_list", (1,), {}, got)

    def _set_unread(self, unread: int) -> None:
        if unread > 0:
            self.moments_btn.setText(f"动态 ●{unread}")
            self.moments_btn.setStyleSheet("QPushButton { color: #c2185b; border-color: #ef93b8; background: #fff0f6; font-weight: 600; }")
        else:
            self.moments_btn.setText("动态")
            self.moments_btn.setStyleSheet("")

    def open_moments(self) -> None:
        if self.moments_dialog is None:
            self.moments_dialog = MomentsDialog(self)
        self.moments_dialog.show()
        self.moments_dialog.raise_()
        self.moments_dialog.activateWindow()

    def open_settings(self) -> None:
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self, self)
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()
        self.settings_dialog.refresh_from_host()
        self.refresh_memory()

    def refresh_memory(self, *, quiet: bool = False) -> None:
        def got(payload: dict[str, Any]) -> None:
            if payload and payload.get("ok"):
                self.memory_state = payload.get("value") or {}
                if self.settings_dialog is not None:
                    self.settings_dialog.refresh_memory_status()
            elif not quiet:
                self.set_status("读取长期回忆状态失败")

        self.call("memory_status", (), {}, got)

    def set_volume_preview(self, volume: float) -> None:
        self.audio.set_volume(volume)

    # ================================================================== 归档流程
    @staticmethod
    def _preview_text(preview: dict[str, Any]) -> str:
        kind = str(preview.get("kind") or "")
        lines: list[str] = []
        if kind == "upstream":
            lines.append("类型：原项目 v2 完整个人归档（scope=all）")
            lines.append(f"导出时间：{preview.get('exported_at') or '未知'}")
        else:
            lines.append("类型：AgentluoChat-Lite 整档备份")
            lines.append(f"备份时间：{preview.get('exported_at') or '未知'}")
        lines.append(f"来源：{preview.get('path', '')}")
        counts = preview.get("counts") or {}
        if counts:
            lines.append("内容数量：")
            for key, value in counts.items():
                lines.append(f"  · {COUNT_LABELS.get(key, key)}：{value}")
        if preview.get("media_missing"):
            lines.append(f"缺失媒体：{preview.get('media_missing')} 项（将保留占位，无法回放/预览）")
        warnings = preview.get("warnings") or []
        if warnings:
            lines.append("归档警告：")
            for warning in warnings[:8]:
                lines.append(f"  - {str(warning)[:160]}")
            if len(warnings) > 8:
                lines.append(f"  … 另有 {len(warnings) - 8} 条警告")
        return "\n".join(lines)

    def _do_preview(self, kind: str, path: str, on_previewed: Callable[[dict[str, Any]], None]) -> None:
        self.set_status("正在只读校验归档并生成预览…（不会调用模型）")

        def got(payload: dict[str, Any]) -> None:
            if not payload or not payload.get("ok"):
                self.set_status("归档预览失败：" + str((payload or {}).get("error") or ""))
                QMessageBox.warning(self, "归档预览失败", str((payload or {}).get("error") or "无法读取该归档"))
                return
            on_previewed(payload.get("value") or {})

        self.call("preview_archive", (kind, path), {}, got)

    def _choose_archive(self, title: str, *, allow_dir: bool = False) -> str:
        dialog = ArchiveChooseDialog(self, title, allow_dir=allow_dir)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return ""
        return dialog.path

    def import_upstream_flow(self) -> None:
        if self._quitting or not self._ready:
            return
        if not bool((self.boot.get("profile") or {}).get("import_available")):
            QMessageBox.information(self, "入口已关闭", "当前档案已有个人交互，或已经导入/恢复过档案，不能再导入原项目数据。")
            return
        path = self._choose_archive("选择原项目 v2 完整归档（ZIP 或已解压目录）", allow_dir=True)
        if not path:
            return
        self._do_preview("upstream", path, self._confirm_import_preview)

    def _confirm_import_preview(self, preview: dict[str, Any]) -> None:
        text = self._preview_text(preview) + (
            "\n\n导入会创建一份全新的本地档案并切换过去；旧消息、旧动态只读，旧帖已读且不重新触发回复；"
            "旧通话只保留只读记录；不调用模型，不消耗密钥额度。\n"
            "导入成功后原项目导入入口将关闭。确认导入吗？"
        )
        if QMessageBox.question(self, "确认导入原项目归档", text) != QMessageBox.StandardButton.Yes:
            self.set_status("已取消导入。")
            return
        preview_id = str(preview.get("preview_id") or "")
        self.set_status("正在导入并校验归档…")

        def done(payload: dict[str, Any]) -> None:
            if payload and payload.get("ok"):
                value = payload.get("value") or {}
                QMessageBox.information(self, "导入完成", f"已导入到新档案：{value.get('profile_version', '')}。\n可在历史消息与动态中查看旧记录。")
                self.set_status("原项目归档已导入；导入入口已关闭。")
                self._reload_all()
            else:
                self.set_status("导入失败：" + str((payload or {}).get("error") or ""))
                QMessageBox.warning(self, "导入失败", str((payload or {}).get("error") or "归档未导入，当前档案未改变"))

        self.call("commit_archive", (preview_id,), {}, done)

    def restore_lite_flow(self) -> None:
        if self._quitting or not self._ready:
            return
        path = self._choose_archive("选择 Lite 整档备份（ZIP）")
        if not path:
            return
        self._do_preview("lite", path, self._confirm_restore_preview)

    def _confirm_restore_preview(self, preview: dict[str, Any]) -> None:
        text = self._preview_text(preview) + (
            "\n\n恢复会用备份整档替换当前档案（聊天、记忆正本、动态与已读、头像、偏好与非敏感设置），不会合并；"
            "当前档案中晚于备份的内容不会出现在新档案里。恢复需要重新确认建立长期回忆索引；不会恢复密钥、朗读缓存或索引。\n"
            "恢复失败会保留当前档案。确认整档替换吗？"
        )
        if QMessageBox.warning(self, "确认整档恢复", text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            self.set_status("已取消恢复。")
            return
        preview_id = str(preview.get("preview_id") or "")
        self.set_status("正在恢复整档备份…")

        def done(payload: dict[str, Any]) -> None:
            if payload and payload.get("ok"):
                value = payload.get("value") or {}
                QMessageBox.information(self, "恢复完成", f"已从备份恢复到新档案：{value.get('profile_version', '')}。\n长期回忆索引需要在设置中确认后重新建立。")
                self.set_status("整档备份已恢复；长期回忆索引需要确认后重建。")
                self._reload_all()
            else:
                self.set_status("恢复失败：" + str((payload or {}).get("error") or ""))
                QMessageBox.warning(self, "恢复失败", str((payload or {}).get("error") or "恢复未完成，当前档案未改变"))

        self.call("commit_archive", (preview_id,), {"mode": "replace", "confirm_replace": True}, done)

    def create_backup_flow(self) -> None:
        if self._quitting or not self._ready:
            return
        default_name = "agentluo-lite-backup.zip"
        path, _ = QFileDialog.getSaveFileName(self, "保存 Lite 整档备份", default_name, "Lite 备份 (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        self.set_status("正在创建整档备份（短暂暂停新交互，快照后即恢复）…")

        def done(payload: dict[str, Any]) -> None:
            if payload and payload.get("ok"):
                saved = str((payload.get("value") or {}).get("path") or path)
                self.set_status(f"整档备份已创建：{saved}")
                QMessageBox.information(self, "备份完成", f"整档备份已保存到：\n{saved}\n\n备份不包含密钥、朗读缓存、索引、日志与随包资源。")
            else:
                self.set_status("创建备份失败：" + str((payload or {}).get("error") or ""))
                QMessageBox.warning(self, "创建备份失败", str((payload or {}).get("error") or ""))

        self.call("backup", (path,), {}, done)

    # ================================================================== 窗口 / 托盘 / 退出
    def closeEvent(self, event) -> None:  # noqa: N802
        if self._force_quit:
            event.accept()
            return
        if self.tray is None:
            answer = QMessageBox.question(self, "退出程序", "当前系统托盘不可用。要退出程序吗？")
            if answer == QMessageBox.StandardButton.Yes:
                self.request_quit()
            event.ignore()
            return
        if not self._tray_hint_shown:
            QMessageBox.information(
                self, "已驻留后台",
                "窗口关闭后程序仍会驻留在系统托盘：新消息只提示、不自动出声；驻留期间主动发言、动态检查与日记任务仍可能调用模型并产生费用。\n"
                "可在托盘图标菜单选择“返回主窗口”或“退出程序”。",
            )
            self._tray_hint_shown = True
            self.ui_state.setValue("tray_hint_shown", True)
            self.ui_state.sync()
        self.hide()
        event.ignore()
        self.call("set_window_state", ("tray",), {}, lambda payload: None)
        self.set_status("已驻留托盘并静音；可通过托盘菜单返回或退出。")

    def show_main(self) -> None:
        if self._quitting:
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.call("set_window_state", ("foreground",), {}, lambda payload: None)

    def request_quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._force_quit = True
        self.set_status("正在停止播放、取消生成并安全退出…")
        self.audio.shutdown()
        if self.tray is not None:
            self.tray.hide()
        self.send_btn.setEnabled(False)
        self.input.setEnabled(False)
        self.image_btn.setEnabled(False)
        if self.engine.isRunning():
            self.engine.request_shutdown()
            QTimer.singleShot(12000, lambda: QApplication.instance().quit())
        else:
            QApplication.instance().quit()
