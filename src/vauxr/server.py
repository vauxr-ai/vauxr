"""Entry point — device WS + agent WS + HTTP API in one aiohttp app.

Port of `src/server.ts`. The single-process design matches the Node
version: one event loop, one process, one aiohttp Application.
"""

from __future__ import annotations

import asyncio
import logging
import re
import signal
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from aiohttp import WSMsgType, web

import vauxr.agents.registry as agent_registry
import vauxr.auth.connections as auth_connections
import vauxr.devices.registry as registry
from vauxr.agents.server import AgentServer
from vauxr.auth.policy import WS_OPERATIONS, Operation, Principal, Role, allowed, audit_denial
from vauxr.auth.service import authenticate, current, diagnose_token, get_store
from vauxr.config import EnvVars, get_config
from vauxr.devices.config import pipeline_mode, transport_mode
from vauxr.devices.settings import realtime_policy_extras
from vauxr.pipeline import is_awaiting_agent_response, run_voice_turn
from vauxr.plugins.connectors.openclaw.client import OpenClawClient
from vauxr.protocol import encode_text_message, parse_text_message
from vauxr.speech.modes import canonical_mode, legacy_mode
from vauxr.speech.store import Selection, resolve
from vauxr.speech.store import get_store as get_speech_store
from vauxr.web.owner import owner_middleware
from vauxr.web.server import (
    attach_http_routes,
    cors_middleware,
    policy_middleware,
    serve_static,
    transport_boundary,
)

log = logging.getLogger("vauxr.server")


class ConnectionState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    PROCESSING = "PROCESSING"


@dataclass
class ConnectionCtx:
    state: ConnectionState = ConnectionState.IDLE
    device_id: str | None = None
    principal: Principal | None = None
    authority: auth_connections.Connection | None = None
    hello_received: bool = False
    audio_chunks: list[bytes] = field(default_factory=list)
    output_sample_rate: int | None = None
    speech_selection: Selection | None = None
    realtime: bool = False
    realtime_media: bool = False
    turn_id: int = 0
    startup: Any = None
    chat_tasks: set[asyncio.Task[None]] = field(default_factory=set)


@dataclass
class AppState:
    openclaw_client: OpenClawClient | None = None
    agent_server: AgentServer = field(default_factory=AgentServer)
    plugin_host: Any = None


APP_STATE: web.AppKey[AppState] = web.AppKey("state", AppState)


# --- WS helpers ---


async def send_json(ws: web.WebSocketResponse, obj: dict[str, Any]) -> None:
    if ws.closed:
        return
    try:
        await ws.send_str(encode_text_message(obj))
    except ConnectionResetError:
        pass


async def handle_text(
    state: AppState, ws: web.WebSocketResponse, ctx: ConnectionCtx, raw: str
) -> None:
    msg = parse_text_message(raw)
    if msg is None or not isinstance(msg.get("type"), str):
        await send_json(ws, {"type": "error", "code": "INVALID_MESSAGE", "message": "Invalid JSON"})
        return

    if not await _authorize_message(ws, ctx, msg):
        return
    msg_type = msg["type"]
    if ctx.realtime_media and msg_type in {"voice.start", "voice.end"}:
        from vauxr.realtime.session import get_manager
        if not get_manager().has_live_session(ctx.device_id):
            await _realtime_stop(ctx)
    if msg_type == "hello":
        await _hello(ws, ctx, msg)
    elif msg_type == "device.status":
        if ctx.device_id is not None:
            entry = registry.get(ctx.device_id)
            if entry is not None and entry.ws is ws and entry.binding.principal == ctx.principal:
                entry.report_volume(msg.get("volume"))
    elif msg_type == "voice.start":
        # Turn-based capture doesn't apply mid-realtime: running it on the same WS
        # would clobber the agent response listener and force registry state to
        # idle while WebRTC is still up. (A device using realtime won't send this;
        # this is a guard against a stale/confused client.)
        if ctx.realtime:
            log.warning("ignoring voice.start during realtime session: %s", ctx.device_id)
        else:
            await _voice_start(state, ws, ctx, msg)
    elif msg_type == "voice.end":
        if not ctx.realtime:
            await _voice_end(state, ws, ctx)
    elif msg_type == "abort":
        # End both the Pipeline turn and any initializing or active peer.
        if ctx.realtime:
            await _realtime_stop(ctx)
        else:
            _voice_abort(ctx)
    elif msg_type == "realtime.start":
        await _realtime_start(state, ws, ctx, msg)
    elif msg_type == "realtime.followup.ready":
        from vauxr.realtime.session import get_manager

        if get_manager().accept_followup_ready(ctx.device_id, ws, msg.get("request_id")):
            ctx.realtime = ctx.realtime_media = True
    elif msg_type == "realtime.followup.rejected":
        from vauxr.realtime.session import get_manager

        get_manager().reject_followup(ctx.device_id, ws, msg.get("request_id"), msg.get("reason"))
    elif msg_type == "realtime.media_ready":
        if (ctx.startup is not None and type(msg.get("startup_id")) is int
                and type(msg.get("next_seq")) is int):
            if ctx.startup.finish_ws(msg["startup_id"], msg["next_seq"]):
                ctx.realtime_media = True
    elif msg_type == "realtime.pause":
        _realtime_pause(ctx)
    elif msg_type == "realtime.resume":
        _realtime_resume(ctx)
    elif msg_type == "realtime.stop":
        await _realtime_stop(ctx, message=msg)
    elif msg_type == "device.button":
        await _device_button(state, ctx, msg)
    elif msg_type == "text.input":
        await _text_input(state, ws, ctx, msg)
    elif msg_type == "client.action.result":
        if ctx.device_id is not None:
            registry.resolve_client_action_result(ctx.device_id, ws, msg)
    else:
        await send_json(
            ws,
            {"type": "error", "code": "UNKNOWN_MESSAGE", "message": f"Unknown type: {msg_type}"},
        )


