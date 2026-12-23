"""只读通话记录查看对话框：仅读取本机导入的旧记录，不拨号、不录音、不调用模型。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

PAGE_SIZE = 20
MAX_RECORD_ID = 256
MAX_CALL_TEXT = 400
MAX_TIME_TEXT = 80


def _bounded_text(value: Any, limit: int) -> str:
    text = "" if value is None else str(value).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _plain_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def format_duration(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "未记录"
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return "未记录"
    if ms < 0:
        return "未记录"
    if ms < 1000:
        return f"{ms} 毫秒"
    seconds = ms / 1000.0
    if seconds >= 60:
        minutes, remain = divmod(int(round(seconds)), 60)
        return f"{minutes} 分 {remain} 秒（{seconds:.1f} 秒）"
    return f"{seconds:.1f} 秒"


def format_result(value: Any) -> str:
    text = _bounded_text(value, MAX_CALL_TEXT)
    return text if text else "未记录（未知）"


def format_summary(value: Any) -> str:
    text = _bounded_text(value, MAX_CALL_TEXT)
    return text if text else "未记录"


def format_time(value: Any) -> str:
    text = _bounded_text(value, MAX_TIME_TEXT)
    return text if text else "未记录"


class CallRecordsDialog(QDialog):
    """导入通话记录只读分页视图。请求按代次隔离，隐藏或切档后旧回调直接丢弃。"""

    def __init__(self, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent or host)
        self.host = host
        self.setWindowTitle("旧通话记录（只读）")
        self.resize(760, 640)
        self.setModal(False)
        self.items: list[dict[str, Any]] = []
        self.cards: list[QFrame] = []
        self._generation = 0
        self._loading = False
        self._has_more = False
        self._total = 0

        root = QVBoxLayout(self)
        note = _plain_label(
            "这里只显示从原项目归档导入的本地通话记录（只读）。程序不会拨号、录音、联网或调用模型；"
            "旧记录可能没有保存结果、时长或概要，缺失字段会如实显示为未记录，不进行猜测。"
        )
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        root.addWidget(note)

        self.status_label = _plain_label("正在读取本地通话记录…")
        self.status_label.setObjectName("hintLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        self.cards_layout = QVBoxLayout(container)
        self.cards_layout.setContentsMargins(2, 2, 2, 2)
        self.cards_layout.setSpacing(8)
        self.empty_label = _plain_label("还没有导入的通话记录。")
        self.empty_label.setObjectName("hintLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setVisible(False)
        self.cards_layout.addWidget(self.empty_label)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(container)
        root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        self.total_label = _plain_label("")
        self.total_label.setObjectName("hintLabel")
        footer.addWidget(self.total_label)
        footer.addStretch(1)
        self.load_more_btn = QPushButton("加载更多")
        self.load_more_btn.setVisible(False)
        self.load_more_btn.clicked.connect(self._load_more)
        footer.addWidget(self.load_more_btn)
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.hide)
        footer.addWidget(self.close_btn)
        root.addLayout(footer)

    # ------------------------------------------------------------------ 请求生命周期
    def _host_profile_ready(self) -> bool:
        ready = getattr(self.host, "profile_ready", True)
        return bool(ready() if callable(ready) else ready)

    def _host_profile_epoch(self) -> Any:
        return getattr(self.host, "profile_epoch", None)

    def invalidate(self) -> None:
        """使所有在途请求失效（隐藏或档案切换时调用）。"""
        self._generation += 1
        self._loading = False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.reload()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.invalidate()
        super().hideEvent(event)

    def reload(self) -> None:
        self.invalidate()
        token = self._generation
        if not self._host_profile_ready():
            self.status_label.setText("档案尚未就绪，请稍后再试。")
            return
        self.items = []
        self._clear_cards()
        self._has_more = False
        self._total = 0
        self.empty_label.setVisible(False)
        self.load_more_btn.setVisible(False)
        self.load_more_btn.setEnabled(False)
        self.total_label.setText("")
        self.status_label.setText("正在读取本地通话记录…")
        self._request(0, token=token)

    def _load_more(self) -> None:
        if self._loading or not self._host_profile_ready():
            return
        token = self._generation
        self._request(len(self.items), token=token)

    def _request(self, offset: int, *, token: int) -> None:
        self._loading = True
        self.load_more_btn.setEnabled(False)
        epoch = self._host_profile_epoch()

        def done(payload: dict[str, Any]) -> None:
            if token != self._generation:
                return
            if not self._host_profile_ready():
                return
            if epoch is not None and self._host_profile_epoch() != epoch:
                return
            self._loading = False
            if not payload or not payload.get("ok"):
                error = str((payload or {}).get("error") or "未知错误")
                self.status_label.setText("读取通话记录失败：" + error)
                self._update_footer()
                return
            value = payload.get("value") or {}
            records = [item for item in (value.get("items") or []) if isinstance(item, dict)]
            for record in records:
                self.items.append(record)
                self._append_card(record)
            try:
                self._total = int(value.get("total") or len(self.items))
            except (TypeError, ValueError):
                self._total = len(self.items)
            self._has_more = bool(value.get("has_more"))
            self.empty_label.setVisible(not self.items)
            self.status_label.setText(
                "只读旧记录，不会拨号、录音或调用模型。" if self.items else "还没有导入的通话记录。"
            )
            self._update_footer()

        try:
            self.host.call("call_records", (), {"offset": int(offset), "limit": PAGE_SIZE}, done)
        except Exception as exc:  # noqa: BLE001
            if token == self._generation:
                self._loading = False
                self.status_label.setText("读取通话记录失败：" + str(exc))
                self._update_footer()

    def _update_footer(self) -> None:
        self.load_more_btn.setEnabled(bool(self._has_more) and not self._loading)
        self.load_more_btn.setVisible(bool(self._has_more))
        if self._total or self.items:
            self.total_label.setText(f"已显示 {len(self.items)} / 共 {self._total} 条旧通话记录")
        else:
            self.total_label.setText("")

    # ------------------------------------------------------------------ 展示
    def _clear_cards(self) -> None:
        for card in self.cards:
            self.cards_layout.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self.cards.clear()

    def _append_card(self, record: dict[str, Any]) -> None:
        card = QFrame()
        card.setObjectName("callRecordCard")
        card.setStyleSheet("#callRecordCard { background: #FFFFFF; border: 1px solid #DBE7F0; border-radius: 10px; }")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)
        raw_record_id = record.get("id")
        record_id = _bounded_text(raw_record_id, MAX_RECORD_ID) if raw_record_id else "未知编号"
        header = _plain_label(
            f"只读记录 #{record_id} · 开始：{format_time(record.get('started_at'))} · 结束：{format_time(record.get('ended_at'))}"
        )
        header.setWordWrap(True)
        header.setStyleSheet("color: #1F3340; font-weight: 600;")
        layout.addWidget(header)
        fields = [
            ("duration", "时长", format_duration(record.get("duration_ms"))),
            ("result", "结果", format_result(record.get("result"))),
            ("summary", "概要", format_summary(record.get("summary"))),
        ]
        labels: dict[str, QLabel] = {}
        for key, title, text in fields:
            label = _plain_label(f"{title}：{text}")
            label.setProperty("field", key)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setStyleSheet("color: #1F3340;")
            labels[key] = label
            layout.addWidget(label)
        card.record_id = record_id  # type: ignore[attr-defined]
        card.labels = labels  # type: ignore[attr-defined]
        self.cards.append(card)
        self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
