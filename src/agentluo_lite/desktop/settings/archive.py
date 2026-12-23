from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .layout import scroll

if TYPE_CHECKING:
    from agentluo_lite.desktop.settings_dialog import SettingsDialog


def build_archive_tab(dialog: SettingsDialog) -> None:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setSpacing(14)
    il = dialog._section(layout, "导入原项目档案", (
        "仅支持原项目第 2 版的完整归档（范围 all），可选择 ZIP 文件或目录。当前档案必须为空，只保存过模型配置仍可导入。"
        "预览、取消或失败不占用机会。成功导入或恢复档案后，导入入口关闭。导入与预览不调用模型。"
    ))
    dialog.archive_info = QLabel("…")
    dialog.archive_info.setTextFormat(Qt.TextFormat.PlainText)
    dialog.archive_info.setWordWrap(True)
    dialog.archive_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    il.addWidget(dialog.archive_info)
    dialog.import_btn = QPushButton("导入原项目完整包…")
    dialog.import_btn.clicked.connect(dialog.host.import_upstream_flow)
    il.addWidget(dialog.import_btn, 0, Qt.AlignmentFlag.AlignLeft)

    ll = dialog._section(layout, "整档备份与恢复", (
        "备份包含聊天、记忆、动态及已读状态、头像、偏好、非敏感设置和关联媒体原件。密钥、朗读缓存、索引、日志与随包资源不在备份中。\n\n"
        "恢复前会校验并预览。确认后整档替换当前档案，不合并。恢复失败时保留原档案。"
    ))
    lrow = QHBoxLayout()
    backup_btn = QPushButton("创建整档备份…")
    backup_btn.clicked.connect(dialog.host.create_backup_flow)
    restore_btn = QPushButton("恢复 Lite 备份…")
    restore_btn.clicked.connect(dialog.host.restore_lite_flow)
    lrow.addWidget(backup_btn)
    lrow.addWidget(restore_btn)
    lrow.addStretch(1)
    ll.addLayout(lrow)

    hlayout = dialog._section(layout, "本地历史", (
        "刷新会从本机重读当前档案的历史消息，不调用模型，不影响语音播放和输入草稿。"
        "导入的旧通话记录可查看结果、时长和概要，不能回拨。载入档案失败时，可在这里重试。"
    ))
    hrow = QHBoxLayout()
    dialog.refresh_history_btn = QPushButton("刷新历史")
    dialog.refresh_history_btn.clicked.connect(dialog._refresh_history)
    hrow.addWidget(dialog.refresh_history_btn)
    dialog.calls_btn = QPushButton("查看旧通话记录")
    dialog.calls_btn.clicked.connect(dialog._open_call_records)
    hrow.addWidget(dialog.calls_btn)
    hrow.addStretch(1)
    hlayout.addLayout(hrow)
    layout.addStretch(1)
    dialog.tabs.addTab(scroll(page), "档案与备份")
