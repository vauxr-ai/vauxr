# Vauxr Plugin SDK & Entry-Point Contract

> **Status:** Design specification (v1). This document defines the target plugin SDK, discovery contract, host runtime boundaries, and migration plan prior to runtime refactoring.

## 1. Overview & Architecture Goals

Vauxr is a self-hosted Python 3.12 `aiohttp` voice gateway that bridges physical devices and browser clients to speech providers (STT, TTS, Realtime Live) and conversational agents. Today, speech deployments are enumerated in `src/vauxr/speech/catalog.py`, local agent definitions live in `src/vauxr/plugins/agents/definitions.json`, and agent routing branches on hardcoded `AgentType` literals (`"openclaw"`, `"openclaw-direct"`, `"langchain"`) across `src/vauxr/agents/server.py`, `src/vauxr/pipeline.py`, `src/vauxr/chat.py`, and `src/vauxr/realtime/live.py`.

The **Vauxr Plugin SDK** replaces those hardcoded branches with a single, strongly typed, fail-closed extension contract built around five capability `Protocol` interfaces (`STTAdapter`, `TTSAdapter`, `RealtimeAdapter`, `AgentAdapter`, and `ConnectorAdapter`) hosted by a central `PluginHost`. Separating external paired platforms into `ConnectorAdapter` keeps `AgentAdapter` clean and focused on local, in-process, and outbound-API agents (such as LangChain and custom Python agents).

![Vauxr Plugin SDK Architecture](diagrams/plugin-architecture.svg)

### Design Goals

1. **Standard Python packaging discovery:** Third-party and bundled plugins declare `importlib.metadata` entry points in the `vauxr.plugins` group — no custom package manager or dynamic code download required.
2. **Fail-closed isolation:** A broken, incompatible, or misconfigured plugin never crashes the gateway or blocks healthy plugins from starting.
3. **Explicit activation (`installed ≠ active`):** Installing a third-party Python package into the environment never silently activates it or exposes credentials; bundled plugins retain safe out-of-the-box defaults.
4. **Core owns transports and authority:** Device WebSockets (`src/vauxr/server.py`), Pipecat WebRTC media (`src/vauxr/realtime/`), Inbound Agent WebSockets (`src/vauxr/agents/server.py` + `src/vauxr/agents/announce_handler.py`), the audited `data/authz.json` pairing ceremony and owner/device/integration authz (`src/vauxr/auth/`, `src/vauxr/provisioning/`), and secret storage (`src/vauxr/settings/providers.py`) remain core responsibilities. `ConnectorAdapter` plugins never mint or bypass pairing credentials.
5. **Zero cross-plugin imports:** Plugins communicate with other agents or device speakers exclusively through `HostContext` primitives (`host.consult_agent` and `host.announce`).
6. **Zero-breakage persistence migration:** Existing `data/speech.json`, `data/agents.json`, `data/authz.json`, `data/plugin-settings.json`, and `data/settings-secrets.json` files continue to load without manual edits, re-pairing, or re-entering secrets.

---

## 2. Discovery & Manifest

### 2.1 Entry-Point Registration

Plugins expose a factory callable under the `vauxr.plugins` entry-point group in `pyproject.toml`:

```toml
[project.entry-points."vauxr.plugins"]
acme-voice = "acme_vauxr_plugin:plugin"
```

At startup (and during explicit owner-triggered rescan), `PluginHost` discovers candidates via:

```python
from importlib.metadata import entry_points

discovered = entry_points(group="vauxr.plugins")
```

Bundled first-party plugins are registered through the same `vauxr.plugins` entry-point group in Vauxr's own `pyproject.toml` (tagged internally with `origin = "bundled"` when loaded from the `vauxr` distribution) so bundled and third-party adapters exercise the exact same validation, settings, and lifecycle code paths.

### 2.2 `PluginManifest` Contract

Each entry point resolves to either a `PluginDescriptor` instance or a zero-argument callable returning a `PluginDescriptor`. The descriptor pairs an immutable `PluginManifest` with the plugin's adapter factory.

```python
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from vauxr.plugins.settings import SettingField

CapabilityKind = Literal["stt", "tts", "realtime", "agent", "connector"]
PluginAdapter = STTAdapter | TTSAdapter | RealtimeAdapter | AgentAdapter | ConnectorAdapter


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
```

| Field | Constraints |
| --- | --- |
| `id` | Must match `vauxr.settings.providers.ID` (`[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z`). Stable identifier used in `data/plugins.json`, `data/speech.json`, `data/agents.json`, and `SecretStore` keys. |
| `name` | Non-empty bounded display string (`1..200` chars, no ASCII control characters, matching `vauxr.settings.providers.text()`). |
| `version` | Valid PEP 440 version string (e.g. `"1.0.0"` or CalVer `"2026.12.16"`). |
| `capabilities` | Non-empty `frozenset` subset of `{"stt", "tts", "realtime", "agent", "connector"}` (corresponding to `STTAdapter`, `TTSAdapter`, `RealtimeAdapter`, `AgentAdapter`, and `ConnectorAdapter`). A single plugin may declare multiple capabilities (e.g. an OpenAI plugin providing `{"tts", "realtime"}`). |
| `min_vauxr_version` | Minimum compatible Vauxr release (PEP 440). Compared against the running `vauxr` package version using `packaging.version.Version`. |
| `multi_instance` | `True` if operators may create multiple configured instances of this plugin (e.g. multiple Wyoming servers or multiple LangChain agent definitions); `False` for singleton plugins. |
| `settings_fields` | Optional Tier 1 plugin-level `SettingField` tuple (`0..32` fields, validated by `vauxr.plugins.settings`). |
| `instance_settings_fields` | Optional Tier 2 per-instance `SettingField` tuple (`0..32` fields; valid only when `multi_instance=True` or per-capability overrides are declared). |

