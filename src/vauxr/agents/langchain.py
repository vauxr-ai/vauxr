"""Compatibility re-exports for the bundled LangChain AgentAdapter plugin."""

from vauxr.plugins.agents.langchain.runtime import (
    State,
    _answer,
    _history,
    _pending,
    _response_json,
    aiohttp,
    answer,
    settings,
)

__all__ = [
    "State",
    "_answer",
    "_history",
    "_pending",
    "_response_json",
    "aiohttp",
    "answer",
    "settings",
]
