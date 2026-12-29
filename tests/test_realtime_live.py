"""Run the installed Pipecat Live service against a local wire-protocol peer, no paid API."""
import asyncio
import base64
import json
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")
from websockets.asyncio.server import serve
from pipecat.frames.frames import InputAudioRawFrame, InterruptionFrame, LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.workers.runner import WorkerRunner

from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import RawAudioTrack, SmallWebRTCClient, SmallWebRTCOutputTransport

from vauxr.plugins.speech.openai.live import LiveService
from vauxr.realtime.live import BackendWorker


@pytest.mark.parametrize('physical,yielded', [(False, False), (True, False), (True, True)])
async def test_installed_live_audio_delegation_recording_and_shutdown(monkeypatch, physical, yielded):
    assert version("pipecat-ai") == "1.9.0"
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    wire, operations, output_audio = [], [], []
    started, delegated, release, spoken, received_mic, disconnected = (asyncio.Event() for _ in range(6))

    async def request(agent, device, session, operation, payload, timeout):
        assert (agent, device) == ("selected", "browser")
        operations.append((operation, payload))
        if operation == "consult":
            records = [f for op, p in operations if op == "record" for f in p["fragments"]]
            assert payload == {"request": "Turn on the lamp"}
            assert not any(f["role"] == "user" and f["text"] == payload["request"] for f in records)
            delegated.set()
            await release.wait()
            return {"text": "", "yielded": True} if yielded else {"text": "The backend action completed once."}
        return {"recorded": len(payload["fragments"])}

    session = SimpleNamespace(_agent_server=SimpleNamespace(realtime_request=request), device_id="browser",
        _send_control=AsyncMock(return_value=True), _touch_activity=lambda: None, close=AsyncMock(),
        is_physical_live=physical,
        _startup=(SimpleNamespace(bind=lambda consume: None, append_rtp=lambda frame: False,
                                  complete=True, provider_ready=True) if physical else None),
        _closed=False, _ended_notified=False, _mic_paused=False,
        _owns_control=lambda: True)
    llm = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    if physical:
        llm.device_activity.start()

    # Exercise the installed output queue, client writer and track consumer.
    # Only peer connection setup/RTP are omitted; enqueue is not consumption.
    track = RawAudioTrack(24000, auto_silence=False)
    enqueued, consume = asyncio.Event(), asyncio.Event()
    interruptions = []
    expected_audio = b"\x11\x11" * 960 + bytes(960 * 2) + b"\x22\x22" * 960
    correction_audio = bytes(960 * 2) + b"\x33\x33" * 960
    original_add = track.add_audio_bytes

    def add_audio(data):
        result = original_add(data)
        enqueued.set()
        return result

    track.add_audio_bytes = add_audio
    client = SimpleNamespace(_audio_output_track=track, _can_send=lambda: True,
        setup=AsyncMock(), connect=AsyncMock(), disconnect=AsyncMock(), send_message=AsyncMock())

    async def write(frame):
        return await SmallWebRTCClient.write_audio_frame(client, frame)

    client.write_audio_frame = write
    output = SmallWebRTCOutputTransport(client, TransportParams(audio_out_enabled=True))
    if physical:
        llm.device_activity.bind_output(output)
        llm.device_activity.bind_track(track)

    async def receive():
        await consume.wait()
        while True:
            frame = await track.recv()
            output_audio.append(frame.to_ndarray().tobytes())

    receiver = asyncio.create_task(receive())

    class InterruptionTap(FrameProcessor):
        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, InterruptionFrame):
                interruptions.append(frame)
            await self.push_frame(frame, direction)

    async def provider(ws):
        try:
            async for raw in ws:
                event = json.loads(raw); wire.append(event)
                if event["type"] == "session.start":
                    assert event["session"]["model"] == "gpt-live-1"
                    assert event["session"]["delegation"]["type"] == "client"
                    await ws.send(json.dumps({"type": "session.started", "session": {"id": "local"}}))
                    for event in [
                        {"type": "session.input_transcript.delta", "delta": "Tu"},
                        {"type": "session.input_transcript.delta", "delta": "rn on"},
                        {"type": "session.input_transcript.delta", "delta": " the lamp"},
                        {"type": "session.output_transcript.delta", "delta": "I will"},
                        {"type": "session.output_transcript.delta", "delta": " check"},
                        {"type": "session.output_transcript.delta", "delta": "."},
                        {"type": "session.output_audio.delta", "delta": base64.b64encode(expected_audio).decode()},
                        {"type": "session.delegation.created", "delegation": {"id": "one", "target": "client"}},
                    ]:
                        await ws.send(json.dumps(event))
                    started.set()
                elif event["type"] == "session.input_audio.append":
                    # Live handles barge-in itself: overlapping speaker deltas,
                    # no synthetic interruption that would cancel backend work.
                    for update in [
                        {"type": "session.output_transcript.delta", "delta": "Working on"},
                        {"type": "session.input_transcript.delta", "delta": "Actually,"},
                        {"type": "session.input_transcript.delta", "delta": " stop."},
                        {"type": "session.output_audio.delta",
                         "delta": base64.b64encode(correction_audio).decode()},
                    ]:
                        await ws.send(json.dumps(update))
                    received_mic.set()
                elif event["type"] == "session.commentary.append":
                    await ws.send(json.dumps({"type": "session.output_transcript.delta", "delta": "Done"}))
                    spoken.set()
        finally:
            disconnected.set()

    async with serve(provider, "127.0.0.1", 0) as server:
        llm.base_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        context = LLMContext(messages=[{"role": "system", "content": "Selected backend profile"}])
        user, assistant = LLMContextAggregatorPair(context)
        worker = PipelineWorker(Pipeline([user, llm, InterruptionTap(), output, assistant]), enable_rtvi=False,
            params=PipelineParams(audio_in_sample_rate=24000, audio_out_sample_rate=24000))
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        running = asyncio.create_task(runner.run())
        try:
            await worker.queue_frame(LLMRunFrame())
            await asyncio.wait_for(started.wait(), 5)
            def transcripts():
                return [call.args[0] for call in session._send_control.call_args_list
                        if call.args[0]["type"] == "realtime.transcript"]

            async def wait_for_controls(predicate):
                async with asyncio.timeout(5):
                    while not predicate(transcripts()):
                        await asyncio.sleep(0.01)

            # Audio is available before the quiet-gap final; snapshots replace
            # one turn even when deltas split words, spaces or punctuation.
            await asyncio.wait_for(enqueued.wait(), 5)
            assert output_audio == [], "transport enqueue must not count as playback consumption"
            consume.set()
            async with asyncio.timeout(5):
                while sum(map(len, output_audio)) < len(expected_audio):
                    await asyncio.sleep(0.01)
            assert b"".join(output_audio) == expected_audio, [(len(c), c[:4]) for c in output_audio]
            assert not any(t["final"] for t in transcripts())
            assert operations == [], "neither record nor consultation waits may block audio"
            await wait_for_controls(lambda ts: len([t for t in ts if t["final"]]) == 2)
            await asyncio.wait_for(delegated.wait(), 5)
            initial = transcripts()
            assert [t["text"] for t in initial if t["final"]] == ["Turn on the lamp", "I will check."]
            for role in ("user", "assistant"):
                assert len({t["turn_id"] for t in initial if t["role"] == role}) == 1
            assert len({t["turn_id"] for t in initial}) == 2
            # Input still flows while provider output and backend work overlap.
            await worker.queue_frame(InputAudioRawFrame(bytes(960), 24000, 1))
            await asyncio.wait_for(received_mic.wait(), 5)
            assert output_audio
            assert operations[0] == ("consult", {"request": "Turn on the lamp"})
            assert not spoken.is_set()
            await wait_for_controls(lambda ts: len([t for t in ts if t["final"]]) == 4)
            finals = [t for t in transcripts() if t["final"]]
            assert [t["text"] for t in finals] == [
                "Turn on the lamp", "I will check.", "Working on", "Actually, stop.",
            ]
            assert len({t["turn_id"] for t in finals}) == 4
            assert not spoken.is_set(), "barge-in must not cancel or replay the backend action"
            assert interruptions == [], "Live's provider-owned barge-in must not clear queued output"
            async with asyncio.timeout(5):
                while sum(map(len, output_audio)) < len(expected_audio + correction_audio):
                    await asyncio.sleep(0.01)
            assert b"".join(output_audio) == expected_audio + correction_audio
            release.set()
            if yielded:
                await asyncio.wait_for(spoken.wait(), 5)
                await llm.finish_transcript()
                assert [(e["type"], e["content"]) for e in wire if e.get("delegation_id") == "one"] == [
                    ("session.commentary.append", "I’ve started working on that in the background. I’ll report back."),
                ]
                return
            await asyncio.wait_for(spoken.wait(), 5)
            await wait_for_controls(lambda ts: any(t["text"] == "Done" for t in ts))
            if physical:
                controls = [c.args[0]['type'] for c in session._send_control.call_args_list]
                assert 'audio.start' in controls
                assert llm.device_activity.ready
            else:
                assert llm.device_activity is None
            # Stop mid-turn: seal the partial speaker turn once without waiting
            # for a provider final or recording cumulative UI snapshots.
            await llm.finish_transcript()
            recorded = [f for op, payload in operations if op == "record" for f in payload["fragments"]]
            assert [f["text"] for f in recorded] == [
                "I will check.", "Working on", "Actually, stop.", "Done",
            ]
            assert len({f["id"] for f in recorded}) == len(recorded)
            assert [f["id"] for f in recorded] == [t["turn_id"] for t in transcripts() if t["final"]][1:]
            assert sum(t["final"] and t["text"] == "Done" for t in transcripts()) == 1
            await llm.finish_transcript()
            assert len([f for op, p in operations if op == "record" for f in p["fragments"]]) == 4
            from vauxr.devices.metrics import get_store
            totals = get_store().view("browser", "1h")["totals"]
            assert totals["realtime_user_turns"] == 2
            assert totals["realtime_assistant_turns"] == 3
            assert totals["stt_transcriptions"] == totals["tts_syntheses"] == 0
            assert len([op for op, _ in operations if op == "consult"]) == 1
            assert any(not f["delivered"] for op, payload in operations if op == "record" for f in payload["fragments"] if f["role"] == "assistant")
        finally:
            release.set()
            if llm.flush_task:
                llm.flush_task.cancel()
            await runner.cancel()
            await asyncio.wait_for(running, 5)
            await asyncio.wait_for(disconnected.wait(), 5)
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
            track.stop()
        assert llm._websocket is None


