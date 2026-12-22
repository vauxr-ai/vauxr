"""Real aiohttp boundary tests: reject before routing, I/O or disclosure."""

import logging
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.registry as agent_registry
import vauxr.auth.service as auth
import vauxr.config as config
import vauxr.devices.registry as device_registry
from tests.auth_helpers import TRANSPORT_HEADERS, create_agent, owner_headers, seed
from tests.test_announce import FakeWs
from vauxr.auth.policy import HTTP_OPERATIONS, WS_OPERATIONS, Role
from vauxr.realtime.app import _offer_handler
from vauxr.server import make_app
from vauxr.web.server import _require_auth, make_http_app


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    import vauxr.web.speech as speech_http
    monkeypatch.setattr(speech_http, "readiness", AsyncMock(return_value="unavailable"))
    config.reset_config()
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DEVICE_TOKEN", "legacy-shared-token")
    monkeypatch.setenv("OPENCLAW_URL", "")
    monkeypatch.setenv("REALTIME_ENABLED", "0")
    auth._store = None
    for role, subject in [(Role.OWNER, "owner"), (Role.INTEGRATION, "agent"), (Role.DEVICE, "speaker")]:
        seed(role.value + "-secret", role, subject)
    seed("other-device-secret", Role.DEVICE, "other")
    agent_registry._reset_for_tests()
    device_registry.reset()
    yield
    auth._store = None
    agent_registry._reset_for_tests()
    device_registry.reset()
    config.reset_config()


# Expected authorization and concrete endpoint outcome, including owner-only and unshipped routes.
ROUTES = [
    ("GET", "/api/speech", "o", 200),
    ("POST", "/api/speech/preview", "o", 403),
    ("GET", "/api/agents/missing/avatar", "o", 404),
    ("POST", "/api/agents/missing/avatar", "o", 404),
    ("PATCH", "/api/speech", "o", 200),
    ("GET", "/api/devices/missing/speech", "o", 200),
    ("PATCH", "/api/devices/missing/speech", "o", 200),
    ("GET", "/api/devices", "oi", 200),
    ("GET", "/api/devices/missing/metrics", "o", 404),
    ("PATCH", "/api/devices/missing", "o", 404),
    ("POST", "/api/devices/missing/announce", "oi", 404),
    ("POST", "/api/devices/missing/command", "oi", 404),
    ("GET", "/api/agents", "o", 200),
    ("GET", "/api/agents/missing/speech", "o", 404),
    ("PATCH", "/api/agents/missing/speech", "o", 404),
    ("POST", "/api/agents", "o", 501),
    ("DELETE", "/api/agents/missing", "o", 404),
    ("POST", "/api/agents/missing/activate", "o", 404),
    ("PATCH", "/api/agents/missing", "o", 400),
    ("POST", "/api/agents/missing/rotate", "o", 501),
    ("GET", "/api/webhooks", "o", 200),
    ("GET", "/api/webhooks/missing", "o", 404),
    ("POST", "/api/webhooks", "o", 400),
    ("PATCH", "/api/webhooks/missing", "o", 404),
    ("DELETE", "/api/webhooks/missing", "o", 404),
    ("POST", "/api/webhooks/missing/duplicate", "o", 404),
    ("GET", "/firmware/missing.bin", "od", 404),
    ("POST", "/api/firmware-delivery/missing.bin", "oi", 404),
]


@pytest.mark.parametrize("method,path,grants,outcome", ROUTES)
@pytest.mark.parametrize(
    "role,key", [("owner", "o"), ("integration", "i"), ("device", "d"), ("invalid", "-")]
)
async def test_http_matrix(method, path, grants, outcome, role, key):
    async with TestClient(TestServer(make_http_app())) as client:
        response = await client.request(
            method, path,
            headers=owner_headers(client) if role == "owner" else {**TRANSPORT_HEADERS, "Authorization": f"Bearer {role}-secret"},
            json={},
        )
        assert response.status == (outcome if key in grants else (401 if key == "-" else 403))
        text = await response.text()
        assert "-secret" not in text and "tokenHash" not in text and "verifier" not in text


