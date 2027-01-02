"""OpenAI speech API adapter for Pipeline-mode STT and TTS.

Streams 16-bit mono PCM from ``/v1/audio/speech`` (honoring ``X-Audio-Sample-Rate``
when provided, defaulting to 24 kHz) and submits in-memory WAV segments to
``/v1/audio/transcriptions`` for STT. Credentials stay in request headers and
are never logged or returned.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.parse
from collections.abc import AsyncIterator, Callable, Sequence

import aiohttp

from vauxr.speech.audio import pcm_to_wav
from vauxr.speech.models import Backend, Selection
from vauxr.plugins.speech.openai.waking import (
    GPU_WAKING_CODE,
    MAX_GPU_WAKING_ATTEMPTS,
    MAX_GPU_WAKING_WAIT_S,
    is_gpu_waking_payload,
    parse_retry_after,
)
from vauxr.speech.waking import (
    VOICE_ENGINE_WAKING_MESSAGE,
    VOICE_ENGINE_WAKING_REASON,
    VoiceEngineWakingError as CoreVoiceEngineWakingError,
    WakingNotifier,
    current_waking_abort,
    current_waking_notifier,
    notify_waking,
    sleep_or_abort,
)

log = logging.getLogger("vauxr.openai_tts")

ADAPTER = "openai"
STT_MODEL = "whisper-1"
MODEL = "gpt-4o-mini-tts"
LIVE_MODEL = "gpt-live-1"
SOURCE_RATE = 24000
# Shared realtime voices first so the Pipeline default matches GPT-Live.
VOICES = (
    "marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "fable",
    "nova", "onyx", "sage", "shimmer", "verse",
)
LIVE_VOICES = ("marin", "cedar")


class OpenAISpeechError(Exception):
    """Provider rejected or aborted a speech request; message never includes the body."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OpenAITTSError(OpenAISpeechError):
    """Provider rejected or aborted synthesis; message never includes the body."""


class OpenAISTTError(OpenAISpeechError):
    """Provider rejected or failed transcription; message never includes the body."""


class VoiceEngineWakingError(CoreVoiceEngineWakingError, OpenAISpeechError):
    """Voice engine reported `gpu_waking` beyond bounded retry limits."""

    def __init__(self, retry_after: float | None = None) -> None:
        CoreVoiceEngineWakingError.__init__(
            self, VOICE_ENGINE_WAKING_MESSAGE, retry_after=retry_after
        )
        self.status_code = 503
        self.code = GPU_WAKING_CODE
        self.reason = VOICE_ENGINE_WAKING_REASON


async def _extract_http_gpu_waking(response: aiohttp.ClientResponse) -> float | None:
    """Return bounded retry_after seconds when a 503 response reports `gpu_waking`."""
    if response.status != 503:
        return None
    try:
        raw = await response.content.read(16385)
    except (aiohttp.ClientError, OSError, TimeoutError):
        return None
    if len(raw) > 16384:
        return None
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    waking, raw_retry = is_gpu_waking_payload(payload)
    if not waking:
        return None
    return parse_retry_after(response.headers.get("Retry-After"), raw_retry)


def normalize_base_url(url: str) -> str:
    """Normalize an explicit OpenAI-compatible base URL (strips trailing slash and /v1)."""
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3]
    return cleaned


def base_url(backend: Backend, *, url_override: str | None = None) -> str:
    if url_override:
        return normalize_base_url(url_override)
    scheme = "https" if backend.port == 443 else "http"
    host = (
        f"[{backend.host}]"
        if ":" in backend.host and not backend.host.startswith("[")
        else backend.host
    )
    return f"{scheme}://{host}:{backend.port}"


