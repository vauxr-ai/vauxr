"""Bundled LangChain agent plugin package."""

from vauxr.plugins.agents.langchain.definitions import build, definition, definitions
from vauxr.plugins.agents.langchain.plugin import (
    COMPATIBLE_MODEL_PROVIDERS,
    MANIFEST,
    OLLAMA_PROVIDER_SPEC,
    LangChainPluginAdapter,
    plugin,
)

__all__ = [
    "COMPATIBLE_MODEL_PROVIDERS",
    "MANIFEST",
    "OLLAMA_PROVIDER_SPEC",
    "LangChainPluginAdapter",
    "build",
    "definition",
    "definitions",
    "plugin",
]
