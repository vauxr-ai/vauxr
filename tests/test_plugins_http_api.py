"""Focused backend HTTP API & server lifecycle tests for PluginHost and /api/plugins."""

from __future__ import annotations

import json
import stat
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.registry as agent_registry
import vauxr.devices.registry as device_registry
from tests.auth_helpers import owner_headers
from vauxr.config import reset_config
from vauxr.plugins.host import PluginHost
from vauxr.plugins.http import PLUGIN_HOST
from vauxr.plugins.sdk import (
    AgentCapabilities,
    AgentDelta,
    ConnectorSetupInfo,
    ConnectorStatus,
    HostContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    TurnContext,
    VoiceInfo,
)
from vauxr.plugins.settings import SettingField
from vauxr.server import APP_STATE, _cleanup, _plugin_usage_checker, _startup, make_app
from vauxr.settings.providers import ProviderStore
from vauxr.web.server import make_http_app


@dataclass(frozen=True)
class _FakeDist:
    name: str


@dataclass
class _FakeEntryPoint:
    name: str
    payload: Any
    dist: _FakeDist | None = _FakeDist("vauxr-plugin-third-party")

    def load(self) -> Any:
        if isinstance(self.payload, BaseException):
            raise self.payload
        return self.payload


class _FakeSTT:
    async def transcribe(
        self, chunks: Sequence[bytes], *, sample_rate: int = 16000, timeout: float = 30.0, device_id: str | None = None
    ) -> str:
        return "ok"

    def create_pipecat_stt(self, *, selection: Any, device_id: str | None = None, admit_segment: Any = None) -> None:
        return None

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready")


