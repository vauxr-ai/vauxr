"""Connection-scoped delivery of asynchronous voice replies."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from vauxr.auth.policy import Operation, Role, allowed
from vauxr.auth.service import current
from vauxr.devices import registry
from vauxr.speech.store import get_store, resolve
from vauxr.speech.wyoming_tts import synthesize
from vauxr.utils import make_binary_frame

log = logging.getLogger(__name__)

HOLD_SECONDS = 30.0
_PLAY_SECONDS = 60.0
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

                            status = await play(manager, live, script.strip(), valid)
                        else:
                            status = await _play(live, script.strip(), valid)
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


async def _play(entry: registry.DeviceEntry, text: str, valid: Callable[[], bool]) -> str:
    from vauxr.realtime.session import get_manager

    abort = asyncio.Event()
    entry.abort_event = abort
    entry.state = "speaking"
    device_id = entry.id
    rate: int | None = None
    started = False

    def on_rate(value: int) -> None:
        nonlocal rate
        rate = value

    def owns() -> bool:
        return (registry.get(device_id) is entry and entry.abort_event is abort and not abort.is_set()
                and entry.state == "speaking")

    async def stream() -> bool:
        nonlocal started
        async for chunk in synthesize(
            text, device_id=device_id, selection=resolve(device_id),
            target_rate=entry.output_sample_rate, abort_event=abort, on_sample_rate=on_rate,
        ):
            if not owns() or not valid():
                return False
            if not started:
                await entry.ws.send_json({"type": "audio.start", "sample_rate": rate})
                started = True
            if not owns() or not valid():
                return False
            await entry.ws.send_bytes(make_binary_frame(0x02, registry.next_seq(device_id), chunk))
        return started

    manager = get_manager()
    try:
        async with asyncio.timeout(_PLAY_SECONDS):
            if await stream() and owns() and valid():
                await manager.seed_followup_context(device_id, text)
                if owns() and valid() and await manager.send_prompt_audio_end(device_id, follow_up=True):
                    return "played"
            return "rejected" if owns() and valid() else "cancelled"
    except Exception:  # noqa: BLE001 - provider failures must stay inside this playback task.
        log.warning("Follow-up playback failed")
        return "rejected" if valid() else "cancelled"
    finally:
        if owns():
            if started and valid():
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
