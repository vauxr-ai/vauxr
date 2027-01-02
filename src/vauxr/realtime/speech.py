"""Pipecat adapters over the core speech STT/TTS dispatchers.

TTS intentionally buffers a complete segment before handing PCM to Pipecat.
This preserves existing behavior; it is not chunk-streaming latency validation.
"""

from __future__ import annotations

import asyncio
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

import json

from vauxr.realtime.turn import STTSegmentDoneFrame
from vauxr.speech.store import Selection, resolve
from vauxr.speech.stt import transcribe
from vauxr.speech.tts import synthesize
from vauxr.speech.waking import (
    VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE,
    VoiceEngineWakingError,
    bind_waking_context,
    ready_status_event,
    waking_status_event,
)

_PERMANENT_HTTP_STATUSES = frozenset({401, 403, 404})


def _speech_error_frame(stage: str, err: Exception) -> ErrorFrame:
    """Classify STT/TTS errors into structured Pipecat ErrorFrames for UI surfacing."""
    if isinstance(err, VoiceEngineWakingError):
        frame = ErrorFrame(VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE, fatal=True, exception=err)
        frame.metadata = {"code": "VOICE_ENGINE_WAKING_TIMEOUT", "fatal": True}
        return frame

    status_code = getattr(err, "status_code", None)
    if isinstance(status_code, int) and status_code in _PERMANENT_HTTP_STATUSES:
        if status_code in (401, 403):
            msg = f"Speech {stage} authentication failed (HTTP {status_code}). Check provider credentials."
            code = f"SPEECH_{stage}_AUTH_ERROR"
        else:
            msg = f"Speech {stage} model not found (HTTP 404). Check the selected {stage} model and provider."
            code = f"SPEECH_{stage}_NOT_FOUND"
        frame = ErrorFrame(msg, fatal=True, exception=err)
        frame.metadata = {"code": code, "fatal": True, "status_code": status_code}
        return frame

    if isinstance(status_code, int) and status_code >= 500:
        msg = f"Speech {stage} provider temporarily unavailable (HTTP {status_code}). Try speaking again."
    else:
        msg = f"Speech {stage} provider unavailable"
    frame = ErrorFrame(msg, fatal=False, exception=err)
    meta: dict[str, object] = {"code": f"SPEECH_{stage}_UNAVAILABLE", "fatal": False}
    if isinstance(status_code, int):
        meta["status_code"] = status_code
    frame.metadata = meta
    return frame


async def _send_device_status(device_id: str | None, payload: dict[str, object]) -> None:
    if not device_id:
        return
    from vauxr.devices import registry as device_registry

    entry = device_registry.get(device_id)
    ws = entry.ws if entry is not None else None
    if ws is None or getattr(ws, "closed", True):
        return
    try:
        await ws.send_str(json.dumps(payload, separators=(",", ":")))
    except (ConnectionResetError, RuntimeError):
        return

# Remote HTTP STT (e.g. GPU Whisper/Voxtral) routinely takes >1.0s after VAD stop.
_DEFAULT_TTFS_P99_LATENCY_S = 5.0


class SpeechSTTService(SegmentedSTTService):
    def __init__(
        self, *, selection: Callable[[], Selection] = resolve,
        device_id: str | None = None,
        admit_segment: Callable[[], Awaitable[bool]] | None = None,
        on_waking_change: Callable[[bool], None] | None = None,
        ttfs_p99_latency: float | None = _DEFAULT_TTFS_P99_LATENCY_S,
        **kwargs,
    ) -> None:
        super().__init__(
            settings=STTSettings(model=None, language=None),
            ttfs_p99_latency=ttfs_p99_latency,
            **kwargs,
        )
        self._selection = selection
        self._device_id = device_id
        self._admit_segment = admit_segment
        self._on_waking_change = on_waking_change
        self._segment_selection: Selection | None = None
        self._segment_id = 0
        self._queued_selections: deque[tuple[int, Selection]] = deque()

    @property
    def wants_wav_segments(self) -> bool:
        return False  # Speech STT dispatch expects raw PCM chunks, not WAV containers.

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
        emitted = False
        woke = False

        async def on_waking(retry_after: float) -> None:
            nonlocal woke
            if not woke and self._on_waking_change is not None:
                self._on_waking_change(True)
            woke = True
            await _send_device_status(self._device_id, waking_status_event(retry_after=retry_after))

        try:
            if len(audio) < int(0.4 * self.sample_rate * 2):
                return
            selected = queued[1] if queued else self._selection()
            with bind_waking_context(on_waking):
                text = await transcribe([audio], sample_rate=self.sample_rate, backend=selected.stt, device_id=self._device_id)
            if woke:
                if self._on_waking_change is not None:
                    self._on_waking_change(False)
                await _send_device_status(self._device_id, ready_status_event())
                woke = False
            if text.strip() and (queued is None or queued[0] == self._segment_id):
                emitted = True
                yield TranscriptionFrame(text.strip(), self._user_id, time_now_iso8601(), Language.EN)
        except Exception as err:  # noqa: BLE001
            emitted = True
            yield _speech_error_frame("STT", err)
        finally:
            if woke and self._on_waking_change is not None:
                self._on_waking_change(False)
            if not emitted:
                yield STTSegmentDoneFrame()


class SpeechTTSService(TTSService):
    def __init__(
        self,
        *,
        selection: Callable[[], Selection] = resolve,
        device_id: str | None = None,
        text_aggregation_mode: TextAggregationMode = TextAggregationMode.TOKEN,
        on_waking_change: Callable[[bool], None] | None = None,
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
        self._on_waking_change = on_waking_change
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

        woke = False

        async def on_waking(retry_after: float) -> None:
            nonlocal woke
            if not woke and self._on_waking_change is not None:
                self._on_waking_change(True)
            woke = True
            await _send_device_status(self._device_id, waking_status_event(retry_after=retry_after))

        async def _keep_audio_context_alive() -> None:
            interval = max(0.5, min(1.0, self._stop_frame_timeout_s / 3.0))
            while True:
                await asyncio.sleep(interval)
                queue = self._audio_contexts.get(context_id)
                if queue is not None:
                    await queue.put(TTSService._CONTEXT_KEEPALIVE)

        keepalive = asyncio.create_task(_keep_audio_context_alive())
        try:
            if selected is None:
                raise RuntimeError("Speech reply has no selection snapshot")
            with bind_waking_context(on_waking):
                parts = [part async for part in synthesize(text, device_id=self._device_id, selection=selected, on_sample_rate=on_rate)]
            if woke:
                if self._on_waking_change is not None:
                    self._on_waking_change(False)
                await _send_device_status(self._device_id, ready_status_event())
                woke = False

            async def pcm_stream() -> AsyncIterator[bytes]:
                for part in parts:
                    yield part

            async for frame in self._stream_audio_frames_from_iterator(
                pcm_stream(),
                in_sample_rate=rate,
                context_id=context_id,
            ):
                yield frame
        except Exception as err:  # noqa: BLE001
            yield _speech_error_frame("TTS", err)
        finally:
            keepalive.cancel()
            await asyncio.gather(keepalive, return_exceptions=True)
            if woke and self._on_waking_change is not None:
                self._on_waking_change(False)
