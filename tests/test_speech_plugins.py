"""Focused tests for bundled wyoming and unified openai plugins on PluginHost."""

from __future__ import annotations

import asyncio
import json
import struct
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.auth_helpers import owner_headers
from vauxr import config
from vauxr.plugins.host import PluginHost, set_active_host
from vauxr.plugins.http import PLUGIN_HOST
from vauxr.plugins.sdk import (
    PluginDescriptor,
    PluginManifest,
    ReadinessStatus,
    RealtimeAdapter,
    STTAdapter,
    TTSAdapter,
    VoiceInfo,
)
from vauxr.plugins.speech.openai import OpenAIPluginAdapter
from vauxr.plugins.speech.wyoming import WyomingPluginAdapter
from vauxr.speech import catalog, store as speech_store
from vauxr.speech.models import Backend
from vauxr.plugins.speech.wyoming.protocol import WyomingEvent, encode_event, parse_wyoming_events
from vauxr.web.server import make_http_app


async def test_bundled_wyoming_and_openai_discovered_and_enabled_by_default(tmp_path):
    host = PluginHost(data_dir=tmp_path, vauxr_version="2026.12.16")
    await host.start()
    try:
        assert "wyoming" in host.plugins
        assert "openai" in host.plugins

        wyoming = host.plugins["wyoming"]
        assert wyoming.origin == "bundled"
        assert wyoming.state == "enabled"
        assert wyoming.manifest is not None
        assert wyoming.manifest.capabilities == frozenset({"stt", "tts"})
        assert wyoming.manifest.multi_instance is False
        assert isinstance(wyoming.adapter, WyomingPluginAdapter)
        assert isinstance(wyoming.adapter, STTAdapter)
        assert isinstance(wyoming.adapter, TTSAdapter)

        openai = host.plugins["openai"]
        assert openai.origin == "bundled"
        assert openai.state == "enabled"
        assert openai.manifest is not None
        assert openai.manifest.capabilities == frozenset({"stt", "tts", "realtime"})
        assert openai.manifest.multi_instance is True
        assert isinstance(openai.adapter, OpenAIPluginAdapter)
        assert isinstance(openai.adapter, STTAdapter)
        assert isinstance(openai.adapter, TTSAdapter)
        assert isinstance(openai.adapter, RealtimeAdapter)

        assert host.stt_registry["wyoming"] is wyoming.adapter
        assert host.tts_registry["wyoming"] is wyoming.adapter
        assert host.stt_registry["openai"] is openai.adapter
        assert host.tts_registry["openai"] is openai.adapter
        assert host.realtime_registry["openai"] is openai.adapter
    finally:
        await host.stop()