### 2.3 Isolated Error Boundary & Fail-Closed Validation

`PluginHost` loads each entry point inside an isolated `try / except Exception` boundary. A failure in one entry point never propagates to gateway startup or affects other plugins.

Validation runs **fail-closed** in strict order before any plugin code is activated:

1. **Import & descriptor check:** `ep.load()` and descriptor construction are wrapped in the per-plugin error boundary. Unhandled exceptions record `state = "failed"` with a sanitized diagnostic message (never exposing secrets or raw tracebacks in HTTP responses).
2. **Schema validation:** Verify all `PluginManifest` field types, `ID` regex, non-empty `capabilities`, and valid `SettingField` declarations (reusing `vauxr.plugins.settings` rules: secret fields cannot declare defaults, integer bounds `min <= max`, unique keys).
3. **Version gate:** Reject plugins where `Version(running_vauxr_version) < Version(manifest.min_vauxr_version)` (unreleased dev builds `0.0.0.dev0` log a warning and allow explicit dev override).
4. **Duplicate-ID rejection:** If two entry points declare the same `manifest.id`:
   - A third-party package **never** shadows a bundled plugin ID; the third-party entry is rejected fail-closed and recorded as `duplicate_id`.
   - Two third-party packages declaring the same ID are **both** marked `failed` (`duplicate_id`) until the operator resolves the package conflict.
5. **Adapter protocol verification:** When instantiating an adapter for a declared capability, `PluginHost` verifies the returned object satisfies the corresponding `Protocol` before exposing it to speech or agent routing.

---

## 3. Lifecycle & State (`data/plugins.json`)

### 3.1 `installed ≠ active` Invariant

- **Third-party plugins:** Discovering a new third-party package in `vauxr.plugins` records it in the runtime catalog with `enabled: false`. It is **not** instantiated, its `start(host)` hook is **not** called, its speech backends do **not** appear as active selections, and it cannot handle turns or announcements until an authenticated owner explicitly enables it.
- **Bundled plugins:** First-party plugins shipped with Vauxr (`whisper`, `piper`, `parakeet-v3`, `kokoro`, `openai-tts`, `openai-live`, `langchain` as `AgentAdapter`, and `openclaw` as `ConnectorAdapter`) default to `enabled: true` when absent from `data/plugins.json`, preserving existing out-of-the-box behavior on fresh and upgraded installations.

### 3.2 Persistence Schema (`data/plugins.json`)

Persisted in `VAUXR_DATA_DIR/plugins.json` using atomic `locked()` + `update_json()` writes from `src/vauxr/config_files.py`:

```json
{
  "version": 1,
  "plugins": {
    "openai-tts": {
      "enabled": true,
      "origin": "bundled"
    },
    "acme-voice": {
      "enabled": true,
      "origin": "third_party",
      "enabled_at": "2026-12-16T15:00:00+00:00",
      "instances": {
        "studio-tts": {
          "enabled": true,
          "capability": "tts"
        }
      }
    }
  }
}
```

- Unloaded or uninstalled plugins retain their entry in `data/plugins.json` (and their values in `data/plugin-settings.json`) without failing startup, mirroring `PluginStore.read()` in `src/vauxr/plugins/settings.py`.
- `data/plugins.json` **never** stores secrets or credentials.

### 3.3 State Machine & Hot Enable/Disable Semantics

Each discovered plugin transitions through a bounded lifecycle:

| State | Meaning |
| --- | --- |
| `failed` | Entry point failed import, manifest validation, version gate, or duplicate-ID check. Cannot be enabled. |
| `disabled` | Valid manifest; not instantiated; `start()` has not run (or `stop()` has completed). |
| `enabled` | Validated, instantiated with `HostContext`, `start(host)` succeeded (within bounded startup timeout). |

#### Hot Enable
1. Owner invokes enable API for `plugin_id`.
2. `PluginHost` validates that required Tier 1 settings/secrets are present (or enables into an unconfigured/not-ready state when the plugin supports post-enable setup, matching `SpeechStore` readiness semantics).
3. `PluginHost` constructs the adapter, invokes `await asyncio.wait_for(adapter.start(host), timeout=15.0)` if `start` is implemented, and atomically persists `enabled: true` to `data/plugins.json`.
4. If `start()` raises or times out, `PluginHost` calls `stop()` best-effort and leaves `enabled: false`.

#### Hot Disable & Active-Usage Guard
Disabling a plugin (or deleting a plugin instance) is **fail-closed** and mirrors the `VoiceConflict` / `_active_change()` guard in `src/vauxr/speech/store.py`:

1. **Static reference & paired-connector check:** `PluginHost` inspects:
   - `data/speech.json` (`defaults`, `agents[*].selection`, `devices[*]`) for any active reference to a `stt_backend`, `tts_backend`, or `realtime_backend` owned by the plugin.
   - `data/agents.json` (`active_agent`, `agents[*]`) and `speech.json` `assignments` / `available_agent_ids` for any enabled `AgentAdapter` or paired `ConnectorAdapter` integration owned by the plugin.
   - `data/authz.json` (`integration.requests`, validated via `CredentialStore.integration_agent_valid()`) for any enrolled, non-revoked paired integration backed by a `ConnectorAdapter` plugin.
