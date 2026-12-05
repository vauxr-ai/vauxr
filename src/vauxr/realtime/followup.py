"""Bound a server-initiated Live reply to one authenticated device socket and wake."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from aiohttp import web

from vauxr.devices import registry

if TYPE_CHECKING:
    from vauxr.realtime.session import RealtimeManager

log = logging.getLogger(__name__)

READY_SECONDS = 15
PLAY_SECONDS = 60

DEVICE_REJECTION_REASONS = frozenset({
    "before_hello", "invalid_request", "policy_disabled", "cue_active", "playback_active",
    "state_mismatch", "nonce_or_phase_gate", "conv_running", "task_alloc_failed", "peer_unavailable",
    "media_resume_failed", "ready_send_failed", "cancelled", "capture_failed", "startup_failed",
})


@dataclass
class FollowupWake:
    ws: web.WebSocketResponse
    warm: bool
    valid: Callable[[], bool]
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))
    generation: object | None = None
    startup_id: int | None = None
    ready: bool = False
    rejection: str | None = None
    rejected: asyncio.Event = field(default_factory=asyncio.Event)

    def matches(self, ws: web.WebSocketResponse, nonce: object) -> bool:
        return ws is self.ws and nonce == self.nonce and self.valid()


async def play(
    manager: RealtimeManager, entry: registry.DeviceEntry, text: str, valid: Callable[[], bool],
) -> str:
    from vauxr.realtime.session import _send_json

    device_id = entry.id
    warm_session = manager._sessions.get(device_id)
    warm = warm_session is not None and warm_session.is_peer_live()
    path = "warm" if warm else "cold"
    wake = FollowupWake(entry.ws, warm, valid)
    manager.followup_wakes[device_id] = wake
    registry.set_state(device_id, "processing")
    activity = None
    session = None
    native_finished = False
    status = "rejected"
    pending = "trigger_send"
    reason = "completed"
    try:
        async with asyncio.timeout(READY_SECONDS):
            if not await _send_json(wake.ws, {"type": "realtime.followup", "request_id": wake.nonce,
                                             "path": path, "expect_user": False}):
                status, reason = "offline", "trigger_not_sent"
                return status
            log.info("realtime.followup sent path=%s", path)
            while valid() and manager.followup_wakes.get(device_id) is wake:
                if wake.rejection is not None:
                    status, reason = "rejected", "device_rejected"
                    return status
                session = manager._sessions.get(device_id)
                owns_session = (session is not None and session._owns_control() and
                                (session is warm_session if warm else session._device_wake is wake.generation
                                 and wake.generation is not None))
                if not wake.ready:
                    pending = "cold_arm" if not warm and wake.generation is None else "device_ready"
                elif not owns_session:
                    pending = "session_missing" if session is None else "session_ownership"
                elif not session.is_peer_live():
                    pending = "peer_ready"
                else:
                    service = getattr(session, "_live_service", None)
                    if service is None or not service.provider_ready.is_set():
                        pending = "provider_ready"
                    elif not service.device_activity:
                        pending = "device_activity"
                    else:
                        activity = service.device_activity
                        break
                # A device rejection wakes this wait immediately. The periodic
                # check still tracks peer/provider readiness and route ownership.
                try:
                    await asyncio.wait_for(wake.rejected.wait(), .05)
                except TimeoutError:
                    pass
            else:
                status, reason = "cancelled", "route_or_wake_lost"
                return status

        # The device has resumed media without opening its mic. Re-enable native
        # input handling now so the existing Live interruption path owns barge-in.
        if not valid():
            status, reason = "cancelled", "route_or_wake_lost"
            return status
        def owns_output() -> bool:
            return (valid() and manager.followup_wakes.get(device_id) is wake
                    and manager._sessions.get(device_id) is session
                    and session.is_peer_live() and session._owns_control())

        pending = "provider_submit"
        done = activity.begin_followup(owns_output)
        session.set_mic_paused(False)
        async with asyncio.timeout(PLAY_SECONDS):
            await service.speak_followup(text)
            pending = "audio_drain"
            while owns_output():
                if done.done():
                    native_finished = True
                    status = "played" if done.result() else "cancelled"
                    reason = "completed" if status == "played" else "native_not_completed"
                    return status
                await asyncio.sleep(.05)
        status, reason = "cancelled", "output_ownership_lost"
        return status
    except TimeoutError:
        status, reason = ("rejected" if valid() else "cancelled"), "timeout"
        return status
    except asyncio.CancelledError:
        status, reason = "cancelled", "task_cancelled"
        raise
    except Exception:  # noqa: BLE001 - provider errors must not escape the delivery task.
        status, reason = ("rejected" if valid() else "cancelled"), "error"
        return status
    finally:
        log.info("realtime.followup finished path=%s status=%s reason=%s stage=%s",
                 path, status, reason, pending)
        if manager.followup_wakes.get(device_id) is wake:
            manager.followup_wakes.pop(device_id)
            live = registry.get(device_id)
            if (status != "played" and wake.rejection is None and (activity is None or not activity.followup_audible)
                    and live is not None and live.ws is wake.ws):
                try:
                    async with asyncio.timeout(1):
                        await _send_json(wake.ws, {"type": "realtime.followup.cancel", "request_id": wake.nonce})
                except TimeoutError:
                    pass
            cold_owned = (not warm and wake.generation is not None and
                          manager._wake_generations.get(device_id) is wake.generation)
            peer_owned = activity is not None and manager._sessions.get(device_id) is session
            if not native_finished and (cold_owned or peer_owned):
                # Retire an abandoned offer or provider request rather than retrying
                # something whose audio may already be in flight.
                try:
                    async with asyncio.timeout(2):
                        await manager.stop(device_id)
                except (TimeoutError, RuntimeError):
                    log.warning("Native Realtime follow-up teardown did not complete")
            if activity is not None and (native_finished or not peer_owned):
                activity.end_followup()
            live = registry.get(device_id)
            if live is not None and live.ws is wake.ws and live.state == "processing":
                registry.set_state(device_id, "idle")
