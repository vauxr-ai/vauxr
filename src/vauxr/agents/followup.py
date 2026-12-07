"""Connection-scoped delivery of asynchronous voice replies."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import aclosing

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


class Followups:
    def __init__(self) -> None:
        self._tasks: dict[str, tuple[object, asyncio.Task[None]]] = {}

    def disconnect(self, peer: object) -> None:
        for device_id, (owner, task) in list(self._tasks.items()):
            if owner is peer:
                self._tasks.pop(device_id)
                task.cancel()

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
        if device_id in self._tasks or len(binding.followup_keys) >= _MAX_KEYS:
            await result("rejected", "capacity")
            return

        binding.followup_keys.add(key)
        manager = get_manager()
        deadline = asyncio.get_running_loop().time() + HOLD_SECONDS
        initial = manager.followup_state(entry)
        revision = binding.prompt_revision

        async def deliver() -> None:
            held = False
            listening = initial == "listening"
            try:
                while valid():
                    live = registry.get(device_id)
                    if live is None:
                        break
                    state = manager.followup_state(live)
                    if ((listening or binding.listening_prompt_revision >= revision)
                            and binding.prompt_revision != revision):
                        await result("cancelled", "new_user_prompt")
                        return
                    if asyncio.get_running_loop().time() >= deadline:
                        await result("expired")
                        return
                    # Preserve held ordering even if the device became idle before
                    # this task was first scheduled.
                    if not held and (initial != "idle" or state != "idle"):
                        held = True
                        await result("held")
                        continue
                    if state == "idle":
                        # Select once using this authenticated hello, never a
                        # remembered device capability or the native result.
                        if ("realtime.followup" in live.binding.capabilities
                                and get_store().voice_settings(device_id)["mode"] == "realtime"):
                            from vauxr.realtime.followup import play

                            status = await play(manager, live, text, valid, follow_up=follow_up)
                        else:
                            status = await _play(live, text, valid, follow_up=follow_up)
                        await result(status)
                        return
                    listening |= state == "listening"
                    await asyncio.sleep(_CHECK_SECONDS)
                await result("cancelled", "route_or_connection_lost")
            finally:
                if self._tasks.get(device_id, (None, None))[1] is asyncio.current_task():
                    self._tasks.pop(device_id, None)

        # Reserve before any await so a second request cannot start playback.
        self._tasks[device_id] = (peer, asyncio.create_task(deliver()))


async def _play(
    entry: registry.DeviceEntry, text: str, valid: Callable[[], bool], *, follow_up: bool = False,
) -> str:
    from vauxr.realtime.session import get_manager

    abort = asyncio.Event()
    entry.abort_event = abort
    entry.state = "speaking"
    device_id = entry.id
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
                    await entry.ws.send_bytes(make_binary_frame(0x02, registry.next_seq(device_id), frame))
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
                entry.state = "idle"
        if registry.get(device_id) is entry and entry.abort_event is abort:
            entry.abort_event = None
        abort.set()
