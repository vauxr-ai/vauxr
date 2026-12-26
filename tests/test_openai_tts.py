"""OpenAI Pipeline-mode TTS adapter against a local fake speech API; no paid calls."""

import asyncio
import struct
import urllib.parse

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import vauxr.plugins.speech.openai.client as openai_tts
import vauxr.speech.store as speech
from vauxr import config
from vauxr.speech.catalog import load_backends, validate_backend
from vauxr.speech.store import Backend, SpeechStore
from vauxr.speech.tts import synthesize

PCM = struct.pack("<2400h", *([1000, -1000] * 1200))  # 100 ms at 24 kHz


@pytest.fixture
async def fake_openai():
    state = {"requests": [], "status": 200, "model_status": 200}

    async def speech_route(request):
        state["requests"].append({"auth": request.headers.get("Authorization"),
                                  "body": await request.json()})
        if state["status"] != 200:
            return web.json_response({"error": {"message": "bad"}}, status=state["status"])
        response = web.StreamResponse()
        await response.prepare(request)
        # Odd-sized chunks: adapter must realign to whole 16-bit samples.
        for start in range(0, len(PCM), 1001):
            await response.write(PCM[start:start + 1001])
        await response.write_eof()
        return response

    async def model_route(request):
        state["auth"] = request.headers.get("Authorization")
        return web.json_response({"id": request.match_info["model"]}, status=state["model_status"])

    app = web.Application()
    app.router.add_post("/v1/audio/speech", speech_route)
    app.router.add_get("/v1/models/{model}", model_route)
    server = TestServer(app)
    await server.start_server()
    backend = Backend("openai-tts", "tts", "openai", "gpt-4o-mini-tts", "127.0.0.1", server.port,
                      openai_tts.VOICES)
    validate_backend(backend)
    yield backend, state
    await server.close()


def _selection(backend, voice="marin"):
    return speech.Selection(Backend("whisper", "stt", "wyoming", "m", "127.0.0.1", 1), backend, voice)


