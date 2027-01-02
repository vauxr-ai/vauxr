"""Pipecat LLM service that routes through vauxr's agent plugin.

Instead of calling a cloud LLM, this service hands the user's transcript to the
active agent (via `AgentServer.send_transcript`) and streams the agent's
`agent.response.*` deltas back into the pipeline as `LLMTextFrame`s for TTS.

This is what makes the realtime/WebRTC path share the *same* agent, sessions,
and `follow_up` semantics as the turn-based WS pipeline (`pipeline._route_via_agent`).
The `[[follow_up]]` tag is stripped from spoken text; the resolved follow_up
boolean is reported via `on_turn_complete` so the session can decide whether to
stay in realtime mode or return the device to silent wake-waiting.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger
from pipecat.frames.frames import (
    CancelFrame,
    DataFrame,
    EndFrame,
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings

from vauxr.agents.reply_origin import Current, ReplyOrigin, bind_reply_origin
from vauxr.agents.server import AgentServer
from vauxr.devices.settings import get_segmentation
from vauxr.idle_segmenter import IdleSegmenter
from vauxr.pipeline import (
    _follow_up_mode_for,
    resolve_follow_up,
    strip_follow_up_tag_inline,
)

# Anti-hang backstop for awaiting the agent reply. This is NOT a latency
# budget — a slow local model (tens of seconds, even minutes) is fine and must
# not be cut off. Matches the device's 5-min response backstop; it only fires if
# the agent/OpenClaw goes fully silent so the turn can't hang forever.
_RESPONSE_TIMEOUT_S = 300.0

# Callback: (follow_up, reply_text) -> awaitable | None, fired after each turn.
TurnCompleteCb = Callable[[bool, str], Any]
# Callback: () -> awaitable | None, fired when a promoted turn is skipped (empty
# transcript, VAD re-finalize, duplicate). No bot speech results, so it is NOT a
# turn_complete — but the session still needs to know so it can drop its
# transcript-relay gate (otherwise the gate stays stale-open, see _emit_empty_response).
TurnSkippedCb = Callable[[], Any]


def _latest_user_text(context: Any) -> str:
    """Pull the most recent user-role text out of an LLMContext."""
    try:
        messages = context.get_messages()
    except Exception:  # noqa: BLE001
        return ""
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [p.get("text", "") for p in content if isinstance(p, dict)]
            return " ".join(t for t in parts if t).strip()
    return ""


def _count_user_messages(context: Any) -> int:
    """Number of user-role messages in the context.

    A genuinely new utterance appends a new user message; a VAD silence-fallback
    re-finalize of the same turn does not. Counting (rather than comparing text)
    lets us skip the re-finalize without dropping a legitimately repeated phrase.
    """
    try:
        messages = context.get_messages()
    except Exception:  # noqa: BLE001
        return 0
    return sum(1 for m in messages if m.get("role") == "user")


@dataclass
class PipelineResultFrame(DataFrame):
    """A backend result for native TTS, not another user/LLM turn."""

    text: str
    is_current: Current
    finish: Callable[[bool], Awaitable[None]]


class OutputDrainTap(FrameProcessor):
    """Observe ends after TTS serialization and the transport's audio queue.

    Pipecat 1.9 preserves the original LLM end frame through both queues.
    An interrupted turn retains authority until replacement output drains or the peer closes.
    """

    def __init__(self, consumed: Callable[[], Awaitable[bool]], **kwargs) -> None:
        super().__init__(**kwargs)
        self._consumed = consumed

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM and isinstance(frame, LLMFullResponseEndFrame):
            drained = frame.metadata.pop("vauxr_output_drained", None)
            if drained is not None and await self._consumed():
                await drained()
        await self.push_frame(frame, direction)


class AgentLLMService(LLMService):
    """Route LLM turns through the active vauxr agent plugin."""

    def __init__(
        self,
        *,
        device_id: str,
        agent_server: AgentServer,
        on_turn_complete: TurnCompleteCb | None = None,
        turn_complete_factory: Callable[[], TurnCompleteCb | Awaitable[TurnCompleteCb | None]] | None = None,
        on_turn_skipped: TurnSkippedCb | None = None,
        reply_origin: Callable[[], ReplyOrigin] | None = None,
        is_closing: Callable[[], bool] | None = None,
        **kwargs,
    ) -> None:
        # The agent owns model/prompt/sampling configuration. None means
        # unsupported here; NOT_GIVEN is only valid in sparse settings updates.
        super().__init__(
            settings=LLMSettings(
                model=None,
                system_instruction=None,
                temperature=None,
                max_tokens=None,
                top_p=None,
                top_k=None,
                frequency_penalty=None,
                presence_penalty=None,
                seed=None,
                filter_incomplete_user_turns=None,
                user_turn_completion_config=None,
            ),
            **kwargs,
        )
        self._device_id = device_id
        self._agent_server = agent_server
        self._on_turn_complete = on_turn_complete
        self._turn_complete_factory = turn_complete_factory
        self._on_turn_skipped = on_turn_skipped
        self._reply_origin = reply_origin
        self._is_closing = is_closing
        self._closing = False
        # User-message count at the last turn we routed. VADStopUserTurnStopStrategy
        # can finalize a turn on its silence fallback without a new transcript; in
        # that case the count is unchanged and we skip re-sending the prior
        # utterance — while still allowing a legitimately repeated phrase (e.g.
        # "yes" twice), which appends a new user message and bumps the count.
        self._last_user_msg_count = 0

    def _is_tearing_down(self) -> bool:
        return self._closing or (self._is_closing is not None and self._is_closing())

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, (CancelFrame, EndFrame)):
            self._closing = True
            await self.push_frame(frame, direction)
        elif isinstance(frame, LLMContextFrame):
            if self._is_tearing_down():
                logger.info("AgentLLM: dropping flushed LLMContextFrame during teardown")
                return
            await self._run_turn(frame.context)
        elif isinstance(frame, PipelineResultFrame):
            if not frame.is_current():
                await frame.finish(False)
                return
            await self.push_frame(LLMFullResponseStartFrame())
            await self.push_frame(LLMTextFrame(frame.text))
            end = LLMFullResponseEndFrame()
            end.metadata["vauxr_output_drained"] = lambda: frame.finish(True)
            await self.push_frame(end)
        else:
            await self.push_frame(frame, direction)

    async def _run_turn(self, context: Any) -> None:
        if self._is_tearing_down():
            logger.info("AgentLLM: dropping user turn during teardown")
            return
        text = _latest_user_text(context)
        if not text:
            # Empty transcript (VAD blip, dropped STT, noise). Skip the turn but
            # stay in the realtime session — ending here on follow_up=false would
            # kick the user out of multi-turn listening on a spurious trigger.
            logger.warning("AgentLLM: empty user text — skipping turn, staying in session")
            await self._emit_empty_response()
            return

        user_count = _count_user_messages(context)
        if user_count <= self._last_user_msg_count:
            # No new user message since the last turn (VAD silence fallback re-
            # finalizing the same turn); the context still holds the prior
            # utterance. Skip rather than re-send. A real repeat of the same
            # phrase appends a new user message, so user_count would advance.
            logger.warning("AgentLLM: no new user message since last turn — skipping")
            await self._emit_empty_response()
            return
        self._last_user_msg_count = user_count

        await self.push_frame(LLMFullResponseStartFrame())
        await self.start_processing_metrics()

        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

        def on_delta(_run_id: str, delta: str) -> None:
            queue.put_nowait(("delta", delta))

        def on_end(_run_id: str) -> None:
            queue.put_nowait(("end", ""))

        def on_error(_run_id: str, message: str) -> None:
            queue.put_nowait(("error", message))

        on_turn_complete = (
            self._turn_complete_factory() if self._turn_complete_factory else self._on_turn_complete
        )
        if asyncio.iscoroutine(on_turn_complete):
            on_turn_complete = await on_turn_complete
            if on_turn_complete is None:
                await self.stop_processing_metrics()
                await self.push_frame(LLMFullResponseEndFrame())
                return  # The owning media session was retired before routing.

        listener = {"on_delta": on_delta, "on_end": on_end, "on_error": on_error}
        self._agent_server.add_response_listener(self._device_id, listener)

        # Two mutually exclusive segmentation strategies, chosen per device:
        #
        # - sentence: pass tokens straight through and let pipecat's TTS sentence
        #   aggregator (SENTENCE mode, set in realtime_session) cut on sentence
        #   boundaries downstream. Takes precedence over idle when both are set.
        # - idle (default): TTS runs in TOKEN mode, so we own segmentation here.
        #   IdleSegmenter flushes on a pause (idle on) or holds the whole reply
        #   until end (idle off). Its sync callbacks feed a queue that a pump task
        #   turns into LLMTextFrames in order, so an idle flush fired mid-pause is
        #   spoken right away.
        #
        # They can't be combined: a downstream sentence aggregator would just
        # re-buffer idle's partial flushes until punctuation, erasing them.
        seg = get_segmentation(self._device_id)
        segmenter: IdleSegmenter | None = None
        pump: asyncio.Task[None] | None = None
        seg_out: asyncio.Queue[str | None] = asyncio.Queue()

        if not seg.sentence:

            def emit_segment(raw: str) -> None:
                spoken = strip_follow_up_tag_inline(raw)
                if spoken:
                    seg_out.put_nowait(spoken)

            def on_segment_end(final: str | None) -> None:
                if final is not None:
                    emit_segment(final)
                seg_out.put_nowait(None)  # sentinel: tells the pump to stop

            segmenter = IdleSegmenter(
                idle_pause_ms=seg.idle_pause_ms if seg.idle else 0,
                on_segment=emit_segment,
                on_end=on_segment_end,
            )

            async def pump_segments() -> None:
                while True:
                    segment = await seg_out.get()
                    if segment is None:
                        return
                    await self.push_frame(LLMTextFrame(segment))

            pump = asyncio.create_task(pump_segments())

        # Realtime routes only through the agent plugin. send_transcript returns
        # false for openclaw-direct (operator) mode, which realtime does not yet
        # support — the turn-based WS pipeline handles that case instead.
        with bind_reply_origin(self._reply_origin() if self._reply_origin is not None else None):
            sent = self._agent_server.send_transcript(self._device_id, text)
        accumulated = ""
        error: str | None = None
        cancelled = False
        try:
            if not sent:
                error = "Active agent not connected (openclaw-direct is not supported in realtime)"
            else:
                while True:
                    try:
                        kind, payload = await asyncio.wait_for(
                            queue.get(), timeout=_RESPONSE_TIMEOUT_S
                        )
                    except asyncio.TimeoutError:
                        error = f"Agent response timeout after {int(_RESPONSE_TIMEOUT_S)}s"
                        break
                    if kind == "delta":
                        accumulated += payload
                        if segmenter is not None:
                            segmenter.push(payload)
                        else:
                            spoken = strip_follow_up_tag_inline(payload)
                            if spoken:
                                await self.push_frame(LLMTextFrame(spoken))
                    elif kind == "end":
                        if segmenter is not None:
                            segmenter.end()
                        break
                    elif kind == "error":
                        error = payload
                        break
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            self._agent_server.remove_response_listener(self._device_id, listener)
            if segmenter is not None and pump is not None:
                if cancelled:
                    # Interruption cancels this turn before the segmenter can
                    # signal normal end. Do not wait for a sentinel or emit
                    # an end marker for output Pipecat is about to discard.
                    segmenter.abort()
                    pump.cancel()
                    await asyncio.gather(pump, return_exceptions=True)
                else:
                    if error is not None:
                        segmenter.abort()
                        seg_out.put_nowait(None)
                    await pump
            await self.stop_processing_metrics()
            if not cancelled:
                end = LLMFullResponseEndFrame()
                drained = getattr(on_turn_complete, "output_drained", None)
                if drained is not None:
                    end.metadata["vauxr_output_drained"] = drained
                await self.push_frame(end)

        if error:
            logger.error("AgentLLM error for {}: {}", self._device_id, error)
            await self.push_error(error)
            if on_turn_complete:
                await self._maybe_await(on_turn_complete(False, ""))
            return

        result = resolve_follow_up(accumulated, _follow_up_mode_for(self._device_id))
        logger.info(
            "AgentLLM reply ({} chars, follow_up={}): {}",
            len(result.reply_text),
            result.follow_up,
            result.reply_text[:160],
        )
        if on_turn_complete:
            await self._maybe_await(on_turn_complete(result.follow_up, result.reply_text))

    async def _emit_empty_response(self) -> None:
        """Emit a balanced, empty LLM response for a skipped turn.

        Downstream processors (the assistant context aggregator, turn-taking)
        pair every handled LLMContextFrame with an LLMFullResponseStart/End span.
        Returning without them can leave the aggregator stuck mid-response and
        stall subsequent WebRTC turns. We deliberately do NOT call
        on_turn_complete: a skipped turn has no bot speech, so emitting audio.end
        would drop the user out of the realtime session on a spurious trigger. We
        do fire on_turn_skipped so the session can clear its transcript-relay gate,
        which a skipped turn would otherwise leave stuck open.
        """
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(LLMFullResponseEndFrame())
        if self._on_turn_skipped:
            await self._maybe_await(self._on_turn_skipped())

    @staticmethod
    async def _maybe_await(value: Any) -> None:
        if asyncio.iscoroutine(value):
            await value
