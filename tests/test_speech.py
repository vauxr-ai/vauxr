"""Speech contracts, using local fake Wyoming peers; no models or GPUs."""

import asyncio
import json
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.auth.service as auth
import vauxr.config as config
import vauxr.speech.store as speech
from tests.auth_helpers import owner_headers, seed
from vauxr.auth.policy import Role
from vauxr.speech.store import Backend, SpeechStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICE_TOKEN", "speech-test")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    config.reset_config()
    auth._store = None
    seed("speech-test", Role.DEVICE, "a")
    seed("integration-test", Role.INTEGRATION, "agent")
    backends = (
        Backend("whisper", "stt", "whisper", "small", "127.0.0.1", 10300),
        Backend("parakeet", "stt", "parakeet-v3", "v3", "127.0.0.1", 10301),
        Backend("piper", "tts", "piper", "piper-model", "127.0.0.1", 10200, ("amy", "sam")),
        Backend("kokoro", "tts", "kokoro", "kokoro-model", "127.0.0.1", 10201, ("af", "bf")),
    )
    store = SpeechStore(tmp_path, backends)
    monkeypatch.setattr(speech, "get_store", lambda: store)
    import vauxr.web.speech as speech_http

    monkeypatch.setattr(speech_http, "get_store", lambda: store)
    yield store
    auth._store = None
    config.reset_config()


def test_dynamic_inheritance_model_voices_restart_and_reset(store):
    store.update({"tts_backend": "piper", "voices": {"piper": "sam"}}, "fixed")
    old = store.resolve("new")
    store.update({"stt_backend": "parakeet", "tts_backend": "kokoro", "voices": {"kokoro": "bf"}})
    assert store.resolve("new").voice_id == "bf"
    assert store.resolve("never-seen").tts.id == "kokoro"
    assert store.resolve("fixed").voice_id == "sam"
    assert store.resolve("fixed").stt.id == "parakeet"
    assert old.tts.id == "piper" and old.voice_id == "amy"
    restored = SpeechStore(store.path.parent, tuple(store.backends.values()))
    assert restored.resolve("fixed") == store.resolve("fixed")
    assert restored.resolve("new") == store.resolve("new")
    restored.update({"tts_backend": None, "voices": None}, "fixed")
    assert restored.resolve("fixed").voice_id == "bf"
    restored.update({"tts_backend": "piper"})
    assert restored.resolve("fixed").voice_id == "amy"


@pytest.mark.parametrize(
    "patch",
    [
        {"voice": "sam"},
        {"endpoint": "http://attacker"},
        {"tts_backend": "whisper"},
        {"tts_backend": []},
        {"voices": {"piper": "af"}},
        {"voices": {"whisper": "sam"}},
        {"stt_backend": None},
        [],
        {"voices": {"piper": None}},
    ],
)
def test_invalid_updates_are_atomic(store, patch):
    before = store.resolve()
    persisted = store.path.read_bytes()
    with pytest.raises(ValueError):
        store.update(patch)
    assert store.resolve() == before
    assert store.path.read_bytes() == persisted


def test_removed_provider_is_explicit_not_fallback(store):
    store.update({"tts_backend": "kokoro"}, "a")
    data = json.loads(store.path.read_text())
    data["providers"] = [b for b in data["providers"] if b["id"] != "kokoro"]
    data["defaults"]["voices"].pop("kokoro")
    store.path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="devices.*.tts_backend"):
        SpeechStore(store.path.parent, tuple(store.backends.values()))
    assert json.loads(store.path.read_text()) == data


async def test_http_management_auth_validation_and_isolation(store, monkeypatch):
    import vauxr.agents.registry as agent_registry
    import vauxr.web.speech as speech_http
    from vauxr.web.server import make_http_app

    agent_registry._reset_for_tests()
    monkeypatch.setattr(speech_http, "readiness", AsyncMock(return_value="unavailable"))
    async with TestClient(TestServer(make_http_app())) as client:
        for path in ("/api/speech", "/api/devices/a/speech"):
            for method in ("GET", "PATCH"):
                r = await client.request(method, path, json={"tts_backend": "kokoro"})
                assert r.status == 401
        headers = owner_headers(client)
        r = await client.patch("/api/devices/a/speech", headers=headers, json={"tts_backend": "kokoro"})
        assert r.status == 200
        body = await r.json()
        assert body["effective"]["tts_backend"] == "kokoro"
        assert body["backends"][0]["readiness"] == "unavailable"
        assert all("host" not in b and "port" not in b for b in body["backends"])
        r = await client.get("/api/devices/b/speech", headers=headers)
        assert (await r.json())["effective"]["tts_backend"] == "piper"
        r = await client.patch("/api/speech", headers=headers, json={"url": "tcp://bad:1"})
        assert r.status == 400
        # Legacy agent tokens cannot manage speech settings.
        r = await client.get("/api/speech", headers={"Authorization": "Bearer agent-test"})
        assert r.status == 401
        # Only owner sessions manage speech; paired roles and legacy tokens do not.
        for token, status in (("speech-test", 403), ("integration-test", 403), ("agent-test", 401)):
            for path in ("/api/speech", "/api/devices/a/speech"):
                for method in ("GET", "PATCH"):
                    r = await client.request(method, path, headers={"Authorization": f"Bearer {token}"},
                                             json={"tts_backend": "piper"})
                    assert r.status == status