async def _authorize_message(ws: web.WebSocketResponse, ctx: ConnectionCtx, msg: dict[str, Any]) -> bool:
    operation = WS_OPERATIONS.get(msg.get("type"))
    principal = authenticate(msg.get("token")) if "token" in msg else ctx.principal
    # Status and client.action.result belong strictly to this authenticated socket.
    is_status = msg.get("type") in {"device.status", "client.action.result"}
    resource = ctx.device_id if is_status else msg.get("device_id", ctx.device_id)
    authenticated = current(principal)
    valid = (authenticated and allowed(principal, operation, resource=resource)
             and (ctx.principal is None or principal == ctx.principal)
             and (ctx.device_id is None or resource == ctx.device_id))
    if ctx.principal is not None:
        live = registry.get(ctx.device_id)
        valid = valid and live is not None and live.ws is ws
    if not valid or (is_status and not ctx.hello_received):
        if not authenticated:
            if "token" in msg:
                reason = diagnose_token(msg.get("token"))
            elif ctx.principal is not None:
                reason = "revoked"
            else:
                reason = "missing token"
        elif operation is None:
            reason = "wrong role/scope"
        elif principal is not None and principal.role != Role.DEVICE:
            reason = "wrong role/scope"
        elif principal is not None and (not resource or resource != principal.subject):
            reason = "wrong role/scope"
        elif is_status and not ctx.hello_received:
            reason = "wrong role/scope"
        else:
            reason = "wrong role/scope"
        log.warning("device ws auth rejected: %s", reason)
        audit_denial(authenticated)
        await send_json(ws, {"type": "error", "code": "FORBIDDEN" if authenticated else "UNAUTHORIZED",
                             "message": "Access denied"})
        await ws.close()
        return False
    if ctx.principal is None:
        if msg.get("type") not in {"hello", "voice.start", "realtime.start"}:
            log.warning("device ws auth rejected: wrong role/scope")
            audit_denial(True)
            await send_json(ws, {"type": "error", "code": "FORBIDDEN", "message": "Access denied"})
            await ws.close()
            return False
        ctx.principal = principal
        ctx.device_id = resource

        teardown: list[auth_connections.Teardown] = []

        async def close_revoked() -> None:
            if not teardown:
                teardown.append(auth_connections.Teardown(
                    lambda: ws.close(code=4003, message=b"authorization revoked")
                ))
                live = registry.get(ctx.device_id)
                if live is None or live.ws is ws:
                    registry.abort_active_turn(ctx.device_id)
                    registry.unregister(ctx.device_id, ws)
                    if ctx.realtime:
                        from vauxr.realtime.session import get_manager

                        teardown.append(auth_connections.Teardown(lambda: get_manager().stop(ctx.device_id)))
            await auth_connections.run_teardowns(teardown)

        ctx.authority = auth_connections.retain(principal, close_revoked)
    return True


async def _hello(ws: web.WebSocketResponse, ctx: ConnectionCtx, msg: dict[str, Any]) -> None:
    """Boot-time handshake: device advertises capabilities, server returns policy.

    The device is intentionally dumb — whether realtime is enabled, which
    transport to use, and the WebRTC endpoints are all decided here (server-side)
    from config gated by the device's advertised caps.
    """
    caps = msg.get("caps")
    caps_list = [c for c in caps if isinstance(c, str)] if isinstance(caps, list) else []
    from vauxr.speech.store import get_store as voice_store
    store = voice_store()
    if ctx.device_id:
        store.record_capabilities(ctx.device_id, caps_list)
    conflict = store.conflict(ctx.device_id or "") if store.managed(ctx.device_id or "") else None
    rt = get_config().realtime
    # WebRTC needs an absolute offer URL at the device's trusted signaling origin
    # (firmware only arms realtime when offer_url shares that same origin — see
    # applyHelloPolicy's same-origin credential guard) and reliable ICE host
    # munging (esp32 mode, driven by the selected local ICE host). If neither
    # the owner origin nor an explicit host selects a local interface, fall back
    # to ws rather than advertise a broken policy.
    from vauxr.realtime.host import effective_host

    ice_host = effective_host(rt.host) if rt.enabled else ""
    mode = pipeline_mode(registry.get_config_for(ctx.device_id or ""))
    selected_transport = transport_mode(registry.get_config_for(ctx.device_id or ""))
    webrtc_ok = (
        selected_transport == "webrtc"
        and rt.enabled
        and "webrtc" in caps_list
        and bool(ice_host)
    )
    if selected_transport == "webrtc" and rt.enabled and "webrtc" in caps_list and not ice_host:
        log.warning(
            "realtime: %s is webrtc-capable but no local ICE host was found — falling back to ws",
            msg.get("device_id"),
        )

    device_key = ctx.device_id or ""

    # Register on hello so an idle device is visible/commandable (OTA, reboot)
    # without waiting for the first voice turn.
    if device_key:
        ctx.device_id = device_key
        entry = registry.register(device_key, ws=ws, principal=ctx.principal)
        ctx.hello_received = True
        entry.report_volume(msg.get("volume"))
        entry.binding.capabilities = frozenset(caps_list)
        raw_actions = msg.get("actions") if "actions" in msg else msg.get("client_actions")
        registry.set_client_actions(device_key, raw_actions)
        platform = msg.get("platform") if isinstance(msg.get("platform"), str) else None
        fw_version = msg.get("fw_version") if isinstance(msg.get("fw_version"), str) else None
        registry.set_hello_info(device_key, platform=platform, fw_version=fw_version)
        rate = registry.apply_output_sample_rate(device_key, msg, platform=platform)
        if rate is not None:
            ctx.output_sample_rate = rate

    realtime_policy: dict[str, Any] = {"enabled": False, "transport": "ws"}
    if webrtc_ok and not conflict and not store.chat_only(device_key):
        # offer_url must be same-origin with the device's trusted signaling
        # origin (owner_auth.configured_origin) so firmware's credential guard
        # accepts it — REALTIME_HOST is for ICE candidate host munging only and
        # must never appear in this URL.
        from vauxr.auth.owner import configured_origin
        offer_url = configured_origin() + rt.offer_path
        realtime_policy = {
            "enabled": True,
            "transport": "webrtc",
            "offer_url": offer_url,
            "stun": rt.stun_url,
            "startup": "ws_pcm_v1",
            "voice_source": "live_voice_settings" if mode == "live" else "speech_settings",
            **realtime_policy_extras(device_key),
        }

    log.info(
        "hello from %s (platform=%s caps=%s) -> realtime=%s",
        msg.get("device_id"),
        msg.get("platform"),
        caps_list,
        realtime_policy.get("transport"),
    )
    chat_only = store.chat_only(device_key)
    await send_json(ws, {"type": "hello", "pipeline_mode": None if chat_only else legacy_mode(mode),
                         "chat_only": chat_only, "voice_enabled": not chat_only, "realtime": realtime_policy})
    if conflict:
        await send_json(ws, {"type": "error", "code": "VOICE_CONFLICT", "message": conflict})


