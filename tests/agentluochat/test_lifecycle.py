from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path

import pytest

import agentluo_lite.runtime.core as core_module
import agentluo_lite.application.migration as migration_module
from agentluo_lite.runtime.core import CoreError
from agentluo_lite.infrastructure.storage.archive import ArchiveError
from tests.agentluochat.conftest import configure_one_key, make_core, wait_until


def _collect_events(core):
    events = []

    async def listener(event):
        events.append(event)

    core.events.subscribe(listener)
    return events


@pytest.mark.asyncio
async def test_verify_result_discarded_when_key_saved_same_endpoint(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        assert hasattr(core.config, "verification_ticket")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_verify(purpose, *, endpoint=None):
            entered.set()
            await release.wait()
            return True, "连接正常"

        core.client.verify = slow_verify
        events = _collect_events(core)
        old_model = core.config.model_cfg("chat")
        task = asyncio.create_task(core.verify_model("chat"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        await core.save_manual_model(
            "chat", base_url=old_model["base_url"], model=old_model["model"], api_key="sk-new-same-endpoint"
        )
        release.set()
        with pytest.raises(CoreError):
            await asyncio.wait_for(task, timeout=3)
        status = core.models_status()["purposes"]["chat"]
        assert status["verified"] is False
        assert not [event for event in events if event["type"] == "model.verification"]
        assert core._paused is False
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_verify_result_discarded_across_profile_switch_and_pause(paths, backend, tmp_path) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        backup = await core.backup(str(tmp_path / "verify.zip"))
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_verify(purpose, *, endpoint=None):
            entered.set()
            await release.wait()
            return True, "连接正常"

        core.client.verify = slow_verify
        events = _collect_events(core)
        task = asyncio.create_task(core.verify_model("chat"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        preview = await core.preview_archive("lite", backup["path"])
        result = await core.commit_archive(preview["preview_id"], confirm_replace=True)
        assert result["committed"] is True
        release.set()
        with pytest.raises(CoreError):
            await asyncio.wait_for(task, timeout=3)
        assert core.models_status()["purposes"]["chat"]["verified"] is False
        assert not [event for event in events if event["type"] == "model.verification"]

        entered2 = asyncio.Event()
        release2 = asyncio.Event()

        async def slow_verify2(purpose, *, endpoint=None):
            entered2.set()
            await release2.wait()
            return True, "连接正常"

        core.client.verify = slow_verify2
        task2 = asyncio.create_task(core.verify_model("chat"))
        await asyncio.wait_for(entered2.wait(), timeout=2)
        core._paused = True
        release2.set()
        with pytest.raises(CoreError):
            await asyncio.wait_for(task2, timeout=3)
        core._paused = False
        assert core.models_status()["purposes"]["chat"]["verified"] is False
        assert not [event for event in events if event["type"] == "model.verification"]
    finally:
        release.set()
        release2.set()
        core._paused = False
        await core.shutdown()


@pytest.mark.asyncio
async def test_verify_ticket_retired_on_network_error_and_cancel(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        original_discard = core.config.discard_verification
        discarded = []

        def spy(ticket):
            discarded.append(ticket)
            original_discard(ticket)

        core.config.discard_verification = spy
        events = _collect_events(core)

        async def failing_verify(purpose, *, endpoint=None):
            raise RuntimeError("network failure")

        core.client.verify = failing_verify
        with pytest.raises(RuntimeError):
            await core.verify_model("chat")
        assert len(discarded) == 1
        assert core.models_status()["purposes"]["chat"]["verified"] is False

        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_verify(purpose, *, endpoint=None):
            entered.set()
            await release.wait()
            return True, "连接正常"

        core.client.verify = slow_verify
        task = asyncio.create_task(core.verify_model("chat"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=3)
        assert len(discarded) == 2
        assert core.models_status()["purposes"]["chat"]["verified"] is False
        assert not [event for event in events if event["type"] == "model.verification"]
        assert not core.config._tickets
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_verify_result_discarded_on_exit_in_flight(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_verify(purpose, *, endpoint=None):
            entered.set()
            await release.wait()
            return True, "连接正常"

        core.client.verify = slow_verify
        events = _collect_events(core)
        task = asyncio.create_task(core.verify_model("chat"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        await core.shutdown()
        release.set()
        with pytest.raises(CoreError):
            await asyncio.wait_for(task, timeout=3)
        assert not [event for event in events if event["type"] == "model.verification"]
        settings = json.loads(core.profile.settings_file.read_text(encoding="utf-8"))
        assert "chat" not in (settings.get("verification") or {})
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_shutdown_waits_for_active_preview_worker(paths, backend, tmp_path, monkeypatch) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        backup = await core.backup(str(tmp_path / "preview-source.zip"))
        started = threading.Event()
        release = threading.Event()
        original = migration_module.inspect_lite_backup

        def slow_inspect(path):
            started.set()
            assert release.wait(5)
            return original(Path(path))

        monkeypatch.setattr(migration_module, "inspect_lite_backup", slow_inspect)
        preview_task = asyncio.create_task(core.preview_archive("lite", backup["path"]))
        await wait_until(started.is_set, timeout=3)
        shutdown_task = asyncio.create_task(core.shutdown())
        await asyncio.sleep(0.1)
        assert not shutdown_task.done()
        assert core.chat_db.scalar("SELECT COUNT(*) FROM messages") == 0
        release.set()
        with pytest.raises(ArchiveError):
            await asyncio.wait_for(preview_task, timeout=5)
        await asyncio.wait_for(shutdown_task, timeout=5)
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_shutdown_waits_for_memory_write_worker_before_closing_db(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        started = threading.Event()
        release = threading.Event()
        original = core.memory_db.write_item

        def slow_write(*args, **kwargs):
            started.set()
            assert release.wait(5)
            return original(*args, **kwargs)

        core.memory_db.write_item = slow_write
        write_task = asyncio.create_task(
            core.memory.write_item(
                kind="chat", source_type="manual", source_id="shutdown-mem", content="关闭前最后一条记忆。", speaker="user"
            )
        )
        await wait_until(started.is_set, timeout=3)
        shutdown_task = asyncio.create_task(core.shutdown())
        await asyncio.sleep(0.1)
        assert not shutdown_task.done()
        assert core.chat_db.scalar("SELECT COUNT(*) FROM messages") == 0
        release.set()
        item_id, created = await asyncio.wait_for(write_task, timeout=5)
        assert item_id and created is True
        await asyncio.wait_for(shutdown_task, timeout=5)
        con = sqlite3.connect(str(core.profile.memory_db))
        try:
            count = con.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
        finally:
            con.close()
        assert count == 1
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_wait_future_settled_distinguishes_child_and_caller_cancel() -> None:
    from agentluo_lite.infrastructure.lifecycle import wait_future_settled

    child_started = asyncio.Event()
    child_finished = asyncio.Event()

    async def child() -> None:
        child_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            child_finished.set()
            raise

    child_task = asyncio.create_task(child())
    await asyncio.wait_for(child_started.wait(), timeout=2)
    waiter = asyncio.create_task(wait_future_settled(child_task))
    await asyncio.sleep(0)
    waiter.cancel()
    await asyncio.sleep(0.05)
    assert not waiter.done()
    child_task.cancel()
    await wait_until(lambda: child_finished.is_set(), timeout=2)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiter, timeout=3)

    # 子任务自身取消而调用方未取消：等待方正常返回
    child2 = asyncio.create_task(asyncio.Event().wait())
    waiter2 = asyncio.create_task(wait_future_settled(child2))
    await asyncio.sleep(0)
    child2.cancel()
    await asyncio.wait_for(waiter2, timeout=2)


@pytest.mark.asyncio
async def test_restore_cancel_during_old_index_cancel_keeps_old_profile(paths, backend, tmp_path, monkeypatch) -> None:
    core = make_core(paths, backend)
    reset_started = threading.Event()
    release_worker = threading.Event()
    try:
        await configure_one_key(core)
        await core.save_preferences({"address": "恢复前"})
        await core.memory.write_item(
            kind="chat", source_type="manual", source_id="old-index", content="旧档案的记忆。", speaker="user"
        )
        backup = await core.backup(str(tmp_path / "restore-cancel.zip"))
        await core.save_preferences({"address": "当前仍有效"})
        preview = await core.preview_archive("lite", backup["path"])
        await core.set_recall_enabled(True)
        original_reset = core.memory._reset_collection

        def slow_reset(name):
            reset_started.set()
            assert release_worker.wait(5)
            return original_reset(name)

        core.memory._reset_collection = slow_reset
        await core.start_build_index()
        await wait_until(reset_started.is_set, timeout=3)
        old_task = core._index_task
        assert old_task is not None and not old_task.done()
        old_version = core.profile.version
        versions_before = {p.name for p in core.paths.profiles.iterdir()}
        events = _collect_events(core)
        entered_wait = asyncio.Event()
        original_wait = core_module.wait_future_settled

        async def tracking_wait(future):
            if future is old_task:
                entered_wait.set()
            await original_wait(future)

        monkeypatch.setattr(core_module, "wait_future_settled", tracking_wait)
        restore_task = asyncio.create_task(
            core.commit_archive(preview["preview_id"], confirm_replace=True)
        )
        await asyncio.wait_for(entered_wait.wait(), timeout=5)
        restore_task.cancel()
        await asyncio.sleep(0.05)
        assert not restore_task.done(), "caller cancel must wait for old index worker settlement"
        release_worker.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(restore_task, timeout=5)
        assert core.paths.active_version() == old_version
        assert core.profile.version == old_version
        assert core.config.preferences()["address"] == "当前仍有效"
        assert not [event for event in events if event["type"] == "profile.changed"]
        assert {p.name for p in core.paths.profiles.iterdir()} == versions_before
        assert await core.save_preferences({"address": "取消后旧档案仍可用"})
    finally:
        release_worker.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_shutdown_quiesces_chat_before_await_and_suppresses_late_segment(
    paths, backend, tmp_path, monkeypatch
) -> None:
    core = make_core(paths, backend)
    release_stream = asyncio.Event()
    stream_started = asyncio.Event()
    release_preview = threading.Event()
    preview_started = threading.Event()
    try:
        await configure_one_key(core)
        backup = await core.backup(str(tmp_path / "exit-barrier.zip"))
        original_inspect = migration_module.inspect_lite_backup

        def slow_inspect(path):
            preview_started.set()
            assert release_preview.wait(5)
            return original_inspect(Path(path))

        monkeypatch.setattr(migration_module, "inspect_lite_backup", slow_inspect)
        preview_task = asyncio.create_task(core.preview_archive("lite", backup["path"]))
        await wait_until(preview_started.is_set, timeout=3)
        original_stream = core.client.chat_stream

        async def delayed_stream(purpose, messages, **kwargs):
            if purpose == "chat":
                stream_started.set()
                await release_stream.wait()
                yield "[欣喜]退出后的迟到回复片段。"
                return
            async for chunk in original_stream(purpose, messages, **kwargs):
                yield chunk

        core.client.chat_stream = delayed_stream
        await core.start()
        await core.send_text("开始")
        await asyncio.wait_for(stream_started.wait(), timeout=3)
        events = _collect_events(core)
        requests_before = len(backend.requests)
        shutdown_task = asyncio.create_task(core.shutdown())
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()
        release_stream.set()
        await asyncio.sleep(0.15)
        assert core.chat_db.query("SELECT * FROM messages WHERE role='assistant'") == []
        assert not [event for event in events if event["type"] == "present_segment"]
        assert len(backend.requests) == requests_before
        release_preview.set()
        with pytest.raises(ArchiveError):
            await asyncio.wait_for(preview_task, timeout=5)
        await asyncio.wait_for(shutdown_task, timeout=5)
        assert not [event for event in events if event["type"] == "present_segment"]
        assert len(backend.requests) == requests_before
    finally:
        release_stream.set()
        release_preview.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_repeated_shutdown_joins_same_task_and_cancel_close_still_closes_dbs(
    paths, backend
) -> None:
    core = make_core(paths, backend)
    close_started = asyncio.Event()
    close_release = asyncio.Event()

    async def blocked_close():
        close_started.set()
        await close_release.wait()

    core.client.close = blocked_close
    try:
        await configure_one_key(core)
        first = asyncio.create_task(core.shutdown())
        await asyncio.sleep(0.05)
        second = asyncio.create_task(core.shutdown())
        await asyncio.wait_for(close_started.wait(), timeout=3)
        first.cancel()
        await asyncio.sleep(0.05)
        assert not first.done() and not second.done()
        close_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, timeout=5)
        await asyncio.wait_for(second, timeout=5)
        assert core._shutdown_task is not None and core._shutdown_task.done()
        with pytest.raises(Exception):
            core.chat_db.scalar("SELECT COUNT(*) FROM messages")
        with pytest.raises(Exception):
            core.memory_db.scalar("SELECT COUNT(*) FROM memory_items")
    finally:
        close_release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_client_close_self_cancel_does_not_skip_db_close(paths, backend) -> None:
    core = make_core(paths, backend)

    async def cancelled_close():
        raise asyncio.CancelledError

    core.client.close = cancelled_close
    try:
        await configure_one_key(core)
        await asyncio.wait_for(core.shutdown(), timeout=3)
        with pytest.raises(Exception):
            core.chat_db.scalar("SELECT COUNT(*) FROM messages")
        with pytest.raises(Exception):
            core.memory_db.scalar("SELECT COUNT(*) FROM memory_items")
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_backup_packaging_ownership_same_target_restore_and_different_target(
    paths, backend, tmp_path, monkeypatch
) -> None:
    core = make_core(paths, backend)
    target_one = tmp_path / "one.zip"
    package_started = threading.Event()
    package_release = threading.Event()
    package_finished = threading.Event()
    real_package = core_module.package_lite_backup

    def controlled_package(snapshot, target):
        if Path(target) == target_one:
            package_started.set()
            assert package_release.wait(5)
        try:
            return real_package(snapshot, target)
        finally:
            if Path(target) == target_one:
                package_finished.set()

    try:
        await configure_one_key(core)
        await core.save_preferences({"address": "打包前"})
        base_backup = await core.backup(str(tmp_path / "base.zip"))
        original_snapshot = core_module.snapshot_lite_backup
        snapshot_calls = {"n": 0}

        def counting_snapshot(profile):
            snapshot_calls["n"] += 1
            return original_snapshot(profile)

        monkeypatch.setattr(core_module, "snapshot_lite_backup", counting_snapshot)
        monkeypatch.setattr(core_module, "package_lite_backup", controlled_package)
        first = asyncio.create_task(core.backup(str(target_one)))
        await wait_until(package_started.is_set, timeout=3)
        assert snapshot_calls["n"] == 1 and core._paused is False
        alias = tmp_path / "." / "one.zip"
        with pytest.raises(CoreError):
            await core.backup(str(alias))
        assert snapshot_calls["n"] == 1

        second = asyncio.create_task(core.backup(str(tmp_path / "two.zip")))
        second_result = await asyncio.wait_for(second, timeout=5)
        assert Path(second_result["path"]).is_file()
        assert snapshot_calls["n"] == 2

        preview = await core.preview_archive("lite", base_backup["path"])
        restored = await asyncio.wait_for(
            core.commit_archive(preview["preview_id"], confirm_replace=True), timeout=5
        )
        assert restored["committed"] is True
        assert not first.done()
        package_release.set()
        first_result = await asyncio.wait_for(first, timeout=5)
        assert Path(first_result["path"]).is_file() and package_finished.is_set()
    finally:
        package_release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_shutdown_cancels_owned_packaging_and_waits_worker_cleanup(
    paths, backend, tmp_path, monkeypatch
) -> None:
    core = make_core(paths, backend)
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    snapshots: list[str] = []
    target = tmp_path / "pkg.zip"

    def controlled_package(snapshot, target_path):
        snapshots.append(snapshot["tmp_dir"])
        started.set()
        assert release.wait(5)
        finished.set()
        return Path(target_path)

    monkeypatch.setattr(core_module, "package_lite_backup", controlled_package)
    try:
        await configure_one_key(core)
        task = asyncio.create_task(core.backup(str(target)))
        await wait_until(started.is_set, timeout=3)
        assert core._paused is False
        assert snapshots and Path(snapshots[0]).is_dir()
        shutdown_task = asyncio.create_task(core.shutdown())
        await asyncio.sleep(0.1)
        assert not shutdown_task.done() and not task.done()
        assert finished.is_set() is False
        assert core.chat_db.scalar("SELECT COUNT(*) FROM messages") == 0
        release.set()
        await asyncio.wait_for(shutdown_task, timeout=5)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert finished.is_set()
        assert not Path(snapshots[0]).exists()
        assert not target.exists()
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_backup_cancel_during_packaging_held_until_worker_done(
    paths, backend, tmp_path, monkeypatch
) -> None:
    core = make_core(paths, backend)
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    snapshots: list[str] = []
    target = tmp_path / "cancel-packaging.zip"

    def controlled_package(snapshot, target_path):
        snapshots.append(snapshot["tmp_dir"])
        started.set()
        assert release.wait(5)
        finished.set()
        return Path(target_path)

    monkeypatch.setattr(core_module, "package_lite_backup", controlled_package)
    try:
        await configure_one_key(core)
        task = asyncio.create_task(core.backup(str(target)))
        await wait_until(started.is_set, timeout=3)
        task.cancel()
        await asyncio.sleep(0.1)
        assert not task.done() and not finished.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert finished.is_set()
        assert not Path(snapshots[0]).exists()
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_profile_staging_failure_keeps_old_graph_untouched(
    paths, backend, tmp_path, monkeypatch
) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.save_preferences({"address": "原档案"})
        backup = await core.backup(str(tmp_path / "stage-fail.zip"))
        await core.save_preferences({"address": "切换前"})
        preview = await core.preview_archive("lite", backup["path"])
        old_version = core.profile.version
        old_chat = core.chat
        old_db = core.chat_db
        old_client = core.client
        versions_before = {p.name for p in core.paths.profiles.iterdir()}
        original_build = core._build_services
        attempted: list[str] = []

        def flaky_build(profile):
            if profile.version != old_version:
                attempted.append(profile.version)
                raise RuntimeError("injected staging failure")
            return original_build(profile)

        monkeypatch.setattr(core, "_build_services", flaky_build)
        events = _collect_events(core)
        with pytest.raises(RuntimeError):
            await core.commit_archive(preview["preview_id"], confirm_replace=True)
        assert attempted and attempted[0] != old_version
        assert core.paths.active_version() == old_version
        assert core.profile.version == old_version
        assert core.chat is old_chat and core.chat_db is old_db and core.client is old_client
        assert core.config.preferences()["address"] == "切换前"
        assert core.chat_db.scalar("SELECT COUNT(*) FROM messages") == 0
        post = await core.publish_post("旧图仍可写")
        assert post["id"]
        assert {p.name for p in core.paths.profiles.iterdir()} == versions_before
        assert not [event for event in events if event["type"] == "profile.changed"]
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_marker_mutation_then_error_recovers_old_profile(paths, backend, tmp_path, monkeypatch) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.save_preferences({"address": "切换前"})
        backup = await core.backup(str(tmp_path / "marker-fail.zip"))
        preview = await core.preview_archive("lite", backup["path"])
        old_version = core.profile.version
        old_chat = core.chat
        versions_before = {p.name for p in core.paths.profiles.iterdir()}
        original_switch = core.paths.switch_current
        attempted: list[str] = []

        def mutating_failure(version):
            attempted.append(version)
            original_switch(version)
            if version != old_version:
                raise RuntimeError("marker failure after mutation")

        core.paths.switch_current = mutating_failure
        events = _collect_events(core)
        with pytest.raises(RuntimeError):
            await core.commit_archive(preview["preview_id"], confirm_replace=True)
        assert attempted and attempted[0] != old_version
        assert core.paths.active_version() == old_version
        assert core.profile.version == old_version
        assert core.config.preferences()["address"] == "切换前"
        assert core.chat is not old_chat
        post = await core.publish_post("回滚后的旧档案可写")
        assert post["id"]
        assert await core.save_preferences({"address": "回滚后仍有效"})
        assert {p.name for p in core.paths.profiles.iterdir()} == versions_before
        assert not [event for event in events if event["type"] == "profile.changed"]
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_notification_cancel_keeps_committed_identity(paths, backend, tmp_path) -> None:
    core = make_core(paths, backend)
    notify_started = asyncio.Event()
    notify_release = asyncio.Event()
    try:
        await configure_one_key(core)
        await core.save_preferences({"address": "恢复前"})
        backup = await core.backup(str(tmp_path / "notify.zip"))
        await core.save_preferences({"address": "当前"})
        preview = await core.preview_archive("lite", backup["path"])
        old_version = core.profile.version

        async def blocking_listener(event):
            if event["type"] == "profile.changed":
                notify_started.set()
                await notify_release.wait()

        core.events.subscribe(blocking_listener)
        commit_task = asyncio.create_task(
            core.commit_archive(preview["preview_id"], confirm_replace=True)
        )
        await asyncio.wait_for(notify_started.wait(), timeout=5)
        new_version = core.paths.active_version()
        assert new_version != old_version
        assert core.profile.version == new_version
        commit_task.cancel()
        result = await asyncio.wait_for(commit_task, timeout=3)
        assert result["committed"] is True and result["profile_version"] == new_version
        notify_release.set()
        await asyncio.sleep(0.15)
        assert core.paths.active_version() == new_version
        assert core.profile.version == new_version
        assert core.config.preferences()["address"] == "恢复前"
        assert await core.save_preferences({"address": "通知取消后仍为新档案"})
        assert core._lifecycle.sealed is False
    finally:
        notify_release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_marker_restore_failure_seals_gate_with_actionable_error(
    paths, backend, tmp_path
) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.save_preferences({"address": "当前"})
        backup = await core.backup(str(tmp_path / "seal.zip"))
        preview = await core.preview_archive("lite", backup["path"])
        old_version = core.profile.version
        original_switch = core.paths.switch_current
        new_holder: dict[str, str] = {}

        def evil_switch(version):
            if version == old_version:
                raise OSError("cannot restore old marker")
            original_switch(version)
            new_holder["version"] = version
            raise RuntimeError("mutated marker then failed")

        core.paths.switch_current = evil_switch
        events = _collect_events(core)
        with pytest.raises(CoreError) as excinfo:
            await core.commit_archive(preview["preview_id"], confirm_replace=True)
        text = str(excinfo.value)
        assert "重启" in text or "恢复" in text
        assert core._lifecycle.sealed is True
        assert core.paths.active_version() == new_holder["version"]
        with pytest.raises(CoreError) as blocked:
            await core.save_preferences({"address": "密封后不可写"})
        assert "重启" in str(blocked.value) or "恢复" in str(blocked.value)
        with pytest.raises(CoreError):
            await core.publish_post("密封后不可发")
        assert not [event for event in events if event["type"] == "profile.changed"]
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_preview_ids_minimal_bounded_ttl_and_close_during_worker(
    paths, backend, tmp_path, monkeypatch
) -> None:
    core = make_core(paths, backend)
    started = threading.Event()
    release = threading.Event()
    original_inspect = migration_module.inspect_lite_backup
    try:
        await configure_one_key(core)
        backup = await core.backup(str(tmp_path / "preview.zip"))
        monkeypatch.setattr(core_module, "now_iso", lambda: "2026-01-01T00:00:00+00:00")
        first = await core.preview_archive("lite", backup["path"])
        second = await core.preview_archive("lite", backup["path"])
        assert first["preview_id"] != second["preview_id"]
        assert first["preview_id"].startswith("pv-")
        entry = core._previews[first["preview_id"]]
        assert "loaded" not in entry and "members" not in entry
        serialized = json.dumps(entry, ensure_ascii=False)
        assert len(serialized) < 2048
        assert "\\x" not in serialized
        core.close_previews()
        third = await core.preview_archive("lite", backup["path"])
        assert third["preview_id"] not in {first["preview_id"], second["preview_id"]}

        for _ in range(core.PREVIEW_LIMIT + 4):
            await core.preview_archive("lite", backup["path"])
        assert len(core._previews) <= core.PREVIEW_LIMIT
        stale_id, stale_entry = next(iter(core._previews.items()))
        stale_entry["created_monotonic"] = stale_entry["created_monotonic"] - core.PREVIEW_TTL_SECONDS - 1
        await core.preview_archive("lite", backup["path"])
        assert stale_id not in core._previews
        assert len(core._previews) <= core.PREVIEW_LIMIT

        def slow_inspect(path):
            started.set()
            assert release.wait(5)
            return original_inspect(Path(path))

        monkeypatch.setattr(migration_module, "inspect_lite_backup", slow_inspect)
        inflight = asyncio.create_task(core.preview_archive("lite", backup["path"]))
        await wait_until(started.is_set, timeout=3)
        core.close_previews()
        release.set()
        with pytest.raises(ArchiveError):
            await asyncio.wait_for(inflight, timeout=5)
        assert core._previews == {}

        monkeypatch.setattr(migration_module, "inspect_lite_backup", original_inspect)
        preview = await core.preview_archive("lite", backup["path"])
        assert preview["preview_id"] in core._previews
        result = await core.commit_archive(preview["preview_id"], confirm_replace=True)
        assert result["committed"] is True
        assert core._previews == {}
    finally:
        release.set()
        await core.shutdown()


@pytest.mark.asyncio
async def test_upstream_writer_result_propagated_and_failure_keeps_import_opportunity(
    paths, backend, tmp_path, monkeypatch
) -> None:
    from tests.agentluochat.test_archive import make_v2_payload, package_v2

    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        payload, files = make_v2_payload()
        archive_path = package_v2(tmp_path / "upstream.zip", payload, files)
        preview = await core.preview_archive("upstream", str(archive_path))
        old_version = core.profile.version
        original_import = core_module.import_upstream_into_profile

        def failing_import(*args, **kwargs):
            raise sqlite3.OperationalError("injected upstream import failure")

        monkeypatch.setattr(core_module, "import_upstream_into_profile", failing_import)
        with pytest.raises(sqlite3.OperationalError):
            await core.commit_archive(preview["preview_id"])
        assert core.paths.active_version() == old_version
        assert core.profile.version == old_version
        assert core.chat_db.import_available() is True and core.chat_db.has_personal_data() is False
        assert await core.save_preferences({"address": "失败后旧档案仍可用"})

        monkeypatch.setattr(core_module, "import_upstream_into_profile", original_import)
        result = await core.commit_archive(preview["preview_id"])
        assert result["committed"] is True and result["kind"] == "upstream"
        imported = len(core.memory.list_items())
        assert imported > 0
        assert result["memories_imported"] == imported
        assert result["counts"]["conversations"] == 5
        assert result.get("settings") is None
        assert core.chat_db.import_available() is False
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_call_records_read_only_page_contract(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        rows = [
            {
                "id": "call-a", "started_at": "2026-01-02T00:01:00+00:00", "ended_at": "2026-01-02T00:02:00+00:00",
                "duration_ms": 60000, "summary": "概要A", "result": "completed", "read_only": 1,
                "created_at": "2026-01-02T00:03:00+00:00",
            },
            {
                "id": "call-b", "started_at": "2026-01-03T00:01:00+00:00", "ended_at": "2026-01-03T00:02:00+00:00",
                "duration_ms": 61000, "summary": "概要B", "result": "interrupted", "read_only": 1,
                "created_at": "2026-01-03T00:03:00+00:00",
            },
            {
                "id": "call-c", "started_at": "2026-01-03T00:01:00+00:00", "ended_at": "2026-01-03T00:02:30+00:00",
                "duration_ms": 90000, "summary": "概要C", "result": "failed", "read_only": 1,
                "created_at": "2026-01-03T00:03:30+00:00",
            },
        ]
        for row in rows:
            core.chat_db.insert("call_records", row)
        requests_before = len(backend.requests)
        page = await core.call_records(offset=0, limit=2)
        expected_keys = {"id", "started_at", "ended_at", "duration_ms", "result", "summary", "read_only", "created_at"}
        assert page["read_only"] is True and page["total"] == 3 and page["has_more"] is True
        assert [item["id"] for item in page["items"]] == ["call-c", "call-b"]
        assert all(expected_keys <= set(item) for item in page["items"])
        assert page["items"][0]["result"] == "failed"
        assert page["items"][1]["summary"] == "概要B"
        page2 = await core.call_records(offset=2, limit=2)
        assert page2["has_more"] is False and [item["id"] for item in page2["items"]] == ["call-a"]
        default_page = await core.call_records()
        assert default_page["total"] == 3 and default_page["read_only"] is True
        assert len(backend.requests) == requests_before
        assert core.chat_db.scalar("SELECT COUNT(*) FROM call_records") == 3
    finally:
        await core.shutdown()