async def test_record_retry_preserves_turn_ids_and_serializes_flushes(monkeypatch):
    assert version("pipecat-ai") == "1.9.0"
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    written, calls = {}, []
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(agent, device, session, operation, payload, timeout):
        assert operation == "record"
        calls.append(payload["fragments"])
        for turn in payload["fragments"]:
            written.setdefault(turn["id"], turn["text"])
        if len(calls) == 1:
            raise ConnectionError("record committed but acknowledgement lost")
        entered.set()
        await release.wait()
        return {"recorded": len(payload["fragments"])}

    session = SimpleNamespace(_agent_server=SimpleNamespace(realtime_request=request), device_id="browser", is_physical_live=False)
    llm = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    first = {"id": "user-turn", "role": "user", "text": "Turn on the lamp", "delivered": False}
    llm.fragments.append(first)
    with pytest.raises(ConnectionError):
        await llm.flush_transcript()
    assert llm.fragments == [first]
    retry = asyncio.create_task(llm.flush_transcript())
    await asyncio.wait_for(entered.wait(), 1)
    llm.fragments.append({"id": "partial-turn", "role": "assistant", "text": "Working on", "delivered": False})
    concurrent = asyncio.create_task(llm.flush_transcript())
    release.set()
    await asyncio.gather(retry, concurrent)
    assert calls[0] == calls[1] == [first]
    assert len(calls) == 3
    assert written == {"user-turn": "Turn on the lamp", "partial-turn": "Working on"}
    assert llm.fragments == []