def test_route_inventory_complete():
    from vauxr.web.server import attach_http_routes

    app = web.Application()
    attach_http_routes(app)
    actual = {
        (route.method, route.resource.canonical)
        for route in app.router.routes()
        if route.method not in {"HEAD", "OPTIONS"}
    }
    expected = {
        (
            method,
            path.replace(
                "/missing",
                "/{agent_id}"
                if "/agents/" in path
                else "/{webhook_id}"
                if "/webhooks/" in path
                else "/{device_id}",
            ).replace("/firmware/{device_id}.bin", "/firmware/{filename}")
            .replace("/api/firmware-delivery/{device_id}.bin", "/api/firmware-delivery/{filename}"),
        )
        for method, path, _, _ in ROUTES
    }
    expected |= {("GET", "/api/auth/{action}"), ("POST", "/api/auth/{action}"),
                 ("POST", "/api/enrollment/v1/{action}"), ("POST", "/api/lifecycle/v1/{action}"),
                 ("POST", "/api/integrations/v1/{action}"),
                 ("GET", "/api/support"), ("POST", "/api/support"),
                 ("GET", "/api/plugins"),
                 ("PATCH", "/api/plugins/{plugin_id}"),
                 ("PUT", "/api/plugins/{plugin_id}/capabilities"),
                 ("GET", "/api/plugins/{plugin_id}/settings"), ("PUT", "/api/plugins/{plugin_id}/settings"),
                 ("GET", "/api/plugins/{plugin_id}/instances/{instance_id}/settings"),
                 ("PUT", "/api/plugins/{plugin_id}/instances/{instance_id}/settings"),
                 ("GET", "/api/local-agents"), ("POST", "/api/local-agents"),
                 ("GET", "/api/local-agents/{agent_id}/runtime"), ("POST", "/api/local-agents/{agent_id}/runtime"), ("DELETE", "/api/local-agents/{agent_id}"),
                 ("GET", "/api/humans"), ("POST", "/api/humans"),
                 ("PATCH", "/api/humans/{human_id}"), ("DELETE", "/api/humans/{human_id}"),
                 ("GET", "/api/humans/{human_id}/avatar"), ("POST", "/api/humans/{human_id}/avatar"), ("DELETE", "/api/humans/{human_id}/avatar"),
                 ("POST", "/api/humans/{human_id}/voiceprint"), ("DELETE", "/api/humans/{human_id}/voiceprint")}
    expected |= {
        ("GET", "/api/settings/telemetry"),
        ("PUT", "/api/settings/telemetry"),
        ("GET", "/api/settings/providers"),
        ("PUT", "/api/settings/providers/profiles/{profile_id}"),
        ("POST", "/api/settings/providers/profiles/{profile_id}/discover"),
        ("PUT", "/api/settings/providers/speech-auth"),
        ("GET", "/api/settings/speech"),
        ("PUT", "/api/settings/speech/{backend_id}"),
        ("POST", "/api/settings/speech/{backend_id}/discover"),
        ("GET", "/api/settings/plugins"),
        ("PUT", "/api/settings/plugins/{plugin_id}"),
    }
    expected.add(("GET", "/api/devices/{device_id}/metrics/{window}"))
    expected.add(("GET", "/firmware-delivery/{token}/{filename}"))
    assert actual == expected
    # Speech shares an injected boundary; avatar GET/POST share one operation.
    assert len(HTTP_OPERATIONS) + 8 == len(ROUTES)


async def test_unknown_handler_and_api_fallback_deny():
    @_require_auth
    async def future_admin(request):
        pytest.fail("Unlisted handler executed")

    app = web.Application()
    app.router.add_post("/future", future_admin)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/future", headers={"Authorization": "Bearer owner-secret"})).status == 401
    async with TestClient(TestServer(make_http_app())) as client:
        assert (await client.get("/api/future")).status == 404
        assert (await client.get("/api/devices?token=owner-secret")).status == 401
        assert (
            await client.get("/api/devices", headers={"Authorization": "Bearer legacy-shared-token"})
        ).status == 401


@pytest.mark.parametrize(
    "command,params",
    [
        ("set_volume", {"volume": 15}),
        ("mute", {}),
        ("unmute", {}),
        ("reboot", {}),
        ("set_barge_in", {"enabled": False}),
        ("ota", {"url": "https://images.invalid/speaker.bin"}),
    ],
)
async def test_integration_control_and_update_initiation(command, params):
    ws = FakeWs()
    device_registry.register("speaker", ws=ws)
    async with TestClient(TestServer(make_http_app())) as client:
        response = await client.post(
            "/api/devices/speaker/command",
            headers={**TRANSPORT_HEADERS, "Authorization": "Bearer integration-secret"},
            json={"command": command, "params": params},
        )
        assert response.status == 200
        if command != "set_barge_in":
            assert command in ws.text[-1]


