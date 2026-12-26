"""Phase 12: agent_registry — bcrypt-backed agents + virtual openclaw-direct."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import vauxr.agents.registry as cr
import vauxr.config as cfg_mod
from tests.auth_helpers import create_agent


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    cfg_mod.reset_config()
    monkeypatch.setenv("DEVICE_TOKEN", "tok")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCLAW_URL", "")
    monkeypatch.setenv("OPENCLAW_TOKEN", "")
    cr._reset_for_tests()
    cr.load()
    yield
    cr._reset_for_tests()
    cfg_mod.reset_config()


@pytest.mark.asyncio
async def test_register_persists_metadata_without_credentials() -> None:
    agent, token = await create_agent("Test Agent", "openclaw")
    assert agent.name == "Test Agent"
    assert agent.type == "openclaw"
    assert agent.active is False
    assert agent.id
    assert agent.createdAt
    # Public agent doesn't expose tokenHash.
    assert not hasattr(agent, "tokenHash")
    # Neither the in-memory record nor persistent routing metadata has credentials.
    full = cr.get_by_id(agent.id)
    assert full is not None
    assert not hasattr(full, "tokenHash")
    data = json.loads((Path(cfg_mod.get_config().data_dir) / "agents.json").read_text())
    assert data["agents"][0]["id"] == agent.id
    assert token not in json.dumps(data)
    assert "tokenHash" not in json.dumps(data)


@pytest.mark.asyncio
async def test_token_format() -> None:
    _, token = await create_agent("Test", "openclaw")
    assert re.match(r"^vx_ag_[0-9a-f]{64}$", token)


@pytest.mark.asyncio
async def test_list_omits_token_hash() -> None:
    await create_agent("Agent A", "openclaw")
    listed = cr.get_all()
    assert len(listed) == 1
    assert listed[0].name == "Agent A"
    assert not hasattr(listed[0], "tokenHash")


def test_list_includes_openclaw_direct_when_url_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCLAW_URL", "wss://test:18789")
    cfg_mod.reset_config()
    cr._reset_for_tests()
    cr.load()
    listed = cr.get_all()
    direct = next((c for c in listed if c.id == "openclaw-direct"), None)
    assert direct is not None
    assert direct.type == "openclaw-direct"
    assert direct.builtin is True


def test_list_omits_openclaw_direct_when_url_not_set() -> None:
    listed = cr.get_all()
    assert not any(c.id == "openclaw-direct" for c in listed)


@pytest.mark.asyncio
async def test_activate_deactivates_previous() -> None:
    a, _ = await create_agent("A", "openclaw")
    b, _ = await create_agent("B", "openclaw")

    cr.activate(a.id)
    assert cr.get_by_id(a.id).active is True  # type: ignore[union-attr]
    assert cr.get_by_id(b.id).active is False  # type: ignore[union-attr]

    cr.activate(b.id)
    assert cr.get_by_id(a.id).active is False  # type: ignore[union-attr]
    assert cr.get_by_id(b.id).active is True  # type: ignore[union-attr]


def test_activate_openclaw_direct_without_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCLAW_URL", "wss://test:18789")
    cfg_mod.reset_config()
    cr._reset_for_tests()
    cr.load()
    assert cr.activate("openclaw-direct") is True
    active = cr.get_active()
    assert active is not None
    assert active.id == "openclaw-direct"


@pytest.mark.asyncio
async def test_activating_agent_deactivates_openclaw_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCLAW_URL", "wss://test:18789")
    cfg_mod.reset_config()
    cr._reset_for_tests()
    cr.load()
    cr.activate("openclaw-direct")
    assert cr.get_active().id == "openclaw-direct"  # type: ignore[union-attr]

    ch, _ = await create_agent("My Agent", "openclaw")
    cr.activate(ch.id)
    assert cr.get_active().id == ch.id  # type: ignore[union-attr]
    direct = cr.get_by_id("openclaw-direct")
    assert direct is not None and direct.active is False


@pytest.mark.asyncio
async def test_delete() -> None:
    ch, _ = await create_agent("Doomed", "openclaw")
    assert len(cr.get_all()) == 1
    assert cr.remove(ch.id) is True
    assert cr.get_all() == []


def test_delete_nonexistent_returns_false() -> None:
    assert cr.remove("nope") is False


def test_delete_builtin_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCLAW_URL", "wss://test:18789")
    cfg_mod.reset_config()
    cr._reset_for_tests()
    cr.load()
    assert cr.remove("openclaw-direct") is False
    assert cr.get_by_id("openclaw-direct") is not None


@pytest.mark.asyncio
async def test_load_save_roundtrip() -> None:
    ch, _ = await create_agent("Persistent", "openclaw")
    metadata = cr.get_by_id(ch.id)
    cr.activate(ch.id)

    cr._reset_for_tests()
    cr.load()
    listed = cr.get_all()
    assert len(listed) == 1
    assert listed[0].name == "Persistent"
    assert listed[0].active is True

    restored = cr.get_by_id(ch.id)
    assert restored is not None and restored.id == metadata.id
    assert not hasattr(restored, "tokenHash")
def test_load_migrates_legacy_langchain_support_and_drops_retired_household(tmp_path):
    """Upgrading an existing agents.json migrates Vauxr Support and drops retired household."""
    agents_file = tmp_path / "agents.json"
    agents_file.write_text(
        json.dumps(
            {
                "version": 1,
                "active_agent": "legacy-household-id",
                "agents": [
                    {
                        "id": "openclaw-existing-id",
                        "name": "Primary Assistant",
                        "type": "openclaw",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "integration": False,
                        "builtin": None,
                    },
                    {
                        "id": "4f7176a0eea23b535ebce6313003f872",
                        "name": "Vauxr Support",
                        "type": "langchain",
                        "createdAt": "2026-01-01T00:00:01Z",
                        "integration": False,
                        "builtin": None,
                    },
                    {
                        "id": "legacy-household-id",
                        "name": "Household assistant",
                        "type": "langchain",
                        "definition_id": "household",
                        "createdAt": "2026-01-01T00:00:02Z",
                        "integration": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    cr._reset_for_tests()
    cr.load()

    agents = {a.id: a for a in cr.get_all()}
    assert "openclaw-existing-id" in agents
    assert agents["4f7176a0eea23b535ebce6313003f872"].type == "vauxr-support"
    assert "legacy-household-id" not in agents
    assert cr.get_active() is None or cr.get_active().id != "legacy-household-id"

    persisted = json.loads(agents_file.read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in persisted["agents"]}
    assert by_id["4f7176a0eea23b535ebce6313003f872"]["type"] == "vauxr-support"
    assert "legacy-household-id" not in by_id
    assert persisted["active_agent"] == ""
def test_retire_invalid_migrates_legacy_agents_json_before_load(tmp_path):
    """retire_invalid() during enrollment startup migrates legacy agents.json before load()."""
    from vauxr.auth.store import CredentialStore

    agents_file = tmp_path / "agents.json"
    agents_file.write_text(
        json.dumps(
            {
                "version": 1,
                "active_agent": "legacy-household-id",
                "agents": [
                    {
                        "id": "4f7176a0eea23b535ebce6313003f872",
                        "name": "Vauxr Support",
                        "type": "langchain",
                        "createdAt": "2026-01-01T00:00:01Z",
                        "integration": False,
                        "builtin": None,
                    },
                    {
                        "id": "legacy-household-id",
                        "name": "Household assistant",
                        "type": "langchain",
                        "definition_id": "household",
                        "createdAt": "2026-01-01T00:00:02Z",
                        "integration": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    cr._reset_for_tests()
    store = CredentialStore(tmp_path / "authz.json")
    cr.retire_invalid(store)

    persisted = json.loads(agents_file.read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in persisted["agents"]}
    assert by_id["4f7176a0eea23b535ebce6313003f872"]["type"] == "vauxr-support"
    assert "legacy-household-id" not in by_id
    assert persisted["active_agent"] == ""
