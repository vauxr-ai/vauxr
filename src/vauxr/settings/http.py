"""Settings routes attached through the existing speech feature boundary."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict

import aiohttp
from aiohttp import web

from vauxr.config_files import update_json
from vauxr.settings.providers import ID, ProviderStore, infer_model_kind, provider_specs, resolve_profile
from vauxr.speech.catalog import parse_backends, resolve_adapter, supported_adapters, visible_backends
from vauxr.speech.store import SpeechStore, VoiceConflict, get_store


def speech_registry() -> dict:
    return {
        "version": 1,
        "providers": [asdict(b) for b in visible_backends(get_store().backends.values())],
        "adapters": {
            "stt": sorted(supported_adapters("stt")),
            "tts": sorted(supported_adapters("tts")),
            "realtime": sorted(supported_adapters("realtime")),
        },
    }


def save_backend(identity: str, body: object) -> dict:
    store = get_store()
    if not isinstance(body, dict) or body.get("id") != identity:
        raise ValueError("Deployment ID must match the request")
    previous = store.backends.get(identity)
    if previous is not None and (
        body.get("kind") != previous.kind or body.get("adapter") != previous.adapter
    ):
        raise ValueError("Edit an existing deployment without changing its ID, mode or adapter")
    if previous is None and (not isinstance(identity, str) or not ID.fullmatch(identity)):
        raise ValueError("Invalid deployment ID")
    parsed = parse_backends([body], store.path)[0]
    if (
        len(parsed.host) > 253
        or any(c in parsed.host for c in " /@?#\\")
        or any(ord(c) < 33 for c in parsed.host)
        or len(parsed.model) > 200
        or any(ord(c) < 32 for c in parsed.model)
        or any(len(v) > 200 or any(ord(c) < 32 for c in v) for v in parsed.voices)
    ):
        raise ValueError("Invalid deployment host, model or voice")


    def change(data: dict) -> dict:
        result = {**data, "providers": [body if b["id"] == identity else b for b in data["providers"]]}
        if previous is None:
            result["providers"].append(body)
        candidate = object.__new__(SpeechStore)
        candidate.path = store.path
        candidate._load(json.loads(json.dumps(result)))
        from vauxr.devices import registry

        affected = set(store.devices) | set(store.assignments) | set(store.capabilities)
        affected |= {device.id for device in registry.get_all()}
        for device_id in affected:
            conflict = store._active_change(candidate, device_id)
            if conflict:
                raise VoiceConflict(conflict)
        return result

    store._load(update_json(store.path, change))
    return speech_registry()


def _extract_model_ids(rows: object, key: str, *, strip_prefix: str = "") -> list[str]:
    if not isinstance(rows, list):
        return []
    discovered: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_value = row.get(key)
        if not isinstance(raw_value, str):
            continue
        value = raw_value.removeprefix(strip_prefix) if strip_prefix else raw_value
        if 0 < len(value) <= 200 and not any(ord(c) < 32 for c in value):
            discovered.add(value)
    return sorted(discovered)[:256]


async def discover_profile(identity: str) -> dict:
    resolved = resolve_profile(identity)
    spec = provider_specs(include_disabled=True).get(resolved["provider"])
    if spec is None:
        raise ValueError("Model discovery unavailable for this provider; enter the model ID manually")
    protocol = spec.protocol
    base = resolved["endpoint"].rstrip("/")
    api_key = resolved["api_key"]
    headers: dict[str, str] = {}
    params: dict[str, str] = {}

    if protocol == "ollama":
        url = base + "/api/tags"
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
        rows_key, item_key, strip_prefix, source = "models", "name", "", "ollama-tags"
    elif protocol == "anthropic":
        url = (base + "/models") if base.endswith("/v1") else (base + "/v1/models")
        headers["anthropic-version"] = "2023-06-01"
        if api_key:
            headers["x-api-key"] = api_key
        rows_key, item_key, strip_prefix, source = "data", "id", "", "anthropic-models"
    elif protocol == "google":
        url = (base + "/models") if base.endswith("/v1beta") else (base + "/v1beta/models")
        if api_key:
            params["key"] = api_key
        rows_key, item_key, strip_prefix, source = "models", "name", "models/", "google-models"
    elif protocol == "openai":
        url = (base + "/models") if base.endswith("/v1") else (base + "/v1/models")
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
        rows_key, item_key, strip_prefix, source = "data", "id", "", "openai-models"
    else:
        raise ValueError("Model discovery unavailable for this provider; enter the model ID manually")

    try:
        async with (
            asyncio.timeout(5),
            aiohttp.ClientSession(headers=headers) as client,
            client.get(url, params=params or None, allow_redirects=False) as response,
        ):
            if response.status != 200:
                raise ValueError("Model discovery unavailable; enter the model ID manually")
            raw = await response.content.read(262145)
            if len(raw) > 262144:
                raise ValueError("Model discovery response too large")
            data = json.loads(raw)
            raw_rows = data.get(rows_key, [])
            models = _extract_model_ids(
                raw_rows,
                item_key,
                strip_prefix=strip_prefix,
            )
            discovered: list[dict[str, object]] = []
            seen_discovered: set[tuple[str, str]] = set()
            if isinstance(raw_rows, list):
                for row in raw_rows:
                    if not isinstance(row, dict):
                        continue
                    raw_value = row.get(item_key)
                    if not isinstance(raw_value, str):
                        continue
                    model_id = raw_value.removeprefix(strip_prefix) if strip_prefix else raw_value
                    if not (0 < len(model_id) <= 200) or any(ord(c) < 32 for c in model_id):
                        continue
                    kind = infer_model_kind(model_id, row)
                    raw_voices = row.get("voices")
                    voices = (
                        [v for v in raw_voices if isinstance(v, str) and 0 < len(v) <= 200]
                        if isinstance(raw_voices, list)
                        else []
                    )
                    key = (model_id, kind)
                    if key not in seen_discovered:
                        seen_discovered.add(key)
                        discovered.append({"id": model_id, "kind": kind, "voices": voices})
            discovered.sort(key=lambda item: (str(item["kind"]), str(item["id"])))
            return {"models": models, "discovered": discovered[:256], "source": source}
    except (aiohttp.ClientError, OSError, TimeoutError, TypeError, AttributeError, json.JSONDecodeError):
        raise ValueError("Model discovery unavailable; enter the model ID manually") from None


async def discover_speech(identity: str) -> dict:
    """Discover speech models/voices through the owning PluginHost adapter."""
    backend = get_store().backends.get(identity)
    if backend is None:
        raise ValueError("Deployment unavailable")
    resolved = resolve_adapter(backend.kind, backend.adapter)
    if resolved is None:
        raise ValueError("Deployment plugin is disabled or unavailable")
    adapter = resolved[1]
    discover_fn = getattr(adapter, "discover_backend", None)
    if callable(discover_fn):
        return await discover_fn(backend)
    list_voices_fn = getattr(adapter, "list_voices", None)
    if backend.kind in ("tts", "realtime") and callable(list_voices_fn):
        voices = [v.id for v in await list_voices_fn()]
        return {"models": [], "voices": voices or list(backend.voices), "source": "plugin"}
    return {
        "models": [],
        "voices": list(backend.voices),
        "source": "configured",
        "message": "No built-in discovery endpoint; configured values are retained.",
    }


Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def attach_settings_routes(
    app: web.Application,
    authorize: Callable[[web.Request], Awaitable[bool]],
    boundary: Callable[[Handler], Handler],
) -> None:
    async def handle(request: web.Request) -> web.Response:
        if not await authorize(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            if request.query_string:
                raise ValueError("Query parameters are unsupported")
            path = request.path
            identity = request.match_info.get("profile_id", "")
            if path == "/api/settings/providers":
                result = ProviderStore().view()
            elif path.endswith("/speech-auth"):
                body = await request.json()
                if not isinstance(body, dict) or set(body) != {"backend_id", "profile_id"}:
                    raise ValueError("Expected backend_id and profile_id")
                result = ProviderStore().bind_speech(body["backend_id"], body["profile_id"])
            elif identity:
                result = (
                    await discover_profile(identity)
                    if path.endswith("/discover")
                    else ProviderStore().save(identity, await request.json())
                )
            elif path == "/api/settings/speech":
                result = speech_registry()
            elif path.endswith("/discover"):
                result = await discover_speech(request.match_info["backend_id"])
            else:
                result = save_backend(request.match_info["backend_id"], await request.json())
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except VoiceConflict:
            return web.json_response(
                {"error": "Voice is active. Stop voice before changing its deployment."}, status=409
            )
        except (ValueError, TypeError, KeyError):
            # Never reflect provider bodies, identifiers, submitted values, or secrets.
            return web.json_response(
                {"error": "Invalid or unavailable settings. Check the fields and refresh before retrying."},
                status=400,
            )
        except OSError:
            return web.json_response(
                {"error": "Settings storage unavailable. Refresh before retrying."}, status=503
            )

    wrapped = boundary(handle)
    app.router.add_get("/api/settings/providers", wrapped)
    app.router.add_put("/api/settings/providers/profiles/{profile_id}", wrapped)
    app.router.add_post("/api/settings/providers/profiles/{profile_id}/discover", wrapped)
    app.router.add_put("/api/settings/providers/speech-auth", wrapped)
    app.router.add_get("/api/settings/speech", wrapped)
    app.router.add_put("/api/settings/speech/{backend_id}", wrapped)
    app.router.add_post("/api/settings/speech/{backend_id}/discover", wrapped)
