"""Provider-agnostic core TTS dispatcher and shared PCM resampler.

Routes synthesis requests through PluginHost / TTSAdapter implementations
without coupling core speech to any specific wire protocol.
"""

from __future__ import annotations

import asyncio
import math
import struct
from collections.abc import AsyncIterator, Callable

from vauxr.speech.store import Selection, resolve


def _make_biquad_lpf(cutoff_hz: float, sample_rate: float, q: float) -> Callable[[float], float]:
    w0 = 2 * math.pi * cutoff_hz / sample_rate
    sin_w0 = math.sin(w0)
    cos_w0 = math.cos(w0)
    alpha = sin_w0 / (2 * q)
    a0 = 1 + alpha
    b0 = ((1 - cos_w0) / 2) / a0
    b1 = (1 - cos_w0) / a0
    b2 = b0
    a1 = (-2 * cos_w0) / a0
    a2 = (1 - alpha) / a0

    state = {"x1": 0.0, "x2": 0.0, "y1": 0.0, "y2": 0.0}

    def step(x0_: float) -> float:
        y0 = b0 * x0_ + b1 * state["x1"] + b2 * state["x2"] - a1 * state["y1"] - a2 * state["y2"]
        state["x2"] = state["x1"]
        state["x1"] = x0_
        state["y2"] = state["y1"]
        state["y1"] = y0
        return y0

    return step


def _make_resampler(from_rate: int, to_rate: int) -> Callable[[bytes], bytes]:
    """Stateful resampler: 4th-order Butterworth LPF + linear interpolation.

    Cutoff must be below BOTH rates' Nyquist limits to avoid aliasing.
    """
    cutoff = min(from_rate, to_rate) / 2 * 0.9
    lpf1 = _make_biquad_lpf(cutoff, from_rate, 0.54119610)
    lpf2 = _make_biquad_lpf(cutoff, from_rate, 1.3065630)

    def resample(buf: bytes) -> bytes:
        src_samples = len(buf) // 2
        if src_samples == 0:
            return b""

        # Apply cascaded biquads in float.
        samples = struct.unpack_from(f"<{src_samples}h", buf)
        filtered = [lpf2(lpf1(s)) for s in samples]

        dst_samples = round(src_samples * to_rate / from_rate)
        out = bytearray(dst_samples * 2)
        for i in range(dst_samples):
            pos = i * from_rate / to_rate
            idx = int(pos)
            frac = pos - idx
            s0 = filtered[idx] if idx < src_samples else 0.0
            s1 = filtered[idx + 1] if idx + 1 < src_samples else s0
            val = round(s0 * (1 - frac) + s1 * frac)
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            struct.pack_into("<h", out, i * 2, val)
        return bytes(out)

    return resample


async def synthesize(
    text: str,
    *,
    selection: Selection | None = None,
    device_id: str | None = None,
    target_rate: int | None = None,
    abort_event: asyncio.Event | None = None,
    on_sample_rate: Callable[[int], None] | None = None,
) -> AsyncIterator[bytes]:
    """Stream synthesized PCM from the selected TTS plugin adapter.

    `abort_event` mirrors the AbortSignal used by the Node port — the
    generator stops mid-stream when it fires.
    """
    from vauxr.devices.metrics import record
    from vauxr.speech.catalog import resolve_adapter

    selection = selection or resolve()
    resolved = resolve_adapter("tts", selection.tts.adapter)
    if resolved is None:
        raise RuntimeError(f"TTS plugin for adapter {selection.tts.adapter!r} is disabled or unavailable")
    adapter = resolved[1]
    backend_fn = getattr(adapter, "synthesize_backend", None)
    if callable(backend_fn):
        async for chunk in backend_fn(
            text,
            selection=selection,
            target_rate=target_rate,
            abort_event=abort_event,
            on_sample_rate=on_sample_rate,
            device_id=device_id,
        ):
            yield chunk
        return
    had_audio = False
    async for chunk in adapter.synthesize(
        text,
        voice_id=selection.voice_id,
        target_rate=target_rate,
        abort_event=abort_event,
        on_sample_rate=on_sample_rate,
        device_id=device_id,
    ):
        had_audio = had_audio or bool(chunk)
        yield chunk
    if had_audio and not (abort_event and abort_event.is_set()):
        record(device_id, "tts_syntheses")
