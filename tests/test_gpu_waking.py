"""Tests for OpenAI-compatible gpu_waking detection, waking status events, and bounded retries."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web
import pytest
from pipecat.services.openai.live import events as live_events

from vauxr.plugins.speech.openai import client as openai_client
from vauxr.plugins.speech.openai.client import (
    OpenAISTTError,
    OpenAITTSError,
    VoiceEngineWakingError,
)
from vauxr.plugins.speech.openai.live import OpenAILiveService
from vauxr.speech.models import Backend, Selection
from vauxr.plugins.speech.openai.waking import (
    is_gpu_waking_payload,
    parse_retry_after,
)
from vauxr.speech.waking import (
    VOICE_ENGINE_WAKING_MESSAGE,
    VOICE_ENGINE_WAKING_REASON,
    VoiceEngineWakingError as CoreVoiceEngineWakingError,
    bind_waking_context,
    ready_status_event,
    waking_status_event,
)


def _selection(port: int) -> Selection:
    stt = Backend("openai-stt", "stt", "openai", "whisper-1", "127.0.0.1", port)
    tts = Backend("openai-tts", "tts", "openai", "gpt-4o-mini-tts", "127.0.0.1", port, ("marin",))
    return Selection(stt=stt, tts=tts, voice_id="marin")


def _fake_live_session() -> SimpleNamespace:
    return SimpleNamespace(
        _agent_server=SimpleNamespace(realtime_request=AsyncMock()),
        device_id="browser-1",
        agent_id="selected",
        _send_control=AsyncMock(return_value=True),
        _touch_activity=lambda: None,
        close=AsyncMock(),
        is_physical_live=False,
        _startup=None,
        _closed=False,
        _ended_notified=False,
        _mic_paused=False,
        _owns_control=lambda: True,
    )


def test_waking_helpers_parse_bounds_and_never_leak_upstream_details():
    assert parse_retry_after(None, None) == 5.0
    assert parse_retry_after("7", None) == 7.0
    assert parse_retry_after("999", None) == 30.0
    assert parse_retry_after("0.1", None) == 1.0
    assert parse_retry_after("12", 4) == 4.0

    waking, raw_retry = is_gpu_waking_payload(
        {
            "error": {
                "type": "service_unavailable",
                "code": "gpu_waking",
                "message": "EC2 instance i-0deadbeef12345678 starting",
                "retry_after": 6,
            }
        }
    )
    assert waking is True
    assert raw_retry == 6

    assert is_gpu_waking_payload({"error": {"code": "invalid_api_key"}}) == (False, None)
    assert is_gpu_waking_payload({"error": "plain"}) == (False, None)

    evt = waking_status_event(retry_after=5.0)
    assert evt == {
        "type": "voice.status",
        "status": "waking",
        "reason": VOICE_ENGINE_WAKING_REASON,
        "message": VOICE_ENGINE_WAKING_MESSAGE,
        "retry_after": 5.0,
    }
    assert "i-0deadbeef" not in json.dumps(evt)
    assert ready_status_event() == {
        "type": "voice.status",
        "status": "ready",
        "reason": VOICE_ENGINE_WAKING_REASON,
    }


async def _start_http_server(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]
    return runner, port


@pytest.mark.asyncio
async def test_http_tts_gpu_waking_retries_and_emits_status(monkeypatch: pytest.MonkeyPatch):
    calls = 0
    pcm_payload = b"\x01\x00\x02\x00\x03\x00\x04\x00"

    async def speech_handler(_request: web.Request) -> web.StreamResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return web.json_response(
                {
                    "error": {
                        "type": "service_unavailable",
                        "code": "gpu_waking",
                        "message": "Instance i-0123456789abcdef0 waking",
                    }
                },
                status=503,
                headers={"Retry-After": "2"},
            )
        return web.Response(
            body=pcm_payload,
            status=200,
            headers={"X-Audio-Sample-Rate": "24000"},
        )

    app = web.Application()
    app.router.add_post("/v1/audio/speech", speech_handler)
    runner, port = await _start_http_server(app)
    sleeps: list[float] = []

    async def fake_sleep(delay: float, abort: asyncio.Event | None = None) -> bool:
        sleeps.append(delay)
        return not (abort is not None and abort.is_set())

    monkeypatch.setattr(openai_client, "sleep_or_abort", fake_sleep)
    waking_events: list[float] = []
    try:
        chunks = [
            chunk
            async for chunk in openai_client.synthesize(
                "Hello there",
                selection=_selection(port),
                api_key_override="test-key",
                on_waking=lambda delay: waking_events.append(delay),
            )
        ]
    finally:
        await runner.cleanup()

    assert calls == 2
    assert waking_events == [2.0]
    assert sleeps == [2.0]
    assert b"".join(chunks) == pcm_payload


@pytest.mark.asyncio
async def test_http_stt_gpu_waking_retries_and_cancels_on_abort(monkeypatch: pytest.MonkeyPatch):
    calls = 0

    async def stt_handler(_request: web.Request) -> web.StreamResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return web.json_response(
                {
                    "error": {
                        "code": "gpu_waking",
                        "message": "Waking GPU i-0secret999",
                        "retry_after": 3,
                    }
                },
                status=503,
            )
        return web.json_response({"text": "good morning"}, status=200)

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", stt_handler)
    runner, port = await _start_http_server(app)
    sleeps: list[float] = []

    async def fake_sleep(delay: float, abort: asyncio.Event | None = None) -> bool:
        sleeps.append(delay)
        return not (abort is not None and abort.is_set())

    monkeypatch.setattr(openai_client, "sleep_or_abort", fake_sleep)
    waking_events: list[float] = []
    pcm = b"\x00\x01" * 1600
    sel = _selection(port)
    try:
        with bind_waking_context(lambda delay: waking_events.append(delay)):
            text = await openai_client.transcribe(
                [pcm],
                backend=sel.stt,
                api_key_override="test-key",
            )
        assert text == "good morning"
        assert calls == 2
        assert waking_events == [3.0]
        assert sleeps == [3.0]

        # Now verify abort cancels waking wait immediately without retrying.
        calls = 0
        abort = asyncio.Event()

        async def aborting_sleep(delay: float, ev: asyncio.Event | None = None) -> bool:
            assert ev is abort
            abort.set()
            return False

        monkeypatch.setattr(openai_client, "sleep_or_abort", aborting_sleep)
        cancelled_text = await openai_client.transcribe(
            [pcm],
            backend=sel.stt,
            api_key_override="test-key",
            abort_event=abort,
        )
        assert cancelled_text == ""
        assert calls == 1
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_http_gpu_waking_bounded_cap_and_permanent_errors_no_retry(
    monkeypatch: pytest.MonkeyPatch,
):
    waking_calls = 0
    auth_calls = 0

    async def always_waking(_request: web.Request) -> web.StreamResponse:
        nonlocal waking_calls
        waking_calls += 1
        return web.json_response(
            {
                "error": {
                    "code": "gpu_waking",
                    "message": "EC2 i-0internal9999 booting",
                    "retry_after": 2,
                }
            },
            status=503,
        )

    async def auth_error(_request: web.Request) -> web.StreamResponse:
        nonlocal auth_calls
        auth_calls += 1
        return web.json_response(
            {"error": {"code": "invalid_api_key", "message": "bad key"}},
            status=401,
        )

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", always_waking)
    app.router.add_post("/v1/audio/speech", auth_error)
    runner, port = await _start_http_server(app)

    async def fast_sleep(_delay: float, _abort: asyncio.Event | None = None) -> bool:
        return True

    monkeypatch.setattr(openai_client, "sleep_or_abort", fast_sleep)
    sel = _selection(port)
    pcm = b"\x00\x01" * 1600
    try:
        with pytest.raises(VoiceEngineWakingError) as exc_info:
            await openai_client.transcribe(
                [pcm],
                backend=sel.stt,
                api_key_override="test-key",
                max_waking_attempts=3,
            )
        assert waking_calls == 3
        assert str(exc_info.value) == VOICE_ENGINE_WAKING_MESSAGE
        assert "i-0internal9999" not in str(exc_info.value)

        with pytest.raises(OpenAITTSError):
            _ = [
                c
                async for c in openai_client.synthesize(
                    "hello",
                    selection=sel,
                    api_key_override="test-key",
                )
            ]
        assert auth_calls == 1
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_live_ws_gpu_waking_emits_status_and_reconnects_cleanly(
    monkeypatch: pytest.MonkeyPatch,
):
    connections = 0
    started = asyncio.Event()

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        nonlocal connections
        connections += 1
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        msg = await ws.receive_json()
        assert msg["type"] == "session.start"
        if connections == 1:
            await ws.send_json(
                {
                    "type": "error",
                    "error": {
                        "type": "service_unavailable",
                        "code": "gpu_waking",
                        "message": "GPU i-0secretlive123 warming up",
                        "retry_after": 2,
                    },
                }
            )
            await ws.close()
            return ws
        await ws.send_json(
            {
                "type": "session.started",
                "session": {"id": "sess_woke_1", "model": "gpt-live-1"},
            }
        )
        started.set()
        try:
            async for _ in ws:
                pass
        except Exception:  # noqa: BLE001
            pass
        return ws

    app = web.Application()
    app.router.add_get("/v1/live/sessions", ws_handler)
    runner, port = await _start_http_server(app)

    session = _fake_live_session()
    service = OpenAILiveService(
        session=session,
        agent_id="selected",
        settings={"realtime_model": "gpt-live-1", "realtime_voice": "marin"},
        base_url=f"ws://127.0.0.1:{port}/v1/live/sessions",
        auth_headers={},
    )
    service.push_error = AsyncMock()  # type: ignore[method-assign]
    async def _send_start() -> None:
        await service.send_client_event(
            live_events.SessionStartEvent(
                session=live_events.SessionConfig(model="gpt-live-1")
            )
        )

    service._send_session_config = _send_start  # type: ignore[method-assign]
    service.create_task = lambda coro, **_kw: asyncio.create_task(coro)  # type: ignore[method-assign]
    service.cancel_task = AsyncMock()  # type: ignore[method-assign]

    real_sleep = asyncio.sleep
    sleeps: list[float] = []

    async def fast_sleep(delay: float, _abort: asyncio.Event | None = None) -> bool:
        sleeps.append(delay)
        await real_sleep(0)
        return True

    monkeypatch.setattr("vauxr.plugins.speech.openai.live.sleep_or_abort", fast_sleep)

    try:
        await service._connect()
        await service._send_session_config()
        await asyncio.wait_for(started.wait(), timeout=3.0)
        await real_sleep(0.05)

        assert connections == 2
        assert sleeps == [2.0]
        service.push_error.assert_not_called()
        sent = [call.args[0] for call in session._send_control.await_args_list]
        assert any(
            msg.get("type") == "voice.status"
            and msg.get("status") == "waking"
            and msg.get("reason") == VOICE_ENGINE_WAKING_REASON
            and msg.get("message") == VOICE_ENGINE_WAKING_MESSAGE
            and msg.get("retry_after") == 2.0
            for msg in sent
        )
        assert all("i-0secretlive123" not in json.dumps(msg) for msg in sent)
    finally:
        await service.cleanup()
        if service._websocket is not None:
            await service._websocket.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_live_ws_permanent_error_does_not_retry_and_cleanup_cancels_waking():
    session = _fake_live_session()
    service = OpenAILiveService(
        session=session,
        agent_id="selected",
        settings={"realtime_model": "gpt-live-1", "realtime_voice": "marin"},
        base_url="ws://127.0.0.1:1/v1/live/sessions",
        auth_headers={},
    )
    service.push_error = AsyncMock()  # type: ignore[method-assign]
    service._connect = AsyncMock()  # type: ignore[method-assign]

    # Permanent auth error must go straight to push_error, never emit waking.
    auth_evt = live_events.ErrorEvent(
        type="error",
        error=live_events.ErrorDetails(
            type="authentication_error",
            code="invalid_api_key",
            message="Incorrect API key",
        ),
    )
    await service._handle_server_event(auth_evt)
    service.push_error.assert_awaited_once()
    session._send_control.assert_not_awaited()

    # Waking error schedules a retry task that cleanup() cancels cleanly.
    service.push_error.reset_mock()
    waking_evt = live_events.ErrorEvent(
        type="error",
        error=live_events.ErrorDetails(
            type="service_unavailable",
            code="gpu_waking",
            message="warming up",
            retry_after=10,
        ),
    )
    await service._handle_server_event(waking_evt)
    assert service._waking_retry_task is not None
    assert not service._waking_retry_task.done()
    await service.cleanup()
    assert service._waking_retry_task is None
    service._connect.assert_not_awaited()
    service.push_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_live_ws_http_503_handshake_gpu_waking_retries_and_connects(
    monkeypatch: pytest.MonkeyPatch,
):
    connections = 0
    started = asyncio.Event()

    async def ws_handler(request: web.Request) -> web.StreamResponse:
        nonlocal connections
        connections += 1
        if connections == 1:
            return web.json_response(
                {
                    "error": {
                        "type": "service_unavailable",
                        "code": "gpu_waking",
                        "message": "Instance i-0handshake123 starting",
                    }
                },
                status=503,
                headers={"Retry-After": "4"},
            )
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        msg = await ws.receive_json()
        assert msg["type"] == "session.start"
        await ws.send_json(
            {
                "type": "session.started",
                "session": {"id": "sess_woke_2", "model": "gpt-live-1"},
            }
        )
        started.set()
        try:
            async for _ in ws:
                pass
        except Exception:  # noqa: BLE001
            pass
        return ws

    app = web.Application()
    app.router.add_get("/v1/live/sessions", ws_handler)
    runner, port = await _start_http_server(app)

    session = _fake_live_session()
    service = OpenAILiveService(
        session=session,
        agent_id="selected",
        settings={"realtime_model": "gpt-live-1", "realtime_voice": "marin"},
        base_url=f"ws://127.0.0.1:{port}/v1/live/sessions",
        auth_headers={},
    )
    service.push_error = AsyncMock()  # type: ignore[method-assign]

    async def _send_start() -> None:
        await service.send_client_event(
            live_events.SessionStartEvent(
                session=live_events.SessionConfig(model="gpt-live-1")
            )
        )

    service._send_session_config = _send_start  # type: ignore[method-assign]
    service.create_task = lambda coro, **_kw: asyncio.create_task(coro)  # type: ignore[method-assign]
    service.cancel_task = AsyncMock()  # type: ignore[method-assign]

    real_sleep = asyncio.sleep
    sleeps: list[float] = []

    async def fast_sleep(delay: float, _abort: asyncio.Event | None = None) -> bool:
        sleeps.append(delay)
        await real_sleep(0)
        return True

    monkeypatch.setattr("vauxr.plugins.speech.openai.live.sleep_or_abort", fast_sleep)

    try:
        await service._connect()
        await asyncio.wait_for(started.wait(), timeout=3.0)
        await real_sleep(0.05)

        assert connections == 2
        assert sleeps == [4.0]
        service.push_error.assert_not_called()
        sent = [call.args[0] for call in session._send_control.await_args_list]
        assert any(
            msg.get("type") == "voice.status"
            and msg.get("status") == "waking"
            and msg.get("reason") == VOICE_ENGINE_WAKING_REASON
            and msg.get("message") == VOICE_ENGINE_WAKING_MESSAGE
            and msg.get("retry_after") == 4.0
            for msg in sent
        )
        assert all("i-0handshake123" not in json.dumps(msg) for msg in sent)
    finally:
        await service.cleanup()
        if service._websocket is not None:
            await service._websocket.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_pipeline_synthesize_emits_waking_and_ready_status(monkeypatch: pytest.MonkeyPatch):
    from vauxr import pipeline
    from vauxr.speech.waking import notify_waking

    sent_texts: list[dict[str, object]] = []
    sent_binaries: list[bytes] = []

    class FakeWS:
        closed = False

        async def send_str(self, data: str) -> None:
            sent_texts.append(json.loads(data))

        async def send_bytes(self, data: bytes) -> None:
            sent_binaries.append(data)

    async def fake_synthesize(*_args, **_kwargs):
        await notify_waking(5.0)
        yield b"\x01\x00\x02\x00"

    monkeypatch.setattr(pipeline, "synthesize", fake_synthesize)
    ws = FakeWS()
    abort = asyncio.Event()
    await pipeline._synthesize_and_send(ws, "dev-1", "hi", abort, None)

    assert any(
        msg.get("type") == "voice.status"
        and msg.get("status") == "waking"
        and msg.get("reason") == VOICE_ENGINE_WAKING_REASON
        and msg.get("message") == VOICE_ENGINE_WAKING_MESSAGE
        for msg in sent_texts
    )
    assert any(
        msg.get("type") == "voice.status"
        and msg.get("status") == "ready"
        and msg.get("reason") == VOICE_ENGINE_WAKING_REASON
        for msg in sent_texts
    )
    assert len(sent_binaries) == 1


async def test_modular_pipeline_error_surfaces_permanent_404_and_closes_webrtc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Permanent 404/401/waking-timeout errors emit fatal control error and close WebRTC."""
    from vauxr.realtime.session import RealtimeSession
    from vauxr.realtime.speech import _speech_error_frame

    assert issubclass(VoiceEngineWakingError, CoreVoiceEngineWakingError)

    for err, expected_code in (
        (OpenAISTTError("not found", status_code=404), "SPEECH_STT_NOT_FOUND"),
        (OpenAISTTError("unauthorized", status_code=401), "SPEECH_STT_AUTH_ERROR"),
        (VoiceEngineWakingError(retry_after=5.0), "VOICE_ENGINE_WAKING_TIMEOUT"),
    ):
        session = RealtimeSession("dev-fatal", SimpleNamespace())
        sent: list[dict] = []
        closed = asyncio.Event()

        async def _send(msg: dict) -> bool:
            sent.append(msg)
            return True

        async def _close() -> None:
            closed.set()

        monkeypatch.setattr(session, "_send_control", _send)
        monkeypatch.setattr(session, "close", _close)

        frame = _speech_error_frame("STT", err)
        await session._handle_pipeline_error(frame)
        await asyncio.wait_for(closed.wait(), timeout=0.5)

        assert len(sent) == 1
        assert sent[0]["type"] == "error"
        assert sent[0]["code"] == expected_code
        assert sent[0]["fatal"] is True


