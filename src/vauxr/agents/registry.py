"""Authoritative routing metadata and selection in agents.json.

Credential and enrollment authority is checked separately in authz.json.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vauxr.config import get_config
from vauxr.config_files import invalid, read_json, update_json
from vauxr.plugins.host import get_default_host

if TYPE_CHECKING:
    from vauxr.auth.store import CredentialStore

AgentType = str


@dataclass
class Agent:
    id: str
    name: str
    type: AgentType
    active: bool
    createdAt: str
    builtin: bool | None = None
    integration: bool = False
    definition_id: str | None = None


AgentPublic = Agent
_agents: list[Agent] = []
_active_agent = ""
_loaded = False
_directory: Path | None = None


def _path() -> Path:
    return Path(get_config().data_dir) / "agents.json"


def _agent_from_descriptor(spec: dict[str, Any], *, active: bool) -> Agent:
    return Agent(
        id=str(spec["id"]),
        name=str(spec["name"]),
        type=str(spec["type"]),
        active=active,
        createdAt=str(spec["createdAt"]),
        builtin=spec.get("builtin"),
        integration=bool(spec.get("integration", False)),
        definition_id=spec.get("definition_id"),
    )


def _decode(data: object, path: Path) -> tuple[list[Agent], str]:
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "agents", "active_agent"}
        or type(data["version"]) is not int
        or data["version"] != 1
    ):
        raise invalid(
            path, "$", "expected version 1, agents array and active_agent; recreate legacy configuration"
        )
    if not isinstance(data["agents"], list) or not isinstance(data["active_agent"], str):
        raise invalid(path, "agents/active_agent", "expected an array and a string")

    host = get_default_host()
    allowed_types = host.known_agent_types() | {"langchain"}
    adapters = host.agent_and_connector_adapters()

    agents = []
    for index, row in enumerate(data["agents"]):
        field = f"agents[{index}]"
        if (
            not isinstance(row, dict)
            or not {"id", "name", "type", "createdAt"} <= row.keys()
            or row.keys() - {"id", "name", "type", "createdAt", "builtin", "integration", "definition_id"}
        ):
            raise invalid(
                path,
                field,
                "expected id, name, type, createdAt and optional builtin/integration; credentials belong in authz.json",
            )
        if (
            not all(isinstance(row[key], str) and row[key] for key in ("id", "name", "createdAt"))
            or row["type"] not in allowed_types
            or type(row.get("integration", False)) is not bool
            or ("builtin" in row and type(row["builtin"]) is not bool)
        ):
            raise invalid(path, field, "expected nonempty strings, a supported agent type and boolean flags")

        if row["type"] == "langchain":
            from vauxr.plugins.agents import definition

            try:
                definition(row.get("definition_id", ""))
            except (StopIteration, TypeError):
                raise invalid(path, field, "Unknown registered agent definition") from None
        if row["id"] == "vauxr-support" and (
            row["type"] != "langchain"
            or row.get("definition_id") != "vauxr-support"
            or not row.get("builtin")
            or row.get("integration")
        ):
            raise invalid(path, field, "Default Support must retain its registered builtin identity")
        if row["type"] == "langchain" and row.get("integration"):
            raise invalid(path, field, "Registered local agents do not use integration credentials")

        owner = host.agent_type_owner(row["type"])
        validate_fn = getattr(owner, "validate_agent_row", None)
        if callable(validate_fn):
            err_msg = validate_fn(row)
            if err_msg:
                raise invalid(path, field, err_msg)

        for adapter in adapters:
            reserved_fn = getattr(adapter, "validate_reserved_agent_row", None)
            if callable(reserved_fn):
                err_msg = reserved_fn(row)
                if err_msg:
                    raise invalid(path, field, err_msg)

        agents.append(Agent(**row, active=row["id"] == data["active_agent"]))
    ids = {a.id for a in agents}
    if len(ids) != len(agents) or (data["active_agent"] and data["active_agent"] not in ids):
        raise invalid(
            path, "active_agent/agents", "IDs must be unique and selection must reference an existing agent"
        )
    return agents, data["active_agent"]


def _encode(agents: list[Agent], active: str) -> dict:
    return {
        "version": 1,
        "agents": [
            {key: value for key, value in asdict(a).items() if key != "active" and value is not None}
            for a in agents
        ],
        "active_agent": active,
    }


def _publish(data: dict) -> None:
    global _agents, _active_agent, _loaded, _directory
    _agents, _active_agent = _decode(data, _path())
    _loaded, _directory = True, _path().parent


def _startup_builtin_agents() -> list[Agent]:
    host = get_default_host()
    builtins: list[Agent] = []
    for adapter in host.agent_and_connector_adapters():
        provider_fn = getattr(adapter, "startup_builtin_agents", None)
        if callable(provider_fn):
            for spec in provider_fn():
                if isinstance(spec, dict):
                    builtins.append(_agent_from_descriptor(spec, active=False))
    return builtins


def load() -> None:
    global _loaded, _agents, _active_agent
    _loaded, _agents, _active_agent = False, [], ""
    path = _path()
    host = get_default_host()
    adapters = host.agent_and_connector_adapters()
    startup_builtins = _startup_builtin_agents()

    if path.exists():
        data = read_json(path)

        def migrate(current: dict) -> dict:
            import copy

            migrated = copy.deepcopy(current)
            if not isinstance(migrated, dict) or not isinstance(migrated.get("agents"), list):
                _decode(current, path)
            for row in migrated["agents"]:
                if not isinstance(row, dict):
                    _decode(current, path)
                if row.get("type") in ("support", "langgraph"):
                    row["definition_id"] = "vauxr-support" if row["type"] == "support" else "household"
                    row["type"] = "langchain"
                    continue
                for adapter in adapters:
                    migrate_fn = getattr(adapter, "migrate_legacy_row", None)
                    if callable(migrate_fn) and migrate_fn(row):
                        break
            _decode(migrated, path)
            return migrated

        migrated = migrate(data)
        if migrated != data:
            data = update_json(path, migrate)
        agents, active = _decode(data, path)
        for builtin_agent in startup_builtins:
            if not any(a.id == builtin_agent.id for a in agents):
                data = update_json(
                    path,
                    lambda current, added=builtin_agent: _encode(
                        [*_decode(current, path)[0], added],
                        active or (added.id if not agents else ""),
                    ),
                )
                agents, active = _decode(data, path)
    else:
        initial_agents = [
            replace(agent, active=(idx == 0))
            for idx, agent in enumerate(startup_builtins)
        ]
        initial_active = initial_agents[0].id if initial_agents else ""
        data = _encode(initial_agents, initial_active)
        data = update_json(path, lambda existing: existing or data)
    _publish(data)


def ensure_support() -> None:
    """Install the built-in route at service startup without changing existing selection."""
    _ensure_loaded()
    host = get_default_host()
    support_spec: dict[str, Any] | None = None
    for adapter in host.agent_and_connector_adapters():
        support_fn = getattr(adapter, "default_support_agent", None)
        if callable(support_fn):
            candidate = support_fn()
            if isinstance(candidate, dict):
                support_spec = candidate
                break
    if support_spec is None:
        support_spec = {
            "id": "vauxr-support",
            "name": "Vauxr Support",
            "type": "langchain",
            "createdAt": datetime.fromtimestamp(0, tz=UTC).isoformat(),
            "builtin": True,
            "definition_id": "vauxr-support",
        }
    support_id = str(support_spec["id"])
    if get_by_id(support_id) is not None:
        from vauxr.agents.avatars import install_support

        install_support(support_id)
        return
    installation = Path(get_config().data_dir) / "support-installation.json"
    if installation.exists() and read_json(installation).get("removed"):
        return
    support = _agent_from_descriptor(support_spec, active=False)

    def change(data: dict) -> dict:
        agents, active = _decode(data, _path())
        return _encode([*agents, support], active or (support.id if not agents else ""))

    from vauxr.agents.avatars import install_support

    install_support(support.id)
    _commit(change)


def validate_authority() -> None:
    """Report missing routing metadata; never rebuild it from enrollment proofs."""
    from vauxr.auth.service import get_store

    store = get_store()
    expected = {
        row["agent_id"]
        for row in store.integration.get("requests", {}).values()
        if store.integration_agent_valid(row)
    }
    recorded = {a.id for a in _agents if a.integration}
    if expected - recorded:
        raise invalid(
            _path(),
            "agents",
            "missing enrolled integration metadata; explicitly reconfigure or reenroll the integration",
        )
    if _active_agent and get_active() is None:
        raise invalid(
            _path(),
            "active_agent",
            "selected agent is unavailable; configure its connection or select an available agent",
        )


def _ensure_loaded() -> None:
    if not _loaded or _directory != _path().parent:
        load()


def _valid(agent: Agent) -> bool:
    owner = get_default_host().agent_type_owner(agent.type)
    valid_fn = getattr(owner, "is_agent_valid", None)
    if callable(valid_fn):
        verdict = valid_fn(agent)
        if verdict is not None:
            return bool(verdict)
    if not agent.integration:
        return True
    from vauxr.auth.service import get_store

    store = get_store()
    return any(
        row["agent_id"] == agent.id and store.integration_agent_valid(row)
        for row in store.integration.get("requests", {}).values()
    )


def get_all() -> list[AgentPublic]:
    _ensure_loaded()
    return [replace(a, active=a.id == _active_agent) for a in _agents if _valid(a)]


def get_by_id(agent_id: str) -> Agent | None:
    return next((a for a in get_all() if a.id == agent_id), None)


def get_for_device(device_id: str) -> Agent | None:
    """An explicit assignment never falls back when its agent disappears."""
    from vauxr.speech.store import get_store

    assigned = get_store().assignments.get(device_id)
    return get_by_id(assigned) if assigned else get_active()


def get_active() -> Agent | None:
    return next((a for a in get_all() if a.active), None)


def _commit(change: Callable[[dict], dict]) -> None:
    try:
        data = update_json(_path(), change)
    except OSError:
        # Rename may have committed before directory fsync failed.
        _publish(read_json(_path()))
        raise
    _publish(data)


def register(agent: Agent) -> None:
    """Persist routing metadata after durable enrollment; never accept credentials."""
    _ensure_loaded()

    def change(data: dict) -> dict:
        agents, active = _decode(data, _path())
        existing = next((a for a in agents if a.id == agent.id), None)
        if existing:
            return data  # Enrollment ACK retries must not reset selection/name.
        return _encode([*agents, replace(agent, active=False)], active)

    _commit(change)


def activate(agent_id: str) -> bool:
    if get_by_id(agent_id) is None:
        return False

    def change(data: dict) -> dict:
        agents, _ = _decode(data, _path())
        target = next((a for a in agents if a.id == agent_id), None)
        if target is None or not _valid(target):
            return data
        return _encode(agents, agent_id)

    _commit(change)
    return _active_agent == agent_id


def rename(agent_id: str, name: str) -> bool:
    """Persist only the display name, retaining identity, credentials and selection."""
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200:
        raise ValueError("name must contain 1 to 200 characters")
    name = name.strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in name):
        raise ValueError("name must not contain control characters")
    if get_by_id(agent_id) is None:
        return False
    renamed = False

    def change(data: dict) -> dict:
        nonlocal renamed
        agents, active = _decode(data, _path())
        target = next((agent for agent in agents if agent.id == agent_id), None)
        if target is None or not _valid(target):
            return data
        renamed = True
        return _encode(
            [replace(agent, name=name) if agent.id == agent_id else agent for agent in agents],
            active,
        )

    _commit(change)
    return renamed


def remove(agent_id: str) -> bool:
    """Remove routing metadata, preserving protected builtins other than Support."""
    agent = get_by_id(agent_id)
    if agent is None or (agent.builtin and agent.definition_id != "vauxr-support"):
        return False

    def change(data: dict) -> dict:
        agents, active = _decode(data, _path())
        return _encode([a for a in agents if a.id != agent_id], "" if active == agent_id else active)

    _commit(change)
    from vauxr.agents.avatars import remove as remove_avatar

    remove_avatar(agent_id)
    return True


def retire_invalid(store: CredentialStore) -> None:
    """Credential retirement gates routing immediately, then clears stale selection."""
    path = store.path.parent / "agents.json"
    if not path.exists():
        return

    def change(data: dict) -> dict:
        agents, active = _decode(data, path)
        valid = {
            row["agent_id"]
            for row in store.integration.get("requests", {}).values()
            if store.integration_agent_valid(row)
        }
        retained = [a for a in agents if not a.integration or a.id in valid]
        return _encode(retained, active if any(a.id == active for a in retained) else "")

    data = update_json(path, change)
    if path == _path():
        _publish(data)


def _reset_for_tests() -> None:
    global _agents, _active_agent, _loaded, _directory
    _agents, _active_agent, _loaded, _directory = [], "", False, None


def _set_active_for_tests(agent: Agent | None) -> None:
    _ensure_loaded()
    if agent:
        if not agent.createdAt:
            agent = replace(agent, createdAt=datetime.now(UTC).isoformat())
        register(agent)
        activate(agent.id)
    else:
        _publish(update_json(_path(), lambda data: {**data, "active_agent": ""}))
