"""Focused tests for the generic Fast Delegating Front-End LangChain agent."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.auth_helpers import owner_headers
from vauxr.agents import langchain, registry
from vauxr.agents.server import AgentServer
from vauxr.config import reset_config
from vauxr.config_files import update_json
from vauxr.settings.providers import ProviderStore
from vauxr.web.server import make_http_app


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCLAW_URL", "")
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    reset_config()
    registry._reset_for_tests()
    langchain._reset_for_tests()
    yield
    langchain._reset_for_tests()
    registry._reset_for_tests()
    reset_config()


def _register_openclaw(agent_id: str = "backend-1", name: str = "Backend Agent") -> registry.Agent:
    agent = registry.Agent(agent_id, name, "openclaw", False, "2026-01-01T00:00:00Z", integration=False)
    registry.register(agent)
    return agent


def _register_fast_delegate(
    tmp_path,
    *,
    agent_id: str = "fast-1",
    target_agent_id: str = "backend-1",
    instructions: str = "",
    endpoint: str = "http://127.0.0.1:11434",
    model: str = "fast-local",
) -> registry.Agent:
    agent = registry.Agent(
        agent_id,
        "Fast Front-End",
        "langchain",
        False,
        "2026-01-01T00:00:00Z",
        definition_id="fast-delegate",
    )
    registry.register(agent)
    registry.activate(agent.id)
    config = {
        "provider": "ollama",
        "endpoint": endpoint,
        "model": model,
        "target_agent_id": target_agent_id,
        "instructions": instructions,
    }
    update_json(tmp_path / "local-agent-models.json", lambda current: {**current, agent.id: config})
    return agent


async def test_fast_local_turn_mirrors_to_backend_without_consult(tmp_path, unused_tcp_port):
    operations: list[tuple[str, str, str, dict]] = []
    model_requests: list[dict] = []

    async def show(_):
        return web.json_response({"details": {}})

    async def chat(request):
        body = await request.json()
        model_requests.append(body)
        return web.json_response(
            {"done": True, "message": {"role": "assistant", "content": "Hey there! Doing great."}}
        )

    app = web.Application()
    app.router.add_post("/api/show", show)
    app.router.add_post("/api/chat", chat)

    class FakeServer:
        async def realtime_request(self, agent_id, device_id, session, operation, payload=None, **kwargs):
            operations.append((agent_id, device_id, operation, payload or {}))
            if operation == "bootstrap":
                return {"instructions": "", "messages": []}
            if operation == "record":
                return {"recorded": len((payload or {}).get("fragments", []))}
            raise AssertionError(f"Unexpected operation: {operation}")

    _register_openclaw("backend-1")
    agent = _register_fast_delegate(
        tmp_path,
        endpoint=f"http://127.0.0.1:{unused_tcp_port}",
    )

    async with TestServer(app, port=unused_tcp_port):
        reply = await langchain.answer(
            agent.id,
            "dev-1",
            "Hey, how is it going?",
            agent_server=FakeServer(),  # type: ignore[arg-type]
        )

    assert reply == "Hey there! Doing great."
    assert [op for _, _, op, _ in operations] == ["bootstrap", "record"]
    assert not any(op == "consult" for _, _, op, _ in operations)
    fragments = operations[1][3]["fragments"]
    assert [(f["role"], f["text"], f["delivered"]) for f in fragments] == [
        ("user", "Hey, how is it going?", True),
        ("assistant", "Hey there! Doing great.", True),
    ]
    assert len({f["id"] for f in fragments}) == 2
    assert {t["function"]["name"] for t in model_requests[0]["tools"]} == {"consult_backend"}


async def test_delegated_turn_passes_speaker_identity_and_avoids_duplicate_record(tmp_path, unused_tcp_port):
    operations: list[tuple[str, dict, object, object]] = []
    model_calls = 0

    async def show(_):
        return web.json_response({"details": {}})

    async def chat(request):
        nonlocal model_calls
        body = await request.json()
        model_calls += 1
        if model_calls == 1:
            assert "speaker=Speaker One" in body["messages"][0]["content"]
            return web.json_response(
                {
                    "done": True,
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "consult_backend",
                                    "arguments": {"request": "Turn on the porch light"},
                                }
                            }
                        ],
                    },
                }
            )
        tool_payload = json.loads(body["messages"][-1]["content"])
        assert tool_payload == {"reply": "The porch light is now on."}
        return web.json_response(
            {"done": True, "message": {"role": "assistant", "content": "Done, the porch light is on."}}
        )

    app = web.Application()
    app.router.add_post("/api/show", show)
    app.router.add_post("/api/chat", chat)

    class FakeServer:
        async def realtime_request(
            self,
            agent_id,
            device_id,
            session,
            operation,
            payload=None,
            *,
            timeout=30,
            human=None,
            active_humans=None,
        ):
            operations.append((operation, payload or {}, human, active_humans))
            if operation == "bootstrap":
                return {"instructions": "Keep answers brief.", "messages": []}
            if operation == "consult":
                return {"text": "The porch light is now on."}
            raise AssertionError(f"Duplicate record should not be called after consult: {operation}")

    _register_openclaw("backend-1")
    agent = _register_fast_delegate(
        tmp_path,
        endpoint=f"http://127.0.0.1:{unused_tcp_port}",
    )

    speaker = {"id": "human-1", "name": "Speaker One", "confidence": 0.95}
    active_speakers = [speaker]
    async with TestServer(app, port=unused_tcp_port):
        reply = await langchain.answer(
            agent.id,
            "dev-1",
            "Turn on the porch light",
            agent_server=FakeServer(),  # type: ignore[arg-type]
            human=speaker,
            active_humans=active_speakers,
        )

    assert reply == "Done, the porch light is on."
    assert [op for op, _, _, _ in operations] == ["bootstrap", "consult"]
    consult_op = operations[1]
    assert consult_op[1] == {"request": "Turn on the porch light"}
    assert consult_op[2] == speaker
    assert consult_op[3] == active_speakers


async def test_bootstrap_hydrates_context_and_history_on_first_turn_only(tmp_path, unused_tcp_port):
    operations: list[str] = []
    captured_messages: list[list[dict]] = []

    async def show(_):
        return web.json_response({"details": {}})

    async def chat(request):
        body = await request.json()
        captured_messages.append(body["messages"])
        return web.json_response({"done": True, "message": {"role": "assistant", "content": "Got it!"}})

    app = web.Application()
    app.router.add_post("/api/show", show)
    app.router.add_post("/api/chat", chat)

    class FakeServer:
        async def realtime_request(self, agent_id, device_id, session, operation, payload=None, **kwargs):
            operations.append(operation)
            if operation == "bootstrap":
                return {
                    "instructions": "Remember the kitchen timer is set for 5 minutes.",
                    "messages": [
                        {"role": "developer", "content": "Session note: evening mode."},
                        {"role": "user", "content": "Earlier question"},
                        {"role": "assistant", "content": "Earlier answer"},
                    ],
                }
            return {"recorded": 2}

    _register_openclaw("backend-1")
    agent = _register_fast_delegate(
        tmp_path,
        endpoint=f"http://127.0.0.1:{unused_tcp_port}",
        instructions="Custom fast persona.",
    )
    server = FakeServer()

    async with TestServer(app, port=unused_tcp_port):
        await langchain.answer(
            agent.id, "dev-1", "First turn", agent_server=server  # type: ignore[arg-type]
        )
        await langchain.answer(
            agent.id, "dev-1", "Second turn", agent_server=server  # type: ignore[arg-type]
        )

    assert operations == ["bootstrap", "record", "record"]
    first_system = captured_messages[0][0]["content"]
    assert "Custom fast persona." in first_system
    assert "Remember the kitchen timer is set for 5 minutes." in first_system
    assert "Session note: evening mode." in first_system
    assert captured_messages[0][1:4] == [
        {"role": "user", "content": "Earlier question"},
        {"role": "assistant", "content": "Earlier answer"},
        {"role": "user", "content": "First turn"},
    ]
    assert captured_messages[1][-3:] == [
        {"role": "user", "content": "First turn"},
        {"role": "assistant", "content": "Got it!"},
        {"role": "user", "content": "Second turn"},
    ]


async def test_graceful_fallback_when_target_backend_offline(tmp_path, unused_tcp_port):
    model_calls = 0

    async def show(_):
        return web.json_response({"details": {}})

    async def chat(request):
        nonlocal model_calls
        body = await request.json()
        model_calls += 1
        if model_calls == 1:
            return web.json_response(
                {
                    "done": True,
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "consult_backend",
                                    "arguments": {"request": "Check status"},
                                }
                            }
                        ],
                    },
                }
            )
        tool_result = json.loads(body["messages"][-1]["content"])
        assert "offline" in tool_result["error"].lower()
        return web.json_response(
            {
                "done": True,
                "message": {"role": "assistant", "content": "The backend is offline right now."},
            }
        )

    app = web.Application()
    app.router.add_post("/api/show", show)
    app.router.add_post("/api/chat", chat)

    class OfflineServer:
        async def realtime_request(self, *args, **kwargs):
            raise RuntimeError("Selected Agent is not connected")

    _register_openclaw("backend-1")
    agent = _register_fast_delegate(tmp_path, endpoint=f"http://127.0.0.1:{unused_tcp_port}")

    async with TestServer(app, port=unused_tcp_port):
        reply = await langchain.answer(
            agent.id,
            "dev-1",
            "Check status",
            agent_server=OfflineServer(),  # type: ignore[arg-type]
        )

    assert reply == "The backend is offline right now."


async def test_fast_delegate_api_validation_openai_profile_and_runtime_preservation(tmp_path, unused_tcp_port):
    openai_calls: list[dict] = []

    async def completions(request):
        assert request.headers["Authorization"] == "Bearer test-openai-key"
        body = await request.json()
        openai_calls.append(body)
        if len(openai_calls) == 1:
            return web.json_response(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "consult_backend",
                                            "arguments": json.dumps({"request": "Check calendar"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            )
        assert body["messages"][-1]["role"] == "tool"
        assert body["messages"][-1]["tool_call_id"] == "call_1"
        return web.json_response(
            {"choices": [{"message": {"role": "assistant", "content": "You have no meetings today."}}]}
        )

    openai_app = web.Application()
    openai_app.router.add_post("/v1/chat/completions", completions)

    _register_openclaw("backend-1", "Primary Backend")
    store = ProviderStore(tmp_path)
    store.save(
        "fast-openai",
        {
            "name": "Fast OpenAI",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "model": "gpt-4o-mini",
            "auth": "inline",
            "credential": "test-openai-key",
        },
    )

    async with TestClient(TestServer(make_http_app())) as client:
        headers = owner_headers(client)
        listing = await (await client.get("/api/local-agents", headers=headers)).json()
        assert any(row["id"] == "fast-delegate" for row in listing["definitions"])

        # Reject invalid target_agent_id on creation
        bad_create = await client.post(
            "/api/local-agents",
            headers=headers,
            json={"definition_id": "fast-delegate", "name": "Bad Target", "target_agent_id": "missing"},
        )
        assert bad_create.status == 400

        created_resp = await client.post(
            "/api/local-agents",
            headers=headers,
            json={"definition_id": "fast-delegate", "name": "Fast Front-End"},
        )
        assert created_resp.status == 201
        agent = await created_resp.json()
        assert agent["definition_id"] == "fast-delegate"
        runtime_url = f"/api/local-agents/{agent['id']}/runtime"

        # Reject self as target_agent_id
        self_target = await client.post(
            runtime_url,
            headers=headers,
            json={"profile_id": "fast-openai", "target_agent_id": agent["id"]},
        )
        assert self_target.status == 400

        # Save OpenAI profile + target + custom instructions
        saved = await client.post(
            runtime_url,
            headers=headers,
            json={
                "profile_id": "fast-openai",
                "target_agent_id": "backend-1",
                "instructions": "Be brief and friendly.",
            },
        )
        assert saved.status == 200
        view = await saved.json()
        assert view == {
            "profile_id": "fast-openai",
            "status": "configured",
            "target_agent_id": "backend-1",
            "instructions": "Be brief and friendly.",
            "allow_openai": True,
        }

        # Updating only profile_id preserves target_agent_id and instructions
        updated = await client.post(runtime_url, headers=headers, json={"profile_id": "fast-openai"})
        assert updated.status == 200
        assert await updated.json() == view

    # Exercise OpenAI Chat Completions transport with consult_backend tool call
    from vauxr.settings import providers

    orig_resolve = providers.resolve_profile

    def resolve_local(profile_id: str, directory=None):
        resolved = orig_resolve(profile_id, directory)
        return {**resolved, "endpoint": f"http://127.0.0.1:{unused_tcp_port}"}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(providers, "resolve_profile", resolve_local)
    try:
        class FakeServer:
            async def realtime_request(self, agent_id, device_id, session, operation, payload=None, **kwargs):
                if operation == "bootstrap":
                    return {"instructions": "", "messages": []}
                if operation == "consult":
                    return {"text": "No meetings scheduled today."}
                raise AssertionError(f"Unexpected op: {operation}")

        async with TestServer(openai_app, port=unused_tcp_port):
            reply = await langchain.answer(
                agent["id"],
                "dev-1",
                "Any meetings today?",
                agent_server=FakeServer(),  # type: ignore[arg-type]
            )
        assert reply == "You have no meetings today."
        assert len(openai_calls) == 2
    finally:
        monkeypatch.undo()


async def test_agent_server_authorizes_realtime_request_only_for_configured_target(tmp_path, monkeypatch):
    _register_openclaw("backend-1")
    _register_openclaw("backend-other")
    _register_fast_delegate(tmp_path, target_agent_id="backend-1")

    server = AgentServer()
    sent_frames: list[dict] = []

    class FakeWS:
        closed = False

        async def send_str(self, raw: str) -> None:
            frame = json.loads(raw)
            sent_frames.append(frame)
            req_id = frame["requestId"]
            _, _, future = server._realtime_requests[req_id]
            future.set_result({"text": "ok"})

    monkeypatch.setattr("vauxr.agents.server.current", lambda _p: True)
    conn_one = SimpleNamespace(ws=FakeWS(), principal=object())
    conn_other = SimpleNamespace(ws=FakeWS(), principal=object())
    server._connections["backend-1"] = conn_one  # type: ignore[assignment]
    server._connections["backend-other"] = conn_other  # type: ignore[assignment]

    result = await server.realtime_request(
        "backend-1",
        "dev-1",
        "sess-1",
        "consult",
        {"request": "Hello"},
        human={"id": "h1", "name": "Speaker A"},
        active_humans=[{"id": "h1", "name": "Speaker A"}],
    )
    assert result == {"text": "ok"}
    assert sent_frames[0]["operation"] == "consult"
    assert sent_frames[0]["human"] == {"id": "h1", "name": "Speaker A"}

    with pytest.raises(RuntimeError, match="not connected"):
        await server.realtime_request("backend-other", "dev-1", "sess-1", "consult", {"request": "Nope"})
