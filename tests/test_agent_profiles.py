"""Persisted profile selection through owner APIs and the real Ollama transport."""
import json
from contextlib import aclosing

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.auth_helpers import owner_headers
from vauxr.agents import registry
from vauxr.config import reset_config
from vauxr.plugins.host import get_default_host
from vauxr.plugins.sdk import TurnContext
from vauxr.settings.providers import ProviderStore
from vauxr.web.server import make_http_app


async def _answer_support(device_id: str, text: str) -> str:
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


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    reset_config()
    registry._reset_for_tests()
    registry.ensure_support()
    yield
    reset_config()
    registry._reset_for_tests()


async def test_profile_api_persistence_and_runtime_transport(tmp_path):
    calls = []

    async def show(request):
        calls.append(("show", await request.json()))
        return web.json_response({"details": {}})

    async def chat(request):
        calls.append(("chat", await request.json()))
        return web.json_response({"done": True, "message": {"content": "Profile transport answer"}})

    runtime = web.Application()
    runtime.router.add_post("/base/api/show", show)
    runtime.router.add_post("/base/api/chat", chat)
    async with TestServer(runtime) as transport, TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        body = {
            "name": "Local fixture",
            "provider": "ollama",
            "endpoint": str(transport.make_url("/base")),
            "model": "fixture-first",
            "auth": "none",
        }
        profile_path = "/api/settings/providers/profiles/local"
        assert (await client.put(profile_path, headers=headers, json=body)).status == 200
        agent = await (
            await client.post(
                "/api/agents",
                headers=headers,
                json={"definition_id": "vauxr-support", "name": "Support Copy"},
            )
        ).json()
        assert agent["type"] == "vauxr-support"
        path = f"/api/agents/{agent['id']}/runtime"
        no_csrf = {k: v for k, v in headers.items() if k.lower() != "x-csrf-token"}
        assert (await client.post(path, headers=no_csrf, json={"profile_id": "local"})).status == 403
        assert (await client.post(path, headers=headers, json={"profile_id": "missing"})).status == 400
        assert (
            await client.post(
                path, headers=headers, json={"profile_id": "local", "api_key": "must-not-save"}
            )
        ).status == 400
        result = await (await client.post(path, headers=headers, json={"profile_id": "local"})).json()
        assert result == {"profile_id": "local", "status": "configured"}
        assert json.loads((tmp_path / "local-agent-models.json").read_text()) == {
            agent["id"]: {"profile_id": "local"}
        }
        registry.load()
        assert registry.get_by_id(agent["id"]).name == "Support Copy"
        assert (
            await client.post("/api/agents/vauxr-support/runtime", headers=headers, json={"profile_id": "local"})
        ).status == 200
        alias = await (await client.get("/api/agents/vauxr-support/runtime", headers=headers)).json()
        assert alias == {"profile_id": "local", "status": "configured"}
        assert await _answer_support("support-browser", "Hi") == "Profile transport answer"
        assert calls[-1][1]["model"] == "fixture-first"
        # Deny-by-default: no webhooks or undeclared client actions are exposed as tools.
        assert "tools" not in calls[-1][1]
        assert (
            await client.put(profile_path, headers=headers, json={**body, "model": "fixture-second"})
        ).status == 200
        assert await _answer_support("support-browser", "Again") == "Profile transport answer"
        assert calls[-1][1]["model"] == "fixture-second"
        direct = {"provider": "ollama", "endpoint": "http://127.0.0.1:11434", "model": "legacy"}
        assert (await client.post(path, headers=headers, json=direct)).status == 200
        assert await (await client.get(path, headers=headers)).json() == {**direct, "status": "configured"}


async def test_unsupported_and_missing_credentials_never_request_or_disclose(tmp_path, monkeypatch, caplog):
    store = ProviderStore(tmp_path)
    profile = {
        "name": "API fixture",
        "provider": "anthropic",
        "endpoint": "https://api.anthropic.com",
        "model": "fixture-model",
        "auth": "inline",
        "credential": "private-fixture-canary",
    }
    store.save("api", profile)

    def forbidden(*args, **kwargs):
        pytest.fail("Unsupported profile must never create a model transport")

    monkeypatch.setattr(aiohttp, "ClientSession", forbidden)
    async with TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        path = "/api/agents/vauxr-support/runtime"
        response = await client.post(path, headers=headers, json={"profile_id": "api"})
        assert response.status == 200
        assert await response.json() == {"profile_id": "api", "status": "unsupported"}
        assert "private-fixture-canary" not in await (await client.get(path, headers=headers)).text()
        assert "unsupported" in await _answer_support("browser", "Hello")
        store.save("api", {k: v for k, v in profile.items() if k != "credential"} | {"clear_credential": True})
        assert (await (await client.get(path, headers=headers)).json())["status"] == "setup_needed"
        assert "unsupported" in await _answer_support("browser", "Hello")
        assert "private-fixture-canary" not in caplog.text