async def test_midturn_stt_to_multiple_tts_segments(store, monkeypatch):
    import vauxr.devices.registry as device_registry
    import vauxr.pipeline as pipeline
    from vauxr.server import AppState, ConnectionCtx, _voice_end, _voice_start

    selections = []
    stt_backends = []
    finished = asyncio.Event()

    async def transcribe(chunks, *, backend, device_id):
        stt_backends.append(backend.id)
        return "hello"

    async def synthesize(text, *, selection, **kwargs):
        selections.append(selection)
        store.update({"tts_backend": "kokoro", "voices": {"kokoro": "bf"}})
        yield b"\x00\x00"

    async def route(device_id, text, ws, client, abort, rate, *, selection, send_audio_end):
        await pipeline._synthesize_and_send(ws, device_id, "one", abort, rate, selection)
        await pipeline._synthesize_and_send(ws, device_id, "two", abort, rate, selection)
        finished.set()

    monkeypatch.setattr(pipeline, "transcribe", transcribe)
    monkeypatch.setattr(pipeline, "synthesize", synthesize)
    monkeypatch.setattr(pipeline, "_route_via_openclaw_direct", route)
    ws = SimpleNamespace(closed=False, send_str=AsyncMock(), send_bytes=AsyncMock())
    agents = SimpleNamespace(get_active_agent=lambda device_id="": SimpleNamespace(type="openclaw-direct"))
    state = AppState(openclaw_client=object(), agent_server=agents)
    ctx = ConnectionCtx(device_id="a", principal=auth.authenticate("speech-test"))
    await _voice_start(
        state, ws, ctx, {"device_id": "a", "token": "speech-test", "tts_backend": "kokoro", "voice": "bf"}
    )
    store.update({"stt_backend": "parakeet", "voices": {"piper": "sam"}})
    await _voice_end(state, ws, ctx)
    await asyncio.wait_for(finished.wait(), 1)
    assert stt_backends == ["whisper"]
    assert [s.voice_id for s in selections] == ["amy", "amy"]
    assert store.resolve("a").voice_id == "bf"
    device_registry.reset()


async def test_announcements_snapshot_and_device_isolation(store, monkeypatch):
    import vauxr.announcements as announcements

    store.update({"tts_backend": "kokoro"}, "a")
    selected = []

    async def synthesize(text, *, selection, **kwargs):
        selected.append(selection)
        store.update({"voices": {"kokoro": "bf"}})
        yield b"\0\0"

    monkeypatch.setattr(announcements, "synthesize", synthesize)
    ws = SimpleNamespace(closed=False, send_str=AsyncMock(), send_bytes=AsyncMock())
    for device in ("a", "b"):
        await announcements.announce_to_device(
            SimpleNamespace(id=device, ws=ws, output_sample_rate=None), "hi"
        )
    assert [(s.tts.id, s.voice_id) for s in selected] == [("kokoro", "af"), ("piper", "amy")]


async def test_cold_realtime_fallback_uses_wake_snapshot(store, monkeypatch):
    import vauxr.pipeline as pipeline
    from vauxr.realtime.session import RealtimeManager

    manager = RealtimeManager()
    manager.begin_preroll("a")
    manager.add_preroll("a", b"\0\0")
    store.update({"stt_backend": "parakeet", "tts_backend": "kokoro"})
    run = AsyncMock()
    monkeypatch.setattr(pipeline, "run_voice_turn", run)
    ws = SimpleNamespace(closed=False, send_str=AsyncMock())
    await manager.handle_cold_voice_end(
        "a", webrtc_connected=False, ws=ws, openclaw_client=None, agent_server=None, output_sample_rate=None
    )
    selection = run.call_args.kwargs["selection"]
    assert selection.stt.id == "whisper" and selection.tts.id == "piper"


