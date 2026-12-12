"""Synthetic integration enrollment, persistence and client boundary regressions."""

import asyncio
import copy
import json
import os
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.registry as agent_registry
import vauxr.auth.service as auth
import vauxr.auth.store as auth_store
import vauxr.config as config
import vauxr.provisioning.integration as integration
from tests.test_enrollment import ORIGIN, owner_resolver, setup
from vauxr.auth.policy import Operation, Role, allowed
from vauxr.auth.store import CredentialStore
from vauxr.provisioning.enrollment import EnrollmentError
from vauxr.provisioning.integration import Integration
from vauxr.provisioning.integration_http import INTEGRATION
from vauxr.provisioning.lifecycle import Lifecycle
from vauxr.web.owner import COOKIE, LAN_COOKIE, OWNER
from vauxr.web.server import make_http_app

assert setup


@pytest.fixture
def env(setup, monkeypatch):
    enrollment, owner, cookie = setup
    monkeypatch.setenv("VAUXR_DATA_DIR", str(enrollment.store.path.parent))
    config.reset_config()
    agent_registry._reset_for_tests()
    service = Integration(enrollment.store, ORIGIN)
    monkeypatch.setattr(auth, "get_store", lambda: service.store)
    principal = owner_resolver(owner, cookie)()
    return service, lambda: principal


def request_body(index=1):
    return {"request_id": f"{index:032x}", "request_secret": f"{index:064x}", "origin": ORIGIN,
            "display_name": "OpenClaw Study", "expires_at": int(time.time()) + 300}


def private(body):
    return {key: body[key] for key in ("request_id", "request_secret")}


def prepare(env, index=1):
    service, owner = env
    body = request_body(index)
    row = service.execute("request", body)
    approval = {"request_id": row["request_id"], "user_code": row["user_code"]}
    service.execute("approve", approval, owner)
    return body, approval


def deliver(env, index=1):
    body, approval = prepare(env, index)
    result = env[0].execute("deliver", private(body))
    return body, approval, result


def ack_body(body, result):
    return {**private(body), "credential": result["credential"], "saved": True}


def test_fixture_round_trip_restart_and_secret_projections(env, caplog, tmp_path):
    service, owner = env
    caplog.set_level("INFO")
    fixture = json.loads(Path("tests/fixtures/integration-v1.json").read_text())
    body, approval, result = deliver(env)
    assert set(result) == set(fixture["public_fields"] + fixture["delivery_only_fields"])
    assert not service.store.authenticate(result["credential"])
    assert not allowed(service.store.authenticate(result["credential"]), Operation.AGENT_CONNECT)
    listed = service.execute("list", {}, owner)
    assert set(listed["requests"][0]) == set(fixture["public_fields"])
    assert service.execute("status", private(body))["state"] == "delivered"
    with pytest.raises(EnrollmentError, match="unavailable"):
        service.execute("deliver", private(body))
    # Model actual client atomic-save, crash, readback, ACK and lost ACK response.
    saved_path = tmp_path / "client-secret.json"
    auth_store.atomic_private_json(saved_path, ack_body(body, result))
    saved = json.loads(saved_path.read_text())
    service.store = CredentialStore(service.store.path)
    assert service.execute("ack", saved)["state"] == "completed"
    service.store = CredentialStore(service.store.path)
    assert service.execute("ack", saved)["state"] == "completed"
    principal = service.store.authenticate(result["credential"])
    assert principal.role == Role.INTEGRATION and principal.subject == result["agent_id"]
    for operation in (Operation.VOICE_RESPONSE, Operation.AGENT_CONNECT, Operation.DEVICES_LIST,
                      Operation.ANNOUNCE, Operation.CONTROL, Operation.PLAYBACK, Operation.FIRMWARE_INITIATE):
        assert allowed(principal, operation)
    for operation in (Operation.PAIR_INITIATE, Operation.PAIR_APPROVE):
        assert not allowed(principal, operation)
        assert allowed(principal, operation, physical_verified=True)
    for operation in (Operation.OWNER_ADMIN, Operation.DEVICE_CONFIG, Operation.CREDENTIAL_CREATE,
                      Operation.CREDENTIAL_ROTATE, Operation.CREDENTIAL_REVOKE, Operation.CREDENTIAL_DISCLOSE):
        assert not allowed(principal, operation)
    for secret in (body["request_secret"], approval["user_code"], result["credential"]):
        assert secret not in service.store.path.read_text()
        assert secret not in caplog.text
        assert secret not in json.dumps(listed)
    assert service.store.path.stat().st_mode & 0o777 == 0o600


def test_duplicate_requests_metadata_mixup_and_code_attempt_limit(env):
    service, owner = env
    body = request_body()
    first = service.execute("request", body)
    assert service.execute("request", body) == first
    second = service.execute("request", request_body(2))
    assert first["agent_id"] != second["agent_id"]
    with pytest.raises(EnrollmentError, match="conflict"):
        service.execute("request", {**body, "display_name": "Different"})
    with pytest.raises(EnrollmentError, match="unauthorized"):
        service.execute("status", {**private(body), "request_secret": "f" * 64})
    for _ in range(5):
        with pytest.raises(EnrollmentError, match="invalid_code"):
            service.execute("approve", {"request_id": first["request_id"], "user_code": second["user_code"]}, owner)
    service.store = CredentialStore(service.store.path)
    assert service.execute("status", private(body))["state"] == "failed"
    with pytest.raises(EnrollmentError, match="unavailable"):
        service.execute("approve", {"request_id": first["request_id"], "user_code": first["user_code"]}, owner)