async def test_sensitive_metadata_projection():
    import vauxr.web.webhooks as webhooks

    webhooks._webhooks = []
    webhooks.create(
        "hook",
        "https://user:URL_SECRET@example.invalid/?token=QUERY_SECRET",
        "AUTH_SECRET",
        {"nested": {"password": "BODY_SECRET"}},
    )
    device = device_registry.register("speaker", ws=FakeWs())
    device.config["button_actions"] = {"double_press": {"kind": "prompt", "text": "PROMPT_SECRET"}}
    device.config["token"] = "DEVICE_SECRET"
    async with TestClient(TestServer(make_http_app())) as client:
        for path in ["/api/webhooks", "/api/devices", "/api/agents"]:
            response = await client.get(path, headers=owner_headers(client))
            assert response.status == 200
            text = await response.text()
            for secret in (
                "URL_SECRET",
                "QUERY_SECRET",
                "AUTH_SECRET",
                "BODY_SECRET",
                "DEVICE_SECRET",
            ):
                assert secret not in text
            if path == "/api/devices":
                assert "PROMPT_SECRET" in text


@pytest.mark.parametrize("message_type", list(WS_OPERATIONS))
@pytest.mark.parametrize(
    "token,identity",
    [
        ("owner-secret", "speaker"),
        ("integration-secret", "speaker"),
        ("device-secret", "other"),
        ("legacy-shared-token", "speaker"),
        (None, "speaker"),
    ],
)
async def test_ws_bypass_matrix(message_type, token, identity):
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        payload = {"type": message_type, "device_id": identity}
        if token is not None:
            payload["token"] = token
        await ws.send_json(payload)
        response = await ws.receive_json(timeout=2)
        assert response["code"] in {"UNAUTHORIZED", "FORBIDDEN"}
        assert (await ws.receive(timeout=2)).type in {WSMsgType.CLOSE, WSMsgType.CLOSED}
    assert device_registry.get_all() == []


async def test_bound_socket_cannot_switch_to_another_valid_credential():
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret"})
        assert (await ws.receive_json(timeout=2))["type"] == "hello"
        await ws.send_json({"type": "voice.start", "device_id": "other", "token": "other-device-secret"})
        assert (await ws.receive_json(timeout=2))["code"] == "FORBIDDEN"
        assert device_registry.get("other") is None


async def test_unauthenticated_binary_socket_closes():
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_bytes(b"\x01\x00\x00audio")
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE


async def test_disabled_record_rejected_on_existing_socket_and_http():
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret"})
        await ws.receive_json(timeout=2)
        store = auth.get_store()
        store.replace(tuple(replace(r, enabled=False) for r in store.records))
        await ws.send_json({"type": "device.button"})
        assert (await ws.receive_json(timeout=2))["code"] == "UNAUTHORIZED"
        response = await client.get("/api/devices", headers={**TRANSPORT_HEADERS, "Authorization": "Bearer integration-secret"})
        assert response.status == 401


@pytest.mark.parametrize(
    "token,device_id,extra,status",
    [
        ("owner-secret", "speaker", {}, 403),
        ("integration-secret", "speaker", {}, 403),
        ("device-secret", "other", {}, 403),
        ("legacy-shared-token", "speaker", {}, 401),
        ("device-secret", "speaker", {"pc_id": "victim-peer"}, 403),
        ("device-secret", "speaker", {"restart_pc": True}, 403),
        ("device-secret", "speaker", {}, 200),
    ],
)
async def test_realtime_signaling_identity(monkeypatch, token, device_id, extra, status):
    import vauxr.realtime.session as realtime_session

    calls = []

    class Manager:
        def can_accept_offer(self, identity):
            return True

        async def handle_offer(self, identity, body):
            calls.append(identity)
            return {"type": "answer", "sdp": "test"}

    monkeypatch.setattr(realtime_session, "get_manager", lambda: Manager())
    app = web.Application()
    app.router.add_post("/api/offer", _offer_handler)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/offer",
            json={"type": "offer", "sdp": "test", "token": token, "device_id": device_id, **extra},
        )
        assert response.status == status
    assert calls == (["speaker"] if status == 200 else [])


