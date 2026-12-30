"""Dynamic discovery for bundled speech & realtime plugins."""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Any

from vauxr.plugins.sdk import PluginDescriptor


@dataclass(frozen=True)
class _BundledDist:
    """Distribution provenance for uninstalled dev-tree speech plugin entries."""

    name: str = "vauxr"


@dataclass(frozen=True)
class _BundledEntryPoint:
    """In-process entry point used when package metadata is not yet reinstalled."""

    name: str
    loader: Any = None
    dist: _BundledDist = _BundledDist()
    error: Exception | None = None

    def load(self) -> Any:
        if self.error is not None:
            raise self.error
        return self.loader


def bundled_speech_entry_points() -> tuple[_BundledEntryPoint, ...]:
    """Discover bundled speech plugin subpackages dynamically without hardcoded imports.

    Each subpackage exporting a plugin descriptor or callable is surfaced as a
    bundled entry point. Import failures are isolated per subpackage and deferred to
    PluginHost.discover() so a broken subpackage cannot block sibling plugins.
    Enablement state continues to be gated by PluginHost via data/plugins.json.
    """
    discovered: list[_BundledEntryPoint] = []
    for module_info in sorted(pkgutil.iter_modules(__path__), key=lambda item: item.name):
        if not module_info.ispkg or module_info.name.startswith("_"):
            continue
        module_name = f"{__name__}.{module_info.name}"
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001
            discovered.append(_BundledEntryPoint(name=module_info.name, error=exc))
            continue

        exported = getattr(module, "plugin", None)
        if isinstance(exported, PluginDescriptor) or callable(exported):
            discovered.append(_BundledEntryPoint(name=module_info.name, loader=exported))
    return tuple(discovered)


__all__ = ["bundled_speech_entry_points"]
