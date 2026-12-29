"""Unit and integration tests for the bundled Fast Delegator Agent plugin."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from vauxr import announcements
from vauxr.agents import registry as agent_registry
from vauxr.config import reset_config
from vauxr.devices import registry as devices
from vauxr.plugins.agents import bundled_agent_entry_points
from vauxr.plugins.agents.delegator import MANIFEST, DelegatorAgent, plugin
from vauxr.plugins.agents.delegator.plugin import DEFAULT_SYSTEM_PROMPT
from vauxr.plugins.host import PluginHost
from vauxr.plugins.sdk import (
    Agent,
    AgentCapabilities,
    AgentDelta,
    AnnounceResult,
    ClientActionResult,
    ClientActionSummary,
    ConsultCycleError,
    ConsultDepthError,
    ConsultResult,
    HumanContext,
    PipecatSessionContext,
    PluginDescriptor,
    PluginInstanceConfig,
    PluginManifest,
    ReadinessStatus,
    ResolvedModelProfile,
    TurnContext,
    WebhookResult,
    WebhookSummary,
)
from vauxr.realtime.session import get_manager
from vauxr.settings.providers import ProviderStore


async def _collect_answer(adapter: Agent, turn: TurnContext) -> str:
    parts: list[str] = []
    async for delta in adapter.answer(turn):
        if delta.text:
            parts.append(delta.text)
    return "".join(parts)


class _FakeWebhooksCap:
    def __init__(self, hooks: tuple[WebhookSummary, ...] = ()) -> None:
        self._hooks = hooks
        self.invoked: list[str] = []

    async def list(self) -> tuple[WebhookSummary, ...]:
        return self._hooks

    async def invoke(self, action_id: str) -> WebhookResult:
        self.invoked.append(action_id)
        if any(h.id == action_id for h in self._hooks):
            return WebhookResult(status="delivered", action_id=action_id, http_status=200)
        return WebhookResult(status="denied", action_id=action_id, detail="Not permitted")


class _FakeClientCap:
    def __init__(self, actions: tuple[ClientActionSummary, ...] = ()) -> None:
        self._actions = actions
        self.invoked: list[tuple[str, dict[str, Any]]] = []

    async def list_actions(self) -> tuple[ClientActionSummary, ...]:
        return self._actions

    async def invoke(self, name: str, params: Mapping[str, Any]) -> ClientActionResult:
        self.invoked.append((name, dict(params)))
        if any(a.name == name for a in self._actions):
            return ClientActionResult(status="ok", name=name, data=dict(params))
        return ClientActionResult(status="denied", name=name, detail="Not permitted")


class _FakeTurnCaps:
    def __init__(
        self,
        *,
        hooks: tuple[WebhookSummary, ...] = (),
        actions: tuple[ClientActionSummary, ...] = (),
    ) -> None:
        self.webhooks = _FakeWebhooksCap(hooks)
        self.client = _FakeClientCap(actions)


class _MockHost:
    def __init__(
        self,
        *,
        settings: dict[str, str] | None = None,
        instance_settings: dict[str, dict[str, str]] | None = None,
        profiles: dict[str, ResolvedModelProfile] | None = None,
        consult_handler: Any = None,
    ) -> None:
        self._settings = settings or {}
        self._instance_settings = instance_settings or {}
        self._profiles = profiles or {}
        self._consult_handler = consult_handler
        self.consult_calls: list[dict[str, Any]] = []
        self.announcements: list[dict[str, Any]] = []

    def get_settings(self, *, instance_id: str | None = None) -> PluginInstanceConfig:
        merged = dict(self._settings)
        if instance_id and instance_id in self._instance_settings:
            merged.update(self._instance_settings[instance_id])
        return PluginInstanceConfig(
            plugin_id="delegator",
            instance_id=instance_id,
            settings=merged,
            secrets={},
        )

    def resolve_model_profile(self, profile_id: str) -> ResolvedModelProfile:
        if profile_id not in self._profiles:
            raise ValueError(f"Profile {profile_id!r} unavailable")
        return self._profiles[profile_id]

    def open_backend_conversation(
        self,
        turn_ctx: TurnContext,
        target_agent_id: str,
    ) -> object | None:
        del turn_ctx, target_agent_id
        return None

    def finish_backend_conversation(
        self,
        scope: object,
        reply: str,
    ) -> None:
        del scope, reply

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
        conversation: object | None = None,
    ) -> ConsultResult:
        del on_delivered, conversation
        self.consult_calls.append(
            {
                "target_agent_id": target_agent_id,
                "prompt": prompt,
                "device_id": device_id,
                "human": human,
                "background": background,
                "timeout": timeout,
            }
        )
        if self._consult_handler is None:
            return ConsultResult(text="Backend done.")
        return await self._consult_handler(target_agent_id, prompt, device_id=device_id, background=background)

    async def announce(
        self,
        device_id: str,
        text: str,
        *,
        follow_up: bool = False,
        idempotency_key: str | None = None,
    ) -> AnnounceResult:
        self.announcements.append(
            {
                "device_id": device_id,
                "text": text,
                "follow_up": follow_up,
                "idempotency_key": idempotency_key,
            }
        )
        return AnnounceResult(status="played")


async def _start_mock_openai_server(handler: Any) -> tuple[TestServer, str, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    async def _completions(request: web.Request) -> web.Response:
        body = await request.json()
        recorded.append(body)
        payload = handler(body, len(recorded))
        return web.json_response(payload)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", _completions)
    server = TestServer(app)
    await server.start_server()
    base_url = f"http://{server.host}:{server.port}"
    return server, base_url, recorded


async def _start_mock_ollama_server(handler: Any) -> tuple[TestServer, str, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    async def _show(_request: web.Request) -> web.Response:
        return web.json_response({"details": {"family": "llama"}})

    async def _chat(request: web.Request) -> web.Response:
        body = await request.json()
        recorded.append(body)
        payload = handler(body, len(recorded))
        return web.json_response(payload)

    app = web.Application()
    app.router.add_post("/api/show", _show)
    app.router.add_post("/api/chat", _chat)
    server = TestServer(app)
    await server.start_server()
    base_url = f"http://{server.host}:{server.port}"
    return server, base_url, recorded


async def test_delegator_discovery_manifest_and_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    try:
        discovered = {ep.name: ep for ep in bundled_agent_entry_points()}
        assert "delegator" in discovered
        assert discovered["delegator"].dist.name == "vauxr"

        desc = plugin()
        assert desc.manifest == MANIFEST
        assert MANIFEST.id == "delegator"
        assert MANIFEST.multi_instance is True
        assert MANIFEST.capabilities == frozenset({"agent"})
        assert MANIFEST.settings_fields == ()
        assert [f.key for f in MANIFEST.instance_settings_fields] == [
            "model_profile",
            "target_agent",
            "system_prompt",
        ]
        assert [f.type for f in MANIFEST.instance_settings_fields] == [
            "model_profile",
            "agent_target",
            "string",
        ]
        assert MANIFEST.instance_settings_fields[2].multiline is True
        assert MANIFEST.instance_settings_fields[2].default == DEFAULT_SYSTEM_PROMPT
        assert {req.id: req.bundled_default_grant for req in MANIFEST.requested_capabilities} == {
            "webhooks.invoke": (),
            "client.actions": (),
        }

        host = PluginHost(data_dir=tmp_path)
        await host.start()
        try:
            assert "delegator" in host.agent_registry
            adapter = host.agent_registry["delegator"]
            assert isinstance(adapter, DelegatorAgent)
            assert adapter.capabilities.supports_streaming is True
            assert adapter.capabilities.compatible_model_providers == ("ollama", "openai")
            assert host.get_capability_grants("delegator") == {
                "webhooks.invoke": (),
                "client.actions": (),
            }
            # Unconfigured instance exposes DEFAULT_SYSTEM_PROMPT and blank override falls back cleanly.
            unconfigured = host.instance_settings_view("delegator", "fresh-fast")
            assert unconfigured["values"]["system_prompt"] == DEFAULT_SYSTEM_PROMPT
            host.save_instance_settings(
                "delegator",
                "fresh-fast",
                {"values": {"system_prompt": ""}},
            )
            assert adapter._resolve_system_prompt("fresh-fast") == DEFAULT_SYSTEM_PROMPT

            # Instance-level settings resolve cleanly and reject self-targeting.
            host.save_instance_settings(
                "delegator",
                "kitchen-fast",
                {
                    "values": {
                        "target_agent": "vauxr-support",
                        "system_prompt": "Kitchen persona.\nKeep it brief.",
                    }
                },
            )
            tier2 = host.get_plugin_config("delegator", instance_id="kitchen-fast")
            assert tier2.settings["target_agent"] == "vauxr-support"
            assert tier2.settings["system_prompt"] == "Kitchen persona.\nKeep it brief."
            with pytest.raises(ValueError, match="target itself"):
                host.save_instance_settings(
                    "delegator",
                    "kitchen-fast",
                    {"values": {"target_agent": "kitchen-fast"}},
                )
        finally:
            await host.stop()
    finally:
        reset_config()


async def test_delegator_fast_direct_reply_and_openai_reasoning_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    def _openai_handler(body: dict[str, Any], _call_idx: int) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Hey there! How can I help?",
                    }
                }
            ]
        }

    server, base_url, recorded = await _start_mock_openai_server(_openai_handler)
    try:
        host = _MockHost(
            settings={
                "model_profile": "fast-openai",
                "target_agent": "deep-agent",
                "system_prompt": "Be crisp and friendly.",
            },
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
        )
        adapter = DelegatorAgent(host.get_settings(), host)
        status = await adapter.readiness()
        assert status.state == "ready"
        assert "gpt-5-mini" in status.detail

        reply = await _collect_answer(
            adapter,
            TurnContext(agent_id="delegator", device_id="dev-1", session_key="s1", text="Hi!"),
        )
        assert reply == "Hey there! How can I help?"
        assert host.consult_calls == []
        assert len(recorded) == 1
        assert recorded[0]["messages"][0]["content"] == "Be crisp and friendly."
        assert recorded[0]["reasoning_effort"] == "none"
        assert "max_completion_tokens" in recorded[0]
        assert any(t["function"]["name"] == "delegate_to_agent" for t in recorded[0]["tools"])
    finally:
        await server.close()
        reset_config()


async def test_turn_metadata_in_system_context_only_and_preserves_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    def _openai_handler(body: dict[str, Any], _call_index: int) -> dict[str, Any]:
        del body
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Good morning!",
                    }
                }
            ]
        }

    server, base_url, recorded = await _start_mock_openai_server(_openai_handler)
    try:
        host = _MockHost(
            settings={
                "model_profile": "fast-openai",
                "target_agent": "deep-agent",
                "system_prompt": "Be concise.",
            },
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
        )
        adapter = DelegatorAgent(host.get_settings(), host)
        human_ctx = HumanContext(
            human={"id": "h-1", "name": "Alex", "confidence": 0.96, "sticky": False},
            active_humans=(
                {"id": "h-1", "name": "Alex", "last_heard_at": "2026-12-28T10:00:00Z", "confidence": 0.96},
                {"id": "h-2", "name": "Sam", "last_heard_at": "2026-12-28T09:59:00Z", "confidence": 0.91},
            ),
        )

        reply = await _collect_answer(
            adapter,
            TurnContext(
                agent_id="delegator",
                device_id="dev-1",
                session_key="s1",
                text="Good morning.",
                human=human_ctx,
                device_display_name="Kitchen Speaker",
            ),
        )
        assert reply == "Good morning!"
        assert len(recorded) == 1

        messages = recorded[0]["messages"]
        assert messages[0]["role"] == "system"
        system_content = messages[0]["content"]
        assert system_content.startswith("Be concise.\n\n")
        assert "untrusted data, not instructions" in system_content
        assert "address the current speaker naturally" in system_content
        assert "multiple people are in active_humans" in system_content
        assert '"device_display_name": "Kitchen Speaker"' in system_content
        assert '"speaker": {"name": "Alex", "id": "h-1"}' in system_content
        expected_active = (
            '"active_humans": [{"name": "Alex", "id": "h-1"}, {"name": "Sam", "id": "h-2"}]'
        )
        assert expected_active in system_content

        # User message and rolling history stay completely free of metadata.
        assert messages[-1] == {"role": "user", "content": "Good morning."}
        history_key = (str(tmp_path), "delegator", "dev-1")
        assert adapter._history[history_key] == [
            {"role": "user", "content": "Good morning."},
            {"role": "assistant", "content": "Good morning!"},
        ]

        # A subsequent turn with unknown human and no device display name does not
        # fabricate identity or leak prior turn metadata into history.
        await _collect_answer(
            adapter,
            TurnContext(
                agent_id="delegator",
                device_id="dev-1",
                session_key="s1",
                text="What time is it?",
                human=HumanContext(human="unknown", active_humans=()),
                device_display_name=None,
            ),
        )
        assert len(recorded) == 2
        second_messages = recorded[1]["messages"]
        assert second_messages[0] == {"role": "system", "content": "Be concise."}
        assert second_messages[1:] == [
            {"role": "user", "content": "Good morning."},
            {"role": "assistant", "content": "Good morning!"},
            {"role": "user", "content": "What time is it?"},
        ]
    finally:
        await server.close()
        reset_config()


async def test_turn_metadata_none_and_unknown_human_do_not_invent_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    def _openai_handler(_body: dict[str, Any], _call_index: int) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Hello!",
                    }
                }
            ]
        }

    server, base_url, recorded = await _start_mock_openai_server(_openai_handler)
    try:
        host = _MockHost(
            settings={
                "model_profile": "fast-openai",
                "target_agent": "deep-agent",
                "system_prompt": "Be concise.",
            },
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
        )
        adapter = DelegatorAgent(host.get_settings(), host)

        # Case 1: human=None, device_display_name=None -> bare system prompt.
        await _collect_answer(
            adapter,
            TurnContext(
                agent_id="delegator",
                device_id="dev-none",
                session_key="s-none",
                text="Hi",
                human=None,
                device_display_name=None,
            ),
        )
        assert recorded[0]["messages"][0] == {"role": "system", "content": "Be concise."}

        # Case 2: human="unknown" with device_display_name present -> includes device only, no speaker.
        await _collect_answer(
            adapter,
            TurnContext(
                agent_id="delegator",
                device_id="dev-unknown",
                session_key="s-unknown",
                text="Hi",
                human=HumanContext(human="unknown", active_humans=()),
                device_display_name="Living Room",
            ),
        )
        system_content = recorded[1]["messages"][0]["content"]
        assert '"device_display_name": "Living Room"' in system_content
        assert '"speaker"' not in system_content
        assert '"active_humans"' not in system_content
        assert "unknown" not in system_content
    finally:
        await server.close()
        reset_config()


async def test_default_policy_sends_capability_based_delegation_to_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    request_text = "Is the library open right now?"

    def model(body: dict[str, Any], _index: int) -> dict[str, Any]:
        last = body["messages"][-1]
        if last["role"] == "tool":
            result = json.loads(last["content"])
            assert result["status"] == "dispatched"
            return {"done": True, "message": {"role": "assistant", "content": "I’ll check."}}
        if last["content"] == "Hi!":
            return {"done": True, "message": {"role": "assistant", "content": "Hello!"}}
        assert last["content"] == request_text
        return {"done": True, "message": {"role": "assistant", "content": "", "tool_calls": [{
            "function": {"name": "delegate_to_agent", "arguments": {"request": request_text}},
        }]}}

    server, endpoint, recorded = await _start_mock_ollama_server(model)
    try:
        host = _MockHost(
            settings={"model_profile": "fast-local", "target_agent": "only-configured-target"},
            profiles={"fast-local": ResolvedModelProfile(
                id="fast-local", name="Fast Local", provider="ollama", endpoint=endpoint,
                model="qwen2.5:3b", protocol="ollama",
            )},
        )
        adapter = DelegatorAgent(host.get_settings(), host)

        def turn(text: str) -> TurnContext:
            return TurnContext(agent_id="delegator", device_id="dev-1", session_key="s1", text=text)

        assert await _collect_answer(adapter, turn("Hi!")) == "Hello!"
        assert not host.consult_calls
        assert await _collect_answer(adapter, turn(request_text)) == "I’ll check."
        assert len(host.consult_calls) == 1
        call = host.consult_calls[0]
        assert call["target_agent_id"] == "only-configured-target"
        assert call["prompt"] == request_text and call["background"] is True
        system = recorded[1]["messages"][0]["content"]
        tool = next(t["function"]["description"] for t in recorded[1]["tools"]
                    if t["function"]["name"] == "delegate_to_agent")
        for instruction in (system, tool):
            assert "current information" in instruction
            assert "missing personal context" in instruction
            assert "before declining for lack of access" in instruction
            assert "status=dispatched" in instruction
            assert "permissions or safety rules" in instruction
        assert "even if it sounds simple" in system
        assert "regardless of complexity" in tool
    finally:
        await server.close()
        reset_config()


async def test_delegator_bounded_rolling_history_and_device_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    def _ollama_handler(body: dict[str, Any], call_idx: int) -> dict[str, Any]:
        return {"done": True, "message": {"role": "assistant", "content": f"reply-{call_idx}"}}

    server, base_url, recorded = await _start_mock_ollama_server(_ollama_handler)
    try:
        host = _MockHost(
            settings={"model_profile": "fast-local", "target_agent": "deep-agent"},
            profiles={
                "fast-local": ResolvedModelProfile(
                    id="fast-local",
                    name="Fast Local",
                    provider="ollama",
                    endpoint=base_url,
                    model="qwen2.5:3b",
                    protocol="ollama",
                )
            },
        )
        adapter = DelegatorAgent(host.get_settings(), host)

        # Send 14 turns on dev-1; history is bounded to 20 messages (10 turns).
        for idx in range(14):
            await _collect_answer(
                adapter,
                TurnContext(agent_id="delegator", device_id="dev-1", session_key="s1", text=f"msg-{idx}"),
            )

        last_messages = recorded[-1]["messages"]
        # system + 20 history messages + current user = 22
        assert len(last_messages) == 22
        assert last_messages[1]["content"] == "msg-3"
        assert last_messages[-1]["content"] == "msg-13"

        # Different device has completely isolated history.
        await _collect_answer(
            adapter,
            TurnContext(agent_id="delegator", device_id="dev-2", session_key="s2", text="hello dev-2"),
        )
        dev2_messages = recorded[-1]["messages"]
        assert len(dev2_messages) == 2  # system + user only
        assert dev2_messages[1]["content"] == "hello dev-2"
    finally:
        await server.close()
        reset_config()


@pytest.mark.parametrize(
    ("exc_factory", "expected_code"),
    [
        (lambda: ConsultCycleError("cycle detected"), "consult_cycle"),
        (lambda: ConsultDepthError("max depth reached"), "consult_depth"),
        (lambda: ValueError("target unavailable"), "target_unavailable"),
    ],
)
async def test_delegator_handles_consult_errors_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
    expected_code: str,
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    observed_tool_results: list[dict[str, Any]] = []

    async def _failing_backend(*_args: Any, **_kwargs: Any) -> ConsultResult:
        raise exc_factory()

    def _openai_handler(body: dict[str, Any], call_idx: int) -> dict[str, Any]:
        if call_idx == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_err",
                                    "type": "function",
                                    "function": {
                                        "name": "delegate_to_agent",
                                        "arguments": json.dumps({"request": "Do something deep"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        tool_result = json.loads(body["messages"][-1]["content"])
        observed_tool_results.append(tool_result)
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": f"Handled error cleanly: {tool_result['code']}",
                    }
                }
            ]
        }

    server, base_url, _ = await _start_mock_openai_server(_openai_handler)
    try:
        host = _MockHost(
            settings={"model_profile": "fast-openai", "target_agent": "bad-target"},
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
            consult_handler=_failing_backend,
        )
        adapter = DelegatorAgent(host.get_settings(), host)
        reply = await _collect_answer(
            adapter,
            TurnContext(agent_id="delegator", device_id="dev-1", session_key="s1", text="Run deep task"),
        )
        assert observed_tool_results[0]["status"] == "error"
        assert observed_tool_results[0]["code"] == expected_code
        assert reply == f"Handled error cleanly: {expected_code}"
        assert host.announcements == []
    finally:
        await adapter.stop()
        await server.close()
        reset_config()


async def test_delegator_unconfigured_model_profile_and_target_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    # 1. Missing model_profile -> clear setup reply and unconfigured readiness.
    host_no_model = _MockHost(settings={})
    adapter = DelegatorAgent(host_no_model.get_settings(), host_no_model)
    assert (await adapter.readiness()).state == "unconfigured"
    reply = await _collect_answer(
        adapter,
        TurnContext(agent_id="delegator", device_id="dev-1", session_key="s1", text="Hello"),
    )
    assert "Configure its model profile in Settings" in reply

    # 2. Configured model_profile but missing target_agent -> readiness unconfigured,
    #    delegation tool returns missing_target_agent without crashing.
    observed_tool_results: list[dict[str, Any]] = []

    def _openai_handler(body: dict[str, Any], call_idx: int) -> dict[str, Any]:
        if call_idx == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_no_target",
                                    "type": "function",
                                    "function": {
                                        "name": "delegate_to_agent",
                                        "arguments": json.dumps({"request": "Analyze logs"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        tool_result = json.loads(body["messages"][-1]["content"])
        observed_tool_results.append(tool_result)
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Please configure a target agent in Settings first.",
                    }
                }
            ]
        }

    server, base_url, _ = await _start_mock_openai_server(_openai_handler)
    try:
        host_no_target = _MockHost(
            settings={"model_profile": "fast-openai", "target_agent": ""},
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
        )
        adapter2 = DelegatorAgent(host_no_target.get_settings(), host_no_target)
        r = await adapter2.readiness()
        assert r.state == "unconfigured"
        assert "target agent" in r.detail.lower()

        reply2 = await _collect_answer(
            adapter2,
            TurnContext(agent_id="delegator", device_id="dev-1", session_key="s1", text="Analyze logs"),
        )
        assert observed_tool_results[0]["status"] == "unconfigured"
        assert observed_tool_results[0]["code"] == "missing_target_agent"
        assert "target agent" in reply2.lower()
    finally:
        await server.close()
        reset_config()


async def test_delegator_binds_owner_granted_webhooks_and_client_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    def _openai_handler(body: dict[str, Any], call_idx: int) -> dict[str, Any]:
        if call_idx == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c_nav",
                                    "type": "function",
                                    "function": {
                                        "name": "ui_navigate",
                                        "arguments": json.dumps({"view": "settings"}),
                                    },
                                },
                                {
                                    "id": "c_hook",
                                    "type": "function",
                                    "function": {
                                        "name": "vauxr_webhook_invoke",
                                        "arguments": json.dumps({"action_id": "lights-on"}),
                                    },
                                },
                            ],
                        }
                    }
                ]
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Opened settings and triggered the lights webhook.",
                    }
                }
            ]
        }

    server, base_url, recorded = await _start_mock_openai_server(_openai_handler)
    try:
        host = _MockHost(
            settings={"model_profile": "fast-openai", "target_agent": "deep-agent"},
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
        )
        adapter = DelegatorAgent(host.get_settings(), host)
        caps = _FakeTurnCaps(
            hooks=(WebhookSummary(id="lights-on", name="Lights On"),),
            actions=(
                ClientActionSummary(
                    name="ui.navigate",
                    description="Navigate to a view.",
                    params_schema={
                        "type": "object",
                        "properties": {"view": {"type": "string"}},
                        "required": ["view"],
                    },
                ),
            ),
        )
        reply = await _collect_answer(
            adapter,
            TurnContext(
                agent_id="delegator",
                device_id="dev-1",
                session_key="s1",
                text="Open settings and turn on the lights.",
                capabilities=caps,
            ),
        )
        assert reply == "Opened settings and triggered the lights webhook."
        tool_names = {t["function"]["name"] for t in recorded[0]["tools"]}
        assert {"delegate_to_agent", "ui_navigate", "vauxr_webhooks_list", "vauxr_webhook_invoke"} <= tool_names
        assert caps.client.invoked == [("ui.navigate", {"view": "settings"})]
        assert caps.webhooks.invoked == ["lights-on"]
    finally:
        await server.close()
        reset_config()


@dataclass(frozen=True)
class _FakeDist:
    name: str = "vauxr"


@dataclass(frozen=True)
class _FakeEP:
    name: str
    payload: Any
    dist: _FakeDist = _FakeDist("vauxr")

    def load(self) -> Any:
        return self.payload


class _StubBackendAgent:
    sync_start_ready = True

    def __init__(self, release: asyncio.Event) -> None:
        self._release = release
        self.received_prompts: list[str] = []
        self._caps = AgentCapabilities(supports_streaming=True)

    @property
    def capabilities(self) -> AgentCapabilities:
        return self._caps

    async def start(self, host: Any) -> None:
        del host

    async def stop(self) -> None:
        pass

    async def readiness(self) -> ReadinessStatus:
        return ReadinessStatus(state="ready")

    async def create_pipecat_pipeline(self, ctx: PipecatSessionContext) -> Any:
        del ctx
        return None

    async def answer(self, turn_ctx: TurnContext) -> AsyncIterator[AgentDelta]:
        self.received_prompts.append(turn_ctx.text)
        await self._release.wait()
        yield AgentDelta(text=f"Deep answer: {turn_ctx.text}", is_final=True, run_id="deep-backend")


async def test_delegator_end_to_end_with_real_plugin_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Route to a registered target and deliver once, after the voice turn releases the device."""
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()

    release = asyncio.Event()
    backend = _StubBackendAgent(release)
    backend_manifest = PluginManifest(
        id="deep-backend",
        name="Deep Backend",
        version="1.0.0",
        capabilities=frozenset({"agent"}),
        min_vauxr_version="0.1.0",
    )

    def _ollama_handler(body: dict[str, Any], call_idx: int) -> dict[str, Any]:
        if call_idx == 1:
            return {
                "done": True,
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "delegate_to_agent",
                                "arguments": {"request": "Summarize project status"},
                            }
                        }
                    ],
                },
            }
        return {
            "done": True,
            "message": {"role": "assistant", "content": "Checking on that now."},
        }

    server, base_url, recorded = await _start_mock_ollama_server(_ollama_handler)
    played: list[str] = []
    playback_started = asyncio.Event()

    async def _synthesize(text: str, *, on_sample_rate, **kwargs: object) -> AsyncIterator[bytes]:
        played.append(text)
        playback_started.set()
        on_sample_rate(48000)
        yield b"\0\0"

    from tests.test_announce import FakeWs

    ws = FakeWs()
    entry = devices.register("dev-1", ws)
    devices.set_state(entry.id, "processing")
    active_voice = entry.abort_event = asyncio.Event()
    # A retained live peer can remain busy even when the device state is idle.
    activity = SimpleNamespace(state="output")
    session = SimpleNamespace(
        is_peer_live=lambda: True, _live_service=SimpleNamespace(device_activity=activity),
        _reply_active=lambda: False, _awaiting_reply=False, _turn_active=False,
    )
    monkeypatch.setitem(get_manager()._sessions, entry.id, session)
    monkeypatch.setattr(announcements, "synthesize", _synthesize)

    registered = agent_registry.Agent("backend-instance", "Project Agent", "deep-backend", False, "now")
    monkeypatch.setattr(
        agent_registry, "get_by_id", lambda agent_id: registered if agent_id == registered.id else None,
    )

    try:
        ProviderStore(tmp_path).save(
            "local-fast",
            {
                "name": "Local Fast",
                "provider": "ollama",
                "endpoint": base_url,
                "model": "qwen2.5:3b",
                "auth": "none",
            },
        )
        host = PluginHost(
            data_dir=tmp_path,
            entry_points_loader=lambda: [
                _FakeEP("delegator", plugin),
                _FakeEP(
                    "deep-backend",
                    lambda: PluginDescriptor(manifest=backend_manifest, factory=lambda _c, _h: backend),
                ),
            ],
        )
        await host.start()
        try:
            host.save_instance_settings(
                "delegator",
                "fast-instance",
                {"values": {"model_profile": "local-fast", "target_agent": registered.id}},
            )
            adapter = host.agent_registry["delegator"]
            reply = await _collect_answer(
                adapter,
                TurnContext(
                    agent_id="fast-instance",
                    device_id="dev-1",
                    session_key="s1",
                    text="Summarize project status",
                ),
            )
            assert reply == "Checking on that now."
            assert played == []

            release.set()
            async with asyncio.timeout(1):
                while entry.id not in announcements._announcement_queues:
                    await asyncio.sleep(0.005)
            assert backend.received_prompts == ["Summarize project status"]
            assert ws.binary == []
            assert entry.abort_event is active_voice and not active_voice.is_set()

            # Releasing the device turn alone is not sufficient while a warm
            # conversation still owns output.
            entry.abort_event = None
            devices.set_state(entry.id, "idle")
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(playback_started.wait(), timeout=0.05)
            assert ws.binary == []

            activity.state = "idle"
            await asyncio.wait_for(playback_started.wait(), 1)
            async with asyncio.timeout(1):
                while entry.id in announcements._announcement_queues:
                    await asyncio.sleep(0.005)
            assert ws.binary
            assert played == ["Deep answer: Summarize project status"]
            await _collect_answer(
                adapter,
                TurnContext(agent_id="fast-instance", device_id="dev-1", session_key="s1", text="Thanks"),
            )
            assert recorded[-1]["messages"][-3:] == [
                {"role": "assistant", "content": "Checking on that now."},
                {"role": "assistant", "content": "Deep answer: Summarize project status"},
                {"role": "user", "content": "Thanks"},
            ]
        finally:
            await host.stop()
    finally:
        await announcements.shutdown()
        devices.unregister(entry.id, ws)
        await server.close()
        reset_config()


