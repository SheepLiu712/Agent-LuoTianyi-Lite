from __future__ import annotations

import httpx
import pytest

import agentluo_lite.runtime.bootstrap as core_module
from agentluo_lite.runtime.core import Core
from agentluo_lite.infrastructure.models.client import ModelClient, ModelError
from agentluo_lite.infrastructure.platform.paths import InstallPaths
from agentluo_lite.infrastructure.platform.secrets import SecretStore
from agentluo_lite.infrastructure.models.config import ModelConfigService, SettingsStore
from tests.agentluochat.conftest import FakeBackend


def _config(paths: InstallPaths) -> ModelConfigService:
    profile = paths.ensure_active_profile()
    settings = SettingsStore(profile.settings_file)
    secrets = SecretStore(paths.secrets_dir)
    return ModelConfigService(settings, secrets)


class _TrackingAsyncClient:
    created: list["_TrackingAsyncClient"] = []
    closed: list["_TrackingAsyncClient"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.is_closed = False
        _TrackingAsyncClient.created.append(self)

    async def aclose(self) -> None:
        self.is_closed = True
        _TrackingAsyncClient.closed.append(self)

    async def post(self, *args, **kwargs):
        raise AssertionError("closed client must not be used for requests")

    def stream(self, *args, **kwargs):
        raise AssertionError("closed client must not be used for streams")


@pytest.fixture()
def tracking_httpx(monkeypatch):
    _TrackingAsyncClient.created = []
    _TrackingAsyncClient.closed = []
    monkeypatch.setattr(httpx, "AsyncClient", _TrackingAsyncClient)
    return _TrackingAsyncClient


@pytest.mark.asyncio
async def test_model_client_owned_http_created_lazily_and_close_without_use(paths, tracking_httpx) -> None:
    config = _config(paths)
    config.save_one_key("sk-test", "ws-test")
    client = ModelClient(config, transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    assert tracking_httpx.created == []

    await client.close()
    assert tracking_httpx.created == []
    assert tracking_httpx.closed == []
    with pytest.raises(ModelError, match="已关闭"):
        client.http
    with pytest.raises(ModelError, match="已关闭"):
        await client.chat("chat", [{"role": "user", "content": "关闭后不可再请求"}])
    assert tracking_httpx.created == []

    await client.close()
    assert tracking_httpx.created == [] and tracking_httpx.closed == []


@pytest.mark.asyncio
async def test_model_client_owned_http_closed_once_after_use(paths, tracking_httpx) -> None:
    config = _config(paths)
    config.save_one_key("sk-test", "ws-test")
    client = ModelClient(config, transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    assert tracking_httpx.created == []

    owned = client.http
    assert tracking_httpx.created == [owned]
    assert owned.is_closed is False

    await client.close()
    assert tracking_httpx.closed == [owned]
    assert owned.is_closed is True
    await client.close()
    assert tracking_httpx.closed == [owned]
    with pytest.raises(ModelError, match="已关闭"):
        client.http


@pytest.mark.asyncio
async def test_model_client_injected_http_is_not_closed_or_replaced(paths, backend: FakeBackend) -> None:
    config = _config(paths)
    config.save_one_key("sk-test", "ws-test")
    injected = httpx.AsyncClient(transport=httpx.MockTransport(backend.handler))
    client = ModelClient(config, client=injected)
    try:
        assert client.http is injected
        await client.close()
        assert injected.is_closed is False
        with pytest.raises(ModelError, match="已关闭"):
            client.http
    finally:
        await injected.aclose()


def test_candidate_assembly_failure_leaks_no_owned_client(paths, monkeypatch, tracking_httpx) -> None:
    def fail_after_client(profile, chat_db):
        raise RuntimeError("injected post-client assembly failure")

    monkeypatch.setattr(core_module, "MediaStore", fail_after_client)
    with pytest.raises(RuntimeError, match="post-client assembly failure"):
        Core(paths, transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    assert tracking_httpx.created == []
    assert tracking_httpx.closed == []


@pytest.mark.asyncio
async def test_candidate_assembly_failure_keeps_injected_client_open(
    paths, backend: FakeBackend, monkeypatch
) -> None:
    def fail_after_client(profile, chat_db):
        raise RuntimeError("injected post-client assembly failure")

    monkeypatch.setattr(core_module, "MediaStore", fail_after_client)
    injected = httpx.AsyncClient(transport=httpx.MockTransport(backend.handler))
    try:
        with pytest.raises(RuntimeError, match="post-client assembly failure"):
            Core(paths, http_client=injected)
        assert injected.is_closed is False
    finally:
        await injected.aclose()