@pytest.mark.parametrize("path", ["/device/webrtc/offer", "/api/offer", "/custom/offer"])
async def test_realtime_browser_offer_omits_owner_cookie_but_keeps_device_auth(monkeypatch, path):
    """A logged-in browser must not turn a device offer into an owner CSRF request."""
    import vauxr.realtime.session as realtime_session

    monkeypatch.setenv("REALTIME_ENABLED", "1")
    monkeypatch.setenv("REALTIME_HOST", "127.0.0.1")
    if path == "/custom/offer":
        monkeypatch.setenv("REALTIME_OFFER_PATH", path)
    config.reset_config()

    class Manager:
        def configure(self, agent_server):
            pass

        def can_accept_offer(self, identity):
            return identity == "speaker"

        async def handle_offer(self, identity, body):
            return {"type": "answer", "sdp": "test"}

    monkeypatch.setattr(realtime_session, "get_manager", lambda: Manager())
    app = make_app()
    async with TestClient(TestServer(app)) as client:
        owner = owner_headers(client)
        body = {"type": "offer", "sdp": "test", "device_id": "speaker"}
        # This is the accidental browser-default request: the real owner middleware
        # correctly rejects its missing CSRF token before device authentication.
        with_cookie = await client.post(path, headers={
            **{k: v for k, v in owner.items() if k != "X-CSRF-Token"},
            "Authorization": "Bearer device-secret",
        }, json=body)
        assert with_cookie.status == 403
        # The client request uses credentials: omit: the same scoped bearer reaches
        # the real handler without owner-cookie/CSRF authority.
        without_cookie = await client.post(path, headers={
            **TRANSPORT_HEADERS, "Authorization": "Bearer device-secret",
        }, json=body)
        assert without_cookie.status == 200
        assert await without_cookie.json() == {"type": "answer", "sdp": "test"}
        # Owner sessions cannot substitute for a device credential, even with CSRF.
        owner_only = await client.post(path, headers=owner, json=body)
        assert owner_only.status == 401
        foreign_origin = await client.post(path, headers={
            **owner, "Origin": "https://foreign.example",
            "Authorization": "Bearer device-secret",
        }, json=body)
        assert foreign_origin.status == 403
        if path == "/custom/offer":
            registered = {route.resource.canonical for route in app.router.routes()}
            assert "/api/offer" not in registered
            assert "/device/webrtc/offer" not in registered


async def test_auth_denials_log_no_client_values(caplog):
    caplog.set_level(logging.INFO)
    async with TestClient(TestServer(make_app())) as client:
        await client.get("/api/devices", headers={"Authorization": "Bearer LEAK_SECRET"})
        await client.patch("/api/devices/LEAK_SECRET", headers={**TRANSPORT_HEADERS, "Authorization": "Bearer integration-secret"})
        async with client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "hello", "device_id": "LEAK_SECRET", "token": "LEAK_SECRET"})
            await ws.receive_json(timeout=2)
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("vauxr"))
    assert "authorization denied: unauthorized" in logs
    assert "authorization denied: forbidden" in logs
    assert "LEAK_SECRET" not in logs and "integration-secret" not in logs


@pytest.mark.parametrize("token", ["owner-secret", "device-secret", "legacy-shared-token", None, ["invalid"]])
async def test_agent_rejects_wrong_principal(token):
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/agent", headers=TRANSPORT_HEADERS) as ws:
        await ws.send_json({"type": "agent.auth", "token": token})
        assert (await ws.receive_json(timeout=2))["code"] in {"UNAUTHORIZED", "FORBIDDEN"}
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE


async def test_inactive_agent_cannot_inject_voice_response():

    from vauxr.agents.server import AgentServer

    active, _ = await create_agent("Active")
    inactive, _ = await create_agent("Inactive")
    agent_registry.activate(active.id)
    seed("idle-agent-secret", Role.INTEGRATION, inactive.id)
    cs = AgentServer()
    delivered = []
    cs.add_response_listener(
        "speaker",
        {
            "on_delta": lambda *args: delivered.append(args),
            "on_end": lambda *args: delivered.append(args),
            "on_error": lambda *args: delivered.append(args),
        },
    )
    app = make_app()
    from vauxr.server import APP_STATE

    app[APP_STATE].agent_server = cs
    async with TestClient(TestServer(app)) as client, client.ws_connect("/agent", headers=TRANSPORT_HEADERS) as ws:
        await ws.send_json({"type": "agent.auth", "token": "idle-agent-secret"})
        assert (await ws.receive_json(timeout=2))["type"] == "agent.ready"
        await ws.send_json(
            {"type": "agent.response.delta", "deviceId": "speaker", "runId": "run", "text": "injected"}
        )
        assert (await ws.receive_json(timeout=2))["code"] == "FORBIDDEN"
    assert delivered == []


async def test_new_unprotected_route_is_denied_by_middleware():
    from vauxr.web.server import policy_middleware

    app = web.Application(middlewares=[policy_middleware])

    async def unprotected(request):
        pytest.fail("New route bypassed inventory")

    app.router.add_post("/future/admin", unprotected)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/future/admin", headers={"Authorization": "Bearer owner-secret"})
        assert response.status == 401


async def test_reconnecting_device_immediately_replaces_old_socket():
    async with (
        TestClient(TestServer(make_app())) as client,
        client.ws_connect("/ws") as first,
        client.ws_connect("/ws") as second,
    ):
        hello = {"type": "hello", "device_id": "speaker", "token": "device-secret"}
        await first.send_json(hello)
        await first.receive_json(timeout=2)
        original = device_registry.get("speaker").ws
        await second.send_json(hello)
        assert (await second.receive_json(timeout=2))["type"] == "hello"
        replacement = device_registry.get("speaker").ws
        assert replacement is not original

        # The superseded socket may remain physically open, but it no longer owns
        # the authenticated device identity and cannot send another command.
        await first.send_json({"type": "device.button", "button": "action", "gesture": "single"})
        assert (await first.receive_json(timeout=2))["code"] == "FORBIDDEN"