@pytest.mark.parametrize("state", ["pending", "approved", "delivered"])
@pytest.mark.parametrize("action,terminal", [("deny", "denied"), ("cancel", "cancelled")])
def test_denial_cancellation_no_late_approval_delivery_or_ack(env, state, action, terminal):
    service, owner = env
    body = request_body()
    row = service.execute("request", body)
    approval = {"request_id": row["request_id"], "user_code": row["user_code"]}
    if state != "pending":
        service.execute("approve", approval, owner)
    result = service.execute("deliver", private(body)) if state == "delivered" else None
    request = {"request_id": row["request_id"]} if action == "deny" else private(body)
    assert service.execute(action, request, owner)["state"] == terminal
    assert service.execute(action, request, owner)["state"] == terminal
    for call, value in (("approve", approval), ("deliver", private(body))):
        with pytest.raises(EnrollmentError, match="unavailable"):
            service.execute(call, value, owner)
    if result:
        with pytest.raises(EnrollmentError):
            service.execute("ack", ack_body(body, result))
        assert not service.store.authenticate(result["credential"])
        assert auth_store.verifier(result["credential"]) in service.store.lifecycle["blocked"]


@pytest.mark.parametrize("phase", ["pending", "approved", "delivered"])
@pytest.mark.parametrize("cause", ["expiry", "origin", "owner"])
def test_deadline_epoch_restart_never_revives(env, monkeypatch, phase, cause):
    service, owner = env
    body = request_body()
    row = service.execute("request", body)
    approval = {"request_id": row["request_id"], "user_code": row["user_code"]}
    if phase != "pending":
        service.execute("approve", approval, owner)
    result = service.execute("deliver", private(body)) if phase == "delivered" else None
    if cause == "expiry":
        monkeypatch.setattr(integration.time, "time", lambda: body["expires_at"])
    elif cause == "origin":
        service.origin = "http://changed.example"
    else:
        with service.store.transaction():
            state = copy.deepcopy(service.store.owner)
            state["generation"] = "b" * 32
            service.store.save_owner(state)
    service.sweep()
    service.origin = ORIGIN
    service.store = CredentialStore(service.store.path)
    assert service.execute("status", private(body))["state"] == ("expired" if cause == "expiry" else "stale")
    if result:
        with pytest.raises(EnrollmentError):
            service.execute("ack", ack_body(body, result))
        assert not service.store.authenticate(result["credential"])


@pytest.mark.parametrize("saved", [False, 1, "true", None])
def test_false_storage_ack_never_enables(env, saved):
    service, _ = env
    body, _, result = deliver(env)
    with pytest.raises(EnrollmentError, match="invalid_ack"):
        service.execute("ack", {**ack_body(body, result), "saved": saved})
    assert not service.store.authenticate(result["credential"])
    assert service.execute("status", private(body))["state"] == "delivered"


@pytest.mark.parametrize("action", ["request", "approve", "deliver", "ack", "cancel"])
@pytest.mark.parametrize("after", [False, True])
def test_pre_post_rename_failure_is_atomic(env, monkeypatch, action, after):
    service, owner = env
    body = request_body()
    value = body
    if action != "request":
        row = service.execute("request", body)
        value = {"request_id": row["request_id"], "user_code": row["user_code"]}
    if action not in ("request", "approve"):
        service.execute("approve", value, owner)
        value = private(body)
    result = None
    if action in ("ack", "cancel"):
        result = service.execute("deliver", value)
        value = ack_body(body, result) if action == "ack" else value
    before = service.store.path.read_text()
    save = auth_store.atomic_private_json

    def fail(path, payload):
        if after:
            save(path, payload)
        raise OSError("synthetic durable store failure")

    monkeypatch.setattr(auth_store, "atomic_private_json", fail)
    with pytest.raises(OSError):
        service.execute(action, value, owner)
    disk = CredentialStore(service.store.path)
    assert disk.records == service.store.records
    assert disk.integration == service.store.integration
    assert disk.lifecycle == service.store.lifecycle
    if not after:
        assert service.store.path.read_text() == before
    if result:
        assert bool(disk.authenticate(result["credential"])) is (after and action == "ack")
    if action == "deliver" and after:
        row = disk.integration["requests"][body["request_id"]]
        assert row["state"] == "delivered"
        assert not next(r for r in disk.records if r.id == row["credential_id"]).enabled


def test_concurrent_approval_delivery_and_replay(env):
    service, owner = env
    body, approval = prepare(env)

    def run(action):
        try:
            return service.execute(action, approval if action == "approve" else private(body), owner)
        except EnrollmentError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, ["approve", "deliver"] * 8))
    issued = [r for r in results if r and "credential" in r]
    assert len(issued) == 1
    assert len([r for r in service.store.records if r.subject == issued[0]["agent_id"]]) == 1


