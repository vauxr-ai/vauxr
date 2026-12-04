"""Server-seeded Live follow-ups require exact firmware and provider readiness."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from vauxr.devices import registry
from vauxr.realtime import followup
from vauxr.realtime.session import RealtimeManager


class DeviceSocket:
    closed = False

    def __init__(self) -> None:
        self.frames: asyncio.Queue[dict[str, object]] = asyncio.Queue()

    async def send_str(self, raw: str) -> None:
        self.frames.put_nowait(json.loads(raw))


@pytest.mark.parametrize("path", ["warm", "cold"])
async def test_native_followup_waits_for_exact_ready_and_never_uses_ws_audio(path: str) -> None:
    manager = RealtimeManager()
    ws, other = DeviceSocket(), DeviceSocket()
    device_id = "native-followup"
    entry = registry.register(device_id, ws)
    done = asyncio.get_running_loop().create_future()
    provider_ready = asyncio.Event()
    service = SimpleNamespace(
        provider_ready=provider_ready, speak_followup=AsyncMock(),
        device_activity=SimpleNamespace(begin_followup=Mock(return_value=done),
                                        followup_audible=True, end_followup=Mock()),
    )
    session = SimpleNamespace(
        _owns_control=lambda: True, is_peer_live=lambda: True, _live_service=service,
        set_mic_paused=Mock(), _device_wake=None,
    )
    if path == "warm":
        manager._sessions[device_id] = session

    task = asyncio.create_task(followup.play(manager, entry, "Nova update", lambda: True))
    try:
        trigger = await asyncio.wait_for(ws.frames.get(), 1)
        assert trigger == {"type": "realtime.followup", "path": path,
                           "request_id": trigger["request_id"], "expect_user": False}
        nonce = trigger["request_id"]
        assert not manager.accept_followup_ready(device_id, ws, "stale")
        assert not manager.accept_followup_ready(device_id, other, nonce)
        if path == "cold":
            assert not manager.accept_followup_ready(device_id, ws, nonce)
            assert not manager.arm_followup(device_id, other, nonce, 42)
            assert not manager.arm_followup(device_id, ws, "stale", 42)
            assert not manager.arm_followup(device_id, ws, nonce, True)
            assert manager.arm_followup(device_id, ws, nonce, 42)
            assert not manager.arm_followup(device_id, ws, nonce, 43)
            session._device_wake = manager._device_wakes[device_id]
            manager._sessions[device_id] = session
        assert manager.accept_followup_ready(device_id, ws, nonce)
        await asyncio.sleep(.06)
        service.speak_followup.assert_not_awaited()
        provider_ready.set()
        await asyncio.sleep(.06)
        service.speak_followup.assert_awaited_once_with("Nova update")
        session.set_mic_paused.assert_called_once_with(False)
        assert not task.done()
        done.set_result(True)
        assert await asyncio.wait_for(task, 1) == "played"
        assert ws.frames.empty() and other.frames.empty()
        assert not manager.accept_followup_ready(device_id, ws, nonce)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        registry.unregister(device_id)


async def test_timeout_cancels_once_and_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(followup, "READY_SECONDS", .02)
    manager = RealtimeManager()
    ws = DeviceSocket()
    device_id = "native-followup-timeout"
    entry = registry.register(device_id, ws)
    try:
        assert await followup.play(manager, entry, "Never played", lambda: True) == "rejected"
        start, cancel = ws.frames.get_nowait(), ws.frames.get_nowait()
        assert cancel == {"type": "realtime.followup.cancel", "request_id": start["request_id"]}
        assert start["path"] == "cold"
        assert ws.frames.empty()
        assert not manager.can_accept_offer(device_id)
        assert entry.state == "idle"
    finally:
        registry.unregister(device_id)


async def test_replaced_device_socket_never_receives_cancellation() -> None:
    manager = RealtimeManager()
    ws, replacement = DeviceSocket(), DeviceSocket()
    device_id = "native-followup-reconnect"
    entry = registry.register(device_id, ws)

    def valid() -> bool:
        live = registry.get(device_id)
        return live is not None and live.ws is ws

    task = asyncio.create_task(followup.play(manager, entry, "Never replay", valid))
    try:
        trigger = await asyncio.wait_for(ws.frames.get(), 1)
        registry.register(device_id, replacement)
        assert not manager.accept_followup_ready(device_id, replacement, trigger["request_id"])
        assert not manager.accept_followup_ready(device_id, ws, trigger["request_id"])
        assert await asyncio.wait_for(task, 1) == "cancelled"
        assert replacement.frames.empty() and ws.frames.empty()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        registry.unregister(device_id)
