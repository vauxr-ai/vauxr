"""Owner-authenticated HTTP API for PluginHost management and declarative settings."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from aiohttp import web

import vauxr.agents.registry as agent_registry
from vauxr.config import get_config
from vauxr.plugins.host import PluginHost, PluginRecord, set_active_host
from vauxr.plugins.sdk import Agent, PluginConflictError, PluginError
from vauxr.settings.providers import ID, ProviderStore, provider_matches_compatible, provider_specs
from vauxr.web.owner import session_principal

PLUGIN_HOST: web.AppKey[PluginHost] = web.AppKey("plugin_host", PluginHost)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def get_plugin_host(app: web.Application) -> PluginHost:
    """Return the live PluginHost attached to the app."""
    return app[PLUGIN_HOST]


def _compatible_providers(record: PluginRecord) -> tuple[str, ...] | None:
    if record.adapter is not None and isinstance(record.adapter, Agent):
        return record.adapter.capabilities.compatible_model_providers
    if record.descriptor is not None:
        hint = getattr(record.descriptor.factory, "compatible_model_providers", None)
        if isinstance(hint, (tuple, list)):
            return tuple(str(item) for item in hint)
    return None


def _plugin_options(
    host: PluginHost,
    record: PluginRecord,
    *,
    exclude_agent_id: str | None = None,
) -> dict[str, Any]:
    """Build non-secret dropdown options for model_profile and agent_target fields."""
    allowed_providers = _compatible_providers(record)
    model_profiles_supported = allowed_providers is None or len(allowed_providers) > 0
    model_profiles: list[dict[str, str]] = []
    if allowed_providers:
        try:
            profiles = ProviderStore(host.data_dir).read().get("profiles", [])
        except (OSError, ValueError, TypeError):
            profiles = []
        specs = provider_specs(include_disabled=True)
        for profile in profiles:
            if not isinstance(profile, dict) or not provider_matches_compatible(
                str(profile.get("provider", "")), allowed_providers, specs=specs
            ):
                continue
            llm_models = [
                m for m in profile.get("models", []) if isinstance(m, dict) and m.get("kind") == "llm"
            ]
            if not llm_models:
                continue
            if len(llm_models) == 1 and str(llm_models[0].get("id", "")) == str(profile.get("model", "")):
                model_profiles.append(
                    {
                        "id": str(profile["id"]),
                        "name": str(profile["name"]),
                        "provider": str(profile["provider"]),
                        "model": str(llm_models[0]["id"]),
                    }
                )
            else:
                for m in llm_models:
                    mid = str(m["id"])
                    model_profiles.append(
                        {
                            "id": f"{profile['id']}:{mid}",
                            "name": f"{profile['name']} · {mid}",
                            "provider": str(profile["provider"]),
                            "model": mid,
                        }
                    )

    agent_targets: list[dict[str, str]] = []
    seen_targets: set[str] = {record.id}
    if exclude_agent_id:
        seen_targets.add(exclude_agent_id)
    for agent_id in host.agent_registry:
        if agent_id in seen_targets:
            continue
        target_rec = host.plugins.get(agent_id)
        display_name = (
            target_rec.manifest.name
            if target_rec is not None and target_rec.manifest is not None
            else agent_id
        )
        agent_targets.append({"id": agent_id, "name": display_name, "kind": "agent"})
        seen_targets.add(agent_id)

    for binding in host._connector_bindings.values():
        if (
            binding.paired_valid
            and binding.connector_id in host.connector_registry
            and binding.agent_id not in seen_targets
        ):
            agent_targets.append(
                {
                    "id": binding.agent_id,
                    "name": binding.agent_id,
                    "kind": "connector",
                    "connector_id": binding.connector_id,
                }
            )
            seen_targets.add(binding.agent_id)

    try:
        registered_agents = agent_registry.get_all()
    except Exception:  # noqa: BLE001
        registered_agents = []
    for agent in registered_agents:
        if agent.id in seen_targets:
            continue
        kind = "connector" if agent.integration else "agent"
        agent_targets.append({"id": agent.id, "name": agent.name or agent.id, "kind": kind})
        seen_targets.add(agent.id)

    webhook_options: list[dict[str, str]] = []
    try:
        from vauxr.web import webhooks

        webhook_options = [
            {"id": hook.id, "name": hook.name}
            for hook in webhooks.get_all()
        ]
    except Exception:  # noqa: BLE001
        webhook_options = []

    client_action_options: list[dict[str, str]] = []
    try:
        import vauxr.devices.registry as device_registry

        client_action_options = device_registry.list_declared_client_actions()
    except Exception:  # noqa: BLE001
        client_action_options = []
    seen_actions = {item["name"] for item in client_action_options}
    for action_name in host.get_capability_grants(record.id).get("client.actions", ()):
        if action_name != "*" and action_name not in seen_actions:
            client_action_options.append({"name": action_name, "description": ""})
            seen_actions.add(action_name)

    return {
        "model_profiles": model_profiles,
        "model_profiles_supported": model_profiles_supported,
        "agent_targets": agent_targets,
        "webhooks": webhook_options,
        "client_actions": client_action_options,
    }


def _serialize_plugin(
    host: PluginHost,
    record: PluginRecord,
    *,
    catalog_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    manifest = record.manifest
    if manifest is not None:
        settings_view = host.plugin_settings_view(record.id)
        settings_schema = settings_view["fields"]
        instance_settings_schema = [asdict(f) for f in manifest.instance_settings_fields]
        masked_settings = {
            "values": settings_view["values"],
            "secrets": settings_view["secrets"],
            "credential_status": settings_view["credential_status"],
        }
        requested_capabilities = [asdict(req) for req in manifest.requested_capabilities]
        capability_grants = {
            cap_id: list(allowed)
            for cap_id, allowed in host.get_capability_grants(record.id).items()
        }
    else:
        settings_schema = []
        instance_settings_schema = []
        masked_settings = {"values": {}, "secrets": {}, "credential_status": {}}
        requested_capabilities = []
        capability_grants = {}

    base: dict[str, Any] = dict(catalog_entry) if catalog_entry else {}

    return {
        **base,
        "id": record.id,
        "name": manifest.name if manifest is not None else str(base.get("name", record.id)),
        "version": manifest.version if manifest is not None else "",
        "description": manifest.description if manifest is not None else "",
        "homepage": manifest.homepage if manifest is not None else "",
        "capabilities": sorted(manifest.capabilities) if manifest is not None else [],
        "multi_instance": manifest.multi_instance if manifest is not None else False,
        "enabled": record.state == "enabled",
        "status": record.state,
        "error_code": record.error_code,
        "error": record.error,
        "source": record.origin,
        "managed": True,
        "settings_schema": settings_schema,
        "instance_settings_schema": instance_settings_schema,
        "settings": masked_settings,
        "requested_capabilities": requested_capabilities,
        "capability_grants": capability_grants,
        "options": _plugin_options(host, record),
    }


def attach_plugin_routes(
    app: web.Application,
    boundary: Callable[[Handler], Handler],
    *,
    catalog_fn: Callable[[], list[dict[str, str]]],
) -> None:
    """Register owner-authenticated plugin catalog, lifecycle, and settings endpoints."""
    if PLUGIN_HOST not in app:
        host = PluginHost(data_dir=Path(get_config().data_dir))
        host.start_sync_bundled()
        app[PLUGIN_HOST] = host

        async def _start_default_host(current_app: web.Application) -> None:
            h = current_app[PLUGIN_HOST]
            await h.start()
            set_active_host(h)

        async def _stop_default_host(current_app: web.Application) -> None:
            h = current_app[PLUGIN_HOST]
            await h.stop()
            set_active_host(None)

        app.on_startup.append(_start_default_host)
        app.on_cleanup.append(_stop_default_host)

    def _require_owner(request: web.Request) -> web.Response | None:
        if session_principal(request) is None:
            return web.json_response({"error": "unauthorized"}, status=401)
        if request.query_string:
            return web.json_response({"error": "invalid request"}, status=400)
        return None

    async def list_plugins(request: web.Request) -> web.Response:
        denied = _require_owner(request)
        if denied is not None:
            return denied
        host = get_plugin_host(request.app)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in catalog_fn():
            pid = item["id"]
            record = host.plugins.get(pid)
            if record is not None:
                entries.append(_serialize_plugin(host, record, catalog_entry=item))
            else:
                entries.append(dict(item))
            seen.add(pid)
        for pid, record in host.plugins.items():
            if pid not in seen:
                entries.append(_serialize_plugin(host, record))
        return web.json_response(entries, headers={"Cache-Control": "no-store"})

    async def patch_plugin(request: web.Request) -> web.Response:
        denied = _require_owner(request)
        if denied is not None:
            return denied
        plugin_id = request.match_info["plugin_id"]
        host = get_plugin_host(request.app)
        if plugin_id not in host.plugins:
            return web.json_response({"error": "plugin not found"}, status=404)
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({"error": "invalid JSON"}, status=400)
        if (
            not isinstance(body, dict)
            or set(body) - {"enabled", "force"}
            or type(body.get("enabled")) is not bool
            or ("force" in body and type(body["force"]) is not bool)
        ):
            return web.json_response(
                {"error": "Request body must specify boolean 'enabled' (and optional boolean 'force')."},
                status=400,
            )
        enabled: bool = body["enabled"]
        force: bool = body.get("force", False)
        try:
            if enabled:
                record = await host.enable_plugin(plugin_id)
            else:
                record = await host.disable_plugin(plugin_id, force=force)
        except PluginConflictError as err:
            return web.json_response(
                {"error": str(err), "conflicts": list(err.conflicts)},
                status=409,
                headers={"Cache-Control": "no-store"},
            )
        except PluginError as err:
            return web.json_response(
                {"error": str(err)},
                status=400,
                headers={"Cache-Control": "no-store"},
            )
        except OSError:
            return web.json_response({"error": "Plugin state storage unavailable."}, status=503)

        catalog_map = {item["id"]: item for item in catalog_fn()}
        return web.json_response(
            _serialize_plugin(host, record, catalog_entry=catalog_map.get(plugin_id)),
            headers={"Cache-Control": "no-store"},
        )

    async def plugin_settings(request: web.Request) -> web.Response:
        denied = _require_owner(request)
        if denied is not None:
            return denied
        plugin_id = request.match_info["plugin_id"]
        host = get_plugin_host(request.app)
        record = host.plugins.get(plugin_id)
        if record is None or record.manifest is None:
            return web.json_response({"error": "plugin not found"}, status=404)
        try:
            if request.method == "GET":
                view = host.plugin_settings_view(plugin_id)
            else:
                body = await request.json()
                view = host.save_plugin_settings(plugin_id, body)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return web.json_response(
                {"error": "Invalid plugin settings. Check declared fields and refresh before retrying."},
                status=400,
            )
        except OSError:
            return web.json_response({"error": "Settings storage unavailable."}, status=503)
        return web.json_response(
            {**view, "options": _plugin_options(host, record)},
            headers={"Cache-Control": "no-store"},
        )

    async def instance_settings(request: web.Request) -> web.Response:
        denied = _require_owner(request)
        if denied is not None:
            return denied
        plugin_id = request.match_info["plugin_id"]
        instance_id = request.match_info["instance_id"]
        if not ID.fullmatch(instance_id):
            return web.json_response({"error": "Invalid instance ID."}, status=400)
        host = get_plugin_host(request.app)
        record = host.plugins.get(plugin_id)
        if record is None or record.manifest is None:
            return web.json_response({"error": "plugin not found"}, status=404)
        try:
            if request.method == "GET":
                view = host.instance_settings_view(plugin_id, instance_id)
            else:
                body = await request.json()
                view = host.save_instance_settings(plugin_id, instance_id, body)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return web.json_response(
                {"error": "Invalid plugin settings. Check declared fields and refresh before retrying."},
                status=400,
            )
        except OSError:
            return web.json_response({"error": "Settings storage unavailable."}, status=503)
        return web.json_response(
            {
                **view,
                "options": _plugin_options(host, record, exclude_agent_id=instance_id),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def put_capabilities(request: web.Request) -> web.Response:
        denied = _require_owner(request)
        if denied is not None:
            return denied
        plugin_id = request.match_info["plugin_id"]
        host = get_plugin_host(request.app)
        record = host.plugins.get(plugin_id)
        if record is None or record.manifest is None:
            return web.json_response({"error": "plugin not found"}, status=404)
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({"error": "invalid JSON"}, status=400)
        if not isinstance(body, dict) or set(body) != {"grants"} or not isinstance(body["grants"], dict):
            return web.json_response(
                {"error": "Request body must specify a 'grants' object mapping capability IDs to allowlists."},
                status=400,
            )
        try:
            updated = host.set_capability_grants(plugin_id, body["grants"])
        except (ValueError, TypeError, KeyError) as err:
            return web.json_response({"error": str(err)}, status=400)
        except OSError:
            return web.json_response({"error": "Plugin state storage unavailable."}, status=503)
        return web.json_response(
            {
                "plugin_id": plugin_id,
                "capability_grants": updated,
                "options": _plugin_options(host, record),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def test_plugin(request: web.Request) -> web.Response:
        denied = _require_owner(request)
        if denied is not None:
            return denied
        plugin_id = request.match_info["plugin_id"]
        host = get_plugin_host(request.app)
        record = host.plugins.get(plugin_id)
        if record is None:
            return web.json_response({"error": "plugin not found"}, status=404)
        if record.state != "enabled" or record.adapter is None:
            return web.json_response(
                {"error": "Plugin must be enabled to test its connection."},
                status=409,
                headers={"Cache-Control": "no-store"},
            )
        status = await host.test_plugin(plugin_id)
        return web.json_response(
            {"state": status.state, "detail": status.detail},
            headers={"Cache-Control": "no-store"},
        )

    app.router.add_get("/api/plugins", boundary(list_plugins))
    app.router.add_patch("/api/plugins/{plugin_id}", boundary(patch_plugin))
    app.router.add_post("/api/plugins/{plugin_id}/test", boundary(test_plugin))
    app.router.add_put("/api/plugins/{plugin_id}/capabilities", boundary(put_capabilities))
    app.router.add_get("/api/plugins/{plugin_id}/settings", boundary(plugin_settings))
    app.router.add_put("/api/plugins/{plugin_id}/settings", boundary(plugin_settings))
    app.router.add_get(
        "/api/plugins/{plugin_id}/instances/{instance_id}/settings",
        boundary(instance_settings),
    )
    app.router.add_put(
        "/api/plugins/{plugin_id}/instances/{instance_id}/settings",
        boundary(instance_settings),
    )