async def test_wyoming_plugin_transcribe_synthesize_and_list_voices(tmp_path):
    async def handle_wyoming(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = b""
        while True:
            chunk = await reader.read(4096)
            if not chunk:
                break
            buf += chunk
            events, buf = parse_wyoming_events(buf)
            for ev in events:
                if ev.type == "describe":
                    writer.write(
                        encode_event(
                            WyomingEvent(
                                "info",
                                {
                                    "asr": [{"models": [{"name": "whisper-small"}]}],
                                    "tts": [{"voices": [{"name": "en_US-lessac-medium"}]}],
                                },
                            )
                        )
                    )
                    await writer.drain()
                    writer.close()
                    return
                if ev.type == "audio-stop":
                    writer.write(encode_event(WyomingEvent("transcript", {"text": "hello wyoming"})))
                    await writer.drain()
                    writer.close()
                    return
                if ev.type == "synthesize":
                    pcm = struct.pack("<800h", *([400, -400] * 400))
                    writer.write(encode_event(WyomingEvent("audio-start", {"rate": 22050, "width": 2, "channels": 1})))
                    writer.write(encode_event(WyomingEvent("audio-chunk", {"rate": 22050}, payload=pcm)))
                    writer.write(encode_event(WyomingEvent("audio-stop", {})))
                    await writer.drain()
                    writer.close()
                    return

    server = await asyncio.start_server(handle_wyoming, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    host = PluginHost(data_dir=tmp_path, vauxr_version="2026.12.16")
    await host.start()
    try:
        host.save_plugin_settings(
            "wyoming",
            {"values": {"stt_host": "127.0.0.1", "stt_port": port, "tts_host": "127.0.0.1", "tts_port": port}},
        )
        # Re-enable so updated Tier 1 settings apply to adapter config
        await host.disable_plugin("wyoming")
        await host.enable_plugin("wyoming")
        adapter = host.stt_registry["wyoming"]
        assert isinstance(adapter, WyomingPluginAdapter)

        assert await adapter.transcribe([b"\x00\x00" * 160]) == "hello wyoming"
        audio = b"".join([c async for c in adapter.synthesize("hi", voice_id="en_US-lessac-medium")])
        assert len(audio) == 1600
        voices = await adapter.list_voices()
        assert voices == (VoiceInfo(id="en_US-lessac-medium", name="en_US-lessac-medium"),)
        status = await adapter.readiness()
        assert status.state == "ready"
    finally:
        await host.stop()
        server.close()
        await server.wait_closed()


async def test_openai_plugin_multi_instance_custom_base_url_and_secret_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config.reset_config()

    captured: list[dict[str, Any]] = []

    async def transcriptions(request: web.Request) -> web.Response:
        captured.append({"path": request.path, "auth": request.headers.get("Authorization")})
        return web.json_response({"text": "custom endpoint transcript"})

    async def speech_route(request: web.Request) -> web.Response:
        body = await request.json()
        captured.append({"path": request.path, "auth": request.headers.get("Authorization"), "body": body})
        pcm = struct.pack("<800h", *([250, -250] * 400))
        return web.Response(body=pcm, content_type="audio/pcm", headers={"X-Audio-Sample-Rate": "16000"})

    async def models_route(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "object": "list",
                "data": [{"id": "custom-tts-model", "kind": "tts", "voices": ["custom_voice_a"]}],
            }
        )

    async def model_probe(request: web.Request) -> web.Response:
        captured.append({"path": request.path, "auth": request.headers.get("Authorization")})
        return web.json_response({"id": request.match_info["model"]})

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", transcriptions)
    app.router.add_post("/v1/audio/speech", speech_route)
    app.router.add_get("/v1/models", models_route)
    app.router.add_get("/v1/models/{model}", model_probe)

    host = PluginHost(data_dir=tmp_path, vauxr_version="2026.12.16")
    await host.start()
    try:
        async with TestServer(app) as upstream:
            endpoint = f"http://127.0.0.1:{upstream.port}"

            # Tier 1 SecretStore key works without OPENAI_API_KEY env var
            host.save_plugin_settings("openai", {"secrets": {"api_key": "tier1-secret-key"}})
            base_adapter = host.tts_registry["openai"]
            assert isinstance(base_adapter, OpenAIPluginAdapter)
            assert base_adapter._effective_api_key() == "tier1-secret-key"

            # Tier 2 multi_instance override with custom base_url & per-instance secret
            host.save_instance_settings(
                "openai",
                "local-gw",
                {
                    "values": {
                        "base_url": endpoint,
                        "model": "custom-tts-model",
                        "voice": "custom_voice_a",
                    },
                    "secrets": {"api_key": "instance-local-key"},
                },
            )
            inst_adapter = host.get_instance_adapter("openai", "local-gw")
            assert isinstance(inst_adapter, OpenAIPluginAdapter)

            pcm_in = struct.pack("<800h", *([100, -100] * 400))
            assert await inst_adapter.transcribe([pcm_in]) == "custom endpoint transcript"

            rates: list[int] = []
            out = b"".join(
                [
                    c
                    async for c in inst_adapter.synthesize(
                        "hello custom", voice_id="custom_voice_a", on_sample_rate=rates.append
                    )
                ]
            )
            assert rates == [16000]
            assert len(out) == 1600
            assert captured[0]["auth"] == "Bearer instance-local-key"
            assert captured[1]["auth"] == "Bearer instance-local-key"
            assert captured[1]["body"]["model"] == "custom-tts-model"

            voices = await inst_adapter.list_voices()
            assert voices == (VoiceInfo(id="custom_voice_a", name="custom_voice_a"),)

            status = await inst_adapter.readiness()
            assert status.state == "ready"

            # Clearing Tier 1 secret falls back to OPENAI_API_KEY env var
            host.save_plugin_settings("openai", {"clear_secrets": ["api_key"]})
            monkeypatch.setenv("OPENAI_API_KEY", "env-fallback-key")
            assert base_adapter._effective_api_key() == "env-fallback-key"
    finally:
        await host.stop()
        config.reset_config()


async def test_openai_plugin_realtime_methods(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    config.reset_config()
    host = PluginHost(data_dir=tmp_path, vauxr_version="2026.12.16")
    await host.start()
    try:
        adapter = host.realtime_registry["openai"]
        assert isinstance(adapter, OpenAIPluginAdapter)

        fake_service = SimpleNamespace(
            speak_followup=AsyncMock(),
            seed_followup_context=AsyncMock(),
        )
        await adapter.speak_followup(fake_service, "Background task complete.", follow_up=True)
        await adapter.seed_followup_context(fake_service, "Previous answer.")
        fake_service.speak_followup.assert_awaited_once_with("Background task complete.")
        fake_service.seed_followup_context.assert_awaited_once_with("Previous answer.")
    finally:
        await host.stop()
        config.reset_config()


async def test_catalog_routes_dynamically_through_plugin_host_for_third_party_plugin(tmp_path):
    class CustomTTS:
        async def synthesize(self, text, *, voice_id, target_rate=None, abort_event=None, on_sample_rate=None, device_id=None):
            yield b"\x00\x00"

        def create_pipecat_tts(self, *, selection, device_id=None):
            return None

        async def list_voices(self):
            return (VoiceInfo(id="acme-v1", name="Acme V1"),)

        async def readiness(self):
            return ReadinessStatus(state="ready")

    @dataclass
    class FakeEP:
        name: str
        descriptor: PluginDescriptor
        dist: Any = None

        def load(self):
            return lambda: self.descriptor

    ep = FakeEP(
        name="acme-tts",
        dist=SimpleNamespace(name="vauxr-plugin-acme"),
        descriptor=PluginDescriptor(
            manifest=PluginManifest(
                id="acme-tts",
                name="Acme TTS",
                version="1.0.0",
                capabilities=frozenset({"tts"}),
                min_vauxr_version="0.0.0.dev0",
            ),
            factory=lambda cfg, h: CustomTTS(),
        ),
    )

    host = PluginHost(data_dir=tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: [ep])
    await host.start()
    try:
        # Third-party plugin starts disabled -> not in supported_adapters yet
        assert "acme-tts" not in catalog.supported_adapters("tts", host=host)
        with pytest.raises(ValueError):
            catalog.validate_backend(
                Backend("my-acme", "tts", "acme-tts", "v1", "127.0.0.1", 9000, ("acme-v1",)),
                host=host,
            )

        # Hot-enabling registers it dynamically with zero hardcoded catalog changes
        await host.enable_plugin("acme-tts")
        assert "acme-tts" in catalog.supported_adapters("tts", host=host)
        catalog.validate_backend(
            Backend("my-acme", "tts", "acme-tts", "v1", "127.0.0.1", 9000, ("acme-v1",)),
            host=host,
        )
        assert catalog.resolve_adapter("tts", "acme-tts", host=host) is not None
    finally:
        await host.stop()


async def test_disable_guard_409_and_hiding_disabled_providers_from_dropdowns(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    config.reset_config()

    # Initialize speech.json with default shipped backends (defaults: whisper, piper, openai-live)
    store = speech_store.get_store()
    assert "whisper" in store.backends
    assert "openai-tts" in store.backends

    try:
        app = make_http_app()
        async with TestClient(TestServer(app)) as client:
            headers = owner_headers(client)

            # Disabling wyoming MUST fail with 409 Conflict because defaults reference whisper & piper
            r_wyoming = await client.patch(
                "/api/plugins/wyoming", json={"enabled": False}, headers=headers
            )
            assert r_wyoming.status == 409
            body_w = await r_wyoming.json()
            assert any(c["kind"] == "speech_default" and c["target"] in ("whisper", "piper") for c in body_w["conflicts"])

            # Disabling openai MUST fail with 409 Conflict because defaults.realtime_backend references openai-live
            r_openai = await client.patch(
                "/api/plugins/openai", json={"enabled": False}, headers=headers
            )
            assert r_openai.status == 409
            body_o = await r_openai.json()
            assert any(c["kind"] == "speech_default" and c["target"] == "openai-live" for c in body_o["conflicts"])

            # Remove realtime_backend reference from speech.json defaults so openai is no longer referenced
            raw = json.loads(store.path.read_text())
            raw["defaults"].pop("realtime_backend", None)
            raw["defaults"].pop("realtime_voice", None)
            store.path.write_text(json.dumps(raw))
            store._load(raw)

            # Now disabling openai succeeds (200 OK)
            r_disable = await client.patch(
                "/api/plugins/openai", json={"enabled": False}, headers=headers
            )
            assert r_disable.status == 200
            assert (await r_disable.json())["enabled"] is False

            # Disabled openai providers are hidden from /api/speech and /api/settings/speech dropdowns
            r_speech = await client.get("/api/speech", headers=headers)
            assert r_speech.status == 200
            speech_view = await r_speech.json()
            backend_ids = {b["id"] for b in speech_view["backends"]}
            assert "whisper" in backend_ids and "piper" in backend_ids
            assert "openai-tts" not in backend_ids and "openai-live" not in backend_ids

            r_reg = await client.get("/api/settings/speech", headers=headers)
            assert r_reg.status == 200
            reg = await r_reg.json()
            assert "openai" not in reg["adapters"]["stt"]
            assert "openai" not in reg["adapters"]["tts"]
            assert "openai-live" not in reg["adapters"]["realtime"]
            assert "wyoming" in reg["adapters"]["stt"]

            # Re-enabling openai restores its providers and adapters immediately
            r_enable = await client.patch(
                "/api/plugins/openai", json={"enabled": True}, headers=headers
            )
            assert r_enable.status == 200
            r_speech2 = await client.get("/api/speech", headers=headers)
            backend_ids2 = {b["id"] for b in (await r_speech2.json())["backends"]}
            assert "openai-tts" in backend_ids2 and "openai-live" in backend_ids2
    finally:
        set_active_host(None)
        config.reset_config()


async def test_active_turn_usage_checker_blocks_force_disable(tmp_path, monkeypatch):
    from vauxr.devices import registry as device_registry
    from vauxr.server import _plugin_usage_checker

    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    config.reset_config()
    speech_store.get_store()

    host = PluginHost(
        data_dir=tmp_path,
        vauxr_version="2026.12.16",
        usage_checker=_plugin_usage_checker,
    )
    await host.start()
    set_active_host(host)
    try:
        fake_device = SimpleNamespace(id="kitchen", state="PROCESSING")
        monkeypatch.setattr(device_registry, "get_all", lambda: [fake_device])

        conflicts = host.check_active_usage("wyoming")
        assert any(c["kind"] == "active_turn" and c["device_id"] == "kitchen" for c in conflicts)

        # Even force=True cannot disable a plugin with an active in-flight turn
        with pytest.raises(Exception, match="in flight"):
            await host.disable_plugin("wyoming", force=True)
    finally:
        set_active_host(None)
        await host.stop()
        config.reset_config()


def test_speech_plugins_init_discovers_subpackages_dynamically_without_hardcoded_imports(monkeypatch):
    import importlib
    import inspect
    import pkgutil

    import vauxr.plugins.speech as speech_plugins

    source = inspect.getsource(speech_plugins)
    assert "openai" not in source
    assert "wyoming" not in source

    eps = speech_plugins.bundled_speech_entry_points()
    names = {ep.name for ep in eps}
    assert {"openai", "wyoming"}.issubset(names)
    assert all(getattr(getattr(ep, "dist", None), "name", None) == "vauxr" for ep in eps)

    # Isolate a broken subpackage without blocking healthy siblings.
    real_iter = pkgutil.iter_modules
    real_import = importlib.import_module

    def fake_iter(path):
        yield from real_iter(path)
        yield pkgutil.ModuleInfo(module_finder=None, name="broken_speech_plugin", ispkg=True)

    def fake_import(name, package=None):
        if name == "vauxr.plugins.speech.broken_speech_plugin":
            raise RuntimeError("boom during import")
        return real_import(name, package)

    monkeypatch.setattr(pkgutil, "iter_modules", fake_iter)
    monkeypatch.setattr(importlib, "import_module", fake_import)

    isolated = {ep.name: ep for ep in speech_plugins.bundled_speech_entry_points()}
    assert "openai" in isolated
    assert "wyoming" in isolated
    assert "broken_speech_plugin" in isolated
    with pytest.raises(RuntimeError, match="boom during import"):
        isolated["broken_speech_plugin"].load()


def test_core_pcm_to_wav_utility():
    from vauxr.plugins.speech.openai.client import pcm_to_wav as openai_pcm_to_wav
    from vauxr.speech.audio import pcm_to_wav

    assert openai_pcm_to_wav is pcm_to_wav
    assert pcm_to_wav([]) == b""
    assert pcm_to_wav([b"\x01"]) == b""

    pcm = b"\x01\x02\x03\x04\x05"  # 5 bytes -> trimmed to 4 bytes (2 samples)
    wav = pcm_to_wav([pcm], sample_rate=16000)
    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"
    assert wav[36:40] == b"data"
    assert struct.unpack("<I", wav[40:44])[0] == 4
    assert wav[44:] == b"\x01\x02\x03\x04"
