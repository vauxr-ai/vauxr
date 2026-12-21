"""Bundled unified OpenAI speech & realtime plugin."""

from vauxr.plugins.speech.openai.plugin import (
    MANIFEST,
    OpenAIPluginAdapter,
    plugin,
)

__all__ = ["MANIFEST", "OpenAIPluginAdapter", "plugin"]
