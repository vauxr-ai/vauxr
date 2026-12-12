"""Translate legacy persisted and protocol mode names at system boundaries."""
from collections.abc import Callable
from typing import Literal

VoiceMode = Literal["pipeline", "live"]
VOICE_MODES = frozenset({"pipeline", "live"})
_LEGACY_MODES = {"standard": "pipeline", "realtime": "live"}
_EXTERNAL_MODES = {mode: legacy for legacy, mode in _LEGACY_MODES.items()}


def canonical_mode(value: object) -> object:
    return _LEGACY_MODES.get(value, value) if isinstance(value, str) else value


def legacy_mode(value: object) -> object:
    return _EXTERNAL_MODES.get(value, value) if isinstance(value, str) else value


def translate_mode_fields(fields: dict, convert: Callable[[object], object]) -> dict:
    """Translate only voice-mode fields, never provider IDs or the realtime transport."""
    translated = dict(fields)
    for key in ("mode", "default_mode"):
        if key in translated:
            translated[key] = convert(translated[key])
    for key in ("integration_modes", "enabled_modes", "available_modes"):
        if isinstance(translated.get(key), list):
            translated[key] = [convert(mode) for mode in translated[key]]
    if isinstance(translated.get("selection"), dict):
        translated["selection"] = translate_mode_fields(translated["selection"], convert)
    return translated


def translate_speech_document(data: dict, convert: Callable[[object], object]) -> dict:
    result = dict(data)
    if isinstance(result.get("defaults"), dict):
        result["defaults"] = translate_mode_fields(result["defaults"], convert)
    for key in ("devices", "agents"):
        if isinstance(result.get(key), dict):
            result[key] = {
                identity: translate_mode_fields(fields, convert) if isinstance(fields, dict) else fields
                for identity, fields in result[key].items()
            }
    return result
