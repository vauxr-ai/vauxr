"""Characterize pinned Live receive coupling; no external provider or captured content."""
from __future__ import annotations

import asyncio
import base64
import json
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")
from pipecat.frames.frames import Frame, LLMRunFrame, SpeechOutputAudioRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import RawAudioTrack
from pipecat.workers.runner import WorkerRunner
from websockets.asyncio.server import ServerConnection, serve

import vauxr.devices.registry as device_registry
import vauxr.realtime.session as realtime_session
from vauxr.plugins.speech.openai.live import LiveService
from vauxr.realtime.session import RealtimeManager, RealtimeSession


async def test_installed_live_config_leaves_barge_in_with_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    assert version("pipecat-ai") == "1.9.0"
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    live = LiveService(SimpleNamespace(_send_control=AsyncMock(), is_physical_live=False), "selected", {
        "realtime_model": "gpt-live-1", "realtime_voice": "cedar",
    })
    live._context = LLMContext()
    send = AsyncMock()
    monkeypatch.setattr(live, "send_client_event", send)
    await live._send_session_config()
    config = send.call_args.args[0].to_payload()["session"]
    # This is Live's actual wire config, not Realtime's server_vad defaults.
    assert set(config) == {"model", "audio", "delegation"}
    assert config["audio"] == {"output": {"voice": "cedar"}}
    assert config["delegation"] == {"type": "client"}
    assert not live.service_metadata_frame().user_turn_strategies.enable_interruptions
    user, _ = LLMContextAggregatorPair(LLMContext())
    assert user._params.vad_analyzer is None
    assert TransportParams().audio_out_auto_silence is True


async def test_blocked_browser_transcript_send_does_not_hold_provider_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider PCM must flow while the independent browser transcript writer is held.

    Only the browser WS writer is held. The installed receive loop, transcript
    override and RealtimeSession control path run unchanged against a local peer.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    manager = RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    entered, release, sent, received = (asyncio.Event() for _ in range(4))

    async def slow_write(_message: str) -> None:
        entered.set()
        await release.wait()

    session = RealtimeSession("receive-probe", SimpleNamespace(realtime_request=AsyncMock(return_value={})))
    manager._sessions[session.device_id] = session
    device_registry.register(session.device_id, ws=SimpleNamespace(closed=False, send_str=slow_write))
    live = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    track = RawAudioTrack(24000)
    audio_writes: list[asyncio.Future[bool]] = []
    errors: list[object] = []

    class AudioTap(FrameProcessor):
        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, SpeechOutputAudioRawFrame):
                audio_writes.append(track.add_audio_bytes(frame.audio))
                received.set()
            await self.push_frame(frame, direction)

    async def provider(ws: ServerConnection) -> None:
        async for raw in ws:
            if json.loads(raw)["type"] == "session.start":
                await ws.send(json.dumps({"type": "session.started", "session": {"id": "local"}}))
                await ws.send(json.dumps({"type": "session.output_transcript.delta", "delta": "synthetic"}))
                await ws.send(json.dumps({"type": "session.output_audio.delta",
                    "delta": base64.b64encode(b"\x11\x11" * 240).decode()}))
                sent.set()

    user, assistant = LLMContextAggregatorPair(LLMContext())
    worker = PipelineWorker(Pipeline([user, live, AudioTap(), assistant]), enable_rtvi=False)

    @worker.event_handler("on_pipeline_error")
    async def error(_worker: PipelineWorker, frame: object) -> None:
        errors.append(frame)

    runner = WorkerRunner(handle_sigint=False)
    async with serve(provider, "127.0.0.1", 0) as server:
        live.base_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        await runner.add_workers(worker)
        running = asyncio.create_task(runner.run())
        try:
            await worker.queue_frame(LLMRunFrame())
            await asyncio.wait_for(sent.wait(), 5)
            await asyncio.wait_for(entered.wait(), 5)
            # This fails on 0045d56: the installed provider receive loop is
            # stuck awaiting the browser transcript writer until release.
            await asyncio.wait_for(received.wait(), .5)
            assert not release.is_set()
            resumed = await track.recv()
            assert resumed.to_ndarray().any()
            assert audio_writes[0].done()
            release.set()
            assert not errors
        finally:
            release.set()
            await runner.cancel()
            await asyncio.wait_for(running, 5)
            if live.flush_task:
                live.flush_task.cancel()
                await asyncio.gather(live.flush_task, return_exceptions=True)
            track.stop()
            device_registry.unregister(session.device_id)
            manager._sessions.pop(session.device_id, None)


