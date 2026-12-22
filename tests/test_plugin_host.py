"""Comprehensive unit tests for PluginHost runtime, discovery, lifecycle, and HostContext."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest

from vauxr.plugin_api import (
    AgentCapabilities,
    AgentDelta,
    AnnounceResult,
    ConnectorPeerInfo,
    ConnectorSetupInfo,
    ConnectorStatus,
    ConsultCycleError,
    ConsultDepthError,
    HostContext,
    PairedIntegrationInfo,
    PipecatSessionContext,
    PluginConflictError,
    PluginDescriptor,
    PluginError,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    RealtimeSessionContext,
    SettingField,
    TurnContext,
    VoiceInfo,
)
from vauxr.plugins.host import PluginHost
from vauxr.settings.providers import ProviderStore
from vauxr.speech.models import Selection


@dataclass
class FakeDist:
    name: str


@dataclass
class FakeEntryPoint:
    name: str
    loader: Callable[[], Any]
    dist: FakeDist | None
    value: str = ""

    def load(self) -> Any:
        return self.loader()


class StubSTT:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False

    async def start(self, host: HostContext) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def transcribe(
        self, chunks: Sequence[bytes], *, sample_rate: int = 16000, timeout: float = 30.0, device_id: str | None = None
    ) -> str:
        return "transcribed"

    def create_pipecat_stt(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
    ):
        return None

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus("ready")


class StubTTS:
    async def synthesize(
        self, text: str, *, voice_id: str, target_rate: int | None = None, abort_event=None, on_sample_rate=None, device_id=None
    ) -> AsyncIterator[bytes]:
        if on_sample_rate is not None:
            on_sample_rate(16000)
        yield b"\x00\x00"

    def create_pipecat_tts(self, *, selection: Callable[[], Selection], device_id: str | None = None):
        return None

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        return (VoiceInfo(id="v1", name="Voice One"),)

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus("ready")


class StubRealtime:
    def create_pipecat_live_service(
        self, *, session: RealtimeSessionContext, host: HostContext, voice_id: str, model: str, instructions: str, messages, output_gain_db: float
    ):
        return object()

    async def speak_followup(self, service, text: str, *, follow_up: bool = False) -> None:
        return None

    async def seed_followup_context(self, service, text: str) -> None:
        return None

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        return (VoiceInfo(id="live1", name="Live Voice"),)

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus("ready")


class StubAgent:
    def __init__(
        self,
        name: str = "agent",
        *,
        host: HostContext | None = None,
        compatible_model_providers: tuple[str, ...] = (),
        handler: Callable[[TurnContext, HostContext | None], Awaitable[str]] | None = None,
        fail_start: bool = False,
    ) -> None:
        self.name = name
        self.host = host
        self._caps = AgentCapabilities(compatible_model_providers=compatible_model_providers)
        self._handler = handler
        self._fail_start = fail_start
        self.started = False
        self.stopped = False

    @property
    def capabilities(self) -> AgentCapabilities:
        return self._caps

    async def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        if self._handler is not None:
            reply = await self._handler(turn_ctx, self.host)
            yield AgentDelta(text=reply, is_final=True)
            return
        yield AgentDelta(text=f"{self.name}:", is_final=False)
        yield AgentDelta(text=turn_ctx.text, is_final=True)

    async def create_pipecat_pipeline(self, ctx: PipecatSessionContext):
        return None

    async def start(self, host: HostContext) -> None:
        if self._fail_start:
            raise RuntimeError("boom during start")
        self.host = host
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus("ready")


class StubConnector:
    def __init__(
        self,
        cid: str = "paired-conn",
        *,
        auth_mode: Literal["paired_ws", "outbound_token"] = "paired_ws",
    ) -> None:
        self._cid = cid
        self._auth_mode = auth_mode
        self.stopped = False

    @property
    def connector_id(self) -> str:
        return self._cid

    @property
    def display_name(self) -> str:
        return "Paired Connector"

    @property
    def auth_mode(self) -> Literal["paired_ws", "outbound_token"]:
        return self._auth_mode

    @property
    def supports_live_consult(self) -> bool:
        return False

    def connect_metadata(self, origin: str) -> ConnectorSetupInfo:
        return ConnectorSetupInfo(
            connector_id=self._cid,
            display_name="Paired Connector",
            auth_mode=self._auth_mode,
            install_steps=("Step 1",),
        )

    async def on_paired(self, integration: PairedIntegrationInfo, host: HostContext) -> None:
        return None

    async def on_connected(self, integration_id: str, peer: ConnectorPeerInfo) -> None:
        return None

    async def on_disconnected(self, integration_id: str) -> None:
        return None

    async def on_revoked(self, integration_id: str) -> None:
        return None

    async def health(self, integration_id: str) -> ConnectorStatus:
        return ConnectorStatus("connected", connected_peers=1)

    async def answer(self, integration_id: str, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        yield AgentDelta(text=f"connector[{integration_id}]:{turn_ctx.text}", is_final=True)

    async def stop(self) -> None:
        self.stopped = True


def _make_ep(
    plugin_id: str,
    capabilities: frozenset[str],
    factory: Callable[[PluginInstanceConfig, HostContext], Any],
    *,
    bundled: bool = False,
    version: str = "1.0.0",
    min_vauxr_version: str = "2026.1.0",
    multi_instance: bool = False,
    settings_fields: tuple[SettingField, ...] = (),
    instance_settings_fields: tuple[SettingField, ...] = (),
) -> FakeEntryPoint:
    manifest = PluginManifest(
        id=plugin_id,
        name=f"Plugin {plugin_id}",
        version=version,
        capabilities=capabilities,  # type: ignore[arg-type]
        min_vauxr_version=min_vauxr_version,
        multi_instance=multi_instance,
        settings_fields=settings_fields,
        instance_settings_fields=instance_settings_fields,
    )
    descriptor = PluginDescriptor(manifest=manifest, factory=factory)
    return FakeEntryPoint(
        name=plugin_id,
        loader=lambda: (lambda: descriptor),
        dist=FakeDist("vauxr" if bundled else f"third-party-{plugin_id}"),
    )


async def test_discovery_isolation_and_installed_not_active(tmp_path: Path):
    def crashing_import():
        raise ImportError("missing native lib")

    eps = [
        FakeEntryPoint("broken-import", crashing_import, FakeDist("broken-pkg")),
        _make_ep("whisper", frozenset({"stt"}), lambda cfg, h: StubSTT(), bundled=True),
        _make_ep("acme-tts", frozenset({"tts"}), lambda cfg, h: StubTTS(), bundled=False),
        _make_ep("crashing-start", frozenset({"agent"}), lambda cfg, h: StubAgent(fail_start=True), bundled=True),
    ]
    host = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host.start()

    # Broken import & crashing start never crash startup or block healthy plugins.
    assert host.plugins["broken-import"].state == "failed"
    assert host.plugins["broken-import"].error_code == "import_error"
    assert host.plugins["crashing-start"].state == "failed"
    assert host.plugins["crashing-start"].error_code == "start_failed"

    # Bundled healthy plugin defaults to enabled.
    assert host.plugins["whisper"].state == "enabled"
    assert "whisper" in host.stt_registry

    # Third-party plugin adheres to installed != active invariant.
    assert host.plugins["acme-tts"].state == "disabled"
    assert "acme-tts" not in host.tts_registry

    await host.stop()


async def test_fail_closed_manifest_validation_and_duplicate_ids(tmp_path: Path):
    bad_id = _make_ep("bad id!", frozenset({"stt"}), lambda cfg, h: StubSTT())
    bad_ver = _make_ep("bad-ver", frozenset({"stt"}), lambda cfg, h: StubSTT(), version="not-a-version")
    too_new = _make_ep("too-new", frozenset({"stt"}), lambda cfg, h: StubSTT(), min_vauxr_version="2099.1.0")
    empty_caps = _make_ep("empty-caps", frozenset(), lambda cfg, h: StubSTT())
    unknown_cap = _make_ep("unknown-cap", frozenset({"telepathy"}), lambda cfg, h: StubSTT())

    # Duplicate IDs: third-party cannot shadow bundled; two third-party both fail.
    bundled_dup = _make_ep("whisper", frozenset({"stt"}), lambda cfg, h: StubSTT(), bundled=True)
    shadow_dup = _make_ep("whisper", frozenset({"stt"}), lambda cfg, h: StubSTT(), bundled=False)
    tp_dup_1 = _make_ep("conflict-tp", frozenset({"tts"}), lambda cfg, h: StubTTS(), bundled=False)
    tp_dup_2 = _make_ep("conflict-tp", frozenset({"tts"}), lambda cfg, h: StubTTS(), bundled=False)

    # Adapter protocol mismatch: declares tts but factory returns object().
    bad_adapter = _make_ep("bad-adapter", frozenset({"tts"}), lambda cfg, h: object(), bundled=False)

    eps = [bad_id, bad_ver, too_new, empty_caps, unknown_cap, bundled_dup, shadow_dup, tp_dup_1, tp_dup_2, bad_adapter]
    host = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    host.discover()

    assert host.plugins["bad id!"].state == "failed"
    assert host.plugins["bad-ver"].state == "failed"
    assert host.plugins["too-new"].state == "failed"
    assert host.plugins["too-new"].error_code == "incompatible_version"
    assert host.plugins["empty-caps"].state == "failed"
    assert host.plugins["unknown-cap"].state == "failed"

    # Bundled whisper survives; third-party shadow is recorded in failed_entries.
    assert host.plugins["whisper"].origin == "bundled"
    assert host.plugins["whisper"].state == "disabled"
    assert any(f.id == "whisper" and f.error_code == "duplicate_id" and f.origin == "third_party" for f in host.failed_entries)

    # Two third-party duplicates both fail closed.
    assert host.plugins["conflict-tp"].state == "failed"
    assert host.plugins["conflict-tp"].error_code == "duplicate_id"

    # Protocol verification rejects bad adapter on enable.
    with pytest.raises(PluginError):
        await host.enable_plugin("bad-adapter")
    assert "bad-adapter" not in host.tts_registry


async def test_dev_version_gate_allows_override_or_rejects(tmp_path: Path):
    ep = _make_ep("future-plugin", frozenset({"stt"}), lambda cfg, h: StubSTT(), min_vauxr_version="2026.12.16")
    host_allow = PluginHost(tmp_path, vauxr_version="0.0.0.dev0", allow_dev_version=True, entry_points_loader=lambda: [ep])
    host_allow.discover()
    assert host_allow.plugins["future-plugin"].state == "disabled"

    host_allow_vcs = PluginHost(
        tmp_path, vauxr_version="0.0.0.dev1+g44d0ebc75", allow_dev_version=True, entry_points_loader=lambda: [ep]
    )
    host_allow_vcs.discover()
    assert host_allow_vcs.plugins["future-plugin"].state == "disabled"

    host_strict = PluginHost(tmp_path, vauxr_version="0.0.0.dev0", allow_dev_version=False, entry_points_loader=lambda: [ep])
    host_strict.discover()
    assert host_strict.plugins["future-plugin"].state == "failed"
    assert host_strict.plugins["future-plugin"].error_code == "incompatible_version"

    host_strict_vcs = PluginHost(
        tmp_path, vauxr_version="0.0.0.dev1+g44d0ebc75", allow_dev_version=False, entry_points_loader=lambda: [ep]
    )
    host_strict_vcs.discover()
    assert host_strict_vcs.plugins["future-plugin"].state == "failed"
    assert host_strict_vcs.plugins["future-plugin"].error_code == "incompatible_version"


async def test_plugins_json_persistence_and_reload(tmp_path: Path):
    eps = [
        _make_ep("whisper", frozenset({"stt"}), lambda cfg, h: StubSTT(), bundled=True),
        _make_ep("acme-tts", frozenset({"tts"}), lambda cfg, h: StubTTS(), bundled=False),
    ]
    host1 = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host1.start()
    assert host1.plugins["whisper"].state == "enabled"
    assert host1.plugins["acme-tts"].state == "disabled"

    await host1.enable_plugin("acme-tts")
    await host1.disable_plugin("whisper")
    await host1.stop()

    persisted = json.loads((tmp_path / "plugins.json").read_text())
    assert persisted["version"] == 1
    assert persisted["plugins"]["acme-tts"]["enabled"] is True
    assert persisted["plugins"]["whisper"]["enabled"] is False

    # Reload into a brand-new PluginHost (also simulate an uninstalled plugin remaining in plugins.json).
    persisted["plugins"]["removed-plugin"] = {"enabled": True, "origin": "third_party"}
    (tmp_path / "plugins.json").write_text(json.dumps(persisted))

    host2 = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host2.start()
    assert host2.plugins["acme-tts"].state == "enabled"
    assert "acme-tts" in host2.tts_registry
    assert host2.plugins["whisper"].state == "disabled"
    assert "whisper" not in host2.stt_registry
    await host2.stop()


async def test_hot_enable_disable_all_five_registries_and_active_usage_guard(tmp_path: Path):
    live_conflicts: list[dict[str, str]] = []
    eps = [
        _make_ep("p-stt", frozenset({"stt"}), lambda cfg, h: StubSTT()),
        _make_ep("p-tts", frozenset({"tts"}), lambda cfg, h: StubTTS()),
        _make_ep("p-live", frozenset({"realtime"}), lambda cfg, h: StubRealtime()),
        _make_ep("p-agent", frozenset({"agent"}), lambda cfg, h: StubAgent("p-agent")),
        _make_ep("p-conn", frozenset({"connector"}), lambda cfg, h: StubConnector("p-conn")),
    ]
    host = PluginHost(
        tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: eps,
        usage_checker=lambda pid, inst: [c for c in live_conflicts if c.get("plugin_id") == pid],
    )
    await host.start()

    for pid, cap in (("p-stt", "stt"), ("p-tts", "tts"), ("p-live", "realtime"), ("p-agent", "agent"), ("p-conn", "connector")):
        assert pid not in host.registry_for(cap)  # type: ignore[arg-type]
        await host.enable_plugin(pid)
        assert pid in host.registry_for(cap)  # type: ignore[arg-type]

    # Static speech.json reference blocks disable of p-tts.
    (tmp_path / "speech.json").write_text(json.dumps({
        "version": 1,
        "defaults": {"tts_backend": "p-tts"},
        "devices": {},
    }))
    with pytest.raises(PluginConflictError) as exc_info:
        await host.disable_plugin("p-tts")
    assert any(c["kind"] == "speech_default" for c in exc_info.value.conflicts)
    assert "p-tts" in host.tts_registry

    # force=True permits disabling static references.
    await host.disable_plugin("p-tts", force=True)
    assert "p-tts" not in host.tts_registry

    # Paired connector binding blocks disable of p-conn.
    host.register_connector_binding("ext-agent", "p-conn", "int-1", paired_valid=True)
    with pytest.raises(PluginConflictError):
        await host.disable_plugin("p-conn")
    host.unregister_connector_binding("ext-agent")
    await host.disable_plugin("p-conn")
    assert "p-conn" not in host.connector_registry

    # Active in-flight turn blocks even force=True.
    live_conflicts.append({"kind": "active_turn", "plugin_id": "p-agent", "device_id": "dev-1"})
    with pytest.raises(PluginConflictError):
        await host.disable_plugin("p-agent", force=True)
    assert "p-agent" in host.agent_registry

    live_conflicts.clear()
    for pid, cap in (("p-stt", "stt"), ("p-live", "realtime"), ("p-agent", "agent")):
        await host.disable_plugin(pid)
        assert pid not in host.registry_for(cap)  # type: ignore[arg-type]


async def test_consult_agent_cycle_depth_and_uniform_routing(tmp_path: Path):
    async def call_target(next_id: str):
        async def handler(turn: TurnContext, h: HostContext | None) -> str:
            assert h is not None
            res = await h.consult_agent(next_id, f"{turn.text}->{next_id}", device_id=turn.device_id)
            return res.text
        return handler

    h_a = await call_target("agent-b")
    h_b_cycle = await call_target("agent-a")
    h_b_chain = await call_target("agent-c")
    h_c_chain = await call_target("agent-d")
    h_d_chain = await call_target("agent-e")

    eps = [
        _make_ep("agent-a", frozenset({"agent"}), lambda cfg, h: StubAgent("a", host=h, handler=h_a), bundled=True),
        _make_ep("agent-b", frozenset({"agent"}), lambda cfg, h: StubAgent("b", host=h, handler=h_b_cycle), bundled=True),
        _make_ep("chain-1", frozenset({"agent"}), lambda cfg, h: StubAgent("c1", host=h, handler=h_b_chain), bundled=True),
        _make_ep("agent-c", frozenset({"agent"}), lambda cfg, h: StubAgent("c", host=h, handler=h_c_chain), bundled=True),
        _make_ep("agent-d", frozenset({"agent"}), lambda cfg, h: StubAgent("d", host=h, handler=h_d_chain), bundled=True),
        _make_ep("agent-e", frozenset({"agent"}), lambda cfg, h: StubAgent("e", host=h), bundled=True),
        _make_ep("leaf", frozenset({"agent"}), lambda cfg, h: StubAgent("leaf", host=h), bundled=True),
        _make_ep("openclaw", frozenset({"connector"}), lambda cfg, h: StubConnector("openclaw"), bundled=True),
    ]
    announced: list[tuple[str, str, bool]] = []

    async def fake_announce(device_id: str, text: str, follow_up: bool, key: str | None) -> AnnounceResult:
        announced.append((device_id, text, follow_up))
        return AnnounceResult("played")

    host = PluginHost(
        tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: eps,
        announce_dispatcher=fake_announce,
    )
    await host.start()
    host.register_connector_binding("paired-bot", "openclaw", "int-42", paired_valid=True)
    host.register_connector_binding("revoked-bot", "openclaw", "int-99", paired_valid=False)

    ctx_a = host.context_for("agent-a")
    # Direct self-cycle A -> A.
    with pytest.raises(ConsultCycleError):
        await ctx_a.consult_agent("agent-a", "ping", device_id="dev-1")

    # Indirect cycle A -> B -> A.
    with pytest.raises(ConsultCycleError):
        await ctx_a.consult_agent("agent-b", "ping", device_id="dev-1")

    # Max depth guard (MAX_CONSULT_DEPTH=3): chain-1 -> agent-c -> agent-d -> agent-e exceeds 3 hops.
    ctx_leaf = host.context_for("leaf")
    with pytest.raises(ConsultDepthError):
        await ctx_leaf.consult_agent("chain-1", "start", device_id="dev-1")

    # Uniform routing: Agent AND paired ConnectorAdapter both succeed via consult_agent.
    res_agent = await ctx_a.consult_agent("leaf", "hello", device_id="dev-1")
    assert res_agent.text == "leaf:hello"

    res_conn = await ctx_a.consult_agent("paired-bot", "status", device_id="dev-1")
    assert res_conn.text == "connector[int-42]:status"

    # Revoked paired connector is denied fail-closed.
    with pytest.raises(ValueError, match="revoked|not paired"):
        await ctx_a.consult_agent("revoked-bot", "status", device_id="dev-1")

    # Background consultation returns yielded=True immediately and announces on completion.
    bg_res = await ctx_a.consult_agent("leaf", "async-job", device_id="dev-1", background=True)
    assert bg_res.yielded is True
    assert bg_res.text == ""
    await asyncio.sleep(0.05)
    assert announced == [("dev-1", "leaf:async-job", False)]

    await host.stop()


async def test_host_announce_validation_dedup_and_delegation(tmp_path: Path):
    calls: list[tuple[str, str, bool, str | None]] = []

    async def dispatcher(device_id: str, text: str, follow_up: bool, key: str | None) -> AnnounceResult:
        calls.append((device_id, text, follow_up, key))
        return AnnounceResult("queued")

    eps = [_make_ep("notifier", frozenset({"agent"}), lambda cfg, h: StubAgent("notifier"), bundled=True)]
    host = PluginHost(
        tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: eps,
        announce_dispatcher=dispatcher,
    )
    await host.start()
    ctx = host.context_for("notifier")

    # Empty or oversized text is rejected fail-closed.
    assert (await ctx.announce("dev-1", "   ")).status == "rejected"
    assert (await ctx.announce("dev-1", "x" * 2001)).status == "rejected"

    # [[follow_up]] tag is stripped and converted to follow_up=True.
    r1 = await ctx.announce("dev-1", "Dinner is ready [[follow_up]]", idempotency_key="k1")
    assert r1.status == "queued"
    assert calls == [("dev-1", "Dinner is ready", True, "k1")]

    # Duplicate idempotency_key is deduplicated.
    r2 = await ctx.announce("dev-1", "Dinner is ready", idempotency_key="k1")
    assert r2.status == "duplicate"
    assert len(calls) == 1

    # Default core announcements wiring returns offline when device is not connected.
    host_real = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host_real.start()
    r_offline = await host_real.context_for("notifier").announce("missing-device", "Hello")
    assert r_offline.status == "offline"

    await host.stop()
    await host_real.stop()


async def test_resolve_model_profile_fail_closed_enforcement(tmp_path: Path):
    providers = ProviderStore(tmp_path)
    providers.save(
        "openai-main",
        {
            "name": "OpenAI Main",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "model": "gpt-5-mini",
            "auth": "inline",
            "credential": "sk-secret-inline-token",
        },
    )
    providers.save(
        "ollama-local",
        {
            "name": "Ollama Local",
            "provider": "ollama",
            "endpoint": "http://127.0.0.1:11434",
            "model": "llama3",
            "auth": "none",
        },
    )

    eps = [
        _make_ep("agent-none", frozenset({"agent"}), lambda cfg, h: StubAgent("none", compatible_model_providers=()), bundled=True),
        _make_ep("agent-openai", frozenset({"agent"}), lambda cfg, h: StubAgent("oa", compatible_model_providers=("openai",)), bundled=True),
        _make_ep("tts-only", frozenset({"tts"}), lambda cfg, h: StubTTS(), bundled=True),
    ]
    host = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host.start()

    # Default empty compatible_model_providers is denied fail-closed.
    with pytest.raises(ValueError, match="compatible_model_providers"):
        host.context_for("agent-none").resolve_model_profile("openai-main")

    # Allowed provider succeeds.
    resolved = host.context_for("agent-openai").resolve_model_profile("openai-main")
    assert resolved.id == "openai-main"
    assert resolved.name == "OpenAI Main"
    assert resolved.provider == "openai"
    assert resolved.endpoint == "https://api.openai.com"
    assert resolved.model == "gpt-5-mini"
    assert resolved.api_key == "sk-secret-inline-token"

    # Disallowed provider (ollama) is denied fail-closed.
    with pytest.raises(ValueError, match="compatible_model_providers"):
        host.context_for("agent-openai").resolve_model_profile("ollama-local")

    # Unknown profile is denied.
    with pytest.raises(ValueError, match="unavailable"):
        host.context_for("agent-openai").resolve_model_profile("nonexistent")

    # Non-Agent plugin is denied.
    with pytest.raises(ValueError, match="not authorized"):
        host.context_for("tts-only").resolve_model_profile("openai-main")

    await host.stop()


async def test_two_tier_settings_and_mode_0600_secret_masking(tmp_path: Path):
    tier1 = (
        SettingField("base_url", "Base URL", "string", default="https://api.example.com"),
        SettingField("api_key", "API Key", "secret"),
    )
    tier2 = (
        SettingField("base_url", "Instance URL", "string"),
        SettingField("model_profile", "Model Profile", "model_profile"),
        SettingField("delegate_target", "Delegate Target", "agent_target"),
        SettingField("api_key", "Instance API Key", "secret"),
    )
    eps = [
        _make_ep(
            "multi-agent",
            frozenset({"agent"}),
            lambda cfg, h: StubAgent("multi"),
            bundled=True,
            multi_instance=True,
            settings_fields=tier1,
            instance_settings_fields=tier2,
        ),
    ]
    host = PluginHost(tmp_path, vauxr_version="2026.12.16", entry_points_loader=lambda: eps)
    await host.start()

    # Save Tier 1 shared settings & secret.
    t1_view = host.save_plugin_settings(
        "multi-agent",
        {"values": {"base_url": "https://shared.example.com"}, "secrets": {"api_key": "shared-secret-value"}},
    )
    assert t1_view["secrets"] == {"api_key": True}
    assert "shared-secret-value" not in json.dumps(t1_view)
    assert "shared-secret-value" not in (tmp_path / "plugin-settings.json").read_text()

    # SecretStore file must be mode 0600.
    secret_mode = stat.S_IMODE(os.stat(tmp_path / "settings-secrets.json").st_mode)
    assert secret_mode == 0o600

    # Instance A inherits Tier 1 secret when instance secret is unset and overrides base_url.
    t2_view_a = host.save_instance_settings(
        "multi-agent",
        "inst-a",
        {
            "values": {
                "base_url": "https://inst-a.example.com",
                "model_profile": "openai-main",
                "delegate_target": "openclaw-direct",
            }
        },
    )
    assert t2_view_a["secrets"] == {"api_key": True}
    assert "shared-secret-value" not in json.dumps(t2_view_a)

    cfg_a = host.context_for("multi-agent").get_settings(instance_id="inst-a")
    assert cfg_a.settings["base_url"] == "https://inst-a.example.com"
    assert cfg_a.settings["model_profile"] == "openai-main"
    assert cfg_a.settings["delegate_target"] == "openclaw-direct"
    assert cfg_a.secrets["api_key"] == "shared-secret-value"

    # Instance B overrides the secret independently; public view masks it.
    t2_view_b = host.save_instance_settings(
        "multi-agent",
        "inst-b",
        {"secrets": {"api_key": "inst-b-private-key"}},
    )
    assert t2_view_b["secrets"] == {"api_key": True}
    assert "inst-b-private-key" not in json.dumps(t2_view_b)

    cfg_b = host.context_for("multi-agent").get_settings(instance_id="inst-b")
    assert cfg_b.settings["base_url"] == "https://shared.example.com"
    assert cfg_b.secrets["api_key"] == "inst-b-private-key"
    # Tier 1 secret remains untouched.
    assert host.context_for("multi-agent").get_settings().secrets["api_key"] == "shared-secret-value"

    await host.stop()


async def test_entry_point_provenance_derives_bundled_vs_third_party(tmp_path: Path):
    def _descriptor(plugin_id: str) -> PluginDescriptor:
        return PluginDescriptor(
            manifest=PluginManifest(
                id=plugin_id,
                name=f"Plugin {plugin_id}",
                version="1.0.0",
                capabilities=frozenset({"stt"}),
                min_vauxr_version="2026.1.0",
            ),
            factory=lambda cfg, h: StubSTT(),
        )

    # 1. dist.name == "vauxr" (case/whitespace normalized) -> bundled & enabled by default,
    #    even for an arbitrary plugin ID not listed anywhere in core.
    bundled_ep = FakeEntryPoint(
        name="custom-bundled",
        loader=lambda: (lambda: _descriptor("custom-bundled")),
        dist=FakeDist(" Vauxr "),
        value="vauxr.plugins.speech.custom_bundled:plugin",
    )
    # 2. Third-party dist pointing ep.value at internal vauxr.plugins.* cannot spoof bundled status.
    spoof_ep = FakeEntryPoint(
        name="spoof-bundled",
        loader=lambda: (lambda: _descriptor("spoof-bundled")),
        dist=FakeDist("vauxr-plugin-custom"),
        value="vauxr.plugins.speech.wyoming:plugin",
    )
    # 3. Missing dist (ep.dist is None) fails safe to third_party & disabled by default.
    no_dist_ep = FakeEntryPoint(
        name="missing-dist",
        loader=lambda: (lambda: _descriptor("missing-dist")),
        dist=None,
        value="vauxr.plugins.speech.openai:plugin",
    )

    host = PluginHost(
        tmp_path,
        vauxr_version="2026.12.16",
        entry_points_loader=lambda: [bundled_ep, spoof_ep, no_dist_ep],
    )
    await host.start()
    try:
        assert host.plugins["custom-bundled"].origin == "bundled"
        assert host.plugins["custom-bundled"].state == "enabled"

        assert host.plugins["spoof-bundled"].origin == "third_party"
        assert host.plugins["spoof-bundled"].state == "disabled"

        assert host.plugins["missing-dist"].origin == "third_party"
        assert host.plugins["missing-dist"].state == "disabled"
    finally:
        await host.stop()