@pytest.mark.parametrize("competing", ["ack", "cancel"])
def test_revoke_race_never_resurrects_and_preserves_peers(env, competing):
    service, owner = env
    body, _, result = deliver(env)
    life = Lifecycle(service.store, ORIGIN)

    def run():
        try:
            return service.execute(competing, ack_body(body, result) if competing == "ack" else private(body))
        except EnrollmentError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(run)
        revoke = pool.submit(life.execute, "revoke", {"operation_id": "f" * 32,
                            "role": "integration", "subject": result["agent_id"]}, owner)
        future.result()
        assert revoke.result()["state"] == "revoked"
    assert not service.store.authenticate(result["credential"])
    assert service.store.authenticate("synthetic-integration")
    with pytest.raises(EnrollmentError):
        service.execute("ack", ack_body(body, result))
    with service.store.transaction():
        service.store.replace(tuple(replace(r, enabled=True) for r in service.store.records))
    assert not service.store.authenticate(result["credential"])


def test_rotation_and_routing_metadata_survive_independently(env):
    service, owner = env
    body, _, result = deliver(env)
    service.execute("ack", ack_body(body, result))
    agent = agent_registry.get_by_id(result["agent_id"])
    assert agent and not agent.active and not hasattr(agent, "tokenHash")
    registry_data = json.loads((service.store.path.parent / "agents.json").read_text())
    assert any(a["id"] == result["agent_id"] for a in registry_data["agents"])
    assert "active_agent" not in service.store.integration
    assert agent_registry.activate(agent.id)
    assert agent_registry.get_active().id == agent.id
    service.store = CredentialStore(service.store.path)
    assert agent_registry.get_active().id == agent.id
    life = Lifecycle(service.store, ORIGIN)
    control = {"operation_id": "a" * 32, "role": "integration", "subject": agent.id}
    assert life.execute("rotate", control, owner)["state"] == "queued"
    resolve = lambda: service.store.authenticate(result["credential"])
    assert life.execute("poll", {}, resolve)["state"] == "pending"
    rotated = life.execute("deliver", {"operation_id": "a" * 32}, resolve)
    replacement = lambda: service.store.authenticate(rotated["credential"])
    life.execute("ack", {"operation_id": "a" * 32, "saved": True}, replacement)
    service.sweep()
    assert service.execute("status", private(body))["state"] == "completed"
    assert not resolve() and replacement()
    with pytest.raises(EnrollmentError, match="forbidden"):
        life.execute("rotate", {**control, "operation_id": "b" * 32}, replacement)
    life.execute("revoke", {**control, "operation_id": "c" * 32}, owner)
    service.sweep()
    assert service.execute("status", private(body))["state"] == "revoked"
    assert not replacement()
    assert service.store.authenticate("synthetic-integration")


def test_expired_unissued_requests_prune_without_admission_replay(env, monkeypatch):
    service, _ = env
    body = request_body()
    service.execute("request", body)
    monkeypatch.setattr(integration.time, "time", lambda: body["expires_at"] + 1)
    service.execute("request", request_body(2))
    assert body["request_id"] not in service.store.integration["requests"]
    with pytest.raises(EnrollmentError, match="unavailable"):
        service.execute("request", body)


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_http_owner_csrf_native_boundary_and_no_cors(tmp_path, monkeypatch, scheme):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    for key in ("OPERATOR_TOKEN", "OWNER_HTTPS_ORIGIN", "OWNER_HTTP_ORIGIN", "OWNER_TRUSTED_PROXIES"):
        monkeypatch.delenv(key, raising=False)
    origin = scheme + "://owner.example"
    monkeypatch.setenv("OWNER_" + scheme.upper() + "_ORIGIN", origin)
    headers = {"Host": "owner.example", "Origin": origin}
    if scheme == "https":
        monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
        headers["X-Forwarded-Proto"] = "https"
    config.reset_config()
    app = make_http_app()
    async with TestClient(TestServer(app)) as http:
        owner = app[OWNER]
        claim = owner.claim(owner.console_claim())
        owner.acknowledge(claim["save_acknowledgement"], True)
        cookie, session = owner.login(claim["operator_token"])
        cookie_key = COOKIE if scheme == "https" else LAN_COOKIE
        owner_headers = {**headers, "Cookie": cookie_key + "=" + cookie, "X-CSRF-Token": session.csrf}
        body = {**request_body(), "origin": origin}
        path = "/api/integrations/v1/"
        response = await http.post(path + "request", headers=headers, json=body)
        assert response.status == 200
        row = await response.json()
        assert "Access-Control-Allow-Origin" not in response.headers
        assert response.headers["Cache-Control"] == "no-store"
        approval = {"request_id": row["request_id"], "user_code": row["user_code"]}
        for changes in ({"Origin": "http://evil.invalid"}, {"X-CSRF-Token": "bad"}, {"Host": "evil.invalid"}):
            assert (await http.post(path + "approve", headers={**owner_headers, **changes}, json=approval)).status == 403
        assert (await http.post(path + "approve", headers=headers, json=approval)).status == 401
        assert (await http.post(path + "approve", headers=owner_headers, json=approval)).status == 200
        assert (await http.post(path + "deliver", headers=owner_headers, json=private(body))).status == 400
        result = await (await http.post(path + "deliver", headers=headers, json=private(body))).json()
        store = app[INTEGRATION].store
        assert not store.authenticate(result["credential"])
        assert (await http.post(path + "ack", headers=headers, json=ack_body(body, result))).status == 200
        bearer = {**headers, "Authorization": "Bearer " + result["credential"]}
        assert (await http.get("/api/devices", headers=bearer)).status == 200
        assert (await http.get("/api/agents", headers=bearer)).status == 403
        assert (await http.post(path + "approve", headers=bearer, json=approval)).status == 400
        assert (await http.post(path + "status?credential=synthetic", headers=headers, json=private(body))).status == 403
        assert (await http.post(path + "status", headers=headers, data='{"request_id":1,"request_id":2}',
                                skip_auto_headers={"Content-Type"})).status == 400
    config.reset_config()


