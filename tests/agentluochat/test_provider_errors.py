"""服务商回显不能出现在验证结果、设置文件和聊天错误中。"""

import json

import httpx
import pytest

from agentluo_lite.infrastructure.models import flash
from agentluo_lite.infrastructure.models.client import ModelError
from tests.agentluochat.conftest import make_core

KEY = "mock-custom-credential-only"
ERROR = {"code": KEY, "message": f"Invalid API key provided: {KEY}"}


@pytest.mark.parametrize("purpose", ["chat", "tts"])
@pytest.mark.parametrize("status", [401, 200])
async def test_verification_does_not_save_provider_echo(paths, backend, monkeypatch, purpose, status):
    monkeypatch.setattr(backend, "handler", lambda request: httpx.Response(status, json={"error": ERROR}))
    core = make_core(paths, backend)
    try:
        await core.save_one_key(KEY, "ws-test")
        await core.set_tts_consent(True)
        result = await core.verify_model(purpose)
        assert not result["ok"]
        assert ("HTTP 401" if status == 401 else "返回错误") in result["message"]
        assert KEY not in result["message"]
        assert KEY not in core.profile.settings_file.read_text(encoding="utf-8")
    finally:
        await core.shutdown()


@pytest.mark.parametrize("failure", ["http", "error", "finish_reason"])
async def test_stream_does_not_display_provider_echo(paths, backend, monkeypatch, failure):
    def fail(request):
        if failure == "http":
            return httpx.Response(401, text=ERROR["message"])
        event = {"error": ERROR} if failure == "error" else {
            "choices": [{"delta": {"content": "天依"}, "finish_reason": KEY}]
        }
        return httpx.Response(200, text=f"data: {json.dumps(event)}\n\n")

    monkeypatch.setattr(backend, "handler", fail)
    core = make_core(paths, backend)
    try:
        await core.save_one_key(KEY)
        with pytest.raises(ModelError, match="HTTP 401|流式错误|异常结束") as error:
            async for _ in core.client.chat_stream("chat", [{"role": "user", "content": "你好"}]):
                pass
        assert KEY not in str(error.value)
    finally:
        await core.shutdown()


async def test_flash_task_error_is_localized(paths, backend, monkeypatch):
    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, message):
            self.task = json.loads(message)["header"]["task_id"]

        async def recv(self):
            return json.dumps({"header": {
                "task_id": self.task, "event": "task-failed",
                "error_code": KEY, "error_message": ERROR["message"],
            }})

    monkeypatch.setattr(flash, "connect", lambda *args, **kwargs: Socket())
    monkeypatch.setattr(backend, "handler", lambda request: httpx.Response(200, json={"output": {"voice_id": "test"}}))
    core = make_core(paths, backend)
    try:
        await core.save_one_key(KEY, "ws-test")
        await core.set_tts_consent(True)
        result = await core.verify_model("tts")
        assert not result["ok"] and "百炼流式合成失败" in result["message"]
        assert KEY not in result["message"]
        assert KEY not in core.profile.settings_file.read_text(encoding="utf-8")
    finally:
        await core.shutdown()