class _FakeTTS:
    async def synthesize(
        self,
        text: str,
        *,
        voice_id: str,
        target_rate: int | None = None,
        abort_event: Any = None,
        on_sample_rate: Any = None,
        device_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        yield b"pcm"

    def create_pipecat_tts(self, *, selection: Any, device_id: str | None = None) -> None:
        return None

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        return (VoiceInfo(id="v1", name="Voice 1"),)

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready")


class _FakeRealtime:
    def create_pipecat_live_service(self, **kwargs: Any) -> Any:
        return object()

    async def speak_followup(self, service: Any, text: str, *, follow_up: bool = False) -> None:
        return None

    async def seed_followup_context(self, service: Any, text: str) -> None:
        return None

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        return ()

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready")


class _FakeAgent:
    def __init__(self, compatible_providers: tuple[str, ...] = ("openai",)) -> None:
        self.started = False
        self.stopped = False
        self._caps = AgentCapabilities(compatible_model_providers=compatible_providers)

    @property
    def capabilities(self) -> AgentCapabilities:
        return self._caps

    async def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        yield AgentDelta(text="hello", is_final=True)

    async def create_pipecat_pipeline(self, ctx: Any) -> None:
        return None

    async def start(self, host: HostContext) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready")


class _FakeConnector:
    @property
    def connector_id(self) -> str:
        return "demo-connector"

    @property
    def display_name(self) -> str:
        return "Demo Connector"

    @property
    def auth_mode(self) -> str:
        return "paired_ws"

    @property
    def supports_live_consult(self) -> bool:
        return False

    def connect_metadata(self, origin: str = "") -> ConnectorSetupInfo:
        return ConnectorSetupInfo(
            connector_id="demo-connector",
            display_name="Demo Connector",
            auth_mode="paired_ws",
            install_steps=("Step 1",),
        )

    async def on_paired(self, integration: Any, host: HostContext) -> None:
        return None

    async def on_connected(self, integration_id: str, peer: Any) -> None:
        return None

    async def on_disconnected(self, integration_id: str) -> None:
        return None

    async def on_revoked(self, integration_id: str) -> None:
        return None

    async def health(self, integration_id: str) -> ConnectorStatus:
        return ConnectorStatus(state="connected", connected_peers=1)

    async def answer(self, integration_id: str, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        yield AgentDelta(text="connector", is_final=True)


def _sample_entry_points(agent_instance_box: list[_FakeAgent] | None = None) -> list[_FakeEntryPoint]:
    def make_agent(cfg: PluginInstanceConfig, host: HostContext) -> _FakeAgent:
        inst = _FakeAgent(compatible_providers=("openai",))
        if agent_instance_box is not None:
            agent_instance_box.append(inst)
        return inst

    make_agent.compatible_model_providers = ("openai",)  # type: ignore[attr-defined]

    return [
        _FakeEntryPoint(
            name="demo-stt",
            dist=_FakeDist("vauxr"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="demo-stt",
                    name="Demo STT",
                    version="1.0.0",
                    capabilities=frozenset({"stt"}),
                    min_vauxr_version="2026.1.1",
                    description="Demo speech-to-text plugin",
                    settings_fields=(
                        SettingField("endpoint", "Endpoint URL", "string", default="http://localhost:10300"),
                        SettingField("threads", "Worker threads", "integer", default=2, min=1, max=16),
                        SettingField("vad", "Enable VAD", "boolean", default=True),
                        SettingField("language", "Language", "string", choices=("auto", "en", "es"), default="auto"),
                        SettingField("api_key", "API Key", "secret"),
                    ),
                ),
                factory=lambda cfg, host: _FakeSTT(),
            ),
        ),
        _FakeEntryPoint(
            name="demo-agent",
            dist=_FakeDist("vauxr-plugin-demo-agent"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="demo-agent",
                    name="Demo Router Agent",
                    version="2.1.0",
                    capabilities=frozenset({"agent"}),
                    min_vauxr_version="2026.1.1",
                    multi_instance=True,
                    description="Routes turns to a model profile or target agent",
                    settings_fields=(
                        SettingField("model_profile", "Model profile", "model_profile"),
                        SettingField("delegate_target", "Delegate target", "agent_target"),
                        SettingField("secret_token", "Router token", "secret", required=False),
                    ),
                    instance_settings_fields=(
                        SettingField("label", "Instance label", "string", default="default"),
                        SettingField("instance_secret", "Instance secret", "secret"),
                    ),
                ),
                factory=make_agent,
            ),
        ),
        _FakeEntryPoint(
            name="demo-helper",
            dist=_FakeDist("vauxr"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="demo-helper",
                    name="Demo Helper Agent",
                    version="1.0.0",
                    capabilities=frozenset({"agent"}),
                    min_vauxr_version="2026.1.1",
                ),
                factory=lambda cfg, host: _FakeAgent(compatible_providers=()),
            ),
        ),
        _FakeEntryPoint(
            name="demo-tts-rt-conn",
            dist=_FakeDist("vauxr"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="demo-tts",
                    name="Demo TTS",
                    version="1.0.0",
                    capabilities=frozenset({"tts"}),
                    min_vauxr_version="2026.1.1",
                ),
                factory=lambda cfg, host: _FakeTTS(),
            ),
        ),
        _FakeEntryPoint(
            name="demo-realtime",
            dist=_FakeDist("vauxr"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="demo-realtime",
                    name="Demo Realtime",
                    version="1.0.0",
                    capabilities=frozenset({"realtime"}),
                    min_vauxr_version="2026.1.1",
                ),
                factory=lambda cfg, host: _FakeRealtime(),
            ),
        ),
        _FakeEntryPoint(
            name="demo-connector",
            dist=_FakeDist("vauxr"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="demo-connector",
                    name="Demo Connector",
                    version="1.0.0",
                    capabilities=frozenset({"connector"}),
                    min_vauxr_version="2026.1.1",
                ),
                factory=lambda cfg, host: _FakeConnector(),
            ),
        ),
        _FakeEntryPoint(
            name="broken-plugin",
            dist=_FakeDist("vauxr-plugin-broken"),
            payload=ImportError("missing optional dependency"),
        ),
    ]


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("OPENCLAW_URL", "")
    monkeypatch.setenv("REALTIME_ENABLED", "0")
    reset_config()
    agent_registry._reset_for_tests()
    device_registry.reset()
    yield
    agent_registry._reset_for_tests()
    device_registry.reset()
    reset_config()


