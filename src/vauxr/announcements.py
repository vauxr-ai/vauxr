"""Queue and stream spoken announcements on connected devices."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

import vauxr.devices.registry as registry
from vauxr.protocol import encode_text_message
from vauxr.speech.store import resolve
from vauxr.speech.wyoming_tts import synthesize
from vauxr.utils import make_binary_frame

if TYPE_CHECKING:
    from vauxr.agents.server import AgentServer

log = logging.getLogger("vauxr.button")


ANNOUNCEMENT_LIMIT = 8
ANNOUNCEMENT_TEXT_LIMIT = 2000
_ANNOUNCEMENT_CHECK = .05
_ANNOUNCEMENT_FRAME_SECONDS = .1
_ANNOUNCEMENT_PREFILL_SECONDS = .5
_ANNOUNCEMENT_DRAIN_MARGIN = .15
_ANNOUNCEMENT_PLAY_TIMEOUT = 180


class AnnouncementResult(Enum):
    SENT = "sent"
    QUEUED = "queued"
    FULL = "full"
    OFFLINE = "offline"
    UNAVAILABLE = "unavailable"


@dataclass
class _AnnouncementQueue:
    device: registry.DeviceEntry
    waiting: deque[str] = field(default_factory=deque)

    def matches(self, live: registry.DeviceEntry | None) -> bool:
        # Voice starts can republish the entry on the same authenticated socket.
        return (live is not None and live.ws is self.device.ws
                and live.binding is self.device.binding and not live.ws.closed
                and live.state != "offline")



_announcement_queues: dict[str, _AnnouncementQueue] = {}
_announcement_workers: set[asyncio.Task[None]] = set()


def _can_announce(device: registry.DeviceEntry, agent_server: AgentServer | None) -> bool:
    from vauxr.realtime.session import get_manager

    # The Agent owns a held follow-up before it takes the device's playback slot.
    # Checking only the registry's state could steal its first idle window.
    followups = getattr(agent_server, "_followups", None)
    if followups is not None and device.id in followups._tasks:
        return False
    manager = get_manager()
    return (device.state == "idle" and device.abort_event is None
            and device.id not in manager.followup_wakes and manager.followup_state(device) == "idle")


async def submit_announcement(
    device: registry.DeviceEntry, text: str, agent_server: AgentServer | None,
) -> AnnouncementResult:
    """Stream on an idle device or enqueue without waiting for the current turn."""
    from vauxr.speech.store import get_store

    queue = _announcement_queues.get(device.id)
    if registry.get(device.id) is not device or device.ws.closed or device.state == "offline":
        return AnnouncementResult.OFFLINE
    if get_store().chat_only(device.id):
        await _send_text(device.ws, {"type": "error", "code": "VOICE_CONFLICT",
                                    "message": get_store().no_voice_message()})
        return AnnouncementResult.UNAVAILABLE

    if queue is not None and not queue.matches(device):
        queue = None
    if (queue is None or not queue.waiting) and _can_announce(device, agent_server):
        return await _play_announcement(device, text)

    if queue is None:
        queue = _AnnouncementQueue(device)
        _announcement_queues[device.id] = queue
        task = asyncio.create_task(_drain_announcements(queue, agent_server))
        _announcement_workers.add(task)
        task.add_done_callback(_announcement_workers.discard)
    if len(queue.waiting) >= ANNOUNCEMENT_LIMIT:
        return AnnouncementResult.FULL
    queue.waiting.append(text)
    return AnnouncementResult.QUEUED


async def shutdown() -> None:
    """Cancel all active announcement drain workers on server shutdown."""
    tasks = list(_announcement_workers)
    _announcement_queues.clear()
    _announcement_workers.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _drain_announcements(queue: _AnnouncementQueue, agent_server: AgentServer | None) -> None:
    from vauxr.speech.store import get_store

    device_id = queue.device.id
    with registry.watch_state(device_id) as state_changed:
        try:
            while (device := registry.get(device_id)) is not None and queue.matches(device):
                if not queue.waiting or get_store().chat_only(device_id):
                    return
                if _can_announce(device, agent_server):
                    text = queue.waiting.popleft()
                    await _play_announcement(device, text)
                else:
                    state_changed.clear()
                    live = registry.get(device_id)
                    if live is None or not queue.matches(live) or _can_announce(live, agent_server):
                        continue
                    try:
                        await asyncio.wait_for(state_changed.wait(), _ANNOUNCEMENT_CHECK)
                    except TimeoutError:
                        pass
        except Exception:
            log.exception("announcement queue failed for %s", device_id)
        finally:
            if _announcement_queues.get(device_id) is queue:
                del _announcement_queues[device_id]


async def _play_announcement(device: registry.DeviceEntry, text: str) -> AnnouncementResult:
    # Reserve before yielding; follow-ups already use the same playback state
    # and user wake/disconnect paths abort it without waiting for the provider.
    abort = asyncio.Event()
    device.abort_event = abort
    registry.set_state(device.id, "speaking")

    def owns() -> bool:
        return (registry.get(device.id) is device and device.abort_event is abort
                and device.state == "speaking" and not device.ws.closed and not abort.is_set())

    async def wait_for_loss() -> None:
        while owns():
            try:
                await asyncio.wait_for(abort.wait(), _ANNOUNCEMENT_CHECK)
            except TimeoutError:
                pass

    playback = asyncio.create_task(announce_to_device(device, text, abort=abort, owns=owns))
    interrupted = asyncio.create_task(wait_for_loss())
    try:
        async with asyncio.timeout(_ANNOUNCEMENT_PLAY_TIMEOUT):
            await asyncio.wait((playback, interrupted), return_when=asyncio.FIRST_COMPLETED)
        if playback.done() and playback.result() and owns():
            return AnnouncementResult.SENT
    except (TimeoutError, ConnectionError, RuntimeError):
        log.warning("announcement playback failed for %s", device.id)
        playback.cancel()
        await asyncio.gather(playback, return_exceptions=True)
        if owns():
            try:
                await asyncio.wait_for(_send_text(device.ws, {"type": "audio.end"}), 1)
            except (TimeoutError, ConnectionError, RuntimeError):
                pass
    finally:
        for task in (playback, interrupted):
            task.cancel()
        await asyncio.gather(playback, interrupted, return_exceptions=True)
        if registry.get(device.id) is device and device.abort_event is abort:
            device.abort_event = None
            if device.state == "speaking":
                registry.set_state(device.id, "idle")
    return AnnouncementResult.UNAVAILABLE


async def announce_to_device(
    device: registry.DeviceEntry, text: str, *, abort: asyncio.Event | None = None,
    owns: Callable[[], bool] = lambda: True,
) -> bool:
    """Synthesize ``text`` and stream it as 0x03 announce frames."""
    from vauxr.speech.store import get_store

    if not owns():
        return False
    if get_store().chat_only(device.id):
        await _send_text(device.ws, {"type": "error", "code": "VOICE_CONFLICT",
                                    "message": get_store().no_voice_message()})
        return False
    if abort is None:
        abort = asyncio.Event()
    rate: int | None = None
    started = False

    def on_rate(value: int) -> None:
        nonlocal rate
        rate = value

    loop = asyncio.get_running_loop()
    drain_until = 0.0
    chunk_count = 0
    succeeded = True
    try:
        selection = resolve(device.id)
        async with aclosing(synthesize(
            text, device_id=device.id, selection=selection, target_rate=device.output_sample_rate,
            abort_event=abort, on_sample_rate=on_rate,
        )) as chunks:
            async for chunk in chunks:
                if not owns():
                    return False
                if not started and rate is not None:
                    await _send_text(device.ws, {"type": "audio.start", "sample_rate": rate})
                    started = True
                    if not owns():
                        return False
                bytes_per_second = 2 * (rate or device.output_sample_rate or 16000)
                frame_size = 2 * max(1, int(bytes_per_second / 2 * _ANNOUNCEMENT_FRAME_SECONDS))
                for offset in range(0, len(chunk), frame_size):
                    # Bound buffered PCM and leave the speaker time to drain
                    # before the next FIFO entry. Firmware does not acknowledge
                    # consumption, so use a conservative PCM-duration estimate.
                    delay = drain_until - loop.time() - _ANNOUNCEMENT_PREFILL_SECONDS
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if not owns():
                        return False
                    frame = chunk[offset:offset + frame_size]
                    await _send_bytes(device.ws, make_binary_frame(0x03, registry.next_seq(device.id), frame))
                    now = loop.time()
                    if drain_until <= now:
                        drain_until = now + _ANNOUNCEMENT_DRAIN_MARGIN
                    drain_until += len(frame) / bytes_per_second
                    chunk_count += 1
    except Exception as err:  # noqa: BLE001
        succeeded = False
        log.error("TTS error for announce to %s: %s", device.id, err)
        if owns():
            await _send_text(device.ws, {"type": "error", "code": "TTS_ERROR",
                                        "message": "Selected speech provider unavailable"})

    if not owns():
        return False
    await _send_text(device.ws, {"type": "audio.end"})
    if chunk_count:
        await asyncio.sleep(max(0.0, drain_until - loop.time()) + _ANNOUNCEMENT_DRAIN_MARGIN)
    log.info("announce: done %s, %d chunks sent", device.id, chunk_count)
    return succeeded


async def _send_text(ws: Any, obj: dict[str, Any]) -> None:
    if getattr(ws, "closed", False):
        return
    try:
        await ws.send_str(encode_text_message(obj))
    except ConnectionResetError:
        pass


async def _send_bytes(ws: Any, data: bytes) -> None:
    if getattr(ws, "closed", False):
        return
    try:
        await ws.send_bytes(data)
    except ConnectionResetError:
        pass