def realtime_base_url(backend: Backend | None = None, *, url_override: str | None = None) -> str:
    """Build the OpenAI-compatible Live WebSocket URL for a realtime backend."""
    if url_override:
        cleaned = normalize_base_url(url_override)
        if cleaned.startswith("https://"):
            cleaned = "wss://" + cleaned[len("https://") :]
        elif cleaned.startswith("http://"):
            cleaned = "ws://" + cleaned[len("http://") :]
        if cleaned.endswith("/v1/live/sessions") or cleaned.endswith("/v1/realtime"):
            return cleaned
        return f"{cleaned}/v1/live/sessions"
    if backend is None:
        return "wss://api.openai.com/v1/live/sessions"
    scheme = "wss" if backend.port == 443 else "ws"
    host = (
        f"[{backend.host}]"
        if ":" in backend.host and not backend.host.startswith("[")
        else backend.host
    )
    default_port = 443 if scheme == "wss" else 80
    authority = host if backend.port == default_port else f"{host}:{backend.port}"
    return f"{scheme}://{authority}/v1/live/sessions"


def _headers(
    backend: Backend | None = None,
    *,
    error_cls: type[OpenAISpeechError] = OpenAITTSError,
    api_key_override: str | None = None,
) -> dict[str, str]:
    from vauxr.plugins.speech.openai.auth import speech_auth_headers

    try:
        return speech_auth_headers(backend, api_key_override=api_key_override)
    except ValueError as err:
        raise error_cls(str(err)) from None


async def readiness(
    backend: Backend,
    *,
    url_override: str | None = None,
    api_key_override: str | None = None,
) -> str:
    """Bounded model lookup; no synthesis, no audio, no credential exposure."""
    origin = base_url(backend, url_override=url_override)
    encoded_model = urllib.parse.quote(backend.model, safe="")
    try:
        async with (
            asyncio.timeout(3),
            aiohttp.ClientSession(headers=_headers(backend, api_key_override=api_key_override)) as http,
        ):
            async with http.get(
                f"{origin}/v1/models/{encoded_model}",
                allow_redirects=False,
            ) as response:
                if response.status == 200:
                    return "ready"
                if response.status not in (404, 405):
                    return "unavailable"
            async with http.get(
                f"{origin}/v1/models",
                allow_redirects=False,
            ) as list_response:
                if list_response.status != 200:
                    return "unavailable"
                raw = await list_response.content.read(262145)
                if len(raw) > 262144:
                    return "unavailable"
                payload = json.loads(raw)
                rows = payload.get("data", []) if isinstance(payload, dict) else []
                if isinstance(rows, list) and any(
                    isinstance(row, dict) and row.get("id") == backend.model for row in rows
                ):
                    return "ready"
                return "unavailable"
    except (OSError, TimeoutError, aiohttp.ClientError, OpenAISpeechError, ValueError, json.JSONDecodeError):
        return "unavailable"