async def test_server_startup_and_shutdown_wires_plugin_host(tmp_path):
    agents_created: list[_FakeAgent] = []
    eps = [
        _FakeEntryPoint(
            name="boot-agent",
            dist=_FakeDist("vauxr"),
            payload=PluginDescriptor(
                manifest=PluginManifest(
                    id="boot-agent",
                    name="Boot Agent",
                    version="1.0.0",
                    capabilities=frozenset({"agent"}),
                    min_vauxr_version="2026.1.1",
                ),
                factory=lambda cfg, host: (agents_created.append(_FakeAgent()) or agents_created[-1]),
            ),
        )
    ]
    app = make_app()
    host = PluginHost(
        data_dir=tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: eps,
        usage_checker=_plugin_usage_checker,
    )
    app[PLUGIN_HOST] = host
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)

    async with TestClient(TestServer(app)) as client:
        assert app[APP_STATE].plugin_host is host
        assert app[PLUGIN_HOST] is host
        assert "boot-agent" in host.agent_registry
        assert len(agents_created) == 1
        assert agents_created[0].started is True
        assert agents_created[0].stopped is False

        headers = owner_headers(client)
        resp = await client.get("/api/plugins", headers=headers)
        assert resp.status == 200
        rows = await resp.json()
        boot = next(r for r in rows if r["id"] == "boot-agent")
        assert boot["enabled"] is True
        assert boot["status"] == "enabled"

    # After TestServer closes, _cleanup must have stopped the PluginHost cleanly.
    assert agents_created[0].stopped is True
    assert "boot-agent" not in host.agent_registry


async def test_plugins_api_discovery_capabilities_options_and_auth(tmp_path):
    # Seed provider profiles: one OpenAI (compatible), one Ollama (incompatible for demo-agent).
    pstore = ProviderStore(tmp_path)
    pstore.save(
        "openai-main",
        {
            "name": "OpenAI Primary",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "model": "gpt-4o-mini",
            "auth": "inline",
            "credential": "sk-super-secret-provider-key",
        },
    )
    pstore.save(
        "ollama-local",
        {
            "name": "Local Ollama",
            "provider": "ollama",
            "endpoint": "http://127.0.0.1:11434",
            "model": "llama3",
            "auth": "none",
        },
    )

    host = PluginHost(
        data_dir=tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: _sample_entry_points(),
    )
    await host.start()
    host.register_connector_binding("paired-openclaw", "demo-connector", "int-1", paired_valid=True)

    app = make_http_app()
    app[PLUGIN_HOST] = host

    async with TestClient(TestServer(app)) as client:
        # Unauthenticated requests must be rejected.
        assert (await client.get("/api/plugins")).status == 401
        assert (await client.patch("/api/plugins/demo-agent", json={"enabled": True})).status == 401
        assert (await client.get("/api/plugins/demo-stt/settings")).status == 401
        assert (await client.put("/api/plugins/demo-stt/settings", json={"values": {}})).status == 401

        headers = owner_headers(client)
        resp = await client.get("/api/plugins", headers=headers)
        assert resp.status == 200
        assert resp.headers["Cache-Control"] == "no-store"
        body = await resp.json()
        raw_text = json.dumps(body)
        assert "sk-super-secret-provider-key" not in raw_text

        by_id = {row["id"]: row for row in body}

        # All 5 capability kinds represented across discovered plugins.
        assert by_id["demo-stt"]["capabilities"] == ["stt"]
        assert by_id["demo-tts"]["capabilities"] == ["tts"]
        assert by_id["demo-realtime"]["capabilities"] == ["realtime"]
        assert by_id["demo-agent"]["capabilities"] == ["agent"]
        assert by_id["demo-connector"]["capabilities"] == ["connector"]

        # Bundled defaults to enabled; third-party defaults to disabled; broken is failed.
        assert by_id["demo-stt"]["enabled"] is True
        assert by_id["demo-stt"]["source"] == "bundled"
        assert by_id["demo-agent"]["enabled"] is False
        assert by_id["demo-agent"]["multi_instance"] is True
        assert by_id["demo-agent"]["source"] == "third_party"
        assert by_id["broken-plugin"]["status"] == "failed"
        assert by_id["broken-plugin"]["error_code"] == "import_error"
        assert "missing optional dependency" in by_id["broken-plugin"]["error"]

        # Model profile options filtered by compatible_model_providers ("openai" only, no ollama, no api_key).
        agent_opts = by_id["demo-agent"]["options"]
        assert agent_opts["model_profiles_supported"] is True
        assert [p["id"] for p in agent_opts["model_profiles"]] == ["openai-main"]
        assert "api_key" not in agent_opts["model_profiles"][0]
        assert "credential" not in agent_opts["model_profiles"][0]

        # Agent targets include enabled Agents and paired connectors (excluding self).
        target_ids = {t["id"]: t["kind"] for t in agent_opts["agent_targets"]}
        assert target_ids["demo-helper"] == "agent"
        assert target_ids["paired-openclaw"] == "connector"
        assert "demo-agent" not in target_ids

        # Helper agent with compatible_model_providers=() marks model_profiles_supported=False.
        assert by_id["demo-helper"]["options"]["model_profiles_supported"] is False
        assert by_id["demo-helper"]["options"]["model_profiles"] == []

    await host.stop()