async def test_streams_pcm_with_shared_voice_and_resamples(fake_openai, monkeypatch):
    backend, state = fake_openai
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    rates = []
    out = b"".join([c async for c in synthesize("hello", selection=_selection(backend),
                                                 on_sample_rate=rates.append)])
    assert out == PCM and rates == [24000]
    assert state["requests"][0]["auth"] == "Bearer local-test-key"
    assert state["requests"][0]["body"] == {"model": "gpt-4o-mini-tts", "voice": "marin",
                                            "input": "hello", "response_format": "pcm"}

    rates.clear()
    out16 = b"".join([c async for c in synthesize("hello", selection=_selection(backend, "cedar"),
                                                   target_rate=16000, on_sample_rate=rates.append)])
    assert rates == [16000]
    assert abs(len(out16) - len(PCM) * 16000 // 24000) <= 4
    assert state["requests"][1]["body"]["voice"] == "cedar"


async def test_abort_stops_stream_and_errors_surface_without_body(fake_openai, monkeypatch):
    backend, state = fake_openai
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    abort = asyncio.Event()
    chunks = []
    async for chunk in synthesize("hello", selection=_selection(backend), abort_event=abort):
        chunks.append(chunk)
        abort.set()
    assert len(chunks) == 1

    state["status"] = 401
    with pytest.raises(openai_tts.OpenAITTSError) as error:
        async for _ in synthesize("hello", selection=_selection(backend)):
            pass
    assert "401" in str(error.value) and "bad" not in str(error.value)

    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(openai_tts.OpenAITTSError):
        async for _ in synthesize("hello", selection=_selection(backend)):
            pass
    assert len(state["requests"]) == 2  # no request without a credential


async def test_readiness_probe_is_bounded_and_credentialed(fake_openai, monkeypatch):
    backend, state = fake_openai
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert await speech.readiness(backend) == "unavailable"
    assert "auth" not in state
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    assert await speech.readiness(backend) == "ready"
    assert state["auth"] == "Bearer local-test-key"
    state["model_status"] = 404
    assert await speech.readiness(backend) == "unavailable"
    offline = Backend("openai-tts", "tts", "openai", "gpt-4o-mini-tts", "127.0.0.1", 9, openai_tts.VOICES)
    assert await speech.readiness(offline) == "unavailable"


def test_catalog_offers_openai_as_option_with_piper_default(tmp_path, monkeypatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config.reset_config()
    without_key = load_backends(config.get_config())
    assert [b.id for b in without_key if b.kind == "tts"] == ["piper", "kokoro", "openai-tts"]
    assert next(b for b in without_key if b.kind == "realtime").id == "openai-live"

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    config.reset_config()
    backends = load_backends(config.get_config())
    assert backends == without_key
    openai = next(b for b in backends if b.id == "openai-tts")
    assert openai.adapter == "openai" and openai.voices[:2] == ("marin", "cedar")
    parsed_url = urllib.parse.urlparse(openai_tts.base_url(openai))
    assert parsed_url.scheme == "https" and parsed_url.hostname == "api.openai.com"

    store = SpeechStore(tmp_path, backends)
    assert store.resolve().tts.id == "piper"
    store.update({"tts_backend": "openai-tts"}, "living-room")
    chosen = store.resolve("living-room")
    assert (chosen.tts.id, chosen.voice_id) == ("openai-tts", "marin")
    store.update({"voices": {"openai-tts": "cedar"}}, "living-room")
    assert store.resolve("living-room").voice_id == "cedar"
    with pytest.raises(ValueError):
        store.update({"voices": {"openai-tts": "not-a-voice"}}, "living-room")
    assert store.resolve().tts.id == "piper"
    view = store.view("living-room")
    listed = next(b for b in view["backends"] if b["id"] == "openai-tts")
    assert "host" not in listed and listed["voices"][0] == "marin"
    config.reset_config()


async def test_openai_stt_and_dynamic_tts_sample_rate(monkeypatch):
    from vauxr.speech.stt import transcribe

    captured: dict[str, object] = {}

    async def transcriptions_route(request):
        captured["stt_auth"] = request.headers.get("Authorization")
        reader = await request.multipart()
        parts: dict[str, bytes] = {}
        while True:
            part = await reader.next()
            if part is None:
                break
            parts[part.name] = await part.read()
        captured["stt_parts"] = parts
        return web.json_response({"text": "Speak freely. We do not keep a word."})

    async def speech_route(request):
        captured["tts_auth"] = request.headers.get("Authorization")
        captured["tts_body"] = await request.json()
        pcm16k = struct.pack("<1600h", *([800, -800] * 800))  # 100 ms at 16 kHz
        return web.Response(
            body=pcm16k,
            content_type="audio/pcm",
            headers={"X-Audio-Sample-Rate": "16000"},
        )

    async def model_route(request):
        captured["model_auth"] = request.headers.get("Authorization")
        return web.json_response({"id": request.match_info["model"], "object": "model"})

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", transcriptions_route)
    app.router.add_post("/v1/audio/speech", speech_route)
    app.router.add_get("/v1/models/{model}", model_route)
    server = TestServer(app)
    await server.start_server()
    try:
        stt_backend = Backend(
            "hush-stt", "stt", "openai", "whisper-large-v3-turbo", "127.0.0.1", server.port
        )
        tts_backend = Backend(
            "hush-tts",
            "tts",
            "openai",
            "kokoro-82m",
            "127.0.0.1",
            server.port,
            ("af_heart", "nova"),
        )
        validate_backend(stt_backend)
        validate_backend(tts_backend)

        monkeypatch.setenv("HUSH_API_KEY", "hush-dev-local-key")
        assert await speech.readiness(stt_backend) == "ready"
        assert captured["model_auth"] == "Bearer hush-dev-local-key"

        sample_pcm = struct.pack("<1600h", *([500, -500] * 800))
        text = await transcribe([sample_pcm[:801], sample_pcm[801:]], backend=stt_backend)
        assert text == "Speak freely. We do not keep a word."
        assert captured["stt_auth"] == "Bearer hush-dev-local-key"
        stt_parts = captured["stt_parts"]
        assert isinstance(stt_parts, dict)
        assert stt_parts["model"] == b"whisper-large-v3-turbo"
        assert stt_parts["file"][:4] == b"RIFF"
        assert stt_parts["file"][8:12] == b"WAVE"

        # Empty PCM skips network call
        assert await transcribe([b""], backend=stt_backend) == ""

        # Dynamic X-Audio-Sample-Rate (16 kHz) honored by TTS stream
        rates: list[int] = []
        sel = speech.Selection(stt_backend, tts_backend, "nova")
        out = b"".join([c async for c in synthesize("hi", selection=sel, on_sample_rate=rates.append)])
        assert rates == [16000]
        assert len(out) == 3200
        assert captured["tts_auth"] == "Bearer hush-dev-local-key"
    finally:
        await server.close()


async def test_openai_readiness_falls_back_to_models_list_on_404(monkeypatch):
    """OpenAI-compatible gateways like vauxr-hush may expose /v1/models without /v1/models/{id}."""
    app = web.Application()
    app.router.add_get(
        "/v1/models",
        lambda _r: web.json_response(
            {"object": "list", "data": [{"id": "kokoro-82m"}, {"id": "whisper-large-v3-turbo"}]}
        ),
    )
    server = TestServer(app)
    await server.start_server()
    try:
        monkeypatch.setenv("HUSH_API_KEY", "hush-dev-local-key")
        tts = speech.Backend("hush-tts", "tts", "openai", "kokoro-82m", "127.0.0.1", server.port, ("af_heart",))
        missing = speech.Backend("hush-missing", "tts", "openai", "nonexistent", "127.0.0.1", server.port, ("af_heart",))
        assert await speech.readiness(tts) == "ready"
        assert await speech.readiness(missing) == "unavailable"
    finally:
        await server.close()
