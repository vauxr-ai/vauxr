"""Public Vauxr Plugin SDK types, manifest contract, and capability protocols.

Canonical module for plugin authors and core runtime integration. Re-exported
from vauxr.sdk and vauxr.plugin_api. Optional Pipecat types are imported under
TYPE_CHECKING so plugins can import the SDK without requiring the optional
realtime extra at import time.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from vauxr.plugins.settings import SettingField
from vauxr.speech.models import Selection
from vauxr.speech.modes import VoiceMode

if TYPE_CHECKING:
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.processors.frame_processor import FrameProcessor
    from pipecat.services.stt_service import STTService
    from pipecat.services.tts_service import TTSService
    from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

CapabilityKind = Literal["stt", "tts", "realtime", "agent", "connector"]
CAPABILITY_KINDS: frozenset[CapabilityKind] = frozenset(
    {"stt", "tts", "realtime", "agent", "connector"}
)

ReadinessState = Literal["ready", "unavailable", "unconfigured"]
ConnectorAuthMode = Literal["paired_ws", "outbound_token"]
ConnectorHealthState = Literal[
    "connected",
    "disconnected",
    "paired",
    "revoked",
    "unconfigured",
    "unavailable",
]
AnnounceStatus = Literal[
    "played",
    "queued",
    "held",
    "duplicate",
    "offline",
    "full",
    "cancelled",
    "expired",
    "rejected",
]

MAX_CONSULT_DEPTH = 3


class PluginError(Exception):
    """Base error raised for plugin host lifecycle or validation failures."""


class ConsultCycleError(ValueError):
    """Raised when host.consult_agent() detects a cyclic consultation chain."""


class ConsultDepthError(ValueError):
    """Raised when host.consult_agent() exceeds MAX_CONSULT_DEPTH."""


class PluginConflictError(ValueError):
    """Raised when disabling a plugin or instance that is still in active use."""

    def __init__(self, message: str, *, conflicts: tuple[dict[str, str], ...] = ()) -> None:
        super().__init__(message)
        self.conflicts = conflicts


def _always_current() -> bool:
    return True


@dataclass(frozen=True)
class PluginManifest:
    """Static, fail-closed metadata declared by every Vauxr plugin."""

    id: str
    name: str
    version: str
    capabilities: frozenset[CapabilityKind]
    min_vauxr_version: str
    multi_instance: bool = False
    description: str = ""
    homepage: str = ""
    settings_fields: tuple[SettingField, ...] = ()
    instance_settings_fields: tuple[SettingField, ...] = ()


@dataclass(frozen=True)
class PluginDescriptor:
    """Entry-point payload returned by a vauxr.plugins factory."""

    manifest: PluginManifest
    factory: Callable[[PluginInstanceConfig, HostContext], PluginAdapter]


@dataclass(frozen=True)
class ReadinessStatus:
    """Bounded health check result; never contains secrets or raw upstream bodies."""

    state: ReadinessState
    detail: str = ""


@dataclass(frozen=True)
class VoiceInfo:
    """Voice descriptor returned by dynamic or static voice discovery."""

    id: str
    name: str
    language: str | None = None
    gender: str | None = None
    preview_available: bool = True


@dataclass(frozen=True)
class HumanContext:
    """Speaker identity snapshot matching vauxr.humans.identifier.agent_payload()."""

    human: dict[str, object] | Literal["unknown"]
    active_humans: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class PluginInstanceConfig:
    """Resolved non-secret and secret settings for one plugin or instance."""

    plugin_id: str
    instance_id: str | None
    settings: Mapping[str, str | int | bool]
    secrets: Mapping[str, str]


@dataclass(frozen=True)
class TranscriptFragment:
    """Immutable closed-turn record persisted to the backing agent."""

    id: str
    role: Literal["user", "assistant"]
    text: str
    delivered: bool = False


@dataclass(frozen=True)
class AgentCapabilities:
    """Static capability flags inspected by core routing, speech policy, LLM profile access, and Live mode."""

    supported_modes: tuple[VoiceMode, ...] = ("pipeline",)
    supports_streaming: bool = True
    supports_live_consult: bool = False
    supports_proactive_push: bool = False
    supports_custom_pipeline: bool = False
    compatible_model_providers: tuple[str, ...] = ()


@dataclass(frozen=True)
class TurnContext:
    """Immutable context for one conversational or consultation turn."""

    agent_id: str
    device_id: str
    session_key: str
    text: str
    human: HumanContext | None = None
    device_display_name: str | None = None
    origin: Literal["voice", "chat", "consult"] = "voice"
    abort_event: asyncio.Event | None = None
    is_current: Callable[[], bool] = _always_current


@dataclass(frozen=True)
class AgentDelta:
    """One streamed increment from AgentAdapter.answer() or ConnectorAdapter.answer()."""

    text: str
    is_final: bool = False
    follow_up: bool | None = None
    yielded: bool = False
    run_id: str = ""


@dataclass(frozen=True)
class LiveBootstrapContext:
    """Context returned by an agent when a Live WebRTC session starts."""

    instructions: str = ""
    messages: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class PipecatSessionContext:
    """Core-wired Pipecat WebRTC session context passed to AgentAdapter.create_pipecat_pipeline()."""

    transport: SmallWebRTCTransport
    stt: STTService | None
    tts: TTSService | None
    host: HostContext
    device_id: str
    human: HumanContext | None
    settings: Mapping[str, Any]


@dataclass(frozen=True)
class ClientPackageArtifact:
    """Optional bundled client package metadata served by core."""

    filename: str
    download_path: str
    sha256: str
    revision: str = ""
    source_url: str = ""


@dataclass(frozen=True)
class ConnectorSetupInfo:
    """Connect / enrollment UX metadata returned by ConnectorAdapter.connect_metadata()."""

    connector_id: str
    display_name: str
    auth_mode: ConnectorAuthMode
    install_steps: tuple[str, ...]
    requested_scopes: tuple[str, ...] = ()
    client_package: ClientPackageArtifact | None = None
    docs_url: str = ""


@dataclass(frozen=True)
class PairedIntegrationInfo:
    """Non-secret integration metadata passed to ConnectorAdapter.on_paired()."""

    integration_id: str
    agent_id: str
    display_name: str
    connector_id: str
    origin: str
    created_at: str


@dataclass(frozen=True)
class ConnectorPeerInfo:
    """Authenticated peer metadata passed to ConnectorAdapter.on_connected()."""

    integration_id: str
    agent_id: str
    remote_addr: str = ""
    protocol_version: str = ""
    connected_at: str = ""


@dataclass(frozen=True)
class ConnectorStatus:
    """Bounded health snapshot for one paired or configured connector integration."""

    state: ConnectorHealthState
    detail: str = ""
    connected_peers: int = 0


@dataclass(frozen=True)
class ConsultResult:
    """Outcome of host.consult_agent()."""

    text: str
    yielded: bool = False
    follow_up: bool = False


@dataclass(frozen=True)
class AnnounceResult:
    """Outcome of host.announce(), aligned with vauxr.announcements & AnnounceHandler."""

    status: AnnounceStatus
    reason: str = ""


@dataclass(frozen=True)
class ResolvedModelProfile:
    """Resolved Vauxr LLM profile returned by host.resolve_model_profile().

    Internal adapter seam matching src/vauxr/settings/providers.py:resolve_profile().
    Never serialize this object or its api_key into HTTP responses or logs.
    """

    id: str
    name: str
    provider: str
    endpoint: str
    model: str
    api_key: str | None = None


@runtime_checkable
class HostContext(Protocol):
    """Core runtime primitives exposed to plugins with zero cross-plugin imports."""

    async def consult_agent(
        self,
        target_agent_id: str,
        prompt: str,
        *,
        device_id: str,
        human: HumanContext | None = None,
        background: bool = False,
        timeout: float = 300.0,
    ) -> ConsultResult: ...

    async def announce(
        self,
        device_id: str,
        text: str,
        *,
        follow_up: bool = False,
        idempotency_key: str | None = None,
    ) -> AnnounceResult: ...

    def resolve_model_profile(
        self,
        profile_id: str,
    ) -> ResolvedModelProfile: ...

    def get_settings(
        self,
        *,
        instance_id: str | None = None,
    ) -> PluginInstanceConfig: ...


@runtime_checkable
class STTAdapter(Protocol):
    """Speech-to-text adapter for both Standard WS turns and Pipecat WebRTC Pipeline mode."""

    async def transcribe(
        self,
        chunks: Sequence[bytes],
        *,
        sample_rate: int = 16000,
        timeout: float = 30.0,
        device_id: str | None = None,
    ) -> str: ...

    def create_pipecat_stt(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
    ) -> STTService | None: ...

    async def readiness(self) -> ReadinessStatus: ...


@runtime_checkable
class TTSAdapter(Protocol):
    """Text-to-speech adapter for 0x02/0x03 WS PCM streaming, Pipecat Pipeline, and voice discovery."""

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str,
        target_rate: int | None = None,
        abort_event: asyncio.Event | None = None,
        on_sample_rate: Callable[[int], None] | None = None,
        device_id: str | None = None,
    ) -> AsyncIterator[bytes]: ...

    def create_pipecat_tts(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
    ) -> TTSService | None: ...

    async def list_voices(self) -> tuple[VoiceInfo, ...]: ...

    async def readiness(self) -> ReadinessStatus: ...


@runtime_checkable
class RealtimeSessionContext(Protocol):
    """Core-owned session facade passed into RealtimeAdapter factories."""

    @property
    def device_id(self) -> str: ...

    @property
    def session_id(self) -> str: ...

    @property
    def agent_id(self) -> str: ...

    @property
    def is_physical_live(self) -> bool: ...

    @property
    def output_gain_db(self) -> float: ...

    def emit_transcript_snapshot(
        self,
        role: Literal["user", "assistant"],
        text: str,
        turn_id: str,
        *,
        final: bool,
    ) -> None: ...

    async def record_transcript(self, fragments: Sequence[TranscriptFragment]) -> None: ...

    def note_user_prompt(self) -> None: ...


@runtime_checkable
class RealtimeAdapter(Protocol):
    """Full-duplex Live speech-to-speech adapter hosted inside Pipecat WebRTC."""

    def create_pipecat_live_service(
        self,
        *,
        session: RealtimeSessionContext,
        host: HostContext,
        voice_id: str,
        model: str,
        instructions: str,
        messages: Sequence[dict[str, object]],
        output_gain_db: float,
    ) -> FrameProcessor: ...

    async def speak_followup(
        self,
        service: FrameProcessor,
        text: str,
        *,
        follow_up: bool = False,
    ) -> None: ...

    async def seed_followup_context(
        self,
        service: FrameProcessor,
        text: str,
    ) -> None: ...

    async def list_voices(self) -> tuple[VoiceInfo, ...]: ...

    async def readiness(self) -> ReadinessStatus: ...


@runtime_checkable
class AgentAdapter(Protocol):
    """Conversational agent adapter used by Pipeline WS, Pipeline WebRTC, Chat, and Live consult."""

    @property
    def capabilities(self) -> AgentCapabilities: ...

    def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]: ...

    async def create_pipecat_pipeline(
        self,
        ctx: PipecatSessionContext,
    ) -> Pipeline | None: ...

    async def start(self, host: HostContext) -> None: ...

    async def stop(self) -> None: ...

    async def readiness(self) -> ReadinessStatus: ...


@runtime_checkable
class LiveConsultAgentAdapter(AgentAdapter, Protocol):
    """Optional Live-consult extension for AgentAdapter implementations."""

    async def bootstrap_live(
        self,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
        human: HumanContext | None = None,
    ) -> LiveBootstrapContext: ...

    async def record_live_transcript(
        self,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
        fragments: Sequence[TranscriptFragment],
    ) -> None: ...

    async def release_live(
        self,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
    ) -> None: ...


@runtime_checkable
class ConnectorAdapter(Protocol):
    """External paired-platform connector layered on core authz & /agent WS."""

    @property
    def connector_id(self) -> str: ...

    @property
    def display_name(self) -> str: ...

    @property
    def auth_mode(self) -> ConnectorAuthMode: ...

    @property
    def supports_live_consult(self) -> bool: ...

    def connect_metadata(self, origin: str) -> ConnectorSetupInfo: ...

    async def on_paired(self, integration: PairedIntegrationInfo, host: HostContext) -> None: ...

    async def on_connected(self, integration_id: str, peer: ConnectorPeerInfo) -> None: ...

    async def on_disconnected(self, integration_id: str) -> None: ...

    async def on_revoked(self, integration_id: str) -> None: ...

    async def health(self, integration_id: str) -> ConnectorStatus: ...

    def answer(self, integration_id: str, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]: ...


@runtime_checkable
class LiveConsultConnectorAdapter(ConnectorAdapter, Protocol):
    """Optional Live-consult extension for paired ConnectorAdapter implementations."""

    async def bootstrap_live(
        self,
        integration_id: str,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
        human: HumanContext | None = None,
    ) -> LiveBootstrapContext: ...

    async def record_live_transcript(
        self,
        integration_id: str,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
        fragments: Sequence[TranscriptFragment],
    ) -> None: ...

    async def release_live(
        self,
        integration_id: str,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
    ) -> None: ...


PluginAdapter = STTAdapter | TTSAdapter | RealtimeAdapter | AgentAdapter | ConnectorAdapter

__all__ = [
    "CAPABILITY_KINDS",
    "MAX_CONSULT_DEPTH",
    "AgentAdapter",
    "AgentCapabilities",
    "AgentDelta",
    "AnnounceResult",
    "AnnounceStatus",
    "CapabilityKind",
    "ClientPackageArtifact",
    "ConnectorAdapter",
    "ConnectorAuthMode",
    "ConnectorHealthState",
    "ConnectorPeerInfo",
    "ConnectorSetupInfo",
    "ConnectorStatus",
    "ConsultCycleError",
    "ConsultDepthError",
    "ConsultResult",
    "HostContext",
    "HumanContext",
    "LiveBootstrapContext",
    "LiveConsultAgentAdapter",
    "LiveConsultConnectorAdapter",
    "PairedIntegrationInfo",
    "PipecatSessionContext",
    "PluginAdapter",
    "PluginConflictError",
    "PluginDescriptor",
    "PluginError",
    "PluginInstanceConfig",
    "PluginManifest",
    "ReadinessState",
    "ReadinessStatus",
    "RealtimeAdapter",
    "RealtimeSessionContext",
    "ResolvedModelProfile",
    "STTAdapter",
    "SettingField",
    "TTSAdapter",
    "TranscriptFragment",
    "TurnContext",
    "VoiceInfo",
]
