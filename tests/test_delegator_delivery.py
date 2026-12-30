"""Background speech belongs to the Pipeline conversation that admitted it."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from vauxr import pipeline
from vauxr.agents import registry as agent_registry
from vauxr.agents.server import AgentServer
from vauxr.devices import registry as devices
from vauxr.plugins.host import PluginHost
from vauxr.plugins.sdk import AgentDelta, AnnounceResult
from vauxr.realtime import session as realtime
from vauxr.server import _VoiceTurnOutput

pytestmark = pytest.mark.asyncio


def _setup(tmp_path, monkeypatch, *, fallback_status="played", ack_followup=True):
    device_id = "delegator-delivery"
    ws = SimpleNamespace(closed=False, send_str=AsyncMock(), send_bytes=AsyncMock())
    device = devices.register(device_id, ws)
    active = agent_registry.Agent("front", "Front", "delegator", False, "now")
    monkeypatch.setattr(agent_registry, "get_for_device", lambda _: active)
    manager = realtime.RealtimeManager()
    monkeypatch.setattr(realtime, "_manager", manager)
    fallback = AsyncMock(return_value=AnnounceResult(status=fallback_status))
    host = PluginHost(data_dir=tmp_path, announce_dispatcher=fallback)
    server = AgentServer()
    release = asyncio.Event()
    returned = asyncio.Event()
    delivered = []

    class Backend:
        async def answer(self, ctx):
            await release.wait()
            returned.set()
            yield AgentDelta(text="Backend result.", is_final=True)

    host._agent["backend"] = Backend()

    async def consult():
        return await host._consult_agent(
            caller_id=active.id, caller_plugin_id="delegator", target_agent_id="backend",
            prompt="Check the current status", device_id=device_id, human=None, background=True,
            timeout=2, on_delivered=delivered.append,
        )

    started = []

    def send_transcript(device, _text, *, listener=None):
        started.append(asyncio.create_task(consult()))
        listener = listener or server.get_response_listener(device)
        listener["on_delta"]("ack", "Checking now." + (" [[follow_up]]" if ack_followup else ""))
        listener["on_end"]("ack")
        return True

    monkeypatch.setattr(server, "send_transcript", send_transcript)
    return SimpleNamespace(
        ws=ws, device=device, id=device_id, manager=manager, host=host, server=server,
        fallback=fallback, delivered=delivered, release=release, returned=returned, started=started,
    )


async def _finish_background(case):
    await asyncio.gather(*case.started)
    await asyncio.gather(*tuple(case.host._background_tasks))


@pytest.mark.parametrize("timing", ["during_ack", "passive", "closed", "replaced", "queued"])
async def test_ws_origin_admits_result_before_audio_end_or_falls_back_once(tmp_path, monkeypatch, timing):
    case = _setup(
        tmp_path, monkeypatch, fallback_status="queued" if timing == "queued" else "played",
        ack_followup=timing in ("passive", "during_ack"),
    )
    monkeypatch.setattr(pipeline, "_follow_up_mode_for", lambda _: "auto")
    ack_started, ack_released = asyncio.Event(), asyncio.Event()
    spoken = []

    async def synthesize(text, *, on_sample_rate, **_kwargs):
        text = text.strip()
        spoken.append(text)
        on_sample_rate(24000)
        if text == "Checking now.":
            ack_started.set()
            await ack_released.wait()
        yield b"\0\0"

    monkeypatch.setattr(pipeline, "synthesize", synthesize)
    abort = case.device.abort_event = asyncio.Event()
    output = _VoiceTurnOutput(case.ws, abort, case.id, turn_current=lambda: True)
    turn = asyncio.create_task(
        pipeline._route_via_agent(case.id, "Check", output, case.server, abort, 24000),
    )
    try:
        async with asyncio.timeout(3):
            await ack_started.wait()
            if timing == "during_ack":
                case.release.set()
                await case.returned.wait()
                await asyncio.sleep(0)
                assert spoken == ["Checking now."]
                case.fallback.assert_not_awaited()
            ack_released.set()
            await turn
            case.device.abort_event = None  # The production WS handler releases the ack turn here.
            devices.set_state(case.id, "listening" if output.follow_up else "idle")
            if timing == "replaced":
                devices.note_user_prompt(case.id)
            case.release.set()
            await _finish_background(case)

        assert spoken == (["Checking now.", "Backend result."] if timing in ("during_ack", "passive") else ["Checking now."])
        assert case.fallback.await_count == (1 if timing in ("closed", "queued") else 0)
        if timing in ("during_ack", "passive", "closed"):
            assert [outcome.text for outcome in case.delivered] == ["Backend result."]
        else:
            assert not case.delivered
        frames = [json.loads(call.args[0]) for call in case.ws.send_str.await_args_list]
        assert [frame["type"] for frame in frames].count("audio.end") == (2 if timing == "passive" else 1)
    finally:
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        await case.host.stop()
        devices.unregister(case.id, case.ws)


@pytest.mark.parametrize("timing", ["open", "closed", "replaced", "retire_after_admission", "no_audio"])
async def test_webrtc_pipeline_uses_native_serialized_output_and_never_replays(tmp_path, monkeypatch, timing):
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineParams, PipelineTask
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.transports.base_output import BaseOutputTransport
    from pipecat.transports.base_transport import TransportParams
    from pipecat.transports.smallwebrtc.transport import RawAudioTrack

    from vauxr.realtime import speech
    from vauxr.realtime.llm import AgentLLMService, OutputDrainTap
    from vauxr.realtime.transport import AudioConsumption

    case = _setup(tmp_path, monkeypatch)
    session = realtime.RealtimeSession(case.id, case.server)
    case.manager._sessions[case.id] = session
    session._pipeline_ready.set()
    session._awaiting_reply = True
    track = RawAudioTrack(24000, auto_silence=False)
    adapter = SimpleNamespace(_client=SimpleNamespace(_audio_output_track=track, _can_send=lambda: True))
    consumption = session._pipeline_consumption = AudioConsumption(adapter)
    allow_ack_audio = asyncio.Event()
    result_started = asyncio.Event()
    ack_ended = asyncio.Event()
    spoken = []

    async def synthesize(text, **_kwargs):
        text = text.strip()
        spoken.append(text)
        if text == "Checking now.":
            await allow_ack_audio.wait()
        elif text == "Backend result.":
            result_started.set()
            if timing == "retire_after_admission":
                await asyncio.Event().wait()
            elif timing == "no_audio":
                return
        yield b"\0\0" * 2400

    monkeypatch.setattr(speech, "synthesize", synthesize)
    monkeypatch.setattr(realtime, "_BOT_IDLE_DEBOUNCE_S", .01)

    class Output(BaseOutputTransport):
        async def start(self, frame):
            await super().start(frame)
            await self.set_transport_ready(frame)

        async def write_audio_frame(self, frame):
            session._on_bot_started_speaking()
            try:
                return await consumption.write_audio_frame(frame)
            finally:
                session._on_bot_stopped_speaking()

    llm = AgentLLMService(
        device_id=case.id, agent_server=case.server, turn_complete_factory=session._agent_turn_complete_callback,
        reply_origin=session._pipeline_reply_origin,
    )
    original_end = session._send_audio_end

    async def send_end(*args, **kwargs):
        value = await original_end(*args, **kwargs)
        ack_ended.set()
        return value

    monkeypatch.setattr(session, "_send_audio_end", send_end)
    output = Output(TransportParams(audio_out_enabled=True, audio_out_sample_rate=24000))
    task = session._task = PipelineTask(Pipeline([
        llm, speech.SpeechTTSService(device_id=case.id), output, OutputDrainTap(consumption.drained),
    ]), params=PipelineParams(audio_out_sample_rate=24000))
    runner = asyncio.create_task(PipelineRunner(handle_sigint=False).run(task))

    async def receive():
        while True:
            await track.recv()

    receiver = asyncio.create_task(receive())
    try:
        async with asyncio.timeout(6):
            await task.queue_frame(LLMContextFrame(LLMContext([{"role": "user", "content": "Check current status"}])))
            while not spoken:
                await asyncio.sleep(.01)
            assert spoken == ["Checking now."]
            if timing in ("open", "retire_after_admission", "no_audio"):
                case.release.set()
                await case.returned.wait()
                assert spoken == ["Checking now."]
                case.fallback.assert_not_awaited()
            allow_ack_audio.set()
            await ack_ended.wait()
            assert devices.get(case.id).state == "listening"
            if timing == "retire_after_admission":
                await result_started.wait()
            if timing not in ("open", "no_audio"):
                await session.close()
                if timing == "replaced":
                    case.device.binding.realtime_revision += 1
                case.release.set()
            await _finish_background(case)
            if timing in ("open", "no_audio"):
                assert session.is_peer_live()
                assert devices.get(case.id).state == "listening"
                await session.close()
        assert spoken == (
            ["Checking now.", "Backend result."] if timing in ("open", "retire_after_admission", "no_audio")
            else ["Checking now."]
        )
        assert case.fallback.await_count == (1 if timing == "closed" else 0)
        assert [x.text for x in case.delivered] == (
            ["Backend result."] if timing in ("open", "closed") else []
        )
    finally:
        if not session.is_closed:
            await session.close()
        runner.cancel()
        receiver.cancel()
        track.stop()
        await asyncio.gather(runner, receiver, return_exceptions=True)
        await case.host.stop()
        devices.unregister(case.id, case.ws)