async def test_consult_claim_records_only_earlier_fragments_and_has_one_owner(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(agent, device, scope, operation, payload, timeout):
        assert operation == "record"
        if payload["fragments"][0]["id"] == "casual":
            entered.set()
            await release.wait()
        return {}

    agent_server = SimpleNamespace(realtime_request=AsyncMock(side_effect=request))
    session = SimpleNamespace(_agent_server=agent_server, device_id="browser", is_physical_live=False)
    llm = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    casual = {"id": "casual", "role": "user", "text": "Good morning."}
    delegated = {"id": "delegated", "role": "user", "text": "  Check the lamp, please.  "}
    assistant = {"id": "assistant", "role": "assistant", "text": "Let me check."}
    llm.fragments.extend([casual, delegated, assistant])
    llm.consultable_user_ids = ["delegated"]

    claim = asyncio.create_task(llm.claim_consultation())
    await asyncio.wait_for(entered.wait(), 1)
    competing = asyncio.create_task(llm.claim_consultation())
    flush = asyncio.create_task(llm.flush_transcript())
    release.set()
    assert await asyncio.gather(claim, competing, flush) == [delegated["text"], None, None]
    # A missing consult acknowledgement must not release the claimed turn
    # back to either persistence path.
    assert await llm.claim_consultation() is None
    assert [c.args[4]["fragments"] for c in agent_server.realtime_request.call_args_list] == [
        [casual], [assistant],
    ]


async def test_failed_dispatch_and_overlapping_consult_do_not_replay_user_turn(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(agent, device, scope, operation, payload, timeout):
        if operation == "consult":
            entered.set()
            await release.wait()
            raise ConnectionError("dispatch may have committed")
        return {}

    agent_server = SimpleNamespace(realtime_request=AsyncMock(side_effect=request))
    session = SimpleNamespace(_agent_server=agent_server, device_id="browser", is_physical_live=False)
    llm = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    worker = BackendWorker(llm)
    monkeypatch.setattr(worker, "send_job_update", AsyncMock())
    monkeypatch.setattr(worker, "send_job_response", AsyncMock())
    first = {"id": "original", "role": "user", "text": "Check the lamp."}
    llm.fragments.append(first)
    llm.consultable_user_ids = ["original"]

    dispatch = asyncio.create_task(worker.consult(SimpleNamespace(job_id="original")))
    await asyncio.wait_for(entered.wait(), 1)
    later = {"id": "later", "role": "user", "text": "Thanks."}
    llm.fragments.append(later)
    llm.consultable_user_ids = ["later"]
    await worker.consult(SimpleNamespace(job_id="overlap"))
    assert worker.send_job_update.call_args.args[1]["prefers_spoken"] is False
    await llm.flush_transcript()
    release.set()
    with pytest.raises(ConnectionError):
        await dispatch
    await worker.consult(SimpleNamespace(job_id="no-new-turn"))
    assert worker.send_job_update.call_args.args[1]["prefers_spoken"] is False
    assert [c.args[3:5] for c in agent_server.realtime_request.call_args_list] == [
        ("consult", {"request": first["text"]}), ("record", {"fragments": [later]}),
    ]


@pytest.mark.parametrize("newer_turn_arrives", [False, True])
async def test_record_ack_loss_cannot_reclassify_turn_as_consultation(monkeypatch, newer_turn_arrives):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(agent, device, scope, operation, payload, timeout):
        entered.set()
        await release.wait()
        raise ConnectionError("record may have committed")

    agent_server = SimpleNamespace(realtime_request=AsyncMock(side_effect=request))
    session = SimpleNamespace(_agent_server=agent_server, device_id="browser", is_physical_live=False)
    llm = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    user = {"id": "newest", "role": "user", "text": "Do something."}
    llm.fragments.append(user)
    llm.consultable_user_ids = ["newest"]
    flush = asyncio.create_task(llm.flush_transcript())
    await asyncio.wait_for(entered.wait(), 1)
    claim = asyncio.create_task(llm.claim_consultation())
    await asyncio.sleep(0)  # Let the old consultation observe the record-owned turn.
    expected = [user]
    if newer_turn_arrives:
        later = {"id": "correction", "role": "user", "text": "Actually, never mind."}
        llm.fragments.append(later)
        llm.consultable_user_ids = ["correction"]
        expected.append(later)
    release.set()
    with pytest.raises(ConnectionError):
        await flush
    assert await claim is None
    assert llm.fragments == expected
    agent_server.realtime_request.side_effect = None
    await llm.flush_transcript()
    assert [c.args[4]["fragments"] for c in agent_server.realtime_request.call_args_list] == [[user], expected]


@pytest.mark.parametrize("failure", ["lost_ack", "invalid_context"])
async def test_failed_bootstrap_releases_scope_through_real_offer_cleanup(monkeypatch, failure):
    from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection

    import vauxr.agents.registry as agent_registry
    import vauxr.realtime.session as realtime_session
    from vauxr.realtime.session import RealtimeManager

    assert version("pipecat-ai") == "1.9.0"
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    monkeypatch.setattr(agent_registry, "get_active", lambda: SimpleNamespace(id="selected", type="openclaw"))
    manager = RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    scopes, operations = set(), []

    async def request(agent, device, scope, operation, payload, timeout):
        # Only the remote plugin boundary is replaced. Keep real LiveService,
        # session startup, offer error handling and teardown (including release).
        assert (agent, device) == ("selected", "browser")
        operations.append((operation, scope))
        if operation == "bootstrap":
            scopes.add(scope)
            if failure == "lost_ack":
                raise ConnectionError("scope created but bootstrap acknowledgement lost")
            return {"instructions": 42, "messages": []}
        assert operation == "release"
        scopes.remove(scope)
        return {}

    manager.configure(SimpleNamespace(realtime_request=request))
    manager._live_devices.add("browser")
    handler = manager._request_handler()
    handler.update_ice_servers([])
    remote = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    remote.addTrack(AudioStreamTrack())
    try:
        await remote.setLocalDescription(await remote.createOffer())
        # Pipecat logs callback failures rather than propagating them.
        await asyncio.wait_for(manager.handle_offer("browser", {
            "sdp": remote.localDescription.sdp, "type": "offer",
        }), 3)
        assert [op for op, _ in operations] == ["bootstrap", "release"]
        assert operations[0][1] == operations[1][1]
        assert not scopes
        assert not manager._sessions
        await manager.stop("browser")
        await handler.close()
        assert len(operations) == 2
        assert not manager.can_accept_offer("browser")
    finally:
        await asyncio.wait_for(handler.close(), 2)
        await asyncio.wait_for(remote.close(), 2)


@pytest.mark.parametrize("retry", [False, True])
async def test_device_startup_retains_history_without_unsolicited_opening(monkeypatch, retry):
    """Exercise the existing bootstrap contract and pinned session.start encoding."""
    import vauxr.agents.registry as agent_registry
    import vauxr.realtime.live as realtime_live
    import vauxr.realtime.session as realtime_session
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    monkeypatch.setattr(agent_registry, "get_active", lambda: SimpleNamespace(id="selected", type="openclaw"))
    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    operations, wire = [], []
    completed = [
        {"role": "user", "content": "Switch on the lamp"},
        {"role": "assistant", "content": "The lamp is on."},
        {"role": "developer", "content": "Action lamp-42 completed successfully. Do not repeat it."},
    ]

    async def request(agent, device, scope, operation, payload, timeout):
        operations.append(operation)
        assert (agent, device) == ("selected", "device")
        assert operation == "bootstrap"
        return {"instructions": "Use the completed backend action state.", "messages": completed}

    # Keep the actual Live service, context adapter and event encoding. No paid
    # provider, RTP negotiation or running pipeline is needed for this wire probe.
    blocked = asyncio.Event()
    monkeypatch.setattr(realtime_live, "WorkerRunner", lambda **kwargs: SimpleNamespace(
        add_workers=AsyncMock(), run=blocked.wait))
    from vauxr.realtime.startup import StartupAudio
    from vauxr.config import get_config
    from dataclasses import replace
    cfg = get_config()
    monkeypatch.setattr(realtime_live, "get_config", lambda: replace(cfg, realtime=replace(cfg.realtime, esp32_mode=True)))
    import vauxr.devices.registry as registry
    ws = SimpleNamespace(closed=False, send_str=AsyncMock())
    registry.register("device", ws=ws)
    startup = StartupAudio(1, AsyncMock())
    manager.begin_startup("device", startup)
    session = realtime_session.RealtimeSession("device", SimpleNamespace(realtime_request=request))
    session._startup = startup
    manager._sessions["device"] = session
    if retry:
        await session.close()
        session = realtime_session.RealtimeSession("device", SimpleNamespace(realtime_request=request))
        manager._sessions["device"] = session
        assert session._startup is None
    connection = SmallWebRTCConnection(ice_servers=[])
    try:
        await session.start(connection)
        service = session._live_service
        assert service.device_activity is not None
        assert service.device_activity.owns()
        connection._start_data_channel_timeout()
        connection.send_app_message({"test": "unused SCTP"})
        assert connection._data_channel_timeout_task is None
        assert not connection._outgoing_messages_queue
        async def capture(event):
            wire.append(event.model_dump(exclude_none=True))
        service.send_client_event = capture
        await service._handle_context(session._context)
        assert operations == ["bootstrap"]
        assert len(wire) == 1 and wire[0]["type"] == "session.start"
        encoded = json.dumps(wire[0])
        assert "Switch on the lamp" in encoded and "The lamp is on." in encoded
        assert "lamp-42 completed successfully" in encoded
        assert not service._opening_instruction
        assert completed[-1]["role"] == "developer"  # Do not mutate backend records.
        # Before media acknowledgement the pinned service receives no microphone PCM.
        parent_process = AsyncMock()
        import vauxr.plugins.speech.openai.live as openai_live

        monkeypatch.setattr(openai_live.OpenAILiveLLMService, "process_frame", parent_process)
        from pipecat.processors.frame_processor import FrameDirection
        frame = InputAudioRawFrame(bytes(960), 24000, 1)
        await service.process_frame(frame, FrameDirection.DOWNSTREAM)
        if not retry:
            parent_process.assert_not_awaited()
            session._startup.finish_ws(1, 0)
            session._startup.ready()
            await session._startup._drain_task
        parent_process.assert_awaited_once()
        service.device_activity.ready = True
        await service.device_activity.tick()
        sent = [json.loads(c.args[0]) for c in ws.send_str.call_args_list]
        assert {"type": "audio.end", "follow_up": True} in sent
        if retry:
            # A new wake must revoke even a bufferless retry peer immediately.
            replacement = StartupAudio(2, AsyncMock())
            manager.begin_startup("device", replacement)
            assert not service.device_activity.owns()
            replacement.close()
    finally:
        registry.unregister("device")
        if session._startup is not None:
            session._startup.close()
        for task in (session._runner_task, session._backstop_task):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if session._live_service:
            await session._live_service.cleanup()
        await connection.disconnect()


@pytest.mark.parametrize("path,barge_in,listen", [
    ("warm", False, False), ("warm", True, True),
    ("cold", False, False), ("cold", False, True),
])
async def test_browser_live_followup_uses_production_track_without_opening_mic(
    monkeypatch: pytest.MonkeyPatch, path: str, barge_in: bool, listen: bool,
) -> None:
    import math
    import struct

    from aiortc import MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import MediaStreamError
    from websockets.asyncio.server import ServerConnection

    import vauxr.agents.registry as agent_registry
    from vauxr.devices import registry
    from vauxr.realtime import device_activity, followup, session as realtime_session

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(agent_registry, "get_active", lambda: SimpleNamespace(id="selected", type="openclaw"))
    monkeypatch.setattr(device_activity, "get_taper", lambda _: SimpleNamespace(standby_timeout_ms=0))
    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    manager.configure(SimpleNamespace(realtime_request=AsyncMock(return_value={"instructions": "", "messages": []})))
    remote = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    remote.addTransceiver("audio", direction="recvonly")
    channel = remote.createDataChannel("chat")
    received_audio = asyncio.Event()
    receiver: asyncio.Task[None] | None = None

    @remote.on("track")
    def on_track(track: MediaStreamTrack) -> None:
        nonlocal receiver

        async def consume() -> None:
            try:
                while True:
                    audio = (await track.recv()).to_ndarray()
                    if abs(audio.astype("int32")).max() > 100:
                        received_audio.set()
            except MediaStreamError:
                return

        receiver = asyncio.create_task(consume())

    @channel.on("open")
    def ping() -> None:
        channel.send("ping")

    commentary = asyncio.Event()
    provide_reply = asyncio.Event()

    async def provider(ws: ServerConnection) -> None:
        async for raw in ws:
            event = json.loads(raw)
            if event["type"] == "session.start":
                await ws.send(json.dumps({"type": "session.started", "session": {"id": "local"}}))
            if event["type"] == "session.commentary.append":
                commentary.set()
                await provide_reply.wait()
                if barge_in:
                    await ws.send(json.dumps({"type": "session.input_transcript.delta", "delta": "Wait."}))
                else:
                    pcm = struct.pack("<7200h", *(
                        int(9000 * math.sin(2 * math.pi * 440 * i / 24000)) for i in range(7200)
                    ))
                    await ws.send(json.dumps({"type": "session.output_audio.delta",
                                              "delta": base64.b64encode(pcm).decode()}))

    controls: asyncio.Queue[dict[str, object]] = asyncio.Queue()

    async def collect(raw: str) -> None:
        controls.put_nowait(json.loads(raw))

    async def expect_control(kind: str) -> dict[str, object]:
        async with asyncio.timeout(5):
            while (message := await controls.get())["type"] != kind:
                assert message["type"] not in {"audio.start", "audio.end", "speech.start", "error"}, message
            return message

    from vauxr.auth.service import get_store as auth_store

    device = "browser-followup"
    monkeypatch.setitem(auth_store().lifecycle, "bindings", {device: {"kind": "browser"}})
    ws = SimpleNamespace(closed=False, send_str=collect)
    entry = registry.register(device, ws)
    entry.binding.capabilities = frozenset({"webrtc", "realtime.followup"})
    if path == "warm":
        registry.set_state(device, "listening")
        manager._live_devices.add(device)
    handler = manager._request_handler()
    handler.update_ice_servers([])
    playing: asyncio.Task[str] | None = None
    initialize = LiveService.__init__
    async with serve(provider, "127.0.0.1", 0) as server:
        def local_provider(service: LiveService, *args: object, **kwargs: object) -> None:
            initialize(service, *args, **kwargs)
            service.base_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"

        monkeypatch.setattr(LiveService, "__init__", local_provider)
        try:
            startup = {}
            if path == "cold":
                playing = asyncio.create_task(followup.play(manager, entry, "Test update", lambda: True,
                                                            follow_up=listen))
                wake = await expect_control("realtime.followup")
                assert wake["path"] == "cold" and wake["expect_user"] is False
                startup = {"startup_id": 42}
                assert manager.arm_followup(device, ws, wake["request_id"], startup["startup_id"])
            await remote.setLocalDescription(await remote.createOffer())
            offer = remote.localDescription
            assert offer is not None
            answer = await asyncio.wait_for(
                manager.handle_offer(device, {"sdp": offer.sdp, "type": offer.type, **startup}), 5,
            )
            assert answer is not None
            await remote.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            await expect_control("realtime.ready")
            session = manager._sessions[device]
            assert not session.is_physical_live
            assert session._receive_only_followup is (path == "cold")
            if path == "warm":
                async with asyncio.timeout(3):
                    while manager.followup_state(entry) != "idle":
                        await asyncio.sleep(.01)
                playing = asyncio.create_task(followup.play(manager, entry, "Test update", lambda: True,
                                                            follow_up=listen))
                wake = await expect_control("realtime.followup")
                assert wake["path"] == "warm" and wake["expect_user"] is False
            assert manager.accept_followup_ready(device, ws, wake["request_id"])
            await asyncio.wait_for(commentary.wait(), 5)
            assert not playing.done()
            provide_reply.set()
            if barge_in:
                assert await asyncio.wait_for(playing, 5) == "cancelled"
                assert not received_audio.is_set()
            else:
                assert (await expect_control("audio.start"))["request_id"] == wake["request_id"]
                await asyncio.wait_for(received_audio.wait(), 5)
                assert not playing.done(), "track consumption starts playback; it does not complete the drain"
                assert await expect_control("audio.end") == {
                    "type": "audio.end", "follow_up": listen, "request_id": wake["request_id"],
                }
                assert await asyncio.wait_for(playing, 5) == "played"
            assert manager._sessions[device] is session and session.is_peer_live()
            if path == "cold":
                from pipecat.frames.frames import InputAudioRawFrame
                from pipecat.processors.frame_processor import FrameDirection

                # Even a frame injected into the service after playback cannot
                # become provider input on the cold browser peer.
                live = session._live_service
                monkeypatch.setattr(live, "_process_live_frame", AsyncMock())
                mic = InputAudioRawFrame(b"\x00\x40" * 480, 24000, 1)
                await live.process_frame(mic, FrameDirection.DOWNSTREAM)
                assert live._process_live_frame.await_args.args[0].audio == bytes(960)
        finally:
            provide_reply.set()
            if playing is not None and not playing.done():
                playing.cancel()
                await asyncio.gather(playing, return_exceptions=True)
            await asyncio.wait_for(manager.stop(device), 5)
            await remote.close()
            if receiver is not None:
                receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)
            await handler.close()
            registry.unregister(device, ws)


async def test_bootstrap_cancellation_cleans_up_pending_tasks(monkeypatch):
    import vauxr.agents.registry as agent_registry
    import vauxr.realtime.session as realtime_session
    from vauxr.realtime.live import start_live
    from vauxr.realtime.session import RealtimeManager, RealtimeSession

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    monkeypatch.setattr(agent_registry, "get_for_device", lambda _d: SimpleNamespace(id="selected", type="openclaw"))
    manager = RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    entered, release = asyncio.Event(), asyncio.Event()
    operations: list[str] = []

    async def request(_agent, _device, _scope, operation, _payload, *, timeout=30):
        operations.append(operation)
        if operation == "bootstrap":
            entered.set()
            await release.wait()
            return {"instructions": "", "messages": []}
        return {}

    session = RealtimeSession("browser-cancel", SimpleNamespace(realtime_request=request))
    manager._sessions["browser-cancel"] = session
    connection = SimpleNamespace(disconnect=AsyncMock())

    start_task = asyncio.create_task(start_live(session, connection))
    await asyncio.wait_for(entered.wait(), 2)
    # Simulate session close arriving during bootstrap before bootstrap returns.
    await session.close()
    release.set()
    with pytest.raises(ValueError, match="Realtime startup cancelled during bootstrap"):
        await start_task
    assert session._closed is True
    assert session._live_service is not None
    assert session._live_service.transcript_relay._closed is True
    assert session._live_service.flush_task is None
    assert "release" in operations
    connection.disconnect.assert_awaited()

    # Also verify direct task cancellation during bootstrap cleans up cleanly.
    entered2 = asyncio.Event()

    async def request2(_agent, _device, _scope, operation, _payload, *, timeout=30):
        if operation == "bootstrap":
            entered2.set()
            await asyncio.Event().wait()
        return {}

    session2 = RealtimeSession("browser-cancel-2", SimpleNamespace(realtime_request=request2))
    manager._sessions["browser-cancel-2"] = session2
    connection2 = SimpleNamespace(disconnect=AsyncMock())
    start_task2 = asyncio.create_task(start_live(session2, connection2))
    await asyncio.wait_for(entered2.wait(), 2)
    start_task2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task2
    assert session2._closed is True
    connection2.disconnect.assert_awaited()


async def test_session_close_does_not_spuriously_increment_transcript_failures_or_report_history_error(
    monkeypatch,
):
    import vauxr.devices.registry as registry
    import vauxr.realtime.session as realtime_session
    from vauxr.realtime.session import RealtimeManager, RealtimeSession

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    manager = RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    sent_ws: list[dict[str, object]] = []

    async def send_str(raw: str) -> None:
        sent_ws.append(json.loads(raw))

    ws = SimpleNamespace(closed=False, send_str=send_str)
    registry.register("browser-clean-close", ws)
    try:
        async def request(_agent, _device, _scope, operation, payload, *, timeout=30):
            if operation == "record":
                return {"recorded": len(payload["fragments"])}
            return {}

        session = RealtimeSession("browser-clean-close", SimpleNamespace(realtime_request=request))
        manager._sessions["browser-clean-close"] = session
        llm = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
        session._live_service = llm

        # Queue a browser transcript snapshot whose delivery races with session.close().
        send_started, allow_send = asyncio.Event(), asyncio.Event()
        original_send_control = session._send_control

        async def slow_send_control(message: dict[str, object]) -> bool:
            send_started.set()
            await allow_send.wait()
            return await original_send_control(message)

        monkeypatch.setattr(session, "_send_control", slow_send_control)
        llm.transcript_relay.enqueue("assistant", "Hello there", "t1", True)
        await asyncio.wait_for(send_started.wait(), 2)

        close_task = asyncio.create_task(session.close())
        await asyncio.sleep(0)
        allow_send.set()
        await asyncio.wait_for(close_task, 2)

        assert llm.transcript_relay.metrics()["failures"] == 0
        history_errors = [
            m for m in sent_ws if m.get("type") == "error" and m.get("code") == "REALTIME_HISTORY_FAILED"
        ]
        assert history_errors == []
    finally:
        registry.unregister("browser-clean-close", ws)
