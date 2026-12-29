"""Per-device feature settings.

These shared runtime defaults are separate from persisted device configuration
in ``vauxr.devices.config``. Lookup signatures resolve device kind (e.g.
browser vs physical) and any ``config.json`` ``realtime`` overrides.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Default idle-pause window. Mirrors the WS ``streaming_tts.idle_pause_ms`` default
# so realtime and WS feel the same out of the box.
_DEFAULT_IDLE_PAUSE_MS = 1000

# Warm-idle taper timers handed to the device in the hello realtime policy.
# T_idle1: Active open-mic with no new turn -> Warm-quiet (pause mic, keep peer).
# T_idle2: Warm-quiet inactivity -> Drop (tear down WebRTC, back to WS wake-wait).
_DEFAULT_T_IDLE1_MS = 8_000
_DEFAULT_T_IDLE2_MS = 180_000

# Server-side Silero VAD defaults (Pipecat realtime path). Shared with the
# device via hello so firmware-side tuning stays aligned where applicable.
_DEFAULT_VAD_CONFIDENCE = 0.6
_DEFAULT_VAD_START_SECS = 0.4
# stop_secs is the silence-after-speech that ends a turn. At 0.6–1.0 a normal
# mid-sentence breath/pause ended the turn early ("Sorry, I only caught 'I'"),
# so the LLM started processing while the user was still talking. 2.0 holds
# through thinking pauses; onset (start_secs) is unchanged so barge-in stays
# responsive once they actually start.
_DEFAULT_VAD_STOP_SECS = 2.0
# Browser Pipeline WebRTC matches the browser WebSocket SpeechSegmenter
# (700 ms = 11,200 quiet samples at 16 kHz) for responsive end-of-speech.
_DEFAULT_BROWSER_VAD_STOP_SECS = 0.7
# This device's post-AEC speech arrives quietly (peak ~0.15, room noise ~0.05),
# so even a 0.2 floor clipped normal-volume utterances. Keep min_volume just
# above the noise floor and let Silero's neural confidence do the real
# speech-vs-noise gating. (The stricter barge-in profile below still guards
# against echo while the bot is speaking.)
_DEFAULT_VAD_MIN_VOLUME = 0.1

# Pipeline WebRTC playback needs more sustained speech evidence than idle:
# clicks and residual speaker echo can otherwise stop a reply before STT.
# These are conservative starting values; validate them with real microphones.
_BARGE_IN_VAD_CONFIDENCE = 0.85
_BARGE_IN_VAD_START_SECS = 0.6
_BARGE_IN_VAD_STOP_SECS = _DEFAULT_VAD_STOP_SECS
_BARGE_IN_VAD_MIN_VOLUME = 0.45


@dataclass(frozen=True)
class SegmentationSettings:
    """How a device's streamed reply is cut into TTS segments.

    Two mutually exclusive strategies (they can't combine — a downstream sentence
    aggregator would re-buffer idle's partial flushes away):
    - ``sentence``: pipecat's built-in TTS sentence aggregator (NLTK) cuts on
      sentence boundaries. Takes precedence when both flags are set.
    - ``idle``: flush a segment after the token stream pauses for
      ``idle_pause_ms`` (punctuation-independent, low latency).

    Neither set → speak the whole reply once at end.
    """

    idle: bool
    sentence: bool
    idle_pause_ms: int


@dataclass(frozen=True)
class TaperSettings:
    """Device-owned warm-idle taper timers (server is source of truth)."""

    t_idle1_ms: int
    t_idle2_ms: int


@dataclass(frozen=True)
class RealtimeVadSettings:
    """Server-side Silero VAD parameters for the Pipecat realtime path."""

    confidence: float
    start_secs: float
    stop_secs: float
    min_volume: float


@dataclass(frozen=True)
class RealtimeDeviceSettings:
    """Realtime feature bundle for one device."""

    segmentation: SegmentationSettings
    taper: TaperSettings
    vad: RealtimeVadSettings
    # Stricter VAD swapped in while the bot is speaking; see _BARGE_IN_VAD_*.
    vad_barge_in: RealtimeVadSettings


_DEFAULT_SEGMENTATION = SegmentationSettings(
    idle=True,
    sentence=False,
    idle_pause_ms=_DEFAULT_IDLE_PAUSE_MS,
)

_DEFAULT_TAPER = TaperSettings(
    t_idle1_ms=_DEFAULT_T_IDLE1_MS,
    t_idle2_ms=_DEFAULT_T_IDLE2_MS,
)

_DEFAULT_VAD = RealtimeVadSettings(
    confidence=_DEFAULT_VAD_CONFIDENCE,
    start_secs=_DEFAULT_VAD_START_SECS,
    stop_secs=_DEFAULT_VAD_STOP_SECS,
    min_volume=_DEFAULT_VAD_MIN_VOLUME,
)

_DEFAULT_VAD_BARGE_IN = RealtimeVadSettings(
    confidence=_BARGE_IN_VAD_CONFIDENCE,
    start_secs=_BARGE_IN_VAD_START_SECS,
    stop_secs=_BARGE_IN_VAD_STOP_SECS,
    min_volume=_BARGE_IN_VAD_MIN_VOLUME,
)

_DEFAULT_REALTIME = RealtimeDeviceSettings(
    segmentation=_DEFAULT_SEGMENTATION,
    taper=_DEFAULT_TAPER,
    vad=_DEFAULT_VAD,
    vad_barge_in=_DEFAULT_VAD_BARGE_IN,
)


def _is_browser_device(device_id: str) -> bool:
    if not device_id:
        return False
    from vauxr.auth.service import get_store as auth_store

    binding = auth_store().lifecycle.get("bindings", {}).get(device_id)
    return isinstance(binding, dict) and binding.get("kind") == "browser"


def get_segmentation(device_id: str) -> SegmentationSettings:
    """Resolve a device's TTS segmentation settings."""
    return get_realtime_settings(device_id).segmentation


def get_taper(device_id: str) -> TaperSettings:
    """Resolve warm-idle taper timers for a device."""
    return get_realtime_settings(device_id).taper


def get_realtime_vad(device_id: str) -> RealtimeVadSettings:
    """Resolve server-side Silero VAD params for a device (idle profile)."""
    return get_realtime_settings(device_id).vad


def get_realtime_vad_barge_in(device_id: str) -> RealtimeVadSettings:
    """Resolve the stricter VAD profile used while the bot is speaking."""
    return get_realtime_settings(device_id).vad_barge_in


def get_realtime_settings(device_id: str) -> RealtimeDeviceSettings:
    """Resolve all per-device realtime settings.

    Applies ``config.json`` ``realtime`` overrides (falling back to module
    defaults) and device-kind defaults (browser devices default to
    ``_DEFAULT_BROWSER_VAD_STOP_SECS`` when ``realtime.vad.stop_secs`` is not
    explicitly overridden).
    """
    from vauxr.config import get_config

    rt_cfg = get_config().realtime
    browser = _is_browser_device(device_id)

    taper = TaperSettings(
        t_idle1_ms=rt_cfg.taper.t_idle1_ms,
        t_idle2_ms=rt_cfg.taper.t_idle2_ms,
    )
    default_stop = _DEFAULT_BROWSER_VAD_STOP_SECS if browser else _DEFAULT_VAD_STOP_SECS
    idle_stop = rt_cfg.vad.stop_secs if rt_cfg.vad.stop_secs is not None else default_stop
    vad = RealtimeVadSettings(
        confidence=rt_cfg.vad.confidence,
        start_secs=rt_cfg.vad.start_secs,
        stop_secs=idle_stop,
        min_volume=rt_cfg.vad.min_volume,
    )
    barge_in_stop = (
        rt_cfg.vad_barge_in.stop_secs
        if rt_cfg.vad_barge_in.stop_secs is not None
        else idle_stop
    )
    vad_barge_in = RealtimeVadSettings(
        confidence=rt_cfg.vad_barge_in.confidence,
        start_secs=rt_cfg.vad_barge_in.start_secs,
        stop_secs=barge_in_stop,
        min_volume=rt_cfg.vad_barge_in.min_volume,
    )
    return RealtimeDeviceSettings(
        segmentation=_DEFAULT_SEGMENTATION,
        taper=taper,
        vad=vad,
        vad_barge_in=vad_barge_in,
    )


def realtime_policy_extras(device_id: str) -> dict[str, Any]:
    """Serialize taper + VAD settings for the hello ``realtime`` policy object."""
    rt = get_realtime_settings(device_id)
    return {
        "taper": {
            "t_idle1_ms": rt.taper.t_idle1_ms,
            "t_idle2_ms": rt.taper.t_idle2_ms,
        },
        "vad": {
            "confidence": rt.vad.confidence,
            "start_secs": rt.vad.start_secs,
            "stop_secs": rt.vad.stop_secs,
            "min_volume": rt.vad.min_volume,
        },
    }
