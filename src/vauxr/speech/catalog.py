"""Dynamic PluginHost-backed speech & realtime provider catalog.

All STT, TTS, and Realtime adapter discovery, validation, and shipped backend
metadata are routed through PluginHost capability registries with zero
hardcoded provider branches.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vauxr.config_files import invalid, read_json
from vauxr.plugins.host import PluginHost, get_default_host
from vauxr.plugins.sdk import CapabilityKind
from vauxr.speech.models import Backend, Selection
from vauxr.speech.wyoming_protocol import WyomingEvent

if TYPE_CHECKING:
    from vauxr.config import Config

SPEECH_CAPABILITIES: frozenset[CapabilityKind] = frozenset({"stt", "tts", "realtime"})


def _adapter_names_for_kind(plugin_id: str, adapter: object, kind: str) -> frozenset[str]:
    declared = getattr(adapter, "supported_adapters", None)
    if isinstance(declared, Mapping):
        names = declared.get(kind)
        if isinstance(names, (set, frozenset, tuple, list)):
            return frozenset(str(n) for n in names)
    return frozenset({plugin_id})


def supported_adapters(
    kind: str,
    *,
    host: PluginHost | None = None,
    include_disabled: bool = False,
) -> frozenset[str]:
    """Return all adapter identifiers supported for a speech/realtime capability kind."""
    if kind not in SPEECH_CAPABILITIES:
        return frozenset()
    active_host = host if host is not None else get_default_host()
    registry = active_host.registry_for(kind)  # type: ignore[arg-type]
    names: set[str] = set()
    for plugin_id, adapter in registry.items():
        names.update(_adapter_names_for_kind(plugin_id, adapter, kind))
    if include_disabled:
        for plugin_id, record in active_host.plugins.items():
            if record.state == "enabled" or record.manifest is None or kind not in record.manifest.capabilities:
                continue
            factory = record.descriptor.factory if record.descriptor is not None else None
            declared = getattr(factory, "supported_adapters", None)
            if isinstance(declared, Mapping) and isinstance(
                declared.get(kind), (set, frozenset, tuple, list)
            ):
                names.update(str(n) for n in declared[kind])
            else:
                names.add(plugin_id)
    return frozenset(names)


def resolve_adapter(
    kind: str,
    adapter_name: str,
    *,
    host: PluginHost | None = None,
) -> tuple[str, Any] | None:
    """Resolve an enabled (plugin_id, adapter) pair handling adapter_name for kind."""
    if kind not in SPEECH_CAPABILITIES:
        return None
    active_host = host if host is not None else get_default_host()
    registry = active_host.registry_for(kind)  # type: ignore[arg-type]
    if adapter_name in registry:
        return adapter_name, registry[adapter_name]
    for plugin_id, adapter in registry.items():
        if adapter_name in _adapter_names_for_kind(plugin_id, adapter, kind):
            return plugin_id, adapter
    return None


def is_backend_enabled(backend: Backend, *, host: PluginHost | None = None) -> bool:
    """Return True iff an enabled PluginHost plugin provides this backend capability and adapter."""
    return resolve_adapter(backend.kind, backend.adapter, host=host) is not None


def visible_backends(
    backends: Iterable[Backend],
    *,
    host: PluginHost | None = None,
) -> tuple[Backend, ...]:
    """Filter configured backends to those whose owning plugin is currently enabled."""
    active_host = host if host is not None else get_default_host()
    return tuple(b for b in backends if is_backend_enabled(b, host=active_host))


def validate_backend(
    backend: Backend,
    *,
    host: PluginHost | None = None,
    allow_disabled: bool = False,
) -> None:
    allowed = supported_adapters(backend.kind, host=host, include_disabled=allow_disabled)
    if (
        backend.adapter not in allowed
        or not all(isinstance(v, str) and v for v in (backend.id, backend.model, backend.host))
        or type(backend.port) is not int
        or not 1 <= backend.port <= 65535
        or not isinstance(backend.voices, tuple)
        or (backend.kind in ("tts", "realtime") and not backend.voices)
        or any(not isinstance(v, str) or not v for v in backend.voices)
        or len(set(backend.voices)) != len(backend.voices)
    ):
        raise ValueError("Invalid speech backend")
    resolved = resolve_adapter(backend.kind, backend.adapter, host=host)
    if resolved is not None:
        validator = getattr(resolved[1], "validate_backend", None)
        if callable(validator):
            validator(backend)


def shipped_backends(cfg: Config, *, host: PluginHost | None = None) -> tuple[Backend, ...]:
    """Collect default shipped deployments from all enabled speech/realtime plugins."""
    active_host = host if host is not None else get_default_host()
    adapters_by_id: dict[str, Any] = {}
    for kind in ("stt", "tts", "realtime"):
        for plugin_id, adapter in active_host.registry_for(kind).items():
            adapters_by_id.setdefault(plugin_id, adapter)
    ordered = sorted(
        adapters_by_id.items(),
        key=lambda item: (getattr(item[1], "shipped_priority", 100), item[0]),
    )
    seen_ids: set[str] = set()
    backends: list[Backend] = []
    for _plugin_id, adapter in ordered:
        provider_fn = getattr(adapter, "shipped_backends", None)
        if callable(provider_fn):
            for backend in provider_fn(cfg):
                if backend.id not in seen_ids:
                    seen_ids.add(backend.id)
                    backends.append(backend)
    return tuple(backends)


def parse_backends(
    raw: object,
    path: Path,
    *,
    host: PluginHost | None = None,
    allow_disabled: bool = False,
) -> tuple[Backend, ...]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 32:
        raise invalid(path, "providers", "expected an array of 1–32 providers")
    backends = []
    for index, item in enumerate(raw):
        try:
            if not isinstance(item, dict) or not isinstance(item.get("voices", []), list):
                raise TypeError
            b = Backend(**{**item, "voices": tuple(item.get("voices", []))})
            validate_backend(b, host=host, allow_disabled=allow_disabled)
        except (TypeError, ValueError):
            raise invalid(
                path,
                f"providers[{index}]",
                "expected id, kind, supported adapter, model, host, port (1–65535), and voices for TTS/realtime; no credentials",
            ) from None
        backends.append(b)
    if len({b.id for b in backends}) != len(backends):
        raise invalid(path, "providers", "provider IDs must be unique")
    return tuple(backends)


def load_backends(cfg: Config, *, host: PluginHost | None = None) -> tuple[Backend, ...]:
    path = Path(cfg.data_dir) / "speech.json"
    if not path.exists():
        return shipped_backends(cfg, host=host)
    data = read_json(path)
    if not isinstance(data, dict):
        raise invalid(path, "$", "expected an object")
    return parse_backends(data.get("providers"), path, host=host, allow_disabled=True)


def synthesis_event(text: str, selection: Selection) -> WyomingEvent:
    return WyomingEvent("synthesize", {"text": text, "voice": {"name": selection.voice_id}})
