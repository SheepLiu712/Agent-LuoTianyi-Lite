"""设置对话框：模型与朗读、偏好与头像、主动发言与长期回忆、档案备份、程序运行与说明。"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSpinBox,
    QStyle, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from ..model_registry import PURPOSES, purpose_spec
from ..settings import RELATIONSHIP_PRESETS
from .avatar_crop_dialog import AvatarCropDialog, AvatarImageError, load_avatar_image
from .view_state import memory_live, normalize_memory_state

log = logging.getLogger(__name__)

STATE_TEXT = {
    "disabled": "长期回忆未启用",
    "unconfigured": "检索模型未配齐",
    "unbuilt": "尚未建立个人索引（需要确认后建立）",
    "building": "索引正在建立中",
    "mismatch": "向量模型/维度已变更，需要重建索引",
    "corrupt": "索引损坏或与正本不一致，需要重建",
    "error": "上次建立失败，需要重新确认建立",
    "ready": "长期回忆可用",
}
MEMORY_HELP = (
    "长期回忆仅在启用、检索模型配齐且索引核验通过后使用；未就绪时历史、摘要与画像照常工作。\n"
    "首次启用、恢复备份或更换向量模型后，需要你确认才会把个人记忆文本发给所选向量化服务并可能产生费用。\n"
    "建立索引期间可以继续聊天；先处理稳定快照，再补齐期间新增的记忆，核验后才切换为可用。"
)


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(widget)
    area.setFrameShape(QFrame.Shape.NoFrame)
    return area


class SettingsDialog(QDialog):
    def __init__(self, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.host = host
        self._callback_epoch = 0
        self._memory_action_seq = 0
        self.memory_dialog: Any = None
        self.setWindowTitle("设置")
        self.resize(900, 720)
        self.setModal(False)
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._build_models_tab()
        self._build_preferences_tab()
        self._build_behaviour_tab()
        self._build_archive_tab()
        self._build_runtime_tab()
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)
        self.refresh_from_host()

    def _show_close_help(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("关闭主窗口时")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setFixedWidth(480)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(20)
        text = QLabel(
            "驻留系统托盘会隐藏主窗口并静音。后台任务仍可能调用模型并产生费用。托盘不可用时，程序会询问是否退出。\n\n"
            "退出程序会停止播放和后台任务，等待本地写入完成后退出。\n\n"
            "选择立即生效，同一安装目录的所有档案共用。最小化和关闭设置窗口不受影响。"
        )
        text.setWordWrap(True)
        text.setStyleSheet("font-size: 16px;")
        layout.addWidget(text)
        ok = QPushButton("确定")
        ok.setDefault(True)
        ok.clicked.connect(dialog.accept)
        layout.addWidget(ok, 0, Qt.AlignmentFlag.AlignRight)
        dialog.open()

    # ================================================================== 模型与朗读
    def _build_models_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        note = QLabel(
            "模型服务会接收：当前消息与所选长期记忆（聊天/功能）、你发送的图片（图片理解）、"
            "台词与参考音频（语音合成）、个人记忆文本与查询（向量化/重排）。只有你配置的服务会收到这些内容。\n"
            "保存只代表配置已记录，不代表验证通过；验证会发出真实请求并可能计费。调用失败不会自动换服务或密钥。"
        )
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        layout.addWidget(note)

        one = QGroupBox("百炼一键配置（阿里云百炼 · 北京地域）")
        form = QGridLayout(one)
        form.addWidget(QLabel("业务空间编号（可留空，TTS 需要）"), 0, 0)
        self.one_workspace = QLineEdit()
        self.one_workspace.setPlaceholderText("例如 llm-xxxxxxxxxxxxxxxx")
        form.addWidget(self.one_workspace, 0, 1)
        form.addWidget(QLabel("API Key"), 0, 2)
        self.one_key = QLineEdit()
        self.one_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.one_key.setPlaceholderText("输入后会加密保存在本机，界面不回显")
        form.addWidget(self.one_key, 0, 3)
        save_one = QPushButton("保存一键配置")
        save_one.clicked.connect(self._save_one_key)
        form.addWidget(save_one, 0, 4)
        one_note = QLabel("一键配置会按默认模型覆盖六类用途的服务地址与模型名，并共用这把密钥；已保存的旧验证状态会清空。")
        one_note.setWordWrap(True)
        one_note.setObjectName("hintLabel")
        form.addWidget(one_note, 1, 0, 1, 5)
        layout.addWidget(one)

        self._model_rows: dict[str, dict[str, Any]] = {}
        for purpose in PURPOSES:
            spec = purpose_spec(purpose)
            box = QGroupBox(spec.label)
            grid = QGridLayout(box)
            usage = QLabel(spec.usage)
            usage.setWordWrap(True)
            usage.setObjectName("hintLabel")
            grid.addWidget(usage, 0, 0, 1, 6)
            grid.addWidget(QLabel("模型"), 1, 4)
            model = QLineEdit()
            grid.addWidget(model, 1, 5)
            base = QLineEdit()
            provider_combo: QComboBox | None = None
            if spec.base_url_editable:
                base.setPlaceholderText("https://…（支持 HTTP/HTTPS 兼容地址）")
                grid.addWidget(QLabel("服务地址"), 1, 0)
                grid.addWidget(base, 1, 1, 1, 3)
                next_row = 2
            else:
                provider_combo = QComboBox()
                provider_combo.setToolTip("仅可选择已适配的服务商；服务地址由该服务商与业务空间决定")
                grid.addWidget(QLabel("服务商"), 1, 0)
                grid.addWidget(provider_combo, 1, 1, 1, 3)
                base.setReadOnly(True)
                base.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                base.setStyleSheet("background: #f6eef2; color: #7a5a6e;")
                base.setPlaceholderText(
                    "保存时由业务空间编号生成" if spec.requires_workspace_id else "由已适配服务决定（保存时生效）"
                )
                grid.addWidget(QLabel("服务地址（只读）"), 2, 0)
                grid.addWidget(base, 2, 1, 1, 5)
                next_row = 3
            grid.addWidget(QLabel("API Key"), next_row, 0)
            key = QLineEdit()
            key.setEchoMode(QLineEdit.EchoMode.Password)
            grid.addWidget(key, next_row, 1, 1, 1)
            status = QLabel("…")
            status.setWordWrap(True)
            grid.addWidget(status, next_row, 2, 1, 4)
            row: dict[str, Any] = {"base": base, "model": model, "key": key, "status": status}
            if provider_combo is not None:
                row["provider"] = provider_combo
            next_row += 1
            if purpose == "embedding":
                grid.addWidget(QLabel("向量维度"), next_row, 0)
                extra_widget = QSpinBox()
                extra_widget.setRange(64, 4096)
                extra_widget.setValue(1024)
                grid.addWidget(extra_widget, next_row, 1)
                row["dimensions"] = extra_widget
                next_row += 1
            save_btn = QPushButton("保存")
            save_btn.clicked.connect(lambda _=False, p=purpose: self._save_model(p))
            verify_btn = QPushButton("验证（可能计费）")
            verify_btn.clicked.connect(lambda _=False, p=purpose: self._verify_model(p))
            clear_btn = QPushButton("清除密钥")
            clear_btn.clicked.connect(lambda _=False, p=purpose: self._clear_model_key(p))
            btn_row = QHBoxLayout()
            btn_row.addStretch(1)
            btn_row.addWidget(clear_btn)
            btn_row.addWidget(save_btn)
            btn_row.addWidget(verify_btn)
            grid.addLayout(btn_row, next_row, 0, 1, 6)
            self._model_rows[purpose] = row
            layout.addWidget(box)

        voice_box = QGroupBox("朗读与音量")
        vform = QGridLayout(voice_box)
        self.auto_read = QCheckBox("自动朗读文字回复（需先启用语音合成）")
        vform.addWidget(self.auto_read, 0, 0, 1, 3)
        self.tts_consent = QCheckBox("允许语音合成：上传台词和参考音频到所选服务")
        vform.addWidget(self.tts_consent, 1, 0, 1, 3)
        consent_note = QLabel("首次开启前会再次确认：每次朗读都会上传参考音频与台词，可能产生费用，服务商可能临时处理文件；朗读结果仅作可清理缓存。")
        consent_note.setWordWrap(True)
        consent_note.setObjectName("hintLabel")
        vform.addWidget(consent_note, 2, 0, 1, 3)
        vform.addWidget(QLabel("音量"), 3, 0)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        vform.addWidget(self.volume, 3, 1)
        self.volume_label = QLabel("80%")
        vform.addWidget(self.volume_label, 3, 2)
        layout.addWidget(voice_box)
        layout.addStretch(1)
        self.tabs.addTab(_scroll(page), "模型与朗读")
        self.auto_read.toggled.connect(self._toggle_auto_read)
        self.tts_consent.toggled.connect(self._toggle_tts_consent)
        self.volume.valueChanged.connect(self._volume_moving)
        self.volume.sliderReleased.connect(self._volume_save)

    def refresh_models(self) -> None:
        models = self.host.models or {}
        one = models.get("one_key") or {}
        if not self.one_workspace.hasFocus():
            self.one_workspace.setText(str(one.get("workspace_id") or ""))
        purposes = models.get("purposes") or {}
        for purpose, row in self._model_rows.items():
            spec = purpose_spec(purpose)
            info = purposes.get(purpose) or {}
            row["base"].setText(str(info.get("base_url") or ""))
            row["model"].setText(str(info.get("model") or ""))
            row["key"].clear()
            row["key"].setPlaceholderText("已保存密钥（不回显，留空保持不变）" if info.get("has_key") else "未填写 API Key")
            if not spec.base_url_editable and "provider" in row:
                combo = row["provider"]
                providers = [
                    item for item in (info.get("providers") or [])
                    if isinstance(item, dict) and item.get("id")
                ]
                combo.blockSignals(True)
                combo.clear()
                for item in providers:
                    combo.addItem(str(item.get("label") or item["id"]), str(item["id"]))
                current = str(info.get("provider") or "")
                index = combo.findData(current)
                if index < 0 and combo.count():
                    index = 0
                combo.setCurrentIndex(index if index >= 0 else -1)
                combo.setEnabled(bool(providers))
                combo.blockSignals(False)
            if info.get("verified") and info.get("ready"):
                mark, color = "✓ 已验证可用", "#2e7d4f"
            elif info.get("ready"):
                mark, color = "● 已保存配置，尚未验证", "#a56718"
            else:
                mark, color = "○ 未就绪：" + str(info.get("reason") or "配置不完整"), "#b24a5a"
            detail = str(info.get("verification_message") or "").strip()
            if detail and info.get("verified") is False:
                mark += f"（上次验证：{detail[:120]}）"
            row["status"].setText(mark)
            row["status"].setStyleSheet(f"color: {color}; font-size: 12px;")
            if purpose == "embedding" and "dimensions" in row:
                extra = info.get("extra") or {}
                try:
                    dims = int(extra.get("dimensions") or 1024)
                except (TypeError, ValueError):
                    dims = 1024
                if not row["dimensions"].hasFocus():
                    row["dimensions"].setValue(dims)
        settings = self.host.boot.get("settings") or {}
        for widget, value in ((self.auto_read, settings.get("auto_read", True)), (self.tts_consent, settings.get("tts_consent", False))):
            widget.blockSignals(True)
            widget.setChecked(bool(value))
            widget.blockSignals(False)
        self.volume.blockSignals(True)
        self.volume.setValue(int(round(float(settings.get("volume", 0.8)) * 100)))
        self.volume.blockSignals(False)
        self.volume_label.setText(f"{self.volume.value()}%")

    def _save_one_key(self) -> None:
        if not self._ensure_profile_ready():
            return
        key = self.one_key.text().strip()
        ws = self.one_workspace.text().strip()
        if not key:
            if (self.host.models or {}).get("purposes", {}).get("chat", {}).get("has_key"):
                QMessageBox.information(self, "提示", "界面不回显已保存密钥；如需重新保存请重新输入 API Key。")
            else:
                QMessageBox.warning(self, "缺少密钥", "请先输入百炼 API Key。")
            return
        answer = QMessageBox.question(
            self, "覆盖六类模型配置",
            "一键配置会按默认模型覆盖六类用途的服务地址和模型名称，并让六类用途共用这把密钥。\n"
            "已保存的旧验证状态会被清空；密钥仅加密保存在本机。确定继续吗？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def done(payload):
            if payload and payload.get("ok"):
                self.one_key.clear()
                for row in self._model_rows.values():
                    row["key"].clear()
                self._status("一键配置已保存。保存不等于验证通过，请在需要时逐项验证（会产生真实调用）。")
            else:
                self._error("保存失败", payload)

        self.host.call("save_one_key", (key, ws), {}, done)

    def _row_payload(self, purpose: str) -> dict[str, Any]:
        spec = purpose_spec(purpose)
        row = self._model_rows[purpose]
        fields: dict[str, Any] = {
            "model": row["model"].text().strip(),
            "api_key": row["key"].text().strip() or None,
        }
        if spec.base_url_editable:
            fields["base_url"] = row["base"].text().strip()
        else:
            combo = row.get("provider")
            provider = str(combo.currentData() or "") if combo is not None else ""
            if provider:
                fields["provider"] = provider
            if purpose == "tts":
                fields["workspace_id"] = self.one_workspace.text().strip()
        if purpose == "embedding" and "dimensions" in row:
            fields["extra"] = {"dimensions": int(row["dimensions"].value())}
        return fields

    def _save_model(self, purpose: str) -> None:
        if not self._ensure_profile_ready():
            return
        spec = purpose_spec(purpose)
        fields = self._row_payload(purpose)
        if not fields["model"]:
            QMessageBox.warning(self, "缺少模型", "请填写模型名称。")
            return
        if not spec.base_url_editable and not fields.get("provider"):
            QMessageBox.warning(self, "缺少服务商", f"请为{spec.label}选择已适配的服务商。")
            return

        def done(payload):
            if payload and payload.get("ok"):
                self._model_rows[purpose]["key"].clear()
                self._status(f"{spec.label} 配置已保存；验证状态已清空。")
            else:
                self._error("保存失败", payload)

        self.host.call("save_manual_model", (purpose,), fields, done)

    def _verify_model(self, purpose: str) -> None:
        if not self._ensure_profile_ready():
            return
        if purpose == "tts" and not self.tts_consent.isChecked():
            QMessageBox.information(self, "尚未授权", "请先允许上传台词和参考音频，再验证语音合成。")
            return
        label = purpose_spec(purpose).label
        answer = QMessageBox.question(
            self, "验证模型（可能计费）",
            f"将使用已保存的配置向服务商发出一次真实的“{label}”请求来验证可用性，可能产生费用。\n"
            "验证前不会自动换服务、模型或密钥。确定继续吗？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def done(payload):
            if payload and payload.get("ok"):
                value = payload.get("value") or {}
                if value.get("ok"):
                    self._status(f"{label} 验证通过。")
                else:
                    QMessageBox.warning(self, "验证未通过", f"{label}：{value.get('message') or '服务未返回可用结果'}")
            else:
                self._error("验证失败", payload)

        self.host.call("verify_model", (purpose,), {}, done)

    def _clear_model_key(self, purpose: str) -> None:
        if not self._ensure_profile_ready():
            return
        label = purpose_spec(purpose).label
        answer = QMessageBox.question(self, "清除密钥", f"确定清除“{label}”已保存的 API Key 吗？")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.host.call("clear_model_key", (purpose,), {}, lambda payload: None if payload and payload.get("ok") else self._error("清除失败", payload))

    def _toggle_auto_read(self, checked: bool) -> None:
        if not self._ensure_profile_ready():
            return
        self.host.call("set_auto_read", (bool(checked),), {}, lambda payload: None if payload and payload.get("ok") else self._error("保存失败", payload))

    def _toggle_tts_consent(self, checked: bool) -> None:
        if not self._ensure_profile_ready():
            return
        if checked:
            answer = QMessageBox.question(
                self, "启用语音合成确认",
                "启用后，每次自动朗读都会把台词与程序提供的参考音频上传到你所选的语音合成服务，可能产生调用费用；"
                "服务商可能临时处理这些文件，本程序不承诺服务商零留存。合成结果仅作可清理缓存。\n\n确定启用吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.tts_consent.blockSignals(True)
                self.tts_consent.setChecked(False)
                self.tts_consent.blockSignals(False)
                return
        self.host.call("set_tts_consent", (bool(checked),), {}, lambda payload: None if payload and payload.get("ok") else self._error("保存失败", payload))

    def _volume_moving(self, value: int) -> None:
        self.volume_label.setText(f"{value}%")
        self.host.set_volume_preview(value / 100.0)

    def _volume_save(self) -> None:
        if not self._ensure_profile_ready():
            return
        value = self.volume.value() / 100.0
        self.host.call("set_volume", (value,), {}, lambda payload: None if payload and payload.get("ok") else self._error("保存失败", payload))

    # ================================================================== 偏好与头像
    def _build_preferences_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        info = QLabel("这里的五项偏好保存后从下一次生成开始生效，聊天、主动发言、动态回复和日记共用同一份当前设定。历史、画像与摘要保留原貌，不会覆盖这里的约定。")
        info.setWordWrap(True)
        info.setObjectName("hintLabel")
        layout.addWidget(info)
        form = QFormLayout()
        self.pref_relationship = QComboBox()
        self.pref_relationship.setEditable(True)
        self.pref_relationship.addItems(["", *RELATIONSHIP_PRESETS])
        self.pref_relationship.setCurrentText("")
        form.addRow("关系", self.pref_relationship)
        self.pref_address = QLineEdit()
        self.pref_address.setPlaceholderText("希望天依怎样称呼你，可留空")
        form.addRow("称呼", self.pref_address)
        self.pref_expression = QComboBox()
        self.pref_expression.setEditable(True)
        self.pref_expression.addItems(["", "活泼可爱", "温柔可人", "文静恬淡"])
        self.pref_expression.setCurrentText("")
        form.addRow("表达风格", self.pref_expression)
        self.pref_personality = QLineEdit()
        self.pref_personality.setPlaceholderText("例如：温柔、耐心、善解人意（用逗号分隔）")
        form.addRow("性格特点", self.pref_personality)
        self.pref_background = QPlainTextEdit()
        self.pref_background.setPlaceholderText("补充双方的相处背景（可留空，每项偏好最多 400 字）")
        self.pref_background.setFixedHeight(90)
        form.addRow("补充背景", self.pref_background)
        layout.addLayout(form)
        save_prefs = QPushButton("保存偏好")
        save_prefs.clicked.connect(self._save_preferences)
        layout.addWidget(save_prefs, 0, Qt.AlignmentFlag.AlignLeft)
        self.pref_status = QLabel("")
        self.pref_status.setObjectName("hintLabel")
        layout.addWidget(self.pref_status)

        avatar_box = QGroupBox("用户头像")
        row = QHBoxLayout(avatar_box)
        self.avatar_preview = QLabel("未设置头像")
        self.avatar_preview.setFixedSize(84, 84)
        self.avatar_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_preview.setStyleSheet("border: 1px solid #e8c8d8; border-radius: 42px; background: #fff4fa; color: #a28395;")
        row.addWidget(self.avatar_preview)
        col = QVBoxLayout()
        self.choose_avatar_btn = QPushButton("选择并裁剪头像…")
        self.choose_avatar_btn.clicked.connect(self._choose_avatar)
        self.reset_avatar_btn = QPushButton("恢复默认头像")
        self.reset_avatar_btn.clicked.connect(self._reset_avatar)
        col.addWidget(self.choose_avatar_btn)
        col.addWidget(self.reset_avatar_btn)
        col.addStretch(1)
        row.addLayout(col)
        row.addStretch(1)
        layout.addWidget(avatar_box)
        layout.addStretch(1)
        self.tabs.addTab(_scroll(page), "偏好与头像")

    def _refresh_preferences(self) -> None:
        prefs = self.host.boot.get("preferences") or {}
        self.pref_relationship.setCurrentText(str(prefs.get("relationship") or ""))
        self.pref_address.setText(str(prefs.get("address") or ""))
        self.pref_expression.setCurrentText(str(prefs.get("expression") or ""))
        self.pref_personality.setText(str(prefs.get("personality") or ""))
        self.pref_background.setPlainText(str(prefs.get("background") or ""))
        self.refresh_avatar()

    def refresh_avatar(self) -> None:
        avatar = self.host.avatar or {}
        path = str(avatar.get("path") or "")
        pix = QPixmap(path) if avatar.get("configured") and path else QPixmap()
        if not pix.isNull():
            pix = pix.scaled(80, 80, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            self.avatar_preview.setPixmap(pix)
            self.avatar_preview.setText("")
        else:
            self.avatar_preview.setPixmap(QPixmap())
            self.avatar_preview.setText("未设置头像")

    def _save_preferences(self) -> None:
        if not self._ensure_profile_ready():
            return
        patch = {
            "relationship": self.pref_relationship.currentText().strip(),
            "address": self.pref_address.text().strip(),
            "expression": self.pref_expression.currentText().strip(),
            "personality": self.pref_personality.text().strip(),
            "background": self.pref_background.toPlainText().strip(),
        }

        def done(payload):
            if payload and payload.get("ok"):
                self.host.boot["preferences"] = payload.get("value") or patch
                self.pref_status.setText("偏好已保存；下一次生成开始生效。")
            else:
                self._error("保存失败", payload)

        self.host.call("save_preferences", (patch,), {}, done)

    def _choose_avatar(self) -> None:
        if not self._profile_ready():
            self.host.set_status("档案正在切换或载入失败，请稍后再试")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择头像图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not path:
            return
        try:
            image = load_avatar_image(path)
        except AvatarImageError as exc:
            QMessageBox.warning(self, "无法选择头像", str(exc))
            self.host.set_status("头像图片未通过校验：" + str(exc))
            return
        profile_epoch = getattr(self.host, "profile_epoch", None)
        callback_epoch = self._callback_epoch
        crop_dialog = AvatarCropDialog(image, path, self)
        image = None
        try:
            if crop_dialog.exec() != QDialog.DialogCode.Accepted:
                self.host.set_status("已取消头像裁剪，现有头像未改变。")
                return
            if (
                not self._profile_ready()
                or (profile_epoch is not None and getattr(self.host, "profile_epoch", None) != profile_epoch)
                or self._callback_epoch != callback_epoch
            ):
                self.host.set_status("档案已切换，请重新确认")
                return
            crop = crop_dialog.crop_spec()
        finally:
            crop_dialog.release_image()
            crop_dialog.hide()
            crop_dialog.setParent(None)
            try:
                from shiboken6 import delete as delete_qt_object

                delete_qt_object(crop_dialog)
            except Exception:  # noqa: BLE001
                crop_dialog.deleteLater()

        def done(payload):
            if self._callback_epoch != callback_epoch or not self._profile_ready():
                return
            if profile_epoch is not None and getattr(self.host, "profile_epoch", None) != profile_epoch:
                return
            if payload and payload.get("ok"):
                self.host.avatar = payload.get("value") or {}
                self.refresh_avatar()
                self.host.set_status("头像已更新为裁剪后的方形图片。")
            else:
                self._error("设置头像失败", payload)

        self.host.call("set_avatar", (path,), {"crop": crop}, done)

    def _reset_avatar(self) -> None:
        if not self._profile_ready():
            self.host.set_status("档案正在切换或载入失败，请稍后再试")
            return
        profile_epoch = getattr(self.host, "profile_epoch", None)
        callback_epoch = self._callback_epoch

        def done(payload):
            if self._callback_epoch != callback_epoch or not self._profile_ready():
                return
            if profile_epoch is not None and getattr(self.host, "profile_epoch", None) != profile_epoch:
                return
            if payload and payload.get("ok"):
                self.host.avatar = payload.get("value") or {}
                self.refresh_avatar()
            else:
                self._error("恢复默认头像失败", payload)

        self.host.call("reset_avatar", (), {}, done)

    # ================================================================== 主动发言与长期回忆
    def _build_behaviour_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        proactive_box = QGroupBox("主动发言")
        prow = QVBoxLayout(proactive_box)
        self.proactive_check = QCheckBox("允许天依在沉默一段时间后主动找你聊天（默认开启）")
        prow.addWidget(self.proactive_check)
        pnote = QLabel("主动发言使用聊天模型，可能产生费用；驻留托盘时仍可能触发并只提示，不自动出声。关闭后正常回复、动态互动和日记仍独立工作。")
        pnote.setWordWrap(True)
        pnote.setObjectName("hintLabel")
        prow.addWidget(pnote)
        layout.addWidget(proactive_box)
        self.proactive_check.toggled.connect(self._toggle_proactive)

        memory_box = QGroupBox("长期回忆（本地记忆正本 + 向量索引 + 关键词 + 重排）")
        mlayout = QVBoxLayout(memory_box)
        mnote = QLabel(MEMORY_HELP)
        mnote.setWordWrap(True)
        mnote.setObjectName("hintLabel")
        mlayout.addWidget(mnote)
        self.recall_check = QCheckBox("启用长期回忆（未建索引前仍明确显示不可用）")
        mlayout.addWidget(self.recall_check)
        self.memory_status = QLabel("…")
        self.memory_status.setWordWrap(True)
        mlayout.addWidget(self.memory_status)
        self.memory_progress = QLabel("")
        self.memory_progress.setObjectName("hintLabel")
        mlayout.addWidget(self.memory_progress)
        mrow = QHBoxLayout()
        self.build_index_btn = QPushButton("建立/重建索引（可能计费）")
        self.build_index_btn.clicked.connect(self._build_index)
        self.cancel_index_btn = QPushButton("取消建立索引")
        self.cancel_index_btn.clicked.connect(self._cancel_index)
        self.memory_list_btn = QPushButton("查看/管理记忆…")
        self.memory_list_btn.clicked.connect(self._open_memory_list)
        mrow.addWidget(self.build_index_btn)
        mrow.addWidget(self.cancel_index_btn)
        mrow.addWidget(self.memory_list_btn)
        mrow.addStretch(1)
        mlayout.addLayout(mrow)
        layout.addWidget(memory_box)
        layout.addStretch(1)
        self.tabs.addTab(_scroll(page), "主动发言与长期回忆")
        self.recall_check.toggled.connect(self._toggle_recall)

    def _profile_ready(self) -> bool:
        ready = getattr(self.host, "profile_ready", True)
        return bool(ready() if callable(ready) else ready)

    def _ensure_profile_ready(self) -> bool:
        if self._profile_ready():
            return True
        self.host.set_status("档案正在切换或载入失败，请稍后再试")
        return False

    def update_profile_availability(self) -> None:
        ready = self._profile_ready()
        for widget in (
            getattr(self, "import_btn", None),
            getattr(self, "calls_btn", None),
            getattr(self, "choose_avatar_btn", None),
            getattr(self, "reset_avatar_btn", None),
        ):
            if widget is not None:
                widget.setEnabled(ready)
        refresh_history = getattr(self, "refresh_history_btn", None)
        if refresh_history is not None:
            refresh_history.setEnabled(True)
            refresh_history.setText("刷新历史" if ready else "重试载入档案")
            refresh_history.setToolTip(
                "刷新本地历史（只读）：仅重新读取本机历史消息，不调用模型，不影响当前播放与输入草稿"
                if ready
                else "重新请求载入当前档案；载入成功后才恢复历史与聊天操作"
            )
        self.update_memory_ui()

    def invalidate_callbacks(self) -> None:
        """档案切换或重新载入时作废在途界面回调，避免旧任务终态覆盖新状态。"""
        self._callback_epoch += 1
        self._memory_action_seq += 1
        if self.memory_dialog is not None:
            dialog = self.memory_dialog
            self.memory_dialog = None
            invalidate = getattr(dialog, "invalidate", None)
            if callable(invalidate):
                invalidate()
            hide = getattr(dialog, "hide", None)
            if callable(hide):
                hide()
        if hasattr(self, "build_index_btn"):
            self.update_profile_availability()

    def _begin_memory_action(self) -> tuple[int, int, Any]:
        self._memory_action_seq += 1
        return (self._callback_epoch, self._memory_action_seq, getattr(self.host, "profile_epoch", None))

    def _memory_action_current(self, token: tuple[int, int, Any]) -> bool:
        epoch, seq, profile_epoch = token
        if epoch != self._callback_epoch or seq != self._memory_action_seq:
            return False
        return profile_epoch == getattr(self.host, "profile_epoch", None)

    def _refresh_behaviour(self) -> None:
        settings = self.host.boot.get("settings") or {}
        self.proactive_check.blockSignals(True)
        self.proactive_check.setChecked(bool(settings.get("proactive_enabled", True)))
        self.proactive_check.blockSignals(False)
        state = normalize_memory_state(self.host.memory_state or {})
        enabled = bool(state.get("enabled", False))
        self.recall_check.blockSignals(True)
        self.recall_check.setChecked(enabled)
        self.recall_check.blockSignals(False)
        self.update_memory_ui()

    def update_memory_ui(self) -> None:
        state = normalize_memory_state(self.host.memory_state or {})
        st = str(state.get("state") or "disabled")
        live = memory_live(state)
        counts = state.get("counts") or {}
        label = STATE_TEXT.get(st, st)
        reason = str(state.get("reason") or "")
        text = f"状态：{label}" + (f"（{reason}）" if reason and st not in {"ready", "disabled"} else "")
        text += f"\n正本：{counts.get('items', 0)} 条记忆 / {counts.get('chunks', 0)} 个分片"
        indexed = state.get("indexed_chunks")
        pending = state.get("pending_chunks")
        if st == "ready" and indexed is not None:
            text += f"；已向量化 {indexed} 个分片"
            if pending:
                text += f"，新增 {pending} 个分片待下次重建索引补齐（仍可被关键词检索命中）"
        self.memory_status.setText(text)
        progress = state.get("progress") if isinstance(state.get("progress"), dict) else {}
        if live:
            if str(progress.get("status") or "") == "building":
                phase = "补齐新增" if progress.get("phase") == "catch_up" else "稳定快照"
                self.memory_progress.setText(
                    f"正在建立索引：{progress.get('processed', 0)} / {progress.get('total', 0)}（{phase}）"
                )
            else:
                self.memory_progress.setText("正在建立索引…")
        elif str(progress.get("status") or "") == "error":
            self.memory_progress.setText(
                "上次建立未完成：" + str(progress.get("error") or reason or "未知原因")
            )
        elif st == "error":
            self.memory_progress.setText("上次建立未完成：" + str(reason or "未知原因"))
        elif str(progress.get("status") or "") == "ready":
            self.memory_progress.setText("上次建立已完成。")
        else:
            self.memory_progress.setText("")
        ready = self._profile_ready()
        self.cancel_index_btn.setEnabled(bool(live) and ready)
        self.build_index_btn.setEnabled(bool(state.get("enabled")) and not live and ready)
        self.build_index_btn.setToolTip("" if state.get("enabled") else "请先勾选启用长期回忆")
        self.memory_list_btn.setEnabled(ready)

    def refresh_memory_status(self) -> None:
        self._memory_action_seq += 1
        state = normalize_memory_state(self.host.memory_state or {})
        self.recall_check.blockSignals(True)
        self.recall_check.setChecked(bool(state.get("enabled", False)))
        self.recall_check.blockSignals(False)
        self.update_memory_ui()

    def _toggle_proactive(self, checked: bool) -> None:
        if not self._ensure_profile_ready():
            return
        self.host.call("set_proactive", (bool(checked),), {}, lambda payload: None if payload and payload.get("ok") else self._error("保存失败", payload))

    def _toggle_recall(self, checked: bool) -> None:
        if not self._ensure_profile_ready():
            return
        token = self._begin_memory_action()

        def done(payload):
            if not self._memory_action_current(token) or not self._profile_ready():
                return
            if not payload or not payload.get("ok"):
                self._error("保存失败", payload)
                return
            value = payload.get("value") or {}
            apply_snapshot = getattr(self.host, "apply_memory_snapshot", None)
            if callable(apply_snapshot):
                apply_snapshot(value)
            else:
                self.host.memory_state = value
                self.host.refresh_memory()

        self.host.call("set_recall_enabled", (bool(checked),), {}, done)

    def _build_index(self) -> None:
        if not self._ensure_profile_ready():
            return
        state = normalize_memory_state(self.host.memory_state or {})
        if not state.get("enabled"):
            QMessageBox.information(self, "提示", "请先勾选启用长期回忆。")
            return
        if memory_live(state):
            QMessageBox.information(self, "提示", "索引正在建立中，请等待完成或先取消再重试。")
            return
        counts = state.get("counts") or {}
        profile_epoch = getattr(self.host, "profile_epoch", None)
        profile_version = str(getattr(self.host, "applied_profile_version", "") or "")
        callback_epoch = self._callback_epoch
        state_before = dict(state)
        answer = QMessageBox.question(
            self, "确认建立索引（可能计费）",
            f"将把当前个人记忆正本（{counts.get('items', 0)} 条，{counts.get('chunks', 0)} 个分片）"
            "以及建立期间新增的个人记忆发给所选向量化服务，并调用重排服务用于后续召回；可能产生费用。\n"
            "只处理本地个人记忆，不上传曲库，不发送密钥到日志。确定现在建立/重建吗？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if (
            not self._profile_ready()
            or (profile_epoch is not None and getattr(self.host, "profile_epoch", None) != profile_epoch)
            or self._callback_epoch != callback_epoch
        ):
            self.host.set_status("档案已切换，请重新确认")
            self.update_memory_ui()
            return
        current_state = normalize_memory_state(self.host.memory_state or {})
        if (
            not current_state.get("enabled")
            or memory_live(current_state)
            or current_state != state_before
        ):
            self.host.set_status("档案已切换，请重新确认")
            self.update_memory_ui()
            return
        token = self._begin_memory_action()
        mark_pending = getattr(self.host, "mark_memory_build_pending", None)
        if callable(mark_pending):
            mark_pending()

        expected_kwargs = {"expected_profile_version": profile_version} if profile_version else {}
        expected_envelope = profile_version or None

        def done(payload):
            if not self._memory_action_current(token) or not self._profile_ready():
                return
            if payload and payload.get("ok") and (payload.get("value") or {}).get("started"):
                self.memory_progress.setText("已开始后台建立索引，期间可以继续聊天。")
            elif payload and payload.get("ok"):
                self.memory_progress.setText(str((payload.get("value") or {}).get("message") or "索引任务状态未变化"))
            else:
                self._error("无法建立索引", payload)
            self.host.refresh_memory()

        self.host.call(
            "start_build_index", (), expected_kwargs, done,
            expected_profile_version=expected_envelope,
        )

    def _cancel_index(self) -> None:
        if not self._ensure_profile_ready():
            return
        state = normalize_memory_state(self.host.memory_state or {})
        if not memory_live(state):
            self.host.set_status("当前没有正在进行的索引建立任务，无需取消。")
            return
        token = self._begin_memory_action()

        def done(payload):
            if not self._memory_action_current(token) or not self._profile_ready():
                return
            self.host.refresh_memory()

        self.host.call("cancel_build_index", (), {}, done)

    def _open_memory_list(self) -> None:
        from .widgets import MemoryListDialog

        if not self._ensure_profile_ready():
            return
        existing = self.memory_dialog
        if existing is not None and isinstance(existing, MemoryListDialog) and existing.is_live():
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return
        if existing is not None:
            existing.invalidate()
            existing.hide()
            self.memory_dialog = None
        profile_epoch = getattr(self.host, "profile_epoch", None)
        get_epoch: Any = None
        if profile_epoch is not None:
            def _get_epoch() -> Any:
                return getattr(self.host, "profile_epoch", None)

            get_epoch = _get_epoch

        def get_version() -> Any:
            return getattr(self.host, "applied_profile_version", "")

        status = getattr(self.host, "set_status", None)
        dialog = MemoryListDialog(
            self,
            call=self.host.call,
            profile_epoch=get_epoch,
            profile_version=get_version,
            profile_ready=self._profile_ready,
            status=status if callable(status) else None,
        )
        self.memory_dialog = dialog
        dialog.accepted.connect(self.host.refresh_memory)
        dialog.show()

    # ================================================================== 档案与备份
    def _build_archive_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.archive_info = QLabel("…")
        self.archive_info.setWordWrap(True)
        layout.addWidget(self.archive_info)
        import_box = QGroupBox("原项目 v2 完整归档（一次性导入）")
        il = QVBoxLayout(import_box)
        inote = QLabel("只接受原项目第 2 版、范围 all 的完整 ZIP 或目录包，且当前档案必须为空（只保存过模型配置仍可导入）。预览、取消或失败不占用机会；成功导入或恢复过档案后入口关闭。导入与预览不调用模型。")
        inote.setWordWrap(True)
        inote.setObjectName("hintLabel")
        il.addWidget(inote)
        self.import_btn = QPushButton("导入原项目完整包…")
        self.import_btn.clicked.connect(self.host.import_upstream_flow)
        il.addWidget(self.import_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.calls_btn = QPushButton("查看旧通话记录（只读）…")
        self.calls_btn.clicked.connect(self._open_call_records)
        il.addWidget(self.calls_btn, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(import_box)

        lite_box = QGroupBox("Lite 整档备份与恢复")
        ll = QVBoxLayout(lite_box)
        lnote = QLabel("备份包含聊天与轮次、记忆正本、动态及已读、头像、偏好与非敏感设置和关联媒体原件；不包含密钥、朗读缓存、索引、日志与随包资源。恢复前会校验与预览，确认后整档替换当前档案，不合并；恢复失败保留原档案。")
        lnote.setWordWrap(True)
        lnote.setObjectName("hintLabel")
        ll.addWidget(lnote)
        lrow = QHBoxLayout()
        backup_btn = QPushButton("创建整档备份…")
        backup_btn.clicked.connect(self.host.create_backup_flow)
        restore_btn = QPushButton("恢复 Lite 备份…")
        restore_btn.clicked.connect(self.host.restore_lite_flow)
        lrow.addWidget(backup_btn)
        lrow.addWidget(restore_btn)
        lrow.addStretch(1)
        ll.addLayout(lrow)
        layout.addWidget(lite_box)

        history_box = QGroupBox("本地历史")
        hlayout = QVBoxLayout(history_box)
        hnote = QLabel("从本机重新读取当前历史消息，不调用模型，也不会停止或改变正在播放的语音，也不会清空输入框草稿。")
        hnote.setWordWrap(True)
        hnote.setObjectName("hintLabel")
        hlayout.addWidget(hnote)
        hrow = QHBoxLayout()
        self.refresh_history_btn = QPushButton("刷新历史")
        self.refresh_history_btn.setToolTip("刷新本地历史（只读）：仅重新读取本机历史消息，不调用模型，不影响当前播放与输入草稿")
        self.refresh_history_btn.clicked.connect(self._refresh_history)
        hrow.addWidget(self.refresh_history_btn)
        hrow.addStretch(1)
        hlayout.addLayout(hrow)
        layout.addWidget(history_box)
        layout.addStretch(1)
        self.tabs.addTab(_scroll(page), "档案与备份")

    def _open_call_records(self) -> None:
        if not self._ensure_profile_ready():
            return
        handler = getattr(self.host, "open_call_records", None)
        if callable(handler):
            handler()

    def _refresh_history(self) -> None:
        if not self._profile_ready():
            retry = getattr(self.host, "reload_profile", None)
            if callable(retry):
                retry()
            return
        if not self._ensure_profile_ready():
            return
        handler = getattr(self.host, "refresh_local_history", None)
        if callable(handler):
            handler()

    def _refresh_archive(self) -> None:
        boot = self.host.boot or {}
        profile = boot.get("profile") or {}
        paths = boot.get("paths") or {}
        available = bool(profile.get("import_available"))
        self.archive_info.setText(
            f"当前档案：{profile.get('version', '')}\n位置：{paths.get('profile', '')}\n"
            f"原项目导入入口：{'仍可用（档案为空）' if available else '已关闭（已导入/恢复过或已有个人数据）'}"
        )
        self.import_btn.setEnabled(available)

    # ================================================================== 程序运行与说明
    def _build_runtime_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        actions = QHBoxLayout()
        label = QLabel("关闭主窗口时")
        label.setStyleSheet("font-size: 16px;")
        actions.addWidget(label)
        help_btn = QToolButton()
        help_btn.setAccessibleName("关闭主窗口时的说明")
        help_btn.setAutoRaise(True)
        help_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxQuestion))
        help_btn.setIconSize(QSize(20, 20))
        help_btn.clicked.connect(self._show_close_help)
        actions.addWidget(help_btn)
        self.close_action = QComboBox()
        self.close_action.setAccessibleName(label.text())
        label.setBuddy(self.close_action)
        self.close_action.setStyleSheet("font-size: 16px;")
        self.close_action.addItem("驻留系统托盘", False)
        self.close_action.addItem("退出程序", True)
        self.close_action.setCurrentIndex(self.close_action.findData(self.host.quit_on_close))
        self.close_action.currentIndexChanged.connect(
            lambda index: self.host.set_quit_on_close(self.close_action.itemData(index))
        )
        actions.addWidget(self.close_action)
        actions.addStretch(1)
        layout.addLayout(actions)

        cache_box = QGroupBox("缓存管理")
        cl = QHBoxLayout(cache_box)
        self.cache_label = QLabel("正在统计…")
        cl.addWidget(self.cache_label)
        cl.addStretch(1)
        clear_btn = QPushButton("清理朗读缓存")
        clear_btn.clicked.connect(self._clear_cache)
        cl.addWidget(clear_btn)
        layout.addWidget(cache_box)
        note = QLabel("可清理的缓存只包含朗读合成音频；原图、语音原件、头像、聊天、记忆正本、索引都不在清理范围，清除朗读缓存不会损坏原件。")
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        layout.addWidget(note)
        layout.addStretch(1)
        self.tabs.addTab(_scroll(page), "程序运行")

        page = QWidget()
        layout = QVBoxLayout(page)
        help_box = QGroupBox("使用说明")
        hl = QVBoxLayout(help_box)
        help_text = QLabel(
            "1. 首次使用：解压程序后双击启动，可选择空白起步、导入原项目 v2 完整包或恢复 Lite 备份。没有模型密钥也能进入设置和管理数据。\n"
            "2. 模型：推荐在设置→模型与朗读使用百炼一键配置（可按需填写业务空间编号）；也可以逐项手动填写。保存不等于验证；验证会发包并可能计费。密钥仅用 Windows DPAPI 加密保存在本机，换服务地址不会带出旧密钥。\n"
            "3. 聊天：文字直接发送；选图后立即作为一条图片消息发送，图片理解完成后再一起回答。新消息后等待约 1 秒，持续输入延至最后一次打字后约 10 秒；选图最长等待约 60 秒。首段正式显示前新输入可取消未交付生成；首段显示后不能撤销。逐段显示，实际播放完成后才显示下一段，播报失败会保留文字并提示。\n"
            "4. 朗读与点唱：首次开启语音合成会上传参考音频和台词并可能计费。关闭自动朗读不影响点唱、触摸预制音与历史语音回放。歌曲为随包固定曲库，缺少片段时不能唱，也不学习、不下载。\n"
            "5. 主动发言/动态/日记：关闭程序窗口默认驻留托盘并静音，驻留期间仍可能调用模型（只提示不出声）。动态约每 4 分钟检查一次；私密日记按北京时间 22 点且当天正式消息满 50 条尝试一次，未写成仅次日启动/跨零点补试一次，日记不可评论。\n"
            "6. 数据位置：安装根目录下 data/current 指向当前档案，档案在 data/profiles/<版本>/；密钥在 data/secrets；索引与缓存分别在 data/indexes、data/cache；日志在 data/logs。程序不开启任何本地服务端口，不含录音、实时通话、登录或账号入口；导入的旧通话可只读查阅。\n"
            "7. 模型数据去向：聊天/功能/图片/嵌入/重排/TTS 只会发给你所配置的对应服务；导入、预览、查看旧记录与本地播放不调用模型。导入与恢复只使用本地文件。程序不提供自动学习、自动下载、外部采集或自动更新。"
        )
        help_text.setWordWrap(True)
        help_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        help_text.setObjectName("helpLabel")
        hl.addWidget(help_text)
        layout.addWidget(help_box, 1)
        self.tabs.addTab(_scroll(page), "使用说明")

    def refresh_cache(self) -> None:
        if not self._profile_ready():
            return

        def done(payload):
            if payload and payload.get("ok"):
                size = int(payload.get("value") or 0)
                self.cache_label.setText(f"当前朗读缓存占用：{size / 1024 / 1024:.2f} MB" if size >= 1024 * 1024 else f"当前朗读缓存占用：{size / 1024:.1f} KB")

        self.host.call("cache_size", (), {}, done)

    def _clear_cache(self) -> None:
        if not self._ensure_profile_ready():
            return
        answer = QMessageBox.question(self, "清理朗读缓存", "确定清理可重新合成的朗读缓存吗？不会删除原图、语音原件、头像、聊天与记忆正本。")
        if answer != QMessageBox.StandardButton.Yes:
            return

        def done(payload):
            self.refresh_cache()
            if payload and payload.get("ok"):
                freed = int((payload.get("value") or {}).get("freed") or 0)
                self._status(f"已清理朗读缓存 {freed / 1024 / 1024:.2f} MB。")

        self.host.call("clear_cache", (), {}, done)

    # ================================================================== 通用
    def refresh_from_host(self) -> None:
        self.refresh_models()
        self._refresh_preferences()
        self._refresh_behaviour()
        self._refresh_archive()
        self.refresh_cache()
        self.update_profile_availability()

    def _status(self, text: str) -> None:
        self.host.set_status(text)

    def _error(self, title: str, payload: Any) -> None:
        error = str((payload or {}).get("error") or "未知错误")
        QMessageBox.warning(self, title, error)
        self.host.set_status(f"{title}：{error}")
