"""Lifecycle v1 HTTP/HTTPS polling API shared by firmware, browser and plugin clients."""

import asyncio
import contextlib
import json
import logging

from aiohttp import web

from vauxr.auth.policy import Principal, Role
from vauxr.provisioning.enrollment import EnrollmentError
from vauxr.provisioning.enrollment_http import ENROLLMENT, unique_object
from vauxr.provisioning.lifecycle import Lifecycle
from vauxr.web.owner import ORIGIN, OWNER, cookie_name, secure_request_failure, session_principal

log = logging.getLogger("vauxr.lifecycle")

LIFECYCLE = web.AppKey("lifecycle", Lifecycle)


async def lifecycle_endpoint(request: web.Request) -> web.Response:
    service = request.app[LIFECYCLE]
    try:
        failure = secure_request_failure(request)
        if failure is not None:
            log.warning("lifecycle request rejected (403): %s", failure)
            raise EnrollmentError("forbidden")
        if request.query_string:
            log.warning("lifecycle request rejected (403): unexpected query string")
            raise EnrollmentError("forbidden")
        origins = request.headers.getall("Origin", [])
        if len(origins) > 1:
            log.warning("lifecycle request rejected (403): multiple Origin headers (expected owner.origin=%r)",
                        request.app[ORIGIN])
            raise EnrollmentError("forbidden")
        origin = request.headers.get("Origin", request.app[ORIGIN])
        if origin != request.app[ORIGIN]:
            log.warning("lifecycle request rejected (403): Origin mismatch (Origin=%r, expected owner.origin=%r)",
                        origin, request.app[ORIGIN])
            raise EnrollmentError("forbidden")
        request.app[ENROLLMENT].rate_limit()
        if request.content_type != "application/json" or len(request.headers.getall("Authorization", [])) > 1:
            raise EnrollmentError("invalid_request")
        header = request.headers.get("Authorization", "")
        cookie = request.cookies.get(cookie_name(request), "")
        if header and cookie:
            raise EnrollmentError("invalid_request")
        raw = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.content.iter_chunked(1024):
                raw.extend(chunk)
                if len(raw) > 4096:
                    raise EnrollmentError("invalid_request")
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)

        def resolve() -> Principal | None:
            if cookie:
                return session_principal(request)
            principal = service.store.authenticate(header[7:] if header.startswith("Bearer ") else None)
            return principal if principal and principal.role != Role.OWNER else None

        result = service.execute(request.match_info["action"], body, resolve)
        response = web.json_response(result)
    except EnrollmentError as exc:
        code = str(exc)
        status = {"unauthorized": 401, "forbidden": 403, "not_found": 404,
                  "rate_limited": 429, "capacity": 429, "conflict": 409,
                  "unavailable": 409, "recovery_unavailable": 409}.get(code, 400)
        response = web.json_response({"error": code}, status=status)
    except (json.JSONDecodeError, UnicodeError, TimeoutError, RecursionError):
        log.debug("lifecycle request rejected (400): invalid JSON body")
        response = web.json_response({"error": "invalid_request"}, status=400)
    except (OSError, ValueError):
        response = web.json_response({"error": "lifecycle_unavailable"}, status=503)
    # Also enforce the visible post-rename state when durability reported failure.
    try:
        await disconnect_stale(request.app)
    except RuntimeError:
        response = web.json_response({"error": "transport_teardown_unavailable"}, status=503)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


lifecycle_endpoint.authz_boundary = True  # type: ignore[attr-defined]


async def disconnect_stale(app: web.Application) -> None:
    await disconnect_media(app)


async def disconnect_media(app: web.Application) -> None:
    # Media retains its originating credential and exact turn/peer callback.
    # Current routing and the device's current turn cannot identify old media.
    from vauxr.auth.connections import disconnect_stale as disconnect

    await disconnect(app[LIFECYCLE].store)


def attach_lifecycle(app: web.Application) -> None:
    app[LIFECYCLE] = Lifecycle(app[OWNER].store, app[ORIGIN])

    async def maintenance(application: web.Application) -> None:
        while True:
            try:
                application[LIFECYCLE].sweep()
                from vauxr.provisioning.integration_http import INTEGRATION

                if INTEGRATION in application:
                    application[INTEGRATION].sweep()
            except (OSError, ValueError):
                pass  # Failed load clears credentials; transport checks fail closed.
            try:
                await disconnect_stale(application)
            except RuntimeError:
                pass  # Retained failures are retried; authorization already fails closed.
            await asyncio.sleep(1)

    async def context(application: web.Application):
        application[LIFECYCLE].sweep()
        task = asyncio.create_task(maintenance(application))
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    app.cleanup_ctx.append(context)
    app.router.add_post("/api/lifecycle/v1/{action}", lifecycle_endpoint)
