"""Owner administration for PluginHost Agent plugins, without credential minting."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aiohttp import web

from vauxr.agents import registry
from vauxr.agents.support import EMPTY, runtime_view, settings as support_settings, validate
from vauxr.config import get_config
from vauxr.config_files import read_json, unique_object, update_json
from vauxr.plugins.host import get_default_host
from vauxr.web.owner import session_principal


def _safe_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= 120
        and not re.search(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", value)
    )


def _agent_definitions() -> list[dict[str, Any]]:
    host = get_default_host()
    rows: list[dict[str, Any]] = []
    for plugin_id, adapter in host.agent_registry.items():
        record = host.plugins.get(plugin_id)
        name = record.manifest.name if record is not None and record.manifest is not None else plugin_id
        rows.append(
            {
                "id": plugin_id,
                "name": name,
                "framework": plugin_id,
                "supported_modes": list(adapter.capabilities.supported_modes),
            }
        )
    return rows


def _local_runtime_settings(agent_id: str) -> dict[str, str]:
    if agent_id == "vauxr-support":
        return support_settings()
    path = Path(get_config().data_dir) / "local-agent-models.json"
    if not path.exists():
        return dict(EMPTY)
    raw = read_json(path)
    if not isinstance(raw, dict) or agent_id not in raw:
        return dict(EMPTY)
    return validate(raw[agent_id])


def attach_local_agents(
    app: web.Application,
    boundary: Callable[
        [Callable[[web.Request], Awaitable[web.StreamResponse]]],
        Callable[[web.Request], Awaitable[web.StreamResponse]],
    ],
) -> None:
    async def handle(request: web.Request) -> web.Response:
        if session_principal(request) is None:
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            if request.query_string:
                raise ValueError()
            body: dict[str, Any] = {}
            if request.method == "POST":
                if request.content_type != "application/json":
                    raise ValueError()
                async with asyncio.timeout(10):
                    raw = await request.content.read(4097)
                if len(raw) > 4096:
                    raise ValueError()
                parsed = json.loads(raw, object_pairs_hook=unique_object)
                if not isinstance(parsed, dict):
                    raise ValueError()
                body = parsed
            agent_id = request.match_info.get("agent_id")
            if agent_id is None:
                if request.method == "GET":
                    return web.json_response(
                        {"definitions": _agent_definitions()},
                        headers={"Cache-Control": "no-store"},
                    )
                if set(body) != {"definition_id", "name"}:
                    raise ValueError()
                definitions = _agent_definitions()
                selected = next((d for d in definitions if d["id"] == body["definition_id"]), None)
                if selected is None:
                    raise ValueError()
                name = body["name"]
                if not _safe_name(name):
                    raise ValueError()
                agent = registry.Agent(
                    secrets.token_hex(16),
                    name.strip(),
                    selected["id"],
                    False,
                    datetime.now(UTC).isoformat(),
                )
                if selected["id"] == "vauxr-support":
                    from vauxr.agents import avatars

                    avatars.install_support(agent.id)
                registry.register(agent)
                return web.json_response(asdict(agent), status=201, headers={"Cache-Control": "no-store"})
            agent = registry.get_by_id(agent_id)
            host = get_default_host()
            resolved = host.resolve_agent_plugin(agent.type) if agent is not None else None
            if agent is None or resolved is None or resolved[0] != "agent":
                return web.json_response({"error": "Registered agent plugin not found"}, status=404)
            path = Path(get_config().data_dir) / "local-agent-models.json"
            if request.method == "DELETE":
                from vauxr.agents.removal import remove_agent

                return await remove_agent(request, agent_id)
            if request.method == "POST":
                config = validate(body)
                if agent_id == "vauxr-support":
                    update_json(Path(get_config().data_dir) / "support.json", lambda _: config)
                else:
                    update_json(path, lambda current: {**current, agent_id: config})
            config = _local_runtime_settings(agent_id)
            return web.json_response(
                runtime_view(config),
                headers={"Cache-Control": "no-store"},
            )
        except (ValueError, TypeError, KeyError, TimeoutError):
            return web.json_response(
                {
                    "error": "Use a supported agent plugin, valid display name and explicit local runtime settings"
                },
                status=400,
            )
        except OSError:
            return web.json_response({"error": "Save unavailable; reload before retrying"}, status=503)

    app.router.add_get("/api/local-agents", boundary(handle))
    app.router.add_post("/api/local-agents", boundary(handle))
    app.router.add_get("/api/local-agents/{agent_id}/runtime", boundary(handle))
    app.router.add_post("/api/local-agents/{agent_id}/runtime", boundary(handle))
    app.router.add_delete("/api/local-agents/{agent_id}", boundary(handle))
