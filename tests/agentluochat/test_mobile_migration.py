"""通过手机命令通道验收迁移、整档往返、动态与日记，使用独立档案和离线服务。"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from agentluo_lite.infrastructure.platform.paths import InstallPaths
from tests.agentluochat.conftest import configure_one_key, make_core, wait_until
from tests.agentluochat.test_android_session import host, make_session
from tests.agentluochat.test_archive import make_v2_payload, package_v2


def _phone(tmp_path, resources_template, backend):
    session = make_session(tmp_path / "phone", resources_template, backend)
    stage = tmp_path / "files"
    stage.mkdir(exist_ok=True)
    session.device.filePath = lambda token: str(stage / token)
    session.device.imageUri = lambda path: "content://test/" + Path(path).name
    return session


def _pick(session, source):
    token = str(uuid.uuid4())
    shutil.copyfile(source, session.device.filePath(token))
    return token


async def _request(session, command, *, version=None, **args):
    req = dict(**(version or session.envelope()), op_id=str(uuid.uuid4()), command=command, args=args)
    channel = "configure" if command in host.CONFIGURE else "invoke"
    return await session.request(channel, req)


async def _call(session, command, **args):
    response = await _request(session, command, **args)
    assert response["ok"], response
    return response["result"]


def _png(color):
    buffer = io.BytesIO()
    Image.new("RGB", (48, 36), color).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_import_after_history_deletion_keeps_independent_memory_only(tmp_path, resources_template, backend):
    data, files = make_v2_payload()
    source = data["chat_rounds"][0]
    source["kind"] = "chat_round"
    source["materials_json"] = json.dumps([
        dict(message_id="deleted-user", speaker="user", speaker_id=data["source_user_id"],
             occurred_at=source["occurred_at"], text="已删除的用户消息"),
        dict(message_id="deleted-reply", speaker="character", speaker_id=source["character_id"],
             occurred_at=source["occurred_at"], text="已删除的角色消息"),
    ])
    data["conversations"] = data["conversations"][:1]
    data["call_sessions"] = []
    data["call_maintenance"] = []
    package = package_v2(tmp_path / "cleared.zip", data, files)
    session = _phone(tmp_path, resources_template, backend)
    try:
        preview = await _call(session, "preview_archive", kind="upstream", file=_pick(session, package))
        assert preview["counts"]["conversations"] == 1
        assert "2 条消息" in preview["warnings"][0]
        assert "已删除的" not in str(preview)
        assert preview["warnings"][1:] == data["warnings"]
        await _call(session, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
        snapshot = (await session.attach())["snapshot"]
        assert [row["content"] for row in snapshot["history"]["messages"]] == ["旧消息一"]
        items = session.core.memory.list_items()
        assert any("薄荷味" in row["content"] for row in items)
        assert all("已删除的" not in row["content"] for row in items)
        assert not backend.requests
    finally:
        await session.core.shutdown()


@pytest.mark.asyncio
async def test_mobile_v2_preview_cancel_reselect_and_commit(tmp_path, resources_template, backend):
    session = _phone(tmp_path, resources_template, backend)
    data, files = make_v2_payload()
    for media, content in zip(data["media"], [_png("coral"), backend.tts_audio]):
        files[media["path"]] = content
        media["sha256"] = hashlib.sha256(content).hexdigest()
    source = package_v2(tmp_path / "v2.zip", data, files)
    try:
        assert not (await session.attach())["created"]
        token = _pick(session, source)
        preview = await _call(session, "preview_archive", kind="upstream", file=token)
        assert preview["counts"]["conversations"] == 5 and preview["media_missing"] == 1
        assert "path" not in preview
        await _call(session, "discard_preview", preview_id=preview["preview_id"])
        assert not Path(session.device.filePath(token)).exists() and source.exists()
        expired = await _request(session, "commit_archive", preview_id=preview["preview_id"])
        assert not expired["ok"]
        assert not (await session.attach())["created"]
        old = session.envelope()
        preview = await _call(session, "preview_archive", kind="upstream", file=_pick(session, source))
        result = await _call(session, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
        assert result["committed"] and result["profile_version"] != old["profile_version"]
        state = await session.attach()
        assert state["created"] and not state["snapshot"]["profile"]["import_available"]
        rows = state["snapshot"]["history"]["messages"]
        assert [row["content"] for row in rows] == ["旧消息一", "旧回复一", "[图片]", "[语音消息]"]
        assert all(row["read_only"] for row in rows)
        assert rows[2]["media"]["uri"].startswith("content://") and rows[3]["replay"]
        assert session.core.media.read_bytes("media-aud") == backend.tts_audio
        calls = await _call(session, "call_records")
        assert calls["read_only"] and calls["items"][0]["summary"] == "测试通话概要"
        post = await _call(session, "moment_detail", post_id="post-1")
        assert post["read_only"] and post["comments"][0]["read_only"]
        assert post["images"][0]["uri"] == rows[2]["media"]["uri"]
        assert (await _call(session, "moments_list"))["unread"] == 0
        assert not session.core.moments.pending_for_reply()
        assert not backend.requests
        duplicate = await _request(session, "preview_archive", kind="upstream", file=_pick(session, source))
        assert not duplicate["ok"]
        stale = await _request(session, "publish_post", version=old, content="过期输入")
        assert stale["error"]["code"] == "STALE_PROFILE"
        last = len(session.device.events)
        await session.event(dict(type="moments.updated", profile_version=old["profile_version"]))
        assert len(session.device.events) == last
    finally:
        await session.core.shutdown()


@pytest.mark.asyncio
async def test_windows_phone_windows_round_trip(paths, tmp_path, resources_template, backend):
    desktop = make_core(paths, backend)
    source = tmp_path / "desktop.zip"
    photo = _png("skyblue")
    try:
        await configure_one_key(desktop)
        await desktop.save_preferences({"address": "小雨", "relationship": "家人"})
        await desktop.memory.write_item(kind="chat", source_type="manual", source_id="m1", content="蓝色雨伞。")
        media = desktop.media.save_image_original(photo, "photo.png")
        desktop.chat_db.add_message(id="original", role="user", kind="image", content="[图片]",
                                    media_id=media["id"], status="displayed")
        post = await desktop.publish_post("窗外的雨停了")
        reply, _ = await desktop.moments.publish_agent_reply(post_id=post["id"], content="看见彩虹啦")
        await desktop.backup(str(source))
    finally:
        await desktop.shutdown()

    session = _phone(tmp_path, resources_template, backend)
    mobile_photo = tmp_path / "album.png"
    mobile_photo.write_bytes(_png("yellow"))
    try:
        preview = await _call(session, "preview_archive", kind="lite", file=_pick(session, source))
        await _call(session, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
        state = await session.attach()
        assert state["created"]
        snapshot = state["snapshot"]
        assert not snapshot["models"]["purposes"]["chat"]["ready"]
        assert snapshot["preferences"]["address"] == "小雨"
        assert snapshot["history"]["messages"][0]["media"]["uri"].startswith("content://")
        assert snapshot["moments_unread"] == 1
        assert not backend.requests
        inbox = (await _call(session, "moments_list", include_inbox=True))["inbox"]
        assert len(inbox) == 1
        await _call(session, "mark_read", seen_ids=[inbox[0]["key"]])
        await _call(session, "comment", post_id=post["id"], parent_comment_id=reply["id"], content="真的耶！")
        await _call(session, "save_one_key", api_key="mobile-test-key")
        await _call(session, "save_preferences", patch={"address": "小晴"})
        await _call(session, "set_avatar", file=_pick(session, mobile_photo))
        backend.chat_responses.append("[中性]这张照片好漂亮！")
        addition = await _call(session, "send_image", file=_pick(session, mobile_photo))
        await _call(session, "send_text", text="今天拍的。")
        await wait_until(lambda: any(e["type"] == "round_finished" for e in session.device.events))
        await _call(session, "clear_cache")
        exported = await _call(session, "backup")
        archive = Path(session.device.filePath(exported["export"]))
        with zipfile.ZipFile(archive) as z:
            assert all(not n.startswith(("cache/", "secrets/", "indexes/", "logs/")) for n in z.namelist())
            assert all(b"mobile-test-key" not in z.read(n) for n in z.namelist())
    finally:
        await session.core.shutdown()

    destination = make_core(InstallPaths(tmp_path / "other-pc", resources=resources_template), backend)
    try:
        preview = await destination.preview_archive("lite", str(archive))
        await destination.commit_archive(preview["preview_id"], confirm_replace=True)
        result = await destination.bootstrap()
        assert result["preferences"]["address"] == "小晴" and result["avatar"]["configured"]
        assert not result["models"]["purposes"]["chat"]["ready"]
        assert not result["profile"]["import_available"]
        assert result["moments_unread"] == 0
        assert destination.media.read_bytes(media["id"]) == photo
        assert destination.media.read_bytes(addition["media_id"]) == mobile_photo.read_bytes()
        assert [row["role"] for row in result["history"]["messages"]] == ["user", "user", "user", "assistant"]
        assert any(row["content"] == "蓝色雨伞。" for row in destination.memory.list_items())
        comments = (await destination.moment_detail(post["id"]))["comments"]
        assert comments[-1]["content"] == "真的耶！" and comments[-1]["parent_comment_id"] == reply["id"]
    finally:
        await destination.shutdown()



@pytest.mark.asyncio
async def test_restore_failure_keeps_active_archive(paths, tmp_path, resources_template, backend, monkeypatch):
    import agentluo_lite.runtime.core as runtime

    desktop = make_core(paths, backend)
    source = tmp_path / "source.zip"
    other = tmp_path / "replacement.zip"
    try:
        await desktop.save_preferences({"address": "源档"})
        await desktop.backup(str(source))
        await desktop.save_preferences({"address": "替换包"})
        await desktop.backup(str(other))
    finally:
        await desktop.shutdown()

    session = _phone(tmp_path, resources_template, backend)
    try:
        await _call(session, "create_profile")
        await _call(session, "save_one_key", api_key="keep-after-failed-restore")
        await _call(session, "save_preferences", patch={"address": "旧档"})
        old = session.envelope()
        original_writer = runtime.restore_lite_backup_into_profile

        def disk_full(archive, profile):
            original_writer(archive, profile)
            raise OSError(28, "空间不足")

        for issue in ("unconfirmed", "replacement", "damaged", "disk-full"):
            token = _pick(session, source)
            picked = Path(session.device.filePath(token))
            preview = await _call(session, "preview_archive", kind="lite", file=token)
            with monkeypatch.context() as patch:
                if issue == "replacement":
                    shutil.copyfile(other, picked)
                if issue == "damaged":
                    picked.write_bytes(b"incomplete")
                if issue == "disk-full":
                    patch.setattr(runtime, "restore_lite_backup_into_profile", disk_full)
                failure = await _request(session, "commit_archive", preview_id=preview["preview_id"],
                                         confirm_replace=issue != "unconfirmed")
            assert not failure["ok"] and not picked.exists()
            state = await session.attach()
            assert state["profile_version"] == old["profile_version"]
            assert state["snapshot"]["preferences"]["address"] == "旧档"
            assert state["snapshot"]["models"]["purposes"]["chat"]["ready"]
            assert state["snapshot"]["profile"]["import_available"]

        preview = await _call(session, "preview_archive", kind="lite", file=_pick(session, source))
        await _call(session, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
        assert (await session.attach())["snapshot"]["preferences"]["address"] == "源档"
        assert not backend.requests
    finally:
        await session.core.shutdown()


@pytest.mark.asyncio
async def test_mobile_dynamic_thread_unread_and_private_diary(tmp_path, resources_template, backend):
    session = _phone(tmp_path, resources_template, backend)
    try:
        await _call(session, "create_profile")
        await _call(session, "save_one_key", api_key="mobile-test-key")
        await _call(session, "save_preferences", patch={"address": "小晴", "relationship": "家人"})
        post = await _call(session, "publish_post", content="彩虹像长长的糖。")
        backend.function_responses.append(json.dumps({"should_reply": True, "reply": "是什么味道的呀？"}))
        assert (await session.core.dynamic.run_once())["replied"] == 1
        first = (await _call(session, "moment_detail", post_id=post["id"]))["comments"][0]
        assert first["author_type"] == "agent" and "味道" in first["content"]
        visible = await _call(session, "moments_list", include_inbox=True)
        assert visible["unread"] == 1
        nested = await _call(session, "comment", post_id=post["id"], parent_comment_id=first["id"],
                             content="草莓味！")
        backend.function_responses.append(json.dumps({"should_reply": True, "reply": "想吃！"}))
        assert (await session.core.dynamic.run_once())["replied"] == 1
        assert (await session.core.dynamic.run_once())["replied"] == 0
        # 页面拿到旧列表后又有新回复，旧列表的已读回执不应吞掉新消息。
        assert (await _call(session, "mark_read", seen_ids=[visible["inbox"][0]["key"]]))["unread"] == 2
        thread = (await _call(session, "moment_detail", post_id=post["id"]))["comments"]
        assert [c["author_type"] for c in thread] == ["agent", "user", "agent"]
        assert thread[1]["parent_comment_id"] == first["id"] and thread[2]["parent_comment_id"] == nested["id"]
        inbox = (await _call(session, "moments_list", include_inbox=True))["inbox"]
        assert inbox[1]["parent_content"] == "草莓味！" and inbox[1]["content"] == "想吃！"
        assert (await _call(session, "mark_read", seen_ids=[row["key"] for row in inbox]))["unread"] == 0
        assert any(e["type"] == "moments.updated" for e in session.device.events)

        beijing = timezone(timedelta(hours=8))
        session.core.diary._clock = lambda: datetime(2026, 3, 1, 22, 30, tzinfo=beijing)
        for i in range(50):
            if i == 49:
                assert await session.core.diary.on_messages_changed() == []
            session.core.chat_db.add_message(id=f"row-{i}", role="user" if i % 2 else "assistant",
                                             content=f"今天第{i}句", model_content=f"今天第{i}句",
                                             status="displayed", created_at="2026-03-01T20:00:00+08:00")
        backend.function_responses.append("心情：高兴\n正文：小晴今天说彩虹像糖。")
        day = await session.core.diary.on_messages_changed()
        assert day[0]["status"] == "published"
        assert await session.core.diary.check() == []
        diary_id = day[0]["post_id"]
        diary = await _call(session, "moment_detail", post_id=diary_id)
        assert diary["source_type"] == "diary" and not diary["allow_comment"]
        assert not (await _request(session, "comment", post_id=diary_id, content="试图评论日记"))["ok"]
        page = await _call(session, "moments_list", limit=1, include_inbox=True)
        assert page["unread"] == 1 and page["has_more"]
        cursor = page["posts"][0]
        older = await _call(session, "moments_list", limit=1, before=[cursor["created_at"], cursor["id"]])
        assert {cursor["id"], older["posts"][0]["id"]} == {post["id"], diary_id}
        await _call(session, "mark_read", seen_ids=[page["inbox"][0]["key"]])
    finally:
        await session.core.shutdown()

    reopened = _phone(tmp_path, resources_template, backend)
    try:
        assert (await reopened.attach())["snapshot"]["moments_unread"] == 0
        assert len((await _call(reopened, "moment_detail", post_id=post["id"]))["comments"]) == 3
    finally:
        await reopened.core.shutdown()



@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["upstream", "lite"])
async def test_first_import_restart_without_onboarding_marker(kind, paths, tmp_path, resources_template, backend):
    """首次从归档进入时，只依靠已提交的档案判断建档，不要求另写首次启动标记。"""
    source = tmp_path / "initial.zip"
    if kind == "upstream":
        package_v2(source, *make_v2_payload())
    else:
        desktop = make_core(paths, backend)
        try:
            # 没有交互的整档，恢复后也应保留迁移资格已使用的状态。
            await desktop.save_preferences({"address": "刚搬来的朋友"})
            await desktop.backup(str(source))
        finally:
            await desktop.shutdown()

    session = _phone(tmp_path, resources_template, backend)
    try:
        assert not (await session.attach())["created"]
        preview = await _call(session, "preview_archive", kind=kind, file=_pick(session, source))
        committed = await _call(session, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
        assert committed["committed"]
        assert not session.marker.exists()
    finally:
        await session.core.shutdown()

    reopened = _phone(tmp_path, resources_template, backend)
    try:
        state = await reopened.attach()
        assert state["created"] and not reopened.marker.exists()
        assert state["profile_version"] == committed["profile_version"]
        assert not state["snapshot"]["profile"]["import_available"]
        assert reopened.admission() == reopened.device.generation()
        if kind == "lite":
            assert state["snapshot"]["preferences"]["address"] == "刚搬来的朋友"
        else:
            assert state["snapshot"]["history"]["messages"][0]["content"] == "旧消息一"
        post = await _call(reopened, "publish_post", content="搬家后第一条动态")
        assert post["content"] == "搬家后第一条动态"
        assert not backend.requests
    finally:
        await reopened.core.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["upstream", "lite"])
async def test_configured_phone_archive_credentials(kind, paths, tmp_path, resources_template, backend):
    """同一服务地址和空间下，整档替换必须重新配置，双端导入保留本机预设。"""
    source = tmp_path / "incoming.zip"
    if kind == "upstream":
        package_v2(source, *make_v2_payload())
    else:
        desktop = make_core(paths, backend)
        try:
            await desktop.save_one_key("source-only", "ws-same")
            await desktop.set_tts_consent(True)
            await desktop.set_recall_enabled(True)
            await desktop.publish_post("这条动态需要等到新设备授权后才能处理")
            await desktop.backup(str(source))
        finally:
            await desktop.shutdown()

    for phase in ("commit", "reopen", "configured"):
        phone = _phone(tmp_path, resources_template, backend)
        try:
            if phase == "commit":
                await _call(phone, "create_profile")
                await _call(phone, "save_one_key", api_key="previous-local", workspace_id="ws-same")
                preview = await _call(phone, "preview_archive", kind=kind, file=_pick(phone, source))
                await _call(phone, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
            snapshot = (await phone.attach())["snapshot"]
            models = snapshot["models"]
            if kind == "lite" and phase != "configured":
                assert all(not m["ready"] and not m["has_key"] for m in models["purposes"].values())
                assert not models["one_key"]["workspace_id"]
                assert "ws-same" not in models["purposes"]["tts"]["base_url"]
                assert not snapshot["tts"]["consent"] and not snapshot["tts"]["auto_read"]
                assert not snapshot["settings"]["proactive_enabled"]
                assert not phone.core.settings_store.get("memory.recall_enabled")
                assert not phone.core.settings_store.get("tts.enrollment")
                assert not (await _call(phone, "verify_model", purpose="chat"))["ok"]
                assert (await phone.core.dynamic.run_once())["skipped"] == 1
            else:
                assert all(m["ready"] for m in models["purposes"].values())
                expected = "previous-local" if kind == "upstream" else "new-local"
                assert phone.core.config.endpoint("chat").api_key == expected
            assert not backend.requests
            if phase == "reopen" and kind == "lite":
                await _call(phone, "save_one_key", api_key="new-local", workspace_id="ws-same")
        finally:
            await phone.core.shutdown()


@pytest.mark.asyncio
async def test_first_restore_does_not_consume_yesterdays_diary(paths, tmp_path, resources_template, backend):
    desktop = make_core(paths, backend)
    source = tmp_path / "diary.zip"
    try:
        for i in range(50):
            desktop.chat_db.add_message(id=f"yesterday-{i}", role="user" if i % 2 else "assistant",
                                        content=f"昨天第{i}句", model_content=f"昨天第{i}句",
                                        status="displayed", created_at="2026-03-01T20:00:00+08:00")
        await desktop.backup(str(source))
    finally:
        await desktop.shutdown()

    for first in (True, False):
        session = _phone(tmp_path, resources_template, backend)
        try:
            if first:
                preview = await _call(session, "preview_archive", kind="lite", file=_pick(session, source))
                await _call(session, "commit_archive", preview_id=preview["preview_id"], confirm_replace=True)
            diary = session.core.diary
            diary._clock = lambda: datetime(2026, 3, 2, 10, tzinfo=timezone(timedelta(hours=8)))
            assert len(diary.formal_messages_for_date("2026-03-01")) == 50
            assert (await session.attach())["created"]
            assert not diary._state("2026-03-01")["next_day_attempted"]
            if not first:
                backend.function_responses.append("心情：开心\n正文：我们昨天一起聊天。")
                await _call(session, "save_one_key", api_key="local-diary-test")
                await wait_until(lambda: diary._state("2026-03-01")["status"] == "published")
                assert await diary.check(startup=True) == []
        finally:
            await session.core.shutdown()
