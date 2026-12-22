"""Public integration configuration provenance from the agent registry."""

from __future__ import annotations

from typing import Literal, TypedDict

from vauxr.agents.registry import Agent
from vauxr.plugins.host import get_default_host


class IntegrationMetadata(TypedDict):
    framework: str
    configuration: Literal["enrolled", "operator-managed", "registered", "builtin", "local"]


def public_metadata(agent: Agent) -> IntegrationMetadata:
    """Describe configuration provenance without inferring connection health."""
    owner = get_default_host().agent_type_owner(agent.type)
    metadata_fn = getattr(owner, "public_metadata", None)
    if callable(metadata_fn):
        return metadata_fn(agent)
    return {
        "framework": agent.type,
        "configuration": (
            "builtin"
            if agent.builtin
            else "local"
            if agent.type == "langchain"
            else "enrolled"
            if agent.integration
            else "registered"
        ),
    }
