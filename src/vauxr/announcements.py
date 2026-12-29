"""Queue and stream spoken announcements and proactive speech on connected devices."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

import vauxr.devices.registry as registry
from vauxr.protocol import encode_text_message
from vauxr.speech.store import resolve
from vauxr.speech.tts import synthesize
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
class SpeechItem:
    """One queued 0x03 push-audio or proactive speech entry."""

    play: Callable[[registry.DeviceEntry], Awaitable[str]]
    owner: object | None = None
    group: object | None = None
    deadline: float | None = None
    check: Callable[[registry.DeviceEntry, float], tuple[str, str] | None] | None = None
    can_play: Callable[[registry.DeviceEntry], bool] | None = None
    on_wait: Callable[[registry.ConnectionState], Awaitable[None]] | None = None
    on_done: Callable[[str, str], Awaitable[None]] | None = None


@dataclass
class _AnnouncementQueue:
    device: registry.DeviceEntry
    waiting: deque[SpeechItem] = field(default_factory=deque)
    active: SpeechItem | None = None
    active_task: asyncio.Task[str] | None = None
    task: asyncio.Task[None] | None = None
    disconnected: bool = False
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)

    def matches(self, live: registry.DeviceEntry | None) -> bool:
        # Voice starts can republish the entry on the same authenticated socket.
        return (live is not None and live.ws is self.device.ws
                and live.binding is self.device.binding and not live.ws.closed
                and live.state != "offline")


_announcement_queues: dict[str, _AnnouncementQueue] = {}
_announcement_workers: set[asyncio.Task[None]] = set()


def _can_announce(device: registry.DeviceEntry) -> bool:
    from vauxr.realtime.session import get_manager

    manager = get_manager()
    return (device.state == "idle" and device.abort_event is None
            and device.id not in manager.followup_wakes and manager.followup_state(device) == "idle")


def can_play_immediately(
    device: registry.DeviceEntry, *, ready: bool | None = None,
) -> bool:
    """Return True if device is ready and has no active or queued push audio."""
    queue = _announcement_queues.get(device.id)
    if queue is not None and not queue.disconnected and queue.matches(device):
        if queue.active is not None or queue.waiting:
            return False
    return _can_announce(device) if ready is None else ready


def enqueue_speech(
    device: registry.DeviceEntry,
    item: SpeechItem,
    *,
    limit: int = ANNOUNCEMENT_LIMIT,
) -> AnnouncementResult:
    """Reserve a slot on the device single FIFO queue and start its drain worker."""
    if registry.get(device.id) is not device or device.ws.closed or device.state == "offline":
        return AnnouncementResult.OFFLINE

    queue = _announcement_queues.get(device.id)
    if queue is not None and (queue.disconnected or not queue.matches(device)):
        queue.disconnected = True
        queue.wakeup.set()
        queue = None

    if queue is not None and len(queue.waiting) >= limit:
        return AnnouncementResult.FULL

    if queue is None:
        queue = _AnnouncementQueue(device=device)
        _announcement_queues[device.id] = queue
        task = asyncio.create_task(_drain_announcements(queue))
        queue.task = task
        _announcement_workers.add(task)
        task.add_done_callback(_announcement_workers.discard)

    queue.waiting.append(item)
    queue.wakeup.set()
    return AnnouncementResult.QUEUED


async def submit_announcement(
    device: registry.DeviceEntry, text: str, agent_server: AgentServer | None = None,
    *, is_current: Callable[[], bool] | None = None,
    on_done: Callable[[str, str], Awaitable[None]] | None = None,
) -> AnnouncementResult:
    """Stream on an idle device or enqueue without waiting for the current turn."""
    from vauxr.speech.store import get_store

    _ = agent_server
    if is_current is not None and not is_current():
        return AnnouncementResult.UNAVAILABLE
    if registry.get(device.id) is not device or device.ws.closed or device.state == "offline":
        return AnnouncementResult.OFFLINE
    if get_store().chat_only(device.id):
        await _send_text(device.ws, {"type": "error", "code": "VOICE_CONFLICT",
                                    "message": get_store().no_voice_message()})
        return AnnouncementResult.UNAVAILABLE

    if can_play_immediately(device):
        return await _play_announcement(device, text, is_current=is_current)

    async def play_item(live: registry.DeviceEntry) -> str:
        if is_current is not None and not is_current():
            return AnnouncementResult.UNAVAILABLE.value
        return (await _play_announcement(live, text, is_current=is_current)).value

    def check_item(live: registry.DeviceEntry, _now: float) -> tuple[str, str] | None:
        if is_current is not None and not is_current():
            return ("unavailable", "route_changed")
        if get_store().chat_only(live.id):
            return ("unavailable", "chat_only")
        return None

    return enqueue_speech(
        device,
        SpeechItem(play=play_item, check=check_item, on_done=on_done),
        limit=ANNOUNCEMENT_LIMIT,
    )


def disconnect_device(device_id: str, ws: object | None = None) -> None:
    """Cancel queued speech for a disconnected device socket."""
    queue = _announcement_queues.get(device_id)
    if queue is None:
        return
    if ws is not None and queue.device.ws is not ws:
        return
    queue.disconnected = True
    queue.wakeup.set()


def disconnect_owner(owner: object) -> None:
    """Drop queued/active speech belonging to a disconnected owner (e.g. agent WS)."""
    for queue in list(_announcement_queues.values()):
        queue.waiting = deque(item for item in queue.waiting if item.owner is not owner)
        if queue.active is not None and queue.active.owner is owner:
            if queue.active_task is not None and not queue.active_task.done():
                queue.active_task.cancel()
        queue.wakeup.set()


async def close_group(group: object) -> None:
    """Cancel and await cleanup of all queued/active speech belonging to group."""
    tasks_to_await: list[asyncio.Task[None]] = []
    for queue in list(_announcement_queues.values()):
        queue.waiting = deque(item for item in queue.waiting if item.group is not group)
        active_owned = queue.active is not None and queue.active.group is group
        if active_owned and queue.active_task is not None and not queue.active_task.done():
            queue.active_task.cancel()
        if not queue.waiting and (queue.active is None or active_owned):
            if queue.task is not None and not queue.task.done():
                queue.task.cancel()
                tasks_to_await.append(queue.task)
        else:
            queue.wakeup.set()
    if tasks_to_await:
        await asyncio.gather(*tasks_to_await, return_exceptions=True)


async def shutdown() -> None:
    """Cancel all active announcement drain workers on server shutdown."""
    tasks = list(_announcement_workers)
    _announcement_queues.clear()
    _announcement_workers.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _cancel_remaining(queue: _AnnouncementQueue, reason: str) -> None:
    while queue.waiting:
        item = queue.waiting.popleft()
        if item.on_done is not None:
            await item.on_done("cancelled", reason)


async def _drain_announcements(queue: _AnnouncementQueue) -> None:
    from vauxr.realtime.session import get_manager

    device_id = queue.device.id
    manager = get_manager()
    loop = asyncio.get_running_loop()
    with registry.watch_state(device_id) as state_changed:
        try:
            while True:
                if not queue.waiting:
                    return
                if queue.disconnected:
                    await _cancel_remaining(queue, "route_or_connection_lost")
                    return
                live = registry.get(device_id)
                if not queue.matches(live):
                    await _cancel_remaining(queue, "route_or_connection_lost")
                    return
                assert live is not None
                now = loop.time()

                # Drop invalid/expired entries synchronously before any await so
                # newly appended items are never lost while sending callbacks.
                dropped: list[tuple[SpeechItem, tuple[str, str]]] = []
                kept: deque[SpeechItem] = deque()
                while queue.waiting:
                    candidate = queue.waiting.popleft()
                    outcome = candidate.check(live, now) if candidate.check is not None else None
                    if outcome is not None:
                        dropped.append((candidate, outcome))
                    else:
                        kept.append(candidate)
                queue.waiting = kept
                for candidate, outcome in dropped:
                    if candidate.on_done is not None:
                        await candidate.on_done(*outcome)

                if not queue.waiting:
                    return

                head = queue.waiting[0]
                ready = head.can_play(live) if head.can_play is not None else _can_announce(live)
                if ready:
                    item = queue.waiting.popleft()
                    queue.active = item
                    play_task = asyncio.create_task(item.play(live))
                    queue.active_task = play_task
                    try:
                        status = await play_task
                    except asyncio.CancelledError:
                        current_task = asyncio.current_task()
                        if current_task is not None and current_task.cancelling():
                            raise
                        continue
                    finally:
                        queue.active = None
                        queue.active_task = None
                    if item.on_done is not None:
                        await item.on_done(status, "")
                    continue

                state = manager.followup_state(live)
                for pending in list(queue.waiting):
                    if pending.on_wait is not None:
                        await pending.on_wait(state)

                state_changed.clear()
                queue.wakeup.clear()
                live_after = registry.get(device_id)
                if queue.disconnected or not queue.matches(live_after):
                    continue
                if live_after is not None and queue.waiting:
                    next_head = queue.waiting[0]
                    if (next_head.can_play(live_after) if next_head.can_play is not None
                            else _can_announce(live_after)):
                        continue
                deadlines = [p.deadline for p in queue.waiting if p.deadline is not None]
                wait_for = _ANNOUNCEMENT_CHECK
                if deadlines:
                    wait_for = min(wait_for, max(0.0, min(deadlines) - loop.time()))
                if wait_for > 0:
                    state_wait = asyncio.create_task(state_changed.wait())
                    queue_wait = asyncio.create_task(queue.wakeup.wait())
                    try:
                        await asyncio.wait(
                            (state_wait, queue_wait),
                            timeout=wait_for,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        for waiter in (state_wait, queue_wait):
                            waiter.cancel()
                        await asyncio.gather(state_wait, queue_wait, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("announcement queue failed for %s", device_id)
        finally:
            if queue.active_task is not None and not queue.active_task.done():
                queue.active_task.cancel()
                await asyncio.gather(queue.active_task, return_exceptions=True)
            queue.active = None
            queue.active_task = None
            if _announcement_queues.get(device_id) is queue:
                del _announcement_queues[device_id]
            registry.notify_state_change(device_id)


async def _play_announcement(
    device: registry.DeviceEntry, text: str, *, is_current: Callable[[], bool] | None = None,
) -> AnnouncementResult:
    # Reserve before yielding; follow-ups already use the same playback state
    # and user wake/disconnect paths abort it without waiting for the provider.
    abort = asyncio.Event()
    device.abort_event = abort
    registry.set_state(device.id, "speaking")

    def owns() -> bool:
        return (registry.get(device.id) is device and device.abort_event is abort
                and device.state == "speaking" and not device.ws.closed and not abort.is_set()
                and (is_current is None or is_current()))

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
    """Synthesize text and stream it as 0x03 announce frames."""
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
