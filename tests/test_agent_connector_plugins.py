"""Unit and guardrail tests for bundled LangChain (AgentAdapter) and OpenClaw (ConnectorAdapter) plugins."""

from __future__ import annotations

import hashlib
import importlib
import inspect
import pkgutil
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.integration_metadata as integration_metadata
import vauxr.agents.langchain as langchain_compat
import vauxr.agents.registry as agent_registry
import vauxr.agents.support as support_mod
import vauxr.chat as chat_mod
import vauxr.plugins.agents as agent_plugins
import vauxr.plugins.connectors as connector_plugins
import vauxr.plugins.http as plugins_http
import vauxr.settings.providers as provider_settings
import vauxr.speech.store as speech_store
from tests.auth_helpers import owner_headers
from vauxr.config import reset_config
from vauxr.plugins.connectors.openclaw import (
    DOWNLOAD_PATH,
    PACKAGE_FILENAME,
    REVISION,
    SOURCE_URL,
    OpenClawPluginAdapter,
    package as openclaw_package,
)
from vauxr.plugins.host import PluginHost, bind_turn_transports, set_active_host
from vauxr.plugins.http import PLUGIN_HOST
from vauxr.plugins.sdk import (
    AgentAdapter,
    AgentDelta,
    ClientPackageArtifact,
    ConnectorAdapter,
    ConnectorPeerInfo,
    ConnectorSetupInfo,
    ConnectorStatus,
    HostContext,
    LiveConsultConnectorAdapter,
    PairedIntegrationInfo,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    TurnContext,
)
from vauxr.web.server import make_http_app


@dataclass(frozen=True)
class _FakeDist:
    name: str


@dataclass
class _FakeEntryPoint:
    name: str
    payload: Any
    dist: _FakeDist = _FakeDist("vauxr-plugin-custom")

    def load(self) -> Any:
        return self.payload


async def test_plugin_host_discovers_all_four_bundled_plugins(tmp_path: Path):
    host = PluginHost(data_dir=tmp_path)
    await host.start()
    try:
        bundled_ids = {"wyoming", "openai", "langchain", "openclaw"}
        assert bundled_ids <= set(host.plugins)
        for pid in bundled_ids:
            rec = host.plugins[pid]
            assert rec.origin == "bundled"
            assert rec.state == "enabled"

        assert "langchain" in host.agent_registry
        assert "openclaw" in host.connector_registry
        assert isinstance(host.agent_registry["langchain"], AgentAdapter)
        assert isinstance(host.connector_registry["openclaw"], ConnectorAdapter)
        assert isinstance(host.connector_registry["openclaw"], LiveConsultConnectorAdapter)

        # Dynamic routing resolution across agent & connector types.
        assert host.resolve_agent_plugin("langchain")[0:2] == ("agent", "langchain")
        assert host.resolve_agent_plugin("openclaw")[0:2] == ("connector", "openclaw")
        assert host.resolve_agent_plugin("openclaw-direct")[0:2] == ("connector", "openclaw")
        assert host.resolve_agent_plugin("unknown-type") is None
        assert {"langchain", "openclaw", "openclaw-direct"} <= host.known_agent_types()
    finally:
        await host.stop()


async def test_langchain_plugin_capabilities_providers_definitions_and_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    host = PluginHost(data_dir=tmp_path)
    await host.start()
    set_active_host(host)
    try:
        adapter = host.agent_registry["langchain"]
        assert adapter.capabilities.supported_modes == ("pipeline",)
        assert "ollama" in adapter.capabilities.compatible_model_providers
        assert "openai" in adapter.capabilities.compatible_model_providers

        readiness = await adapter.readiness()
        assert readiness.state == "ready"

        # Ollama & OpenAI ProviderSpecs are discovered from plugins without builtin_provider_specs.
        assert not hasattr(support_mod, "builtin_provider_specs")
        specs = provider_settings.provider_specs()
        assert "ollama" in specs
        assert specs["ollama"].allowed_auth == frozenset({"none"})
        assert "openai" in specs

        # Definitions discovery delegates dynamically through AgentAdapter plugins.
        defs = agent_plugins.definitions()
        assert {row["id"] for row in defs} == {"household", "vauxr-support"}
        assert agent_plugins.definition("household")["framework"] == "langchain"
        built = agent_plugins.build("vauxr-support")
        assert built["household"] is True and len(built["system"]) > 10

        # Answer streams through LangChainPluginAdapter.answer().
        async def fake_answer(agent_id: str, device_id: str, text: str, *, is_current: Any = None) -> str:
            assert is_current is not None and is_current()
            return f"echo:{agent_id}:{device_id}:{text}"

        monkeypatch.setattr(langchain_compat, "answer", fake_answer)
        turn = TurnContext(
            agent_id="vauxr-support",
            device_id="dev-1",
            session_key="vauxr:dev-1",
            text="hello",
            origin="chat",
        )
        deltas = [d async for d in adapter.answer(turn)]
        assert len(deltas) == 1
        assert deltas[0].text == "echo:vauxr-support:dev-1:hello"
        assert deltas[0].is_final is True
        assert deltas[0].run_id == "langchain"
    finally:
        set_active_host(None)
        await host.stop()
        reset_config()