@pytest.mark.parametrize("action", ["rotate", "revoke"])
async def test_retiring_agent_connected_before_activation_tears_down_dependents(
    env, monkeypatch, action, alternate_agent
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import vauxr.auth.connections as auth_connections
    import vauxr.devices.registry as device_registry
    from vauxr.agents.server import AgentServer, _Connection

    service, owner = env
    body, _, issued = deliver(env)
    service.execute("ack", ack_body(body, issued))
    server = AgentServer()
    socket = SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock())
    connection = _Connection(socket)
    await server._handle_auth(connection, issued["credential"])
    try:
        assert not connection.agent.active
        assert agent_registry.activate(issued["agent_id"])
        assert server.is_active_connected()
        errors = []
        server.add_response_listener("speaker", {"on_error": lambda *args: errors.append(args)})
        abort = asyncio.Event()
        server.retain_media_turn(issued["agent_id"], abort)
        monkeypatch.setattr(device_registry, "get_all", lambda: [SimpleNamespace(id="speaker")])
        monkeypatch.setattr(config, "get_config", lambda: SimpleNamespace(realtime=SimpleNamespace(enabled=False)))
        lifecycle = Lifecycle(service.store, ORIGIN)
        control = {"operation_id": "a" * 32, "role": "integration", "subject": issued["agent_id"]}
        lifecycle.execute(action, control, owner)
        if action == "rotate":
            current = lambda: service.store.authenticate(issued["credential"])
            assert lifecycle.execute("poll", {}, current)["state"] == "pending"
            replacement = lifecycle.execute("deliver", {"operation_id": control["operation_id"]}, current)
            lifecycle.execute("ack", {"operation_id": control["operation_id"], "saved": True},
                              lambda: service.store.authenticate(replacement["credential"]))
            assert service.store.authenticate(replacement["credential"])
        if action == "revoke":
            assert agent_registry.get_active() is None
            assert agent_registry.activate(alternate_agent.id)
            assert agent_registry.get_active().id == alternate_agent.id
            server.add_response_listener("alternate-speaker", {"on_error": lambda *args: errors.append(args)})
            monkeypatch.setattr(device_registry, "get_all", lambda: [
                SimpleNamespace(id="speaker"), SimpleNamespace(id="alternate-speaker")])
        await auth_connections.disconnect_stale(service.store)
        socket.close.assert_awaited_once()
        assert errors == [("speaker", "integration_revoked")]
        assert abort.is_set()
        assert not server.is_active_connected()
    finally:
        auth_connections.release(connection.authority)


