"""后台事件循环线程：在独立线程里装配/驱动 Core，界面只通过排队信号通信。"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from agentluo_lite.infrastructure.platform.paths import InstallPaths
from agentluo_lite.runtime.commands import COMMANDS, Command
from agentluo_lite.runtime.core import Core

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
        self._state_lock = threading.Lock()
        self._shutdown_requested = False
        self._startup_complete = False
        self._finished = False
        self._shutdown_event: asyncio.Event | None = None
        self._startup_task: asyncio.Task[dict[str, Any]] | None = None
        self._core_shutdown_task: asyncio.Task[None] | None = None
        self._startup_cancel_sent = False

    @property
    def shutdown_requested(self) -> bool:
        with self._state_lock:
            return self._shutdown_requested

    # ------------------------------------------------------------------ 线程入口
    def run(self) -> None:  # noqa: D401
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        try:
            shutdown_event = asyncio.Event()
            with self._state_lock:
                self._shutdown_event = shutdown_event
                if self._shutdown_requested:
                    shutdown_event.set()
            core = Core(InstallPaths(self.root), transport=self._transport)
            self.core = core
            core.events.subscribe(self._on_event)
            loop.run_until_complete(self._run_engine(core))
        except Exception as exc:  # noqa: BLE001
            log.exception("后台线程启动失败")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            with self._state_lock:
                self._startup_complete = False
                self._finished = True
                self._shutdown_event = None
                self._startup_task = None
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:  # noqa: BLE001
                pass
            self._core_shutdown_task = None
            self._startup_cancel_sent = False
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass
            self.loop = None

    async def _run_engine(self, core: Core) -> None:
        shutdown_event = self._shutdown_event
        if shutdown_event is None:  # pragma: no cover - run() 在任何调用前创建
            raise RuntimeError("引擎退出信号未初始化")
        startup_task = asyncio.create_task(self._start_core(core), name="engine-startup")
        self._startup_task = startup_task
        failure: BaseException | None = None
        try:
            if not (self.shutdown_requested or shutdown_event.is_set()):
                shutdown_waiter = asyncio.create_task(shutdown_event.wait(), name="engine-shutdown-wait")
                try:
                    await asyncio.wait({startup_task, shutdown_waiter}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    if not shutdown_waiter.done():
                        shutdown_waiter.cancel()
                    await asyncio.gather(shutdown_waiter, return_exceptions=True)
                if not (self.shutdown_requested or shutdown_event.is_set()):
                    if not startup_task.cancelled():
                        exc = startup_task.exception()
                        if exc is not None:
                            failure = exc
                        else:
                            boot = startup_task.result()
                            with self._state_lock:
                                should_ready = not self._shutdown_requested
                                if should_ready:
                                    self._startup_complete = True
                            if should_ready:
                                self.ready.emit(boot)
                                await shutdown_event.wait()
        except Exception as exc:  # noqa: BLE001
            failure = exc
        finally:
            await self._finish_engine(core, startup_task)
        if failure is not None and not isinstance(failure, asyncio.CancelledError):
            log.error("后台线程启动失败", exc_info=(type(failure), failure, failure.__traceback__))
            self.failed.emit(f"{type(failure).__name__}: {failure}")

    def _ensure_shutdown_task(self, core: Core) -> asyncio.Task[None]:
        if self._core_shutdown_task is None:
            self._core_shutdown_task = asyncio.create_task(self._core_shutdown(core), name="engine-core-shutdown")
        return self._core_shutdown_task

    def _cancel_startup_once(self, startup_task: asyncio.Task[dict[str, Any]]) -> None:
        if self._startup_cancel_sent or startup_task.done() or startup_task.cancelled():
            return
        self._startup_cancel_sent = True
        startup_task.cancel()

    def _on_shutdown_request(self) -> None:
        """在事件循环线程内尽快启动 Core 退出静默并取消启动任务，只执行一次。"""
        event = self._shutdown_event
        if event is not None:
            event.set()
        core = self.core
        startup_task = self._startup_task
        if startup_task is not None and core is not None:
            self._ensure_shutdown_task(core)
        if startup_task is not None:
            self._cancel_startup_once(startup_task)

    async def _finish_engine(self, core: Core, startup_task: asyncio.Task[dict[str, Any]]) -> None:
        """单次持有 Core.shutdown 与 startup 取消/排空；启动失败、挂起退出和正常运行都走这里。"""
        shutdown_task = self._ensure_shutdown_task(core)
        self._cancel_startup_once(startup_task)
        startup_result, shutdown_result = await asyncio.gather(startup_task, shutdown_task, return_exceptions=True)
        if isinstance(startup_result, BaseException) and not isinstance(startup_result, asyncio.CancelledError):
            log.warning("启动任务在退出时异常结束：%s", type(startup_result).__name__)
        if isinstance(shutdown_result, BaseException) and not isinstance(shutdown_result, asyncio.CancelledError):
            log.error("核心退出时异常：%s", type(shutdown_result).__name__)

    async def _core_shutdown(self, core: Core) -> None:
        try:
            await core.shutdown()
        except Exception:  # noqa: BLE001
            log.exception("核心退出时异常")

    async def _start_core(self, core: Core) -> dict[str, Any]:
        await core.start()
        return await core.bootstrap()

    async def _on_event(self, event: dict[str, Any]) -> None:
        try:
            self.event_received.emit(event)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 命令投递
    def invoke(
        self,
        op_id: str,
        method: Command,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        expected_profile_version: str | None = None,
    ) -> None:
        loop = self.loop
        core = self.core
        if loop is None or core is None or not loop.is_running():
            self.result.emit({"id": op_id, "ok": False, "error": "后台服务尚未就绪", "error_type": "NotReady"})
            return
        kwargs = kwargs or {}

        async def call() -> None:
            try:
                # 在真正调度到核心前检查档案版本，检查与 target 调用之间没有 await。
                if expected_profile_version is not None and core.profile.version != expected_profile_version:
                    self.result.emit(
                        {
                            "id": op_id,
                            "ok": False,
                            "error": "档案已切换，操作已取消",
                            "error_type": "ProfileChanged",
                        }
                    )
                    return
                target = COMMANDS[method]
                value = target(core, *args, **kwargs)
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
        """请求核心有序退出；启动期间也立即唤醒退出处理并取消/排空启动，重复请求幂等。"""
        with self._state_lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True
            if self._finished:
                return
            loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._on_shutdown_request)
        except RuntimeError:
            pass