async def discover(
    backend: Backend,
    *,
    url_override: str | None = None,
    api_key_override: str | None = None,
) -> dict[str, object]:
    """Discover models and optional voice metadata from an OpenAI-compatible /v1/models endpoint."""
    if backend.kind == "realtime":
        return {
            "models": [],
            "voices": list(backend.voices),
            "source": "configured",
            "message": "No built-in voice discovery endpoint; configured voice IDs are retained. Enter model IDs manually.",
        }
    origin = base_url(backend, url_override=url_override)
    official = origin in ("https://api.openai.com:443", "https://api.openai.com")
    try:
        headers = _headers(backend, api_key_override=api_key_override)
    except OpenAISpeechError:
        if official:
            return {
                "models": [],
                "voices": list(backend.voices),
                "source": "configured",
                "message": "No built-in voice discovery endpoint; configured voice IDs are retained. Enter model IDs manually.",
            }
        raise ValueError("Discovery unavailable; retained configuration can be edited manually") from None
    try:
        async with (
            asyncio.timeout(3),
            aiohttp.ClientSession(headers=headers) as client,
            client.get(f"{origin}/v1/models", allow_redirects=False) as response,
        ):
            if response.status != 200:
                raise ValueError
            raw = await response.content.read(262145)
            if len(raw) > 262144:
                raise ValueError
            payload = json.loads(raw)
            rows = payload.get("data", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list):
                raise ValueError
            models: set[str] = set()
            voices: set[str] = set()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                row_kind = row.get("kind")
                if isinstance(row_kind, str) and row_kind != backend.kind:
                    continue
                model_id = row.get("id")
                if (
                    isinstance(model_id, str)
                    and 0 < len(model_id) <= 200
                    and not any(ord(c) < 32 for c in model_id)
                ):
                    models.add(model_id)
                if backend.kind == "tts":
                    raw_voices = row.get("voices", [])
                    if isinstance(raw_voices, list):
                        for voice in raw_voices:
                            if (
                                isinstance(voice, str)
                                and 0 < len(voice) <= 200
                                and not any(ord(c) < 32 for c in voice)
                            ):
                                voices.add(voice)
                    raw_aliases = row.get("voice_aliases", {})
                    if isinstance(raw_aliases, dict):
                        for alias in raw_aliases:
                            if (
                                isinstance(alias, str)
                                and 0 < len(alias) <= 200
                                and not any(ord(c) < 32 for c in alias)
                            ):
                                voices.add(alias)
            out: dict[str, object] = {
                "models": sorted(models)[:256],
                "voices": (sorted(voices)[:256] if voices else list(backend.voices))
                if backend.kind == "tts"
                else [],
                "source": "openai-models",
            }
            if backend.kind == "tts" and not voices:
                out["message"] = (
                    "Models discovered from /v1/models; no voice metadata reported so configured voice IDs are retained."
                )
            return out
    except (aiohttp.ClientError, OSError, TimeoutError, TypeError, ValueError, json.JSONDecodeError):
        if official:
            return {
                "models": [],
                "voices": list(backend.voices),
                "source": "configured",
                "message": "No built-in voice discovery endpoint; configured voice IDs are retained. Enter model IDs manually.",
            }
        raise ValueError("Discovery unavailable; retained configuration can be edited manually") from None


async def transcribe(
    chunks: Sequence[bytes],
    *,
    sample_rate: int = 16000,
    timeout: float = 30.0,
    backend: Backend,
    url_override: str | None = None,
    api_key_override: str | None = None,
    abort_event: asyncio.Event | None = None,
    on_waking: WakingNotifier | None = None,
    max_waking_attempts: int = MAX_GPU_WAKING_ATTEMPTS,
    max_waking_wait: float = MAX_GPU_WAKING_WAIT_S,
) -> str:
    """Submit in-memory WAV audio to ``POST /v1/audio/transcriptions`` and return transcript text."""
    wav_bytes = pcm_to_wav(chunks, sample_rate=sample_rate)
    if not wav_bytes:
        return ""
    headers = _headers(backend, error_cls=OpenAISTTError, api_key_override=api_key_override)
    effective_abort = abort_event or current_waking_abort()
    effective_notifier = on_waking or current_waking_notifier()
    client_timeout = aiohttp.ClientTimeout(
        total=timeout,
        sock_connect=min(10.0, timeout),
        sock_read=timeout,
    )
    endpoint = f"{base_url(backend, url_override=url_override)}/v1/audio/transcriptions"
    waking_attempts = 0
    waking_started: float | None = None

    async with aiohttp.ClientSession(headers=headers, timeout=client_timeout) as http:
        while True:
            if effective_abort is not None and effective_abort.is_set():
                return ""
            form = aiohttp.FormData()
            form.add_field("file", wav_bytes, filename="audio.wav", content_type="audio/wav")
            form.add_field("model", backend.model)
            form.add_field("response_format", "json")
            async with http.post(endpoint, data=form, allow_redirects=False) as response:
                if response.status == 503:
                    retry_after = await _extract_http_gpu_waking(response)
                    if retry_after is not None:
                        waking_attempts += 1
                        if waking_started is None:
                            waking_started = time.monotonic()
                        log.info(
                            "OpenAI STT voice engine waking; retrying in %.1fs (attempt %d/%d)",
                            retry_after,
                            waking_attempts,
                            max_waking_attempts,
                        )
                        await notify_waking(retry_after, effective_notifier)
                        elapsed = time.monotonic() - waking_started
                        if (
                            waking_attempts >= max_waking_attempts
                            or elapsed + retry_after > max_waking_wait
                        ):
                            raise VoiceEngineWakingError(retry_after=retry_after)
                        if not await sleep_or_abort(retry_after, effective_abort):
                            return ""
                        continue
                if response.status != 200:
                    raise OpenAISTTError(
                        f"OpenAI transcription request failed with status {response.status}",
                        status_code=response.status,
                    )
                raw = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    raw.extend(chunk)
                    if len(raw) > 262144:
                        raise OpenAISTTError("OpenAI transcription response exceeded size limit")
                try:
                    payload = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise OpenAISTTError("Malformed transcription response") from None
                if not isinstance(payload, dict):
                    raise OpenAISTTError("Malformed transcription response")
                text = payload.get("text", "")
                return text if isinstance(text, str) else ""


