# Agent Plugins & Permission-Scoped Host Capabilities

> **Contract:** Permanent specification for Vauxr `AgentAdapter` plugins and permission-scoped host capabilities. Extends the [Vauxr Plugin SDK](plugin-sdk.md) (`src/vauxr/plugins/sdk.py`) and `PluginHost` (`src/vauxr/plugins/host.py`).

---

## 1. Core Model: 1 Plugin = 1 Agent

Vauxr models conversational agents as **concrete `AgentAdapter` plugins** registered under the standard `vauxr.plugins` entry-point group — never as generic framework wrappers.

- **No generic `langchain` framework plugin:** Framework choice is an internal implementation detail of each agent, not a Vauxr plugin type. Core routing (`src/vauxr/pipeline.py`, `src/vauxr/chat.py`, `src/vauxr/realtime/llm.py`, and `host.consult_agent()`) interacts exclusively with the `AgentAdapter` protocol in `src/vauxr/plugins/sdk.py`.
- **Vauxr Support as the first bundled `AgentAdapter` plugin:** **Vauxr Support** (migrating from `src/vauxr/plugins/agents/support.py` into a dedicated bundled plugin package under `src/vauxr/plugins/agents/vauxr_support/`) is Vauxr's first bundled `AgentAdapter` plugin. It uses LangChain (`langchain-core`) internally as a reference implementation for agent builders.
- **Third-party agents bring their own package and framework:** External authors keep source code in their own repository or wheel, declare whatever runtime dependencies they want in `pyproject.toml` (LangChain, PydanticAI, CrewAI, plain `aiohttp`, etc.), and register an entry point under `[project.entry-points."vauxr.plugins"]`. Because plugins install into Vauxr's shared Python environment, shared libraries (such as `langchain-core` or `pydantic`) remain a single installed copy.
- **Ollama and configured LLM providers stay first-class in core:** Model profiles live in `ProviderStore` (`src/vauxr/settings/providers.py`, persisted in `data/provider-settings.json` with secrets in mode-`0600` `SecretStore`). Agents declare `AgentCapabilities.compatible_model_providers` (for example `("openai", "ollama")`) and resolve credentials at runtime through `host.resolve_model_profile(profile_id)` — never by reading `data/settings-secrets.json` or bypassing `ProviderStore`.

![Vauxr Agent Plugins & Permission-Scoped Host Capabilities Architecture](images/agent-plugins-architecture.svg)

---

## 2. Typed, Permission-Scoped Host Capabilities

Vauxr enforces a strict separation of responsibility between the gateway and agent plugins:

| Responsibility | Owner |
| --- | --- |
| Capability definitions, end-user permission grants, allowlists, secrets, transport routing, and execution | **Vauxr Core** (`PluginHost`, `src/vauxr/server.py`, `src/vauxr/web/webhooks.py`) |
| LLM tool names, tool descriptions, system prompts, argument extraction, and deciding when to call a tool | **Agent Plugin** (`AgentAdapter`) |

### 2.1 Declaring Capability Requests on `PluginManifest`

Plugins declare every host capability they want to request statically on `PluginManifest.requested_capabilities` in `src/vauxr/plugins/sdk.py`. `PluginHost` validates requests fail-closed at discovery time inside `validate_manifest()` (`src/vauxr/plugins/host.py`).

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from vauxr.plugins.sdk import CapabilityKind
from vauxr.plugins.settings import SettingField

CapabilityId = Literal["ui.navigate", "webhooks.invoke"]
CapabilityScopeKind = Literal["boolean", "webhook_allowlist"]

CAPABILITY_IDS: frozenset[CapabilityId] = frozenset(
    {"ui.navigate", "webhooks.invoke"}
)


@dataclass(frozen=True)
class CapabilityRequest:
    """Static host-capability request declared in PluginManifest."""

    id: CapabilityId
    reason: str
    scope_kind: CapabilityScopeKind = "boolean"


