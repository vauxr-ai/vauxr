"""Owner-authenticated plugin catalog tests."""

from aiohttp.test_utils import TestClient, TestServer

from tests.auth_helpers import owner_headers
from vauxr.config import reset_config
from vauxr.web.server import make_http_app


async def test_owner_catalog_boundary(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    reset_config()
    try:
        async with TestClient(TestServer(make_http_app())) as client:
            assert (await client.get("/api/plugins")).status == 401
            headers = owner_headers(client)
            response = await client.get("/api/plugins", headers=headers)
            assert response.status == 200
            entries = await response.json()
            assert {p["id"] for p in entries} == {"wyoming", "openai", "openclaw", "vauxr-support", "delegator"}
            by_id = {p["id"]: p for p in entries}
            for bundled_id in ("wyoming", "openai", "openclaw", "vauxr-support", "delegator"):
                assert by_id[bundled_id]["source"] == "bundled"
                assert by_id[bundled_id]["enabled"] is True
                assert by_id[bundled_id]["managed"] is True
            assert by_id["openai"]["multi_instance"] is True
            assert by_id["openclaw"]["capabilities"] == ["connector"]
            assert by_id["vauxr-support"]["capabilities"] == ["agent"]
            assert by_id["vauxr-support"]["capability_grants"] == {
                "client.actions": ["ui.navigate"],
                "webhooks.invoke": [],
            }
            assert by_id["delegator"]["capabilities"] == ["agent"]
            assert by_id["delegator"]["multi_instance"] is True
            assert by_id["delegator"]["capability_grants"] == {
                "webhooks.invoke": [],
                "client.actions": [],
            }
            assert "download" not in by_id["openclaw"]
            assert (await client.get("/api/plugins/openclaw/package", headers=headers)).status == 404
    finally:
        reset_config()
