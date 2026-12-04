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


@dataclass
class FollowupWake:
    ws: web.WebSocketResponse
    warm: bool
    valid: Callable[[], bool]
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))
    generation: object | None = None
    startup_id: int | None = None
    ready: bool = False

    def matches(self, ws: web.WebSocketResponse, nonce: object) -> bool:
        return ws is self.ws and nonce == self.nonce and self.valid()


async def play(
    manager: RealtimeManager, entry: registry.DeviceEntry, text: str, valid: Callable[[], bool],
) -> str:
    from vauxr.realtime.session import _send_json

    device_id = entry.id
    warm_session = manager._sessions.get(device_id)
    warm = warm_session is not None and warm_session.is_peer_live()
    wake = FollowupWake(entry.ws, warm, valid)
    manager.followup_wakes[device_id] = wake
    registry.set_state(device_id, "processing")
    activity = None
    session = None
    native_finished = False
    status = "rejected"
    try:
        async with asyncio.timeout(READY_SECONDS):
            if not await _send_json(wake.ws, {"type": "realtime.followup", "request_id": wake.nonce,
                                             "path": "warm" if warm else "cold", "expect_user": False}):
                return "offline"
            while valid() and manager.followup_wakes.get(device_id) is wake:
                session = manager._sessions.get(device_id)
                owns_session = (session is not None and session._owns_control() and
                                (session is warm_session if warm else session._device_wake is wake.generation
                                 and wake.generation is not None))
                if wake.ready and owns_session and session.is_peer_live():
                    service = getattr(session, "_live_service", None)
                    if service is not None and service.provider_ready.is_set() and service.device_activity:
                        activity = service.device_activity
                        break
                await asyncio.sleep(.05)
            else:
                return "cancelled"

        # The device has resumed media without opening its mic. Re-enable native
        # input handling now so the existing Live interruption path owns barge-in.
        if not valid():
            return "cancelled"
        def owns_output() -> bool:
            return (valid() and manager.followup_wakes.get(device_id) is wake
                    and manager._sessions.get(device_id) is session
                    and session.is_peer_live() and session._owns_control())

        done = activity.begin_followup(owns_output)
        session.set_mic_paused(False)
        async with asyncio.timeout(PLAY_SECONDS):
            await service.speak_followup(text)
            while owns_output():
                if done.done():
                    native_finished = True
                    status = "played" if done.result() else "cancelled"
                    return status
                await asyncio.sleep(.05)
        return "cancelled"
    except TimeoutError:
        return "rejected" if valid() else "cancelled"
    except Exception:  # noqa: BLE001 - provider errors must not escape the delivery task.
        log.warning("Native Realtime follow-up failed")
        return "rejected" if valid() else "cancelled"
    finally:
        if manager.followup_wakes.get(device_id) is wake:
            manager.followup_wakes.pop(device_id)
            live = registry.get(device_id)
            if (status != "played" and (activity is None or not activity.followup_audible)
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