@pytest.mark.parametrize("generic", [False, True])
async def test_wyoming_adapter_wire_voice_and_readiness(store, generic):
    from vauxr.plugins.speech.wyoming.protocol import WyomingEvent, encode_event, parse_wyoming_events
    from vauxr.speech.stt import transcribe
    from vauxr.speech.tts import synthesize

    requests = []

    async def handler(reader, writer):
        try:
            data = await reader.readline()
            request = json.loads(data)
            requests.append(request)
            if request["type"] == "describe":
                writer.write(encode_event(WyomingEvent("info", {"asr": [{}], "tts": [{}]})))
            elif request["type"] == "synthesize":
                writer.write(encode_event(WyomingEvent("audio-start", {"rate": 24000})))
                writer.write(encode_event(WyomingEvent("audio-chunk", {}, b"\0\0")))
                writer.write(encode_event(WyomingEvent("audio-stop")))
            else:
                buf = data
                while True:
                    events, buf = parse_wyoming_events(buf)
                    if any(e.type == "audio-stop" for e in events):
                        break
                    buf += await reader.read(8192)
                writer.write(encode_event(WyomingEvent("transcript", {"text": "test"})))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        selection = store.resolve()
        tts = replace(store.backends["kokoro"], port=port)
        stt = replace(store.backends["parakeet"], port=port)
        voice = "narrator-b" if generic else "bf"
        if generic:
            tts = replace(tts, id="speaker", adapter="wyoming", model="operator-model",
                          voices=("narrator-a", voice))
            stt = replace(stt, id="recognizer", adapter="wyoming", model="operator-model")
        selection = replace(selection, tts=tts, voice_id=voice)
        if generic:
            # Exercise the operator file, validation, persisted selection and
            # restart path, not just directly constructed client arguments.
            from vauxr.speech.catalog import load_backends

            data = json.loads(store.path.read_text())
            data["providers"].extend([asdict(stt), asdict(tts)])
            store.path.write_text(json.dumps(data))
            configured = SpeechStore(store.path.parent, load_backends(config.get_config()))
            assert configured.resolve().stt.id == "whisper"
            assert configured.resolve().tts.id == "piper"
            configured.update({"stt_backend": stt.id, "tts_backend": tts.id,
                               "voices": {tts.id: voice}}, "opaque-device")
            restored = SpeechStore(store.path.parent, load_backends(config.get_config()))
            selection = restored.resolve("opaque-device")
            assert selection.stt == stt and selection.tts == tts
            assert selection.voice_id == voice
            assert all("host" not in b and "port" not in b for b in restored.view()["backends"])
        assert await speech.readiness(stt) == "ready"
        assert await speech.readiness(selection.tts) == "ready"
        assert [b async for b in synthesize("hello", selection=selection)] == [b"\0\0"]
        assert requests[-1]["data"]["voice"] == {"name": voice}
        assert await transcribe([b"\0\0"], backend=stt) == "test"
    assert await speech.readiness(selection.tts) == "unavailable"
    with pytest.raises(OSError):
        await anext(synthesize("hello", selection=selection))


async def test_cold_realtime_seed_preserves_complete_selection(store, monkeypatch):
    import vauxr.speech.stt as speech_stt
    from vauxr.realtime.session import RealtimeSession

    session = RealtimeSession("a", None)
    session._pipeline_ready.set()
    monkeypatch.setattr(session, "is_peer_live", lambda: True)
    monkeypatch.setattr(session, "_seed_user_text", AsyncMock())
    before = store.resolve("a")

    async def stt(chunks, *, backend, device_id):
        assert backend == before.stt
        store.update({"tts_backend": "kokoro"})
        return "hello"

    monkeypatch.setattr(speech_stt, "transcribe", stt)
    await session.seed_buffered_turn(b"\0\0", before)
    assert session._speech_selection == before
    session._seed_user_text.assert_awaited_once_with("hello")


async def test_realtime_adapter_reply_snapshot(store, monkeypatch):
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import Frame

    import vauxr.realtime.speech as realtime_speech

    service = realtime_speech.SpeechTTSService(selection=lambda: store.resolve("a"))
    captured = []

    async def synthesize(text, *, selection, **kwargs):
        captured.append(selection)
        yield b"\0\0"

    async def frames(iterator, **kwargs):
        async for _ in iterator:
            yield Frame()

    monkeypatch.setattr(realtime_speech, "synthesize", synthesize)
    monkeypatch.setattr(service, "_stream_audio_frames_from_iterator", frames)
    await service.on_turn_context_created("reply-1")
    for segment in ("first", "second"):
        store.update({"tts_backend": "kokoro"})
        assert len([f async for f in service.run_tts(segment, "reply-1")]) == 1
    assert [s.tts.id for s in captured] == ["piper", "piper"]
    await service.on_turn_context_created("reply-2")
    assert len([f async for f in service.run_tts("late old segment", "reply-1")]) == 1
    assert captured[-1].tts.id == "piper"
    assert len([f async for f in service.run_tts("next", "reply-2")]) == 1
    assert captured[-1].tts.id == "kokoro"
    from pipecat.frames.frames import InterruptionFrame
    from pipecat.processors.frame_processor import FrameDirection
    from pipecat.services.tts_service import TTSService

    monkeypatch.setattr(TTSService, "process_frame", AsyncMock())
    await service.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
    assert service._selections == {}


async def test_announcement_outage_returns_503_and_error_frame(store, monkeypatch):
    import vauxr.announcements as announcements
    import vauxr.devices.registry as device_registry
    from vauxr.web.server import make_http_app

    async def failed(text, **kwargs):
        raise ConnectionRefusedError()
        yield b""  # async generator contract

    ws = SimpleNamespace(closed=False, send_str=AsyncMock(), send_bytes=AsyncMock())
    device_registry.register("a", ws=ws)
    monkeypatch.setattr(announcements, "synthesize", failed)
    async with TestClient(TestServer(make_http_app())) as client:
        response = await client.post(
            "/api/devices/a/announce", json={"text": "hello"}, headers=owner_headers(client)
        )
        assert response.status == 503
    messages = [json.loads(call.args[0]) for call in ws.send_str.call_args_list]
    assert any(m.get("code") == "TTS_ERROR" for m in messages)
    assert messages[-1]["type"] == "audio.end"
    device_registry.reset()


