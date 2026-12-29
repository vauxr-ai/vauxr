"""Browser Pipeline silence threshold at the production VAD frame boundary."""

import asyncio
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import Frame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
from pipecat.pipeline import task
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

import vauxr.realtime.session as realtime


@pytest.mark.asyncio
@pytest.mark.parametrize("browser,barge_in", [(True, False), (True, True), (False, False), (False, True)])
async def test_pipeline_emits_stop_only_after_profile_silence(
    monkeypatch: pytest.MonkeyPatch, browser: bool, barge_in: bool,
) -> None:
    from vauxr.auth.service import get_store as auth_store
    from vauxr.devices.settings import realtime_policy_extras

    device_id = "pipeline-vad-test"
    if browser:
        auth_store().lifecycle.setdefault("bindings", {})[device_id] = {"kind": "browser"}
    else:
        auth_store().lifecycle.get("bindings", {}).pop(device_id, None)

    session = realtime.RealtimeSession(device_id, agent_server=object())
    if browser:
        session._browser_wake = (AsyncMock(), 1)
    monkeypatch.setattr(session, "_barge_in_enabled", lambda: True)

    # Record the actual VAD processor selected by session.start(), without
    # receiving RTP or starting external speech backends.
    processors: list[VADProcessor] = []
    make_task = task.PipelineTask

    def capture_task(pipeline: Pipeline, **kwargs: object) -> task.PipelineTask:
        processors.extend(p for p in pipeline.processors if isinstance(p, VADProcessor))
        return make_task(pipeline, **kwargs)

    monkeypatch.setattr(task, "PipelineTask", capture_task)
    monkeypatch.setattr(PipelineRunner, "run", AsyncMock())
    connection = SmallWebRTCConnection(ice_servers=[])
    try:
        await session.start(connection)
        (vad,) = processors
        analyzer = session._vad_analyzer
        analyzer.set_sample_rate(16000)
        # Keep Pipecat's actual VAD state, sample cadence, and stop-frame
        # emission; isolate detector classification from acoustic fixtures.
        monkeypatch.setattr(analyzer, "voice_confidence", lambda pcm: float(any(pcm)))
        monkeypatch.setattr(analyzer, "_get_smoothed_volume", lambda pcm: 1.0)
        boundaries: list[Frame] = []

        async def capture(frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            if direction is FrameDirection.DOWNSTREAM and isinstance(
                frame, (VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame),
            ):
                boundaries.append(frame)

        monkeypatch.setattr(vad, "push_frame", capture)
        if barge_in:
            session._on_bot_started_speaking()
        onset = (0.85, 0.6, 0.45) if barge_in else (0.6, 0.4, 0.1)
        assert (analyzer.params.confidence, analyzer.params.start_secs, analyzer.params.min_volume) == onset

        controller = vad._vad_controller
        samples = analyzer.num_frames_required()
        block_secs = samples / 16000

        async def feed(blocks: int, *, voice: bool) -> None:
            pcm = (b"\x01\x00" if voice else b"\x00\x00") * samples
            for _ in range(blocks):
                controller._vad_state = await controller._handle_vad(pcm, controller._vad_state)

        await feed(round(onset[1] / block_secs), voice=True)
        assert len(boundaries) == 1 and isinstance(boundaries[0], VADUserStartedSpeakingFrame)
        if browser and barge_in:
            # The real interruption/drain callbacks would reset Silero's
            # state via set_params() unless the profile change is deferred.
            monkeypatch.setattr(realtime, "_BOT_IDLE_DEBOUNCE_S", 0)
            session._on_interruption()
            session._on_bot_stopped_speaking()
            await session._drain_timer
            assert analyzer.params.confidence == 0.85

        stop_secs = 0.7 if browser else 2.0
        # hello realtime.vad.stop_secs matches what session.py actually runs.
        assert realtime_policy_extras(device_id)["vad"]["stop_secs"] == stop_secs
        assert session._vad_normal_params.stop_secs == stop_secs
        assert session._vad_barge_in_params.stop_secs == stop_secs
        stop_blocks = round(stop_secs / block_secs)
        await feed(stop_blocks - 1, voice=False)
        assert len(boundaries) == 1
        await feed(2, voice=True)
        await feed(stop_blocks - 1, voice=False)
        assert len(boundaries) == 1
        await feed(1, voice=False)
        assert len(boundaries) == 2 and isinstance(boundaries[1], VADUserStoppedSpeakingFrame)
        assert boundaries[1].stop_secs == stop_secs
        if browser and barge_in:
            assert analyzer.params.confidence == 0.6
    finally:
        await session.close()
        if session._vad_analyzer is not None:
            await session._vad_analyzer.cleanup()
        await asyncio.gather(session._runner_task, session._backstop_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_live_session_bypasses_pipeline_vad(monkeypatch: pytest.MonkeyPatch) -> None:
    from vauxr.realtime import live

    manager = realtime.RealtimeManager()
    manager._live_devices.add("browser-live-test")
    monkeypatch.setattr(realtime, "get_manager", lambda: manager)
    start_live = AsyncMock()
    monkeypatch.setattr(live, "start_live", start_live)
    session = realtime.RealtimeSession("browser-live-test", agent_server=object())
    connection = object()
    await session.start(connection)
    start_live.assert_awaited_once_with(session, connection)
    assert session._vad_analyzer is None