2. **Live session & peer check:** `PluginHost` inspects:
   - `vauxr.devices.registry` (any device whose `state not in ("idle", "offline")`),
   - `vauxr.realtime.session` (`manager.has_live_session(device_id)`),
   - `vauxr.chat` (`chat.is_active(device_id)`),
   - `vauxr.announcements` (active or queued `0x03` playback using a TTS adapter from this plugin),
   - `vauxr.agents.server` (any connected inbound `/agent` peer belonging to a paired integration of this `ConnectorAdapter`).
3. **Rejection by default:** If any static reference, paired connector integration, connected peer, or live session uses the plugin, disable returns HTTP `409 Conflict` listing the conflicting slot, device, `agent_id`, or `integration_id` entries.
4. **Explicit reassignment/revocation or force:**
   - The owner reassigns the affected speech/agent slots (and revokes or disconnects paired connector integrations when disabling a `ConnectorAdapter`) first (recommended), **or**
   - Passes `force: true` (only permitted when no active turn is in flight, or after explicitly stopping active sessions), which detaches affected overrides using the same atomic pattern as `SpeechStore.detach_agent()`, closes active connector peer sessions without silently mutating `data/authz.json` credentials, calls `await asyncio.wait_for(adapter.stop(), timeout=10.0)`, and persists `enabled: false`.

---

## 4. Exact Python `Protocol` Signatures

All protocols below live in a new public SDK module `vauxr.plugins.sdk` (re-exported from `vauxr.sdk`) and use strict Python 3.12 type annotations without `Any`. Every signature is grounded in the existing runtime seams in `src/vauxr/`.

### 4.1 Shared Types

```python
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from vauxr.speech.models import Selection
from vauxr.speech.modes import VoiceMode

ReadinessState = Literal["ready", "unavailable", "unconfigured"]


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
```

### 4.2 `STTAdapter`

Grounded in:
- `src/vauxr/speech/wyoming_stt.py`: `transcribe(chunks, sample_rate=16000, timeout=30.0, *, backend=..., device_id=...) -> str`
- `src/vauxr/realtime/wyoming.py`: `WyomingSTTService(SegmentedSTTService)` with `selection`, `device_id`, and `admit_segment`
- `src/vauxr/speech/store.py`: `readiness(backend)`

```python
from pipecat.services.stt_service import STTService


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
    ) -> str:
        """Transcribe 16-bit little-endian mono PCM chunks for a Standard WS turn.

        Returns the recognized transcript string (empty string if no speech).
        Must honor timeout and never include secrets in exceptions.
        """
        ...

    def create_pipecat_stt(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
    ) -> STTService | None:
        """Construct a Pipecat STTService (SegmentedSTTService or streaming STT)
        for a WebRTC Pipeline session, or return None to use core's default wrapper.

        Simple plugins that only implement transcribe() may return None; core
        wraps transcribe() in a default Pipecat STT service automatically.
        Streaming providers override this method for native low-latency streaming.

        Core passes selection (immutable per-segment snapshot getter) and
        admit_segment (VAD admission gate from RealtimeSession).
        """
        ...

    async def readiness(self) -> ReadinessStatus:
        """Bounded (<= 2 s) connectivity/model check with no audio inference."""
        ...
```

### 4.3 `TTSAdapter`

Grounded in:
- `src/vauxr/speech/wyoming_tts.py`: `synthesize(text, *, selection=..., device_id=..., target_rate=..., abort_event=..., on_sample_rate=...) -> AsyncIterator[bytes]`
- `src/vauxr/speech/openai.py`: `synthesize(...)`, `readiness(backend)`, `VOICES`
- `src/vauxr/realtime/wyoming.py`: `WyomingTTSService(TTSService)`
- `src/vauxr/pipeline.py` (`0x02` reply frames), `src/vauxr/announcements.py` and `src/vauxr/agents/announce_handler.py` (`0x03` proactive push frames)

```python
from pipecat.services.tts_service import TTSService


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
    ) -> AsyncIterator[bytes]:
        """Stream 16-bit little-endian mono PCM chunks for both 0x02 reply audio
        (vauxr.pipeline) and 0x03 proactive push audio (vauxr.announcements /
        vauxr.agents.announce_handler).

        Contract:
        - Invoke on_sample_rate(effective_rate) once before or with the first chunk.
        - If target_rate is provided and differs from the provider's native rate,
          resample to target_rate (adapters may reuse the core Butterworth LPF
          resampler from vauxr.speech.wyoming_tts).
        - Stop yielding promptly when abort_event is set.
        """
        ...

    def create_pipecat_tts(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
    ) -> TTSService | None:
        """Construct a Pipecat TTSService for a WebRTC Pipeline session, or
        return None to use core's default wrapper.

        Simple plugins that only implement synthesize() may return None; core
        wraps synthesize() in a default Pipecat TTS service automatically.
        Streaming providers override this method for native low-latency streaming.
        """
        ...

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        """Discover available voices dynamically (bounded timeout <= 5 s) or return
        the adapter's static voice catalog when the backend does not expose discovery.
        """
        ...

    async def readiness(self) -> ReadinessStatus:
        """Bounded (<= 2 s) model/service check; must not synthesize audio."""
        ...
```

