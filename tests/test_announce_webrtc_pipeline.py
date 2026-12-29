"""Proactive agent announcements into open WebRTC Pipeline sessions."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from tests.auth_helpers import seed
from vauxr import announcements
from vauxr.agents import announce_handler
from vauxr.agents.server import AgentServer
from vauxr.auth.policy import Role
from vauxr.auth.service import authenticate
from vauxr.devices import registry as devices
from vauxr.realtime import session as realtime
from vauxr.speech.store import get_store

pytestmark = pytest.mark.asyncio


class _DeviceWs:
    closed = False

    def __init__(self) -> None:
        self.control: list[dict[str, object]] = []
        self.binary: list[bytes] = []

    async def send_json(self, frame: dict[str, object]) -> None:
        self.control.append(frame)

    async def send_str(self, data: str) -> None:
        self.control.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.binary.append(bytes(data))


async def _start_pipeline_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    device_id: str,
    synth_hook=None,
):
    pytest.importorskip("pipecat")
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineParams, PipelineTask
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.transports.base_output import BaseOutputTransport
    from pipecat.transports.base_transport import TransportParams
    from pipecat.transports.smallwebrtc.transport import RawAudioTrack

    from vauxr.realtime import speech
    from vauxr.realtime.llm import AgentLLMService, OutputDrainTap
    from vauxr.realtime.transport import AudioConsumption

    ws = _DeviceWs()
    seed(f"tok-{device_id}", Role.DEVICE, device_id)
    principal = authenticate(f"tok-{device_id}")
    entry = devices.register(device_id, ws, principal=principal)
    devices.set_state(device_id, "listening")
    monkeypatch.setattr(get_store(), "voice_settings", lambda *_: {"mode": "pipeline"})
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", 0.005)
    monkeypatch.setattr(announce_handler, "_DRAIN_MARGIN_SECONDS", 0.0)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_CHECK", 0.005)
    monkeypatch.setattr(realtime, "_BOT_IDLE_DEBOUNCE_S", 0.01)

    manager = realtime.RealtimeManager()
    monkeypatch.setattr(realtime, "_manager", manager)
    server = AgentServer()
    session = realtime.RealtimeSession(device_id, server)
    manager._sessions[device_id] = session
    session._pipeline_ready.set()
    session._context = LLMContext()
    track = RawAudioTrack(24000, auto_silence=False)
    adapter = SimpleNamespace(_client=SimpleNamespace(_audio_output_track=track, _can_send=lambda: True))
    consumption = session._pipeline_consumption = AudioConsumption(adapter)

    webrtc_spoken: list[str] = []
    ws_spoken: list[str] = []

    async def webrtc_synth(text: str, **_kwargs: object) -> AsyncIterator[bytes]:
        cleaned = text.strip()
        webrtc_spoken.append(cleaned)
        if synth_hook is not None:
            await synth_hook(cleaned)
        yield b"\x01\x02" * 1200

    async def ws_synth(text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        ws_spoken.append(text.strip())
        on_sample_rate(16000)
        yield b"pcm!"

    monkeypatch.setattr(speech, "synthesize", webrtc_synth)
    monkeypatch.setattr(announce_handler, "synthesize", ws_synth)

    class Output(BaseOutputTransport):
        async def start(self, frame):
            await super().start(frame)
            await self.set_transport_ready(frame)

        async def write_audio_frame(self, frame):
            session._on_bot_started_speaking()
            try:
                return await consumption.write_audio_frame(frame)
            finally:
                session._on_bot_stopped_speaking()

    llm = AgentLLMService(device_id=device_id, agent_server=server)
    output = Output(TransportParams(audio_out_enabled=True, audio_out_sample_rate=24000))
    task = session._task = PipelineTask(
        Pipeline([
            llm, speech.SpeechTTSService(device_id=device_id), output, OutputDrainTap(consumption.drained),
        ]),
        params=PipelineParams(audio_out_sample_rate=24000),
    )
    runner = asyncio.create_task(PipelineRunner(handle_sigint=False).run(task))

    async def receive() -> None:
        while True:
            await track.recv()

    receiver = asyncio.create_task(receive())
    handler = announce_handler.AnnounceHandler()
    replies: list[dict[str, str]] = []
    reply_event = asyncio.Event()

    async def record_reply(payload: dict[str, str]) -> None:
        replies.append(payload)
        reply_event.set()

    async def submit(key: str, text: str) -> None:
        await handler.submit(
            object(),
            {"type": "agent.followup", "deviceId": device_id, "idempotencyKey": key, "text": text},
            lambda: True,
            record_reply,
        )

    async def wait_replies(count: int) -> list[dict[str, str]]:
        async with asyncio.timeout(5):
            while len(replies) < count:
                reply_event.clear()
                await reply_event.wait()
        return list(replies)

    async def cleanup() -> None:
        await handler.close()
        if not session.is_closed:
            await session.close()
        runner.cancel()
        receiver.cancel()
        track.stop()
        await asyncio.gather(runner, receiver, return_exceptions=True)
        devices.unregister(device_id, ws)

    return SimpleNamespace(
        ws=ws,
        entry=entry,
        manager=manager,
        session=session,
        webrtc_spoken=webrtc_spoken,
        ws_spoken=ws_spoken,
        replies=replies,
        submit=submit,
        wait_replies=wait_replies,
        cleanup=cleanup,
    )


async def test_announce_plays_immediately_during_passive_webrtc_pipeline_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = await _start_pipeline_session(monkeypatch, device_id="pipe-passive")
    try:
        assert case.entry.state == "listening"
        assert case.manager.followup_state(case.entry) == "listening"

        await case.submit("k-passive", "Heads up, build finished.")
        replies = await case.wait_replies(1)

        assert [r["status"] for r in replies] == ["played"]
        assert case.webrtc_spoken == ["Heads up, build finished."]
        assert case.ws_spoken == []
        assert case.ws.binary == []
        assert {"type": "audio.end", "follow_up": True} in case.ws.control
        assert devices.get("pipe-passive").state == "listening"
        assert case.session._context.get_messages()[-1] == {
            "role": "assistant",
            "content": "Heads up, build finished.",
        }
    finally:
        await case.cleanup()


@pytest.mark.parametrize("busy_kind", ["user_speaking", "reply_playing"])
async def test_announce_holds_while_active_then_plays_at_safe_gap(
    monkeypatch: pytest.MonkeyPatch, busy_kind: str,
) -> None:
    case = await _start_pipeline_session(monkeypatch, device_id=f"pipe-busy-{busy_kind}")
    try:
        if busy_kind == "user_speaking":
            case.session._turn_active = True
        else:
            case.session._bot_speaking = 1

        await case.submit("k-busy", "Timer is done.")
        replies = await case.wait_replies(1)
        assert [r["status"] for r in replies] == ["held"]

        await asyncio.sleep(0.03)
        assert case.webrtc_spoken == []
        assert case.ws_spoken == []

        if busy_kind == "user_speaking":
            case.session._turn_active = False
        else:
            case.session._bot_speaking = 0
        devices.notify_state_change(case.entry.id)

        replies = await case.wait_replies(2)
        assert [r["status"] for r in replies] == ["held", "played"]
        assert case.webrtc_spoken == ["Timer is done."]
        assert case.ws_spoken == []
        assert case.ws.binary == []
    finally:
        await case.cleanup()


async def test_announce_falls_back_to_ws_push_audio_if_pipeline_closes_before_playback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = await _start_pipeline_session(monkeypatch, device_id="pipe-close-fallback")
    try:
        # Hold while a reply is still playing on the WebRTC Pipeline session.
        case.session._bot_speaking = 1
        await case.submit("k-fallback", "Fallback notice.")
        replies = await case.wait_replies(1)
        assert [r["status"] for r in replies] == ["held"]
        assert case.webrtc_spoken == [] and case.ws_spoken == []

        # WebRTC Pipeline closes before playback starts while device WS stays open and idle.
        await case.manager.stop(case.entry.id)
        assert devices.get(case.entry.id).state == "idle"

        replies = await case.wait_replies(2)
        assert [r["status"] for r in replies] == ["held", "played"]
        assert case.webrtc_spoken == []
        assert case.ws_spoken == ["Fallback notice."]
        assert any(frame[0] == 0x03 for frame in case.ws.binary)
    finally:
        await case.cleanup()


async def test_announce_interrupted_after_webrtc_admission_never_replays_over_ws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold_in_tts(_text: str) -> None:
        started.set()
        await release.wait()

    case = await _start_pipeline_session(
        monkeypatch, device_id="pipe-no-dup", synth_hook=hold_in_tts,
    )
    try:
        await case.submit("k-nodup", "Do not repeat me.")
        async with asyncio.timeout(5):
            await started.wait()

        # Interrupt / close the WebRTC session after admission while TTS is in flight.
        await case.manager.stop(case.entry.id)
        release.set()

        replies = await case.wait_replies(1)
        assert [r["status"] for r in replies] == ["cancelled"]
        assert case.webrtc_spoken == ["Do not repeat me."]
        assert case.ws_spoken == []
        assert case.ws.binary == []
    finally:
        release.set()
        await case.cleanup()


async def test_delivered_announce_records_into_delegator_history_for_next_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """Delivered proactive announcements notify the active Agent plugin so follow-up turns see them."""
    from vauxr.agents import registry as agent_registry
    from vauxr.config import get_config, reset_config
    from vauxr.plugins import host as host_mod
    from vauxr.plugins.agents.delegator.plugin import DelegatorAgent
    from vauxr.plugins.sdk import PluginInstanceConfig

    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    try:
        plugin_host = host_mod.PluginHost(data_dir=tmp_path)
        delegator = DelegatorAgent(
            PluginInstanceConfig("delegator", None, {}, {}),
            plugin_host,  # type: ignore[arg-type]
        )
        plugin_host._agent["delegator"] = delegator
        monkeypatch.setattr(host_mod, "get_default_host", lambda: plugin_host)
        monkeypatch.setattr(
            agent_registry,
            "get_for_device",
            lambda dev: agent_registry.Agent("fast-1", "Fast", "delegator", True, "now")
            if dev == "pipe-history"
            else None,
        )

        case = await _start_pipeline_session(monkeypatch, device_id="pipe-history")
        try:
            # 1) Delivered over WebRTC Pipeline -> appended to DelegatorAgent._history.
            await case.submit("k-hist-webrtc", "The subagent returned 42.")
            replies = await case.wait_replies(1)
            assert [r["status"] for r in replies] == ["played"]
            key = (get_config().data_dir, "fast-1", "pipe-history")
            assert delegator._history[key] == [
                {"role": "assistant", "content": "The subagent returned 42."},
            ]

            # 2) Close WebRTC and deliver via WS push audio -> also appended.
            await case.manager.stop("pipe-history")
            await case.submit("k-hist-ws", "Backup finished cleanly.")
            replies = await case.wait_replies(2)
            assert [r["status"] for r in replies] == ["played", "played"]
            assert delegator._history[key] == [
                {"role": "assistant", "content": "The subagent returned 42."},
                {"role": "assistant", "content": "Backup finished cleanly."},
            ]

            # 3) Rejected/cancelled announcements must NOT pollute history.
            await case.submit("k-hist-reject", "   ")
            replies = await case.wait_replies(3)
            assert replies[-1]["status"] == "rejected"
            assert len(delegator._history[key]) == 2
        finally:
            await case.cleanup()
    finally:
        reset_config()


async def test_cancelled_announce_does_not_record_in_agent_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """An announcement interrupted after admission must not be recorded in agent history."""
    from vauxr.agents import registry as agent_registry
    from vauxr.config import get_config, reset_config
    from vauxr.plugins import host as host_mod
    from vauxr.plugins.agents.delegator.plugin import DelegatorAgent
    from vauxr.plugins.sdk import PluginInstanceConfig

    started = asyncio.Event()
    release = asyncio.Event()

    async def hold_in_tts(_text: str) -> None:
        started.set()
        await release.wait()

    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    try:
        plugin_host = host_mod.PluginHost(data_dir=tmp_path)
        delegator = DelegatorAgent(
            PluginInstanceConfig("delegator", None, {}, {}),
            plugin_host,  # type: ignore[arg-type]
        )
        plugin_host._agent["delegator"] = delegator
        monkeypatch.setattr(host_mod, "get_default_host", lambda: plugin_host)
        monkeypatch.setattr(
            agent_registry,
            "get_for_device",
            lambda dev: agent_registry.Agent("fast-1", "Fast", "delegator", True, "now")
            if dev == "pipe-cancel-hist"
            else None,
        )

        case = await _start_pipeline_session(
            monkeypatch, device_id="pipe-cancel-hist", synth_hook=hold_in_tts,
        )
        try:
            await case.submit("k-cancel-hist", "Interrupted announcement.")
            async with asyncio.timeout(5):
                await started.wait()
            await case.manager.stop("pipe-cancel-hist")
            release.set()

            replies = await case.wait_replies(1)
            assert [r["status"] for r in replies] == ["cancelled"]
            key = (get_config().data_dir, "fast-1", "pipe-cancel-hist")
            assert key not in delegator._history
        finally:
            release.set()
            await case.cleanup()
    finally:
        reset_config()


async def test_agent_without_record_announcement_hook_delivers_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """Agent plugins that do not implement record_announcement() continue to work cleanly."""
    from vauxr.agents import registry as agent_registry
    from vauxr.config import reset_config
    from vauxr.plugins import host as host_mod

    class _MinimalAgent:
        pass

    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    try:
        plugin_host = host_mod.PluginHost(data_dir=tmp_path)
        plugin_host._agent["minimal-agent"] = _MinimalAgent()  # type: ignore[assignment]
        monkeypatch.setattr(host_mod, "get_default_host", lambda: plugin_host)
        monkeypatch.setattr(
            agent_registry,
            "get_for_device",
            lambda dev: agent_registry.Agent("min-1", "Minimal", "minimal-agent", True, "now")
            if dev == "pipe-minimal"
            else None,
        )

        case = await _start_pipeline_session(monkeypatch, device_id="pipe-minimal")
        try:
            await case.submit("k-min", "Hello from background.")
            replies = await case.wait_replies(1)
            assert [r["status"] for r in replies] == ["played"]
            assert case.webrtc_spoken == ["Hello from background."]
        finally:
            await case.cleanup()
    finally:
        reset_config()
