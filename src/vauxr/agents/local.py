"""Owner administration for PluginHost Agent plugins, without credential minting."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import secrets
from collections.abc import Awaitable, Callable, Collection
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from vauxr.agents import registry
from vauxr.auth.service import authenticate
from vauxr.config import get_config
from vauxr.config_files import read_json, unique_object, update_json
from vauxr.plugins.host import PluginHost, get_default_host
from vauxr.web.owner import session_principal

EMPTY: dict[str, str] = {"provider": "", "endpoint": "", "model": ""}


def _safe_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= 120
        and not re.search(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", value)
    )


def validate_runtime(body: object) -> dict[str, str]:
    """Validate a saved model profile reference or direct local Ollama runtime config."""
    if isinstance(body, dict) and "profile_id" in body and body.keys() <= {"profile_id", "model"}:
        from vauxr.settings.providers import ID, ProviderStore, parse_profile_ref, text

        raw_ref = body["profile_id"]
        if not isinstance(raw_ref, str):
            raise ValueError("Invalid profile reference")
        base_id, ref_model = parse_profile_ref(raw_ref)
        if not ID.fullmatch(base_id):
            raise ValueError("Invalid profile reference")
        explicit_model = body.get("model")
        if explicit_model is not None and not text(explicit_model, 200):
            raise ValueError("Invalid model reference")
        if ref_model is not None and not text(ref_model, 200):
            raise ValueError("Invalid model reference")
        if not any(p["id"] == base_id for p in ProviderStore().read()["profiles"]):
            raise ValueError("Provider profile unavailable")
        chosen_model = explicit_model if isinstance(explicit_model, str) else ref_model
        if chosen_model and ":" not in raw_ref:
            return {"profile_id": f"{base_id}:{chosen_model}"}
        return {"profile_id": raw_ref}
    if (
        not isinstance(body, dict)
        or set(body) != set(EMPTY)
        or any(not isinstance(v, str) for v in body.values())
    ):
        raise ValueError("invalid local runtime settings")
    if body == EMPTY:
        return dict(EMPTY)
    if body["provider"] != "ollama" or not 1 <= len(body["model"].strip()) <= 120:
        raise ValueError("Choose a local runtime and model")
    endpoint = urlsplit(body["endpoint"])
    try:
        address = ipaddress.ip_address(endpoint.hostname or "")
        loopback = address.is_loopback or address.is_private
    except ValueError:
        loopback = bool(endpoint.hostname and endpoint.hostname.endswith((".local", ".lan")))
    if (
        endpoint.scheme != "http"
        or not loopback
        or endpoint.username
        or endpoint.password
        or endpoint.path not in ("", "/")
        or endpoint.query
        or endpoint.fragment
        or not endpoint.port
        or "cloud" in body["model"].lower()
        or any(ord(c) < 32 for c in body["model"])
    ):
        raise ValueError("Use an explicit local HTTP host and port and a local model")
    return {"provider": "ollama", "endpoint": body["endpoint"].rstrip("/"), "model": body["model"].strip()}


def runtime_view(
    config: dict[str, str],
    *,
    compatible_providers: Collection[str] = (),
) -> dict[str, str]:
    """Public runtime configuration; resolved credentials never cross this boundary."""
    if "profile_id" not in config:
        return {**config, "status": "configured" if config != EMPTY else "setup_needed"}
    from vauxr.settings.providers import provider_matches_compatible, resolve_profile

    try:
        resolved = resolve_profile(config["profile_id"], model=config.get("model"))
    except ValueError:
        return {**config, "status": "setup_needed"}
    supported = provider_matches_compatible(resolved["provider"], compatible_providers)
    return {**config, "status": "configured" if supported else "unsupported"}


def _agent_definitions() -> list[dict[str, Any]]:
    host = get_default_host()
    rows: list[dict[str, Any]] = []
    for plugin_id, adapter in host.agent_registry.items():
        record = host.plugins.get(plugin_id)
        name = record.manifest.name if record is not None and record.manifest is not None else plugin_id
        has_instance_settings = bool(
            record is not None and record.manifest is not None and record.manifest.instance_settings_fields
        )
        rows.append(
            {
                "id": plugin_id,
                "name": name,
                "framework": plugin_id,
                "supported_modes": list(adapter.capabilities.supported_modes),
                "has_instance_settings": has_instance_settings,
            }
        )
    return rows


def _plugin_has_model_profile_setting(host: PluginHost, plugin_id: str) -> bool:
    record = host.plugins.get(plugin_id)
    if record is None or record.manifest is None:
        return False
    return any(f.key == "model_profile" and f.type == "model_profile" for f in record.manifest.settings_fields)


def _plugin_has_instance_model_profile_setting(host: PluginHost, plugin_id: str) -> bool:
    record = host.plugins.get(plugin_id)
    if record is None or record.manifest is None:
        return False
    return any(
        f.key == "model_profile" and f.type == "model_profile"
        for f in record.manifest.instance_settings_fields
    )


def _read_local_runtime_settings(host: PluginHost, plugin_id: str, agent_id: str) -> dict[str, str]:
    path = Path(get_config().data_dir) / "local-agent-models.json"
    if path.exists():
        raw = read_json(path)
        if isinstance(raw, dict) and agent_id in raw:
            return validate_runtime(raw[agent_id])
    if _plugin_has_instance_model_profile_setting(host, plugin_id):
        try:
            view = host.instance_settings_view(plugin_id, agent_id)
            profile_id = str(view.get("values", {}).get("model_profile", "")).strip()
            if profile_id:
                return {"profile_id": profile_id}
        except (KeyError, ValueError, OSError):
            pass
    if agent_id == plugin_id and _plugin_has_model_profile_setting(host, plugin_id):
        try:
            view = host.plugin_settings_view(plugin_id)
            profile_id = str(view.get("values", {}).get("model_profile", "")).strip()
            if profile_id:
                return {"profile_id": profile_id}
        except (KeyError, ValueError, OSError):
            pass
    return dict(EMPTY)


def _save_local_runtime_settings(
    host: PluginHost,
    plugin_id: str,
    agent_id: str,
    config: dict[str, str],
) -> None:
    path = Path(get_config().data_dir) / "local-agent-models.json"
    if _plugin_has_instance_model_profile_setting(host, plugin_id):
        if "profile_id" in config:
            host.save_instance_settings(
                plugin_id,
                agent_id,
                {"values": {"model_profile": config["profile_id"]}},
            )
            if path.exists():
                update_json(path, lambda current: {k: v for k, v in current.items() if k != agent_id})
            return
        host.save_instance_settings(plugin_id, agent_id, {"values": {"model_profile": ""}})
        if config == EMPTY:
            if path.exists():
                update_json(path, lambda current: {k: v for k, v in current.items() if k != agent_id})
            return
    if agent_id == plugin_id and _plugin_has_model_profile_setting(host, plugin_id):
        if "profile_id" in config:
            host.save_plugin_settings(plugin_id, {"values": {"model_profile": config["profile_id"]}})
            if path.exists():
                update_json(path, lambda current: {k: v for k, v in current.items() if k != agent_id})
            return
        host.save_plugin_settings(plugin_id, {"values": {"model_profile": ""}})
        if config == EMPTY:
            if path.exists():
                update_json(path, lambda current: {k: v for k, v in current.items() if k != agent_id})
            return
    update_json(path, lambda current: {**current, agent_id: config})


def attach_local_agents(
    app: web.Application,
    boundary: Callable[
        [Callable[[web.Request], Awaitable[web.StreamResponse]]],
        Callable[[web.Request], Awaitable[web.StreamResponse]],
    ],
) -> None:
    async def handle(request: web.Request) -> web.Response:
        if session_principal(request) is None:
            header = request.headers.get("Authorization", "")
            if authenticate(header[7:] if header.startswith("Bearer ") else None) is not None:
                return web.json_response({"error": "forbidden"}, status=403)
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
                adapter = get_default_host().agent_registry.get(selected["id"])
                on_registered = getattr(adapter, "on_agent_registered", None)
                if callable(on_registered):
                    on_registered(agent.id)
                registry.register(agent)
                return web.json_response(asdict(agent), status=201, headers={"Cache-Control": "no-store"})
            agent = registry.get_by_id(agent_id)
            host = get_default_host()
            resolved = host.resolve_agent_plugin(agent.type) if agent is not None else None
            if agent is None or resolved is None or resolved[0] != "agent":
                return web.json_response({"error": "Registered agent plugin not found"}, status=404)
            _cap_kind, plugin_id, adapter = resolved
            if request.method == "DELETE":
                from vauxr.agents.removal import remove_agent

                return await remove_agent(request, agent_id)
            if request.method == "POST":
                config = validate_runtime(body)
                _save_local_runtime_settings(host, plugin_id, agent_id, config)
            config = _read_local_runtime_settings(host, plugin_id, agent_id)
            compatible = getattr(getattr(adapter, "capabilities", None), "compatible_model_providers", ())
            return web.json_response(
                runtime_view(config, compatible_providers=compatible),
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

    app.router.add_get("/api/agents/definitions", boundary(handle))
    app.router.add_post("/api/agents", boundary(handle))
    app.router.add_get("/api/agents/{agent_id}/runtime", boundary(handle))
    app.router.add_post("/api/agents/{agent_id}/runtime", boundary(handle))