async def _device_button(state: AppState, ctx: ConnectionCtx, msg: dict[str, Any]) -> None:
    # Only the device_id bound by an authenticated hello / voice.start /
    # realtime.start. Never trust msg.device_id — an unauthenticated socket
    # must not fire another device's webhook, mute, reboot, or prompt.
    device_id = ctx.device_id
    if not isinstance(device_id, str) or not device_id:
        log.warning("device.button ignored (no authenticated hello)")
        return
    button = msg.get("button") if isinstance(msg.get("button"), str) else "action"
    gesture = msg.get("gesture") if isinstance(msg.get("gesture"), str) else ""
    from vauxr.buttons import handle_device_button

    asyncio.create_task(
        handle_device_button(
            device_id=device_id,
            button=button,
            gesture=gesture,
            openclaw_client=state.openclaw_client,
            agent_server=state.agent_server,
        )
    )


_TEXT_REQUEST_ID_RE = re.compile(r"[a-f0-9]{32}")


async def _text_input(
    state: AppState, ws: web.WebSocketResponse, ctx: ConnectionCtx, msg: dict[str, Any]
) -> None:
    principal = ctx.principal
    if principal is None or not ctx.device_id:
        await send_json(ws, {"type": "error", "code": "UNAUTHORIZED", "message": "Access denied"})
        return
    request_id = msg.get("request_id")
    if not isinstance(request_id, str) or not _TEXT_REQUEST_ID_RE.fullmatch(request_id):
        await send_json(
            ws,
            {"type": "error", "code": "INVALID_MESSAGE", "message": "Invalid request_id"},
        )
        return
    raw_text = msg.get("text")
    if not isinstance(raw_text, str):
        await send_json(
            ws,
            {
                "type": "error",
                "request_id": request_id,
                "code": "INVALID_MESSAGE",
                "message": "Text must be a string",
            },
        )
        return
    text = raw_text.strip()
    if not 1 <= len(text) <= 2000:
        await send_json(
            ws,
            {
                "type": "error",
                "request_id": request_id,
                "code": "INVALID_MESSAGE",
                "message": "Text must be 1 to 2000 characters",
            },
        )
        return

    async def _run() -> None:
        from vauxr.chat import ChatError, run_chat

        try:
            reply = await run_chat(
                principal, request_id, text, state.agent_server, state.openclaw_client
            )
        except ChatError as error:
            await send_json(
                ws,
                {
                    "type": "error",
                    "request_id": request_id,
                    "code": "CHAT_ERROR",
                    "message": str(error),
                },
            )
            return
        except asyncio.CancelledError:
            return
        await send_json(ws, {"type": "chat.reply", "request_id": request_id, "text": reply})

    task = asyncio.create_task(_run())
    ctx.chat_tasks.add(task)
    task.add_done_callback(ctx.chat_tasks.discard)