### 4.4 `RealtimeAdapter`

Grounded in:
- `src/vauxr/realtime/live.py`: `LiveService`, `BackendWorker`, `OutputGain`, `start_live`, `speak_followup`, `seed_followup_context`, `claim_consultation`, `flush_transcript`
- `src/vauxr/realtime/gain.py`: `apply_gain`, `db_to_linear` and `src/vauxr/speech/store.py`: `LIVE_GAIN_KEY = "realtime_output_gain_db"` (`[-24, 12]` dB)
- `src/vauxr/realtime/transcript.py`: `TranscriptRelay`
- `src/vauxr/realtime/followup.py`: `play(..., follow_up=follow_up)` and `src/vauxr/pipeline.py`: `[[follow_up]]` tag handling

```python
from pipecat.processors.frame_processor import FrameProcessor


@dataclass(frozen=True)
class TranscriptFragment:
    """Immutable closed-turn record persisted to the backing agent."""

    id: str
    role: Literal["user", "assistant"]
    text: str
    delivered: bool = False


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
    def output_gain_db(self) -> float:
        """Per-device output gain in [-24.0, 12.0] dB from SpeechStore.realtime_output_gain_db()."""
        ...

    def emit_transcript_snapshot(
        self,
        role: Literal["user", "assistant"],
        text: str,
        turn_id: str,
        *,
        final: bool,
    ) -> None:
        """Push replaceable browser display snapshot through TranscriptRelay."""
        ...

    async def record_transcript(self, fragments: Sequence[TranscriptFragment]) -> None:
        """Persist closed turn fragments to the active agent transcript history."""
        ...

    def note_user_prompt(self) -> None:
        """Advance device prompt revision (cancels stale held follow-ups)."""
        ...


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
    ) -> FrameProcessor:
        """Construct the provider Pipecat Live FrameProcessor.

        Core pipeline assembly (src/vauxr/realtime/live.py) inserts
        OutputGain(output_gain_db) and OutputJitterBuffer() downstream of
        this processor before SmallWebRTCTransport.output(). Adapters receive
        output_gain_db for diagnostics/telemetry and must NOT double-apply gain.

        When the provider delegates a user utterance to the backend agent, it calls
        host.consult_agent(session.agent_id, prompt, device_id=session.device_id, human=...)
        rather than importing AgentServer directly.
        """
        ...

    async def speak_followup(
        self,
        service: FrameProcessor,
        text: str,
        *,
        follow_up: bool = False,
    ) -> None:
        """Deliver a proactive/follow-up reply natively over the active Live peer.

        Core strips [[follow_up]] prior to invocation and passes the resolved
        follow_up boolean so device activity knows whether to reopen the mic
        after audio drains (src/vauxr/realtime/followup.py).
        """
        ...

    async def seed_followup_context(
        self,
        service: FrameProcessor,
        text: str,
    ) -> None:
        """Seed silent assistant context into a warm Live peer when a follow-up was
        spoken over Standard WS audio instead of native WebRTC.
        """
        ...

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        """Return supported Live voice IDs (e.g. marin, cedar)."""
        ...

    async def readiness(self) -> ReadinessStatus:
        """Bounded (<= 2 s) credential/model check with no audio session."""
        ...
```

### 4.5 `AgentAdapter`

Grounded in:
- `src/vauxr/agents/langchain.py`: `answer(agent_id, device_id, text, *, is_current=...) -> str`
- `src/vauxr/agents/local.py` and `src/vauxr/plugins/agents/definitions.json`: local agent definitions
- `src/vauxr/chat.py`: `run_chat(...)`
- `src/vauxr/realtime/llm.py`: `AgentLLMService`
- `src/vauxr/realtime/session.py` and `src/vauxr/realtime/transport.py`: core-wired WebRTC transport, speaker ID, recording, output gain, and teardown

`AgentAdapter` is scoped strictly to **local, in-process, and outbound-API conversational agents** (such as the bundled **LangChain** adapter, custom Python agents, HTTP/gRPC agent clients, and delegator/router agents). External platforms that pair with Vauxr via owner-approved enrollment and connect over core's inbound Agent WebSocket transport (such as **OpenClaw**) are modeled separately by `ConnectorAdapter` (Section 4.6) so `AgentAdapter` carries zero pairing or inbound-transport coupling.

