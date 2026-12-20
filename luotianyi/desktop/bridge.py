from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QFileDialog

from ..app_paths import AppPaths
from ..core.timeutil import now_iso
from ..engine import Engine
from .audio import RecorderError, SoundDeviceRecorder

log = logging.getLogger(__name__)


class EngineThread(threading.Thread):
    """独立 asyncio 引擎线程；引擎业务不在 Qt 主线程执行。"""

    def __init__(
        self,
        paths: AppPaths,
        *,
        audio_io: Any | None = None,
        on_event=None,
        on_ready=None,
        on_failed=None,
    ) -> None:
        super().__init__(name="agentluo-engine", daemon=True)
        self.paths = paths
        self.audio_io = audio_io
        self.on_event = on_event
        self.on_ready = on_ready
        self.on_failed = on_failed
        self.loop: asyncio.AbstractEventLoop | None = None
        self.engine: Engine | None = None
        self._ready = threading.Event()

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        try:
            engine = Engine(self.paths, speech_audio_io=self.audio_io)
            self.engine = engine
            if self.audio_io is not None and hasattr(self.audio_io, "attach"):
                self.audio_io.attach(loop, engine.call)
            if self.on_event is not None:
                engine.events.subscribe(self.on_event)
            loop.run_until_complete(engine.start())
            self._ready.set()
            if self.on_ready is not None:
                self.on_ready(engine.config.masked_snapshot())
            loop.run_forever()
        except Exception as exc:  # noqa: BLE001
            log.exception("引擎线程启动失败")
            self._ready.set()
            if self.on_failed is not None:
                self.on_failed(f"{type(exc).__name__}: {exc}")
        finally:
            try:
                if self.engine is not None:
                    loop.run_until_complete(self.engine.stop())
            except Exception:  # noqa: BLE001
                log.exception("引擎关闭失败")
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass

    def wait_ready(self, timeout: float = 20.0) -> bool:
        return self._ready.wait(timeout)

    def submit(self, method: str, params: dict[str, Any] | None = None) -> concurrent.futures.Future:
        if self.loop is None or self.engine is None:
            future: concurrent.futures.Future = concurrent.futures.Future()
            future.set_exception(RuntimeError("引擎尚未就绪"))
            return future
        return asyncio.run_coroutine_threadsafe(self.engine.dispatch(method, params or {}), self.loop)

    def shutdown(self, timeout: float = 10.0) -> None:
        loop = self.loop
        if loop is None:
            return

        async def _stop() -> None:
            await asyncio.sleep(0)
            if self.engine is not None:
                await self.engine.stop()
            loop.stop()

        try:
            asyncio.run_coroutine_threadsafe(_stop(), loop)
        except RuntimeError:
            pass
        self.join(timeout)


class Bridge(QObject):
    response = Signal(str, bool, str)
    event = Signal(str)
    engineReady = Signal(str)
    engineFailed = Signal(str)
    live2dVisibilityRequested = Signal(bool)

    def __init__(self, paths: AppPaths, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.paths = paths
        self._recorder = SoundDeviceRecorder()
        self.thread: EngineThread | None = None
        self._initialized = False

    def attach(self, thread: EngineThread) -> None:
        self.thread = thread

    # ------------------------------------------------------------------ 本地原生方法
    def _local(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if method == "dialog.save_file":
            path, _ = QFileDialog.getSaveFileName(
                None, str(params.get("title") or "保存文件"), str(params.get("default_name") or ""), str(params.get("filters") or "所有文件 (*.*)")
            )
            return {"path": path}
        if method == "dialog.open_file":
            path, _ = QFileDialog.getOpenFileName(
                None, str(params.get("title") or "打开文件"), "", str(params.get("filters") or "所有文件 (*.*)")
            )
            return {"path": path}
        if method == "dialog.pick_dir":
            path = QFileDialog.getExistingDirectory(None, str(params.get("title") or "选择目录"))
            return {"path": path}
        if method == "shell.open_path":
            target = str(params.get("path") or "")
            if target:
                QDesktopServices.openUrl(QUrl.fromLocalFile(target))
            return {"ok": True}
        if method == "window.live2d_visible":
            self.live2dVisibilityRequested.emit(bool(params.get("visible")))
            return {"ok": True}
        if method == "voice.start_record":
            try:
                self._recorder.start()
                return {"ok": True}
            except RecorderError as exc:
                return {"ok": False, "error": str(exc)}
        if method == "voice.stop_record":
            try:
                data, duration_ms = self._recorder.stop()
                import base64

                return {"ok": True, "data_base64": base64.b64encode(data).decode("ascii"), "duration_ms": duration_ms, "mime_type": "audio/wav"}
            except RecorderError as exc:
                return {"ok": False, "error": str(exc)}
        if method == "voice.cancel_record":
            self._recorder.cancel()
            return {"ok": True}
        return None

    @Slot(str, str, str)
    def request(self, request_id: str, method: str, params_json: str) -> None:
        try:
            params = json.loads(params_json) if params_json else {}
            if not isinstance(params, dict):
                params = {}
        except ValueError:
            params = {}
        local = self._local(method, params)
        if local is not None:
            self.response.emit(request_id, True, json.dumps(local, ensure_ascii=False))
            return
        if self.thread is None:
            self.response.emit(request_id, False, json.dumps({"error": "引擎尚未就绪"}, ensure_ascii=False))
            return

        def _done(future: concurrent.futures.Future) -> None:
            try:
                result = future.result()
                payload = json.dumps(result, ensure_ascii=False, default=str)
                self.response.emit(request_id, True, payload)
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or type(exc).__name__
                self.response.emit(request_id, False, json.dumps({"error": message[:400]}, ensure_ascii=False))

        try:
            future = self.thread.submit(method, params)
            future.add_done_callback(_done)
        except Exception as exc:  # noqa: BLE001
            self.response.emit(request_id, False, json.dumps({"error": str(exc)}, ensure_ascii=False))

    @Slot(str)
    def avatar_report(self, message: str) -> None:
        try:
            data = json.loads(message) if isinstance(message, str) else {}
        except ValueError:
            data = {"raw": message}
        event = {"type": "avatar.message", "at": now_iso(), "message": data}
        self.event.emit(json.dumps(event, ensure_ascii=False))
        if isinstance(data, dict) and data.get("type") == "touch" and self.thread is not None:
            areas = data.get("touchArea") or data.get("touch_area") or []
            area = areas[0] if areas else "default"
            try:
                self.thread.submit("chat.touch", {"area": area})
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 引擎事件转发
    def forward_event(self, event: dict[str, Any]) -> None:
        try:
            self.event.emit(json.dumps(event, ensure_ascii=False, default=str))
        except Exception:  # noqa: BLE001
            pass

    def on_engine_ready(self, config: dict[str, Any]) -> None:
        self.engineReady.emit(json.dumps({"config": config}, ensure_ascii=False))

    def on_engine_failed(self, message: str) -> None:
        self.engineFailed.emit(message)