@pytest.mark.parametrize("header", ["Basic ignored", "Bearer owner-secret", "Bearer other-device-secret"])
async def test_realtime_conflicting_header_cannot_fall_back_to_body(header):
    app = web.Application()
    app.router.add_post("/api/offer", _offer_handler)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/offer",
            headers={"Authorization": header},
            json={"type": "offer", "sdp": "test", "device_id": "speaker", "token": "device-secret"},
        )
        assert response.status in {401, 403}


def reissue_credential(subject: str, restart: bool) -> None:
    from vauxr.auth.store import CredentialStore, verifier

    store = auth.get_store()
    original = next(r for r in store.records if r.subject == subject)
    store.replace(tuple(r for r in store.records if r.id != original.id))
    if restart:
        store = CredentialStore(store.path)
    store.replace((*store.records, replace(original, verifier=verifier("replacement-secret"))))
    if restart:
        auth._store = CredentialStore(store.path)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("frame", ["text", "binary", "replacement-token"])
async def test_reissued_device_rejects_already_authenticated_socket(restart: bool, frame: str) -> None:
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret"})
        assert (await ws.receive_json(timeout=2))["type"] == "hello"
        reissue_credential("speaker", restart)
        if frame == "binary":
            await ws.send_bytes(b"\x01\x00\x00audio")
        else:
            message = {"type": "hello"}
            if frame == "replacement-token":
                message["token"] = "replacement-secret"
            await ws.send_json(message)
            assert (await ws.receive_json(timeout=2))["code"] == (
                "FORBIDDEN" if frame == "replacement-token" else "UNAUTHORIZED"
            )
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
        async with client.ws_connect("/ws") as fresh:
            await fresh.send_json({"type": "hello", "device_id": "speaker", "token": "replacement-secret"})
            assert (await fresh.receive_json(timeout=2))["type"] == "hello"


@pytest.mark.parametrize("restart", [False, True])
async def test_reissued_agent_rejects_existing_connection_in_both_directions(restart: bool) -> None:
    from vauxr.agents.server import AgentServer
    from vauxr.server import APP_STATE

    agent, _ = await create_agent("Active")
    agent_registry.activate(agent.id)
    seed("agent-secret", Role.INTEGRATION, agent.id)
    cs = AgentServer()
    delivered = []
    cs.add_response_listener(
        "speaker",
        {
            "on_delta": lambda *args: delivered.append(args),
            "on_end": lambda *args: delivered.append(args),
            "on_error": lambda *args: delivered.append(args),
        },
    )
    app = make_app()
    app[APP_STATE].agent_server = cs
    async with TestClient(TestServer(app)) as client, client.ws_connect("/agent", headers=TRANSPORT_HEADERS) as ws:
        await ws.send_json({"type": "agent.auth", "token": "agent-secret"})
        assert (await ws.receive_json(timeout=2))["type"] == "agent.ready"
        assert cs.is_active_connected()
        reissue_credential(agent.id, restart)
        assert not cs.is_active_connected()
        assert not cs.send_transcript("speaker", "must not leak")
        response = {"type": "agent.response.end", "deviceId": "speaker", "runId": "run"}
        await ws.send_json(response)
        assert (await ws.receive_json(timeout=2))["code"] == "UNAUTHORIZED"
        assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
        assert delivered == []
        async with client.ws_connect("/agent", headers=TRANSPORT_HEADERS) as fresh:
            await fresh.send_json({"type": "agent.auth", "token": "replacement-secret"})
            assert (await fresh.receive_json(timeout=2))["type"] == "agent.ready"
            assert cs.is_active_connected()
            assert cs.send_transcript("speaker", "fresh transcript")
            assert (await fresh.receive_json(timeout=2))["text"] == "fresh transcript"
            await fresh.send_json(response)
            # A subsequent rejected frame provides an ordered server processing barrier.
            await fresh.send_json({"type": "unknown"})
            assert (await fresh.receive_json(timeout=2))["code"] == "FORBIDDEN"
            assert delivered == [("run",)]


