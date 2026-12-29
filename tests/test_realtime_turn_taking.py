"""Realtime turn-taking: conversation log + hello policy extras + cold routing."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

import vauxr.config as cfg_mod
import vauxr.devices.registry as dev_reg
import vauxr.realtime.session as realtime_session
from vauxr.realtime.session import RealtimeManager
from vauxr.server import make_app

# --- conversation log (record_turn choke point) ---


def _log(mgr: RealtimeManager, device_id: str) -> list[dict[str, str]]:
    return mgr.context_messages(device_id)


def test_record_turn_appends_user_and_assistant() -> None:
    mgr = RealtimeManager()
    mgr.record_turn("dev", "hello there", "hi, how can I help?")
    assert _log(mgr, "dev") == [
        {"role": "user", "content": "hello there"},
        {"role": "assistant", "content": "hi, how can I help?"},
    ]


def test_record_turn_strips_follow_up_tag() -> None:
    mgr = RealtimeManager()
    mgr.record_turn("dev", "what's the weather", "It's sunny. [[follow_up]]")
    log = _log(mgr, "dev")
    assert log[-1]["content"] == "It's sunny."
    assert "[[follow_up]]" not in log[-1]["content"]


def test_record_turn_alternates_roles_across_turns() -> None:
    mgr = RealtimeManager()
    mgr.record_turn("dev", "one", "first reply")
    mgr.record_turn("dev", "two", "second reply")
    roles = [m["role"] for m in _log(mgr, "dev")]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_record_turn_skips_empty() -> None:
    mgr = RealtimeManager()
    mgr.record_turn("dev", "", "")
    assert _log(mgr, "dev") == []


def test_record_turn_user_only_then_assistant_only() -> None:
    mgr = RealtimeManager()
    mgr.record_turn("dev", "just user", "")
    mgr.record_turn("dev", "", "just assistant")
    assert _log(mgr, "dev") == [
        {"role": "user", "content": "just user"},
        {"role": "assistant", "content": "just assistant"},
    ]


def test_record_turn_collapses_consecutive_user_refinalize() -> None:
    # A VAD re-finalize re-records the same user turn before the reply lands;
    # it must overwrite rather than create back-to-back user messages.
    mgr = RealtimeManager()
    mgr.record_turn("dev", "partial", "")
    mgr.record_turn("dev", "partial final", "")
    log = _log(mgr, "dev")
    assert log == [{"role": "user", "content": "partial final"}]


class _FakeWs:
    def __init__(self) -> None:
        self.text: list[str] = []
        self.closed = False

    async def send_str(self, data: str) -> None:
        self.text.append(data)


def _audio_ends(ws: _FakeWs) -> list[dict[str, object]]:
    return [json.loads(t) for t in ws.text if "audio.end" in t]


@pytest.mark.asyncio
async def test_empty_timeout_completion_does_not_force_follow_up() -> None:
    """Agent timeout completes with (False, ''); do not reopen the mic."""
    from vauxr.realtime.session import RealtimeSession

    ws = _FakeWs()
    dev_reg.register("dev-empty", ws=ws)
    try:
        session = RealtimeSession("dev-empty", agent_server=object())
        realtime_session.get_manager()._sessions[session.device_id] = session
        await session._on_turn_complete(False, "")
        ends = _audio_ends(ws)
        assert ends
        assert ends[-1]["type"] == "audio.end"
        assert ends[-1]["follow_up"] is False
        assert session._mic_paused is False
        entry = dev_reg.get("dev-empty")
        assert entry is not None
        assert entry.state == "idle"
    finally:
        dev_reg.unregister("dev-empty")


@pytest.mark.asyncio
async def test_idle_interruption_does_not_force_follow_up() -> None:
    """Pipecat interrupts on every user-turn start; that must not reopen the mic."""
    from vauxr.realtime.session import RealtimeSession

    ws = _FakeWs()
    dev_reg.register("dev-idle-int", ws=ws)
    try:
        session = RealtimeSession("dev-idle-int", agent_server=object())
        realtime_session.get_manager()._sessions[session.device_id] = session
        session._on_interruption()
        assert session._user_barged_in is False
        session._bot_stop_credits = 1
        await session._on_turn_complete(False, "Glad you like it! \U0001f5a4")
        ends = _audio_ends(ws)
        assert ends
        assert ends[-1]["follow_up"] is False
        entry = dev_reg.get("dev-idle-int")
        assert entry is not None
        assert entry.state == "idle"
    finally:
        session._cancel_drain_timer()
        dev_reg.unregister("dev-idle-int")


@pytest.mark.asyncio
async def test_barge_in_during_reply_keeps_listening() -> None:
    """A real cut-in over TTS still overrides a follow_up=false end."""
    from vauxr.realtime.session import RealtimeSession

    ws = _FakeWs()
    dev_reg.register("dev-barge-int", ws=ws)
    try:
        session = RealtimeSession("dev-barge-int", agent_server=object())
        realtime_session.get_manager()._sessions[session.device_id] = session
        session._bot_speaking = 1
        session._on_interruption()
        assert session._user_barged_in is True
        session._bot_speaking = 0
        session._bot_stop_credits = 1
        await session._on_turn_complete(False, "Glad you like it!")
        ends = _audio_ends(ws)
        assert ends
        assert ends[-1]["follow_up"] is True
        entry = dev_reg.get("dev-barge-int")
        assert entry is not None
        assert entry.state == "listening"
    finally:
        session._cancel_drain_timer()
        dev_reg.unregister("dev-barge-int")


def test_turns_suppressed_when_barge_in_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from vauxr.realtime.session import RealtimeSession

    monkeypatch.setattr(dev_reg, "get_config_for", lambda _id: {"barge_in": False})
    session = RealtimeSession("dev-bi", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    session._awaiting_reply = False
    session._bot_speaking = 1
    assert session._turns_suppressed() is True
    session._bot_speaking = 0
    assert session._turns_suppressed() is False


def test_turns_not_suppressed_during_tts_when_barge_in_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vauxr.realtime.session import RealtimeSession

    monkeypatch.setattr(dev_reg, "get_config_for", lambda _id: {"barge_in": True})
    session = RealtimeSession("dev-bi", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    session._awaiting_reply = False
    session._bot_speaking = 1
    assert session._turns_suppressed() is False
    session._awaiting_reply = True
    assert session._turns_suppressed() is True


def test_turns_suppressed_when_mic_paused() -> None:
    from vauxr.realtime.session import RealtimeSession

    session = RealtimeSession("dev-pause", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    assert session._turns_suppressed() is False
    session.set_mic_paused(True)
    assert session._turns_suppressed() is True
    session.set_mic_paused(False)
    assert session._turns_suppressed() is False


def test_context_messages_is_a_copy() -> None:
    mgr = RealtimeManager()
    mgr.record_turn("dev", "u", "a")
    snap = mgr.context_messages("dev")
    snap.append({"role": "user", "content": "mutated"})
    assert len(mgr.context_messages("dev")) == 2


def test_is_cold_wait_lifecycle() -> None:
    mgr = RealtimeManager()
    assert mgr.is_cold_wait("dev") is False
    mgr.begin_preroll("dev")
    assert mgr.is_cold_wait("dev") is True
    mgr.add_preroll("dev", b"\x00" * 100)
    assert mgr.take_preroll("dev") == b"\x00" * 100


async def test_ws_pipeline_records_turn_into_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """A completed WS turn must flow through the record_turn choke point."""
    import vauxr.agents.registry as agent_registry
    import vauxr.pipeline as pipeline
    import vauxr.realtime.session as realtime_session
    import vauxr.speech.stt as speech_stt
    import vauxr.speech.tts as speech_tts
    from vauxr.agents.server import AgentServer
    from vauxr.pipeline import run_voice_turn

    # Fresh manager singleton so the log starts empty.
    realtime_session._manager = None  # type: ignore[attr-defined]

    ch = agent_registry.Agent(
        id="ch-1",
        name="My Agent",
        type="openclaw",
        active=True,
        createdAt="2026-05-17T00:00:00Z",
    )
    agent_registry._set_active_for_tests(ch)

    async def fake_stt(*_a, **_k):
        return "what's the weather"

    monkeypatch.setattr(speech_stt, "transcribe", fake_stt)
    monkeypatch.setattr(pipeline, "transcribe", fake_stt)

    async def fake_tts(text: str, **_k):
        yield b"audio"

    monkeypatch.setattr(speech_tts, "synthesize", fake_tts)
    monkeypatch.setattr(pipeline, "synthesize", fake_tts)

    class _Ws:
        closed = False

        async def send_str(self, _s: str) -> None: ...
        async def send_bytes(self, _b: bytes) -> None: ...

    ws = _Ws()
    dev_reg.register("dev-rec", ws=ws)

    cs = AgentServer()

    def send_transcript_stub(device_id: str, _text: str, *, listener=None) -> bool:
        assert cs.get_response_listener(device_id) is listener
        import asyncio

        async def feed() -> None:
            for _ in range(50):
                if cs.get_response_listener(device_id) is not None:
                    break
                await asyncio.sleep(0.005)
            listener = cs.get_response_listener(device_id)
            assert listener is not None
            listener["on_delta"]("run-1", "It is sunny. [[follow_up]]")
            listener["on_end"]("run-1")

        asyncio.create_task(feed())
        return True

    cs.send_transcript = send_transcript_stub  # type: ignore[method-assign]

    import asyncio

    await run_voice_turn("dev-rec", [b"\x00" * 100], ws, None, cs, asyncio.Event())

    log = realtime_session.get_manager().context_messages("dev-rec")
    assert {"role": "user", "content": "what's the weather"} in log
    # follow_up tag stripped in the stored assistant text.
    assistant = [m for m in log if m["role"] == "assistant"]
    assert assistant and assistant[-1]["content"] == "It is sunny."

    dev_reg.unregister("dev-rec")
    agent_registry._set_active_for_tests(None)
    realtime_session._manager = None  # type: ignore[attr-defined]


# --- hello policy extras ---


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setattr(realtime_session, "_manager", realtime_session.RealtimeManager())
    cfg_mod.reset_config()
    monkeypatch.setenv("DEVICE_TOKEN", "ws-test-token")
    monkeypatch.setenv("REALTIME_ENABLED", "1")
    monkeypatch.setenv("REALTIME_HOST", "192.168.1.50")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    from tests.auth_helpers import seed
    from vauxr.auth.policy import Role
    seed("ws-test-token", Role.DEVICE, "dev1")
    yield
    cfg_mod.reset_config()
    dev_reg.unregister("dev1")


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    app = make_app()
    server = TestServer(app)
    async with TestClient(server) as c:
        yield c


async def _recv_json(ws) -> dict:
    msg = await ws.receive(timeout=2)
    assert msg.type == WSMsgType.TEXT, f"got {msg.type}: {msg.data!r}"
    return json.loads(msg.data)


async def test_hello_realtime_policy_includes_taper_and_vad(client: TestClient) -> None:
    dev_reg.update_config("dev1", {"pipeline_mode": "realtime"})
    async with client.ws_connect("/ws") as ws:
        await ws.send_json(
            {
                "type": "hello",
                "device_id": "dev1",
                "token": "ws-test-token",
                "platform": "satellite1",
                "caps": ["ws", "webrtc"],
            }
        )
        hello = await _recv_json(ws)
        assert hello["type"] == "hello"
        policy = hello["realtime"]
        assert policy["enabled"] is True
        assert policy["transport"] == "webrtc"
        assert "taper" in policy and "vad" in policy
        assert policy["taper"]["standby_timeout_ms"] == 8000
        assert policy["taper"]["disconnect_timeout_ms"] == 180000
        assert "confidence" in policy["vad"]
        assert policy["vad"]["stop_secs"] == 0.7


async def test_hello_offer_url_uses_trusted_owner_origin_not_realtime_host(client: TestClient) -> None:
    """offer_url must be same-origin with the device's trusted signaling origin
    (owner_auth.configured_origin), not REALTIME_HOST — firmware's applyHelloPolicy
    same-origin credential guard rejects any other authority and silently keeps
    the device on the Pipeline pipeline forever.
    """
    dev_reg.update_config("dev1", {"pipeline_mode": "realtime"})
    async with client.ws_connect("/ws") as ws:
        await ws.send_json(
            {
                "type": "hello",
                "device_id": "dev1",
                "token": "ws-test-token",
                "platform": "satellite1",
                "caps": ["ws", "webrtc"],
            }
        )
        hello = await _recv_json(ws)
        policy = hello["realtime"]
        assert policy["enabled"] is True
        from vauxr.auth.owner import configured_origin
        assert policy["offer_url"] == configured_origin() + "/device/webrtc/offer"
        assert "192.168.1.50" not in policy["offer_url"]


async def test_realtime_start_without_mode_field_routes_persisted_realtime_to_live(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Firmware's sendRealtimeStart() never sends a `mode` field (see
    vauxr_client.cpp) — a device persisted as pipeline_mode realtime must still
    route into GPT-Live on its own, not silently fall through to the legacy
    Pipeline-then-AgentLLM WebRTC path.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    dev_reg.update_config("dev1", {"pipeline_mode": "realtime"})
    from vauxr.speech.store import get_store as speech_store
    speech_store().update({"mode": "realtime"}, device_id="dev1")
    async with client.ws_connect("/ws") as ws:
        await ws.send_json(
            {"type": "hello", "device_id": "dev1", "token": "ws-test-token", "caps": ["ws", "webrtc"]}
        )
        await _recv_json(ws)
        await ws.send_json({"type": "realtime.start", "device_id": "dev1", "token": "ws-test-token", "startup_id": 1})
        reply = await _recv_json(ws)
        # Firmware starts streaming PCM immediately; ready admits the offer.
        assert reply == {"type": "ready"}
        manager = realtime_session.get_manager()
        assert "dev1" in manager._live_devices
        assert manager.is_cold_wait("dev1") is False


async def test_hello_registers_device_identity(client: TestClient) -> None:
    async with client.ws_connect("/ws") as ws:
        await ws.send_json(
            {
                "type": "hello",
                "device_id": "dev1",
                "token": "ws-test-token",
                "platform": "satellite1",
                "fw_version": "abc123-dirty",
                "caps": ["ws", "webrtc", "ota"],
            }
        )
        hello = await _recv_json(ws)
        assert hello["type"] == "hello"
        entry = dev_reg.get("dev1")
        assert entry is not None
        assert entry.platform == "satellite1"
        assert entry.fw_version == "abc123-dirty"
        # Idle announce/TTS needs the sink rate before the first voice turn.
        assert entry.output_sample_rate == 48000


async def test_hello_output_sample_rate_overrides_platform(client: TestClient) -> None:
    async with client.ws_connect("/ws") as ws:
        await ws.send_json(
            {
                "type": "hello",
                "device_id": "dev1",
                "token": "ws-test-token",
                "platform": "satellite1",
                "output_sample_rate": 24000,
                "caps": ["ws"],
            }
        )
        await _recv_json(ws)
        entry = dev_reg.get("dev1")
        assert entry is not None
        assert entry.output_sample_rate == 24000


async def test_hello_ws_only_policy_has_no_extras(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client.ws_connect("/ws") as ws:
        await ws.send_json(
            {
                "type": "hello",
                "device_id": "dev1",
                "token": "ws-test-token",
                "platform": "satellite1",
                "caps": ["ws"],
            }
        )
        hello = await _recv_json(ws)
        policy = hello["realtime"]
        assert policy["enabled"] is False
        assert "taper" not in policy
        assert "vad" not in policy


@pytest.mark.parametrize("follow_up", [False, True])
@pytest.mark.parametrize("barge_at", [None, "before_text", "after_text", "drain"])
async def test_text_completion_leaves_barge_in_open_until_late_tts_drain(
    monkeypatch: pytest.MonkeyPatch, follow_up: bool, barge_at: str | None,
) -> None:
    import vauxr.realtime.session as realtime_session

    monkeypatch.setattr(realtime_session, "_BOT_IDLE_DEBOUNCE_S", 0)
    monkeypatch.setattr(dev_reg, "get_config_for", lambda _id: {"barge_in": True})
    ws = _FakeWs()
    dev_reg.register("dev-drain", ws=ws)
    session = realtime_session.RealtimeSession("dev-drain", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    try:
        session._awaiting_reply = True
        session._on_bot_started_speaking()
        complete = session._turn_complete_callback()
        if barge_at == "before_text":
            session._turn_generation += 1
            session._on_interruption()
            session._turn_active = True
            session._awaiting_reply = True
        await complete(follow_up, "A long spoken reply.")
        assert _audio_ends(ws) == []
        assert not session._mic_paused
        if barge_at == "before_text":
            # The old completion cannot discard the new user's transcript or
            # reopen PROCESSING while that user's reply is pending.
            assert session._turn_active
            assert session._awaiting_reply
        else:
            assert not session._turns_suppressed()
        if barge_at == "after_text":
            session._on_interruption()
        session._on_bot_stopped_speaking()
        if barge_at == "drain":
            assert not session._turns_suppressed()
            session._on_interruption()
        assert _audio_ends(ws) == []
        await session._drain_timer
        assert _audio_ends(ws) == [{
            "type": "audio.end", "follow_up": follow_up or barge_at is not None,
        }]
        assert not session._mic_paused
        assert not session._user_barged_in
        # The interruption override is consumed only once.
        await session._on_turn_complete(False, "")
        assert _audio_ends(ws)[-1]["follow_up"] is False
    finally:
        session._cancel_drain_timer()
        dev_reg.unregister("dev-drain")


@pytest.mark.parametrize("paused", [False, True])
async def test_late_completion_preserves_explicit_mic_state(paused: bool) -> None:
    from vauxr.realtime.session import RealtimeSession

    session = RealtimeSession("dev-explicit", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    session.set_mic_paused(paused)
    await session._on_turn_complete(not paused, "")
    assert session._mic_paused is paused


@pytest.mark.parametrize("terminal", ["_closed", "_ended_notified"])
async def test_completion_after_teardown_does_not_queue_or_send(terminal: str) -> None:
    from vauxr.realtime.session import RealtimeSession

    ws = _FakeWs()
    dev_reg.register("dev-ended", ws=ws)
    session = RealtimeSession("dev-ended", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    try:
        setattr(session, terminal, True)
        await session._on_turn_complete(False, "Late reply")
        assert not session._pending_ends
        assert session._drain_timer is None
        assert not ws.text
    finally:
        dev_reg.unregister("dev-ended")


async def test_explicit_pause_resume_routes_to_existing_session(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import vauxr.realtime.session as realtime_session

    manager = RealtimeManager()
    session = realtime_session.RealtimeSession("dev1", agent_server=object())
    manager._sessions["dev1"] = session
    monkeypatch.setattr(realtime_session, "get_manager", lambda: manager)
    async with client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "hello", "device_id": "dev1", "token": "ws-test-token"})
        await _recv_json(ws)
        for message, paused in [("realtime.pause", True), ("realtime.resume", False)]:
            await ws.send_json({"type": message})
            # An authenticated hello round-trip proves the preceding control
            # was handled before checking session state.
            await ws.send_json({"type": "hello", "device_id": "dev1", "token": "ws-test-token"})
            assert (await _recv_json(ws))["type"] == "hello"
            assert session._turns_suppressed() is paused


@pytest.mark.parametrize("old_text_complete", [False, True])
async def test_empty_barge_in_completion_releases_processing_before_old_audio_drains(
    old_text_complete: bool,
) -> None:
    from vauxr.realtime.session import RealtimeSession

    ws = _FakeWs()
    dev_reg.register("dev-empty-barge", ws=ws)
    session = RealtimeSession("dev-empty-barge", agent_server=object())
    realtime_session.get_manager()._sessions[session.device_id] = session
    try:
        old_complete = session._turn_complete_callback()
        session._on_bot_started_speaking()
        if old_text_complete:
            await old_complete(False, "Old spoken answer.")
        session._on_interruption()
        session._turn_generation += 1
        session._turn_active = True
        session._awaiting_reply = True
        if not old_text_complete:
            await old_complete(False, "Old spoken answer.")
            assert session._awaiting_reply and session._turn_active
        await session._turn_complete_callback()(False, "")
        assert session._user_barged_in  # the old audio end is still deferred
        assert not session._awaiting_reply
        assert not session._turn_active
        assert not session._turns_suppressed()
        session._bot_speaking = 0
        session._bot_stop_credits = 1
        await session._drain_ends()
        assert [e["follow_up"] for e in _audio_ends(ws)] == [True, False]
        assert dev_reg.get("dev-empty-barge").state == "idle"
    finally:
        session._cancel_drain_timer()
        dev_reg.unregister("dev-empty-barge")


@pytest.mark.parametrize("caps,enabled", [(["ws", "webrtc"], True), (["ws"], False)])
async def test_pipeline_transport_depends_on_capability_not_pipeline(client, monkeypatch, caps, enabled):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    dev_reg.update_config("dev1", {"pipeline_mode": "standard"})
    async with client.ws_connect("/ws") as ws:
        await ws.send_json({"type":"hello", "device_id":"dev1", "token":"ws-test-token", "caps":caps})
        hello = await _recv_json(ws)
        assert hello["pipeline_mode"] == "standard"
        assert hello["realtime"]["enabled"] is enabled
        assert hello["realtime"]["transport"] == ("webrtc" if enabled else "ws")
        if not enabled:
            return
        assert hello["realtime"]["voice_source"] == "speech_settings"
        await ws.send_json({"type":"realtime.start", "startup_id":1})
        assert await _recv_json(ws) == {"type":"ready"}
        manager = realtime_session.get_manager()
        assert manager.can_accept_offer("dev1")
        assert "dev1" not in manager._live_devices
        startup = manager._startups["dev1"]
        assert startup.input_rate == 16000
        await ws.send_bytes(b"\x01\x00\x00" + bytes(640))
        await ws.send_json({"type":"realtime.media_ready", "startup_id":1, "next_seq":1})
        async with asyncio.timeout(2):
            while not startup.complete:
                await asyncio.sleep(.005)
        assert startup.next_seq == 1
        await ws.send_json({"type":"abort"})
        async with asyncio.timeout(2):
            while manager.can_accept_offer("dev1"):
                await asyncio.sleep(.005)
        assert startup.closed


@pytest.mark.parametrize("event", ["silence", "speech", "pause", "replacement"])
async def test_physical_pipeline_followup_deadline_is_owner_scoped(monkeypatch, event):
    from types import SimpleNamespace

    import vauxr.realtime.session as realtime_session

    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "get_manager", lambda: manager)
    monkeypatch.setattr(realtime_session, "get_taper", lambda _: SimpleNamespace(standby_timeout_ms=10))
    ws = _FakeWs()
    device = "dev-followup-timeout"
    dev_reg.register(device, ws=ws)
    manager._device_wakes[device] = object()
    session = realtime_session.RealtimeSession(device, agent_server=object())
    manager._sessions[device] = session
    try:
        assert await session._send_audio_end(True)
        assert dev_reg.get(device).state == "listening"
        deadline = session._listen_timer
        assert deadline is not None
        if event == "speech":
            session._cancel_listen_timer()  # accepted UserStartedSpeakingFrame
        elif event == "pause":
            session.set_mic_paused(True)
        elif event == "replacement":
            manager._sessions[device] = realtime_session.RealtimeSession(device, agent_server=object())
        await asyncio.gather(deadline, return_exceptions=True)
        assert [event["follow_up"] for event in _audio_ends(ws)] == (
            [True, False] if event == "silence" else [True]
        )
        if event == "silence":
            assert dev_reg.get(device).state == "idle"
            assert not session.is_closed  # warm wake can reuse the peer
    finally:
        await session.close()
        dev_reg.unregister(device)
