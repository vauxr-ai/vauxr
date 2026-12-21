"""Wyoming TCP STT and TTS wire clients."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence

from vauxr.plugins.speech.wyoming_protocol import (
    WyomingError,
    WyomingEvent,
    encode_event,
    parse_wyoming_events,
)
from vauxr.speech.models import Backend, Selection
from vauxr.speech.tts import _make_resampler

log = logging.getLogger("vauxr.wyoming_client")


class _Aborted(Exception):
    """Internal signal used to bail out of synthesize_wyoming() on abort."""


def synthesis_event(text: str, selection: Selection) -> WyomingEvent:
    return WyomingEvent("synthesize", {"text": text, "voice": {"name": selection.voice_id}})


async def transcribe_wyoming(
    chunks: Sequence[bytes],
    sample_rate: int = 16000,
    timeout: float = 30.0,
    *,
    backend: Backend,
    device_id: str | None = None,
) -> str:
    """Send audio chunks to a Wyoming TCP STT service, return the first transcript text."""
    host, port = backend.host, backend.port

    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)

    try:
        writer.write(
            encode_event(
                WyomingEvent(
                    type="audio-start",
                    data={"rate": sample_rate, "width": 2, "channels": 1},
                )
            )
        )
        for chunk in chunks:
            writer.write(
                encode_event(
                    WyomingEvent(
                        type="audio-chunk",
                        data={"rate": sample_rate, "width": 2, "channels": 1},
                        payload=chunk,
                    )
                )
            )
        writer.write(encode_event(WyomingEvent(type="audio-stop", data={})))
        await writer.drain()

        async def _read_transcript() -> str:
            buf = b""
            while True:
                data = await reader.read(8192)
                if not data:
                    raise WyomingError("STT connection closed before transcript")
                buf += data
                events, buf = parse_wyoming_events(buf)
                for ev in events:
                    if ev.type == "error":
                        raise WyomingError("STT provider returned a Wyoming error")
                    if ev.type == "transcript":
                        text = ev.data.get("text", "")
                        return text if isinstance(text, str) else ""

        text = await asyncio.wait_for(_read_transcript(), timeout=timeout)
        if text.strip():
            from vauxr.devices.metrics import record

            record(device_id, "stt_transcriptions")
        return text
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionResetError, BrokenPipeError):
            pass


async def synthesize_wyoming(
    text: str,
    *,
    selection: Selection,
    device_id: str | None = None,
    target_rate: int | None = None,
    abort_event: asyncio.Event | None = None,
    on_sample_rate: Callable[[int], None] | None = None,
) -> AsyncIterator[bytes]:
    """Stream synthesized PCM from a Wyoming TCP TTS service."""
    from vauxr.devices.metrics import record

    had_audio = False
    host, port = selection.tts.host, selection.tts.port

    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=30)

    try:
        writer.write(encode_event(synthesis_event(text, selection)))
        await writer.drain()

        buf = b""
        source_rate = 0
        resample: Callable[[bytes], bytes] | None = None
        sample_rate_fired = False

        while True:
            if abort_event is not None and abort_event.is_set():
                raise _Aborted()

            data = await asyncio.wait_for(reader.read(8192), timeout=30)
            if not data:
                raise WyomingError("TTS connection closed before audio-stop")
            buf += data
            events, buf = parse_wyoming_events(buf)

            stop = False
            for ev in events:
                if ev.type == "error":
                    raise WyomingError("TTS provider returned a Wyoming error")
                if ev.type == "audio-start" and isinstance(ev.data.get("rate"), (int, float)):
                    source_rate = int(ev.data["rate"])
                elif ev.type == "audio-chunk":
                    if source_rate == 0 and isinstance(ev.data.get("rate"), (int, float)):
                        source_rate = int(ev.data["rate"])
                    if ev.payload:
                        had_audio = True
                        # Fire on_sample_rate once, on first chunk we can ship.
                        if not sample_rate_fired and on_sample_rate is not None and source_rate:
                            effective = target_rate if (target_rate and target_rate != source_rate) else source_rate
                            on_sample_rate(effective)
                            sample_rate_fired = True
                        if target_rate and source_rate and source_rate != target_rate:
                            if resample is None:
                                resample = _make_resampler(source_rate, target_rate)
                            yield resample(ev.payload)
                        else:
                            yield ev.payload
                elif ev.type == "audio-stop":
                    stop = True

            if stop:
                if had_audio and not (abort_event and abort_event.is_set()):
                    record(device_id, "tts_syntheses")
                break
    except _Aborted:
        return
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionResetError, BrokenPipeError):
            pass
