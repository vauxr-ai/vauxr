"""Focused tests for Pipeline STT-vs-turn-stop race handling."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pipecat.clocks.system_clock import SystemClock
from pipecat.frames.frames import (
    ErrorFrame,
    LLMContextFrame,
    StartFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.asyncio.task_manager import TaskManager

import vauxr.realtime.speech as speech_mod
from vauxr.realtime.speech import SpeechSTTService
from vauxr.realtime.turn import (
    STTSegmentDoneFrame,
    VADStopUserTurnStopStrategy,
)


async def test_slow_remote_stt_over_1s_still_triggers_llm_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Remote HTTP STT taking >1.0s (e.g. 1.5s) must complete and trigger the agent turn."""
    stt = SpeechSTTService(selection=lambda: SimpleNamespace(stt="hush", tts="hush"))
    assert stt._ttfs_p99_latency is not None and stt._ttfs_p99_latency >= 5.0
    stt._sample_rate = 16000

    async def _slow_transcribe(*_args, **_kwargs) -> str:
        await asyncio.sleep(1.5)
        return "Hello, how are you?"

    monkeypatch.setattr(speech_mod, "transcribe", _slow_transcribe)

    strategy = VADStopUserTurnStopStrategy()
    assert strategy._fallback_timeout >= 10.0

    context = LLMContext()
    user_agg, _assistant_agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_stop_timeout=20.0,
            user_turn_strategies=UserTurnStrategies(stop=[strategy]),
        ),
    )

    tm = TaskManager()
    await user_agg.setup(
        FrameProcessorSetup(clock=SystemClock(), task_manager=tm, pipeline_worker=None)
    )

    pushed: list[object] = []

    async def _capture_push(frame, direction=FrameDirection.DOWNSTREAM):
        pushed.append(frame)

    monkeypatch.setattr(user_agg, "push_frame", _capture_push)
    await user_agg.process_frame(StartFrame(), FrameDirection.DOWNSTREAM)

    await user_agg.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    await user_agg.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    audio = b"\x00\x01" * int(0.6 * 16000)
    frames = [frame async for frame in stt.run_stt(audio)]
    assert len(frames) == 1
    assert isinstance(frames[0], TranscriptionFrame)

    for frame in frames:
        await user_agg.process_frame(frame, FrameDirection.DOWNSTREAM)

    await asyncio.sleep(0.05)

    user_messages = [m for m in context.messages if m.get("role") == "user"]
    assert len(user_messages) == 1
    assert user_messages[0]["content"] == "Hello, how are you?"
    assert any(isinstance(f, LLMContextFrame) for f in pushed)
    await user_agg.cleanup()


async def test_empty_or_failed_stt_finalizes_immediately_via_segment_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty or errored STT emits STTSegmentDoneFrame so the turn closes without waiting."""
    stt = SpeechSTTService(selection=lambda: SimpleNamespace(stt="hush", tts="hush"))
    stt._sample_rate = 16000

    async def _failing_transcribe(*_args, **_kwargs) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(speech_mod, "transcribe", _failing_transcribe)

    audio = b"\x00\x01" * int(0.6 * 16000)
    frames = [frame async for frame in stt.run_stt(audio)]
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)

    short_frames = [frame async for frame in stt.run_stt(b"\x00\x01" * 10)]
    assert len(short_frames) == 1
    assert isinstance(short_frames[0], STTSegmentDoneFrame)

    for terminal_frame in (frames[0], short_frames[0]):
        strategy = VADStopUserTurnStopStrategy(fallback_timeout=15.0)
        tm = TaskManager()
        await strategy.setup(SimpleNamespace(task_manager=tm))
        triggered = asyncio.Event()

        async def _on_stopped(*_args, **_kwargs):
            triggered.set()

        strategy.add_event_handler("on_user_turn_stopped", _on_stopped)
        await strategy.process_frame(VADUserStartedSpeakingFrame())
        await strategy.process_frame(VADUserStoppedSpeakingFrame())
        await strategy.process_frame(terminal_frame)

        await asyncio.wait_for(triggered.wait(), timeout=0.5)
        await strategy.cleanup()


async def test_agent_llm_drops_flushed_transcript_after_cancel_or_end_frame() -> None:
    """Buffered transcripts flushed during CancelFrame/EndFrame teardown must never hit the agent."""
    from unittest.mock import MagicMock
    from pipecat.frames.frames import CancelFrame, EndFrame
    from vauxr.realtime.llm import AgentLLMService

    for teardown_frame in (CancelFrame(reason="idle timeout"), EndFrame()):
        agent_server = MagicMock()
        llm = AgentLLMService(device_id="dev-teardown", agent_server=agent_server)
        pushed: list[object] = []

        async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append(frame)

        llm.push_frame = _capture  # type: ignore[method-assign]

        await llm.process_frame(teardown_frame, FrameDirection.DOWNSTREAM)
        ctx = LLMContext(messages=[{"role": "user", "content": "stale buffered transcript"}])
        await llm.process_frame(LLMContextFrame(ctx), FrameDirection.DOWNSTREAM)

        agent_server.send_transcript.assert_not_called()


async def test_agent_llm_drops_flushed_transcript_when_session_closing() -> None:
    """Buffered transcripts flushed while the owning session is already closing must be dropped."""
    from unittest.mock import MagicMock
    from vauxr.realtime.llm import AgentLLMService

    agent_server = MagicMock()
    closing = True
    llm = AgentLLMService(
        device_id="dev-closing",
        agent_server=agent_server,
        is_closing=lambda: closing,
    )
    ctx = LLMContext(messages=[{"role": "user", "content": "stale buffered transcript"}])
    await llm.process_frame(LLMContextFrame(ctx), FrameDirection.DOWNSTREAM)

    agent_server.send_transcript.assert_not_called()