async def _voice_start(
    state: AppState, ws: web.WebSocketResponse, ctx: ConnectionCtx, msg: dict[str, Any]
) -> None:
    device_id = ctx.device_id
    from vauxr.chat import is_active
    if is_active(device_id):
        await send_json(ws, {"type": "error", "code": "VOICE_CONFLICT",
                             "message": "A text request is active; wait for its result before starting voice"})
        return
    from vauxr.speech.store import get_store as voice_store
    store = voice_store()
    if store.managed(device_id):
        conflict = store.runtime_conflict(device_id, "pipeline")
        if not conflict and store.voice_settings(device_id)["mode"] != "pipeline":
            conflict = "Live requires WebRTC; start Live or choose a Pipeline override."
        if conflict:
            await send_json(ws, {"type": "error", "code": "VOICE_CONFLICT", "message": conflict})
            return
    existing = registry.get(device_id) if device_id else None
    keep_in_flight = (
        existing is not None
        and existing.ws is ws
        and existing.binding.principal == ctx.principal
        and existing.abort_event is not None
        and not existing.abort_event.is_set()
        and is_awaiting_agent_response(device_id, state.agent_server)
    )
    if not keep_in_flight and ctx.device_id:
        registry.abort_active_turn(ctx.device_id)

    ctx.device_id = device_id
    ctx.turn_id += 1
    ctx.audio_chunks = []
    try:
        ctx.speech_selection = resolve(device_id)
    except (KeyError, ValueError):
        await send_json(ws, {"type": "error", "code": "SPEECH_UNAVAILABLE",
                             "message": "Selected speech provider is not configured"})
        if not keep_in_flight:
            ctx.state = ConnectionState.IDLE
        return
    ctx.state = ConnectionState.LISTENING
    if not keep_in_flight:
        registry.register(device_id, ws=ws, name=msg.get("name"), principal=ctx.principal)
    rate = registry.apply_output_sample_rate(device_id, msg)
    if rate is not None:
        ctx.output_sample_rate = rate

    if not keep_in_flight:
        registry.set_state(device_id, "listening")
    await send_json(ws, {"type": "ready"})


@dataclass
class _VoiceTurnOutput:
    """Fence delayed pipeline output at the socket boundary after cancellation.

    Provider callbacks can finish after abort, including scheduled audio.start
    and error sends. They must never address the replacement turn's browser.
    """

    ws: web.WebSocketResponse
    abort: asyncio.Event
    device_id: str
    browser_chat: bool = False
    completed: bool = False
    failed: bool = False
    follow_up: bool = False
    turn_current: Callable[[], bool] | None = None

    async def turn_completed(self, reply: str) -> None:
        self.completed = True
        # Keep the reply on the same cancellation fence as the turn’s audio.
        if self.browser_chat and reply.strip():
            try:
                await self.send_str(encode_text_message({"type": "transcript.reply", "text": reply}))
            except ConnectionResetError:
                pass

    @property
    def closed(self) -> bool:
        entry = registry.get(self.device_id)
        return (self.abort.is_set() or self.ws.closed or entry is None
                or entry.ws is not self.ws or entry.abort_event is not self.abort)

    async def send_str(self, data: str) -> None:
        message = parse_text_message(data)
        if message and message.get("type") == "error":
            self.failed = True
        if message and message.get("type") == "audio.end":
            self.follow_up = message.get("follow_up") is True
        if not self.closed:
            await self.ws.send_str(data)

    async def send_bytes(self, data: bytes) -> None:
        if not self.closed:
            await self.ws.send_bytes(data)


async def _voice_end(state: AppState, ws: web.WebSocketResponse, ctx: ConnectionCtx) -> None:
    if ctx.state != ConnectionState.LISTENING or ctx.device_id is None:
        await send_json(
            ws,
            {"type": "error", "code": "INVALID_STATE", "message": "Not in listening state"},
        )
        return

    device_id = ctx.device_id
    selection = ctx.speech_selection
    chunks = ctx.audio_chunks
    total = sum(len(c) for c in chunks)
    log.info("voice.end from %s: %d chunks, %d bytes", device_id, len(chunks), total)
    ctx.audio_chunks = []
    ctx.state = ConnectionState.PROCESSING

    entry = registry.get(device_id)
    defer_claim = (
        entry is not None
        and entry.ws is ws
        and entry.abort_event is not None
        and not entry.abort_event.is_set()
        and is_awaiting_agent_response(device_id, state.agent_server)
    )
    abort = asyncio.Event()
    if not defer_claim:
        registry.note_user_prompt(device_id)
        registry.set_state(device_id, "processing")
        if entry is not None:
            entry.abort_event = abort

    def claim_turn(_text: str) -> None:
        live = registry.get(device_id)
        if live is None or live.ws is not ws:
            abort.set()
            return
        if live.abort_event is not None and live.abort_event is not abort:
            live.abort_event.set()
        live.abort_event = abort
        registry.note_user_prompt(device_id)
        registry.set_state(device_id, "processing")

    turn_id = ctx.turn_id

    async def _run() -> None:
        browser_chat = get_store().lifecycle.get("bindings", {}).get(device_id, {}).get("kind") == "browser"
        output = _VoiceTurnOutput(
            ws, abort, device_id, browser_chat=browser_chat,
            turn_current=lambda: ctx.turn_id == turn_id,
        )
        from vauxr.telemetry import begin, finish

        marker = begin()
        try:
            kwargs: dict[str, Any] = {"selection": selection}
            if defer_claim:
                kwargs["on_transcript"] = claim_turn
            await run_voice_turn(
                device_id,
                chunks,
                output,
                state.openclaw_client,
                state.agent_server,
                abort,
                ctx.output_sample_rate,
                **kwargs,
            )
        except Exception:  # noqa: BLE001
            log.error("Pipeline error")
            if not abort.is_set():
                await send_json(
                    ws, {"type": "error", "code": "PIPELINE_ERROR", "message": "Pipeline error"}
                )
        finally:
            backend = selection.tts if selection else None
            finish(marker, 'pipeline',
                   'cancelled' if abort.is_set() or asyncio.current_task().cancelling() else
                   'success' if output.completed else 'failure',
                    provider=backend.adapter if backend else 'custom', model=backend.model if backend else 'custom',
                    endpoint='https://api.openai.com' if backend and backend.host == 'api.openai.com'
                    and backend.port == 443 else '')
            # Only the turn that still owns this connection may clear it.
            # An aborted turn can finish after a replacement has started.
            # Passive follow-up waiting is not active user speech; voice.start
            # transitions the device back to "listening" when speech begins.
            e = registry.get(device_id)
            if e is entry and e is not None and e.abort_event is abort:
                ctx.state = ConnectionState.IDLE
                registry.set_state(device_id, "idle")
                e.abort_event = None

    asyncio.create_task(_run())