@pytest.mark.parametrize("role", ["device", "integration"])
async def test_lifecycle_revoke_closes_idle_socket_before_owner_response(role):
    from vauxr.provisioning.lifecycle_http import LIFECYCLE

    subject = "speaker"
    token = "device-secret"
    path = "/ws"
    frame = {"type": "hello", "device_id": subject, "token": token}
    if role == "integration":
        agent, _ = await create_agent("Lifecycle test")
        agent_registry.activate(agent.id)
        subject = agent.id
        token = "lifecycle-integration-secret"
        seed(token, Role.INTEGRATION, subject)
        path = "/agent"
        frame = {"type": "agent.auth", "token": token}
    app = make_app()
    async with TestClient(TestServer(app)) as client, client.ws_connect(path, headers=TRANSPORT_HEADERS) as ws:
        await ws.send_json(frame)
        await ws.receive_json(timeout=2)
        response = await client.post(
            "/api/lifecycle/v1/revoke", headers=owner_headers(client),
            json={"operation_id": "1" * 32, "role": role, "subject": subject},
        )
        assert response.status == 200
        assert (await response.json())["state"] == "revoked"
        closed = await ws.receive(timeout=2)
        assert closed.type == WSMsgType.CLOSE
        if role == "device":
            assert closed.data == 4003
        assert not app[LIFECYCLE].store.authenticate(token)


@pytest.mark.parametrize("close_fails", [False, True])
async def test_realtime_offer_revoked_during_await_is_closed(monkeypatch, close_fails):
    from unittest.mock import AsyncMock

    import vauxr.realtime.session as realtime_session
    from vauxr.provisioning.lifecycle_http import LIFECYCLE
    from vauxr.web.owner import OWNER

    app = make_http_app()
    app.router.add_post("/api/offer", _offer_handler)
    stop = AsyncMock(side_effect=[ValueError("synthetic close"), None] if close_fails else None)

    class Manager:
        def can_accept_offer(self, identity):
            return True

        async def handle_offer(self, identity, body):
            owner = app[OWNER]
            from vauxr.auth.policy import Principal

            app[LIFECYCLE].execute(
                "revoke", {"operation_id": "1" * 32, "role": "device", "subject": identity},
                lambda: Principal(Role.OWNER, "owner", owner.store.owner["generation"]),
            )
            return {"type": "answer", "sdp": "synthetic"}

        async def stop(self, identity):
            await stop(identity)

    monkeypatch.setattr(realtime_session, "get_manager", lambda: Manager())
    async with TestClient(TestServer(app)) as client:
        owner_headers(client)
        response = await client.post("/api/offer", json={
            "type": "offer", "sdp": "synthetic", "device_id": "speaker", "token": "device-secret",
        })
        assert response.status == (503 if close_fails else 401)
        stop.assert_awaited_once_with("speaker")
        if close_fails:
            import vauxr.auth.connections as auth_connections

            await auth_connections.disconnect_stale(app[LIFECYCLE].store)
            assert stop.await_count == 2


async def test_integration_revocation_stops_media_without_plugin_socket(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import vauxr.auth.connections as auth_connections
    from vauxr.agents.server import AgentServer, _Connection

    agent, _ = await create_agent("Orphaned media")
    agent_registry.activate(agent.id)
    seed("media-integration-secret", Role.INTEGRATION, agent.id)
    server = AgentServer()
    conn = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock()))
    await server._handle_auth(conn, "media-integration-secret")
    abort = asyncio.Event()
    close_peer = AsyncMock()
    server.retain_media_turn(agent.id, abort, close_peer)
    auth_connections.release(conn.authority)
    server._connections.pop(agent.id)
    app = make_http_app()
    try:
        async with TestClient(TestServer(app)) as client:
            headers = owner_headers(client)
            entry = device_registry.register("speaker", FakeWs())
            replacement_abort = asyncio.Event()
            entry.abort_event = replacement_abort
            response = await client.post(
                "/api/lifecycle/v1/revoke", headers=headers,
                json={"operation_id": "1" * 32, "role": "integration", "subject": agent.id},
            )
            assert response.status == 200
            assert abort.is_set()
            assert not replacement_abort.is_set()
            close_peer.assert_awaited()
            assert auth.authenticate("device-secret")
    finally:
        server.release_media_turn(abort)


async def test_realtime_media_retains_integration_generation(monkeypatch):
    from unittest.mock import AsyncMock

    import vauxr.auth.connections as auth_connections
    import vauxr.realtime.session as realtime_session
    from vauxr.provisioning.lifecycle_http import LIFECYCLE
    from vauxr.web.owner import OWNER

    agent, _ = await create_agent("Media dependency")
    agent_registry.activate(agent.id)
    seed("media-integration-secret", Role.INTEGRATION, agent.id)
    app = make_http_app()
    app.router.add_post("/api/offer", _offer_handler)
    stop = AsyncMock()

    class Manager:
        def can_accept_offer(self, identity):
            return True

        async def handle_offer(self, identity, body):
            return {"type": "answer", "sdp": "synthetic"}

        async def stop(self, identity):
            await stop(identity)

    monkeypatch.setattr(realtime_session, "get_manager", lambda: Manager())
    async with TestClient(TestServer(app)) as client:
        owner_headers(client)
        response = await client.post("/api/offer", json={
            "type": "offer", "sdp": "synthetic", "device_id": "speaker", "token": "device-secret",
        })
        assert response.status == 200
        from vauxr.auth.policy import Principal

        app[LIFECYCLE].execute(
            "revoke", {"operation_id": "1" * 32, "role": "integration", "subject": agent.id},
            lambda: Principal(Role.OWNER, "owner", app[OWNER].store.owner["generation"]),
        )
        await auth_connections.disconnect_stale(app[LIFECYCLE].store)
        stop.assert_awaited_once_with("speaker")
        assert auth.authenticate("device-secret")


