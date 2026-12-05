from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from vauxr.agents import followup
from vauxr.devices import registry


class Speaker:
    closed = False

    def __init__(self) -> None:
        self.control: list[dict[str, object]] = []
        self.frames: list[tuple[float, bytes]] = []

    async def send_json(self, frame: dict[str, object]) -> None:
        self.control.append(frame)

    async def send_bytes(self, frame: bytes) -> None:
        self.frames.append((asyncio.get_running_loop().time(), frame))


@pytest.fixture
def speaker(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator:
    ws = Speaker()
    entry = registry.register("paced-speaker", ws)
    entry.output_sample_rate = 16000
    manager = SimpleNamespace(seed_followup_context=AsyncMock(), send_prompt_audio_end=AsyncMock(return_value=True))
    monkeypatch.setattr("vauxr.realtime.session.get_manager", lambda: manager)
    monkeypatch.setattr(followup, "resolve", lambda _device_id: None)
    try:
        yield ws, entry, manager
    finally:
        registry.unregister(entry.id)


@pytest.mark.parametrize("stall", ["provider", "socket"])
async def test_prefill_and_no_catch_up(speaker, monkeypatch: pytest.MonkeyPatch, stall: str) -> None:
    ws, entry, manager = speaker
    rate = 24000  # Use the effective rate reported by TTS, not the device hint.
    pcm = b"\x01\x02" * rate

    async def synth(_text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        on_sample_rate(rate)
        yield pcm  # Oversized provider event crosses the prefill boundary.
        if stall == "provider":
            await asyncio.sleep(.31)
        yield pcm[:9600]  # 200 ms; must not be flushed in a catch-up burst.

    if stall == "socket":
        send = ws.send_bytes

        async def slow_send(frame: bytes) -> None:
            if len(ws.frames) == 11:
                await asyncio.sleep(.31)
            await send(frame)

        monkeypatch.setattr(ws, "send_bytes", slow_send)
    monkeypatch.setattr(followup, "synthesize", synth)
    assert await followup._play(entry, "test", lambda: True) == "played"
    assert ws.control == [{"type": "audio.start", "sample_rate": rate}]
    times, frames = zip(*ws.frames, strict=True)
    assert [f[:3] for f in frames] == [b"\x02" + i.to_bytes(2, "big") for i in range(1, len(frames) + 1)]
    assert b"".join(f[3:] for f in frames) == pcm + pcm[:9600]
    assert sum(len(f) - 3 for f in frames[:8]) == 36000  # .75s prefill
    assert all(len(f) - 3 <= 4800 for f in frames)
    assert times[9] - times[8] >= .085  # At most one 100ms slice immediately after prefill.
    assert times[-1] - times[-2] >= .085
    manager.send_prompt_audio_end.assert_awaited_once_with(entry.id, follow_up=True)


@pytest.mark.parametrize("loss", ["abort", "route", "peer", "task"])
@pytest.mark.parametrize("blocked", ["provider", "pacer", "socket"])
async def test_cancels_pending_playback(speaker, monkeypatch: pytest.MonkeyPatch, loss: str, blocked: str) -> None:
    ws, entry, manager = speaker
    waiting = asyncio.Event()
    closed = asyncio.Event()

    async def synth(_text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        try:
            on_sample_rate(16000)
            if blocked == "provider":
                yield b"\0\0"
                waiting.set()
                await asyncio.Future()
            else:
                yield b"\0\0" * 32000
        finally:
            closed.set()

    real_send = ws.send_bytes

    async def send(frame: bytes) -> None:
        if blocked == "socket":
            waiting.set()
            await asyncio.Future()
        await real_send(frame)
        if len(ws.frames) == 9:  # Prefill plus one paced slice, before its 100ms sleep.
            waiting.set()

    monkeypatch.setattr(ws, "send_bytes", send)
    monkeypatch.setattr(followup, "synthesize", synth)
    monkeypatch.setattr(followup, "_CHECK_SECONDS", .005)
    valid = True
    task = asyncio.create_task(followup._play(entry, "test", lambda: valid))
    await asyncio.wait_for(waiting.wait(), 1)
    if loss == "abort":
        assert entry.abort_event is not None
        entry.abort_event.set()
    elif loss == "route":
        valid = False
    elif loss == "peer":
        registry.register(entry.id, Speaker())
    else:
        task.cancel()
    count = len(ws.frames)
    if loss == "task":
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, .08)
    else:
        assert await asyncio.wait_for(task, .08) == "cancelled"
    assert closed.is_set()
    assert len(ws.frames) == count
    assert entry.abort_event is None or loss == "peer"
    assert not any(call.kwargs["follow_up"] for call in manager.send_prompt_audio_end.await_args_list)


@pytest.mark.parametrize("blocked", ["provider", "socket"])
async def test_stalled_io_is_bounded(speaker, monkeypatch: pytest.MonkeyPatch, blocked: str) -> None:
    ws, entry, manager = speaker

    async def synth(_text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        on_sample_rate(16000)
        yield b"\0\0"
        await asyncio.Future()

    async def stalled_send(_frame: bytes) -> None:
        await asyncio.Future()

    if blocked == "socket":
        monkeypatch.setattr(ws, "send_bytes", stalled_send)
    monkeypatch.setattr(followup, "synthesize", synth)
    monkeypatch.setattr(followup, "_PLAY_STALL_SECONDS", .02)
    assert await asyncio.wait_for(followup._play(entry, "test", lambda: True), .25) == "rejected"
    manager.send_prompt_audio_end.assert_awaited_once_with(entry.id, follow_up=False)


async def test_long_playback_budget_tracks_pcm_duration(speaker, monkeypatch: pytest.MonkeyPatch) -> None:
    _ws, entry, manager = speaker
    loop = asyncio.get_running_loop()
    real_time = loop.time
    offset = 0.0

    async def synth(_text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        on_sample_rate(16000)
        for _ in range(700):
            yield b"\0\0" * 1600

    real_sleep = asyncio.sleep

    async def advance(delay: float) -> None:
        nonlocal offset
        offset += delay
        await real_sleep(0)

    monkeypatch.setattr(loop, "time", lambda: real_time() + offset)
    monkeypatch.setattr(followup.asyncio, "sleep", advance)
    monkeypatch.setattr(followup, "synthesize", synth)
    try:
        assert await followup._play(entry, "x" * 2000, lambda: True) == "played"
        assert offset >= 68
        manager.send_prompt_audio_end.assert_awaited_once_with(entry.id, follow_up=True)
    finally:
        monkeypatch.setattr(loop, "time", real_time)