def _voice_abort(ctx: ConnectionCtx) -> None:
    ctx.turn_id += 1
    if ctx.device_id:
        from vauxr.humans.identifier import get_human_identifier

        get_human_identifier().reset_device(ctx.device_id)
        registry.abort_active_turn(ctx.device_id)
        registry.set_state(ctx.device_id, "idle")
        ctx.state = ConnectionState.IDLE
        ctx.audio_chunks = []


async def _realtime_start(
    state: AppState, ws: web.WebSocketResponse, ctx: ConnectionCtx, msg: dict[str, Any]
) -> None:
    """Arm the selected pipeline; buffer physical WS PCM while WebRTC connects."""
    device_id = ctx.device_id
    # Realtime must actually be reachable server-side before we arm pre-roll: the
    # /device/webrtc/offer endpoint only exists when REALTIME_ENABLED=1. The hello policy
    # also requires a selected local ICE host. Arming without that host
    # would strand the device in "listening" with no WebRTC path — the first
    # utterance gets buffered and never processed until it disconnects.
    from vauxr.chat import is_active
    if is_active(device_id):
        log.info("realtime.start rejected reason=active_text_request")
        await send_json(ws, {"type": "error", "code": "VOICE_CONFLICT",
                             "message": "A text request is active; wait for its result before starting voice"})
        return
    rt = get_config().realtime
    selected_transport = transport_mode(registry.get_config_for(device_id))
    explicit_live = msg.get("mode") == "live"
    # Only a durable browser enrollment can opt out of physical startup and
    # transport policy. Native starts still use their configured pipeline.
    browser_pipeline = (
        canonical_mode(msg.get("mode")) == "pipeline"
        and get_store().lifecycle.get("bindings", {}).get(device_id, {}).get("kind") == "browser"
    )
    if browser_pipeline and "followup_request_id" in msg:
        await send_json(ws, {"type": "error", "code": "REALTIME_UNAVAILABLE",
                             "message": "Browser Pipeline does not accept Live follow-up wakes"})
        return
    from vauxr.speech.store import get_store as voice_store
    store = voice_store()
    if store.managed(device_id):
        conflict = store.no_voice_message() if store.chat_only(device_id) else store.conflict(device_id)
        if not conflict and explicit_live and store.voice_settings(device_id)["mode"] != "live":
            conflict = "Live is not selected. Select an enabled Live override or agent default."
        if conflict:
            log.info("realtime.start rejected reason=voice_policy_conflict")
            await send_json(ws, {"type": "error", "code": "VOICE_CONFLICT", "message": conflict})
            return
    if browser_pipeline and store.voice_settings(device_id)["mode"] != "pipeline":
        await send_json(ws, {"type": "error", "code": "VOICE_CONFLICT",
                             "message": "Select Pipeline mode before starting Pipeline over WebRTC."})
        return
    # The Live flag is client-controlled. Only a durable browser enrollment
    # may use it to override the selected physical-device transport policy.
    browser_live = (
        explicit_live and selected_transport == "websocket"
        and get_store().lifecycle.get("bindings", {}).get(device_id, {}).get("kind") == "browser"
    )
    from vauxr.realtime.host import effective_host

    if not (rt.enabled and effective_host(rt.host)
            and (selected_transport == "webrtc" or browser_live or browser_pipeline)):
        await send_json(
            ws,
            {
                "type": "error",
                "code": "REALTIME_UNAVAILABLE",
                "message": "Realtime transport is not enabled for this device",
            },
        )
        log.warning("realtime.start rejected reason=transport_unavailable enabled=%s host_configured=%s",
                    rt.enabled, bool(rt.host))
        return

    if "followup_request_id" in msg:
        from vauxr.realtime.session import get_manager

        if store.voice_settings(device_id)["mode"] != "live":
            log.info("realtime.start rejected reason=followup_mode_not_realtime")
            return
        if not get_manager().arm_followup(device_id, ws, msg["followup_request_id"], msg.get("startup_id")):
            log.info("realtime.start rejected reason=followup_wake_mismatch")
            return
        ctx.realtime = True
        ctx.startup = None
        ctx.realtime_media = True
        await send_json(ws, {"type": "ready"})
        log.info("realtime.start accepted path=followup_cold")
        return

    ctx.device_id = device_id
    ctx.realtime = True
    registry.register(device_id, ws=ws, name=msg.get("name"), principal=ctx.principal)
    rate = registry.apply_output_sample_rate(device_id, msg)
    if rate is not None:
        ctx.output_sample_rate = rate

    from vauxr.realtime.session import get_manager

    manager = get_manager()
    if (ctx.startup is not None and not ctx.startup.closed
            and type(msg.get("startup_id")) is int and msg["startup_id"] == ctx.startup.id):
        await send_json(ws, {"type": "ready"})
        log.info("realtime.start accepted path=cold_retry")
        return
    if not browser_pipeline and manager.has_live_session(device_id) and "startup_id" not in msg:
        ctx.realtime_media = True
        # Warm re-wake: peer + Pipecat session stay alive; Silero end-points the
        # turn on the WebRTC track — no WS pre-roll or device-VAD marker.
        registry.set_state(device_id, "listening")
        await send_json(ws, {"type": "ready"})
        log.info("realtime.start accepted path=warm")
        return

    persisted_live = pipeline_mode(registry.get_config_for(device_id)) == "live"
    if explicit_live or (persisted_live and not browser_pipeline):
        from vauxr.speech.store import get_store as speech_store
        live_selected = speech_store().voice_settings(device_id)["mode"] == "live"
        if not live_selected or not EnvVars.OPENAI_API_KEY.read():
            log.info("realtime.start rejected reason=live_provider_unavailable")
            ctx.realtime = False
            await send_json(ws, {"type": "error", "code": "REALTIME_UNAVAILABLE",
                                "message": "Select Live in speech settings and configure the server OpenAI key"})
            return
    ctx.startup = None  # Retire old failure callbacks before teardown yields.
    await manager.stop(device_id)
    entry = registry.get(device_id)
    if not current(ctx.principal) or entry is None or entry.ws is not ws:
        log.info("realtime.start rejected reason=device_ownership_lost")
        await ws.close()
        return
    ctx.realtime = True
    if explicit_live:
        manager._live_devices.add(device_id)
        ctx.realtime_media = True
        registry.set_state(device_id, "listening")
        await send_json(ws, {"type": "realtime.armed"})
        log.info("realtime.start accepted path=explicit_live")
        return

    ctx.realtime_media = False
    startup_id = msg.get("startup_id")
    if type(startup_id) is not int or not 0 < startup_id <= 0xffffffff:
        log.info("realtime.start rejected reason=invalid_startup_id")
        await _realtime_stop(ctx)
        await send_json(ws, {"type": "error", "code": "REALTIME_STARTUP_REQUIRED",
                             "message": ("Browser Pipeline requires a startup ID" if browser_pipeline
                                         else "Device requires the streaming startup protocol")})
        return
    if browser_pipeline:
        # Browser microphone audio lives entirely on RTP. The ID binds SDP to
        # this wake; unlike a physical device it does not open a WS PCM buffer.
        manager.arm_browser_pipeline(device_id, ws, startup_id)
        ctx.realtime_media = True
        registry.set_state(device_id, "listening")
        await send_json(ws, {"type": "realtime.armed", "startup_id": startup_id})
        return
    from vauxr.realtime.startup import StartupAudio

    async def failed(code: str) -> None:
        if ctx.startup is not startup or manager._startups.get(device_id) is not startup:
            return
        entry = registry.get(device_id)
        if entry is None or entry.ws is not ws:
            return
        await send_json(ws, {"type": "error", "code": code, "message": "Realtime startup failed"})
        # Capture identity before sending/closing: old cleanup cannot stop a retry.
        if ctx.startup is startup and manager._startups.get(device_id) is startup:
            await _realtime_stop(ctx)

    startup = StartupAudio(startup_id, failed, input_rate=24000 if persisted_live else 16000)
    ctx.startup = startup
    manager.begin_startup(device_id, startup, live=persisted_live)
    ctx.audio_chunks = []
    ctx.state = ConnectionState.LISTENING
    registry.set_state(device_id, "listening")
    await send_json(ws, {"type": "ready"})
    log.info("realtime.start accepted path=cold")


