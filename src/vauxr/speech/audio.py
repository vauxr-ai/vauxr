"""Core audio utilities shared across speech pipelines and plugins."""

from __future__ import annotations

import struct
from collections.abc import Sequence


def pcm_to_wav(chunks: Sequence[bytes], sample_rate: int = 16000) -> bytes:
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


__all__ = ["pcm_to_wav"]
