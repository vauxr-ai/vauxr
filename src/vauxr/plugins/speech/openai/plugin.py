"""Built-in unified OpenAI plugin (STTAdapter + TTSAdapter + RealtimeAdapter).

Supports official OpenAI APIs (api.openai.com) and custom OpenAI-compatible
endpoints — including the Vauxr Hush API (api.vauxr.ai), self-hosted
gateways, Groq, or Speaches — via shared SecretStore / env fallback and
per-instance custom base_url / api_key overrides.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from vauxr.plugins.speech.openai import client as openai_speech
from vauxr.config import get_config
from vauxr.plugins.sdk import (
    HostContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    RealtimeSessionContext,
    VoiceInfo,
)
from vauxr.plugins.settings import SettingField
from vauxr.plugins.speech.openai.auth import resolve_openai_api_key
from vauxr.settings.providers import ProviderSpec
from vauxr.speech.models import Backend, Selection

if TYPE_CHECKING:
    from pipecat.processors.frame_processor import FrameProcessor
    from pipecat.services.stt_service import STTService
    from pipecat.services.tts_service import TTSService
    from vauxr.config import Config

MANIFEST = PluginManifest(
    id="openai",
    name="OpenAI Speech & Realtime",
    version="1.0.0",
    capabilities=frozenset({"stt", "tts", "realtime"}),
    min_vauxr_version="0.0.0.dev0",
    multi_instance=True,
    description=(
        "Unified OpenAI and OpenAI-compatible STT, TTS, and GPT-Live Realtime "
        "provider with custom endpoint (base_url) support — ready for the "
        "Vauxr Hush API (api.vauxr.ai) and self-hosted gateways."
    ),
    settings_fields=(
        SettingField(key="api_key", label="OpenAI API Key", type="secret", required=False, env_var="OPENAI_API_KEY"),
        SettingField(key="base_url", label="Default Base URL", type="string", required=False, default="https://api.openai.com"),
        SettingField(key="stt_model", label="Default STT Model", type="string", required=False, default=openai_speech.STT_MODEL),
        SettingField(key="tts_model", label="Default TTS Model", type="string", required=False, default=openai_speech.MODEL),
        SettingField(key="realtime_model", label="Default Realtime Model", type="string", required=False, default=openai_speech.LIVE_MODEL),
    ),
    instance_settings_fields=(
        SettingField(key="base_url", label="Endpoint Base URL", type="string", required=False),
        SettingField(key="api_key", label="Instance API Key", type="secret", required=False),
        SettingField(key="model", label="Model", type="string", required=False),
        SettingField(key="voice", label="Default Voice", type="string", required=False),
    ),
)


def _host_port_from_url(url: str) -> tuple[str, int]:
    parsed = urlsplit(openai_speech.normalize_base_url(url))
    host = parsed.hostname or "api.openai.com"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return host, port


class OpenAIPluginAdapter:
    """Unified OpenAI STTAdapter + TTSAdapter + RealtimeAdapter (multi-instance)."""

    shipped_priority: int = 20
    PROVIDER_SPEC: ProviderSpec = ProviderSpec(
        id="openai",
        label="OpenAI",
        protocol="openai",
        allowed_auth=frozenset({"none", "environment", "inline"}),
        env_var="OPENAI_API_KEY",
        default_endpoint="https://api.openai.com",
        require_auth_on_default_endpoint=True,
        restrict_env_auth_to_default_endpoint=True,
        speech_profile_adapters=frozenset({openai_speech.ADAPTER}),
    )
    supported_adapters: Mapping[str, frozenset[str]] = {
        "stt": frozenset({openai_speech.ADAPTER}),
        "tts": frozenset({openai_speech.ADAPTER}),
        "realtime": frozenset({openai_speech.ADAPTER}),
    }

    def __init__(self, config: PluginInstanceConfig, host: HostContext) -> None:
        self._config = config
        self._host = host

    def _current_config(self, instance_id: str | None = None) -> PluginInstanceConfig:
        target_instance = instance_id if instance_id is not None else self._config.instance_id
        try:
            return self._host.get_settings(instance_id=target_instance)
        except Exception:  # noqa: BLE001
            return self._config

    def _effective_base_url(self, instance_id: str | None = None) -> str:
        cfg = self._current_config(instance_id)
        raw = str(cfg.settings.get("base_url") or "https://api.openai.com").strip()
        return openai_speech.normalize_base_url(raw) if raw else "https://api.openai.com"

    def _effective_api_key(self, instance_id: str | None = None) -> str | None:
        target_instance = instance_id if instance_id is not None else self._config.instance_id
        try:
            cfg = self._host.get_settings(instance_id=target_instance)
            return cfg.secrets.get("api_key") or None
        except Exception:  # noqa: BLE001
            secret = self._config.secrets.get("api_key")
            if secret:
                return secret
            return resolve_openai_api_key(instance_id=target_instance)

    def _backend_from_config(self, kind: str, *, voice_id: str | None = None) -> Backend:
        cfg = self._current_config()
        url = self._effective_base_url()
        host, port = _host_port_from_url(url)
        instance_model = str(cfg.settings.get("model") or "").strip()
        if kind == "stt":
            model = instance_model or str(cfg.settings.get("stt_model") or openai_speech.STT_MODEL)
            return Backend(
                cfg.instance_id or "openai-stt",
                "stt",
                openai_speech.ADAPTER,
                model,
                host,
                port,
            )
        if kind == "realtime":
            model = instance_model or str(cfg.settings.get("realtime_model") or openai_speech.LIVE_MODEL)
            voices = (voice_id,) if voice_id else openai_speech.LIVE_VOICES
            return Backend(
                cfg.instance_id or "openai-live",
                "realtime",
                openai_speech.ADAPTER,
                model,
                host,
                port,
                voices,
            )
        model = instance_model or str(cfg.settings.get("tts_model") or openai_speech.MODEL)
        voices = (voice_id,) if voice_id else openai_speech.VOICES
        return Backend(
            cfg.instance_id or "openai-tts",
            "tts",
            openai_speech.ADAPTER,
            model,
            host,
            port,
            voices,
        )

    def shipped_backends(self, cfg: Config) -> tuple[Backend, ...]:
        del cfg
        return (
            Backend(
                "openai-tts",
                "tts",
                openai_speech.ADAPTER,
                openai_speech.MODEL,
                "api.openai.com",
                443,
                openai_speech.VOICES,
            ),
            Backend(
                "openai-live",
                "realtime",
                openai_speech.ADAPTER,
                openai_speech.LIVE_MODEL,
                "api.openai.com",
                443,
                openai_speech.LIVE_VOICES,
            ),
        )

    def validate_backend(self, backend: Backend) -> None:
        if (
            not isinstance(backend.host, str)
            or not backend.host
            or len(backend.host) > 253
            or any(c in backend.host for c in " /@?#\\")
            or any(ord(c) < 33 for c in backend.host)
            or type(backend.port) is not int
            or not 1 <= backend.port <= 65535
        ):
            raise ValueError("Invalid speech backend")

    # --- STTAdapter ---

    async def transcribe_backend(
        self,
        chunks: Sequence[bytes],
        *,
        sample_rate: int = 16000,
        timeout: float = 30.0,
        backend: Backend,
        device_id: str | None = None,
    ) -> str:
        text = await openai_speech.transcribe(
            chunks,
            sample_rate=sample_rate,
            timeout=timeout,
            backend=backend,
        )
        if text.strip():
            from vauxr.devices.metrics import record

            record(device_id, "stt_transcriptions")
        return text

    async def transcribe(
        self,
        chunks: Sequence[bytes],
        *,
        sample_rate: int = 16000,
        timeout: float = 30.0,
        device_id: str | None = None,
    ) -> str:
        backend = self._backend_from_config("stt")
        text = await openai_speech.transcribe(
            chunks,
            sample_rate=sample_rate,
            timeout=timeout,
            backend=backend,
            url_override=self._effective_base_url(),
            api_key_override=self._effective_api_key(),
        )
        if text.strip():
            from vauxr.devices.metrics import record

            record(device_id, "stt_transcriptions")
        return text

    def create_pipecat_stt(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
    ) -> STTService | None:
        from vauxr.realtime.speech import SpeechSTTService

        return SpeechSTTService(
            selection=selection,
            device_id=device_id,
            admit_segment=admit_segment,
        )

    # --- TTSAdapter ---

    async def synthesize_backend(
        self,
        text: str,
        *,
        selection: Selection,
        target_rate: int | None = None,
        abort_event: asyncio.Event | None = None,
        on_sample_rate: Callable[[int], None] | None = None,
        device_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        from vauxr.devices.metrics import record

        had_audio = False
        async for chunk in openai_speech.synthesize(
            text,
            selection=selection,
            target_rate=target_rate,
            abort_event=abort_event,
            on_sample_rate=on_sample_rate,
        ):
            had_audio = had_audio or bool(chunk)
            yield chunk
        if had_audio and not (abort_event and abort_event.is_set()):
            record(device_id, "tts_syntheses")

    async def synthesize(
        self,
        text: str,
        *,
        voice_id: str,
        target_rate: int | None = None,
        abort_event: asyncio.Event | None = None,
        on_sample_rate: Callable[[int], None] | None = None,
        device_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        from vauxr.devices.metrics import record

        selection = Selection(
            stt=self._backend_from_config("stt"),
            tts=self._backend_from_config("tts", voice_id=voice_id),
            voice_id=voice_id,
        )
        had_audio = False
        async for chunk in openai_speech.synthesize(
            text,
            selection=selection,
            target_rate=target_rate,
            abort_event=abort_event,
            on_sample_rate=on_sample_rate,
            url_override=self._effective_base_url(),
            api_key_override=self._effective_api_key(),
        ):
            had_audio = had_audio or bool(chunk)
            yield chunk
        if had_audio and not (abort_event and abort_event.is_set()):
            record(device_id, "tts_syntheses")

    def create_pipecat_tts(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        **kwargs: Any,
    ) -> TTSService | None:
        from vauxr.realtime.speech import SpeechTTSService

        return SpeechTTSService(
            selection=selection,
            device_id=device_id,
            **kwargs,
        )

    # --- RealtimeAdapter ---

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
        backend: Backend | None = None,
        share_human_identity: bool = True,
    ) -> FrameProcessor:
        del host, instructions, messages, output_gain_db
        from vauxr.plugins.speech.openai.auth import speech_auth_headers
        from vauxr.plugins.speech.openai.live import OpenAILiveService

        service_settings = {
            "realtime_model": model,
            "realtime_voice": voice_id,
            "realtime_share_human_identity": share_human_identity,
        }
        if backend is not None:
            headers = speech_auth_headers(backend)
            return OpenAILiveService(
                session,
                getattr(session, "agent_id", ""),
                service_settings,
                backend=backend,
                base_url=openai_speech.realtime_base_url(backend),
                auth_headers=headers,
            )
        api_key = self._effective_api_key()
        return OpenAILiveService(
            session,
            getattr(session, "agent_id", ""),
            service_settings,
            api_key=api_key,
        )

    def is_realtime_configured(self, backend: Backend | None = None) -> bool:
        if backend is not None:
            from vauxr.plugins.speech.openai.auth import speech_auth_headers

            try:
                speech_auth_headers(backend)
                return True
            except ValueError:
                return False
        return bool(self._effective_api_key())

    async def speak_followup(
        self,
        service: FrameProcessor,
        text: str,
        *,
        follow_up: bool = False,
    ) -> None:
        del follow_up
        await service.speak_followup(text)  # type: ignore[attr-defined]

    async def seed_followup_context(
        self,
        service: FrameProcessor,
        text: str,
    ) -> None:
        await service.seed_followup_context(text)  # type: ignore[attr-defined]

    # --- Discovery & Readiness ---

    async def discover_backend(self, backend: Backend) -> dict[str, object]:
        return await openai_speech.discover(backend)

    async def readiness_for_backend(self, backend: Backend) -> str:
        if backend.kind == "realtime":
            return (
                "configured"
                if get_config().realtime.enabled and self.is_realtime_configured(backend)
                else "unavailable"
            )
        return await openai_speech.readiness(backend)

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        url = self._effective_base_url()
        if url != "https://api.openai.com":
            backend = self._backend_from_config("tts")
            try:
                discovered = await openai_speech.discover(
                    backend,
                    url_override=url,
                    api_key_override=self._effective_api_key(),
                )
                voices = discovered.get("voices", [])
                if isinstance(voices, list) and voices:
                    return tuple(VoiceInfo(id=str(v), name=str(v)) for v in voices)
            except ValueError:
                pass
        return tuple(VoiceInfo(id=v, name=v) for v in openai_speech.VOICES)

    async def readiness(self) -> ReadinessStatus:
        url = self._effective_base_url()
        api_key = self._effective_api_key()
        if url == "https://api.openai.com" and not api_key:
            return ReadinessStatus(state="unconfigured", detail="OPENAI_API_KEY is not configured")
        backend = self._backend_from_config("tts")
        state = await openai_speech.readiness(
            backend,
            url_override=url,
            api_key_override=api_key,
        )
        return ReadinessStatus(
            state="ready" if state == "ready" else "unavailable",
            detail=f"endpoint={url}",
        )


def plugin() -> PluginDescriptor:
    return PluginDescriptor(manifest=MANIFEST, factory=OpenAIPluginAdapter)
