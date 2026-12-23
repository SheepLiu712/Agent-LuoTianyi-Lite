from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from agentluo_lite.desktop.styles import PRIMARY_BUTTON_STYLE
from agentluo_lite.infrastructure.models.config import RELATIONSHIP_PRESETS

from .layout import scroll

if TYPE_CHECKING:
    from agentluo_lite.desktop.settings_dialog import SettingsDialog


def build_preferences_tab(dialog: SettingsDialog) -> None:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setSpacing(14)
    prefs = dialog._section(layout, "和天依的相处模式", (
        "关系和表达风格可以选择，也可以自由输入。称呼、性格特点和补充背景均可留空，每项最多 400 字。\n\n"
        "保存后从下一次聊天、主动发言、动态回复或日记生成时生效。"
    ))
    form = QFormLayout()
    form.setSpacing(10)
    dialog.pref_relationship = QComboBox()
    dialog.pref_relationship.setEditable(True)
    dialog.pref_relationship.addItems(["", *RELATIONSHIP_PRESETS])
    dialog.pref_relationship.setCurrentText("")
    form.addRow("关系", dialog.pref_relationship)
    dialog.pref_address = QLineEdit()
    dialog.pref_address.setPlaceholderText("希望天依怎样称呼你")
    form.addRow("称呼", dialog.pref_address)
    dialog.pref_expression = QComboBox()
    dialog.pref_expression.setEditable(True)
    dialog.pref_expression.addItems(["", "活泼可爱", "温柔可人", "文静恬淡"])
    dialog.pref_expression.setCurrentText("")
    form.addRow("表达风格", dialog.pref_expression)
    dialog.pref_personality = QLineEdit()
    dialog.pref_personality.setPlaceholderText("例如：温柔、耐心、善解人意（用逗号分隔）")
    form.addRow("性格特点", dialog.pref_personality)
    dialog.pref_background = QPlainTextEdit()
    dialog.pref_background.setPlaceholderText("补充双方的相处背景")
    dialog.pref_background.setFixedHeight(90)
    form.addRow("补充背景", dialog.pref_background)
    prefs.addLayout(form)
    save_prefs = QPushButton("保存偏好")
    save_prefs.setStyleSheet(PRIMARY_BUTTON_STYLE)
    save_prefs.clicked.connect(dialog._save_preferences)
    actions = QHBoxLayout()
    dialog.pref_status = QLabel("")
    dialog.pref_status.setObjectName("hintLabel")
    actions.addWidget(dialog.pref_status, 1)
    actions.addWidget(save_prefs)
    prefs.addLayout(actions)

    avatar = dialog._section(layout, "用户头像", "选择本机图片后可拖动和缩放裁剪区域。取消裁剪会保留当前头像，也可以恢复默认头像。")
    row = QHBoxLayout()
    avatar.addLayout(row)
    dialog.avatar_preview = QLabel("未设置头像")
    dialog.avatar_preview.setFixedSize(84, 84)
    dialog.avatar_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
    dialog.avatar_preview.setStyleSheet("border: 1px solid #DBE7F0; border-radius: 42px; background: #F2F8FC; color: #526470;")
    row.addWidget(dialog.avatar_preview)
    col = QVBoxLayout()
    dialog.choose_avatar_btn = QPushButton("选择并裁剪头像…")
    dialog.choose_avatar_btn.clicked.connect(dialog._choose_avatar)
    dialog.reset_avatar_btn = QPushButton("恢复默认头像")
    dialog.reset_avatar_btn.clicked.connect(dialog._reset_avatar)
    col.addWidget(dialog.choose_avatar_btn)
    col.addWidget(dialog.reset_avatar_btn)
    col.addStretch(1)
    row.addLayout(col)
    row.addStretch(1)
    layout.addStretch(1)
    dialog.tabs.addTab(scroll(page), "偏好与头像")