```python
from typing import Any

from pipecat.pipeline.pipeline import Pipeline
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport


@dataclass(frozen=True)
class AgentCapabilities:
    """Static capability flags inspected by core routing, speech policy, and Live mode."""

    supported_modes: tuple[VoiceMode, ...] = ("pipeline",)
    supports_streaming: bool = True
    supports_live_consult: bool = False
    supports_proactive_push: bool = False
    supports_custom_pipeline: bool = False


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
    is_current: Callable[[], bool] = lambda: True


@dataclass(frozen=True)
class AgentDelta:
    """One streamed increment from AgentAdapter.answer()."""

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

    transport: SmallWebRTCTransport  # Core-wired WebRTC transport (speaker ID, recording, output gain, and teardown attached)
    stt: STTService | None  # Resolved from the device's configured STTAdapter (or None if unavailable)
    tts: TTSService | None  # Resolved from the device's configured TTSAdapter (or None if unavailable)
    host: HostContext  # Scoped host primitives (consult_agent + announce)
    device_id: str
    human: HumanContext | None
    settings: Mapping[str, Any]  # Resolved plugin + instance settings


@runtime_checkable
class AgentAdapter(Protocol):
    """Conversational agent adapter used by Pipeline WS, Pipeline WebRTC, Chat, and Live consult."""

    @property
    def capabilities(self) -> AgentCapabilities: ...

    def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        """Execute one turn and yield incremental text deltas.

        Contract:
        - Streaming agents yield incremental AgentDelta(text=...) chunks followed
          by a terminal AgentDelta(text="", is_final=True).
        - Non-streaming agents (e.g. LangChain) yield a single
          AgentDelta(text=reply, is_final=True).
        - If an agent yields work to the background (asynchronous follow-up later via
          host.announce), it sets yielded=True on the final delta.
        - Core strips [[follow_up]] from spoken text and resolves follow_up
          via vauxr.pipeline.resolve_follow_up() unless explicitly overridden.
        - Must check turn_ctx.is_current() / turn_ctx.abort_event so revoked
          or superseded turns stop promptly without mutating state.
        """
        ...

    async def create_pipecat_pipeline(
        self,
        ctx: PipecatSessionContext,
    ) -> Pipeline | None:
        """Optional hook to construct a custom Pipecat Pipeline for a WebRTC session.

        Returning None (the default) instructs Vauxr core to assemble its standard
        STT -> answer() -> TTS pipeline. Returning a Pipeline lets power agents
        (such as a Fast Delegator or custom voice pipelines) work with Pipecat
        directly while core still owns WebRTC transport setup, speaker ID,
        recording, output gain, and teardown.
        """
        ...

    async def start(self, host: HostContext) -> None:
        """Optional lifecycle hook called when the plugin/instance is enabled or at boot."""
        ...

    async def stop(self) -> None:
        """Optional lifecycle hook called on disable or gateway shutdown."""
        ...

    async def readiness(self) -> ReadinessStatus:
        """Report whether the agent backend is connected/configured."""
        ...
```

#### Optional Custom Pipecat Pipeline Hook

Most `AgentAdapter` plugins only implement `answer()` and leave `capabilities.supports_custom_pipeline = False` (with `create_pipecat_pipeline()` returning `None`), letting Vauxr core assemble the standard `STT -> answer() -> TTS` Pipecat pipeline automatically.

Power agents that need direct Pipecat frame-level control — such as a **Fast Delegator** (low-latency local responder delegating heavy work to another agent via `ctx.host.consult_agent`) or custom multi-stage voice pipelines — set `capabilities.supports_custom_pipeline = True` and return a `Pipeline` from `create_pipecat_pipeline(ctx)`. Core still constructs and owns `ctx.transport` (including speaker ID, recording, output gain, and session teardown) and passes the device's resolved `ctx.stt` / `ctx.tts` services (using core's default wrappers when an `STTAdapter` or `TTSAdapter` returned `None`) alongside `ctx.host`, `ctx.device_id`, `ctx.human`, and resolved `ctx.settings`.

#### Optional Live-Consult Extension Protocol

Local or outbound-API agents that declare `capabilities.supports_live_consult = True` additionally satisfy `LiveConsultAgentAdapter` so `RealtimeAdapter` sessions can bootstrap context, persist closed turns, and release transient scopes without coupling to `AgentServer`:

```python
@runtime_checkable
class LiveConsultAgentAdapter(AgentAdapter, Protocol):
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
```

### 4.6 `ConnectorAdapter`

Grounded in:
- `src/vauxr/auth/store.py` (`CredentialStore`, `data/authz.json`)
- `src/vauxr/provisioning/integration.py` + `src/vauxr/provisioning/integration_http.py` (`/api/integrations/v1/{action}`, `user_code` / `userCode`, owner approval, one-time delivery + durable-save ACK)
- `src/vauxr/provisioning/lifecycle.py` (rotating bearer credentials, revocation)
- `src/vauxr/agents/server.py` (`AgentServer`, `/agent` inbound WS transport) + `src/vauxr/agents/announce_handler.py` (`AnnounceHandler`)
- `src/vauxr/agents/openclaw.py` (`OpenClawClient`), `src/vauxr/agents/integration_metadata.py`, and `src/vauxr/plugins/__init__.py` (bundled `openclaw-*.tgz` client package artifact)

> **Security Boundary — Core Owns Pairing Ceremony & Inbound WS Transport:**
> Vauxr core **exclusively retains** ownership of the audited `data/authz.json` pairing ceremony (`userCode` verification, owner approval, one-time credential delivery with durable-save ACK, rotating bearer credentials, and revocation in `src/vauxr/auth/store.py`, `src/vauxr/provisioning/integration.py`, and `src/vauxr/provisioning/lifecycle.py`) as well as the generic inbound Agent WebSocket transport (`/agent` in `src/vauxr/agents/server.py` + `AnnounceHandler` in `src/vauxr/agents/announce_handler.py`).
>
> **`ConnectorAdapter` plugins never mint, read, persist, or bypass pairing credentials.** A connector plugin provides platform-specific enrollment UX metadata (install steps, requested scopes, optional bundled client package artifact), reacts to core-invoked lifecycle hooks, and routes turns/live consults over core's authenticated transport (or via operator-configured outbound tokens when `auth_mode == "outbound_token"`).

