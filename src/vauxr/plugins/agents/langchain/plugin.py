"""Built-in LangChain agent plugin (AgentAdapter).

Covers Vauxr Support, Household assistant, and local LangChain runnables,
declaring compatible model providers and Ollama ProviderSpec metadata.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from vauxr.plugins.agents.langchain.definitions import (
    build as _build_definition,
    definition as _get_definition,
    definitions as _list_definitions,
)
import vauxr.agents.langchain as _lc_runtime
from vauxr.plugins.sdk import (
    AgentCapabilities,
    AgentDelta,
    HostContext,
    PipecatSessionContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    TurnContext,
)
from vauxr.settings.providers import ProviderSpec

if TYPE_CHECKING:
    from pipecat.pipeline.pipeline import Pipeline

COMPATIBLE_MODEL_PROVIDERS: tuple[str, ...] = ("ollama", "openai")

OLLAMA_PROVIDER_SPEC = ProviderSpec(
    id="ollama",
    allowed_auth=frozenset({"none"}),
)

MANIFEST = PluginManifest(
    id="langchain",
    name="LangChain",
    version="1.0.0",
    capabilities=frozenset({"agent"}),
    min_vauxr_version="0.0.0.dev0",
    multi_instance=False,
    description=(
        "Built-in local LangChain agent runtime covering Vauxr Support, "
        "Household assistant, and registered local runnables."
    ),
)


class LangChainPluginAdapter:
    """Bundled LangChain AgentAdapter implementation."""

    sync_start_ready: bool = True
    PROVIDER_SPEC: ProviderSpec = OLLAMA_PROVIDER_SPEC
    supported_agent_types: frozenset[str] = frozenset({"langchain"})

    def __init__(self, config: PluginInstanceConfig, host: HostContext) -> None:
        self._config = config
        self._host = host
        self._capabilities = AgentCapabilities(
            supported_modes=("pipeline",),
            supports_streaming=True,
            supports_live_consult=False,
            supports_proactive_push=False,
            supports_custom_pipeline=False,
            compatible_model_providers=COMPATIBLE_MODEL_PROVIDERS,
        )

    @property
    def capabilities(self) -> AgentCapabilities:
        return self._capabilities

    async def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        reply = await _lc_runtime.answer(
            turn_ctx.agent_id,
            turn_ctx.device_id,
            turn_ctx.text,
            is_current=turn_ctx.is_current,
        )
        yield AgentDelta(text=reply, is_final=True, run_id="langchain")

    async def create_pipecat_pipeline(self, ctx: PipecatSessionContext) -> Pipeline | None:
        return None

    async def start(self, host: HostContext) -> None:
        self._host = host

    async def stop(self) -> None:
        return None

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready", detail="LangChain local agent runtime ready")

    # --- Bundled definition & registry delegation hooks ---

    def list_definitions(self) -> list[dict]:
        return _list_definitions()

    def get_definition(self, definition_id: str) -> dict:
        return _get_definition(definition_id)

    def build_definition(self, definition_id: str) -> dict:
        return _build_definition(definition_id)

    def validate_agent_row(self, row: dict[str, Any]) -> str | None:
        try:
            _get_definition(row.get("definition_id", ""))
        except (StopIteration, TypeError):
            return "Unknown registered agent definition"
        if row.get("integration"):
            return "Registered local agents do not use integration credentials"
        return self.validate_reserved_agent_row(row)

    def validate_reserved_agent_row(self, row: dict[str, Any]) -> str | None:
        if row.get("id") == "vauxr-support" and (
            row.get("type") != "langchain"
            or row.get("definition_id") != "vauxr-support"
            or not row.get("builtin")
            or row.get("integration")
        ):
            return "Default Support must retain its registered builtin identity"
        return None

    def migrate_legacy_row(self, row: dict[str, Any]) -> bool:
        if row.get("type") in ("support", "langgraph"):
            row["definition_id"] = "vauxr-support" if row["type"] == "support" else "household"
            row["type"] = "langchain"
            return True
        return False

    def default_support_agent(self) -> dict[str, Any]:
        return {
            "id": "vauxr-support",
            "name": "Vauxr Support",
            "type": "langchain",
            "createdAt": datetime.fromtimestamp(0, tz=UTC).isoformat(),
            "builtin": True,
            "definition_id": "vauxr-support",
        }

    def public_metadata(self, agent: Any) -> dict[str, str]:
        return {
            "framework": "langchain",
            "configuration": "builtin" if getattr(agent, "builtin", False) else "local",
        }

    def supported_modes_for(self, agent: Any) -> list[str]:
        return list(self._capabilities.supported_modes)

    def is_local_pipeline(self, agent: Any) -> bool:
        return True


def _factory(config: PluginInstanceConfig, host: HostContext) -> LangChainPluginAdapter:
    return LangChainPluginAdapter(config, host)


_factory.PROVIDER_SPEC = OLLAMA_PROVIDER_SPEC  # type: ignore[attr-defined]
_factory.compatible_model_providers = COMPATIBLE_MODEL_PROVIDERS  # type: ignore[attr-defined]
_factory.supported_agent_types = LangChainPluginAdapter.supported_agent_types  # type: ignore[attr-defined]


def plugin() -> PluginDescriptor:
    """Entry-point factory for the bundled LangChain AgentAdapter plugin."""
    return PluginDescriptor(manifest=MANIFEST, factory=_factory)