@pytest.fixture
def alternate_agent(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    config.reset_config()
    agent_registry._reset_for_tests()
    agent = agent_registry.Agent("alternate", "Alternate", "openclaw", True, "2026-10-03T00:00:00Z")
    agent_registry._set_active_for_tests(agent)
    yield agent
    agent_registry._reset_for_tests()
    config.reset_config()


def assert_retired_routing(service, agent_id, alternate):
    assert "active_agent" not in service.store.integration
    assert "active_agent" not in CredentialStore(service.store.path).integration
    persisted = json.loads((service.store.path.parent / "agents.json").read_text())
    assert persisted["active_agent"] == ""
    assert agent_id not in {row["id"] for row in persisted["agents"]}
    assert agent_registry.get_by_id(agent_id) is None
    assert agent_id not in {c.id for c in agent_registry.get_all()}
    assert agent_registry.get_active() is None
    assert not next(c for c in agent_registry.get_all() if c.id == alternate.id).active
    assert not agent_registry.activate(agent_id)
    assert agent_registry.get_active() is None


def test_owner_revoke_clears_selection_before_sweep_and_restart(env, alternate_agent):
    service, owner = env
    body, _, result = deliver(env)
    service.execute("ack", ack_body(body, result))
    assert agent_registry.activate(result["agent_id"])
    assert agent_registry.get_active().id == result["agent_id"]
    assert not next(c for c in agent_registry.get_all() if c.id == alternate_agent.id).active
    Lifecycle(service.store, ORIGIN).execute("revoke", {
        "operation_id": "d" * 32, "role": "integration", "subject": result["agent_id"]}, owner)
    assert_retired_routing(service, result["agent_id"], alternate_agent)
    service.sweep()
    service.store = CredentialStore(service.store.path)
    assert service.store.integration["requests"][body["request_id"]]["state"] == "revoked"
    assert_retired_routing(service, result["agent_id"], alternate_agent)


@pytest.mark.parametrize("cause", ["expiry", "origin", "owner", "revoked"])
@pytest.mark.parametrize("after", [False, True])
def test_unfinished_credential_retirement_is_atomic(env, alternate_agent, monkeypatch, cause, after):
    service, _ = env
    body, _, result = deliver(env)
    # An unfinished credential must remain unusable across durable-write failures.
    payload = json.loads(service.store.path.read_text())
    auth_store.atomic_private_json(service.store.path, payload)
    service.store.load()
    if cause == "expiry":
        monkeypatch.setattr(integration.time, "time", lambda: body["expires_at"])
    elif cause == "origin":
        service.origin = "http://changed.example"
    elif cause == "owner":
        payload["owner"]["generation"] = "b" * 32
        auth_store.atomic_private_json(service.store.path, payload)
    elif cause == "revoked":
        payload["lifecycle"] = Lifecycle(service.store, ORIGIN)._state()
        payload["lifecycle"]["blocked"].append(auth_store.verifier(result["credential"]))
        auth_store.atomic_private_json(service.store.path, payload)
    before = service.store.path.read_text()
    save = auth_store.atomic_private_json

    def fail(path, value):
        if after:
            save(path, value)
        raise OSError("synthetic durable store failure")

    monkeypatch.setattr(auth_store, "atomic_private_json", fail)
    with pytest.raises(OSError, match="synthetic"):
        service.sweep()
    disk = CredentialStore(service.store.path)
    assert service.store.integration == disk.integration
    assert service.store.lifecycle == disk.lifecycle
    assert service.store.records == disk.records
    if not after:
        assert service.store.path.read_text() == before
    else:
        assert "active_agent" not in disk.integration
        assert not disk.authenticate(result["credential"])
        assert disk.integration["requests"][body["request_id"]]["state"] in {"expired", "stale", "revoked"}
    monkeypatch.setattr(auth_store, "atomic_private_json", save)
    service.sweep()
    expected = {"expiry": "expired", "origin": "stale", "owner": "stale", "revoked": "revoked"}[cause]
    assert service.store.integration["requests"][body["request_id"]]["state"] == expected
    assert not service.store.authenticate(result["credential"])
    assert agent_registry.get_by_id(result["agent_id"]) is None
    assert agent_registry.get_active().id == alternate_agent.id


@pytest.mark.parametrize("state", sorted(integration.TERMINAL - {"completed"}) + ["pending", "approved", "delivered"])
def test_invalid_credential_bearing_rows_cannot_displace_valid_selection(env, state):
    service, _ = env
    good_body, _, good = deliver(env)
    service.execute("ack", ack_body(good_body, good))
    assert agent_registry.activate(good["agent_id"])
    body, _, invalid = deliver(env, 2)
    with service.store.transaction():
        service.store.integration["requests"][body["request_id"]]["state"] = state
        # Even an enabled credential does not make an unfinished/terminal row routable.
        service.store.replace(tuple(replace(r, enabled=True) for r in service.store.records))
    before = service.store.path.read_text()
    assert agent_registry.get_by_id(invalid["agent_id"]) is None
    assert not agent_registry.activate(invalid["agent_id"])
    registry_data = json.loads((service.store.path.parent / "agents.json").read_text())
    assert registry_data["active_agent"] == good["agent_id"]
    assert service.store.path.read_text() == before
    assert agent_registry.get_active().id == good["agent_id"]


@pytest.mark.parametrize("invalidity", ["disabled", "blocked"])
def test_completed_row_requires_current_authority(env, alternate_agent, invalidity):
    service, _ = env
    body, _, result = deliver(env)
    service.execute("ack", ack_body(body, result))
    assert agent_registry.activate(result["agent_id"])
    with service.store.transaction():
        records = service.store.records
        if invalidity == "blocked":
            service.store.lifecycle = Lifecycle(service.store, ORIGIN)._state()
            service.store.lifecycle["blocked"].append(auth_store.verifier(result["credential"]))
        else:
            records = tuple(replace(r, enabled=False) if r.id == result["credential_id"] else r for r in records)
        service.store.replace(records)
    assert_retired_routing(service, result["agent_id"], alternate_agent)


@pytest.mark.parametrize("after_rename", [False, True])
def test_owner_revoke_fsync_failure_keeps_routing_fail_closed(
    env, alternate_agent, monkeypatch, after_rename
):
    service, owner = env
    body, _, result = deliver(env)
    service.execute("ack", ack_body(body, result))
    assert agent_registry.activate(result["agent_id"])
    before = service.store.path.read_bytes()
    fsync = os.fsync

    def fail(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode) == after_rename:
            raise OSError("synthetic fsync failure")
        fsync(fd)

    control = {"operation_id": "d" * 32, "role": "integration", "subject": result["agent_id"]}
    with monkeypatch.context() as patch:
        patch.setattr(auth_store.os, "fsync", fail)
        with pytest.raises(OSError, match="synthetic fsync"):
            Lifecycle(service.store, ORIGIN).execute("revoke", control, owner)
    disk = CredentialStore(service.store.path)
    assert service.store.integration == disk.integration
    assert service.store.lifecycle == disk.lifecycle
    assert service.store.records == disk.records
    assert not list(service.store.path.parent.glob(".auth-*"))
    if after_rename:
        assert not disk.authenticate(result["credential"])
        assert disk.lifecycle["operations"][control["operation_id"]]["state"] == "revoked"
        assert_retired_routing(service, result["agent_id"], alternate_agent)
    else:
        assert service.store.path.read_bytes() == before
        assert disk.authenticate(result["credential"])
        assert agent_registry.get_active().id == result["agent_id"]
    Lifecycle(service.store, ORIGIN).execute("revoke", control, owner)
    assert_retired_routing(service, result["agent_id"], alternate_agent)


@pytest.mark.parametrize("finish", ["ack", "overlap_expiry", "queued_expiry"])
def test_rotation_preserves_valid_routing_and_retires_only_unusable_agent(
    env, alternate_agent, monkeypatch, finish
):
    service, owner = env
    body, _, result = deliver(env)
    service.execute("ack", ack_body(body, result))
    agent_id = result["agent_id"]
    assert agent_registry.activate(agent_id)
    life = Lifecycle(service.store, ORIGIN)
    control = {"operation_id": "a" * 32, "role": "integration", "subject": agent_id}
    queued = life.execute("rotate", control, owner)

    def assert_selected():
        service.sweep()
        assert service.store.integration["requests"][body["request_id"]]["state"] == "completed"
        assert "active_agent" not in CredentialStore(service.store.path).integration
        assert json.loads((service.store.path.parent / "agents.json").read_text())["active_agent"] == agent_id
        assert agent_registry.get_active().id == agent_id
        assert agent_registry.activate(agent_id)

    assert_selected()
    original = lambda: service.store.authenticate(result["credential"])
    if finish == "queued_expiry":
        monkeypatch.setattr(integration.time, "time", lambda: queued["expires_at"])
        life.sweep()
        assert original()
        assert_selected()
        return
    life.execute("poll", {}, original)
    rotated = life.execute("deliver", {"operation_id": control["operation_id"]}, original)
    assert_selected()
    replacement = lambda: service.store.authenticate(rotated["credential"])
    if finish == "overlap_expiry":
        monkeypatch.setattr(integration.time, "time", lambda: rotated["overlap_until"])
        # Read-time filtering protects routing before maintenance persists expiry.
        assert agent_registry.get_active() is None
        assert not agent_registry.activate(agent_id)
        life.sweep()
        assert_retired_routing(service, agent_id, alternate_agent)
        assert not original() and not replacement()
    else:
        life.execute("ack", {"operation_id": control["operation_id"], "saved": True}, replacement)
        life.sweep()
        assert not original() and replacement()
        # Enrollment expiry / owner-origin changes do not invalidate a completed row.
        monkeypatch.setattr(integration.time, "time", lambda: rotated["overlap_until"] + 1)
        service.origin = "http://changed.example"
        with service.store.transaction():
            service.store.save_owner({**service.store.owner, "generation": "b" * 32})
        service.store = CredentialStore(service.store.path)
        assert_selected()
        assert replacement()


@pytest.mark.parametrize("disconnect_socket", [False, True])
@pytest.mark.parametrize("revoke", [False, True])
@pytest.mark.parametrize("replacement_turn", [False, True])
async def test_revoke_after_response_end_aborts_only_originating_media(
    env, alternate_agent, monkeypatch, replacement_turn, disconnect_socket, revoke
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import vauxr.auth.connections as auth_connections
    import vauxr.devices.registry as device_registry
    import vauxr.pipeline as pipeline
    from tests.test_pipeline import FakeWs
    from vauxr.agents.server import AgentServer, _Connection

    service, owner = env
    body, _, issued = deliver(env)
    service.execute("ack", ack_body(body, issued))
    server = AgentServer()
    from aiohttp import WSMsgType

    disconnected, authenticated = asyncio.Event(), asyncio.Event()

    class AgentSocket:
        closed = False

        async def send_str(self, text):
            authenticated.set()

        async def close(self):
            self.closed = True
            disconnected.set()

        async def __aiter__(self):
            yield SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps({
                "type": "agent.auth", "token": issued["credential"]}))
            await disconnected.wait()

    socket = AgentSocket()
    socket_task = asyncio.create_task(server.handle_connection(socket))
    await asyncio.wait_for(authenticated.wait(), 1)
    connection = server._connections[issued["agent_id"]]
    b_body, _, b_issued = deliver(env, 2)
    service.execute("ack", ack_body(b_body, b_issued))
    b_connection = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock()))
    await server._handle_auth(b_connection, b_issued["credential"])
    assert agent_registry.activate(issued["agent_id"])
    ready, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_add = server.add_response_listener
    original_done = pipeline.SegmentQueue.done

    def add(device_id, listener):
        original_add(device_id, listener)
        ready.set()

    async def done(queue):
        # This barrier proves response.end was consumed and the listener removed.
        assert server.get_response_listener("speaker") is None
        draining.set()
        await original_done(queue)

    async def synthesize(*args, **kwargs):
        await release.wait()
        yield b"retired-audio"

    monkeypatch.setattr(server, "add_response_listener", add)
    monkeypatch.setattr(pipeline.SegmentQueue, "done", done)
    monkeypatch.setattr(pipeline, "synthesize", synthesize)
    ws = FakeWs()
    device = device_registry.register("speaker", ws=ws)
    abort = asyncio.Event()
    device.abort_event = abort
    task = asyncio.create_task(pipeline.run_text_turn("speaker", "hello", ws, None, server, abort))
    replacement_abort = asyncio.Event()
    try:
        await asyncio.wait_for(ready.wait(), 1)
        listener = server.get_response_listener("speaker")
        listener["on_delta"]("a", "Queued speech.")
        listener["on_end"]("a")
        await asyncio.wait_for(draining.wait(), 1)
        assert not task.done() and not abort.is_set()
        media_authority = server._media_authorities[abort]
        if disconnect_socket:
            await socket.close()
            await asyncio.wait_for(socket_task, 1)
            assert connection.authority not in auth_connections._connections
            assert media_authority in auth_connections._connections
            assert issued["agent_id"] not in server._connections
        # Switch selection before revocation; optionally replace this same device's turn.
        assert agent_registry.activate(b_issued["agent_id"])
        replacement_listener = {"on_delta": lambda *args: None, "on_end": lambda *args: None,
                                "on_error": lambda *args: pytest.fail("replacement notified")}
        if replacement_turn:
            device.abort_event = replacement_abort
            server.retain_media_turn(b_issued["agent_id"], replacement_abort)
            server.add_response_listener("speaker", replacement_listener)
        if revoke:
            Lifecycle(service.store, ORIGIN).execute(
                "revoke", {"operation_id": "e" * 32, "role": "integration", "subject": issued["agent_id"]},
                owner)
            from vauxr.provisioning.lifecycle_http import LIFECYCLE, disconnect_media

            await disconnect_media({LIFECYCLE: SimpleNamespace(store=service.store)})
        assert abort.is_set() is revoke
        assert not replacement_abort.is_set()
        if replacement_turn:
            assert device.abort_event is replacement_abort
        # The completion hook need only assert removal for the first drain boundary.
        monkeypatch.setattr(pipeline.SegmentQueue, "done", original_done)
        release.set()
        await asyncio.wait_for(task, 1)
        assert bool(ws.binary) is not revoke
        assert any(msg["type"] == "audio.end" for msg in ws.json_messages()) is not revoke
        assert abort not in server._media_turns
        assert abort not in server._media_authorities
        assert media_authority not in auth_connections._connections
        await media_authority.close()  # A stale teardown snapshot must be harmless after completion.
        assert abort.is_set() is revoke
        assert not replacement_abort.is_set()
        if replacement_turn:
            assert server.get_response_listener("speaker") is replacement_listener
            assert server._media_turns[replacement_abort] == b_issued["agent_id"]
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.release_media_turn(replacement_abort)
        await socket.close()
        await asyncio.wait_for(socket_task, 1)
        auth_connections.release(connection.authority)
        auth_connections.release(b_connection.authority)
        device_registry.reset()