def test_legacy_environment_and_operator_registry_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICE_TOKEN", "speech-test")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WHISPER_URL", "tcp://127.0.0.1:12001")
    monkeypatch.setenv("PIPER_URL", "tcp://127.0.0.1:12002")
    monkeypatch.setenv("PIPER_VOICE", "legacy-voice")
    config.reset_config()
    try:
        extra = Backend("extra", "tts", "kokoro", "model", "127.0.0.1", 12003, ("af",))
        initialized = speech.get_store()
        data = json.loads(initialized.path.read_text())
        data["providers"].append(asdict(extra))
        initialized.path.write_text(json.dumps(data))
        speech._store = None
        initial = speech.resolve()
        assert initial.stt.port == 12001
        assert initial.tts.port == 12002 and initial.voice_id == "legacy-voice"
        speech.get_store().update({"tts_backend": "extra"})
        config.reset_config()
        assert speech.resolve().tts == extra
    finally:
        config.reset_config()


def test_neutral_env_migration_preserves_persisted_legacy_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICE_TOKEN", "speech-test")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    values = {
        "STT_URL": ("WHISPER_URL", "127.0.0.1:13001"),
        "TTS_URL": ("PIPER_URL", "127.0.0.1:13002"),
        "TTS_VOICE": ("PIPER_VOICE", "configured-voice"),
    }
    for name, (legacy, value) in values.items():
        monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(legacy, value)
    config.reset_config()
    try:
        store = speech.get_store()
        store.update({"tts_backend": "piper", "voices": {"piper": "configured-voice"}}, "a")
        before = store.resolve("a")
        persisted = store.path.read_bytes()
        for name, (legacy, value) in values.items():
            monkeypatch.setenv(name, value)
            monkeypatch.delenv(legacy)
        config.reset_config()
        assert speech.resolve("a") == before
        assert speech.get_store().path.read_bytes() == persisted
    finally:
        config.reset_config()


@pytest.mark.parametrize("failure", [KeyError, ValueError])
async def test_realtime_rejected_turn_cannot_retry_resolution(store, monkeypatch, failure):
    pytest.importorskip("pipecat")
    import pipecat.pipeline.pipeline as pipeline_module
    from pipecat.frames.frames import ErrorFrame, StartFrame, TranscriptionFrame
    from pipecat.services.ai_service import AIService
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

    import vauxr.realtime.session as realtime_session
    import vauxr.realtime.speech as realtime_speech

    # Capture the actual session wiring before any transport tasks start.
    processors = []

    class PipelineCaptured(Exception):
        pass

    def capture_pipeline(items):
        processors.extend(items)
        raise PipelineCaptured

    # Pipecat’s worker imports Pipeline by value; resolve it before replacing the constructor.
    __import__("pipecat.pipeline.worker")
    monkeypatch.setattr(pipeline_module, "Pipeline", capture_pipeline)
    session = realtime_session.RealtimeSession("a", agent_server=object())
    connection = SmallWebRTCConnection()
    try:
        with pytest.raises(PipelineCaptured):
            await session.start(connection)
    finally:
        await connection._pc.close()
    stt = next(p for p in processors if isinstance(p, realtime_speech.SpeechSTTService))
    tts = next(p for p in processors if isinstance(p, realtime_speech.SpeechTTSService))
    session._send_audio_end = AsyncMock()
    session._speech_selection = store.resolve("a")  # previous successful turn
    session._turn_active = True

    def reject(device_id):
        raise failure("removed provider")

    monkeypatch.setattr(realtime_session, "resolve", reject)
    assert not await session._snapshot_speech_selection()
    assert not session._turn_active
    session._send_audio_end.assert_awaited_once_with(False)

    # Configuration is repaired before the rejected segment finishes. It must
    # still produce no provider call or transcript for the LLM/TTS pipeline.
    resolver = Mock(side_effect=store.resolve)
    monkeypatch.setattr(realtime_session, "resolve", resolver)
    transcribe = AsyncMock(return_value="normal turn")
    monkeypatch.setattr(realtime_speech, "transcribe", transcribe)
    await AIService.start(stt, StartFrame())
    audio = b"\x01\x00" * 16000
    frames = [frame async for frame in stt.run_stt(audio)]
    assert len(frames) == 1 and isinstance(frames[0], ErrorFrame)
    transcribe.assert_not_awaited()
    resolver.assert_not_called()
    with pytest.raises(ValueError, match="no selection snapshot"):
        await tts.on_turn_context_created("rejected")
    assert not tts._selections

    # Only a new accepted onset can recover. Both adapters retain its snapshot
    # even if defaults change before inference/reply creation.
    assert await session._snapshot_speech_selection()
    selected = session._require_speech_selection()
    store.update({"stt_backend": "parakeet", "tts_backend": "kokoro"})
    frames = [frame async for frame in stt.run_stt(audio)]
    assert len(frames) == 1 and isinstance(frames[0], TranscriptionFrame)
    transcribe.assert_awaited_once_with([audio], sample_rate=stt.sample_rate, backend=selected.stt, device_id=session.device_id)
    await tts.on_turn_context_created("accepted")
    assert tts._selections["accepted"] == selected
    resolver.assert_called_once_with("a")