async def test_openclaw_connector_metadata_lifecycle_health_and_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENCLAW_URL", raising=False)
    reset_config()
    host = PluginHost(data_dir=tmp_path)
    await host.start()
    try:
        connector = host.connector_registry["openclaw"]
        assert isinstance(connector, OpenClawPluginAdapter)
        assert connector.connector_id == "openclaw"
        assert connector.display_name == "OpenClaw"
        assert connector.auth_mode == "paired_ws"
        assert connector.supports_live_consult is True

        # Connect metadata includes pinned bundled archive artifact.
        setup = connector.connect_metadata("https://gateway.example")
        assert setup.connector_id == "openclaw"
        assert setup.client_package is not None
        assert setup.client_package.filename == PACKAGE_FILENAME
        assert setup.client_package.download_path == DOWNLOAD_PATH
        assert setup.client_package.revision == REVISION
        assert setup.client_package.source_url == SOURCE_URL
        assert setup.client_package.sha256 == hashlib.sha256(openclaw_package()).hexdigest()
        assert connector.client_package_bytes() == openclaw_package()

        # Lifecycle hooks update bounded health state.
        ctx = host.context_for("openclaw")
        await connector.on_paired(
            PairedIntegrationInfo(
                integration_id="int-1",
                agent_id="agent-1",
                display_name="Home OpenClaw",
                connector_id="openclaw",
                origin="https://gateway.example",
                created_at="2026-12-21T00:00:00Z",
            ),
            ctx,
        )
        assert (await connector.health("int-1")).state == "paired"

        await connector.on_connected(
            "int-1",
            ConnectorPeerInfo(
                integration_id="int-1",
                agent_id="agent-1",
                remote_addr="127.0.0.1",
                protocol_version="1",
                connected_at="2026-12-21T00:00:01Z",
            ),
        )
        connected_health = await connector.health("int-1")
        assert connected_health.state == "connected"
        assert connected_health.connected_peers == 1

        await connector.on_disconnected("int-1")
        assert (await connector.health("int-1")).state == "paired"

        await connector.on_revoked("int-1")
        assert (await connector.health("int-1")).state == "revoked"

        # Direct mode health when unconfigured vs connected.
        assert (await connector.health("openclaw-direct")).state == "unconfigured"

        class _FakeDirect:
            connected = True

            async def chat(self, session_key: str, message: str, on_delta: Any) -> None:
                on_delta("partial")
                on_delta(f"direct:{session_key}:{message}")

        turn_direct = TurnContext(
            agent_id="openclaw-direct",
            device_id="dev-2",
            session_key="vauxr:dev-2",
            text="ping",
            origin="chat",
        )
        with bind_turn_transports(direct_client=_FakeDirect()):
            deltas = [d async for d in connector.answer("openclaw-direct", turn_direct)]
        assert len(deltas) == 1
        assert deltas[0].text == "direct:vauxr:dev-2:ping"
        assert deltas[0].is_final is True

        # Paired inbound WS answer path via scoped AgentServer.
        class _FakeAgentServer:
            def __init__(self) -> None:
                self.listeners: dict[str, Any] = {}
                self.retained: list[str] = []
                self.released = 0

            def add_response_listener(self, device_id: str, listener: Any) -> None:
                self.listeners[device_id] = listener

            def remove_response_listener(self, device_id: str, listener: Any) -> None:
                if self.listeners.get(device_id) is listener:
                    self.listeners.pop(device_id, None)

            def retain_media_turn(self, agent_id: str, abort: Any, on_revoked: Any = None) -> None:
                self.retained.append(agent_id)

            def release_media_turn(self, abort: Any) -> None:
                self.released += 1

            def send_transcript(self, device_id: str, text: str, *, listener: Any = None) -> bool:
                target = listener or self.listeners[device_id]
                target["on_delta"]("run-9", f"paired:{text}")
                target["on_end"]("run-9")
                return True

        fake_server = _FakeAgentServer()
        turn_paired = TurnContext(
            agent_id="agent-1",
            device_id="dev-3",
            session_key="vauxr:dev-3",
            text="status",
            origin="chat",
        )
        with bind_turn_transports(agent_server=fake_server):
            paired_deltas = [d async for d in connector.answer("agent-1", turn_paired)]
        assert "".join(d.text for d in paired_deltas) == "paired:status"
        assert paired_deltas[-1].is_final is True
        assert fake_server.retained == ["agent-1"]
        assert fake_server.released == 1
        assert "dev-3" not in fake_server.listeners
    finally:
        await host.stop()
        reset_config()


