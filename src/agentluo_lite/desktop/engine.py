"""后台事件循环线程：在独立线程里装配/驱动 Core，界面只通过排队信号通信。"""

from __future__ import annotations

import asyncio
import inspect
import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from ..core import Core
from ..paths import InstallPaths

log = logging.getLogger(__name__)


class EngineThread(QThread):
    event_received = Signal(dict)
    ready = Signal(dict)
    failed = Signal(str)
    result = Signal(dict)

    def __init__(self, root: Path, *, transport=None, parent: Any = None) -> None:
        super().__init__(parent)
        self.root = Path(root)
        self._transport = transport
        self.loop: asyncio.AbstractEventLoop | None = None
        self.core: Core | None = None
        self._ready_event = asyncio.Event() if False else None
        self._stopping = False

    # ------------------------------------------------------------------ 线程入口
    def run(self) -> None:  # noqa: D401
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        try:
            core = Core(InstallPaths(self.root), transport=self._transport)
            self.core = core
            core.events.subscribe(self._on_event)
            boot = loop.run_until_complete(self._start_core(core))
            self.ready.emit(boot)
            loop.run_forever()
        except Exception as exc:  # noqa: BLE001
            log.exception("后台线程启动失败")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:  # noqa: BLE001
                pass
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass
            self.loop = None

    async def _start_core(self, core: Core) -> dict[str, Any]:
        await core.start()
        return await core.bootstrap()

    async def _on_event(self, event: dict[str, Any]) -> None:
        try:
            self.event_received.emit(event)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 命令投递
    def invoke(self, op_id: str, method: str, args: tuple[Any, ...] = (), kwargs: dict[str, Any] | None = None) -> None:
        loop = self.loop
        core = self.core
        if loop is None or core is None or not loop.is_running():
            self.result.emit({"id": op_id, "ok": False, "error": "后台服务尚未就绪", "error_type": "NotReady"})
            return
        kwargs = kwargs or {}

        async def call() -> None:
            try:
                target = getattr(core, method)
                value = target(*args, **kwargs)
                if inspect.isawaitable(value):
                    value = await value
                self.result.emit({"id": op_id, "ok": True, "value": value})
            except Exception as exc:  # noqa: BLE001
                message = str(exc).strip() or type(exc).__name__
                log.info("命令 %s 失败：%s", method, message)
                self.result.emit({"id": op_id, "ok": False, "error": message, "error_type": type(exc).__name__})

        try:
            asyncio.run_coroutine_threadsafe(call(), loop)
        except RuntimeError as exc:
            self.result.emit({"id": op_id, "ok": False, "error": f"后台循环不可用：{exc}", "error_type": type(exc).__name__})

    def request_shutdown(self) -> None:
        """请求核心有序退出：停止生成/调度、释放资源，然后结束事件循环。"""
        if self._stopping:
            return
        self._stopping = True
        loop, core = self.loop, self.core
        if loop is None or core is None or not loop.is_running():
            return

        async def stop() -> None:
            try:
                await core.shutdown()
            except Exception:  # noqa: BLE001
                log.exception("核心退出时异常")
            finally:
                loop.call_soon(loop.stop)

        try:
            asyncio.run_coroutine_threadsafe(stop(), loop)
        except RuntimeError:
            pass
