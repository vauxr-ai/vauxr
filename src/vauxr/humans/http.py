"""Owner HTTP API for Vauxr humans, avatars, and voiceprint enrollment (/api/humans)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Awaitable, Callable

from aiohttp import web

from vauxr.auth.policy import Operation, allowed, audit_denial
from vauxr.humans import avatars
from vauxr.humans import store as human_store
from vauxr.humans.embedder import (
    TARGET_SAMPLE_RATE,
    decode_audio_to_pcm16,
    get_embedder,
    pcm16_duration_seconds,
)
from vauxr.humans.identifier import get_human_identifier
from vauxr.web.owner import session_principal

log = logging.getLogger("vauxr.humans.http")

MAX_VOICEPRINT_BYTES = 8 * 1024 * 1024
MAX_VOICEPRINT_SAMPLES_PER_REQUEST = 10
MIN_ENROLL_SAMPLE_SECONDS = 0.5

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _require_owner(request: web.Request, operation: Operation) -> web.Response | None:
    principal = session_principal(request)
    if not allowed(principal, operation):
        audit_denial(principal is not None)
        status = 401 if principal is None else 403
        return web.json_response(
            {"error": "unauthorized" if status == 401 else "forbidden"},
            status=status,
        )
    return None


async def _read_bounded(request: web.Request, max_bytes: int) -> bytes:
    raw = bytearray()
    async with asyncio.timeout(15):
        async for chunk in request.content.iter_chunked(65536):
            raw.extend(chunk)
            if len(raw) > max_bytes:
                raise web.HTTPRequestEntityTooLarge(max_size=max_bytes, actual_size=len(raw))
    return bytes(raw)


def _extract_embeddings_sync(raw_samples: list[tuple[bytes, int]]) -> list[list[float]]:
    """Decode raw WAV/PCM16 samples in memory and extract L2-normalized embeddings.

    Raw enrollment audio is never written to disk.
    """
    embedder = get_embedder()
    embeddings: list[list[float]] = []
    for data, default_rate in raw_samples:
        pcm16, sr = decode_audio_to_pcm16(data, default_sample_rate=default_rate)
        if pcm16_duration_seconds(pcm16, sr) < MIN_ENROLL_SAMPLE_SECONDS:
            raise ValueError("Voice sample is too short; speak for at least 1 second")
        if hasattr(embedder, "embed_pcm16"):
            try:
                emb = embedder.embed_pcm16(pcm16, sample_rate=sr, allow_download=True)  # type: ignore[call-arg]
            except TypeError:
                emb = embedder.embed_pcm16(pcm16, sample_rate=sr)
        else:
            emb = None
        if emb is None:
            raise RuntimeError(
                "Voiceprint embedding model is unavailable. Ensure onnxruntime and the model weights are available."
            )
        embeddings.append(emb)
    return embeddings


def attach_humans(
    app: web.Application,
    boundary: Callable[[Handler], Handler],
) -> None:
    async def list_humans(request: web.Request) -> web.Response:
        denied = _require_owner(request, Operation.HUMAN_LIST)
        if denied is not None:
            return denied
        humans = [human_store.public_dict(h) for h in human_store.get_all()]
        return web.json_response(humans, headers={"Cache-Control": "no-store"})

    async def create_human(request: web.Request) -> web.Response:
        denied = _require_owner(request, Operation.HUMAN_CONFIG)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({"error": "invalid JSON"}, status=400)
        if not isinstance(body, dict) or "name" not in body:
            return web.json_response({"error": "name is required"}, status=400)
        try:
            human = human_store.create(body["name"])
        except ValueError as err:
            return web.json_response({"error": str(err)}, status=400)
        except OSError:
            return web.json_response({"error": "Unable to save human"}, status=503)
        return web.json_response(human_store.public_dict(human), status=201)

    async def rename_human(request: web.Request) -> web.Response:
        denied = _require_owner(request, Operation.HUMAN_CONFIG)
        if denied is not None:
            return denied
        human_id = request.match_info["human_id"]
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({"error": "invalid JSON"}, status=400)
        if not isinstance(body, dict) or set(body) != {"name"}:
            return web.json_response({"error": "provide only the name"}, status=400)
        try:
            updated = human_store.rename(human_id, body["name"])
        except ValueError as err:
            return web.json_response({"error": str(err)}, status=400)
        except OSError:
            return web.json_response(
                {"error": "Unable to save the name. Refresh before retrying."},
                status=503,
            )
        if updated is None:
            return web.json_response({"error": "human not found"}, status=404)
        return web.json_response(human_store.public_dict(updated))

    async def delete_human(request: web.Request) -> web.Response:
        denied = _require_owner(request, Operation.HUMAN_CONFIG)
        if denied is not None:
            return denied
        human_id = request.match_info["human_id"]
        try:
            removed = human_store.remove(human_id)
        except OSError:
            return web.json_response({"error": "Unable to delete human"}, status=503)
        if not removed:
            return web.json_response({"error": "human not found"}, status=404)
        get_human_identifier().remove_human(human_id)
        return web.json_response({"ok": True})

    async def human_avatar(request: web.Request) -> web.StreamResponse:
        denied = _require_owner(
            request,
            Operation.HUMAN_LIST if request.method == "GET" else Operation.HUMAN_CONFIG,
        )
        if denied is not None:
            return denied
        human_id = request.match_info["human_id"]
        if human_store.get_by_id(human_id) is None:
            return web.json_response({"error": "human not found"}, status=404)
        try:
            if request.method == "GET":
                meta = avatars.metadata(human_id)
                if not meta:
                    return web.json_response({"error": "avatar not found"}, status=404)
                try:
                    data = avatars.path(human_id).read_bytes()
                except FileNotFoundError:
                    return web.json_response({"error": "avatar not found"}, status=404)
                return web.Response(
                    body=data,
                    content_type="image/png",
                    headers={
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
            if request.method == "DELETE":
                avatars.remove(human_id)
                return web.json_response({"ok": True})
            raw = await _read_bounded(request, avatars.MAX_BYTES)
            data = avatars.normalize(raw, request.content_type)
            avatars.save(human_id, data)
            return web.json_response(avatars.metadata(human_id))
        except web.HTTPRequestEntityTooLarge:
            return web.json_response(
                {"error": "Avatar image exceeds 2 MiB limit"},
                status=413,
            )
        except (ValueError, TimeoutError):
            return web.json_response(
                {"error": "Invalid image; use PNG, JPEG or WebP up to 2 MiB and 2048 by 2048"},
                status=400,
            )
        except (OSError, ImportError):
            return web.json_response({"error": "Avatar storage unavailable"}, status=503)

    async def enroll_voiceprint(request: web.Request) -> web.Response:
        denied = _require_owner(request, Operation.HUMAN_CONFIG)
        if denied is not None:
            return denied
        human_id = request.match_info["human_id"]
        if human_store.get_by_id(human_id) is None:
            return web.json_response({"error": "human not found"}, status=404)

        replace = request.query.get("replace", "true").lower() not in ("0", "false", "no")
        try:
            default_rate = int(request.query.get("sample_rate", str(TARGET_SAMPLE_RATE)))
        except ValueError:
            return web.json_response({"error": "invalid sample_rate"}, status=400)

        raw_samples: list[tuple[bytes, int]] = []
        ctype = (request.content_type or "").lower()
        try:
            if ctype == "application/json":
                body = await request.json()
                if not isinstance(body, dict) or not isinstance(body.get("samples"), list):
                    return web.json_response({"error": "samples array is required"}, status=400)
                if "replace" in body and isinstance(body["replace"], bool):
                    replace = body["replace"]
                items = body["samples"]
                if not items or len(items) > MAX_VOICEPRINT_SAMPLES_PER_REQUEST:
                    return web.json_response(
                        {"error": f"Provide between 1 and {MAX_VOICEPRINT_SAMPLES_PER_REQUEST} samples"},
                        status=400,
                    )
                for item in items:
                    if isinstance(item, str):
                        raw_samples.append((base64.b64decode(item), default_rate))
                    elif isinstance(item, dict) and isinstance(item.get("audio"), str):
                        sr = item.get("sample_rate", default_rate)
                        if not isinstance(sr, int) or sr < 8000 or sr > 96000:
                            return web.json_response({"error": "invalid sample_rate"}, status=400)
                        raw_samples.append((base64.b64decode(item["audio"]), sr))
                    else:
                        return web.json_response({"error": "invalid sample entry"}, status=400)
            elif ctype.startswith("multipart/"):
                reader = await request.multipart()
                total_bytes = 0
                while True:
                    part = await reader.next()
                    if part is None:
                        break
                    if part.name == "replace":
                        val = (await part.text()).strip().lower()
                        replace = val not in ("0", "false", "no")
                        continue
                    buf = bytearray()
                    while True:
                        chunk = await part.read_chunk(65536)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > MAX_VOICEPRINT_BYTES:
                            return web.json_response({"error": "Audio upload too large"}, status=413)
                        buf.extend(chunk)
                    if buf:
                        raw_samples.append((bytes(buf), default_rate))
                        if len(raw_samples) > MAX_VOICEPRINT_SAMPLES_PER_REQUEST:
                            return web.json_response(
                                {"error": f"At most {MAX_VOICEPRINT_SAMPLES_PER_REQUEST} samples allowed"},
                                status=400,
                            )
            else:
                raw = await _read_bounded(request, MAX_VOICEPRINT_BYTES)
                if raw:
                    raw_samples.append((raw, default_rate))
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"error": "Audio upload too large"}, status=413)
        except (ValueError, json.JSONDecodeError):
            return web.json_response({"error": "Invalid audio payload"}, status=400)

        if not raw_samples:
            return web.json_response({"error": "At least one audio sample is required"}, status=400)

        try:
            embeddings = await asyncio.to_thread(_extract_embeddings_sync, raw_samples)
        except ValueError as err:
            return web.json_response({"error": str(err)}, status=400)
        except RuntimeError as err:
            return web.json_response({"error": str(err)}, status=503)

        try:
            updated = human_store.set_voiceprints(human_id, embeddings, replace=replace)
        except ValueError as err:
            return web.json_response({"error": str(err)}, status=400)
        except OSError:
            return web.json_response({"error": "Unable to save voiceprint"}, status=503)
        if updated is None:
            return web.json_response({"error": "human not found"}, status=404)
        return web.json_response(human_store.public_dict(updated))

    async def delete_voiceprint(request: web.Request) -> web.Response:
        denied = _require_owner(request, Operation.HUMAN_CONFIG)
        if denied is not None:
            return denied
        human_id = request.match_info["human_id"]
        try:
            updated = human_store.clear_voiceprints(human_id)
        except OSError:
            return web.json_response({"error": "Unable to clear voiceprint"}, status=503)
        if updated is None:
            return web.json_response({"error": "human not found"}, status=404)
        get_human_identifier().remove_human(human_id)
        return web.json_response(human_store.public_dict(updated))

    app.router.add_get("/api/humans", boundary(list_humans))
    app.router.add_post("/api/humans", boundary(create_human))
    app.router.add_patch("/api/humans/{human_id}", boundary(rename_human))
    app.router.add_delete("/api/humans/{human_id}", boundary(delete_human))
    app.router.add_get("/api/humans/{human_id}/avatar", boundary(human_avatar))
    app.router.add_post("/api/humans/{human_id}/avatar", boundary(human_avatar))
    app.router.add_delete("/api/humans/{human_id}/avatar", boundary(human_avatar))
    app.router.add_post("/api/humans/{human_id}/voiceprint", boundary(enroll_voiceprint))
    app.router.add_delete("/api/humans/{human_id}/voiceprint", boundary(delete_voiceprint))
