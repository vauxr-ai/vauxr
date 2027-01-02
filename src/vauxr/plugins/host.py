"""Vauxr PluginHost runtime: entry-point discovery, fail-closed validation, lifecycle, and HostContext."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from contextlib import aclosing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, entry_points
from importlib.metadata import version as pkg_version
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from packaging.version import InvalidVersion, Version

from vauxr.agents.conversation import BackendConversationTurn
from vauxr.agents.reply_origin import get_reply_origin
from vauxr.config_files import read_json, update_json
from vauxr.plugins.schema import validate_json_schema
from vauxr.plugins.sdk import (
    CAPABILITY_IDS,
    CAPABILITY_KINDS,
    CAPABILITY_SCOPE_KINDS,
    MAX_CONSULT_DEPTH,
    Agent,
    AnnounceResult,
    BackendConversationScope,
    CapabilityId,
    CapabilityKind,
    CapabilityRequest,
    ClientActionResult,
    ClientActionSummary,
    ConnectorAdapter,
    ConsultCycleError,
    ConsultDepthError,
    ConsultResult,
    HostContext,
    HumanContext,
    PluginAdapter,
    PluginConflictError,
    PluginDescriptor,
    PluginError,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    RealtimeAdapter,
    ResolvedModelProfile,
    STTAdapter,
    TTSAdapter,
    TurnCapabilities,
    TurnContext,
    WebhookResult,
    WebhookSummary,
)
from vauxr.plugins.settings import PluginStore, validate_setting_fields
from vauxr.settings.providers import (
    ID,
    ProviderStore,
    provider_matches_compatible,
    provider_specs,
    resolve_profile,
)
from vauxr.settings.providers import directory as default_data_dir
from vauxr.settings.providers import text as valid_text

log = logging.getLogger("vauxr.plugins.host")

ENTRY_POINT_GROUP = "vauxr.plugins"
DEFAULT_START_TIMEOUT = 15.0
DEFAULT_STOP_TIMEOUT = 10.0
ANNOUNCEMENT_TEXT_LIMIT = 2000
_FOLLOW_UP_TAG = re.compile(r"\[\[follow_up\]\]", re.IGNORECASE)
_IDEMPOTENCY_CACHE_LIMIT = 256

PluginState = Literal["failed", "disabled", "enabled"]
PluginOrigin = Literal["bundled", "third_party"]

_CAPABILITY_PROTOCOLS: dict[CapabilityKind, type[object]] = {
    "stt": STTAdapter,
    "tts": TTSAdapter,
    "realtime": RealtimeAdapter,
    "agent": Agent,
    "connector": ConnectorAdapter,
}

_consult_chain: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "vauxr_consult_chain", default=()
)
_consult_root: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vauxr_consult_root", default=None
)


@dataclass(frozen=True)
class TurnTransports:
    """Request-scoped transport handles passed implicitly into adapter answer() calls."""

    agent_server: Any = None
    direct_client: Any = None
    on_revoked: Callable[[], Awaitable[None]] | None = None


_turn_transports: contextvars.ContextVar[TurnTransports | None] = contextvars.ContextVar(
    "vauxr_turn_transports", default=None
)


def get_turn_transports() -> TurnTransports | None:
    """Return the active request-scoped transport handles, if bound."""
    return _turn_transports.get()


@contextmanager
def bind_turn_transports(
    *,
    agent_server: Any = None,
    direct_client: Any = None,
    on_revoked: Callable[[], Awaitable[None]] | None = None,
) -> Iterator[None]:
    """Bind request-scoped transport handles for the duration of a turn."""
    token = _turn_transports.set(
        TurnTransports(
            agent_server=agent_server,
            direct_client=direct_client,
            on_revoked=on_revoked,
        )
    )
    try:
        yield
    finally:
        _turn_transports.reset(token)


def iter_bundled_entry_points() -> tuple[Any, ...]:
    """Discover bundled entry points across speech, connector, and agent plugin namespaces."""
    from vauxr.plugins.agents import bundled_agent_entry_points
    from vauxr.plugins.connectors import bundled_connector_entry_points
    from vauxr.plugins.speech import bundled_speech_entry_points

    discovered: list[Any] = []
    seen: set[str] = set()
    for bundle_fn in (
        bundled_speech_entry_points,
        bundled_connector_entry_points,
        bundled_agent_entry_points,
    ):
        for ep in bundle_fn():
            if ep.name not in seen:
                discovered.append(ep)
                seen.add(ep.name)
    return tuple(discovered)

AnnounceDispatcher = Callable[[str, str, bool, str | None], Awaitable[AnnounceResult]]
UsageChecker = Callable[[str, str | None], Sequence[dict[str, str]]]


class _ManifestValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class PluginRecord:
    """Runtime state and metadata for one discovered plugin entry."""

    id: str
    entry_point_name: str
    origin: PluginOrigin
    state: PluginState
    manifest: PluginManifest | None = None
    descriptor: PluginDescriptor | None = None
    adapter: PluginAdapter | None = None
    instances: dict[str, PluginAdapter] = field(default_factory=dict)
    error_code: str = ""
    error: str = ""
    enabled_at: str | None = None


@dataclass(frozen=True)
class ConnectorBinding:
    """Active routing binding from a Vauxr agent_id to a paired ConnectorAdapter integration."""

    agent_id: str
    connector_id: str
    integration_id: str
    paired_valid: bool = True


def current_vauxr_version() -> str:
    """Return the installed vauxr package version or 0.0.0.dev0 in source checkouts."""
    try:
        return pkg_version("vauxr")
    except PackageNotFoundError:
        return "0.0.0.dev0"


def validate_manifest(
    manifest: object,
    *,
    running_vauxr_version: str | None = None,
    allow_dev_version: bool = True,
) -> PluginManifest:
    """Validate a PluginManifest fail-closed against the Plugin SDK contract."""
    if not isinstance(manifest, PluginManifest):
        raise _ManifestValidationError("invalid_manifest", "Expected PluginManifest instance")
    if not isinstance(manifest.id, str) or not ID.fullmatch(manifest.id):
        raise _ManifestValidationError("invalid_manifest", "Invalid plugin ID format")
    if not valid_text(manifest.name):
        raise _ManifestValidationError("invalid_manifest", "Plugin name must be a non-empty bounded string")
    if not isinstance(manifest.version, str) or not manifest.version:
        raise _ManifestValidationError("invalid_manifest", "Plugin version must be a PEP 440 string")
    try:
        Version(manifest.version)
    except InvalidVersion as err:
        raise _ManifestValidationError("invalid_manifest", "Plugin version is not valid PEP 440") from err
    if not isinstance(manifest.min_vauxr_version, str) or not manifest.min_vauxr_version:
        raise _ManifestValidationError("invalid_manifest", "min_vauxr_version must be a PEP 440 string")
    try:
        min_ver = Version(manifest.min_vauxr_version)
    except InvalidVersion as err:
        raise _ManifestValidationError(
            "invalid_manifest", "min_vauxr_version is not valid PEP 440"
        ) from err
    if (
        not isinstance(manifest.capabilities, frozenset)
        or not manifest.capabilities
        or not manifest.capabilities <= CAPABILITY_KINDS
    ):
        raise _ManifestValidationError(
            "invalid_manifest", "capabilities must be a non-empty frozenset of supported capability kinds"
        )
    if type(manifest.multi_instance) is not bool:
        raise _ManifestValidationError("invalid_manifest", "multi_instance must be a boolean")
    if not isinstance(manifest.description, str) or len(manifest.description) > 500 or any(
        ord(c) < 32 for c in manifest.description
    ):
        raise _ManifestValidationError("invalid_manifest", "Invalid plugin description")
    if not isinstance(manifest.homepage, str) or (
        manifest.homepage
        and (not valid_text(manifest.homepage, 500) or not manifest.homepage.startswith(("http://", "https://")))
    ):
        raise _ManifestValidationError("invalid_manifest", "Invalid plugin homepage URL")
    try:
        validate_setting_fields(manifest.settings_fields, min_fields=0, max_fields=32)
        validate_setting_fields(manifest.instance_settings_fields, min_fields=0, max_fields=32)
    except ValueError as err:
        raise _ManifestValidationError("invalid_manifest", str(err)) from err
    if manifest.instance_settings_fields and not manifest.multi_instance and len(manifest.capabilities) <= 1:
        raise _ManifestValidationError(
            "invalid_manifest",
            "instance_settings_fields requires multi_instance=True or multiple capabilities",
        )
    if not isinstance(manifest.requested_capabilities, tuple):
        raise _ManifestValidationError(
            "invalid_manifest", "requested_capabilities must be a tuple of CapabilityRequest"
        )
    seen_cap_ids: set[str] = set()
    for req in manifest.requested_capabilities:
        if not isinstance(req, CapabilityRequest):
            raise _ManifestValidationError(
                "invalid_manifest", "requested_capabilities entries must be CapabilityRequest instances"
            )
        if req.id not in CAPABILITY_IDS:
            raise _ManifestValidationError(
                "invalid_manifest", f"Unsupported requested capability ID: {req.id!r}"
            )
        if req.id in seen_cap_ids:
            raise _ManifestValidationError(
                "invalid_manifest", f"Duplicate requested capability ID: {req.id!r}"
            )
        if (
            not isinstance(req.reason, str)
            or not 1 <= len(req.reason.strip()) <= 240
            or any(ord(c) < 32 or ord(c) == 127 for c in req.reason)
        ):
            raise _ManifestValidationError(
                "invalid_manifest",
                f"CapabilityRequest.reason for {req.id!r} must be 1..240 plain-text chars",
            )
        expected_scope = CAPABILITY_SCOPE_KINDS[req.id]
        if req.scope_kind != expected_scope:
            raise _ManifestValidationError(
                "invalid_manifest",
                f"CapabilityRequest.scope_kind for {req.id!r} must be {expected_scope!r}",
            )
        if not isinstance(req.bundled_default_grant, tuple) or len(req.bundled_default_grant) > 32:
            raise _ManifestValidationError(
                "invalid_manifest",
                f"CapabilityRequest.bundled_default_grant for {req.id!r} must be a tuple of at most 32 strings",
            )
        if any(
            not isinstance(item, str)
            or not 1 <= len(item) <= 128
            or any(ord(c) < 32 or ord(c) == 127 for c in item)
            for item in req.bundled_default_grant
        ):
            raise _ManifestValidationError(
                "invalid_manifest",
                f"CapabilityRequest.bundled_default_grant for {req.id!r} contains an invalid entry",
            )
        seen_cap_ids.add(req.id)

    active_version_str = running_vauxr_version if running_vauxr_version is not None else current_vauxr_version()
    try:
        active_ver = Version(active_version_str)
    except InvalidVersion:
        active_ver = Version("0.0.0.dev0")
    if active_ver.is_devrelease and active_ver.base_version == "0.0.0" and allow_dev_version:
        if active_ver < min_ver:
            log.warning(
                "Allowing plugin %s (min_vauxr_version=%s) on dev build %s",
                manifest.id,
                manifest.min_vauxr_version,
                active_version_str,
            )
    elif active_ver < min_ver:
        raise _ManifestValidationError(
            "incompatible_version",
            f"Requires Vauxr >= {manifest.min_vauxr_version} (running {active_version_str})",
        )
    return manifest


def verify_adapter_protocols(adapter: object, capabilities: Iterable[CapabilityKind]) -> None:
    """Verify that an adapter instance satisfies every declared capability Protocol."""
    for cap in capabilities:
        protocol = _CAPABILITY_PROTOCOLS.get(cap)
        if protocol is None or not isinstance(adapter, protocol):
            raise TypeError(f"Adapter does not satisfy declared {cap!r} protocol")


def _entry_point_origin(ep: Any) -> PluginOrigin:
    dist = getattr(ep, "dist", None)
    dist_name = getattr(dist, "name", None)
    if isinstance(dist_name, str) and dist_name.strip().lower() == "vauxr":
        return "bundled"
    return "third_party"


def _sanitize_error(err: BaseException) -> str:
    msg = f"{type(err).__name__}: {err}" if str(err) else type(err).__name__
    msg = "".join(ch if ord(ch) >= 32 else " " for ch in msg)
    return msg[:300]


def _sanitize_readiness_detail(raw: object, secret_values: Iterable[str] = ()) -> str:
    """Return a bounded single-line detail string with control chars and secrets removed."""
    text = "".join(ch if ord(ch) >= 32 else " " for ch in str(raw or ""))
    text = " ".join(text.split())
    for secret in secret_values:
        if secret and len(secret) >= 4 and secret in text:
            text = text.replace(secret, "[redacted]")
    return text[:200]


class _ScopedHostContext:
    """Per-plugin/instance HostContext implementation injected by PluginHost."""

    def __init__(
        self,
        host: PluginHost,
        plugin_id: str,
        *,
        instance_id: str | None = None,
    ) -> None:
        self._host = host
        self._plugin_id = plugin_id
        self._instance_id = instance_id

    @property
    def _caller_id(self) -> str:
        return self._instance_id or self._plugin_id

    def open_backend_conversation(
        self, turn_ctx: TurnContext, target_agent_id: str,
    ) -> BackendConversationScope | None:
        return self._host._open_backend_conversation(self._plugin_id, turn_ctx, target_agent_id)

    def finish_backend_conversation(self, scope: BackendConversationScope, reply: str) -> None:
        if not isinstance(scope, BackendConversationTurn) or scope.reply.done():
            return
        scope.reply.set_result(reply)
        if not scope.delegated:
            async def persist() -> None:
                try:
                    await scope.run()
                except (RuntimeError, TimeoutError, OSError, ValueError, TypeError):
                    log.warning("Backend conversation turn could not be saved")

            self._host._track_background(persist())

    async def consult_agent(
        self,
        target_agent_id: str,
        prompt: str,
        *,
        device_id: str,
        human: HumanContext | None = None,
        background: bool = False,
        timeout: float = 300.0,
        on_delivered: Callable[[ConsultResult], None] | None = None,
        conversation: BackendConversationScope | None = None,
    ) -> ConsultResult:
        return await self._host._consult_agent(
            caller_id=self._caller_id,
            caller_plugin_id=self._plugin_id,
            target_agent_id=target_agent_id,
            prompt=prompt,
            device_id=device_id,
            human=human,
            background=background,
            timeout=timeout,
            on_delivered=on_delivered,
            conversation=conversation,
        )

    async def announce(
        self,
        device_id: str,
        text: str,
        *,
        follow_up: bool = False,
        idempotency_key: str | None = None,
    ) -> AnnounceResult:
        return await self._host._announce(
            plugin_id=self._plugin_id,
            device_id=device_id,
            text_message=text,
            follow_up=follow_up,
            idempotency_key=idempotency_key,
        )

    def resolve_model_profile(self, profile_id: str) -> ResolvedModelProfile:
        return self._host._resolve_model_profile(
            plugin_id=self._plugin_id,
            instance_id=self._instance_id,
            profile_id=profile_id,
        )

    def get_settings(self, *, instance_id: str | None = None) -> PluginInstanceConfig:
        effective_instance = instance_id if instance_id is not None else self._instance_id
        return self._host.get_plugin_config(self._plugin_id, instance_id=effective_instance)


class _ScopedWebhooksCapability:
    """Per-turn allowlist-gated named webhook capability."""

    def __init__(self, host: PluginHost, plugin_id: str, device_id: str) -> None:
        self._host = host
        self._plugin_id = plugin_id
        self._device_id = device_id

    def _allowed_ids(self) -> tuple[str, ...]:
        grants = self._host.get_capability_grants(self._plugin_id)
        return grants.get("webhooks.invoke", ())

    async def list(self) -> tuple[WebhookSummary, ...]:
        allowed = set(self._allowed_ids())
        if not allowed:
            return ()
        from vauxr.web import webhooks

        return tuple(
            WebhookSummary(id=hook.id, name=hook.name, description="")
            for hook in webhooks.get_all()
            if hook.id in allowed
        )

    async def invoke(self, action_id: str) -> WebhookResult:
        if not isinstance(action_id, str) or not action_id:
            return WebhookResult(status="denied", action_id=str(action_id), detail="Invalid action ID")
        allowed = self._allowed_ids()
        if action_id not in allowed:
            return WebhookResult(status="denied", action_id=action_id, detail="Webhook not permitted")
        from vauxr.web import webhooks

        if webhooks.get(action_id) is None:
            return WebhookResult(status="not_found", action_id=action_id, detail="Webhook not found")
        outcome = await webhooks.execute_named(action_id, self._device_id)
        http_status = outcome.get("http_status")
        status_int = http_status if type(http_status) is int else None
        if outcome.get("delivered") is True:
            return WebhookResult(
                status="delivered",
                action_id=action_id,
                http_status=status_int,
                external_state_verified=False,
            )
        if outcome.get("delivered") is False:
            return WebhookResult(
                status="failed",
                action_id=action_id,
                http_status=status_int,
                external_state_verified=False,
                detail=f"HTTP {status_int}" if status_int is not None else "Delivery failed",
            )
        return WebhookResult(
            status="failed",
            action_id=action_id,
            http_status=status_int,
            external_state_verified=False,
            detail=str(outcome.get("error", "Webhook delivery failed")),
        )


class _ScopedClientActionsCapability:
    """Per-turn device-scoped client-declared action capability."""

    def __init__(self, host: PluginHost, plugin_id: str, device_id: str) -> None:
        self._host = host
        self._plugin_id = plugin_id
        self._device_id = device_id

    def _allowed_actions(self) -> tuple[str, ...]:
        grants = self._host.get_capability_grants(self._plugin_id)
        return grants.get("client.actions", ())

    def _is_permitted(self, name: str, allowed: tuple[str, ...]) -> bool:
        return "*" in allowed or name in allowed

    async def list_actions(self) -> tuple[ClientActionSummary, ...]:
        allowed = self._allowed_actions()
        if not allowed:
            return ()
        import vauxr.devices.registry as device_registry

        declared = device_registry.get_client_actions(self._device_id)
        return tuple(
            action
            for action_name, action in declared.items()
            if self._is_permitted(action_name, allowed)
        )

    async def invoke(self, name: str, params: Mapping[str, Any]) -> ClientActionResult:
        if not isinstance(name, str) or not name:
            return ClientActionResult(status="denied", name=str(name), detail="Invalid action name")
        allowed = self._allowed_actions()
        if not self._is_permitted(name, allowed):
            return ClientActionResult(status="denied", name=name, detail="Client action not permitted")
        import vauxr.devices.registry as device_registry

        declared = device_registry.get_client_actions(self._device_id)
        action = declared.get(name)
        if action is None:
            return ClientActionResult(
                status="unavailable",
                name=name,
                detail="Action is not declared by the connected device",
            )
        if not isinstance(params, Mapping):
            return ClientActionResult(
                status="invalid_params", name=name, detail="Parameters must be an object"
            )
        schema_error = validate_json_schema(dict(params), action.params_schema)
        if schema_error is not None:
            return ClientActionResult(status="invalid_params", name=name, detail=schema_error)
        outcome = await device_registry.dispatch_client_action(self._device_id, name, params)
        raw_status = outcome.get("status")
        if raw_status == "ok":
            return ClientActionResult(
                status="ok",
                name=name,
                data=outcome.get("data"),
                detail=str(outcome.get("detail", "")),
            )
        if raw_status == "timeout":
            return ClientActionResult(
                status="timeout", name=name, detail=str(outcome.get("detail", "Timed out"))
            )
        if raw_status == "unavailable":
            return ClientActionResult(
                status="unavailable", name=name, detail=str(outcome.get("detail", "Unavailable"))
            )
        return ClientActionResult(
            status="failed",
            name=name,
            data=outcome.get("data"),
            detail=str(outcome.get("detail", "Client action failed")),
        )


class _ScopedTurnCapabilities:
    """Per-turn permission-scoped host capabilities bound onto TurnContext.capabilities."""

    def __init__(self, host: PluginHost, plugin_id: str, device_id: str) -> None:
        self._webhooks = _ScopedWebhooksCapability(host, plugin_id, device_id)
        self._client = _ScopedClientActionsCapability(host, plugin_id, device_id)

    @property
    def webhooks(self) -> _ScopedWebhooksCapability:
        return self._webhooks

    @property
    def client(self) -> _ScopedClientActionsCapability:
        return self._client


class PluginHost:
    """Central runtime host for Vauxr plugins, capability registries, and HostContext primitives."""

    def __init__(
        self,
        data_dir: Path | None = None,
        *,
        vauxr_version: str | None = None,
        allow_dev_version: bool = True,
        entry_points_loader: Callable[[], Iterable[Any]] | None = None,
        announce_dispatcher: AnnounceDispatcher | None = None,
        usage_checker: UsageChecker | None = None,
        start_timeout: float = DEFAULT_START_TIMEOUT,
        stop_timeout: float = DEFAULT_STOP_TIMEOUT,
        max_consult_depth: int = MAX_CONSULT_DEPTH,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.state_path = self.data_dir / "plugins.json"
        self.settings_store = PluginStore(self.data_dir)
        self.vauxr_version = vauxr_version if vauxr_version is not None else current_vauxr_version()
        self.allow_dev_version = allow_dev_version
        self._entry_points_loader = entry_points_loader
        self._announce_dispatcher = announce_dispatcher
        self._usage_checker = usage_checker
        self.start_timeout = start_timeout
        self.stop_timeout = stop_timeout
        self.max_consult_depth = max_consult_depth

        self._discovered = False
        self._plugins: dict[str, PluginRecord] = {}
        self._failed_entries: list[PluginRecord] = []

        self._stt: dict[str, STTAdapter] = {}
        self._tts: dict[str, TTSAdapter] = {}
        self._realtime: dict[str, RealtimeAdapter] = {}
        self._agent: dict[str, Agent] = {}
        self._connector: dict[str, ConnectorAdapter] = {}

        self._connector_bindings: dict[str, ConnectorBinding] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._conversation_slots: set[asyncio.Future[bool]] = set()
        self._conversation_tails: dict[tuple[str, str], asyncio.Future[bool]] = {}
        self._idempotency_keys: OrderedDict[tuple[str, str, str], None] = OrderedDict()

    # --- Dynamic capability registries (read-only views) ---

    @property
    def stt_registry(self) -> Mapping[str, STTAdapter]:
        return MappingProxyType(self._stt)

    @property
    def tts_registry(self) -> Mapping[str, TTSAdapter]:
        return MappingProxyType(self._tts)

    @property
    def realtime_registry(self) -> Mapping[str, RealtimeAdapter]:
        return MappingProxyType(self._realtime)

    @property
    def agent_registry(self) -> Mapping[str, Agent]:
        return MappingProxyType(self._agent)

    @property
    def connector_registry(self) -> Mapping[str, ConnectorAdapter]:
        return MappingProxyType(self._connector)

    def registry_for(self, capability: CapabilityKind) -> Mapping[str, PluginAdapter]:
        registries: dict[CapabilityKind, Mapping[str, PluginAdapter]] = {
            "stt": self.stt_registry,
            "tts": self.tts_registry,
            "realtime": self.realtime_registry,
            "agent": self.agent_registry,
            "connector": self.connector_registry,
        }
        if capability not in registries:
            raise ValueError(f"Unknown capability kind: {capability!r}")
        return registries[capability]

    @property
    def plugins(self) -> Mapping[str, PluginRecord]:
        return MappingProxyType(self._plugins)

    @property
    def failed_entries(self) -> tuple[PluginRecord, ...]:
        return tuple(self._failed_entries)

    def context_for(self, plugin_id: str, *, instance_id: str | None = None) -> HostContext:
        """Return a scoped HostContext for a discovered plugin."""
        if plugin_id not in self._plugins:
            raise KeyError(f"Unknown plugin: {plugin_id!r}")
        return _ScopedHostContext(self, plugin_id, instance_id=instance_id)

    # --- Connector integration routing bindings ---

    def register_connector_binding(
        self,
        agent_id: str,
        connector_id: str,
        integration_id: str,
        *,
        paired_valid: bool = True,
    ) -> None:
        self._connector_bindings[agent_id] = ConnectorBinding(
            agent_id=agent_id,
            connector_id=connector_id,
            integration_id=integration_id,
            paired_valid=paired_valid,
        )

    def unregister_connector_binding(self, agent_id: str) -> None:
        self._connector_bindings.pop(agent_id, None)

    # --- Persistence (data/plugins.json) ---

    def read_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"version": 1, "plugins": {}}
        data = read_json(self.state_path)
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "plugins"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["plugins"], dict)
        ):
            raise ValueError("Invalid plugins.json schema")
        for plugin_id, row in data["plugins"].items():
            if (
                not isinstance(plugin_id, str)
                or not isinstance(row, dict)
                or ("enabled" in row and type(row.get("enabled")) is not bool)
            ):
                raise ValueError("Invalid plugin state entry in plugins.json")
            caps = row.get("capabilities")
            if caps is not None:
                if not isinstance(caps, dict):
                    raise ValueError("Invalid capabilities entry in plugins.json")
                for cap_id, items in caps.items():
                    if cap_id not in CAPABILITY_IDS or not isinstance(items, list):
                        raise ValueError("Invalid capability grant in plugins.json")
                    if any(
                        not isinstance(item, str)
                        or not 1 <= len(item) <= 128
                        or any(ord(c) < 32 or ord(c) == 127 for c in item)
                        for item in items
                    ):
                        raise ValueError("Invalid capability allowlist entry in plugins.json")
        return data

    def _default_capability_grants(self, record: PluginRecord) -> dict[CapabilityId, tuple[str, ...]]:
        if record.manifest is None:
            return {}
        return {
            req.id: (
                tuple(req.bundled_default_grant)
                if record.origin == "bundled" and req.bundled_default_grant
                else ()
            )
            for req in record.manifest.requested_capabilities
        }

    def get_capability_grants(self, plugin_id: str) -> dict[CapabilityId, tuple[str, ...]]:
        """Return live per-capability allowlists for a plugin (re-read from plugins.json)."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            return {}
        requested = {req.id for req in record.manifest.requested_capabilities}
        if not requested:
            return {}
        grants = self._default_capability_grants(record)
        try:
            persisted = self.read_state()
        except (OSError, ValueError):
            return grants
        row = persisted.get("plugins", {}).get(plugin_id)
        if isinstance(row, dict) and isinstance(row.get("capabilities"), dict):
            stored_caps = row["capabilities"]
            for cap_id in requested:
                if cap_id in stored_caps:
                    grants[cap_id] = tuple(stored_caps[cap_id])
        return grants

    def set_capability_grants(
        self,
        plugin_id: str,
        grants: Mapping[str, Sequence[str]],
    ) -> dict[CapabilityId, list[str]]:
        """Validate and atomically persist capability allowlist grants in data/plugins.json."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            raise KeyError(f"Unknown or unvalidated plugin: {plugin_id!r}")
        if not isinstance(grants, Mapping):
            raise ValueError("Capability grants must be a mapping")
        requested = {req.id for req in record.manifest.requested_capabilities}
        normalized: dict[CapabilityId, list[str]] = {}
        for cap_id, raw_items in grants.items():
            if cap_id not in CAPABILITY_IDS or cap_id not in requested:
                raise ValueError(f"Capability {cap_id!r} is not requested by plugin {plugin_id!r}")
            if not isinstance(raw_items, (list, tuple)):
                raise ValueError(f"Allowlist for {cap_id!r} must be a list of strings")
            cleaned: list[str] = []
            seen: set[str] = set()
            for item in raw_items:
                if (
                    not isinstance(item, str)
                    or not 1 <= len(item.strip()) <= 128
                    or any(ord(c) < 32 or ord(c) == 127 for c in item)
                ):
                    raise ValueError(f"Invalid allowlist entry for {cap_id!r}")
                val = item.strip()
                if val not in seen:
                    cleaned.append(val)
                    seen.add(val)
            normalized[cap_id] = cleaned  # type: ignore[index]

        def change(existing: dict[str, Any]) -> dict[str, Any]:
            base = existing if existing else {"version": 1, "plugins": {}}
            plugins_map = dict(base.get("plugins", {}))
            entry = dict(plugins_map.get(plugin_id, {}))
            if "enabled" not in entry:
                entry["enabled"] = record.state == "enabled"
            if "origin" not in entry:
                entry["origin"] = record.origin
            existing_caps = dict(entry.get("capabilities", {}))
            existing_caps.update(normalized)
            entry["capabilities"] = existing_caps
            plugins_map[plugin_id] = entry
            return {"version": 1, "plugins": plugins_map}

        update_json(self.state_path, change)
        return {k: list(v) for k, v in self.get_capability_grants(plugin_id).items()}

    def create_turn_capabilities(
        self,
        plugin_id: str,
        *,
        instance_id: str | None = None,
        agent_id: str,
        device_id: str,
    ) -> TurnCapabilities:
        """Bind a fresh, turn-scoped TurnCapabilities handle for one Agent turn."""
        del instance_id, agent_id
        return _ScopedTurnCapabilities(self, plugin_id, device_id)

    def _persist_plugin_state(
        self,
        plugin_id: str,
        *,
        enabled: bool,
        origin: PluginOrigin,
        enabled_at: str | None = None,
    ) -> None:
        def change(existing: dict[str, Any]) -> dict[str, Any]:
            base = existing if existing else {"version": 1, "plugins": {}}
            plugins_map = dict(base.get("plugins", {}))
            entry = dict(plugins_map.get(plugin_id, {}))
            entry["enabled"] = enabled
            entry["origin"] = origin
            if enabled and enabled_at is not None:
                entry["enabled_at"] = enabled_at
            plugins_map[plugin_id] = entry
            return {"version": 1, "plugins": plugins_map}

        update_json(self.state_path, change)

    def _desired_enabled(self, plugin_id: str, origin: PluginOrigin, persisted: dict[str, Any]) -> bool:
        entry = persisted.get("plugins", {}).get(plugin_id)
        if isinstance(entry, dict) and type(entry.get("enabled")) is bool:
            return entry["enabled"]
        # Bundled plugins default to enabled; third-party plugins default to disabled (installed != active).
        return origin == "bundled"

    # --- Discovery & Fail-Closed Validation ---

    def _iter_entry_points(self) -> Iterable[Any]:
        if self._entry_points_loader is not None:
            return self._entry_points_loader()

        discovered = list(entry_points(group=ENTRY_POINT_GROUP))
        seen_bundled = {
            str(getattr(ep, "name", ""))
            for ep in discovered
            if _entry_point_origin(ep) == "bundled"
        }
        for ep in iter_bundled_entry_points():
            if ep.name not in seen_bundled:
                discovered.append(ep)
                seen_bundled.add(ep.name)
        return discovered

    def discover(self) -> Mapping[str, PluginRecord]:
        """Discover and validate entry points inside per-plugin error boundaries."""
        self._plugins.clear()
        self._failed_entries.clear()
        candidates_by_id: dict[str, list[PluginRecord]] = {}

        for ep in self._iter_entry_points():
            ep_name = str(getattr(ep, "name", "<unknown>"))
            origin = _entry_point_origin(ep)
            try:
                loaded = ep.load()
            except Exception as err:  # noqa: BLE001
                failed = PluginRecord(
                    id=ep_name,
                    entry_point_name=ep_name,
                    origin=origin,
                    state="failed",
                    error_code="import_error",
                    error=_sanitize_error(err),
                )
                self._failed_entries.append(failed)
                if ep_name not in self._plugins:
                    self._plugins[ep_name] = failed
                continue

            try:
                descriptor = loaded if isinstance(loaded, PluginDescriptor) else loaded() if callable(loaded) else None
                if not isinstance(descriptor, PluginDescriptor) or not callable(descriptor.factory):
                    raise _ManifestValidationError(
                        "invalid_descriptor",
                        "Entry point must resolve to a PluginDescriptor or factory returning one",
                    )
                manifest = validate_manifest(
                    descriptor.manifest,
                    running_vauxr_version=self.vauxr_version,
                    allow_dev_version=self.allow_dev_version,
                )
            except _ManifestValidationError as err:
                failed_id = (
                    descriptor.manifest.id
                    if isinstance(locals().get("descriptor"), PluginDescriptor)
                    and isinstance(descriptor.manifest, PluginManifest)
                    and isinstance(descriptor.manifest.id, str)
                    and descriptor.manifest.id
                    else ep_name
                )
                failed = PluginRecord(
                    id=failed_id,
                    entry_point_name=ep_name,
                    origin=origin,
                    state="failed",
                    error_code=err.code,
                    error=_sanitize_error(err),
                )
                self._failed_entries.append(failed)
                if failed_id not in self._plugins:
                    self._plugins[failed_id] = failed
                continue
            except Exception as err:  # noqa: BLE001
                failed = PluginRecord(
                    id=ep_name,
                    entry_point_name=ep_name,
                    origin=origin,
                    state="failed",
                    error_code="invalid_descriptor",
                    error=_sanitize_error(err),
                )
                self._failed_entries.append(failed)
                if ep_name not in self._plugins:
                    self._plugins[ep_name] = failed
                continue

            record = PluginRecord(
                id=manifest.id,
                entry_point_name=ep_name,
                origin=origin,
                state="disabled",
                manifest=manifest,
                descriptor=descriptor,
            )
            candidates_by_id.setdefault(manifest.id, []).append(record)

        for plugin_id, candidates in candidates_by_id.items():
            if len(candidates) == 1:
                self._plugins[plugin_id] = candidates[0]
                continue
            bundled = [c for c in candidates if c.origin == "bundled"]
            third_party = [c for c in candidates if c.origin != "bundled"]
            if len(bundled) == 1:
                self._plugins[plugin_id] = bundled[0]
                for conflict in third_party:
                    conflict.state = "failed"
                    conflict.error_code = "duplicate_id"
                    conflict.error = f"Third-party plugin cannot shadow bundled plugin {plugin_id!r}"
                    self._failed_entries.append(conflict)
            else:
                for conflict in candidates:
                    conflict.state = "failed"
                    conflict.error_code = "duplicate_id"
                    conflict.error = f"Duplicate plugin ID {plugin_id!r} declared by multiple packages"
                    self._failed_entries.append(conflict)
                self._plugins[plugin_id] = candidates[0]

        self._discovered = True
        return self.plugins

    # --- Lifecycle: start / stop / hot enable / hot disable ---

    async def start(self) -> None:
        """Discover plugins and activate those enabled by policy or data/plugins.json."""
        if not self._discovered:
            self.discover()
        persisted = self.read_state()
        for plugin_id, record in list(self._plugins.items()):
            if record.state == "failed":
                continue
            if self._desired_enabled(plugin_id, record.origin, persisted):
                try:
                    await self.enable_plugin(plugin_id, persist=False)
                except Exception as err:  # noqa: BLE001
                    record.state = "failed"
                    record.error_code = "start_failed"
                    record.error = _sanitize_error(err)
                    log.warning("Plugin %s failed to start: %s", plugin_id, record.error)

    async def stop(self) -> None:
        """Stop all active plugins and cancel background consultation tasks."""
        tasks = list(self._background_tasks)
        self._background_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        for plugin_id, record in list(self._plugins.items()):
            if record.state == "enabled":
                self._unregister_adapter(plugin_id, record.manifest)
                await self._stop_adapter_best_effort(record.adapter)
                record.adapter = None
                record.state = "disabled"

    async def enable_plugin(self, plugin_id: str, *, persist: bool = True) -> PluginRecord:
        """Hot-enable a discovered plugin, updating capability registries without restart."""
        record = self._plugins.get(plugin_id)
        if record is None:
            raise KeyError(f"Unknown plugin: {plugin_id!r}")
        if record.state == "failed" or record.manifest is None or record.descriptor is None:
            raise PluginError(f"Cannot enable failed plugin {plugin_id!r}: {record.error_code or record.error}")
        if record.state == "enabled":
            return record

        config = self.get_plugin_config(plugin_id)
        host_ctx = _ScopedHostContext(self, plugin_id)
        try:
            adapter = record.descriptor.factory(config, host_ctx)
            verify_adapter_protocols(adapter, record.manifest.capabilities)
        except Exception as err:
            raise PluginError(f"Failed to instantiate plugin {plugin_id!r}: {_sanitize_error(err)}") from err

        start_fn = getattr(adapter, "start", None)
        if callable(start_fn):
            try:
                maybe_coro = start_fn(host_ctx)
                if inspect.isawaitable(maybe_coro):
                    await asyncio.wait_for(maybe_coro, timeout=self.start_timeout)
            except Exception as err:
                await self._stop_adapter_best_effort(adapter)
                if persist:
                    self._persist_plugin_state(plugin_id, enabled=False, origin=record.origin)
                raise PluginError(f"Plugin {plugin_id!r} start() failed: {_sanitize_error(err)}") from err

        record.adapter = adapter
        record.state = "enabled"
        record.error_code = ""
        record.error = ""
        record.enabled_at = datetime.now(UTC).isoformat()
        self._register_adapter(plugin_id, record.manifest, adapter)
        if persist:
            self._persist_plugin_state(
                plugin_id,
                enabled=True,
                origin=record.origin,
                enabled_at=record.enabled_at,
            )
        return record

    async def disable_plugin(self, plugin_id: str, *, force: bool = False) -> PluginRecord:
        """Hot-disable a plugin with fail-closed active-usage guard."""
        record = self._plugins.get(plugin_id)
        if record is None:
            raise KeyError(f"Unknown plugin: {plugin_id!r}")
        if record.state == "disabled":
            return record
        if record.state == "failed":
            return record

        conflicts = self.check_active_usage(plugin_id)
        if conflicts:
            if not force:
                raise PluginConflictError(
                    f"Cannot disable plugin {plugin_id!r} while referenced by active configuration or sessions",
                    conflicts=tuple(conflicts),
                )
            in_flight = [c for c in conflicts if c.get("kind") == "active_turn"]
            if in_flight:
                raise PluginConflictError(
                    f"Cannot force-disable plugin {plugin_id!r} while a turn is in flight",
                    conflicts=tuple(in_flight),
                )

        self._unregister_adapter(plugin_id, record.manifest)
        adapter = record.adapter
        record.adapter = None
        record.instances.clear()
        record.state = "disabled"
        await self._stop_adapter_best_effort(adapter)
        self._persist_plugin_state(plugin_id, enabled=False, origin=record.origin)
        return record

    def get_instance_adapter(self, plugin_id: str, instance_id: str) -> PluginAdapter:
        """Instantiate or return a Tier 2 adapter for a multi_instance plugin."""
        record = self._plugins.get(plugin_id)
        if record is None or record.state != "enabled" or record.manifest is None or record.descriptor is None:
            raise KeyError(f"Plugin {plugin_id!r} is not enabled")
        if not record.manifest.multi_instance:
            raise PluginError(f"Plugin {plugin_id!r} does not support multiple instances")
        if not ID.fullmatch(instance_id):
            raise ValueError(f"Invalid instance ID: {instance_id!r}")
        existing = record.instances.get(instance_id)
        if existing is not None:
            return existing
        config = self.get_plugin_config(plugin_id, instance_id=instance_id)
        host_ctx = _ScopedHostContext(self, plugin_id, instance_id=instance_id)
        adapter = record.descriptor.factory(config, host_ctx)
        verify_adapter_protocols(adapter, record.manifest.capabilities)
        record.instances[instance_id] = adapter
        return adapter

    def start_sync_bundled(self) -> None:
        """Synchronously discover and activate bundled plugins that do not require async start()."""
        if not self._discovered:
            self.discover()
        persisted = self.read_state()
        for plugin_id, record in list(self._plugins.items()):
            if record.state != "disabled" or record.manifest is None or record.descriptor is None:
                continue
            if not self._desired_enabled(plugin_id, record.origin, persisted):
                continue
            config = self.get_plugin_config(plugin_id)
            host_ctx = _ScopedHostContext(self, plugin_id)
            try:
                adapter = record.descriptor.factory(config, host_ctx)
                verify_adapter_protocols(adapter, record.manifest.capabilities)
            except Exception as err:  # noqa: BLE001
                record.state = "failed"
                record.error_code = "start_failed"
                record.error = _sanitize_error(err)
                continue
            if callable(getattr(adapter, "start", None)) and not getattr(adapter, "sync_start_ready", False):
                continue
            record.adapter = adapter
            record.state = "enabled"
            record.error_code = ""
            record.error = ""
            record.enabled_at = datetime.now(UTC).isoformat()
            self._register_adapter(plugin_id, record.manifest, adapter)

    def _register_adapter(self, plugin_id: str, manifest: PluginManifest, adapter: PluginAdapter) -> None:
        for cap in manifest.capabilities:
            if cap == "stt":
                self._stt[plugin_id] = adapter  # type: ignore[assignment]
            elif cap == "tts":
                self._tts[plugin_id] = adapter  # type: ignore[assignment]
            elif cap == "realtime":
                self._realtime[plugin_id] = adapter  # type: ignore[assignment]
            elif cap == "agent":
                self._agent[plugin_id] = adapter  # type: ignore[assignment]
            elif cap == "connector":
                self._connector[plugin_id] = adapter  # type: ignore[assignment]

    def _unregister_adapter(self, plugin_id: str, manifest: PluginManifest | None) -> None:
        caps = manifest.capabilities if manifest is not None else CAPABILITY_KINDS
        for cap in caps:
            if cap == "stt":
                self._stt.pop(plugin_id, None)
            elif cap == "tts":
                self._tts.pop(plugin_id, None)
            elif cap == "realtime":
                self._realtime.pop(plugin_id, None)
            elif cap == "agent":
                self._agent.pop(plugin_id, None)
            elif cap == "connector":
                self._connector.pop(plugin_id, None)

    async def _stop_adapter_best_effort(self, adapter: object) -> None:
        stop_fn = getattr(adapter, "stop", None)
        if callable(stop_fn):
            try:
                maybe_coro = stop_fn()
                if inspect.isawaitable(maybe_coro):
                    await asyncio.wait_for(maybe_coro, timeout=self.stop_timeout)
            except Exception as err:  # noqa: BLE001
                log.warning("Plugin stop() raised during teardown: %s", _sanitize_error(err))

    # --- Active-Usage Guard ---

    def owned_adapter_names(self, plugin_id: str) -> frozenset[str]:
        """Return all speech/realtime/agent/connector adapter names owned by a plugin."""
        record = self._plugins.get(plugin_id)
        names: set[str] = {plugin_id}
        adapter = record.adapter if record is not None else None
        declared = getattr(adapter, "supported_adapters", None)
        if isinstance(declared, Mapping):
            for values in declared.values():
                if isinstance(values, (set, frozenset, tuple, list)):
                    names.update(str(v) for v in values)
        for source in (adapter, getattr(record.descriptor, "factory", None) if record and record.descriptor else None):
            agent_types = getattr(source, "supported_agent_types", None)
            if isinstance(agent_types, (set, frozenset, tuple, list)):
                names.update(str(v) for v in agent_types)
        return frozenset(names)

    # --- Dynamic Agent & Connector Resolution ---

    def _adapter_supports_agent_type(self, plugin_id: str, obj: Any, agent_type: str) -> bool:
        if plugin_id == agent_type:
            return True
        declared = getattr(obj, "supported_agent_types", None)
        if isinstance(declared, (set, frozenset, tuple, list)):
            return agent_type in declared
        return False

    def resolve_agent_plugin(
        self, agent_type: str
    ) -> tuple[Literal["agent", "connector"], str, Agent | ConnectorAdapter] | None:
        """Resolve an active AgentAdapter or ConnectorAdapter owning agent_type."""
        for plugin_id, adapter in self._agent.items():
            if self._adapter_supports_agent_type(plugin_id, adapter, agent_type):
                return ("agent", plugin_id, adapter)
        for plugin_id, adapter in self._connector.items():
            if self._adapter_supports_agent_type(plugin_id, adapter, agent_type):
                return ("connector", plugin_id, adapter)
        return None

    def notify_announcement_delivered(self, device_id: str, text: str) -> None:
        """Notify the active Agent plugin for device_id that an announcement played."""
        from vauxr.agents import registry as agent_registry

        active = agent_registry.get_for_device(device_id)
        if active is None:
            return
        resolved = self.resolve_agent_plugin(active.type)
        if resolved is None:
            return
        cap_kind, plugin_id, adapter = resolved
        if cap_kind != "agent":
            return
        hook = getattr(adapter, "record_announcement", None)
        if not callable(hook):
            return
        try:
            hook(active.id, device_id, text)
        except Exception:  # noqa: BLE001 - optional plugin hook must not break delivery.
            log.warning("Agent plugin %s record_announcement failed", plugin_id)

    def _bundled_agent_connector_descriptors(self) -> list[PluginDescriptor]:
        descriptors: list[PluginDescriptor] = []
        for ep in iter_bundled_entry_points():
            try:
                loaded = ep.load()
                descriptor = loaded if isinstance(loaded, PluginDescriptor) else loaded() if callable(loaded) else None
                if (
                    isinstance(descriptor, PluginDescriptor)
                    and (descriptor.manifest.capabilities & {"agent", "connector"})
                ):
                    descriptors.append(descriptor)
            except Exception:  # noqa: BLE001
                continue
        return descriptors

    def known_agent_types(self) -> frozenset[str]:
        """Return all agent type identifiers declared by discovered agent/connector plugins."""
        types: set[str] = set()
        seen_ids: set[str] = set()
        for plugin_id, record in self._plugins.items():
            if record.manifest is None:
                continue
            if not (record.manifest.capabilities & {"agent", "connector"}):
                continue
            seen_ids.add(plugin_id)
            types.add(plugin_id)
            for source in (
                record.adapter,
                record.descriptor.factory if record.descriptor is not None else None,
            ):
                declared = getattr(source, "supported_agent_types", None)
                if isinstance(declared, (set, frozenset, tuple, list)):
                    types.update(str(v) for v in declared)
        for descriptor in self._bundled_agent_connector_descriptors():
            pid = descriptor.manifest.id
            if pid in seen_ids:
                continue
            types.add(pid)
            declared = getattr(descriptor.factory, "supported_agent_types", None)
            if isinstance(declared, (set, frozenset, tuple, list)):
                types.update(str(v) for v in declared)
        return frozenset(types)

    def agent_and_connector_adapters(self, *, include_disabled: bool = True) -> tuple[Any, ...]:
        """Return active (and optionally instantiated metadata) agent/connector adapters."""
        adapters: list[Any] = []
        for plugin_id, record in self._plugins.items():
            if record.manifest is None or not (record.manifest.capabilities & {"agent", "connector"}):
                continue
            if record.adapter is not None:
                adapters.append(record.adapter)
                continue
            if include_disabled and record.descriptor is not None and record.state != "failed":
                try:
                    config = self.get_plugin_config(plugin_id)
                    host_ctx = _ScopedHostContext(self, plugin_id)
                    adapters.append(record.descriptor.factory(config, host_ctx))
                except Exception:  # noqa: BLE001
                    continue
        return tuple(adapters)

    def agent_type_owner(self, agent_type: str, *, include_disabled: bool = True) -> Any | None:
        """Return the adapter owning agent_type (optionally inspecting disabled discovered plugins)."""
        resolved = self.resolve_agent_plugin(agent_type)
        if resolved is not None:
            return resolved[2]
        if not include_disabled:
            return None
        for plugin_id, record in self._plugins.items():
            if record.manifest is None or not (record.manifest.capabilities & {"agent", "connector"}):
                continue
            factory = record.descriptor.factory if record.descriptor is not None else None
            if self._adapter_supports_agent_type(plugin_id, factory, agent_type) and record.descriptor is not None:
                try:
                    config = self.get_plugin_config(plugin_id)
                    host_ctx = _ScopedHostContext(self, plugin_id)
                    return record.descriptor.factory(config, host_ctx)
                except Exception:  # noqa: BLE001
                    return None
        for descriptor in self._bundled_agent_connector_descriptors():
            pid = descriptor.manifest.id
            if self._adapter_supports_agent_type(pid, descriptor.factory, agent_type):
                try:
                    config = PluginInstanceConfig(
                        plugin_id=pid,
                        instance_id=None,
                        settings=MappingProxyType({}),
                        secrets=MappingProxyType({}),
                    )
                    host_ctx = _ScopedHostContext(self, pid)
                    return descriptor.factory(config, host_ctx)
                except Exception:  # noqa: BLE001
                    return None
        return None

    def check_active_usage(self, plugin_id: str, *, instance_id: str | None = None) -> list[dict[str, str]]:
        """Inspect speech/agent/authz config and live runtime hooks for active plugin references."""
        conflicts: list[dict[str, str]] = []
        owned_adapters = self.owned_adapter_names(plugin_id)
        target_ids = set(owned_adapters)
        if instance_id:
            target_ids.add(instance_id)

        # 1. Inspect data/speech.json
        speech_path = self.data_dir / "speech.json"
        if speech_path.exists():
            try:
                speech = read_json(speech_path)
            except Exception:  # noqa: BLE001
                speech = None
            if isinstance(speech, dict):
                providers = speech.get("providers", [])
                if isinstance(providers, list):
                    for row in providers:
                        if (
                            isinstance(row, dict)
                            and row.get("adapter") in owned_adapters
                            and isinstance(row.get("id"), str)
                            and row["id"]
                        ):
                            target_ids.add(row["id"])
                defaults = speech.get("defaults", {})
                if isinstance(defaults, dict):
                    for slot in ("stt_backend", "tts_backend", "realtime_backend"):
                        if defaults.get(slot) in target_ids:
                            conflicts.append({"kind": "speech_default", "slot": slot, "target": str(defaults[slot])})
                devices = speech.get("devices", {})
                if isinstance(devices, dict):
                    for device_id, settings in devices.items():
                        if isinstance(settings, dict):
                            for slot in ("stt_backend", "tts_backend", "realtime_backend"):
                                if settings.get(slot) in target_ids:
                                    conflicts.append(
                                        {"kind": "speech_device", "device_id": str(device_id), "slot": slot}
                                    )
                agents_cfg = speech.get("agents", {})
                if isinstance(agents_cfg, dict):
                    for agent_id, policy in agents_cfg.items():
                        selection = policy.get("selection") if isinstance(policy, dict) else None
                        if isinstance(selection, dict):
                            for slot in ("stt_backend", "tts_backend", "realtime_backend"):
                                if selection.get(slot) in target_ids:
                                    conflicts.append(
                                        {"kind": "speech_agent", "agent_id": str(agent_id), "slot": slot}
                                    )
                assignments = speech.get("assignments", {})
                if isinstance(assignments, dict):
                    for device_id, assigned_agent in assignments.items():
                        if assigned_agent in target_ids:
                            conflicts.append(
                                {"kind": "agent_assignment", "device_id": str(device_id), "agent_id": str(assigned_agent)}
                            )
                available = speech.get("available_agent_ids", {})
                if isinstance(available, dict):
                    for device_id, ids in available.items():
                        if isinstance(ids, list) and any(item in target_ids for item in ids):
                            conflicts.append({"kind": "available_agent", "device_id": str(device_id), "target": plugin_id})

        # 2. Inspect data/agents.json
        agents_path = self.data_dir / "agents.json"
        if agents_path.exists():
            try:
                agents_doc = read_json(agents_path)
            except Exception:  # noqa: BLE001
                agents_doc = None
            if isinstance(agents_doc, dict):
                if agents_doc.get("active_agent") in target_ids:
                    conflicts.append({"kind": "active_agent", "agent_id": str(agents_doc["active_agent"])})
                for row in agents_doc.get("agents", []):
                    if isinstance(row, dict) and (row.get("id") in target_ids or row.get("type") in target_ids):
                        conflicts.append({"kind": "registered_agent", "agent_id": str(row.get("id", ""))})

        # 3. Inspect registered connector bindings
        for binding in self._connector_bindings.values():
            if binding.connector_id in target_ids and binding.paired_valid:
                conflicts.append(
                    {
                        "kind": "paired_connector",
                        "integration_id": binding.integration_id,
                        "agent_id": binding.agent_id,
                    }
                )

        # 4. Inspect live usage checker callback if configured
        if self._usage_checker is not None:
            conflicts.extend(dict(item) for item in self._usage_checker(plugin_id, instance_id))

        return conflicts

    # --- Two-Tier Declarative Settings & SecretStore ---

    def get_plugin_config(self, plugin_id: str, *, instance_id: str | None = None) -> PluginInstanceConfig:
        """Resolve Tier 1 (and optional Tier 2) settings and secrets for a plugin."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            raise KeyError(f"Unknown or unvalidated plugin: {plugin_id!r}")
        if instance_id is None:
            non_secrets, secrets = self.settings_store.resolve_tier1(
                plugin_id, record.manifest.settings_fields
            )
        else:
            non_secrets, secrets = self.settings_store.resolve_tier2(
                plugin_id,
                instance_id,
                record.manifest.settings_fields,
                record.manifest.instance_settings_fields,
            )
        return PluginInstanceConfig(
            plugin_id=plugin_id,
            instance_id=instance_id,
            settings=MappingProxyType(non_secrets),
            secrets=MappingProxyType(secrets),
        )

    def plugin_settings_view(self, plugin_id: str) -> dict[str, Any]:
        """Return masked public Tier 1 settings view (secrets as booleans only)."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            raise KeyError(f"Unknown or unvalidated plugin: {plugin_id!r}")
        return self.settings_store.view_plugin_fields(
            plugin_id, record.manifest.name, record.manifest.settings_fields
        )

    def save_plugin_settings(self, plugin_id: str, body: object) -> dict[str, Any]:
        """Validate and persist Tier 1 plugin settings & mode-0600 secrets."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            raise KeyError(f"Unknown or unvalidated plugin: {plugin_id!r}")
        return self.settings_store.save_plugin_fields(
            plugin_id, record.manifest.name, record.manifest.settings_fields, body
        )

    def instance_settings_view(self, plugin_id: str, instance_id: str) -> dict[str, Any]:
        """Return masked public Tier 2 instance settings view (secrets as booleans only)."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            raise KeyError(f"Unknown or unvalidated plugin: {plugin_id!r}")
        return self.settings_store.view_instance_fields(
            plugin_id,
            instance_id,
            record.manifest.settings_fields,
            record.manifest.instance_settings_fields,
        )

    def save_instance_settings(self, plugin_id: str, instance_id: str, body: object) -> dict[str, Any]:
        """Validate and persist Tier 2 instance settings & mode-0600 secrets."""
        record = self._plugins.get(plugin_id)
        if record is None or record.manifest is None:
            raise KeyError(f"Unknown or unvalidated plugin: {plugin_id!r}")
        return self.settings_store.save_instance_fields(
            plugin_id,
            instance_id,
            record.manifest.settings_fields,
            record.manifest.instance_settings_fields,
            body,
        )

    def _plugin_secret_values(self, plugin_id: str, record: PluginRecord) -> list[str]:
        values: list[str] = []
        try:
            prefix = f"plugin:{plugin_id}:"
            for key, val in self.settings_store.secrets.read().items():
                if key.startswith(prefix) and isinstance(val, str) and val:
                    values.append(val)
        except Exception:  # noqa: BLE001
            pass
        if record.manifest is not None:
            import os

            for field in (*record.manifest.settings_fields, *record.manifest.instance_settings_fields):
                if field.type == "secret" and field.env_var:
                    env_val = os.environ.get(field.env_var, "").strip()
                    if env_val:
                        values.append(env_val)
        return values

    async def test_plugin(self, plugin_id: str, *, timeout: float = 10.0) -> ReadinessStatus:
        """Run a bounded readiness/health check on an enabled plugin adapter."""
        record = self._plugins.get(plugin_id)
        if record is None:
            raise KeyError(f"Unknown plugin: {plugin_id!r}")
        if record.state != "enabled" or record.adapter is None:
            raise PluginError("Plugin must be enabled to test its connection.")

        secret_values = self._plugin_secret_values(plugin_id, record)
        adapter = record.adapter
        readiness_fn = getattr(adapter, "readiness", None)
        health_fn = getattr(adapter, "health", None)

        def _map_connector_state(raw_state: object) -> Literal["ready", "unconfigured", "unavailable"]:
            if raw_state == "connected" or raw_state == "ready":
                return "ready"
            if raw_state == "unconfigured":
                return "unconfigured"
            return "unavailable"

        try:
            if callable(readiness_fn):
                result = await asyncio.wait_for(readiness_fn(), timeout=timeout)
                raw_state = getattr(result, "state", None)
                state: Literal["ready", "unconfigured", "unavailable"] = (
                    raw_state if raw_state in {"ready", "unconfigured", "unavailable"} else "unavailable"
                )
                detail = _sanitize_readiness_detail(getattr(result, "detail", ""), secret_values)
                return ReadinessStatus(state=state, detail=detail)

            if callable(health_fn):
                sig = inspect.signature(health_fn)
                required_params = [
                    p
                    for p in sig.parameters.values()
                    if p.default is inspect.Parameter.empty
                    and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                ]
                if not required_params:
                    result = await asyncio.wait_for(health_fn(), timeout=timeout)
                    state = _map_connector_state(getattr(result, "state", None))
                    detail = _sanitize_readiness_detail(getattr(result, "detail", ""), secret_values)
                    return ReadinessStatus(state=state, detail=detail)

                integration_ids = [
                    b.integration_id
                    for b in self._connector_bindings.values()
                    if b.connector_id == plugin_id and b.paired_valid
                ]
                if not integration_ids:
                    default_ids_fn = getattr(adapter, "default_integration_ids", None)
                    if callable(default_ids_fn):
                        raw_ids = default_ids_fn()
                        if isinstance(raw_ids, (list, tuple)):
                            integration_ids = [
                                iid for iid in raw_ids if isinstance(iid, str) and iid
                            ]
                if not integration_ids:
                    return ReadinessStatus(
                        state="unconfigured",
                        detail="No paired integrations configured.",
                    )
                best: ReadinessStatus | None = None
                for iid in integration_ids:
                    result = await asyncio.wait_for(health_fn(iid), timeout=timeout)
                    mapped = ReadinessStatus(
                        state=_map_connector_state(getattr(result, "state", None)),
                        detail=_sanitize_readiness_detail(getattr(result, "detail", ""), secret_values),
                    )
                    if mapped.state == "ready":
                        return mapped
                    if best is None or (best.state == "unconfigured" and mapped.state == "unavailable"):
                        best = mapped
                return best or ReadinessStatus(state="unconfigured", detail="No paired integrations configured.")

            return ReadinessStatus(state="ready", detail="Plugin is enabled.")
        except TimeoutError:
            return ReadinessStatus(state="unavailable", detail="Connection test timed out.")
        except Exception:  # noqa: BLE001
            return ReadinessStatus(state="unavailable", detail="Connection test failed.")

    # --- HostContext Runtime Implementations ---

    def _device_allows_agent(self, device_id: str, target_agent_id: str) -> bool:
        speech_path = self.data_dir / "speech.json"
        if not speech_path.exists():
            return True
        try:
            speech = read_json(speech_path)
        except Exception:  # noqa: BLE001
            return True
        if not isinstance(speech, dict):
            return True
        available = speech.get("available_agent_ids")
        if isinstance(available, dict) and device_id in available:
            allowed = available[device_id]
            if isinstance(allowed, list):
                return target_agent_id in allowed
        return True

    def _track_background(self, work: Coroutine[object, object, None]) -> None:
        task = asyncio.create_task(work)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _open_backend_conversation(
        self, caller_plugin_id: str, turn: TurnContext, target_id: str,
    ) -> BackendConversationTurn | None:
        from vauxr.agents import registry

        target = registry.get_by_id(target_id)
        if target is None or not target.integration:
            return None
        resolved = self.resolve_agent_plugin(target.type)
        factory = getattr(resolved[2], "open_backend_conversation", None) if resolved is not None else None
        if not callable(factory):
            return None

        device_id, source_id = turn.device_id, turn.agent_id
        target_type = target.type

        def is_current() -> bool:
            source = registry.get_for_device(device_id)
            current_target = registry.get_by_id(target_id)
            if source is None or source.id != source_id:
                return False
            source_resolved = self.resolve_agent_plugin(source.type)
            if source_resolved is None or source_resolved[1] != caller_plugin_id:
                return False
            try:
                settings = self.get_plugin_config(caller_plugin_id, instance_id=source_id).settings
            except (KeyError, ValueError, OSError):
                return False
            if "target_agent" in settings:
                selected_target = settings.get("target_agent")
                if not isinstance(selected_target, str) or selected_target.strip() != target_id:
                    return False
            return (
                current_target is not None
                and current_target.integration
                and current_target.type == target_type
                and self._device_allows_agent(device_id, source.id)
                and self._device_allows_agent(device_id, target_id)
            )

        if not is_current() or not turn.is_current():
            return None
        backend = factory(target_id, turn.device_id, is_current, turn.human)
        key = (target_id, turn.device_id)
        if len(self._conversation_slots) >= 128:
            raise ValueError("Backend conversation capacity reached")
        settled = asyncio.get_running_loop().create_future()
        previous = self._conversation_tails.get(key)
        self._conversation_tails[key] = settled
        self._conversation_slots.add(settled)

        def clear(done: asyncio.Future[bool]) -> None:
            self._conversation_slots.discard(done)
            if self._conversation_tails.get(key) is done:
                self._conversation_tails.pop(key, None)

        settled.add_done_callback(clear)
        return BackendConversationTurn(backend, turn.text, is_current, previous, settled)

    async def _consult_agent(
        self,
        *,
        caller_id: str,
        caller_plugin_id: str,
        target_agent_id: str,
        prompt: str,
        device_id: str,
        human: HumanContext | None,
        background: bool,
        timeout: float,
        on_delivered: Callable[[ConsultResult], None] | None = None,
        conversation: BackendConversationScope | None = None,
    ) -> ConsultResult:
        chain = _consult_chain.get()
        root = _consult_root.get()
        effective_root = root if root is not None else caller_id
        if target_agent_id in chain or target_agent_id == effective_root:
            path = " -> ".join((effective_root, *chain, target_agent_id))
            raise ConsultCycleError(f"Consultation cycle detected: {path}")
        if len(chain) >= self.max_consult_depth:
            raise ConsultDepthError(f"Maximum consultation depth ({self.max_consult_depth}) exceeded")
        if not self._device_allows_agent(device_id, target_agent_id):
            raise ValueError(f"Agent {target_agent_id!r} is not permitted for device {device_id!r}")

        from vauxr.agents import registry as agent_registry

        # Enrolled IDs are registry identities, not plugin IDs. Resolve the
        # owning connector against current enrollment rather than caching it.
        registered = agent_registry.get_by_id(target_agent_id)
        agent_adapter = self._agent.get(target_agent_id)
        target_plugin_id = target_agent_id
        connector_adapter: ConnectorAdapter | None = None
        integration_id: str | None = None
        consult_current: Callable[[], bool] | None = None
        if registered is not None and registered.integration:
            resolved = self.resolve_agent_plugin(registered.type)
            if resolved is None or resolved[0] != "connector":
                raise ValueError("Enrolled agent connector is unavailable")
            connector_adapter = cast(ConnectorAdapter, resolved[2])
            integration_id = registered.id
            agent_adapter = None
            source = agent_registry.get_for_device(device_id)

            def is_paired_route_current() -> bool:
                selected = agent_registry.get_for_device(device_id)
                target = agent_registry.get_by_id(target_agent_id)
                return (
                    source is not None
                    and selected is not None
                    and selected.id == source.id
                    and self._device_allows_agent(device_id, source.id)
                    and self._device_allows_agent(device_id, target_agent_id)
                    and target is not None
                    and target.integration
                    and target.type == registered.type
                )

            consult_current = is_paired_route_current
            if not consult_current():
                raise ValueError("Device has no authorized consultation route")
        elif agent_adapter is None:
            binding = self._connector_bindings.get(target_agent_id)
            if binding is not None:
                connector_adapter = self._connector.get(binding.connector_id)
                if connector_adapter is None:
                    raise ValueError(f"Connector plugin {binding.connector_id!r} is not enabled")
                if connector_adapter.auth_mode == "paired_ws" and not binding.paired_valid:
                    raise ValueError(f"Connector integration {binding.integration_id!r} is not paired or revoked")
                integration_id = binding.integration_id
            else:
                resolved = self.resolve_agent_plugin(registered.type) if registered is not None else None
                if resolved is not None and resolved[0] == "agent":
                    _, target_plugin_id, resolved_adapter = resolved
                    agent_adapter = cast(Agent, resolved_adapter)
                elif target_agent_id in self._connector:
                    connector_adapter = self._connector[target_agent_id]
                    if connector_adapter.auth_mode == "paired_ws":
                        raise ValueError(f"Paired connector {target_agent_id!r} requires a valid integration binding")
                    integration_id = target_agent_id
                else:
                    raise ValueError(f"Target agent {target_agent_id!r} is unavailable")

        conversation_turn = conversation if isinstance(conversation, BackendConversationTurn) else None
        if conversation is not None and conversation_turn is None:
            raise ValueError("Invalid backend conversation handle")
        if conversation_turn is not None:
            if (not background or conversation_turn.delegated
                    or conversation_turn.backend.agent_id != target_agent_id
                    or conversation_turn.backend.device_id != device_id or not conversation_turn.is_current()):
                raise ValueError("Backend conversation route is unavailable")
            consult_current = conversation_turn.is_current

        if connector_adapter is not None:
            target_plugin_id = connector_adapter.connector_id
        turn_ctx = TurnContext(
            agent_id=target_agent_id,
            device_id=device_id,
            session_key=f"consult:{device_id}:{target_agent_id}",
            text=prompt,
            human=human,
            origin="consult",
            is_current=consult_current or (lambda: True),
            capabilities=self.create_turn_capabilities(
                target_plugin_id,
                agent_id=target_agent_id,
                device_id=device_id,
            ),
        )

        async def run_turn() -> ConsultResult:
            next_chain = (*chain, target_agent_id)
            chain_token = _consult_chain.set(next_chain)
            root_token = _consult_root.set(effective_root)
            try:
                if conversation_turn is not None:
                    result = await conversation_turn.run(timeout)
                    return ConsultResult(text=str(result.get("text", "")), yielded=result.get("yielded") is True)
                stream = (
                    agent_adapter.answer(turn_ctx)
                    if agent_adapter is not None
                    else connector_adapter.answer(integration_id, turn_ctx)  # type: ignore[union-attr,arg-type]
                )
                parts: list[str] = []
                yielded = False
                follow_up = False
                async with asyncio.timeout(timeout):
                    async with aclosing(stream) as deltas:
                        async for delta in deltas:
                            if delta.text:
                                parts.append(delta.text)
                            if delta.yielded:
                                yielded = True
                            if delta.follow_up is not None:
                                follow_up = delta.follow_up
                return ConsultResult(text="".join(parts), yielded=yielded, follow_up=follow_up)
            finally:
                _consult_chain.reset(chain_token)
                _consult_root.reset(root_token)

        if background:
            origin = get_reply_origin() if not chain else None
            source = agent_registry.get_for_device(device_id) if origin is not None else None
            source_id = source.id if source is not None else None

            async def _bg() -> None:
                try:
                    outcome = await run_turn()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.warning("Background consultation outcome: failed")
                    outcome = ConsultResult(text="I couldn't complete that request with the backing agent.")
                try:
                    if consult_current is not None and not consult_current():
                        log.info("Background consultation outcome: route_changed")
                        return
                    text = _FOLLOW_UP_TAG.sub("", outcome.text).strip()
                    if not text:
                        return
                    if len(text) > ANNOUNCEMENT_TEXT_LIMIT:
                        log.info("Background consultation delivery: text_out_of_bounds")
                        return

                    def route_valid() -> bool:
                        if consult_current is not None and not consult_current():
                            return False
                        if origin is None:
                            return True
                        selected = agent_registry.get_for_device(device_id)
                        return (
                            selected is not None and selected.id == source_id
                            and self._device_allows_agent(device_id, selected.id)
                            and self._device_allows_agent(device_id, target_agent_id)
                        )

                    def fallback_valid() -> bool:
                        return route_valid() and (origin is None or origin.can_fallback())

                    if origin is not None:
                        delivery = await origin.speak(
                            text, outcome.follow_up or bool(_FOLLOW_UP_TAG.search(outcome.text)), route_valid,
                        )
                        log.info("Background consultation native speech: %s", delivery)
                        if delivery != "closed":
                            if delivery in ("sent", "output_drained") and on_delivered is not None:
                                on_delivered(outcome)
                            return

                    async def announced(status: str, reason: str) -> None:
                        log.info("Background consultation announcement outcome: %s (%s)", status, reason)
                        if status == "sent" and on_delivered is not None:
                            on_delivered(outcome)

                    announcement = await self._announce(
                        plugin_id=caller_plugin_id,
                        device_id=device_id,
                        text_message=outcome.text,
                        follow_up=outcome.follow_up,
                        idempotency_key=None,
                        is_current=fallback_valid,
                        on_done=announced if on_delivered is not None else None,
                    )
                    log.info("Background consultation delivery: %s", announcement.status)
                    # A queue receipt is not evidence that speech was played.
                    if on_delivered is not None and announcement.status == "played":
                        on_delivered(outcome)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.warning("Background consultation delivery: failed")

            if conversation_turn is not None:
                conversation_turn.delegated = True
            self._track_background(_bg())
            return ConsultResult(text="", yielded=True)

        return await run_turn()

    async def _announce(
        self,
        *,
        plugin_id: str,
        device_id: str,
        text_message: str,
        follow_up: bool,
        idempotency_key: str | None,
        is_current: Callable[[], bool] | None = None,
        on_done: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> AnnounceResult:
        if is_current is not None and not is_current():
            return AnnounceResult(status="rejected", reason="route_changed")
        if not isinstance(text_message, str):
            return AnnounceResult(status="rejected", reason="invalid_text")
        had_tag = bool(_FOLLOW_UP_TAG.search(text_message))
        cleaned = _FOLLOW_UP_TAG.sub("", text_message).strip()
        if not cleaned or len(cleaned) > ANNOUNCEMENT_TEXT_LIMIT:
            return AnnounceResult(status="rejected", reason="text_out_of_bounds")
        resolved_follow_up = follow_up or had_tag

        if idempotency_key is not None:
            cache_key = (plugin_id, device_id, idempotency_key)
            if cache_key in self._idempotency_keys:
                return AnnounceResult(status="duplicate", reason="idempotency_key")
            self._idempotency_keys[cache_key] = None
            while len(self._idempotency_keys) > _IDEMPOTENCY_CACHE_LIMIT:
                self._idempotency_keys.popitem(last=False)

        if self._announce_dispatcher is not None:
            return await self._announce_dispatcher(
                device_id, cleaned, resolved_follow_up, idempotency_key
            )

        import vauxr.devices.registry as device_registry
        from vauxr import announcements

        device = device_registry.get(device_id)
        if device is None:
            return AnnounceResult(status="offline", reason="device_not_connected")
        outcome = await announcements.submit_announcement(
            device, cleaned, is_current=is_current, **({"on_done": on_done} if on_done is not None else {}),
        )
        status_map = {
            announcements.AnnouncementResult.SENT: "played",
            announcements.AnnouncementResult.QUEUED: "queued",
            announcements.AnnouncementResult.FULL: "full",
            announcements.AnnouncementResult.OFFLINE: "offline",
            announcements.AnnouncementResult.UNAVAILABLE: "rejected",
        }
        return AnnounceResult(status=status_map[outcome])

    def _resolve_model_profile(
        self,
        *,
        plugin_id: str,
        instance_id: str | None,
        profile_id: str,
    ) -> ResolvedModelProfile:
        record = self._plugins.get(plugin_id)
        if record is None or record.state != "enabled" or record.adapter is None:
            raise ValueError(f"Plugin {plugin_id!r} is not active")
        adapter = record.instances.get(instance_id) if instance_id else record.adapter
        if adapter is None or not isinstance(adapter, Agent):
            raise ValueError(f"Plugin {plugin_id!r} is not authorized to resolve model profiles")
        allowed_providers = adapter.capabilities.compatible_model_providers
        if not allowed_providers:
            raise ValueError(f"Plugin {plugin_id!r} does not declare compatible_model_providers")

        from vauxr.settings.providers import parse_profile_ref

        base_id, _ref_model = parse_profile_ref(profile_id)
        store = ProviderStore(self.data_dir)
        profile = next((p for p in store.read()["profiles"] if p["id"] == base_id), None)
        if profile is None:
            raise ValueError("Provider profile unavailable")
        specs = provider_specs(include_disabled=True)
        if not provider_matches_compatible(profile["provider"], allowed_providers, specs=specs):
            raise ValueError(
                f"Provider {profile['provider']!r} is not in compatible_model_providers for {plugin_id!r}"
            )
        resolved = resolve_profile(profile_id, directory=self.data_dir)
        spec = specs.get(resolved["provider"])
        return ResolvedModelProfile(
            id=profile["id"],
            name=profile["name"],
            provider=resolved["provider"],
            endpoint=resolved["endpoint"],
            model=resolved["model"],
            api_key=resolved["api_key"],
            protocol=spec.protocol if spec is not None else "",
        )


_active_host: PluginHost | None = None
_default_host: PluginHost | None = None
_default_host_dir: Path | None = None


def get_active_host() -> PluginHost | None:
    """Return the explicitly attached runtime PluginHost, if any."""
    return _active_host


def set_active_host(host: PluginHost | None) -> None:
    """Attach or clear the active runtime PluginHost."""
    global _active_host
    _active_host = host


def get_default_host() -> PluginHost:
    """Return the active PluginHost for the current data_dir, or a bundled default host."""
    global _default_host, _default_host_dir
    target_dir = default_data_dir().resolve()
    if _active_host is not None and _active_host.data_dir.resolve() == target_dir:
        return _active_host
    if _default_host is None or _default_host_dir != target_dir:
        host = PluginHost(data_dir=target_dir)
        host.start_sync_bundled()
        _default_host = host
        _default_host_dir = target_dir
    return _default_host


__all__ = [
    "ConnectorBinding",
    "DEFAULT_START_TIMEOUT",
    "DEFAULT_STOP_TIMEOUT",
    "ENTRY_POINT_GROUP",
    "PluginHost",
    "PluginOrigin",
    "PluginRecord",
    "PluginState",
    "TurnTransports",
    "bind_turn_transports",
    "current_vauxr_version",
    "get_active_host",
    "get_default_host",
    "get_turn_transports",
    "iter_bundled_entry_points",
    "set_active_host",
    "validate_manifest",
    "verify_adapter_protocols",
]