```python
ConnectorAuthMode = Literal["paired_ws", "outbound_token"]
ConnectorHealthState = Literal[
    "connected",
    "disconnected",
    "paired",
    "revoked",
    "unconfigured",
    "unavailable",
]


@dataclass(frozen=True)
class ClientPackageArtifact:
    """Optional bundled client package metadata served by core (e.g. openclaw-*.tgz)."""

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


@runtime_checkable
class ConnectorAdapter(Protocol):
    """External paired-platform connector (e.g. OpenClaw) layered on core authz & /agent WS."""

    @property
    def connector_id(self) -> str:
        """Stable connector identifier (e.g. "openclaw")."""
        ...

    @property
    def display_name(self) -> str:
        """Human-readable platform name shown in the pairing and integrations UI."""
        ...

    @property
    def auth_mode(self) -> ConnectorAuthMode:
        """Authentication transport mode: "paired_ws" (core authz.json + /agent WS)
        or "outbound_token" (operator-managed outbound API/WS token)."""
        ...

    @property
    def supports_live_consult(self) -> bool:
        """Whether paired integrations support Realtime Live bootstrap, consult, and transcript sync."""
        ...

    def connect_metadata(self, origin: str) -> ConnectorSetupInfo:
        """Return enrollment instructions, requested scopes, and optional bundled
        client package artifact metadata (e.g. openclaw-*.tgz) for the given gateway origin.

        Must never return credentials or bypass core's /api/integrations/v1/* ceremony.
        """
        ...

    # --- Core-driven lifecycle hooks ---

    async def on_paired(self, integration: PairedIntegrationInfo, host: HostContext) -> None:
        """Called by core after owner approval + durable-save ACK completes in data/authz.json."""
        ...

    async def on_connected(self, integration_id: str, peer: ConnectorPeerInfo) -> None:
        """Called by core after an inbound /agent WS peer authenticates for integration_id."""
        ...

    async def on_disconnected(self, integration_id: str) -> None:
        """Called by core when the authenticated peer disconnects."""
        ...

    async def on_revoked(self, integration_id: str) -> None:
        """Called by core after an integration credential is revoked in data/authz.json."""
        ...

    async def health(self, integration_id: str) -> ConnectorStatus:
        """Bounded (<= 2 s) status check for one integration_id; never leaks secrets."""
        ...

    # --- Uniform turn routing ---

    def answer(self, integration_id: str, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        """Execute one turn for integration_id and yield incremental AgentDelta chunks.

        Shares the exact TurnContext / AgentDelta contract as AgentAdapter.answer()
        so src/vauxr/pipeline.py, src/vauxr/chat.py, src/vauxr/realtime/llm.py, and
        host.consult_agent(...) route uniformly to any AgentAdapter or paired
        ConnectorAdapter with zero cross-plugin imports.
        """
        ...
```

#### Optional Live-Consult Extension for Paired Connectors

Connectors declaring `supports_live_consult = True` (such as the bundled OpenClaw `ConnectorAdapter`) additionally satisfy `LiveConsultConnectorAdapter`, mirroring `LiveConsultAgentAdapter` with explicit `integration_id` scoping:

```python
@runtime_checkable
class LiveConsultConnectorAdapter(ConnectorAdapter, Protocol):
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
```

---

## 5. `HostContext` Primitives

`PluginHost` injects a scoped `HostContext` into every plugin instance at creation and `start(host)`. Plugins **never** import other plugins, `AgentServer`, `announcements`, or `SecretStore` directly.

```python
MAX_CONSULT_DEPTH = 3


@dataclass(frozen=True)
class ConsultResult:
    """Outcome of host.consult_agent()."""

    text: str
    yielded: bool = False
    follow_up: bool = False


@dataclass(frozen=True)
class AnnounceResult:
    """Outcome of host.announce(), aligned with vauxr.announcements & AnnounceHandler."""

    status: Literal[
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
    reason: str = ""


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
    ) -> ConsultResult:
        """Consult another registered agent or paired connector integration through PluginHost.

        Unifies:
        - Realtime Live BackendWorker delegation (src/vauxr/realtime/live.py),
        - Delegator / router AgentAdapter plugins, and
        - Uniform routing to both local/outbound AgentAdapter plugins and paired
          ConnectorAdapter integrations without cross-plugin imports.
        """
        ...

    async def announce(
        self,
        device_id: str,
        text: str,
        *,
        follow_up: bool = False,
        idempotency_key: str | None = None,
    ) -> AnnounceResult:
        """Submit proactive speech to one device via the core announcement pipeline."""
        ...

    def get_settings(
        self,
        *,
        instance_id: str | None = None,
    ) -> PluginInstanceConfig:
        """Read this plugin resolved Tier 1 (and optional Tier 2) settings & secrets."""
        ...
```

### 5.1 `host.consult_agent` Cycle & Depth Guard

`PluginHost` tracks the active consultation call stack in a `contextvars.ContextVar[tuple[str, ...]]` (`_consult_chain`, default `()`) so nested async calls automatically inherit caller provenance:

