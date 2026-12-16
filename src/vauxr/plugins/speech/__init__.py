"""Bundled speech & realtime plugins registered with PluginHost."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vauxr.plugins.speech.openai import (
    MANIFEST as OPENAI_MANIFEST,
    OpenAIPluginAdapter,
    plugin_descriptor as openai_plugin_descriptor,
)
from vauxr.plugins.speech.wyoming import (
    MANIFEST as WYOMING_MANIFEST,
    WyomingPluginAdapter,
    plugin_descriptor as wyoming_plugin_descriptor,
)


@dataclass(frozen=True)
class _BundledEntryPoint:
    """In-process entry point used when package metadata is not yet reinstalled."""

    name: str
    loader: Any
    origin: str = "bundled"

    def load(self) -> Any:
        return self.loader


def bundled_speech_entry_points() -> tuple[_BundledEntryPoint, ...]:
    """Return synthetic bundled entry points for wyoming and openai speech plugins."""
    return (
        _BundledEntryPoint(name="wyoming", loader=wyoming_plugin_descriptor),
        _BundledEntryPoint(name="openai", loader=openai_plugin_descriptor),
    )


__all__ = [
    "OPENAI_MANIFEST",
    "OpenAIPluginAdapter",
    "WYOMING_MANIFEST",
    "WyomingPluginAdapter",
    "bundled_speech_entry_points",
    "openai_plugin_descriptor",
    "wyoming_plugin_descriptor",
]
