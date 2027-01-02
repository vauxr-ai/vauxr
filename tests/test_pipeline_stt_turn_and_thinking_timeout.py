"""Focused tests for Pipeline STT-vs-turn-stop race and bounded thinking watchdog."""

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

import vauxr.realtime.session as session_mod
import vauxr.realtime.speech as speech_mod
from vauxr.realtime.session import RealtimeSession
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
    await user_agg.setup(FrameProcessorSetup(clock=SystemClock(), task_manager=tm, pipeline_worker=None))

    pushed: list[object] = []

    async def _capture_push(frame, direction=FrameDirection.DOWNSTREAM):
        pushed.append(frame)

    monkeypatch.setattr(user_agg, "push_frame", _capture_push)
    await user_agg.process_frame(StartFrame(), FrameDirection.DOWNSTREAM)

    # User speaks and stops speaking (VAD stop)
    await user_agg.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    await user_agg.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    # Simulate 1.5s remote HTTP STT returning TranscriptionFrame + STTSegmentDoneFrame
    audio = b"\x00\x01" * int(0.6 * 16000)
    frames = [frame async for frame in stt.run_stt(audio)]
    assert any(isinstance(f, TranscriptionFrame) for f in frames)
    assert isinstance(frames[-1], STTSegmentDoneFrame)

    for frame in frames:
        await user_agg.process_frame(frame, FrameDirection.DOWNSTREAM)

    # Give event loop a tick for turn-stop callback to fire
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
    assert any(isinstance(f, ErrorFrame) for f in frames)
    assert isinstance(frames[-1], STTSegmentDoneFrame)

    strategy = VADStopUserTurnStopStrategy(fallback_timeout=15.0)
    tm = TaskManager()
    await strategy.setup(SimpleNamespace(task_manager=tm))
    triggered = asyncio.Event()

    async def _on_stopped(*_args, **_kwargs):
        triggered.set()

    strategy.add_event_handler("on_user_turn_stopped", _on_stopped)
    await strategy.process_frame(VADUserStartedSpeakingFrame())
    await strategy.process_frame(VADUserStoppedSpeakingFrame())
    await strategy.process_frame(STTSegmentDoneFrame())

    await asyncio.wait_for(triggered.wait(), timeout=0.5)
    await strategy.cleanup()


async def test_thinking_watchdog_times_out_and_resets_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn stuck in thinking without an agent reply must emit TURN_TIMEOUT and exit thinking."""
    monkeypatch.setattr(session_mod, "_THINKING_TIMEOUT_S", 0.05)

    session = RealtimeSession("dev-thinking-timeout", SimpleNamespace())
    control_events: list[dict] = []
    audio_ends: list[bool] = []

    async def _fake_send_control(msg: dict) -> bool:
        control_events.append(msg)
        return True

    async def _fake_send_audio_end(follow_up: bool, **_kwargs) -> bool:
        audio_ends.append(follow_up)
        return True

    monkeypatch.setattr(session, "_send_control", _fake_send_control)
    monkeypatch.setattr(session, "_send_audio_end", _fake_send_audio_end)

    session._turn_active = False
    session._awaiting_reply = True
    session._arm_thinking_timer()

    await asyncio.sleep(0.15)

    assert session._awaiting_reply is False
    assert session._turn_active is False
    assert any(
        e.get("type") == "error" and e.get("code") == "TURN_TIMEOUT"
        for e in control_events
    )
    assert audio_ends == [False]


async def test_thinking_watchdog_cancelled_when_bot_starts_speaking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal turns cancel the thinking watchdog once the bot begins speaking."""
    monkeypatch.setattr(session_mod, "_THINKING_TIMEOUT_S", 0.08)

    session = RealtimeSession("dev-thinking-ok", SimpleNamespace())
    control_events: list[dict] = []
    audio_ends: list[bool] = []

    async def _fake_send_control(msg: dict) -> bool:
        control_events.append(msg)
        return True

    async def _fake_send_audio_end(follow_up: bool, **_kwargs) -> bool:
        audio_ends.append(follow_up)
        return True

    monkeypatch.setattr(session, "_send_control", _fake_send_control)
    monkeypatch.setattr(session, "_send_audio_end", _fake_send_audio_end)

    session._awaiting_reply = True
    session._arm_thinking_timer()

    await asyncio.sleep(0.02)
    session._on_bot_started_speaking()
    await asyncio.sleep(0.12)

    assert session._awaiting_reply is False
    assert control_events == []
    assert audio_ends == []