@pytest.mark.parametrize("esp32_compat", ["0", "1"])
async def test_recvonly_cold_followup_clocks_live_until_playback_completes(
    monkeypatch: pytest.MonkeyPatch, esp32_compat: str,
) -> None:
    """Run the real media/pipeline path against a provider stub that needs input PCM."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
    from pipecat.services.openai.live.llm import OpenAILiveLLMService

    import vauxr.agents.registry as agent_registry
    from vauxr.auth.service import get_store as auth_store
    from vauxr.realtime import followup

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    monkeypatch.setenv("REALTIME_ESP32", esp32_compat)
    agent = SimpleNamespace(id="selected", type="openclaw")
    monkeypatch.setattr(agent_registry, "get_for_device", lambda _: agent)
    monkeypatch.setattr(followup, "PLAY_SECONDS", 3)
    manager = RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    manager.configure(SimpleNamespace(realtime_request=AsyncMock(return_value={"messages": []})))
    manager._request_handler().update_ice_servers([])
    device_id = "browser-cold-followup"
    monkeypatch.setitem(auth_store().lifecycle, "bindings", {device_id: {"kind": "browser"}})
    controls: asyncio.Queue[dict[str, object]] = asyncio.Queue()

    async def control(raw: str) -> None:
        controls.put_nowait(json.loads(raw))

    socket = SimpleNamespace(closed=False, send_str=control)
    entry = device_registry.register(device_id, socket)
    entry.binding.capabilities = frozenset({"realtime.followup"})
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    transceiver = peer.addTransceiver("audio", direction="recvonly")
    channel = peer.createDataChannel("chat")
    received_audio = asyncio.Event()
    receiver_tasks: list[asyncio.Task[None]] = []
    commentary: list[dict[str, object]] = []
    input_after_commentary: list[tuple[float, bytes]] = []

    @channel.on("open")
    def ping() -> None:
        channel.send("ping")

    @peer.on("track")
    def on_track(track: MediaStreamTrack) -> None:
        async def receive() -> None:
            try:
                while True:
                    if (await track.recv()).to_ndarray().any():
                        received_audio.set()
            except MediaStreamError:
                pass

        receiver_tasks.append(asyncio.create_task(receive()))

    async def provider(ws: ServerConnection) -> None:
        async for raw in ws:
            evt = json.loads(raw)
            if evt["type"] == "session.start":
                await ws.send(json.dumps({"type": "session.started", "session": {"id": "local"}}))
            elif evt["type"] == "session.commentary.append":
                commentary.append(evt)
            elif evt["type"] == "session.input_audio.append" and commentary:
                pcm = base64.b64decode(evt["audio"])
                input_after_commentary.append((asyncio.get_running_loop().time(), pcm))
                # The stub intentionally won't generate output unless the PCM
                # clock continues after commentary; it isn't a model emulator.
                if len(input_after_commentary) == 8:
                    audio = base64.b64encode(b"\x00\x40" * 7680).decode()
                    await ws.send(json.dumps({"type": "session.output_audio.delta", "delta": audio}))

    connect = OpenAILiveLLMService._connect
    async with serve(provider, "127.0.0.1", 0) as server:
        async def local_connect(service: OpenAILiveLLMService) -> None:
            service.base_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            await connect(service)

        monkeypatch.setattr(OpenAILiveLLMService, "_connect", local_connect)
        playing = asyncio.create_task(followup.play(manager, entry, "Synthetic Nova update", lambda: True))
        session = None
        try:
            trigger = await asyncio.wait_for(controls.get(), 1)
            assert trigger["path"] == "cold" and trigger["expect_user"] is False
            nonce = trigger["request_id"]
            assert manager.arm_followup(device_id, socket, nonce, 42)
            await peer.setLocalDescription(await peer.createOffer())
            answer = await manager.handle_offer(device_id, {
                "sdp": peer.localDescription.sdp, "type": "offer", "startup_id": 42,
            })
            assert answer is not None
            session = manager._sessions[device_id]
            await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            assert transceiver.currentDirection == "recvonly"
            assert session._connection.pc.getTransceivers()[0].receiver.track is None
            await asyncio.wait_for(session._live_service.provider_ready.wait(), 3)
            # Exercise media readiness before the device acknowledges the
            # unsolicited reply; a regular physical wake would arm listening here.
            activity = session._live_service.device_activity
            async with asyncio.timeout(2):
                while not activity.ready:
                    await asyncio.sleep(.01)
            await activity.tick()
            assert manager.accept_followup_ready(device_id, socket, nonce)
            assert await asyncio.wait_for(playing, 5) == "played"
            assert received_audio.is_set()
            assert len(commentary) == 1
            assert "Synthetic Nova update" in str(commentary[0]["content"])
            times, samples = zip(*input_after_commentary)
            assert times[7] - times[0] >= .10
            assert all(chunk == bytes(960) for chunk in samples)  # 20 ms at 24 kHz, mono PCM16.
            messages = [controls.get_nowait() for _ in range(controls.qsize())]
            assert [msg for msg in messages if msg["type"] in {"audio.start", "audio.end", "speech.start"}] == [
                {"type": "audio.start", "sample_rate": 24000, "request_id": nonce},
                {"type": "audio.end", "follow_up": False, "request_id": nonce},
            ]
            await manager.stop(device_id)
            await session._runner.cancel()
            await asyncio.wait_for(asyncio.shield(session._runner_task), 5)
            input_count = len(input_after_commentary)
            await asyncio.sleep(.06)
            assert len(input_after_commentary) == input_count
        finally:
            if not playing.done():
                playing.cancel()
                await asyncio.gather(playing, return_exceptions=True)
            await manager.stop(device_id)
            if session is not None and not session._runner_task.done():
                await session._runner.cancel()
                await asyncio.wait_for(asyncio.shield(session._runner_task), 5)
            for task in receiver_tasks:
                task.cancel()
            await asyncio.gather(*receiver_tasks, return_exceptions=True)
            await peer.close()
            device_registry.unregister(device_id)
