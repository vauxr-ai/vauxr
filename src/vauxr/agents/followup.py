"""Connection-scoped delivery of asynchronous voice replies."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field

from vauxr.auth.policy import Operation, Role, allowed
from vauxr.auth.service import current
from vauxr.devices import registry
from vauxr.pipeline import strip_follow_up_tag
from vauxr.speech.store import get_store, resolve
from vauxr.speech.wyoming_tts import synthesize
from vauxr.utils import make_binary_frame

log = logging.getLogger(__name__)

HOLD_SECONDS = 30.0
_PLAY_OVERHEAD_SECONDS = 60.0
_PLAY_STALL_SECONDS = 30.0
_MAX_AUDIO_SECONDS = 300
_PREFILL_SECONDS = 0.75
_FRAME_SECONDS = 0.1
# The firmware initially waits for 300 ms of PCM and re-buffers after underruns.
_DEVICE_PREFILL_SECONDS = 0.30
_DRAIN_MARGIN_SECONDS = 0.15
_CHECK_SECONDS = 0.05
_MAX_KEYS = 1024
FOLLOWUP_QUEUE_LIMIT = 16


@dataclass
class _QueuedFollowup:
    peer: object
    device_id: str
    key: str
    text: str
    follow_up: bool
    valid: Callable[[], bool]
    result: Callable[[str, str], Awaitable[None]]
    deadline: float
    revision: int
    initial: registry.ConnectionState
    listening: bool
    held: bool = False


@dataclass
class _DeviceQueue:
    device_id: str
    ws: object
    binding: registry.ConnectionBinding
    items: deque[_QueuedFollowup] = field(default_factory=deque)
    active: _QueuedFollowup | None = None
    disconnected: bool = False
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)

    def matches(self, live: registry.DeviceEntry | None) -> bool:
        return (
            live is not None
            and live.ws is self.ws
            and live.binding is self.binding
            and not live.ws.closed
            and live.state != "offline"
        )


class Followups:
    def __init__(self) -> None:
        self._queues: dict[str, _DeviceQueue] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def disconnect(self, peer: object) -> None:
        for device_id, queue in list(self._queues.items()):
            queue.items = deque(item for item in queue.items if item.peer is not peer)
            active_owned = queue.active is not None and queue.active.peer is peer
            if active_owned or (queue.active is None and not queue.items):
                task = self._tasks.pop(device_id, None)
                self._queues.pop(device_id, None)
                if task is not None:
                    task.cancel()
            else:
                queue.wakeup.set()

    def disconnect_device(self, device_id: str, ws: object | None = None) -> None:
        queue = self._queues.get(device_id)
        if queue is None:
            return
        if ws is not None and queue.ws is not ws:
            return
        queue.disconnected = True
        queue.wakeup.set()

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        self._queues.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def submit(
        self, peer: object, frame: dict[str, object], selected: Callable[[], bool],
        reply: Callable[[dict[str, str]], Awaitable[None]],
    ) -> None:
        from vauxr.realtime.session import get_manager

        device_id, key, script = (frame.get(k) for k in ("deviceId", "idempotencyKey", "text"))
        if not isinstance(device_id, str) or not isinstance(key, str):
            return

        async def result(status: str, reason: str = "") -> None:
            payload = {"type": "agent.followup.result", "deviceId": device_id,
                       "idempotencyKey": key, "status": status}
            if reason:
                payload["reason"] = reason
            await reply(payload)

        if (set(frame) != {"type", "deviceId", "idempotencyKey", "text"}
                or not 1 <= len(device_id) <= 256 or not 1 <= len(key) <= 128
                or not isinstance(script, str) or not 1 <= len(script.strip()) <= 2000
                or len(script) > 2000):
            await result("rejected", "invalid_request")
            return
        text = strip_follow_up_tag(script)
        follow_up = "[[follow_up]]" in script
        if not text:
            await result("rejected", "invalid_request")
            return
        if not selected():
            await result("rejected", "inactive_route")
            return
        entry = registry.get(device_id)
        if entry is None or entry.ws.closed or entry.state == "offline":
            await result("offline")
            return
        binding = entry.binding
        ws = entry.ws

        def enrolled() -> bool:
            principal = binding.principal
            return (principal is not None and principal.role == Role.DEVICE and current(principal)
                    and allowed(principal, Operation.DEVICE_AUDIO, resource=device_id))

        def valid() -> bool:
            live = registry.get(device_id)
            return (selected() and live is not None and live.ws is ws and live.binding is binding
                    and not ws.closed and live.state != "offline" and enrolled()
                    and not get_store().chat_only(device_id))

        if not enrolled():
            await result("rejected", "unauthenticated_device")
            return
        if get_store().chat_only(device_id):
            await result("rejected", "chat_only")
            return
        if key in binding.followup_keys:
            await result("duplicate")
            return
        if len(binding.followup_keys) >= _MAX_KEYS:
            await result("rejected", "capacity")
            return

        queue = self._queues.get(device_id)
        if queue is not None and (queue.disconnected or queue.ws is not ws or queue.binding is not binding):
            queue.disconnected = True
            queue.wakeup.set()
            queue = None
        if queue is not None and len(queue.items) >= FOLLOWUP_QUEUE_LIMIT:
            await result("rejected", "capacity")
            return

        binding.followup_keys.add(key)
        manager = get_manager()
        deadline = asyncio.get_running_loop().time() + HOLD_SECONDS
        initial = manager.followup_state(entry)
        revision = binding.prompt_revision
        must_hold = initial != "idle" or (
            queue is not None and (queue.active is not None or bool(queue.items))
        )
        item = _QueuedFollowup(
            peer=peer,
            device_id=device_id,
            key=key,
            text=text,
            follow_up=follow_up,
            valid=valid,
            result=result,
            deadline=deadline,
            revision=revision,
            initial=initial,
            listening=initial == "listening",
            held=must_hold,
        )
        # Reserve before any await so concurrent requests serialize in FIFO order.
        if queue is None:
            queue = _DeviceQueue(device_id=device_id, ws=ws, binding=binding)
            self._queues[device_id] = queue
            self._tasks[device_id] = asyncio.create_task(self._drain(queue))
        queue.items.append(item)
        queue.wakeup.set()
        if must_hold:
            await result("held")

    async def _cancel_remaining(self, queue: _DeviceQueue, reason: str) -> None:
        while queue.items:
            item = queue.items.popleft()
            await item.result("cancelled", reason)

    async def _drain(self, queue: _DeviceQueue) -> None:
        from vauxr.realtime.session import get_manager

        device_id = queue.device_id
        manager = get_manager()
        loop = asyncio.get_running_loop()
        with registry.watch_state(device_id) as state_changed:
            try:
                while True:
                    if not queue.items:
                        return
                    if queue.disconnected:
                        await self._cancel_remaining(queue, "route_or_connection_lost")
                        return
                    live = registry.get(device_id)
                    if not queue.matches(live):
                        await self._cancel_remaining(queue, "route_or_connection_lost")
                        return
                    assert live is not None
                    state = manager.followup_state(live)
                    now = loop.time()

                    next_item: _QueuedFollowup | None = None
                    while queue.items:
                        head = queue.items[0]
                        if not head.valid():
                            queue.items.popleft()
                            await head.result("cancelled", "route_or_connection_lost")
                            continue
                        if ((head.listening or queue.binding.listening_prompt_revision >= head.revision)
                                and queue.binding.prompt_revision != head.revision):
                            queue.items.popleft()
                            await head.result("cancelled", "new_user_prompt")
                            continue
                        if now >= head.deadline:
                            queue.items.popleft()
                            await head.result("expired")
                            continue
                        next_item = head
                        break

                    if next_item is None:
                        return

                    if state == "idle":
                        if not next_item.held and next_item.initial != "idle":
                            next_item.held = True
                            await next_item.result("held")
                            continue
                        item = queue.items.popleft()
                        queue.active = item
                        try:
                            # Select once using this authenticated hello, never a
                            # remembered device capability or the native result.
                            if ("realtime.followup" in live.binding.capabilities
                                    and get_store().voice_settings(device_id)["mode"] == "live"):
                                from vauxr.realtime.followup import play

                                status = await play(
                                    manager, live, item.text, item.valid, follow_up=item.follow_up,
                                )
                            else:
                                status = await _play(live, item.text, item.valid, follow_up=item.follow_up)
                        finally:
                            queue.active = None
                        await item.result(status)
                        continue

                    for pending in list(queue.items):
                        if not pending.held:
                            pending.held = True
                            await pending.result("held")
                        pending.listening |= state == "listening"

                    state_changed.clear()
                    queue.wakeup.clear()
                    live_after = registry.get(device_id)
                    if queue.disconnected or not queue.matches(live_after):
                        continue
                    if live_after is not None and manager.followup_state(live_after) == "idle":
                        continue
                    next_deadline = min(pending.deadline for pending in queue.items)
                    wait_for = min(_CHECK_SECONDS, max(0.0, next_deadline - loop.time()))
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
            finally:
                queue.active = None
                if self._tasks.get(device_id) is asyncio.current_task():
                    self._tasks.pop(device_id, None)
                if self._queues.get(device_id) is queue:
                    self._queues.pop(device_id, None)
                registry.notify_state_change(device_id)


async def _play(
    entry: registry.DeviceEntry, text: str, valid: Callable[[], bool], *, follow_up: bool = False,
) -> str:
    from vauxr.realtime.session import get_manager

    abort = asyncio.Event()
    entry.abort_event = abort
    device_id = entry.id
    registry.set_state(device_id, "speaking")
    rate: int | None = None
    started = False
    completed = False

    def on_rate(value: int) -> None:
        nonlocal rate
        rate = value

    def owns() -> bool:
        return (registry.get(device_id) is entry and entry.abort_event is abort and not abort.is_set()
                and entry.state == "speaking")

    loop = asyncio.get_running_loop()
    began = loop.time()

    async def stream() -> str:
        nonlocal started, completed
        sent = 0
        drain_until: float | None = None

        def deadline(audio_seconds: float) -> float:
            return min(loop.time() + _PLAY_STALL_SECONDS, began + _PLAY_OVERHEAD_SECONDS + audio_seconds)

        pcm = synthesize(
            text, device_id=device_id, selection=resolve(device_id),
            target_rate=entry.output_sample_rate, abort_event=abort, on_sample_rate=on_rate,
        )
        async with asyncio.timeout_at(deadline(0)) as watchdog, aclosing(pcm):
            async for chunk in pcm:
                if not chunk:
                    continue
                if rate is None or rate <= 0 or len(chunk) % 2:
                    raise ValueError("Follow-up TTS must provide a sample rate and aligned PCM16")
                bytes_per_second = rate * 2
                if sent + len(chunk) > _MAX_AUDIO_SECONDS * bytes_per_second:
                    raise ValueError("Follow-up audio is too long")
                if not owns() or not valid():
                    return "cancelled"
                if not started:
                    await entry.ws.send_json({"type": "audio.start", "sample_rate": rate})
                    started = True

                device_prefill = int(rate * _DEVICE_PREFILL_SECONDS) * 2
                frame_size = max(1, int(rate * _FRAME_SECONDS)) * 2
                for offset in range(0, len(chunk), frame_size):
                    frame = chunk[offset:offset + frame_size]
                    duration = len(frame) / bytes_per_second
                    if drain_until is not None:
                        # Limit the rolling lead, not the rate of each send.
                        # After a stall only one buffer's worth can refill.
                        delay = drain_until - loop.time() + duration - _PREFILL_SECONDS
                        if delay > 0:
                            await asyncio.sleep(delay)
                    if not owns() or not valid():
                        return "cancelled"
                    await entry.ws.send_bytes(make_binary_frame(0x03, registry.next_seq(device_id), frame))
                    sent += len(frame)
                    now = loop.time()
                    if drain_until is None:
                        if sent >= device_prefill:
                            drain_until = now + sent / bytes_per_second + _DRAIN_MARGIN_SECONDS
                    elif drain_until <= now:
                        # Rebudget device rebuffering after a source or socket gap.
                        drain_until = now + duration + _DRAIN_MARGIN_SECONDS
                    else:
                        drain_until += duration
                    watchdog.reschedule(deadline(sent / bytes_per_second))
            if started and owns() and valid():
                # WS writes don't acknowledge speaker drain. Budget the whole
                # clip if it never filled the firmware's initial reserve (it
                # may actually remain queued there until audio.end).
                now = loop.time()
                if drain_until is None:
                    assert rate is not None
                    drain_until = now + sent / (2 * rate)
                delay = drain_until - now + _DRAIN_MARGIN_SECONDS
                if delay > 0:
                    await asyncio.sleep(delay)
                if not owns() or not valid():
                    return "cancelled"
                await manager.seed_followup_context(device_id, text)
                if owns() and valid() and await manager.send_prompt_audio_end(device_id, follow_up=follow_up):
                    completed = True
                    return "played"
            return "rejected" if owns() and valid() else "cancelled"

    async def wait_for_loss() -> None:
        while owns() and valid():
            try:
                await asyncio.wait_for(abort.wait(), _CHECK_SECONDS)
            except TimeoutError:
                pass

    manager = get_manager()
    playback = asyncio.create_task(stream())
    ownership = asyncio.create_task(wait_for_loss())
    try:
        done, _ = await asyncio.wait((playback, ownership), return_when=asyncio.FIRST_COMPLETED)
        return playback.result() if playback in done else "cancelled"
    except Exception:  # noqa: BLE001 - provider failures must stay inside this playback task.
        log.warning("Follow-up playback failed")
        return "rejected" if owns() and valid() else "cancelled"
    finally:
        for task in (playback, ownership):
            task.cancel()
        await asyncio.gather(playback, ownership, return_exceptions=True)
        if owns():
            if started and not completed and valid():
                # Release incomplete playback without reopening the mic.
                try:
                    async with asyncio.timeout(1):
                        await manager.send_prompt_audio_end(device_id, follow_up=False)
                except (TimeoutError, ConnectionError, RuntimeError):
                    pass
            if owns():
                registry.set_state(device_id, "idle")
        if registry.get(device_id) is entry and entry.abort_event is abort:
            entry.abort_event = None
        abort.set()
