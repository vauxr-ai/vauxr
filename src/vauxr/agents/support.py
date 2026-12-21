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


def builtin_provider_specs() -> tuple[object, ...]:
    """Return ProviderSpec declarations for built-in local agent runtimes."""
    from vauxr.settings.providers import ProviderSpec

    return (
        ProviderSpec(
            id="ollama",
            allowed_auth=frozenset({"none"}),
        ),
    )


def settings() -> dict[str, str]:
    path = Path(get_config().data_dir) / "support.json"
    return validate(read_json(path)) if path.exists() else dict(EMPTY)


DELEGATION_FIELDS = ("target_agent_id", "instructions")


def runtime_view(
    config: dict[str, str],
    *,
    allow_openai: bool = False,
    include_delegation: bool = False,
) -> dict[str, object]:
    """Public runtime configuration; resolved credentials never cross this boundary."""
    model_config = {k: v for k, v in config.items() if k not in DELEGATION_FIELDS}
    if "profile_id" not in model_config:
        view: dict[str, object] = {
            **model_config,
            "status": "configured" if model_config != EMPTY else "setup_needed",
        }
    else:
        from vauxr.settings.providers import resolve_profile

        try:
            resolved = resolve_profile(model_config["profile_id"])
        except ValueError:
            view = {**model_config, "status": "setup_needed"}
        else:
            supported = resolved["provider"] == "ollama" or (
                allow_openai and resolved["provider"] == "openai"
            )
            view = {**model_config, "status": "configured" if supported else "unsupported"}
    if include_delegation:
        view["target_agent_id"] = config.get("target_agent_id", "")
        view["instructions"] = config.get("instructions", "")
        view["allow_openai"] = allow_openai
    return view


def validate_delegation_fields(
    body: dict[object, object],
    *,
    agent_id: str | None = None,
    require_existing_target: bool = True,
) -> dict[str, str]:
    extras: dict[str, str] = {}
    if "target_agent_id" in body:
        target_id = body["target_agent_id"]
        if (
            not isinstance(target_id, str)
            or len(target_id) > 128
            or any(ord(c) < 32 or ord(c) == 127 for c in target_id)
        ):
            raise ValueError("Invalid target agent ID")
        target_id = target_id.strip()
        if target_id:
            if agent_id is not None and target_id == agent_id:
                raise ValueError("Target backend agent cannot be the agent itself")
            if require_existing_target:
                from vauxr.agents import registry

                target = registry.get_by_id(target_id)
                if target is None or target.type != "openclaw":
                    raise ValueError("Target backend agent must be a registered OpenClaw integration")
        extras["target_agent_id"] = target_id
    if "instructions" in body:
        instructions = body["instructions"]
        if (
            not isinstance(instructions, str)
            or len(instructions) > 8000
            or any((ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127 for c in instructions)
        ):
            raise ValueError("Invalid system instructions")
        extras["instructions"] = instructions.strip()
    return extras


def validate(
    body: object,
    *,
    allow_delegation: bool = False,
    agent_id: str | None = None,
    require_existing_target: bool = True,
) -> dict[str, str]:
    if not isinstance(body, dict):
        raise ValueError("invalid local runtime settings")
    extras: dict[str, str] = {}
    model_body: dict[object, object] = body
    if allow_delegation:
        extras = validate_delegation_fields(
            body, agent_id=agent_id, require_existing_target=require_existing_target
        )
        model_body = {k: v for k, v in body.items() if k not in DELEGATION_FIELDS}
    if set(model_body) == {"profile_id"}:
        from vauxr.settings.providers import ID, ProviderStore

        identity = model_body["profile_id"]
        if not isinstance(identity, str) or not ID.fullmatch(identity):
            raise ValueError("Invalid profile reference")
        if not any(p["id"] == identity for p in ProviderStore().read()["profiles"]):
            raise ValueError("Provider profile unavailable")
        return {"profile_id": identity, **extras}
    if (
        set(model_body) != set(EMPTY)
        or any(not isinstance(v, str) for v in model_body.values())
    ):
        raise ValueError("invalid local runtime settings")
    if model_body == EMPTY:
        return {**EMPTY, **extras}
    if model_body["provider"] != "ollama" or not 1 <= len(model_body["model"].strip()) <= 120:
        raise ValueError("Choose a local runtime and model")
    endpoint = urlsplit(model_body["endpoint"])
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
        or "cloud" in model_body["model"].lower()
        or any(ord(c) < 32 for c in model_body["model"])
    ):
        raise ValueError("Use an explicit local HTTP host and port and a local model")
    return {
        "provider": "ollama",
        "endpoint": model_body["endpoint"].rstrip("/"),
        "model": model_body["model"].strip(),
        **extras,
    }


async def answer(device_id: str, text: str) -> str:
    """Compatibility entry point; Support runs the same registered contract."""
    from vauxr.agents import registry
    from vauxr.agents.langchain import answer as registered_answer

    registry.ensure_support()
    return await registered_answer("vauxr-support", device_id, text)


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
                update_json(Path(get_config().data_dir) / "support.json", lambda _: config)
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
