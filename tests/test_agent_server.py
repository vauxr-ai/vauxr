"""Phase 12: agent_server WS handler."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.registry as cr
import vauxr.config as cfg_mod
from tests.auth_helpers import create_agent
from vauxr.agents.server import AgentServer


async def create_integration(name, type_):
    from tests.auth_helpers import seed
    from vauxr.auth.policy import Role
    agent, token = await create_agent(name, type_)
    seed(token, Role.INTEGRATION, agent.id)
    return agent, token


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    cfg_mod.reset_config()
    monkeypatch.setenv("DEVICE_TOKEN", "tok")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCLAW_URL", "")
    cr._reset_for_tests()
    cr.load()
    yield
    cr._reset_for_tests()
    cfg_mod.reset_config()


@pytest.fixture
async def setup() -> AsyncIterator[tuple[AgentServer, TestClient]]:
    cs = AgentServer()
    app = web.Application()

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await cs.handle_connection(ws)
        return ws

    app.router.add_get("/agent", ws_handler)
    server = TestServer(app)
    async with TestClient(server) as c:
        yield cs, c


async def _send(ws, obj) -> None:
    await ws.send_str(json.dumps(obj))


async def _recv(ws) -> dict:
    msg = await ws.receive(timeout=2)
    assert msg.type == WSMsgType.TEXT
    return json.loads(msg.data)


@pytest.mark.asyncio
async def test_auth_valid_token_sends_ready(setup) -> None:
    cs, client = setup
    agent, token = await create_integration("Test Agent", "openclaw")

    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.auth", "token": token})
        ready = await _recv(ws)
        assert ready["type"] == "agent.ready"
        assert ready["agentId"] == agent.id
        assert ready["name"] == "Test Agent"


@pytest.mark.asyncio
async def test_auth_invalid_token_errors_and_closes(setup) -> None:
    _cs, client = setup
    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.auth", "token": "bad-token"})
        err = await _recv(ws)
        assert err == {"type": "error", "code": "UNAUTHORIZED", "message": "Access denied"}
        msg = await ws.receive(timeout=2)
        assert msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING)


@pytest.mark.asyncio
async def test_auth_non_active_agent_no_transcript(setup) -> None:
    cs, client = setup
    agent, token = await create_integration("Non-Active", "openclaw")
    # Don't activate it.
    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.auth", "token": token})
        await _recv(ws)

        # No active agent — send_transcript should fail.
        assert cs.send_transcript("dev1", "hello") is False


@pytest.mark.asyncio
async def test_transcript_routes_to_active_only(setup) -> None:
    cs, client = setup
    ch_active, tok_active = await create_integration("Active", "openclaw")
    ch_idle, tok_idle = await create_integration("Idle", "openclaw")
    cr.activate(ch_active.id)

    async with client.ws_connect("/agent") as ws_active, client.ws_connect("/agent") as ws_idle:
        await _send(ws_active, {"type": "agent.auth", "token": tok_active})
        await _recv(ws_active)
        await _send(ws_idle, {"type": "agent.auth", "token": tok_idle})
        await _recv(ws_idle)

        assert cs.send_transcript("dev1", "What is the weather?") is True

        msg = await _recv(ws_active)
        assert msg["type"] == "agent.transcript"
        assert msg["deviceId"] == "dev1"
        assert msg["sessionKey"] == "vauxr:dev1"
        assert msg["text"] == "What is the weather?"

        # Idle agent must not receive anything within 0.2s.
        try:
            extra = await asyncio.wait_for(ws_idle.receive(), timeout=0.2)
            assert extra.type != WSMsgType.TEXT, f"unexpected message: {extra.data!r}"
        except asyncio.TimeoutError:
            pass


@pytest.mark.asyncio
async def test_response_delta_routed_to_listener(setup) -> None:
    cs, client = setup
    ch, token = await create_integration("Ch", "openclaw")
    cr.activate(ch.id)

    deltas: list[tuple[str, str]] = []
    ends: list[str] = []
    cs.add_response_listener(
        "dev1",
        {
            "on_delta": lambda rid, t: deltas.append((rid, t)),
            "on_end": lambda rid: ends.append(rid),
            "on_error": lambda rid, m: None,
        },
    )

    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.auth", "token": token})
        await _recv(ws)
        await _send(ws, {"type": "agent.response.delta", "deviceId": "dev1", "runId": "r1", "text": "Hi "})
        await _send(ws, {"type": "agent.response.delta", "deviceId": "dev1", "runId": "r1", "text": "there"})
        await _send(ws, {"type": "agent.response.end", "deviceId": "dev1", "runId": "r1"})
        # Give the server a moment to process the messages.
        await asyncio.sleep(0.05)

    assert deltas == [("r1", "Hi "), ("r1", "there")]
    assert ends == ["r1"]


@pytest.mark.asyncio
async def test_response_error_routed(setup) -> None:
    cs, client = setup
    ch, token = await create_integration("Ch", "openclaw")
    cr.activate(ch.id)

    errors: list[tuple[str, str]] = []
    cs.add_response_listener(
        "dev1",
        {
            "on_delta": lambda *_: None,
            "on_end": lambda *_: None,
            "on_error": lambda rid, m: errors.append((rid, m)),
        },
    )

    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.auth", "token": token})
        await _recv(ws)
        await _send(
            ws,
            {
                "type": "agent.response.error",
                "deviceId": "dev1",
                "runId": "r1",
                "message": "Agent error",
            },
        )
        await asyncio.sleep(0.05)

    assert errors == [("r1", "Agent error")]


@pytest.mark.asyncio
async def test_connection_drop_then_send_transcript_returns_false(setup) -> None:
    cs, client = setup
    ch, token = await create_integration("Ch", "openclaw")
    cr.activate(ch.id)

    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.auth", "token": token})
        await _recv(ws)
        assert cs.send_transcript("dev1", "hi") is True

    # After disconnect, the server-side cleanup runs. Give it a tick.
    await asyncio.sleep(0.05)
    assert cs.send_transcript("dev1", "hi again") is False


@pytest.mark.asyncio
async def test_unauth_message_returns_unauthorized(setup) -> None:
    _cs, client = setup
    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.transcript", "deviceId": "x", "text": "y"})
        err = await _recv(ws)
        assert err["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "scenario,initial,expected",
    [
        ("no_prior_voice", "idle", "played"),
        ("pipeline_capable", "idle", "played"),
        ("pipeline_capable_warm", "idle", "played"),
        ("realtime_legacy_warm", "idle", "played"),
        ("realtime_lookalike", "idle", "played"),
        ("realtime_capable", "idle", "played"),
        ("realtime_native_failure", "idle", "rejected"),
        ("processing", "processing", "played"),
        ("timeout", "listening", "played"),
        ("prompt", "listening", "cancelled"),
        ("expired", "speaking", "expired"),
        ("reconnect", "processing", "cancelled"),
        ("route_change", "processing", "cancelled"),
        ("unauthenticated_device", "idle", "rejected"),
        ("wrong_principal", "idle", "rejected"),
        ("closed_socket", "idle", "offline"),
        ("inactive_agent", "idle", "rejected"),
        ("unknown_target", "idle", "offline"),
        ("offline", "idle", "offline"),
    ],
)
async def test_agent_followup(setup, monkeypatch, scenario, initial, expected) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from tests.auth_helpers import seed
    from vauxr.agents import announce_handler
    from vauxr.auth.policy import Role
    from vauxr.auth.service import authenticate
    from vauxr.devices import registry

    from vauxr.realtime import followup as native_followup
    from vauxr.realtime.session import RealtimeManager
    from vauxr.speech.store import get_store

    class DeviceWs:
        closed = False

        def __init__(self):
            self.output = []

        async def send_json(self, frame):
            self.output.append(frame)

        async def send_str(self, frame):
            self.output.append(json.loads(frame))

        async def send_bytes(self, frame):
            self.output.append(frame)

    async def synth(text, *, on_sample_rate, **_kwargs):
        assert text == "Done"
        on_sample_rate(16000)
        yield b"pcm!"

    monkeypatch.setattr(announce_handler, "synthesize", synth)
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", 0.001)
    if scenario == "expired":
        monkeypatch.setattr(announce_handler, "HOLD_SECONDS", 0.02)
    cs, client = setup
    agent, tok = await create_integration("Speaker agent", "openclaw")
    cr.activate(agent.id)
    device = "followup-speaker"
    seed("followup-device-token", Role.DEVICE, device)
    principal = authenticate("followup-device-token")
    if scenario == "wrong_principal":
        seed("other-followup-token", Role.DEVICE, "other-speaker")
        principal = authenticate("other-followup-token")
    device_ws = DeviceWs()
    follow_up = scenario in {"pipeline_capable", "realtime_legacy_warm", "realtime_capable"}
    native_requested = scenario in {"realtime_capable", "realtime_native_failure"}
    native_play = AsyncMock(return_value=expected)
    monkeypatch.setattr(native_followup, "play", native_play)
    if scenario.startswith("realtime_"):
        monkeypatch.setattr(get_store(), "voice_settings", lambda *_: {"mode": "live"})
    elif scenario.startswith("pipeline_"):
        monkeypatch.setattr(get_store(), "voice_settings", lambda *_: {"mode": "pipeline"})
    if scenario in {"realtime_legacy_warm", "pipeline_capable_warm"}:
        manager = RealtimeManager()
        monkeypatch.setattr("vauxr.realtime.session.get_manager", lambda: manager)
        context = Mock()
        seed_context = AsyncMock()

        async def audio_end(flag, *, resume_mic):
            assert flag == follow_up and resume_mic
            seed_context.assert_awaited_once_with("Done")
            context.add_message.assert_called_once_with({"role": "assistant", "content": "Done"})
            await device_ws.send_json({"type": "audio.end", "follow_up": flag})
            registry.set_state(device, "listening" if flag else "idle")
            return True

        manager._sessions[device] = SimpleNamespace(
            is_peer_live=lambda: True, _reply_active=lambda: False, _awaiting_reply=False,
            _turn_active=False, _context=context,
            _live_service=SimpleNamespace(seed_followup_context=seed_context), _send_audio_end=audio_end,
        )
    request = {"type": "agent.followup", "deviceId": device, "idempotencyKey": "one",
               "text": "Done [[follow_up]][[follow_up]]" if follow_up else "Done"}
    try:
        async with client.ws_connect("/agent") as agent_ws:
            await _send(agent_ws, {"type": "agent.auth", "token": tok})
            await _recv(agent_ws)
            if scenario != "offline":
                entry = registry.register(
                    device, device_ws, principal=None if scenario == "unauthenticated_device" else principal,
                )
                if native_requested or scenario in {"pipeline_capable", "pipeline_capable_warm"}:
                    entry.binding.capabilities = frozenset({"realtime.followup"})
                elif scenario == "realtime_lookalike":
                    entry.binding.capabilities = frozenset({"realtime.followup.v2"})
                registry.set_state(device, initial)
                device_ws.closed = scenario == "closed_socket"
            if scenario == "inactive_agent":
                other, _ = await create_integration("Current agent", "openclaw")
                cr.activate(other.id)
            if scenario == "unknown_target":
                request["deviceId"] = "mistyped-speaker"
            await _send(agent_ws, request)
            if initial != "idle":
                assert (await _recv(agent_ws))["status"] == "held"
                await _send(agent_ws, request)
                assert (await _recv(agent_ws))["status"] == "duplicate"
                if scenario == "prompt":
                    registry.note_user_prompt(device)
                    registry.set_state(device, "processing")
                elif scenario == "reconnect":
                    registry.register(device, DeviceWs(), principal=principal)
                elif scenario == "route_change":
                    other, _ = await create_integration("Other agent", "openclaw")
                    cr.activate(other.id)
                elif scenario != "expired":
                    registry.set_state(device, "idle")
            frame = await _recv(agent_ws)
            assert frame["type"] == "agent.followup.result"
            assert frame["idempotencyKey"] == "one"
            assert frame["deviceId"] == request["deviceId"]
            assert frame["status"] == expected
            if scenario in {"unauthenticated_device", "wrong_principal"}:
                assert frame["reason"] == "unauthenticated_device"
            if scenario == "inactive_agent":
                assert frame["reason"] == "inactive_route"
            if native_requested:
                native_play.assert_awaited_once()
                assert native_play.await_args.args[2] == "Done"
                assert native_play.await_args.kwargs == {"follow_up": follow_up}
                assert device_ws.output == []  # No WS audio even when native fails.
            else:
                native_play.assert_not_awaited()
            if expected == "played" and not native_requested:
                assert device_ws.output == [
                    {"type": "audio.start", "sample_rate": 16000},
                    b"\x03\x00\x01pcm!",
                    {"type": "audio.end", "follow_up": follow_up},
                ]
                await _send(agent_ws, request)
                assert (await _recv(agent_ws))["status"] == "duplicate"
            else:
                assert not device_ws.output
    finally:
        registry.unregister(device)


async def test_followup_requires_agent_authentication(setup) -> None:
    _cs, client = setup
    async with client.ws_connect("/agent") as ws:
        await _send(ws, {"type": "agent.followup", "deviceId": "speaker",
                         "idempotencyKey": "untrusted", "text": "do not play"})
        assert (await _recv(ws))["code"] == "UNAUTHORIZED"


async def test_ui_action_only_controls_selected_physical_live_device(
    setup: tuple[AgentServer, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from vauxr.realtime.session import RealtimeManager, get_manager

    _, client = setup
    agent, token = await create_integration("Selected Agent", "openclaw")
    _, other_token = await create_integration("Other Agent", "openclaw")
    cr.activate(agent.id)

    manager = RealtimeManager()
    monkeypatch.setattr("vauxr.realtime.session._manager", manager)
    assert get_manager() is manager
    activity = Mock()
    manager._sessions["physical"] = SimpleNamespace(
        is_peer_live=lambda: True, _live_service=SimpleNamespace(device_activity=activity),
    )
    manager._sessions["browser"] = SimpleNamespace(
        is_peer_live=lambda: True, _live_service=SimpleNamespace(device_activity=None),
    )

    async with client.ws_connect("/agent") as ws, client.ws_connect("/agent") as other:
        for peer, bearer in ((ws, token), (other, other_token)):
            await _send(peer, {"type": "agent.auth", "token": bearer})
            assert (await _recv(peer))["type"] == "agent.ready"

        async def act(peer, device_id: str, action: dict[str, object]) -> dict[str, object]:
            await _send(peer, {"type": "agent.ui.action", "deviceId": device_id,
                               "requestId": "plugin-request", "action": action})
            reply = await _recv(peer)
            assert reply["type"] == "agent.ui.result"
            assert reply["requestId"] == "plugin-request"
            assert reply["deviceId"] == device_id
            return reply

        for action, follow_up, seconds in (
            ({"op": "voice_end"}, False, 0),
            ({"op": "voice_follow_up", "seconds": 4}, True, 4),
        ):
            reply = await act(ws, "physical", action)
            assert reply["result"] == {
                "requested": True, "op": action["op"], "seconds": seconds,
                "completion": "after consumed speech and outstanding backend work",
            }
            activity.request_transition.assert_called_once_with(follow_up, seconds)
            activity.reset_mock()

        for removed in ("navigate", "highlight", "read", "interface_read", "interface_save", "rename_agent"):
            assert "error" in await act(ws, "physical", {"op": removed, "revision": "old"})
        assert "error" in await act(ws, "physical", {"op": "voice_end", "seconds": 0})
        assert "error" in await act(ws, "physical", {"op": "voice_follow_up", "seconds": True})
        assert "error" in await act(ws, "physical", {"op": "voice_follow_up", "seconds": 9})
        assert "error" in await act(ws, "browser", {"op": "voice_end"})
        assert "error" in await act(other, "physical", {"op": "voice_end"})
        activity.request_transition.assert_not_called()


async def test_proactive_followup_queues_fifo_across_voice_turn_and_rechecks_busy(
    setup: tuple[AgentServer, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.auth_helpers import seed
    from vauxr.agents import announce_handler
    from vauxr.auth.policy import Role
    from vauxr.auth.service import authenticate
    from vauxr.devices import registry

    class DeviceWs:
        closed = False

        def __init__(self) -> None:
            self.output: list[object] = []

        async def send_json(self, frame: dict[str, object]) -> None:
            self.output.append(frame)

        async def send_str(self, frame: str) -> None:
            self.output.append(json.loads(frame))

        async def send_bytes(self, frame: bytes) -> None:
            self.output.append(frame)

    spoken: list[str] = []
    first_done = asyncio.Event()

    async def synth(text: str, *, on_sample_rate, **_kwargs):
        spoken.append(text)
        on_sample_rate(16000)
        yield text.encode("ascii").ljust(4, b"!")[:4]

    monkeypatch.setattr(announce_handler, "synthesize", synth)
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(announce_handler, "_DRAIN_MARGIN_SECONDS", 0.0)

    cs, client = setup
    agent, tok = await create_integration("Proactive agent", "openclaw")
    cr.activate(agent.id)
    device = "fifo-speaker"
    seed("fifo-device-token", Role.DEVICE, device)
    principal = authenticate("fifo-device-token")
    device_ws = DeviceWs()

    orig_play = announce_handler._play

    async def tracked_play(entry, text, valid, *, follow_up=False):
        status = await orig_play(entry, text, valid, follow_up=follow_up)
        if text == "one":
            # Simulate a new active voice turn starting between queued items.
            registry.set_state(device, "processing")
            first_done.set()
        return status

    monkeypatch.setattr(announce_handler, "_play", tracked_play)

    try:
        async with client.ws_connect("/agent") as agent_ws:
            await _send(agent_ws, {"type": "agent.auth", "token": tok})
            await _recv(agent_ws)
            registry.register(device, device_ws, principal=principal)
            registry.set_state(device, "speaking")

            for key, text in (("k1", "one"), ("k2", "two"), ("k3", "three")):
                await _send(agent_ws, {
                    "type": "agent.followup", "deviceId": device,
                    "idempotencyKey": key, "text": text,
                })
                held = await _recv(agent_ws)
                assert held["status"] == "held" and held["idempotencyKey"] == key

            await asyncio.sleep(0.02)
            assert device_ws.output == [] and spoken == []

            # Settle to idle: k1 plays immediately as 0x03, then busy re-check pauses k2/k3.
            registry.set_state(device, "idle")
            await asyncio.wait_for(first_done.wait(), 1.0)
            played1 = await _recv(agent_ws)
            assert played1["status"] == "played" and played1["idempotencyKey"] == "k1"

            await asyncio.sleep(0.03)
            assert spoken == ["one"]

            # Settle to idle again: k2 and k3 drain automatically in FIFO order as 0x03.
            registry.set_state(device, "idle")
            played2 = await _recv(agent_ws)
            played3 = await _recv(agent_ws)
            assert (played2["idempotencyKey"], played2["status"]) == ("k2", "played")
            assert (played3["idempotencyKey"], played3["status"]) == ("k3", "played")
            assert spoken == ["one", "two", "three"]

            binary_frames = [item for item in device_ws.output if isinstance(item, bytes)]
            assert len(binary_frames) == 3
            assert all(frame[0] == 0x03 for frame in binary_frames)
            assert [frame[3:] for frame in binary_frames] == [b"one!", b"two!", b"thre"]
            from vauxr import announcements

            assert device not in announcements._announcement_queues
            assert not announcements._announcement_workers
    finally:
        registry.unregister(device)


async def test_proactive_followup_queues_during_webrtc_active_and_drains_on_standby_and_stop(
    setup: tuple[AgentServer, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tests.auth_helpers import seed
    from vauxr.agents import announce_handler
    from vauxr.auth.policy import Role
    from vauxr.auth.service import authenticate
    from vauxr.devices import registry
    from vauxr.realtime.session import RealtimeManager

    class DeviceWs:
        closed = False

        def __init__(self) -> None:
            self.output: list[object] = []

        async def send_json(self, frame: dict[str, object]) -> None:
            self.output.append(frame)

        async def send_str(self, frame: str) -> None:
            self.output.append(json.loads(frame))

        async def send_bytes(self, frame: bytes) -> None:
            self.output.append(frame)

    spoken: list[str] = []

    async def synth(text: str, *, on_sample_rate, **_kwargs):
        spoken.append(text)
        on_sample_rate(16000)
        yield b"pcm!"

    monkeypatch.setattr(announce_handler, "synthesize", synth)
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(announce_handler, "_DRAIN_MARGIN_SECONDS", 0.0)

    manager = RealtimeManager()
    monkeypatch.setattr("vauxr.realtime.session.get_manager", lambda: manager)

    _, client = setup
    agent, tok = await create_integration("Realtime proactive agent", "openclaw")
    cr.activate(agent.id)
    device = "webrtc-speaker"
    seed("webrtc-device-token", Role.DEVICE, device)
    principal = authenticate("webrtc-device-token")
    device_ws = DeviceWs()

    peer_live = False
    activity = SimpleNamespace(state="output")

    async def send_audio_end(flag: bool, *, resume_mic: bool) -> bool:
        await device_ws.send_json({"type": "audio.end", "follow_up": flag})
        return True

    def set_mic_paused(paused: bool) -> None:
        session._mic_paused = paused
        if paused:
            registry.notify_state_change(device)

    session = SimpleNamespace(
        is_peer_live=lambda: peer_live,
        _closed=False,
        _reply_active=lambda: False,
        _awaiting_reply=False,
        _turn_active=False,
        _mic_paused=False,
        _context=None,
        _live_service=SimpleNamespace(device_activity=activity, seed_followup_context=AsyncMock()),
        _send_audio_end=send_audio_end,
        set_mic_paused=set_mic_paused,
        close=AsyncMock(),
    )

    try:
        async with client.ws_connect("/agent") as agent_ws:
            await _send(agent_ws, {"type": "agent.auth", "token": tok})
            await _recv(agent_ws)
            registry.register(device, device_ws, principal=principal)
            # Entry WS state is idle, but WebRTC session is connecting (not yet peer-live).
            manager._sessions[device] = session

            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "rt-1", "text": "first",
            })
            assert (await _recv(agent_ws))["status"] == "held"

            # Transition to live speaking; second proactive message also queues cleanly.
            peer_live = True
            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "rt-2", "text": "second",
            })
            assert (await _recv(agent_ws))["status"] == "held"

            await asyncio.sleep(0.02)
            assert device_ws.output == [] and spoken == []

            # Settle WebRTC to standby/quiet -> both drain in FIFO order as 0x03.
            activity.state = "quiet"
            manager.set_mic_paused(device, True)

            res1 = await _recv(agent_ws)
            res2 = await _recv(agent_ws)
            assert (res1["idempotencyKey"], res1["status"]) == ("rt-1", "played")
            assert (res2["idempotencyKey"], res2["status"]) == ("rt-2", "played")
            assert spoken == ["first", "second"]
            binary_frames = [item for item in device_ws.output if isinstance(item, bytes)]
            assert len(binary_frames) == 2 and all(frame[0] == 0x03 for frame in binary_frames)

            # Now test cold startup / realtime stop settle path.
            manager._sessions.pop(device, None)
            manager._startups[device] = SimpleNamespace(close=lambda: None)
            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "rt-3", "text": "after-stop",
            })
            assert (await _recv(agent_ws))["status"] == "held"
            await asyncio.sleep(0.02)
            assert spoken == ["first", "second"]

            await manager.stop(device)
            res3 = await _recv(agent_ws)
            assert (res3["idempotencyKey"], res3["status"]) == ("rt-3", "played")
            assert spoken == ["first", "second", "after-stop"]
    finally:
        registry.unregister(device)


async def test_proactive_followup_queue_cap_disconnect_and_shutdown_cleanup(
    setup: tuple[AgentServer, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.auth_helpers import seed
    from vauxr.agents import announce_handler
    from vauxr.auth.policy import Role
    from vauxr.auth.service import authenticate
    from vauxr.devices import registry

    class DeviceWs:
        closed = False

        def __init__(self) -> None:
            self.output: list[object] = []

        async def send_json(self, frame: dict[str, object]) -> None:
            self.output.append(frame)

        async def send_str(self, frame: str) -> None:
            self.output.append(json.loads(frame))

        async def send_bytes(self, frame: bytes) -> None:
            self.output.append(frame)

    monkeypatch.setattr(announce_handler, "ANNOUNCE_QUEUE_LIMIT", 3)
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", 0.05)

    cs, client = setup
    agent, tok = await create_integration("Cap agent", "openclaw")
    cr.activate(agent.id)
    device = "cap-speaker"
    seed("cap-device-token", Role.DEVICE, device)
    principal = authenticate("cap-device-token")
    device_ws = DeviceWs()

    try:
        async with client.ws_connect("/agent") as agent_ws:
            await _send(agent_ws, {"type": "agent.auth", "token": tok})
            await _recv(agent_ws)
            registry.register(device, device_ws, principal=principal)
            registry.set_state(device, "speaking")

            for idx in range(1, 4):
                await _send(agent_ws, {
                    "type": "agent.followup", "deviceId": device,
                    "idempotencyKey": f"cap-{idx}", "text": f"msg {idx}",
                })
                assert (await _recv(agent_ws))["status"] == "held"

            # 4th item exceeds bounded queue limit and is rejected cleanly.
            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "cap-4", "text": "overflow",
            })
            overflow = await _recv(agent_ws)
            assert overflow["status"] == "rejected" and overflow["reason"] == "capacity"

            # Device disconnect cancels all queued items and cleans up queue/task.
            registry.unregister(device, device_ws)
            cs.disconnect_device(device, device_ws)

            cancelled = [await _recv(agent_ws) for _ in range(3)]
            assert [frame["idempotencyKey"] for frame in cancelled] == ["cap-1", "cap-2", "cap-3"]
            assert all(
                frame["status"] == "cancelled" and frame["reason"] == "route_or_connection_lost"
                for frame in cancelled
            )
            assert device_ws.output == []
            from vauxr import announcements

            assert device not in announcements._announcement_queues
            assert not announcements._announcement_workers

            # Re-register and verify server shutdown cancels pending drain tasks cleanly.
            replacement_ws = DeviceWs()
            registry.register(device, replacement_ws, principal=principal)
            registry.set_state(device, "speaking")
            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "shutdown-1", "text": "pending",
            })
            assert (await _recv(agent_ws))["status"] == "held"
            assert device in announcements._announcement_queues
            await cs.close()
            assert not announcements._announcement_queues
            assert not announcements._announcement_workers
    finally:
        registry.unregister(device)


async def test_announce_and_proactive_followup_share_single_fifo_queue(
    setup: tuple[AgentServer, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.auth_helpers import seed
    from vauxr import announcements
    from vauxr.agents import announce_handler
    from vauxr.auth.policy import Role
    from vauxr.auth.service import authenticate
    from vauxr.devices import registry

    class DeviceWs:
        closed = False

        def __init__(self) -> None:
            self.events: list[str] = []

        async def send_json(self, frame: dict[str, object]) -> None:
            self.events.append(f"ctl:{frame['type']}")

        async def send_str(self, frame: str) -> None:
            self.events.append(f"ctl:{json.loads(frame)['type']}")

        async def send_bytes(self, frame: bytes) -> None:
            assert frame[0] == 0x03
            self.events.append(f"pcm:{frame[3:].decode('ascii')}")

    active_count = 0
    max_concurrent = 0
    order: list[str] = []

    async def synth(text: str, *, on_sample_rate, **_kwargs):
        nonlocal active_count, max_concurrent
        active_count += 1
        max_concurrent = max(max_concurrent, active_count)
        try:
            order.append(f"start:{text}")
            on_sample_rate(16000)
            yield text[:4].ljust(4, "!").encode("ascii")
            await asyncio.sleep(0.01)
            order.append(f"end:{text}")
        finally:
            active_count -= 1

    monkeypatch.setattr(announcements, "synthesize", synth)
    monkeypatch.setattr(announce_handler, "synthesize", synth)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_DRAIN_MARGIN", 0.0)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_CHECK", 0.005)
    monkeypatch.setattr(announce_handler, "_DRAIN_MARGIN_SECONDS", 0.0)
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", 0.005)

    cs, client = setup
    agent, tok = await create_integration("Shared queue agent", "openclaw")
    cr.activate(agent.id)
    device = "shared-fifo-speaker"
    seed("shared-fifo-token", Role.DEVICE, device)
    principal = authenticate("shared-fifo-token")
    device_ws = DeviceWs()

    try:
        async with client.ws_connect("/agent") as agent_ws:
            await _send(agent_ws, {"type": "agent.auth", "token": tok})
            await _recv(agent_ws)
            entry = registry.register(device, device_ws, principal=principal)
            registry.set_state(device, "listening")

            # Interleave /announce and proactive agent.followup while device is busy:
            # 1) /announce "ann1"  2) followup "fup1"  3) /announce "ann2"  4) followup "fup2"
            res1 = await announcements.submit_announcement(entry, "ann1", cs)
            assert res1 == announcements.AnnouncementResult.QUEUED

            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "mix-1", "text": "fup1",
            })
            assert (await _recv(agent_ws))["status"] == "held"

            res2 = await announcements.submit_announcement(entry, "ann2", cs)
            assert res2 == announcements.AnnouncementResult.QUEUED

            await _send(agent_ws, {
                "type": "agent.followup", "deviceId": device,
                "idempotencyKey": "mix-2", "text": "fup2",
            })
            assert (await _recv(agent_ws))["status"] == "held"

            # All 4 entries live in the single shared queue on announcements.py.
            assert len(announcements._announcement_queues[device].waiting) == 4
            assert order == []

            # Settle to idle: all 4 drain strictly in FIFO order with zero overlap.
            registry.set_state(device, "idle")
            ack1 = await _recv(agent_ws)
            ack2 = await _recv(agent_ws)
            assert (ack1["idempotencyKey"], ack1["status"]) == ("mix-1", "played")
            assert (ack2["idempotencyKey"], ack2["status"]) == ("mix-2", "played")

            async with asyncio.timeout(1):
                while device in announcements._announcement_queues:
                    await asyncio.sleep(0.005)

            assert max_concurrent == 1
            assert order == [
                "start:ann1", "end:ann1",
                "start:fup1", "end:fup1",
                "start:ann2", "end:ann2",
                "start:fup2", "end:fup2",
            ]
            assert device_ws.events == [
                "ctl:audio.start", "pcm:ann1", "ctl:audio.end",
                "ctl:audio.start", "pcm:fup1", "ctl:audio.end",
                "ctl:audio.start", "pcm:ann2", "ctl:audio.end",
                "ctl:audio.start", "pcm:fup2", "ctl:audio.end",
            ]
    finally:
        registry.unregister(device)
