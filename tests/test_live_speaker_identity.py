"""Focused unit tests for silent speaker identity updates to OpenAI-compatible Live S2S backends."""

from __future__ import annotations

import asyncio
import json
import math
import struct
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.services.openai.live import events as live_events
from pipecat.workers.runner import WorkerRunner
from websockets.asyncio.server import serve

from vauxr.config import EnvVars, reset_config
from vauxr.humans import embedder as human_embedder
from vauxr.humans import store as human_store
from vauxr.humans.identifier import (
    ActiveHuman,
    IdentificationResult,
    IdentifiedHuman,
    reset_human_identifier,
)
from vauxr.plugins.speech.openai.live import OpenAILiveService


def _make_session(device_id: str = "dev-living-room") -> SimpleNamespace:
    return SimpleNamespace(
        _agent_server=SimpleNamespace(realtime_request=AsyncMock(return_value={})),
        device_id=device_id,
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


def _make_service(
    monkeypatch: pytest.MonkeyPatch,
    *,
    device_id: str = "dev-living-room",
    connected: bool = True,
) -> tuple[OpenAILiveService, list[live_events.ClientEvent], SimpleNamespace]:
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    session = _make_session(device_id=device_id)
    service = OpenAILiveService(
        session,
        "selected",
        {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"},
    )
    sent: list[live_events.ClientEvent] = []

    async def capture(event: live_events.ClientEvent) -> None:
        sent.append(event)

    service.send_client_event = capture  # type: ignore[method-assign]
    if connected:
        service._websocket = object()
        service._session_started = True
        service._session_started_on_connection = True
    return service, sent, session


def _result(
    human_name: str | None,
    active_names: tuple[str, ...] = (),
    *,
    confidence: float = 0.85,
    sticky: bool = False,
) -> IdentificationResult:
    human = (
        IdentifiedHuman(
            id=f"hum_{human_name.lower()}",
            name=human_name,
            confidence=confidence,
            sticky=sticky,
        )
        if human_name is not None
        else None
    )
    active = tuple(
        ActiveHuman(
            id=f"hum_{name.lower()}",
            name=name,
            last_heard_at="2027-01-01T00:00:00Z",
            confidence=confidence,
        )
        for name in active_names
    )
    return IdentificationResult(human=human, active_humans=active)


def _make_sine_pcm16(duration_s: float, sample_rate: int = 16000) -> bytes:
    n = int(round(duration_s * sample_rate))
    samples = [int(12000 * math.sin(2 * math.pi * 440.0 * i / sample_rate)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


@pytest.fixture(autouse=True)
def _isolated_human_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    data_dir.mkdir()
    config_dir.mkdir()
    monkeypatch.setenv(EnvVars.VAUXR_DATA_DIR, str(data_dir))
    monkeypatch.setenv(EnvVars.VAUXR_CONFIG_DIR, str(config_dir))
    monkeypatch.setenv("VAUXR_SPEAKER_AUTO_DOWNLOAD", "0")
    reset_config()
    human_store.reset_for_tests()
    reset_human_identifier()
    human_embedder.set_embedder(None)
    yield
    human_embedder.set_embedder(None)
    reset_human_identifier()
    human_store.reset_for_tests()
    reset_config()


async def test_initial_speaker_identification_sends_silent_instructions_append(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, sent, _session = _make_service(monkeypatch, connected=True)

    pushed = await service.update_speaker_identity(_result("Alice", ("Alice",)))
    assert pushed is True
    assert len(sent) == 1

    event = sent[0]
    assert isinstance(event, live_events.SessionInstructionsAppendEvent)
    payload = event.to_payload()
    assert payload["type"] == "session.instructions.append"
    assert payload["delegation_id"] is None
    assert "Alice" in payload["content"]
    assert all(
        e.type not in ("response.create", "response.cancel", "session.commentary.append")
        for e in sent
    )


async def test_refinement_passes_with_same_speaker_are_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, sent, _session = _make_service(monkeypatch, connected=True)

    # 1.0s early pass
    assert await service.update_speaker_identity(_result("Alice", ("Alice",), confidence=0.62)) is True
    # 2.5s refinement pass (higher confidence, same speaker)
    assert await service.update_speaker_identity(_result("Alice", ("Alice",), confidence=0.81)) is False
    # 5.0s extended pass (sticky flag toggled, same speaker)
    assert (
        await service.update_speaker_identity(
            _result("Alice", ("Alice",), confidence=0.88, sticky=True)
        )
        is False
    )
    assert len(sent) == 1


async def test_speaker_switch_and_active_humans_change_push_updated_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, sent, _session = _make_service(monkeypatch, connected=True)

    assert await service.update_speaker_identity(_result("Alice", ("Alice",))) is True
    assert await service.update_speaker_identity(_result("Bob", ("Bob", "Alice"))) is True
    assert await service.update_speaker_identity(_result("Bob", ("Bob", "Alice"))) is False

    assert len(sent) == 2
    assert isinstance(sent[1], live_events.SessionInstructionsAppendEvent)
    content = sent[1].content
    assert "[Vauxr Voice ID metadata]" in content
    assert "Current speaker: Bob." in content
    assert "Always address Bob by name naturally in conversation." in content
    assert "Alice" in content
    assert "superseding any earlier speaker update" in content


async def test_cleared_or_unknown_state_clears_stale_speaker_and_restores_base_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, sent, _session = _make_service(monkeypatch, connected=True)

    # Initial unknown before any speaker was pushed should not emit noise.
    assert await service.update_speaker_identity(_result(None, ())) is False
    assert sent == []

    # Identify Alice, then clear to unknown.
    assert await service.update_speaker_identity(_result("Alice", ("Alice",))) is True
    assert await service.update_speaker_identity(_result(None, ())) is True
    # Repeated unknown is deduplicated.
    assert await service.update_speaker_identity(_result(None, ())) is False

    assert len(sent) == 2
    assert isinstance(sent[1], live_events.SessionInstructionsAppendEvent)
    assert "unknown" in sent[1].content.lower()
    assert "Alice" not in sent[1].content

    # Base instructions are restored cleanly on a fresh session config after clear.
    service._context = LLMContext(messages=[{"role": "system", "content": "Base live prompt."}])
    await service._send_session_config()
    start_events = [e for e in sent if isinstance(e, live_events.SessionStartEvent)]
    assert len(start_events) == 1
    instructions = start_events[0].session.instructions or ""
    assert instructions.startswith("Base live prompt.")
    assert "[Vauxr Voice ID metadata]" in instructions
    assert "always address them by name naturally in conversation" in instructions
    assert "Alice" not in instructions


async def test_unconnected_or_unstarted_service_noops_and_applies_on_session_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, sent, _session = _make_service(monkeypatch, connected=False)

    # Not connected yet: no exception, no event sent.
    assert await service.update_speaker_identity(_result("Alice", ("Alice",))) is False
    assert sent == []

    # Connected socket but session.started has not arrived yet: still no-op.
    service._websocket = object()
    assert await service.update_speaker_identity(_result("Alice", ("Alice",))) is False
    assert sent == []

    # Once session.started arrives, pending speaker identity is flushed silently.
    await service._handle_evt_session_started(
        live_events.SessionStartedEvent(
            type="session.started",
            session=live_events.SessionResource(id="sess_1"),
        )
    )
    assert len(sent) == 1
    assert isinstance(sent[0], live_events.SessionInstructionsAppendEvent)
    assert "Alice" in sent[0].content

    # Finishing service no-ops without raising.
    service.finishing = True
    assert await service.update_speaker_identity(_result("Bob", ("Bob",))) is False
    assert len(sent) == 1


async def test_speaker_identified_before_session_start_baked_into_start_without_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, sent, _session = _make_service(monkeypatch, connected=False)

    assert await service.update_speaker_identity(_result("Alice", ("Alice",))) is False
    service._context = LLMContext(messages=[{"role": "system", "content": "Base live prompt."}])
    service._websocket = object()
    await service._send_session_config()

    assert len(sent) == 1
    assert isinstance(sent[0], live_events.SessionStartEvent)
    assert sent[0].session.instructions is not None
    assert sent[0].session.instructions.startswith("Base live prompt.")
    assert "Alice" in sent[0].session.instructions

    # When session.started arrives with no speaker change, no duplicate append is sent.
    await service._handle_evt_session_started(
        live_events.SessionStartedEvent(
            type="session.started",
            session=live_events.SessionResource(id="sess_2"),
        )
    )
    assert len(sent) == 1


async def test_live_tap_delivers_control_event_and_deduplicated_wire_speaker_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])

    class _FakeEmbedder:
        def is_ready(self) -> bool:
            return True

        def embed_pcm16(
            self, pcm16: bytes, sample_rate: int = 16000, *, allow_download: bool = False
        ) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

    human_embedder.set_embedder(_FakeEmbedder())

    wire: list[dict[str, object]] = []
    started = asyncio.Event()
    speaker_appended = asyncio.Event()

    async def provider(ws: object) -> None:
        async for raw in ws:  # type: ignore[attr-defined]
            evt = json.loads(raw)
            wire.append(evt)
            if evt["type"] == "session.start":
                payload = json.dumps({"type": "session.started", "session": {"id": "wire"}})
                await ws.send(payload)  # type: ignore[attr-defined]
                started.set()
            elif evt["type"] == "session.instructions.append":
                speaker_appended.set()

    async with serve(provider, "127.0.0.1", 0) as server:
        session = _make_session(device_id="dev-wire")
        service = OpenAILiveService(
            session,
            "selected",
            {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"},
            base_url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}",
        )
        context = LLMContext(messages=[{"role": "system", "content": "Live base."}])
        user, assistant = LLMContextAggregatorPair(context)
        worker = PipelineWorker(
            Pipeline([user, service, assistant]),
            enable_rtvi=False,
            params=PipelineParams(audio_in_sample_rate=24000, audio_out_sample_rate=24000),
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        running = asyncio.create_task(runner.run())
        try:
            await worker.queue_frame(LLMRunFrame())
            await asyncio.wait_for(started.wait(), timeout=5.0)
            # Wait for client receive loop to process session.started.
            async with asyncio.timeout(5.0):
                while not service._session_started:
                    await asyncio.sleep(0.01)

            # Feed 3.0s of speech (triggers both 1.0s early pass and 2.5s refinement pass).
            chunk = _make_sine_pcm16(0.5, sample_rate=16000)
            for _ in range(6):
                service.human_identifier_tap.feed_audio(chunk, 16000, 1)
                if service.human_identifier_tap._task is not None:
                    await service.human_identifier_tap._task

            await asyncio.wait_for(speaker_appended.wait(), timeout=5.0)
            if service.human_identifier_tap._task is not None:
                await service.human_identifier_tap._task

            # UI received human.identified control events for both passes.
            human_controls = [
                call.args[0]
                for call in session._send_control.call_args_list
                if call.args[0].get("type") == "human.identified"
            ]
            assert len(human_controls) == 2
            assert all(c["human"]["name"] == "Alice" for c in human_controls)

            # Live S2S backend received exactly ONE deduplicated silent session.instructions.append.
            appends = [e for e in wire if e["type"] == "session.instructions.append"]
            assert len(appends) == 1
            assert appends[0]["delegation_id"] is None
            assert "Alice" in str(appends[0]["content"])
            assert not any(
                e["type"] in ("session.commentary.append", "response.create")
                for e in wire
            )
        finally:
            await runner.cancel()
            await asyncio.wait_for(running, timeout=5.0)


@pytest.mark.asyncio
async def test_share_human_identity_false_suppresses_prestart_and_append_but_keeps_local_ui(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When realtime_share_human_identity is False, Live S2S gets no speaker notes but UI still updates."""
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])

    class _FakeEmbedder:
        def is_ready(self) -> bool:
            return True

        def embed_pcm16(
            self, pcm16: bytes, sample_rate: int = 16000, *, allow_download: bool = False
        ) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

    human_embedder.set_embedder(_FakeEmbedder())

    # Pre-seed sticky speaker state before constructing OpenAILiveService.
    from vauxr.humans.identifier import get_human_identifier

    get_human_identifier().identify_pcm("dev-private", _make_sine_pcm16(1.2), 16000)

    session = _make_session(device_id="dev-private")
    service = OpenAILiveService(
        session,
        "selected",
        {
            "realtime_model": "custom-live-s2s",
            "realtime_voice": "cedar",
            "realtime_share_human_identity": False,
        },
    )
    sent: list[live_events.ClientEvent] = []

    async def capture(event: live_events.ClientEvent) -> None:
        sent.append(event)

    service.send_client_event = capture  # type: ignore[method-assign]
    service._websocket = object()
    service._session_started = True
    service._session_started_on_connection = True

    # Pre-start session.start must NOT contain speaker identity notes.
    service._context = LLMContext(messages=[{"role": "system", "content": "Base instructions."}])
    await service._send_session_config()
    start_events = [e for e in sent if isinstance(e, live_events.SessionStartEvent)]
    assert len(start_events) == 1
    assert "Alice" not in str(start_events[0].session.instructions or "")

    # Mid-session update_speaker_identity must NOT emit session.instructions.append.
    sent.clear()
    pushed = await service.update_speaker_identity(_result("Alice", ("Alice",)))
    assert pushed is False
    assert sent == []

    # Local LiveHumanIdentifierTap still emits human.identified UI control events.
    chunk = _make_sine_pcm16(0.5, sample_rate=16000)
    for _ in range(3):
        service.human_identifier_tap.feed_audio(chunk, 16000, 1)
        if service.human_identifier_tap._task is not None:
            await service.human_identifier_tap._task

    human_controls = [
        call.args[0]
        for call in session._send_control.call_args_list
        if call.args[0].get("type") == "human.identified"
    ]
    assert len(human_controls) >= 1
    assert human_controls[-1]["human"]["name"] == "Alice"
    assert sent == []


def test_agent_registry_share_human_identity_with_live_default_and_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """share_human_identity_with_live defaults to True (even in legacy agents.json), persists per-agent, and validates."""
    import vauxr.agents.registry as agents_registry
    import vauxr.config as config

    config.reset_config()
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    agents_registry._reset_for_tests()
    try:
        agents_registry.register(
            agents_registry.Agent("agent-a", "Agent A", "openclaw", False, "2026-11-08")
        )
        agents_registry.register(
            agents_registry.Agent("agent-b", "Agent B", "openclaw", False, "2026-11-08")
        )
        a = agents_registry.get_by_id("agent-a")
        b = agents_registry.get_by_id("agent-b")
        assert a is not None and a.share_human_identity_with_live is True
        assert b is not None and b.share_human_identity_with_live is True

        # Simulate legacy agents.json missing share_human_identity_with_live.
        agents_path = tmp_path / "agents.json"
        raw = json.loads(agents_path.read_text())
        for row in raw["agents"]:
            row.pop("share_human_identity_with_live", None)
        agents_path.write_text(json.dumps(raw))
        agents_registry._reset_for_tests()
        assert agents_registry.get_by_id("agent-a").share_human_identity_with_live is True
        assert agents_registry.get_by_id("agent-b").share_human_identity_with_live is True

        # Persist False only for agent-a and verify reload keeps agent-b True.
        assert agents_registry.set_share_human_identity_with_live("agent-a", False) is True
        agents_registry._reset_for_tests()
        assert agents_registry.get_by_id("agent-a").share_human_identity_with_live is False
        assert agents_registry.get_by_id("agent-b").share_human_identity_with_live is True

        # Reject non-boolean values and missing agent IDs.
        with pytest.raises(ValueError, match="share_human_identity_with_live"):
            agents_registry.set_share_human_identity_with_live("agent-a", "no")  # type: ignore[arg-type]
        assert agents_registry.set_share_human_identity_with_live("missing", False) is False
    finally:
        agents_registry._reset_for_tests()
        config.reset_config()


@pytest.mark.asyncio
async def test_agent_api_share_human_identity_with_live_patch_and_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/agents exposes share_human_identity_with_live and PATCH /api/agents/{id} persists it per-agent."""
    from aiohttp.test_utils import TestClient, TestServer

    import vauxr.agents.registry as agents_registry
    import vauxr.auth.service as auth
    import vauxr.config as config
    from tests.auth_helpers import owner_headers
    from vauxr.web.server import make_http_app

    config.reset_config()
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("OPENCLAW_URL", "")
    monkeypatch.setenv("REALTIME_ENABLED", "0")
    auth._store = None
    agents_registry._reset_for_tests()
    agents_registry.register(
        agents_registry.Agent("agent-a", "Agent A", "openclaw", False, "2026-11-08")
    )
    agents_registry.register(
        agents_registry.Agent("agent-b", "Agent B", "openclaw", False, "2026-11-08")
    )
    agents_registry.activate("agent-a")
    try:
        async with TestClient(TestServer(make_http_app())) as client:
            headers = owner_headers(client)
            listed = await (await client.get("/api/agents", headers=headers)).json()
            by_id = {row["id"]: row for row in listed}
            assert by_id["agent-a"]["share_human_identity_with_live"] is True
            assert by_id["agent-b"]["share_human_identity_with_live"] is True

            patch_res = await client.patch(
                "/api/agents/agent-a",
                headers=headers,
                json={"share_human_identity_with_live": False},
            )
            assert patch_res.status == 200
            assert await patch_res.json() == {
                "id": "agent-a",
                "name": "Agent A",
                "share_human_identity_with_live": False,
            }

            # Reload from disk and verify per-agent isolation.
            agents_registry._reset_for_tests()
            listed_after = await (await client.get("/api/agents", headers=headers)).json()
            by_id_after = {row["id"]: row for row in listed_after}
            assert by_id_after["agent-a"]["share_human_identity_with_live"] is False
            assert by_id_after["agent-b"]["share_human_identity_with_live"] is True

            # Non-boolean value rejected with 400.
            bad_res = await client.patch(
                "/api/agents/agent-a",
                headers=headers,
                json={"share_human_identity_with_live": "false"},
            )
            assert bad_res.status == 400

            # Unknown agent returns 404.
            missing_res = await client.patch(
                "/api/agents/missing",
                headers=headers,
                json={"share_human_identity_with_live": False},
            )
            assert missing_res.status == 404
    finally:
        auth._store = None
        agents_registry._reset_for_tests()
        config.reset_config()


@pytest.mark.asyncio
async def test_start_live_forwards_agent_share_human_identity_with_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """start_live reads share_human_identity_with_live from the selected agent and passes it to the Live adapter."""
    import vauxr.agents.registry as agents_registry
    import vauxr.realtime.live as realtime_live

    captured: dict[str, Any] = {}

    class _FakeAdapter:
        def create_pipecat_live_service(self, **kwargs: Any) -> Any:
            captured.update(kwargs)
            return SimpleNamespace(request=SimpleNamespace())

    class _FakeStore:
        backends: dict[str, Any] = {}

        def realtime_output_gain_db(self, _device_id: str) -> float:
            return 0.0

        def voice_settings(self, _device_id: str) -> dict[str, Any]:
            return {
                "realtime_backend": "",
                "realtime_voice": "cedar",
                "realtime_model": "gpt-live-1",
            }

    agent = agents_registry.Agent(
        "agent-private",
        "Private Agent",
        "openclaw",
        True,
        "2026-11-08",
        share_human_identity_with_live=False,
    )
    monkeypatch.setattr(agents_registry, "get_for_device", lambda _device_id: agent)
    monkeypatch.setattr(realtime_live, "get_store", lambda: _FakeStore())
    monkeypatch.setattr(
        "vauxr.speech.catalog.resolve_adapter",
        lambda kind, _name: ("openai", _FakeAdapter()) if kind == "realtime" else None,
    )

    async def _cancel_bootstrap(_request: Any) -> dict[str, Any]:
        session._closed = True
        return {"instructions": ""}

    monkeypatch.setattr(realtime_live, "bootstrap_conversation", _cancel_bootstrap)

    session = _make_session(device_id="dev-1")
    session.is_physical_live = False
    session._closed = False
    session._startup = None

    with pytest.raises(ValueError, match="cancelled during bootstrap"):
        await realtime_live.start_live(session, SimpleNamespace())

    assert captured["share_human_identity"] is False