async def test_switch_to_b_cannot_dispatch_to_a_listener_while_a_teardown_held(env, alternate_agent):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    import vauxr.auth.connections as auth_connections
    from vauxr.agents.server import AgentServer, _Connection

    service, owner = env
    server = AgentServer()
    connections = []
    for index in (1, 2):
        body, _, issued = deliver(env, index)
        service.execute("ack", ack_body(body, issued))
        conn = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock()))
        await server._handle_auth(conn, issued["credential"])
        connections.append(conn)
    a, b = connections
    # Select A, then explicitly switch to B after retiring A.
    agent_registry._set_active_for_tests(b.agent)
    assert agent_registry.activate(a.agent.id)
    listener = {"on_delta": Mock(), "on_end": Mock(), "on_error": Mock()}
    server.add_response_listener("speaker", listener)
    entered, release = asyncio.Event(), asyncio.Event()
    original_close = a.authority.close

    async def held_close():
        entered.set()
        await release.wait()
        await original_close()

    a.authority.close = held_close
    Lifecycle(service.store, ORIGIN).execute(
        "revoke", {"operation_id": "f" * 32, "role": "integration", "subject": a.agent.id}, owner)
    assert agent_registry.get_active() is None
    assert agent_registry.activate(b.agent.id)
    teardown = asyncio.create_task(auth_connections.disconnect_stale(service.store))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert agent_registry.get_active().id == b.agent.id
        assert server.is_active_connected()
        for kind in ("delta", "end", "error"):
            await server._handle_authenticated_message(b, {
                "type": "agent.response." + kind, "deviceId": "speaker", "runId": "b",
                "text": "Wrong origin", "message": "Wrong origin"})
        for callback in listener.values():
            callback.assert_not_called()
        b.ws.close.assert_not_awaited()
        release.set()
        await asyncio.wait_for(teardown, 1)
        listener["on_error"].assert_called_once_with("speaker", "integration_revoked")
    finally:
        release.set()
        await asyncio.gather(teardown, return_exceptions=True)
        for conn in connections:
            auth_connections.release(conn.authority)


