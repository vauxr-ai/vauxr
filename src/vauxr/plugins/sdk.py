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

CapabilityId = Literal["webhooks.invoke", "client.actions"]
CapabilityScopeKind = Literal["webhook_allowlist", "client_action_allowlist"]
CAPABILITY_IDS: frozenset[CapabilityId] = frozenset(
    {"webhooks.invoke", "client.actions"}
)
CAPABILITY_SCOPE_KINDS: dict[CapabilityId, CapabilityScopeKind] = {
    "webhooks.invoke": "webhook_allowlist",
    "client.actions": "client_action_allowlist",
}

WebhookStatus = Literal["delivered", "denied", "not_found", "failed"]
ClientActionStatus = Literal[
    "ok", "denied", "unavailable", "invalid_params", "timeout", "failed"
]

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
class CapabilityRequest:
    """Static host-capability request declared in PluginManifest."""

    id: CapabilityId
    reason: str
    scope_kind: CapabilityScopeKind
    bundled_default_grant: tuple[str, ...] = ()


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
    requested_capabilities: tuple[CapabilityRequest, ...] = ()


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
class WebhookSummary:
    """Least-privilege webhook metadata exposed to an agent plugin.

    Never contains url, authorization header, or JSON payload secrets from
    src/vauxr/web/webhooks.py.
    """

    id: str
    name: str
    description: str = ""


@dataclass(frozen=True)
class WebhookResult:
    """Bounded execution outcome of turn.capabilities.webhooks.invoke().

    Mirrors the delivery contract of src/vauxr/web/webhooks.py:execute_named().
    """

    status: WebhookStatus
    action_id: str
    http_status: int | None = None
    external_state_verified: bool = False
    detail: str = ""


@dataclass(frozen=True)
class ClientActionSummary:
    """Typed action advertised by the connected client on turn.device_id."""

    name: str
    description: str
    params_schema: Mapping[str, Any]


@dataclass(frozen=True)
class ClientActionResult:
    """Bounded execution outcome of turn.capabilities.client.invoke()."""

    status: ClientActionStatus
    name: str
    data: Mapping[str, Any] | None = None
    detail: str = ""


@runtime_checkable
class WebhooksCapability(Protocol):
    """Allowlist-gated named webhook discovery and execution capability."""

    async def list(self) -> tuple[WebhookSummary, ...]: ...

    async def invoke(self, action_id: str) -> WebhookResult: ...


@runtime_checkable
class ClientActionsCapability(Protocol):
    """Dynamic, device-scoped client-declared action capability."""

    async def list_actions(self) -> tuple[ClientActionSummary, ...]: ...

    async def invoke(
        self, name: str, params: Mapping[str, Any]
    ) -> ClientActionResult: ...


@runtime_checkable
class TurnCapabilities(Protocol):
    """Per-turn permission-scoped host capabilities exposed on TurnContext."""

    @property
    def webhooks(self) -> WebhooksCapability: ...

    @property
    def client(self) -> ClientActionsCapability: ...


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
    capabilities: TurnCapabilities | None = None


@dataclass(frozen=True)
class AgentDelta:
    """One streamed increment from Agent.answer() or ConnectorAdapter.answer()."""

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
    """Core-wired Pipecat WebRTC session context passed to Agent.create_pipecat_pipeline()."""

    transport: SmallWebRTCTransport
    stt: STTService | None
    tts: TTSService | None
    host: HostContext
    device_id: str
    human: HumanContext | None
    settings: Mapping[str, Any]


@dataclass(frozen=True)
class ConnectorSetupInfo:
    """Connect / enrollment UX metadata returned by ConnectorAdapter.connect_metadata()."""

    connector_id: str
    display_name: str
    auth_mode: ConnectorAuthMode
    install_steps: tuple[str, ...]
    requested_scopes: tuple[str, ...] = ()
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
    protocol: str = ""


@runtime_checkable
class BackendConversationScope(Protocol):
    """Opaque handle for one turn in a shared backend conversation."""

    @property
    def delegated(self) -> bool: ...


@runtime_checkable
class HostContext(Protocol):
    """Core runtime primitives exposed to plugins with zero cross-plugin imports."""

    def open_backend_conversation(
        self,
        turn_ctx: TurnContext,
        target_agent_id: str,
    ) -> BackendConversationScope | None:
        """Open a shared backend conversation turn if the target connector supports it."""
        ...

    def finish_backend_conversation(
        self,
        scope: BackendConversationScope,
        reply: str,
    ) -> None:
        """Complete a shared backend conversation turn with the front-end reply."""
        ...

    async def consult_agent(
        self,
        target_agent_id: str,
        prompt: str,
        *,
        device_id: str,
        human: HumanContext | None = None,
        background: bool = False,
        timeout: float = 300.0,
        on_delivered: Callable[[ConsultResult], None] | None = None,
        conversation: BackendConversationScope | None = None,
    ) -> ConsultResult:
        """Consult a target. In background mode, notify after speech is actually delivered."""
        ...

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
class Agent(Protocol):
    """Conversational agent plugin used by Pipeline WS, Pipeline WebRTC, Chat, and Live consult.

    Plugins may also define an optional ``record_announcement(agent_id, device_id, text)``
    method; core calls it via ``getattr`` after a proactive announcement finishes playing
    on a device routed to that agent.
    """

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
class LiveConsultAgent(Agent, Protocol):
    """Optional Live-consult extension for Agent implementations."""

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


PluginAdapter = STTAdapter | TTSAdapter | RealtimeAdapter | Agent | ConnectorAdapter

__all__ = [
    "CAPABILITY_IDS",
    "CAPABILITY_KINDS",
    "CAPABILITY_SCOPE_KINDS",
    "MAX_CONSULT_DEPTH",
    "Agent",
    "AgentCapabilities",
    "AgentDelta",
    "AnnounceResult",
    "AnnounceStatus",
    "BackendConversationScope",
    "CapabilityId",
    "CapabilityKind",
    "CapabilityRequest",
    "CapabilityScopeKind",
    "ClientActionResult",
    "ClientActionStatus",
    "ClientActionSummary",
    "ClientActionsCapability",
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
    "LiveConsultAgent",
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
    "TurnCapabilities",
    "TurnContext",
    "VoiceInfo",
    "WebhookResult",
    "WebhookStatus",
    "WebhookSummary",
    "WebhooksCapability",
]
