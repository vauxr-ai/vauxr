"""Unit tests for the public Vauxr Plugin SDK (vauxr.plugins.sdk / vauxr.sdk / vauxr.plugin_api)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import FrozenInstanceError
from typing import Literal

import pytest

import vauxr.plugin_api as plugin_api
import vauxr.plugins.sdk as plugins_sdk
import vauxr.sdk as vauxr_sdk
from vauxr.plugin_api import (
    CAPABILITY_KINDS,
    MAX_CONSULT_DEPTH,
    AgentAdapter,
    AgentCapabilities,
    AgentDelta,
    AnnounceResult,
    ClientPackageArtifact,
    ConnectorAdapter,
    ConnectorPeerInfo,
    ConnectorSetupInfo,
    ConnectorStatus,
    ConsultCycleError,
    ConsultDepthError,
    ConsultResult,
    HostContext,
    HumanContext,
    LiveBootstrapContext,
    LiveConsultAgentAdapter,
    LiveConsultConnectorAdapter,
    PairedIntegrationInfo,
    PipecatSessionContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    RealtimeAdapter,
    RealtimeSessionContext,
    ResolvedModelProfile,
    SettingField,
    STTAdapter,
    TranscriptFragment,
    TTSAdapter,
    TurnContext,
    VoiceInfo,
)
from vauxr.plugins.settings import validate_setting_fields, validate_value
from vauxr.speech.models import Selection


def test_public_reexport_identity():
    assert plugins_sdk.__all__ == vauxr_sdk.__all__ == plugin_api.__all__
    for name in plugins_sdk.__all__:
        assert getattr(vauxr_sdk, name) is getattr(plugins_sdk, name)
        assert getattr(plugin_api, name) is getattr(plugins_sdk, name)
    assert CAPABILITY_KINDS == frozenset({"stt", "tts", "realtime", "agent", "connector"})
    assert MAX_CONSULT_DEPTH == 3
    assert issubclass(ConsultCycleError, ValueError)
    assert issubclass(ConsultDepthError, ValueError)


def test_manifest_and_dataclasses_are_frozen():
    manifest = PluginManifest(
        id="sample-voice",
        name="Sample Voice",
        version="1.0.0",
        capabilities=frozenset({"stt", "tts"}),
        min_vauxr_version="2026.12.0",
    )
    with pytest.raises(FrozenInstanceError):
        manifest.name = "Mutated"  # type: ignore[misc]

    caps = AgentCapabilities()
    assert caps.supported_modes == ("pipeline",)
    assert caps.compatible_model_providers == ()
    assert caps.supports_custom_pipeline is False

    turn = TurnContext(agent_id="a1", device_id="d1", session_key="s1", text="hi")
    assert turn.origin == "voice"
    assert turn.is_current() is True

    profile = ResolvedModelProfile(
        id="openai-main",
        name="OpenAI Main",
        provider="openai",
        endpoint="https://api.openai.com",
        model="gpt-5-mini",
        api_key="sk-test",
    )
    assert profile.provider == "openai"


def test_setting_field_model_profile_and_agent_target_validation():
    fields = (
        SettingField("llm_profile", "Model Profile", "model_profile", required=False),
        SettingField("delegate", "Delegate Agent", "agent_target", required=True),
    )
    validate_setting_fields(fields)
    validate_value(fields[0], "openai-main")
    validate_value(fields[0], "")
    validate_value(fields[1], "openclaw-direct")

    with pytest.raises(ValueError):
        validate_value(fields[0], "bad profile id with spaces")
    with pytest.raises(ValueError):
        validate_value(fields[1], "")
    with pytest.raises(ValueError):
        validate_setting_fields((SettingField("p", "P", "model_profile", choices=("a",)),))
    with pytest.raises(ValueError):
        validate_setting_fields((SettingField("a", "A", "agent_target", min=1),))


def test_all_capability_protocols_runtime_checkable():
    class DummySTT:
        async def transcribe(
            self, chunks: Sequence[bytes], *, sample_rate: int = 16000, timeout: float = 30.0, device_id: str | None = None
        ) -> str:
            return "hello"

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

    class DummyTTS:
        async def synthesize(
            self, text: str, *, voice_id: str, target_rate: int | None = None, abort_event=None, on_sample_rate=None, device_id=None
        ) -> AsyncIterator[bytes]:
            yield b"\x00\x00"

        def create_pipecat_tts(self, *, selection: Callable[[], Selection], device_id: str | None = None):
            return None

        async def list_voices(self) -> tuple[VoiceInfo, ...]:
            return (VoiceInfo(id="v1", name="Voice 1"),)

        async def readiness(self) -> ReadinessStatus:
            return ReadinessStatus("ready")

    class DummyRealtime:
        def create_pipecat_live_service(
            self, *, session: RealtimeSessionContext, host: HostContext, voice_id: str, model: str, instructions: str, messages, output_gain_db: float
        ):
            return object()

        async def speak_followup(self, service, text: str, *, follow_up: bool = False) -> None:
            return None

        async def seed_followup_context(self, service, text: str) -> None:
            return None

        async def list_voices(self) -> tuple[VoiceInfo, ...]:
            return (VoiceInfo(id="marin", name="Marin"),)

        async def readiness(self) -> ReadinessStatus:
            return ReadinessStatus("ready")

    class DummyAgent:
        @property
        def capabilities(self) -> AgentCapabilities:
            return AgentCapabilities(supports_live_consult=True)

        async def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
            yield AgentDelta(text="ok", is_final=True)

        async def create_pipecat_pipeline(self, ctx: PipecatSessionContext):
            return None

        async def start(self, host: HostContext) -> None:
            return None

        async def stop(self) -> None:
            return None

        async def readiness(self) -> ReadinessStatus:
            return ReadinessStatus("ready")

        async def bootstrap_live(self, *, agent_id: str, device_id: str, session_id: str, human: HumanContext | None = None) -> LiveBootstrapContext:
            return LiveBootstrapContext()

        async def record_live_transcript(self, *, agent_id: str, device_id: str, session_id: str, fragments: Sequence[TranscriptFragment]) -> None:
            return None

        async def release_live(self, *, agent_id: str, device_id: str, session_id: str) -> None:
            return None

    class DummyConnector:
        @property
        def connector_id(self) -> str:
            return "acme-conn"

        @property
        def display_name(self) -> str:
            return "Acme Connector"

        @property
        def auth_mode(self) -> Literal["paired_ws", "outbound_token"]:
            return "paired_ws"

        @property
        def supports_live_consult(self) -> bool:
            return True

        def connect_metadata(self, origin: str) -> ConnectorSetupInfo:
            return ConnectorSetupInfo(
                connector_id="acme-conn",
                display_name="Acme Connector",
                auth_mode="paired_ws",
                install_steps=("Install client",),
                client_package=ClientPackageArtifact("pkg.tgz", "/dl", "abc"),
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
            yield AgentDelta(text="conn-ok", is_final=True)

        async def bootstrap_live(self, integration_id: str, *, agent_id: str, device_id: str, session_id: str, human: HumanContext | None = None) -> LiveBootstrapContext:
            return LiveBootstrapContext()

        async def record_live_transcript(self, integration_id: str, *, agent_id: str, device_id: str, session_id: str, fragments: Sequence[TranscriptFragment]) -> None:
            return None

        async def release_live(self, integration_id: str, *, agent_id: str, device_id: str, session_id: str) -> None:
            return None

    assert isinstance(DummySTT(), STTAdapter)
    assert isinstance(DummyTTS(), TTSAdapter)
    assert isinstance(DummyRealtime(), RealtimeAdapter)
    assert isinstance(DummyAgent(), AgentAdapter)
    assert isinstance(DummyAgent(), LiveConsultAgentAdapter)
    assert isinstance(DummyConnector(), ConnectorAdapter)
    assert isinstance(DummyConnector(), LiveConsultConnectorAdapter)
    assert not isinstance(object(), STTAdapter)
    assert not isinstance(object(), HostContext)

    descriptor = PluginDescriptor(
        manifest=PluginManifest(
            id="dummy-agent",
            name="Dummy Agent",
            version="1.0.0",
            capabilities=frozenset({"agent"}),
            min_vauxr_version="2026.1.0",
        ),
        factory=lambda cfg, host: DummyAgent(),
    )
    assert descriptor.manifest.id == "dummy-agent"
    cfg = PluginInstanceConfig("dummy-agent", None, {}, {})
    assert cfg.plugin_id == "dummy-agent"
    assert ConsultResult("hi").yielded is False
    assert AnnounceResult("played").reason == ""