1. **Cycle detection:** Before invoking `target_agent_id`, `PluginHost` checks `if target_agent_id in chain:` and immediately raises `ConsultCycleError` (a `ValueError` subclass) without dispatching the call.
2. **Depth limit:** If `len(chain) >= MAX_CONSULT_DEPTH` (default `3`), `PluginHost` raises `ConsultDepthError`.
3. **Authorization & availability:** `PluginHost` verifies `target_agent_id` exists in `vauxr.agents.registry`, its owning plugin is `enabled`, the target is permitted for `device_id` (respecting `available_agent_ids` when configured), and — when the target is backed by a `ConnectorAdapter` with `auth_mode == "paired_ws"` — its `data/authz.json` integration binding is valid and non-revoked.
4. **Background mode (`background=True`):** Spawns a tracked, cancellation-owned task bound to the device/plugin lifecycle and returns `ConsultResult(text="", yielded=True)` immediately. When the background task completes with spoken output, the caller (or host) delivers it via `host.announce(...)`.
5. **No cross-plugin imports:** Because `PluginHost` resolves `target_agent_id` uniformly to either an `AgentAdapter` or a paired `ConnectorAdapter` internally, `src/vauxr/chat.py`, `src/vauxr/pipeline.py`, `RealtimeAdapter` plugins, and delegator agents never import OpenClaw, LangChain, or any third-party package.

### 5.2 `host.announce` Routing

`host.announce(device_id, text, *, follow_up=False, idempotency_key=None)` delegates to the unified core proactive-speech pipeline (`src/vauxr/announcements.py` + `src/vauxr/agents/announce_handler.py`):

1. Validates text bounds (`1..2000` chars after stripping `[[follow_up]]`) and `chat_only` policy.
2. Enforces device authentication, `Operation.DEVICE_AUDIO` policy, and per-connection deduplication when `idempotency_key` is supplied.
3. Enqueues onto the device's single FIFO `0x03` queue (`announcements.enqueue_speech`), holding while the device is busy (up to `HOLD_SECONDS = 30.0`).
4. Selects native WebRTC follow-up (`vauxr.realtime.followup.play`) when the device advertises `realtime.followup` and is in `live` mode, or streams paced `0x03` PCM frames via the device's resolved `TTSAdapter` otherwise — never retrying a native failure over WebSocket.

---

## 6. Two-Tier Declarative Settings

Vauxr already ships plugin-declared settings in `src/vauxr/plugins/settings.py` (`SettingField`, `PluginSettings`, `PluginStore`) backed by mode-`0600` `SecretStore` in `src/vauxr/settings/providers.py` (`data/settings-secrets.json`). The Plugin SDK extends this contract to **two tiers** without breaking existing keys or HTTP semantics.

### 6.1 Tier 1 vs. Tier 2

| Tier | Scope | Example Fields | Non-Secret Path (`data/plugin-settings.json`) | Secret Key (`data/settings-secrets.json`, mode `0600`) |
| --- | --- | --- | --- | --- |
| **Tier 1: Plugin-level** | Shared across all instances & capabilities of `plugin_id` | `api_key` (`secret`), `base_url` (`string`), `organization_id` (`string`) | `plugins.<plugin_id>.<key>` | `plugin:<plugin_id>:<key>` |
| **Tier 2: Instance / Capability-level** | Scoped to one configured instance `instance_id` (when `multi_instance=True` or per-capability overrides exist) | `host` (`string`), `port` (`integer`), `model` (`string`), `instance_token` (`secret`) | `instances.<plugin_id>.<instance_id>.<key>` | `plugin:<plugin_id>:instance:<instance_id>:<key>` |

### 6.2 Schema & Resolution Rules

- **Reuse `SettingField`:** Both `manifest.settings_fields` (Tier 1) and `manifest.instance_settings_fields` (Tier 2) use the existing frozen `SettingField(key, label, type, required, default, choices, min, max)` dataclass from `src/vauxr/plugins/settings.py`.
- **Supported types:** `"string"`, `"integer"`, `"boolean"`, `"secret"` (same bounds and control-character checks as `validate_value()`).
- **Secret safety invariants (unchanged):**
  - `type == "secret"` fields **cannot** declare a `default`.
  - Secrets are written exclusively through `SecretStore.change()` (`mkstemp` + atomic replace + `os.chmod(..., 0o600)`).
  - HTTP `GET` views (`/api/settings/plugins`, `/api/settings/plugins/{plugin_id}/instances/{instance_id}`) **never** return secret values; they return `secrets: {key: bool}` with `Cache-Control: no-store`.
  - Secret updates require either a non-empty replacement in `secrets` or explicit removal in `clear_secrets`, never both.
- **Effective merge order:** For a given instance, Tier 2 non-secret values override Tier 1 defaults/values on matching keys; secrets resolve independently by tier key with optional fallback from Tier 2 to Tier 1 when a capability inherits a shared plugin credential (e.g. `openai-tts` and `openai-live` sharing one OpenAI API key).
- **Schema version bump:** `data/plugin-settings.json` accepts `version: 1` (existing flat `plugins` map) and `version: 2` (adds optional top-level `instances` map). Existing `version: 1` files remain valid and upgrade lazily on the first Tier 2 write.

---

## 7. Non-Goals for v1

The following capabilities are **explicitly out of scope for v1** to keep the initial SDK surface small, verifiable, and grounded in production workloads:

