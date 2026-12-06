"""Dispatch action-button gestures using per-device mappings."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

import aiohttp

import vauxr.devices.registry as registry
import vauxr.web.webhooks as webhooks
from vauxr.devices.config import VALID_GESTURES, ButtonAction
from vauxr.pipeline import run_text_turn
from vauxr.protocol import encode_text_message
from vauxr.speech.store import resolve
from vauxr.utils import make_binary_frame
from vauxr.speech.wyoming_tts import synthesize

if TYPE_CHECKING:
    from vauxr.agents.server import AgentServer
    from vauxr.agents.openclaw import OpenClawClient

log = logging.getLogger("vauxr.button")


async def handle_device_button(
    *,
    device_id: str,
    button: str,
    gesture: str,
    openclaw_client: OpenClawClient | None,
    agent_server: AgentServer,
) -> None:
    if gesture not in VALID_GESTURES:
        log.warning("device.button unknown gesture %r from %s", gesture, device_id)
        return

    cfg = registry.get_config_for(device_id)
    actions = cfg.get("button_actions") or {}
    action: ButtonAction | None = actions.get(gesture) if isinstance(actions, dict) else None
    kind = (action or {}).get("kind") or "none"
    log.info(
        "device.button %s button=%s gesture=%s kind=%s",
        device_id,
        button,
        gesture,
        kind,
    )
    if not action or kind == "none":
        return

    if kind == "webhook":
        await _dispatch_webhook(device_id, button, gesture, action)
    elif kind == "announce":
        await _dispatch_announce(device_id, action.get("text") or "", agent_server)
    elif kind == "command":
        await _dispatch_command(device_id, action)
    elif kind == "prompt":
        await _dispatch_prompt(
            device_id,
            action.get("text") or "",
            openclaw_client,
            agent_server,
        )
    else:
        log.warning("device.button unhandled kind %r for %s", kind, device_id)


async def _dispatch_webhook(device_id: str, button: str, gesture: str, action: ButtonAction) -> None:
    webhook_id = action.get("webhook_id") or ""
    hook = webhooks.get(webhook_id)
    if hook is None:
        log.warning("device.button webhook %r not found (device %s)", webhook_id, device_id)
        return
    payload = hook.body if hook.body else {
        "type": "vauxr.button_press",
        "device_id": device_id,
        "button": button,
        "gesture": gesture,
    }
    headers = {"Content-Type": "application/json"}
    if hook.authorization:
        headers["Authorization"] = hook.authorization
    timeout = aiohttp.ClientTimeout(total=5)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(hook.url, json=payload, headers=headers) as resp:
                if resp.status >= 400:
                    log.warning(
                        "webhook %s (%s) returned %s for %s %s",
                        hook.name,
                        hook.id,
                        resp.status,
                        device_id,
                        gesture,
                    )
                else:
                    log.info(
                        "webhook %s fired for %s %s → %s",
                        hook.name,
                        device_id,
                        gesture,
                        resp.status,
                    )
    except Exception:  # noqa: BLE001
        log.warning("webhook dispatch failed")


ANNOUNCEMENT_LIMIT = 8
ANNOUNCEMENT_TTL = 30.0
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
    waiting: deque[tuple[float, str]] = field(default_factory=deque)

    def matches(self, live: registry.DeviceEntry | None) -> bool:
        # Voice starts can republish the entry on the same authenticated socket.
        return (live is not None and live.ws is self.device.ws
                and live.binding is self.device.binding and not live.ws.closed
                and live.state != "offline")

    def expire(self, now: float) -> None:
        while self.waiting and self.waiting[0][0] <= now:
            self.waiting.popleft()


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

    now = asyncio.get_running_loop().time()
    if queue is not None and queue.matches(device):
        queue.expire(now)
    else:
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
    queue.waiting.append((now + ANNOUNCEMENT_TTL, text))
    return AnnouncementResult.QUEUED


async def _drain_announcements(queue: _AnnouncementQueue, agent_server: AgentServer | None) -> None:
    from vauxr.speech.store import get_store

    device_id = queue.device.id
    loop = asyncio.get_running_loop()
    try:
        while (device := registry.get(device_id)) is not None and queue.matches(device):
            queue.expire(loop.time())
            if not queue.waiting or get_store().chat_only(device_id):
                return
            if _can_announce(device, agent_server):
                _, text = queue.waiting.popleft()
                await _play_announcement(device, text)
            else:
                await asyncio.sleep(min(_ANNOUNCEMENT_CHECK, max(0, queue.waiting[0][0] - loop.time())))
    except Exception:
        log.exception("announcement queue failed for %s", device_id)
    finally:
        if _announcement_queues.get(device_id) is queue:
            del _announcement_queues[device_id]


async def _dispatch_announce(device_id: str, text: str, agent_server: AgentServer) -> None:
    text = text.strip()
    entry = registry.get(device_id)
    if entry is None or not 1 <= len(text) <= ANNOUNCEMENT_TEXT_LIMIT:
        return
    result = await submit_announcement(entry, text, agent_server)
    log.info("device.button announce %s for %s", result.value, device_id)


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
    device: Any, text: str, *, abort: asyncio.Event | None = None,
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


async def _dispatch_command(device_id: str, action: ButtonAction) -> None:
    entry = registry.get(device_id)
    if entry is None:
        return
    command = action.get("command")
    if not command:
        return
    frame: dict[str, Any] = {"type": "device.control", "command": command}
    if command == "set_volume":
        frame["params"] = {"volume": action.get("volume", 0)}
    await _send_text(entry.ws, frame)
    log.info("device.button command %s → %s", command, device_id)


async def _dispatch_prompt(
    device_id: str,
    text: str,
    openclaw_client: OpenClawClient | None,
    agent_server: AgentServer,
) -> None:
    text = text.strip()
    if not text:
        return
    entry = registry.get(device_id)
    if entry is None:
        return
    if entry.state in ("listening", "processing", "speaking"):
        log.info("device.button prompt dropped, device busy: %s", device_id)
        return

    from vauxr.speech.store import get_store
    if get_store().chat_only(device_id):
        await _send_text(entry.ws, {"type": "error", "code": "VOICE_CONFLICT",
                                  "message": get_store().no_voice_message()})
        return
    # Lock before any await so a second gesture cannot run another turn.
    # Warm-quiet peers have paused WebRTC playback: use WS TTS, which firmware
    # can play without opening the mic or requiring a realtime wake.
    registry.set_state(device_id, "processing")

    async def send_audio_end(follow_up: bool) -> None:
        from vauxr.realtime.session import get_manager

        # Playback can outlive its connection or be superseded by another turn.
        # Its completion must not resume that new owner's realtime mic.
        if registry.get(device_id) is not entry or entry.abort_event is not abort or abort.is_set():
            return
        await get_manager().send_prompt_audio_end(device_id, follow_up)

    abort = asyncio.Event()
    entry.abort_event = abort
    try:
        await run_text_turn(
            device_id,
            text,
            entry.ws,
            openclaw_client,
            agent_server,
            abort,
            entry.output_sample_rate,
            send_audio_end=send_audio_end,
        )
    except Exception as err:  # noqa: BLE001
        log.error("device.button prompt failed for %s: %s", device_id, err)
    finally:
        e = registry.get(device_id)
        if e is entry and e.abort_event is abort:
            e.abort_event = None
            if e.state == "processing":
                registry.set_state(device_id, "idle")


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