@pytest.mark.parametrize("finish", ["drain", "revoke", "switch", "retry"])
async def test_realtime_disconnected_agent_retains_exact_peer_until_drain(env, monkeypatch, finish):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import vauxr.auth.connections as auth_connections
    import vauxr.realtime.session as realtime_session
    from vauxr.agents.server import AgentServer, _Connection

    service, owner = env
    server = AgentServer()
    manager = realtime_session.RealtimeManager()
    monkeypatch.setattr(realtime_session, "get_manager", lambda: manager)
    connections = []
    for index in (1, 2):
        body, _, issued = deliver(env, index)
        service.execute("ack", ack_body(body, issued))
        conn = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock()))
        await server._handle_auth(conn, issued["credential"])
        connections.append(conn)
    a, b = connections
    assert agent_registry.activate(a.agent.id)
    old = realtime_session.RealtimeSession("speaker", server)
    replacement = realtime_session.RealtimeSession("speaker", server)
    old._connection = SimpleNamespace(disconnect=AsyncMock(), audio_input_track=lambda: None)
    replacement._connection = SimpleNamespace(disconnect=AsyncMock(), audio_input_track=lambda: None)
    try:
        complete = await old._agent_turn_complete_callback()
        abort, = old._agent_media
        authority = server._media_authorities[abort]
        old._bot_speaking = 1  # Hold playback independently of response.end.
        await complete(False, "Queued A speech")
        assert len(old._pending_ends) == 1
        assert authority in auth_connections._connections
        auth_connections.release(a.authority)
        server._connections.pop(a.agent.id)
        assert agent_registry.activate(b.agent.id)
        if finish == "switch":
            # A shared Pipecat queue must retire before accepting a different origin.
            assert await old._agent_turn_complete_callback() is None
            assert old._closed
        manager._sessions["speaker"] = replacement
        await replacement._agent_turn_complete_callback()
        b_abort, = replacement._agent_media
        if finish == "drain":
            old._bot_speaking = 0
            await complete.output_drained()
            assert not abort.is_set()
            old._connection.disconnect.assert_not_awaited()
        else:
            Lifecycle(service.store, ORIGIN).execute(
                "revoke", {"operation_id": "d" * 32, "role": "integration", "subject": a.agent.id}, owner)
            if finish == "retry":
                old._connection.disconnect.side_effect = [RuntimeError("synthetic teardown failure"), None]
                with pytest.raises(RuntimeError, match="transport_teardown_unavailable"):
                    await auth_connections.disconnect_stale(service.store)
                assert abort.is_set()
                assert authority in auth_connections._connections
                assert server._media_turns[abort] == a.agent.id
                assert not b_abort.is_set()
            await auth_connections.disconnect_stale(service.store)
            if finish in {"revoke", "retry"}:
                assert abort.is_set()
            assert old._connection.disconnect.await_count == (2 if finish == "retry" else 1)
        await authority.close()  # Normal completion must also invalidate captured teardown callbacks.
        assert abort not in server._media_turns
        assert abort not in server._media_authorities
        assert authority not in auth_connections._connections
        assert not old._agent_media
        assert not b_abort.is_set()
        assert server._media_turns[b_abort] == b.agent.id
        assert manager._sessions["speaker"] is replacement
        replacement._connection.disconnect.assert_not_awaited()
    finally:
        await old.close()
        await replacement.close()
        for conn in connections:
            auth_connections.release(conn.authority)


