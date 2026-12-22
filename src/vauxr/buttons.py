"""Dispatch action-button gestures using per-device mappings."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import aiohttp

import vauxr.devices.registry as registry
import vauxr.web.webhooks as webhooks
from vauxr.announcements import ANNOUNCEMENT_TEXT_LIMIT, submit_announcement
from vauxr.devices.config import VALID_GESTURES, ButtonAction
from vauxr.pipeline import run_text_turn
from vauxr.protocol import encode_text_message

if TYPE_CHECKING:
    from vauxr.agents.server import AgentServer
    from vauxr.plugins.connectors.openclaw.client import OpenClawClient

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


async def _dispatch_announce(device_id: str, text: str, agent_server: AgentServer) -> None:
    text = text.strip()
    entry = registry.get(device_id)
    if entry is None or not 1 <= len(text) <= ANNOUNCEMENT_TEXT_LIMIT:
        return
    result = await submit_announcement(entry, text, agent_server)
    log.info("device.button announce %s for %s", result.value, device_id)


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
