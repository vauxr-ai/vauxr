"""Browser agent selection and transport regressions through production handlers."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests import test_agent_voice
from tests.auth_helpers import owner_headers, seed
from vauxr.agents import registry as agents
from vauxr.agents.server import AgentServer, _Connection
from vauxr.auth.policy import Role
from vauxr.auth.service import authenticate, get_store
from vauxr.speech.store import SpeechStore
from vauxr.web.server import make_http_app


@pytest.fixture
async def portal(tmp_path, monkeypatch):
    store, first, second = await test_agent_voice.voice.__wrapped__(tmp_path, monkeypatch)
    import vauxr.web.voice_assistant as http
    monkeypatch.setattr(http, "speech_store", lambda: store)
    for identity in ("B1", "B2", "physical"):
        seed(identity + "-secret", Role.DEVICE, identity)
    seed("agent-secret", Role.INTEGRATION, first.id)
    # Durable enrollment kind is required in addition to a valid device credential.
    get_store().lifecycle = {"version": 1, "operations": {}, "blocked": [], "bindings": {
        identity: {"kind": "physical" if identity == "physical" else "browser", "public_key": "ab" * 32}
        for identity in ("B1", "B2", "physical")}, "recovery": {}}
    get_store().replace(get_store().records)
    async with TestClient(TestServer(make_http_app())) as client:
        headers = {**owner_headers(client), "X-Vauxr-Browser": "B1-secret"}
        yield client, headers, store, first, second


async def post(portal, action, body):
    client, headers, *_ = portal
    return await client.post("/api/companion/" + action, headers=headers, json=body)


async def test_existing_settings_rename_persists(portal):
    client, headers, _, first, _ = portal
    response = await client.patch(f"/api/agents/{first.id}", headers=headers, json={"name": "Changed"})
    assert response.status == 200
    agents._reset_for_tests()
    assert agents.get_by_id(first.id).name == "Changed"
    assert agents.get_active().id == first.id


async def test_auth_owner_browser_kind_identity_csrf_and_cross_browser(portal):
    client, headers, _, first, _ = portal
    selection = {"browser_id": "B1", "agent_id": first.id}
    for patch, body, expected in [
        ({"Cookie": ""}, selection, 401),
        ({"X-CSRF-Token": "wrong"}, selection, 403),
        ({"X-Vauxr-Browser": ""}, selection, 403),
        ({"X-Vauxr-Browser": "agent-secret"}, selection, 403),
        ({"X-Vauxr-Browser": "physical-secret"}, selection, 403),
        ({"X-Vauxr-Browser": "B2-secret"}, selection, 409),
        ({"Origin": "https://elsewhere.example"}, selection, 403),
    ]:
        response = await client.post("/api/companion/select", headers={**headers, **patch}, json=body)
        assert response.status == expected


async def test_selector_persistence_isolation_and_conflict(portal):
    _, _, store, first, second = portal
    store.record_capabilities("B1", ["ws", "webrtc"])
    assert (await post(portal, "select", {"browser_id": "B1", "agent_id": second.id})).status == 200
    restored = SpeechStore(store.path.parent, ())
    assert restored.assignments == {"B1": second.id}
    assert agents.get_for_device("physical").id == first.id
    assert agents.get_for_device("B2").id == first.id
    store.update({"enabled_modes": ["realtime"], "default_mode": "realtime"}, agent_id=first.id)
    store.update({"mode": "standard"}, "B1")
    assert (await post(portal, "select", {"browser_id": "B1", "agent_id": first.id})).status == 409
    assert store.assignments["B1"] == second.id
    store.update({"realtime_output_gain_db": 0}, "B1")
    assert (await post(portal, "select", {
        "browser_id": "B1", "agent_id": first.id, "inherit_if_incompatible": True,
    })).status == 200
    restored = SpeechStore(store.path.parent, ())
    assert restored.assignments == {"B1": first.id}
    assert restored.devices["B1"] == {"realtime_output_gain_db": 0}
    assert restored.voice_settings("B1")["mode"] == "live"


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/api/companion/context"),
    ("POST", "/api/companion/events"),
    ("POST", "/api/companion/ack"),
    ("GET", "/api/interface"),
    ("POST", "/api/interface"),
    ("POST", "/api/interface/preview"),
])
async def test_removed_browser_operations(portal, method, path):
    client, headers, *_ = portal
    response = await client.request(method, path, headers=headers, json={"browser_id": "B1"})
    if path.startswith("/api/interface"):
        # Unmatched mutating API requests may hit the transport auth fallback.
        assert path not in {route.resource.canonical for route in client.app.router.routes()}
        assert response.status in (401, 404, 405)
    else:
        assert response.status == 404


async def test_browser_dispatch_does_not_add_page_context(portal):
    _, _, _, first, _ = portal
    server = AgentServer()
    conn = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock()))
    conn.principal = authenticate("agent-secret")
    conn.agent = first
    server._connections[first.id] = conn
    assert server.send_transcript("B1", "Hello")
    await asyncio.sleep(0)
    frame = json.loads(conn.ws.send_str.call_args.args[0])
    assert frame["deviceId"] == "B1"
    assert frame["text"] == "Hello"
    assert "uiContext" not in frame
    for operation, payload in (("bootstrap", {}), ("consult", {"request": "Explain"})):
        task = asyncio.create_task(server.realtime_request(first.id, "B1", "session", operation, payload))
        await asyncio.sleep(0)
        frame = json.loads(conn.ws.send_str.call_args.args[0])
        assert frame["payload"] == payload
        reply = {"messages": []}
        await server._handle_authenticated_message(conn, {"type": "agent.realtime.result",
            "requestId": frame["requestId"], "deviceId": "B2", "result": reply})
        assert not task.done()
        await server._handle_authenticated_message(conn, {"type": "agent.realtime.result",
            "requestId": frame["requestId"], "deviceId": "B1", "result": reply})
        assert await task == reply


async def test_selection_rejects_duplicate_keys_and_queries(portal):
    client, headers, _, first, _ = portal
    response = await client.post("/api/companion/select",
        headers={**headers, "Content-Type": "application/json"},
        data='{"browser_id":"B1","browser_id":"B1","agent_id":"example"}')
    assert response.status == 409
    response = await client.post("/api/companion/select?private=value", headers=headers,
                                 json={"browser_id": "B1", "agent_id": first.id})
    assert response.status == 409
    assert "private" not in await response.text()


async def test_trusted_plugin_rename_needs_no_ui_lease_and_preserves_identity(portal):
    _, _, _, first, second = portal
    server = AgentServer()
    conn = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock()))
    conn.principal = authenticate("agent-secret")
    conn.agent = first
    server._connections[first.id] = conn
    # No published view, transcript, selected target, revision or admission is needed.
    for value in ("Kitchen helper", "Kitchen helper updated"):
        await server._handle_authenticated_message(conn, {"type": "agent.ui.name.update",
            "deviceId": "B1", "requestId": value, "resourceId": second.id, "newValue": value})
        frame = json.loads(conn.ws.send_str.call_args.args[0])
        assert frame["requestId"] == value
        assert frame["result"] == {"resource_id": second.id, "name": value}
    agents._reset_for_tests()
    assert agents.get_by_id(second.id).name == "Kitchen helper updated"
    assert agents.get_active().id == first.id
    # Existing authenticated-connection identity checks remain enforced.
    conn.agent = second
    await server._handle_authenticated_message(conn, {"type": "agent.ui.name.update",
        "deviceId": "B1", "requestId": "mismatch", "resourceId": first.id, "newValue": "Wrong"})
    assert json.loads(conn.ws.send_str.call_args.args[0])["code"] == "FORBIDDEN"
    assert agents.get_by_id(first.id).name == "Household"