@pytest.mark.parametrize("kind", ["delta", "end", "error"])
async def test_response_dispatch_requires_principal_agent_ownership(env, kind):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    import vauxr.auth.connections as auth_connections
    from vauxr.agents.server import AgentServer, _Connection

    service, _ = env
    server = AgentServer()
    connections = []
    for index in (1, 2):
        body, _, issued = deliver(env, index)
        service.execute("ack", ack_body(body, issued))
        conn = _Connection(SimpleNamespace(closed=False, send_str=AsyncMock(), close=AsyncMock()))
        await server._handle_auth(conn, issued["credential"])
        connections.append(conn)
    a, b = connections
    try:
        assert agent_registry.activate(a.agent.id)
        listener = {"on_delta": Mock(), "on_end": Mock(), "on_error": Mock()}
        server.add_response_listener("speaker", listener)
        # Even a current, scoped B credential cannot speak as registered A.
        a.principal = b.principal
        await server._handle_authenticated_message(a, {
            "type": "agent.response." + kind, "deviceId": "speaker", "runId": "a",
            "text": "Wrong owner", "message": "Wrong owner"})
        for callback in listener.values():
            callback.assert_not_called()
        a.ws.close.assert_awaited_once()
        b.ws.close.assert_not_awaited()
    finally:
        for conn in connections:
            auth_connections.release(conn.authority)
