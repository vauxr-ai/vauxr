"""Non-blocking parallel speaker ID audio taps for WebRTC Pipeline and Live sessions."""

from __future__ import annotations

import asyncio
import logging
import math
import struct
from collections.abc import Awaitable, Callable
from typing import Any

from vauxr.users.tracker import MAX_TAP_DURATION_S, MIN_LATCH_DURATION_S, get_tracker

log = logging.getLogger("vauxr.realtime.speaker_tap")

SendControlFn = Callable[[dict[str, Any]], Awaitable[bool]]

# Simple int16 RMS energy threshold to avoid buffering pure silence in Live mode.
_LIVE_RMS_SPEECH_THRESHOLD = 250.0


def _pcm16_rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    # Sample every 4th int16 for speed (~0.01 ms per 20ms frame)
    step = 4
    count = 0
    acc = 0.0
    for idx in range(0, n * 2, 2 * step):
        val = struct.unpack_from("<h", pcm, idx)[0]
        acc += val * val
        count += 1
    return math.sqrt(acc / max(1, count))


class LiveSpeakerTap:
    """Tap ~1.5-3.0s of incoming user speech PCM in Live WebRTC mode in parallel."""

    def __init__(self, device_id: str, send_control: SendControlFn) -> None:
        self._device_id = device_id
        self._send_control = send_control
        self._buffer = bytearray()
        self._sample_rate = 16000
        self._identified_this_turn = False
        self._task: asyncio.Task[None] | None = None

    def reset_turn(self) -> None:
        self._buffer.clear()
        self._identified_this_turn = False

    def close(self) -> None:
        self._buffer.clear()
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    def feed_audio(self, pcm: bytes, sample_rate: int, num_channels: int = 1) -> None:
        if self._identified_this_turn or not pcm or sample_rate <= 0:
            return
        if num_channels != 1:
            return
        if _pcm16_rms(pcm) < _LIVE_RMS_SPEECH_THRESHOLD:
            return
        if sample_rate != self._sample_rate and self._buffer:
            self._buffer.clear()
        self._sample_rate = sample_rate
        max_bytes = int(MAX_TAP_DURATION_S * sample_rate) * 2
        remaining = max_bytes - len(self._buffer)
        if remaining > 0:
            self._buffer.extend(pcm[:remaining])
        duration_s = (len(self._buffer) // 2) / float(sample_rate)
        # Identify once we have >= 1.8s of voiced speech (comfortably >= 1.5s latch threshold)
        if duration_s >= max(MIN_LATCH_DURATION_S + 0.3, 1.8):
            self._launch_identify()

    def flush_turn(self) -> None:
        if not self._identified_this_turn and self._buffer:
            self._launch_identify()
        self._buffer.clear()
        self._identified_this_turn = False

    def _launch_identify(self) -> None:
        if self._identified_this_turn:
            return
        self._identified_this_turn = True
        pcm = bytes(self._buffer)
        sr = self._sample_rate
        self._buffer.clear()
        if self._task is not None and not self._task.done():
            return

        async def _run() -> None:
            try:
                result = await asyncio.to_thread(get_tracker().identify_pcm, self._device_id, pcm, sr)
                await self._send_control(result.control_event())
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                log.debug("Live speaker ID skipped for %s: %s", self._device_id, err)

        try:
            self._task = asyncio.create_task(_run())
        except RuntimeError:
            pass


def make_pipeline_speaker_tap(device_id: str, send_control: SendControlFn) -> Any:
    """Create a Pipecat FrameProcessor that taps VAD-bounded speech for parallel speaker ID."""
    from pipecat.frames.frames import (
        CancelFrame,
        EndFrame,
        Frame,
        InputAudioRawFrame,
        VADUserStartedSpeakingFrame,
        VADUserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class _PipelineSpeakerTap(FrameProcessor):
        def __init__(self) -> None:
            super().__init__()
            self._collecting = False
            self._buffer = bytearray()
            self._sample_rate = 16000
            self._task: asyncio.Task[None] | None = None

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, VADUserStartedSpeakingFrame):
                self._collecting = True
                self._buffer.clear()
            elif isinstance(frame, InputAudioRawFrame) and self._collecting:
                if frame.num_channels == 1 and frame.sample_rate > 0:
                    if frame.sample_rate != self._sample_rate and self._buffer:
                        self._buffer.clear()
                    self._sample_rate = frame.sample_rate
                    max_bytes = int(MAX_TAP_DURATION_S * frame.sample_rate) * 2
                    remaining = max_bytes - len(self._buffer)
                    if remaining > 0:
                        self._buffer.extend(frame.audio[:remaining])
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self._collecting = False
                if self._buffer:
                    pcm = bytes(self._buffer)
                    sr = self._sample_rate
                    self._buffer.clear()
                    self._launch_identify(pcm, sr)
            elif isinstance(frame, (CancelFrame, EndFrame)):
                self._collecting = False
                self._buffer.clear()
                if self._task is not None and not self._task.done():
                    self._task.cancel()
            await self.push_frame(frame, direction)

        def _launch_identify(self, pcm: bytes, sr: int) -> None:
            async def _run() -> None:
                try:
                    result = await asyncio.to_thread(get_tracker().identify_pcm, device_id, pcm, sr)
                    await send_control(result.control_event())
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001
                    log.debug("Pipeline speaker ID skipped for %s: %s", device_id, err)

            try:
                self._task = asyncio.create_task(_run())
            except RuntimeError:
                pass

    return _PipelineSpeakerTap()
