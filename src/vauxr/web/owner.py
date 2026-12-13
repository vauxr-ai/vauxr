"""Configured LAN HTTP or HTTPS boundary for owner credentials and cookie-authenticated APIs."""

import asyncio
import hmac
import ipaddress
import json
import logging
from collections.abc import Awaitable, Callable

from aiohttp import web

from vauxr.auth.owner import SESSION_SECONDS, OwnerAuth, OwnerError, environment_token
from vauxr.auth.policy import Principal
from vauxr.auth.service import get_store
from vauxr.config import get_config

log = logging.getLogger("vauxr.owner")

OWNER = web.AppKey("owner", OwnerAuth)
ORIGIN = web.AppKey("owner_origin", str)
PROXIES = web.AppKey("owner_proxies", tuple)
COOKIE = "__Host-vauxr_owner"
LAN_COOKIE = "vauxr_owner"
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def cookie_name(request: web.Request) -> str:
    return COOKIE if request.app[ORIGIN].startswith("https://") else LAN_COOKIE


def secure_request_failure(request: web.Request) -> str | None:
    """Return a non-secret reason if Host/scheme/proxy checks fail, else None."""
    origin = request.app[ORIGIN]
    expected_host = origin.split("://", 1)[1] if "://" in origin else ""
    hosts = request.headers.getall("Host", [])
    if not origin or hosts != [expected_host]:
        return f"Host mismatch (Host={hosts!r}, expected={expected_host!r} for owner.origin={origin!r})"
    # Never accept arbitrary forwarding chains or Forwarded in addition to our contract.
    if "Forwarded" in request.headers:
        return f"unexpected Forwarded header (owner.origin={origin!r})"
    forwarded = request.headers.getall("X-Forwarded-Proto", [])
    if origin.startswith("http://"):
        if request.secure or forwarded:
            return f"unexpected TLS or X-Forwarded-Proto={forwarded!r} for HTTP owner.origin={origin!r}"
        return None
    if request.secure:
        if forwarded:
            return f"unexpected X-Forwarded-Proto={forwarded!r} on direct TLS request (owner.origin={origin!r})"
        return None
    peer = request.transport.get_extra_info("peername") if request.transport else None
    if not peer or forwarded != ["https"]:
        return f"untrusted HTTP request for HTTPS owner.origin={origin!r} (X-Forwarded-Proto={forwarded!r})"
    try:
        address = ipaddress.ip_address(peer[0])
        if any(address in network for network in request.app[PROXIES]):
            return None
        return f"untrusted proxy peer {peer[0]!r} for HTTPS owner.origin={origin!r}"
    except ValueError:
        return f"invalid proxy peer address for HTTPS owner.origin={origin!r}"


def secure_request(request: web.Request) -> bool:
    return secure_request_failure(request) is None


def session_principal(request: web.Request) -> Principal | None:
    if OWNER not in request.app:
        return None
    if not secure_request(request):
        return None
    result = request.app[OWNER].session(request.cookies.get(cookie_name(request), ""))
    return result[0] if result else None


@web.middleware
async def owner_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    owner_path = request.path.startswith("/api/auth/")
    cookie = request.cookies.get(cookie_name(request), "")
    if not owner_path and not any(name in request.cookies for name in (COOKIE, LAN_COOKIE)):
        return await handler(request)
    try:
        failure = secure_request_failure(request)
        if failure is not None:
            log.warning("owner request rejected (403): %s", failure)
            raise web.HTTPForbidden()
        other_cookie = LAN_COOKIE if cookie_name(request) == COOKIE else COOKIE
        if other_cookie in request.cookies:
            log.warning("owner request rejected (403): mismatched cookie scheme for owner.origin=%r",
                        request.app[ORIGIN])
            raise web.HTTPForbidden()
        origins = request.headers.getall("Origin", [])
        if len(origins) > 1:
            log.warning("owner request rejected (403): multiple Origin headers (expected owner.origin=%r)",
                        request.app[ORIGIN])
            raise web.HTTPForbidden()
        origin = request.headers.get("Origin")
        if origin is not None and origin != request.app[ORIGIN]:
            log.warning("owner request rejected (403): Origin mismatch (Origin=%r, expected owner.origin=%r)",
                        origin, request.app[ORIGIN])
            raise web.HTTPForbidden()
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if origin != request.app[ORIGIN]:
                log.warning("owner request rejected (403): missing Origin on %s (expected owner.origin=%r)",
                            request.method, request.app[ORIGIN])
                raise web.HTTPForbidden()
            if not owner_path or request.path.endswith("/logout"):
                result = request.app[OWNER].session(cookie)
                csrf = request.headers.get("X-CSRF-Token", "")
                if result is None:
                    log.warning("owner request rejected (403): invalid or expired owner session on %s",
                                request.method)
                    raise web.HTTPForbidden()
                if not hmac.compare_digest(csrf.encode("utf-8"), result[1].csrf.encode("utf-8")):
                    log.warning("owner request rejected (403): CSRF token %s on %s",
                                "missing" if not csrf else "mismatch", request.method)
                    raise web.HTTPForbidden()
        response = await handler(request)
    except web.HTTPException as exc:
        response = web.json_response({"error": "forbidden" if exc.status == 403 else "invalid_request"},
                                     status=exc.status)
    except (OSError, ValueError):
        response = web.json_response({"error": "owner_unavailable"}, status=503)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


