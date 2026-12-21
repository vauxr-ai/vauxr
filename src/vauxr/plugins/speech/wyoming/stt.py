"""Wyoming TCP STT wire client."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from vauxr.plugins.speech.wyoming.protocol import (
    WyomingError,
    WyomingEvent,
    encode_event,
    parse_wyoming_events,
)
from vauxr.speech.models import Backend

log = logging.getLogger("vauxr.wyoming.stt")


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