async def test_generic_connector_package_download_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    reset_config()

    custom_bytes = b"custom-connector-tarball-payload"

    class _CustomConnector:
        @property
        def connector_id(self) -> str:
            return "custom-conn"

        @property
        def display_name(self) -> str:
            return "Custom Connector"

        @property
        def auth_mode(self) -> str:
            return "paired_ws"

        @property
        def supports_live_consult(self) -> bool:
            return False

        def connect_metadata(self, origin: str) -> ConnectorSetupInfo:
            return ConnectorSetupInfo(
                connector_id="custom-conn",
                display_name="Custom Connector",
                auth_mode="paired_ws",
                install_steps=("Install custom package.",),
                client_package=ClientPackageArtifact(
                    filename="vauxr-custom-conn-1.0.0.tgz",
                    download_path="/api/plugins/custom-conn/package",
                    sha256=hashlib.sha256(custom_bytes).hexdigest(),
                ),
            )

        def client_package_bytes(self) -> bytes:
            return custom_bytes

        async def on_paired(self, integration: PairedIntegrationInfo, host: HostContext) -> None:
            return None

        async def on_connected(self, integration_id: str, peer: ConnectorPeerInfo) -> None:
            return None

        async def on_disconnected(self, integration_id: str) -> None:
            return None

        async def on_revoked(self, integration_id: str) -> None:
            return None

        async def health(self, integration_id: str) -> ConnectorStatus:
            return ConnectorStatus(state="disconnected")

        async def answer(self, integration_id: str, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
            yield AgentDelta(text="ok", is_final=True)

    custom_ep = _FakeEntryPoint(
        name="custom-conn",
        payload=PluginDescriptor(
            manifest=PluginManifest(
                id="custom-conn",
                name="Custom Connector",
                version="1.0.0",
                capabilities=frozenset({"connector"}),
                min_vauxr_version="0.0.0.dev0",
            ),
            factory=lambda cfg, host: _CustomConnector(),
        ),
        dist=_FakeDist("vauxr"),
    )

    try:
        app = make_http_app()
        host = PluginHost(
            data_dir=tmp_path,
            entry_points_loader=lambda: [custom_ep],
        )
        host.start_sync_bundled()
        app[PLUGIN_HOST] = host

        async with TestClient(TestServer(app)) as client:
            assert (await client.get("/api/plugins/custom-conn/package")).status == 401
            headers = owner_headers(client)

            resp = await client.get("/api/plugins/custom-conn/package", headers=headers)
            assert resp.status == 200
            assert await resp.read() == custom_bytes
            assert resp.headers["Content-Disposition"] == 'attachment; filename="vauxr-custom-conn-1.0.0.tgz"'
            assert resp.headers["Cache-Control"] == "no-store"

            missing = await client.get("/api/plugins/nonexistent/package", headers=headers)
            assert missing.status == 404
    finally:
        reset_config()


def test_dynamic_pkgutil_discovery_and_isolation_for_agents_and_connectors(
    monkeypatch: pytest.MonkeyPatch,
):
    real_iter = pkgutil.iter_modules
    real_import = importlib.import_module

    # Bundled agent plugins discovery
    agent_eps = agent_plugins.bundled_agent_entry_points()
    assert "langchain" in {ep.name for ep in agent_eps}
    assert all(getattr(getattr(ep, "dist", None), "name", None) == "vauxr" for ep in agent_eps)

    # Bundled connector plugins discovery
    conn_eps = connector_plugins.bundled_connector_entry_points()
    assert "openclaw" in {ep.name for ep in conn_eps}
    assert all(getattr(getattr(ep, "dist", None), "name", None) == "vauxr" for ep in conn_eps)

    # Broken subpackage isolation for both namespaces
    def fake_iter(path: Any):
        yield from real_iter(path)
        yield pkgutil.ModuleInfo(module_finder=None, name="broken_subpkg", ispkg=True)

    def fake_import(name: str, package: str | None = None):
        if name.endswith(".broken_subpkg"):
            raise RuntimeError("boom during subpackage import")
        return real_import(name, package)

    monkeypatch.setattr(pkgutil, "iter_modules", fake_iter)
    monkeypatch.setattr(importlib, "import_module", fake_import)

    isolated_agents = {ep.name: ep for ep in agent_plugins.bundled_agent_entry_points()}
    assert "langchain" in isolated_agents and "broken_subpkg" in isolated_agents
    with pytest.raises(RuntimeError, match="boom during subpackage import"):
        isolated_agents["broken_subpkg"].load()

    isolated_conns = {ep.name: ep for ep in connector_plugins.bundled_connector_entry_points()}
    assert "openclaw" in isolated_conns and "broken_subpkg" in isolated_conns
    with pytest.raises(RuntimeError, match="boom during subpackage import"):
        isolated_conns["broken_subpkg"].load()


@pytest.mark.parametrize(
    "module",
    [
        chat_mod,
        agent_registry,
        integration_metadata,
        speech_store,
        plugins_http,
        agent_plugins,
        connector_plugins,
        provider_settings,
    ],
    ids=lambda mod: mod.__name__,
)
def test_guardrail_zero_hardcoded_openclaw_or_langchain_in_core_routing(module: Any):
    """Core routing, registry, metadata, speech policy, HTTP API, and discovery must not hardcode plugins."""
    source = inspect.getsource(module).lower()
    assert "openclaw" not in source, f"Found hardcoded 'openclaw' in {module.__name__}"
    assert "langchain" not in source, f"Found hardcoded 'langchain' in {module.__name__}"
    assert "builtin_provider_specs" not in source, f"Found removed bridge in {module.__name__}"