1. **Emotion & prosody pipeline hooks:** Expressive SSML/prosody annotations, emotion tags, speaking-rate/pitch control frames, and paralinguistic side-channels between `AgentAdapter` and `TTSAdapter` / `RealtimeAdapter` are deferred until concrete agent prototyping demonstrates real cross-provider requirements.
2. **Out-of-process / WASM plugin sandboxing:** v1 plugins run in-process within the Vauxr Python 3.12 runtime under per-plugin error boundaries and `HostContext` scoping. OS/container isolation remains the deployment boundary.
3. **In-UI package installation:** Installing or upgrading Python distributions (`pip` / `uv`) remains an explicit operator action outside the web portal; the portal manages enable/disable and declarative settings only.
4. **Custom device/agent wire protocols or custom pairing auth:** Plugins do not register arbitrary HTTP routes, alter the `/device` (`0x01`/`0x02`/`0x03`) or `/agent` wire protocols, or mint/bypass `data/authz.json` pairing credentials.

---

## 8. Migration & Backward-Compatibility Plan

Existing installations must upgrade with **zero breaking changes** to persisted state or operator workflows.

### 8.1 `data/speech.json`

- **Existing format preserved:** `version: 1` and `version: 2` documents (`providers`, `defaults`, `devices`, `agents`, `assignments`, `capabilities`, `available_agent_ids`, `realtime_output_gain_db`) remain authoritative and valid.
- **Adapter ID mapping:** Existing `Backend.adapter` strings map directly to bundled plugin IDs:
  - `"wyoming"`, `"whisper"`, `"parakeet-v3"` → bundled `wyoming-stt` / `whisper` / `parakeet-v3` `STTAdapter`
  - `"wyoming"`, `"piper"`, `"kokoro"` → bundled `wyoming-tts` / `piper` / `kokoro` `TTSAdapter`
  - `"openai"` → bundled `openai-tts` `TTSAdapter`
  - `"openai-live"` → bundled `openai-live` `RealtimeAdapter`
- **Dynamic validation:** `src/vauxr/speech/catalog.py` replaces its static `_ADAPTERS` dict with a query to `PluginHost.registered_adapters(kind)`, so bundled adapters validate identically and enabled third-party speech plugins automatically become valid `Backend.adapter` targets.

### 8.2 `data/agents.json` & `data/authz.json`

- **Existing formats preserved:** `data/agents.json` `version: 1` records (`id`, `name`, `type`, `createdAt`, `builtin`, `integration`, `definition_id`), the legacy `"support"` / `"langgraph"` → `"langchain"` migration in `src/vauxr/agents/registry.py`, and existing `data/authz.json` enrolled integrations remain intact with **zero re-pairing required** on upgrade.
- **Additive `plugin_id` / `connector_id` resolution:**
  - `type == "openclaw"` (with `integration: true`) resolves to the bundled `openclaw` **`ConnectorAdapter`** (`auth_mode = "paired_ws"`) backed by core's audited `data/authz.json` pairing record and `/agent` inbound WS transport.
  - `type == "openclaw-direct"` resolves to the bundled `openclaw` **`ConnectorAdapter`** (`auth_mode = "outbound_token"` via `OpenClawClient`).
  - `type == "langchain"` resolves to the bundled `langchain` **`AgentAdapter`** (reading `definition_id` from `src/vauxr/plugins/agents/definitions.json`).
  - Third-party local/outbound agents add `type: "plugin"` with an explicit `plugin_id` (and optional `instance_id`) in `data/agents.json` (schema `version: 2`, backward-compatible reader for `version: 1`).
  - Third-party paired platforms enroll through core's `/api/integrations/v1/*` ceremony into `data/authz.json` and project a routing row with `integration: true` and explicit `connector_id` / `plugin_id`.

### 8.3 `data/settings-secrets.json`

- **No key migration required:** Existing secret keys (`provider:<profile_id>` from `ProviderStore` and `plugin:<plugin_id>:<field_key>` from `PluginStore`) remain untouched in `version: 1` mode-`0600` `data/settings-secrets.json`.
- **Additive Tier 2 namespace:** Instance-scoped secrets use `plugin:<plugin_id>:instance:<instance_id>:<field_key>`, which is disjoint from both `provider:*` and Tier 1 `plugin:<plugin_id>:<field_key>` keys.
- **OpenAI credential bridge:** `speech_credential(backend_id)` in `src/vauxr/settings/providers.py` continues to resolve `ProviderStore` bindings and `OPENAI_API_KEY` for bundled OpenAI adapters while Tier 1 plugin secrets become the unified path for new plugins.

### 8.4 Phased Implementation Sequence

1. **Phase 1 — Core SDK & Bundled Adapters:** Introduce `vauxr.plugins.sdk` protocols (`STTAdapter`, `TTSAdapter`, `RealtimeAdapter`, `AgentAdapter`, `ConnectorAdapter`), `PluginHost`, `HostContext` (`consult_agent` + `announce`), and wrap existing Wyoming, OpenAI TTS, OpenAI Live, LangChain (`AgentAdapter`), and OpenClaw (`ConnectorAdapter`) modules behind the five protocols with full unit-test parity.
2. **Phase 2 — Discovery & Lifecycle:** Enable `importlib.metadata.entry_points(group="vauxr.plugins")`, `data/plugins.json` persistence (`installed ≠ active`), hot enable/disable with active-usage guard, and Tier 2 settings in `PluginStore`.
3. **Phase 3 — Portal & Management API:** Expose plugin catalog, enable/disable controls, conflict diagnostics, and two-tier declarative settings forms in the owner web portal.
