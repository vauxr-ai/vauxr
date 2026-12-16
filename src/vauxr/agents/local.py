"""Owner administration for implemented local integrations, without credential minting."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web

from vauxr.agents import registry
from vauxr.agents.support import (
    DELEGATION_FIELDS,
    EMPTY,
    runtime_view,
    validate,
    validate_delegation_fields,
)
from vauxr.config import get_config
from vauxr.config_files import unique_object, update_json
from vauxr.plugins.agents import build, definition, definitions
from vauxr.web.owner import session_principal


def _safe_name(value: object) -> bool:
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 120
            and not re.search(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", value))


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
            body = {}
            if request.method == "POST":
                if request.content_type != "application/json":
                    raise ValueError()
                async with asyncio.timeout(10):
                    raw = await request.content.read(16385)
                if len(raw) > 16384:
                    raise ValueError()
                body = json.loads(raw, object_pairs_hook=unique_object)
                if not isinstance(body, dict):
                    raise ValueError()
            agent_id = request.match_info.get("agent_id")
            if agent_id is None:
                if request.method == "GET":
                    return web.json_response(
                        {"definitions": definitions()}, headers={"Cache-Control": "no-store"}
                    )
                if not {"definition_id", "name"} <= set(body):
                    raise ValueError()
                try:
                    selected = definition(body["definition_id"])
                except StopIteration:
                    raise ValueError() from None
                if selected["framework"] != "langchain":
                    raise ValueError()
                implementation = build(selected["id"])
                is_delegate = bool(implementation.get("delegate"))
                extra_keys = DELEGATION_FIELDS if is_delegate else ()
                allowed_create_keys = {"definition_id", "name", *extra_keys}
                if not set(body) <= allowed_create_keys:
                    raise ValueError()
                extras = (
                    validate_delegation_fields(body, require_existing_target=True)
                    if is_delegate
                    else {}
                )
                name = body["name"]
                if not _safe_name(name):
                    raise ValueError()
                agent = registry.Agent(
                    secrets.token_hex(16),
                    name.strip(),
                    "langchain",
                    False,
                    datetime.now(UTC).isoformat(),
                    definition_id=selected["id"],
                )
                if selected["id"] == "vauxr-support":
                    from vauxr.agents import avatars
                    avatars.install_support(agent.id)
                registry.register(agent)
                if extras:
                    path = Path(get_config().data_dir) / "local-agent-models.json"
                    update_json(path, lambda current: {**current, agent.id: {**EMPTY, **extras}})
                return web.json_response(asdict(agent), status=201, headers={"Cache-Control": "no-store"})
            agent = registry.get_by_id(agent_id)
            if agent is None or agent.type != "langchain":
                return web.json_response({"error": "Registered LangChain agent not found"}, status=404)
            implementation = build(agent.definition_id or "")
            is_delegate = bool(implementation.get("delegate"))
            allow_openai = bool(implementation.get("allow_openai"))
            path = Path(get_config().data_dir) / "local-agent-models.json"
            if request.method == "DELETE":
                from vauxr.agents.removal import remove_agent

                return await remove_agent(request, agent_id)
            if request.method == "POST":
                config = validate(
                    body,
                    allow_delegation=is_delegate,
                    agent_id=agent_id,
                    require_existing_target=True,
                )
                if agent_id == "vauxr-support":
                    update_json(Path(get_config().data_dir) / "support.json", lambda _: config)
                elif is_delegate:
                    def merge_delegate(current: dict) -> dict:
                        existing = current.get(agent_id, {})
                        merged = dict(config)
                        if isinstance(existing, dict):
                            for field in DELEGATION_FIELDS:
                                if field not in body and isinstance(existing.get(field), str):
                                    merged[field] = existing[field]
                        return {**current, agent_id: merged}

                    update_json(path, merge_delegate)
                else:
                    update_json(path, lambda current: {**current, agent_id: config})
            from vauxr.agents.langchain import settings

            config = settings(agent_id)
            return web.json_response(
                runtime_view(config, allow_openai=allow_openai, include_delegation=is_delegate),
                headers={"Cache-Control": "no-store"},
            )
        except (ValueError, TypeError, KeyError, TimeoutError):
            return web.json_response(
                {
                    "error": "Use a supported local framework, valid display name and explicit local runtime settings"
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