async def test_modular_pipeline_error_surfaces_transient_502_without_closing_webrtc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient 502/503 errors surface to UI while keeping the WebRTC session alive."""
    from vauxr.realtime.session import RealtimeSession
    from vauxr.realtime.speech import _speech_error_frame

    session = RealtimeSession("dev-transient", SimpleNamespace())
    sent: list[dict] = []
    close_calls = 0

    async def _send(msg: dict) -> bool:
        sent.append(msg)
        return True

    async def _close() -> None:
        nonlocal close_calls
        close_calls += 1

    monkeypatch.setattr(session, "_send_control", _send)
    monkeypatch.setattr(session, "close", _close)
    session._turn_active = True
    session._awaiting_reply = True

    frame = _speech_error_frame("STT", OpenAISTTError("bad gateway", status_code=502))
    await session._handle_pipeline_error(frame)
    await asyncio.sleep(0.05)

    assert close_calls == 0
    assert session._turn_active is False
    assert session._awaiting_reply is False
    assert len(sent) == 1
    assert sent[0]["type"] == "error"
    assert sent[0]["code"] == "SPEECH_STT_UNAVAILABLE"
    assert sent[0]["fatal"] is False
    assert "502" in sent[0]["message"]


async def test_waking_gates_stray_vad_and_delivers_saved_pre_wake_utterance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While waking, server suppresses new VAD starts so _segment_id is not bumped
    and the saved pre-wake utterance is still transcribed & emitted once ready.
    """
    from pipecat.frames.frames import (
        TranscriptionFrame,
        VADUserStartedSpeakingFrame,
        VADUserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection
    import vauxr.realtime.speech as realtime_speech
    from vauxr.realtime.session import RealtimeSession
    from vauxr.realtime.speech import SpeechSTTService
    from vauxr.speech.waking import notify_waking

    session = RealtimeSession("dev-waking-gate", SimpleNamespace())
    stt = SpeechSTTService(
        selection=lambda: _selection(1),
        device_id="dev-waking-gate",
        admit_segment=lambda: asyncio.sleep(0, result=not session._turns_suppressed()),
        on_waking_change=session._set_voice_waking,
    )
    stt._sample_rate = 16000
    monkeypatch.setattr(stt, "push_frame", AsyncMock())
    monkeypatch.setattr(realtime_speech, "_send_device_status", AsyncMock())

    # Capture original pre-wake utterance segment (segment_id == 1)
    assert await stt._admit_segment() is True
    await stt.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    assert stt._segment_id == 1
    stt._queued_selections.append((stt._segment_id, _selection(1)))

    woke_gate = asyncio.Event()
    release_wake = asyncio.Event()

    async def _slow_waking_transcribe(*_args, **_kwargs) -> str:
        await notify_waking(5.0)
        woke_gate.set()
        await release_wake.wait()
        return "Hello from before waking"

    monkeypatch.setattr(realtime_speech, "transcribe", _slow_waking_transcribe)

    audio = b"\x00\x01" * int(0.6 * 16000)

    async def _collect():
        return [f async for f in stt.run_stt(audio)]

    run_task = asyncio.create_task(_collect())
    await asyncio.wait_for(woke_gate.wait(), timeout=1.0)

    # During waking, session suppresses new VAD onsets so stray speech cannot bump _segment_id
    assert session._voice_waking is True
    assert session._turns_suppressed() is True
    await stt.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    assert stt._segment_id == 1

    # GPU finishes waking -> original pre-wake utterance is emitted and waking gate clears
    release_wake.set()
    frames = await asyncio.wait_for(run_task, timeout=1.0)
    assert any(
        isinstance(f, TranscriptionFrame) and f.text == "Hello from before waking"
        for f in frames
    )
    assert session._voice_waking is False
    assert session._turns_suppressed() is False


async def test_slow_waking_speech_tts_does_not_trip_3s_no_audio_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SpeechTTSService must not prematurely fire Pipecat's 3s 'completed with no audio' timeout during slow/waking synthesis."""
    from pipecat.clocks.system_clock import SystemClock
    from pipecat.frames.frames import (
        ErrorFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
        StartFrame,
        TTSAudioRawFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
    from pipecat.utils.asyncio.task_manager import TaskManager
    import vauxr.realtime.speech as realtime_speech
    from vauxr.realtime.speech import SpeechTTSService
    from vauxr.speech.waking import notify_waking

    tts = SpeechTTSService(selection=lambda: _selection(1), device_id="dev-slow-tts")
    assert tts._stop_frame_timeout_s >= 240.0

    async def _slow_synthesize(*_args, **kwargs):
        await notify_waking(5.0)
        await asyncio.sleep(3.2)
        on_rate = kwargs.get("on_sample_rate")
        if on_rate:
            on_rate(24000)
        yield b"\x01\x02" * 480

    monkeypatch.setattr(realtime_speech, "synthesize", _slow_synthesize)
    monkeypatch.setattr(realtime_speech, "_send_device_status", AsyncMock())

    tm = TaskManager()
    await tts.setup(FrameProcessorSetup(clock=SystemClock(), task_manager=tm, pipeline_worker=None))
    pushed: list[object] = []

    async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
        pushed.append(frame)

    monkeypatch.setattr(tts, "push_frame", _capture)
    await tts.process_frame(StartFrame(), FrameDirection.DOWNSTREAM)
    await tts.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
    await tts.process_frame(LLMTextFrame("Hello after waking."), FrameDirection.DOWNSTREAM)
    await tts.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

    # Give the audio context consumer a moment to drain the yielded PCM frame
    await asyncio.sleep(0.1)
    await tts.cleanup()

    assert not [f for f in pushed if isinstance(f, ErrorFrame)]
    assert any(isinstance(f, TTSAudioRawFrame) for f in pushed)



