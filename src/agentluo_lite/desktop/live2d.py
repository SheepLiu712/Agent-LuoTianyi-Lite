"""原生 Live2D（live2d-py v3）桌面控件：加载仓库随包模型，表情/口型/视线/触摸命中。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, Qt, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget
from PySide6.QtOpenGLWidgets import QOpenGLWidget

log = logging.getLogger(__name__)

MODEL_REL = Path("live2d") / "models" / "luo" / "model.model3.json"
_HIT_GROUP = {
    "头": "头", "脸": "头", "耳机": "头", "辫子": "头",
    "手": "手", "左手": "手", "右手": "手", "袖": "手",
    "身体": "身体", "裙子": "身体",
    "腿": "腿", "左腿": "腿", "右腿": "腿",
}


def prepare_live2d() -> bool:
    """必须在创建 QApplication 之前调用：设置 alpha 缓冲并初始化 live2d-py。"""
    try:
        from PySide6.QtGui import QSurfaceFormat

        fmt = QSurfaceFormat()
        fmt.setAlphaBufferSize(8)
        QSurfaceFormat.setDefaultFormat(fmt)
    except Exception as exc:  # noqa: BLE001
        log.warning("设置 OpenGL 表面格式失败：%s", type(exc).__name__)
    try:
        import live2d.v3 as live2d

        live2d.init()
        live2d.enableLog(False)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("原生 Live2D 初始化失败：%s: %s", type(exc).__name__, exc)
        return False


class TouchRipple(QWidget):
    """用独立透明控件绘制触摸圆环，避免改变模型渲染的 OpenGL 状态。"""

    def __init__(self, parent: QWidget, center: QPointF) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(round(center.x()) - 66, round(center.y()) - 66, 132, 132)
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(400)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.valueChanged.connect(lambda _: self.update())
        self.animation.finished.connect(self.deleteLater)
        self.show()
        self.animation.start()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        progress = self.animation.currentValue()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(133, 136, 230, round(255 * (1 - progress))), 10))
        painter.drawEllipse(QPointF(66, 66), 60 * progress, 60 * progress)
        painter.end()


class Live2DWidget(QOpenGLWidget):
    touched = Signal(str)

    def __init__(self, resources_dir: Path, parent: Any = None) -> None:
        super().__init__(parent)
        self.resources = Path(resources_dir)
        self.background = QPixmap(str(self.resources / "live2d/backgrounds/bg2.jpg"))
        self.model_path = str((self.resources / MODEL_REL).resolve())
        self.model: Any = None
        self.ready = False
        self.error = ""
        self._expression = "微笑脸"
        self._mouth = 0.0
        self._gaze = QPointF()
        self._target = QPointF()
        self._ids: list[str] = []
        self._projection = self._load_projection()
        self._gl = None
        self.setMinimumSize(360, 480)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _load_projection(self) -> dict[str, str]:
        path = self.resources / "live2d" / "interface_config.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return dict(data.get("expression_projection") or {})
        except (OSError, ValueError):
            return {"微笑脸": "normal", "温柔脸": "ease", "喜欢脸": "like", "卖萌": "moemoe"}

    # ------------------------------------------------------------------ GL 生命周期
    def initializeGL(self) -> None:  # noqa: N802
        try:
            import live2d.v3 as live2d
            from OpenGL import GL

            self._gl = GL
            live2d.glInit()
            self.model = live2d.LAppModel()
            self.model.LoadModelJson(self.model_path)
            self.model.SetScale(1.5)
            self.model.SetAutoBlinkEnable(True)
            self.model.SetAutoBreathEnable(True)
            try:
                raw = self.model.GetExpressionIds()
                self._ids = [str(v) for v in (raw or [])]
            except Exception:  # noqa: BLE001
                self._ids = []
            self.ready = True
            self._apply_expression()
            self.startTimer(16)
            log.info("Live2D 模型已加载：%s", Path(self.model_path).name)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.ready = False
            log.warning("Live2D 加载失败：%s", self.error)

    def resizeGL(self, w: int, h: int) -> None:  # noqa: N802
        if self._gl is not None:
            try:
                self._gl.glViewport(0, 0, int(w), int(h))
            except Exception:  # noqa: BLE001
                pass
        if self.model is not None:
            self.model.Resize(int(w), int(h))
            self._target = self._gaze = QPointF()
            self.model.Drag(w / 2, h / 2)

    def paintGL(self) -> None:  # noqa: N802
        if self._gl is not None and self.ready and self.model is not None:
            gl = self._gl
            gl.glClearColor(0.0, 0.0, 0.0, 1.0)
            gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)
            # 随包模型闭嘴为 -1。播放层提供的是归一化开合度，0 表示静音。
            self.model.SetParameterValue("ParamMouthOpenY", 2.0 * self._mouth - 1.0, 1.0)
            self.model.Update()
            # Windows 下透明的 OpenGL 控件会遮住父窗口背景，在同一帧内先画房间再画模型。
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                size = self.background.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
                painter.drawPixmap((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                                   size.width(), size.height(), self.background)
                painter.beginNativePainting()
                self.model.Draw()
                painter.endNativePainting()
            return
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(249, 241, 245))
        painter.setPen(QColor(120, 96, 112))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Live2D 模型暂不可用\n" + (self.error or "请检查图形环境"))
        painter.end()

    def timerEvent(self, event: Any) -> None:  # noqa: N802
        if self.ready and self._gaze != self._target:
            # 与双端版相同，每帧向指针靠近 15%，交给模型联动眼睛、头部和身体。
            delta = self._target - self._gaze
            self._gaze = self._target if QPointF.dotProduct(delta, delta) <= 1 else self._gaze + delta * 0.15
            point = self._gaze + QPointF(self.width() / 2, self.height() / 2)
            self.model.Drag(point.x(), point.y())
        self.update()

    # ------------------------------------------------------------------ 控制
    def set_expression(self, name: str) -> None:
        self._expression = str(name or "微笑脸")
        self._apply_expression()

    def _apply_expression(self) -> None:
        if self.model is None:
            return
        eid = self._projection.get(self._expression, self._expression)
        if self._ids and eid not in self._ids:
            eid = "normal" if "normal" in self._ids else (self._ids[0] if self._ids else eid)
        try:
            self.model.SetExpression(eid)
        except Exception:  # noqa: BLE001
            log.info("设置表情失败：%s", eid)

    def set_mouth(self, level: float) -> None:
        self._mouth = max(0.0, min(1.0, float(level)))

    def expression_ids(self) -> list[str]:
        return list(self._ids)

    # ------------------------------------------------------------------ 鼠标交互
    @staticmethod
    def _area_group(area: str) -> str | None:
        for name, group in _HIT_GROUP.items():
            if area == name or (len(name) > 1 and name in area):
                return group
        if "头" in area or "耳" in area or "辫" in area:
            return "头"
        if "手" in area or "袖" in area:
            return "手"
        if "腿" in area:
            return "腿"
        if "身" in area or "裙" in area:
            return "身体"
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        center = QPointF(self.width() / 2, self.height() / 2)
        self._target = pos - center if self.rect().contains(pos.toPoint()) else QPointF()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._target = QPointF()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            area = self.hit_area(event.position().x(), event.position().y())
            if area:
                TouchRipple(self, event.position())
                self.touched.emit(area)
                event.accept()
                return
        super().mousePressEvent(event)

    def hit_area(self, x: float, y: float) -> str | None:
        if self.model is None or not self.ready:
            return None
        # 随包模型 model3.json 未声明 HitAreas；优先用实测可用的 HitPart 判断点是否落在角色身上，
        # 再按角色在舞台中的固定布局归类到头/手/身体/腿。若未来模型补充了 HitAreas，也继续支持。
        on_model = False
        try:
            parts = self.model.HitPart(float(x), float(y), True)
            on_model = bool(parts)
        except Exception:  # noqa: BLE001
            on_model = True
        names = list(_HIT_GROUP.keys())
        dpr = self.devicePixelRatioF() or 1.0
        scales = [1.0] if abs(dpr - 1.0) < 1e-3 else [1.0, dpr]
        for scale in scales:
            for name in names:
                try:
                    if self.model.HitTest(name, x * scale, y * scale):
                        group = self._area_group(name)
                        if group:
                            return group
                except Exception:  # noqa: BLE001
                    continue
        if not on_model or self.width() <= 0 or self.height() <= 0:
            return None
        nx = (float(x) - self.width() / 2.0) / (self.width() / 2.0)
        ny = float(y) / float(self.height())
        if ny < 0.0 or ny > 0.90 or abs(nx) > 0.95:
            return None
        if ny <= 0.585:
            return "头"
        if ny <= 0.705:
            if abs(nx) >= 0.32:
                return "手"
            return "身体"
        if ny <= 0.86:
            return "腿"
        return None
