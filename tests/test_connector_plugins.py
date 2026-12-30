"""Unit and guardrail tests for the bundled OpenClaw ConnectorAdapter plugin."""

from __future__ import annotations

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
import vauxr.agents.registry as agent_registry
import vauxr.chat as chat_mod
import vauxr.plugins.connectors as connector_plugins
import vauxr.plugins.http as plugins_http
import vauxr.speech.store as speech_store
from tests.auth_helpers import owner_headers
from vauxr.config import reset_config
from vauxr.plugins.connectors.openclaw import (
    HOMEPAGE,
    OpenClawPluginAdapter,
)
from vauxr.plugins.host import PluginHost, bind_turn_transports
from vauxr.plugins.http import PLUGIN_HOST
from vauxr.plugins.sdk import (
    AgentDelta,
    ConnectorAdapter,
    ConnectorPeerInfo,
    ConnectorSetupInfo,
    ConnectorStatus,
    HostContext,
    LiveConsultConnectorAdapter,
    PairedIntegrationInfo,
    PluginDescriptor,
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


async def test_plugin_host_discovers_all_bundled_plugins(tmp_path: Path):
    host = PluginHost(data_dir=tmp_path)
    await host.start()
    try:
        bundled_ids = {"wyoming", "openai", "openclaw", "vauxr-support", "delegator"}
        assert bundled_ids == {
            pid for pid, rec in host.plugins.items() if rec.origin == "bundled"
        }
        for pid in bundled_ids:
            rec = host.plugins[pid]
            assert rec.origin == "bundled"
            assert rec.state == "enabled"

        assert "openclaw" in host.connector_registry
        assert isinstance(host.connector_registry["openclaw"], ConnectorAdapter)
        assert isinstance(host.connector_registry["openclaw"], LiveConsultConnectorAdapter)

        # Dynamic routing resolution for connector-owned agent types.
        assert host.resolve_agent_plugin("openclaw")[0:2] == ("connector", "openclaw")
        assert host.resolve_agent_plugin("openclaw-direct")[0:2] == ("connector", "openclaw")
        assert host.resolve_agent_plugin("unknown-type") is None
        assert {"openclaw", "openclaw-direct"} <= host.known_agent_types()
    finally:
        await host.stop()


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

        # Connect metadata references standard package manager install + docs.
        setup = connector.connect_metadata("https://gateway.example")
        assert setup.connector_id == "openclaw"
        assert setup.docs_url == HOMEPAGE
        assert len(setup.install_steps) >= 2
        assert not hasattr(connector, "client_package_bytes")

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



def test_dynamic_pkgutil_discovery_and_isolation_for_connectors(
    monkeypatch: pytest.MonkeyPatch,
):
    real_iter = pkgutil.iter_modules
    real_import = importlib.import_module

    # Bundled connector plugins discovery
    conn_eps = connector_plugins.bundled_connector_entry_points()
    assert "openclaw" in {ep.name for ep in conn_eps}
    assert all(getattr(getattr(ep, "dist", None), "name", None) == "vauxr" for ep in conn_eps)

    # Broken subpackage isolation
    def fake_iter(path: Any):
        yield from real_iter(path)
        yield pkgutil.ModuleInfo(module_finder=None, name="broken_subpkg", ispkg=True)

    def fake_import(name: str, package: str | None = None):
        if name.endswith(".broken_subpkg"):
            raise RuntimeError("boom during subpackage import")
        return real_import(name, package)

    monkeypatch.setattr(pkgutil, "iter_modules", fake_iter)
    monkeypatch.setattr(importlib, "import_module", fake_import)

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
        connector_plugins,
    ],
    ids=lambda mod: mod.__name__,
)
def test_guardrail_zero_hardcoded_openclaw_in_core_routing(module: Any):
    """Core routing, registry, metadata, speech policy, HTTP API, and connector discovery must not hardcode openclaw."""
    source = inspect.getsource(module).lower()
    assert "openclaw" not in source, f"Found hardcoded 'openclaw' in {module.__name__}"
