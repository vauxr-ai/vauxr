"""Non-blocking parallel human identification audio taps for WebRTC Pipeline and Live sessions.

Buffers *contiguous* PCM once speech begins (only trimming leading silence before
the first speech frame — never dropping quiet syllables mid-speech). Runs an early
identification pass at ~1.0s of buffered speech plus refinement passes at ~2.5s and
~5.0s (or turn end) so the Voice Assistant human indicator updates in ~1 second
while longer utterances benefit from a richer multi-second embedding.
"""

from __future__ import annotations

import asyncio
import logging
import math
import struct
from collections.abc import Awaitable, Callable
from typing import Any

from vauxr.humans.identifier import (
    MAX_TAP_DURATION_S,
    MIN_LATCH_DURATION_S,
    IdentificationResult,
    get_human_identifier,
)

log = logging.getLogger("vauxr.realtime.human_identifier_tap")

SendControlFn = Callable[[dict[str, Any]], Awaitable[bool]]
OnResultFn = Callable[[IdentificationResult], Awaitable[Any]]

# Threshold used ONLY to detect onset of speech (trim leading silence).
# Once speech starts, all subsequent frames are buffered contiguously.
_SPEECH_START_RMS = 200.0
EARLY_PASS_DURATION_S = MIN_LATCH_DURATION_S  # 1.0s
REFINEMENT_PASS_DURATION_S = 2.5
EXTENDED_PASS_DURATION_S = 5.0
PASS_DURATIONS_S = (
    EARLY_PASS_DURATION_S,
    REFINEMENT_PASS_DURATION_S,
    EXTENDED_PASS_DURATION_S,
)


def _pcm16_rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    step = 4
    count = 0
    acc = 0.0
    for idx in range(0, n * 2, 2 * step):
        val = struct.unpack_from("<h", pcm, idx)[0]
        acc += val * val
        count += 1
    return math.sqrt(acc / max(1, count))


class _ContiguousSpeechTap:
    """Shared contiguous-PCM buffer + early (~1.0s), refinement (~2.5s), and extended (~5.0s / end) passes."""

    def __init__(
        self,
        device_id: str,
        send_control: SendControlFn,
        *,
        trim_leading_silence: bool,
        on_result: OnResultFn | None = None,
    ) -> None:
        self._device_id = device_id
        self._send_control = send_control
        self._trim_leading_silence = trim_leading_silence
        self._on_result = on_result
        self._speech_started = not trim_leading_silence
        self._buffer = bytearray()
        self._sample_rate = 16000
        self._next_pass_idx = 0
        self._last_evaluated_bytes = 0
        self._task: asyncio.Task[None] | None = None

    def reset_turn(self) -> None:
        self._speech_started = not self._trim_leading_silence
        self._buffer.clear()
        self._next_pass_idx = 0
        self._last_evaluated_bytes = 0

    def close(self) -> None:
        self._buffer.clear()
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    def feed_audio(self, pcm: bytes, sample_rate: int, num_channels: int = 1) -> None:
        if self._next_pass_idx >= len(PASS_DURATIONS_S) or not pcm or sample_rate <= 0 or num_channels != 1:
            return
        if not self._speech_started:
            if _pcm16_rms(pcm) < _SPEECH_START_RMS:
                return
            self._speech_started = True

        if sample_rate != self._sample_rate and self._buffer:
            self._buffer.clear()
            self._next_pass_idx = 0
            self._last_evaluated_bytes = 0
        self._sample_rate = sample_rate

        max_bytes = int(MAX_TAP_DURATION_S * sample_rate) * 2
        remaining = max_bytes - len(self._buffer)
        if remaining > 0:
            self._buffer.extend(pcm[:remaining])

        duration_s = (len(self._buffer) // 2) / float(sample_rate)
        triggered = False
        while self._next_pass_idx < len(PASS_DURATIONS_S) and duration_s >= PASS_DURATIONS_S[self._next_pass_idx]:
            self._next_pass_idx += 1
            triggered = True
        if triggered:
            self._schedule_identify(bytes(self._buffer), sample_rate)

    def flush_turn(self) -> None:
        if self._next_pass_idx < len(PASS_DURATIONS_S) and len(self._buffer) > self._last_evaluated_bytes:
            self._next_pass_idx = len(PASS_DURATIONS_S)
            self._schedule_identify(bytes(self._buffer), self._sample_rate)
        self.reset_turn()

    def _schedule_identify(self, pcm: bytes, sample_rate: int) -> None:
        if not pcm:
            return
        self._last_evaluated_bytes = len(pcm)
        prev_task = self._task

        async def _run() -> None:
            if prev_task is not None and not prev_task.done():
                try:
                    await prev_task
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    pass
            try:
                from vauxr.humans import store as human_store

                identifier = get_human_identifier()
                prior = identifier.get_state(self._device_id)
                if not human_store.has_enrolled_humans() and prior.human is None and not prior.active_humans:
                    return
                result = await asyncio.to_thread(
                    identifier.identify_pcm, self._device_id, pcm, sample_rate
                )
                await self._send_control(result.control_event())
                if self._on_result is not None:
                    await self._on_result(result)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                log.debug("Human ID skipped for %s: %s", self._device_id, err)

        try:
            self._task = asyncio.create_task(_run())
        except RuntimeError:
            pass


class LiveHumanIdentifierTap(_ContiguousSpeechTap):
    """Tap contiguous user speech PCM in Live WebRTC mode in parallel."""

    def __init__(
        self,
        device_id: str,
        send_control: SendControlFn,
        *,
        on_result: OnResultFn | None = None,
    ) -> None:
        super().__init__(
            device_id,
            send_control,
            trim_leading_silence=True,
            on_result=on_result,
        )


def make_pipeline_human_identifier_tap(device_id: str, send_control: SendControlFn) -> Any:
    """Create a Pipecat FrameProcessor that taps contiguous VAD speech with early ~1.0s + refinement passes."""
    from pipecat.frames.frames import (
        CancelFrame,
        EndFrame,
        Frame,
        InputAudioRawFrame,
        VADUserStartedSpeakingFrame,
        VADUserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class _PipelineHumanIdentifierTap(FrameProcessor):
        def __init__(self) -> None:
            super().__init__()
            self._collecting = False
            self._tap = _ContiguousSpeechTap(device_id, send_control, trim_leading_silence=False)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, VADUserStartedSpeakingFrame):
                self._collecting = True
                self._tap.reset_turn()
            elif isinstance(frame, InputAudioRawFrame) and self._collecting:
                self._tap.feed_audio(frame.audio, frame.sample_rate, frame.num_channels)
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self._collecting = False
                self._tap.flush_turn()
            elif isinstance(frame, (CancelFrame, EndFrame)):
                self._collecting = False
                self._tap.close()
            await self.push_frame(frame, direction)

    return _PipelineHumanIdentifierTap()