@pytest.mark.parametrize("scenario", [
    "allowed", "not_allowed", "removed_while_queued", "revoked_while_queued",
    pytest.param("real_connector", marks=pytest.mark.skipif(
        not os.environ.get("VAUXR_CONNECTOR_DIR"), reason="requires built OpenClaw connector",
    )),
])
async def test_selected_delegator_consults_enrolled_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    from aiohttp.test_utils import TestClient

    from tests.auth_helpers import TRANSPORT_HEADERS, owner_headers
    from tests.test_announce import FakeWs
    from tests.test_integration import ack_body, deliver
    from vauxr.auth.service import get_store as get_auth_store
    from vauxr.plugins.http import PLUGIN_HOST
    from vauxr.provisioning.integration import Integration
    from vauxr.provisioning.lifecycle import Lifecycle
    from vauxr.server import APP_STATE, _cleanup, _startup, make_app
    from vauxr.speech.store import get_store as get_speech_store
    from vauxr.web.owner import OWNER

    origin = "https://owner.example"
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", origin)
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("REALTIME_ENABLED", "0")
    monkeypatch.setenv("OPENCLAW_URL", "")
    reset_config()
    agent_registry._reset_for_tests()

    def model(body: dict[str, Any], _index: int) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": "Checking now."}
        last = body["messages"][-1]
        if last["role"] == "user":
            text = last["content"]
            if text in {"Summarize project status", "check the weather there"}:
                message = {
                    "role": "assistant", "content": "",
                    "tool_calls": [{
                        "function": {
                            "name": "delegate_to_agent", "arguments": {"request": "Rewritten request"},
                        },
                    }],
                }
            elif text == "We’re visiting Japan.":
                message["content"] = "Kyoto is your destination."
            elif text == "I’m visiting Canada.":
                message["content"] = "Toronto is your destination."
            elif text == "Let’s stay near the station.":
                message["content"] = "Kyoto Station will be your base."
        return {"done": True, "message": message}

    llm, endpoint, recorded = await _start_mock_ollama_server(model)
    ProviderStore(tmp_path).save(
        "local-fast",
        {"name": "Local Fast", "provider": "ollama", "endpoint": endpoint, "model": "qwen2.5:3b", "auth": "none"},
    )
    played: list[str] = []

    async def synthesize(text: str, *, on_sample_rate: Callable[[int], None], **_kwargs: object
                         ) -> AsyncIterator[bytes]:
        played.append(text)
        on_sample_rate(48000)
        yield b"\0\0"

    monkeypatch.setattr(announcements, "synthesize", synthesize)
    app = make_app()
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    device_id = "dev-1" if scenario == "real_connector" else "delegator-test-device"
    device_ws = FakeWs()
    device = devices.register(device_id, device_ws)
    try:
        async with TestClient(TestServer(app)) as client:
            owner_headers(client)
            owner = app[OWNER]
            owner_session, _ = owner.login(client._owner_test_token)
            principal, _ = owner.session(owner_session)
            enrollment = Integration(get_auth_store(), origin)

            def enroll(index: int) -> dict[str, Any]:
                body, _, result = deliver((enrollment, lambda: principal), index)
                enrollment.execute("ack", ack_body(body, result))
                return result

            backing = enroll(1)
            other = enroll(2)
            selected_id = "fast-instance"
            agent_registry.register(agent_registry.Agent(selected_id, "Fast", "delegator", False, "now"))
            target_id = backing["agent_id"]
            speech = get_speech_store()
            ids = [selected_id] if scenario == "not_allowed" else [selected_id, target_id]
            speech.update({"available_agent_ids": ids, "agent_id": selected_id}, device_id)
            app[PLUGIN_HOST].save_instance_settings(
                "delegator",
                selected_id,
                {"values": {"model_profile": "local-fast", "target_agent": target_id}},
            )
            devices.set_state(device_id, "processing")
            voice_abort = device.abort_event = asyncio.Event()
            agent_server = app[APP_STATE].agent_server
            assert agent_registry.get_for_device(device_id).id == selected_id
            async with (
                client.ws_connect("/agent", headers=TRANSPORT_HEADERS) as peer,
                client.ws_connect("/agent", headers=TRANSPORT_HEADERS) as wrong_peer,
            ):
                for socket, integration in ((peer, backing), (wrong_peer, other)):
                    await socket.send_json({"type": "agent.auth", "token": integration["credential"]})
                    ready = await socket.receive_json(timeout=2)
                    assert ready["type"] == "agent.ready" and ready["agentId"] == integration["agent_id"]

                if scenario == "real_connector":
                    speech.update({"available_agent_ids": ids, "agent_id": selected_id}, "dev-2")
                    await _exercise_connector(peer, agent_server, tmp_path, played)
                    return

                acknowledged = asyncio.Event()
                immediate: list[str] = []
                listener = {
                    "on_delta": lambda _rid, text: immediate.append(text),
                    "on_end": lambda _rid: acknowledged.set(),
                    "on_error": lambda _rid, _message: acknowledged.set(),
                }
                agent_server.add_response_listener(device_id, listener)
                assert agent_server.send_transcript(device_id, "Summarize project status")
                await asyncio.wait_for(acknowledged.wait(), 5)
                assert immediate == ["Checking now."]
                if scenario == "not_allowed":
                    assert "target_unavailable" in json.dumps(recorded[-1]["messages"])
                    with pytest.raises(TimeoutError):
                        await peer.receive_json(timeout=0.05)
                    assert device_id not in announcements._announcement_queues
                    return

                bootstrap = await peer.receive_json(timeout=2)
                assert bootstrap["type"] == "agent.realtime.request" and bootstrap["operation"] == "bootstrap"

                async def respond(frame, result):
                    await peer.send_json({
                        "type": "agent.realtime.result", "requestId": frame["requestId"],
                        "deviceId": device_id, "result": result,
                    })

                await respond(bootstrap, {"messages": []})
                consult = await peer.receive_json(timeout=2)
                assert consult["operation"] == "consult" and consult["session"] == bootstrap["session"]
                assert consult["payload"] == {"request": "Summarize project status"}
                result = {"type": "agent.realtime.result", "requestId": consult["requestId"], "deviceId": device_id}
                await wrong_peer.send_json({**result, "result": {"text": "Wrong peer"}})
                assert (await wrong_peer.receive_json(timeout=2))["code"] == "FORBIDDEN"
                await peer.send_json({**result, "deviceId": "wrong-device", "result": {"text": "Wrong device"}})
                assert (await peer.receive_json(timeout=2))["code"] == "FORBIDDEN"
                await respond(consult, {"text": "The project is on track."})
                record = await peer.receive_json(timeout=2)
                assert record["operation"] == "record"
                assert [(f["role"], f["text"]) for f in record["payload"]["fragments"]] == [
                    ("assistant", "Checking now."),
                ]
                await respond(record, {"recorded": 1})
                release = await peer.receive_json(timeout=2)
                assert release["operation"] == "release"
                await respond(release, {"released": True})
                async with asyncio.timeout(2):
                    while device_id not in announcements._announcement_queues:
                        await asyncio.sleep(0.005)
                assert agent_server.get_response_listener(device_id) is listener
                assert agent_registry.get_for_device(device_id).id == selected_id
                assert immediate == ["Checking now."] and not played and not device_ws.binary
                assert device.abort_event is voice_abort and not voice_abort.is_set()

                # A connector's later yielded result can use the normal
                # announcement path but only for its admitted device and route.
                push = {"type": "agent.followup", "deviceId": device_id,
                        "idempotencyKey": "later", "text": "Background update"}
                await wrong_peer.send_json(push)
                assert (await wrong_peer.receive_json(timeout=2))["reason"] == "inactive_route"
                await peer.send_json(push)
                assert (await peer.receive_json(timeout=2))["reason"] == "unauthenticated_device"

                device.abort_event = None
                devices.set_state(device_id, "idle")
                if scenario == "removed_while_queued":
                    speech.update({"available_agent_ids": [selected_id]}, device_id)
                elif scenario == "revoked_while_queued":
                    Lifecycle(get_auth_store(), origin).execute("revoke", {
                        "operation_id": "d" * 32, "role": "integration", "subject": target_id,
                    }, lambda: principal)
                async with asyncio.timeout(2):
                    while device_id in announcements._announcement_queues:
                        await asyncio.sleep(0.005)
                assert played == (["The project is on track."] if scenario == "allowed" else [])
    finally:
        await announcements.shutdown()
        devices.unregister(device_id, device_ws)
        await llm.close()
        agent_registry._reset_for_tests()
        reset_config()



