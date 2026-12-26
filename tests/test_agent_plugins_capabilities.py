"""Tests for Agent plugins, permission-scoped host capabilities, client actions, and Vauxr Support."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.auth_helpers import owner_headers
from vauxr.agents import registry as agent_registry
from vauxr.config import reset_config
from vauxr.devices import registry as device_registry
from vauxr.plugins.host import PluginHost, _ManifestValidationError, get_default_host, validate_manifest
from vauxr.plugins.sdk import (
    Agent,
    AgentCapabilities,
    AgentDelta,
    CapabilityRequest,
    HostContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    TurnContext,
)
from vauxr.web import webhooks
from vauxr.web.server import make_http_app


async def _answer_support(device_id: str, text: str) -> str:
    agent_registry.ensure_support()
    host = get_default_host()
    resolved = host.resolve_agent_plugin("vauxr-support")
    assert resolved is not None
    _cap_kind, plugin_id, adapter = resolved
    turn_ctx = TurnContext(
        agent_id="vauxr-support",
        device_id=device_id,
        session_key=f"vauxr:{device_id}",
        text=text,
        origin="chat",
        capabilities=host.create_turn_capabilities(
            plugin_id,
            agent_id="vauxr-support",
            device_id=device_id,
        ),
    )
    parts: list[str] = []
    async with aclosing(adapter.answer(turn_ctx)) as deltas:  # type: ignore[union-attr]
        async for delta in deltas:
            if delta.text:
                parts.append(delta.text)
    return "".join(parts)


@dataclass(frozen=True)
class _FakeDist:
    name: str


@dataclass(frozen=True)
class _FakeEntryPoint:
    name: str
    payload: Any
    dist: _FakeDist

    def load(self) -> Any:
        return self.payload


class _DummyAgent:
    def __init__(self, config: PluginInstanceConfig, host: HostContext) -> None:
        self._config = config
        self._host = host
        self._caps = AgentCapabilities(supported_modes=("pipeline",), compatible_model_providers=("ollama",))

    @property
    def capabilities(self) -> AgentCapabilities:
        return self._caps

    async def answer(self, turn_ctx: TurnContext):
        yield AgentDelta(text="ok", is_final=True)

    async def create_pipecat_pipeline(self, ctx):
        return None

    async def start(self, host: HostContext) -> None:
        self._host = host

    async def stop(self) -> None:
        return None

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready")


class _MockDeviceWs:
    def __init__(self, handler=None) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self._handler = handler

    async def send_str(self, raw: str) -> None:
        msg = json.loads(raw)
        self.sent.append(msg)
        if self._handler is not None:
            asyncio.get_running_loop().call_soon(self._handler, msg)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    reset_config()
    device_registry.reset()
    webhooks.reset_for_tests()
    agent_registry._reset_for_tests()
    yield
    device_registry.reset()
    webhooks.reset_for_tests()
    agent_registry._reset_for_tests()
    reset_config()


def test_validate_manifest_requested_capabilities_fail_closed():
    base = dict(
        id="demo-agent",
        name="Demo Agent",
        version="1.0.0",
        capabilities=frozenset({"agent"}),
        min_vauxr_version="0.1.0",
    )
    valid = PluginManifest(
        **base,
        requested_capabilities=(
            CapabilityRequest(
                id="client.actions",
                reason="Open portal views on request.",
                scope_kind="client_action_allowlist",
            ),
            CapabilityRequest(
                id="webhooks.invoke",
                reason="Trigger owner-approved webhooks.",
                scope_kind="webhook_allowlist",
            ),
        ),
    )
    assert validate_manifest(valid) == valid

    # Unknown capability ID
    with pytest.raises(_ManifestValidationError):
        validate_manifest(
            PluginManifest(
                **base,
                requested_capabilities=(
                    CapabilityRequest(
                        id="shell.exec",  # type: ignore[arg-type]
                        reason="Bad capability",
                        scope_kind="webhook_allowlist",
                    ),
                ),
            )
        )

    # Duplicate capability ID
    with pytest.raises(_ManifestValidationError):
        validate_manifest(
            PluginManifest(
                **base,
                requested_capabilities=(
                    CapabilityRequest(id="webhooks.invoke", reason="One", scope_kind="webhook_allowlist"),
                    CapabilityRequest(id="webhooks.invoke", reason="Two", scope_kind="webhook_allowlist"),
                ),
            )
        )

    # Mismatched scope_kind
    with pytest.raises(_ManifestValidationError):
        validate_manifest(
            PluginManifest(
                **base,
                requested_capabilities=(
                    CapabilityRequest(
                        id="webhooks.invoke",
                        reason="Wrong scope",
                        scope_kind="client_action_allowlist",
                    ),
                ),
            )
        )

    # Empty or control-char reason
    with pytest.raises(_ManifestValidationError):
        validate_manifest(
            PluginManifest(
                **base,
                requested_capabilities=(
                    CapabilityRequest(id="webhooks.invoke", reason="   ", scope_kind="webhook_allowlist"),
                ),
            )
        )
    with pytest.raises(_ManifestValidationError):
        validate_manifest(
            PluginManifest(
                **base,
                requested_capabilities=(
                    CapabilityRequest(id="webhooks.invoke", reason="line1\nline2", scope_kind="webhook_allowlist"),
                ),
            )
        )


async def test_capability_defaults_persistence_and_webhook_isolation(tmp_path: Path):
    third_party_manifest = PluginManifest(
        id="third-agent",
        name="Third Party Agent",
        version="1.0.0",
        capabilities=frozenset({"agent"}),
        min_vauxr_version="0.1.0",
        requested_capabilities=(
            CapabilityRequest(
                id="client.actions",
                reason="Run client UI actions.",
                scope_kind="client_action_allowlist",
            ),
            CapabilityRequest(
                id="webhooks.invoke",
                reason="Trigger webhooks.",
                scope_kind="webhook_allowlist",
            ),
        ),
    )
    unrequested_manifest = PluginManifest(
        id="plain-agent",
        name="Plain Agent",
        version="1.0.0",
        capabilities=frozenset({"agent"}),
        min_vauxr_version="0.1.0",
    )

    from vauxr.plugins.agents import bundled_agent_entry_points

    eps = [
        *bundled_agent_entry_points(),
        _FakeEntryPoint(
            name="third-agent",
            payload=PluginDescriptor(manifest=third_party_manifest, factory=_DummyAgent),
            dist=_FakeDist("third-party-pkg"),
        ),
        _FakeEntryPoint(
            name="plain-agent",
            payload=PluginDescriptor(manifest=unrequested_manifest, factory=_DummyAgent),
            dist=_FakeDist("third-party-pkg"),
        ),
    ]
    host = PluginHost(data_dir=tmp_path, entry_points_loader=lambda: eps)
    await host.start()
    try:
        # Bundled vauxr-support gets safe opt-in ui.navigate, deny-by-default for webhooks.
        assert host.get_capability_grants("vauxr-support") == {
            "client.actions": ("ui.navigate",),
            "webhooks.invoke": (),
        }
        # Third-party agent defaults to empty allowlists for everything.
        assert host.get_capability_grants("third-agent") == {
            "client.actions": (),
            "webhooks.invoke": (),
        }
        # Plugin that did not request capabilities cannot be granted any.
        assert host.get_capability_grants("plain-agent") == {}
        with pytest.raises(ValueError):
            host.set_capability_grants("plain-agent", {"webhooks.invoke": ["wh_1"]})

        # Create a webhook with secret auth header & body and a local HTTP target.
        received: list[dict[str, Any]] = []

        async def receiver(request: web.Request) -> web.Response:
            received.append(
                {
                    "auth": request.headers.get("Authorization"),
                    "body": await request.json(),
                }
            )
            return web.json_response({"secret_upstream": "never-return-this"})

        app = web.Application()
        app.router.add_post("/hook", receiver)
        async with TestServer(app) as srv:
            hook = webhooks.create(
                "Living Room Lights",
                str(srv.make_url("/hook")),
                authorization="Bearer top-secret-token",
                body={"entity_id": "light.living_room"},
            )
            caps = host.create_turn_capabilities("vauxr-support", agent_id="vauxr-support", device_id="dev1")
            # Deny-by-default before grant
            assert await caps.webhooks.list() == ()
            denied = await caps.webhooks.invoke(hook.id)
            assert denied.status == "denied"
            assert received == []

            # Grant the webhook; list() exposes only id, name, description (never URL/auth/body)
            host.set_capability_grants("vauxr-support", {"webhooks.invoke": [hook.id]})
            summaries = await caps.webhooks.list()
            assert len(summaries) == 1
            assert summaries[0].id == hook.id
            assert summaries[0].name == "Living Room Lights"
            assert not hasattr(summaries[0], "url")
            assert not hasattr(summaries[0], "authorization")

            # Invoke succeeds through webhooks.execute_named()
            delivered = await caps.webhooks.invoke(hook.id)
            assert delivered.status == "delivered"
            assert delivered.http_status == 200
            assert delivered.external_state_verified is False
            assert len(received) == 1
            assert received[0]["auth"] == "Bearer top-secret-token"

            # Revoke live mid-turn — next call is immediately denied!
            host.set_capability_grants("vauxr-support", {"webhooks.invoke": []})
            revoked = await caps.webhooks.invoke(hook.id)
            assert revoked.status == "denied"
            assert len(received) == 1
    finally:
        await host.stop()


async def test_client_declared_actions_schema_validation_isolation_and_relay(tmp_path: Path):
    host = PluginHost(data_dir=tmp_path)
    await host.start()
    try:
        # Device A declares ui.navigate; Device B is a headless speaker (no actions).
        def handle_ws_a(msg: dict[str, Any]) -> None:
            if msg.get("type") == "client.action.request":
                device_registry.resolve_client_action_result(
                    "web-a",
                    ws_a,
                    {
                        "type": "client.action.result",
                        "request_id": msg["request_id"],
                        "status": "ok",
                        "data": {"opened": msg["params"]["view"]},
                    },
                )

        ws_a = _MockDeviceWs(handler=handle_ws_a)
        ws_b = _MockDeviceWs()
        device_registry.register("web-a", ws=ws_a)
        device_registry.set_client_actions(
            "web-a",
            [
                {
                    "name": "ui.navigate",
                    "description": "Open a view in the Vauxr web portal.",
                    "params_schema": {
                        "type": "object",
                        "properties": {
                            "view": {
                                "type": "string",
                                "enum": ["home", "devices", "agents", "plugins", "webhooks", "settings"],
                            }
                        },
                        "required": ["view"],
                        "additionalProperties": False,
                    },
                }
            ],
        )
        device_registry.register("speaker-b", ws=ws_b)
        device_registry.set_client_actions("speaker-b", None)

        # Turn on web-a sees ui.navigate and validates schema before sending.
        caps_a = host.create_turn_capabilities("vauxr-support", agent_id="vauxr-support", device_id="web-a")
        actions_a = await caps_a.client.list_actions()
        assert [a.name for a in actions_a] == ["ui.navigate"]

        # Invalid params rejected before sending over WS
        bad = await caps_a.client.invoke("ui.navigate", {"view": "nonexistent"})
        assert bad.status == "invalid_params"
        assert ws_a.sent == []

        bad_extra = await caps_a.client.invoke("ui.navigate", {"view": "plugins", "extra": 1})
        assert bad_extra.status == "invalid_params"
        assert ws_a.sent == []

        # Valid params relayed strictly to web-a
        ok = await caps_a.client.invoke("ui.navigate", {"view": "plugins"})
        assert ok.status == "ok"
        assert ok.data == {"opened": "plugins"}
        assert len(ws_a.sent) == 1
        assert ws_a.sent[0]["type"] == "client.action.request"
        assert ws_a.sent[0]["name"] == "ui.navigate"
        assert ws_a.sent[0]["params"] == {"view": "plugins"}
        assert ws_b.sent == []

        # Headless speaker-b returns unavailable immediately; never guesses web-a!
        caps_b = host.create_turn_capabilities("vauxr-support", agent_id="vauxr-support", device_id="speaker-b")
        assert await caps_b.client.list_actions() == ()
        unavail = await caps_b.client.invoke("ui.navigate", {"view": "plugins"})
        assert unavail.status == "unavailable"
        assert len(ws_a.sent) == 1  # web-a was NOT touched

        # Revoking grant denies immediately
        host.set_capability_grants("vauxr-support", {"client.actions": []})
        assert await caps_a.client.list_actions() == ()
        denied = await caps_a.client.invoke("ui.navigate", {"view": "plugins"})
        assert denied.status == "denied"
    finally:
        await host.stop()


async def test_vauxr_support_exposes_ui_navigate_tool_only_when_advertised(tmp_path: Path):
    calls: list[dict[str, Any]] = []

    async def show(request: web.Request) -> web.Response:
        return web.json_response({"details": {}})

    async def chat(request: web.Request) -> web.Response:
        body = await request.json()
        calls.append(body)
        if len(calls) == 1 and body.get("tools"):
            return web.json_response(
                {
                    "done": True,
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "ui_navigate", "arguments": {"view": "webhooks"}}}
                        ],
                    },
                }
            )
        return web.json_response({"done": True, "message": {"role": "assistant", "content": "Opened Webhooks."}})

    ollama_app = web.Application()
    ollama_app.router.add_post("/api/show", show)
    ollama_app.router.add_post("/api/chat", chat)

    def handle_ws(msg: dict[str, Any]) -> None:
        if msg.get("type") == "client.action.request":
            device_registry.resolve_client_action_result(
                "browser-1",
                ws,
                {
                    "type": "client.action.result",
                    "request_id": msg["request_id"],
                    "status": "ok",
                    "data": {"view": msg["params"]["view"]},
                },
            )

    ws = _MockDeviceWs(handler=handle_ws)
    device_registry.register("browser-1", ws=ws)
    device_registry.set_client_actions(
        "browser-1",
        [
            {
                "name": "ui.navigate",
                "description": "Open a view in the Vauxr web portal.",
                "params_schema": {
                    "type": "object",
                    "properties": {
                        "view": {
                            "type": "string",
                            "enum": ["home", "devices", "agents", "plugins", "webhooks", "settings"],
                        }
                    },
                    "required": ["view"],
                    "additionalProperties": False,
                },
            }
        ],
    )
    device_registry.register("headless-1", ws=_MockDeviceWs())

    async with TestServer(ollama_app) as srv, TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        assert (
            await client.put(
                "/api/settings/providers/profiles/local-ollama",
                headers=headers,
                json={
                    "name": "Local Ollama",
                    "provider": "ollama",
                    "endpoint": str(srv.make_url("")),
                    "model": "qwen3:8b",
                    "auth": "none",
                },
            )
        ).status == 200
        assert (
            await client.put(
                "/api/plugins/vauxr-support/settings",
                headers=headers,
                json={"values": {"model_profile": "local-ollama"}},
            )
        ).status == 200

        # Browser with ui.navigate declared -> tool exposed and executed over WS
        reply = await _answer_support("browser-1", "Open webhooks")
        assert reply == "Opened Webhooks."
        assert "ui_navigate" in {t["function"]["name"] for t in calls[0]["tools"]}
        assert ws.sent and ws.sent[0]["params"] == {"view": "webhooks"}

        # Headless speaker -> ui_navigate tool NOT exposed at all
        calls.clear()
        reply_headless = await _answer_support("headless-1", "Open webhooks")
        assert reply_headless == "Opened Webhooks."
        assert "tools" not in calls[0]


async def test_capabilities_http_api_owner_only_and_persists(tmp_path: Path):
    hook = webhooks.create("Kitchen Fan", "http://127.0.0.1:9999/fan", authorization="Bearer secret-123")
    async with TestClient(TestServer(make_http_app())) as client:
        assert (
            await client.put("/api/plugins/vauxr-support/capabilities", json={"grants": {}})
        ).status == 401
        headers = owner_headers(client)
        resp = await client.put(
            "/api/plugins/vauxr-support/capabilities",
            headers=headers,
            json={"grants": {"webhooks.invoke": [hook.id], "client.actions": ["ui.navigate"]}},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["capability_grants"] == {
            "webhooks.invoke": [hook.id],
            "client.actions": ["ui.navigate"],
        }
        assert "secret-123" not in json.dumps(data)
        assert "http://127.0.0.1:9999/fan" not in json.dumps(data)

        # Rejects invalid body or unrequested capability
        assert (
            await client.put(
                "/api/plugins/wyoming/capabilities",
                headers=headers,
                json={"grants": {"webhooks.invoke": [hook.id]}},
            )
        ).status == 400


async def test_protocol_aware_compatible_model_providers_host_and_plugin_options(tmp_path: Path):
    from vauxr.plugins.host import get_default_host
    from vauxr.settings.providers import ProviderStore

    store = ProviderStore(tmp_path)
    store.save(
        "p-ollama",
        {
            "name": "Local Ollama",
            "provider": "ollama",
            "endpoint": "http://127.0.0.1:11434",
            "model": "qwen3:8b",
            "auth": "none",
        },
    )
    store.save(
        "p-openai",
        {
            "name": "OpenAI",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "model": "gpt-4o-mini",
            "auth": "inline",
            "credential": "oa-secret",
        },
    )
    store.save(
        "p-openrouter",
        {
            "name": "OpenRouter",
            "provider": "openrouter",
            "endpoint": "https://openrouter.ai/api/v1",
            "model": "openai/gpt-4o-mini",
            "auth": "inline",
            "credential": "or-secret",
        },
    )
    store.save(
        "p-custom",
        {
            "name": "Custom Gateway",
            "provider": "openai-compatible",
            "endpoint": "http://127.0.0.1:8000",
            "model": "local-vllm",
            "auth": "none",
        },
    )
    store.save(
        "p-anthropic",
        {
            "name": "Anthropic",
            "provider": "anthropic",
            "endpoint": "https://api.anthropic.com",
            "model": "claude-sonnet-4-5",
            "auth": "inline",
            "credential": "ant-secret",
        },
    )
    store.save(
        "p-google",
        {
            "name": "Gemini",
            "provider": "google",
            "endpoint": "https://generativelanguage.googleapis.com",
            "model": "gemini-2.5-flash",
            "auth": "inline",
            "credential": "gem-secret",
        },
    )

    async with TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        resp = await client.get("/api/plugins", headers=headers)
        assert resp.status == 200
        plugins = await resp.json()
        support_view = next(p for p in plugins if p["id"] == "vauxr-support")
        option_ids = {item["id"] for item in support_view["options"]["model_profiles"]}
        assert option_ids == {"p-ollama", "p-openai", "p-openrouter", "p-custom"}

        host = get_default_host()
        ctx = host.plugins["vauxr-support"].adapter._host
        assert ctx.resolve_model_profile("p-ollama").protocol == "ollama"
        assert ctx.resolve_model_profile("p-openai").protocol == "openai"
        resolved_or = ctx.resolve_model_profile("p-openrouter")
        assert resolved_or.provider == "openrouter"
        assert resolved_or.protocol == "openai"
        assert resolved_or.api_key == "or-secret"
        resolved_custom = ctx.resolve_model_profile("p-custom")
        assert resolved_custom.provider == "openai-compatible"
        assert resolved_custom.protocol == "openai"

        for unsupported_id in ("p-anthropic", "p-google"):
            with pytest.raises(ValueError, match="compatible_model_providers"):
                ctx.resolve_model_profile(unsupported_id)


async def test_vauxr_support_openai_protocol_roundtrip(tmp_path: Path):
    calls: list[tuple[str, str | None, dict[str, Any]]] = []

    async def openrouter_chat(request: web.Request) -> web.Response:
        body = await request.json()
        calls.append((request.path, request.headers.get("Authorization"), body))
        return web.json_response(
            {"choices": [{"message": {"role": "assistant", "content": "OpenRouter reply"}}]}
        )

    async def custom_chat(request: web.Request) -> web.Response:
        body = await request.json()
        calls.append((request.path, request.headers.get("Authorization"), body))
        return web.json_response(
            {"choices": [{"message": {"role": "assistant", "content": "Custom OpenAI reply"}}]}
        )

    upstream = web.Application()
    upstream.router.add_post("/api/v1/chat/completions", openrouter_chat)
    upstream.router.add_post("/custom/v1/chat/completions", custom_chat)

    async with TestServer(upstream) as srv, TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        base = str(srv.make_url("")).rstrip("/")
        assert (
            await client.put(
                "/api/settings/providers/profiles/or-profile",
                headers=headers,
                json={
                    "name": "OpenRouter",
                    "provider": "openrouter",
                    "endpoint": base + "/api/v1",
                    "model": "openai/gpt-4o-mini",
                    "auth": "inline",
                    "credential": "or-live-key",
                },
            )
        ).status == 200
        assert (
            await client.put(
                "/api/plugins/vauxr-support/settings",
                headers=headers,
                json={"values": {"model_profile": "or-profile"}},
            )
        ).status == 200
        assert await _answer_support("browser-or", "Hello") == "OpenRouter reply"
        assert calls[-1][0] == "/api/v1/chat/completions"
        assert calls[-1][1] == "Bearer or-live-key"
        assert calls[-1][2]["model"] == "openai/gpt-4o-mini"

        assert (
            await client.put(
                "/api/settings/providers/profiles/custom-profile",
                headers=headers,
                json={
                    "name": "Custom Gateway",
                    "provider": "openai-compatible",
                    "endpoint": base + "/custom",
                    "model": "local-llm",
                    "auth": "none",
                },
            )
        ).status == 200
        assert (
            await client.put(
                "/api/plugins/vauxr-support/settings",
                headers=headers,
                json={"values": {"model_profile": "custom-profile"}},
            )
        ).status == 200
        assert await _answer_support("browser-custom", "Hello") == "Custom OpenAI reply"
        assert calls[-1][0] == "/custom/v1/chat/completions"
        assert calls[-1][1] is None
        assert calls[-1][2]["model"] == "local-llm"


async def test_vauxr_support_openai_gpt6_luna_tools_and_settings_sync(tmp_path: Path):
    calls: list[dict[str, Any]] = []

    async def openai_chat(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer sk-luna-secret"
        body = await request.json()
        # Official OpenAI models like gpt-6-luna require max_completion_tokens rather than max_tokens
        if "max_tokens" in body:
            return web.json_response(
                {
                    "error": {
                        "message": "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."
                    }
                },
                status=400,
            )
        calls.append(body)
        if len(calls) == 1:
            return web.json_response(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "refusal": None,
                                "annotations": [],
                                "tool_calls": [
                                    {
                                        "id": "call_luna_1",
                                        "type": "function",
                                        "function": {
                                            "name": "ui_navigate",
                                            "arguments": '{"view": "settings"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            )
        return web.json_response(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "Opened Settings with GPT-6 Luna."}],
                            "refusal": None,
                            "annotations": [],
                        }
                    }
                ]
            }
        )

    upstream = web.Application()
    upstream.router.add_post("/v1/chat/completions", openai_chat)

    def handle_ws(msg: dict[str, Any]) -> None:
        if msg.get("type") == "client.action.request":
            device_registry.resolve_client_action_result(
                "browser-luna",
                ws,
                {
                    "type": "client.action.result",
                    "request_id": msg["request_id"],
                    "status": "ok",
                    "data": {"view": msg["params"]["view"]},
                },
            )

    ws = _MockDeviceWs(handler=handle_ws)
    device_registry.register("browser-luna", ws=ws)
    device_registry.set_client_actions(
        "browser-luna",
        [
            {
                "name": "ui.navigate",
                "description": "Open a view in the Vauxr web portal.",
                "params_schema": {
                    "type": "object",
                    "properties": {"view": {"type": "string", "enum": ["home", "settings"]}},
                    "required": ["view"],
                    "additionalProperties": False,
                },
            }
        ],
    )

    async with TestServer(upstream) as srv, TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        base = str(srv.make_url("")).rstrip("/")
        assert (
            await client.put(
                "/api/settings/providers/profiles/gpt-6-luna",
                headers=headers,
                json={
                    "name": "OpenAI GPT-6 Luna",
                    "provider": "openai",
                    "endpoint": base,
                    "model": "gpt-6-luna",
                    "auth": "inline",
                    "credential": "sk-luna-secret",
                },
            )
        ).status == 200

        # Configure the plugin via its own /api/plugins/vauxr-support/settings endpoint
        r_plug = await client.put(
            "/api/plugins/vauxr-support/settings",
            headers=headers,
            json={"values": {"model_profile": "gpt-6-luna"}},
        )
        assert r_plug.status == 200
        assert (await r_plug.json())["values"]["model_profile"] == "gpt-6-luna"

        reply = await _answer_support("browser-luna", "Open settings")
        assert reply == "Opened Settings with GPT-6 Luna."
        assert len(calls) == 2
        assert calls[0]["model"] == "gpt-6-luna"
        assert calls[0]["max_completion_tokens"] == 4096
        assert calls[0]["reasoning_effort"] == "none"
        assert "max_tokens" not in calls[0]
        # Round 2 strips response-only annotations/refusal fields from echoed assistant message
        assistant_echo = calls[1]["messages"][-2]
        assert set(assistant_echo.keys()) == {"role", "content", "tool_calls"}
        assert calls[1]["messages"][-1]["role"] == "tool"
        assert calls[1]["messages"][-1]["tool_call_id"] == "call_luna_1"


def test_bundled_default_grant_validation_and_third_party_deny_by_default(tmp_path: Path):
    from vauxr.plugins.host import PluginHost, validate_manifest
    from vauxr.plugins.sdk import CapabilityRequest, PluginDescriptor, PluginManifest

    bad_manifest = PluginManifest(
        id="bad-grant",
        name="Bad Grant",
        version="1.0.0",
        capabilities=frozenset({"agent"}),
        min_vauxr_version="0.1.0",
        requested_capabilities=(
            CapabilityRequest(
                id="client.actions",
                reason="Test invalid default grant",
                scope_kind="client_action_allowlist",
                bundled_default_grant=("bad\x00entry",),
            ),
        ),
    )
    with pytest.raises(Exception, match="bundled_default_grant"):
        validate_manifest(bad_manifest)

    third_party_manifest = PluginManifest(
        id="ext-agent",
        name="External Agent",
        version="1.0.0",
        capabilities=frozenset({"agent"}),
        min_vauxr_version="0.1.0",
        requested_capabilities=(
            CapabilityRequest(
                id="client.actions",
                reason="Request navigation",
                scope_kind="client_action_allowlist",
                bundled_default_grant=("ui.navigate",),
            ),
        ),
    )

    class _DummyEp:
        name = "ext-agent"
        value = "ext_agent.plugin:plugin"

        def load(self):
            return lambda: PluginDescriptor(manifest=third_party_manifest, factory=lambda cfg, host: object())

    host = PluginHost(data_dir=tmp_path, entry_points_loader=lambda: (_DummyEp(),))
    records = host.discover()
    assert records["ext-agent"].origin == "third_party"
    assert host.get_capability_grants("ext-agent") == {"client.actions": ()}


async def test_connector_default_integration_ids_hook_used_generically(tmp_path: Path):
    from vauxr.plugins.host import PluginHost
    from vauxr.plugins.sdk import ConnectorSetupInfo, ConnectorStatus, PluginDescriptor, PluginManifest

    seen_ids: list[str] = []

    class _CustomConnector:
        sync_start_ready = True
        connector_id = "custom-conn"
        display_name = "Custom Connector"
        auth_mode = "paired_ws"
        supports_live_consult = False

        async def start(self, host):
            pass

        async def stop(self):
            pass

        def connect_metadata(self, origin: str) -> ConnectorSetupInfo:
            return ConnectorSetupInfo(connector_id="custom-conn", display_name="Custom Connector", origin=origin)

        async def on_paired(self, integration, host):
            pass

        async def on_connected(self, integration_id: str, peer):
            pass

        async def on_disconnected(self, integration_id: str):
            pass

        async def on_revoked(self, integration_id: str):
            pass

        async def answer(self, integration_id: str, turn):
            if False:
                yield

        async def push_announcement(self, integration_id: str, announcement):
            return None

        async def open_live(self, integration_id: str, **kwargs):
            return None

        async def record_live_transcript(self, integration_id: str, **kwargs):
            return None

        async def release_live(self, integration_id: str, **kwargs):
            return None

        async def health(self, integration_id: str) -> ConnectorStatus:
            seen_ids.append(integration_id)
            return ConnectorStatus(state="connected", detail=f"ok:{integration_id}")

        def default_integration_ids(self) -> tuple[str, ...]:
            return ("custom-direct",)

    manifest = PluginManifest(
        id="custom-conn",
        name="Custom Connector",
        version="1.0.0",
        capabilities=frozenset({"connector"}),
        min_vauxr_version="0.1.0",
    )

    class _Ep:
        name = "custom-conn"
        value = "vauxr.plugins.connectors.custom:plugin"

        def load(self):
            return lambda: PluginDescriptor(manifest=manifest, factory=lambda cfg, host: _CustomConnector())

    host = PluginHost(data_dir=tmp_path, entry_points_loader=lambda: (_Ep(),))
    host.discover()
    await host.start()
    await host.enable_plugin("custom-conn")
    status = await host.test_plugin("custom-conn")
    assert status.state == "ready"
    assert seen_ids == ["custom-direct"]


async def test_list_agents_exposes_generic_type_label_and_removable():
    agent_registry.ensure_support()
    agent_registry.register(
        agent_registry.Agent("protected-oc", "Protected OC", "openclaw", False, "2026-11-08", True)
    )
    async with TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        resp = await client.get("/api/agents", headers=headers)
        assert resp.status == 200
        rows = {row["id"]: row for row in await resp.json()}
        assert rows["vauxr-support"]["type_label"] == "Built-in · agent plugin"
        assert rows["vauxr-support"]["removable"] is True
        assert rows["protected-oc"]["type_label"] == "OpenClaw connection"
        assert rows["protected-oc"]["removable"] is False
