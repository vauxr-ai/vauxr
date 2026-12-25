"""Built-in Support, independent of integration sockets and credentials."""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from vauxr.config import get_config
from vauxr.config_files import read_json, update_json
from vauxr.web.owner import session_principal

EMPTY = {"provider": "", "endpoint": "", "model": ""}


def settings() -> dict[str, str]:
    data_dir = Path(get_config().data_dir)
    path = data_dir / "support.json"
    current = validate(read_json(path)) if path.exists() else dict(EMPTY)
    if current != EMPTY:
        return current
    try:
        from vauxr.plugins.settings import PluginStore
        from vauxr.settings.providers import ID

        stored = PluginStore(data_dir).read().get("plugins", {}).get("vauxr-support", {})
        values = stored.get("values", {}) if isinstance(stored, dict) else {}
        profile_id = values.get("model_profile", "") if isinstance(values, dict) else ""
        if isinstance(profile_id, str) and ID.fullmatch(profile_id.strip()):
            return {"profile_id": profile_id.strip()}
    except (OSError, ValueError, TypeError):
        pass
    return current


def save_settings(config: dict[str, str]) -> None:
    """Persist built-in Support runtime settings and keep plugin model_profile aligned."""
    data_dir = Path(get_config().data_dir)
    update_json(data_dir / "support.json", lambda _: config)
    try:
        from vauxr.plugins.agents.vauxr_support.plugin import MANIFEST
        from vauxr.plugins.settings import PluginStore

        PluginStore(data_dir).save_plugin_fields(
            "vauxr-support",
            MANIFEST.name,
            MANIFEST.settings_fields,
            {"values": {"model_profile": config.get("profile_id", "")}},
        )
    except (OSError, ValueError, TypeError):
        pass


def runtime_view(config: dict[str, str]) -> dict[str, str]:
    """Public runtime configuration; resolved credentials never cross this boundary."""
    if "profile_id" not in config:
        return {**config, "status": "configured" if config != EMPTY else "setup_needed"}
    from vauxr.settings.providers import provider_matches_compatible, resolve_profile

    try:
        resolved = resolve_profile(config["profile_id"])
    except ValueError:
        return {**config, "status": "setup_needed"}
    supported = provider_matches_compatible(resolved["provider"], ("ollama", "openai"))
    return {**config, "status": "configured" if supported else "unsupported"}


def validate(body: object) -> dict[str, str]:
    if isinstance(body, dict) and set(body) == {"profile_id"}:
        from vauxr.settings.providers import ID, ProviderStore

        identity = body["profile_id"]
        if not isinstance(identity, str) or not ID.fullmatch(identity):
            raise ValueError("Invalid profile reference")
        if not any(p["id"] == identity for p in ProviderStore().read()["profiles"]):
            raise ValueError("Provider profile unavailable")
        return {"profile_id": identity}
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


async def answer(device_id: str, text: str) -> str:
    """Invoke the bundled vauxr-support Agent plugin with turn-scoped capabilities."""
    from contextlib import aclosing

    from vauxr.agents import registry
    from vauxr.plugins.host import get_default_host
    from vauxr.plugins.sdk import TurnContext

    registry.ensure_support()
    host = get_default_host()
    resolved = host.resolve_agent_plugin("vauxr-support")
    if resolved is None:
        return "Vauxr Support plugin is disabled or unavailable."
    _cap_kind, plugin_id, adapter = resolved
    turn_ctx = TurnContext(
        agent_id="vauxr-support",
        device_id=device_id,
        session_key=f"vauxr:{device_id}",
        text=text,
        origin="chat",
        capabilities=host.create_turn_capabilities(
            plugin_id,
            agent_id="vauxr-support",
            device_id=device_id,
        ),
    )
    parts: list[str] = []
    async with aclosing(adapter.answer(turn_ctx)) as deltas:  # type: ignore[union-attr]
        async for delta in deltas:
            if delta.text:
                parts.append(delta.text)
    return "".join(parts)


def attach_support(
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
            if request.method == "POST":
                async with asyncio.timeout(10):
                    raw = await request.content.read(4097)
                if len(raw) > 4096 or request.content_type != "application/json":
                    raise ValueError()
                import json

                from vauxr.config_files import unique_object

                config = validate(json.loads(raw, object_pairs_hook=unique_object))
                save_settings(config)
            config = settings()
            return web.json_response(
                runtime_view(config),
                headers={"Cache-Control": "no-store"},
            )
        except (ValueError, TypeError, TimeoutError):
            return web.json_response(
                {
                    "error": "Use a local Ollama runtime with an explicit local address, port and installed local model"
                },
                status=400,
            )
        except OSError:
            return web.json_response({"error": "Save unavailable; refresh before retrying"}, status=503)

    app.router.add_get("/api/support", boundary(handle))
    app.router.add_post("/api/support", boundary(handle))
