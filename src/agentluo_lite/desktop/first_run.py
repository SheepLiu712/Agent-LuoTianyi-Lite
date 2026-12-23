from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class FirstRunDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.choice = "blank"
        self.setWindowTitle("欢迎使用 AgentluoChat Lite")
        self.resize(560, 330)
        layout = QVBoxLayout(self)
        title = QLabel("欢迎回来～")
        title.setStyleSheet("font-size: 22px; font-weight: 600; color: #1F3340;")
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
