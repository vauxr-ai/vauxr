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


@pytest.mark.parametrize("listen", [False, True])
@pytest.mark.parametrize("path", ["warm", "cold"])
async def test_native_followup_waits_for_exact_ready_and_never_uses_ws_audio(path: str, listen: bool, caplog) -> None:
    caplog.set_level("INFO")
    manager = RealtimeManager()
    ws, other = DeviceSocket(), DeviceSocket()
    device_id = "native-followup"
    entry = registry.register(device_id, ws)
    done = asyncio.get_running_loop().create_future()
    provider_ready = asyncio.Event()
    service = SimpleNamespace(
        provider_ready=provider_ready, speak_followup=AsyncMock(),
        device_activity=SimpleNamespace(begin_followup=Mock(return_value=done),
                                        followup_audible=True, end_followup=Mock(), browser_socket=None),
    )
    session = SimpleNamespace(
        _owns_control=lambda: True, is_peer_live=lambda: True, _live_service=service,
        set_mic_paused=Mock(), _device_wake=None,
    )
    if path == "warm":
        manager._sessions[device_id] = session

    task = asyncio.create_task(followup.play(manager, entry, "Nova update", lambda: True, follow_up=listen))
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
        assert not manager.reject_followup(device_id, ws, nonce, "cancelled")
        await asyncio.sleep(.06)
        service.speak_followup.assert_not_awaited()
        provider_ready.set()
        await asyncio.sleep(.06)
        service.speak_followup.assert_awaited_once_with("Nova update")
        session.set_mic_paused.assert_not_called()
        assert service.device_activity.begin_followup.call_args.kwargs == {"follow_up": listen}
        assert not task.done()
        done.set_result(True)
        assert await asyncio.wait_for(task, 1) == "played"
        assert ws.frames.empty() and other.frames.empty()
        assert not manager.accept_followup_ready(device_id, ws, nonce)
        assert f"realtime.followup sent path={path}" in caplog.text
        assert f"realtime.followup.ready accepted path={path}" in caplog.text
        assert "rejected reason=socket_mismatch" in caplog.text
        assert "rejected reason=nonce_mismatch" in caplog.text
        assert "rejected reason=no_pending_wake" in caplog.text
        assert f"finished path={path} status=played reason=completed stage=audio_drain" in caplog.text
        assert all(private not in caplog.text for private in (nonce, device_id, "Nova update"))
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        registry.unregister(device_id)


@pytest.mark.parametrize("stage", ["cold_arm", "device_ready", "provider_ready"])
async def test_timeout_cancels_once_and_does_not_retry(monkeypatch, caplog, stage) -> None:
    monkeypatch.setattr(followup, "READY_SECONDS", .12)
    caplog.set_level("INFO")
    manager = RealtimeManager()
    ws = DeviceSocket()
    device_id = "native-followup-timeout"
    entry = registry.register(device_id, ws)
    if stage != "cold_arm":
        manager._sessions[device_id] = SimpleNamespace(
            is_peer_live=lambda: True, _owns_control=lambda: True,
            _live_service=SimpleNamespace(provider_ready=asyncio.Event()),
        )
    task = asyncio.create_task(followup.play(manager, entry, "Never played", lambda: True))
    try:
        start = await asyncio.wait_for(ws.frames.get(), 1)
        if stage == "provider_ready":
            assert manager.accept_followup_ready(device_id, ws, start["request_id"])
        assert await asyncio.wait_for(task, 1) == "rejected"
        assert ws.frames.get_nowait() == {
            "type": "realtime.followup.cancel", "request_id": start["request_id"],
        }
        path = "cold" if stage == "cold_arm" else "warm"
        assert start["path"] == path
        assert f"finished path={path} status=rejected reason=timeout stage={stage}" in caplog.text
        assert ws.frames.empty()
        assert not manager.followup_wakes
        assert entry.state == "idle"
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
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


@pytest.mark.parametrize("warm,reason,expected", [
    (True, "conv_running", "conv_running"),
    (False, "untrusted private content", "unknown"),
    (False, {"private": "payload"}, "unknown"),
])
async def test_device_rejection_fails_fast_once(warm, reason, expected, caplog) -> None:
    caplog.set_level("INFO")
    manager = RealtimeManager()
    ws, other = DeviceSocket(), DeviceSocket()
    device_id = "private-device-id"
    entry = registry.register(device_id, ws)
    if warm:
        manager._sessions[device_id] = SimpleNamespace(
            is_peer_live=lambda: True, _owns_control=lambda: True,
        )
    task = asyncio.create_task(followup.play(manager, entry, "private reply", lambda: True))
    try:
        start = await asyncio.wait_for(ws.frames.get(), 1)
        nonce = start["request_id"]
        assert not manager.reject_followup(device_id, other, nonce, reason)
        assert not manager.reject_followup(device_id, ws, "wrong", reason)
        assert manager.reject_followup(device_id, ws, nonce, reason)
        assert not manager.reject_followup(device_id, ws, nonce, "state_mismatch")
        assert not manager.accept_followup_ready(device_id, ws, nonce)
        assert await asyncio.wait_for(task, 1) == "rejected"
        assert not manager.reject_followup(device_id, ws, nonce, reason)
        assert ws.frames.empty() and other.frames.empty()
        assert entry.state == "idle"
        assert f"accepted path={start['path']} reason={expected}" in caplog.text
        assert "status=rejected reason=device_rejected" in caplog.text
        assert all(private not in caplog.text for private in
                   (nonce, device_id, "private reply", "untrusted private content", "payload"))
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        registry.unregister(device_id)
