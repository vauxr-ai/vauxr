"""HTTP API server (`/api/...`) + portal static files.

Every protected handler resolves a principal and an explicit policy operation.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
from collections.abc import Awaitable, Callable
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

import vauxr.agents.registry as agent_registry
import vauxr.devices.firmware as firmware_delivery
from vauxr.auth.policy import HTTP_OPERATIONS, UNSHIPPED, Operation, Principal, Role, allowed, audit_denial
from vauxr.auth.service import authenticate
from vauxr.config import get_config
from vauxr.devices import registry
from vauxr.devices.config import (
    VALID_FOLLOW_UP_MODES,
    VALID_VOICE_MODES,
    parse_button_actions,
    pipeline_mode,
    voice_mode,
    voice_mode_patch,
)
from vauxr.protocol import encode_text_message
from vauxr.provisioning.enrollment_http import attach_enrollment
from vauxr.provisioning.integration_http import attach_integration
from vauxr.provisioning.lifecycle_http import attach_lifecycle
from vauxr.speech.modes import VOICE_MODES, canonical_mode
from vauxr.web import webhooks
from vauxr.web.owner import (
    ORIGIN,
    attach_owner,
    cookie_name,
    owner_middleware,
    secure_request,
    session_principal,
)

if TYPE_CHECKING:
    from vauxr.agents.server import AgentServer

log = logging.getLogger("vauxr.http")

WEB_CLIENT_DIST = "web-client/dist"
PACKAGED_WEB_DIST = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_web_dist"
)


def resolve_web_dist_dir() -> str | None:
    """Resolve static portal files: prefer local ./web-client/dist, else packaged _web_dist."""
    local = os.path.join(os.getcwd(), WEB_CLIENT_DIST)
    if os.path.isdir(local):
        return local
    if os.path.isdir(PACKAGED_WEB_DIST):
        return PACKAGED_WEB_DIST
    return None

VALID_COMMANDS = frozenset({"set_volume", "mute", "unmute", "reboot", "ota", "set_barge_in"})

_MIME_TYPES = {
    ".html": "text/html",
    ".js": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def transport_boundary(handler: Handler) -> Handler:
    """Explicit boundary for handlers that authorize individual socket/media messages."""
    handler.authz_boundary = True  # type: ignore[attr-defined]
    return handler


@web.middleware
async def policy_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    if (request.method != "OPTIONS" and handler is not serve_static
            and not getattr(handler, "authz_boundary", False)):
        audit_denial(False)
        return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


def _http_principal(request: web.Request) -> Principal | None:
    principal = session_principal(request)
    if principal is None:
        header = request.headers.get("Authorization", "")
        principal = authenticate(header[7:] if header.startswith("Bearer ") else None)
        if principal is not None and principal.role == Role.OWNER:
            return None
    return principal


def _require_auth(handler: Handler) -> Handler:
    @wraps(handler)
    async def wrapped(request: web.Request) -> web.StreamResponse:
        principal = _http_principal(request)
        if (principal is not None and principal.role == Role.INTEGRATION
                and request.app[ORIGIN].startswith("https://") and not secure_request(request)):
            audit_denial(True)
            return web.json_response({"error": "forbidden"}, status=403)
        operation = HTTP_OPERATIONS.get(handler.__name__)
        if not allowed(principal, operation):
            audit_denial(principal is not None)
            status = 401 if principal is None else 403
            return web.json_response(
                {"error": "unauthorized" if status == 401 else "forbidden"}, status=status
            )
        if operation in UNSHIPPED:
            return web.json_response({"error": "operation not implemented"}, status=501)
        return await handler(request)

    return transport_boundary(wrapped)


@web.middleware
async def cors_middleware(request: web.Request, handler) -> web.StreamResponse:
    if request.method == "OPTIONS":
        resp: web.StreamResponse = web.Response(status=204)
    else:
        resp = await handler(request)
    # Same-origin owner API never enables credentialed cross-origin access.
    if (not request.path.startswith(("/api/auth/", "/api/enrollment/", "/api/lifecycle/", "/api/integrations/"))
            and cookie_name(request) not in request.cookies):
        resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


def _device_dict(d: registry.DeviceEntry) -> dict[str, Any]:
    from vauxr.speech.store import get_store as voice_store
    chat_only = voice_store().chat_only(d.id)
    out: dict[str, Any] = {
        "id": d.id,
        "name": d.name,
        **({"chat_only": True} if chat_only else {}),
        "state": d.state,
        "volume": d.volume,
        "lastSeen": d.last_seen.isoformat().replace("+00:00", "Z"),
        "config": {"pipeline_mode": None if chat_only else pipeline_mode(registry.get_config_for(d.id)), "voice_mode": None if chat_only else voice_mode(registry.get_config_for(d.id)),
                   **{k: v for k, v in d.config.items()
                   if k in {"name", "voice", "follow_up_mode", "barge_in", "output_sample_rate",
                            "button_actions"}}},
    }
    if d.platform:
        out["platform"] = d.platform
    if d.fw_version:
        out["fw_version"] = d.fw_version
    return out


def _offline_device_dict(
    subject: str, *, retired: bool, display_name: str | None = None
) -> dict[str, Any]:
    from vauxr.speech.store import get_store as voice_store

    cfg = registry.get_config_for(subject)
    chat_only = voice_store().chat_only(subject)
    configured_name = cfg.get("name")
    name = (
        configured_name
        if isinstance(configured_name, str) and configured_name
        else (display_name or subject)
    )
    return {
        "id": subject,
        "name": name,
        **({"chat_only": True} if chat_only else {}),
        "state": "retired" if retired else "offline",
        "connected": False,
        "credential_state": "retired" if retired else "active",
        "volume": None,
        "lastSeen": None,
        "config": {
            "pipeline_mode": None if chat_only else pipeline_mode(cfg),
            "voice_mode": None if chat_only else voice_mode(cfg),
            **{
                k: v
                for k, v in cfg.items()
                if k in {"name", "voice", "follow_up_mode", "barge_in", "output_sample_rate",
                         "button_actions"}
            },
        },
    }


# --- /api/devices ---


@_require_auth
async def list_devices(request: web.Request) -> web.Response:
    connected = registry.get_all()
    devices = [_device_dict(d) for d in connected]
    include_offline = request.query.get("include_offline", "").lower() in ("1", "true", "yes")
    if include_offline:
        from vauxr.auth.service import get_store as auth_store

        connected_ids = {d.id for d in connected}
        store = auth_store()
        enrollment_names: dict[str, str] = {}
        for row in store.enrollment.get("requests", {}).values():
            dev_id = row.get("device_id")
            disp = row.get("display_name")
            if isinstance(dev_id, str) and isinstance(disp, str) and disp:
                enrollment_names[dev_id] = disp
        by_subject: dict[str, list[Any]] = {}
        for record in store.records:
            if record.role == Role.DEVICE and record.subject not in connected_ids:
                by_subject.setdefault(record.subject, []).append(record)
        for subject in sorted(by_subject):
            retired = not any(store.usable(r) for r in by_subject[subject])
            devices.append(
                _offline_device_dict(
                    subject,
                    retired=retired,
                    display_name=enrollment_names.get(subject),
                )
            )
    log.debug("200 devices listed: %d", len(devices))
    return web.json_response(devices)


@_require_auth
async def device_metrics(request: web.Request) -> web.Response:
    from vauxr.devices.metrics import WINDOWS, get_store

    device_id = request.match_info["device_id"]
    if registry.get(device_id) is None:
        return web.json_response({"error": "device not found"}, status=404)
    window = request.match_info.get("window", request.query.get("window", "24h"))
    if window not in WINDOWS:
        return web.json_response({"error": "window must be 1h, 24h, 7d or 30d"}, status=400)
    return web.json_response(get_store().view(device_id, window))


@_require_auth
async def update_device(request: web.Request) -> web.Response:
    device_id = request.match_info["device_id"]
    device = registry.get(device_id)
    if device is None:
        return web.json_response({"error": "device not found"}, status=404)

    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)

    patch: dict[str, Any] = {}
    combined_mode = None
    if "voice_mode" in body:
        combined_mode = "live" if body["voice_mode"] == "realtime" else body["voice_mode"]
        if not isinstance(combined_mode, str) or combined_mode not in VALID_VOICE_MODES:
            return web.json_response(
                {"error": "voice_mode must be websocket | webrtc | live"}, status=400
            )
    if "transport_mode" in body:
        if body["transport_mode"] not in ("websocket", "webrtc"):
            return web.json_response({"error": "Choose WebSocket or WebRTC transport"}, status=400)
        patch["transport_mode"] = body["transport_mode"]
    if "pipeline_mode" in body:
        mode = canonical_mode(body["pipeline_mode"])
        if not isinstance(mode, str) or mode not in VOICE_MODES:
            return web.json_response({"error": "pipeline_mode must be pipeline | live"}, status=400)
        patch["pipeline_mode"] = mode
    if "name" in body:
        if not isinstance(body["name"], str):
            return web.json_response({"error": "name must be a string"}, status=400)
        patch["name"] = body["name"]
    if "voice" in body:
        if not isinstance(body["voice"], bool):
            return web.json_response({"error": "voice must be a boolean"}, status=400)
        patch["voice"] = body["voice"]
    if "follow_up_mode" in body:
        mode = body["follow_up_mode"]
        if not isinstance(mode, str) or mode not in VALID_FOLLOW_UP_MODES:
            return web.json_response(
                {"error": "follow_up_mode must be 'auto' | 'always' | 'never'"}, status=400
            )
        patch["follow_up_mode"] = mode
    if "barge_in" in body:
        if not isinstance(body["barge_in"], bool):
            return web.json_response({"error": "barge_in must be a boolean"}, status=400)
        patch["barge_in"] = body["barge_in"]
    if "output_sample_rate" in body:
        rate = body["output_sample_rate"]
        if rate is not None and (type(rate) is not int or rate not in (16000, 22050, 24000, 44100)):
            return web.json_response({"error": "output_sample_rate must be 16000, 22050, 24000, 44100 or null"}, status=400)
        patch["output_sample_rate"] = rate
    if "button_actions" in body:
        actions, err = parse_button_actions(body["button_actions"])
        if err:
            return web.json_response({"error": err}, status=400)
        patch["button_actions"] = actions

    if combined_mode is not None:
        # The combined selector owns its policy fields; legacy fields in the
        # same request must not undo its transport/pipeline/barge-in invariants.
        patch.update(voice_mode_patch(combined_mode))
    if patch.get("transport_mode") == "websocket":
        patch["barge_in"] = False

    from vauxr.speech.store import VoiceConflict

    try:
        nxt = registry.update_config(device_id, patch)  # type: ignore[arg-type]
    except VoiceConflict as error:
        return web.json_response({"error": str(error)}, status=409)
    except (ValueError, TypeError) as error:
        return web.json_response({"error": str(error)}, status=400)
    if nxt.get("name"):
        device.name = nxt["name"]
    log.info("200 device updated: %s", device_id)
    return web.json_response(_device_dict(device))


@_require_auth
async def announce(request: web.Request) -> web.Response:
    device_id = request.match_info["device_id"]
    device = registry.get(device_id)
    if device is None:
        return web.json_response({"error": "device not found"}, status=404)
    from vauxr.announcements import ANNOUNCEMENT_TEXT_LIMIT, AnnouncementResult, submit_announcement
    from vauxr.server import APP_STATE

    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip():
        return web.json_response({"error": "missing text"}, status=400)
    if len(text) > ANNOUNCEMENT_TEXT_LIMIT:
        return web.json_response({"error": "announcement text too long"}, status=400)

    from vauxr.speech.store import get_store as voice_store

    if voice_store().chat_only(device_id):
        return web.json_response({"error": voice_store().no_voice_message()}, status=409)
    state = request.app.get(APP_STATE)
    result = await submit_announcement(device, text.strip(), state.agent_server if state else None)
    if result is AnnouncementResult.QUEUED:
        return web.json_response({"ok": True, "status": "queued"}, status=202)
    if result is AnnouncementResult.FULL:
        return web.json_response({"error": "announcement queue full"}, status=429)
    if result is AnnouncementResult.OFFLINE:
        return web.json_response({"error": "device not found"}, status=404)
    if result is AnnouncementResult.UNAVAILABLE:
        return web.json_response({"error": "announcement playback unavailable"}, status=503)
    return web.json_response({"ok": True})


@_require_auth
async def device_command(request: web.Request) -> web.Response:
    device_id = request.match_info["device_id"]
    device = registry.get(device_id)
    if device is None:
        return web.json_response({"error": "device not found"}, status=404)

    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict) or not isinstance(body.get("command"), str):
        return web.json_response({"error": "missing command"}, status=400)
    cmd = body["command"]
    if cmd not in VALID_COMMANDS:
        return web.json_response({"error": f"unknown command: {cmd}"}, status=400)

    operation = Operation.FIRMWARE_INITIATE if cmd == "ota" else Operation.CONTROL
    if not allowed(_http_principal(request), operation):
        audit_denial(True)
        return web.json_response({"error": "forbidden"}, status=403)
    params = body.get("params")
    if cmd == "ota":
        if not isinstance(params, dict) or not isinstance(params.get("url"), str) or not params["url"]:
            return web.json_response({"error": "ota requires params.url"}, status=400)
        url = params["url"]
        if not url.startswith("http://") and not url.startswith("https://"):
            return web.json_response({"error": "ota url must be http:// or https://"}, status=400)
    if cmd == "set_barge_in":
        if not isinstance(params, dict) or "enabled" not in params:
            return web.json_response({"error": "set_barge_in requires params.enabled"}, status=400)
        enabled = params["enabled"]
        if not isinstance(enabled, bool):
            return web.json_response({"error": "params.enabled must be a boolean"}, status=400)
        nxt = registry.update_config(device_id, {"barge_in": enabled})
        log.info("command: set_barge_in enabled=%s → %s", enabled, device_id)
        return web.json_response({"ok": True, "barge_in": nxt.get("barge_in", enabled)})

    frame: dict[str, Any] = {"type": "device.control", "command": cmd}
    if "params" in body:
        frame["params"] = body["params"]

    await _device_send_text(device.ws, frame)
    log.info("command: %s → %s", cmd, device_id)
    return web.json_response({"ok": True})


# --- /api/agents ---


@_require_auth
async def list_agents(_request: web.Request) -> web.Response:
    from dataclasses import asdict

    from vauxr.agents.avatars import metadata
    from vauxr.agents.integration_metadata import public_metadata, type_label
    from vauxr.plugins.host import get_default_host
    from vauxr.speech.store import get_store as voice_store

    host = get_default_host()

    def _instance_schema(agent_type: str) -> tuple[str | None, list[dict[str, object]]]:
        resolved = host.resolve_agent_plugin(agent_type)
        if resolved is None or resolved[0] != "agent":
            return None, []
        plugin_id = resolved[1]
        record = host.plugins.get(plugin_id)
        if record is None or record.manifest is None or not record.manifest.instance_settings_fields:
            return plugin_id, []
        return plugin_id, [asdict(f) for f in record.manifest.instance_settings_fields]

    agents = []
    for c in agent_registry.get_all():
        plugin_id, instance_schema = _instance_schema(c.type)
        row: dict[str, object] = {
            "id": c.id,
            "definition_id": c.definition_id,
            "name": c.name,
            "chat_only": voice_store().chat_only_agent(c.id),
            "integration_metadata": public_metadata(c),
            "type": c.type,
            "type_label": type_label(c),
            "removable": agent_registry.is_agent_removable(c),
            "active": c.active,
            "createdAt": c.createdAt,
            "share_human_identity_with_live": c.share_human_identity_with_live,
            **metadata(c.id),
            **({"builtin": c.builtin} if c.builtin is not None else {}),
            **({"plugin_id": plugin_id} if plugin_id else {}),
            **({"instance_settings_schema": instance_schema} if instance_schema else {}),
        }
        agents.append(row)
    log.debug("200 agents listed: %d", len(agents))
    return web.json_response(agents)


@_require_auth
async def agent_avatar(request: web.Request) -> web.Response:
    import asyncio

    from vauxr.agents import avatars
    agent_id = request.match_info["agent_id"]
    if agent_registry.get_by_id(agent_id) is None:
        return web.json_response({"error": "agent not found"}, status=404)
    try:
        if request.method == "GET":
            try:
                data = avatars.path(agent_id).read_bytes()
            except FileNotFoundError:
                raise web.HTTPNotFound() from None
            return web.Response(body=data, content_type="image/png", headers={
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        raw = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.content.iter_chunked(65536):
                raw.extend(chunk)
                if len(raw) > avatars.MAX_BYTES:
                    raise web.HTTPRequestEntityTooLarge(max_size=avatars.MAX_BYTES, actual_size=len(raw))
        data = avatars.normalize(bytes(raw), request.content_type)
        avatars.save(agent_id, data)
        return web.json_response(avatars.metadata(agent_id))
    except (ValueError, TimeoutError):
        return web.json_response({"error": "Invalid image; use PNG, JPEG or WebP up to 2 MiB and 2048 by 2048"}, status=400)
    except (OSError, ImportError):
        return web.json_response({"error": "Avatar storage unavailable"}, status=503)


@_require_auth
async def delete_agent(request: web.Request) -> web.Response:
    from vauxr.agents.removal import remove_agent

    return await remove_agent(request, request.match_info["agent_id"])


@_require_auth
async def activate_agent(request: web.Request) -> web.Response:
    agent_id = request.match_info["agent_id"]
    if agent_registry.get_by_id(agent_id) is None:
        return web.json_response({"error": "agent not found"}, status=404)
    from vauxr.speech.store import VoiceConflict, get_store
    try:
        get_store().validate_fallback(agent_id)
    except VoiceConflict as error:
        return web.json_response({"error": str(error)}, status=409)
    if not agent_registry.activate(agent_id):
        return web.json_response({"error": "agent not found"}, status=404)
    return web.json_response({"ok": True})


@_require_auth
async def rename_agent(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    allowed_fields = {"name", "share_human_identity_with_live"}
    if not isinstance(body, dict) or not body or set(body) - allowed_fields:
        return web.json_response(
            {"error": "provide only allowed agent fields"}, status=400
        )
    if "share_human_identity_with_live" in body and type(body["share_human_identity_with_live"]) is not bool:
        return web.json_response(
            {"error": "share_human_identity_with_live must be a boolean"}, status=400
        )
    if "name" in body:
        name_val = body["name"]
        if not isinstance(name_val, str) or not 1 <= len(name_val.strip()) <= 200:
            return web.json_response(
                {"error": "name must contain 1 to 200 characters"}, status=400
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in name_val.strip()):
            return web.json_response(
                {"error": "name must not contain control characters"}, status=400
            )
    agent_id = request.match_info["agent_id"]
    try:
        if "name" in body:
            if not agent_registry.rename(agent_id, body["name"]):
                return web.json_response({"error": "agent not found"}, status=404)
        if "share_human_identity_with_live" in body:
            if not agent_registry.set_share_human_identity_with_live(
                agent_id, body["share_human_identity_with_live"]
            ):
                return web.json_response({"error": "agent not found"}, status=404)
    except ValueError as error:
        return web.json_response({"error": str(error)}, status=400)
    except OSError:
        message = (
            "Unable to save the agent name. Refresh before retrying."
            if set(body) == {"name"}
            else "Unable to save agent settings. Refresh before retrying."
        )
        return web.json_response({"error": message}, status=503)
    updated = agent_registry.get_by_id(agent_id)
    if updated is None:
        return web.json_response({"error": "agent not found"}, status=404)
    if set(body) == {"name"}:
        return web.json_response({"id": agent_id, "name": updated.name})
    return web.json_response(
        {
            "id": agent_id,
            "name": updated.name,
            "share_human_identity_with_live": updated.share_human_identity_with_live,
        }
    )


@_require_auth
async def rotate_token(request: web.Request) -> web.Response:
    # Replaced by the independently scoped enrollment/lifecycle packages.
    return web.json_response({"error": "operation not implemented"}, status=501)


# --- WS shim (works with both aiohttp WebSocketResponse and the FakeWs used in tests) ---


async def _device_send_text(ws, obj: dict[str, Any]) -> None:
    if getattr(ws, "closed", False):
        return
    try:
        await ws.send_str(encode_text_message(obj))
    except ConnectionResetError:
        pass


# --- /api/webhooks ---


@_require_auth
async def list_webhooks(_request: web.Request) -> web.Response:
    return web.json_response([webhooks.public_dict(w) for w in webhooks.get_all()])


@_require_auth
async def get_webhook_configuration(request: web.Request) -> web.Response:
    """Owner-only editing detail; keep list metadata and authorization redacted."""
    hook = webhooks.get(request.match_info["webhook_id"])
    if hook is None:
        return web.json_response({"error": "webhook not found"}, status=404)
    return web.json_response(
        {**webhooks.public_dict(hook), "url": hook.url, "body": hook.body},
        headers={"Cache-Control": "no-store"},
    )


def _webhook_fields(body: dict[str, Any], *, require_name_url: bool) -> tuple[dict[str, Any], str | None]:
    """Pull name/url/authorization/body from a JSON body. Returns (fields, error)."""
    fields: dict[str, Any] = {}
    if "name" in body or require_name_url:
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            return {}, "name is required"
        fields["name"] = name.strip()
    if "url" in body or require_name_url:
        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            return {}, "url is required"
        err = webhooks.validate_url(url.strip())
        if err:
            return {}, err
        fields["url"] = url.strip()
    if "authorization" in body:
        auth = body.get("authorization")
        if auth is None:
            fields["authorization"] = ""
        elif not isinstance(auth, str):
            return {}, "authorization must be a string"
        else:
            fields["authorization"] = auth
    if "body" in body:
        parsed, err = webhooks.parse_body(body.get("body"))
        if err:
            return {}, err
        fields["body"] = parsed
    return fields, None


@_require_auth
async def create_webhook(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    fields, err = _webhook_fields(body, require_name_url=True)
    if err:
        return web.json_response({"error": err}, status=400)
    hook = webhooks.create(
        fields["name"],
        fields["url"],
        fields.get("authorization", ""),
        fields.get("body"),
    )
    log.info("201 webhook created: %s (%s)", hook.name, hook.id)
    return web.json_response(webhooks.public_dict(hook), status=201)


@_require_auth
async def update_webhook(request: web.Request) -> web.Response:
    webhook_id = request.match_info["webhook_id"]
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    if webhooks.get(webhook_id) is None:
        return web.json_response({"error": "webhook not found"}, status=404)
    fields, err = _webhook_fields(body, require_name_url=False)
    if err:
        return web.json_response({"error": err}, status=400)
    kwargs: dict[str, Any] = {
        "name": fields.get("name"),
        "url": fields.get("url"),
        "authorization": fields.get("authorization"),
    }
    if "body" in fields:
        kwargs["body"] = fields["body"]
    hook = webhooks.update(webhook_id, **kwargs)
    if hook is None:
        return web.json_response({"error": "webhook not found"}, status=404)
    log.info("200 webhook updated: %s", webhook_id)
    return web.json_response(webhooks.public_dict(hook))


@_require_auth
async def delete_webhook(request: web.Request) -> web.Response:
    webhook_id = request.match_info["webhook_id"]
    if not webhooks.remove(webhook_id):
        return web.json_response({"error": "webhook not found"}, status=404)
    log.info("200 webhook deleted: %s", webhook_id)
    return web.json_response({"ok": True})


@_require_auth
async def duplicate_webhook(request: web.Request) -> web.Response:
    webhook_id = request.match_info["webhook_id"]
    hook = webhooks.duplicate(webhook_id)
    if hook is None:
        return web.json_response({"error": "webhook not found"}, status=404)
    log.info("201 webhook duplicated: %s (%s)", hook.name, hook.id)
    return web.json_response(webhooks.public_dict(hook), status=201)


# --- Static files ---


async def serve_static(request: web.Request) -> web.StreamResponse:
    if request.path == "/firmware-delivery" or request.path.startswith("/firmware-delivery/"):
        return web.json_response({"error": "not found"}, status=404, headers=firmware_delivery.HEADERS)
    if request.path == "/api" or request.path.startswith("/api/"):
        return web.json_response({"error": "not found"}, status=404)
    rel = request.path.lstrip("/")
    base = resolve_web_dist_dir()
    if base is None:
        return web.json_response({"error": "not found"}, status=404)

    root_str = os.path.realpath(base)
    index_path = os.path.join(root_str, "index.html")
    if not rel:
        target = index_path
    else:
        fullpath = os.path.realpath(os.path.normpath(os.path.join(root_str, rel)))
        if not fullpath.startswith(root_str + os.sep):
            return web.json_response({"error": "not found"}, status=404)
        target = fullpath if os.path.isfile(fullpath) else index_path

    if not os.path.isfile(target):
        return web.json_response({"error": "not found"}, status=404)

    ext = os.path.splitext(target)[1]
    ctype = _MIME_TYPES.get(ext) or mimetypes.guess_type(target)[0] or "application/octet-stream"
    return web.FileResponse(Path(target), headers={"Content-Type": ctype})


@_require_auth
async def serve_firmware(request: web.Request) -> web.StreamResponse:
    """Authenticated firmware download; publication is a separate owner operation."""
    name = request.match_info["filename"]
    if not firmware_delivery.is_valid_firmware_name(name):
        return web.json_response({"error": "not found"}, status=404)
    root_str = os.path.realpath(os.path.join(get_config().data_dir, "firmware"))
    candidate = os.path.normpath(os.path.join(root_str, name))
    fullpath = os.path.realpath(candidate)
    if not fullpath.startswith(root_str + os.sep):
        return web.json_response({"error": "not found"}, status=404)
    if fullpath != candidate or os.path.dirname(fullpath) != root_str or not os.path.isfile(fullpath):
        return web.json_response({"error": "not found"}, status=404)
    return web.FileResponse(
        Path(fullpath),
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


@_require_auth
async def mint_firmware_delivery(request: web.Request) -> web.Response:
    return await firmware_delivery.mint(request)


@transport_boundary
async def download_firmware_delivery(request: web.Request) -> web.StreamResponse:
    return await firmware_delivery.download(request)


async def _authorize_speech_management(request: web.Request) -> bool:
    """Owner-only speech management; device selection input is never authority."""
    principal = _http_principal(request)
    if not allowed(principal, Operation.SPEECH_CONFIG):
        audit_denial(principal is not None)
        if principal is None:
            raise web.HTTPUnauthorized()
        raise web.HTTPForbidden()
    return True


def attach_http_routes(app: web.Application) -> None:
    from vauxr.web.speech import attach_speech_routes

    attach_speech_routes(app, _authorize_speech_management, transport_boundary)
    from vauxr.telemetry.http import attach_telemetry
    attach_telemetry(app, transport_boundary)
    attach_owner(app)
    from vauxr.plugins import attach_plugins
    attach_plugins(app, transport_boundary)
    from vauxr.agents.local import attach_local_agents
    attach_local_agents(app, transport_boundary)
    from vauxr.humans.http import attach_humans
    attach_humans(app, transport_boundary)
    attach_enrollment(app)
    attach_lifecycle(app)
    attach_integration(app)
    async def _options(_r: web.Request) -> web.Response:
        return web.Response(status=204)

    app.router.add_route("OPTIONS", "/{tail:.*}", _options)
    app.router.add_get("/api/devices", list_devices)
    app.router.add_get("/api/devices/{device_id}/metrics", device_metrics)
    app.router.add_get("/api/devices/{device_id}/metrics/{window}", device_metrics)
    app.router.add_patch("/api/devices/{device_id}", update_device)
    app.router.add_post("/api/devices/{device_id}/announce", announce)
    app.router.add_post("/api/devices/{device_id}/command", device_command)
    app.router.add_get("/api/agents", list_agents)
    app.router.add_get("/api/agents/{agent_id}/avatar", agent_avatar)
    app.router.add_post("/api/agents/{agent_id}/avatar", agent_avatar)
    app.router.add_delete("/api/agents/{agent_id}", delete_agent)
    app.router.add_post("/api/agents/{agent_id}/activate", activate_agent)
    app.router.add_patch("/api/agents/{agent_id}", rename_agent)
    app.router.add_post("/api/agents/{agent_id}/rotate", rotate_token)
    app.router.add_get("/api/webhooks", list_webhooks)
    app.router.add_get("/api/webhooks/{webhook_id}", get_webhook_configuration)
    app.router.add_post("/api/webhooks", create_webhook)
    app.router.add_patch("/api/webhooks/{webhook_id}", update_webhook)
    app.router.add_delete("/api/webhooks/{webhook_id}", delete_webhook)
    app.router.add_post("/api/webhooks/{webhook_id}/duplicate", duplicate_webhook)
    app.router.add_get("/firmware/{filename}", serve_firmware)
    app[firmware_delivery.DELIVERIES] = {}
    app.router.add_post("/api/firmware-delivery/{filename}", mint_firmware_delivery)
    app.router.add_get(
        "/firmware-delivery/{token}/{filename}", download_firmware_delivery, allow_head=False,
    )


def make_http_app(_agent_server: AgentServer | None = None) -> web.Application:
    app = web.Application(middlewares=[owner_middleware, cors_middleware, policy_middleware])
    attach_http_routes(app)
    app.router.add_get("/{tail:.*}", serve_static)
    return app
