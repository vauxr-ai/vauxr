"""In-memory registry of connected devices + per-device persisted config.

Port of `src/device-registry.ts`. The on-disk schema is owned by
`device_config.py`; this module keeps the live connection state and routes
config updates through to disk.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from vauxr.auth.policy import Principal
from vauxr.config import get_config
from vauxr.devices.config import DeviceConfig, load_device_configs, save_device_configs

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
    prompt_revision: int = 0
    listening_prompt_revision: int = -1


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


def reset() -> None:
    """Clear all in-memory state. Test helper only."""
    global _configs, _configs_loaded
    _devices.clear()
    _state_waiters.clear()
    _configs = {}
    _configs_loaded = False