def _realtime_pause(ctx: ConnectionCtx) -> None:
    """Device entered warm-quiet — ignore inbound mic until the next wake."""
    if not ctx.device_id:
        return
    from vauxr.humans.identifier import cleared_control_event, get_human_identifier
    from vauxr.realtime.session import get_manager

    had_human = get_human_identifier().reset_device(ctx.device_id)

    get_manager().set_mic_paused(ctx.device_id, True)
    entry = registry.get(ctx.device_id)
    if had_human and entry is not None and entry.ws is not None and not getattr(entry.ws, "closed", True):
        try:
            asyncio.create_task(send_json(entry.ws, cleared_control_event()))
        except RuntimeError:
            pass
    if entry is not None and entry.state == "listening":
        registry.set_state(ctx.device_id, "idle")
    log.info("realtime.pause from %s", ctx.device_id)


def _realtime_resume(ctx: ConnectionCtx) -> None:
    """Wake word on a warm peer — accept inbound mic again."""
    if not ctx.device_id:
        return
    from vauxr.realtime.session import get_manager

    entry = registry.get(ctx.device_id)
    if entry is not None and entry.state == "speaking":
        registry.abort_active_turn(ctx.device_id)
    get_manager().set_mic_paused(ctx.device_id, False)
    if entry is not None and entry.state != "processing":
        registry.set_state(ctx.device_id, "listening")
    log.info("realtime.resume from %s", ctx.device_id)


_REALTIME_STOP_REASONS = frozenset({
    "start_send_failed", "capture_alloc_failed", "ready_timeout", "ready_audio_end",
    "capture_failed", "webrtc_not_inited", "loop_alloc_failed", "http_alloc_failed",
    "peer_open_failed", "peer_new_conn_failed", "peer_connect_failed", "peer_connect_timeout",
    "media_start_failed", "media_ready_send_failed", "warm_taper_expired", "peer_dropped",
    "normal_stop", "already_open",
})


async def _realtime_stop(ctx: ConnectionCtx, *, message: dict[str, Any] | None = None) -> None:
    if not ctx.device_id:
        return
    # Only the authenticated WS dispatcher passes a device message; internal
    # cleanup and legacy frames without a reason keep their existing behavior.
    if message is not None and "reason" in message:
        reason = message["reason"]
        code = reason if isinstance(reason, str) and reason in _REALTIME_STOP_REASONS else "unknown"
        log.info("realtime.stop reason=%s", code)
    from vauxr.realtime.session import get_manager

    _voice_abort(ctx)
    ctx.realtime = False
    ctx.realtime_media = False
    ctx.startup = None
    await get_manager().stop(ctx.device_id)


