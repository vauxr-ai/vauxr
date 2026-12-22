# Agent Plugins & Permission-Scoped Host Capabilities

> **Contract:** Permanent specification for Vauxr `Agent` plugins and permission-scoped host capabilities. Extends the [Vauxr Plugin SDK](plugin-sdk.md) (`src/vauxr/plugins/sdk.py`) and `PluginHost` (`src/vauxr/plugins/host.py`).

---

## 1. Core Model: 1 Plugin = 1 Agent

Vauxr models each conversational agent as a standalone **`Agent` plugin** registered under the `vauxr.plugins` entry-point group.

- **Bring your own harness and framework:** Agent plugins can implement whichever agent harness, SDK, or orchestration framework they choose including the built-in [Pipecat's native agent harness](https://docs.pipecat.ai/pipecat/learn/overview) ([Pipecat Flows](https://docs.pipecat.ai/pipecat/flows/introduction)), LangChain, Strands Agents, PydanticAI, plain `httpx`/`aiohttp`, or custom Python. Core routing (`src/vauxr/pipeline.py`, `src/vauxr/chat.py`, `src/vauxr/realtime/llm.py`, and `host.consult_agent()`) interacts strictly with the `Agent` plugin protocol in `src/vauxr/plugins/sdk.py`, keeping framework dependencies, prompts, tool schemas, and reasoning loops self-contained inside each plugin.
- **Bundled reference implementation (`Vauxr Support`):** **Vauxr Support** (`src/vauxr/plugins/agents/vauxr_support/`) ships as a bundled `Agent` plugin built with `langchain-core` internally, serving as a complete reference implementation for agent builders.
- **Packaging and shared Python environment:** Third-party authors keep source code in their own repository or wheel, declare their runtime dependencies in `pyproject.toml`, and register an entry point under `[project.entry-points."vauxr.plugins"]`. Because plugins install into Vauxr's shared Python environment, common libraries (such as `langchain-core` or `pydantic`) remain a single installed copy.
- **Shared model providers via `ProviderStore`:** Model profiles (including Ollama, OpenAI, and custom OpenAI-compatible endpoints) live in `ProviderStore` (`src/vauxr/settings/providers.py`, persisted in `data/provider-settings.json` with secrets in mode-`0600` `SecretStore`). Agent plugins declare `AgentCapabilities.compatible_model_providers` (for example `("openai", "ollama")`) and resolve credentials at runtime exclusively through `host.resolve_model_profile(profile_id)`.

![Vauxr Agent Plugins & Permission-Scoped Host Capabilities Architecture](images/agent-plugins-architecture.svg)

---

## 2. Two-Category Permission-Scoped Host Capabilities

Vauxr enforces a strict separation of responsibility between the gateway, connected clients, and agent plugins:

| Responsibility | Owner |
| --- | --- |
| Capability gates, end-user permission grants, allowlists, secrets, schema validation, and transport routing | **Vauxr Core** (`PluginHost`, `src/vauxr/server.py`, `src/vauxr/web/webhooks.py`) |
| Client-specific action schemas and client-side execution (UI navigation, app commands, display/LED controls) | **Connected Client** (`@vauxr/sdk` including `web-client` and custom apps, or `vauxr_client` for ESP32 devices) |
| LLM tool names, tool descriptions, system prompts, argument extraction, and deciding when to call a tool | **`Agent` Plugin** |

Host capabilities are organized into **two categories**:

1. **Core Vauxr Capabilities (server-side, owned by Vauxr Core):** Server-side operations executed inside the gateway with core-owned schemas and secret handling. Example: **`turn.capabilities.webhooks`** (`webhooks.list()` and `webhooks.invoke(action_id)`), scoped to admin-allowlisted webhook action IDs and executed through `src/vauxr/web/webhooks.py`.
2. **Client-Declared Actions (`turn.capabilities.client`, dynamic per connected client):** Typed actions declared dynamically by each connected client (`@vauxr/sdk` or `vauxr_client` for ESP32 devices) during the `/device` WebSocket `hello` handshake (such as `web-client` declaring `ui.navigate`, or a custom app declaring `map.pan_to` or `cart.add_item`). Vauxr Core stays completely generic — with zero hardcoded `web-client` views or routes — by validating parameters against the client's declared JSON Schema, enforcing per-agent admin grants, and relaying `client.action.request` → `client.action.result` strictly to the originating `turn.device_id`.

### 2.1 Declaring Capability Requests on `PluginManifest`

Plugins declare every host capability they want to request statically on `PluginManifest.requested_capabilities` in `src/vauxr/plugins/sdk.py`. `PluginHost` validates requests fail-closed at discovery time inside `validate_manifest()` (`src/vauxr/plugins/host.py`).

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from vauxr.plugins.sdk import CapabilityKind
from vauxr.plugins.settings import SettingField

CapabilityId = Literal["webhooks.invoke", "client.actions"]
CapabilityScopeKind = Literal["webhook_allowlist", "client_action_allowlist"]

CAPABILITY_IDS: frozenset[CapabilityId] = frozenset(
    {"webhooks.invoke", "client.actions"}
)


@dataclass(frozen=True)
class CapabilityRequest:
    """Static host-capability request declared in PluginManifest."""

    id: CapabilityId
    reason: str
    scope_kind: CapabilityScopeKind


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
- `request.scope_kind` must match the capability's canonical scope (`"webhook_allowlist"` for `webhooks.invoke`, `"client_action_allowlist"` for `client.actions`).
- A plugin that does not request a capability receives a fail-closed handle whose calls always return `status="denied"`.

### 2.2 Per-Turn Scoped Handles on `TurnContext`

For every `Agent` plugin `answer(turn_ctx)` invocation, `PluginHost` binds a fresh, turn-scoped `TurnCapabilities` object onto `turn_ctx.capabilities` tied to `(plugin_id, instance_id, turn_ctx.agent_id, turn_ctx.device_id)`.

```python
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from vauxr.plugins.sdk import HumanContext

WebhookStatus = Literal["delivered", "denied", "not_found", "failed"]
ClientActionStatus = Literal[
    "ok", "denied", "unavailable", "invalid_params", "timeout", "failed"
]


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


@dataclass(frozen=True)
class ClientActionSummary:
    """Typed action advertised by the connected client on turn.device_id."""

    name: str
    description: str
    params_schema: Mapping[str, Any]


@dataclass(frozen=True)
class ClientActionResult:
    """Bounded execution outcome of turn.capabilities.client.invoke()."""

    status: ClientActionStatus
    name: str
    data: Mapping[str, Any] | None = None
    detail: str = ""


@runtime_checkable
class WebhooksCapability(Protocol):
    """Allowlist-gated named webhook discovery and execution capability."""

    async def list(self) -> tuple[WebhookSummary, ...]: ...

    async def invoke(self, action_id: str) -> WebhookResult: ...


@runtime_checkable
class ClientActionsCapability(Protocol):
    """Dynamic, device-scoped client-declared action capability."""

    async def list_actions(self) -> tuple[ClientActionSummary, ...]: ...

    async def invoke(
        self, name: str, params: Mapping[str, Any]
    ) -> ClientActionResult: ...


@runtime_checkable
class TurnCapabilities(Protocol):
    """Per-turn permission-scoped host capabilities exposed on TurnContext."""

    @property
    def webhooks(self) -> WebhooksCapability: ...

    @property
    def client(self) -> ClientActionsCapability: ...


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

### 2.3 Core Capability: `turn.capabilities.webhooks`

- **Minimal metadata surface:** `list()` inspects the plugin's active webhook allowlist and returns `tuple[WebhookSummary, ...]` containing only `(id, name, description)` for allowlisted entries that still exist in `src/vauxr/web/webhooks.py`. Raw webhook URLs, `Authorization` headers, JSON bodies, and secrets never leave core.
- **Per-call grant recheck:** `invoke(action_id)` re-evaluates the plugin's live permission grant on every call so revoking a webhook in Settings takes effect immediately — even during an active session. Ungranted IDs return `WebhookResult(status="denied", action_id=action_id)`.
- **Unified execution path:** Authorized calls execute through `webhooks.execute_named(action_id, turn.device_id)` in `src/vauxr/web/webhooks.py` — the exact same server-side execution path used by physical device button gestures (`trust_env=False`, `allow_redirects=False`, bounded 5-second timeout, no upstream response body returned, and `external_state_verified=False`).

### 2.4 Client-Declared Actions: `turn.capabilities.client`

Connected `@vauxr/sdk` clients (Vauxr's own `web-client`, custom web/mobile/desktop apps using Vauxr as a voice gateway, or display/LED hardware) declare their supported actions in the `/device` WebSocket `hello` message:

```json
{
  "type": "hello",
  "device_id": "web-desktop-01",
  "actions": [
    {
      "name": "ui.navigate",
      "description": "Open a view in the Vauxr web portal.",
      "params_schema": {
        "type": "object",
        "properties": {
          "view": {
            "type": "string",
            "enum": ["home", "devices", "agents", "plugins", "webhooks", "settings"]
          }
        },
        "required": ["view"],
        "additionalProperties": false
      }
    }
  ]
}
```

Custom applications using `@vauxr/sdk` follow the exact same handshake to advertise domain-specific actions (for example `map.pan_to`, `cart.add_item`, or `display.show_timer`).

- **Generic Vauxr Core:** Core stores each connected device's declared action registry in memory for the lifetime of that `/device` WebSocket session and contains zero hardcoded `web-client` views or routes.
- **Scoped discovery (`list_actions()`):** Returns `tuple[ClientActionSummary, ...]` containing only the actions both declared by the client on `turn.device_id` and permitted by the agent's `client.actions` grant.
- **Schema validation & permission gate (`invoke(name, params)`):**
  1. Re-evaluates the agent's live `client.actions` grant (granted globally via `"*"` or scoped to an allowlist of action names). Ungranted calls fail closed with `ClientActionResult(status="denied", name=name)`.
  2. Checks that the connected client on `turn.device_id` declared `name`. On headless speakers or clients that did not declare `name`, returns `ClientActionResult(status="unavailable", name=name)` immediately — core **never** guesses or redirects another browser tab or device.
  3. Validates `params` against the client's declared JSON Schema before sending anything over the wire; invalid payloads return `ClientActionResult(status="invalid_params", name=name)`.
- **Correlated wire relay:** Core sends `{"type": "client.action.request", "request_id": "...", "name": "...", "params": {...}}` strictly to `turn.device_id` and awaits a bounded `{"type": "client.action.result", "request_id": "...", "status": "ok" | "failed", "data": {...}, "detail": "..."}` reply.
- **Strict privilege isolation:** Granting `client.actions` **never** grants `webhooks.invoke` or any server-side configuration/write authority.

![Vauxr Support Client Action Turn Sequence](images/agent-ui-navigate-sequence.svg)

### 2.5 Example: Dogfooding Client-Declared Actions in `Vauxr Support`

**Vauxr Support** uses the exact same `turn.capabilities.client` contract as any third-party agent. At turn time it inspects `turn.capabilities.client.list_actions()` and exposes its LangChain `open_vauxr_page` tool only when the connected client advertises `ui.navigate`:

```python
from __future__ import annotations

from vauxr.plugins.sdk import ClientActionSummary, TurnContext


async def find_navigate_action(turn: TurnContext) -> ClientActionSummary | None:
    """Return the ui.navigate declaration when advertised and permitted."""
    if turn.capabilities is None:
        return None
    actions = await turn.capabilities.client.list_actions()
    for action in actions:
        if action.name == "ui.navigate":
            return action
    return None


async def run_open_vauxr_page_tool(turn: TurnContext, view: str) -> str:
    """LangChain open_vauxr_page tool handler owned by Vauxr Support."""
    if turn.capabilities is None:
        return "Navigation is unavailable for this turn."
    result = await turn.capabilities.client.invoke("ui.navigate", {"view": view})
    if result.status == "ok":
        return f"Opened the {view} page in the web app."
    if result.status == "unavailable":
        return "This client does not support opening pages; describe the steps instead."
    if result.status == "invalid_params":
        return f"Unsupported view {view!r}; check the available pages."
    return "Page navigation is disabled for this agent in Settings."
```

---

## 3. Dual-Audience UX: End-Users & Builders

### 3.1 End-User Permission Controls (Web Portal)

From `PluginManifest.requested_capabilities`, the Plugins / Settings UI automatically renders plain-English controls on each agent's card — no JSON editing or raw capability IDs required:

| Capability ID | Category | Rendered Control | Plain-English Label | Default (Bundled `vauxr-support`) | Default (All Other Plugins) |
| --- | --- | --- | --- | --- | --- |
| `client.actions` | Client-Declared Actions | Global allow toggle or allowlist of action names discovered from connected clients | *Allowed client actions* (with `request.reason` helper text) | **`["ui.navigate"]`** (scoped read-only navigation default) | **Empty allowlist** (deny-by-default) |
| `webhooks.invoke` | Core Capability | Multi-select checklist of named webhooks from `data/webhooks.json` | *Allowed webhooks* (showing webhook names only) | **Empty allowlist** (deny-by-default) | **Empty allowlist** (deny-by-default) |

- **Deny-by-default for side effects:** `webhooks.invoke` is always deny-by-default with an empty allowlist for both bundled and third-party agents. Third-party agents also start with an empty `client.actions` allowlist until explicitly granted by the owner.
- **Persistence:** Grants are stored atomically in `data/plugins.json` under each plugin/instance record (`capabilities: {"client.actions": ["ui.navigate"], "webhooks.invoke": ["wh_..."]}`, or `"*"` when an admin grants all client actions for an agent) using `update_json()` in `src/vauxr/config_files.py`. No secrets are stored in `data/plugins.json`.
- **Immediate effect:** Updating an allowlist or global toggle via `src/vauxr/plugins/http.py` takes effect on the next capability call with no gateway restart.

### 3.2 Builder Experience

1. Declare `requested_capabilities` in `PluginManifest` alongside `AgentCapabilities(compatible_model_providers=...)` and declarative `SettingField` entries.
2. Resolve the configured LLM profile via `host.resolve_model_profile(profile_id)` (works identically for Ollama, OpenAI, and any other configured `ProviderStore` backend).
3. Inspect `turn.capabilities.client.list_actions()` and `turn.capabilities.webhooks.list()` dynamically at turn time to bind only the tools currently permitted and supported by the connected client, handling `denied`, `unavailable`, and `invalid_params` cleanly in spoken replies.
4. For custom applications using Vauxr as a voice gateway, register typed actions with `@vauxr/sdk` so any authorized agent plugin can discover and invoke them without modifying Vauxr Core.

---

## 4. Reference Consumer (`Vauxr Support`) & 3-PR Rollout Plan

**Vauxr Support** dogfoods the full two-category capability contract: a bundled LangChain-backed `Agent` plugin that uses `host.resolve_model_profile()` for LLM access, requests `client.actions` (default-scoped to `["ui.navigate"]`), checks `turn.capabilities.client.list_actions()`, and exposes its `open_vauxr_page` tool only when the connected client advertises `ui.navigate` (for example opening `webhooks` when asked *"Take me to where I add a webhook"*).

### PR 1 — SDK, Host Capabilities & Client Action Protocol Foundation
- Extend `src/vauxr/plugins/sdk.py` with `CapabilityRequest`, `PluginManifest.requested_capabilities`, `TurnCapabilities`, `WebhooksCapability`, `ClientActionsCapability`, `WebhookSummary`, `WebhookResult`, `ClientActionSummary`, `ClientActionResult`, and `TurnContext.capabilities`.
- Implement manifest validation, `data/plugins.json` grant storage, JSON Schema parameter validation, and per-turn scoped capability gates in `src/vauxr/plugins/host.py` and `src/vauxr/plugins/http.py`.
- Add client action declarations to the `/device` WS `hello` handshake and implement `client.action.request` / `client.action.result` wire frames in `src/vauxr/server.py`.
- Add typed action registration to `@vauxr/sdk` and have `web-client/` declare `ui.navigate` (with its view enum JSON Schema) and handle `client.action.request` in its router.
- Auto-generate plain-English capability controls on agent cards in `web-client/`.

### PR 2 — Migrate Vauxr Support to a Bundled `Agent` Plugin
- Implement `Vauxr Support` as a bundled LangChain-backed `Agent` plugin (`src/vauxr/plugins/agents/vauxr_support/`) registered in `pyproject.toml` under `[project.entry-points."vauxr.plugins"]`.
- Wire `host.resolve_model_profile()` and `turn.capabilities.client` (`list_actions()` + `invoke("ui.navigate", ...)`) into Vauxr Support's LangChain `open_vauxr_page` tool.
- Remove legacy `active.type == "langchain"` / `agent.type == "langchain"` special-casing across `src/vauxr/agents/server.py`, `src/vauxr/chat.py`, `src/vauxr/speech/store.py`, `src/vauxr/agents/integration_metadata.py`, and `src/vauxr/agents/langchain.py`.

### PR 3 — External Agent Wheel Packaging & Developer Guide
- Provide a standalone external `Agent` plugin wheel template (`pyproject.toml` entry point, minimal agent implementation, and unit tests with fake `TurnCapabilities`).
- Update [Create a custom agent](how-to-create-custom-agent.md) with editable-install (`pip install -e .` / `uv pip install -e .`) workflow, capability declaration, `host.resolve_model_profile()` usage, and `@vauxr/sdk` client action registration.

---

## 5. Open Decisions (For PR Review)

1. **Legacy `household` agent (`src/vauxr/plugins/agents/household.py`):** Should `household` be migrated as a second bundled `Agent` plugin (requesting `webhooks.invoke` with an empty deny-by-default allowlist), or retired so **Vauxr Support** is the single bundled agent?
2. **`langchain` dependency packaging:** Should `langchain-core` stay in Vauxr's default `[project].dependencies` (`pyproject.toml`) so **Vauxr Support** works out of the box, or move to an optional extra (such as `vauxr[support]`)?