async def test_hot_enable_disable_and_active_usage_conflict(tmp_path):
    host = PluginHost(
        data_dir=tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: _sample_entry_points(),
        usage_checker=_plugin_usage_checker,
    )
    await host.start()
    app = make_http_app()
    app[PLUGIN_HOST] = host

    async with TestClient(TestServer(app)) as client:
        headers = owner_headers(client)

        # Enable disabled third-party plugin -> 200 and live registry updated.
        res = await client.patch("/api/plugins/demo-agent", json={"enabled": True}, headers=headers)
        assert res.status == 200
        payload = await res.json()
        assert payload["enabled"] is True
        assert payload["status"] == "enabled"
        assert "demo-agent" in host.agent_registry

        # Enabling a failed plugin -> 400.
        failed_res = await client.patch("/api/plugins/broken-plugin", json={"enabled": True}, headers=headers)
        assert failed_res.status == 400

        # Unknown plugin -> 404.
        missing_res = await client.patch("/api/plugins/does-not-exist", json={"enabled": True}, headers=headers)
        assert missing_res.status == 404

        # Reference demo-stt in data/speech.json -> disabling must return 409 Conflict with details.
        (tmp_path / "speech.json").write_text(
            json.dumps({"defaults": {"stt_backend": "demo-stt"}, "devices": {}, "agents": {}}),
            encoding="utf-8",
        )
        conflict_res = await client.patch("/api/plugins/demo-stt", json={"enabled": False}, headers=headers)
        assert conflict_res.status == 409
        conflict_body = await conflict_res.json()
        assert conflict_body["conflicts"] == [
            {"kind": "speech_default", "slot": "stt_backend", "target": "demo-stt"}
        ]
        assert "demo-stt" in host.stt_registry

        # Disabling an unused plugin succeeds -> 200 and removed from registry.
        disable_res = await client.patch("/api/plugins/demo-agent", json={"enabled": False}, headers=headers)
        assert disable_res.status == 200
        assert (await disable_res.json())["enabled"] is False
        assert "demo-agent" not in host.agent_registry

    await host.stop()


