"""Clock-driven physical activity and real output-consumption regressions."""
import asyncio
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip('pipecat')
from pipecat.frames.frames import InputAudioRawFrame, OutputAudioRawFrame
from pipecat.transports.smallwebrtc.transport import RawAudioTrack, SmallWebRTCClient
from vauxr.realtime.device_activity import DeviceActivity


class Clock:
    def __init__(self): self.now = 0.0
    def __call__(self): return self.now
    def advance(self, seconds=1): self.now += seconds


class FirmwareIdle:
    """Model the existing runWarmLoop control semantics, not packet arrival."""
    def __init__(self, clock):
        self.clock = clock
        self.open_mic = True
        self.deadline = clock() + 8
        self.messages = []
        self.tx_muted = False
    async def send(self, message):
        self.messages.append(message)
        # VauxrClient::setState: PROCESSING mutes TX; speech.start keeps it live.
        if message['type'] == 'transcript':
            self.tx_muted = True
        elif message['type'] in ('speech.start', 'audio.start', 'audio.end'):
            self.tx_muted = False
        if message['type'] in ('speech.start', 'transcript', 'audio.start'):
            self.open_mic = False
        elif message['type'] == 'audio.end':
            self.open_mic = message['follow_up']
            self.deadline = self.clock() + 8
        return True
    def expired(self): return self.open_mic and self.clock() >= self.deadline


def setup_activity(*, await_followup: bool = False):
    clock = Clock()
    fw = FirmwareIdle(clock)
    session = SimpleNamespace(_closed=False, _ended_notified=False, _mic_paused=False,
        _handoff_pending=False, _owns_control=lambda: True, _touch_activity=lambda: None,
        _send_control=fw.send, device_id='unit-test-device', close=AsyncMock())
    activity = DeviceActivity(session, clock=clock, await_followup=await_followup)
    activity.ready = True
    return clock, fw, session, activity


async def test_speech_work_and_reply_survive_eight_seconds_then_silence_expires():
    clock, fw, session, activity = setup_activity()
    await activity.tick()
    for _ in range(12):
        await activity.transcript('user', 'speech')
        await activity.tick()
        clock.advance()
        assert not fw.expired()
    await activity.delegation('action', True)
    for _ in range(12):
        await activity.tick(); clock.advance()
        assert not fw.expired()
    await activity.delegation('action', False)
    for _ in range(12):
        await activity.provider_audio(b'\x00\x10' * 480)
        await activity.tick(); clock.advance()
        assert not fw.expired()
    clock.advance(2)
    await activity.tick()
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': True}
    count = len(fw.messages)
    for _ in range(9):
        clock.advance()
        await activity.provider_audio(bytes(960))
        await activity.tick()
    assert fw.messages[count:] == [{'type': 'audio.end', 'follow_up': False}]
    assert activity.state == 'quiet' and not fw.open_mic
    await activity.transcript('user', 'warm wake')
    await activity.tick()
    assert fw.messages[-1] == {'type': 'speech.start'}
    assert not session.close.called


@pytest.mark.parametrize("follow_up", [False, True])
async def test_cold_physical_ready_cannot_open_mic_before_seeded_playback(follow_up: bool) -> None:
    clock, fw, _, activity = setup_activity(await_followup=True)
    fw.open_mic = False  # realtime.followup has expect_user:false
    await activity.tick()  # Media is ready, but play() has not claimed it.
    assert not fw.messages and not fw.open_mic and activity.blocks_input()

    done = activity.begin_followup(lambda: True, follow_up=follow_up)
    await activity.tick()
    assert activity.blocks_input() and not fw.open_mic
    track = RawAudioTrack(24000, auto_silence=False)
    activity.bind_track(track)
    try:
        track.add_audio_bytes(b'\x00\x10' * 240)
        await asyncio.wait_for(track.recv(), 1)
        await activity.tick()
        assert not fw.open_mic and not done.done()
        clock.advance(2)
        await activity.tick()
        assert done.result() and fw.open_mic is follow_up
        assert fw.messages == [
            {'type': 'speech.start'},
            {'type': 'audio.start', 'sample_rate': 24000},
            {'type': 'audio.end', 'follow_up': follow_up},
        ]
    finally:
        track.stop()


async def test_silent_microphone_uses_real_pinned_vad_without_activity():
    clock, fw, _, activity = setup_activity()
    await activity.tick()
    for _ in range(50):
        await activity.input_audio(InputAudioRawFrame(bytes(960), 24000, 1))
    assert not activity.user_speaking
    assert activity.state == 'listening'
    clock.advance(9)
    await activity.tick()
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': False}