@pytest.mark.parametrize("role", ["device", "integration"])
async def test_lifecycle_http_teardown_timeout_and_maintenance_retry(monkeypatch, role):
    import asyncio
    from unittest.mock import AsyncMock

    import vauxr.auth.connections as auth_connections
    from vauxr.provisioning.lifecycle_http import LIFECYCLE

    subject = "speaker"
    token = "device-secret"
    if role == "integration":
        agent, _ = await create_agent("Teardown failure")
        agent_registry.activate(agent.id)
        subject = agent.id
        token = "synthetic-hanging-integration"
        seed(token, Role.INTEGRATION, subject)
    monkeypatch.setattr(auth_connections, "CLOSE_SECONDS", 0.02)
    app = make_http_app()
    finish = asyncio.Event()
    calls = 0

    async def hang():
        nonlocal calls
        calls += 1
        try:
            await finish.wait()
        except asyncio.CancelledError:
            await finish.wait()

    async with TestClient(TestServer(app)) as client:
        headers = owner_headers(client)
        healthy = AsyncMock()
        retry = AsyncMock(side_effect=[ValueError("synthetic"), None])
        retained = [auth_connections.retain(auth.authenticate(token), callback)
                    for callback in (hang, retry, healthy)]
        # Retained orphan-media cleanup must run even when sockets fail.
        media_close = AsyncMock(side_effect=ValueError("synthetic media"))
        retained.append(auth_connections.retain(auth.authenticate(token), media_close))
        body = {"operation_id": "1" * 32, "role": role, "subject": subject}
        try:
            response = await asyncio.wait_for(client.post(
                "/api/lifecycle/v1/revoke", headers=headers, json=body), 0.5)
            assert response.status == 503
            assert await response.json() == {"error": "transport_teardown_unavailable"}
            assert not app[LIFECYCLE].store.authenticate(token)
            healthy.assert_awaited_once()
            media_close.assert_awaited()
            media_close.side_effect = None
            # Leave it stuck through a maintenance pass, then allow closure.
            await asyncio.sleep(1.1)
            assert retry.await_count == 2
            assert calls == 1
            assert media_close.await_count >= 2
            finish.set()
            async with asyncio.timeout(2):
                while any(connection in auth_connections._connections for connection in retained):
                    await asyncio.sleep(0.02)
            response = await client.post("/api/lifecycle/v1/revoke", headers=headers, json=body)
            assert response.status == 200
            assert (await response.json())["state"] == "revoked"
        finally:
            finish.set()
            for connection in retained:
                auth_connections.release(connection)


@pytest.mark.parametrize("method,outcome", [("GET", 200), ("PUT", 400)])
@pytest.mark.parametrize("role", ["owner", "integration", "device", "invalid"])
async def test_telemetry_requires_owner_cookie(method, outcome, role):
    async with TestClient(TestServer(make_http_app())) as client:
        response = await client.request(
            method, "/api/settings/telemetry",
            headers=owner_headers(client) if role == "owner" else {
                **TRANSPORT_HEADERS, "Authorization": f"Bearer {role}-secret"
            },
            json={},
        )
        assert response.status == (outcome if role == "owner" else 401)
        assert "-secret" not in await response.text()


async def test_followup_capability_is_bound_to_authenticated_hello_socket():
    async with TestClient(TestServer(make_app())) as client:
        async with client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret",
                                "caps": ["realtime.followup"]})
            assert (await ws.receive_json(timeout=2))["type"] == "hello"
            entry = device_registry.get("speaker")
            assert entry.binding.capabilities == {"realtime.followup"}
            await ws.send_json({"type": "voice.start"})
            assert (await ws.receive_json(timeout=2))["type"] == "ready"
            assert device_registry.get("speaker").binding is entry.binding

        async with client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret"})
            assert (await ws.receive_json(timeout=2))["type"] == "hello"
            assert not device_registry.get("speaker").binding.capabilities