async def test_settings_persistence_secret_masking_and_tier2_instances(tmp_path):
    host = PluginHost(
        data_dir=tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: _sample_entry_points(),
    )
    await host.start()
    app = make_http_app()
    app[PLUGIN_HOST] = host

    async with TestClient(TestServer(app)) as client:
        headers = owner_headers(client)

        # Tier 1 settings save with secret.
        put_res = await client.put(
            "/api/plugins/demo-stt/settings",
            json={
                "values": {
                    "endpoint": "http://stt.local:10300",
                    "threads": 4,
                    "vad": False,
                    "language": "en",
                },
                "secrets": {"api_key": "stt-secret-value-123"},
                "clear_secrets": [],
            },
            headers=headers,
        )
        assert put_res.status == 200
        data = await put_res.json()
        assert data["values"] == {
            "endpoint": "http://stt.local:10300",
            "threads": 4,
            "vad": False,
            "language": "en",
        }
        assert data["secrets"] == {"api_key": True}
        assert "stt-secret-value-123" not in json.dumps(data)

        # Verify secret file is mode 0600 and non-secret file contains no secret.
        secrets_path = tmp_path / "settings-secrets.json"
        settings_path = tmp_path / "plugin-settings.json"
        assert stat.S_IMODE(secrets_path.stat().st_mode) == 0o600
        assert "stt-secret-value-123" not in settings_path.read_text(encoding="utf-8")

        # GET settings returns masked view.
        get_res = await client.get("/api/plugins/demo-stt/settings", headers=headers)
        assert get_res.status == 200
        get_data = await get_res.json()
        assert get_data["secrets"] == {"api_key": True}
        assert "stt-secret-value-123" not in json.dumps(get_data)

        # Updating non-secret retains secret; clearing removes it.
        retain_res = await client.put(
            "/api/plugins/demo-stt/settings",
            json={"values": {"threads": 8}, "secrets": {}, "clear_secrets": []},
            headers=headers,
        )
        assert retain_res.status == 200
        assert (await retain_res.json())["secrets"] == {"api_key": True}
        assert host.get_plugin_config("demo-stt").secrets["api_key"] == "stt-secret-value-123"

        clear_res = await client.put(
            "/api/plugins/demo-stt/settings",
            json={"values": {}, "secrets": {}, "clear_secrets": ["api_key"]},
            headers=headers,
        )
        assert clear_res.status == 200
        assert (await clear_res.json())["secrets"] == {"api_key": False}
        assert "api_key" not in host.get_plugin_config("demo-stt").secrets

        # Invalid bounds/type rejected with 400.
        bad_res = await client.put(
            "/api/plugins/demo-stt/settings",
            json={"values": {"threads": 999}},
            headers=headers,
        )
        assert bad_res.status == 400

        # Tier 2 instance settings persistence & secret masking.
        inst_put = await client.put(
            "/api/plugins/demo-agent/instances/office-router/settings",
            json={
                "values": {"label": "Office Router"},
                "secrets": {"instance_secret": "inst-secret-xyz"},
                "clear_secrets": [],
            },
            headers=headers,
        )
        assert inst_put.status == 200
        inst_data = await inst_put.json()
        assert inst_data["values"] == {"label": "Office Router"}
        assert inst_data["secrets"] == {"instance_secret": True}
        assert "inst-secret-xyz" not in json.dumps(inst_data)

        inst_get = await client.get(
            "/api/plugins/demo-agent/instances/office-router/settings",
            headers=headers,
        )
        assert inst_get.status == 200
        assert (await inst_get.json())["values"] == {"label": "Office Router"}

    await host.stop()