@dataclass(frozen=True)
class PluginManifest:
    """Extended PluginManifest contract in src/vauxr/plugins/sdk.py."""

    id: str
    name: str
    version: str
    capabilities: frozenset[CapabilityKind]
    min_vauxr_version: str
    multi_instance: bool = False
    description: str = ""
    homepage: str = ""
    settings_fields: tuple[SettingField, ...] = ()
    instance_settings_fields: tuple[SettingField, ...] = ()
    requested_capabilities: tuple[CapabilityRequest, ...] = ()
```

Validation rules in `validate_manifest()`:
- Every `request.id` must be a member of `CAPABILITY_IDS` with no duplicate IDs per manifest.
- `request.reason` must be a non-empty bounded plain-text string (`1..240` chars, no ASCII control characters) shown directly to the owner in the web portal.
- `request.scope_kind` must match the capability's canonical scope (`"boolean"` for `ui.navigate`, `"webhook_allowlist"` for `webhooks.invoke`).
- A plugin that does not request a capability receives a fail-closed handle whose calls always return `status="denied"`.

### 2.2 Per-Turn Scoped Handles on `TurnContext`

For every `AgentAdapter.answer(turn_ctx)` invocation, `PluginHost` binds a fresh, turn-scoped `TurnCapabilities` object onto `turn_ctx.capabilities` tied to `(plugin_id, instance_id, turn_ctx.agent_id, turn_ctx.device_id)`.

```python
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from vauxr.plugins.sdk import HumanContext

UIView = Literal["home", "devices", "agents", "plugins", "webhooks", "settings"]
UI_VIEWS: frozenset[UIView] = frozenset(
    {"home", "devices", "agents", "plugins", "webhooks", "settings"}
)

UINavigateStatus = Literal["navigated", "denied", "unavailable"]
WebhookStatus = Literal["delivered", "denied", "not_found", "failed"]


@dataclass(frozen=True)
class UINavigateResult:
    """Bounded outcome of turn.capabilities.ui.navigate()."""

    status: UINavigateStatus
    view: UIView
    detail: str = ""


@dataclass(frozen=True)
class WebhookSummary:
    """Least-privilege webhook metadata exposed to an agent plugin.

    Never contains url, authorization header, or JSON payload secrets from
    src/vauxr/web/webhooks.py.
    """

    id: str
    name: str
    description: str = ""


@dataclass(frozen=True)
class WebhookResult:
    """Bounded execution outcome of turn.capabilities.webhooks.invoke().

    Mirrors the delivery contract of src/vauxr/web/webhooks.py:execute_named().
    """

    status: WebhookStatus
    action_id: str
    http_status: int | None = None
    external_state_verified: bool = False
    detail: str = ""


@runtime_checkable
class UICapability(Protocol):
    """Strict, device-scoped web-client navigation capability."""

    async def navigate(self, view: UIView) -> UINavigateResult: ...


@runtime_checkable
class WebhooksCapability(Protocol):
    """Allowlist-gated named webhook discovery and execution capability."""

    async def list(self) -> tuple[WebhookSummary, ...]: ...

    async def invoke(self, action_id: str) -> WebhookResult: ...


@runtime_checkable
class TurnCapabilities(Protocol):
    """Per-turn permission-scoped host capabilities exposed on TurnContext."""

    @property
    def ui(self) -> UICapability: ...

    @property
    def webhooks(self) -> WebhooksCapability: ...


def _always_current() -> bool:
    return True


@dataclass(frozen=True)
class TurnContext:
    """Extended TurnContext contract in src/vauxr/plugins/sdk.py."""

    agent_id: str
    device_id: str
    session_key: str
    text: str
    human: HumanContext | None = None
    device_display_name: str | None = None
    origin: Literal["voice", "chat", "consult"] = "voice"
    abort_event: asyncio.Event | None = None
    is_current: Callable[[], bool] = _always_current
    capabilities: TurnCapabilities | None = None
