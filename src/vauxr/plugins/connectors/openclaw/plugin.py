"""Built-in OpenClaw connector plugin (ConnectorAdapter + LiveConsultConnectorAdapter).

Covers paired inbound /agent WS (vauxr-openclaw) and outbound direct WS
(openclaw-direct), bundled client archive metadata, lifecycle hooks, health
reporting, and turn/live-consult streaming.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

from vauxr.config import get_config
from vauxr.plugins.sdk import (
    AgentDelta,
    ClientPackageArtifact,
    ConnectorAuthMode,
    ConnectorHealthState,
    ConnectorPeerInfo,
    ConnectorSetupInfo,
    ConnectorStatus,
    HostContext,
    HumanContext,
    LiveBootstrapContext,
    PairedIntegrationInfo,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    TranscriptFragment,
    TurnContext,
)

REVISION = "9b3b0f5fca46b536aa69d258c2ec161ad2698b2a"
PACKAGE_RESOURCE = "openclaw-9b3b0f5f.tgz"
PACKAGE_FILENAME = "vauxr-openclaw-9b3b0f5f.tgz"
DOWNLOAD_PATH = "/api/plugins/openclaw/package"
SOURCE_URL = f"https://github.com/vauxr-ai/vauxr-openclaw/tree/{REVISION}"
_MAX_TEXT_LIMIT = 32000

MANIFEST = PluginManifest(
    id="openclaw",
    name="OpenClaw",
    version="1.0.0",
    capabilities=frozenset({"connector"}),
    min_vauxr_version="0.0.0.dev0",
    multi_instance=False,
    description=(
        "Paired OpenClaw gateway connector supporting inbound /agent WebSocket "
        "integrations and direct outbound gateway connections."
    ),
    homepage="https://github.com/vauxr-ai/vauxr-openclaw",
)


def package() -> bytes:
    """Return the pinned bundled OpenClaw client archive bytes."""
    return files(__package__).joinpath(PACKAGE_RESOURCE).read_bytes()


def package_sha256() -> str:
    """Return the SHA-256 hex digest of the bundled OpenClaw client archive."""
    return hashlib.sha256(package()).hexdigest()


class OpenClawPluginAdapter:
    """Bundled OpenClaw ConnectorAdapter + LiveConsultConnectorAdapter."""

    sync_start_ready: bool = True
    supported_agent_types: frozenset[str] = frozenset({"openclaw", "openclaw-direct"})

    def __init__(self, config: PluginInstanceConfig, host: HostContext) -> None:
        self._config = config
        self._host = host
        self._agent_server: Any = None
        self._direct_client: Any = None
        self._paired: dict[str, PairedIntegrationInfo] = {}
        self._peers: dict[str, ConnectorPeerInfo] = {}
        self._revoked: set[str] = set()

    # --- Runtime transport binding (configured by core server startup) ---

    def set_runtime_transports(
        self,
        *,
        agent_server: Any = None,
        direct_client: Any = None,
    ) -> None:
        if agent_server is not None:
            self._agent_server = agent_server
        if direct_client is not None:
            self._direct_client = direct_client

    # --- ConnectorAdapter properties ---

    @property
    def connector_id(self) -> str:
        return "openclaw"

    @property
    def display_name(self) -> str:
        return "OpenClaw"

    @property
    def auth_mode(self) -> ConnectorAuthMode:
        return "paired_ws"

    @property
    def supports_live_consult(self) -> bool:
        return True

    # --- Connect metadata & bundled client artifact ---

    def connect_metadata(self, origin: str) -> ConnectorSetupInfo:
        clean_origin = origin.rstrip("/") if origin else ""
        artifact = ClientPackageArtifact(
            filename=PACKAGE_FILENAME,
            download_path=DOWNLOAD_PATH,
            sha256=package_sha256(),
            revision=REVISION,
            source_url=SOURCE_URL,
        )
        install_target = f"{clean_origin}{DOWNLOAD_PATH}" if clean_origin else DOWNLOAD_PATH
        return ConnectorSetupInfo(
            connector_id=self.connector_id,
            display_name=self.display_name,
            auth_mode=self.auth_mode,
            install_steps=(
                f"Download the pinned OpenClaw plugin archive from {install_target}.",
                "Install the archive into your OpenClaw gateway.",
                "Pair the gateway with Vauxr using an enrollment code from Settings.",
            ),
            requested_scopes=("agent:connect", "agent:announce"),
            client_package=artifact,
            docs_url=SOURCE_URL,
        )

    def client_package_bytes(self) -> bytes:
        return package()

    # --- Lifecycle hooks ---

    async def on_paired(self, integration: PairedIntegrationInfo, host: HostContext) -> None:
        self._host = host
        self._revoked.discard(integration.integration_id)
        self._paired[integration.integration_id] = integration

    async def on_connected(self, integration_id: str, peer: ConnectorPeerInfo) -> None:
        self._revoked.discard(integration_id)
        self._peers[integration_id] = peer

    async def on_disconnected(self, integration_id: str) -> None:
        self._peers.pop(integration_id, None)

    async def on_revoked(self, integration_id: str) -> None:
        self._peers.pop(integration_id, None)
        self._paired.pop(integration_id, None)
        self._revoked.add(integration_id)

    async def health(self, integration_id: str) -> ConnectorStatus:
        if integration_id == "openclaw-direct":
            if not get_config().openclaw.url:
                return ConnectorStatus(
                    state="unconfigured",
                    detail="OPENCLAW_URL is not configured",
                    connected_peers=0,
                )
            direct = self._resolve_direct_client()
            if direct is not None and getattr(direct, "connected", False):
                return ConnectorStatus(
                    state="connected",
                    detail="OpenClaw Direct outbound gateway connected",
                    connected_peers=1,
                )
            return ConnectorStatus(
                state="disconnected",
                detail="OpenClaw Direct outbound gateway not connected",
                connected_peers=0,
            )

        if integration_id in self._revoked:
            return ConnectorStatus(state="revoked", detail="Integration revoked", connected_peers=0)

        if integration_id in self._peers:
            return ConnectorStatus(
                state="connected",
                detail="Paired OpenClaw peer connected",
                connected_peers=1,
            )

        server = self._resolve_agent_server()
        if server is not None:
            conns = getattr(server, "_connections", {})
            conn = conns.get(integration_id)
            if conn is not None and not getattr(getattr(conn, "ws", None), "closed", True):
                return ConnectorStatus(
                    state="connected",
                    detail="Paired OpenClaw peer connected",
                    connected_peers=1,
                )

        if integration_id in self._paired:
            return ConnectorStatus(
                state="paired",
                detail="Paired OpenClaw integration awaiting peer connection",
                connected_peers=0,
            )

        state: ConnectorHealthState = "disconnected"
        return ConnectorStatus(state=state, detail="OpenClaw peer disconnected", connected_peers=0)

    # --- Turn execution (paired inbound WS & openclaw-direct outbound WS) ---

    def _resolve_agent_server(self) -> Any:
        from vauxr.plugins.host import get_turn_transports

        transports = get_turn_transports()
        if transports is not None and transports.agent_server is not None:
            return transports.agent_server
        return self._agent_server

    def _resolve_direct_client(self) -> Any:
        from vauxr.plugins.host import get_turn_transports

        transports = get_turn_transports()
        if transports is not None and transports.direct_client is not None:
            return transports.direct_client
        return self._direct_client

    async def answer(self, integration_id: str, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        if integration_id == "openclaw-direct" or turn_ctx.agent_id == "openclaw-direct":
            async for delta in self._answer_direct(turn_ctx):
                yield delta
            return
        async for delta in self._answer_paired(integration_id, turn_ctx):
            yield delta

    async def _answer_direct(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        direct = self._resolve_direct_client()
        if direct is None:
            raise ConnectionError("Selected agent is not connected")

        latest = ""

        def cumulative(text: str) -> None:
            nonlocal latest
            if len(text) > _MAX_TEXT_LIMIT:
                raise OverflowError("Text response exceeded its limit")
            latest = text

        await direct.chat(turn_ctx.session_key, turn_ctx.text, cumulative)
        yield AgentDelta(text=latest, is_final=True, run_id="openclaw-direct")

    async def _answer_paired(
        self, integration_id: str, turn_ctx: TurnContext
    ) -> AsyncIterator[AgentDelta]:
        from vauxr.plugins.host import get_turn_transports

        server = self._resolve_agent_server()
        if server is None:
            raise ConnectionError("Selected agent is not connected")

        transports = get_turn_transports()
        on_revoked = transports.on_revoked if transports is not None else None
        abort = turn_ctx.abort_event or asyncio.Event()
        queue: asyncio.Queue[tuple[str, str, str]] = asyncio.Queue()
        total_chars = 0

        def on_delta(run_id: str, chunk: str) -> None:
            nonlocal total_chars
            total_chars += len(chunk)
            if total_chars > _MAX_TEXT_LIMIT:
                queue.put_nowait(
                    ("overflow", run_id, "Text response exceeded its limit; check action status before retrying")
                )
                return
            queue.put_nowait(("delta", run_id, chunk))

        def on_end(run_id: str) -> None:
            queue.put_nowait(("end", run_id, ""))

        def on_error(run_id: str, message: str) -> None:
            queue.put_nowait(("error", run_id, message))

        listener = {"on_delta": on_delta, "on_end": on_end, "on_error": on_error}
        server.add_response_listener(turn_ctx.device_id, listener)
        server.retain_media_turn(turn_ctx.agent_id or integration_id, abort, on_revoked)
        try:
            if not server.send_transcript(turn_ctx.device_id, turn_ctx.text, listener=listener):
                raise ConnectionError("Selected agent is not connected")
            while True:
                kind, run_id, payload = await queue.get()
                if kind == "delta":
                    yield AgentDelta(text=payload, is_final=False, run_id=run_id)
                elif kind == "end":
                    yield AgentDelta(text="", is_final=True, run_id=run_id)
                    return
                elif kind == "overflow":
                    raise OverflowError(payload)
                elif kind == "error":
                    raise RuntimeError(payload or "Agent request failed")
        finally:
            server.remove_response_listener(turn_ctx.device_id, listener)
            server.release_media_turn(abort)

    # --- LiveConsultConnectorAdapter ---

    async def bootstrap_live(
        self,
        integration_id: str,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
        human: HumanContext | None = None,
    ) -> LiveBootstrapContext:
        server = self._resolve_agent_server()
        if server is None:
            return LiveBootstrapContext()
        result = await server.realtime_request(
            agent_id,
            device_id,
            session_id,
            "bootstrap",
            {},
        )
        instructions = str(result.get("instructions") or "") if isinstance(result, dict) else ""
        raw_messages = result.get("messages", ()) if isinstance(result, dict) else ()
        messages = tuple(m for m in raw_messages if isinstance(m, dict))
        return LiveBootstrapContext(instructions=instructions, messages=messages)

    async def record_live_transcript(
        self,
        integration_id: str,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
        fragments: Sequence[TranscriptFragment],
    ) -> None:
        server = self._resolve_agent_server()
        if server is None or not fragments:
            return
        payload = {
            "fragments": [
                {"id": f.id, "role": f.role, "text": f.text, "delivered": f.delivered}
                for f in fragments
            ]
        }
        await server.realtime_request(agent_id, device_id, session_id, "record_transcript", payload)

    async def release_live(
        self,
        integration_id: str,
        *,
        agent_id: str,
        device_id: str,
        session_id: str,
    ) -> None:
        server = self._resolve_agent_server()
        if server is None:
            return
        await server.realtime_request(agent_id, device_id, session_id, "release", {})

    # --- Registry, metadata & speech policy delegation hooks ---

    def validate_agent_row(self, row: dict[str, Any]) -> str | None:
        return self.validate_reserved_agent_row(row)

    def validate_reserved_agent_row(self, row: dict[str, Any]) -> str | None:
        if (row.get("type") == "openclaw-direct") != (row.get("id") == "openclaw-direct") or (
            row.get("type") == "openclaw-direct"
            and (not row.get("builtin") or row.get("integration"))
        ):
            return "OpenClaw Direct must use its builtin ID and type"
        return None

    def is_agent_valid(self, agent: Any) -> bool | None:
        if getattr(agent, "type", None) == "openclaw-direct":
            return bool(get_config().openclaw.url)
        return None

    def startup_builtin_agents(self) -> list[dict[str, Any]]:
        if not get_config().openclaw.url:
            return []
        return [
            {
                "id": "openclaw-direct",
                "name": "OpenClaw Direct",
                "type": "openclaw-direct",
                "createdAt": datetime.fromtimestamp(0, tz=UTC).isoformat(),
                "builtin": True,
            }
        ]

    def public_metadata(self, agent: Any) -> dict[str, str]:
        agent_type = getattr(agent, "type", "")
        builtin = bool(getattr(agent, "builtin", False))
        integration = bool(getattr(agent, "integration", False))
        return {
            "framework": "openclaw",
            "configuration": (
                "builtin"
                if builtin
                else "operator-managed"
                if agent_type == "openclaw-direct"
                else "enrolled"
                if integration
                else "registered"
            ),
        }

    def supported_modes_for(self, agent: Any) -> list[str]:
        if getattr(agent, "type", None) == "openclaw":
            return ["pipeline", "live"]
        return ["pipeline"]

    def uses_inbound_ws(self, agent: Any) -> bool:
        return getattr(agent, "type", None) == "openclaw"


def _factory(config: PluginInstanceConfig, host: HostContext) -> OpenClawPluginAdapter:
    return OpenClawPluginAdapter(config, host)


_factory.supported_agent_types = OpenClawPluginAdapter.supported_agent_types  # type: ignore[attr-defined]


def plugin() -> PluginDescriptor:
    """Entry-point factory for the bundled OpenClaw ConnectorAdapter plugin."""
    return PluginDescriptor(manifest=MANIFEST, factory=_factory)