@pytest.mark.asyncio
async def test_plugin_test_connection_and_credential_status(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_TEST_API_KEY", "env-super-secret-token")
    reset_config()

    class _ConfigurableSTT(_FakeSTT):
        def __init__(self, status_factory: Callable[[], Awaitable[ReadinessStatus]]) -> None:
            self._status_factory = status_factory

        async def readiness(self) -> ReadinessStatus:
            return await self._status_factory()

    current_result: dict[str, Any] = {"mode": "ready"}

    async def _status_factory() -> ReadinessStatus:
        mode = current_result["mode"]
        if mode == "ready":
            return ReadinessStatus(state="ready", detail="endpoint=https://api.example.com")
        if mode == "unconfigured":
            return ReadinessStatus(state="unconfigured", detail="API key is not configured")
        if mode == "leak":
            return ReadinessStatus(
                state="unavailable",
                detail="Upstream failed with env-super-secret-token and saved-secret-xyz",
            )
        if mode == "boom":
            raise RuntimeError("secret-in-exception: env-super-secret-token")
        return ReadinessStatus(state="unavailable", detail="Service unreachable")

    manifest_enabled = PluginManifest(
        id="probe-stt",
        name="Probe STT",
        version="1.0.0",
        capabilities=frozenset({"stt"}),
        min_vauxr_version="0.0.0.dev0",
        settings_fields=(
            SettingField("api_key", "API Key", "secret", required=False, env_var="DEMO_TEST_API_KEY"),
        ),
    )
    manifest_disabled = PluginManifest(
        id="disabled-stt",
        name="Disabled STT",
        version="1.0.0",
        capabilities=frozenset({"stt"}),
        min_vauxr_version="0.0.0.dev0",
    )

    eps = [
        _FakeEntryPoint(
            "probe-stt",
            lambda: PluginDescriptor(manifest=manifest_enabled, factory=lambda cfg, h: _ConfigurableSTT(_status_factory)),
            dist=_FakeDist("vauxr"),
        ),
        _FakeEntryPoint(
            "disabled-stt",
            lambda: PluginDescriptor(manifest=manifest_disabled, factory=lambda cfg, h: _FakeSTT()),
            dist=_FakeDist("vauxr-plugin-third-party"),
        ),
    ]
    host = PluginHost(data_dir=tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host.start()
    app = make_http_app()
    app[PLUGIN_HOST] = host

    async with TestClient(TestServer(app)) as client:
        headers = owner_headers(client)

        # Unauthenticated request rejected with 401
        unauth = await client.post("/api/plugins/probe-stt/test")
        assert unauth.status == 401

        # 404 for unknown plugin
        missing = await client.post("/api/plugins/does-not-exist/test", headers=headers)
        assert missing.status == 404

        # 409 for disabled plugin
        disabled = await client.post("/api/plugins/disabled-stt/test", headers=headers)
        assert disabled.status == 409

        # Ready
        ok = await client.post("/api/plugins/probe-stt/test", headers=headers)
        assert ok.status == 200
        assert await ok.json() == {"state": "ready", "detail": "endpoint=https://api.example.com"}

        # Unconfigured
        current_result["mode"] = "unconfigured"
        unconf = await client.post("/api/plugins/probe-stt/test", headers=headers)
        assert unconf.status == 200
        assert await unconf.json() == {"state": "unconfigured", "detail": "API key is not configured"}

        # Save a secret and verify credential_status in GET /api/plugins and PUT /settings
        put_res = await client.put(
            "/api/plugins/probe-stt/settings",
            json={
                "values": {},
                "secrets": {"api_key": "saved-secret-xyz"},
                "clear_secrets": [],
                "secret_sources": {"api_key": "saved"},
            },
            headers=headers,
        )
        assert put_res.status == 200
        put_body = await put_res.json()
        assert put_body["credential_status"]["api_key"] == {
            "env_var": "DEMO_TEST_API_KEY",
            "env_configured": True,
            "saved_configured": True,
            "source": "saved",
            "effective": "saved",
        }
        assert "saved-secret-xyz" not in json.dumps(put_body)

        list_res = await client.get("/api/plugins", headers=headers)
        assert list_res.status == 200
        probe_entry = next(item for item in await list_res.json() if item["id"] == "probe-stt")
        assert probe_entry["settings"]["credential_status"]["api_key"]["effective"] == "saved"

        # Secret scrubbing on detail and safe error handling on exceptions
        current_result["mode"] = "leak"
        leak_res = await client.post("/api/plugins/probe-stt/test", headers=headers)
        assert leak_res.status == 200
        leak_body = await leak_res.json()
        assert leak_body["state"] == "unavailable"
        assert "env-super-secret-token" not in leak_body["detail"]
        assert "saved-secret-xyz" not in leak_body["detail"]

        current_result["mode"] = "boom"
        boom_res = await client.post("/api/plugins/probe-stt/test", headers=headers)
        assert boom_res.status == 200
        boom_body = await boom_res.json()
        assert boom_body == {"state": "unavailable", "detail": "Connection test failed."}
        assert "env-super-secret-token" not in json.dumps(boom_body)

    await host.stop()


async def test_instance_settings_excludes_self_and_syncs_model_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    agent_registry._reset_for_tests()
    ProviderStore(tmp_path).save(
        "fast-ollama",
        {
            "name": "Fast Ollama",
            "provider": "ollama",
            "endpoint": "http://127.0.0.1:11434",
            "model": "qwen2.5:3b",
            "auth": "none",
        },
    )
    app = make_http_app()
    async with TestClient(TestServer(app)) as client:
        headers = owner_headers(client)
        # Create two delegator instances through the agents API.
        defs_res = await client.get("/api/agents/definitions", headers=headers)
        assert defs_res.status == 200
        defs = {d["id"]: d for d in (await defs_res.json())["definitions"]}
        assert defs["delegator"]["has_instance_settings"] is True

        create_a = await client.post(
            "/api/agents",
            json={"definition_id": "delegator", "name": "Kitchen Fast"},
            headers=headers,
        )
        assert create_a.status == 201
        agent_a = await create_a.json()

        create_b = await client.post(
            "/api/agents",
            json={"definition_id": "delegator", "name": "Office Fast"},
            headers=headers,
        )
        assert create_b.status == 201
        agent_b = await create_b.json()

        # /api/agents exposes plugin_id and instance_settings_schema generically.
        list_res = await client.get("/api/agents", headers=headers)
        assert list_res.status == 200
        by_id = {row["id"]: row for row in await list_res.json()}
        assert by_id[agent_a["id"]]["plugin_id"] == "delegator"
        assert [f["key"] for f in by_id[agent_a["id"]]["instance_settings_schema"]] == [
            "model_profile",
            "target_agent",
            "system_prompt",
        ]

        # Instance settings GET returns full metadata and excludes agent_a itself.
        get_res = await client.get(
            f"/api/plugins/delegator/instances/{agent_a['id']}/settings",
            headers=headers,
        )
        assert get_res.status == 200
        body = await get_res.json()
        assert body["options"]["model_profiles_supported"] is True
        assert [p["id"] for p in body["options"]["model_profiles"]] == ["fast-ollama"]
        target_ids = {t["id"] for t in body["options"]["agent_targets"]}
        assert agent_a["id"] not in target_ids
        assert agent_b["id"] in target_ids

        # Self-targeting is rejected by server-side validation.
        self_res = await client.put(
            f"/api/plugins/delegator/instances/{agent_a['id']}/settings",
            json={"values": {"target_agent": agent_a["id"]}, "secrets": {}, "clear_secrets": []},
            headers=headers,
        )
        assert self_res.status == 400

        # Saving model_profile via instance settings is read back via /api/agents/{id}/runtime.
        put_res = await client.put(
            f"/api/plugins/delegator/instances/{agent_a['id']}/settings",
            json={
                "values": {
                    "model_profile": "fast-ollama",
                    "target_agent": agent_b["id"],
                    "system_prompt": "Line 1\nLine 2",
                },
                "secrets": {},
                "clear_secrets": [],
            },
            headers=headers,
        )
        assert put_res.status == 200
        rt_get = await client.get(f"/api/agents/{agent_a['id']}/runtime", headers=headers)
        assert rt_get.status == 200
        rt_body = await rt_get.json()
        assert rt_body["profile_id"] == "fast-ollama"
        assert rt_body["status"] == "configured"

        # Updating model_profile via /api/agents/{id}/runtime writes back to the same instance setting.
        ProviderStore(tmp_path).save(
            "second-ollama",
            {
                "name": "Second Ollama",
                "provider": "ollama",
                "endpoint": "http://127.0.0.1:11434",
                "model": "llama3.2:3b",
                "auth": "none",
            },
        )
        rt_post = await client.post(
            f"/api/agents/{agent_a['id']}/runtime",
            json={"profile_id": "second-ollama"},
            headers=headers,
        )
        assert rt_post.status == 200
        get_after = await client.get(
            f"/api/plugins/delegator/instances/{agent_a['id']}/settings",
            headers=headers,
        )
        assert get_after.status == 200
        assert (await get_after.json())["values"]["model_profile"] == "second-ollama"

