"""从手机命令通道验证建档、密钥、跨档案保护及重复提交。"""
import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

source = Path(__file__).resolve().parents[2] / "mobile/modules/lite-runtime/android/src/main/python/mobile_host.py"
spec = importlib.util.spec_from_file_location("mobile_host", source)
host = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(source.parent))
try:
    spec.loader.exec_module(host)
finally:
    sys.path.pop(0)


class Device:
    epoch = 1

    def __init__(self):
        self.events = []

    def publish(self, data):
        self.events.append(json.loads(data))

    def stop(self, play_id):
        pass

    def generation(self):
        return self.epoch

    def encrypt(self, binding, data):
        return bytes(reversed(data))

    decrypt = encrypt


def make_session(tmp_path, resources_template, backend):
    return host.Session(tmp_path, resources_template, Device(), transport=httpx.MockTransport(backend.handler))


@pytest.mark.asyncio
async def test_creation_and_reopen(tmp_path, resources_template, backend):
    session = make_session(tmp_path, resources_template, backend)
    try:
        snap = await session.attach()
        assert not snap["created"] and "paths" not in snap["snapshot"]
        req = dict(**session.envelope(), op_id="create", command="create_profile", args={})
        assert (await session.request("invoke", req))["result"]["created"]
        secret = "private-test-value"
        save = dict(**session.envelope(), op_id="set", command="save_one_key", args={"api_key": secret})
        assert not (await session.request("invoke", dict(save, op_id="forbidden")))["ok"]
        assert (await session.request("configure", save))["ok"]
        assert secret not in json.dumps(session.device.events)
        assert secret not in json.dumps(await session.attach())
        text = dict(**session.envelope(), op_id="say", command="send_text", args={"text": "你好"})
        assert (await session.request("invoke", text))["ok"]
        assert (await session.request("invoke", text))["ok"]
        assert not (await session.request("invoke", dict(text, args={"text": "重复"})))["ok"]
        for i in range(100):
            check = dict(text, op_id=str(i), command="cache_size", args={})
            assert (await session.request("invoke", check))["ok"]
        assert (await session.request("invoke", text))["error"]["code"] == "EXPIRED"
        stale = dict(text, profile_version="p0")
        assert (await session.request("invoke", stale))["error"]["code"] == "STALE_PROFILE"
    finally:
        await session.core.shutdown()
    session = make_session(tmp_path, resources_template, backend)
    try:
        state = await session.attach()
        assert state["created"]
        assert state["snapshot"]["models"]["purposes"]["chat"]["ready"]
        assert [m["content"] for m in state["snapshot"]["history"]["messages"]] == ["你好"]
    finally:
        await session.core.shutdown()



@pytest.mark.asyncio
async def test_mobile_chat_and_picture(tmp_path, resources_template, backend):
    from PIL import Image
    from .conftest import wait_until
    session = make_session(tmp_path, resources_template, backend)
    session.device.imageUri = lambda path: "content://test/photo"
    session.device.filePath = lambda token: str(tmp_path / "picked")
    Image.new("RGB", (30, 20), "pink").save(tmp_path / "picked", "PNG")
    backend.chat_responses.append("[中性]一起吃小笼包！")

    async def command(name, **args):
        channel = "configure" if name in host.CONFIGURE else "invoke"
        res = await session.request(channel, dict(**session.envelope(), op_id=name, command=name, args=args))
        assert res["ok"], res
        return res["result"]

    try:
        await command("create_profile")
        await command("save_one_key", api_key="test-local", activate=True)
        await command("save_preferences", patch={"address": "小伙伴"})
        await command("input_state", state="picker_open")
        await command("send_image", file="fixture")
        await command("send_text", text="今天吃什么？")
        await wait_until(lambda: any(e["type"] == "round_finished" for e in session.device.events))
        state = (await session.attach())["snapshot"]
        rows = state["history"]["messages"]
        assert [row["role"] for row in rows] == ["user", "user", "assistant"]
        assert rows[0]["media"]["uri"] == "content://test/photo"
        assert rows[0]["round_id"] == rows[1]["round_id"]
        assert "小笼包" in rows[-1]["content"]
        assert state["settings"]["proactive_enabled"] and not state["settings"]["auto_read"]
        assert state["preferences"]["address"] == "小伙伴"
    finally:
        await session.core.shutdown()