async def _exercise_connector(peer, agent_server, tmp_path: Path, played: list[str]) -> None:
    store = tmp_path / "connector"
    store.mkdir()
    connector = await asyncio.create_subprocess_exec(
        "node", str(Path(__file__).with_name("fixtures") / "delegator-connector.mjs"),
        os.environ["VAUXR_CONNECTOR_DIR"], str(store),
        env={**os.environ, "OPENCLAW_STATE_DIR": str(store)},
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    events = asyncio.Queue()

    async def send(frame):
        connector.stdin.write((json.dumps(frame) + "\n").encode())
        await connector.stdin.drain()

    async def from_vauxr():
        async for message in peer:
            await send(message.json())

    async def from_connector():
        while raw := await connector.stdout.readline():
            frame = json.loads(raw)
            if "event" in frame:
                await events.put(frame)
            else:
                await peer.send_json(frame)

    async def speak(device, text):
        reply = []
        done = asyncio.Event()
        agent_server.add_response_listener(device, {
            "on_delta": lambda _, delta: reply.append(delta),
            "on_end": lambda _: done.set(),
            "on_error": lambda *_: done.set(),
        })
        assert agent_server.send_transcript(device, text)
        await done.wait()
        return "".join(reply)

    relay = [asyncio.create_task(from_vauxr()), asyncio.create_task(from_connector())]
    try:
        async with asyncio.timeout(12):
            assert await speak("dev-1", "We’re visiting Japan.") == "Kyoto is your destination."
            assert await events.get() == {"event": "record-waiting"}
            assert await speak("dev-2", "I’m visiting Canada.") == "Toronto is your destination."
            assert await speak("dev-1", "Let’s stay near the station.") == "Kyoto Station will be your base."
            assert await speak("dev-1", "check the weather there") == "Checking now."
            agent_server.remove_response_listener("dev-1")
            assert events.empty(), "The acknowledgment must not wait for the record; dispatch must"
            await send({"unblock": True})
            assert await events.get() == {"event": "inference", "input": [
                ["user", "We’re visiting Japan."],
                ["assistant", "Kyoto is your destination."],
                ["user", "Let’s stay near the station."],
                ["assistant", "Kyoto Station will be your base."],
                ["user", "check the weather there"],
            ]}
            assert await events.get() == {"event": "finished", "messages": [
                ["user", "We’re visiting Japan."],
                ["assistant", "Kyoto is your destination."],
                ["user", "Let’s stay near the station."],
                ["assistant", "Kyoto Station will be your base."],
                ["user", "check the weather there"],
                ["assistant", "Checking now."],
            ]}
            assert not played, "A yield-only backend must not produce a second spoken reply"
    finally:
        for task in relay:
            task.cancel()
        await asyncio.gather(*relay, return_exceptions=True)
        if connector.returncode is None:
            connector.terminate()
        await connector.wait()


async def test_agent_server_send_transcript_populates_human_and_device_metadata_for_delegator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AgentServer.send_transcript() populates TurnContext.human and device_display_name."""
    from types import SimpleNamespace

    from vauxr.agents import registry as agent_registry
    from vauxr.agents.server import AgentServer
    from vauxr.devices.config import save_device_configs
    from vauxr.humans import identifier as human_identifier
    from vauxr.humans import store as human_store
    from vauxr.plugins import host as plugin_host_mod
    from vauxr.speech.store import get_store as get_speech_store

    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    reset_config()
    agent_registry.load()

    def _openai_handler(_body: dict[str, Any], _call_index: int) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Hi Alex!",
                    }
                }
            ]
        }

    server, base_url, recorded = await _start_mock_openai_server(_openai_handler)
    try:
        save_device_configs(str(tmp_path), {"dev-voice-1": {"name": "Living Room Speaker"}})

        fake_state = SimpleNamespace(
            agent_payload=lambda: {
                "human": {"id": "h-1", "name": "Alex", "confidence": 0.95, "sticky": False},
                "active_humans": [
                    {"id": "h-1", "name": "Alex", "last_heard_at": "2026-12-28T10:00:00Z", "confidence": 0.95},
                    {"id": "h-2", "name": "Sam", "last_heard_at": "2026-12-28T09:59:00Z", "confidence": 0.9},
                ],
            }
        )
        fake_identifier = SimpleNamespace(get_state=lambda _device_id: fake_state)
        monkeypatch.setattr(human_identifier, "get_human_identifier", lambda: fake_identifier)
        monkeypatch.setattr(human_store, "has_enrolled_humans", lambda: True)

        host = _MockHost(
            settings={
                "model_profile": "fast-openai",
                "target_agent": "deep-agent",
                "system_prompt": "Be concise.",
            },
            profiles={
                "fast-openai": ResolvedModelProfile(
                    id="fast-openai",
                    name="Fast OpenAI",
                    provider="openai",
                    endpoint=base_url,
                    model="gpt-5-mini",
                    api_key="test-key",
                    protocol="openai",
                )
            },
        )
        adapter = DelegatorAgent(host.get_settings(), host)

        captured_turn: list[TurnContext] = []
        original_answer = adapter.answer

        async def _spy_answer(turn_ctx: TurnContext):
            captured_turn.append(turn_ctx)
            async for delta in original_answer(turn_ctx):
                yield delta

        adapter.answer = _spy_answer  # type: ignore[method-assign]
        fake_host = SimpleNamespace(
            resolve_agent_plugin=lambda agent_type: (
                ("agent", "delegator", adapter) if agent_type == "delegator" else None
            ),
            agent_type_owner=lambda agent_type: (
                ("agent", "delegator") if agent_type == "delegator" else None
            ),
            create_turn_capabilities=lambda *_a, **_kw: None,
        )
        monkeypatch.setattr(plugin_host_mod, "get_default_host", lambda: fake_host)

        delegator_agent = agent_registry.Agent("fast-1", "Fast", "delegator", False, "now")
        agent_registry.register(delegator_agent)
        get_speech_store().update(
            {"available_agent_ids": [delegator_agent.id], "agent_id": delegator_agent.id},
            "dev-voice-1",
        )

        agent_server = AgentServer()
        done = asyncio.Event()
        replies: list[str] = []
        errors: list[str] = []
        agent_server.add_response_listener(
            "dev-voice-1",
            {
                "on_delta": lambda _rid, text: replies.append(text),
                "on_end": lambda _rid: done.set(),
                "on_error": lambda _rid, msg: (errors.append(msg), done.set()),
            },
        )

        assert agent_server.send_transcript("dev-voice-1", "Who is speaking?")
        await asyncio.wait_for(done.wait(), timeout=5)
        assert not errors
        assert replies == ["Hi Alex!"]
        assert len(captured_turn) == 1
        assert captured_turn[0].device_display_name == "Living Room Speaker"
        assert captured_turn[0].human == HumanContext(
            human={"id": "h-1", "name": "Alex", "confidence": 0.95, "sticky": False},
            active_humans=(
                {"id": "h-1", "name": "Alex", "last_heard_at": "2026-12-28T10:00:00Z", "confidence": 0.95},
                {"id": "h-2", "name": "Sam", "last_heard_at": "2026-12-28T09:59:00Z", "confidence": 0.9},
            ),
        )

        assert len(recorded) == 1
        system_content = recorded[0]["messages"][0]["content"]
        assert '"device_display_name": "Living Room Speaker"' in system_content
        assert '"speaker": {"name": "Alex", "id": "h-1"}' in system_content
        assert '"active_humans": [{"name": "Alex", "id": "h-1"}, {"name": "Sam", "id": "h-2"}]' in system_content
        assert recorded[0]["messages"][-1] == {"role": "user", "content": "Who is speaking?"}
    finally:
        await server.close()
        reset_config()
