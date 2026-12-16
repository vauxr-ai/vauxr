from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from vauxr.agents import announce_handler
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
    monkeypatch.setattr(announce_handler, "resolve", lambda _device_id: None)
    try:
        yield ws, entry, manager
    finally:
        registry.unregister(entry.id)


@pytest.mark.parametrize("stall", ["provider", "socket"])
async def test_rolling_prefill_refills_but_stays_bounded(
    speaker, monkeypatch: pytest.MonkeyPatch, stall: str,
) -> None:
    ws, entry, manager = speaker
    rate = 24000  # Use the effective rate reported by TTS, not the device hint.
    pcm = b"\x01\x02" * rate
    loop = asyncio.get_running_loop()
    real_time = loop.time
    now = real_time()

    async def advance(delay: float) -> None:
        nonlocal now
        now += delay

    async def synth(_text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        on_sample_rate(rate)
        yield pcm
        if stall == "provider":
            await advance(1)
        yield pcm

    if stall == "socket":
        send = ws.send_bytes

        async def slow_send(frame: bytes) -> None:
            if len(ws.frames) == 10:
                await advance(1)
            await send(frame)

        monkeypatch.setattr(ws, "send_bytes", slow_send)
    monkeypatch.setattr(loop, "time", lambda: now)
    monkeypatch.setattr(announce_handler.asyncio, "sleep", advance)
    monkeypatch.setattr(announce_handler, "synthesize", synth)
    try:
        assert await announce_handler._play(entry, "test", lambda: True) == "played"
    finally:
        monkeypatch.setattr(loop, "time", real_time)

    assert ws.control == [{"type": "audio.start", "sample_rate": rate}]
    times, frames = zip(*ws.frames, strict=True)
    assert [f[:3] for f in frames] == [b"\x03" + i.to_bytes(2, "big") for i in range(1, len(frames) + 1)]
    assert b"".join(f[3:] for f in frames) == pcm + pcm
    assert all(len(f) - 3 <= 4800 for f in frames)
    assert times[5] - times[0] == pytest.approx(0, abs=.001)
    assert times[6] - times[5] == pytest.approx(.1)
    assert times[10] - times[9] >= 1 - 1e-9
    assert times[15] - times[10] == pytest.approx(0, abs=.001)
    assert times[16] - times[15] == pytest.approx(.1)
    assert times[-1] - times[-2] == pytest.approx(.1)
    assert now - times[-1] == pytest.approx(.9)
    manager.send_prompt_audio_end.assert_awaited_once_with(entry.id, follow_up=False)


@pytest.mark.parametrize("listen", [False, True])
@pytest.mark.parametrize(("seconds", "after_last"), [(.2, .35), (.4, .7)])
async def test_waits_for_estimated_drain_before_seed_and_listen(
    speaker, monkeypatch: pytest.MonkeyPatch, seconds: float, after_last: float, listen: bool,
) -> None:
    ws, entry, manager = speaker
    loop = asyncio.get_running_loop()
    real_time = loop.time
    now = real_time()
    steps: list[str] = []

    async def advance(delay: float) -> None:
        nonlocal now
        assert steps == []
        assert len(ws.frames) == round(seconds / .1)
        now += delay

    async def synth(_text: str, *, on_sample_rate, **_kwargs: object) -> AsyncIterator[bytes]:
        on_sample_rate(16000)
        yield b"\0\0" * int(16000 * seconds)

    async def seed(_device_id: str, _text: str) -> None:
        assert now - ws.frames[-1][0] == pytest.approx(after_last)
        steps.append("seed")

    async def end(_device_id: str, *, follow_up: bool) -> bool:
        assert follow_up is listen
        steps.append("end")
        return True

    manager.seed_followup_context.side_effect = seed
    manager.send_prompt_audio_end.side_effect = end
    monkeypatch.setattr(loop, "time", lambda: now)
    monkeypatch.setattr(announce_handler.asyncio, "sleep", advance)
    monkeypatch.setattr(announce_handler, "synthesize", synth)
    try:
        assert await announce_handler._play(entry, "test", lambda: True, follow_up=listen) == "played"
    finally:
        monkeypatch.setattr(loop, "time", real_time)
    assert steps == ["seed", "end"]


@pytest.mark.parametrize("loss", ["abort", "route", "peer", "task"])
@pytest.mark.parametrize("blocked", ["provider", "pacer", "socket", "drain"])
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
            elif blocked == "drain":
                yield b"\0\0" * 6400
                waiting.set()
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
        if blocked == "pacer" and len(ws.frames) == 6:  # Before waiting to send the next slice.
            waiting.set()

    monkeypatch.setattr(ws, "send_bytes", send)
    monkeypatch.setattr(announce_handler, "synthesize", synth)
    monkeypatch.setattr(announce_handler, "_CHECK_SECONDS", .005)
    valid = True
    task = asyncio.create_task(announce_handler._play(entry, "test", lambda: valid))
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
    manager.seed_followup_context.assert_not_awaited()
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
    monkeypatch.setattr(announce_handler, "synthesize", synth)
    monkeypatch.setattr(announce_handler, "_PLAY_STALL_SECONDS", .02)
    assert await asyncio.wait_for(announce_handler._play(entry, "test", lambda: True), .25) == "rejected"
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
    monkeypatch.setattr(announce_handler.asyncio, "sleep", advance)
    monkeypatch.setattr(announce_handler, "synthesize", synth)
    try:
        assert await announce_handler._play(entry, "x" * 2000, lambda: True) == "played"
        assert offset >= 68
        manager.send_prompt_audio_end.assert_awaited_once_with(entry.id, follow_up=False)
    finally:
        monkeypatch.setattr(loop, "time", real_time)