@pytest.mark.parametrize("fields,expected", [
    ({"reason": "ready_timeout"}, "ready_timeout"),
    ({"reason": "normal_stop"}, "normal_stop"),
    ({"reason": "private-value"}, "unknown"),
    ({"reason": {"private-value": "secret"}}, "unknown"),
    ({"reason": ["private-value"]}, "unknown"),
    ({"reason": None}, "unknown"),
    ({"reason": True}, "unknown"),
    ({"reason": 17}, "unknown"),
    ({}, None),
])
async def test_realtime_stop_reason_logs_only_safe_values(fields, expected, monkeypatch, caplog):
    from vauxr.realtime.session import get_manager

    stop = AsyncMock()
    monkeypatch.setattr(get_manager(), "stop", stop)
    caplog.set_level("INFO", logger="vauxr.server")
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret"})
        assert (await ws.receive_json(timeout=2))["type"] == "hello"
        await ws.send_json({"type": "realtime.stop", **fields})
        # This same-socket response fences completion of the preceding stop.
        await ws.send_json({"type": "hello"})
        assert (await ws.receive_json(timeout=2))["type"] == "hello"
        stop.assert_awaited_once_with("speaker")
        messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith("realtime.stop ")]
        assert messages == ([] if expected is None else [f"realtime.stop reason={expected}"])


async def _reported_volumes(client: TestClient) -> dict[str, int | None]:
    headers = {**TRANSPORT_HEADERS, "Authorization": "Bearer integration-secret"}
    response = await client.get("/api/devices", headers=headers)
    assert response.status == 200
    return {device["id"]: device["volume"] for device in await response.json()}


async def test_volume_api_tracks_reports_not_commands() -> None:
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret", "volume": 0})
        assert (await ws.receive_json(timeout=2))["type"] == "hello"
        assert await _reported_volumes(client) == {"speaker": 0}

        headers = {**TRANSPORT_HEADERS, "Authorization": "Bearer integration-secret"}
        response = await client.post(
            "/api/devices/speaker/command", headers=headers,
            json={"command": "set_volume", "params": {"volume": 65}},
        )
        assert response.status == 200
        assert (await ws.receive_json(timeout=2))["command"] == "set_volume"
        assert await _reported_volumes(client) == {"speaker": 0}

        await ws.send_json({"type": "device.status", "volume": 65})
        # Read the next response as a barrier and verify same-socket re-registration preserves volume.
        await ws.send_json({"type": "voice.start"})
        assert (await ws.receive_json(timeout=2))["type"] == "ready"
        assert await _reported_volumes(client) == {"speaker": 65}

        for value in (True, 65.0, "65", None, -1, 101, {}, []):
            await ws.send_json({"type": "device.status", "volume": value})
            await ws.send_json({"type": "hello", "volume": value})
            assert (await ws.receive_json(timeout=2))["type"] == "hello"
            assert await _reported_volumes(client) == {"speaker": 65}


async def test_volume_report_only_updates_current_socket_identity() -> None:
    async with (
        TestClient(TestServer(make_app())) as client,
        client.ws_connect("/ws") as old,
        client.ws_connect("/ws") as other,
        client.ws_connect("/ws") as replacement,
    ):
        await old.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret", "volume": 25})
        assert (await old.receive_json(timeout=2))["type"] == "hello"
        await other.send_json(
            {"type": "hello", "device_id": "other", "token": "other-device-secret", "volume": 33},
        )
        assert (await other.receive_json(timeout=2))["type"] == "hello"

        await replacement.send_json({"type": "hello", "device_id": "speaker", "token": "device-secret"})
        assert (await replacement.receive_json(timeout=2))["type"] == "hello"
        assert await _reported_volumes(client) == {"speaker": None, "other": 33}

        await old.send_json({"type": "device.status", "volume": 99})
        assert (await old.receive_json(timeout=2))["code"] == "FORBIDDEN"
        assert (await old.receive(timeout=2)).type == WSMsgType.CLOSE
        assert await _reported_volumes(client) == {"speaker": None, "other": 33}

        await replacement.send_json({"type": "device.status", "device_id": "other", "volume": 100})
        await replacement.send_json({"type": "hello"})
        assert (await replacement.receive_json(timeout=2))["type"] == "hello"
        assert await _reported_volumes(client) == {"speaker": 100, "other": 33}


async def test_volume_status_requires_device_hello() -> None:
    async with TestClient(TestServer(make_app())) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "voice.start", "device_id": "speaker", "token": "device-secret"})
        assert (await ws.receive_json(timeout=2))["type"] == "ready"
        await ws.send_json({"type": "device.status", "volume": 65})
        assert (await ws.receive_json(timeout=2))["code"] == "FORBIDDEN"