@pytest.mark.parametrize("path", ["/api/speech", "/api/devices/a/speech"])
async def test_speech_owner_mutations_require_csrf_and_live_session(store, monkeypatch, path):
    import vauxr.web.speech as speech_http
    from vauxr.web.owner import OWNER
    from vauxr.web.server import make_http_app

    monkeypatch.setattr(speech_http, "readiness", AsyncMock(return_value="ready"))
    async with TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        before = store.resolve("a")
        for invalid in ({k: v for k, v in headers.items() if k != "X-CSRF-Token"},
                        {**headers, "Origin": "https://other.example"}):
            response = await client.patch(path, headers=invalid, json={"tts_backend": "kokoro"})
            assert response.status == 403
            assert store.resolve("a") == before
        response = await client.patch(path, headers=headers, json={"tts_backend": "kokoro"})
        assert response.status == 200
        assert store.resolve("a").tts.id == "kokoro"
        client.app[OWNER].console_claim(recover=True)
        assert (await client.get(path, headers=headers)).status == 401


@pytest.mark.parametrize("tls", [False, True])
async def test_speech_owner_transport_and_csrf_before_provider_io(store, monkeypatch, tls):
    import vauxr.web.speech as speech_http
    from vauxr.web.owner import COOKIE, LAN_COOKIE, OWNER
    from vauxr.web.server import make_http_app

    origin = "https://owner.example" if tls else "http://192.168.10.20:8080"
    monkeypatch.delenv("OWNER_HTTPS_ORIGIN", raising=False)
    if not tls:
        monkeypatch.delenv("OWNER_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN" if tls else "OWNER_HTTP_ORIGIN", origin)
    config.reset_config()  # Load the target origin after the fixture seeded credentials.
    ready = AsyncMock(return_value="ready")
    monkeypatch.setattr(speech_http, "readiness", ready)
    async with TestClient(TestServer(make_http_app())) as client:
        owner = client.app[OWNER]
        claim = owner.claim(owner.console_claim())
        owner.acknowledge(claim["save_acknowledgement"], True)
        cookie, session = owner.login(claim["operator_token"])
        headers = {"Host": origin.split("://")[1], "Origin": origin,
                   "Cookie": f"{COOKIE if tls else LAN_COOKIE}={cookie}", "X-CSRF-Token": session.csrf}
        if tls:
            headers["X-Forwarded-Proto"] = "https"
        for path in ("/api/speech", "/api/devices/a/speech"):
            for method in ("GET", "HEAD", "PATCH"):
                response = await client.request(method, path, headers=headers, json={"tts_backend": "kokoro"})
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                assert "Access-Control-Allow-Origin" not in response.headers
            before = store.path.read_bytes()
            ready.reset_mock()
            for overrides in ({"Host": "evil.example"}, {"Origin": "http://evil.example"},
                              {"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": ""},
                              {"Origin": ""}, {"X-Forwarded-Proto": "http"}):
                response = await client.patch(path, headers={**headers, **overrides}, json={"tts_backend": "piper"})
                assert response.status == 403
            # The generated operator token itself never substitutes for a cookie.
            response = await client.patch(path, headers={"Authorization": f"Bearer {claim['operator_token']}"},
                                          json={"tts_backend": "piper"})
            assert response.status == 401
            assert store.path.read_bytes() == before
            ready.assert_not_called()
        owner.logout(cookie)
        ready.reset_mock()
        assert (await client.get("/api/speech", headers=headers)).status == 401
        ready.assert_not_called()


