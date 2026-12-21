"""Pipeline WebRTC uses the same ordered admission without selecting Live."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
pytest.importorskip("pipecat")
from pipecat.frames.frames import InputAudioRawFrame, StartFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

import vauxr.realtime.session as sessions
from vauxr.realtime.startup import StartupAudio
from vauxr.realtime.startup_input import StartupInput


async def until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(.005)


async def test_pipeline_gate_replays_ws_before_early_rtp_at_16k():
    failed = AsyncMock()
    startup = StartupAudio(1, failed, input_rate=16000)
    ws = b"\x01\x02" * 640
    startup.append_ws(0, ws)
    first = InputAudioRawFrame(b"\x03\x04" * 320, 16000, 1)
    second = InputAudioRawFrame(b"\x05\x06" * 320, 16000, 1)
    seen, started = [], asyncio.Event()

    class Tap(FrameProcessor):
        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, StartFrame):
                started.set()
            elif isinstance(frame, InputAudioRawFrame):
                seen.append(frame)
            await self.push_frame(frame, direction)

    worker = PipelineWorker(Pipeline([StartupInput(startup), Tap()]), enable_rtvi=False,
                            params=PipelineParams(audio_in_sample_rate=16000))
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(started.wait(), 3)
        await worker.queue_frame(first)
        await until(lambda: len(startup._rtp) == 1)
        assert not seen
        startup.finish_ws(1, 1)
        await until(lambda: startup.drained and len(seen) == 3)
        await worker.queue_frame(second)
        await until(lambda: len(seen) == 4)
        assert b"".join(frame.audio for frame in seen) == ws + first.audio + second.audio
        assert all(frame.sample_rate == 16000 for frame in seen)
        assert startup._bytes_24k == 0
        failed.assert_not_called()
    finally:
        await runner.cancel()
        await asyncio.wait_for(running, 3)
    assert startup.closed


async def test_pipeline_wake_cleanup_and_retry_admission(monkeypatch):
    manager = sessions.RealtimeManager()
    monkeypatch.setattr(sessions, "_manager", manager)
    startup = StartupAudio(1, AsyncMock(), input_rate=16000)
    manager.begin_startup("standard", startup, live=False)
    assert manager.can_accept_offer("standard")
    assert "standard" not in manager._live_devices
    # A failed peer may retire its one-shot buffer, but the authenticated wake
    # still admits another SDP attempt until abort/revocation retires the wake.
    startup.close()
    manager._startups.pop("standard")
    assert manager.can_accept_offer("standard")
    await manager.stop_all()
    assert not manager.can_accept_offer("standard")


async def test_stop_all_closes_pipeline_startup_without_a_peer(monkeypatch):
    manager = sessions.RealtimeManager()
    monkeypatch.setattr(sessions, "_manager", manager)
    startup = StartupAudio(1, AsyncMock(), input_rate=16000)
    manager.begin_startup("standard", startup, live=False)
    await manager.stop_all()
    assert startup.closed and not manager.can_accept_offer("standard")


async def test_pipeline_pipeline_receives_startup_and_mic_during_playback(monkeypatch):
    import vauxr.config as config
    import vauxr.devices.registry as registry
    import vauxr.realtime.live as live
    import vauxr.realtime.speech as realtime_speech
    import pipecat.transports.smallwebrtc.transport as transport_module

    monkeypatch.setenv("REALTIME_ESP32", "0")
    config.reset_config()
    manager = sessions.RealtimeManager()
    monkeypatch.setattr(sessions, "_manager", manager)
    live_start = AsyncMock(side_effect=AssertionError("Pipeline must not select Live"))
    monkeypatch.setattr(live, "start_live", live_start)
    received, ready = [], asyncio.Event()

    class Pass(FrameProcessor):
        def __init__(self, **kwargs):
            super().__init__()

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            await self.push_frame(frame, direction)

    class STT(Pass):
        async def process_frame(self, frame, direction):
            if direction == FrameDirection.DOWNSTREAM:
                if isinstance(frame, StartFrame):
                    ready.set()
                elif isinstance(frame, InputAudioRawFrame):
                    received.append(frame)
            await super().process_frame(frame, direction)

    class Transport:
        def __init__(self, **kwargs):
            self._input, self._output = Pass(), Pass()
            self._output._client = SimpleNamespace(_audio_output_track=None)

        def input(self):
            return self._input

        def output(self):
            return self._output

        def event_handler(self, _name):
            return lambda fn: fn

    monkeypatch.setattr(transport_module, "SmallWebRTCTransport", Transport)
    monkeypatch.setattr(realtime_speech, "SpeechSTTService", STT)
    monkeypatch.setattr(realtime_speech, "SpeechTTSService", Pass)
    ws = SimpleNamespace(closed=False, send_str=AsyncMock())
    registry.register("pipeline-peer", ws=ws)
    startup = StartupAudio(1, AsyncMock(), input_rate=16000)
    startup.append_ws(0, b"\x01\x00" * 320)
    manager.begin_startup("pipeline-peer", startup, live=False)
    session = sessions.RealtimeSession("pipeline-peer", SimpleNamespace())
    session._startup = startup
    manager._sessions[session.device_id] = session
    try:
        await session.start(SimpleNamespace(disconnect=AsyncMock()))
        await asyncio.wait_for(ready.wait(), 3)
        startup.finish_ws(1, 1)
        await until(lambda: startup.drained and len(received) == 1)
        assert received[0].audio == b"\x01\x00" * 320
        assert received[0].sample_rate == 16000
        session._on_bot_started_speaking()
        assert not session._turns_suppressed()
        during_reply = InputAudioRawFrame(b"\x02\x00" * 320, 16000, 1)
        await session._task.queue_frame(during_reply)
        await until(lambda: len(received) == 2)
        assert received[1].audio == during_reply.audio
        live_start.assert_not_called()
    finally:
        await session.close()
        if session._runner_task:
            await asyncio.wait_for(session._runner_task, 3)
        registry.unregister(session.device_id)
        config.reset_config()


async def test_cold_pipeline_routes_ordered_pcm_and_consumes_reply_before_end(monkeypatch):
    import json
    import struct

    from pipecat.audio.vad import silero
    from pipecat.audio.vad.vad_analyzer import VADState
    from pipecat.transports.base_output import BaseOutputTransport
    from pipecat.transports.base_transport import TransportParams
    from pipecat.transports.smallwebrtc import transport as webrtc

    from vauxr.devices import registry
    from vauxr.realtime import speech as realtime_speech
    from vauxr.speech.store import resolve

    class DeterministicVAD:
        def __init__(self, params):
            self.params = params

        set_sample_rate = lambda *_: None
        cleanup = AsyncMock()

        def set_params(self, params):
            self.params = params

        async def analyze_audio(self, audio):
            return VADState.SPEAKING if any(audio) else VADState.QUIET

    monkeypatch.setattr(silero, "SileroVADAnalyzer", DeterministicVAD)
    manager = sessions.RealtimeManager()
    monkeypatch.setattr(sessions, "_manager", manager)
    messages, prompts, providers = [], [], []
    selected = resolve()
    resolve_onset = Mock(return_value=selected)
    monkeypatch.setattr(sessions, "resolve", resolve_onset)
    track = webrtc.RawAudioTrack(24000, auto_silence=False)
    pending = asyncio.Event()
    original_add = track.add_audio_bytes

    def add(audio):
        pending.set()
        return original_add(audio)

    track.add_audio_bytes = add
    ready = asyncio.Event()

    class Input(FrameProcessor):
        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            await self.push_frame(frame, direction)
            if isinstance(frame, StartFrame):
                ready.set()

    class Output(BaseOutputTransport):
        _client = SimpleNamespace(_audio_output_track=track, _can_send=lambda: True)

        async def start(self, frame):
            await super().start(frame)
            await self.set_transport_ready(frame)

    class Transport:
        def __init__(self, **_kwargs):
            self._input = Input()
            self._output = Output(TransportParams(audio_out_enabled=True, audio_out_sample_rate=24000))

        def input(self):
            return self._input

        def output(self):
            return self._output

        def event_handler(self, _name):
            return lambda fn: fn

    class Agent:
        def get_active_agent(self, _device):
            return SimpleNamespace(id="agent")

        def retain_media_turn(self, *_args):
            pass

        def release_media_turn(self, *_args):
            pass

        def add_response_listener(self, _device, listener):
            self.listener = listener

        def remove_response_listener(self, *_args):
            pass

        def send_transcript(self, _device, text):
            prompts.append(text)
            self.listener["on_delta"]("run", "Reply. [[follow_up]]")
            self.listener["on_end"]("run")
            return True

    first = b"\x00\x20" * 2880
    gap = bytes(2880 * 2)
    second = b"\x00\xe0" * 2880

    async def synthesize(_text, *, selection, on_sample_rate, **_kwargs):
        providers.append(selection)
        on_sample_rate(24000)
        for audio in (first, gap, second):
            yield audio

    ws_pcm = b"\x01\x00" * 9600
    rtp_pcm = b"\x02\x00" * 3200
    quiet = bytes(640)
    captured = asyncio.Event()
    resume = asyncio.Event()

    async def transcribe(chunks, *, backend, sample_rate, **_kwargs):
        assert backend is selected.stt
        assert sample_rate == 16000
        assert chunks == [ws_pcm + rtp_pcm + quiet + bytes(16000)]
        captured.set()
        await resume.wait()
        return "First utterance"

    async def send_str(payload):
        messages.append(json.loads(payload))

    monkeypatch.setattr(webrtc, "SmallWebRTCTransport", Transport)
    monkeypatch.setattr(realtime_speech, "transcribe", transcribe)
    monkeypatch.setattr(realtime_speech, "synthesize", synthesize)
    ws = SimpleNamespace(closed=False, send_str=send_str)
    registry.register("pipeline-cold", ws=ws)
    startup = StartupAudio(1, AsyncMock(), input_rate=16000)
    startup.append_ws(0, ws_pcm)
    manager.begin_startup("pipeline-cold", startup, live=False)
    session = sessions.RealtimeSession("pipeline-cold", Agent())
    session._startup = startup
    manager._sessions[session.device_id] = session
    try:
        monkeypatch.setattr(sessions, "get_config", lambda: SimpleNamespace(
            realtime=SimpleNamespace(esp32_mode=False, record_dir=""),
        ))
        await session.start(SimpleNamespace(disconnect=AsyncMock()))
        await asyncio.wait_for(ready.wait(), 3)
        await session._task.queue_frame(InputAudioRawFrame(rtp_pcm, 16000, 1))
        await session._task.queue_frame(InputAudioRawFrame(quiet, 16000, 1))
        await until(lambda: len(startup._rtp) == 2)
        assert startup.finish_ws(1, 1)
        await asyncio.wait_for(captured.wait(), 3)
        assert messages == [{"type": "speech.start"}]
        resolve_onset.side_effect = ValueError("Provider changed while STT was working")
        resume.set()
        await asyncio.wait_for(pending.wait(), 3)
        await until(lambda: {"type": "audio.start"} in messages)
        assert not any(m["type"] == "audio.end" for m in messages)

        expected = (bytes(960 * 2)
                    + struct.pack("<120h", *(int(8192 * i / 120) for i in range(120)))
                    + first[240:] + gap + second)
        observed = bytearray()
        async with asyncio.timeout(3):
            while len(observed) < len(expected):
                observed.extend((await track.recv()).to_ndarray().tobytes())
        assert bytes(observed) == expected
        await until(lambda: any(m["type"] == "audio.end" for m in messages))
        assert prompts == ["First utterance"]
        assert providers == [selected]
        resolve_onset.assert_called_once_with(session.device_id)
        assert messages == [
            {"type": "speech.start"},
            {"type": "transcript", "text": "First utterance"},
            {"type": "audio.start"},
            {"type": "audio.end", "follow_up": True},
        ]
    finally:
        await session.close()
        if session._runner_task:
            await asyncio.wait_for(session._runner_task, 3)
        track.stop()
        registry.unregister(session.device_id)