```

### 2.3 `turn.capabilities.ui.navigate(view: UIView)`

- **Strict typed allowlist:** Only the six core portal views (`"home"`, `"devices"`, `"agents"`, `"plugins"`, `"webhooks"`, `"settings"`) are accepted. Any unrecognized string fails closed before touching the transport.
- **Originating device only:** Routed exclusively over the Device WebSocket (`/device` in `src/vauxr/server.py`) to the `web-client` session attached to `turn.device_id`.
- **Headless safety:** If `turn.device_id` is a headless physical speaker (or no `web-client` is currently attached to `turn.device_id`), `navigate()` immediately returns `UINavigateResult(status="unavailable", view=view)`. Core **never** guesses or redirects another browser tab or another device.
- **Zero arbitrary execution:** The wire frame carries only `{"type": "ui.navigate", "view": "<UIView>"}` — never arbitrary URLs, query strings, JavaScript, or DOM selectors.
- **Strict privilege isolation:** Granting `ui.navigate` **never** grants `webhooks.invoke` or any write/configuration authority.

![Vauxr Support UI Navigation Turn Sequence](images/agent-ui-navigate-sequence.svg)

### 2.4 `turn.capabilities.webhooks.list()` & `invoke(action_id: str)`

- **Minimal metadata surface:** `list()` inspects the plugin's active webhook allowlist and returns `tuple[WebhookSummary, ...]` containing only `(id, name, description)` for allowlisted entries that still exist in `src/vauxr/web/webhooks.py`. Raw webhook URLs, `Authorization` headers, JSON bodies, and secrets never leave core.
- **Per-call grant recheck:** `invoke(action_id)` re-evaluates the plugin's live permission grant on every call so revoking a webhook in Settings takes effect immediately — even during an active session. Ungranted IDs return `WebhookResult(status="denied", action_id=action_id)`.
- **Unified execution path:** Authorized calls execute through `webhooks.execute_named(action_id, turn.device_id)` in `src/vauxr/web/webhooks.py` — the exact same server-side execution path used by physical device button gestures (`trust_env=False`, `allow_redirects=False`, bounded 5-second timeout, no upstream response body returned, and `external_state_verified=False`).

### 2.5 Example: Binding Capabilities as Agent Tools

The agent plugin owns its tool schema and prompting while delegating authority and execution to `turn.capabilities`:

```python
from __future__ import annotations

from typing import get_args

from vauxr.plugins.sdk import TurnContext

UI_VIEW_VALUES = ("home", "devices", "agents", "plugins", "webhooks", "settings")


async def run_open_page_tool(turn: TurnContext, view: str) -> str:
    """Tool implementation owned by an AgentAdapter (e.g. Vauxr Support)."""
    if view not in UI_VIEW_VALUES:
        return f"Unsupported view {view!r}; choose one of {', '.join(UI_VIEW_VALUES)}."
    if turn.capabilities is None:
        return "Navigation is unavailable for this turn."
    result = await turn.capabilities.ui.navigate(view)  # type: ignore[arg-type]
    if result.status == "navigated":
        return f"Opened the {result.view} page in the web app."
    if result.status == "unavailable":
        return "No web app is attached to this device; describe the steps instead."
    return "Page navigation is disabled for this agent in Settings."
