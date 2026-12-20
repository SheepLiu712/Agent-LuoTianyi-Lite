from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..core.db import Database
from ..core.events import EventBus
from ..core.timeutil import local_date_str, now_iso

log = logging.getLogger(__name__)


@dataclass
class Outcome:
    """任务结果。status: success（完成，可含业务性 skipped）/ failed（当天可重试）。"""

    status: str  # "success" | "failed"
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    outcome: str = ""  # "completed" | "skipped" | "failed"

    def __post_init__(self) -> None:
        if self.status not in {"success", "failed"}:
            raise ValueError("Outcome.status 只能是 success 或 failed")
        if not self.outcome:
            self.outcome = "failed" if self.status == "failed" else "completed"

    @classmethod
    def completed(cls, message: str = "", **detail: Any) -> "Outcome":
        return cls(status="success", message=message, detail=detail, outcome="completed")

    @classmethod
    def skipped(cls, message: str = "", **detail: Any) -> "Outcome":
        """业务性跳过（例如抽样未中、无待处理事项）：当天视为已完成，不重试。"""
        return cls(status="success", message=message, detail=detail, outcome="skipped")

    @classmethod
    def failed(cls, message: str = "", **detail: Any) -> "Outcome":
        return cls(status="failed", message=message, detail=detail, outcome="failed")


class WorldTask(Protocol):
    key: str

    def enabled(self) -> bool: ...

    async def run(self) -> Outcome: ...


class WorldScheduler:
    """首次启动调度器：仅由 App 在启动时调用一次 check_on_startup；不注册任何定时器/跨日监听。"""

    def __init__(
        self,
        db: Database,
        tasks: list[WorldTask],
        *,
        events: EventBus | None = None,
        timezone: str | None = "Asia/Shanghai",
        clock=None,
    ) -> None:
        self.db = db
        self.tasks = {task.key: task for task in tasks}
        self.events = events
        self.timezone = timezone
        self._clock = clock or (lambda: local_date_str(timezone))
        self._running: dict[str, asyncio.Task] = {}
        self._startup_checked = False

    def today(self) -> str:
        return str(self._clock())

    def _row(self, local_date: str, key: str) -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM world_task_runs WHERE local_date=? AND task_key=?", (local_date, key)
        )

    async def check_on_startup(self, *, force: bool = False) -> list[dict[str, Any]]:
        """进程启动时调用一次：并发执行当天尚未成功（或上次失败/崩溃）的已启用任务。"""
        if self._startup_checked and not force:
            return []
        self._startup_checked = True
        day = self.today()
        selected: list[str] = []
        for key, task in self.tasks.items():
            if not _safe_enabled(task):
                continue
            row = self._row(day, key)
            if row is not None and row["status"] == "success":
                continue
            selected.append(key)
        if not selected:
            return []
        results = await asyncio.gather(*(self._execute(key, day, manual=False) for key in selected), return_exceptions=True)
        final: list[dict[str, Any]] = []
        for key, result in zip(selected, results):
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                log.exception("世界任务 %s 调度异常", key, exc_info=result)
            row = self._row(day, key)
            if row:
                final.append(row)
        return final

    async def manual_run(self, key: str, *, day: str | None = None) -> dict[str, Any]:
        """手动立即刷新：绕过当日 success 状态，单飞执行并更新当天记录。"""
        if key not in self.tasks:
            raise KeyError(f"未知世界任务：{key}")
        task = self.tasks[key]
        if not _safe_enabled(task):
            raise ValueError(f"世界任务已禁用：{key}")
        return await self._execute(key, day or self.today(), manual=True)

    async def _execute(self, key: str, day: str, *, manual: bool) -> dict[str, Any]:
        existing_task = self._running.get(key)
        if existing_task is not None and not existing_task.done():
            if manual:
                raise RuntimeError(f"任务正在执行中：{key}")
            await asyncio.shield(existing_task)
            return self._row(day, key) or {}
        task = asyncio.create_task(self._run_and_record(key, day), name=f"world-task-{key}")
        self._running[key] = task
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            task.cancel()
            raise
        finally:
            if self._running.get(key) is task and task.done():
                self._running.pop(key, None)
        return self._row(day, key) or {}

    async def _run_and_record(self, key: str, day: str) -> None:
        task = self.tasks[key]
        started = now_iso()
        previous = self._row(day, key)
        attempts = int(previous["attempts"]) if previous else 0
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO world_task_runs(local_date, task_key, status, attempts, last_error, started_at, finished_at, detail_json, outcome) "
                "VALUES (?, ?, 'running', ?, NULL, ?, NULL, '{}', NULL) "
                "ON CONFLICT(local_date, task_key) DO UPDATE SET status='running', attempts=attempts+1, last_error=NULL, "
                "started_at=excluded.started_at, finished_at=NULL, detail_json='{}', outcome=NULL",
                (day, key, attempts + 1, started),
            )
        if self.events:
            await self.events.emit("world.task_started", task_key=key, local_date=day)
        try:
            outcome = await task.run()
            if not isinstance(outcome, Outcome):
                raise TypeError("世界任务必须返回 Outcome")
        except asyncio.CancelledError:
            self._finish(day, key, "failed", "任务被中断", {}, "failed")
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("世界任务 %s 执行失败", key)
            outcome = Outcome.failed(f"{type(exc).__name__}: {exc}")
        message = outcome.message if outcome.status == "failed" else ""
        self._finish(day, key, outcome.status, message, outcome.detail, outcome.outcome)
        if self.events:
            await self.events.emit(
                "world.task_finished",
                task_key=key,
                local_date=day,
                status=outcome.status,
                outcome=outcome.outcome,
                message=outcome.message,
                detail=outcome.detail,
            )

    def _finish(self, day: str, key: str, status: str, error: str | None, detail: dict[str, Any], outcome: str) -> None:
        try:
            payload = json.dumps(detail or {}, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            payload = "{}"
        with self.db.transaction():
            self.db.execute(
                "UPDATE world_task_runs SET status=?, last_error=?, finished_at=?, detail_json=?, outcome=? "
                "WHERE local_date=? AND task_key=?",
                (status, (error or "")[:500] or None, now_iso(), payload, outcome, day, key),
            )

    def status(self) -> dict[str, Any]:
        day = self.today()
        rows = {row["task_key"]: row for row in self.db.query("SELECT * FROM world_task_runs WHERE local_date=?", (day,))}
        items: list[dict[str, Any]] = []
        for key, task in self.tasks.items():
            row = rows.get(key)
            running = key in self._running and not self._running[key].done()
            enabled = _safe_enabled(task)
            detail: dict[str, Any] = {}
            if row and row.get("detail_json"):
                try:
                    detail = json.loads(row["detail_json"])
                except ValueError:
                    detail = {}
            items.append(
                {
                    "key": key,
                    "title": getattr(task, "title", key),
                    "enabled": enabled,
                    "running": running,
                    "local_date": day,
                    "status": "running" if running else (row["status"] if row else ("disabled" if not enabled else "pending")),
                    "outcome": row.get("outcome") if row else None,
                    "attempts": row["attempts"] if row else 0,
                    "last_error": row.get("last_error") if row else None,
                    "started_at": row.get("started_at") if row else None,
                    "finished_at": row.get("finished_at") if row else None,
                    "detail": detail,
                }
            )
        return {"local_date": day, "tasks": items}

    async def shutdown(self) -> None:
        tasks = [task for task in self._running.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._running.clear()


def _safe_enabled(task: WorldTask) -> bool:
    try:
        return bool(task.enabled())
    except Exception:  # noqa: BLE001
        return False

