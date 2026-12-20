from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFile, QIODevice, QLockFile, QObject, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QMessageBox, QSplitter, QSystemTrayIcon, QWidget, QVBoxLayout

from ..app_paths import AppPaths
from .audio import AudioPlayer, SoundDeviceCallAudio
from .bridge import Bridge, EngineThread

log = logging.getLogger(__name__)

LIVE2D_EXPRESSION_MAP = {
    "微笑脸": "normal",
    "生气脸": "angry",
    "呆呆脸": "dumb",
    "害怕脸": "fear",
    "难过脸": "sad",
    "温柔脸": "ease",
    "喜欢脸": "like",
    "卖萌": "moemoe",
    "唱歌": "sing",
}


def _qwebchannel_source() -> str:
    handle = QFile(":/qtwebchannel/qwebchannel.js")
    if not handle.open(QIODevice.OpenModeFlag.ReadOnly):
        return ""
    try:
        return bytes(handle.readAll()).decode("utf-8")
    finally:
        handle.close()


def _live2d_shim_source() -> str:
    qweb = _qwebchannel_source()
    shim = """
(function(){
  function init() {
    if (typeof QWebChannel === 'undefined' || typeof qt === 'undefined' || !qt.webChannelTransport) {
      setTimeout(init, 30); return;
    }
    new QWebChannel(qt.webChannelTransport, function(channel) {
      window.py = channel.objects.bridge;
      if (!window.ReactNativeWebView) {
        window.ReactNativeWebView = { postMessage: function(message) {
          try { if (window.py && window.py.avatar_report) { window.py.avatar_report(String(message)); } } catch (e) {}
        }};
      }
    });
  }
  init();
})();
"""
    return qweb + "\n" + shim


class _WebPage(QWebEnginePage):
    def acceptNavigationRequest(self, url: QUrl, nav_type: QWebEnginePage.NavigationType, is_main_frame: bool) -> bool:  # noqa: N802
        scheme = url.scheme().lower()
        if scheme in {"file", "qrc", "about", "data", "blob"}:
            if scheme == "file":
                try:
                    target = str(Path(url.toLocalFile()).resolve(strict=False)).lower()
                    root = str(Path(__file__).resolve().parent.parent.parent).lower()
                    if not target.startswith(root):
                        return False
                except Exception:  # noqa: BLE001
                    return False
            return True
        if scheme in {"http", "https"}:
            QDesktopServices.openUrl(url)
        return False


