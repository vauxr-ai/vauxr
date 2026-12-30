"""In-memory registry of connected devices + per-device persisted config.

Port of `src/device-registry.ts`. The on-disk schema is owned by
`device_config.py`; this module keeps the live connection state and routes
config updates through to disk.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Literal

from vauxr.auth.policy import Principal
from vauxr.config import get_config
from vauxr.devices.config import DeviceConfig, load_device_configs, save_device_configs
from vauxr.plugins.sdk import ClientActionSummary

_CLIENT_ACTION_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_MAX_DECLARED_ACTIONS = 32
_MAX_ACTION_SCHEMA_BYTES = 8192

ConnectionState = Literal["idle", "listening", "processing", "speaking", "offline"]

# Native playback rates for known hardware. Announce/TTS used to learn the
# sink rate from voice.start / realtime.start; hello now registers idle
# devices so we must know it before the first turn. Firmware may also send
# `output_sample_rate` on hello — that wins over this table.
PLATFORM_OUTPUT_RATES: dict[str, int] = {
    "satellite1": 48000,
    "waveshare": 16000,
}


@dataclass
class ConnectionBinding:
    principal: Principal | None = None
    capabilities: frozenset[str] = field(default_factory=frozenset)
    followup_keys: set[str] = field(default_factory=set)
    realtime_revision: int = 0
    prompt_revision: int = 0
    listening_prompt_revision: int = -1
    client_actions: dict[str, ClientActionSummary] = field(default_factory=dict)
    pending_client_actions: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)


@dataclass
class DeviceEntry:
    id: str
    name: str
    ws: Any  # opaque — aiohttp.web.WebSocketResponse in production
    state: ConnectionState = "idle"
    last_seen: datetime = field(default_factory=lambda: datetime.now(UTC))
    seq: int = 0
    abort_event: asyncio.Event | None = None
    config: DeviceConfig = field(default_factory=dict)
    output_sample_rate: int | None = None
    platform: str | None = None
    fw_version: str | None = None
    binding: ConnectionBinding = field(default_factory=ConnectionBinding)
    volume: int | None = None

    def report_volume(self, value: object) -> None:
        # A JSON boolean is not a volume even though bool subclasses int.
        if type(value) is int and 0 <= value <= 100:
            self.volume = value


_devices: dict[str, DeviceEntry] = {}
_configs: dict[str, DeviceConfig] = {}
_configs_loaded = False
_state_waiters: dict[str, set[asyncio.Event]] = {}


def notify_state_change(device_id: str) -> None:
    """Wake tasks waiting for a device to settle or disconnect."""
    waiters = _state_waiters.get(device_id)
    if not waiters:
        return
    for event in tuple(waiters):
        event.set()


@contextmanager
def watch_state(device_id: str) -> Iterator[asyncio.Event]:
    """Subscribe to state/connection notifications for a device."""
    event = asyncio.Event()
    waiters = _state_waiters.setdefault(device_id, set())
    waiters.add(event)
    try:
        yield event
    finally:
        waiters.discard(event)
        if not waiters:
            _state_waiters.pop(device_id, None)


def _ensure_configs_loaded() -> None:
    global _configs, _configs_loaded
    if _configs_loaded:
        return
    _configs = load_device_configs(get_config().data_dir)
    _configs_loaded = True


def load_configs(*, strict: bool = False) -> None:
    global _configs, _configs_loaded
    _configs = load_device_configs(get_config().data_dir, strict=strict)
    _configs_loaded = True


def get_config_for(device_id: str) -> DeviceConfig:
    _ensure_configs_loaded()
    from vauxr.speech.store import get_store

    cfg = _configs.get(device_id, {})
    speech = get_store()
    mode = speech.voice_settings(device_id)["mode"]
    if mode == "live" or "mode" in speech.devices.get(device_id, {}):
        return {**cfg, "pipeline_mode": mode}
    return cfg


def update_config(device_id: str, patch: DeviceConfig) -> DeviceConfig:
    """Persist a device patch and refresh the connected entry if present.

    Speech mode belongs to SpeechStore, not devices.json. On device-write
    failure reread disk to distinguish a committed replace from a failed one;
    rollback the prior speech mode only when the device snapshot did not commit."""
    _ensure_configs_loaded()
    from vauxr.speech.store import get_store

    speech = get_store()
    previous_mode = speech.devices.get(device_id, {}).get("mode")
    if "pipeline_mode" in patch:
        speech.update({"mode": patch["pipeline_mode"]}, device_id, transport=patch.get("transport_mode"))
    elif "transport_mode" in patch and speech.managed(device_id):
        from vauxr.speech.store import VoiceConflict
        conflict = speech.conflict(device_id, transport=patch["transport_mode"])
        if conflict:
            raise VoiceConflict(conflict)
    merged: DeviceConfig = {**_configs.get(device_id, {}), **{k: v for k, v in patch.items() if k != "pipeline_mode"}}
    if "output_sample_rate" in patch and patch["output_sample_rate"] is None:
        merged.pop("output_sample_rate", None)
    updated = {**_configs, device_id: merged}
    try:
        save_device_configs(get_config().data_dir, updated)
    except OSError:
        committed = load_device_configs(get_config().data_dir)
        if committed == updated:
            _configs[device_id] = merged
        elif "pipeline_mode" in patch:
            speech.update({"mode": previous_mode}, device_id)
        entry = _devices.get(device_id)
        if entry is not None:
            entry.config = get_config_for(device_id)
        raise
    _configs[device_id] = merged
    result = get_config_for(device_id)
    entry = _devices.get(device_id)
    if entry is not None:
        entry.config = result
    return result


def register(
    device_id: str, ws: Any, name: str | None = None, *, principal: Principal | None = None,
) -> DeviceEntry:
    """Replace live ownership and abort the old turn before publishing the entry.

    Preserve platform/playback metadata across reconnects, but reset sequence
    and state. Old handlers must pass their socket to unregister."""
    abort_active_turn(device_id)
    _ensure_configs_loaded()
    cfg = get_config_for(device_id)
    prev = _devices.get(device_id)
    entry = DeviceEntry(
        id=device_id,
        name=name or cfg.get("name") or (prev.name if prev else None) or device_id,
        ws=ws,
        config=cfg,
    )
    if prev is not None:
        entry.platform = prev.platform
        entry.fw_version = prev.fw_version
        entry.output_sample_rate = prev.output_sample_rate
    if prev is not None and prev.ws is ws and prev.binding.principal == principal:
        # Voice starts re-register the same socket; do not lose its telemetry.
        entry.binding = prev.binding
        entry.volume = prev.volume
    else:
        if prev is not None:
            _fail_pending_client_actions(prev, "Device reconnected")
        entry.binding.principal = principal
    _devices[device_id] = entry
    notify_state_change(device_id)
    return entry


def unregister(device_id: str, ws: Any | None = None) -> None:
    """Drop a live session.

    If ``ws`` is given, only unregister when that socket still owns the
    device. A reconnect (OTA reboot, flaky Wi-Fi) registers the new
    connection first; the old handler's ``finally`` must not wipe it.
    """
    entry = _devices.get(device_id)
    if entry is None:
        return
    if ws is not None and entry.ws is not ws:
        return
    abort_active_turn(device_id)
    _fail_pending_client_actions(entry, "Device disconnected")
    _devices.pop(device_id, None)
    notify_state_change(device_id)


def get(device_id: str) -> DeviceEntry | None:
    return _devices.get(device_id)


def set_hello_info(
    device_id: str, platform: str | None = None, fw_version: str | None = None
) -> None:
    """Stamp identity advertised in the boot-time hello frame."""
    entry = _devices.get(device_id)
    if entry is None:
        return
    if platform:
        entry.platform = platform
    if fw_version:
        entry.fw_version = fw_version


def resolve_output_sample_rate(
    msg: dict[str, Any],
    *,
    config: DeviceConfig | None = None,
    platform: str | None = None,
) -> int | None:
    """Playback rate from hello/voice.start, then persisted config, then platform."""
    raw = msg.get("output_sample_rate") or msg.get("sample_rate")
    if isinstance(raw, (int, float)) and raw > 0:
        return int(raw)
    if config:
        cfg_rate = config.get("output_sample_rate")
        if isinstance(cfg_rate, (int, float)) and cfg_rate > 0:
            return int(cfg_rate)
    if platform and platform in PLATFORM_OUTPUT_RATES:
        return PLATFORM_OUTPUT_RATES[platform]
    return None


def apply_output_sample_rate(
    device_id: str,
    msg: dict[str, Any],
    *,
    platform: str | None = None,
) -> int | None:
    """Stamp ``DeviceEntry.output_sample_rate`` from a hello / start message."""
    entry = _devices.get(device_id)
    if entry is None:
        return None
    plat = platform if platform is not None else entry.platform
    rate = resolve_output_sample_rate(msg, config=entry.config, platform=plat)
    if rate is not None:
        entry.output_sample_rate = rate
    return rate


def get_all() -> list[DeviceEntry]:
    return list(_devices.values())


def note_user_prompt(device_id: str) -> None:
    entry = _devices.get(device_id)
    if entry is not None:
        entry.binding.prompt_revision += 1


def set_state(device_id: str, state: ConnectionState) -> None:
    entry = _devices.get(device_id)
    if entry is None:
        return
    if state == "listening" and entry.state != state:
        entry.binding.listening_prompt_revision = entry.binding.prompt_revision
    entry.state = state
    entry.last_seen = datetime.now(UTC)
    notify_state_change(device_id)


def abort_active_turn(device_id: str) -> None:
    """Signal cooperative cancellation and relinquish the entry's abort handle.

    This does not join the turn task or prove remote agent work has stopped."""
    entry = _devices.get(device_id)
    if entry is None or entry.abort_event is None:
        return
    entry.abort_event.set()
    entry.abort_event = None


def next_seq(device_id: str) -> int:
    """Advance the live output sequence modulo 65536; absent devices return zero."""
    entry = _devices.get(device_id)
    if entry is None:
        return 0
    entry.seq = (entry.seq + 1) & 0xFFFF
    return entry.seq


def _fail_pending_client_actions(entry: DeviceEntry, reason: str) -> None:
    pending = entry.binding.pending_client_actions
    if not pending:
        return
    items = list(pending.items())
    pending.clear()
    for _req_id, fut in items:
        if not fut.done():
            fut.set_result({"status": "unavailable", "detail": reason})


def _sanitize_client_action(raw: object) -> ClientActionSummary | None:
    if not isinstance(raw, Mapping):
        return None
    name = raw.get("name")
    description = raw.get("description", "")
    params_schema = raw.get("params_schema")
    if not isinstance(name, str) or not _CLIENT_ACTION_NAME_RE.fullmatch(name):
        return None
    if not isinstance(description, str) or len(description) > 240 or any(
        ord(c) < 32 or ord(c) == 127 for c in description
    ):
        return None
    if not isinstance(params_schema, Mapping):
        return None
    try:
        encoded = json.dumps(dict(params_schema), separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    if len(encoded.encode("utf-8")) > _MAX_ACTION_SCHEMA_BYTES:
        return None
    parsed_schema = json.loads(encoded)
    if not isinstance(parsed_schema, dict):
        return None
    return ClientActionSummary(
        name=name,
        description=description.strip(),
        params_schema=MappingProxyType(parsed_schema),
    )


def set_client_actions(device_id: str, raw_actions: object) -> None:
    """Store client-declared actions in memory for the current /device WS session."""
    entry = _devices.get(device_id)
    if entry is None:
        return
    parsed: dict[str, ClientActionSummary] = {}
    if isinstance(raw_actions, list):
        for item in raw_actions[:_MAX_DECLARED_ACTIONS]:
            action = _sanitize_client_action(item)
            if action is not None and action.name not in parsed:
                parsed[action.name] = action
    entry.binding.client_actions = parsed


def get_client_actions(device_id: str) -> dict[str, ClientActionSummary]:
    """Return declared client actions for a currently connected device."""
    entry = _devices.get(device_id)
    if entry is None:
        return {}
    return dict(entry.binding.client_actions)


def list_declared_client_actions() -> list[dict[str, str]]:
    """Return unique (name, description) pairs declared by currently connected devices."""
    seen: dict[str, str] = {}
    for entry in _devices.values():
        for action in entry.binding.client_actions.values():
            if action.name not in seen:
                seen[action.name] = action.description
    return [{"name": name, "description": desc} for name, desc in sorted(seen.items())]


def resolve_client_action_result(device_id: str, ws: Any, msg: Mapping[str, Any]) -> bool:
    """Correlate a client.action.result WS frame back to its waiting caller."""
    entry = _devices.get(device_id)
    if entry is None or entry.ws is not ws:
        return False
    request_id = msg.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        return False
    fut = entry.binding.pending_client_actions.pop(request_id, None)
    if fut is None or fut.done():
        return False
    status = msg.get("status")
    normalized_status = "ok" if status == "ok" else "failed"
    raw_data = msg.get("data")
    data = dict(raw_data) if isinstance(raw_data, Mapping) else None
    raw_detail = msg.get("detail")
    detail = raw_detail[:240] if isinstance(raw_detail, str) else ""
    fut.set_result({"status": normalized_status, "data": data, "detail": detail})
    return True


async def dispatch_client_action(
    device_id: str,
    name: str,
    params: Mapping[str, Any],
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Send client.action.request strictly to device_id and await correlated result."""
    entry = _devices.get(device_id)
    if entry is None or entry.ws is None or getattr(entry.ws, "closed", False):
        return {"status": "unavailable", "detail": "Device is not connected"}
    request_id = secrets.token_hex(12)
    fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    entry.binding.pending_client_actions[request_id] = fut
    frame = {
        "type": "client.action.request",
        "request_id": request_id,
        "name": name,
        "params": dict(params),
    }
    try:
        await entry.ws.send_str(json.dumps(frame, separators=(",", ":")))
    except (ConnectionResetError, RuntimeError, OSError):
        entry.binding.pending_client_actions.pop(request_id, None)
        return {"status": "unavailable", "detail": "Device connection unavailable"}
    try:
        return await asyncio.wait_for(fut, timeout=timeout)
    except TimeoutError:
        entry.binding.pending_client_actions.pop(request_id, None)
        return {"status": "timeout", "detail": "Client action timed out"}


def reset() -> None:
    """Clear all in-memory state. Test helper only."""
    global _configs, _configs_loaded
    for entry in list(_devices.values()):
        _fail_pending_client_actions(entry, "Registry reset")
    _devices.clear()
    _state_waiters.clear()
    _configs = {}
    _configs_loaded = False
