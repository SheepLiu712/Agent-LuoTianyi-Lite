from __future__ import annotations

import asyncio

import pytest

from luotianyi.core.db import Database
from luotianyi.world.scheduler import Outcome, WorldScheduler


class FakeTask:
    def __init__(self, key: str, outcomes=None, enabled: bool = True) -> None:
        self.key = key
        self.title = key
        self.outcomes = list(outcomes or [Outcome.completed("ok")])
        self._enabled = enabled
        self.calls = 0
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()

    def enabled(self) -> bool:
        return self._enabled

    async def run(self) -> Outcome:
        self.calls += 1
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        item = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(item, Exception):
            raise item
        return item


@pytest.mark.asyncio
async def test_first_start_runs_due_tasks_concurrently_and_same_day_second_start_skips_success(db: Database) -> None:
    day = {"value": "2026-12-20"}
    active = {"count": 0, "peak": 0}

    class ConcurrentTask(FakeTask):
        async def run(self) -> Outcome:
            active["count"] += 1
            active["peak"] = max(active["peak"], active["count"])
            await asyncio.sleep(0.05)
            active["count"] -= 1
            return await super().run()

    a = ConcurrentTask("a")
    b = ConcurrentTask("b")
    c = FakeTask("c", enabled=False)
    scheduler = WorldScheduler(db, [a, b, c], clock=lambda: day["value"])
    results = await scheduler.check_on_startup()
    assert {r["task_key"] for r in results} == {"a", "b"}
    assert a.calls == 1 and b.calls == 1 and c.calls == 0
    assert active["peak"] == 2
    # 同日第二次启动（新调度器实例/进程重启）：成功任务不重复
    scheduler2 = WorldScheduler(db, [a, b, c], clock=lambda: day["value"])
    assert await scheduler2.check_on_startup() == []
    assert a.calls == 1 and b.calls == 1
    # 不调用 check_on_startup 即使日期变化也不会自动触发（无定时器）
    day["value"] = "2026-12-21"
    await asyncio.sleep(0.05)
    assert a.calls == 1 and b.calls == 1
    statuses = {t["key"]: t for t in scheduler.status()["tasks"]}
    assert statuses["a"]["status"] == "pending" and statuses["c"]["status"] == "disabled"


@pytest.mark.asyncio
async def test_failed_task_retried_on_later_start_same_day_success_not_repeated(db: Database) -> None:
    day = "2026-12-20"
    flaky = FakeTask("flaky", [Outcome.failed("网络错误"), Outcome.completed("好了")])
    steady = FakeTask("steady")
    scheduler = WorldScheduler(db, [flaky, steady], clock=lambda: day)
    await scheduler.check_on_startup()
    statuses = {t["key"]: t for t in scheduler.status()["tasks"]}
    assert statuses["flaky"]["status"] == "failed" and "网络错误" in statuses["flaky"]["last_error"]
    assert statuses["steady"]["status"] == "success"
    # 当天后续启动：只重试失败任务
    scheduler_b = WorldScheduler(db, [flaky, steady], clock=lambda: day)
    await scheduler_b.check_on_startup()
    assert flaky.calls == 2 and steady.calls == 1
    statuses = {t["key"]: t for t in scheduler_b.status()["tasks"]}
    assert statuses["flaky"]["status"] == "success" and statuses["flaky"]["attempts"] == 2
    # 再次启动，都成功
    scheduler_c = WorldScheduler(db, [flaky, steady], clock=lambda: day)
    await scheduler_c.check_on_startup()
    assert flaky.calls == 2 and steady.calls == 1


@pytest.mark.asyncio
async def test_exception_failure_and_business_skip_semantics(db: Database) -> None:
    day = "2026-12-20"
    boom = FakeTask("boom", [RuntimeError("炸了")])
    skip = FakeTask("skip", [Outcome.skipped("抽样未中")])
    run_both = FakeTask("run_both", [Outcome.completed("x", n=3)])
    scheduler = WorldScheduler(db, [boom, skip, run_both], clock=lambda: day)
    await scheduler.check_on_startup()
    statuses = {t["key"]: t for t in scheduler.status()["tasks"]}
    assert statuses["boom"]["status"] == "failed" and "RuntimeError" in statuses["boom"]["last_error"]
    # 业务性跳过视为当天完成，不重试
    assert statuses["skip"]["status"] == "success" and statuses["skip"]["outcome"] == "skipped"
    assert statuses["run_both"]["detail"] == {"n": 3}
    scheduler_b = WorldScheduler(db, [boom, skip, run_both], clock=lambda: day)
    await scheduler_b.check_on_startup()
    assert boom.calls == 2 and skip.calls == 1 and run_both.calls == 1


@pytest.mark.asyncio
async def test_crashed_running_row_is_retried(db: Database) -> None:
    day = "2026-12-20"
    db.execute(
        "INSERT INTO world_task_runs(local_date, task_key, status, attempts, started_at) VALUES(?, 't', 'running', 1, ?)",
        (day, "2026-12-20T00:00:00+00:00"),
    )
    task = FakeTask("t")
    scheduler = WorldScheduler(db, [task], clock=lambda: day)
    await scheduler.check_on_startup()
    assert task.calls == 1
    row = db.query_one("SELECT * FROM world_task_runs WHERE local_date=? AND task_key='t'", (day,))
    assert row["status"] == "success" and row["attempts"] == 2


@pytest.mark.asyncio
async def test_manual_run_bypasses_success_and_is_single_flight(db: Database) -> None:
    day = "2026-12-20"
    task = FakeTask("t")
    scheduler = WorldScheduler(db, [task], clock=lambda: day)
    await scheduler.check_on_startup()
    assert task.calls == 1
    await scheduler.manual_run("t")
    assert task.calls == 2
    # 单飞
    task.gate = asyncio.Event()
    first = asyncio.create_task(scheduler.manual_run("t"))
    await task.started.wait()
    await asyncio.sleep(0.01)
    with pytest.raises(RuntimeError, match="正在执行"):
        await scheduler.manual_run("t")
    task.gate.set()
    row = await first
    assert row["status"] == "success" and row["attempts"] == 3
    with pytest.raises(KeyError):
        await scheduler.manual_run("missing")


@pytest.mark.asyncio
async def test_new_day_starts_new_round_and_disabled_manual_rejected(db: Database) -> None:
    day = {"value": "2026-12-20"}
    task = FakeTask("t")
    off = FakeTask("off", enabled=False)
    scheduler = WorldScheduler(db, [task, off], clock=lambda: day["value"])
    await scheduler.check_on_startup()
    day["value"] = "2026-12-21"
    scheduler_b = WorldScheduler(db, [task, off], clock=lambda: day["value"])
    await scheduler_b.check_on_startup()
    assert task.calls == 2
    with pytest.raises(ValueError, match="禁用"):
        await scheduler_b.manual_run("off")


@pytest.mark.asyncio
async def test_check_on_startup_only_checks_once_per_process_instance(db: Database) -> None:
    task = FakeTask("t")
    scheduler = WorldScheduler(db, [task], clock=lambda: "2026-12-20")
    await scheduler.check_on_startup()
    assert await scheduler.check_on_startup() == []
    assert task.calls == 1
    await scheduler.check_on_startup(force=True)
    assert task.calls == 1  # 已 success，不重跑