@pytest.mark.parametrize("mode", ["pipeline", "standard"])
async def test_enrolled_browser_webrtc_routes_rtp_to_pipeline(
    store: SpeechStore, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    """Exercise authenticated signaling and both RTP directions through the Pipeline chain."""
    import math
    import struct
    from collections.abc import AsyncIterator, Callable

    import aioice.ice
    from aiortc import (
        AudioStreamTrack,
        MediaStreamTrack,
        RTCConfiguration,
        RTCPeerConnection,
        RTCSessionDescription,
    )
    from av import AudioFrame
    from pipecat.audio.vad.silero import SileroVADAnalyzer

    from tests.auth_helpers import TRANSPORT_HEADERS
    from vauxr.plugins.agents.vauxr_support.plugin import VauxrSupportAgent
    from vauxr.plugins.sdk import AgentDelta
    from vauxr.agents import registry as agents
    from vauxr.devices import registry
    from vauxr.provisioning.lifecycle_schema import empty_state
    from vauxr.realtime import app as realtime_app
    from vauxr.realtime import session as realtime_session
    from vauxr.realtime import speech as realtime_speech
    from vauxr.server import make_app

    registry.reset()
    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    agent = SimpleNamespace(id="agent", type="vauxr-support")
    monkeypatch.setattr(agents, "get_for_device", lambda _: agent)
    monkeypatch.setattr(agents, "get_active", lambda: agent)
    monkeypatch.setattr(agents, "get_by_id", lambda _: agent)
    # Keep ICE local without applying the app's process-wide candidate filter.
    monkeypatch.setattr(realtime_app, "restrict_aioice_host_candidates", lambda _: True)
    monkeypatch.setenv("REALTIME_HOST", aioice.ice.get_host_addresses(use_ipv4=True, use_ipv6=False)[0])
    monkeypatch.setenv("REALTIME_ENABLED", "1")
    monkeypatch.setenv("REALTIME_STUN_URL", "")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config.reset_config()
    seed("other-test", Role.DEVICE, "other")

    authority = auth.get_store()
    authority.lifecycle = empty_state()
    authority.lifecycle["bindings"]["a"] = {"kind": "browser", "public_key": "01" * 32}
    authority.replace(authority.records)

    # Substitute acoustic scores, not VAD frames; Pipecat still segments decoded RTP.
    def confidence(_analyzer: SileroVADAnalyzer, pcm: bytes) -> float:
        return float(max(map(abs, memoryview(pcm).cast("h"))) > 500)

    monkeypatch.setattr(SileroVADAnalyzer, "voice_confidence", confidence)
    monkeypatch.setattr(SileroVADAnalyzer, "_get_smoothed_volume", confidence)
    selection = store.resolve("a")
    calls: list[str] = []

    async def transcribe(audio: list[bytes], *, sample_rate: int, backend: Backend, device_id: str) -> str:
        assert sample_rate == 16000 and backend == selection.stt and device_id == "a"
        assert max(map(abs, memoryview(b"".join(audio)).cast("h"))) > 500
        calls.append("STT")
        return "Browser question"

    async def answer(self, turn_ctx):
        assert (turn_ctx.agent_id, turn_ctx.device_id, turn_ctx.text) == ("agent", "a", "Browser question")
        assert turn_ctx.is_current()
        calls.append("Agent")
        yield AgentDelta(text="Browser reply.", is_final=True, run_id="vauxr-support")

    async def synthesize(text: str, *, selection: speech.Selection, **kwargs: object) -> AsyncIterator[bytes]:
        assert text == "Browser reply." and selection.tts.id == "piper"
        calls.append("TTS")
        yield tone(22050, 8820)

    def tone(rate: int, count: int) -> bytes:
        return struct.pack(f"<{count}h", *(
            int(9000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(count)
        ))

    monkeypatch.setattr(VauxrSupportAgent, "answer", answer)
    monkeypatch.setattr(realtime_speech, "transcribe", transcribe)
    monkeypatch.setattr(realtime_speech, "synthesize", synthesize)
    remote = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    heard = asyncio.Event()
    receiver: asyncio.Task[None] | None = None

    class Microphone(AudioStreamTrack):
        remaining = 0

        async def recv(self) -> AudioFrame:
            frame = await super().recv()
            if self.remaining:
                self.remaining -= 1
                frame.planes[0].update(tone(frame.sample_rate, frame.samples))
            return frame

    mic = Microphone()
    remote.addTrack(mic)
    channel = remote.createDataChannel("chat")

    @channel.on("open")
    def ping() -> None:
        channel.send("ping")

    @remote.on("track")
    def on_track(track: MediaStreamTrack) -> None:
        nonlocal receiver

        async def consume() -> None:
            while True:
                pcm = (await track.recv()).to_ndarray().astype("int32")
                if abs(pcm).max() > 100:
                    heard.set()

        receiver = asyncio.create_task(consume())

    app = make_app()
    manager._request_handler().update_ice_servers([])
    try:
        async with (
            TestClient(TestServer(app)) as client,
            client.ws_connect("/device", headers=TRANSPORT_HEADERS) as ws,
        ):
            await ws.send_json({"type": "hello", "device_id": "a", "token": "speech-test",
                                "caps": ["ws", "webrtc"]})
            assert (await ws.receive_json(timeout=2))["type"] == "hello"
            await ws.send_json({"type": "realtime.start", "mode": mode, "startup_id": 23})
            assert await ws.receive_json(timeout=2) == {"type": "realtime.armed", "startup_id": 23}
            assert "a" not in manager._startups and "a" not in manager._live_devices
            await remote.setLocalDescription(await remote.createOffer())
            offer = {"device_id": "a", "sdp": remote.localDescription.sdp, "type": "offer", "startup_id": 23}
            headers = {**TRANSPORT_HEADERS, "Authorization": "Bearer speech-test"}
            stale = await client.post("/device/webrtc/offer", headers=headers, json={**offer, "startup_id": 22})
            assert stale.status == 409
            other = await client.post("/device/webrtc/offer", json=offer, headers={
                **headers, "Authorization": "Bearer other-test",
            })
            assert other.status == 403
            response = await client.post("/device/webrtc/offer", headers=headers, json=offer)
            assert response.status == 200, await response.text()
            answer = await response.json()
            await remote.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            assert (await ws.receive_json(timeout=5))["type"] == "realtime.ready"
            # Keep Pipecat's WebRTC writer live across VAD's trailing quiet window.
            async def keepalive() -> None:
                while True:
                    if channel.readyState == "open":
                        channel.send("ping")
                    await asyncio.sleep(.3)

            keep = asyncio.create_task(keepalive())
            try:
                mic.remaining = 45
                messages = {}
                async with asyncio.timeout(10):
                    while "audio.end" not in messages or "transcript.reply" not in messages:
                        event = await ws.receive_json()
                        messages[event["type"]] = event
                    await heard.wait()
                assert calls == ["STT", "Agent", "TTS"]
                assert messages["transcript"]["text"] == "Browser question"
                assert messages["transcript.reply"]["text"] == "Browser reply."
                assert {"speech.start", "audio.start"} <= messages.keys()
                # A fresh authenticated socket must not inherit the old SDP arm.
                async with client.ws_connect("/device", headers=TRANSPORT_HEADERS) as replacement:
                    await replacement.send_json({"type": "hello", "device_id": "a", "token": "speech-test"})
                    assert (await replacement.receive_json(timeout=2))["type"] == "hello"
                    denied = await client.post("/device/webrtc/offer", headers=headers, json=offer)
                    assert denied.status == 403
                    assert manager._sessions["a"]._turns_suppressed()
            finally:
                keep.cancel()
                await asyncio.gather(keep, return_exceptions=True)
    finally:
        if receiver is not None:
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
        await remote.close()
        await manager.stop_all()
        registry.reset()


async def test_pipeline_webrtc_speech_start_uses_device_wire_contract(store, monkeypatch):
    import pipecat.pipeline.pipeline as pipeline_module
    from pipecat.frames.frames import VADUserStartedSpeakingFrame
    from pipecat.processors.frame_processor import FrameDirection
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

    import vauxr.devices.registry as registry
    import vauxr.realtime.session as realtime_session
    from vauxr.realtime.speech import SpeechSTTService

    processors = []

    class Captured(Exception):
        pass

    def capture(items):
        processors.extend(items)
        raise Captured

    monkeypatch.setattr(pipeline_module, "Pipeline", capture)
    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    ws = SimpleNamespace(closed=False, send_str=AsyncMock())
    registry.register("a", ws=ws)
    session = realtime_session.RealtimeSession("a", object())
    manager._sessions["a"] = session
    connection = SmallWebRTCConnection(ice_servers=[])
    try:
        with pytest.raises(Captured):
            await session.start(connection)
        stt = next(p for p in processors if isinstance(p, SpeechSTTService))
        stt.push_frame = AsyncMock()
        await stt.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        messages = [json.loads(call.args[0]) for call in ws.send_str.call_args_list]
        assert {"type": "speech.start"} in messages
        assert not any(m["type"] == "vauxr.speech.store.start" for m in messages)
        assert session._turn_active
    finally:
        await connection._pc.close()
        registry.unregister("a")


@pytest.mark.parametrize("mode", ["playing", "idle", "processing", "disabled", "paused"])
async def test_pipeline_webrtc_audio_gate_precedes_snapshot_interrupt_and_transcript(
    store, monkeypatch, mode: str,
) -> None:
    pytest.importorskip("pipecat")
    from importlib.metadata import version

    import pipecat.pipeline.pipeline as pipeline_module
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        DataFrame,
        Frame,
        InputAudioRawFrame,
        InterruptionFrame,
        LLMContextFrame,
        VADUserStartedSpeakingFrame,
    )
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineParams, PipelineTask
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

    import vauxr.devices.registry as registry
    import vauxr.realtime.session as realtime_session
    from vauxr.realtime import speech as realtime_speech
    from vauxr.realtime.llm import AgentLLMService

    assert version("pipecat-ai") == "1.9.0"
    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "_manager", manager)
    monkeypatch.setattr(registry, "get_config_for", lambda _: {"barge_in": mode != "disabled"})
    events: list[str] = []
    selected = store.resolve("a")

    def resolve(device_id: str) -> speech.Selection:
        events.append("snapshot")
        return store.resolve(device_id)

    heard = "stop please" if mode == "playing" else "yes"

    async def transcribe(audio: list[bytes], *, sample_rate: int, backend: Backend, device_id: str) -> str:
        assert sample_rate == 16000 and device_id == "a"
        assert backend == selected.stt
        assert any(any(chunk) for chunk in audio)
        events.append("STT")
        return heard

    monkeypatch.setattr(realtime_session, "resolve", resolve)
    monkeypatch.setattr(realtime_speech, "transcribe", transcribe)

    class Captured(Exception):
        pass

    processors: list[FrameProcessor] = []

    def capture(items: list[FrameProcessor]) -> None:
        processors.extend(items)
        raise Captured

    session = realtime_session.RealtimeSession("a", object())
    manager._sessions["a"] = session
    ws = SimpleNamespace(closed=False)

    playback = asyncio.Event()

    async def send_str(data: str) -> None:
        kind = json.loads(data)["type"]
        events.append(kind)
        if kind == "audio.start":
            playback.set()

    ws.send_str = send_str
    registry.register("a", ws=ws)
    connection = SmallWebRTCConnection(ice_servers=[])
    try:
        with monkeypatch.context() as patch:
            patch.setattr(pipeline_module, "Pipeline", capture)
            with pytest.raises(Captured):
                await session.start(connection)
        analyzer = session._vad_analyzer
        assert analyzer.params.model_dump() == {
            "confidence": 0.6, "start_secs": 0.4, "stop_secs": 2.0, "min_volume": 0.1,
        }
        # Substitute only acoustic scores. Pipecat still counts actual PCM
        # windows, emits boundaries, buffers audio and dispatches batch STT.
        monkeypatch.setattr(analyzer, "voice_confidence", lambda pcm: pcm[0] / 100)
        monkeypatch.setattr(analyzer, "_get_smoothed_volume", lambda pcm: pcm[1] / 100)

        barrier = asyncio.Event()
        interrupted = asyncio.Event()
        context_ready = asyncio.Event()

        class Barrier(DataFrame):
            pass

        class Probe(FrameProcessor):
            async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
                await super().process_frame(frame, direction)
                if isinstance(frame, Barrier):
                    barrier.set()
                elif isinstance(frame, InterruptionFrame):
                    events.append("interruption")
                    interrupted.set()
                elif isinstance(frame, LLMContextFrame):
                    assert frame.context.get_messages()[-1]["content"] == heard
                    events.append("context")
                    context_ready.set()
                await self.push_frame(frame, direction)

        probe = Probe()
        llm_index = next(i for i, p in enumerate(processors) if isinstance(p, AgentLLMService))
        # Leave StartupInput → mic gate → VAD → STT → control tap → real
        # aggregator linked as in production; omit only the external endpoints.
        task = PipelineTask(
            pipeline_module.Pipeline([*processors[1:llm_index], probe]),
            params=PipelineParams(audio_in_sample_rate=16000),
        )
        runner = asyncio.create_task(PipelineRunner(handle_sigint=False).run(task))

        async def send_pcm(*windows: tuple[int, int, int]) -> None:
            barrier.clear()
            for confidence, volume, count in windows:
                for _ in range(count):
                    await task.queue_frame(InputAudioRawFrame(bytes((confidence, volume)) * 512, 16000, 1))
            await task.queue_frame(Barrier())
            await asyncio.wait_for(barrier.wait(), 2)

        try:
            if mode in {"playing", "disabled"}:
                await send_pcm()  # Ensure the pipeline is live before sending feedback upstream.
                await probe.push_frame(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
                await asyncio.wait_for(playback.wait(), 2)
                assert analyzer.params.model_dump() == (
                    {"confidence": 0.85, "start_secs": 0.6, "stop_secs": 2.0, "min_volume": 0.45}
                    if mode == "playing" else
                    {"confidence": 0.6, "start_secs": 0.4, "stop_secs": 2.0, "min_volume": 0.1}
                )
                assert events == ["audio.start"]
                events.clear()
            elif mode == "paused":
                session.set_mic_paused(True)
            elif mode == "processing":
                session._awaiting_reply = True

            if mode == "playing":
                # Fail each playback criterion independently, including a
                # .512 s bump that would have cleared the old onset.
                await send_pcm((99, 60, 16), (0, 0, 1), (82, 60, 22), (99, 42, 22))
                assert not events
            await send_pcm((99, 60, 22))
            if mode not in {"playing", "idle"}:
                await send_pcm((0, 0, 64))
                assert not events
                assert not interrupted.is_set()
                # A queued onset can reach the controller after a pause or
                # PROCESSING transition. Exercise the production strategy too.
                stt = next(p for p in processors if isinstance(p, realtime_speech.SpeechSTTService))
                await stt.push_frame(VADUserStartedSpeakingFrame())
                await send_pcm()
                assert not interrupted.is_set()
                return

            await asyncio.wait_for(interrupted.wait(), 2)
            assert events == ["snapshot", "speech.start", "interruption"]
            store.update({"stt_backend": "parakeet"})
            await send_pcm((0, 0, 64))
            await asyncio.wait_for(context_ready.wait(), 2)
            assert events == ["snapshot", "speech.start", "interruption", "STT", "transcript", "context"]
        finally:
            await task.cancel()
            await asyncio.wait_for(runner, 2)
    finally:
        registry.unregister("a")
        await connection._pc.close()
