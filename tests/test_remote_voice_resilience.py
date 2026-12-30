"""Tests for remote/high-jitter voice resilience fixes.

Covers:
1. Empty-transcript voice.end while awaiting an agent response does not clobber
   or cancel the in-flight Standard WS turn.
2. aioice ICE consent tolerance patch raises consent tolerance cleanly and
   idempotently to ~30-45s.
3. Mid-turn WebRTC listener drop buffers agent.response.delta/end and delivers
   the completed reply via 0x03 push audio when the device WS is still connected,
   cleaning up without leaking on disconnect, error, or timeout.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.registry as agent_registry
import vauxr.agents.server as agent_server_mod
import vauxr.announcements as announcements
from tests.auth_helpers import seed as seed_credential
import vauxr.auth.service as auth_service
import vauxr.config as config_mod
import vauxr.devices.registry as dev_reg
import vauxr.pipeline as pipeline
import vauxr.server as server
from vauxr.agents.server import AgentServer
from vauxr.auth.policy import Principal, Role
from vauxr.pipeline import run_voice_turn
from vauxr.realtime.app import relax_aioice_consent_timeout


class FakeWs:
    def __init__(self, *, closed: bool = False) -> None:
        self.closed = closed
        self.texts: list[str] = []
        self.binary: list[bytes] = []

    async def send_str(self, data: str) -> None:
        self.texts.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.binary.append(data)

    def json_messages(self) -> list[dict[str, Any]]:
        return [json.loads(t) for t in self.texts]


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("STT_HOST", "127.0.0.1")
    monkeypatch.setenv("STT_PORT", "10300")
    monkeypatch.setenv("TTS_HOST", "127.0.0.1")
    monkeypatch.setenv("TTS_PORT", "10200")
    config_mod.reset_config()
    dev_reg.reset()
    pipeline._awaiting_response_turns.clear()
    yield
    pipeline._awaiting_response_turns.clear()
    dev_reg.reset()


def _register_active_agent() -> agent_registry.Agent:
    agent = agent_registry.Agent(id="remote-agent", name="RemoteAgent", type="openclaw", active=True, createdAt="2026-01-01T00:00:00Z")
    agent_registry._set_active_for_tests(agent)
    return agent


def _patch_tts(monkeypatch: pytest.MonkeyPatch, calls: list[str] | None = None) -> None:
    async def fake_synth(
        text: str,
        device_id: str | None = None,
        selection: Any = None,
        target_rate: int | None = None,
        abort_event: asyncio.Event | None = None,
        on_sample_rate: Any = None,
    ) -> AsyncIterator[bytes]:
        if calls is not None:
            calls.append(text)
        if on_sample_rate:
            on_sample_rate(target_rate or 16000)
        yield b"\x01\x02" * 64

    monkeypatch.setattr(pipeline, "synthesize", fake_synth)
    monkeypatch.setattr(announcements, "synthesize", fake_synth)


# ---------------------------------------------------------------------------
# 1. Empty-transcript clobber protection in Standard WS
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_transcript_does_not_clobber_inflight_agent_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register_active_agent()

    transcripts = iter(["What is the weather?", ""])

    async def fake_transcribe(chunks: Any, *, backend: Any = None, device_id: str | None = None) -> str:
        return next(transcripts)

    monkeypatch.setattr(pipeline, "transcribe", fake_transcribe)
    tts_calls: list[str] = []
    _patch_tts(monkeypatch, calls=tts_calls)

    cs = AgentServer()
    listener_ready = asyncio.Event()
    sent_texts: list[str] = []

    def fake_send_transcript(device_id: str, text: str, *, listener: Any = None, **_kw: Any) -> bool:
        sent_texts.append(text)
        listener_ready.set()
        return True

    monkeypatch.setattr(cs, "send_transcript", fake_send_transcript)

    ws = FakeWs()
    dev_reg.register("dev1", ws=ws)
    abort1 = asyncio.Event()
    turn1 = asyncio.create_task(run_voice_turn("dev1", [b"\x00" * 100], ws, None, cs, abort1))
    await asyncio.wait_for(listener_ready.wait(), timeout=2.0)
    assert pipeline.is_awaiting_agent_response("dev1", cs)

    # Ambient noise triggers a second turn that transcribes to empty while Turn 1 awaits reply.
    abort2 = asyncio.Event()
    await run_voice_turn("dev1", [b"\x00" * 50], ws, None, cs, abort2)

    # Turn 1 must remain intact and no premature audio.end should have been sent.
    assert not abort1.is_set()
    assert cs.get_response_listener("dev1") is not None
    assert not any(m.get("type") == "audio.end" for m in ws.json_messages())

    # Now the agent responds to Turn 1.
    listener = cs.get_response_listener("dev1")
    assert listener is not None
    listener["on_delta"]("run-1", "It is sunny today.")
    listener["on_end"]("run-1")
    await asyncio.wait_for(turn1, timeout=2.0)

    assert sent_texts == ["What is the weather?"]
    assert tts_calls == ["It is sunny today."]
    assert any(m.get("type") == "audio.end" for m in ws.json_messages())
    assert ws.binary and all(frame[0] == 0x02 for frame in ws.binary)


@pytest.mark.asyncio
async def test_server_ws_empty_voice_end_preserves_inflight_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register_active_agent()

    transcripts = iter(["Tell me a joke", ""])

    async def fake_transcribe(chunks: Any, *, backend: Any = None, device_id: str | None = None) -> str:
        return next(transcripts)

    monkeypatch.setattr(pipeline, "transcribe", fake_transcribe)
    tts_calls: list[str] = []
    _patch_tts(monkeypatch, calls=tts_calls)

    seed_credential("ws-resilience-token", Role.DEVICE, "dev1")

    app = server.make_app()
    state = app[server.APP_STATE]
    listener_ready = asyncio.Event()

    def fake_send_transcript(device_id: str, text: str, *, listener: Any = None, **_kw: Any) -> bool:
        listener_ready.set()
        return True

    monkeypatch.setattr(state.agent_server, "send_transcript", fake_send_transcript)

    async with TestClient(TestServer(app)) as client:
        async with client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "hello", "device_id": "dev1", "token": "ws-resilience-token"})
            assert (await ws.receive_json(timeout=2))["type"] == "hello"

            # Turn 1: user speaks and enters awaiting-agent-response.
            await ws.send_json({"type": "voice.start"})
            assert await ws.receive_json(timeout=2) == {"type": "ready"}
            await ws.send_bytes(b"\x01\x00\x00" + b"\x00" * 320)
            await ws.send_json({"type": "voice.end"})
            await asyncio.wait_for(listener_ready.wait(), timeout=2.0)
            transcript_msg = await ws.receive_json(timeout=2)
            assert transcript_msg == {"type": "transcript", "text": "Tell me a joke"}

            entry = dev_reg.get("dev1")
            assert entry is not None and entry.abort_event is not None
            turn1_abort = entry.abort_event

            # Noise triggers a second voice.start + voice.end whose STT is empty.
            await ws.send_json({"type": "voice.start"})
            assert await ws.receive_json(timeout=2) == {"type": "ready"}
            await ws.send_bytes(b"\x01\x00\x01" + b"\x00" * 160)
            await ws.send_json({"type": "voice.end"})
            await asyncio.sleep(0.05)

            # Turn 1 must still be alive and own the registry abort_event.
            assert not turn1_abort.is_set()
            assert dev_reg.get("dev1") is entry
            assert entry.abort_event is turn1_abort
            listener = state.agent_server.get_response_listener("dev1")
            assert listener is not None

            # Agent delivers Turn 1's reply.
            listener["on_delta"]("run-1", "Why did the chicken cross the road?")
            listener["on_end"]("run-1")

            seen_types: list[str] = []
            seen_binary = 0
            while "audio.end" not in seen_types:
                msg = await ws.receive(timeout=2)
                if msg.type.name == "TEXT":
                    seen_types.append(json.loads(msg.data)["type"])
                elif msg.type.name == "BINARY":
                    seen_binary += 1
                    assert msg.data[0] == 0x02

            assert "audio.start" in seen_types
            assert "audio.end" in seen_types
            assert seen_binary > 0
            assert tts_calls == ["Why did the chicken cross the road?"]


# ---------------------------------------------------------------------------
# 2. aioice ICE consent tolerance patch
# ---------------------------------------------------------------------------


def test_relax_aioice_consent_timeout_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    import aioice.ice as aioice_ice

    monkeypatch.setattr(aioice_ice, "CONSENT_INTERVAL", 5)
    monkeypatch.setattr(aioice_ice, "CONSENT_FAILURES", 6)
    monkeypatch.delattr(aioice_ice, "_vauxr_consent_patched", raising=False)

    assert relax_aioice_consent_timeout() is True
    assert aioice_ice.CONSENT_INTERVAL == 5
    assert aioice_ice.CONSENT_FAILURES == 8
    tolerance = aioice_ice.CONSENT_INTERVAL * aioice_ice.CONSENT_FAILURES
    assert 30 <= tolerance <= 45

    # Idempotent on repeated calls.
    assert relax_aioice_consent_timeout() is True
    assert aioice_ice.CONSENT_INTERVAL == 5
    assert aioice_ice.CONSENT_FAILURES == 8


def test_relax_aioice_consent_timeout_preserves_higher_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aioice.ice as aioice_ice

    monkeypatch.setattr(aioice_ice, "CONSENT_INTERVAL", 5)
    monkeypatch.setattr(aioice_ice, "CONSENT_FAILURES", 12)
    monkeypatch.delattr(aioice_ice, "_vauxr_consent_patched", raising=False)

    assert relax_aioice_consent_timeout() is True
    assert aioice_ice.CONSENT_FAILURES == 12


# ---------------------------------------------------------------------------
# 3. Mid-turn WebRTC listener drop -> 0x03 push audio fallback
# ---------------------------------------------------------------------------


def _make_agent_connection(agent_server: AgentServer, agent: agent_registry.Agent) -> Any:
    tok = f"agent-tok-{agent.id}"
    seed_credential(tok, Role.INTEGRATION, agent.id)
    principal = auth_service.authenticate(tok)
    assert principal is not None
    conn = agent_server_mod._Connection(FakeWs())  # type: ignore[arg-type]
    conn.agent = agent
    conn.authenticated = True
    conn.principal = principal
    agent_server._connections[agent.id] = conn
    return conn


@pytest.mark.asyncio
async def test_midturn_webrtc_drop_delivers_via_0x03_push_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _register_active_agent()

    tts_calls: list[str] = []
    _patch_tts(monkeypatch, calls=tts_calls)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_DRAIN_MARGIN", 0.0)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_PREFILL_SECONDS", 10.0)

    cs = AgentServer()
    conn = _make_agent_connection(cs, agent)

    device_ws = FakeWs()
    dev_reg.register("dev_rt", ws=device_ws)

    # Realtime path registers listener and sends transcript without listener= admission.
    listener = {"on_delta": lambda r, t: None, "on_end": lambda r: None, "on_error": lambda r, m: None}
    cs.add_response_listener("dev_rt", listener)
    assert cs.send_transcript("dev_rt", "Tell me the status")

    # WebRTC drops mid-turn: realtime listener is removed while device WS stays connected.
    cs.remove_response_listener("dev_rt", listener)
    assert cs.get_response_listener("dev_rt") is None

    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.delta", "deviceId": "dev_rt", "runId": "r42", "text": "Systems are "}
    )
    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.delta", "deviceId": "dev_rt", "runId": "r42", "text": "all green. [[follow_up]]"}
    )
    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.end", "deviceId": "dev_rt", "runId": "r42"}
    )

    # Let the scheduled fallback announcement task complete.
    if cs._fallback_tasks:
        await asyncio.wait_for(asyncio.gather(*list(cs._fallback_tasks)), timeout=2.0)

    assert cs._fallback_buffers == {}
    assert tts_calls == ["Systems are all green."]
    assert device_ws.binary and all(frame[0] == 0x03 for frame in device_ws.binary)
    assert any(m.get("type") == "audio.end" for m in device_ws.json_messages())
    await cs.close()


@pytest.mark.asyncio
async def test_midturn_drop_cleans_up_without_leak_when_device_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _register_active_agent()

    submitted: list[str] = []

    async def fake_submit(device: Any, text: str, agent_srv: Any = None) -> announcements.AnnouncementResult:
        submitted.append(text)
        return announcements.AnnouncementResult.SENT

    monkeypatch.setattr(announcements, "submit_announcement", fake_submit)

    cs = AgentServer()
    conn = _make_agent_connection(cs, agent)

    device_ws = FakeWs(closed=True)
    dev_reg.register("dev_gone", ws=device_ws)

    listener = {"on_delta": lambda r, t: None, "on_end": lambda r: None, "on_error": lambda r, m: None}
    cs.add_response_listener("dev_gone", listener)
    assert cs.send_transcript("dev_gone", "Hello")
    cs.remove_response_listener("dev_gone", listener)

    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.delta", "deviceId": "dev_gone", "runId": "r99", "text": "Dropped reply"}
    )
    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.end", "deviceId": "dev_gone", "runId": "r99"}
    )

    assert submitted == []
    assert cs._fallback_buffers == {}
    await cs.close()


@pytest.mark.asyncio
async def test_midturn_fallback_buffer_cleans_up_on_error_and_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _register_active_agent()
    monkeypatch.setattr(agent_server_mod, "_FALLBACK_TTL_S", 0.03)

    cs = AgentServer()
    conn = _make_agent_connection(cs, agent)
    dev_reg.register("dev_ttl", ws=FakeWs())

    # 1. Error frame clears buffer immediately.
    listener = {"on_delta": lambda r, t: None, "on_end": lambda r: None, "on_error": lambda r, m: None}
    cs.add_response_listener("dev_ttl", listener)
    assert cs.send_transcript("dev_ttl", "First")
    cs.remove_response_listener("dev_ttl", listener)

    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.delta", "deviceId": "dev_ttl", "runId": "r1", "text": "Partial"}
    )
    assert ("dev_ttl", "r1") in cs._fallback_buffers
    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.error", "deviceId": "dev_ttl", "runId": "r1", "message": "boom"}
    )
    assert cs._fallback_buffers == {}

    # 2. Missing terminal frame expires automatically via TTL timer.
    cs.add_response_listener("dev_ttl", listener)
    assert cs.send_transcript("dev_ttl", "Second")
    cs.remove_response_listener("dev_ttl", listener)

    await cs._handle_authenticated_message(
        conn, {"type": "agent.response.delta", "deviceId": "dev_ttl", "runId": "r2", "text": "Stalled"}
    )
    assert ("dev_ttl", "r2") in cs._fallback_buffers
    await asyncio.sleep(0.08)
    assert cs._fallback_buffers == {}
    await cs.close()
