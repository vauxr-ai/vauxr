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
            else "enrolled"
            if agent.integration
            else "registered"
        ),
    }


def type_label(agent: Agent) -> str:
    """Return a human-readable display label for the agent's plugin or type."""
    host = get_default_host()
    owner = host.agent_type_owner(agent.type)
    label_fn = getattr(owner, "type_label", None)
    if callable(label_fn):
        label = label_fn(agent)
        if isinstance(label, str) and label.strip():
            return label.strip()
    record = host.plugins.get(agent.type)
    if record is not None and record.manifest is not None and record.manifest.name:
        return f"Built-in · {record.manifest.name}" if agent.builtin else record.manifest.name
    return "Built-in · agent plugin" if agent.builtin else "Agent plugin"