async def synthesize(
    text: str,
    *,
    selection: Selection,
    target_rate: int | None = None,
    abort_event: asyncio.Event | None = None,
    on_sample_rate: Callable[[int], None] | None = None,
    url_override: str | None = None,
    api_key_override: str | None = None,
    on_waking: WakingNotifier | None = None,
    max_waking_attempts: int = MAX_GPU_WAKING_ATTEMPTS,
    max_waking_wait: float = MAX_GPU_WAKING_WAIT_S,
) -> AsyncIterator[bytes]:
    from vauxr.speech.tts import _make_resampler

    backend = selection.tts
    body = {
        "model": backend.model,
        "voice": selection.voice_id,
        "input": text,
        "response_format": "pcm",
    }
    effective_abort = abort_event or current_waking_abort()
    effective_notifier = on_waking or current_waking_notifier()
    timeout = aiohttp.ClientTimeout(sock_connect=10, sock_read=30)
    endpoint = f"{base_url(backend, url_override=url_override)}/v1/audio/speech"
    waking_attempts = 0
    waking_started: float | None = None

    async with aiohttp.ClientSession(
        headers=_headers(backend, api_key_override=api_key_override),
        timeout=timeout,
    ) as http:
        while True:
            if effective_abort is not None and effective_abort.is_set():
                return
            async with http.post(endpoint, json=body, allow_redirects=False) as response:
                if response.status == 503:
                    retry_after = await _extract_http_gpu_waking(response)
                    if retry_after is not None:
                        waking_attempts += 1
                        if waking_started is None:
                            waking_started = time.monotonic()
                        log.info(
                            "OpenAI TTS voice engine waking; retrying in %.1fs (attempt %d/%d)",
                            retry_after,
                            waking_attempts,
                            max_waking_attempts,
                        )
                        await notify_waking(retry_after, effective_notifier)
                        elapsed = time.monotonic() - waking_started
                        if (
                            waking_attempts >= max_waking_attempts
                            or elapsed + retry_after > max_waking_wait
                        ):
                            raise VoiceEngineWakingError(retry_after=retry_after)
                        if not await sleep_or_abort(retry_after, effective_abort):
                            return
                        continue
                if response.status != 200:
                    raise OpenAITTSError(
                        f"OpenAI speech request failed with status {response.status}",
                        status_code=response.status,
                    )
                raw_rate = response.headers.get("X-Audio-Sample-Rate", "")
                try:
                    parsed_rate = int(raw_rate.strip())
                    source_rate = parsed_rate if 8000 <= parsed_rate <= 96000 else SOURCE_RATE
                except ValueError:
                    source_rate = SOURCE_RATE
                effective = target_rate if target_rate and target_rate != source_rate else source_rate
                resample = _make_resampler(source_rate, effective) if effective != source_rate else None
                fired = False
                carry = b""
                async for chunk in response.content.iter_chunked(4096):
                    if effective_abort is not None and effective_abort.is_set():
                        return
                    data = carry + chunk
                    if len(data) % 2:
                        data, carry = data[:-1], data[-1:]
                    else:
                        carry = b""
                    if not data:
                        continue
                    if not fired and on_sample_rate is not None:
                        on_sample_rate(effective)
                        fired = True
                    yield resample(data) if resample else data
                return
