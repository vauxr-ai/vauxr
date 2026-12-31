"""Tests for custom OpenAI-compatible realtime hosts, speech_auth binding, and credential isolation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from vauxr import config
from vauxr.plugins.host import get_default_host
from vauxr.plugins.speech.openai.auth import speech_auth_headers
from vauxr.plugins.speech.openai.client import realtime_base_url
from vauxr.settings.providers import ProviderStore
from vauxr.speech import catalog, store as speech_store
from vauxr.speech.models import Backend


def _fake_session() -> SimpleNamespace:
    return SimpleNamespace(
        _agent_server=SimpleNamespace(realtime_request=AsyncMock()),
        device_id="browser",
        agent_id="selected",
        _send_control=AsyncMock(return_value=True),
        _touch_activity=lambda: None,
        close=AsyncMock(),
        is_physical_live=False,
        _startup=None,
        _closed=False,
        _ended_notified=False,
        _mic_paused=False,
        _owns_control=lambda: True,
    )


def test_validate_backend_accepts_custom_realtime_host_and_rejects_invalid():
    valid_backends = [
        Backend("rt-https", "realtime", "openai", "gpt-live-1", "realtime.example.com", 443, ("marin",)),
        Backend("rt-local", "realtime", "openai", "gpt-live-1", "127.0.0.1", 8080, ("marin", "cedar")),
        Backend("rt-ipv6", "realtime", "openai", "gpt-live-1", "::1", 9000, ("marin",)),
    ]
    for backend in valid_backends:
        catalog.validate_backend(backend)

    invalid_backends = [
        Backend("rt-empty-host", "realtime", "openai", "gpt-live-1", "", 443, ("marin",)),
        Backend("rt-space", "realtime", "openai", "gpt-live-1", "bad host.example", 443, ("marin",)),
        Backend(
            "rt-scheme",
            "realtime",
            "openai",
            "gpt-live-1",
            "https://realtime.example.com",
            443,
            ("marin",),
        ),
        Backend(
            "rt-path",
            "realtime",
            "openai",
            "gpt-live-1",
            "realtime.example.com/v1",
            443,
            ("marin",),
        ),
        Backend("rt-port-zero", "realtime", "openai", "gpt-live-1", "realtime.example.com", 0, ("marin",)),
        Backend(
            "rt-port-high",
            "realtime",
            "openai",
            "gpt-live-1",
            "realtime.example.com",
            70000,
            ("marin",),
        ),
        Backend("rt-no-voices", "realtime", "openai", "gpt-live-1", "realtime.example.com", 443, ()),
    ]
    for backend in invalid_backends:
        with pytest.raises(ValueError):
            catalog.validate_backend(backend)


def test_realtime_base_url_construction():
    assert realtime_base_url(None) == "wss://api.openai.com/v1/live/sessions"
    assert (
        realtime_base_url(
            Backend("openai-live", "realtime", "openai", "gpt-live-1", "api.openai.com", 443, ("marin",))
        )
        == "wss://api.openai.com/v1/live/sessions"
    )
    assert (
        realtime_base_url(
            Backend(
                "custom-https", "realtime", "openai", "gpt-live-1", "realtime.example.com", 443, ("marin",)
            )
        )
        == "wss://realtime.example.com/v1/live/sessions"
    )
    assert (
        realtime_base_url(
            Backend("custom-local", "realtime", "openai", "gpt-live-1", "127.0.0.1", 8080, ("marin",))
        )
        == "ws://127.0.0.1:8080/v1/live/sessions"
    )
    assert (
        realtime_base_url(
            Backend("custom-http80", "realtime", "openai", "gpt-live-1", "realtime.local", 80, ("marin",))
        )
        == "ws://realtime.local/v1/live/sessions"
    )
    assert (
        realtime_base_url(Backend("custom-v6", "realtime", "openai", "gpt-live-1", "::1", 9000, ("marin",)))
        == "ws://[::1]:9000/v1/live/sessions"
    )
    assert (
        realtime_base_url(url_override="https://realtime.example.com/v1/")
        == "wss://realtime.example.com/v1/live/sessions"
    )
    assert (
        realtime_base_url(url_override="http://127.0.0.1:8080")
        == "ws://127.0.0.1:8080/v1/live/sessions"
    )


async def test_custom_realtime_speech_auth_binding_and_credential_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-official-openai-secret")
    monkeypatch.setenv("HUSH_API_KEY", "hush-unrelated-secret")
    config.reset_config()
    speech_store._store = None

    custom_backend = Backend(
        "custom-live",
        "realtime",
        "openai",
        "gpt-live-custom",
        "realtime.example.com",
        443,
        ("marin",),
    )
    local_backend = Backend(
        "local-live",
        "realtime",
        "openai",
        "gpt-live-local",
        "127.0.0.1",
        8080,
        ("marin",),
    )
    store = speech_store.get_store()
    store.backends[custom_backend.id] = custom_backend
    store.backends[local_backend.id] = local_backend

    adapter = get_default_host().registry_for("realtime")["openai"]

    # Without a bound profile, custom realtime hosts MUST NOT inherit OPENAI_API_KEY or HUSH_API_KEY
    for backend in (custom_backend, local_backend):
        with pytest.raises(ValueError, match="custom host"):
            speech_auth_headers(backend)
        assert adapter.is_realtime_configured(backend) is False
        assert await adapter.readiness_for_backend(backend) == "unavailable"

    # Official OpenAI realtime still resolves OPENAI_API_KEY when unbound
    official = store.backends["openai-live"]
    assert speech_auth_headers(official) == {"Authorization": "Bearer sk-official-openai-secret"}
    assert adapter.is_realtime_configured(official) is True

    providers = ProviderStore(tmp_path)
    providers.save(
        "official-env",
        {
            "name": "Official Env",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "model": "gpt-live-1",
            "auth": "environment",
        },
    )
    providers.save(
        "custom-inline",
        {
            "name": "Custom Realtime",
            "provider": "openai",
            "endpoint": "https://realtime.example.com",
            "model": "gpt-live-custom",
            "auth": "inline",
            "credential": "rt-custom-secret",
        },
    )
    providers.save(
        "local-none",
        {
            "name": "Local Unauthenticated Realtime",
            "provider": "openai",
            "endpoint": "http://127.0.0.1:8080",
            "model": "gpt-live-local",
            "auth": "none",
        },
    )

    # Reject binding an environment-auth OpenAI profile to a custom realtime host
    with pytest.raises(ValueError, match="Environment authentication"):
        providers.bind_speech("custom-live", "official-env")

    # Bind inline profile to custom realtime host
    view = providers.bind_speech("custom-live", "custom-inline")
    assert view["speech_auth"]["custom-live"] == "custom-inline"
    assert speech_auth_headers(custom_backend) == {"Authorization": "Bearer rt-custom-secret"}
    assert adapter.is_realtime_configured(custom_backend) is True
    assert await adapter.readiness_for_backend(custom_backend) == "configured"

    # Bind none-auth profile to local realtime host
    providers.bind_speech("local-live", "local-none")
    assert speech_auth_headers(local_backend) == {}
    assert adapter.is_realtime_configured(local_backend) is True

    # Unbinding reverts custom realtime host to unconfigured (never falls back to OPENAI_API_KEY)
    providers.bind_speech("custom-live", None)
    assert adapter.is_realtime_configured(custom_backend) is False
    with pytest.raises(ValueError):
        speech_auth_headers(custom_backend)

    config.reset_config()
    speech_store._store = None


async def test_custom_realtime_service_uses_custom_url_and_wire_auth_headers(tmp_path, monkeypatch):
    pytest.importorskip("pipecat")
    from websockets.asyncio.server import serve

    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-official-never-send")
    config.reset_config()
    speech_store._store = None

    seen_auth: list[str | None] = []
    seen_path: list[str] = []
    connected = asyncio.Event()

    async def peer(ws):
        seen_auth.append(ws.request.headers.get("Authorization"))
        seen_path.append(ws.request.path)
        connected.set()
        await asyncio.sleep(0.05)

    async with serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        custom_backend = Backend(
            "wire-live",
            "realtime",
            "openai",
            "gpt-live-custom",
            "127.0.0.1",
            port,
            ("marin",),
        )
        store = speech_store.get_store()
        store.backends[custom_backend.id] = custom_backend

        providers = ProviderStore(tmp_path)
        providers.save(
            "wire-inline",
            {
                "name": "Wire Inline",
                "provider": "openai",
                "endpoint": f"http://127.0.0.1:{port}",
                "model": "gpt-live-custom",
                "auth": "inline",
                "credential": "wire-secret-123",
            },
        )
        providers.save(
            "wire-none",
            {
                "name": "Wire None",
                "provider": "openai",
                "endpoint": f"http://127.0.0.1:{port}",
                "model": "gpt-live-custom",
                "auth": "none",
            },
        )

        adapter = get_default_host().registry_for("realtime")["openai"]

        # 1. Inline profile sends Bearer wire-secret-123 to ws://127.0.0.1:<port>/v1/live/sessions
        providers.bind_speech("wire-live", "wire-inline")
        service = adapter.create_pipecat_live_service(
            session=_fake_session(),
            host=getattr(adapter, "_host", None),
            voice_id="marin",
            model="gpt-live-custom",
            instructions="",
            messages=(),
            output_gain_db=0.0,
            backend=custom_backend,
        )
        assert service.base_url == f"ws://127.0.0.1:{port}/v1/live/sessions"
        assert service.api_key == "wire-secret-123"
        await service._connect()
        await asyncio.wait_for(connected.wait(), 3)
        await service._disconnect()
        assert seen_auth == ["Bearer wire-secret-123"]
        assert seen_path == ["/v1/live/sessions"]

        # 2. None-auth profile omits Authorization header completely
        connected.clear()
        providers.bind_speech("wire-live", "wire-none")
        service_none = adapter.create_pipecat_live_service(
            session=_fake_session(),
            host=getattr(adapter, "_host", None),
            voice_id="marin",
            model="gpt-live-custom",
            instructions="",
            messages=(),
            output_gain_db=0.0,
            backend=custom_backend,
        )
        assert service_none.base_url == f"ws://127.0.0.1:{port}/v1/live/sessions"
        assert service_none.api_key == ""
        await service_none._connect()
        await asyncio.wait_for(connected.wait(), 3)
        await service_none._disconnect()
        assert seen_auth == ["Bearer wire-secret-123", None]
        assert seen_path == ["/v1/live/sessions", "/v1/live/sessions"]

    config.reset_config()
    speech_store._store = None
