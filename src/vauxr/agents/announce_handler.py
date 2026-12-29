"""Connection-scoped delivery of proactive agent announcements."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from typing import TYPE_CHECKING

from vauxr import announcements
from vauxr.auth.policy import Operation, Role, allowed
from vauxr.auth.service import current
from vauxr.devices import registry
from vauxr.pipeline import strip_follow_up_tag
from vauxr.speech.store import get_store, resolve
from vauxr.speech.tts import synthesize
from vauxr.utils import make_binary_frame

if TYPE_CHECKING:
    from vauxr.realtime.session import RealtimeSession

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
ANNOUNCE_QUEUE_LIMIT = 16


class AnnounceHandler:
    """Validate proactive agent speech and submit it to the shared device 0x03 queue."""

    def disconnect(self, peer: object) -> None:
        announcements.disconnect_owner(peer)

    def disconnect_device(self, device_id: str, ws: object | None = None) -> None:
        announcements.disconnect_device(device_id, ws)

    async def close(self) -> None:
        await announcements.close_group(self)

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

        manager = get_manager()
        deadline = asyncio.get_running_loop().time() + HOLD_SECONDS
        initial = manager.followup_state(entry)
        revision = binding.prompt_revision

        def pipeline_session(live: registry.DeviceEntry) -> RealtimeSession | None:
            if (live.abort_event is not None or live.id in get_manager().followup_wakes
                    or get_store().voice_settings(device_id)["mode"] == "live"):
                return None
            return get_manager().pipeline_session_ready(device_id)

        def can_play(live: registry.DeviceEntry) -> bool:
            return announcements._can_announce(live) or pipeline_session(live) is not None

        initial_pipeline = pipeline_session(entry) is not None
        held = not announcements.can_play_immediately(entry, ready=can_play(entry))
        listening = initial == "listening" and not initial_pipeline

        def check_item(_live: registry.DeviceEntry, now: float) -> tuple[str, str] | None:
            if not valid():
                return ("cancelled", "route_or_connection_lost")
            if ((listening or binding.listening_prompt_revision >= revision)
                    and binding.prompt_revision != revision):
                return ("cancelled", "new_user_prompt")
            if now >= deadline:
                return ("expired", "")
            return None

        async def on_wait(state: registry.ConnectionState) -> None:
            nonlocal held, listening
            if not held:
                held = True
                await result("held")
            listening |= state == "listening"

        async def play_item(live: registry.DeviceEntry) -> str:
            # Select once using this authenticated hello, never a
            # remembered device capability or the native result.
            if ("realtime.followup" in live.binding.capabilities
                    and get_store().voice_settings(device_id)["mode"] == "live"):
                from vauxr.realtime.followup import play

                return await play(
                    get_manager(), live, text, valid, follow_up=follow_up,
                )
            session = pipeline_session(live)
            if session is not None:
                outcome = await _play_pipeline(session, text, valid, follow_up=follow_up)
            else:
                outcome = await _play(live, text, valid, follow_up=follow_up)
            if outcome == "played":
                from vauxr.plugins.host import get_default_host

                get_default_host().notify_announcement_delivered(device_id, text)
            return outcome

        item = announcements.SpeechItem(
            play=play_item,
            owner=peer,
            group=self,
            deadline=deadline,
            check=check_item,
            can_play=can_play,
            on_wait=on_wait,
            on_done=result,
        )
        # Reserve before any await so concurrent requests serialize in FIFO order.
        queued = announcements.enqueue_speech(entry, item, limit=ANNOUNCE_QUEUE_LIMIT)
        if queued == announcements.AnnouncementResult.FULL:
            await result("rejected", "capacity")
            return
        if queued == announcements.AnnouncementResult.OFFLINE:
            await result("offline")
            return
        binding.followup_keys.add(key)
        if held:
            await result("held")


async def _play_pipeline(
    session: RealtimeSession, text: str, valid: Callable[[], bool], *, follow_up: bool = False,
) -> str:
    try:
        async with asyncio.timeout(_MAX_AUDIO_SECONDS + _PLAY_OVERHEAD_SECONDS), session._delegated_gap:
            if not valid():
                return "cancelled"
            if not session._pipeline_gap_ready():
                return "cancelled"
            delivery = await session.speak_pipeline_result(text, follow_up, valid)
    except Exception:  # noqa: BLE001 - provider/transport failures stay inside this playback task.
        log.warning("Pipeline announcement playback failed")
        return "rejected" if valid() else "cancelled"
    if delivery == "output_drained":
        return "played"
    if delivery == "not_sent":
        return "rejected" if valid() else "cancelled"
    return "cancelled"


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
                    raise ValueError("Announcement TTS must provide a sample rate and aligned PCM16")
                bytes_per_second = rate * 2
                if sent + len(chunk) > _MAX_AUDIO_SECONDS * bytes_per_second:
                    raise ValueError("Announcement audio is too long")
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
        log.warning("Announcement playback failed")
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
