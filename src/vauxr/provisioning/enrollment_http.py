"""Enrollment endpoints share the configured owner HTTP/HTTPS/proxy/cookie boundary."""

import asyncio
import json
import logging

from aiohttp import web

from vauxr.auth.policy import Principal, Role
from vauxr.provisioning.enrollment import Enrollment, EnrollmentError
from vauxr.provisioning.pairing_audio import AUDIO_SLOTS, load_prompts, proof_response, save_prompts
from vauxr.web.owner import ORIGIN, OWNER, cookie_name, secure_request_failure, session_principal

log = logging.getLogger("vauxr.enrollment")

ENROLLMENT = web.AppKey("enrollment", Enrollment)
CLIENT_ACTIONS = {"request", "prove", "redeem", "cancel", "status"}


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise EnrollmentError("invalid_request")
        result[key] = value
    return result


async def enrollment_endpoint(request: web.Request) -> web.Response:
    try:
        failure = secure_request_failure(request)
        if failure is not None:
            log.warning("enrollment request rejected (403): %s", failure)
            raise EnrollmentError("forbidden")
        if request.query_string:
            log.warning("enrollment request rejected (403): unexpected query string")
            raise EnrollmentError("forbidden")
        origins = request.headers.getall("Origin", [])
        if len(origins) > 1:
            log.warning("enrollment request rejected (403): multiple Origin headers (expected owner.origin=%r)",
                        request.app[ORIGIN])
            raise EnrollmentError("forbidden")
        origin = request.headers.get("Origin", request.app[ORIGIN])
        if origin != request.app[ORIGIN]:
            log.warning("enrollment request rejected (403): Origin mismatch (Origin=%r, expected owner.origin=%r)",
                        origin, request.app[ORIGIN])
            raise EnrollmentError("forbidden")
        service = request.app[ENROLLMENT]
        service.rate_limit()
        if request.content_type != "application/json":
            raise EnrollmentError("invalid_request")
        raw = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.content.iter_chunked(1024):
                raw.extend(chunk)
                if len(raw) > 4096:
                    raise EnrollmentError("invalid_request")
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        action = request.match_info["action"]
        if len(request.headers.getall("Authorization", [])) > 1:
            raise EnrollmentError("invalid_request")
        header = request.headers.get("Authorization", "")
        cookie = request.cookies.get(cookie_name(request), "")
        if header and (cookie or action in CLIENT_ACTIONS):
            raise EnrollmentError("invalid_request")

        def resolve() -> Principal | None:
            # execute() holds the shared transaction throughout this check and write.
            if cookie:
                return session_principal(request)
            principal = service.store.authenticate(header[7:] if header.startswith("Bearer ") else None)
            return principal if principal is not None and principal.role != Role.OWNER else None

        if action in {"prompts", "save-prompts"}:
            principal = resolve()
            if principal is None or principal.role != Role.OWNER:
                log.warning("enrollment %s rejected (403): owner role required", action)
                raise EnrollmentError("forbidden")
            if action == "prompts" and body != {}:
                raise EnrollmentError("invalid_request")
            try:
                result = load_prompts() if action == "prompts" else save_prompts(body)
            except ValueError:
                raise EnrollmentError("invalid_request") from None
        else:
            result = service.execute(action, body, resolve)
        response = await proof_response(request, result) if action == "prove" else web.json_response(result)
    except EnrollmentError as exc:
        code = str(exc)
        status = {
            "unauthorized": 401,
            "forbidden": 403,
            "not_found": 404,
            "rate_limited": 429,
            "capacity": 429,
            "already_owned": 409,
            "conflict": 409,
            "unavailable": 409,
        }.get(code, 400)
        response = web.json_response({"error": code}, status=status)
    except (json.JSONDecodeError, UnicodeError, TimeoutError, RecursionError):
        log.debug("enrollment request rejected (400): invalid JSON body")
        response = web.json_response({"error": "invalid_request"}, status=400)
    except (OSError, ValueError):
        response = web.json_response({"error": "enrollment_unavailable"}, status=503)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


enrollment_endpoint.authz_boundary = True  # type: ignore[attr-defined]


def attach_enrollment(app: web.Application) -> None:
    app[ENROLLMENT] = Enrollment(app[OWNER].store, app[ORIGIN])
    app[AUDIO_SLOTS] = asyncio.Semaphore(2)

    async def startup(application: web.Application) -> None:
        application[ENROLLMENT].initialize()

    app.on_startup.append(startup)
    app.router.add_post("/api/enrollment/v1/{action}", enrollment_endpoint)
