from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .layout import scroll

if TYPE_CHECKING:
    from agentluo_lite.desktop.settings_dialog import SettingsDialog


def build_runtime_tab(dialog: SettingsDialog) -> None:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setSpacing(14)
    close = dialog._section(layout, "关闭主窗口时", (
        "驻留系统托盘会隐藏主窗口并静音。后台任务仍可能调用模型并产生费用。托盘不可用时，程序会询问是否退出。\n\n"
        "退出程序会停止播放和后台任务，等待本地写入完成后退出。\n\n"
        "选择立即生效，同一安装目录的所有档案共用。最小化和关闭设置窗口不受影响。"
    ))
    dialog.close_action = QComboBox()
    dialog.close_action.setAccessibleName("关闭主窗口时")
    dialog.close_action.addItem("驻留系统托盘", False)
    dialog.close_action.addItem("退出程序", True)
    dialog.close_action.setCurrentIndex(dialog.close_action.findData(dialog.host.quit_on_close))
    dialog.close_action.currentIndexChanged.connect(
        lambda index: dialog.host.set_quit_on_close(dialog.close_action.itemData(index))
    )
    close.addWidget(dialog.close_action, 0, Qt.AlignmentFlag.AlignLeft)

    cache = dialog._section(layout, "朗读缓存", (
        "清理只会删除合成的朗读音频，清理后无法重播这些回复。原图、语音原件、头像、聊天、记忆和索引都会保留。"
    ))
    cl = QHBoxLayout()
    cache.addLayout(cl)
    dialog.cache_label = QLabel("正在统计…")
    cl.addWidget(dialog.cache_label)
    cl.addStretch(1)
    clear_btn = QPushButton("清理朗读缓存")
    clear_btn.clicked.connect(dialog._clear_cache)
    cl.addWidget(clear_btn)
    layout.addStretch(1)
    dialog.tabs.addTab(scroll(page), "程序运行")
