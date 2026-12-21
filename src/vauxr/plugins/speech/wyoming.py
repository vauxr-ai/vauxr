"""Built-in Wyoming speech plugin (STTAdapter + TTSAdapter).

Covers Whisper, Parakeet-v3, Piper, and Kokoro Wyoming protocol deployments,
preserving TCP discovery/readiness, Standard WS turn transcription & PCM
synthesis, and Pipecat WebRTC Pipeline service factories.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from vauxr.config import get_config
from vauxr.plugins.sdk import (
    HostContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    VoiceInfo,
)
from vauxr.plugins.settings import SettingField
from vauxr.speech.models import Backend, Selection
from vauxr.plugins.speech.wyoming_protocol import WyomingEvent, encode_event, parse_wyoming_events

if TYPE_CHECKING:
    from pipecat.services.stt_service import STTService
    from pipecat.services.tts_service import TTSService
    from vauxr.config import Config

MANIFEST = PluginManifest(
    id="wyoming",
    name="Wyoming Speech",
    version="1.0.0",
    capabilities=frozenset({"stt", "tts"}),
    min_vauxr_version="0.0.0.dev0",
    multi_instance=False,
    description="Local Wyoming protocol STT and TTS services (Whisper, Parakeet, Piper, Kokoro).",
    settings_fields=(
        SettingField(key="stt_host", label="Default STT Host", type="string", required=False),
        SettingField(key="stt_port", label="Default STT Port", type="integer", required=False, min=1, max=65535),
        SettingField(key="tts_host", label="Default TTS Host", type="string", required=False),
        SettingField(key="tts_port", label="Default TTS Port", type="integer", required=False, min=1, max=65535),
    ),
)


class WyomingPluginAdapter:
    """Bundled Wyoming STTAdapter + TTSAdapter implementation."""

    shipped_priority: int = 10
    supported_adapters: Mapping[str, frozenset[str]] = {
        "stt": frozenset({"wyoming", "whisper", "parakeet-v3"}),
        "tts": frozenset({"wyoming", "piper", "kokoro"}),
    }

    def __init__(self, config: PluginInstanceConfig, host: HostContext) -> None:
        self._config = config
        self._host = host

    def shipped_backends(self, cfg: Config) -> tuple[Backend, ...]:
        return (
            Backend("whisper", "stt", "whisper", "legacy-whisper", cfg.stt.host, cfg.stt.port),
            Backend("piper", "tts", "piper", cfg.tts.voice, cfg.tts.host, cfg.tts.port, (cfg.tts.voice,)),
            Backend("parakeet-v3", "stt", "parakeet-v3", "parakeet-v3", "parakeet", 10300),
            Backend("kokoro", "tts", "kokoro", "kokoro", "kokoro", 10200, ("af_heart",)),
        )

    def _default_stt_backend(self) -> Backend:
        cfg = get_config()
        host = str(self._config.settings.get("stt_host") or cfg.stt.host)
        port_raw = self._config.settings.get("stt_port")
        port = int(port_raw) if isinstance(port_raw, int) and 1 <= port_raw <= 65535 else cfg.stt.port
        return Backend("whisper", "stt", "whisper", "legacy-whisper", host, port)

    def _default_tts_backend(self, voice_id: str | None = None) -> Backend:
        cfg = get_config()
        host = str(self._config.settings.get("tts_host") or cfg.tts.host)
        port_raw = self._config.settings.get("tts_port")
        port = int(port_raw) if isinstance(port_raw, int) and 1 <= port_raw <= 65535 else cfg.tts.port
        voice = voice_id or cfg.tts.voice
        return Backend("piper", "tts", "piper", voice, host, port, (voice,))

    async def transcribe_backend(
        self,
        chunks: Sequence[bytes],
        *,
        sample_rate: int = 16000,
        timeout: float = 30.0,
        backend: Backend,
        device_id: str | None = None,
    ) -> str:
        from vauxr.plugins.speech.wyoming_client import transcribe_wyoming

        return await transcribe_wyoming(
            chunks,
            sample_rate=sample_rate,
            timeout=timeout,
            backend=backend,
            device_id=device_id,
        )

    async def transcribe(
        self,
        chunks: Sequence[bytes],
        *,
        sample_rate: int = 16000,
        timeout: float = 30.0,
        device_id: str | None = None,
    ) -> str:
        return await self.transcribe_backend(
            chunks,
            sample_rate=sample_rate,
            timeout=timeout,
            backend=self._default_stt_backend(),
            device_id=device_id,
        )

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
        from vauxr.plugins.speech.wyoming_client import synthesize_wyoming

        async for chunk in synthesize_wyoming(
            text,
            selection=selection,
            device_id=device_id,
            target_rate=target_rate,
            abort_event=abort_event,
            on_sample_rate=on_sample_rate,
        ):
            yield chunk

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
        selection = Selection(
            stt=self._default_stt_backend(),
            tts=self._default_tts_backend(voice_id),
            voice_id=voice_id,
        )
        async for chunk in self.synthesize_backend(
            text,
            selection=selection,
            target_rate=target_rate,
            abort_event=abort_event,
            on_sample_rate=on_sample_rate,
            device_id=device_id,
        ):
            yield chunk

    def create_pipecat_stt(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
    ) -> STTService | None:
        from vauxr.realtime.wyoming import WyomingSTTService

        return WyomingSTTService(
            selection=selection,
            device_id=device_id,
            admit_segment=admit_segment,
        )

    def create_pipecat_tts(
        self,
        *,
        selection: Callable[[], Selection],
        device_id: str | None = None,
        **kwargs: Any,
    ) -> TTSService | None:
        from vauxr.realtime.wyoming import WyomingTTSService

        return WyomingTTSService(
            selection=selection,
            device_id=device_id,
            **kwargs,
        )

    async def discover_backend(self, backend: Backend) -> dict[str, object]:
        """Wyoming describe metadata; never synthesizes or starts voice."""
        writer = None
        try:
            async with asyncio.timeout(3):
                reader, writer = await asyncio.open_connection(backend.host, backend.port)
                writer.write(encode_event(WyomingEvent("describe")))
                await writer.drain()
                buffer = b""
                received = 0
                while received < 262144:
                    chunk = await reader.read(8192)
                    if not chunk:
                        break
                    received += len(chunk)
                    events, buffer = parse_wyoming_events(buffer + chunk)
                    for event in events:
                        if event.type == "info":
                            programs = event.data.get("asr" if backend.kind == "stt" else "tts", [])
                            models, voices = set(), set()
                            for program in programs:
                                for model in program.get("models", []):
                                    if isinstance(model.get("name"), str):
                                        models.add(model["name"])
                                for voice in program.get("voices", []):
                                    if isinstance(voice.get("name"), str):
                                        voices.add(voice["name"])
                            return {
                                "models": sorted(models)[:256],
                                "voices": sorted(voices)[:256],
                                "source": "wyoming-describe",
                            }
        except (OSError, TimeoutError, ValueError, TypeError, AttributeError):
            pass
        finally:
            if writer is not None:
                writer.close()
        raise ValueError("Discovery unavailable; retained configuration can be edited manually")

    async def readiness_for_backend(self, backend: Backend) -> str:
        writer = None
        try:
            async with asyncio.timeout(2):
                reader, writer = await asyncio.open_connection(backend.host, backend.port)
                writer.write(encode_event(WyomingEvent("describe")))
                await writer.drain()
                buf = b""
                received = 0
                while received < 262144:
                    data = await reader.read(8192)
                    if not data:
                        break
                    received += len(data)
                    events, buf = parse_wyoming_events(buf + data)
                    for event in events:
                        if event.type == "info":
                            return (
                                "ready"
                                if event.data.get("asr" if backend.kind == "stt" else "tts")
                                else "unavailable"
                            )
            return "unavailable"
        except (OSError, TimeoutError, ValueError, TypeError):
            return "unavailable"
        finally:
            if writer is not None:
                writer.close()

    async def list_voices(self) -> tuple[VoiceInfo, ...]:
        backend = self._default_tts_backend()
        try:
            discovered = await self.discover_backend(backend)
            voices = discovered.get("voices", [])
            if isinstance(voices, list) and voices:
                return tuple(VoiceInfo(id=str(v), name=str(v)) for v in voices)
        except ValueError:
            pass
        return tuple(VoiceInfo(id=v, name=v) for v in backend.voices)

    async def readiness(self) -> ReadinessStatus:
        stt_state = await self.readiness_for_backend(self._default_stt_backend())
        tts_state = await self.readiness_for_backend(self._default_tts_backend())
        if stt_state == "ready" or tts_state == "ready":
            return ReadinessStatus(state="ready", detail=f"stt={stt_state}, tts={tts_state}")
        return ReadinessStatus(state="unavailable", detail=f"stt={stt_state}, tts={tts_state}")


def plugin_descriptor() -> PluginDescriptor:
    return PluginDescriptor(manifest=MANIFEST, factory=WyomingPluginAdapter)