class MainWindow(QMainWindow):
    def __init__(self, paths: AppPaths, *, smoke: bool = False, screenshot: str | None = None) -> None:
        super().__init__()
        self.paths = paths
        self.smoke = smoke
        self.screenshot_path = screenshot
        self._quitting = False
        self._ui_ready = False
        self._live2d_loaded = False
        self._bridge_ready = False
        self._config: dict[str, Any] = {}
        self._started = time.time()
        self.setWindowTitle("AgentLuo Lite · 洛天依")
        self.resize(1380, 880)
        self.setWindowIcon(self._make_icon())

        self._profile = QWebEngineProfile("agentluo-lite", self)
        self._profile.setPersistentStoragePath(str(paths.webengine_dir / "storage"))
        self._profile.setCachePath(str(paths.webengine_dir / "cache"))
        self._profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)

        self.bridge = Bridge(paths, self)
        self.channel = QWebChannel(self)
        self.channel.registerObject("bridge", self.bridge)

        self.web_view = QWebEngineView(self)
        self._main_page = _WebPage(self._profile, self.web_view)
        self.web_view.setPage(self._main_page)
        self._setup_page(self._main_page, inject_shim=False)

        self.live2d_view = QWebEngineView(self)
        self._live2d_page = _WebPage(self._profile, self.live2d_view)
        self.live2d_view.setPage(self._live2d_page)
        self._setup_page(self._live2d_page, inject_shim=True)
        self.live2d_view.setMinimumWidth(320)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.addWidget(self.web_view)
        splitter.addWidget(self.live2d_view)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([980, 400])
        self._splitter = splitter
        self.setCentralWidget(splitter)

        self.audio = AudioPlayer(self)
        self.audio.started.connect(self._on_audio_started)
        self.audio.finished.connect(self._on_audio_finished)
        self.audio.failed.connect(self._on_audio_failed)
        self._mouth_timer = QTimer(self)
        self._mouth_timer.setInterval(90)
        self._mouth_timer.timeout.connect(self._mouth_tick)
        self._mouth_phase = 0.0

        self.bridge.event.connect(self._on_engine_event)
        self.bridge.engineReady.connect(self._on_engine_ready)
        self.bridge.engineFailed.connect(self._on_engine_failed)
        self.bridge.live2dVisibilityRequested.connect(self._set_live2d_visible)
        self._setup_tray()

        self._engine_thread = EngineThread(
            paths,
            audio_io=SoundDeviceCallAudio(),
            on_event=self.bridge.forward_event,
            on_ready=self.bridge.on_engine_ready,
            on_failed=self.bridge.on_engine_failed,
        )
        self.bridge.attach(self._engine_thread)
        self._engine_thread.start()

        self._smoke_timer = QTimer(self)
        self._smoke_timer.setInterval(250)
        self._smoke_timer.timeout.connect(self._smoke_poll)
        self._smoke_result: dict[str, Any] = {}

    # ------------------------------------------------------------------ 设置与加载
    def _make_icon(self) -> QIcon:
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#66CCFF"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(4, 4, 56, 56)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(20, 26, 8, 10)
        painter.drawEllipse(36, 26, 8, 10)
        painter.end()
        return QIcon(pixmap)

    def _setup_page(self, page: QWebEnginePage, *, inject_shim: bool) -> None:
        page.setWebChannel(self.channel)
        settings = page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.AutoLoadImages, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        if inject_shim:
            script = QWebEngineScript()
            script.setName("agentluo-bridge-shim")
            script.setSourceCode(_live2d_shim_source())
            script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
            script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
            script.setRunsOnSubFrames(False)
            page.scripts().insert(script)

    def _setup_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self._make_icon(), self)
        tray.setToolTip("AgentLuo Lite · 洛天依")
        menu = QMenu()
        show_action = menu.addAction("显示主窗口")
        show_action.triggered.connect(self._show_from_tray)
        quit_action = menu.addAction("退出")
        quit_action.triggered.connect(self._quit_from_tray)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self._show_from_tray() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        tray.show()
        self.tray = tray

    def _show_from_tray(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self) -> None:
        self._quitting = True
        self.close()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not getattr(self, "_loaded_once", False):
            self._loaded_once = True
            self.web_view.load(QUrl.fromLocalFile(str(self.paths.ui_dir / "index.html")))
            self.live2d_view.load(QUrl.fromLocalFile(str(self.paths.assets_dir / "live2d" / "live2d.html")))

    # ------------------------------------------------------------------ 引擎事件
    def _on_engine_ready(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        self._config = (data.get("config") or {})
        self._apply_ui_config()
        self.bridge.event.emit(json.dumps({"type": "engine.ready", "at": time.time()}, ensure_ascii=False))

    def _on_engine_failed(self, message: str) -> None:
        self.bridge.event.emit(json.dumps({"type": "engine.failed", "error": message}, ensure_ascii=False))
        if self.smoke:
            self._finish_smoke(False, error=message)

    def _apply_ui_config(self) -> None:
        ui = (self._config.get("ui") or {}) if isinstance(self._config, dict) else {}
        self.audio.set_volume(float(ui.get("tts_volume", 1.0) or 1.0))
        self.audio.set_speed(float(ui.get("tts_speed", 1.0) or 1.0))
        live2d_enabled = bool(ui.get("live2d_enabled", True))
        self._set_live2d_visible(live2d_enabled)
        want_top = bool(ui.get("always_on_top", False))
        if want_top != bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint):
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, want_top)
            if want_top and self.isVisible():
                self.show()

    def _set_live2d_visible(self, visible: bool) -> None:
        self.live2d_view.setVisible(bool(visible))

    def _on_engine_event(self, raw: str) -> None:
        try:
            event = json.loads(raw)
        except ValueError:
            return
        kind = event.get("type")
        if kind == "tts.ready":
            self._live2d_apply_expression(event.get("expression") or "微笑脸")
            if self._auto_play():
                self.audio.play_file(event["path"], kind="message")
        elif kind == "tts.preview":
            self.audio.play_file(event["path"], kind="preview")
        elif kind in {"chat.sing", "sing.requested"}:
            if event.get("audio_path"):
                self._live2d_apply_expression("唱歌")
                self.audio.play_file(event["audio_path"], kind="sing", start_ms=int(event.get("start_ms") or 0), end_ms=event.get("end_ms"))
        elif kind == "sing.stop":
            self.audio.stop()
        elif kind == "avatar.react":
            self._live2d_apply_expression(event.get("expression") or "微笑脸")
            if event.get("audio_path"):
                self.audio.play_file(event["audio_path"], kind="message")
        elif kind == "chat.message":
            message = event.get("message") or {}
            if message.get("role") == "assistant" and message.get("expression"):
                self._live2d_apply_expression(message["expression"])
        elif kind == "avatar.message":
            msg = event.get("message") or {}
            if msg.get("type") == "modelLoaded":
                self._live2d_loaded = bool(msg.get("success"))
        elif kind == "call.started":
            self._live2d_run("window.setPresentationMode && window.setPresentationMode('call')")
        elif kind == "call.ended":
            self._live2d_run("window.setPresentationMode && window.setPresentationMode('chat')")
        elif kind == "settings.updated":
            self._config = event.get("config") or self._config
            self._apply_ui_config()

    def _auto_play(self) -> bool:
        ui = self._config.get("ui") or {}
        tts = self._config.get("tts") or {}
        return bool(ui.get("auto_play_tts", True)) and bool(tts.get("auto_play", True))

    def _live2d_run(self, script: str, callback=None) -> None:
        if self.live2d_view.isVisible():
            self.live2d_view.page().runJavaScript(script, 0, callback) if callback else self.live2d_view.page().runJavaScript(script)

    def _live2d_apply_expression(self, label: str) -> None:
        expression_id = LIVE2D_EXPRESSION_MAP.get(label, label if label in set(LIVE2D_EXPRESSION_MAP.values()) else "normal")
        self._live2d_run(f"window.setExpression && window.setExpression('{expression_id}')")

    def _on_audio_started(self, kind: str) -> None:
        if kind in {"message", "sing", "preview"}:
            self._mouth_timer.start()

    def _on_audio_finished(self, kind: str) -> None:
        self._mouth_timer.stop()
        self._live2d_run("window.setMouthOpenY && window.setMouthOpenY(-1)")

    def _on_audio_failed(self, message: str) -> None:
        self._mouth_timer.stop()
        self.bridge.event.emit(json.dumps({"type": "audio.failed", "error": message}, ensure_ascii=False))

    def _mouth_tick(self) -> None:
        import math

        self._mouth_phase += 0.9
        value = max(0.0, min(0.85, 0.45 + 0.35 * math.sin(self._mouth_phase) + 0.1 * math.sin(self._mouth_phase * 2.7)))
        self._live2d_run(f"window.setMouthOpenY && window.setMouthOpenY({value:.3f})")

    # ------------------------------------------------------------------ 冒烟测试
    def start_smoke(self) -> None:
        self._smoke_timer.start()
        self._smoke_deadline = time.time() + 25

    def _smoke_poll(self) -> None:
        if time.time() > self._smoke_deadline:
            self._finish_smoke(False, error="smoke timeout")
            return
        if self.smoke and not self._bridge_ready:
            self.web_view.page().runJavaScript("window.__bridgeReady === true", 0, self._on_bridge_ready_probe)
        if self._bridge_ready and self._live2d_loaded:
            self._smoke_timer.stop()
            self.live2d_view.page().runJavaScript(
                "(function(){ if (typeof window.setExpression === 'function') { window.setExpression('excited'); return 'ok'; } return 'missing'; })()",
                0,
                self._on_expression_result,
            )

    def _on_bridge_ready_probe(self, value: Any) -> None:
        if value is True:
            self._bridge_ready = True

    def _on_expression_result(self, value: Any) -> None:
        self._finish_smoke(value == "ok", expression_result=value, bridge_ready=self._bridge_ready, live2d_loaded=self._live2d_loaded)

    def _finish_smoke(self, ok: bool, **extra: Any) -> None:
        if self._smoke_result:
            return
        self._smoke_result = {"ok": ok, "bridge_ready": self._bridge_ready, "live2d_loaded": self._live2d_loaded, "elapsed_ms": int((time.time() - self._started) * 1000), **extra}
        if self.screenshot_path:
            try:
                self.raise_()
                QApplication.processEvents()
                pixmap = self.grab()
                if pixmap is not None and not pixmap.isNull():
                    Path(self.screenshot_path).parent.mkdir(parents=True, exist_ok=True)
                    pixmap.save(str(self.screenshot_path))
            except Exception as exc:  # noqa: BLE001
                log.info("截图失败：%s", exc)
        self._quitting = True
        print("SMOKE_RESULT " + json.dumps(self._smoke_result, ensure_ascii=False), flush=True)
        QTimer.singleShot(100, self.close)

    # ------------------------------------------------------------------ 关闭
    def closeEvent(self, event) -> None:  # noqa: N802
        ui = (self._config.get("ui") or {}) if isinstance(self._config, dict) else {}
        if not self._quitting and bool(ui.get("close_to_tray", True)) and self.tray is not None:
            event.ignore()
            self.hide()
            return
        self._quitting = True
        try:
            self.audio.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._engine_thread.shutdown(timeout=8)
        except Exception:  # noqa: BLE001
            pass
        if self.tray is not None:
            self.tray.hide()
        try:
            self.web_view.setParent(None)
            self.live2d_view.setParent(None)
            self._main_page.deleteLater()
            self._live2d_page.deleteLater()
            self.web_view.deleteLater()
            self.live2d_view.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        event.accept()


