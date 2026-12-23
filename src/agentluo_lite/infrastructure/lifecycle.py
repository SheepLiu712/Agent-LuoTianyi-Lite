"""核心生命周期协调：写入准入闸门、归档独占、身份凭据与工作线程结算。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")


class CoreError(RuntimeError):
    pass


class WorkPermit:
    """一次已准入后台写入/命令的凭证；重复 release 不会重复计数。"""

    __slots__ = ("_gate", "_released")

    def __init__(self, gate: "WriteGate") -> None:
        self._gate = gate
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._gate._release_work()


class WriteGate:
    """暂停新交互/定时写入并等待已准入写入结算；同一时刻只允许一个归档操作。"""

    def __init__(self) -> None:
        self._manual_pause = False
        self._archive_pause = False
        self._shutdown = False
        self._sealed_message = ""
        self._active = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._lock = asyncio.Lock()
        self._pause_epoch = 0
        self._archive_task: asyncio.Task | None = None
        self._archive_done = asyncio.Event()
        self._archive_done.set()

    @property
    def paused(self) -> bool:
        return self._manual_pause or self._archive_pause or self._shutdown or self.sealed

    @property
    def shutdown(self) -> bool:
        return self._shutdown

    @property
    def sealed(self) -> bool:
        return bool(self._sealed_message)

    @property
    def sealed_message(self) -> str:
        return self._sealed_message

    def seal(self, message: str) -> None:
        text = str(message or "档案状态异常，需要重启恢复").strip()
        if not self._sealed_message:
            self._sealed_message = text
        self._pause_epoch += 1

    @property
    def pause_epoch(self) -> int:
        return self._pause_epoch

    @property
    def active_work(self) -> int:
        return self._active

    def begin_shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._pause_epoch += 1

    def set_manual_pause(self, value: bool) -> None:
        value = bool(value)
        if value != self._manual_pause:
            self._manual_pause = value
            self._pause_epoch += 1

    def admit(self) -> WorkPermit | None:
        if self.paused:
            return None
        self._active += 1
        self._idle.clear()
        return WorkPermit(self)

    def track(self) -> WorkPermit | None:
        """跟踪已在执行且允许跨暂停的操作（如取消构建）；关闭后不再接纳。"""
        if self._shutdown or self.sealed:
            return None
        self._active += 1
        self._idle.clear()
        return WorkPermit(self)

    def _release_work(self) -> None:
        if self._active > 0:
            self._active -= 1
        if self._active == 0:
            self._idle.set()

    async def drain(self) -> None:
        while self._active:
            await self._idle.wait()

    @asynccontextmanager
    async def archive_session(self) -> AsyncIterator[None]:
        if self.sealed:
            raise CoreError(self._sealed_message)
        if self._shutdown:
            raise CoreError("程序正在退出")
        if self._lock.locked() or self._archive_pause:
            raise CoreError("正在执行另一个档案操作")
        if self._manual_pause:
            raise CoreError("正在备份或恢复档案，请稍候再试")
        self._archive_pause = True
        self._pause_epoch += 1
        self._archive_task = asyncio.current_task()
        self._archive_done.clear()
        acquired = False
        try:
            await self._lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                self._lock.release()
            self._archive_pause = False
            self._archive_task = None
            self._archive_done.set()
            self._pause_epoch += 1

    async def close_archive_sessions(self) -> None:
        """取消并等待当前归档操作真正退出（含其工作线程结算与清理）。"""
        task = self._archive_task
        if task is None or task is asyncio.current_task():
            return
        if not task.done():
            task.cancel()
        await settle_future_ignoring_cancel(task)
        await self._archive_done.wait()


def start_thread_worker(func: Callable[..., T], /, *args: Any, **kwargs: Any) -> asyncio.Future:
    """在工作线程执行阻塞函数；返回的 Future 只在函数真正返回后完成。"""
    return asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))


async def settle_future_ignoring_cancel(future: asyncio.Future) -> None:
    """等待 Future 真正结束；期间忽略外部取消（不传播子任务异常）。"""
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            if future.done():
                break
            continue
        except BaseException:  # noqa: BLE001
            if future.done():
                break


async def wait_future_settled(future: asyncio.Future) -> None:
    """等待 Future 真正结束；区分外部取消与子任务自身取消。

    子任务自身取消而调用方未被取消时正常返回；调用方在子任务结算前被取消时，
    即使子任务随后以自身取消结束，也要在子任务结束后继续抛出调用方取消。
    """
    if future.done():
        return
    loop = asyncio.get_running_loop()
    completion: asyncio.Future = loop.create_future()

    def _child_done(child: asyncio.Future) -> None:
        if completion.done():
            return
        if child.cancelled():
            completion.cancel()
            return
        exc = child.exception()
        if exc is not None:
            completion.set_exception(exc)
        else:
            completion.set_result(child.result())

    future.add_done_callback(_child_done)
    interrupted = False
    try:
        while not completion.done():
            try:
                await asyncio.shield(completion)
            except asyncio.CancelledError:
                if completion.done():
                    # 子任务自身取消传播到 completion；若此前已有外部取消，在循环后继续抛出。
                    break
                interrupted = True
                continue
            except BaseException:  # noqa: BLE001
                if completion.done():
                    break
    finally:
        try:
            future.remove_done_callback(_child_done)
        except Exception:  # noqa: BLE001
            pass
    if interrupted:
        raise asyncio.CancelledError


async def settle_awaitable(awaitable: Any) -> tuple[bool, BaseException | None]:
    """结算清理协程：外部取消先记下、等待其真正完成；返回 (是否被外部取消, 异常)。"""
    task = asyncio.ensure_future(awaitable)
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                if task.cancelled():
                    break
                interrupted = True
                break
            interrupted = True
            continue
        except BaseException:  # noqa: BLE001
            if task.done():
                break
    exc: BaseException | None = None
    if task.cancelled():
        exc = asyncio.CancelledError()
    elif task.done():
        try:
            exc = task.exception()
        except BaseException as err:  # noqa: BLE001
            exc = err
    return interrupted, exc


async def run_settled(
    func: Callable[..., T],
    /,
    *args: Any,
    on_cancel_result: Callable[[T], None] | None = None,
    track: set[asyncio.Future] | None = None,
    **kwargs: Any,
) -> T:
    """执行工作线程；等待方被取消时，先等线程结算并清理结果，再抛出取消。"""
    worker = start_thread_worker(func, *args, **kwargs)
    if track is not None:
        track.add(worker)
        worker.add_done_callback(track.discard)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await settle_future_ignoring_cancel(worker)
        if worker.done() and not worker.cancelled():
            exc = worker.exception()
            if exc is None and on_cancel_result is not None:
                try:
                    on_cancel_result(worker.result())
                except Exception:  # noqa: BLE001
                    log.warning("取消后清理工作线程结果失败", exc_info=True)
        raise
