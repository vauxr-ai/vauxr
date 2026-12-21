"""Exercise the device Speech API and the real Live startup's gain snapshot."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from vauxr.config import reset_config
from tests.auth_helpers import owner_headers
from tests.test_speech import store  # noqa: F401 - shared speech fixture
from vauxr.speech.store import SpeechStore


KEY = "realtime_output_gain_db"


async def test_device_gain_http_contract(store, monkeypatch):
    import vauxr.web.speech as speech_http
    from vauxr.web.server import make_http_app

    monkeypatch.setenv("REALTIME_OUTPUT_GAIN_DB", "3.5")
    reset_config()
    monkeypatch.setattr(speech_http, "readiness", AsyncMock(return_value="unavailable"))
    async with TestClient(TestServer(make_http_app())) as client:
        path = "/api/devices/a/speech"
        headers = owner_headers(client)
        normal = store.resolve("a")
        assert (await client.patch(path, json={KEY: 0})).status == 401
        response = await client.get(path, headers=headers)
        inherited = (await response.json())["realtime"]["output_gain"]
        assert inherited == {"override_db": None, "effective_db": 3.5, "server_default_db": 3.5,
                             "min_db": -24, "max_db": 12}

        for value in (-24, 12, -1.5, 0):
            response = await client.patch(path, headers=headers, json={KEY: value})
            assert response.status == 200
            body = await response.json()
            assert body["overrides"][KEY] == value
            assert body["realtime"]["output_gain"] == {**inherited, "override_db": value, "effective_db": value}

        persisted = store.path.read_bytes()
        for value in ("0", True, False, float("nan"), float("inf"), float("-inf"), -24.01, 12.01, [], {}, 10**400):
            response = await client.patch(path, headers=headers, json={KEY: value})
            assert response.status == 400
        assert (await client.patch("/api/speech", headers=headers, json={KEY: 0})).status == 400
        assert store.path.read_bytes() == persisted
        restored = SpeechStore(store.path.parent, tuple(store.backends.values()))
        assert restored.realtime_output_gain_db("a") == 0
        assert restored.realtime_output_gain_db("b") == 3.5
        assert restored.resolve("a") == normal

        response = await client.patch(path, headers=headers, json={KEY: None})
        assert response.status == 200
        body = await response.json()
        assert KEY not in body["overrides"]
        assert body["realtime"]["output_gain"] == inherited
        assert SpeechStore(store.path.parent, tuple(store.backends.values())).realtime_output_gain_db("a") == 3.5


async def test_live_start_snapshots_gain_before_bootstrap(store, monkeypatch):
    pytest.importorskip("pipecat")
    from vauxr.realtime import live
    from vauxr.realtime.gain import db_to_linear
    from vauxr.realtime.output_buffer import OutputJitterBuffer

    monkeypatch.setenv("REALTIME_OUTPUT_GAIN_DB", "6")
    reset_config()
    store.update({KEY: 0}, "a")

    async def bootstrap(_):
        # A concurrent edit during network bootstrap is only for the next session.
        store.update({KEY: None}, "a")
        return {}

    monkeypatch.setattr(live, "get_store", lambda: store)
    monkeypatch.setattr(live.agent_registry, "get_for_device",
                        lambda _: SimpleNamespace(type="openclaw", id="agent"))
    import vauxr.speech.catalog as speech_catalog

    service = SimpleNamespace(request=bootstrap, device_activity=None, audio_diagnostics=None)
    adapter = SimpleNamespace(create_pipecat_live_service=lambda **_: service)
    orig_resolve = speech_catalog.resolve_adapter
    monkeypatch.setattr(
        speech_catalog,
        "resolve_adapter",
        lambda kind, name, **kw: ("test", adapter) if kind == "realtime" else orig_resolve(kind, name, **kw),
    )
    monkeypatch.setattr(live, "SmallWebRTCTransport",
                        lambda **_: SimpleNamespace(input=lambda: "input", output=lambda: "output"))
    monkeypatch.setattr(live, "use_receive_only_audio_clock", lambda *_, **__: None)
    monkeypatch.setattr(live, "Pipeline", lambda processors: processors)

    captured = []

    class CapturedPipeline(Exception):
        pass

    def capture(processors, **kwargs):
        captured.append(processors)
        raise CapturedPipeline  # Don't start workers or make any provider connection.

    monkeypatch.setattr(live, "PipelineWorker", capture)
    for expected in (1.0, db_to_linear(6)):
        session = SimpleNamespace(device_id="a", is_physical_live=False, _closed=False, _startup=None)
        with pytest.raises(CapturedPipeline):
            await live.start_live(session, object())
        _, _, llm, gain, buffer, output, _ = captured[-1]
        assert llm is service
        assert isinstance(gain, live.OutputGain) and gain.gain == expected
        assert isinstance(buffer, OutputJitterBuffer)
        assert output == "output"
