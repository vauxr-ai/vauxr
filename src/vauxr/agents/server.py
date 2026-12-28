"""Agent-plugin WS endpoint (`/agent`).

Port of `src/agent-server.ts`. Each plugin connection authenticates with
a agent token, then exchanges `agent.transcript` / `agent.response.*`
messages with the active device pipeline.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from aiohttp import WSMsgType, web

import vauxr.agents.registry as agent_registry
import vauxr.announcements as announcements
import vauxr.auth.connections as auth_connections
import vauxr.devices.registry as device_registry
from vauxr.agents.announce_handler import AnnounceHandler
from vauxr.auth.policy import Operation, Principal, allowed, audit_denial
from vauxr.auth.service import authenticate, current, diagnose_token
from vauxr.config import get_config
from vauxr.devices.config import load_device_display_name
from vauxr.plugins.sdk import HumanContext

log = logging.getLogger("vauxr.agent_server")

_AUTH_TIMEOUT_S = 10.0
_FALLBACK_TTL_S = 120.0
_FALLBACK_MAX_BUFFERS = 64
_FALLBACK_MAX_CHARS = 4096


class DeviceResponseListener(TypedDict):
    on_delta: Callable[[str, str], None]
    on_end: Callable[[str], None]
    on_error: Callable[[str, str], None]


class _Connection:
    __slots__ = ("agent", "authenticated", "authority", "principal", "ws")

    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws: web.WebSocketResponse = ws
        self.agent: agent_registry.Agent | None = None
        self.authenticated = False
        self.principal: Principal | None = None
        self.authority: auth_connections.Connection | None = None


@dataclass
class _ResponseOrigin:
    connection: _Connection
    device_id: str
    run_id: str | None = None
    finished: bool = False
    admission: object | None = None
    consultation: bool = False
    consult_listener: DeviceResponseListener | None = None
    consult_current: Callable[[], bool] | None = None


@dataclass
class _FallbackBuffer:
    connection: _Connection
    device_id: str
    run_id: str
    chunks: list[str] = field(default_factory=list)
    length: int = 0
    timer: asyncio.TimerHandle | None = None


async def _send_json(ws: web.WebSocketResponse, obj: dict[str, Any]) -> None:
    if ws.closed:
        return
    try:
        await ws.send_str(json.dumps(obj, separators=(",", ":")))
    except (ConnectionResetError, RuntimeError):
        pass


class AgentServer:
    def __init__(self) -> None:
        self._announce_handler = AnnounceHandler()
        self._realtime_requests: dict[str, tuple[_Connection, str, asyncio.Future, Callable[[], bool]]] = {}
        self._delegated_followups: dict[tuple[str, str], tuple[_Connection, Callable[[], bool]]] = {}
        self._connections: dict[str, _Connection] = {}
        # Bounded admission history survives listener removal / local cancellation.
        # Pipeline run IDs are assigned by the peer; bind the first response to
        # an admitted transcript, then require its exact run ID for later frames.
        self._response_origins: deque[_ResponseOrigin] = deque(maxlen=256)
        self._realtime_origins: deque[tuple[str, _Connection, str]] = deque(maxlen=256)
        self._response_listeners: dict[str, DeviceResponseListener] = {}
        self._local_tasks: dict[str, asyncio.Task] = {}
        self._bound_response_admissions: dict[str, object] = {}
        self._response_agents: dict[str, str] = {}
        self._media_turns: dict[asyncio.Event, str] = {}
        self._media_authorities: dict[asyncio.Event, auth_connections.Connection] = {}
        self._fallback_buffers: dict[tuple[str, str], _FallbackBuffer] = {}
        self._fallback_tasks: set[asyncio.Task[None]] = set()

    async def realtime_request(
        self, agent_id: str, device_id: str, session: str, operation: str,
        payload: dict[str, Any] | None = None, *, timeout: float = 30,
        route_current: Callable[[], bool] | None = None,
        human: HumanContext | None = None,
    ) -> dict[str, Any]:
        conn = self._connections.get(agent_id)

        def route_valid() -> bool:
            if route_current is not None:
                return route_current()
            selected = agent_registry.get_for_device(device_id)
            return selected is not None and selected.id == agent_id

        if conn is None or conn.ws.closed or not current(conn.principal) or not route_valid():
            raise RuntimeError("Selected Agent is not connected; connect and activate the OpenClaw integration")
        if route_current is not None and operation == "consult":
            key = (agent_id, device_id)
            self._delegated_followups.pop(key, None)
            self._delegated_followups[key] = (conn, route_valid)
            if len(self._delegated_followups) > 256:
                del self._delegated_followups[next(iter(self._delegated_followups))]
        request_id = secrets.token_hex(16)
        future = asyncio.get_running_loop().create_future()
        self._realtime_requests[request_id] = (conn, device_id, future, route_valid)
        self._realtime_origins.append((request_id, conn, device_id))
        try:
            from vauxr.humans import store as human_store
            from vauxr.humans.identifier import get_human_identifier

            frame = {"type": "agent.realtime.request", "requestId": request_id,
                     "deviceId": device_id, "session": session, "operation": operation,
                     "payload": payload or {}}
            human_ctx = get_human_identifier().get_state(device_id).agent_payload()
            if human is not None:
                frame["human"] = human.human
                frame["active_humans"] = list(human.active_humans)
            elif (
                human_store.has_enrolled_humans()
                or human_ctx["human"] != "unknown"
                or bool(human_ctx["active_humans"])
            ):
                frame["human"] = human_ctx["human"]
                frame["active_humans"] = human_ctx["active_humans"]
            # Match Pipeline: reread committed display metadata on every request,
            # never derive identity or titles from hello labels or caller payloads.
            name = load_device_display_name(get_config().data_dir, device_id)
            if name is not None:
                frame["deviceDisplayName"] = name
            await _send_json(conn.ws, frame)
            return await asyncio.wait_for(future, timeout)
        finally:
            # Cancelling the waiting media session never sends backend cancellation.
            self._realtime_requests.pop(request_id, None)

    # --- Pipeline-facing API ---

    def get_active_agent(self, device_id: str = "") -> agent_registry.Agent | None:
        return agent_registry.get_for_device(device_id) if device_id else agent_registry.get_active()

    def is_active_connected(self) -> bool:
        active = agent_registry.get_active()
        if active is None:
            return False
        from vauxr.plugins.host import get_default_host

        resolved = get_default_host().resolve_agent_plugin(active.type)
        if resolved is not None:
            cap_kind, _plugin_id, adapter = resolved
            if cap_kind == "agent":
                return True
            uses_ws = getattr(adapter, "uses_inbound_ws", None)
            if callable(uses_ws) and not uses_ws(active):
                return True
        conn = self._connections.get(active.id)
        return conn is not None and not conn.ws.closed and current(conn.principal)

    def send_transcript(
        self,
        device_id: str,
        text: str,
        *,
        listener: DeviceResponseListener | None = None,
        human: dict[str, object] | str | None = None,
        active_humans: list[dict[str, object]] | None = None,
    ) -> bool:
        active = agent_registry.get_for_device(device_id)
        if active is None:
            log.warning("No active agent — dropping transcript")
            return False
        from contextlib import aclosing

        from vauxr.plugins.host import get_default_host
        from vauxr.plugins.sdk import HumanContext, TurnContext

        host = get_default_host()
        resolved = host.resolve_agent_plugin(active.type)
        if resolved is not None:
            cap_kind, plugin_id, adapter = resolved
            if cap_kind == "agent":
                target = listener or self._response_listeners.get(device_id)
                if target is None:
                    return False

                previous = self._local_tasks.get(device_id)
                if previous is not None and not previous.done() and not previous.cancelling():
                    return False

                resolved_human, resolved_active = self._resolve_human_context(
                    device_id, human=human, active_humans=active_humans,
                )
                turn_human = (
                    HumanContext(
                        human=resolved_human,  # type: ignore[arg-type]
                        active_humans=tuple(resolved_active),
                    )
                    if resolved_human is not None
                    else None
                )
                device_display_name = load_device_display_name(get_config().data_dir, device_id)

                async def respond() -> None:
                    if previous is not None and not previous.done():
                        await asyncio.gather(previous, return_exceptions=True)
                    try:
                        def is_current() -> bool:
                            selected = agent_registry.get_for_device(device_id)
                            return (
                                selected is not None
                                and selected.id == active.id
                                and self._response_listeners.get(device_id) is target
                            )

                        turn_ctx = TurnContext(
                            agent_id=active.id,
                            device_id=device_id,
                            session_key=f"vauxr:{device_id}",
                            text=text,
                            human=turn_human,
                            device_display_name=device_display_name,
                            origin="voice",
                            is_current=is_current,
                            capabilities=host.create_turn_capabilities(
                                plugin_id,
                                agent_id=active.id,
                                device_id=device_id,
                            ),
                        )
                        parts: list[str] = []
                        run_id = plugin_id
                        async with aclosing(adapter.answer(turn_ctx)) as deltas:  # type: ignore[union-attr]
                            async for delta in deltas:
                                if delta.run_id:
                                    run_id = delta.run_id
                                if delta.text:
                                    parts.append(delta.text)
                        reply = "".join(parts)
                        selected = agent_registry.get_for_device(device_id)
                        if (
                            selected is not None
                            and selected.id == active.id
                            and self._response_listeners.get(device_id) is target
                        ):
                            target["on_delta"](run_id, reply)
                            target["on_end"](run_id)
                    except Exception:  # noqa: BLE001
                        if self._response_listeners.get(device_id) is target:
                            target["on_error"](plugin_id, "Agent runtime unavailable; check setup")

                task = asyncio.create_task(respond())
                self._local_tasks[device_id] = task

                def finished(completed: asyncio.Task) -> None:
                    if self._local_tasks.get(device_id) is completed:
                        self._local_tasks.pop(device_id, None)

                task.add_done_callback(finished)
                return True

            uses_ws = getattr(adapter, "uses_inbound_ws", None)
            if callable(uses_ws) and not uses_ws(active):
                return False
        conn = self._connections.get(active.id)
        if conn is None or conn.ws.closed or not current(conn.principal):
            log.warning("Active agent %s not connected — dropping transcript", active.name)
            return False

        # The wire has no server-generated request ID. Do not overlap voice
        # and consultation transcripts on the same peer/device response stream.
        if any(o.consultation and not o.finished for o in self._origins_for(conn, device_id)):
            return False
        admission = None
        if listener is not None:
            if self._response_listeners.get(device_id) is not listener:
                return False
            admission = object()  # Keep correlation identity, never a reply closure/history.
            self._bound_response_admissions[device_id] = admission
        self._response_origins.append(_ResponseOrigin(
            conn, device_id, admission=admission))
        self._send_transcript_frame(conn, device_id, text, human=human, active_humans=active_humans)
        return True

    def _origins_for(self, conn: _Connection, device_id: str) -> list[_ResponseOrigin]:
        return [
            origin for origin in self._response_origins
            if origin.connection is conn and origin.device_id == device_id
        ]

    def send_consultation(
        self,
        agent_id: str,
        device_id: str,
        text: str,
        *,
        listener: DeviceResponseListener,
        is_current: Callable[[], bool],
    ) -> Callable[[], None]:
        """Send to an enrolled peer without replacing the selected turn's listener."""
        target = agent_registry.get_by_id(agent_id)
        conn = self._connections.get(agent_id)
        if (
            target is None or not target.integration or conn is None or conn.ws.closed
            or conn.principal is None or conn.principal.subject != agent_id
            or not current(conn.principal) or not allowed(conn.principal, Operation.VOICE_RESPONSE)
            or not is_current()
        ):
            raise ConnectionError("Consultation peer unavailable")
        if any(not o.finished for o in self._origins_for(conn, device_id)):
            raise ConnectionError("Consultation peer already has a pending response for this device")
        origin = _ResponseOrigin(
            conn, device_id, consultation=True, consult_listener=listener, consult_current=is_current,
        )
        self._response_origins.append(origin)
        def can_send() -> bool:
            if self._connections.get(agent_id) is conn and current(conn.principal) and is_current():
                return True
            origin.finished = True
            if origin.consult_listener is not None:
                origin.consult_listener["on_error"]("", "consultation_route_changed")
            return False

        self._send_transcript_frame(conn, device_id, text, can_send=can_send)

        def detach() -> None:
            # Keep correlation for late frames, but release all turn closures.
            origin.consult_listener = None
            origin.consult_current = None

        return detach

    @staticmethod
    def _resolve_human_context(
        device_id: str,
        *,
        human: dict[str, object] | str | None = None,
        active_humans: list[dict[str, object]] | None = None,
    ) -> tuple[dict[str, object] | str | None, list[dict[str, object]]]:
        if human is not None or active_humans is not None:
            return (
                human if human is not None else "unknown",
                active_humans if active_humans is not None else [],
            )
        from vauxr.humans import store as human_store
        from vauxr.humans.identifier import get_human_identifier

        human_ctx = get_human_identifier().get_state(device_id).agent_payload()
        if (
            human_store.has_enrolled_humans()
            or human_ctx["human"] != "unknown"
            or bool(human_ctx["active_humans"])
        ):
            return human_ctx["human"], list(human_ctx["active_humans"])
        return None, []

    def _send_transcript_frame(
        self,
        conn: _Connection,
        device_id: str,
        text: str,
        *,
        human: dict[str, object] | str | None = None,
        active_humans: list[dict[str, object]] | None = None,
        can_send: Callable[[], bool] | None = None,
    ) -> None:
        # device_id comes from the authenticated device turn. Display metadata
        # must never replace it in sessions, response listeners or routing.
        frame: dict[str, Any] = {
            "type": "agent.transcript",
            "deviceId": device_id,
            "sessionKey": f"vauxr:{device_id}",
            "text": text,
        }
        resolved_human, resolved_active = self._resolve_human_context(
            device_id, human=human, active_humans=active_humans,
        )
        if resolved_human is not None:
            frame["human"] = resolved_human
            frame["active_humans"] = resolved_active
        name = load_device_display_name(get_config().data_dir, device_id)
        if name is not None:
            frame["deviceDisplayName"] = name

        async def send() -> None:
            if can_send is None or can_send():
                await _send_json(conn.ws, frame)
                log.info("Sent transcript")

        asyncio.create_task(send())

    def retain_media_turn(
        self, agent_id: str, abort: asyncio.Event,
        close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Keep exact turn authority until all queued media has completed."""
        if abort in self._media_turns:
            raise ValueError("media turn already retained")
        self._media_turns[abort] = agent_id
        conn = self._connections.get(agent_id)
        if conn is not None and conn.principal is not None:
            async def close_revoked() -> None:
                # A completed entry may already be in a teardown snapshot.
                if abort not in self._media_turns:
                    return
                abort.set()
                if close is not None:
                    await close()

            # This authority belongs to the media, not the socket. Socket close,
            # routing fallback and replacement turns must not release it.
            self._media_authorities[abort] = auth_connections.retain(conn.principal, close_revoked)

    def release_media_turn(self, abort: asyncio.Event) -> None:
        self._media_turns.pop(abort, None)
        auth_connections.release(self._media_authorities.pop(abort, None))

    def add_response_listener(self, device_id: str, listener: DeviceResponseListener) -> None:
        self._clear_device_fallbacks(device_id)
        previous = self._local_tasks.get(device_id)
        if previous is not None and not previous.done():
            previous.cancel()
        self._bound_response_admissions.pop(device_id, None)
        self._response_listeners[device_id] = listener
        active = agent_registry.get_for_device(device_id)
        self._response_agents[device_id] = active.id if active else ""

    def remove_response_listener(
        self, device_id: str, listener: DeviceResponseListener | None = None
    ) -> None:
        # When a listener is given, only remove it if it's still the active one.
        # This stops a finishing turn from tearing down a newer turn's listener
        # that overwrote it (overlapping turns / barge-in).
        if listener is not None and self._response_listeners.get(device_id) is not listener:
            return
        self._bound_response_admissions.pop(device_id, None)
        task = self._local_tasks.get(device_id)
        if task is not None and not task.done():
            task.cancel()
        self._response_listeners.pop(device_id, None)
        self._response_agents.pop(device_id, None)

    def get_response_listener(self, device_id: str) -> DeviceResponseListener | None:
        return self._response_listeners.get(device_id)

    def _drop_fallback_buffer(self, key: tuple[str, str]) -> _FallbackBuffer | None:
        buf = self._fallback_buffers.pop(key, None)
        if buf is not None and buf.timer is not None:
            buf.timer.cancel()
            buf.timer = None
        return buf

    def _clear_device_fallbacks(self, device_id: str) -> None:
        for key in [k for k in self._fallback_buffers if k[0] == device_id]:
            self._drop_fallback_buffer(key)

    def _clear_connection_fallbacks(self, conn: _Connection) -> None:
        for key in [k for k, buf in self._fallback_buffers.items() if buf.connection is conn]:
            self._drop_fallback_buffer(key)

    async def _deliver_fallback_announcement(self, device: device_registry.DeviceEntry, text: str) -> None:
        try:
            result = await announcements.submit_announcement(device, text, self)
            log.info(
                "Fallback 0x03 push audio for %s (%d chars): %s",
                device.id,
                len(text),
                result.value,
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            log.error("Fallback 0x03 push audio failed for %s: %s", device.id, err)

    def _handle_fallback_response(
        self,
        conn: _Connection,
        device_id: str,
        run_id: str,
        msg_type: str,
        msg: dict[str, Any],
        origin: _ResponseOrigin | None,
    ) -> bool:
        if origin is None or msg_type not in {
            "agent.response.delta",
            "agent.response.end",
            "agent.response.error",
        }:
            return False
        key = (device_id, run_id)
        device = device_registry.get(device_id)
        connected = device is not None and not device.ws.closed and device.state != "offline"
        if msg_type == "agent.response.error":
            self._drop_fallback_buffer(key)
            return True
        if not connected:
            self._drop_fallback_buffer(key)
            return False
        assert device is not None
        if msg_type == "agent.response.delta":
            text = msg.get("text")
            if not isinstance(text, str):
                return True
            buf = self._fallback_buffers.get(key)
            if buf is None:
                if len(self._fallback_buffers) >= _FALLBACK_MAX_BUFFERS:
                    oldest_key = next(iter(self._fallback_buffers))
                    self._drop_fallback_buffer(oldest_key)
                buf = _FallbackBuffer(connection=conn, device_id=device_id, run_id=run_id)
                self._fallback_buffers[key] = buf
            if buf.timer is not None:
                buf.timer.cancel()
            buf.timer = asyncio.get_running_loop().call_later(
                _FALLBACK_TTL_S, self._drop_fallback_buffer, key
            )
            remaining = _FALLBACK_MAX_CHARS - buf.length
            if remaining > 0 and text:
                chunk = text[:remaining]
                buf.chunks.append(chunk)
                buf.length += len(chunk)
            return True
        # agent.response.end
        buf = self._drop_fallback_buffer(key)
        if buf is None:
            return False
        from vauxr.pipeline import strip_follow_up_tag

        reply = strip_follow_up_tag("".join(buf.chunks))
        if not reply:
            return True
        task = asyncio.create_task(self._deliver_fallback_announcement(device, reply))
        self._fallback_tasks.add(task)
        task.add_done_callback(self._fallback_tasks.discard)
        return True

    def disconnect_device(self, device_id: str, ws: object | None = None) -> None:
        self._clear_device_fallbacks(device_id)
        self._announce_handler.disconnect_device(device_id, ws)

    async def close(self) -> None:
        for key in list(self._fallback_buffers):
            self._drop_fallback_buffer(key)
        tasks = list(self._fallback_tasks)
        self._fallback_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._announce_handler.close()

    # --- WS handler ---

    async def handle_connection(self, ws: web.WebSocketResponse) -> None:
        log.info("new agent connection")
        conn = _Connection(ws)
        auth_done = asyncio.Event()

        async def auth_timeout() -> None:
            try:
                await asyncio.wait_for(auth_done.wait(), timeout=_AUTH_TIMEOUT_S)
            except TimeoutError:
                if not conn.authenticated:
                    await _send_json(
                        ws,
                        {"type": "error", "code": "AUTH_TIMEOUT", "message": "Authentication timeout"},
                    )
                    await ws.close()

        timeout_task = asyncio.create_task(auth_timeout())

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    if len(msg.data) > 65536:
                        await ws.close()
                        return
                    from vauxr.config_files import unique_object
                    payload = json.loads(msg.data, object_pairs_hook=unique_object)
                except ValueError:
                    await _send_json(
                        ws,
                        {"type": "error", "code": "INVALID_MESSAGE", "message": "Invalid JSON"},
                    )
                    continue

                if not isinstance(payload, dict):
                    continue

                if not conn.authenticated:
                    if payload.get("type") == "agent.auth":
                        await self._handle_auth(conn, payload.get("token", ""))
                        auth_done.set()
                    else:
                        log.warning("agent ws auth rejected: missing token")
                        audit_denial(False)
                        await _send_json(
                            ws,
                            {
                                "type": "error",
                                "code": "UNAUTHORIZED",
                                "message": "Must authenticate first",
                            },
                        )
                    continue

                await self._handle_authenticated_message(conn, payload)
        finally:
            for _, (peer, _, future, _) in self._realtime_requests.items():
                if peer is conn and not future.done():
                    future.set_exception(RuntimeError("Backend conversation peer disconnected"))
            for key, (peer, _) in tuple(self._delegated_followups.items()):
                if peer is conn:
                    self._delegated_followups.pop(key, None)
            for origin in self._response_origins:
                if origin.connection is conn and origin.consult_listener is not None and not origin.finished:
                    origin.finished = True
                    origin.consult_listener["on_error"](origin.run_id or "", "consultation_peer_disconnected")
            self._clear_connection_fallbacks(conn)
            self._announce_handler.disconnect(conn)
            auth_connections.release(conn.authority)
            auth_done.set()
            timeout_task.cancel()
            if conn.authenticated and conn.agent is not None:
                log.info("agent disconnected: %s (%s)", conn.agent.name, conn.agent.id)
                # Only remove if this conn is still the current one (a
                # replacement might have superseded it during auth).
                if self._connections.get(conn.agent.id) is conn:
                    self._connections.pop(conn.agent.id, None)
            else:
                log.info("unauthenticated agent connection closed")

    async def _handle_auth(self, conn: _Connection, token: str) -> None:
        principal = authenticate(token)
        agent = agent_registry.get_by_id(principal.subject) if principal else None
        if not allowed(principal, Operation.AGENT_CONNECT) or agent is None:
            if principal is None:
                reason = diagnose_token(token)
            elif not allowed(principal, Operation.AGENT_CONNECT):
                reason = "wrong role/scope"
            else:
                reason = "unknown subject"
            log.warning("agent ws auth rejected: %s", reason)
            audit_denial(principal is not None)
            await _send_json(
                conn.ws,
                {"type": "error", "code": "UNAUTHORIZED" if principal is None else "FORBIDDEN",
                 "message": "Access denied"},
            )
            await conn.ws.close()
            return
        conn.principal = principal
        conn.authenticated = True
        conn.agent = agent

        teardown: list[auth_connections.Teardown] = []

        async def close_revoked() -> None:
            if not teardown:
                teardown.append(auth_connections.Teardown(conn.ws.close))
                if self._connections.get(agent.id) is conn:
                    self._connections.pop(agent.id, None)
                    dependents = {device_id: listener for device_id, listener in self._response_listeners.items()
                                  if self._response_agents.get(device_id) == agent.id}
                    for device_id, listener in dependents.items():
                        async def notify(device_id=device_id, listener=listener) -> None:
                            listener["on_error"](device_id, "integration_revoked")

                        teardown.append(auth_connections.Teardown(notify))
            await auth_connections.run_teardowns(teardown)

        conn.authority = auth_connections.retain(principal, close_revoked)

        existing = self._connections.get(agent.id)
        if existing is not None and existing is not conn:
            # Kick the previous connection — store ours afterward so the
            # kicked one's close-cleanup (see handle_connection) sees a
            # different conn and doesn't clear our slot.
            await existing.ws.close()

        # Replacement close yields: revoke/rotation may retire this principal meanwhile.
        if not current(principal) or conn.ws.closed:
            await conn.ws.close()
            return
        self._connections[agent.id] = conn
        await _send_json(
            conn.ws,
            {"type": "agent.ready", "agentId": agent.id, "name": agent.name},
        )
        log.info("agent authenticated: %s (%s)", agent.name, agent.id)

    async def _handle_authenticated_message(self, conn: _Connection, msg: dict[str, Any]) -> None:
        device_id = msg.get("deviceId")
        active = (
            agent_registry.get_for_device(device_id)
            if isinstance(device_id, str)
            else agent_registry.get_active()
        )
        authenticated = current(conn.principal)
        if (
            not authenticated
            or not allowed(conn.principal, Operation.VOICE_RESPONSE)
            or conn.agent is None
            or conn.principal.subject != conn.agent.id
            or self._connections.get(conn.agent.id) is not conn
            or not isinstance(msg.get("type"), str)
            or msg.get("type")
            not in {
                "agent.followup",
                "agent.response.delta",
                "agent.response.end",
                "agent.response.error",
                "agent.realtime.result",
                "agent.ui.name.update",
                "agent.ui.action",
            }
        ):
            log.warning("agent ws message rejected: %s", "revoked" if not authenticated else "wrong role/scope")
            audit_denial(authenticated)
            await _send_json(
                conn.ws,
                {
                    "type": "error",
                    "code": "FORBIDDEN" if authenticated else "UNAUTHORIZED",
                    "message": "Access denied",
                },
            )
            await conn.ws.close()
            return
        msg_type = msg["type"]
        is_selected = active is not None and active.id == conn.agent.id
        if msg_type == "agent.followup":
            agent_id = conn.agent.id

            delegated = self._delegated_followups.get((agent_id, device_id)) if isinstance(device_id, str) else None

            def selected() -> bool:
                route = agent_registry.get_for_device(device_id) if isinstance(device_id, str) else None
                return (
                    not conn.ws.closed and self._connections.get(agent_id) is conn and current(conn.principal)
                    and ((route is not None and route.id == agent_id)
                         or (delegated is not None and delegated[0] is conn and delegated[1]()))
                )

            await self._announce_handler.submit(conn, msg, selected, lambda result: _send_json(conn.ws, result))
            return
        if msg_type == "agent.ui.action":
            request_id = msg.get("requestId")
            if not isinstance(request_id, str) or not 1 <= len(request_id) <= 64:
                return
            reply = {"type": "agent.ui.result", "requestId": request_id, "deviceId": device_id}
            action = msg.get("action")
            try:
                if (set(msg) != {"type", "deviceId", "requestId", "action"}
                        or not isinstance(device_id, str) or not 1 <= len(device_id) <= 128
                        or not is_selected or not isinstance(action, dict)):
                    raise ValueError("invalid listening action")
                op = action.get("op")
                if op == "voice_end" and set(action) == {"op"}:
                    follow_up, seconds = False, 0
                elif op == "voice_follow_up" and set(action) == {"op", "seconds"}:
                    follow_up, seconds = True, action["seconds"]
                    if type(seconds) is not int or not 1 <= seconds <= 8:
                        raise ValueError("invalid follow-up window")
                else:
                    raise ValueError("unknown listening action")

                # Keep the legacy wire name for physical Live controls only.
                # The controller checks current peer ownership, startup and mute.
                from vauxr.realtime.session import get_manager

                get_manager().request_listening_transition(device_id, follow_up, seconds)
                reply["result"] = {"requested": True, "op": op, "seconds": seconds,
                                   "completion": "after consumed speech and outstanding backend work"}
            except ValueError:
                reply["error"] = "Voice action unavailable"
            await _send_json(conn.ws, reply)
            return
        origin = None
        if msg_type == "agent.ui.name.update":
            request_id = msg.get("requestId")
            try:
                if (set(msg) != {"type", "deviceId", "requestId", "resourceId", "newValue"}
                        or not isinstance(request_id, str) or not 1 <= len(request_id) <= 64
                        or not isinstance(device_id, str) or not 1 <= len(device_id) <= 128
                        or not isinstance(msg["resourceId"], str)):
                    raise ValueError("invalid name update")
                # The authenticated integration supplies the registry ID directly.
                if not agent_registry.rename(msg["resourceId"], msg["newValue"]):
                    raise ValueError("agent unavailable")
                await _send_json(conn.ws, {"type": "agent.ui.result", "requestId": request_id,
                                           "deviceId": device_id,
                                           "result": {"resource_id": msg["resourceId"],
                                                      "name": msg["newValue"].strip()}})
            except (ValueError, TypeError, KeyError, OSError):
                await _send_json(conn.ws, {"type": "agent.ui.result", "requestId": request_id,
                                           "deviceId": device_id, "error": "Name update unavailable"})
            return
        if msg_type == "agent.realtime.result":
            if not isinstance(msg.get("requestId"), str):
                await _send_json(
                    conn.ws, {"type": "error", "code": "INVALID_MESSAGE", "message": "Missing requestId"}
                )
                return
            pending = self._realtime_requests.get(msg["requestId"])
            correlated = (pending is not None and pending[0] is conn and pending[1] == device_id) or any(
                request_id == msg["requestId"] and peer is conn and identity == device_id
                for request_id, peer, identity in self._realtime_origins
            )
        else:
            run_id = msg.get("runId")
            if isinstance(device_id, str) and isinstance(run_id, str):
                origin = next(
                    (
                        item
                        for item in self._response_origins
                        if item.connection is conn and item.device_id == device_id and item.run_id == run_id
                    ),
                    None,
                )
                if origin is None:
                    origin = next(
                        (
                            item
                            for item in self._response_origins
                            if item.connection is conn and item.device_id == device_id and item.run_id is None
                            and not item.finished
                        ),
                        None,
                    )
                    if origin is not None:
                        origin.run_id = run_id
            correlated = origin is not None
        if origin is not None and origin.consultation:
            # Correlation grants only the private result stream, never device
            # output, control, or access to the selected voice listener.
            if origin.finished:
                return
            if msg_type in {"agent.response.end", "agent.response.error"}:
                origin.finished = True
            listener = origin.consult_listener
            if listener is None:
                return
            if origin.consult_current is None or not origin.consult_current():
                listener["on_error"](run_id, "consultation_route_changed")
                return
            if msg_type == "agent.response.delta" and isinstance(msg.get("text"), str):
                listener["on_delta"](run_id, msg["text"])
            elif msg_type == "agent.response.end":
                listener["on_end"](run_id)
            elif msg_type == "agent.response.error":
                listener["on_error"](run_id, "consultation_peer_error")
            return
        if not is_selected and not correlated:
            audit_denial(True)
            await _send_json(conn.ws, {"type": "error", "code": "FORBIDDEN", "message": "Access denied"})
            # Device-output authority is scoped. Even an unrecognized / expired
            # run cannot revoke a current shared integration credential or D2.
            return
        if msg_type == "agent.realtime.result":
            pending = self._realtime_requests.get(msg.get("requestId", ""))
            if pending and pending[0] is conn and pending[1] == device_id:
                _, _, future, route_valid = pending
                if not future.done():
                    if not route_valid():
                        future.set_exception(RuntimeError("Device route changed; stale realtime result discarded"))
                    elif msg.get("error"):
                        future.set_exception(
                            RuntimeError("Backend realtime operation failed; check backend action status")
                        )
                    elif isinstance(msg.get("result"), dict):
                        future.set_result(msg["result"])
            return
        if not is_selected or (origin is not None and origin.finished):
            if origin is not None and msg_type in {"agent.response.end", "agent.response.error"}:
                origin.finished = True
            return
        if origin is not None and msg_type in {"agent.response.end", "agent.response.error"}:
            origin.finished = True
        device_id = msg.get("deviceId")
        run_id = msg.get("runId")
        msg_type = msg.get("type")
        if not isinstance(device_id, str) or not isinstance(run_id, str):
            agent_name = conn.agent.name if conn.agent else "?"
            log.warning("%s: ignoring %s — missing deviceId or runId", agent_name, msg_type)
            return
        listener = self._response_listeners.get(device_id)
        admission = self._bound_response_admissions.get(device_id)
        if admission is not None and (origin is None or origin.admission is not admission):
            return  # Text accepts only its own admission, including after a voice abort.
        if origin is not None and origin.admission is not None and origin.admission is not admission:
            return  # A detached text request cannot deliver into its replacement.
        if listener is None:
            if self._handle_fallback_response(conn, device_id, run_id, msg_type, msg, origin):
                return
            agent_name = conn.agent.name if conn.agent else "?"
            log.warning("%s: no listener for %s (%s)", agent_name, device_id, msg_type)
            return

        if self._response_agents.get(device_id) != conn.agent.id:
            audit_denial(True)
            log.warning("Ignoring response from agent other than listener origin")
            return

        if msg_type == "agent.response.delta":
            text = msg.get("text")
            if isinstance(text, str):
                listener["on_delta"](run_id, text)
        elif msg_type == "agent.response.end":
            listener["on_end"](run_id)
        elif msg_type == "agent.response.error":
            listener["on_error"](run_id, str(msg.get("message", "Agent error")))
        else:
            await _send_json(
                conn.ws,
                {"type": "error", "code": "UNKNOWN_MESSAGE", "message": f"Unknown type: {msg_type}"},
            )
