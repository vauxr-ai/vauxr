"""Phase 6: HTTP API skeleton — GET /api/devices + auth."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.config as cfg_mod
import vauxr.devices.registry as registry
from vauxr.web.server import make_http_app
from tests.auth_helpers import owner_headers


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path):
    cfg_mod.reset_config()
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("DEVICE_TOKEN", "http-test-token")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    from vauxr.auth.policy import Role
    from tests.auth_helpers import seed
    seed("http-test-token", Role.OWNER, "owner")
    registry.reset()
    yield
    registry.reset()
    cfg_mod.reset_config()


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    app = make_http_app()
    server = TestServer(app)
    async with TestClient(server) as c:
        yield c


async def test_devices_requires_auth(client: TestClient) -> None:
    res = await client.get("/api/devices")
    assert res.status == 401
    body = await res.json()
    assert body == {"error": "unauthorized"}


async def test_devices_wrong_bearer(client: TestClient) -> None:
    res = await client.get("/api/devices", headers={"Authorization": "Bearer wrong-token"})
    assert res.status == 401


async def test_devices_empty(client: TestClient) -> None:
    res = await client.get(
        "/api/devices",
        headers=owner_headers(client),
    )
    assert res.status == 200
    body = await res.json()
    assert body == []


async def test_devices_lists_registered(client: TestClient) -> None:
    entry = registry.register("kitchen", ws=object(), name="Kitchen")
    entry.last_seen = datetime(2026, 5, 17, 12, 0, 0, tzinfo=UTC)
    entry.state = "listening"

    res = await client.get(
        "/api/devices",
        headers=owner_headers(client),
    )
    assert res.status == 200
    body = await res.json()
    assert body == [
        {
            "id": "kitchen",
            "name": "Kitchen",
            "state": "listening",
            "volume": None,
            "lastSeen": "2026-05-17T12:00:00Z",
            "config": {"pipeline_mode": "pipeline", "voice_mode": "webrtc"},
        }
    ]


async def test_cors_options_preflight(client: TestClient) -> None:
    res = await client.options(
        "/api/devices",
        headers={
            "Origin": "https://example.test",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert res.status == 204
    assert res.headers["Access-Control-Allow-Origin"] == "*"
    assert "GET" in res.headers["Access-Control-Allow-Methods"]


async def test_cors_headers_on_responses(client: TestClient) -> None:
    res = await client.get(
        "/api/devices", headers=owner_headers(client)
    )
    assert "Access-Control-Allow-Origin" not in res.headers


@pytest.mark.parametrize("value", [None, True, 1, [], {}, "Realtime", "unknown"])
async def test_pipeline_mode_strict_validation(client, value):
    registry.register("mode-test", ws=None)
    response = await client.patch("/api/devices/mode-test", json={"pipeline_mode": value},
                                  headers=owner_headers(client))
    assert response.status == 400
    assert "pipeline_mode" not in registry.get_config_for("mode-test")


@pytest.mark.parametrize("mode, canonical", [
    ("realtime", "live"), ("live", "live"),
    ("standard", "pipeline"), ("pipeline", "pipeline"),
])
async def test_pipeline_mode_patch_persists(client, mode, canonical):
    registry.register("mode-test", ws=None)
    response = await client.patch("/api/devices/mode-test", json={"pipeline_mode": mode},
                                  headers=owner_headers(client))
    assert response.status == 200
    assert (await response.json())["config"]["pipeline_mode"] == canonical
    registry.load_configs()
    assert registry.get_config_for("mode-test")["pipeline_mode"] == canonical


@pytest.mark.parametrize("value", [None, True, 1, [], {}, "standard", "WebRTC", "unknown"])
async def test_voice_mode_strict_validation(client, value):
    registry.register("mode-test", ws=None)
    response = await client.patch(
        "/api/devices/mode-test", json={"voice_mode": value}, headers=owner_headers(client)
    )
    assert response.status == 400
    assert registry.get_config_for("mode-test") == {}


@pytest.mark.parametrize(
    "mode, expected",
    [
        ("websocket", {"transport_mode": "websocket", "pipeline_mode": "pipeline", "barge_in": False}),
        ("webrtc", {"transport_mode": "webrtc", "pipeline_mode": "pipeline"}),
        ("realtime", {"transport_mode": "webrtc", "pipeline_mode": "live"}),
    ],
)
async def test_voice_mode_patch_persists_atomic_device_policy(client, mode, expected):
    registry.register("mode-test", ws=None)
    response = await client.patch(
        "/api/devices/mode-test", json={"voice_mode": mode}, headers=owner_headers(client)
    )
    assert response.status == 200
    assert (await response.json())["config"]["voice_mode"] == ("live" if mode == "realtime" else mode)
    registry.load_configs()
    assert registry.get_config_for("mode-test") == expected


@pytest.mark.parametrize(
    "mode, legacy_pipeline, expected_pipeline, expected_barge_in",
    [
        ("websocket", "realtime", "pipeline", False),
        ("webrtc", "realtime", "pipeline", True),
        ("realtime", "standard", "live", True),
        ("live", "standard", "live", True),
    ],
)
async def test_voice_mode_takes_precedence_over_overlapping_fields(
    client, mode, legacy_pipeline, expected_pipeline, expected_barge_in,
):
    registry.register("mode-test", ws=None)
    response = await client.patch(
        "/api/devices/mode-test",
        json={"voice_mode": mode, "pipeline_mode": legacy_pipeline, "barge_in": True},
        headers=owner_headers(client),
    )
    assert response.status == 200
    config = (await response.json())["config"]
    assert config["voice_mode"] == ("live" if mode == "realtime" else mode)
    assert config["pipeline_mode"] == expected_pipeline
    assert config["barge_in"] is expected_barge_in
    registry.load_configs()
    assert registry.get_config_for("mode-test") == {
        "transport_mode": "websocket" if mode == "websocket" else "webrtc",
        "pipeline_mode": expected_pipeline,
        "barge_in": expected_barge_in,
    }


async def test_routine_get_list_polling_logs_at_debug_not_info(client, caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="vauxr.http")
    caplog.clear()
    resp_agents = await client.get("/api/agents", headers=owner_headers(client))
    assert resp_agents.status == 200
    resp_devices = await client.get("/api/devices", headers=owner_headers(client))
    assert resp_devices.status == 200

    http_records = [r for r in caplog.records if r.name == "vauxr.http"]
    assert not any(
        r.levelno >= logging.INFO and ("agents listed" in r.getMessage() or "devices listed" in r.getMessage())
        for r in http_records
    )
    assert any(
        r.levelno == logging.DEBUG and "200 agents listed:" in r.getMessage()
        for r in http_records
    )
    assert any(
        r.levelno == logging.DEBUG and "200 devices listed:" in r.getMessage()
        for r in http_records
    )


async def test_devices_include_offline_excludes_by_default_and_deduplicates(
    client: TestClient,
) -> None:
    from vauxr.auth.policy import Role
    from vauxr.auth.service import get_store
    from vauxr.auth.store import Credential, verifier

    # Seed connected device, offline paired device (with rotated old + active creds),
    # retired/revoked device, and an integration credential (must never appear).
    store = get_store()
    with store.transaction():
        store.replace((
            *store.records,
            Credential("cred-kitchen", Role.DEVICE, "kitchen", verifier("tok-kitchen"), enabled=True),
            Credential("cred-study-old", Role.DEVICE, "study", verifier("tok-study-old"), enabled=False),
            Credential("cred-study-new", Role.DEVICE, "study", verifier("tok-study-new"), enabled=True),
            Credential("cred-patio-revoked", Role.DEVICE, "patio", verifier("tok-patio"), enabled=False),
            Credential("cred-int-1", Role.INTEGRATION, "agent-ext", verifier("tok-int-1"), enabled=True),
        ))

    registry.update_config("study", {"name": "Study Speaker"})
    entry = registry.register("kitchen", ws=object(), name="Kitchen")
    entry.last_seen = datetime(2026, 5, 17, 12, 0, 0, tzinfo=UTC)
    entry.state = "idle"

    # Default GET /api/devices returns connected devices only.
    default_res = await client.get("/api/devices", headers=owner_headers(client))
    assert default_res.status == 200
    default_body = await default_res.json()
    assert [d["id"] for d in default_body] == ["kitchen"]
    assert "connected" not in default_body[0]

    # Explicit include_offline=false matches default behavior.
    false_res = await client.get(
        "/api/devices?include_offline=false", headers=owner_headers(client)
    )
    assert false_res.status == 200
    assert [d["id"] for d in await false_res.json()] == ["kitchen"]

    # include_offline=true appends offline/retired devices, deduplicates connected & multi-cred subjects.
    full_res = await client.get(
        "/api/devices?include_offline=true", headers=owner_headers(client)
    )
    assert full_res.status == 200
    full_body = await full_res.json()
    assert [d["id"] for d in full_body] == ["kitchen", "patio", "study"]

    by_id = {d["id"]: d for d in full_body}
    assert by_id["kitchen"]["state"] == "idle"
    assert by_id["study"]["name"] == "Study Speaker"
    assert by_id["study"]["state"] == "offline"
    assert by_id["study"]["connected"] is False
    assert by_id["study"]["credential_state"] == "active"
    assert by_id["study"]["lastSeen"] is None

    assert by_id["patio"]["name"] == "patio"
    assert by_id["patio"]["state"] == "retired"
    assert by_id["patio"]["connected"] is False
    assert by_id["patio"]["credential_state"] == "retired"
    assert by_id["patio"]["lastSeen"] is None