async def test_real_output_writer_and_track_consumption_keep_playback_active():
    clock, fw, _, activity = setup_activity()
    track = RawAudioTrack(24000, auto_silence=False)
    client = SimpleNamespace(_audio_output_track=track, _can_send=lambda: True)
    async def write(frame):
        return await SmallWebRTCClient.write_audio_frame(client, frame)
    output = SimpleNamespace(write_audio_frame=write)
    activity.bind_output(output)
    activity.bind_track(track)
    frame = OutputAudioRawFrame(b'\x00\x10' * 480, 24000, 1)
    await activity.provider_audio(frame.audio)
    writer = asyncio.create_task(output.write_audio_frame(frame))
    await asyncio.sleep(.02)
    assert activity.pending_writes == 1
    clock.advance(12)
    await activity.tick()
    assert activity.state == 'output' and not fw.expired()
    await asyncio.wait_for(track.recv(), 1)
    await asyncio.wait_for(track.recv(), 1)  # writer has two 10ms chunks
    await asyncio.wait_for(writer, 1)
    assert activity.pending_writes == 0
    clock.advance(2)
    await activity.tick()
    assert fw.messages[-1]['type'] == 'audio.end'
    track.stop()


async def test_replaced_peer_and_paused_mic_cannot_emit_or_reopen():
    clock, fw, session, activity = setup_activity()
    await activity.provider_audio(b'\x00\x10' * 480)
    session._owns_control = lambda: False
    await activity.tick(); await activity.stop()
    assert not fw.messages and not session.close.called
    _, fw, session, activity = setup_activity()
    session._mic_paused = True
    await activity.transcript('user', 'late')
    await activity.tick()
    assert not fw.messages


async def test_interrupt_invalidates_pending_output_and_cancel_is_terminal():
    clock, fw, session, activity = setup_activity()
    await activity.provider_audio(b'\x00\x10' * 480)
    await activity.tick()
    await activity.interrupt()
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': True}
    await activity.stop()
    await asyncio.sleep(0)
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': False}
    count = len(fw.messages)
    await activity.provider_audio(b'\x00\x10' * 480)
    await activity.transcript('assistant', 'late')
    await activity.tick()
    assert len(fw.messages) == count
    session.close.assert_awaited_once()


async def test_browser_pipeline_has_no_device_activity(monkeypatch):
    from vauxr.plugins.speech.openai.live import LiveService
    monkeypatch.setenv('OPENAI_API_KEY', 'local-test-only')
    from vauxr.realtime.session import RealtimeSession
    s = RealtimeSession("browser-policy", None)
    llm = LiveService(s, 'test', {'realtime_model':'gpt-live-1','realtime_voice':'cedar'})
    assert llm.device_activity is None
    await llm.cleanup()

async def test_activity_task_survives_registration_gap_and_retires_on_replacement():
    _, fw, session, activity = setup_activity()
    owned = False
    session._owns_control = lambda: owned
    activity.start()
    await asyncio.sleep(.12)
    assert not activity.task.done()
    assert not fw.messages
    owned = True
    await asyncio.sleep(.12)
    assert fw.messages[-1] == {'type':'audio.end', 'follow_up':True}
    owned = False
    count = len(fw.messages)
    await asyncio.sleep(.12)
    assert activity.task.done() and activity.closed
    assert len(fw.messages) == count


async def test_startup_and_backend_stall_are_bounded():
    clock, fw, session, activity = setup_activity()
    activity.ready = False
    await activity.tick()
    assert fw.messages[-1]['type'] == 'speech.start'
    clock.advance(16)
    await activity.tick()
    await asyncio.sleep(0)
    assert activity.closed
    session.close.assert_awaited_once()

    clock, fw, session, activity = setup_activity()
    await activity.transcript('user', 'request')
    await activity.tick()
    clock.advance(301)
    await activity.tick()
    await asyncio.sleep(0)
    assert activity.closed
    session.close.assert_awaited_once()

async def test_processing_lease_preserves_microphone_for_next_utterance():
    clock, fw, _, activity = setup_activity()
    await activity.tick()
    await activity.transcript('user', 'request')
    for _ in range(15):
        await activity.tick()
        assert not fw.tx_muted, 'processing lease must not force silence into Opus'
        assert not fw.expired()
        clock.advance()
    assert not any(m['type'] == 'transcript' for m in fw.messages)
    await activity.delegation('work', True)
    await activity.tick()
    assert not fw.tx_muted
    await activity.delegation('work', False)
    await activity.tick()
    clock.advance(9)
    await activity.tick()
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': False}


async def test_requested_end_waits_for_real_consumption_and_backend_action():
    clock, fw, session, activity = setup_activity()
    track = RawAudioTrack(24000, auto_silence=False)
    client = SimpleNamespace(_audio_output_track=track, _can_send=lambda: True)
    async def write(frame):
        return await SmallWebRTCClient.write_audio_frame(client, frame)
    output = SimpleNamespace(write_audio_frame=write)
    activity.bind_output(output)
    activity.bind_track(track)
    frame = OutputAudioRawFrame(b'\x00\x10' * 480, 24000, 1)
    await activity.provider_audio(frame.audio)
    writer = asyncio.create_task(output.write_audio_frame(frame))
    await asyncio.sleep(.02)
    await activity.delegation('external-action', True)
    activity.request_transition(False, 0)
    clock.advance(12)
    await activity.tick()
    assert activity.pending_writes == 1 and not session.close.called
    await asyncio.wait_for(track.recv(), 1)
    await asyncio.wait_for(track.recv(), 1)
    await asyncio.wait_for(writer, 1)
    clock.advance(2)
    await activity.tick()
    assert not session.close.called  # Completing speech cannot cancel the external action.
    await activity.delegation('external-action', False)
    await activity.tick()
    await asyncio.sleep(0)
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': False}
    assert session.close.called
    track.stop()


