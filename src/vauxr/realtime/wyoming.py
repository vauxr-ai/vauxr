"""Pipecat adapters over the shared Wyoming clients.

TTS intentionally buffers a complete segment before handing PCM to Pipecat.
This preserves existing behavior; it is not chunk-streaming latency validation.
"""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable

from pipecat.frames.frames import (
    ErrorFrame, Frame, InterruptionFrame, TranscriptionFrame,
    VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.settings import STTSettings, TTSSettings
from pipecat.services.stt_service import SegmentedSTTService
from pipecat.services.tts_service import TextAggregationMode, TTSService
from pipecat.transcriptions.language import Language
from pipecat.utils.time import time_now_iso8601

from vauxr.speech.store import Selection, resolve
from vauxr.speech.wyoming_stt import transcribe
from vauxr.speech.wyoming_tts import synthesize


class WyomingSTTService(SegmentedSTTService):
    def __init__(
        self, *, selection: Callable[[], Selection] = resolve,
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(settings=STTSettings(model=None, language=None), **kwargs)
        self._selection = selection
        self._device_id = device_id
        self._admit_segment = admit_segment
        self._segment_selection: Selection | None = None
        self._segment_id = 0
        self._queued_selections: deque[tuple[int, Selection]] = deque()

    @property
    def wants_wav_segments(self) -> bool:
        return False  # Wyoming audio-chunk payloads are raw PCM, not WAV containers.

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if self._admit_segment is not None and direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, VADUserStartedSpeakingFrame):
                if not await self._admit_segment():
                    self._segment_selection = None
                    return
                self._segment_id += 1
                self._segment_selection = self._selection()
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                selected, self._segment_selection = self._segment_selection, None
                if selected is None:
                    self._audio_buffer.clear()
                    return
                # Pipecat 1.9 queues one segment on a usable VAD stop. Bind
                # its provider before dispatch, not when the worker wakes up.
                if self.is_usable:
                    self._queued_selections.append((self._segment_id, selected))
        await super().process_frame(frame, direction)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        queued = self._queued_selections.popleft() if self._queued_selections else None
        if len(audio) < int(0.4 * self.sample_rate * 2):
            return
        try:
            selected = queued[1] if queued else self._selection()
            text = await transcribe([audio], sample_rate=self.sample_rate, backend=selected.stt, device_id=self._device_id)
            if text.strip() and (queued is None or queued[0] == self._segment_id):
                yield TranscriptionFrame(text.strip(), self._user_id, time_now_iso8601(), Language.EN)
        except Exception:  # noqa: BLE001
            yield ErrorFrame("Speech STT provider unavailable")


class WyomingTTSService(TTSService):
    def __init__(
        self,
        *,
        selection: Callable[[], Selection] = resolve,
        device_id: str | None = None,
        text_aggregation_mode: TextAggregationMode = TextAggregationMode.TOKEN,
        **kwargs,
    ) -> None:
        super().__init__(
            settings=TTSSettings(model=None, voice=None, language=None),
            text_aggregation_mode=text_aggregation_mode,
            push_start_frame=True,
            push_stop_frames=True,
            **kwargs,
        )
        self._selection = selection
        self._device_id = device_id
        self._selections: dict[str, Selection] = {}

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, InterruptionFrame):
            self._selections.clear()
        await super().process_frame(frame, direction)

    async def on_turn_context_created(self, context_id: str) -> None:
        # Pipecat may still be draining an earlier context when another reply
        # starts. Bind by context ID rather than a mutable "current reply" slot.
        self._selections[context_id] = self._selection()

    async def on_turn_context_completed(self) -> None:
        context_id = self._turn_context_id
        await super().on_turn_context_completed()
        if context_id is not None:
            self._selections.pop(context_id, None)

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        selected = self._selections.get(context_id)
        rate = 22050

        def on_rate(value: int) -> None:
            nonlocal rate
            rate = value

        try:
            if selected is None:
                raise RuntimeError("Speech reply has no selection snapshot")
            parts = [part async for part in synthesize(text, device_id=self._device_id, selection=selected, on_sample_rate=on_rate)]

            async def pcm_stream() -> AsyncIterator[bytes]:
                for part in parts:
                    yield part

            async for frame in self._stream_audio_frames_from_iterator(
                pcm_stream(),
                in_sample_rate=rate,
                context_id=context_id,
            ):
                yield frame
        except Exception:  # noqa: BLE001
            yield ErrorFrame("Speech TTS provider unavailable")
