from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .layout import scroll

if TYPE_CHECKING:
    from agentluo_lite.desktop.settings_dialog import SettingsDialog

MEMORY_HELP = (
    "请先勾选启用长期回忆，再建立索引。长期回忆仅在启用、检索模型配齐且索引核验通过后使用；未就绪时历史、摘要与画像照常工作。\n"
    "首次启用、恢复备份或更换向量模型后，需要你确认才会把个人记忆文本发给所选向量化服务并可能产生费用。\n"
    "建立索引期间可以继续聊天；先处理稳定快照，再补齐期间新增的记忆，核验后才切换为可用。"
)


def build_behaviour_tab(dialog: SettingsDialog) -> None:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setSpacing(14)
    prow = dialog._section(layout, "主动发言", (
        "开启后，天依可以在你沉默一段时间后主动聊天。主动发言使用聊天模型，可能产生费用。"
        "驻留托盘时仍可能触发，但只提示，不出声。关闭后正常回复、动态互动和日记仍会独立运行。"
    ))
    dialog.proactive_check = QCheckBox("允许天依主动找我聊天")
    prow.addWidget(dialog.proactive_check)
    dialog.proactive_check.toggled.connect(dialog._toggle_proactive)

    mlayout = dialog._section(layout, "长期回忆", MEMORY_HELP)
    dialog.recall_check = QCheckBox("启用长期回忆")
    mlayout.addWidget(dialog.recall_check)
    dialog.memory_status = QLabel("…")
    dialog.memory_status.setWordWrap(True)
    mlayout.addWidget(dialog.memory_status)
    dialog.memory_progress = QLabel("")
    dialog.memory_progress.setObjectName("hintLabel")
    dialog.memory_progress.setWordWrap(True)
    mlayout.addWidget(dialog.memory_progress)
    mrow = QHBoxLayout()
    dialog.build_index_btn = QPushButton("建立/重建索引（可能计费）")
    dialog.build_index_btn.clicked.connect(dialog._build_index)
    dialog.cancel_index_btn = QPushButton("取消建立索引")
    dialog.cancel_index_btn.clicked.connect(dialog._cancel_index)
    dialog.memory_list_btn = QPushButton("查看/管理记忆…")
    dialog.memory_list_btn.clicked.connect(dialog._open_memory_list)
    mrow.addWidget(dialog.build_index_btn)
    mrow.addWidget(dialog.cancel_index_btn)
    mrow.addWidget(dialog.memory_list_btn)
    mrow.addStretch(1)
    mlayout.addLayout(mrow)
    layout.addStretch(1)
    dialog.tabs.addTab(scroll(page), "主动发言与长期回忆")
    dialog.recall_check.toggled.connect(dialog._toggle_recall)