async def owner_endpoint(request: web.Request) -> web.Response:
    service = request.app[OWNER]
    action = request.match_info["action"]
    safe_action = action if action in {"status", "session", "claim", "save", "login", "logout"} else "unknown"
    log.debug("owner endpoint %s action=%s", request.method, safe_action)
    if request.query_string:
        log.debug("owner endpoint rejected (400): unexpected query string (action=%s)", safe_action)
        return web.json_response({"error": "invalid_request"}, status=400)
    if request.method in {"GET", "HEAD"}:
        if action == "status":
            return web.json_response(service.status())
        if action == "session":
            result = service.session(request.cookies.get(cookie_name(request), ""))
            if result:
                return web.json_response({"version": 1, "csrf_token": result[1].csrf,
                                          "expires_at": result[1].expires})
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response({"error": "not_found"}, status=404)
    try:
        service.rate_limit(action=safe_action)
        if request.content_type != "application/json":
            raise OwnerError("invalid_request")
        raw = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.content.iter_chunked(1024):
                raw.extend(chunk)
                if len(raw) > 4096:
                    raise OwnerError("invalid_request")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise OwnerError("invalid_request")
        if action == "claim" and set(body) == {"code"}:
            return web.json_response(service.claim(body["code"]))
        if action == "save" and set(body) == {"save_acknowledgement", "saved"}:
            service.acknowledge(body["save_acknowledgement"], body["saved"])
            return web.json_response({"version": 1, "state": "generated"})
        if action == "login" and set(body) == {"operator_token"}:
            cookie, session = service.login(body["operator_token"])
            response = web.json_response({"version": 1, "csrf_token": session.csrf,
                                          "expires_at": session.expires})
            response.set_cookie(cookie_name(request), cookie, secure=cookie_name(request) == COOKIE,
                                httponly=True, samesite="Strict", path="/", max_age=SESSION_SECONDS)
            return response
        if action == "logout" and not body:
            service.logout(request.cookies.get(cookie_name(request), ""))
            response = web.json_response({"version": 1, "logged_out": True})
            response.del_cookie(cookie_name(request), path="/", secure=cookie_name(request) == COOKIE,
                                httponly=True, samesite="Strict")
            return response
        raise OwnerError("invalid_request")
    except OwnerError as exc:
        code = str(exc)
        payload: dict[str, str] = {"error": code}
        if code == "invalid_login":
            state = service.status().get("state")
            if state in {"unclaimed", "recovery"}:
                payload["reason"] = state
        return web.json_response(payload, status=429 if code == "rate_limited" else 400)
    except (json.JSONDecodeError, UnicodeError, TimeoutError):
        log.debug("owner endpoint rejected (400): invalid JSON body (action=%s)", safe_action)
        return web.json_response({"error": "invalid_request"}, status=400)


owner_endpoint.authz_boundary = True  # type: ignore[attr-defined]


def attach_owner(app: web.Application) -> None:
    if owner_middleware not in app.middlewares:
        app.middlewares.insert(0, owner_middleware)
    owner = get_config().owner
    app[ORIGIN] = owner.origin
    app[PROXIES] = owner.trusted_proxies
    app[OWNER] = OwnerAuth(get_store(), environment_token(), origin=app[ORIGIN])

    async def startup(application: web.Application) -> None:
        application[OWNER].initialize()

    app.on_startup.append(startup)
    app.router.add_get("/api/auth/{action}", owner_endpoint)
    app.router.add_post("/api/auth/{action}", owner_endpoint)