async def test_requested_followup_is_bounded_and_cannot_override_mute():
    clock, fw, session, activity = setup_activity()
    await activity.tick()
    activity.request_transition(True, 3)
    await activity.tick()
    assert fw.messages[-1] == {'type':'audio.end', 'follow_up':True}
    clock.advance(3.1)
    await activity.tick()
    await asyncio.sleep(0)
    assert session.close.called
    _, _, session, activity = setup_activity()
    session._mic_paused = True
    with pytest.raises(ValueError):
        activity.request_transition(True, 3)
    session._mic_paused = False
    for seconds in [0, 9, True, 1.5]:
        with pytest.raises(ValueError):
            activity.request_transition(True, seconds)


@pytest.mark.parametrize("listen", [False, True])
async def test_native_followup_uses_audio_drain_and_respects_opt_in(listen: bool) -> None:
    clock, fw, _session, activity = setup_activity()
    done = activity.begin_followup(lambda: True, follow_up=listen)
    assert activity.blocks_input()
    await activity.tick()
    assert not done.done()
    assert not any(m['type'] == 'audio.end' for m in fw.messages)
    track = RawAudioTrack(24000, auto_silence=False)
    activity.bind_track(track)
    pcm = b'\x00\x40' * 240
    await activity.provider_audio(pcm)
    await activity.tick()
    assert not done.done()
    written = track.add_audio_bytes(pcm)
    clock.advance(activity.QUIET_GAP + 0.1)
    await activity.tick()
    assert not done.done() and activity.blocks_input()
    await asyncio.wait_for(track.recv(), 1)
    await asyncio.wait_for(written, 1)
    track.stop()
    clock.advance(activity.QUIET_GAP + 0.1)
    await activity.tick()
    assert done.result() is True
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': listen}
    assert activity.state == ('listening' if listen else 'quiet')
    assert not activity.blocks_input()
    activity.end_followup()
    clock.advance(9)
    await activity.tick()
    assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': False}
    assert sum(m['type'] == 'audio.end' for m in fw.messages) == (2 if listen else 1)


@pytest.mark.parametrize("listen", [False, True])
async def test_native_followup_drains_during_continuous_provider_silence(listen: bool) -> None:
    clock, fw, _, activity = setup_activity()
    done = activity.begin_followup(lambda: True, follow_up=listen)
    track = RawAudioTrack(24000, auto_silence=False)
    client = SimpleNamespace(_audio_output_track=track, _can_send=lambda: True)

    async def write(frame: OutputAudioRawFrame) -> bool:
        return await SmallWebRTCClient.write_audio_frame(client, frame)

    output = SimpleNamespace(write_audio_frame=write)
    activity.bind_output(output)
    activity.bind_track(track)

    async def enqueue(pcm: bytes) -> asyncio.Task[bool]:
        await activity.provider_audio(pcm)
        writer = asyncio.create_task(output.write_audio_frame(OutputAudioRawFrame(pcm, 24000, 1)))
        await asyncio.sleep(0)
        assert not writer.done()
        return writer

    try:
        # "Hi." synthesized offline with eSpeak NG; no provider or voice recording needed.
        with wave.open(str(Path(__file__).with_name("fixtures") / "realtime-hi.wav"), "rb") as fixture:
            speech = fixture.readframes(fixture.getnframes())
        packet_bytes = 480  # 10 ms of mono 24 kHz PCM16.
        writer = await enqueue(speech)
        for offset in range(0, len(speech), packet_bytes):
            frame = await asyncio.wait_for(track.recv(), 1)
            assert frame.to_ndarray().tobytes() == speech[offset:offset + packet_bytes]
        assert await asyncio.wait_for(writer, 1)
        await activity.tick()
        assert fw.messages[-1] == {'type': 'audio.start', 'sample_rate': 24000}

        silence = bytes(packet_bytes)
        for packet in range(1, 106):
            clock.now = packet / 100
            writer = await enqueue(silence)
            # Observe the deadline with a provider write still in flight.
            await activity.tick()
            completed_while_writing = done.done()
            assert (await asyncio.wait_for(track.recv(), 1)).to_ndarray().tobytes() == silence
            assert await asyncio.wait_for(writer, 1)
            if clock() < activity.QUIET_GAP:
                assert not completed_while_writing and activity.blocks_input()
            else:
                assert completed_while_writing and done.result() is True
                assert fw.messages[-1] == {'type': 'audio.end', 'follow_up': listen}
        assert sum(m['type'] == 'audio.end' for m in fw.messages) == 1
    finally:
        track.stop()


async def test_native_followup_interruption_is_not_played() -> None:
    _clock, _fw, _session, activity = setup_activity()
    done = activity.begin_followup(lambda: True)
    await activity.interrupt()
    assert done.result() is False
