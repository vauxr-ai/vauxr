"""Dynamic discovery for bundled agent plugins and agent definition lookup."""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Any

from vauxr.plugins.sdk import PluginDescriptor


@dataclass(frozen=True)
class _BundledDist:
    """Distribution provenance for uninstalled dev-tree agent plugin entries."""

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


def bundled_agent_entry_points() -> tuple[_BundledEntryPoint, ...]:
    """Discover bundled agent plugin subpackages dynamically without hardcoded imports.

    Each subpackage exporting a plugin descriptor or callable is surfaced as a
    bundled entry point. Import failures are isolated per subpackage and deferred to
    PluginHost.discover() so a broken subpackage cannot block sibling plugins.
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


def _definition_providers() -> list[Any]:
    from vauxr.plugins.host import get_default_host

    host = get_default_host()
    providers: list[Any] = []
    for adapter in host.agent_registry.values():
        if callable(getattr(adapter, "list_definitions", None)):
            providers.append(adapter)
    return providers


def definitions() -> list[dict]:
    """Collect validated agent definitions dynamically from active AgentAdapter plugins."""
    rows: list[dict] = []
    for provider in _definition_providers():
        rows.extend(provider.list_definitions())
    return rows


def definition(definition_id: str) -> dict:
    """Return one validated agent definition by ID across active AgentAdapter plugins."""
    return next(row for row in definitions() if row["id"] == definition_id)


def build(definition_id: str) -> dict:
    """Build one registered agent implementation via its owning AgentAdapter plugin."""
    for provider in _definition_providers():
        build_fn = getattr(provider, "build_definition", None)
        if not callable(build_fn):
            continue
        try:
            return build_fn(definition_id)
        except StopIteration:
            continue
    raise StopIteration(definition_id)


__all__ = ["build", "bundled_agent_entry_points", "definition", "definitions"]
