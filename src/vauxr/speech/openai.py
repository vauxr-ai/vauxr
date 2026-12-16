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
import struct
import urllib.parse
from collections.abc import AsyncIterator, Callable

import aiohttp

from vauxr.speech.models import Backend, Selection

log = logging.getLogger("vauxr.openai_tts")

ADAPTER = "openai"
MODEL = "gpt-4o-mini-tts"
SOURCE_RATE = 24000
# Shared realtime voices first so the Pipeline default matches GPT-Live.
VOICES = ("marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "fable",
          "nova", "onyx", "sage", "shimmer", "verse")


class OpenAISpeechError(Exception):
    """Provider rejected or aborted a speech request; message never includes the body."""


class OpenAITTSError(OpenAISpeechError):
    """Provider rejected or aborted synthesis; message never includes the body."""


class OpenAISTTError(OpenAISpeechError):
    """Provider rejected or failed transcription; message never includes the body."""


def base_url(backend: Backend) -> str:
    scheme = "https" if backend.port == 443 else "http"
    host = (
        f"[{backend.host}]"
        if ":" in backend.host and not backend.host.startswith("[")
        else backend.host
    )
    return f"{scheme}://{host}:{backend.port}"


def _headers(
    backend: Backend | None = None,
    *,
    error_cls: type[OpenAISpeechError] = OpenAITTSError,
) -> dict[str, str]:
    from vauxr.settings.providers import speech_auth_headers

    try:
        return speech_auth_headers(backend)
    except ValueError as err:
        raise error_cls(str(err)) from None


def pcm_to_wav(chunks: list[bytes], sample_rate: int = 16000) -> bytes:
    """Wrap mono signed 16-bit little-endian PCM chunks in a RIFF WAV header in RAM."""
    pcm = b"".join(chunks)
    if len(pcm) % 2:
        pcm = pcm[:-1]
    if not pcm:
        return b""
    channels = 1
    bits_per_sample = 16
    byte_rate = sample_rate * channels * (bits_per_sample // 8)
    block_align = channels * (bits_per_sample // 8)
    data_size = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    return header + pcm


async def readiness(backend: Backend) -> str:
    """Bounded model lookup; no synthesis, no audio, no credential exposure."""
    encoded_model = urllib.parse.quote(backend.model, safe="")
    try:
        async with (
            asyncio.timeout(2),
            aiohttp.ClientSession(headers=_headers(backend)) as http,
            http.get(
                f"{base_url(backend)}/v1/models/{encoded_model}",
                allow_redirects=False,
            ) as response,
        ):
            return "ready" if response.status == 200 else "unavailable"
    except (OSError, TimeoutError, aiohttp.ClientError, OpenAISpeechError):
        return "unavailable"


async def transcribe(
    chunks: list[bytes],
    *,
    sample_rate: int = 16000,
    timeout: float = 30.0,
    backend: Backend,
) -> str:
    """Submit in-memory WAV audio to ``POST /v1/audio/transcriptions`` and return transcript text."""
    wav_bytes = pcm_to_wav(chunks, sample_rate=sample_rate)
    if not wav_bytes:
        return ""
    headers = _headers(backend, error_cls=OpenAISTTError)
    form = aiohttp.FormData()
    form.add_field("file", wav_bytes, filename="audio.wav", content_type="audio/wav")
    form.add_field("model", backend.model)
    form.add_field("response_format", "json")
    client_timeout = aiohttp.ClientTimeout(
        total=timeout,
        sock_connect=min(10.0, timeout),
        sock_read=timeout,
    )
    async with (
        aiohttp.ClientSession(headers=headers, timeout=client_timeout) as http,
        http.post(
            f"{base_url(backend)}/v1/audio/transcriptions",
            data=form,
            allow_redirects=False,
        ) as response,
    ):
        if response.status != 200:
            raise OpenAISTTError(
                f"OpenAI transcription request failed with status {response.status}"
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
) -> AsyncIterator[bytes]:
    from vauxr.speech.wyoming_tts import _make_resampler

    backend = selection.tts
    body = {"model": backend.model, "voice": selection.voice_id, "input": text,
            "response_format": "pcm"}
    timeout = aiohttp.ClientTimeout(sock_connect=10, sock_read=30)
    async with (
        aiohttp.ClientSession(headers=_headers(backend), timeout=timeout) as http,
        http.post(
            f"{base_url(backend)}/v1/audio/speech",
            json=body,
            allow_redirects=False,
        ) as response,
    ):
        if response.status != 200:
            raise OpenAITTSError(f"OpenAI speech request failed with status {response.status}")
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
            if abort_event is not None and abort_event.is_set():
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