def run_desktop(paths: AppPaths | None = None, *, smoke: bool = False, smoke_timeout: float = 35.0, screenshot: str | None = None) -> int:
    paths = paths or AppPaths.detect().ensure()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("AgentLuo Lite")
    app.setOrganizationName("AgentLuoLite")
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(paths.cache_dir / "instance.lock"))
    lock.setStaleLockTime(0)
    if not smoke and not lock.tryLock(200):
        QMessageBox.information(None, "AgentLuo Lite", "AgentLuo Lite 已经在运行啦～请从系统托盘打开窗口。")
        return 0
    window = MainWindow(paths, smoke=smoke, screenshot=screenshot)
    window.show()
    if smoke:
        window.start_smoke()
        deadline = time.time() + smoke_timeout
        while not window._smoke_result and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        if not window._smoke_result:
            window._finish_smoke(False, error="outer timeout")
            app.processEvents()
        QTimer.singleShot(200, app.quit)
        app.exec()
        return 0 if window._smoke_result.get("ok") else 1
    app.exec()
    try:
        lock.unlock()
    except Exception:  # noqa: BLE001
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AgentLuo Lite 原生桌面端")
    parser.add_argument("--data-dir", default=None, help="覆盖用户数据目录（默认 %%APPDATA%%\\AgentLuo-Lite）")
    parser.add_argument("--smoke", action="store_true", help="启动后执行冒烟检查并自动退出")
    parser.add_argument("--smoke-timeout", type=float, default=35.0)
    parser.add_argument("--screenshot", default=None, help="冒烟完成时保存一张桌面截图（用于人工检查界面）")
    args = parser.parse_args(argv)
    paths = AppPaths.detect(args.data_dir).ensure()
    return run_desktop(paths, smoke=args.smoke, smoke_timeout=args.smoke_timeout, screenshot=args.screenshot)


if __name__ == "__main__":
    raise SystemExit(main())