```

---

## 3. Dual-Audience UX: End-Users & Builders

### 3.1 End-User Permission Controls (Web Portal)

From `PluginManifest.requested_capabilities`, the Plugins / Settings UI automatically renders plain-English controls on each agent's card — no JSON editing or raw capability IDs required:

| Capability ID | Rendered Control | Plain-English Label | Default (Bundled `vauxr-support`) | Default (All Other Plugins) |
| --- | --- | --- | --- | --- |
| `ui.navigate` | Boolean toggle | *Allow opening pages in the web app* (with `request.reason` helper text) | **Enabled** (safe read-only opt-in default) | **Disabled** (deny-by-default) |
| `webhooks.invoke` | Multi-select checklist of named webhooks from `data/webhooks.json` | *Allowed webhooks* (showing webhook names only) | **Empty allowlist** (deny-by-default) | **Empty allowlist** (deny-by-default) |

- **Deny-by-default for side effects:** `webhooks.invoke` is always deny-by-default with an empty allowlist for both bundled and third-party agents.
- **Persistence:** Grants are stored atomically in `data/plugins.json` under each plugin/instance record (`capabilities: {"ui.navigate": true, "webhooks.invoke": ["wh_..."]}`) using `update_json()` in `src/vauxr/config_files.py`. No secrets are stored in `data/plugins.json`.
- **Immediate effect:** Updating a toggle or webhook checklist via `src/vauxr/plugins/http.py` takes effect on the next capability call with no gateway restart.

### 3.2 Builder Experience

1. Declare `requested_capabilities` in `PluginManifest` alongside `AgentCapabilities(compatible_model_providers=...)` and declarative `SettingField` entries.
2. Resolve the configured LLM profile via `host.resolve_model_profile(profile_id)` (works identically for Ollama, OpenAI, and any other configured `ProviderStore` backend).
3. Wrap `turn.capabilities.ui` and `turn.capabilities.webhooks` inside whatever tool abstraction the agent's framework uses, handling `denied` and `unavailable` responses cleanly in spoken replies.

---

## 4. Reference Consumer (`Vauxr Support`) & 3-PR Rollout Plan

**Vauxr Support** is the reference consumer of this contract: a bundled LangChain-backed `AgentAdapter` plugin that uses `host.resolve_model_profile()` for LLM access and `turn.capabilities.ui.navigate()` to guide users directly to configuration views (for example opening `webhooks` when asked *"Take me to where I add a webhook"*).

### PR 1 — SDK & Host Capabilities Foundation
- Extend `src/vauxr/plugins/sdk.py` with `CapabilityRequest`, `PluginManifest.requested_capabilities`, `TurnCapabilities`, `UICapability`, `WebhooksCapability`, `UINavigateResult`, `WebhookSummary`, `WebhookResult`, and `TurnContext.capabilities`.
- Implement manifest validation, `data/plugins.json` grant storage, and per-turn scoped capability gates in `src/vauxr/plugins/host.py` and `src/vauxr/plugins/http.py`.
- Auto-generate plain-English capability controls on agent cards in `web-client/`.
- Add the `ui.navigate` Device WS frame dispatch in `src/vauxr/server.py` and typed view router handler in `web-client/src/App.tsx`.

### PR 2 — Migrate Vauxr Support to a Bundled `AgentAdapter` Plugin
- Implement `Vauxr Support` as a bundled LangChain-backed `AgentAdapter` plugin (`src/vauxr/plugins/agents/vauxr_support/`) registered in `pyproject.toml` under `[project.entry-points."vauxr.plugins"]`.
- Wire `host.resolve_model_profile()` and `turn.capabilities.ui.navigate()` into Vauxr Support's LangChain tool set.
- Remove legacy `active.type == "langchain"` / `agent.type == "langchain"` special-casing across `src/vauxr/agents/server.py`, `src/vauxr/chat.py`, `src/vauxr/speech/store.py`, `src/vauxr/agents/integration_metadata.py`, and `src/vauxr/agents/langchain.py`.

### PR 3 — External Agent Wheel Packaging & Developer Guide
- Provide a standalone external `AgentAdapter` wheel template (`pyproject.toml` entry point, minimal adapter, and unit tests with fake `TurnCapabilities`).
- Update [Create a custom agent](how-to-create-custom-agent.md) with editable-install (`pip install -e .` / `uv pip install -e .`) workflow, capability declaration, and `host.resolve_model_profile()` usage.

---

## 5. Open Decisions (For PR Review)

1. **Legacy `household` agent (`src/vauxr/plugins/agents/household.py`):** Should `household` be migrated as a second bundled `AgentAdapter` plugin (requesting `webhooks.invoke` with an empty deny-by-default allowlist), or retired so **Vauxr Support** is the single bundled agent?
2. **`langchain` dependency packaging:** Should `langchain-core` stay in Vauxr's default `[project].dependencies` (`pyproject.toml`) so **Vauxr Support** works out of the box, or move to an optional extra (such as `vauxr[support]`)?