def handle_binary(ctx: ConnectionCtx, data: bytes) -> None:
    if (not current(ctx.principal)
            or not allowed(ctx.principal, Operation.DEVICE_AUDIO, resource=ctx.device_id)):
        audit_denial(ctx.principal is not None)
        return
    if len(data) < 3:
        return
    msg_type = data[0]
    if msg_type != 0x01:
        return
    payload = bytes(data[3:])
    if ctx.realtime and ctx.startup is not None:
        ctx.startup.append_ws(int.from_bytes(data[1:3], "big"), payload)
    elif ctx.state == ConnectionState.LISTENING and not ctx.realtime:
        ctx.audio_chunks.append(payload)


@transport_boundary
async def device_ws_handler(request: web.Request) -> web.WebSocketResponse:
    state: AppState = request.app[APP_STATE]
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    ctx = ConnectionCtx()
    log.info("device connected from %s", request.remote)
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await handle_text(state, ws, ctx, msg.data)
            elif msg.type == WSMsgType.BINARY:
                live = registry.get(ctx.device_id) if ctx.device_id else None
                if live is None or live.ws is not ws or not current(ctx.principal):
                    reason = (
                        "missing token"
                        if ctx.principal is None
                        else ("revoked" if not current(ctx.principal) else "wrong role/scope")
                    )
                    log.warning("device ws binary auth rejected: %s", reason)
                    audit_denial(ctx.principal is not None)
                    await ws.close()
                    break
                handle_binary(ctx, msg.data)
            elif msg.type == WSMsgType.ERROR:
                log.warning("ws error: %s", ws.exception())
    finally:
        if ctx.chat_tasks:
            tasks = list(ctx.chat_tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        auth_connections.release(ctx.authority)
        log.info("device disconnected: %s", ctx.device_id or "unknown")
        if ctx.device_id:
            live = registry.get(ctx.device_id)
            # Skip if a newer hello already owns this device_id (OTA reboot).
            if live is None or live.ws is ws:
                from vauxr.humans.identifier import get_human_identifier

                get_human_identifier().reset_device(ctx.device_id)
                registry.abort_active_turn(ctx.device_id)
                if ctx.realtime:
                    from vauxr.realtime.session import get_manager

                    await get_manager().stop(ctx.device_id)
                registry.unregister(ctx.device_id, ws)
                from vauxr import announcements

                announcements.disconnect_device(ctx.device_id, ws)
    return ws


@transport_boundary
async def agent_ws_handler(request: web.Request) -> web.WebSocketResponse:
    from vauxr.web.owner import ORIGIN, secure_request_failure

    origin = request.app[ORIGIN]
    if request.query_string:
        log.warning("agent ws rejected (403): unexpected query string")
        raise web.HTTPForbidden()
    origins = request.headers.getall("Origin", [])
    if len(origins) > 1:
        log.warning("agent ws rejected (403): multiple Origin headers (expected owner.origin=%r)", origin)
        raise web.HTTPForbidden()
    req_origin = request.headers.get("Origin", origin)
    if req_origin != origin:
        log.warning("agent ws rejected (403): Origin mismatch (Origin=%r, expected owner.origin=%r)",
                    req_origin, origin)
        raise web.HTTPForbidden()
    if origin.startswith("https://"):
        failure = secure_request_failure(request)
        if failure is not None:
            log.warning("agent ws rejected (403): %s", failure)
            raise web.HTTPForbidden()
    state: AppState = request.app[APP_STATE]
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await state.agent_server.handle_connection(ws)
    return ws


def make_app() -> web.Application:
    from pathlib import Path

    from vauxr.plugins.host import PluginHost
    from vauxr.plugins.http import PLUGIN_HOST

    app = web.Application(middlewares=[owner_middleware, cors_middleware, policy_middleware])
    cfg = get_config()
    plugin_host = PluginHost(
        data_dir=Path(cfg.data_dir),
        usage_checker=_plugin_usage_checker,
    )
    app[PLUGIN_HOST] = plugin_host
    app[APP_STATE] = AppState(plugin_host=plugin_host)
    app.router.add_get(cfg.agent.ws_path, agent_ws_handler)
    app.router.add_get("/device", device_ws_handler)
    # Keep the old endpoint available while devices migrate.
    app.router.add_get("/ws", device_ws_handler)
    attach_http_routes(app)
    if cfg.realtime.enabled:
        # Realtime WebRTC (Pipecat) runs in-process so it can reuse agent
        # routing, the device registry, and the WS control channel. Imported
        # lazily so the pipecat/aiortc dependency is only required when enabled.
        from vauxr.realtime.app import attach_realtime_routes

        attach_realtime_routes(app, app[APP_STATE].agent_server)
    # Catch-all static fallback (serves the web-client at /). Must be last so
    # /ws, agent WS, and /api/* are matched first.
    app.router.add_get("/{tail:.*}", serve_static)
    return app


def _plugin_usage_checker(plugin_id: str, instance_id: str | None) -> list[dict[str, str]]:
    """Inspect live in-flight device turns for active references to a plugin."""
    active_devices = [d for d in registry.get_all() if d.state in ("LISTENING", "PROCESSING")]
    if not active_devices:
        return []
    from vauxr.plugins.host import get_default_host

    host = get_default_host()
    owned = host.owned_adapter_names(plugin_id)
    target_ids = set(owned)
    if instance_id:
        target_ids.add(instance_id)
    conflicts: list[dict[str, str]] = []
    try:
        store = get_speech_store()
    except Exception:  # noqa: BLE001
        store = None
    for device in active_devices:
            in_use = False
            try:
                selection = resolve(device.id)
                if (
                    selection.stt.id in target_ids
                    or selection.stt.adapter in owned
                    or selection.tts.id in target_ids
                    or selection.tts.adapter in owned
                ):
                    in_use = True
            except (KeyError, ValueError):
                pass
            if not in_use and store is not None:
                voice = store.voice_settings(device.id)
                rt_id = voice.get("realtime_backend") or ""
                rt_backend = store.backends.get(rt_id) if rt_id else None
                if rt_id in target_ids or (rt_backend is not None and rt_backend.adapter in owned):
                    in_use = True
            if in_use:
                conflicts.append({"kind": "active_turn", "device_id": device.id})
                continue
            assigned = agent_registry.get_for_device(device.id)
            if assigned is not None and (assigned.id in target_ids or assigned.type in target_ids):
                conflicts.append({"kind": "active_turn", "device_id": device.id})
    return conflicts


async def _startup(app: web.Application) -> None:
    state: AppState = app[APP_STATE]
    cfg = get_config()
    from pathlib import Path

    from vauxr.config import initialize_config
    from vauxr.plugins.host import PluginHost
    from vauxr.plugins.http import PLUGIN_HOST
    from vauxr.provisioning.pairing_audio import load_prompts

    initialize_config()
    load_prompts()
    get_store().load()
    get_speech_store()  # Validate the speech registry before accepting turns.
    # Load agent registry.
    agent_registry.load()
    agent_registry.ensure_support()
    agent_registry.validate_authority()
    registry.load_configs(strict=True)

    from vauxr.config_files import remove_obsolete_files

    remove_obsolete_files(Path(cfg.data_dir))
    log.info("agent registry loaded")
    import vauxr.web.webhooks as webhooks

    webhooks.load()
    log.info("webhooks loaded")

    from vauxr.plugins.host import set_active_host

    plugin_host = app[PLUGIN_HOST]
    await plugin_host.start()
    set_active_host(plugin_host)
    state.plugin_host = plugin_host
    log.info("plugin host started (%d plugins)", len(plugin_host.plugins))

    # A configured Direct agent can be assigned independently of the fallback,
    # including after startup. Own its client for the whole application lifetime.
    if cfg.openclaw.url:
        client = OpenClawClient()
        try:
            await client.connect()
            state.openclaw_client = client
            log.info("OpenClaw connected (openclaw-direct available)")
        except Exception:  # noqa: BLE001
            log.error("Failed to connect to configured OpenClaw endpoint")
            log.error("Server will start but openclaw-direct will fail until OpenClaw reconnects")
            state.openclaw_client = client

    for connector in plugin_host.connector_registry.values():
        bind_fn = getattr(connector, "set_runtime_transports", None)
        if callable(bind_fn):
            bind_fn(agent_server=state.agent_server, direct_client=state.openclaw_client)


async def _cleanup(app: web.Application) -> None:
    from vauxr import announcements

    state: AppState = app[APP_STATE]
    if state.plugin_host is not None:
        from vauxr.plugins.host import get_active_host, set_active_host

        await state.plugin_host.stop()
        if get_active_host() is state.plugin_host:
            set_active_host(None)
    await state.agent_server.close()
    await announcements.shutdown()
    if state.openclaw_client is not None:
        await state.openclaw_client.close()


def main() -> None:
    try:
        import uvloop

        uvloop.install()
    except ImportError:  # pragma: no cover - uvloop not available on win32
        pass

    cfg = get_config()
    logging.basicConfig(
        level=cfg.log_level.upper(),
        format="%(asctime)s %(levelname)s:%(name)s:%(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    log.info("Starting Vauxr WS+HTTP server on ws=%d http=%d", cfg.ws.port, cfg.http.port)

    app = make_app()
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    try:
        asyncio.run(run_server(app))
    except asyncio.CancelledError:
        pass  # SIGINT/SIGTERM cancel startup as well as the running service.


async def run_server(app: web.Application) -> None:
    """Prepare TLS before accepting traffic and reap workers on every exit path."""
    from vauxr.tls import TLSService

    cfg = get_config()
    tls = TLSService(cfg.tls) if cfg.tls.enabled else None
    runner = web.AppRunner(app, access_log=None)
    task = asyncio.current_task()
    assert task is not None
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    for sig in signals:
        loop.add_signal_handler(sig, task.cancel)
    try:
        if tls:
            await tls.prepare()
        await runner.setup()
        # Preserve the existing HTTP and device listeners on the same app.
        await web.TCPSite(runner, host="0.0.0.0", port=cfg.ws.port, reuse_address=True).start()
        await web.TCPSite(runner, host="0.0.0.0", port=cfg.http.port, reuse_address=True).start()
        if tls:
            await web.TCPSite(runner, host="0.0.0.0", port=cfg.tls.port,
                              ssl_context=tls.context.listener, reuse_address=True).start()
            tls.start()
            log.info("HTTPS/WSS listening on port %d", cfg.tls.port)
        log.info("listening on ws=%d, http=%d", cfg.ws.port, cfg.http.port)
        await asyncio.Event().wait()
    finally:
        try:
            if tls:
                await tls.close()
        finally:
            try:
                await runner.cleanup()
            finally:
                for sig in signals:
                    loop.remove_signal_handler(sig)


if __name__ == "__main__":
    main()
